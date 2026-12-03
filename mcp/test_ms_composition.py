import copy
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / "py"))
from ms import composition, dispatch


class CompositionTests(unittest.TestCase):
    def test_rule_caption_separates_verbatim_label_from_resolved_filters_once(self):
        result = composition.compose([{"run_label": "A", "peaks": [{"area": 1, "similarity": 80}]}], {
            "report_rule": {"rule_label": "Lab-selected SI >= 75 / top 50", "min_similarity": 75, "top_n_by_area": 50}})
        for key, heading in (("figure_notes", "解析筛选参数："), ("figure_notes_en", "Resolved filters: ")):
            notes = result[key]
            self.assertEqual(sum("Lab-selected SI >= 75 / top 50" in n for n in notes), 1)
            filters = [n for n in notes if n.startswith(heading)]
            self.assertEqual(len(filters), 1)
            self.assertNotIn("Lab-selected", filters[0])
            self.assertIn("75", filters[0])
            self.assertIn("50", filters[0])

    def test_rule_order_reasons_ties_denominators_echo_and_no_mutation(self):
        run = {"run_label": "A", "similarity_column": "SI", "similarity_scale": "0-100", "peaks": [
            {"row": 1, "rt_min": 1, "area": 40, "similarity": 74, "category": "排除SI"},
            {"row": 2, "rt_min": 2, "area": 10, "similarity": None, "category": "缺失SI"},
            {"row": 3, "rt_min": 3, "area": 5, "similarity": 90, "category": "小峰"},
            {"row": 4, "rt_min": 5, "area": 15, "similarity": 75, "category": "并列后"},
            {"row": 5, "rt_min": 4, "area": 15, "similarity": 75, "category": "并列前"},
            {"row": 6, "rt_min": 6, "area": 15, "similarity": 80, "category": "并列末"}]}
        before = copy.deepcopy(run)
        rule = {"min_similarity": 75, "min_area_pct": 10, "top_n_by_area": 1, "rule_label": "实验室选择"}
        result = composition.compose([run], {"report_rule": rule})
        self.assertEqual(result["categories"], ["并列前"])
        self.assertEqual(result["totals"]["A"]["percent_sum"], 15)
        self.assertEqual(result["kept_share_of_total"], {"A": 15})
        self.assertEqual([p["reasons"] for p in result["excluded_peaks"]], [
            ["similarity_below"], ["missing_similarity"], ["below_min_area_pct"], ["outside_top_n"], ["outside_top_n"]])
        self.assertEqual(result["excluded_peaks"][0]["area_pct"], 40)
        self.assertEqual(result["report_rule"]["percent_basis"], "of_total")
        self.assertEqual(result["report_rule"]["resolved_similarity_scales"], {"A": "0-100"})
        self.assertIn("实验室选择", " ".join(result["figure_notes"]))
        self.assertIn("area % 不等于质量分数", " ".join(result["figure_notes"]))
        self.assertFalse(any("不在 100" in w for w in result["warnings"]))
        self.assertEqual(run, before)
        result = composition.compose([run], {"report_rule": {**rule, "percent_basis": "renormalized"}})
        self.assertEqual(result["totals"]["A"]["percent_sum"], 100)
        self.assertEqual(result["kept_share_of_total"]["A"], 15)
        self.assertEqual(result["totals"]["A"]["of_total_percent_sum"], 15)

    def test_missing_si_blocks_preflight_and_execution_unless_explicit_skip(self):
        runs = [{"run_label": "缺SI", "peaks": [{"area": 60}, {"area": 40}]}]
        for preflight in (False, True):
            with self.subTest(preflight=preflight), self.assertRaisesRegex(ValueError, "缺SI.*阻断"):
                dispatch("gcms/composition", {"runs": runs, "validate": preflight,
                    "parameters": {"report_rule": {"min_similarity": 75}}}, {})
        result = composition.compose(runs, {"report_rule": {
            "min_similarity": 75, "on_missing_similarity": "skip_rule", "top_n_by_area": 1}})
        self.assertEqual(result["kept_share_of_total"], {"缺SI": 60})
        self.assertTrue(any("未验证 SI 合格" in n for n in result["figure_notes"]))
        self.assertTrue(any("skip_rule" in n for n in result["warnings"]))
        grouped = composition.compose(runs + [{**runs[0], "run_label": "也缺SI"}], {"report_rule": {
            "min_similarity": 75, "on_missing_similarity": "skip_rule", "top_n_by_area": 1}})
        skip_notes = [n for n in grouped["figure_notes"] if "未验证 SI 合格" in n]
        self.assertEqual(len(skip_notes), 1)
        self.assertIn("缺SI", skip_notes[0])
        self.assertIn("也缺SI", skip_notes[0])
        self.assertEqual(sum("skip_rule" in n for n in grouped["warnings"]), 2)
        # An existing but empty column excludes each missing score, even under skip_rule.
        runs[0]["similarity_column"] = "SI"
        result = composition.compose(runs, {"report_rule": {"min_similarity": 75, "on_missing_similarity": "skip_rule"}})
        self.assertEqual(result["kept_share_of_total"], {"缺SI": 0})
        self.assertEqual([p["reasons"] for p in result["excluded_peaks"]], [["missing_similarity"]] * 2)
        self.assertFalse(any("skip_rule" in n for n in result["figure_notes"] + result["figure_notes_en"]))

    def test_mixed_runs_missing_si_names_the_blocked_run(self):
        good = {"run_label": "有SI", "peaks": [{"area": 1, "similarity": 90}]}
        bad = {"run_label": "无SI", "peaks": [{"area": 1}]}
        with self.assertRaisesRegex(ValueError, "无SI.*阻断"):
            composition.compose([good, bad], {"report_rule": {"min_similarity": 75}})

    def test_similarity_scales_convert_before_threshold_including_boundaries(self):
        for scale, maximum in (("0-1", 1), ("0-100", 100), ("0-999", 999)):
            run = {"run_label": scale, "similarity_scale": scale, "peaks": [
                {"area": 60, "similarity": .75 * maximum}, {"area": 40, "similarity": .74 * maximum}]}
            for threshold_scale, threshold_max in (("0-1", 1), ("0-100", 100), ("0-999", 999)):
                with self.subTest(scale=scale, threshold_scale=threshold_scale):
                    result = composition.compose([run], {"report_rule": {
                        "min_similarity": .75 * threshold_max, "similarity_scale": threshold_scale}})
                    self.assertEqual(result["kept_share_of_total"][scale], 60)
        run = {"run_label": "推断", "peaks": [{"area": 1, "similarity": .85}]}
        result = composition.compose([run], {"report_rule": {"min_similarity": 75}})
        self.assertEqual(result["report_rule"]["resolved_similarity_scales"], {"推断": "0-1"})
        self.assertTrue(any("尺度有歧义" in n for n in result["figure_notes"]))

    def test_merge_after_filter_and_basis_conversion(self):
        run = {"run_label": "A", "peaks": [{"area": 95, "category": "剔除", "similarity": 0},
            {"area": 4, "category": "主类", "similarity": 90}, {"area": 1, "category": "小类", "similarity": 90}]}
        options = {"report_rule": {"min_similarity": 75}, "merge_below_pct": 2}
        total = composition.compose([run], options)
        self.assertEqual(total["summary"]["merged_categories"], ["小类"])
        self.assertNotIn("剔除", total["categories"])
        self.assertEqual(total["totals"]["A"]["total"], 5)
        options["report_rule"]["percent_basis"] = "renormalized"
        normalized = composition.compose([run], options)
        self.assertEqual(normalized["summary"]["merged_categories"], [])
        self.assertEqual(normalized["totals"]["A"]["total"], 100)

    def test_reported_basis_and_per_run_denominator(self):
        runs = [{"run_label": "A", "peaks": [{"area": 60, "area_pct": 59}, {"area": 40, "area_pct": 39}]},
                {"run_label": "B", "peaks": [{"area": 9, "area_pct": 90}, {"area": 1, "area_pct": 10}]}]
        result = composition.compose(runs, {"basis": "area_pct_reported", "report_rule": {"top_n_by_area": 1}})
        self.assertEqual(result["kept_share_of_total"], {"A": 60, "B": 90})
        self.assertEqual(result["totals"]["A"]["total"], 59)
        result = composition.compose(runs, {"basis": "area_pct_reported", "report_rule": {"top_n_by_area": 1, "percent_basis": "renormalized"}})
        self.assertTrue(all(math.isclose(t["total"], 100) for t in result["totals"].values()))
        self.assertNotIn("不再归一化", result["summary"]["basis_note"])

    def test_duplicate_peaks_retained_and_top_n_warning(self):
        run = {"run_label": "A", "possible_duplicates": [{"row_a": 1, "row_b": 2}],
               "peaks": [{"area": 40, "rt_min": 1}, {"area": 35, "rt_min": 1.001}, {"area": 25, "rt_min": 2}]}
        result = composition.compose([run], {"report_rule": {"top_n_by_area": 2}})
        self.assertEqual(result["kept_share_of_total"]["A"], 75)
        self.assertTrue(any("top-N" in n and "拆分峰重复计数" in n for n in result["warnings"]))

    def test_empty_rule_zero_area_and_invalid_rule_options(self):
        self.assertIsNone(composition.compose(self.runs)["report_rule"])
        result = composition.compose(self.runs, {"report_rule": {}})
        self.assertEqual(result["totals"]["A"]["total"], 100)
        result = composition.compose([{"run_label": "zero", "peaks": [{"area": 0}]}],
                                     {"report_rule": {"percent_basis": "renormalized"}})
        self.assertEqual(result["totals"]["zero"]["total"], 0)
        for rule in ({"min_similarity": -1}, {"min_similarity": 101}, {"top_n_by_area": True},
                     {"top_n_by_area": 0}, {"top_n_by_area": 1.5}, {"min_area_pct": 101},
                     {"percent_basis": "mass"}, {"on_missing_similarity": "pass"},
                     {"similarity_scale": "auto"}, {"unknown": 1}, {"rule_label": 1}):
            with self.subTest(rule=rule), self.assertRaises(ValueError):
                composition.compose(self.runs, {"report_rule": rule})

    def test_reported_percentage_only_table_ranks_without_mixing_units(self):
        for first_area in (None, 3000):
            with self.subTest(first_area=first_area):
                runs = [{"run_label": "百分比", "peaks": [{"area": first_area, "area_pct": 30}, {"area_pct": 70}]}]
                result = composition.compose(runs, {"basis": "area_pct_reported", "report_rule": {"top_n_by_area": 1}})
                self.assertEqual(result["kept_share_of_total"]["百分比"], 70)
                self.assertEqual(result["totals"]["百分比"]["total"], 70)
                self.assertTrue(any("未混用" in w for w in result["warnings"]))

    def test_import_similarity_metadata_reaches_composition(self):
        from ms.peak_tables import import_table
        runs = import_table(b"R.Time,Area,SI (0-999)\n1,60,850\n2,40,700\n", "linked.csv")["runs"]
        result = dispatch("gcms/composition", {"runs": runs, "parameters": {
            "report_rule": {"min_similarity": 75}}}, {})
        self.assertEqual(result["kept_share_of_total"], {"linked": 60})
        self.assertEqual(result["report_rule"]["resolved_similarity_scales"], {"linked": "0-999"})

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
        self.assertEqual(r["chart_rows"][-2], ["B", "其他/外源", 0])
        self.assertTrue(all(v["sum_to_100"] for v in r["totals"].values()))
        self.assertEqual(r["totals"]["A"]["uncategorized_rows"], [4])
        self.assertEqual(r["totals"]["A"]["unassigned_value"], 10)
        self.assertEqual(r["totals"]["A"]["assigned_value"], 90)
        self.assertEqual(r["totals"]["B"]["unassigned_value"], 75)
        self.assertEqual(r["totals"]["B"]["assigned_value"], 25)
        self.assertIn("未归类面积份额：A 10%（已归类 90%）；B 75%（已归类 25%）", " ".join(r["figure_notes"]))
        self.assertIn("Unassigned area share: A 10% (assigned 90%); B 75% (assigned 25%)", " ".join(r["figure_notes_en"]))
        self.assertIn("当前口径占 75%", " ".join(r["warnings"]))
        self.assertIn("外源", " ".join(r["warnings"]))
        self.assertIn("不等于质量", r["summary"]["area_note"])
        self.assertFalse(r["summary"]["cross_run_alignment"])
        self.assertIsNone(r["summary"]["parameters"]["merge_below_pct"])
        self.assertEqual(before, self.runs)

    def test_reported_missing_not_silently_recomputed(self):
        self.runs[0]["peaks"][0]["area_pct"] = 15
        self.runs[1]["peaks"][0]["area_pct"] = 25
        r = composition.compose(self.runs, {"basis": "area_pct_reported", "unassigned_label": "未分配"})
        self.assertEqual(r["totals"]["A"]["percent_sum"], 86)
        self.assertFalse(r["totals"]["A"]["sum_to_100"])
        self.assertEqual(r["totals"]["B"]["missing_value_rows"], [2])
        self.assertEqual(r["missing_rows"]["B"], [2])
        self.assertEqual(r["totals"]["B"]["total"], 25)
        self.assertTrue(any("B" in n and "缺少" in n for n in r["figure_notes"]))
        self.assertIn("未分配", r["categories"])

    def test_all_reported_missing_blocks_execution_and_preflight_names_run(self):
        for preflight in (False, True):
            with self.assertRaisesRegex(ValueError, "B.*area_pct_computed"):
                dispatch("gcms/composition", {"runs": self.runs, "validate": preflight,
                    "parameters": {"basis": "area_pct_reported"}}, {})

    def test_replicates_keep_run_identity_and_explicit_mean_sd_n(self):
        runs = [{"run_label": name, "condition": 300, "condition_unit": "°C", "peaks": [
            {"area": a, "category": "X"}, {"area": b, "category": "Y"}]}
            for name, a, b in (("A", 3, 1), ("B", 1, 3))]
        separate = composition.compose(runs)
        self.assertEqual([b["key"] for b in separate["bars"]], ["A", "B"])
        self.assertEqual([b["label"] for b in separate["bars"]], ["300 (A)", "300 (B)"])
        self.assertEqual({row[0] for row in separate["chart_rows"]}, {"A", "B"})
        mean = composition.compose(runs, {"replicate_mode": "mean"})
        self.assertEqual(mean["chart_rows"], [["A", "X", 50], ["A", "Y", 50]])
        self.assertEqual(mean["bars"][0]["n"], 2)
        self.assertAlmostEqual(mean["bars"][0]["sd"]["X"], math.sqrt(1250))
        # Merge before calculating SD: the X+Y total has zero variance, not summed SD.
        merged = composition.compose(runs, {"replicate_mode": "mean", "merge_below_pct": 80})
        self.assertEqual(list(merged["bars"][0]["sd"].values()), [0])
        runs[1]["condition_unit"] = "K"
        self.assertEqual(len(composition.compose(runs, {"replicate_mode": "mean"})["bars"]), 2)
        with self.assertRaisesRegex(ValueError, "sum"):
            composition.compose(runs, {"replicate_mode": "sum"})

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


