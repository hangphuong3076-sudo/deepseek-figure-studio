"""Pure battery cycling analysis; semantic columns, acquisition-order accounting."""

import math
import re
from statistics import median

import numpy as np


ROLES = ('cycle', 'step', 'state', 'time', 'voltage', 'current', 'capacity',
         'charge_capacity', 'discharge_capacity', 'c_rate')
SPECIFIC = 'mAh g⁻¹'


def _key(value):
    return re.sub(r'[\s_()<>/\[\]{}.-]+', '', str(value)).lower()


ALIASES = {
    'cycle': ('cycle', 'cycle index', 'cycle number', '循环', '循环序号', '循环号'),
    'step': ('step', 'step index', 'step number', '工步', '工步序号', '工步号'),
    'state': ('state', 'status', 'step type', 'step_type', '工步状态', '状态'),
    'time': ('time', 'total time', 'test time', '时间', '总时间', '测试时间'),
    'voltage': ('voltage', 'voltage_v', 'Ewe', 'Ecell', '电压'),
    'current': ('current', 'current_a', 'I', '电流'),
    'capacity': ('capacity', 'Q', 'Q-Q0', '容量', '比容量'),
    'charge_capacity': ('charge capacity', 'Q charge', '充电容量', '充电比容量'),
    'discharge_capacity': ('discharge capacity', 'Q discharge', '放电容量', '放电比容量'),
    'c_rate': ('c rate', 'rate', '倍率'),
}


def _semantic(value):
    text = str(value)
    # Strip only recognized physical units, retaining semantic suffixes otherwise.
    pattern = r'\s*[(/_\[]\s*(?:mAh(?:/g|\s*g⁻¹)?|Ah|mA|A|mV|V|s|min|h)\s*[)\]]?$'
    while re.search(pattern, text, re.IGNORECASE):
        text = re.sub(pattern, '', text, flags=re.IGNORECASE)
    key = _key(text)
    return next((role for role, names in ALIASES.items()
                 if key in {_key(n) for n in names}), None)


def _unit(name):
    match = re.search(r'(?:^|[(/_\s\[])(mAh\s*g⁻¹|mAh/g|mAh|Ah|mV|mA|V|A|min|s|h)\s*[)\]]?$', name)
    return match.group(1) if match else ''


def _number(value):
    if value is None or value == '':
        return None
    result = float(value)
    if not math.isfinite(result):
        raise ValueError('battery values must be finite')
    return result


