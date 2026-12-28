"""Optional reader copies for labels in generated data pairs only."""

from collections import OrderedDict
from hashlib import sha256
from threading import Lock
import math
import re
import unicodedata
import xml.etree.ElementTree as ET

from svg_export import SVG_NS, _load_pdf_engine, _open_pdf, _pixel_size, _root_geometry, _svg2pdf_input

_TEXT = "{%s}text" % SVG_NS
_SPAN = "{%s}tspan" % SVG_NS
_NON_ASCII = re.compile(r"[^\x00-\x7f]")
# Some SVG readers ignore a requested system face. They can extract the right
# characters yet paint missing-glyph boxes for enclosed/compatibility forms
# and extended ideographs. This is a review hint, not a coverage test.
_REVIEW_GLYPH = re.compile(r"[\u2e80-\u2fff\u3200-\u4dbf\uf900-\ufaff\U00010000-\U0010ffff]")


def _reader_glyph(char):
    # Width selects characters to inspect, never a font or a physical size.
    # This includes fullwidth sample IDs, kana and supplementary ideographs.
    # Keep narrow and ambiguous marks (e.g. −, ₂, Δ) in their original runs.
    return not char.isspace() and unicodedata.east_asian_width(char) in ("F", "W", "H")


def needs_reader_copy(svg):
    """Skip ASCII geometry without scanning it character by character in Python."""
    return any(_reader_glyph(m[0]) for m in _NON_ASCII.finditer(svg))


def _used_fonts(page, textpage):
    """Use this PDF's actual embedded family. Never guess from the host OS."""
    by_char = {}
    for i, obj in enumerate(page.get_objects(filter=[1], textpage=textpage)):
        if i >= 8192:
            raise ValueError("too many text objects")
        chars = [c for c in obj.extract() if _reader_glyph(c)]
        if not chars:
            continue
        face = obj.get_font()
        name = face.get_family_name()
        if not face.is_embedded or not re.fullmatch(r"[\w][\w .-]{0,79}", name or ""):
            raise ValueError("unidentified font")
        for c in chars:
            if by_char.setdefault(c, name) != name:
                raise ValueError("ambiguous font")
    return by_char


def _align_labels(root, textpage, labels):
    # Some readers apply the parent anchor independently to each new span.
    # Only re-anchor an unambiguous, single-line, page-space label. The
    # original PDF supplies the actual origin, never an estimated text width.
    def visit(node, inherited="start"):
        anchor = node.get("text-anchor", inherited)
        if node.tag == _TEXT and anchor != "start" and needs_reader_copy("".join(node.itertext())):
            label = "".join(node.itertext())
            index = labels.find(label)
            if (node not in root or node.get("transform") or len(node) > 1
                    or index < 0 or labels.count(label) != 1 or not label.strip()
                    or textpage.get_text_range(index, 1) != label[0]):
                raise ValueError("ambiguous label origin")
            x = textpage.get_charbox(index, loose=True)[0] * 25.4 / 72
            node.set("text-anchor", "start")
            node.set("x", f"{x:.5f}")
            if len(node) and "x" in node[0].attrib:
                node[0].set("x", node.get("x"))
        for child in node:
            visit(child, anchor)

    visit(root)


def _explicit_fonts(root, by_char):
    # Only rewrite simple leaves of known generated text. Freeze the traversal
    # before adding spans. Leave existing coordinates and the original SVG alone.
    runs = 0
    for node in list(root.iter()):
        if node.tag not in (_TEXT, _SPAN):
            continue
        if any(needs_reader_copy(child.tail or "") for child in node):
            raise ValueError("unsupported mixed label")
        text = node.text or ""
        if not needs_reader_copy(text):
            continue
        # Do not separate variation selectors or combining marks from a base glyph.
        if len(node) or any(c == "\u200d" or unicodedata.category(c).startswith("M") for c in text):
            raise ValueError("unsupported complex label")
        current = node
        node.text = ""
        for c in text:
            if _reader_glyph(c):
                family = by_char.get(c)
                if not family:
                    raise ValueError("unresolved glyph")
                if current is node or current.tail or current.get("font-family") != family:
                    current = ET.SubElement(node, _SPAN, {"font-family": family})
                    runs += 1
                current.text = (current.text or "") + c
            elif current is node:
                node.text += c
            else:
                current.tail = (current.tail or "") + c
    if not runs:
        raise ValueError("no matching labels")
    return runs


