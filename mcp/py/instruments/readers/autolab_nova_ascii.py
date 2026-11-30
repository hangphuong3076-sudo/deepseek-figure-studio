"""Metrohm Autolab NOVA ASCII exports (CV/LSV/i-t/EIS column tables).

NOVA's "Export ASCII data" writes one header line of ``Name (unit)`` columns
(``Potential applied (V)``, ``WE(1).Current (A)``, ``Frequency (Hz)``,
``Z' (Ω)``, ``-Z'' (Ω)`` ...) followed by numbers, separated by ``;``, tab or
``,``; decimal commas follow the Windows locale. Verified on public NOVA
exports (CV ``;``/decimal comma, LSV tab, EIS ``;``) — see
fixtures/instruments/SOURCES-echem_bet_uv.md.
"""
import re

from ..dataset import make_dataset
from .common import cell, decode_text


FORMAT_ID = "autolab_nova_ascii"
TECHNIQUE = "cv"
_SUFFIXES = (".txt", ".csv", ".dat", ".asc")
# lower-case label (without unit) -> quantity
_QUANTITIES = {
    "potential applied": "potential_applied",
    "we(1).potential": "potential",
    "we(1).current": "current",
    "we(1).charge": "charge",
    "time": "time",
    "corrected time": "time",
    "scan": "scan",
    "index": "index",
    "frequency": "frequency",
    "z'": "z_real",
    "-z''": "minus_z_imag",
    "z": "z_modulus",
    "-phase": "minus_phase",
    "current range": "current_range",
}


def _header_line(lower):
    for line in lower.lstrip("\ufeff\xef\xbb\xbf").splitlines():
        if line.strip():
            return line
    return ""


def detect_candidate(name, head_bytes, suffix, lower):
    if suffix not in _SUFFIXES:
        return None
    header = _header_line(lower)
    if "we(1)." in header and (".current (" in header or ".potential (" in header):
        return ("cv", 0.95, ["NOVA WE(1).Current/Potential 列标题", "扩展名 %s" % suffix])
    if ("index" in header and "frequency (hz)" in header and "z' (" in header
            and "-z'' (" in header):
        return ("eis", 0.93, ["NOVA Index/Frequency/Z'/-Z'' 列标题", "扩展名 %s" % suffix])
    return None


def _split_header(header):
    match = re.match(r"^(.*?)\s*\(([^()]*)\)\s*$", header.strip())
    if match:
        return match.group(1).strip(), match.group(2).strip()
    return header.strip(), ""


def read(raw, name):
    text = decode_text(raw).lstrip("\ufeff")
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip()), None)
    if start is None:
        raise ValueError("NOVA 导出文件为空")
    header_line = lines[start]
    delimiter = "\t" if "\t" in header_line else ";" if ";" in header_line else ","
    headers = [h.strip() for h in header_line.split(delimiter)]
    while headers and not headers[-1]:
        headers.pop()
    specs = [_split_header(h) for h in headers]
    quantities = [_QUANTITIES.get(label.lower(), re.sub(r"[^a-z0-9+\-]+", "_", label.lower()).strip("_") or "column")
                  for label, _ in specs]
    if not any(q in ("current", "z_real") for q in quantities):
        raise ValueError("不是受支持的 NOVA 导出：缺少 WE(1).Current 或 Z' 列")
    rows, skipped = [], 0
    for line in lines[start + 1:]:
        if not line.strip():
            continue
        fields = line.split(delimiter)
        if len(fields) > len(headers) and not any(f.strip() for f in fields[len(headers):]):
            fields = fields[:len(headers)]
        if len(fields) != len(headers):
            skipped += 1
            continue
        rows.append([cell(value) for value in fields])
    warnings = []
    if skipped:
        warnings.append("跳过 %d 行列数与表头不一致的数据" % skipped)

    def first(*names):
        return next((quantities.index(n) for n in names if n in quantities), None)

    if "z_real" in quantities and "minus_z_imag" in quantities:
        technique, xi, yi = "eis", first("z_real"), first("minus_z_imag")
    else:
        yi = first("current")
        xi = first("potential_applied", "potential")
        technique = "cv"
        if xi is None:
            xi = first("time")
            technique = "amperometric"
        if xi is None:
            raise ValueError("NOVA 导出缺少电位或时间列，无法确定横轴")
    rows = [row for row in rows if isinstance(row[xi], (int, float)) and isinstance(row[yi], (int, float))]
    if not rows:
        raise ValueError("NOVA 导出没有有效数值行")
    columns = []
    for index, ((label, unit), quantity) in enumerate(zip(specs, quantities)):
        role = "x" if index == xi else "y" if index == yi else "aux"
        columns.append({"name": headers[index], "quantity": quantity, "unit": unit, "role": role})
    blocks = []
    scan_index = first("scan")
    scans = []
    if scan_index is not None and technique == "cv":
        for row in rows:
            if row[scan_index] not in scans:
                scans.append(row[scan_index])
    if len(scans) > 1:
        for scan in scans:
            label = "Scan %s" % (int(scan) if isinstance(scan, float) and scan.is_integer() else scan)
            blocks.append({"id": "scan_%d" % (len(blocks) + 1), "label": label, "columns": columns,
                           "rows": [row for row in rows if row[scan_index] == scan]})
    else:
        label = {"eis": "EIS", "cv": "Voltammetry", "amperometric": "Chronoamperometry"}[technique]
        blocks.append({"id": "data", "label": label, "columns": columns, "rows": rows})
    acquisition = {"delimiter": {"\t": "tab", ";": "semicolon", ",": "comma"}[delimiter]}
    return make_dataset(FORMAT_ID, technique, name, raw, blocks,
                        instrument={"vendor": "Metrohm Autolab", "software": "NOVA"},
                        acquisition=acquisition, warnings=warnings)
