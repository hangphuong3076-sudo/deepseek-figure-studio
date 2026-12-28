import struct
import tempfile
from pathlib import Path

import numpy as np
from renishawWiRE import WDFReader

from ..dataset import make_dataset


MAX_SPECTRA = 10000
MAX_VALUES = 2000000
_X_AXES = {  # renishawWiRE UnitType name -> (quantity, label, unit)
    "RamanShift": ("raman_shift", "Raman Shift", "cm^-1"),
    "Wavenumber": ("wavelength", "Wavelength", "nm"),  # WiRE code 2 is a wavelength in nm
    "Nanometre": ("wavelength", "Wavelength", "nm"),
    "ElectronVolt": ("energy", "Energy", "eV"),
    "Micron": ("wavelength", "Wavelength", "µm"),
    "Pixels": ("pixel", "Pixel", "px"),
}
_Y_UNITS = {"Counts": "counts", "Electrons": "electrons", "Arbitrary": "",
            "Intensity": "", "RelativeIntensity": ""}
_SPATIAL = {"Spatial_X": "X", "Spatial_Y": "Y", "Spatial_Z": "Z"}
_LENGTH_UNITS = {"Micron": "µm", "Millimetres": "mm", "Metres": "m", "Nanometre": "nm"}


def read(raw, file_name):
    if not raw.startswith(b"WDF1"):
        raise ValueError("缺少 WDF1 文件标识")
    blocks = _scan_blocks(raw)
    if len(raw) >= 0x3C + 20:  # header: point_per_spectrum int32, capacity int64, count int64
        points, _, count = struct.unpack_from("<iqq", raw, 0x3C)
        _check_size(count, points)  # before the library loads every spectrum
    try:
        with tempfile.TemporaryDirectory(prefix="figure-wdf-") as folder:
            path = Path(folder) / "upload.wdf"
            path.write_bytes(raw)
            return _read_path(path, raw, file_name, blocks)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Renishaw WDF 文件无效或不受支持") from exc


def _check_size(count, points):
    total = count * points
    if count > MAX_SPECTRA or total > MAX_VALUES:
        raise ValueError(
            "WDF 含 %d 条光谱 × %d 点 = %d 个数值，超过单次导入上限（%d 条光谱或 %d 个数值）；"
            "请在 WiRE 中导出子区域或平均光谱后再导入" % (count, points, total, MAX_SPECTRA, MAX_VALUES))


def _scan_blocks(raw):
    """Independent WDF1 block walk: name -> list of (offset, size)."""
    blocks, pos = {}, 0
    while pos + 16 <= len(raw):
        name = raw[pos:pos + 4].decode("latin-1")
        size = struct.unpack_from("<q", raw, pos + 8)[0]
        if size < 16 or pos + size > len(raw):
            break
        blocks.setdefault(name, []).append((pos, size))
        pos += size
    if "DATA" not in blocks or "XLST" not in blocks:
        raise ValueError("WDF 缺少 DATA 或 XLST 数据块")
    return blocks


def _name(value):
    return getattr(value, "name", "") or ""


def _read_path(path, raw, file_name, raw_blocks):
    reader = WDFReader(str(path))
    try:
        return _build(reader, raw, file_name, raw_blocks)
    finally:
        reader.close()


