"""EDAX TEAM/Genesis .spc single EDS spectrum (little-endian fixed header).

Header offsets used (EDAX SPC v0.61/0.70 layout, cross-checked against an
independent reader on public files): fVersion f32@0, collect date i16/i8/i8@16,
time min/hour@20/21, sec@23, dataStart i32@28, numPts i16@32, evPerChan i32@384,
startEnergy f32@448 (keV), liveTime f32@456, tilt f32@460, takeoff f32@464,
detReso f32@472, azimuth f32@508, elevation f32@512, kV f32@532,
numElem i16@638, atomic numbers 48*u16@640; counts int32 from dataStart.
"""
import math
import struct

import numpy as np

from ..dataset import make_dataset


FORMAT_ID = "edax_spc"
TECHNIQUE = "eds"

_VERSIONS = (0.6, 0.61, 0.7)
_SYMBOLS = (
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn "
    "Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce "
    "Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn "
    "Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf").split()


def _header_ok(raw):
    if len(raw) < 642:
        return False
    version = struct.unpack_from("<f", raw, 0)[0]
    data_start = struct.unpack_from("<i", raw, 28)[0]
    points = struct.unpack_from("<h", raw, 32)[0]
    ev_per_channel = struct.unpack_from("<i", raw, 384)[0]
    return (math.isfinite(version) and any(abs(version - v) < 1e-4 for v in _VERSIONS)
            and data_start == 3840 and 0 < points <= 4096 and 0 < ev_per_channel <= 1000)


def detect_candidate(name, head_bytes, suffix, lower):
    if suffix == ".spc" and _header_ok(head_bytes):
        return TECHNIQUE, 0.95, ["EDAX SPC 定长文件头（版本 0.6x/0.70、dataStart=3840、evPerChan）",
                                 "扩展名 .spc"]
    return None


def _f32(raw, offset):
    value = struct.unpack_from("<f", raw, offset)[0]
    return float(value) if math.isfinite(value) else None


def read(raw, file_name):
    if not _header_ok(raw):
        raise ValueError("不是受支持的 EDAX SPC 文件（需要版本 0.6x/0.70 定长头，dataStart=3840）")
    points = struct.unpack_from("<h", raw, 32)[0]
    if len(raw) < 3840 + 4 * points:
        raise ValueError("EDAX SPC 计数数据被截断")
    counts = np.frombuffer(raw, dtype="<i4", count=points, offset=3840)
    ev_per_channel = struct.unpack_from("<i", raw, 384)[0]
    start = _f32(raw, 448)
    if start is None:
        raise ValueError("EDAX SPC startEnergy 无效")
    energy = start + np.arange(points) * (ev_per_channel / 1000.0)
    warnings = []
    if (counts < 0).any():
        warnings.append("EDAX SPC 含负计数，已原样保留")
    blocks = [{
        "id": "spectrum", "label": "EDS spectrum",
        "columns": [
            {"name": "Energy (keV)", "quantity": "energy", "unit": "keV", "role": "x"},
            {"name": "Counts", "quantity": "counts", "unit": "counts", "role": "y"},
        ],
        "rows": [[float(e), int(c)] for e, c in zip(energy, counts)],
    }]
    acquisition = {
        "energy_per_channel": {"value": ev_per_channel, "unit": "eV"},
        "start_energy": {"value": start, "unit": "keV"},
    }
    for key, offset, unit in (("live_time", 456, "s"), ("beam_energy", 532, "kV"),
                              ("stage_tilt", 460, "deg"), ("takeoff_angle", 464, "deg"),
                              ("detector_resolution", 472, "eV"),
                              ("detector_azimuth", 508, "deg"), ("detector_elevation", 512, "deg")):
        value = _f32(raw, offset)
        if value is not None:
            acquisition[key] = {"value": value, "unit": unit}
    year, day, month, minute, hour = struct.unpack_from("<hbbbb", raw, 16)
    second = raw[23]
    if 1980 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31:
        acquisition["date"] = "%04d-%02d-%02d" % (year, month, day)
        if 0 <= hour < 24 and 0 <= minute < 60 and second < 60:
            acquisition["time"] = "%02d:%02d:%02d" % (hour, minute, second)
    count = struct.unpack_from("<h", raw, 638)[0]
    if 0 < count <= 48:
        numbers = []
        for number in struct.unpack_from("<%dH" % count, raw, 640):
            if number not in numbers:
                numbers.append(number)
        acquisition["element_atomic_numbers"] = numbers
        acquisition["elements"] = [_SYMBOLS[n - 1] if 0 < n <= len(_SYMBOLS) else str(n)
                                   for n in numbers]
    elif count:
        warnings.append("EDAX SPC numElem=%d 超出 0—48，未读取元素表" % count)
    version = round(struct.unpack_from("<f", raw, 0)[0], 2)
    return make_dataset(FORMAT_ID, TECHNIQUE, file_name, raw, blocks,
                        instrument={"vendor": "EDAX", "file_version": "%.2f" % version},
                        acquisition=acquisition, warnings=warnings)
