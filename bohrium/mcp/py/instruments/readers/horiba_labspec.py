import math

from ..dataset import make_dataset


def _number(value):
    try:
        result = float(value.replace(",", "."))
    except (AttributeError, ValueError) as exc:
        raise ValueError("HORIBA LabSpec 文件包含无效数字") from exc
    if not math.isfinite(result):
        raise ValueError("HORIBA LabSpec 文件包含非有限数值")
    return result


def read(raw, file_name):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("HORIBA LabSpec 文本必须使用 UTF-8 编码") from exc
    lines = text.splitlines()
    if not lines or not lines[0].startswith("\t\t"):
        raise ValueError("HORIBA LabSpec 映射文本缺少两列空表头")
    header = lines[0].split("\t")
    if len(header) < 4 or header[:2] != ["", ""]:
        raise ValueError("HORIBA LabSpec Raman Shift 轴无效")
    axis = [_number(value) for value in header[2:]]
    if len(axis) > 100000:
        raise ValueError("HORIBA LabSpec 光谱点超过安全上限")
    blocks = []
    for line in lines[1:]:
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) != len(header):
            raise ValueError("HORIBA LabSpec 映射数据列数不匹配")
        x_coord, y_coord = _number(fields[0]), _number(fields[1])
        intensities = [_number(value) for value in fields[2:]]
        if len(blocks) * len(axis) + len(axis) > 2000000:
            raise ValueError("HORIBA LabSpec 映射数据超过安全上限")
        rows = [[shift, intensity, x_coord, y_coord]
                for shift, intensity in zip(axis, intensities)]
        blocks.append({
            "id": "spectrum-%d" % (len(blocks) + 1),
            "label": "Spectrum %d (x=%s, y=%s)" %
                     (len(blocks) + 1, fields[0], fields[1]),
            "columns": [
                {"name": "Raman Shift (cm^-1)", "quantity": "raman_shift",
                 "unit": "cm^-1", "role": "x"},
                {"name": "Intensity", "quantity": "intensity", "unit": "", "role": "y"},
                {"name": "X Coordinate", "quantity": "x_coordinate", "unit": "", "role": "aux"},
                {"name": "Y Coordinate", "quantity": "y_coordinate", "unit": "", "role": "aux"},
            ],
            "rows": rows,
        })
    if not blocks:
        raise ValueError("HORIBA LabSpec 文件没有映射光谱")
    return make_dataset(
        "horiba_labspec", "raman", file_name, raw, blocks,
        warnings=["坐标与强度单位未在此文本样本中标注；Raman shift 使用 LabSpec 导出约定 cm^-1"])
