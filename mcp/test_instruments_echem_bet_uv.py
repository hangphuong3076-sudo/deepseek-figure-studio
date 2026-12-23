"""Autolab NOVA ASCII, Micromeritics text and UV-Vis text readers.

Expected values were read off the raw sample text (head/tail/awk) and, for
the Gemini report, from cheminfo/isotherm-analysis' own MIT test
(fromMicrometricsTXT.test.js); never from these readers. Samples and licenses:
fixtures/instruments/SOURCES-echem_bet_uv.md.
"""
import sys
import unittest
from pathlib import Path

MCP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(MCP_DIR / "py"))

import instruments

FIXTURES = MCP_DIR / "fixtures" / "instruments"


def load(file_name):
    path = FIXTURES / file_name
    raw = path.read_bytes()
    top = instruments.detect(path.name, raw[:65536], len(raw))[0]
    return top, instruments.read(raw, path.name)


def column(block, role):
    index = next(i for i, c in enumerate(block["columns"]) if c["role"] == role)
    return block["columns"][index], [row[index] for row in block["rows"]]


def ids(name, raw):
    return [c["format_id"] for c in instruments.detect(name, raw, len(raw))]


class AutolabNovaTests(unittest.TestCase):
    def test_cv_semicolon_decimal_comma(self):
        top, ds = load("autolab_nova_ascii_julschleinitz_cv.txt")
        self.assertEqual((top["format_id"], top["supported"]), ("autolab_nova_ascii", True))
        # The public fixture provenance says CV, but the file itself declares only
        # the channel names, scan index and measured values, not a technique title.
        self.assertEqual((top["technique"], ds["technique"]), ("voltammetry", "voltammetry"))
        self.assertEqual(ds["acquisition"]["technique_basis"], "potential_current_columns")
        self.assertTrue(ds["acquisition"]["potential_reversal"])
        self.assertIn("无法仅凭往返判断 CV", ds["warnings"][-1])
        self.assertEqual(instruments.summarize(ds)["line_order"], "input")
        self.assertEqual(instruments.to_table(ds)["source_info"]["line_order"], "input")
        block = ds["blocks"][0]
        self.assertEqual(len(block["rows"]), 102)
        xcol, x = column(block, "x")
        ycol, y = column(block, "y")
        self.assertEqual((xcol["name"], xcol["unit"]), ("Potential applied (V)", "V"))
        self.assertEqual((ycol["name"], ycol["quantity"], ycol["unit"]), ("WE(1).Current (A)", "current", "A"))
        self.assertEqual((x[0], y[0]), (0.364837646484375, 8.087158203125e-09))
        self.assertEqual((x[-1], y[-1]), (0.3448486328125, -6.1370849609375e-08))
        self.assertEqual(block["rows"][0][-1], "10 µA")

    def test_lsv_tab(self):
        top, ds = load("autolab_nova_ascii_theher_lsv.txt")
        self.assertEqual(top["format_id"], "autolab_nova_ascii")
        block = ds["blocks"][0]
        self.assertEqual(len(block["rows"]), 185)
        xcol, x = column(block, "x")
        _, y = column(block, "y")
        self.assertEqual(xcol["name"], "WE(1).Potential (V)")
        self.assertEqual((x[0], y[0]), (-0.95123291015625, -0.0002081298828125))
        self.assertEqual((x[-1], y[-1]), (-1.40106201171875, -0.029931640625))

    def test_eis(self):
        top, ds = load("autolab_nova_ascii_fisicoquimica_eis.txt")
        self.assertEqual((top["format_id"], top["technique"]), ("autolab_nova_ascii", "eis"))
        self.assertEqual(ds["technique"], "eis")
        block = ds["blocks"][0]
        self.assertEqual(len(block["rows"]), 50)
        xcol, x = column(block, "x")
        ycol, y = column(block, "y")
        self.assertEqual((xcol["quantity"], xcol["unit"]), ("z_real", "Ω"))
        self.assertEqual((ycol["quantity"], ycol["unit"]), ("minus_z_imag", "Ω"))
        self.assertEqual((x[0], y[0], block["rows"][0][1]), (22.5866603219664, 2.10304756238648, 100000.0))
        self.assertEqual((x[-1], y[-1], block["rows"][-1][1]), (1301.27740334128, 1327.72173179794, 0.1))

    def test_generic_potential_current_csv_not_detected(self):
        raw = b"Potential (V),Current (A),Time (s)\n0.1,1e-6,0\n0.2,2e-6,1\n"
        self.assertNotIn("autolab_nova_ascii", ids("cv.csv", raw))


