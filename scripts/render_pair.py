"""Generate a fixed data pair or verify a previous render against fresh files."""

import argparse
import os
from pathlib import Path
import sys

from compare_figures import CASES, ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--case", choices=CASES)
    mode.add_argument("--replay", type=Path, help="核验上次 pair.json 记录的输入、预设和三种图件")
    mode.add_argument("--refresh", type=Path, help="按上次 pair.json 绑定的样品及标签重算新表")
    mode.add_argument(
        "--refresh-project", type=Path, help="使用编辑过的双图工程 JSON 换表，保留可识别的样式"
    )
    parser.add_argument("--left", help="输入目录中的左表文件名")
    parser.add_argument("--right", help="输入目录中的右表文件名")
    parser.add_argument("--reference", help="DSF 参照组原名，ΔTm 为另一组减参照组")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="空目录或新目录")
    parser.add_argument("--x-label")
    parser.add_argument("--y-label")
    parser.add_argument("--outline-svg", action=argparse.BooleanOptionalAction,
                        help="另存文字转曲 SVG，默认仅在检测到易缺字标签时生成")
    parser.add_argument("--draw-document", action="store_true",
                        help="另存供 LibreOffice Draw 使用的 figure.draw.fodg 和转曲 SVG")
    args = parser.parse_args()
    os.environ["FIGURE_HEADLESS"] = "1"
    os.environ.pop("ELECTRON_RUN_AS_NODE", None)
    sys.path.insert(0, str(ROOT / "mcp"))
    import server
    from pair_data import build_pair, load_previous

    settings = {k: v for k, v in vars(args).items() if k.endswith("_label") and v}
    if args.reference is not None:
        settings["reference_group"] = args.reference
    prior = None
    case = args.case
    saved = args.replay or args.refresh
    if args.refresh_project:
        if settings:
            parser.error("工程换表沿用原标签与参照组。更改设置请用 --case")
        try:
            doc = server.tool_figure_load_project({"path": str(args.refresh_project.resolve())})[
                "doc"
            ]
        except server.ToolError as exc:
            parser.error(str(exc))
        case = doc.get("meta", {}).get("recipe")
        if case not in CASES:
            parser.error("请选择已保存的双图工程")
        files = CASES[case]
        settings["refresh_project"] = str(args.refresh_project.resolve())
    elif saved:
        if settings:
            parser.error("复现和换表沿用原标签与参照组。更改设置请用 --case")
        prior = load_previous(saved)
        record = prior["replay"]
        case = record["recipe"]
        files = [item["name"] for item in record["inputs"]]
        if args.refresh:
            settings["refresh_from"] = str(saved.resolve())
        elif "bindings" not in record:
            print("按历史记录核对旧图，旧版列序规则仅用于本次严格复现。")
    else:
        files = CASES[case]
    if args.left or args.right:
        if args.replay:
            parser.error("严格复现需要原文件名")
        files = [args.left or files[0], args.right or files[1]]
        if any(Path(name).name != name or name in (".", "..") for name in files):
            parser.error("--left 和 --right 仅接受文件名，目录用 --input 设置")
    paths = [(args.input / name).resolve() for name in files]
    out = args.output.resolve()
    if args.outline_svg is not None:
        settings["outline_svg"] = args.outline_svg
    if args.draw_document:
        settings["draw_document"] = True
    params = dict(
        recipe=case,
        left_path=str(paths[0]),
        right_path=str(paths[1]),
        output_directory=str(out),
        **settings,
    )
    try:
        result = (
            build_pair(server, params, replay=prior)
            if args.replay
            else server.tool_figure_data_pair(params)
        )
    except server.ToolError as exc:
        raise ValueError(str(exc)) from exc
    if not result["ok"]:
        hint = (
            " 请用 --reference 指定已确认的参照组。"
            if result.get("field") == "reference_group"
            else ""
        )
        raise ValueError(result["error"] + hint)
    print(out)
    if result.get("draw_document", {}).get("status") == "titled_outlines":
        print("在 LibreOffice Draw 中打开 figure.draw.fodg，另存 SVG 时可保留对象标题。")
    for warning in result.get("warnings", []):
        print("请核对　" + warning)
    if args.refresh_project:
        print("已重新计算，保留的编辑包括 " + ("、".join(result["changes"]["preserved"]) or "无"))
    elif args.replay:
        if record != result["replay"]:
            raise ValueError("复现不一致，请核对前后两份 pair.json 的 replay 字段和渲染环境")
        print("复现通过，输入、预设、SVG、PDF、PNG 指纹全部一致。")
    elif args.refresh:
        changed = result["refresh"]["changed_inputs"]
        print("已沿用原设置重新计算。内容变化的文件为 " + ("、".join(changed) or "无"))
    else:
        print("已通过自动检查。复现时使用 --replay 指向此目录的 pair.json。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        sys.exit(str(exc))
