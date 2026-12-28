"""Pure XRD coordinate conversion, intensity/background processing, and SVG draft audit/repair."""

import csv
import hashlib
import json
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

import numpy as np


SCHEMA_VERSION = "xrd-analysis/v1"
SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
ET.register_namespace("dc", "http://purl.org/dc/elements/1.1/")
ET.register_namespace("cc", "http://creativecommons.org/ns#")
ET.register_namespace("rdf", "http://www.w3.org/1999/02/22-rdf-syntax-ns#")

MISSING_TOKENS = {"", "na", "nan", "null", "none", "--"}
COMMENT_PREFIXES = ("#", ";", "*", "//")
ANGLE_ALIASES = ("2theta", "two_theta", "twotheta", "2θ", "angle", "角度", "衍射角")
INTENSITY_ALIASES = ("intensity", "counts", "cps", "counts/s", "强度", "计数")


def _key(value):
    return re.sub(r"[\s_()<>/\[\]{}.-]+", "", str(value)).lower()


def _strip_unit_suffix(value):
    text = str(value).strip()
    return re.sub(
        r"\s*[(/\[]\s*(?:deg(?:rees?)?|°|rad(?:ians?)?|counts(?:/s)?|cps|a\.?u\.?|%|Å|nm)\s*[)\]]?\s*$",
        "",
        text,
        flags=re.IGNORECASE,
    )


def _sha256_bytes(raw):
    return hashlib.sha256(raw).hexdigest()


def _decode_text(raw, label="scan", encoding=None):
    if encoding:
        return raw.decode(encoding)
    for candidate in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(candidate)
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{label}: unable to decode as utf-8-sig or gb18030; specify encoding")


def _split_row(line, delimiter):
    if delimiter == "whitespace":
        return line.split()
    return next(csv.reader([line], delimiter=delimiter))


def _detect_delimiter(line):
    return next((sep for sep in (",", "\t", ";") if sep in line), "whitespace")


def read_scan(spec, root=None):
    """Read an XRD scan from a file path or inline {columns, rows} / instrument-dataset block."""
    if not isinstance(spec, dict):
        raise ValueError("scan specification must be an object")

    if "table" in spec and spec["table"] is not None:
        return _read_table_scan(spec["table"], spec)
    if "columns" in spec and "rows" in spec:
        return _read_table_scan(spec, spec)
    if "blocks" in spec:
        return _read_table_scan(spec, spec)

    file_ref = spec.get("file") or spec.get("path")
    if not file_ref:
        raise ValueError("scan specification requires 'table' ({columns, rows}) or 'file'/'path'")
    path = Path(file_ref)
    if not path.is_absolute() and root is not None:
        path = Path(root) / path
    raw = path.read_bytes()
    text = _decode_text(raw, path.name, spec.get("encoding"))
    raw_lines = text.splitlines()
    skip_rows = int(spec.get("skip_rows", 0))
    if skip_rows < 0:
        raise ValueError(f"{path.name}: skip_rows must be nonnegative")
    raw_lines = raw_lines[skip_rows:]
    lines = [
        line for line in raw_lines
        if line.strip() and not line.lstrip().startswith(COMMENT_PREFIXES)
    ]
    if not lines:
        raise ValueError(f"{path.name}: no plottable scan")

    x_field = spec.get("x", 0 if not spec.get("header", True) else None)
    y_field = spec.get("y", 1 if not spec.get("header", True) else None)
    if x_field is None or y_field is None:
        raise ValueError(f"{path.name}: specify explicit x and y column names or 0-based indices")
    explicit_delim = spec.get("delimiter")
    allow_missing = bool(spec.get("missing_as_nan", False))

    if isinstance(x_field, int) and not isinstance(x_field, bool) and isinstance(y_field, int) and not isinstance(y_field, bool):
        delimiter = explicit_delim or _detect_delimiter(lines[0])
        table = [_split_row(line, delimiter) for line in lines]
        x_col, y_col = x_field, y_field
        rows = table[1:] if spec.get("header", False) else table
    else:
        header_idx = None
        delimiter = explicit_delim
        x_col = y_col = None
        for idx, line in enumerate(lines):
            cand_delim = explicit_delim or _detect_delimiter(line)
            names = [s.strip() for s in _split_row(line, cand_delim)]
            if x_field in names and y_field in names:
                header_idx = idx
                delimiter = cand_delim
                x_col, y_col = names.index(x_field), names.index(y_field)
                break
        if header_idx is None:
            raise ValueError(f"{path.name}: header containing ({x_field!r}, {y_field!r}) not found")
        rows = [_split_row(line, delimiter) for line in lines[header_idx + 1:]]

    x, y = _parse_xy_rows(rows, x_col, y_col, allow_missing=allow_missing, label=path.name)
    return x, y, {"file": str(file_ref), "sha256": _sha256_bytes(raw)}


def _resolve_col_index(meta, target, role_name, aliases):
    if isinstance(target, int) and not isinstance(target, bool):
        if not 0 <= target < len(meta):
            raise ValueError(f"column index {target} out of range for {role_name}")
        return target
    if isinstance(target, str) and target != "":
        exact = [i for i, c in enumerate(meta) if c["name"] == target]
        if len(exact) != 1:
            raise ValueError(f"column {target!r} not found or ambiguous for {role_name}")
        return exact[0]
    role_hits = [i for i, c in enumerate(meta) if c.get("role") == role_name]
    if len(role_hits) == 1:
        return role_hits[0]
    alias_keys = {_key(a) for a in aliases}
    sem_hits = [
        i for i, c in enumerate(meta)
        if _key(c.get("quantity", "")) in alias_keys
        or _key(_strip_unit_suffix(c["name"])) in alias_keys
    ]
    if len(sem_hits) == 1:
        return sem_hits[0]
    raise ValueError(f"specify explicit column name or index for {role_name}")


