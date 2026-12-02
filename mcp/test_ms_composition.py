import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / "py"))
from ms import composition, dispatch


class CompositionTests(unittest.TestCase):
    def setUp(self):
        self.runs = [{"run_label": "A", "condition": 300, "condition_unit": "°C", "peaks": [
            {"row": 2, "area": 30, "area_pct": 29, "category": "吡嗪类"},
            {"row": 3, "area": 20, "area_pct": 21, "category": "吡嗪类"},
            {"row": 4, "area": 10, "area_pct": 10, "category": " "},
            {"row": 5, "area": 40, "area_pct": 40, "category": "其他/外源"}]},
            {"run_label": "B", "condition": 320, "peaks": [{"area": 2, "category": "吡嗪类"}, {"area": 6, "category": None}]}]

    def test_computed_per_run_not_pooled_or_aligned(self):
        before = copy.deepcopy(self.runs)
        r = dispatch("gcms/composition", {"runs": self.runs, "parameters": {"basis": "area_pct_computed"}}, {})
        self.assertEqual(r["categories"], ["吡嗪类", "未归类", "其他/外源"])
        self.assertEqual(r["table"][0]["values"], {"A": 50, "B": 25})
        self.assertEqual(r["table"][1]["values"], {"A": 10, "B": 75})
        self.assertEqual(r["chart_rows"][-1], [320, "其他/外源", 0])
        self.assertTrue(all(v["sum_to_100"] for v in r["totals"].values()))
        self.assertEqual(r["totals"]["A"]["uncategorized_rows"], [4])
        self.assertIn("外源", " ".join(r["warnings"]))
        self.assertIn("不等于质量", r["summary"]["area_note"])
        self.assertFalse(r["summary"]["cross_run_alignment"])
        self.assertEqual(before, self.runs)

    def test_reported_missing_not_silently_recomputed(self):
        self.runs[0]["peaks"][0]["area_pct"] = 15
        r = composition.compose(self.runs, {"basis": "area_pct_reported", "unassigned_label": "未分配"})
        self.assertEqual(r["totals"]["A"]["percent_sum"], 86)
        self.assertFalse(r["totals"]["A"]["sum_to_100"])
        self.assertEqual(r["totals"]["B"]["missing_value_rows"], [1, 2])
        self.assertEqual(r["totals"]["B"]["total"], 0)
        self.assertIn("未分配", r["categories"])

    def test_area_basis_is_raw_area(self):
        r = composition.compose(self.runs, {"basis": "area"})
        self.assertEqual(r["table"][1]["values"]["B"], 6)
        self.assertEqual(r["totals"]["B"]["total"], 8)
        self.assertIsNone(r["totals"]["B"]["percent_sum"])

    def test_computed_uses_area_not_stale_computed_column(self):
        for p in self.runs[0]["peaks"]:
            p["area_pct_computed"] = 999
        r = composition.compose(self.runs)
        self.assertEqual(r["totals"]["A"]["percent_sum"], 100)

    def test_zero_area_and_missing_category_flagged(self):
        r = composition.compose([{"run_label": "zero", "peaks": [{"area": 0}, {"area": None}]}])
        self.assertFalse(r["totals"]["zero"]["sum_to_100"])
        self.assertEqual(r["totals"]["zero"]["missing_value_rows"], [2])
        self.assertGreaterEqual(len(r["warnings"]), 3)

    def test_preflight_and_invalid_input(self):
        self.assertTrue(dispatch("gcms/composition", {"runs": self.runs, "validate": True}, {})["valid"])
        for value in (-1, float("nan"), True, "12"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                composition.compose([{"run_label": "bad", "peaks": [{"area": value}]}])
        with self.assertRaises(ValueError):
            composition.compose([self.runs[0], self.runs[0]])
        with self.assertRaises(ValueError):
            composition.compose(self.runs, {"basis": "mass_fraction"})


if __name__ == "__main__":
    unittest.main()
