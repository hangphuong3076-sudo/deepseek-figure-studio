"""Bounded meet-in-the-middle formula candidates, with explicit heuristic checks."""
import math
from collections import Counter
from time import perf_counter

import numpy as np

from . import chem


RULE_SOURCE = "https://doi.org/10.1186/1471-2105-8-105"
# Empirical default search domain, not the mass-dependent limits in paper Table 1.
DEFAULT_ELEMENTS = {"C": (0, 60), "H": (0, 120), "N": (0, 10),
                    "O": (0, 20), "P": (0, 3), "S": (0, 3)}
# Kind & Fiehn 2007, Table 2, common ranges (99.7% of their development set).
RATIO_LIMITS = {"N": 1.3, "O": 1.2, "P": 0.3, "S": 0.8,
                "F": 1.5, "Cl": 0.8, "Br": 0.8, "Si": 0.5}
# Table 3: conditional restrictions, strict inequalities as printed.
PROBABILITY_LIMITS = [({"N": 1, "O": 1, "P": 1, "S": 1}, {"N": 10, "O": 20, "P": 4, "S": 3}),
                      ({"N": 3, "O": 3, "P": 3}, {"N": 11, "O": 22, "P": 6}),
                      ({"O": 1, "P": 1, "S": 1}, {"O": 14, "P": 3, "S": 3}),
                      ({"P": 1, "S": 1, "N": 1}, {"P": 3, "S": 3, "N": 4}),
                      ({"N": 6, "O": 6, "S": 6}, {"N": 19, "O": 14, "S": 8})]


def rule_options(rules):
    if rules is None or rules == "organic":
        rules = {"profile": "organic"}
    elif rules == "none":
        rules = {"profile": "none"}
    if not isinstance(rules, dict):
        raise ValueError("rules 应为 organic、none 或规则参数对象")
    allowed = {"profile", "filter", "nitrogen", "h_c", "heteroatom", "element_probability", "rdbe"}
    if set(rules) - allowed or rules.get("profile", "organic") not in ("organic", "none"):
        raise ValueError("rules 包含未知参数或 profile")
    for k, v in rules.items():
        if k != "profile" and not isinstance(v, bool):
            raise ValueError("规则开关 %s 必须为布尔值" % k)
    enabled = rules.get("profile", "organic") == "organic"
    return dict({"profile": "organic" if enabled else "none", "filter": False,
                 **{k: enabled for k in ("nitrogen", "h_c", "heteroatom", "element_probability", "rdbe")}}, **rules)


def rule_checks(formula, rules=None):
    options = rule_options(rules)
    raw = chem.composition(formula)
    counts = Counter()
    for k, n in raw.items():
        counts[chem.element_of(k)] += n
    checks = {}
    organic = set(counts) <= {"C", "H", "N", "O", "P", "S", "F", "Cl", "Br", "I", "Si"}
    try:
        unsaturation = chem.rdbe(raw)
    except ValueError:
        unsaturation = None
    def add(name, passed, value, threshold, applicable=True):
        checks[name] = {"passed": bool(passed) if options[name] and applicable else None,
                        "value": value, "threshold": threshold,
                        "source": RULE_SOURCE, "enabled": options[name]}
    add("rdbe", unsaturation is not None and unsaturation >= 0 and unsaturation.is_integer(),
        unsaturation, "标准价态 RDBE≥0 且为整数；不适用于自由基与高价态", organic)
    nominal = sum(max(chem.isotope_rows(k), key=lambda r: r["abundance"])["mass_number"] * n for k, n in raw.items())
    add("nitrogen", nominal % 2 == counts["N"] % 2,
        {"neutral_nominal_mass": nominal, "nitrogen_count": counts["N"]},
        "中性闭壳层有机分子的名义质量奇偶性等于 N 原子数奇偶性", organic and all(not k.startswith("[") for k in raw))
    hc = counts["H"] / counts["C"] if counts["C"] else None
    add("h_c", hc is not None and 0.2 <= hc <= 3.1, hc, [0.2, 3.1], bool(counts["C"]))
    ratios = {k: counts[k] / counts["C"] for k in RATIO_LIMITS} if counts["C"] else {}
    add("heteroatom", all(v <= RATIO_LIMITS[k] for k, v in ratios.items()), ratios, RATIO_LIMITS, bool(counts["C"]))
    triggered = []
    for trigger, maximum in PROBABILITY_LIMITS:
        if all(counts[k] > n for k, n in trigger.items()):
            triggered.append({"trigger": trigger, "strict_upper": maximum,
                              "passed": all(counts[k] < n for k, n in maximum.items())})
    add("element_probability", all(t["passed"] for t in triggered), triggered,
        "表3：联合计数上限，仅用于中性质量<2000 Da", chem.monoisotopic_mass(raw) < 2000 and organic)
    return checks


