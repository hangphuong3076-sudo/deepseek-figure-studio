"""Per-run category sums; never aligns peaks or infers chemical identity."""
import math
from time import perf_counter

AREA_NOTE = "峰面积百分比不等于质量分数或浓度；未应用响应因子"
DEFAULTS = {"basis": "area_pct_computed", "unassigned_label": "未归类"}
# 经验默认值：允许导出百分比逐峰四舍五入带来的 1 个百分点偏差。
SUM_TOLERANCE = 1.0


def parameters(value=None):
    if value is None:
        value = {}
    if not isinstance(value, dict) or set(value) - set(DEFAULTS):
        raise ValueError("组成参数只支持 basis、unassigned_label")
    p = {**DEFAULTS, **value}
    if p["basis"] not in ("area_pct_reported", "area_pct_computed", "area"):
        raise ValueError("basis 必须为 area_pct_reported、area_pct_computed 或 area")
    if not isinstance(p["unassigned_label"], str) or not p["unassigned_label"].strip():
        raise ValueError("unassigned_label 必须是非空字符串")
    p["unassigned_label"] = p["unassigned_label"].strip()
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
        peaks = run.get("peaks")
        if not isinstance(peaks, list):
            raise ValueError("peaks 必须是列表")
        for peak in peaks:
            if not isinstance(peak, dict):
                raise ValueError("每个 peak 必须是对象")
            if peak.get("category") is not None and not isinstance(peak["category"], str):
                raise ValueError("category 必须是字符串或 null")
            for key in ("area", "area_pct"):
                _number(peak.get(key), key)
    return {"valid": True, "parameters": p, "run_count": len(runs)}


def compose(runs, options=None):
    started = perf_counter()
    p = parameters(options)
    validate(runs, p)
    categories, sums, totals, warnings = [], {}, {}, []
    field = "area_pct" if p["basis"] == "area_pct_reported" else "area"
    for run in runs:
        label, peaks = run["run_label"], run["peaks"]
        by_category = {}
        missing, uncategorized, external = [], [], []
        total_area = math.fsum(peak["area"] for peak in peaks if peak.get("area") is not None)
        for i, peak in enumerate(peaks):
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
                missing.append(peak.get("row", i + 1))
                value = 0.0
            by_category.setdefault(category, []).append(value)
        values = {k: math.fsum(v) for k, v in by_category.items()}
        if p["basis"] == "area_pct_computed":
            values = {k: v / total_area * 100 if total_area else 0.0 for k, v in values.items()}
        total = math.fsum(values.values())
        is_pct = p["basis"] != "area"
        sum_ok = abs(total - 100) <= SUM_TOLERANCE if is_pct else None
        if is_pct and not sum_ok:
            warnings.append("%s：百分比合计 %.6g%%，不在 100±%g 个百分点内（经验默认值）；未重新归一化" % (label, total, SUM_TOLERANCE))
        if not peaks or (field == "area" and total_area == 0):
            warnings.append("%s：峰表为空或总面积为零，不能计算有效面积百分比" % label)
        if missing:
            warnings.append("%s：%d 个峰缺少 %s，未贡献数值（详见 totals.missing_value_rows）" % (label, len(missing), field))
        if uncategorized:
            warnings.append("%s：%d 个峰未归类，保留为「%s」" % (label, len(uncategorized), p["unassigned_label"]))
        if external:
            warnings.append("%s：用户标注类别「%s」可能含其他/外源条目，按原类别保留，未剔除" % (label, "、".join(external)))
        sums[label] = values
        totals[label] = {"total": total, "area": total_area, "percent_sum": total if is_pct else None,
                         "sum_to_100": sum_ok, "missing_value_rows": missing,
                         "uncategorized_rows": uncategorized, "exogenous_categories": external,
                         "peak_count": len(peaks), "condition": run.get("condition", label),
                         "condition_unit": run.get("condition_unit")}
    table = [{"category": c, "values": {r["run_label"]: sums[r["run_label"]].get(c, 0.0) for r in runs}} for c in categories]
    rows = [[r.get("condition", r["run_label"]), c, sums[r["run_label"]].get(c, 0.0)] for r in runs for c in categories]
    note = ("由每个运行的峰面积 / 该运行全部有效峰面积之和 × 100 计算；不是仪器报告百分比"
            if p["basis"] == "area_pct_computed" else "使用文件报告的峰面积百分比，不再归一化"
            if p["basis"] == "area_pct_reported" else "原始峰面积按类别求和，未转为百分比")
    return {"categories": categories, "table": table, "chart_rows": rows, "totals": totals,
            "warnings": warnings, "summary": {"template": "gcms-class-composition", "parameters": p,
                "engine_version": "ms-composition/1.0", "basis_note": note, "area_note": AREA_NOTE,
                "defaults_basis": "经验默认值：basis=area_pct_computed、空类别标签=未归类、百分比合计容差=1 个百分点",
                "percent_sum_tolerance": SUM_TOLERANCE, "cross_run_alignment": False,
                "counts": {"runs": len(runs), "categories": len(categories), "peaks": sum(len(r["peaks"]) for r in runs)},
                "warnings": warnings, "timings": {"total_s": perf_counter() - started}}}
