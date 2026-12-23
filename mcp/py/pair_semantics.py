"""Interpret declarations only. Never infer units or processing from magnitudes."""

import re
import unicodedata


_TYPOGRAPHY = str.maketrans("−–μ_·", "--u  ")
_CUBIC_VOLUME = re.compile(
    r"(?<![a-zA-Z0-9])([munpf]?(?:mol|g))\s*"
    r"(?:/\s*([dcm]?)m\s*\^?\s*3|([dcm]?)m\s*\^?\s*-\s*3)(?![a-zA-Z0-9])"
)
_CUBIC_LITRES = {"": "kL", "d": "L", "c": "mL", "m": "uL"}


def _normal(text):
    # Standardise typography for matching only. Keep case for SI prefixes.
    text = unicodedata.normalize("NFKC", text).translate(_TYPOGRAPHY).strip()
    text = re.sub(r"\^\s*\{\s*([+-]?\d{1,4})\s*\}", r"^\1", text)
    # 1 m³ = 1 kL, 1 dm³ = 1 L. Only rewrite explicit concentration units,
    # never free-standing cubic lengths, names, or any measured values.
    return _CUBIC_VOLUME.sub(
        lambda m: m[1] + "/" + _CUBIC_LITRES[m[2] if m[2] is not None else m[3]], text
    )


_RAMAN_SETTINGS = {
    "laser_wavelength": (r"(?:laser|excitation)(?: wavelength)?|(?:激光|激发)(?:波长)?", "nm", "激光波长"),
    "acquisition_time": (r"(?:exposure|integration|acquisition)(?: time)?|(?:曝光|积分|采集)(?:时间|时长)?", "s", "采集时间"),
    "accumulation_count": (r"(?:number of )?accumulations?(?: count)?|(?:累加|累积|累计)(?:次数|数)?", "1", "累加次数"),
}
_SETTING_NAME = "(?i:" + "|".join(
    f"(?P<{key}>{pattern})" for key, (pattern, _, _) in _RAMAN_SETTINGS.items()
) + ")"
_SETTING = re.compile(r"(?<!\S)" + _SETTING_NAME + r"(?= *[:=(\[\d.+-])")
_SETTING_AFTER = re.compile(r"(?P<quantity>\d[\d.,]*(?: *[a-z秒毫纳米次]+)?) *" + _SETTING_NAME)
_QUANTITY = re.compile(
    r"(?:\((\w+)\)|\[(\w+)\])?\s*[:=]?\s*"
    r"(\d{1,15}(?:[.,]\d{1,12})?)\s*([a-z秒毫纳米次]+)?"
)


def _declared_settings(headers):
    for line in headers:
        if not line.lstrip().startswith(("#", ";", "//")):
            continue
        text = " ".join(_normal(line.lstrip("#/; ")).split())
        for part in re.split(r"[;、|]|,(?!\d)", text):
            part = part.strip()
            key = _SETTING.match(part)
            if key:
                # Adjacent settings can share a line. Do not mine prose such
                # as "previous exposure: 8 s" for current instrument settings.
                for other in _SETTING.finditer(part, key.end()):
                    yield key.lastgroup, part[key.end():other.start()].strip()
                    key = other
                yield key.lastgroup, part[key.end():].strip()
            elif key := _SETTING_AFTER.fullmatch(part):
                yield key.lastgroup, key["quantity"]


def raman_acquisition(headers):
    """Summarize explicitly labelled settings. Original lines remain authoritative."""
    values, unclear = {}, set()
    for field, quantity in _declared_settings(headers):
        unit = _RAMAN_SETTINGS[field][1]
        match = _QUANTITY.fullmatch(quantity)
        if not match or len(match[3].replace(".", "").replace(",", "")) > 15:
            unclear.add(field)
            continue
        left, bracket, raw, right = match.groups()
        units = {u for u in (left, bracket, right) if u}
        value = float(raw.replace(",", "."))
        if unit == "1":
            valid = units <= {"次"} and raw.isdecimal()
            value = int(value)
        elif unit == "nm":
            valid = bool(units) and units <= {"nm", "纳米"}
        elif units and units <= {"ms", "毫秒"}:
            valid = True
            value /= 1000
        else:
            valid = bool(units) and units <= {"s", "sec", "seconds", "second", "秒"}
        if not valid or value <= 0 or (field in values and values[field] != value):
            unclear.add(field)
        else:
            values[field] = value

    acquisition = {key: dict(value=value, unit=_RAMAN_SETTINGS[key][1])
                   for key, value in values.items() if key not in unclear}
    review = [label for key, (_, _, label) in _RAMAN_SETTINGS.items() if key in unclear]
    return acquisition, review


def _has(pattern, text):
    return bool(re.search(pattern, text, re.I))


