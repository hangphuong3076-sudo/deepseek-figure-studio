"""Independent binomial expectations for the molecular-envelope fit convention."""
import math
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "py"))
from ms import chem, formula, dispatch, store


class FormulaEnvelopeTests(unittest.TestCase):
    # NIST representative masses/abundances, already sourced in presets/ms_isotopes.json.
    def pattern(self, element, light, heavy, fraction):
        return [[(2-k)*light + k*heavy - chem.ELECTRON_MASS,
                 math.comb(2, k)*(1-fraction)**(2-k)*fraction**k] for k in range(3)]

    def fit(self, element, pattern, observed):
        result = formula.search(pattern[0][0], 1, 1, ["M+•"],
                                elements={element: [2, 2]}, rules="none", isotopes_observed=observed)
        self.assertEqual(len(result["candidates"]), 1)
        return result

    def test_missing_m_plus_one_and_extra_envelope_peak_have_zero_filled_channels(self):
        pattern = self.pattern("C", 12, 13.00335483507, .0107)
        intensities = [p[1] for p in pattern]
        full_norm = math.sqrt(sum(p*p for p in intensities))
        missing = [pattern[0], pattern[2]]
        result = self.fit("C", pattern, missing)
        expected = math.sqrt(intensities[0]**2 + intensities[2]**2) / full_norm
        self.assertAlmostEqual(result["candidates"][0]["isotope_similarity"], expected, places=12)
        self.assertLess(expected, 1)
        extra_intensity = .5
        extra = self.fit("C", pattern, pattern + [[30, extra_intensity]])
        self.assertAlmostEqual(extra["candidates"][0]["isotope_similarity"],
                               full_norm/math.sqrt(full_norm**2 + extra_intensity**2), places=12)
        rule = result["summary"]["parameters"]["isotope_similarity_definition"]
        self.assertEqual(rule["method"], "nominal-channel-union-cosine")
        self.assertIn("尾部", rule["missing_expected"])

    def test_cl_br_m_plus_two_patterns_and_missing_heavy_tail(self):
        for element, light, heavy, fraction in (("Cl", 34.968852682, 36.965902602, .2424),
                                                ("Br", 78.9183376, 80.9162897, .4931)):
            with self.subTest(element=element):
                pattern = self.pattern(element, light, heavy, fraction)
                full = self.fit(element, pattern, pattern)
                self.assertAlmostEqual(full["candidates"][0]["isotope_similarity"], 1, places=12)
                mono_only = self.fit(element, pattern, pattern[:1])
                expected = pattern[0][1]/math.sqrt(sum(p[1]**2 for p in pattern))
                self.assertAlmostEqual(mono_only["candidates"][0]["isotope_similarity"], expected, places=12)
                self.assertLess(expected, .9)

    def test_resolved_observations_sum_in_nominal_channel_and_are_scale_invariant(self):
        pattern = self.pattern("C", 12, 13.00335483507, .0107)
        split = [pattern[0], [pattern[1][0]-.002, pattern[1][1]*.3],
                 [pattern[1][0]+.002, pattern[1][1]*.7], pattern[2]]
        for observed in (split, [[mz, intensity*17] for mz, intensity in reversed(split)]):
            result = self.fit("C", pattern, observed)
            self.assertAlmostEqual(result["candidates"][0]["isotope_similarity"], 1, places=12)

    def test_wrong_charge_spacing_is_penalized_without_rematching_isotope_order(self):
        # The envelope of a 2+ ion does not fit the 1+ nominal spacing even at the same anchor.
        expected = [[100, 1], [101.0033548, .5], [102.0067096, .2]]
        wrong = [[100, 1], [100.5016774, .5], [101.0033548, .2]]
        cosine = (1+.2*.5) / (1+.5**2+.2**2)
        self.assertAlmostEqual(formula._isotope_similarity(wrong, expected, .1), cosine, places=12)
        self.assertLess(cosine, .9)


class CachedFormulaEnvelopeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="formula-envelope-")
        self.addCleanup(self.temp.cleanup)
        self.ctx = {"data_dir": self.temp.name}
        pattern = chem.isotope_pattern("C8H10N4O2", adduct="[M+H]+")["peaks"]
        self.envelope = [[p["mz"], p["probability"]*1000] for p in pattern]
        self.request = {"charge": 1, "adducts": ["[M+H]+"], "tolerance_ppm": 2,
            "elements": {k: [v, v] for k, v in chem.parse_formula("C8H10N4O2").items()},
            "mz": self.envelope[0][0], "scan_index": 0}

    def cache(self, peaks, centroided=True, polarity=1):
        sha = hashlib.sha256(repr((peaks, centroided, polarity)).encode()).hexdigest()
        store.capture({"source": {"sha256": sha}, "ms_scans": {
            "rt_min": [1.25], "ms_level": [1], "polarity": [polarity], "centroided": [centroided],
            "offsets": [0, len(peaks)], "mz": [p[0] for p in peaks],
            "intensity": [p[1] for p in peaks]}}, self.temp.name)
        return sha

    def test_cached_caffeine_plus_unrelated_ion_through_mcp(self):
        # Same public entry and controlled composition as audit F03.
        from test_schematic_mcp import MCP
        with patch.dict(os.environ, {"FIGURE_DATA_DIR": self.temp.name}):
            os.environ.pop("ELECTRON_RUN_AS_NODE", None)
            client = MCP()
        try:
            for peaks in (self.envelope, self.envelope+[[500, 1e6]]):
                request = {**self.request, "sha256": self.cache(peaks)}
                for explicit in (False, True):
                    body = {**request}
                    if explicit:
                        body["envelope_peak_indices"] = list(range(len(self.envelope)))
                    response = client.call("figure_ms_analyze", {"route": "chem/formula-search", "body": body})
                    result = response["result"]
                    fit = result["candidates"][0]
                    evidence = result["summary"]["isotope_evidence"]
                    self.assertEqual(evidence["sha256"], request["sha256"])
                    self.assertEqual(evidence["scan_index"], 0)
                    self.assertFalse(evidence["automatic"])
                    self.assertEqual(evidence["isotope_scoring"], explicit)
                    self.assertIn(evidence["reason"], result["summary"]["warnings"])
                    self.assertAlmostEqual(fit["score"], 1, places=12)
                    if explicit:
                        self.assertAlmostEqual(fit["isotope_similarity"], 1, places=12)
                        self.assertEqual(evidence["peaks_used"], self.envelope)
                        self.assertEqual(result["summary"]["parameters"]["isotopes_observed"], self.envelope)
                    else:
                        self.assertIsNone(fit["isotope_similarity"])
                        self.assertEqual(evidence["peaks_used"], [])
                        self.assertIsNone(result["summary"]["parameters"]["isotopes_observed"])
        finally:
            client.close()
            client.process.stdout.close()
            client.process.stderr.close()

    def test_cached_selection_validation_and_actual_scan_metadata(self):
        body = {**self.request, "sha256": self.cache(self.envelope+[[500, 1e6]])}
        for selection in ([], [True], [-1], [5], [0, 0], [1], "0"):
            with self.subTest(selection=selection), self.assertRaisesRegex(ValueError, "包络|envelope_peak_indices"):
                dispatch("chem/formula-search", {**body, "envelope_peak_indices": selection}, self.ctx)
        for extra in ({"envelope_peak_indices": [0], "cluster_id": "iso-1"},
                      {"isotopes_observed": self.envelope}, {"cluster_id": "not-a-cluster"}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                dispatch("chem/formula-search", {**body, **extra}, self.ctx)
        for centroided, polarity, word in ((False, 1, "轮廓"), (True, -1, "polarity")):
            with self.subTest(word=word), self.assertRaisesRegex(ValueError, word):
                dispatch("chem/formula-search", {**body, "sha256": self.cache(self.envelope, centroided, polarity)}, self.ctx)

    def test_explicit_cluster_uses_only_members_and_checks_charge_and_anchor(self):
        peaks = [[100, 100], [101.0033548, 25], [102.0067096, 5], [500, 1e6]]
        body = {**self.request, "sha256": self.cache(peaks), "mz": 100, "cluster_id": "iso-1"}
        result = dispatch("chem/formula-search", body, self.ctx)
        evidence = result["summary"]["isotope_evidence"]
        self.assertEqual(evidence["source"], "explicit_cluster")
        self.assertEqual(evidence["peak_indices"], [0, 1, 2])
        self.assertEqual(evidence["peaks_used"], peaks[:3])
        self.assertEqual(evidence["cluster_parameters"]["mode"], "small_molecule")
        for extra in ({"mz": 500}, {"charge": 2, "adducts": ["[M+2H]2+"]}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                dispatch("chem/formula-search", {**body, **extra}, self.ctx)

    def test_committed_mgf_cached_selection_equals_explicit_inline_envelope(self):
        import instruments
        path = Path(__file__).parent/"fixtures/instruments/hrms_pyteomics_test.mgf"
        data = instruments.read(path.read_bytes(), path.name)
        store.capture(data, self.temp.name)
        sha = data["source"]["sha256"]
        scans = store.load(self.temp.name, sha)
        x, y = store.scan(scans, 0)
        selected = [[float(x[0]), float(y[0])]]
        body = {**self.request, "mz": float(x[0])}
        cached = dispatch("chem/formula-search", {**body, "sha256": sha, "envelope_peak_indices": [0]}, self.ctx)
        inline = dispatch("chem/formula-search", {**body, "centroided": True, "isotopes_observed": selected}, self.ctx)
        self.assertEqual(cached["candidates"], inline["candidates"])
        self.assertEqual(cached["summary"]["parameters"]["isotopes_observed"], selected)


if __name__ == "__main__":
    unittest.main()
