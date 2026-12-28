"""Deterministic two-panel recipes. Decisions live here, observations stay in the files."""

from dataclasses import dataclass
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from statistics import fmean, stdev

import xml.etree.ElementTree as ET

from pair_review import (
    SVG, inspect_svg, measurement_hash, peak_ink, readback, scale, verify_measurements,
)
from pair_semantics import check_rate_edit, check_semantics, raman_acquisition
from pair_annotations import canonical_labels
from figure_input import FigureInputError
from spectrum_text import spectrum


PRESET = json.loads(
    (Path(__file__).resolve().parents[2] / "presets/data-pair.json").read_text(encoding="utf8")
)
LAYOUT = PRESET["layout"]
RAMAN = PRESET["her_raman"]


def preset_hash():
    return sha256(json.dumps(PRESET, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class PairInputError(FigureInputError):
    """Kept as the public exception type for pair recipe callers."""


def numbers(table, field="data"):
    labels = table["columns"]
    if len(labels) < 2 or len(set(labels)) != len(labels) or len(table["rows"]) < 2:
        raise PairInputError(
            "PAIR_TABLE_SHAPE", "需要不同列名、至少两列和两行数据", field, "review_columns"
        )
    rows = []
    for i, row in enumerate(table["rows"], 1):
        if len(row) != len(labels):
            raise PairInputError(
                "PAIR_WIDTH",
                f"数据行 {i} 列数错误",
                field,
                "review_columns",
                data_row=i,
                expected=len(labels),
                actual=len(row),
            )
        values = []
        for label, value in zip(labels, row):
            try:
                if isinstance(value, bool) or not math.isfinite(float(value)):
                    raise ValueError
                values.append(float(value))
            except (ValueError, TypeError, OverflowError):
                raise PairInputError(
                    "PAIR_INVALID_VALUE",
                    f"数据行 {i} 的 {label} 列不是有效数值，请核对原始记录",
                    field,
                    "review_cell",
                    data_row=i,
                    column=label,
                ) from None
        rows.append(values)
    seen = {}
    for i, row in enumerate(rows, 1):
        if row[0] in seen:
            raise PairInputError(
                "PAIR_DUPLICATE_X",
                f"横坐标 {row[0]:g} 在数据行 {seen[row[0]]} 和 {i} 重复，请先明确重复测量的分组和统计口径",
                field,
                "review_replicates",
                column=labels[0],
                data_row=i,
                first_row=seen[row[0]],
            )
        seen[row[0]] = i
    return rows


def raman(rows):
    if len(rows[0]) != 2:
        raise PairInputError("RAMAN_COLUMNS", "请指定单条拉曼谱", "right_path", "review_columns")
    points = sorted(rows)

    def peak(name, lo, hi):
        values = [(x, y) for x, y in points if lo <= x <= hi]
        if len(values) < 3:
            raise PairInputError(
                "RAMAN_SAMPLING",
                f"{name} 峰搜索区 {lo}–{hi} cm⁻¹ 采样不足，至少需要三个点",
                "right_path",
                "review_spectrum",
                peak=name,
                window=[lo, hi],
                count=len(values),
            )
        best = max(values, key=lambda v: v[1])
        if best in (values[0], values[-1]) or sum(y == best[1] for _, y in values) != 1:
            raise PairInputError(
                "RAMAN_AMBIGUOUS_PEAK",
                f"{name} 峰搜索区 {lo}–{hi} cm⁻¹ 缺少唯一内部峰",
                "right_path",
                "review_spectrum",
                peak=name,
                window=[lo, hi],
            )
        return best

    d, g = (peak(name, *RAMAN["peaks_cm_inv"][name]) for name in ("D", "G"))
    wings = [[p for p in points if lo <= p[0] <= hi] for lo, hi in RAMAN["baseline_cm_inv"]]
    if not all(len(w) >= 2 for w in wings):
        raise PairInputError(
            "RAMAN_BASELINE",
            "两段基线各需至少两个点，窗口 cm⁻¹ " + str(RAMAN["baseline_cm_inv"]),
            "right_path",
            "review_spectrum",
            windows=RAMAN["baseline_cm_inv"],
            counts=list(map(len, wings)),
        )
    base = wings[0] + wings[1]
    xm, ym = map(fmean, zip(*base))
    slope = sum((x - xm) * (y - ym) for x, y in base) / sum((x - xm) ** 2 for x, _ in base)
    intercept = ym - slope * xm
    dh, gh = [y - slope * x - intercept for x, y in (d, g)]
    if min(dh, gh, d[1], g[1]) <= 0:
        raise PairInputError(
            "RAMAN_PEAK_HEIGHT", "峰高非正，无法报告可靠强度比", "right_path", "review_spectrum"
        )
    return dict(
        D=d[0],
        G=g[0],
        raw_ratio=d[1] / g[1],
        corrected_ratio=dh / gh,
        raw_heights=[d[1], g[1]],
        corrected_heights=[dh, gh],
        baseline=dict(
            slope=slope, intercept=intercept, n=len(base), windows=RAMAN["baseline_cm_inv"]
        ),
    )


def _replicate_groups(labels):
    groups = {}
    for j, name in enumerate(labels[1:], 1):
        m = re.fullmatch(r"(.+?)[ _.-]+(?:rep(?:licate)?[ _.-]*|r)?(\d+)", name, re.I)
        if not m:
            raise PairInputError(
                "REPLICATE_LABEL",
                "请按 组名_1,组名_2,组名_3 提供重复列",
                "left_path",
                "review_replicates",
                column=name,
            )
        ids = groups.setdefault(m[1], {})
        if int(m[2]) in ids:
            raise PairInputError(
                "REPLICATE_DUPLICATE",
                f"{name} 重复编号冲突",
                "left_path",
                "review_replicates",
                column=name,
                first_column=labels[ids[int(m[2])]],
            )
        ids[int(m[2])] = j
    return groups


def replicates(labels, rows):
    groups = _replicate_groups(labels)
    result, cells = [], []
    for name, ids in groups.items():
        if len(ids) < 2:
            raise PairInputError(
                "REPLICATE_MISSING",
                f"{name} 的重复数不足，不能计算样本 SD",
                "left_path",
                "review_replicates",
                group=name,
                count=len(ids),
            )
        for i, row in enumerate(rows, 1):
            samples = [row[j] for j in ids.values()]
            result.append([row[0], fmean(samples), name, stdev(samples)])
            cells.append(dict(row=i, columns=[labels[j] for j in ids.values()], n=len(samples)))
    return result, cells


def thermal(labels, rows, reference_group):
    if len(labels) != 3 or len(rows) < 5:
        raise PairInputError(
            "DSF_SAMPLING",
            "DSF 需要温度及两组荧光信号，至少五个温度点",
            "right_path",
            "review_transition",
            count=len(rows),
        )
    names = labels[1:]
    if not isinstance(reference_group, str) or reference_group not in names:
        raise PairInputError(
            "DSF_REFERENCE_REQUIRED" if reference_group is None else "DSF_REFERENCE_UNKNOWN",
            "请指定参照组，ΔTm 按另一组减参照组计算。可选组为 " + "、".join(names),
            "reference_group",
            "confirm_reference_group",
            candidates=names,
        )
    target = next(name for name in names if name != reference_group)
    rows = sorted(rows)
    tm = {}
    for j in (1, 2):
        slopes = [
            (abs((b[j] - a[j]) / (b[0] - a[0])), rows[i][0])
            for i, (a, b) in enumerate(zip(rows, rows[2:]), 1)
        ]
        best = max(slopes)
        if best in (slopes[0], slopes[-1]) or sum(v == best[0] for v, _ in slopes) != 1:
            raise PairInputError(
                "DSF_AMBIGUOUS_TM",
                f"{labels[j]} 斜率峰不唯一或在边界，需人工判断",
                "right_path",
                "review_transition",
                group=labels[j],
            )
        tm[labels[j]] = best[1]
    return dict(
        tm=tm,
        delta_tm=tm[target] - tm[reference_group],
        order=[target, reference_group],
        reference_group=reference_group,
        target_group=target,
        method="max |central secant slope| at sampled T",
    )


def series(labels, rows):
    data, cells = [], []
    for j, name in enumerate(labels[1:], 1):
        for i, row in enumerate(rows, 1):
            data.append([row[0], row[j], name])
            cells.append(dict(row=i, columns=[name], n=1))
    return data, cells


def source_mapping_matches(meta, panel, data):
    """Rebuild the series-to-column relation without copying the input table.

    Both recipes emit one block per series. ordered() can reorder blocks,
    but never changes input row order within a block.
    """
    sources = meta.get("data_sources")
    if not isinstance(sources, list) or len(sources) < 2:
        return False
    source = sources[0 if panel == "plot-a" else 1]
    info = data.get("source_info")
    if not isinstance(info, dict) or not isinstance(source, dict):
        return False
    original = source.get("value_fingerprint")
    if not isinstance(original, dict) or original != info.get("original_fingerprint"):
        return False
    for key in ("kind", "format", "sha256", "sheet_name", "selected_worksheet", "header_row", "row_gaps"):
        if source.get(key) != info.get(key):
            return False
    labels, count = original.get("columns"), original.get("row_count")
    if (type(count) is not int or count <= 0 or not isinstance(labels, list)
            or len(labels) < 2 or not all(isinstance(x, str) for x in labels)):
        return False
    grouped = meta["recipe"] == "kinetics_dsf" and panel == "plot-a"
    if info.get("transform") != ("group mean and sample SD" if grouped else "wide to long"):
        return False
    if grouped:
        try:
            groups = _replicate_groups(labels)
        except ValueError:
            return False
        columns = {name: [labels[j] for j in ids.values()] for name, ids in groups.items()}
    else:
        columns = {name: [name] for name in labels[1:]}
    cells = data.get("source_cells")
    rows = (data.get("inline") or {}).get("rows")
    if (not isinstance(rows, list) or not isinstance(cells, list)
            or len(rows) != count * len(columns) or len(cells) != len(rows)):
        return False
    for i, (row, cell) in enumerate(zip(rows, cells)):
        if not isinstance(row, list) or len(row) < 3 or not isinstance(row[2], str):
            return False
        if i % count == 0:
            name = row[2]
            expected = columns.pop(name, None)
            if not expected:
                return False
        if (row[2] != name or not isinstance(cell, dict)
                or type(cell.get("row")) is not int or cell["row"] != i % count + 1
                or cell.get("columns") != expected or type(cell.get("n")) is not int
                or cell["n"] != len(expected)):
            return False
    return True


def caption(key, value, x, y, width, size=8, anchor="start"):
    return dict(
        id=key,
        type="text",
        text=value,
        transform=dict(x=x, y=y, w=width, h=4),
        style=dict(
            fontFamily=LAYOUT["font"],
            fontSizePt=size,
            fill="#18283C",
            textAnchor=anchor,
        ),
    )


def chart(api, panel, pts, cells, info, labels, recipe, colors, errors=False):
    multi = len({p[2] for p in pts}) > 1
    mapping = dict(x="x", y="value")
    if multi:
        mapping["group"] = "series"
    if errors:
        mapping["error"] = "sd"
    data = dict(columns=["x", "value", "series"] + (["sd"] if errors else []), rows=pts)
    el = api.bcall(
        "data.make_chart_element",
        data=data,
        chart_type="line_multi" if multi else "line",
        mapping=mapping,
        transform=LAYOUT[panel],
    )
    el["id"] = "plot-" + panel
    el["style"] = dict(fontFamily=LAYOUT["font"], fontSizePt=LAYOUT["tick_pt"])
    spec = el["chart"]
    discrete = panel == "a" and (errors or len(pts) <= 50 * len(colors))
    styles = {}
    for name in dict.fromkeys(row[2] for row in pts):
        index = list(colors).index(name) if multi else 0
        key = "group|series|s:" + name if multi else "series|value|s:value"
        styles[key] = dict(
            stroke=colors[name] if multi else "#143F5A",
            marker=LAYOUT["markers"][index % len(LAYOUT["markers"])] if discrete else "none",
        )
    spec["axes"].update(xLabel=labels[0], yLabel=labels[1])
    spec["presentation"] = {
        "plot": {
            "lineWidthPt": LAYOUT["line_pt"],
            "markerSizePt": LAYOUT["marker_pt"] if discrete else 0,
            "axisWidthPt": 0.7,
            "tickDirection": "in",
            "errorStyle": "bars",
        },
        "legend": {"position": LAYOUT["legends"][recipe]["ab".index(panel)]},
        "series": styles,
        "pair": dict(
            padding=LAYOUT["padding_mm"], potential=recipe == "her_raman" and panel == "a"
        ),
    }
    if errors:
        spec["statistics"] = dict(
            center="mean",
            spread="SD",
            uncertainty_source="column",
            uncertainty_column="sd",
            n=cells[0]["n"],
            n_definition="replicate columns per group and x; replicate type unspecified",
        )
    inline = spec["data"]["inline"]
    derived = dict(
        info,
        original_fingerprint=info["value_fingerprint"],
        transform="group mean and sample SD" if errors else "wide to long",
        value_fingerprint=dict(
            algorithm="canonical_columns_rows_json_sha256",
            sha256=api._table_value_sha256(inline),
            columns=inline["columns"],
            row_count=len(inline["rows"]),
        ),
    )
    spec["data"]["source_info"] = derived
    spec["data"]["source_cells"] = cells
    return el


def load_previous(path):
    path = Path(path)
    if path.suffix.lower() != ".json" or path.stat().st_size > 8 * 1024**2:
        raise ValueError("请选择已通过检查的 pair.json")
    raw = path.read_bytes()
    prior = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(prior, dict) or prior.get("ok") is not True:
        raise ValueError("历史记录未通过检查")
    # A standalone recipe remains portable. Inside its bundle, result.json
    # is the last write and the authority even if a process stopped mid-save.
    marker = path.with_name("result.json")
    if path.name.lower() == "pair.json" and (marker.exists() or path.with_name("manifest.json").exists()):
        if not marker.is_file():
            raise ValueError("双图交付未完成，缺少 result.json，请先核对原始交付目录。")
        result = json.loads(marker.read_bytes())
        if not isinstance(result, dict) or result.get("status") != "ready_for_review":
            raise ValueError("双图交付未完成，result.json 尚未就绪，不能沿用此记录。")
        entries = result.get("artifacts")
        if not isinstance(entries, list):
            raise ValueError("双图交付记录缺少产物清单。")
        hashes = [item.get("sha256") for item in entries
                  if isinstance(item, dict) and item.get("name") == "pair.json"]
        if hashes != [sha256(raw).hexdigest()]:
            raise ValueError("pair.json 与最终交付记录不符，请核对原始交付目录。")
    record = prior.get("replay")
    if not isinstance(record, dict) or record.get("recipe") not in ("her_raman", "kinetics_dsf"):
        raise ValueError("记录缺少有效的 replay 配方")
    if record.get("preset_sha256") != preset_hash():
        raise ValueError("预设已变化，请核对新预设后重新建图")
    files, labels, outputs = record.get("inputs"), record.get("labels"), record.get("outputs")
    if (
        not isinstance(files, list)
        or len(files) != 2
        or not isinstance(labels, dict)
        or set(labels) - {"x_label", "y_label"}
        or not isinstance(outputs, dict)
        or set(outputs) != {"svg", "png", "pdf"}
        or not isinstance(prior.get("metrics"), dict)
    ):
        raise ValueError("历史记录中的文件、标签或计算信息不完整")
    for item in files:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("name"), str)
            or not item["name"]
            or Path(item["name"]).name != item["name"]
            or item["name"] in (".", "..")
            or not isinstance(item.get("sha256"), str)
        ):
            raise ValueError("输入清单必须为两个带指纹的文件名")
    if any(
        not re.fullmatch("[a-f0-9]{64}", str(h))
        for h in [*outputs.values(), *(v["sha256"] for v in files)]
    ):
        raise ValueError("旧记录的文件指纹无效")
    if record["recipe"] == "kinetics_dsf" and "bindings" in record:
        binding = record["bindings"]
        metrics = prior["metrics"]
        if (
            not isinstance(binding, dict)
            or not binding.get("reference_group")
            or binding["reference_group"] != metrics.get("reference_group")
            or metrics.get("order") != [metrics.get("target_group"), binding["reference_group"]]
        ):
            raise ValueError("旧记录的参照组信息不一致，拒绝沿用")
    if "renderer" in record and record["renderer"] != 3:
        raise ValueError("无法识别的双图渲染版本")
    if "dsf_dash" in record and (record["recipe"] != "kinetics_dsf"
                                 or record.get("renderer") != 3 or record["dsf_dash"] != 1):
        raise ValueError("无法识别的热转移图线型设置")
    if "style" in record and record.get("renderer") != 3:
        raise ValueError("旧版记录不能加载外部样式")
    return prior


