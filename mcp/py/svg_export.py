# -*- coding: utf-8 -*-
"""Sanitized, offline SVG conversion for figraster.export_svg."""

from __future__ import annotations

import base64
import binascii
import io
import math
import os
import re
import threading
import xml.etree.ElementTree as ET

try:
    from figure_input import FigureInputError
except ImportError:  # Standalone py.svg_export, without the MCP server on sys.path.
    from .figure_input import FigureInputError

MM_PER_INCH = 25.4
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
XML_NS = "http://www.w3.org/XML/1998/namespace"

MAX_SVG_BYTES = 96 * 1024 * 1024
MAX_SVG_ELEMENTS = 100000
MAX_EMBEDDED_RESOURCES = 128
MAX_RESOURCE_BYTES = 32 * 1024 * 1024
MAX_TOTAL_RESOURCE_BYTES = 64 * 1024 * 1024
MAX_ASSET_PIXELS = 40000000
MAX_TOTAL_RASTER_PIXELS = 100000000
MAX_OUTPUT_PIXELS = 100000000
MAX_OUTPUT_SIDE = 32768
MAX_PDF_SIDE_PT = 14400.0
MAX_EMBEDDED_SVG_DEPTH = 6

_LENGTH_RE = re.compile(
    r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*"
    r"(mm|cm|in|pt|pc|px|q)?$", re.I)
_URL_RE = re.compile(r"url\s*\(\s*(['\"]?)(.*?)\1\s*\)", re.I | re.S)
_SCHEME_RE = re.compile(r"(?:https?|ftp|file|javascript|vbscript)\s*:", re.I)
_DANGEROUS_TAGS = frozenset((
    "script", "handler", "foreignobject", "iframe", "object", "embed",
    "audio", "video", "canvas",
))
_RASTER_FORMATS = frozenset(("PNG", "JPEG", "GIF", "BMP", "WEBP", "TIFF"))
_HREF_ATTRS = ("href", "{%s}href" % XLINK_NS)
_PAINT_ATTRS = frozenset((
    "fill", "stroke", "filter", "clip-path", "mask", "cursor",
    "marker", "marker-start", "marker-mid", "marker-end", "src",
))

ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

_ENGINE_LOCK = threading.Lock()
_PDF_ENGINE = None


class _Budget:
    def __init__(self):
        self.resources = 0
        self.resource_bytes = 0
        self.raster_pixels = 0

    def add_resource(self, size):
        self.resources += 1
        if self.resources > MAX_EMBEDDED_RESOURCES:
            raise ValueError("内嵌资源数量超过上限 %d" % MAX_EMBEDDED_RESOURCES)
        self.resource_bytes += size
        if self.resource_bytes > MAX_TOTAL_RESOURCE_BYTES:
            raise ValueError("内嵌资源解码后总大小超过上限 %d 字节" % MAX_TOTAL_RESOURCE_BYTES)

    def add_pixels(self, count):
        self.raster_pixels += count
        if self.raster_pixels > MAX_TOTAL_RASTER_PIXELS:
            raise ValueError("资源栅格化总像素超过上限 %d" % MAX_TOTAL_RASTER_PIXELS)


def _load_pdf_engine():
    global _PDF_ENGINE
    if _PDF_ENGINE is None:
        with _ENGINE_LOCK:
            if _PDF_ENGINE is None:
                try:
                    import pypdfium2
                    import svg2pdf_py
                except Exception as exc:
                    raise RuntimeError(
                        "需要安装 svg2pdf-py 与 pypdfium2 才能导出 PDF 或位图"
                    ) from exc
                try:
                    font_database = svg2pdf_py.FontDatabase.system()
                except Exception as exc:
                    raise RuntimeError("无法载入系统字体数据库：" + str(exc)) from exc
                _PDF_ENGINE = (svg2pdf_py, pypdfium2, font_database)
    return _PDF_ENGINE


def _local_name(name):
    if not isinstance(name, str):
        return ""
    return name.rsplit("}", 1)[-1].lower()


def _finite_number(value, label):
    if isinstance(value, bool):
        raise ValueError(label + " 必须是数值")
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise ValueError(label + " 必须是数值")
    if not math.isfinite(result):
        raise ValueError(label + " 必须是有限数值")
    return result


def _parse_view_box(root):
    raw = root.get("viewBox")
    if raw is None:
        return None
    parts = re.split(r"[\s,]+", raw.strip())
    if len(parts) != 4:
        raise ValueError("SVG 根 viewBox 必须包含四个数值")
    values = [_finite_number(part, "SVG 根 viewBox") for part in parts]
    if values[2] <= 0 or values[3] <= 0:
        raise ValueError("SVG 根 viewBox 宽高必须大于 0")
    return values


