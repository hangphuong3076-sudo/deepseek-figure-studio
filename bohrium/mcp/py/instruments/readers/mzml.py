"""HUPO-PSI mzML 1.1, sequential spectrum parsing (including indexedmzML)."""
import numpy as np

from ._hrms import binary, dataset, local, xml_events, localized_errors

FORMAT_ID = "mzml"
TECHNIQUE = "ms"


def detect_candidate(name, head_bytes, suffix, lower):
    import re
    if re.search(r"<(?:[\w.-]+:)?(?:indexedmzML|mzML)\b", lower, re.I):
        return TECHNIQUE, .995, ["mzML/indexedmzML XML 根标识"]
    return None


def _params(element, groups):
    result = {}
    for child in element.iter():
        if local(child.tag) == "referenceableParamGroupRef":
            ref = child.get("ref")
            if ref not in groups:
                raise ValueError("mzML 引用的 cvParam 组不存在：%s" % ref)
            result.update(groups[ref])
        elif local(child.tag) == "cvParam":
            result[child.get("accession")] = dict(child.attrib)
    return result


def _value(params, key, default=None):
    return params.get(key, {}).get("value", default)


def _spectrum(element, groups, warnings):
    # Spectrum-level terms must not inherit a precursor's unrelated metadata.
    own = {}
    for child in element:
        if local(child.tag) == "cvParam":
            own[child.get("accession")] = dict(child.attrib)
        elif local(child.tag) == "referenceableParamGroupRef":
            own.update(groups.get(child.get("ref"), {}))
    params = _params(element, groups)
    if "MS:1000511" not in own:
        warnings.append("mzML 缺少 MS level，以 1 占位；分析前请确认采集级别")
    centroid = True if "MS:1000127" in own else False if "MS:1000128" in own else None
    if "MS:1000127" in own and "MS:1000128" in own:
        raise ValueError("mzML 同一扫描同时声明质心与轮廓模式")
    polarity = 1 if "MS:1000130" in own else -1 if "MS:1000129" in own else 0
    if "MS:1000130" in own and "MS:1000129" in own:
        raise ValueError("mzML 同一扫描同时声明正负极性")
    rt = params.get("MS:1000016")
    if rt:
        unit = rt.get("unitAccession")
        factors = {"UO:0000031": 1., "UO:0000010": 1. / 60., "UO:0000028": 1. / 60000.}
        if unit not in factors:
            raise ValueError("mzML 扫描起始时间单位不支持：%s" % (unit or rt.get("unitName")))
        time = float(rt["value"]) * factors[unit]
    else:
        time = 0.
        warnings.append("缺少扫描起始时间，缓存以 0 min 占位；不可据此做 RT 窗口定量")
    arrays = {}
    for child in element.iter():
        if local(child.tag) != "binaryDataArray":
            continue
        cv = _params(child, groups)
        # Strict allow-list for encoding terms: reject Numpress, integer arrays,
        # and unknown codecs, naming the actual accession and name.
        allowed = {"MS:1000514", "MS:1000515", "MS:1000521", "MS:1000523",
                   "MS:1000574", "MS:1000576"}
        for accession, term in cv.items():
            if accession not in allowed:
                raise ValueError("不支持 mzML 二进制 cvParam：%s（%s）；请用 msconvert 转为普通浮点 mzML" %
                                 (accession, term.get("name", "未命名")))
        key = "mz" if "MS:1000514" in cv else "intensity" if "MS:1000515" in cv else None
        if key is None:
            raise ValueError("mzML 二进制数组缺少 m/z 或强度 cvParam")
        if ("MS:1000521" in cv) == ("MS:1000523" in cv):
            raise ValueError("mzML 必须明确声明唯一的 32/64 位浮点 cvParam")
        if ("MS:1000574" in cv) == ("MS:1000576" in cv):
            raise ValueError("mzML 必须明确声明唯一的 zlib/无压缩 cvParam")
        if key in arrays:
            raise ValueError("mzML 同一扫描含重复的 %s 数组" % key)
        text = next((e.text for e in child if local(e.tag) == "binary"), None)
        arrays[key] = binary(text, 32 if "MS:1000521" in cv else 64, "MS:1000574" in cv)
        count = int(child.get("arrayLength", element.get("defaultArrayLength", -1)))
        if len(arrays[key]) != count:
            raise ValueError("mzML 数组长度与 defaultArrayLength/arrayLength 不符")
    if set(arrays) != {"mz", "intensity"}:
        raise ValueError("mzML 扫描缺少 m/z 或强度数组")
    return {**arrays, "centroided": centroid, "polarity": polarity, "rt": time,
            "level": int(_value(own, "MS:1000511", 1)),
            "precursor": float(_value(params, "MS:1000744", np.nan))}


@localized_errors("mzML")
def read(raw, file_name):
    groups, records, warnings, stack = {}, [], [], []
    for event, element in xml_events(raw):
        tag = local(element.tag)
        if event == "start":
            stack.append(element)
            if tag == "mzML" and not element.get("version", "").startswith("1.1"):
                schema = element.get("{http://www.w3.org/2001/XMLSchema-instance}schemaLocation", "")
                if not element.get("version") and "mzML1.1." in schema:
                    warnings.append("mzML version 缺失，按文件声明的 1.1 schema 读取")
                else:
                    raise ValueError("仅支持 HUPO-PSI mzML 1.1")
            continue
        if tag == "referenceableParamGroup":
            groups[element.get("id")] = _params(element, groups)
            element.clear()
        elif tag == "spectrum":
            records.append(_spectrum(element, groups, warnings))
            # Remove the element, not only its payload: no empty DOM skeleton.
            if len(stack) > 1:
                stack[-2].remove(element)
            element.clear()
        elif tag == "chromatogram":
            if len(stack) > 1:
                stack[-2].remove(element)
            element.clear()
        stack.pop()
    return dataset(FORMAT_ID, raw, file_name, records, warnings)
