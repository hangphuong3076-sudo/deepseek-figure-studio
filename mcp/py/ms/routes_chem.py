"""Phase-1 HTTP chemistry API; every result echoes effective parameters."""
import re
from time import perf_counter

from . import chem, formula, labeling, library, route, store


LIBRARY_MATCH_DEFAULTS = {"top": 5, "mode": "identity", "ri": None, "ri_tol": None,
    "ion_tol_da": 0.5, "prefilter_k": 200, "exhaustive": False,
    "group_duplicates": True, "approximate": False}


def _required(body, key):
    if key not in body:
        raise ValueError("缺少必要参数：%s" % key)
    return body[key]


def _spectrum(body, ctx, key="peaks"):
    if "sha256" in body:
        scans = store.load(ctx["data_dir"], body["sha256"])
        index = chem.integer(_required(body, "scan_index"), "scan_index", 0)
        mz, intensity = store.scan(scans, index)
        if not scans["centroided"][index]:
            raise ValueError("当前扫描是轮廓谱，必须先在 HR-MS 模块执行质心化")
        if "charge" in body and scans["polarity"][index] and scans["polarity"][index] != (1 if body["charge"] > 0 else -1):
            raise ValueError("缓存扫描 polarity 与指定 charge 不一致")
        return list(map(list, zip(mz.tolist(), intensity.tolist())))
    if body.get("centroided") is not True:
        raise ValueError("必须显式确认 centroided=true；轮廓谱请先执行质心化")
    return _required(body, key)


@route("chem/formula/parse")
def parse_route(body, ctx):
    started = perf_counter()
    text = _required(body, "formula")
    counts = chem.parse_formula(text)
    try:
        rdbe = chem.rdbe(counts)
        warnings = []
    except ValueError as exc:
        rdbe, warnings = None, [str(exc)]
    return {"composition": counts, "formula": chem.format_formula(counts), "rdbe": rdbe,
            "summary": chem.summary("formula-parse", {"formula": text},
                                    {"atoms": sum(counts.values())}, warnings, started)}


@route("chem/mass")
def mass_route(body, ctx):
    started = perf_counter()
    counts = chem.composition(_required(body, "formula"))
    adduct = body.get("adduct")
    result = {"formula": chem.format_formula(counts),
              "monoisotopic_mass": chem.monoisotopic_mass(counts),
              "average_mass": chem.average_mass(counts), "unit": "Da"}
    if adduct is not None:
        result.update({"mz": chem.ion_mz(counts, adduct), "adduct": adduct,
                       "charge": chem.adduct_spec(adduct)["charge"]})
    result["summary"] = chem.summary("mass", {"formula": result["formula"], "adduct": adduct,
        "isotopes_version": chem.DATA["version"], "electron_mass_u": chem.ELECTRON_MASS,
        "ion_convention": "neutral_atoms_minus_signed_charge_electron_mass"},
        {"atoms": sum(counts.values())}, ["忽略结合能/电离能的质量贡献；平均质量基于表列代表天然丰度"], started)
    return result


@route("chem/isotope-pattern")
def isotope_route(body, ctx):
    if "charge" in body and body.get("adduct") is not None and body["charge"] != chem.adduct_spec(body["adduct"])["charge"]:
        raise ValueError("显式 charge 与 adduct 电荷不一致")
    result = chem.isotope_pattern(_required(body, "formula"), charge=body.get("charge", 1),
        adduct=body.get("adduct"), resolution=body.get("resolution"), min_rel=body.get("min_rel", 1e-4))
    if body.get("profile") is True:
        if body.get("resolution") is None:
            raise ValueError("Gaussian 轮廓需要显式指定 resolution")
        profile = chem.gaussian_profile(result["peaks"], body["resolution"],
            x=body.get("profile_mz"), points=body.get("profile_points", 4000))
        result["profile"] = profile
        result["summary"]["warnings"].extend(profile["summary"]["warnings"])
    result["summary"]["parameters"].update({"profile": body.get("profile", False),
        "profile_points": body.get("profile_points", 4000) if body.get("profile") else None,
        "profile_mz": body.get("profile_mz")})
    return result