def _build(reader, raw, file_name, raw_blocks):
    count = int(reader.count or 0)
    points = int(reader.point_per_spectrum or 0)
    if count <= 0 or points <= 0:
        raise ValueError("WDF 头中的光谱条数或每条点数为 0")
    total = count * points
    _check_size(count, points)
    data_floats = (raw_blocks["DATA"][0][1] - 16) // 4
    flat = np.asarray(reader.spectra, dtype=float).reshape(-1)
    if flat.size != total or data_floats < total:
        raise ValueError("WDF DATA 块含 %d 个数值，与 %d 条光谱 × %d 点不一致"
                         % (min(flat.size, data_floats), count, points))
    # renishawWiRE reshapes completed maps to (rows, cols, points) assuming x-fastest
    # order; DATA is stored spectrum by spectrum in acquisition (ORGN) order.
    spectra = flat.reshape(count, points)
    x = np.asarray(reader.xdata, dtype=float).reshape(-1)
    xlist_length = int(reader.xlist_length or 0)
    if x.size != points or xlist_length != points:
        raise ValueError(
            "WDF XLST 光谱轴长度 %d（文件头记录 %d）与每条光谱点数 %d 不一致，"
            "无法一一对应光谱轴；为避免截断数据已停止导入" % (x.size, xlist_length, points))
    if not np.isfinite(x).all() or not np.isfinite(spectra).all():
        raise ValueError("WDF 光谱轴或强度包含非有限数值")

    warnings = []
    x_unit_name = _name(reader.xlist_unit)
    x_quantity, x_label, x_unit = _X_AXES.get(x_unit_name, ("spectral_axis", "Spectral Axis", ""))
    if x_unit_name not in _X_AXES:
        warnings.append("XLST 光谱轴单位为 %s，未标注为 Raman 位移或波长" % (x_unit_name or "未知"))
    y_unit_name = _name(reader.spectral_unit)
    y_unit = _Y_UNITS.get(y_unit_name, "")
    if y_unit_name == "CountsPerSecond":
        y_unit = "counts/s"
    elif y_unit_name not in _Y_UNITS:
        warnings.append("WDF 头中的强度单位字段为 %s（不是强度单位），强度列单位留空；数值按 DATA 块原样读取"
                        % (y_unit_name or "未知"))
    measurement = _name(reader.measurement_type)
    scan = _name(reader.scan_type)
    if measurement in ("", "Unspecified"):
        warnings.append("WDF 测量类型未指定（Unspecified）")
    if reader.capacity is not None and count < int(reader.capacity):
        warnings.append("测量未完成：仅 %d / %d 条光谱有数据" % (count, int(reader.capacity)))
    zero = [index + 1 for index, values in enumerate(spectra) if not values.any()]
    if zero:
        warnings.append("%d 条光谱在文件中全部为 0（第 %s 条），已原样保留"
                        % (len(zero), "、".join(map(str, zero[:10])) + ("…" if len(zero) > 10 else "")))
    if points >= 10 and np.ptp(x) > 0:
        linear = [index + 1 for index, values in enumerate(spectra[:50])
                  if np.ptp(values) > 0 and abs(np.corrcoef(x, values)[0, 1]) > 0.99999]
        if linear and len(linear) == min(count, 50):
            warnings.append("光谱强度与光谱轴呈严格线性关系，可能不是实测 Raman 强度；数值按 DATA 块原样读取")

    coords, times = [], None
    for header in getattr(reader, "origin_list_header", None) or []:
        kind = _name(header[1])
        values = np.asarray(header[4], dtype=float).reshape(-1)
        if values.size != count or not np.isfinite(values).all():
            continue
        if kind in _SPATIAL:
            coords.append((_SPATIAL[kind], _LENGTH_UNITS.get(_name(header[2]), str(header[2])), values))
        elif kind == "Time":
            times = values

    grid = _grid(reader, coords, count, warnings)
    columns = [
        {"name": x_label + (" (" + x_unit + ")" if x_unit else ""),
         "quantity": x_quantity, "unit": x_unit, "role": "x"},
        {"name": "Intensity" + (" (" + y_unit + ")" if y_unit else ""),
         "quantity": "intensity", "unit": y_unit, "role": "y"},
    ]
    for axis, unit, _ in coords:
        columns.append({"name": axis + " Coordinate" + (" (" + unit + ")" if unit else ""),
                        "quantity": axis.lower() + "_coordinate", "unit": unit, "role": "aux"})
    title = str(getattr(reader, "title", "") or "")
    blocks, metadata = [], []
    x_list = x.tolist()
    for index, values in enumerate(spectra):
        coord_values = [float(item[2][index]) for item in coords]
        if count == 1:
            label = title or "Spectrum 1"
        else:
            label = "Spectrum %d" % (index + 1)
            if coords:
                label += " (" + ", ".join("%s=%.6g" % (axis, value) for (axis, _, _), value
                                          in zip(coords, coord_values)) + " " + coords[0][1] + ")"
        blocks.append({"id": "spectrum-%d" % (index + 1), "label": label, "columns": columns,
                       "rows": [[axis, signal, *coord_values]
                                for axis, signal in zip(x_list, values.tolist())]})
        meta = {"index": index + 1,
                "coordinates": {axis.lower(): {"value": value, "unit": unit}
                                for (axis, unit, _), value in zip(coords, coord_values)}}
        if times is not None:
            meta["time"] = {"value": float(times[index]), "unit": "s"}
        if grid is not None:
            meta["map_index"] = {"row": int(grid[1][index]), "column": int(grid[0][index])}
        metadata.append(meta)

    app = str(getattr(reader, "application_name", "") or "")
    version = [item for item in (getattr(reader, "application_version", None) or []) if item is not None]
    instrument = {"software": app + (" " + ".".join(map(str, version)) if version else "")} \
        if app else {}
    acquisition = {"measurement_type": measurement or "Unspecified",
                   "scan_type": scan or "Unspecified",
                   "spectrum_count": count, "points_per_spectrum": points}
    if title:
        acquisition["title"] = title
    laser = getattr(reader, "laser_length", None)
    if laser is not None and np.isfinite(laser):
        acquisition["laser_wavelength"] = {"value": float(laser), "unit": "nm"}
    accumulations = getattr(reader, "accumulation_count", None)
    if accumulations is not None:
        acquisition["accumulation_count"] = {"value": int(accumulations), "unit": "1"}
    if hasattr(reader, "map_info") and hasattr(reader, "map_shape"):
        info = reader.map_info
        acquisition["map"] = {
            "columns": int(reader.map_shape[0]), "rows": int(reader.map_shape[1]),
            "x_start": float(info["x_start"]), "y_start": float(info["y_start"]),
            "x_step": float(info["x_pad"]), "y_step": float(info["y_pad"]),
            "unit": _LENGTH_UNITS.get(_name(info.get("x_unit")), str(info.get("x_unit") or "")),
        }
        if grid is not None:
            acquisition["map"]["fast_axis"] = grid[2]
    dataset = make_dataset("renishaw_wdf", "raman", file_name, raw, blocks,
                           instrument=instrument, acquisition=acquisition, warnings=warnings)
    for block, meta in zip(dataset["blocks"], metadata):
        block["metadata"] = meta
    return dataset


