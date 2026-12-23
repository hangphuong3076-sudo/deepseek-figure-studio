"""Scientific labels must agree with the bound data even after a cosmetic edit."""

import copy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

MCP = Path(__file__).resolve().parent
sys.path.insert(0, str(MCP / "py"))
from pair_data import PairInputError, preview_pair
from pair_semantics import check_rate_edit, check_semantics


def dsf(x="Substrate (mM)", t="Temperature (°C)", **labels):
    return check_semantics(
        "kinetics_dsf",
        {"columns": [x, "WT_1", "WT_2"]},
        {"columns": [t, "WT RFU", "Mutant RFU"]},
        {}, {}, y_label="Initial rate (mM/s)", **labels,
    )


# Synthetic declarations with an independently specified outcome. The same
# corpus can be evaluated in a separate process against an older installation.
# For concentrations the bound data are in mM, and for rates in mM/s.
LABEL_CASES = {
    "concentration": {
        "accept": ("底物浓度 (mM)", "[S] / 10⁻³ M", "[S] (M / 10³)", "[S] (μM × 1000)"),
        "block": ("[S] (mM × 1000)", "浓度 (μM / 10³)", "浓度 (M × 10⁻⁶)", "[S] (mg/mL)"),
        "review": ("[S] (custom)", "[S] (mM × 2.5)"),
    },
    "rate": {
        "accept": ("初速 (mM/秒)", "v₀ (μM/ms)", "Rate (M / 10³ / s)", "Rate (mmol·L⁻¹·s⁻¹)"),
        "block": ("Rate (mM/ms)", "初速 (mM/分钟)", "Rate (μM / 10³ / s)", "Rate (mM/s × 1000)"),
        "review": ("Rate (mM/s/min)", "速率 (自定义)"),
    },
    "potential": {
        "accept": ("电位 (V vs RHE)", "E / V vs RHE, scan rate 5 mV/s", "E (10³ mV vs RHE)"),
        "block": ("E (mV vs RHE)", "E (V/s vs RHE)", "电位 (10⁻³ V vs RHE)", "E (V vs Ag/AgCl)"),
        "review": ("E vs RHE",),
    },
    "density": {
        "accept": ("电流密度 (mA/cm²)", "j (10⁻³ A cm⁻²)", "j (10³ μA/cm²)"),
        "block": ("j (10³ mA/cm²)", "j (mA/cm²/s)", "电流 (mA)", "j (A/cm²)"),
        "review": ("j",),
    },
    "shift": {
        "accept": ("位移 (cm⁻¹)", "Raman shift (cm⁻¹), excitation 532 nm", "拉曼位移 (1/cm)，激光 633 nm"),
        "block": ("Raman shift (nm)", "Wavenumber (m⁻¹)", "位移 (cm⁻¹/s)", "位移 (10³ cm⁻¹)"),
        "review": ("Raman shift",),
    },
    "intensity": {
        "accept": ("强度 (a.u.)", "Counts, excitation 532 nm", "Intensity (counts) at 25 °C"),
        "block": ("Counts/s", "Normalized intensity", "强度 (10³ counts)", "强度 (nm), laser 532 nm"),
        "review": ("信号",),
    },
    "temperature": {
        "accept": ("温度 (℃)", "T (°C) at 1 °C/min", "温度 (℃)，升温速率 2 ℃/分钟"),
        "block": ("温度 (℃/毫秒)", "Temperature (°C/ms)", "T / K", "Temperature (°C/min)"),
        "review": ("Temperature",),
    },
    "fluorescence": {
        "accept": ("原始荧光 (a.u.)", "RFU at 25 °C", "荧光 (RFU), 激发波长 488 nm"),
        "block": ("RFU/ms", "浓度 (mM)", "dF/dT", "Fluorescence (°C) at 25 °C"),
        "review": ("Signal",),
    },
}


