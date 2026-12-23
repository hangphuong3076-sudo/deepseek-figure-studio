"""Isolated package test. Use --local-only to avoid npm and DSH entirely."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-only", action="store_true",
                        help="从 Git 受跟踪文件生成并核验本地归档，跳过 npm 和 DSH 宿主注册")
    local_only = parser.parse_args().local_only
    dest = ROOT / "dist" / "pack-check" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    dest.mkdir(parents=True)
    env = dict(
        os.environ,
        DSH_HOME=str(dest / "dsh"),
        FIGURE_DATA_DIR=str(dest / "state"),
        FIGURE_PYTHON=sys.executable,
        FIGURE_HEADLESS="1",
        PYTHONUTF8="1",
        npm_config_cache=str(dest / "cache"),
    )
    env.pop("ELECTRON_RUN_AS_NODE", None)
    env.pop("DEEPSEEK_API_KEY", None)

    def run(*cmd, cwd=dest):
        result = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            text=True,
            encoding="utf8",
            errors="replace",
            capture_output=True,
            timeout=180,
        )
        with (dest / "commands.log").open("a", encoding="utf8") as log:
            log.write(
                f"{cmd[0]} {cmd[1]}   exit={result.returncode}\n{result.stdout}\n{result.stderr}\n"
            )
        if result.returncode:
            raise RuntimeError(f"{result.stderr[-1200:]}\nSee {dest/'commands.log'}")
        return result.stdout

    sys.path.insert(0, str(ROOT / "mcp"))
    import tools_spec

    if tools_spec.build_tools_json() != json.loads(
        (ROOT / "mcp/tools.json").read_text(encoding="utf8")
    ):
        raise RuntimeError(
            "工具声明与当前依赖不一致，请在完整插件环境运行 python -B mcp/tools_spec.py"
        )
    if local_only:
        if __package__:
            from . import local_pack
        else:
            import local_pack

        package = local_pack.build(ROOT, dest)
    else:
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if not npm:
            raise RuntimeError("npm not found")
        package = json.loads(
            run(
                npm,
                "pack",
                "--offline",
                "--ignore-scripts",
                "--json",
                "--pack-destination",
                str(dest),
                cwd=ROOT,
            )
        )[0]
    tar = dest / package["filename"]
    paths = {item["path"] for item in package["files"]}
    # -B prevents new bytecode writes but can still load pre-existing caches.
    # Reject local runtime state before installing or measuring the package.
    runtime_files = [
        path for path in paths
        if {"__pycache__", ".pytest_cache"}.intersection(Path(path).parts)
        or path.endswith((".pyc", ".pyo", ".log"))
        or path.startswith("mcp/projects/")
    ]
    if runtime_files:
        raise RuntimeError(f"安装包混入 {len(runtime_files)} 个缓存或工作区文件")
    needed = {
        "host-log.js",
        "mcp/host-replies.mjs",
        "mcp/host-catalog.mjs",
        "mcp/test_host_replies.mjs",
        "mcp/test_history_replay.mjs",
        "mcp/test_branch_replay.py",
        "mcp/test_project_identity.py",
        "mcp/test_lineage_compact.py",
        "llm-bridge.js",
        "index.js",
        "client.js",
        "mcp/tools.json",
        "mcp/server.py",
        "mcp/draw_start.py",
        "mcp/py/pair_review.py",
        "mcp/py/pair_draw.py",
        "mcp/py/export_bounds.py",
        "mcp/test_export_bounds.py",
        "mcp/test_export_bounds_ui.mjs",
        "mcp/py/spectrum_text.py",
        "mcp/py/figure_input.py",
        "mcp/py/pair_annotations.py",
        "mcp/py/pair_guides.py",
        "mcp/py/instruments/dataset.py",
        "mcp/py/instruments/readers/autolab_nova_ascii.py",
        "mcp/py/instruments/readers/chi_text_cv.py",
        "mcp/viewer_static/app/data-wizard.js",
        "mcp/viewer_static/app/import.js",
        "mcp/viewer_static/app/export.js",
        "mcp/py/pair_data.py",
        "mcp/test_data_pair.py",
        "mcp/py/pair_edits.py",
        "mcp/py/pair_semantics.py",
        "mcp/viewer_static/app/data-pair.js",
        "mcp/viewer_static/styles/data-pair.css",
        "scripts/pair_samples.py",
        "scripts/draw_labels.py",
        "scripts/benchmark_workbook.py",
        "scripts/pair_control.py",
        "scripts/blind_review.py",
        "docs/blind-review.md",
        "docs/figure-tools.md",
        "skills/figure-drawing/SKILL.md",
        "presets/data-pair.json",
        "scripts/compare_figures.py",
        "scripts/figure_gallery.py",
        "scripts/figure_gallery.html",
        "scripts/render_pair.py",
    }
    if (ROOT / "SKILL.md").is_file() and (ROOT / "SKILL.md").read_text(encoding="utf8") != (
        ROOT / "skills/figure-drawing/SKILL.md"
    ).read_text(encoding="utf8"):
        raise RuntimeError("两种技能入口不一致，请同步 SKILL.md")
    # The downloadable source ZIP intentionally excludes public test records.
    # In a source checkout verify that the archive retained all present samples.
    scans = [
        "mcp/fixtures/instruments/chi_cv_ecat_mit.txt",
        "mcp/fixtures/instruments/autolab_nova_ascii_theher_lsv.txt",
    ]
    needed.update(path for path in scans if (ROOT / path).is_file())
    # The Git-only snapshot intentionally omits untracked tests during development.
    # Standard installations must exercise all of these regression suites.
    archive_tests = ["test_text_collisions", "test_layout_delivery", "test_flow_containment",
                     "test_bridge_recovery", "test_acquisition_metadata", "test_rendered_audit",
                     "test_startup_resolution"]
    if not local_only:
        needed.update(f"mcp/{name}.py" for name in archive_tests)
        needed.add("mcp/test_client.mjs")
    if needed - paths:
        raise RuntimeError(f"打包缺少 {needed-paths}")
    if local_only and "scripts/local_pack.py" not in paths:
        raise RuntimeError("本地打包脚本未被 Git 跟踪")
    dsh = None if local_only else (env.get("DSH_CLI") or shutil.which("dsh"))
    report = dict(package=tar.name, integrity=package["integrity"], host="not_checked")
    if local_only:
        profile = dest / "dsh/profiles/figure-test"
        local_pack.stage(tar, package, profile)
        report["local_archive"] = dict(verified_files=len(paths), package_manager=False)
        run(sys.executable, "-B", "-m", "unittest", "test_local_pack",
            cwd=profile / "node_modules/dsh-figure-studio/scripts")
    elif dsh:
        profile = dest / "dsh/profiles/figure-test"
        run(dsh, "figure-test", "--from-default-profile", "headless", "--dump-config")
        run(
            dsh,
            "plugin",
            "--profile",
            "figure-test",
            "add",
            "--offline",
            "--ignore-scripts",
            str(tar),
        )
        run(dsh, "figure-test", "--help")
        events = [
            json.loads(line)
            for f in (dest / "state/logs").glob("*.jsonl")
            for line in f.read_text(encoding="utf8").splitlines()
        ]
        expected = [
            t["name"]
            for t in json.loads((ROOT / "mcp/tools.json").read_text(encoding="utf8"))["tools"]
        ]
        if not any(e["event"] == "tools.registered" and e["tools"] == expected for e in events):
            raise RuntimeError(f"宿主未注册全部工具，详见 {dest}")
        if any(e.get("start_viewer") or e["event"] == "window.spawn" for e in events):
            raise RuntimeError("无头环境不应自动打开窗口")
        report.update(host="registered", tools=len(expected), dsh=run(dsh, "--version").strip())
    else:
        profile = dest
        (dest / "package.json").write_text('{"private":true}', encoding="utf8")
        run(
            npm,
            "install",
            "--ignore-scripts",
            "--offline",
            "--legacy-peer-deps",
            "--no-audit",
            str(tar),
        )
    run(
        "node",
        "--input-type=module",
        "-e",
        "import 'dsh-figure-studio/client'; console.log(import.meta.resolve('dsh-figure-studio'))",
        cwd=profile,
    )
    plugin = profile / "node_modules/dsh-figure-studio"
    runtime = json.loads(run(
        "node", "--input-type=module", "-e",
        "import {runtimeBuild} from './mcp/host-runtime.mjs';"
        "console.log(JSON.stringify(runtimeBuild('.')))",
        cwd=plugin,
    ))
    if not runtime.get("build_id") or runtime.get("build_protocol") != 1:
        raise RuntimeError("离线安装包无法核对构建标识")
    report["runtime"] = runtime
    # Exercise the Python + JS pipeline directly from the staged package.
    node_tests = ["test_host_replies.mjs", "test_history_replay.mjs", "test_export_bounds_ui.mjs",
                  "test_host_review_route.mjs", "test_host_runtime.mjs", "test_build_identity.mjs",
                  "test_tabs_transactions.mjs"]
    if "mcp/test_client.mjs" in paths:
        node_tests.append("test_client.mjs")
    run("node", "--experimental-vm-modules", "--test", *node_tests, cwd=plugin / "mcp")
    report["installed_node_tests"] = node_tests
    tests = [
        "test_edit_recovery", "test_result_bundle", "test_pair_delivery", "test_pair_integrity", "test_scan_contract",
        "test_pair_peak_layout", "test_lazy_server", "test_lineage_compact", "test_branch_replay",
        "test_data_pair.DataPair.test_txt_paths_agree_even_on_ambiguous_headers_and_empty_cells",
        "test_data_pair.DataPair.test_create_chart_error_parameter", "test_data_pair.DataPair.test_native_bars",
        "test_project_identity", "test_spreadsheet", "test_pair_semantics", "test_pair_edits",
        "test_pair_workflow", "test_compare_figures", "test_export_scopes", "test_chart_canvas_fit",
        "test_export_bounds", "test_pair_sheet_binding", "test_viewer_state_safety",
        "test_build_identity", "test_pdf_repro", "test_font_coverage", "test_applog", "test_figpaths",
        "test_pair_axis_units", "test_single_export_targets", "test_viewer_export_race",
        "test_review_multimodal.HostMessageOnlyTests", "test_review_multimodal.ReviewMultimodalTests",
        "test_provenance_delivery.ProvenanceDeliveryTests.test_bundle_ready_partial_duplicates_nan_traversal_and_redaction",
    ]
    tests.extend(name for name in archive_tests if f"mcp/{name}.py" in paths)
    report["public_scans"] = [path for path in scans if (plugin / path).is_file()]
    if all(path in paths for path in scans) and len(report["public_scans"]) != len(scans):
        raise RuntimeError("安装后找不到包内的仪器测试原表")
    if report["public_scans"]:
        tests.append("test_instrument_curve_order")
    run(sys.executable, "-B", "-m", "unittest", *tests, cwd=plugin / "mcp")
    report["installed_tests"] = tests
    run(
        sys.executable,
        "-B",
        str(plugin / "scripts/compare_figures.py"),
        "--gallery",
        "--output",
        str(dest / "runs"),
    )
    comparison = next((dest / "runs").glob("*/index.html"))
    report["comparison"] = str(comparison)
    gallery = comparison.with_name("gallery.html")
    if not gallery.is_file():
        raise RuntimeError("安装版未生成离线图集")
    report["gallery"] = str(gallery)
    for case in ("her_raman", "kinetics_dsf"):
        for name in ("result.json", "manifest.json"):
            record = json.loads((comparison.parent / case / "B" / name).read_bytes())
            if any(record.get(key) != value for key, value in runtime.items()):
                raise RuntimeError(f"{case} 的 {name} 构建标识与宿主不符")
        run(
            sys.executable,
            "-B",
            str(plugin / "scripts/render_pair.py"),
            "--input",
            str(comparison.parent / "input"),
            "--replay",
            str(comparison.parent / case / "B" / "pair.json"),
            "--output",
            str(dest / "replay" / case),
        )
    report["replay"] = "both cases identical"
    # Reorder only the measured signal columns. The change should affect the
    # source fingerprint, but not the scientific conclusion or rendered bytes.
    import csv

    inputs = dest / "reordered"
    inputs.mkdir()
    shutil.copyfile(comparison.parent / "input/kinetics.csv", inputs / "kinetics.csv")
    with (
        (comparison.parent / "input/dsf.csv").open(encoding="utf8", newline="") as src,
        (inputs / "dsf.csv").open("w", encoding="utf8", newline="") as dst,
    ):
        csv.writer(dst).writerows([x, b, a] for x, a, b in csv.reader(src))
    base = comparison.parent / "kinetics_dsf/B/pair.json"
    run(
        sys.executable,
        "-B",
        str(plugin / "scripts/render_pair.py"),
        "--input",
        str(inputs),
        "--refresh",
        str(base),
        "--output",
        str(dest / "updated"),
    )
    prev = json.loads(base.read_text(encoding="utf8"))
    now = json.loads((dest / "updated/pair.json").read_text(encoding="utf8"))
    if (
        prev["replay"]["outputs"] != now["replay"]["outputs"]
        or now["metrics"]["delta_tm"] != -6.5
        or now["refresh"]["changed_inputs"] != ["dsf.csv"]
    ):
        raise RuntimeError("换序后的样品绑定或渲染不一致")
    report["refresh"] = "reordered DSF, unchanged outputs"
    # Prove that saved manual styling persists across a real data change. Never
    # edit the original run and require replay to work without the edited project.
    project = json.loads((base.parent / "figure.figureproj.json").read_text(encoding="utf8"))
    plot = next(el for el in project["doc"]["elements"] if el["id"] == "plot-b")
    plot["chart"]["presentation"]["series"]["group|series|s:WT"]["stroke"] = "#862E87"
    saved = dest / "edited.figureproj.json"
    saved.write_text(json.dumps(project, ensure_ascii=False), encoding="utf8")
    with (inputs / "dsf.csv").open(encoding="utf8", newline="") as src:
        head, *rows = csv.reader(src)
    with (inputs / "dsf.csv").open("w", encoding="utf8", newline="") as dst:
        writer = csv.writer(dst)
        writer.writerow(head)
        writer.writerows([float(t) + 1, b, a] for t, b, a in rows)
    for flag, source, out in (
        ("--refresh-project", saved, "restyled"),
        ("--replay", dest / "restyled/pair.json", "restyled-replay"),
    ):
        run(
            sys.executable,
            "-B",
            str(plugin / "scripts/render_pair.py"),
            "--input",
            str(inputs),
            flag,
            str(source),
            "--output",
            str(dest / out),
        )
    refreshed = json.loads((dest / "restyled/pair.json").read_text(encoding="utf8"))
    if refreshed["metrics"]["tm"]["WT"] != 60 or "#862E87" not in (
        dest / "restyled/figure.svg"
    ).read_text(encoding="utf8"):
        raise RuntimeError("换表时未同步更新 WT 温度或保留其颜色")
    report["project_refresh"] = "new Tm, saved WT style, identical replay"
    run(
        sys.executable,
        "-B",
        str(plugin / "scripts/blind_review.py"),
        "create",
        str(comparison.parent),
        "--output",
        str(dest / "blind"),
        "--reviewers",
        "3",
    )
    report["blind_forms"] = len(list((dest / "blind/send").glob("*.html")))
    if report["blind_forms"] != 3:
        raise RuntimeError("匿名评审页面生成不完整")
    run(
        sys.executable,
        "-B",
        str(plugin / "scripts/pair_samples.py"),
        "--output",
        str(dest / "demo"),
    )
    for case in ("her_raman", "kinetics_dsf"):
        run(
            sys.executable,
            "-B",
            str(plugin / "scripts/render_pair.py"),
            "--input",
            str(dest / "demo/batch-02"),
            "--refresh",
            str(comparison.parent / case / "B/pair.json"),
            "--output",
            str(dest / "demo-check" / case),
        )

    def demo_metrics(case):
        return json.loads((dest / "demo-check" / case / "pair.json").read_text(encoding="utf8"))[
            "metrics"
        ]

    her, dsf = demo_metrics("her_raman"), demo_metrics("kinetics_dsf")
    if (her["D"], her["G"], dsf["tm"]["WT"], dsf["delta_tm"]) != (1366, 1606, 60, -6.5):
        raise RuntimeError("练习数据未能复现预期变化")
    report["demo"] = "both second batches verified"
    (dest / "check.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )
    print(dest, report)


if __name__ == "__main__":
    main()
