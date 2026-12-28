"""Mascot generic peak lists; precursor charge is not fragment charge."""
import re
import numpy as np

from .common import decode_text
from ._hrms import dataset, localized_errors

FORMAT_ID = "mgf"
TECHNIQUE = "ms"


def detect_candidate(name, head_bytes, suffix, lower):
    if re.search(r"(?m)^\s*begin ions\s*$", lower):
        return TECHNIQUE, .99, ["MGF BEGIN IONS 标识"]
    return None


@localized_errors("MGF")
def read(raw, file_name):
    records, metadata, warnings, global_params = [], [], [], {}
    params, pairs = None, []
    for line in decode_text(raw).splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";", "!", "/")):
            continue
        if line.upper() == "BEGIN IONS":
            if params is not None:
                raise ValueError("MGF BEGIN IONS 嵌套")
            params, pairs = dict(global_params), []
        elif line.upper() == "END IONS":
            if params is None or not pairs:
                raise ValueError("MGF END IONS 缺少扫描或峰")
            array = np.asarray(pairs)
            charges = re.findall(r"(\d+)([+-])", params.get("CHARGE", ""))
            signs = {1 if sign == "+" else -1 for _, sign in charges}
            rt = params.get("RTINSECONDS")
            if rt is None:
                warnings.append("MGF 缺少 RTINSECONDS，以 0 min 占位；不可据此做 RT 窗口定量")
            elif not re.fullmatch(r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", rt):
                raise ValueError("MGF RTINSECONDS 仅支持单个时间，不将范围猜作单次扫描")
            precursors = params.get("PEPMASS", "").split()
            records.append({"mz": array[:, 0], "intensity": array[:, 1], "centroided": True,
                            "rt": float(rt or 0) / 60, "level": 2,
                            "polarity": signs.pop() if len(signs) == 1 else 0,
                            "precursor": float(precursors[0]) if precursors else np.nan})
            metadata.append({"title": params.get("TITLE", ""), "charge": params.get("CHARGE"),
                             "pepmass": params.get("PEPMASS"), "rtinseconds": rt})
            params = None
        elif "=" in line:
            key, value = line.split("=", 1)
            target = global_params if params is None else params
            if key.upper() == "PEPMASS" and key.upper() in target:
                raise ValueError("MGF 多前体 PEPMASS 暂不支持；请拆分扫描")
            target[key.upper()] = value.strip()
        elif params is not None:
            fields = line.split()
            if len(fields) not in (2, 3):
                raise ValueError("MGF 峰行必须为 m/z、强度及可选碎片电荷")
            pairs.append([float(fields[0]), float(fields[1])])
        else:
            raise ValueError("MGF 扫描外存在无法识别的行")
    if params is not None:
        raise ValueError("MGF 扫描缺少 END IONS")
    return dataset(FORMAT_ID, raw, file_name, records, warnings, metadata)
