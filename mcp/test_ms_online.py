import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np
from scipy.optimize import brentq

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'mcp' / 'py'))
import instruments
import ms
from ms import online, store

FIXTURES = ROOT / 'mcp' / 'fixtures' / 'instruments'
QUADERA = Path(os.environ.get('ONLINE_MS_QUADERA_FIXTURE',
    'E:/绘图框架/plugins/deepseek-figure-bundle/docs/optimization/instruments/fixtures/quadera_public.asc'))


def data(t, channels, unit='A'):
    return {'time': np.asarray(t).tolist(), 'time_unit': 's',
            'channels': {str(k): np.asarray(v).tolist() for k, v in channels.items()},
            'channel_units': {str(k): unit for k in channels},
            'detectors': {str(k): 'Faraday' for k in channels}}


class OnlineReaders(unittest.TestCase):
    def test_public_hiden_actual_masses_not_gas_names(self):
        path = FIXTURES / 'hiden_massoft7_public.csv'
        if not path.exists():
            self.skipTest('未安装公开 MASsoft 7 样本')
        d = instruments.read(path, path.name)
        self.assertEqual(d['format_id'], 'hiden_online')
        self.assertEqual(d['technique'], 'online_ms')
        self.assertEqual([b['acquisition']['mz'] for b in d['blocks']], [14, 31.5, 39.5, 43.5])
        self.assertEqual([len(b['rows']) for b in d['blocks']], [4391] * 4)
        self.assertEqual(d['blocks'][0]['rows'][0], [1532, 6.21186e-8])
        self.assertEqual(d['acquisition']['emission'], {'value': '250.000', 'unit': 'uA'})
        self.assertEqual(d['blocks'][0]['acquisition']['detector'], 'Faraday')
        self.assertEqual(d['blocks'][0]['acquisition']['dwell'], '100.000%')
        self.assertEqual(d['blocks'][0]['columns'][1]['unit'], '')
        self.assertTrue(d['warnings'])

    @unittest.skipUnless(QUADERA.exists(), '未安装大于 1 MB 的公开 QUADERA 样本')
    def test_public_quadera_asynchronous_channels(self):
        d = instruments.read(QUADERA, QUADERA.name)
        self.assertEqual(d['format_id'], 'pfeiffer_online')
        self.assertEqual([len(b['rows']) for b in d['blocks']], [5884, 5884, 5883, 5883, 5883])
        self.assertEqual(d['blocks'][1]['rows'][0], [0.543, 9.062092e-10])
        r = online.channels(data=d)
        self.assertNotEqual(r['series']['32']['time_s'], r['series']['40']['time_s'])
        grid = np.linspace(3, 100, 50).tolist()
        c = online.channels(data=d, target_time_s=grid)['data']
        self.assertEqual(len(c['channels']['40']), 50)
        with self.assertRaisesRegex(ValueError, '外推'):
            online.channels(data=d, target_time_s=[0, 1])

    def test_documented_exports_synthetic(self):
        examples = [
            ('pv.dat', 'PV MassSpec\nRun\nsource\n\nsettings\n\nTime Relative (sec)\t28_amu\t44_amu\n0\t1e-9\t2e-9\n1\t2e-9\t3e-9', 'pfeiffer_online'),
            ('hpr.csv', 'Hiden MASsoft HPR QGA\nDwell,100,ms\nDetector,SEM\nEmission,1,mA\nTime (s),m/z 28 (A),m/z 44 (A),Temperature (C),Pressure (mbar)\n0,1e-9,2e-9,20,1e-5\n1,2e-9,3e-9,21,2e-5', 'hiden_online'),
            ('srs.txt', 'Stanford Research Systems\nResidual Gas Analyzer Software\nPressure vs Time Scan Setup\nTime (s)\tMass 28 (Torr)\tMass 44 (Torr)\n0\t1e-9\t2e-9\n1\t2e-9\t3e-9', 'srs_online'),
            ('generic.csv', 'Time (min);m/z 44 (A);Mass 28 (A);4 amu (A);Temperature (C)\n0;1,2e-9;2,0e-9;3e-9;20\n1;2e-9;3e-9;4e-9;21', 'generic_online_csv'),
        ]
        for name, text, expected in examples:
            with self.subTest(expected):
                d = instruments.read(text.encode(), name)
                self.assertEqual(d['format_id'], expected)
                self.assertEqual(d['technique'], 'online_ms')
                self.assertEqual(len(d['blocks'][0]['rows']), 2)
                self.assertIn('未用真实文件验证', d['acquisition']['layout_verification'])
                if expected == 'hiden_online':
                    self.assertEqual(d['blocks'][0]['rows'][0], [0, 1e-9, 20, 1e-5])
                    self.assertEqual(d['blocks'][0]['acquisition']['detector'], 'SEM')

    def test_documented_single_analog_bar_spectrum(self):
        for mode in ('Analog', 'Bar'):
            text = 'QUADERA %s\nMass [amu]\tIon Current [A]\n27.9\t1e-10\n28\t2e-9\n28.1\t1e-10' % mode
            d = instruments.read(text.encode(), 'scan.asc')
            self.assertEqual(d['blocks'][0]['columns'][0]['quantity'], 'mass_to_charge')
            self.assertEqual(len(d['blocks'][0]['rows']), 3)
            with self.assertRaisesRegex(ValueError, '单张'):
                online.channels(data=d)

    def test_explicit_global_unit_preserved(self):
        text = 'Hiden MASsoft\nUnits,A\nTime (s),m/z 28,Mass 44\n0,1e-9,2e-9\n1,2e-9,3e-9'
        d = instruments.read(text.encode(), 'file.csv')
        self.assertEqual(d['acquisition']['units'], ['A'])
        self.assertEqual(d['blocks'][0]['columns'][1]['unit'], 'A')

    def test_generic_does_not_claim_ambiguous_or_branded_tables(self):
        from instruments.readers import generic_online_csv as reader
        for text in ['Time,28,44\n0,1,2', 'Time (s),Ion current (A)\n0,1',
                     'Time (s),m/z 28 (A),Voltage (V)\n0,1,2',
                     'Inficon\nTime (s),Mass 28 (A),Mass 44 (A)\n0,1,2',
                     'Time (s),m/z 28 (A),Mass 44 (A),Current (A)\n0,1,2,3']:
            self.assertIsNone(reader.detect_candidate('file.csv', text.encode(), '.csv', text.lower()))
        self.assertEqual(instruments.detect('unknown.dat', b'\x81\x8d\x90\xff\0', 5), [])

    def test_all_existing_fixture_detection_unchanged(self):
        # Baseline recorded before online readers were added, including the unsupported mislabeled file.
        expected = {
            'autolab_nova_ascii_fisicoquimica_eis.txt': 'autolab_nova_ascii',
            'autolab_nova_ascii_julschleinitz_cv.txt': 'autolab_nova_ascii',
            'autolab_nova_ascii_theher_lsv.txt': 'autolab_nova_ascii',
            'autosorb_18850109.txt': 'autosorb_text', 'biologic_15747202_110MG09_C02.mpr': 'biologic_mpr',
            'biologic_7245929.mpt': 'biologic_mpt', 'brml_10891027_Pentalofos.brml': 'bruker_brml',
            'bruker_1318499_Clinker.raw': 'bruker_raw', 'bruker_opus_brukeropus.0': 'bruker_opus',
            'bruker_raw_5013537_cooling2.raw': 'bruker_raw', 'chi_cv_ecat_mit.txt': 'chi_text_cv',
            'chi_impedance_mit.txt': 'chi_bin_txt', 'edax_13834660_Fig1.spc': 'edax_spc',
            'emsa_4986420_JRCNM62001a.msa': 'emsa_msa', 'gamry_7245929.DTA': 'gamry_dta',
            'jcamp_lancashire.jdx': 'jcamp_dx', 'micromeritics_text_cheminfo.csv': 'micromeritics_text',
            'micromeritics_text_gemini_cheminfo.txt': 'micromeritics_text',
            'micromeritics_text_greenh2.txt': 'micromeritics_text', 'netzsch_4958743.txt': 'netzsch_text',
            'neware_14205654.ndax': 'neware_ndax', 'nicolet_10885924.SPA': 'nicolet_spa',
            'renishaw_4060237_mislabeled.wdf': None, 'rigaku_17575248_Gyp-AFS-Coated.ras': 'rigaku_ras',
            'rigaku_rasx_18768870_V22138B.rasx': 'rigaku_rasx', 'thermo_avantage_1436_Interior.xlsx': 'thermo_avantage',
            'uvvis_text_cary300_rgiessmann.csv': 'uvvis_text', 'uvvis_text_cary50_wrighttools.csv': 'uvvis_text',
            'uvvis_text_uvprobe_parafac.txt': 'uvvis_text', 'uvvis_text_uvprobe_taucauto.txt': 'uvvis_text',
            'vamas_4899130_3rd.vms': 'vamas', 'xrdml_1291900_Cu_calcite.xrdml': 'panalytical_xrdml',
        }
        for name, before in expected.items():
            with self.subTest(name):
                p = FIXTURES / name
                b = p.read_bytes()
                candidates = instruments.detect(p.name, b[:65536], len(b))
                self.assertEqual(candidates[0]['format_id'] if candidates else None, before)
                self.assertFalse(any(c['format_id'] == 'generic_online_csv' for c in candidates))

    def test_malformed_and_repeated_channels_rejected(self):
        for content in ['Time (s),m/z 28 (A),Mass 44 (A)\n0,1\n1,2,3',
                        'Time (s),m/z 28 (A),Mass 28 (A)\n0,1,2\n1,2,3',
                        'Time (s),m/z 28 (A),Mass 44 (A)\n0,nan,2\n1,2,3']:
            with self.assertRaises(ValueError):
                instruments.read(content.encode(), 'data.csv')


