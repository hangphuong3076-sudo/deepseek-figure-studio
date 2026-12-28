"""Classic ANDI-MS NetCDF; preserve the original TIC axis for compatibility."""
import io
from importlib.util import find_spec

import numpy as np

from ..dataset import make_dataset

if find_spec("scipy") is None:               # report it now, load it when a file needs it
    raise ModuleNotFoundError("No module named 'scipy'", name="scipy")


def _text(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.rstrip(b"\x00 ").decode("ascii", "replace").strip()
    if isinstance(value, np.ndarray):
        return _text(b"".join(value.astype("S1").flat))
    return str(value).strip()


def _variable(variables, name):
    var = variables.get(name)
    if var is None:
        raise ValueError("ANDI-CDF 缺少变量：" + name)
    packed = np.asarray(var[:]).reshape(-1)
    for key in ("_FillValue", "missing_value"):
        if hasattr(var, key) and np.any(np.isin(packed, np.asarray(getattr(var, key)))):
            raise ValueError("ANDI-CDF 变量含缺失值：" + name)
    # Unidata packing convention: scale first, then add offset.
    value = packed.astype(np.float64) * float(getattr(var, "scale_factor", 1.0))
    value += float(getattr(var, "add_offset", 0.0))
    if not np.all(np.isfinite(value)):
        raise ValueError("ANDI-CDF 变量含非有限值：" + name)
    return value


def _metadata(variables, attrs, name):
    value = attrs.get(name)
    if value is None and name in variables:
        value = np.asarray(variables[name][:])
    return _text(value)


def read(raw, file_name):
    if not raw.startswith((b"CDF\x01", b"CDF\x02")):
        raise ValueError("不是 classic NetCDF/ANDI-CDF 文件")
    from scipy.io import netcdf_file
    warnings = []
    try:
        with netcdf_file(io.BytesIO(raw), mode="r", mmap=False) as data:
            variables, attrs = data.variables, data._attributes
            times = _variable(variables, "scan_acquisition_time")
            n = len(times)
            if not n:
                raise ValueError("ANDI-CDF 没有扫描")
            time_unit = _text(getattr(variables["scan_acquisition_time"], "units", attrs.get("units")))
            if not time_unit:
                raise ValueError("ANDI-CDF 缺少时间单位，不能猜测秒或分钟")
            factors = {"s": 1/60, "sec": 1/60, "second": 1/60, "seconds": 1/60,
                       "min": 1.0, "minute": 1.0, "minutes": 1.0,
                       "ms": 1/60000, "millisecond": 1/60000, "milliseconds": 1/60000}
            if time_unit.lower() not in factors:
                raise ValueError("ANDI-CDF 不支持的时间单位：" + time_unit)
            instrument = {}
            for source, target in (("instrument_mfr", "vendor"), ("instrument_model", "model"),
                                   ("instrument_name", "name")):
                if source in variables:
                    instrument[target] = _text(np.asarray(variables[source][:]))
            acquisition = {"time_unit": time_unit, "scan_count": {"value": n, "unit": "scans"}}
            if "actual_run_time_length" in attrs:
                acquisition["run_time"] = {"value": float(attrs["actual_run_time_length"]),
                                           "unit": _text(attrs.get("units")) or time_unit}
            names = ("scan_index", "point_count", "mass_values", "intensity_values")
            present = [name in variables for name in names]
            scans = None
            if any(present) and not all(present):
                raise ValueError("ANDI-CDF 扫描变量不完整：" + "、".join(k for k in names if k not in variables))
            if all(present):
                starts, counts, mz, intensity = [_variable(variables, key) for key in names]
                if (len(starts) != n or len(counts) != n or np.any(starts != np.floor(starts))
                        or np.any(counts != np.floor(counts)) or np.any(counts < 0)
                        or np.any(starts < 0) or len(mz) != len(intensity)
                        or np.any(starts + counts > len(mz))
                        or np.any(starts[1:] < (starts + counts)[:-1])):
                    raise ValueError("ANDI-CDF scan_index / point_count 越界、重叠或长度无效")
                starts, counts = starts.astype(np.int64), counts.astype(np.int64)
                offsets = np.r_[0, np.cumsum(counts)].astype(np.int64)
                if starts[0] != 0 or np.any(starts != offsets[:-1]) or offsets[-1] != len(mz):
                    idx = np.concatenate([np.arange(s, s+c) for s, c in zip(starts, counts)])
                    mz, intensity = mz[idx], intensity[idx]
                    warnings.append("扫描点数组存在未引用间隙，已按 scan_index 选择")
                mass_unit = _text(getattr(variables["mass_values"], "units", ""))
                if mass_unit.lower().replace(" ", "") not in ("m/z", "mz", "th", "thomson"):
                    raise ValueError("ANDI-CDF 无法确认质荷比单位：" + mass_unit)
                polarity_text = _metadata(variables, attrs, "test_ionization_polarity").lower()
                polarity = 1 if "positive" in polarity_text else -1 if "negative" in polarity_text else 0
                exp = _metadata(variables, attrs, "experiment_type").lower()
                centroided = "centroid" in exp
                if not polarity:
                    warnings.append("极性未知，未猜测")
                if not exp or (not centroided and "profile" not in exp and "continuum" not in exp):
                    warnings.append("质心状态未知；centroided=false 表示尚未确认")
                scans = {"rt_min": times * factors[time_unit.lower()], "ms_level": np.ones(n, dtype=np.int8),
                         "polarity": np.full(n, polarity, dtype=np.int8),
                         "centroided": np.full(n, centroided, dtype=bool), "offsets": offsets,
                         "mz": mz, "intensity": intensity}
                if np.any(mz <= 0) or np.any(intensity < 0) or np.any(np.diff(times) < 0):
                    raise ValueError("ANDI-CDF 质量、强度或时间顺序无效")
                ids = np.repeat(np.arange(n), counts)
                summed = np.bincount(ids, weights=intensity, minlength=n)
                bpc = np.zeros(n)
                np.maximum.at(bpc, ids, intensity)
                acquisition.update({"mass_unit": mass_unit,
                                    "centroid_status": "centroid" if centroided else "profile_or_unknown",
                                    "experiment_type": _metadata(variables, attrs, "experiment_type"),
                                    "separation_type": _metadata(variables, attrs, "test_separation_type"),
                                    "scaling": {k: {a: float(getattr(variables[k], a, d))
                                                    for a, d in (("scale_factor", 1), ("add_offset", 0))}
                                                for k in ("scan_acquisition_time", "mass_values", "intensity_values")}})
            else:
                warnings.append("仅有 TIC，无全扫描质谱；无法执行 EIC、BPC 或峰质谱")
            tic = _variable(variables, "total_intensity") if "total_intensity" in variables else None
            tic_variable = variables.get("total_intensity", variables.get("intensity_values"))
            intensity_unit = _text(getattr(tic_variable, "units", "Arbitrary Intensity Units"))
            if tic is None:
                if scans is None:
                    raise ValueError("ANDI-CDF 缺少 total_intensity 与全扫描数据")
                tic = summed
                warnings.append("存储 TIC 缺失，已由扫描强度求和")
            if len(tic) != n or np.any(tic < 0):
                raise ValueError("ANDI-CDF 扫描时间与总强度长度或数值无效")
            columns = [{"name": "Scan time (" + time_unit + ")", "quantity": "time", "unit": time_unit, "role": "x"},
                       {"name": "Total intensity", "quantity": "intensity", "unit": intensity_unit, "role": "y"}]
            blocks = [{"id": "tic", "label": "总离子色谱图", "columns": columns,
                       "rows": np.column_stack((times, tic)).tolist()}]
            if scans is not None:
                scan_unit = _text(getattr(variables["intensity_values"], "units", "Arbitrary Intensity Units"))
                acquisition["intensity_unit"] = scan_unit
                bpc_columns = [columns[0], {**columns[1], "name": "基峰强度", "unit": scan_unit}]
                blocks.append({"id": "bpc", "label": "基峰色谱图", "columns": bpc_columns,
                               "rows": np.column_stack((times, bpc)).tolist()})
                acquisition["tic_max_relative_difference"] = float(np.max(np.abs(summed-tic) / np.maximum(tic, 1)))
                if "no chromatography" in acquisition["separation_type"].lower():
                    warnings.append("文件声明无色谱分离；GC-MS 峰与保留指数分析需确认适用性")
    except (OSError, TypeError, IndexError) as exc:
        raise ValueError("ANDI-CDF 文件无效或不受支持") from exc
    dataset = make_dataset("andi_cdf", "gcms", file_name, raw, blocks,
                           instrument=instrument, acquisition=acquisition, warnings=warnings)
    if scans is not None:
        dataset["ms_scans"] = scans
    dataset["reader_version"] = "2.0.0"
    return dataset
