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
        self.assertEqual(result['relation_conflicts'], [])
        # Point estimates captured at 7d7a923 for this existing no-conflict case.
        np.testing.assert_array_equal(
            [[c[k] for k in ('center', 'fwhm', 'height', 'eta', 'area', 'area_percent')]
             for c in result['components']],
            [[2.179191115994029e-15, .7000000000000123, 99.99999999999991, .5,
              154.92653912602955, 74.28281995523763],
             [1.3000000000000078, .899999999999981, 29.99999999999983, .35,
              53.63654345401699, 25.717180044762365]])

    def test_la_mc_batch_jacobian_matches_residual_derivatives(self):
        from fitting.peaks import _fit_problem
        spec = self.spec()
        y = _curve(self.metal, self.params, self.x) + _pv(self.x, 1.3, .9, 30, .35)
        problem = _fit_problem(self.x, y, spec)
        q = problem['initial']
        actual = problem['mc_jacobian'](q)
        expected = []
        for i, value in enumerate(q):
            step = 1e-6 * max(1, abs(value))
            lo, hi = q.copy(), q.copy()
            lo[i] -= step; hi[i] += step
            expected.append((problem['residual'](hi) - problem['residual'](lo)) / (2*step))
        np.testing.assert_allclose(actual, np.asarray(expected).T, rtol=2e-4, atol=2e-4)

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
                for label, canonical in [("C", "C1s"), ("Pt 4f7/2", "Pt4f")]:
                    record = request("POST", dict(region=label, component="reference", shape="la",
                        params={k: v for k,v in self.params.items() if k not in ("center", "height")}))["calibration"]
                    self.assertEqual(record["region"], canonical)
                    request("DELETE", {"id": record["id"]})
            finally:
                httpd.shutdown(); httpd.server_close(); thread.join(3)


