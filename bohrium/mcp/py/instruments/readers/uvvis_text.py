"""UV-Vis text exports: Agilent Cary WinUV CSV and Shimadzu UVProbe text.

Cary WinUV "Save as CSV": line 1 = sample names (one per x/y pair), line 2 =
``Wavelength (nm),Abs,`` repeated per sample, then numbers; after a blank
line come per-sample method/parameter reports ("Collection Time:",
"Instrument   Cary 50", ...).
Shimadzu UVProbe "Data Print" text: line 1 = ``"<name> - RawData"``, line 2 =
``"Wavelength nm."`` and ``"Abs."`` separated by space, tab or comma.
Verified variants (public samples): Cary 50 / Cary 300 CSV with Abs; UVProbe
Abs with space and comma separators. %T/%R headers are mapped by name but have
not been checked on a real sample.
"""
import csv
import re

from ..dataset import make_dataset
from .common import cell, decode_text


FORMAT_ID = "uvvis_text"
TECHNIQUE = "uvvis"
_CARY_Y = {"abs": ("absorbance", ""), "%t": ("transmittance", "%"), "%r": ("reflectance", "%")}
_UVPROBE_Y = {"abs.": ("absorbance", ""), "%t": ("transmittance", "%"), "%r": ("reflectance", "%"),
              "r%": ("reflectance", "%"), "t%": ("transmittance", "%")}
_UNVERIFIED = ("transmittance", "reflectance")


def _lines(lower):
    return [line for line in lower.lstrip("\ufeff\xef\xbb\xbf").splitlines()]


def _cary_pairs(header):
    fields = [f.strip() for f in header.split(",")]
    while fields and not fields[-1]:
        fields.pop()
    if len(fields) < 2 or len(fields) % 2:
        return None
    pairs = []
    for i in range(0, len(fields), 2):
        if fields[i].lower() != "wavelength (nm)" or fields[i + 1].lower() not in _CARY_Y:
            return None
        pairs.append(fields[i + 1])
    return pairs


def _uvprobe_header(line):
    tokens = re.findall(r'"([^"]*)"', line)
    if len(tokens) == 2 and tokens[0].strip().lower() == "wavelength nm." \
            and tokens[1].strip().lower() in _UVPROBE_Y:
        return tokens[1].strip()
    return None


def detect_candidate(name, head_bytes, suffix, lower):
    if suffix not in (".csv", ".txt"):
        return None
    lines = _lines(lower)
    if len(lines) < 3:
        return None
    if suffix == ".csv" and _cary_pairs(lines[1]) and lines[0].count(",") >= lines[1].rstrip(", ").count(","):
        reasons = ["Cary WinUV 双行表头（样品名 / Wavelength (nm),Abs）", "扩展名 .csv"]
        confidence = 0.9
        if "scan software version" in lower or "collection time:" in lower:
            confidence = 0.97
            reasons.append("含 Cary 方法报告（Collection Time / Scan Software Version）")
        return ("uvvis", confidence, reasons)
    if lines[0].startswith('"') and "rawdata" in lines[0] and _uvprobe_header(lines[1]):
        return ("uvvis", 0.97, ["UVProbe RawData 标题与 \"Wavelength nm.\" 列标题", "扩展名 %s" % suffix])
    return None


