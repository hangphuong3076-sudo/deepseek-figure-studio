import io

import numpy as np
from scipy.io import netcdf_file

from ..dataset import make_dataset


def _text(value):
    if isinstance(value, bytes):
        return value.rstrip(b"\x00 ").decode("ascii", "replace").strip()
    if isinstance(value, np.ndarray):
        return _text(b"".join(value.astype("S1").flat))
    return str(value).strip()


def _variable(variables, name):
    value = variables.get(name)
    if value is None:
        raise ValueError("ANDI-CDF 缺少变量：" + name)
    return np.asarray(value[:]).reshape(-1)


def read(raw, file_name):
    if not raw.startswith((b"CDF\x01", b"CDF\x02")):
        raise ValueError("不是 classic NetCDF/ANDI-CDF 文件")
    try:
        with netcdf_file(io.BytesIO(raw), mode="r", mmap=False) as data:
            variables = data.variables
            times = _variable(variables, "scan_acquisition_time").astype(float)
            intensities = _variable(variables, "total_intensity").astype(float)
            if times.size != intensities.size or not times.size:
                raise ValueError("ANDI-CDF 扫描时间与总强度长度不一致")
            valid = np.isfinite(times) & np.isfinite(intensities)
            rows = [[float(t), float(y)] for t, y in zip(times[valid], intensities[valid])]
            instrument = {}
            for source, target in (("instrument_mfr", "vendor"),
                                   ("instrument_model", "model"),
                                   ("instrument_name", "name")):
                value = variables.get(source)
                if value is not None:
                    decoded = _text(np.asarray(value[:]))
                    if decoded:
                        instrument[target] = decoded
            attrs = dict(data._attributes)
    except (OSError, TypeError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("ANDI-CDF"):
            raise
        raise ValueError("ANDI-CDF 文件无效或不受支持") from exc
    seconds = attrs.get("units")
    unit = _text(seconds) or "s"
    acquisition = {}
    if attrs.get("actual_run_time_length") is not None:
        acquisition["run_time"] = {"value": float(attrs["actual_run_time_length"]), "unit": unit}
    return make_dataset(
        "andi_cdf", "gcms", file_name, raw,
        [{"id": "tic", "label": "Total ion chromatogram",
          "columns": [
              {"name": "Scan time (" + unit + ")", "quantity": "time", "unit": unit, "role": "x"},
              {"name": "Total intensity", "quantity": "intensity",
               "unit": "Arbitrary Intensity Units", "role": "y"},
          ], "rows": rows}],
        instrument=instrument, acquisition=acquisition,
        warnings=["TIC 已读取；每个扫描的质谱点数组尚未展开为独立数据块"])
