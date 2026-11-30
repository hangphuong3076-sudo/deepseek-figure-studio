"""SPECS Prodigy .sle and EDAX .spc readers checked against public samples.

Expected values never come from these readers: the SLE sample is compared with
its vendor-exported VAMAS twin from the same Zenodo record (parsed with the
``vamas`` package); EDAX values come from struct inspection of the header and
from RosettaSciIO 0.x run in a throwaway venv (counts sum, calibration, live
time, elements).
"""
import sqlite3
import struct
import sys
import tempfile
import unittest
from pathlib import Path

MCP_DIR = Path(__file__).resolve().parent
ROOT = MCP_DIR.parent
sys.path.insert(0, str(MCP_DIR / "py"))

import instruments

FIXTURES = MCP_DIR / "fixtures" / "instruments"
IGNORED = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "xps_eds"
SLE = IGNORED / "specs_sle_16086027_RRGV13_fresh.sle"
SLE_VMS = IGNORED / "specs_sle_16086027_RRGV13_fresh.vms"
EDAX = FIXTURES / "edax_13834660_Fig1.spc"
EDAX_FIG5 = IGNORED / "edax_spc_13834660_Fig5.spc"


def top(name, raw):
    found = instruments.detect(name, raw[:65536], len(raw))
    return found[0]["format_id"] if found else None


@unittest.skipUnless(SLE.exists() and SLE_VMS.exists(),
                     "SLE 样本（Zenodo 16086027，852 KB）为忽略文件，未下载时跳过")
class SpecsSleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = SLE.read_bytes()
        cls.data = instruments.read(cls.raw, SLE.name)

    def test_detected(self):
        self.assertEqual(top(SLE.name, self.raw), "specs_sle")

    def test_matches_vendor_vamas_export(self):
        from vamas import Vamas
        text = SLE_VMS.read_bytes().decode("latin-1").encode("utf-8")
        twin = Vamas(text)
        blocks = self.data["blocks"]
        self.assertEqual(len(blocks), len(twin.blocks))
        for block, ref in zip(blocks, twin.blocks):
            y_ref = ref.corresponding_variables[0].y_values
            self.assertEqual(len(block["rows"]), len(y_ref), block["label"])
            for row, expected in zip(block["rows"], y_ref):
                self.assertAlmostEqual(row[1], expected, delta=max(1e-5 * abs(expected), 1e-3))
            # VAMAS abscissa is kinetic energy; binding regions are hv - KE.
            ke = ref.x_start + ref.x_step * (len(y_ref) - 1)
            last_x = block["rows"][-1][0]
            if block["columns"][0]["quantity"] == "binding_energy":
                self.assertAlmostEqual(last_x, 1486.61 - ke, places=6)
            else:
                self.assertAlmostEqual(last_x, ke, places=6)

    def test_regions_and_metadata(self):
        labels = [block["label"] for block in self.data["blocks"]]
        self.assertEqual(labels, ["Survey", "C1s", "O1s", "Ti2p", "Al2p", "F1s", "Cl2p",
                                  "Banda de Valencia"])
        c1s = self.data["blocks"][1]
        self.assertEqual(c1s["columns"][0]["quantity"], "binding_energy")
        self.assertEqual(c1s["columns"][1]["unit"], "counts")
        self.assertEqual(c1s["rows"][0][0], 296.0)
        self.assertAlmostEqual(c1s["rows"][-1][0], 275.0, places=9)
        self.assertAlmostEqual(c1s["rows"][0][1], 2056.36, places=2)
        survey = self.data["blocks"][0]
        self.assertEqual(survey["columns"][0]["quantity"], "kinetic_energy")
        self.assertEqual((survey["rows"][0][0], survey["rows"][-1][0]), (100.0, 1486.0))
        region = self.data["acquisition"]["regions"][1]
        self.assertEqual(region["scans"], 5)
        self.assertEqual(region["pass_energy"], {"value": 30.0, "unit": "eV"})
        self.assertEqual(region["dwell_time"], {"value": 0.1, "unit": "s"})
        self.assertEqual(region["detector_channels"], 9)
        self.assertEqual(self.data["acquisition"]["source_energy"], {"value": 1486.61, "unit": "eV"})
        self.assertEqual(self.data["warnings"], [])


class SpecsSleNegativeTest(unittest.TestCase):
    def test_generic_sqlite_not_detected_and_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "other.sle"
            con = sqlite3.connect(str(path))
            con.execute("CREATE TABLE Spectrum (Node INTEGER, Data BLOB)")
            con.commit()
            con.close()
            raw = path.read_bytes()
        self.assertNotEqual(top("other.sle", raw), "specs_sle")
        with self.assertRaises(ValueError):
            instruments.read(raw, "other.sle", format_id="specs_sle")


class EdaxSpcTest(unittest.TestCase):
    def test_public_sample(self):
        raw = EDAX.read_bytes()
        self.assertEqual(top(EDAX.name, raw), "edax_spc")
        data = instruments.read(raw, EDAX.name)
        rows = data["blocks"][0]["rows"]
        self.assertEqual(len(rows), 1100)
        self.assertEqual(rows[0], [0.0, 0])
        self.assertAlmostEqual(rows[-1][0], 10.99, places=9)
        self.assertEqual(rows[-1][1], 338)
        self.assertEqual(sum(row[1] for row in rows), 3547394)
        self.assertEqual(rows[229][1], max(row[1] for row in rows))
        self.assertEqual(data["blocks"][0]["columns"][0]["unit"], "keV")
        acq = data["acquisition"]
        self.assertAlmostEqual(acq["live_time"]["value"], 327.5776, places=3)
        self.assertEqual(acq["beam_energy"], {"value": 15.0, "unit": "kV"})
        self.assertEqual(acq["energy_per_channel"], {"value": 10, "unit": "eV"})
        self.assertEqual(acq["elements"], ["V", "Al", "Nb", "Mo", "Ti"])
        self.assertEqual(acq["date"], "2022-06-27")

    @unittest.skipUnless(EDAX_FIG5.exists(), "第二个 EDAX 样本为忽略文件，未下载时跳过")
    def test_second_public_sample(self):
        data = instruments.read(EDAX_FIG5.read_bytes(), EDAX_FIG5.name)
        rows = data["blocks"][0]["rows"]
        self.assertEqual(sum(row[1] for row in rows), 6946183)
        self.assertEqual(rows[-1][1], 985)
        self.assertAlmostEqual(data["acquisition"]["live_time"]["value"], 81.8688, places=3)
        self.assertEqual(data["acquisition"]["elements"], ["Ti", "Al", "Ta", "Zr", "Nb"])

    def test_galactic_spc_not_detected(self):
        # Thermo/Galactic optical SPC: flag byte + version 0x4B, not EDAX.
        raw = bytearray(4096)
        raw[0:2] = b"\x00\x4b"
        struct.pack_into("<i", raw, 4, 1100)
        self.assertNotEqual(top("optical.spc", bytes(raw)), "edax_spc")
        with self.assertRaises(ValueError):
            instruments.read(bytes(raw), "optical.spc", format_id="edax_spc")


if __name__ == "__main__":
    unittest.main()
