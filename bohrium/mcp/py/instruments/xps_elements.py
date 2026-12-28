import json
import re
from functools import lru_cache
from pathlib import Path

import numpy as np


_LINE_TABLE = Path(__file__).resolve().parents[3] / "presets" / "xps_element_lines.json"
_REGION_SUFFIX = re.compile(r"\s+(?:scan|region)\b.*$", re.IGNORECASE)
_LIGHT = frozenset(("C", "N", "O", "F"))
_REGION = re.compile(r"^([A-Z][a-z]?)(?:\s*)(\d[spdf])?", re.IGNORECASE)


@lru_cache(maxsize=1)
def _lines():
    with _LINE_TABLE.open(encoding="utf-8") as stream:
        table = json.load(stream)
    if table.get("schema") != "xps-element-lines/1" or not isinstance(
            table.get("elements"), dict):
        raise ValueError("XPS 元素谱线表格式无效")
    return table


def _symbol(value, table):
    value = str(value or "").strip()
    value = _REGION_SUFFIX.sub("", value).strip()
    match = _REGION.match(value)
    if not match:
        return None
    symbol, subshell = match.groups()
    symbol = next((key for key in table["elements"]
                   if key.casefold() == symbol.casefold()), None)
    if symbol is None:
        return None
    tail = value[match.end(1):]
    if tail and not tail[0].isspace() and not tail[0].isdigit():
        return None
    if subshell:
        if not any(line["line"].lower().startswith(subshell.lower())
                   for line in table["elements"][symbol]["lines"]):
            return None
        return symbol
    return symbol if value.casefold() == symbol.casefold() else None


def _source_energy(dataset):
    value = (dataset.get("acquisition") or {}).get("source_energy")
    if isinstance(value, dict):
        value = value.get("value")
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if np.isfinite(value) else None


def _survey_spectrum(dataset, block, warnings):
    columns = block.get("columns") or []
    x_index = next((i for i, column in enumerate(columns)
                    if column.get("role") == "x"), None)
    y_indices = [i for i, column in enumerate(columns)
                 if column.get("role") == "y"]
    if x_index is None or not y_indices:
        return None
    x_column = columns[x_index]
    quantity = str(x_column.get("quantity") or "").lower()
    name = str(x_column.get("name") or "").lower()
    kinetic = bool(re.search(r"kinetic|\bke\b", quantity + " " + name))
    energy = _source_energy(dataset) if kinetic else None
    if kinetic and energy is None:
        warning = "全谱区块“%s”使用动能轴，但缺少 X 射线源能量；已跳过全谱元素检出" % block["label"]
        if warning not in warnings:
            warnings.append(warning)
        return None
    values = []
    for row in block.get("rows") or []:
        try:
            x = float(row[x_index])
            ys = [float(row[i]) for i in y_indices
                  if i < len(row) and row[i] is not None and np.isfinite(float(row[i]))]
        except (IndexError, TypeError, ValueError):
            continue
        if not np.isfinite(x) or not ys:
            continue
        values.append((energy - x if kinetic else x, float(np.mean(ys))))
    if len(values) < 5:
        return None
    values.sort(key=lambda point: point[0])
    x = np.asarray([point[0] for point in values], dtype=float)
    y = np.asarray([point[1] for point in values], dtype=float)
    if np.any(np.diff(x) <= 0):
        unique, indexes = np.unique(x, return_index=True)
        x, y = unique, y[indexes]
    if len(x) < 5:
        return None
    step = float(np.median(np.diff(x)))
    if not np.isfinite(step) or step <= 0:
        return None
    from scipy.signal import find_peaks, savgol_filter
    window = max(5, int(round(2.0 / step)))
    if window % 2 == 0:
        window += 1
    smooth = savgol_filter(y, window, 2) if len(x) > window else y
    # 噪声取二阶差分的稳健估计，避免平滑窗口过小时残差为 0
    second = np.diff(y, 2)
    sigma = 1.4826 * float(np.median(np.abs(second - np.median(second)))) / np.sqrt(6)
    prominence_floor = max(6 * sigma, 0.003 * float(np.ptp(y)))
    peaks, properties = find_peaks(
        smooth, prominence=prominence_floor,
        distance=max(1, int(round(1.2 / step))))
    prominences = properties.get("prominences", np.asarray([], dtype=float))
    max_prominence = float(np.max(prominences)) if len(prominences) else 0.0
    found = []
    for index, prominence in zip(peaks, prominences):
        found.append({
            "be_eV": float(x[index]),
            "prominence": float(prominence),
            "rel": float(prominence / max_prominence) if max_prominence else 0.0,
        })
    return {"x": x, "y": y, "peaks": found, "step": step}


