"""Geometry, measured title ink and status propagation on synthetic data."""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

import server
import export_bounds


class ExportBounds(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "input.csv"
        self.source.write_text("x,y\n1,1\n2,2\n3,3\n4,4\n5,5\n", encoding="utf8")

    def create(self, **overrides):
        doc = server.tool_figure_create(dict(width_mm=183, height_mm=86))["doc"]
        opts = dict(doc=doc, data=dict(path=str(self.source)), template_id="tpl-scatter",
                    mapping=dict(x="x", y="y"))
        if overrides:
            opts["transform"] = dict(dict(x=6, y=6, w=171, h=74), **overrides)
        self.created = server.tool_figure_create_chart(opts)
        self.doc = self.created["doc"]
        self.chart = next(el for el in self.doc["elements"] if el["type"] == "chart")

    def export(self, **options):
        # These tests deliberately inspect cropped files. A normal export must stop.
        return server.tool_figure_export(dict(doc=self.doc, format="svg", layout_draft=True,
                                               out_path=str(self.root / "plot.svg"), **options))

    def test_marker_edge_and_data_rows_persist_once_for_all_formats(self):
        self.create(y=-2.5)
        self.assertEqual(self.created["status"], "partial_layout_review")
        self.assertEqual(self.created["layout_audit"]["warnings"][-1]["overflow_mm"], {"top": 2.5})
        doc = deepcopy(self.doc)
        dest = self.root / "bundle"
        with patch.object(server, "_render_svg", wraps=server._render_svg) as render, \
                patch.object(export_bounds, "audit", wraps=export_bounds.audit) as audit:
            result = server.tool_figure_export_bundle(dict(
                doc=self.doc, input_source=str(self.source), output_directory=str(dest), layout_draft=True,
                output_contract={"formats": ["svg", "pdf", "png"]}))
        self.assertEqual((render.call_count, audit.call_count), (1, 1))
        self.assertEqual(self.doc, doc)
        self.assertTrue(result["ok"])
        self.assertFalse(result["errors"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(sum(a["role"] == "export" for a in result["artifacts"]), 3)
        check = next(c for c in result["checks"] if c["name"] == "export_bounds")
        issue = check["issues"][0]
        self.assertEqual(issue["element_id"], self.chart["id"])
        self.assertEqual((issue["clipped_marks"], issue["row_indices"]), (1, [4]))
        for name in ("result.json", "manifest.json"):
            saved = json.loads((dest / name).read_bytes())
            self.assertEqual(saved["status"], "partial")
            self.assertIn(check, saved["checks"])
            self.assertIn(issue["message"], saved["audit_uncertainty"])

    def test_minor_overhang_is_not_reported_as_a_lost_point(self):
        self.create(x=12.5)
        check = server.tool_figure_check(dict(doc=self.doc))
        self.assertFalse(check["ok"])
        warning = next(w for w in check["warnings"] if w["code"] == "CHART_OUTSIDE_PAGE")
        self.assertEqual(warning["overflow_mm"], {"right": 0.5})
        self.assertNotIn("clipped_marks", warning)
        self.assertEqual(self.export()["status"], "needs_layout_review")

    def test_workbench_save_reports_the_same_clipped_rows(self):
        import viewer
        self.create(y=50)
        handler = object.__new__(viewer.ViewerHandler)
        handler.client_address = ("127.0.0.1", 0)
        with patch.object(viewer.FIGPATHS, "data_dir", return_value=self.root), \
                patch.object(handler, "_send_json") as send:
            with self.assertRaisesRegex(server.FigureInputError, "版面核验未通过"):
                handler._export_common(dict(doc=self.doc, format="svg"), True)
            send.assert_not_called()
            self.assertFalse((self.root / "exports").exists())
            handler._export_common(dict(doc=self.doc, format="svg", layout_draft=True), True)
        response = send.call_args.args[0]
        self.assertEqual(response["export_bounds"]["issues"][0]["row_indices"], [0, 1])
        self.assertTrue(Path(response["path"]).is_file())
        self.assertEqual(response["export_bounds"], self.export()["export_bounds"])

    def test_scope_uses_nonzero_viewbox_and_hidden_charts_are_skipped(self):
        self.create(y=50)
        result = self.export()
        self.assertEqual(result["export_bounds"]["issues"][0]["row_indices"], [0, 1])
        self.assertNotIn("export_bounds", self.export(panel_id=self.chart["id"]))
        self.chart["visible"] = False
        self.assertNotIn("export_bounds", self.export())

    def test_edge_contact_and_short_titles_skip_the_font_engine(self):
        self.create(x=0, y=0, w=183, h=86)
        self.assertEqual(self.created["status"], "ready_for_human_review")
        with patch.object(export_bounds, "_title_ink", side_effect=AssertionError("unexpected probe")):
            self.assertNotIn("export_bounds", self.export())

    def test_parent_rotation_and_relative_geometry(self):
        self.create()
        panel = next(el for el in self.doc["elements"] if el["type"] == "panel")
        self.chart["transform"].update(x=0, y=0, w=1, h=1)
        self.chart.setdefault("style", {})["panelRelative"] = True
        self.assertNotIn("export_bounds", self.export())
        panel["transform"]["rotation"] = 90
        issue = self.export()["export_bounds"]["issues"][0]
        self.assertEqual(set(issue["overflow_mm"]), {"top", "bottom"})

    def test_glyphs_not_character_counts_and_rotated_title(self):
        self.create()
        axes = self.chart["chart"]["axes"]
        axes.update(xLabel="i" * 115, yLabel="i" * 60)
        self.assertNotIn("export_bounds", self.export())
        axes.update(xLabel="W" * 115, yLabel="W" * 60)
        issues = self.export()["export_bounds"]["issues"]
        self.assertEqual({v["part"]: set(v["overflow_mm"]) for v in issues},
                         {"axis-title-x": {"left", "right"}, "axis-title-y": {"top", "bottom"}})
        for item in issues:
            self.assertEqual(item["measurement"], "pdf_glyphs")
            self.assertNotIn("WWWW", item["message"])

    def test_unavailable_font_engine_does_not_claim_success_or_block_svg(self):
        self.create()
        self.chart["chart"]["axes"]["yLabel"] = "W" * 100
        with patch.object(export_bounds, "_title_ink", side_effect=ImportError):
            result = self.export()
        self.assertTrue(Path(result["path"]).is_file())
        self.assertEqual(result["export_bounds"]["issues"][0]["code"], "TITLE_UNMEASURED")

    def test_repeated_exports_reuse_glyphs_but_not_warnings_or_files(self):
        self.create()
        axes = self.chart["chart"]["axes"]
        axes["xLabel"] = "W" * 115
        with patch.object(export_bounds, "_measure_title", wraps=export_bounds._measure_title) as measure:
            first = self.export()
            path = Path(first["path"])
            original = path.read_bytes()
            expected = deepcopy(first["export_bounds"])
            first["export_bounds"]["issues"].clear()
            path.unlink()
            self.assertEqual(self.export()["export_bounds"], expected)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(measure.call_count, 1)
            axes["xLabel"] = "i" * 115
            self.assertNotIn("export_bounds", self.export())
            self.assertNotEqual(path.read_bytes(), original)
            axes["xLabel"] = "W" * 115
            self.assertEqual(self.export()["export_bounds"], expected)
            self.assertEqual(measure.call_count, 2)

    def test_response_limits_large_mark_sets(self):
        self.source.write_text("x,y\n" + "".join(f"{x},{x}\n" for x in range(1000)), encoding="utf8")
        self.create(x=200)
        issue = self.export()["export_bounds"]["issues"][0]
        self.assertEqual(issue["clipped_marks"], 1000)
        self.assertEqual(issue["row_indices"], list(range(6)))

    def test_pair_blocks_unmeasured_geometry_until_checked(self):
        from pair_data import build_pair
        import sys
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", [str(scripts), *sys.path]):
            from pair_samples import sample
        sample(self.root)
        dest = self.root / "pair"
        args = dict(recipe="her_raman", left_path=str(self.root / "her_polarization.csv"),
                    right_path=str(self.root / "raman_ru_nc.txt"), output_directory=str(dest))
        diagnostic = dict(name="export_bounds", status="needs_review",
                          issues=[dict(code="TITLE_UNMEASURED", message="待复核标题")])
        with patch.object(export_bounds, "audit", return_value=diagnostic):
            with self.assertRaisesRegex(server.FigureInputError, "待复核标题") as stopped:
                build_pair(server, args)
        self.assertEqual(stopped.exception.response["error_code"], "EXPORT_LAYOUT_UNVERIFIED")
        self.assertFalse(dest.exists() and any(dest.iterdir()))
        self.assertTrue(build_pair(server, args)["ok"])


class TitleMeasurements(unittest.TestCase):
    def setUp(self):
        self.cache = OrderedDict()
        self.box = (2.0, 4.0, 17.0, 12.0)
        self.page = (0, 0, 120, 90)
        self.root = ET.Element("svg", viewBox="0 0 120 90")
        self.group = ET.Element("g", {"font-family": "Arial"})
        self.title = ET.Element("text", {"font-size": "8"})
        self.title.text = "Synthetic title"
        cache = patch.multiple(export_bounds, _INK_BOUNDS=self.cache, _INK_ENGINE=None)
        cache.start()
        self.addCleanup(cache.stop)

    def read(self):
        return export_bounds._title_ink(self.root, [self.group], self.title, self.page)

    def test_parent_font_transform_scope_and_engine_invalidate_measurement(self):
        with patch("svg_export._load_pdf_engine", return_value=object()) as engine, \
                patch.object(export_bounds, "_measure_title", return_value=self.box) as measure:
            self.read()
            self.group.set("font-family", "Courier New")
            self.read()
            self.title.set("font-size", "10")
            self.read()
            self.group.set("transform", "rotate(180 60 45)")
            self.read()
            self.root.set("viewBox", "10 0 120 90")
            self.read()
            self.read()
            self.assertEqual(measure.call_count, 5)
            engine.return_value = object()
            self.assertEqual(self.read(), self.box)
            self.assertEqual(measure.call_count, 6)
            self.assertEqual(len(self.cache), 1)
            (digest, page), = self.cache
            self.assertEqual((type(digest), len(digest), page), (bytes, 32, self.page))
            self.assertEqual(list(self.cache.values()), [self.box])

    def test_failures_retry_and_only_successes_are_retained(self):
        with patch("svg_export._load_pdf_engine", return_value=object()), \
                patch.object(export_bounds, "_measure_title", side_effect=[
                    RuntimeError("engine unavailable"), (0, 0, float("nan"), 0), self.box]) as measure:
            for exc in (RuntimeError, ValueError):
                with self.assertRaises(exc):
                    self.read()
                self.assertFalse(self.cache)
            with ThreadPoolExecutor(max_workers=4) as workers:
                self.assertEqual(list(workers.map(lambda _: self.read(), range(8))), [self.box]*8)
            self.assertEqual(measure.call_count, 3)

    def test_least_recently_used_title_is_evicted_first(self):
        with patch("svg_export._load_pdf_engine", return_value=object()), \
                patch.object(export_bounds, "_INK_LIMIT", 2), \
                patch.object(export_bounds, "_measure_title", return_value=self.box) as measure:
            for text in ("one", "two", "one", "three", "one", "two"):
                self.title.text = text
                self.read()
                self.assertLessEqual(len(self.cache), 2)
            self.assertEqual(measure.call_count, 4)
