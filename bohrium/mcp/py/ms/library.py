"""User-supplied open text libraries and transparent EI similarity scores.

Independent implementation from format specifications and published equations;
no NIST library or NIST executable search implementation is distributed.
"""
import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from functools import lru_cache
from pathlib import Path
from time import perf_counter

import numpy as np
from scipy import sparse

from . import NotFound, chem


PARSER_VERSION = "ms-library/2"
INDEX_VERSION = "nominal-stein-scott/3"
SCORE_SOURCE = "https://doi.org/10.1016/1044-0305(94)87009-8"
NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_NUMBER_RE = re.compile(NUMBER)
_QUOTE_RE = re.compile(r'"[^"\n]*"')
_SEP_RE = re.compile(r"[\s,;:()\[\]{}]+")
_FAST_SPLIT_RE = re.compile(r"[\s,;]+")
_MSP_TAG_RE = re.compile(r"^([A-Za-z][^:]*):\s*(.*)$")
_NORM_KEY_RE = re.compile(r"[\s_#-]")
_CAS_KEY_RE = re.compile(r"[\s#]")
_WS_RE = re.compile(r"\s")


def _numeric(value, name):
    match = _NUMBER_RE.fullmatch(str(value).strip())
    if not match:
        raise ValueError("谱库字段 %s 缺少数值：%s" % (name, value))
    return chem.finite(match[0], name, nonnegative=True)


def _pairs(line):
    if '"' not in line and not any(c in line for c in "()[]{}"):
        stripped = line.strip(" \t\r\n,;:")
        if stripped:
            parts = _FAST_SPLIT_RE.split(stripped)
            if len(parts) >= 2 and len(parts) % 2 == 0 and all(_NUMBER_RE.fullmatch(p) for p in parts):
                return [[float(parts[i]), float(parts[i + 1])] for i in range(0, len(parts), 2)]
    # MSP annotations are quoted text following each pair; do not parse their digits.
    clean = _QUOTE_RE.sub("", line).strip()
    tokens = _NUMBER_RE.findall(clean)
    remaining = _NUMBER_RE.sub("", clean)
    if _SEP_RE.sub("", remaining) or len(tokens) % 2:
        raise ValueError("谱库峰行必须是数值 m/z、强度配对：%s" % line)
    return [[float(tokens[i]), float(tokens[i + 1])] for i in range(0, len(tokens), 2)]


def _record(metadata, peaks, expected=None, diagnostics=None, strict=False):
    if expected is not None and len(peaks) != expected:
        raise ValueError("谱库峰数不符：声明 %d，实际 %d" % (expected, len(peaks)))
    normalized = {_NORM_KEY_RE.sub("", k).lower(): v for k, v in metadata.items()}
    def field(*keys):
        return next((normalized[k] for k in keys if k in normalized), None)
    name = field("name", "title", "ch$name", "recordtitle")
    if not name or not str(name).strip():
        raise ValueError("谱库条目缺少 Name/TITLE/CH$NAME")
    result = {"name": name, "formula": field("formula", "molecularformula", "ch$formula", "molform"),
              "mw": None, "exact_mass": None, "cas": field("cas", "casno", "casregistryno"),
              "ri": None, "rt_min": None, "peaks": chem.peak_array(peaks).tolist(), "metadata": metadata}
    for target, keys in [("mw", ("mw", "molecularweight", "molecularweightvalue")),
                          ("exact_mass", ("ch$exactmass", "exactmass")),
                          ("ri", ("ri", "retentionindex", "retentionindices", "kovatsri", "kovatsindex")),
                          ("rt_min", ("retentiontime", "rt", "retentiontimemin"))]:
        value = field(*keys)
        if value is not None:
            try:
                result[target] = _numeric(value, target)
            except ValueError:
                if strict:
                    raise
                if diagnostics is not None:
                    diagnostics["optional_numeric_invalid"][target] += 1
    if result["ri"] is None:
        for key, value in metadata.items():
            if key.upper() in ("COMMENTS", "COMMENT", "AC$CHROMATOGRAPHY"):
                match = re.search(r"(?:\bRI\b|RETENTION[_ ]INDEX|KOVATS[_ ](?:RI|INDEX))\s*[:= ]\s*(" + NUMBER + ")", str(value), re.I)
                if match:
                    try:
                        result["ri"] = chem.finite(match[1], "RI", nonnegative=True)
                    except ValueError:
                        if strict:
                            raise
                        if diagnostics is not None:
                            diagnostics["optional_numeric_invalid"]["ri"] += 1
    for key, value in metadata.items():
        if key.upper() == "AC$CHROMATOGRAPHY":
            for label, raw in re.findall(r"(?:^|;\s*)RETENTION_(INDEX|TIME)\s+([^;]*)", value, re.I):
                target = "ri" if label.upper() == "INDEX" else "rt_min"
                # RI numeric values were handled by the comment-compatible path above.
                if target == "ri" and re.fullmatch(NUMBER, raw.strip()):
                    continue
                try:
                    result[target] = _numeric(raw, target)
                except ValueError:
                    if strict:
                        raise
                    if diagnostics is not None:
                        diagnostics["optional_numeric_invalid"][target] += 1
    if result["cas"] is None:
        links = metadata.get("CH$LINK", "")
        match = re.search(r"\bCAS\s+(\d+-\d+-\d+)", links)
        if match:
            result["cas"] = match[1]
    return result