def _read_table_scan(table, spec):
    if not isinstance(table, dict):
        raise ValueError("table must be an object")
    inferred_meta = {}
    if "blocks" in table:
        blocks = table.get("blocks")
        if not isinstance(blocks, list) or len(blocks) != 1:
            raise ValueError("select a single instrument dataset block before XRD analysis")
        acq = table.get("acquisition") or {}
        wl_obj = acq.get("wavelength_alpha1") or acq.get("used_wavelength")
        if isinstance(wl_obj, dict) and isinstance(wl_obj.get("value"), (int, float)):
            inferred_meta["instrument_wavelength_angstrom"] = float(wl_obj["value"])
        table = blocks[0]

    columns = table.get("columns")
    rows = table.get("rows")
    if not isinstance(columns, list) or not columns or not isinstance(rows, list) or not rows:
        raise ValueError("table requires nonempty columns and rows")
    meta = [dict(c) if isinstance(c, dict) else {"name": str(c)} for c in columns]
    x_col = _resolve_col_index(meta, spec.get("x"), "x", ANGLE_ALIASES)
    y_col = _resolve_col_index(meta, spec.get("y"), "y", INTENSITY_ALIASES)
    if x_col == y_col:
        raise ValueError("x and y cannot reference the same column")
    allow_missing = bool(spec.get("missing_as_nan", True))
    x, y = _parse_xy_rows(rows, x_col, y_col, allow_missing=allow_missing, label=str(spec.get("id") or "table"))
    if meta[y_col].get("unit"):
        inferred_meta["column_y_unit"] = str(meta[y_col]["unit"])
    if meta[x_col].get("unit"):
        inferred_meta["column_x_unit"] = str(meta[x_col]["unit"])
    return x, y, inferred_meta


def _parse_xy_rows(rows, x_col, y_col, *, allow_missing, label):
    x, y = [], []
    for i, row in enumerate(rows, 1):
        if not isinstance(row, (list, tuple)) or max(x_col, y_col) >= len(row):
            raise ValueError(f"{label}, data row {i}: numeric coordinate required")
        raw_x, raw_y = row[x_col], row[y_col]
        if raw_x is None or (isinstance(raw_x, str) and raw_x.strip() == ""):
            raise ValueError(f"{label}, data row {i}: numeric abscissa required")
        try:
            a = float(raw_x.strip() if isinstance(raw_x, str) else raw_x)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label}, data row {i}: numeric coordinate required") from exc
        if not math.isfinite(a):
            raise ValueError(f"{label}, data row {i}: invalid abscissa coordinate")

        if raw_y is None or (isinstance(raw_y, float) and math.isnan(raw_y)):
            if not allow_missing and raw_y is None:
                raise ValueError(f"{label}, data row {i}: missing intensity requires missing_as_nan=True")
            b = float("nan")
        elif isinstance(raw_y, str) and raw_y.strip().lower() in MISSING_TOKENS:
            if not allow_missing and raw_y.strip().lower() != "nan":
                raise ValueError(f"{label}, data row {i}: numeric coordinate required")
            b = float("nan")
        else:
            try:
                b = float(raw_y.strip() if isinstance(raw_y, str) else raw_y)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{label}, data row {i}: numeric coordinate required") from exc
        if math.isinf(b):
            raise ValueError(f"{label}, data row {i}: invalid ordinate coordinate")
        x.append(a)
        y.append(b)
    if len(x) < 2 or not any(math.isfinite(point) for point in y):
        raise ValueError(f"{label}: no plottable scan")
    return x, y


def _normalize_wavelength_angstrom(value, field_name):
    if value is None:
        raise ValueError(f"{field_name} is required for Bragg/reciprocal coordinate conversion")
    wl = float(value)
    if not math.isfinite(wl) or wl <= 0:
        raise ValueError(f"{field_name} must be positive")
    return wl


