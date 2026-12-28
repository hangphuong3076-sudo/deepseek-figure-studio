"""Self-discovered HRMS routes. Requests and confirmation contract: docs/ms/hrms.md."""
import time
from copy import deepcopy
import numpy as np

from . import route, store
from . import spectrum as sp

# All numerical thresholds below are 经验默认值 (empirical defaults).
TEMPLATES = {
    "hrms-small-molecule": {"snr_min": 3., "noise_sigma": None, "baseline": None,
        "intensity_mode": "height", "centroid_policy": "perform", "polarity": None,
        "max_charge": 6, "tolerance_ppm": 5., "tolerance_da": .001, "min_peaks": 2,
        "max_missing": 1, "isotope_mode": "small_molecule", "averagine_carbon_per_da": .04444,
        "aggregation": "sum", "mz_bin_da": .001, "ms_level": None, "normalization": "none"},
    "hrms-intact-deconv": {"snr_min": 3., "noise_sigma": None, "baseline": None,
        "intensity_mode": "height", "centroid_policy": "perform", "polarity": None,
        "max_charge": 60, "min_charge_states": 3, "tolerance_ppm": 10., "tolerance_da": .01,
        "carrier_mass": sp.PROTON_MASS, "aggregation": "sum", "mz_bin_da": .001,
        "ms_level": None, "normalization": "none"},
    "hrms-recalibrate": {"degree": 1, "calibrants": [], "polarity": None,
        "aggregation": "sum", "mz_bin_da": .001, "ms_level": None, "normalization": "none"},
}


def _parameters(body, default):
    template = body.get("template", default)
    if not isinstance(template, str) or template not in TEMPLATES:
        raise ValueError("未知 HRMS 模板：%s" % template)
    overrides = body.get("parameters", {})
    if not isinstance(overrides, dict):
        raise ValueError("parameters 必须是对象")
    unknown = set(overrides)-set(TEMPLATES[template])
    if unknown:
        raise ValueError("模板不支持参数：%s" % "、".join(sorted(unknown)))
    p = {**TEMPLATES[template], **overrides}
    for key in ("snr_min", "noise_sigma", "baseline", "tolerance_ppm", "tolerance_da", "carrier_mass", "mz_bin_da", "averagine_carbon_per_da"):
        if key in p:
            if p[key] is None and key not in ("noise_sigma", "baseline"):
                raise ValueError("%s 不能为 null" % key)
        if key in p and p[key] is not None:
            p[key] = sp.number(p[key], key, strict=key in ("noise_sigma", "carrier_mass", "mz_bin_da", "averagine_carbon_per_da"))
    for key, minimum in (("max_charge", 1), ("min_charge_states", 2), ("min_peaks", 2), ("max_missing", 0), ("degree", 1), ("ms_level", 1)):
        if key in p and p[key] is None and key != "ms_level":
            raise ValueError("%s 不能为 null" % key)
        if key in p and p[key] is not None:
            p[key] = sp.integer(p[key], key, minimum)
    for key, choices in (("aggregation", ("sum", "mean")), ("normalization", ("none", "base_peak", "tic")),
                         ("intensity_mode", ("height", "area")), ("centroid_policy", ("perform", "require")),
                         ("isotope_mode", ("small_molecule", "averagine"))):
        if key in p and p[key] not in choices:
            raise ValueError("%s 参数无效" % key)
    if "degree" in p and p["degree"] not in (1, 2):
        raise ValueError("degree 只能为 1 或 2")
    if "calibrants" in p and not isinstance(p["calibrants"], list):
        raise ValueError("calibrants 必须是校准点列表")
    if "calibrants" in p:
        try:
            p["calibrants"] = [{key: sp.number(c[key], key, strict=True)
                                for key in ("observed_mz", "reference_mz")} for c in p["calibrants"]]
        except (KeyError, TypeError) as exc:
            raise ValueError("calibrants 每项需要 observed_mz 与 reference_mz") from exc
    return template, p


