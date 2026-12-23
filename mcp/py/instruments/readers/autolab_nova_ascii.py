"""Metrohm Autolab NOVA ASCII exports (CV/LSV/i-t/EIS column tables).

NOVA's "Export ASCII data" writes one header line of ``Name (unit)`` columns
(``Potential applied (V)``, ``WE(1).Current (A)``, ``Frequency (Hz)``,
``Z' (Ω)``, ``-Z'' (Ω)`` ...) followed by numbers, separated by ``;``, tab or
``,``; decimal commas follow the Windows locale. Verified on public NOVA
exports (CV ``;``/decimal comma, LSV tab, EIS ``;``) — see
fixtures/instruments/SOURCES-echem_bet_uv.md.
"""
from itertools import groupby
import re

from ..dataset import ScanInputError, make_dataset
from .common import cell, decode_text


FORMAT_ID = "autolab_nova_ascii"
TECHNIQUE = "voltammetry"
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
    if ("index" in header and "frequency (hz)" in header and "z' (" in header
            and "-z'' (" in header):
        return ("eis", 0.93, ["NOVA Index/Frequency/Z'/-Z'' 列标题", "扩展名 %s" % suffix])
    if "we(1).current (" in header:
        if "we(1).potential (" in header or "potential applied (" in header:
            return ("voltammetry", 0.95, ["NOVA 电位和电流列，未声明 CV 或 LSV",
                                        "扩展名 %s" % suffix])
        if "time (" in header:
            return ("amperometric", 0.95, ["NOVA 时间和电流列", "扩展名 %s" % suffix])
    return None


def _has_reversal(rows, xi):
    # A change in sign is a property of the recorded steps, not proof of CV.
    up = down = False
    for i in range(1, len(rows)):
        step = rows[i][xi] - rows[i - 1][xi]
        up |= step > 0
        down |= step < 0
        if up and down:
            return True
    return False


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
    scan = ("current" in quantities and ("potential" in quantities or "potential_applied" in quantities)
            and not ("z_real" in quantities and "minus_z_imag" in quantities))
    if scan:
        def unique_index(*keys):
            hits = [i for i, q in enumerate(quantities) if q in keys]
            if len(hits) > 1:
                columns = "、".join(headers[i] for i in hits)
                raise ScanInputError("SCAN_COLUMNS", start + 1, f"NOVA 第 {start + 1} 行存在多个候选列（{columns}）。"
                                 "请确认要用的通道后单独导出，或按普通表格明确选列并按原行连线",
                                     candidates=[headers[i] for i in hits])
            return hits[0] if hits else None

        potential = unique_index("potential", "potential_applied")
        current = unique_index("current")
        channel = unique_index("scan")
        for index, wrong_unit in ((potential, "A"), (current, "V")):
            if re.fullmatch(r"[fpnuµμmkM]?" + wrong_unit, specs[index][1]):
                raise ScanInputError("SCAN_COLUMNS", start + 1,
                                     f"NOVA 第 {start + 1} 行 {headers[index]} 的单位和通道含义冲突。请核对仪器设置，不能仅替换单位文本",
                                     column=headers[index])
        if len(set(headers)) != len(headers):
            raise ScanInputError("SCAN_COLUMNS", start + 1, f"NOVA 第 {start + 1} 行存在重名列。请核对通道名称后重新导入")
    rows, skipped = [], 0
    for line_no, line in enumerate(lines[start + 1:], start + 2):
        if not line.strip():
            if scan and rows:
                if any(v.strip() for v in lines[line_no:]):
                    raise ScanInputError("SCAN_ROW", line_no, f"NOVA 第 {line_no} 行中断。请核对原文件并分开导入各扫描段")
                break
            continue
        fields = line.split(delimiter)
        if len(fields) > len(headers) and not any(f.strip() for f in fields[len(headers):]):
            fields = fields[:len(headers)]
        if len(fields) != len(headers):
            if scan:
                raise ScanInputError("SCAN_ROW", line_no, f"NOVA 第 {line_no} 行列数与表头不符。请核对分隔符和原始导出，不能跨缺口连线")
            skipped += 1
            continue
        row = [cell(value) for value in fields]
        if scan:
            for index in (potential, current, channel):
                if index is not None and not isinstance(row[index], (int, float)):
                    raise ScanInputError("SCAN_ROW", line_no, f"NOVA 第 {line_no} 行 {headers[index]} 缺少有效数值。"
                                     "请核对原始导出，不能补零或跨缺口连线", column=headers[index])
        rows.append(row)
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
        if yi is None:
            raise ValueError("NOVA 导出缺少电流或成对的阻抗列")
        technique = "voltammetry"
        if xi is None:
            xi = first("time")
            technique = "amperometric"
        if xi is None:
            raise ValueError("NOVA 导出缺少电位或时间列，无法确定横轴")
    count = len(rows)
    rows = [row for row in rows if isinstance(row[xi], (int, float)) and isinstance(row[yi], (int, float))]
    if len(rows) != count:
        warnings.append("跳过 %d 行横轴或纵轴无有效数值的数据" % (count - len(rows)))
    if not rows:
        raise ValueError("NOVA 导出没有有效数值行")
    columns = []
    for index, ((label, unit), quantity) in enumerate(zip(specs, quantities)):
        role = "x" if index == xi else "y" if index == yi else "aux"
        columns.append({"name": headers[index], "quantity": quantity, "unit": unit, "role": role})
    blocks = []
    scan_index = first("scan")
    if scan_index is not None and technique == "voltammetry":
        # A Scan ID may reset later. Coalescing non-adjacent runs reorders the file.
        seen = {}
        for scan_id, group in groupby(rows, key=lambda row: row[scan_index]):
            label = "Scan %s" % (int(scan_id) if isinstance(scan_id, float) and scan_id.is_integer() else scan_id)
            seen[scan_id] = seen.get(scan_id, 0) + 1
            if seen[scan_id] > 1:
                label += " (%d)" % seen[scan_id]
            blocks.append({"id": "scan_%d" % (len(blocks) + 1), "label": label,
                           "columns": columns, "rows": list(group)})
    if len(blocks) <= 1:
        label = {"eis": "EIS", "voltammetry": "Voltammetry", "amperometric": "Chronoamperometry"}[technique]
        blocks = [{"id": "data", "label": label, "columns": columns, "rows": rows}]
    acquisition = {"delimiter": {"\t": "tab", ";": "semicolon", ",": "comma"}[delimiter]}
    if technique == "voltammetry":
        reversal = any(_has_reversal(block["rows"], xi) for block in blocks)
        acquisition.update(technique_basis="potential_current_columns", potential_reversal=reversal)
        note = "同一扫描中记录到电位方向变化，但无法仅凭往返判断 CV。" if reversal else ""
        warnings.append(note + "表头未声明具体伏安方法，请核对采集记录后再标注 CV 或 LSV。")
    return make_dataset(FORMAT_ID, technique, name, raw, blocks,
                        instrument={"vendor": "Metrohm Autolab", "software": "NOVA"},
                        acquisition=acquisition, warnings=warnings)