@unittest.skipUnless(Path("F:/2026-11/GCMS数据/HTL-oil_已标注(1).xlsx").is_file(), "私有标注峰表不可用")
class RealReportingTests(unittest.TestCase):
    def test_annotated_top50_of_total_keeps_known_share_without_si(self):
        from ms.peak_tables import import_request
        path = Path("F:/2026-11/GCMS数据/HTL-oil_已标注(1).xlsx")
        runs = [r for r in import_request({"path": str(path)})["runs"] if r["run_label"].startswith("HTL-")]
        expected = {"HTL-260-oil": 95.6216863195155, "HTL-280-oil": 93.04973667496446,
                    "HTL-300-oil": 90.2414227840615, "HTL-320-oil": 87.98708201764676,
                    "HTL-340-oil": 83.26066243585663}
        result = dispatch("gcms/composition", {"runs": runs, "parameters": {
            "report_rule": {"top_n_by_area": 50, "percent_basis": "of_total"}}}, {})
        self.assertEqual(set(result["kept_share_of_total"]), set(expected))
        for run in runs:
            label = run["run_label"]
            self.assertIsNone(run["similarity_column"])
            self.assertEqual(result["totals"][label]["peak_count"], 50)
            self.assertAlmostEqual(result["kept_share_of_total"][label], expected[label], places=8)
            self.assertAlmostEqual(math.fsum(row["values"][label] for row in result["table"]), expected[label])
        with self.assertRaisesRegex(ValueError, "HTL-260-oil.*阻断"):
            composition.compose(runs, {"report_rule": {"min_similarity": 75, "top_n_by_area": 50}})


if __name__ == "__main__":
    unittest.main()
