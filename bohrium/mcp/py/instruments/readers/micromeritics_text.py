"""Micromeritics MicroActive text reports and isotherm column exports.

Variant A (verified on a Gemini VII 2390 / MicroActive 3.00 report, UTF-16):
pages start with "Micromeritics Instrument Corp." + a key/value header; the
"Isotherm Tabular Report" section is a fixed-width table whose column names
span several header lines, followed by a dashed rule. Columns are assigned by
character position (nearest unit column), so blank cells stay blank.
Variant B (verified on two public exports): a plain column table whose header
uses MicroActive's labels "Relative Pressure (P/Po)" / "Quantity Adsorbed
(cm³/g STP)"; repeated column groups become separate isotherm blocks.
"""
import re

from ..dataset import make_dataset
from .common import cell, decode_text


FORMAT_ID = "micromeritics_text"
TECHNIQUE = "bet"
_SUFFIXES = (".txt", ".rep", ".csv", ".prn")


def _decoded_head(head_bytes, lower):
    if head_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        size = len(head_bytes) - len(head_bytes) % 2
        return head_bytes[:size].decode("utf-16", "ignore").lower()
    return lower


def _is_column_header(line):
    return "relative pressure (p/p" in line and "quantity adsorbed (" in line


def detect_candidate(name, head_bytes, suffix, lower):
    if suffix not in _SUFFIXES:
        return None
    text = _decoded_head(head_bytes, lower)
    if "micromeritics" in text and "isotherm tabular report" in text:
        return ("bet", 0.97, ["Micromeritics 报告页眉与 Isotherm Tabular Report", "扩展名 %s" % suffix])
    first = next((line for line in text.lstrip("\ufeff\xef\xbb\xbf").splitlines() if line.strip()), "")
    if _is_column_header(first):
        return ("bet", 0.85, ["MicroActive 列标题 Relative Pressure / Quantity Adsorbed",
                              "扩展名 %s" % suffix])
    return None


def _column_meta(name, unit):
    lower = name.lower()
    if "relative pressure" in lower:
        return "relative_pressure", "1", "x"
    if "quantity adsorbed" in lower:
        compact = unit.lower().replace(" ", "")
        quantity = "adsorbed_volume" if "cm" in compact and "stp" in compact else "adsorbed_amount"
        return quantity, unit, "y"
    if "absolute pressure" in lower:
        return "absolute_pressure", unit, "aux"
    if "saturation pressure" in lower:
        return "saturation_pressure", unit, "aux"
    if "elapsed time" in lower:
        return "elapsed_time", unit, "aux"
    return re.sub(r"[^a-z0-9]+", "_", lower).strip("_") or "column", unit, "aux"


def _number_unit(value):
    match = re.match(r"^([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*(.*)$", value.strip())
    if match:
        return {"value": float(match.group(1)), "unit": match.group(2).strip()}
    return value.strip()


_META_KEYS = {
    "sample": "sample", "operator": "operator", "submitter": "submitter", "file": "file",
    "started": "started", "completed": "completed", "report time": "report_time",
    "analysis adsorptive": "adsorbate", "equilibration time": "equilibration_time",
    "sat. pressure": "saturation_pressure", "sample mass": "sample_mass",
    "free space diff.": "free_space_difference", "free space type": "free_space_type",
    "sample density": "sample_density", "evac. rate": "evacuation_rate",
    "analysis bath temp.": "bath_temperature",
}
_PAIR = re.compile(r"([A-Z][A-Za-z.# ]*?):\s+(.*?)(?=\s{3,}[A-Z][A-Za-z.# ]*?:|\s*$)")


def _tokens(line):
    return [(m.group(0), (m.start() + m.end()) / 2.0) for m in re.finditer(r"\S+", line)]


def _nearest(centers, position):
    return min(range(len(centers)), key=lambda i: abs(centers[i] - position))


