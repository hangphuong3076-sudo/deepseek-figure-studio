"""User-supplied open text libraries and transparent EI similarity scores.

Independent implementation from format specifications and published equations;
no NIST library or NIST executable search implementation is distributed.
"""
import hashlib
import json
import math
import re
from pathlib import Path
from time import perf_counter

import numpy as np

from . import NotFound, chem


PARSER_VERSION = "ms-library/1"
SCORE_SOURCE = "https://doi.org/10.1016/1044-0305(94)87009-8"
NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"


def _numeric(value, name):
    match = re.search(NUMBER, str(value))
    if not match:
        raise ValueError("谱库字段 %s 缺少数值：%s" % (name, value))
    return chem.finite(match[0], name, nonnegative=True)


def _pairs(line):
    # MSP annotations are quoted text following each pair; do not parse their digits.
    clean = re.sub(r'"[^"\n]*"', "", line).strip()
    tokens = re.findall(NUMBER, clean)
    remaining = re.sub(NUMBER, "", clean)
    if re.sub(r"[\s,;:()\[\]{}]+", "", remaining) or len(tokens) % 2:
        raise ValueError("谱库峰行必须是数值 m/z、强度配对：%s" % line)
    return [[float(tokens[i]), float(tokens[i + 1])] for i in range(0, len(tokens), 2)]


def _record(metadata, peaks, expected=None):
    if expected is not None and len(peaks) != expected:
        raise ValueError("谱库峰数不符：声明 %d，实际 %d" % (expected, len(peaks)))
    normalized = {re.sub(r"[\s_#-]", "", k).lower(): v for k, v in metadata.items()}
    def field(*keys):
        return next((normalized[k] for k in keys if k in normalized), None)
    name = field("name", "title", "ch$name", "recordtitle")
    if not name:
        raise ValueError("谱库条目缺少 Name/TITLE/CH$NAME")
    result = {"name": name, "formula": field("formula", "molecularformula", "ch$formula", "molform"),
              "mw": None, "exact_mass": None, "cas": field("cas", "casno", "casregistryno"),
              "ri": None, "peaks": chem.peak_array(peaks).tolist(), "metadata": metadata}
    for target, keys in [("mw", ("mw", "molecularweight", "molecularweightvalue")),
                          ("exact_mass", ("ch$exactmass", "exactmass")),
                          ("ri", ("ri", "retentionindex", "retentionindices", "kovatsri", "kovatsindex"))]:
        value = field(*keys)
        if value is not None:
            result[target] = _numeric(value, target)
    if result["ri"] is None:
        for key, value in metadata.items():
            if key.upper() in ("COMMENTS", "COMMENT", "AC$CHROMATOGRAPHY"):
                match = re.search(r"(?:\bRI\b|RETENTION[_ ]INDEX|KOVATS[_ ](?:RI|INDEX))\s*[:= ]\s*(" + NUMBER + ")", str(value), re.I)
                if match:
                    result["ri"] = chem.finite(match[1], "RI", nonnegative=True)
    if result["cas"] is None:
        links = metadata.get("CH$LINK", "")
        match = re.search(r"\bCAS\s+(\d+-\d+-\d+)", links)
        if match:
            result["cas"] = match[1]
    return result


def _pack(records, format_name, started):
    if not records:
        raise ValueError("谱库没有可用谱图")
    for index, record in enumerate(records):
        record["id"] = str(index)
    return {"schema": PARSER_VERSION, "format": format_name, "records": records,
            "summary": chem.summary("library-load", {"format": format_name},
                {"records": len(records), "peaks": sum(len(r["peaks"]) for r in records)},
                ["仅加载用户提供的谱库；来源、许可、离子化方式和 RI 色谱条件需用户确认"], started)}


