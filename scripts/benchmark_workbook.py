"""Compare two local stdio MCP builds on synthetic TXT and Excel data, without a viewer or model."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
from threading import Timer
from time import perf_counter_ns
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from pair_samples import sample

PROTOCOL = "2024-11-05"
COLUMNS = {"txt": ["shift", "intensity"], "xlsx": ["Shift_cm_1", "Intensity"]}
CANVAS = {"width_mm": 183, "height_mm": 86, "dpi": 300}


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def save(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf8")


def inputs(folder):
    from openpyxl import Workbook

    sample(folder)
    txt, xlsx = folder / "raman_ru_nc.txt", folder / "raman.xlsx"
    # These synthetic numbers are all in the ordinary decimal range. An
    # integral float must be spelled like its JS Number when checking hashes.
    rows = [[int(x) if x.is_integer() else x for x in map(float, line.split())]
            for line in txt.read_text(encoding="utf8").splitlines() if line and not line.startswith("#")]
    check(len(rows) == 451 and all(len(row) == 2 for row in rows), "unexpected synthetic spectrum")
    book = Workbook()
    book.active.title = "Raman"
    book.active.append(COLUMNS["xlsx"])
    for row in rows:
        book.active.append(row)
    blob = BytesIO()
    book.save(blob)
    book.close()
    # Keep both the workbook and its file fingerprint reproducible across runs.
    with ZipFile(blob) as src, ZipFile(xlsx, "x") as dst:
        for name in src.namelist():
            raw = src.read(name)
            if name == "docProps/core.xml":
                raw = re.sub(rb">\d{4}-\d\d-\d\dT[^<]+<", b">2000-01-01T00:00:00Z<", raw)
            dst.writestr(ZipInfo(name), raw, compress_type=ZIP_DEFLATED)
    return {"txt": txt, "xlsx": xlsx}, rows


def requests(flow, paths):
    def call(name, args):
        return "tools/call", dict(name=name, arguments=args)

    steps = {"initialize": ("initialize", dict(protocolVersion=PROTOCOL, capabilities={},
                                               clientInfo=dict(name="workbook-probe", version="1")))}
    if flow == "mixed":
        create = call("figure_create", CANVAS)
        steps.update(tools_list=("tools/list", {}), create_first=create, create_hot=create,
                     txt_first=call("figure_open_data", {"path": str(paths["txt"])}))
    steps["xlsx_first"] = call("figure_open_data", {"path": str(paths["xlsx"])})
    if flow == "mixed":
        steps["xlsx_again"] = steps["xlsx_first"]
    return {key: (json.dumps(dict(jsonrpc="2.0", id=i, method=method, params=params)) + "\n").encode()
            for i, (key, (method, params)) in enumerate(steps.items(), 1)}


def measure(root, folder, calls, node):
    folder.mkdir()
    env = dict(os.environ, FIGURE_HEADLESS="1", FIGURE_NODE=node, FIGURE_DATA_DIR=str(folder),
               PYTHONUTF8="1", TEMP=str(folder), TMP=str(folder), TMPDIR=str(folder))
    for key in ("ELECTRON_RUN_AS_NODE", "DEEPSEEK_API_KEY", "PYTHONPATH", "NODE_OPTIONS"):
        env.pop(key, None)
    times, replies = {}, {}
    with (folder / "stderr.log").open("wb") as log:
        start = perf_counter_ns()
        with subprocess.Popen([sys.executable, "-B", "server.py"], cwd=root / "mcp", env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log) as proc:
            watchdog = Timer(45, proc.kill)
            watchdog.start()
            try:
                for key, wire in calls.items():
                    t = perf_counter_ns() if replies else start
                    proc.stdin.write(wire)
                    proc.stdin.flush()
                    line = proc.stdout.readline()
                    end = perf_counter_ns()
                    check(line.endswith(b"\n"), f"incomplete {key} reply, see {folder}")
                    replies[key] = line
                    times[key] = round((end - t) / 1e6, 4)
                    if key == "initialize":
                        proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
                    if key in ("create_first", "xlsx_first", "xlsx_again"):
                        times["start_to_" + key] = round((end - start) / 1e6, 4)
                extra, _ = proc.communicate(timeout=10)
                check(proc.returncode == 0 and not extra, f"unexpected MCP exit or output, see {folder}")
            finally:
                watchdog.cancel()
                if proc.poll() is None:
                    proc.kill()
                (folder / "replies.jsonl").write_bytes(b"".join(replies.values()))
    return dict(pid=proc.pid, ms=times), replies


def validate_table(result, kind, rows, hashes):
    columns = COLUMNS[kind]
    stats, info = result["stats"], result["source_info"]
    check(info["sha256"] == hashes[kind], f"{kind} file hash changed")
    check(result["columns"] == columns and stats["n_rows"] == len(rows), f"{kind} shape changed")
    # TXT preview returns a value fingerprint even when its rows aren't exposed.
    table = dict(columns=columns, rows=rows)
    canonical = json.dumps(table, separators=(",", ":")).encode()
    fp = info["value_fingerprint"]
    check(fp["columns"] == columns and fp["row_count"] == len(rows)
          and fp["sha256"] == sha256(canonical).hexdigest(), f"{kind} value fingerprint mismatch")
    check(len(stats["columns"]) == len(columns), f"{kind} stats missing")
    for name, col, values in zip(columns, stats["columns"], zip(*rows)):
        check(col["name"] == name and col["kind"] == "numeric" and col["missing"] == 0
              and col["nunique"] == len(set(values)) and col["min"] == min(values)
              and col["max"] == max(values) and math.isclose(col["mean"], statistics.fmean(values)),
              f"{kind} invalid statistics for {name}")
    if kind == "xlsx":
        check(result["data"] == table, "worksheet values or columns changed")
        check(result["sheets"] == ["Raman"] and result["sheet_name"] == info["sheet_name"] == "Raman"
              and result["header_row"] == info["header_row"] == 1 and info["row_gaps"] == [],
              "wrong worksheet or source mapping")
        check(result["warnings"] == result["notices"]
              and [n["code"] for n in result["notices"]] == ["header_row_inferred"],
              "unexpected worksheet diagnostics")


def verify(replies, catalog, rows, hashes, expected):
    parsers = []
    for i, (key, raw) in enumerate(replies.items(), 1):
        msg = json.loads(raw)
        check(msg.get("id") == i and "result" in msg, f"invalid {key} response")
        result = msg["result"]
        if key == "initialize":
            check(result["protocolVersion"] == PROTOCOL, "protocol mismatch")
            continue
        if key == "tools_list":
            check(result["tools"] == catalog, "tool catalog mismatch")
            continue
        value = json.loads(result["content"][0]["text"])
        check(not result.get("isError") and value.get("ok") is True, f"{key} failed: {value.get('error')}")
        if key.startswith("create"):
            value = value["doc"]["canvas"]
            check(all(value[k] == v for k, v in CANVAS.items()), "canvas mismatch")
            kind = "canvas"
        else:
            kind = key.split("_")[0]
            validate_table(value, kind, rows, hashes)
            if kind == "xlsx":
                # Different parsers are intentional. All scientific output, diagnostics,
                # recommendations and other source metadata must still match exactly.
                parsers.append(value["source_info"].pop("parser"))
        check(value == expected.setdefault(kind, value), f"{key} differs across runs or versions")
    return parsers


def distribution(values):
    result = dict(median=statistics.median(values), min=min(values), max=max(values))
    if len(values) > 1:
        result["p90"] = round(statistics.quantiles(values, n=10, method="inclusive")[8], 4)
    return result


def summarize(pairs):
    summary = {}
    for metric in pairs[0]["A"]["ms"]:
        a, b = [[pair[tag]["ms"][metric] for pair in pairs] for tag in ("A", "B")]
        diff = [round(y - x, 4) for x, y in zip(a, b)]
        summary[metric] = dict(baseline=distribution(a), candidate=distribution(b),
                               paired_delta=distribution(diff), faster_pairs=sum(d < 0 for d in diff))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "candidate", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--pairs", type=int, default=8, help="Use an even count to balance AB/BA.")
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("--pairs must be positive")
    roots = dict(A=args.baseline.resolve(), B=args.candidate.resolve())
    out = args.output.resolve()
    node = shutil.which("node")
    check(node, "Node unavailable")
    files = ["server.py", "bridge.js", "tools.json", "py/spreadsheet.py", "lib/data.js"]
    code = {tag: {f: digest(root / "mcp" / f) for f in files} for tag, root in roots.items()}
    catalog = json.loads((roots["A"] / "mcp/tools.json").read_text(encoding="utf8"))["tools"]
    out.mkdir(parents=True)
    paths, rows = inputs(out / "input")
    hashes = {k: digest(p) for k, p in paths.items()}
    save(out / "manifest.json", dict(pairs=args.pairs, roots={k: str(v) for k, v in roots.items()},
         python=sys.executable, python_version=sys.version, node=node, units="ms", timer="perf_counter_ns",
         node_version=subprocess.check_output([node, "--version"], text=True).strip(),
         script_sha256=digest(Path(__file__)), code_sha256=code, input_sha256=hashes))
    summary, expected = {}, {}
    for flow in ("mixed", "direct"):
        calls = requests(flow, paths)
        pairs = []
        for i in range(args.pairs):
            pair = {"order": "AB" if i % 2 == 0 else "BA"}
            for tag in pair["order"]:
                folder = out / f"{flow}-{i + 1:02d}-{tag}"
                record, replies = measure(roots[tag], folder, calls, node)
                record["parsers"] = verify(replies, catalog, rows, hashes, expected)
                check(all(digest(paths[k]) == h for k, h in hashes.items()), "input changed")
                check(all(digest(roots[tag] / "mcp" / f) == h for f, h in code[tag].items()), "code changed")
                pair[tag] = record
            pairs.append(pair)
            save(out / f"{flow}-pairs.json", pairs)
        summary[flow] = summarize(pairs)
        for metric, result in summary[flow].items():
            print(f"{flow}.{metric} {result['baseline']['median']:.2f} -> {result['candidate']['median']:.2f}"
                  f" ms, {result['faster_pairs']}/{args.pairs} faster")
    save(out / "summary.json", summary)


if __name__ == "__main__":
    main()
