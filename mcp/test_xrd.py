"""Targeted unit, SVG-guard, and MCP contract tests for the XRD engine."""

import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

import numpy as np

MCP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(MCP_DIR / "py"))
sys.path.insert(0, str(MCP_DIR))

from xrd import SVG_NS, analyze, convert_angle_axis, diagnose_svg, edit_svg, read_scan, verify_trace_svg
import instruments
import server
import tools_spec


FIXTURES = MCP_DIR / "fixtures" / "instruments"


class XrdEngineTests(unittest.TestCase):
    def test_bragg_theta_d_q_wavelength_and_zero_shift(self):
        wl_cu = 1.5406
        wl_co = 1.78897
        target_2t = np.array([20.0, 30.0, 45.0])
        theta_deg = target_2t / 2.0
        theta_rad = np.deg2rad(theta_deg)
        d_ang = wl_cu / (2.0 * np.sin(theta_rad))
        d_nm = d_ang / 10.0
        q_inv_ang = 4.0 * math.pi * np.sin(theta_rad) / wl_cu
        q_inv_nm = q_inv_ang * 10.0

        np.testing.assert_allclose(
            convert_angle_axis(theta_deg, x_quantity="theta", x_unit="degree"),
            target_2t,
            atol=1e-9,
        )
        np.testing.assert_allclose(
            convert_angle_axis(np.deg2rad(target_2t), x_quantity="2theta", x_unit="rad"),
            target_2t,
            atol=1e-9,
        )
        np.testing.assert_allclose(
            convert_angle_axis(d_ang, x_quantity="d", x_unit="angstrom", wavelength_angstrom=wl_cu),
            target_2t,
            atol=1e-9,
        )
        np.testing.assert_allclose(
            convert_angle_axis(d_nm, x_quantity="d", x_unit="nm", wavelength_angstrom=wl_cu),
            target_2t,
            atol=1e-9,
        )
        np.testing.assert_allclose(
            convert_angle_axis(q_inv_ang, x_quantity="q", x_unit="1/angstrom", wavelength_angstrom=wl_cu),
            target_2t,
            atol=1e-9,
        )
        np.testing.assert_allclose(
            convert_angle_axis(q_inv_nm, x_quantity="q", x_unit="1/nm", wavelength_angstrom=wl_cu),
            target_2t,
            atol=1e-9,
        )

        co_2t = convert_angle_axis(
            target_2t, wavelength_angstrom=wl_cu, target_wavelength_angstrom=wl_co
        )
        back_cu = convert_angle_axis(
            co_2t, wavelength_angstrom=wl_co, target_wavelength_angstrom=wl_cu
        )
        np.testing.assert_allclose(back_cu, target_2t, atol=1e-9)

        shifted = convert_angle_axis(target_2t + 0.08, zero_shift_deg=0.08)
        np.testing.assert_allclose(shifted, target_2t, atol=1e-9)

        with self.assertRaisesRegex(ValueError, "wavelength_angstrom is required"):
            convert_angle_axis(d_ang, x_quantity="d", x_unit="angstrom")
        with self.assertRaisesRegex(ValueError, "exceeds physical diffraction limit"):
            convert_angle_axis([170.0], wavelength_angstrom=wl_cu, target_wavelength_angstrom=wl_co)
        with self.assertRaisesRegex(ValueError, "violates Bragg bound"):
            convert_angle_axis([0.5], x_quantity="d", x_unit="angstrom", wavelength_angstrom=wl_cu)

    def test_bruker_raw_mo_to_cu_wavelength_conversion(self):
        raw_bytes = (FIXTURES / "bruker_1318499_Clinker.raw").read_bytes()
        ds = instruments.read(raw_bytes, "bruker_1318499_Clinker.raw")
        res = analyze(
            patterns=[{
                "id": "clinker",
                "label": "Clinker (Cu Kα eq.)",
                "table": ds,
                "target_wavelength_angstrom": 1.5406,
                "normalization": "max100",
            }]
        )
        self.assertEqual(res["patterns"][0]["wavelength_angstrom"], 0.7093)
        self.assertEqual(res["patterns"][0]["target_wavelength_angstrom"], 1.5406)
        self.assertEqual(res["ylabel"], "Relative intensity (%)")
        first_2t = res["table"]["rows"][0][0]
        expected_2t = 2.0 * math.degrees(math.asin(math.sin(math.radians(2.3001 / 2.0)) * (1.5406 / 0.7093)))
        self.assertAlmostEqual(first_2t, expected_2t, places=6)
        json.dumps(res, allow_nan=False)

    def test_preamble_gb18030_missing_gaps_and_acquisition_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = (
                "; Bruker export\n"
                "* 仪器：D8 Advance\n"
                "样品信息：测试片\n"
                "角度,强度\n"
                "20.0,10\n"
                "25.0,NA\n"
                "30.0,80\n"
                "28.0,40\n"
            )
            (root / "cn.csv").write_bytes(raw.encode("gb18030"))
            x, y, meta = read_scan(
                {"file": "cn.csv", "x": "角度", "y": "强度", "missing_as_nan": True}, root
            )
            self.assertEqual(x, [20.0, 25.0, 30.0, 28.0])
            self.assertTrue(math.isnan(y[1]))
            self.assertEqual(y[2], 80.0)
            self.assertEqual(len(meta["sha256"]), 64)

            with self.assertRaises(ValueError):
                read_scan({"file": "cn.csv", "x": "角度", "y": "强度"}, root)

            out = analyze(
                patterns=[{
                    "id": "cn",
                    "file": "cn.csv",
                    "x": "角度",
                    "y": "强度",
                    "missing_as_nan": True,
                    "normalization": "max100",
                    "offset": 15.0,
                }],
                root=str(root),
            )
            rows = out["table"]["rows"]
            self.assertEqual([r[0] for r in rows], [20.0, 25.0, 30.0, 28.0])
            self.assertIsNone(rows[1][1])
            self.assertAlmostEqual(rows[2][1], 115.0, places=6)
            self.assertEqual(out["patterns"][0]["missing_points"], 1)
            self.assertTrue(any("missing_gap_preserved" in w for w in out["warnings"]))
            json.dumps(out, allow_nan=False)

    def test_dwell_time_background_no_extrapolation_negative_net_and_sticks(self):
        sample_table = {
            "columns": ["2theta", "counts"],
            "rows": [[15.0, 10.0], [20.0, 10.0], [25.0, 50.0], [30.0, 4.0], [35.0, 80.0], [40.0, 12.0]],
        }
        holder_table = {
            "columns": ["2theta", "counts"],
            "rows": [[20.0, 20.0], [30.0, 20.0], [40.0, 20.0]],
        }
        res = analyze(
            patterns=[{
                "id": "s1",
                "label": "Catalyst A",
                "table": sample_table,
                "x": "2theta",
                "y": "counts",
                "y_unit": "counts",
                "dwell_time_s": 0.5,
                "background": {"table": holder_table, "x": "2theta", "y": "counts", "dwell_time_s": 1.0},
            }],
            reference_peaks=[
                {"angle": 25.0, "style": "stick", "intensity": 50, "phase": "Anatase", "card": "PDF 21-1272"},
                {"angle": 35.0, "style": "stick", "intensity": 100, "phase": "Anatase", "card": "PDF 21-1272"},
                {"angle": 35.3, "style": "label", "label": "(101)", "pattern": "s1", "marker": "●"},
                {"angle": 35.4, "style": "label", "label": "(004)", "pattern": "s1"},
            ],
        )
        # 15 deg is outside holder [20, 40] -> must not extrapolate, set to None
        self.assertIsNone(res["table"]["rows"][0][1])
        # At 30 deg: sample=4/0.5=8 cps, holder=20/1.0=20 cps -> net = -12 cps preserved
        self.assertAlmostEqual(res["table"]["rows"][3][1], -12.0, places=6)
        self.assertEqual(res["patterns"][0]["y_unit"], "counts/s")
        self.assertEqual(res["patterns"][0]["negative_net_points"], 1)
        self.assertTrue(any("background_out_of_range" in w for w in res["warnings"]))
        self.assertTrue(any("negative_net_intensity_preserved" in w for w in res["warnings"]))
        self.assertTrue(any("reference_peak_gap" in w for w in res["warnings"]))
        self.assertTrue(any("peak_label_crowding" in w for w in res["warnings"]))
        self.assertEqual(len(res["chart_references"]), 1)
        self.assertEqual(res["chart_references"][0]["heights"], [0.5, 1.0])
        self.assertEqual(res["peak_annotations"][0]["label"], "● (101)")
        json.dumps(res, allow_nan=False)

    def test_edit_svg_diagnostics_tspan_match_text_and_geometry_lock(self):
        svg_src = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 240" width="400" height="240">'
            '<polyline id="scan-poly" points="20,200 100,80 200,190" fill="none" stroke="#185a82"/>'
            '<path id="scan-path" d="M 20 180 L 100 60 L 200 175" fill="none" stroke="#b83a2d"/>'
            '<image href="embedded.png" x="0" y="0" width="10" height="10"/>'
            '<text id="multi" x="50" y="220"><tspan>Time</tspan><tspan> (s)</tspan></text>'
            '<text x="300" y="30">Smaple A</text>'
            '</svg>'
        )
        diag = analyze(svg=svg_src)
        self.assertEqual(diag["mode"], "diagnose_svg")
        self.assertEqual(diag["draft_diagnostics"]["embedded_raster_count"], 1)
        self.assertTrue(any("embedded_raster_detected" in w for w in diag["warnings"]))

        # Outlined text suspicion when zero <text> and >10 <path>
        outlined_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            + "".join(f'<path d="M {i} 0 L {i+1} 1"/>' for i in range(12))
            + "</svg>"
        )
        self.assertTrue(diagnose_svg(outlined_svg)["outlined_text_suspected"])

        # Unindexed rich <tspan> text must refuse silent overwrite
        with self.assertRaisesRegex(ValueError, "tspan_index"):
            edit_svg(svg=svg_src, repairs=[{"selector": "multi", "attribute": "text", "value": "2θ (°)"}])

        # Geometric attributes must be rejected
        with self.assertRaisesRegex(ValueError, "numeric geometry"):
            edit_svg(svg=svg_src, repairs=[{"selector": "scan-path", "attribute": "d", "value": "M 0 0 L 1 1"}])

        res = edit_svg(
            svg=svg_src,
            repairs=[
                {"id": "axis-unit", "selector": "multi", "tspan_index": 0, "attribute": "text", "value": "2θ"},
                {"id": "axis-deg", "selector": "multi", "tspan_index": 1, "attribute": "text", "value": " (°)"},
                {"id": "sample-typo", "match_text": "Smaple A", "attribute": "text", "value": "Sample A"},
            ],
        )
        self.assertTrue(res["geometry_locked"])
        self.assertEqual(len(res["issues"]), 3)
        fixed = ET.fromstring(res["svg"].encode("utf-8"))
        self.assertEqual(fixed.find(f".//{{{SVG_NS}}}polyline").get("points"), "20,200 100,80 200,190")
        self.assertEqual(fixed.find(f".//{{{SVG_NS}}}path").get("d"), "M 20 180 L 100 60 L 200 175")
        texts = ["".join(t.itertext()).strip() for t in fixed.iter(f"{{{SVG_NS}}}text")]
        self.assertIn("2θ (°)", texts)
        self.assertIn("Sample A", texts)

        # Ambiguous match_text must fail cleanly
        dup_svg = svg_src.replace("</svg>", '<text x="300" y="50">Smaple A</text></svg>')
        with self.assertRaisesRegex(ValueError, "expected 1 unique SVG text element"):
            edit_svg(svg=dup_svg, repairs=[{"match_text": "Smaple A", "attribute": "text", "value": "Sample A"}])

    def test_verify_trace_svg_across_multipanel_axes_and_figstudio_svg(self):
        # 1. Multi-panel Matplotlib-style axes_1 / axes_2 SVG
        mpl_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 400">'
            '<g id="axes_1">'
            '<g id="xtick_1"><use x="20" y="180"/><text x="20" y="195">10</text></g>'
            '<g id="xtick_2"><use x="220" y="180"/><text x="220" y="195">30</text></g>'
            '<g id="ytick_1"><use x="20" y="180"/><text x="10" y="180">0</text></g>'
            '<g id="ytick_2"><use x="20" y="80"/><text x="10" y="80">100</text></g>'
            '<g id="trace-top"><path d="M 20 175 L 120 130 L 220 170"/></g>'
            '</g>'
            '<g id="axes_2">'
            '<g id="xtick_1"><use x="20" y="380"/><text x="20" y="395">40</text></g>'
            '<g id="xtick_2"><use x="220" y="380"/><text x="220" y="395">60</text></g>'
            '<g id="ytick_1"><use x="20" y="380"/><text x="10" y="380">−10</text></g>'
            '<g id="ytick_2"><use x="20" y="280"/><text x="10" y="280">10</text></g>'
            '<g id="trace-bot"><path d="M 20 340 L 120 325 L 220 335"/></g>'
            '</g>'
            '</svg>'
        )
        checked = verify_trace_svg(
            mpl_svg,
            {
                "trace-top": ([10.0, 20.0, 30.0], [5.0, 50.0, 10.0]),
                "trace-bot": ([40.0, 50.0, 60.0], [-2.0, 1.0, -1.0]),
            },
        )
        self.assertEqual(set(checked), {"trace-top", "trace-bot"})
        self.assertTrue(checked["trace-top"]["matches"])
        self.assertTrue(checked["trace-bot"]["matches"])

        # 2. Real Figure Studio rendered XRD SVG round-trip verification
        doc = server.tool_figure_create({"journal_id": "nature-double", "title": "xrd", "dpi": 300})["doc"]
        doc = server.tool_figure_create_chart({
            "doc": doc,
            "template_id": "tpl-xrd",
            "transform": {"x": 15, "y": 12, "w": 130, "h": 80},
            "data": {"inline": {"columns": ["2θ (°)", "Intensity (counts)"], "rows": [[20.0, 10.0], [30.0, 90.0], [40.0, 25.0]]}},
        })["doc"]
        fs_svg = server.tool_figure_render({"doc": doc, "format": "svg"})["svg"]
        key = "raw|Intensity (counts)|s:Intensity (counts)"
        fs_check = verify_trace_svg(fs_svg, {key: ([20.0, 30.0, 40.0], [10.0, 90.0, 25.0])})
        self.assertIn(key, fs_check)
        self.assertTrue(fs_check[key]["matches"])

    def test_mcp_handler_and_tools_json_parity(self):
        built = tools_spec.build_tools_json()
        disk = json.loads((MCP_DIR / "tools.json").read_text(encoding="utf-8"))
        self.assertEqual(built, disk)
        self.assertIn("figure_xrd_analyze", server.HANDLERS)

        res = server.tool_figure_xrd_analyze({
            "table": {"columns": ["2θ", "Intensity"], "rows": [[20, 10], [30, 100], [40, 15]]},
        })
        self.assertTrue(res["ok"])
        self.assertEqual(res["result"]["recommended_template_id"], "tpl-xrd")

        with self.assertRaises(server.ToolError):
            server.tool_figure_xrd_analyze({"unknown_key": 1})

    def test_xrd_templates_mirror_minor_ticks_and_sticks(self):
        # Single-pattern tpl-xrd: four-side inward major + minor ticks, no gridlines
        doc1 = server.tool_figure_create({"journal_id": "nature-double", "title": "xrd1", "dpi": 300})["doc"]
        doc1 = server.tool_figure_create_chart({
            "doc": doc1,
            "template_id": "tpl-xrd",
            "transform": {"x": 12, "y": 10, "w": 130, "h": 80},
            "data": {"inline": {"columns": ["2θ (°)", "Intensity (counts)"], "rows": [[20, 12], [25, 110], [30, 18], [40, 65], [50, 14]]}},
        })["doc"]
        svg1 = server.tool_figure_render({"doc": doc1, "format": "svg"})["svg"]
        self.assertIn('data-chart-part="axis-tick-mirror-x"', svg1)
        self.assertIn('data-chart-part="axis-tick-mirror-y"', svg1)
        self.assertIn('data-chart-part="axis-tick-minor-x"', svg1)
        self.assertIn('data-chart-part="axis-tick-minor-y"', svg1)

        # Stacked tpl-xrd-stack: inline labels, hidden Y ticks (no right mirror ticks), top X mirror ticks + sticks
        analyzed = analyze(
            patterns=[
                {"id": "A", "label": "Pristine", "table": {"columns": ["2θ", "Intensity"], "rows": [[20, 10], [25.3, 100], [37.8, 35], [48.0, 42], [60, 12]]}, "normalization": "max100"},
                {"id": "B", "label": "Calcined 600 °C", "table": {"columns": ["2θ", "I"], "rows": [[20, 11], [27.4, 100], [36.1, 52], [54.3, 60], [60, 10]]}, "x": "2θ", "y": "I", "normalization": "max100"},
            ],
            reference_peaks=[
                {"angle": 25.3, "style": "stick", "intensity": 100, "phase": "Anatase", "card": "JCPDS 21-1272", "color": "#1F4E79"},
                {"angle": 48.0, "style": "stick", "intensity": 35, "phase": "Anatase", "card": "JCPDS 21-1272", "color": "#1F4E79"},
                {"angle": 27.4, "style": "stick", "intensity": 100, "phase": "Rutile", "card": "JCPDS 21-1276", "color": "#B83A2D"},
                {"angle": 54.3, "style": "stick", "intensity": 60, "phase": "Rutile", "card": "JCPDS 21-1276", "color": "#B83A2D"},
            ],
        )
        doc2 = server.tool_figure_create({"journal_id": "nature-double", "title": "xrd-stack", "dpi": 300})["doc"]
        doc2 = server.tool_figure_create_chart({
            "doc": doc2,
            "template_id": "tpl-xrd-stack",
            "transform": {"x": 12, "y": 10, "w": 150, "h": 95},
            "data": {"inline": analyzed["table"]},
        })["doc"]
        chart_id = next(el["id"] for el in doc2["elements"] if el["type"] == "chart")
        doc2 = server.tool_figure_apply_edits({
            "doc": doc2,
            "ops": [{
                "op": "set_chart_properties",
                "targets": [chart_id],
                "properties": {"references": analyzed["chart_references"]},
            }],
        })["doc"]
        svg2 = server.tool_figure_render({"doc": doc2, "format": "svg"})["svg"]
        self.assertIn('data-chart-part="axis-tick-mirror-x"', svg2)
        self.assertIn('data-chart-part="axis-tick-minor-x"', svg2)
        self.assertNotIn('data-chart-part="axis-tick-mirror-y"', svg2)
        self.assertIn('data-legend-pos="inline"', svg2)
        self.assertIn("JCPDS 21-1272", svg2)
        self.assertIn("JCPDS 21-1276", svg2)


if __name__ == "__main__":
    unittest.main()
