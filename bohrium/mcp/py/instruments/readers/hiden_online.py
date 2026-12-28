from ._online_text import SUFFIXES, build, decode

FORMAT_ID = 'hiden_online'
TECHNIQUE = 'online_ms'


def detect_candidate(name, head_bytes, suffix, lower):
    if suffix not in SUFFIXES:
        return None
    text = decode(head_bytes).lower()
    if (('datalength' in text and '"scan id"' in text and '"data"' in text)
            or (any(s in text for s in ('hiden', 'massoft', 'hal rc rga')) and 'time' in text)):
        return TECHNIQUE, 0.97, ['Hiden MASsoft/QGA/HPR 表头及时间列']


def read(raw, file_name):
    return build(raw, file_name, FORMAT_ID, 'Hiden Analytical')