def _tabular_sections(lines):
    sections = []
    for index, line in enumerate(lines):
        if line.strip().lower() != "isotherm tabular report":
            continue
        rule = next((j for j in range(index + 1, min(index + 12, len(lines)))
                     if re.match(r"^\s*-{3,}\s*$", lines[j])), None)
        if rule is None:
            continue
        header_lines = [l for l in lines[index + 1:rule] if l.strip()]
        unit_line = next((l for l in reversed(header_lines) if "(" in l), None)
        if unit_line is None:
            continue
        units = _tokens(unit_line)
        centers = [c for _, c in units]
        words = [[] for _ in units]
        for line_ in header_lines:
            if line_ is unit_line:
                continue
            for word, center in _tokens(line_):
                words[_nearest(centers, center)].append(word)
        names = [" ".join(w) for w in words]
        unit_names = [u.strip("()") for u, _ in units]
        rows = []
        for line_ in lines[rule + 1:]:
            if not line_.strip():
                if rows:
                    break
                continue
            toks = _tokens(line_)
            if any(cell(t) is None or (isinstance(cell(t), str) and not re.match(r"^\d+:\d+$", t))
                   for t, _ in toks):
                break
            row = [None] * len(units)
            for tok, center in toks:
                slot = _nearest(centers, center)
                value = cell(tok)
                row[slot] = value if isinstance(value, (int, float)) else tok
            rows.append(row)
        sections.append((names, unit_names, rows))
    return sections


def _read_report(text, raw, name):
    lines = text.splitlines()
    sections = _tabular_sections(lines)
    if not sections:
        raise ValueError("Micromeritics 报告中未找到可解析的 Isotherm Tabular Report 表格")
    warnings = []
    names, unit_names, rows = sections[0]
    merged = 0
    for other in sections[1:]:
        if other[0] == names and other[1] == unit_names:
            rows.extend(other[2])
            merged += 1
        else:
            warnings.append("存在列结构不同的 Isotherm Tabular Report 段，仅读取第一段")
    if merged:
        warnings.append("合并了 %d 个同列结构的 Isotherm Tabular Report 续页" % merged)
    metas = [_column_meta(n, u) for n, u in zip(names, unit_names)]
    xi = next((i for i, m in enumerate(metas) if m[2] == "x"), None)
    yi = next((i for i, m in enumerate(metas) if m[2] == "y"), None)
    if xi is None or yi is None:
        raise ValueError("Isotherm Tabular Report 缺少 Relative Pressure 或 Quantity Adsorbed 列")
    acquisition = {}
    data_rows = []
    for row in rows:
        if isinstance(row[xi], (int, float)) and isinstance(row[yi], (int, float)):
            data_rows.append(row)
        elif all(v is None for i, v in enumerate(row) if metas[i][0] != "saturation_pressure"):
            sat = next((row[i] for i, m in enumerate(metas) if m[0] == "saturation_pressure"), None)
            if isinstance(sat, (int, float)) and "tabular_saturation_pressure" not in acquisition:
                unit = next(m[1] for m in metas if m[0] == "saturation_pressure")
                acquisition["tabular_saturation_pressure"] = {"value": sat, "unit": unit}
    if not data_rows:
        raise ValueError("Isotherm Tabular Report 没有有效数值行")
    columns = [{"name": "%s (%s)" % (n, u) if u else n, "quantity": m[0], "unit": m[1], "role": m[2]}
               for n, u, m in zip(names, unit_names, metas)]
    instrument = {"vendor": "Micromeritics"}
    corp = next((i for i, l in enumerate(lines) if l.strip() == "Micromeritics Instrument Corp."), None)
    if corp is not None:
        for line in lines[corp + 1:corp + 30]:
            if not line.strip():
                continue
            if ":" not in line and re.search(r"(Report|Plot)\s*$", line.strip()):
                break
            if ":" not in line and "Page" in line and "software" not in instrument:
                parts = [p for p in re.split(r"\s{3,}", line.strip()) if p and not p.startswith("Page")]
                if parts and parts[0].startswith("MicroActive") and len(parts) > 1:
                    instrument["software"], instrument["model"] = parts[0], parts[1]
                elif parts:
                    instrument["model"] = parts[0]
                continue
            for key, value in _PAIR.findall(line):
                slug = _META_KEYS.get(key.strip().lower())
                if slug and slug not in acquisition and value.strip():
                    acquisition[slug] = (_number_unit(value) if slug in (
                        "equilibration_time", "saturation_pressure", "sample_mass",
                        "free_space_difference", "sample_density", "evacuation_rate",
                        "bath_temperature") else value.strip())
    bet = re.search(r"(?m)^\s*BET Surface Area:\s+([-+\d.eE]+)\s*(?:±\s*[-+\d.eE]+\s*)?(\S+)", text)
    if bet:
        acquisition["reported_bet_surface_area"] = {"value": float(bet.group(1)), "unit": bet.group(2)}
    label = acquisition.get("sample") or "Isotherm"
    return make_dataset(FORMAT_ID, "bet", name, raw, [{
        "id": "isotherm", "label": label, "columns": columns, "rows": data_rows}],
        instrument=instrument, acquisition=acquisition, warnings=warnings)


