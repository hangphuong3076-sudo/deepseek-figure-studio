"""Import user-exported GCMSsolution candidate tables, without identification."""
import base64
import binascii
import csv
from datetime import date, datetime, time
import hashlib
import io
import math
from pathlib import Path, PureWindowsPath
import posixpath
import re
from time import perf_counter
import unicodedata
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from . import chem


MAX_BYTES = 50 * 1024 * 1024
MAX_WORKSHEET_BYTES = 50 * 1024 * 1024
MAX_WORKSHEET_CELLS = 2_000_000  # Bounding rectangle, including empty row/column gaps.
MAX_DUPLICATE_DETAILS = 100
SOURCE_LABEL = "GCMSsolution NIST 检索结果（用户导出）"
AREA_NOTE = "峰面积百分比不等于质量百分比或浓度；未使用响应因子"
MW_TOLERANCE = 1.0  # 经验默认值：兼容整数名义质量/平均分子量，非鉴定阈值。
DUPLICATE_RT_TOLERANCE_MIN = 0.002  # 经验默认值：提示相邻/重叠积分，不判定化学身份。
_ALIASES = {
    "rt_min": ("保留时间", "保留时间min", "保留时间分钟", "rt", "rtime", "rettime", "retentiontime", "retentiontimemin", "rettimemin", "rtmin"),
    "area": ("峰面积", "面积", "area", "peakarea"),
    "area_pct": ("峰面积%", "面积%", "area%", "areapct", "areaof%", "%area"),
    "height": ("峰高", "height", "peakheight"),
    "height_pct": ("峰高%", "height%", "heightpct", "%height"),
    "formula": ("化学式", "分子式", "formula", "molecularformula"),
    "name": ("name", "compound", "compoundname", "compname"),
    "name_zh": ("化学名", "中文名", "中文名称"),
    "mw": ("分子量", "mw", "molweight", "molecularweight"),
    "category": ("类别", "分类", "category", "class"),
    "cas": ("cas", "cas#", "casno", "casnumber"),
    "similarity": ("si", "similarity", "similarityindex", "相似度", "相似度%", "sim", "match",
                   "si%", "similarity%", "similarityindex%", "si0-100", "si0-1", "si0-999",
                   "similarity0-100", "similarity0-1", "similarity0-999"),
}
_NUMERIC = {"rt_min", "area", "area_pct", "height", "height_pct", "mw", "similarity"}
SIMILARITY_SCALES = {"0-1": 1, "0-100": 100, "0-999": 999}


def _normal(value):
    return re.sub(r"[\s._()（）:：]", "", unicodedata.normalize("NFKC", str(value or "")).lower())


_FIELDS = {alias: key for key, aliases in _ALIASES.items() for alias in aliases}


def similarity_scale(values, column=None):
    """Keep scores in source units; range inference is explicitly provisional."""
    header = _normal(column)
    for scale in ("0-999", "0-100", "0-1"):
        if scale in header:
            return scale, False
    if "%" in header:
        return "0-100", False
    values = [v for v in values if v is not None]
    if not values:
        return None, True
    maximum = max(values)
    if maximum > 100:
        return "0-999", False
    return ("0-1" if maximum <= 1 else "0-100"), True


def _rt_header(value):
    text = _normal(value)
    return _FIELDS.get(text) == "rt_min" or "保留时间" in text or "retentiontime" in text or "rettime" in text


def _empty(value):
    return value is None or isinstance(value, str) and not value.strip()


def _number(value):
    if _empty(value) or isinstance(value, bool):
        return None
    try:
        result = float(str(value).strip().replace(",", "").rstrip("%"))
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _json_cell(value):
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value if value is None or isinstance(value, (str, int, float, bool)) else str(value)


