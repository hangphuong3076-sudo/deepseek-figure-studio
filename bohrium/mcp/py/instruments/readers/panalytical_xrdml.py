from ..archive import parse_xml
from ..dataset import make_dataset


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _child(node, name):
    return next((item for item in node.iter() if _local(item.tag) == name), None)


def read(raw, file_name):
    root = parse_xml(raw)
    if _local(root.tag) != "xrdMeasurements":
        raise ValueError("缺少 PANalytical XRDML 根标识")
    scans = [item for item in root.iter() if _local(item.tag) == "scan"]
    blocks = []
    for index, scan in enumerate(scans):
        positions = [item for item in scan.iter()
                     if _local(item.tag) == "positions" and item.attrib.get("axis") == "2Theta"]
        intensities = _child(scan, "intensities")
        if len(positions) != 1 or intensities is None:
            continue
        start_node = _child(positions[0], "startPosition")
        end_node = _child(positions[0], "endPosition")
        if start_node is None or end_node is None:
            raise ValueError("XRDML 2Theta 轴缺少起止位置")
        values = [float(token) for token in (intensities.text or "").split()]
        if not values:
            raise ValueError("XRDML intensity 数据为空")
        start, end = float(start_node.text), float(end_node.text)
        count_time = _child(scan, "commonCountingTime")
        rows = [[start + (end - start) * i / max(1, len(values) - 1), value]
                for i, value in enumerate(values)]
        blocks.append({
            "id": "scan-%d" % (index + 1),
            "label": "Scan %d" % (index + 1),
            "columns": [
                {"name": "2θ (deg)", "quantity": "two_theta", "unit": "deg", "role": "x"},
                {"name": "Intensity (counts)", "quantity": "intensity", "unit": "counts", "role": "y"},
            ],
            "rows": rows,
        })
    if not blocks:
        raise ValueError("XRDML 没有可绘制的 2Theta 扫描")
    instrument_id = _child(root, "instrumentID")
    acquisition = {}
    counting = _child(scans[0], "commonCountingTime") if scans else None
    if counting is not None and counting.text:
        acquisition["counting_time"] = {"value": float(counting.text), "unit": counting.attrib.get("unit", "s")}
    return make_dataset(
        "panalytical_xrdml", "xrd", file_name, raw, blocks,
        instrument={"vendor": "PANalytical", **({"model": instrument_id.text} if instrument_id is not None and instrument_id.text else {})},
        acquisition=acquisition)
