import numpy as np

from ..archive import open_safe_zip, parse_xml
from ..dataset import make_dataset


def read(raw, file_name):
    with open_safe_zip(raw) as archive:
        names = {info.filename for info in archive.infolist()}
        required = {"data.ndc", "VersionInfo.xml", "TestInfo.xml"}
        if not required.issubset(names):
            raise ValueError("NDAX 缺少 data.ndc / VersionInfo.xml / TestInfo.xml")
        version_info = parse_xml(archive.read("VersionInfo.xml"))
        test_info = parse_xml(archive.read("TestInfo.xml"))
        payload = archive.read("data.ndc")
    if len(payload) < 8192 or len(payload) % 4096:
        raise ValueError("NDAX NDC 页长度无效")
    version = payload[2]
    if payload[0] != 1 or version not in (11, 14):
        raise ValueError("NDAX NDC 类型或版本不受支持")
    pages = []
    for offset in range(4096, len(payload), 4096):
        page = np.frombuffer(payload, dtype="<f4", count=990, offset=offset + 132)
        if page.size != 990:
            raise ValueError("NDAX NDC 测量页已截断")
        pages.append(page.reshape(-1, 2))
    values = np.concatenate(pages)
    indexes = np.arange(1, len(values) + 1, dtype=np.int64)
    valid = np.any(values != 0, axis=1)
    values = values[valid].astype(float)
    indexes = indexes[valid]
    if not values.size or not np.isfinite(values).all():
        raise ValueError("NDAX NDC 无有效有限测量值")
    if version == 11:
        values[:, 0] *= 1e-4
        warning = "NDC v11 电压按格式版本因子 1e-4 转为 V；电流按 mA 保留"
    else:
        values[:, 1] *= 1000
        warning = "NDC v14 电流按格式版本因子 1000 转为 mA；电压按 V 保留"
    return make_dataset(
        "neware_ndax", "battery_cycle", file_name, raw,
        [{"id": "measurement", "label": "Neware NDC measurement",
          "columns": [
              {"name": "Record Index", "quantity": "record_index", "unit": "1", "role": "x"},
              {"name": "Voltage (V)", "quantity": "voltage", "unit": "V", "role": "y"},
              {"name": "Current (mA)", "quantity": "current", "unit": "mA", "role": "y"},
          ],
          "rows": [[int(index), float(voltage), float(current)]
                   for index, (voltage, current) in zip(indexes, values)]}],
        warnings=[warning, "NDAX TestInfo/VersionInfo XML 已安全解析；未解析为独立参数表"])
