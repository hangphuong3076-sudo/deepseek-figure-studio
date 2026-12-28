import csv
import re

from ..dataset import make_dataset
from .common import cell, decode_text


_HEADER = re.compile(r'^\*([^ ]+)\s+"?(.*?)"?\s*$')


def read(raw, file_name):
    text = decode_text(raw)
    lines = text.splitlines()
    if not lines or lines[0].strip() != "*RAS_DATA_START":
        raise ValueError("缺少 Rigaku RAS 数据标识")
    metadata = {}
    data = []
    in_data = False
    for line in lines[1:]:
        if line.strip() == "*RAS_INT_START":
            in_data = True
            continue
        if line.strip() == "*RAS_INT_END":
            break
        if in_data:
            fields = next(csv.reader([line.split("#", 1)[0].strip()], delimiter=" "))
            fields = [field for field in fields if field]
            if len(fields) < 2:
                continue
            data.append([cell(value) for value in fields[:3]])
        else:
            match = _HEADER.match(line.strip())
            if match:
                metadata[match.group(1)] = match.group(2)
    if not data:
        raise ValueError("Rigaku RAS 文件没有强度数据")
    xunit = metadata.get("MEAS_SCAN_UNIT_X", "deg")
    yunit = metadata.get("MEAS_SCAN_UNIT_Y", "counts")
    columns = [
        {"name": "2θ (" + xunit + ")", "quantity": "two_theta", "unit": xunit, "role": "x"},
        {"name": "Intensity (" + yunit + ")", "quantity": "intensity", "unit": yunit, "role": "y"},
    ]
    if len(data[0]) > 2:
        columns.append({"name": "Auxiliary", "quantity": "auxiliary", "unit": "", "role": "aux"})
        data = [row if len(row) == 3 else row + [None] for row in data]
    acquisition = {}
    for key, name, unit in (("MEAS_SCAN_SPEED", "scan_speed", metadata.get("MEAS_SCAN_SPEED_UNIT", "")),
                            ("MEAS_SCAN_STEP", "step", xunit),
                            ("MEAS_SCAN_START", "start", xunit),
                            ("MEAS_SCAN_STOP", "stop", xunit)):
        if metadata.get(key):
            acquisition[name] = {"value": float(metadata[key]), "unit": unit}
    return make_dataset(
        "rigaku_ras", "xrd", file_name, raw,
        [{"id": "scan", "label": metadata.get("DISP_NOTE", "XRD scan"),
          "columns": columns, "rows": data}],
        instrument={"vendor": "Rigaku"}, acquisition=acquisition)
