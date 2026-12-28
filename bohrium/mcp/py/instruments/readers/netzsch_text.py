import re

from ..dataset import make_dataset
from .common import cell, decode_text


FORMAT_ID = "netzsch_text"
_UNITS = {
    "Temp.": ("temperature", "°C"),
    "Time": ("time", "min"),
    "DSC": ("heat_flow", "uV/mg"),
    "Mass": ("mass_percent", "%"),
    "Sensit.": ("sensitivity", "uV/mW"),
}


def _column(header):
    header = header.strip()
    match = re.match(r"(.+?)(?:/|\s+)\s*\(([^()]*)\)\s*$", header)
    if not match:
        match = re.match(r"(.+?)/(.+)$", header)
    if match:
        label, unit = match.group(1).strip(), match.group(2).strip()
    else:
        label, unit = header, ""
    quantity, default_unit = _UNITS.get(label, (label.lower().replace(" ", "_"), unit))
    return label, quantity, unit or default_unit


def read(raw, name):
    text = decode_text(raw)
    if not re.search(r"(?im)^#FORMAT:\s*NETZSCH", text):
        raise ValueError("缺少 NETZSCH text export #FORMAT 标识")
    lines = text.splitlines()
    meta = {}
    header_index = None
    for index, line in enumerate(lines):
        if line.startswith("##"):
            header_index = index
            break
        match = re.match(r"^#([^:]+):\s*(.*)$", line)
        if match:
            meta[match.group(1).strip()] = match.group(2).strip()
    if header_index is None:
        raise ValueError("未找到 NETZSCH ## 列标题")
    headers = re.split(r"\t+|;+", lines[header_index][2:].strip())
    if len(headers) < 2:
        raise ValueError("NETZSCH 列标题格式无效")
    separator = "\t" if "TAB" in meta.get("SEPARATOR", "").upper() else ";"
    rows = []
    for line in lines[header_index + 1:]:
        if not line.strip() or line.startswith("#"):
            continue
        fields = re.split(r"\t+|;+", line.strip()) if separator == "\t" else line.strip().split(";")
        if len(fields) != len(headers):
            break
        row = [cell(value) for value in fields]
        if any(value is not None and not isinstance(value, (int, float)) for value in row):
            break
        rows.append(row)
    if not rows:
        raise ValueError("NETZSCH 数据表没有有效数值行")
    column_specs = [_column(header) for header in headers]
    columns = []
    for label, quantity, unit in column_specs:
        role = "x" if quantity == "temperature" else "y" if quantity in ("mass_percent", "heat_flow") else "aux"
        columns.append({"name": "%s (%s)" % (label, unit) if unit else label,
                        "quantity": quantity, "unit": unit, "role": role})
    measure_type = meta.get("MTYPE", "").strip().lower()
    technique = "tga" if "tg" in measure_type or "mass" in measure_type else "dsc"
    instrument = {"vendor": "NETZSCH"}
    if meta.get("INSTRUMENT"):
        instrument["model"] = meta["INSTRUMENT"]
    acquisition = {}
    mass = meta.get("SAMPLE MASS /mg")
    if mass:
        try:
            acquisition["sample_mass"] = {"value": float(mass), "unit": "mg"}
        except ValueError:
            pass
    for key in ("PROTECTIVE GAS", "PURGE GAS 1", "PURGE GAS 2"):
        if meta.get(key):
            acquisition[key.lower().replace(" ", "_")] = {"value": meta[key], "unit": ""}
    return make_dataset(FORMAT_ID, technique, name, raw, [{
        "id": "thermal", "label": meta.get("IDENTITY") or "Thermal analysis",
        "columns": columns, "rows": rows,
    }], instrument=instrument, acquisition=acquisition)
