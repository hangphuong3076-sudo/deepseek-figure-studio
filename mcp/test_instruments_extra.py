"""Extra instrument readers checked against public samples.

Expected values come from raw text/binary inspection of the samples, the
vendor-exported CSV twin of a SPA file, and (for JCAMP-DX) the MIT ``jcamp``
1.2.2 package run per block in a throwaway venv; never from these readers.
"""
import base64
import json
import os
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import numpy as np

MCP_DIR = Path(__file__).resolve().parent
ROOT = MCP_DIR.parent
sys.path.insert(0, str(MCP_DIR / "py"))

import instruments

FIXTURES = MCP_DIR / "fixtures" / "instruments"
IGNORED = ROOT / "docs" / "optimization" / "instruments" / "fixtures"


def load(path):
    raw = path.read_bytes()
    top = instruments.detect(path.name, raw[:65536], len(raw))[0]
    return top, instruments.read(raw, path.name)


def xy(block):
    xi = next(i for i, c in enumerate(block["columns"]) if c["role"] == "x")
    yi = next(i for i, c in enumerate(block["columns"]) if c["role"] == "y")
    return [r[xi] for r in block["rows"]], [r[yi] for r in block["rows"]]


class ExtraReaderTests(unittest.TestCase):
    def test_nicolet_spa_raman_public_sample(self):
        top, ds = load(FIXTURES / "nicolet_10885924.SPA")
        self.assertEqual((top["format_id"], top["supported"]), ("nicolet_spa", True))
        self.assertEqual(ds["technique"], "raman")
        block = ds["blocks"][0]
        x, y = xy(block)
        self.assertEqual(len(x), 565)
        self.assertAlmostEqual(x[0], 599.357177734375, places=6)
        self.assertAlmostEqual(x[-1], 55.529781341552734, places=6)
        self.assertAlmostEqual(y[0], -0.038664400577545166, places=9)
        self.assertAlmostEqual(y[-1], 4.4730095863342285, places=9)
        self.assertEqual(block["columns"][0]["unit"], "cm⁻¹")
        self.assertEqual(block["columns"][0]["quantity"], "raman_shift")
        self.assertEqual(ds["acquisition"]["title"], "*Subtraction Result:TiO2")
        self.assertIn("as Raman intensity", ds["acquisition"]["history"])

    def test_nicolet_spa_matches_omnic_csv_export(self):
        spa = IGNORED / "nicolet_5788945_IR.SPA"
        csv = IGNORED / "nicolet_5788945_IR.csv"
        if not (spa.is_file() and csv.is_file()):
            self.skipTest("Zenodo 5788945 SPA/CSV pair absent; kept in ignored fixtures")
        top, ds = load(spa)
        self.assertEqual(top["format_id"], "nicolet_spa")
        self.assertEqual(ds["technique"], "ftir")
        block = ds["blocks"][0]
        self.assertEqual([c["unit"] for c in block["columns"]], ["cm⁻¹", "%"])
        self.assertEqual(block["columns"][1]["quantity"], "transmittance")
        self.assertEqual(ds["acquisition"]["scans"], 32)
        x, y = xy(block)
        ref = [tuple(float(v.replace(",", ".")) for v in line.split(";"))
               for line in csv.read_text().split()]
        ref = ref[1:][::-1]  # CSV is ascending with one padding point at 399.67
        self.assertEqual(len(x), len(ref))
        for (rx, ry), sx, sy in zip(ref, x, y):
            self.assertAlmostEqual(sx, rx, delta=1e-3)
            self.assertAlmostEqual(sy, ry, delta=1e-5 * max(1.0, abs(ry)))

    def test_jcamp_compound_asdf_dif_blocks(self):
        top, ds = load(FIXTURES / "jcamp_lancashire.jdx")
        self.assertEqual((top["format_id"], top["supported"]), ("jcamp_dx", True))
        self.assertEqual(ds["technique"], "ftir")
        self.assertEqual(ds["warnings"], [])
        self.assertEqual(ds["instrument"]["model"], "PERKIN-ELMER 1600 FT-IR")
        # NPOINTS, FIRSTY per block from the headers; last ordinate from the Y-check line.
        expected = [(1976, 0.0467, 0.3528), (1976, 0.0554, 0.4396), (3951, 0.5607, 0.6564),
                    (1976, 0.378, 0.3689), (3951, 0.5385, 0.7228)]
        self.assertEqual(len(ds["blocks"]), 5)
        for block, (n, first_y, last_y) in zip(ds["blocks"], expected):
            with self.subTest(block=block["label"]):
                x, y = xy(block)
                self.assertEqual(len(x), n)
                self.assertAlmostEqual(x[0], 4400.0)
                self.assertAlmostEqual(x[-1], 450.0)
                self.assertAlmostEqual(y[0], first_y, places=9)
                self.assertAlmostEqual(y[-1], last_y, places=9)
                self.assertEqual(block["columns"][0]["unit"], "cm⁻¹")
                self.assertEqual(block["columns"][1]["quantity"], "transmittance")
        x, y = xy(ds["blocks"][0])
        self.assertAlmostEqual(min(y), 0.0212, places=9)
        self.assertAlmostEqual(max(y), 0.4932, places=9)

    def test_jcamp_point_count_mismatch_is_rejected(self):
        raw = (FIXTURES / "jcamp_lancashire.jdx").read_bytes().replace(
            b"##NPOINTS= 1976", b"##NPOINTS= 1977", 1)
        with self.assertRaisesRegex(ValueError, "NPOINTS"):
            instruments.read(raw, "bad.jdx")

    def test_chi_cv_text(self):
        top, ds = load(FIXTURES / "chi_cv_ecat_mit.txt")
        self.assertEqual((top["format_id"], top["technique"]), ("chi_text_cv", "cv"))
        self.assertEqual(ds["technique"], "cv")
        self.assertEqual(ds["instrument"]["model"], "CHI660D")
        self.assertEqual(ds["acquisition"]["scan_rate"], {"value": 0.1, "unit": "V/s"})
        self.assertEqual(ds["acquisition"]["segment"]["value"], 3)
        block = ds["blocks"][0]
        self.assertEqual([c["unit"] for c in block["columns"]], ["V", "A"])
        x, y = xy(block)
        self.assertEqual(len(x), 4400)
        self.assertEqual((x[0], y[0]), (0.0, -1.812e-7))
        self.assertEqual((x[-1], y[-1]), (0.001, -1.164e-6))
        self.assertEqual((min(x), max(x)), (-1.2, 1.0))

    def test_chi_amperometric_it_text(self):
        path = IGNORED / "chi_it_ecat_mit.txt"
        if not path.is_file():
            self.skipTest("720 KB CHI i-t sample (eCAT, MIT) absent; kept in ignored fixtures")
        top, ds = load(path)
        self.assertEqual(top["format_id"], "chi_text_cv")
        self.assertEqual(ds["acquisition"]["technique_title"], "Amperometric i-t Curve")
        self.assertEqual(ds["technique"], "amperometric")
        self.assertEqual(ds["acquisition"]["init_e"], {"value": -0.95, "unit": "V"})
        block = ds["blocks"][0]
        self.assertEqual([c["unit"] for c in block["columns"]], ["s", "A"])
        x, y = xy(block)
        self.assertEqual(len(x), 35988)
        self.assertEqual((x[0], y[0]), (0.1, 7.628e-4))
        self.assertEqual((x[-1], y[-1]), (3600.0, 1.464e-4))

    def test_plain_tables_are_not_chi_or_jcamp(self):
        for name, raw in (("cv.csv", b"Potential/V, Current/A\n0.1, 1e-6\n"),
                          ("cv.txt", b"x\nCyclic Voltammetry\nPotential/V, Current/A\n0,1\n"),
                          ("values.csv", b"x,y\n1,2\n"),
                          ("spec.jdx", b"4400 1 2 3\n")):
            with self.subTest(name=name):
                self.assertEqual(instruments.detect(name, raw, len(raw)), [])