def classify(axis, label):
    try:
        if axis == "rate":
            return "review" if check_rate_edit("Rate (mM/s)", label) else "accept"
        if axis in ("temperature", "fluorescence", "concentration"):
            result = (dsf(x_label=label) if axis == "concentration" else
                      dsf(right_labels=(label, "RFU") if axis == "temperature" else ("T (℃)", label)))
        else:
            result = check_semantics(
                "her_raman", {"columns": ["Potential (V vs RHE)", "Pt (mA/cm²)"]},
                {"columns": ["Raman shift (cm⁻¹)", "Intensity"]}, {}, {},
                x_label=label if axis == "potential" else None,
                y_label=label if axis == "density" else None,
                right_labels=(label if axis == "shift" else "Raman shift (cm⁻¹)",
                              label if axis == "intensity" else "Intensity (a.u.)"),
            )
        return "review" if result["warnings"] else "accept"
    except PairInputError:
        return "block"


class InstrumentLabelTests(unittest.TestCase):
    def test_declarations(self):
        for axis, groups in LABEL_CASES.items():
            for expected, labels in groups.items():
                for label in labels:
                    with self.subTest(axis=axis, label=label):
                        self.assertEqual(classify(axis, label), expected)

    def test_conditions_cannot_hide_unit_conflicts(self):
        self.assertEqual(classify("potential", "E (V vs RHE), v = 5 mV/s"), "review")
        self.assertEqual(classify("potential", "E (V vs RHE, mV)"), "block")
        self.assertEqual(classify("density", "j (mA cm⁻²), scan rate 1 mV/s"), "accept")
        self.assertEqual(classify("density", "j (A cm⁻² × 0.001)"), "accept")
        self.assertEqual(classify("density", "j (1000 × μA/cm²)"), "accept")
        for column in ("Raman shift (10³ cm⁻¹)", "位移 (m⁻¹)", "Shift (cm⁻¹/s)"):
            with self.subTest(column=column), self.assertRaises(PairInputError):
                check_semantics("her_raman", {"columns": ["E (V vs RHE)", "j (mA/cm²)"]},
                                {"columns": [column, "Intensity"]}, {}, {})