def _token(pattern):
    return r"(?<![a-zA-Z0-9])(?:" + pattern + r")(?![a-zA-Z0-9])"


_CURRENT = _token(r"[munp]?A")
_DENSITY = _token(r"([munp]?)A") + (
    r"\s*(?:/\s*([dcm]?)m\s*\^?\s*2|([dcm]?)m\s*\^?\s*-\s*2)(?![a-zA-Z0-9])"
)
_VOLT = _token(r"[munpk]?V")
_REFERENCE = _token(r"Ag\s*/\s*AgCl|RHE|SHE|NHE|SCE|Hg\s*/\s*HgO")
_SHIFT = r"(?<![a-z])(?:cm\s*\^?\s*-\s*1|1\s*/\s*cm)(?!\d)"
_OTHER_SHIFT = r"(?<![a-z])(?:cm\s*\^?\s*-\s*[02-9]|[dmun]?m\s*\^?\s*-\s*1|1\s*/\s*[dmun]?m\b)"
_NORMALIZED = r"归一化|标准化|(?<![a-z])norm(?:ali[zs](?:ed|ation))?(?![a-z])"
_DERIVATIVE = (
    r"导数|微分|求导|derivative|differentiated|"
    r"d\s*(?:\(?\s*(?:f|rfu|i|fluorescence)\s*\)?)?\s*/\s*d\s*(?:t|temp|temperature|x)\b"
)
_SUMMARY = (
    _token(r"s\.?d\.?|std(?:dev)?|sem|mean|average|stderr|standard (?:deviation|error)")
    + r"|均值|平均|标准差|标准误"
)
_NON_CELSIUS = _token(r"kelvin|fahrenheit|K|deg\s*F") + r"|°\s*F|华氏|开尔文"
_CELSIUS = r"°\s*C|摄氏|celsius|" + _token(r"deg\s*C")
_WAVELENGTH = _token(r"nm|um|eV|THz") + r"|纳米|wavelength|波长"
_EXCITATION = r"laser|excitation|激光|激发|(?:波长|wavelength)\s*(?:[\[(]nm[\])])?\s*[:=]?\s*\d"
_IR = r"红外光谱|透过率|吸光度|infrared spectrum|transmittance|absorbance"
_SIGNAL = r"强度|荧光|intensity|fluorescence|(?<![a-z])(?:rfu|counts?)(?![a-z])"
_SIGNAL_UNIT = _token(r"rfu|counts?|a\.\s*u\.|arbitrary units?")
# Keep SI prefixes case-sensitive even when matching a case-insensitive header.
# NFKC has already expanded the superscript in e.g. "µmol·L⁻¹".
_PER_LITRE = r"(?:\s*/\s*[kdcmun]?[lL]|\s*[kdcmun]?[lL]\s*\^?\s*-\s*1)"
_NON_VOLUME = _token(
    r"[munpf]?(?:mol|g)\s*(?:/\s*[kmun]?g|[kmun]?g\s*\^?\s*-\s*1|"
    r"[kdcmun]?[lL]\s*\^?\s*-\s*(?!1\b)\d+)"
)
_CONCENTRATION = _token(
    r"(?-i:[munpf]?(?:M|(?:mol|g)" + _PER_LITRE + r"))"
)
_CONCENTRATION_NAME = r"浓度|(?<![a-z])concentration(?![a-z])"
# Preserve case for SI seconds, so a sample ID like S-2 isn't a time power.
_TIME = r"(?:(?-i:[mun]?s)|[mun]?sec(?:ond)?s?|min(?:ute)?s?|h(?:rs?|ours?)?|[毫微纳]?秒|分钟|小时)"
_PER_TIME = (
    r"(?:/|\bper\b|每)\s*" + _TIME + r"(?![a-z])|"
    r"(?<![a-z])" + _TIME + r"\s*\^?\s*-\s*[1-9]\d*(?![a-z0-9])"
)
_NUMBER = r"\d+(?:\.\d+)?"
_DECIMAL_SCALE = re.compile(
    r"(?<![\d.])(?:(?:(?P<op>[×*xX/÷])\s*)?(?:10\s*\^\s*[{(]?|(?<![a-zA-Z])1[eE])"
    r"\s*(?P<sign>[+-]?)\s*(?P<power>\d{1,4})(?![\d.])"
    r"|(?P<plain_op>[×*/÷])\s*(?P<number>" + _NUMBER + r")(?![\d.])"
    r"|(?<![-+^a-zA-Z])(?P<leading>" + _NUMBER + r")\s*[×*])"
)
# The slash in "[S] / 10⁻³ M" separates a quantity from its unit. Only a
# *preceding unit* makes a divisor, e.g. "M / 10³". Do not treat "1/cm"
# or an axis name ending in x as a multiplier.
_UNIT_BEFORE = re.compile(
    r"(?<![A-Za-z0-9])(?:[munpf]?(?:M|mol|g|V|A)|[kdcmun]?[Ll]|"
    r"[dcm]?m\s*\^?\s*-?[12]|RFU|counts?|°C|" + _TIME + r")\s*$"
)
_BASELINE = (
    r"baseline[- ](?:corrected|subtracted)|已扣基线|"
    r"(?:baseline (?:correction|subtraction)|基线校正|扣基线)\s*[:=]\s*(?:yes|true|on|1|是|开)(?![a-z0-9])"
)
_RAMAN_PROCESSING = "|".join((_NORMALIZED, _DERIVATIVE, _BASELINE))
# An acquisition note such as 'normalization: off' does not describe processed data.
_RAW_NOTE = (
    r"(?:未|无|不)(?:归一化|标准化|求导|扣基线)|"
    r"(?:not|non|un)[ -]*normali[zs]ed|"
    r"(?:normali[zs](?:ed|ation)|derivative|baseline correction|归一化|标准化|求导|导数|微分)\s*[:=]\s*"
    r"(?:no|none|false|off|disabled|0(?![.,]\d)|否|无|关)(?![a-z0-9])"
)


