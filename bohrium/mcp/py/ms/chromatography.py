"""GC-MS calculations. RT/area units: min and input intensity * min.

All numerical workflow choices are empirical defaults, not instrument settings.
Definitions and verified sources: docs/references/ms/gcms.md.
"""
import numpy as np
from scipy import sparse
from scipy.integrate import trapezoid
from scipy.signal import find_peaks, savgol_filter
from scipy.sparse.linalg import spsolve
from scipy.stats import norm


ENGINE_VERSION = "gcms/1.2.0"
# 经验默认值 (empirical defaults); users must confirm the resolved parameter set.
# No universal minimum RT separation: prominence selects resolved maxima; a
# user-specified distance can deliberately suppress narrow neighboring peaks.
_COMMON = dict(kind="tic", ions=[], tolerance=0.5, tolerance_unit="Da",
               smooth_window=7, smooth_order=2, baseline_method="als",
               baseline_lambda=10000000.0, baseline_p=0.001, baseline_iterations=10,
               min_snr=5.0, min_prominence=0.0, min_distance_min=0.0,
               boundary_fraction=0.01, noise_range_min=None,
               apex_scans=2, background_scans=3, background_gap_scans=2,
               spectrum_bin_da=0.1, query_mode="auto", spectrum_min_rel=0.001,
               centroid_confirmed=False,
               alignment_tolerance=0.1, alignment_axis="rt", ri_method="programmed",
               max_points=2000, max_peaks=200, rt_tolerance_min=0.05)
TEMPLATES = {
    "gcms-product-screen": dict(_COMMON),
    "gcms-istd-quant": dict(_COMMON, kind="eic", ions=[], tolerance=0.5),
    "gcms-ri-calibration": dict(_COMMON, min_snr=10.0),
}


def number(value, name, minimum=None, strict=False):
    if isinstance(value, (bool, str)):
        raise ValueError(name + " 必须是有限数值")
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError(name + " 必须是有限数值") from exc
    if not np.isfinite(result) or (minimum is not None and
            (result <= minimum if strict else result < minimum)):
        raise ValueError(name + " 超出允许范围")
    return result


def integer(value, name, minimum=0):
    result = number(value, name, minimum)
    if result != int(result):
        raise ValueError(name + " 必须是整数")
    return int(result)


def vector(value, name):
    try:
        out = np.asarray(value, dtype=float)
    except (ValueError, TypeError) as exc:
        raise ValueError(name + " 必须是一维有限数值数组") from exc
    if out.ndim != 1 or not np.all(np.isfinite(out)):
        raise ValueError(name + " 必须是一维有限数值数组")
    return out