def same_bindings(previous, recipe, left, right):
    # The first column always carries x. Preserve HER colours and detect renamed units.
    if not isinstance(previous, dict):
        raise PairInputError(
            "PAIR_LEGACY",
            "旧记录没有样品绑定，请先明确参照和单位再用新建模式生成",
            "refresh_from",
            "start_new_pair",
        )
    for side, labels in (("left", left), ("right", right)):
        before = previous.get(side)
        if (
            not isinstance(before, list)
            or not before
            or not all(isinstance(c, str) for c in before)
            or before[0] != labels[0]
            or sorted(before[1:]) != sorted(labels[1:])
        ):
            raise PairInputError(
                "PAIR_SCHEMA_CHANGED",
                "表头、样品或单位已变化，请核对后重新建图",
                side + "_path",
                "review_columns",
                expected=before,
                actual=labels,
            )
    if recipe == "kinetics_dsf" and previous.get("reference_group") not in right[1:]:
        raise PairInputError(
            "DSF_REFERENCE_UNKNOWN",
            "记录中的参照组与新表不一致",
            "reference_group",
            "confirm_reference_group",
            candidates=right[1:],
        )


def ordered(data, cells, names):
    # Reorder only the derived series. Do not lose the original cell addresses.
    rank = {name: i for i, name in enumerate(names)}
    ids = sorted(range(len(data)), key=lambda i: rank[data[i][2]])
    return [data[i] for i in ids], [cells[i] for i in ids]


