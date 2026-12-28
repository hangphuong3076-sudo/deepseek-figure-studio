"""Bruker OPUS binary spectra (.0, .1, ...): pure-Python directory/block parser.

Block-type bit fields and the pairing of data blocks with their data-status
parameter blocks follow the public description used by the MIT-licensed
``brukeropus`` project; this is an independent implementation (no code copied)
cross-checked against brukeropus 1.4.3 on its public example file.
"""
import math
import struct

from ..dataset import make_dataset


FORMAT_ID = "bruker_opus"
TECHNIQUE = "ftir"

_MAGIC = b"\x0a\x0a\xfe\xfe"
_KIND = {1: "spectrum", 2: "interferogram", 3: "phase", 4: "absorbance", 5: "transmittance",
         6: "kubelka_munk", 7: "trace", 10: "raman", 11: "emission", 12: "reflectance",
         14: "power", 15: "log_reflectance", 16: "atr", 17: "photoacoustic"}
_LABEL = {1: "Single channel", 2: "Interferogram", 3: "Phase", 4: "Absorbance",
          5: "Transmittance", 6: "Kubelka-Munk", 7: "Trace", 10: "Raman", 11: "Emission",
          12: "Reflectance", 14: "Power", 15: "log(Reflectance)", 16: "ATR", 17: "Photoacoustic"}
_ROLE = {1: "Sample", 2: "Reference"}
_COMPLEX = {1: "real", 2: "imaginary"}
_X_UNITS = {"WN": ("wavenumber", "cm⁻¹"), "MI": ("wavelength", "µm"),
            "PNT": ("point", ""), "MIN": ("time", "min"), "LGW": ("log_wavenumber", "")}
# Result spectra first, then single channels, phases and interferograms.
_ORDER = [4, 5, 12, 10, 11, 16, 6, 15, 17, 14, 7, 1, 3, 2]
_INSTRUMENT_KEYS = {"INS": "model", "SRC": "source", "BMS": "beamsplitter", "DTC": "detector",
                    "APT": "aperture", "LWN": "laser_wavenumber", "VEL": "scanner_velocity"}
_ACQ_KEYS = {"NSS": "sample_scans", "RES": "resolution", "AQM": "acquisition_mode",
             "SNM": "sample_name", "SFM": "sample_form", "CNM": "operator", "APF": "apodization",
             "PHZ": "phase_correction", "ZFF": "zero_filling_factor", "HFW": "high_freq_limit",
             "LFW": "low_freq_limit"}


def _block_type(value):
    value &= 0xFFFFFFFF
    return (value & 0x3, (value >> 2) & 0x3, (value >> 4) & 0x3F, (value >> 10) & 0x7F,
            (value >> 17) & 0x3, (value >> 19) & 0x7)


def _header(raw):
    if len(raw) < 24 or not raw.startswith(_MAGIC):
        raise ValueError("缺少 Bruker OPUS 文件头 0A0AFEFE")
    start, max_blocks, count = struct.unpack_from("<iii", raw, 12)
    if start < 24 or not 1 <= count <= max_blocks <= 4096:
        raise ValueError("OPUS 目录位置或块数无效")
    return start, max_blocks, count


def _directory(raw, partial=False):
    start, max_blocks, count = _header(raw)
    if start + 12 * max_blocks > len(raw):
        if partial:
            return None
        raise ValueError("OPUS 目录被截断")
    entries = []
    for index in range(max_blocks):
        type_int, words, offset = struct.unpack_from("<iii", raw, start + 12 * index)
        if offset <= 0:
            break
        entries.append((_block_type(type_int), offset, 4 * words))
    if len(entries) != count and not partial:
        raise ValueError("OPUS 目录有效块数与文件头不一致")
    return entries


def detect_candidate(name, head_bytes, suffix, lower):
    try:
        _header(head_bytes)
    except ValueError:
        return None
    technique = TECHNIQUE
    entries = _directory(head_bytes, partial=True)
    if entries and any(t[2] == 0 and t[3] % 32 == 10 for t, _, _ in entries):
        technique = "raman"
    return (technique, 0.97, ["Bruker OPUS 文件头 0A0AFEFE 与有效目录", "扩展名 %s" % (suffix or "（无）")])


def _params(block):
    params, pos = {}, 0
    while pos + 4 <= len(block):
        key = block[pos:pos + 3].decode("latin-1")
        if key == "END":
            return params
        if pos + 8 > len(block):
            break
        dtype, words = struct.unpack_from("<hh", block, pos + 4)
        size = 2 * words
        if size < 0 or pos + 8 + size > len(block):
            raise ValueError("OPUS 参数 %s 超出参数块" % key)
        payload = block[pos + 8:pos + 8 + size]
        if dtype == 0 and size >= 4:
            value = struct.unpack_from("<i", payload)[0]
        elif dtype == 1 and size >= 8:
            value = struct.unpack_from("<d", payload)[0]
            value = value if math.isfinite(value) else None
        elif dtype in (2, 3, 4):
            value = payload.split(b"\x00", 1)[0].decode("latin-1").strip()
        else:
            value = None
        params[key] = value
        pos += 8 + size
    raise ValueError("OPUS 参数块缺少 END 结束符")


