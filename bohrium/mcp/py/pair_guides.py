"""Validate the data-dependent parts of plot-b before rendering an edited pair.

These checks use the saved measurements, not guessed labels or SVG coordinates.
The renderer owns placement. Unknown free text or decorative colours merit a
review, whereas a contradictory measurement must not be exported unnoticed.
"""

import math
import re
import unicodedata


_NUMBER = r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)"
_RATIO = re.compile(r"(?:raw|原始)?(?:i?_?d/i?_?g|峰高比|峰比)[:=]?" + _NUMBER, re.I)
_TM = re.compile(r"(?:tm[:=]?)?" + _NUMBER + r"(°?C|摄氏度)?", re.I)


def _short(value):
    return str(value)[:80] if value is not None else "缺失"


def _add(issues, code, message, expected, actual, blocking=True):
    issues.append(
        dict(
            element_id="plot-b",
            code="PAIR_" + code,
            message=_short(message),
            expected=_short(expected),
            actual=_short(actual),
            blocking=blocking,
        )
    )


def _number(v):
    return type(v) in (float, int) and math.isfinite(v)


def _same(a, b):
    return _number(a) and _number(b) and math.isclose(a, b, rel_tol=1e-10, abs_tol=1e-12)


def _xy(value):
    return isinstance(value, (list, tuple)) and len(value) == 2 and all(map(_number, value))


def _match_points(expected, actual):
    if not isinstance(actual, list) or len(expected) != len(actual) or not all(map(_xy, actual)):
        return False
    return all(
        _same(a, x) and _same(b, y) for (a, b), (x, y) in zip(sorted(expected), sorted(actual))
    )


def _label(issues, name, expected, actual, pattern, hidden):
    """Recognize a single measurement and allow rounding at the printed precision."""
    tm = pattern is _TM
    target = f"{name} {expected:g} °C" if tm else f"Raw ID/IG = {expected:.4f}"
    text = (
        unicodedata.normalize("NFKC", actual[:160]).replace("−", "-")
        if isinstance(actual, str)
        else ""
    )
    clean = re.sub(r"\s+", "", text)
    if clean.startswith("(") and clean.endswith(")"):
        clean = clean[1:-1]
    match = pattern.fullmatch(clean) if len(text) < 160 else None
    code = "TM_LABEL" if tm else "RAW_RATIO"
    if not match:
        # An empty legend entry is data loss. A custom caption is not proof of a wrong value.
        missing = actual is None or (isinstance(actual, str) and not actual.strip())
        _add(
            issues, code, f"请核对{name}图例数值", target, actual, blocking=missing and not hidden
        )
        return
    token = match[1].lower()
    mantissa, _, exponent = token.partition("e")
    digits = len(mantissa.partition(".")[2])
    power = int(exponent or "0") - digits
    half_step = 0.5 * 10.0 ** min(307, max(-307, power))
    if not math.isclose(
        float(token), expected, rel_tol=1e-12, abs_tol=half_step + math.ulp(expected)
    ):
        _add(issues, code, f"{name}图例与测量值不符", target, text, blocking=not hidden)
    elif tm and not match[2]:
        _add(issues, code, f"请核对{name}图例温度单位", target, text, False)


def _colour(issues, pres, series_key, label, colour):
    # Compare only explicit hex colours. Different styles or a hand-picked guide
    # colour do not by themselves invalidate the measured x/y coordinates.
    def rgb(c):
        if isinstance(c, str) and re.fullmatch(r"#[a-f0-9]{3}(?:[a-f0-9]{3})?", c, re.I):
            return c.lower() if len(c) == 7 else "#" + "".join(ch * 2 for ch in c[1:].lower())

    stroke = pres.get("series", {}).get(series_key, {}).get("stroke")
    if rgb(stroke) and rgb(colour) and rgb(stroke) != rgb(colour):
        _add(issues, "GUIDE_COLOUR", f"{label}标线与曲线颜色不同，请复核", stroke, colour, False)


def _raman(issues, metrics, pres, rows, hidden):
    pair = pres["pair"]
    base = metrics["baseline"]
    peaks = [(metrics["D"], metrics["raw_heights"][0]), (metrics["G"], metrics["raw_heights"][1])]
    if not all(map(_xy, peaks)) or not _number(metrics["raw_ratio"]):
        raise ValueError
    _label(issues, "原始峰比", metrics["raw_ratio"], pair.get("rawLabel"), _RATIO, hidden)
    if pair.get("autoLegend") is not True:
        # The original renderer paints the raw swatch in a fixed colour.
        _colour(issues, pres, "series|value|s:value", "原始光谱", "#143F5A")
    if not _match_points(peaks, pair.get("peaks")):
        _add(issues, "PEAK_GUIDES", "D/G 峰高标线与峰顶不符", peaks, pair.get("peaks"))
    actual = pair.get("baseline")
    if not isinstance(actual, dict):
        _add(issues, "BASELINE", "缺少线性基线", "线性拟合参数", actual)
        return
    for key, label in (("slope", "斜率"), ("intercept", "截距")):
        if not _same(base[key], actual.get(key)):
            _add(
                issues,
                "BASELINE_" + key.upper(),
                f"基线{label}与拟合结果不符",
                base[key],
                actual.get(key),
            )
    if not _match_points(base["windows"], actual.get("windows")):
        _add(
            issues,
            "BASELINE_WINDOWS",
            "图示窗口与基线拟合区间不符",
            base["windows"],
            actual.get("windows"),
        )
    limits = pair.get("limits")
    if not _xy(limits) or not limits[0] <= peaks[0][0] < peaks[1][0] <= limits[1]:
        _add(issues, "BASELINE_LIMITS", "基线未覆盖两处峰位", [p[0] for p in peaks], limits)
    elif rows:
        lo, hi = min(r[0] for r in rows), max(r[0] for r in rows)
        if not (_same(limits[0], lo) and _same(limits[1], hi)):
            _add(
                issues,
                "BASELINE_LIMITS",
                "基线显示范围与实测范围不同，请复核",
                [lo, hi],
                limits,
                False,
            )
    if pair.get("transitions"):
        _add(issues, "UNEXPECTED_TM", "光谱中存在多余的 Tm 标线", "无", "存在")


