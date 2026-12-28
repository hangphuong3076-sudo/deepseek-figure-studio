"""Repeated-scan diagnostics; thresholds are empirical defaults, not literature values."""
import re

import numpy as np

from .xps_elements import _REGION_SUFFIX, _survey_spectrum, detect_elements, _lines

DRIFT_BE_EV = 0.2
DRIFT_AREA_PCT = 10
DRIFT_OVERLAP = 0.8
DRIFT_SMOOTH_POINTS = 9


def _same_setting(a, b):
    if a is None or b is None:
        return a == b
    return bool(np.isclose(a, b, rtol=1e-9, atol=1e-12))


def normalize_region(value):
    value = re.sub(r"\s+", "", _REGION_SUFFIX.sub("", str(value or "")).lower())
    subshell = re.fullmatch(r"([a-z]{1,2}\d[spdf])(?:\d(?:/\d)?)?", value)
    if subshell:
        return subshell[1]
    element = next((item for symbol, item in _lines()["elements"].items() if symbol.lower() == value), None)
    if element:
        line = next((line for line in element["lines"] if line.get("role") == "main"), None)
        if line:
            match = re.search(r"\d[spdf]", line["line"], re.I)
            if match:
                return value + match[0].lower()
    return value


def check_drift(dataset):
    result = {"groups": [], "warnings": []}
    if dataset.get("technique") != "xps":
        return result
    from scipy.integrate import trapezoid
    from scipy.signal import savgol_filter
    shift = (detect_elements(dataset) or {}).get("charge_shift_eV", 0)
    groups = []
    for index, block in enumerate(dataset.get("blocks", [])):
        spectrum = _survey_spectrum(dataset, block, result["warnings"])
        if spectrum is None:
            continue
        x, y = spectrum["x"] + shift, spectrum["y"]
        smooth = savgol_filter(y, min(DRIFT_SMOOTH_POINTS, len(y) if len(y) % 2 else len(y) - 1), 2)
        background = np.interp(x, [x[0], x[-1]], [y[0], y[-1]])
        item = {"index": index, "peak_be": float(x[np.argmax(smooth)]),
                "area": float(trapezoid(y - background, x)),
                "acquisition": dict(block.get("acquisition") or {})}
        acquisition = item["acquisition"]
        if all(isinstance(acquisition.get(k), (int, float)) and
               np.isfinite(acquisition[k]) and acquisition[k] > 0 for k in ("scans", "dwell_s")):
            column = next(c for c in block["columns"] if c["role"] == "y")
            unit = column.get("unit", "").lower().replace(" ", "")
            # Readers preserve ordinate values; rate-valued files need no second conversion.
            item["area_cps"] = item["area"] if unit in ("cps", "counts/s", "count/s", "c/s") else (
                item["area"] / (acquisition["scans"] * acquisition["dwell_s"]))
        time = block.get("time") or block.get("acquisition_time")
        if time is not None:
            item["time"] = time
        region = normalize_region(block.get("label"))
        bounds = (float(x[0]), float(x[-1]))
        def overlaps(other):
            overlap = max(0, min(bounds[1], other[1]) - max(bounds[0], other[0]))
            return overlap >= DRIFT_OVERLAP * max(bounds[1] - bounds[0], other[1] - other[0])
        group = next((g for g in groups if g["region"] == region and
                      all(overlaps(b) for b in g["ranges"])), None)
        if group is None:
            group = {"region": region, "blocks": [], "ranges": []}
            groups.append(group)
        group["blocks"].append(item)
        group["ranges"].append(bounds)
    for group in groups:
        if len(group["blocks"]) < 2:
            continue
        del group["ranges"]
        blocks = group["blocks"]
        group["delta_be"] = round(max(b["peak_be"] for b in blocks) - min(b["peak_be"] for b in blocks), 10)
        group["area_change_pct"] = None
        if any("area_cps" not in b for b in blocks):
            group["area_status"] = "无法比较（缺少扫描次数/驻留时间）"
        elif any(not _same_setting(b["acquisition"].get(k), blocks[0]["acquisition"].get(k))
                 for b in blocks for k in ("pass_energy", "step_ev")):
            group["area_status"] = "采集参数不同，未比较面积"
        else:
            initial_area = blocks[0]["area_cps"]
            group["area_change_pct"] = (max(abs(b["area_cps"] - initial_area) for b in blocks) /
                                         abs(initial_area) * 100 if abs(initial_area) > 1e-12 else None)
            group["area_status"] = "已按每秒计数比较" if group["area_change_pct"] is not None else "无法比较（首块面积为零）"
        group["flags"] = []
        if group["delta_be"] > DRIFT_BE_EV:
            group["flags"].append("可能荷电漂移")
        if group["area_change_pct"] is not None and group["area_change_pct"] > DRIFT_AREA_PCT:
            group["flags"].append("可能 X 射线损伤或样品变化")
        result["groups"].append(group)
    return result
