import importlib
import os
from pathlib import Path


MAX_INSTRUMENT_BYTES = 300 * 1024 * 1024
DETECTION_BYTES = 64 * 1024
READERS = {}
# format_id -> Chinese reason; a reader whose optional dependency is missing is
# reported here instead of breaking ``import instruments`` for every format.
UNAVAILABLE_READERS = {}
_LOADED_MODULES = set()


def _load_reader(format_id, module_name, technique):
    _LOADED_MODULES.add(module_name)
    try:
        module = importlib.import_module(".readers." + module_name, __package__)
    except ImportError as exc:
        missing = getattr(exc, "name", None) or str(exc)
        UNAVAILABLE_READERS[format_id] = "缺少可选依赖 %s，暂时无法读取 %s 格式" % (missing, format_id)
        return None
    except Exception as exc:  # a broken reader must not disable the other formats
        UNAVAILABLE_READERS[format_id] = "%s reader 加载失败：%s" % (format_id, exc)
        return None
    READERS[format_id] = (module.read, technique)
    return module


for _format_id, _module_name, _technique in (
        ("autosorb_text", "autosorb_text", "bet"),
        ("biologic_mpt", "biologic_mpt", "eis"),
        ("gamry_dta", "gamry_dta", "eis"),
        ("chi_bin_txt", "chi_bin_txt", "eis"),
        ("neware_text", "neware_text", "battery_cycle"),
        ("netzsch_text", "netzsch_text", "dsc"),
        ("emsa_msa", "emsa_msa", "eds"),
        ("rigaku_ras", "rigaku_ras", "xrd"),
        ("panalytical_xrdml", "panalytical_xrdml", "xrd"),
        ("land_text", "land_text", "battery_cycle"),
        ("andi_cdf", "andi_cdf", "gcms"),
        ("vamas", "vamas", "xps"),
        ("bruker_brml", "bruker_brml", "xrd"),
        ("biologic_mpr", "biologic_mpr", "other"),
        ("thermo_avantage", "thermo_avantage", "xps"),
        ("micromeritics_xls", "micromeritics_xls", "bet"),
        ("neware_ndax", "neware_ndax", "battery_cycle"),
        ("aif_adsorption", "aif_adsorption", "bet"),
        ("horiba_labspec", "horiba_labspec", "raman"),
        ("phi_spe", "phi_spe", "xps"),
        ("renishaw_wdf", "renishaw_wdf", "raman")):
    _load_reader(_format_id, _module_name, _technique)
UNIMPLEMENTED_FORMATS = {
    "chi_bin": "cv",
    "oxford_h5oina": "eds",
    "netzsch_ngb": "tga",
}


def _candidate(format_id, technique, confidence, reasons):
    return {
        "format_id": format_id,
        "technique": technique,
        "supported": format_id in READERS,
        "confidence": round(confidence, 3),
        "reasons": reasons,
    }


