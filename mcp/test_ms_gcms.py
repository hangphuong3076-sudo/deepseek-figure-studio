"""Independent analytic/synthetic ground truth; external fixtures are optional."""
import io
import json
import math
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
from time import perf_counter
import unittest
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer

import numpy as np
from scipy.io import netcdf_file
from scipy.stats import exponnorm

sys.path.insert(0, str(Path(__file__).resolve().parent / "py"))
from ms import chromatography as gc, dispatch, store
from instruments.readers import andi_cdf, agilent_chemstation_d


MAIN_FIXTURES = Path("E:/\u7ed8\u56fe\u6846\u67b6/plugins/deepseek-figure-bundle/docs/optimization/instruments/fixtures")


def scans_from_matrix(rt, matrix, masses=None, centroided=True):
    n, width = matrix.shape
    return {"rt_min": np.asarray(rt, dtype=np.float64), "mz": np.tile(masses if masses is not None else np.arange(1, width+1), n).astype(float),
            "intensity": np.asarray(matrix, dtype=float).ravel(), "offsets": np.arange(n+1, dtype=np.int64)*width,
            "ms_level": np.ones(n, dtype=np.int8), "polarity": np.ones(n, dtype=np.int8),
            "centroided": np.full(n, centroided, dtype=bool)}


def run(seed=42, shift=0.0, second=True):
    rt = np.linspace(0, 10, 2001)
    gaussian = 1000*np.exp(-0.5*((rt-(3+shift))/0.08)**2)
    emg = 150*exponnorm.pdf(rt, 1.5, loc=6+shift, scale=0.06) if second else np.zeros(len(rt))
    noise = np.random.default_rng(seed).normal(0, 0.8, len(rt))
    # Three known centroid ions with a drifting chemical background.
    matrix = np.column_stack((20+0.3*rt+gaussian*0.7+noise, 10+0.2*rt+gaussian*0.3,
                              5+0.1*rt+emg))
    return scans_from_matrix(rt, matrix, [43, 57, 91])


def params(**overrides):
    return gc.parameters("gcms-product-screen", overrides)


def cdf_bytes(*, incomplete=False, gaps=False, polarity="Negative Polarity", time_units="Seconds", scan_time_units=None):
    class Buffer(io.BytesIO):
        def close(self):
            if not self.closed:
                self.payload = self.getvalue()
            super().close()
    buf = Buffer()
    with netcdf_file(buf, "w") as f:
        f.createDimension("scan_number", 3)
        f.createDimension("point_number", 5 if gaps else 4)
        f.units = time_units
        f.actual_run_time_length = 120.0
        f.test_ionization_polarity = polarity
        f.experiment_type = "Centroided Mass Spectrum"
        for name, values, scale, offset in (
                ("scan_acquisition_time", [0, .5, 1] if scan_time_units == "Minutes" else [0, 30, 60], 2.0, 0.0),
                ("total_intensity", [30, 0, 70], 1.0, 0.0),
                ("scan_index", [0, 2, 3 if gaps else 2], 1, 0),
                ("point_count", [2, 0, 2], 1, 0)):
            v = f.createVariable(name, "d", ("scan_number",))
            v[:] = values
            v.scale_factor, v.add_offset = scale, offset
            if name == "scan_acquisition_time" and scan_time_units:
                v.units = scan_time_units
        for name, values in (("mass_values", [20, 25, 999, 30, 35] if gaps else [20, 25, 30, 35]),
                             ("intensity_values", [10, 20, 999, 30, 40] if gaps else [10, 20, 30, 40])):
            if incomplete and name == "mass_values":
                continue
            v = f.createVariable(name, "d", ("point_number",))
            v[:] = values
            v.units = "M/Z" if name == "mass_values" else "count"
            v.scale_factor = 2 if name == "mass_values" else 1
            v.add_offset = 1 if name == "mass_values" else 0
    return buf.payload