def convert_angle_axis(
    x,
    *,
    x_quantity="2theta",
    x_unit="degree",
    wavelength_angstrom=None,
    target_wavelength_angstrom=None,
    zero_shift_deg=0.0,
):
    """Convert diffraction abscissa quantities explicitly to degrees 2theta."""
    qty = str(x_quantity or "2theta").strip().lower()
    unit = str(x_unit or "degree").strip().lower()
    arr = np.asarray(x, dtype=float)
    if arr.ndim != 1 or arr.size == 0 or not np.all(np.isfinite(arr)):
        raise ValueError("abscissa values must be a nonempty 1D array of finite numbers")

    if qty in ("2theta", "two_theta", "2θ", "theta", "θ"):
        if unit in ("rad", "radian", "radians"):
            arr = np.rad2deg(arr)
        elif unit not in ("degree", "degrees", "deg", "°"):
            raise ValueError("map the scan coordinate to degrees 2θ explicitly before plotting")
        if qty in ("theta", "θ"):
            arr = arr * 2.0
    elif qty in ("d", "d_spacing", "d-spacing"):
        wl = _normalize_wavelength_angstrom(wavelength_angstrom, "wavelength_angstrom")
        if unit in ("nm", "nanometer", "nanometers"):
            d_ang = arr * 10.0
        elif unit in ("angstrom", "å", "a", "ang"):
            d_ang = arr
        else:
            raise ValueError(f"unsupported d-spacing unit: {x_unit!r}")
        if np.any(d_ang <= 0):
            raise ValueError("d-spacing values must be positive")
        sin_t = wl / (2.0 * d_ang)
        if np.any(np.abs(sin_t) > 1.0):
            raise ValueError("d-spacing violates Bragg bound |lambda/(2d)| <= 1")
        arr = 2.0 * np.rad2deg(np.arcsin(sin_t))
    elif qty in ("q", "scattering_vector"):
        wl = _normalize_wavelength_angstrom(wavelength_angstrom, "wavelength_angstrom")
        if unit in ("1/nm", "nm^-1", "nm-1", "nm⁻¹"):
            q_ang = arr / 10.0
        elif unit in ("1/angstrom", "1/å", "å^-1", "å⁻¹", "a^-1", "ang^-1", "angstrom^-1"):
            q_ang = arr
        else:
            raise ValueError(f"unsupported scattering-vector Q unit: {x_unit!r}")
        if np.any(q_ang < 0):
            raise ValueError("Q values must be nonnegative")
        sin_t = q_ang * wl / (4.0 * math.pi)
        if np.any(sin_t > 1.0):
            raise ValueError("Q violates Bragg bound Q*lambda/(4*pi) <= 1")
        arr = 2.0 * np.rad2deg(np.arcsin(sin_t))
    else:
        raise ValueError("x_quantity must be 2theta, theta, d or q")

    if target_wavelength_angstrom is not None:
        src_wl = _normalize_wavelength_angstrom(wavelength_angstrom, "wavelength_angstrom")
        dst_wl = _normalize_wavelength_angstrom(target_wavelength_angstrom, "target_wavelength_angstrom")
        sin_dst = np.sin(np.deg2rad(arr / 2.0)) * (dst_wl / src_wl)
        if np.any(np.abs(sin_dst) > 1.0):
            raise ValueError("wavelength conversion exceeds physical diffraction limit sin(theta) > 1")
        arr = 2.0 * np.rad2deg(np.arcsin(sin_dst))

    zero_shift = float(0.0 if zero_shift_deg is None else zero_shift_deg)
    if not math.isfinite(zero_shift):
        raise ValueError("zero_shift_deg must be finite")
    if zero_shift != 0.0:
        arr = arr - zero_shift
    return arr


def _convert_spec_axis(xx, spec):
    return convert_angle_axis(
        xx,
        x_quantity=spec.get("x_quantity", "2theta"),
        x_unit=spec.get("x_unit", "degree"),
        wavelength_angstrom=spec.get("wavelength_angstrom"),
        target_wavelength_angstrom=spec.get("target_wavelength_angstrom"),
        zero_shift_deg=spec.get("zero_shift_deg", 0.0),
    )


def _subtract_background(x, y, bg_spec, root, warnings, sample_name):
    if not isinstance(bg_spec, dict):
        raise ValueError(f"background for {sample_name} must be an object")
    bx, by, _ = read_scan(bg_spec, root)
    bx_deg = _convert_spec_axis(bx, bg_spec)
    by_arr = np.asarray(by, dtype=float)
    if bg_spec.get("dwell_time_s") is not None:
        dwell = float(bg_spec["dwell_time_s"])
        if not math.isfinite(dwell) or dwell <= 0:
            raise ValueError(f"background dwell_time_s must be positive for {sample_name}")
        by_arr = by_arr / dwell
    scale = float(bg_spec.get("scale", 1.0))
    if not math.isfinite(scale):
        raise ValueError(f"background scale must be finite for {sample_name}")
    by_arr = by_arr * scale

    finite_bg = np.isfinite(bx_deg) & np.isfinite(by_arr)
    if int(finite_bg.sum()) < 2:
        raise ValueError(f"background scan for {sample_name} has fewer than 2 finite points")
    order = np.argsort(bx_deg[finite_bg])
    bxs = bx_deg[finite_bg][order]
    bys = by_arr[finite_bg][order]

    # Never extrapolate holder/background outside its measured angular span.
    inside = (x >= bxs[0]) & (x <= bxs[-1])
    if not np.all(inside):
        warnings.append(
            f"background_out_of_range:{sample_name}: {int((~inside).sum())} points set to null outside background span"
        )
    interp_bg = np.where(inside, np.interp(x, bxs, bys), np.nan)
    net = y - interp_bg
    neg_count = int(np.sum(np.isfinite(net) & (net < 0)))
    if bool(bg_spec.get("clip_negative", False)):
        net = np.where(np.isfinite(net), np.maximum(net, 0.0), np.nan)
    elif neg_count:
        warnings.append(
            f"negative_net_intensity_preserved:{sample_name}: {neg_count} points below zero after background subtraction"
        )
    return net, neg_count


def _parse_svg_root(svg=None, svg_path=None):
    if (svg is None) == (svg_path is None):
        raise ValueError("provide exactly one of svg or svg_path")
    if svg_path is not None:
        p = Path(svg_path)
        raw = p.read_bytes()
        return ET.fromstring(raw), _sha256_bytes(raw)
    if isinstance(svg, ET.Element):
        raw = ET.tostring(svg, encoding="utf-8")
        return svg, _sha256_bytes(raw)
    if not isinstance(svg, str) or not svg.strip():
        raise ValueError("svg must be a nonempty XML string")
    raw = svg.encode("utf-8")
    return ET.fromstring(raw), _sha256_bytes(raw)


