"""Read two-column spectra without importing layout, statistics or SVG code."""

import math
import re


MAX_TXT_BYTES = 20 * 1024**2
_LABEL = re.compile(
    r"shift|wavenumber|intensity|wavelength|波长|波数|强度|cm[-⁻^]|^x[\s,;]+y$", re.I
)


def _lines(raw):
    if len(raw) > MAX_TXT_BYTES or b"\0" in raw:
        raise ValueError("TXT 须为 20 MiB 以内的 UTF-8 双列文本")
    if b"\xef\xbf\xbd" in raw:
        raise ValueError("存在无法识别的替换字符，请核对原文件编码")
    try:
        return raw.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError:
        raise ValueError("TXT 无法按 UTF-8 读取，请核对编码并另存为 UTF-8") from None


def _fields(body):
    # Spaces separate values; a delimited empty cell is missing data, even at an edge.
    if re.search(r"[,;\t]", body):
        return [f.strip() for f in re.split(r"[,;\t]", body)]
    return body.split()


def _numeric(field):
    try:
        float(field)
        return True
    except ValueError:
        return False


def _comment(line):
    stripped = line.lstrip()
    if not stripped.startswith(";"):
        return stripped.startswith(("#", "//"))
    # A leading semicolon may instead be an empty first cell. Never discard
    # ";123", ";;123" or ";1000;123" as instrument metadata.
    tail = stripped.partition("#")[0].lstrip(";,\t ")
    first = re.split(r"[,;\t]", tail, maxsplit=1)[0].split()
    return not first or not all(map(_numeric, first))


def spectrum(raw):
    """One strict reader for the MCP, the two-panel workflow and the workbench."""
    return _spectrum(_lines(raw))


def _spectrum(lines):
    headers, rows = [], []
    columns = ["shift", "intensity"]
    has_label = False
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        if _comment(line):
            headers.append(line.strip())
            continue
        body = line.partition("#")[0]
        fields = _fields(body)
        try:
            values = [float(f) for f in fields]
        except ValueError:
            # A measurement with a damaged cell, e.g. "1000,Intensity", cannot
            # be discarded as a header. Space-separated labels can contain units.
            if (not rows and not has_label and _LABEL.search(body.strip()) and
                    len(fields) >= 2 and all(fields) and not any(map(_numeric, fields)) and
                    (len(fields) == 2 or not re.search(r"[,;\t]", body))):
                has_label = True
                headers.append(line)
                if len(fields) == 2:
                    if fields[0] == fields[1]:
                        raise ValueError(f"TXT 第 {i} 行列名重复")
                    columns = fields
                continue
            raise ValueError(f"TXT 第 {i} 行不是双列数值，请用 # 标明采集信息") from None
        if len(values) != 2 or not all(map(math.isfinite, values)):
            raise ValueError(f"TXT 第 {i} 行须恰有两个有限数值")
        rows.append(values)
    if len(rows) < 2:
        raise ValueError("TXT 至少需要两个实测点")
    return {"columns": columns, "rows": rows}, headers


def workbench_txt(raw):
    """Choose a table *before* parsing. Never retry a broken spectrum as CSV."""
    lines = _lines(raw)
    headers = []
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        if _comment(line):
            headers.append(line.strip())
            continue
        body = line.partition("#")[0]
        fields = _fields(body)
        if re.search(r"[,;\t]", body) and all(fields):
            numbers = sum(map(_numeric, fields))
            # Keep conventional delimited tables and their locale/column controls.
            # A numeric first row must remain data, even in a multi-column table.
            if len(fields) > 2 or (not numbers and not _LABEL.search(body.strip())):
                return {"kind": "table", "header": not numbers, "skip_lines": i,
                        "headers": headers}
        break
    data, headers = _spectrum(lines)
    return {"kind": "spectrum", "data": data, "headers": headers}