def _dsf(issues, metrics, pres, rows, hidden):
    pair, tm = pres["pair"], metrics["tm"]
    if not isinstance(tm, dict) or len(tm) != 2 or not all(map(_number, tm.values())):
        raise ValueError
    labels = pair.get("legendSuffix") or {}
    for name, temp in tm.items():
        _label(issues, name, temp, labels.get(name), _TM, hidden)
    points = pair.get("transitions")
    if not isinstance(points, list) or len(points) != len(tm):
        _add(
            issues,
            "TM_GUIDES",
            "Tm 标线数量与组数不符",
            len(tm),
            len(points) if isinstance(points, list) else None,
        )
        return
    # The line endpoint must be the observed signal at the reported Tm.
    # Index only the two target observations; do not copy the full table.
    y = {name: value for x, value, name in rows if name in tm and x == tm[name]}
    if set(y) != set(tm):
        _add(issues, "TM_SIGNAL", "找不到部分 Tm 对应的实测信号", list(tm), list(y), False)
    remaining = set(tm)
    for point in sorted(points, key=lambda p: len(p) if isinstance(p, list) else 0, reverse=True):
        if not isinstance(point, list) or len(point) < 3 or not _xy(point[:2]):
            _add(issues, "TM_GUIDES", "缺少有效的 Tm 标线坐标", "温度与荧光强度", point)
            continue
        x, value, colour = point[:3]
        named = len(point) >= 4 and isinstance(point[3], str)
        candidates = [
            name
            for name in sorted(remaining)
            if (not named or point[3] == name)
            and _same(tm[name], x)
            and (name not in y or _same(y[name], value))
        ]
        if not candidates:
            expected = [(k, tm[k], y.get(k)) for k in tm if k in remaining]
            _add(issues, "TM_GUIDES", "Tm 标线与样品、温度或实测荧光不符", expected, point)
            continue
        name = candidates[0]
        remaining.remove(name)
        # Renderer 3 resolves a named transition from the live series colour.
        # Its stored third item is just a fallback and can be stale after recolouring.
        if named and pair.get("autoLegend") is True:
            continue
        if len(candidates) == 1 and (named or sum(_same(x, t) for t in tm.values()) == 1):
            _colour(issues, pres, "group|series|s:" + name, name, colour)
    if pair.get("baseline"):
        _add(issues, "UNEXPECTED_BASELINE", "热转变图存在无对应计算的光谱基线", "无", "存在")


def guide_report(doc):
    """Return plain diagnostics for the existing pair document, without rendering or mutation."""
    meta = doc.get("meta") if isinstance(doc, dict) else None
    recipe = meta.get("recipe") if isinstance(meta, dict) else None
    if recipe not in ("her_raman", "kinetics_dsf"):
        return dict(status="not_applicable", issues=[])
    issues = []
    try:
        chart = next(el["chart"] for el in doc["elements"] if el.get("id") == "plot-b")
        pres = chart.get("presentation", {})
        pair = pres.get("pair")
        if (
            not isinstance(pair, dict)
            or not pair
            or (
                "pair_measurements_v1" not in meta
                and not any(k in pair for k in ("baseline", "transitions"))
            )
        ):
            _add(
                issues,
                "GUIDES_MISSING",
                "请核对右图的测量辅助线",
                "保留计算标线",
                "缺少标线设置",
                "pair_measurements_v1" in meta,
            )
        else:
            hidden = pres.get("legend", {}).get("position") == "none" and (
                recipe == "kinetics_dsf" or pair.get("autoLegend") is True
            )
            if hidden:
                _add(
                    issues,
                    "LEGEND_HIDDEN",
                    "已隐藏带有测量值的图例，请复核",
                    "显示数值",
                    "图例隐藏",
                    False,
                )
            rows = chart.get("data", {}).get("inline", {}).get("rows", [])
            check = _raman if recipe == "her_raman" else _dsf
            check(issues, meta["metrics"], pres, rows, hidden)
    except StopIteration:
        _add(issues, "PANEL_MISSING", "缺少原右图", "plot-b", None, "pair_measurements_v1" in meta)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, OverflowError):
        _add(
            issues,
            "GUIDES_UNVERIFIED",
            "无法识别旧记录或自定义标线，请人工核对",
            "已保存的测量值与标线",
            "信息不完整",
            False,
        )
    status = (
        "issue" if any(i["blocking"] for i in issues) else "needs_review" if issues else "pass"
    )
    return dict(status=status, issues=issues)
