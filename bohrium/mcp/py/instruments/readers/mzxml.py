"""mzXML 3.x: interleaved network-byte-order floating point peaks."""
import re
import numpy as np

from ._hrms import binary, dataset, local, xml_events, localized_errors

FORMAT_ID = "mzxml"
TECHNIQUE = "ms"


def detect_candidate(name, head_bytes, suffix, lower):
    if re.search(r"<(?:[\w.-]+:)?mzxml\b", lower):
        return TECHNIQUE, .995, ["mzXML XML 根标识"]
    return None


def _rt(value):
    match = re.fullmatch(r"PT(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?", value)
    if not match or not any(match.groups()):
        raise ValueError("mzXML retentionTime 必须是 PT...H...M...S 时间")
    h, m, s = [float(v or 0) for v in match.groups()]
    return h * 60 + m + s / 60


@localized_errors("mzXML")
def read(raw, file_name):
    records, warnings, stack, positions = [], [], [], {}
    run_centroid = None
    for event, element in xml_events(raw):
        tag = local(element.tag)
        if event == "start":
            stack.append(element)
            if tag == "mzXML" and "mzXML_3." not in element.tag:
                raise ValueError("仅支持带命名空间的 mzXML 3.x")
            if tag == "dataProcessing" and "centroided" in element.attrib:
                run_centroid = element.get("centroided") in ("1", "true")
            if tag == "scan":
                positions[id(element)] = len(records)
                records.append(None)
            continue
        if tag == "scan":
            if "msLevel" not in element.attrib:
                warnings.append("mzXML 缺少 MS level，以 1 占位；分析前请确认采集级别")
            peaks = next((e for e in element if local(e.tag) == "peaks"), None)
            if peaks is None:
                raise ValueError("mzXML 扫描缺少 peaks")
            if peaks.get("byteOrder", "network") != "network":
                raise ValueError("mzXML peaks byteOrder 必须为 network")
            if peaks.get("pairOrder", peaks.get("contentType", "m/z-int")) != "m/z-int":
                raise ValueError("mzXML 仅支持 m/z-int 数组顺序")
            compression = peaks.get("compressionType", "none")
            if compression not in ("none", "zlib"):
                raise ValueError("不支持 mzXML 压缩：%s" % compression)
            array = binary(peaks.text, int(peaks.get("precision", 0)), compression == "zlib", ">")
            if len(array) % 2 or len(array) // 2 != int(element.get("peaksCount", -1)):
                raise ValueError("mzXML peaksCount 与二进制数组长度不符")
            array = array.reshape(-1, 2)
            precursor = next((e.text for e in element if local(e.tag) == "precursorMz"), None)
            centroid = element.get("centroided")
            if "retentionTime" not in element.attrib:
                warnings.append("缺少扫描起始时间，缓存以 0 min 占位；不可据此做 RT 窗口定量")
            records[positions.pop(id(element))] = {
                "mz": array[:, 0], "intensity": array[:, 1],
                "rt": _rt(element.get("retentionTime", "PT0S")),
                "level": int(element.get("msLevel", 1)),
                "polarity": {"+": 1, "-": -1}.get(element.get("polarity"), 0),
                "centroided": run_centroid if centroid is None else centroid in ("1", "true"),
                "precursor": float(precursor) if precursor else np.nan}
            if len(stack) > 1:
                stack[-2].remove(element)
            element.clear()
        stack.pop()
    return dataset(FORMAT_ID, raw, file_name, records, warnings)
