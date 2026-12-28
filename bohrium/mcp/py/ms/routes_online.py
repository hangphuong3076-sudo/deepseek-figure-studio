import inspect
import hashlib
import json
import time

from . import route, store
from . import online


def _run(name, body, ctx):
    if 'batch' in body:
        return _batch(name, body, ctx)
    parameters = dict(body)
    template = parameters.pop('template', None)
    if template is not None and template not in online.TEMPLATES:
        raise ValueError('未知在线质谱模板：%s' % template)
    if template is not None and name not in online.TEMPLATES[template]['steps']:
        raise ValueError('此步骤不属于所选在线质谱模板')
    sha256 = parameters.pop('sha256', None)
    if sha256 is not None:
        if 'data' in parameters or 'scans' in parameters:
            raise ValueError('缓存与内联数据只能提供一种')
        if name != 'channels':
            raise ValueError('扫描缓存须先通过 online/channels 提取并确认质量窗口')
        parameters['scans'] = store.load(ctx['data_dir'], sha256)
    if 'scans' in parameters and sha256 is None:
        raise ValueError('原始 scans 仅通过缓存加载；小数据请使用内联 data')
    fn = getattr(online, name)
    sig = inspect.signature(fn)
    unknown = set(parameters) - set(sig.parameters)
    missing = [k for k, v in sig.parameters.items() if v.default is inspect.Parameter.empty and k not in parameters]
    if unknown or missing:
        raise ValueError('在线质谱参数无效；未知：%s；缺少：%s' % ('、'.join(sorted(unknown)), '、'.join(missing)))
    try:
        result = fn(**parameters)
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError('在线质谱输入字段缺失或类型无效：%s' % exc) from exc
    result['summary']['input_sha256'] = hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, allow_nan=False).encode('utf8')).hexdigest()
    if isinstance(parameters.get('data'), dict):
        data = parameters['data']
        result['summary']['input_metadata'] = {k: data.get(k) for k in ('time_unit', 'channel_units', 'detectors', 'source') if k in data}
    if template is not None:
        result['summary']['template'] = template
        result['summary']['template_parameters'] = online.TEMPLATES[template]
    if sha256 is not None:
        result['summary']['parameters']['sha256'] = sha256
    return result


def _batch(name, body, ctx):
    """One shared parameter set, one rectangular aligned table, one summary."""
    started = time.perf_counter()
    if name not in ('channels', 'background', 'unmix', 'align', 'validate'):
        raise ValueError('批量通道分析仅支持 channels/background/unmix/align/validate')
    if set(body) - {'batch', 'parameters'} or not isinstance(body.get('parameters'), dict):
        raise ValueError('批量请求须为 batch 与共享 parameters')
    shared = body['parameters']
    if set(shared) & {'data', 'sha256', 'scans', 'batch'}:
        raise ValueError('共享参数中不能包含样品数据或嵌套批次')
    samples = body['batch']
    if not isinstance(samples, list) or not samples:
        raise ValueError('批次必须包含样品')
    results, columns, values, warnings, ids = [], ['time_s'], [], [], set()
    common_time = None
    for sample in samples:
        if not isinstance(sample, dict) or set(sample) != {'id', 'data'} or not isinstance(sample['id'], str) or not sample['id']:
            raise ValueError('每个批次样品必须提供非空 id 和 data')
        if sample['id'] in ids:
            raise ValueError('批次样品 id 重复')
        ids.add(sample['id'])
        result = _run(name, {**shared, 'data': sample['data']}, ctx)
        if result.get('requires_confirmation'):
            raise ValueError('批量对齐前必须先逐样品预览并确认偏移')
        results.append({'id': sample['id'], 'result': result})
        warnings.extend(result['summary']['warnings'])
        if name == 'validate':
            continue
        curve = result.get('data') or result.get('preview')
        if name == 'unmix':
            curve = {'time': result['time_s'], 'channels': result['species_signals']}
        if not curve or not curve.get('channels'):
            raise ValueError('批次含未确认或不可分离的样品；请先分别预检并显式对齐公共时间网格')
        if common_time is None:
            common_time = curve['time']
        elif common_time != curve['time']:
            raise ValueError('批量分析须先显式对齐同一时间网格；不自动插值样品')
        for key, signal in curve['channels'].items():
            columns.append(sample['id'] + ' / ' + key)
            values.append(signal)
    table = ({'columns': columns, 'rows': [[t] + [v[i] for v in values] for i, t in enumerate(common_time)]}
             if common_time is not None else {'columns': ['sample', 'valid', 'errors'],
                                              'rows': [[r['id'], r['result']['valid'], r['result']['errors']] for r in results]})
    out = online._result(name, shared, started, list(dict.fromkeys(warnings)), {'samples': len(samples)},
                         samples=results, aligned_table=table, job_count=1)
    out['summary']['template'] = shared.get('template', 'online/' + name)
    return out


@route('online/validate')
def validate(body, ctx):
    return _run('validate', body, ctx)


@route('online/channels')
def channels(body, ctx):
    return _run('channels', body, ctx)


@route('online/align')
def align(body, ctx):
    return _run('align', body, ctx)


@route('online/background')
def background(body, ctx):
    return _run('background', body, ctx)


@route('online/unmix')
def unmix(body, ctx):
    return _run('unmix', body, ctx)


@route('online/calibrate')
def calibrate(body, ctx):
    return _run('calibrate', body, ctx)


@route('online/faradaic')
def faradaic(body, ctx):
    return _run('faradaic', body, ctx)


@route('online/tpd')
def tpd(body, ctx):
    return _run('tpd', body, ctx)
