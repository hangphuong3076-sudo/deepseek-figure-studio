"""Conservative two-column spectrum text, not a generic numerical CSV reader."""
import re
import numpy as np

from .common import decode_text
from ._hrms import dataset, localized_errors

FORMAT_ID = "ms_text"
TECHNIQUE = "ms"
_HEADER = re.compile(r"^\s*[\"']?(?:m\s*/\s*z|mass/charge)(?:\s*\([^)]*\))?[\"']?\s*[,;\t ]+\s*[\"']?(?:intensity|abundance|relative intensity)(?:\s*\([^)]*\))?[\"']?\s*$", re.I)


def _rows(text):
    return [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def _pair(line):
    fields = re.split(r"[,;\s]+", line.strip())
    if len(fields) != 2:
        raise ValueError("质谱文本必须恰有 m/z 和强度两列")
    return [float(v) for v in fields]


def detect_candidate(name, head_bytes, suffix, lower):
    if suffix not in (".txt", ".csv", ".tsv"):
        return None
    lines = _rows(decode_text(head_bytes))
    if not lines:
        return None
    header = bool(_HEADER.fullmatch(lines[0]))
    # Unlabelled numbers are intrinsically ambiguous: require a spectrum filename.
    hinted = bool(re.search(r"(?:^|[_ .-])(?:mass[_ -]?spectrum|hrms|esi|maldi)(?:[_ .-]|$)", name, re.I))
    if not header and not hinted:
        return None
    try:
        pairs = np.asarray([_pair(s) for s in lines[int(header):][:8]])
        if len(pairs) < 2 or not np.isfinite(pairs).all() or np.any(pairs[:, 0] <= 0) or np.any(pairs[:, 1] < 0):
            return None
    except ValueError:
        return None
    return TECHNIQUE, .84, ["明确 m/z–强度两列表头或质谱文件名，且数据行通过检查"]


@localized_errors("两列文本")
def read(raw, file_name):
    lines = _rows(decode_text(raw))
    if lines and _HEADER.fullmatch(lines[0]):
        lines = lines[1:]
    pairs = np.asarray([_pair(line) for line in lines])
    if pairs.ndim != 2 or pairs.shape[1] != 2:
        raise ValueError("质谱文本没有两列数值")
    return dataset(FORMAT_ID, raw, file_name, [{"mz": pairs[:, 0], "intensity": pairs[:, 1],
                   "centroided": None}], ["文本未提供极性、MS 级别与保留时间；MS 级别以 1、时间以 0 min 占位，请确认"])