class _Check:
    def __init__(self):
        self.evidence = []
        self._seen = set()
        self.warnings = []
        self.axis_warnings = []
        self.conflicts = []

    def axis_warning(self, field, message):
        # Keep the text API for previews, and the field for post-edit checks.
        self.warnings.append(message)
        self.axis_warnings.append(dict(field=field, message=message))

    def found(self, field, header, role, detected):
        evidence = dict(field=field, header=header, role=role, detected=detected)
        key = (field, header, role, detected)
        if key not in self._seen:
            self._seen.add(key)
            self.evidence.append(evidence)

    def problem(self, field, header, expected, code="PAIR_UNIT_CONFLICT"):
        issue = dict(field=field, header=header, expected=expected, error_code=code)
        if len(self.conflicts) < 20 and issue not in self.conflicts:
            self.conflicts.append(issue)

    def result(self):
        if self.conflicts:
            from pair_data import PairInputError

            first = self.conflicts[0]
            action = {
                "PAIR_SUMMARY_COLUMNS": "review_replicates",
                "PAIR_SIGNAL_CONFLICT": "review_signal",
                "PAIR_AXIS_CONFLICT": "review_signal",
            }.get(first["error_code"], "review_units")
            raise PairInputError(
                first["error_code"],
                f"请核对 {first['field']} 的「{first['header']}」。{first['expected']}。未自动换算或改变数据。",
                first["field"],
                action,
                header=first["header"],
                expected=first["expected"],
                conflicts=self.conflicts,
            )
        return dict(
            status="needs_review" if self.warnings else "verified_headers",
            warnings=self.warnings,
            evidence=self.evidence[:32],
            evidence_count=len(self.evidence),
            **({"axis_warnings": self.axis_warnings} if self.axis_warnings else {}),
        )


def _decimal_power(number):
    if "." in number:
        number = number.rstrip("0").rstrip(".")
    if re.fullmatch(r"10*", number):
        return len(number) - 1
    if re.fullmatch(r"0\.0*1", number):
        return 2 - len(number)
    return None


def _scaled_label(label):
    """Extract a single explicit power of ten before NFKC flattens 10³ to 103."""
    label = re.sub(r"(?<!\d)10(?=[⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹])", "10^", label or "")
    text = _normal(label)
    found = None
    for factor in _DECIMAL_SCALE.finditer(text):
        op = factor["op"] or factor["plain_op"]
        divisor = op in ("/", "÷") and _UNIT_BEFORE.search(text, 0, factor.start())
        number = factor["number"] or factor["leading"]
        if number is not None:
            if not divisor and op in ("/", "÷"):
                continue
            exponent = _decimal_power(number)
            if exponent is None:
                return text, None
        else:
            exponent = int(factor["sign"] + factor["power"])
        if found is not None:
            return text, None
        found = factor
        scale = -exponent if divisor else exponent
    if found is None:
        return text, 0
    return text[:found.start()] + " " + text[found.end():], scale


