"""Shared HRMS reader plumbing; bulk arrays remain outside chart blocks."""
import base64
import io
import re
import xml.etree.ElementTree as ET
import zlib
from functools import wraps

import numpy as np

from ..dataset import make_dataset
from ms import store
from ms.spectrum import detect_mode


def local(tag):
    return tag.rsplit("}", 1)[-1]


def localized_errors(format_name):
    def decorate(fn):
        @wraps(fn)
        def read(raw, name):
            try:
                return fn(raw, name)
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValueError("%s 质谱解析失败：%s" % (format_name, exc)) from exc
        return read
    return decorate


def xml_events(raw):
    # Same trust boundary as instruments.archive.parse_xml, without a DOM.
    for start in range(0, len(raw), 65536):
        probe = raw[max(0, start-32):start+65536].replace(b"\x00", b"").lower()
        if b"<!doctype" in probe or b"<!entity" in probe:
            raise ValueError("质谱 XML 不允许 DTD/entity")
    try:
        yield from ET.iterparse(io.BytesIO(raw), events=("start", "end"))
    except ET.ParseError as exc:
        raise ValueError("质谱 XML 不完整或语法无效：%s" % exc) from exc


def binary(text, precision, compressed=False, endian="<"):
    if precision not in (32, 64):
        raise ValueError("质谱二进制数组仅支持 32/64 位浮点数")
    try:
        data = base64.b64decode(re.sub(r"\s", "", text or ""), validate=True)
        if compressed:
            data = zlib.decompress(data)
        return np.frombuffer(data, dtype=endian + "f" + str(precision // 8)).astype(float)
    except (ValueError, zlib.error) as exc:
        raise ValueError("质谱 base64/zlib 数组损坏或字节长度错误") from exc


def dataset(format_id, raw, name, records, warnings=(), metadata=None):
    if not records:
        raise ValueError("质谱文件没有扫描")
    warnings = list(warnings)
    for r in records:
        if r.get("centroided") is None:
            mode = detect_mode(r["mz"], r["intensity"], None)
            r["centroided"] = mode["centroided"]
            warnings.append("缺少质心/轮廓元数据，使用经验启发式；分析前请确认：" + mode["rule"])
    scans = store.validate_scans({
        "rt_min": [r.get("rt", 0.) for r in records],
        "ms_level": [r.get("level", 1) for r in records],
        "polarity": [r.get("polarity", 0) for r in records],
        "centroided": [r["centroided"] for r in records],
        "offsets": np.r_[0, np.cumsum([len(r["mz"]) for r in records])],
        "mz": np.concatenate([r["mz"] for r in records]),
        "intensity": np.concatenate([r["intensity"] for r in records]),
        "precursor_mz": [r.get("precursor", np.nan) for r in records],
    })
    if np.any(scans["mz"] <= 0) or np.any(scans["ms_level"] < 1):
        raise ValueError("质谱 m/z 与 MS 级别必须为正值")
    # Preview only: retain every point in ms_scans; the UI must disclose thinning.
    x, y = store.scan(scans, 0)
    stride = max(1, int(np.ceil(len(x) / 10000)))
    blocks = [{"id": "spectrum", "label": "首个扫描质谱（预览）", "columns": [
        {"name": "m/z", "quantity": "mass_to_charge", "unit": "Th", "role": "x"},
        {"name": "强度", "quantity": "intensity", "unit": "a.u.", "role": "y"}],
        "rows": np.column_stack((x[::stride], y[::stride])).tolist()}]
    if stride > 1:
        warnings.append("首谱预览每 %d 点取一点；完整数组保留在扫描缓存" % stride)
    if len(records) > 1:
        step = max(1, int(np.ceil(len(records) / 10000)))
        blocks.append({"id": "tic", "label": "总离子流（各扫描强度之和）", "columns": [
            {"name": "保留时间", "quantity": "time", "unit": "min", "role": "x"},
            {"name": "总强度", "quantity": "intensity", "unit": "a.u.", "role": "y"}],
            "rows": [[r.get("rt", 0.), float(np.sum(r["intensity"]))]
                     for r in records[::step]]})
        if step > 1:
            warnings.append("TIC 预览已抽稀；完整扫描保留在缓存")
    result = make_dataset(format_id, "ms", name, raw, blocks,
                          acquisition={"scan_count": len(records),
                                       "scan_metadata": metadata or [],
                                       "preview_stride": stride},
                          warnings=list(dict.fromkeys(warnings)))
    result["ms_scans"] = scans
    return result
