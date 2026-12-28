import csv
import re

from ..dataset import make_dataset
from .common import cell, decode_text


FORMAT_ID = "chi_bin_txt"


def read(raw, name):
    text = decode_text(raw)
    if not re.search(r"(?i)A\.C\. Impedance", text) or "CHI" not in text:
        raise ValueError("缺少 CH Instruments 阻抗导出标识")
    lines = text.splitlines()
    header_index = next((i for i, line in enumerate(lines)
                         if "Freq/Hz" in line and "Z'" in line and 'Z"' in line), None)
    if header_index is None:
        raise ValueError("未找到 CHI 阻抗列标题")
    headers = next(csv.reader([lines[header_index]], skipinitialspace=True))
    rows = []
    for line in lines[header_index + 1:]:
        if not line.strip():
            continue
        values = next(csv.reader([line], skipinitialspace=True))
        if len(values) != len(headers):
            break
        parsed = [cell(value) for value in values]
        if any(not isinstance(value, (int, float)) for value in parsed):
            break
        rows.append(parsed)
    if not rows:
        raise ValueError("CHI 阻抗数据表没有有效数值行")
    units = [("frequency", "Hz"), ("z_real", "Ω"), ("z_imag", "Ω"),
             ("z_magnitude", "Ω"), ("phase", "deg")]
    columns = []
    for i, (header, (quantity, unit)) in enumerate(zip(headers, units)):
        columns.append({"name": header.strip(), "quantity": quantity, "unit": unit,
                        "role": "x" if quantity == "z_real" else "aux"})
    real_index, imag_index = 1, 2
    columns.append({"name": "-Z'' (Ω)", "quantity": "minus_z_imag",
                    "unit": "Ω", "role": "y"})
    for row in rows:
        row.append(-row[imag_index])
    model = re.search(r"(?im)^Instrument Model:\s*(.+)$", text)
    acquisition = {}
    for key, unit in (("High Frequency", "Hz"), ("Low Frequency", "Hz"),
                      ("Amplitude", "V"), ("Quiet Time", "s"), ("Cycles (.1-1Hz)", "")):
        match = re.search(r"(?im)^%s\s*=\s*([-+\d.eE]+)" % re.escape(key), text)
        if match:
            acquisition[key.lower().replace(" ", "_")] = {
                "value": float(match.group(1)), "unit": unit}
    return make_dataset(FORMAT_ID, "eis", name, raw, [{
        "id": "impedance", "label": "A.C. Impedance",
        "columns": columns, "rows": rows,
    }], instrument={"vendor": "CH Instruments",
                    **({"model": model.group(1).strip()} if model else {})},
       acquisition=acquisition,
       warnings=["Nyquist y 列由 Z'' 按 −Z'' 约定派生，原始 Z'' 列保留。"])
