"""Checks on the exported SVG, including rasterised foreground layers."""

from contextlib import nullcontext
from copy import copy
import csv
from hashlib import sha256
import json
import math
import re
import xml.etree.ElementTree as ET

from figure_input import FigureInputError

SVG = "{http://www.w3.org/2000/svg}"
NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"


def measurement_hash(doc):
    """Track the generated chart data, independently of presentation or JS number spelling."""

    def normalize(v):
        if isinstance(v, float) and v.is_integer():
            return int(v)
        if isinstance(v, list):
            return [normalize(x) for x in v]
        if isinstance(v, dict):
            return {k: normalize(x) for k, x in v.items()}
        return v

    meta = doc["meta"]
    inputs = {
        "recipe": meta.get("recipe"),
        "bindings": meta.get("pair_bindings"),
        "metrics": meta.get("metrics"),
    }
    for item in doc["elements"]:
        if item.get("id") not in ("plot-a", "plot-b"):
            continue
        chart = item.get("chart") or {}
        data = chart.get("data") or {}
        table = data.get("inline") or {}
        inputs[item["id"]] = [
            chart.get("chartType"),
            chart.get("mapping"),
            chart.get("statistics"),
            table.get("columns"),
            table.get("rows"),
        ]
    raw = json.dumps(normalize(inputs), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def pair_source_issue(meta, panel, data):
    if (panel not in ("plot-a", "plot-b") or not isinstance(meta, dict)
            or meta.get("recipe") not in ("kinetics_dsf", "her_raman")
            or "pair_measurements_v1" not in meta):
        return
    from pair_data import source_mapping_matches

    if not source_mapping_matches(meta, panel, data):
        return dict(code="PAIR_SOURCE_CHANGED", element_id=panel, severity="error",
                    message=f"PAIR_SOURCE_CHANGED：{panel} 数据点与原表行列或来源记录不一致。请用原始输入核对后重新生成双图。")


def verify_measurements(doc):
    """Raise on contradictory measurements or return non-blocking axis reviews.

    Existing projects without a binding remain readable and exportable.
    """
    meta = doc.get("meta")
    if not isinstance(meta, dict) or "pair_measurements_v1" not in meta:
        return
    if meta["pair_measurements_v1"] != measurement_hash(doc):
        raise FigureInputError(
            "PAIR_DATA_CHANGED",
            "PAIR_DATA_CHANGED：双图数据或分组已更改，旧标注可能失效。请撤销数据修改，或用原 pair.json 换表重算后导出。",
            "doc",
            "undo_or_refresh_pair",
        )

    for el in doc.get("elements", []):
        issue = pair_source_issue(meta, el.get("id"), (el.get("chart") or {}).get("data") or {})
        if issue:
            raise FigureInputError(issue["code"], issue["message"], "doc", "undo_or_refresh_pair")

    # A units-only edit changes the interpretation without changing any point.
    # Scope to projects with the new binding and initial style metadata.
    if "pair_semantics" not in meta or not meta.get("pair_bindings"):
        return
    from pair_semantics import check_rate_edit, check_semantics

    binding = meta["pair_bindings"]
    axes = {
        el["id"]: el["chart"].get("axes", {})
        for el in doc["elements"]
        if el.get("type") == "chart"
    }
    original = meta.get("pair_style_origin", {}).get("items", {})
    fields = {
        "x_label": ("plot-a", "xLabel"), "y_label": ("plot-a", "yLabel"),
        "right_x_label": ("plot-b", "xLabel"), "right_y_label": ("plot-b", "yLabel"),
    }
    before = {f: original.get(plot, {}).get("axes", {}).get(key) or ""
              for f, (plot, key) in fields.items()}
    for field in ("x_label", "y_label"):
        if not before[field]:
            before[field] = meta.get("pair_labels", {}).get(field) or ""
    # An explicitly removed label is different from an unspecified option.
    after = {f: axes[plot].get(key) or "" for f, (plot, key) in fields.items()}
    # Old projects may have passed earlier parsers that ignored parts of a
    # unit. Validate the bound headers even when the displayed axes are intact.
    semantics = check_semantics(
        meta["recipe"], {"columns": binding["left"]}, {"columns": binding["right"]},
        {}, {"headers": meta["metrics"].get("headers", [])},
        x_label=after["x_label"], y_label=after["y_label"],
        right_labels=(after["right_x_label"], after["right_y_label"]),
    )
    issues = []

    def review(field, message, code="PAIR_AXIS_REVIEW"):
        issues.append(dict(
            element_id=fields[field][0], code=code, message=message, field=field,
            original=before[field], expected=before[field], actual=after[field],
            next_action="review_units", blocking=False,
        ))

    # Source-only warnings (e.g. unspecified fluorescence type) belong to the
    # original report. Do not turn a harmless style change into a new warning.
    for warning in semantics.get("axis_warnings", []):
        field = warning["field"]
        if before[field] != after[field] or field in meta.get("pair_labels", {}):
            review(field, warning["message"])
    if meta["recipe"] == "kinetics_dsf" and before["y_label"] != after["y_label"]:
        warning = check_rate_edit(before["y_label"], after["y_label"])
        if warning:
            review("y_label", warning, "PAIR_RATE_REVIEW")
    return issues


def inspect_pair_labels(doc):
    """Check a bound pair only after validating the measurements it refers to.

    Refresh may discard old annotations and recompute them, so keep this separate
    from verify_measurements. Never offer a text repair based on stale values.
    """
    axis_issues = verify_measurements(doc)
    meta = doc.get("meta") or {}
    if (
        not isinstance(meta, dict)
        or "pair_measurements_v1" not in meta
        or meta.get("recipe")
        not in (
            "her_raman",
            "kinetics_dsf",
        )
    ):
        return dict(status="not_applicable", issues=[], repairable=[], repair_ops=[])
    from pair_annotations import annotation_report
    from pair_guides import guide_report

    notes = annotation_report(doc)["issues"]
    issues = notes + guide_report(doc)["issues"]
    issues.extend(axis_issues or [])
    repairable, ops = [], []
    for issue in notes:
        key = issue["element_id"]
        targets = [el for el in doc["elements"] if el.get("id") == key]
        if (
            not key
            or not issue["expected"]
            or len(targets) != 1
            or targets[0].get("type") != "text"
        ):
            continue
        repairable.append(key)
        if issue["blocking"]:
            ops.append(dict(op="set_text", targets=[key], text=issue["expected"]))
    status = (
        "issue"
        if any(item["blocking"] for item in issues)
        else "needs_review" if issues else "pass"
    )
    return dict(status=status, issues=issues, repairable=repairable, repair_ops=ops)


def verify_for_export(doc):
    report = inspect_pair_labels(doc)
    blocked = [item for item in report["issues"] if item["blocking"]]
    if blocked:
        guides = any(item["element_id"] == "plot-b" for item in blocked)
        code = "PAIR_GUIDE_CONFLICT" if guides else "PAIR_ANNOTATION_CONFLICT"
        details = "；".join(item["element_id"] + " " + item["message"] for item in blocked)
        hint = (
            "请撤销图例或辅助线的修改，或用原表重算。"
            if guides
            else "请在工作台点「核对标注」或调用 figure_check，核实后恢复对应文字。"
        )
        raise FigureInputError(
            code,
            f"{code}　{details} {hint}",
            "doc.elements",
            "undo_or_refresh_pair" if guides else "review_pair_annotations",
            element_ids=[item["element_id"] for item in blocked],
        )
    return report


def peak_ink(root, doc, dpi=300):
    """Separate the two Raman labels only when their ink could meet."""
    from svg_export import render_alpha

    labels = [root.find(f".//{SVG}text[@data-fig-id='peak-{k}']") for k in "DG"]
    if any(el is None for el in labels):
        return None
    # Fast rejection for the standard single-line, centred numeric labels.
    # An em per character is deliberately generous. Edited transforms, fonts
    # and rich text go through the raster check instead of guessing bounds.
    if all(
        el in root
        and not el.get("transform")
        and el.get("font-family") == "DejaVu Sans"
        and el.get("text-anchor") == "middle"
        and len(el) == 1
        and el[0].attrib == {"x": el.get("x")}
        and all(re.fullmatch(NUM, el.get(attr, "")) for attr in ("x", "y", "font-size"))
        and re.fullmatch(r"[DG] +[\d.]+", el[0].text or "")
        for el in labels
    ):
        d, g = labels
        em = max(float(el.get("font-size")) for el in labels)
        dx = abs(float(d.get("x")) - float(g.get("x")))
        dy = abs(float(d.get("y")) - float(g.get("y")))
        if dy > 2 * em or dx > em * max(len(el[0].text) for el in labels):
            return None

    def layer(target):
        def isolate(node):
            copy = ET.Element(node.tag, node.attrib)
            for child in node:
                if child is target:
                    copy.append(child)
                elif child.tag == SVG + "g":
                    group = isolate(child)
                    if len(group):
                        copy.append(group)
            return copy

        with render_alpha(ET.tostring(isolate(root), encoding="unicode"), doc, dpi) as alpha:
            return alpha.point(lambda n: 255 if n > 60 else 0)

    return tuple(layer(el) for el in labels)


def _ms_bar_ink(bar, backing, label):
    """Remove only the covered area of this bar from the collision probe."""
    if not (bar.tag == backing.tag == SVG + "rect" and label.tag == SVG + "text"
            and "data-ms-value" in bar.attrib and label.get("data-ms-value-label") == "true"
            and backing.get("fill") == "white" and backing.get("fill-opacity") == "0.9"
            and not bar.get("transform") and not backing.get("transform")):
        return bar
    try:
        x, y, w, h = (float(bar.get(k)) for k in ("x", "y", "width", "height"))
        a, b, u, v = (float(backing.get(k)) for k in ("x", "y", "width", "height"))
    except (TypeError, ValueError):
        return bar
    if not (x <= a < a + u <= x + w and y <= b < b + v <= y + h):
        return bar
    # The white backing leaves 10% of the bar, below the ink cutoff. A hole
    # in this series only keeps lines, other bars and all labels testable.
    return ET.Element(SVG + "path", {
        "fill-rule": "evenodd",
        "d": f"M{x} {y}h{w}v{h}h{-w}Z M{a} {b}h{u}v{v}h{-u}Z",
    })


def _mask_inset_background(tree, rect, index):
    """An opaque inset backing covers earlier layers, never the inset itself."""
    if not (len(tree) and rect.get("data-fig-id", "").startswith("shape-insetbg-")
            and rect.get("fill", "").lower() in {"#ffffff", "#fff", "white"}
            and not any(k in rect.attrib for k in ("style", "transform", "clip-path", "mask",
                                                    "opacity", "fill-opacity", "rx", "ry"))):
        return
    try:
        x, y, w, h = (float(rect.get(k)) for k in ("x", "y", "width", "height"))
    except (TypeError, ValueError):
        return
    if not (w > 0 and h > 0):
        return
    a, b, u, v = map(float, tree.get("viewBox").split())
    clip_id = f"audit-inset-{index}"
    prior = ET.Element(SVG + "g", {"clip-path": f"url(#{clip_id})"})
    prior.extend(tree)
    del tree[:]
    clip = ET.SubElement(ET.SubElement(tree, SVG + "defs"), SVG + "clipPath", id=clip_id)
    ET.SubElement(clip, SVG + "path", {
        "clip-rule": "evenodd",
        "d": f"M{a} {b}h{u}v{v}h{-u}Z M{x} {y}v{h}h{w}v{-h}Z",
    })
    tree.append(prior)


def inspect_svg(svg, doc):
    """Use the same converter and fonts as production. No guessed character widths."""
    root = ET.fromstring(svg)
    left, top, width, height = map(float, root.get("viewBox").split())
    pad = 5
    dpi = 300
    scope = "text vs canvas / chart series / guides / error bars / axis frames / independent text"
    if next(root.iter(SVG + "text"), None) is None:
        return dict(status="pass", issues=[], overlap_mm=None, dpi=dpi, scope=scope)
    if (width + 2 * pad) * (height + 2 * pad) * (dpi / 25.4) ** 2 > 16000000:
        return dict(status="needs_review", issues=["画布过大，未做分层像素检查"])

    from PIL import ImageChops
    from svg_export import _visible_label, render_alpha

    text_overlaps = []

    def mask_element(el):
        # Keep hidden content hidden. For visible translucent labels, avoid
        # multiplying the probe opacity by a second user-specified opacity.
        if "opacity" not in el.attrib and "fill-opacity" not in el.attrib:
            return el
        mask = copy(el)
        mask.attrib = dict(el.attrib)
        for attr in ("opacity", "fill-opacity"):
            value = el.get(attr, "")
            if re.fullmatch(NUM, value) and float(value) > 60 / 255:
                del mask.attrib[attr]
        return mask

    def layer(text, subset=None):
        tree = ET.Element(root.tag, root.attrib)
        tree.set("width", f"{width+2*pad}mm")
        tree.set("height", f"{height+2*pad}mm")
        tree.set("viewBox", f"{left-pad} {top-pad} {width+2*pad} {height+2*pad}")

        def collect(node, target):
            for index, el in enumerate(node):
                if el.tag == SVG + "g":
                    group = ET.Element(el.tag, mask_element(el).attrib if text else el.attrib)
                    collect(el, group)
                    if len(group):
                        target.append(group)
                elif node is root and el.tag == SVG + "rect" and not el.get("data-chart-part"):
                    _mask_inset_background(target, el, index)
                elif text and el.tag == SVG + "text":
                    # Isolate metric notes and peak labels from titles and chart text.
                    annotation = el.get("data-fig-id", "").startswith(("note-", "peak-"))
                    if subset is not None and annotation != subset:
                        continue
                    # Composite one label (including its own rich text) as a unit.
                    # One layer can cover at most half a pixel. Two opaque glyphs
                    # produce 1 - (1 - 0.5)^2 = 0.75, regardless of their colours.
                    ET.SubElement(target, SVG + "g", opacity="0.5").append(mask_element(el))
                elif not text and el.get("data-chart-part") in (
                    "series",
                    "axis-frame",
                    "baseline",
                    "height-guide",
                    "tm-guide",
                    "error-bar",
                ):
                    if node.get("data-render") == "ms-composition" and index + 2 < len(node):
                        el = _ms_bar_ink(el, node[index + 1], node[index + 2])
                    target.append(el)

        collect(root, tree)
        if not len(tree):
            return None
        with render_alpha(ET.tostring(tree, encoding="unicode"), doc, dpi) as alpha:
            if text:
                # Ignore antialias fringes. With one solid stroke this requires
                # about 1/4 coverage from the other (128 + 64/4).
                overlap = alpha.point(lambda n: 255 if n > 143 else 0).getbbox()
                if overlap:
                    text_overlaps.append(overlap)
            threshold = 30 if text else 60
            return alpha.point(lambda n: 255 if n > threshold else 0)

    issues = []
    peak_overlap = None
    note_overlap = None
    if doc.get("meta", {}).get("recipe") in ("her_raman", "kinetics_dsf"):
        notes, other = layer(True, True), layer(True, False)
        if notes is not None and other is not None:
            note_overlap = ImageChops.multiply(notes, other).getbbox()
            if note_overlap:
                issues.append("峰位或结果标注与其他文字相交")
            ink = ImageChops.lighter(notes, other)
        else:
            ink = notes if notes is not None else other
        if doc["meta"]["recipe"] == "her_raman":
            peaks = peak_ink(root, doc, dpi)
            if peaks:
                peak_overlap = ImageChops.multiply(*peaks).getbbox()
            if peak_overlap:
                issues.append("D 峰与 G 峰标注相交，请将两处文字向左右分开")
    else:
        ink = layer(True)
    if text_overlaps and not peak_overlap:
        issues.append("独立文字标注相交，请错开标题、面板标号或图内文字")
    box = ink.getbbox() if ink is not None else None
    edge = pad * dpi / 25.4
    if not box:
        if _visible_label(root):
            issues.append("未检出可见文字")
    elif min(box[0], box[1], ink.width - box[2], ink.height - box[3]) < edge:
        issues.append("文字触及或超出画布")
    # Only direct labels have page-space anchors, nested text inherits its
    # parent transforms and is checked in the rendered ink layer above.
    for el in root.findall(SVG + "text"):
        if el.get("data-fig-id") and not el.get("transform"):
            x, y = float(el.get("x", 0)), float(el.get("y", 0))
            if x < left or x > left + width or y < top or y > top + height:
                issues.append("标注锚点越界 " + el.get("data-fig-id"))
    marks = layer(False) if box else None
    overlap = ImageChops.multiply(ink, marks).getbbox() if marks is not None else None
    if overlap:
        issues.append("文字与曲线、点、误差棒或轴框相交")
    # Coordinates are relative to the exported page, including cropped panels.
    overlap = overlap or note_overlap or (text_overlaps[0] if text_overlaps else None)
    overlap_mm = [round(n * 25.4 / dpi - pad, 2) for n in overlap] if overlap else None
    if peak_overlap and not overlap:
        overlap_mm = [round(n * 25.4 / dpi, 2) for n in peak_overlap]
    return dict(
        status="issue" if issues else "pass",
        issues=issues,
        overlap_mm=overlap_mm,
        dpi=dpi,
        scope=scope,
    )


def scale(raw):
    lo, hi, start, end = map(float, raw.split())
    return lambda v: start + (v - lo) * (end - start) / (hi - lo)


def verify_guides(group, metrics, rows, line, issues):
    """Check the actual guide endpoints against the source and reported measurements."""
    sx, sy = (scale(line.get("data-" + axis + "-scale")) for axis in "xy")

    def check(part, expected):
        lines = group.findall(f".//{SVG}line[@data-chart-part='{part}']")
        if len(lines) != len(expected):
            issues.append(part + " 标线数量不符")
            return
        for node, values in zip(lines, expected):
            if any(
                abs(float(node.get(k)) - v) > 0.03
                for k, v in zip(("x1", "y1", "x2", "y2"), values)
            ):
                issues.append(part + " 标线与计算值不符")

    if "baseline" in metrics:
        base = metrics["baseline"]

        def fitted(x):
            return sy(base["slope"] * x + base["intercept"])

        lo, hi = min(r[0] for r in rows), max(r[0] for r in rows)
        check("baseline", [(sx(lo), fitted(lo), sx(hi), fitted(hi))])
        check(
            "height-guide",
            [
                (sx(x), fitted(x), sx(x), sy(y))
                for x, y in zip((metrics["D"], metrics["G"]), metrics["raw_heights"])
            ],
        )
        bands = group.findall(f".//{SVG}rect[@data-chart-part='baseline-window']")
        if len(bands) != len(base["windows"]) or any(
            abs(float(band.get("x")) - sx(max(lo, a))) > 0.03
            or abs(float(band.get("width")) - (sx(min(hi, b)) - sx(max(lo, a)))) > 0.03
            for band, (a, b) in zip(bands, base["windows"])
        ):
            issues.append("基线窗口与计算区间不符")
        labels = [t.text for t in group.findall(f".//{SVG}text[@data-chart-part='guide-label']")]
        if labels != [f"Raw ID/IG = {metrics['raw_ratio']:.4f}", "Linear baseline"]:
            issues.append("原始峰比或基线图例缺失")
    else:
        bottom = float(line.get("data-y-scale").split()[2])
        points = {(name, x): y for x, y, name in rows}
        check(
            "tm-guide",
            [(sx(t), bottom, sx(t), sy(points[name, t])) for name, t in metrics["tm"].items()],
        )


def _check_legend(group, paths, labels, issues, panel):
    """Verify each rendered swatch and its text against the same named path."""
    curves = {path.get("data-series-key"): path for path in paths}
    seen = set()
    for legend in group.findall(f".//{SVG}g[@data-legend-pos]"):
        sample = None
        for node in legend:
            if node.tag == SVG + "line":
                sample = node
            elif node.tag == SVG + "text" and node.get("data-chart-part") == "legend":
                key = node.get("data-series-key")
                curve = curves.get(key)
                if key in seen or labels.get(key) != "".join(node.itertext()):
                    issues.append(panel + " 图例文字未对应原系列")
                if (sample is None or curve is None or any(
                        sample.get(attr) != curve.get(attr)
                        for attr in ("stroke", "stroke-width", "stroke-dasharray"))):
                    issues.append(panel + " 图例与曲线颜色、线宽或线型不符")
                seen.add(key)
                sample = None
    if seen != set(labels):
        issues.append(panel + " 图例与系列不符")


def _tick_matches(text, value, pos, bounds, line, axis):
    """Calibrate a visible linear tick against source values at the two path extrema."""
    if not math.isfinite(value) or not math.isfinite(pos):
        return False
    (lo, start), (hi, end) = bounds
    if not hi > lo or start == end:
        # A constant series cannot calibrate this axis independently.
        lo, hi, start, end = map(float, line.get("data-" + axis + "-scale").split())
        if start == end:
            return False
    ratio = (pos - start) / (end - start)
    expected = lo + ratio * (hi - lo)
    # SVG coordinates are rounded to 0.01 px, including both anchor points.
    tolerance = (0.02 + 0.01 * abs(ratio)) * abs((hi - lo) / (end - start))
    # fmtTicks rounds to six decimals, switching to three significant figures
    # for scientific notation. Never infer precision from arbitrary user text.
    if value and "e" in text.lower():
        tolerance += 0.005 * 10.0 ** math.floor(math.log10(abs(value)))
    elif value and abs(value) >= 1e-6:
        tolerance += 0.5e-6
    return abs(value - expected) <= tolerance


def _check_ticks(group, el, line, bounds, dpi, issues):
    chart = el["chart"]
    pres = chart["presentation"]
    plot = pres.get("plot", {})
    unit = dpi / 72
    # drawFrameAxes offsets the baseline using the base font, even when
    # presentation.axes overrides the displayed font for one axis.
    font = (chart["axes"].get("tickLabelSizePt") or el.get("style", {}).get("fontSizePt") or 7) * unit
    length = plot.get("tickLengthPt", 3) * unit
    outward = plot.get("tickDirection") == "out"
    for axis, other in (("x", "y"), ("y", "x")):
        hidden = pres.get("axes", {}).get(axis, {}).get("tick", {}).get("hidden") is True
        problem = el["id"] + " " + axis + " 轴刻度"
        ticks = group.findall(f".//{SVG}text[@data-chart-part='axis-tick-{axis}']")
        if bool(ticks) == hidden:
            issues.append(problem + "可见性不符")
            continue
        base = float(line.get("data-" + other + "-scale").split()[2])
        direction = 1 if axis == "x" else -1
        end = base + direction * (length if outward else -length)
        offset = 1.25 * font if axis == "x" else -2 * unit - (length if outward else 0)
        marks = []
        if length > 0:
            # Primary marks are untagged. Ignore gridlines, mirror/minor
            # ticks and legend samples, and allow the renderer to thin x ticks.
            for mark in group.iter(SVG + "line"):
                if mark.get("data-chart-part") or mark.get("transform"):
                    continue
                try:
                    if (abs(float(mark.get(other + "1")) - min(base, end)) <= 0.03
                            and abs(float(mark.get(other + "2")) - max(base, end)) <= 0.03):
                        marks.append((float(mark.get(axis + "1")), float(mark.get(axis + "2"))))
                except (TypeError, ValueError):
                    continue
            if len(marks) != len(ticks):
                issues.append(problem + "线与标签数量不符")
                continue
        prior = -math.inf
        for index, node in enumerate(ticks):
            try:
                pos = float(node.get(axis)) - (0.35 * font if axis == "y" else 0)
                text = "".join(node.itertext()).strip().replace("−", "-")
                value = float(text)
                valid = (not node.get("transform") and re.fullmatch(NUM, text) and value > prior
                         and abs(float(node.get(other)) - (base + offset)) <= 0.03
                         and (not marks or all(abs(v - pos) <= 0.03 for v in marks[index]))
                         and _tick_matches(text, value, pos, bounds[axis], line, axis))
            except (TypeError, ValueError):
                valid = False
            if not valid:
                issues.append(problem + "数值或位置不符")
                break
            prior = value


def readback(svg, doc, path=None):
    root = ET.fromstring(svg)
    issues, count, bars = [], 0, 0
    with (
        open(path, "w", newline="", encoding="utf-8-sig") if path is not None else nullcontext()
    ) as stream:
        # Preview still reads every point and its source, but no CSV is consumed.
        writer = csv.writer(stream) if stream is not None else None
        if writer is not None:
            writer.writerow([
                "panel", "source", "data_row_1based", "columns", "series",
                "x", "y", "n", "sd", "svg_x", "svg_y", "match",
            ])
        for el in doc["elements"]:
            if el["type"] != "chart":
                if el["type"] == "text":
                    t = root.find(f".//{SVG}text[@data-fig-id='{el['id']}']")
                    if t is None or "".join(t.itertext()) != el["text"]:
                        issues.append("文字缺失或改变 " + el["id"])
                continue
            panel = el["id"]
            group = root.find(f".//{SVG}g[@data-fig-id='{panel}']")
            axes = el["chart"]["axes"]
            for axis in ("x", "y"):
                title = group.find(f".//{SVG}text[@data-chart-part='axis-title-{axis}']")
                if title is None or "".join(title.itertext()) != axes[axis + "Label"]:
                    issues.append(panel + " 轴名或单位不符 " + axis)
            data = el["chart"]["data"]
            rows = data["inline"]["rows"]
            series = {}
            for i, p in enumerate(rows):
                series.setdefault(p[2], []).append(i)
            paths = group.findall(f".//{SVG}path[@data-chart-part='series']")
            if len(series) > 1:
                pair = el["chart"]["presentation"]["pair"]
                suffix = pair.get("legendSuffix", {})
                expected = {"group|series|s:" + k: k + suffix.get(k, "") for k in series}
                legends = group.findall(f".//{SVG}text[@data-chart-part='legend']")
                if sorted("".join(t.itertext()) for t in legends) != sorted(expected.values()):
                    issues.append(panel + " 图例与系列不符")
                elif pair.get("autoLegend") is True:
                    _check_legend(group, paths, expected, issues, panel)
            err = group.findall(f".//{SVG}path[@data-chart-part='error-bar']")
            if panel == "plot-b" and paths:
                verify_guides(group, doc["meta"]["metrics"], rows, paths[0], issues)
            byrow = {int(e.get("data-row")): e for e in err}
            if len(paths) != len(series) or len(err) != sum(len(p) == 4 for p in rows):
                issues.append(panel + " 系列或误差棒数量不符")
            x_bounds = [(math.inf, 0), (-math.inf, 0)]
            y_bounds = [(math.inf, 0), (-math.inf, 0)]
            for name, ids in series.items():
                ps = [
                    p
                    for p in paths
                    if len(series) == 1 or p.get("data-series-key") == "group|series|s:" + name
                ]
                if len(ps) != 1:
                    issues.append(panel + " 找不到系列 " + name)
                    continue
                line = ps[0]
                sx, sy = scale(line.get("data-x-scale")), scale(line.get("data-y-scale"))
                pairs = re.findall(r"[ML]\s*(" + NUM + r")\s+(" + NUM + ")", line.get("d"))
                if len(pairs) != len(ids):
                    issues.append(panel + " 点数不符 " + name)
                for i, pair in zip(sorted(ids, key=lambda k: rows[k][0]), pairs):
                    x, y, _, *sd = rows[i]
                    px, py = map(float, pair)
                    if x < x_bounds[0][0]:
                        x_bounds[0] = (x, px)
                    if x > x_bounds[1][0]:
                        x_bounds[1] = (x, px)
                    if y < y_bounds[0][0]:
                        y_bounds[0] = (y, py)
                    if y > y_bounds[1][0]:
                        y_bounds[1] = (y, py)
                    ok = abs(px - sx(x)) < 0.03 and abs(py - sy(y)) < 0.03
                    if sd:
                        values = (
                            list(map(float, re.findall(NUM, byrow[i].get("d"))))
                            if i in byrow
                            else []
                        )
                        expected = [sx(x), sy(y + sd[0]), sy(y - sd[0])]
                        ok = (
                            ok
                            and len(values) >= 3
                            and all(abs(v - w) < 0.03 for v, w in zip(values, expected))
                        )
                        bars += int(ok)
                    cell = data["source_cells"][i]
                    record = (
                        panel, data["source_info"]["file_name"], cell["row"],
                        "|".join(cell["columns"]), name, x, y, cell["n"],
                        sd[0] if sd else "", px, py, ok,
                    )
                    if writer is not None:
                        writer.writerow(record)
                    count += 1
                    if not ok and len(issues) < 10:
                        issues.append(f"{panel} {name} 数据行 {cell['row']} 几何不符")
            if paths:
                _check_ticks(group, el, paths[0], {"x": x_bounds, "y": y_bounds},
                             doc["canvas"]["dpi"], issues)
    return dict(
        status="issue" if issues or not count else "pass", points=count, bars=bars, issues=issues
    )