def _measurement(text):
    # Only remove an explicit numeric condition following the measurement.
    # Never skip an entire line: it can also specify conflicting units.
    primary = re.search("|".join((_CELSIUS, _SIGNAL, _SHIFT, _VOLT, _DENSITY)), text, re.I)
    if not primary:
        return text
    return text[:primary.end()] + re.sub(
        r"(?:\bat\b|@|\bramp\b|升温速率|scan rate|扫速|扫描速率|"
        r"(?:laser|excitation)(?: wavelength)?|(?:激光|激发)(?:波长)?)"
        r"\s*[:=]?\s*\d+(?:[.,]\d+)?\s*"
        r"(?:(?:" + _CELSIUS + r"|" + _VOLT + r")\s*(?:" + _PER_TIME + r")|"
        + _CONCENTRATION + "|" + _CELSIUS + r"|nm\b)",
        "", text[primary.end():], flags=re.I,
    )


def _equivalent(unit, scale):
    """Compare dimension and decimal scale without converting the measured data."""
    compact = re.sub(r"\s+", "", unit)
    compact = re.sub(r"([kdcmun]?[lL])\^?-1$", r"/\1", compact)
    compact = re.sub(r"M$", "mol/L", compact)
    match = re.fullmatch(r"([munpf]?)(mol|g)/([kdcmun]?)[lL]", compact)
    if not match:
        return compact.casefold()  # Reference electrode names.
    prefix, quantity, volume = match.groups()
    return quantity, _PREFIX_POWER[prefix] - _PREFIX_POWER[volume] + scale


_PREFIX_POWER = {"k": 3, "": 0, "d": -1, "c": -2, "m": -3, "u": -6, "n": -9, "p": -12, "f": -15}
_COEFFICIENT = re.compile(r"(?<![\w.^+-])(" + _NUMBER + r")\s+$")
_FACTOR = re.compile(
    r"(?P<op>\s*(?:/|÷|×|\*|per\b)\s*|\s+)"
    r"(?:(?P<time>" + _TIME + r")|(?P<prefix>[kdcmunpf]?)(?P<base>mol|g|[Ll]|m))"
    r"(?P<exponent>(?:\s*\^\s*[-+]?|\s*[-+])?\d{1,4})?(?![A-Za-z0-9])"
)
_TIME_UNITS = {"s": "s", "m": "min", "h": "h", "秒": "s", "分": "min", "小": "h"}


def _unit_factors(text, unit, scale):
    """Read a coefficient and all factors adjoining a recognized primary unit.

    Keep dimensions separate from decimal scale. An unparsed suffix is
    ambiguous, never permission to treat a unit prefix as the entire label.
    """
    before = text[:unit.start()]
    if coefficient := _COEFFICIENT.search(before):
        scale = _decimal_power(coefficient[1]) if scale == 0 else None
        before = before[:coefficient.start()]
    if scale is None or re.search(r"(?:[×*]|[a-zA-Z]\s*\^?[+-]\d+)\s*$", before):
        return None
    powers = {}
    pos = unit.end()
    while factor := _FACTOR.match(text, pos):
        power = int(re.sub(r"[\s^]", "", factor["exponent"])) if factor["exponent"] else 1
        if factor["op"].strip() in ("/", "÷", "per"):
            power = -power
        if time := factor["time"]:
            prefix = ""
            if time.startswith(("ms", "us", "ns")) or time[0] in "毫微纳":
                prefix = {"毫": "m", "微": "u", "纳": "n"}.get(time[0], time[0])
                time = "s"
            base = _TIME_UNITS[time[0]]
        else:
            prefix, base = factor["prefix"], factor["base"].lower()
        powers[base] = powers.get(base, 0) + power
        scale += power * _PREFIX_POWER[prefix]
        pos = factor.end()
    tail = text[pos:].lstrip()
    if tail and tail[0] not in ")],;" and not re.match(
        r"(?:@|at\b|" + _NUMBER + r"\s*(?:" + _CELSIUS + r"))", tail, re.I
    ):
        return None
    if re.match(r"[\])]+\s*(?:[/÷×*]|per\b)", tail) or _FACTOR.match(tail.lstrip(")]")):
        return None
    if _RATE.search(tail):
        return None  # A second quantity is not part of this declaration.
    # Distinct time bases (e.g. mM/s/min) need an explicit human decision.
    if len(powers.keys() & {"s", "min", "h"}) > 1:
        return None
    return scale, {unit: power for unit, power in powers.items() if power}


def _concentration_scale(check, field, header, text, match, scale, source):
    parts = _unit_factors(text, match, scale)
    if parts is None:
        return None
    power, extra = parts
    if extra:
        check.problem(field, header, f"浓度单位包含额外量纲，请核对原表「{source}」", "PAIR_AXIS_CONFLICT")
    return power


