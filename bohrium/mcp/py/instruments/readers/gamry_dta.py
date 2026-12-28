import re

from ..dataset import make_dataset
from .common import cell, decode_text


FORMAT_ID = "gamry_dta"
_UNITS = {
    "Time": ("time", "s"), "Freq": ("frequency", "Hz"),
    "Zreal": ("z_real", "Ω"), "Zimag": ("z_imag", "Ω"),
    "Zsig": ("z_signal", "Ω"), "Zmod": ("z_magnitude", "Ω"),
    "Zphz": ("phase", "deg"), "Idc": ("current", "A"),
    "Vdc": ("voltage", "V"), "IERange": ("current_range", ""),
}


def read(raw, name):
    text = decode_text(raw)
    lines = text.splitlines()
    if not re.search(r"(?im)^EXPLAIN\s*$", text):
        raise ValueError("缺少 Gamry DTA EXPLAIN 文件标识")
    table_index = next((i for i, line in enumerate(lines)
                        if line.upper().startswith("ZCURVE\tTABLE")), None)
    if table_index is None:
        raise ValueError("Gamry DTA 中没有 ZCURVE EIS 数据表")
    headers = lines[table_index + 1].strip().split("\t")
    data_start = table_index + 3
    rows = []
    for line in lines[data_start:]:
        parts = line.strip().split("\t")
        if len(parts) != len(headers):
            break
        if not parts[0].strip().isdigit():
            break
        rows.append([cell(part) for part in parts])
    if not rows:
        raise ValueError("Gamry ZCURVE 数据表没有有效数值行")
    columns = []
    real_index = imag_index = None
    for i, header in enumerate(headers):
        quantity, unit = _UNITS.get(header.strip(), (header.strip().lower(), ""))
        if quantity == "z_real":
            real_index = i
        elif quantity == "z_imag":
            imag_index = i
        role = "x" if quantity == "z_real" else "aux"
        columns.append({"name": header.strip(), "quantity": quantity,
                        "unit": unit, "role": role})
    if real_index is None or imag_index is None:
        raise ValueError("Gamry ZCURVE 缺少 Zreal/Zimag 列")
    columns.append({"name": "-Z'' (Ω)", "quantity": "minus_z_imag",
                    "unit": "Ω", "role": "y"})
    for row in rows:
        row.append(-row[imag_index] if isinstance(row[imag_index], (int, float)) else None)
    instrument = {"vendor": "Gamry"}
    pstat = re.search(r"(?im)^PSTAT\tPSTAT\t([^\t\r\n]+)", text)
    if pstat:
        instrument["model"] = pstat.group(1).strip()
    acquisition = {}
    for key, unit in (("VDC", "V"), ("FREQINIT", "Hz"), ("FREQFINAL", "Hz"),
                      ("PTSPERDEC", "points/decade"), ("VAC", "mV rms"),
                      ("AREA", "cm²")):
        match = re.search(r"(?im)^%s\t\w+\t([-+\d.eE]+)" % key, text)
        if match:
            acquisition[key.lower()] = {"value": float(match.group(1)), "unit": unit}
    return make_dataset(FORMAT_ID, "eis", name, raw, [{
        "id": "zcurve", "label": "ZCURVE",
        "columns": columns, "rows": rows,
    }], instrument=instrument, acquisition=acquisition,
       warnings=["Nyquist y 列由 Zimag 按 −Z'' 约定派生，原始 Zimag 列保留。"])
