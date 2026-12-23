"""Scientific guide validation remains independent of captions, layout and rendering."""

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / "py"))
from pair_guides import guide_report


def example(raman=False):
    if raman:
        metrics = {
            "raw_ratio": 0.80602,
            "D": 1352,
            "G": 1594,
            "raw_heights": [806.02, 1000],
            "baseline": dict(slope=0.04, intercept=120, windows=[[1000, 1200], [1700, 1900]]),
        }
        pair = dict(
            autoLegend=True,
            limits=[1000, 1900],
            rawLabel="Raw ID/IG = 0.8060",
            peaks=[[1352, 806.02], [1594, 1000]],
            baseline=deepcopy(metrics["baseline"]),
        )
        rows = [
            [1000, 160, "signal"],
            [1352, 806.02, "signal"],
            [1594, 1000, "signal"],
            [1900, 196, "signal"],
        ]
        series = {"series|value|s:value": dict(stroke="#143F5A")}
    else:
        metrics = dict(tm={"WT": 59, "K142A": 52.5})
        pair = dict(
            autoLegend=True,
            transitions=[[59, 415, "#123456", "WT"], [52.5, 430, "#ABCDEF", "K142A"]],
            legendSuffix={"WT": "  59 °C", "K142A": "  52.5 °C"},
        )
        rows = [[52.5, 275, "WT"], [59, 415, "WT"], [52.5, 430, "K142A"], [59, 536, "K142A"]]
        series = {
            "group|series|s:WT": dict(stroke="#123456"),
            "group|series|s:K142A": dict(stroke="#ABCDEF"),
        }
    pres = dict(pair=pair, series=series, legend=dict(position="inside-best"))
    chart = dict(
        presentation=pres, data=dict(inline=dict(columns=["x", "value", "series"], rows=rows))
    )
    doc = dict(
        meta=dict(
            recipe="her_raman" if raman else "kinetics_dsf",
            metrics=metrics,
            pair_measurements_v1="saved",
        ),
        elements=[dict(id="plot-b", type="chart", chart=chart)],
    )
    return doc, pres, pair


class GuideCheckTests(unittest.TestCase):
    def blocked(self, doc, code):
        result = guide_report(doc)
        self.assertEqual(result["status"], "issue", result)
        issues = [i for i in result["issues"] if i["code"] == code and i["blocking"]]
        self.assertTrue(issues, result)
        for issue in issues:
            self.assertEqual(issue["element_id"], "plot-b")
            for k in ("message", "expected", "actual"):
                self.assertIsInstance(issue[k], str)
                self.assertLessEqual(len(issue[k]), 80)
        json.dumps(result, allow_nan=False)

    def test_rounding_reordering_and_recolouring(self):
        for raman in (False, True):
            doc, pres, g = example(raman)
            pres["legend"].update(position="inside-br", fontSizePt=8)
            if raman:
                g["rawLabel"] = "I_D/I_G = 0.81"
                g["peaks"].reverse()
                g["baseline"]["windows"].reverse()
                pres["series"]["series|value|s:value"]["stroke"] = "#A78"
            else:
                g["legendSuffix"]["WT"] = "(Tm = 59.0 ℃)"
                g["transitions"].reverse()
                pres["series"]["group|series|s:WT"]["stroke"] = "#36496A"
            before = deepcopy(doc)
            self.assertEqual(guide_report(doc), dict(status="pass", issues=[]))
            self.assertEqual(before, doc)

    def test_raman_missing_or_wrong_values(self):
        for key, value, code in [
            ("rawLabel", "Raw ID/IG = 0.7800", "PAIR_RAW_RATIO"),
            ("rawLabel", None, "PAIR_RAW_RATIO"),
            ("peaks", [[1352, 806.02], [1594, 999]], "PAIR_PEAK_GUIDES"),
            ("peaks", [[1352, 806.02]], "PAIR_PEAK_GUIDES"),
            ("limits", [1400, 1900], "PAIR_BASELINE_LIMITS"),
            ("baseline", None, "PAIR_BASELINE"),
            ("slope", 0.041, "PAIR_BASELINE_SLOPE"),
            ("intercept", 1.2, "PAIR_BASELINE_INTERCEPT"),
            ("windows", [[1100, 1200], [1700, 1900]], "PAIR_BASELINE_WINDOWS"),
        ]:
            with self.subTest(key=key):
                doc, _, g = example(True)
                field = g if key in g else g["baseline"]
                if value is None:
                    del field[key]
                else:
                    field[key] = value
                self.blocked(doc, code)

    def test_tm_label_and_named_points(self):
        doc, _, g = example()
        g["legendSuffix"]["WT"] = " 52.5 °C"
        self.blocked(doc, "PAIR_TM_LABEL")
        del g["legendSuffix"]["WT"]
        self.blocked(doc, "PAIR_TM_LABEL")
        for point in (
            None,
            [58, 415, "#123456", "WT"],
            [59, 410, "#123456", "WT"],
            [59, 415, "#123456", "K142A"],
            [52.5, 430, "#ABCDEF", "K142A"],
        ):
            doc, _, g = example()
            if point is None:
                del g["transitions"][0]
            else:
                g["transitions"][0] = point
            self.blocked(doc, "PAIR_TM_GUIDES")

    def test_legacy_guides(self):
        doc, _, g = example()
        del doc["meta"]["pair_measurements_v1"], g["autoLegend"]
        g["transitions"] = [p[:3] for p in reversed(g["transitions"])]
        self.assertEqual(guide_report(doc)["status"], "pass")
        g["transitions"][0][2] = "#123456"
        self.assertEqual(guide_report(doc)["status"], "needs_review")
        g["transitions"][0][1] = 415
        self.blocked(doc, "PAIR_TM_GUIDES")

    def test_custom_text_and_legacy_projects(self):
        self.assertEqual(guide_report({})["status"], "not_applicable")
        for raman in (False, True):
            doc, pres, g = example(raman)
            if raman:
                g["rawLabel"] = "Measured peaks"
            else:
                g["legendSuffix"]["WT"] = "Control"
            self.assertEqual(guide_report(doc)["status"], "needs_review")
            pres["legend"]["position"] = "none"
            self.assertTrue(all(not i["blocking"] for i in guide_report(doc)["issues"]))
            del pres["pair"]
            self.blocked(doc, "PAIR_GUIDES_MISSING")
            del doc["meta"]["pair_measurements_v1"]
            self.assertEqual(guide_report(doc)["status"], "needs_review")


if __name__ == "__main__":
    unittest.main()
