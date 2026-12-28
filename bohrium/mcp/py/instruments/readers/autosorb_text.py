import re

from ..dataset import make_dataset
from .common import cell, decode_text


FORMAT_ID = "autosorb_text"
_NUMBER = re.compile(r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?)\s+"
                     r"([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?)\s*$")


def read(raw, name):
    text = decode_text(raw)
    if "ASiQwin" not in text and "Autosorb" not in text:
        raise ValueError("缺少 Quantachrome ASiQwin/Autosorb 文件标识")
    lines = text.splitlines()
    header_line = next((i for i, line in enumerate(lines)
                        if "Relative" in line and any(
                            "Pressure" in candidate
                            for candidate in lines[i:i + 3])), None)
    if header_line is None:
        raise ValueError("未找到相对压力数据表")
    rows = []
    for line in lines[header_line + 1:]:
        match = _NUMBER.match(line)
        if match:
            rows.append([float(match.group(1)), float(match.group(2))])
        elif rows and not line.strip():
            break
    if not rows:
        raise ValueError("ASiQwin 数据表没有有效数值行")
    instrument_match = re.search(r"Instrument:\s*([^\r\n]+)", text, re.I)
    gas_match = re.search(r"Analysis gas:\s*([^\r\n]+)", text, re.I)
    mass_match = re.search(r"Sample Weight:\s*([-+\d.eE]+)\s*(g|mg)\b", text, re.I)
    temp_match = re.search(r"Bath temp\.\s*:\s*([-+\d.eE]+)\s*(K|°C|C)\b", text, re.I)
    acquisition = {}
    if gas_match:
        acquisition["adsorbate"] = {"value": gas_match.group(1).strip(), "unit": ""}
    if mass_match:
        acquisition["sample_mass"] = {
            "value": float(mass_match.group(1)), "unit": mass_match.group(2)}
    if temp_match:
        acquisition["bath_temperature"] = {
            "value": float(temp_match.group(1)), "unit": temp_match.group(2)}
    return make_dataset(FORMAT_ID, "bet", name, raw, [{
        "id": "isotherm", "label": "吸附/脱附等温线",
        "columns": [
            {"name": "Relative Pressure (P/P₀)", "quantity": "relative_pressure",
             "unit": "1", "role": "x"},
            {"name": "Adsorbed Volume (cm³/g STP)", "quantity": "adsorbed_volume",
             "unit": "cm³/g STP", "role": "y"},
        ],
        "rows": rows,
    }], instrument={
        "vendor": "Quantachrome",
        **({"model": instrument_match.group(1).strip()} if instrument_match else {}),
    }, acquisition=acquisition)