WDF_ZIP = IGNORED / "renishaw_spectra_files.zip"  # MIT py-wdf-reader test files


def wdf_sample(name):
    if not WDF_ZIP.is_file():
        raise unittest.SkipTest("renishaw_spectra_files.zip absent; kept in ignored fixtures")
    with zipfile.ZipFile(WDF_ZIP) as archive:
        return archive.read("spectra_files/" + name)


def raw_wdf(raw):
    """Independent struct walk of WDF1 blocks; never uses renishawWiRE."""
    blocks, pos = {}, 0
    while pos + 16 <= len(raw):
        size = struct.unpack_from("<q", raw, pos + 8)[0]
        blocks.setdefault(raw[pos:pos + 4], pos)
        pos += size
    points, capacity, count = struct.unpack_from("<iqq", raw, 0x3C)
    data = np.frombuffer(raw, "<f4", count * points, blocks[b"DATA"] + 16).reshape(count, points)
    x = np.frombuffer(raw, "<f4", points, blocks[b"XLST"] + 24)
    origin = {}
    if b"ORGN" in blocks:
        cur = blocks[b"ORGN"] + 0x14
        n_lists = struct.unpack_from("<i", raw, 0x3C + 32)[0]
        for _ in range(n_lists):
            kind = struct.unpack_from("<I", raw, cur)[0] & 0x7FFFFFFF
            origin[kind] = np.frombuffer(raw, "<f8", count, cur + 24)  # 3/4/5 = X/Y/Z
            cur += 0x18 + 8 * capacity
    return count, points, data, x, origin


