"""HTTP route contract and confirmation gate; no UI or shared-file changes."""
import json
from functools import lru_cache, wraps
from pathlib import Path
from time import perf_counter

import numpy as np

from . import route, store
from . import chromatography as gc


def _endpoint(name):
    def decorate(fn):
        @route("gcms/" + name)
        @wraps(fn)
        def wrapped(body, ctx):
            tick = perf_counter()
            try:
                template = body.get("template", "gcms-product-screen")
                p = gc.parameters(template, body.get("parameters", {}))
                if name != "validate" and body.get("confirmed") is not True:
                    result = {"requires_confirmation": True,
                              "warnings": ["请核对模板、全部经验默认值及采集信息后提交 confirmed=true"]}
                else:
                    result = fn(body, ctx, p)
                counts = result.pop("_counts", {})
                warnings = result.get("warnings", [])
                result["summary"] = {
                    "template": template,
                    "parameters": {**p, "request": {k: v for k, v in body.items()
                                                      if k not in ("parameters", "template", "confirmed")}},
                    "engine_version": gc.ENGINE_VERSION, "counts": counts,
                    "warnings": warnings,
                    "defaults_basis": "所有工作流阈值、窗口、容差与图表上限均为经验默认值 (empirical defaults)，需用户确认",
                    "timings": {"total_s": perf_counter()-tick},
                }
                if "query_mode_resolved" in result:
                    result["summary"]["parameters"].update({k: result[k] for k in
                        ("query_mode_resolved", "query_mode_evidence", "spectrum_bin_da", "spectrum_bin_source", "noise_threshold")})
                if name == "integrate":
                    result["summary"]["parameters"]["baseline"] = body.get("baseline", "linear")
                return result
            except (KeyError, TypeError, IndexError) as exc:
                raise ValueError("GC-MS 请求缺少字段或字段结构无效：%s" % exc) from exc
        return wrapped
    return decorate


def _load(body, ctx, p, *, centroid=False):
    scans = store.load(ctx["data_dir"], body["sha256"])
    check = gc.validate(scans, p, require_centroid=centroid)
    if not check["valid"]:
        raise ValueError("；".join(check["errors"]))
    return scans, check["warnings"]


def _signal(scans, p):
    return gc.chromatogram(scans, kind=p["kind"], ions=p["ions"],
                           tolerance=p["tolerance"], tolerance_unit=p["tolerance_unit"])


_PEAK_PARAM_KEYS = (
    "kind", "ions", "tolerance", "tolerance_unit", "smooth_window", "smooth_order",
    "baseline_method", "baseline_lambda", "baseline_p", "baseline_iterations",
    "min_snr", "min_prominence", "min_distance_min", "boundary_fraction", "noise_range_min",
)


@lru_cache(maxsize=16)
def _cached_process(resolved_dir, sha256, mtime_ns, size, param_key):
    scans = store.load(resolved_dir, sha256)
    p = json.loads(param_key)
    return gc.detect_peaks(scans["rt_min"], _signal(scans, p), p=p)


def _process(scans, p, ctx=None, sha256=None):
    if ctx and sha256:
        try:
            resolved = str(Path(ctx["data_dir"]).resolve())
            cache_file = Path(resolved) / "ms_cache" / (sha256 + ".npz")
            st = cache_file.stat()
            key = json.dumps({k: p[k] for k in _PEAK_PARAM_KEYS}, sort_keys=True)
            cached = _cached_process(resolved, sha256, st.st_mtime_ns, st.st_size, key)
            return {
                **cached,
                "peaks": [{**pk, "warnings": list(pk["warnings"])} for pk in cached["peaks"]],
                "warnings": list(cached["warnings"]),
            }
        except OSError:
            pass
    return gc.detect_peaks(scans["rt_min"], _signal(scans, p), p=p)