def _grid(reader, coords, count, warnings):
    """Map (column, row) per spectrum from ORGN X/Y and WMAP start/step."""
    shape = getattr(reader, "map_shape", None)
    info = getattr(reader, "map_info", None)
    if not shape or not info:
        return None
    width, height = int(shape[0]), int(shape[1])
    if width * height != count:
        warnings.append("WMAP 网格 %d × %d 与光谱条数 %d 不一致，未生成网格索引" % (width, height, count))
        return None
    if width <= 1 or height <= 1:
        return None  # line scan: the spectrum index is the position along the line
    by_axis = {axis: values for axis, _, values in coords}
    if "X" not in by_axis or "Y" not in by_axis or info["x_pad"] <= 0 or info["y_pad"] <= 0:
        return None
    cols = np.rint((by_axis["X"] - info["x_start"]) / info["x_pad"]).astype(int)
    rows = np.rint((by_axis["Y"] - info["y_start"]) / info["y_pad"]).astype(int)
    if (cols.min() < 0 or rows.min() < 0 or cols.max() >= width or rows.max() >= height
            or len(set(zip(cols.tolist(), rows.tolist()))) != count):
        warnings.append("ORGN 坐标与 WMAP 网格不对应，未生成网格索引")
        return None
    fast = "x" if count > 1 and cols[1] != cols[0] else "y"
    return cols, rows, fast
