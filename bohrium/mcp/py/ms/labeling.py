"""Nominal-cluster correction matrices and explicitly calibrated gas channels.

Millard et al., Bioinformatics 2012, doi:10.1093/bioinformatics/bts127;
2019, doi:10.1093/bioinformatics/btz209. No IsoCor code is copied.
"""
from collections import Counter
from time import perf_counter

import numpy as np
from scipy.optimize import nnls

from . import chem


CORRECTION_SOURCE = "https://doi.org/10.1093/bioinformatics/bts127"
TRACERS = {"13C": ("C", 13), "15N": ("N", 15), "18O": ("O", 18),
           "2H": ("H", 2), "D": ("H", 2)}


def _tracer(tracer):
    if tracer not in TRACERS:
        raise ValueError("tracer 仅支持 13C、15N、18O、2H 或 D")
    element, mass_number = TRACERS[tracer]
    rows = chem.isotope_rows(element)
    base = min(r["mass_number"] for r in rows)
    return element, mass_number, mass_number - base


def _power(poly, n):
    result = np.array([1.0])
    while n:
        if n & 1:
            result = np.convolve(result, poly)
        n >>= 1
        if n:
            poly = np.convolve(poly, poly)
    return result


def _natural_poly(counts):
    result = np.array([1.0])
    for key, n in counts.items():
        if not n:
            continue
        rows = chem.isotope_rows(key)
        base = min(r["mass_number"] for r in rows)
        poly = np.zeros(max(r["mass_number"] for r in rows) - base + 1)
        for row in rows:
            poly[row["mass_number"] - base] += row["abundance"]
        result = np.convolve(result, _power(poly, n))
    return result


def correction_matrix(formula, tracer="13C", tracer_purity=0.99, derivatization=None, bins=None):
    """Columns j represent j tracer-derived atoms BEFORE per-atom tracer impurity.

    Formula is the retained analyte formula. Derivatization is an additional
    retained atom formula; its atoms are natural even if they are tracer element.
    Rows start at the sum of lightest natural isotopes of unfixed elements,
    followed by contiguous M+1, ... bins (including empty odd bins).
    """
    counts = chem.composition(formula)
    element, mass_number, shift = _tracer(tracer)
    purity = chem.finite(tracer_purity, "tracer_purity", positive=True)
    if purity > 1:
        raise ValueError("tracer_purity 不能大于 1")
    if any(k.startswith("[") and chem.element_of(k) == element for k in counts):
        raise ValueError("示踪元素请使用未标记元素符号；显式标记数由校正后的 M+j 表示")
    n = counts.pop(element, 0)
    if not n:
        raise ValueError("分子式不包含可标记的 %s 原子" % element)
    if derivatization is not None:
        for key, number in chem.composition(derivatization).items():
            counts[key] = counts.get(key, 0) + number
    background = _natural_poly(counts)
    natural = _natural_poly({element: 1})
    label = np.zeros(shift + 1)
    label[0], label[shift] = 1 - purity, purity
    distributions = [np.convolve(background, np.convolve(_power(natural, n - j), _power(label, j))) for j in range(n + 1)]
    if bins is None:
        bins = max(len(p) for p in distributions)
    bins = chem.integer(bins, "bins", n * shift + 1)
    matrix = np.zeros((bins, n + 1))
    for j, distribution in enumerate(distributions):
        length = min(len(distribution), bins)
        matrix[:length, j] = distribution[:length]
    return matrix


