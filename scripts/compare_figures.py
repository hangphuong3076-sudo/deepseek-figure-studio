"""A fixed, offline, serial A/B regression. No model or API key required."""

import argparse
import csv
from datetime import datetime
from hashlib import sha256
from html import escape
from itertools import cycle
import json
import math
import os
from pathlib import Path
from statistics import median, quantiles
import subprocess
import sys
import time
from xml.etree import ElementTree as ET

from pair_samples import sample

ROOT = Path(__file__).resolve().parents[1]
CASES = {
    "her_raman": ("her_polarization.csv", "raman_ru_nc.txt"),
    "kinetics_dsf": ("kinetics.csv", "dsf.csv"),
}
PREFIXES = ("5b8de2a31039", "29b70980c72c")
LIMIT = 240


def plugin(case, left, right, out):
    sys.path.insert(0, str(ROOT / "mcp"))
    from selftest import MCPClient

    client = MCPClient()
    client.start(cwd=out.parent)
    try:
        names = [t["name"] for t in client.request("tools/list")["result"]["tools"]]
        expected = json.loads((ROOT / "mcp/tools.json").read_text(encoding="utf8"))
        if names != [t["name"] for t in expected["tools"]]:
            raise RuntimeError("tools/list differs from tools.json")
        args = dict(recipe=case, left_path=left, right_path=right, output_directory=str(out))
        if case == "kinetics_dsf":
            args["y_label"] = os.environ["BENCH_RATE_LABEL"]
            args["reference_group"] = os.environ["BENCH_REFERENCE_GROUP"]
        value = client.call_tool("figure_data_pair", args, timeout=LIMIT)
        save(out / "calls.json", dict(available=names, calls=["figure_data_pair"]))
        if not value.get("ok"):
            # Keep the actionable input diagnosis separate from the execution log.
            save(
                out / "diagnostic.json",
                {
                    k: value[k]
                    for k in (
                        "error_code",
                        "status",
                        "field",
                        "error",
                        "next_action",
                        "retry_unchanged",
                        "conflicts",
                        "candidates",
                    )
                    if k in value
                },
            )
            raise RuntimeError(str(value.get("error", "插件未完成双图检查")))
    finally:
        client.stop()


def save(path, data):
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf8"
    )


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


def require(ok, label):
    if not ok:
        raise ValueError(label)


def artifacts(folder):
    from PIL import Image
    import pypdfium2 as pdfium

    root = ET.parse(folder / "figure.svg").getroot()
    require(len(root.findall(".//{*}text")) >= 6, "SVG 文本缺失")

    def mm(s):
        return float(s[:-2]) * (25.4 / 72 if s.endswith("pt") else 1)

    dims = [mm(root.get(k)) for k in ("width", "height")]
    require(all(abs(v - w) < 0.03 for v, w in zip(dims, [183, 86])), "SVG 尺寸")
    with pdfium.PdfDocument(folder / "figure.pdf") as pdf:
        require(len(pdf) == 1, "PDF 页数")
        page = pdf[0]
        require(
            all(abs(v * 25.4 / 72 - w) < 0.03 for v, w in zip(page.get_size(), dims)), "PDF 尺寸"
        )
        require(page.render(scale=0.5).to_pil().convert("L").getextrema()[0] < 200, "PDF 空白")
    with Image.open(folder / "figure.png") as im:
        im.load()
        require(im.format == "PNG" and im.convert("L").getextrema()[0] < 200, "PNG 格式或空白")
        require(all(abs(v - w * 300 / 25.4) < 1.1 for v, w in zip(im.size, dims)), "PNG 尺寸")
        require(all(abs(d - 300) < 0.1 for d in im.info["dpi"]), "PNG DPI")
        return dict(px=im.size, dpi=im.info["dpi"], size_mm=dims)


def check_direction(metrics, reference):
    tm = metrics["tm"]
    require(len(tm) == 2 and reference in tm, "参照组与输入不符")
    (target,) = set(tm) - {reference}
    require(metrics.get("order") == [target, reference], "比较方向与指定参照组不符")
    require(
        math.isclose(metrics["delta_tm"], tm[target] - tm[reference], abs_tol=1e-9),
        "ΔTm 与组别方向不符",
    )


