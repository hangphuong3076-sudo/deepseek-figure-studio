"""Compact lineage must project the same audit as the full Python/Node path."""

from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

import server


def chart(key, rows, kind="line"):
    return {"id": key, "type": "chart", "chart": {
        "chartType": kind,
        "mapping": {"x": "x", "y": "y"},
        "data": {"inline": {"columns": ["x", "y"], "rows": rows}},
    }}


def document(*elements):
    return {"canvas": {}, "elements": list(elements)}


class CompactLineageTests(unittest.TestCase):
    def compare(self, doc, **options):
        before = deepcopy(doc)
        args = {"doc": doc, **options}
        full = server.tool_figure_lineage(args)
        short = server.tool_figure_lineage(dict(args, reply_mode="compact"))
        self.assertEqual(server.tool_figure_lineage(dict(args, reply_mode="full")), full)
        self.assertEqual(doc, before)
        self.assertNotIn("reply_mode", full)
        self.assertEqual(short["reply_mode"], "compact")
        self.assertNotIn("history", short)
        self.assertEqual(short["history_count"], len(full["history"]))
        for field in ("chart_count", "mapped_chart_count", "issues", "issue_count", "warning_count",
                      "error_count", "status", "coverage", "limitations", "diagrams",
                      "scientific_validation", "complete", "human_visual_review"):
            self.assertEqual(short[field], full[field], field)
        self.assertEqual(len(short["charts"]), len(full["charts"]))
        for original, summary in zip(full["charts"], short["charts"]):
            for field in ("element_id", "status", "error", "row_mapping_status", "row_count",
                          "glyph_count", "issues", "source", "value_comparison"):
                self.assertEqual(summary[field], original[field], field)
            for field in ("points", "series", "source_row_indices", "rendered_row_indices",
                          "excluded_rows", "field_matrix_by_role"):
                self.assertIn(field, original)
                self.assertNotIn(field, summary)
            self.assertEqual(summary["field_matrix"], [
                {k: v for k, v in f.items() if k != "source_rows"} for f in original["field_matrix"]
            ])
            if original["row_mapping_status"] == "mapped":
                self.assertEqual(summary["mapped_row_count"], len(original["source_row_indices"]))
                self.assertEqual(summary["excluded_row_count"], len(original["excluded_rows"]))
            else:
                self.assertNotIn("mapped_row_count", summary)
                self.assertNotIn("excluded_row_count", summary)
        return full, short

    def test_workbook_addresses_follow_input_order_and_require_unchanged_values(self):
        from openpyxl import Workbook

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gaps.xlsx"
            book = Workbook()
            sheet = book.active
            sheet.title = "原始记录"
            for i, row in ((3, ["x", "y"]), (5, [3, 30]), (6, [1, 10]), (9, [2, 20])):
                sheet.cell(i, 1, row[0])
                sheet.cell(i, 2, row[1])
            book.save(path)
            book.close()
            origin = {"path": str(path), "header_row": 3}
            preview = server.tool_figure_open_data(origin)
            inline = dict(preview["data"], source_info=preview["source_info"])
            modified = deepcopy(inline)
            modified["rows"].reverse()
            for source in (origin, {"inline": inline}, {"inline": modified}):
                base = server.tool_figure_create({})["doc"]
                doc = server.tool_figure_create_chart({
                    "doc": base, "data": source, "template_id": "tpl-scatter",
                    "mapping": {"x": "x", "y": "y"},
                })["doc"]
                full, short = self.compare(doc, lookup={})
                matches = short["lookup"]["matches"]
                self.assertEqual(matches, full["lookup"]["matches"])
                if source.get("inline") is modified:
                    self.assertEqual(short["charts"][0]["value_comparison"]["status"], "mismatch")
                    self.assertTrue(all("sheet_row" not in m for m in matches))
                    continue
                self.assertEqual({m["source_row"]: m["sheet_row"] for m in matches}, {0: 5, 1: 6, 2: 9})
                self.assertEqual({m["sheet_name"] for m in matches}, {"原始记录"})
                single = server.tool_figure_lineage(dict(doc=doc, reply_mode="compact", lookup={"source_row": 1}))
                self.assertEqual(single["lookup"]["matches"][0]["sheet_row"], 6)
                chart_data = next(e["chart"]["data"] for e in doc["elements"] if e["type"] == "chart")
                chart_data["inline"]["rows"][1][1] = 101
                changed = server.tool_figure_lineage(dict(doc=doc, lookup={"source_row": 1}))
                self.assertNotIn("sheet_row", changed["lookup"]["matches"][0])

    def test_no_guess_for_legacy_malformed_or_derived_workbook_mapping(self):
        doc = document(chart("trace", [[i, i * 2] for i in range(10)]))
        data = doc["elements"][0]["chart"]["data"]
        info = data["source_info"] = dict(kind="workbook", header_row=3, sheet_name="B")
        report = {"charts": [dict(element_id="trace", value_comparison={"value_matches_import": True})]}
        def match():
            item = {"element_id": "trace", "source_row": 8}
            server._add_sheet_rows(doc, report, {"matches": [item]})
            return item
        self.assertNotIn("sheet_row", match())
        for bad in ([[1, 6], [1, 7]], [[2, 7], [5, 10]], [[False, 7]], [[1, 2000000]], [[1]], None):
            info["row_gaps"] = bad
            self.assertNotIn("sheet_row", match())
        info["row_gaps"] = []
        self.assertEqual(match()["sheet_row"], 12)
        data["source_cells"] = []
        self.assertNotIn("sheet_row", match())

    def test_six_matches_keep_details_seven_keep_counts_and_first_six(self):
        for n in (6, 7):
            with self.subTest(n=n):
                doc = document(chart("trace", [[i, i * 10] for i in range(n)]))
                full, short = self.compare(doc, lookup={})
                found = short["lookup"]
                self.assertEqual(found["count"], n)
                self.assertEqual(len(full["lookup"]["points"]), n)
                self.assertEqual(len(full["charts"][0]["points"]), n)
                if n == 6:
                    self.assertEqual(found, full["lookup"])
                else:
                    self.assertEqual(found["point_count"], 7)
                    self.assertEqual(found["omitted_matches"], 1)
                    self.assertNotIn("points", found)
                    self.assertEqual([m["source_row"] for m in found["matches"]], list(range(6)))
                    for m in found["matches"]:
                        self.assertNotIn("point", m)
                        self.assertEqual(m["source_row_count"], 1)

    def test_aggregate_limit_applies_even_to_one_match_and_preserves_last_row(self):
        for n in (6, 7, 192):
            with self.subTest(n=n):
                doc = document(chart("bar", [["A", i] for i in range(n)], "bar"))
                full, short = self.compare(doc, lookup={"element_id": "bar", "source_row": n - 1})
                found = short["lookup"]
                self.assertEqual(found["count"], 1)
                match = found["matches"][0]
                self.assertEqual(match["source_row"], n - 1)
                self.assertEqual(match["raw_point"]["y"], n - 1)
                self.assertEqual(match["aggregate"], "mean")
                self.assertEqual(match["value"], (n - 1) / 2)
                self.assertEqual(match["count"], n)
                self.assertEqual(short["charts"][0]["glyph_count"], 1)
                self.assertEqual(short["charts"][0]["mapped_row_count"], n)
                self.assertEqual(full["lookup"]["matches"][0]["source_rows"], list(range(n)))
                if n == 6:
                    self.assertEqual(found, full["lookup"])
                else:
                    self.assertEqual((found["point_count"], found["omitted_matches"]), (1, 0))
                    self.assertEqual(match["source_rows"], list(range(6)))
                    self.assertEqual(match["source_row_count"], n)
                    self.assertNotIn("point", match)
                    self.assertNotIn("points", found)

    def test_truncated_matches_still_count_later_charts_and_distinct_glyphs(self):
        # Do not build a full lookup containing 192 copies of the 192-row aggregate.
        doc = document(chart("prefix", [[0, 10]]),
                       chart("bar", [["A", i] for i in range(192)], "bar"),
                       chart("tail", [[0, 20], [0, 30]]))
        lookup = server.tool_figure_lineage({
            "doc": doc, "reply_mode": "compact", "lookup": {"element_id": "bar"},
        })["lookup"]
        self.assertEqual((lookup["count"], lookup["point_count"]), (192, 1))
        self.assertEqual((len(lookup["matches"]), lookup["omitted_matches"]), (6, 186))
        self.assertTrue(all("point" not in m for m in lookup["matches"]))
        all_charts = server.tool_figure_lineage({
            "doc": doc, "reply_mode": "compact", "lookup": {},
        })["lookup"]
        self.assertEqual((all_charts["count"], all_charts["point_count"]), (195, 4))
        self.assertEqual(all_charts["omitted_matches"], 189)
        self.assertEqual([m["source_row_count"] for m in all_charts["matches"]], [1] + [192] * 5)
        self.assertTrue(all("point" not in m for m in all_charts["matches"]))
        self.assertNotIn("points", all_charts)

    def test_duplicate_x_values_and_missing_rows_keep_original_indices(self):
        doc = document(chart("trace", [[2, 20], [1, 10], [None, 30], [1, 12], [3, None]]))
        for i, expected in ((0, 20), (1, 10), (3, 12), (2, None), (4, None), (99, None)):
            with self.subTest(row=i):
                full, short = self.compare(doc, lookup={"source_row": i})
                self.assertEqual(short["lookup"], full["lookup"])
                record = short["charts"][0]
                self.assertEqual((record["row_count"], record["mapped_row_count"],
                                  record["excluded_row_count"]), (5, 3, 2))
                excluded = next(w for w in record["issues"] if w["code"] == "DATA_ROWS_EXCLUDED")
                self.assertEqual(excluded["source_rows"], [2, 4])
                matches = short["lookup"]["matches"]
                if expected is None:
                    self.assertEqual(matches, [])
                else:
                    self.assertEqual([(m["source_row"], m["raw_point"]["y"]) for m in matches],
                                     [(i, expected)])

    def test_unqueried_chart_tampering_still_fails_audit_and_keeps_source_hash(self):
        base = server.tool_figure_create({})["doc"]
        doc = server.tool_figure_create_chart({
            "doc": base, "chart_type": "line", "data": {"csv": "x,y\n1,10\n2,20\n"},
            "mapping": {"x": "x", "y": "y"},
        })["doc"]
        first = next(el for el in doc["elements"] if el["type"] == "chart")
        other = deepcopy(first)
        other["id"] = "unqueried"
        doc["elements"].append(other)
        _, clean = self.compare(doc, lookup={"source_row": 0})
        self.assertEqual([m["element_id"] for m in clean["lookup"]["matches"]],
                         [first["id"], "unqueried"])
        self.assertGreater(clean["history_count"], 0)
        other["chart"]["data"]["inline"]["rows"][1][1] = 21
        full, short = self.compare(doc, lookup={"element_id": first["id"], "source_row": 0})
        self.assertEqual(short["lookup"], full["lookup"])
        self.assertEqual(short["lookup"]["count"], 1)
        self.assertEqual(short["chart_count"], 2)
        good, changed = short["charts"]
        self.assertEqual(good["value_comparison"]["status"], "match")
        self.assertEqual(changed["value_comparison"]["status"], "mismatch")
        self.assertEqual(changed["source"]["raw_source_sha256"],
                         first["chart"]["data"]["source_info"]["sha256"])
        self.assertEqual(changed["source"]["value_comparison"], changed["value_comparison"])
        self.assertEqual(short["status"], "issues_found")
        self.assertEqual(short["error_count"], 1)
        issue = next(i for i in short["issues"] if i["code"] == "IMPORTED_VALUES_CHANGED")
        self.assertEqual(issue["element_id"], "unqueried")
        self.assertIn(issue, changed["issues"])

    def test_unsupported_and_failed_mappings_do_not_claim_zero_omissions(self):
        bad = chart("bad", [[1, 2]])
        bad["chart"]["mapping"]["y"] = "missing"
        doc = document(bad, chart("unsupported", [[1, 2]], "heatmap"))
        full, short = self.compare(doc)
        self.assertEqual(full["lookup"], {"status": "not_requested"})
        self.assertEqual(short["lookup"], full["lookup"])
        self.assertEqual([c["status"] for c in short["charts"]], ["error", "unsupported"])
        self.assertEqual(short["mapped_chart_count"], 0)
        self.assertGreater(short["error_count"], 0)

    def test_projection_cannot_hide_nonfinite_unqueried_mean(self):
        doc = document(chart("valid", [[0, 1]]), chart("overflow", [["A", 1e308], ["A", 1e308]], "bar"))
        for mode in ("full", "compact"):
            with self.subTest(mode=mode), self.assertRaisesRegex(server.BridgeCallError, "Infinity"):
                server.tool_figure_lineage({"doc": doc, "reply_mode": mode,
                                            "lookup": {"element_id": "valid", "source_row": 0}})

    def test_invalid_queries_fail_in_both_modes(self):
        doc = document(chart("trace", [[1, 10]]))
        for mode in ("full", "compact"):
            for query in ({"source_row": -1}, {"source_row": 0.5}, {"source_row": True},
                          {"source_row": "0"}, {"element_id": ""}, {"element_id": "unknown"}):
                with self.subTest(mode=mode, query=query), self.assertRaisesRegex(server.BridgeCallError, "lookup"):
                    server.tool_figure_lineage({"doc": doc, "lookup": query, "reply_mode": mode})
            with self.assertRaisesRegex(server.ToolError, "lookup"):
                server.tool_figure_lineage({"doc": doc, "lookup": [], "reply_mode": mode})
            duplicate = document(chart("same", [[1, 10]]), chart("same", [[2, 20]]))
            with self.assertRaisesRegex(server.BridgeCallError, "不唯一"):
                server.tool_figure_lineage({"doc": duplicate, "lookup": {"element_id": "same"},
                                            "reply_mode": mode})
        with self.assertRaisesRegex(server.ToolError, "reply_mode"):
            server.tool_figure_lineage({"doc": doc, "reply_mode": "unknown"})


if __name__ == "__main__":
    unittest.main()
