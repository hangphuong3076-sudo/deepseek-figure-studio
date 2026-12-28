import csv
import io
import re

from ..dataset import make_dataset
from .common import cell, decode_text


FORMAT_ID = "neware_text"
_UNITS = {
    "Capacity(Ah)": ("capacity", "Ah"),
    "Voltage(V)": ("voltage", "V"),
    "Current(A)": ("current", "A"),
    "Time(s)": ("time", "s"),
    "Total Time(s)": ("total_time", "s"),
    "Cycle Index": ("cycle_index", ""),
    "Step Index": ("step_index", ""),
}


def read(raw, name):
    source_name = name
    text = decode_text(raw)
    reader = csv.reader(io.StringIO(text))
    headers = next(reader, [])
    required = {"DataPoint", "Cycle Index", "Step Type", "Current(A)", "Voltage(V)"}
    if not required.issubset({header.strip() for header in headers}):
        raise ValueError("缺少 Neware 导出所需的 DataPoint/Cycle/Current/Voltage 列")
    rows = []
    for values in reader:
        if not values or not any(value.strip() for value in values):
            continue
        if len(values) != len(headers):
            raise ValueError("Neware CSV 行列数不一致")
        rows.append([cell(value) for value in values])
    if not rows:
        raise ValueError("Neware CSV 没有数据行")
    columns = []
    for header in headers:
        column_name = header.strip()
        quantity, unit = _UNITS.get(
            column_name,
            (re.sub(r"[^a-z0-9]+", "_", column_name.lower()).strip("_"), ""))
        role = "x" if quantity == "capacity" else "y" if quantity == "voltage" else "aux"
        columns.append({"name": column_name, "quantity": quantity, "unit": unit, "role": role})
    instrument = {"vendor": "Neware"} if "neware" in str(source_name).lower() else {}
    return make_dataset(FORMAT_ID, "battery_cycle", source_name, raw, [{
        "id": "cycling", "label": "Battery cycling data",
        "columns": columns, "rows": rows,
    }], instrument=instrument)