def _diagnostics():
    return {"records_seen": 0, "records_skipped": 0, "skip_reasons": Counter(),
            "skip_examples": [], "optional_numeric_invalid": Counter()}


def _accept(records, metadata, peaks, expected, diagnostics, strict, error=None):
    diagnostics["records_seen"] += 1
    try:
        if error:
            raise ValueError(error)
        records.append(_record(metadata.copy(), peaks, expected, diagnostics, strict))
    except ValueError as exc:
        if strict:
            raise
        reason = str(exc).split("：", 1)[0]
        diagnostics["records_skipped"] += 1
        diagnostics["skip_reasons"][reason] += 1
        if len(diagnostics["skip_examples"]) < 5:
            diagnostics["skip_examples"].append({"record": diagnostics["records_seen"],
                "name": metadata.get("Name", metadata.get("TITLE", metadata.get("CH$NAME"))), "reason": str(exc)})


def _pack(records, format_name, started, diagnostics, strict):
    if not records:
        raise ValueError("谱库没有可用谱图：" + json.dumps(diagnostics, ensure_ascii=False))
    for index, record in enumerate(records):
        record["id"] = str(index)
    return {"schema": PARSER_VERSION, "format": format_name, "records": records,
            "strict": strict, "diagnostics": diagnostics,
            "summary": chem.summary("library-load", {"format": format_name, "strict": strict},
                {"records": len(records), "peaks": sum(len(r["peaks"]) for r in records), **diagnostics},
                _load_warnings(diagnostics), started)}


def _load_warnings(diagnostics):
    warnings = ["仅加载用户提供的谱库；来源、许可、离子化方式和 RI 色谱条件需用户确认"]
    for field, count in diagnostics["optional_numeric_invalid"].items():
        warnings.append("可选数值字段 %s 有 %d 个空值、负值或非数值，已置为 null；原文保留在 metadata" % (field, count))
    if diagnostics["records_skipped"]:
        warnings.append("已跳过 %d 条无效记录；原因计数及前五例见 diagnostics" % diagnostics["records_skipped"])
    return warnings


def load_msp(text, strict=False):
    started = perf_counter()
    records, metadata, peaks = [], {}, []
    expected, reading, error = None, False, None
    diagnostics = _diagnostics()
    def finish():
        if metadata:
            _accept(records, metadata, peaks[:], expected, diagnostics, strict,
                    error or ("MSP 条目缺少 Num Peaks" if expected is None else None))
    for line in text.splitlines():
        line = line.strip().lstrip("\ufeff")
        if not line:
            if reading:
                finish()
                metadata, peaks, expected, reading, error = {}, [], None, False, None
            continue
        if reading and (line[0].isdigit() or line[0] in "+-."):
            try:
                peaks.extend(_pairs(line))
            except ValueError as exc:
                error = error or str(exc)
            continue
        match = _MSP_TAG_RE.match(line)
        if match:
            key, value = match.groups()
            if key.strip().lower() == "name" and metadata:
                finish()
                metadata, peaks, expected, reading, error = {}, [], None, False, None
            # NIST exports may append NIST# to the CAS# line after a semicolon.
            if _CAS_KEY_RE.sub("", key).lower() == "cas":
                value = value.split(";", 1)[0]
            metadata[key.strip()] = value.strip()
            if _WS_RE.sub("", key).lower() in ("numpeaks", "numpeak"):
                reading = True
                try:
                    expected = chem.integer(value.strip(), "Num Peaks", 1)
                except ValueError as exc:
                    error = str(exc)
        elif reading:
            try:
                peaks.extend(_pairs(line))
            except ValueError as exc:
                error = error or str(exc)
        else:
            metadata.setdefault("_unparsed", line)
            error = error or ("MSP 峰表之前有无法解析的内容：%s" % line)
    finish()
    return _pack(records, "msp", started, diagnostics, strict)