def control_annotations(path, case, metrics):
    """A value in reference.json alone cannot prove that it appeared on the control figure."""
    svg = ET.parse(path)
    text = " ".join(" ".join("".join(el.itertext()).split()) for el in svg.findall(".//{*}text"))
    if case == "her_raman":
        expected = [f"{name} {metrics[name]:g}" for name in ("D", "G")]
        expected.extend(
            [
                f"Raw ID/IG = {metrics['raw_ratio']:.4f}",
                f"corrected ID/IG = {metrics['corrected_ratio']:.4f}",
                "Linear baseline",
            ]
        )
    else:
        expected = [f"{name} {tm:g} °C" for name, tm in metrics["tm"].items()]
        expected.extend(
            [
                f"ΔTm ({' − '.join(metrics['order'])}) = {metrics['delta_tm']:+.2f} °C",
                f"mean ± SD (n = {next(iter(metrics['n'].values()))})",
            ]
        )
    for label in expected:
        require(" ".join(label.split()) in text, "对照图缺少标注 " + label)


def check_original_acquisition(metrics):
    # Only the fingerprint-verified benchmark has these expected settings.
    fields = metrics.get("acquisition") or {}
    for name, value, unit in (("laser_wavelength", 532, "nm"), ("acquisition_time", 10, "s"),
                              ("accumulation_count", 3, "1")):
        field = fields.get(name) or {}
        require(field.get("value") == value and field.get("unit") == unit,
                "采集元数据需复核 " + name)


