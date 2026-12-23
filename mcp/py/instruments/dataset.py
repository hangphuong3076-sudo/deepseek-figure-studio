import hashlib
from pathlib import PureWindowsPath

from .techniques import TECHNIQUES as TECHNIQUE_INFO
from figure_input import FigureInputError


INSTRUMENT_DATASET_SCHEMA = "instrument-dataset/1"
TECHNIQUES = frozenset((
    "xps", "raman", "xrd", "ftir", "bet", "uvvis", "eds", "cv", "eis",
    "gcd", "battery_cycle", "tga", "dsc", "gcms", "ms", "online_ms",
    "amperometric", "lsv", "voltammetry", "other",
))


class ScanInputError(FigureInputError):
    """A scan cannot be reconstructed by interpolating gaps or guessing channels."""

    def __init__(self, code, line, message, **details):
        columns = code == "SCAN_COLUMNS"
        super().__init__(
            code, code + "：" + message,
            "columns" if columns else "rows",
            "confirm_scan_channels" if columns else "check_original_export",
            line=line, **details,
        )


def make_dataset(format_id, technique, name, raw, blocks, instrument=None,
                 acquisition=None, warnings=None):
    if technique not in TECHNIQUES:
        raise ValueError("不支持的仪器技术类型：%s" % technique)
    file_name = str(name or "instrument.dat").replace("/", "\\")
    file_name = PureWindowsPath(file_name).name or "instrument.dat"
    clean_blocks = []
    for block in blocks:
        columns = []
        for column in block.get("columns", []):
            role = column.get("role")
            if role not in ("x", "y", "aux"):
                raise ValueError("仪器列 role 必须是 x、y 或 aux")
            columns.append({
                "name": str(column["name"]),
                "quantity": str(column["quantity"]),
                "unit": str(column.get("unit") or ""),
                "role": role,
            })
        rows = block.get("rows", [])
        if any(not isinstance(row, (list, tuple)) or len(row) != len(columns)
               for row in rows):
            raise ValueError("仪器数据列数与行长度不一致")
        clean_blocks.append({
            "id": str(block["id"]),
            "label": str(block.get("label") or block["id"]),
            "columns": columns,
            "rows": [list(row) for row in rows],
        })
        if block.get("time") is not None:
            clean_blocks[-1]["time"] = block["time"]
        if block.get("acquisition") is not None:
            clean_blocks[-1]["acquisition"] = dict(block["acquisition"])
    if not clean_blocks:
        raise ValueError("仪器文件没有可绘制的数据块")
    return {
        "schema": INSTRUMENT_DATASET_SCHEMA,
        "format_id": format_id,
        "reader_version": "1.0.0",
        "technique": technique,
        "source": {
            "file_name": file_name,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "size": len(raw),
        },
        "instrument": dict(instrument or {}),
        "acquisition": dict(acquisition or {}),
        "blocks": clean_blocks,
        "warnings": list(warnings or []),
    }


def _scan_order(dataset, blocks):
    """Preserve repeated potentials and acquisition direction within each block."""
    if dataset["technique"] not in ("cv", "lsv", "voltammetry"):
        return {}
    for block in blocks:
        roles = {(column["role"], column["quantity"]) for column in block["columns"]}
        if ("y", "current") not in roles or not roles.intersection(
                {("x", "potential"), ("x", "potential_applied")}):
            return {}
    return {"line_order": "input"}


def summarize(dataset):
    result = {
        "schema": dataset["schema"],
        "format_id": dataset["format_id"],
        "reader_version": dataset["reader_version"],
        "technique": dataset["technique"],
        "technique_info": TECHNIQUE_INFO[dataset["technique"]],
        "source": dataset["source"],
        "instrument": dataset["instrument"],
        "acquisition": dataset["acquisition"],
        "blocks": [
            {"id": block["id"], "label": block["label"],
             "row_count": len(block["rows"]), "columns": block["columns"]}
            for block in dataset["blocks"]
        ],
        "warnings": dataset["warnings"],
    }
    if _scan_order(dataset, dataset["blocks"]):
        result["line_order"] = "input"
        axes = {c["role"]: c for c in dataset["blocks"][0]["columns"] if c["role"] in ("x", "y")}
        units = [(" (" + axes[key]["unit"] + ")") if axes[key]["unit"] else "" for key in ("x", "y")]
        # Reflect actual source units. Do not imply conversion to volts or amperes.
        result["technique_info"] = {
            **result["technique_info"], "default_x": axes["x"]["quantity"],
            "labels": {"zh": ["电位" + units[0], "电流" + units[1]],
                       "en": ["Potential" + units[0], "Current" + units[1]]},
        }
    if "ms_store" in dataset:
        result["ms_store"] = dataset["ms_store"]
    return result


