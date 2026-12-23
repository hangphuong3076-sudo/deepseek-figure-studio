"""A saved file is a checkpoint. Two branches may share both ID and revision."""

import hashlib
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import server


class ProjectIdentityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="figure-identity-")
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "工程.figureproj.json"
        self.doc = server.tool_figure_create({"title": "Synthetic ±6.5"})["doc"]

    def save(self, doc):
        result = server.tool_figure_save_project({"doc": doc, "path": str(self.path)})
        self.assertEqual(result["path"], str(self.path))
        return result["project_sha256"]

    def load(self, **params):
        return server.tool_figure_load_project({"path": str(self.path), **params})

    def test_conditional_update_preserves_another_branch_and_missing_target(self):
        initial = self.save(self.doc)
        def update(expected, title):
            return server.tool_figure_save_project(dict(path=str(self.path),
                doc=dict(self.doc, title=title), expected_sha256=expected))
        saved = update(initial.upper(), "A")
        self.assertTrue(saved["ok"])
        for invalid in (None, False, "", "x" * 64, "1" * 65):
            self.assertEqual(update(invalid, "B")["error_code"], "INVALID_PROJECT_SHA256")
        stale = update(initial, "B")
        self.assertEqual(stale["error_code"], "PROJECT_CHANGED")
        self.assertFalse(stale["retry_unchanged"])
        self.assertEqual(self.load(expected_sha256=saved["project_sha256"])["doc"]["title"], "A")
        self.path.unlink()
        self.assertEqual(update(saved["project_sha256"], "B")["error_code"], "PROJECT_CHANGED")
        self.assertFalse(self.path.exists())

    def test_create_only_never_replaces_an_existing_project(self):
        def create(**extra):
            return server.tool_figure_save_project(dict(path=str(self.path), doc=self.doc,
                                                        create_only=True, **extra))
        result = create()
        self.assertTrue(result["ok"])
        self.assertEqual(create()["error_code"], "PROJECT_CHANGED")
        self.assertEqual(create(expected_sha256=result["project_sha256"])["error_code"],
                         "INVALID_PROJECT_CONDITION")
        self.assertEqual(self.load()["project_sha256"], result["project_sha256"])

    def test_empty_history_skips_blob_index_but_keeps_project_and_metadata(self):
        import json
        io = server.DOCIO
        doc = deepcopy(self.doc)
        doc["history"] = []
        doc.setdefault("meta", {})["note"] = "样本" * 20000
        expected = io._project_for_save(deepcopy(doc))
        with patch.object(io, "_has_nested", side_effect=AssertionError("unnecessary index")):
            io.save_project(doc, str(self.path))
        self.assertEqual(self.path.read_bytes(),
                         (json.dumps(expected, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
        self.assertEqual(io.load_project(str(self.path))["doc"], io.doc_from_project(expected))

    def test_nonempty_history_still_folds_and_restores_shared_chart_data(self):
        io = server.DOCIO
        table = {"columns": ["x"], "rows": [["x" * (io._BLOB_THRESHOLD + 1)]]}
        project = {"doc": {"table": table}, "history": [{"ops": [{"data": deepcopy(table)}]}]}
        original = deepcopy(project)
        io._project_blobs(project)
        ref = project["history"][0]["ops"][0]["data"]["$blob"]
        self.assertEqual(project["blobs"][ref], table)
        io._restore_project_blobs(project)
        self.assertEqual(project, original)
        self.assertIsNot(project["history"][0]["ops"][0]["data"], table)

    def test_same_id_same_revision_other_branch(self):
        base = server.tool_figure_create_chart({
            "doc": self.doc, "chart_type": "line", "mapping": {"x": "x", "y": "y"},
            "data": {"csv": "x,y\n1,3\n2,4\n"},
        })["doc"]
        cid = next(e["id"] for e in base["elements"] if e["type"] == "chart")

        def branch(y):
            return server.tool_figure_apply_edits({"doc": deepcopy(base), "ops": [{
                "op": "set_chart_data", "targets": [cid], "approved": True,
                "data": {"columns": ["x", "y"], "rows": [[1, y], [2, 4]]},
                "source_ref": "synthetic.csv", "version": "v2",
            }]})["doc"]

        first, other = branch(-6.5), branch(6.5)
        self.assertEqual(first["id"], other["id"])
        self.assertEqual(first["history"][-1]["rev"], other["history"][-1]["rev"])
        original = self.save(first)
        self.assertEqual(original, hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual(self.load(expected_sha256=original.upper())["doc"], first)
        current = self.save(other)
        self.assertNotEqual(current, original)
        blocked = self.load(expected_sha256=original)
        self.assertEqual(blocked["error_code"], "PROJECT_CHANGED")
        self.assertFalse(blocked["ok"])
        self.assertFalse(blocked["retry_unchanged"])
        self.assertNotIn("doc", blocked)
        self.assertNotIn("history", blocked)
        loaded = self.load()
        self.assertEqual(loaded["doc"], other)
        self.assertEqual(loaded["project_sha256"], current)

    def test_bom_crlf_and_legacy_python_api(self):
        io = server.DOCIO
        self.assertEqual(io.save_project(self.doc, str(self.path)), str(self.path))
        payload = b"\xef\xbb\xbf" + self.path.read_bytes().replace(b"\n", b"\r\n")
        self.path.write_bytes(payload)
        key = hashlib.sha256(payload).hexdigest()
        previous = io.load_project(str(self.path))
        self.assertNotIn("project_sha256", previous)
        recovered = self.load(expected_sha256=key)
        self.assertEqual(recovered["doc"], previous["doc"])
        self.assertEqual(recovered["project_sha256"], key)

    def test_no_silent_downgrade_or_parse_before_check(self):
        for invalid in [None, "", False, 3, "x" * 64, "0" * 63, "0" * 64 + "\n"]:
            with self.subTest(value=invalid):
                result = self.load(expected_sha256=invalid)
                self.assertEqual(result["error_code"], "INVALID_PROJECT_SHA256")
                self.assertNotIn("doc", result)
        self.path.write_bytes(b"\xff")
        self.assertEqual(self.load(expected_sha256="0" * 64)["error_code"], "PROJECT_CHANGED")

    def test_atomic_replacement_cannot_change_the_bytes_returned_or_parsed(self):
        io = server.DOCIO
        write = io.atomic_write
        replacement = b"changed"
        committed = []

        def swap_after_write(path, data):
            result = write(path, data)
            committed.append(Path(path).read_bytes())
            write(path, replacement)
            return result

        with patch.object(io, "atomic_write", side_effect=swap_after_write):
            key = self.save(self.doc)
        self.assertEqual(key, hashlib.sha256(committed[0]).hexdigest())
        self.assertEqual(self.load(expected_sha256=key)["error_code"], "PROJECT_CHANGED")
        write(str(self.path), committed[0])
        load = io.load_project

        def swap_after_check(path, *, on_bytes):
            def swap(payload):
                on_bytes(payload)
                write(path, replacement)
            return load(path, on_bytes=swap)

        with patch.object(io, "load_project", side_effect=swap_after_check):
            result = self.load(expected_sha256=key)
        self.assertEqual(result["project_sha256"], key)
        self.assertEqual(result["doc"]["id"], self.doc["id"])
        self.assertEqual(self.path.read_bytes(), replacement)

    def test_builtin_fallback_honors_the_same_guard(self):
        with patch.object(server, "DOCIO", None):
            key = self.save(self.doc)
            self.assertEqual(key, hashlib.sha256(self.path.read_bytes()).hexdigest())
            self.assertEqual(self.load(expected_sha256=key)["project_sha256"], key)
            self.path.write_bytes(b"corrupt")
            self.assertEqual(self.load(expected_sha256=key)["error_code"], "PROJECT_CHANGED")
            blocked = server.tool_figure_save_project(dict(doc=self.doc, path=str(self.path),
                                                           expected_sha256=key))
            self.assertEqual(blocked["error_code"], "PROJECT_CHANGED")
            self.assertEqual(self.path.read_bytes(), b"corrupt")
