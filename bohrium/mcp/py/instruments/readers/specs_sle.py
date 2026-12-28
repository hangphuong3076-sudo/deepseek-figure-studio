"""SPECS SpecsLab Prodigy .sle (SQLite) XPS reader.

Detector channel summing follows Prodigy's own VAMAS export: every detector
channel i is shifted in kinetic energy by Shift_i * Epass (DetectorCalibration
stored in the spectrum group's NodeData), linearly interpolated onto the
nominal grid of the central NumValues points, then summed over channels and
scans.  On the public sample (Zenodo 16086027) this reproduces the
vendor-exported VAMAS twin to <5e-6 relative for all 8 regions.
"""
import os
import re
import sqlite3
import tempfile
import zlib

import numpy as np

from ..archive import parse_xml
from ..dataset import make_dataset


FORMAT_ID = "specs_sle"
TECHNIQUE = "xps"

_MAGIC = b"SQLite format 3\x00"
_TABLES = {"Configuration", "Spectrum", "RawData", "CountRateData", "NodeMapping"}
_VERIFIED_VERSIONS = {"4.83"}
_MAX_POINTS = 2_000_000


def detect_candidate(name, head_bytes, suffix, lower):
    if (head_bytes.startswith(_MAGIC) and "countratedata" in lower
            and "rawdata" in lower and "electronenergy" in lower):
        reasons = ["SQLite 数据库含 SpecsLab Prodigy 表（CountRateData/RawData/Spectrum）"]
        if suffix == ".sle":
            reasons.append("扩展名 .sle")
        return TECHNIQUE, 0.98 if suffix == ".sle" else 0.9, reasons
    return None


def _xml(text, context):
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("SLE %s 不是 UTF-8 XML" % context) from exc
    # Prodigy writes a bare "<!DOCTYPE SpecsLabSchedule>" with no subset;
    # strip exactly that, anything else is rejected by parse_xml.
    text = re.sub(r"^\s*<!DOCTYPE SpecsLabSchedule>", "", text)
    return parse_xml(text.encode("utf-8"))


def _float(value, context):
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("SLE %s 数值无效" % context) from exc
    if not np.isfinite(number):
        raise ValueError("SLE %s 不是有限值" % context)
    return number


def _decode(blob, samples, channels):
    if not isinstance(blob, bytes):
        raise ValueError("SLE CountRateData 不是二进制数据")
    size = samples * channels
    data = blob
    if len(blob) not in (size * 4, size * 8):
        try:
            decoder = zlib.decompressobj()
            data = decoder.decompress(blob, size * 8 + 1)
        except zlib.error as exc:
            raise ValueError("SLE CountRateData 压缩数据损坏") from exc
        if not decoder.eof or len(data) > size * 8:
            raise ValueError("SLE CountRateData 解压长度异常")
    if len(data) == size * 4:
        dtype = "<f4"
    elif len(data) == size * 8:
        dtype = "<f8"
    else:
        raise ValueError("SLE CountRateData 长度与 Samples×EnergyChns 不符")
    values = np.frombuffer(data, dtype=dtype, count=size).astype(float).reshape(samples, channels)
    if not np.isfinite(values).all():
        raise ValueError("SLE CountRateData 含非有限值")
    return values


def _shifts(con, group_node):
    rows = con.execute("SELECT Data FROM NodeData WHERE Node=?", (group_node,)).fetchall()
    if len(rows) != 1 or not rows[0][0]:
        return None, None
    root = _xml(rows[0][0], "NodeData")
    calib = root.find("DetectorCalibration")
    if calib is None:
        return None, None
    shifts = [_float(item.get("Shift"), "Detector Shift") for item in calib.findall("Detector")]
    gains = {item.get("Gain") for item in calib.findall("Detector")}
    return np.array(shifts), (calib.get("Name"), gains)


def _schedule_spectra(schedule, mapping):
    out = []
    for group in schedule.iter("SpectrumGroup"):
        for element in group.findall("Spectrum"):
            try:
                xml_id = int(element.get("ID"))
                group_id = int(group.get("ID"))
            except (TypeError, ValueError) as exc:
                raise ValueError("SLE Schedule 中 Spectrum/Group ID 无效") from exc
            if xml_id in mapping:
                out.append((mapping[xml_id], mapping.get(group_id, group_id), group, element))
    return out


