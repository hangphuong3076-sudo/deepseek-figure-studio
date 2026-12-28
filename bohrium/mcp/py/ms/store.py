import os
import re
import tempfile
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import NotFound


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_REQUIRED_KEYS = (
    "rt_min", "ms_level", "polarity", "centroided", "offsets", "mz", "intensity",
)
_MISSING_CACHE_MESSAGE = "质谱扫描缓存不存在，请重新导入原始文件"
_MAX_CACHE_BYTES = 2 * 1024 * 1024 * 1024


def _array(scans, key, dtype):
    try:
        result = np.asarray(scans[key], dtype=dtype)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("质谱扫描字段 %s 无效" % key) from exc
    if result.ndim != 1:
        raise ValueError("质谱扫描字段 %s 必须是一维数组" % key)
    return result.copy()


def _integer_array(scans, key, dtype):
    try:
        raw = np.asarray(scans[key])
        if raw.ndim != 1:
            raise ValueError
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("质谱扫描字段 %s 必须是一维整数数组" % key) from exc
    limits = np.iinfo(dtype)
    if raw.dtype.kind in ("i", "u"):
        if raw.size and (int(raw.min()) < limits.min or int(raw.max()) > limits.max):
            raise ValueError("质谱扫描字段 %s 整数值超出范围" % key)
        return raw.astype(dtype, copy=True)
    try:
        numeric = raw.astype(np.float64)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("质谱扫描字段 %s 必须是一维整数数组" % key) from exc
    if (not np.all(np.isfinite(numeric)) or
            np.any(numeric != np.floor(numeric)) or
            np.any(numeric < limits.min) or np.any(numeric > limits.max)):
        raise ValueError("质谱扫描字段 %s 整数值超出范围" % key)
    return numeric.astype(dtype)


def validate_scans(scans):
    if not isinstance(scans, dict):
        raise ValueError("质谱扫描数据必须是字典")
    missing = [key for key in _REQUIRED_KEYS if key not in scans]
    if missing:
        raise ValueError("质谱扫描数据缺少字段：%s" % "、".join(missing))

    rt_min = _array(scans, "rt_min", np.float64)
    ms_level = _integer_array(scans, "ms_level", np.int8)
    polarity = _integer_array(scans, "polarity", np.int8)
    if "centroided" not in scans:
        raise ValueError("质谱扫描数据缺少字段：centroided")
    try:
        raw_centroided = np.asarray(scans["centroided"])
        if raw_centroided.ndim != 1 or not np.all(np.isin(raw_centroided, [False, True, 0, 1])):
            raise ValueError
        centroided = raw_centroided.astype(np.bool_, copy=True)
    except (TypeError, ValueError) as exc:
        raise ValueError("质谱扫描字段 centroided 必须是布尔数组") from exc
    offsets = _integer_array(scans, "offsets", np.int64)
    mz = _array(scans, "mz", np.float64)
    intensity = _array(scans, "intensity", np.float64)

    scan_count = len(rt_min)
    point_count = len(mz)
    if scan_count == 0:
        raise ValueError("质谱扫描数据至少需要包含一个扫描")
    if (len(ms_level) != scan_count or len(polarity) != scan_count or
            len(centroided) != scan_count):
        raise ValueError("质谱扫描元数据长度不一致")
    if len(intensity) != point_count:
        raise ValueError("m/z 与强度数组长度不一致")
    if len(offsets) != scan_count + 1:
        raise ValueError("质谱扫描 offsets 长度必须为扫描数加一")
    if offsets[0] != 0 or offsets[-1] != point_count or np.any(np.diff(offsets) < 0):
        raise ValueError("质谱扫描 offsets 必须从 0 开始、单调递增并以点数结束")
    if not np.all(np.isfinite(rt_min)):
        raise ValueError("质谱扫描保留时间必须是有限值")
    if not np.all(np.isin(polarity, (-1, 0, 1))):
        raise ValueError("质谱扫描 polarity 只能是 -1、0 或 1")
    if not np.all(np.isfinite(mz)):
        raise ValueError("质荷比 m/z 必须是有限值")
    if not np.all(np.isfinite(intensity)) or np.any(intensity < 0):
        raise ValueError("质谱强度必须是非负有限值")

    if "precursor_mz" in scans:
        precursor_mz = _array(scans, "precursor_mz", np.float64)
        if len(precursor_mz) != scan_count:
            raise ValueError("precursor_mz 长度必须与扫描数一致")
        if np.any(np.isinf(precursor_mz)):
            raise ValueError("precursor_mz 只能是有限值或 NaN")
    else:
        precursor_mz = None

    sorted_mz = mz.copy()
    sorted_intensity = intensity.copy()
    if point_count > 1:
        boundary_mask = np.zeros(point_count - 1, dtype=bool)
        interior_ends = offsets[1:-1]
        interior_ends = interior_ends[(interior_ends > 0) & (interior_ends < point_count)]
        boundary_mask[interior_ends - 1] = True
        if np.any((np.diff(mz) < 0) & ~boundary_mask):
            for index in range(scan_count):
                start, end = offsets[index:index + 2]
                if end - start > 1 and np.any(np.diff(mz[start:end]) < 0):
                    order = np.argsort(mz[start:end], kind="stable")
                    sorted_mz[start:end] = mz[start:end][order]
                    sorted_intensity[start:end] = intensity[start:end][order]

    result = {
        "rt_min": rt_min,
        "ms_level": ms_level,
        "polarity": polarity,
        "centroided": centroided,
        "offsets": offsets,
        "mz": sorted_mz,
        "intensity": sorted_intensity,
    }
    if precursor_mz is not None:
        result["precursor_mz"] = precursor_mz
    return result