@route("chem/formula-search")
def search_route(body, ctx):
    z = chem.charge_value(_required(body, "charge"))
    if body.get("polarity") is not None and body["polarity"] != (1 if z > 0 else -1):
        raise ValueError("polarity 与 charge 符号不一致")
    observed = body.get("isotopes_observed")
    envelope = None
    if "sha256" in body:
        scan = _spectrum(body, ctx)
        if "isotopes_observed" in body:
            raise ValueError("缓存同位素证据须使用 envelope_peak_indices 或 cluster_id 选择，不接受 isotopes_observed")
        if "envelope_peak_indices" in body and "cluster_id" in body:
            raise ValueError("envelope_peak_indices 与 cluster_id 只能选择一个")
        indices, cluster_parameters = [], None
        mode = "omitted"
        reason = "未显式选择包络，省略同位素评分；不使用全谱，请指定 envelope_peak_indices 或 cluster_id"
        if "envelope_peak_indices" in body:
            indices = body["envelope_peak_indices"]
            if (not isinstance(indices, list) or not indices or
                    any(isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(scan) for i in indices)):
                raise ValueError("envelope_peak_indices 必须是缓存扫描中有效峰索引的非空整数列表")
            if len(set(indices)) != len(indices):
                raise ValueError("envelope_peak_indices 不可重复")
            indices = sorted(indices)
            mode = "explicit_peak_indices"
            reason = "使用显式包络；所选 m/z 仅作为用户指定的单同位素假设"
        elif "cluster_id" in body:
            from . import spectrum as sp
            from .routes_hrms import TEMPLATES
            cluster_parameters = {k: TEMPLATES["hrms-small-molecule"][k] for k in
                ("max_charge", "tolerance_ppm", "tolerance_da", "min_peaks", "max_missing", "averagine_carbon_per_da")}
            clusters = sp.isotope_clusters([{"mz": mz, "intensity": intensity} for mz, intensity in scan],
                **cluster_parameters, polarity=1 if z > 0 else -1)
            cluster = next((c for c in clusters["clusters"] if c["id"] == body["cluster_id"]), None)
            if cluster is None or cluster["charge"] != z:
                raise ValueError("cluster_id 须为缓存扫描中与 charge 一致的同位素簇")
            indices = cluster["peak_indices"]
            mode = "explicit_cluster"
            reason = "使用显式簇包络；单同位素峰与竞争电荷假设仍须人工核对"
        if indices:
            mz = chem.finite(_required(body, "mz"), "mz", positive=True)
            ppm = chem.finite(_required(body, "tolerance_ppm"), "tolerance_ppm", positive=True)
            if not any(abs(scan[i][0]-mz) <= mz*ppm*1e-6 for i in indices):
                raise ValueError("所选包络须包含与 mz 在 tolerance_ppm 内一致的峰")
        observed = [scan[i] for i in indices] if indices else None
        envelope = {"source": mode, "automatic": False, "sha256": body["sha256"],
            "scan_index": body["scan_index"], "cluster_id": body.get("cluster_id"),
            "peak_indices": indices, "peaks_used": observed or [],
            "isotope_scoring": bool(indices), "reason": reason}
        if cluster_parameters is not None:
            envelope["cluster_parameters"] = {**cluster_parameters, "mode": "small_molecule",
                "polarity": 1 if z > 0 else -1}
    elif body.get("centroided") is not True:
        raise ValueError("分子式指认需要 centroided=true；轮廓谱须先质心化并提取候选 m/z")
    result = formula.search(_required(body, "mz"), _required(body, "tolerance_ppm"),
        _required(body, "charge"), _required(body, "adducts"), elements=body.get("elements"),
        rules=body.get("rules"), isotopes_observed=observed, top=body.get("top", 20))
    result["summary"]["parameters"].update({"centroided": True, "sha256": body.get("sha256"),
        "scan_index": body.get("scan_index"), "polarity": body.get("polarity"),
        "calibration": body.get("calibration")})
    if envelope is not None:
        result["summary"]["isotope_evidence"] = envelope
        result["summary"]["warnings"].append(envelope["reason"])
    if not body.get("calibration"):
        result["summary"]["warnings"].append("未提供校准记录，ppm 容差的仪器适用性待确认")
    return result


@route("chem/library/load")
def library_load_route(body, ctx):
    loaded = library.load(data_dir=ctx["data_dir"], path=body.get("path"),
        text=body.get("text"), format=body.get("format"), strict=body.get("strict", False))
    # The full in-memory library is available to Python; HTTP keeps peak arrays in its cache.
    return {"sha256": loaded["sha256"], "format": loaded["format"], "cache_hit": loaded["cache_hit"],
            "record_count": len(loaded["records"]),
            "records": [{k: v for k, v in r.items() if k != "peaks"} for r in loaded["records"]],
            "summary": loaded["summary"]}


@route("chem/library/record")
def library_record_route(body, ctx):
    return library.record(ctx["data_dir"], _required(body, "library_sha256"), _required(body, "record_id"))


@route("chem/library/match")
def library_match_route(body, ctx):
    query = _spectrum(body, ctx, "query_peaks")
    loaded = library.load_cached(ctx["data_dir"], _required(body, "library_sha256"))
    result = library.match(query, loaded, **{k: body.get(k, v) for k, v in LIBRARY_MATCH_DEFAULTS.items()})
    result["summary"]["parameters"].update({"centroided": True, "sha256": body.get("sha256"),
        "scan_index": body.get("scan_index"), "ionization": body.get("ionization")})
    return result


