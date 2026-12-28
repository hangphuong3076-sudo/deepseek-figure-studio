"""Raw data files + one panel template -> one finished figure.

Deterministic only: columns, units and series come from the file. What the file does not say is reported,
never filled in, and columns that are not drawn are listed.
"""
import copy
import csv
import math
from pathlib import Path
import re
from statistics import fmean, median, stdev
import xml.etree.ElementTree as ET

EXCEL = {".xlsx", ".xlsm", ".xls"}
MAX_TEXT = 32 * 1024 ** 2
PALETTE = ["#1565A0", "#CA501A", "#008369", "#685C81", "#A53667", "#8D6419", "#3A7D9C", "#B23A3A"]
GRADIENT = ["#440154", "#3B528B", "#21918C", "#5EC962", "#D8B400"]
MARKERS = ["circle", "square", "triangle", "diamond"]
VARIANTS = {"journal": "标准期刊版", "compare": "双栏对比版", "stack": "叠放瀑布版", "annotated": "精修标注版",
            "bars": "柱状图 ± 误差", "box": "箱线图 + 数据点"}
UNKNOWN = "unit not given"
LONG = 10_000                             # points in one curve; beyond it only what can be seen is drawn
COLUMN = 25.4 / 600                       # mm, an eighth of the line width
LEGEND_PT = 6.5
ROW = LEGEND_PT * 1.5 * 25.4 / 72        # height of one legend row in mm, as the kernel sets it


class Technique:
    def __init__(self, key, name, x, x_label, y, words, *, own="$^", alias="$^", unit="$^", reverse=False, spectrum=False, decimals=2, order="x",
                 points=False, equal=False, breaks=False):
        self.key, self.name, self.x_label, self.words = key, name, x_label, words
        # `own`: too vague outside the technique's own kind. `alias`: other names that instrument files use for this axis.
        self.sure, self.x, self.y = re.compile(x, re.I), re.compile(f"{x}|{own}", re.I), re.compile(y, re.I)
        self.axis, self.unit = re.compile(f"{x}|{own}|{alias}", re.I), re.compile(unit)      # `unit`: recorders also log charge, control, ...
        self.reverse, self.spectrum, self.decimals = reverse, spectrum, decimals
        self.order, self.points, self.equal, self.breaks = order, points, equal, breaks


# The order inside a kind is the order of recognition. `spectrum`: the height is in arbitrary units.
T = {t.key: t for t in (
    Technique("raman", "拉曼", r"raman|拉曼", "Raman shift (cm⁻¹)", r"intens|count|强度|计数", "Intensity",
              alias=r"wave\s*number|波数|shift|位移", spectrum=True, decimals=0),
    Technique("ftir", "红外", r"wave\s*number|波数|ft-?ir", "Wavenumber (cm⁻¹)", r"transm|absorb|透[过射]|吸光|%\s*T\b|反射",
              "Intensity", own=r"^cm\s*[-⁻^]+\s*[1¹]$", reverse=True, spectrum=True, decimals=0),
    Technique("uvvis", "UV-Vis / PL", r"wave\s*length|波长|^λ", "Wavelength (nm)",
              r"absorb|intens|吸光|强度|emission|发射|count", "Intensity", own=r"^nm$", spectrum=True, decimals=0),
    Technique("nmr", "NMR", r"chemical\s*shift|化学位移|^δ", "Chemical shift (ppm)", r"intens|强度", "Intensity", own="ppm",
              reverse=True, spectrum=True),
    Technique("xrd", "XRD", r"2\s*[-_]?\s*(?:θ|theta)|two\s*theta|衍射角", "2θ (°)", r"intens|count|cps|强度|计数",
              "Intensity", spectrum=True),
    Technique("xps", "XPS", r"binding|结合能|^b\.?e\.?\b", "Binding energy (eV)", r"intens|count|cps|强度|计数", "Intensity",
              reverse=True, spectrum=True, decimals=1),
    Technique("eis", "EIS", r"^z\s*['′’](?!['′’\"])|z_?\s*re|re\s*\(\s*z|real|实部", "Z′ (Ω)",
              r"z\s*(?:''|\"|″|’’|′′)|z_?\s*im|im\s*\(\s*z|imag|虚部", "−Z″", order="input", points=True, equal=True),
    Technique("gcd", "充放电", r"capacity|容量", "Specific capacity (mAh g⁻¹)", r"voltage|potential|电压|电位", "Voltage",
              unit=r"m?V|[mµμn]?A(?:\s*[/ ·.]?\s*(?:cm|g|m).*)?", order="input", breaks=True),
    Technique("cycling", "循环 / 倍率", r"cycle|循环|圈", "Cycle number", r"capacity|容量|retention|保持率|efficien|效率",
              "Specific capacity", points=True),
    Technique("cv", "循环伏安", r"potential|voltage|电位|电势|电压", "Potential (V)", r"current|电流|^[ij]\b", "Current",
              own=r"^e\b", order="input"),
    Technique("lsv", "极化曲线", r"potential|voltage|电位|电势|电压", "Potential (V)", r"current|电流|^[ij]\b", "Current",
              own=r"^e\b", order="input"),
    Technique("bet", "吸脱附等温线", r"p\s*/\s*p\s*[0o₀]|relative\s*pressure|相对压力", "Relative pressure P/P₀",
              r"adsor|volume|quantity|uptake|吸附", "Quantity adsorbed", order="input", points=True),
    Technique("dsc", "DSC", r"temp|温度", "Temperature (°C)", r"heat\s*flow|热流|dsc", "Heat flow", own=r"^t\b",
              order="input", decimals=1),
    Technique("tga", "TGA", r"temp|温度", "Temperature (°C)", r"weight|mass|\btg|失重|质量|重量", "Mass", own=r"^t\b",
              order="input", decimals=0),
    Technique("ms", "质谱", r"m\s*/\s*z|质荷比", "m/z", r"intens|abund|强度|丰度", "Intensity", spectrum=True, decimals=0, breaks=True),
    Technique("chrom", "色谱", r"retention|保留时间|^rt\b", "Retention time (min)", r"intens|count|tic|abund|signal|强度|信号|离子",
              "Intensity", own=r"time|时间|^min$", spectrum=True),
)}
KINDS = {
    "general": ("通用图表", ()),
    "electrochem": ("电化学", ("eis", "gcd", "cycling", "cv", "lsv")),
    "spectrum": ("光谱", ("raman", "ftir", "uvvis", "nmr")),
    "diffraction": ("衍射", ("xrd",)),
    "surface": ("表面分析", ("xps",)),
    "thermal": ("吸附 / 热分析", ("bet", "dsc", "tga")),
    "chromatography": ("质谱 / 色谱", ("ms", "chrom")),
}
READER_TECHNIQUE = {**{k: k for k in ("xps", "raman", "xrd", "ftir", "bet", "uvvis", "cv", "lsv", "eis", "gcd", "tga", "dsc", "ms")},
                    "voltammetry": "lsv", "battery_cycle": "gcd", "gcms": "chrom"}
# What a y heading measures. The first match counts; the rest of the heading names the sample.
QUANTITY = [(re.compile(p, re.I), words) for p, words in (
    (r"transmittance|transmission|\btrans\b|透[过射]率?|%\s*T\b", "Transmittance"), (r"absorbance|absorption|\babs\b|吸光度?|吸收", "Absorbance"),
    (r"current\s*density|电流密度|^j\b", "Current density"), (r"current|电流|^i\b", "Current"),
    (r"coulombic\s*efficiency|\bCE\b|efficiency|库[仑伦]效率|效率", "Coulombic efficiency"),
    (r"(?:capacity\s*)?retention|(?:容量)?保持率", "Capacity retention"), (r"specific\s*capacity|capacity|比?容量", "Specific capacity"),
    (r"deriv\w*\.?\s*(?:weight|mass)?|\bdtg\b|微分失?重?", "Derivative mass"),
    (r"weight(?:\s*loss)?|mass(?:\s*loss)?|\btga?\b|失重|质量|重量", "Mass"), (r"heat\s*flow|热流|\bdsc\b", "Heat flow"),
    (r"voltage|电压", "Voltage"), (r"potential|电位|电势", "Potential"),
    (r"(?:quantity|volume|amount)?\s*adsorbed(?:\s*(?:volume|quantity|amount))?|adsorption|uptake|吸附量|吸附体积", "Quantity adsorbed"),
    (r"z\s*(?:''|\"|″|’’|′′)|z_?\s*im\w*|im\s*\(\s*z\s*\)|imag\w*|虚部", "−Z″"),
    (r"intensity|\bintens\b|\braw\s*counts?|counts?|\bcps\b|强度|计数|丰度|abundance|signal|信号|\btic\b", "Intensity"),
)]
OPTIONS = {
    "Current": ["Current density (mA cm⁻²)", "Current (mA)", "Current (A)"],
    "Current density": ["Current density (mA cm⁻²)", "Current density (A g⁻¹)"],
    "Quantity adsorbed": ["Quantity adsorbed (cm³ g⁻¹ STP)", "Quantity adsorbed (mmol g⁻¹)"],
    "Mass": ["Mass (%)", "Mass (mg)"], "Heat flow": ["Heat flow (mW mg⁻¹)", "Heat flow (W g⁻¹)", "Heat flow (mW)"],
    "Specific capacity": ["Specific capacity (mAh g⁻¹)", "Capacity (mAh)"], "−Z″": ["−Z″ (Ω)", "−Z″ (Ω cm²)"], "Voltage": ["Voltage (V)"],
}
# Columns that accompany a measurement. Next to a recognised y column they are not samples.
REPLICATE_ID = re.compile(r"(?:rep(?:licate)?(?:[\s_.-]*(?:id|index|number|no\.?|#))?|重复(?:号|编号|序号|测量编号)?)", re.I)
COMPANION = re.compile(r"index|序号|^no\.?$|time|时间|freq|频率|temp|温度|cycle|循环|圈|step|工步|phase|相位|\|z\||modul|模|scan|pressure|压力|humid|湿度", re.I)
# What the experiment sets: it comes back in every group of a long table and is never the height of a bar.
FACTOR = re.compile(r"^x$|横坐标|横轴|time|时间|时长|\b(?:day|hour|min|minute|week|month|year)s?\b|天数|小时|分钟|dose|剂量|用量|conc|浓度|cycle|循环|圈|\bph\b", re.I)
CYCLE = re.compile(r"(?<!half )(?<!half_)cycle|循环|圈|^scan(?:\s*(?:no\.?|number|index))?$", re.I)
ERROR_NAME = re.compile(r"(?:^|[\s_\-(（.])(?:(?P<sd>sd|s\.d\.?|std\w*|标准差)|(?P<sem>sem|(?-i:SE)|s\.e\.m?\.?|标准误)|err(?:or)?|误差|±)(?:$|[\s_)）.\d])", re.I)
UNIT_NAME = re.compile(r"^(?P<name>.*?)\s*[(（\[](?P<unit>[^()（）\[\]]+)[)）\]]\s*$")
# "E/V" and "Current/mA" carry a unit, "Pt/C" is a sample: only a known quantity may stand before the slash.
SLASH_UNIT = re.compile(
    r"^(?P<name>[EIUJjiTtQqVλδν]|E\w{1,3}|<I>|freq|2?\s?θ|[-−]?(?:Re|Im|Phase)\(Z\)|\|Z\||[-−]?Z\S{0,4}|.*(?:potential|current|voltage|density|temperature|time|length|number|shift|"
    r"intensity|capacity|pressure|volume|energy|angle|theta|power|flow|mass|weight|absorbance|concentration|"
    r"电位|电流|电压|电势|密度|温度|时间|波长|波数|位移|强度|容量|压力|质量|体积|能量|浓度|角))\s*/\s*(?P<unit>[^/\s][^()]{0,18})$", re.I)
UNIT_CELL = re.compile(
    r"^[(\[]?(?:[mμuµnkMG]?[AVWΩFgKJCsLh]|°C?|℃|%|nm|μm|um|mm|cm\S*|eV|min|ohm|deg|a\.?u\.?|counts?|cps|ppm|[mk]?A\s?[·/ ]?cm\S*|"
    r"cm[³3]\S*.*|mmol\S*.*|mAh\S*)[)\]]?$", re.I)