def _axis(check, role, header, label, pattern):
    """A cosmetic axis edit cannot change the declared measurement."""
    source, source_scale = _scaled_label(header)
    original = re.search(pattern, source, re.I)
    if original:
        if pattern == _CONCENTRATION:
            source_scale = _concentration_scale(check, "left_path", header, source, original, source_scale, header)
            if source_scale is None:
                check.warnings.append("原表浓度单位或倍率无法完整识别，请核对。")
        check.found("left_path", header, role, original.group())
    if label is not None:
        display, display_scale = _scaled_label(label)
        overrides = list(re.finditer(pattern, display, re.I))
        scales = [
            _concentration_scale(check, "x_label", label, display, m, display_scale, header)
            if pattern == _CONCENTRATION else display_scale for m in overrides
        ]
        if overrides and original:
            if source_scale is None or None in scales:
                check.axis_warning("x_label", "横轴单位或倍率无法确定，请核对原表与标签的实际量级。")
            if source_scale is not None and any(
                    _equivalent(original.group(), source_scale) != _equivalent(m.group(), scale)
                    for m, scale in zip(overrides, scales) if scale is not None):
                check.problem(
                    "x_label", label, f"横轴的{role}须与原表「{header}」一致", "PAIR_AXIS_CONFLICT"
                )
        elif overrides:
            check.axis_warning("x_label", f"横轴的{role}由标签指定，原表未标明，请核对实验记录。")
        elif original:
            check.axis_warning("x_label", f"横轴新标签未保留原表的{role}「{original.group()}」，请核对。")
    return original


def _density_matches(text, density, scale):
    # Compare in A/m². The preset's 1 mA/cm² is exactly 10 A/m².
    length = density[2] if density[2] is not None else density[3]
    power = _PREFIX_POWER[density[1]] - 2 * _PREFIX_POWER[length]
    parts = _unit_factors(text, density, scale)
    if parts is None:
        return None
    return not parts[1] and power + parts[0] == 1


def _fixed_conflict(pattern, text, scale):
    """Compare each explicit unit after isolating any acquisition conditions."""
    if scale is None:
        return True
    found = False
    for unit in re.finditer(pattern, text, 0 if pattern == _VOLT else re.I):
        found = True
        if _FACTOR.match(text, unit.end()):
            return True
        power = scale
        before = text[:unit.start()]
        # An explicit unit slot can carry a multiplier. In "WT 2 RFU" the
        # number can be a sample ID, unlike "WT (2 RFU)" or "Signal / 2 RFU".
        coefficient = _COEFFICIENT.search(before)
        if coefficient and re.search(r"(?:^|[(/\[])\s*$", before[:coefficient.start()]):
            power = _decimal_power(coefficient[1]) if scale == 0 else None
        prefix = unit[0][:-1] if pattern == _VOLT else ""
        if power is None or power + _PREFIX_POWER[prefix] != 0:
            return True
    return not found and scale != 0


def _check_signal_column(check, header):
    # Only the table's signal column is bound to the data. Instrument notes
    # such as a detector limit in counts are not axis declarations.
    text, scale = _scaled_label(header)
    text = _measurement(text)
    if _has(_SIGNAL_UNIT, text) and _fixed_conflict(_SIGNAL_UNIT, text, scale):
        check.problem("right_path", header, "右表要求原始信号，不能改变倍率或附加量纲", "PAIR_SIGNAL_CONFLICT")