@dataclass
class ComposedPair:
    doc: dict
    caption: str
    replay_settings: dict
    changes: dict
    warnings: list


def _axis_titles(doc, panel):
    for el in doc.get("elements", []):
        if el.get("id") == panel and el.get("type") == "chart":
            axes = el.get("chart", {}).get("axes", {})
            return axes.get("xLabel"), axes.get("yLabel")
    raise ValueError("缺少原双图对象 " + panel)


def render_pair_svg(api, doc):
    try:
        return api._render_svg(doc)
    except (api.ToolError, api.BridgeCallError, api.BridgeError) as exc:
        if "PAIR_LEGEND_NO_SPACE" not in str(exc):
            raise
        raise PairInputError(
            "PAIR_LEGEND_NO_SPACE",
            "图例没有足够的排版空间，请核对样品简称或调整版面。原始数据未更改。",
            "legend",
            "review_layout",
        ) from exc


def _separate_peak_labels(api, doc):
    """Move only generated text, before recording the editable layout origin."""
    positions = {el["id"]: el["transform"] for el in doc["elements"]}
    d, g = positions["peak-D"], positions["peak-G"]
    if g["x"] - d["x"] >= d["w"] or abs(d["y"] - g["y"]) >= d["h"]:
        return False
    dpi = 300
    masks = peak_ink(ET.fromstring(render_pair_svg(api, doc)), doc, dpi)
    if not masks:
        return False
    left, right = [mask.getbbox() for mask in masks]
    if not left or not right or min(left[3], right[3]) <= max(left[1], right[1]):
        return False
    overlap = left[2] - right[0]
    if overlap <= 0:
        return False
    # Keep each peak underneath its own label and leave a 1 mm reading gap.
    offset = (overlap * 25.4 / dpi + 1) / 2
    d["x"] -= offset
    g["x"] += offset
    return True


def _stack_temperature_note(api, doc):
    """Use the free line under the title if the generated ΔTm note outgrows its slot."""
    note = next(el for el in doc["elements"] if el["id"] == "note-b")
    # The fixed 7 pt template has room for the standard numeric prefix/suffix
    # and eight full-width characters beside the title. Only probe longer notes.
    if len(note["text"]) <= len("ΔTm ( − ) = -0.00 °C") + 8:
        return False
    from svg_export import render_alpha

    # Measure the actual glyphs using the export engine, before adding either
    # chart. The white canvas and other text must not contribute to this mask.
    root = ET.fromstring(render_pair_svg(api, doc))
    root[:] = [root.find(f"./{SVG}text[@data-fig-id='note-b']")]
    width = doc["canvas"]["width_mm"]
    height = LAYOUT["b"]["y"]
    root.set("height", f"{height}mm")
    root.set("viewBox", f"0 0 {width} {height}")
    dpi = 300
    with render_alpha(ET.tostring(root, encoding="unicode"), doc, dpi) as mask:
        bounds = mask.getbbox()
    box = note["transform"]
    left = bounds[0] * 25.4 / dpi if bounds else 0
    if left >= box["x"]:
        return False
    start = LAYOUT["b"]["x"] + 2
    if left < start:
        raise PairInputError(
            "PAIR_NOTE_NO_SPACE",
            "温差标注超出右图宽度，请为两表选择一致、可区分的样品简称。未截断组名。",
            "note-b",
            "review_layout",
        )
    box.update(x=start, w=box["x"] + box["w"] - start, y=height - 2.6, h=2.6)
    return True