def _sha256(value):
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError("质谱缓存 SHA-256 必须是 64 位小写十六进制")
    return value


def _cache_path(data_dir, sha256):
    return Path(data_dir) / "ms_cache" / (_sha256(sha256) + ".npz")


def _prune_cache_dir(cache_dir, keep_path, max_bytes=_MAX_CACHE_BYTES):
    entries = []
    total = 0
    for item in cache_dir.glob("*.npz"):
        if item.name.startswith("."):
            continue
        try:
            st = item.stat()
        except OSError:
            continue
        total += st.st_size
        entries.append((st.st_mtime_ns, st.st_size, item))
    if total <= max_bytes:
        return
    for _, size, item in sorted(entries, key=lambda row: row[0]):
        if item == keep_path or total <= max_bytes:
            continue
        try:
            item.unlink()
            total -= size
        except OSError:
            pass


def capture(dataset, data_dir):
    if "ms_scans" not in dataset:
        return dataset
    scans = dataset.pop("ms_scans")
    try:
        normalized = validate_scans(scans)
        source = dataset.get("source")
        sha256 = _sha256(source.get("sha256") if isinstance(source, dict) else None)
        path = _cache_path(data_dir, sha256)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            fd, temp_path = tempfile.mkstemp(
                prefix="." + sha256 + ".", suffix=".npz", dir=path.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    np.savez_compressed(stream, **normalized)
                os.replace(temp_path, path)
            finally:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
            _prune_cache_dir(path.parent, path)

        centroided = normalized["centroided"]
        centroided_summary = (
            "all" if np.all(centroided) else
            "none" if not np.any(centroided) else "mixed")
        dataset["ms_store"] = {
            "schema": "ms-scans/1",
            "sha256": sha256,
            "scan_count": len(normalized["rt_min"]),
            "point_count": len(normalized["mz"]),
            "ms_levels": sorted(int(value) for value in np.unique(normalized["ms_level"])),
            "polarities": sorted(int(value) for value in np.unique(normalized["polarity"])),
            "centroided": centroided_summary,
            "rt_range_min": [
                float(np.min(normalized["rt_min"])),
                float(np.max(normalized["rt_min"])),
            ],
        }
        return dataset
    except Exception:
        dataset["ms_scans"] = scans
        raise


@lru_cache(maxsize=16)
def _load_cached(data_dir, sha256, mtime_ns, size):
    path = _cache_path(data_dir, sha256)
    if not path.is_file():
        raise NotFound(_MISSING_CACHE_MESSAGE)
    try:
        with np.load(path, allow_pickle=False) as archive:
            scans = {key: archive[key] for key in archive.files}
    except (OSError, ValueError) as exc:
        raise ValueError("质谱扫描缓存无法读取：%s" % exc) from exc
    result = validate_scans(scans)
    for array in result.values():
        array.setflags(write=False)
    return result


def load(data_dir, sha256):
    sha256 = _sha256(sha256)
    resolved = str(Path(data_dir).resolve())
    path = _cache_path(resolved, sha256)
    if not path.is_file():
        raise NotFound(_MISSING_CACHE_MESSAGE)
    st = path.stat()
    return _load_cached(resolved, sha256, st.st_mtime_ns, st.st_size)


def scan(scans, index):
    offsets = scans["offsets"]
    if not isinstance(index, (int, np.integer)) or index < 0 or index >= len(offsets) - 1:
        raise IndexError("质谱扫描索引超出范围")
    start, end = offsets[index:index + 2]
    return scans["mz"][start:end], scans["intensity"][start:end]