def diagnose_svg(doc_or_svg):
    """Summarize editable-text, embedded-raster, and vector structure of an SVG draft."""
    if doc_or_svg is None:
        return None
    doc = doc_or_svg if isinstance(doc_or_svg, ET.Element) else ET.fromstring(
        doc_or_svg.encode("utf-8") if isinstance(doc_or_svg, str) else doc_or_svg
    )
    texts = list(doc.iter(f"{{{SVG_NS}}}text"))
    paths = list(doc.iter(f"{{{SVG_NS}}}path"))
    polylines = list(doc.iter(f"{{{SVG_NS}}}polyline"))
    lines = list(doc.iter(f"{{{SVG_NS}}}line"))
    images = list(doc.iter(f"{{{SVG_NS}}}image"))
    uses = list(doc.iter(f"{{{SVG_NS}}}use"))
    notes = []
    if images:
        notes.append(f"embedded_raster_detected: {len(images)} <image> element(s) inside SVG container")
    outlined = bool(not texts and (len(paths) > 10 or len(uses) > 10))
    if outlined:
        notes.append("outlined_text_suspected: zero <text> nodes found; text may be converted to paths/glyphs")
    return {
        "viewBox": doc.get("viewBox"),
        "width": doc.get("width"),
        "height": doc.get("height"),
        "text_count": len(texts),
        "path_count": len(paths),
        "polyline_count": len(polylines),
        "line_count": len(lines),
        "use_count": len(uses),
        "embedded_raster_count": len(images),
        "outlined_text_suspected": outlined,
        "notes": notes,
    }


def _geometry_snapshot(doc):
    """Capture all vector geometry primitives to guarantee edit_svg never alters curve geometry."""
    return {
        "viewBox": doc.get("viewBox"),
        "paths": [(el.get("id"), el.get("d"), el.get("transform")) for el in doc.iter(f"{{{SVG_NS}}}path")],
        "polylines": [(el.get("id"), el.get("points"), el.get("transform")) for el in doc.iter(f"{{{SVG_NS}}}polyline")],
        "polygons": [(el.get("id"), el.get("points"), el.get("transform")) for el in doc.iter(f"{{{SVG_NS}}}polygon")],
        "lines": [
            (el.get("id"), el.get("x1"), el.get("y1"), el.get("x2"), el.get("y2"), el.get("transform"))
            for el in doc.iter(f"{{{SVG_NS}}}line")
        ],
    }


def _style_map(el):
    return dict(part.strip().split(":", 1) for part in el.get("style", "").split(";") if ":" in part)


def _locate_svg_target(root, selector=None, attribute="text", match_text=None):
    if selector:
        ident = str(selector).removeprefix("#")
        target = next((el for el in root.iter() if el.get("id") == ident), None)
        if target is None:
            raise ValueError(f"SVG element missing: {selector}")
        if attribute == "text" and target.tag != f"{{{SVG_NS}}}text":
            children = list(target.iter(f"{{{SVG_NS}}}text"))
            if len(children) != 1:
                raise ValueError(f"{selector}: expected one editable text element; found {len(children)}")
            target = children[0]
        return target
    if match_text is not None:
        if attribute != "text":
            raise ValueError("match_text locator supports attribute='text' only")
        wanted = str(match_text).strip()
        matches = [el for el in root.iter(f"{{{SVG_NS}}}text") if "".join(el.itertext()).strip() == wanted]
        if len(matches) != 1:
            raise ValueError(f"match_text={wanted!r}: expected 1 unique SVG text element; found {len(matches)}")
        return matches[0]
    raise ValueError("repair requires selector or match_text")


def _get_svg_value(el, attribute, tspan_index=None):
    if attribute == "text":
        if tspan_index is not None:
            spans = list(el.iter(f"{{{SVG_NS}}}tspan"))
            if not 0 <= tspan_index < len(spans):
                raise ValueError(f"tspan_index {tspan_index} out of range (found {len(spans)})")
            return "".join(spans[tspan_index].itertext())
        return "".join(el.itertext()).strip()
    styles = _style_map(el)
    return styles[attribute].strip() if attribute in styles else el.get(attribute)


def _set_svg_value(el, attribute, value, tspan_index=None):
    if attribute == "text":
        if tspan_index is not None:
            spans = list(el.iter(f"{{{SVG_NS}}}tspan"))
            if not 0 <= tspan_index < len(spans):
                raise ValueError(f"tspan_index {tspan_index} out of range (found {len(spans)})")
            spans[tspan_index].text = value
            return
        if len(el):
            spans = list(el.iter(f"{{{SVG_NS}}}tspan"))
            if len(spans) != 1 or (el.text or "").strip():
                raise ValueError("Rich SVG text: select its individual editable span via tspan_index")
            spans[0].text = value
        else:
            el.text = value
    elif attribute in _style_map(el):
        styles = _style_map(el)
        styles[attribute] = value
        el.set("style", "; ".join(f"{k}: {v.strip()}" for k, v in styles.items()))
    else:
        el.set(attribute, value)