def detect(name, head_bytes, size):
    if not isinstance(head_bytes, bytes):
        raise TypeError("head_bytes 必须是 bytes")
    if not isinstance(size, int) or size < 0:
        raise ValueError("仪器文件大小无效")
    if size > MAX_INSTRUMENT_BYTES:
        raise ValueError("仪器文件过大：上限为 %d 字节" % MAX_INSTRUMENT_BYTES)
    suffix = Path(str(name or "")).suffix.lower()
    head = head_bytes[:DETECTION_BYTES].decode("latin-1", "replace")
    lower = head.lower()
    candidates = []

    if suffix in (".txt", ".csv") and ("asiqwin" in lower or "quantachrome" in lower):
        candidates.append(_candidate("autosorb_text", "bet", 0.99,
                                     ["文件头含 ASiQwin/Quantachrome 标识", "扩展名 %s" % suffix]))
    if suffix == ".mpt" and (
            "ec-lab" in lower or ("freq/hz" in lower and "re(z)/" in lower)):
        candidates.append(_candidate("biologic_mpt", "eis", 0.98,
                                     ["扩展名 .mpt", "包含 BioLogic/EIS 列标题"]))
    if suffix == ".mpr" and head_bytes.startswith(b"BIO-LOGIC MODULAR FILE\x1a"):
        candidates.append(_candidate("biologic_mpr", "other", 0.99,
                                     ["BioLogic Modular File 文件标识", "扩展名 .mpr"]))
    if suffix in (".msa", ".emsa") and "emsa/mas spectral data file" in lower:
        candidates.append(_candidate("emsa_msa", "eds", 0.99,
                                     ["EMSA/MAS 光谱文件标识", "扩展名 %s" % suffix]))
    if suffix == ".vms" and head_bytes.startswith(
            b"VAMAS Surface Chemical Analysis Standard Data Transfer Format 1988 May 4"):
        candidates.append(_candidate("vamas", "xps", 0.99,
                                     ["VAMAS ISO 14976 文件标识", "扩展名 .vms"]))
    if suffix == ".spe" and head_bytes.startswith(b"SOFH"):
        candidates.append(_candidate("phi_spe", "xps", 0.99,
                                     ["PHI SOFH/EOFH 文件头", "扩展名 .spe"]))
    if suffix == ".brml" and head_bytes.startswith(b"PK\x03\x04"):
        candidates.append(_candidate("bruker_brml", "xrd", 0.97,
                                     ["扩展名 .brml", "ZIP 容器签名"]))
    if (suffix == ".xlsx" and head_bytes.startswith(b"PK\x03\x04")
            and any(token in str(name).lower() for token in ("avantage", "thermo"))):
        candidates.append(_candidate("thermo_avantage", "xps", 0.9,
                                     ["文件名含 Avantage/Thermo", "XLSX ZIP 容器签名"]))
    if (suffix == ".xls" and head_bytes.startswith(b"\xd0\xcf\x11\xe0")
            and ("3flex" in lower or any(token in str(name).lower()
                                          for token in ("micromeritics", "3flex")))):
        candidates.append(_candidate("micromeritics_xls", "bet", 0.94,
                                     ["3Flex/Micromeritics 标识", "OLE XLS 容器签名"]))
    if suffix == ".cdf" and head_bytes.startswith((b"CDF\x01", b"CDF\x02")):
        candidates.append(_candidate("andi_cdf", "gcms", 0.94,
                                     ["classic NetCDF CDF 签名", "扩展名 .cdf"]))
    if (suffix == ".aif" and lower.startswith("data_")
            and "_adsorp_pressure" in lower and "loop_" in lower):
        candidates.append(_candidate("aif_adsorption", "bet", 0.98,
                                     ["AIF data_/_adsorp_pressure/loop_ 标识", "扩展名 .aif"]))
    first_line = head_bytes.splitlines()[0] if head_bytes else b""
    if (suffix == ".txt" and first_line.startswith(b"\t\t")
            and first_line.count(b"\t") >= 10 and b"," in first_line):
        candidates.append(_candidate("horiba_labspec", "raman", 0.92,
                                     ["LabSpec 映射导出双空表头与制表符 Raman 轴", "扩展名 .txt"]))
    if suffix == ".ras" and lower.startswith("*ras_data_start") and "*ras_header_end" in lower:
        candidates.append(_candidate("rigaku_ras", "xrd", 0.99,
                                     ["Rigaku RAS 数据/表头标识", "扩展名 .ras"]))
    if suffix == ".xrdml" and b"<xrdmeasurements" in head_bytes.lower():
        candidates.append(_candidate("panalytical_xrdml", "xrd", 0.99,
                                     ["PANalytical XRDML XML 根标识", "扩展名 .xrdml"]))
    if suffix == ".ndax" and head_bytes.startswith(b"PK\x03\x04"):
        candidates.append(_candidate("neware_ndax", "battery_cycle", 0.96,
                                     ["扩展名 .ndax", "ZIP 容器签名"]))
    if suffix == ".wdf" and head_bytes.startswith(b"WDF1"):
        candidates.append(_candidate("renishaw_wdf", "raman", 0.99,
                                     ["扩展名 .wdf", "WDF1 文件头"]))
    if suffix == ".spa" and head_bytes.startswith(b"Spectral Data File"):
        technique = ("raman" if "raman" in lower or "raman" in str(name).lower()
                     else "ftir" if "infrared" in lower or "_ir" in str(name).lower()
                     else "other")
        candidates.append(_candidate("nicolet_spa", technique, 0.99,
                                     ["扩展名 .spa", "OMNIC Spectral Data File 标识"]))
    if suffix in (".jdx", ".dx", ".jcm") and "##jcamp-dx=" in lower:
        technique = ("ftir" if "infrared spectrum" in lower else
                     "raman" if "raman spectrum" in lower else "other")
        candidates.append(_candidate("jcamp_dx", technique, 0.99,
                                     ["JCAMP-DX 头与数据类型标识", "扩展名 %s" % suffix]))
    if suffix == ".dta" and "explain" in lower and (
            "zcurve" in lower or "tag\teispot" in lower):
        candidates.append(_candidate("gamry_dta", "eis", 0.99,
                                     ["Gamry EXPLAIN 与 ZCURVE/TAG 标记", "扩展名 .dta"]))
    if suffix == ".txt" and "a.c. impedance" in lower and (
            "instrument model:  chi" in lower or "freq/hz, z'" in lower):
        candidates.append(_candidate("chi_bin_txt", "eis", 0.98,
                                     ["CHI 阻抗标题与列签名", "扩展名 .txt"]))
    if suffix == ".csv" and all(token in lower for token in (
            "datapoint", "cycle index", "step type", "current(a)", "voltage(v)")):
        candidates.append(_candidate("neware_text", "battery_cycle", 0.98,
                                     ["Neware DataPoint/Cycle/Current/Voltage 列签名", "扩展名 .csv"]))
    if suffix == ".csv" and all(token in lower for token in (
            "channel_index", "cycle_index", "test_time_s", "voltage_v")):
        candidates.append(_candidate("land_text", "battery_cycle", 0.97,
                                     ["Landt cycle/time/voltage 列签名", "扩展名 .csv"]))
    if suffix in (".txt", ".csv") and _netzsch_header(lower):
        candidates.append(_candidate("netzsch_text", "dsc", 0.99,
                                     ["NETZSCH #FORMAT 与 ## 列标题", "扩展名 %s" % suffix]))
    for candidate in candidates:
        if candidate["format_id"] in UNIMPLEMENTED_FORMATS:
            candidate["reasons"].append("格式已识别，但目前没有经过真实样本验证的 reader")
        elif candidate["format_id"] in UNAVAILABLE_READERS:
            candidate["reasons"].append(UNAVAILABLE_READERS[candidate["format_id"]])
    return sorted(candidates, key=lambda item: item["confidence"], reverse=True)