def _length_mm(raw, label):
    if raw is None:
        return None
    match = _LENGTH_RE.fullmatch(str(raw).strip())
    if match is None:
        raise ValueError(label + " 必须是带物理单位的长度或 CSS px 数值，不支持百分比")
    value = _finite_number(match.group(1), label)
    if value <= 0:
        raise ValueError(label + " 必须大于 0")
    unit = (match.group(2) or "px").lower()
    factors = {
        "mm": 1.0,
        "cm": 10.0,
        "q": 0.25,
        "in": 25.4,
        "pt": 25.4 / 72.0,
        "pc": 25.4 / 6.0,
        "px": 25.4 / 96.0,
    }
    return value * factors[unit]


def _root_geometry(root):
    view_box = _parse_view_box(root)
    width_mm = _length_mm(root.get("width"), "SVG 根 width")
    height_mm = _length_mm(root.get("height"), "SVG 根 height")
    if width_mm is None and height_mm is None:
        if view_box is None:
            raise ValueError("SVG 根必须提供 width/height 或 viewBox")
        width_mm = view_box[2] * 25.4 / 96.0
        height_mm = view_box[3] * 25.4 / 96.0
    elif width_mm is None:
        if view_box is None:
            raise ValueError("SVG 根缺少 width")
        width_mm = height_mm * view_box[2] / view_box[3]
    elif height_mm is None:
        if view_box is None:
            raise ValueError("SVG 根缺少 height")
        height_mm = width_mm * view_box[3] / view_box[2]
    if not math.isfinite(width_mm) or not math.isfinite(height_mm) \
            or width_mm <= 0 or height_mm <= 0:
        raise ValueError("SVG 根物理宽高必须是有限正数")
    width_pt = width_mm * 72.0 / MM_PER_INCH
    height_pt = height_mm * 72.0 / MM_PER_INCH
    if width_pt > MAX_PDF_SIDE_PT or height_pt > MAX_PDF_SIDE_PT:
        raise ValueError("SVG 根物理尺寸超过 PDF 单页安全上限")
    return width_mm, height_mm, view_box


def _parse_svg(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    elif isinstance(data, (bytes, bytearray)):
        data = bytes(data)
    else:
        raise TypeError("svg 必须是字符串或字节")
    if not data.strip():
        raise ValueError("svg 不能为空")
    if len(data) > MAX_SVG_BYTES:
        raise ValueError("SVG 字节大小超过上限 %d" % MAX_SVG_BYTES)
    if re.search(br"<!\s*(?:doctype|entity)", data, re.I):
        raise ValueError("SVG 不允许 DOCTYPE 或 ENTITY，已阻止外部实体风险")
    if re.search(br"<\?\s*xml-stylesheet", data, re.I):
        raise ValueError("SVG 不允许 xml-stylesheet 外部样式处理指令")
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, ValueError) as exc:
        raise ValueError("SVG XML 解析失败：" + str(exc)) from exc
    if _local_name(root.tag) != "svg":
        raise ValueError("根节点必须是 SVG svg 元素")
    if root.tag.startswith("}") is False and "}" in root.tag:
        namespace = root.tag[1:].split("}", 1)[0]
        if namespace != SVG_NS:
            raise ValueError("SVG 根节点命名空间非法")
    if sum(1 for _node in root.iter()) > MAX_SVG_ELEMENTS:
        raise ValueError("SVG 元素数量超过上限 %d" % MAX_SVG_ELEMENTS)
    return root


def _validate_css(value):
    if "url" in value.lower() or "@" in value:
        if "@import" in value.lower() or "expression" in value.lower() \
                or "-moz-binding" in value.lower() or "behavior:" in value.lower():
            raise ValueError("SVG style 包含不允许的外部样式或可执行 CSS")
        matches = list(_URL_RE.finditer(value))
        if "url" in value.lower() and not matches and "url" in value.lower():
            raise ValueError("SVG style 含无法安全解析的 url()")
        for match in matches:
            reference = match.group(2).strip()
            if not reference.startswith("#") or any(ch in reference for ch in "<>\"'"):
                raise ValueError("SVG style/url 仅允许本地 #id 引用，禁止外部资源")
    if _SCHEME_RE.search(value):
        raise ValueError("SVG style 包含外部 URL 或危险协议，已拒绝")