def parameters(template, overrides):
    if template not in TEMPLATES:
        raise ValueError("未知 GC-MS 模板：" + str(template))
    if not isinstance(overrides, dict) or set(overrides) - set(_COMMON):
        raise ValueError("GC-MS 参数必须是对象，且不能包含未知字段")
    p = {**TEMPLATES[template], **overrides}
    if p["query_mode"] not in ("auto", "nominal", "exact"):
        raise ValueError("query_mode 只能为 auto/nominal/exact")
    p["spectrum_min_rel"] = number(p["spectrum_min_rel"], "spectrum_min_rel", 0)
    if p["spectrum_min_rel"] >= 1:
        raise ValueError("spectrum_min_rel 必须小于 1；0 表示禁用残差阈值")
    if p["kind"] not in ("tic", "bpc", "eic") or p["tolerance_unit"] not in ("Da", "ppm"):
        raise ValueError("kind 只能为 tic/bpc/eic；tolerance_unit 只能为 Da/ppm")
    p["ions"] = vector(p["ions"], "ions").tolist()
    if any(x <= 0 for x in p["ions"]):
        raise ValueError("提取离子 m/z 必须大于零")
    for k in ("tolerance", "min_snr", "min_prominence", "min_distance_min", "alignment_tolerance", "rt_tolerance_min"):
        p[k] = number(p[k], k, 0)
    for k in ("baseline_lambda", "spectrum_bin_da"):
        p[k] = number(p[k], k, 0, strict=True)
    p["baseline_p"] = number(p["baseline_p"], "baseline_p", 0, strict=True)
    p["boundary_fraction"] = number(p["boundary_fraction"], "boundary_fraction", 0, strict=True)
    if p["baseline_p"] >= 1 or p["boundary_fraction"] >= 0.5:
        raise ValueError("baseline_p 必须小于 1；boundary_fraction 必须小于 0.5")
    for k in ("smooth_window", "smooth_order", "apex_scans", "background_gap_scans"):
        p[k] = integer(p[k], k)
    for k in ("baseline_iterations", "background_scans", "max_peaks"):
        p[k] = integer(p[k], k, 1)
    p["max_points"] = integer(p["max_points"], "max_points", 4)
    if p["max_points"] > 100000 or p["max_peaks"] > 1000:
        raise ValueError("图表输出上限：max_points≤100000，max_peaks≤1000")
    w = p["smooth_window"]
    if w and (w % 2 == 0 or w <= p["smooth_order"]):
        raise ValueError("平滑窗口须为大于多项式阶数的奇数，或设为 0 禁用")
    if p["baseline_method"] not in ("als", "none"):
        raise ValueError("baseline_method 只能为 als/none")
    if p["alignment_axis"] not in ("rt", "ri") or p["ri_method"] not in ("programmed", "isothermal"):
        raise ValueError("对齐轴或保留指数方法无效")
    if not isinstance(p["centroid_confirmed"], bool):
        raise ValueError("centroid_confirmed 必须是布尔值")
    if p["noise_range_min"] is not None:
        r = vector(p["noise_range_min"], "noise_range_min")
        if len(r) != 2 or r[0] >= r[1]:
            raise ValueError("噪声区间须为递增的两个时间值")
        p["noise_range_min"] = r.tolist()
    return p


def validate(scans, p, *, require_centroid=False):
    """No smoothing, peak search or scan expansion in the pre-check."""
    rt, mz = scans["rt_min"], scans["mz"]
    errors, warnings = [], []
    if len(rt) < 3 or np.any(np.diff(rt) <= 0):
        errors.append("至少需要三个严格递增保留时间的扫描，单位须为 min")
    if not len(mz) or np.any(mz <= 0):
        errors.append("扫描不含有效正 m/z")
    if np.any(scans["ms_level"] != 1):
        errors.append("GC-MS 计算只接受 MS1；请先选择 MS1 数据")
    if p["smooth_window"] > len(rt):
        errors.append("平滑窗口大于扫描数，请减小或禁用")
    if p["kind"] == "eic" and not p["ions"]:
        errors.append("EIC 必须明确给出 ions 与质量容差")
    if p["kind"] == "eic" and len(mz):
        if any(x < mz.min() or x > mz.max() for x in p["ions"]):
            warnings.append("部分提取离子在采集质量范围之外，可能得到零信号")
    if np.any(scans["polarity"] == 0):
        warnings.append("采集极性未知；不会推测离子模式")
    if len(np.unique(scans["polarity"])) > 1:
        warnings.append("数据含多种极性，当前色谱会汇总所有扫描，请先核对")
    if not np.all(scans["centroided"]):
        warnings.append("存在轮廓或质心状态未确认扫描；色谱按存储点求和，非质量轴积分")
        if require_centroid and not p["centroid_confirmed"]:
            errors.append("库查询质谱要求质心数据；请先质心化或依据仪器记录明确确认质心状态")
    if len(rt) > 2 and not np.allclose(np.diff(rt), np.median(np.diff(rt)), rtol=0.01, atol=0):
        warnings.append("扫描间隔不均匀；SG 与 ALS 按扫描序号运行，面积与宽度仍用实际时间")
    if np.any(np.diff(scans["offsets"]) == 0):
        warnings.append("存在空扫描，TIC/BPC/EIC 记为零")
    return {"valid": not errors, "errors": errors, "warnings": warnings,
            "scan_count": len(rt), "point_count": len(mz),
            "mass_range": [float(mz.min()), float(mz.max())] if len(mz) else None,
            "rt_range_min": [float(rt.min()), float(rt.max())],
            "polarities": np.unique(scans["polarity"]).tolist(),
            "centroided": bool(np.all(scans["centroided"])), "units": {"rt": "min", "mass": "m/z"}}