def _snapshot(pdf, root=None):
    page = pdf[0]
    try:
        text = page.get_textpage()
        try:
            if text.count_chars() > 16384:
                raise ValueError("label budget exceeded")
            labels = text.get_text_range()
            mapping = None
            if root is not None:
                mapping = _used_fonts(page, text)
                _align_labels(root, text, labels)
        finally:
            text.close()
        bitmap = page.render(scale=2)
        try:
            return (labels, bitmap.width, bitmap.height, sha256(bitmap.buffer).digest()), mapping
        finally:
            bitmap.close()
    finally:
        page.close()


def compatible_copy(svg, pdf_bytes):
    """Check text and 144 dpi pixels against the delivered one-page PDF."""
    root = ET.fromstring(svg)
    width, height, view = _root_geometry(root)
    if tuple(view) != (0, 0, width, height):
        raise ValueError("unsupported page coordinates")
    w, h = _pixel_size(width, height, 144)
    if w * h > 4_000_000:
        raise ValueError("page budget exceeded")
    _, pdfium, _ = _load_pdf_engine()
    with pdfium.PdfDocument(pdf_bytes) as pdf:
        original, faces = _snapshot(pdf, root)
    runs = _explicit_fonts(root, faces)
    copy = ET.tostring(root, encoding="unicode")
    pdf, _ = _open_pdf(copy, width, height)
    with pdf:
        checked, _ = _snapshot(pdf)
    if checked != original:
        raise ValueError("changed label text or ink")
    data = copy.encode("utf8")
    detail = dict(status="matched_local_pdf", name="figure.compat.svg",
                  sha256=sha256(data).hexdigest(), runs=runs,
                  families=sorted(set(faces.values())), comparison_dpi=144)
    if any(_REVIEW_GLYPH.fullmatch(c) for c in faces):
        detail["requires_font_review"] = True
    return data, detail


# A power of two preserves the PDF engine's binary coordinates, so most
# glyph segments become short integer deltas without decimal rounding.
_GRID_STEP = 256
_GRID = _GRID_STEP ** 2


def _native_points(obj, raw, count):
    from ctypes import c_float

    x, y = c_float(), c_float()
    for i in range(count):
        segment = raw.FPDFPath_GetPathSegment(obj, i)
        if not segment or not raw.FPDFPathSegment_GetPoint(segment, x, y):
            raise ValueError("unreadable outline point")
        yield (raw.FPDFPathSegment_GetType(segment), x.value, y.value,
               raw.FPDFPathSegment_GetClose(segment))


def _fresh_path_blocks(data, expected):
    """Recognize only the in-memory text layer emitted by this svg2pdf writer.

    A different page layout, filter or paint operator takes the native path.
    Nothing from an input or saved PDF is passed to this function.
    """
    header = re.search(rb"\n4 0 obj\n<<\n  /Length (\d{1,7})\n>>\nstream\n", data[:256])
    if not header or b"stream\n" in data[:header.start()]:
        return None
    start = header.end()
    end = start + int(header[1])
    if end - start > 4 * 1024**2 or not data.startswith(b"\nendstream\nendobj\n\n3 0 obj\n", end):
        return None
    groups = data[start:end].split(b"\nf\n", expected + 1)
    if len(groups) != expected + 1 or groups[-1].strip(b"Q\n"):
        return None
    paths = []
    for group in groups[:-1]:
        _, separator, path = group.partition(b" scn\n")
        if not separator or not path.endswith(b"\nh") or not path.partition(b"\n")[0].endswith(b" m"):
            return None
        paths.append(path)
    return paths