def _formula_warning(peak):
    if not peak["formula"]:
        return None
    try:
        formula = peak["formula"]
        # Use the shared parser/isotope data, keeping the original cell untouched.
        mono, average = chem.monoisotopic_mass(formula), chem.average_mass(formula)
        if peak["mw"] is not None and min(abs(peak["mw"] - mono), abs(peak["mw"] - average)) > MW_TOLERANCE:
            return "第 %d 行：分子式 %s 与分子量 %g 不一致（计算单同位素 %.4f、平均 %.4f；经验默认值容差 1 Da），原文保留" % (
                peak["row"], formula, peak["mw"], mono, average)
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        return "第 %d 行：分子式 %s 无法解析（%s），原文保留" % (peak["row"], peak["formula"], exc)
    return None


def _possible_duplicates(peaks):
    ordered = sorted(peaks, key=lambda peak: (peak["rt_min"], peak["row"]))
    pairs, total, right = [], 0, 0
    for i, first in enumerate(ordered):
        right = max(right, i + 1)
        while (right < len(ordered) and ordered[right]["rt_min"] - first["rt_min"]
               <= DUPLICATE_RT_TOLERANCE_MIN + 1e-12):
            right += 1
        total += right - i - 1
        # Count the whole window without enumerating its quadratic number of pairs.
        for j in range(i + 1, min(right, i + 1 + MAX_DUPLICATE_DETAILS - len(pairs))):
            second = ordered[j]
            a, b = sorted((first, second), key=lambda peak: peak["row"])
            pair = {
                "row_a": a["row"], "row_b": b["row"],
                "rt_min_a": a["rt_min"], "rt_min_b": b["rt_min"], "delta_rt_min": abs(a["rt_min"] - b["rt_min"]),
                "area_a": a["area"], "area_b": b["area"],
                "area_pct_a": a["area_pct"], "area_pct_b": b["area_pct"],
                "area_pct_computed_a": a["area_pct_computed"], "area_pct_computed_b": b["area_pct_computed"],
                "name_a": a["name"], "name_b": b["name"],
            }
            pairs.append(pair)
    return sorted(pairs, key=lambda pair: (pair["row_a"], pair["row_b"])), total


