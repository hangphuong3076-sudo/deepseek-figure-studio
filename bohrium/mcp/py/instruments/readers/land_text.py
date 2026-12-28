import csv
import io

from ..dataset import make_dataset
from .common import cell, decode_text


def read(raw, file_name):
    text = decode_text(raw)
    lines = text.splitlines()
    header_index = next((i for i, line in enumerate(lines)
                         if "channel_index" in line.lower() and "voltage_v" in line.lower()), None)
    if header_index is None:
        raise ValueError("未找到 Landt 电池循环 CSV 列标题")
    headers = next(csv.reader([lines[header_index]]))
    while headers and not headers[-1].strip():
        headers.pop()
    rows = []
    for row in csv.reader(io.StringIO("\n".join(lines[header_index + 1:]))):
        if not row or not any(value.strip() for value in row):
            continue
        row = [cell(value) for value in row[:len(headers)]]
        if len(row) != len(headers):
            raise ValueError("Landt CSV 数据列宽与表头不一致")
        rows.append(row)
    if not rows:
        raise ValueError("Landt CSV 没有循环数据")
    columns = []
    for name in headers:
        key = name.strip()
        role = "x" if key == "test_time_s" else "y" if key == "voltage_V" else "aux"
        unit = {"test_time_s": "s", "step_time_s": "s", "current_A": "A",
                "voltage_V": "V", "discharge_capacity_Ah": "Ah",
                "charge_capacity_Ah": "Ah", "discharge_energy_Wh": "Wh",
                "charge_energy_Wh": "Wh", "temperature_1_C": "°C",
                "temperature_2_C": "°C", "temperature_3_C": "°C"}.get(key, "")
        quantity = key.lower()
        columns.append({"name": key + (" (" + unit + ")" if unit else ""),
                        "quantity": quantity, "unit": unit, "role": role})
    return make_dataset(
        "land_text", "battery_cycle", file_name, raw,
        [{"id": "cycle", "label": "Landt cycling export",
          "columns": columns, "rows": rows}],
        instrument={"vendor": "Landt"})
