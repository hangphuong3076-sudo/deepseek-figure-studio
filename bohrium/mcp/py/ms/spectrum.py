"""HRMS numerical operations, numpy/scipy only.

Defaults are empirical (经验默认值), not instrument specifications. See
docs/ms/hrms.md and docs/references/ms/hrms.md for equations and limitations.
"""
import math
import numpy as np

ENGINE_VERSION = "hrms/1.0.0"
# NIST carbon isotope table, rounded as requested; not neutron mass.
C13_SPACING = 1.0033548
# NIST CODATA 2022 proton mass in u (see reference document).
PROTON_MASS = 1.0072764665789
EMPIRICAL = "阈值、容差、模式启发式与模板参数为经验默认值，需用户确认；不是仪器规格"


def number(value, name, minimum=0., strict=False):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("%s 必须是有限数值" % name) from exc
    if not np.isfinite(value) or (value <= minimum if strict else value < minimum):
        raise ValueError("%s 超出允许范围" % name)
    return value


def integer(value, name, minimum=1):
    n = number(value, name, minimum)
    if n != int(n) or isinstance(value, bool):
        raise ValueError("%s 必须是整数" % name)
    return int(n)


def arrays(mz, intensity):
    try:
        x, y = np.asarray(mz, dtype=float), np.asarray(intensity, dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("m/z 与强度必须是数值数组") from exc
    if x.ndim != 1 or y.ndim != 1 or len(x) != len(y) or not len(x):
        raise ValueError("m/z 与强度必须是等长非空一维数组")
    if not np.isfinite(x).all() or not np.isfinite(y).all() or np.any(x <= 0) or np.any(y < 0):
        raise ValueError("m/z 必须为正有限值，强度必须为非负有限值")
    order = np.argsort(x, kind="stable")
    x, y = x[order], y[order]
    if np.any(np.diff(x) <= 0):
        raise ValueError("同一扫描 m/z 必须互异；请先合并重复点")
    return x, y


def detect_mode(mz, intensity, centroided=None):
    x, y = arrays(mz, intensity)
    if centroided is not None:
        if not isinstance(centroided, (bool, np.bool_)):
            raise ValueError("centroided 必须为布尔值")
        return {"centroided": bool(centroided), "source": "metadata", "rule": "使用明确的质心/轮廓元数据"}
    from scipy.signal import find_peaks
    d = np.diff(x)
    regularity = float(np.mean((d >= .5 * np.median(d)) & (d <= 1.5 * np.median(d)))) if len(d) else 0.
    correlation = float(np.corrcoef(y[:-1], y[1:])[0, 1]) if len(y) > 2 and np.std(y[:-1]) > 0 and np.std(y[1:]) > 0 else 0.
    maxima_fraction = len(find_peaks(y)[0]) / len(y)
    profile = len(x) >= 16 and regularity >= .8 and correlation >= .5 and maxima_fraction < .25
    return {"centroided": not profile, "source": "heuristic", "rule":
            "经验规则：至少16点、≥80%步长在中位步长的0.5–1.5倍、相邻强度相关≥0.5且局部峰比例<0.25则为轮廓，否则暂作质心；必须人工确认",
            "regularity": regularity, "neighbor_correlation": correlation, "maxima_fraction": maxima_fraction}


def estimate_noise(intensity, centroided, noise_sigma=None, baseline=None):
    y = np.asarray(intensity, dtype=float)
    if not len(y) or y.ndim != 1 or not np.isfinite(y).all() or np.any(y < 0):
        raise ValueError("噪声估计需要非负有限强度数组")
    # Gaussian MAD factor; first differences have variance 2 sigma^2.
    b = float(np.quantile(y, .2)) if baseline is None and not centroided else 0. if baseline is None else number(baseline, "baseline")
    if noise_sigma is not None:
        sigma, method = number(noise_sigma, "noise_sigma", strict=True), "user_sigma"
    elif not centroided:
        diff = np.diff(y)
        sigma = float(np.median(np.abs(diff - np.median(diff))) / (.6744897501960817 * np.sqrt(2))) if len(diff) else 0.
        method = "first_difference_mad"
    else:
        lower = y[y <= np.median(y)]
        sigma = float(np.median(np.abs(lower - np.median(lower))) / .6744897501960817)
        method = "centroid_lower_half_mad_empirical"
    return {"sigma": sigma, "baseline": b, "method": method,
            "warnings": (["质心峰表不包含基线噪声，低强度半数 MAD 仅为经验代理；建议提供 noise_sigma"] if centroided and noise_sigma is None else []) +
                        (["噪声估计为零，S/N 不可估；请提供正的 noise_sigma"] if sigma == 0 else []),
            "uncertainty_scope": "仅描述加性噪声；不包含峰形、基线、校准与仪器系统误差"}


def _snr(height, noise):
    return float(max(height, 0) / noise["sigma"]) if noise["sigma"] > 0 else None


def centroid(mz, intensity, *, centroided, snr_min, noise_sigma=None, baseline=None,
             intensity_mode="height"):
    x, y = arrays(mz, intensity)
    snr_min = number(snr_min, "snr_min")
    if intensity_mode not in ("height", "area"):
        raise ValueError("intensity_mode 只能为 height 或 area")
    mode = detect_mode(x, y, centroided)
    noise = estimate_noise(y, mode["centroided"], noise_sigma, baseline)
    if snr_min > 0 and noise["sigma"] == 0:
        raise ValueError("噪声为零，无法应用 S/N 门限；请提供 noise_sigma 或显式设 snr_min=0")
    if mode["centroided"]:
        if intensity_mode == "area":
            raise ValueError("已有质心谱无法恢复峰面积；请使用原始强度 height")
        peaks = [{"mz": float(a), "intensity": float(b), "height": float(max(b-noise["baseline"], 0)),
                  "snr": _snr(b-noise["baseline"], noise), "fwhm": None, "resolving_power": None}
                 for a, b in zip(x, y) if b > noise["baseline"] and
                 (snr_min == 0 or b-noise["baseline"] >= snr_min * noise["sigma"])]
    else:
        peaks = []
        yy = np.maximum(y - noise["baseline"], 0.)
        from scipy.signal import find_peaks
        # Empirical prominence gate prevents noisy shoulders becoming peaks.
        indices, _ = find_peaks(yy, prominence=snr_min*noise["sigma"])
        minima = np.r_[0, find_peaks(-yy)[0], len(y)-1]
        for i in indices:
            # Fit in local coordinates, stable at large m/z and narrow peaks.
            a, b, c = np.polyfit(x[i-1:i+2] - x[i], yy[i-1:i+2], 2)
            delta = -b / (2*a) if a < 0 else 0.
            delta = float(np.clip(delta, x[i-1]-x[i], x[i+1]-x[i]))
            apex = float(x[i]+delta)
            height = float(a*delta**2+b*delta+c)
            if height <= 0 or height < snr_min*noise["sigma"]:
                continue
            half = height/2
            left, right = i, i
            while left > 0 and yy[left] > half:
                left -= 1
            while right < len(y)-1 and yy[right] > half:
                right += 1
            width = None
            if left < i < right and yy[left] <= half and yy[right] <= half:
                xl = np.interp(half, yy[left:left+2], x[left:left+2])
                xr = np.interp(half, yy[right-1:right+1][::-1], x[right-1:right+1][::-1])
                width = float(xr-xl)
            lo = int(minima[np.searchsorted(minima, i)-1])
            hi = int(minima[np.searchsorted(minima, i)])
            area = float(np.sum((yy[lo:hi]+yy[lo+1:hi+1])*np.diff(x[lo:hi+1])/2))
            peaks.append({"mz": apex, "intensity": height if intensity_mode == "height" else area,
                          "height": height, "area": area, "snr": _snr(height, noise),
                          "fwhm": width, "resolving_power": apex/width if width and width > 0 else None})
    return {"peaks": peaks, "centroided": True, "input_mode": mode, "noise": noise,
            "intensity_mode": intensity_mode, "warnings": noise["warnings"] +
            (["模式由经验启发式推断，请人工确认"] if mode["source"] == "heuristic" else [])}


def isotope_clusters(peaks, *, max_charge, tolerance_ppm, tolerance_da, min_peaks,
                     max_missing, polarity, mode="small_molecule", averagine_carbon_per_da=.04444):
    """Spacing candidates with shared membership; never assert an absent mono peak."""
    max_charge = integer(max_charge, "max_charge")
    min_peaks = integer(min_peaks, "min_peaks", 2)
    max_missing = integer(max_missing, "max_missing", 0)
    ppm, da = number(tolerance_ppm, "tolerance_ppm"), number(tolerance_da, "tolerance_da")
    if ppm == da == 0:
        raise ValueError("同位素容差至少一项必须为正")
    if polarity not in (-1, 1):
        raise ValueError("同位素电荷赋值需要明确 polarity=1 或 -1")
    if mode not in ("small_molecule", "averagine"):
        raise ValueError("同位素模式只能为 small_molecule 或 averagine")
    carbon_per_da = number(averagine_carbon_per_da, "averagine_carbon_per_da", strict=True)
    if not peaks:
        return {"peaks": [], "clusters": [], "warnings": []}
    x, _ = arrays([p["mz"] for p in peaks], [p["intensity"] for p in peaks])
    peaks = [dict(p, cluster_ids=[], charge_candidates=[]) for p in sorted(peaks, key=lambda p: p["mz"])]
    clusters = []
    for z in range(1, max_charge+1):
        spacing = C13_SPACING/z
        nexts, previous = {}, set()
        for i, a in enumerate(x):
            for gap in range(1, max_missing+2):
                target = a+gap*spacing
                tol = max(da, target*ppm*1e-6)
                lo = np.searchsorted(x, target-tol, side="left")
                hi = np.searchsorted(x, target+tol, side="right")
                options = [j for j in range(max(i+1, lo), hi)]
                if options:
                    j = min(options, key=lambda k: abs(x[k]-target))
                    nexts[i] = (j, gap, float((x[j]-target)/target*1e6), len(options)>1)
                    previous.add(j)
                    break
        for start in sorted(set(nexts)-previous):
            members, orders, errors, ambiguous_link = [start], [0], [], False
            i = start
            while i in nexts:
                j, gap, error, ambiguous = nexts[i]
                members.append(j)
                orders.append(orders[-1]+gap)
                errors.append(error)
                ambiguous_link |= ambiguous
                i = j
            if len(members) < min_peaks:
                continue
            hypotheses = []
            for shift in range(max_missing+1):
                mono = float(x[start]-shift*spacing)
                if mono <= 0:
                    continue
                hypothesis = {"missing_leading": shift, "monoisotopic_mz": mono}
                if mode == "averagine":
                    # Empirical carbon-only averagine proxy, not elemental fitting.
                    lam = max(mono*z*carbon_per_da*.0107, 1e-12)
                    k = np.asarray(orders)+shift
                    logs = k*np.log(lam)-np.array([math.lgamma(v+1) for v in k])
                    predicted = np.exp(logs-logs.max())
                    observed = np.array([peaks[j]["intensity"] for j in members])
                    hypothesis["score"] = float(np.dot(observed, predicted)/(np.linalg.norm(observed)*np.linalg.norm(predicted))) if np.linalg.norm(observed) else 0.
                hypotheses.append(hypothesis)
            cluster = {"id": "iso-%d" % (len(clusters)+1), "charge": polarity*z,
                       "peak_indices": members, "isotope_orders_from_first": orders,
                       "spacing_da": spacing, "spacing_errors_ppm": errors,
                       "monoisotopic_candidates": hypotheses, "ambiguous": True,
                       "ambiguous_link": ambiguous_link, "mode": mode,
                       "status": "候选：仅间距不足以证明元素组成或单同位素峰"}
            clusters.append(cluster)
            for j in members:
                peaks[j]["cluster_ids"].append(cluster["id"])
                if polarity*z not in peaks[j]["charge_candidates"]:
                    peaks[j]["charge_candidates"].append(polarity*z)
    for p in peaks:
        p["charge"] = p["charge_candidates"][0] if len(p["charge_candidates"]) == 1 else None
        p["ambiguous"] = len(p["charge_candidates"]) != 1 or len(p["cluster_ids"]) > 1
    return {"peaks": peaks, "clusters": clusters, "warnings":
            ["同位素簇为间距候选，允许重叠；首个观测峰不保证为单同位素峰"] +
            (["averagine 使用经验碳数/Da 与碳同位素 Poisson 近似，不是完整元素模型，不适用于任意小分子"] if mode == "averagine" else [])}


def deconvolve(peaks, *, polarity, max_charge, min_charge_states, tolerance_ppm,
               tolerance_da, carrier_mass=PROTON_MASS):
    if polarity not in (-1, 1):
        raise ValueError("解卷积需要明确 polarity=1 或 -1")
    max_charge = integer(max_charge, "max_charge")
    minimum = integer(min_charge_states, "min_charge_states", 2)
    ppm, da = number(tolerance_ppm, "tolerance_ppm"), number(tolerance_da, "tolerance_da")
    carrier = number(carrier_mass, "carrier_mass", strict=True)
    if ppm == da == 0:
        raise ValueError("解卷积容差至少一项必须为正")
    if not peaks:
        return {"candidates": [], "warnings": ["没有可解卷积的峰"]}
    x, y = arrays([p["mz"] for p in peaks], [p["intensity"] for p in peaks])
    # Vectorised neutral-mass hypotheses; sorted windows avoid quadratic scan.
    charges = np.tile(np.arange(1, max_charge+1), len(x))
    indices = np.repeat(np.arange(len(x)), max_charge)
    masses = (x[indices]-polarity*carrier)*charges
    valid = masses > 0
    masses, charges, indices = masses[valid], charges[valid], indices[valid]
    order = np.argsort(masses)
    masses, charges, indices = masses[order], charges[order], indices[order]
    candidates, seen = [], set()
    for seed in masses:
        tol = max(da, seed*ppm*1e-6)
        lo = np.searchsorted(masses, seed-tol)
        hi = np.searchsorted(masses, seed+tol, side="right")
        choices = {}
        for k in range(lo, hi):
            z = int(charges[k])
            if z not in choices or abs(masses[k]-seed) < abs(masses[choices[z]]-seed):
                choices[z] = k
        zs = sorted(choices)
        if len(zs) < minimum or len(set(int(indices[k]) for k in choices.values())) != len(zs):
            continue
        # Require an actual contiguous charge ladder, not unrelated mass matches.
        runs, current = [], []
        for z in zs:
            if current and z != current[-1]+1:
                runs.append(current)
                current = []
            current.append(z)
        runs.append(current)
        for run in runs:
            if len(run) < minimum:
                continue
            ks = [choices[z] for z in run]
            key = tuple((int(indices[k]), int(charges[k])) for k in ks)
            if key in seen:
                continue
            seen.add(key)
            values = masses[ks]
            weights = y[indices[ks]]
            mean = float(np.average(values, weights=weights)) if weights.sum() else float(np.mean(values))
            if np.any(np.abs(values-mean) > max(da, mean*ppm*1e-6)):
                continue
            candidates.append({"neutral_mass": mean, "spread_da": float(np.ptp(values)),
                "spread_ppm": float(np.ptp(values)/mean*1e6),
                "rms_da": float(np.sqrt(np.mean((values-mean)**2))),
                "charge_states": [{"charge": polarity*int(charges[k]), "mz": float(x[indices[k]]),
                                   "peak_index": int(indices[k]), "neutral_mass": float(masses[k]),
                                   "intensity": float(y[indices[k]])} for k in ks],
                "intensity": float(weights.sum()), "ambiguous": True,
                "mass_basis": "所选峰的中性质量；未自动证明其为单同位素峰",
                "carrier_mass": carrier,
                "ion_model": ("[M+zH]z+" if polarity == 1 else "[M-zH]z-") if carrier == PROTON_MASS else "m/z = M/|z| + polarity*carrier_mass"})
    candidates.sort(key=lambda c: (-len(c["charge_states"]), c["rms_da"], -c["intensity"]))
    # Suppress subset windows of the same ladder, retain competing assignments.
    kept, member_sets = [], []
    for c in candidates:
        members = {(s["peak_index"], s["charge"]) for s in c["charge_states"]}
        if not any(members <= previous for previous in member_sets):
            kept.append(c)
            member_sets.append(members)
    return {"candidates": kept, "warnings": ["中性质量为电荷阶梯候选；同位素、加合物及谐波可造成多解，spread 不代表绝对质量准确度"]}


def recalibrate(mz, intensity, *, calibrants, degree):
    x, y = arrays(mz, intensity)
    degree = integer(degree, "degree")
    if degree not in (1, 2):
        raise ValueError("校准仅支持一次或二次多项式")
    if not isinstance(calibrants, list) or len(calibrants) < degree+1:
        raise ValueError("%d 次校准至少需要 %d 个用户校准点" % (degree, degree+1))
    try:
        observed = np.array([number(c["observed_mz"], "observed_mz", strict=True) for c in calibrants])
        reference = np.array([number(c["reference_mz"], "reference_mz", strict=True) for c in calibrants])
    except (KeyError, TypeError) as exc:
        raise ValueError("校准点需要 observed_mz 与 reference_mz") from exc
    if len(np.unique(observed)) < degree+1:
        raise ValueError("校准点 m/z 不互异，无法拟合")
    polynomial = np.polynomial.Polynomial.fit(observed, reference-observed, degree).convert()
    corrected = x+polynomial(x)
    if np.any(corrected <= 0) or np.any(np.diff(corrected) <= 0):
        raise ValueError("校准产生非正值或非单调质量轴，拒绝应用")
    before = (observed-reference)/reference*1e6
    after = (observed+polynomial(observed)-reference)/reference*1e6
    return {"mz": corrected.tolist(), "intensity": y.tolist(), "coefficients": polynomial.coef.tolist(),
            "equation": "corrected_mz = observed_mz + sum(coefficients[k] * observed_mz**k)",
            "residuals": [{"observed_mz": float(o), "reference_mz": float(r),
                           "before_ppm": float(b), "after_ppm": float(a)} for o, r, b, a in zip(observed, reference, before, after)],
            "rms_before_ppm": float(np.sqrt(np.mean(before**2))),
            "rms_after_ppm": float(np.sqrt(np.mean(after**2))),
            "warnings": ["校准残差为拟合内残差，不是独立验证精度；校准范围外为外推"]}


def combine_scans(scans, *, rt_window, aggregation, mz_bin_da, ms_level=None, polarity=None):
    from . import store
    if not isinstance(rt_window, (list, tuple)) or len(rt_window) != 2:
        raise ValueError("rt_window 必须是 [起始分钟, 终止分钟]")
    lo, hi = [number(v, "rt_window") for v in rt_window]
    if lo > hi:
        raise ValueError("RT 窗口起点大于终点")
    if aggregation not in ("sum", "mean"):
        raise ValueError("aggregation 只能为 sum 或 mean")
    width = number(mz_bin_da, "mz_bin_da", strict=True)
    selected = (scans["rt_min"] >= lo) & (scans["rt_min"] <= hi)
    if ms_level is not None:
        selected &= scans["ms_level"] == integer(ms_level, "ms_level")
    if polarity is not None:
        if polarity not in (-1, 1):
            raise ValueError("polarity 只能为 1 或 -1")
        selected &= scans["polarity"] == polarity
    indices = np.flatnonzero(selected)
    if not len(indices):
        raise ValueError("RT 窗口内没有满足条件的扫描")
    for key in ("ms_level", "polarity", "centroided"):
        if len(np.unique(scans[key][indices])) != 1:
            raise ValueError("禁止混合不同 %s 的扫描；请先筛选或逐谱质心化" % key)
    centroided = bool(scans["centroided"][indices[0]])
    spectra = [store.scan(scans, int(i)) for i in indices]
    if centroided:
        x = np.concatenate([s[0] for s in spectra])
        y = np.concatenate([s[1] for s in spectra])
        bins = np.floor(x/width+.5).astype(np.int64)
        unique, inv = np.unique(bins, return_inverse=True)
        summed = np.bincount(inv, weights=y)
        counts = np.bincount(inv)
        weighted = np.bincount(inv, weights=x*y)
        x = np.divide(weighted, summed, out=np.bincount(inv, weights=x)/counts, where=summed>0)
        y = summed
    else:
        x = spectra[0][0]
        if any(not np.array_equal(x, pair[0]) for pair in spectra[1:]):
            raise ValueError("轮廓谱质量网格不同；请先逐扫描质心化，不能静默插值相加")
        y = np.sum([pair[1] for pair in spectra], axis=0)
    if aggregation == "mean":
        y = y/len(indices)
    return {"mz": x.tolist(), "intensity": y.tolist(), "centroided": centroided,
            "scan_indices": indices.tolist(), "scan_count": len(indices),
            "polarity": int(scans["polarity"][indices[0]]), "ms_level": int(scans["ms_level"][indices[0]]),
            "warnings": ["质心谱按 round(m/z / mz_bin_da) 固定网格合并，边界附近同峰可能分箱；请确认箱宽"] if centroided else []}


def normalize(intensity, mode):
    y = np.asarray(intensity, dtype=float)
    if mode not in ("none", "base_peak", "tic"):
        raise ValueError("normalization 只能为 none、base_peak 或 tic")
    denominator = float(y.max()) if len(y) and mode == "base_peak" else float(y.sum()) if mode == "tic" else 1.
    return (y/denominator*100 if denominator > 0 and mode != "none" else y).tolist()
