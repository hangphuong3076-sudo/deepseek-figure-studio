import re

from ..dataset import make_dataset
from .common import cell, decode_text


FORMAT_ID = "mettler_stare_text"
TECHNIQUE = "tga"
_HEADER = re.compile(r"(?im)^\s*Index\s+t\s+Ts\s+Tr\s+Value\s*$")


def detect_candidate(name, head_bytes, suffix, lower):
    if (suffix == ".txt" and "sampleid:" in lower and "curve:" in lower
            and _HEADER.search(head_bytes.decode("latin-1", "replace"))):
        return TECHNIQUE, 0.96, ["STARe SampleID/Curve 及 Index t Ts Tr Value 表头"]
    return None


def _unit_name(value):
    return value.strip().strip("[]")


def _value_signal(unit, index):
    normalized = unit.lower()
    if normalized in ("mg", "g", "kg", "%", "wt%"):
        return {"quantity": "mass", "role": "y", "technique": "tga"}
    if normalized in ("mw", "w", "w/g", "mw/g", "uv", "µv", "μv"):
        return {"quantity": "heat_flow", "role": "y", "technique": "dsc"}
    if normalized in ("mm", "um", "µm", "μm"):
        return {"quantity": "length", "role": "y", "technique": "other"}
    return {"quantity": "curve_%d_value" % index, "role": "y", "technique": "other"}


def read(raw, file_name):
    text = decode_text(raw)
    if not _HEADER.search(text) or not re.search(r"(?im)^SampleID:\s*$", text):
        raise ValueError("缺少 METTLER STARe SampleID 或 Index t Ts Tr Value 表")
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if line.strip().lower() == "curve:"]
    blocks = []
    warnings = []
    first_technique = None
    for curve_index, start in enumerate(starts):
        end = starts[curve_index + 1] if curve_index + 1 < len(starts) else len(lines)
        header_index = next((i for i in range(start + 1, end)
                             if _HEADER.fullmatch(lines[i])), None)
        if header_index is None or header_index + 1 >= end:
            continue
        units = lines[header_index + 1].split()
        if len(units) != 4:
            raise ValueError("STARe 第 %d 条曲线单位行无效" % (curve_index + 1))
        units = [""] + [_unit_name(unit) for unit in units]
        if any("\ufffd" in unit for unit in units):
            warnings.append("Curve %d 单位行含替换字符，按原文保留且不推断单位" % (curve_index + 1))
        value_info = _value_signal(units[-1], curve_index + 1)
        if first_technique is None:
            first_technique = value_info["technique"]
        columns = [
            {"name": "Index", "quantity": "sample_index", "unit": "1", "role": "aux"},
            {"name": "Time (%s)" % units[1], "quantity": "time", "unit": units[1], "role": "aux"},
            {"name": "Sample Temperature (%s)" % units[2], "quantity": "temperature",
             "unit": units[2], "role": "x"},
            {"name": "Reactor Temperature (%s)" % units[3], "quantity": "reactor_temperature",
             "unit": units[3], "role": "aux"},
            {"name": "%s (%s)" % (value_info["quantity"].replace("_", " ").title(), units[4]),
             "quantity": value_info["quantity"], "unit": units[4], "role": "y"},
        ]
        rows = []
        for line in lines[header_index + 2:end]:
            fields = line.split()
            if len(fields) != 5:
                if rows:
                    break
                continue
            values = [cell(value) for value in fields]
            if not all(isinstance(value, (int, float)) for value in values):
                if rows:
                    break
                continue
            rows.append(values)
        if rows:
            blocks.append({
                "id": "curve-%d" % (curve_index + 1),
                "label": "Curve %d (%s)" % (curve_index + 1, units[4]),
                "columns": columns, "rows": rows,
            })
        else:
            warnings.append("Curve %d 没有完整数值行" % (curve_index + 1))
    if not blocks:
        raise ValueError("STARe 文件没有可读取的 Curve 数值表")

    mass = re.search(r"(?im)^SampleID:\s*\r?\n\s*[^,\r\n]+,\s*([0-9.+-]+)\s*mg", text)
    acquisition = {}
    if mass:
        acquisition["sample_mass"] = {"value": float(mass.group(1)), "unit": "mg"}
    software = re.search(r"(?im)STARe\s+SW\s+([\w.]+)", text)
    instrument = {"vendor": "METTLER TOLEDO"}
    if software:
        instrument["software"] = "STARe %s" % software.group(1)
    return make_dataset(FORMAT_ID, first_technique or TECHNIQUE, file_name, raw, blocks,
                        instrument=instrument, acquisition=acquisition, warnings=warnings)