def compose_pair(api, args, sources, *, prior=None, replay=False, previous_doc=None):
    """Shared by the browser preview, MCP and local runner. Does not write to disk."""
    a = dict(args)
    recipe = a.get("recipe")
    if recipe not in ("her_raman", "kinetics_dsf"):
        raise ValueError("请选择 her_raman 或 kinetics_dsf")
    if (prior is not None or previous_doc is not None) and any(
        k in a for k in ("x_label", "y_label", "reference_group")
    ):
        raise ValueError("换表或复现沿用原配置，修改标签或参照组请新建")
    record = prior["replay"] if prior is not None else {}
    current_layout = not replay or record.get("renderer") == 3
    legacy = replay and "bindings" not in record
    previous = record.get("bindings")
    style = record.get("style")
    if prior is not None:
        if recipe != record["recipe"]:
            raise ValueError("新旧配方不一致")
        a.update(record["labels"])
    if previous_doc is not None:
        from pair_edits import overlay

        if not isinstance(previous_doc, dict) or not isinstance(previous_doc.get("meta"), dict):
            raise ValueError("请打开双图工程后再换表")
        meta = previous_doc["meta"]
        if meta.get("recipe") != recipe or not meta.get("pair_bindings"):
            raise PairInputError(
                "PAIR_LEGACY",
                "原工程与本配方不符或没有样品绑定，请新建双图",
                "previous_doc",
                "start_new_pair",
            )
        verify_measurements(previous_doc)
        previous = meta["pair_bindings"]
        if "pair_labels" not in meta:
            # Earlier projects stored the original axis titles only on plot-a.
            for key, title in zip(("x_label", "y_label"), _axis_titles(previous_doc, "plot-a")):
                if title:
                    a[key] = title
        else:
            for key in ("x_label", "y_label"):
                if key in meta["pair_labels"]:
                    a[key] = meta["pair_labels"][key]
        style = overlay(previous_doc)
    labels = {k: a[k] for k in ("x_label", "y_label") if k in a}
    if any(not isinstance(v, str) or not v.strip() for v in labels.values()):
        raise ValueError("轴标题应为非空字符串")
    (left, li), (right, ri) = sources
    # All columns participate in a pair. A reader-generated suffix can equal
    # an actual sample ID, even if the previous binding matches perfectly.
    for field, info in (("left_path", li), ("right_path", ri)):
        if repair := info.get("header_repair"):
            cells = repair["cells"]
            reason = "表头重名" if len(cells) > 1 else "表头为空"
            sheet = info["sheet_name"]
            raise PairInputError(
                "PAIR_HEADER_INVALID",
                f"工作表「{sheet}」的 {'、'.join(cells)} {reason}。"
                "请核对样本，在工作簿副本中补全唯一列名后重试。自动补名不能用于科研分组。",
                field, "review_columns", sheet_name=sheet, header_row=info["header_row"],
                cells=cells, repair_count=repair["count"],
            )
        if omitted := info.get("omitted_formulas"):
            sheet = info["sheet_name"]
            cells, count = omitted["cells"], omitted["count"]
            positions = "、".join(cells) + (" 等" if count > len(cells) else "")
            raise PairInputError(
                "PAIR_FORMULA_CACHE_MISSING",
                f"工作表「{sheet}」的 {positions} 共 {count} 个公式缺少缓存，整行数据无法读取。"
                "请在本机重算并保存工作簿副本，或提供核对后的数值表。已停止生成双图。",
                field, "review_workbook", sheet_name=sheet, header_row=info["header_row"],
                cells=cells, missing_count=count,
            )
    lx, rx = left["columns"], right["columns"]
    lrows, rrows = numbers(left, "left_path"), numbers(right, "right_path")
    is_her = recipe == "her_raman"
    if replay:
        if [s["sha256"] for s in (li, ri)] != [item["sha256"] for item in record["inputs"]]:
            raise ValueError("原始文件已变化，不能作为严格复现")
    if not legacy and (prior is not None or previous_doc is not None):
        same_bindings(previous, recipe, lx, rx)
    semantics = check_semantics(
        recipe, left, right, li, ri, x_label=a.get("x_label"), y_label=a.get("y_label")
    )
    if is_her:
        if "reference_group" in a:
            raise ValueError("reference_group 仅适用于 kinetics_dsf")
        ldata, lcells = series(lx, lrows)
        if previous:
            ldata, lcells = ordered(ldata, lcells, previous["left"][1:])
        metrics = raman(rrows)
        metrics["headers"] = ri.get("headers", [])
        acquisition, uncertain = raman_acquisition(metrics["headers"])
        if acquisition:
            metrics["acquisition"] = acquisition
        titles = ["HER polarization", "Raman spectrum"]
        ylabel = "Current density (mA cm⁻²)"
        rlabels = ["Raman shift (cm⁻¹)", "Intensity (a.u.)"]
    else:
        ldata, lcells = replicates(lx, lrows)
        groups = {p[2]: c["n"] for p, c in zip(ldata, lcells)}
        if len(rx) != 3 or set(groups) != set(rx[1:]):
            raise PairInputError(
                "DSF_GROUP_MISMATCH",
                "两张表须包含相同的两个样品组",
                "right_path",
                "review_groups",
                left_groups=list(groups),
                right_groups=rx[1:],
            )
        if len(set(groups.values())) != 1:
            raise PairInputError(
                "REPLICATE_COUNT_MISMATCH",
                "当前配方要求各组重复数一致，请核对原表",
                "left_path",
                "review_replicates",
                counts=groups,
            )
        reference = previous["reference_group"] if previous else a.get("reference_group")
        if legacy:
            if prior.get("metrics", {}).get("order") != [rx[2], rx[1]]:
                raise ValueError("旧记录没有可核验的比较方向，请明确参照组后重新建图")
            reference = rx[1]
        metrics = thermal(rx, rrows, reference)
        if not legacy:
            # The same sample keeps its colour even when the comparison is reversed.
            names = sorted(groups)
            ldata, lcells = ordered(ldata, lcells, names)
            metrics["tm"] = {name: metrics["tm"][name] for name in names}
        metrics["n"] = groups
        titles = ["Enzyme kinetics", "Thermal shift"]
        ylabel = "Initial rate"
        rlabels = ["Temperature (°C)", "Fluorescence (a.u.)"]
    annotations = canonical_labels(recipe, metrics)
    rdata, rcells = series(rx, rrows)
    if not is_her and not legacy:
        rdata, rcells = ordered(rdata, rcells, names)
    bindings = dict(left=previous["left"] if previous else lx, right=rx)
    if not is_her:
        bindings["reference_group"] = metrics["reference_group"]
    doc = api.tool_figure_create(dict(**PRESET["canvas"], title=recipe))["doc"]
    doc["meta"].update(data_sources=[li, ri], recipe=recipe, metrics=metrics, pair_preset=PRESET)
    if not legacy:
        doc["meta"]["pair_bindings"] = bindings
    names = list(dict.fromkeys(p[2] for p in ldata))
    palette = LAYOUT["palette"]
    colors = {name: palette[i % len(palette)] for i, name in enumerate(names)}
    for i, key in enumerate("ab"):
        x = 2 + LAYOUT[key]["x"]
        doc["elements"].extend(
            [
                caption("panel-" + key, key, x, 1, 5, LAYOUT["panel_pt"]),
                caption("heading-" + key, titles[i], x + 12, 1.7, 34, LAYOUT["title_pt"]),
            ]
        )
        if "note-" + key in annotations:
            doc["elements"].append(
                caption(
                    "note-" + key,
                    annotations["note-" + key],
                    x + 44,
                    2.3,
                    39,
                    LAYOUT["note_pt"],
                    "end",
                )
            )
    # Keep the first-generation coordinates when replaying older records.
    stacked_note = (
        current_layout
        and not is_her
        and (not replay or record.get("stacked_note") == 1)
        and _stack_temperature_note(api, doc)
    )
    doc["elements"].extend(
        [
            chart(
                api,
                "a",
                ldata,
                lcells,
                li,
                [a.get("x_label") or lx[0], a.get("y_label") or ylabel],
                recipe,
                colors,
                not is_her,
            ),
            chart(api, "b", rdata, rcells, ri, rlabels, recipe, colors),
        ]
    )
    if current_layout:
        for element in doc["elements"][-2:]:
            presentation = element["chart"]["presentation"]
            corner = presentation["legend"]["position"]
            presentation["pair"].update(
                autoLegend=True, preferredLegend="inside-tl" if corner == "none" else corner
            )
            presentation["legend"]["position"] = "inside-best"
    right_chart = doc["elements"][-1]
    spec = right_chart["chart"]
    guides = spec["presentation"]["pair"]
    # The original two-solid-line layout must remain byte-replayable. Record
    # the default separately from any manual line style in the saved overlay.
    dsf_dash = not is_her and current_layout and (prior is None or record.get("dsf_dash") == 1)
    if dsf_dash and previous_doc is not None:
        original = style["origin"].get("items", {}).get("plot-b", {})
        dsf_dash = "dashCycle" in original.get("plot", {})
    if dsf_dash:
        spec["presentation"]["plot"]["dashCycle"] = ["solid", "dash"]
    if is_her:
        ys = [r[1] for r in rrows]
        base = metrics["baseline"]
        limits = [min(r[0] for r in rrows), max(r[0] for r in rrows)]
        ys.extend(base["slope"] * x + base["intercept"] for x in limits)
        spec["axes"].update(
            yMin=min(0, min(ys)) if min(ys) >= 0 else min(ys) - 0.04 * (max(ys) - min(ys)),
            yMax=max(ys) + (max(ys) - min(ys)) * RAMAN["peak_headroom"],
        )
        guides.update(
            baseline=base,
            limits=limits,
            rawLabel=f"Raw ID/IG = {metrics['raw_ratio']:.4f}",
            peaks=[[metrics[k], y] for k, y in zip(("D", "G"), metrics["raw_heights"])],
        )
        root = ET.fromstring(render_pair_svg(api, doc))
        plot = root.find(f".//{SVG}g[@data-fig-id='plot-b']")
        line = plot.find(f".//{SVG}path[@data-chart-part='series']")
        sx, sy = (scale(line.get("data-" + axis + "-scale")) for axis in "xy")
        mm = 25.4 / doc["canvas"]["dpi"]
        for peak, (x, y) in zip(("D", "G"), guides["peaks"]):
            center = right_chart["transform"]["x"] + sx(x) * mm
            top = right_chart["transform"]["y"] + sy(y) * mm
            doc["elements"].append(
                caption(
                    "peak-" + peak,
                    annotations["peak-" + peak],
                    center - 8,
                    top - 5.4,
                    16,
                    7.5,
                    "middle",
                )
            )
    else:
        guides["transitions"] = [
            [t, next(row[rx.index(name)] for row in rrows if row[0] == t), colors[name]]
            + ([name] if current_layout else [])
            for name, t in metrics["tm"].items()
        ]
        guides["legendSuffix"] = {name: f"   {t:g} °C" for name, t in metrics["tm"].items()}

    # Preserve raw acquisition metadata and calculation conventions alongside the figure.
    if is_her:
        windows = " and ".join(f"{lo:g}–{hi:g}" for lo, hi in metrics["baseline"]["windows"])
        description = (
            f"D = {metrics['D']:g} cm⁻¹, G = {metrics['G']:g} cm⁻¹. "
            f"ID/IG = {metrics['raw_ratio']:.6f} (raw peak heights), "
            f"{metrics['corrected_ratio']:.6f} (baseline-corrected peak heights). "
            f"Dashed line fitted by least squares over the shaded windows {windows} cm⁻¹, "
            "evaluated at the raw peak positions. No replicate statistics inferred."
        )
        if acquisition:
            acquisition_labels = {
                "laser_wavelength": "Laser wavelength",
                "acquisition_time": "Acquisition time",
                "accumulation_count": "Accumulations",
            }
            description += "\n" + ", ".join(
                f"{label} {setting['value']:.15g}" + ("" if setting["unit"] == "1" else " " + setting["unit"])
                for key, label in acquisition_labels.items() if (setting := acquisition.get(key))
            ) + "."
        if uncertain:
            description += "\nAmbiguous acquisition settings omitted from summary. Check original headers."
        if metrics["headers"]:
            description += "\n\n" + "\n".join(metrics["headers"])
    else:
        description = (
            f"Mean ± sample SD (ddof=1), n = {lcells[0]['n']} replicate columns per point. "
            "Replicate type unspecified. Tm estimated from maximum absolute central slope "
            f"at sampled temperatures. {annotations['note-b']}."
        )

    changes = dict(preserved=[], warnings=[])
    settings = dict(
        recipe=recipe, labels=labels, version=PRESET["version"], preset_sha256=preset_hash()
    )
    if not legacy:
        settings["bindings"] = bindings
    if current_layout:
        from pair_edits import snapshot, apply_overlay

        settings["renderer"] = 3
        if dsf_dash:
            settings["dsf_dash"] = 1
        if stacked_note:
            settings["stacked_note"] = 1
        # Strict replay of an older record keeps its coordinates. The layout
        # audit will still flag overlapping labels in the reproduced image.
        if is_her and (not replay or record.get("peak_spacing") == 1):
            if _separate_peak_labels(api, doc):
                settings["peak_spacing"] = 1
        doc["meta"]["pair_style_origin"] = snapshot(doc)
        doc["meta"]["pair_labels"] = labels
        if style is not None:
            before = [_axis_titles(doc, k) for k in ("plot-a", "plot-b")]
            changes = apply_overlay(style, doc)
            after = [_axis_titles(doc, k) for k in ("plot-a", "plot-b")]
            if before != after:
                semantics = check_semantics(
                    recipe,
                    left,
                    right,
                    li,
                    ri,
                    x_label=after[0][0],
                    y_label=after[0][1],
                    right_labels=after[1] if before[1] != after[1] else None,
                )
                if not is_her:
                    warning = check_rate_edit(before[0][1], after[0][1])
                    if warning:
                        semantics["warnings"].append(warning)
                        semantics["status"] = "needs_review"
            settings["style"] = style
    # Bind the two named regions to their own elements. Anchors aid selection
    # and review but are not part of the exported marks.
    if current_layout:
        width, height = (doc["canvas"][key + "_mm"] for key in ("width", "height"))
        for index, key in enumerate("ab"):
            ids = [
                el["id"]
                for el in doc["elements"]
                if el["id"].endswith("-" + key) or (key == "b" and el["id"].startswith("peak-"))
            ]
            doc["anchors"].append(
                dict(
                    id="pair-" + key,
                    label=key,
                    bbox_mm=dict(x=index * width / 2, y=0, w=width / 2, h=height),
                    bbox_norm=dict(x=index / 2, y=0, w=0.5, h=1),
                    element_ids=ids,
                )
            )
    if is_her and uncertain:
        semantics["warnings"].append(
            "拉曼采集参数存在冲突或数值、单位不明确，未纳入摘要，请核对原始注释头中的"
            + "、".join(uncertain) + "。"
        )
        semantics["status"] = "needs_review"
    doc["meta"]["pair_semantics"] = semantics
    doc["meta"]["pair_measurements_v1"] = measurement_hash(doc)
    return ComposedPair(doc, description, settings, changes, semantics["warnings"])


