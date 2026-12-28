"""Rigaku SmartLab Studio .rasx (ZIP: DataN/ProfileN.txt + MesurementConditionsN.xml)."""
import re

from ..archive import open_safe_zip, parse_xml
from ..dataset import make_dataset
from .common import cell, decode_text


FORMAT_ID = "rigaku_rasx"
TECHNIQUE = "xrd"

_PROFILE = re.compile(r"^(Data\d+)/Profile(\d+)\.txt$")
_TWO_THETA = {"twotheta", "2theta", "twothetatheta", "2theta/theta", "twothetaomega",
              "2theta/omega", "twothetachiphi"}


def detect_candidate(name, head_bytes, suffix, lower):
    if not head_bytes.startswith(b"PK\x03\x04"):
        return None
    if re.search(rb"Data\d+/Profile\d+\.txt", head_bytes) or b"MesurementConditions" in head_bytes:
        return ("xrd", 0.98, ["ZIP 容器含 Rigaku DataN/ProfileN.txt 或 MesurementConditions 成员",
                              "扩展名 %s" % (suffix or "（无）")])
    return None


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _child_text(node, path):
    for name in path:
        if node is None:
            return ""
        node = next((child for child in node if _local(child.tag) == name), None)
    return (node.text or "").strip() if node is not None else ""


def _ras_pairs(root):
    pairs = {}
    header = next((child for child in root if _local(child.tag) == "RASHeader"), None)
    for pair in list(header) if header is not None else []:
        values = [(item.text or "").strip() for item in pair]
        if len(values) == 2 and values[0]:
            pairs[values[0]] = values[1]
    return pairs


def _number(text):
    value = cell(text) if text else None
    return value if isinstance(value, float) else None


def _conditions_name(names, folder, index):
    for spelling in ("MesurementConditions", "MeasurementConditions"):
        candidate = "%s/%s%s.xml" % (folder, spelling, index)
        if candidate in names:
            return candidate
    return None


def _read_profile(text, label):
    rows = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith(("#", "*")):
            continue
        fields = [cell(part) for part in line.replace(",", " ").split()]
        if len(fields) < 2 or not all(isinstance(v, float) for v in fields[:2]):
            raise ValueError("RASX %s 第 %d 行不是数值数据" % (label, line_no))
        rows.append(fields[:3])
    if not rows:
        raise ValueError("RASX %s 没有强度数据" % label)
    widths = {len(row) for row in rows}
    if len(widths) != 1:
        raise ValueError("RASX %s 各行列数不一致" % label)
    return rows


def read(raw, file_name):
    blocks, warnings, scans = [], [], []
    instrument = {"vendor": "Rigaku"}
    with open_safe_zip(raw) as archive:
        names = set(archive.namelist())
        profiles = sorted((m.group(1), m.group(2), name) for name in names
                          for m in [_PROFILE.match(name)] if m)
        if not profiles:
            raise ValueError("RASX 容器中没有 DataN/ProfileN.txt")
        for folder, index, name in profiles:
            label = "%s/Profile%s" % (folder, index)
            rows = _read_profile(decode_text(archive.read(name)), label)
            conditions_name = _conditions_name(names, folder, index)
            if conditions_name is None:
                raise ValueError("RASX %s 缺少对应的 MesurementConditions%s.xml" % (label, index))
            root = parse_xml(archive.read(conditions_name))
            scan = {key: _child_text(root, ("ScanInformation", key)) for key in (
                "AxisName", "Mode", "Start", "Stop", "Step", "Speed", "SpeedUnit",
                "PositionUnit", "IntensityUnit", "StartTime", "EndTime", "DataCount")}
            pairs = _ras_pairs(root)
            axis = scan["AxisName"] or pairs.get("*MEAS_SCAN_AXIS_X", "")
            if not axis:
                raise ValueError("RASX %s 未声明扫描轴" % label)
            x_unit = scan["PositionUnit"] or pairs.get("*MEAS_SCAN_UNIT_X", "")
            y_unit = scan["IntensityUnit"] or pairs.get("*MEAS_SCAN_UNIT_Y", "")
            if not y_unit:
                warnings.append("%s 未声明强度单位" % label)
            count = _number(scan["DataCount"])
            if count is not None and int(count) != len(rows):
                warnings.append("%s 数据行数 %d 与 DataCount %d 不一致" % (label, len(rows), int(count)))
            two_theta = axis.replace(" ", "").lower() in _TWO_THETA
            columns = [
                {"name": "%s (%s)" % ("2θ" if two_theta else axis, x_unit or "?"),
                 "quantity": "two_theta" if two_theta else axis.lower(),
                 "unit": x_unit, "role": "x"},
                {"name": "Intensity (%s)" % (y_unit or "?"), "quantity": "intensity",
                 "unit": y_unit, "role": "y"},
            ]
            if len(rows[0]) == 3:
                columns.append({"name": "Column 3（文件未命名）", "quantity": "auxiliary",
                                "unit": "", "role": "aux"})
                warnings.append("%s 第三列未在文件中命名，作为辅助列保留" % label)
            blocks.append({"id": "%s_profile%s" % (folder.lower(), index),
                           "label": "%s %s scan" % (label, axis), "columns": columns, "rows": rows})
            entry = {"profile": label, "axis": axis}
            for key, out, unit in (("Start", "start", x_unit), ("Stop", "stop", x_unit),
                                   ("Step", "step", x_unit), ("Speed", "speed", scan["SpeedUnit"])):
                value = _number(scan[key])
                if value is not None:
                    entry[out] = {"value": value, "unit": unit}
            for key, out in (("Mode", "mode"), ("StartTime", "start_time"), ("EndTime", "end_time")):
                if scan[key]:
                    entry[out] = scan[key]
            scans.append(entry)
            xg = ("HWConfigurations", "XrayGenerator")
            target = _child_text(root, xg + ("TargetName",))
            if target:
                instrument["anode"] = target
            for key, out, unit_key in (("Voltage", "tube_voltage", "VoltageUnit"),
                                       ("Current", "tube_current", "CurrentUnit")):
                value = _number(_child_text(root, xg + (key,)))
                if value is not None:
                    instrument[out] = {"value": value, "unit": _child_text(root, xg + (unit_key,))}
            wave_unit = {"angstrom": "Å"}.get(pairs.get("*HW_XG_WAVE_LENGTH_UNIT", "").lower(),
                                              pairs.get("*HW_XG_WAVE_LENGTH_UNIT", ""))
            for key, out in (("WavelengthKalpha1", "wavelength_alpha1"),
                             ("WavelengthKalpha2", "wavelength_alpha2"),
                             ("WavelengthKbeta", "wavelength_beta")):
                value = _number(_child_text(root, xg + (key,)))
                if value is not None:
                    entry[out] = {"value": value, "unit": wave_unit}
                    if not wave_unit:
                        warnings.append("%s 未声明波长单位" % label)
            sample = _child_text(root, ("GeneralInformation", "SampleName"))
            if sample:
                entry["sample_name"] = sample
    return make_dataset(FORMAT_ID, TECHNIQUE, file_name, raw, blocks,
                        instrument=instrument, acquisition={"scans": scans},
                        warnings=list(dict.fromkeys(warnings)))
