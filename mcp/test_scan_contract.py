"""Checks for the direct file route that also run without bundled public fixtures."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import server

NOVA = "WE(1).Current (mA);WE(1).Potential (mV)\n10;2\n11;1\n12;1\n13;2\n"
BLOCKS = "Potential applied (V);WE(1).Current (A);Scan\n0;1;1\n1;2;1\n0;3;2\n1;4;2\n0;5;1\n1;6;1\n"
CHI = "Date\nCyclic Voltammetry\nInstrument Model: CHI660D\nPotential/V, Current/A\n0,1e-6\n-0.1,2e-6\n-0.2,3e-6\n"


class ScanContract(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "unknown.txt"
        self.doc = self.call("figure_create", width_mm=183, height_mm=128)["doc"]

    def call(self, name, *, error=None, **args):
        result = server._handle_tools_call(dict(name=name, arguments=args))
        response = json.loads(result["content"][0]["text"])
        if error is not None:
            self.assertTrue(result["isError"], error)
            self.assertIn(error, str(response["error"]))
        else:
            self.assertFalse(result["isError"], response.get("error"))
        return response

    def direct(self, raw=NOVA, source=None, **kwargs):
        self.path.write_bytes(raw.encode())
        data = dict(instrument_path=str(self.path), **(source or {}))
        return self.call("figure_create_chart", doc=self.doc, data=data, **kwargs)

    @staticmethod
    def chart(result):
        return next(el["chart"] for el in result["doc"]["elements"] if el["type"] == "chart")

    def test_current_first_raw_scan_and_units(self):
        result = self.direct()
        chart = self.chart(result)
        self.assertEqual(chart["chartType"], "line")
        self.assertEqual(chart["mapping"], dict(x="WE(1).Potential (mV)", y="WE(1).Current (mA)"))
        self.assertEqual(chart["data"]["inline"]["rows"], [[10, 2], [11, 1], [12, 1], [13, 2]])
        self.assertEqual(chart["statistics"], dict(unit_x="mV", unit_y="mA"))
        self.assertEqual(chart["presentation"]["plot"]["lineOrder"], "input")
        self.assertTrue(any("核对采集记录" in s for s in result["warnings"]))
        source = chart["data"]["source_info"]
        self.assertEqual(source["sha256"], hashlib.sha256(NOVA.encode()).hexdigest())
        self.assertEqual(source["technique"], "voltammetry")
        audit = self.call("figure_lineage", doc=result["doc"])
        self.assertEqual(audit["charts"][0]["statistics_scope"], "raw_scan_no_replicate_summary")
        self.assertEqual(audit["issues"], [])
        chart["statistics"]["center"] = "mean"
        codes = {i["code"] for i in self.call("figure_lineage", doc=result["doc"])["issues"]}
        self.assertTrue({"STAT_N_MISSING", "STAT_SUMMARY_MISSING"} <= codes)

    def test_empty_or_partial_mapping_never_inverts_axes(self):
        expected = dict(x="WE(1).Potential (mV)", y="WE(1).Current (mA)")
        for partial in ({}, {"y": expected["y"]}, {"x": None}):
            self.assertEqual(self.chart(self.direct(mapping=partial))["mapping"], expected)
        bad = self.direct(mapping={"x": expected["y"]}, error="同一列")
        self.assertEqual(bad["suggested_mapping"], expected)
        scatter = self.chart(self.direct(mapping={}, chart_type="scatter"))
        self.assertEqual(scatter["statistics"], dict(unit_x="mV", unit_y="mA"))
        self.assertEqual(scatter["mapping"]["x"], expected["x"])

    def test_multi_scan_reused_id_is_separate(self):
        created = self.direct(BLOCKS)
        chart = self.chart(created)
        self.assertEqual(chart["chartType"], "line_multi")
        self.assertEqual(chart["mapping"]["group"], "Block")
        self.assertEqual(
            [r[0] for r in chart["data"]["inline"]["rows"]],
            ["Scan 1"] * 2 + ["Scan 2"] * 2 + ["Scan 1 (2)"] * 2,
        )
        self.direct(BLOCKS, chart_type="line", error="多段扫描")
        pick = self.direct(
            BLOCKS, source=dict(format_id="autolab_nova_ascii", block_ids=["scan_2"])
        )
        one = self.chart(pick)
        self.assertEqual(one["chartType"], "line")
        self.assertEqual(one["data"]["inline"]["rows"], [[0, 3, 2], [1, 4, 2]])

    def test_cannot_force_sort_or_mix_data_sources(self):
        bad = self.direct(error="伏安扫描", line_order="x")
        self.assertEqual(bad["error_code"], "SCAN_ORDER")
        self.assertFalse(bad["retry_unchanged"])
        self.assertEqual(
            self.chart(self.direct(line_order=bad["suggested_line_order"]))["chartType"], "line"
        )
        self.direct(source=dict(inline={}), error="多个数据源")
        self.direct("WE(1).Current (mA);Time (s)\n10;2\n11;1\n", error="figure_open_instrument")
        self.assertEqual(self.doc["elements"], [])

    def test_invalid_rows_cannot_silently_truncate_or_bridge_a_gap(self):
        for raw, row in [
            (CHI.replace("2e-6", "?"), 6),
            (CHI.replace("-0.1,2e-6", ""), 6),
            (NOVA.replace("11;1", "11;"), 3),
            (NOVA.replace("11;1", "11;1;1"), 3),
            (BLOCKS.replace("1;2;1", "1;2;NaN"), 3),
        ]:
            with self.subTest(row=row, raw=raw):
                error = self.direct(raw, error="SCAN_ROW")
                self.assertIn(f"第 {row} 行", error["error"])
                self.assertEqual(error["line"], row)
                self.assertEqual(error["next_action"], "check_original_export")
                self.assertFalse(error["retry_unchanged"])
                opened = self.call("figure_open_instrument", path=str(self.path), error="SCAN_ROW")
                self.assertEqual(opened, error)
        self.direct(
            "Potential applied (V);WE(1).Potential (V);WE(1).Current (A)\n1;2;3\n",
            error="SCAN_COLUMNS",
        )
        conflict = self.direct(NOVA.replace("(mA)", "(mV)"), error="SCAN_COLUMNS")
        self.assertEqual(conflict["column"], "WE(1).Current (mV)")
        self.assertEqual(conflict["next_action"], "confirm_scan_channels")
        self.assertEqual(self.chart(self.direct(CHI))["data"]["source_info"]["technique"], "cv")

    def test_ordinary_tables_opt_in(self):
        table = dict(columns=["x", "y"], rows=[[2, 1], [1, 2], [2, 3]])
        args = dict(doc=self.doc, data=dict(inline=table), mapping=dict(x="x", y="y"))
        for mode in ("input", "x"):
            chart = self.chart(
                self.call("figure_create_chart", chart_type="line", line_order=mode, **args)
            )
            self.assertEqual(chart["presentation"]["plot"]["lineOrder"], mode)
        self.call(
            "figure_create_chart", chart_type="scatter", line_order="input", error="仅适用", **args
        )
        self.call(
            "figure_create_chart", chart_type="line", line_order="bad", error="仅允许", **args
        )

    def test_number_spelling_does_not_mask_a_real_change(self):
        table = dict(columns=["x", "y"], rows=[[-0.0, 1e-5], [1.0, 1e-7]])
        expected = hashlib.sha256(
            b'{"columns":["x","y"],"rows":[[0,0.00001],[1,1e-7]]}'
        ).hexdigest()
        self.assertEqual(server._table_value_sha256(table), expected)
        legacy = server._legacy_table_sha256(table)
        self.assertNotEqual(legacy, expected)
        source = dict(value_fingerprint=dict(sha256=legacy, columns=table["columns"], row_count=2))
        data = dict(inline=table, source_info=source)
        doc = dict(elements=[dict(type="chart", id="a", chart=dict(data=data))])

        def compare():
            report = dict(charts=[dict(element_id="a")])
            server._compare_imported_chart_values(doc, report)
            return report["charts"][0]["value_comparison"]["status"]

        self.assertEqual(compare(), "match")
        table["rows"][1][1] += 1e-15
        self.assertEqual(compare(), "mismatch")
        table["rows"][1][1] = 2**53 + 1
        self.assertEqual(server._table_value_sha256(table), server._legacy_table_sha256(table))


if __name__ == "__main__":
    unittest.main()
