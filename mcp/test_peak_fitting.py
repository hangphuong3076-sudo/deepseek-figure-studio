import json
import threading
import math
import sys
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp" / "py"))
sys.path.insert(0, str(ROOT / "mcp"))

from fitting import fit_peaks, shirley_background
import instruments
import server


REFERENCES = ROOT / "presets" / "peak_references.json"
VAMAS = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "xylib_mjr9_116a.vms"


def _pv(x, center, fwhm, height, eta):
    dx = (x - center) / fwhm
    gaussian = np.exp(-4 * math.log(2) * dx ** 2)
    lorentzian = 1 / (1 + 4 * dx ** 2)
    return height * ((1 - eta) * gaussian + eta * lorentzian)


def _component(key, center, fwhm, height, eta, center_span=0.2):
    return {
        "id": key, "label": key, "shape": "pseudo_voigt",
        "center": {"value": center, "bounds": [center - center_span, center + center_span]},
        "fwhm": {"value": fwhm, "bounds": [0.4, 2.0]},
        "height": {"value": height, "bounds": [0, 500]},
        "eta": {"value": eta, "bounds": [0, 1]},
    }


class PeakFitTests(unittest.TestCase):
    def test_synthetic_overlapping_xps_peaks_recover_under_shirley_noise(self):
        rng = np.random.default_rng(15)
        x = np.linspace(280, 296, 801)
        truth = [
            (284.45, 0.75, 140, 0.22),
            (285.17, 0.95, 105, 0.38),
            (286.55, 1.10, 85, 0.48),
            (288.02, 1.35, 70, 0.32),
        ]
        baseline = 15 + 9 / (1 + np.exp(-(x - 287.5) * 1.2))
        noiseless = baseline + sum(_pv(x, *peak) for peak in truth)
        y = rng.poisson(noiseless * 16).astype(float) / 16
        components = [
            _component("p%d" % i, c + 0.015, w * 1.02, h * 0.98, eta)
            for i, (c, w, h, eta) in enumerate(truth, 1)
        ]
        for component, peak in zip(components, truth):
            component["eta"] = {
                "value": peak[3], "bounds": [peak[3], peak[3]], "fixed": True
            }
        result = fit_peaks(x, y, {
            "window": [280, 296], "background": "shirley",
            "endpoint_points": 5, "components": components,
        })
        self.assertTrue(result["converged"], result["message"])
        for actual, expected in zip(result["components"], truth):
            self.assertLessEqual(abs(actual["center"] - expected[0]), 0.03)
            self.assertLessEqual(abs(actual["fwhm"] - expected[1]) / expected[1], 0.05)
            expected_area = expected[2] * (
                (1 - expected[3]) * expected[1] * math.sqrt(math.pi) /
                (2 * math.sqrt(math.log(2))) +
                expected[3] * math.pi * expected[1] / 2)
            self.assertLessEqual(abs(actual["area"] - expected_area) / expected_area, 0.05)
        self.assertEqual(len(result["background"]), len(result["x"]))

    def test_doublet_and_parameter_ties_are_exact(self):
        x = np.linspace(0, 10, 401)
        y = 3 + _pv(x, 5.0, 0.8, 100, 0.3) + _pv(x, 6.18, 0.8, 50, 0.3)
        first = _component("s2p3", 4.98, 0.9, 95, 0.4, 0.3)
        second = _component("s2p1", 6.12, 1.1, 42, 0.6, 0.3)
        result = fit_peaks(x, y, {
            "window": [0, 10], "background": "none",
            "components": [first, second],
            "constraints": [{
                "type": "doublet", "reference": "s2p3", "component": "s2p1",
                "splitting_eV": 1.18, "area_ratio": 2, "shared_fwhm": True,
            }],
        })
        a, b = result["components"]
        self.assertAlmostEqual(b["center"] - a["center"], 1.18, places=12)
        self.assertAlmostEqual(a["fwhm"], b["fwhm"], places=12)
        self.assertAlmostEqual(a["eta"], b["eta"], places=12)
        self.assertAlmostEqual(b["area"] / a["area"], 2.0, places=10)

        tied = fit_peaks(x, y, {
            "window": [0, 10], "background": "none",
            "components": [first, second],
            "constraints": [{
                "type": "tie", "component": "s2p1", "reference": "s2p3",
                "parameter": "fwhm", "ratio": 1.5,
            }],
        })
        self.assertAlmostEqual(
            tied["components"][1]["fwhm"] / tied["components"][0]["fwhm"],
            1.5, places=12)

    def test_raman_d_g_height_and_area_ratios(self):
        x = np.linspace(1000, 1900, 901)
        y = 5 + 0.003 * x + _pv(x, 1345, 95, 110, 1) + _pv(x, 1592, 75, 80, 1)
        result = fit_peaks(x, y, {
            "window": [1000, 1900], "background": "linear",
            "components": [
                {"id": "D", "label": "D", "shape": "lorentzian",
                 "center": {"value": 1348, "bounds": [1330, 1360]},
                 "fwhm": {"value": 100, "bounds": [30, 150]},
                 "height": {"value": 100, "bounds": [0, 200]},
                 "eta": {"value": 1, "bounds": [1, 1], "fixed": True}},
                {"id": "G", "label": "G", "shape": "lorentzian",
                 "center": {"value": 1590, "bounds": [1570, 1610]},
                 "fwhm": {"value": 80, "bounds": [20, 120]},
                 "height": {"value": 75, "bounds": [0, 200]},
                 "eta": {"value": 1, "bounds": [1, 1], "fixed": True}},
            ],
        })
        d, g = result["components"]
        self.assertLessEqual(abs(d["height"] / g["height"] - 110 / 80) / (110 / 80), 0.03)
        self.assertLessEqual(abs(d["area"] / g["area"] - (110 * 95) / (80 * 75)) /
                             ((110 * 95) / (80 * 75)), 0.03)

    def test_real_vamas_c1s_smoke_and_independent_shirley(self):
        if not VAMAS.is_file():
            self.skipTest("xylib VAMAS C 1s fixture absent; see docs/optimization/instruments/COVERAGE.md")
        dataset = instruments.read(VAMAS.read_bytes(), VAMAS.name)
        raw_text = VAMAS.read_text(encoding="latin-1")
        self.assertIn("C 1s/8", raw_text)
        block = next((item for item in dataset["blocks"]
                      if item["label"] == "C" and len(item["rows"]) == 231), None)
        self.assertIsNotNone(block, "VAMAS C 1s raw header must map to the C block")
        x_index = next(i for i, col in enumerate(block["columns"]) if col["role"] == "x")
        y_index = next(i for i, col in enumerate(block["columns"]) if col["role"] == "y")
        x = np.asarray([row[x_index] for row in block["rows"]])
        y = np.asarray([row[y_index] for row in block["rows"]])
        center = float(x[np.argmax(y)])
        peak = _component("C-C", center, 1.2, float(np.max(y)), 0.4, 1.0)
        peak["height"]["bounds"] = [0, float(np.max(y)) * 2]
        result = fit_peaks(x, y, {
            "window": [float(np.min(x)), float(np.max(x))], "background": "shirley",
            "components": [peak],
        })
        self.assertGreater(result["r_squared"], 0.5)

        order = np.argsort(x)
        sx, sy = x[order], y[order]
        n = 5
        y0, y1 = float(np.mean(sy[:n])), float(np.mean(sy[-n:]))
        ref = np.linspace(y0, y1, len(sy))
        tol = 1e-6 * max(float(np.max(np.abs(sy))), 1.0)
        for _ in range(50):
            r = sy - ref
            integ = np.zeros(len(sy))
            for i in range(1, len(sy)):
                integ[i] = integ[i - 1] + (r[i - 1] + r[i]) * (sx[i] - sx[i - 1]) / 2
            if abs(integ[-1]) < 1e-14:
                nxt = np.linspace(y0, y1, len(sy))
            else:
                nxt = y0 + (y1 - y0) * integ / integ[-1]
            delta = float(np.max(np.abs(nxt - ref)))
            ref = nxt
            if delta < tol:
                break
        actual, _, _ = shirley_background(sx, sy)
        max_abs = float(np.max(np.abs(actual - ref)))
        print("independent Shirley max abs difference: %.12g" % max_abs)
        self.assertLess(max_abs, 1e-8)
        print("VAMAS C 1s smoke-fit R2: %.8f" % result["r_squared"])

    def test_reference_schema_preserves_required_templates_and_sources(self):
        raw = json.loads(REFERENCES.read_text(encoding="utf-8"))
        required = {
            "xps-c1s-carbon", "xps-n1s-ndoped-carbon", "xps-o1s-oxide-carbon",
            "xps-s2p-doped-carbon", "xps-transition-metal-2p",
            "raman-carbon-dg", "raman-carbon-five-band",
        }
        templates = {item["id"]: item for item in raw["templates"]}
        self.assertTrue(required.issubset(templates))
        for item in templates.values():
            self.assertTrue(item.get("sources"))
            self.assertTrue(all(source in raw["sources"] for source in item["sources"]))
            self.assertTrue(item.get("components") or item["id"] == "xps-transition-metal-2p")

    def test_viewer_peak_fit_api(self):
        sys.path.insert(0, str(ROOT / "mcp"))
        import viewer
        server = ThreadingHTTPServer(("127.0.0.1", 0), viewer.ViewerHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        x = np.linspace(0, 10, 101)
        y = 4 + _pv(x, 5, 0.8, 20, 0.3)
        payload = json.dumps({
            "x": x.tolist(), "y": y.tolist(),
            "spec": {"window": [0, 10], "background": "none",
                     "components": [_component("p", 5, 0.9, 18, 0.3)]},
        }).encode("utf-8")
        request = urllib.request.Request(
            "http://127.0.0.1:%d/api/fit/peaks" % server.server_address[1],
            data=payload, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                result = json.loads(response.read().decode("utf-8"))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)
        self.assertTrue(result["ok"], result)
        self.assertAlmostEqual(result["result"]["components"][0]["center"], 5, places=2)

    def test_mcp_peak_fit_writeback_uses_validated_chart_data(self):
        x = np.linspace(0, 10, 101)
        y = 4 + _pv(x, 5, 0.8, 20, 0.3)
        rows = [[float(a), float(b)] for a, b in zip(x, y)]
        base = server.tool_figure_create({"title": "peak-fit test"})["doc"]
        made = server.tool_figure_create_chart({
            "doc": base, "chart_type": "line",
            "data": {"inline": {"columns": ["x", "y"], "rows": rows}},
            "mapping": {"x": "x", "y": "y"}})
        chart = next(item for item in made["doc"]["elements"] if item["type"] == "chart")
        doc = server.tool_figure_apply_edits({"doc": made["doc"], "ops": [{
            "op": "set_chart_properties", "targets": [chart["id"]],
            "properties": {"characterization": {"technique": "XPS"}}}]})["doc"]
        written = server.tool_figure_fit_peaks({
            "doc": doc, "chart_id": chart["id"], "approved": True,
            "x_column": "x", "y_column": "y",
            "spec": {"window": [0, 10], "background": "none",
                     "components": [_component("p", 5, 0.9, 18, 0.3)]}})
        fitted = next(item for item in written["doc"]["elements"]
                      if item["id"] == chart["id"])["chart"]
        columns, fitted_rows = (fitted["data"]["inline"]["columns"],
                                fitted["data"]["inline"]["rows"])
        self.assertIn("Envelope", columns)
        self.assertEqual(fitted["characterization"]["peak_annotations"], [])
        self.assertEqual(
            fitted["presentation"]["legend"]["position"], "inside-tl")
        self.assertLessEqual(
            fitted["presentation"]["legend"]["fontSizePt"], 5)
        self.assertAlmostEqual(
            fitted_rows[50][columns.index("Component: p")],
            fitted_rows[50][columns.index("Background")] +
            written["result"]["components"][0]["curve"][50])


if __name__ == "__main__":
    unittest.main()
