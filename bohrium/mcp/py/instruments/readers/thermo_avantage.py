import io
import re
from importlib.util import find_spec

from ..archive import open_safe_zip, parse_xml
from ..dataset import make_dataset

if find_spec("openpyxl") is None:               # report it now, load it when a file needs it
    raise ModuleNotFoundError("No module named 'openpyxl'", name="openpyxl")


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _number_unit(value):
    if isinstance(value, (int, float)):
        return float(value), ""
    match = re.fullmatch(r"\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*([^\d\s].*?)?\s*", str(value or ""))
    return (float(match.group(1)), (match.group(2) or "").strip()) if match else (None, None)


def read(raw, file_name):
    with open_safe_zip(raw) as archive:
        names = [item.filename for item in archive.infolist()]
        for name in names:
            if name.lower().endswith((".xml", ".rels")):
                parse_xml(archive.read(name))
    from openpyxl import load_workbook
    try:
        workbook = load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
    except Exception as exc:
        raise ValueError("Avantage XLSX 工作簿无效") from exc
    try:
        blocks = []
        common = {}
        titles = workbook["Titles"] if "Titles" in workbook.sheetnames else None
        software = ""
        if titles is not None:
            for row in titles.iter_rows(values_only=True):
                for value in row:
                    if isinstance(value, str) and "avantage" in value.lower():
                        software = "Avantage"
                        break
                if software:
                    break
        for sheet in workbook.worksheets:
            if sheet.title in ("Peak Table", "Titles", "Sheet1"):
                continue
            values = list(sheet.iter_rows(values_only=True))
            header_index = next((i for i, row in enumerate(values)
                                 if any("binding energy" in _text(value).lower()
                                        for value in row)), None)
            if header_index is None or header_index + 1 >= len(values):
                continue
            headers, units = values[header_index], values[header_index + 1]
            x_index = next((i for i, value in enumerate(headers)
                            if "binding energy" in _text(value).lower()), None)
            y_indices = [i for i, value in enumerate(units)
                         if "counts / s" in _text(value).lower()]
            if x_index is None or not y_indices:
                continue
            x_unit = _text(units[x_index]) or "eV"
            columns = [{
                "name": "Binding Energy (" + x_unit + ")",
                "quantity": "binding_energy", "unit": x_unit, "role": "x",
            }]
            for y_index in y_indices:
                label = _text(headers[y_index]) or "Intensity"
                unit = _text(units[y_index])
                columns.append({
                    "name": label + " (" + unit + ")",
                    "quantity": "background" if "background" in label.lower() or "backgnd" in label.lower()
                                else "counts_per_second",
                    "unit": unit, "role": "y",
                })
            rows = []
            for row in values[header_index + 2:]:
                x = row[x_index] if x_index < len(row) else None
                if not isinstance(x, (int, float)):
                    continue
                ys = [row[i] if i < len(row) and isinstance(row[i], (int, float)) else None
                      for i in y_indices]
                if any(value is not None for value in ys):
                    rows.append([float(x), *[float(value) if value is not None else None for value in ys]])
            if not rows:
                continue
            title = sheet.title
            blocks.append({"id": "region-%d" % (len(blocks) + 1),
                           "label": title, "columns": columns, "rows": rows})
            acquisition = {}
            for row in values[:12]:
                if len(row) < 9:
                    continue
                key, value = _text(row[7]).lower(), row[8]
                if key == "number of scans" and isinstance(value, (int, float)):
                    acquisition["scans"] = int(value)
                elif key in ("energy step size", "dwell time"):
                    parsed, unit = _number_unit(value)
                    if parsed is not None and (key == "energy step size" or unit.lower() in ("s", "ms")):
                        acquisition["step_ev" if key == "energy step size" else "dwell_s"] = (
                            parsed / 1000 if unit.lower() == "ms" else parsed)
                elif key == "analyser mode":
                    match = re.search(r"pass\s+energy\s+([0-9.]+)", str(value), re.I)
                    if match:
                        acquisition["pass_energy"] = float(match.group(1))
            blocks[-1]["acquisition"] = acquisition
            if not common:
                for row in values[:12]:
                    if len(row) < 9:
                        continue
                    key = _text(row[7]).lower()
                    value = row[8]
                    if key == "number of scans" and isinstance(value, (int, float)):
                        common["number_of_scans"] = {"value": int(value), "unit": "1"}
                    elif key == "energy step size":
                        parsed, unit = _number_unit(value)
                        if parsed is not None:
                            common["energy_step"] = {"value": parsed, "unit": unit}
                    elif key == "analyser mode":
                        match = re.search(r"pass\s+energy\s+([0-9.]+)\s*([A-Za-z]+)",
                                          str(value), re.IGNORECASE)
                        if match:
                            common["pass_energy"] = {
                                "value": float(match.group(1)), "unit": match.group(2)}
                    elif key == "source gun type" and value:
                        common["source_gun"] = {"value": str(value), "unit": ""}
        if not blocks:
            raise ValueError("Avantage 工作簿没有 Binding Energy / Counts 数据区")
        return make_dataset(
            "thermo_avantage", "xps", file_name, raw, blocks,
            instrument={"software": software} if software else {},
            acquisition=common,
            warnings=["同一工作簿各区域的采集参数可能不同；acquisition 仅保留首个区域可读取的值"])
    finally:
        workbook.close()
