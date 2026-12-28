# -*- coding: utf-8 -*-
"""受限的 Excel 表格读取；不计算公式，不执行宏，也不加载外部工作簿。

简单的单表 xlsx 直接读 OOXML，其余 xlsx/xlsm 用 openpyxl read_only + data_only 并核对实际范围、公式位置及
缓存错误。旧 xls 只能取得 BIFF 中存储的结果，xlrd 无法区分缺缓存与普通空白；
datetime 编号只有被 xlrd 识别为日期格式时才转成 ISO。所有 header_row 均为 1 起始，
sheet 索引为 0 起始。sheets 是工作表名称数组，rows 是等长、可 JSON 编码的数组。
"""

from __future__ import annotations

import base64
import binascii
import datetime as _datetime
import hashlib
import io
import json
import math
import re
import xml.etree.ElementTree as ET
import zipfile
from decimal import Decimal
from pathlib import Path, PurePosixPath

MAX_WORKBOOK_BYTES = 20 * 1024 * 1024
MAX_SHEETS = 100
MAX_HEADER_ROW = 10000
MAX_DATA_ROWS = 50000
MAX_COLUMNS = 256
MAX_CELLS = 500000
MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 4096
MAX_ZIP_RATIO = 200.0
FORMULA_NOTICE_LIMIT = 50
SUPPORTED_EXTENSIONS = (".xlsx", ".xlsm", ".xls")

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_CELL_REFERENCE = re.compile(r"^([A-Z]{1,3})([1-9][0-9]*)$")
_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_VALUE_TAG = _MAIN + "v"
_CELL_TAG = _MAIN + "c"


class SpreadsheetError(ValueError):
    """可供 GUI 或 MCP 直接呈现的中文工作簿错误。"""


def _notice(code, message, details=None):
    item = {"code": code, "message": message}
    if details is not None:
        item["details"] = details
    return item


