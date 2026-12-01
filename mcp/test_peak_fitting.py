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


def _split_pv(x, center, fwhm_low, fwhm_high, height, eta):
    widths = np.where(x < center, fwhm_low, fwhm_high)
    dx = (x - center) / widths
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

    def test_relation_exact_and_bounded_center_width_area(self):
        x = np.linspace(0, 10, 501)
        y = 2 + _pv(x, 5, 0.8, 100, 0.3) + _pv(x, 6.2, 0.8, 50, 0.3)
        first, second = _component("A", 5, 0.9, 90, 0.4), _component("B", 6.2, 1.1, 40, 0.6)
        exact = fit_peaks(x, y, {"window": [0, 10], "background": "none",
            "components": [first, second], "constraints": [
                {"type": "relation", "component": "B", "reference": "A",
                 "parameter": "center", "op": "+", "value": 1.2},
                {"type": "relation", "component": "B", "reference": "A",
                 "parameter": "fwhm", "op": "*", "value": 1},
                {"type": "relation", "component": "B", "reference": "A",
                 "parameter": "area", "op": "*", "value": 0.5},
            ]})
        a, b = exact["components"]
        self.assertAlmostEqual(b["center"] - a["center"], 1.2, places=10)
        self.assertAlmostEqual(b["fwhm"] / a["fwhm"], 1, places=10)
        self.assertAlmostEqual(b["area"] / a["area"], 0.5, places=8)
        self.assertAlmostEqual(b["effective_relations"][1]["effective_value"], 1, places=10)

        bounded = fit_peaks(x, y, {"window": [0, 10], "background": "none",
            "components": [first, second], "constraints": [
                {"type": "relation", "component": "B", "reference": "A",
                 "parameter": "center", "op": "+", "value": 1.2, "tolerance": 0.1},
                {"type": "relation", "component": "B", "reference": "A",
                 "parameter": "fwhm", "op": "*", "value": 1, "tolerance": 0.2},
                {"type": "relation", "component": "B", "reference": "A",
                 "parameter": "area", "op": "*", "value": 0.5, "tolerance": 0.1},
            ]})
        a, b = bounded["components"]
        self.assertLessEqual(abs((b["center"] - a["center"]) - 1.2), 0.1 + 1e-8)
        self.assertLessEqual(abs(b["fwhm"] / a["fwhm"] - 1), 0.2 + 1e-8)
        self.assertLessEqual(abs(b["area"] / a["area"] - 0.5), 0.1 + 1e-8)

    def test_relation_rejects_cycles_and_repeated_parameter(self):
        x = np.linspace(0, 10, 101)
        y = 1 + _pv(x, 4, 1, 20, 0.4) + _pv(x, 6, 1, 10, 0.4)
        components = [_component("A", 4, 1, 20, 0.4), _component("B", 6, 1, 10, 0.4)]
        base = {"window": [0, 10], "background": "none", "components": components}
        cycle = [dict(type="relation", component="A", reference="B", parameter="fwhm", op="*", value=1),
                 dict(type="relation", component="B", reference="A", parameter="fwhm", op="*", value=1)]
        with self.assertRaisesRegex(ValueError, "循环依赖"):
            fit_peaks(x, y, dict(base, constraints=cycle))
        with self.assertRaisesRegex(ValueError, "自引用"):
            fit_peaks(x, y, dict(base, constraints=[dict(
                type="relation", component="A", reference="A",
                parameter="center", op="+", value=0)]))
        duplicate = [dict(type="relation", component="B", reference="A", parameter="center", op="+", value=2),
                     dict(type="relation", component="B", reference="A", parameter="center", op="+", value=2)]
        with self.assertRaisesRegex(ValueError, "重复约束"):
            fit_peaks(x, y, dict(base, constraints=duplicate))

    def test_many_relation_tied_components_converge_with_expanded_budget(self):
        x = np.linspace(0, 12, 1201)
        y = np.full_like(x, 3.0)
        components, constraints = [], []
        for index, center in enumerate(np.linspace(1, 11, 6)):
            first_id, second_id = "a%d" % index, "b%d" % index
            height = 70 - index * 4
            y += _pv(x, center, 0.42, height, 0.25)
            y += _pv(x, center + 0.13, 0.42, height * 0.45, 0.25)
            components.extend([
                _component(first_id, center + 0.02, 0.48, height * 0.9, 0.35, 0.2),
                _component(second_id, center + 0.15, 0.52, height * 0.4, 0.45, 0.2),
            ])
            constraints.extend([
                {"type": "relation", "component": second_id, "reference": first_id,
                 "parameter": "center", "op": "+", "value": 0.13},
                {"type": "relation", "component": second_id, "reference": first_id,
                 "parameter": "fwhm", "op": "*", "value": 1},
                {"type": "relation", "component": second_id, "reference": first_id,
                 "parameter": "area", "op": "*", "value": 0.45},
            ])
        result = fit_peaks(x, y, {"window": [0, 12], "background": "none",
            "components": components, "constraints": constraints})
        self.assertEqual(len(result["components"]), 12)
        self.assertTrue(result["converged"], result["message"])
        self.assertLessEqual(result["nfev"], 20000)
        self.assertEqual(result["nfev"], result["iterations"])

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
        self.assertNotIn("eta", d["bounds_hit"])
        self.assertNotIn("eta", g["bounds_hit"])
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
        evidence_types = {"compilation", "paper", "extract", "single_paper"}
        for item in templates.values():
            self.assertTrue(item.get("sources"), item["id"])
            self.assertTrue(all(source in raw["sources"] for source in item["sources"]),
                            item["id"])
            components = item.get("components") or []
            if item.get("guidance_only"):
                self.assertFalse(components, item["id"])
            else:
                self.assertTrue(components, item["id"])
            window = item.get("window_eV") or item.get("window_cm1")
            center_key = "center_eV" if "window_eV" in item else "center_cm1"
            for component in components:
                component_sources = component.get("sources", item["sources"])
                self.assertTrue(component_sources, (item["id"], component["label"]))
                self.assertTrue(
                    all(source in raw["sources"] for source in component_sources),
                    (item["id"], component["label"]))
                if component.get("evidence") is not None:
                    self.assertIn(component["evidence"], evidence_types,
                                  (item["id"], component["label"]))
                if isinstance(component.get("doublet"), dict):
                    doublet = component["doublet"]
                    ratio = doublet.get("area_ratio")
                    self.assertEqual(len(ratio), 2, (item["id"], component["label"]))
                    self.assertTrue(all(value > 0 for value in ratio),
                                    (item["id"], component["label"]))
                    self.assertGreater(doublet.get("splitting_eV", 0), 0,
                                       (item["id"], component["label"]))
                elif component.get("doublet") is True:
                    self.assertTrue(item.get("doublet"),
                                    (item["id"], component["label"]))
                centers = component[center_key]
                self.assertGreaterEqual(centers[0], window[0],
                                        (item["id"], component["label"]))
                self.assertLessEqual(centers[1], window[1],
                                     (item["id"], component["label"]))
            if item.get("doublet"):
                self.assertIsInstance(item["doublet"], dict, item["id"])
            doublets = ([item["doublet"]] if isinstance(item.get("doublet"), dict) else [])
            doublets.extend(component["doublet"] for component in components
                            if isinstance(component.get("doublet"), dict))
            for doublet in doublets:
                ratio = doublet.get("area_ratio")
                self.assertIsInstance(ratio, list, item["id"])
                self.assertEqual(len(ratio), 2, item["id"])
                self.assertTrue(all(value > 0 for value in ratio), item["id"])
                splitting = doublet.get("splitting_eV")
                if splitting is not None:
                    self.assertGreater(splitting, 0, item["id"])
                else:
                    self.assertEqual(doublet.get("splitting_from"),
                                     "doublet_rules.splitting_eV", item["id"])
                    self.assertTrue(raw["doublet_rules"]["splitting_eV"], item["id"])

    def test_synthetic_pt4f_template_fit_recovers_centers_and_doublet_ratio(self):
        raw = json.loads(REFERENCES.read_text(encoding="utf-8"))
        template = next(item for item in raw["templates"]
                        if item["id"] == "xps-pt4f-supported")
        doublet = template["doublet"]
        x = np.linspace(*template["window_eV"], 1701)
        baseline = 12 + 18 / (1 + np.exp(-(x - 76.0) * 1.8))
        noiseless = baseline.copy()
        for component, center, height, fwhm_low, fwhm_high, eta in (
                (template["components"][0], 71.1, 180, 0.72, 0.92, 0.28),
                (template["components"][1], 72.6, 105, 0.95, 0.95, 0.38)):
            partner_center = center + doublet["splitting_eV"]
            if component["shape"] == "asymmetric":
                main = _split_pv(x, center, fwhm_low, fwhm_high, height, eta)
                partner = _split_pv(x, partner_center, fwhm_low, fwhm_high,
                                    height * doublet["area_ratio"][1] /
                                    doublet["area_ratio"][0], eta)
            else:
                width = sum(component["fwhm_eV"]) / 2
                main = _pv(x, center, width, height, eta)
                partner = _pv(x, partner_center, width,
                              height * doublet["area_ratio"][1] /
                              doublet["area_ratio"][0], eta)
            noiseless += main + partner
        y = noiseless + np.random.default_rng(4317).normal(0, 1.0, len(x))

        fit_components, constraints = [], []
        for index, source in enumerate(template["components"][:2]):
            first_id = "pt%d-4f7" % index
            second_id = "pt%d-4f5" % index
            center_range = source["center_eV"]
            width_range = source["fwhm_eV"]
            asymmetric = source["shape"] == "asymmetric"
            shape = "split_pseudo_voigt" if asymmetric else "pseudo_voigt"
            width_start = sum(width_range) / 2
            first = {
                "id": first_id, "label": source["label"], "shape": shape,
                "center": {"value": sum(center_range) / 2,
                           "bounds": center_range},
                "fwhm": {"value": width_start, "bounds": width_range},
                "height": {"value": 150 if index == 0 else 90,
                           "bounds": [0, 400]},
                "eta": {"value": 0.4, "bounds": [0, 1]},
            }
            if asymmetric:
                first["fwhm_low"] = {"value": 0.78, "bounds": width_range}
                first["fwhm_high"] = {"value": 0.88, "bounds": width_range}
            fit_components.append(first)
            second = {
                "id": second_id, "label": source["label"] + " 1/2",
                "shape": shape,
                "center": {"value": sum(center_range) / 2 +
                           doublet["splitting_eV"],
                           "bounds": [value + doublet["splitting_eV"]
                                      for value in center_range]},
                "fwhm": {"value": width_start, "bounds": width_range},
                "height": {"value": 100, "bounds": [0, 400]},
                "eta": {"value": 0.4, "bounds": [0, 1]},
            }
            if asymmetric:
                second["fwhm_low"] = {"value": 0.78, "bounds": width_range}
                second["fwhm_high"] = {"value": 0.88, "bounds": width_range}
            fit_components.append(second)
            constraints.append({
                "type": "doublet", "reference": first_id, "component": second_id,
                "splitting_eV": doublet["splitting_eV"],
                "area_ratio": doublet["area_ratio"][1] /
                              doublet["area_ratio"][0],
                "shared_fwhm": True,
            })

        result = fit_peaks(x, y, {
            "window": template["window_eV"], "background": "shirley",
            "endpoint_points": 8, "components": fit_components,
            "constraints": constraints,
        })
        self.assertTrue(result["converged"], result["message"])
        self.assertLessEqual(abs(result["components"][0]["center"] - 71.1), 0.1)
        self.assertLessEqual(abs(result["components"][2]["center"] - 72.6), 0.1)
        expected_ratio = doublet["area_ratio"][1] / doublet["area_ratio"][0]
        for primary, partner in ((0, 1), (2, 3)):
            ratio = (result["components"][partner]["area"] /
                     result["components"][primary]["area"])
            self.assertLessEqual(abs(ratio / expected_ratio - 1), 0.1)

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
