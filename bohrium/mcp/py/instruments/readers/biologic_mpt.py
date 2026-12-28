import csv

from ..dataset import make_dataset
from .common import cell, decode_text


FORMAT_ID = "biologic_mpt"


def _quantity_unit(header):
    name, sep, unit = header.strip().partition("/")
    return name.strip(), unit.strip() if sep else ""


def read(raw, name):
    text = decode_text(raw)
    lines = text.splitlines()
    header_index = next((i for i, line in enumerate(lines)
                         if "\t" in line and
                         ("freq/Hz" in line.lower() or "time/s" in line.lower())), None)
    if header_index is None:
        raise ValueError("未找到 BioLogic MPT 表头")
    headers = next(csv.reader([lines[header_index]], delimiter="\t"))
    while headers and not headers[-1].strip():
        headers.pop()
    rows = []
    for line in lines[header_index + 1:]:
        if not line.strip():
            continue
        values = next(csv.reader([line], delimiter="\t"))
        if len(values) < len(headers):
            break
        rows.append([cell(value) for value in values[:len(headers)]])
    if not rows:
        raise ValueError("BioLogic MPT 数据表没有有效数值行")
    normalized = [_quantity_unit(header)[0].lower() for header in headers]
    try:
        re_idx = next(i for i, col in enumerate(normalized) if col.startswith("re(z)"))
        im_idx = next(i for i, col in enumerate(normalized) if "im(z)" in col)
    except StopIteration as exc:
        raise ValueError("当前 BioLogic MPT reader 仅验证了 EIS 表（需 Re(Z) 与 Im(Z)）") from exc
    im_is_already_negated = normalized[im_idx].startswith("-")
    columns = []
    for i, header in enumerate(headers):
        quantity, unit = _quantity_unit(header)
        q = ("z_real" if i == re_idx else
             "minus_z_imag" if i == im_idx and im_is_already_negated else
             "z_imag" if i == im_idx else quantity.lower())
        role = ("x" if i == re_idx else
                "y" if i == im_idx and im_is_already_negated else "aux")
        columns.append({"name": header.strip(), "quantity": q, "unit": unit, "role": role})
    if not im_is_already_negated:
        im_unit = _quantity_unit(headers[im_idx])[1]
        columns.append({"name": "-Im(Z) (%s)" % im_unit, "quantity": "minus_z_imag",
                        "unit": im_unit, "role": "y"})
        for row in rows:
            row.append(-row[im_idx] if isinstance(row[im_idx], (int, float)) else None)
    instrument = {"vendor": "BioLogic"} if "BioLogic" in text else {}
    if "EC-Lab" in text:
        instrument["software"] = "EC-Lab"
    return make_dataset(FORMAT_ID, "eis", name, raw, [{
        "id": "spectrum", "label": "EIS",
        "columns": columns, "rows": rows,
    }], instrument=instrument,
       warnings=([] if im_is_already_negated else
                 ["Nyquist y 列由文件中的 Im(Z) 按 −Im(Z) 约定派生，原始列保留。"]))