def _validate_attribute(element, name, value):
    local = _local_name(name)
    if local.startswith("on"):
        raise ValueError("SVG 不允许 on* 事件处理器")
    if name == "{%s}base" % XML_NS and value.strip():
        raise ValueError("SVG 不允许 xml:base 改变资源解析位置")
    if local == "style":
        _validate_css(value)
    if local in _PAINT_ATTRS:
        if local == "src" and value.strip():
            raise ValueError("SVG 不允许 src 外部资源属性")
        _validate_css(value)
        if _SCHEME_RE.search(value) or re.match(r"^\s*//", value):
            raise ValueError("SVG paint/filter/url 包含外部或危险 URI，已拒绝")


def _validate_tree(root):
    for element in root.iter():
        tag = _local_name(element.tag)
        if tag in _DANGEROUS_TAGS:
            raise ValueError("SVG 不允许可执行或外部内容元素 <%s>" % tag)
        if tag == "style" and element.text:
            _validate_css(element.text)
        for name, value in element.attrib.items():
            _validate_attribute(element, name, value)
        kind = element.get("data-relation-kind")
        if kind is not None:
            direction = element.get("data-relation-direction")
            if direction == "backwards":
                direction = "reverse"
            direction = direction or ("none" if kind in ("include", "associate") else "forward")
            if kind not in ("activate", "inhibit", "include", "associate", "sequence"):
                raise ValueError("SVG connector 的 relation kind 非法：" + kind)
            if direction not in ("forward", "reverse", "both", "none") or \
                    (kind in ("include", "associate") and direction != "none") or \
                    (kind not in ("include", "associate") and direction == "none"):
                raise ValueError("SVG connector 的 direction 与 kind 冲突")
            if not element.get("data-source-id") or not element.get("data-target-id"):
                raise ValueError("SVG connector 必须保留 data-source-id / data-target-id")
        if tag not in ("image", "feimage"):
            for name in _HREF_ATTRS:
                value = element.get(name)
                if value and not value.strip().startswith("#"):
                    raise ValueError("SVG <%s> 的 href 仅允许本地 #id 引用" % tag)


def _decode_data_url(value):
    import urllib.parse

    header, separator, payload = value.partition(",")
    if not separator or not header.lower().startswith("data:"):
        raise ValueError("内嵌 SVG/image 资源不是有效 data URL")
    if len(payload) > MAX_RESOURCE_BYTES * 3 + 1024:
        raise ValueError("内嵌资源 data URL 超过编码大小上限")
    parts = header[5:].split(";")
    media_type = parts[0].strip().lower()
    is_base64 = any(part.strip().lower() == "base64" for part in parts[1:])
    try:
        raw = urllib.parse.unquote_to_bytes(payload)
        if is_base64:
            data = base64.b64decode(raw, validate=True)
        else:
            data = raw
    except (ValueError, binascii.Error, UnicodeError) as exc:
        raise ValueError("内嵌资源 data URL 解码失败") from exc
    if not data:
        raise ValueError("内嵌资源 data URL 内容为空")
    if len(data) > MAX_RESOURCE_BYTES:
        raise ValueError("单个内嵌资源超过 %d 字节上限" % MAX_RESOURCE_BYTES)
    return data, media_type


def _sniff_format(data, media_type):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "raster"
    if data.startswith(b"\xff\xd8\xff"):
        return "raster"
    if data.startswith((b"GIF87a", b"GIF89a", b"BM")):
        return "raster"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "raster"
    if data.startswith((b"II*\x00", b"MM\x00*")):
        return "raster"
    prefix = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
    if media_type in ("image/svg+xml", "text/svg") or prefix.startswith(b"<"):
        return "svg"
    raise ValueError("无法按 data URL MIME/文件 magic 识别内嵌资源类型")


def _raster_to_png(data, budget):
    # Vector-only exports and isolated title measurements don't need Pillow.
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as source:
            if source.format not in _RASTER_FORMATS:
                raise ValueError("不支持的栅格资源格式 " + str(source.format))
            width, height = source.size
            if width <= 0 or height <= 0 or width * height > MAX_ASSET_PIXELS:
                raise ValueError("栅格资源尺寸为空或像素超过上限 %d" % MAX_ASSET_PIXELS)
            budget.add_pixels(width * height)
            source.seek(0)
            source.load()
            image = source.convert("RGBA")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("内嵌栅格资源解码失败：" + str(exc)) from exc
    try:
        output = io.BytesIO()
        image.save(output, "PNG")
        return output.getvalue()
    finally:
        image.close()


