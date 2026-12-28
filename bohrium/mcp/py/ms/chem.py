"""Neutral formula chemistry; NIST 2015 isotopes / CODATA 2022 electron mass.

Ion convention: sum neutral atom masses, subtract signed charge * electron mass,
then divide by |z|. Binding/ionization energies are ignored (see docs/ms/chem.md).
"""
import json
import math
import re
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from time import perf_counter

import numpy as np


ENGINE_VERSION = "ms-chem/1.0"
DATA = json.loads((Path(__file__).resolve().parents[3] / "presets" /
                   "ms_isotopes.json").read_text(encoding="utf-8"))
ISOTOPES = DATA["elements"]
ELECTRON_MASS = DATA["constants"]["electron_mass_u"]["value"]
EMPIRICAL = "经验默认值：算法阈值与评分不是鉴定概率，须确认后使用"


def summary(template, parameters, counts=None, warnings=None, started=None):
    return {"template": template, "parameters": parameters,
            "engine_version": ENGINE_VERSION, "counts": counts or {},
            "warnings": list(warnings or []),
            "timings": {"elapsed_s": perf_counter() - started if started else 0.0}}


def finite(value, name, positive=False, nonnegative=False):
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("%s 必须是有限数值" % name) from exc
    if (not math.isfinite(number) or (positive and number <= 0) or
            (nonnegative and number < 0)):
        raise ValueError("%s 必须是%s有限数值" %
                         (name, "正的" if positive else "非负的" if nonnegative else ""))
    return number


def integer(value, name, minimum=None):
    number = finite(value, name)
    if isinstance(value, bool) or number != int(number) or (minimum is not None and number < minimum):
        raise ValueError("%s 必须是%s整数" % (name, ">= %s 的" % minimum if minimum is not None else ""))
    return int(number)


def charge_value(charge):
    z = integer(charge, "charge")
    if not z:
        raise ValueError("charge 不能为 0；中性质量请使用 mass")
    return z


def element_of(key):
    if key == "D":
        return "H"
    match = re.fullmatch(r"\[(\d+)([A-Z][a-z]?)\]", key)
    return match[2] if match else key


def isotope_rows(key):
    if key == "D":
        key = "[2H]"
    element = element_of(key)
    if element not in ISOTOPES:
        raise ValueError("未知或尚未收录的元素：%s" % element)
    rows = ISOTOPES[element]["isotopes"]
    if key.startswith("["):
        match = re.fullmatch(r"\[(\d+)([A-Z][a-z]?)\]", key)
        if not match:
            raise ValueError("同位素格式应为 [13C]：%s" % key)
        selected = [r for r in rows if r["mass_number"] == int(match[1])]
        if not selected:
            raise ValueError("未收录的同位素：%s" % key)
        return [dict(selected[0], abundance=1.0)]
    natural = [r for r in rows if r["abundance"] > 0]
    total = sum(r["abundance"] for r in natural)
    return [dict(r, abundance=r["abundance"] / total) for r in natural]