class RenishawWdfTests(unittest.TestCase):
    def check_against_raw(self, name, expected_count, axes):
        raw = wdf_sample(name)
        count, points, data, x, origin = raw_wdf(raw)
        ds = instruments.read(raw, name)
        self.assertEqual((count, len(ds["blocks"])), (expected_count, expected_count))
        self.assertEqual(ds["acquisition"]["points_per_spectrum"], points)
        for index in sorted({0, 1, count // 2, count - 1}):
            block = ds["blocks"][index]
            bx, by = xy(block)
            self.assertEqual(len(bx), points)
            np.testing.assert_array_equal(bx, x.astype(float))
            np.testing.assert_array_equal(by, data[index].astype(float))
            names = [c["name"] for c in block["columns"]]
            for axis, kind in axes:
                value = float(origin[kind][index])
                self.assertEqual(block["rows"][0][names.index(axis + " Coordinate (µm)")], value)
                self.assertEqual(block["metadata"]["coordinates"][axis.lower()],
                                 {"value": value, "unit": "µm"})
        self.assertEqual(len({b["label"] for b in ds["blocks"]}), count)
        return ds

    def test_streamline_map_reshaped_per_spectrum_with_grid(self):
        ds = self.check_against_raw("Streamline.wdf", 2205, [("X", 3), ("Y", 4)])
        block = ds["blocks"][0]
        self.assertEqual(block["columns"][0]["unit"], "cm^-1")
        self.assertEqual(block["columns"][0]["quantity"], "raman_shift")
        self.assertEqual(len(block["rows"]), 394)
        grid = ds["acquisition"]["map"]
        self.assertEqual((grid["columns"], grid["rows"], grid["fast_axis"]), (45, 49, "y"))
        # ORGN: X stays at -8100.3 for the first 49 spectra while Y steps by 2.6 um.
        self.assertEqual(ds["blocks"][48]["metadata"]["map_index"], {"row": 48, "column": 0})
        self.assertEqual(ds["blocks"][49]["metadata"]["map_index"], {"row": 0, "column": 1})

    def test_line_and_depth_series_keep_each_spectrum(self):
        ds = self.check_against_raw("line.wdf", 235, [("X", 3), ("Y", 4)])
        self.assertEqual(ds["acquisition"]["scan_type"], "StreamLineHR")
        self.assertNotIn("map_index", ds["blocks"][0]["metadata"])
        ds = self.check_against_raw("depth.wdf", 40, [("Z", 5)])
        self.assertEqual(ds["blocks"][1]["label"], "Spectrum 2 (Z=-9.5 µm)")
        self.assertEqual([c["name"] for c in ds["blocks"][0]["columns"]][2:], ["Z Coordinate (µm)"])
        self.assertTrue(any("20 条光谱在文件中全部为 0" in w for w in ds["warnings"]))

    def test_undefined_wdf_ramp_is_raw_data_and_flagged(self):
        ds = self.check_against_raw("undefined.wdf", 2, [])
        self.assertEqual(ds["blocks"][0]["columns"][0]["quantity"], "spectral_axis")
        self.assertEqual(ds["blocks"][0]["columns"][1]["unit"], "")
        self.assertTrue(any("严格线性" in w for w in ds["warnings"]))
        self.assertTrue(any("RamanShift" in w for w in ds["warnings"]))

    def test_oversized_map_is_rejected_with_reason(self):
        raw = wdf_sample("mapping.wdf")
        with self.assertRaisesRegex(ValueError, "11227 条光谱 × 1015 点.*上限"):
            instruments.read(raw, "mapping.wdf")

    def test_xlst_length_mismatch_is_not_truncated(self):
        raw = bytearray(wdf_sample("sp.wdf"))
        struct.pack_into("<i", raw, 0x3C + 28, 1014)  # header xlist_length
        with self.assertRaisesRegex(ValueError, "XLST 光谱轴长度 1014.*1015.*避免截断"):
            instruments.read(bytes(raw), "sp.wdf")


class OptionalDependencyTests(unittest.TestCase):
    def test_missing_reader_dependency_only_disables_that_format(self):
        wdf = wdf_sample("sp.wdf") if WDF_ZIP.is_file() else b"WDF1" + b"\0" * 600
        chi = (FIXTURES / "chi_impedance_mit.txt").read_bytes()
        with mock.patch.dict(sys.modules):
            for key in [k for k in sys.modules if k == "instruments" or k.startswith("instruments.")]:
                del sys.modules[key]
            sys.modules["renishawWiRE"] = None  # import raises ModuleNotFoundError
            import instruments as fresh
            from instruments import registry
            self.assertNotIn("renishaw_wdf", fresh.READERS)
            self.assertIn("renishawWiRE", registry.UNAVAILABLE_READERS["renishaw_wdf"])
            top = fresh.detect("a.wdf", wdf[:65536], len(wdf))[0]
            self.assertEqual((top["format_id"], top["supported"]), ("renishaw_wdf", False))
            self.assertIn("缺少可选依赖 renishawWiRE", top["reasons"][-1])
            with self.assertRaisesRegex(ValueError, "缺少可选依赖 renishawWiRE"):
                fresh.read(wdf, "a.wdf")
            self.assertEqual(fresh.read(chi, "chi_impedance_mit.txt")["format_id"], "chi_bin_txt")
        self.assertIn("renishaw_wdf", instruments.READERS)

    def test_viewer_reports_unloaded_instruments_cleanly(self):
        old = os.environ.get("FIGURE_DATA_DIR")
        with tempfile.TemporaryDirectory(prefix="figure-instrument-none-") as data_dir:
            os.environ["FIGURE_DATA_DIR"] = data_dir
            try:
                import viewer
                with mock.patch.object(viewer, "INSTRUMENTS", None):
                    httpd = ThreadingHTTPServer(("127.0.0.1", 0), viewer.ViewerHandler)
                    threading.Thread(target=httpd.serve_forever, daemon=True).start()
                    try:
                        request = urllib.request.Request(
                            "http://127.0.0.1:%d/api/instrument/detect" % httpd.server_address[1],
                            data=json.dumps({"file_name": "a.wdf", "data_base64":
                                             base64.b64encode(b"WDF1").decode()}).encode(),
                            headers={"Content-Type": "application/json"}, method="POST")
                        with self.assertRaises(urllib.error.HTTPError) as caught:
                            urllib.request.urlopen(request, timeout=10)
                        body = json.loads(caught.exception.read().decode("utf-8"))
                        caught.exception.close()
                    finally:
                        httpd.shutdown()
                        httpd.server_close()
            finally:
                if old is None:
                    os.environ.pop("FIGURE_DATA_DIR", None)
                else:
                    os.environ["FIGURE_DATA_DIR"] = old
        self.assertEqual(caught.exception.code, 503)
        self.assertIn("仪器读取模块未能加载", body["error"])
        self.assertNotIn("NoneType", body["error"])

if __name__ == "__main__":
    unittest.main()