def _half_grid(keys, bounds, masses, upper_mass):
    if not keys:
        return np.array([0.0]), np.empty((1, 0), dtype=np.int32)
    sizes = [bounds[k][1] - bounds[k][0] + 1 for k in keys]
    size = math.prod(sizes)
    if size > 2000000:
        raise ValueError("元素范围过宽，单侧枚举超过 2000000；请缩小元素上限")
    grid = np.indices(sizes, dtype=np.int32).reshape(len(keys), -1).T
    grid += np.array([bounds[k][0] for k in keys], dtype=np.int32)
    mass = grid @ np.array([masses[k] for k in keys])
    selected = mass <= upper_mass
    mass, grid = mass[selected], grid[selected]
    order = np.argsort(mass, kind="stable")
    return mass[order], grid[order]


def _isotope_similarity(observed, predicted, tolerance):
    """Cosine on the union of nominal isotope channels and unmatched observations.

    Sum resolved observations into their nearest expected channel within tolerance.
    Keep every missing expected channel (observed=0) and every extra observation
    (expected=0) in the norms; never crop the prediction to the observed range.
    """
    observed = chem.peak_array(observed)
    predicted = chem.peak_array(predicted)
    matched = np.zeros(len(predicted))
    extras = []
    for mz, intensity in observed:
        index = int(np.argmin(abs(predicted[:, 0] - mz)))
        if abs(predicted[index, 0] - mz) <= tolerance:
            matched[index] += intensity
        else:
            extras.append(intensity)
    dot = np.dot(matched, predicted[:, 1])
    norm = np.linalg.norm(np.r_[matched, extras]) * np.linalg.norm(predicted[:, 1])
    return float(np.clip(dot / norm, 0, 1))