def audit_pair(svg, doc, path=None, *, layout=None):
    return dict(layout=layout if layout is not None else inspect_svg(svg, doc),
                data=readback(svg, doc, path))


def parse_pair_text(api, raw, name, field, path=None):
    """One byte-to-table contract for the workbench, CLI and MCP."""
    if len(raw) > 20 * 1024**2 or b"\0" in raw:
        raise PairInputError(
            "PAIR_TEXT_FORMAT", "需要 20 MiB 以内的 UTF-8 文本", field, "review_file"
        )
    try:
        if b"\xef\xbf\xbd" in raw:
            raise ValueError("存在无法识别的替换字符，请核对原文件编码")
        if name.lower().endswith(".txt"):
            table, headers = spectrum(raw)
            info = api._text_source_info(table, "txt", raw, path=path)
            info["headers"] = headers
        else:
            text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            table = api.bcall("data.parse_csv", text=text, strictTable=True)
            header = [x.strip() for x in table.pop("rawHeader")]
            if header and all(
                re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", x) for x in header
            ):
                raise PairInputError(
                    "PAIR_HEADER_INVALID",
                    f"{name} 第一行全为数值，请核对是否缺少表头，避免丢失首个测量点",
                    field,
                    "review_columns",
                )
            seen = {}
            for i in range(len(table["columns"])):
                label = header[i] if i < len(header) else ""
                if not label or label in seen:
                    reason = f"与第 {seen[label]} 列重名「{label}」" if label else "缺少列名"
                    raise PairInputError(
                        "PAIR_HEADER_INVALID",
                        f"{name} 第 {i+1} 列{reason}，请按原始记录核对列名",
                        field,
                        "review_columns",
                        column_number=i + 1,
                        column=label,
                        first_column=seen.get(label),
                    )
                seen[label] = i + 1
            info = api._text_source_info(table, "csv", raw, path=path)
    except PairInputError:
        raise
    except (UnicodeError, ValueError, api.BridgeCallError) as exc:
        message = "文件需要 UTF-8 编码" if isinstance(exc, UnicodeError) else str(exc)
        raise PairInputError(
            "PAIR_TEXT_FORMAT", f"{name}　{message}", field, "review_file"
        ) from exc
    info["file_name"] = name
    return table, info


