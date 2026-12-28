"""Page checks on canonical chart SVG. Never reposition, resize or rewrite user content."""

from collections import OrderedDict
from hashlib import sha256
import math
import re
import threading
from xml.etree import ElementTree as ET

SVG = "{http://www.w3.org/2000/svg}"
SIDES = ("left", "top", "right", "bottom")
SIDE_NAMES = dict(zip(SIDES, "左上右下"))
TITLES = {"axis-title-x": "横轴标题", "axis-title-y": "纵轴标题", "axis-title-y2": "右轴标题"}
MAX_ISSUES = 12
MAX_ROW_EXAMPLES = 6
MAX_LABEL_PROBES = 12
_INK_LIMIT = 128
_INK_BOUNDS = OrderedDict()
_INK_ENGINE = None
_INK_LOCK = threading.Lock()


def _overhang(page, bounds):
    x, y, w, h = page
    left, top, right, bottom = bounds
    distances = x - left, y - top, right - x - w, bottom - y - h
    return {k: round(v, 3) for k, v in zip(SIDES, distances) if v > 0.0005}


def _describe(element_id, part, over):
    sides = "、".join(f"{SIDE_NAMES[k]}侧 {v:g} mm" for k, v in over.items())
    return f"{element_id} 的{part}超出页面{sides}。"


def _extent(points, pad=0):
    xs, ys = zip(*points)
    return min(xs)-pad, min(ys)-pad, max(xs)+pad, max(ys)+pad


def _rectangle(x, y, w, h):
    return ((x, y), (x+w, y), (x+w, y+h), (x, y+h))


def _rotations(ancestors):
    # Parent panels/groups use page coordinates. Apply the innermost turn first.
    turns = []
    for group in reversed(ancestors):
        transform = group.get("transform")
        if transform:
            turn = re.fullmatch(r"rotate\(([^)]+)\)", transform)
            if not turn:
                raise ValueError("unsupported group transform")
            angle, x, y = map(float, turn[1].split())
            radians = math.radians(angle)
            turns.append((math.cos(radians), math.sin(radians), x, y))
    return turns


def _rotate(x, y, turns):
    for c, s, tx, ty in turns:
        x, y = tx + c*(x-tx) - s*(y-ty), ty + s*(x-tx) + c*(y-ty)
    return x, y


def frame_issue(element_id, box, page, turns=()):
    corners = _rectangle(box["x"], box["y"], box["w"], box["h"])
    over = _overhang(page, _extent(_rotate(x, y, turns) for x, y in corners))
    if over:
        return dict(code="CHART_OUTSIDE_PAGE", element_id=element_id, overflow_mm=over,
                    message=_describe(element_id, "图框", over) + "请调整位置或扩大画布。")


def _clipped_marks(group, page, origin, scale, turns):
    """Use the renderer's actual marker coordinates and stroke, never inferred data ranges."""
    count, rows = 0, []
    for mark in group.iter():
        if mark.get("data-row") is None or not mark.get("data-marker"):
            continue
        pad = float(mark.get("stroke-width", 0)) / 2 if mark.get("stroke") != "none" else 0
        if mark.tag == SVG + "circle":
            points = [(float(mark.get("cx")), float(mark.get("cy")))]
            pad += float(mark.get("r"))
        elif mark.tag == SVG + "rect":
            points = _rectangle(*(float(mark.get(k)) for k in ("x", "y", "width", "height")))
        elif mark.tag == SVG + "polygon":
            points = [tuple(map(float, p.split(","))) for p in mark.get("points").split()]
        else:
            continue
        local = (_rotate(origin[0] + x*scale, origin[1] + y*scale, turns) for x, y in points)
        if _overhang(page, _extent(local, pad*scale)):
            count += 1
            if len(rows) < MAX_ROW_EXAMPLES:
                rows.append(int(mark.get("data-row")))
    return count, rows


def _needs_measurement(text, page, origin, scale):
    # A loose envelope rejects only clearly safe ordinary titles. It never
    # triggers a warning. For rotated panels and rich/custom text use real ink.
    if len(text) or text.get("text-anchor") != "middle":
        return True
    x = origin[0] + float(text.get("x"))*scale
    y = origin[1] + float(text.get("y"))*scale
    em = float(text.get("font-size"))*scale
    rx, ry = (len(text.text or "") * 0.75 + 1) * em, 1.5 * em
    if text.get("transform"):
        if text.get("transform") != f'rotate(-90 {text.get("x")} {text.get("y")})':
            return True
        rx, ry = ry, rx
    return bool(_overhang(page, (x-rx, y-ry, x+rx, y+ry)))


