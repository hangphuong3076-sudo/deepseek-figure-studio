"""Carry presentation changes across regenerated data pairs, never old measurements."""

from copy import deepcopy
from hashlib import sha256
from math import isfinite
import re


# Keep a narrow allowlist. In particular no axes ranges, point overrides,
# presentation.pair, fit parameters, measurements, raw rows or generated text.
_STYLE = "fontFamily fontSizePt fontWeight fontStyle textAlign textAnchor fill stroke strokeWidthPt opacity lineHeight"
_SERIES = "stroke strokeWidthPt marker markerSizePt markerFill dash opacity"
_PLOT = (
    "frame tickDirection mirrorTicks minorTicks axisWidthPt tickLengthPt markerSizePt "
    "lineWidthPt markerFill markerCycle dashCycle background gridColor"
)
_TEXT = "fontSizePt color fontWeight"
_LEGEND = "position fontSizePt color frame"
_SIZES = ("width_mm", "height_mm")
_NAMES = {
    "panel-a": "左图编号",
    "panel-b": "右图编号",
    "heading-a": "左图标题",
    "heading-b": "右图标题",
    "plot-a": "左图",
    "plot-b": "右图",
    "note-a": "左图结果",
    "note-b": "右图结果",
    "peak-D": "D 峰标注",
    "peak-G": "G 峰标注",
}


def _pick(mapping, keys):
    return {k: deepcopy(mapping[k]) for k in keys.split() if mapping.get(k) is not None}


def _capture(el):
    item = dict(
        type=el["type"],
        style=_pick(el.get("style", {}), _STYLE),
        transform=_pick(el["transform"], "x y w h rotation"),
    )
    if el["type"] == "text":
        item["text_hash"] = sha256(el.get("text", "").encode()).hexdigest()
    else:
        chart = el["chart"]
        pres = chart.get("presentation", {})
        item.update(
            axes=_pick(chart["axes"], "xLabel yLabel gridlines"),
            plot=_pick(pres.get("plot", {}), _PLOT),
            legend=_pick(pres.get("legend", {}), _LEGEND),
            series={
                key: _pick(style, _SERIES)
                for key, style in pres.get("series", {}).items()
                if isinstance(style, dict)
            },
            lettering={
                axis: {
                    part: _pick(attrs, _TEXT)
                    for part, attrs in parts.items()
                    if part in ("title", "tick") and isinstance(attrs, dict)
                }
                for axis, parts in pres.get("axes", {}).items()
                if axis in ("x", "y") and isinstance(parts, dict)
            },
        )
    return item


def snapshot(doc):
    """Capture unedited defaults once per generation, before applying any changes."""
    return dict(
        version=1,
        recipe=doc["meta"]["recipe"],
        size=[doc["canvas"][k] for k in _SIZES],
        items={
            el["id"]: _capture(el)
            for el in doc["elements"]
            if el.get("id") in _NAMES and el.get("type") in ("text", "chart")
        },
    )


def _origin(doc):
    meta = doc["meta"]
    origin = meta.get("pair_style_origin")
    if origin is None:
        # v1.10 predates style snapshots. Saved projects can have a history
        # origin from which the initial offsets can be recovered unambiguously.
        original = (meta.get("history_origin") or {}).get("doc")
        if (
            original
            and original.get("id") == doc.get("id")
            and original.get("meta", {}).get("recipe") == meta["recipe"]
            and meta.get("pair_measurements_v1")
            and original["meta"].get("pair_measurements_v1") == meta["pair_measurements_v1"]
        ):
            origin = snapshot(original)
    if not (
        isinstance(origin, dict)
        and origin.get("version") == 1
        and origin.get("recipe") == meta["recipe"]
        and isinstance(origin.get("items"), dict)
    ):
        return {}
    return origin


def _update(values, base, dest):
    """Use only explicit overrides. Absent values keep new defaults."""
    changed = False
    for key, value in values.items():
        if value == base.get(key) or value == dest.get(key):
            continue
        dest[key] = deepcopy(value)
        changed = True
    return changed