def _cary(text, raw, name):
    lines = text.splitlines()
    names = next(csv.reader([lines[0]]))
    pairs = _cary_pairs(lines[1])
    if not pairs:
        raise ValueError("Cary CSV 第二行不是 Wavelength (nm)/Abs 列标题")
    blocks_rows = [[] for _ in pairs]
    end = len(lines)
    for index, line in enumerate(lines[2:], start=2):
        if not line.strip():
            end = index
            break
        fields = next(csv.reader([line]))
        for k in range(len(pairs)):
            pair = fields[2 * k:2 * k + 2]
            if len(pair) < 2 or not pair[0].strip():
                continue
            x, y = cell(pair[0]), cell(pair[1])
            if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
                raise ValueError("Cary CSV 第 %d 行含非数值数据" % (index + 1))
            blocks_rows[k].append([x, y])
    warnings = []
    blocks = []
    for k, ylabel in enumerate(pairs):
        quantity, unit = _CARY_Y[ylabel.lower()]
        if quantity in _UNVERIFIED:
            warnings.append("%s 模式按列名映射，尚未用真实样本核对" % ylabel)
        label = names[2 * k].strip() if 2 * k < len(names) and names[2 * k].strip() else "Sample %d" % (k + 1)
        if not blocks_rows[k]:
            continue
        blocks.append({"id": "sample_%d" % (k + 1), "label": label, "columns": [
            {"name": "Wavelength (nm)", "quantity": "wavelength", "unit": "nm", "role": "x"},
            {"name": ylabel, "quantity": quantity, "unit": unit, "role": "y"}],
            "rows": blocks_rows[k]})
    if not blocks:
        raise ValueError("Cary CSV 没有有效数据")
    acquisition = {}
    instrument = {"vendor": "Agilent"}
    for line in lines[end:]:
        stripped = line.strip()
        match = re.match(r"^(Collection Time|Scan Software Version)\s*:\s*(.+)$", stripped)
        if match:
            key = re.sub(r"\W+", "_", match.group(1).lower())
            acquisition.setdefault(key, match.group(2).strip())
            continue
        match = re.match(r"^(Instrument|Instrument Version|Start \(nm\)|Stop \(nm\)|X Mode|Y Mode|"
                         r"UV-Vis Scan Rate \(nm/min\)|UV-Vis Data Interval \(nm\)|UV-Vis Ave\. Time \(sec\)|"
                         r"UV-Vis SBW \(nm\)|Beam Mode|Baseline Correction)\s{2,}(\S.*)$", stripped)
        if match:
            key = match.group(1)
            if key == "Instrument":
                instrument.setdefault("model", match.group(2).strip())
                continue
            unit_match = re.search(r"\(([^)]*)\)$", key)
            slug = re.sub(r"\W+", "_", re.sub(r"\s*\([^)]*\)$", "", key).lower()).strip("_")
            value = match.group(2).strip() if slug == "instrument_version" else cell(match.group(2))
            if slug in acquisition:
                continue
            acquisition[slug] = ({"value": value, "unit": unit_match.group(1) if unit_match else ""}
                                 if isinstance(value, (int, float)) else match.group(2).strip())
    if len(blocks) > 1:
        warnings.append("方法报告字段取自第一个样品；多样品文件请核对各样品参数")
    return make_dataset(FORMAT_ID, "uvvis", name, raw, blocks, instrument=instrument,
                        acquisition=acquisition, warnings=warnings)


def _uvprobe(text, raw, name):
    lines = text.splitlines()
    ylabel = _uvprobe_header(lines[1])
    if not ylabel:
        raise ValueError("UVProbe 第二行不是 \"Wavelength nm.\" 列标题")
    rows = []
    for index, line in enumerate(lines[2:], start=3):
        if not line.strip():
            continue
        fields = [f for f in re.split(r"[\s,;]+", line.strip()) if f]
        values = [cell(f) for f in fields]
        if len(values) != 2 or not all(isinstance(v, (int, float)) for v in values):
            raise ValueError("UVProbe 第 %d 行不是两列数值" % index)
        rows.append(values)
    if not rows:
        raise ValueError("UVProbe 文件没有数据行")
    quantity, unit = _UVPROBE_Y[ylabel.lower()]
    warnings = ["%s 模式按列名映射，尚未用真实样本核对" % ylabel] if quantity in _UNVERIFIED else []
    title = lines[0].strip().strip('"')
    sample = re.sub(r"\s*-\s*RawData\s*$", "", title, flags=re.I)
    return make_dataset(FORMAT_ID, "uvvis", name, raw, [{
        "id": "spectrum", "label": sample or "UV-Vis", "columns": [
            {"name": "Wavelength (nm)", "quantity": "wavelength", "unit": "nm", "role": "x"},
            {"name": ylabel, "quantity": quantity, "unit": unit, "role": "y"}],
        "rows": rows}], instrument={"vendor": "Shimadzu", "software": "UVProbe"},
        acquisition={"title": title}, warnings=warnings)


def read(raw, name):
    text = decode_text(raw).lstrip("\ufeff")
    lines = text.splitlines()
    if len(lines) < 3:
        raise ValueError("UV-Vis 文本过短")
    if _cary_pairs(lines[1].lower()):
        return _cary(text, raw, name)
    if lines[0].strip().startswith('"') and _uvprobe_header(lines[1]):
        return _uvprobe(text, raw, name)
    raise ValueError("不是受支持的 UV-Vis 文本导出（需要 Cary WinUV CSV 或 UVProbe RawData 表头）")