def _title_ink(root, ancestors, text, page):
    """Reuse only successful measurements of the exact same isolated title."""
    from svg_export import _load_pdf_engine

    fragment = ET.Element(root.tag, root.attrib)
    parent = fragment
    for group in ancestors:
        parent = ET.SubElement(parent, group.tag, group.attrib)
    parent.append(text)
    # The viewport, inherited font attributes, transforms and text all affect
    # the fragment. Keep neither the text nor the XML in the cache.
    xml = ET.tostring(fragment, encoding="unicode")
    key = (sha256(xml.encode("utf8")).digest(), page)
    global _INK_ENGINE
    with _INK_LOCK:
        engine = _load_pdf_engine()
        if _INK_ENGINE is not engine:
            _INK_BOUNDS.clear()
            _INK_ENGINE = engine
        if key in _INK_BOUNDS:
            _INK_BOUNDS.move_to_end(key)
            return _INK_BOUNDS[key]
        bounds = _measure_title(xml, page)
        if not all(math.isfinite(v) for v in bounds):
            raise ValueError("non-finite glyph bounds")
        _INK_BOUNDS[key] = bounds
        if len(_INK_BOUNDS) > _INK_LIMIT:
            _INK_BOUNDS.popitem(last=False)
        return bounds


def _measure_title(xml, page):
    """Measure glyphs outside the page too, without rasterizing or converting the whole plot."""
    from svg_export import _open_pdf

    x, y, w, h = page
    pdf, _ = _open_pdf(xml, w, h)
    try:
        sheet = pdf[0]
        try:
            bounds = [obj.get_bounds() for obj in sheet.get_objects()
                      if obj.type in (1, 2)]  # PDFium text and outlined glyphs
        finally:
            sheet.close()
    finally:
        pdf.close()
    visible = [(l, b, r, t) for l, b, r, t in bounds if l < r and b < t]
    if not visible:
        raise ValueError("no measurable glyphs")
    left, bottom, right, top = zip(*visible)
    mm = 25.4/72
    return x + min(left)*mm, y + h - max(top)*mm, x + max(right)*mm, y + h - min(bottom)*mm


def _groups(parent, path=()):
    for child in parent:
        if child.tag != SVG + "g":
            continue
        if child.get("data-chart-type") and child.get("data-fig-id"):
            yield child, path
        else:
            yield from _groups(child, path + (child,))


def _titles(node, path=()):
    for child in node:
        if child.tag == SVG + "g":
            yield from _titles(child, path + (child,))
        elif child.tag == SVG + "text" and child.get("data-chart-part") in TITLES:
            if "".join(child.itertext()).strip():
                yield child, path


def audit(root, doc, charts, chart_box):
    """Inspect only rendered charts in the requested scope. Bound work and reply size."""
    elements = {el["id"]: el for el in charts}
    page = tuple(map(float, root.get("viewBox").split()))
    issues = []
    inspected = probes = 0
    truncated = False
    for group, ancestors in _groups(root):
        key = group.get("data-fig-id")
        if key not in elements:
            continue
        if len(issues) >= MAX_ISSUES:
            truncated = True
            break
        inspected += 1
        turns = _rotations(ancestors)
        frame = frame_issue(key, chart_box(doc, elements[key]), page, turns)
        if frame:
            issues.append(frame)
        tr = re.fullmatch(r"translate\((\S+) (\S+)\) scale\((\S+)\)", group.get("transform", ""))
        if not tr:
            continue
        x, y, scale = map(float, tr.groups())
        if frame:
            count, rows = _clipped_marks(group, page, (x, y), scale, turns)
            if count:
                frame.update(clipped_marks=count, row_indices=rows)
                frame["message"] += f"有 {count} 个点位被裁切，图内行号从 0 起，示例 {rows}。"
        for text, parents in _titles(group):
            if len(issues) >= MAX_ISSUES:
                truncated = True
                break
            if not (turns or any(g.get("transform") for g in parents)
                    or _needs_measurement(text, page, (x, y), scale)):
                continue
            part = text.get("data-chart-part")
            label = TITLES[part]
            path = ancestors + (group,) + parents
            try:
                if probes >= MAX_LABEL_PROBES or len("".join(text.itertext())) > 2048:
                    raise ValueError("title probe limit")
                probes += 1
                over = _overhang(page, _title_ink(root, path, text, page))
            except (ImportError, OSError, RuntimeError, ValueError):
                issues.append(dict(code="TITLE_UNMEASURED", element_id=key, part=part,
                                   message=f"{key} 的{label}未能测量，请手动核对导出边界。"))
                continue
            if over:
                issues.append(dict(code="AXIS_TITLE_OUTSIDE_PAGE", element_id=key, part=part,
                                   measurement="pdf_glyphs",
                                   overflow_mm=over, message=_describe(key, label, over) +
                                   "请缩短标题或留出空间，保留单位。"))
    if inspected:
        return dict(name="export_bounds", status="needs_review" if issues else "checked",
                    charts=inspected, issues=issues, truncated=truncated)
