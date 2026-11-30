"""Bruker RAW, Rigaku RASX and Bruker OPUS readers checked against public samples.

Expected values are independent of these readers:
- Bruker RAW: struct-level byte inspection (start/step/steps fields, payload ends
  exactly at EOF); KNbO3 range 19.0 + 2513 x 0.0163162 = 60.0026 deg agrees with
  the uploader's file name "19-60deg"; Clinker anode Mo agrees with "MoKalpha1".
- Rigaku RASX: the depositor's SmartLab text export twin (cps) equals the
  profile counts / 3 s (0.1 deg step at 2 deg/min, from ScanInformation).
- Bruker OPUS: MIT brukeropus 1.4.3 run in a throwaway venv on the same file.
"""
import io
import sys
import unittest
import zipfile
from pathlib import Path

MCP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(MCP_DIR / "py"))

import instruments

FIXTURES = MCP_DIR / "fixtures" / "instruments"


def load(name):
    path = FIXTURES / name
    raw = path.read_bytes()
    top = instruments.detect(path.name, raw[:65536], len(raw))[0]
    return top, instruments.read(raw, path.name)


def detected(name, raw):
    return [c["format_id"] for c in instruments.detect(name, raw[:65536], len(raw))]


class BrukerRawTests(unittest.TestCase):
    def test_raw4_clinker(self):
        top, ds = load("bruker_1318499_Clinker.raw")
        self.assertEqual((top["format_id"], top["supported"], top["technique"]),
                         ("bruker_raw", True, "xrd"))
        self.assertEqual(len(ds["blocks"]), 1)
        rows = ds["blocks"][0]["rows"]
        self.assertEqual(len(rows), 1673)
        self.assertEqual(rows[0], [2.3001, 17391.0])
        self.assertAlmostEqual(rows[-1][0], 2.3001 + 1672 * 0.019556381264, places=9)
        self.assertEqual(rows[-1][1], 356.0)
        self.assertEqual(ds["blocks"][0]["columns"][0]["quantity"], "two_theta")
        self.assertEqual(ds["instrument"]["anode"], "Mo")
        self.assertEqual(ds["acquisition"]["format_version"], "RAW4.00")
        self.assertEqual(ds["acquisition"]["wavelength_alpha1"], {"value": 0.7093, "unit": "Å"})
        self.assertEqual(ds["acquisition"]["sample_id"], "Clinker_Nist_molturado_250917_Mo")

    def test_raw101_multi_range_knbo3(self):
        top, ds = load("bruker_raw_5013537_cooling2.raw")
        self.assertEqual(top["format_id"], "bruker_raw")
        self.assertEqual(ds["acquisition"]["format_version"], "RAW1.01")
        self.assertEqual([len(b["rows"]) for b in ds["blocks"]], [2514, 2514, 2514])
        firsts = [b["rows"][0][1] for b in ds["blocks"]]
        lasts = [b["rows"][-1][1] for b in ds["blocks"]]
        self.assertEqual(firsts, [1466.0, 1442.0, 1504.0])
        self.assertEqual(lasts, [248.0, 304.0, 251.0])
        self.assertEqual(ds["blocks"][0]["rows"][0][0], 19.0)
        self.assertAlmostEqual(ds["blocks"][2]["rows"][-1][0], 60.0026106, places=6)
        self.assertEqual(ds["instrument"]["anode"], "Cu")
        self.assertEqual(ds["acquisition"]["ranges"][0]["used_wavelength"]["value"], 1.5406)

    def test_negative_and_truncated(self):
        self.assertNotIn("bruker_raw", detected("notes.raw", b"RAW DATA exported\r\n1 2\r\n"))
        raw = (FIXTURES / "bruker_1318499_Clinker.raw").read_bytes()
        with self.assertRaises(ValueError):
            instruments.read(raw[:-6], "cut.raw", format_id="bruker_raw")


