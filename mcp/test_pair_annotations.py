"""Meaning-aware readback of the built-in paired-figure annotations."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / "py"))
from pair_annotations import annotation_report, canonical_labels


RAMAN = dict(D=1352.0, G=1594.0, raw_ratio=0.8059741819, corrected_ratio=0.7800045669)
DSF = dict(delta_tm=-6.5, reference_group="WT", target_group="K142A", n={"WT": 3, "K142A": 3})


def doc(metrics, edits=None):
    recipe = "her_raman" if "D" in metrics else "kinetics_dsf"
    labels = canonical_labels(recipe, metrics)
    labels.update(edits or {})
    return dict(
        meta=dict(recipe=recipe, metrics=metrics),
        elements=[dict(id=key, type="text", text=text) for key, text in labels.items()],
    )


class PairAnnotationTests(unittest.TestCase):
    def status(self, metrics, key, text, status):
        result = annotation_report(doc(metrics, {key: text}))
        self.assertEqual(result["status"], status, (text, result))
        if status == "pass":
            self.assertEqual(result["issues"], [])
            return
        (issue,) = result["issues"]
        self.assertEqual(issue["element_id"], key)
        self.assertEqual(issue["actual"], text)
        self.assertEqual(issue["blocking"], status == "issue")
        self.assertEqual(
            issue["expected"], next(e["text"] for e in doc(metrics)["elements"] if e["id"] == key)
        )
        self.assertTrue(issue["message"])
        self.assertTrue(issue["code"].startswith("PAIR_ANNOTATION_"))

    def test_exact_legacy_format(self):
        self.assertEqual(
            canonical_labels("her_raman", RAMAN),
            {"note-b": "ID/IG = 0.7800 (corrected)", "peak-D": "D  1352", "peak-G": "G  1594"},
        )
        for metrics in [DSF, dict(n={"WT": 3, "K142A": 3}, order=["K142A", "WT"], delta_tm=-6.5)]:
            self.assertEqual(
                canonical_labels("kinetics_dsf", metrics),
                {"note-a": "Mean ± SD   (n = 3)", "note-b": "ΔTm (K142A − WT) = -6.50 °C"},
            )
            self.assertEqual(annotation_report(doc(metrics))["status"], "pass")
        inverse = dict(DSF, target_group="WT", reference_group="K142A", delta_tm=6.5)
        self.assertEqual(
            canonical_labels("kinetics_dsf", inverse)["note-b"], "ΔTm (WT − K142A) = +6.50 °C"
        )

    def test_temperature_group_order_sign_and_units(self):
        for label in (
            "ΔTm (K142A − WT) = 6.50 °C",
            "ΔTm (WT − K142A) = +6.50 °C",
            "ΔTm (K142A − WT) = -6.42°C",
            "ΔTm = 6.50 °C",
        ):
            self.status(DSF, "note-b", label, "issue")
        for label in ("ΔT_m (K142A - WT) = − 6.5 ℃", "K142A 减 WT，温差为 −6.5 °C"):
            self.status(DSF, "note-b", label, "pass")
        self.status(DSF, "note-b", "ΔTm = −6.5°C", "needs_review")
        self.status(DSF, "note-b", "WT 59 °C，K142A 52.5 °C", "needs_review")
        named = dict(DSF, target_group="A.1 (K+)", reference_group="WT-2", delta_tm=-6.48)
        self.status(named, "note-b", "ΔTm (A.1 (K+) − WT-2) ≈ −6.5 ℃", "pass")

    def test_temperature_requires_whole_group_names(self):
        for label in (
            "ΔTm (K142A − WT-mut) = -6.50 °C",
            "ΔTm (preK142A − WT) = -6.50 °C",
            "ΔTm (K142A − WT control) = -6.50 °C",
            "ΔTm (WT − K142A-mut) = +6.50 °C",
            "ΔTm (WT − K142A 2) = +6.50 °C",
        ):
            with self.subTest(label=label):
                self.status(DSF, "note-b", label, "needs_review")
        named = dict(DSF, target_group="WT-mut", reference_group="WT")
        self.status(named, "note-b", "ΔTm (WT-mut - WT) = -6.5 ℃", "pass")
        self.status(named, "note-b", "WT 减去 WT-mut，温差为 6.5 ℃", "issue")
        self.status(DSF, "note-b", "WT − K142A (+6.5 °C)", "issue")
        ambiguous = dict(DSF, target_group="A-A", reference_group="A")
        self.status(ambiguous, "note-b", "ΔTm (A-A-A) = -6.5 ℃", "needs_review")
        chinese = dict(DSF, target_group="突变组", reference_group="对照组")
        self.status(chinese, "note-b", "温差（对照组减突变组二）= +6.5 ℃", "needs_review")
        self.status(chinese, "note-b", "温差（对照组减突变组）= +6.5 ℃", "issue")

    def test_replicates_and_spread(self):
        for text in ("Mean ± SEM (n = 3)", "Mean ± SD (n = 2)", "平均值 ± 标准误 (n=3)"):
            self.status(DSF, "note-a", text, "issue")
        for text in ("Mean +/- SD (n=3)", "均值 ± 标准差（n＝3）", "Mean ± s.d., N=3"):
            self.status(DSF, "note-a", text, "pass")
        self.status(DSF, "note-a", "均值", "needs_review")

    def test_check_each_explicit_replicate_count(self):
        self.status(DSF, "note-a", "Mean ± SD (n=3, n=2)", "issue")
        self.status(DSF, "note-a", "均值 ± 标准差（WT n=3，K142A N：4）", "issue")
        self.status(DSF, "note-a", "Mean ± SD (WT n=3, K142A n=3)", "pass")
        self.status(DSF, "note-a", "Mean ± SD (N2 n=3, N4 n=3)", "pass")

    def test_peak_positions(self):
        for label in ("D peak at 1352 cm⁻¹", "D 峰 1352 cm^-1", "1352 cm−1 (D)"):
            self.status(RAMAN, "peak-D", label, "pass")
        for label in ("D  1353", "G  1352", "D  1594"):
            self.status(RAMAN, "peak-D", label, "issue")
        self.status(RAMAN, "peak-G", "G", "needs_review")
        self.status(RAMAN, "peak-D", "D and G at 1352, 1594", "needs_review")

    def test_ratio_method_and_rounding(self):
        for text in (
            "I_D/I_G = 0.78 (corrected)",
            "I_D/I_G = 0,78 (corrected)",
            "ID/IG = 0.806 (raw)",
            "D/G 原始峰高比 0.81",
            "ID/IG = 0.8060 (uncorrected)",
            "Raw ID/IG = 0.8060; corrected = 0.78",
        ):
            self.status(RAMAN, "note-b", text, "pass")
        for text in (
            "ID/IG = 0.8060 (corrected)",
            "ID/IG = 0.78 (raw)",
            "ID/IG = 0.75",
            "D/G 0.80 原始",
            "ID/IG = 0.781 (corrected)",
        ):
            self.status(RAMAN, "note-b", text, "issue")
        self.status(RAMAN, "note-b", "ID/IG = 0.78", "needs_review")
        self.status(RAMAN, "note-b", "ID/IG = 0.78 (corrected), laser 532 nm", "needs_review")
        self.status(RAMAN, "note-b", "ID/IG = 0.7 ± 0.1", "needs_review")

    def test_scope_mixed_and_untouched_doc(self):
        current = doc(DSF, {"custom-note": "ΔTm (WT − K142A) = +6.50 °C"})
        current["elements"][0].update(style={"fill": "red"}, transform={"x": -4})
        previous = deepcopy(current)
        self.assertEqual(annotation_report(current)["status"], "pass")
        self.assertEqual(previous, current)
        current["elements"][0]["text"] = "Mean ± SEM (n = 2)"
        del current["elements"][1]
        report = annotation_report(current)
        self.assertEqual(report["status"], "issue")
        self.assertEqual([i["blocking"] for i in report["issues"]], [True, False])
        current["meta"] = {}
        self.assertEqual(annotation_report(current), dict(status="not_applicable", issues=[]))


if __name__ == "__main__":
    unittest.main()