def chromatogram(scans, *, kind, ions, tolerance, tolerance_unit):
    """Vectorized ragged reduction. EIC windows form a union (no double count)."""
    n = len(scans["rt_min"])
    ids = np.repeat(np.arange(n), np.diff(scans["offsets"]))
    mz, y = scans["mz"], scans["intensity"]
    if kind == "eic":
        ions = vector(ions, "ions")
        tolerance = number(tolerance, "tolerance", 0)
        if not len(ions) or np.any(ions <= 0) or tolerance_unit not in ("Da", "ppm"):
            raise ValueError("EIC 离子或容差单位无效")
        selected = np.zeros(len(mz), dtype=bool)
        for ion in ions:
            width = tolerance if tolerance_unit == "Da" else ion * tolerance * 1e-6
            selected |= np.abs(mz - ion) <= width
        return np.bincount(ids[selected], weights=y[selected], minlength=n)
    if kind == "tic":
        return np.bincount(ids, weights=y, minlength=n)
    if kind == "bpc":
        result = np.zeros(n)
        np.maximum.at(result, ids, y)
        return result
    raise ValueError("未知色谱类型")


def smooth(y, *, window, order):
    if window == 0:
        return y.copy()
    if window % 2 == 0 or window <= order or window > len(y):
        raise ValueError("SG 窗口须为大于阶数且不超过扫描数的奇数")
    return savgol_filter(y, window, order, mode="interp")


def baseline(y, *, method, lam, p, iterations):
    """Asymmetric least squares: sum w(y-z)^2 + lambda sum (Delta²z)^2."""
    if method == "none":
        return np.zeros_like(y)
    if method != "als" or len(y) < 3 or lam <= 0 or not 0 < p < 1 or iterations < 1:
        raise ValueError("ALS 基线参数无效")
    d = sparse.diags([np.ones(len(y)-2), -2*np.ones(len(y)-2), np.ones(len(y)-2)],
                     [0, 1, 2], shape=(len(y)-2, len(y)), format="csc")
    penalty = lam * (d.T @ d)
    weights = np.ones(len(y))
    for _ in range(iterations):
        z = spsolve(sparse.diags(weights, format="csc") + penalty, weights * y)
        weights = np.where(y > z, p, 1-p)
    return z


def noise_sigma(y):
    """Robust white Gaussian sigma = MAD(first differences)/(Phi^-1(.75)*sqrt(2))."""
    if len(y) < 3:
        raise ValueError("噪声估计区间至少需要三个扫描")
    diff = np.diff(y)
    return float(np.median(np.abs(diff - np.median(diff))) / (norm.ppf(0.75) * np.sqrt(2)))


def _crossing(rt, y, apex, bound, level):
    step = 1 if bound > apex else -1
    for j in range(apex + step, bound + step, step):
        k = j-step
        if y[j] <= level < y[k]:
            return float(rt[j] + (rt[k]-rt[j]) * (level-y[j]) / (y[k]-y[j]))
    return None