def _region(con, node, group_node, group, element, warnings):
    row = con.execute(
        "SELECT EnergyChns, Samples, ElectronEnergy, EnergyType, Step, EpassOrRR, Wf "
        "FROM Spectrum WHERE Node=?", (node,)).fetchone()
    if row is None:
        return None
    channels, samples, start, energy_type, step, epass, work_function = row
    name = (element.get("Name") or "").strip() or "Spectrum %d" % node
    common = group.find("CommonSpectrumSettings")
    mode = common.find("ScanMode").get("Name") if common is not None and common.find("ScanMode") is not None else None
    settings = element.find("FixedAnalyzerTransmissionSettings")
    if settings is None or mode not in (None, "FixedAnalyzerTransmission"):
        raise ValueError("SLE 区域 %s 的扫描模式为 %s；目前只支持 FixedAnalyzerTransmission" % (name, mode or "未知"))
    channels, samples = int(channels), int(samples)
    n_values = int(_float(settings.get("NumValues"), "NumValues"))
    start, step, epass = (_float(start, "ElectronEnergy"), _float(step, "Step"), _float(epass, "Epass"))
    if (channels < 1 or samples < 1 or n_values < 1 or step <= 0
            or samples * channels > _MAX_POINTS):
        raise ValueError("SLE 区域 %s 尺寸或步长无效" % name)
    if energy_type not in ("Binding", "Kinetic"):
        raise ValueError("SLE 区域 %s 能量类型 %s 不受支持" % (name, energy_type))
    raws = con.execute(
        "SELECT r.RawID, r.Head, r.Tail, r.Eexc, r.WriteIndex, d.Data FROM RawData r "
        "JOIN CountRateData d ON d.RawID = r.RawID WHERE r.Node=? ORDER BY r.RawID, d.Offset",
        (node,)).fetchall()
    if not raws:
        warnings.append("区域 %s 没有采集数据，已跳过" % name)
        return None
    if len({raw[0] for raw in raws}) != len(raws):
        raise ValueError("SLE 区域 %s 的 CountRateData 分块存储暂不支持" % name)
    shifts, calib = _shifts(con, group_node) if channels > 1 else (np.zeros(1), None)
    if shifts is None or len(shifts) != channels:
        shifts = None
        warnings.append("区域 %s 缺少与 %d 个检测通道匹配的 DetectorCalibration，按未移位直接求和"
                        % (name, channels))
    elif calib and calib[1] - {"1", None}:
        warnings.append("区域 %s 的检测通道 Gain 不全为 1，未应用增益" % name)
    total = np.zeros(n_values)
    eexc_values = set()
    complete = 0
    for _raw_id, head, tail, eexc, write_index, blob in raws:
        head, tail = int(head), int(tail)
        if head < 0 or tail < 0 or head + n_values + tail != samples:
            raise ValueError("SLE 区域 %s 的 Head+NumValues+Tail 与 Samples 不符" % name)
        eexc_values.add(_float(eexc, "Eexc"))
        values = _decode(blob, samples, channels)
        if write_index is not None and int(write_index) != samples:
            warnings.append("区域 %s 有未写满的扫描（WriteIndex %s/%d），按存储值计入"
                            % (name, write_index, samples))
        complete += 1
        if shifts is None:
            total += values[head:head + n_values].sum(axis=1)
            continue
        # Stored order is ascending kinetic energy (descending binding energy).
        position = (np.arange(samples) - head) * step
        target = np.arange(n_values) * step
        for index in range(channels):
            shifted = position + shifts[index] * epass
            if target[0] < shifted[0] - 1e-9 or target[-1] > shifted[-1] + 1e-9:
                raise ValueError("SLE 区域 %s 的通道移位超出 Head/Tail 范围" % name)
            total += np.interp(target, shifted, values[:, index])
    if energy_type == "Binding":
        axis = start - np.arange(n_values) * step
        x_column = {"name": "Binding energy (eV)", "quantity": "binding_energy", "unit": "eV", "role": "x"}
        nominal_start = _float(settings.get("Ebin"), "Ebin")
    else:
        axis = start + np.arange(n_values) * step
        x_column = {"name": "Kinetic energy (eV)", "quantity": "kinetic_energy", "unit": "eV", "role": "x"}
        nominal_start = _float(settings.get("Ekin"), "Ekin")
    if abs(nominal_start - start) > 1e-6 or abs(axis[-1] - _float(settings.get("End"), "End")) > 1e-6 * max(1, abs(axis[-1])):
        raise ValueError("SLE 区域 %s 的 SQL 能量轴与 Schedule 设置不一致" % name)
    block = {
        "id": "region-%d" % node,
        "label": name,
        "columns": [x_column, {"name": "Intensity (counts)", "quantity": "intensity",
                                "unit": "counts", "role": "y"}],
        "rows": np.column_stack((axis, total)).tolist(),
    }
    lens = settings.get("LensMode")
    info = {
        "region": name, "group": group.get("Name") or "", "energy_type": energy_type.lower(),
        "points": n_values, "detector_channels": channels, "scans": complete,
        "step": {"value": step, "unit": "eV"},
        "pass_energy": {"value": epass, "unit": "eV"},
        "excitation_energy": sorted(eexc_values)[0] if len(eexc_values) == 1 else sorted(eexc_values),
        "channel_sum": ("Prodigy 检测通道移位（Shift×Epass）线性插值后求和" if shifts is not None
                        and channels > 1 else "未移位直接求和"),
    }
    if settings.get("DwellTime"):
        info["dwell_time"] = {"value": _float(settings.get("DwellTime"), "DwellTime"), "unit": "s"}
    block["acquisition"] = {"scans": complete, "step_ev": step, "pass_energy": epass}
    if "dwell_time" in info:
        block["acquisition"]["dwell_s"] = info["dwell_time"]["value"]
    if lens:
        info["lens_mode"] = lens
    if work_function is not None:
        info["work_function"] = {"value": _float(work_function, "Wf"), "unit": "eV"}
    if len(eexc_values) != 1:
        warnings.append("区域 %s 各扫描激发能不一致" % name)
    else:
        info["excitation_energy"] = {"value": next(iter(eexc_values)), "unit": "eV"}
    return block, info