def parse_formula(text):
    """Parse neutral formulas; isotope keys canonicalized to [massElement]."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("分子式不能为空")
    text = text.strip()
    if any(c in text for c in "+-−^⁺⁻•·".replace("·", "")):
        raise ValueError("分子式不接受电荷后缀；请用中性分子式并单独指定 adduct/charge")
    if any(c.isspace() for c in text):
        raise ValueError("分子式内部不能包含空格")
    total = Counter()
    for part in re.split(r"[.·]", text):
        if not part:
            raise ValueError("水合分隔符两侧必须有分子式")
        pos = 0

        def number():
            nonlocal pos
            begin = pos
            while pos < len(part) and part[pos].isdigit():
                pos += 1
            value = int(part[begin:pos]) if begin != pos else 1
            if value < 1:
                raise ValueError("原子数和水合系数必须是正整数")
            return value

        coefficient = number()

        def group(depth=0):
            nonlocal pos
            if depth > 32:
                raise ValueError("分子式括号嵌套超过 32 层")
            counts = Counter()
            while pos < len(part) and part[pos] != ")":
                if part[pos] == "(":
                    pos += 1
                    sub = group(depth + 1)
                    if pos == len(part) or part[pos] != ")" or not sub:
                        raise ValueError("分子式括号不匹配或为空")
                    pos += 1
                    multiplier = number()
                    counts.update({k: v * multiplier for k, v in sub.items()})
                else:
                    match = re.match(r"\[\d+[A-Z][a-z]?\]|[A-Z][a-z]?", part[pos:])
                    if not match:
                        raise ValueError("分子式位置 %d 无法解析：%s" % (pos, part[pos:]))
                    key = "[2H]" if match[0] == "D" else match[0]
                    isotope_rows(key)
                    pos += len(match[0])
                    counts[key] += number()
            return counts

        result = group()
        if pos != len(part) or not result:
            raise ValueError("分子式括号不匹配或缺少元素")
        total.update({k: v * coefficient for k, v in result.items()})
    return dict(total)


def composition(formula):
    if isinstance(formula, str):
        return parse_formula(formula)
    if not isinstance(formula, Mapping) or not formula:
        raise ValueError("分子式必须是字符串或非空元素计数字典")
    result = Counter()
    for key, value in formula.items():
        if not isinstance(key, str):
            raise ValueError("元素名称必须是字符串")
        isotope_rows(key)
        count = integer(value, "原子数", 0)
        if count:
            result["[2H]" if key == "D" else key] += count
    if not result:
        raise ValueError("分子式至少需要一个原子")
    return dict(result)


def format_formula(formula):
    counts = composition(formula)
    def order(key):
        element = element_of(key)
        priority = (0 if element == "C" else 1 if element == "H" else 2) if any(element_of(k) == "C" for k in counts) else 2
        return priority, element, key
    return "".join(k + (str(counts[k]) if counts[k] != 1 else "") for k in sorted(counts, key=order))


def monoisotopic_mass(formula):
    return sum(max(isotope_rows(k), key=lambda r: r["abundance"])["mass"] * n
               for k, n in composition(formula).items())


def average_mass(formula):
    return sum(sum(r["mass"] * r["abundance"] for r in isotope_rows(k)) * n
               for k, n in composition(formula).items())


# Species: Waters WKB67428; charged extensions from atom/charge bookkeeping.
# Numerical shifts are calculated from NIST neutral atoms, not the rounded Waters table.
ADDUCT_SOURCE = "https://support.waters.com/KB_Chem/Other/WKB67428_What_are_common_adducts_in_ESI_Mass_Spectrometry"
ADDUCTS = {}
for _name, _z, _mult, _delta, _mode in [
    ("[M+H]+", 1, 1, {"H": 1}, "ESI+"),
    ("[M+Na]+", 1, 1, {"Na": 1}, "ESI+"),
    ("[M+K]+", 1, 1, {"K": 1}, "ESI+"),
    ("[M+NH4]+", 1, 1, {"N": 1, "H": 4}, "ESI+"),
    ("[M+2H]2+", 2, 1, {"H": 2}, "ESI+"),
    ("[M+3H]3+", 3, 1, {"H": 3}, "ESI+"),
    ("[M+H-H2O]+", 1, 1, {"H": -1, "O": -1}, "ESI+"),
    ("[2M+H]+", 1, 2, {"H": 1}, "ESI+"),
    ("[2M+Na]+", 1, 2, {"Na": 1}, "ESI+"),
    ("[M+H2O+H]+", 1, 1, {"H": 3, "O": 1}, "ESI+"),
    ("[M+CH3CN+H]+", 1, 1, {"C": 2, "H": 4, "N": 1}, "ESI+"),
    ("[M-H]-", -1, 1, {"H": -1}, "ESI-"),
    ("[M-2H]2-", -2, 1, {"H": -2}, "ESI-"),
    ("[M+Cl]-", -1, 1, {"Cl": 1}, "ESI-"),
    ("[M+Br]-", -1, 1, {"Br": 1}, "ESI-"),
    ("[M+HCOO]-", -1, 1, {"C": 1, "H": 1, "O": 2}, "ESI-"),
    ("[M+CH3COO]-", -1, 1, {"C": 2, "H": 3, "O": 2}, "ESI-"),
    ("[2M-H]-", -1, 2, {"H": -1}, "ESI-"),
    ("M+•", 1, 1, {}, "EI"),
]:
    ADDUCTS[_name] = {"charge": _z, "multiplier": _mult, "delta": _delta,
                      "mode": _mode, "source": ADDUCT_SOURCE if _mode != "EI" else "原子质量与电荷守恒"}


def adduct_spec(adduct):
    if adduct in ("M+.", "[M]+", "[M]+•"):
        adduct = "M+•"
    if adduct not in ADDUCTS:
        raise ValueError("未知加合物：%s；请从 ADDUCTS 选择" % adduct)
    return ADDUCTS[adduct]


def ion_composition(formula, adduct):
    spec = adduct_spec(adduct)
    result = {k: n * spec["multiplier"] for k, n in composition(formula).items()}
    for key, delta in spec["delta"].items():
        result[key] = result.get(key, 0) + delta
        if result[key] < 0:
            raise ValueError("分子式中 %s 数量不足以形成 %s（显式同位素不自动交换）" % (key, adduct))
    result = {k: n for k, n in result.items() if n}
    if not result:
        raise ValueError("加合物形成后不能没有原子")
    return result, spec["charge"]


def ion_mz(formula, adduct):
    counts, z = ion_composition(formula, adduct)
    return (monoisotopic_mass(counts) - z * ELECTRON_MASS) / abs(z)


def ppm_error(observed, theoretical):
    observed = finite(observed, "实测 m/z", positive=True)
    theoretical = finite(theoretical, "理论 m/z", positive=True)
    return 1e6 * (observed - theoretical) / theoretical


def tolerance_da(mz, tolerance_ppm):
    return finite(mz, "m/z", positive=True) * finite(tolerance_ppm, "ppm 容差", nonnegative=True) * 1e-6


def within_tolerance(observed, theoretical, tolerance_ppm):
    return abs(ppm_error(observed, theoretical)) <= finite(tolerance_ppm, "ppm 容差", nonnegative=True)


def mass_window(mz, tolerance_ppm):
    mz = finite(mz, "m/z", positive=True)
    delta = tolerance_da(mz, tolerance_ppm)
    return mz - delta, mz + delta


def rdbe(formula):
    counts = Counter()
    for key, n in composition(formula).items():
        counts[element_of(key)] += n
    unsupported = set(counts) - {"C", "Si", "H", "F", "Cl", "Br", "I", "N", "P", "O", "S"}
    if unsupported:
        raise ValueError("RDBE 的标准价态模型不支持：%s" % "、".join(sorted(unsupported)))
    return (1 + counts["C"] + counts["Si"] + (counts["N"] + counts["P"] -
            sum(counts[k] for k in ("H", "F", "Cl", "Br", "I"))) / 2)


dbe = rdbe


def _nominal_convolve(left, right):
    result = {}
    for a, (pa, ma) in left.items():
        for b, (pb, mb) in right.items():
            p, m = result.get(a + b, (0.0, 0.0))
            result[a + b] = (p + pa * pb, m + ma * pb + mb * pa)
    return result


def nominal_distribution(formula):
    """Nominal mass -> (probability, probability-weighted exact neutral mass)."""
    result = {0: (1.0, 0.0)}
    for key, n in composition(formula).items():
        base = {r["mass_number"]: (r["abundance"], r["abundance"] * r["mass"])
                for r in isotope_rows(key)}
        while n:
            if n & 1:
                result = _nominal_convolve(result, base)
            n >>= 1
            if n:
                base = _nominal_convolve(base, base)
    return result


def _fine_distribution(formula):
    # Multinomial enumeration per element avoids enumerating atom permutations.
    # Empirical computational cutoff 1e-14; retained probability is reported.
    distribution = [(0.0, 1.0)]
    for key, n in composition(formula).items():
        rows = isotope_rows(key)
        atom_states = []
        def enumerate_counts(i, remaining, mass, logp):
            if i == len(rows) - 1:
                row = rows[i]
                prob = math.exp(logp + remaining * math.log(row["abundance"]) - math.lgamma(remaining + 1))
                if prob >= 1e-14:
                    atom_states.append((mass + remaining * row["mass"], prob))
                return
            row = rows[i]
            for count in range(remaining + 1):
                enumerate_counts(i + 1, remaining - count, mass + count * row["mass"],
                                 logp + count * math.log(row["abundance"]) - math.lgamma(count + 1))
        # Cap combinatorial work explicitly; no silent truncation of a fine pattern.
        if math.comb(n + len(rows) - 1, len(rows) - 1) > 2000000:
            raise ValueError("精细同位素组合过多；请用 resolution=null 的名义质量聚合")
        enumerate_counts(0, n, 0.0, math.lgamma(n + 1))
        if len(distribution) * len(atom_states) > 5000000:
            raise ValueError("精细同位素卷积超过计算上限；请缩小分子式或使用名义质量聚合")
        distribution = [(ma + mb, pa * pb) for ma, pa in distribution for mb, pb in atom_states if pa * pb >= 1e-14]
    return distribution


def isotope_pattern(formula, charge=1, adduct=None, resolution=None, min_rel=1e-4):
    started = perf_counter()
    counts = composition(formula)
    z = charge_value(charge)
    if adduct is not None:
        counts, adduct_z = ion_composition(counts, adduct)
        # charge=1 is the public API default; an explicit nondefault mismatch is rejected.
        if z != 1 and z != adduct_z:
            raise ValueError("charge 与 adduct 的电荷不一致")
        z = adduct_z
    min_rel = finite(min_rel, "min_rel", nonnegative=True)
    if min_rel > 1:
        raise ValueError("min_rel 必须在 0 到 1 之间")
    warnings = ["天然丰度取 NIST 表中代表值；样品来源差异属于模型误差",
                "经验默认值：min_rel=1e-4 为默认相对显示阈值，不是仪器检测限"]
    if resolution is None:
        rows = [(m / p, p) for p, m in nominal_distribution(counts).values() if p > 0]
        method = "nominal-polynomial-moments"
    else:
        resolution = finite(resolution, "分辨本领 R=m/Δm(FWHM)", positive=True)
        rows = _fine_distribution(counts)
        method = "multinomial-sparse-convolution-fwhm-clustering"
        warnings.append("经验默认值：相邻质量跨度不超过一个 FWHM 时以概率加权中心合并；非仪器线形拟合")
    rows = sorted(((m - z * ELECTRON_MASS) / abs(z), p) for m, p in rows)
    if rows and rows[0][0] <= 0:
        raise ValueError("当前电荷得到非正 m/z")
    retained = sum(p for _, p in rows)
    groups = []
    for mz, probability in rows:
        if resolution is not None and groups and mz - groups[-1][0] <= mz / resolution:
            first, moment, p = groups[-1]
            groups[-1] = (first, moment + mz * probability, p + probability)
        else:
            groups.append((mz, mz * probability, probability))
    maximum = max(p for _, _, p in groups)
    peaks = [{"mz": moment / p, "probability": p, "relative_intensity": p / maximum}
             for _, moment, p in groups if p / maximum >= min_rel]
    return {"peaks": peaks, "charge": z, "method": method,
            "retained_probability": retained, "displayed_probability": sum(p["probability"] for p in peaks),
            "summary": summary("isotope-pattern", {"formula": format_formula(formula), "charge": z,
                "adduct": adduct, "resolution": resolution, "min_rel": min_rel,
                "isotopes_version": DATA["version"], "fine_probability_cutoff": 1e-14},
                {"peaks": len(peaks)}, warnings, started)}


def gaussian_profile(peaks, resolution, x=None, points=4000):
    """Area-normalized Gaussian sum, FWHM(m/z)=m/z / R."""
    started = perf_counter()
    resolution = finite(resolution, "resolution", positive=True)
    values = peak_array(peaks)
    if x is None:
        points = integer(points, "points", 2)
        if points > 200000:
            raise ValueError("Gaussian 采样最多 200000 点")
        padding = max(values[:, 0]) / resolution * 4
        x = np.linspace(max(0, min(values[:, 0]) - padding), max(values[:, 0]) + padding, points)
    else:
        x = np.asarray(x, dtype=float)
        if x.ndim != 1 or not len(x) or not np.all(np.isfinite(x)) or np.any(np.diff(x) <= 0):
            raise ValueError("Gaussian x 必须是严格递增的有限一维数组")
    intensity = np.zeros_like(x)
    for mz, area in values:
        sigma = mz / resolution / (2 * math.sqrt(2 * math.log(2)))
        intensity += area * np.exp(-0.5 * ((x - mz) / sigma)**2) / (sigma * math.sqrt(2 * math.pi))
    warnings = ["经验默认值：恒定 R、高斯线形；采样间隔需足够小才能呈现窄峰"]
    return {"mz": x.tolist(), "intensity": intensity.tolist(),
            "summary": summary("gaussian-profile", {"resolution": resolution, "points": len(x)},
                               {"peaks": len(values)}, warnings, started)}


def peak_array(peaks):
    if isinstance(peaks, Mapping):
        if "peaks" in peaks:
            peaks = peaks["peaks"]
        elif "mz" in peaks and "intensity" in peaks:
            peaks = np.column_stack((peaks["mz"], peaks["intensity"]))
        else:
            peaks = [[k, v] for k, v in peaks.items()]
    if isinstance(peaks, list) and peaks and isinstance(peaks[0], Mapping):
        try:
            peaks = [[p["mz"], p.get("probability", p.get("intensity", p.get("relative_intensity")))] for p in peaks]
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError("谱峰字典需要 mz 和强度字段") from exc
    try:
        values = np.asarray(peaks, dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError("谱峰应为 [m/z, 强度] 数组") from exc
    if (values.ndim != 2 or values.shape[1] != 2 or not len(values) or
            not np.all(np.isfinite(values)) or np.any(values[:, 0] <= 0) or np.any(values[:, 1] < 0)):
        raise ValueError("谱峰必须是非空的有限 [正 m/z, 非负强度] 数组")
    values = values[values[:, 1] > 0]
    if not len(values):
        raise ValueError("谱峰总信号必须大于 0")
    values = values[np.argsort(values[:, 0], kind="stable")]
    masses, index = np.unique(values[:, 0], return_inverse=True)
    return np.column_stack((masses, np.bincount(index, weights=values[:, 1])))