def load_massbank(text, strict=False):
    started = perf_counter()
    records = []
    diagnostics = _diagnostics()
    for block in re.split(r"(?m)^//\s*$", text):
        if not block.strip():
            continue
        metadata, peaks, expected, reading, error = {}, [], None, False, None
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
                    error = error or ("MassBank 峰表需要 m/z、绝对强度及可选相对强度：%s" % line)
                    continue
                peaks.append([float(values[0]), float(values[1])])
            else:
                match = re.match(r"([^:]+):\s*(.*)", line)
                if not match:
                    if last_key == "PK$ANNOTATION":
                        metadata[last_key] += "\n" + line
                        continue
                    error = error or ("MassBank 元数据行无法解析：%s" % line)
                    continue
                key, value = match.groups()
                metadata[key] = metadata.get(key, "") + ("; " if key in metadata else "") + value
                last_key = key
                if key == "PK$NUM_PEAK":
                    try:
                        expected = chem.integer(value, "PK$NUM_PEAK", 1)
                    except ValueError as exc:
                        error = error or str(exc)
        _accept(records, metadata, peaks, expected, diagnostics, strict,
                error or ("MassBank 条目缺少 PK$NUM_PEAK" if expected is None else None))
    return _pack(records, "massbank", started, diagnostics, strict)


def load_jcamp(text, strict=False):
    """JCAMP-DX MS discrete (XY..XY) AFFN/PAC peak tables, including LINK children.

    ASDF compressed tables and continuous/NTUPLES data require a reader/centroiding
    upstream and are explicitly rejected rather than partly interpreted.
    """
    started = perf_counter()
    records, metadata, peaks = [], {}, []
    reading, error = False, None
    diagnostics = _diagnostics()
    def finish():
        if not metadata:
            return
        kind = metadata.get("DATA TYPE", "").upper()
        if kind == "LINK":
            return
        problem = error
        xf, yf, expected = 1, 1, None
        try:
            if "MASS SPECTRUM" not in kind or "CONTINUOUS" in kind:
                raise ValueError("JCAMP 必须是离散 MASS SPECTRUM 峰表；轮廓谱须先质心化")
            xf = chem.finite(metadata.get("XFACTOR", 1), "XFACTOR", positive=True)
            yf = chem.finite(metadata.get("YFACTOR", 1), "YFACTOR", positive=True)
            expected = chem.integer(metadata["NPOINTS"], "NPOINTS", 1) if "NPOINTS" in metadata else None
        except ValueError as exc:
            problem = problem or str(exc)
        _accept(records, metadata, [[x * xf, y * yf] for x, y in peaks], expected,
                diagnostics, strict, problem)
    for raw in text.splitlines():
        line = raw.split("$$", 1)[0].strip().lstrip("\ufeff")
        if not line:
            continue
        if line.startswith("##"):
            match = re.fullmatch(r"##([^=]+)=(.*)", line)
            if not match:
                metadata.setdefault("_unparsed", line)
                error = error or ("JCAMP 标签缺少 =：%s" % line)
                continue
            key, value = match[1].strip().upper(), match[2].strip()
            if key == "TITLE" and metadata:
                finish()
                metadata, peaks, error = {}, [], None
            if key == "END":
                finish()
                metadata, peaks, reading, error = {}, [], False, None
                continue
            reading = False
            if key in ("XYDATA", "NTUPLES", "DATA TABLE"):
                error = error or "此谱库接口不支持 JCAMP 轮廓/NTUPLES；请先读取并质心化"
            if key == "PEAK TABLE":
                if value.replace(" ", "").upper() != "(XY..XY)":
                    error = error or "JCAMP 谱库仅支持 (XY..XY) 峰表"
                reading = True
            metadata[key] = value
        elif reading:
            try:
                peaks.extend(_pairs(line))
            except ValueError as exc:
                error = error or str(exc)
        else:
            metadata.setdefault("_unparsed", line)
            error = error or ("JCAMP 数据位于峰表之外：%s" % line)
    finish()
    return _pack(records, "jcamp", started, diagnostics, strict)


def load(source=None, data_dir=None, *, path=None, text=None, format=None, strict=False):
    started = perf_counter()
    if not isinstance(strict, bool):
        raise ValueError("strict 必须是布尔值")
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
        if cached.get("schema") == PARSER_VERSION and cached.get("format") == format and cached.get("strict") == strict:
            result, cache_hit = cached, True
    if result is None:
        result = parsers[format](decoded, strict=strict)
        result["sha256"] = sha256
        if cache_path is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    result["cache_hit"] = cache_hit
    result["summary"] = chem.summary("library-load", {"format": format, "sha256": sha256,
        "path": str(path) if path is not None else None, "parser_version": PARSER_VERSION},
        {"records": len(result["records"]), "cache_hit": cache_hit, **result["diagnostics"]},
        _load_warnings(result["diagnostics"]), started)
    result["summary"]["parameters"]["strict"] = strict
    if data_dir is not None:
        result["_data_dir"] = str(Path(data_dir).resolve())
    return result