def normalize_table(table, *, column_roles=None, units=None):
    """Resolve semantic roles and convert physical values to V, mA, s and mAh."""
    if not isinstance(table, dict):
        raise ValueError('table must be an object')
    warnings = list(table.get('warnings', []))
    if 'blocks' in table:
        if len(table['blocks']) != 1:
            raise ValueError('select one instrument dataset block before battery analysis')
        table = table['blocks'][0]
    columns, rows = table.get('columns'), table.get('rows')
    if not isinstance(columns, list) or not columns or not isinstance(rows, list) or not rows:
        raise ValueError('table requires nonempty columns and rows')
    meta = [dict(c) if isinstance(c, dict) else {'name': c} for c in columns]
    if any(not isinstance(c.get('name'), str) for c in meta):
        raise ValueError('column names must be strings')
    roles = column_roles or {}
    units = units or {}
    if not isinstance(roles, dict) or not isinstance(units, dict):
        raise ValueError('column_roles and units must be objects')
    resolved = {}
    for role, target in roles.items():
        if role not in ROLES:
            raise ValueError('unknown battery role: ' + str(role))
        matches = [i for i, c in enumerate(meta) if c['name'] == target] if isinstance(target, str) else [target]
        if len(matches) != 1 or type(matches[0]) is not int or not 0 <= matches[0] < len(meta):
            raise ValueError('invalid or ambiguous column for ' + role)
        if matches[0] in resolved.values():
            raise ValueError('one column cannot have multiple battery roles')
        resolved[role] = matches[0]
    # Resolve every declared semantic role before considering header aliases.
    for declared in (True, False):
        for role in ROLES:
            if role in resolved:
                continue
            available = [(i, c) for i, c in enumerate(meta) if i not in resolved.values()]
            candidates = [i for i, c in available if c.get('role') == role] if declared else [
                i for i, c in available
                if _semantic(c.get('quantity', '')) == role or _semantic(c['name']) == role]
            if len(candidates) > 1:
                raise ValueError('ambiguous battery column: ' + role)
            if candidates:
                resolved[role] = candidates[0]
    normalized = [{'name': c['name'], 'role': None, 'unit': c.get('unit', '')} for c in meta]
    converters = {}
    for role, i in resolved.items():
        unit = units.get(role, units.get(meta[i]['name'], meta[i].get('unit') or _unit(meta[i]['name'])))
        canonical, factor = unit, 1
        if role in ('voltage', 'current', 'time', 'capacity', 'charge_capacity', 'discharge_capacity'):
            if not unit:
                raise ValueError('missing physical unit for ' + role)
            physical = {
                'voltage': {'V': ('V', 1), 'mV': ('V', .001)},
                'current': {'A': ('mA', 1000), 'mA': ('mA', 1)},
                'time': {'s': ('s', 1), 'min': ('s', 60), 'h': ('s', 3600), 'HH:MM:SS': ('s', 1)},
            }.get(role, {'Ah': ('mAh', 1000), 'mAh': ('mAh', 1),
                         'mAh/g': (SPECIFIC, 1), SPECIFIC: (SPECIFIC, 1)})
            if unit not in physical:
                raise ValueError('unsupported unit for %s: %s' % (role, unit))
            canonical, factor = physical[unit]
        normalized[i] = {'name': meta[i]['name'], 'role': role, 'unit': canonical}
        converters[i] = (role, factor)
    output = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != len(meta):
            raise ValueError('table row width differs from columns')
        converted = list(row)
        for i, (role, factor) in converters.items():
            if role == 'state':
                continue
            value = row[i]
            if role == 'time' and isinstance(value, str) and ':' in value:
                parts = value.split(':')
                if len(parts) != 3:
                    raise ValueError('time must be HH:MM:SS')
                value = sum(float(v) * scale for v, scale in zip(parts, (3600, 60, 1)))
            value = _number(value)
            converted[i] = value * factor if value is not None else None
        output.append(converted)
    return {'columns': normalized, 'rows': output, 'warnings': list(dict.fromkeys(warnings))}


def _state(value):
    if value is None or value == '':
        return None
    text = _key(value)
    if any(s in text for s in ('discharge', 'dchg', '放电')):
        return 'discharge'
    if any(s in text for s in ('charge', 'chg', '充电')):
        return 'charge'
    if any(s in text for s in ('rest', '静置')):
        return 'rest'
    raise ValueError('unknown battery state: ' + str(value))


def _parameters(options):
    if options is not None and not isinstance(options, dict):
        raise ValueError('dq_dv must be an object')
    options = options or {}
    if set(options) - {'grid_points', 'window'}:
        raise ValueError('unknown dq_dv parameter')
    points, window = options.get('grid_points', 200), options.get('window', 7)
    if type(points) is not int or points < 3:
        raise ValueError('grid_points must be an integer >= 3')
    if type(window) is not int or window < 1 or window % 2 != 1 or window > points:
        raise ValueError('window must be odd, positive and <= grid_points')
    return {'grid_points': points, 'window': window,
            'method': 'linear interpolation; centered moving average Q; gradient'}