def _uploaded_table(api, obj, field):
    # Browser supplies the decoded file, never a path. Do not resolve the display name.
    if not isinstance(obj, dict) or set(obj) != {"name", "text"}:
        raise ValueError("请在工作台直接选择两个数据文件")
    name, text = obj["name"], obj["text"]
    if not isinstance(name, str) or not name or re.search(r"[\\/:\x00-\x1f]", name):
        raise ValueError("文件名不能包含目录或控制字符")
    if not isinstance(text, str):
        raise ValueError("请使用有效的 UTF-8 数据文件")
    if Path(name).suffix.lower() not in (".csv", ".tsv", ".txt"):
        raise ValueError("工作台双图支持 CSV、TSV 表格和双列 TXT 光谱")
    return parse_pair_text(api, text.encode("utf-8"), name, field)


def preview_pair(api, body):
    """Generate and check the new document without saving a project or exporting files."""
    keys = {"recipe", "left", "right", "reference_group", "x_label", "y_label", "previous_doc"}
    if not isinstance(body, dict) or set(body) - keys:
        raise ValueError("预览仅接受上传内容、配方及本次绘图设置")
    previous = body.get("previous_doc")
    sources = [_uploaded_table(api, body.get(k), k + "_path") for k in ("left", "right")]
    args = {
        key: body[key]
        for key in ("recipe", "reference_group", "x_label", "y_label")
        if key in body
    }
    pair = compose_pair(api, args, sources, previous_doc=previous)
    title = "HER 与拉曼" if args["recipe"] == "her_raman" else "酶动力学与 DSF"
    pair.doc["title"] = title + " · " + Path(body["left"]["name"]).stem[:60]
    svg = render_pair_svg(api, pair.doc)
    _, bounds = api._export_page(svg, pair.doc)
    checks = audit_pair(svg, pair.doc, layout=api._rendered_layout(svg, pair.doc, bounds))
    problems = [msg for c in checks.values() for msg in c.get("issues", [])]
    if any(c["status"] != "pass" for c in checks.values()):
        raise PairInputError(
            "PAIR_PREVIEW_CHECK",
            "；".join(problems) or "预览未通过核对",
            "preview",
            "review_layout",
            checks=checks,
        )
    return dict(
        ok=True,
        doc=pair.doc,
        svg=svg,
        metrics=pair.doc["meta"]["metrics"],
        changes=pair.changes,
        caption=pair.caption,
        checks=checks,
        warnings=pair.warnings,
    )


def _pair_source(api, args, side, saved, strict):
    """Resolve one side against the same workbook bytes used for its lineage."""
    field = side + "_path"
    path = args[field]
    tab, row = side + "_sheet", side + "_header_row"
    if Path(path).suffix.lower() not in api.SPREADSHEET_EXTENSIONS:
        if tab in args or row in args:
            raise PairInputError("PAIR_NOT_WORKBOOK", "只有工作簿才可指定工作表与表头行",
                                 tab if tab in args else row, "review_source")
        return api._parse_data_source_with_info({"path": path}, pair_field=field)

    from spreadsheet import SpreadsheetError, WorksheetSelectionError, MAX_HEADER_ROW

    old_sheet = saved.get("sheet_name", saved.get("selected_worksheet"))
    old_header = saved.get("header_row")
    sheet = args.get(tab, old_sheet)
    header = args.get(row, old_header)
    if strict and (tab in args or row in args):
        raise PairInputError("PAIR_REPLAY_BINDING", "严格复现不能更改工作表与表头行",
                             field, "use_saved_settings")
    if (tab in args or sheet is not None) and (not isinstance(sheet, str) or not sheet.strip()):
        raise PairInputError("PAIR_SHEET", f"{tab} 须为可见工作表的完整名称", tab, "select_sheet")
    if (row in args or header is not None) and (type(header) is not int or not 1 <= header <= MAX_HEADER_ROW):
        raise PairInputError("PAIR_HEADER", f"{row} 须在 1 到 {MAX_HEADER_ROW} 之间",
                             row, "confirm_header_row")
    if saved and not strict and not old_sheet and not sheet:
        # A legacy result does not identify the source tab. Never promote its
        # old first-tab default to an implicit choice for a new batch.
        raise PairInputError("PAIR_SHEET", f"旧记录没有工作表绑定，请核对并填写 {tab}",
                             tab, "select_sheet")
    try:
        data, info = api._parse_data_source_with_info(
            {"path": path, "sheet": sheet, "header_row": header}, pair_field=field)
    except WorksheetSelectionError as exc:
        raise PairInputError("PAIR_SHEET", f"{exc}。请核对 {tab} 后再生成",
                             tab, "select_sheet", candidates=exc.candidates) from exc
    except SpreadsheetError as exc:
        raise PairInputError("PAIR_WORKBOOK", f"{field} 读取失败：{exc}。请核对工作簿及 {row}",
                             field, "review_workbook") from exc
    return data, info


