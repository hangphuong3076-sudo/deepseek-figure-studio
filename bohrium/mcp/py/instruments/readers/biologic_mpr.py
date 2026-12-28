import numpy as np

from ..dataset import make_dataset


_MAGIC = b"BIO-LOGIC MODULAR FILE\x1a                         \x00\x00\x00\x00"
_FLAGS = {1, 2, 3, 21, 31, 65}
_COLUMNS = {
    4: ("time/s", "<f8"), 5: ("control/V/mA", "<f4"),
    6: ("Ewe/V", "<f4"), 7: ("dq/mA.h", "<f8"),
    8: ("I/mA", "<f4"), 13: ("(Q-Qo)/mA.h", "<f8"),
    24: ("cycle number", "<f8"), 32: ("freq/Hz", "<f4"),
    35: ("Phase(Z)/deg", "<f4"), 36: ("|Z|/Ohm", "<f4"),
    37: ("Re(Z)/Ohm", "<f4"), 38: ("-Im(Z)/Ohm", "<f4"),
    39: ("I Range", "<u2"), 69: ("R/Ohm", "<f4"),
    131: ("Ns", "<u2"), 182: ("step time/s", "<f8"),
    467: ("Q charge/discharge/mA.h", "<f8"),
    468: ("half cycle", "<u4"),
}


def _decode_data_module(data, version):
    if len(data) < 6:
        raise ValueError("BioLogic MPR data module is truncated")
    rows = int.from_bytes(data[:4], "little")
    count = data[4]
    if not rows or count < 1 or count > 128:
        raise ValueError("BioLogic MPR record or column count is invalid")
    if version == 0:
        if data[5]:
            if 5 + count > len(data):
                raise ValueError("BioLogic MPR column IDs are truncated")
            ids, offset = list(data[5:5 + count]), 100
        else:
            if 6 + count * 2 > len(data):
                raise ValueError("BioLogic MPR column IDs are truncated")
            ids, offset = list(data[6:6 + count * 2:2]), 1007
    elif version in (2, 3):
        width = count * 2
        if 5 + width > len(data):
            raise ValueError("BioLogic MPR column IDs are truncated")
        ids = list(np.frombuffer(data, dtype="<u2", count=count, offset=5))
        offset = 406 if version == 3 else 405
    else:
        raise ValueError("BioLogic MPR data module version is unsupported")
    fields = []
    labels = []
    seen_flags = False
    for column_id in ids:
        if column_id in _FLAGS:
            if seen_flags:
                continue
            seen_flags = True
            label, dtype = "flags", "u1"
        elif column_id in _COLUMNS:
            label, dtype = _COLUMNS[column_id]
        else:
            raise ValueError("BioLogic MPR column ID is unsupported: %d" % column_id)
        fields.append(("c%d" % len(fields), dtype))
        labels.append(label)
    dtype = np.dtype(fields)
    if offset > len(data) or len(data) - offset != rows * dtype.itemsize:
        raise ValueError("BioLogic MPR record count or width does not match")
    return np.frombuffer(data, dtype=dtype, count=rows, offset=offset), labels


def read(raw, file_name):
    if not raw.startswith(_MAGIC):
        raise ValueError("缺少 BioLogic MPR 文件标识")
    offset = len(_MAGIC)
    data_payload = None
    data_version = None
    module_count = 0
    while offset < len(raw):
        if raw[offset:offset + 6] != b"MODULE" or offset + 57 > len(raw):
            raise ValueError("BioLogic MPR 模块头无效或已截断")
        offset += 6
        header = raw[offset:offset + 51]
        header_size = 51
        if header[35:39] == b"\xff\xff\xff\xff":
            header_size = 59
            if offset + header_size > len(raw):
                raise ValueError("BioLogic MPR 扩展模块头已截断")
            header = raw[offset:offset + header_size]
            size = int.from_bytes(header[39:43], "little")
            version = int.from_bytes(header[43:47], "little")
        else:
            size = int.from_bytes(header[35:39], "little")
            version = int.from_bytes(header[39:43], "little")
        offset += header_size
        end = offset + size
        if size < 0 or end > len(raw):
            raise ValueError("BioLogic MPR 模块负载已截断")
        if header[:10].decode("ascii", "replace").strip() == "VMP data":
            data_payload, data_version = raw[offset:end], version
        offset = end
        module_count += 1
        if module_count > 4096:
            raise ValueError("BioLogic MPR 模块数超过安全上限")
    if data_payload is None:
        raise ValueError("BioLogic MPR 缺少 VMP data 模块")
    records, labels = _decode_data_module(data_payload, data_version)
    columns = []
    for label in labels:
        if "/" in label:
            name, unit = label.split("/", 1)
        else:
            name, unit = label, "1"
        lower = name.lower()
        quantity = ("time" if lower == "time" else
                    "frequency" if lower == "freq" else
                    "potential" if "ewe" in lower else
                    "current" if lower == "i" else
                    "impedance" if any(token in lower for token in ("z", "ohm")) else
                    "charge" if "q" in lower else lower.replace(" ", "_"))
        role = "x" if lower in ("time", "freq") else (
            "aux" if lower in ("flags", "ns", "i range", "cycle number", "half cycle") else "y")
        columns.append({"name": name + (" (" + unit + ")" if unit != "1" else ""),
                        "quantity": quantity, "unit": unit, "role": role})
    x_columns = [column for column in columns if column["role"] == "x"]
    if len(x_columns) != 1:
        raise ValueError("BioLogic MPR 必须恰有一个已支持的时间或频率轴")
    rows = [[records["c%d" % index][row].item()
             for index in range(len(labels))]
            for row in range(records.shape[0])]
    if any(not np.isfinite(value) for row in rows for value in row
           if isinstance(value, (int, float, np.number))):
        raise ValueError("BioLogic MPR 数据包含非有限数值")
    labels_lower = set(label.lower() for label in labels)
    technique = ("eis" if "freq/hz" in labels_lower and any("z" in label.lower() for label in labels)
                 else "battery_cycle" if "half cycle" in labels_lower else "other")
    return make_dataset(
        "biologic_mpr", technique, file_name, raw,
        [{"id": "measurement", "label": "BioLogic measurement",
          "columns": columns, "rows": rows}],
        instrument={"vendor": "BioLogic"})
