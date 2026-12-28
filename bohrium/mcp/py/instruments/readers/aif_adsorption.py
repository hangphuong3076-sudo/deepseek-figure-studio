import math
import shlex

from ..dataset import make_dataset


_FIELDS = {
    "pressure": ("Pressure", "pressure"),
    "p0": ("Saturation Pressure", "saturation_pressure"),
    "amount": ("Amount Adsorbed", "adsorbed_amount"),
    "enthalpy": ("Adsorption Enthalpy", "adsorption_enthalpy"),
}


def _value(value):
    tokens = shlex.split(value, posix=True)
    return tokens[0] if len(tokens) == 1 else value.strip()


def read(raw, file_name):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("AIF 文件必须使用 UTF-8 编码") from exc
    metadata = {}
    loops = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        index += 1
        if not line or line.startswith("#"):
            continue
        if line.lower() == "loop_":
            headers = []
            while index < len(lines) and lines[index].strip().startswith("_"):
                headers.append(lines[index].strip().split()[0].lower())
                index += 1
            if not headers:
                raise ValueError("AIF loop_ 缺少列定义")
            tokens = []
            while index < len(lines):
                line = lines[index].strip()
                if not line or line.startswith("#") or line.lower().startswith(("loop_", "data_")):
                    if tokens and len(tokens) % len(headers):
                        raise ValueError("AIF loop_ 数据列数不完整")
                    break
                tokens.extend(shlex.split(line, comments=True))
                index += 1
            if len(tokens) % len(headers):
                raise ValueError("AIF loop_ 数据列数与表头不匹配")
            loops.append((headers, [tokens[i:i + len(headers)]
                                    for i in range(0, len(tokens), len(headers))]))
            continue
        if line.startswith("_"):
            parts = line.split(None, 1)
            if len(parts) == 2:
                metadata[parts[0].lower()] = _value(parts[1])
    pressure_unit = metadata.get("_units_pressure", "")
    loading_unit = metadata.get("_units_loading", "")
    blocks = []
    for loop_index, (headers, values) in enumerate(loops):
        pressure_index = next((i for i, header in enumerate(headers)
                               if header.endswith("_pressure")), None)
        if pressure_index is None:
            continue
        kind = "desorption" if "desorp" in headers[pressure_index] else "adsorption"
        columns = []
        for i, header in enumerate(headers):
            suffix = header.rsplit("_", 1)[-1]
            label, quantity = _FIELDS.get(suffix, (header.lstrip("_"), header.lstrip("_").replace("_", " ")))
            unit = pressure_unit if suffix == "pressure" else (
                loading_unit if suffix == "amount" else "")
            role = "x" if i == pressure_index else (
                "aux" if suffix == "p0" else "y")
            columns.append({
                "name": label + (" (" + unit + ")" if unit else ""),
                "quantity": quantity, "unit": unit, "role": role,
            })
        rows = []
        for row in values:
            parsed = []
            for value in row:
                try:
                    number = float(value)
                except ValueError:
                    parsed.append(value)
                else:
                    if not math.isfinite(number):
                        raise ValueError("AIF 数据包含非有限数值")
                    parsed.append(number)
            rows.append(parsed)
        if rows:
            blocks.append({"id": "%s-%d" % (kind, len(blocks) + 1),
                           "label": kind.title() + " isotherm",
                           "columns": columns, "rows": rows})
    if not blocks:
        raise ValueError("AIF 文件没有可绘制的 adsorption/desorption pressure loop")
    acquisition = {}
    for key, name, unit_key in (
            ("_exptl_temperature", "temperature", "_units_temperature"),
            ("_adsnt_degas_temperature", "degas_temperature", "_units_temperature"),
            ("_adsnt_sample_mass", "sample_mass", "_units_mass")):
        if key in metadata:
            try:
                acquisition[name] = {
                    "value": float(metadata[key]), "unit": metadata.get(unit_key, "")}
            except ValueError:
                pass
    if "_exptl_adsorptive" in metadata:
        acquisition["adsorptive"] = {"value": metadata["_exptl_adsorptive"], "unit": ""}
    instrument = {}
    if "_exptl_instrument" in metadata:
        instrument["model"] = metadata["_exptl_instrument"]
    return make_dataset("aif_adsorption", "bet", file_name, raw, blocks,
                        instrument=instrument, acquisition=acquisition)