def agilent_bytes():
    header = bytearray(512)
    header[:len(agilent_chemstation_d._SIGNATURE)] = agilent_chemstation_d._SIGNATURE
    struct.pack_into(">H", header, 0x10a, 257)
    struct.pack_into("<H", header, 0x142, 3)
    records = []
    for i in range(3):
        # Public format example: 41737 -> 8969*8^2 = 574016.
        pairs = [(19796, 41737), (2000, (1 << 14) | 123)] if i != 1 else []
        record = bytearray(28+4*len(pairs))
        struct.pack_into(">HI", record, 0, len(record)//2, 60000*i)
        struct.pack_into(">H", record, 12, len(pairs))
        for j, pair in enumerate(pairs):
            struct.pack_into(">HH", record, 18+4*j, *pair)
        struct.pack_into(">I", record, len(record)-4, 575000 if pairs else 0)
        records.append(record)
    return bytes(header)+b"".join(records)


class ChromatographyTests(unittest.TestCase):
    def test_query_modes_dense_nominal_vs_hrms_and_residual_floor(self):
        rt = np.arange(11, dtype=float)
        masses = np.arange(40, 101, dtype=float)
        matrix = np.full((11, len(masses)), 10.0)
        matrix[4:7, [3, 17, 54, 60]] += [1000, 500, 0.9, 1.0]
        scans = scans_from_matrix(rt, matrix, masses)
        # Sub-unit scan offsets split one ion under the historical .1 Da grid.
        scans['mz'] += np.repeat(np.resize([-.15, 0, .15], 11), len(masses))
        kw = dict(apex=5, start=4, end=6, apex_scans=1, background_scans=2,
                  background_gap_scans=0, centroid_confirmed=False)
        auto = gc.peak_spectrum(scans, bin_da=None, **kw)
        self.assertEqual(auto['query_mode_resolved'], 'nominal')
        self.assertEqual(auto['query_peaks'], [[43, 1000], [57, 500], [100, 1]])
        self.assertEqual(auto['noise_threshold']['removed_positive_bins'], 1)
        explicit = gc.peak_spectrum(scans, bin_da=.1, query_mode='nominal', **kw)
        self.assertEqual(explicit['spectrum_bin_da'], .1)
        self.assertEqual(explicit['spectrum_bin_source'], 'explicit')
        self.assertEqual(explicit['query_mode_resolved'], 'exact')
        off = gc.peak_spectrum(scans, bin_da=None, min_relative_intensity=0, **kw)
        self.assertEqual(len(off['query_peaks']), 4)
        self.assertAlmostEqual(sum(y for _, y in off['query_peaks']), 1501.9)
        # A dense profile or multiple exact centroids in one nominal bin must stay exact.
        for mz in ([43.01, 43.09, 44.01], [43.3, 44.3, 45.3], [43, 57, 94]):
            hr_matrix = np.full((11, 3), 10.0)
            hr_matrix[4:7, 0] += 100
            hr = scans_from_matrix(rt, hr_matrix, mz)
            result = gc.peak_spectrum(hr, bin_da=None, **kw)
            self.assertEqual(result['query_mode_resolved'], 'exact')
            self.assertIsNone(result['spectrum_bin_da'])
            self.assertEqual(result['query_peaks'][0][0], mz[0])
            forced = gc.peak_spectrum(hr, bin_da=None, query_mode='nominal', **kw)
            self.assertEqual(forced['query_mode_resolved'], 'nominal')
        for patch in ({'query_mode':'wrong'}, {'spectrum_min_rel':1}, {'spectrum_min_rel':-1}):
            with self.assertRaises(ValueError):
                params(**patch)

    def test_manual_known_area_baselines_fractional_bounds_and_overlap(self):
        rt = np.linspace(0, 10, 2001)
        gaussian = 100*np.exp(-.5*((rt-4)/.08)**2)
        truth = 100*.08*math.sqrt(2*math.pi)
        p = params(smooth_window=0, baseline_method='none')
        for mode in ('linear', 'als', 'none'):
            raw = gaussian + (10+rt if mode != 'none' else 0)
            detected = gc.detect_peaks(rt, raw, p=p)
            result = gc.integrate_peak(rt, raw, start_min=3.501, end_min=4.499,
                                       baseline_mode=mode, p=p, detected=detected)
            peak = result['peak']
            self.assertAlmostEqual(peak['area']/truth, 1, delta=.01)
            self.assertAlmostEqual(peak['height'], 100, delta=.3)
            self.assertAlmostEqual(peak['fwhm_min'], 2*np.sqrt(2*np.log(2))*.08, delta=.001)
            self.assertAlmostEqual(peak['tailing_usp'], 1, delta=.01)
            self.assertEqual(peak['start_min'], 3.501)
            self.assertEqual(result['chart']['rt'][-1], 4.499)
            self.assertEqual(set(detected['peaks'][0]), set(peak)-{'manual','bounds_source','baseline_method'})
            self.assertTrue(peak['manual'])
            if mode == 'linear':
                np.testing.assert_allclose(result['chart']['baseline'], 10+np.array(result['chart']['rt']), atol=1e-6)
        other = 80*np.exp(-.5*((rt-4.22)/.08)**2)
        raw = gaussian+10+rt
        detected = gc.detect_peaks(rt, raw, p=p)
        uncorrected = gc.integrate_peak(rt, raw, start_min=3.5, end_min=4.5,
                                        baseline_mode='none', p=p, detected=detected)
        self.assertAlmostEqual(uncorrected['peak']['area'], truth+14, places=6)
        raw = gaussian+other
        detected = gc.detect_peaks(rt, raw, p=p)
        overlap = gc.integrate_peak(rt, raw, start_min=3, end_min=5,
                                    baseline_mode='none', p=p, detected=detected)
        self.assertAlmostEqual(overlap['peak']['area'], 180*.08*math.sqrt(2*math.pi), places=7)
        self.assertTrue(any('多个' in w for w in overlap['warnings']))
        for a,b in ((-1,4),(4,11),(4,4),(5,4),(4,4.001)):
            with self.assertRaises(ValueError):
                gc.integration_bounds(rt,a,b)

    def test_resolved_narrow_peaks_have_no_arbitrary_rt_separation_floor(self):
        rt = np.linspace(0,1,2001)
        signal = 10 + 100*np.exp(-.5*((rt-.49)/.003)**2) + 90*np.exp(-.5*((rt-.51)/.003)**2)
        result = gc.detect_peaks(rt,signal,p=params(baseline_method='none',smooth_window=0))
        self.assertEqual(len(result['peaks']),2)
        np.testing.assert_allclose([p['rt_min'] for p in result['peaks']],[.49,.51],atol=.0005)
        # The former 0.03 min default discarded a fully resolved neighboring peak.
        self.assertEqual(len(gc.detect_peaks(rt,signal,p=params(min_distance_min=.03,baseline_method='none',smooth_window=0))['peaks']),1)

    def test_tic_bpc_union_eic_ppm_and_empty_scans(self):
        scans = store.validate_scans({"rt_min": [0, 1, 2], "ms_level": [1]*3, "polarity": [1]*3,
            "centroided": [True]*3, "offsets": [0, 2, 2, 4], "mz": [100, 100.0006, 99, 100], "intensity": [2, 3, 4, 5]})
        np.testing.assert_array_equal(gc.chromatogram(scans, kind="tic", ions=[], tolerance=0, tolerance_unit="Da"), [5, 0, 9])
        np.testing.assert_array_equal(gc.chromatogram(scans, kind="bpc", ions=[], tolerance=0, tolerance_unit="Da"), [3, 0, 5])
        np.testing.assert_array_equal(gc.chromatogram(scans, kind="eic", ions=[100, 100.0001], tolerance=10, tolerance_unit="ppm"), [5, 0, 5])
        np.testing.assert_array_equal(gc.chromatogram(scans, kind="eic", ions=[100], tolerance=0.0001, tolerance_unit="Da"), [2, 0, 5])

    def test_gaussian_emg_rt_area_width_noise_and_shape(self):
        scans, p = run(), params(noise_range_min=[0.1, 1.5])
        y = gc.chromatogram(scans, kind="tic", ions=[], tolerance=0, tolerance_unit="Da")
        result = gc.detect_peaks(scans["rt_min"], y, p=p)
        self.assertEqual(len(result["peaks"]), 2)
        gaussian, emg = result["peaks"]
        self.assertAlmostEqual(gaussian["rt_min"], 3.0, delta=0.01)
        self.assertAlmostEqual(gaussian["area"]/(1000*0.08*math.sqrt(2*math.pi)), 1, delta=0.06)
        self.assertAlmostEqual(emg["area"]/150, 1, delta=0.09)
        self.assertAlmostEqual(gaussian["fwhm_min"], 2*math.sqrt(2*math.log(2))*0.08, delta=0.01)
        self.assertAlmostEqual(gaussian["tailing_usp"], 1, delta=0.08)
        self.assertGreater(emg["tailing_usp"], 1.1)
        self.assertAlmostEqual(result["noise_sigma"], 0.8, delta=0.12)
        self.assertAlmostEqual(gaussian["snr"], 1000/0.8, delta=220)
        self.assertGreater(gaussian["resolution_next"], 5)
        print("GCMS synthetic metrics:", [{k: peak[k] for k in ("rt_min", "area", "fwhm_min", "snr", "tailing_usp")} for peak in result["peaks"]])

    def test_coelution_eic_preserves_component_and_flags_overlap(self):
        rt = np.linspace(0, 4, 1601)
        a = 100*np.exp(-0.5*((rt-2)/0.08)**2)
        b = 90*np.exp(-0.5*((rt-2.2)/0.08)**2)
        scans = scans_from_matrix(rt, np.column_stack((a, b)), [43, 91])
        p = params(baseline_method="none", smooth_window=0, min_prominence=1, min_snr=0)
        total = gc.detect_peaks(rt, a+b, p=p)
        self.assertEqual(len(total["peaks"]), 2)
        self.assertTrue(any("重叠" in w for peak in total["peaks"] for w in peak["warnings"]))
        eic = gc.chromatogram(scans, kind="eic", ions=[43], tolerance=0.1, tolerance_unit="Da")
        peak = gc.detect_peaks(rt, eic, p=p)["peaks"][0]
        self.assertAlmostEqual(peak["area"]/(100*0.08*math.sqrt(2*math.pi)), 1, delta=0.005)
        unresolved = a+90*np.exp(-0.5*((rt-2.18)/0.08)**2)
        self.assertEqual(len(gc.detect_peaks(rt, unresolved, p=p)["peaks"]), 1)

    def test_known_average_background_spectrum_and_centroid_gate(self):
        matrix = np.tile([10, 20, 30], (31, 1)).astype(float)
        matrix[13:18] += [100, 50, 0]
        scans = scans_from_matrix(np.linspace(0, 3, 31), matrix, [43, 57, 91])
        args = dict(apex=15, start=13, end=17, apex_scans=2, background_scans=3,
                    background_gap_scans=2, bin_da=0.1, centroid_confirmed=False)
        out = gc.peak_spectrum(scans, **args)
        np.testing.assert_allclose(out["query_peaks"], [[43, 100], [57, 50]], atol=1e-12)
        self.assertEqual(out["background_indices"], [8, 9, 10, 20, 21, 22])
        scans["centroided"][:] = False
        with self.assertRaisesRegex(ValueError, "质心"):
            gc.peak_spectrum(scans, **args)
        args["centroid_confirmed"] = True
        self.assertEqual(len(gc.peak_spectrum(scans, **args)["query_peaks"]), 2)

    def test_rt_spectrum_background_outside_wide_peak(self):
        """A broad analyte must not be removed as its own local background."""
        with tempfile.TemporaryDirectory() as temp:
            rt = np.linspace(0, 4, 801)
            profile = 1000*np.exp(-0.5*((rt-2)/0.12)**2)
            scans = scans_from_matrix(rt, np.column_stack((10+profile, 20+profile/2)), [43,57])
            sha = 'e'*64
            store.capture({'source':{'sha256':sha},'ms_scans':scans},temp)
            body = {'sha256':sha, 'confirmed':True, 'rt_min':2}
            by_rt = dispatch('gcms/spectrum',body,{'data_dir':temp})
            id_body = {k:v for k,v in body.items() if k!='rt_min'}
            by_id = dispatch('gcms/spectrum',{**id_body,'peak_id':0}, {'data_dir':temp})
            np.testing.assert_allclose(by_rt['query_peaks'],by_id['query_peaks'])
            self.assertGreater(by_rt['query_peaks'][0][1],980)
            self.assertLess(by_rt['background_boundary_indices'][0],370)
            original = gc.peak_spectrum(scans,apex=400,start=398,end=402,apex_scans=2,
                background_scans=3,background_gap_scans=2,bin_da=.1,centroid_confirmed=False)
            self.assertLess(original['query_peaks'][0][1],40)

    def test_ri_programmed_kovats_and_range(self):
        alkanes = [{"carbon": 8, "rt_min": 2}, {"carbon": 9, "rt_min": 4}, {"carbon": 10, "rt_min": 7}]
        self.assertEqual(gc.retention_index([1, 2, 3, 4, 7, 8], alkanes, method="programmed", dead_time_min=None), [None, 800, 850, 900, 1000, None])
        # Adjusted times 1 and 3 -> logarithmic midpoint sqrt(3).
        ri = gc.retention_index([1+math.sqrt(3)], alkanes, method="isothermal", dead_time_min=1)
        self.assertAlmostEqual(ri[0], 850)
        with self.assertRaisesRegex(ValueError, "dead_time"):
            gc.retention_index([3], alkanes, method="isothermal", dead_time_min=None)
        with self.assertRaisesRegex(ValueError, "连续"):
            gc.retention_index([3], [alkanes[0], alkanes[2]], method="programmed", dead_time_min=None)

    def test_quant_area_istd_linear_origin_lod_loq(self):
        self.assertEqual(gc.quantify(mode="area_percent", data={"areas": [1, 3]})["area_percent"], [25, 75])
        out = gc.quantify(mode="istd", data=dict(areas=[20, 40], istd_area=10, istd_concentration=5,
                                                  response_factor=2, concentration_unit="mmol/L"))
        self.assertEqual(out["concentration"], [5, 10])
        x = np.arange(6)
        y = 2*x+3+np.array([0.1, -0.1, 0, 0, -0.1, 0.1])
        out = gc.quantify(mode="calibration", data=dict(concentrations=x, responses=y, model="linear",
                       unknown_responses=[7], response_sigma=0.2, concentration_unit="mmol/L"))
        self.assertAlmostEqual(out["slope"], 2)
        self.assertAlmostEqual(out["intercept"], 3)
        self.assertGreater(out["r_squared"], .999)
        self.assertAlmostEqual(out["concentration"][0], 2)
        self.assertAlmostEqual(out["lod"], .33)
        self.assertAlmostEqual(out["loq"], 1)
        origin = gc.quantify(mode="calibration", data=dict(concentrations=x, responses=4*x, model="origin", concentration_unit="mg/L"))
        self.assertAlmostEqual(origin["slope"], 4)
        self.assertEqual(origin["intercept"], 0)
        self.assertAlmostEqual(origin["r_squared"], 1)
        with self.assertRaisesRegex(ValueError, "不同浓度"):
            gc.quantify(mode="calibration", data=dict(concentrations=[1]*3, responses=[1, 2, 3], model="linear"))

    def test_validation_and_parameter_errors(self):
        p = params()
        scans = run()
        self.assertTrue(gc.validate(scans, p)["valid"])
        for patch in ({"smooth_window": 6}, {"smooth_window": 4.5}, {"baseline_p": 1},
                      {"spectrum_bin_da": 0}, {"ions": [-1]}, {"tolerance": float("nan")}, {"unexpected": 1}):
            with self.assertRaises(ValueError):
                params(**patch)
        scans["rt_min"][1] = scans["rt_min"][0]
        self.assertFalse(gc.validate(scans, p)["valid"])
        with self.assertRaisesRegex(ValueError, "至少"):
            gc.detect_peaks([0, 1], [1, 2], p=p)
        with self.assertRaisesRegex(ValueError, "噪声"):
            gc.detect_peaks(np.linspace(0, 1, 20), np.ones(20), p=params(noise_range_min=[3, 4]))

    def test_series_one_to_one_absence_and_ri(self):
        runs = [[dict(id=0, rt_min=1, ri=800, area=10), dict(id=1, rt_min=2, ri=900, area=20)],
                [dict(id=0, rt_min=1.04, ri=801, area=11)],
                [dict(id=0, rt_min=1.02, ri=800, area=12), dict(id=1, rt_min=2.05, ri=902, area=21)]]
        for axis, tol in (("rt", 0.1), ("ri", 5)):
            out = gc.align_series(runs, tolerance=tol, axis=axis)["aligned_peaks"]
            self.assertEqual(len(out), 2)
            self.assertEqual(out[1]["present"], [True, False, True])
            self.assertEqual(out[1]["areas"], [20, None, 21])
        duplicate = [runs[0], [dict(id=0, rt_min=1.01, area=4), dict(id=1, rt_min=1.02, area=5)]]
        out = gc.align_series(duplicate, tolerance=.1, axis="rt")["aligned_peaks"]
        self.assertEqual(sum(row["present"][1] for row in out), 2)

    def test_eic_performance_3000_by_500(self):
        rng = np.random.default_rng(7)
        matrix = rng.uniform(0, 100, (3000, 500))
        masses = np.linspace(20, 520, 500)
        scans = scans_from_matrix(np.linspace(0, 30, 3000), matrix, masses)
        tick = perf_counter()
        actual = gc.chromatogram(scans, kind="eic", ions=[43, 57, 91], tolerance=0.5, tolerance_unit="Da")
        elapsed = perf_counter()-tick
        expected = matrix[:, np.any(np.abs(masses[:, None]-[43, 57, 91]) <= .5, axis=1)].sum(axis=1)
        np.testing.assert_allclose(actual, expected, rtol=1e-13)
        print("GCMS EIC 3000x500 / 3 ions seconds: %.6f" % elapsed)
        # Empirical regression budget, deliberately generous for shared Windows hosts.
        self.assertLess(elapsed, 5.0)


class ReaderTests(unittest.TestCase):
    def test_andi_scaling_polarity_time_and_gapped_offsets(self):
        for gaps in (False, True):
            ds = andi_cdf.read(cdf_bytes(gaps=gaps), "sample.cdf")
            scans = store.validate_scans(ds["ms_scans"])
            np.testing.assert_array_equal(scans["rt_min"], [0, 1, 2])
            np.testing.assert_array_equal(scans["mz"], [41, 51, 61, 71])
            np.testing.assert_array_equal(scans["offsets"], [0, 2, 2, 4])
            np.testing.assert_array_equal(scans["polarity"], [-1]*3)
            self.assertEqual([b["id"] for b in ds["blocks"]], ["tic", "bpc"])
            self.assertEqual([row[1] for row in ds["blocks"][1]["rows"]], [20, 0, 40])
        ds = andi_cdf.read(cdf_bytes(time_units="Minutes"), "minutes.cdf")
        np.testing.assert_array_equal(ds["ms_scans"]["rt_min"], [0, 60, 120])
        ds = andi_cdf.read(cdf_bytes(scan_time_units="Minutes"), "mixed_units.cdf")
        np.testing.assert_array_equal(ds["ms_scans"]["rt_min"], [0, 1, 2])
        self.assertEqual(ds["acquisition"]["run_time"], {"value": 120.0, "unit": "Seconds"})
        with self.assertRaisesRegex(ValueError, "不完整"):
            andi_cdf.read(cdf_bytes(incomplete=True), "partial.cdf")
        with self.assertRaisesRegex(ValueError, "时间单位"):
            andi_cdf.read(cdf_bytes(time_units="unknown"), "units.cdf")
        with self.assertRaisesRegex(ValueError, "时间单位"):
            andi_cdf.read(cdf_bytes(time_units=""), "units.cdf")

    def test_agilent_public_encoding_example_and_zip(self):
        raw = agilent_bytes()
        ds = agilent_chemstation_d.read(raw, "data.ms")
        scans = store.validate_scans(ds["ms_scans"])
        np.testing.assert_allclose(store.scan(scans, 0)[0], [100, 989.8])
        np.testing.assert_array_equal(store.scan(scans, 0)[1], [984, 574016])
        self.assertEqual(ds["acquisition"]["tic_agreement"]["max_absolute_difference"], 0)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("sample.D/data.ms", raw)
        zipped = agilent_chemstation_d.read(buf.getvalue(), "sample.D.zip")
        np.testing.assert_array_equal(zipped["ms_scans"]["mz"], ds["ms_scans"]["mz"])
        with self.assertRaisesRegex(ValueError, "长度"):
            agilent_chemstation_d.read(raw[:-1], "truncated.ms")

    def test_yellow_fixture(self):
        paths = [MAIN_FIXTURES/"yellow.D"/"data.ms", MAIN_FIXTURES/"agilent_chemstation_d_rainbow_yellow_data.ms"]
        path = next((p for p in paths if p.is_file()), None)
        if path is None:
            self.skipTest("主仓库公开 yellow.D 样本未安装")
        ds = agilent_chemstation_d.read(path.read_bytes(), "data.ms")
        scans = store.validate_scans(ds["ms_scans"])
        self.assertEqual(len(scans["rt_min"]), 1307)
        self.assertEqual(len(scans["mz"]), 197291)
        self.assertLess(ds["acquisition"]["tic_agreement"]["max_relative_difference"], .00031)
        self.assertEqual(ds["acquisition"]["tic_agreement"]["max_absolute_difference"], 30)
        print("GCMS yellow TIC agreement:", ds["acquisition"]["tic_agreement"])

    def test_public_andi_fixture(self):
        path = MAIN_FIXTURES/"andi_18254686_B_201.CDF"
        if not path.is_file():
            self.skipTest("主仓库公开 ANDI 样本未安装")
        ds = andi_cdf.read(path.read_bytes(), path.name)
        scans = store.validate_scans(ds["ms_scans"])
        self.assertEqual(len(scans["rt_min"]), 4662)
        self.assertEqual(len(scans["mz"]), 1423437)
        self.assertAlmostEqual(scans["rt_min"][0], ds["blocks"][0]["rows"][0][0]/60)
        self.assertTrue(np.all(scans["centroided"]))


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="gcms-test-")
        self.addCleanup(self.tmp.cleanup)
        self.ctx = {"data_dir": Path(self.tmp.name)}
        self.sha = "c"*64
        store.capture({"source": {"sha256": self.sha}, "ms_scans": run()}, self.tmp.name)

    def call(self, name, **kw):
        result = dispatch("gcms/"+name, dict(sha256=self.sha, confirmed=True, **kw), self.ctx)
        json.dumps(result, allow_nan=False, ensure_ascii=False)
        self.assertEqual(result["summary"]["engine_version"], gc.ENGINE_VERSION)
        return result

    def test_manual_route_confirmation_original_and_immutable_results(self):
        request = dict(sha256=self.sha, start_min=2.5, end_min=3.5, peak_id=0)
        self.assertTrue(dispatch('gcms/integrate',request,self.ctx)['requires_confirmation'])
        before = self.call('peaks')['peaks']
        out = self.call('integrate', start_min=2.5, end_min=3.5, peak_id=0)
        self.assertEqual(out['original'],before[0])
        self.assertEqual(out['summary']['parameters']['baseline'],'linear')
        self.assertEqual(out['peak']['bounds_source'],'user')
        self.assertIsNone(self.call('integrate', start_min=2.5, end_min=3.5)['original'])
        self.assertEqual(self.call('peaks')['peaks'], before)
        for patch in ({'start_min':-1}, {'end_min':2.4}, {'baseline':'bad'}, {'peak_id':999}):
            body = {**request, **patch, 'confirmed':True}
            with self.assertRaises(ValueError):
                dispatch('gcms/integrate', body, self.ctx)
        self.assertFalse(self.call('validate',operation='integrate',start_min=2,end_min=2)['valid'])
        self.assertTrue(self.call('validate',operation='integrate',start_min=2.5,end_min=3.5)['valid'])

    def test_confirm_validate_routes_and_chart_limits(self):
        confirm = dispatch("gcms/peaks", {"sha256": self.sha}, self.ctx)
        self.assertTrue(confirm["requires_confirmation"])
        check = self.call("validate", operation="peaks")
        self.assertTrue(check["valid"])
        self.assertFalse(self.call("validate", operation="ri")["valid"])
        self.assertFalse(self.call("validate", operation="quant")["valid"])
        with self.assertRaisesRegex(ValueError, "quantification"):
            self.call("validate", operation="quant", quantification=[1])
        chart = self.call("chromatogram", parameters=dict(max_points=80))["chart"]
        self.assertTrue(chart["decimated"])
        self.assertLessEqual(len(chart["rows"]), 80)
        self.assertLessEqual(len(self.call("chromatogram", parameters=dict(max_points=4))["chart"]["rows"]), 4)
        out = self.call("peaks", parameters=dict(max_peaks=1))
        self.assertEqual(out["summary"]["counts"]["peaks"], 2)
        self.assertEqual(out["next_offset"], 1)
        self.assertEqual(self.call("peaks", parameters=dict(max_peaks=1), offset=1)["peaks"][0]["id"], 1)
        for selector in (dict(peak_id=0), dict(rt_min=3)):
            spec = self.call("spectrum", **selector)
            self.assertTrue(spec["query_peaks"])
            self.assertTrue(all(len(row) == 2 for row in spec["query_peaks"]))
        ri = self.call("ri", rt_min=[3], alkanes=[dict(carbon=8, rt_min=2), dict(carbon=9, rt_min=4)])
        self.assertEqual(ri["ri"], [850])
        quant = self.call("quant", quantification=dict(mode="area_percent", areas=[1, 3]))
        self.assertEqual(quant["area_percent"], [25, 75])
        with self.assertRaises(ValueError):
            self.call("spectrum", rt_min=30)
        with self.assertRaises(ValueError):
            self.call("quant", quantification={"mode": "istd"})

    def test_batch_actual_runs_shift_and_absence(self):
        other = "d"*64
        store.capture({"source": {"sha256": other}, "ms_scans": run(shift=.04, second=False)}, self.tmp.name)
        out = self.call("series", runs=[dict(sample="A", sha256=self.sha), dict(sample="B", sha256=other)])
        self.assertEqual(out["summary"]["counts"]["samples"], 2)
        self.assertEqual(out["summary"]["counts"]["aligned_peaks"], 2)
        self.assertEqual(out["aligned_peaks"][1]["present"], [True, False])
        alkanes = [dict(carbon=8, rt_min=2), dict(carbon=9, rt_min=4), dict(carbon=10, rt_min=8)]
        out = self.call("series", parameters=dict(alignment_axis="ri", alignment_tolerance=4),
                        runs=[dict(sample="A", sha256=self.sha, alkanes=alkanes), dict(sample="B", sha256=other, alkanes=alkanes)])
        self.assertEqual(out["summary"]["counts"]["aligned_peaks"], 2)

    def test_http_instrument_import_cache_then_gcms_analysis(self):
        previous = os.environ.get("FIGURE_DATA_DIR")
        os.environ["FIGURE_DATA_DIR"] = self.tmp.name
        try:
            import viewer
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), viewer.ViewerHandler)
            worker = threading.Thread(target=httpd.serve_forever, daemon=True)
            worker.start()
            try:
                base = "http://127.0.0.1:%d" % httpd.server_address[1]
                req = urllib.request.Request(base+"/api/instrument/open?file_name=synthetic.cdf",
                       data=cdf_bytes(), headers={"Content-Type": "application/octet-stream"}, method="POST")
                with urllib.request.urlopen(req, timeout=20) as response:
                    imported = json.load(response)
                ds = imported["dataset"]
                self.assertIn("ms_store", ds)
                self.assertNotIn("ms_scans", ds)
                body = dict(sha256=ds["ms_store"]["sha256"], confirmed=True,
                            parameters=dict(kind="eic", ions=[41], tolerance=.1, smooth_window=0, baseline_method="none"))
                req = urllib.request.Request(base+"/api/ms/gcms/chromatogram", data=json.dumps(body).encode(),
                                              headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=20) as response:
                    result = json.load(response)
                self.assertTrue(result["ok"])
                self.assertEqual([row[1] for row in result["result"]["chart"]["rows"]], [10, 0, 0])
            finally:
                httpd.shutdown()
                httpd.server_close()
                worker.join(timeout=5)
        finally:
            if previous is None:
                os.environ.pop("FIGURE_DATA_DIR", None)
            else:
                os.environ["FIGURE_DATA_DIR"] = previous
if __name__ == "__main__":
    unittest.main()