def edit_svg(*, svg=None, svg_path=None, repairs=None, out_path=None):
    """Apply verified text/presentation repairs to an SVG while locking all curve/axis geometry."""
    if not isinstance(repairs, list) or not repairs:
        raise ValueError("repairs must be a nonempty list")
    doc, sha = _parse_svg_root(svg=svg, svg_path=svg_path)
    diagnostics = diagnose_svg(doc)
    warnings = list(diagnostics["notes"]) if diagnostics else []
    before_geo = _geometry_snapshot(doc)

    checks = []
    for idx, rule in enumerate(repairs, 1):
        if not isinstance(rule, dict) or "value" not in rule:
            raise ValueError(f"repair #{idx} requires an object with 'value'")
        attr = str(rule.get("attribute", "text"))
        if attr in ("d", "points", "viewBox", "transform", "x1", "y1", "x2", "y2"):
            raise ValueError("numeric geometry must be repaired using calibrated raw data, not edit_svg")
        selector = rule.get("selector")
        match_text = rule.get("match_text")
        tspan_index = rule.get("tspan_index")
        if tspan_index is not None and (isinstance(tspan_index, bool) or not isinstance(tspan_index, int)):
            raise ValueError("tspan_index must be an integer")
        el = _locate_svg_target(doc, selector=selector, attribute=attr, match_text=match_text)
        before_val = _get_svg_value(el, attr, tspan_index=tspan_index)
        desired = str(rule["value"])
        changed = before_val != desired
        if changed:
            _set_svg_value(el, attr, desired, tspan_index=tspan_index)
        entry = {
            "id": str(rule.get("id") or selector or f"text:{match_text}"),
            "selector": selector,
            "attribute": attr,
            "before": before_val,
            "expected": desired,
            "changed": changed,
        }
        if match_text is not None:
            entry["match_text"] = match_text
        if tspan_index is not None:
            entry["tspan_index"] = tspan_index
        checks.append(entry)

    if before_geo != _geometry_snapshot(doc):
        raise ValueError("unrequested change to diffraction path geometry")

    out_bytes = ET.tostring(doc, encoding="utf-8", xml_declaration=True)
    reparsed = ET.fromstring(out_bytes)
    if before_geo != _geometry_snapshot(reparsed):
        raise ValueError("serialized SVG altered vector geometry")

    for check in checks:
        out_match = check["expected"] if check.get("selector") is None and check.get("match_text") is not None else None
        actual = _get_svg_value(
            _locate_svg_target(reparsed, selector=check.get("selector"), attribute=check["attribute"], match_text=out_match),
            check["attribute"],
            tspan_index=check.get("tspan_index"),
        )
        check["after"] = actual
        check["verified"] = actual == check["expected"]
        if not check["verified"]:
            raise ValueError(f"repair mismatch for {check['id']}: {actual!r} != {check['expected']!r}")

    saved_path = None
    if out_path is not None:
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(out_bytes)
        saved_path = str(dest)

    result = {
        "schema_version": SCHEMA_VERSION,
        "mode": "edit_svg",
        "draft_sha256": sha,
        "draft_diagnostics": diagnostics,
        "checks": checks,
        "issues": [c for c in checks if c["changed"]],
        "unchanged_path_count": len(before_geo["paths"]),
        "unchanged_polyline_count": len(before_geo["polylines"]),
        "unchanged_line_count": len(before_geo["lines"]),
        "geometry_locked": True,
        "svg": out_bytes.decode("utf-8"),
        "out_path": saved_path,
        "warnings": warnings,
    }
    json.dumps(result, allow_nan=False)
    return result


def _calibrate_matplotlib_scope(scope):
    tick_scales = {}
    for axis, coordinate in (("xtick_", "x"), ("ytick_", "y")):
        points = []
        for el in scope.iter():
            if not (el.get("id") or "").startswith(axis):
                continue
            mark = el.find(f".//{{{SVG_NS}}}use")
            label = el.find(f".//{{{SVG_NS}}}text")
            if mark is None or label is None or coordinate not in mark.attrib:
                continue
            try:
                value = float("".join(label.itertext()).strip().replace("−", "-"))
            except ValueError:
                continue
            points.append((float(mark.attrib[coordinate]), value))
        if len(points) < 2:
            return None
        pixels, values = np.array(points, dtype=float).T
        if np.ptp(pixels) == 0:
            return None
        coeff = np.polyfit(pixels, values, 1)
        if np.max(np.abs(np.polyval(coeff, pixels) - values)) > max(float(np.ptp(values)), 1.0) * 1e-5:
            return None
        tick_scales[coordinate] = coeff
    return tick_scales


def _calibrate_figstudio_scope(scope):
    tick_scales = {}
    for part, coord_attr in (("axis-tick-x", "x"), ("axis-tick-y", "y")):
        points = []
        for el in scope.iter(f"{{{SVG_NS}}}text"):
            if el.get("data-chart-part") != part or coord_attr not in el.attrib:
                continue
            if el.get("transform"):
                continue
            try:
                px_val = float(el.attrib[coord_attr])
                if part == "axis-tick-y" and el.get("font-size"):
                    px_val -= 0.35 * float(el.attrib["font-size"])
                value = float("".join(el.itertext()).strip().replace("−", "-"))
            except ValueError:
                continue
            points.append((px_val, value))
        if len(points) < 2:
            return None
        pixels, values = np.array(points, dtype=float).T
        if np.ptp(pixels) == 0:
            return None
        coeff = np.polyfit(pixels, values, 1)
        if np.max(np.abs(np.polyval(coeff, pixels) - values)) > max(float(np.ptp(values)), 1.0) * 1e-4:
            return None
        tick_scales[coord_attr] = coeff
    return tick_scales