def _load_bytes(path, data_base64, file_name):
    if path is not None and data_base64 is not None:
        raise SpreadsheetError("path 与 data_base64 只能提供一个")
    if path is None and data_base64 is None:
        raise SpreadsheetError("必须提供本机工作簿 path 或 data_base64")
    if file_name is not None and (not isinstance(file_name, str) or not file_name.strip()):
        raise SpreadsheetError("file_name 必须是非空文件名")
    supplied_name = file_name.strip() if isinstance(file_name, str) else None
    if path is not None:
        if not isinstance(path, (str, Path)) or not str(path).strip():
            raise SpreadsheetError("path 必须是非空的本机工作簿路径")
        source = Path(path).expanduser()
        try:
            if not source.is_file():
                raise SpreadsheetError("工作簿文件不存在：%s" % source)
            size = source.stat().st_size
            if size > MAX_WORKBOOK_BYTES:
                raise SpreadsheetError(
                    "工作簿过大：不得超过 %d MiB" % (MAX_WORKBOOK_BYTES // 1048576))
            raw = source.read_bytes()
        except SpreadsheetError:
            raise
        except OSError as exc:
            raise SpreadsheetError("无法读取工作簿文件：%s" % exc) from exc
        name = supplied_name or source.name
    else:
        if not isinstance(data_base64, str) or not data_base64:
            raise SpreadsheetError("data_base64 必须是非空 Base64 字符串")
        max_chars = 4 * ((MAX_WORKBOOK_BYTES + 2) // 3)
        if len(data_base64) > max_chars + 4:
            raise SpreadsheetError(
                "工作簿过大：解码后不得超过 %d MiB" % (MAX_WORKBOOK_BYTES // 1048576))
        try:
            raw = base64.b64decode(data_base64.encode("ascii"), validate=True)
        except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
            raise SpreadsheetError("data_base64 不是合法的 Base64 工作簿数据") from exc
        name = supplied_name or "workbook.xlsx"
    if not raw:
        raise SpreadsheetError("工作簿内容为空")
    if len(raw) > MAX_WORKBOOK_BYTES:
        raise SpreadsheetError(
            "工作簿过大：不得超过 %d MiB" % (MAX_WORKBOOK_BYTES // 1048576))
    return raw, name


def _format_for(raw, file_name):
    suffix = Path(file_name).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise SpreadsheetError(
            "不支持的工作簿扩展名 %s；仅支持 .xlsx、.xlsm、.xls，不支持 .xlsb"
            % (suffix or "（无扩展名）"))
    if suffix == ".xls":
        if not raw.startswith(_OLE_MAGIC):
            raise SpreadsheetError(
                ".xls 扩展名与内容不符：必须是 OLE2 BIFF 工作簿，不能改名将 CSV 等内容当作 Excel")
        return "xls"
    if raw.startswith(_OLE_MAGIC):
        raise SpreadsheetError(
            "%s 文件是 OLE 容器，可能已加密；不支持加密工作簿或仅修改扩展名的文件" % suffix)
    if not raw.startswith(b"PK"):
        raise SpreadsheetError(
            "%s 扩展名与内容不符：必须是 ZIP/XML 工作簿，不能按 CSV 或未知二进制猜测" % suffix)
    return suffix.lstrip(".")


def _check_archive(raw):
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = archive.infolist()
            if len(members) > MAX_ARCHIVE_MEMBERS:
                raise SpreadsheetError("工作簿 ZIP 成员过多，已停止解析")
            names = {member.filename for member in members}
            if "[Content_Types].xml" not in names or "xl/workbook.xml" not in names:
                raise SpreadsheetError("ZIP 内容不是有效的 xlsx/xlsm 工作簿")
            total = 0
            compressed = 0
            for member in members:
                normalized = member.filename.replace("\\", "/")
                if (normalized.startswith("/") or
                        ".." in PurePosixPath(normalized).parts):
                    raise SpreadsheetError("工作簿 ZIP 包含不安全的路径")
                if member.flag_bits & 0x1:
                    raise SpreadsheetError("工作簿 ZIP 含加密成员，不支持加密工作簿")
                if member.file_size < 0 or member.compress_size < 0:
                    raise SpreadsheetError("工作簿 ZIP 的长度字段无效")
                total += member.file_size
                compressed += member.compress_size
                if total > MAX_ARCHIVE_BYTES:
                    raise SpreadsheetError(
                        "工作簿解压后超过 %d MiB，已停止解析"
                        % (MAX_ARCHIVE_BYTES // 1048576))
                if (member.file_size > 65536 and
                        member.file_size / max(1, member.compress_size) > MAX_ZIP_RATIO):
                    raise SpreadsheetError("工作簿 ZIP 压缩比异常，可能为压缩炸弹，已停止解析")
            if total > 65536 and total / max(1, compressed) > MAX_ZIP_RATIO:
                raise SpreadsheetError("工作簿 ZIP 总压缩比异常，可能为压缩炸弹，已停止解析")
            return names
    except zipfile.BadZipFile as exc:
        raise SpreadsheetError("工作簿 ZIP 已损坏或格式无效") from exc


class WorksheetSelectionError(SpreadsheetError):
    """The named worksheet could not be bound to one visible data sheet."""

    def __init__(self, message, candidates):
        super().__init__(message)
        self.candidates = candidates


def _select_sheet(names, sheet, *, visible=None):
    if not names:
        raise SpreadsheetError("工作簿不含工作表")
    if len(names) > MAX_SHEETS:
        raise SpreadsheetError("工作表超过 %d 个上限" % MAX_SHEETS)
    if visible is not None:
        # A paired calculation must never use tab order as a sample identity.
        # Resolve against the same workbook bytes that will be parsed below.
        if sheet is None and len(visible) == 1:
            return visible[0]
        if sheet is not None and sheet in visible and names.count(sheet) == 1:
            return sheet
        if sheet is not None:
            message = f"指定工作表「{sheet}」不存在、已隐藏或不是唯一可见的数据表"
        elif visible:
            message = "工作簿有多个可见数据表，请明确工作表名称"
        else:
            message = "工作簿没有可确认的可见数据表，请核对源文件"
        raise WorksheetSelectionError(message, visible)
    if sheet is None or sheet == "":
        return names[0]
    if isinstance(sheet, bool):
        raise SpreadsheetError("sheet 必须是工作表名称或从 0 开始的索引")
    if isinstance(sheet, int):
        if 0 <= sheet < len(names):
            return names[sheet]
        raise SpreadsheetError("工作表索引超出范围：%d" % sheet)
    if isinstance(sheet, str):
        if sheet in names:
            return sheet
        raise SpreadsheetError("找不到工作表：%s" % sheet)
    raise SpreadsheetError("sheet 必须是工作表名称或从 0 开始的索引")


def _header_number(header_row):
    if header_row is None:
        return 1
    if isinstance(header_row, bool) or not isinstance(header_row, int):
        raise SpreadsheetError("header_row 必须是从 1 开始的整数行号，不能是布尔值")
    if header_row < 1 or header_row > MAX_HEADER_ROW:
        raise SpreadsheetError("header_row 必须在 1 到 %d 之间" % MAX_HEADER_ROW)
    return header_row


def _column_letter(number):
    result = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _duration_iso(value):
    micros = round(value.total_seconds() * 1000000)
    sign = "-" if micros < 0 else ""
    micros = abs(micros)
    days, micros = divmod(micros, 86400000000)
    hours, micros = divmod(micros, 3600000000)
    minutes, micros = divmod(micros, 60000000)
    seconds, fraction = divmod(micros, 1000000)
    date = "%dD" % days if days else ""
    clock = ""
    if hours:
        clock += "%dH" % hours
    if minutes:
        clock += "%dM" % minutes
    if fraction:
        clock += ("%d.%06d" % (seconds, fraction)).rstrip("0") + "S"
    elif seconds or not (days or hours or minutes):
        clock += "%dS" % seconds
    return sign + "P" + date + ("T" + clock if clock else "")


def _cell_name(sheet, row, column):
    return "%s!%s%d" % (sheet, _column_letter(column), row)


def _json_value(value, sheet, row, column):
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise SpreadsheetError("%s 含 NaN 或无穷大，不能作为合法 JSON 数值导入"
                                   % _cell_name(sheet, row, column))
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise SpreadsheetError("%s 含非有限数值，不能导入" % _cell_name(sheet, row, column))
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (_datetime.datetime, _datetime.date, _datetime.time)):
        return value.isoformat()
    if isinstance(value, _datetime.timedelta):
        return _duration_iso(value)
    raise SpreadsheetError("%s 的单元格类型 %s 不受支持，未擅自转换为文本"
                           % (_cell_name(sheet, row, column), type(value).__name__))


def _is_empty(row):
    return all(value is None or (isinstance(value, str) and not value.strip())
               for value in row)


def _occupied(row):
    return sum(value is not None and (not isinstance(value, str) or bool(value.strip()))
               for value in row)


def _columns_for(matrix):
    width = 0
    for row in matrix:
        for index, value in enumerate(row):
            if value is not None and (not isinstance(value, str) or value.strip()):
                width = max(width, index + 1)
    return width


def _cell_ordinals(coordinate):
    match = _CELL_REFERENCE.match(coordinate or "")
    if not match:
        raise SpreadsheetError("工作表单元格地址无效：%s" % (coordinate or "（缺失）"))
    letters, row = match.groups()
    column = 0
    for letter in letters:
        column = column * 26 + ord(letter) - 64
    row = int(row)
    if row > MAX_HEADER_ROW + MAX_DATA_ROWS or column > MAX_COLUMNS:
        raise SpreadsheetError("单元格位置 %s 超出单工作表资源上限" % coordinate)
    return row, column


class _WorksheetScan:
    """只扫描位置和公式标记，值留给 openpyxl 解析。XML 不构建元素树。"""

    def __init__(self):
        self.formulas = set()
        self.errors = set()
        self.last_row = self.last_column = self.row = 0
        self.columns = set()
        self.cell = None
        self.cell_tag = None

    def start(self, tag, attrs):
        # Numeric tables spend most callbacks on cells and their values.
        if tag == _VALUE_TAG:
            return
        name = "c" if tag == _CELL_TAG else tag.rsplit("}", 1)[-1]
        if name == "row":
            try:
                row = int(attrs.get("r", self.row + 1))
            except ValueError as exc:
                raise SpreadsheetError("工作表 XML 行号无效") from exc
            if row <= self.row or row > MAX_HEADER_ROW + MAX_DATA_ROWS:
                raise SpreadsheetError("工作表行号 %d 重复、乱序或超出资源上限" % row)
            self.row = row
            self.columns.clear()
        elif name == "c":
            coordinate = attrs.get("r", "")
            row, column = _cell_ordinals(coordinate)
            if row != self.row:
                raise SpreadsheetError("单元格 %s 与所属行号 %d 不一致" % (coordinate, self.row))
            if column in self.columns:
                raise SpreadsheetError("工作表单元格 %s 重复" % coordinate)
            self.columns.add(column)
            self.last_row = row
            if column > self.last_column:
                self.last_column = column
            # 行号严格递增，同一行列号唯一，实际单元格数也受该矩形约束。
            if row * self.last_column > MAX_CELLS:
                raise SpreadsheetError("工作表实际单元格超过 %d 个上限" % MAX_CELLS)
            self.cell = row, column
            self.cell_tag = tag
            if attrs.get("t") == "e":
                self.errors.add(self.cell)
        elif name == "f" and self.cell is not None:
            self.formulas.add(self.cell)

    def end(self, tag):
        if tag == self.cell_tag:
            self.cell = None


def _formula_info(raw, worksheet_path, worksheet_xml):
    path = worksheet_path.lstrip("/")
    scan = _WorksheetScan()
    try:
        parser = ET.XMLParser(target=scan)
        # Reuse only bytes for the exact worksheet selected by openpyxl in
        # this call. Always run the complete coordinate and formula validation.
        if path in worksheet_xml:
            parser.feed(worksheet_xml.pop(path))
            parser.close()
        else:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                if path not in archive.namelist():
                    raise SpreadsheetError("工作簿中找不到所选工作表对应的 XML，文件可能损坏")
                with archive.open(path) as stream:
                    ET.parse(stream, parser=parser)
    except SpreadsheetError:
        raise
    except (zipfile.BadZipFile, ET.ParseError, OSError, RuntimeError) as exc:
        raise SpreadsheetError("所选工作表 XML 损坏，无法安全识别公式缓存") from exc
    return scan.formulas, scan.errors, scan.last_row, scan.last_column


def _formula_notices(sheet_name, missing, formula_count):
    if formula_count:
        cached = formula_count - len(missing)
        cached_notice = _notice(
            "formula_cached_values",
            "工作表「%s」读取到 %d 个公式；仅使用 %d 个已保存缓存，不计算公式。"
            % (sheet_name, formula_count, cached),
            {"sheet": sheet_name, "formulas": formula_count, "cached": cached},
        )
    else:
        cached_notice = None
    if not missing:
        return [cached_notice] if cached_notice else []
    shown = [_cell_name(sheet_name, row, col) for row, col in missing[:FORMULA_NOTICE_LIMIT]]
    positions = ", ".join(shown)
    if len(missing) > len(shown):
        positions += " …另有 %d 个" % (len(missing) - len(shown))
    missing_notice = _notice(
        "formula_cache_missing",
        "工作表「%s」有 %d 个公式单元格缺少缓存，保留为空而未伪造为 0 或均值；位置：%s。"
        "请在本机表格软件中重算并保存后重新导入。" % (sheet_name, len(missing), positions),
        {"sheet": sheet_name, "missing": len(missing), "formulas": formula_count,
         "cells": shown, "truncated": len(missing) > len(shown),
         "omitted": len(missing) - len(shown)},
    )
    return [cached_notice, missing_notice] if cached_notice else [missing_notice]


_DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml."


class _UseWorkbookReader(Exception):
    """Unsupported simple-table features are delegated to the full reader."""


def _part(archive, path, limit=256 * 1024):
    # The archive-wide checks still apply. Bound the extra in-memory shortcut
    # separately and leave nonstandard encodings / declarations to the reader.
    if archive.getinfo(path).file_size > limit:
        raise _UseWorkbookReader
    raw = archive.read(path)
    if b"\0" in raw or b"<!" in raw:
        raise _UseWorkbookReader
    return raw


def _plain_text(container):
    if (len(container) != 1 or container[0].tag != _MAIN + "t" or len(container[0])
            or not container[0].text or re.search(r"_x[0-9a-fA-F]{4}_", container[0].text)):
        raise _UseWorkbookReader
    return container[0].text


def _plain_style_ids(styles):
    """Accept only unambiguous built-in decimal formats and basic presentation."""
    if styles.tag != _MAIN + "styleSheet":
        raise _UseWorkbookReader
    # A custom format can even shadow a built-in id. Do not infer a number's
    # meaning from its cached value, or discard date / time / percent semantics.
    for custom in styles.findall(_MAIN + "numFmts"):
        if len(custom) or custom.get("count", "0") != "0":
            raise _UseWorkbookReader

    def records(section, tag):
        groups = styles.findall(_MAIN + section)
        if (len(groups) != 1 or len(groups[0]) == 0
                or groups[0].get("count", str(len(groups[0]))) != str(len(groups[0]))
                or any(item.tag != _MAIN + tag for item in groups[0])):
            raise _UseWorkbookReader
        return groups[0]

    base = records("cellStyleXfs", "xf")
    formats = records("cellXfs", "xf")
    if len(base) != 1 or base[0].get("numFmtId") != "0" or formats[0].get("numFmtId") != "0":
        raise _UseWorkbookReader
    references = {kind + "Id": {str(i) for i in range(len(records(kind + "s", kind)))}
                  for kind in ("font", "fill", "border")}
    allowed = set(references) | {"numFmtId", "xfId", "quotePrefix", "pivotButton",
                                 "applyNumberFormat", "applyAlignment", "applyFont", "applyFill", "applyBorder"}
    # General, 0, 0.00, #,##0 and #,##0.00 only. Read the stored number as-is.
    for fmt in formats:
        if (fmt.get("numFmtId") not in ("0", "1", "2", "3", "4")
                or fmt.get("xfId", "0") != "0" or fmt.get("quotePrefix", "0") != "0"
                or fmt.get("pivotButton", "0") != "0" or fmt.attrib.keys() - allowed
                or any(fmt.get(key, "0") not in ids for key, ids in references.items())
                or len(fmt) > 1
                or any(child.tag != _MAIN + "alignment" or len(child)
                       or child.attrib.keys() - {"horizontal", "vertical", "wrapText"}
                       or child.get("horizontal") not in (None, "general", "left", "center", "right")
                       or child.get("vertical") not in (None, "top", "center", "bottom")
                       for child in fmt)):
            raise _UseWorkbookReader
    return {str(i) for i in range(len(formats))}


def _plain_parts(archive):
    """Resolve a single local worksheet and verify its style table."""
    types = ET.fromstring(_part(archive, "[Content_Types].xml"))
    overrides = types.findall(_TYPES + "Override")
    mime = {el.get("PartName"): el.get("ContentType") for el in overrides}
    if (types.tag != _TYPES + "Types" or len(mime) != len(overrides)
            or mime.get("/xl/workbook.xml") != _MIME + "sheet.main+xml"):
        raise _UseWorkbookReader
    book = ET.fromstring(_part(archive, "xl/workbook.xml"))
    sheets = book.findall(_MAIN + "sheets")
    if (book.tag != _MAIN + "workbook" or len(sheets) != 1 or len(sheets[0]) != 1
            or sheets[0][0].tag != _MAIN + "sheet"):
        raise _UseWorkbookReader
    sheet = sheets[0][0]
    if sheet.get("state", "visible") != "visible":
        raise _UseWorkbookReader
    name, rid = sheet.get("name"), sheet.get("{%s}id" % _DOC_REL)
    if not name or not rid or not sheet.get("sheetId", "").isdigit():
        raise _UseWorkbookReader
    rels = ET.fromstring(_part(archive, "xl/_rels/workbook.xml.rels"))
    if rels.tag != _REL + "Relationships" or len({r.get("Id") for r in rels}) != len(rels):
        raise _UseWorkbookReader
    parts = {}
    for rel in rels:
        kind = rel.get("Type", "").removeprefix(_DOC_REL + "/")
        if (rel.tag != _REL + "Relationship" or rel.get("TargetMode", "Internal") != "Internal"
                or kind not in ("worksheet", "styles", "sharedStrings", "theme")
                or rel.get("Type") != _DOC_REL + "/" + kind or kind in parts
                or (kind == "worksheet") != (rel.get("Id") == rid)):
            raise _UseWorkbookReader
        path = rel.get("Target", "").removeprefix("/xl/")
        if kind != "theme" and mime.get("/xl/" + path) != _MIME + kind + "+xml":
            raise _UseWorkbookReader
        parts[kind] = path
    if (not re.fullmatch(r"worksheets/sheet[0-9]+\.xml", parts.get("worksheet", ""))
            or parts.get("styles") != "styles.xml"):
        raise _UseWorkbookReader
    style_ids = _plain_style_ids(ET.fromstring(_part(archive, "xl/styles.xml")))
    strings = []
    if "sharedStrings" in parts:
        if parts["sharedStrings"] != "sharedStrings.xml":
            raise _UseWorkbookReader
        shared = ET.fromstring(_part(archive, "xl/sharedStrings.xml"))
        if shared.tag != _MAIN + "sst" or any(item.tag != _MAIN + "si" for item in shared):
            raise _UseWorkbookReader
        strings = [_plain_text(item) for item in shared]
    return name, "xl/" + parts["worksheet"], strings, style_ids


def _plain_cell(cell, strings, style_ids):
    # No guessing about cached formula results, date serials, rich text,
    # formatting, Excel error codes or nonstandard cells.
    if (cell.get("s", "0") not in style_ids
            or cell.attrib.keys() - {"r", "s", "t"} or len(cell) != 1):
        raise _UseWorkbookReader
    kind, child = cell.get("t", "n"), cell[0]
    if kind == "inlineStr" and child.tag == _MAIN + "is":
        return _plain_text(child)
    if child.tag != _VALUE_TAG or len(child) or not child.text:
        raise _UseWorkbookReader
    text = child.text
    if kind == "s" and text.isascii() and text.isdigit() and len(text) < 9:
        index = int(text)
        if index < len(strings):
            return strings[index]
    if kind == "n" and len(text) < 128 and text.isascii() and "_" not in text:
        try:
            if "." not in text and "e" not in text.lower():
                return int(text)
            value = float(text)
            if math.isfinite(value):
                return value
        except ValueError:
            pass
    raise _UseWorkbookReader


def _plain_rows(raw, strings, style_ids):
    scan = _WorksheetScan()
    values, parents, bounds, found = [], [], None, False
    for event, element in ET.iterparse(io.BytesIO(raw), events=("start", "end")):
        tag = element.tag
        if event == "start":
            parent = parents[-1] if parents else None
            if parent is None and tag != _MAIN + "worksheet":
                raise _UseWorkbookReader
            if tag == _MAIN + "sheetData":
                if found or parent != _MAIN + "worksheet":
                    raise _UseWorkbookReader
                found = True
            elif tag == _MAIN + "dimension":
                if bounds is not None or parent != _MAIN + "worksheet":
                    raise _UseWorkbookReader
                bounds = element.get("ref", "")
                if not bounds.startswith("A1:"):
                    raise _UseWorkbookReader
                rows, columns = _cell_ordinals(bounds[3:])
                if rows * columns > MAX_CELLS:
                    raise _UseWorkbookReader
            elif tag == _MAIN + "row":
                if (parent != _MAIN + "sheetData" or "r" not in element.attrib
                        or "s" in element.attrib or "customFormat" in element.attrib):
                    raise _UseWorkbookReader
                scan.start(tag, element.attrib)
            elif tag == _MAIN + "conditionalFormatting" or (tag == _MAIN + "col" and "style" in element.attrib):
                raise _UseWorkbookReader
            elif (parent == _MAIN + "sheetData" or tag in (_MAIN + "f", _MAIN + "mergeCells")
                  or (tag == _CELL_TAG and parent != _MAIN + "row")):
                raise _UseWorkbookReader
            parents.append(tag)
            continue
        parents.pop()
        if tag == _MAIN + "row":
            current = []
            for cell in element:
                if cell.tag != _CELL_TAG:
                    raise _UseWorkbookReader
                scan.start(cell.tag, cell.attrib)
                column = scan.cell[1]
                if column <= len(current):
                    raise _UseWorkbookReader
                current.extend([None] * (column - len(current) - 1))
                current.append(_plain_cell(cell, strings, style_ids))
            if not _is_empty(current):
                values.append((scan.row, current))
            element.clear()
    # The full reader handles unusual or stale dimensions and produces
    # recovery notices. Never let a declared rectangle truncate actual rows.
    end = "%s%d" % (_column_letter(scan.last_column), scan.last_row)
    if not found or not values or bounds != "A1:" + end:
        raise _UseWorkbookReader
    return values, scan.last_row


def _try_plain_xlsx(raw, names, sheet, header_row, explicit_header, worksheet_xml):
    if "xl/vbaProject.bin" in names:
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if len(names) != len(archive.infolist()):
                return None
            name, path, strings, style_ids = _plain_parts(archive)
            _select_sheet([name], sheet)
            xml = _part(archive, path, 4 * 1024 * 1024)
            worksheet_xml[path] = xml
            # A lone total formula or an error in the footer could make us
            # parse a whole worksheet twice. These hints can only opt OUT.
            # XML structure and cell types must still pass the checks above.
            if any(marker in xml for marker in (b"<f", b"<mergeCells", b"<conditionalFormatting",
                                                b't="e"', b't="b"', b't="d"', b't="str"')):
                return None
            values, height = _plain_rows(xml, strings, style_ids)
    except (_UseWorkbookReader, SpreadsheetError, LookupError, ET.ParseError,
            zipfile.BadZipFile, OSError, RuntimeError):
        # Preserve the full reader's error order and diagnostics, including
        # declared size limits that take precedence over individual cell errors.
        return None
    if explicit_header and header_row > height:
        raise SpreadsheetError("header_row=%d 超出工作表实际行数 %d" % (header_row, height))
    worksheet_xml.clear()
    return values, [name], name, [], dict(formula_count=0, formula_cache_missing=0,
                                         has_vba=False, worksheet_rows=height)


def _parse_openpyxl(raw, fmt, sheet, header_row, explicit_header, names, worksheet_xml,
                    *, require_visible=False):
    try:
        import openpyxl
    except ImportError as exc:
        raise SpreadsheetError(
            "Excel .xlsx/.xlsm 导入需要项目现有 openpyxl 依赖") from exc

    try:
        book = openpyxl.load_workbook(
            io.BytesIO(raw), read_only=True, data_only=True,
            keep_links=False, keep_vba=False)
    except Exception as exc:
        text = str(exc).lower()
        if "encrypt" in text or "password" in text:
            raise SpreadsheetError("加密工作簿不受支持，请先解除密码保护") from exc
        raise SpreadsheetError("无法读取 %s 工作簿，文件可能损坏或格式不受支持" % fmt) from exc
    try:
        visible = ([ws.title for ws in book.worksheets if ws.sheet_state == "visible"]
                   if require_visible else None)
        sheet_name = _select_sheet(book.sheetnames, sheet, visible=visible)
        table = book[sheet_name]
        declared_rows = table.max_row or 0
        declared_columns = table.max_column or 0
        if declared_columns > MAX_COLUMNS:
            raise SpreadsheetError("工作表列数超过 %d 列上限" % MAX_COLUMNS)
        if declared_rows > MAX_HEADER_ROW + MAX_DATA_ROWS:
            raise SpreadsheetError("工作表行数超过资源上限")
        if declared_rows * declared_columns > MAX_CELLS:
            raise SpreadsheetError("工作表单元格超过 %d 个上限" % MAX_CELLS)

        worksheet_path = getattr(table, "_worksheet_path", None)
        if not worksheet_path:
            raise SpreadsheetError("当前 openpyxl 未提供只读工作表路径，无法验证公式缓存")
        formulas, formula_errors, rows_seen, columns_seen = _formula_info(raw, worksheet_path, worksheet_xml)
        max_row = max(declared_rows, rows_seen)
        max_column = max(declared_columns, columns_seen)
        if max_row * max_column > MAX_CELLS:
            raise SpreadsheetError("工作表修正范围后单元格超过 %d 个上限" % MAX_CELLS)
        if explicit_header and header_row > max_row:
            raise SpreadsheetError("header_row=%d 超出工作表实际行数 %d" % (header_row, max_row))
        if not max_row or not max_column:
            raise SpreadsheetError("工作表「%s」没有可导入的单元格" % sheet_name)

        values = []
        missing = []
        cells_seen = 0
        for row_number, row in enumerate(table.iter_rows(
                min_row=1, max_row=min(max_row, MAX_HEADER_ROW + MAX_DATA_ROWS),
                min_col=1, max_col=max_column), 1):
            cells_seen += len(row)
            if cells_seen > MAX_CELLS:
                raise SpreadsheetError("工作表实际单元格超过 %d 个上限" % MAX_CELLS)
            current = []
            for column_number, cell in enumerate(row, 1):
                # 仅在提示和错误中生成 Excel 地址。
                data_type = getattr(cell, "data_type", "n")
                is_formula = (row_number, column_number) in formulas
                if is_formula and (data_type == "e" or (row_number, column_number) in formula_errors):
                    raise SpreadsheetError(
                        "%s 的公式缓存是 Excel 错误值 %s，已停止导入；不会将错误当成合法数据"
                        % (_cell_name(sheet_name, row_number, column_number), cell.value or "（未提供缓存）"))
                if data_type == "e":
                    raise SpreadsheetError(
                        "%s 是 Excel 错误值 %s，已停止导入；不会将错误当成合法数据"
                        % (_cell_name(sheet_name, row_number, column_number), cell.value))
                current.append(_json_value(cell.value, sheet_name, row_number, column_number))
                if is_formula and cell.value is None:
                    missing.append((row_number, column_number))
            if not _is_empty(current):
                values.append((row_number, current))
        notices = _formula_notices(sheet_name, missing, len(formulas))
        if max_row != declared_rows or max_column != declared_columns:
            notices.append(_notice(
                "worksheet_dimensions_recovered",
                "工作表声明范围缺失或偏小，已按单元格地址恢复到第 %d 行、第 %d 列。"
                % (max_row, max_column),
                {"declared_rows": declared_rows, "declared_columns": declared_columns,
                 "rows": max_row, "columns": max_column}))
        info = {
            "formula_count": len(formulas),
            "formula_cache_missing": len(missing),
            "missing_positions": missing,
            "has_vba": "xl/vbaProject.bin" in names,
            "worksheet_rows": max_row,
        }
        return values, list(book.sheetnames), sheet_name, notices, info
    finally:
        book.close()


def _parse_xls(raw, sheet, header_row, explicit_header, *, require_visible=False):
    try:
        import xlrd
    except ImportError as exc:
        raise SpreadsheetError("Excel .xls 导入需要项目现有 xlrd 2.x 依赖") from exc
    log_sink = io.StringIO()
    try:
        book = xlrd.open_workbook(
            file_contents=raw, on_demand=True, ragged_rows=True, logfile=log_sink)
    except Exception as exc:
        text = str(exc).lower()
        if "encrypt" in text or "password" in text:
            raise SpreadsheetError("加密 .xls 工作簿不受支持，请先解除密码保护") from exc
        raise SpreadsheetError("无法读取 .xls 工作簿，文件可能损坏或不是 BIFF 格式") from exc
    try:
        visible = None
        if require_visible:
            # xlrd 2.x stores BOUNDSHEET visibility with the on-demand index.
            # Do not materialize all unrelated worksheets to inspect their flags.
            flags = getattr(book, "_sheet_visibility", None)
            if not flags or len(flags) != book.nsheets:
                raise WorksheetSelectionError("无法确认 .xls 工作表可见性，请核对后另存为 .xlsx", [])
            visible = [n for n, flag in zip(book.sheet_names(), flags) if flag == 0]
        sheet_name = _select_sheet(book.sheet_names(), sheet, visible=visible)
        table = book.sheet_by_name(sheet_name)
        if table.ncols > MAX_COLUMNS:
            raise SpreadsheetError("工作表列数超过 %d 列上限" % MAX_COLUMNS)
        if table.nrows > MAX_HEADER_ROW + MAX_DATA_ROWS:
            raise SpreadsheetError("工作表行数超过资源上限")
        if table.nrows * table.ncols > MAX_CELLS:
            raise SpreadsheetError("工作表单元格超过 %d 个上限" % MAX_CELLS)
        if explicit_header and header_row > table.nrows:
            raise SpreadsheetError("header_row=%d 超出工作表实际行数 %d"
                                   % (header_row, table.nrows))
        if not table.nrows or not table.ncols:
            raise SpreadsheetError("工作表「%s」没有可导入的单元格" % sheet_name)
        values = []
        for row_index in range(table.nrows):
            row = []
            for column_index, cell in enumerate(table.row(row_index)):
                where = "%s!%s%d" % (sheet_name, _column_letter(column_index + 1),
                                      row_index + 1)
                value = cell.value
                try:
                    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                        value = None
                    elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                        value = bool(value)
                    elif cell.ctype == xlrd.XL_CELL_ERROR:
                        code = xlrd.error_text_from_code.get(value, "#ERROR")
                        raise SpreadsheetError(
                            "%s 是 Excel 错误或公式错误结果 %s，不能作为合法数据导入" % (where, code))
                    elif cell.ctype == xlrd.XL_CELL_DATE:
                        value = xlrd.xldate.xldate_as_datetime(value, book.datemode)
                    elif cell.ctype not in (xlrd.XL_CELL_TEXT, xlrd.XL_CELL_NUMBER):
                        raise SpreadsheetError("%s 的 BIFF 单元格类型不受支持" % where)
                    row.append(_json_value(value, sheet_name, row_index + 1, column_index + 1))
                except SpreadsheetError:
                    raise
                except (ValueError, OverflowError) as exc:
                    raise SpreadsheetError("%s 的日期时间值无效" % where) from exc
            if not _is_empty(row):
                values.append((row_index + 1, row))
        info = {"formula_count": None, "formula_cache_missing": None,
                "has_vba": None, "worksheet_rows": table.nrows}
        return values, list(book.sheet_names()), sheet_name, [], info
    finally:
        book.release_resources()


def _infer_header(meaningful):
    index = 0
    while index + 1 < len(meaningful):
        if _occupied(meaningful[index][1]) == 1 and _occupied(meaningful[index + 1][1]) >= 2:
            index += 1
            continue
        break
    row_number, header = meaningful[index]
    if not any(isinstance(value, str) and value.strip() for value in header):
        raise SpreadsheetError(
            "未找到有效表头：首个有效行不是文本标签行，不会把数值数据或整列盲当表头；"
            "请用 header_row 明确指定表头")
    return index, row_number


def _decode_headers(header):
    columns = []
    seen = set()
    empty = []
    duplicate = []
    for index, raw in enumerate(header):
        original = raw
        name = raw.strip() if isinstance(raw, str) else (str(raw) if raw is not None else "")
        is_empty = not name
        if is_empty:
            name = "列_%d" % (index + 1)
        base = name
        suffix = 2
        while name in seen:
            name = "%s_%d" % (base, suffix)
            suffix += 1
        location = {"index": index, "column": _column_letter(index + 1),
                    "original": original, "name": name}
        if is_empty:
            empty.append(location)
        elif name != base:
            duplicate.append(location)
        seen.add(name)
        columns.append(name)
    return columns, empty, duplicate


def _omitted_formulas(missing, table_rows, width):
    """Identify formulas lost with empty rows, after resolving the table bounds."""
    # Both streams are ordered by sheet row. Keep the full count even when
    # unrelated preamble formulas have filled the generic notice preview.
    header = table_rows[0][0]
    index = 1
    cells = []
    count = 0
    for row, col in missing:
        if row <= header or col > width:
            continue
        while index < len(table_rows) and table_rows[index][0] < row:
            index += 1
        if index == len(table_rows) or table_rows[index][0] != row:
            count += 1
            if len(cells) < FORMULA_NOTICE_LIMIT:
                cells.append(_column_letter(col) + str(row))
    if count:
        return {"cells": cells, "count": count}


def open_spreadsheet(path=None, data_base64=None, file_name=None, sheet=None, header_row=None,
                     *, require_visible=False):
    """读取一个所选工作表，返回约定的 data/sheets/header/notices/source_info。"""
    raw, actual_name = _load_bytes(path, data_base64, file_name)
    fmt = _format_for(raw, actual_name)
    header = _header_number(header_row)
    explicit_header = header_row is not None
    if fmt in ("xlsx", "xlsm"):
        names = _check_archive(raw)
        worksheet_xml = {}
        plain = (_try_plain_xlsx(raw, names, sheet, header, explicit_header, worksheet_xml)
                 if fmt == "xlsx" else None)
        parser = "ooxml" if plain else "openpyxl"
        meaningful, sheets, sheet_name, notices, parse_info = plain or _parse_openpyxl(
            raw, fmt, sheet, header, explicit_header, names, worksheet_xml,
            require_visible=require_visible)
        cache_mode = "only_cached"
    else:
        parser = "xlrd"
        meaningful, sheets, sheet_name, notices, parse_info = _parse_xls(
            raw, sheet, header, explicit_header, require_visible=require_visible)
        cache_mode = "stored_values_formula_boundaries_unavailable"
    if not meaningful:
        raise SpreadsheetError("工作表「%s」没有有效的表或表头" % sheet_name)
    if explicit_header:
        matches = [index for index, (number, _row) in enumerate(meaningful)
                   if number == header]
        if not matches and header <= parse_info["worksheet_rows"]:
            insert_at = next((index for index, (number, _row) in enumerate(meaningful)
                              if number > header), len(meaningful))
            meaningful.insert(insert_at, (header, []))
            matches = [insert_at]
        if not matches:
            raise SpreadsheetError("header_row=%d 是空行或超出了有效单元格范围" % header)
        header_index = matches[0]
    else:
        header_index, header = _infer_header(meaningful)
        notices.append(_notice(
            "header_row_inferred",
            "按表格结构自动选择第 %d 行作为表头（1 起始），未按列名猜测科学含义" % header,
            {"header_row": header},
        ))
    table_rows = meaningful[header_index:]
    matrix = [row for _number, row in table_rows]
    width = _columns_for(matrix)
    if not width:
        raise SpreadsheetError("工作表「%s」没有有效表头" % sheet_name)
    omitted = None
    if parse_info["formula_cache_missing"]:
        omitted = _omitted_formulas(parse_info.pop("missing_positions"), table_rows, width)
    normalized = [list(row[:width]) + [None] * max(0, width - len(row))
                  for row in matrix]
    columns, empty_headers, duplicate_headers = _decode_headers(normalized[0])
    if empty_headers:
        notices.append(_notice(
            "empty_headers", "空表头已按原列位置生成唯一可读列名",
            {"header_row": header, "columns": empty_headers}))
    if duplicate_headers:
        notices.append(_notice(
            "duplicate_headers", "重复表头已添加序号以便逐列 key 映射",
            {"header_row": header, "columns": duplicate_headers}))
    # Generic previews need unique display keys. Keep their origin visible to
    # scientific consumers even when the separate notices are not forwarded.
    # Report the first repair only, without copying raw labels into lineage.
    repairs = empty_headers + duplicate_headers
    if repairs:
        first = min(repairs, key=lambda item: item["index"])
        cells = [first["column"] + str(header)]
        original = first["original"]
        label = "" if original is None else str(original).strip()
        if label:
            # The earliest changed nonblank label can only collide with an
            # earlier original column. Subsequent suffixes may be synthetic.
            prior = columns.index(label, 0, first["index"])
            cells.insert(0, _column_letter(prior + 1) + str(header))
    if header > 1:
        notices.append(_notice(
            "preamble_skipped", "表头前的空行、标题或注释行未作为数据导入",
            {"header_row": header, "rows_before_header": header - 1}))
    rows = normalized[1:]
    # 只记录空行后的首个数据索引（0 起始）及其工作表行号（1 起始）。
    row_gaps = [[i, number] for i, (number, _) in enumerate(table_rows[1:])
                if number != table_rows[i][0] + 1]
    result = {
        "data": {"columns": columns, "rows": rows},
        "sheets": sheets,
        "sheet_name": sheet_name,
        "header_row": header,
        "notices": notices,
        "source_info": {
            "file_name": actual_name,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "format": fmt,
            "parser": parser,
            "selected_worksheet": sheet_name,
            "sheet_name": sheet_name,
            "header_row": header,
            "row_gaps": row_gaps,
            "read_only": True,
            "data_only": fmt in ("xlsx", "xlsm"),
            "cache_mode": cache_mode,
            "cached_only": True,
            "formulas_evaluated": False,
            "macros_executed": False,
            "macros_ignored": True,
            "external_links_loaded": False,
            "has_vba": parse_info["has_vba"],
            "formula_count": parse_info["formula_count"],
            "formula_cache_missing": parse_info["formula_cache_missing"],
        },
    }
    if repairs:
        result["source_info"]["header_repair"] = {"cells": cells, "count": len(repairs)}
    if omitted:
        result["source_info"]["omitted_formulas"] = omitted
    try:
        json.dumps(result, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise SpreadsheetError("工作簿结果无法安全编码为 JSON") from exc
    return result


__all__ = ["SpreadsheetError", "open_spreadsheet"]
