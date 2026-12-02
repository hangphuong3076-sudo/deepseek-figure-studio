from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent / "py"))
from ms import dispatch, store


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


if __name__ == "__main__":
    unittest.main()