def verify_trace_svg(fig_doc_or_svg, patterns):
    """Calibrate rendered SVG curves against labeled tick positions per axes/chart scope."""
    doc = fig_doc_or_svg if isinstance(fig_doc_or_svg, ET.Element) else ET.fromstring(
        fig_doc_or_svg.encode("utf-8") if isinstance(fig_doc_or_svg, str) else fig_doc_or_svg
    )
    mpl_scopes = [el for el in doc.iter(f"{{{SVG_NS}}}g") if (el.get("id") or "").startswith("axes_")]
    fs_scopes = [el for el in doc.iter(f"{{{SVG_NS}}}g") if el.get("data-element-type") == "chart" or el.get("data-chart-type")]
    scopes = mpl_scopes or fs_scopes or [doc]

    measurements = {}
    number = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
    pair = rf"[ML]\s*({number})[\s,]+({number})"

    for scope in scopes:
        tick_scales = _calibrate_matplotlib_scope(scope) or _calibrate_figstudio_scope(scope)
        if not tick_scales:
            continue
        for ident, xy in patterns.items():
            if ident in measurements:
                continue
            x = np.asarray(xy[0], dtype=float)
            y = np.asarray(xy[1], dtype=float)
            target = next(
                (
                    el for el in scope.iter()
                    if el.get("id") == ident or el.get("data-series-key") == ident
                ),
                None,
            )
            if target is None:
                continue
            if target is None or "transform" in target.attrib:
                continue
            coords_list = []
            ok_geom = True
            if target.tag == f"{{{SVG_NS}}}polyline":
                pts_attr = (target.get("points") or "").strip()
                coords_list.extend(re.findall(rf"({number}),({number})", pts_attr))
            else:
                paths = [target] if target.tag == f"{{{SVG_NS}}}path" else list(target.iter(f"{{{SVG_NS}}}path"))
                polylines = list(target.iter(f"{{{SVG_NS}}}polyline")) if target.tag != f"{{{SVG_NS}}}path" else []
                if any("transform" in p.attrib for p in paths + polylines):
                    continue
                for path in paths:
                    d = path.get("d", "")
                    if re.sub(pair, "", d).strip():
                        ok_geom = False
                        break
                    coords_list.extend(re.findall(pair, d))
                if ok_geom and not coords_list and polylines:
                    for poly in polylines:
                        coords_list.extend(re.findall(rf"({number}),({number})", (poly.get("points") or "").strip()))
            if not ok_geom or not coords_list:
                continue
            coords = np.array(coords_list, dtype=float)
            valid = np.isfinite(y)
            if coords.shape != (int(valid.sum()), 2):
                continue
            dx = float(np.max(np.abs(np.polyval(tick_scales["x"], coords[:, 0]) - x[valid])))
            dy = float(np.max(np.abs(np.polyval(tick_scales["y"], coords[:, 1]) - y[valid])))
            tol_x = max(float(np.ptp(x[valid])), 1.0) * 2e-3
            tol_y = max(float(np.ptp(y[valid])), 1.0) * 2e-3
            measurements[ident] = {
                "points": int(valid.sum()),
                "max_angle_error_deg": dx,
                "max_ordinate_error": dy,
                "matches": bool(dx <= tol_x and dy <= tol_y),
            }
    return measurements


def _prepare_reference_peaks(reference_peaks, traces, warnings):
    peaks_meta = []
    stick_groups = {}
    stick_order = []
    peak_annotations = []
    label_angles = []

    for index, peak in enumerate(reference_peaks or [], 1):
        if not isinstance(peak, dict) or "angle" not in peak:
            raise ValueError(f"reference_peaks[{index - 1}] requires numeric 'angle'")
        angle = float(peak["angle"])
        if not math.isfinite(angle):
            raise ValueError(f"reference_peaks[{index - 1}].angle must be finite")
        style = str(peak.get("style", "label")).strip().lower()
        name = peak.get("pattern")
        label = str(peak.get("label", ""))
        pid = f"pk-xrd-{index}"
        entry = {"id": pid, "angle": angle, "label": label, "pattern": name, "style": style}
        for extra in ("phase", "card", "hkl", "marker"):
            if peak.get(extra) is not None:
                entry[extra] = str(peak[extra])

        if style == "stick":
            rel = peak.get("intensity", 100.0)
            rel_val = float(rel)
            if not math.isfinite(rel_val) or rel_val < 0:
                raise ValueError(f"stick relative intensity must be nonnegative: {rel}")
            height_frac = rel_val / 100.0 if rel_val > 1.0 else rel_val
            if height_frac > 1.0:
                raise ValueError(f"stick relative intensity must be in [0, 1] or [0, 100]: {rel}")
            entry["intensity"] = rel_val
            entry["height_fraction"] = float(height_frac)
            phase_label = str(peak.get("phase") or label or "Reference")
            card_source = str(peak.get("card") or "")
            color = str(peak.get("color") or "#4A5568")
            gkey = (phase_label, card_source, color)
            if gkey not in stick_groups:
                stick_groups[gkey] = {
                    "label": phase_label,
                    "source": card_source,
                    "style": "sticks",
                    "color": color,
                    "positions": [],
                    "heights": [],
                }
                stick_order.append(gkey)
            stick_groups[gkey]["positions"].append(angle)
            stick_groups[gkey]["heights"].append(round(float(height_frac), 6))
        elif style == "label":
            if name is None and len(traces) == 1:
                name = next(iter(traces))
            if name not in traces:
                raise ValueError(f"reference peak pattern missing: {name!r}")
            x, y = traces[name]
            finite = np.isfinite(y)
            if not (float(np.min(x[finite])) <= angle <= float(np.max(x[finite]))):
                raise ValueError(f"reference angle {angle} outside scan {name}")
            j = int(np.argmin(np.where(finite, np.abs(x - angle), np.inf)))
            gap_deg = float(abs(x[j] - angle))
            entry["pattern"] = name
            entry["nearest_scan_angle_deg"] = float(x[j])
            entry["angle_gap_deg"] = gap_deg
            if gap_deg > 0.25:
                warnings.append(
                    f"reference_peak_gap:{pid}: target {angle:.3f}° is {gap_deg:.3f}° from nearest finite point ({x[j]:.3f}°)"
                )
            display_label = f"{peak['marker']} {label}".strip() if peak.get("marker") else label
            peak_annotations.append({"id": pid, "x": angle, "label": display_label})
            label_angles.append((name, angle, display_label))
        else:
            raise ValueError(f"unknown reference_peaks style {style!r}; expected 'label' or 'stick'")
        peaks_meta.append(entry)

    if traces and label_angles:
        all_xmin = min(float(np.min(x[np.isfinite(y)])) for x, y in traces.values())
        all_xmax = max(float(np.max(x[np.isfinite(y)])) for x, y in traces.values())
        x_span = max(abs(all_xmax - all_xmin), 1e-9)
        sorted_labels = sorted(label_angles, key=lambda t: (t[0], t[1]))
        for (p1, a1, l1), (p2, a2, l2) in zip(sorted_labels, sorted_labels[1:]):
            if p1 == p2 and abs(a2 - a1) < 0.015 * x_span:
                warnings.append(
                    f"peak_label_crowding:{p1}: {l1!r} ({a1}°) and {l2!r} ({a2}°) may overlap; consider offset or leader"
                )

    chart_references = [stick_groups[k] for k in stick_order]
    return peaks_meta, chart_references, peak_annotations


