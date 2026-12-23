"""Regression for overlapping Raman D/G labels, including saved projects."""

from copy import deepcopy
import json
from math import exp
from pathlib import Path
import sys
import tempfile
import unittest
from xml.etree import ElementTree as ET

import server
from pair_data import build_pair, compose_pair
from pair_review import inspect_svg, peak_ink

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pair_samples import sample


class PeakLayoutTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        sample(self.folder)
        self.spectrum = self.folder / "raman_ru_nc.txt"
        self.args = dict(
            recipe="her_raman",
            left_path=str(self.folder / "her_polarization.csv"),
            right_path=str(self.spectrum),
        )

    def peaks(self, d=1440, g=1510, height=1000):
        with self.spectrum.open("w", encoding="utf8") as f:
            f.write("# Synthetic spectrum\n# Laser: 633 nm\n")
            for x in range(1000, 1901, 2):
                y = 120 + 0.04 * x
                y += height * exp(-(((x - d) / 12) ** 2)) + 1000 * exp(-(((x - g) / 12) ** 2))
                f.write(f"{x}\t{y:.6f}\n")

    def compose(self, **kwargs):
        sources = [
            server._parse_data_source_with_info(dict(path=self.args[k]), pair_field=k)
            for k in ("left_path", "right_path")
        ]
        return compose_pair(server, self.args, sources, **kwargs)

    def test_close_peaks_move_only_labels_and_replay(self):
        self.peaks()
        out = self.folder / "first"
        result = build_pair(server, dict(self.args, output_directory=str(out)))
        self.assertTrue(result["ok"], result)
        self.assertEqual([result["metrics"][k] for k in "DG"], [1440, 1510])
        doc = json.loads((out / "figure.figureproj.json").read_text(encoding="utf8"))["doc"]
        root = ET.parse(out / "figure.svg").getroot()
        left, right = [layer.getbbox() for layer in peak_ink(root, doc)]
        self.assertGreater(right[0] - left[2], 6)  # > 0.5 mm at 300 dpi
        replay = build_pair(
            server, dict(self.args, output_directory=str(self.folder / "repeat")), replay=result
        )
        self.assertTrue(replay["ok"], replay)
        self.assertEqual(replay["replay"]["outputs"], result["replay"]["outputs"])

        # The pre-fix layout remains reproducible. Its overlap must now be reported.
        old = deepcopy(result)
        del old["replay"]["peak_spacing"]
        prior = self.compose(prior=old, replay=True).doc
        self.assertEqual(doc["meta"]["pair_measurements_v1"], prior["meta"]["pair_measurements_v1"])
        original = {e["id"]: e for e in prior["elements"]}
        for el in doc["elements"]:
            before = deepcopy(original[el["id"]])
            if el["id"] in ("peak-D", "peak-G"):
                dx = el["transform"]["x"] - before["transform"]["x"]
                self.assertGreater(dx if el["id"] == "peak-G" else -dx, 0)
                before["transform"]["x"] = el["transform"]["x"]
            self.assertEqual(before, el)
        check = server.tool_figure_check(dict(doc=prior))
        self.assertFalse(check["ok"])
        self.assertIn("D 峰与 G 峰标注相交", check["error"])
        self.assertIsNotNone(check["rendered_layout"]["overlap_mm"])

    def test_nearby_but_clear_labels_stay_centred(self):
        for d, g, height in [(1370, 1530, 1000), (1440, 1510, 900)]:
            with self.subTest(d=d, g=g, height=height):
                self.peaks(d, g, height)
                pair = self.compose()
                self.assertNotIn("peak_spacing", pair.replay_settings)
                check = inspect_svg(server._render_svg(pair.doc), pair.doc)
                self.assertEqual(check["status"], "pass", check)

    def test_editing_labels_on_ordinary_spectrum_can_create_collision(self):
        doc = self.compose().doc
        labels = {e["id"]: e for e in doc["elements"]}
        self.assertIsNone(peak_ink(ET.fromstring(server._render_svg(doc)), doc))
        labels["peak-G"]["transform"] = deepcopy(labels["peak-D"]["transform"])
        before = deepcopy(doc)
        check = server.tool_figure_check(dict(doc=doc))
        self.assertIn("D 峰与 G 峰标注相交", check["error"])
        self.assertEqual(doc, before)


if __name__ == "__main__":
    unittest.main()