def _batch_points(block, raw, count):
    # Convert decimals to the same single-precision points PDFium returns.
    # This saves four native calls per coordinate pair. Fall back as a unit
    # before yielding any coordinates if the writer changes its path syntax.
    from array import array

    if block.translate(None, b"0123456789.- mlch\n"):
        return None
    lines = block.replace(b"\nh", b"!").splitlines()
    if len(lines) > count:
        return None
    try:
        numbers = array("f", map(float, block.translate(None, b"mlch").split()))
    except (ValueError, OverflowError):
        return None
    if len(numbers) != 2 * count:
        return None
    kinds = {b"m": raw.FPDF_SEGMENT_MOVETO, b"l": raw.FPDF_SEGMENT_LINETO,
             b"c": raw.FPDF_SEGMENT_BEZIERTO}
    points = []
    i = 0
    for line in lines:
        close = line.endswith(b"!")
        line = line.removesuffix(b"!")
        op = line[-1:]
        size = 6 if op == b"c" else 2
        if op not in kinds or line[-2:-1] != b" " or line.count(b" ") != size or i + size > len(numbers):
            return None
        end = i + size
        while i < end:
            points.append((kinds[op], numbers[i], numbers[i + 1], close and i + 2 == end))
            i += 2
    return points if i == len(numbers) else None


def _glyph_path(obj, raw, remaining, grid, block=None):
    """Encode a fresh PDFium path, keeping each control point exactly representable."""
    from ctypes import c_float

    count = raw.FPDFPath_CountSegments(obj)
    if not 0 < count <= remaining:
        raise ValueError("unexpected outline size")
    batch = _batch_points(block, raw, count) if block else None
    parts, controls = [], []
    px = py = 0
    for kind, x, y, close in batch or _native_points(obj, raw, count):
        ax, ay = x * grid, y * grid
        if not (math.isfinite(ax) and math.isfinite(ay)):
            raise ValueError("invalid outline point")
        if kind == raw.FPDF_SEGMENT_BEZIERTO:
            controls.extend((ax, ay))
            if len(controls) < 6:
                if close:
                    raise ValueError("incomplete curve")
                continue
            op, points = "C", controls
            controls = []
        elif controls:
            raise ValueError("incomplete curve")
        elif kind == raw.FPDF_SEGMENT_MOVETO:
            op, points = "M", [ax, ay]
            start_x, start_y = ax, ay
        elif kind == raw.FPDF_SEGMENT_LINETO:
            op, points = "L", [ax, ay]
        else:
            raise ValueError("unexpected outline segment")
        if not parts and op != "M":
            raise ValueError("missing move")
        if grid == 1:
            # Keep existing rotations and the original float32 round trip.
            parts.append(op + " ".join(f"{v:.9g}" for v in points))
            if close:
                parts.append("Z")
            continue
        if op != "M":
            # A cubic's controls and endpoint are all relative to its start.
            # If subtraction loses a bit, use absolute coordinates instead.
            deltas = []
            for j, value in enumerate(points):
                origin = py if j % 2 else px
                delta = value - origin
                if c_float(delta).value != delta or origin + delta != value:
                    break
                deltas.append(delta)
            else:
                op, points = op.lower(), deltas
            if op in ("L", "l"):
                if ax == px:
                    op, points = ("v" if op == "l" else "V"), points[1:]
                elif ay == py:
                    op, points = ("h" if op == "l" else "H"), points[:1]
        # No precision loss from rounding or incremental accumulation.
        parts.append(op + " ".join(str(int(v)) if v.is_integer() else str(v) for v in points))
        px, py = ax, ay
        if close:
            parts.append("Z")
            px, py = start_x, start_y
    if controls:
        raise ValueError("incomplete curve")
    return "".join(parts).replace(" -", "-"), count


def _text_layer(node):
    # Preserve the original inherited styles, anchors and rotations. Never
    # convert plot geometry or read paths out of an external PDF.
    for child in list(node):
        if child.tag == "{%s}g" % SVG_NS:
            _text_layer(child)
        elif child.tag != _TEXT:
            node.remove(child)


def _as_outline(node, path, grid):
    label = "".join(node.itertext())
    node[:] = []
    node.text = None
    for key in list(node.attrib):
        if key.startswith("font-") or key in ("x", "y", "text-anchor"):
            del node.attrib[key]
    if grid == 1:
        node.tag = "{%s}path" % SVG_NS
    else:
        # A single 1/65536 transform can drop entire glyphs in librsvg.
        # Two exact binary scales keep the same coordinates and file precision.
        scale = f"scale({1 / _GRID_STEP})"
        attrs = dict(node.attrib)
        node.attrib.clear()
        node.tag = "{%s}g" % SVG_NS
        node.set("transform", scale)
        node = ET.SubElement(node, "{%s}path" % SVG_NS, attrs)
        node.set("transform", scale)
    node.set("aria-label", label)
    node.set("d", path)
    ET.SubElement(node, "{%s}title" % SVG_NS).text = label