def load_msp(text):
    started = perf_counter()
    records, metadata, peaks = [], {}, []
    expected, reading = None, False
    def finish():
        if metadata:
            if expected is None:
                raise ValueError("MSP 条目缺少 Num Peaks")
            records.append(_record(metadata.copy(), peaks[:], expected))
    for line in text.splitlines():
        line = line.strip().lstrip("\ufeff")
        if not line:
            continue
        match = re.match(r"^([A-Za-z][^:]*):\s*(.*)$", line)
        if match:
            key, value = match.groups()
            if key.strip().lower() == "name" and metadata:
                finish()
                metadata, peaks, expected, reading = {}, [], None, False
            # NIST exports may append NIST# to the CAS# line after a semicolon.
            if re.sub(r"[\s#]", "", key).lower() == "cas":
                value = value.split(";", 1)[0]
            metadata[key.strip()] = value.strip()
            if re.sub(r"\s", "", key).lower() in ("numpeaks", "numpeak"):
                expected = chem.integer(value.strip(), "Num Peaks", 1)
                reading = True
        elif reading:
            peaks.extend(_pairs(line))
        else:
            raise ValueError("MSP 峰表之前有无法解析的内容：%s" % line)
    finish()
    return _pack(records, "msp", started)


def load_massbank(text):
    started = perf_counter()
    records = []
    for block in re.split(r"(?m)^//\s*$", text):
        if not block.strip():
            continue
        metadata, peaks, expected, reading = {}, [], None, False
        last_key = None
        for line in block.splitlines():
            line = line.strip().lstrip("\ufeff")
            if not line:
                continue
            if line.startswith("PK$PEAK:"):
                reading = True
                continue
            if reading:
                values = line.split()
                if len(values) not in (2, 3) or any(re.fullmatch(NUMBER, x) is None for x in values):
                    raise ValueError("MassBank 峰表需要 m/z、绝对强度及可选相对强度：%s" % line)
                peaks.append([float(values[0]), float(values[1])])
            else:
                match = re.match(r"([^:]+):\s*(.*)", line)
                if not match:
                    if last_key == "PK$ANNOTATION":
                        metadata[last_key] += "\n" + line
                        continue
                    raise ValueError("MassBank 元数据行无法解析：%s" % line)
                key, value = match.groups()
                metadata[key] = metadata.get(key, "") + ("; " if key in metadata else "") + value
                last_key = key
                if key == "PK$NUM_PEAK":
                    expected = chem.integer(value, "PK$NUM_PEAK", 1)
        if expected is None:
            raise ValueError("MassBank 条目缺少 PK$NUM_PEAK")
        records.append(_record(metadata, peaks, expected))
    return _pack(records, "massbank", started)


def load_jcamp(text):
    """JCAMP-DX MS discrete (XY..XY) AFFN/PAC peak tables, including LINK children.

    ASDF compressed tables and continuous/NTUPLES data require a reader/centroiding
    upstream and are explicitly rejected rather than partly interpreted.
    """
    started = perf_counter()
    records, metadata, peaks = [], {}, []
    reading = False
    def finish():
        if not metadata:
            return
        kind = metadata.get("DATA TYPE", "").upper()
        if kind == "LINK":
            return
        if "MASS SPECTRUM" not in kind or "CONTINUOUS" in kind:
            raise ValueError("JCAMP 必须是离散 MASS SPECTRUM 峰表；轮廓谱须先质心化")
        xf = chem.finite(metadata.get("XFACTOR", 1), "XFACTOR", positive=True)
        yf = chem.finite(metadata.get("YFACTOR", 1), "YFACTOR", positive=True)
        expected = chem.integer(metadata["NPOINTS"], "NPOINTS", 1) if "NPOINTS" in metadata else None
        records.append(_record(metadata.copy(), [[x * xf, y * yf] for x, y in peaks], expected))
    for raw in text.splitlines():
        line = raw.split("$$", 1)[0].strip().lstrip("\ufeff")
        if not line:
            continue
        if line.startswith("##"):
            match = re.fullmatch(r"##([^=]+)=(.*)", line)
            if not match:
                raise ValueError("JCAMP 标签缺少 =：%s" % line)
            key, value = match[1].strip().upper(), match[2].strip()
            if key == "TITLE" and metadata:
                finish()
                metadata, peaks = {}, []
            if key == "END":
                finish()
                metadata, peaks, reading = {}, [], False
                continue
            reading = False
            if key in ("XYDATA", "NTUPLES", "DATA TABLE"):
                raise ValueError("此谱库接口不支持 JCAMP 轮廓/NTUPLES；请先读取并质心化")
            if key == "PEAK TABLE":
                if value.replace(" ", "").upper() != "(XY..XY)":
                    raise ValueError("JCAMP 谱库仅支持 (XY..XY) 峰表")
                reading = True
            metadata[key] = value
        elif reading:
            peaks.extend(_pairs(line))
        else:
            raise ValueError("JCAMP 数据位于峰表之外：%s" % line)
    finish()
    return _pack(records, "jcamp", started)