@route("chem/library/match-batch")
def library_match_batch_route(body, ctx):
    if body.get("centroided") is not True:
        raise ValueError("批量谱库查询须显式确认 centroided=true")
    loaded = library.load_cached(ctx["data_dir"], _required(body, "library_sha256"))
    return library.match_many(_required(body, "queries"), loaded,
        **{k: body.get(k, v) for k, v in LIBRARY_MATCH_DEFAULTS.items()})


@route("chem/labeling/correct")
def labeling_correct_route(body, ctx):
    return labeling.correct_natural_abundance(_required(body, "measured"), _required(body, "formula"),
        tracer=body.get("tracer", "13C"), tracer_purity=body.get("tracer_purity", 0.99),
        charge=body.get("charge", 1), derivatization=body.get("derivatization"))


@route("chem/labeling/gas")
def labeling_gas_route(body, ctx):
    return labeling.gas_enrichment(_required(body, "channels"), _required(body, "species"), _required(body, "tracer"))


@route("chem/validate")
def validate_route(body, ctx):
    """Cheap input checks for the confirmation panel, before search/convolution."""
    started = perf_counter()
    errors, warnings = [], []
    operation = body.get("operation")
    operations = {"formula/parse", "mass", "isotope-pattern", "formula-search", "library/load",
                  "library/match", "library/match-batch", "library/record", "labeling/correct", "labeling/gas"}
    if operation not in operations:
        errors.append("operation 必须是已支持的 chem 接口后缀")
    try:
        if operation in ("library/match", "library/match-batch"):
            for flag in ("approximate", "exhaustive"):
                if not isinstance(body.get(flag, False), bool):
                    errors.append(flag + " 必须是布尔值")
        if operation in ("library/match", "library/match-batch") and not isinstance(body.get("group_duplicates", True), bool):
            errors.append("group_duplicates 必须是布尔值")
        if operation == "library/record":
            sha = _required(body, "library_sha256")
            if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
                errors.append("谱库 SHA-256 必须是 64 位小写十六进制")
            record_id = _required(body, "record_id")
            if not isinstance(record_id, str) or not record_id:
                errors.append("record_id 必须是非空字符串")
        if operation == "library/match-batch":
            _required(body, "library_sha256")
            if body.get("centroided") is not True:
                errors.append("批量谱库查询须显式确认 centroided=true")
            queries = _required(body, "queries")
            if not isinstance(queries, list) or not queries:
                raise ValueError("queries 必须是非空质谱数组")
            for query in queries:
                chem.peak_array(query)
            chem.finite(body.get("ion_tol_da", 0.5), "ion_tol_da", nonnegative=True)
            chem.integer(body.get("prefilter_k", 200), "prefilter_k", 1)
            if body.get("mode", "identity") not in ("identity", "similarity"):
                errors.append("mode 必须为 identity 或 similarity")
            if (body.get("ri") is None) != (body.get("ri_tol") is None):
                errors.append("ri 和 ri_tol 需要同时提供")
        if body.get("mass_range") is not None:
            bounds = body["mass_range"]
            if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
                raise ValueError("mass_range 应为 [最小 m/z, 最大 m/z]")
            lo, hi = (chem.finite(v, "mass_range", positive=True) for v in bounds)
            if lo >= hi:
                errors.append("mass_range 下限必须小于上限")
        if "scan_count" in body:
            chem.integer(body["scan_count"], "scan_count", 1)
        if operation in ("formula/parse", "mass", "isotope-pattern", "labeling/correct"):
            counts = chem.composition(_required(body, "formula"))
            if body.get("adduct"):
                chem.ion_composition(counts, body["adduct"])
                if "charge" in body and chem.charge_value(body["charge"]) != chem.adduct_spec(body["adduct"])["charge"]:
                    errors.append("显式 charge 与 adduct 电荷不一致")
        if "charge" in body:
            chem.charge_value(body["charge"])
        if "resolution" in body and body["resolution"] is not None:
            chem.finite(body["resolution"], "resolution", positive=True)
        if operation in ("formula-search", "library/match"):
            if body.get("centroided") is not True and "sha256" not in body:
                errors.append("轮廓谱或未声明质心状态：请先质心化并声明 centroided=true")
            if "sha256" in body:
                if not isinstance(body["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", body["sha256"]):
                    errors.append("扫描 SHA-256 必须是 64 位小写十六进制")
                chem.integer(_required(body, "scan_index"), "scan_index", 0)
                warnings.append("执行时还将核对缓存扫描的 centroided 状态")
            if not body.get("calibration"):
                warnings.append("未提供校准记录；请确认质量容差")
            if "peaks" in body or "query_peaks" in body or "isotopes_observed" in body:
                values = chem.peak_array(body.get("query_peaks", body.get("isotopes_observed", body.get("peaks"))))
                if body.get("mass_range") is not None:
                    lo, hi = body["mass_range"]
                    if values[:, 0].min() < lo or values[:, 0].max() > hi:
                        errors.append("谱峰超出声明的 mass_range")
            if operation == "formula-search":
                mz = chem.finite(_required(body, "mz"), "mz", positive=True)
                chem.finite(_required(body, "tolerance_ppm"), "tolerance_ppm", positive=True)
                z = chem.charge_value(_required(body, "charge"))
                adducts = _required(body, "adducts")
                if not isinstance(adducts, list) or not adducts:
                    errors.append("adducts 需要非空列表")
                elif any(chem.adduct_spec(a)["charge"] != z for a in adducts):
                    errors.append("charge 与 adduct 电荷不一致")
                if body.get("polarity") is not None and body["polarity"] != (1 if z > 0 else -1):
                    errors.append("polarity 与 charge 不一致")
                if body.get("mass_range") is not None and not body["mass_range"][0] <= mz <= body["mass_range"][1]:
                    errors.append("mz 超出声明的 mass_range")
                formula.rule_options(body.get("rules"))
                elements = body.get("elements")
                elements = formula.DEFAULT_ELEMENTS if elements is None else elements
                if not isinstance(elements, dict) or not elements:
                    raise ValueError("elements 需要非空元素范围对象")
                for element, bounds in elements.items():
                    chem.isotope_rows(element)
                    if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
                        raise ValueError("元素范围应为 [最少数目, 最多数目]")
                    a, b = (chem.integer(v, "元素范围", 0) for v in bounds)
                    if a > b:
                        errors.append("元素下限不能大于上限")
            else:
                _required(body, "library_sha256")
                if "sha256" not in body:
                    chem.peak_array(_required(body, "query_peaks"))
                chem.finite(body.get("ion_tol_da", 0.5), "ion_tol_da", nonnegative=True)
                if body.get("mode", "identity") not in ("identity", "similarity"):
                    errors.append("mode 必须为 identity 或 similarity")
                if (body.get("ri") is None) != (body.get("ri_tol") is None):
                    errors.append("ri 和 ri_tol 需要同时提供")
        if body.get("mz_unit", "m/z") not in ("m/z", "Th"):
            errors.append("mz_unit 必须是 m/z 或 Th")
        if operation == "library/load" and (body.get("path") is None) == (body.get("text") is None):
            errors.append("谱库需要且只需提供 path 或 text")
        if operation == "library/load" and body.get("format") not in (None, "msp", "massbank", "jcamp"):
            errors.append("format 必须为 msp、massbank 或 jcamp")
        if operation == "labeling/gas":
            if (body.get("species"), body.get("tracer")) not in labeling.GAS_CASES:
                errors.append("不支持的气体/示踪组合")
            else:
                channels = _required(body, "channels")
                if not isinstance(channels, dict) or not channels:
                    raise ValueError("channels 需要非空通道信号对象")
                actual = {chem.integer(k, "通道 m/z", 1) for k in channels}
                for value in channels.values():
                    chem.finite(value, "通道信号", nonnegative=True)
                _, allowed, offsets = labeling.GAS_CASES[(body["species"], body["tracer"])]
                if not {allowed[0] + offset for offset in offsets} <= actual:
                    errors.append("缺少主要同位素通道")
                if actual - set(allowed):
                    errors.append("存在未定义的气体通道")
            warnings.append("确认已先做碎裂矩阵、背景和响应校正；18O 模型假定 17O=0")
        if operation == "labeling/correct":
            element, _, shift = labeling._tracer(body.get("tracer", "13C"))
            purity = chem.finite(body.get("tracer_purity", 0.99), "tracer_purity", positive=True)
            if purity > 1:
                errors.append("tracer_purity 不能大于 1")
            measured = _required(body, "measured")
            if not isinstance(measured, list) or not measured:
                errors.append("measured 必须是连续 M+k 通道数组")
            else:
                for value in measured:
                    chem.finite(value, "measured", nonnegative=True)
                n = counts.get(element, 0)
                if not n or len(measured) < n * shift + 1:
                    errors.append("示踪元素缺失或名义通道不足，需至少 n×质量差+1 个通道")
                if sum(measured) <= 0:
                    errors.append("measured 总信号必须大于 0")
            if body.get("derivatization") is not None:
                chem.composition(body["derivatization"])
            warnings.append("确认通道为完整名义质量簇、示踪纯度和衍生化保留原子式")
    except (ValueError, TypeError, KeyError) as exc:
        errors.append(str(exc))
    return {"valid": not errors, "errors": errors, "warnings": warnings,
            "summary": chem.summary("chem-validate", dict(body),
                {"blocking_errors": len(errors)}, warnings, started)}
