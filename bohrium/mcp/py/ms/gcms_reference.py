"""One-run reference comparison; no cross-run alignment or identification."""
from time import perf_counter

import numpy as np
from scipy.optimize import linear_sum_assignment

from . import chromatography as gc


def distribution(values):
    values = np.asarray([v for v in values if v is not None], dtype=float)
    if not len(values):
        return {"n": 0, "median": None, "q1": None, "q3": None, "iqr": None, "min": None, "max": None}
    q1, median, q3 = np.percentile(values, [25, 50, 75])
    return {"n": len(values), "median": float(median), "q1": float(q1), "q3": float(q3),
            "iqr": float(q3-q1), "min": float(values.min()), "max": float(values.max())}


def compare(engine_peaks, reference_peaks, rt_tolerance_min=0.05):
    """Maximum-cardinality one-to-one RT assignment, then minimum total |ΔRT|.

    Unmatched dummy cost dominates the sum of valid RT distances. Ratios are
    engine/reference; no fitted scale is applied to the product result.
    """
    started = perf_counter()
    tolerance = gc.number(rt_tolerance_min, "rt_tolerance_min", 0)
    if not isinstance(reference_peaks, list) or any(not isinstance(r, dict) for r in reference_peaks):
        raise ValueError("reference_peaks 必须是参考峰对象数组")
    reference = []
    for row in reference_peaks:
        out = dict(row)
        out["rt_min"] = gc.number(row["rt_min"], "reference.rt_min", 0)
        for field in ("area", "height"):
            out[field] = None if row.get(field) is None else gc.number(row[field], "reference."+field, 0)
        reference.append(out)
    er = np.array([gc.number(r["rt_min"], "engine.rt_min", 0) for r in engine_peaks])
    rr = np.array([r["rt_min"] for r in reference])
    distances = np.abs(rr[:, None]-er[None, :])
    assignments = {}
    if len(rr) and len(er):
        penalty = (len(rr)+1) * (tolerance+1)
        cost = np.full((len(rr), len(er)+len(rr)), penalty)
        cost[:, :len(er)] = np.where(distances <= tolerance, distances, penalty*2)
        rows, cols = linear_sum_assignment(cost)
        assignments = {int(r): int(c) for r, c in zip(rows, cols) if c < len(er) and distances[r, c] <= tolerance}
    matches = []
    for i, ref in enumerate(reference):
        peak = engine_peaks[assignments[i]] if i in assignments else None
        def ratio(field):
            return float(peak[field]/ref[field]) if peak is not None and ref[field] and peak.get(field) is not None else None
        matches.append({"reference_index": i, "reference": ref, "engine_peak": peak,
            "delta_rt_min": float(peak["rt_min"]-ref["rt_min"]) if peak is not None else None,
            "area_ratio": ratio("area"), "height_ratio": ratio("height"),
            "engine_candidates_within_tolerance": int(np.count_nonzero(distances[i] <= tolerance))})
    unmatched_ref = [row for row in matches if row["engine_peak"] is None]
    used = set(assignments.values())
    unmatched_engine = [p for i, p in enumerate(engine_peaks) if i not in used]
    stats = {"reference_peaks": len(reference), "engine_peaks": len(engine_peaks),
        "matched": len(assignments), "reference_matched_fraction": len(assignments)/len(reference) if reference else None,
        "delta_rt_min": distribution([r["delta_rt_min"] for r in matches]),
        "abs_delta_rt_min": distribution([abs(r["delta_rt_min"]) for r in matches if r["delta_rt_min"] is not None]),
        "area_ratio": distribution([r["area_ratio"] for r in matches]),
        "height_ratio": distribution([r["height_ratio"] for r in matches]),
        "unmatched_reference": len(unmatched_ref), "unmatched_engine": len(unmatched_engine)}
    warnings = ["参考名称仅为 GCMSsolution NIST 检索结果（用户导出），不作为本引擎鉴定",
                "面积比与峰高比为引擎/参考；面积单位不同，未自动换算；面积百分比不代表质量分数或浓度",
                "RT 一对一匹配不等于化合物一致；共洗脱拆分、基线与积分边界差异须人工核对"]
    return {"matches": matches, "unmatched_reference": unmatched_ref, "unmatched_engine": unmatched_engine,
        "statistics": stats, "warnings": warnings,
        "summary": {"parameters": {"rt_tolerance_min": tolerance, "ratio_direction": "engine/reference",
            "assignment": "maximum-cardinality-then-minimum-absolute-rt", "defaults_basis": "经验默认值"},
            "counts": {k: stats[k] for k in ("reference_peaks", "engine_peaks", "matched", "unmatched_reference", "unmatched_engine")},
            "warnings": warnings, "timings": {"total_s": perf_counter()-started}}}
