"""Single-file exports must not destroy a project or its inputs."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import server


class SingleExportTargets(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.doc = server.tool_figure_create(dict(title="sample", width_mm=120,
                                                  height_mm=90, dpi=96))["doc"]

    def reject(self, fmt, path):
        with patch.object(server, "_render_svg") as render:
            reply = server._run_tool("figure_export", dict(doc=self.doc, format=fmt, out_path=path))
        render.assert_not_called()
        self.assertFalse(reply["ok"])
        self.assertEqual(reply.get("status"), "needs_input")
        self.assertEqual(reply.get("error_code"), "INVALID_EXPORT_TARGET")
        self.assertEqual(reply["field"], "out_path")
        self.assertEqual(reply["next_action"], "choose_export_path")
        self.assertFalse(reply["retry_unchanged"])

    def test_all_formats_leave_project_loadable_and_identical(self):
        project = self.root / "工程.figureproj.json"
        saved = server.tool_figure_save_project(dict(doc=self.doc, path=str(project)))
        for fmt in ("svg", "png", "jpeg", "tiff", "pdf"):
            with self.subTest(fmt=fmt):
                self.reject(fmt, str(project))
                self.assertEqual(hashlib.sha256(project.read_bytes()).hexdigest(),
                                 saved["project_sha256"])
                result = server.tool_figure_load_project(dict(path=str(project),
                                                             expected_sha256=saved["project_sha256"]))
                self.assertEqual(result["doc"]["id"], self.doc["id"])
        self.assertEqual(list(self.root.iterdir()), [project])

    def test_mismatched_suffix_and_invalid_names_fail_before_mkdir(self):
        for name in ("input.xlsx", "data.CSV", "x.pdf", "x.jpg", "blank", "x.svg" + os.sep,
                     "project.figureproj.json:plot.svg"):
            with self.subTest(name=name):
                self.reject("svg", os.path.join(self.root, "unused", name))
        self.reject("png", "")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_source_overlap_even_when_input_is_missing_or_format_matches(self):
        source = self.root / "scan.png"
        self.doc["meta"]["data_sources"] = [dict(locator=str(source), locator_kind="local_path")]
        self.reject("png", self.root / "elsewhere" / ".." / "scan.png")
        self.assertFalse(source.exists())
        source.write_bytes(b"synthetic input")
        self.reject("png", str(source))
        self.assertEqual(source.read_bytes(), b"synthetic input")

    def test_chart_provenance_protects_default_filename(self):
        self.doc = server.tool_figure_create_chart(dict(
            doc=self.doc, template_id="tpl-scatter", mapping=dict(x="x", y="y"),
            data=dict(inline=dict(columns=["x", "y"], rows=[[1, 10], [2, 20]]))))["doc"]
        chart = next(e["chart"] for e in self.doc["elements"] if e["type"] == "chart")
        source = self.root / "sample_120x90mm_96dpi.svg"
        source.write_bytes(b"preserve")
        chart["data"]["source_info"] = dict(locator_kind="local_path", locator=str(source))
        with patch.object(server.os, "getcwd", return_value=str(self.root)):
            reply = server._run_tool("figure_export", dict(doc=self.doc, format="svg"))
        self.assertEqual(reply.get("error_code"), "INVALID_EXPORT_TARGET", reply)
        self.assertEqual(source.read_bytes(), b"preserve")

    def test_source_check_allows_legacy_doc_without_meta(self):
        path = self.root / "legacy.svg"
        self.doc.pop("meta", None)
        self.assertEqual(server._single_export_target(self.doc, "svg", str(path)), str(path))

    def test_hard_link_cannot_hide_an_input(self):
        source = self.root / "data.csv"
        alias = self.root / "graph.svg"
        source.write_bytes(b"input")
        try:
            os.link(source, alias)
        except OSError as exc:
            self.skipTest(str(exc))
        self.reject("svg", alias)
        self.assertTrue(os.path.samefile(source, alias))
        self.assertEqual(source.read_bytes(), b"input")

    def test_matching_extensions_accept_aliases_and_visible_case(self):
        for fmt, ext in (("svg", "SVG"), ("png", "PnG"), ("pdf", "PDF"), ("jpeg", "JPG"),
                         ("jpeg", "jpeg"), ("tiff", "tif"), ("tiff", "TIFF")):
            with self.subTest(fmt=fmt, ext=ext):
                path = self.root / "合成" / ("graph." + ext)
                result = server.tool_figure_export(dict(doc=self.doc, format=fmt, out_path=path))
                self.assertTrue(result["ok"])
                self.assertEqual(Path(result["path"]), path)
                self.assertGreater(path.stat().st_size, 0)
                self.assertEqual(result["bytes"], path.stat().st_size)
