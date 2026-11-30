import io
import sys
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "py"))
import instruments


ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "ta_trios_text_chm343_indium.txt"
AGILENT_SAMPLE = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "agilent_chemstation_d_rainbow_yellow_data.ms"
METTLER_SAMPLE = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "mettler_stare_text_pytga_tga_dsc.txt"


@unittest.skipUnless(SAMPLE.is_file(), "缺少 ignored CHM343 TRIOS 样本")
class TriosTextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = SAMPLE.read_bytes()
        cls.result = instruments.read(cls.raw, SAMPLE.name)

    def test_registry_detection_and_negative(self):
        found = instruments.detect(SAMPLE.name, self.raw[:65536], len(self.raw))
        self.assertEqual(found[0]["format_id"], "ta_trios_text")
        self.assertFalse(instruments.detect(
            "near-miss.txt", b"temperature\tweight\n0\t1\n", 24))

    def test_real_trios_steps_units_and_metadata(self):
        self.assertEqual(self.result["format_id"], "ta_trios_text")
        self.assertEqual(self.result["technique"], "dsc")
        blocks = self.result["blocks"]
        self.assertGreaterEqual(len(blocks), 3)
        first = blocks[0]
        columns = first["columns"]
        names = [column["name"] for column in columns]
        self.assertIn("Temperature (\u00b0C)", names)
        self.assertTrue(any("Heat Flow" in name and "W/g" in name for name in names))
        time_i = next(i for i, column in enumerate(columns) if column["quantity"] == "time")
        temp_i = next(i for i, column in enumerate(columns) if column["quantity"] == "temperature")
        heat_i = next(i for i, column in enumerate(columns) if column["quantity"] == "heat_flow")
        self.assertEqual(len(first["rows"]), 10801)
        self.assertAlmostEqual(first["rows"][0][time_i], 0.0)
        self.assertAlmostEqual(first["rows"][0][temp_i], 30.06, places=2)
        self.assertAlmostEqual(first["rows"][0][heat_i], -0.056, places=3)
        self.assertAlmostEqual(first["rows"][-1][time_i], 18.0)
        self.assertAlmostEqual(first["rows"][-1][temp_i], 208.69, places=2)
        self.assertAlmostEqual(first["rows"][-1][heat_i], 0.061, places=3)
        self.assertEqual(self.result["acquisition"]["sample_mass"], {"value": 2.26, "unit": "mg"})
        self.assertEqual(self.result["acquisition"]["gas_2"]["value"], "Nitrogen")


@unittest.skipUnless(AGILENT_SAMPLE.is_file(), "缺少 ignored ChemStation 样本")
class AgilentChemstationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = AGILENT_SAMPLE.read_bytes()
        cls.result = instruments.read(cls.raw, AGILENT_SAMPLE.name)

    def test_registry_detection_and_negative(self):
        found = instruments.detect(AGILENT_SAMPLE.name, self.raw[:65536], len(self.raw))
        self.assertEqual(found[0]["format_id"], "agilent_chemstation_d")
        self.assertFalse(instruments.detect("near-miss.ms", b"not a ChemStation file", 22))

    def test_real_tic_scans_and_units(self):
        self.assertEqual(self.result["technique"], "gcms")
        self.assertEqual(self.result["acquisition"]["scan_count"], {"value": 1307, "unit": "scans"})
        block = self.result["blocks"][0]
        self.assertEqual(len(block["rows"]), 1307)
        columns = block["columns"]
        time_i = next(i for i, c in enumerate(columns) if c["quantity"] == "time")
        tic_i = next(i for i, c in enumerate(columns) if c["quantity"] == "ion_abundance")
        points_i = next(i for i, c in enumerate(columns) if c["quantity"] == "spectrum_point_count")
        self.assertEqual(columns[time_i]["unit"], "min")
        self.assertEqual(columns[tic_i]["unit"], "count")
        self.assertEqual(columns[tic_i]["name"], "Total Ion Abundance (count)")
        self.assertAlmostEqual(block["rows"][0][time_i], 0.09555, places=6)
        self.assertEqual(block["rows"][0][tic_i], 383281)
        self.assertEqual(block["rows"][0][points_i], 164)
        self.assertAlmostEqual(block["rows"][-1][time_i], 8.493833333333333, places=8)
        self.assertEqual(block["rows"][-1][tic_i], 159175)

    def test_dot_d_zip_container(self):
        zipped = io.BytesIO()
        with zipfile.ZipFile(zipped, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("yellow.D/data.ms", self.raw)
        raw_zip = zipped.getvalue()
        found = instruments.detect("yellow.D.zip", raw_zip[:65536], len(raw_zip))
        self.assertEqual(found[0]["format_id"], "agilent_chemstation_d")
        result = instruments.read(raw_zip, "yellow.D.zip")
        self.assertEqual(result["blocks"][0]["rows"], self.result["blocks"][0]["rows"])


@unittest.skipUnless(METTLER_SAMPLE.is_file(), "缺少 ignored STARe 样本")
class MettlerStareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = METTLER_SAMPLE.read_bytes()
        cls.result = instruments.read(cls.raw, METTLER_SAMPLE.name)

    def test_registry_detection_and_negative(self):
        found = instruments.detect(METTLER_SAMPLE.name, self.raw[:65536], len(self.raw))
        self.assertEqual(found[0]["format_id"], "mettler_stare_text")
        self.assertFalse(instruments.detect(
            "near-miss.txt", b"SampleID:\nX\nCurve:\nIndex a b c d\n", 34))

    def test_real_curves_rows_units_and_sample_mass(self):
        self.assertEqual(self.result["technique"], "tga")
        self.assertEqual(len(self.result["blocks"]), 2)
        mass, heat = self.result["blocks"]
        self.assertEqual(len(mass["rows"]), 12661)
        self.assertEqual(len(heat["rows"]), 12661)
        self.assertEqual(mass["columns"][2]["unit"], "\ufffdC")
        self.assertEqual(mass["columns"][4]["unit"], "mg")
        self.assertEqual(heat["columns"][4]["unit"], "mW")
        self.assertEqual(mass["rows"][0], [0, 0, 45.647, 50.0, 4.92915])
        self.assertEqual(mass["rows"][-1], [12660, 12660, 805.934, 800.0, 0.0286858])
        self.assertEqual(heat["rows"][0][-1], 31.4048)
        self.assertEqual(heat["rows"][-1][-1], -10.6218)
        self.assertEqual(self.result["acquisition"]["sample_mass"], {"value": 4.9292, "unit": "mg"})
        self.assertTrue(any("不推断单位" in warning for warning in self.result["warnings"]))


if __name__ == "__main__":
    unittest.main()