class RigakuRasxTests(unittest.TestCase):
    def test_public_rocking_curve(self):
        top, ds = load("rigaku_rasx_18768870_V22138B.rasx")
        self.assertEqual((top["format_id"], top["supported"]), ("rigaku_rasx", True))
        block = ds["blocks"][0]
        self.assertEqual(len(block["rows"]), 421)
        self.assertEqual(block["columns"][0]["name"], "Omega (deg)")
        self.assertEqual(block["columns"][1]["unit"], "counts")
        rows = {round(r[0], 4): r[1] for r in block["rows"]}
        # Twin export (cps): -0.5 -> 0.3247, 0.6 -> 10.3394, 41.4 -> 1.0338; 3 s per step.
        for x, cps in ((-0.5, 0.3247), (0.6, 10.3394), (41.4, 1.0338)):
            self.assertAlmostEqual(rows[x] / 3.0, cps, places=4)
        self.assertEqual(block["rows"][0][0], -0.6)
        self.assertEqual(block["rows"][-1][0], 41.4)
        scan = ds["acquisition"]["scans"][0]
        self.assertEqual(scan["speed"], {"value": 2.0, "unit": "deg/min"})
        self.assertEqual(scan["wavelength_alpha1"], {"value": 1.540593, "unit": "Å"})
        self.assertEqual(ds["instrument"]["anode"], "Cu")
        self.assertEqual(ds["instrument"]["tube_voltage"], {"value": 45.0, "unit": "kV"})

    def test_plain_zip_not_detected(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("Data/readme.txt", "1 2\n")
        self.assertNotIn("rigaku_rasx", detected("other.rasx", buffer.getvalue()))


class BrukerOpusTests(unittest.TestCase):
    def test_brukeropus_example_matches_independent_library(self):
        top, ds = load("bruker_opus_brukeropus.0")
        self.assertEqual((top["format_id"], top["supported"], top["technique"]),
                         ("bruker_opus", True, "ftir"))
        blocks = {b["id"]: b for b in ds["blocks"]}
        self.assertEqual(ds["blocks"][0]["id"], "absorbance")
        expected = {  # brukeropus 1.4.3: len, x0, x-1, y0, y-1
            "absorbance": (4927, 9997.720922928467, 499.4039959572754,
                           0.008768923580646515, 0.02339884825050831),
            "sample_spectrum": (4927, 9997.720922928467, 499.4039959572754,
                                1.8129392628907226e-05, 0.005232300143688917),
            "reference_spectrum": (4933, 10005.433725954834, 495.5475944440914,
                                   1.1293630450381897e-05, 0.00540732080116868),
            "sample_phase": (512, 15764.969385894532, 0.0,
                             -0.0010518527124077082, -3.2814319133758545),
            "sample_interferogram": (29456, 0.0, 29455.0,
                                     0.0005866613937541842, 0.000304766115732491),
            "reference_interferogram": (14728, 0.0, 14727.0,
                                        0.0004345518536865711, 0.000406760344048962),
        }
        self.assertEqual(set(blocks), set(expected))
        for key, (n, x0, x1, y0, y1) in expected.items():
            rows = blocks[key]["rows"]
            self.assertEqual(len(rows), n, key)
            self.assertAlmostEqual(rows[0][0], x0, places=9)
            self.assertAlmostEqual(rows[-1][0], x1, places=9)
            self.assertAlmostEqual(rows[0][1], y0, delta=abs(y0) * 1e-6)
            self.assertAlmostEqual(rows[-1][1], y1, delta=abs(y1) * 1e-6)
        self.assertEqual(blocks["absorbance"]["columns"][0]["unit"], "cm⁻¹")
        self.assertEqual(blocks["sample_interferogram"]["columns"][0]["quantity"], "point")
        self.assertEqual(ds["instrument"]["model"], "VERTEX 80V")
        self.assertEqual(ds["instrument"]["detector"], "RT-DLaTGS [Internal Pos.1]")
        self.assertEqual(ds["acquisition"]["sample_scans"], 50)
        self.assertEqual(ds["acquisition"]["resolution"], 4.0)
        self.assertEqual(ds["acquisition"]["sample_name"], "File Test")

    def test_near_miss_magic_not_detected(self):
        raw = (FIXTURES / "bruker_opus_brukeropus.0").read_bytes()
        self.assertNotIn("bruker_opus", detected("x.0", b"\x0a\x0a\xfe\xfd" + raw[4:]))
        broken = raw[:12] + b"\x00\x00\x00\x00" + raw[16:]  # directory offset 0
        self.assertNotIn("bruker_opus", detected("x.0", broken))


if __name__ == "__main__":
    unittest.main()
