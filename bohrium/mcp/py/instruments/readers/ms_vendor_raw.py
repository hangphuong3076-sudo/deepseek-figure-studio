"""Recognise proprietary MS containers only to give conversion guidance."""
FORMAT_ID = "ms_vendor_raw"
TECHNIQUE = "ms"
MESSAGE = ('暂不读取 Thermo/Waters .raw、Bruker .d 或 SCIEX .wiff 原生质谱；'
           '请用 ProteoWizard msconvert 转换为 mzML（--mzML）。'
           '需要质心峰时使用 --filter "peakPicking true 1-"，供应商 peakPicking 应放在过滤器首位；'
           '也可保留 profile 并在导入后确认质心化参数。')


def detect_candidate(name, head_bytes, suffix, lower):
    # Bruker XRD .raw already has an independently validated reader.
    if suffix == ".raw" and head_bytes.startswith((b"RAW1", b"RAW2", b"RAW3", b"RAW4", b"RAW ")):
        return None
    if suffix in (".raw", ".d", ".wiff", ".wiff2"):
        return TECHNIQUE, .5, ["疑似供应商质谱容器扩展名；需要 msconvert 转换"]
    if suffix == ".zip" and (".d." in name.lower() or ".raw." in name.lower()):
        return TECHNIQUE, .4, ["疑似供应商质谱目录的 ZIP；需要 msconvert 转换"]
    return None


def read(raw, file_name):
    raise ValueError(MESSAGE)
