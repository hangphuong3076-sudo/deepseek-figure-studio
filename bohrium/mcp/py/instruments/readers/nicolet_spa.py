import datetime
import re
import struct

from ..dataset import make_dataset


FORMAT_ID = "nicolet_spa"
# OMNIC header codes; meanings cross-checked against the sample history text
# ("%Transmission", "as Raman intensity").
X_UNITS = {1: ("wavenumber", "cm⁻¹"), 2: ("data_point", ""), 3: ("wavelength", "nm"),
           4: ("wavelength", "µm"), 32: ("raman_shift", "cm⁻¹")}
Y_UNITS = {17: ("absorbance", ""), 16: ("transmittance", "%"), 11: ("reflectance", "%"),
           12: ("log_1_over_r", ""), 20: ("kubelka_munk", ""), 21: ("reflectance", ""),
           22: ("detector_signal", "V"), 26: ("photoacoustic", ""), 31: ("intensity", "")}


def _sections(raw):
    if len(raw) < 304:
        raise ValueError("SPA 文件过短")
    count = struct.unpack_from("<H", raw, 294)[0]
    if count <= 0 or 304 + 16 * count > len(raw):
        raise ValueError("SPA 目录表无效")
    out = []
    for index in range(count):
        pos = 304 + 16 * index
        offset, size = struct.unpack_from("<II", raw, pos + 2)
        if offset + size > len(raw):
            raise ValueError("SPA 数据段越界")
        out.append((raw[pos], offset, size))
    return out


def read(raw, name):
    if not raw.startswith(b"Spectral Data File"):
        raise ValueError("缺少 OMNIC Spectral Data File 标识")
    sections = _sections(raw)
    header = next(((o, s) for key, o, s in sections if key == 2), None)
    data = next(((o, s) for key, o, s in sections if key == 3), None)
    if header is None or data is None or header[1] < 24:
        raise ValueError("SPA 缺少谱图头或强度数据段")
    offset = header[0]
    npoints = struct.unpack_from("<I", raw, offset + 4)[0]
    x_code, y_code = raw[offset + 8], raw[offset + 12]
    first_x, last_x = struct.unpack_from("<ff", raw, offset + 16)
    if npoints < 2 or npoints * 4 > data[1]:
        raise ValueError("SPA 点数与强度数据段长度不一致")
    values = struct.unpack_from("<%df" % npoints, raw, data[0])
    step = (last_x - first_x) / (npoints - 1)
    rows = [[first_x + i * step, y] for i, y in enumerate(values)]
    x_quantity, x_unit = X_UNITS.get(x_code, ("x", ""))
    y_quantity, y_unit = Y_UNITS.get(y_code, ("intensity", ""))
    technique = "raman" if x_code == 32 or y_code == 31 else "ftir"
    title = raw[30:286].split(b"\0", 1)[0].decode("latin-1").strip()
    acquisition = {"x_unit_code": x_code, "y_unit_code": y_code,
                   "first_x": first_x, "last_x": last_x}
    if header[1] >= 40:
        acquisition["scans"] = struct.unpack_from("<I", raw, offset + 36)[0]
    stamp = struct.unpack_from("<I", raw, 296)[0]
    if stamp:
        acquisition["acquired_at"] = (datetime.datetime(1899, 12, 31)
                                      + datetime.timedelta(seconds=stamp)).isoformat()
    history = next((raw[o:o + s] for key, o, s in sections if key == 27), b"")
    if history:
        acquisition["history"] = re.sub(r"\s+", " ", history.split(b"\0", 1)[0]
                                        .decode("latin-1")).strip()
    warnings = ["x 轴按 OMNIC 头中的首末值与点数线性重建。"]
    if x_code not in X_UNITS or y_code not in Y_UNITS:
        warnings.append("未识别的 OMNIC 单位代码：x=%d, y=%d" % (x_code, y_code))
    return make_dataset(FORMAT_ID, technique, name, raw, [{
        "id": "spectrum", "label": title or "spectrum",
        "columns": [
            {"name": "%s (%s)" % (x_quantity, x_unit) if x_unit else x_quantity,
             "quantity": x_quantity, "unit": x_unit, "role": "x"},
            {"name": "%s (%s)" % (y_quantity, y_unit) if y_unit else y_quantity,
             "quantity": y_quantity, "unit": y_unit, "role": "y"},
        ],
        "rows": rows,
    }], instrument={"vendor": "Thermo Nicolet", "software": "OMNIC"},
       acquisition={"title": title, **acquisition}, warnings=warnings)