def analyze(table, *, column_roles=None, units=None, active_mass_mg=None,
            selected_cycles=None, dq_dv=None):
    """Analyze observed cycles without extrapolating missing branches or mass."""
    data = normalize_table(table, column_roles=column_roles, units=units)
    warnings = data['warnings']
    indices = {c['role']: i for i, c in enumerate(data['columns']) if c['role']}
    if not any(r in indices for r in ('capacity', 'charge_capacity', 'discharge_capacity')):
        if not {'current', 'time'} <= indices.keys():
            raise ValueError('capacity or current and time are required')
    if 'voltage' not in indices:
        warnings.append('missing_voltage: voltage-capacity and dQ/dV curves omitted')
    mass = _number(active_mass_mg)
    if mass is not None and mass <= 0:
        raise ValueError('active_mass_mg must be positive')
    capacity_units = {c['unit'] for c in data['columns'] if c['role'] and 'capacity' in c['role']}
    if len(capacity_units) > 1:
        raise ValueError('mixed absolute and specific capacity columns')
    specific = SPECIFIC in capacity_units
    unit = SPECIFIC if specific or mass is not None else 'mAh'
    if mass is None and not specific:
        warnings.append('missing_active_mass: absolute capacity preserved in mAh')
    params = _parameters(dq_dv)
    selected = [1, 2, 50, 100] if selected_cycles is None else selected_cycles
    if not isinstance(selected, list) or any(_number(v) is None for v in selected):
        raise ValueError('selected_cycles must be a list of cycle numbers')
    selected = [_number(v) for v in selected]
    rows = [{role: row[i] for role, i in indices.items()} for row in data['rows']]
    # Explicit state takes precedence even when current sign disagrees.
    for i, row in enumerate(rows):
        branch = _state(row.get('state'))
        if branch is None and row.get('current'):
            branch = 'charge' if row['current'] > 0 else 'discharge'
        if branch is None:
            candidates = []
            for b in ('charge', 'discharge'):
                key = b + '_capacity'
                value = row.get(key)
                previous = rows[i - 1] if i else {}
                following = rows[i + 1] if i + 1 < len(rows) else {}
                if value is not None and (
                    (previous.get('cycle') == row.get('cycle') and previous.get(key) is not None and value > previous[key])
                    or (following.get('cycle') == row.get('cycle') and following.get(key) is not None and following[key] > value)):
                    candidates.append(b)
            if len(candidates) == 1:
                branch = candidates[0]
            elif len(candidates) > 1:
                raise ValueError('ambiguous branch from separate capacity columns')
        row['branch'] = branch
    if not any(r['branch'] in ('charge', 'discharge') for r in rows):
        raise ValueError('cannot identify battery branches from state, current or separate capacities')
    inferred, previous = 1, None
    groups = {}
    if 'cycle' not in indices:
        warnings.append('inferred_cycles: discharge-to-charge transitions')
    for row in rows:
        branch = row['branch']
        if 'cycle' not in indices:
            if previous == 'discharge' and branch == 'charge':
                inferred += 1
            row['cycle'] = inferred
        if row.get('cycle') is None:
            raise ValueError('cycle values cannot be missing')
        if branch in ('charge', 'discharge'):
            previous = branch
        groups.setdefault(row['cycle'], []).append(row)
    cycles, curves, derivatives, rates = [], [], [], []
    for cycle, records in groups.items():
        capacities, starts = {}, []
        for branch in ('charge', 'discharge'):
            active = [r for r in records if r['branch'] == branch]
            if not active:
                capacities[branch] = None
                warnings.append('missing_branch:%s:%s' % (cycle, branch))
                continue
            separate = branch + '_capacity'
            key = separate if separate in indices else 'capacity' if 'capacity' in indices else None
            # I(t) always integrates to absolute mAh, regardless of other measured columns.
            if key is None and specific and mass is None:
                capacities[branch] = None
                warnings.append('missing_active_mass:%s:%s:integrated capacity and curves omitted; cannot convert mAh to %s'
                                % (cycle, branch, SPECIFIC))
                continue
            measured_specific = key is not None and data['columns'][indices[key]]['unit'] == SPECIFIC
            factor = 1000 / mass if mass is not None and not measured_specific else 1
            q, voltage, accumulated, last = [], [], 0., None
            if key == separate:
                values = [abs(r[key]) for r in records if r.get(key) is not None]
                origin = min(values) if values else None
                capacities[branch] = (max(values) - origin) * factor if values else None
                starts.append(origin)
            else:
                capacities[branch] = None
            for r in records:
                if r['branch'] != branch:
                    if key is None:
                        last = None
                    continue
                if key:
                    value = abs(r[key]) if r.get(key) is not None else None
                    if value is None:
                        warnings.append('missing_capacity:%s:%s' % (cycle, branch))
                        last = None
                        continue
                    if key == separate:
                        accumulated = value - origin
                    elif last is None:
                        if not q:
                            starts.append(value)
                        else:
                            accumulated += value
                    else:
                        old = abs(last[key])
                        accumulated += value - old if value >= old else value
                else:
                    if r.get('time') is None or r.get('current') is None:
                        raise ValueError('integration requires current and time on each branch row')
                    if last is not None:
                        dt = r['time'] - last['time']
                        if dt < 0:
                            warnings.append('time_reset:%s:%s:interval_skipped' % (cycle, branch))
                        else:
                            accumulated += (abs(r['current']) + abs(last['current'])) * dt / 7200
                q.append(accumulated * factor)
                voltage.append(r.get('voltage'))
                last = r
            if key != separate:
                capacities[branch] = q[-1] if q else None
            if cycle in selected and 'voltage' in indices:
                pairs = [(v, a) for v, a in zip(voltage, q) if v is not None]
                curve = {'cycle': cycle, 'branch': branch,
                         'capacity': [a for v, a in pairs], 'voltage_v': [v for v, a in pairs]}
                curves.append(curve)
                unique = {}
                for v, a in pairs:
                    unique.setdefault(v, []).append(a)
                if len(unique) < 3:
                    warnings.append('dq_dv_skipped:%s:%s:too_short_or_degenerate' % (cycle, branch))
                else:
                    x = sorted(unique)
                    y = [sum(unique[v]) / len(unique[v]) for v in x]
                    grid = np.linspace(x[0], x[-1], params['grid_points'])
                    interpolated = np.interp(grid, x, y)
                    half = params['window'] // 2
                    smoothed = np.convolve(np.pad(interpolated, (half, half), mode='edge'),
                                           np.ones(params['window']) / params['window'], mode='valid')
                    derivative = np.gradient(smoothed, grid)
                    if not np.isfinite(derivative).all():
                        raise ValueError('nonfinite dQ/dV result')
                    derivatives.append({'cycle': cycle, 'branch': branch, 'voltage_v': grid.tolist(),
                                        'dq_dv': derivative.tolist(), 'capacity_unit': unit})
        charge, discharge = capacities['charge'], capacities['discharge']
        completeness = 'unknown'
        if charge is None:
            completeness = 'discharge_only' if discharge is not None else 'unknown'
        elif discharge is None or any(v is not None and v > 0 for v in starts):
            completeness = 'partial'
        cycles.append({'cycle': cycle, 'charge_capacity': charge, 'discharge_capacity': discharge,
                       'coulombic_efficiency_pct': 100 * discharge / charge if charge and discharge is not None else None,
                       'retention_pct': None, 'completeness': completeness})
        currents = [abs(r['current']) for r in records if r['branch'] in ('charge', 'discharge') and r.get('current')]
        c_rates = [abs(r['c_rate']) for r in records if r.get('c_rate') is not None]
        rates.append((cycle, currents, median(currents) if currents else None,
                      median(c_rates) if c_rates else None))
    reference = next((c for c in cycles if c['discharge_capacity'] is not None and c['discharge_capacity'] > 0), None)
    for c in cycles:
        if reference and c['discharge_capacity'] is not None:
            c['retention_pct'] = 100 * c['discharge_capacity'] / reference['discharge_capacity']
    for cycle in selected:
        if cycle not in groups:
            warnings.append('selected_cycle_missing:%s' % cycle)
    stages, stage_currents, stage_rates = [], [], []
    for cycle, currents, representative, c_rate in rates:
        if not stages or representative is None or stages[-1]['current_ma'] is None or abs(representative - stages[-1]['current_ma']) > .05 * stages[-1]['current_ma']:
            stages.append({'start_cycle': cycle, 'end_cycle': cycle, 'current_ma': representative, 'c_rate': c_rate})
            stage_currents, stage_rates = [], []
        stage_currents.extend(currents)
        if c_rate is not None:
            stage_rates.append(c_rate)
        stages[-1].update(end_cycle=cycle, current_ma=median(stage_currents) if stage_currents else None,
                          c_rate=median(stage_rates) if stage_rates else None)
    result = {'schema_version': 'battery-analysis/v1', 'capacity_unit': unit,
              'warnings': list(dict.fromkeys(warnings)), 'reference_cycle': reference['cycle'] if reference else None,
              'cycles': cycles, 'voltage_capacity': curves, 'dq_dv': derivatives,
              'dq_dv_parameters': params, 'rate_stages': stages}
    # Keep the public result JSON-safe even for extreme finite inputs.
    def finite(value):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError('battery calculation overflow')
        if isinstance(value, dict):
            for item in value.values():
                finite(item)
        elif isinstance(value, list):
            for item in value:
                finite(item)
    finite(result)
    return result
