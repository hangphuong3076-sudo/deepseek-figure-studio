"""Online MS text layouts; handwritten from the sources in docs/references/ms/online.md."""
import csv
import io
import re

import numpy as np

from ..dataset import make_dataset


SUFFIXES = ('.csv', '.txt', '.asc', '.asci', '.dat')
MASS = re.compile(r'^(?:(?:m/z|mass)\s*[:=]?\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*_?\s*amu)(?:\s*(?:\[.*\]|\(.*\)))?$', re.I)
TIME = re.compile(r'^(?:time|time relative|relative time|elapsed time)\s*(?:\[(s|sec|ms|min|h)\]|\((s|sec|ms|min|h)\))$', re.I)
VENDORS = ('quadera', '.qmp', 'pv massspec', 'hiden', 'massoft', 'hal rc rga',
           'residual gas analyzer software', 'rgasoft', 'mks', 'inficon')


def decode(raw):
    for encoding in ('utf-8-sig', 'utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'cp1252'):
        try:
            return raw.decode(encoding)
        except UnicodeError:
            pass
    return raw.decode('latin-1')


def table(text):
    lines = [line for line in text.splitlines() if line.strip()]
    # Header blocks may use another separator; select from the actual column row.
    for line in lines:
        if re.search(r'(?:time|mass|m/z|amu|ion current)', line, re.I) and any(x in line for x in ('\t', ';', ',')):
            delimiter = max(('\t', ';', ','), key=line.count)
            if line.count(delimiter) >= 1 and re.search(r'(?:time|m/z|mass)', line, re.I):
                if re.search(r'(?:time.*(?:relative|ms|m/z|mass|amu)|m/z.*current|mass.*current)', line, re.I):
                    return list(csv.reader(lines, delimiter=delimiter))
    raise ValueError('找不到在线质谱的时间或质量列标题')


def number(value):
    try:
        result = float(value.strip().replace(',', '.'))
    except ValueError as exc:
        raise ValueError('在线质谱数据含非数字或缺失值：%s' % value) from exc
    if not np.isfinite(result):
        raise ValueError('在线质谱数据必须为有限数值')
    return result


def mass(header):
    hit = MASS.fullmatch(header.strip())
    return float(hit.group(1) or hit.group(2)) if hit else None


def unit(header):
    match = re.search(r'[\[(]([^\])]+)[\])]\s*$', header)
    return match.group(1) if match else ''


def _column(name, quantity, units, role):
    return dict(name=name, quantity=quantity, unit=units, role=role)


def build(raw, name, format_id, vendor):
    text = decode(raw)
    rows = table(text)
    blocks, metadata = [], {}
    channels = []
    warnings = []
    metadata['layout_verification'] = ('已用公开真实文件验证：仅 QUADERA 分组 MID / MASsoft 7 MID 布局'
                                       if format_id in ('pfeiffer_online', 'hiden_online') else
                                       '按文档实现、未用真实文件验证')
    for row in rows:
        if row and row[0].lower() in ('emission', 'electron-energy', 'dwell', 'detector', 'units') and len(row) > 1:
            metadata[row[0].lower().replace('-', '_')] = {'value': row[1], 'unit': row[2] if len(row) > 2 else ''}
    for i, row in enumerate(rows):
        # QUADERA groups are (absolute time, relative time, ion current), with masses above.
        if 'Time Relative [s]' in row and 'Ion Current [A]' in row and i > 0:
            previous = rows[i - 1]
            for j, header in enumerate(row):
                if header.strip() == 'Ion Current [A]':
                    if j >= len(previous):
                        raise ValueError('QUADERA 缺少质量数表头')
                    channels.append((number(previous[j]), j - 1, j, 's', 'A', {}))
            metadata['layout_verification'] = '已用公开真实文件验证：QUADERA 分组 MID'
            start = i + 1
            break
        # MASsoft named gas columns obtain measured masses from Scan settings, not gas names.
        if len(row) > 2 and row[:2] == ['Time', 'ms']:
            scans = [r for r in rows[:i] if r and re.fullmatch(r'Scan \d+', r[0])]
            if len(scans) != len([v for v in row[2:] if v.strip()]):
                raise ValueError('MASsoft 扫描设置与通道数不一致')
            for j, scan in enumerate(scans, 2):
                if len(scan) < 11 or number(scan[4]) != number(scan[5]):
                    raise ValueError('MASsoft 此布局仅支持固定质量 MID，请将谱扫描导出为质量/强度表')
                acq = {'detector': scan[2], 'dwell': scan[7], 'settle': scan[8],
                       'relative_sensitivity': scan[9], 'relative_sem': scan[10], 'export_label': row[j]}
                channels.append((number(scan[4]), 1, j, 'ms', '', acq))
            warnings.append('MASsoft 数据列未注明强度单位，请用户确认；保留实际扫描质量，不根据气体名称取整')
            metadata['layout_verification'] = '已用公开真实文件验证：MASsoft 7 MID'
            start = i + 1
            break
        times = [(j, TIME.fullmatch(h.strip())) for j, h in enumerate(row)]
        times = [(j, h) for j, h in times if h]
        masses = [(j, mass(h)) for j, h in enumerate(row) if mass(h) is not None]
        if len(times) == 1 and masses:
            tj, tm = times[0]
            for j, mz in masses:
                channels.append((mz, tj, j, tm.group(1) or tm.group(2), unit(row[j]), {}))
            start = i + 1
            metadata['layout_verification'] = '按文档实现、未用真实文件验证'
            break
        # Single analog/bar spectrum, with an explicit ion-current or pressure heading.
        axes = [j for j, h in enumerate(row) if h.strip().lower() in ('m/z', 'mass [amu]', 'mass (amu)')]
        signals = [j for j, h in enumerate(row) if re.match(r'^(?:ion current|intensity|partial pressure)\b', h, re.I)]
        if len(axes) == len(signals) == 1:
            xj, yj = axes[0], signals[0]
            values = [[number(r[xj]), number(r[yj])] for r in rows[i + 1:] if any(v.strip() for v in r)]
            blocks = [{'id': 'spectrum', 'label': '质量谱扫描', 'columns': [
                _column('m/z', 'mass_to_charge', 'Th', 'x'),
                _column(row[yj], 'ion_current', unit(row[yj]), 'y')], 'rows': values}]
            metadata['layout_verification'] = '按文档实现、未用真实文件验证：单次质量谱扫描'
            break
    else:
        raise ValueError('未找到受支持的在线质谱数据布局；不推测气体名称对应的质量数')
    if channels:
        aux = []
        for j, h in enumerate(rows[start - 1]):
            if re.match(r'^(?:temperature|temp|total pressure|pressure)\b', h, re.I):
                aux.append((j, h, 'temperature' if h.lower().startswith(('temp',)) else 'pressure'))
        if len({c[0] for c in channels}) != len(channels):
            raise ValueError('同一质量通道重复；请分开导出不同检测器或测量段')
        for mz, tj, yj, tu, yu, acq in channels:
            acq = dict(acq)
            if not yu and isinstance(metadata.get('units'), dict):
                yu = metadata['units']['value']
            for key in ('detector', 'dwell'):
                if key not in acq and metadata.get(key):
                    acq[key] = metadata[key]['value']
            values = []
            for r in rows[start:]:
                if not any(v.strip() for v in r):
                    continue
                if len(r) <= max(tj, yj, *(a[0] for a in aux)):
                    raise ValueError('在线质谱数据行被截断')
                if not r[tj].strip() and not r[yj].strip():
                    continue
                values.append([number(r[tj]), number(r[yj])] + [number(r[a[0]]) for a in aux])
            if not values:
                raise ValueError('在线质谱通道没有数据')
            quantity = 'partial_pressure' if yu.lower() in ('torr', 'mbar', 'pa', 'bar') else 'ion_current'
            blocks.append({'id': 'mz_%g' % mz, 'label': 'm/z %g' % mz,
                           'columns': [_column('时间', 'time', tu, 'x'), _column('m/z %g' % mz, quantity, yu, 'y')]
                                      + [_column(h, q, unit(h), 'aux') for _, h, q in aux],
                           'rows': values, 'acquisition': dict(mz=mz, **acq)})
    if any(not b['columns'][1]['unit'] for b in blocks):
        warnings.append('强度单位缺失，定量前必须确认')
    metadata['channels'] = [dict(mz=c[0], time_unit=c[3], unit=c[4], **c[5]) for c in channels]
    if 'dwell' not in metadata:
        metadata['dwell'] = None
    metadata.setdefault('emission', None)
    metadata.setdefault('detector', None)
    metadata['units'] = sorted({b['columns'][1]['unit'] for b in blocks})
    return make_dataset(format_id, 'online_ms', name, raw, blocks,
                        instrument={'vendor': vendor}, acquisition=metadata, warnings=warnings)