class GlobalTests(unittest.TestCase):
    def synthetic(self):
        x = np.linspace(-4, 6, 401)
        spec = {"background": "none", "components": [
            _component("a", 0, 0.95, 100, 0.3, 0.5),
            _component("b", 1.1, 0.95, 12, 0.3, 0.5)]}
        for c in spec["components"]:
            c["eta"]["fixed"] = True
        rng = np.random.default_rng(29)
        datasets, areas = [], []
        for i,(shift, height, weak) in enumerate([(-0.12, 120, 8), (0.05, 80, 7), (0.16, 160, 10)]):
            y = _pv(x, shift, 0.9, height, 0.3) + _pv(x, 1.1+shift, 0.9, weak, 0.3)
            y += rng.normal(0, 0.7, len(x))
            datasets.append(dict(id=str(i), x=x.tolist(), y=y.tolist()))
            areas.append(weak * _area_factor({"shape": "pseudo_voigt"}, dict(fwhm=0.9, eta=0.3)))
        return datasets, spec, areas

    def test_global_shared_width_offsets_and_weak_area(self):
        from fitting import fit_peaks_global
        datasets, spec, areas = self.synthetic()
        independent = [fit_peaks(d["x"],d["y"],spec) for d in datasets]
        self.assertEqual(independent[0]['relation_conflicts'], [])
        np.testing.assert_array_equal(
            [[c[k] for k in ('center', 'fwhm', 'height', 'eta', 'area', 'area_percent')]
             for c in independent[0]['components']],
            [[-.11835972708096403, .9010849242444179, 120.1561056323143, .3,
              131.696966834089, 93.95826683749233],
             [1.0037228055800365, .855613499165531, 8.13692818700568, .3,
              8.468418572464433, 6.041733162507676]])
        joint = fit_peaks_global(datasets,spec,{})
        actual = list(joint["results"].values())
        self.assertTrue(joint["quality"]["converged"])
        for result in actual:
            self.assertEqual(set(result),set(independent[0]))
            for c in result["components"]:
                self.assertLess(abs(c["fwhm"] / 0.9 - 1),0.02)
        self.assertAlmostEqual(actual[0]["components"][1]["center"] - actual[0]["components"][0]["center"],
                               actual[2]["components"][1]["center"] - actual[2]["components"][0]["center"],places=10)
        error = lambda results: np.sqrt(np.mean([(r["components"][1]["area"] - a)**2 for r,a in zip(results,areas)]))
        self.assertLess(error(actual),error(independent))
        unshared = fit_peaks_global(datasets,spec,dict(share_fwhm=False,share_shape=False,share_offsets=False))
        for d,r in zip(datasets,independent):
            np.testing.assert_allclose(unshared["results"][d["id"]]["envelope"],r["envelope"],rtol=1e-5,atol=1e-4)

    def test_correlations_overlap_vs_separated(self):
        x = np.linspace(-5,9,501)
        for gap,expected in [(0.3,True),(3,False)]:
            spec = {"background":"none", "components":[_component("a",0,1,100,0.3),_component("b",gap,1,50,0.3)]}
            for c in spec["components"]: c["eta"]["fixed"]=True
            y = _pv(x,0,1,100,0.3)+_pv(x,gap,1,50,0.3)+np.random.default_rng(7).normal(0,0.1,len(x))
            result = fit_peaks(x,y,spec)
            pairs=[c for c in result["correlations"] if c["a"]=="a.area" and c["b"]=="b.area"]
            self.assertEqual(bool(pairs),expected)
            if not expected: self.assertEqual(result["correlations"],[])

    def test_mc_finite_positive_and_repeatable(self):
        datasets,spec,_ = self.synthetic()
        spec["uncertainty"]={"monte_carlo":20,"seed":38}
        d=datasets[0]
        a,b=[fit_peaks(d["x"],d["y"],spec) for _ in range(2)]
        self.assertEqual(a["uncertainty"]["completed"],20)
        for ca,cb in zip(a["components"],b["components"]):
            for key in ("center_sd","fwhm_sd","area_pct_sd"):
                self.assertTrue(np.isfinite(ca[key]) and ca[key]>0)
                self.assertEqual(ca[key],cb[key])

    def test_global_http_and_mc_constraints(self):
        from fitting import fit_peaks_global
        import server
        datasets,spec,_=self.synthetic()
        spec["constraints"]=[{"type":"relation","reference":"a","component":"b","parameter":"fwhm","op":"*","value":1}]
        spec["uncertainty"]={"monte_carlo":3,"seed":9}
        result=server.tool_figure_fit_peaks_global(dict(datasets=datasets,spec=spec))["result"]
        for fitted in result["results"].values():
            self.assertEqual(fitted["uncertainty"]["completed"],3)
            self.assertGreater(fitted["components"][1]["area_pct_sd"],0)
            self.assertEqual(fitted["components"][0]["fwhm"],fitted["components"][1]["fwhm"])
        import viewer
        httpd=ThreadingHTTPServer(("127.0.0.1",0),viewer.ViewerHandler)
        thread=threading.Thread(target=httpd.serve_forever,daemon=True);thread.start()
        try:
            req=urllib.request.Request("http://127.0.0.1:%d/api/fit/peaks-global"%httpd.server_address[1],
                data=json.dumps(dict(datasets=datasets,spec=spec)).encode(),headers={"Content-Type":"application/json"})
            with urllib.request.urlopen(req) as response: payload=json.load(response)
            self.assertTrue(payload["ok"])
            self.assertEqual(len(payload["result"]["results"]),3)
        finally:
            httpd.shutdown();httpd.server_close();thread.join(3)

    def test_global_la_mc_batch_matches_scalar_differences(self):
        from fitting import fit_peaks_global
        from fitting.peaks import _solve
        x = np.linspace(-4, 6, 101)
        metal = _component('a', 0, .9, 50, .3, .4)
        metal.update(shape='la', alpha={'value': 1.4, 'fixed': True},
                     beta={'value': .8, 'fixed': True}, gauss_fwhm={'value': .5, 'fixed': True})
        satellite = _component('b', 3, .9, 12, .3, .1)
        satellite['eta']['fixed'] = True
        spec = {'background': 'none', 'components': [metal, satellite],
                'constraints': [{'type': 'relation', 'component': 'b', 'reference': 'a',
                                 'parameter': 'center', 'op': '+', 'value': 3}],
                'uncertainty': {'monte_carlo': 3, 'seed': 45}}
        datasets = []
        for i, shift in enumerate((0, -.25)):
            values = dict(center=shift, fwhm=.9, height=50, eta=.3,
                          alpha=1.4, beta=.8, gauss_fwhm=.5)
            y = _curve({'shape': 'la'}, values, x) + _pv(x, max(2.9, 3+shift), .9, 12, .3)
            datasets.append({'id': str(i), 'x': x, 'y': y + .1*np.sin(x*37+i)})
        batch_calls = []
        def solve(problem, initial=None, deadline=None, residual=None, max_nfev=None):
            if initial is not None:
                self.assertTrue(callable(problem['mc_jacobian']))
                batch_calls.append(initial)
                problem = dict(problem, mc_jacobian='2-point')
            return _solve(problem, initial, deadline, residual, max_nfev)
        batched = fit_peaks_global(datasets, spec)
        with patch('fitting.peaks._solve', side_effect=solve):
            scalar = fit_peaks_global(datasets, spec)
        self.assertEqual(len(batch_calls), 3)
        for id_, fitted in batched['results'].items():
            expected = scalar['results'][id_]
            self.assertEqual(fitted['uncertainty']['completed'], 3)
            self.assertEqual(fitted['uncertainty']['converged'], expected['uncertainty']['converged'])
            self.assertEqual(fitted['relation_conflicts'], expected['relation_conflicts'])
            for a, b in zip(fitted['components'], expected['components']):
                for key in ('center', 'fwhm', 'height', 'area', 'area_percent'):
                    self.assertEqual(a[key], b[key])
                for key in ('center_sd', 'fwhm_sd', 'area_pct_sd'):
                    np.testing.assert_allclose(a[key], b[key], rtol=2e-3, atol=1e-6)

    def test_mc_time_limit_also_applies_when_all_parameters_are_fixed(self):
        data, spec, _ = self.synthetic()
        spec["components"] = spec["components"][:1]
        for cfg in spec["components"][0].values():
            if isinstance(cfg, dict) and "value" in cfg:
                cfg["fixed"] = True
        spec["uncertainty"] = {"monte_carlo": 50, "seed": 1}
        with patch("fitting.peaks.time.monotonic", side_effect=range(1000)):
            result = fit_peaks(data[0]["x"], data[0]["y"], spec)
        self.assertTrue(result["uncertainty"]["timed_out"])
        self.assertLess(result["uncertainty"]["completed"], 50)
