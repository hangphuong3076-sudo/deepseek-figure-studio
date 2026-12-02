"""Independent constants / analytic distributions / deterministic synthetic truth.

References and fixture licences: docs/references/ms/chem.md.
"""
import itertools
import json
import math
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from time import perf_counter

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "py"))
import ms
from ms import chem, formula, labeling, library, store


SYNTHETIC_MSP = '''Name: 合成乙醇谱
Formula: C2H6O
MW: 46.07
CAS#: 64-17-5; NIST#: 0
RI: 450
Num Peaks: 4
31 100 "含数字13的注释"; 45 40; 46 20; 29 50

Name: 合成干扰谱
Formula: C3H8O
Num Peaks: 4
31 10; 45 100; 46 90; 60 60
'''


def analytic_binomial(n, p):
    return np.array([math.comb(n, k) * p**k * (1-p)**(n-k) for k in range(n+1)])


class ChemistryTests(unittest.TestCase):
    def test_required_isotope_table_and_hand_checked_values(self):
        required = "H Li B C N O F Na Mg Al Si P S Cl K Ca Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As Se Br Rb Sr Zr Mo Ru Rh Pd Ag Cd In Sn Sb Te I Cs Ba La Ce Pt Au Hg Pb Bi".split()
        self.assertTrue(set(required) <= set(chem.ISOTOPES))
        # Manually compared to NIST source rows, not recomputed through chemistry API.
        for key, mass in {"[1H]": 1.00782503223, "D": 2.01410177812,
                          "[13C]": 13.00335483507, "[18O]": 17.99915961286,
                          "[37Cl]": 36.965902602, "[81Br]": 80.9162897,
                          "[56Fe]": 55.93493633, "[208Pb]": 207.9766525}.items():
            self.assertEqual(chem.monoisotopic_mass({key: 1}), mass)
        for element in required:
            self.assertAlmostEqual(sum(r["abundance"] for r in chem.ISOTOPES[element]["isotopes"]), 1, places=4)
        self.assertEqual(chem.ELECTRON_MASS, 0.0005485799090441)

    def test_parse_groups_hydrates_and_labels(self):
        self.assertEqual(chem.parse_formula("Al2(SO4)3·18H2O"), {"Al": 2, "S": 3, "O": 30, "H": 36})
        self.assertEqual(chem.parse_formula("CuSO4.5H2O"), {"Cu": 1, "S": 1, "O": 9, "H": 10})
        self.assertEqual(chem.parse_formula("[13C]2(CHD)2"), {"[13C]": 2, "C": 2, "H": 2, "[2H]": 2})
        self.assertEqual(chem.parse_formula("Ca(OH)2"), {"Ca": 1, "O": 2, "H": 2})
        self.assertEqual(chem.format_formula("OH2"), "H2O")

    def test_parse_rejects_charge_and_malformed_formula(self):
        for text in ("NH4+", "[Fe]3+", "SO4^2-", "Fe3−", "C6H6•", "H2O⁺"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "电荷"):
                chem.parse_formula(text)
        for text in ("", "()", "C0", "H2O.", ".H2O", "Mg(OH", "Mg)OH(", "[999C]", "Xx2", "C 2", "2"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                chem.parse_formula(text)
        for counts in ({"C": 1.5}, {"C": -1}, {"C": True}, {}):
            with self.assertRaises(ValueError):
                chem.monoisotopic_mass(counts)

    def test_published_compound_masses(self):
        # PubChem PUG REST CID 5793, 2519, 6344, fetched 2026-12-02.
        for text, reference in [("C6H12O6", 180.06338810), ("C8H10N4O2", 194.08037557), ("CH2Cl2", 83.9533555)]:
            # CH2Cl2 differs by 7.15e-8 Da between the published source tables.
            self.assertAlmostEqual(chem.monoisotopic_mass(text), reference, delta=1e-7)
        self.assertAlmostEqual(chem.average_mass("C6H12O6"), 180.156, delta=0.001)
        # Most abundant elemental isotope, not always the lightest (Fe56, Li7).
        self.assertEqual(chem.monoisotopic_mass("Fe"), 55.93493633)
        self.assertEqual(chem.monoisotopic_mass("Li"), 7.0160034366)

    def test_electron_mass_charge_and_adducts(self):
        glucose = 180.06338810418
        proton_shift = 1.00782503223 - 0.0005485799090441
        self.assertAlmostEqual(chem.ion_mz("C6H12O6", "[M+H]+"), glucose + proton_shift, places=10)
        self.assertAlmostEqual(chem.ion_mz("C6H12O6", "[M-H]-"), glucose - proton_shift, places=10)
        self.assertAlmostEqual(chem.ion_mz("C6H12O6", "[M+2H]2+"), glucose / 2 + proton_shift, places=10)
        self.assertAlmostEqual(chem.ion_mz("C6H12O6", "M+•"), glucose - chem.ELECTRON_MASS, places=10)
        self.assertAlmostEqual(chem.ion_mz("C6H12O6", "[2M+H]+"), 2 * glucose + proton_shift, places=10)
        self.assertAlmostEqual(chem.ion_mz("C6H12O6", "[M+Cl]-"), glucose + 34.968852682 + chem.ELECTRON_MASS, places=10)
        self.assertAlmostEqual(chem.ion_mz("C2H6O", "[M+H-H2O]+"), chem.monoisotopic_mass("C2H5") - chem.ELECTRON_MASS)
        with self.assertRaisesRegex(ValueError, "不足"):
            chem.ion_mz("CO2", "[M-H]-")
        with self.assertRaisesRegex(ValueError, "未知加合物"):
            chem.ion_mz("C", "bad")

    def test_ppm_and_rdbe(self):
        self.assertAlmostEqual(chem.ppm_error(500.001, 500), 2)
        self.assertAlmostEqual(chem.tolerance_da(500, 2), 0.001)
        self.assertTrue(chem.within_tolerance(500.0009, 500, 2))
        self.assertFalse(chem.within_tolerance(500.0011, 500, 2))
        self.assertEqual(chem.mass_window(500, 2), (499.999, 500.001))
        self.assertEqual(chem.rdbe("C6H6"), 4)
        self.assertEqual(chem.rdbe("[13C]6H6"), 4)
        with self.assertRaisesRegex(ValueError, "不支持"):
            chem.rdbe("FeCl2")

    def test_glucose_nominal_pattern_against_analytic_polynomial(self):
        # Independent NIST isotope abundance polynomial, no product isotope generator.
        c = analytic_binomial(6, 0.0107)
        h = analytic_binomial(12, 0.000115)
        o = np.array([1.0])
        for _ in range(6):
            o = np.convolve(o, [0.99757, 0.00038, 0.00205])
        reference = np.convolve(np.convolve(c, h), o)
        result = chem.isotope_pattern("C6H12O6", min_rel=0)
        probabilities = [p["probability"] for p in result["peaks"]]
        np.testing.assert_allclose(probabilities, reference, rtol=1e-12, atol=1e-16)
        self.assertAlmostEqual(sum(probabilities), 1, places=12)
        self.assertAlmostEqual(probabilities[1] / probabilities[0], 0.06856008237, delta=1e-10)

    def test_chlorine_and_bromine_patterns(self):
        # NIST Cl35=.7576 / Cl37=.2424 and Br79=.5069 / Br81=.4931.
        peaks = chem.isotope_pattern("[12C][1H]2Cl2", min_rel=0)["peaks"]
        np.testing.assert_allclose([p["probability"] for p in peaks],
                                   [0.7576**2, 2*0.7576*0.2424, 0.2424**2], rtol=1e-12)
        self.assertAlmostEqual(peaks[1]["mz"] - peaks[0]["mz"], 1.99704992, places=8)
        peaks = chem.isotope_pattern("[12C][1H]3Br", min_rel=0)["peaks"]
        np.testing.assert_allclose([p["probability"] for p in peaks], [0.5069, 0.4931], rtol=1e-12)
        self.assertAlmostEqual(peaks[1]["mz"] - peaks[0]["mz"], 1.9979521, places=7)

    def test_fine_structure_resolution_and_charge(self):
        fine = chem.isotope_pattern("C2H5NO2", resolution=1000000, min_rel=1e-6)
        coarse = chem.isotope_pattern("C2H5NO2", resolution=1000, min_rel=1e-6)
        self.assertGreater(len(fine["peaks"]), len(coarse["peaks"]))
        self.assertAlmostEqual(fine["retained_probability"], 1, delta=1e-10)
        peaks = chem.isotope_pattern("C2", charge=2, min_rel=0)["peaks"]
        self.assertAlmostEqual(peaks[1]["mz"] - peaks[0]["mz"], 1.00335483507 / 2, places=10)
        negative = chem.isotope_pattern("C2H6O", adduct="[M-H]-")
        self.assertEqual(negative["charge"], -1)
        self.assertAlmostEqual(negative["peaks"][0]["mz"], chem.ion_mz("C2H6O", "[M-H]-"), places=9)
        for kwargs in ({"charge": 0}, {"min_rel": -1}, {"resolution": 0}, {"charge": -1, "adduct": "[M+H]+"}):
            with self.assertRaises(ValueError):
                chem.isotope_pattern("C2", **kwargs)

    def test_gaussian_area_and_fwhm(self):
        x = np.linspace(99.95, 100.05, 10001)
        profile = chem.gaussian_profile([[100, 2]], 10000, x=x)
        y = np.array(profile["intensity"])
        self.assertAlmostEqual(np.trapezoid(y, x), 2, places=10)
        self.assertAlmostEqual(y[np.argmin(abs(x - 100.005))] / y.max(), 0.5, places=8)


class FormulaTests(unittest.TestCase):
    def test_noisy_true_formula_and_isotope_scoring(self):
        rng = np.random.default_rng(31415)
        for text, adduct, z in [("C6H12O6", "[M+H]+", 1), ("C8H10N4O2", "[M-H]-", -1), ("C20H30O4", "[M+2H]2+", 2)]:
            target = chem.ion_mz(text, adduct)
            noisy = target * (1 + float(rng.uniform(-0.8, 0.8)) * 1e-6)
            result = formula.search(noisy, 2, z, [adduct], top=200)
            self.assertIn(text, [c["formula"] for c in result["candidates"]])
            self.assertTrue(all(abs(c["ppm_error"]) <= 2 for c in result["candidates"]))
        observed = chem.isotope_pattern("C6H12O6", adduct="[M+H]+")
        result = formula.search(chem.ion_mz("C6H12O6", "[M+H]+"), 2, 1, ["[M+H]+"], isotopes_observed=observed)
        self.assertEqual(result["candidates"][0]["formula"], "C6H12O6")
        self.assertAlmostEqual(result["candidates"][0]["isotope_similarity"], 1)
        self.assertIn("candidate_count_within_tolerance", result["ambiguity"])

    def test_bounded_enumeration_matches_bruteforce(self):
        elements = {"C": (0, 5), "H": (0, 12), "N": (0, 2), "O": (0, 3)}
        target = chem.ion_mz("C2H6O", "[M+H]+")
        expected = set()
        for values in itertools.product(*(range(lo, hi+1) for lo, hi in elements.values())):
            counts = {k: n for k, n in zip(elements, values) if n}
            if counts and abs(chem.ppm_error(target, chem.ion_mz(counts, "[M+H]+"))) < 3000:
                expected.add(chem.format_formula(counts))
        result = formula.search(target, 3000, 1, ["[M+H]+"], elements=elements, rules="none", top=1000)
        self.assertEqual({c["formula"] for c in result["candidates"]}, expected)

    def test_golden_rule_thresholds_and_disable(self):
        checks = formula.rule_checks("C10H20N2O4")
        self.assertTrue(all(v["passed"] for v in checks.values()))
        self.assertFalse(formula.rule_checks("C10H32")["h_c"]["passed"])
        self.assertFalse(formula.rule_checks("C10H20O13")["heteroatom"]["passed"])
        self.assertFalse(formula.rule_checks("C26H28N17OP3S8")["element_probability"]["passed"])
        self.assertTrue(formula.rule_checks("C10H20N13")["heteroatom"]["passed"])
        self.assertFalse(formula.rule_checks("C10H20N14")["heteroatom"]["passed"])
        self.assertTrue(all(v["passed"] is None for v in formula.rule_checks("C10H32", "none").values()))
        self.assertIsNone(formula.rule_checks("FeCl2")["rdbe"]["passed"])

    def test_search_charge_and_bounds_fail_clearly(self):
        for kwargs in ({"charge": -1, "adducts": ["[M+H]+"]},
                       {"charge": 1, "adducts": []},
                       {"charge": 1, "adducts": ["[M+H]+"], "elements": {"C": (3, 1)}}):
            with self.assertRaises(ValueError):
                formula.search(500, 2, **kwargs)

    def test_mz500_timing(self):
        started = perf_counter()
        result = formula.search(500, 2, 1, ["[M+H]+"])
        elapsed = perf_counter() - started
        print("\nMS_CHEM_BENCH search_mz500_CHNOPS_2ppm_s=%.6f candidates=%d" % (elapsed, result["ambiguity"]["candidate_count_within_tolerance"]))
        self.assertGreater(result["ambiguity"]["candidate_count_within_tolerance"], 0)


class LibraryTests(unittest.TestCase):
    def test_lenient_optional_fields_and_strict(self):
        for value in ('', '-1', 'Z artifact', 'Like tag compound', 'mass 42', 'NaN'):
            for field, target in [('EXACTMASS', 'exact_mass'), ('MW', 'mw'),
                                  ('RETENTIONINDEX', 'ri'), ('RETENTIONTIME', 'rt_min')]:
                with self.subTest(value=value, field=field):
                    text = 'Name: 合成\n%s: %s\nNum Peaks: 1\n43 100' % (field, value)
                    result = library.load_msp(text)
                    self.assertIsNone(result['records'][0][target])
                    self.assertEqual(result['records'][0]['metadata'][field], value)
                    self.assertEqual(result['summary']['counts']['optional_numeric_invalid'][target], 1)
                    with self.assertRaises(ValueError):
                        library.load_msp(text, strict=True)

    def test_lenient_bad_records_recover_all_formats(self):
        good = 'Name: 好记录\nNum Peaks: 1\n43 100'
        bad = ['Formula: C\nNum Peaks: 1\n43 10', 'Name: 空峰\nNum Peaks: 1',
               'Name: 峰数不符\nNum Peaks: 2\n43 10', 'Name: 坏峰行\nNum Peaks: 1\nno peaks']
        result = library.load_msp('\n\n'.join(bad+[good]))
        self.assertEqual(result['diagnostics']['records_seen'], 5)
        self.assertEqual(result['diagnostics']['records_skipped'], 4)
        self.assertEqual(sum(result['diagnostics']['skip_reasons'].values()), 4)
        self.assertEqual(result['records'][0]['name'], '好记录')
        for parser, record in [
            (library.load_massbank, 'CH$NAME: 好记录\nCH$EXACT_MASS: \nPK$NUM_PEAK: 1\nPK$PEAK: m/z int\n43 10\n//\n'),
            (library.load_jcamp, '##TITLE=好记录\n##DATA TYPE=MASS SPECTRUM\n##EXACTMASS=Like tag compound\n##NPOINTS=1\n##PEAK TABLE=(XY..XY)\n43 10\n##END=\n')]:
            missing_name = '\n'.join(line for line in record.splitlines()
                                     if not line.startswith(('CH$NAME:', '##TITLE=')))+'\n'
            wrong_count = record.replace('PK$NUM_PEAK: 1','PK$NUM_PEAK: 2').replace('##NPOINTS=1','##NPOINTS=2')
            broken = [missing_name,record.replace('43 10',''),wrong_count,record.replace('43 10','bad peak')]
            result = parser(''.join(broken)+record)
            self.assertEqual(result['diagnostics']['records_seen'], 5)
            self.assertEqual(result['diagnostics']['records_skipped'], 4)
            self.assertIsNone(result['records'][0]['exact_mass'])
            self.assertEqual(result['diagnostics']['optional_numeric_invalid']['exact_mass'], 1)
            with self.assertRaises(ValueError):
                parser(record, strict=True)
        with tempfile.TemporaryDirectory() as temp:
            text = good.replace('Num Peaks:', 'EXACTMASS: \nNum Peaks:')
            library.load(text=text,data_dir=temp)
            with self.assertRaises(ValueError):
                library.load(text=text,data_dir=temp,strict=True)

    def test_sparse_prefilter_exact_synthetic_and_cache(self):
        rng = np.random.default_rng(1202)
        records = []
        for i in range(500):
            masses = np.sort(rng.choice(np.arange(20, 201), size=18, replace=False))
            records.append({'id':str(i), 'name':'合成%04d'%i,
                            'peaks':np.column_stack((masses,rng.uniform(1,100,18))).tolist()})
        loaded = {'records':records}
        queries = [records[i]['peaks'] for i in (5, 90, 200)]
        for mode in ('identity', 'similarity'):
            for q in queries:
                fast = library.match(q,loaded, mode=mode, approximate=True)
                exact = library.match(q,loaded,mode=mode,exhaustive=True)
                self.assertTrue(fast['summary']['parameters']['prefilter_used'])
                self.assertEqual([h['id'] for h in fast['hits']], [h['id'] for h in exact['hits']])
                np.testing.assert_allclose([h['score'] for h in fast['hits']], [h['score'] for h in exact['hits']])
        fallback = library.match(queries[0],loaded,ion_tol_da=0.6)
        self.assertFalse(fallback['summary']['parameters']['prefilter_used'])
        # A zero-overlap prefilter tie must retain the public name tie-break.
        reversed_names = {'records':list(reversed(records))}
        self.assertEqual([h['name'] for h in library.match([[999,10]],reversed_names)['hits']],
                         [h['name'] for h in library.match([[999,10]],reversed_names,exhaustive=True)['hits']])
        with tempfile.TemporaryDirectory() as temp:
            a = library.load(text=SYNTHETIC_MSP,data_dir=temp)
            library.match(queries[0],a)
            caches = list(Path(temp).rglob('*.npz'))
            self.assertEqual(len(caches), 1)
            mtime = caches[0].stat().st_mtime_ns
            b = library.load(text=SYNTHETIC_MSP,data_dir=temp)
            self.assertTrue(library.match(queries[0],b)['summary']['counts']['index_cache_hit'])
            self.assertEqual(caches[0].stat().st_mtime_ns,mtime)
            c = library.load(text=SYNTHETIC_MSP.replace('31 100','31 90'),data_dir=temp)
            library.match(queries[0],c)
            self.assertNotEqual(a['sha256'],c['sha256'])
            self.assertEqual(len(list(Path(temp).rglob('*.npz'))),2)
            with patch.object(library,'INDEX_VERSION','synthetic-next-index'):
                d = library.load(text=SYNTHETIC_MSP,data_dir=temp)
                library.match(queries[0],d)
            self.assertEqual(len(list(Path(temp).rglob('*.npz'))),3)
        batch = library.match_many(queries,loaded)
        self.assertEqual(len(batch['results']),3)
        fractional = {'records':[{'name':'同名义箱','peaks':[[43.1,10],[43.2,20],[57.1,5]]}]}
        index,_ = library._index(fractional,fractional['records'])
        self.assertAlmostEqual(float(index['matrix'].multiply(index['matrix']).sum()),1)

    def test_default_exhaustive_for_adversarial_prefilters(self):
        q = [[10,1],[20,1],[30,1]]
        composite_case = {'records':[{'id':'dot','name':'dot','peaks':[[10,100],[20,1],[30,1]]},
                                    {'id':'ratio','name':'ratio','peaks':q+[[40,.1]]}]}
        self.assertEqual(library.match(q, composite_case, top=1, prefilter_k=1)['hits'][0]['id'], 'ratio')
        self.assertEqual(library.match(q, composite_case, top=1, prefilter_k=1, approximate=True)['hits'][0]['id'], 'dot')
        query = [[43.49,100],[57.49,50]]
        records = [{'id':'true','name':'true','peaks':[[43.51,100],[57.51,50]]},
                   {'id':'wrong','name':'wrong','peaks':[[43,100],[57,50]]}]
        loaded = {'records':records}
        exact = library.match(query, loaded, top=1, prefilter_k=1, ion_tol_da=.05, exhaustive=True)
        default = library.match(query, loaded, top=1, prefilter_k=1, ion_tol_da=.05)
        approx = library.match(query, loaded, top=1, prefilter_k=1, ion_tol_da=.05, approximate=True)
        self.assertEqual(default['hits'], exact['hits'])
        self.assertEqual(default['hits'][0]['id'], 'true')
        self.assertEqual(approx['hits'][0]['id'], 'wrong')
        self.assertEqual(default['summary']['parameters']['ranking_guarantee'], 'exhaustive')
        self.assertEqual(approx['summary']['parameters']['ranking_guarantee'], 'approximate')
        self.assertTrue(any('近似检索' in w for w in approx['summary']['warnings']))
        self.assertFalse(library.match(query, loaded, approximate=True, exhaustive=True)['summary']['parameters']['prefilter_used'])
        # Exercise ties, no overlap, >K groups, per-record RI and both ranking modes.
        records += [{**records[0], 'id':'copy','ri':1000},
                    {'id':'same-score','name':'other name','peaks':records[0]['peaks'],'ri':999}]
        loaded = {'records':records}
        for mode, grouped, q in itertools.product(('identity','similarity'), (True,False), (query, [[999,1]])):
            params = dict(top=3, prefilter_k=1, ion_tol_da=.05, mode=mode, group_duplicates=grouped, ri=1000, ri_tol=20)
            a = library.match(q, loaded, **params)
            b = library.match(q, loaded, exhaustive=True, **params)
            self.assertEqual(a['hits'], b['hits'])
            self.assertEqual(a['ambiguity'], b['ambiguity'])
        for value in ('false', 1, None):
            with self.assertRaises(ValueError):
                library.match(query, loaded, approximate=value)

    def test_vector_scores_all_rows_and_exact_ranking_on_alignment_edges(self):
        rng = np.random.default_rng(1203)
        records = [{'id': str(i), 'name': 'same' if i < 4 else 'row%03d' % i,
                    'ri': None if i % 3 == 0 else 900+i,
                    'peaks': np.column_stack((np.sort(rng.choice(np.arange(1, 100), 12, replace=False)),
                                              rng.uniform(1, 100, 12))).tolist()} for i in range(60)]
        records += [dict(records[0], id='copy', ri=1000),
                    {'id': 'fractional', 'name': 'same', 'ri': 1000,
                     'peaks': [[10.49, 100], [10.51, 50], [11.49, 20], [43, 10]]},
                    {'id': 'scaled1', 'name': 'tie', 'peaks': [[10, 10], [20, 5]]},
                    {'id': 'scaled2', 'name': 'tie', 'peaks': [[10, 20], [20, 10]]}]
        loaded = {'records': records}
        index, _ = library._index(loaded, records)
        queries = (records[0]['peaks'], [[10, 100], [12, 20], [44, 5]],
                   [[10.5, 100], [11.5, 40], [43.1, 5]],  # shared query / greedy tie
                   [[10.49, 100], [10.51, 40], [43.49, 5]],  # several queries per bin
                   [[10, 10], [20, 5]], [[999, 1]], [[.1, 100], [1, 10]],
                   [[10, 1e-50], [20, 1e50]])
        for query, tolerance in itertools.product(queries, (0, .02, .05, .5, .99, 1.1)):
            q = chem.peak_array(query)
            actual, _ = library._all_scores(q, index, tolerance, False)
            expected = [[library._scores(q, index['arrays'][group[0]], tolerance)[key]
                         for key in library._SCORE_FIELDS] for group in index['groups']]
            np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-12)
            for mode, grouped, ri in itertools.product(('identity', 'similarity'), (False, True), (None, 1000)):
                params = dict(top=8, mode=mode, group_duplicates=grouped, ion_tol_da=tolerance,
                              ri=ri, ri_tol=20 if ri is not None else None)
                actual = library.match(query, loaded, **params)
                expected = library.match(query, loaded, exhaustive=True, **params)
                self.assertEqual(actual['hits'], expected['hits'])
                self.assertEqual(actual['ambiguity'], expected['ambiguity'])

    def test_roundoff_ties_duplicate_ri_and_empty_eligible_set(self):
        q = [[10, 100], [20, 40], [30, 20]]
        records = [{'id': str(i), 'name': 'same', 'peaks': [[m, v*(1+i*1e-14)] for m, v in q],
                    'ri': 1000+i} for i in range(12)]
        records += [dict(records[0], id='copy', ri=1005)]
        loaded = {'records': records}
        for grouped, mode, ri in itertools.product((True, False), ('identity', 'similarity'), (1000, 2000)):
            params = dict(top=5, group_duplicates=grouped, mode=mode, ri=ri, ri_tol=20)
            actual = library.match(q, loaded, **params)
            expected = library.match(q, loaded, exhaustive=True, **params)
            self.assertEqual(actual['hits'], expected['hits'])
            self.assertEqual(actual['ambiguity'], expected['ambiguity'])

    def test_alignment_keeps_original_rounded_tolerance_endpoints(self):
        # abs(1.1-1) > .1 in binary64, but 1.1-.1 == 1: the original
        # inclusive searchsorted interval includes this match.
        loaded = {'records': [{'id': 'edge', 'name': 'edge', 'peaks': [[1, 100], [2, 40]]},
                              {'id': 'fractional', 'name': 'fractional', 'peaks': [[1.2, 100], [2.2, 40]]}]}
        query = [[1.1, 100], [2.1, 40]]
        actual = library.match(query, loaded, ion_tol_da=.1)
        expected = library.match(query, loaded, ion_tol_da=.1, exhaustive=True)
        self.assertEqual(actual['hits'], expected['hits'])
        self.assertEqual(actual['ambiguity'], expected['ambiguity'])
        self.assertTrue(all(h['matched_peaks'] == 2 for h in actual['hits']))

    def test_msp_metadata_quotes_cache_and_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            first = library.load(text=SYNTHETIC_MSP, data_dir=temp)
            second = library.load(text=SYNTHETIC_MSP, data_dir=temp)
            self.assertFalse(first["cache_hit"])
            self.assertTrue(second["cache_hit"])
            self.assertEqual(first["sha256"], second["sha256"])
            self.assertEqual(first["records"][0]["cas"], "64-17-5")
            self.assertEqual(first["records"][0]["ri"], 450)
            self.assertEqual(len(first["records"][0]["peaks"]), 4)
            self.assertEqual(library.load_cached(temp, first["sha256"])["records"], first["records"])
            path = Path(temp) / "test.msp"
            path.write_text(SYNTHETIC_MSP, encoding="utf-8")
            self.assertEqual(library.load(path=path, data_dir=temp)["records"], first["records"])
        with self.assertRaises(ValueError):
            library.load_msp("Name: missing peaks\nNum Peaks: 2\n31 100")

    def test_massbank_and_jcamp_metadata(self):
        text = '''ACCESSION: synthetic
CH$NAME: 合成
CH$FORMULA: C2H6O
CH$EXACT_MASS: 46.0418648
CH$LINK: CAS 64-17-5
AC$CHROMATOGRAPHY: RETENTION_INDEX 450
LICENSE: CC0
PK$ANNOTATION: m/z formula
  31 CH3O+
PK$NUM_PEAK: 2
PK$PEAK: m/z int. rel.int.
 31 100 999
 45 40 400
//
'''
        record = library.load_massbank(text)["records"][0]
        self.assertEqual(record["ri"], 450)
        self.assertEqual(record["cas"], "64-17-5")
        self.assertIn("31 CH3O+", record["metadata"]["PK$ANNOTATION"])
        jcamp = '''##TITLE=合成
##JCAMP-DX=5.00
##DATA TYPE=MASS SPECTRUM
##MOLFORM=C2H6O
##CAS REGISTRY NO=64-17-5
##XFACTOR=0.1
##YFACTOR=2
##NPOINTS=2
##PEAK TABLE=(XY..XY)
310,50;450,20 $$ 注释
##END=
'''
        record = library.load_jcamp(jcamp)["records"][0]
        self.assertEqual(record["peaks"], [[31, 100], [45, 40]])
        self.assertEqual(record["formula"], "C2H6O")
        self.assertEqual(record["cas"], "64-17-5")
        for invalid in (jcamp.replace("MASS SPECTRUM", "CONTINUOUS MASS SPECTRUM"),
                        jcamp.replace("310,50;450,20", "A10B0")):
            with self.assertRaises(ValueError):
                library.load_jcamp(invalid)

    def test_synthetic_match_reverse_and_ri(self):
        loaded = library.load_msp(SYNTHETIC_MSP)
        query = loaded["records"][0]["peaks"]
        hit = library.match(query, loaded)["hits"][0]
        self.assertEqual(hit["name"], "合成乙醇谱")
        self.assertAlmostEqual(hit["score"], 1)
        self.assertEqual(hit["status"], "tentative")
        contaminated = query + [[200, 50]]
        hit = library.match(contaminated, loaded)["hits"][0]
        self.assertGreater(hit["reverse_match"], hit["weighted_dot"])
        self.assertAlmostEqual(hit["reverse_match"], 1)
        hit = library.match(query, loaded, ri=455, ri_tol=20)["hits"][0]
        self.assertEqual(hit["status"], "supported by RI")
        filtered = library.match(query, loaded, ri=600, ri_tol=10)
        self.assertNotIn("合成乙醇谱", [h["name"] for h in filtered["hits"]])
        similarity = library.match(query, loaded, ri=600, ri_tol=10, mode="similarity")
        target = next(h for h in similarity["hits"] if h["name"] == "合成乙醇谱")
        self.assertLess(target["ri_penalty"], 1e-10)
        with self.assertRaises(ValueError):
            library.match(query, loaded, ri=450)

    def test_weighted_dot_and_neighbor_term_by_hand(self):
        query = [[10, 1], [20, 4], [30, 9]]
        reference = [[10, 4], [20, 4], [30, 9]]
        qw = np.array([10**3, 20**3 * 4**0.6, 30**3 * 9**0.6])
        rw = np.array([10**3 * 4**0.6, 20**3 * 4**0.6, 30**3 * 9**0.6])
        dot = np.dot(qw, rw)**2 / (np.dot(qw, qw) * np.dot(rw, rw))
        loaded = [{"name": "参考", "peaks": reference}]
        hit = library.match(query, loaded)["hits"][0]
        self.assertAlmostEqual(hit["weighted_dot"], dot)
        self.assertAlmostEqual(hit["neighbor_ratio"], (0.25 + 1) / 2)
        self.assertAlmostEqual(hit["composite"], (dot + 0.625) / 2)

    def test_open_massbank_ei_fixtures_and_noisy_retrieval(self):
        paths = [HERE / "fixtures" / "instruments" / ("MSBNK-GL_Sciences_Inc-GLS0000%d.txt" % i) for i in (1, 2)]
        text = "\n".join(path.read_text(encoding="utf-8") for path in paths)
        loaded = library.load_massbank(text)
        self.assertEqual(len(loaded["records"]), 2)
        rng = np.random.default_rng(20261202)
        for record in loaded["records"]:
            self.assertEqual(record["metadata"]["LICENSE"], "CC BY-SA")
            self.assertIn("EI-B", record["metadata"]["AC$INSTRUMENT_TYPE"])
            query = np.array(record["peaks"])
            query[:, 1] *= rng.uniform(0.97, 1.03, size=len(query))
            result = library.match(query, loaded, ion_tol_da=0.1)
            self.assertEqual(result["hits"][0]["id"], record["id"])
            self.assertGreater(result["hits"][0]["score"], 0.97)