def _netzsch_header(text):
    return "#format:" in text and "netzsch" in text and "##temp" in text


def _read_input(path_or_bytes, name):
    if isinstance(path_or_bytes, (bytes, bytearray, memoryview)):
        raw = bytes(path_or_bytes)
        file_name = name or "instrument.dat"
    else:
        path = Path(os.fspath(path_or_bytes))
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise ValueError("无法读取仪器文件：%s" % exc) from exc
        if size <= 0 or size > MAX_INSTRUMENT_BYTES:
            raise ValueError("仪器文件必须非空且不得超过 %d 字节" % MAX_INSTRUMENT_BYTES)
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise ValueError("无法读取仪器文件：%s" % exc) from exc
        file_name = name or path.name
    if not raw:
        raise ValueError("仪器文件不能为空")
    if len(raw) > MAX_INSTRUMENT_BYTES:
        raise ValueError("仪器文件过大：上限为 %d 字节" % MAX_INSTRUMENT_BYTES)
    return raw, file_name


def detect_path(path):
    path = Path(path)
    try:
        size = path.stat().st_size
        if size <= 0 or size > MAX_INSTRUMENT_BYTES:
            raise ValueError("仪器文件必须非空且不得超过 %d 字节" % MAX_INSTRUMENT_BYTES)
        with path.open("rb") as stream:
            head = stream.read(DETECTION_BYTES)
    except OSError as exc:
        raise ValueError("无法读取仪器文件：%s" % exc) from exc
    return detect(path.name, head, size)