# Cache verified geometry only. No source SVG, text, PDF handles or tables.
# At most four entries of 384 KiB of path data for the current font catalog.
_OUTLINES = OrderedDict()
_OUTLINE_LOCK = Lock()
_OUTLINE_CATALOG = None


def _trace_layer(pdf, layer, raw, compact, blocks=None):
    # One path per label in paint order. Refuse split or elided runs.
    paths = []
    page = pdf[0]
    try:
        remaining = 80000
        pairs = zip(list(layer.iter(_TEXT)), page.get_objects(), strict=True)
        for i, (node, obj) in enumerate(pairs):
            if obj.type != raw.FPDF_PAGEOBJ_PATH:
                raise ValueError("unexpected object in text layer")
            grid = _GRID if compact and not node.get("transform") else 1
            path, count = _glyph_path(obj, raw, remaining, grid, blocks[i] if blocks else None)
            remaining -= count
            _as_outline(node, path, grid)
            paths.append((path, grid))
    finally:
        page.close()
    return tuple(paths)


def _verified_paths(layer, engine, pdfium, fonts):
    global _OUTLINE_CATALOG
    source = ET.tostring(layer, encoding="unicode")
    key = sha256(source.encode("utf8")).digest()
    catalog = (engine, pdfium, fonts, fonts.len())
    with _OUTLINE_LOCK:
        if _OUTLINE_CATALOG != catalog:
            _OUTLINES.clear()
            _OUTLINE_CATALOG = catalog
        if key in _OUTLINES:
            _OUTLINES.move_to_end(key)
            return _OUTLINES[key]
    # These two documents never leave memory. Avoid deflating them only to
    # inflate them immediately for verification. The delivered PDF is separate.
    options = engine.ConversionOptions(embed_text=False, compress=False)
    data = engine.svg_to_pdf(source, fonts, options)
    blocks = _fresh_path_blocks(data, len(list(layer.iter(_TEXT))))
    with pdfium.PdfDocument(data) as pdf:
        original, _ = _snapshot(pdf)
        # Some readers apply small transforms differently. Retry with
        # absolute coordinates only if compact encoding changes the ink.
        for compact in (True, False):
            if not compact:
                layer = ET.fromstring(source)
            paths = _trace_layer(pdf, layer, pdfium.raw, compact, blocks if compact else None)
            proof_data = engine.svg_to_pdf(ET.tostring(layer, encoding="unicode"), fonts, options)
            with pdfium.PdfDocument(proof_data) as proof:
                checked, _ = _snapshot(proof)
            if original == checked:
                break
        else:
            raise ValueError("changed outlined text layer")
    if sum(len(path) for path, _ in paths) <= 384 * 1024:
        with _OUTLINE_LOCK:
            if _OUTLINE_CATALOG == catalog:
                _OUTLINES[key] = paths
                if len(_OUTLINES) > 4:
                    _OUTLINES.popitem(last=False)
    return paths


def outlined_copy(svg):
    """Provide a separate font-independent SVG after primary export succeeded."""
    root = ET.fromstring(svg)
    w, h, view = _root_geometry(root)
    if tuple(view) != (0, 0, w, h) or math.prod(_pixel_size(w, h, 144)) > 4_000_000:
        raise ValueError("unsupported outline page")
    labels = list(root.iter(_TEXT))
    if not 0 < len(labels) <= 512 or sum(len("".join(n.itertext())) for n in labels) > 4096:
        raise ValueError("unsupported label count")
    layer = ET.fromstring(_svg2pdf_input(svg, w, h))
    _text_layer(layer)
    paths = _verified_paths(layer, *_load_pdf_engine())
    for node, (path, grid) in zip(labels, paths, strict=True):
        _as_outline(node, path, grid)
    data = ET.tostring(root, encoding="utf-8")
    return data, dict(name="figure.outlined.svg", status="matched_text_outlines",
                      labels=len(labels), sha256=sha256(data).hexdigest(), comparison_dpi=144)
