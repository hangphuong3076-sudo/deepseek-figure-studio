"""Verified GCMSsolution full-scan QGD layout; see docs/ms/qgd.md."""
import struct

import numpy as np

from ..cfb import CompoundFile, MAGIC
from ..dataset import make_dataset


FORMAT_ID = "shimadzu_qgd"
TECHNIQUE = "gcms"
_BASE = "GCMS Raw Data/"


def detect_candidate(name, head_bytes, suffix, lower):
    if suffix == ".qgd" and head_bytes.startswith(MAGIC):
        return TECHNIQUE, .99, ["扩展名 .qgd", "OLE/MS-CFB 复合文件魔数"]
    return None


def read(raw, file_name):
    compound = CompoundFile(raw)
    required = ("Retention Time", "Spectrum Index", "TIC Data", "MS Raw Data")
    missing = [p for p in required if _BASE + p not in compound.list_streams()]
    if missing:
        raise ValueError("QGD 缺少 GCMS Raw Data 质谱数据流：%s；可能是仅 GC 数据，无法恢复质谱扫描" %
                         "、".join(missing))
    rt_raw, index_raw, tic_raw, spectra = [compound.read_stream(_BASE + p) for p in required]
    if not rt_raw or len(rt_raw) % 4 or len(index_raw) != len(rt_raw) or len(tic_raw) != len(rt_raw) * 2:
        raise ValueError("QGD 保留时间、扫描索引或 TIC 数据被截断，长度不一致")
    rt_ms = np.frombuffer(rt_raw, dtype="<i4")
    index = np.frombuffer(index_raw, dtype="<u4").astype(np.int64)
    tic = np.frombuffer(tic_raw, dtype="<i8")
    if np.any(rt_ms < 0) or np.any(np.diff(rt_ms.astype(np.int64)) <= 0) or np.any(tic < 0):
        raise ValueError("QGD 保留时间必须非负且严格递增，TIC 不得为负")
    if index[0] != 0 or np.any(np.diff(index) <= 0) or index[-1] >= len(spectra):
        raise ValueError("QGD Spectrum Index 扫描偏移越界或不递增")
    ends = np.r_[index[1:], len(spectra)]
    masses, values, counts = [], [], []
    sums = np.zeros(len(index), dtype=np.int64)
    bpc = np.zeros(len(index), dtype=np.float64)
    for i, (start, end) in enumerate(zip(index, ends)):
        if end - start < 32:
            raise ValueError("QGD 第 %d 个扫描记录头被截断" % i)
        number, time_ms = struct.unpack_from("<II", spectra, start)
        width, count = struct.unpack_from("<HH", spectra, start + 20)
        if number != i:
            raise ValueError("QGD 扫描编号不一致：索引 %d，记录 %d" % (i, number))
        if time_ms != rt_ms[i]:
            raise ValueError("QGD 第 %d 个扫描 RT 与 Retention Time 不一致" % i)
        if width not in (2, 3):
            raise ValueError("QGD 第 %d 个扫描强度字节宽度不支持：%d（仅验证 2/3 字节全扫描）" % (i, width))
        expected = 32 + count * (2 + width)
        if end - start != expected:
            raise ValueError("QGD 第 %d 个扫描记录长度不一致或被截断：声明 %d，实际 %d" % (i, expected, end-start))
        dtype = np.dtype([("mz", "<u2"), ("value", "u1", (width,))])
        pairs = np.frombuffer(spectra, dtype=dtype, count=count, offset=start + 32)
        mz = pairs["mz"].astype(np.float64) / 20.0
        intensity = pairs["value"][:, 0].astype(np.uint32)
        for byte in range(1, width):
            intensity |= pairs["value"][:, byte].astype(np.uint32) << (8 * byte)
        if np.any(mz <= 0) or np.any(np.diff(mz) <= 0):
            raise ValueError("QGD 第 %d 个扫描 m/z 非正或不递增；不是已验证的全扫描布局" % i)
        masses.append(mz)
        values.append(intensity.astype(np.float64))
        counts.append(count)
        sums[i] = intensity.sum(dtype=np.int64)
        if count:
            bpc[i] = intensity.max()
    offsets = np.r_[0, np.cumsum(counts, dtype=np.int64)]
    mz, intensity = np.concatenate(masses), np.concatenate(values)
    if not len(mz):
        raise ValueError("QGD 未包含任何质谱点")
    rt = rt_ms.astype(np.float64) / 60000.0
    agreement = {"exact": bool(np.array_equal(sums, tic)),
                 "matching_scans": int(np.count_nonzero(sums == tic)), "scan_count": len(rt),
                 "max_absolute_difference": int(np.max(np.abs(sums - tic))),
                 "max_relative_difference": float(np.max(np.abs(sums - tic) / np.maximum(tic, 1)))}
    warnings = ["极性 +1 依据本 reader 已验证的 EI 正离子采集样本及任务提供的仪器背景；未独立解码极性/电离模式字段",
                "centroided=true 表示主体按单位质量采样的名义质量条谱，少量质量点可缺失；未对高分辨轮廓谱执行质心化",
                "QGD 强度保留存储整数；物理强度单位、响应因子及内嵌积分/谱库表尚未验证"]
    if not agreement["exact"]:
        warnings.append("扫描强度求和与存储 TIC 不一致：%d/%d 扫描相符，最大绝对差 %d；请核对采集模式" %
                        (agreement["matching_scans"], len(rt), agreement["max_absolute_difference"]))
    acquisition = {"scan_count": {"value": len(rt), "unit": "scans"},
                   "time_unit": "min", "mass_unit": "m/z", "intensity_unit": "存储强度（单位未验证）",
                   "start_time_min": float(rt[0]), "end_time_min": float(rt[-1]),
                   "observed_mz_range": [float(mz.min()), float(mz.max())],
                   "tic_agreement": agreement,
                   "polarity_basis": warnings[0], "centroid_basis": warnings[1]}
    if len(rt) > 1 and np.all(np.diff(rt_ms) == rt_ms[1] - rt_ms[0]):
        acquisition["scan_interval_s"] = int(rt_ms[1] - rt_ms[0]) / 1000.0
    # Only method times that match the independent RT stream are exposed.
    param_path = "QP5K Instrument Parameters/MS Parameter"
    if param_path in compound.list_streams():
        param = compound.read_stream(param_path)
        if len(param) == 600:
            start, end, interval = struct.unpack_from("<3I", param, 44)
            if (len(rt) > 1 and start == rt_ms[0] and end == int(rt_ms[-1]) + interval
                    and interval > 0 and np.all(np.diff(rt_ms) == interval)):
                acquisition["method_time_verified"] = {
                    "start_min": start / 60000.0, "end_exclusive_min": end / 60000.0,
                    "interval_s": interval / 1000.0,
                    "evidence": "MS Parameter +44/+48/+52 uint32 毫秒，与全部 RT 及末次扫描后一间隔一致"}
            low, high = struct.unpack_from("<2H", param, 60)
            nominal = np.rint(mz)
            if low / 20 == nominal.min() and high / 20 == nominal.max():
                acquisition["nominal_scan_range_mz"] = [low / 20.0, high / 20.0]
                acquisition["scan_range_basis"] = "MS Parameter +60/+62 uint16 ÷20 与观测条谱四舍五入名义质量端点一致"
    columns = [{"name": "保留时间", "quantity": "time", "unit": "min", "role": "x"},
               {"name": "总离子强度", "quantity": "intensity", "unit": acquisition["intensity_unit"], "role": "y"}]
    blocks = [{"id": "tic", "label": "总离子色谱图", "columns": columns,
               "rows": np.column_stack((rt, tic)).tolist()},
              {"id": "bpc", "label": "基峰色谱图", "columns": [columns[0], {**columns[1], "name": "基峰强度"}],
               "rows": np.column_stack((rt, bpc)).tolist()}]
    dataset = make_dataset(FORMAT_ID, TECHNIQUE, file_name, raw, blocks,
                           instrument={"vendor": "Shimadzu"}, acquisition=acquisition, warnings=warnings)
    dataset["ms_scans"] = {"rt_min": rt, "ms_level": np.ones(len(rt), dtype=np.int8),
                           "polarity": np.ones(len(rt), dtype=np.int8),
                           "centroided": np.ones(len(rt), dtype=bool), "offsets": offsets,
                           "mz": mz, "intensity": intensity}
    return dataset
