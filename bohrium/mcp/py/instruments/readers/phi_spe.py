import re
import struct

import numpy as np

from ..dataset import make_dataset


_LAYOUT = "SS 3.3.3.2"


def _field(lines, name):
    values = [line.split(":", 1)[1].strip() for line in lines
              if line.startswith(name + ":")]
    if len(values) != 1:
        raise ValueError("PHI SPE header requires exactly one " + name)
    return values[0]


def read(raw, file_name):
    boundary = re.search(br"EOFH(?:\r\n|\n|\r)", raw)
    if not raw.startswith((b"SOFH\r\n", b"SOFH\n", b"SOFH\r")) or boundary is None:
        raise ValueError("缺少 PHI SPE SOFH/EOFH 文件头")
    try:
        lines = [line.strip() for line in raw[:boundary.start()].decode("ascii").splitlines() if line.strip()]
    except UnicodeDecodeError as exc:
        raise ValueError("PHI SPE ASCII 文件头无效") from exc
    if (_field(lines, "SoftwareVersion") != _LAYOUT
            or _field(lines, "Platform") != "PC"
            or _field(lines, "FileType").upper() != "SPECTRUM"
            or _field(lines, "Technique").upper() != "XPS"):
        raise ValueError("仅支持 PHI VersaProbe 4 SS 3.3.3.2 PC XPS SPECTRUM")
    try:
        regions, areas = int(_field(lines, "NoSpectralReg")), int(_field(lines, "NoSpatialArea"))
    except ValueError as exc:
        raise ValueError("PHI SPE 区域数量无效") from exc
    definitions = [line.split(":", 1)[1].strip().split()
                   for line in lines if line.startswith("SpectralRegDef:")]
    if not 1 <= regions <= 32 or areas != 1 or len(definitions) != regions:
        raise ValueError("PHI SPE 仅支持 1—32 个区域和一个空间区域")
    body = raw[boundary.end():]
    minimum = 4 + 96 * regions
    if len(body) < minimum:
        raise ValueError("PHI SPE 二进制区域头已截断")
    occupied, blocks = [], []
    acquisition_by_region = []
    for index, fields in enumerate(definitions):
        if len(fields) < 12:
            raise ValueError("PHI SPE SpectralRegDef 字段不足")
        try:
            points = int(fields[4])
            step, start, stop, dwell, pass_energy = map(
                float, (fields[5], fields[6], fields[7], fields[-3], fields[-2]))
            words = struct.unpack_from("<24I", body, 4 + 96 * index)
        except (ValueError, struct.error) as exc:
            raise ValueError("PHI SPE 区域定义无效") from exc
        if (points < 1 or points > 100000 or not np.isfinite(
                [step, start, stop, dwell, pass_energy]).all() or step == 0):
            raise ValueError("PHI SPE 能量轴或采集参数无效")
        if points != words[8] or words[9] < 1 or words[9] > 10000:
            raise ValueError("PHI SPE 二进制维度与区域定义不匹配")
        if not np.isclose(start + (points - 1) * step, stop, rtol=1e-8, atol=1e-8):
            raise ValueError("PHI SPE start/stop/step 不一致")
        total = points * words[9]
        binary_size, binary_start = words[22], words[23]
        if binary_size % total:
            raise ValueError("PHI SPE binary length 不包含完整扫描")
        item_size = binary_size // total
        binary_end = binary_start + binary_size
        if item_size not in (4, 8) or binary_start < minimum or binary_end > len(body):
            raise ValueError("PHI SPE 二进制数据范围无效")
        occupied.append((binary_start, binary_end))
        dtype = np.dtype("<f4" if item_size == 4 else "<f8")
        counts = np.frombuffer(body, dtype=dtype, count=total, offset=binary_start)
        counts = counts.reshape(words[9], points).T
        if not np.isfinite(counts).all():
            raise ValueError("PHI SPE 强度包含非有限值")
        energy = start + step * np.arange(points, dtype=float)
        columns = [
            {"name": "Energy (eV)", "quantity": "energy", "unit": "eV", "role": "x"},
        ] + [{
            "name": "Counts Scan %d (counts/s)" % (scan + 1),
            "quantity": "counts", "unit": "counts/s", "role": "y",
        } for scan in range(words[9])]
        rows = np.column_stack((energy, counts)).tolist()
        blocks.append({"id": "region-%d" % (index + 1),
                       "label": fields[2], "columns": columns, "rows": rows,
                       "acquisition": {"scans": words[9], "dwell_s": dwell,
                                       "pass_energy": pass_energy, "step_ev": abs(step)}})
        acquisition_by_region.append((dwell, pass_energy, words[9]))
    ordered = sorted(occupied)
    if any(ordered[i][1] > ordered[i + 1][0] for i in range(len(ordered) - 1)):
        raise ValueError("PHI SPE 二进制区域相互重叠")
    acquisition = {}
    if len(set(acquisition_by_region)) == 1:
        dwell, pass_energy, scans = acquisition_by_region[0]
        acquisition = {
            "dwell_time": {"value": dwell, "unit": "s"},
            "pass_energy": {"value": pass_energy, "unit": "eV"},
            "number_of_scans": {"value": scans, "unit": "1"},
        }
    instrument = {
        "vendor": _field(lines, "Institution"),
        "model": _field(lines, "InstrumentModel"),
        "software": _field(lines, "SoftwareVersion"),
    }
    warnings = ["PHI SPE 文件将 XPS 轴定义为 Energy；EnergyReference 未声明 binding/kinetic 类型"]
    xray = _field(lines, "XraySource").split()
    if len(xray) >= 2:
        try:
            acquisition["source_energy"] = {"value": float(xray[1]), "unit": "eV"}
        except ValueError:
            pass
    return make_dataset("phi_spe", "xps", file_name, raw, blocks,
                        instrument=instrument, acquisition=acquisition, warnings=warnings)