def _in_auger_band(value, table):
    for band in table.get("auger_al_ka", []):
        bounds = band.get("be_eV", [])
        if len(bounds) == 2 and bounds[0] <= value <= bounds[1]:
            return band.get("label", "俄歇峰")
    return None


def _survey_matches(dataset, blocks, table, warnings):
    survey_candidates = []
    for block in blocks:
        label = str(block.get("label") or "")
        x_index = next((i for i, column in enumerate(block.get("columns", []))
                        if column.get("role") == "x"), None)
        if x_index is None:
            continue
        values = [row[x_index]
                  for row in block.get("rows") or []
                  if len(row) > x_index and isinstance(row[x_index], (int, float))]
        span = float(max(values) - min(values)) if len(values) > 1 else 0.0
        is_survey = (re.search(r"survey|wide|全谱|^su1s$", label, re.IGNORECASE)
                     is not None or span >= 500)
        if not is_survey:
            continue
        spectrum = _survey_spectrum(dataset, block, warnings)
        if spectrum:
            survey_candidates.append((span, len(spectrum["x"]), block, spectrum))
    if not survey_candidates:
        return None, [], 0.0, 1.0, (0.0, 0.0)
    _, _, survey, spectrum = max(survey_candidates, key=lambda item: (item[0], item[1]))
    peaks = spectrum["peaks"]
    in_c1s = [peak for peak in peaks if 280 <= peak["be_eV"] <= 296]
    if not in_c1s:
        warnings.append("全谱未在 280–296 eV 找到 C 1s 荷电校正峰；位移设为 0 eV")
        shift = 0.0
    else:
        # 取窗口内强度不低于最强峰一半的最低结合能峰：K 2p、碳酸盐等都位于 C–C 高能侧
        strongest = max(peak["prominence"] for peak in in_c1s)
        charge_peak = min((peak for peak in in_c1s if peak["prominence"] >= 0.5 * strongest),
                          key=lambda peak: peak["be_eV"])
        shift = 284.8 - charge_peak["be_eV"]
        if abs(shift) > 15:
            warnings.append("C 1s 荷电校正位移超过 ±15 eV；位移设为 0 eV")
            shift = 0.0
    return survey["label"], [
        dict(peak, corrected_eV=peak["be_eV"] + shift) for peak in peaks
    ], float(shift), float(spectrum["step"]), (
        float(spectrum["x"][0] + shift), float(spectrum["x"][-1] + shift))


def _evidence(line, peak, shift=None):
    return {
        "kind": "survey", "line": line["line"],
        "expected_eV": float(line["be_eV"]),
        "observed_eV": float(peak["be_eV"]),
        "shift_eV": float(peak["corrected_eV"] - line["be_eV"] if shift is None else shift),
        "rel": float(peak["rel"]),
    }


def _nondiagnostic(value, table):
    return _in_auger_band(value, table) or next((
        band.get("label") for band in table.get("nondiagnostic_bands", [])
        if band["be_eV"][0] <= value <= band["be_eV"][1]), None)


