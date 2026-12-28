"""Per-run category sums; never aligns peaks or infers chemical identity."""
import math
from copy import deepcopy
from time import perf_counter
from statistics import stdev
from .peak_tables import similarity_scale, SIMILARITY_SCALES

AREA_NOTE = "峰面积百分比不等于质量分数或浓度；未应用响应因子"
DEFAULTS = {"basis": "area_pct_computed", "unassigned_label": "未归类", "merge_below_pct": None,
            "report_rule": None, "replicate_mode": "separate"}
RULE_DEFAULTS = {"min_similarity": None, "similarity_scale": "0-100", "top_n_by_area": None,
                 "min_area_pct": None, "percent_basis": "of_total", "rule_label": None,
                 "on_missing_similarity": "error"}
# 经验默认值：允许导出百分比逐峰四舍五入带来的 1 个百分点偏差。
SUM_TOLERANCE = 1.0


def parameters(value=None):
    if value is None:
        value = {}
    if not isinstance(value, dict) or set(value) - set(DEFAULTS):
        raise ValueError("组成参数只支持 basis、unassigned_label、merge_below_pct、report_rule、replicate_mode")
    p = {**DEFAULTS, **value}
    if p["replicate_mode"] not in ("separate", "mean"):
        raise ValueError('replicate_mode 只能为 separate 或 mean；禁止 sum（重复运行不可相加）')
    if p["basis"] not in ("area_pct_reported", "area_pct_computed", "area"):
        raise ValueError("basis 必须为 area_pct_reported、area_pct_computed 或 area")
    if not isinstance(p["unassigned_label"], str) or not p["unassigned_label"].strip():
        raise ValueError("unassigned_label 必须是非空字符串")
    p["unassigned_label"] = p["unassigned_label"].strip()
    threshold = p["merge_below_pct"]
    if threshold is not None:
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(threshold) or threshold < 0:
            raise ValueError("merge_below_pct 必须是非负有限数值或 null")
        if p["basis"] == "area":
            raise ValueError("merge_below_pct 只适用于面积百分比")
        p["merge_below_pct"] = float(threshold)
    rule = p["report_rule"]
    if rule is not None:
        if not isinstance(rule, dict) or set(rule) - set(RULE_DEFAULTS):
            raise ValueError("report_rule 包含未知字段或不是对象")
        rule = {**RULE_DEFAULTS, **rule}
        if not isinstance(rule["similarity_scale"], str) or rule["similarity_scale"] not in SIMILARITY_SCALES:
            raise ValueError("similarity_scale 必须为 0-1、0-100 或 0-999")
        for key in ("min_similarity", "min_area_pct"):
            rule[key] = _number(rule[key], key)
        if rule["min_similarity"] is not None and rule["min_similarity"] > SIMILARITY_SCALES[rule["similarity_scale"]]:
            raise ValueError("min_similarity 超出 similarity_scale")
        if rule["min_area_pct"] is not None and rule["min_area_pct"] > 100:
            raise ValueError("min_area_pct 不得超过 100")
        top = rule["top_n_by_area"]
        if top is not None and (isinstance(top, bool) or not isinstance(top, int) or top < 1):
            raise ValueError("top_n_by_area 必须为正整数或 null")
        if rule["percent_basis"] not in ("of_total", "renormalized"):
            raise ValueError("percent_basis 必须为 of_total 或 renormalized")
        if rule["on_missing_similarity"] not in ("error", "skip_rule"):
            raise ValueError("on_missing_similarity 必须为 error 或 skip_rule")
        if rule["rule_label"] is not None and not isinstance(rule["rule_label"], str):
            raise ValueError("rule_label 必须是字符串或 null")
        if p["basis"] == "area":
            raise ValueError("report_rule 输出百分比，请选择 area_pct_computed 或 area_pct_reported")
        p["report_rule"] = rule
    return p


def _number(value, field):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0:
        raise ValueError("%s 必须是非负有限数值或 null" % field)
    return float(value)