def compare(folder, case, official, reference=None):
    ref = load(folder / "A/reference.json")
    report = load(folder / "B/pair.json")
    a, b = ref["metrics"], report["metrics"]
    control_annotations(folder / "A/figure.svg", case, a)
    keys = ["D", "G", "raw_ratio", "corrected_ratio"] if case == "her_raman" else ["delta_tm"]
    close = lambda x, y: math.isclose(float(x), float(y), rel_tol=1e-8, abs_tol=1e-9)
    for key in keys:
        require(close(a[key], b[key]), "A/B 数值不符 " + key)
    if case == "her_raman":
        require(a["headers"] == b["headers"], "光谱采集头不一致")
    else:
        for metrics in (a, b):
            check_direction(metrics, reference)
        require(a["tm"] == b["tm"] and a["n"] == b["n"], "Tm 或重复数不符")
    with (folder / "B/content_map.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    require(len(rows) == len(ref["points"]), "A/B 点数不符")

    def identity(panel, name, x):
        return panel, "" if case == "her_raman" and panel == "plot-b" else name, float(x)

    index = {identity(p, n, x): (y, sd) for p, n, x, y, sd in ref["points"]}
    for r in rows:
        y, sd = index.pop(identity(r["panel"], r["series"], r["x"]))
        require(r["match"] == "True" and close(r["y"], y), "图中数据不符")
        require((not r["sd"] if sd is None else close(sd, r["sd"])), "SD 不符")
    require(not index, "有未绘制的点")
    if official:
        require((b["D"], b["G"]) == (1348, 1588), "原题峰位不符")
        require(
            abs(b["raw_ratio"] - 0.8464) < 0.0001 and abs(b["corrected_ratio"] - 0.8306) < 0.0001,
            "原题峰比不符",
        )
        vals = {
            r["series"]: float(r["y"])
            for r in rows
            if r["panel"] == "plot-a" and close(r["x"], -0.04)
        }
        require(
            len(vals) == 4 and close(vals["Pt/C"], -16.16) and close(vals["Ru-NC"], -8.23),
            "原题电流不符",
        )
        check_original_acquisition(b)
    return dict(
        points=len(rows),
        bars=report["checks"]["data"]["bars"],
        metrics=b,
        layout=report["checks"]["layout"],
        warnings=report.get("warnings", []),
        original_check=official,
    )


def summarize_arm(trials, arm):
    """Retain first-run artifact links and the existing median seconds field."""
    runs = [trial[arm] for trial in trials]
    times = [run["seconds"] for run in runs]
    distribution = dict(min=min(times), max=max(times))
    identical, failures = {}, []
    if len(runs) > 1:
        distribution["p90"] = round(quantiles(times, n=10, method="inclusive")[8], 4)
        for ext, first in runs[0]["sha256"].items():
            changed = [str(i) for i, run in enumerate(runs[1:], 2) if run["sha256"][ext] != first]
            identical[ext] = not changed
            if changed:
                failures.append(f"{arm} 组 {ext.upper()} 第 {'、'.join(changed)} 轮与首轮字节不一致")
    return dict(runs[0], seconds=median(times), seconds_distribution=distribution,
                identical=identical), failures


def main():
    parse = argparse.ArgumentParser(description=__doc__)
    parse.add_argument("--input", type=Path, help="目录缺省时生成独立模拟数据")
    parse.add_argument("--case", choices=[*CASES, "all"], default="all")
    parse.add_argument("--output", type=Path, default=ROOT / "dist" / "comparisons")
    parse.add_argument(
        "--require-original", action="store_true", help="仅验收报告指定哈希前缀的 HER 文件"
    )
    parse.add_argument("--reference", help="动力学实测数据的参照组名，模拟样例默认 WT")
    parse.add_argument("--rate-label", help="动力学纵轴及单位，缺省不猜单位")
    parse.add_argument("--gallery", action="store_true", help="通过检查后生成内嵌两组图件的离线 gallery.html")
    parse.add_argument(
        "--repeat",
        type=int,
        choices=range(1, 11),
        default=3,
        help="每题每组独立启动次数，默认 3，单次仅做冒烟测试",
    )
    args = parse.parse_args()
    if args.input and args.case != "her_raman" and not args.reference:
        parse.error("实测动力学数据请用 --reference 指定参照组原名")
    if args.case == "her_raman" and args.reference:
        parse.error("--reference 仅适用于动力学任务")
    reference = args.reference or "WT"
    if args.require_original and (not args.input or args.case != "her_raman"):
        parse.error("--require-original 需同时提供 --input 及 --case her_raman")
    root = args.output.resolve() / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    root.mkdir(parents=True)
    data = args.input.resolve() if args.input else root / "input"
    if not args.input:
        sample(data)
    rate = args.rate_label or ("Initial rate" if args.input else "Initial rate (a.u.)")
    from importlib.metadata import version, PackageNotFoundError

    versions = {}
    for name in ("numpy", "matplotlib", "pillow", "svg2pdf-py", "pypdfium2"):
        try:
            versions[name] = version(name)
        except PackageNotFoundError:
            versions[name] = "missing"
    summary = dict(
        versions=versions,
        control="matplotlib-v2",
        repeat=args.repeat,
        mode="user" if args.input else "synthetic",
        cases={},
        python=sys.version,
        limit_seconds=LIMIT,
    )
    print(root, flush=True)
    # Continue across cases so the default two cases × three trials balance overall.
    orders = cycle(("AB", "BA"))
    commands = {"A": [str(ROOT / "scripts/pair_control.py")], "B": [__file__, "--worker"]}
    for case, files in CASES.items():
        if args.case not in (case, "all"):
            continue
        folder = root / case
        folder.mkdir()
        entry = summary["cases"][case] = dict(ok=False)
        paths = [data / f for f in files]
        try:
            hashes = [sha256(p.read_bytes()).hexdigest() for p in paths]
            entry["sha256"] = dict(zip(files, hashes))
            official = case == "her_raman" and all(
                h.startswith(prefix) for h, prefix in zip(hashes, PREFIXES)
            )
            require(
                not args.require_original or official, "文件指纹与评测截图不符，不作为原题复测"
            )
            trials = entry["trials"] = []
            for i in range(args.repeat):
                folder = root / case
                if i:
                    folder = folder / f"repeat-{i+1:02d}"
                    folder.mkdir()
                trial = {}
                trials.append(trial)
                for arm in next(orders):
                    cmd = commands[arm]
                    out = folder / arm
                    out.mkdir()
                    env = dict(
                        os.environ,
                        PYTHONUTF8="1",
                        FIGURE_HEADLESS="1",
                        FIGURE_DATA_DIR=str(folder / "state" / arm),
                        BENCH_RATE_LABEL=rate,
                        BENCH_REFERENCE_GROUP=reference,
                        MPLBACKEND="Agg",
                    )
                    env.pop("ELECTRON_RUN_AS_NODE", None)
                    start = time.perf_counter()
                    run = trial[arm] = dict(ok=False)
                    try:
                        with (folder / (arm + ".log")).open("wb") as log:
                            result = subprocess.run(
                                [sys.executable, "-B", *cmd, case, *map(str, paths), str(out)],
                                stdout=log,
                                stderr=subprocess.STDOUT,
                                env=env,
                                cwd=folder,
                                timeout=LIMIT,
                            )
                        run["seconds"] = round(time.perf_counter() - start, 3)
                        require(result.returncode == 0, f"执行失败，见 {arm}.log")
                        require(run["seconds"] <= LIMIT, "超时")
                        run.update(artifacts(out))
                        run["sha256"] = {
                            ext: sha256((out / ("figure." + ext)).read_bytes()).hexdigest()
                            for ext in ("svg", "pdf", "png")
                        }
                        run["ok"] = True
                    except Exception as exc:
                        run.setdefault("seconds", round(time.perf_counter() - start, 3))
                        run["error"] = str(exc)
                        if (out / "diagnostic.json").is_file():
                            diagnostic = load(out / "diagnostic.json")
                            run["diagnostic"] = diagnostic
                            run["error"] = diagnostic.get("error") or run["error"]
                    require(
                        [sha256(p.read_bytes()).hexdigest() for p in paths] == hashes,
                        "原始文件变化，比较作废",
                    )
                failures = [
                    arm + " " + result["error"]
                    for arm, result in trial.items()
                    if not result["ok"]
                ]
                require(not failures, "；".join(failures))
                check = compare(folder, case, official, reference)
                if not i:
                    entry.update(check)
            entry["A"], failures_a = summarize_arm(trials, "A")
            entry["B"], failures_b = summarize_arm(trials, "B")
            if failures_a or failures_b:
                entry["error"] = "；".join(failures_a + failures_b)
            else:
                entry["ok"] = True
        except Exception as exc:
            entry["error"] = str(exc)
            if entry.get("trials"):
                entry.setdefault("A", entry["trials"][-1].get("A", {}))
                entry.setdefault("B", entry["trials"][-1].get("B", {}))
                entry["error"] += f"（第 {len(entry['trials'])} 轮）"
        # Record attempted arms even if an input change interrupted a trial.
        entry["execution_order"] = ["".join(trial) for trial in entry.get("trials", [])]
        print(case, entry.get("error", "PASS"), flush=True)
        save(root / "summary.json", summary)
    if args.gallery and all(row["ok"] for row in summary["cases"].values()):
        from figure_gallery import write_gallery
        write_gallery(root, summary)
    write_report(root, summary)
    return 0 if all(r["ok"] for r in summary["cases"].values()) else 1


def write_report(root, summary):
    mode = "用户输入" if summary["mode"] == "user" else "模拟数据 · 非原题复测"
    html = [
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>双栏数据图 | 本地对比</title>
<style>
body{background:#f3f6f9;color:#152940;margin:0;font:15px/1.65 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:1520px;margin:auto;padding:32px 4%}h1,h2,h3,p{margin:0 0 10px}
h1{font-size:30px}h2{font-size:21px}h3{font-size:16px}
header{border-bottom:2px solid #123b5a;padding-bottom:16px}
small{color:#456477;font-size:14px}h2 span{float:right;font-size:15px}
section{display:grid;grid-template-columns:1fr 1fr;gap:18px;margin:12px 0}
article{background:white;padding:16px;border:1px solid #d5dfe7;border-radius:8px}
img{display:block;width:100%;margin-bottom:10px}b{color:#036c61}em{font-style:normal;color:#ad351d}
a{color:#155b94;text-underline-offset:3px;margin-right:14px}details{margin:8px 0}
summary{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere}figure{margin:28px 0 40px}
@media(max-width:850px){section{grid-template-columns:1fr}h1{font-size:23px}}
</style><main><header><small>DEEPSEEK FIGURE STUDIO　/　"""
        + mode
        + f"　/　每组 {summary['repeat']} 次独立进程，显示中位耗时"
        + """</small>
<h1>双栏数据图 · 本地对比</h1>
<p>同一批输入、同一 Python 环境，两组串行执行，每组限时 240 秒。耗时含进程启动和导出，不含父进程产物核验、模型推理及人工盲评。</p>
<p>Matplotlib 对照 v2 与插件都标明两种峰比、各组 Tm 和温差方向。两组都固定导出标识，去除动态时间戳，逐格式核验 SHA-256。字节相同只表示可复现。图面优劣请单独盲评。</p>
<small>183 × 86 mm　·　SVG / PDF / PNG 300 DPI　·　点击图片看原图　</small>
<a href="summary.json">完整结果与输入指纹</a></header>"""
    ]
    if (root / "gallery.html").is_file():
        html.append('<p><a href="gallery.html">打开离线图集 · 查看灰度、放大对照与打印</a></p>')
    for case, row in summary["cases"].items():
        title = "HER 极化曲线与拉曼光谱" if case == "her_raman" else "酶动力学与差示扫描荧光"
        state = "<b>自动检查通过</b>" if row["ok"] else "<em>需复核</em>"
        html.append(f"<figure><h2><span>{state}</span>{title}</h2>")
        if row.get("execution_order"):
            order = " / ".join(row["execution_order"])
            note = "每题先后次数完全均衡需选偶数轮。" if summary["repeat"] % 2 else ""
            html.append(f"<p>每轮执行顺序　{escape(order)}。{note}</p>")
        if row.get("ok"):
            m = row["metrics"]
            if case == "her_raman":
                detail = (
                    f"D {m['D']:g} cm⁻¹　G {m['G']:g} cm⁻¹　"
                    f"原始峰高比 {m['raw_ratio']:.4f}　线性扣基线后 {m['corrected_ratio']:.4f}"
                )
                if row["original_check"]:
                    detail += "　原题文件指纹前缀与数值已核对"
            else:
                detail = "　".join(f"{escape(k)} {v:g} °C" for k, v in m["tm"].items())
                detail += f"　ΔTm（{escape(' − '.join(m['order']))}）{m['delta_tm']:+.2f} °C"
            html.append(f"<p>{detail}</p>")
            if row.get("warnings"):
                html.append("<p>需核对的输入条件　" + escape(" ".join(row["warnings"])) + "</p>")
        if row.get("ok") and summary["repeat"] > 1:
            ratio = row["B"]["seconds"] / row["A"]["seconds"]
            stable = "两组" if all(row["A"]["identical"].values()) else "插件组"
            html.append(
                f"<p>插件用时为对照的 {ratio:.1%}。{stable}在 {summary['repeat']} 轮中三种格式均逐字节一致。</p>"
            )
        shown = (
            case
            if row["ok"] or row.get("A", {}).get("identical") or len(row.get("trials", [])) <= 1
            else f"{case}/repeat-{len(row['trials']):02d}"
        )
        html.append("<section>")
        for arm, name in (("A", "Matplotlib 对照"), ("B", "插件 MCP")):
            run = row.get(arm, {})
            html.append(f'<article><h3>{arm}　{name}　{run.get("seconds","—")} s</h3>')
            if run.get("ok"):
                html.append(
                    f'<a href="{shown}/{arm}/figure.png"><img alt="{title} · {arm}" src="{shown}/{arm}/figure.png"></a>'
                )
                html.extend(
                    f'<a href="{shown}/{arm}/figure.{ext}">{ext.upper()}</a>'
                    for ext in ("svg", "pdf", "png")
                )
                html.append(f'<small>{run["px"][0]} × {run["px"][1]} px</small>')
                if run.get("identical"):
                    status = "　".join(
                        ext.upper() + (" 一致" if stable else " 有变化")
                        for ext, stable in run["identical"].items()
                    )
                    times = " / ".join(str(t[arm]["seconds"]) for t in row["trials"])
                    html.append(f"<p>文件字节　{status}</p><small>每轮用时　{times} s</small>")
                    dist = run.get("seconds_distribution", {})
                    if "p90" in dist:
                        html.append(
                            f"<br><small>范围 {dist['min']}–{dist['max']} s　"
                            f"P90 {dist['p90']} s（样本内线性插值）</small>"
                        )
            elif run:
                if run.get("diagnostic"):
                    html.append(f'<a href="{shown}/{arm}/diagnostic.json">输入问题与下一步</a>')
                html.append(
                    f'<em>{escape(run.get("error",""))}</em>　<a href="{shown}/{arm}.log">日志</a>'
                )
            html.append("</article>")
        html.append("</section>")
        if row.get("ok"):
            html.append(
                f'<p>两组数值一致。插件回读 {row["points"]} 个数据点和 {row["bars"]} 根误差棒，未检出文字越界或压线。</p>'
            )
            for filename, label in [
                ("figure.figureproj.json", "可编辑工程"),
                ("caption.txt", "图注与计算口径"),
                ("content_map.csv", "逐点核对表"),
                ("pair.json", "检查明细"),
                ("lineage.json", "溯源"),
            ]:
                html.append(f'<a href="{case}/B/{filename}">{label}</a>')
        else:
            html.append(f'<em>{escape(row.get("error",""))}</em>')
        html.append("</figure>")
    html.append(
        "<small>自动检查不判定统计方法是否适合样品。投稿前请人工复核单位、标注、图例及原始采集条件。</small></main></html>"
    )
    (root / "index.html").write_text("\n".join(html), encoding="utf8")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        plugin(*sys.argv[2:5], Path(sys.argv[5]))
    else:
        sys.exit(main())
