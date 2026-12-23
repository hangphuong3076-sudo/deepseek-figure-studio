"""Compare only the pair recipe's own scientific labels to its stored measurements."""

import math
import re
import unicodedata


def _order(metrics):
    if "target_group" in metrics and "reference_group" in metrics:
        return metrics["target_group"], metrics["reference_group"]
    return metrics["order"]  # first-generation pair records


def _n(metrics):
    counts = set(metrics["n"].values())
    if len(counts) != 1:
        raise ValueError("各组重复数不一致")
    return counts.pop()


def canonical_labels(recipe, metrics):
    """The exact legacy spacing, precision and minus signs matter for byte replay."""
    if recipe == "her_raman":
        return {
            "note-b": f"ID/IG = {metrics['corrected_ratio']:.4f} (corrected)",
            "peak-D": f"D  {metrics['D']:g}",
            "peak-G": f"G  {metrics['G']:g}",
        }
    if recipe == "kinetics_dsf":
        target, reference = _order(metrics)
        return {
            "note-a": f"Mean ± SD   (n = {_n(metrics)})",
            "note-b": f"ΔTm ({target} − {reference}) = {metrics['delta_tm']:+.2f} °C",
        }
    return {}


_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
_REVIEW = ("REVIEW", "无法确认标注的完整含义，请对照计算结果复核。", False)


def _normalize(text):
    text = unicodedata.normalize("NFKC", text).translate(str.maketrans("−–—﹣", "----"))
    return re.sub(r"([+-])\s+(?=\d)", r"\1", text.strip())


def _matches(token, value):
    """A label rounded to its displayed decimal place is still valid."""
    number = float(token)
    mantissa, _, exponent = token.lower().partition("e")
    precision = len(mantissa.partition(".")[2]) - int(exponent or 0)
    if not math.isfinite(number) or not -300 <= precision <= 300:
        return False
    return math.isclose(number, value, abs_tol=0.5 * 10 ** (-precision) + 1e-12, rel_tol=0)


def _peak(name, text, metrics):
    names = re.findall(r"(?<![a-z])([dg])(?![a-z])", text.lower())
    # In particular, the exponent in cm⁻¹ is not a second observation.
    body = re.sub(r"cm\s*\^?\s*\{?\s*-\s*1\s*\}?|1\s*/\s*cm", "", text, flags=re.I)
    values = re.findall(_NUMBER, body)
    if len(names) != 1 or len(values) != 1 or re.search(r"\bnm\b|[±~]", text, re.I):
        return _REVIEW
    if names[0].upper() != name or not _matches(values[0], metrics[name]):
        return "PEAK", f"{name} 峰的名称或位移与实测峰位不符。", True


def _ratio(text, metrics):
    text = re.sub(r"[_()\s]", "", text.lower())
    text = text.replace("ᴅ", "d").replace("ɢ", "g")
    ratio = r"i?d[/⁄∕]i?g|峰高比|峰比|强度比"
    if not re.search(ratio, text):
        return _REVIEW
    text = re.sub(r"uncorrected|withoutbaselinecorrection|未扣(?:除)?基线|未校正", "raw", text)
    # A European decimal comma must not split a single value into two claims.
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    consider = None
    for part in re.split(r"[,;，；、]", text):
        values = re.findall(_NUMBER, part)
        if len(values) != 1 or re.search(r"[±%~]", part):
            consider = _REVIEW
            continue
        raw = bool(re.search(r"raw|原始|未处理", part))
        corrected = bool(re.search(r"corrected|baselinesubtracted|扣(?:除)?基线|校正", part))
        if raw and corrected:
            consider = _REVIEW
            continue
        if not raw and not corrected:
            if not re.search(ratio, part) or any(
                _matches(values[0], metrics[k]) for k in ("raw_ratio", "corrected_ratio")
            ):
                consider = _REVIEW
                continue
        elif _matches(values[0], metrics["raw_ratio" if raw else "corrected_ratio"]):
            continue
        return "RATIO", "D/G 峰高比与原始或扣基线后的计算口径不符。", True
    return consider