def validate(runs, p):
    if not isinstance(runs, list) or not runs:
        raise ValueError("runs 必须是非空运行列表")
    labels = set()
    warnings = []
    for run in runs:
        if not isinstance(run, dict):
            raise ValueError("每个 run 必须是对象")
        label = run.get("run_label")
        if not isinstance(label, str) or not label.strip() or label in labels:
            raise ValueError("run_label 必须是唯一非空字符串")
        labels.add(label)
        condition = run.get("condition", label)
        if isinstance(condition, bool) or not isinstance(condition, (str, int, float)) or (
                isinstance(condition, (int, float)) and not math.isfinite(condition)):
            raise ValueError("condition 必须是有限数值或字符串")
        for key in ("condition_unit", "condition_label"):
            if run.get(key) is not None and not isinstance(run[key], str):
                raise ValueError(key + " 必须是字符串或 null")
        peaks = run.get("peaks")
        if not isinstance(peaks, list):
            raise ValueError("peaks 必须是列表")
        for peak in peaks:
            if not isinstance(peak, dict):
                raise ValueError("每个 peak 必须是对象")
            if peak.get("category") is not None and not isinstance(peak["category"], str):
                raise ValueError("category 必须是字符串或 null")
            for key in ("area", "area_pct", "similarity"):
                _number(peak.get(key), key)
            if p["report_rule"]:
                _number(peak.get("rt_min"), "rt_min")
        if p["basis"] == "area_pct_reported":
            missing = [peak.get("row", i + 1) for i, peak in enumerate(peaks) if peak.get("area_pct") is None]
            if len(missing) == len(peaks):
                raise ValueError("%s：area_pct_reported 全部缺失，阻断；请显式选择 area_pct_computed" % label)
            if missing:
                warnings.append("%s：%d 个峰缺少 area_pct_reported，未补零或重归一；详见 missing_rows" % (label, len(missing)))
        if p["report_rule"] and p["report_rule"]["min_similarity"] is not None:
            warnings.extend(_run_similarity(run, p["report_rule"])[1])
    return {"valid": True, "parameters": p, "run_count": len(runs),
            "warnings": _duplicate_warnings(runs) + warnings}


def _has_similarity_column(run):
    column = run.get("similarity_column") or run.get("columns", {}).get("similarity") or run.get("columns", {}).get("si")
    return bool(column) or any(peak.get("similarity") is not None for peak in run["peaks"])


def _run_similarity(run, rule):
    scores = [peak.get("similarity") for peak in run["peaks"]]
    column = run.get("similarity_column") or run.get("columns", {}).get("similarity") or run.get("columns", {}).get("si")
    if not _has_similarity_column(run):
        message = "%s：缺少相似度列，无法执行 min_similarity" % run["run_label"]
        if rule["on_missing_similarity"] != "skip_rule":
            raise ValueError(message + "（阻断；可显式选择 on_missing_similarity=skip_rule）")
        return None, ["警告：" + message + "；已按 skip_rule 跳过本运行的相似度规则，未验证 SI 合格；其余规则仍执行"]
    scale = run.get("similarity_scale")
    warnings = []
    if scale is not None and (not isinstance(scale, str) or scale not in SIMILARITY_SCALES):
        raise ValueError("%s：similarity_scale 无效" % run["run_label"])
    if scale is None:
        scale, ambiguous = similarity_scale(scores, column)
    else:
        ambiguous = run.get("similarity_scale_ambiguous", False)
    if ambiguous:
        warnings.append("%s：相似度尺度有歧义，暂用 %s；请核对导出并显式设置 run.similarity_scale，不能将 SI 当作鉴定概率" % (run["run_label"], scale or "未知（全空）"))
    for score in scores:
        if score is not None and scale and score > SIMILARITY_SCALES[scale]:
            raise ValueError("%s：相似度超出 %s" % (run["run_label"], scale))
    return scale, warnings