def analyze(
    *,
    mode=None,
    table=None,
    patterns=None,
    reference_peaks=None,
    svg=None,
    svg_path=None,
    repairs=None,
    out_path=None,
    root=None,
    ylabel=None,
):
    """Unified pure XRD engine: scan conversion/normalization/background, SVG audit, lossless SVG repair, and trace verification."""
    resolved_mode = mode
    if resolved_mode is None:
        if repairs is not None:
            resolved_mode = "edit_svg"
        elif (svg is not None or svg_path is not None) and table is None and patterns is None:
            resolved_mode = "diagnose_svg"
        else:
            resolved_mode = "analyze"

    if resolved_mode == "edit_svg":
        return edit_svg(svg=svg, svg_path=svg_path, repairs=repairs, out_path=out_path)

    if resolved_mode == "diagnose_svg":
        doc, sha = _parse_svg_root(svg=svg, svg_path=svg_path)
        diag = diagnose_svg(doc)
        result = {
            "schema_version": SCHEMA_VERSION,
            "mode": "diagnose_svg",
            "draft_sha256": sha,
            "draft_diagnostics": diag,
            "warnings": list(diag["notes"]) if diag else [],
        }
        json.dumps(result, allow_nan=False)
        return result

    if resolved_mode not in ("analyze", "verify_svg"):
        raise ValueError(f"unknown XRD mode {resolved_mode!r}; expected analyze, diagnose_svg, edit_svg, or verify_svg")

    pattern_specs = []
    if patterns is not None:
        if not isinstance(patterns, list) or not patterns:
            raise ValueError("patterns must be a nonempty list")
        pattern_specs = [dict(p) for p in patterns]
    elif table is not None:
        if isinstance(table, dict) and "patterns" in table and isinstance(table["patterns"], list):
            pattern_specs = [dict(p) for p in table["patterns"]]
        else:
            single = {"id": "scan_1", "label": "Scan 1", "table": table}
            pattern_specs = [single]
    else:
        raise ValueError("XRD analysis requires 'patterns' or 'table'")

    traces = {}
    metadata = []
    warnings = []
    intensity_units = set()
    out_rows = []
    multi = len(pattern_specs) > 1

    for idx, item in enumerate(pattern_specs, 1):
        if not isinstance(item, dict):
            raise ValueError(f"patterns[{idx - 1}] must be an object")
        name = str(item.get("id") or f"pattern_{idx}")
        if name in traces:
            raise ValueError(f"duplicate pattern id: {name}")
        label = str(item.get("label") or name)
        xx, yy, src_meta = read_scan(item, root=root)
        eff_item = dict(item)
        if eff_item.get("wavelength_angstrom") is None and src_meta.get("instrument_wavelength_angstrom") is not None:
            eff_item["wavelength_angstrom"] = src_meta["instrument_wavelength_angstrom"]
        x = _convert_spec_axis(xx, eff_item)
        y = np.asarray(yy, dtype=float)
        y_unit = str(item.get("y_unit") or src_meta.get("column_y_unit") or "")

        if item.get("dwell_time_s") is not None:
            dwell = float(item["dwell_time_s"])
            if not math.isfinite(dwell) or dwell <= 0:
                raise ValueError(f"dwell_time_s must be positive for {name}")
            y = y / dwell
            if not y_unit or y_unit.lower() == "counts":
                y_unit = "counts/s"

        neg_after_bg = 0
        if item.get("background") is not None:
            y, neg_after_bg = _subtract_background(x, y, item["background"], root, warnings, name)

        finite_raw = np.isfinite(y)
        if not np.any(finite_raw):
            raise ValueError(f"{name}: no finite intensity points remain after preprocessing")

        transform = str(item.get("normalization", "none")).strip().lower()
        if transform in ("max100", "max1"):
            maximum = float(np.nanmax(y))
            if maximum <= 0:
                raise ValueError(f"maximum normalization needs a positive maximum for {name}")
            scale = 100.0 if transform == "max100" else 1.0
            displayed = y / maximum * scale
        elif transform == "area":
            area_fn = getattr(np, "trapezoid", None) or getattr(np, "trapz")
            area = float(area_fn(y[finite_raw], x[finite_raw]))
            if area <= 0:
                raise ValueError(f"area normalization needs a positive integrated area for {name}")
            displayed = y / area
        elif transform == "none":
            displayed = y
        else:
            raise ValueError(f"unknown normalization: {transform!r}; expected none, max100, max1, or area")

        offset = float(item.get("offset", 0.0))
        if not math.isfinite(offset):
            raise ValueError(f"offset must be finite for {name}")
        shown = displayed + offset

        missing_pts = int(np.sum(~np.isfinite(shown)))
        if missing_pts:
            warnings.append(f"missing_gap_preserved:{name}: {missing_pts} null gap point(s) preserved without interpolation")

        traces[name] = (x, shown)
        intensity_units.add((transform, y_unit))
        for xv, yv in zip(x, shown):
            y_json = float(yv) if math.isfinite(float(yv)) else None
            if multi:
                out_rows.append([float(xv), y_json, label])
            else:
                out_rows.append([float(xv), y_json])

        meta = {
            "id": name,
            "label": label,
            "points": int(len(x)),
            "finite_points": int(np.sum(np.isfinite(shown))),
            "missing_points": missing_pts,
            "x_span_deg": [float(np.min(x)), float(np.max(x))],
            "net_intensity_range": [float(np.nanmin(y)), float(np.nanmax(y))],
            "displayed_intensity_range": [float(np.nanmin(shown)), float(np.nanmax(shown))],
            "normalization": transform,
            "offset": offset,
            "x_quantity": str(eff_item.get("x_quantity", "2theta")),
            "input_x_unit": str(eff_item.get("x_unit", "degree")),
            "y_unit": y_unit,
        }
        if src_meta.get("file"):
            meta["file"] = src_meta["file"]
        if src_meta.get("sha256"):
            meta["sha256"] = src_meta["sha256"]
        if eff_item.get("wavelength_angstrom") is not None:
            meta["wavelength_angstrom"] = float(eff_item["wavelength_angstrom"])
        if eff_item.get("target_wavelength_angstrom") is not None:
            meta["target_wavelength_angstrom"] = float(eff_item["target_wavelength_angstrom"])
        if float(eff_item.get("zero_shift_deg", 0.0) or 0.0) != 0.0:
            meta["zero_shift_deg"] = float(eff_item["zero_shift_deg"])
        if item.get("dwell_time_s") is not None:
            meta["dwell_time_s"] = float(item["dwell_time_s"])
        if item.get("background") is not None:
            meta["negative_net_points"] = neg_after_bg
        if item.get("draft_selector"):
            meta["draft_selector"] = str(item["draft_selector"])
        metadata.append(meta)

    if ylabel is not None:
        resolved_ylabel = str(ylabel)
    elif len(intensity_units) == 1:
        transform, unit = next(iter(intensity_units))
        resolved_ylabel = {
            "max100": "Relative intensity (%)",
            "max1": "Normalized intensity (a.u.)",
            "area": "Area-normalized intensity",
        }.get(transform, f"Intensity ({unit})" if unit else "Intensity")
    else:
        resolved_ylabel = "Intensity (a.u.)"
        warnings.append("mixed_intensity_units: multiple transforms/units combined; specify explicit ylabel or caption note")

    peaks_meta, chart_references, peak_annotations = _prepare_reference_peaks(
        reference_peaks, traces, warnings
    )

    out_columns = ["2θ (°)", resolved_ylabel, "Sample"] if multi else ["2θ (°)", resolved_ylabel]
    result = {
        "schema_version": SCHEMA_VERSION,
        "mode": resolved_mode,
        "xlabel": "2θ (°)",
        "ylabel": resolved_ylabel,
        "recommended_template_id": "tpl-xrd-stack" if multi else "tpl-xrd",
        "table": {"columns": out_columns, "rows": out_rows},
        "patterns": metadata,
        "reference_peaks": peaks_meta,
        "chart_references": chart_references,
        "peak_annotations": peak_annotations,
        "warnings": list(dict.fromkeys(warnings)),
    }

    if svg is not None or svg_path is not None:
        doc, sha = _parse_svg_root(svg=svg, svg_path=svg_path)
        diag = diagnose_svg(doc)
        result["draft_sha256"] = sha
        result["draft_diagnostics"] = diag
        if diag and diag["notes"]:
            result["warnings"] = list(dict.fromkeys(result["warnings"] + diag["notes"]))
        verify_map = {}
        for item in pattern_specs:
            pid = str(item.get("id") or "")
            sel = str(item.get("draft_selector") or pid).lstrip("#")
            if sel and pid in traces:
                verify_map[sel] = traces[pid]
        result["curve_verification"] = verify_trace_svg(doc, verify_map)

    json.dumps(result, allow_nan=False)
    return result
