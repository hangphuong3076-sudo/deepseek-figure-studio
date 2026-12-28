import re

import xlrd

from ..dataset import make_dataset


def _measurement(value):
    match = re.fullmatch(r"\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*([^\d\s].*?)?\s*", str(value or ""))
    if not match:
        return None
    return float(match.group(1)), (match.group(2) or "").strip()


def read(raw, file_name):
    if not raw.startswith(b"\xd0\xcf\x11\xe0"):
        raise ValueError("Micromeritics XLS 缺少 OLE 工作簿标识")
    try:
        workbook = xlrd.open_workbook(file_contents=raw, on_demand=True)
    except Exception as exc:
        raise ValueError("Micromeritics XLS 工作簿无效") from exc
    try:
        block = None
        acquisition = {}
        instrument = {}
        for sheet in workbook.sheets():
            rows = [[sheet.cell_value(r, c) for c in range(sheet.ncols)]
                    for r in range(sheet.nrows)]
            if not instrument and rows and rows[1]:
                software = str(rows[1][0]).strip()
                if software:
                    instrument["software"] = software
            for row_index, row in enumerate(rows):
                for column_index in range(len(row) - 1):
                    left, right = str(row[column_index]).lower(), str(row[column_index + 1]).lower()
                    if "relative pressure" in left and "quantity adsorbed" in right:
                        data = []
                        for values in rows[row_index + 1:]:
                            x = values[column_index] if column_index < len(values) else None
                            y = values[column_index + 1] if column_index + 1 < len(values) else None
                            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                                data.append([float(x), float(y)])
                            elif data:
                                break
                        if data:
                            xunit = "1"
                            ymatch = re.search(r"\(([^)]+)\)", str(row[column_index + 1]))
                            yunit = ymatch.group(1) if ymatch else ""
                            block = {
                                "id": "isotherm", "label": "Adsorption isotherm",
                                "columns": [
                                    {"name": "Relative Pressure (p/p0)", "quantity": "relative_pressure",
                                     "unit": xunit, "role": "x"},
                                    {"name": "Quantity Adsorbed (" + yunit + ")" if yunit else "Quantity Adsorbed",
                                     "quantity": "adsorbed_amount", "unit": yunit, "role": "y"},
                                ],
                                "rows": data,
                            }
                        break
                if block:
                    break
            if block:
                for row in rows[:20]:
                    if len(row) >= 4:
                        key, value = str(row[2]).strip().lower().rstrip(":"), row[3]
                        if key == "analysis adsorptive" and value:
                            acquisition["adsorptive"] = {"value": str(value), "unit": ""}
                        elif key == "analysis bath temp.":
                            measured = _measurement(value)
                            if measured:
                                acquisition["bath_temperature"] = {
                                    "value": measured[0], "unit": measured[1]}
                    if len(row) >= 2 and str(row[0]).strip().lower() == "sample mass:":
                        measured = _measurement(row[1])
                        if measured:
                            acquisition["sample_mass"] = {"value": measured[0], "unit": measured[1]}
                break
    finally:
        workbook.release_resources()
    if block is None:
        raise ValueError("Micromeritics XLS 中没有 Relative Pressure / Quantity Adsorbed 数据")
    return make_dataset("micromeritics_xls", "bet", file_name, raw, [block],
                        instrument=instrument, acquisition=acquisition)