def _filter_peaks(run, rule, percentages, excluded, warnings, notes, resolved):
    scale = None
    if rule["min_similarity"] is not None:
        scale, messages = _run_similarity(run, rule)
        warnings.extend(messages)
        notes.extend(messages)
        resolved[run["run_label"]] = scale
    candidates = []
    rejected = {}
    skip_si = rule["on_missing_similarity"] == "skip_rule" and not _has_similarity_column(run)
    for i, peak in enumerate(run["peaks"]):
        reason = None
        # A present but empty SI column excludes missing rows; only skip_rule bypasses an absent column.
        if rule["min_similarity"] is not None and not skip_si:
            score = peak.get("similarity")
            if score is None:
                reason = "missing_similarity"
            elif score / SIMILARITY_SCALES[scale] < rule["min_similarity"] / SIMILARITY_SCALES[rule["similarity_scale"]]:
                reason = "similarity_below"
        if reason is None and rule["min_area_pct"] is not None and percentages[i] < rule["min_area_pct"]:
            reason = "below_min_area_pct"
        if reason:
            rejected[i] = reason
        else:
            candidates.append(i)
    if rule["top_n_by_area"] is not None:
        use_area = all(peak.get("area") is not None for peak in run["peaks"])
        if not use_area:
            warnings.append("%s：部分峰缺少原始 area，top-N 统一按当前 basis 的全部面积百分比排序；未混用面积和百分比" % run["run_label"])
        ranked = sorted(candidates, key=lambda i: (
            -(run["peaks"][i]["area"] if use_area else percentages[i]),
            run["peaks"][i].get("rt_min") if run["peaks"][i].get("rt_min") is not None else math.inf, i))
        for i in ranked[rule["top_n_by_area"]:]:
            rejected[i] = "outside_top_n"
    for i, peak in enumerate(run["peaks"]):
        if i in rejected:
            excluded.append({"run_label": run["run_label"], "row": peak.get("row", i + 1),
                "rt_min": peak.get("rt_min"), "name": peak.get("name"), "area_pct": percentages[i],
                "reasons": [rejected[i]]})
    return [i for i in candidates if i not in rejected]