def read(path_or_bytes, name, format_id=None):
    raw, file_name = _read_input(path_or_bytes, name)
    candidates = detect(file_name, raw[:DETECTION_BYTES], len(raw))
    if format_id is None:
        if not candidates:
            tried = "、".join(sorted(READERS))
            raise ValueError("无法识别为已支持的仪器格式：%s；已尝试 %s" % (file_name, tried))
        format_id = candidates[0]["format_id"]
    if not any(candidate["format_id"] == format_id for candidate in candidates):
        if format_id in UNIMPLEMENTED_FORMATS:
            raise ValueError("文件内容与指定格式 %s 不匹配" % format_id)
        tried = "、".join(sorted(READERS))
        raise ValueError("无法识别为已支持的仪器格式：%s；已尝试 %s" % (file_name, tried))
    reader = READERS.get(format_id)
    if reader is None:
        if format_id in UNAVAILABLE_READERS:
            raise ValueError(UNAVAILABLE_READERS[format_id])
        if format_id in UNIMPLEMENTED_FORMATS:
            raise ValueError("已识别 %s，但该格式尚无经过真实样本验证的 reader" % format_id)
        tried = "、".join(sorted(READERS))
        raise ValueError("无法识别为已支持的仪器格式：%s；已尝试 %s" % (file_name, tried))
    try:
        return reader[0](raw, file_name)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("%s 解析失败：%s" % (format_id, exc)) from exc


# --- Appended readers: OMNIC SPA, JCAMP-DX, CHI CV/LSV/i-t text ---
_load_reader("nicolet_spa", "nicolet_spa", "ftir")
_load_reader("jcamp_dx", "jcamp_dx", "ftir")
chi_text_cv = _load_reader("chi_text_cv", "chi_text_cv", "cv")
UNIMPLEMENTED_FORMATS.pop("nicolet_spa", None)
UNIMPLEMENTED_FORMATS.pop("jcamp_dx", None)
_detect_base = detect


def detect(name, head_bytes, size):
    candidates = _detect_base(name, head_bytes, size)
    suffix = Path(str(name or "")).suffix.lower()
    if chi_text_cv is not None and suffix in (".txt", ".csv"):
        text = head_bytes[:DETECTION_BYTES].decode("latin-1", "replace")
        title = chi_text_cv.title_of(text)
        if title in chi_text_cv.TECHNIQUES and "instrument model:  chi" in text.lower():
            candidates.append(_candidate(
                "chi_text_cv", chi_text_cv.TECHNIQUES[title][0], 0.98,
                ["CHI 文本导出标题 %s 与 Instrument Model 标识" % text.splitlines()[1].strip(),
                 "扩展名 %s" % suffix]))
            candidates.sort(key=lambda item: item["confidence"], reverse=True)
    return candidates


# --- Self-registering readers ---
# A module in readers/ whose file name equals its FORMAT_ID and which defines
# TECHNIQUE plus detect_candidate(name, head_bytes, suffix, lower) -> None or
# (technique, confidence, reasons) is registered here without editing this file.
_PLUGINS = []
for _path in sorted(Path(__file__).with_name("readers").glob("*.py")):
    _stem = _path.stem
    if _stem.startswith("_") or _stem in _LOADED_MODULES:
        continue
    try:
        _source = _path.read_text(encoding="utf-8")
    except OSError:
        continue
    if "FORMAT_ID" not in _source or "def detect_candidate" not in _source:
        continue
    _module = _load_reader(_stem, _stem, "other")
    if _module is None:
        continue
    if getattr(_module, "FORMAT_ID", None) != _stem:
        READERS.pop(_stem, None)
        UNAVAILABLE_READERS[_stem] = "%s reader 的 FORMAT_ID 与文件名不一致" % _stem
        continue
    READERS[_stem] = (_module.read, _module.TECHNIQUE)
    UNIMPLEMENTED_FORMATS.pop(_stem, None)
    _PLUGINS.append((_stem, _module))
_detect_before_plugins = detect


def detect(name, head_bytes, size):
    candidates = _detect_before_plugins(name, head_bytes, size)
    if not _PLUGINS:
        return candidates
    head = head_bytes[:DETECTION_BYTES]
    suffix = Path(str(name or "")).suffix.lower()
    lower = head.decode("latin-1", "replace").lower()
    for format_id, module in _PLUGINS:
        hit = module.detect_candidate(str(name or ""), head, suffix, lower)
        if hit:
            technique, confidence, reasons = hit
            candidates.append(_candidate(format_id, technique, confidence, list(reasons)))
    return sorted(candidates, key=lambda item: item["confidence"], reverse=True)
