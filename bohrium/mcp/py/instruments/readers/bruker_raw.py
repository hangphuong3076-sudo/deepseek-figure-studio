"""Bruker/Siemens DIFFRAC binary .raw (RAW1.01 and RAW4.00).

Layout facts follow the DIFFRAC plus file-exchange description as summarised
by the public xylib documentation; this module is an independent clean
implementation verified byte-by-byte on public Zenodo samples.  Old ``RAW ``
(v1) and ``RAW2`` files are recognised but rejected because no genuine
public sample was available to verify them.
"""
import math
import struct

from ..dataset import make_dataset


FORMAT_ID = "bruker_raw"
TECHNIQUE = "xrd"

_COUPLED = ("Locked Coupled", "Unlocked Coupled")


def detect_candidate(name, head_bytes, suffix, lower):
    if head_bytes.startswith(b"RAW1.01\x00"):
        return ("xrd", 0.98, ["Bruker DIFFRAC RAW1.01 文件头", "扩展名 %s" % (suffix or "（无）")])
    if head_bytes.startswith(b"RAW4.00\x00"):
        return ("xrd", 0.98, ["Bruker DIFFRAC RAW4.00 文件头", "扩展名 %s" % (suffix or "（无）")])
    if (suffix == ".raw" and head_bytes[:4] in (b"RAW ", b"RAW2") and len(head_bytes) >= 8
            and not head_bytes[4:8].isascii()):
        return ("xrd", 0.6, ["旧版 Bruker RAW v1/v2 文件头（尚未用真实样本验证，读取会被拒绝）"])
    return None


def _need(raw, offset, size, label):
    if offset < 0 or size < 0 or offset + size > len(raw):
        raise ValueError("Bruker RAW 文件被截断：%s" % label)


def _u32(raw, offset, label):
    _need(raw, offset, 4, label)
    return struct.unpack_from("<I", raw, offset)[0]


def _real(raw, offset, fmt, label):
    _need(raw, offset, struct.calcsize(fmt), label)
    value = struct.unpack_from(fmt, raw, offset)[0]
    if not math.isfinite(value):
        raise ValueError("Bruker RAW 字段不是有限数：%s" % label)
    return value


def _text(raw, start, end):
    return raw[start:end].split(b"\x00", 1)[0].decode("latin-1").strip()


def _intensities(raw, offset, steps, datum_size, label):
    if datum_size != 4:
        raise ValueError("Bruker RAW 数据点宽度 %d 字节不受支持（只支持 float32）" % datum_size)
    if steps < 1:
        raise ValueError("Bruker RAW 扫描没有数据点：%s" % label)
    _need(raw, offset, 4 * steps, label + " 强度数据")
    values = struct.unpack_from("<%df" % steps, raw, offset)
    if not all(math.isfinite(v) for v in values):
        raise ValueError("Bruker RAW 强度含非有限数：%s" % label)
    return values


def _ranges_v101(raw, header, warnings):
    _need(raw, 0, 712, "RAW1.01 文件头")
    count = _u32(raw, 12, "range 数")
    if count < 1:
        raise ValueError("RAW1.01 文件没有扫描段")
    status = _u32(raw, 8, "文件状态")
    header.update({
        "date": _text(raw, 16, 26), "time": _text(raw, 26, 36),
        "user": _text(raw, 36, 108), "site": _text(raw, 108, 326),
        "sample_id": _text(raw, 326, 386), "comment": _text(raw, 386, 546),
        "anode": _text(raw, 608, 612),
        "wavelength_average": _real(raw, 616, "<d", "Kα 平均波长"),
        "wavelength_alpha1": _real(raw, 624, "<d", "Kα1 波长"),
        "wavelength_alpha2": _real(raw, 632, "<d", "Kα2 波长"),
        "wavelength_beta": _real(raw, 640, "<d", "Kβ 波长"),
        "alpha2_alpha1_ratio": _real(raw, 648, "<d", "Kα2/Kα1 比"),
    })
    if status != 1:
        warnings.append("RAW1.01 文件状态码为 %d（1 = 测量完成），数据可能不完整" % status)
    offset = 712
    ranges = []
    for index in range(count):
        label = "range %d" % (index + 1)
        header_len = _u32(raw, offset, label + " 头长度")
        steps = _u32(raw, offset + 4, label + " 点数")
        if header_len != 304:
            raise ValueError("RAW1.01 range 头长度 %d 不受支持（应为 304）" % header_len)
        _need(raw, offset, header_len, label + " 头")
        supplementary = _u32(raw, offset + 256, label + " 附加头长度")
        data_offset = offset + header_len + supplementary
        _need(raw, offset + header_len, supplementary, label + " 附加头")
        psd = supplementary >= 8 and _u32(raw, offset + header_len, label + " 附加头类型") == 110
        ranges.append({
            "scan_type": "2Theta",
            "start": _real(raw, offset + 16, "<d", label + " 2θ 起点"),
            "start_theta": _real(raw, offset + 8, "<d", label + " θ 起点"),
            "step": _real(raw, offset + 176, "<d", label + " 步长"),
            "steps": steps,
            "time_per_step": _real(raw, offset + 192, "<f", label + " 每步时间"),
            "used_wavelength": _real(raw, offset + 240, "<d", label + " 使用波长"),
            "psd": psd,
            "y": _intensities(raw, data_offset, steps, 4, label),
        })
        offset = data_offset + 4 * steps
    if offset != len(raw):
        raise ValueError("RAW1.01 扫描段之后有 %d 字节无法解释的数据" % (len(raw) - offset))
    return ranges