class LabelingTests(unittest.TestCase):
    def test_full_glucose_cluster_other_elements_and_charge(self):
        truth = np.array([0.1, 0.15, 0.05, 0.2, 0.1, 0.15, 0.25])
        background = analytic_binomial(12, 0.000115)
        for _ in range(6):
            background = np.convolve(background, [0.99757, 0.00038, 0.00205])
        measured = np.zeros(len(background) + 6)
        for j, fraction in enumerate(truth):
            carbon = np.convolve(analytic_binomial(6-j, 0.0107), analytic_binomial(j, 0.99))
            measured += fraction * np.convolve(carbon, background)
        result = labeling.correct_natural_abundance(measured, "C6H12O6", charge=2)
        np.testing.assert_allclose(result["corrected_fractions"], truth, atol=1e-11)
        self.assertAlmostEqual(result["bin_origin_mz"], (180.06338810418 - 2 * chem.ELECTRON_MASS) / 2)
        self.assertLess(result["residual_l2"], 1e-12)

    def test_correct_13c_synthetic_independent_binomials(self):
        truth = np.array([0.05, 0.1, 0.2, 0.25, 0.15, 0.1, 0.15])
        measured = np.zeros(7)
        for j, fraction in enumerate(truth):
            # 6-j natural C sites, j tracer-derived sites at 99% atom purity.
            distribution = np.convolve(analytic_binomial(6-j, 0.0107), analytic_binomial(j, 0.99))
            measured += fraction * distribution
        result = labeling.correct_natural_abundance(measured, "C6", tracer_purity=0.99)
        np.testing.assert_allclose(result["corrected_fractions"], truth, atol=1e-12)
        self.assertAlmostEqual(result["mean_enrichment"], float(np.dot(np.arange(7), truth)))
        self.assertAlmostEqual(result["fractional_enrichment"], float(np.dot(np.arange(7), truth)) / 6)
        self.assertLess(result["residual_l2"], 1e-12)

    def test_derivatization_is_natural_not_tracer_sites(self):
        truth = np.array([0.2, 0.5, 0.3])
        measured = np.zeros(4)
        for j, fraction in enumerate(truth):
            measured += fraction * np.convolve(analytic_binomial(3-j, 0.0107), analytic_binomial(j, 0.98))
        result = labeling.correct_natural_abundance(measured, "C2", tracer_purity=0.98, derivatization="C")
        np.testing.assert_allclose(result["corrected_fractions"], truth, atol=1e-12)

    def test_18o_and_noisy_nonnegative_fit(self):
        truth = np.array([0.2, 0.3, 0.5])
        measured = np.zeros(5)
        for j, fraction in enumerate(truth):
            natural = np.array([1.0])
            for _ in range(2-j):
                natural = np.convolve(natural, [0.99757, 0.00038, 0.00205])
            tracer = np.array([1.0])
            for _ in range(j):
                tracer = np.convolve(tracer, [0.01, 0, 0.99])
            measured += fraction * np.convolve(natural, tracer)
        result = labeling.correct_natural_abundance(measured, "O2", tracer="18O")
        np.testing.assert_allclose(result["corrected_fractions"], truth, atol=1e-12)
        result = labeling.correct_natural_abundance([0.98, 0.02, 0, 0, 0, 0, 0], "C6")
        self.assertTrue(all(x >= 0 for x in result["corrected_fractions"]))
        self.assertGreater(result["residual_l2"], 0)
        for values in ([1, -1, 0], [0, 0, 0], [1, float("nan"), 0], [1, 0]):
            with self.assertRaises(ValueError):
                labeling.correct_natural_abundance(values, "C2")

    def test_13co2_removes_oxygen_natural_contribution(self):
        oxygen = np.convolve([0.99757, 0.00038, 0.00205], [0.99757, 0.00038, 0.00205])
        signal = np.convolve([0.3, 0.7], oxygen)
        result = labeling.gas_enrichment(dict(zip(range(44, 50), signal)), "CO2", "13C")
        self.assertAlmostEqual(result["label_atom_fraction"], 0.7, places=10)
        np.testing.assert_allclose([r["fraction"] for r in result["isotopologue_fractions"]], [0.3, 0.7], atol=1e-12)

    def test_15n2_18o2_hd_gases_and_missing_channels(self):
        nitrogen = labeling.gas_enrichment({28: 0.1, 29: 0.4, 30: 0.5}, "N2", "15N")
        self.assertAlmostEqual(nitrogen["label_atom_fraction"], 0.7)
        oxygen = labeling.gas_enrichment({32: 0.25, 34: 0.5, 36: 0.25}, "O2", "18O")
        self.assertAlmostEqual(oxygen["label_atom_fraction"], 0.5)
        np.testing.assert_allclose([r["fraction"] for r in oxygen["isotopologue_fractions"]], [0.25, 0.5, 0.25])
        self.assertTrue(any("17O" in w for w in oxygen["warnings"]))
        hydrogen = labeling.gas_enrichment({2: 0.2, 3: 0.3, 4: 0.5}, "H2", "D")
        self.assertAlmostEqual(hydrogen["label_atom_fraction"], 0.65)
        for channels, species, tracer in [({44: 1}, "CO2", "13C"), ({18: 1}, "O2", "18O"), ({17: 1}, "NH3", "15N")]:
            with self.assertRaises(ValueError):
                labeling.gas_enrichment(channels, species, tracer)

    def test_carbon_monoxide_and_carbon_dioxide_18o(self):
        truth = np.array([0.2, 0.5, 0.3])
        # Carbon is non-tracer and has its NIST natural 13C abundance.
        molecular = np.convolve([truth[0], 0, truth[1], 0, truth[2]], [0.9893, 0.0107])
        result = labeling.gas_enrichment(dict(zip(range(44, 50), molecular)), "CO2", "18O")
        self.assertAlmostEqual(result["label_atom_fraction"], 0.55, places=10)
        oxygen = np.convolve([0.65, 0.35], [0.99757, 0.00038, 0.00205])
        result = labeling.gas_enrichment(dict(zip(range(28, 32), oxygen)), "CO", "13C")
        self.assertAlmostEqual(result["label_atom_fraction"], 0.35, places=10)
        # CO18O with 16O/17O/18O independently observable at 28/29/30 (plus C13 tail31).
        oxygen = np.convolve([0.2, 0.1, 0.7], [0.9893, 0.0107])
        result = labeling.gas_enrichment(dict(zip(range(28, 32), oxygen)), "CO", "18O")
        self.assertAlmostEqual(result["label_atom_fraction"], 0.7, places=10)
        self.assertIsNone(result["summary"]["parameters"]["oxygen17_assumption"])