def _peak_metrics(rt, signal, corrected, apex, left, right, sigma, peak_id, cutoff):
    half_l = _crossing(rt, signal, apex, left, signal[apex]*0.5)
    half_r = _crossing(rt, signal, apex, right, signal[apex]*0.5)
    low_l = _crossing(rt, signal, apex, left, signal[apex]*0.05)
    low_r = _crossing(rt, signal, apex, right, signal[apex]*0.05)
    flags = []
    if signal[left] > cutoff or signal[right] > cutoff:
        flags.append("边界截断或邻峰重叠，面积与峰形可能有偏")
    tailing = ((low_r-low_l)/(2*(rt[apex]-low_l))
               if low_l is not None and low_r is not None and rt[apex] > low_l else None)
    if tailing is None:
        flags.append("未获得两侧 5% 峰高交点，无法计算 USP 对称因子")
    return {"id": peak_id, "apex_index": apex, "start_index": left, "end_index": right,
            "rt_min": float(rt[apex]), "start_min": float(rt[left]), "end_min": float(rt[right]),
            "height": float(signal[apex]),
            "area": float(trapezoid(corrected[left:right+1], rt[left:right+1])),
            "fwhm_min": half_r-half_l if half_l is not None and half_r is not None else None,
            "snr": float(signal[apex]/sigma) if sigma > 0 else None,
            "noise_sigma": sigma, "tailing_usp": float(tailing) if tailing is not None else None,
            "resolution_next": None, "warnings": flags}


def detect_peaks(rt, raw, *, p):
    rt, raw = vector(rt, "rt_min"), vector(raw, "intensity")
    if len(rt) != len(raw) or len(rt) < 3 or np.any(np.diff(rt) <= 0):
        raise ValueError("色谱须有至少三个严格递增时间与等长强度")
    filtered = smooth(raw, window=p["smooth_window"], order=p["smooth_order"])
    base = baseline(filtered, method=p["baseline_method"], lam=p["baseline_lambda"],
                    p=p["baseline_p"], iterations=p["baseline_iterations"])
    corrected, signal = raw-base, filtered-base
    noise_values = corrected
    if p["noise_range_min"] is not None:
        a, b = p["noise_range_min"]
        noise_values = corrected[(rt >= a) & (rt <= b)]
    sigma = noise_sigma(noise_values)
    threshold = max(p["min_prominence"], p["min_snr"] * sigma, np.finfo(float).eps * max(1, float(np.max(np.abs(raw)))))
    candidates, _ = find_peaks(signal, height=threshold, prominence=threshold)
    # Enforce distance in actual RT rather than a median sampling interval.
    selected = []
    for apex in sorted(candidates, key=lambda i: signal[i], reverse=True):
        if all(abs(rt[apex]-rt[j]) >= p["min_distance_min"] for j in selected):
            selected.append(int(apex))
    selected.sort()
    valleys = [int(a + np.argmin(signal[a:b+1])) for a, b in zip(selected, selected[1:])]
    peaks = []
    for i, apex in enumerate(selected):
        left_limit = valleys[i-1] if i else 0
        right_limit = valleys[i] if i < len(valleys) else len(rt)-1
        cutoff = max(p["boundary_fraction"] * signal[apex], sigma)
        left, right = apex, apex
        while left > left_limit and signal[left] > cutoff:
            left -= 1
        while right < right_limit and signal[right] > cutoff:
            right += 1
        # Integrate unsmoothed, signed baseline-corrected signal to avoid clipping noise bias.
        peaks.append(_peak_metrics(rt, signal, corrected, apex, left, right, sigma, len(peaks), cutoff))
    for a, b in zip(peaks, peaks[1:]):
        if a["fwhm_min"] and b["fwhm_min"]:
            a["resolution_next"] = 1.18*(b["rt_min"]-a["rt_min"])/(a["fwhm_min"]+b["fwhm_min"])
    return {"peaks": peaks, "raw": raw, "smoothed": filtered, "baseline": base,
            "corrected": corrected, "noise_sigma": sigma,
            "noise_definition": "一阶差分 MAD / (标准正态 75% 分位数 × √2)；S/N=平滑后基线校正峰高/原始噪声σ，非药典峰峰噪声",
            "warnings": (["噪声为零，S/N 返回 null，不表示已验证的检出限"] if sigma == 0 else [])
                        + ["峰面积为强度×min；邻峰按谷底分割，未进行共洗脱解卷积"]}