def _ranges_v4(raw, header, warnings):
    _need(raw, 0, 61, "RAW4.00 文件头")
    header.update({"date": _text(raw, 12, 24), "time": _text(raw, 24, 34)})
    offset = 61
    guard = 0
    while True:
        kind = _u32(raw, offset, "全局段类型")
        if kind in (0, 160):
            break
        length = _u32(raw, offset + 4, "全局段长度")
        if length < 8:
            raise ValueError("RAW4.00 全局段长度无效")
        _need(raw, offset, length, "全局段")
        if kind == 10 and length >= 36:
            key = _text(raw, offset + 12, offset + 36)
            if key:
                header.setdefault("varinfo", {})[key] = _text(raw, offset + 36, offset + length)
        elif kind == 30:
            if length < 120:
                raise ValueError("RAW4.00 硬件配置段过短")
            header.update({
                "wavelength_average": _real(raw, offset + 72, "<d", "Kα 平均波长"),
                "wavelength_alpha1": _real(raw, offset + 80, "<d", "Kα1 波长"),
                "wavelength_alpha2": _real(raw, offset + 88, "<d", "Kα2 波长"),
                "wavelength_beta": _real(raw, offset + 96, "<d", "Kβ 波长"),
                "alpha2_alpha1_ratio": _real(raw, offset + 104, "<d", "Kα2/Kα1 比"),
                "anode": _text(raw, offset + 116, offset + 120),
            })
        offset += length
        guard += 1
        if guard > 10000:
            raise ValueError("RAW4.00 全局段链无效")
    varinfo = header.get("varinfo", {})
    header["sample_id"] = varinfo.get("SAMPLEID", "")
    ranges = []
    while offset < len(raw):
        label = "range %d" % (len(ranges) + 1)
        kind = _u32(raw, offset, label + " 类型")
        if kind not in (0, 160):
            raise ValueError("RAW4.00 range 类型 %d 不受支持" % kind)
        _need(raw, offset, 160, label + " 头")
        steps = _u32(raw, offset + 88, label + " 点数")
        datum_size = _u32(raw, offset + 136, label + " 数据点宽度")
        extra = _u32(raw, offset + 140, label + " 附加头长度")
        _need(raw, offset + 160, extra, label + " 附加头")
        cursor, end = offset + 160, offset + 160 + extra
        drives = {}
        psd = False
        while cursor < end:
            sub_kind = _u32(raw, cursor, label + " 附加段类型")
            sub_len = _u32(raw, cursor + 4, label + " 附加段长度")
            if sub_len < 8 or cursor + sub_len > end:
                raise ValueError("RAW4.00 range 附加段边界无效")
            if sub_kind == 300:
                raise ValueError("RAW4.00 HRXRD（type 300）附加段不受支持")
            psd = psd or sub_kind == 110
            if sub_kind == 50 and sub_len >= 64:
                drives[_text(raw, cursor + 12, cursor + 36)] = _real(raw, cursor + 56, "<d", "驱动起点")
            cursor += sub_len
        ranges.append({
            "scan_type": _text(raw, offset + 32, offset + 56),
            "start": _real(raw, offset + 72, "<d", label + " 起点"),
            "step": _real(raw, offset + 80, "<d", label + " 步长"),
            "steps": steps,
            "time_per_step": _real(raw, offset + 92, "<f", label + " 每步时间"),
            "used_wavelength": _real(raw, offset + 112, "<d", label + " 使用波长"),
            "drives": drives,
            "psd": psd,
            "y": _intensities(raw, end, steps, datum_size, label),
        })
        offset = end + datum_size * steps
    if not ranges:
        raise ValueError("RAW4.00 文件没有扫描段")
    return ranges


