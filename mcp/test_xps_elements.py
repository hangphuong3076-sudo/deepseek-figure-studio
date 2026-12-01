import json
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "mcp" / "py"))

import instruments


SPECS = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "xps_eds" / \
    "specs_sle_16086027_RRGV13_fresh.sle"
THERMO = Path(r"E:\绘图框架\示例数据\仪器原始数据\01_XPS\XPS_ThermoAvantage_C1s-O1s-N1s-全谱.xlsx")
VAMAS_UNCORRECTED = Path(r"E:\绘图框架\示例数据\仪器原始数据\01_XPS\XPS_VAMAS_C1s-N1s-O1s_未荷电校正.vms")
VAMAS_KINETIC = Path(r"E:\绘图框架\示例数据\仪器原始数据\01_XPS\XPS_VAMAS_多区域_动能轴.vms")
PHI = ROOT / "docs" / "optimization" / "instruments" / "fixtures" / "PHI_SnO2_10nm.spe"


def _dataset(labels, rows=None):
    rows = rows or [[0.0, 1.0], [1.0, 2.0]]
    return {
        "technique": "xps", "acquisition": {},
        "blocks": [{
            "id": "block-%d" % i, "label": label,
            "columns": [
                {"name": "Binding Energy (eV)", "quantity": "binding_energy",
                 "unit": "eV", "role": "x"},
                {"name": "Counts", "quantity": "counts", "unit": "counts",
                 "role": "y"},
            ],
            "rows": rows,
        } for i, label in enumerate(labels)]
    }


def _read(path):
    raw = path.read_bytes()
    candidates = instruments.detect(path.name, raw[:65536], len(raw))
    return instruments.read(raw, path.name, format_id=candidates[0]["format_id"])


def _survey_dataset(include_k):
    x = np.arange(0, 1200.01, 0.5)
    y = 12 + 18 / (1 + np.exp(-(x - 500) / 30))

    def peak(center, fwhm, height):
        return height * np.exp(-4 * np.log(2) * ((x - center) / fwhm) ** 2)

    y = y + peak(284.8, 1.6, 800) + peak(532.0, 1.8, 280)
    if include_k:
        y = y + peak(293.0, 1.4, 200) + peak(295.8, 1.4, 100)
        y = y + peak(377.5, 2.0, 95)
    counts = np.random.default_rng(2907).poisson(y).astype(float)
    return {
        "technique": "xps",
        "acquisition": {"source_energy": {"value": 1486.6, "unit": "eV"}},
        "blocks": [{
            "id": "survey", "label": "Survey",
            "columns": [
                {"name": "Binding Energy (eV)", "quantity": "binding_energy",
                 "unit": "eV", "role": "x"},
                {"name": "Counts", "quantity": "counts", "unit": "counts",
                 "role": "y"},
            ],
            "rows": np.column_stack((x, counts)).tolist(),
        }],
    }


