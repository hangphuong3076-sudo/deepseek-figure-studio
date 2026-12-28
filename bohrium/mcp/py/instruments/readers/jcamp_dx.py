import re

from ..dataset import make_dataset
from .common import decode_text


FORMAT_ID = "jcamp_dx"
_SQZ = {"@": 0, **{c: i + 1 for i, c in enumerate("ABCDEFGHI")},
        **{c: -(i + 1) for i, c in enumerate("abcdefghi")}}
_DIF = {"%": 0, **{c: i + 1 for i, c in enumerate("JKLMNOPQR")},
        **{c: -(i + 1) for i, c in enumerate("jklmnopqr")}}
_DUP = {**{c: i + 1 for i, c in enumerate("STUVWXYZ")}, "s": 9}
_TOKEN = re.compile(r"[@A-Ia-i%J-Rj-rS-Zs][0-9]*\.?[0-9]*|[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-][0-9]+)?")
_AFFN = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-][0-9]+)?")
_X_UNITS = {"1/CM": ("wavenumber", "cm⁻¹"), "NANOMETERS": ("wavelength", "nm"),
            "MICROMETERS": ("wavelength", "µm"), "SECONDS": ("time", "s")}
_Y_UNITS = {"TRANSMITTANCE": "transmittance", "ABSORBANCE": "absorbance",
            "REFLECTANCE": "reflectance", "KUBELKA-MUNK": "kubelka_munk"}
_TECHNIQUE = (("INFRARED", "ftir"), ("RAMAN", "raman"), ("UV", "uvvis"))


def _decode_line(line):
    """Return (x, [(mode, value)]) for one ASDF/AFFN line; mode is abs/dif/dup."""
    # In compressed lines "E" is the SQZ digit 5, so exponents need an explicit sign.
    tokens = _TOKEN.findall(line)
    if not tokens:
        return None, []
    x = float(tokens[0])
    items = []
    for token in tokens[1:]:
        head, rest = token[0], token[1:]
        if head in _SQZ:
            items.append(("abs", float(("-" if _SQZ[head] < 0 else "")
                                       + str(abs(_SQZ[head])) + rest)))
        elif head in _DIF:
            items.append(("dif", float(("-" if _DIF[head] < 0 else "")
                                       + str(abs(_DIF[head])) + rest)))
        elif head in _DUP:
            items.append(("dup", int(str(_DUP[head]) + rest)))
        else:
            items.append(("abs", float(token)))
    return x, items


def _xpp_yy(lines, first_x, last_x, npoints, x_factor, y_factor):
    ys, warnings = [], []
    prev_dif = False
    delta = (last_x - first_x) / (npoints - 1) if npoints > 1 else 0.0
    for line in lines:
        line = line.split("$$", 1)[0].strip()
        if not line:
            continue
        x, items = _decode_line(line)
        if x is None:
            continue
        values, last_mode = [], None
        for mode, value in items:
            if mode == "dup":
                if not values:
                    raise ValueError("JCAMP DUP 前没有数值")
                for _ in range(int(value) - 1):
                    values.append(values[-1] + last_delta if last_mode == "dif" else values[-1])
                continue
            if mode == "dif":
                base = values[-1] if values else (ys[-1] if ys else None)
                if base is None:
                    raise ValueError("JCAMP DIF 前没有基准值")
                values.append(base + value)
                last_delta = value
            else:
                values.append(value)
            last_mode = mode
        checked = prev_dif and values and ys
        if checked:
            # Y-check: first value repeats the last ordinate of the previous line.
            if abs(values[0] - ys[-1]) > 1e-6 * max(1.0, abs(ys[-1])):
                warnings.append("JCAMP Y 校验值不一致：x=%s" % x)
            values = values[1:]
        anchor = x * x_factor
        # A Y-check line is anchored at the abscissa of the repeated ordinate.
        expected = first_x + (len(ys) - (1 if checked else 0)) * delta
        if values and delta and abs(anchor - expected) > abs(delta) * 0.5 + 1e-9:
            warnings.append("JCAMP 行首 X=%s 与点序号不一致" % x)
        ys.extend(values)
        prev_dif = last_mode == "dif"
    if len(ys) != npoints:
        raise ValueError("JCAMP 解码点数 %d 与 NPOINTS=%d 不一致" % (len(ys), npoints))
    rows = [[first_x + i * delta, y * y_factor] for i, y in enumerate(ys)]
    return rows, sorted(set(warnings))