class OnlineAnalysis(unittest.TestCase):
    def test_matrix_matches_downloaded_nist_numeric_anchors(self):
        a, _ = online.fragmentation_matrix([12, 14, 28], ['CO', 'N2'])
        np.testing.assert_allclose(a, [[470 / 9999, 0], [0, 1379 / 9999], [1, 1]])
        p = online.patterns()
        self.assertEqual(len([x for x in p['species'].values() if x['available']]), 16)
        self.assertFalse(p['species']['He']['available'])
        self.assertTrue(all(e['electron_energy_eV'] is None for e in p['species'].values() if e['available']))

    def test_synthetic_sixteen_gas_partial_pressure_recovery(self):
        rng = np.random.default_rng(814)
        names = [s for s, e in online.patterns()['species'].items() if e['available']]
        masses = [str(m) for m in range(1, 49)]
        a, _ = online.fragmentation_matrix(masses, names)
        pressure = rng.uniform(1e-7, 1e-6, (len(names), 240))
        sensitivities = {s: float(v) for s, v in zip(names, rng.uniform(1e-3, 2e-3, len(names)))}
        signal = (a * np.array(list(sensitivities.values()))) @ pressure
        signal += rng.normal(0, 1e-15, signal.shape)
        d = data(np.arange(240), dict(zip(masses, signal)))
        result = online.unmix(d, names, sensitivities=sensitivities, output_unit='mbar')
        self.assertTrue(result['separable'])
        self.assertFalse(result['ambiguity'])
        for i, s in enumerate(names):
            np.testing.assert_allclose(result['species_signals'][s], pressure[i], rtol=1e-3, atol=1e-10)
        self.assertLess(max(result['residual_rms']), 2e-15)
        self.assertEqual(result['unit'], 'mbar')

    def test_inseparable_and_ill_conditioned_models(self):
        d = data([0, 1], {'28': [1e-9, 2e-9]})
        r = online.unmix(d, ['CO', 'N2'])
        self.assertFalse(r['separable'])
        self.assertIsNone(r['species_signals'])
        self.assertTrue(r['ambiguity'])
        self.assertIsNone(r['condition_number'])
        self.assertFalse(online.validate(d, ['CO', 'N2'])['valid'])
        d = data([0, 1], {'28': [1, 2], '14': [1, 2]})
        r = online.unmix(d, ['A', 'B'], overrides={'A': {'28': 1, '14': 1}, 'B': {'28': 1, '14': 1.00001}}, condition_limit=1e3)
        self.assertTrue(r['ambiguity'])
        self.assertGreater(r['condition_number'], 1e3)

    def test_validate_and_unmix_share_column_normalised_condition(self):
        d = data([0,1], {'1':[1,1], '2':[1,1]})
        for a, expected, ill in [(np.diag([1.,1e-8]), 1., False),
                                  (np.array([[1.,1.],[0.,1e-7]]), 2e7, True),
                                  (np.diag([1.,1e-20]), 1., False)]:
            overrides = {s:{str(i+1):float(a[i,j]) for i in range(2)} for j,s in enumerate(['A','B'])}
            body = {'data':d,'species':['A','B'],'overrides':overrides}
            check = ms.dispatch('online/validate', body, {})
            result = ms.dispatch('online/unmix', body, {})
            self.assertTrue(check['valid'])
            self.assertTrue(result['separable'])
            self.assertEqual(check['rank'], result['rank'])
            self.assertEqual(check['condition_number'], result['condition_number'])
            self.assertAlmostEqual(check['condition_number']/expected, 1., places=10)
            np.testing.assert_allclose(check['column_norms'], np.linalg.norm(a, axis=0))
            self.assertEqual(any('病态' in w for w in check['summary']['warnings']), ill)
            self.assertEqual(result['ambiguity'], ill)
            self.assertEqual(check['summary']['parameters']['condition_number_definition'],
                             result['summary']['parameters']['condition_number_definition'])

    def test_nonnegative_solution_preserves_negative_noise_in_residual(self):
        d = data([0, 1, 2], {'2': [-1e-12, 2e-10, 0]})
        r = online.unmix(d, ['H2'])
        np.testing.assert_allclose(r['species_signals']['H2'], [0, 2e-10, 0], atol=1e-25)
        self.assertEqual(r['residuals']['2'][0], -1e-12)
        self.assertTrue(any('标定' in s for s in r['summary']['warnings']))

    def test_validation_monotonic_units_detector_saturation(self):
        d = data([0, 1, 2], {'2': [1, 2, 3], '40': [1, 1, 1]})
        self.assertTrue(online.validate(d)['valid'])
        self.assertFalse(online.validate(d, saturation_limits={'2': 3})['valid'])
        for field, value in [('time', [0, 0, 1]), ('channel_units', {'2': 'A', '40': 'Torr'}),
                             ('detectors', {'2': 'SEM', '40': 'Faraday'}), ('saturated', True)]:
            with self.subTest(field):
                bad = {**d, field: value}
                self.assertFalse(online.validate(bad)['valid'])
        self.assertFalse(online.validate({**d, 'channel_units': {}})['valid'])
        self.assertFalse(online.validate({**d, 'detectors': None})['valid'])
        self.assertFalse(online.validate(d, calibration='invalid')['valid'])
        self.assertFalse(online.validate(d, calibration={'mode': 'dems', 'K_star_C_per_mol': -1, 'n': 2})['valid'])
        self.assertTrue(online.validate(d, calibration={'mode': 'gas', 'sensitivities': {'H2': 1}, 'output_unit': 'Pa'})['valid'])

    def test_offset_conversion_resampling_and_confirmation(self):
        d = data(np.arange(0, 11) / 60, {'2': np.arange(0, 11) * 3})
        d['time_unit'] = 'min'
        ref = {'time': np.arange(0, 13001, 500).tolist(), 'time_unit': 'ms', 'signals': {'temperature': list(range(27))}}
        r = online.align(d, ref, method='offset', confirmed=False, offset_s=2)
        self.assertIsNone(r['data'])
        self.assertEqual(r['preview']['time'][0], 2)
        r = online.align(d, ref, method='offset', confirmed=True, offset_s=2)
        self.assertEqual(r['data']['time'][-1], 12)
        np.testing.assert_allclose(r['data']['channels']['2'], (np.array(r['data']['time']) - 2) * 3)

    def test_marker_cross_correlation_known_shift(self):
        t = np.linspace(0, 100, 501)
        marker = lambda v: np.exp(-((v - 30) / 3) ** 2) + 0.4 * np.exp(-((v - 65) / 6) ** 2)
        d = data(t, {'40': marker(t)})
        ref = {'time': t.tolist(), 'time_unit': 's', 'signals': {'marker': marker(t - 4).tolist()}}
        r = online.align(d, ref, method='marker', confirmed=False, marker_channel='40', max_offset_s=10, step_s=.2)
        self.assertAlmostEqual(r['offset_s'], 4)
        self.assertGreater(r['correlation'], .9999)
        with self.assertRaises(ValueError):
            online.align(data(t, {'40': np.ones(len(t))}), ref, method='marker', confirmed=False,
                         marker_channel='40', max_offset_s=10, step_s=1)

    def test_per_channel_drift_internal_standard_and_pressure(self):
        t = np.arange(101, dtype=float)
        pulse = np.where((t >= 30) & (t <= 70), 5., 0.)
        drift = .02 * t
        d = data(t, {'44': 2 + drift + pulse, '40': np.ones(len(t)) * 4})
        r = online.background(d, 'linear', [[0, 20], [80, 100]], internal_standard='40', standard_value=8,
                              total_pressure=np.ones(len(t)).tolist(), pressure_reference=2, pressure_unit='mbar')
        np.testing.assert_allclose(r['data']['channels']['44'], pulse * 4, atol=1e-12)
        self.assertEqual(r['normalization_factor'][20], 4)
        # A pre-experiment mean is per channel, not the mass-44 baseline reused everywhere.
        c = online.background(d, 'constant', [[0, 10]])
        self.assertEqual(c['baselines']['40'][0], 4)

    def test_single_and_multi_point_calibration_known_quantities(self):
        r = online.calibrate([2, 4], 'nA', 'Pa', standards={'quantity': [10], 'signal': [2]})
        np.testing.assert_allclose(r['calibrated'], [10, 20])
        r = online.calibrate([2.5, 4.5], 'nA', 'mol/s', standards={'quantity': [0, 10, 20], 'signal': [.5, 2.5, 4.5]}, fit_intercept=True)
        np.testing.assert_allclose(r['calibrated'], [10, 20])
        self.assertAlmostEqual(r['intercept'], .5)
        with self.assertRaises(ValueError):
            online.calibrate([1], 'A', 'Pa', standards={'quantity': [1, 1], 'signal': [1, 1]}, fit_intercept=True)

    def test_dems_calibration_and_known_charge_fe(self):
        # Independent charge ledger: H2 calibration generates 2e-6 mol (2 e-/molecule), measured 1e-8 C.
        qec_cal = 2 * 96485.33212331002 * 2e-6
        k = online.calibrate(mode='dems', ion_charge_C=1e-8, electrochemical_charge_C=qec_cal,
                             n=2, known_fe=1, reaction='空白电解液 H2 析出')['K_star_C_per_mol']
        self.assertAlmostEqual(k, .005)
        r = online.faradaic([0, 1, 2], 's', [0, 5, 0], 'nA', [-.4824266606165501] * 3, 'A',
                             [0, 2], k, 2, -1, ['校正背景与电容电流；传输效率与标定相同'])
        self.assertAlmostEqual(r['ion_charge_C'], 5e-9)
        self.assertAlmostEqual(r['product_mol'], 1e-6)
        self.assertAlmostEqual(r['FE'], .2)
        # Window edges interpolate, instead of dropping fractional time intervals.
        r2 = online.faradaic([0, 1, 2], 's', [1, 1, 1], 'nA', [1, 1, 1], 'A', [.25, 1.75], k, 2, 1, ['同一标定'])
        self.assertAlmostEqual(r2['ion_charge_C'], 1.5e-9)

    def test_tpd_known_gaussian_peaks_areas_multiple_rates(self):
        temp = np.linspace(300, 650, 3501)
        signal = np.exp(-.5 * ((temp - 470) / 10) ** 2)
        for beta in [1, 3, 10]:
            r = online.tpd(temp.tolist(), 'K', {'CO2': signal.tolist()}, 'A', {'CO2': [[300, 650]]}, .1,
                           time=((temp - 300) / beta).tolist(), time_unit='s', heating_rate_K_s=beta)
            out = r['species']['CO2']
            self.assertAlmostEqual(out['peaks'][0]['temperature_K'], 470)
            self.assertAlmostEqual(out['areas'][0]['area_signal_K'], 10 * np.sqrt(2 * np.pi), places=8)
            self.assertAlmostEqual(out['areas'][0]['area_signal_s'], 10 * np.sqrt(2 * np.pi) / beta, places=8)

    def test_tpd_first_order_energy_vs_exact_kinetic_peak_condition(self):
        R, E, nu = 8.31446261815324, 120000., 1e13
        rates = np.array([1., 2., 5., 10.])
        peaks = [brentq(lambda tp: E / (R * tp ** 2) - nu / b * np.exp(-E / R / tp), 350, 650) for b in rates]
        t = np.linspace(350, 650, 3001)
        y = np.exp(-((t - peaks[0]) / 10) ** 2)
        args = dict(temperature=t.tolist(), temperature_unit='K', signals={'CO': y.tolist()}, signal_unit='A',
                    windows_K={'CO': [[350, 650]]}, prominence=.1)
        r = online.tpd(**args, energy_method='kissinger', peak_temperatures_K=peaks, heating_rates_K_s=rates.tolist())
        self.assertAlmostEqual(r['energy']['E_kJ_mol'], 120, places=8)
        r = online.tpd(**args, energy_method='redhead', heating_rate_K_s=1, prefactor_s=nu)
        self.assertLess(abs(r['energy']['CO'][0]['E_kJ_mol'] - 120), 2)
        with self.assertRaises(ValueError):
            online.tpd(**args, energy_method='redhead', heating_rate_K_s=1)

    def test_isotopologue_windows_cache_route_and_all_route_summaries(self):
        scans = dict(rt_min=[0, 1, 2], ms_level=[1, 1, 1], polarity=[0, 0, 0], centroided=[False] * 3,
                     offsets=[0, 3, 6, 9], mz=[44, 45, 46] * 3, intensity=[10, 2, 1, 20, 4, 2, 30, 6, 3])
        import hashlib
        source = hashlib.sha256(b'online-synthetic').hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            d = {'source': {'sha256': source}, 'ms_scans': scans}
            store.capture(d, tmp)
            r = ms.dispatch('online/channels', {'sha256': source, 'windows': {'44': [43.5, 44.5], '45': [44.5, 45.5]}}, {'data_dir': Path(tmp)})
            self.assertEqual(r['data']['channels']['45'], [2, 4, 6])
            self.assertEqual(r['data']['time'], [0, 60, 120])
            self.assertIn('gas_enrichment', r['labeling_call'])
            self.assertNotIn('enrichment', r)
        for name in ('validate', 'channels', 'align', 'background', 'unmix', 'calibrate', 'faradaic', 'tpd'):
            self.assertIn('online/' + name, ms.ROUTES)
        r = ms.dispatch('online/validate', {'template': 'qms-gas-composition', 'data': data([0, 1], {'2': [1, 2]})}, {})
        self.assertEqual(r['summary']['template'], 'qms-gas-composition')
        for field in ('template', 'parameters', 'engine_version', 'counts', 'warnings', 'timings'):
            self.assertIn(field, r['summary'])
        json.dumps(r, allow_nan=False)
        with self.assertRaisesRegex(ValueError, '未知'):
            ms.dispatch('online/validate', {'data': {}, 'surprise': 1}, {})
        with self.assertRaisesRegex(ValueError, '字段'):
            ms.dispatch('online/align', {'data': data([0, 1], {'2': [1, 2]}), 'reference': {},
                                         'method': 'offset', 'offset_s': 0, 'confirmed': False}, {})

    def test_one_batch_shared_parameters_one_aligned_table(self):
        samples = [{'id': k, 'data': data([0, 1, 2], {'2': [v, 2*v, 3*v]})} for k, v in [('A', 1e-9), ('B', 2e-9)]]
        r = ms.dispatch('online/unmix', {'parameters': {'species': ['H2'], 'template': 'qms-gas-composition'}, 'batch': samples}, {})
        self.assertEqual(r['job_count'], 1)
        self.assertEqual(r['aligned_table']['columns'], ['time_s', 'A / H2', 'B / H2'])
        np.testing.assert_allclose(r['aligned_table']['rows'][1], [1, 2e-9, 4e-9])
        self.assertEqual(r['summary']['counts']['samples'], 2)
        samples[1]['data']['time'] = [0, 2, 4]
        with self.assertRaisesRegex(ValueError, '同一时间'):
            ms.dispatch('online/unmix', {'parameters': {'species': ['H2']}, 'batch': samples}, {})

    def test_unconfirmed_or_inconsistent_physical_controls_rejected(self):
        d = data([0, 1], {'2': [1e-9, 2e-9]})
        with self.assertRaises(ValueError):
            online.channels(data=d, windows={'2': [1.5, 2.5]})
        with self.assertRaises(ValueError):
            online.unmix(d, ['H2'], output_unit='Pa')
        with self.assertRaises(ValueError):
            online.calibrate([1, 2], 'A', 'Pa', sensitivity=1, fit_intercept=True)
        with self.assertRaises(ValueError):
            ms.dispatch('online/tpd', {'template': 'isotope-label-online'}, {})
        with self.assertRaises(ValueError):
            online.tpd([300, 310, 320], 'K', {'CO': [0, 1, 0]}, 'A', {}, .1)
        r = online.channels(data=d, target_time_s=[0, .5, 1])
        np.testing.assert_allclose(r['data']['channels']['2'], [1e-9, 1.5e-9, 2e-9])


if __name__ == '__main__':
    unittest.main()