def _sheet(sheet, rows):
    header = None
    for row_number, row in enumerate(rows, 1):
        if any(_rt_header(cell) for cell in row):
            header = (row_number, row)
            break
    if header is None:
        return None, "未检测到保留时间列，不作为单次运行峰表导入"
    header_number, labels = header
    rt_columns = [i for i, cell in enumerate(labels) if _rt_header(cell)]
    if len(rt_columns) != 1:
        return None, "检测到 %d 个保留时间列，属于汇总/多运行表；本轮不进行跨运行对齐" % len(rt_columns)
    mapping, extra, columns, warnings = {}, {}, {}, []
    hit_column = next((i for i, label in enumerate(labels)
                       if _normal(label) in ("hit", "hit#", "hitno", "hitnumber")), None)
    for i, label in enumerate(labels):
        key = _FIELDS.get(_normal(label))
        if i == rt_columns[0] and key != "rt_min":
            return None, "保留时间列含条件/未知单位，无法确认为单次运行的分钟 RT"
        if key and key not in mapping:
            mapping[key] = i
            columns[key] = str(label)
        else:
            extra[i] = (str(label) if not _empty(label) else "column_%d" % (i+1))
            if key:
                warnings.append("重复列 %s（第 %d 列）保存在 extra" % (label, i+1))
    peaks = []
    similarity_percent = False
    for row_number, row in enumerate(rows, header_number + 1):
        if all(_empty(v) for v in row):
            continue
        if (row and isinstance(row[0], str) and re.fullmatch(r"\s*\[[^\]]+\]\s*", row[0])
                and all(_empty(v) for v in row[1:])):
            warnings.append("第 %d 行开始其他分节，后续内容未作为峰表读取" % row_number)
            break
        if any(_rt_header(v) for v in row):
            warnings.append("第 %d 行出现重复表头，已跳过；请核对该工作表是否拼接多张表" % row_number)
            continue
        cells = {key: row[i] if i < len(row) else None for key, i in mapping.items()}
        # Long-form hit tables repeat a peak per candidate; import only Hit #1.
        if hit_column is not None:
            hit = row[hit_column] if hit_column < len(row) else None
            match = re.fullmatch(r"(?:hit\s*#?\s*)?(\d+)", str(hit or "").strip(), re.I)
            if not match or int(match[1]) != 1:
                warnings.append("第 %d 行 Hit # 非 1 或无效，未作为独立积分峰导入" % row_number)
                continue
        rt = _number(cells.get("rt_min"))
        if rt is None or rt < 0:
            warnings.append("第 %d 行保留时间缺失或无效，已跳过（可能为合计/备注行）" % row_number)
            continue
        peak = {key: None for key in _ALIASES}
        peak.update({"row": row_number, "extra": {}})
        for key, value in cells.items():
            if key in _NUMERIC:
                if key == "similarity" and isinstance(value, str) and value.strip().endswith("%"):
                    similarity_percent = True
                numeric = _number(value)
                if not _empty(value) and (numeric is None or numeric < 0):
                    warnings.append("第 %d 行 %s 不是非负有限数值，置为 null；原值保存在 extra" % (row_number, columns[key]))
                    peak["extra"][columns[key]] = _json_cell(value)
                    numeric = None
                peak[key] = numeric
            else:
                peak[key] = None if _empty(value) else str(value)
        for i, value in enumerate(row):
            if i not in mapping.values() and not _empty(value):
                label = extra.get(i, "column_%d" % (i+1))
                if label in peak["extra"]:
                    label += "@%d" % (i+1)
                peak["extra"][label] = _json_cell(value)
        warning = _formula_warning(peak)
        if warning:
            warnings.append(warning)
        peaks.append(peak)
    total_area = math.fsum(p["area"] for p in peaks if p["area"] is not None)
    column = columns.get("similarity")
    scale, ambiguous = similarity_scale([p["similarity"] for p in peaks],
                                         (column + "%") if column and similarity_percent else column)
    for peak in peaks:
        score = peak["similarity"]
        if score is not None and score > SIMILARITY_SCALES.get(scale, 999):
            warnings.append("第 %d 行相似度超出 %s，置为 null；原值保存在 extra" % (peak["row"], scale))
            peak["extra"][column] = score
            peak["similarity"] = None
        peak["si"] = peak["similarity"]  # Compatibility with the phase-2 import contract.
    if column and ambiguous:
        warnings.append("相似度尺度有歧义：按数值范围暂定 %s；低分 0–100/0–999 也可能落在此范围，请核对导出尺度并显式设置 run.similarity_scale" % (scale or "未知（全空）"))
    if column:
        warnings.append("相似度为谱库匹配分数（%s），不代表鉴定概率；原值保留，未换算" % (scale or "尺度未知"))
    for peak in peaks:
        peak["area_pct_computed"] = peak["area"] / total_area * 100 if total_area > 0 and peak["area"] is not None else None
    possible_duplicates, duplicate_total = _possible_duplicates(peaks)
    for pair in possible_duplicates:
        def show_pct(reported, computed):
            if reported is not None:
                return "%g%%（报告）" % reported
            return "%g%%（计算）" % computed if computed is not None else "未提供"
        warnings.append(
            "可能重复/重叠积分：第 %d 行（RT %.3f min，area=%s，area_pct=%s）与第 %d 行（RT %.3f min，area=%s，area_pct=%s）；"
            "经验默认值 RT 容差≤0.002 min，均保留；top-N 可能将拆分峰重复计数" %
            (pair["row_a"], pair["rt_min_a"], "%g" % pair["area_a"] if pair["area_a"] is not None else "未提供", show_pct(pair["area_pct_a"], pair["area_pct_computed_a"]),
             pair["row_b"], pair["rt_min_b"], "%g" % pair["area_b"] if pair["area_b"] is not None else "未提供", show_pct(pair["area_pct_b"], pair["area_pct_computed_b"])))
    omitted = duplicate_total - len(possible_duplicates)
    if omitted:
        warnings.append("可能重复/重叠积分共 %d 对，仅展示 %d 对明细，省略 %d 对；全部 %d 个峰行均保留，未自动去重" %
                        (duplicate_total, len(possible_duplicates), omitted, len(peaks)))
    if not peaks:
        return None, "检测到保留时间表头，但没有有效峰行"
    if column:
        columns["si"] = column
    return {"sheet": sheet, "run_label": sheet, "columns": columns, "peaks": peaks,
            "similarity_column": column, "similarity_scale": scale if column else None,
            "similarity_scale_ambiguous": ambiguous if column else False,
            "warnings": warnings, "possible_duplicates": possible_duplicates,
            "duplicate_diagnostics": {"total_pairs": duplicate_total, "detailed_pairs": len(possible_duplicates),
                                      "omitted_pairs": omitted, "truncated": bool(omitted),
                                      "detail_limit": MAX_DUPLICATE_DETAILS}}, None