def load_cached(data_dir, sha256):
    if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("谱库 SHA-256 必须是 64 位小写十六进制")
    path = Path(data_dir) / "ms_library_cache" / (sha256 + ".json")
    if not path.is_file():
        raise NotFound("谱库缓存不存在，请重新加载用户谱库")
    return _read_cached(str(path.resolve()), path.stat().st_mtime_ns, path.stat().st_size)


@lru_cache(maxsize=4)
def _read_cached(path, modified, size):
    result = json.loads(Path(path).read_text(encoding="utf-8"))
    if result.get("schema") != PARSER_VERSION:
        raise ValueError("谱库缓存版本过旧，请重新加载")
    result["_data_dir"] = str(Path(path).parent.parent)
    return result


def record(data_dir, sha256, record_id):
    started = perf_counter()
    loaded = load_cached(data_dir, sha256)
    if not isinstance(record_id, str) or not record_id:
        raise ValueError("record_id 必须是非空字符串")
    found = next((r for r in loaded["records"] if r["id"] == record_id), None)
    if found is None:
        raise NotFound("谱库记录不存在，请核对 library_sha256 和 record_id")
    return {"record": found, "summary": chem.summary("library-record",
        {"library_sha256": sha256, "record_id": record_id}, {"records": 1, "peaks": len(found["peaks"])},
        ["原始记录及许可元数据供人工核对；参考谱与候选均不代表鉴定"], started)}


def _duplicate_groups(records, arrays):
    groups, memberships, group_ids, by_key = [], [], [], {}
    for i, (record, peaks) in enumerate(zip(records, arrays)):
        name = " ".join(unicodedata.normalize("NFKC", record["name"]).casefold().split())
        key = json.dumps([name, peaks.tolist()], ensure_ascii=False, separators=(",", ":"))
        if key not in by_key:
            by_key[key] = len(groups)
            groups.append([])
            group_ids.append(hashlib.sha256(key.encode("utf-8")).hexdigest())
        group = by_key[key]
        memberships.append(group)
        groups[group].append(i)
    return groups, np.array(memberships), group_ids


def _alignment(query, reference, tolerance):
    possible = []
    starts = np.searchsorted(reference[:, 0], query[:, 0] - tolerance, side="left")
    ends = np.searchsorted(reference[:, 0], query[:, 0] + tolerance, side="right")
    present = ends > starts
    indices = starts[present]
    # No conflicts: nominal centroid spectra need neither Python edge sorting
    # nor greedy bookkeeping, and have exactly the same one-to-one alignment.
    if np.all(ends-starts <= 1) and (len(indices) < 2 or np.all(np.diff(indices) > 0)):
        return list(zip(np.flatnonzero(present).tolist(), indices.tolist()))
    for i in np.flatnonzero(present):
        possible.extend((abs(query[i, 0] - reference[j, 0]), int(i), j) for j in range(starts[i], ends[i]))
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