def peak_spectrum(scans, *, apex, start, end, apex_scans, background_scans,
                  background_gap_scans, bin_da, centroid_confirmed,
                  query_mode="auto", min_relative_intensity=0.001):
    n = len(scans["rt_min"])
    apex, start, end = (integer(x, name) for x, name in ((apex, "apex"), (start, "start"), (end, "end")))
    if not 0 <= start <= apex <= end < n:
        raise ValueError("峰质谱扫描范围无效")
    apex_scans = integer(apex_scans, "apex_scans")
    background_scans = integer(background_scans, "background_scans", 1)
    background_gap_scans = integer(background_gap_scans, "background_gap_scans")
    if query_mode not in ("auto", "nominal", "exact"):
        raise ValueError("query_mode 只能为 auto/nominal/exact")
    min_relative_intensity = number(min_relative_intensity, "spectrum_min_rel", 0)
    if min_relative_intensity >= 1:
        raise ValueError("spectrum_min_rel 必须小于 1")
    fg = np.arange(max(start, apex-apex_scans), min(end, apex+apex_scans)+1)
    bg = np.r_[np.arange(max(0, start-background_gap_scans-background_scans), max(0, start-background_gap_scans)),
               np.arange(min(n, end+1+background_gap_scans), min(n, end+1+background_gap_scans+background_scans))]
    if not len(bg):
        raise ValueError("无可用侧翼背景扫描；请减小窗口或选择有背景的峰")
    chosen = np.r_[fg, bg]
    if not centroid_confirmed and not np.all(scans["centroided"][chosen]):
        raise ValueError("峰质谱库查询需要已确认的质心数据；请先质心化或明确确认")
    evidence = query_mode_evidence(scans, chosen)
    resolved = ("nominal" if evidence["nominal_grid"] else "exact") if query_mode == "auto" else query_mode
    explicit_bin = bin_da is not None
    bin_da = number(bin_da, "spectrum_bin_da", 0, strict=True) if explicit_bin else (1.0 if resolved == "nominal" else None)
    if explicit_bin:
        resolved = "nominal" if bin_da == 1.0 else "exact"
    def points(indices):
        slices = [slice(*scans["offsets"][i:i+2]) for i in indices]
        return np.concatenate([scans["mz"][s] for s in slices]), np.concatenate([scans["intensity"][s] for s in slices])
    fm, fy = points(fg)
    bm, by = points(bg)
    # Unit bins have half-open edges [n-.5,n+.5); retain legacy round for other grids.
    masses = np.r_[fm, bm]
    all_bins = masses if bin_da is None else (np.floor(masses+0.5) if bin_da == 1.0 else np.rint(masses/bin_da))
    bins, inverse = np.unique(all_bins, return_inverse=True)
    foreground = np.bincount(inverse[:len(fm)], weights=fy, minlength=len(bins))/len(fg)
    background = np.bincount(inverse[len(fm):], weights=by, minlength=len(bins))/len(bg)
    net = np.maximum(foreground-background, 0)
    threshold = float(net.max(initial=0)*min_relative_intensity)
    positive = net > 0
    keep = positive & (net >= threshold)
    output_mz = bins if bin_da is None or bin_da == 1.0 else bins*bin_da
    return {"query_peaks": np.column_stack((output_mz[keep], net[keep])).tolist(),
            "unfiltered_query_peaks": np.column_stack((output_mz[positive], net[positive])).tolist(),
            "query_mode_resolved": resolved, "query_mode_evidence": evidence,
            "spectrum_bin_da": bin_da, "spectrum_bin_source": "explicit" if explicit_bin else "query_mode",
            "noise_threshold": {"method": "relative_to_net_base_peak", "min_relative_intensity": min_relative_intensity,
                                "base_peak": float(net.max(initial=0)), "absolute_intensity": threshold,
                                "removed_positive_bins": int(np.count_nonzero(positive & ~keep)),
                                "removed_intensity": float(net[positive & ~keep].sum()),
                                "basis": "阈值=净谱基峰×min_relative_intensity；0.001为经验默认值，非检出限，0可禁用"},
            "foreground_indices": fg.tolist(), "background_indices": bg.tolist(),
            "negative_bins_clipped": int(np.count_nonzero(foreground < background)),
            "centroided": True,
            "warnings": ["质谱为扫描均值减侧翼背景均值，负值截为零；共洗脱组分未解卷积"]}