def compose(runs, options=None):
    started = perf_counter()
    p = parameters(options)
    validate(runs, p)
    categories, sums, totals, warnings = [], {}, {}, []
    rule = p["report_rule"]
    excluded, kept_share, notes, resolved = [], {}, [], {}
    missing_rows = {}
    field = "area_pct" if p["basis"] == "area_pct_reported" else "area"
    for run in runs:
        label, peaks = run["run_label"], run["peaks"]
        by_category = {}
        missing = [peak.get("row", i + 1) for i, peak in enumerate(peaks) if peak.get(field) is None]
        missing_rows[label] = missing
        uncategorized, external = [], []
        total_area = math.fsum(peak["area"] for peak in peaks if peak.get("area") is not None)
        percentages = [(peak.get("area_pct") or 0.0) if field == "area_pct" else
                       (peak.get("area") or 0.0) / total_area * 100 if total_area else 0.0 for peak in peaks]
        selected = (_filter_peaks(run, rule, percentages, excluded, warnings, notes, resolved)
                    if rule else list(range(len(peaks))))
        share = math.fsum(percentages[i] for i in selected)
        kept_share[label] = (math.fsum(peaks[i].get("area") or 0.0 for i in selected) / total_area * 100
                             if total_area else share)
        if field == "area_pct" and any(peak.get("area") is None for peak in peaks):
            kept_share[label] = share
            warnings.append("%s：原始 area 不完整，保留份额采用保留报告百分比和；未按不完整的原始面积分母计算" % label)
        for i in selected:
            peak = peaks[i]
            category = (peak.get("category") or "").strip()
            if not category:
                category = p["unassigned_label"]
                uncategorized.append(peak.get("row", i + 1))
            if "外源" in category or "塑化剂" in category or category in ("其他", "其它"):
                if category not in external:
                    external.append(category)
            if category not in categories:
                categories.append(category)
            value = peak.get(field)
            if value is None:
                value = 0.0
            if rule:
                value = percentages[i]
                if rule["percent_basis"] == "renormalized":
                    value = value / share * 100 if share else 0.0
            by_category.setdefault(category, []).append(value)
        values = {k: math.fsum(v) for k, v in by_category.items()}
        if p["basis"] == "area_pct_computed" and not rule:
            values = {k: v / total_area * 100 if total_area else 0.0 for k, v in values.items()}
        total = math.fsum(values.values())
        uncat_value = values.get(p["unassigned_label"], 0.0)
        assigned_value = max(0.0, total - uncat_value)
        is_pct = p["basis"] != "area"
        sum_ok = abs(total - 100) <= SUM_TOLERANCE if is_pct else None
        if is_pct and not sum_ok and not (rule and rule["percent_basis"] == "of_total"):
            warnings.append("%s：百分比合计 %.6g%%，不在 100±%g 个百分点内（经验默认值）；未重新归一化" % (label, total, SUM_TOLERANCE))
        if not peaks or (field == "area" and total_area == 0):
            warnings.append("%s：峰表为空或总面积为零，不能计算有效面积百分比" % label)
        if rule and not share:
            warnings.append("%s：筛选后无有效面积，不能归一化为 100%%" % label)
        if rule and field == "area_pct" and abs(math.fsum(percentages) - 100) > SUM_TOLERANCE:
            warnings.append("%s：全部报告百分比合计 %.6g%%，未补齐缺失值；请核对原表" % (label, math.fsum(percentages)))
        if missing:
            message = "%s：%d 个峰缺少 %s，未贡献数值（原表行 %s；详见 missing_rows / totals.missing_value_rows）" % (label, len(missing), field, ", ".join(map(str, missing)))
            warnings.append(message)
            notes.append(message)
        if uncategorized:
            if is_pct:
                warnings.append("%s：%d 个峰未归类，保留为「%s」（当前口径占 %.4g%%，已归类合计 %.4g%%）" % (
                    label, len(uncategorized), p["unassigned_label"], uncat_value, assigned_value))
            else:
                warnings.append("%s：%d 个峰未归类，保留为「%s」（面积 %.6g）" % (
                    label, len(uncategorized), p["unassigned_label"], uncat_value))
        if external:
            warnings.append("%s：用户标注类别「%s」可能含其他/外源条目，按原类别保留，未剔除" % (label, "、".join(external)))
        sums[label] = values
        totals[label] = {"total": total, "area": total_area, "percent_sum": total if is_pct else None,
                         "sum_to_100": sum_ok, "missing_value_rows": missing,
                         "uncategorized_rows": uncategorized, "exogenous_categories": external,
                         "unassigned_value": uncat_value, "assigned_value": assigned_value,
                         "peak_count": len(selected), "input_peak_count": len(peaks),
                         "of_total_percent_sum": share, "renormalized_percent_sum": 100.0 if share else 0.0,
                         "condition": run.get("condition", label),
                         "condition_label": run.get("condition_label"),
                         "condition_unit": run.get("condition_unit")}
    note = ("由每个运行的峰面积 / 该运行全部有效峰面积之和 × 100 计算；不是仪器报告百分比"
            if p["basis"] == "area_pct_computed" else "使用文件报告的峰面积百分比，不再归一化"
            if p["basis"] == "area_pct_reported" else "原始峰面积按类别求和，未转为百分比")
    if rule and p["basis"] == "area_pct_reported":
        note = "筛选前使用文件报告的峰面积百分比；缺失值不补齐"
    result = {"categories": categories, "table": [{"category": c, "values": {
                r["run_label"]: sums[r["run_label"]].get(c, 0.0) for r in runs}} for c in categories],
            "chart_rows": [[r["run_label"], c,
                            sums[r["run_label"]].get(c, 0.0)] for r in runs for c in categories],
            "totals": totals, "warnings": warnings, "missing_rows": missing_rows,
            "summary": {"template": "gcms-class-composition", "parameters": p,
                "engine_version": "ms-composition/1.2", "basis_note": note, "area_note": AREA_NOTE,
                "defaults_basis": "经验默认值：basis=area_pct_computed、空类别标签=未归类、百分比合计容差=1 个百分点、类别合并阈值=null（不合并）、report_rule=null（不筛选）、replicate_mode=separate（独立柱）；显式 report_rule 缺省 percent_basis=of_total",
                "percent_sum_tolerance": SUM_TOLERANCE, "cross_run_alignment": False,
                "counts": {"runs": len(runs), "categories": len(categories), "peaks": sum(len(r["peaks"]) for r in runs)},
                "warnings": warnings, "timings": {"total_s": perf_counter() - started}}}
    result["warnings"].extend(_duplicate_warnings(runs))
    if rule is not None:
        skipped = [r["run_label"] for r in runs if rule["min_similarity"] is not None and
                   rule["on_missing_similarity"] == "skip_rule" and not _has_similarity_column(r)]
        if skipped:
            notes = [n for n in notes if "已按 skip_rule 跳过本运行的相似度规则" not in n]
            notes.append("警告：%s 缺少相似度列；按 skip_rule 跳过相似度筛选，未验证 SI 合格；其余规则仍执行" % "、".join(skipped))
        parts = []
        if rule["min_similarity"] is not None:
            parts.append("SI≥%g（尺度 %s）" % (rule["min_similarity"], rule["similarity_scale"]))
        if rule["min_area_pct"] is not None:
            parts.append("全部面积占比≥%g%%" % rule["min_area_pct"])
        if rule["top_n_by_area"] is not None:
            parts.append("按面积前 %d 峰（同面积按 RT 升序）" % rule["top_n_by_area"])
            duplicates = ["%s %d 组" % (r["run_label"], len(r["possible_duplicates"])) for r in runs
                          if isinstance(r.get("possible_duplicates"), list) and r["possible_duplicates"]]
            if duplicates:
                notes.append("可能重复/重叠积分：%s（经验 RT 容差 0.002 min）；top-N 可能重复计数，未自动去重；详见 possible_duplicates" % "、".join(duplicates))
        if rule["rule_label"]:
            notes.insert(0, "报告规则（用户显式选择，无通用阈值）：" + rule["rule_label"])
        notes.insert(1 if rule["rule_label"] else 0, "解析筛选参数：" + ("；".join(parts) or "不筛选"))
        basis_note = "百分比基准：%s；%s" % (
            "全部积分峰面积（of_total），筛选后不重归一" if rule["percent_basis"] == "of_total" else
            "保留峰重新归一化（renormalized），有效保留峰合计 100%", note)
        notes.append(basis_note)
        notes.append("保留峰占全部积分面积：" + "；".join("%s %.6g%%" % item for item in kept_share.items()))
        result["summary"]["basis_note"] = basis_note
    else:
        notes.append("报告规则：未设置，保留全部输入峰")
        notes.append(note)
        if p["basis"] != "area":
            notes.append("保留峰占全部积分面积：" + "；".join("%s %.6g%%" % item for item in kept_share.items()))
    if p["basis"] != "area":
        uncat_runs = [(r["run_label"], sums[r["run_label"]].get(p["unassigned_label"], 0.0),
                       totals[r["run_label"]]["assigned_value"])
                      for r in runs if sums[r["run_label"]].get(p["unassigned_label"], 0.0) > 0]
        if uncat_runs:
            notes.append("未归类面积份额：" + "；".join(
                "%s %.4g%%（已归类 %.4g%%）" % item for item in uncat_runs) + "；类别分布仅反映已归类部分")
    notes.append("area % 不等于质量分数或浓度；未应用响应因子；谱库名称仅为候选")
    result.update({"report_rule": {**rule, "resolved_similarity_scales": resolved} if rule is not None else None,
                   "excluded_peaks": excluded, "kept_share_of_total": kept_share, "figure_notes": notes})
    result["summary"]["warnings"] = result["warnings"]
    return present(result, p["merge_below_pct"], p["unassigned_label"])


