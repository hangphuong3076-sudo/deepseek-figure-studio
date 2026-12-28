"""BET specific surface area and BJH mesopore size distribution.

Pure, deterministic functions; every result is JSON-serialisable.

Constants and sources
---------------------
* Avogadro constant N_A = 6.02214076e23 mol^-1 (exact, SI 2019).
* Gas constant R = 8.314462618 J mol^-1 K^-1 (exact, SI 2019).
* Molar volume of an ideal gas at STP (273.15 K, 101.325 kPa)
  V_STP = 22414 cm^3/mol (CODATA; the value used by gas-sorption software).
* Molecular cross-sectional areas (IUPAC, Thommes et al., Pure Appl. Chem.
  87 (2015) 1051; ISO 9277:2010): N2 at 77 K 0.162 nm^2, Ar at 87 K
  0.142 nm^2, Kr at 77 K 0.202 nm^2.  Any other value may be passed in nm^2.
* BET equation (Brunauer, Emmett, Teller, J. Am. Chem. Soc. 60 (1938) 309),
  linear form  x / [n (1 - x)] = 1/(n_m C) + (C - 1)/(n_m C) * x,  x = p/p0,
  which is the same as 1 / [n (p0/p - 1)].
* Range selection: the four consistency criteria of Rouquerol, Llewellyn and
  Rouquerol, Stud. Surf. Sci. Catal. 160 (2007) 49 (also ISO 9277:2010):
  (i) n(1 - x) increases monotonically over the range; (ii) C > 0;
  (iii) x at the monolayer, x_m = 1/(sqrt(C) + 1), lies inside the range;
  (iv) x_m agrees within +/-10 % with the x interpolated from the measured
  isotherm at n = n_m.  The widest contiguous range (>= 4 points) inside
  0.0005 <= x <= 0.35 that passes all four is chosen (ties: higher R^2).
* BJH (Barrett, Joyner, Halenda, J. Am. Chem. Soc. 73 (1951) 373), in the
  form given by Lowell, Shields, Thomas & Thommes, "Characterization of
  Porous Solids and Powders" (Springer 2004), ch. 8:
  Vp_n = R_n [dV_n - dt_n * sum_{j<n} c_j A_j],  R_n = rp_n^2/(rk_n + dt_n)^2,
  c_j = (rp_j - t_n)/rp_j (t_n = mean film thickness in step n),
  A_j = 2 Vp_j / rp_j (cylinder wall area); negative increments are set to 0.
* Kelvin equation for a hemispherical meniscus in a cylinder (cos theta = 1):
  r_k = -2 gamma V_m / (R T ln x), N2 at 77.35 K: gamma = 8.85e-3 N/m,
  V_m = 34.68e-6 m^3/mol (liquid N2, 0.808 g/cm^3), giving
  r_k = 0.954 nm / (-ln x) (Lowell et al. 2004, eq. 7.x).
* Harkins-Jura statistical thickness (Harkins & Jura, J. Am. Chem. Soc. 66
  (1944) 1366; as used by de Boer et al.): t[Angstrom] =
  [13.99 / (0.034 - log10 x)]^0.5.  Pore radius r_p = r_k + t.
* Gas-to-liquid conversion for N2: 0.0015468 cm^3 liquid per cm^3 STP
  (= 28.0134 g/mol / 22414 cm^3/mol / 0.808 g/cm^3).
"""

import math

import numpy as np


ENGINE_VERSION = "1.0.0"
N_A = 6.02214076e23
R_GAS = 8.314462618
V_STP = 22414.0  # cm^3/mol
CROSS_SECTIONS_NM2 = {"N2": 0.162, "Ar": 0.142, "Kr": 0.202}
N2_GAMMA = 8.85e-3  # N/m
N2_VM = 34.68e-6  # m^3/mol
N2_GAS_TO_LIQUID = 0.0015468  # cm^3 liquid / cm^3 STP
ROUQUEROL_LIMITS = (0.0005, 0.35)
MIN_POINTS = 4


def _to_mol_per_g(n, unit):
    u = str(unit).replace("³", "3").replace(" ", "").lower()
    if u in ("mmol/g",):
        return n * 1e-3
    if u in ("cm3/gstp", "cm3/g", "cc/g", "cc/gstp", "ml/gstp"):
        return n / V_STP
    raise ValueError("unit 必须是 'mmol/g' 或 'cm3/g STP'")