def read(raw, file_name):
    entries = _directory(raw)
    for block_type, offset, size in entries:
        if size <= 0 or offset + size > len(raw):
            raise ValueError("OPUS 块越出文件范围")
    statuses, data_blocks, general = [], [], {}
    warnings = []
    for block_type, offset, size in entries:
        body = raw[offset:offset + size]
        if block_type[2] == 1:
            statuses.append((block_type, _params(body)))
        elif block_type[2] > 1:
            for key, value in _params(body).items():
                general.setdefault(key, value)
        elif block_type[3] not in (0, 13):
            if block_type[5] in (0, 4):
                data_blocks.append((block_type, body))
            elif block_type[5] == 2:
                warnings.append("OPUS 系列（3D/series）数据块未读取")
    blocks = []
    for block_type, body in data_blocks:
        matches = [p for t, p in statuses if t[:2] == block_type[:2] and t[3:] == block_type[3:]]
        kind = block_type[3] % 32
        label = " ".join(filter(None, (_ROLE.get(block_type[1]), _LABEL.get(kind, "Type %d" % kind),
                                       _COMPLEX.get(block_type[0]) and "(%s)" % _COMPLEX[block_type[0]])))
        if not matches:
            warnings.append("OPUS 数据块 %s 没有对应的数据状态参数块，已跳过" % label)
            continue
        if len(matches) > 1:
            warnings.append("OPUS 数据块 %s 匹配到多个数据状态块，已跳过" % label)
            continue
        params = matches[0]
        npt, dpf = params.get("NPT"), params.get("DPF", 1)
        fxv, lxv = params.get("FXV"), params.get("LXV")
        if not isinstance(npt, int) or npt < 1 or fxv is None or lxv is None:
            raise ValueError("OPUS 数据块 %s 缺少 NPT/FXV/LXV" % label)
        if dpf not in (1, 2):
            raise ValueError("OPUS 数据点格式 DPF=%s 不受支持" % dpf)
        if 4 * npt > len(body):
            raise ValueError("OPUS 数据块 %s 比 NPT=%d 短" % (label, npt))
        offset = len(body) - 4 * npt if block_type[5] == 4 else 0
        values = struct.unpack_from("<%d%s" % (npt, "f" if dpf == 1 else "i"), body, offset)
        csf = params.get("CSF", 1.0)
        if csf is None:
            raise ValueError("OPUS 数据块 %s 的 CSF 无效" % label)
        y = [csf * v if math.isfinite(v) else None for v in values]
        if any(v is None for v in y):
            warnings.append("OPUS 数据块 %s 含非有限值，已置空" % label)
        if csf != 1.0:
            warnings.append("OPUS 数据块 %s 已按文件 CSF=%g 缩放" % (label, csf))
        dxu = str(params.get("DXU") or "").upper()
        x_quantity, x_unit = _X_UNITS.get(dxu, ("x", ""))
        if dxu not in _X_UNITS:
            warnings.append("OPUS 数据块 %s 的 x 单位 DXU=%s 未识别" % (label, dxu or "缺失"))
        span = npt - 1 or 1
        rows = [[fxv * (1 - i / span) + lxv * (i / span), v] for i, v in enumerate(y)]
        key = "%s%s%s%s" % ({1: "sample_", 2: "reference_"}.get(block_type[1], ""), _KIND.get(kind, "t%d" % kind),
                            "_" + _COMPLEX[block_type[0]] if block_type[0] in _COMPLEX else "",
                            "_ch%d" % (block_type[3] // 32 + 1) if block_type[3] >= 32 else "")
        blocks.append(((_ORDER.index(kind) if kind in _ORDER else 99, len(blocks)), {
            "id": key, "label": label,
            "columns": [{"name": "%s (%s)" % (x_quantity, x_unit) if x_unit else x_quantity,
                         "quantity": x_quantity, "unit": x_unit, "role": "x"},
                        {"name": label, "quantity": _KIND.get(kind, "intensity"),
                         "unit": "", "role": "y"}],
            "rows": rows,
            "meta": {"npt": npt, "fxv": fxv, "lxv": lxv, "dxu": dxu, "dpf": dpf, "csf": csf,
                     "date": params.get("DAT"), "time": params.get("TIM")},
        }))
    if not blocks:
        raise ValueError("OPUS 文件没有可读取的一维数据块")
    blocks.sort(key=lambda item: item[0])
    ordered = [block for _, block in blocks]
    technique = "raman" if any(b["columns"][1]["quantity"] == "raman" for b in ordered) else TECHNIQUE
    instrument = {"vendor": "Bruker"}
    for key, out in _INSTRUMENT_KEYS.items():
        if general.get(key) not in (None, ""):
            instrument[out] = general[key]
    acquisition = {out: general[key] for key, out in _ACQ_KEYS.items()
                   if general.get(key) not in (None, "")}
    if "laser_wavenumber" in instrument:
        instrument["laser_wavenumber"] = {"value": instrument["laser_wavenumber"], "unit": "cm⁻¹"}
    if len({b["id"] for b in ordered}) != len(ordered):
        for index, block in enumerate(ordered):
            block["id"] = "%s_%d" % (block["id"], index + 1)
    acquisition["data_blocks"] = {b["id"]: {k: v for k, v in b.pop("meta").items() if v is not None}
                                  for b in ordered}
    warnings.append("OPUS y 值未声明物理单位（单通道/干涉图为任意单位）")
    return make_dataset(FORMAT_ID, technique, file_name, raw, ordered,
                        instrument=instrument, acquisition=acquisition, warnings=warnings)