def _her(check, columns, x_label, y_label):
    x = columns[0]
    for field, header in (("left_path", x), ("x_label", x_label)):
        if not header:
            continue
        text, scale = _scaled_label(header)
        text = _measurement(text)
        # A separate numeric variable can be an acquisition setting. Keep
        # the axis unit intact and ask whether the extra rate is intentional.
        rate_note = re.search(
            r"[,;]\s*[a-zA-Zν]\s*=\s*" + _NUMBER + r"\s*" + _VOLT +
            r"\s*(?:" + _PER_TIME + r")\s*$", text)
        if rate_note and re.search(_VOLT, text[:rate_note.start()]):
            text = text[:rate_note.start()]
            message = "电位标注中另有速率变量，请确认它是实验条件。"
            if field == "x_label":
                check.axis_warning(field, message)
            else:
                check.warnings.append(message)
        if _has(r"电流|current|电流密度", text) or re.search(_CURRENT, text):
            check.problem(
                field, header, "左表首列须为电位 V，不能直接使用电流列", "PAIR_AXIS_CONFLICT"
            )
        if (_fixed_conflict(_VOLT, text, scale) or _has(_PER_TIME, text)
                or _has(_token(r"kV|millivolts?") + r"|毫伏|微伏", text)):
            check.problem(field, header, "HER 横轴要求电位 V")
        elif re.search(_VOLT, text) or _has(_token(r"volts?") + r"|伏特", text):
            check.found(field, header, "电位", "V")
    if not any(e["role"] == "电位" and e["field"] == "left_path" for e in check.evidence):
        check.warnings.append(f"「{x}」未注明电位单位，请确认输入为 V。")
    elif x_label is not None and not any(e["role"] == "电位" and e["field"] == "x_label"
                                         for e in check.evidence):
        check.axis_warning("x_label", "左图横轴缺少可辨认的电位单位，请核对 V。")
    if not _axis(check, "参比电极", x, x_label, _REFERENCE) and not _has(
        _REFERENCE, x_label or ""
    ):
        check.warnings.append("原表未给出可识别的参比电极，请核对。")

    for field, name in [("left_path", c) for c in columns[1:]] + [("y_label", y_label)]:
        if not name:
            continue
        text, scale = _scaled_label(name)
        text = _measurement(text)
        if _has(r"电位|potential", text) or re.search(r"[\[(]\s*" + _VOLT, text):
            check.problem(
                field, name, "HER 纵轴要求电流密度，不能使用电位列", "PAIR_AXIS_CONFLICT"
            )
        # A and B alone can be sample identifiers. Require an explicit unit context.
        if densities := list(re.finditer(_DENSITY, text)):
            matches = [_density_matches(text, m, scale) for m in densities]
            unrecognized = re.sub(_DENSITY, "", text)
            if (_has(_PER_TIME, text) or False in matches or
                    re.search(_CURRENT + r"\s*(?:/|[dcm]?m\s*\^?\s*[-+]\d)", unrecognized)):
                check.problem(field, name, "HER 纵轴要求电流密度 mA/cm²")
            elif None in matches:
                if field == "y_label":
                    check.axis_warning(field, "电流密度单位或倍率无法完整识别，请核对 mA/cm²。")
            else:
                check.found(field, name, "电流密度", "mA/cm²")
        elif (
            field == "y_label"
            or re.search(_CURRENT + r"\s*(?:cm|mm|m)\s*\^?\s*-2", text)
            or _has(r"电流|current", text)
            or re.search(r"[\[/\(]\s*" + _CURRENT, text)
            or re.search(_CURRENT + r"\s*/", text)
        ):
            if re.search(_CURRENT, text) or _has(r"毫安|安培", text):
                check.problem(field, name, "要求电流密度 mA/cm²。原始电流须先按实验面积换算")
    if (
        sum(e["role"] == "电流密度" and e["field"] == "left_path" for e in check.evidence)
        < len(columns) - 1
    ):
        check.warnings.append("部分样品列未注明电流密度单位，请确认均为 mA/cm²。")
    if y_label is not None and not any(e["field"] == "y_label" for e in check.evidence):
        check.axis_warning("y_label", "左图纵轴缺少可辨认的电流密度单位，请核对 mA/cm²。")


def _raman(check, columns, info):
    # spectrum() supplies placeholders for a headerless TXT file. They carry
    # no evidence. A real TXT header is retained separately in info["headers"].
    headers = [] if columns == ["shift", "intensity"] else list(columns)
    if headers:
        if len(columns) > 1:
            _check_signal_column(check, columns[1])
        shift, scale = _scaled_label(columns[0])
        shift = _measurement(shift)
        if _has(_OTHER_SHIFT, shift) or (
            _has(_SHIFT, shift) and (_fixed_conflict(_SHIFT, shift, scale) or _has(_PER_TIME, shift))
        ):
            check.problem("right_path", columns[0], "拉曼位移要求 cm⁻¹，不能改变倍率或使用扫描速率")
    for line in info.get("headers") or ():
        # An acquisition setting and a processing declaration can share a line.
        # Preserve decimal commas in wavelengths and only skip the acquisition field.
        separator = r"[;；]"
        if _has(_EXCITATION, line):
            # Also keep a separate unit cell with its key, e.g. XUnits<TAB>nm.
            separator += r"|[,，\t](?!\s*(?:\d|nm\b|[uµμ]m\b|THz\b|eV\b|cm\b))"
        for part in re.split(separator, line.lstrip("#/; "), flags=re.I):
            if not part:
                continue
            if _has(
                _IR
                + "|" + _RAMAN_PROCESSING
                + r"|波数|位移|shift|wavenumber|wavelength|波长|x\s*(?:axis|label|unit)|强度|intensity|processing|cm",
                _normal(part),
            ):
                headers.append(part.strip())
    if _has(_SIGNAL, _normal(columns[0])) and not _has(r"shift|wavenumber|位移|波数", columns[0]):
        check.problem(
            "right_path", columns[0], "拉曼首列应为位移，第二列为强度", "PAIR_AXIS_CONFLICT"
        )
    for header in headers:
        text = re.sub(_RAW_NOTE, "", _normal(header), flags=re.I)
        # An excitation wavelength isn't an axis unit. The same field may still
        # declare normalization, differentiation or baseline correction.
        acquisition = _has(_EXCITATION, text)
        if not acquisition and _has(_WAVELENGTH, text):
            check.problem("right_path", header, "拉曼位移要求 cm⁻¹，激发波长不能作为位移")
        elif _has(_SHIFT, text):
            check.found("right_path", header, "拉曼位移", "cm⁻¹")
        if _has(_IR, text):
            check.problem(
                "right_path",
                header,
                "请提供拉曼强度，不能套用红外透过率或吸光度",
                "PAIR_SIGNAL_CONFLICT",
            )
        elif _has(_RAMAN_PROCESSING, text):
            check.problem(
                "right_path",
                header,
                "须提供未归一化、未扣基线且未求导的原始拉曼强度",
                "PAIR_SIGNAL_CONFLICT",
            )
        elif not acquisition and _has(_SIGNAL, text):
            check.found("right_path", header, "拉曼信号", "强度")
    if not any(e["role"] == "拉曼信号" for e in check.evidence):
        check.warnings.append("光谱未明确标注强度类型，请确认第二列为原始强度。")
    if not any(e["role"] == "拉曼位移" for e in check.evidence):
        check.warnings.append("光谱未注明位移单位，请确认首列为 cm⁻¹。")


