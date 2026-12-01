import base64
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

MCP_DIR = Path(__file__).resolve().parent
ROOT = MCP_DIR.parent
sys.path.insert(0, str(MCP_DIR))
sys.path.insert(0, str(MCP_DIR / "py"))

import instruments
import server
from instruments.archive import open_safe_zip, parse_xml


FIXTURES = MCP_DIR / "fixtures" / "instruments"
NEWARE_FIXTURE = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "neware_21631502.csv"
LAND_FIXTURE = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "landt_21631502_cycle.csv"
ANDI_FIXTURE = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "andi_18254686_B_201.CDF"
AVANTAGE_FIXTURE = FIXTURES / "thermo_avantage_1436_Interior.xlsx"
MICROMERITICS_FIXTURE = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "pygaps_Micromeritics_Sample_C.xls"
AIF_FIXTURE = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "pygaps_isotherm.aif"
HORIBA_FIXTURE = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "horiba_labspec_example.txt"
PHI_FIXTURE = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "PHI_SnO2_10nm.spe"
RENISHAW_FIXTURE = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "renishaw_sp.wdf"


def read_fixture(name):
    return (FIXTURES / name).read_bytes()


class InstrumentReaderTests(unittest.TestCase):
    def assert_sample(self, file_name, format_id, technique, rows, first_x, first_y,
                      last_x, last_y):
        raw = read_fixture(file_name)
        candidates = instruments.detect(file_name, raw[:65536], len(raw))
        self.assertEqual(candidates[0]["format_id"], format_id)
        dataset = instruments.read(raw, file_name)
        self.assertEqual(dataset["technique"], technique)
        block = dataset["blocks"][0]
        self.assertEqual(len(block["rows"]), rows)
        x_index = next(i for i, col in enumerate(block["columns"]) if col["role"] == "x")
        y_index = next(i for i, col in enumerate(block["columns"]) if col["role"] == "y")
        self.assertAlmostEqual(block["rows"][0][x_index], first_x, places=6)
        self.assertAlmostEqual(block["rows"][0][y_index], first_y, places=6)
        self.assertAlmostEqual(block["rows"][-1][x_index], last_x, places=6)
        self.assertAlmostEqual(block["rows"][-1][y_index], last_y, places=6)
        table = instruments.to_table(dataset)
        self.assertTrue(all(isinstance(name, str) for name in table["columns"]))
        self.assertEqual(len(table["rows"]), rows)
        self.assertEqual(table["source_info"]["sha256"], dataset["source"]["sha256"])
        return dataset

    def test_autosorb_public_isotherm(self):
        dataset = self.assert_sample(
            "autosorb_18850109.txt", "autosorb_text", "bet", 35,
            0.0614931, 10.6649, 0.302946, 68.3333)
        self.assertEqual(dataset["instrument"]["vendor"], "Quantachrome")
        self.assertEqual(dataset["acquisition"]["sample_mass"], {"value": 0.0205, "unit": "g"})

    def test_biologic_public_mpt_eis(self):
        self.assert_sample(
            "biologic_7245929.mpt", "biologic_mpt", "eis", 43,
            -236.5377, -245.3759, 41.193985, 88.660782)

    def test_gamry_public_dta_eis(self):
        dataset = self.assert_sample(
            "gamry_7245929.DTA", "gamry_dta", "eis", 141,
            -67.27662, 22.38472, 80.35129, 1220.893)
        self.assertIn("freqinit", dataset["acquisition"])
        self.assertIn("-Z'' (Ω)", [col["name"] for col in dataset["blocks"][0]["columns"]])

    def test_chi_public_impedance_text(self):
        self.assert_sample(
            "chi_impedance_mit.txt", "chi_bin_txt", "eis", 73,
            98.91, 2.748, 5685.0, 15860.0)

    def test_neware_public_csv(self):
        if not NEWARE_FIXTURE.is_file():
            self.skipTest("Neware 3 MiB public fixture absent; kept outside the tracked test fixtures")
        raw = NEWARE_FIXTURE.read_bytes()
        dataset = instruments.read(raw, NEWARE_FIXTURE.name)
        self.assertEqual(dataset["format_id"], "neware_text")
        self.assertEqual(dataset["technique"], "battery_cycle")
        block = dataset["blocks"][0]
        rows = block["rows"]
        self.assertEqual(len(rows), 13086)
        self.assertEqual(rows[0][0:8], [1.0, 1.0, 1.0, "Rest", 0.0, 0.0, 0.0, 3.8133])
        self.assertEqual(rows[-1][0], len(rows))
        x_index = next(i for i, col in enumerate(block["columns"]) if col["role"] == "x")
        y_index = next(i for i, col in enumerate(block["columns"]) if col["role"] == "y")
        self.assertEqual((rows[0][x_index], rows[0][y_index]), (0.0, 3.8133))
        self.assertEqual((rows[-1][x_index], rows[-1][y_index]), (7.1931, 2.9995))

    def test_netzsch_public_thermal_text(self):
        dataset = self.assert_sample(
            "netzsch_4958743.txt", "netzsch_text", "dsc", 3080,
            29.399, 0.0036213, 799.95398, -0.21915)
        self.assertEqual(dataset["instrument"]["model"], "NETZSCH STA 449 C")
        self.assertEqual(dataset["acquisition"]["sample_mass"], {"value": 9.32, "unit": "mg"})

    def test_generic_tables_are_not_instrument_files(self):
        raw = b"x,y\n1,2\n3,4\n"
        self.assertEqual(instruments.detect("values.csv", raw, len(raw)), [])
        self.assertEqual(instruments.detect("book.xlsx", b"PK\x03\x04", 4), [])
        self.assertEqual(instruments.detect("ordinary.xls", b"\xd0\xcf\x11\xe0", 4), [])

    def test_public_binary_spa_and_jcamp_samples_are_detected_and_read(self):
        # Reader details are covered in test_instruments_extra.py; here only
        # detection -> read must agree on format and technique.
        cases = (
            ("nicolet_10885924.SPA", "nicolet_spa", "raman"),
            ("jcamp_lancashire.jdx", "jcamp_dx", "ftir"),
        )
        for file_name, format_id, technique in cases:
            with self.subTest(format_id=format_id):
                raw = read_fixture(file_name)
                candidates = instruments.detect(file_name, raw[:65536], len(raw))
                self.assertEqual(candidates[0]["format_id"], format_id)
                self.assertEqual(candidates[0]["technique"], technique)
                dataset = instruments.read(raw, file_name)
                self.assertEqual(dataset["format_id"], format_id)
                self.assertEqual(dataset["technique"], technique)
                self.assertGreater(len(dataset["blocks"][0]["rows"]), 100)

    def test_mislabeled_public_wdf_is_not_detected(self):
        file_name = "renishaw_4060237_mislabeled.wdf"
        raw = read_fixture(file_name)
        self.assertTrue(raw.startswith(b"Created by Windsond."))
        self.assertEqual(instruments.detect(file_name, raw[:65536], len(raw)), [])
        with self.assertRaisesRegex(ValueError, "无法识别.*已尝试"):
            instruments.read(raw, file_name)
        with self.assertRaisesRegex(ValueError, "无法识别"):
            instruments.read(raw, file_name, format_id="renishaw_wdf")

    def test_public_renishaw_wdf_spectrum(self):
        if not RENISHAW_FIXTURE.is_file():
            self.skipTest("valid WDF sample absent; kept in ignored fixtures from the MIT py-wdf-reader release")
        raw = RENISHAW_FIXTURE.read_bytes()
        self.assertEqual(instruments.detect(RENISHAW_FIXTURE.name, raw[:65536], len(raw))[0]["format_id"],
                         "renishaw_wdf")
        dataset = instruments.read(raw, RENISHAW_FIXTURE.name)
        block = dataset["blocks"][0]
        self.assertEqual(dataset["technique"], "raman")
        self.assertEqual(len(dataset["blocks"]), 1)
        self.assertEqual(len(block["rows"]), 1015)
        self.assertAlmostEqual(block["rows"][0][0], 2787.5144, places=3)
        self.assertAlmostEqual(block["rows"][0][1], 47.09271, places=4)
        self.assertAlmostEqual(block["rows"][-1][0], 1226.2753, places=3)
        self.assertAlmostEqual(block["rows"][-1][1], 21.815458, places=4)
        self.assertEqual(dataset["acquisition"]["accumulation_count"], {"value": 3, "unit": "1"})
        self.assertAlmostEqual(dataset["acquisition"]["laser_wavelength"]["value"],
                               532.2500935, places=4)

    def test_public_emsa_ras_and_xrdml_samples(self):
        dataset = self.assert_sample(
            "emsa_4986420_JRCNM62001a.msa", "emsa_msa", "eds", 4096,
            -0.4746525, 0.0, 19.9983, 0.0)
        self.assertEqual(dataset["blocks"][0]["columns"][0]["unit"], "keV")
        self.assertEqual(dataset["blocks"][0]["columns"][1]["unit"], "Counts")

        dataset = self.assert_sample(
            "rigaku_17575248_Gyp-AFS-Coated.ras", "rigaku_ras", "xrd", 4351,
            3.0, 238.0, 90.0, 423.0)
        self.assertEqual(dataset["acquisition"]["step"], {"value": 0.02, "unit": "deg"})
        candidate = instruments.detect("rigaku_17575248_Gyp-AFS-Coated.ras",
                                       read_fixture("rigaku_17575248_Gyp-AFS-Coated.ras")[:65536],
                                       101780)[0]
        self.assertFalse(any("没有经过真实样本验证" in reason for reason in candidate["reasons"]))

        dataset = self.assert_sample(
            "xrdml_1291900_Cu_calcite.xrdml", "panalytical_xrdml", "xrd", 3890,
            5.00135563, 1948.0, 69.99148069, 118.0)
        self.assertTrue(dataset["instrument"]["model"])
        with self.assertRaisesRegex(ValueError, "DTD/entity"):
            instruments.read(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><xrdMeasurements/>',
                             "evil.xrdml")
        utf16_dtd = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><xrdMeasurements/>'.encode("utf-16")
        with self.assertRaisesRegex(ValueError, "DTD/entity"):
            parse_xml(utf16_dtd)

    def test_public_vamas_multiregion_xps(self):
        raw = read_fixture("vamas_4899130_3rd.vms")
        self.assertEqual(instruments.detect("sample.vms", raw[:65536], len(raw))[0]["format_id"], "vamas")
        dataset = instruments.read(raw, "vamas_4899130_3rd.vms")
        self.assertEqual(dataset["technique"], "xps")
        self.assertEqual([len(block["rows"]) for block in dataset["blocks"]], [125, 81, 109])
        first, last = dataset["blocks"][0]["rows"][0], dataset["blocks"][0]["rows"][-1]
        self.assertEqual(first, [309.0, 175.8, 0.594851])
        self.assertEqual(last, [278.0, 34.0, 0.586506])
        self.assertEqual(dataset['blocks'][0]['acquisition'], {
            'scans': 1, 'dwell_s': 1.0, 'step_ev': 0.25,
        })  # The fixture uses VAMAS's 1e37 sentinel for unspecified pass energy.
        self.assertEqual(dataset["blocks"][0]["columns"][0]["quantity"], "binding_energy")
        self.assertEqual(dataset["blocks"][0]["columns"][2]["role"], "aux")
        self.assertEqual(dataset["acquisition"]["source_energy"], {"value": 1486.6, "unit": "eV"})

    def test_public_thermo_avantage_export(self):
        raw = AVANTAGE_FIXTURE.read_bytes()
        candidates = instruments.detect(AVANTAGE_FIXTURE.name, raw[:65536], len(raw))
        self.assertEqual(candidates[0]["format_id"], "thermo_avantage")
        dataset = instruments.read(raw, AVANTAGE_FIXTURE.name)
        self.assertEqual(dataset["technique"], "xps")
        self.assertEqual([len(block["rows"]) for block in dataset["blocks"]],
                         [191, 201, 181, 1361])
        block = dataset["blocks"][0]
        self.assertEqual(block["rows"][0][:2], [298.08, 11934.1])
        self.assertEqual(block["rows"][-1][:2], [279.08, 6979.37])
        self.assertEqual(dataset["instrument"]["software"], "Avantage")
        self.assertEqual(dataset["acquisition"]["energy_step"], {"value": 0.1, "unit": "eV"})

    def test_public_micromeritics_xls_export(self):
        if not MICROMERITICS_FIXTURE.is_file():
            self.skipTest("pyGAPS Micromeritics sample absent; kept in ignored fixtures because sample redistribution terms are unclear")
        raw = MICROMERITICS_FIXTURE.read_bytes()
        candidates = instruments.detect(MICROMERITICS_FIXTURE.name, raw[:65536], len(raw))
        self.assertEqual(candidates[0]["format_id"], "micromeritics_xls")
        dataset = instruments.read(raw, MICROMERITICS_FIXTURE.name)
        block = dataset["blocks"][0]
        self.assertEqual(dataset["technique"], "bet")
        self.assertEqual(len(block["rows"]), 66)
        self.assertEqual(block["rows"][0], [5.369984137360007e-07, 14.453500042511042])
        self.assertEqual(block["rows"][-1], [0.101583, 148.067727826255])
        self.assertEqual(dataset["instrument"]["software"], "3Flex 5.02")
        self.assertEqual(dataset["acquisition"]["sample_mass"], {"value": 1.0, "unit": "g"})
        self.assertEqual(dataset["acquisition"]["bath_temperature"], {"value": 77.3, "unit": "K"})

    def test_public_aif_adsorption(self):
        if not AIF_FIXTURE.is_file():
            self.skipTest("pyGAPS AIF example absent; kept in ignored fixtures because sample redistribution terms are unclear")
        raw = AIF_FIXTURE.read_bytes()
        self.assertEqual(instruments.detect(AIF_FIXTURE.name, raw[:65536], len(raw))[0]["format_id"],
                         "aif_adsorption")
        dataset = instruments.read(raw, AIF_FIXTURE.name)
        self.assertEqual(dataset["technique"], "bet")
        self.assertEqual([len(block["rows"]) for block in dataset["blocks"]], [20, 7])
        adsorption, desorption = dataset["blocks"]
        self.assertEqual(adsorption["rows"][0], [0.15584, 0.76233, 28.788])
        self.assertEqual(adsorption["rows"][-1], [24.68, 15.003, 20.186])
        self.assertEqual(desorption["rows"][-1], [4.4989, 11.199, 20.186])
        self.assertEqual(dataset["acquisition"]["temperature"], {"value": 303.0, "unit": "K"})
        self.assertEqual(dataset["acquisition"]["adsorptive"]["value"], "carbon dioxide")

    def test_public_horiba_labspec_mapping(self):
        if not HORIBA_FIXTURE.is_file():
            self.skipTest("HORIBA LabSpec sample absent; kept in ignored fixtures from a GPL-3 repository")
        raw = HORIBA_FIXTURE.read_bytes()
        self.assertEqual(instruments.detect(HORIBA_FIXTURE.name, raw[:65536], len(raw))[0]["format_id"],
                         "horiba_labspec")
        dataset = instruments.read(raw, HORIBA_FIXTURE.name)
        self.assertEqual(dataset["technique"], "raman")
        self.assertEqual(len(dataset["blocks"]), 120)
        self.assertTrue(all(len(block["rows"]) == 681 for block in dataset["blocks"]))
        self.assertEqual(dataset["blocks"][0]["rows"][0], [102.245, 256.0, -7.54551, -7.68233])
        self.assertEqual(dataset["blocks"][0]["rows"][-1], [1998.12, 466.0, -7.54551, -7.68233])
        self.assertEqual(dataset["blocks"][-1]["rows"][0], [102.245, 70.0, 9.49011, 6.35681])

    def test_public_phi_spe_xps(self):
        if not PHI_FIXTURE.is_file():
            self.skipTest("PHI SPE sample absent; kept in ignored fixtures because sample-file terms are unclear")
        raw = PHI_FIXTURE.read_bytes()
        self.assertEqual(instruments.detect(PHI_FIXTURE.name, raw[:65536], len(raw))[0]["format_id"],
                         "phi_spe")
        dataset = instruments.read(raw, PHI_FIXTURE.name)
        block = dataset["blocks"][0]
        self.assertEqual(dataset["technique"], "xps")
        self.assertEqual(len(dataset["blocks"]), 1)
        self.assertEqual(len(block["rows"]), 1751)
        self.assertEqual(block["rows"][0][0], 1400.0)
        self.assertEqual(block["rows"][-1][0], 0.0)
        self.assertAlmostEqual(block["rows"][0][1], 54866.668, places=2)
        self.assertAlmostEqual(block["rows"][-1][1], 191.66667, places=2)
        self.assertEqual(dataset["instrument"]["model"], "VersaProbe 4")
        self.assertEqual(dataset["acquisition"]["pass_energy"], {"value": 224.0, "unit": "eV"})
        self.assertEqual(dataset["acquisition"]["source_energy"], {"value": 1486.6, "unit": "eV"})

    def test_public_neware_ndax(self):
        raw = read_fixture("neware_14205654.ndax")
        self.assertEqual(instruments.detect("sample.ndax", raw[:65536], len(raw))[0]["format_id"],
                         "neware_ndax")
        dataset = instruments.read(raw, "neware_14205654.ndax")
        block = dataset["blocks"][0]
        self.assertEqual(dataset["technique"], "battery_cycle")
        self.assertEqual(len(block["rows"]), 33060)
        self.assertEqual(block["rows"][0][0], 1)
        self.assertAlmostEqual(block["rows"][0][1], 0.9123109, places=6)
        self.assertEqual(block["rows"][0][2], 0.0)
        self.assertEqual(block["rows"][-1][0], 33060)
        self.assertAlmostEqual(block["rows"][-1][1], 0.9274625, places=6)
        self.assertAlmostEqual(block["rows"][-1][2], -1.9833519, places=6)

    def test_public_bruker_brml(self):
        dataset = self.assert_sample(
            "brml_10891027_Pentalofos.brml", "bruker_brml", "xrd", 4625,
            3.0001, 633.0, 93.0095, 2400.0)
        x_column = next(column for column in dataset["blocks"][0]["columns"] if column["role"] == "x")
        self.assertEqual(x_column["quantity"], "two_theta")
        self.assertEqual(dataset["blocks"][0]["columns"][-1]["unit"], "counts")

    def test_public_biologic_mpr(self):
        raw = read_fixture("biologic_15747202_110MG09_C02.mpr")
        self.assertEqual(instruments.detect("sample.mpr", raw[:65536], len(raw))[0]["format_id"],
                         "biologic_mpr")
        dataset = instruments.read(raw, "biologic_15747202_110MG09_C02.mpr")
        self.assertEqual(dataset["technique"], "battery_cycle")
        block = dataset["blocks"][0]
        self.assertEqual(len(block["rows"]), 6)
        columns = {column["name"]: index for index, column in enumerate(block["columns"])}
        time_index = columns["time (s)"]
        voltage_index = columns["Ewe (V)"]
        self.assertAlmostEqual(block["rows"][0][time_index], 0.0482, places=5)
        self.assertAlmostEqual(block["rows"][-1][time_index], 46.31799883, places=5)
        self.assertAlmostEqual(block["rows"][0][voltage_index], 1.3460034, places=5)
        self.assertAlmostEqual(block["rows"][-1][voltage_index], 4.1424556, places=5)

    def test_public_landt_text_export(self):
        if not LAND_FIXTURE.exists():
            self.skipTest("public Landt fixture not present; source is documented in fixtures README")
        raw = LAND_FIXTURE.read_bytes()
        dataset = instruments.read(raw, "landt_21631502_cycle.csv")
        block = dataset["blocks"][0]
        self.assertEqual(dataset["format_id"], "land_text")
        self.assertEqual(len(block["rows"]), 25162)
        x_index = next(i for i, column in enumerate(block["columns"]) if column["role"] == "x")
        y_index = next(i for i, column in enumerate(block["columns"]) if column["role"] == "y")
        self.assertEqual((block["rows"][0][x_index], block["rows"][0][y_index]), (0.02, 2.9215))
        self.assertEqual((block["rows"][-1][x_index], block["rows"][-1][y_index]), (262657.764, 0.1086))

    def test_public_andi_cdf_chromatogram(self):
        if not ANDI_FIXTURE.is_file():
            self.skipTest("public ANDI-CDF fixture absent; kept outside tracked fixtures")
        raw = ANDI_FIXTURE.read_bytes()
        candidates = instruments.detect(ANDI_FIXTURE.name, raw[:65536], len(raw))
        self.assertEqual(candidates[0]["format_id"], "andi_cdf")
        dataset = instruments.read(raw, ANDI_FIXTURE.name)
        block = dataset["blocks"][0]
        self.assertEqual(dataset["technique"], "gcms")
        self.assertEqual(len(block["rows"]), 4662)
        self.assertAlmostEqual(block["rows"][0][0], 1.01100001484, places=7)
        self.assertAlmostEqual(block["rows"][0][1], 1266000.125, places=3)
        self.assertAlmostEqual(block["rows"][-1][0], 9599.22912598, places=5)
        self.assertAlmostEqual(block["rows"][-1][1], 1537978.375, places=3)
        self.assertEqual(dataset["acquisition"]["run_time"], {"value": 9600.0, "unit": "Seconds"})

    def test_container_guards_reject_zip_bombs_and_traversal(self):
        bomb = io.BytesIO()
        with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("payload.xml", b"0" * (1024 * 1024))
        with self.assertRaisesRegex(ValueError, "压缩比"):
            with open_safe_zip(bomb.getvalue()):
                self.fail("unsafe ZIP should not be yielded")
        traversal = io.BytesIO()
        with zipfile.ZipFile(traversal, "w") as archive:
            archive.writestr("../outside.xml", b"<root/>")
        with self.assertRaisesRegex(ValueError, "路径不安全"):
            with open_safe_zip(traversal.getvalue()):
                self.fail("unsafe ZIP should not be yielded")

    def test_unknown_format_error_and_file_size_cap(self):
        with self.assertRaisesRegex(ValueError, "无法识别.*已尝试"):
            instruments.read(b"x,y\n1,2\n", "values.csv")
        with self.assertRaisesRegex(ValueError, "过大"):
            instruments.detect("large.mpt", b"EC-Lab", instruments.MAX_INSTRUMENT_BYTES + 1)

    def test_multiblock_table_layouts_and_technique_conventions(self):
        data = {
            "source": {"file_name": "sample", "sha256": "0" * 64, "size": 1},
            "format_id": "synthetic", "technique": "eis", "instrument": {},
            "acquisition": {}, "warnings": [],
            "blocks": [
                {"id": "a", "label": "A", "columns": [
                    {"name": "Z′", "quantity": "z_real", "unit": "Ω", "role": "x"},
                    {"name": "−Z″", "quantity": "minus_z_imag", "unit": "Ω", "role": "y"},
                ], "rows": [[1, 2], [3, 4]]},
                {"id": "b", "label": "B", "columns": [
                    {"name": "Z′", "quantity": "z_real", "unit": "Ω", "role": "x"},
                    {"name": "−Z″", "quantity": "minus_z_imag", "unit": "Ω", "role": "y"},
                ], "rows": [[1, 5], [3, 6]]},
            ],
        }
        long = instruments.to_table(data)
        wide = instruments.to_table(data, layout="wide")
        self.assertEqual(long["rows"], [["A", 1, 2], ["A", 3, 4], ["B", 1, 5], ["B", 3, 6]])
        self.assertEqual(wide["columns"], ["Z′", "A — −Z″", "B — −Z″"])
        self.assertEqual(wide["rows"], [[1, 2, 5], [3, 4, 6]])
        mismatched = {**data, "blocks": [*data["blocks"]]}
        mismatched["blocks"][1] = {
            **data["blocks"][1],
            "columns": [data["blocks"][1]["columns"][0],
                        {**data["blocks"][1]["columns"][1], "unit": "mΩ"}],
        }
        with self.assertRaisesRegex(ValueError, "同名列"):
            instruments.to_table(mismatched)
        from instruments.techniques import TECHNIQUES
        self.assertTrue(TECHNIQUES["xps"]["x_reversed"])
        self.assertEqual(TECHNIQUES["eis"]["aspect"], "equal")

    def test_tool_base64_and_viewer_endpoint(self):
        raw = read_fixture("chi_impedance_mit.txt")
        payload = {
            "file_name": "chi_impedance_mit.txt",
            "data_base64": base64.b64encode(raw).decode("ascii"),
        }
        opened = server.tool_figure_open_instrument(payload)
        self.assertEqual(opened["dataset"]["format_id"], "chi_bin_txt")
        self.assertEqual(opened["table"]["columns"][0], "Freq/Hz")
        self.assertNotIn("elements", opened)

        detected = server.tool_figure_detect_instrument(payload)
        self.assertEqual(detected["candidates"][0]["format_id"], "chi_bin_txt")

        old_data_dir = os.environ.get("FIGURE_DATA_DIR")
        with tempfile.TemporaryDirectory(prefix="figure-instrument-tests-") as data_dir:
            os.environ["FIGURE_DATA_DIR"] = data_dir
            try:
                import viewer
                httpd = ThreadingHTTPServer(("127.0.0.1", 0), viewer.ViewerHandler)
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                try:
                    def post(endpoint):
                        request = urllib.request.Request(
                            "http://127.0.0.1:%d/api/instrument/%s"
                            % (httpd.server_address[1], endpoint),
                            data=json.dumps(payload).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with urllib.request.urlopen(request, timeout=10) as response:
                            return json.loads(response.read().decode("utf-8"))

                    opened_http = post("open")
                    detected_http = post("detect")
                    self.assertEqual(opened_http["dataset"]["format_id"], "chi_bin_txt")
                    self.assertEqual(opened_http["table"]["rows"][0][1], 98.91)
                    self.assertEqual(
                        detected_http["candidates"][0]["format_id"], "chi_bin_txt")

                    head_payload = {
                        "file_name": "chi_impedance_mit.txt",
                        "size": len(raw),
                        "head_base64": base64.b64encode(raw[:65536]).decode("ascii"),
                    }
                    request = urllib.request.Request(
                        "http://127.0.0.1:%d/api/instrument/detect"
                        % httpd.server_address[1],
                        data=json.dumps(head_payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(request, timeout=10) as response:
                            detected_head = json.loads(response.read().decode("utf-8"))
                    except urllib.error.HTTPError as exc:
                        self.fail("header instrument detect returned HTTP %s: %s" %
                                  (exc.code, exc.read().decode("utf-8", "replace")))
                    self.assertTrue(detected_head["candidates"][0]["supported"])

                    request = urllib.request.Request(
                        "http://127.0.0.1:%d/api/instrument/open?file_name=%s"
                        % (httpd.server_address[1],
                           urllib.parse.quote("chi_impedance_mit.txt")),
                        data=raw,
                        headers={"Content-Type": "application/octet-stream"},
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(request, timeout=10) as response:
                            opened_raw = json.loads(response.read().decode("utf-8"))
                    except urllib.error.HTTPError as exc:
                        self.fail("raw instrument open returned HTTP %s: %s" %
                                  (exc.code, exc.read().decode("utf-8", "replace")))
                    self.assertEqual(opened_raw["dataset"]["format_id"], "chi_bin_txt")
                    self.assertEqual(opened_raw["dataset"]["technique_info"]["aspect"], "equal")
                    self.assertEqual(opened_raw["table"]["rows"][0][1], 98.91)
                finally:
                    httpd.shutdown()
                    httpd.server_close()
                    thread.join(timeout=5)
            finally:
                if old_data_dir is None:
                    os.environ.pop("FIGURE_DATA_DIR", None)
                else:
                    os.environ["FIGURE_DATA_DIR"] = old_data_dir

    def test_open_instrument_returns_xps_element_suggestions(self):
        path = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / \
            "xps_eds" / "specs_sle_16086027_RRGV13_fresh.sle"
        opened = server.tool_figure_open_instrument({"path": str(path)})
        self.assertEqual(opened["elements"]["schema"], "xps-elements/1")
        self.assertIn("groups", opened["drift"])
        self.assertEqual(opened["elements"]["line_table"],
                         "presets/xps_element_lines.json")


if __name__ == "__main__":
    unittest.main()