def _reader_copy(api, svg, out, report):
    """Keep optional reader help outside the three canonical replay outputs."""
    from pair_fonts import compatible_copy, needs_reader_copy
    if not needs_reader_copy(svg):
        return None
    import pypdfium2

    # Only inspect bytes just generated for this bundle. A changed primary
    # artifact must fail the job, never be downgraded to an optional warning.
    pdf = (out / "figure.pdf").read_bytes()
    expected = report["replay"]["outputs"]
    if sha256(pdf).hexdigest() != expected["pdf"] or sha256(svg.encode()).hexdigest() != expected["svg"]:
        raise ValueError("生成兼容副本前原图已更改，请复核交付目录。")
    try:
        data, detail = compatible_copy(svg, pdf)
    except (ValueError, RuntimeError, AttributeError, IndexError, pypdfium2.PdfiumError):
        report["svg_compatibility"] = dict(status="needs_review")
        report["warnings"].append("无法确认 SVG 兼容副本与 PDF 一致，未生成副本。请对照 PDF 核对中文样本名。")
        return None
    path = out / detail["name"]
    try:
        if path.exists() or path.is_symlink():
            raise FileExistsError(path.name)
        api._atomic_output(path, data)
    except OSError:
        warning = "兼容副本未能写入，未列入交付。请使用原始 SVG 并对照 PDF 或 PNG 核对样本名。"
        report["svg_compatibility"] = dict(status="needs_review", reason="write_failed", message=warning)
        report["warnings"].append(warning)
        return None
    if detail.get("requires_font_review"):
        detail["message"] = ("标签含扩展汉字或特殊字符。部分 SVG 阅读器会忽略指定字体，可能把不同组名显示成"
                             "相同方框。请优先使用成品 PDF 或 PNG，在目标阅读器中逐字核对后再使用 SVG。")
    else:
        detail["message"] = ("独立 SVG 显示可能因字体而异。若组名缺字，请在安装了"
                             + "、".join(detail["families"]) + " 的阅读端试用 figure.compat.svg，并与 PDF 核对。")
    report["svg_compatibility"] = detail
    report["warnings"].append(detail["message"])
    return dict(name=path.name, role="reader_copy", path=str(path), bytes=len(data),
                sha256=detail["sha256"], status=detail["status"])


def _outline_copy(api, svg, out, report):
    import pypdfium2
    from pair_fonts import outlined_copy

    try:
        data, detail = outlined_copy(svg)
        path = out / detail["name"]
        if path.exists() or path.is_symlink():
            raise FileExistsError(path.name)
        api._atomic_output(path, data)
    except (ValueError, RuntimeError, AttributeError, IndexError, TypeError, OSError, pypdfium2.PdfiumError) as exc:
        reason = "write_failed" if isinstance(exc, OSError) else "verification_failed"
        report["svg_outline"] = dict(status="needs_review", reason=reason)
        report["warnings"].append("SVG 文字转曲副本未通过校验或无法写入，未列入交付。请使用成品 PDF 或 PNG。")
        return None
    report["svg_outline"] = detail
    report["warnings"].append("接收端缺少字体时请用 figure.outlined.svg。该副本文字已转曲，需要编辑请用原始 SVG 或工程。")
    return dict(name=path.name, role="outlined_copy", path=str(path), bytes=len(data),
                sha256=detail["sha256"], status=detail["status"])


def _draw_copy(api, out, report):
    from pair_draw import draw_copy

    outline = report["svg_outline"]
    try:
        if outline["status"] != "matched_text_outlines":
            raise ValueError("missing verified outlines")
        data, detail = draw_copy((out / outline["name"]).read_bytes(), outline)
        path = out / detail["name"]
        if path.exists() or path.is_symlink():
            raise FileExistsError(path.name)
        api._atomic_output(path, data)
    except (ValueError, OSError) as exc:
        reason = "write_failed" if isinstance(exc, OSError) else "verification_failed"
        report["draw_document"] = dict(status="needs_review", reason=reason)
        report["warnings"].append("Draw 副本未能生成，请保留原始 SVG 和 PDF，勿用另存的 SVG 替代原件。")
        return None
    report["draw_document"] = detail
    return dict(name=path.name, role="draw_copy", path=str(path), bytes=len(data),
                sha256=detail["sha256"], status=detail["status"])


def _audit_artifact(path, payload):
    return dict(name=path.name, role="pair_audit", path=str(path),
                bytes=len(payload), sha256=sha256(payload).hexdigest())


def _commit_pair(api, out, result, report, extras):
    """Publish one snapshot. result.json is the commit marker, written last."""
    # Use the original decoded artifacts, not a re-read of a mutable manifest.
    record = {k: v for k, v in result.items() if k not in ("ok", "result_path", "manifest_path")}
    record["status"] = report["status"]
    record["checks"] = result["checks"] + [
        dict(name="pair_" + k, **v) for k, v in report["checks"].items()]
    for key in ("svg_compatibility", "svg_outline", "draw_document"):
        if key in report:
            record[key] = report[key]
    pair_path, manifest_path, marker = (out / n for n in ("pair.json", "manifest.json", "result.json"))

    def include_recipe(*, recovering=False):
        item = _audit_artifact(pair_path, api._bundle_json_bytes(report))
        files = result["artifacts"] + extras
        if recovering:
            files = api._surviving_artifacts(files)
        record["artifacts"] = files + [item]
        return {k: v for k, v in record.items() if k != "output_contract"}

    try:
        manifest = include_recipe()
        api._write_bundle_json(pair_path, report)
        api._write_bundle_json(manifest_path, manifest)
        for source in record["sources"]:
            if source.get("hash_match") is not True:
                name = Path(source["path"]).name
                raise api.ToolError(f"来源文件 {name} 与读表时的内容不一致，请确认来源后重新导出。")
        return api._commit_bundle_marker(marker, record, manifest_path, manifest)
    except (api.ToolError, OSError, ValueError) as exc:
        # Even when a file is locked, repair each remaining sidecar separately.
        # The original partial marker still protects against interrupted writes.
        message = str(exc) if isinstance(exc, api.ToolError) else "双图交付文件未能完整写入，请检查目录权限和文件占用。"
        report.update(ok=False, status="partial", error=message)
        record.update(status="partial", errors=[*result["errors"], dict(fatal=message)])
        manifest = include_recipe(recovering=True)
        for path, content in ((pair_path, report), (manifest_path, manifest), (marker, record)):
            try:
                api._write_bundle_json(path, content)
            except (OSError, ValueError, api.ToolError):
                pass
        raise PairInputError(
            "PAIR_DELIVERY_INCOMPLETE", message + " 请保留现场并选择新的空目录重新生成。",
            "output_directory", "review_pair_delivery", output_directory=str(out),
        ) from exc


