"""A scientific declaration cannot overrule rendered ink or measured annotations."""

from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import server
from figure_input import FigureInputError
from pair_data import compose_pair


def element(doc, key):
    return next(e for e in doc["elements"] if e["id"] == key)


class RenderedAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        with patch.object(sys, "path", [str(scripts), *sys.path]):
            from pair_samples import sample
        sample(root)

        def pair(recipe, left, right, **options):
            args = dict(recipe=recipe, left_path=str(root / left), right_path=str(root / right),
                        **options)
            tables = [server._parse_data_source_with_info(dict(path=args[k]), pair_field=k)
                      for k in ("left_path", "right_path")]
            return compose_pair(server, args, tables).doc

        cls.raman = pair("her_raman", "her_polarization.csv", "raman_ru_nc.txt")
        cls.dsf = pair("kinetics_dsf", "kinetics.csv", "dsf.csv", reference_group="WT")

    def test_clean_pairs_single_render_without_visual_review_claim(self):
        for doc in (self.raman, self.dsf):
            with self.subTest(recipe=doc["meta"]["recipe"]):
                with patch.object(server, "_render_svg", wraps=server._render_svg) as render:
                    result = server.tool_figure_scientific_audit(dict(doc=doc))
                render.assert_called_once_with(doc)
                self.assertTrue(result["ok"], result.get("error"))
                self.assertEqual(result["rendered_layout"]["status"], "pass")
                self.assertEqual(result["annotations"]["status"], "pass")
                self.assertEqual(result["human_visual_review"], "not_performed")
                self.assertNotIn("SCOPE_NOT_COVERED", {w["code"] for w in result["warnings"]})

    def test_both_audits_reject_clipping_overlap_and_missing_sign(self):
        for original, key, coords in (
            (self.raman, "note-b", (135, 15)),  # G peak
            (self.dsf, "panel-b", (-7, 1)),     # off the page
            (self.dsf, "note-b", (133, 8)),     # frame
            (self.dsf, "note-b", None),         # sign of measured shift
        ):
            with self.subTest(key=key, coords=coords):
                doc = deepcopy(original)
                target = element(doc, key)
                if coords:
                    target["transform"].update(x=coords[0], y=coords[1])
                else:
                    target["text"] = target["text"].replace("-6.50", "6.50")
                check = server.tool_figure_check(dict(doc=doc))
                audit = server.tool_figure_scientific_audit(dict(doc=doc))
                self.assertFalse(check["ok"])
                self.assertFalse(audit["ok"])
                self.assertFalse(audit["scientific_ready"])
                field = "rendered_layout" if coords else "annotations"
                self.assertEqual(audit[field], check[field])
                self.assertEqual(audit[field]["status"], "issue")
                self.assertTrue(any(w.get("severity") == "error" for w in audit["warnings"]))

    def test_unclear_method_downgrades_otherwise_ready_contract(self):
        doc = deepcopy(self.raman)
        note = element(doc, "note-b")
        note["text"] = note["text"].replace(" (corrected)", "")
        bridge = server.bcall

        def ready(name, **args):
            if name == "science.audit":
                return dict(ok=True, scientific_ready=True, checks=[], coverage={"statistics": True})
            return bridge(name, **args)

        with patch.object(server, "bcall", ready):
            result = server.tool_figure_scientific_audit(dict(doc=doc))
        self.assertTrue(result["ok"])
        self.assertTrue(result["coverage"]["statistics"])
        self.assertEqual(result["annotations"]["status"], "needs_review")
        self.assertFalse(result["scientific_ready"])

    def test_incomplete_checks_preserve_actionable_diagnostics(self):
        err = FigureInputError("FONT_GLYPH_MISSING", "missing glyph", "font", "review_font_coverage")
        with patch.object(server, "_render_svg", side_effect=err):
            result = server.tool_figure_scientific_audit(dict(doc=self.raman))
        self.assertFalse(result["ok"])
        self.assertFalse(result["scientific_ready"])
        self.assertEqual(result["rendered_layout"]["status"], "needs_review")
        self.assertEqual(result["error_code"], "FONT_GLYPH_MISSING")
        self.assertEqual(result["next_action"], "review_font_coverage")
        self.assertFalse(result["retry_unchanged"])
        with patch.object(server, "_check_pair_measurements", side_effect=RuntimeError("offline")):
            result = server.tool_figure_scientific_audit(dict(doc=self.raman))
        self.assertFalse(result["ok"])
        self.assertEqual(result["annotations"]["status"], "needs_review")
        self.assertIn("offline", result["error"])

    def test_point_error_scope_tracks_renderer(self):
        doc = server.tool_figure_create(dict(width_mm=140, height_mm=110))["doc"]
        data = dict(columns=["x", "v", "group", "sd"],
                    rows=[[0, 1, "a", 2], [1, 3, "a", 1], [2, 4, "b", 0]])
        for kind in ("line", "line_multi", "scatter"):
            with self.subTest(kind=kind):
                chart = server.bcall("data.make_chart_element", chart_type=kind, data=data,
                                     mapping=dict(x="x", y="v", group="group", error="sd"))
                doc["elements"] = [chart]
                spec = chart["chart"]
                spec["statistics"] = dict(uncertainty_source="column", spread="SD")
                self.assertEqual(server._render_svg(doc).count('data-chart-part="error-bar"'), 3)
                result = server.tool_figure_scientific_audit(dict(doc=doc))
                self.assertTrue(result["ok"], result.get("error"))
                codes = {w["code"] for w in result["warnings"]}
                self.assertFalse(codes & {"SCOPE_NOT_COVERED", "ERRORBAR_CELL_UNAVAILABLE"})
                spec["statistics"]["uncertainty_column"] = "absent"
                result = server.tool_figure_scientific_audit(dict(doc=doc))
                self.assertFalse(result["ok"])
                self.assertIn("ERRORBAR_CELL_UNAVAILABLE", {w["code"] for w in result["warnings"]})
                spec["statistics"]["uncertainty_column"] = "sd"
                spec["presentation"] = dict(plot=dict(errorStyle="band"))
                warnings = server.bcall("science.audit", doc=doc)["warnings"]
                self.assertIn("SCOPE_NOT_COVERED", {w["code"] for w in warnings})


if __name__ == "__main__":
    unittest.main()