_RATE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"(?P<prefix>[munpf]?)(?P<quantity>M|mol|g)"
    r"(?:\s*/\s*(?P<volume>[kdcmun]?)[lL])?"
    r"|(?P<arbitrary>(?i:a\.\s*u\.|arbitrary units?))"
    r")(?![a-zA-Z0-9])"
)


def _rate_unit(label):
    """Compare explicit rates only. Never infer units from values or rescale data."""
    text, scale = _scaled_label(label)
    if scale is None:
        return None
    text = re.sub(r"([kdcmun]?[Ll])\s*\^?\s*-\s*1(?!\d)", r"/\1", text)
    text = re.sub(r"\s+per\s+", "/", text)
    unit = _RATE.search(text)
    if not unit:
        return None
    parts = _unit_factors(text, unit, scale)
    if parts is None:
        return None
    prefix, quantity, volume, arbitrary = unit.groups()
    scale, dimensions = parts
    if arbitrary:
        return "arbitrary", False, scale, dimensions
    if not dimensions.keys() & {"s", "min", "h"}:
        return None
    if quantity == "M":
        if volume is not None:
            return None
        quantity, volume = "mol", ""
    # E.g. µmol/mL and mmol/L are both mM. Seconds, minutes and hours
    # remain distinct since a presentation edit cannot change the numbers.
    power = _PREFIX_POWER[prefix] - _PREFIX_POWER[volume or ""] + scale
    return quantity, volume is not None, power, dimensions


def check_rate_edit(original, edited):
    """Reject a known scale change, request review for an ambiguous edit."""
    if original == edited:
        return None
    before, after = _rate_unit(original), _rate_unit(edited)
    if before is None or after is None:
        return "无法确认修改前后的初始速率单位一致，请根据实验记录核对纵轴量级和时间单位。"
    if before != after:
        check = _Check()
        check.problem(
            "y_label", edited,
            f"初始速率单位须与原纵轴「{original}」一致。请恢复原单位或用已换算的数据重新建图",
        )
        check.result()


def _kinetics(check, columns, x_label, y_label):
    x = columns[0]
    original = _axis(check, "浓度单位", x, x_label, _CONCENTRATION)
    displayed = _normal(x_label or "")
    if ((original and re.search(_NON_VOLUME, displayed))
            or (_has(_CONCENTRATION, displayed) and re.search(_NON_VOLUME, _normal(x)))):
        check.problem("x_label", x_label, f"横轴的浓度单位须与原表「{x}」一致", "PAIR_AXIS_CONFLICT")
    if not original and not _has(_CONCENTRATION, displayed):
        message = f"未识别「{x}」的底物浓度单位，请核对。"
        if x_label is not None:
            check.axis_warning("x_label", message)
        else:
            check.warnings.append(message)
    if original and _has(_PER_TIME, _normal(x)):
        check.problem("left_path", x, "横轴要求底物浓度，不能用速率代替", "PAIR_AXIS_CONFLICT")
    if _has(_PER_TIME, displayed) or (original and _rate_unit(x_label)):
        check.problem("x_label", x_label, f"横轴的浓度单位须与原表「{x}」一致", "PAIR_AXIS_CONFLICT")
    for header in columns[1:]:
        if _has(_SUMMARY, _normal(header)):
            check.problem(
                "left_path",
                header,
                "需要各次重复测量，不能把均值、SD 或 SEM 当作重复",
                "PAIR_SUMMARY_COLUMNS",
            )
    if not y_label:
        check.warnings.append("初始速率未指定单位，纵轴不会补写单位。")


