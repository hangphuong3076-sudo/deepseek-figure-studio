import re

from ._online_text import MASS, TIME, VENDORS, build, decode, table

FORMAT_ID = 'generic_online_csv'
TECHNIQUE = 'online_ms'


def detect_candidate(name, head_bytes, suffix, lower):
    if suffix != '.csv' or b'\0' in head_bytes:
        return None
    text = decode(head_bytes)
    if any(v in text.lower() for v in VENDORS):
        return None
    try:
        rows = table(text)
    except ValueError:
        return None
    # Only the first nonempty row, explicit time units and >=2 explicit mass columns.
    header = rows[0]
    if (sum(bool(TIME.fullmatch(h.strip())) for h in header) == 1
            and sum(bool(MASS.fullmatch(h.strip())) for h in header) >= 2
            and all(TIME.fullmatch(h.strip()) or MASS.fullmatch(h.strip())
                    or re.match(r'^(?:temperature|temp|pressure|total pressure)\b', h, re.I) for h in header)):
        return TECHNIQUE, 0.60, ['保守通用在线质谱：显式时间单位及至少两个质量通道']


def read(raw, file_name):
    return build(raw, file_name, FORMAT_ID, '用户确认')
