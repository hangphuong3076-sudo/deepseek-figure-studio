import math
import posixpath

from ..archive import open_safe_zip, parse_xml
from ..dataset import make_dataset


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _find(node, name):
    return next((child for child in node.iter() if _local(child.tag) == name), None)


def _text(node, name):
    child = _find(node, name)
    return (child.text or "").strip() if child is not None else ""


def _unit(value):
    return {"Degree": "deg", "��": "deg", "Counts": "counts",
            "Second": "s", "Seconds": "s"}.get(value, value or "1")


def _safe_member(reference):
    if not reference or "\\" in reference or ":" in reference or reference.startswith("/"):
        raise ValueError("BRML RawData 路径不安全")
    normalized = posixpath.normpath(reference)
    if normalized != reference or normalized.startswith("../"):
        raise ValueError("BRML RawData 路径不安全")
    return reference


def _route_columns(route):
    views = _find(route, "DataViews")
    if views is None:
        raise ValueError("BRML DataRoute 缺少 DataViews")
    columns = []
    cursor = 0
    for view in list(views):
        kind = next((value.rsplit(":", 1)[-1] for key, value in view.attrib.items()
                     if _local(key) == "type"), "")
        start = int(view.attrib.get("Start", "-1"))
        length = int(view.attrib.get("Length", "0"))
        if start != cursor or length < 1:
            raise ValueError("BRML DataViews 列范围无效")
        if kind == "FixedRawDataView":
            columns.append({"name": view.attrib.get("LogicName", "fixed"),
                            "unit": _unit(view.attrib.get("Unit")), "role": "aux"})
        elif kind == "VaryingRawDataView":
            varying = _find(view, "Varying")
            fields = [child for child in varying.iter() if _local(child.tag) == "FieldDefinitions"] \
                if varying is not None else []
            if len(fields) != length:
                raise ValueError("BRML 多维 Varying 数据不受支持")
            for field in fields:
                name = field.attrib.get("FieldName") or field.attrib.get("AxisId")
                restriction = _find(field, "Restriction")
                unit = _unit(restriction.attrib.get("Unit") if restriction is not None else "")
                role = "x" if name and name.lower() in ("twotheta", "2theta") else "aux"
                columns.append({"name": name or "axis", "unit": unit, "role": role})
        elif kind == "RecordedRawDataView":
            recording = _find(view, "Recording")
            if recording is None or length != 1:
                raise ValueError("BRML RecordedRawDataView 无效")
            unit = _find(recording, "Unit")
            columns.append({"name": recording.attrib.get("LogicName", "intensity"),
                            "unit": _unit(unit.attrib.get("Base") if unit is not None else ""),
                            "role": "y"})
        else:
            raise ValueError("不支持的 BRML DataView：" + kind)
        cursor += length
    if not columns or not any(col["role"] == "x" for col in columns) \
            or not any(col["role"] == "y" for col in columns):
        raise ValueError("BRML 数据缺少 2Theta 或强度列")
    for index, column in enumerate(columns):
        column["index"] = index
    return columns


def _route_block(route, block_id, label):
    columns = _route_columns(route)
    rows = []
    for datum in (item for item in route.iter() if _local(item.tag) == "Datum"):
        values = [float(token) for token in (datum.text or "").strip().split(",")]
        if len(values) != len(columns) or not all(math.isfinite(value) for value in values):
            raise ValueError("BRML Datum 宽度或数值无效")
        rows.append(values)
    if not rows:
        raise ValueError("BRML DataRoute 没有 Datum 数据")
    return {
        "id": block_id, "label": label,
        "columns": [{
            "name": (("2θ" if col["name"].lower() in ("twotheta", "2theta") else col["name"])
                     + (" (" + col["unit"] + ")" if col["unit"] != "1" else "")),
            "quantity": "two_theta" if col["role"] == "x" else
                        "intensity" if col["role"] == "y" else col["name"].lower(),
            "unit": col["unit"], "role": col["role"],
        } for col in columns],
        "rows": rows,
    }


def read(raw, file_name):
    if not raw.startswith(b"PK\x03\x04"):
        raise ValueError("缺少 BRML ZIP 容器标识")
    blocks = []
    instrument = {}
    acquisition = {}
    with open_safe_zip(raw) as archive:
        names = {info.filename for info in archive.infolist()}
        containers = sorted(name for name in names if name.endswith("/DataContainer.xml"))
        if not containers:
            raise ValueError("BRML 中没有 DataContainer.xml")
        for container_name in containers:
            container = parse_xml(archive.read(container_name))
            sample = next((item.attrib.get("SampleName") for item in container.iter()
                           if _local(item.tag) == "MeasurementInfo"), None)
            references = _find(container, "RawDataReferenceList")
            raw_names = [_safe_member((item.text or "").strip())
                         for item in references.iter() if _local(item.tag) == "string"] \
                if references is not None else []
            if not raw_names:
                raise ValueError("BRML DataContainer 未引用 RawData")
            for raw_name in raw_names:
                if raw_name not in names:
                    raise ValueError("BRML 引用的 RawData 不存在")
                raw_root = parse_xml(archive.read(raw_name))
                for route_index, route in enumerate(
                        item for item in raw_root.iter() if _local(item.tag) == "DataRoute"):
                    label = sample or "XRD scan"
                    blocks.append(_route_block(
                        route, "scan-%d" % (len(blocks) + 1), label))
                scan_info = _find(raw_root, "ScanInformation")
                if scan_info is not None:
                    time_value = _text(scan_info, "TimePerStepEffective") or _text(scan_info, "TimePerStep")
                    if time_value:
                        try:
                            acquisition["time_per_step"] = {"value": float(time_value), "unit": "s"}
                        except ValueError:
                            pass
    if not blocks:
        raise ValueError("BRML 文件没有可绘制的扫描")
    return make_dataset("bruker_brml", "xrd", file_name, raw, blocks,
                        instrument=instrument, acquisition=acquisition)