def _spread(text, metrics):
    # Check each group's count. A sample ID such as N2 isn't a count declaration.
    counts = re.findall(r"(?<![a-z])n(?:\s*[=:]\s*|\s+)(" + _NUMBER + r")", text, re.I)
    if counts and set(map(float, counts)) != {_n(metrics)}:
        return "N", "标注的重复数与实际重复列数不符。", True
    sd = re.search(r"\bs\.?\s*d\b|\bstd(?:\.?\s*dev)?\b|standard deviation|标准差", text, re.I)
    sem = re.search(r"\bs\.?\s*e\.?\s*m\b|\bse\b|standard error|标准误", text, re.I)
    if sem and not sd:
        return "SPREAD", "误差棒表示样本 SD，不能标为 SEM。", True
    if not counts or not sd or sem:
        return _REVIEW


def _temperature(text, metrics):
    target, reference = (re.escape(_normalize(s)) for s in _order(metrics))
    sub = r"\s*(?:-|minus|减去?)\s*"
    delta = r"Δ\s*T[_ ]?m|delta\s*t[_ ]?m|温差"

    def comparison(first, second):
        # Match the full comparison, not fragments of names like WT-mut or WT control.
        return re.search(
            rf"(?:^|[\[(=:,;、]|(?i:{delta}))\s*"
            rf"({first}{sub}{second})"
            rf"(?=\s*(?:$|[\])=:,;、≈])|\s+\(?\s*{_NUMBER}\s*°C\b)",
            text,
        )

    direct = comparison(target, reference)
    reverse = comparison(reference, target)
    if direct and reverse:  # A-A-A can mean either (A-A) minus A or A minus (A-A).
        return _REVIEW
    if reverse:
        return "DIRECTION", "温差的比较方向与已确认的参照组相反。", True
    if not direct and not re.search(delta, text, re.I):
        return _REVIEW
    # Remove sample names first, including names containing digits, signs or dots.
    if direct:
        text = text[: direct.start(1)] + text[direct.end(1) :]
    values = re.findall(_NUMBER, text)
    if len(values) != 1 or re.search(r"°\s*F|[±~]", text, re.I):
        return _REVIEW
    if not direct and re.search(r"\w" + sub + r"[^\W\d_]", text, re.I):
        return _REVIEW
    if not _matches(values[0], metrics["delta_tm"]):
        return "DELTA_TM", "温差的数值或正负号与计算结果不符。", True
    if not direct:
        return _REVIEW


def _check(recipe, key, text, metrics):
    if key.startswith("peak-"):
        return _peak(key[-1], text, metrics)
    if recipe == "her_raman":
        return _ratio(text, metrics)
    return _spread(text, metrics) if key == "note-a" else _temperature(text, metrics)


def annotation_report(doc):
    meta = doc.get("meta")
    if not isinstance(meta, dict):
        return dict(status="not_applicable", issues=[])
    recipe, metrics = meta.get("recipe"), meta.get("metrics")
    if recipe not in ("kinetics_dsf", "her_raman") or not isinstance(metrics, dict):
        return dict(status="not_applicable", issues=[])
    try:
        expected = canonical_labels(recipe, metrics)
    except (KeyError, TypeError, ValueError, AttributeError):
        return dict(
            status="needs_review",
            issues=[
                dict(
                    element_id="",
                    code="PAIR_ANNOTATION_METADATA",
                    message="计算信息不完整，无法核对标注。",
                    expected="",
                    actual="",
                    blocking=False,
                )
            ],
        )
    issues = []
    for key, standard in expected.items():
        found = [
            e
            for e in doc.get("elements", [])
            if isinstance(e, dict) and e.get("id") == key and e.get("type") == "text"
        ]
        actual = found[0].get("text", "") if found else ""
        if len(found) != 1 or not isinstance(actual, str):
            problem = ("MISSING", "结果标注缺失或重复，请核对该对象。", False)
        elif actual == standard:
            continue
        elif len(actual) > 1024:
            problem = _REVIEW
        else:
            try:
                problem = _check(recipe, key, _normalize(actual), metrics)
            except (KeyError, TypeError, ValueError, OverflowError):
                problem = _REVIEW
        if problem:
            code, message, blocking = problem
            issues.append(
                dict(
                    element_id=key,
                    code="PAIR_ANNOTATION_" + code,
                    message=message,
                    expected=standard,
                    actual=actual,
                    blocking=blocking,
                )
            )
    status = (
        "issue"
        if any(item["blocking"] for item in issues)
        else "needs_review" if issues else "pass"
    )
    return dict(status=status, issues=issues)