def _pixel_size(width_mm, height_mm, dpi, budget=None):
    exact_w = width_mm * dpi / MM_PER_INCH
    exact_h = height_mm * dpi / MM_PER_INCH
    width = max(1, int(math.ceil(exact_w - 1e-12)))
    height = max(1, int(math.ceil(exact_h - 1e-12)))
    if width > MAX_OUTPUT_SIDE or height > MAX_OUTPUT_SIDE \
            or width * height > MAX_OUTPUT_PIXELS:
        raise ValueError("导出像素尺寸超过安全上限（单边 %d，总像素 %d）" % (
            MAX_OUTPUT_SIDE, MAX_OUTPUT_PIXELS))
    if budget is not None:
        budget.add_pixels(width * height)
    return width, height


def _svg2pdf_input(svg_data, width_mm, height_mm):
    root = _parse_svg(svg_data)
    root.set("width", "%.10fpx" % (width_mm * 72.0 / MM_PER_INCH))
    root.set("height", "%.10fpx" % (height_mm * 72.0 / MM_PER_INCH))
    return ET.tostring(root, encoding="unicode")


def _visible_label(node):
    """Recognize plain exported text, skipping definitions and hidden layers."""
    kind = _local_name(node.tag)
    if kind not in ("svg", "g", "text", "tspan") or node.get("style"):
        return False
    if (node.get("display") == "none" or node.get("visibility") in ("hidden", "collapse")
            or node.get("fill") == "none"
            or any(_number_attr(node, key) == 0 for key in ("opacity", "fill-opacity", "font-size"))):
        return False
    if kind in ("text", "tspan") and any(c.isprintable() and not c.isspace()
                                         for c in node.text or ""):
        return True
    return any(_visible_label(child) for child in node)


def _check_font_coverage(data, svg):
    """Recognize missing glyphs in the *fresh* svg2pdf output, before PDFium.

    The writer emits uncompressed, CID-sorted ToUnicode maps. CID zero
    (.notdef) may be mapped to the last missing character, so extracting
    apparently valid Unicode does not prove that a glyph was rendered.
    Match a real bfchar entry, never the normal <0000> <FFFF> code range.
    """
    if (b"/ToUnicode " not in data and re.search(r"<(?:\w+:)?text\b", svg)
            and _visible_label(ET.fromstring(svg))):
        raise FigureInputError(
            "FONT_GLYPH_MISSING", "导出时没有生成文字。请核对字体是否可用，"
            "换用覆盖图中文字的字体，或补齐字体后重启绘图服务。",
            "fontFamily", "review_font_coverage",
        )
    for match in re.finditer(rb" beginbfchar\n<0000> <((?:[0-9A-Fa-f]{4}){1,32})>\n", data):
        label = bytes.fromhex(match[1].decode("ascii")).decode("utf-16-be", "replace")
        glyph = next((c for c in label if not c.isspace() and c.isprintable()), None)
        if glyph:
            raise FigureInputError(
                "FONT_GLYPH_MISSING",
                f"本机字体无法显示部分字符（含 U+{ord(glyph):04X}），请换用覆盖这些字符的字体，"
                "或补齐所需字体后重启绘图服务。请保留原始样本名和单位。",
                "fontFamily", "review_font_coverage",
            )


def _open_pdf(svg_data, width_mm, height_mm):
    expected_width = width_mm * 72.0 / MM_PER_INCH
    expected_height = height_mm * 72.0 / MM_PER_INCH
    svg2pdf_py, pdfium, font_database = _load_pdf_engine()
    svg = _svg2pdf_input(svg_data, width_mm, height_mm)
    pdf_data = svg2pdf_py.svg_to_pdf(svg, font_database)
    _check_font_coverage(pdf_data, svg)
    pdf = pdfium.PdfDocument(pdf_data)
    try:
        if len(pdf) != 1:
            raise ValueError("SVG 转换结果不是单页 PDF")
        box = pdf[0].get_mediabox()
        if box is None or len(box) != 4:
            raise ValueError("PDFium 未返回有效的 PDF MediaBox")
        actual_width = box[2] - box[0]
        actual_height = box[3] - box[1]
        mismatch = max(abs(actual_width - expected_width),
                       abs(actual_height - expected_height))
        if mismatch > 0.01:
            raise ValueError(
                "svg2pdf-py 页面尺寸不符（偏差 %.6gpt，超过 0.01pt）："
                "期望 %.6gpt x %.6gpt，实际 %.6gpt x %.6gpt" %
                (mismatch, expected_width, expected_height, actual_width, actual_height))
        return pdf, pdf_data
    except Exception:
        pdf.close()
        raise