def _chart(rt, result, limit):
    indices = np.arange(len(rt))
    if len(rt) > limit:
        chosen = {0, len(rt)-1}
        # Preserve raw and corrected extrema; full arrays stay server-side for integration.
        keys = ("raw", "corrected") if limit >= 6 else ("raw",)
        for bucket in np.array_split(indices[1:-1], max(1, (limit-2)//(2*len(keys)))):
            if len(bucket):
                for key in keys:
                    y = result[key][bucket]
                    chosen.update((int(bucket[np.argmin(y)]), int(bucket[np.argmax(y)])))
        indices = np.array(sorted(chosen))
    return {"columns": ["rt_min", "raw", "smoothed", "baseline", "corrected"],
            "rows": np.column_stack([rt[indices]] + [result[k][indices] for k in
                                     ("raw", "smoothed", "baseline", "corrected")]).tolist(),
            "decimated": len(indices) < len(rt), "total_scans": len(rt)}


def _page(rows, body, limit):
    offset = gc.integer(body.get("offset", 0), "offset")
    return rows[offset:offset+limit], (offset+limit if offset+limit < len(rows) else None)


@_endpoint("validate")
def validate(body, ctx, p):
    scans = store.load(ctx["data_dir"], body["sha256"])
    operation = body.get("operation", "peaks")
    if operation not in ("chromatogram", "peaks", "spectrum", "integrate", "ri", "quant", "series", "compare-reference"):
        raise ValueError("未知预检目标 operation")
    check = gc.validate(scans, p, require_centroid=operation == "spectrum")
    if operation == "integrate":
        try:
            gc.integration_bounds(scans["rt_min"], body["start_min"], body["end_min"])
            if body.get("baseline", "linear") not in ("linear", "als", "none"):
                raise ValueError("baseline 只能为 linear/als/none")
            if "peak_id" in body:
                gc.integer(body["peak_id"], "peak_id")
        except (ValueError, KeyError) as exc:
            check["errors"].append("人工积分参数无效：" + str(exc))
    if operation == "ri" or (operation == "series" and p["alignment_axis"] == "ri"):
        if not body.get("alkanes"):
            check["errors"].append("缺少用户正构烷烃标样 alkanes")
        else:
            try:
                gc.retention_index([], body["alkanes"], method=p["ri_method"], dead_time_min=body.get("dead_time_min"))
            except (ValueError, KeyError, TypeError) as exc:
                check["errors"].append("烷烃标样无效：" + str(exc))
    if operation == "quant":
        if not body.get("quantification"):
            check["errors"].append("缺少定量方式、内标或校准数据 quantification")
        else:
            q = body["quantification"]
            if not isinstance(q, dict):
                raise ValueError("quantification 必须是对象")
            mode = q.get("mode")
            required = {"area_percent": ("areas",),
                        "istd": ("areas", "istd_area", "istd_concentration", "response_factor", "concentration_unit"),
                        "calibration": ("concentrations", "responses", "model", "concentration_unit")}
            if mode not in required or any(k not in q for k in required.get(mode, ())):
                check["errors"].append("定量数据缺少模式、内标响应因子、浓度单位或校准字段")
    check["warnings"].append("预检仅读缓存和元数据；采集单位、温度程序与标样适用性仍须依据仪器记录确认")
    check["valid"] = not check["errors"]
    check["requires_confirmation"] = True
    check["_counts"] = {"scans": check["scan_count"], "points": check["point_count"]}
    return check


@_endpoint("chromatogram")
def chromatogram(body, ctx, p):
    scans, warnings = _load(body, ctx, p)
    raw = _signal(scans, p)
    smoothed = gc.smooth(raw, window=p["smooth_window"], order=p["smooth_order"])
    baseline = gc.baseline(smoothed, method=p["baseline_method"], lam=p["baseline_lambda"],
                           p=p["baseline_p"], iterations=p["baseline_iterations"])
    return {"chart": _chart(scans["rt_min"], {"raw": raw, "smoothed": smoothed,
                    "baseline": baseline, "corrected": raw-baseline}, p["max_points"]),
            "kind": p["kind"], "warnings": warnings,
            "_counts": {"scans": len(raw), "mass_points": len(scans["mz"])}}


@_endpoint("peaks")
def peaks(body, ctx, p):
    scans, warnings = _load(body, ctx, p)
    result = _process(scans, p, ctx, body["sha256"])
    page, next_offset = _page(result["peaks"], body, p["max_peaks"])
    return {"peaks": page, "next_offset": next_offset,
            "chart": _chart(scans["rt_min"], result, p["max_points"]),
            "area_unit": "输入强度×min", "noise_sigma": result["noise_sigma"],
            "noise_definition": result["noise_definition"],
            "warnings": warnings+result["warnings"],
            "_counts": {"scans": len(scans["rt_min"]), "peaks": len(result["peaks"]), "returned_peaks": len(page)}}


@_endpoint("spectrum")
def spectrum(body, ctx, p):
    scans, warnings = _load(body, ctx, p, centroid=True)
    if ("peak_id" in body) == ("rt_min" in body):
        raise ValueError("须且只能给出 peak_id 或 rt_min")
    if "peak_id" in body:
        found = _process(scans, p, ctx, body["sha256"])
        peak_id = gc.integer(body["peak_id"], "peak_id")
        if peak_id >= len(found["peaks"]):
            raise ValueError("指定 peak_id 不存在，请先执行 gcms/peaks")
        peak = found["peaks"][peak_id]
        apex, start, end = (peak[k] for k in ("apex_index", "start_index", "end_index"))
        warnings += found["warnings"]+peak["warnings"]
    else:
        rt = gc.number(body["rt_min"], "rt_min")
        if not scans["rt_min"][0] <= rt <= scans["rt_min"][-1]:
            raise ValueError("指定 RT 超出采集范围")
        apex = int(np.argmin(np.abs(scans["rt_min"]-rt)))
        start, end = max(0, apex-p["apex_scans"]), min(len(scans["rt_min"])-1, apex+p["apex_scans"])
        # Use the same detected peak boundaries as peak_id: local apex windows
        # subtract the analyte itself when a peak spans more than a few scans.
        found = _process(scans, p, ctx, body["sha256"])
        containing = [peak for peak in found["peaks"] if peak["start_index"] <= apex <= peak["end_index"]]
        if containing:
            peak = min(containing, key=lambda row: abs(row["apex_index"]-apex))
            start, end = peak["start_index"], peak["end_index"]
            warnings += peak["warnings"]
        else:
            warnings.append("指定 RT 未落入检出峰，使用局部侧翼背景；可能扣除宽峰信号，请核对")
    out = gc.peak_spectrum(scans, apex=apex, start=start, end=end, apex_scans=p["apex_scans"],
                           background_scans=p["background_scans"], background_gap_scans=p["background_gap_scans"],
                           bin_da=p["spectrum_bin_da"] if "spectrum_bin_da" in body.get("parameters", {}) else None,
                           centroid_confirmed=p["centroid_confirmed"], query_mode=p["query_mode"],
                           min_relative_intensity=p["spectrum_min_rel"])
    total = len(out["query_peaks"])
    if total > p["max_points"]:
        # Keep strongest bins, then restore mass order for library.match(query_peaks=...).
        out["query_peaks"] = sorted(sorted(out["query_peaks"], key=lambda row: row[1], reverse=True)[:p["max_points"]])
        warnings.append("质谱点数超出图表上限，仅保留最强离子；库匹配前请核对截断影响")
    out.update({"rt_min": float(scans["rt_min"][apex]), "apex_index": apex,
                "background_boundary_indices": [start, end],
                "omitted_points": total-len(out["query_peaks"]),
                "_counts": {"spectrum_points": total, "returned_points": len(out["query_peaks"])}})
    out["warnings"] = warnings+out["warnings"]
    return out


@_endpoint("integrate")
def integrate(body, ctx, p):
    scans, warnings = _load(body, ctx, p)
    gc.integration_bounds(scans["rt_min"], body["start_min"], body["end_min"])
    if body.get("baseline", "linear") not in ("linear", "als", "none"):
        raise ValueError("baseline 只能为 linear/als/none")
    raw = _signal(scans, p)
    detected = _process(scans, p, ctx, body["sha256"])
    original = None
    if "peak_id" in body:
        peak_id = gc.integer(body["peak_id"], "peak_id")
        if peak_id >= len(detected["peaks"]):
            raise ValueError("指定 peak_id 不存在，请先执行 gcms/peaks")
        original = detected["peaks"][peak_id]
    out = gc.integrate_peak(scans["rt_min"], raw, start_min=body["start_min"], end_min=body["end_min"],
                            baseline_mode=body.get("baseline", "linear"), p=p, detected=detected)
    out["original"] = original
    out["warnings"] = warnings + out["warnings"]
    out["_counts"] = {"scans": len(raw), "window_scans": out["chart"]["total_scans"],
                      "detected_peaks": len(detected["peaks"])}
    return out


@_endpoint("compare-reference")
def compare_reference(body, ctx, p):
    from .gcms_reference import compare
    scans, warnings = _load(body, ctx, p)
    processed = _process(scans, p, ctx, body["sha256"])
    result = compare(processed["peaks"], body["reference_peaks"], p["rt_tolerance_min"])
    result["_counts"] = result["summary"]["counts"]
    result["warnings"] = warnings + processed["warnings"] + result["warnings"]
    result["area_unit"] = "输入强度×min"
    result["ratio_direction"] = "engine/reference"
    result["assignment"] = result["summary"]["parameters"]["assignment"]
    return result


@_endpoint("ri")
def ri(body, ctx, p):
    values = gc.vector(body["rt_min"], "rt_min")
    if len(values) > p["max_points"]:
        raise ValueError("RI 输入超出图表上限，请分批提交")
    indices = gc.retention_index(values, body["alkanes"], method=p["ri_method"], dead_time_min=body.get("dead_time_min"))
    return {"rt_min": values.tolist(), "ri": indices, "method": p["ri_method"],
            "warnings": (["部分峰不在标样范围内，RI 返回 null，不外推"] if None in indices else [])
                       + ["RI 仅在匹配柱相与温度条件下用于辅助判断，不构成产物鉴定"],
            "_counts": {"peaks": len(values), "alkanes": len(body["alkanes"])}}


@_endpoint("quant")
def quant(body, ctx, p):
    q = body["quantification"]
    if not isinstance(q, dict):
        raise ValueError("quantification 必须是对象")
    for key in ("areas", "concentrations", "responses", "unknown_responses"):
        if key in q and len(q[key]) > p["max_points"]:
            raise ValueError("定量数组超出图表上限，请分批提交")
    if q["mode"] != "area_percent" and (not isinstance(q.get("concentration_unit"), str) or not q["concentration_unit"].strip()):
        raise ValueError("必须明确给出浓度单位 concentration_unit")
    out = gc.quantify(mode=q["mode"], data=q)
    out["_counts"] = {"calibration_points": len(q.get("concentrations", [])), "areas": len(q.get("areas", []))}
    return out


@_endpoint("series")
def series(body, ctx, p):
    runs = body["runs"]
    if not isinstance(runs, list) or not runs:
        raise ValueError("series 要求非空 runs，每个样品包含 sample 与 sha256")
    labels = [r["sample"] for r in runs]
    if any(not isinstance(label, str) or not label.strip() for label in labels) or len(set(labels)) != len(labels):
        raise ValueError("样品名必须是唯一非空字符串")
    all_peaks, warnings, counts = [], [], []
    for run in runs:
        scans, scan_warnings = _load(run, ctx, p)
        result = _process(scans, p)
        detected = result["peaks"]
        if p["alignment_axis"] == "ri":
            values = gc.retention_index([peak["rt_min"] for peak in detected], run["alkanes"],
                                        method=p["ri_method"], dead_time_min=run.get("dead_time_min"))
            for peak, value in zip(detected, values):
                peak["ri"] = value
        all_peaks.append(detected)
        warnings += [run["sample"]+"："+w for w in scan_warnings+result["warnings"]]
        counts.append({"sample": run["sample"], "scans": len(scans["rt_min"]), "peaks": len(detected)})
    out = gc.align_series(all_peaks, tolerance=p["alignment_tolerance"], axis=p["alignment_axis"])
    total = len(out["aligned_peaks"])
    page, next_offset = _page(out["aligned_peaks"], body, p["max_peaks"])
    out.update({"samples": labels, "aligned_peaks": page, "next_offset": next_offset,
                "alignment_axis": p["alignment_axis"], "sample_counts": counts,
                "_counts": {"samples": len(runs), "aligned_peaks": total, "returned_peaks": len(page)}})
    out["warnings"] = warnings+out["warnings"]
    return out
