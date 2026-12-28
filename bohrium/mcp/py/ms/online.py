"""QMS / DEMS / TPD analysis. Explicit units and calibration; no gas identification."""
import hashlib
import json
import time as clock
from pathlib import Path

import numpy as np
from scipy.optimize import nnls
from scipy.signal import find_peaks


ENGINE_VERSION = 'online-ms/1.0.0'
PRESET = Path(__file__).resolve().parents[3] / 'presets' / 'ms_gas_fragmentation.json'
# SI defining constants, BIPM; see docs/references/ms/online.md.
FARADAY = 1.602176634e-19 * 6.02214076e23
GAS_CONSTANT = 1.380649e-23 * 6.02214076e23
TIME_FACTORS = {'s': 1, 'sec': 1, 'ms': 0.001, 'min': 60, 'h': 3600}
CURRENT_FACTORS = {'A': 1, 'mA': 1e-3, 'uA': 1e-6, 'µA': 1e-6, 'nA': 1e-9, 'pA': 1e-12}
TEMPLATES = {
    'dems-product-fe': {'steps': ['validate', 'align', 'background', 'unmix', 'calibrate', 'faradaic'],
                        'defaults': {'background': None, 'calibration': None},
                        'confirm': ['时间偏移及传输延迟', '背景窗口', '产物及碎片矩阵', 'K* 定义与反应', '电子数 n', '电化学积分窗口及电荷方向']},
    'tpd-ms': {'steps': ['validate', 'background', 'unmix', 'tpd'],
               'defaults': {'energy_method': None, 'prefactor_s': None},
               'confirm': ['温度单位', '物种或质量通道', '积分窗口', '峰显著性阈值', '升温速率', '一级脱附与指前因子假设']},
    'qms-gas-composition': {'steps': ['validate', 'background', 'unmix', 'calibrate'],
                            'defaults': {'normalization': None, 'calibration': None},
                            'confirm': ['检测器及单位', '内标或总压归一化', '候选物种', '仪器碎片谱及灵敏度标定']},
    'isotope-label-online': {'steps': ['validate', 'align', 'background', 'channels'],
                             'defaults': {'enrichment': None},
                             'confirm': ['同位素体质量窗口', '干扰与背景校正', 'species', 'tracer']},
}
# 经验默认值：条件数警告阈值 1e6；不代替噪声或仪器标定判断。


def _result(action, parameters, started, warnings=(), counts=None, **values):
    values['summary'] = {'template': 'online/' + action, 'parameters': parameters,
                         'engine_version': ENGINE_VERSION, 'counts': counts or {},
                         'warnings': list(warnings), 'timings': {'seconds': clock.perf_counter() - started}}
    return values