def _chart_edits(item, base, el, preserved, warnings):
    chart = el["chart"]
    pres = chart["presentation"]
    name = _NAMES[el["id"]]
    for part, target, label in (
        ("axes", chart["axes"], "坐标轴"),
        ("plot", pres["plot"], "绘图样式"),
        ("legend", pres["legend"], "图例"),
    ):
        if _update(item[part], base.get(part, {}), target):
            preserved.append(name + label)

    for axis, parts in item["lettering"].items():
        for part, values in parts.items():
            initial = base.get("lettering", {}).get(axis, {}).get(part, {})
            if values and values != initial:
                target = pres.setdefault("axes", {}).setdefault(axis, {}).setdefault(part, {})
                if _update(values, initial, target):
                    preserved.append(name + "轴文字")

    for key, values in item["series"].items():
        if key not in pres["series"]:
            warnings.append(name + "存在无法匹配的旧系列，未迁移其样式。")
            continue
        if _update(values, base.get("series", {}).get(key, {}), pres["series"][key]):
            label = key.removeprefix("group|series|s:") if key.startswith("group|") else "光谱"
            preserved.append(name + " " + label + " 样式")


def _sync_transitions(doc, elements):
    if doc["meta"]["recipe"] != "kinetics_dsf":
        return
    pres = elements["plot-b"]["chart"]["presentation"]
    # Only the colour of each newly computed guide is presentation.
    for name, point in zip(doc["meta"]["metrics"]["tm"], pres["pair"]["transitions"]):
        if len(point) > 3:
            name = point[3]
        point[2] = pres["series"]["group|series|s:" + name]["stroke"]


def _checked(values, keys):
    if not isinstance(values, dict) or set(values) - set(keys.split()):
        raise ValueError("编辑记录包含不支持的样式字段")
    for key, value in values.items():
        if key in ("markerCycle", "dashCycle", "dash") and isinstance(value, list):
            if not all(re.fullmatch(r"[a-zA-Z0-9.-]+", str(v)) for v in value):
                raise ValueError("无效线型或点型")
            continue
        if not isinstance(value, (str, int, float, bool)) or (
            isinstance(value, float) and not isfinite(value)
        ):
            raise ValueError("编辑记录包含无效样式值")
        if (
            isinstance(value, str)
            and key not in ("xLabel", "yLabel")
            and re.search(r'[<>"&]', value)
        ):
            raise ValueError("编辑记录的样式值包含无效字符")
        if key in ("fill", "color", "stroke", "background", "gridColor") and not (
            isinstance(value, str)
            and re.fullmatch(
                r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})|none|transparent", value
            )
        ):
            raise ValueError("无法沿用无效颜色，请核对样式")
        if key in ("xLabel", "yLabel") and not (isinstance(value, str) and value.strip()):
            raise ValueError("坐标轴标题必须是非空文字")


def _validate_snapshot(data, recipe):
    """Overlay files are external input; never treat them as arbitrary document patches."""
    if (
        data["version"] != 1
        or data["recipe"] != recipe
        or set(data["items"]) - _NAMES.keys()
        or set(data) != {"version", "recipe", "items", "size"}
    ):
        raise ValueError("样式快照与当前配方不一致")
    if (
        not isinstance(data["size"], list)
        or len(data["size"]) != 2
        or not all(
            isinstance(length, (int, float)) and 0 < length < 1e5 for length in data["size"]
        )
    ):
        raise ValueError("样式快照的画布尺寸无效")
    for key, item in data["items"].items():
        _checked(item["style"], _STYLE)
        _checked(item["transform"], "x y w h rotation")
        if not {"x", "y"} <= item["transform"].keys() or not all(
            isinstance(v, (int, float)) and isfinite(v) for v in item["transform"].values()
        ):
            raise ValueError("对象位置必须是数字")
        if item["type"] != ("chart" if key.startswith("plot-") else "text"):
            raise ValueError("对象与原配方类型不一致")
        if item["type"] == "chart":
            _checked(item["axes"], "xLabel yLabel gridlines")
            _checked(item["plot"], _PLOT)
            _checked(item["legend"], _LEGEND)
            for series in item["series"].values():
                _checked(series, _SERIES)
            for axis, parts in item["lettering"].items():
                if axis not in ("x", "y") or set(parts) - {"title", "tick"}:
                    raise ValueError("未知的坐标轴样式")
                for part in parts.values():
                    _checked(part, _TEXT)
            fields = {"axes", "plot", "legend", "series", "lettering"}
        else:
            fields = {"text_hash"}
            if not re.fullmatch("[0-9a-f]{64}", item["text_hash"]):
                raise ValueError("文字指纹无效")
        if set(item) != {"style", "transform", "type"} | fields:
            raise ValueError("样式快照不能包含数据或其他编辑")