def _pdf_page_rgba(page, scale, *, alpha_only=False):
    bitmap = page.render(scale=scale, fill_color=(255, 255, 255, 0), rev_byteorder=True)
    try:
        with bitmap.to_pil() as source:
            if alpha_only and source.mode == "RGBA":
                # Copy the one required band while PDFium still owns the bitmap.
                return source.getchannel("A")
            if alpha_only:
                with source.convert("RGBA") as rgba:
                    return rgba.getchannel("A")
            return source.convert("RGBA")
    finally:
        bitmap.close()


def _exact_canvas(image, size):
    if image.size == size:
        return image
    if abs(image.width - size[0]) > 1 or abs(image.height - size[1]) > 1:
        image.close()
        raise ValueError("PDFium 返回栅格尺寸异常：期望 %dx%d" % size)
    from PIL import Image
    canvas = Image.new(image.mode, size, 0)
    try:
        # Pillow clips at the destination edge. Pad any missing row or column
        # with transparent pixels, also for an isolated alpha band.
        canvas.paste(image, (0, 0))
    finally:
        image.close()
    return canvas


def _pdf_to_rgba(pdf_document, width_mm, height_mm, dpi):
    width, height = _pixel_size(width_mm, height_mm, dpi)
    page = pdf_document[0]
    return _exact_canvas(_pdf_page_rgba(page, dpi / 72.0), (width, height))


_MIN_EMBEDDED_SAMPLES = 16


def _embedded_svg_to_png(svg_data, width_mm, height_mm, dpi, budget):
    from PIL import Image

    width, height = _pixel_size(width_mm, height_mm, dpi, budget)
    pdf_document, _ = _open_pdf(svg_data, width_mm, height_mm)
    try:
        page = pdf_document[0]
        base_scale = dpi / 72.0
        page_width, page_height = page.get_size()
        exact_width = page_width * base_scale
        exact_height = page_height * base_scale
        factor = max(1, int(math.ceil(
            _MIN_EMBEDDED_SAMPLES / max(1e-12, min(exact_width, exact_height)))))
        sample_width = max(1, int(math.ceil(exact_width * factor - 1e-12)))
        sample_height = max(1, int(math.ceil(exact_height * factor - 1e-12)))
        if sample_width > MAX_OUTPUT_SIDE or sample_height > MAX_OUTPUT_SIDE \
                or sample_width * sample_height > MAX_OUTPUT_PIXELS:
            raise ValueError("嵌套 SVG 内部采样尺寸超过安全上限")
        budget.add_pixels(sample_width * sample_height)
        sample_scale = max(sample_width / page_width, sample_height / page_height)
        sampled = _pdf_page_rgba(page, sample_scale)
        if sampled.size != (sample_width, sample_height):
            with sampled.resize((sample_width, sample_height), Image.Resampling.LANCZOS) as resized:
                sampled.close()
                sampled = resized.copy()
        if sampled.size == (width, height):
            image = sampled
        else:
            image = sampled.resize((width, height), Image.Resampling.LANCZOS)
            sampled.close()
    finally:
        pdf_document.close()
    try:
        output = io.BytesIO()
        image.save(output, "PNG", dpi=(dpi, dpi))
        return output.getvalue()
    finally:
        image.close()


def _png_data_url(data):
    return "data:image/png;base64," + base64.b64encode(data).decode("ascii")


def _prepare_embedded_svg(data, dpi, depth, budget):
    root = _parse_svg(data)
    width_mm, height_mm, view_box = _root_geometry(root)
    normalized = _normalize_tree(root, doc=None, view_box=view_box,
                                 transparent=False, dpi=dpi, depth=depth,
                                 budget=budget)
    return _embedded_svg_to_png(normalized, width_mm, height_mm, dpi, budget)


def _normalize_image_reference(value, dpi, depth, budget):
    data, media_type = _decode_data_url(value.strip())
    budget.add_resource(len(data))
    kind = _sniff_format(data, media_type)
    if kind == "svg":
        if depth >= MAX_EMBEDDED_SVG_DEPTH:
            raise ValueError("嵌套 SVG 递归深度超过上限 %d" % MAX_EMBEDDED_SVG_DEPTH)
        png = _prepare_embedded_svg(data, dpi, depth + 1, budget)
    else:
        png = _raster_to_png(data, budget)
    return _png_data_url(png)