def search(mz, tolerance_ppm, charge, adducts, elements=None, rules=None,
           isotopes_observed=None, top=20):
    """Rank formula candidates; isotopes_observed must be one reviewed envelope.

    Isotope similarity is an unsquared cosine on nominal channels, using raw
    intensities, with zero-filled missing/extra channels (see helper above).
    It is a fit convention, not a detection model or an identity probability.
    """
    started = perf_counter()
    mz = chem.finite(mz, "m/z", positive=True)
    tolerance_ppm = chem.finite(tolerance_ppm, "tolerance_ppm", positive=True)
    if tolerance_ppm >= 1e6:
        raise ValueError("tolerance_ppm 必须小于 1000000")
    z = chem.charge_value(charge)
    top = chem.integer(top, "top", 1)
    options = rule_options(rules)
    if not isinstance(adducts, (list, tuple)) or not adducts:
        raise ValueError("必须显式指定非空 adducts 列表")
    adducts = list(dict.fromkeys(adducts))
    specs = [chem.adduct_spec(a) for a in adducts]
    if any(s["charge"] != z for s in specs):
        raise ValueError("所有 adducts 必须与带符号的 charge 一致")
    elements = DEFAULT_ELEMENTS if elements is None else elements
    if not isinstance(elements, dict) or not elements:
        raise ValueError("elements 不能为空")
    bounds, masses = {}, {}
    for key, pair in elements.items():
        chem.isotope_rows(key)
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("元素范围应为 [最少数目, 最多数目]")
        lo, hi = (chem.integer(v, key + " 范围", 0) for v in pair)
        if lo > hi:
            raise ValueError("元素下限不能大于上限")
        bounds[key] = (lo, hi)
        masses[key] = chem.monoisotopic_mass({key: 1})
    if isotopes_observed is not None:
        isotopes_observed = chem.peak_array(isotopes_observed).tolist()
    # Balance products of range sizes, not numbers of elements.
    halves, sizes = [[], []], [1, 1]
    for key in sorted(bounds, key=lambda k: bounds[k][1] - bounds[k][0], reverse=True):
        side = 0 if sizes[0] <= sizes[1] else 1
        halves[side].append(key)
        sizes[side] *= bounds[key][1] - bounds[key][0] + 1
    windows = []
    for spec in specs:
        shift = sum(chem.monoisotopic_mass({k: 1}) * n for k, n in spec["delta"].items()) - z * chem.ELECTRON_MASS
        # Invert |observed-theoretical|/theoretical <= ppm exactly.
        eps = tolerance_ppm * 1e-6
        windows.append(((mz / (1 + eps) * abs(z) - shift) / spec["multiplier"],
                        (mz / (1 - eps) * abs(z) - shift) / spec["multiplier"]))
    upper = max(w[1] for w in windows)
    left_mass, left_counts = _half_grid(halves[0], bounds, masses, upper)
    right_mass, right_counts = _half_grid(halves[1], bounds, masses, upper)
    candidates = []
    within_count = passed_count = 0
    for adduct, (lower, upper) in zip(adducts, windows):
        starts = np.searchsorted(right_mass, lower - left_mass - 1e-10, side="left")
        ends = np.searchsorted(right_mass, upper - left_mass + 1e-10, side="right")
        if int(np.sum(ends - starts)) > 200000:
            raise ValueError("容差内组合超过 200000，请缩小元素范围或容差")
        for i in np.flatnonzero(ends > starts):
            for j in range(starts[i], ends[i]):
                counts = dict(zip(halves[0] + halves[1], [int(n) for n in (*left_counts[i], *right_counts[j])]))
                counts = {k: n for k, n in counts.items() if n}
                if not counts:
                    continue
                try:
                    theoretical = chem.ion_mz(counts, adduct)
                except ValueError:
                    continue
                error = chem.ppm_error(mz, theoretical)
                if abs(error) > tolerance_ppm + 1e-8:
                    continue
                within_count += 1
                checks = rule_checks(counts, options)
                applicable = [r["passed"] for r in checks.values() if r["passed"] is not None]
                passed = all(applicable)
                passed_count += int(passed)
                if options["filter"] and not passed:
                    continue
                mass_score = max(0.0, 1 - abs(error) / tolerance_ppm)
                rule_score = sum(applicable) / len(applicable) if applicable else 1.0
                similarity = None
                if isotopes_observed is not None:
                    prediction = chem.isotope_pattern(counts, charge=z, adduct=adduct)
                    similarity = _isotope_similarity(isotopes_observed, prediction, 0.1 / abs(z))
                # Empirical ranking weights, not calibrated identification probabilities.
                score = (0.5 * mass_score + 0.5 * rule_score) if similarity is None else (0.3 * mass_score + 0.2 * rule_score + 0.5 * similarity)
                candidates.append({"formula": chem.format_formula(counts), "composition": counts,
                    "adduct": adduct, "mz": theoretical, "ppm_error": error,
                    "rdbe": checks["rdbe"]["value"], "rule_checks": checks,
                    "isotope_similarity": similarity, "score": score, "status": "候选"})
    candidates.sort(key=lambda c: (-c["score"], abs(c["ppm_error"]), c["formula"], c["adduct"]))
    gap = candidates[0]["score"] - candidates[1]["score"] if len(candidates) > 1 else None
    ambiguity = {"candidate_count_within_tolerance": within_count, "candidate_count_after_rules": len(candidates),
                 "top1_top2_score_gap": gap, "ambiguous": within_count != 1,
                 "note": "候选数量仅针对指定元素范围与加合物；单个候选也不能证明结构"}
    result = candidates[:top]
    for candidate in result:
        candidate["ambiguity"] = dict(ambiguity)
    return {"candidates": result, "ambiguity": ambiguity,
            "summary": chem.summary("formula-search", {"mz": mz, "tolerance_ppm": tolerance_ppm,
                "charge": z, "adducts": adducts, "elements": bounds, "rules": options, "top": top,
                "isotopes_observed": isotopes_observed, "isotope_match_tolerance_da": 0.1 / abs(z),
                "isotope_similarity_definition": {
                    "method": "nominal-channel-union-cosine", "squared": False,
                    "alignment": "观测峰归入容差内最近的理论名义同位素通道，同通道强度求和；等距取低 m/z",
                    "missing_expected": "保留全部理论通道，缺失观测填0，含未观测尾部",
                    "extra_observed": "包络内未匹配峰作为理论强度为0的独立通道，计入观测范数",
                    "prediction_min_rel": 1e-4, "intensity_transform": "none",
                    "scope": "只比较调用方提供的单个包络；不是检测限模型或鉴定概率"},
                "score_weights": {"mass": 0.5 if isotopes_observed is None else 0.3,
                                  "rules": 0.5 if isotopes_observed is None else 0.2,
                                  "isotopes": 0 if isotopes_observed is None else 0.5}},
                {"within_tolerance": within_count, "rules_passed": passed_count, "returned": len(result),
                 "left_states": len(left_mass), "right_states": len(right_mass)},
                [chem.EMPIRICAL, "有机小分子规则不涵盖金属配合物、自由基及全部七条黄金规则；默认只评分、不硬过滤"], started)}