def query_mode_evidence(scans, indices):
    """Empirical dense unit-grid check; never uses names, hits or peak scores."""
    count = near = gaps = unit_gaps = duplicate_scans = empty_scans = 0
    for i in np.unique(indices):
        mz = scans["mz"][slice(*scans["offsets"][i:i+2])]
        count += len(mz)
        near += int(np.count_nonzero(np.abs(mz-np.floor(mz+0.5)) <= 0.25))
        diff = np.diff(mz)
        gaps += len(diff)
        unit_gaps += int(np.count_nonzero((diff >= 0.8) & (diff <= 1.2)))
        duplicate_scans += int(len(np.unique(np.floor(mz+0.5))) != len(mz))
        empty_scans += int(not len(mz))
    near_fraction = near/count if count else 0.0
    unit_fraction = unit_gaps/gaps if gaps else 0.0
    return {"scan_count": len(np.unique(indices)), "point_count": count,
            "within_integer_0_25_fraction": near_fraction, "unit_spacing_fraction": unit_fraction,
            "duplicate_nominal_bin_scans": duplicate_scans, "empty_scans": empty_scans,
            "nominal_grid": bool(count and gaps and near_fraction >= 0.95 and unit_fraction >= 0.9
                                 and duplicate_scans == 0 and empty_scans == 0),
            "rule": "经验规则：前景和背景扫描中 ≥95% 点距整数≤0.25 Da、≥90% 相邻间距在0.8–1.2 Da、每扫描每整数箱至多一点且无空扫描；否则 exact"}


def integration_bounds(rt, start_min, end_min):
    start = number(start_min, "start_min")
    end = number(end_min, "end_min")
    if not rt[0] <= start < end <= rt[-1]:
        raise ValueError("积分边界须在采集范围内且 start_min < end_min")
    selected = np.flatnonzero((rt >= start) & (rt <= end))
    if len(selected) < 3:
        raise ValueError("积分边界内至少需要三个实测扫描点")
    return start, end, selected


def integrate_peak(rt, raw, *, start_min, end_min, baseline_mode, p, detected):
    start, end, selected = integration_bounds(rt, start_min, end_min)
    if baseline_mode not in ("linear", "als", "none"):
        raise ValueError("baseline 只能为 linear/als/none")
    filtered = detected["smoothed"]
    if baseline_mode == "linear":
        endpoints = np.interp([start, end], rt, raw)
        base = endpoints[0] + (rt-start)/(end-start)*(endpoints[1]-endpoints[0])
    elif baseline_mode == p["baseline_method"]:
        base = detected["baseline"]
    else:
        base = baseline(filtered, method=baseline_mode, lam=p["baseline_lambda"],
                        p=p["baseline_p"], iterations=p["baseline_iterations"])
    corrected = raw-base
    noise_values = corrected
    if p["noise_range_min"] is not None:
        a, b = p["noise_range_min"]
        noise_values = corrected[(rt >= a) & (rt <= b)]
    sigma = noise_sigma(noise_values)
    # Include exact user bounds by linear interpolation, without extrapolation.
    x = np.unique(np.r_[start, rt[selected], end])
    y, smooth_y, z = (np.interp(x, rt, v) for v in (raw, filtered, base))
    signal = smooth_y-z
    # Apex remains an acquired scan, while the two integration edges may be interpolated.
    apex_scan = int(selected[np.argmax((filtered-base)[selected])])
    apex = int(np.searchsorted(x, rt[apex_scan]))
    cutoff = max(p["boundary_fraction"]*signal[apex], sigma)
    peak = _peak_metrics(x, signal, y-z, apex, 0, len(x)-1, sigma, None, cutoff)
    peak.update(apex_index=apex_scan, start_index=int(selected[0]), end_index=int(selected[-1]),
                manual=True, bounds_source="user", baseline_method=baseline_mode)
    within = [r for r in detected["peaks"] if start <= r["rt_min"] <= end]
    if len(within) > 1:
        peak["warnings"].append("用户窗口含多个检出峰；面积为窗口总净面积，未解卷积或分配给单一组分")
    following = next((r for r in detected["peaks"] if r["rt_min"] > end), None)
    if following and peak["fwhm_min"] and following["fwhm_min"]:
        peak["resolution_next"] = 1.18*(following["rt_min"]-peak["rt_min"])/(following["fwhm_min"]+peak["fwhm_min"])
    if sigma == 0:
        peak["warnings"].append("噪声为零，S/N 返回 null，不表示已验证的检出限")
    return {"peak": peak,
            "chart": {"rt": x.tolist(), "raw": y.tolist(), "baseline": z.tolist(), "corrected": (y-z).tolist(),
                      "columns": ["rt_min", "raw", "smoothed", "baseline", "corrected"],
                      "rows": np.column_stack((x, y, smooth_y, z, y-z)).tolist(),
                      "decimated": False, "total_scans": len(selected)},
            "baseline": baseline_mode, "area_unit": "输入强度×min",
            "noise_definition": detected["noise_definition"],
            "warnings": peak["warnings"] + ["人工积分使用用户边界；原始信号减基线后带符号梯形积分，不修改缓存或原检出峰；面积不是浓度"]}


