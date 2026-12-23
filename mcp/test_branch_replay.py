"""A revision belongs to its document branch, including its data provenance."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import server


MCP = Path(__file__).resolve().parent
ORIGINAL = "A: -6.5 C"
TABLES = {
    "sample_B": "time,sample_B\n1,2\n2,3\n3,4\n",
    "sample_C": "time,sample_C\n1,4\n2,6\n3,8\n",
}


def fresh_revert(doc, rev):
    """Use an independent Python process and Node bridge for every JSON replay."""
    proc = subprocess.run(
        [sys.executable, "-B", "-c",
         "import json, sys, server; "
         "print(json.dumps(server.tool_figure_revert(json.load(sys.stdin))['doc']))"],
        cwd=MCP, input=json.dumps({"doc": doc, "rev": rev}), capture_output=True,
        text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    if proc.returncode:
        raise AssertionError(proc.stderr)
    return json.loads(proc.stdout)


class BranchReplayTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "branch.figureproj.json"

    def edit(self, doc, op, **fields):
        result = server.tool_figure_apply_edits({"doc": doc, "ops": [{"op": op, **fields}]})
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(result["applied"], 1)
        return result["doc"]

    def caption(self):
        doc = server.tool_figure_create({})["doc"]
        return self.edit(doc, "add_element", element={
            "id": "caption", "type": "text", "text": ORIGINAL,
            "transform": {"x": 10, "y": 10, "w": 20, "h": 5},
        })

    def add_chart(self, doc, field):
        return server.tool_figure_create_chart({
            "doc": doc, "data": {"csv": TABLES[field]}, "chart_type": "line",
            "mapping": {"x": "time", "y": field},
        })["doc"]

    def save(self, doc):
        server.tool_figure_save_project({"doc": doc, "path": str(self.path)})

    def load(self):
        return server.tool_figure_load_project({"path": str(self.path)})["doc"]

    def forks(self, external_change=False):
        shared = self.caption()
        self.save(shared)
        a = self.edit(shared, "set_text", targets=["caption"], text="A: -6.50 C")
        if external_change:
            project = json.loads(self.path.read_text(encoding="utf-8"))
            project["doc"]["elements"][0]["text"] = "B: +3.00 C"
            self.path.write_text(json.dumps(project), encoding="utf-8")
        b = self.load()
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(a["history"][0]["rev"], 1)
        self.assertTrue(a["history"][0]["doc_sha256"])
        self.assertEqual(a["history"][0], b["history"][0])
        return a, b

    def assert_original(self, a):
        restored = server.tool_figure_revert({"doc": a, "rev": 1})["doc"]
        self.assertEqual(restored["elements"][0]["text"], ORIGINAL)
        self.assertEqual(a["elements"][0]["text"], "A: -6.50 C")
        self.assert_sources(restored, [])

    def test_history_cursor_preserves_revisions_and_never_embeds_raw_data(self):
        doc = self.caption()
        revs = [42, 44] + list(range(47, 86))
        doc["meta"]["history_origin"]["rev"] = 41
        doc["history"] = [
            {"rev": rev, "base_rev": rev - 1, "ops": [
                {"op": "add_element", "element": {"text": "private-values"}},
                {"op": "move"}, {"op": "add_element"},
            ], "doc_sha256": "digest", "checkpoint": rev == 42} for rev in revs]
        doc["history"][-1].update(kind="revert", revert_to=54, revert_kind="undo", ops=[])
        before = json.dumps(doc)
        full = server.tool_figure_history({"doc": doc})
        self.assertEqual(full, {"ok": True, "history": doc["history"]})
        args = {"doc": doc, "reply_mode": "compact"}
        found = []
        for count in (20, 20, 1):
            result = server.tool_figure_history(args)
            self.assertEqual(result["origin_rev"], 41)
            self.assertEqual(result["history_count"], len(revs))
            self.assertEqual(len(result["history"]), count)
            self.assertNotIn("private-values", json.dumps(result))
            self.assertNotIn("digest", json.dumps(result))
            found = result["history"] + found
            args["before_rev"] = result["next_before_rev"]
        self.assertIsNone(args["before_rev"])
        self.assertEqual([r["rev"] for r in found], revs)
        self.assertTrue(found[0]["checkpoint"])
        self.assertEqual(found[0]["operation_types"], ["add_element", "move"])
        self.assertEqual(found[-1]["revert_to"], 54)
        self.assertEqual(found[-1]["revert_kind"], "undo")
        self.assertEqual(found[-1]["operation_types"], [])
        first = server.tool_figure_history({"doc": doc, "before_rev": 44, "reply_mode": "full"})
        self.assertEqual(first["history"], doc["history"][:1])
        self.assertIsNone(first["next_before_rev"])
        self.assertEqual(json.dumps(doc), before)

    def test_history_invalid_cursor_and_ambiguous_order_do_not_drop_records(self):
        doc = self.caption()
        for value in (False, -1, 1.5, "2", None):
            with self.subTest(value=value), self.assertRaisesRegex(server.ToolError, "before_rev"):
                server.tool_figure_history({"doc": doc, "before_rev": value})
        self.assertEqual(server.tool_figure_history({"doc": doc, "before_rev": 0})["history"], [])
        doc["history"] *= 2
        with self.assertRaisesRegex(server.ToolError, "reply_mode=full"):
            server.tool_figure_history({"doc": doc, "reply_mode": "compact"})
        self.assertEqual(len(server.tool_figure_history({"doc": doc})["history"]), 2)

    def test_other_branch_external_text_does_not_replace_a(self):
        a, b = self.forks(external_change=True)
        self.edit(b, "set_doc_title", title="B")
        self.assert_original(a)

    def test_failed_other_branch_edit_cannot_publish_a_snapshot(self):
        a, b = self.forks(external_change=True)
        failed = server.tool_figure_apply_edits({"doc": b, "ops": [
            {"op": "set_doc_title", "title": "B"},
            {"op": "set_text", "targets": ["missing-caption"], "text": "invalid"},
        ]})
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["doc"], b)
        self.assert_original(a)

    def test_other_branch_chart_does_not_attach_its_source_to_a(self):
        a, b = self.forks()
        changed = self.add_chart(b, "sample_B")
        self.assert_sources(changed, ["sample_B"])
        self.assert_original(a)

    def assert_sources(self, doc, fields):
        data = [el["chart"]["data"] for el in doc["elements"] if el["type"] == "chart"]
        self.assertEqual([d["inline"]["columns"] for d in data], [["time", f] for f in fields])
        sources = doc["meta"].get("data_sources", [])
        expected = [sha256(TABLES[f].encode("utf-8")).hexdigest() for f in fields]
        self.assertEqual([s["sha256"] for s in sources], expected)
        self.assertEqual([d["source_info"] for d in data], sources)
        self.assertEqual(doc["meta"].get("source_info"), sources[-1] if fields else None)
        for source, table in zip(sources, data):
            self.assertEqual(source["value_fingerprint"]["columns"], table["inline"]["columns"])

    def test_saved_two_csv_charts_replay_their_own_sources_after_restart(self):
        doc = server.tool_figure_create({})["doc"]
        revisions = [doc]
        for field in TABLES:
            doc = self.add_chart(doc, field)
            revisions.append(doc)
        self.save(self.edit(doc, "set_doc_title", title="after both imports"))
        reopened = self.load()
        for rev, original in enumerate(revisions):
            with self.subTest(rev=rev):
                fields = list(TABLES)[:rev]
                self.assert_sources(original, fields)
                replayed = fresh_revert(reopened, rev)
                self.assert_sources(replayed, fields)
                self.assertEqual(replayed["elements"], original["elements"])
                self.assertEqual(replayed["title"], original["title"])
                warm = server.tool_figure_revert({"doc": reopened, "rev": rev})["doc"]
                self.assert_sources(warm, fields)
                self.assertEqual(warm["elements"], replayed["elements"])

    def test_legacy_chart_imports_replay_from_stored_sources_without_changing_the_file(self):
        doc = server.tool_figure_create({})["doc"]
        for field in TABLES:
            doc = self.add_chart(doc, field)
        doc = self.edit(doc, "set_doc_title", title="after both imports")
        # Earlier builds updated the document metadata before the transaction.
        # Reproduce that on-disk shape without modifying the chart rows.
        for record in doc["history"]:
            for op in record["ops"]:
                op.pop("record_source", None)
        early = doc["meta"]["history_origin"]["doc"]["meta"]
        first = doc["meta"]["data_sources"][0]
        early.update(data_sources=[first], source_info=first)
        self.save(doc)
        before = self.path.read_bytes()
        reopened = self.load()
        for rev in (0, 1, 2):
            with self.subTest(rev=rev):
                restored = server.tool_figure_revert({"doc": reopened, "rev": rev})["doc"]
                self.assert_sources(restored, list(TABLES)[:rev])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(reopened["meta"]["history_origin"]["doc"]["meta"], early)

        # Do not discard independent metadata on an imported baseline.
        early.update(data_sources=[{"locator": "prior"}], source_info={"locator": "prior"})
        first_rev = server.tool_figure_revert({"doc": doc, "rev": 1})["doc"]
        self.assertEqual(first_rev["meta"]["data_sources"], [{"locator": "prior"}, first])

    def test_legacy_checkpoint_rejects_earlier_revisions_with_or_without_saved_hashes(self):
        current = self.edit(self.caption(), "set_text", targets=["caption"], text="original v2")
        for keep_hashes in (True, False):
            with self.subTest(keep_hashes=keep_hashes):
                self.save(current)
                project = json.loads(self.path.read_text(encoding="utf-8"))
                project["doc"]["meta"].pop("history_origin", None)
                if not keep_hashes:
                    for entry in project["history"]:
                        entry["doc_sha256"] = None
                self.path.write_text(json.dumps(project), encoding="utf-8")
                legacy = self.load()
                self.assertEqual(legacy["meta"]["history_origin"]["rev"], 2)
                self.save(self.edit(legacy, "set_text", targets=["caption"], text="after legacy import"))
                reopened = self.load()
                restored = fresh_revert(reopened, 2)
                self.assertEqual(restored["elements"][0]["text"], "original v2")
                with self.assertRaisesRegex(server.ToolError, "检查点|基线"):
                    server.tool_figure_revert({"doc": reopened, "rev": 1})
                self.assertEqual(reopened["elements"][0]["text"], "after legacy import")


if __name__ == "__main__":
    unittest.main()