def _input(body, ctx, p):
    if "sha256" in body:
        scans = store.load(ctx["data_dir"], body["sha256"])
        if "rt_window" in body:
            if "scan_index" in body:
                raise ValueError("scan_index 与 rt_window 只能选择一个")
            source = sp.combine_scans(scans, rt_window=body["rt_window"], aggregation=p["aggregation"],
                    mz_bin_da=p["mz_bin_da"], ms_level=p["ms_level"], polarity=p["polarity"])
            source["warnings"].append("请核对导入告警：缓存模式可能来自启发式，缺失 RT 可能以 0 min 占位")
            source["total_scan_count"] = len(scans["rt_min"])
            source["rt_window"] = [float(v) for v in body["rt_window"]]
            source["rt_min"] = float(scans["rt_min"][source["scan_indices"][0]]) if source["scan_count"] == 1 else None
            return source
        index = sp.integer(body.get("scan_index", 0), "scan_index", 0)
        if index >= len(scans["rt_min"]):
            raise ValueError("scan_index 超出扫描范围")
        x, y = store.scan(scans, index)
        if not len(x):
            raise ValueError("所选扫描没有峰")
        return {"mz": x.tolist(), "intensity": y.tolist(), "centroided": bool(scans["centroided"][index]),
                "polarity": int(scans["polarity"][index]), "ms_level": int(scans["ms_level"][index]),
                "scan_indices": [index], "scan_count": 1, "total_scan_count": len(scans["rt_min"]),
                "rt_min": float(scans["rt_min"][index]), "warnings": ["缓存模式标记可能来自导入时启发式，请同时核对导入告警与仪器导出设置"]}
    if "rt_window" in body or "scan_index" in body:
        raise ValueError("选择扫描或 RT 窗口需要 sha256 缓存")
    if "mz" not in body or "intensity" not in body:
        raise ValueError("需要 sha256 或内联 mz、intensity")
    x, y = sp.arrays(body["mz"], body["intensity"])
    mode = sp.detect_mode(x, y, body.get("centroided"))
    polarity = body.get("polarity", 0)
    if polarity not in (-1, 0, 1):
        raise ValueError("polarity 只能为 -1、0 或 1")
    return {"mz": x.tolist(), "intensity": y.tolist(), "centroided": mode["centroided"],
            "mode_evidence": mode, "polarity": polarity, "scan_count": 1,
            "ms_level": sp.integer(body.get("ms_level", 1), "ms_level"),
            "warnings": [mode["rule"]] if mode["source"] == "heuristic" else []}


def _finish(result, name, template, p, source, started):
    warnings = list(dict.fromkeys([sp.EMPIRICAL]+source.get("warnings", [])+result.get("warnings", [])))
    result["source"] = source["source"]
    result["summary"] = {"template": template, "parameters": p, "engine_version": sp.ENGINE_VERSION,
        "counts": {"scans": source["scan_count"], "input_points": len(source["mz"]),
                   "peaks": len(result.get("peaks", [])), "clusters": len(result.get("clusters", [])),
                   "candidates": len(result.get("candidates", []))},
        "warnings": warnings, "timings": {"total_seconds": time.perf_counter()-started},
        "operation": name, "input": {k: source[k] for k in ("centroided", "polarity", "ms_level", "scan_indices", "mode_evidence") if k in source}}
    return result


def _prepare(body, ctx, default):
    template, p = _parameters(body, default)
    source = _input(body, ctx, p)
    request = {"template": template, "parameters": deepcopy(p)}
    if "sha256" in body:
        request["sha256"] = body["sha256"]
        selection = "rt_window" if "rt_window" in body else "scan_index"
        request[selection] = deepcopy(body.get(selection, 0))
    else:
        request.update(deepcopy({k: body[k] for k in
            ("mz", "intensity", "centroided", "polarity", "ms_level") if k in body}))
    source["source"] = {"kind": "cache" if "sha256" in body else "inline",
        "scan_indices": source.get("scan_indices", []), "rt_window": source.get("rt_window"),
        "rt_min": source.get("rt_min"), "request": request}
    if "sha256" in body:
        source["source"]["sha256"] = body["sha256"]
    if p["polarity"] is None:
        p["polarity"] = source["polarity"]
    elif p["polarity"] not in (-1, 1):
        raise ValueError("参数 polarity 必须为 1 或 -1")
    elif p["polarity"] != source["polarity"]:
        source["warnings"].append("已使用用户显式指定的极性覆盖输入元数据")
    return template, p, source


def _centroid(source, p):
    if p.get("centroid_policy") not in ("perform", "require"):
        raise ValueError("centroid_policy 只能为 perform 或 require")
    if not source["centroided"] and p["centroid_policy"] == "require":
        raise ValueError("该步骤需要质心谱；请先调用 hrms/centroid 或确认 centroid_policy=perform")
    return sp.centroid(source["mz"], source["intensity"], centroided=source["centroided"],
                       snr_min=p["snr_min"], noise_sigma=p["noise_sigma"], baseline=p["baseline"],
                       intensity_mode=p["intensity_mode"])