def _survey_hypotheses(elements_table, peaks, step, survey_range, claimed, table):
    """每个元素、每个可能的主线峰形成一个假设：主线 + 在同一化学位移下吻合的双峰/次级线。"""
    partner_tol, secondary_tol = max(0.8, 0.75 * step), max(1.5, step)
    lo, hi = survey_range

    def nearest(expected, tolerance, excluded):
        options = [(abs(peak["corrected_eV"] - expected), index)
                   for index, peak in enumerate(peaks)
                   if index not in excluded and abs(peak["corrected_eV"] - expected) <= tolerance]
        return min(options)[1] if options else None

    hypotheses = []
    for symbol, element in elements_table.items():
        if symbol in _LIGHT:
            continue
        main = next((line for line in element["lines"] if line.get("role") == "main"), None)
        if main is None:
            continue
        for index, peak in enumerate(peaks):
            shift = peak["corrected_eV"] - main["be_eV"]
            if index in claimed or peak["rel"] < 0.02 or not -3 <= shift <= 6 or \
                    _nondiagnostic(peak["corrected_eV"], table):
                continue
            used, evidence, confirmations, missing = {index}, [_evidence(main, peak, shift)], 0, None
            for line in element["lines"]:
                role = line.get("role")
                expected = line["be_eV"] + shift
                if role not in ("partner", "secondary") or not lo <= expected <= hi:
                    continue
                match = nearest(expected, partner_tol if role == "partner" else secondary_tol,
                                set(claimed) | used)
                other = peaks[match] if match is not None else None
                if role == "partner":
                    if other and 0.2 * peak["rel"] <= other["rel"] <= 1.1 * peak["rel"]:
                        confirmations += 1
                        used.add(match)
                        evidence.append(_evidence(line, other))
                    elif line["be_eV"] - main["be_eV"] >= max(5.0, 3 * step) and peak["rel"] >= 0.05:
                        missing = "可分辨的 %s 未出现" % line["line"]
                elif other and other["rel"] <= peak["rel"]:
                    confirmations += 1
                    used.add(match)
                    evidence.append(_evidence(line, other))
            hypotheses.append({"symbol": symbol, "confirmations": confirmations,
                               "missing": missing, "rel": peak["rel"], "main_index": index,
                               "used": used, "evidence": evidence})
    hypotheses.sort(key=lambda item: (
        -(item["confirmations"] if not item["missing"] else -1), -item["rel"]))
    return hypotheses


def _narrow_signal(dataset, block, element, shift):
    """窄谱主线位置的信噪比：最显著峰的突出度 / 平滑后噪声。需要已知荷电位移。"""
    spectrum = _survey_spectrum(dataset, block, [])
    if not spectrum:
        return None
    main = next((line for line in element["lines"] if line.get("role") == "main"), None)
    if main is None:
        return None
    from scipy.signal import find_peaks, savgol_filter
    x, y = spectrum["x"] + shift, spectrum["y"]
    window = max(5, int(round(1.0 / spectrum["step"])))
    if window % 2 == 0:
        window += 1
    if len(y) <= window:
        return None
    smooth = savgol_filter(y, window, 2)
    second = np.diff(y, 2)
    sigma = 1.4826 * float(np.median(np.abs(second - np.median(second)))) / np.sqrt(6)
    sigma = max(sigma / np.sqrt(window), 1e-12)
    peaks, properties = find_peaks(smooth, prominence=0)
    best = max(((float(prominence), float(x[index]))
                for index, prominence in zip(peaks, properties["prominences"])
                if -3 <= x[index] - main["be_eV"] <= 6), default=None)
    if best is None:
        return {"line": main["line"], "snr": 0.0, "observed_eV": None}
    return {"line": main["line"], "snr": float(round(best[0] / sigma, 1)),
            "observed_eV": round(best[1], 2)}