def _duplicate_warnings(runs):
    return ["%s：输入峰表含 %d 组可能重复/重叠积分（经验默认值 RT 容差 0.002 min）；top-N 可能将拆分峰重复计数，未自动去重；详见 possible_duplicates" %
            (run["run_label"], len(run["possible_duplicates"]))
            for run in runs if isinstance(run.get("possible_duplicates"), list) and run["possible_duplicates"]]


def _english_notes(result):
    p = result["summary"].get("parameters", {})
    rule = result.get("report_rule")
    notes = []
    if rule is None:
        notes.append("Reporting rule: none; all input peaks retained.")
    else:
        parts = []
        if rule.get("min_similarity") is not None:
            parts.append("SI >= %g (%s scale)" % (rule["min_similarity"], rule["similarity_scale"]))
        if rule.get("min_area_pct") is not None:
            parts.append("area >= %g%% of total" % rule["min_area_pct"])
        if rule.get("top_n_by_area") is not None:
            parts.append("top %d by area (ties: RT ascending)" % rule["top_n_by_area"])
        if rule.get("rule_label"):
            notes.append("Reporting rule (user selected): " + rule["rule_label"])
        notes.append("Resolved filters: " + ("; ".join(parts) or "none") + ".")
    basis = p.get("basis")
    if basis == "area":
        notes.append("Basis: original peak areas; no percentage conversion.")
    else:
        notes.append("Percent basis: " + ("retained peaks renormalized to 100%." if rule and rule.get("percent_basis") == "renormalized" else "all integrated peak area; no renormalization after filtering."))
        notes.append("Source: " + ("computed from each run's valid input areas." if basis == "area_pct_computed" else "file-reported area percentages; missing values not imputed."))
        notes.append("Kept share of total: " + "; ".join("%s %.6g%%" % item for item in result.get("kept_share_of_total", {}).items()) + ".")
        unassigned_key = p.get("unassigned_label", "未归类")
        table_map = {row["category"]: row.get("values", {}) for row in result.get("table", [])}
        uncat_map = table_map.get(unassigned_key, {})
        uncat_runs = [(lbl, uncat_map.get(lbl, tot.get("unassigned_value", 0.0)),
                       max(0.0, tot.get("total", 0.0) - uncat_map.get(lbl, tot.get("unassigned_value", 0.0))))
                      for lbl, tot in result.get("totals", {}).items()
                      if uncat_map.get(lbl, tot.get("unassigned_value", 0.0)) > 0]
        if uncat_runs:
            notes.append("Unassigned area share: " + "; ".join(
                "%s %.4g%% (assigned %.4g%%)" % item for item in uncat_runs) + "; named classes reflect only the assigned fraction.")
    for label, rows in result.get("missing_rows", {}).items():
        if rows:
            notes.append("%s: missing %s at source rows %s; excluded from numerical contributions." % (label, basis, ", ".join(map(str, rows))))
    if rule and rule.get("min_similarity") is not None:
        skipped = [label for label, scale in rule.get("resolved_similarity_scales", {}).items()
                   if scale is None and rule.get("on_missing_similarity") == "skip_rule" and
                   any(w.startswith("警告：" + label + "：") and "已按 skip_rule" in w for w in result.get("warnings", []))]
        if skipped:
            notes.append("No SI column in %s: SI step skipped (skip_rule); SI eligibility NOT verified; other rules applied." % ", ".join(skipped))
    if any("重复/重叠" in w for w in result.get("warnings", [])):
        notes.append("Input tables flag possible duplicate/overlapping integrals; top-N may count split peaks twice; no deduplication.")
    # Source warnings without a fixed English counterpart remain verbatim evidence.
    notes.extend(w for w in result.get("warnings", []) if any(s in w for s in ("有歧义", "原始 area 不完整", "未混用")))
    notes.append("Peak area % is not mass % or concentration; no response factors applied; library names are candidates." if basis != "area" else "Peak area is not mass; no response factors applied; library names are candidates.")
    return notes