def _normalize_tree(root, doc, view_box, transparent, dpi, depth, budget):
    _validate_tree(root)
    for element in root.iter():
        if _local_name(element.tag) not in ("image", "feimage"):
            continue
        normalized_references = {}
        for name in _HREF_ATTRS:
            value = element.get(name)
            if not value:
                continue
            if not value.strip().lower().startswith("data:"):
                raise ValueError("SVG image 仅允许内嵌 data URL，禁止远程、文件及相对路径引用")
            if value not in normalized_references:
                normalized_references[value] = _normalize_image_reference(
                    value, dpi, depth, budget)
            element.set(name, normalized_references[value])
    if transparent:
        _remove_canvas_background(root, doc, view_box)
    return ET.tostring(root, encoding="utf-8", xml_declaration=False,
                       short_empty_elements=True)


def _color_key(value):
    from PIL import ImageColor

    try:
        rgba = ImageColor.getrgb(str(value).strip())
    except (ValueError, TypeError):
        return None
    return tuple(rgba)


def _number_attr(element, name):
    default = 0.0 if name in ("x", "y") else None
    raw = element.get(name)
    if raw is None and default is not None:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _same_box(element, box, tolerance=1e-5):
    values = [_number_attr(element, name) for name in ("x", "y", "width", "height")]
    if any(value is None for value in values):
        return False
    return all(abs(value - target) <= tolerance * max(1.0, abs(target))
               for value, target in zip(values, box))


def _is_canvas_background(element, doc, view_box):
    if _local_name(element.tag) != "rect" or element.get("data-fig-id"):
        return False
    if element.get("data-canvas-background", "").lower() == "true":
        return True
    if set(element.attrib) - {"x", "y", "width", "height", "fill"}:
        return False
    if not isinstance(doc, dict):
        return False
    canvas = doc.get("canvas")
    if not isinstance(canvas, dict):
        return False
    background = canvas.get("background")
    if not isinstance(background, str) or background.strip().lower() in ("", "none", "transparent"):
        return False
    if _color_key(element.get("fill")) != _color_key(background):
        return False
    boxes = []
    if view_box is not None:
        boxes.append(tuple(view_box))
    try:
        boxes.append((0.0, 0.0, float(canvas["width_mm"]), float(canvas["height_mm"])))
    except (KeyError, TypeError, ValueError):
        pass
    return any(_same_box(element, box) for box in boxes)


def _remove_canvas_background(root, doc, view_box):
    for element in list(root):
        tag = _local_name(element.tag)
        if tag in ("defs", "title", "desc", "metadata"):
            continue
        if _is_canvas_background(element, doc, view_box):
            root.remove(element)
        break


def _validate_panel(doc, panel_id):
    if panel_id is None:
        return
    if not isinstance(panel_id, str) or not panel_id:
        raise ValueError("panel_id 必须是非空字符串或 None")
    if not isinstance(doc, dict) or not isinstance(doc.get("elements"), list):
        raise ValueError("panel/chart 导出需要包含 elements 数组的 doc")
    matches = [element for element in doc["elements"]
               if isinstance(element, dict) and element.get("id") == panel_id]
    if not matches:
        raise ValueError("panel_id 不存在：" + panel_id)
    if len(matches) != 1:
        raise ValueError("panel_id 在 doc 中不唯一：" + panel_id)
    if matches[0].get("type") not in ("panel", "chart"):
        raise ValueError("panel_id 指向的元素不是 panel 或 chart：" + panel_id)