CJK = re.compile(r"[\u3400-\u9fff]")


# What people put in first although no table can be read from it, and what to do instead.
PICTURE = "这是图片，里面没有可以读取的数据。想照着它的样式画，请放到「参考截图」。"
WRONG = {
    ".opj": "这是 Origin 工程，只有 Origin 能打开。请在 Origin 里选中数据表，用「文件 → 导出 → ASCII」存成 CSV 或 TXT，再放进来。",
    ".pzfx": "这是 Prism 工程，只有 Prism 能打开。请在 Prism 里选中数据表，用「File → Export」存成 CSV 或 TXT，再放进来。",
    ".docx": "这是 Word 文档。请把里面的数据表复制到 Excel，另存为 .xlsx 或 .csv，再放进来。",
    ".pptx": "这是 PowerPoint 文件。请找到画图用的原始数据表，再放进来。",
    ".pdf": "这是 PDF，读不出图里的数据。请找到原始数据文件；如果是想照着它的样式画，请截图后放到「参考截图」。",
    ".zip": "这是压缩包。请先解压，再把里面的数据文件放进来。",
    **dict.fromkeys((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"), PICTURE),
}
WRONG.update({new: WRONG[old] for new, old in ((".opju", ".opj"), (".pzf", ".pzfx"), (".prism", ".pzfx"), (".doc", ".docx"), (".wps", ".docx"),
                                               (".ppt", ".pptx"), (".rar", ".zip"), (".7z", ".zip"))})


def fail(message):
    raise ValueError(message)


# ---------------------------------------------------------------- reading

def _decode(raw):
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    if b"\0" in raw[:8192]:
        fail("这不是文本表格，也不是已支持的仪器格式。请用仪器软件将数据导出为带列名和单位的 CSV 或 Excel 表格，再放进来。")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            pass
    fail("无法识别文本编码，请另存为 UTF-8 后重试。")


def _number(cell, comma=False):
    if isinstance(cell, bool) or cell is None:
        return None
    if not isinstance(cell, (int, float)):
        text = str(cell).strip().replace("−", "-")
        if comma:
            text = text.replace(".", "").replace(",", ".") if "," in text else text
        elif re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+\.\d+", text):
            text = text.replace(",", "")
        try:
            cell = float(text)
        except ValueError:
            return None
    return float(cell) if math.isfinite(cell) else None


def _split(line, sep):
    if sep is None:
        return line.split()
    if sep == ",":
        return [c.strip() for c in next(csv.reader([line]), [])]
    return [c.strip().strip('"') for c in line.split(sep)]


def _numbers(lines, sep, width):
    """The lines as rows of floats, or None if a single cell is anything else. Same values as float()."""
    import numpy as np
    try:
        block = np.loadtxt(lines, delimiter=sep, comments=None, ndmin=2)
    except ValueError:
        return None
    return block.tolist() if block.shape[1] == width and np.isfinite(block).all() else None


def read_text(raw):
    """Columns, rows and the free text above the table. Handles preambles, unit rows, GBK and decimal commas."""
    if len(raw) > MAX_TEXT:
        fail("文本文件超过 32 MiB。")
    text = _decode(raw).replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    filled = sum(map(bool, lines))
    best = block = None
    for sep in ("\t", ";", ",", None):
        if sep and sep not in text:
            continue
        sample = lines[:400]
        comma = sep != "," and sum(bool(re.search(r"(?<![\d,])[+-]?\d+,\d+(?![\d,])", line)) for line in sample) \
            > sum(bool(re.search(r"\d\.\d", line)) for line in sample)
        run = start = 0
        width = None
        for i, line in enumerate(lines):
            if run == 200 and not comma and len(lines) - i > 2000:     # a long recording: numbers down to its last line?
                rest = _numbers(lines[i:], sep, width)
                if rest is not None:
                    if best is None or run + len(rest) > best[0]:
                        best, block = (run + len(rest), start, i - 1, sep, comma, width), rest
                    break
            if not line.strip() or line.lstrip()[0] in "#%":
                continue                                               # a blank line or a comment does not end the table
            cells = _split(line, sep)
            good = len(cells) >= 2 and any(_number(c, comma) is not None for c in cells)
            if good and width and (len(cells) == width or sep and len(cells) < width):
                run += 1
            else:
                width, run, start = (len(cells), 1, i) if good else (None, 0, i)
            if run and (best is None or run > best[0]):
                best, block = (run, start, i, sep, comma, width), None
        # A delimiter that explains most of the file is never replaced by splitting at blanks.
        if best and best[3] == sep and sep is not None and best[0] >= max(2, 0.6 * filled):
            break
    if best is None or best[0] < 2:
        fail("文件里只有一列数字。画图至少要两列：一列横轴（如波数、电位、时间），其余每列一个样品。" if sum(_number(line) is not None for line in lines) > 1
             else "没有找到数据表。文件里要有两列以上的数字，第一行可以是列名。")
    _, first, last, sep, comma, width = best
    table = [_split(line, sep) for line in lines[first:last + 1] if line.strip() and line.lstrip()[0] not in "#%"]
    table = [row + [""] * (width - len(row)) for row in table]
    head = []
    # A row of names above numbers, even if some names are numbers themselves (0.1, 0.2 mM ...).
    while len(table) > 2 and any(c and _number(c, comma) is None and (block is not None or _number(b, comma) is not None)
                                 for c, b in zip(table[0], table[-1])):
        head.append(table.pop(0))
        first += 1
    above = first - len(head) - 1
    while above >= 0 and len(head) < 3 and not lines[above].strip():
        above -= 1
    while above >= 0 and len(head) < 3:
        cells = _split(lines[above].lstrip("#% "), sep)
        if len(cells) != width:                                        # "#Wave\t\t#Intensity"
            cells = [c.lstrip("#").strip() for c in cells if c.strip("# ")]
        if len(cells) != width or any(_number(c, comma) is not None for c in cells):
            break
        head.insert(0, cells)
        above -= 1
    names, comments = head[0] if head else [""] * width, []
    if len(head) > 1:
        units = head[1]
        if sum(bool(UNIT_CELL.match(c)) for c in units) >= max(1, sum(bool(c) for c in units) / 2):
            names = [n if not u or UNIT_NAME.match(n) else f"{n} ({u.strip('()[]')})" for n, u in zip(names, units)]
            comments = head[2] if len(head) > 2 else []
        else:
            comments = units
    commas = [c for row in table[:400] for c in row if re.fullmatch(r"[+-]?\d+,\d+", c)] if sep != "," else []
    if commas and all(re.fullmatch(r"[+-]?[1-9]\d{0,2},\d{3}", c) for c in commas):
        fail(f"数字写法有歧义：{commas[0]} 可能是 {commas[0].replace(',', '')}，也可能是 {commas[0].replace(',', '.')}。"
             "请在完整工作台里导入并选择数字写法。")
    rows = [[c or None if v is None else v for c, v in ((c, _number(c, comma)) for c in row)] for row in table]
    after = [] if block is not None else lines[last + 1:]
    rows += [] if block is None else block
    other = sum(len(cells) == width and all(_number(c, comma) is not None for c in cells)
                for cells in (_split(line, sep) for line in after + lines[:max(0, first - len(head))] if line.strip()))
    notes = [f"文件里不止一张表，这里只画了最长的一张（{len(rows)} 行），另有 {other} 行数值没有画。"] if other > 2 else []
    return names, rows, comments, "\n".join(lines[:max(0, first)])[:4000], notes


class Table:
    """One block of the source. Instrument files declare the unit and the role of each column."""

    def __init__(self, label, names, rows, units=None, roles=None, comments=None):
        self.label, self.names, self.rows = label, [str(n or "").strip() for n in names], rows
        self.units, self.roles, self.comments = units or [None] * len(names), roles, comments or []

    def column(self, j):
        return [row[j] if j < len(row) else None for row in self.rows]


class Source:
    """Where the numbers come from. Hashing every value takes longer than drawing them, so it waits for the export."""

    def __init__(self, make, instrument=False):
        self.make, self.instrument, self.known = make, instrument, None

    @property
    def info(self):
        self.known = self.known or self.make()
        return self.known


def read(api, path, sheet=None):
    """-> tables, technique key or None, Source, header text, notes, (names of the sheets or data sets, the one that is drawn)"""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in WRONG:
        fail(WRONG[suffix])
    instruments = api._optional_module("instruments", "仪器读取模块不可用")
    candidate = None if suffix in (".tsv", ".json") else next(iter(instruments.detect_path(str(path))), None)
    if candidate and (candidate.get("supported") or suffix not in EXCEL | {".csv", ".txt"}):
        try:
            dataset = instruments.read(str(path), path.name)
        except ValueError as error:
            if suffix not in EXCEL | {".csv", ".txt"}:
                raise
            try:
                result = _read_table(api, path, sheet)
            except (ValueError, OSError, csv.Error, getattr(api, "ToolError", ValueError)):
                raise error from None
            tables, _, _, _, notes, _ = result
            if not any(t.rows and len(t.names) >= 2 for t in tables):
                raise
            notes.append(f"「{path.name}」按仪器格式读取失败，已改按普通表格读取。请核对列名和单位。")
            return result

        def source():
            try:
                info = api._parse_data_source_with_info({"inline": instruments.to_table(dataset)})[1]
            except ValueError:            # blocks with different columns have no common long table
                info = dict(dataset["source"], **{k: dataset[k] for k in ("format_id", "technique", "instrument", "acquisition", "warnings")})
            return dict(info, kind="instrument", locator=str(path.resolve()))
        tables = [Table(b["label"], [c["name"] for c in b["columns"]], b["rows"],
                        [_known(c["unit"]) for c in b["columns"]], [c["role"] for c in b["columns"]])
                  for b in dataset["blocks"]]
        technique = READER_TECHNIQUE.get(dataset["technique"])
        notes = [str(w) for w in dataset["warnings"]]
        if technique == "xps":
            notes += _binding_energy(tables, dataset)
        tables, names, shown = _one_figure(tables, sheet)
        if len(names) > 1:
            notes.append(f"文件里有 {len(names)} 组不同的数据，这次画的是「{shown}」。")
        if technique == "ms" and "x" in tables[0].roles and T["chrom"].x.search(tables[0].names[tables[0].roles.index("x")]):
            technique = "chrom"
        return tables, technique, Source(source, True), "", notes, (names, shown)
    return _read_table(api, path, sheet)


def _read_table(api, path, sheet):
    suffix = path.suffix.lower()
    if suffix in EXCEL:
        book = api._open_spreadsheet_source(path=str(path), sheet=sheet)
        sheets = [s["name"] if isinstance(s, dict) else s for s in book["sheets"]]
        if sheet is None and not _usable(book["data"]):
            for name in sheets:
                other = api._open_spreadsheet_source(path=str(path), sheet=name)
                if _usable(other["data"]):
                    book = other
                    break
        notes = [f"工作簿有 {len(sheets)} 个工作表，这次画的是「{book['sheet_name']}」。"] if len(sheets) > 1 else []
        notes += [n["message"] for n in book.get("notices", []) if n.get("code") in ("formula_cache_missing", "duplicate_headers")]
        return [_upright(Table(path.stem, book["data"]["columns"], book["data"]["rows"]), notes)], None, \
            Source(lambda: api._workbook_source_info(book, str(path))), "", notes, (sheets, book["sheet_name"])
    raw = path.read_bytes()
    if suffix == ".json":
        data, info = api._parse_data_source_with_info({"path": str(path)})
        notes = []
        return [_upright(Table(path.stem, data["columns"], data["rows"]), notes)], None, Source(lambda: info), "", notes, ([], None)
    names, rows, comments, preamble, notes = read_text(raw)
    data = dict(columns=[n or f"col{i}" for i, n in enumerate(names, 1)], rows=rows)
    return [_upright(Table(path.stem, names, rows, comments=comments), notes)], None, \
        Source(lambda: api._text_source_info(data, "csv", raw, path=str(path))), preamble, notes, ([], None)


def _one_figure(tables, wanted):
    """Data sets with other axes are other figures: a spectrum and its interferogram, one scan and the total ion current.
    -> tables of one figure, names of all, name of this one"""
    def axis(table, role):
        j = table.roles.index(role) if role in table.roles else None
        return (None, None, None) if j is None else (*_parts(table.names[j], table.units[j]), describe(table.names[j], table.units[j])[0])
    plain, found = axis(tables[0], "y")[2] is None, {}                 # without a known quantity the names tell nothing apart
    for table in tables:
        (x, unit, _), (y, _, words) = axis(table, "x"), axis(table, "y")
        found.setdefault((x, pretty(unit or ""), words or (None if plain else y)), []).append(table)
    groups = {}
    for group in found.values():
        name = group[0].label + (" 等" if len(group) > 1 else "")
        groups[name if name not in groups else f"{name} ({len(groups) + 1})"] = group
    first, usual = next(iter(groups)), None
    if T["ms"].x.search(str(axis(groups[first][0], "x")[0])):          # the chromatogram of a run says more than its first scan
        usual = next((n for n, g in groups.items() if T["chrom"].x.search(str(axis(g[0], "x")[0])) and len(g[0].rows) >= 10), None)
    shown = wanted if wanted in groups else usual or first
    return groups[shown], list(groups) if len(groups) > 1 else [], shown


def _numbered(names):
    """1, 2, 3 or rep1, rep2, rep3: repeats of one measurement."""
    found = [re.fullmatch(r"(?:rep(?:licate|eat)?|run|trial|n|no\.?|#|重复|平行样?|测[定量])?\s*[_.\-]?\s*(\d+)", name.strip(), re.I) for name in names]
    return len(names) > 1 and all(found) and [int(m[1]) for m in found] == list(range(1, len(names) + 1))


def _upright(table, notes):
    """A table with the axis in its first line and one sample per row is turned around."""
    head, rows = (table.names, table.rows) if any(table.names) else (table.rows[0], table.rows[1:])
    axis = [_number(v) for v in head[1:]]
    if len(axis) < 3 or None in axis or not head[0] or _number(head[0]) is not None or not rows or any(
            not row[0] or _number(row[0]) is not None or sum(_number(v) is not None for v in row[1:]) < 0.8 * len(axis) for row in rows):
        return table
    if _numbered([f"{v:g}" for v in axis]) and not COMPANION.search(str(head[0])) and not any(t.x.search(str(head[0])) for t in T.values()):
        return Table(table.label, [str(head[0])] + [f"{v:g}" for v in axis], rows)     # numbered repeats are headings but no axis
    if len(axis) < 4 or len({b > a for a, b in zip(axis, axis[1:])}) > 1 or len(set(axis)) < len(axis):
        return table
    notes.append("表格是横着放的（每行一个样品），已转成每列一个样品再画。")
    return Table(table.label, [str(head[0])] + [str(row[0]) for row in rows],
                 [[x] + [_number(row[i]) if i < len(row) else None for row in rows] for i, x in enumerate(axis, 1)])


def _known(unit):
    """Readers also write remarks into the unit field; only a unit may reach an axis title."""
    unit = str(unit or "").strip()
    return None if unit in ("", "1", "P/P₀") or CJK.search(unit) else "a.u." if re.fullmatch(r"arb\w*\.?(?:\s*units?)?|a\.?\s?u\.?", unit, re.I) else unit


_last = {}                                # the files of the last request: another template or the export reads nothing again


def _remember(key, make):
    """One upload is kept, together with what was derived from it."""
    if _last.get("key") != key[0]:
        _last.clear()
        _last["key"] = key[0]
    if key not in _last:
        _last[key] = make()
    return _last[key]


def _identity(paths, sheet):
    return tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in paths) + (sheet,)


def read_all(api, kind, paths, sheet, fixed=False, told=None):
    """Several files of one measurement: every file brings its own curves, named after the file. `told`: the user knows
    what was measured. `fixed`: the user chose the kind of figure, nothing in the file overrules that."""
    parts = _remember((_identity(paths, sheet), "read"), lambda: [read(api, path, sheet) for path in paths])

    def technique(tables, known, source, text, *_):
        if source.instrument:
            return known if not fixed or known in KINDS[kind][1] else None
        return getattr(recognise(kind, tables[0], text, fixed), "key", None)
    keys = [told or technique(*part) for part in parts]
    if len(parts) == 1:
        tables, _, source, _, notes, (sheets, shown) = parts[0]
        return tables, T.get(keys[0]), source, list(notes), sheets, shown
    if len(set(keys)) > 1:
        fail("这些文件不是同一类数据，不能画在一张图里：" + "；".join(
            f"{path.name} 是{T[key].name if key else '通用表格'}" for path, key in zip(paths, keys)))
    tables = []
    for path, part in zip(paths, parts):
        for table in map(copy.copy, part[0]):
            table.label = path.stem if len(part[0]) == 1 else f"{path.stem} {table.label}"
            tables.append(table)
    source = Source(lambda: dict(kind="multiple_files", file_name="、".join(path.name for path in paths), sources=[
        {k: part[2].info.get(k) for k in ("file_name", "sha256", "kind", "format_id", "locator")} for part in parts]))
    return tables, T.get(keys[0]), source, list(dict.fromkeys(note for part in parts for note in part[4])), [], None


def _usable(data):
    return sum(_numeric([row[j] for row in data["rows"]]) for j in range(len(data["columns"]))) >= 2


def _binding_energy(tables, dataset):
    """BE = source energy - KE, as in the workbench. Without a source energy the measured axis stays."""
    energy = (dataset.get("acquisition") or {}).get("source_energy")
    energy = energy.get("value") if isinstance(energy, dict) else energy
    if not isinstance(energy, (int, float)):
        return []
    converted = False
    for table in tables:
        x = table.roles.index("x")
        if re.search(r"kinetic|\bke\b", table.names[x], re.I):
            table.rows = [[energy - v if j == x and _number(v) is not None else v for j, v in enumerate(row)] for row in table.rows]
            table.names[x], converted = "Binding energy (eV)", True
    return [f"横轴由动能换算为结合能（BE = {energy:g} eV − KE），没有做荷电校正。"] if converted else []


# ---------------------------------------------------------------- what the columns are

def _parts(name, unit=None):
    """Split a heading into its words and its unit."""
    if re.fullmatch(r"p\s*/\s*p\s*[0o₀]", name, re.I):
        return name, unit
    match = UNIT_NAME.match(name) or SLASH_UNIT.match(name)
    return (match["name"].strip(), _known(match["unit"])) if match else (name, unit)


def describe(name, unit=None):
    """-> measured quantity or None, unit or None, the words that are left over"""
    text, unit = _parts(name, unit)
    for pattern, words in QUANTITY:
        match = pattern.search(text)
        if match:
            rest = re.sub(r"^[\s_\-–—:：,，·.]+|[\s_\-–—:：,，·.]+$", "", text[:match.start()] + " " + text[match.end():])
            if words == "Current" and unit and re.search(r"/\s*c?m|cm|m\s*[-⁻]", unit):
                words = "Current density"
            if words == "Specific capacity" and unit and "g" not in unit:
                words = "Capacity"
            return words, unit, re.sub(r"\s{2,}", " ", rest)
    if unit:
        flat = pretty(unit)
        words = "Current density" if re.fullmatch(r"[mμn]?A (?:cm|m)⁻²|A g⁻¹", flat) else "Current" if re.fullmatch(r"[mμnp]?A", flat) else None
        return words, unit, text
    return None, None, text


def pretty(unit):
    """cm-1 -> cm⁻¹, mA/cm2 -> mA cm⁻²; words such as 'vs. RHE' stay."""
    up = str.maketrans("0123456789-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻")
    unit = re.sub(r"\bohms?\b", "Ω", unit.strip().replace("℃", "°C").replace("øC", "°C"), flags=re.I)      # ø: the degree sign of DOS programs
    unit = re.sub(r"\b[uµ](?=[AVmgLFM]\b)", "μ", unit)
    unit = re.sub(r"^deg(?:rees?)?$", "°", unit)
    unit = re.sub(r"\s*/\s*(cm|m|g|s|mg|L|kg|h|mol|min)(?:\^?([23²³]))?(?=$|[\s·/)])",
                  lambda m: " " + m[1] + "⁻" + {"2": "²", "3": "³", None: "¹"}.get(m[2], m[2]), unit)
    unit = re.sub(r"(?<=[a-zA-Z])\^?\(?([-−]\d)\)?(?=$|[\s·)])", lambda m: m[1].replace("−", "-").translate(up), unit)
    return re.sub(r"(?<=[a-zA-Z])\^?([23])(?=$|[\s·)])", lambda m: m[1].translate(up), unit)


def _floats(values):
    """Nothing but finite floats, as in every measured column of a recording."""
    return set(map(type, values)) == {float} and math.isfinite(sum(values))


def _numeric(values):
    if _floats(values):
        return len(values) >= 2
    filled = [v for v in values if v is not None and v != ""]
    return len(filled) >= 2 and sum(_number(v) is not None for v in filled) >= 0.8 * len(filled)


def recognise(kind, table, text, fixed=False):
    """The technique of a plain table by its headings, first inside the chosen kind."""
    if fixed and kind == "general":
        return None
    names = table.names
    numeric = [_numeric(table.column(j)) for j in range(len(names))]

    def fits(t, pattern):
        xs = [j for j, n in enumerate(names) if numeric[j] and n and pattern.search(n)]
        if not xs:
            return 0
        rest = [n for j, n in enumerate(names) if j not in xs]
        if any(n and t.y.search(n) for n in rest):
            return 2
        # "Capacity", "Cycle" or "Temperature" alone do not say what was measured, and neither does a time next to a voltage.
        other = all(COMPANION.search(n) or describe(n)[0] not in (None, t.words, "Current density") for n in rest if n)
        return 0 if t.key in ("eis", "gcd", "cycling", "dsc") or rest and all(rest) and other else 1
    chosen = [T[k] for k in KINDS[kind][1] if k != "lsv"]
    for level in (2, 1):
        for t in chosen:
            if fits(t, t.x) == level:
                start = next((v for v in map(_number, table.column(1)) if v is not None), 0) if t.key == "tga" and level == 1 else 100
                return t if 80 <= start <= 105 else T["dsc"]           # a mass curve starts near 100 %
    found = None if fixed else next(
        (t for level in (2, 1) for t in T.values() if t.key != "lsv" and (level == 2 or t.key != "tga") and fits(t, t.sure) == level), None)
    if found:
        return found
    hint = next((t for t in chosen if text and t.x.search(text)), None) if not any(names) else None
    return hint or (chosen[0] if len(chosen) == 1 else None)


class Series:
    def __init__(self, name, points, *, errors=None, spread="", n=None, words=None, unit=None, source=(), block=""):
        self.name, self.points, self.errors, self.spread, self.n = name, points, errors, spread, n
        self.words, self.unit, self.source, self.block, self.suffix = words, unit, tuple(source), block, ""
        self.thinned = {}

    def visible(self, width):
        """What the eye can see of a long curve on axes of this width. All templates of one upload share it."""
        if width not in self.thinned:
            self.thinned[width] = _visible(self.points, width)
        return self.thinned[width]


class Data:
    def __init__(self):
        self.series, self.unused, self.notes = [], [], []
        self.x_name, self.x_unit, self.categorical = "", None, False


def arranged(paths, sheet, tables, technique, kind, regions):
    """A copy for one figure: drawing adds to the names and the notes of its curves."""
    kept = _remember((_identity(paths, sheet), technique and technique.key, kind == "general", regions),
                     lambda: arrange(tables, technique, kind, regions))
    data = copy.copy(kept)
    data.series, data.unused, data.notes = [copy.copy(s) for s in kept.series], list(kept.unused), list(kept.notes)
    return data


def choose(data, technique, args, most):
    """The user's own names, choice of curves and part of the axis. -> [{name, shown, drawn}], [lowest, highest x] if a part may be drawn"""
    wanted, every = args.get("samples") or {}, data.series
    unknown = [name for name in wanted if name not in {s.name for s in every}]
    if unknown:
        fail(f"文件里没有叫「{unknown[0]}」的曲线。有：" + "、".join(s.name for s in every[:12]) + "。")
    picked = [s for s in every if wanted.get(s.name) is not False]
    named = [s for s in every if isinstance(wanted.get(s.name), str)]
    if not picked:
        fail("至少要留下一条曲线。")
    if len(picked) > most and named:
        picked = named
        if len(picked) > most:
            fail(f"一张图最多画 {most} 条，现在选了 {len(picked)} 条。")
    elif len(picked) > most:
        picked = [picked[round(i * (len(picked) - 1) / 11)] for i in range(12)]
        data.notes.append(f"文件里有 {len(every)} 条曲线，一张图放不下，均匀选画了 12 条：" + "、".join(s.name for s in picked) + "。")
    hidden = [s.name for s in every if wanted.get(s.name) is False]
    if hidden:
        data.notes.append("按你的选择没有画：" + "、".join(hidden) + "。")
    samples, data.series = [], picked
    for s in every:
        new = str(wanted.get(s.name) or "").strip()[:60] if s in picked else ""
        samples.append(dict(name=s.name, shown=new or s.name, drawn=s in picked))
        s.name = new or s.name
    names = [s.name for s in picked]
    double = next((name for name in names if names.count(name) > 1), None)
    if double:
        fail(f"有两条曲线都叫「{double}」，请改成不同的名字。")
    if technique and not technique.spectrum:                           # a value such as a BET area needs all of its points
        if args.get("x_range"):
            fail("这类数据要画完整的横轴，不能只画一段。")
        return samples, None
    span = [min(p[0] for s in every for p in s.points), max(p[0] for s in every for p in s.points)]
    if args.get("x_range"):
        low, high = sorted(map(float, args["x_range"]))
        for s in picked:
            inside = [i for i, p in enumerate(s.points) if low <= p[0] <= high]
            if len(inside) < 2:
                fail(f"「{s.name}」在 {low:g}–{high:g} 之间没有数据。这份数据的横轴是 {span[0]:g}–{span[1]:g}。")
            s.points, s.errors, s.thinned = [s.points[i] for i in inside], s.errors and [s.errors[i] for i in inside], {}
        data.notes.append(f"横轴只画了 {low:g}–{high:g}，文件里是 {span[0]:g}–{span[1]:g}。")
    return samples, span


def arrange(tables, technique, kind, regions):
    data = Data()
    for table in tables:
        _arrange_table(data, table, technique, kind, len(tables) > 1)
    if data.categorical:
        return data
    if not data.series:
        fail("没有找到可以画的数值列。")
    if len(tables) > 1 and regions:
        _one_region(data)
    seen = {}
    for s in data.series:
        seen[s.name] = seen.get(s.name, 0) + 1
        if seen[s.name] > 1:
            s.name += f" ({seen[s.name]})"
    units = {s.unit for s in data.series}
    if technique and technique.spectrum and len(units) > 1 and all(s.words in (None, "Intensity") for s in data.series):
        for s in data.series:
            s.unit = None
        if units - {None, "a.u."}:
            data.notes.append("各曲线的强度单位写法不同（" + "、".join(sorted(u or "未写明" for u in units)) + "），图上统一标为 a.u.，不要直接比较高低。")
    if technique and technique.key == "eis":
        _imaginary(data)
    if technique and technique.key == "ftir" and not any(s.words for s in data.series):
        ys = sorted(p[1] for p in data.series[0].points)
        if ys[len(ys) // 2] > (ys[0] + ys[-1]) / 2:
            for s in data.series:
                s.words = "Transmittance"
            data.notes.append("文件没有写明是透过率还是吸光度，按谱线朝下判断为透过率，请核对。")
    return data


def _arrange_table(data, table, technique, kind, several):
    count = len(table.names)
    columns = [table.column(j) for j in range(count)]
    errors, groups = {}, []
    if table.roles:
        xs = [j for j, r in enumerate(table.roles) if r == "x"][:1]
        ys = [j for j, r in enumerate(table.roles) if r == "y"]
        usual = [j for j in ys if technique and technique.unit.fullmatch(table.units[j] or "")]
        if usual:
            _skip(data, [table.names[j] for j in ys if j not in usual])
            ys = usual
        aux = "、".join(table.names[j] for j, r in enumerate(table.roles) if r == "aux")
        if aux and not any(aux in note for note in data.notes):
            data.notes.append(f"仪器文件里的辅助列没有画：{aux}。")
    else:
        numeric = [_numeric(c) for c in columns]
        texts = [j for j in range(count) if not numeric[j] and any(v not in (None, "") for v in columns[j])]
        groups = [j for j in texts if len({str(v) for v in columns[j] if v not in (None, "")}) <= 60]
        _skip(data, [table.names[j] or f"第 {j + 1} 列" for j in texts if j not in groups])
        errors = {j: ERROR_NAME.search(table.names[j]) for j in range(count) if numeric[j] and ERROR_NAME.search(table.names[j])}
        numbers = [j for j in range(count) if numeric[j] and j not in errors]
        xs = [j for j in numbers if technique and table.names[j] and technique.x.search(table.names[j])] or numbers[:1]
        if technique is None and groups:
            numbers = [j for j in numbers if not _repeat_id(table, columns, j)]
            axis, own = _long_axis(table, columns, groups, numbers)
            if axis is None and (len(numbers) < 2 or not _runs(columns[numbers[0]])
                                 or max(len(set(map(str, columns[g]))) for g in groups) > len(table.rows) / 2):
                data.categorical = True                                # one value per category, not a curve
                return
            if axis is not None:
                _skip(data, [table.names[g] for g in groups if g not in own])
                order = sorted(range(len(table.rows)), key=lambda i: (_number(columns[axis][i]) is None, _number(columns[axis][i]) or 0))
                columns, groups = [[c[i] for i in order] for c in columns], own
            xs = [axis] if axis is not None else numbers[:1]
        ys = [j for j in numbers if j not in xs]
        known = [j for j in ys if technique and technique.y.search(table.names[j])]
        if known:
            _skip(data, [table.names[j] for j in ys if j not in known and COMPANION.search(table.names[j])])
            ys = [j for j in ys if j in known or not COMPANION.search(table.names[j])]
        elif technique and len(ys) == 0 and len(xs) > 1:
            xs, ys = xs[:1], xs[1:]
    if not xs or not ys:
        fail("画图至少需要横轴和纵轴两列数值，这个文件里没有找到。")
    if technique and technique.key in ("gcd", "cv"):
        groups = _by_cycle(data, table, columns, xs, ys) or groups
    x_name, x_unit = _parts(table.names[xs[0]], table.units[xs[0]])
    if data.x_unit and x_unit and pretty(x_unit) != pretty(data.x_unit):
        fail(f"横轴单位不一致（{data.x_unit} 和 {x_unit}），不能画在同一张图里。")
    data.x_name, data.x_unit = data.x_name or x_name, data.x_unit or x_unit
    told = {j: describe(table.names[j], table.units[j]) for j in ys}
    if technique and technique.spectrum:                               # "I" is an intensity here, not a current
        told = {j: (words if words in ("Intensity", "Transmittance", "Absorbance") else None, unit, rest) for j, (words, unit, rest) in told.items()}
    labels = {j: told[j][2] for j in ys}
    if len(set(labels.values())) < len(ys) or not all(labels.values()):
        labels = {j: _parts(table.names[j])[0] for j in ys}
        marks = {j: str(table.comments[j]).strip() if j < len(table.comments) else "" for j in ys}
        if len(set(labels.values())) < len(ys) and all(marks.values()) and len(set(marks.values())) == len(ys):
            labels = marks
    replicate = _replicates([table.names[j] for j in ys]) if kind == "general" and not groups and not errors else {}
    if replicate:
        for name, members in replicate.items():
            points, spread = [], []
            for i in range(len(table.rows)):
                x, values = _number(columns[xs[0]][i]), [_number(columns[ys[k]][i]) for k in members]
                values = [v for v in values if v is not None]
                if x is not None and values:
                    points.append((x, fmean(values)))
                    spread.append(stdev(values) if len(values) > 1 else None)
            words, unit, _ = told[ys[members[0]]]
            data.series.append(Series(name, points, errors=spread, spread="SD", n=len(members), words=words, unit=unit,
                                      source=[table.names[ys[k]] for k in members]))
        n = len(next(iter(replicate.values())))
        data.notes.append(f"按列名识别为每组 {n} 次重复，画的是均值 ± SD（n = {n}）。如果它们是不同样品，请改列名后重传。")
        return
    for j in ys:
        x = max((k for k in xs if k < j), default=xs[0])
        e = next((k for k in sorted(errors) if k > j and not any(j < m < k for m in ys)), None)
        spread = "" if e is None else "SD" if errors[e]["sd"] else "SEM" if errors[e]["sem"] else "?"
        rows = {}
        if not groups and e is None and _floats(columns[x]) and _floats(columns[j]):
            rows[""] = [(px, py, None) for px, py in zip(columns[x], columns[j])]
        else:
            for i in range(len(table.rows)):
                if columns[j][i] is not None:
                    rows.setdefault(" · ".join(str(columns[g][i]) for g in groups if columns[g][i] not in (None, "")), []).append(
                        (_number(columns[x][i]), _number(columns[j][i]), _number(columns[e][i]) if e is not None else None))
        for key, kept in rows.items():
            kept = [k for k in kept if k[0] is not None and k[1] is not None]
            if not kept:
                continue
            same = {}
            if technique is None and e is None and len(kept) >= 2 * len({k[0] for k in kept}):
                for px, py, _ in kept:
                    same.setdefault(px, []).append(py)
            n, kind_of = None, spread
            if len(same) > 1:                                          # repeats written below each other
                kept, kind_of = [(px, fmean(v), stdev(v) if len(v) > 1 else None) for px, v in same.items()], "SD"
                n = len(next(iter(same.values()))) if len({len(v) for v in same.values()}) == 1 else None
                note = "同一横坐标有多次测量，画的是均值 ± SD" + (f"（n = {n}）。" if n else "，各点重复次数不同。")
                if note not in data.notes:
                    data.notes.append(note)
            own = labels[j] if len(ys) > 1 or not (several or groups) else ""
            words, unit, _ = told[j]
            data.series.append(Series(" · ".join(filter(None, [table.label if several else "", key, own])) or table.label,
                                      [k[:2] for k in kept], errors=[k[2] for k in kept] if kind_of else None, spread=kind_of, n=n,
                                      words=words, unit=unit, source=[table.names[j]], block=table.label))
    _skip(data, [table.names[k] for k in errors if not any(k > j and not any(j < m < k for m in ys) for j in ys)])


def _by_cycle(data, table, columns, xs, ys):
    """Cycles recorded below each other become one curve each. Of many cycles a few are drawn, and named in the notes."""
    j = next((j for j, name in enumerate(table.names) if j not in xs + ys and CYCLE.search(name) and _numeric(columns[j])), None)
    if j is None:
        return []
    number = [_number(v) for v in columns[j]]
    cycles = sorted({v for v in number if v is not None})
    last = len(cycles) - 1
    keep = cycles if last < 6 else [cycles[i] for i in sorted({0, 1, last // 4, last // 2, 3 * last // 4, last})]
    if len(keep) < len(cycles):
        data.notes.append(f"文件里有 {len(cycles)} 圈，画了第 " + "、".join(f"{v:g}" for v in keep) + " 圈。")
    # Rows without current are rests between charge and discharge.
    current = next((c for c, name in enumerate(table.names) if c not in xs + ys and describe(name)[0] == "Current"), None)
    rest = [current is not None and _number(v) == 0 for v in (columns[current] if current is not None else number)]
    if any(rest):
        data.notes.append("静置段（电流为 0）没有画。")
    for y in ys:
        columns[y] = [v if n in keep and not r else None for v, n, r in zip(columns[y], number, rest)]
    columns[j] = [None if n is None else f"Cycle {n:g}" for n in number]
    data.unused = [name for name in data.unused if name != table.names[j]]
    return [j]


def _skip(data, names):
    data.unused += [n for n in names if n not in data.unused]


def _one_region(data):
    """Blocks measured over different ranges do not share an axis: draw the widest one and name the others."""
    spans = {}
    for s in data.series:
        xs = [p[0] for p in s.points]
        low, high = spans.get(s.block, (math.inf, -math.inf))
        spans[s.block] = min(low, *xs), max(high, *xs)
    widest = max(spans, key=lambda b: spans[b][1] - spans[b][0])
    low, high = spans[widest]
    left = [b for b, (a, z) in spans.items() if z - a < 0.5 * (high - low)]
    if left:
        data.series = [s for s in data.series if s.block not in left]
        _skip(data, [f"区域 {b}" for b in left])
        data.notes.append(f"文件里有 {len(spans)} 个测量区域，这里只画范围最宽的「{widest}」。要看全部区域请选「双栏对比版」。")


def _imaginary(data):
    for s in data.series:
        heading = s.source[0]
        if re.match(r"\s*[-−–]", heading):
            continue
        if median(p[1] for p in s.points) < 0:
            s.points = [(x, -y) for x, y in s.points]
            note = "文件里是 Z″（负值），图上按惯例画 −Z″。"
        else:
            s.words, note = "Z″", "文件里的 Z″ 为正值，图上按原符号标为 Z″。如果导出时已经取负，请把纵轴标题改成 −Z″。"
        if note not in data.notes:
            data.notes.append(note)


def _runs(values):
    """A measured axis keeps increasing or decreasing. Repeats and the restart of the next group do not count."""
    v = [n for n in (_number(x) for x in values) if n is not None]
    turns = [b > a for a, b in zip(v, v[1:]) if a != b]
    return len(set(v)) > 2 and max(sum(turns), len(turns) - sum(turns)) >= 0.8 * len(turns)


def _repeat_id(table, columns, j):
    """A numbered repeat is one observation, neither an axis nor a measurement."""
    return bool(REPLICATE_ID.fullmatch(table.names[j])) and all(n is not None and n >= 0 and n == int(n) for n in map(_number, columns[j]))


def _long_axis(table, columns, texts, numbers):
    """The column that every group of a long table runs through, and the text columns that name the groups; or None.
    Time or dose comes back with the same values in each group, a measured quantity does not. Each group starts anew,
    so the order of the rows is only looked at inside a group."""
    texts = [t for t in texts if len(set(map(str, columns[t]))) <= len(table.rows) / 2]        # a label per row names no group
    if not texts or len(numbers) < 2:
        return None, texts
    groups, found = {}, []
    for i in range(len(table.rows)):
        groups.setdefault(tuple(str(columns[t][i]) for t in texts), []).append(i)
    for j in numbers:
        runs = [[v for v in (_number(columns[j][i]) for i in rows) if v is not None] for rows in groups.values()]
        levels = [set(run) for run in runs if run]
        every = set().union(*levels)
        share = fmean(map(len, levels)) / len(every) if every else 0
        if share * len(every) < 2:
            continue
        # Up again from the lowest value is a repeated series. A loop turns before it is back at its start, and must not be sorted.
        again = all(b >= a or b == min(run) for run in runs for a, b in zip(run, run[1:]))
        if FACTOR.search(table.names[j]) and share > 0.5:
            found.append((0, j))
        elif again and share > 0.75 and len(every) > 2:
            found.append((1, j))
    return (min(found)[1] if found else None), texts


def _replicates(names):
    """WT_1, WT_2, K1_1, K1_2 ...: at least two groups of equal size. A single numbered family stays separate."""
    groups = {}
    for k, name in enumerate(names):
        match = re.fullmatch(r"(.+?)[ _.\-]+(?:rep(?:licate)?[ _.\-]*|r)?(\d+)", _parts(name)[0], re.I)
        if not match:
            return {}
        groups.setdefault(match[1], []).append(k)
    sizes = {len(v) for v in groups.values()}
    return groups if len(groups) > 1 and len(sizes) == 1 and sizes.pop() > 1 else {}


# ---------------------------------------------------------------- axis titles

def axis_titles(data, technique, args):
    """-> x title, {unit: y title}, axes the user has to confirm, notes"""
    ask, notes = {}, []
    given = {k: str(args.get(k) or "").strip()[:80] for k in ("x_label", "y_label")}
    if given["x_label"]:
        x = given["x_label"]
    elif technique and data.x_name and not technique.axis.search(data.x_name):       # the file measured against something else
        x = re.sub(r"_[a-z]{1,2}$", "", data.x_name, flags=re.I).replace("_", " ") + (f" ({pretty(data.x_unit)})" if data.x_unit else "")
    elif technique:
        words, usual = _parts(technique.x_label)
        if words == "Specific capacity" and data.x_unit and "g" not in data.x_unit:
            words = "Capacity"
        name = data.x_name if data.x_name and not CJK.search(data.x_name) and words.lower() in data.x_name.lower() else words
        unit = None if technique.key == "ms" else data.x_unit or usual
        if technique.key == "bet" and re.fullmatch(r"p\s*/\s*p\s*[0o₀]", unit or "", re.I):
            unit = None  # P/P₀ 已在横轴标题中
        if usual and not data.x_unit:
            notes.append(f"文件没有写明横轴单位，按惯例标为「{technique.x_label}」，请核对。")
        x = f"{name} ({pretty(unit)})" if unit else name
    else:
        x = f"{data.x_name} ({pretty(data.x_unit)})" if data.x_unit else data.x_name or "X"
    titles = {}
    for unit in dict.fromkeys(s.unit for s in data.series):
        members = [s for s in data.series if s.unit == unit]
        found = {s.words for s in members}
        words = found.pop() if len(found) == 1 else None
        words = words or (technique.words if technique else None)
        columns = {source for s in members for source in s.source}
        name = _parts(members[0].source[0])[0] if len(columns) == 1 else ""
        name = "" if name.lower() in ("value", "values", "y", "data") else name
        # Dye (absorbance) names the UV-Vis quantity. _known drops Chinese annotations.
        uv_abs = technique and technique.key == "uvvis" and (
            re.fullmatch(r"absorbance|abs", unit or "", re.I)
            or not unit and (words == "Absorbance" or all(re.search(r"[(（\[]\s*吸光度\s*[)）\]]$", c) for c in columns)))
        if uv_abs:
            titles[unit] = "Absorbance"
        elif unit:
            titles[unit] = f"{words or name or 'Value'} ({pretty(unit)})"
            if not (words or name):
                ask["y"] = []
        elif technique and technique.spectrum:
            share = words == "Transmittance" and max(p[1] for s in members for p in s.points) > 1.5
            titles[unit] = words + (" (%)" if share else "" if words == "Transmittance" else " (a.u.)")
        elif words == "Mass" and all(80 <= s.points[0][1] <= 105 and min(p[1] for p in s.points) >= 0 for s in members):
            titles[unit] = "Mass (%)"
            notes.append("文件没有写明质量单位；数值从约 100 开始下降，按百分比标注，请核对。")
        elif words:
            titles[unit] = f"{words} ({UNKNOWN})"
            ask["y"] = OPTIONS.get(words, [words])
        else:
            titles[unit] = name or "Value"
            if not name:
                ask["y"] = []
    if given["y_label"]:
        titles[next(iter(titles))] = given["y_label"]
        ask.pop("y", None)
    return x, titles, ask, notes


# ---------------------------------------------------------------- numbers printed on the figure

def _decimals(technique, xs):
    steps = sorted(abs(b - a) for a, b in zip(xs, xs[1:]) if a != b)
    return min(technique.decimals, max(0, math.ceil(-math.log10(steps[len(steps) // 2]) - 1e-9))) if steps else technique.decimals


def peaks(points, valley=False):
    """Local maxima that stand out of the noise: (prominence, x). No assignment, only measured positions."""
    import numpy as np
    points = sorted(points)
    y = np.asarray([p[1] for p in points], dtype=float) * (-1 if valley else 1)
    span = float(np.ptp(y)) if len(points) >= 7 else 0
    if not span:
        return []
    steps = np.diff(y)
    noise = 1.4826 * float(np.median(np.abs(steps - np.median(steps)))) / math.sqrt(2)
    return sorted(((p / span, points[i][0]) for i, p in _maxima(y.tolist()) if p >= max(0.05 * span, 8 * noise)), reverse=True)


def _maxima(y):
    """(index, prominence) of every local maximum, a flat top counts at its middle. The same as scipy.signal.find_peaks,
    whose import takes a hundred times longer than the search."""
    def lowest(values):
        """For each value the lowest one between it and the nearest higher value before it."""
        low, higher = [], []
        for v in values:
            m = v
            while higher and higher[-1][0] <= v:
                m = min(m, higher.pop()[1])
            low.append(m)
            higher.append((v, m))
        return low
    left, right = lowest(y), lowest(y[::-1])[::-1]
    i, last = 1, len(y) - 1
    while i < last:
        if y[i - 1] < y[i]:
            end = i + 1
            while end < last and y[end] == y[i]:
                end += 1
            if y[end] < y[i]:
                top = (i + end - 1) // 2
                yield top, y[top] - max(left[top], right[top])
                i = end
        i += 1


def crossing(points, level):
    """x at which the curve first reaches the level, linear between the two neighbouring samples."""
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if (y0 - level) * (y1 - level) <= 0 and y0 != y1:
            return x0 + (x1 - x0) * (level - y0) / (y1 - y0)
    return None


def _wide(text, size):
    """Width in mm, on the safe side for the two faces used."""
    return sum(1 if ord(c) > 0x2E7F else 0.32 if c in "iljtfI.,:;'| ()/" else 0.6 for c in text) * size * 25.4 / 72


def _minus(text):
    return text.replace("-", "−")


def measure(api, data, technique, titles):
    """What the annotated template prints. -> peak labels, corner text, notes"""
    none = [], "", ["这类数据没有可自动读取的特征量，已按标准版绘制。"]
    if technique is None:
        return none
    single = len(data.series) == 1
    y_unit = pretty(_parts(next(iter(titles.values())))[1] or "")
    x_unit = pretty(data.x_unit or _parts(technique.x_label)[1] or "")
    if technique.key == "lsv":
        if y_unit != "mA cm⁻²":
            return [], "", ["要标出 10 mA cm⁻² 处的电位，纵轴单位必须是 mA cm⁻²。请先确认纵轴标题。"]
        sign = -1 if fmean(p[1] for s in data.series for p in s.points) < 0 else 1
        hit = {s: crossing(s.points, 10 * sign) for s in data.series}
        missing = [s.name for s, v in hit.items() if v is None]
        notes = ["电位由相邻两点线性插值得到，没有做 iR 校正。"] + (["、".join(missing) + " 没有达到 10 mA cm⁻²，未标电位。"] if missing else [])
        text = f"E at {'−' if sign < 0 else ''}10 mA cm⁻²"
        if len(missing) == len(hit):
            return [], "", notes
        if single:
            return [], f"{text} = " + _minus(f"{hit[data.series[0]]:.3f} V"), notes
        for s, value in hit.items():
            s.suffix = "  —" if value is None else _minus(f"  {value:.3f} V")
        return [], text, notes
    if technique.key == "cv":
        lines = []
        for s in data.series[:6]:
            up, down = _sweeps(s.points)
            pair = [_top(up, 1), _top(down, -1)]
            if any(v is not None for v in pair):
                lines.append(("" if single else s.name + "  ") + " / ".join("—" if v is None else _minus(f"{v:.3f}") for v in pair))
        if not lines:
            return none
        return [], "\n".join(["Epa / Epc (V)", *lines]), ["峰电位取各扫描段内最显著的氧化峰和还原峰，没有扣背景。"]
    if technique.key == "bet":
        flat = re.sub(r"[^a-z0-9³]", "", y_unit.lower().replace("⁻¹", "")).replace("³", "3")
        unit = "cm3/g STP" if flat in ("cm3gstp", "cm3stpg", "cm3g") else "mmol/g" if flat == "mmolg" else None
        values, notes = [], []
        for s in data.series:
            branch = _adsorption(s)
            if unit is None or branch is None:
                continue
            try:
                values.append((s, api.bet_analyze_arrays([p for p, _ in branch], [n for _, n in branch], unit)["bet"]))
            except ValueError as exc:
                notes.append(f"{s.name}：BET 选区不满足判据，未标比表面积（{exc}）")
        if not values:
            return [], "", notes or ["要标比表面积，需要吸附支和 cm³ g⁻¹ STP 或 mmol g⁻¹ 单位。请核对纵轴标题。"]
        notes += [f"{s.name}：{w}" for s, r in values for w in r.get("warnings", [])]
        notes.append("比表面积按 N₂ 77 K、Rouquerol 判据自动选区计算。")
        if len(values) == 1:
            return [], f"BET area {values[0][1]['S_BET_m2_g']:.4g} m² g⁻¹", notes
        for s, r in values:
            s.suffix = f"  {r['S_BET_m2_g']:.4g} m² g⁻¹"
        return [], "BET area", notes
    if technique.key == "tga":
        mass = [s for s in data.series if s.words != "Derivative mass" and s.points[0][1] > 0]
        hit = {s: v for s in mass if (v := crossing(s.points, 0.95 * s.points[0][1])) is not None}
        if not hit:
            return [], "", ["没有失重达到 5% 的曲线，未标分解温度。"]
        notes = ["以第一个点的质量为 100% 计算，包含脱水造成的失重。"]
        if len(hit) == 1:
            return [], f"5% mass loss at {next(iter(hit.values())):.0f} {x_unit}", notes
        for s, value in hit.items():
            s.suffix = f"  {value:.0f} {x_unit}"
        return [], "T at 5% mass loss", notes
    if technique.key == "cycling":
        s = next((s for s in data.series if s.words == "Specific capacity" and len(s.points) > 1 and s.points[0][1] > 0), None)
        if s is None:
            return none
        (a, first), (b, last) = min(s.points), max(s.points)
        return [], f"{100 * last / first:.1f}% retained, cycle {a:g} to {b:g}", ["保持率 = 末圈容量 / 首圈容量。"]
    if not (technique.spectrum or technique.key == "dsc"):
        return none
    low, high = _range([p[0] for s in data.series for p in s.points], 0.04 if technique.key == "ms" else 0)
    merged = []
    for s in data.series:
        if technique.key == "ms":
            top = max(p[1] for p in s.points) or 1
            found = [(y / top, x) for x, y in s.points if y >= 0.02 * top]
        else:
            found = peaks(s.points, s.words == "Transmittance") + (peaks(s.points, True) if technique.key == "dsc" else [])
        for item in sorted(found, reverse=True):
            near = next((k for k, m in enumerate(merged) if abs(m[1] - item[1]) <= (0 if technique.key == "ms" else 0.01) * (high - low)), None)
            if near is None:
                merged.append(item)
            elif item[0] > merged[near][0]:
                merged[near] = item
    if not merged:
        return [], "", ["没有检出明显高于噪声的峰，未加标注。"]
    digits = _decimals(technique, sorted({p[0] for p in data.series[0].points}))
    text = {item: _minus(f"{item[1]:.{digits}f}") for item in merged}
    room = 72 if single else 74 - max(_wide(s.name, LEGEND_PT) for s in data.series)
    chosen = []
    for item in sorted(merged, reverse=True):
        half = (_wide(text[item], 6) / 2 + 0.3) / room * (high - low)
        if len(chosen) < 12 and low + half < item[1] < high - half and all(abs(item[1] - c[1]) >= half + h for c, h in chosen):
            chosen.append((item, half))
    chosen = [c for c, _ in chosen]
    notes = ["标注的是测得峰位（局部极值），没有做物相或基团归属。" + ("同一个峰只标最显著那条曲线的位置。" if not single else "")]
    if len(merged) > len(chosen):
        notes.append(f"共检出 {len(merged)} 个峰，标注了 {len(chosen)} 个，其余贴边或离得太近没有标：" + "、".join(
            text[m] for m in sorted(merged, key=lambda m: m[1]) if m not in chosen) + "。")
    return [dict(id=f"pk-{k}", x=item[1], label=text[item]) for k, item in enumerate(sorted(chosen, key=lambda c: c[1]), 1)], "", notes


def _sweeps(points):
    """The rising and the falling part of a cyclic scan."""
    up, down = [], []
    for a, b in zip(points, points[1:]):
        if b[0] != a[0]:
            (up if b[0] > a[0] else down).append(b)
    return up, down


def _top(points, sign):
    found = peaks([(x, sign * y) for x, y in points])
    return found[0][1] if found and found[0][0] >= 0.15 else None


def _adsorption(series):
    """The rising branch of an isotherm."""
    if re.search(r"desorp|脱附", series.name, re.I):
        return None
    top = max(range(len(series.points)), key=lambda i: series.points[i][0])
    return series.points[:top + 1] if top >= 4 else None


# ---------------------------------------------------------------- drawing

def _nice(value):
    power = 10 ** math.floor(math.log10(value))
    return next(k for k in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10) if k * power >= value - 1e-12) * power


def _one_way(points):
    xs = [p[0] for p in points]
    return all(a <= b for a, b in zip(xs, xs[1:])) or all(a >= b for a, b in zip(xs, xs[1:]))


def _range(values, pad=0.05):
    low, high = min(values), max(values)
    room = (high - low or abs(high) or 1) * pad
    return low - room, high + room


def _colors(series):
    if len(series) <= len(PALETTE):
        return {s.name: PALETTE[i] for i, s in enumerate(series)}
    mix = {}
    for i, s in enumerate(series):
        t = i / (len(series) - 1) * (len(GRADIENT) - 1)
        a, b = GRADIENT[int(t)], GRADIENT[min(int(t) + 1, len(GRADIENT) - 1)]
        mix[s.name] = "#" + "".join(f"{round(int(a[k:k + 2], 16) * (1 - t % 1) + int(b[k:k + 2], 16) * (t % 1)):02X}" for k in (1, 3, 5))
    return mix


def _visible(points, width):
    """Of a long curve the first, last, lowest and highest points in each column of 0.04 mm, in their order (M4
    aggregation). A line through them stays within one column of the line through all points."""
    import numpy as np
    x, y = np.asarray(points, dtype=float).T
    low = x.min()
    column = np.floor((x - low) / ((x.max() - low) or 1) * round(width / COLUMN))
    first = np.r_[0, np.flatnonzero(np.diff(column)) + 1]
    visit = np.repeat(np.arange(len(first)), np.diff(np.r_[first, len(x)]))
    ends = np.r_[first[1:], len(x)] - 1
    keep = [first, ends]
    for turn in (1, -1):                                               # both ends of a flat top or bottom, or steps would lean
        order = np.lexsort((turn * np.arange(len(x)), y, visit))       # each visit of a column, from its lowest to its highest
        keep += order[first], order[ends]
    return [points[i] for i in np.unique(np.concatenate(keep))]


def _rows(s, points, name, technique, errors):
    """Long rows. An empty row ends the line where the recorder went back to the start, and after each mass peak."""
    if technique and technique.key == "ms":
        return [row for x, y in points for row in ([x, 0, name], [x, y, name], [None, None, name])]
    span = max(p[0] for p in points) - min(p[0] for p in points)
    rows, before = [], None
    for i, (x, y) in enumerate(points):
        if technique and technique.breaks and before is not None and abs(x - before) > 0.5 * span:
            rows.append([None, None, name] + [None] * errors)
        rows.append([x, y, name] + ([s.errors[i] if s.errors else None] if errors else []))
        before = x
    return rows


class Drawing:
    """Everything that is the same for all axes of one figure."""

    def __init__(self, api, data, technique, x, titles, source):
        self.api, self.data, self.technique, self.x, self.titles, self.source = api, data, technique, x, titles, source
        self.colors = _colors(data.series)
        self.reverse = bool(technique and technique.reverse and technique.axis.search(data.x_name or technique.x_label))
        words = " ".join([x, *titles.values(), *(s.name for s in data.series)])
        # Arial has no superscript minus. One face for the whole figure, instead of a second one for single labels.
        self.font = "Microsoft Sans Serif, Arial, sans-serif" if re.search("[⁻⁺₀-₉]", words) else "Arial, sans-serif"

    def text(self, ident, text, x, y, w, size=7, anchor="start", weight=None):
        style = dict(fontFamily=self.font, fontSizePt=size, fill="#1a1a1a", textAnchor=anchor)
        return dict(id=ident, type="text", text=text, transform=dict(x=x, y=y, w=w, h=round(size * 0.48, 2)),
                    style=dict(style, **({"fontWeight": weight} if weight else {})))

    def chart(self, ident, series, box, *, legend="none", stack=None, labels=(), limits=None, tick=7):
        technique, api = self.technique, self.api
        units = list(dict.fromkeys(s.unit for s in series))
        left, right = self.titles[units[0]], self.titles[units[1]] if len(units) > 1 and not stack else None
        errors = any(e is not None for s in series for e in s.errors or [])
        names = [s.name + s.suffix for s in series]
        many, scatter = len(series) > 1, technique is None and not all(_one_way(s.points) for s in series)
        whole = errors or scatter or technique and technique.key == "ms"
        drawn = [s.points if whole or len(s.points) <= LONG else s.visible(box["w"]) for s in series]
        rows = [row for s, points, name in zip(series, drawn, names) for row in _rows(s, points, name, technique, errors)]
        mapping = dict(x="x", y="value", **({"error": "error"} if errors else {}),
                       **({"color" if scatter else "group": "series"} if many else {}))
        element = api.bcall("data.make_chart_element", transform=box, mapping=mapping,
                            data=dict(columns=["x", "value", "series"] + (["error"] if errors else []), rows=rows),
                            chart_type="scatter" if scatter else "line_multi" if many else "line")
        element["id"], element["style"] = ident, dict(fontFamily=self.font, fontSizePt=tick)
        chart = element["chart"]
        longest = max(len(s.points) for s in series)
        marked = scatter or longest <= (120 if technique is None or technique.points else 0 if technique.spectrum else 25)
        styles = {}
        for name, s in zip(names, series):
            style = dict(stroke=self.colors[s.name], marker=MARKERS[list(self.colors).index(s.name) % 4] if marked else "none")
            if many:
                styles[("color" if scatter else "group") + "|series|s:" + name] = style
            else:
                styles.update({k: style for k in ("series|value|s:value", "raw|value|s:value")})
        plot = dict(frame="box", tickDirection="in", lineWidthPt=1.0, axisWidthPt=0.6, errorStyle="bars", markerSizePt=3.2 if marked else 0.5)
        size = dict(title=dict(fontSizePt=7.5), tick=dict(fontSizePt=tick))
        limits = dict(limits or {})
        if technique and technique.key == "ms":
            limits.update(zip(("xMin", "xMax"), _range([p[0] for s in series for p in s.points], 0.04)))
        if labels and "yMax" not in limits:                            # room for the numbers above the highest peak
            low, high = _range([p[1] for s in series for p in s.points], 0)
            limits["yMax"] = high + 4.4 * (high - low) / (box["h"] - 13)
        chart["axes"].update(xLabel=self.x, yLabel=left, **limits)
        chart["presentation"] = dict(plot=plot, series=styles, legend=dict(position=legend, fontSizePt=LEGEND_PT), axes=dict(x=size, y=dict(size)))
        if right:
            second = [s for s in series if s.unit == units[1]]
            chart["axes"]["y2"] = dict(series=[s.name + s.suffix for s in second], label=right)
        plain = not (stack or labels or self.reverse or technique and technique.equal)
        if technique and technique.breaks:
            plot["breakAtMissing"] = True
        if plain and not scatter:
            plot["lineOrder"] = "input" if technique and (technique.order == "input" or technique.breaks) else "x"
        elif not plain:
            keep = technique and technique.order == "input"            # the kernel sorts all other characterised curves by x
            chart["characterization"] = dict(
                technique="CV" if keep else technique.name if technique else "curve", x_reverse=self.reverse,
                x_scale="linear", x_label=self.x, y_label=left, curves=[], fit_model=None, fit_source=None,
                peak_annotations=list(labels), normalize="none", offset_each_series=None,
                **({"equal_aspect": True} if technique and technique.equal else {}))
            hide = bool(stack and stack.pop("hide", False))
            chart["characterization"].update(stack or {})
            if labels and not stack:
                plot["peakLabels"] = "near"
            chart["presentation"]["peaks"] = {p["id"]: dict(fontSizePt=6) for p in labels}
            if hide:
                chart["presentation"]["axes"]["y"] = dict(size, tick=dict(fontSizePt=tick, hidden=True))
        if errors:
            spread = {s.spread for s in series if s.errors} & {"SD", "SEM"} or {"SD"}
            chart["statistics"] = dict(center="mean", spread=min(spread), uncertainty_source="column", uncertainty_column="error")
            if all(s.n for s in series):
                chart["statistics"].update(n=series[0].n, n_definition="replicate columns per group and x")
        thinned = {n: dict(measured=len(s.points), drawn=len(p)) for n, s, p in zip(names, series, drawn) if len(p) < len(s.points)}
        if thinned:
            note = (f"曲线最多有 {max(t['measured'] for t in thinned.values()):,} 个点，按 0.04 mm 一列保留首、末、最高和最低点来画，"
                    "与全部画出相差不到 0.05 mm。逐点分析请用工作台导入原始文件。")
            if note not in self.data.notes:
                self.data.notes.append(note)
        _record(api, chart, self.source, "wide or grouped table to long rows" + ("; first, last, lowest and highest point per 0.04 mm" if thinned else ""),
                {n: list(s.source) for n, s in zip(names, series)}, thinned)
        return element


def _record(api, chart, source, transform, columns=None, thinned=None):
    """Tie the drawn rows to the bytes of the source file. A preview has no source yet."""
    if source is None:
        return
    info, inline = source.info, chart["data"]["inline"]
    record = dict(info, original_fingerprint=info.get("value_fingerprint"), transform=transform, value_fingerprint=dict(
        algorithm="canonical_columns_rows_json_sha256", sha256=api._table_value_sha256(inline),
        columns=inline["columns"], row_count=len(inline["rows"])))
    if columns:
        record["source_columns"] = columns
    if thinned:
        record["points"] = thinned
    chart["data"]["source_info"] = {k: v for k, v in record.items() if k not in ("line_order", "scan_mapping", "column_units")}


def _drawn(d, size, element):
    """The frame and every drawn curve in mm, read back from the renderer."""
    doc = d.api.tool_figure_create(dict(width_mm=size[0], height_mm=size[1], dpi=300))["doc"]
    root = ET.fromstring(d.api._render_svg({**doc, "elements": [element]}))
    mm, x0, y0 = 25.4 / 300, element["transform"]["x"], element["transform"]["y"]
    number = r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?"
    frame, curves = [], []
    for node in root.iter():
        part = node.get("data-chart-part") or ""
        if part == "axis-frame":
            frame += [(float(node.get("x1")), float(node.get("y1"))), (float(node.get("x2")), float(node.get("y2")))]
        elif part == "series" and (node.get("points") or node.get("d")):
            for run in re.split("[Mm]", node.get("points") or node.get("d")):
                v = [float(n) for n in re.findall(number, run)]
                if v:
                    curves.append([(x0 + a * mm, y0 + b * mm) for a, b in zip(v[::2], v[1::2])])
    xs, ys = ([x0 + f[0] * mm for f in frame], [y0 + f[1] * mm for f in frame])
    return (min(xs), max(xs), min(ys), max(ys)), curves


def _spots(frame, curves, w, h, everywhere=False):
    """The boxes of this size inside the axes that touch no curve, corners first: (corner, left, top)."""
    left, right, top, bottom = frame
    wide, high = right - left - w, bottom - top - h
    if wide < 0 or high < 0:
        return []
    places = [("tr", 1, 0), ("tl", 0, 0), ("br", 1, 1), ("bl", 0, 1)]
    if everywhere:
        places += [("", a / 8, b / 8) for b in (0, 8, 1, 7, 2, 6, 3, 5, 4) for a in range(1, 8)]
    boxes = {(a, b): (name, left + a * wide, top + b * high) for name, a, b in places}
    for curve in curves:
        for (ax, ay), (bx, by) in zip(curve, curve[1:] + curve[-1:]):
            steps = 1 + int(max(abs(bx - ax), abs(by - ay)) / 0.6)
            for k in range(steps):
                x, y = ax + (bx - ax) * k / steps, ay + (by - ay) * k / steps
                for key in [key for key, (_, a, b) in boxes.items() if a < x < a + w and b < y < b + h]:
                    del boxes[key]
    return list(boxes.values())


def _journal(d, labels=(), corner=""):
    series, notes = list(d.data.series), []
    units = list(dict.fromkeys(s.unit for s in series))
    if len(units) > 2:
        _skip(d.data, [s.source[0] for s in series if s.unit in units[2:]])
        series = [s for s in series if s.unit in units[:2]]
        notes.append("文件里有两种以上的单位，一张图最多放左右两条纵轴，其余列没有画。全部列请选「双栏对比版」。")
    size = (89, 66)
    if d.technique and d.technique.equal:                              # equal scales: the page follows the data
        dx, dy = (max(p[k] for s in series for p in s.points) - min(p[k] for s in series for p in s.points) for k in (0, 1))
        size = (89, round(min(110, max(44, 70 * dy / (dx or 1) + 14))))
    box = dict(x=0.5, y=0.5, w=size[0] - 3, h=size[1] - 1)
    many, dual = len(series) > 1, len(units) == 2
    if not many and not corner:
        return size, [d.chart("plot-a", series, box, labels=labels)], notes
    frame, curves = _drawn(d, size, d.chart("plot-a", series, box, labels=labels))
    lines = corner.split("\n") if corner else []
    header = bool(corner) and any(s.suffix for s in series)            # the values stand in the legend, this names them
    name = max(_wide(s.name + s.suffix, LEGEND_PT) for s in series) + 5.5
    tall, legend, spot = len(series) * ROW + 2.8, "none", None
    if many:
        found = [] if dual else _spots(frame, curves, max(name, _wide(corner, 7) if header else 0) + 2.8, tall + (3.6 if header else 0))
        spot = found[0] if found else None
        words = sum(_wide(s.name + s.suffix + (" (right)" if dual else ""), LEGEND_PT) + 8 for s in series)
        legend = "inside-" + spot[0] if spot else "top" if words < frame[1] - frame[0] or dual and len(series) == 2 else "right"
    elements = [d.chart("plot-a", series, box, legend=legend, labels=labels)]
    if corner:
        x = y = None
        anchor = "start"
        if header and spot:
            right = spot[0][1] == "r"
            x, y = frame[1] - 51.4 if right else frame[0] + 1.6, frame[2] + tall - 0.3 if spot[0][0] == "t" else frame[3] - tall - 3.2
            anchor = "end" if right else "start"
        elif header and legend == "right" and _wide(corner, 7) < name + 2:
            x, y = _drawn(d, size, elements[0])[0][1] + 2.1, frame[2] + len(series) * ROW + 1.4
        else:
            if legend in ("top", "right"):
                frame, curves = _drawn(d, size, elements[0])
            elif spot:                                                 # keep clear of the legend as well
                a, b = spot[1:]
                curves.append([(a, b), (a + name + 2.8, b), (a + name + 2.8, b + tall), (a, b + tall), (a, b)])
            free = _spots(frame, curves, max(_wide(t, 7) for t in lines) + 3.2, len(lines) * 3.4 + 2, everywhere=True)
            if free:
                x, y = free[0][1] + 1.6, free[0][2] + 0.8
        if x is None:
            notes.append("图上没有不压线的空位，数值写在这里：" + "；".join(lines) + "。")
        else:
            elements.append(d.text("value-a", corner, x, y, 50, 7, anchor))
    return size, elements, notes


def _compare(d):
    series, notes = d.data.series, []
    n = len(series)
    cols = 1 if n == 1 else 2 if n in (2, 4) else 3 if n <= 9 else 4
    if n == 1:
        notes.append("文件里只有 1 条曲线，没有可对比的分格，按 183 mm 通栏绘制。")
    width, height = 183 / cols, 70 if n == 1 else 62 if cols == 2 else 52
    spans, xs = ([_range([p[k] for p in s.points], pad) for s in series] for k, pad in ((1, 0.05), (0, 0)))
    wide = max(b - a for a, b in xs)
    shared = len({s.unit for s in series}) == 1 and min(b for _, b in xs) - max(a for a, _ in xs) >= 0.8 * wide \
        and max(b - a for a, b in spans) < 20 * min(b - a for a, b in spans)
    limits = dict(yMin=min(a for a, _ in spans), yMax=max(b for _, b in spans)) if shared and n > 1 else None
    if n > 1:
        notes.append("各格使用相同的纵轴范围，高低可以直接比较。" if shared else "各格的坐标范围不同，不能直接比较高低。")
    elements = []
    for i, s in enumerate(series):
        x, y = (i % cols) * width, (i // cols) * height
        elements += [d.text(f"panel-{i}", chr(97 + i), x + 1, y + 0.6, 5, 8, weight="bold"), d.text(f"heading-{i}", s.name, x + 6, y + 0.8, width - 7),
                     d.chart(f"plot-{i}", [s], dict(x=x + 0.5, y=y + 4.6, w=width - 3, h=height - 5.2), limits=limits)]
    return (183, math.ceil(n / cols) * height), elements, notes


def _stack(d, labels=()):
    unit = d.data.series[0].unit
    series = [s for s in d.data.series if s.unit == unit]
    _skip(d.data, [s.source[0] for s in d.data.series if s.unit != unit])
    notes, limits = [], None
    if len(series) == 1:
        notes.append("文件里只有 1 条曲线，叠放后与标准版相同。")
    title = d.titles[unit]
    size = (89, min(170, 58 + 9 * len(series)))
    low, high = ([f(p[1] for p in s.points) for s in series] for f in (min, max))
    step = 1.04 * max([a - b for a, b in zip(high, low[1:])] or [0]) or 1
    if d.technique and d.technique.spectrum:
        how, words = dict(normalize="none", offset_each_series=step, hide=True), " (offset)"
        if d.technique.key not in ("ftir", "uvvis"):                   # counts depend on the run, absorbance does not
            how.update(normalize="max_to_unity", offset_each_series=1.15)
            words = " (normalized, offset)"
            low, high = ([v / (max(abs(a), abs(b)) or 1) for v, a, b in zip(values, low, high)] for values in (low, high))
        d.titles[unit] = _parts(title)[0] + words
        bottom, top = (f(v + i * how["offset_each_series"] for i, v in enumerate(values)) for f, values in ((min, low), (max, high)))
        room = (top - bottom or 1) / (size[1] - 13)                    # data units per mm
        limits = dict(yMin=bottom - 1.2 * room, yMax=top + (4.4 if labels else 1.2) * room)
        if len(series) > 1:
            notes.append("每条曲线先按自身最大绝对值归一，再等距错开：只看峰形和峰位，不看强度高低。" if how["normalize"] != "none"
                         else "各曲线等距错开，没有归一：峰高可以互相比较，纵轴读数没有意义，所以不标刻度。")
    else:
        step = _nice(step)
        how = dict(normalize="none", offset_each_series=step)
        for i, s in enumerate(series[1:], 1):
            s.suffix += f"  (+{i * step:g})"
        if len(series) > 1:
            shown = _parts(title)[1]
            notes.append(f"各曲线没有归一，依次上移 {step:g}{' ' + shown if shown and shown != UNKNOWN else ''}，位移量写在曲线名后。")
    legend = "none" if len(series) == 1 else "inline" if len(series) <= 12 else "right"
    return size, [d.chart("plot-a", series, dict(x=0.5, y=0.5, w=88, h=size[1] - 1), legend=legend, stack=how, labels=labels,
                          limits=limits, tick=6.5 if legend == "inline" else 7)], notes


def _annotated(d):
    labels, corner, notes = measure(d.api, d.data, d.technique, d.titles)
    size, elements, more = _stack(d, labels) if labels and len(d.data.series) > 1 else _journal(d, labels, corner)
    return size, elements, notes + more


# ---------------------------------------------------------------- one value per category

def _cells(table):
    """category, group, value rows for bars and boxes, however the table is laid out."""
    count = len(table.names)
    columns = [table.column(j) for j in range(count)]
    numeric = [_numeric(c) for c in columns]
    texts = [j for j in range(count) if not numeric[j] and any(v not in (None, "") for v in columns[j])]
    errors = [j for j in range(count) if numeric[j] and ERROR_NAME.search(table.names[j])]
    values = [j for j in range(count) if numeric[j] and j not in errors]
    if texts and len(values) > 1:
        values = [j for j in values if not _repeat_id(table, columns, j)]
    if not values:
        fail("没有找到可以画的数值列。")
    axis, own = _long_axis(table, columns, texts, values)
    repeated = not texts or max(len(set(map(str, columns[t]))) for t in texts) <= len(table.rows) / 2
    if axis is not None:
        texts = own
    elif len(values) > 1 and repeated and _runs(columns[values[0]]):
        axis = values[0]
    values = [j for j in values if j != axis]
    if axis is not None and len(set(columns[axis])) > 12:
        fail("这份数据是连续曲线，不适合柱状图或箱线图。请选「标准期刊版」。")
    if texts:                                                          # a time or a temperature is a condition of the row, not its result
        values.sort(key=lambda j: bool(FACTOR.search(table.names[j]) or COMPANION.search(table.names[j])))
    same = [j for j in values if _parts(table.names[j])[1] == _parts(table.names[values[0]])[1]]
    unused, values = [table.names[j] for j in values if j not in same], same     # one axis, one unit
    rows, error = [], errors[0] if len(errors) == 1 and len(values) == 1 else None
    replicate = _replicates([table.names[j] for j in values]) if not texts else {}
    family = {values[k]: name for name, members in replicate.items() for k in members}
    split = len(values) > 1 and not (texts and _numbered([_parts(table.names[j])[0] for j in values]))      # else every column repeats the row
    for i in range(len(table.rows)):
        for j in values:
            v = _number(columns[j][i])
            if v is None:
                continue
            name = family.get(j, _parts(table.names[j])[0])
            words = [str(columns[t][i]) for t in texts if columns[t][i] not in (None, "")]
            if axis is not None:
                if _number(columns[axis][i]) is None:
                    continue
                category, group = f"{_number(columns[axis][i]):g}", " · ".join(words + ([name] if split else []))
            elif words:
                category, group = words[0], " · ".join(words[1:] + ([name] if split else []))
            else:
                category, group = name, ""
            rows.append([category, group, v] + ([_number(columns[error][i])] if error is not None else []))
    levels = list(dict.fromkeys(r[0] for r in rows))
    if own and axis is not None and levels != sorted(levels, key=float):
        rows.sort(key=lambda r: float(r[0]))
    title = table.names[axis] if axis is not None else table.names[texts[0]] if texts else ""
    single = _parts(table.names[values[0]])[0] if len(values) == 1 else None
    units = {_parts(table.names[j])[1] for j in values}
    unit = units.pop() if len(units) == 1 else None
    return rows, title, single, unit, unused + [table.names[j] for j in errors if j != error], \
        error is not None and ERROR_NAME.search(table.names[error])


def _categorical(api, tables, variant, args, source):
    rows, x_title, y_name, y_unit, unused, spread = _cells(tables[0])
    notes, ask = ["单位不同的列不能共用一根纵轴，只画了第一种单位的列。"] if any(not ERROR_NAME.search(u) for u in unused) else [], {}
    words, unit = _parts(x_title)
    x_label = str(args.get("x_label") or "").strip()[:80] or (f"{words} ({pretty(unit)})" if unit else words)
    y_label = str(args.get("y_label") or "").strip()[:80]
    if not y_label:
        y_label = f"{y_name or 'Value'} ({pretty(y_unit)})" if y_unit else y_name or "Value"
        if not y_name:
            ask["y"] = []
    groups = list(dict.fromkeys(r[1] for r in rows))
    cell = {}
    for r in rows:
        cell.setdefault((r[0], r[1]), []).append(r)
    if variant == "box":
        few = [" · ".join(filter(None, k)) for k, v in cell.items() if len(v) < 3]
        if few:
            fail("箱线图每组至少需要 3 个原始观测值，这些组不够：" + "、".join(few[:6]) + "。请上传每次测量的原始值，或选「柱状图 ± 误差」。")
        data = dict(columns=["group", "value"], rows=[[" · ".join(filter(None, r[:2])), r[2]] for r in sorted(rows, key=lambda r: groups.index(r[1]))])
        chart_type, mapping = "box", dict(x="group", y="value")
        notes.append("箱体为四分位，须线到 1.5 倍四分位距，黑点是全部原始数据。")
    else:
        data = dict(columns=["category", "group", "value"] + (["error"] if spread else []), rows=rows)
        chart_type = "bar_grouped" if len(groups) > 1 else "bar"
        mapping = dict(x="category", y="value", **({"group": "group"} if len(groups) > 1 else {}))
    bars = len({r[0] for r in data["rows"]}) * (len(groups) if chart_type == "bar_grouped" else 1)
    names = list(dict.fromkeys(str(r[0]) for r in data["rows"]))
    size = (89, 66) if bars <= 24 and sum(_wide(n, 7) + 1.5 for n in names) < 72 else (183, 80)
    font = "Microsoft Sans Serif, Arial, sans-serif" if re.search("[⁻⁺₀-₉]", x_label + y_label) else "Arial, sans-serif"
    element = api.bcall("data.make_chart_element", data=data, chart_type=chart_type, mapping=mapping,
                        transform=dict(x=0.5, y=0.5, w=size[0] - 1, h=size[1] - 1))
    element["id"], element["style"] = "plot-a", dict(fontFamily=font, fontSizePt=7)
    chart = element["chart"]
    chart["axes"].update(xLabel=x_label, yLabel=y_label)
    chart["presentation"] = dict(plot=dict(axisWidthPt=0.6, tickDirection="in"), axes={a: dict(title=dict(fontSizePt=7.5)) for a in "xy"},
                                 legend=dict(position="none" if chart_type != "bar_grouped" else "top" if len(groups) <= 5 else "right", fontSizePt=6.5))
    if chart_type == "bar_grouped":
        chart["presentation"]["series"] = {f"group|group|s:{g}": dict(stroke=PALETTE[i % len(PALETTE)]) for i, g in enumerate(groups)}
    repeats = {len(v) for v in cell.values()}
    if variant == "bars":
        if spread and repeats == {1}:
            chart["statistics"] = dict(center="mean", spread="SEM" if spread["sem"] else "SD", uncertainty_source="column",
                                       uncertainty_column="error")
            if not (spread["sd"] or spread["sem"]):
                notes.append("误差列没有写明是 SD 还是 SEM，图注里请自行说明。")
        elif min(repeats) >= 2:
            chart["statistics"] = dict(center="mean", spread="SD", uncertainty_source="replicates")
            notes.append(f"柱高为均值，误差棒为样本 SD（n = {'、'.join(str(k) for k in sorted(repeats))}）。")
        else:
            notes.append("文件里没有重复测量或误差列，没有画误差棒。" if repeats == {1} else "部分组只有 1 个值，没有画误差棒。")
    _record(api, chart, source, "table to category rows")
    drawn = dict(x=x_title, series=[dict(name=" · ".join(filter(None, k)), points=len(v)) for k, v in cell.items()])
    return size, [element], notes, ask, drawn, unused, [x_label, y_label]


# ---------------------------------------------------------------- one call

def compose(api, a, variant, paths, record):
    """The finished page and everything the user has to know about it."""
    kind, told, fixed = a.get("kind"), a.get("technique") or None, bool(a.get("fixed"))
    if kind not in KINDS or variant not in VARIANTS or told and told not in T:
        fail("请选择有效的图类和模板。")
    if variant in ("bars", "box") and kind != "general":
        fail("柱状图和箱线图只在「通用图表」里。")
    sheet = a.get("sheet") or None
    tables, technique, source, notes, sheets, shown = read_all(api, kind, paths, sheet, fixed, told)
    warnings, samples, span = [], [], None
    home = next((k for k, (_, keys) in KINDS.items() if technique and technique.key in keys), kind)
    if told and variant not in ("bars", "box"):
        kind = home
    elif home != kind and variant not in ("bars", "box"):
        if kind != "general":
            warnings.append(f"文件表头显示这是{technique.name}数据，不是「{KINDS[kind][0]}」，已归到「{KINDS[home][0]}」并按它的坐标惯例绘制。")
        kind = home
    if kind == "general" and variant in ("stack", "annotated"):
        fail(f"「{VARIANTS[variant]}」要先知道这是哪种测量。请选图的种类，或改用「标准期刊版」「双栏对比版」。")
    if variant in ("bars", "box"):
        if len(paths) > 1:
            fail("柱状图和箱线图一次只能用一个数据文件。请把各组数据放在同一张表里。")
        technique = None
        size, elements, more, ask, drawn, unused, titles = _categorical(api, tables, variant, a, source if record else None)
        notes += more
    else:
        data = arranged(paths, sheet, tables, technique, kind, len(paths) == 1 and variant != "compare")
        if data.categorical:
            fail("这份数据是按类别分组的数值，没有连续横轴。" + ("请选「柱状图 ± 误差」或「箱线图 + 数据点」。" if kind == "general"
                 else "请在「通用图表」里选柱状图或箱线图。"))
        if technique is T["cv"] and not source.instrument and all(_one_way(s.points) for s in data.series):
            technique = T["lsv"]                                       # a single sweep has no return branch
        samples, span = choose(data, technique, a, 12 if variant == "compare" else 24)
        x, by_unit, ask, more = axis_titles(data, technique, a)
        if technique is None and not (fixed and kind == "general") and re.fullmatch(r"(?:x|col1|a|横坐标|横轴)?", data.x_name, re.I) and not a.get("x_label"):
            ask["technique"] = [dict(key=t.key, name=t.name) for t in T.values() if t.key in (KINDS[kind][1] or T) and t.key != "lsv"]
        warnings += more
        drawn = dict(x=data.x_name, series=[dict(name=s.name, points=len(s.points)) for s in data.series])
        drawing = Drawing(api, data, technique, x, by_unit, source if record else None)
        size, elements, more = dict(journal=_journal, compare=_compare, stack=_stack, annotated=_annotated)[variant](drawing)
        titles, notes, unused = [x, *by_unit.values()], notes + data.notes + more, data.unused
        if str(a.get("y_label") or "").strip()[:80] not in ("", *titles):
            notes.append(f"这种画法的读数不再是原来的单位，纵轴标题写成了「{titles[1]}」。")
        drawn["series"] = [s for s in drawn["series"] if not any(s["name"] == q.name and q.source[0] in unused for q in data.series)]
        if "?" in {s.spread for s in data.series if s.errors}:
            notes.append("误差列没有写明是 SD 还是 SEM，图注里请自行说明。")
    doc = api.tool_figure_create(dict(width_mm=size[0], height_mm=size[1], dpi=300, title=paths[0].stem))["doc"]
    doc["elements"] = elements
    doc["meta"]["quick_figure"] = dict(kind=kind, variant=variant, technique=technique.key if technique else None,
                                       **{k: a[k] for k in ("samples", "x_range") if a.get(k)})
    return doc, dict(kind=kind, template=dict(kind=kind, variant=variant, name=VARIANTS[variant], technique=technique.name if technique else "",
                                              width_mm=size[0], height_mm=size[1]),
                     titles=titles, ask=ask, drawn=drawn, samples=samples, x_span=span, unused=unused, notes=notes, warnings=warnings, sheets=sheets, sheet=shown)


def preview(api, a):
    """SVG of each asked template, or the reason why the data do not suit it. Writes nothing."""
    paths, shown = [Path(p) for p in a["paths"]], {}
    for variant in a["variants"]:
        try:
            doc, reply = compose(api, a, variant, paths, False)
            shown[variant] = dict(reply, svg=api._render_svg(doc))
        except ValueError as exc:
            shown[variant] = dict(error=str(exc))
    return dict(ok=True, previews=shown)


def build(api, a):
    if a.get("variants"):
        return preview(api, a)
    variant, paths = a.get("variant"), [Path(p) for p in a["paths"]]
    doc, reply = compose(api, a, variant, paths, True)
    root, name, n = Path(a["output_root"]), VARIANTS[variant], 1
    while (root / name).exists():                                      # a changed title is a new figure, the old one stays
        n += 1
        name = f"{VARIANTS[variant]}-{n}"
    result = api.tool_figure_export_bundle(dict(
        doc=doc, output_directory=str(root / name), input_source=[dict(path=str(p)) for p in paths],
        output_contract=dict(formats=["svg", "pdf", dict(format="png", dpi=300)]), case_id=f"{reply['kind']}-{variant}", layout_draft=True))
    if result["errors"]:
        fail("；".join(str(e.get("error") or e.get("fatal")) for e in result["errors"])[:500])
    layout = next((c for c in result["checks"] if c.get("name") == "rendered_layout"), {})
    reply["warnings"] += [str(m) for m in layout.get("issues", [])]
    return dict(reply, ok=True, status="ready_for_review", output_directory=result["output_directory"],
                delivery_files=sorted(Path(x["path"]).name for x in result["artifacts"]))