class XpsElementDetectionTests(unittest.TestCase):
    def test_region_name_evidence_accepts_elements_and_rejects_plain_words(self):
        labels = [
            "C 1s", "N1s", "n 1s", "S2p 3/2 Scan 1", "Ti2p Region 2", "Au", "O",
            "Su1s", "Survey", "Wide", "Banda de Valencia", "XPS Survey",
        ]
        result = instruments.detect_elements(_dataset(labels))
        self.assertEqual({item["symbol"] for item in result["elements"]},
                         {"C", "N", "S", "Ti", "Au", "O"})
        self.assertTrue(all(item["confidence"] == "region" and item["auto_checked"]
                            for item in result["elements"]))
        self.assertEqual(sum(evidence["kind"] == "region"
                             for item in result["elements"] for evidence in item["evidence"]), 7)

    def test_synthetic_k_survey_requires_confirming_lines(self):
        with_k = instruments.detect_elements(_survey_dataset(True), use_regions=False)
        k = next(item for item in with_k["elements"] if item["symbol"] == "K")
        self.assertEqual(k["confidence"], "high")
        self.assertTrue(k["auto_checked"])
        self.assertEqual({item["line"] for item in k["evidence"]},
                         {"2p3/2", "2p1/2", "2s"})
        self.assertAlmostEqual(with_k["charge_shift_eV"], -0.2, delta=0.25)

        without_k = instruments.detect_elements(_survey_dataset(False), use_regions=False)
        self.assertFalse(any(item["category"] == "metal" and item["auto_checked"]
                             for item in without_k["elements"]))

    def test_measured_region_without_signal_is_not_auto_checked(self):
        rng = np.random.default_rng(11)
        x = np.arange(288.0, 302.0, 0.1)
        for with_signal in (False, True):
            dataset = _survey_dataset(False)
            y = 300 + (900 * np.exp(-4 * np.log(2) * ((x - 293.0) / 1.4) ** 2)
                       if with_signal else np.zeros_like(x))
            dataset["blocks"].append(dict(dataset["blocks"][0], id="k", label="K 2p",
                rows=np.column_stack((x, rng.poisson(y).astype(float))).tolist()))
            k = next(item for item in instruments.detect_elements(dataset)["elements"]
                     if item["symbol"] == "K")
            self.assertEqual(k["auto_checked"], with_signal)
            if not with_signal:
                self.assertIn("未见明显信号", k["notes"][0])

    def test_charge_reference_ignores_stronger_k2p_above_c1s(self):
        dataset = _survey_dataset(True)
        rows = np.asarray(dataset["blocks"][0]["rows"])
        rows[:, 1] += 1200 * np.exp(-4 * np.log(2) * ((rows[:, 0] - 293.0) / 1.4) ** 2)
        dataset["blocks"][0]["rows"] = rows.tolist()
        result = instruments.detect_elements(dataset, use_regions=False)
        self.assertAlmostEqual(result["charge_shift_eV"], 0.0, delta=0.6)

    def test_kinetic_survey_without_source_energy_is_skipped_with_warning(self):
        dataset = _survey_dataset(False)
        dataset["acquisition"] = {}
        dataset["blocks"][0]["columns"][0].update(
            name="Kinetic Energy (eV)", quantity="kinetic_energy")
        result = instruments.detect_elements(dataset, use_regions=False)
        self.assertIsNone(result["survey_block"])
        self.assertTrue(any("缺少 X 射线源能量" in warning
                            for warning in result["warnings"]))

    def test_real_xps_region_sets(self):
        cases = [
            (SPECS, {"C", "O", "Ti", "Al", "F", "Cl"}),
            (THERMO, {"C", "O", "N"}),
            (VAMAS_KINETIC, {"O", "N", "C", "S", "Au"}),
            (VAMAS_UNCORRECTED, {"C", "N", "O"}),
        ]
        for path, expected in cases:
            with self.subTest(sample=path.name):
                if not path.is_file():
                    self.skipTest("missing XPS example: " + str(path))
                result = instruments.detect_elements(_read(path))
                region_symbols = {
                    item["symbol"] for item in result["elements"]
                    if any(evidence["kind"] == "region"
                           for evidence in item["evidence"])
                }
                self.assertEqual(region_symbols, expected)

    def test_survey_only_detection_on_real_samples(self):
        cases = [("SPECS", SPECS), ("Thermo Avantage", THERMO), ("PHI SnO2", PHI),
                 ("VAMAS kinetic", VAMAS_KINETIC)]
        for name, path in cases:
            with self.subTest(sample=name):
                if not path.is_file():
                    self.skipTest("missing XPS example: " + str(path))
                result = instruments.detect_elements(_read(path), use_regions=False)
                by_symbol = {item["symbol"]: item for item in result["elements"]}
                checked = {s for s, item in by_symbol.items() if item["auto_checked"]}
                self.assertLessEqual(len(by_symbol) - len(checked), 8)
                self.assertNotIn("Ta", by_symbol)  # 0–30 eV O 2s/价带峰不作主线证据
                if name == "SPECS":
                    self.assertTrue({"C", "O", "F"} <= checked)
                    self.assertEqual(by_symbol["Ti"]["confidence"], "candidate")
                elif name == "PHI SnO2":
                    self.assertEqual(by_symbol["Sn"]["confidence"], "high")
                    self.assertIn("O", checked)
                elif name == "VAMAS kinetic":
                    self.assertEqual(checked, {"C", "N", "O"})


if __name__ == "__main__":
    unittest.main()
