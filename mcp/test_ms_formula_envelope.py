"""Independent binomial expectations for the molecular-envelope fit convention."""
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / "py"))
from ms import chem, formula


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


if __name__ == "__main__":
    unittest.main()