def load(source=None, data_dir=None, *, path=None, text=None, format=None):
    started = perf_counter()
    if source is not None:
        if path is not None or text is not None:
            raise ValueError("source 与 path/text 不能同时提供")
        if isinstance(source, Path):
            path = source
        else:
            text = source
    if (path is None) == (text is None):
        raise ValueError("请提供且仅提供一个 path 或 text")
    if path is not None:
        raw = Path(path).read_bytes()
    elif isinstance(text, bytes):
        raw = text
    elif isinstance(text, str):
        raw = text.encode("utf-8")
    else:
        raise ValueError("谱库 text 必须是文本或字节")
    sha256 = hashlib.sha256(raw).hexdigest()
    try:
        decoded = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("谱库文本需使用 UTF-8 编码；请先按原始编码转码") from exc
    if format is None:
        format = "jcamp" if decoded.lstrip().startswith("##") else "massbank" if "PK$PEAK:" in decoded else "msp"
    parsers = {"msp": load_msp, "massbank": load_massbank, "jcamp": load_jcamp}
    if format not in parsers:
        raise ValueError("format 必须为 msp、massbank 或 jcamp")
    cache_path = Path(data_dir) / "ms_library_cache" / (sha256 + ".json") if data_dir is not None else None
    result, cache_hit = None, False
    if cache_path is not None and cache_path.exists():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("schema") == PARSER_VERSION and cached.get("format") == format:
            result, cache_hit = cached, True
    if result is None:
        result = parsers[format](decoded)
        result["sha256"] = sha256
        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    result["cache_hit"] = cache_hit
    result["summary"] = chem.summary("library-load", {"format": format, "sha256": sha256,
        "path": str(path) if path is not None else None, "parser_version": PARSER_VERSION},
        {"records": len(result["records"]), "cache_hit": cache_hit},
        ["仅加载用户谱库；许可、离子化方式和 RI 的柱型及温度程序需人工确认"], started)
    return result


def load_cached(data_dir, sha256):
    if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("谱库 SHA-256 必须是 64 位小写十六进制")
    path = Path(data_dir) / "ms_library_cache" / (sha256 + ".json")
    if not path.is_file():
        raise NotFound("谱库缓存不存在，请重新加载用户谱库")
    result = json.loads(path.read_text(encoding="utf-8"))
    if result.get("schema") != PARSER_VERSION:
        raise ValueError("谱库缓存版本过旧，请重新加载")
    return result


def _alignment(query, reference, tolerance):
    possible = []
    for i, mz in enumerate(query[:, 0]):
        start = np.searchsorted(reference[:, 0], mz - tolerance, side="left")
        end = np.searchsorted(reference[:, 0], mz + tolerance, side="right")
        possible.extend((abs(mz - reference[j, 0]), i, j) for j in range(start, end))
    used_q, used_r, matches = set(), set(), []
    for _, i, j in sorted(possible):
        if i not in used_q and j not in used_r:
            matches.append((i, j))
            used_q.add(i)
            used_r.add(j)
    return sorted(matches, key=lambda pair: reference[pair[1], 0])


def _scores(query, reference, tolerance):
    pairs = _alignment(query, reference, tolerance)
    if not pairs:
        return {"weighted_dot": 0.0, "reverse_match": 0.0, "neighbor_ratio": 0.0,
                "composite": 0.0, "matched_peaks": 0}
    qi, ri = np.array(pairs, dtype=int).T
    # Stein & Scott optimized exponents m/z^3 * intensity^0.6; scaling cancels.
    mass_scale = max(query[:, 0].max(), reference[:, 0].max())
    qw = (query[:, 0] / mass_scale)**3 * (query[:, 1] / query[:, 1].max())**0.6
    rw = (reference[:, 0] / mass_scale)**3 * (reference[:, 1] / reference[:, 1].max())**0.6
    # Both matched masses use the reference bin, as in a shared aligned mass grid.
    qw[qi] = (reference[ri, 0] / mass_scale)**3 * (query[qi, 1] / query[:, 1].max())**0.6
    dot = float(np.dot(qw[qi], rw[ri]))
    forward = float(np.clip(dot**2 / (np.dot(qw, qw) * np.dot(rw, rw)), 0, 1))
    reverse = float(np.clip(dot**2 / (np.dot(qw[qi], qw[qi]) * np.dot(rw, rw)), 0, 1))
    ratio = 0.0
    if len(pairs) > 1:
        # min(r, 1/r), r=(I_q[i]/I_q[i-1])/(I_r[i]/I_r[i-1]).
        logs = np.diff(np.log(query[qi, 1])) - np.diff(np.log(reference[ri, 1]))
        ratio = float(np.mean(np.exp(-np.abs(logs))))
    composite = (len(query) * forward + len(pairs) * ratio) / (len(query) + len(pairs)) if len(pairs) > 1 else forward
    return {"weighted_dot": forward, "reverse_match": reverse, "neighbor_ratio": ratio,
            "composite": composite, "matched_peaks": len(pairs)}