class AxisDimensionTests(unittest.TestCase):
    def test_fixed_unit_coefficients_do_not_rescale_data(self):
        for axis, label in (
            ("potential", "E [10 V vs RHE]"), ("potential", "E / 100 mV vs RHE"),
            ("shift", "Raman shift (10 cm⁻¹)"), ("temperature", "T (10 ℃)"),
            ("intensity", "Intensity (10 a.u.)"), ("fluorescence", "Signal / 10 RFU"),
        ):
            with self.subTest(axis=axis, label=label):
                self.assertEqual(classify(axis, label), "block")
        self.assertEqual(classify("potential", "E [1000 mV vs RHE], scan rate 5 mV/s"), "accept")
        self.assertEqual(classify("potential", "E [1000 mV]"), "review")
        self.assertEqual(classify("fluorescence", "WT 2 RFU at 25 ℃"), "accept")

    def test_signal_columns_distinguish_sample_ids_from_unit_factors(self):
        for recipe, left, first, good, bad in (
            ("kinetics_dsf", ["S (mM)", "WT"], "T (°C)", "WT 2 RFU", "WT (10 RFU)"),
            ("her_raman", ["E (V vs RHE)", "j (mA/cm²)"], "Shift (cm⁻¹)", "Intensity (counts)",
             "Intensity (10 counts)"),
        ):
            with self.subTest(recipe=recipe):
                check_semantics(recipe, {"columns": left}, {"columns": [first, good]}, {}, {})
                with self.assertRaises(PairInputError):
                    check_semantics(recipe, {"columns": left}, {"columns": [first, bad]}, {}, {})

    def test_qualified_units_include_coefficients_and_every_factor(self):
        for axis, labels in {
            "concentration": ("[S] (10 mol/m³)", "[S] / 10 mM", "[S] (mol/m³/kg)", "[S] (mM μg⁻¹)"),
            "rate": ("v (mM·s⁻¹·s⁻¹)", "v (mM/s/s)", "v (mM/s/mg)", "v (10 mol/m³/s)"),
            "density": ("j (10 A/m²/kg)", "j (mA/cm²/g)", "j (10 A/m² mg⁻¹)",
                        "j / 0.1 mA cm⁻²", "j (mA/cm², mA/cm³)"),
            "temperature": ("T (°C·s)", "T (°C·s²)"),
            "potential": ("E (V·s vs RHE)",),
            "fluorescence": ("RFU/mg", "RFU·s"),
        }.items():
            for label in labels:
                with self.subTest(axis=axis, label=label):
                    self.assertEqual(classify(axis, label), "block")
        for axis, label in (
            ("concentration", "[S] (0.0010 M)"),
            ("density", "j / 10 A m⁻²"),
            ("rate", "v (0.001 M/s)"),
            ("rate", "v (mol/m³ s⁻¹ at 25 °C)"),
        ):
            with self.subTest(axis=axis, label=label):
                self.assertEqual(classify(axis, label), "accept")
        for axis, label in (
            ("concentration", "[S] (mM/custom)"), ("rate", "v (mM/s/cell)"),
            ("density", "j (10 A/m²/sample)"), ("rate", "v (mM/s, μM/s)"),
        ):
            with self.subTest(axis=axis, label=label):
                self.assertEqual(classify(axis, label), "review")

    def test_mass_normalisation_in_source_cannot_be_dropped(self):
        for unit in ("10 A/m²/kg", "10 A m⁻² mg⁻¹", "mA/cm²/g"):
            with self.subTest(unit=unit), self.assertRaises(PairInputError) as raised:
                check_semantics("her_raman", {"columns": ["E (V vs RHE)", f"Pt/C ({unit})"]},
                                {"columns": ["Shift (cm⁻¹)", "Intensity"]}, {}, {})
            self.assertEqual(raised.exception.response["field"], "left_path")
            self.assertEqual(raised.exception.response["error_code"], "PAIR_UNIT_CONFLICT")
        with self.assertRaises(PairInputError):
            dsf("[S] (10 mol/m³)", x_label="Substrate (mM)")
        self.assertFalse(dsf("[S] (10 mol/m³)", x_label="Substrate (10 mM)")["warnings"])
        self.assertIsNone(check_rate_edit("v (mM/s/kg)", "v (μM/s/g)"))

    def test_equivalent_volume_and_area_declarations(self):
        for label in ("mol/m³", "mmol dm⁻³", "μmol/cm³", "nmol mm^{-3}", "mmol L^{-1}"):
            with self.subTest(label=label):
                self.assertEqual(classify("concentration", label), "accept")
                self.assertEqual(classify("rate", f"v ({label} s⁻¹)"), "accept")
                self.assertFalse(dsf(f"[S] ({label})", x_label="[S] (mM)")["warnings"])
        for label in ("mA cm^{-2}", "0.001 A/cm²", "10 A m⁻²", "μA/mm² × 10", "A/mm² × 10⁻⁵"):
            with self.subTest(label=label):
                self.assertEqual(classify("density", f"j ({label})"), "accept")
                result = check_semantics(
                    "her_raman", {"columns": ["E (V vs RHE)", f"S-2 ({label})"]},
                    {"columns": ["Shift / cm^{-1}", "Intensity"]}, {}, {},
                )
                self.assertEqual(result["warnings"], [])

    def test_wrong_area_or_concentration_basis_does_not_pass(self):
        for label in ("mmol kg⁻¹", "mol/L", "mmol L⁻²", "mmol m⁻³", "mol/cm³"):
            with self.subTest(label=label):
                self.assertEqual(classify("concentration", label), "block")
                with self.assertRaises(PairInputError):
                    dsf(f"[S] ({label})", x_label="[S] (mM)")
        for label in ("mA/mm²", "mA m⁻²", "mA/cm², A/m²", "mA/cm³"):
            with self.subTest(label=label):
                self.assertEqual(classify("density", label), "block")
        self.assertEqual(classify("shift", "Shift (mm⁻¹)"), "block")
        self.assertEqual(classify("potential", "E [10³ mV]"), "review")  # missing RHE
        self.assertEqual(classify("potential", "E [10³ mV vs RHE]"), "accept")

    def test_time_power_changes_are_not_cosmetic(self):
        for axis, label in (
            ("rate", "v (mM s⁻²)"), ("rate", "v (mM/s²)"), ("rate", "v (mM·s)"),
            ("temperature", "温度 (℃ min⁻²)"), ("fluorescence", "Signal (RFU s⁻²)"),
            ("density", "j (mA cm⁻² s⁻²)"), ("shift", "Δν (cm⁻¹ s^{-2})"),
            ("potential", "电位 (V·s⁻²)"),
        ):
            with self.subTest(axis=axis, label=label):
                self.assertEqual(classify(axis, label), "block")
        self.assertEqual(classify("rate", "v₀ (μM·ms^{-1})"), "accept")
        self.assertEqual(classify("rate", "Rate (mM/s 10 °C)"), "accept")
        self.assertEqual(classify("concentration", "S-2 (mM)"), "accept")

    def test_celsius_is_not_a_heating_rate(self):
        for unit in ("°C/min", "℃·min⁻¹", "°C h^-1", "deg C per second", "°C/分钟"):
            label = f"Temperature ({unit})"
            with self.subTest(unit=unit):
                for options in (dict(t=label), dict(right_labels=(label, "RFU"))):
                    with self.assertRaises(PairInputError) as raised:
                        dsf(**options)
                    self.assertEqual(raised.exception.response["error_code"], "PAIR_UNIT_CONFLICT")
        for label in ("Temperature (°C)", "温度（℃）", "T / deg C"):
            self.assertEqual(dsf(right_labels=(label, "RFU"))["warnings"], [])
        labels = ("T (℃) at 1 ℃/min", "Fluorescence (a.u.) at 5 mM")
        self.assertEqual(dsf(t=labels[0], right_labels=labels)["warnings"], [])
        with self.assertRaises(PairInputError):
            dsf(x="Substrate (mM/min)")

    def test_compare_scale_with_unit_prefixes_and_inverse_volume(self):
        for source, equivalent, conflict in (
            ("mM", "10⁻³ M", "×10⁻³ mM"),
            ("mM", "10³ μmol·L⁻¹", "10^3 mmol/L"),
            ("10^-3 M", "µmol/mL", "M"),
            ("µM", "10^{−3} mM", "10^{−3} M"),
            ("mg/L", "1e-3 g/L", "g/L × 10⁻²"),
        ):
            with self.subTest(source=source, equivalent=equivalent):
                original = f"Substrate ({source})"
                self.assertEqual(dsf(original, x_label=f"[S] ({equivalent})")["warnings"], [])
                self.assertIsNone(check_rate_edit(f"Rate ({source}/s)", f"初速 ({equivalent}/s)"))
                with self.assertRaises(PairInputError):
                    dsf(original, x_label=f"Substrate ({conflict})")
                with self.assertRaises(PairInputError):
                    check_rate_edit(f"Rate ({source}/s)", f"初速 ({conflict}/s)")

    def test_fluorescence_cannot_be_relabelled_as_another_quantity(self):
        for label in ("Concentration (mM)", "浓度 (mg/L)", "mol L⁻¹", "RFU/s", "10³ RFU"):
            with self.subTest(label=label), self.assertRaises(PairInputError):
                dsf(right_labels=("T / ℃", label))
        for label in ("荧光 (a.u.)", "Raw fluorescence", "RFU", "Counts"):
            self.assertEqual(dsf(right_labels=("温度 (℃)", label))["warnings"], [])
        review = dsf(right_labels=("温度 (℃)", "custom signal"))
        self.assertEqual(review["status"], "needs_review")
        self.assertEqual(review["axis_warnings"][0]["field"], "right_y_label")


class AxisLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import server
        with patch.object(sys, "path", [str(MCP.parent / "scripts"), *sys.path]):
            from pair_samples import sample

        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        sample(cls.root)

        def upload(name):
            return dict(name=name, text=(cls.root / name).read_text(encoding="utf8"))

        cls.inputs = dict(recipe="kinetics_dsf", left=upload("kinetics.csv"), right=upload("dsf.csv"))
        cls.base = preview_pair(server, dict(cls.inputs, reference_group="WT",
                                             y_label="Initial rate (mM/s)"))

    def test_block_known_conflicts_before_refresh_single_or_bundle_writes(self):
        import server
        for panel, key, label, field, code in (
            ("plot-b", "xLabel", "Temperature (°C/min)", "right_x_label", "PAIR_UNIT_CONFLICT"),
            ("plot-b", "yLabel", "Concentration (mM)", "right_y_label", "PAIR_AXIS_CONFLICT"),
            ("plot-a", "xLabel", "Substrate (×10⁻³ mM)", "x_label", "PAIR_AXIS_CONFLICT"),
            ("plot-a", "yLabel", "Rate (10³ mM/s)", "y_label", "PAIR_UNIT_CONFLICT"),
            ("plot-a", "yLabel", "Rate (mM s⁻²)", "y_label", "PAIR_UNIT_CONFLICT"),
            ("plot-a", "yLabel", "Rate (mM·s⁻¹·s⁻¹)", "y_label", "PAIR_UNIT_CONFLICT"),
            ("plot-a", "xLabel", "[S] (10 mol/m³)", "x_label", "PAIR_AXIS_CONFLICT"),
            ("plot-b", "yLabel", "Signal (RFU s⁻²)", "right_y_label", "PAIR_AXIS_CONFLICT"),
        ):
            with self.subTest(label=label):
                op = dict(op="set_chart_properties", targets=[panel], properties={"axes": {key: label}})
                result = server.tool_figure_apply_edits(dict(doc=copy.deepcopy(self.base["doc"]), ops=[op]))
                self.assertEqual(result["applied"], 1)
                doc = result["doc"]
                checked = server.tool_figure_check(dict(doc=doc))
                self.assertFalse(checked["ok"])
                self.assertIn(code, [w["code"] for w in checked["warnings"]])
                with self.assertRaises(PairInputError) as raised:
                    preview_pair(server, dict(self.inputs, previous_doc=doc))
                error = raised.exception.response
                self.assertEqual((error["field"], error["header"]), (field, label))
                self.assertEqual(error["status"], "needs_input")
                self.assertFalse(error["retry_unchanged"])
                single, bundle = self.root / (field + ".svg"), self.root / field
                with self.assertRaises(server.ToolError):
                    server.tool_figure_export(dict(doc=doc, format="svg", out_path=str(single)))
                with self.assertRaises(server.ToolError):
                    server.tool_figure_export_bundle(dict(doc=doc, output_directory=str(bundle)))
                self.assertFalse(single.exists() or bundle.exists())

    def test_equivalent_edits_preserve_metrics_and_allow_export(self):
        import server
        doc = copy.deepcopy(self.base["doc"])
        charts = {e["id"]: e["chart"] for e in doc["elements"] if e.get("type") == "chart"}
        charts["plot-a"]["axes"].update(xLabel="[S] (10⁻³ M)", yLabel="Rate (10³ μM/s)")
        charts["plot-b"]["axes"].update(xLabel="温度 (℃)", yLabel="荧光 (a.u.)")
        check = server.tool_figure_check(dict(doc=doc))
        self.assertEqual(check["annotations"]["status"], "pass")
        fresh = preview_pair(server, dict(self.inputs, previous_doc=doc))
        self.assertEqual(fresh["metrics"], self.base["metrics"])
        svg = self.root / "ok.svg"
        server.tool_figure_export(dict(doc=fresh["doc"], format="svg", out_path=str(svg)))
        self.assertIn("10³ μM/s", svg.read_text(encoding="utf8"))


if __name__ == "__main__":
    unittest.main()