def retention_index(rt_min, alkanes, *, method, dead_time_min):
    rt = vector(rt_min, "rt_min")
    if method not in ("programmed", "isothermal"):
        raise ValueError("RI 方法只能为 programmed/isothermal")
    if not isinstance(alkanes, list) or len(alkanes) < 2:
        raise ValueError("至少需要两个用户实测正构烷烃")
    carbon = np.array([integer(a["carbon"], "carbon", 1) for a in alkanes])
    times = np.array([number(a["rt_min"], "alkane.rt_min", 0) for a in alkanes])
    if np.any(np.diff(carbon) != 1) or np.any(np.diff(times) <= 0):
        raise ValueError("正构烷烃须按碳数连续递增且保留时间严格递增")
    if method == "isothermal":
        dead = number(dead_time_min, "dead_time_min", 0)
        if np.any(times <= dead) or np.any(rt <= dead):
            raise ValueError("等温 Kovats 指数要求扣除死时间后的保留时间为正")
        times, rt = np.log(times-dead), np.log(rt-dead)
    values = np.interp(rt, times, carbon*100.0)
    return [float(v) if times[0] <= t <= times[-1] else None for v, t in zip(values, rt)]


def quantify(*, mode, data):
    if mode == "area_percent":
        areas = vector(data["areas"], "areas")
        if not len(areas) or np.any(areas < 0) or areas.sum() <= 0:
            raise ValueError("面积归一化要求非负且总和大于零的峰面积")
        return {"area_percent": (areas/areas.sum()*100).tolist(),
                "warnings": ["面积百分比不是摩尔分数、质量分数或法拉第效率；不同化合物响应不同"]}
    if mode == "istd":
        areas = vector(data["areas"], "areas")
        ai = number(data["istd_area"], "istd_area", 0, strict=True)
        ci = number(data["istd_concentration"], "istd_concentration", 0, strict=True)
        rf = number(data["response_factor"], "response_factor", 0, strict=True)
        if np.any(areas < 0):
            raise ValueError("面积必须非负")
        return {"concentration": (areas/ai*ci/rf).tolist(),
                "response_factor_definition": "RF=(A分析物/C分析物)/(A内标/C内标)",
                "concentration_unit": data["concentration_unit"],
                "warnings": ["内标响应因子由用户标样确定；未包含稀释、回收率与系统误差"]}
    if mode != "calibration":
        raise ValueError("定量模式只能为 area_percent/istd/calibration")
    x, y = vector(data["concentrations"], "concentrations"), vector(data["responses"], "responses")
    model = data["model"]
    if model not in ("linear", "origin") or len(x) != len(y) or len(x) < 3 or len(np.unique(x)) < 2 or np.any(x < 0):
        raise ValueError("校准须为 linear/origin，至少三个非负浓度点且至少两个不同浓度")
    design = np.column_stack((x, np.ones(len(x)))) if model == "linear" else x[:, None]
    coeff = np.linalg.lstsq(design, y, rcond=None)[0]
    slope, intercept = float(coeff[0]), float(coeff[1]) if model == "linear" else 0.0
    if slope <= 0:
        raise ValueError("定量校准斜率必须为正")
    fitted = slope*x+intercept
    residuals = y-fitted
    sse = float(residuals @ residuals)
    sst = float(np.sum((y-y.mean())**2))
    sigma_residual = float(np.sqrt(sse/(len(x)-design.shape[1])))
    sigma = sigma_residual if data.get("response_sigma") is None else number(data["response_sigma"], "response_sigma", 0)
    query = vector(data.get("unknown_responses", []), "unknown_responses")
    predicted = (query-intercept)/slope
    warnings = ["LOD/LOQ 为 ICH σ/斜率估计，须用低浓度样本验证；残差仅反映噪声与拟合散布，不含系统误差"]
    if len(np.unique(x)) < 5:
        warnings.append("校准浓度水平少于 ICH 建议的五个，尚不足以说明方法学线性验证完成")
    if sigma == 0:
        warnings.append("响应标准差为零；LOD/LOQ 数学估计为零，不表示实际零检出限")
    if np.any((predicted < x.min()) | (predicted > x.max())):
        warnings.append("未知样品结果超出校准浓度范围，属于外推")
    return {"model": model, "slope": slope, "intercept": intercept,
            "r_squared": 1-sse/sst if sst > 0 else None,
            "r_squared_definition": "1-SSE/Σ(y-均值)²；包括过原点模型，可能为负",
            "residual_sigma": sigma_residual, "response_sigma": sigma,
            "sigma_source": "calibration_residuals" if data.get("response_sigma") is None else "user_supplied",
            "lod": 3.3*sigma/slope, "loq": 10*sigma/slope,
            "fitted": fitted.tolist(), "residuals": residuals.tolist(),
            "concentration": predicted.tolist(), "concentration_unit": data["concentration_unit"],
            "warnings": warnings}