def present(result, merge_below_pct=None, unassigned_label=None):
    result = deepcopy(result)
    result.setdefault("warnings", [])
    summary = result.setdefault("summary", {})
    params = summary.setdefault("parameters", {})
    existing = params.get("merge_below_pct")
    if existing is not None and merge_below_pct is not None and existing != merge_below_pct:
        raise ValueError("峰表结果已按不同 merge_below_pct 合并，不能再次改变阈值")
    threshold = existing if existing is not None else merge_below_pct
    unassigned = unassigned_label or params.get("unassigned_label", "未归类")
    categories = list(result.get("categories", []))
    run_labels = list(result.get("totals", {}))
    table = {row["category"]: row.get("values", {}) for row in result.get("table", [])}
    merge = []
    already_merged = bool(summary.get("merged_categories"))
    if threshold is not None and run_labels and not already_merged:
        merge = [category for category in categories if category != unassigned and
                 all(table.get(category, {}).get(run, 0.0) < threshold for run in run_labels)]
    merged_label = "其他（各条件均 <%s%%）" % format(threshold, "g") if merge else None
    ordered = [category for category in categories if category not in merge and category != unassigned]
    order_index = {category: index for index, category in enumerate(categories)}
    ordered.sort(key=lambda category: (
        -math.fsum(table.get(category, {}).get(run, 0.0) for run in run_labels) / max(1, len(run_labels)),
        order_index[category]))
    if unassigned in categories and unassigned not in merge:
        ordered.append(unassigned)
    if merged_label:
        ordered.append(merged_label)
    values = {}
    for category in ordered:
        if category == merged_label:
            values[category] = {run: math.fsum(table.get(old, {}).get(run, 0.0) for old in merge)
                                for run in run_labels}
        else:
            values[category] = {run: table.get(category, {}).get(run, 0.0) for run in run_labels}
    result["categories"] = ordered
    result["table"] = [{"category": category, "values": values[category]} for category in ordered]
    # Keep per-run tables intact; average only at the explicitly selected presentation stage.
    groups = []
    for run in run_labels:
        total = result["totals"][run]
        identity = (str(total.get("condition", run)), total.get("condition_unit"))
        group = next((g for g in groups if g[0] == identity), None) if params.get("replicate_mode") == "mean" else None
        if group is None:
            group = (identity, [])
            groups.append(group)
        group[1].append(run)
    bars, chart_rows = [], []
    for identity, members in groups:
        key, n = members[0], len(members)
        duplicate = sum(str(t.get("condition", r)) == identity[0] for r, t in result["totals"].items()) > 1
        mixed_units = len({t.get("condition_unit") for t in result["totals"].values()}) > 1
        label = identity[0] + (" " + identity[1] if mixed_units and identity[1] else "") + (" (mean)" if params.get("replicate_mode") == "mean" else " (" + key + ")" if duplicate else "")
        sd = {category: stdev(values[category][r] for r in members) if n > 1 else None for category in ordered}
        bars.append({"key": key, "label": label, "condition": result["totals"][key].get("condition", key),
                     "condition_unit": identity[1], "condition_label": result["totals"][key].get("condition_label"),
                     "run_labels": members, "n": n, "sd": sd})
        chart_rows.extend([key, category, math.fsum(values[category][r] for r in members) / n] for category in ordered)
    result["bars"], result["chart_rows"] = bars, chart_rows
    summary["bars"] = bars
    summary["kept_share_of_total"] = result.get("kept_share_of_total", {})
    summary["missing_rows"] = result.get("missing_rows", {})
    summary["figure_notes"] = result.get("figure_notes", [])
    summary["figure_notes_en"] = _english_notes(result)
    result["figure_notes_en"] = summary["figure_notes_en"]
    params["merge_below_pct"] = threshold
    params.setdefault("unassigned_label", unassigned)
    summary["merged_categories"] = summary.get("merged_categories", []) if already_merged else merge
    if merge:
        warning = "展示时将 %s 合并为「%s」（经验默认值阈值；原峰表行保留）" % (
            "、".join(merge), merged_label)
        if warning not in result["warnings"]:
            result["warnings"].append(warning)
    summary["warnings"] = result["warnings"]
    if isinstance(summary.get("counts"), dict):
        summary["counts"]["categories"] = len(ordered)
    return result


