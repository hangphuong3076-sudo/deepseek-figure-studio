"""A visible preview of a damaged figure must not authorize its delivery."""

from copy import deepcopy
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

import server
from figure_input import FigureInputError
from pair_data import compose_pair


class LayoutDelivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", [str(scripts), *sys.path]):
            from pair_samples import sample
        sample(self.root)
        paths = [self.root / "her_polarization.csv", self.root / "raman_ru_nc.txt"]
        self.sources = [dict(path=str(p), sha256=sha256(p.read_bytes()).hexdigest()) for p in paths]
        args = dict(recipe="her_raman", left_path=str(paths[0]), right_path=str(paths[1]))
        tables = [server._parse_data_source_with_info(dict(path=args[k]), pair_field=k)
                  for k in ("left_path", "right_path")]
        self.doc = compose_pair(server, args, tables).doc
        self.svg = self.root / "single.svg"
        self.out = self.root / "bundle"

    def move(self, element_id, **values):
        doc = deepcopy(self.doc)
        target = next(el for el in doc["elements"] if el["id"] == element_id)
        target["transform"].update(values)
        return doc

    def single(self, doc, **opts):
        return server.tool_figure_export(dict(doc=doc, format="svg", out_path=str(self.svg), **opts))

    def bundle(self, doc, **opts):
        return server.tool_figure_export_bundle(dict(
            doc=doc, output_directory=str(self.out), input_source=deepcopy(self.sources),
            output_contract=dict(formats=["svg", "pdf", dict(format="png", dpi=300)]), **opts,
        ))

    def verify_bundle(self, result, status):
        self.assertEqual(result["status"], status)
        self.assertEqual(result["errors"], [])
        for name in ("result.json", "manifest.json"):
            self.assertEqual(json.loads((self.out / name).read_bytes())["status"], status)
        self.assertEqual(self.svg.read_bytes(), (self.out / "figure.svg").read_bytes())
        self.assertTrue((self.out / "figure.pdf").read_bytes().startswith(b"%PDF"))
        with Image.open(self.out / "figure.png") as png:
            expected = tuple(ceil(self.doc["canvas"][dim] * 300 / 25.4)
                             for dim in ("width_mm", "height_mm"))
            self.assertEqual(png.size, expected)
            for dpi in png.info["dpi"]:
                self.assertAlmostEqual(dpi, 300, delta=0.02)
        for src in self.sources:
            self.assertEqual(sha256(Path(src["path"]).read_bytes()).hexdigest(), src["sha256"])

    def test_faults_keep_preview_but_block_delivery_then_allow_correction(self):
        prior = b'<svg xmlns="http://www.w3.org/2000/svg"><title>Prior work</title></svg>'
        self.svg.write_bytes(prior)
        transforms = {e["id"]: e["transform"] for e in self.doc["elements"]}
        cases = [
            ("ratio_on_g_peak", "note-b", dict(x=132, y=16), "曲线"),
            ("ratio_on_frame", "note-b", dict(y=7.9), "轴框"),
            ("clipped_panel", "panel-b", dict(x=182.7), "画布"),
            ("both_peaks", "peak-G", transforms["peak-D"], "D 峰与 G 峰"),
            ("both_titles", "heading-b", transforms["heading-a"], "独立文字"),
            ("panel_on_title", "panel-b", dict(x=107), "独立文字"),
            ("off_page", "panel-a", dict(x=-10), "锚点越界"),
        ]
        for name, element_id, values, reason in cases:
            with self.subTest(fault=name):
                doc = self.move(element_id, **values)
                check = server.tool_figure_check(dict(doc=doc))
                self.assertFalse(check["ok"])
                self.assertIn(reason, check["error"])
                preview = server.tool_figure_render(dict(doc=doc))
                self.assertTrue(preview["ok"])
                self.assertIn("<svg", preview["svg"])
                self.assertEqual(preview["status"], "needs_layout_review")
                self.assertEqual(preview["rendered_layout"], check["rendered_layout"])
                for export in (self.single, self.bundle):
                    with self.assertRaises(FigureInputError) as raised:
                        export(doc)
                    error = raised.exception.response
                    self.assertEqual(error["error_code"], "EXPORT_LAYOUT_ISSUE")
                    self.assertEqual(error["rendered_layout"]["status"], "issue")
                    self.assertFalse(error["retry_unchanged"])
                self.assertEqual(self.svg.read_bytes(), prior)
                self.assertFalse(list(self.out.glob("*")))
        # The corrected document can still use both of the original destinations.
        self.assertTrue(server.tool_figure_check(dict(doc=self.doc))["ok"])
        self.assertTrue(self.single(self.doc)["ok"])
        self.assertNotEqual(self.svg.read_bytes(), prior)
        self.verify_bundle(self.bundle(self.doc), "ready_for_review")

    def test_repeat_uses_only_clean_ink_and_always_rechecks_geometry(self):
        import pair_review
        import svg_export
        svg = server._render_svg(self.doc)
        with patch.object(server, "_LAST_CLEAN_INK", None), \
                patch.object(pair_review, "inspect_svg", wraps=pair_review.inspect_svg) as ink:
            first = server._rendered_layout(svg, self.doc, None)
            first["issues"].append("changed by caller")
            self.assertEqual(server._rendered_layout(svg, self.doc, None)["issues"], [])
            bounds = dict(issues=[dict(code="CHART_OUTSIDE_PAGE", message="clipped")])
            check = server._rendered_layout(svg, self.doc, bounds)
            self.assertEqual((check["status"], check["issues"]), ("issue", ["clipped"]))
            self.assertEqual(ink.call_count, 1)
            self.bundle(self.doc)  # A bundle always starts with a fresh preflight.
            self.assertEqual(ink.call_count, 2)
            replacement = tuple(list(svg_export._load_pdf_engine()))
            with patch.object(svg_export, "_PDF_ENGINE", replacement):
                self.single(self.doc)
                changed = deepcopy(self.doc)
                changed["canvas"]["dpi"] = 150
                server._rendered_layout(svg, changed, None)
                self.assertEqual(ink.call_count, 4)
                broken = self.move("panel-b", x=107)
                for _ in range(2):
                    with self.assertRaises(FigureInputError):
                        self.single(broken)
                self.assertEqual(ink.call_count, 6)

    def test_explicit_draft_is_never_marked_ready(self):
        doc = self.move("note-b", x=132, y=16)
        single = self.single(doc, layout_draft=True)
        self.assertEqual(single["status"], "needs_layout_review")
        self.assertEqual(single["rendered_layout"]["status"], "issue")
        result = self.bundle(doc, layout_draft=True)
        layout = next(item for item in result["checks"] if item.get("name") == "rendered_layout")
        self.assertEqual(layout["status"], "issue")
        self.verify_bundle(result, "partial")