def _vector(value, label, length=None):
    try:
        a = np.asarray(value, dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError('%s 必须是数值数组' % label) from exc
    if a.ndim != 1 or not len(a) or not np.all(np.isfinite(a)) or (length is not None and len(a) != length):
        raise ValueError('%s 必须是非空有限一维数组，且长度一致' % label)
    return a


def _positive(value, name):
    try:
        value = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError('%s 必须为正有限值' % name) from exc
    if not np.isfinite(value) or value <= 0:
        raise ValueError('%s 必须为正有限值' % name)
    return value


def time_seconds(values, unit):
    if unit not in TIME_FACTORS:
        raise ValueError('时间单位必须显式指定为 s、ms、min 或 h')
    t = _vector(values, '时间') * TIME_FACTORS[unit]
    if len(t) < 2 or np.any(np.diff(t) <= 0):
        raise ValueError('时间基准必须严格单调递增且至少含两个点；请分开重启的测量段')
    return t


def _data(data):
    if not isinstance(data, dict):
        raise ValueError('在线质谱数据必须为对象')
    t = time_seconds(data.get('time'), data.get('time_unit'))
    channels = data.get('channels')
    if not isinstance(channels, dict) or not channels:
        raise ValueError('必须提供非空 channels 质量通道表')
    if any(not isinstance(data.get(k, {}), dict) for k in ('channel_units', 'detectors')):
        raise ValueError('channel_units 与 detectors 必须为通道字典')
    return t, {str(k): _vector(v, '通道 %s' % k, len(t)) for k, v in channels.items()}


def _out_data(t, channels, original):
    return {'time': t.tolist(), 'time_unit': 's', 'channels': {k: v.tolist() for k, v in channels.items()},
            'channel_units': dict(original.get('channel_units', {})),
            'detectors': dict(original.get('detectors', {}))}


def patterns():
    return json.loads(PRESET.read_text(encoding='utf8'))


def fragmentation_matrix(masses, species, overrides=None):
    preset = patterns()['species']
    overrides = overrides or {}
    if not species or len(species) != len(set(species)):
        raise ValueError('物种列表必须非空且不能重复')
    columns, sources = [], {}
    for name in species:
        p = overrides.get(name)
        if p is None:
            entry = preset.get(name, {})
            if not entry.get('available'):
                raise ValueError('无可验证碎片谱：%s；请提供用户标定矩阵' % name)
            p = entry['relative']
            sources[name] = {'url': entry['source_url'], 'sha256': entry['source_sha256'],
                             'electron_energy_eV': entry['electron_energy_eV'], 'energy_status': entry['energy_status']}
        else:
            sources[name] = {'source': '用户标定覆盖', 'pattern': p}
        if not isinstance(p, dict) or not p:
            raise ValueError('碎片谱必须是 m/z 到非负相对强度的字典')
        try:
            values = {float(k): float(v) for k, v in p.items()}
            if any(not np.isfinite(k) or k <= 0 or not np.isfinite(v) or v < 0 for k, v in values.items()):
                raise ValueError
            col = np.array([values.get(float(m), 0) for m in masses])
        except (TypeError, ValueError) as exc:
            raise ValueError('碎片矩阵含无效质量或强度') from exc
        columns.append(col)
    return np.column_stack(columns), sources


def _normalised_matrix(a):
    """Spectral geometry uses unit L2 columns, independent of column amplitude."""
    norms = np.linalg.norm(a, axis=0)
    scaled = a / np.where(norms == 0, 1, norms)
    rank = int(np.linalg.matrix_rank(scaled))
    condition = float(np.linalg.cond(scaled)) if rank == a.shape[1] else None
    return scaled, norms, rank, condition


def validate(data, species=(), overrides=None, saturation_limits=None, condition_limit=1e6, calibration=None):
    started = clock.perf_counter()
    errors, warnings = [], []
    counts = {}
    diagnostics = {}
    try:
        t, channels = _data(data)
        counts = {'points': len(t), 'channels': len(channels)}
        units = data.get('channel_units', {})
        detectors = data.get('detectors', {})
        if any(not units.get(k) for k in channels):
            errors.append('部分通道单位缺失，定量前必须确认')
        if len({units.get(k) for k in channels}) > 1:
            errors.append('通道单位不一致，请先显式换算到同一单位')
        if any(not detectors.get(k) for k in channels):
            warnings.append('检测器信息缺失，请确认 SEM / Faraday 及增益')
        if len({detectors.get(k) for k in channels if detectors.get(k)}) > 1:
            errors.append('检测器不一致；不同检测器或增益须分别标定后再合并')
        for k, limit in (saturation_limits or {}).items():
            if k not in channels:
                errors.append('饱和阈值指定了不存在的通道：%s' % k)
            elif np.any(np.abs(channels[k]) >= _positive(limit, '饱和阈值')):
                errors.append('通道 %s 存在饱和标志，不能定量' % k)
        if data.get('saturated'):
            errors.append('输入包含仪器饱和标志，不能定量')
        if not saturation_limits and not data.get('saturated'):
            warnings.append('未提供饱和阈值；未检查检测器饱和')
        if calibration is None:
            warnings.append('缺少标定信息；定量分压、通量或 FE 前须提供气体灵敏度或 DEMS K*')
        elif not isinstance(calibration, dict):
            errors.append('标定信息必须为对象')
        elif calibration.get('mode') == 'dems':
            _positive(calibration.get('K_star_C_per_mol'), 'DEMS K*')
            _positive(calibration.get('n'), '电子数 n')
        elif calibration.get('mode') == 'gas':
            factors = calibration.get('sensitivities', {})
            if not calibration.get('output_unit') or not factors or any(s not in factors for s in species):
                errors.append('气体标定缺少物种灵敏度或输出单位')
            for factor in factors.values():
                _positive(factor, '气体灵敏度')
        else:
            errors.append('标定模式须为 gas 或 dems')
        if species:
            a, _ = fragmentation_matrix(list(channels), list(species), overrides)
            _, norms, rank, condition = _normalised_matrix(a)
            diagnostics = {'rank': rank, 'condition_number': condition, 'column_norms': norms.tolist()}
            if np.any(norms == 0):
                errors.append('所选物种缺少有效质量通道')
            if rank < len(species):
                errors.append('物种不可分离：质量通道不足或碎片列线性相关（如仅 28 的 CO/N2）')
            elif condition > _positive(condition_limit, '条件数阈值'):
                warnings.append('碎片矩阵病态，组分对噪声及仪器谱差异敏感')
    except (TypeError, ValueError) as exc:
        errors.append(str(exc))
    warnings.append('条件数阈值是经验默认值，可显式修改；未标定信号不能视为气体组成')
    return _result('validate', {'species': list(species), 'overrides': overrides,
                               'saturation_limits': saturation_limits, 'condition_limit': condition_limit,
                               'calibration': calibration, 'condition_number_definition': '2-norm of unit-L2 columns'},
                   started, warnings, counts, valid=not errors, errors=errors, templates=TEMPLATES, **diagnostics)


def channels(data=None, scans=None, windows=None, target_time_s=None):
    """Extract explicit m/z windows; never infer isotopologue enrichment."""
    started = clock.perf_counter()
    if windows is not None and scans is None:
        raise ValueError('质量 windows 仅用于扫描缓存；内联输入须显式选择校正后的同位素体通道')
    if scans is not None:
        if not windows:
            raise ValueError('从扫描缓存提取通道必须显式指定 windows，例如 {"44":[43.5,44.5]}')
        t = np.asarray(scans['rt_min']) * 60
        if len(t) < 2 or np.any(np.diff(t) <= 0):
            raise ValueError('扫描缓存时间不单调或只有一张谱；不能当作在线时间序列')
        out = {}
        for label, bounds in windows.items():
            if len(bounds) != 2 or not np.all(np.isfinite(bounds)) or bounds[0] > bounds[1]:
                raise ValueError('同位素体窗口必须是有限递增的 [下界,上界]')
            mask = (scans['mz'] >= bounds[0]) & (scans['mz'] <= bounds[1])
            sums = np.r_[0., np.cumsum(np.where(mask, scans['intensity'], 0.))]
            out[label] = np.diff(sums[scans['offsets']])
        result_data = _out_data(t, out, {})
    elif isinstance(data, dict) and 'blocks' in data:
        series = {}
        for b in data['blocks']:
            cols = b['columns']
            if cols[0]['quantity'] != 'time':
                raise ValueError('单张质量谱不能当作时间通道')
            mz = b.get('acquisition', {}).get('mz')
            if mz is None:
                raise ValueError('数据块缺少实际质量数')
            key = '%g' % mz
            if key in series:
                raise ValueError('数据块存在重复质量通道')
            t = time_seconds([r[0] for r in b['rows']], cols[0]['unit'])
            series[key] = {'time_s': t.tolist(), 'signal': [r[1] for r in b['rows']],
                           'unit': cols[1]['unit'], 'detector': b.get('acquisition', {}).get('detector')}
        if target_time_s is None:
            return _result('channels', {'windows': windows, 'target_time_s': None}, started,
                           ['保留各通道实际时间；需要显式公共时间网格才能联合分析'], {'channels': len(series)},
                           series=series, labeling_call='labeling.gas_enrichment(channels, species, tracer)')
        grid = time_seconds(target_time_s, 's')
        out, units, detectors = {}, {}, {}
        for key, s in series.items():
            if grid[0] < s['time_s'][0] or grid[-1] > s['time_s'][-1]:
                raise ValueError('公共时间网格超出通道实测范围，不进行外推')
            out[key] = np.interp(grid, s['time_s'], s['signal'])
            units[key], detectors[key] = s['unit'], s['detector']
        result_data = _out_data(grid, out, {'channel_units': units, 'detectors': detectors})
    else:
        t, out = _data(data)
        if target_time_s is not None:
            grid = time_seconds(target_time_s, 's')
            if grid[0] < t[0] or grid[-1] > t[-1]:
                raise ValueError('公共时间网格超出实测范围，不进行外推')
            out = {k: np.interp(grid, t, v) for k, v in out.items()}
            t = grid
        result_data = _out_data(t, out, data)
    return _result('channels', {'windows': windows, 'target_time_s': target_time_s}, started,
                   ['仅准备校正后的同位素体通道；富集度交给 labeling.gas_enrichment(channels, species, tracer)'],
                   {'channels': len(result_data['channels']), 'points': len(result_data['time'])},
                   data=result_data, labeling_call='labeling.gas_enrichment(channels, species, tracer)')


def align(data, reference, method, confirmed, offset_s=None, marker_channel=None,
          max_offset_s=None, step_s=None):
    started = clock.perf_counter()
    t, ch = _data(data)
    rt = time_seconds(reference['time'], reference['time_unit'])
    ref_values = {k: _vector(v, '参考日志 %s' % k, len(rt)) for k, v in reference['signals'].items()}
    warnings, score = [], None
    if method == 'offset':
        if offset_s is None or not np.isfinite(offset_s):
            raise ValueError('请显式提供有限的 offset_s（加到质谱时间）')
    elif method == 'marker':
        if marker_channel not in ch or 'marker' not in ref_values:
            raise ValueError('互相关需要指定质谱 marker_channel 及参考 signals.marker')
        limit = _positive(max_offset_s, '偏移搜索范围')
        step = _positive(step_s, '偏移搜索步长')
        offsets = np.arange(-limit, limit + step * 0.5, step)
        scores = []
        for offset in offsets:
            mask = (rt >= t[0] + offset) & (rt <= t[-1] + offset)
            a = np.interp(rt[mask], t + offset, ch[marker_channel])
            b = ref_values['marker'][mask]
            scores.append(float(np.corrcoef(a, b)[0, 1]) if len(a) >= 3 and np.std(a) > 0 and np.std(b) > 0 else -np.inf)
        best = int(np.argmax(scores))
        score = float(scores[best])
        if not np.isfinite(score):
            raise ValueError('标记信号无变化或没有足够重叠点，不能确定偏移')
        offset_s = float(offsets[best])
        warnings.append('互相关只给候选偏移；周期信号、传输展宽及时钟漂移可能产生歧义，请叠图确认')
        if best in (0, len(offsets) - 1):
            warnings.append('最优偏移位于搜索边界，请扩大搜索范围后复核')
    else:
        raise ValueError('对齐方法必须为 offset 或 marker')
    mask = (rt >= t[0] + offset_s) & (rt <= t[-1] + offset_s)
    grid = rt[mask]
    if len(grid) < 2:
        raise ValueError('时间偏移后实测范围无足够重叠点')
    sampled = {k: np.interp(grid, t + offset_s, v) for k, v in ch.items()}
    preview = _out_data(grid, sampled, data)
    if not isinstance(confirmed, bool):
        raise ValueError('confirmed 必须为布尔值')
    return _result('align', {'method': method, 'confirmed': confirmed, 'offset_s': offset_s,
                            'marker_channel': marker_channel, 'max_offset_s': max_offset_s, 'step_s': step_s},
                   started, warnings, {'points': len(grid)}, offset_s=float(offset_s), correlation=score,
                   requires_confirmation=not confirmed, data=preview if confirmed else None, preview=preview,
                   reference={'time_s': grid.tolist(), 'signals': {k: v[mask].tolist() for k, v in ref_values.items()}})


def _window(t, bounds):
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 2 or not np.all(np.isfinite(bounds)) or bounds[0] >= bounds[1]:
        raise ValueError('窗口必须显式给出递增的两个有限边界')
    if bounds[0] < t[0] or bounds[1] > t[-1]:
        raise ValueError('积分或背景窗口超出实测范围')
    return (t >= bounds[0]) & (t <= bounds[1])


def background(data, method, windows_s, internal_standard=None, standard_value=None,
               total_pressure=None, pressure_reference=None, pressure_unit=None):
    started = clock.perf_counter()
    t, ch = _data(data)
    if method not in ('constant', 'linear'):
        raise ValueError('背景方法必须为 constant 或 linear')
    if not windows_s:
        raise ValueError('请显式提供背景窗口，不能自动选择反应区间')
    mask = np.zeros(len(t), dtype=bool)
    for w in windows_s:
        mask |= _window(t, w)
    if mask.sum() < (2 if method == 'linear' else 1):
        raise ValueError('背景窗口内点数不足')
    baselines, corrected = {}, {}
    for k, v in ch.items():
        base = (np.polyval(np.polyfit(t[mask] - t[0], v[mask], 1), t - t[0]) if method == 'linear'
                else np.full(len(t), np.mean(v[mask])))
        baselines[k] = base.tolist()
        corrected[k] = v - base
    factor = np.ones(len(t))
    if internal_standard is not None:
        if internal_standard not in ch:
            raise ValueError('内标通道不存在')
        ref = _positive(standard_value, '内标参考信号')
        if np.any(ch[internal_standard] <= 0):
            raise ValueError('内标原始信号必须为正，不能除以零或负信号')
        factor *= ref / ch[internal_standard]
    if total_pressure is not None:
        if not pressure_unit:
            raise ValueError('总压归一化必须声明压力单位')
        p = _vector(total_pressure, '总压', len(t))
        if np.any(p <= 0):
            raise ValueError('总压必须为正')
        factor *= _positive(pressure_reference, '总压参考值') / p
    corrected = {k: v * factor for k, v in corrected.items()}
    return _result('background', {'method': method, 'windows_s': windows_s, 'internal_standard': internal_standard,
                                 'standard_value': standard_value, 'pressure_reference': pressure_reference,
                                 'pressure_unit': pressure_unit, 'total_pressure': total_pressure}, started,
                   ['保留负背景残差；内标使用原始信号；内标与总压同时使用将相乘，须确认未重复校正'],
                   {'channels': len(ch), 'background_points': int(mask.sum())},
                   data=_out_data(t, corrected, data), baselines=baselines, normalization_factor=factor.tolist())


def unmix(data, species, overrides=None, sensitivities=None, output_unit=None, condition_limit=1e6):
    started = clock.perf_counter()
    t, ch = _data(data)
    masses = list(ch)
    units = {data.get('channel_units', {}).get(k) for k in masses}
    if data.get('saturated'):
        raise ValueError('存在仪器饱和标志，不能进行定量解混')
    if None in units or '' in units or len(units) != 1:
        raise ValueError('碎片解混要求所有通道已确认且使用相同单位')
    detectors = {data.get('detectors', {}).get(k) for k in masses}
    if len(detectors - {None, ''}) > 1:
        raise ValueError('不同检测器不能共用未分别标定的碎片矩阵')
    a, sources = fragmentation_matrix(masses, species, overrides)
    warnings = ['碎片谱随电子能量、检测器和仪器改变；解混组分为模型候选，不是物种鉴定证据',
                '条件数阈值是经验默认值；残差包含噪声和模型偏差，未给出组分置信区间']
    if any(k not in (overrides or {}) for k in species):
        warnings.append('EI 70 eV 是经验默认值：所用 NIST JCAMP 未给出电子能量；请用仪器标定谱覆盖')
    if sensitivities is not None:
        if not output_unit or set(sensitivities) != set(species):
            raise ValueError('须为每个物种提供基峰灵敏度及输出单位')
        a *= np.array([_positive(sensitivities[k], '灵敏度') for k in species])
    else:
        if output_unit is not None:
            raise ValueError('未提供灵敏度时不能指定浓度或分压单位')
        output_unit = next(iter(units))
        warnings.append('没有气体灵敏度标定；结果只是基峰信号幅度，不能归一化成摩尔组成')
    scaled, norms, rank, condition = _normalised_matrix(a)
    missing = [s for s, norm in zip(species, norms) if norm == 0]
    separable = not missing and rank == len(species)
    params = {'species': species, 'overrides': overrides, 'sensitivities': sensitivities,
              'output_unit': output_unit, 'condition_limit': condition_limit,
              'condition_number_definition': '2-norm of unit-L2 columns',
              'preset_sha256': hashlib.sha256(PRESET.read_bytes()).hexdigest()}
    common = dict(separable=separable, ambiguity=not separable, rank=rank, condition_number=condition,
                  column_norms=norms.tolist(),
                  matrix=a.tolist(), masses=masses, species=species, sources=sources, time_s=t.tolist(), unit=output_unit)
    if not separable:
        warnings.append('物种不可分离，拒绝输出任意组分比例；请增加区分通道（CO/N2 需 12 / 14 等）或减少候选物种')
        return _result('unmix', params, started, warnings, {'species': len(species), 'channels': len(ch)},
                       **common, species_signals=None, fitted=None, residuals=None, residual_rms=None)
    if condition > _positive(condition_limit, '条件数阈值'):
        common['ambiguity'] = True
        warnings.append('碎片矩阵条件数过高，结果对噪声敏感；条件数阈值是经验默认值')
    y = np.vstack(list(ch.values()))
    # Solve all unconstrained samples together; NNLS only where positivity is active.
    z = np.linalg.lstsq(scaled, y, rcond=None)[0]
    for j in np.flatnonzero(np.any(z < 0, axis=0)):
        scale = np.max(np.abs(y[:, j]))
        z[:, j] = nnls(scaled, y[:, j] / scale)[0] * scale if scale else 0
    x = z / norms[:, None]
    fitted = a @ x
    residual = y - fitted
    return _result('unmix', params, started, warnings, {'species': len(species), 'points': len(t), 'channels': len(ch)},
                   **common, species_signals={k: v.tolist() for k, v in zip(species, x)},
                   fitted={k: v.tolist() for k, v in zip(masses, fitted)},
                   residuals={k: v.tolist() for k, v in zip(masses, residual)},
                   residual_rms=np.sqrt(np.mean(residual ** 2, axis=0)).tolist())


def calibrate(signal=None, signal_unit=None, output_unit=None, sensitivity=None, standards=None, fit_intercept=False,
              intercept=0., mode='gas', ion_charge_C=None, electrochemical_charge_C=None,
              n=None, known_fe=None, reaction=None):
    started = clock.perf_counter()
    if not isinstance(fit_intercept, bool):
        raise ValueError('fit_intercept 必须为布尔值')
    if mode == 'dems':
        qms = _positive(ion_charge_C, '标定离子电荷')
        qec = _positive(electrochemical_charge_C, '标定电化学电荷')
        n = _positive(n, '电子数 n')
        fe = _positive(known_fe, '已知法拉第效率')
        if fe > 1 or not reaction:
            raise ValueError('须说明已知反应及 0 < known_fe <= 1')
        k = qms * n * FARADAY / (qec * fe)
        return _result('calibrate', {'mode': mode, 'ion_charge_C': qms, 'electrochemical_charge_C': qec,
                                     'n': n, 'known_fe': fe, 'reaction': reaction,
                                     'definition': 'K*=Q_MS*n*F/(Q_EC*FE), C/mol'}, started,
                       ['K* 包含物种与装置的传输效率；流量、膜、压力、检测器及离子化设置必须与样品一致'],
                       {'standards': 1}, K_star_C_per_mol=k, unit='C/mol')
    if mode != 'gas' or not signal_unit or not output_unit:
        raise ValueError('气体标定须声明输入信号单位及输出分压/通量单位')
    y = _vector(signal, '待标定信号')
    residuals = None
    if standards is not None:
        if sensitivity is not None:
            raise ValueError('灵敏度与标准曲线只能选择一种')
        p = _vector(standards['quantity'], '标准分压或通量')
        s = _vector(standards['signal'], '标准信号', len(p))
        if np.any(p < 0) or np.max(p) <= 0:
            raise ValueError('标准量必须非负且含正值')
        if fit_intercept:
            if len(p) < 2 or np.ptp(p) == 0:
                raise ValueError('拟合截距至少需要两个不同浓度标准')
            sensitivity, intercept = np.polyfit(p, s, 1)
        else:
            sensitivity = np.dot(p, s - float(intercept)) / np.dot(p, p)
        residuals = (s - (sensitivity * p + intercept)).tolist()
    elif sensitivity is None:
        raise ValueError('必须提供校准气体灵敏度或单/多点标准数据')
    elif fit_intercept:
        raise ValueError('拟合截距需要提供标准曲线数据')
    sensitivity = _positive(sensitivity, '灵敏度')
    intercept = float(intercept)
    if not np.isfinite(intercept):
        raise ValueError('截距必须为有限值')
    warnings = ['灵敏度定义：信号单位/输出单位；标准与样品必须使用相同背景、增益及归一化；保留负值，不自动截零']
    # 经验默认值：零截距假设背景已扣除，用户可指定截距或拟合。
    if not fit_intercept and intercept == 0:
        warnings.append('零截距是经验默认值，假设背景已扣除；请确认或提供截距/拟合标准曲线')
    return _result('calibrate', {'mode': mode, 'signal_unit': signal_unit, 'output_unit': output_unit,
                                 'sensitivity': sensitivity, 'intercept': intercept, 'standards': standards,
                                 'fit_intercept': fit_intercept}, started,
                   warnings,
                   {'points': len(y), 'standards': len(standards['signal']) if standards else 0},
                   calibrated=((y - intercept) / sensitivity).tolist(), unit=output_unit,
                   sensitivity=sensitivity, intercept=intercept, standard_residuals=residuals)


def _integral(t, y, bounds):
    _window(t, bounds)
    mask = (t > bounds[0]) & (t < bounds[1])
    x = np.r_[bounds[0], t[mask], bounds[1]]
    z = np.r_[np.interp(bounds[0], t, y), y[mask], np.interp(bounds[1], t, y)]
    return float(np.trapezoid(z, x))


def faradaic(time, time_unit, ion_current, ion_unit, electrochemical_current, electrochemical_unit,
             window_s, K_star_C_per_mol, n, electrochemical_sign, assumptions):
    started = clock.perf_counter()
    t = time_seconds(time, time_unit)
    if ion_unit not in CURRENT_FACTORS or electrochemical_unit not in CURRENT_FACTORS:
        raise ValueError('DEMS 电荷积分要求电流单位 A/mA/uA/nA/pA')
    if electrochemical_sign not in (-1, 1) or not assumptions:
        raise ValueError('须显式给出电化学电流方向 ±1 及标定、收集效率、反应电荷等假设')
    ion = _vector(ion_current, '校正后的产物离子电流', len(t)) * CURRENT_FACTORS[ion_unit]
    ec = _vector(electrochemical_current, '电化学电流', len(t)) * CURRENT_FACTORS[electrochemical_unit]
    qms = _integral(t, ion, window_s)
    qec = _integral(t, ec, window_s) * electrochemical_sign
    if qec <= 0 or qms < 0:
        raise ValueError('积分电荷方向或背景无效：电化学电荷须为正，产物离子电荷须非负')
    n = _positive(n, '电子数 n')
    k = _positive(K_star_C_per_mol, 'K* (C/mol)')
    moles = qms / k
    fe = n * FARADAY * moles / qec
    warnings = ['须先对齐时间、扣除背景/电容电流并分离干扰；K* 已含传输效率，不能再乘一次收集效率']
    if fe > 1:
        warnings.append('FE 超过 100%，请复核标定、背景、电子数和电荷窗口；未自动截断')
    return _result('faradaic', {'time_unit': time_unit, 'ion_unit': ion_unit, 'electrochemical_unit': electrochemical_unit,
                                'window_s': window_s, 'K_star_C_per_mol': k, 'n': n,
                                'electrochemical_sign': electrochemical_sign, 'assumptions': assumptions}, started,
                   warnings, {'points': len(t)}, ion_charge_C=qms, electrochemical_charge_C=qec,
                   product_mol=moles, FE=fe, FE_percent=100 * fe)


def tpd(temperature, temperature_unit, signals, signal_unit, windows_K, prominence,
        time=None, time_unit=None, heating_rate_K_s=None, energy_method=None,
        prefactor_s=None, peak_temperatures_K=None, heating_rates_K_s=None):
    started = clock.perf_counter()
    temp = _vector(temperature, '温度')
    if temperature_unit == 'C':
        temp = temp + 273.15  # SI Celsius definition, BIPM.
    elif temperature_unit != 'K':
        raise ValueError('温度单位须显式为 K 或 C')
    if np.any(temp <= 0) or np.any(np.diff(temp) <= 0):
        raise ValueError('TPD 温度必须高于绝对零度且严格递增，请分开升温段')
    if not signal_unit or not signals or not np.isfinite(prominence) or prominence < 0:
        raise ValueError('须声明信号单位、物种信号及非负峰显著性阈值')
    if set(windows_K) != set(signals) or any(not windows_K[k] for k in signals):
        raise ValueError('每个 TPD 物种须显式指定至少一个积分窗口')
    t = time_seconds(time, time_unit) if time is not None else None
    if t is not None and len(t) != len(temp):
        raise ValueError('温度与时间长度不一致')
    beta = _positive(heating_rate_K_s, '升温速率') if heating_rate_K_s is not None else None
    warnings = ['离子流峰不是物种鉴定；信号必须先扣背景并校正碎片重叠；峰面积未自动换算为脱附量']
    results = {}
    for name, raw in signals.items():
        y = _vector(raw, 'TPD 信号 %s' % name, len(temp))
        indices, _ = find_peaks(y, prominence=prominence)
        peaks = [{'temperature_K': float(temp[i]), 'height': float(y[i])} for i in indices]
        areas = []
        for bounds in windows_K.get(name, []):
            area = _integral(temp, y, bounds)
            # Integrate through the measured nonlinear T(t) relationship when available.
            time_area = (_integral(t, y, [float(np.interp(bounds[0], temp, t)), float(np.interp(bounds[1], temp, t))])
                         if t is not None else area / beta if beta is not None else None)
            local = [p for p in peaks if bounds[0] <= p['temperature_K'] <= bounds[1]]
            areas.append({'window_K': bounds, 'area_signal_K': area, 'area_signal_s': time_area,
                          'peaks': local})
        results[name] = {'peaks': peaks, 'areas': areas}
    energy = None
    if energy_method == 'redhead':
        if beta is None:
            raise ValueError('Redhead 必须显式给出恒定升温速率')
        nu = _positive(prefactor_s, '假设指前因子 s^-1')
        # 经验默认值：实测升温速率的一致性容差 1%，不代表仪器精度。
        if t is not None and not np.allclose(np.diff(temp) / np.diff(t), beta, rtol=0.01, atol=0):
            raise ValueError('Redhead 要求恒定升温；实测速率与指定值不一致（1% 为经验检查阈值）')
        energy = {}
        for name, r in results.items():
            energy[name] = []
            for p in r['peaks']:
                tp = p['temperature_K']
                e = GAS_CONSTANT * tp * (np.log(nu * tp / beta) - 3.64)
                if e <= 0:
                    raise ValueError('指前因子/升温速率不适用于 Redhead 近似')
                energy[name].append({'peak_K': tp, 'E_kJ_mol': e / 1000})
        warnings.append('Redhead 假设一级脱附、无再吸附、恒定能垒及指前因子；prefactor_s 是用户假设，系统误差未量化')
        if t is not None:
            warnings.append('升温速率一致性容差 1% 是经验默认值')
    elif energy_method == 'kissinger':
        tp = _vector(peak_temperatures_K, '各升温速率下同一峰温')
        rates = _vector(heating_rates_K_s, '升温速率序列', len(tp))
        # 经验默认值：至少三个速率，避免两点总能确定一条直线。
        if len(tp) < 3 or np.any(tp <= 0) or np.any(rates <= 0) or len(np.unique(rates)) < 3 or np.ptp(tp) == 0:
            raise ValueError('Kissinger 至少需要三个不同正升温速率及对应的有效同一峰温')
        x, y = 1 / tp, np.log(rates / tp ** 2)
        slope, intercept = np.polyfit(x, y, 1)
        if slope >= 0:
            raise ValueError('Kissinger 斜率非负，不支持正活化能解释')
        residual = y - (slope * x + intercept)
        energy = {'E_kJ_mol': float(-slope * GAS_CONSTANT / 1000), 'slope': float(slope),
                  'intercept': float(intercept), 'residuals': residual.tolist(),
                  'r_squared': float(1 - np.sum(residual ** 2) / np.sum((y - y.mean()) ** 2))}
        warnings.append('Kissinger 假设同一脱附过程、各次恒速升温、动力学不随升温速率变化；回归残差不等于模型系统误差')
        warnings.append('至少三个不同升温速率是经验最低数据规则')
    elif energy_method is not None:
        raise ValueError('能量方法仅支持 redhead、kissinger 或空值')
    return _result('tpd', {'temperature_unit': temperature_unit, 'signal_unit': signal_unit, 'windows_K': windows_K,
                           'prominence': prominence, 'heating_rate_K_s': beta, 'energy_method': energy_method,
                           'prefactor_s': prefactor_s, 'peak_temperatures_K': peak_temperatures_K,
                           'heating_rates_K_s': heating_rates_K_s, 'time_unit': time_unit}, started, warnings,
                   {'species': len(signals), 'points': len(temp)}, species=results, energy=energy,
                   area_units={'temperature': signal_unit + '*K', 'time': signal_unit + '*s'})