@route("hrms/validate")
def validate(body, ctx):
    started = time.perf_counter()
    template, p, source = _prepare(body, ctx, "hrms-small-molecule")
    x, y = sp.arrays(source["mz"], source["intensity"])
    errors, warnings = [], []
    if p["polarity"] == 0:
        errors.append("缺少极性；电荷与解卷积分析前请指定 polarity")
    if not source["centroided"]:
        warnings.append("输入为轮廓谱；同位素、电荷及分子式步骤之前需要质心化")
        if p.get("centroid_policy") == "require":
            errors.append("当前 centroid_policy=require，轮廓谱必须先质心化")
    noise = None
    if "snr_min" in p:
        noise = sp.estimate_noise(y, source["centroided"], p["noise_sigma"], p["baseline"])
        warnings.extend(noise["warnings"])
        if p["snr_min"] > 0 and noise["sigma"] == 0:
            errors.append("噪声为零，正 S/N 门限无法应用；请提供 noise_sigma 或显式设 snr_min=0")
    if "tolerance_ppm" in p and p["tolerance_ppm"] == p["tolerance_da"] == 0:
        errors.append("ppm 与 Da 容差不能同时为零")
    if template == "hrms-intact-deconv" and p["max_charge"] < p["min_charge_states"]:
        errors.append("max_charge 小于所需连续电荷态数，无法形成阶梯")
    if template == "hrms-recalibrate" and len(p["calibrants"]) < p["degree"]+1:
        errors.append("校准点不足：一次至少2点，二次至少3点")
    elif template == "hrms-recalibrate" and len({c["observed_mz"] for c in p["calibrants"]}) < p["degree"]+1:
        errors.append("互异校准点不足，无法拟合指定次数")
    else:
        warnings.append("未提供独立质量校准验证，不能将分辨率视为质量准确度")
    estimate = None
    if not source["centroided"]:
        # Cheap preflight: estimate FWHM for the strongest sampled apex only.
        i = int(np.argmax(y))
        half = float((y[i]+np.quantile(y, .2))/2)
        left = np.flatnonzero(y[:i] <= half)
        right = np.flatnonzero(y[i+1:] <= half)
        if len(left) and len(right):
            width = x[i+1+right[0]]-x[left[-1]]
            estimate = float(x[i]/width) if width > 0 else None
    else:
        warnings.append("质心峰表无法重建 FWHM，分辨率估计为空")
    result = {"valid": not errors, "blocking_errors": errors, "warnings": warnings,
              "centroided": source["centroided"], "polarity": p["polarity"],
              "noise": noise,
              "mz_range": [float(x[0]), float(x[-1])], "resolving_power_estimate": estimate,
              "scan_count": source.get("total_scan_count", source["scan_count"]),
              "selected_scan_count": source["scan_count"], "units": {"mz": "Th", "rt": "min"},
              "templates": TEMPLATES, "confirmation_parameters": p}
    return _finish(result, "validate", template, p, source, started)


@route("hrms/spectrum")
def spectrum(body, ctx):
    started = time.perf_counter()
    template, p, source = _prepare(body, ctx, "hrms-small-molecule")
    result = {**source, "intensity": sp.normalize(source["intensity"], p["normalization"]),
              "normalization": p["normalization"]}
    return _finish(result, "spectrum", template, p, source, started)


@route("hrms/centroid")
def centroid(body, ctx):
    started = time.perf_counter()
    template, p, source = _prepare(body, ctx, "hrms-small-molecule")
    if "snr_min" not in p:
        raise ValueError("质心化需要 small-molecule 或 intact-deconv 模板")
    result = _centroid(source, p)
    result["mz"] = [peak["mz"] for peak in result["peaks"]]
    result["intensity"] = [peak["intensity"] for peak in result["peaks"]]
    return _finish(result, "centroid", template, p, source, started)


@route("hrms/peaks")
def peaks(body, ctx):
    started = time.perf_counter()
    template, p, source = _prepare(body, ctx, "hrms-small-molecule")
    if template != "hrms-small-molecule":
        raise ValueError("峰表步骤需要 hrms-small-molecule 模板")
    result = _centroid(source, p)
    clusters = sp.isotope_clusters(result["peaks"], max_charge=p["max_charge"],
        tolerance_ppm=p["tolerance_ppm"], tolerance_da=p["tolerance_da"], min_peaks=p["min_peaks"],
        max_missing=p["max_missing"], polarity=p["polarity"], mode=p["isotope_mode"],
        averagine_carbon_per_da=p["averagine_carbon_per_da"])
    result.update(peaks=clusters["peaks"], clusters=clusters["clusters"],
                  warnings=result["warnings"]+clusters["warnings"], peak_list_schema="hrms-peaks/1")
    return _finish(result, "peaks", template, p, source, started)


@route("hrms/deconvolve")
def deconvolve(body, ctx):
    started = time.perf_counter()
    template, p, source = _prepare(body, ctx, "hrms-intact-deconv")
    if template != "hrms-intact-deconv":
        raise ValueError("解卷积步骤需要 hrms-intact-deconv 模板")
    prepared = _centroid(source, p)
    result = sp.deconvolve(prepared["peaks"], polarity=p["polarity"], max_charge=p["max_charge"],
        min_charge_states=p["min_charge_states"], tolerance_ppm=p["tolerance_ppm"],
        tolerance_da=p["tolerance_da"], carrier_mass=p["carrier_mass"])
    result.update(peaks=prepared["peaks"], noise=prepared["noise"],
                  warnings=result["warnings"]+prepared["warnings"])
    return _finish(result, "deconvolve", template, p, source, started)


@route("hrms/recalibrate")
def recalibrate(body, ctx):
    started = time.perf_counter()
    template, p, source = _prepare(body, ctx, "hrms-recalibrate")
    if template != "hrms-recalibrate":
        raise ValueError("重校准步骤需要 hrms-recalibrate 模板")
    result = sp.recalibrate(source["mz"], source["intensity"], calibrants=p["calibrants"], degree=p["degree"])
    result["centroided"] = source["centroided"]
    return _finish(result, "recalibrate", template, p, source, started)
