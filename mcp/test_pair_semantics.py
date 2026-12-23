"""Scientific declarations and source fidelity, including actual instrument headers."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

MCP = Path(__file__).resolve().parent
sys.path.insert(0, str(MCP / "py"))
from pair_data import PairInputError, spectrum
from pair_semantics import check_rate_edit, check_semantics

FIXTURES = MCP / "fixtures" / "instruments"
HER = ["Potential (V vs. RHE)", "Pt/C (mA cm⁻²)", "Ru-NC (mA/cm²)"]
RAMAN = ["Raman shift (cm⁻¹)", "Intensity (a.u.)"]
KINETICS = ["Substrate (mM)", "WT_1", "WT_2", "K142A_1", "K142A_2"]
DSF = ["Temperature (°C)", "WT", "K142A"]


def check(left=HER, right=RAMAN, *, recipe="her_raman", headers=(), **kwargs):
    return check_semantics(
        recipe, {"columns": left}, {"columns": right}, {}, {"headers": headers}, **kwargs
    )


class PairSemanticsTests(unittest.TestCase):
    def rejection(self, code, *args, **kwargs):
        with self.assertRaises(PairInputError) as caught:
            check(*args, **kwargs)
        err = caught.exception.response
        self.assertEqual(err["error_code"], code)
        self.assertEqual(err["status"], "needs_input")
        self.assertFalse(err["retry_unchanged"])
        self.assertIn(
            err["field"],
            ["x_label", "y_label", "left_path", "right_path", "right_x_label", "right_y_label"],
        )
        self.assertTrue(err["header"])
        self.assertTrue(err["expected"])
        self.assertTrue(err["next_action"])
        json.dumps(err, allow_nan=False)
        return err

    @unittest.skipUnless(FIXTURES.is_dir(), "本地 ZIP 未附带仪器原始测试文件")
    def test_real_header_autolab_current_and_potential_order(self):
        header = (
            (FIXTURES / "autolab_nova_ascii_theher_lsv.txt")
            .read_text(encoding="utf-8-sig")
            .splitlines()[0]
            .split("\t")
        )
        self.assertEqual(len(header), 2)
        self.rejection("PAIR_AXIS_CONFLICT", header)
        err = self.rejection("PAIR_UNIT_CONFLICT", header[::-1])
        self.assertEqual(err["header"], header[0])

    @unittest.skipUnless(FIXTURES.is_dir(), "本地 ZIP 未附带仪器原始测试文件")
    def test_real_header_chi_current_is_not_current_density(self):
        source = (FIXTURES / "chi_cv_ecat_mit.txt").read_text(encoding="utf-8-sig")
        header = next(s for s in source.splitlines() if s.startswith("Potential/V"))
        self.rejection("PAIR_UNIT_CONFLICT", [s.strip() for s in header.split(",")])

    @unittest.skipUnless(FIXTURES.is_dir(), "本地 ZIP 未附带仪器原始测试文件")
    def test_real_header_ir_has_inverse_cm_but_is_not_raman(self):
        source = (FIXTURES / "jcamp_lancashire.jdx").read_text(encoding="utf-8-sig")
        lines = [
            s for s in source.splitlines() if s.startswith(("##DATA TYPE", "##XUNITS", "##YUNITS"))
        ][:4]
        self.rejection("PAIR_SIGNAL_CONFLICT", headers=lines)

    def test_typography_and_excitation_metadata(self):
        for unit in ("mA cm⁻²", "mA/cm^2", "mA·cm−2"):
            for shift in ("cm⁻¹", "cm^-1", "1/cm"):
                with self.subTest(unit=unit, shift=shift):
                    result = check(
                        ["E/V vs RHE", f"Pt/C ({unit})"],
                        [f"Shift ({shift})", "Intensity"],
                        headers=[
                            "# Laser wavelength: 532 nm",
                            "# Excitation 633 nm",
                            "# Wavelength: 532 nm",
                            "# 激发波长 488 nm",
                            "# Accumulations: 3",
                        ],
                    )
                    self.assertEqual(result["warnings"], [])
                    self.assertTrue(result["evidence"])
                    json.dumps(result, allow_nan=False)

    def test_edited_raman_axes(self):
        self.rejection("PAIR_UNIT_CONFLICT", right_labels=("Wavelength (nm)", "Counts"))
        self.rejection("PAIR_AXIS_CONFLICT", right_labels=("Intensity", "Raman shift (cm⁻¹)"))
        self.rejection(
            "PAIR_SIGNAL_CONFLICT", right_labels=("Shift / cm⁻¹", "Normalized intensity")
        )
        check(right_labels=("Raman shift / cm⁻¹", "Intensity (a.u.)"))
        check(right_labels=(None, "Intensity / counts"))

    def test_edited_dsf_axes(self):
        for label in ("Temp / K", "T (°F)", "Temperature ℉", "温度（开尔文）", "Temperature (mV)"):
            with self.subTest(label=label):
                err = self.rejection(
                    "PAIR_UNIT_CONFLICT",
                    KINETICS,
                    DSF,
                    recipe="kinetics_dsf",
                    right_labels=(label, "RFU"),
                )
                self.assertEqual(err["field"], "right_x_label")
        for label in ("-dF/dT", "Normalized RFU", "d(RFU) / dT"):
            self.rejection(
                "PAIR_SIGNAL_CONFLICT",
                KINETICS,
                DSF,
                recipe="kinetics_dsf",
                right_labels=("Temperature (°C)", label),
            )
        self.rejection(
            "PAIR_AXIS_CONFLICT",
            KINETICS,
            DSF,
            recipe="kinetics_dsf",
            right_labels=("T (°C)", "Temperature (°C)"),
        )
        check(KINETICS, DSF, recipe="kinetics_dsf", right_labels=("温度 (℃)", "荧光 (a.u.)"))

    def test_preserve_nonprocessing_notes(self):
        result = check(
            headers=[
                "# Normalization: Off",
                "# 激光波长 532 nm",
                "# Wavelength (nm): 532",
                "# baseline correction: false",
            ]
        )
        self.assertFalse(result["warnings"])
        check(KINETICS, ["T (°C)", "non-normalized RFU 1", "未归一化荧光"], recipe="kinetics_dsf")

    def test_spectrum_column_header_and_acquisition_parameter(self):
        for label in [
            "Wavelength (nm)\tIntensity",
            "# X axis: Wavelength [nm]",
            "# Shift (nm) Intensity",
            "# XUnits=nm",
        ]:
            with self.subTest(label=label):
                table, headers = spectrum(
                    ("# Laser: 532 nm\n" + label + "\n1320 10\n1440 2").encode()
                )
                self.rejection("PAIR_UNIT_CONFLICT", HER, table["columns"], headers=headers)

    def test_potential_reference_and_axis_overrides(self):
        for label in ["E / mV", "Potential_mV", "电位（毫伏）", "Potential (µV)"]:
            self.rejection("PAIR_UNIT_CONFLICT", [label, "A", "B"])
        self.rejection("PAIR_UNIT_CONFLICT", x_label="Potential (mV vs RHE)")
        self.rejection("PAIR_UNIT_CONFLICT", y_label="Current (mA)")
        self.rejection("PAIR_AXIS_CONFLICT", x_label="Potential (V vs SCE)")
        self.rejection(
            "PAIR_AXIS_CONFLICT", KINETICS, DSF, recipe="kinetics_dsf", x_label="Substrate (µM)"
        )
        self.assertTrue(check(["Potential (V vs Ag/AgCl)", "A", "B"])["warnings"])
        check(KINETICS, DSF, recipe="kinetics_dsf", x_label="Substrate (mmol/L)")

    def test_inverse_litre_notation_preserves_concentration_scale(self):
        for source, equivalent, wrong in (
            ("mM", "mmol L⁻¹", "µmol L⁻¹"),
            ("mmol·L⁻¹", "mM", "M"),
            ("µmol L^-1", "μmol/l", "nmol/L"),
            ("mg mL⁻¹", "mg/mL", "mg/L"),
            ("mM", "µmol/mL", "µg/dL"),
            ("mM", "mmol/L", "mM/min"),
            ("mg/dL", "mg dL⁻¹", "mg/L"),
            ("g/L", "mg/mL", "mg/dL"),
            ("fmol/L", "fM", "pmol L−1"),
        ):
            with self.subTest(source=source):
                columns = [f"Substrate ({source})", *KINETICS[1:]]
                args = dict(recipe="kinetics_dsf", y_label="Rate (a.u.)")
                result = check(columns, DSF, x_label=f"[S] ({equivalent})", **args)
                self.assertFalse(any("横轴" in w or "浓度" in w for w in result["warnings"]))
                error = self.rejection(
                    "PAIR_AXIS_CONFLICT", columns, DSF, x_label=f"[S] ({wrong})", **args
                )
                self.assertEqual(error["field"], "x_label")
                self.assertIn(source, error["expected"])
        # Millimetres must never be recorded as millimolar.
        result = check(["x (mm)", *KINETICS[1:]], DSF, recipe="kinetics_dsf")
        self.assertTrue(any("未识别" in w for w in result["warnings"]))

    def test_rate_label_changes_preserve_the_declared_scale_and_time(self):
        for source, equivalent, wrong in (
            ("mM/s", "mmol·L⁻¹·s⁻¹", "µM/s"),
            ("mM/s", "µmol/mL/s", "mM/min"),
            ("μM/min", "umol L^-1 min^-1", "µmol/min"),
            ("mg/mL/h", "g/L/hr", "mg/L/h"),
            ("µg/dL/s", "μg dL⁻¹ s⁻¹", "mM/s"),
            ("nmol per minute", "nmol/min", "nmol/hour"),
            ("a.u.", "arbitrary units", "mM/s"),
            ("a.u./s", "a.u. s⁻¹", "a.u./min"),
        ):
            with self.subTest(source=source, equivalent=equivalent):
                original = f"Initial rate ({source})"
                self.assertIsNone(check_rate_edit(original, f"初始速率 ({equivalent})"))
                with self.assertRaises(PairInputError) as caught:
                    check_rate_edit(original, f"Rate ({wrong})")
                error = caught.exception.response
                self.assertEqual(error["error_code"], "PAIR_UNIT_CONFLICT")
                self.assertEqual(error["field"], "y_label")
                self.assertEqual(error["next_action"], "review_units")
                self.assertFalse(error["retry_unchanged"])
                self.assertIn(original, error["expected"])
        for label in ("Initial rate", "Rate (custom)", "nmol/minute/s", None):
            self.assertIn("核对", check_rate_edit("Rate (mM/s)", label))
            self.assertIsNone(check_rate_edit(label, label))

    def test_laser_does_not_hide_processing_flags(self):
        for line in (
            "# Laser: 633 nm, Normalization: on",
            "# Laser: 532,5 nm\tBaseline correction: yes",
            "# Laser: 633 nm  Normalization: on",
            "# Baseline correction: yes  激光 532 nm",
            "# Excitation 532 nm Derivative=1",
            "# 激光 532 nm 标准化：开",
            "# 导数：是 激发 633 nm",
            "# 基线校正：是，激光 532 nm",
            "# Baseline subtraction=1",
            "# Normalization: normalized",
            "# Normalization: 0.5",
            "# Laser: 633 nm, Normalization: 0,5",
        ):
            with self.subTest(line=line):
                error = self.rejection("PAIR_SIGNAL_CONFLICT", headers=[line])
                self.assertEqual(error["next_action"], "review_signal")
        for prefix in ("# ", "# Laser: 633 nm; ", "# Laser: 633 nm, "):
            self.rejection("PAIR_UNIT_CONFLICT", headers=[prefix + "XUnits\tnm"])
        result = check(headers=[
            "# Laser: 633 nm, Normalization: off, Baseline correction: no",
            "# Excitation: 532,5 nm\tDerivative: 0",
            "# 激光 532 nm，基线校正：否",
            "# 激光 532 nm  标准化：关  求导：否",
            "# Laser: 532 nm  Normalization: off  Derivative: disabled",
            "# Baseline correction: false  Excitation 532 nm",
        ])
        self.assertFalse(result["warnings"])

    def test_aggregation_and_signal_processing(self):
        for label in ["WT_SD_1", "K142A_SEM", "WT_Mean", "WT 标准差", "WT_StdDev_1"]:
            self.rejection(
                "PAIR_SUMMARY_COLUMNS", ["x", label, "WT_2"], DSF, recipe="kinetics_dsf"
            )
        for label in [
            "-dF/dT",
            "d(RFU)/dT",
            "dF / dT",
            "归一化荧光",
            "WT_normalized",
            "Derivative",
        ]:
            self.rejection(
                "PAIR_SIGNAL_CONFLICT", KINETICS, [DSF[0], label, "K142A"], recipe="kinetics_dsf"
            )
        for header in [
            "Intensity normalized",
            "Baseline-corrected intensity",
            "Transmittance (%)",
        ]:
            self.rejection("PAIR_SIGNAL_CONFLICT", HER, [RAMAN[0], header])

    def test_multiple_conflicts_returned_together(self):
        err = self.rejection(
            "PAIR_UNIT_CONFLICT", ["E(mV)", "Current (A)"], ["Shift (nm)", "Intensity"]
        )
        self.assertEqual(len(err["conflicts"]), 3)
        self.assertEqual({c["field"] for c in err["conflicts"]}, {"left_path", "right_path"})
        for label in ["Temperature (Kelvin)", "T_K", "T (°F)", "华氏温度", "Temp. / ℉"]:
            self.rejection(
                "PAIR_UNIT_CONFLICT", KINETICS, [label, "WT", "K142A"], recipe="kinetics_dsf"
            )
        check(KINETICS, DSF, recipe="kinetics_dsf")

    def test_no_change_or_heuristic_for_ambiguous_headers(self):
        left = dict(columns=["E", "A", "B"], rows=[[0, 1000, 2]])
        right = dict(columns=["shift", "intensity"], rows=[[450, 300]])
        before = copy.deepcopy([left, right])
        first = check_semantics("her_raman", left, right, {}, {"headers": ["# Laser: 532 nm"]})
        self.assertEqual(first["status"], "needs_review")
        self.assertIn("原始强度", str(first["warnings"]))
        self.assertNotIn("拉曼信号", {item["role"] for item in first["evidence"]})
        self.assertEqual(before, [left, right])
        right["rows"] = [[1348, 980], [1588, 1110]]
        self.assertEqual(first, check_semantics("her_raman", left, right, {}, {}))


class EditedAxisTests(unittest.TestCase):
    """The preview, check and export paths must agree about displayed units."""

    @classmethod
    def setUpClass(cls):
        import server
        from pair_data import preview_pair
        with patch.object(sys, "path", [str(MCP.parent / "scripts"), *sys.path]):
            from pair_samples import sample

        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        sample(cls.root)

        def upload(name):
            return dict(name=name, text=(cls.root / name).read_text(encoding="utf8"))

        cls.inputs = dict(recipe="kinetics_dsf", left=upload("kinetics.csv"), right=upload("dsf.csv"))
        cls.base = preview_pair(server, dict(cls.inputs, reference_group="WT", y_label="Rate (mM/s)"))

    def setUp(self):
        self.doc = copy.deepcopy(self.base["doc"])
        self.axes = {el["id"]: el["chart"]["axes"] for el in self.doc["elements"]
                     if el.get("type") == "chart"}

    def test_mass_unit_relabel_stops_before_writing_files(self):
        import server
        from pair_data import preview_pair

        self.axes["plot-a"]["xLabel"] = "Substrate (µg/dL)"
        check = server.tool_figure_check(dict(doc=self.doc))
        self.assertFalse(check["ok"])
        self.assertIn("PAIR_AXIS_CONFLICT", [w["code"] for w in check["warnings"]])
        with self.assertRaisesRegex(PairInputError, "浓度单位"):
            preview_pair(server, dict(self.inputs, previous_doc=self.doc))
        single, bundle = self.root / "wrong.svg", self.root / "blocked"
        with self.assertRaisesRegex(server.ToolError, "浓度单位"):
            server.tool_figure_export(dict(doc=self.doc, format="svg", out_path=str(single)))
        with self.assertRaisesRegex(server.ToolError, "浓度单位"):
            server.tool_figure_export_bundle(dict(doc=self.doc, output_directory=str(bundle)))
        self.assertFalse(single.exists() or bundle.exists())

    def test_missing_units_reach_check_preview_single_and_bundle(self):
        import server
        from pair_data import preview_pair

        self.axes["plot-a"]["xLabel"] = "Substrate"
        self.axes["plot-b"]["xLabel"] = "Temperature"
        before = copy.deepcopy(self.doc)
        check = server.tool_figure_check(dict(doc=self.doc))
        report = check["annotations"]
        self.assertEqual(report["status"], "needs_review")
        issues = report["issues"]
        self.assertEqual([(i["element_id"], i["field"], i["actual"]) for i in issues], [
            ("plot-a", "x_label", "Substrate"), ("plot-b", "right_x_label", "Temperature")])
        self.assertTrue(all(i["original"] and i["code"] == "PAIR_AXIS_REVIEW"
                            and not i["blocking"] for i in issues))
        self.assertEqual([i["code"] for i in check["warnings"]].count("PAIR_AXIS_REVIEW"), 2)
        refresh = preview_pair(server, dict(self.inputs, previous_doc=self.doc))
        self.assertEqual(refresh["metrics"], self.base["metrics"])
        for item in issues:
            self.assertIn(item["message"], refresh["warnings"])
        single = server.tool_figure_export(dict(
            doc=self.doc, format="svg", out_path=str(self.root / "review.svg")))
        self.assertEqual(single["annotations"], report)
        bundle = server.tool_figure_export_bundle(dict(
            doc=self.doc, output_directory=str(self.root / "review"),
            input_source=str(self.root / "kinetics.csv"), output_contract={"formats": ["svg"]}))
        for key in ("result_path", "manifest_path"):
            saved = json.loads(Path(bundle[key]).read_bytes())
            annotation = next(c for c in saved["checks"] if c["name"] == "pair_annotations")
            self.assertEqual(annotation["status"], "needs_review")
            self.assertEqual(annotation["issues"], issues)
        self.assertEqual(before, self.doc)

    def test_missing_label_equivalent_units_and_multiple_warnings(self):
        from pair_review import inspect_pair_labels

        self.axes["plot-a"]["xLabel"] = "Substrate (mmol L⁻¹)"
        self.axes["plot-b"]["xLabel"] = "温度（℃）"
        self.assertEqual(inspect_pair_labels(self.doc)["status"], "pass")
        del self.axes["plot-b"]["xLabel"]
        self.axes["plot-a"]["yLabel"] = "Initial rate"
        issues = inspect_pair_labels(self.doc)["issues"]
        self.assertEqual({i["code"] for i in issues}, {"PAIR_AXIS_REVIEW", "PAIR_RATE_REVIEW"})
        self.assertEqual({i["field"] for i in issues}, {"right_x_label", "y_label"})

    def test_workbench_save_and_download_have_the_same_unit_guard(self):
        import viewer

        handler = object.__new__(viewer.ViewerHandler)
        handler.client_address = ("127.0.0.1", 0)
        request = dict(doc=self.doc, format="svg")
        with patch.object(viewer.FIGPATHS, "data_dir", return_value=self.root), \
                patch.object(handler, "_send_json") as send, \
                patch.object(handler, "_send_bytes") as download:
            self.axes["plot-a"]["xLabel"] = "Substrate (µg/dL)"
            for to_dir in (True, False):
                with self.assertRaisesRegex(PairInputError, "浓度单位"):
                    handler._export_common(request, to_dir)
            self.assertFalse(send.called or download.called)
            self.axes["plot-a"]["xLabel"] = "Substrate (mmol/L)"
            self.axes["plot-b"]["xLabel"] = "Temperature"
            handler._export_common(request, True)
            response = send.call_args.args[0]
            self.assertEqual(response["review_count"], 1)
            self.assertEqual(response["annotations"]["issues"][0]["field"], "right_x_label")
            handler._export_common(request, False)
            self.assertEqual(download.call_args.kwargs["review_count"], 1)


if __name__ == "__main__":
    unittest.main()