class RouteTests(unittest.TestCase):
    def test_cached_record_and_grouped_match_batch_contract(self):
        text = SYNTHETIC_MSP + '\n' + SYNTHETIC_MSP.split('\n\n')[0] + '\n'
        text = text.replace('CAS#:', 'LICENSE: CC0\nCOLLISIONENERGY: 70eV\nIONMODE: Positive\nINCHIKEY: synthetic\nSMILES: CCO\nCAS#:')
        with tempfile.TemporaryDirectory() as temp:
            ctx = {'data_dir':temp}
            loaded = ms.dispatch('chem/library/load',{'text':text},ctx)
            request = {'library_sha256':loaded['sha256'], 'record_id':'2'}
            record = ms.dispatch('chem/library/record',request,ctx)
            self.assertEqual(record['record']['id'],'2')
            self.assertEqual(record['record']['metadata']['COLLISIONENERGY'],'70eV')
            self.assertTrue({'LICENSE','IONMODE','INCHIKEY','SMILES'} <= set(record['record']['metadata']))
            query = record['record']['peaks']
            body = {'library_sha256':loaded['sha256'],'query_peaks':query,'centroided':True}
            grouped = ms.dispatch('chem/library/match',body,ctx)
            ungrouped = ms.dispatch('chem/library/match',{**body,'group_duplicates':False},ctx)
            hit = grouped['hits'][0]
            self.assertEqual(hit['record_id'],hit['id'])
            self.assertEqual(hit['group_size'],2)
            self.assertEqual(hit['group_record_ids'],['0','2'])
            self.assertEqual(len(grouped['hits']),2)
            self.assertEqual(len(ungrouped['hits']),3)
            self.assertEqual(grouped['ambiguity']['candidate_count'],3)
            self.assertEqual(grouped['ambiguity']['distinct_candidate_count'],2)
            self.assertEqual(grouped['ambiguity']['top1_top2_score_gap'],0)
            self.assertGreater(grouped['ambiguity']['top1_top2_distinct_gap'],.05)
            self.assertFalse(grouped['ambiguity']['ambiguous'])
            batch = ms.dispatch('chem/library/match-batch',{'library_sha256':loaded['sha256'],
                'queries':[query], 'centroided':True, 'group_duplicates':False},ctx)
            self.assertEqual(len(batch['results'][0]['hits']),3)
            for route, api_request in [('chem/library/match', body), ('chem/library/match-batch',
                    {'library_sha256':loaded['sha256'], 'queries':[query], 'centroided':True})]:
                for approximate in (False, True):
                    result = ms.dispatch(route, {**api_request,'approximate':approximate,'top':1,'prefilter_k':1},ctx)
                    result = result['results'][0] if 'results' in result else result
                    self.assertEqual(result['summary']['parameters']['prefilter_used'], approximate)
                invalid = {**api_request, 'approximate':'false'}
                with self.assertRaises(ValueError):
                    ms.dispatch(route, invalid, ctx)
                check = ms.dispatch('chem/validate', {**invalid, 'operation':route.removeprefix('chem/')},ctx)
                self.assertFalse(check['valid'])
            json.dumps(record,allow_nan=False)
            with self.assertRaises(ms.NotFound):
                ms.dispatch('chem/library/record',{**request,'record_id':'unknown'},ctx)
            with self.assertRaises(ms.NotFound):
                ms.dispatch('chem/library/record',{**request,'library_sha256':'a'*64},ctx)
            with self.assertRaises(ValueError):
                ms.dispatch('chem/library/record',{**request,'library_sha256':'../bad'},ctx)
            with self.assertRaises(ValueError):
                ms.dispatch('chem/library/match',{**body,'group_duplicates':'false'},ctx)

    def test_duplicate_key_preserves_different_spectra_and_best_ri_record(self):
        records = [{'id':'a','name':'  Ａ B ','peaks':[[43,100],[57,50]],'ri':900},
                   {'id':'b','name':'a  b','peaks':[[43,100],[57,50]],'ri':1000},
                   {'id':'c','name':'a b','peaks':[[43,100],[57,49]],'ri':1000},
                   {'id':'d','name':'a-b','peaks':[[43,100],[57,50]],'ri':1000}]
        loaded = {'records':records}
        result = library.match(records[0]['peaks'],loaded,ri=1000,ri_tol=200,prefilter_k=1,top=1)
        self.assertEqual(result['hits'][0]['id'],'b')
        self.assertEqual(result['hits'][0]['group_record_ids'],['a','b'])
        self.assertEqual(result['summary']['counts']['library_groups'],3)
        self.assertEqual(result['ambiguity']['distinct_candidate_count'],3)

    def test_preflight_rejects_invalid_measurements_before_computing(self):
        cases = [
            {"operation": "formula-search", "centroided": False, "mz": 500, "tolerance_ppm": 2, "charge": 1, "adducts": ["[M+H]+"]},
            {"operation": "formula-search", "centroided": True, "mz": 500, "tolerance_ppm": 2, "charge": 1, "adducts": ["[M+H]+"], "polarity": -1},
            {"operation": "isotope-pattern", "formula": "C2", "resolution": -1},
            {"operation": "labeling/correct", "formula": "C2", "measured": [1, -1, 1]},
            {"operation": "labeling/gas", "species": "CO2", "tracer": "13C", "channels": {44: 1}},
            {"operation": "mass", "formula": "C2", "scan_count": 0},
            {"operation": "mass", "formula": "C2", "mz_unit": "eV"},
            {"operation": "mass", "formula": "C2", "mass_range": [500, 20]},
        ]
        for body in cases:
            with self.subTest(body=body):
                result = ms.dispatch("chem/validate", body, {})
                self.assertFalse(result["valid"])
                self.assertTrue(result["errors"])

    def test_all_inline_routes_json_and_centroid_gate(self):
        with tempfile.TemporaryDirectory() as temp:
            ctx = {"data_dir": Path(temp)}
            requests = {
                "formula/parse": {"formula": "C6H12O6"},
                "mass": {"formula": "C6H12O6", "adduct": "[M+H]+"},
                "isotope-pattern": {"formula": "C2H6O", "resolution": 10000, "profile": True, "profile_points": 200},
                "formula-search": {"mz": 181.07066456, "tolerance_ppm": 2, "charge": 1, "adducts": ["[M+H]+"], "centroided": True},
                "labeling/correct": {"formula": "C2", "measured": [0.8, 0.15, 0.05]},
                "labeling/gas": {"channels": {28: 0.5, 29: 0.3, 30: 0.2}, "species": "N2", "tracer": "15N"},
                "validate": {"operation": "formula-search", "mz": 500, "tolerance_ppm": 2, "charge": 1, "adducts": ["[M+H]+"], "centroided": True},
                "library/load": {"text": SYNTHETIC_MSP},
            }
            for name, body in requests.items():
                with self.subTest(route=name):
                    result = ms.dispatch("chem/" + name, body, ctx)
                    self.assertIn("summary", result)
                    self.assertTrue(set(("template", "parameters", "engine_version", "counts", "warnings", "timings")) <= set(result["summary"]))
                    json.dumps(result, ensure_ascii=False, allow_nan=False)
            loaded = ms.dispatch("chem/library/load", {"text": SYNTHETIC_MSP}, ctx)
            body = {"library_sha256": loaded["sha256"], "query_peaks": [[31, 100], [45, 40], [46, 20], [29, 50]], "centroided": True}
            self.assertTrue(ms.dispatch("chem/library/match", body, ctx)["hits"])
            batch = ms.dispatch('chem/library/match-batch', {'library_sha256':loaded['sha256'],
                'queries':[body['query_peaks']]*2,'centroided':True},ctx)
            self.assertEqual(len(batch['results']),2)
            json.dumps(batch,allow_nan=False)
            body["centroided"] = False
            with self.assertRaisesRegex(ValueError, "质心"):
                ms.dispatch("chem/library/match", body, ctx)
            invalid = ms.dispatch("chem/validate", {"operation": "formula-search", "mz": 500}, ctx)
            self.assertFalse(invalid["valid"])

    def test_cached_scan_library_match_enforces_actual_centroid_flag(self):
        with tempfile.TemporaryDirectory() as temp:
            sha = "d" * 64
            scans = {"rt_min": [1, 2], "ms_level": [1, 1], "polarity": [1, 1],
                     "centroided": [True, False], "offsets": [0, 3, 6],
                     "mz": [31, 45, 46, 31, 45, 46], "intensity": [100, 40, 20, 100, 40, 20]}
            store.capture({"source": {"sha256": sha}, "ms_scans": scans}, temp)
            loaded = library.load(text=SYNTHETIC_MSP, data_dir=temp)
            body = {"sha256": sha, "scan_index": 0, "library_sha256": loaded["sha256"]}
            self.assertTrue(ms.dispatch("chem/library/match", body, {"data_dir": temp})["hits"])
            body["scan_index"] = 1
            with self.assertRaisesRegex(ValueError, "轮廓谱"):
                ms.dispatch("chem/library/match", body, {"data_dir": temp})


if __name__ == "__main__":
    unittest.main()
