"""Raman settings come from instrument comments, never fixture defaults or plot values."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

import server
from pair_data import load_previous, preview_pair
from pair_semantics import raman_acquisition

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pair_samples import sample


def settings(nm, seconds, count):
    return dict(
        laser_wavelength=dict(value=nm, unit="nm"),
        acquisition_time=dict(value=seconds, unit="s"),
        accumulation_count=dict(value=count, unit="1"),
    )


class Acquisition(unittest.TestCase):
    def test_header_forms_and_equivalent_units(self):
        for header in (
            "# Laser wavelength (nm): 532, Exposure time [s]: 10, Accumulations: 3",
            "# Excitation: 532 nm Integration time: 10 s Number of accumulations: 3",
            "# 532 nm laser; 10 s integration time; 3 accumulations",
            "# 532 nm 激光、10 s 采集、3 次累加",
            "# 激光波长：532 纳米；积分时间：10000 毫秒；累加次数：3次",
        ):
            with self.subTest(header=header):
                self.assertEqual(raman_acquisition([header]), (settings(532, 10, 3), []))
        self.assertEqual(raman_acquisition([
            "# Laser: 785 nm", "# Exposure: 500 ms", "// Acquisition time = 0.5 s",
            "; 累积次数：7",
        ]), (settings(785, 0.5, 7), []))

    def test_missing_unlabelled_and_invalid_measurements(self):
        self.assertEqual(raman_acquisition([
            "# 532 nm", "# Previous exposure: 10 s", "# Laser power: 532 mW",
            "# Sample: 3", "Exposure: 10 s", "Raman shift\tIntensity",
        ]), ({}, []))
        for header in (
            "# Laser: 532; Exposure: 10; Accumulations: 3.5",
            "# Laser: 532 or 633 nm; Exposure: -10 s; Accumulations: 0",
            "# Laser: 532 mW; Exposure [s]: 10 ms; Accumulations: 3 s",
        ):
            with self.subTest(header=header):
                self.assertEqual(
                    raman_acquisition([header]), ({}, ["激光波长", "采集时间", "累加次数"])
                )

    def test_preview_export_and_conflicting_headers(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        sample(root)
        left, right = root / "her_polarization.csv", root / "raman_ru_nc.txt"
        rows = [s for s in right.read_text(encoding="utf8").splitlines() if not s.startswith("#")]
        headers = ["# Laser: 532 nm", "# Acquisition time: 10 s", "# Accumulations: 3"]
        right.write_text("\n".join(headers + rows), encoding="utf8")

        def preview():
            return preview_pair(server, dict(
                recipe="her_raman",
                left=dict(name=left.name, text=left.read_text(encoding="utf8")),
                right=dict(name=right.name, text=right.read_text(encoding="utf8")),
            ))

        first = preview()
        out = root / "result"
        result = server.tool_figure_data_pair(dict(
            recipe="her_raman", left_path=str(left), right_path=str(right), output_directory=str(out)
        ))
        self.assertTrue(result["ok"], result)
        metrics = result["metrics"]
        self.assertEqual(metrics["acquisition"], settings(532, 10, 3))
        self.assertEqual(first["metrics"], metrics)
        prior = load_previous(out / "pair.json")
        self.assertEqual(prior["metrics"], metrics)
        self.assertEqual(prior["replay"]["labels"], {})
        project = json.loads((out / "figure.figureproj.json").read_text("utf8"))
        self.assertEqual(project["doc"]["meta"]["metrics"], metrics)
        caption = (out / "caption.txt").read_text("utf8").rstrip("\n")
        self.assertEqual(first["caption"], caption)
        self.assertIn("Laser wavelength 532 nm, Acquisition time 10 s, Accumulations 3.", caption)
        self.assertIn("\n".join(headers), caption)
        self.assertIn("1000–1200 and 1700–1900 cm⁻¹", caption)
        self.assertIn("baseline-corrected peak heights", caption)

        svg = ET.parse(out / "figure.svg")
        text = "".join(svg.getroot().itertext())
        self.assertIn(f"Raw ID/IG = {metrics['raw_ratio']:.4f}", text)
        self.assertIn(f"ID/IG = {metrics['corrected_ratio']:.4f} (corrected)", text)
        self.assertEqual(len(svg.findall(".//{*}rect[@data-chart-part='baseline-window']")), 2)
        self.assertEqual(len(svg.findall(".//{*}circle[@data-chart-part='height-guide']")), 2)

        headers.append("# Laser: 785 nm")
        right.write_text("\n".join(headers + rows), encoding="utf8")
        conflict = preview()
        expected = settings(532, 10, 3)
        del expected["laser_wavelength"]
        self.assertEqual(conflict["metrics"]["acquisition"], expected)
        self.assertIn("\n".join(headers), conflict["caption"])
        self.assertNotIn("Laser wavelength", conflict["caption"])
        self.assertTrue(any("激光波长" in warning for warning in conflict["warnings"]))
        self.assertEqual(conflict["doc"]["meta"]["pair_semantics"]["status"], "needs_review")