def align_series(runs, *, tolerance, axis):
    """Deterministic nearest reference grouping; one peak per sample per group."""
    tolerance = number(tolerance, "alignment_tolerance", 0)
    if axis not in ("rt", "ri"):
        raise ValueError("对齐轴须为 rt/ri")
    key = "rt_min" if axis == "rt" else "ri"
    groups, assignments = [], []
    for sample, peaks in enumerate(runs):
        for peak in sorted(peaks, key=lambda p: p["area"], reverse=True):
            value = peak.get(key)
            if value is None:
                raise ValueError("RI 对齐要求每个峰被烷烃标样范围覆盖")
            possible = [(abs(value-g["reference"]), i) for i, g in enumerate(groups)
                        if sample not in g["members"] and abs(value-g["reference"]) <= tolerance]
            if possible:
                _, target = min(possible)
            else:
                target = len(groups)
                groups.append({"reference": value, "members": {}})
            groups[target]["members"][sample] = peak
            if len(possible) > 1:
                assignments.append({"sample_index": sample, "peak_id": peak["id"],
                                    "warning": "多个参考峰在容差内，已取最近值；对齐有歧义"})
    table = []
    for group in sorted(groups, key=lambda g: g["reference"]):
        members = group["members"]
        table.append({"id": len(table), "reference": float(group["reference"]),
                      "present": [i in members for i in range(len(runs))],
                      "areas": [members[i]["area"] if i in members else None for i in range(len(runs))],
                      "rt_min": [members[i]["rt_min"] if i in members else None for i in range(len(runs))],
                      "peak_ids": [members[i]["id"] if i in members else None for i in range(len(runs))]})
    return {"aligned_peaks": table, "ambiguities": assignments,
            "warnings": ["按样本输入顺序建立固定 RT/RI 参考；未检出记 absent/null，不等于化学上不存在"]}