def _dsf(check, columns):
    x = columns[0]
    text, scale = _scaled_label(x)
    text = _measurement(text)
    if (_fixed_conflict(_CELSIUS, text, scale)
            or any(_has(p, text) for p in (_NON_CELSIUS, _PER_TIME, _CONCENTRATION))):
        check.problem("right_path", x, "DSF 温度要求 °C")
    elif _has(_CELSIUS, text):
        check.found("right_path", x, "温度", "°C")
    elif _has(_SIGNAL, text):
        check.problem("right_path", x, "DSF 首列应为温度 °C", "PAIR_AXIS_CONFLICT")
    else:
        check.warnings.append(f"「{x}」未注明温标，请确认输入为 °C。")
    for header in columns[1:]:
        _check_signal_column(check, header)
        text = re.sub(_RAW_NOTE, "", _normal(header), flags=re.I)
        if _has(_NORMALIZED + "|" + _DERIVATIVE, text):
            check.problem(
                "right_path",
                header,
                "DSF 需要原始荧光，不能使用已求导或归一化的信号",
                "PAIR_SIGNAL_CONFLICT",
            )
        elif _has(_SIGNAL, text):
            check.found("right_path", header, "DSF 信号", "荧光")
    if sum(e["role"] == "DSF 信号" for e in check.evidence) < len(columns) - 1:
        check.warnings.append("DSF 样品列未明确标注荧光类型，请确认是原始荧光。")


def _right_axes(check, recipe, labels):
    """An edited display label cannot redefine the calculation or change the scale."""
    is_raman = recipe == "her_raman"
    x, y = labels
    x_text, x_scale = _scaled_label(x)
    y_text, y_scale = _scaled_label(y)
    x_text = _measurement(x_text)
    y_text = re.sub(_RAW_NOTE, "", _measurement(y_text), flags=re.I)
    expected = "拉曼位移 cm⁻¹" if is_raman else "温度 °C"
    wrong_units = [
        _WAVELENGTH,
        _NON_CELSIUS,
        r"(?-i:" + _VOLT + "|" + _CURRENT + r")(?!\.\s*[uU])",
        r"°\s*R|秒|时间|time",
        _PER_TIME,
        _CONCENTRATION,
        _CONCENTRATION_NAME,
    ]
    wrong_units.append(
        _CELSIUS + r"|温度|temperature|" + _OTHER_SHIFT
        if is_raman
        else _SHIFT + r"|位移|波数|raman|wavenumber"
    )
    if (_fixed_conflict(_SHIFT if is_raman else _CELSIUS, x_text, x_scale)
            or any(_has(p, x_text) for p in wrong_units)):
        check.problem("right_x_label", x, "右图横轴要求" + expected)
    elif _has(_SIGNAL + "|" + _DERIVATIVE, x_text):
        check.problem("right_x_label", x, "右图横轴要求" + expected, "PAIR_AXIS_CONFLICT")
    elif not _has(_SHIFT if is_raman else _CELSIUS, x_text):
        check.axis_warning("right_x_label", "右图横轴缺少可辨认的单位，请核对" + expected + "。")

    signal = "原始拉曼强度" if is_raman else "原始荧光"
    if not y_text.strip():
        check.axis_warning("right_y_label", "右图纵轴缺少信号说明，请核对" + signal + "。")
    elif _has(_RAMAN_PROCESSING + "|" + _IR, y_text):
        check.problem("right_y_label", y, "右图纵轴要求" + signal, "PAIR_SIGNAL_CONFLICT")
    elif _fixed_conflict(_SIGNAL_UNIT + "|" + _SIGNAL, y_text, y_scale) or any(
        _has(p, y_text)
        for p in (
            *wrong_units,
            _SHIFT,
            _CELSIUS,
            r"温度|temperature|波数|wavenumber|raman shift|拉曼位移",
        )
    ):
        check.problem("right_y_label", y, "右图纵轴要求" + signal, "PAIR_AXIS_CONFLICT")
    elif not _has(_SIGNAL, y_text):
        check.axis_warning("right_y_label", "右图纵轴未明确标注信号类型，请核对" + signal + "。")


def check_semantics(
    recipe, left, right, left_info, right_info, *, x_label=None, y_label=None, right_labels=None
):
    """Check labels before calculating. Raw numeric values and source tables remain untouched."""
    check = _Check()
    if recipe == "her_raman":
        _her(check, left["columns"], x_label, y_label)
        _raman(check, right["columns"], right_info)
    elif recipe == "kinetics_dsf":
        _kinetics(check, left["columns"], x_label, y_label)
        _dsf(check, right["columns"])
    else:
        raise ValueError("未知双图配方")
    if right_labels is not None:
        _right_axes(check, recipe, right_labels)
    return check.result()