def detect_elements(dataset, use_regions=True):
    if not isinstance(dataset, dict) or dataset.get("technique") != "xps":
        return None
    table = _lines()
    elements_table = table["elements"]
    blocks = dataset.get("blocks") or []
    warnings = list(dataset.get("warnings") or [])
    by_symbol = {}

    if use_regions:
        for block in blocks:
            symbol = _symbol(block.get("label"), table)
            if not symbol:
                continue
            record = elements_table[symbol]
            found = by_symbol.setdefault(symbol, {
                "symbol": symbol, "z": record["z"], "category": record["category"],
                "confidence": "region", "auto_checked": True, "evidence": [], "notes": [],
            })
            evidence = {"kind": "region", "block": str(block.get("label") or block.get("id") or "")}
            if evidence not in found["evidence"]:
                found["evidence"].append(evidence)

    survey_block, peaks, charge_shift, step, survey_range = _survey_matches(
        dataset, blocks, table, warnings)
    claimed = {}

    def record(symbol, confidence, evidence, notes=None):
        found = by_symbol.get(symbol)
        if found and found["auto_checked"]:
            found["evidence"].extend(evidence)
            return
        element = elements_table[symbol]
        by_symbol[symbol] = {
            "symbol": symbol, "z": element["z"], "category": element["category"],
            "confidence": confidence, "auto_checked": confidence != "candidate",
            "evidence": evidence, "notes": list(notes or []),
        }

    # C/N/O/F 1s 先认定；被占用的峰不能再作为其他元素的证据
    for symbol in ("C", "N", "O", "F"):
        main = elements_table[symbol]["lines"][0]
        options = [(peak["prominence"], index) for index, peak in enumerate(peaks)
                   if index not in claimed and peak["rel"] >= 0.03 and
                   -3 <= peak["corrected_eV"] - main["be_eV"] <= 6 and
                   not _nondiagnostic(peak["corrected_eV"], table)]
        if options:
            index = max(options)[1]
            claimed[index] = symbol
            record(symbol, "medium", [_evidence(main, peaks[index])])

    # 其余元素：每个峰只归属一个元素；按确认谱线数、主线强度依次认定
    candidates = []
    for hypothesis in _survey_hypotheses(elements_table, peaks, step, survey_range, claimed, table):
        symbol = hypothesis["symbol"]
        if symbol in by_symbol and by_symbol[symbol]["confidence"] != "region":
            continue
        if hypothesis["used"] & set(claimed):
            continue
        if hypothesis["confirmations"] >= 1 and not hypothesis["missing"]:
            for index in hypothesis["used"]:
                claimed[index] = symbol
            record(symbol, "high", hypothesis["evidence"])
        elif hypothesis["rel"] >= 0.03:
            candidates.append(hypothesis)
    seen = set()
    shortlisted = []
    for hypothesis in sorted(candidates, key=lambda item: -item["rel"]):
        symbol = hypothesis["symbol"]
        if symbol in seen or symbol in by_symbol or hypothesis["main_index"] in claimed:
            continue
        seen.add(symbol)
        note = hypothesis["missing"] or "主线未获其他谱线确认"
        shared = [other["symbol"] for other in candidates
                  if other["main_index"] == hypothesis["main_index"] and other["symbol"] != symbol]
        if shared:
            note += "；同一峰也可能来自 " + "、".join(dict.fromkeys(shared))
        shortlisted.append((symbol, hypothesis["evidence"], note))
    for symbol, evidence, note in shortlisted[:8]:
        record(symbol, "candidate", evidence, [note])

    # 已采集窄谱不等于存在该元素：有全谱荷电位移时，检查窄谱主线位置有无信号
    if survey_block is not None and use_regions:
        for block in blocks:
            symbol = _symbol(block.get("label"), table)
            found = by_symbol.get(symbol)
            if not found or found["confidence"] != "region" or \
                    any(item["kind"] == "survey" for item in found["evidence"]):
                continue
            signal = _narrow_signal(dataset, block, elements_table[symbol], charge_shift)
            if signal is None:
                continue
            for item in found["evidence"]:
                if item["kind"] == "region" and item["block"] == str(block.get("label") or ""):
                    item["snr"] = signal["snr"]
            if signal["snr"] < 10 and not any(
                    item.get("snr", 0) >= 10 for item in found["evidence"]):
                found["auto_checked"] = False
                note = ("已采集 %s 窄谱，但 %s %s 位置未见明显信号（信噪比 %.1f），可能只是测了该区域"
                        % (block.get("label"), symbol, signal["line"], signal["snr"]))
                if note not in found["notes"]:
                    found["notes"].append(note)

    unassigned = []
    for index, peak in enumerate(peaks):
        if peak["rel"] < 0.03 or index in claimed:
            continue
        item = {
            "observed_eV": round(peak["be_eV"], 3),
            "corrected_eV": round(peak["corrected_eV"], 3),
            "rel": round(peak["rel"], 4),
        }
        label = _nondiagnostic(peak["corrected_eV"], table)
        if label:
            item["note"] = "可能是 %s" % label
        unassigned.append(item)

    def order(element):
        checked = element["auto_checked"]
        return (0 if checked and element["category"] == "metal" else
                1 if checked else 2,
                -element["evidence"][0].get("rel", 0) if not checked else 0,
                element["z"])

    output = [by_symbol[symbol] for symbol in by_symbol]
    output.sort(key=order)
    return {
        "schema": "xps-elements/1",
        "charge_shift_eV": round(charge_shift, 4),
        "survey_block": survey_block,
        "elements": output,
        "unassigned_peaks": unassigned,
        "warnings": list(dict.fromkeys(warnings)),
        "line_table": "presets/xps_element_lines.json",
    }
