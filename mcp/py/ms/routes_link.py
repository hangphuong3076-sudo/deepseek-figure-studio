"""Explicit links between existing MS modules; preserve every step's evidence."""
from time import perf_counter

from . import route, routes_gcms, routes_hrms, routes_chem, routes_online, chem


def _object(body, key):
    value = body.get(key, {})
    if not isinstance(value, dict):
        raise ValueError("%s 必须是对象" % key)
    return value


def _finish(name, body, steps, started):
    summaries = {key: value["summary"] for key, value in steps.items() if "summary" in value}
    return {**steps, "summary": {"template": name, "parameters": body,
        "steps": summaries, "warnings": list(dict.fromkeys(w for s in summaries.values() for w in s.get("warnings", []))),
        "timings": {"total_s": perf_counter() - started}}}


def _confirmation(name, body):
    if body.get("confirmed") is not True:
        return {"requires_confirmation": True, "summary": {"template": name, "parameters": body,
                "warnings": ["请先预检并核对两步参数与经验默认值，再提交 confirmed=true"]}}


@route("link/gcms-library")
def gcms_library(body, ctx):
    started = perf_counter()
    gate = _confirmation("link/gcms-library", body)
    if gate:
        return gate
    request = {k: body[k] for k in ("sha256", "peak_id", "rt_min", "template", "parameters") if k in body}
    spectrum = routes_gcms.spectrum({**request, "confirmed": True}, ctx)
    if ("library_sha256" in body) == ("library" in body):
        raise ValueError("须且只能提供 library_sha256 或 library 加载请求")
    steps = {"spectrum": spectrum}
    library_sha = body.get("library_sha256")
    if library_sha is None:
        steps["library"] = routes_chem.library_load_route(_object(body, "library"), ctx)
        library_sha = steps["library"]["sha256"]
    match = _object(body, "match")
    if set(match) - {"top", "mode", "ri", "ri_tol", "ion_tol_da", "ionization"}:
        raise ValueError("match 含未知谱库匹配参数")
    steps["match"] = routes_chem.library_match_route({**match, "library_sha256": library_sha,
        "query_peaks": spectrum["query_peaks"], "centroided": True}, ctx)
    return _finish("link/gcms-library", body, steps, started)


@route("link/hrms-formula")
def hrms_formula(body, ctx):
    started = perf_counter()
    gate = _confirmation("link/hrms-formula", body)
    if gate:
        return gate
    peaks = routes_hrms.peaks(_object(body, "spectrum"), ctx)
    index = body.get("peak_index")
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(peaks["peaks"]):
        raise ValueError("peak_index 必须显式选择有效峰；不自动选择单同位素峰")
    selected = peaks["peaks"][index]
    search = _object(body, "search")
    if "mz" in search or "sha256" in search or "isotopes_observed" in search:
        raise ValueError("search 的 m/z 和同位素证据必须来自所选 HRMS 峰表")
    if "charge" not in search:
        raise ValueError("search 必须明确指定 charge；不能从不确定簇猜测电荷")
    polarity = peaks["summary"]["parameters"]["polarity"]
    charge = chem.charge_value(search["charge"])
    if polarity and (1 if charge > 0 else -1) != polarity:
        raise ValueError("search.charge 与 HRMS 极性不一致")
    result = routes_chem.search_route({**search, "mz": selected["mz"], "centroided": True,
        "polarity": polarity or None,
        "isotopes_observed": [[p["mz"], p["intensity"]] for p in peaks["peaks"]]}, ctx)
    return _finish("link/hrms-formula", body, {"peaks": peaks, "selected_peak": selected, "formula": result}, started)


@route("link/online-label")
def online_label(body, ctx):
    started = perf_counter()
    gate = _confirmation("link/online-label", body)
    if gate:
        return gate
    if body.get("corrections_confirmed") is not True:
        raise ValueError("须确认 corrections_confirmed=true：输入已做背景、响应和碎片干扰校正")
    channels = routes_online.channels(_object(body, "channels"), ctx)
    if not channels.get("data"):
        raise ValueError("通道须先显式对齐公共时间网格，不自动插值")
    data = channels["data"]
    if len(set(data.get("channel_units", {}).values())) > 1:
        raise ValueError("同位素通道单位不一致")
    label = _object(body, "label")
    if set(label) != {"species", "tracer"}:
        raise ValueError("label 必须且只包含 species、tracer")
    results = [routes_chem.labeling_gas_route({**label, "channels": {k: v[i] for k, v in data["channels"].items()}}, ctx)
               for i in range(len(data["time"]))]
    labeling = {"time_s": data["time"], "results": results,
                "summary": {"template": "online-label-series", "parameters": label,
                            "steps": [r["summary"] for r in results],
                            "warnings": list(dict.fromkeys(w for r in results for w in r["summary"].get("warnings", [])))}}
    return _finish("link/online-label", body, {"channels": channels, "labeling": labeling}, started)