def _cross_section(adsorbate):
    if isinstance(adsorbate, (int, float)) and not isinstance(adsorbate, bool):
        sigma = float(adsorbate)
    elif adsorbate in CROSS_SECTIONS_NM2:
        sigma = CROSS_SECTIONS_NM2[adsorbate]
    else:
        raise ValueError("adsorbate 必须是 N2/Ar/Kr 或截面积数值 (nm²)")
    if not (sigma > 0 and math.isfinite(sigma)):
        raise ValueError("截面积必须为正数")
    return sigma


def _clean(p_rel, n_ads):
    p = np.asarray(p_rel, dtype=float).ravel()
    n = np.asarray(n_ads, dtype=float).ravel()
    if p.shape != n.shape or p.size == 0:
        raise ValueError("p_rel 与 n_ads 长度必须一致且非空")
    ok = np.isfinite(p) & np.isfinite(n)
    return p[ok], n[ok]


def split_branches(p_rel, n_ads):
    """Split an isotherm at its highest pressure.

    Returns (adsorption, desorption) as (p, n) arrays; adsorption is sorted
    by increasing p, desorption by decreasing p.  The top point belongs to
    both.  A monotonic input gives the same data for both branches.
    """
    p, n = _clean(p_rel, n_ads)
    top = int(np.argmax(p))
    ads_p, ads_n = p[:top + 1], n[:top + 1]
    des_p, des_n = p[top:], n[top:]
    if des_p.size < 2:  # adsorption only
        des_p, des_n = p, n
    if ads_p.size < 2:  # desorption only (starts at the top)
        ads_p, ads_n = p, n
    a = np.argsort(ads_p, kind="stable")
    d = np.argsort(-des_p, kind="stable")
    return (ads_p[a], ads_n[a]), (des_p[d], des_n[d])


