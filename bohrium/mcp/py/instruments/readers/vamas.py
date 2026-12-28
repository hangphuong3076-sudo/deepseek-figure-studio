import numpy as np
from datetime import datetime
from vamas import Vamas

from ..dataset import make_dataset


_IDENTIFIER = b"VAMAS Surface Chemical Analysis Standard Data Transfer Format 1988 May 4"


def _unit(value):
    return "1" if value == "d" else value


def read(raw, file_name):
    if not raw.startswith(_IDENTIFIER):
        raise ValueError("缺少 VAMAS ISO 14976 文件标识")
    try:
        document = Vamas(raw)
    except Exception as exc:
        raise ValueError("VAMAS 文件无效或版本不受支持") from exc
    if not document.blocks or len(document.blocks) != document.header.num_blocks:
        raise ValueError("VAMAS 文件块数量不一致")
    blocks = []
    for index, source in enumerate(document.blocks):
        variables = source.corresponding_variables
        count = len(variables)
        if count < 1 or count != source.num_corresponding_variables:
            raise ValueError("VAMAS 对应变量数量不一致")
        if source.num_y_values % count:
            raise ValueError("VAMAS ordinate 数据长度无效")
        points = source.num_y_values // count
        x = source.x_start + source.x_step * np.arange(points, dtype=float)
        if not np.isfinite(x).all():
            raise ValueError("VAMAS x 轴包含非有限值")
        columns = [{
            "name": "%s (%s)" % (source.x_label, _unit(source.x_units)),
            "quantity": source.x_label.lower().replace(" ", "_"),
            "unit": _unit(source.x_units),
            "role": "x",
        }]
        value_columns = []
        for variable in variables:
            values = np.asarray(variable.y_values, dtype=float)
            if values.size != points or not np.isfinite(values).all():
                raise ValueError("VAMAS y 数据长度无效或包含非有限值")
            value_columns.append(values)
            unit = _unit(variable.unit)
            label = variable.label
            instrument_channel = any(token in label.casefold() for token in (
                "transmission", "correction", "dark current", "monitor signal",
                "reference signal",
            ))
            columns.append({
                "name": label + (" (" + unit + ")" if unit != "1" else ""),
                "quantity": label.lower().replace(" ", "_"),
                "unit": unit,
                "role": "aux" if instrument_channel else "y",
            })
        rows = np.column_stack((x, *value_columns)).tolist()
        label = source.species_label or source.block_identifier or "Block %d" % (index + 1)
        blocks.append({"id": "block-%d" % (index + 1), "label": label,
                       "columns": columns, "rows": rows})
        acquisition = {}
        for key, value in (("scans", source.num_scans_to_compile_block),
                           ("dwell_s", source.signal_collection_time),
                           ("step_ev", abs(source.x_step)),
                           ("pass_energy", source.analyzer_pass_energy_or_retard_ratio_or_mass_res
                            if source.analyzer_mode == "FAT" else None)):
            if value is not None and 0 < value < 1e30:
                acquisition[key] = value
        blocks[-1]["acquisition"] = acquisition
        try:
            blocks[-1]["time"] = datetime(source.year, source.month, source.day,
                                          source.hour, source.minute, source.second).isoformat()
        except (TypeError, ValueError):
            pass  # VAMAS permits unspecified acquisition dates.
    acquisition = {}
    source = document.blocks[0]
    characteristic = source.analysis_source_characteristic_energy
    if np.isfinite(characteristic) and characteristic < 1e30:
        acquisition["source_energy"] = {"value": float(characteristic), "unit": "eV"}
    if source.signal_collection_time is not None and 0 < source.signal_collection_time < 1e30:
        acquisition["signal_collection_time"] = {
            "value": float(source.signal_collection_time), "unit": "s"}
    instrument = {}
    for key, value in (("model", document.header.instrument_model_identifier),
                       ("vendor", document.header.institution_identifier)):
        if value and value.lower() != "not specified":
            instrument[key] = value
    return make_dataset("vamas", "xps", file_name, raw, blocks,
                        instrument=instrument, acquisition=acquisition)