def _index(library, records):
    """Cache normalized m/z³ I^.6 rows; JSON never contains runtime objects."""
    if isinstance(library, dict) and "_index" in library:
        return library["_index"], True
    key = {"schema": PARSER_VERSION, "index": INDEX_VERSION, "mz_exponent": 3,
           "intensity_exponent": 0.6, "records": len(records)}
    digest = library.get("sha256") if isinstance(library, dict) else None
    cache = None
    if digest and library.get("_data_dir"):
        suffix = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:16]
        cache = Path(library["_data_dir"]) / "ms_library_cache" / (digest + "." + suffix + ".npz")
    hit = False
    if cache is not None and cache.exists():
        try:
            with np.load(cache, allow_pickle=False) as arch:
                if "peaks_flat" in arch.files:
                    matrix = sparse.csr_matrix(
                        (arch["data"], arch["indices"], arch["indptr"]),
                        shape=tuple(arch["shape"].tolist()),
                    )
                    peaks_flat = arch["peaks_flat"]
                    peaks_offsets = arch["peaks_offsets"]
                    memberships = arch["memberships"]
                    group_ids = arch["group_ids"].tolist()
                    arrays = [peaks_flat[peaks_offsets[i]:peaks_offsets[i + 1]] for i in range(len(records))]
                    groups = [[] for _ in range(len(group_ids))]
                    for idx_rec, grp in enumerate(memberships.tolist()):
                        groups[grp].append(idx_rec)
                    hit = True
        except (OSError, ValueError, KeyError):
            hit = False
    if not hit:
        arrays = [chem.peak_array(r["peaks"]) for r in records]
        groups, memberships, group_ids = _duplicate_groups(records, arrays)
        values, bins, offsets = [], [], [0]
        width = int(max(a[:, 0].max() for a in arrays)) + 2
        for a in arrays:
            masses = np.rint(a[:, 0]).astype(int)
            weights = (a[:, 0]/a[:, 0].max())**3 * (a[:, 1]/a[:, 1].max())**0.6
            weights /= np.linalg.norm(weights)
            values.extend(weights)
            bins.extend(masses)
            offsets.append(len(values))
        matrix = sparse.csr_matrix((values, bins, offsets), shape=(len(records), width))
        matrix.sum_duplicates()
        # Fractional reference masses can collapse to one nominal bin; normalize
        # after that collapse so every prefilter row remains a unit vector.
        norms = np.sqrt(np.asarray(matrix.multiply(matrix).sum(axis=1)).ravel())
        matrix = (sparse.diags(1/norms) @ matrix).tocsr()
        if cache is not None:
            cache.parent.mkdir(parents=True, exist_ok=True)
            peaks_offsets = np.r_[0, np.cumsum([len(a) for a in arrays], dtype=np.int64)]
            peaks_flat = np.concatenate(arrays, axis=0) if arrays else np.empty((0, 2))
            np.savez_compressed(
                cache,
                format=np.asarray("csr"),
                data=matrix.data,
                indices=matrix.indices,
                indptr=matrix.indptr,
                shape=np.asarray(matrix.shape, dtype=np.int64),
                peaks_flat=peaks_flat,
                peaks_offsets=peaks_offsets,
                memberships=memberships,
                group_ids=np.asarray(group_ids, dtype="U64"),
            )
    name_order = np.argsort([r["name"] for r in records], kind="stable")
    name_rank = np.empty(len(records), dtype=int)
    name_rank[name_order] = np.arange(len(records))
    index = {"matrix": matrix, "arrays": arrays, "name_rank": name_rank,
             "groups": groups, "group_membership": memberships, "group_ids": group_ids,
             "ri": np.array([np.nan if r.get("ri") is None else r["ri"] for r in records])}
    representatives = np.array([g[0] for g in groups])
    nominal = np.array([np.all(a[:, 0] == np.rint(a[:, 0])) and
        np.min((a[:, 0]/a[:, 0].max())**3 * (a[:, 1]/a[:, 1].max())**0.6) >= 1e-40
        for a in arrays])[representatives]
    nominal_groups = np.flatnonzero(nominal)
    nominal_arrays = [arrays[i] for i in representatives[nominal]]
    exact_matrix = matrix[representatives[nominal]].copy()
    exact_matrix.sort_indices()
    presence = exact_matrix.copy()
    presence.data[:] = 1
    index["nominal"] = {"groups": nominal_groups, "matrix": exact_matrix, "presence": presence,
        "rows": np.repeat(np.arange(len(nominal_groups)), np.diff(exact_matrix.indptr)),
        "logs": np.concatenate([np.log(a[:, 1]) for a in nominal_arrays]) if nominal_arrays else np.array([])}
    fractional_groups = [g for g, i in enumerate(representatives) if not nominal[g] and arrays[i][0, 0] >= 1 and
        np.min((arrays[i][:, 0]/arrays[i][:, 0].max())**3 * (arrays[i][:, 1]/arrays[i][:, 1].max())**0.6) >= 1e-40]
    fractional_arrays = [arrays[representatives[g]] for g in fractional_groups]
    fractional_weights = [(a[:, 0]/a[:, 0].max())**3 * (a[:, 1]/a[:, 1].max())**0.6 for a in fractional_arrays]
    index["fractional"] = {"groups": np.array(fractional_groups, dtype=int),
        "rows": np.repeat(np.arange(len(fractional_groups)), [len(a) for a in fractional_arrays]),
        "peaks": np.concatenate(fractional_arrays) if fractional_arrays else np.empty((0, 2)),
        "weights": np.concatenate([w/np.linalg.norm(w) for w in fractional_weights]) if fractional_weights else np.array([])}
    index["representatives"] = representatives
    index["max_peaks"] = max(map(len, arrays))
    index["name_code"] = np.unique([r["name"] for r in records], return_inverse=True)[1]
    if isinstance(library, dict):
        library["_index"] = index
    return index, hit


_SCORE_FIELDS = ("weighted_dot", "reverse_match", "neighbor_ratio", "composite", "matched_peaks")


def _query_intervals(query, masses, tolerance):
    # Use the scalar alignment's q +/- tolerance endpoints, including their
    # rounding, rather than the non-equivalent abs(q-r) <= tolerance test.
    return (np.searchsorted(query[:, 0]+tolerance, masses, side="left"),
            np.searchsorted(query[:, 0]-tolerance, masses, side="right"))


