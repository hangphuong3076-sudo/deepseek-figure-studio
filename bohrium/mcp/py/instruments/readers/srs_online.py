from ._online_text import SUFFIXES, build

FORMAT_ID = 'srs_online'
TECHNIQUE = 'online_ms'


def detect_candidate(name, head_bytes, suffix, lower):
    if suffix in SUFFIXES and ('residual gas analyzer software' in lower or 'rgasoft' in lower):
        return TECHNIQUE, 0.95, ['SRS RGA 软件标识；仅支持显式时间/质量标题的文本子集']


def read(raw, file_name):
    return build(raw, file_name, FORMAT_ID, 'Stanford Research Systems')
