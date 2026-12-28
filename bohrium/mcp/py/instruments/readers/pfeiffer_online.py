from ._online_text import SUFFIXES, build, decode

FORMAT_ID = 'pfeiffer_online'
TECHNIQUE = 'online_ms'


def detect_candidate(name, head_bytes, suffix, lower):
    if suffix not in SUFFIXES:
        return None
    text = decode(head_bytes).lower()
    if (('sourcefile' in text and '.qmp' in text and 'ion current' in text)
            or ('time relative (sec)' in text and '_amu' in text)
            or (any(s in text for s in ('quadera', 'pv massspec')) and 'ion current' in text)):
        return TECHNIQUE, 0.97, ['Pfeiffer 在线质谱导出列签名']


def read(raw, file_name):
    return build(raw, file_name, FORMAT_ID, 'Pfeiffer Vacuum')
