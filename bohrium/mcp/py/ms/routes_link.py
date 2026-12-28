"""Explicit links between existing MS modules; preserve every step's evidence."""
from time import perf_counter

from . import route, routes_gcms, routes_hrms, routes_chem, routes_online, chem, labeling as ms_labeling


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
    if set(match) - (routes_chem.LIBRARY_MATCH_DEFAULTS.keys() | {"ionization"}):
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
    adducts = search.get("adducts")
    if not isinstance(adducts, list) or not adducts or any(not isinstance(a, str) for a in adducts):
        raise ValueError("search.adducts 必须为非空列表")
    adduct_charges = {a: chem.adduct_spec(a)["charge"] for a in adducts}
    if charge not in adduct_charges.values():
        raise ValueError("search.adducts 须包含与 search.charge 一致的加合物")
    containing = [c for c in peaks["clusters"] if index in c["peak_indices"]]
    if "envelope_peak_indices" in body and "cluster_id" in body:
        raise ValueError("envelope_peak_indices 与 cluster_id 只能选择一个")
    indices = []
    source = "omitted"
    reason = "未显式选择包络，主结果省略同位素评分；不使用全谱，簇候选按假设分别返回"
    if "envelope_peak_indices" in body:
        indices = body["envelope_peak_indices"]
        if (not isinstance(indices, list) or not indices or
                any(isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(peaks["peaks"]) for i in indices)):
            raise ValueError("envelope_peak_indices 必须是有效峰索引的非空整数列表")
        if len(set(indices)) != len(indices) or index not in indices:
            raise ValueError("envelope_peak_indices 不可重复且须包含 peak_index")
        indices = sorted(indices)
        source = "explicit_peak_indices"
        reason = "使用显式包络；所选 m/z 仅作为用户指定的单同位素假设"
        containing = []
    elif "cluster_id" in body:
        cluster = next((c for c in containing if c["id"] == body["cluster_id"]), None)
        if cluster is None:
            raise ValueError("cluster_id 须为当前峰表中包含 peak_index 的同位素簇")
        if cluster["charge"] != charge:
            raise ValueError("cluster_id 的电荷与 search.charge 不一致；请分别评估电荷假设")
        containing = [cluster]
        indices = cluster["peak_indices"]
        source = "explicit_cluster"
        reason = "使用显式簇包络；主结果仅对应所选 m/z 假设，竞争单同位素假设分别返回"

    def evidence(used, mode, why, cluster_id=None):
        return {"source": mode, "automatic": mode == "cluster_hypothesis", "cluster_id": cluster_id,
                "peak_indices": list(used),
                "peaks_used": [[peaks["peaks"][i]["mz"], peaks["peaks"][i]["intensity"]] for i in used],
                "isotope_scoring": bool(used), "reason": why}

    def run_search(mz, z, isotope_evidence):
        compatible = [a for a in adducts if adduct_charges[a] == z]
        if not compatible:
            return None
        request = {**search, "charge": z, "adducts": compatible, "mz": mz,
                   "centroided": True, "polarity": polarity or None}
        if isotope_evidence["isotope_scoring"]:
            request["isotopes_observed"] = isotope_evidence["peaks_used"]
        result = routes_chem.search_route(request, ctx)
        result["summary"]["isotope_evidence"] = isotope_evidence
        result["summary"]["warnings"].append(isotope_evidence["reason"])
        return result

    envelope = evidence(indices, source, reason, body.get("cluster_id"))
    result = run_search(selected["mz"], charge, envelope)
    hypotheses = []
    for cluster in containing:
        used = evidence(cluster["peak_indices"], "cluster_hypothesis",
                        "自动枚举包含所选峰的间距簇，未选定包络；单同位素峰及电荷仍须人工核对", cluster["id"])
        for mono in cluster["monoisotopic_candidates"]:
            hypothesis_result = run_search(mono["monoisotopic_mz"], cluster["charge"], used)
            hypothesis_reason = used["reason"] if hypothesis_result is not None else \
                "未提供与此电荷一致的加合物，未搜索该假设；不自动猜加合物"
            hypotheses.append({"cluster_id": cluster["id"], "charge": cluster["charge"], **mono,
                "peak_indices": cluster["peak_indices"],
                "ambiguous": cluster["ambiguous"], "ambiguous_link": cluster["ambiguous_link"],
                "isotope_evidence": used if hypothesis_result is not None else
                    evidence([], "cluster_hypothesis", hypothesis_reason, cluster["id"]),
                "formula": hypothesis_result, "reason": hypothesis_reason})
    linked = _finish("link/hrms-formula", body,
        {"peaks": peaks, "selected_peak": selected, "formula": result,
         "envelope": envelope, "formula_hypotheses": hypotheses}, started)
    linked["summary"]["isotope_evidence"] = envelope
    linked["summary"]["warnings"] = list(dict.fromkeys(linked["summary"]["warnings"] +
        [h["reason"] for h in hypotheses]))
    return linked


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
    results = ms_labeling.gas_enrichment_series(
        data["channels"], label["species"], label["tracer"], len(data["time"])
    )
    step_summaries = [r["summary"] for r in results[:32]]
    all_warnings = list(dict.fromkeys(w for r in results for w in r["summary"].get("warnings", [])))
    if len(results) > 32:
        for r in results:
            r.pop("summary", None)
    labeling = {"time_s": data["time"], "results": results,
                "summary": {"template": "online-label-series", "parameters": label,
                            "counts": {"points": len(results), "step_summaries_retained": len(step_summaries)},
                            "steps": step_summaries,
                            "warnings": all_warnings}}
    return _finish("link/online-label", body, {"channels": channels, "labeling": labeling}, started)