def _check_record(record):
    try:
        if (
            set(record) != {"version", "origin", "current", "extra_objects"}
            or record["version"] != 1
            or not isinstance(record["origin"], dict)
            or not isinstance(record["extra_objects"], bool)
        ):
            raise ValueError("编辑记录版本不匹配")
        current = record["current"]
        _validate_snapshot(current, current["recipe"])
        if record["origin"]:
            _validate_snapshot(record["origin"], current["recipe"])
    except (KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("编辑记录结构无效") from exc


def overlay(doc):
    """Portable style history for replay. No chart payloads, paths or generated labels."""
    current = snapshot(doc)
    record = dict(
        version=1,
        origin=deepcopy(_origin(doc)),
        current=current,
        extra_objects=len(doc["elements"]) != len(current["items"]),
    )
    _check_record(record)
    return record


def apply_edits(previous_doc, new_doc):
    return apply_overlay(overlay(previous_doc), new_doc)


def apply_overlay(record, new_doc):
    """Reapply user deltas by element and series identity to a freshly built pair."""
    _check_record(record)
    current = record["current"]
    if current["recipe"] != new_doc["meta"]["recipe"]:
        raise ValueError("两份工程的双图配方不一致，不能沿用编辑")
    preserved, warnings = [], []
    initial = record["origin"]
    if not initial:
        warnings.append(
            "缺少可靠的初始样式，已按当前图形保留可识别的外观和轴标题，位置由新数据决定。"
        )
    fresh = snapshot(new_doc)
    new_doc["meta"]["pair_style_origin"] = fresh
    position_ok = initial.get("size") == current["size"] == fresh["size"]
    if initial and not position_ok:
        warnings.append("画布尺寸变化，未迁移旧图位置。")
    elements = {el["id"]: el for el in new_doc["elements"]}
    if record["extra_objects"] or set(elements) != set(current["items"]):
        warnings.append("检测到增删的对象，已按配方重建，仅迁移同名对象的样式。")
    moved = {}
    resized = set()
    for key, el in elements.items():
        item = current["items"].get(key)
        if not item or item["type"] != el["type"]:
            continue
        base = initial.get("items", {}).get(key, {})
        if _update(item["style"], base.get("style", {}), el["style"]):
            preserved.append(_NAMES[key] + "文字样式")
        if el["type"] == "chart":
            _chart_edits(item, base, el, preserved, warnings)
        elif base and item["text_hash"] != base.get("text_hash"):
            warnings.append(_NAMES[key] + "的文字已按新配方和数据重建。")
        if not (position_ok and base):
            continue
        before, now = base["transform"], item["transform"]
        if any(now.get(k, 0) != before.get(k, 0) for k in ("w", "h", "rotation")):
            warnings.append(_NAMES[key] + "尺寸或角度已变化，保留新版布局。")
            resized.add(key)
            continue
        delta = [now[k] - before[k] for k in ("x", "y")]
        if any(delta):
            moved[key] = delta
    # A chart dragged without its peak labels should still have the labels
    # attached to the new positions. Do not double-apply a group translation.
    for key in ("peak-D", "peak-G"):
        if "plot-b" in resized:
            moved.pop(key, None)
        elif key in elements and "plot-b" in moved:
            moved.setdefault(key, moved["plot-b"])
    for key, delta in moved.items():
        transform = elements[key]["transform"]
        for axis, offset in zip(("x", "y"), delta):
            transform[axis] += offset
        preserved.append(_NAMES[key] + "位移")
    _sync_transitions(new_doc, elements)
    return dict(preserved=list(dict.fromkeys(preserved)), warnings=list(dict.fromkeys(warnings)))