class MicromeriticsTextTests(unittest.TestCase):
    def test_gemini_report_utf16(self):
        top, ds = load("micromeritics_text_gemini_cheminfo.txt")
        self.assertEqual((top["format_id"], top["supported"]), ("micromeritics_text", True))
        self.assertEqual(ds["technique"], "bet")
        block = ds["blocks"][0]
        self.assertEqual(len(block["rows"]), 29)
        xcol, x = column(block, "x")
        ycol, y = column(block, "y")
        self.assertEqual(xcol["quantity"], "relative_pressure")
        self.assertEqual((ycol["quantity"], ycol["unit"]), ("adsorbed_amount", "mmol/g"))
        self.assertEqual((x[0], y[0], block["rows"][0][1]), (0.004850987, 1.03939, 3.738953))
        self.assertEqual((x[-1], y[-1]), (0.949882695, 10.3795))
        acq = ds["acquisition"]
        self.assertEqual(acq["tabular_saturation_pressure"], {"value": 770.761292, "unit": "mmHg"})
        self.assertEqual(acq["sample"], "gvmh97400")
        self.assertEqual(acq["adsorbate"], "N2")
        self.assertEqual(acq["sample_mass"], {"value": 0.121, "unit": "g"})
        self.assertEqual(acq["reported_bet_surface_area"], {"value": 162.4547, "unit": "m²/g"})
        self.assertEqual(ds["instrument"]["model"], "Gemini VII 2390 V1.03")

    def test_column_export_two_groups(self):
        top, ds = load("micromeritics_text_cheminfo.csv")
        self.assertEqual(top["format_id"], "micromeritics_text")
        self.assertEqual([len(b["rows"]) for b in ds["blocks"]], [68, 8])
        ycol, y = column(ds["blocks"][0], "y")
        _, x = column(ds["blocks"][0], "x")
        self.assertEqual(ycol["unit"], "cm³/g STP")
        self.assertEqual((x[0], y[0]), (4.29539e-05, 4.972917807))
        self.assertEqual((x[-1], y[-1]), (0.991502875, 323.2827177))
        _, x2 = column(ds["blocks"][1], "x")
        self.assertEqual((x2[0], x2[-1]), (0.991502875, 0.222905289))
        self.assertTrue(any("吸附还是脱附" in w for w in ds["warnings"]))

    def test_column_export_tab_decimal_comma(self):
        _, ds = load("micromeritics_text_greenh2.txt")
        block = ds["blocks"][0]
        self.assertEqual(len(block["rows"]), 27)
        self.assertEqual(block["rows"][0], [0.067213998, 47.94326782, 1.410796952])
        self.assertEqual(block["rows"][-1], [0.141295845, 100.7853241, 1.652749849])

    def test_generic_isotherm_csv_not_detected(self):
        raw = b"Relative Pressure,Quantity\n0.1,1.0\n0.2,2.0\n"
        self.assertNotIn("micromeritics_text", ids("iso.csv", raw))
        raw = b"Quantachrome ASiQwin\nRelative Pressure (P/Po),Quantity Adsorbed (cc/g)\n"
        self.assertNotIn("micromeritics_text", ids("asiqwin.txt", raw))


class UvVisTextTests(unittest.TestCase):
    def test_cary300_csv(self):
        top, ds = load("uvvis_text_cary300_rgiessmann.csv")
        self.assertEqual((top["format_id"], top["supported"]), ("uvvis_text", True))
        self.assertEqual(ds["technique"], "uvvis")
        block = ds["blocks"][0]
        self.assertEqual((block["label"], len(block["rows"])), ("air", 130))
        xcol, x = column(block, "x")
        ycol, y = column(block, "y")
        self.assertEqual((xcol["unit"], ycol["quantity"]), ("nm", "absorbance"))
        self.assertEqual((x[0], y[0]), (349.0, 0.01686307974))
        self.assertEqual((x[-1], y[-1]), (220.0, -0.0001150220123))
        self.assertEqual(ds["instrument"]["model"], "Cary 300")
        self.assertEqual(ds["acquisition"]["uv_vis_sbw"], {"value": 2.0, "unit": "nm"})

    def test_cary50_csv(self):
        _, ds = load("uvvis_text_cary50_wrighttools.csv")
        block = ds["blocks"][0]
        _, x = column(block, "x")
        _, y = column(block, "y")
        self.assertEqual(len(x), 141)
        self.assertEqual((x[0], y[0]), (899.9957886, 0.03348613903))
        self.assertEqual((x[-1], y[-1]), (200.0188751, 0.6591586471))
        self.assertEqual(ds["instrument"]["model"], "Cary 50")

    def test_uvprobe_space_and_comma(self):
        for name, count, first, last in (
                ("uvvis_text_uvprobe_taucauto.txt", 551, [250.0, 0.403], [800.0, 0.005]),
                ("uvvis_text_uvprobe_parafac.txt", 711, [190.0, 3.373], [900.0, 0.06])):
            top, ds = load(name)
            self.assertEqual(top["format_id"], "uvvis_text")
            block = ds["blocks"][0]
            self.assertEqual(len(block["rows"]), count)
            self.assertEqual((block["rows"][0], block["rows"][-1]), (first, last))
            self.assertEqual(ds["instrument"]["vendor"], "Shimadzu")

    def test_plain_wavelength_csv_not_detected(self):
        raw = b"Wavelength (nm),Abs\n400,0.1\n401,0.2\n402,0.3\n"
        self.assertNotIn("uvvis_text", ids("spectrum.csv", raw))
        raw = b'"Wavelength nm.","Abs."\n400,0.1\n401,0.2\n'
        self.assertNotIn("uvvis_text", ids("spectrum.txt", raw))


if __name__ == "__main__":
    unittest.main()