def present_rows(rows, merge_below_pct, unassigned_label="未归类"):
    conditions, categories, groups = [], [], {}
    for condition, value, category in rows:
        condition_key, category = str(condition), str(category)
        if condition_key not in groups:
            conditions.append(condition_key)
            groups[condition_key] = {"condition": condition, "values": {}}
        if category not in categories:
            categories.append(category)
        values = groups[condition_key]["values"]
        values[category] = values.get(category, 0.0) + float(value)
    merged = []
    if merge_below_pct is not None:
        merged = [category for category in categories if category != unassigned_label and
                  not category.startswith("其他（各条件均 <") and
                  all(groups[condition]["values"].get(category, 0.0) < merge_below_pct for condition in conditions)]
    merged_label = "其他（各条件均 <%s%%）" % format(merge_below_pct, "g") if merged else None
    if merged_label:
        for condition in conditions:
            values = groups[condition]["values"]
            values[merged_label] = math.fsum(values.get(category, 0.0) for category in merged)
            for category in merged:
                del values[category]
        categories = [category for category in categories if category not in merged] + [merged_label]
    order_index = {category: index for index, category in enumerate(categories)}
    ordered = sorted(categories, key=lambda category: (
        2 if category == unassigned_label else 3 if category.startswith("其他（各条件均 <") else 0,
        -math.fsum(groups[condition]["values"].get(category, 0.0) for condition in conditions) /
        max(1, len(conditions)), order_index[category]))
    return ([[groups[condition]["condition"], groups[condition]["values"].get(category, 0.0), category]
             for condition in conditions for category in ordered], merged)