def _read_columns(text, raw, name):
    lines = [l for l in text.splitlines()]
    start = next(i for i, l in enumerate(lines) if l.strip())
    header = lines[start]
    delimiter = "\t" if "\t" in header else ";" if ";" in header else ","
    headers = [h.strip() for h in header.split(delimiter)]
    while headers and not headers[-1]:
        headers.pop()
    specs = []
    for h in headers:
        match = re.match(r"^(.*?)\s*\(([^()]*)\)\s*$", h)
        label, unit = (match.group(1), match.group(2)) if match else (h, "")
        specs.append((label, unit, _column_meta(label, unit)))
    starts = [i for i, s in enumerate(specs) if s[2][2] == "x"]
    if not starts:
        raise ValueError("缺少 Relative Pressure 列")
    groups = [list(range(s, e)) for s, e in zip(starts, starts[1:] + [len(specs)])]
    parsed = []
    for line in lines[start + 1:]:
        if not line.strip(delimiter + " \r\n"):
            continue
        fields = line.split(delimiter)
        parsed.append([cell(f) for f in fields] + [None] * (len(headers) - len(fields)))
    blocks = []
    for number, group in enumerate(groups, start=1):
        xi = group[0]
        yi = next((i for i in group if specs[i][2][2] == "y"), None)
        if yi is None:
            raise ValueError("第 %d 组列缺少 Quantity Adsorbed" % number)
        rows = []
        for values in parsed:
            row = [values[i] for i in group]
            if isinstance(values[xi], (int, float)) and isinstance(values[yi], (int, float)):
                rows.append(row)
            elif any(v is not None for v in row):
                raise ValueError("第 %d 组列含非数值或缺失的压力/吸附量" % number)
        if rows:
            blocks.append({"id": "isotherm_%d" % number, "label": "Isotherm %d" % number, "rows": rows,
                           "columns": [{"name": headers[i], "quantity": specs[i][2][0],
                                        "unit": specs[i][2][1], "role": specs[i][2][2]} for i in group]})
    if not blocks:
        raise ValueError("Micromeritics 列表没有有效数值行")
    warnings = ["文件无仪器页眉；依据 MicroActive 列标题识别为 Micromeritics 导出"]
    if len(blocks) > 1:
        warnings.append("包含 %d 组等温线列；文件未标明各组是吸附还是脱附分支" % len(blocks))
    return make_dataset(FORMAT_ID, "bet", name, raw, blocks, instrument={"vendor": "Micromeritics"},
                        warnings=warnings)


def read(raw, name):
    text = decode_text(raw).lstrip("\ufeff")
    if "Micromeritics" in text and "Isotherm Tabular Report" in text:
        return _read_report(text, raw, name)
    first = next((l for l in text.splitlines() if l.strip()), "")
    if _is_column_header(first.lower()):
        return _read_columns(text, raw, name)
    raise ValueError("不是受支持的 Micromeritics 文本导出（需要报告页眉或 MicroActive 列标题）")