def _as_table(columns, rows, source_info, *, grouped=False, wide=False):
    """Carry declared column roles through the inline table boundary."""
    if source_info.get("line_order") == "input":
        x = [c["name"] for c in columns if c["role"] == "x"]
        y = [c["name"] for c in columns if c["role"] == "y"]
        if len(x) == 1 and y and (len(y) == 1 or wide):
            mapping = {"x": x[0], "y": y[0]}
            if grouped:
                mapping["group"] = "Block"
            if wide:
                mapping["ys"] = y
            source_info["scan_mapping"] = mapping
        source_info["column_units"] = {c["name"]: c["unit"] for c in columns if c["unit"]}
    return {"columns": [col["name"] for col in columns], "rows": rows, "source_info": source_info}


def to_table(dataset, block_ids=None, layout="long"):
    if layout not in ("long", "wide"):
        raise ValueError("layout 必须是 long 或 wide")
    blocks = dataset["blocks"]
    if block_ids is not None:
        wanted = set(block_ids)
        blocks = [block for block in blocks if block["id"] in wanted]
        found = {block["id"] for block in blocks}
        missing = wanted - found
        if missing:
            raise ValueError("找不到数据块：%s" % "、".join(sorted(missing)))
    if not blocks:
        raise ValueError("没有选择任何数据块")
    source_info = {
        **dataset["source"],
        **_scan_order(dataset, blocks),
        "format_id": dataset["format_id"],
        "technique": dataset["technique"],
        "instrument": dataset["instrument"],
        "acquisition": dataset["acquisition"],
        "warnings": dataset["warnings"],
    }
    if layout == "wide" and len(blocks) > 1:
        x_columns = [[(index, col) for index, col in enumerate(b["columns"])
                      if col["role"] == "x"] for b in blocks]
        y_columns = [[(index, col) for index, col in enumerate(b["columns"])
                      if col["role"] == "y"] for b in blocks]
        if any(len(cols) != 1 for cols in x_columns) or any(len(cols) != 1 for cols in y_columns):
            raise ValueError("wide 布局要求每个数据块恰有一个 x 列和一个 y 列")
        x_idx = x_columns[0][0][0]
        x_meta = dict(x_columns[0][0][1])
        if any(b["columns"][x_columns[i][0][0]] != x_meta
               or len(b["rows"]) != len(blocks[0]["rows"])
               or [row[x_columns[i][0][0]] for row in b["rows"]]
               != [row[x_idx] for row in blocks[0]["rows"]]
               for i, b in enumerate(blocks)):
            raise ValueError("wide 布局要求所有数据块的 x 轴值完全一致")
        columns = [x_meta]
        for block, indices in zip(blocks, y_columns):
            y_meta = dict(indices[0][1])
            y_meta["name"] = "%s — %s" % (block["label"], y_meta["name"])
            columns.append(y_meta)
        rows = []
        for row_index, base_row in enumerate(blocks[0]["rows"]):
            rows.append([base_row[x_idx]] + [
                block["rows"][row_index][indices[0][0]]
                for block, indices in zip(blocks, y_columns)
            ])
        return _as_table(columns, rows, source_info, wide=True)

    if len(blocks) == 1:
        return _as_table(blocks[0]["columns"], blocks[0]["rows"], source_info)

    columns_by_name = {}
    for block in blocks:
        for column in block["columns"]:
            previous = columns_by_name.get(column["name"])
            if previous is not None and previous != column:
                raise ValueError("长表中同名列的 quantity/unit/role 不一致：%s" % column["name"])
            columns_by_name.setdefault(column["name"], column)
    ordered = list(columns_by_name.values())
    block_column = {"name": "Block", "quantity": "block", "unit": "", "role": "aux"}
    rows = []
    for block in blocks:
        indices = {column["name"]: index for index, column in enumerate(block["columns"])}
        for row in block["rows"]:
            rows.append([block["label"]] + [
                row[indices[column["name"]]] if column["name"] in indices else None
                for column in ordered
            ])
    return _as_table([block_column] + ordered, rows, source_info, grouped=True)