def read(raw, file_name):
    if raw.startswith(b"RAW1.01\x00"):
        version, parse = "RAW1.01", _ranges_v101
    elif raw.startswith(b"RAW4.00\x00"):
        version, parse = "RAW4.00", _ranges_v4
    elif raw[:4] in (b"RAW ", b"RAW2"):
        raise ValueError("旧版 Bruker RAW v1/v2 尚无经过真实样本验证的解析，暂不支持")
    else:
        raise ValueError("缺少 Bruker DIFFRAC RAW1.01/RAW4.00 文件头")
    header, warnings = {}, []
    ranges = parse(raw, header, warnings)
    blocks = []
    for index, scan in enumerate(ranges):
        coupled = scan["scan_type"] in _COUPLED or scan["scan_type"] == "2Theta"
        if coupled:
            x_col = {"name": "2θ (deg)", "quantity": "two_theta", "unit": "deg", "role": "x"}
        else:
            x_col = {"name": "%s 扫描角 (deg)" % scan["scan_type"], "quantity": "scan_angle",
                     "unit": "deg", "role": "x"}
            warnings.append("range %d 扫描类型为 %s，不是耦合 2θ 扫描；x 轴按文件起点/步长标为扫描角"
                            % (index + 1, scan["scan_type"] or "未知"))
        rows = [[scan["start"] + i * scan["step"], value] for i, value in enumerate(scan["y"])]
        blocks.append({
            "id": "range%d" % (index + 1),
            "label": "Range %d (%s)" % (index + 1, scan["scan_type"] or "scan"),
            "columns": [x_col, {"name": "Intensity (counts)", "quantity": "intensity",
                                "unit": "counts", "role": "y"}],
            "rows": rows,
        })
    acquisition = {
        "format_version": version,
        "ranges": [{"scan_type": s["scan_type"],
                    "start": {"value": s["start"], "unit": "deg"},
                    "step": {"value": s["step"], "unit": "deg"},
                    "points": s["steps"],
                    "time_per_step": {"value": s["time_per_step"], "unit": "s"},
                    "used_wavelength": {"value": s["used_wavelength"], "unit": "Å"},
                    **({"drive_start": {k: {"value": v, "unit": "deg"} for k, v in s["drives"].items()}}
                       if s.get("drives") else {})}
                   for s in ranges],
    }
    for key in ("wavelength_average", "wavelength_alpha1", "wavelength_alpha2", "wavelength_beta"):
        if header.get(key):
            acquisition[key] = {"value": header[key], "unit": "Å"}
    if "alpha2_alpha1_ratio" in header:
        acquisition["alpha2_alpha1_ratio"] = header["alpha2_alpha1_ratio"]
    for key in ("date", "time", "sample_id", "user", "comment"):
        if header.get(key):
            acquisition[key] = header[key]
    if header.get("varinfo"):
        acquisition["varinfo"] = {k: v for k, v in header["varinfo"].items() if v}
    instrument = {"vendor": "Bruker"}
    if header.get("anode"):
        instrument["anode"] = header["anode"]
    if header.get("site"):
        instrument["site"] = header["site"]
    if any(s["psd"] for s in ranges):
        warnings.append("文件含 PSD（type 110）附加段；每步时间为文件存储值，可能是探测器各通道累计时间")
    return make_dataset(FORMAT_ID, TECHNIQUE, file_name, raw, blocks,
                        instrument=instrument, acquisition=acquisition, warnings=warnings)