def correct_natural_abundance(measured, formula, tracer="13C", tracer_purity=0.99,
                              charge=1, derivatization=None):
    started = perf_counter()
    z = chem.charge_value(charge)
    try:
        measured = np.asarray(measured, dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("measured 必须是非负有限数值数组") from exc
    if measured.ndim != 1 or not len(measured) or not np.all(np.isfinite(measured)) or np.any(measured < 0) or measured.sum() <= 0:
        raise ValueError("measured 必须是连续 M+k 通道的非负有限一维数组且总信号>0")
    element, _, shift = _tracer(tracer)
    n = chem.composition(formula).get(element, 0)
    matrix = correction_matrix(formula, tracer, tracer_purity, derivatization, bins=len(measured))
    rank = int(np.linalg.matrix_rank(matrix))
    condition = float(np.linalg.cond(matrix))
    if rank < n + 1:
        raise ValueError("校正矩阵秩不足，示踪纯度或通道设置不能区分标记分布")
    y = measured / measured.sum()
    corrected, residual = nnls(matrix, y)
    if corrected.sum() <= 0:
        raise ValueError("非负最小二乘没有得到正的校正信号")
    fractions = corrected / corrected.sum()
    fitted = matrix @ corrected
    warnings = ["经验默认值：默认 13C、纯度 0.99、charge=1；纯度须以试剂证书替换并确认电荷",
                "仅适用于完整离子/已知保留原子片段的名义质量 M+k 簇；不是高分辨精细峰窗口校正",
                "必须先校正背景、碎片/同量异位物干扰和通道响应；不同通道需可比较的摩尔信号",
                "示踪杂质模型：每个示踪位点以 purity 为指定重同位素，其余为最轻同位素",
                "自然丰度、纯度与响应误差属于模型误差；残差不能当作测量置信区间"]
    if residual > 0.02:
        warnings.append("经验默认值：归一化残差>0.02，请复核干扰、通道与分子式")
    if condition > 1e8:
        warnings.append("经验默认值：矩阵条件数>1e8，分布对噪声敏感")
    if np.min(matrix.sum(axis=0)) < 0.99:
        warnings.append("部分天然同位素尾峰超出实测通道；未对截断矩阵各列重归一化")
    mean = float(np.dot(np.arange(n + 1), fractions))
    ion_counts = Counter(chem.composition(formula))
    if derivatization is not None:
        ion_counts.update(chem.composition(derivatization))
    origin_mass = sum(min(chem.isotope_rows(k), key=lambda r: r["mass"])["mass"] * number
                      for k, number in ion_counts.items())
    origin_mz = (origin_mass - z * chem.ELECTRON_MASS) / abs(z)
    return {"corrected_fractions": fractions.tolist(),
            "corrected_intensities": (corrected * measured.sum()).tolist(),
            "fractional_enrichment": mean / n, "mean_enrichment": mean,
            "labeled_molecule_fraction": float(1 - fractions[0]),
            "measured_normalized": y.tolist(), "fitted_normalized": fitted.tolist(),
            "correction_matrix": matrix.tolist(), "column_coverage": matrix.sum(axis=0).tolist(),
            "residual_l2": float(residual), "residual_relative": float(residual / np.linalg.norm(y)),
            "rank": rank, "condition_number": condition, "bin_origin_mz": origin_mz,
            "summary": chem.summary("natural-abundance-nnls", {"formula": chem.format_formula(formula),
                "tracer": tracer, "tracer_purity": float(tracer_purity), "charge": z,
                "derivatization": chem.format_formula(derivatization) if derivatization is not None else None,
                "bins": len(measured), "nominal_mz_spacing": 1 / abs(z),
                "bin_origin_convention": "lightest-natural-isotopes-with-fixed-explicit-labels",
                "tracer_mz_spacing": shift / abs(z), "source": CORRECTION_SOURCE,
                "residual_warning_threshold": 0.02, "condition_warning_threshold": 1e8},
                {"tracer_atoms": n, "isotopologues": n + 1, "measured_bins": len(measured)}, warnings, started)}


GAS_CASES = {
    ("CO2", "13C"): ("CO2", [44, 45, 46, 47, 48, 49], [0, 1]),
    ("CO2", "18O"): ("CO2", [44, 45, 46, 47, 48, 49], [0, 2, 4]),
    ("CO", "13C"): ("CO", [28, 29, 30, 31], [0, 1]),
    ("CO", "18O"): ("CO", [28, 29, 30, 31], [0, 2]),
    ("N2", "15N"): ("N2", [28, 29, 30], [0, 1, 2]),
    ("O2", "18O"): ("O2", [32, 33, 34, 35, 36], [0, 2, 4]),
    ("H2", "2H"): ("H2", [2, 3, 4], [0, 1, 2]),
    ("H2", "D"): ("H2", [2, 3, 4], [0, 1, 2]),
}


def _gas_model(channel_masses, species, tracer):
    if (species, tracer) not in GAS_CASES:
        raise ValueError("不支持的气体/示踪组合（NH3 暂无已核验模型）：%s / %s" % (species, tracer))
    molecular_formula, allowed_channels, label_offsets = GAS_CASES[(species, tracer)]
    if set(channel_masses) - set(allowed_channels):
        raise ValueError("存在此气体模型未定义的通道：%s" % sorted(set(channel_masses) - set(allowed_channels)))
    element, label_mass, _ = _tracer(tracer)
    counts = Counter(chem.parse_formula(molecular_formula))
    n = counts.pop(element)
    base_mz = allowed_channels[0]
    required = {base_mz + offset for offset in label_offsets}
    if not required <= set(channel_masses):
        raise ValueError("缺少主要同位素通道：%s；可提供值为 0 的通道" % sorted(required - set(channel_masses)))
    # 17O is an independent possible label species, included as nuisance columns.
    # Otherwise 17O17O at m/z34 would be incorrectly counted as 16O18O.
    isotope_masses = [min(r["mass_number"] for r in chem.isotope_rows(element)), label_mass]
    if element == "O":
        isotope_masses = [16, 17, 18]
    isotope_masses = sorted(isotope_masses)
    states = []
    def enumerate_states(i, remaining, composition):
        if i == len(isotope_masses) - 1:
            states.append(composition + [remaining])
            return
        for number in range(remaining + 1):
            enumerate_states(i + 1, remaining - number, composition + [number])
    enumerate_states(0, n, [])
    offsets = [sum((mass - isotope_masses[0]) * number for mass, number in zip(isotope_masses, state)) for state in states]
    measured_channels = sorted(channel_masses)
    background = _natural_poly(counts)
    matrix = np.zeros((len(measured_channels), len(states)))
    for j, offset in enumerate(offsets):
        for i, mass in enumerate(measured_channels):
            index = mass - base_mz - offset
            if 0 <= index < len(background):
                matrix[i, j] = background[index]
    base_warnings = [
        "输入必须已做背景、分子离子响应与碎片干扰校正；本函数不替代在线 MS 碎裂矩阵校正",
        "返回重同位素总原子分数，保留示踪元素自身天然丰度；不是扣天然丰度后的超额富集",
    ]
    # 18O2 / CO2-18O unresolved nominal isobars: do not invent a unique solution.
    rank = int(np.linalg.matrix_rank(matrix))
    oxygen17_assumed = False
    if rank < len(states):
        base_warnings.append("经验默认值：名义通道不能唯一分离 17O 与 18O 组合；下列结果显式假定示踪氧中 17O=0（需用户确认）")
        oxygen17_assumed = True
        middle = isotope_masses.index(17) if 17 in isotope_masses else None
        keep = [j for j, state in enumerate(states) if middle is None or state[middle] == 0]
        states = [states[j] for j in keep]
        offsets = [offsets[j] for j in keep]
        matrix = matrix[:, keep]
    if np.linalg.matrix_rank(matrix) < len(states):
        raise ValueError("气体通道不足以区分同位素分布，请补充通道")
    interferences = {
        "CO2": ["CO2 分子离子 44/45/46 与 N2O、其他共存气体/有机碎片可重叠；CO2 的 CO+ 碎片会污染 28/29/30 通道"],
        "CO": ["CO 与 N2 在 28/29/30 同量异位；CO2 的 CO+ 碎片也落入这些通道，必须先由碎裂矩阵分离"],
        "N2": ["N2 与 CO 在 28/29/30 同量异位；CO2 的 CO+、NO 的 30 通道需先分离"],
        "O2": ["O2 的 32/34/36 与含氧/含硫碎片及 Ar(36) 可重叠；17O17O 和 16O18O 同为 34，名义质量不能分开"],
        "H2": ["H2/HD/D2 的 2/3/4 通道需校正 H3+、He(4)、水/烃碎片与低质量背景"],
    }
    base_warnings.extend(interferences[species])
    if tracer == "18O":
        base_warnings.append("m/z18 的 H2O 与原子 18O+ 不能当作 O2/CO2 的 18O 定量证据；请使用分子离子通道")
    tracer_index = isotope_masses.index(label_mass)
    label_counts = np.array([state[tracer_index] for state in states])
    return {
        "element": element, "n": n, "base_mz": base_mz, "isotope_masses": isotope_masses,
        "states": states, "offsets": offsets, "measured_channels": measured_channels,
        "matrix": matrix, "base_warnings": base_warnings, "oxygen17_assumed": oxygen17_assumed,
        "tracer_index": tracer_index, "label_counts": label_counts,
    }


def _solve_gas_point(model, normalized, species, tracer, started):
    measured_channels = model["measured_channels"]
    matrix = model["matrix"]
    states = model["states"]
    offsets = model["offsets"]
    isotope_masses = model["isotope_masses"]
    element = model["element"]
    tracer_index = model["tracer_index"]
    base_mz = model["base_mz"]
    y = np.array([normalized[m] for m in measured_channels], dtype=float)
    if y.sum() <= 0:
        raise ValueError("气体总信号必须大于 0")
    y /= y.sum()
    fitted, residual = nnls(matrix, y)
    if fitted.sum() <= 0:
        raise ValueError("气体模型无法解释输入信号")
    fractions = fitted / fitted.sum()
    labels = []
    for state, fraction, offset in zip(states, fractions, offsets):
        labels.append({"nominal_mz": base_mz + offset,
                       "composition": {"[%s%s]" % (mass, element): int(number) for mass, number in zip(isotope_masses, state) if number},
                       "label_atoms": int(state[tracer_index]), "fraction": float(fraction)})
    labels.sort(key=lambda item: (item["label_atoms"], item["nominal_mz"]))
    warnings = list(model["base_warnings"])
    if residual > 0.02:
        warnings.append("经验默认值：归一化残差>0.02，单一气体模型可能不适用")
    return {"species": species, "tracer": tracer,
            "label_atom_fraction": float(np.dot(model["label_counts"], fractions) / model["n"]),
            "isotopologue_fractions": labels, "residual_l2": float(residual),
            "channels": measured_channels, "fitted_normalized": (matrix @ fitted).tolist(),
            "warnings": warnings,
            "summary": chem.summary("gas-isotopologues", {"channels": normalized, "species": species,
                "tracer": tracer, "non_tracer_natural_abundance": True,
                "tracer_natural_abundance_removed": False, "oxygen17_assumption": "zero" if model["oxygen17_assumed"] else None,
                "residual_warning_threshold": 0.02}, {"isotopologues": len(states)}, warnings, started)}


def gas_enrichment(channels, species, tracer):
    """Infer total label-atom fraction (NOT excess enrichment) from molecular ions.

    Only non-tracer element natural isotopes are removed; tracer natural abundance
    remains in the reported atom fraction. No binomial/random-mixing assumption.
    All supplied channels are response/background/fragmentation corrected signals.
    """
    started = perf_counter()
    if (species, tracer) not in GAS_CASES:
        raise ValueError("不支持的气体/示踪组合（NH3 暂无已核验模型）：%s / %s" % (species, tracer))
    if not isinstance(channels, dict) or not channels:
        raise ValueError("channels 应为 {名义 m/z: 已校正信号}")
    normalized = {}
    for key, value in channels.items():
        mass = chem.integer(key, "通道 m/z", 1)
        if mass in normalized:
            raise ValueError("通道 m/z 重复")
        normalized[mass] = chem.finite(value, "通道信号", nonnegative=True)
    model = _gas_model(normalized.keys(), species, tracer)
    return _solve_gas_point(model, normalized, species, tracer, started)


def gas_enrichment_series(channels_series, species, tracer, n_points):
    """Solve gas isotopologue enrichment across a time series reusing one model matrix."""
    if (species, tracer) not in GAS_CASES:
        raise ValueError("不支持的气体/示踪组合（NH3 暂无已核验模型）：%s / %s" % (species, tracer))
    if not isinstance(channels_series, dict) or not channels_series:
        raise ValueError("channels 应为 {名义 m/z: 已校正信号序列}")
    arrays = {}
    for key, values in channels_series.items():
        mass = chem.integer(key, "通道 m/z", 1)
        if mass in arrays:
            raise ValueError("通道 m/z 重复")
        arrays[mass] = [chem.finite(values[i], "通道信号", nonnegative=True) for i in range(n_points)]
    model = _gas_model(arrays.keys(), species, tracer)
    results = []
    for i in range(n_points):
        pt_start = perf_counter()
        point_channels = {mass: arrays[mass][i] for mass in model["measured_channels"]}
        results.append(_solve_gas_point(model, point_channels, species, tracer, pt_start))
    return results
