from ..dataset import make_dataset
from .common import cell, decode_text


def read(raw, file_name):
    text = decode_text(raw)
    lines = text.splitlines()
    if not lines or lines[0].strip().upper() != "#FORMAT      : EMSA/MAS SPECTRAL DATA FILE":
        raise ValueError("缺少 EMSA/MAS 光谱文件标识")
    metadata = {}
    values = []
    in_data = False
    for line in lines[1:]:
        if not in_data:
            if line.lstrip().upper().startswith("#SPECTRUM"):
                in_data = True
            elif line.startswith("#") and ":" in line:
                key, value = line[1:].split(":", 1)
                metadata[key.strip().upper().split()[0]] = value.strip()
        else:
            if line.startswith("#"):
                if line.lstrip().upper().startswith("#ENDOFDATA"):
                    break
                continue
            for token in line.split(","):
                token = token.strip()
                if token:
                    values.append(float(token))
    count = int(float(metadata["NPOINTS"]))
    if len(values) != count:
        raise ValueError("EMSA 数据点数与 #NPOINTS 不一致")
    offset = float(metadata["OFFSET"])
    step = float(metadata["XPERCHAN"])
    columns = [
        {"name": "Energy (keV)", "quantity": "energy", "unit": metadata.get("XUNITS", "keV"), "role": "x"},
        {"name": "Counts", "quantity": "counts", "unit": metadata.get("YUNITS", "counts"), "role": "y"},
    ]
    rows = [[offset + index * step, value] for index, value in enumerate(values)]
    acquisition = {}
    for key, name, unit in (("BEAMKV", "beam_voltage", "kV"),
                            ("LIVETIME", "live_time", "s"),
                            ("REALTIME", "real_time", "s")):
        value = metadata.get(key)
        if value:
            acquisition[name] = {"value": cell(value.split()[0]), "unit": unit}
    instrument = {}
    if metadata.get("OWNER"):
        instrument["vendor"] = metadata["OWNER"]
    if metadata.get("RTDET"):
        instrument["model"] = metadata["RTDET"]
    return make_dataset(
        "emsa_msa", "eds", file_name, raw,
        [{"id": "spectrum", "label": metadata.get("TITLE", "EDS spectrum"),
          "columns": columns, "rows": rows}],
        instrument=instrument, acquisition=acquisition)