def _atomic_write(target, data):
    import tempfile

    absolute = os.path.abspath(target)
    parent = os.path.dirname(absolute)
    if parent:
        os.makedirs(parent, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".figraster-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, absolute)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return absolute


def render_alpha(svg, doc, dpi):
    """Audit layer at export resolution without a PNG encode, disk write and decode."""
    root = _parse_svg(svg)
    w, h, box = _root_geometry(root)
    size = _pixel_size(w, h, dpi)
    normalized = _normalize_tree(root, doc, box, True, dpi, 0, _Budget())
    pdf, _ = _open_pdf(normalized, w, h)
    try:
        return _exact_canvas(_pdf_page_rgba(pdf[0], dpi / 72.0, alpha_only=True), size)
    finally:
        pdf.close()


def _export_pdf_source(svg, doc, dpi, transparent, panel_id, raster, bundle):
    """Return a per-format PDFium handle and already validated vector bytes."""
    # Only opaque, full-canvas exports within this request share a conversion.
    # A plain vector page is in physical units. Keep the requested DPI in the
    # key for embedded resources, which can require resolution-specific sampling.
    if panel_id is not None or transparent or not isinstance(svg, str):
        bundle = None
    if bundle is not None:
        cached = bundle.get((svg, None)) or bundle.get((svg, dpi))
        if cached is not None:
            data, width, height = cached
            if raster:
                _pixel_size(width, height, dpi)
                _, pdfium, _ = _load_pdf_engine()
                return pdfium.PdfDocument(data), data, width, height
            return None, data, width, height
        bundle.clear()  # Keep at most one conversion, even with many DPI variants.
    root = _parse_svg(svg)
    width, height, view_box = _root_geometry(root)
    budget = _Budget()
    normalized = _normalize_tree(root, doc, view_box, transparent, dpi, 0, budget)
    if raster:
        _pixel_size(width, height, dpi)
    pdf, data = _open_pdf(normalized, width, height)
    if bundle is not None:
        bundle[svg, dpi if budget.resources else None] = (data, width, height)
    return pdf, data, width, height


def _without_generated_id(data):
    """Accept only PDFium's fresh, unencrypted, non-incremental trailer.

    The input had no file identifier. PDFium adds two copies of a random ID
    while saving. Omit that optional field *after* the xref table, leaving
    every offset, stream, dictionary and reference in the body untouched.
    """
    marker = b"trailer\r\n"
    start = data.rfind(marker, -256)
    if start < 0:
        return None
    tail = data[start + len(marker):]
    match = re.fullmatch(
        rb"(<</Info \d+ 0 R /Root \d+ 0 R /Size \d+)"
        rb"/ID\[<([A-F0-9]{32})><\2>\]"
        rb"(>>\r\nstartxref\r\n(\d{1,10})\r\n%%EOF\r\n)", tail)
    if not match or not data.startswith(b"xref\r\n", int(match[4])):
        return None
    return data[:start + len(marker)] + match[1] + match[3]


def _stable_page_resources(data, root, xref):
    """Sort direct svg2pdf page references without touching any stream or offset."""
    # Use the writer's single-page tree and classic xref, never a search for
    # dictionary-like bytes in an image, a text string or a compressed stream.
    page = root + 2
    tree = (b"\nendobj\n\n%d 0 obj\n<<\n  /Type /Pages\n  /Count 1\n"
            b"  /Kids [%d 0 R]\n>>\nendobj\n" % (root + 1, page))
    table = re.compile(rb"xref\n0 (\d{1,10})\n").match(data, xref)
    if not table or page >= int(table[1]) or tree not in data[:256]:
        return data
    row = table.end() + page * 20
    entry = re.fullmatch(rb"(\d{10}) 00000 n\r\n", data[row:row + 20])
    prefix = b"%d 0 obj\n<<\n  /Type /Page\n  /Resources <<\n" % page
    if not entry or not data.startswith(prefix, int(entry[1])):
        return data
    start = int(entry[1]) + len(prefix)
    end = data.find(b"\n  >>\n  /MediaBox ", start, xref)
    if end < 0 or b"endobj" in data[start:end]:
        return data
    keys = data[start:end]
    for kind, name in ((b"XObject", b"xo"), (b"ExtGState", b"gs")):
        marker = b"    /" + kind + b" <<\n"
        if marker not in keys:
            continue
        before, _, rest = keys.partition(marker)
        refs, sep, after = rest.partition(b"    >>")
        lines = refs.splitlines(keepends=True)
        pattern = re.compile(rb"      /" + name + rb"\d+ \d+ 0 R\n")
        if (not sep or marker in after or not all(pattern.fullmatch(line) for line in lines)
                or len({line.split()[0] for line in lines}) != len(lines)):
            return data
        keys = before + marker + b"".join(sorted(lines)) + sep + after
    if data.startswith(keys, start):
        return data
    view = memoryview(data)
    return b"".join((view[:start], keys, view[end:]))


def _stable_font_pdf(data):
    """Stabilize the resources of a fresh, single-page svg2pdf conversion.

    svg2pdf assigns font objects in hash-map order. PDFium imports the object
    graph in deterministic order, including nested resource dictionaries.
    Reuse a copy of the document instead of creating a timestamped one.
    Do not apply this to user PDFs or silently relax strict replay checks.
    """
    single = data.count(b"  /Subtype /Type0\n") < 2
    if single and b"      /gs1 " not in data and b"      /xo1 " not in data:
        return data
    # Only the simple, one-page output with a bare catalog and producer.
    # Leave unfamiliar writer versions, metadata and document features alone.
    footer = data[-256:].rpartition(b"\ntrailer\n")[2]
    meta = re.fullmatch(
        rb"<<\n  /Size \d+\n  /Root (\d{1,10}) 0 R\n  /Info (\d+) 0 R\n>>\n"
        rb"startxref\n(\d{1,10})\n%%EOF", footer)
    if not meta or not data.startswith(
            b"%PDF-1.7\n%\x80\x80\x80\x80\n\n" + meta[1] +
            b" 0 obj\n<<\n  /Type /Catalog\n  /Pages " + str(int(meta[1]) + 1).encode() +
            b" 0 R\n>>\nendobj\n") or (
            b"\n" + meta[2] + b" 0 obj\n<<\n  /Producer (svg2pdf)\n>>\nendobj\n\nxref\n"
            not in data):
        return data
    if single:
        return _stable_page_resources(data, int(meta[1]), int(meta[3]))
    _, pdfium, _ = _load_pdf_engine()
    try:
        with pdfium.PdfDocument(data) as source, pdfium.PdfDocument(data) as target:
            if len(source) != 1 or source.get_identifier() or source.is_tagged() or (
                    source.get_formtype() or source.count_attachments() or any(source.get_toc())):
                return data
            page = source[0]
            try:
                if pdfium.raw.FPDFPage_GetAnnotCount(page) != 0:
                    return data
                media = page.get_mediabox()
            finally:
                page.close()
            target.import_pages(source)
            target.del_page(0)
            buffer = io.BytesIO()
            target.save(buffer)
        stable = _without_generated_id(buffer.getvalue())
        if stable:
            with pdfium.PdfDocument(stable) as check:
                if len(check) == 1 and check[0].get_mediabox() == media:
                    return stable
    except pdfium.PdfiumError:
        pass  # The original validated conversion is still available.
    return data


def _on_white(image):
    from PIL import Image
    # An opaque canvas already has its exact RGB values. Inspect the actual
    # raster rather than assuming a background rect covered every edge.
    with image.getchannel("A") as alpha:
        opaque = alpha.getextrema() == (255, 255)
    if opaque:
        return image.convert("RGB")
    with Image.new("RGBA", image.size, (255, 255, 255, 255)) as white:
        with Image.alpha_composite(white, image) as result:
            return result.convert("RGB")


def export_svg(svg, doc, path, fmt, dpi=300, panel_id=None, transparent=False, quality=None,
               *, _bundle_pdf=None):
    """Convert a sanitized canonical SVG without network or external file access."""
    try:
        fmt_l = str(fmt).strip().lower()
        if fmt_l == "jpg":
            fmt_l = "jpeg"
        if fmt_l not in ("png", "jpeg", "tiff", "pdf"):
            raise ValueError("不支持的导出格式（%s）" % fmt)
        jpeg_quality = 92
        if fmt_l == "jpeg" and quality is not None:
            q = _finite_number(quality, "quality")
            if not 0 <= q <= 1:
                raise ValueError("JPEG quality 必须在 0 至 1 之间")
            jpeg_quality = max(1, round(q * 100))
        dpi_value = _finite_number(dpi, "dpi")
        if dpi_value <= 0:
            raise ValueError("dpi 必须是正数")
        if not isinstance(transparent, bool):
            raise TypeError("transparent 必须是布尔值")
        if transparent and fmt_l != "png":
            raise ValueError("transparent=true 仅支持 PNG；%s 不会静默改为 RGBA/RGB" % fmt_l.upper())
        _validate_panel(doc, panel_id)
        pdf_document, pdf_data, width_mm, height_mm = _export_pdf_source(
            svg, doc, dpi_value, transparent, panel_id, fmt_l != "pdf", _bundle_pdf)
        try:
            if fmt_l == "pdf":
                output = _stable_font_pdf(pdf_data)
                image = None
            else:
                image = _pdf_to_rgba(pdf_document, width_mm, height_mm, dpi_value)
        finally:
            if pdf_document is not None:
                pdf_document.close()
        if image is not None:
            try:
                buffer = io.BytesIO()
                if fmt_l == "png" and transparent:
                    image.save(buffer, "PNG", dpi=(dpi_value, dpi_value))
                else:
                    with _on_white(image) as opaque:
                        if fmt_l == "png":
                            opaque.save(buffer, "PNG", dpi=(dpi_value, dpi_value))
                        elif fmt_l == "jpeg":
                            opaque.save(buffer, "JPEG", quality=jpeg_quality, dpi=(dpi_value, dpi_value))
                        else:
                            opaque.save(buffer, "TIFF", dpi=(dpi_value, dpi_value))
                output = buffer.getvalue()
            finally:
                image.close()
        return _atomic_write(os.fspath(path), output)
    except (TypeError, FigureInputError):
        raise
    except Exception as exc:
        message = str(exc)
        prefix = "figraster.export_svg："
        if message.startswith(prefix):
            raise
        raise ValueError(prefix + "SVG 导出失败：" + message) from exc


__all__ = ["export_svg"]
