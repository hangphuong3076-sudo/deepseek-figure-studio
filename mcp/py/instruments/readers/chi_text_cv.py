import csv
import re

from ..dataset import make_dataset
from .common import cell, decode_text


FORMAT_ID = "chi_text_cv"
# Technique title (second line of a CHI text export) -> (technique, x header, y header)
TECHNIQUES = {
    "cyclic voltammetry": ("cv", "Potential/V", "Current/A"),
    "linear sweep voltammetry": ("cv", "Potential/V", "Current/A"),
    "amperometric i-t curve": ("amperometric", "Time/sec", "Current/A"),
}
_COLUMNS = {"Potential/V": ("potential", "V"), "Current/A": ("current", "A"),
            "Time/sec": ("time", "s"), "Charge/C": ("charge", "C")}


def title_of(text):
    lines = text.splitlines()
    return lines[1].strip().lower() if len(lines) > 1 else ""


def read(raw, name):
    text = decode_text(raw)
    title = title_of(text)
    if title not in TECHNIQUES or not re.search(r"(?im)^Instrument Model:\s*CHI", text):
        raise ValueError("缺少 CH Instruments CV/LSV/i-t 文本导出标识")
    technique, x_name, y_name = TECHNIQUES[title]
    lines = text.splitlines()
    header_index = next((i for i, line in enumerate(lines)
                         if line.replace(" ", "").startswith(x_name + "," + y_name)), None)
    if header_index is None:
        raise ValueError("未找到 CHI 列标题 %s, %s" % (x_name, y_name))
    headers = [h.strip() for h in next(csv.reader([lines[header_index]]))]
    rows = []
    for line in lines[header_index + 1:]:
        if not line.strip():
            if rows:
                break
            continue
        values = [cell(v) for v in next(csv.reader([line]))]
        if len(values) != len(headers) or any(
                not isinstance(v, (int, float)) for v in values):
            break
        rows.append(values)
    if not rows:
        raise ValueError("CHI 数据表没有有效数值行")
    columns = []
    for index, header in enumerate(headers):
        quantity, unit = _COLUMNS.get(header, (header, ""))
        columns.append({"name": header, "quantity": quantity, "unit": unit,
                        "role": "x" if index == 0 else "y" if index == 1 else "aux"})
    model = re.search(r"(?im)^Instrument Model:\s*(.+)$", text)
    acquisition = {"technique_title": lines[1].strip(), "date": lines[0].strip()}
    for line in lines[2:header_index]:
        match = re.match(r"^\s*([A-Za-z][^=]*?)\s*(?:\(([^)]*)\))?\s*=\s*(\S+)\s*$", line)
        if not match:
            continue
        key = re.sub(r"[^a-z0-9]+", "_", match.group(1).lower()).strip("_")
        value = cell(match.group(3))
        acquisition[key] = ({"value": value, "unit": match.group(2) or ""}
                            if isinstance(value, (int, float)) else value)
    return make_dataset(FORMAT_ID, technique, name, raw, [{
        "id": "data", "label": lines[1].strip(), "columns": columns, "rows": rows,
    }], instrument={"vendor": "CH Instruments",
                    **({"model": model.group(1).strip()} if model else {})},
       acquisition=acquisition)
