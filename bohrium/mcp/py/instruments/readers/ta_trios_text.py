import re

from ..dataset import make_dataset
from .common import cell, decode_text


FORMAT_ID = "ta_trios_text"
TECHNIQUE = "dsc"


def detect_candidate(name, head_bytes, suffix, lower):
    if (suffix == ".txt" and "[step]" in lower and "trios version" in lower
            and "temperature" in lower and ("heat flow" in lower or "weight" in lower)):
        technique = "tga" if "weight" in lower and "heat flow" not in lower else "dsc"
        return technique, 0.97, ["TRIOS 版本、[step] 段与热分析列标题"]
    return None


def _fields(line):
    return [field.strip() for field in re.split(r"\t+| {2,}", line.strip())]


def _number_fields(line):
    fields = _fields(line)
    values = [cell(field) for field in fields]
    return values if values and all(isinstance(value, (int, float)) for value in values) else None


def _signal(header, unit):
    name = header.strip()
    lower = name.lower()
    unit = unit.strip() if unit else ""
    if "temperature" in lower or lower.startswith("temp"):
        quantity, role = "temperature", "x"
    elif "weight" in lower or "mass" in lower:
        quantity, role = "mass_percent", "y"
    elif "heat flow" in lower:
        quantity, role = "heat_flow", "y"
    elif "time" in lower:
        quantity, role = "time", "aux"
    else:
        quantity, role = re.sub(r"\W+", "_", lower).strip("_") or "signal", "aux"
    return {"name": "%s (%s)" % (name, unit) if unit else name,
            "quantity": quantity, "unit": unit, "role": role}


def read(raw, file_name):
    text = decode_text(raw)
    if not re.search(r"(?im)^Trios version\t", text) or "[step]" not in text.lower():
        raise ValueError("缺少 TA TRIOS 版本或 [step] 数据段标识")

    steps = list(re.finditer(r"(?im)^\[step\]\s*$", text))
    blocks = []
    warnings = []
    for index, match in enumerate(steps):
        end = steps[index + 1].start() if index + 1 < len(steps) else len(text)
        lines = text[match.end():end].splitlines()
        label = next((line.strip() for line in lines if line.strip()), "Step %d" % (index + 1))
        header_index = next((i for i, line in enumerate(lines)
                             if "temperature" in line.lower()
                             and ("heat flow" in line.lower() or "weight" in line.lower())), None)
        if header_index is None or header_index + 1 >= len(lines):
            continue
        headers = _fields(lines[header_index])
        units = _fields(lines[header_index + 1])
        if len(headers) < 2 or len(headers) != len(units):
            raise ValueError("TRIOS 第 %d 个 step 的列标题/单位不匹配" % (index + 1))
        columns = [_signal(header, unit) for header, unit in zip(headers, units)]
        rows = []
        skipped = 0
        for line in lines[header_index + 2:]:
            if not line.strip():
                continue
            values = _number_fields(line)
            if values is None or len(values) != len(columns):
                skipped += 1
                continue
            rows.append(values)
        if rows:
            blocks.append({"id": "step-%d" % (index + 1), "label": label,
                           "columns": columns, "rows": rows})
        if skipped:
            warnings.append("step %d: 跳过 %d 行不完整或非数值记录" % (index + 1, skipped))
    if not blocks:
        raise ValueError("TRIOS 文件没有可读取的 [step] 数值数据")

    metadata = {}
    for line in text.splitlines():
        stripped = line.strip()
        fields = _fields(line)
        if len(fields) >= 2:
            metadata.setdefault(fields[0].strip().lower(), fields[1].strip())
    acquisition = {}
    mass = re.search(r"(?im)^Sample Mass\t([0-9.+-]+)\s*mg", text)
    if mass:
        acquisition["sample_mass"] = {"value": float(mass.group(1)), "unit": "mg"}
    for key in ("Gas 1", "Gas 2", "Flow Rate"):
        found = re.search(r"(?im)^%s\t(.+)$" % re.escape(key), text)
        if found:
            acquisition[key.lower().replace(" ", "_")] = {"value": found.group(1).strip(), "unit": ""}
    instrument = {"vendor": "TA Instruments"}
    if metadata.get("instrument type"):
        instrument["model"] = metadata["instrument type"]
    technique = "tga" if any(
        column["quantity"] == "mass_percent"
        for block in blocks for column in block["columns"]) else "dsc"
    return make_dataset(FORMAT_ID, technique, file_name, raw, blocks,
                        instrument=instrument, acquisition=acquisition,
                        warnings=warnings)