def _linfit(x, y):
    slope, intercept = np.polyfit(x, y, 1)
    pred = slope * x + intercept
    ss_res = float(np.sum((y - pred) ** 2))
    ss_tot = float(np.sum((y - np.mean(y)) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0
    return float(slope), float(intercept), r2


def _evaluate_range(p, n, i, j, p_all, n_all):
    x, y = p[i:j + 1], n[i:j + 1]
    lin = x / (y * (1.0 - x))
    slope, intercept, r2 = _linfit(x, lin)
    denom = slope + intercept
    n_m = 1.0 / denom if denom != 0 else float("nan")
    C = slope / intercept + 1.0 if intercept != 0 else float("nan")
    mono = y * (1.0 - x)
    crit = {}
    crit["i_monotonic_n1mp"] = {"pass": bool(np.all(np.diff(mono) > 0)),
                                "detail": "n(1-p/p0) 在所选范围内单调递增"}
    crit["ii_C_positive"] = {"pass": bool(C > 0 and intercept > 0), "value": float(C)}
    if C > 0 and math.isfinite(C):
        p_m = 1.0 / (math.sqrt(C) + 1.0)
    else:
        p_m = float("nan")
    crit["iii_pm_in_range"] = {"pass": bool(x[0] <= p_m <= x[-1]), "value": p_m,
                               "range": [float(x[0]), float(x[-1])]}
    # (iv) p/p0 at n = n_m interpolated from the (monotonic part of the) isotherm
    p_meas = float("nan")
    if math.isfinite(n_m) and n_m > 0:
        inc = np.concatenate([[True], np.diff(n_all) > 0])
        nn, pp = n_all[inc], p_all[inc]
        if nn.size >= 2 and nn[0] <= n_m <= nn[-1]:
            p_meas = float(np.interp(n_m, nn, pp))
    dev = abs(p_meas - p_m) / p_m if math.isfinite(p_meas) and math.isfinite(p_m) else float("nan")
    crit["iv_pm_consistent"] = {"pass": bool(math.isfinite(dev) and dev <= 0.10),
                                "pm_bet": p_m, "pm_measured": p_meas,
                                "relative_deviation": dev if math.isfinite(dev) else None}
    for c in crit.values():
        for k, v in list(c.items()):
            if isinstance(v, float) and not math.isfinite(v):
                c[k] = None
    return {"i": i, "j": j, "slope": slope, "intercept": intercept, "r2": r2,
            "n_m": n_m, "C": C, "criteria": crit,
            "passed": sum(1 for c in crit.values() if c["pass"])}


def bet_surface_area(p_rel, n_ads, *, unit="cm3/g STP", adsorbate="N2", p_range=None):
    """BET surface area from an isotherm (adsorption branch is used).

    ``unit``: 'mmol/g' or 'cm3/g STP'.  ``adsorbate``: 'N2'|'Ar'|'Kr' or a
    cross-section in nm^2.  ``p_range``: (lo, hi) in p/p0, or None for
    automatic Rouquerol selection.
    """
    sigma = _cross_section(adsorbate)
    p_raw, _ = _clean(p_rel, n_ads)
    (p, n), _ = split_branches(p_rel, n_ads)
    warnings = []
    if p.size < p_raw.size:
        warnings.append("检测到脱附支，仅用吸附支 %d 点" % p.size)
    inside = (p > 0) & (p < 1) & (n > 0)
    p_all, n_all = p[inside], n[inside]
    if p_range is None:
        lo, hi = ROUQUEROL_LIMITS
        mode = "rouquerol"
    else:
        lo, hi = float(p_range[0]), float(p_range[1])
        if not (0 < lo < hi < 1):
            raise ValueError("p_range 必须满足 0 < lo < hi < 1")
        mode = "manual"
    sel = (p_all >= lo) & (p_all <= hi)
    ps, ns = p_all[sel], n_all[sel]
    if ps.size < 2:
        raise ValueError("BET 范围内点数不足（%d）" % ps.size)
    candidates = 0
    if mode == "manual":
        best = _evaluate_range(ps, ns, 0, ps.size - 1, p_all, n_all)
        candidates = 1
    else:
        best, best_key = None, None
        for i in range(ps.size):
            for j in range(i + MIN_POINTS - 1, ps.size):
                ev = _evaluate_range(ps, ns, i, j, p_all, n_all)
                candidates += 1
                key = (ev["passed"] == 4, ev["passed"], j - i + 1, ev["r2"], -i)
                if best_key is None or key > best_key:
                    best, best_key = ev, key
        if best is None:
            best = _evaluate_range(ps, ns, 0, ps.size - 1, p_all, n_all)
            candidates = 1
            warnings.append("0.0005–0.35 内少于 %d 点，无法按 Rouquerol 判据选区" % MIN_POINTS)
        elif best["passed"] < 4:
            warnings.append("没有满足全部 4 条 Rouquerol 判据的范围；给出通过条数最多的最宽范围")
    i, j = best["i"], best["j"]
    npts = j - i + 1
    n_m = best["n_m"]
    C = best["C"]
    n_m_mol = _to_mol_per_g(n_m, unit)
    s_bet = n_m_mol * N_A * sigma * 1e-18
    if not (C > 0):
        warnings.append("C<0 或无定义：BET 模型在此范围不适用")
    if npts < 5:
        warnings.append("所用点数较少（%d）" % npts)
    if C > 0 and (C > 500 or ps[j] < 0.1):
        warnings.append("C 很大或选区上限 p/p0<0.1：疑似微孔填充，BET 面积仅为表观值")
    return {
        "engine": "bet", "engine_version": ENGINE_VERSION,
        "S_BET_m2_g": float(s_bet), "n_m": float(n_m), "n_m_unit": str(unit),
        "n_m_mol_g": float(n_m_mol), "C": float(C),
        "cross_section_nm2": sigma, "adsorbate": adsorbate if isinstance(adsorbate, str) else None,
        "range_mode": mode, "p_range_used": [float(ps[i]), float(ps[j])],
        "points_used": int(npts), "point_indices": list(range(i, j + 1)),
        "p_used": [float(v) for v in ps[i:j + 1]], "n_used": [float(v) for v in ns[i:j + 1]],
        "slope": best["slope"], "intercept": best["intercept"], "r2": best["r2"],
        "criteria": best["criteria"], "all_criteria_pass": best["passed"] == 4,
        "candidate_ranges": int(candidates),
        "warnings": warnings,
    }


def kelvin_radius_nm(p_rel, T=77.35, gamma=N2_GAMMA, v_m=N2_VM):
    """Kelvin radius (nm), hemispherical meniscus, cos(theta)=1."""
    x = np.asarray(p_rel, dtype=float)
    return -2.0 * gamma * v_m / (R_GAS * T * np.log(x)) * 1e9


def harkins_jura_nm(p_rel):
    """Harkins-Jura statistical thickness (nm)."""
    x = np.asarray(p_rel, dtype=float)
    return np.sqrt(13.99 / (0.034 - np.log10(x))) / 10.0


def bjh_pore_distribution(p_rel, n_ads, branch="desorption", T=77.35, *,
                          gamma=N2_GAMMA, v_m=N2_VM, gas_to_liquid=N2_GAS_TO_LIQUID,
                          p_min=0.35, p_max=0.995, s_bet=None):
    """BJH pore-size distribution for cylindrical pores (N2 defaults).

    ``n_ads`` must be in cm^3/g STP.  Points outside [p_min, p_max] are not
    used in the stepwise algorithm.  ``s_bet`` (m^2/g, optional) enables the
    4V/S average pore diameter based on the BET area.
    """
    if branch not in ("desorption", "adsorption"):
        raise ValueError("branch 必须是 desorption 或 adsorption")
    p_raw, n_raw = _clean(p_rel, n_ads)
    ads, des = split_branches(p_raw, n_raw)
    p, n = des if branch == "desorption" else (ads[0][::-1], ads[1][::-1])
    total_v = float(n_raw[int(np.argmax(p_raw))] * gas_to_liquid)
    keep = (p >= p_min) & (p <= p_max) & (p < 1)
    p, n = p[keep], n[keep]
    # strictly decreasing pressure
    order = np.concatenate([[True], np.diff(p) < 0])
    p, n = p[order], n[order]
    if p.size < 3:
        raise ValueError("BJH 可用点数不足（%d）" % p.size)
    v = n * gas_to_liquid
    rk = kelvin_radius_nm(p, T, gamma, v_m)
    t = harkins_jura_nm(p)
    rp = rk + t
    vp_list, area_list, rpm_list = [], [], []
    d_out, dvdd, dvdlog, notes = [], [], [], []
    clipped = 0
    for k in range(1, p.size):
        dv = v[k - 1] - v[k]
        dt = t[k - 1] - t[k]
        rp_m = 0.5 * (rp[k - 1] + rp[k])
        rk_m = 0.5 * (rk[k - 1] + rk[k])
        t_m = 0.5 * (t[k - 1] + t[k])
        film = 0.0
        for vp_j, a_j, r_j in zip(vp_list, area_list, rpm_list):
            film += (r_j - t_m) / r_j * a_j
        film_v = dt * film * 1e-3  # nm * m^2/g -> cm^3/g
        Rn = rp_m ** 2 / (rk_m + dt) ** 2
        vp = Rn * (dv - film_v)
        if vp < 0:
            vp = 0.0
            clipped += 1
        vp_list.append(vp)
        area_list.append(2000.0 * vp / rp_m)
        rpm_list.append(rp_m)
        D_hi, D_lo = 2 * rp[k - 1], 2 * rp[k]
        d_out.append(2 * rp_m)
        dvdd.append(vp / (D_hi - D_lo))
        dvdlog.append(vp / (math.log10(D_hi) - math.log10(D_lo)))
    cum = np.cumsum(vp_list)
    cum_area = np.cumsum(area_list)
    if clipped:
        notes.append("%d 个步长的孔体积增量为负，已置 0" % clipped)
    rev = slice(None, None, -1)
    v_bjh, a_bjh = float(cum[-1]), float(cum_area[-1])
    result = {
        "engine": "bjh", "engine_version": ENGINE_VERSION, "branch": branch,
        "pore_diameter_nm": [float(x) for x in np.asarray(d_out)[rev]],
        "dV_dD_cm3_g_nm": [float(x) for x in np.asarray(dvdd)[rev]],
        "dV_dlogD_cm3_g": [float(x) for x in np.asarray(dvdlog)[rev]],
        "pore_volume_cm3_g": [float(x) for x in np.asarray(vp_list)[rev]],
        "cumulative_volume_cm3_g": [float(x) for x in cum[rev]],
        "cumulative_area_m2_g": [float(x) for x in cum_area[rev]],
        "cumulative_note": "累计量从最大孔向小孔累加（数组按孔径升序排列）",
        "total_pore_volume_cm3_g": total_v,
        "total_pore_volume_p_rel": float(np.max(p_raw)),
        "bjh_cumulative_volume_cm3_g": v_bjh,
        "bjh_cumulative_area_m2_g": a_bjh,
        "average_pore_diameter_bjh_nm": 4e3 * v_bjh / a_bjh if a_bjh > 0 else None,
        "average_pore_diameter_bet_nm": (4e3 * total_v / float(s_bet)) if s_bet else None,
        "points_used": int(p.size), "p_range_used": [float(p[-1]), float(p[0])],
        "assumptions": [
            "圆柱形孔、开口；半球形弯月面 cosθ=1（Kelvin 方程）",
            "N2 77.35 K：γ=8.85e-3 N/m，V_m=34.68e-6 m³/mol，液氮 0.808 g/cm³（0.0015468 cm³液/cm³ STP）",
            "Harkins–Jura 统计厚度；r_p = r_k + t",
            "p/p0 < %.2f 的点不参与（毛细凝聚失稳/张力强度效应）" % p_min,
            "总孔体积取最高 p/p0 点的吸附量换算液体体积（Gurvich）",
        ] + notes,
    }
    return result