def _blocks(text):
    """Split into data blocks (records holding XYDATA/XYPOINTS) with labelled data records."""
    out, current, data_key, data_lines = [], {}, None, []
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        match = re.match(r"##([^=]*)=(.*)$", line)
        if match:
            key = re.sub(r"[\s_/-]", "", match.group(1)).upper()
            if data_key:
                current[data_key] = data_lines
                data_key, data_lines = None, []
            if key == "TITLE":
                current = {"TITLE": match.group(2).strip()}
            elif key == "END":
                if "XYDATA" in current or "XYPOINTS" in current:
                    out.append(current)
                current = {}
            elif key in ("XYDATA", "XYPOINTS"):
                current[key + "FORM"] = match.group(2).strip()
                data_key = key
            else:
                current[key] = match.group(2).strip()
        elif data_key:
            data_lines.append(line)
    return out


def _num(block, key, default=None):
    value = block.get(key)
    if value in (None, ""):
        if default is None:
            raise ValueError("JCAMP 缺少 ##%s" % key)
        return default
    return float(value)


def read(raw, name):
    text = decode_text(raw)
    if "##JCAMP-DX=" not in text.upper().replace(" ", ""):
        raise ValueError("缺少 ##JCAMP-DX 头")
    records = _blocks(text)
    if not records:
        raise ValueError("JCAMP 文件中没有 XYDATA/XYPOINTS 数据块")
    blocks, warnings, techniques = [], [], []
    for index, rec in enumerate(records, 1):
        x_factor = _num(rec, "XFACTOR", 1.0)
        y_factor = _num(rec, "YFACTOR", 1.0)
        if "XYDATA" in rec:
            if not re.fullmatch(r"\(\s*X\+\+\s*\(\s*Y\.\.Y\s*\)\s*\)", rec["XYDATAFORM"]):
                raise ValueError("不支持的 XYDATA 形式：%s" % rec["XYDATAFORM"])
            rows, notes = _xpp_yy(rec["XYDATA"], _num(rec, "FIRSTX") * 1.0,
                                  _num(rec, "LASTX"), int(_num(rec, "NPOINTS")),
                                  x_factor, y_factor)
        else:
            numbers = [float(v) for line in rec["XYPOINTS"]
                       for v in _AFFN.findall(line.split("$$", 1)[0])]
            if len(numbers) % 2:
                raise ValueError("JCAMP XYPOINTS 数值不是成对出现")
            rows = [[numbers[i] * x_factor, numbers[i + 1] * y_factor]
                    for i in range(0, len(numbers), 2)]
            notes = []
            if rec.get("NPOINTS") and len(rows) != int(float(rec["NPOINTS"])):
                raise ValueError("JCAMP XYPOINTS 点数与 NPOINTS 不一致")
        x_quantity, x_unit = _X_UNITS.get(rec.get("XUNITS", "").upper(),
                                          ("x", rec.get("XUNITS", "")))
        y_raw = rec.get("YUNITS", "")
        y_quantity = _Y_UNITS.get(y_raw.upper(), "y")
        y_unit = "" if y_raw.upper() in _Y_UNITS else y_raw
        data_type = rec.get("DATATYPE", "").upper()
        techniques.append(next((t for key, t in _TECHNIQUE if key in data_type), "other"))
        label = rec.get("TITLE") or "block %d" % index
        blocks.append({
            "id": "block_%d" % index, "label": label,
            "columns": [
                {"name": "%s (%s)" % (x_quantity, x_unit) if x_unit else x_quantity,
                 "quantity": x_quantity, "unit": x_unit, "role": "x"},
                {"name": "%s (%s)" % (y_quantity, y_unit) if y_unit else y_quantity,
                 "quantity": y_quantity, "unit": y_unit, "role": "y"},
            ],
            "rows": rows,
        })
        warnings.extend("%s：%s" % (label, note) for note in notes)
    first = records[0]
    instrument = {k: first[key] for k, key in (("model", "SPECTROMETERDATASYSTEM"),
                                               ("origin", "ORIGIN")) if first.get(key)}
    acquisition = {k: first[key] for k, key in (
        ("data_type", "DATATYPE"), ("date", "DATE"), ("time", "TIME"),
        ("jcamp_version", "JCAMPDX"), ("xunits", "XUNITS"), ("yunits", "YUNITS"))
        if first.get(key)}
    acquisition["block_count"] = len(blocks)
    technique = techniques[0] if len(set(techniques)) == 1 else "other"
    return make_dataset(FORMAT_ID, technique, name, raw, blocks,
                        instrument=instrument, acquisition=acquisition, warnings=warnings)
