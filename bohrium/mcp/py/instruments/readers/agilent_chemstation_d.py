import struct

import numpy as np

from ..archive import open_safe_zip
from ..dataset import make_dataset


FORMAT_ID = "agilent_chemstation_d"
TECHNIQUE = "gcms"
_SIGNATURE = b"\x01\x32\x00\x00\x11GC / MS Data File"


def _is_gc_ms(raw):
    return raw.startswith(_SIGNATURE)


def detect_candidate(name, head_bytes, suffix, lower):
    if suffix == ".ms" and _is_gc_ms(head_bytes):
        return TECHNIQUE, 0.99, ["ChemStation GC / MS Data File 文件标识"]
    if (suffix == ".zip" and head_bytes.startswith(b"PK\x03\x04")
            and (".d" in name.lower() or "agilent" in name.lower()
                 or "chemstation" in name.lower())):
        return TECHNIQUE, 0.9, ["疑似 Agilent .D ZIP 容器签名与文件名"]
    return None


def _ms_from_zip(raw):
    with open_safe_zip(raw) as archive:
        candidates = []
        for name in archive.namelist():
            if not name.lower().endswith(".ms"):
                continue
            with archive.open(name) as stream:
                if _is_gc_ms(stream.read(64)):
                    candidates.append(name)
        preferred = [name for name in candidates
                     if name.rsplit("/", 1)[-1].lower() == "data.ms"]
        candidates = preferred or candidates
        if len(candidates) != 1:
            raise ValueError("Agilent .D ZIP 中必须有且仅有一个可识别的 GC/MS .MS 文件")
        return archive.read(candidates[0])


def _parse(raw):
    if not _is_gc_ms(raw):
        raise ValueError("不是 ChemStation GC / MS Data File")
    if len(raw) < 0x144:
        raise ValueError("ChemStation GC/MS 文件头不完整")
    header_words = struct.unpack_from(">H", raw, 0x10A)[0]
    start = header_words * 2 - 2
    scan_count = struct.unpack_from("<H", raw, 0x142)[0]
    if start < 0x144 or start >= len(raw) or scan_count == 0:
        raise ValueError("ChemStation GC/MS 数据起点或扫描数无效")
    rows, masses, abundances, offsets = [], [], [], [0]
    cursor = start
    for index in range(scan_count):
        if cursor + 18 > len(raw):
            raise ValueError("ChemStation GC/MS 第 %d 个扫描记录被截断" % (index + 1))
        record_words = struct.unpack_from(">H", raw, cursor)[0]
        record_bytes = record_words * 2
        pair_count = struct.unpack_from(">H", raw, cursor + 12)[0]
        expected_bytes = 28 + pair_count * 4
        if record_bytes != expected_bytes or cursor + record_bytes > len(raw):
            raise ValueError("ChemStation GC/MS 第 %d 个扫描记录长度无效" % (index + 1))
        time_ms = struct.unpack_from(">I", raw, cursor + 2)[0]
        tic = struct.unpack_from(">I", raw, cursor + record_bytes - 4)[0]
        # Public binary layout, independently implemented; see docs/references/ms/gcms.md.
        pairs = np.frombuffer(raw, dtype=">u2", count=pair_count * 2,
                              offset=cursor + 18).reshape(-1, 2).astype(np.uint32)
        masses.append(pairs[:, 0].astype(np.float64) / 20.0)
        encoded = pairs[:, 1]
        abundances.append(((encoded & 0x3fff) * (8 ** (encoded >> 14))).astype(np.float64))
        offsets.append(offsets[-1] + pair_count)
        rows.append([time_ms / 60000.0, tic, pair_count])
        cursor += record_bytes
    n = len(rows)
    scans = {"rt_min": np.array([r[0] for r in rows], dtype=np.float64),
             "ms_level": np.ones(n, dtype=np.int8), "polarity": np.zeros(n, dtype=np.int8),
             # The legacy header does not establish profile/centroid status.
             "centroided": np.zeros(n, dtype=bool), "offsets": np.array(offsets, dtype=np.int64),
             "mz": np.concatenate(masses), "intensity": np.concatenate(abundances)}
    return rows, scans


def read(raw, file_name):
    source_raw = raw
    ms_raw = _ms_from_zip(raw) if raw.startswith(b"PK\x03\x04") else raw
    rows, scans = _parse(ms_raw)
    columns = [
        {"name": "Retention Time (min)", "quantity": "time", "unit": "min", "role": "x"},
        {"name": "Total Ion Abundance (count)", "quantity": "ion_abundance", "unit": "count", "role": "y"},
        {"name": "Spectrum Point Count", "quantity": "spectrum_point_count", "unit": "count", "role": "aux"},
    ]
    counts = np.diff(scans["offsets"])
    scan_ids = np.repeat(np.arange(len(rows)), counts)
    summed = np.bincount(scan_ids, weights=scans["intensity"], minlength=len(rows))
    bpc = np.zeros(len(rows))
    np.maximum.at(bpc, scan_ids, scans["intensity"])
    stored = np.array([r[1] for r in rows], dtype=float)
    delta = summed - stored
    agreement = {"max_absolute_difference": float(np.max(np.abs(delta))),
                 "max_relative_difference": float(np.max(np.abs(delta) / np.maximum(stored, 1))),
                 "median_relative_difference": float(np.median(np.abs(delta) / np.maximum(stored, 1))),
                 "exact_scan_count": int(np.count_nonzero(delta == 0)), "scan_count": len(rows)}
    dataset = make_dataset(
        FORMAT_ID, TECHNIQUE, file_name, source_raw, [{
            "id": "tic", "label": "Total Ion Chromatogram",
            "columns": columns, "rows": rows,
        }, {"id": "bpc", "label": "基峰色谱图", "columns": [columns[0], {**columns[1], "name": "基峰离子丰度 (count)"}],
            "rows": [[r[0], float(y)] for r, y in zip(rows, bpc)]}],
        instrument={"vendor": "Agilent", "software": "ChemStation"},
        acquisition={"scan_count": {"value": len(rows), "unit": "scans"},
                     "tic_agreement": agreement, "centroid_status": "unknown",
                     "mass_unit": "m/z", "time_unit": "min"},
        warnings=["极性与质心状态未在此格式头中确认；centroided=false 表示尚未确认，库匹配前须确认或质心化",
                  "原始 TIC 保留；扫描求和可能因强度压缩量化与存储 TIC 略有差异"],
    )
    dataset["ms_scans"] = scans
    dataset["reader_version"] = "2.0.0"
    return dataset
