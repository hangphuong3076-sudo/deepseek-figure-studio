from pathlib import Path
import json
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent / "py"))
from ms import chem, dispatch, store
import instruments


class LinkTests(unittest.TestCase):
    def test_gcms_library_two_real_steps_and_summaries(self):
        with tempfile.TemporaryDirectory() as data_dir:
            rt = np.linspace(0, 1, 101)
            signal = 2 + 100 * np.exp(-((rt - 0.5) / .06) ** 2)
            scans = {"rt_min": rt, "mz": np.tile([43., 57., 91.], len(rt)),
                     "intensity": (signal[:, None] * [1, .4, .2]).ravel(),
                     "offsets": np.arange(len(rt) + 1) * 3, "ms_level": np.ones(len(rt)),
                     "polarity": np.ones(len(rt)), "centroided": np.ones(len(rt), dtype=bool)}
            sha = "b" * 64
            store.capture({"source": {"sha256": sha}, "ms_scans": scans}, data_dir)
            body = {"sha256": sha, "rt_min": .5, "confirmed": True,
                    "library": {"text": "Name: Synthetic candidate\nNum Peaks: 3\n43 100;57 40;91 20\n", "format": "msp"},
                    "match": {"top": 1, "mode": "similarity"}}
            result = dispatch("link/gcms-library", body, {"data_dir": data_dir})
            self.assertEqual(result["match"]["hits"][0]["name"], "Synthetic candidate")
            self.assertEqual(result["spectrum"]["rt_min"], .5)
            self.assertIn("spectrum", result["summary"]["steps"])
            self.assertIn("match", result["summary"]["steps"])
            self.assertIn("library", result["summary"]["steps"])
            body.pop("library")
            body["library_sha256"] = result["library"]["sha256"]
            self.assertTrue(dispatch("link/gcms-library", body, {"data_dir": data_dir})["match"]["hits"])
            for options in ({"top": 1, "mode": "identity", "ri": 1000, "ri_tol": 30,
                             "ion_tol_da": .25, "ionization": "EI", "group_duplicates": False,
                             "prefilter_k": 1, "exhaustive": True, "approximate": True},
                            {"top": 1, "mode": "similarity", "group_duplicates": True,
                             "prefilter_k": 2, "exhaustive": False, "approximate": False}):
                body["match"] = options
                linked = dispatch("link/gcms-library", body, {"data_dir": data_dir})
                direct = dispatch("chem/library/match", {**options, "library_sha256": body["library_sha256"],
                    "query_peaks": linked["spectrum"]["query_peaks"], "centroided": True}, {"data_dir": data_dir})
                self.assertEqual(linked["match"]["hits"], direct["hits"])
                self.assertEqual(linked["match"]["ambiguity"], direct["ambiguity"])
                for key, value in options.items():
                    self.assertEqual(linked["match"]["summary"]["parameters"][key], value)
            body["match"] = {"approximate": "false"}
            with self.assertRaisesRegex(ValueError, "approximate"):
                dispatch("link/gcms-library", body, {"data_dir": data_dir})
            body["match"] = {}
            body["match"]["bogus"] = 1
            with self.assertRaisesRegex(ValueError, "未知"):
                dispatch("link/gcms-library", body, {"data_dir": data_dir})

    def test_hrms_formula_peak_selection_and_evidence(self):
        body = {"confirmed": True, "spectrum": {"mz": [47.04914, 48.05249], "intensity": [100, 2.2],
                "centroided": True, "polarity": 1, "parameters": {"snr_min": 0}},
                "peak_index": 0, "search": {"charge": 1, "adducts": ["[M+H]+"], "tolerance_ppm": 3,
                "elements": {"C": [2, 2], "H": [6, 6], "O": [1, 1]}}}
        result = dispatch("link/hrms-formula", body, {})
        self.assertEqual(result["selected_peak"]["mz"], 47.04914)
        self.assertEqual(result["formula"]["candidates"][0]["formula"], "C2H6O")
        self.assertEqual(set(result["summary"]["steps"]), {"peaks", "formula"})
        self.assertIsNone(result["formula"]["candidates"][0]["isotope_similarity"])
        self.assertEqual(result["envelope"]["peak_indices"], [])
        body.pop("peak_index")
        with self.assertRaisesRegex(ValueError, "peak_index"):
            dispatch("link/hrms-formula", body, {})

    def test_online_label_time_series_not_sum_of_runs(self):
        body = {"confirmed": True, "corrections_confirmed": True,
                "channels": {"data": {"time": [0, 1], "time_unit": "min", "channels": {"28": [80, 60], "29": [20, 40]},
                                      "channel_units": {"28": "A", "29": "A"}}},
                "label": {"species": "CO", "tracer": "13C"}}
        r = dispatch("link/online-label", body, {})
        self.assertEqual(r["labeling"]["time_s"], [0, 60])
        fractions = [r["label_atom_fraction"] for r in r["labeling"]["results"]]
        self.assertAlmostEqual(fractions[0], .2, places=2)
        self.assertAlmostEqual(fractions[1], .4, places=2)
        self.assertEqual(set(r["summary"]["steps"]), {"channels", "labeling"})
        body["corrections_confirmed"] = False
        with self.assertRaisesRegex(ValueError, "校正"):
            dispatch("link/online-label", body, {})

    def test_confirmation_before_loading_or_analysis(self):
        for name in ("link/gcms-library", "link/hrms-formula", "link/online-label"):
            r = dispatch(name, {}, {})
            self.assertTrue(r["requires_confirmation"])
            self.assertIn("parameters", r["summary"])