def build_pair(api, a, *, replay=None):
    if "outline_svg" in a and not isinstance(a["outline_svg"], bool):
        raise ValueError("outline_svg 必须为布尔值")
    if "draw_document" in a and not isinstance(a["draw_document"], bool):
        raise ValueError("draw_document 必须为布尔值")
    draw = a.get("draw_document", False)
    if draw and a.get("outline_svg") is False:
        raise ValueError("Draw 副本需要文字转曲，请启用 outline_svg 或取消 draw_document。")
    keys = ("left_path", "right_path", "output_directory")
    if not all(isinstance(a.get(k), str) and a[k].strip() for k in keys):
        raise ValueError("请提供 left_path、right_path 和 output_directory 字符串")
    out = Path(a["output_directory"]).resolve()
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("请提供空输出目录，避免覆盖已有结果")
    if sum((replay is not None, "refresh_from" in a, "refresh_project" in a)) > 1:
        raise ValueError("请选择一种复现或换表方式")
    prior = replay
    previous_doc = None
    if "refresh_from" in a:
        if not isinstance(a["refresh_from"], str):
            raise ValueError("refresh_from 应为 pair.json 路径")
        prior = load_previous(a["refresh_from"])
    if "refresh_project" in a:
        project = a["refresh_project"]
        if not isinstance(project, str) or not project.lower().endswith(".json"):
            raise ValueError("refresh_project 应为已保存的双图工程 JSON 路径")
        previous_doc = api.tool_figure_load_project(dict(path=project))["doc"]
    saved = [{}, {}]
    if prior is not None:
        saved = prior["replay"]["inputs"]
    elif previous_doc is not None:
        saved = previous_doc.get("meta", {}).get("data_sources", saved)
    if not isinstance(saved, list) or len(saved) != 2 or not all(isinstance(v, dict) for v in saved):
        raise PairInputError("PAIR_SOURCE_BINDING", "原工程没有可核对的两份输入记录，请新建双图",
                             "refresh_project", "start_new_pair")
    sources = [_pair_source(api, a, side, old, replay is not None)
               for side, old in zip(("left", "right"), saved)]
    pair = compose_pair(
        api, a, sources, prior=prior, replay=replay is not None, previous_doc=previous_doc
    )
    doc = pair.doc
    li, ri = doc["meta"]["data_sources"]
    inputs, worksheets = [], {}
    for side, info, old in zip(("left", "right"), (li, ri), saved):
        item = dict(name=info["file_name"], sha256=info["sha256"])
        if info.get("kind") == "workbook":
            binding = dict(sheet_name=info["sheet_name"], header_row=info["header_row"])
            worksheets[side] = binding
            # Keep the original strict comparison for unambiguous old inputs.
            if replay is None or "sheet_name" in old:
                item.update(binding)
        inputs.append(item)
    recipe, metrics = doc["meta"]["recipe"], doc["meta"]["metrics"]
    result = api.tool_figure_export_bundle(
        dict(
            doc=doc,
            output_directory=str(out),
            input_source=[dict(path=x["locator"], sha256=x["sha256"]) for x in (li, ri)],
            output_contract=dict(
                formats=["svg", "pdf", {"format": "png", "dpi": doc["canvas"]["dpi"]}]
            ),
            case_id=recipe,
        ),
        preflight_pair=pair.replay_settings.get("renderer") == 3,
        defer_ready=True,
    )
    if result["errors"]:
        missing = next((e for e in result["errors"]
                        if isinstance(e, dict) and e.get("error_code") == "FONT_GLYPH_MISSING"), None)
        if missing:
            raise PairInputError(
                missing["error_code"], missing["error"] + " 请保留未完成的结果，修正后改用新的空输出目录。",
                missing["field"], missing["next_action"], output_directory=str(out),
            )
        raise ValueError(str(result["errors"]))
    # Reuse only this invocation's preflight on the exact bytes we just read back.
    raw_svg = (out / "figure.svg").read_bytes()
    layout = next(c for c in result["checks"] if c.get("name") == "rendered_layout").copy()
    layout.pop("name")
    if layout.pop("svg_sha256") != sha256(raw_svg).hexdigest():
        raise PairInputError("PAIR_DELIVERY_INCOMPLETE", "导出的 SVG 与核验版本不一致",
                             "output_directory", "review_output")
    svg = raw_svg.decode("utf8")
    checks = audit_pair(svg, doc, out / "content_map.csv", layout=layout)
    ok = result["status"] == "ready_for_review" and all(
        v["status"] == "pass" for v in checks.values()
    )
    content = out / "content_map.csv"
    caption = (pair.caption + "\n").encode("utf8")
    # Capture what we generated before the optional reader conversion runs.
    extras = [dict(name=content.name, role="pair_audit", path=str(content),
                   bytes=content.stat().st_size, sha256=api._sha256_file(content)),
              _audit_artifact(out / "caption.txt", caption)]
    api._atomic_output(out / "caption.txt", caption)
    digests = {item["name"]: item["sha256"] for item in result["artifacts"]}
    report = dict(
        ok=ok,
        status="ready_for_review" if ok else "partial",
        metrics=metrics,
        checks=checks,
        changes=pair.changes,
        semantics=doc["meta"]["pair_semantics"],
        warnings=pair.warnings + pair.changes["warnings"],
        replay=dict(
            **pair.replay_settings,
            inputs=inputs,
            outputs={
                ext: digests["figure." + ext] for ext in ("svg", "pdf", "png")
            },
        ),
        human_review="not_performed",
        output_directory=str(out),
    )
    if worksheets:
        report["worksheets"] = worksheets
    report["warnings"].extend(layout["issues"])
    reader_copy = _reader_copy(api, svg, out, report)
    if reader_copy:
        extras.append(reader_copy)
    if replay is not None:
        matches = replay["replay"] == report["replay"]
        checks["replay"] = dict(status="pass" if matches else "issue")
        if not matches:
            ok = False
            report.update(ok=False, status="partial")
            previous = replay["replay"].get("outputs", {})
            if isinstance(previous, dict):
                changed = [ext for ext, digest in report["replay"]["outputs"].items()
                           if previous.get(ext) != digest]
                checks["replay"]["changed_formats"] = changed
                if changed and "svg" not in changed:
                    checks["replay"]["hint"] = "SVG 一致，请核对两次导出的字体、渲染引擎和分辨率。"
    if previous_doc is not None:
        report["refresh"] = dict(mode="project", changes=pair.changes)
    if "refresh_from" in a:
        record = prior["replay"]
        report["refresh"] = dict(
            previous_outputs=record["outputs"],
            changed_inputs=[
                item["name"]
                for item, previous_item in zip(report["replay"]["inputs"], record["inputs"])
                if item["sha256"] != previous_item["sha256"]
            ],
        )
    risk = report.get("svg_compatibility", {}).get("requires_font_review", False)
    if ok and (draw or a.get("outline_svg", risk)):
        outline = _outline_copy(api, svg, out, report)
        if outline:
            extras.append(outline)
        if draw:
            document = _draw_copy(api, out, report)
            if document:
                extras.append(document)
    if not ok:
        report["error"] = (
            "复现不一致。" if replay is not None and checks["replay"]["status"] == "issue" else ""
        ) + f"请复核 {out/'pair.json'} 及 lineage.json：{checks}"
    files = _commit_pair(api, out, result, report, extras)
    if report["ok"] and report["status"] == "ready_for_review":
        report["delivery_files"] = files
    return report