def match(query_peaks, library, top=5, mode="identity", ri=None, ri_tol=None, ion_tol_da=0.5):
    started = perf_counter()
    if mode not in ("identity", "similarity"):
        raise ValueError("mode 必须为 identity 或 similarity")
    query = chem.peak_array(query_peaks)
    tolerance = chem.finite(ion_tol_da, "ion_tol_da", nonnegative=True)
    top = chem.integer(top, "top", 1)
    if (ri is None) != (ri_tol is None):
        raise ValueError("RI 约束需同时提供 ri 和 ri_tol，且确认柱型/温度条件一致")
    if ri is not None:
        ri, ri_tol = chem.finite(ri, "ri", nonnegative=True), chem.finite(ri_tol, "ri_tol", positive=True)
    records = library.get("records") if isinstance(library, dict) else library
    if not isinstance(records, list) or not records:
        raise ValueError("library 必须包含非空 records")
    hits, filtered = [], 0
    for record in records:
        scores = _scores(query, chem.peak_array(record["peaks"]), tolerance)
        delta_ri = abs(chem.finite(record["ri"], "谱库 RI", nonnegative=True) - ri) if ri is not None and record.get("ri") is not None else None
        if mode == "identity" and delta_ri is not None and delta_ri > ri_tol:
            filtered += 1
            continue
        penalty = math.exp(-0.5 * (delta_ri / ri_tol)**2) if delta_ri is not None else 1.0
        spectral_score = scores["composite"] if mode == "identity" else scores["weighted_dot"]
        score = spectral_score * penalty
        # Empirical thresholds; these statuses never establish identification.
        status = "low confidence" if score < 0.7 or scores["matched_peaks"] < 3 else "supported by RI" if delta_ri is not None and delta_ri <= ri_tol else "tentative"
        hits.append({"id": record.get("id"), "name": record["name"], "formula": record.get("formula"),
                     "cas": record.get("cas"), "ri": record.get("ri"), "ri_delta": delta_ri,
                     "ri_penalty": penalty, "score": score, "status": status,
                     "status_label": {"tentative": "暂定候选", "supported by RI": "RI 支持的候选", "low confidence": "低置信度候选"}[status],
                     **scores})
    hits.sort(key=lambda hit: (-hit["score"], hit["name"]))
    gap = hits[0]["score"] - hits[1]["score"] if len(hits) > 1 else None
    ambiguity = {"candidate_count": len(hits), "top1_top2_score_gap": gap,
                 "ambiguous": len(hits) > 1 and gap < 0.05}
    for hit in hits[:top]:
        hit["ambiguity"] = dict(ambiguity)
    warnings = [chem.EMPIRICAL, "相似度分数不是鉴定概率，也不等同于商业 NIST Match Factor",
                "EI 及其他离子化条件、能量、RI 柱型和温度程序须匹配；缺失 RI 的条目不能获得 RI 支持"]
    return {"hits": hits[:top], "ambiguity": ambiguity,
            "summary": chem.summary("library-" + mode, {"top": top, "mode": mode, "ri": ri,
                "ri_tol": ri_tol, "ion_tol_da": tolerance, "mz_exponent": 3, "intensity_exponent": 0.6,
                "score_definition": "squared-cosine-with-valid-neighbor-pairs",
                "score_source": SCORE_SOURCE, "confidence_min_score": 0.7, "confidence_min_matched_peaks": 3,
                "ambiguity_gap_threshold": 0.05, "library_sha256": library.get("sha256") if isinstance(library, dict) else None},
                {"library_records": len(records), "ri_filtered": filtered, "returned": min(top, len(hits))}, warnings, started)}