def _fractional_scores(query, index, tolerance, values, remaining, weights, norm):
    data = index["fractional"]
    groups, peaks = data["groups"], data["peaks"]
    if not len(groups):
        return
    starts, ends = _query_intervals(query, peaks[:, 0], tolerance)
    matched = np.flatnonzero(ends > starts)
    qi = starts[matched]
    rows = data["rows"][matched]
    distance = np.abs(query[qi, 0]-peaks[matched, 0])
    order = np.lexsort((matched, distance, qi, rows))
    first = np.r_[True, (np.diff(rows[order]) != 0) | (np.diff(qi[order]) != 0)] if len(order) else []
    matched = np.sort(matched[order[first]])
    qi, rows = starts[matched], data["rows"][matched]
    aligned = (peaks[matched, 0]/query[:, 0].max())**3 * (query[qi, 1]/query[:, 1].max())**0.6 / norm
    def total(terms):
        return np.bincount(rows, weights=terms, minlength=len(groups))
    dot_squared = np.square(total(aligned * data["weights"][matched]))
    full_norm = 1 + total(np.square(aligned)-np.square(weights[qi]))
    forward = np.clip(dot_squared/full_norm, 0, 1)
    coverage = total(np.square(aligned))
    reverse = np.clip(np.divide(dot_squared, coverage, out=np.zeros_like(forward), where=coverage > 0), 0, 1)
    count = np.bincount(rows, minlength=len(groups))
    adjacent = np.diff(rows) == 0
    logs = np.diff(np.log(query[qi, 1]))-np.diff(np.log(peaks[matched, 1]))
    ratio_sum = np.bincount(rows[1:][adjacent], weights=np.exp(-np.abs(logs[adjacent])), minlength=len(groups))
    ratio = np.divide(ratio_sum, count-1, out=np.zeros_like(forward), where=count > 1)
    composite = np.where(count > 1, (len(query)*forward + count*ratio)/(len(query)+count), forward)
    values[groups] = np.column_stack((forward, reverse, ratio, composite, count))
    remaining[groups] = False
    # With at most one possible query per reference, choosing the closest
    # reference independently per query is exactly the greedy alignment.
    conflicts = np.unique(data["rows"][ends-starts > 1])
    remaining[groups[conflicts]] = True


def _all_scores(query, index, tolerance, exhaustive):
    """All groups are scored; the CSR is exact only on an integer mass grid."""
    values = np.zeros((len(index["groups"]), 5))
    weights = (query[:, 0]/query[:, 0].max())**3 * (query[:, 1]/query[:, 1].max())**0.6
    # shortcut: keep extreme dynamic ranges / sub-unit masses on the scalar
    # path; the normal-arithmetic roundoff envelope below applies to this grid.
    nominal = not exhaustive and tolerance < 1 and query[:, 0].min() >= 1 and weights.min() >= 1e-40
    remaining = np.ones(len(values), dtype=bool)
    if nominal:
        data = index["nominal"]
        matrix, presence = data["matrix"], data["presence"]
        width = matrix.shape[1]
        masses = np.arange(width)
        starts, ends = _query_intervals(query, masses, tolerance)
        right = np.minimum(np.searchsorted(query[:, 0], masses), len(query)-1)
        left = np.clip(right-1, starts, np.maximum(starts, ends-1))
        right = np.clip(right, starts, np.maximum(starts, ends-1))
        left, right = np.minimum(left, len(query)-1), np.minimum(right, len(query)-1)
        nearest = np.where(np.abs(query[left, 0]-masses) <= np.abs(query[right, 0]-masses), left, right)
        occupied = (ends > starts).astype(float)
        norm = np.linalg.norm(weights)
        weights = weights/norm
        vector = (masses/query[:, 0].max())**3 * (query[nearest, 1]/query[:, 1].max())**0.6
        vector *= occupied/norm
        logs = np.log(query[nearest, 1])
        dot_squared = np.square(matrix @ vector)
        full_norm = 1 + presence @ (np.square(vector)-occupied*np.square(weights[nearest]))
        forward = np.clip(dot_squared/full_norm, 0, 1)
        coverage = presence @ np.square(vector)
        reverse = np.clip(np.divide(dot_squared, coverage, out=np.zeros_like(forward), where=coverage > 0), 0, 1)
        count = presence @ occupied
        matched = occupied[matrix.indices].astype(bool)
        rows = data["rows"][matched]
        differences = logs[matrix.indices[matched]] - data["logs"][matched]
        adjacent = np.diff(rows) == 0
        ratio_sum = np.bincount(rows[1:][adjacent], weights=np.exp(-np.abs(np.diff(differences)[adjacent])),
                                minlength=matrix.shape[0])
        ratio = np.divide(ratio_sum, count-1, out=np.zeros_like(forward), where=count > 1)
        composite = np.where(count > 1, (len(query)*forward + count*ratio)/(len(query)+count), forward)
        values[data["groups"]] = np.column_stack((forward, reverse, ratio, composite, count))
        remaining[data["groups"]] = False
        # A query peak chosen by two reference masses needs the original greedy
        # one-to-one alignment. Only rows containing both masses can conflict.
        repeated = np.flatnonzero((np.diff(nearest) == 0) & (occupied[:-1] > 0) & (occupied[1:] > 0))
        for mass in repeated:
            conflicts = np.asarray(presence[:, mass:mass+2].sum(axis=1)).ravel() > 1
            remaining[data["groups"][conflicts]] = True
        _fractional_scores(query, index, tolerance, values, remaining, weights, norm)
    for group in np.flatnonzero(remaining):
        scores = _scores(query, index["arrays"][index["representatives"][group]], tolerance)
        values[group] = [scores[key] for key in _SCORE_FIELDS]
    return values, nominal