class HRMSEnvelopeTests(unittest.TestCase):
    def body(self, text="C8H10N4O2", adduct="[M+H]+"):
        pattern = chem.isotope_pattern(text, adduct=adduct)["peaks"]
        return {"confirmed": True, "peak_index": 0,
                "spectrum": {"mz": [p["mz"] for p in pattern] + [500.],
                             "intensity": [p["probability"]*1000 for p in pattern] + [1e6],
                             "centroided": True, "polarity": 1, "parameters": {"snr_min": 0}},
                "search": {"charge": 1, "adducts": [adduct], "tolerance_ppm": 2,
                           "elements": {k: [n, n] for k, n in chem.parse_formula(text).items()}}}

    def call(self, body, ctx=None):
        result = dispatch("link/hrms-formula", body, ctx or {})
        json.dumps(result, allow_nan=False)
        return result

    def test_caffeine_and_unrelated_intense_ion_only_explicit_envelope_is_scored(self):
        body = self.body()
        indices = list(range(len(body["spectrum"]["mz"])-1))
        body["envelope_peak_indices"] = indices
        mixed = self.call(body)
        body["spectrum"]["mz"].pop()
        body["spectrum"]["intensity"].pop()
        clean = self.call(body)
        for result in (mixed, clean):
            self.assertAlmostEqual(result["formula"]["candidates"][0]["isotope_similarity"], 1, places=12)
            self.assertEqual(result["envelope"]["peak_indices"], indices)
            self.assertNotIn(500, [p[0] for p in result["envelope"]["peaks_used"]])
            self.assertFalse(result["envelope"]["automatic"])
            self.assertEqual(result["formula"]["summary"]["isotope_evidence"], result["envelope"])

    def test_cluster_selection_echoes_members_and_competing_mono_hypotheses(self):
        body = self.body()
        peaks = dispatch("hrms/peaks", body["spectrum"], {})
        cluster = next(c for c in peaks["clusters"] if 0 in c["peak_indices"] and c["charge"] == 1)
        body["cluster_id"] = cluster["id"]
        result = self.call(body)
        self.assertEqual(result["envelope"]["peak_indices"], cluster["peak_indices"])
        intensities = body["spectrum"]["intensity"][:-1]
        expected = np.linalg.norm([intensities[i] for i in cluster["peak_indices"]])/np.linalg.norm(intensities)
        self.assertAlmostEqual(result["formula"]["candidates"][0]["isotope_similarity"], expected, places=12)
        hypotheses = result["formula_hypotheses"]
        self.assertEqual([h["missing_leading"] for h in hypotheses], [0, 1])
        self.assertTrue(all(h["ambiguous"] and h["cluster_id"] == cluster["id"] for h in hypotheses))
        self.assertTrue(hypotheses[0]["formula"]["candidates"])
        self.assertEqual(hypotheses[1]["formula"]["candidates"], [])

    def test_no_envelope_omits_scoring_even_for_a_single_cluster(self):
        body = self.body()
        body["spectrum"]["parameters"].update(max_charge=1, max_missing=0)
        result = self.call(body)
        self.assertEqual(len(result["peaks"]["clusters"]), 1)
        self.assertIsNone(result["formula"]["candidates"][0]["isotope_similarity"])
        self.assertEqual(result["formula"]["summary"]["parameters"]["score_weights"]["isotopes"], 0)
        self.assertIn("省略同位素评分", " ".join(result["summary"]["warnings"]))
        self.assertEqual(result["envelope"]["peaks_used"], [])
        body["spectrum"]["mz"] = [body["spectrum"]["mz"][0]]
        body["spectrum"]["intensity"] = [100]
        isolated = self.call(body)
        self.assertEqual(isolated["formula_hypotheses"], [])
        self.assertIsNone(isolated["formula"]["candidates"][0]["isotope_similarity"])

    def test_overlapping_charge_hypotheses_remain_separate_with_explicit_adducts(self):
        body = self.body("C2H6O")
        anchor = body["spectrum"]["mz"][0]
        body["spectrum"].update(mz=[anchor + k*1.0033548/2 for k in range(5)],
                                intensity=[100, 20, 10, 2, 1])
        body["spectrum"]["parameters"].update(max_charge=2, max_missing=0)
        body["search"].update(adducts=["[M+H]+", "[M+2H]2+"],
                              elements={"C": [0, 8], "H": [0, 20], "O": [0, 5]}, tolerance_ppm=10)
        result = self.call(body)
        clusters = [c for c in result["peaks"]["clusters"] if 0 in c["peak_indices"]]
        self.assertEqual({c["charge"] for c in clusters}, {1, 2})
        hypotheses = result["formula_hypotheses"]
        self.assertEqual({h["cluster_id"] for h in hypotheses}, {c["id"] for c in clusters})
        self.assertEqual({h["charge"] for h in hypotheses}, {1, 2})
        for hypothesis in hypotheses:
            self.assertIsNotNone(hypothesis["formula"])
            self.assertTrue(hypothesis["formula"]["candidates"])
            self.assertEqual(hypothesis["formula"]["summary"]["parameters"]["charge"], hypothesis["charge"])
        self.assertIsNone(result["formula"]["candidates"][0]["isotope_similarity"])
        body["search"]["adducts"] = ["[M+H]+"]
        constrained = self.call(body)
        unsearched = [h for h in constrained["formula_hypotheses"] if h["charge"] == 2]
        self.assertTrue(unsearched)
        self.assertTrue(all(h["formula"] is None and "未搜索" in h["reason"] for h in unsearched))
        body["cluster_id"] = next(c["id"] for c in clusters if c["charge"] == 2)
        with self.assertRaisesRegex(ValueError, "电荷"):
            self.call(body)

    def test_missing_m_plus_one_and_halogen_envelopes_do_not_require_carbon_clusters(self):
        for text in ("C8H10N4O2", "CH2Cl2", "CH3Br"):
            body = self.body(text)
            count = len(body["spectrum"]["mz"])-1
            body["envelope_peak_indices"] = list(range(count))
            full = self.call(body)
            self.assertAlmostEqual(full["formula"]["candidates"][0]["isotope_similarity"], 1, places=12)
            body["envelope_peak_indices"] = [0]  # Missing all expected heavy isotopes, including M+1.
            partial = self.call(body)
            self.assertLess(partial["formula"]["candidates"][0]["isotope_similarity"], 1)

    def test_same_charge_overlapping_clusters_are_not_collapsed_to_the_first(self):
        body = self.body()
        anchor = body["spectrum"]["mz"][0]
        body["peak_index"] = 2
        body["spectrum"].update(mz=[anchor-1.0033548, anchor-1.0033548+.0004, anchor, anchor+1.0033548],
                                intensity=[50, 30, 100, 10])
        body["spectrum"]["parameters"].update(max_charge=1, max_missing=0)
        result = self.call(body)
        hypotheses = result["formula_hypotheses"]
        self.assertEqual(len(hypotheses), 2)
        self.assertEqual({h["charge"] for h in hypotheses}, {1})
        self.assertEqual(len({h["cluster_id"] for h in hypotheses}), 2)
        self.assertTrue(all(2 in h["peak_indices"] and h["formula"] is not None for h in hypotheses))
        self.assertTrue(all(h["isotope_evidence"]["automatic"] for h in hypotheses))
        self.assertFalse(result["envelope"]["isotope_scoring"])

    def test_negative_envelope_keeps_signed_charge_and_polarity(self):
        body = self.body(adduct="[M-H]-")
        body["spectrum"]["polarity"] = -1
        body["search"]["charge"] = -1
        body["envelope_peak_indices"] = list(range(len(body["spectrum"]["mz"])-1))
        result = self.call(body)
        self.assertAlmostEqual(result["formula"]["candidates"][0]["isotope_similarity"], 1, places=12)
        body["search"]["charge"] = 1
        with self.assertRaisesRegex(ValueError, "极性"):
            self.call(body)

    def test_envelope_indices_and_cluster_validation(self):
        for value in ([], [True], [-1], [999], [0, 0], [1], [0.0], None):
            with self.subTest(indices=value), self.assertRaisesRegex(ValueError, "envelope_peak_indices"):
                self.call({**self.body(), "envelope_peak_indices": value})
        for value in ("unknown", None, [], 1):
            with self.subTest(cluster=value), self.assertRaisesRegex(ValueError, "cluster_id"):
                self.call({**self.body(), "cluster_id": value})
        with self.assertRaisesRegex(ValueError, "只能选择一个"):
            self.call({**self.body(), "envelope_peak_indices": [0], "cluster_id": "iso-1"})
        body = self.body()
        body["search"]["isotopes_observed"] = [[500, 1]]
        with self.assertRaisesRegex(ValueError, "必须来自"):
            self.call(body)

    def test_committed_public_fixtures_import_cache_and_end_to_end_link(self):
        fixture_dir = Path(__file__).resolve().parent / "fixtures" / "instruments"
        for name in ("hrms_pyteomics_test.mgf", "hrms_pyteomics_test.mzML"):
            with self.subTest(fixture=name), tempfile.TemporaryDirectory() as root:
                dataset = instruments.read((fixture_dir/name).read_bytes(), name)
                store.capture(dataset, root)
                spectrum = {"sha256": dataset["source"]["sha256"], "scan_index": 0,
                            "parameters": {"snr_min": 0, "max_charge": 2, "max_missing": 0}}
                ctx = {"data_dir": root}
                peaks = dispatch("hrms/peaks", spectrum, ctx)
                # Choose an actual peak, without claiming a known chemical identity for this fixture.
                index = max(range(len(peaks["peaks"])), key=lambda i: peaks["peaks"][i]["intensity"])
                body = {"confirmed": True, "spectrum": spectrum, "peak_index": index,
                        "envelope_peak_indices": [index], "search": {"charge": 1,
                        "adducts": ["[M+H]+"], "tolerance_ppm": 5,
                        "elements": {"C": [0, 100], "H": [0, 200], "N": [0, 10], "O": [0, 20]}}}
                result = self.call(body, ctx)
                self.assertEqual(result["selected_peak"], peaks["peaks"][index])
                self.assertEqual(result["formula"]["summary"]["parameters"]["isotopes_observed"],
                                 [[peaks["peaks"][index]["mz"], peaks["peaks"][index]["intensity"]]])
                self.assertTrue(result["formula"]["candidates"])
                self.assertTrue(all(c["isotope_similarity"] is not None for c in result["formula"]["candidates"]))


if __name__ == "__main__":
    unittest.main()