def _text_rows(raw):
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        for encoding in ("utf-8-sig", "gb18030"):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError("峰表文本编码无效；请导出 UTF-8、GBK 或带 BOM 的 UTF-16 表格")
    if any(re.match(r"^\s*\[[^\]]+\]\s*$", line) for line in text.splitlines()):
        raise ValueError("暂不支持带 [MC Peak Table]/[Peak Table] 等分节的 GCMSsolution ASCII 文件（布局未验证）；请导出普通分隔表或 Excel")
    # Prefer a header line: preamble comments must not determine the delimiter.
    for line_number, line in enumerate(text.splitlines(), 1):
        for delimiter in ("\t", ",", ";"):
            try:
                cells = next(csv.reader([line], delimiter=delimiter))
            except csv.Error as exc:
                raise ValueError("峰表 CSV 第 %d 行格式错误：字段过长或引号格式无效" % line_number) from exc
            if len(cells) > 1 and any(_rt_header(v) for v in cells):
                return _strict_csv_rows(text, delimiter)
    raise ValueError("文本中未找到可识别表头；仅支持制表符、逗号或分号分隔峰表")


def _strict_csv_rows(text, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    while True:
        start_line = reader.line_num + 1
        try:
            yield next(reader)
        except StopIteration:
            return
        except csv.Error as exc:
            raise ValueError("峰表 CSV 第 %d 行格式错误（记录起始于第 %d 行）：引号未闭合、闭合引号后有非法字符或字段过长" %
                             (max(reader.line_num, start_line), start_line)) from exc


def _check_sheet_bounds(sheet, rows, columns):
    if not (0 <= rows <= 1_048_576 and 0 <= columns <= 16_384):
        raise ValueError("工作表 %s 行列范围无效：%d 行 × %d 列，超出 Excel 上限" % (sheet, rows, columns))
    if rows * columns > MAX_WORKSHEET_CELLS:
        raise ValueError("工作表 %s 行×列工作量超限：%d × %d > %d（含空行空列）；请缩小工作表范围后导入" %
                         (sheet, rows, columns, MAX_WORKSHEET_CELLS))


def _check_worksheet_xml(archive, target, sheet):
    from openpyxl.utils.cell import coordinate_to_tuple, range_boundaries
    if archive.getinfo(target).file_size > MAX_WORKSHEET_BYTES:
        raise ValueError("工作表 %s 解压后大小超过 50 MiB；请拆分工作表后导入" % sheet)
    rows = columns = current_row = current_column = 0
    declared = None
    has_sheet_data = False
    stack = []
    with archive.open(target) as source:
        for event, element in ET.iterparse(source, events=("start", "end")):
            tag = element.tag.rsplit("}", 1)[-1]
            if event == "start":
                if not stack and element.tag != "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}worksheet":
                    raise ValueError("工作表 %s XML 根节点无效，文件结构损坏" % sheet)
                stack.append(element)
                if tag == "sheetData":
                    has_sheet_data = True
                elif tag == "dimension":
                    try:
                        left, top, columns, rows = range_boundaries(element.attrib["ref"])
                        if left is None or top is None or left < 1 or top < 1 or left > columns or top > rows:
                            raise ValueError
                    except (KeyError, TypeError, ValueError) as exc:
                        raise ValueError("工作表 %s 声明范围无效" % sheet) from exc
                    declared = rows, columns
                elif tag == "row":
                    try:
                        current_row = int(element.get("r", current_row + 1))
                    except ValueError as exc:
                        raise ValueError("工作表 %s 行号无效" % sheet) from exc
                    current_column = 0
                    if current_row < 1:
                        raise ValueError("工作表 %s 行号无效" % sheet)
                    rows = max(rows, current_row)
                elif tag == "c":
                    ref = element.get("r")
                    try:
                        cell_row, current_column = coordinate_to_tuple(ref) if ref else (current_row, current_column + 1)
                    except (TypeError, ValueError) as exc:
                        raise ValueError("工作表 %s 单元格坐标无效" % sheet) from exc
                    if cell_row != current_row or cell_row < 1 or current_column < 1:
                        raise ValueError("工作表 %s 单元格坐标与行号不一致" % sheet)
                    rows, columns = max(rows, cell_row), max(columns, current_column)
                _check_sheet_bounds(sheet, rows, columns)
            else:
                stack.pop()
                element.clear()
                if stack:
                    stack[-1].remove(element)
    if not has_sheet_data:
        raise ValueError("工作表 %s 缺少 sheetData 数据节点，文件结构损坏" % sheet)
    if declared and (rows > declared[0] or columns > declared[1]):
        raise ValueError("工作表 %s 声明范围未覆盖实际单元格，文件结构损坏" % sheet)


def _check_xlsx(raw):
    # openpyxl silently omits declared sheets whose relationship/payload is missing.
    with ZipFile(io.BytesIO(raw)) as archive:
        payloads = set(archive.namelist())
        types = ET.fromstring(archive.read("[Content_Types].xml"))
        workbook_types = {
            "application/vnd.openxmlformats-officedocument.spreadsheetml.%s.main+xml" % kind
            for kind in ("sheet", "template")}
        workbook_types.update("application/vnd.ms-excel.%s.macroEnabled.main+xml" % kind
                              for kind in ("sheet", "template"))
        parts = [e.get("PartName", "").lstrip("/") for e in types if e.get("ContentType") in workbook_types]
        if len(parts) != 1:
            raise ValueError("Excel 文件工作簿声明缺失或重复，文件结构损坏")
        workbook = parts[0]
        folder, name = posixpath.split(workbook)
        declarations = ET.fromstring(archive.read(workbook))
        sheets = declarations.findall("{*}sheets/{*}sheet")
        if declarations.tag != "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}workbook" or not sheets:
            raise ValueError("Excel 工作簿缺少有效工作表声明，文件结构损坏")
        relationships = ET.fromstring(archive.read(posixpath.join(folder, "_rels", name + ".rels")))
        rels = {e.get("Id"): e for e in relationships}
        if len(rels) != len(relationships):
            raise ValueError("Excel 工作簿关系声明重复，文件结构损坏")
        seen = set()
        for sheet in sheets:
            label = sheet.get("name", "未命名")
            rid = sheet.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
            rel = rels.get(rid)
            if rel is None or rel.get("TargetMode") == "External" or not rel.get("Target"):
                raise ValueError("工作表 %s 关系或数据文件缺失，文件结构损坏" % label)
            kind = rel.get("Type", "").rsplit("/", 1)[-1]
            if kind not in ("worksheet", "chartsheet"):
                raise ValueError("工作表 %s 关系类型无效，文件结构损坏" % label)
            target = posixpath.normpath(posixpath.join(folder, rel.get("Target")))
            target = target.lstrip("/")
            if target in seen or target not in payloads:
                raise ValueError("工作表 %s 数据文件缺失或被重复引用，文件结构损坏" % label)
            seen.add(target)
            if rel.get("Type", "").endswith("/worksheet"):
                _check_worksheet_xml(archive, target, label)


def import_table(raw, file_name):
    started = perf_counter()
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("峰表文件不能为空且不得超过 50 MiB")
    file_name = PureWindowsPath(str(file_name or "").replace("/", "\\")).name
    suffix = Path(file_name).suffix.lower()
    runs, skipped = [], []

    def consume(sheet, rows):
        run, reason = _sheet(sheet, iter(rows))
        if run:
            runs.append(run)
        else:
            skipped.append({"sheet": sheet, "reason": reason})

    try:
        if suffix == ".xlsx":
            import openpyxl
            _check_xlsx(raw)
            wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            try:
                for ws in wb:
                    _check_sheet_bounds(ws.title, ws.max_row or 0, ws.max_column or 0)
                    consume(ws.title, ws.iter_rows(values_only=True))
            finally:
                wb.close()
        elif suffix == ".xls":
            import xlrd
            wb = xlrd.open_workbook(file_contents=raw, on_demand=True)
            try:
                for ws in wb.sheets():
                    _check_sheet_bounds(ws.name, ws.nrows, ws.ncols)
                    consume(ws.name, (ws.row_values(i) for i in range(ws.nrows)))
            finally:
                wb.release_resources()
        elif suffix in (".csv", ".txt"):
            rows = _text_rows(raw)
            consume(Path(file_name).stem, rows)
            for _ in rows:  # Validate even trailing records after a legitimately skipped table.
                pass
        else:
            raise ValueError("峰表仅支持 .xlsx/.xls/.csv/.txt")
    except ImportError as exc:
        raise ValueError("缺少峰表读取依赖：%s" % exc.name) from exc
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("峰表文件解析失败：%s" % exc) from exc
    warnings = [AREA_NOTE, "名称仅为用户导出的谱库候选，未经本系统重新鉴定"]
    return {"workbook": {"file_name": file_name, "sha256": hashlib.sha256(raw).hexdigest()},
            "runs": runs, "skipped_sheets": skipped,
            "summary": {"template": "gcms-peak-table-import", "engine_version": "gcms-tables/1.0",
                        "source_label": SOURCE_LABEL, "identification_status": "用户导出的谱库候选，非本系统鉴定",
                        "area_pct_basis": "area_pct 为文件原值；area_pct_computed = 本工作表有效峰行 area / Σ area × 100，由本系统计算，非仪器报告值",
                        "area_pct_note": AREA_NOTE,
                        "parameters": {"formula_mw_tolerance_da": MW_TOLERANCE},
                        "defaults_basis": "经验默认值：分子式/MW 检查容差 1 Da、重复 RT 提示容差 0.002 min，均只提示，不修正原文",
                        "counts": {"runs": len(runs), "peaks": sum(len(r["peaks"]) for r in runs),
                                   "skipped_sheets": len(skipped), "run_warnings": sum(len(r["warnings"]) for r in runs),
                                   "possible_duplicate_pairs": sum(r["duplicate_diagnostics"]["total_pairs"] for r in runs),
                                   "possible_duplicate_pairs_detailed": sum(len(r["possible_duplicates"]) for r in runs),
                                   "possible_duplicate_pairs_omitted": sum(r["duplicate_diagnostics"]["omitted_pairs"] for r in runs)},
                        "warnings": warnings, "timings": {"total_s": perf_counter() - started}}}


def import_request(body):
    if not isinstance(body, dict):
        raise ValueError("峰表请求体必须是 JSON 对象")
    path = body.get("path")
    if path is not None:
        if set(body) != {"path"} or not isinstance(path, str) or not path:
            raise ValueError("峰表 path 请求只接受非空本地文件路径")
        try:
            with Path(path).open("rb") as stream:
                raw = stream.read(MAX_BYTES + 1)
        except OSError as exc:
            raise ValueError("无法读取峰表文件：%s" % exc) from exc
        return import_table(raw, Path(path).name)
    if set(body) != {"file_name", "data_base64"} or not isinstance(body.get("file_name"), str) or not isinstance(body.get("data_base64"), str):
        raise ValueError("峰表请求需要 path，或 file_name 与 data_base64")
    if len(body["data_base64"]) > 4 * ((MAX_BYTES + 2) // 3):
        raise ValueError("峰表文件不得超过 50 MiB")
    try:
        raw = base64.b64decode(body["data_base64"], validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("峰表 data_base64 编码无效") from exc
    return import_table(raw, body["file_name"])