def _rank_candidates(candidates, scores, index):
    ordered = candidates[np.lexsort((index["name_rank"][candidates], -scores[candidates]))]
    groups = index["group_membership"][ordered]
    _, first = np.unique(groups, return_index=True)
    _, reverse_first = np.unique(groups[::-1], return_index=True)
    distinct = ordered[first]
    # Preserve the legacy reversed-dict insertion order for equal score/name groups.
    distinct = distinct[np.lexsort((reverse_first, index["name_code"][distinct], -scores[distinct]))]
    return ordered, distinct


def match(query_peaks, library, top=5, mode="identity", ri=None, ri_tol=None, ion_tol_da=0.5,
          prefilter_k=200, exhaustive=False, group_duplicates=True, approximate=False):
    started = perf_counter()
    if not isinstance(exhaustive, bool):
        raise ValueError("exhaustive 必须是布尔值")
    if not isinstance(approximate, bool):
        raise ValueError("approximate 必须是布尔值")
    if not isinstance(group_duplicates, bool):
        raise ValueError("group_duplicates 必须是布尔值")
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
    k = max(top, chem.integer(prefilter_k, "prefilter_k", 1))
    index, cache_hit = _index(library, records)
    eligible = np.ones(len(records), dtype=bool)
    penalties = np.ones(len(records))
    if ri is not None:
        delta = np.abs(index["ri"] - ri)
        penalties = np.array([1.0 if np.isnan(d) else math.exp(-0.5 * (float(d)/ri_tol)**2) for d in delta])
        if mode == "identity":
            eligible = np.isnan(delta) | (delta <= ri_tol)
    candidates = np.flatnonzero(eligible)
    distinct_count = len(np.unique(index["group_membership"][candidates]))
    filtered = int(np.count_nonzero(~eligible))
    # Nominal forward scores do not bound exact composite scores: default to all
    # eligible records. Only an explicit approximate request may truncate them.
    fast = approximate and not exhaustive and tolerance <= 0.5 and (distinct_count if group_duplicates else len(candidates)) > k
    if fast:
        matrix = index["matrix"]
        # shortcut: nominal-bin truncation can change ranking, opt in explicitly.
        weights = (query[:, 0]/query[:, 0].max())**3 * (query[:, 1]/query[:, 1].max())**0.6
        bins = np.rint(query[:, 0]).astype(int)
        vector = np.zeros(matrix.shape[1])
        valid = bins < len(vector)
        np.add.at(vector, bins[valid], weights[valid])
        norm = np.linalg.norm(vector)
        forward = np.square(matrix @ (vector/norm if norm else vector)) * penalties
        # Stable ordering also makes equal-prefilter-score truncation reproducible.
        ordered = candidates[np.lexsort((index["name_rank"][candidates], -forward[candidates]))]
        if group_duplicates:
            ordered_groups = index["group_membership"][ordered]
            _, first = np.unique(ordered_groups, return_index=True)
            chosen_groups = ordered_groups[np.sort(first)[:k]]
            candidates = ordered[np.isin(ordered_groups, chosen_groups)]
        else:
            candidates = ordered[:k]
    memberships = index["group_membership"]
    if exhaustive:
        vectorized = False
        values = np.zeros((len(records), 5))
        for idx in candidates:
            exact = _scores(query, index["arrays"][idx], tolerance)
            values[idx] = [exact[key] for key in _SCORE_FIELDS]
    else:
        group_values, vectorized = _all_scores(query, index, tolerance, False)
        values = group_values[memberships]
    column = 3 if mode == "identity" else 0
    scores = values[:, column] * penalties
    ordered, distinct = _rank_candidates(candidates, scores, index)
    if vectorized and len(ordered):
        # Full scores already exist. Re-evaluate leaders and all overlapping
        # roundoff intervals with the scalar oracle, including record/group ties.
        threshold = min(scores[ordered[min(1, len(ordered)-1)]],
                        scores[distinct[min(max(top, 2), len(distinct))-1]])
        error = 16384 * np.finfo(float).eps * (len(query) + index["max_peaks"] + 1)
        leaders = candidates[scores[candidates] >= threshold - 2*error]
        for group in np.unique(memberships[leaders]):
            exact = _scores(query, index["arrays"][index["representatives"][group]], tolerance)
            group_values[group] = [exact[key] for key in _SCORE_FIELDS]
        values = group_values[memberships]
        scores = values[:, column] * penalties
        ordered, distinct = _rank_candidates(candidates, scores, index)
    gap = float(scores[ordered[0]] - scores[ordered[1]]) if len(ordered) > 1 else None
    distinct_gap = float(scores[distinct[0]] - scores[distinct[1]]) if len(distinct) > 1 else None
    scored_count = len(candidates)
    ambiguity = {"candidate_count": int(np.count_nonzero(eligible)), "scored_candidates": scored_count,
                 "top1_top2_score_gap": gap, "distinct_candidate_count": distinct_count,
                 "scored_distinct_candidates": len(distinct), "top1_top2_distinct_gap": distinct_gap,
                 "ambiguous": distinct_gap is not None and distinct_gap < 0.05}
    selected = distinct if group_duplicates else ordered
    hits = []
    for idx in selected[:top]:
        record = records[idx]
        group = memberships[idx]
        members = index["groups"][group]
        spectral = {key: float(value) for key, value in zip(_SCORE_FIELDS, values[idx])}
        spectral["matched_peaks"] = int(spectral["matched_peaks"])
        delta_ri = abs(chem.finite(record["ri"], "谱库 RI", nonnegative=True) - ri) if ri is not None and record.get("ri") is not None else None
        penalty = math.exp(-0.5 * (delta_ri / ri_tol)**2) if delta_ri is not None else 1.0
        score = spectral["composite" if mode == "identity" else "weighted_dot"] * penalty
        status = "low confidence" if score < 0.7 or spectral["matched_peaks"] < 3 else "supported by RI" if delta_ri is not None and delta_ri <= ri_tol else "tentative"
        hits.append({"id": record.get("id"), "name": record["name"], "formula": record.get("formula"),
                     "record_id": record.get("id"), "group_id": index["group_ids"][group],
                     "group_size": len(members), "group_record_ids": [records[i].get("id", str(i)) for i in members],
                     "cas": record.get("cas"), "ri": record.get("ri"), "ri_delta": delta_ri,
                     "mw": record.get("mw"), "exact_mass": record.get("exact_mass"),
                     "ri_penalty": penalty, "score": score, "status": status,
                     "status_label": {"tentative": "暂定候选", "supported by RI": "RI 支持的候选", "low confidence": "低置信度候选"}[status],
                     **spectral, "ambiguity": dict(ambiguity)})
    warnings = [chem.EMPIRICAL, "相似度分数不是鉴定概率，也不等同于商业 NIST Match Factor",
                "EI 及其他离子化条件、能量、RI 柱型和温度程序须匹配；缺失 RI 的条目不能获得 RI 支持"]
    if fast:
        warnings.append("近似检索（approximate=true）：名义质量前向点积预筛仅对前 %d %s精算；全局排名无保证，默认 approximate=false 穷举" %
                        (k, "组的合格记录" if group_duplicates else "条记录"))
    return {"hits": hits[:top], "ambiguity": ambiguity,
            "summary": chem.summary("library-" + mode, {"top": top, "mode": mode, "ri": ri,
                "ri_tol": ri_tol, "ion_tol_da": tolerance, "mz_exponent": 3, "intensity_exponent": 0.6,
                "prefilter_k": k, "exhaustive": exhaustive, "prefilter_used": fast, "index_version": INDEX_VERSION,
                "group_duplicates": group_duplicates, "approximate": approximate,
                "scoring_path": "nominal-csr-exact" if vectorized else "scalar-exact",
                "ranking_guarantee": "approximate" if fast else "exhaustive",
                "duplicate_group_definition": "NFKC+casefold+空白归一名称及完全相同峰表；不合并同义词、异构体或不同实测谱",
                "score_definition": "squared-cosine-with-valid-neighbor-pairs",
                "score_source": SCORE_SOURCE, "confidence_min_score": 0.7, "confidence_min_matched_peaks": 3,
                "ambiguity_gap_threshold": 0.05, "library_sha256": library.get("sha256") if isinstance(library, dict) else None},
                {"library_records": len(records), "library_groups": len(index["groups"]),
                 "ri_filtered": filtered, "scored_candidates": scored_count,
                 "index_cache_hit": cache_hit, "returned": len(hits)}, warnings, started)}


def match_many(queries, library, **parameters):
    """One parameter set and one shared index for a batch of centroid spectra."""
    started = perf_counter()
    if not isinstance(queries, list) or not queries:
        raise ValueError("queries 必须是非空质谱数组")
    results = [match(query, library, **parameters) for query in queries]
    return {"results": results, "summary": chem.summary("library-match-batch", results[0]["summary"]["parameters"],
        {"queries": len(queries), "library_records": len(library["records"] if isinstance(library, dict) else library)},
        [chem.EMPIRICAL, "批次共用一套参数；默认精确完整评分，只有 approximate=true 才允许有限 K 近似；候选不代表鉴定"], started)}
