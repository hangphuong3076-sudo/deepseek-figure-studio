"""XPS v1.8 acceptance tests; synthetic data only."""
import copy
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from test_peak_fitting import _component, _pv
from fitting import fit_peaks
from fitting.peaks import _curve, _area_factor
import numpy as np
from scipy.integrate import trapezoid


class LATests(unittest.TestCase):
    def setUp(self):
        self.x = np.linspace(-5, 8, 521)
        self.params = dict(center=0, fwhm=0.7, height=100, eta=0.5,
                           alpha=1.5, beta=0.65, gauss_fwhm=0.45)
        self.metal = dict(id="metal", shape="la", _window_x=self.x)

    def spec(self):
        metal = _component("metal", 0.02, 0.72, 95, 0.5, 0.3)
        metal.update(shape="la", alpha=1.4, beta=0.7, gauss_fwhm=0.5)
        oxide = _component("oxide", 1.32, 0.9, 30, 0.35, 0.3)
        oxide["eta"]["fixed"] = True
        return dict(background="none", components=[metal, oxide])

    def test_la_oxide_fraction_and_window_area(self):
        # Independent quadrature on a finer grid, including Gaussian broadening.
        grid = np.arange(-20, 23, 0.002)
        dx = grid
        base = (1 / (1 + 4 * (dx / 0.7)**2)) ** np.where(dx <= 0, 1.5, 0.65)
        kernel_x = np.arange(-2, 2.002, 0.002)
        kernel = np.exp(-4*np.log(2)*(kernel_x / 0.45)**2)
        broadened = np.convolve(base, kernel / kernel.sum(), mode="same")
        metal = np.interp(self.x, grid, broadened / broadened.max()) * 100
        oxide = _pv(self.x, 1.3, 0.9, 30, 0.35)
        # Existing symmetric shapes retain their whole-line area convention.
        oxide_area = 30 * _area_factor({"shape": "pseudo_voigt"}, dict(fwhm=0.9, eta=0.35))
        expected = oxide_area / (trapezoid(metal, self.x) + oxide_area) * 100
        y = metal + oxide + np.random.default_rng(18).normal(0, 0.2, len(self.x))
        start = time.perf_counter()
        result = fit_peaks(self.x, y, self.spec())
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 2, "single LA region runtime")
        error = abs(result["components"][1]["area_percent"] - expected)
        symmetric = self.spec()
        symmetric["components"][0]["shape"] = "pseudo_voigt"
        wrong = fit_peaks(self.x, y, symmetric)
        self.assertLess(error, 3)
        self.assertLess(error, abs(wrong["components"][1]["area_percent"] - expected))
        factor = _area_factor(self.metal, self.params)
        integrated = trapezoid(_curve(self.metal, self.params, self.x), self.x) / 100
        self.assertLess(abs(factor / integrated - 1), 0.01)
        self.assertTrue(all(k in result["components"][0]["standard_errors"]
                            for k in ("alpha", "beta", "gauss_fwhm")))

    def test_la_fixed_and_shared_shape(self):
        spec = self.spec()
        a, b = spec["components"]
        a["alpha"] = {"value": 1.5, "fixed": True}
        a["beta"] = {"value": 0.65, "fixed": True}
        a["gauss_fwhm"] = {"value": 0.45, "fixed": True}
        b.update(shape="la", alpha=1.5, beta=0.65, gauss_fwhm=0.45)
        spec["constraints"] = [{"type": "relation", "reference": "metal", "component": "oxide",
                                "parameter": k, "op": "*", "value": 1}
                               for k in ("alpha", "beta", "gauss_fwhm")]
        y = _curve(self.metal, self.params, self.x) + _curve(
            self.metal, dict(self.params, center=1.3, height=30, fwhm=0.9), self.x)
        result = fit_peaks(self.x, y, spec)
        for k in ("alpha", "beta", "gauss_fwhm"):
            self.assertEqual(result["components"][0][k], self.params[k])
            self.assertEqual(result["components"][1][k], self.params[k])

    def test_calibration_http_roundtrip(self):
        import viewer
        with tempfile.TemporaryDirectory() as tmp, patch.object(viewer.FIGPATHS, "data_dir", return_value=Path(tmp)):
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), viewer.ViewerHandler)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            url = "http://127.0.0.1:%d/api/xps/shape-calibrations" % httpd.server_address[1]
            def request(method, body=None):
                req = urllib.request.Request(url, method=method,
                    data=json.dumps(body).encode() if body is not None else None,
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req) as response:
                    return json.load(response)
            try:
                created = request("POST", dict(region="pt 4f", component="Pt", shape="la",
                    params={k: v for k,v in self.params.items() if k not in ("center", "height")},
                    pass_energy=None, instrument=None, source="synthetic"))["calibration"]
                self.assertEqual(created["region"], "Pt4f")
                self.assertEqual(request("GET")["calibrations"], [created])
                spec = self.spec()
                for key, value in created["params"].items():
                    spec["components"][0][key] = {"value": value, "fixed": True}
                fitted = fit_peaks(self.x, _curve(self.metal, self.params, self.x), spec)
                for key,value in created["params"].items():
                    self.assertEqual(fitted["components"][0][key], value)
                request("DELETE", {"id": created["id"]})
                self.assertEqual(request("GET")["calibrations"], [])
                self.assertTrue((Path(tmp) / "xps_shape_calibrations.json").exists())
            finally:
                httpd.shutdown(); httpd.server_close(); thread.join(3)