def read(raw, file_name):
    if not raw.startswith(_MAGIC):
        raise ValueError("不是 SQLite 3 格式的 SpecsLab Prodigy .sle 文件")
    handle, path = tempfile.mkstemp(suffix=".sle")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(raw)
        uri = "file:%s?mode=ro&immutable=1" % path.replace("\\", "/").replace("?", "%3f").replace("#", "%23")
        con = sqlite3.connect(uri, uri=True)
        try:
            return _read(con, raw, file_name)
        except sqlite3.Error as exc:
            raise ValueError("SLE SQLite 数据库损坏或结构不受支持：%s" % exc) from exc
        finally:
            con.close()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _read(con, raw, file_name):
    con.execute("PRAGMA query_only=ON")
    con.execute("PRAGMA trusted_schema=OFF")
    tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not _TABLES <= tables:
        raise ValueError("SQLite 数据库缺少 SpecsLab Prodigy 表（%s）" % "、".join(sorted(_TABLES - tables)))
    config = {key: value for key, value in con.execute("SELECT Key, Value FROM Configuration")}
    warnings = []
    version = config.get("Version")
    if version not in _VERIFIED_VERSIONS:
        warnings.append("SLE 数据库版本 %s 未经真实样本验证（已验证 4.83）" % version)
    if "Schedule" not in config:
        raise ValueError("SLE Configuration 缺少 Schedule")
    schedule = _xml(config["Schedule"], "Schedule")
    mapping = {int(internal): int(node) for node, internal in
               con.execute("SELECT Node, InternalID FROM NodeMapping")}
    blocks, regions = [], []
    seen = set()
    for node, group_node, group, element in _schedule_spectra(schedule, mapping):
        if node in seen:
            continue
        seen.add(node)
        result = _region(con, node, group_node, group, element, warnings)
        if result:
            blocks.append(result[0])
            regions.append(result[1])
    stored = {row[0] for row in con.execute("SELECT Node FROM Spectrum")}
    if stored - seen:
        warnings.append("%d 个 Spectrum 节点在 Schedule 中没有定义，已忽略" % len(stored - seen))
    if not blocks:
        raise ValueError("SLE 文件没有可读取的 XPS 区域")
    instrument = {"software": "SPECS SpecsLab Prodigy"
                  + (" " + config["AppVersion"] if config.get("AppVersion") else "")}
    context = config.get("Context")
    if context:
        try:
            for info in _xml(context, "Context").iter("DeviceInfo"):
                if info.get("DeviceType", "").startswith("Phoibos"):
                    instrument["analyzer"] = info.get("VisibleName") or info.get("DeviceType")
                elif info.get("DeviceType"):
                    instrument.setdefault("sources", []).append(info.get("VisibleName") or info.get("DeviceType"))
        except ValueError:
            warnings.append("SLE Context XML 无法解析，仪器信息不完整")
    acquisition = {"database_version": version, "regions": regions}
    sources = {str(item["excitation_energy"]) for item in regions}
    if len(sources) == 1 and isinstance(regions[0]["excitation_energy"], dict):
        acquisition["source_energy"] = regions[0]["excitation_energy"]
    return make_dataset(FORMAT_ID, TECHNIQUE, file_name, raw, blocks,
                        instrument=instrument, acquisition=acquisition, warnings=warnings)
