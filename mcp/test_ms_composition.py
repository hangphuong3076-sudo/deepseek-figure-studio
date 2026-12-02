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
        self.assertEqual(r["categories"], ["吡嗪类", "其他/外源", "未归类"])
        self.assertEqual(r["table"][0]["values"], {"A": 50, "B": 25})
        self.assertEqual(r["table"][2]["values"], {"A": 10, "B": 75})
        self.assertEqual(r["chart_rows"][-2], [320, "其他/外源", 0])
        self.assertTrue(all(v["sum_to_100"] for v in r["totals"].values()))
        self.assertEqual(r["totals"]["A"]["uncategorized_rows"], [4])
        self.assertIn("外源", " ".join(r["warnings"]))
        self.assertIn("不等于质量", r["summary"]["area_note"])
        self.assertFalse(r["summary"]["cross_run_alignment"])
        self.assertIsNone(r["summary"]["parameters"]["merge_below_pct"])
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
        self.assertEqual(r["table"][2]["values"]["B"], 6)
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

    def test_merge_below_pct_is_strict_per_run_and_reported(self):
        runs = [
            {"run_label":"A","condition":260,"peaks":[
                {"area":97,"category":"主类"},{"area":1,"category":"微量甲"},{"area":2,"category":"边界类"}]},
            {"run_label":"B","condition":320,"peaks":[
                {"area":98,"category":"主类"},{"area":1,"category":"微量甲"},{"area":1,"category":"边界类"}]},
        ]
        result = composition.compose(runs, {"merge_below_pct":2})
        label = "其他（各条件均 <2%）"
        self.assertIn(label, result["categories"])
        self.assertNotIn("微量甲", result["categories"])
        self.assertIn("边界类", result["categories"])
        self.assertEqual(result["table"][-1]["values"], {"A":1.0,"B":1.0})
        self.assertIn("微量甲", " ".join(result["warnings"]))
        self.assertEqual(result["summary"]["merged_categories"], ["微量甲"])

    def test_composition_summarizes_input_duplicate_warnings(self):
        run = {"run_label":"A","peaks":[{"area":1,"category":"X"}],
               "possible_duplicates":[{"row_a":2,"row_b":3}]}
        result = composition.compose([run])
        self.assertTrue(any("可能重复/重叠积分" in warning and "A" in warning for warning in result["warnings"]))
        preflight = composition.validate([run], composition.parameters())
        self.assertTrue(any("可能重复/重叠积分" in warning for warning in preflight["warnings"]))

    def test_preflight_and_invalid_input(self):
        self.assertTrue(dispatch("gcms/composition", {"runs": self.runs, "validate": True}, {})["valid"])
        for value in (-1, float("nan"), True, "12"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                composition.compose([{"run_label": "bad", "peaks": [{"area": value}]}])
        for threshold in (-1, float("inf"), True, "2"):
            with self.subTest(threshold=threshold), self.assertRaises(ValueError):
                composition.compose(self.runs, {"merge_below_pct": threshold})
        with self.assertRaises(ValueError):
            composition.compose([self.runs[0], self.runs[0]])
        with self.assertRaises(ValueError):
            composition.compose(self.runs, {"basis": "mass_fraction"})


if __name__ == "__main__":
    unittest.main()
