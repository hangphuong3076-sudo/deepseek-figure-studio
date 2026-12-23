"""Restore explicit SVG names from retained LibreOffice Draw object titles."""

import argparse
from hashlib import sha256
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET


SVG = "{http://www.w3.org/2000/svg}"


def _read(path):
    if path.stat().st_size > 16 * 1024**2:
        raise ValueError("文件过大，请使用双图交付目录中的原始副本。")
    return path.read_bytes()


def restore(directory, saved, output):
    from pair_data import load_previous

    if saved.suffix.lower() != ".svg" or output.suffix.lower() != ".svg":
        raise ValueError("输入和输出均应使用 .svg 扩展名。")
    if not (directory / "result.json").is_file():
        raise ValueError("缺少 result.json，请指定完整交付目录。")
    report = load_previous(directory / "pair.json")
    detail = report.get("draw_document") or {}
    if detail.get("status") != "titled_outlines":
        raise ValueError("请使用 --draw-document 生成带标题的 Draw 副本。")
    original = _read(directory / "figure.outlined.svg")
    if (sha256(original).hexdigest() != detail["outline_sha256"] or
            sha256(_read(directory / "figure.draw.fodg")).hexdigest() != detail["sha256"]):
        raise ValueError("交付副本已更改，请核对原文件。")
    source = ET.fromstring(original)
    expected = [n.get("aria-label") for n in source.iter(SVG + "path") if n.get("aria-label")]
    data = _read(saved).decode("utf-8-sig")
    if "<!ENTITY" in data:
        raise ValueError("不支持 XML 实体声明。")
    root = ET.fromstring(data)
    if (root.tag != SVG + "svg" or
            any(root.get(k) != source.get(k) for k in ("width", "height"))):
        raise ValueError("Draw 导出页面与原图尺寸不符。")
    # Use each object's own title, never infer names from path order or proximity.
    allowed = {SVG + t for t in ("svg", "defs", "clipPath", "g", "rect", "path", "use", "title")}
    labels = []
    for node in root.iter():
        if node.tag not in allowed:
            raise ValueError("请使用 Draw 直接导出的矢量 SVG。")
        for attr, value in node.attrib.items():
            key = attr.split("}")[-1].lower()
            if (key.startswith("on") or key in {"base", "style", "aria-label", "aria-labelledby"}
                    or (key == "href" and not value.startswith("#"))
                    or ("url(" in value.lower() and not re.fullmatch(r"url\(#[\w.-]+\)", value))):
                raise ValueError("不支持此外部引用、样式或已标注文件。")
        title = node.find(SVG + "title")
        if title is None:
            continue
        paths = list(node.iter(SVG + "path"))
        if (node.tag != SVG + "g" or node.get("class") != "Graphic" or len(title)
                or len(node.findall(SVG + "title")) != 1 or len(paths) != 1 or not paths[0].get("d")):
            raise ValueError("Draw 标题与路径不能一一对应，请重新导出。")
        label = (title.text or "").rstrip()
        labels.append(label)
        node.set("role", "img")
        node.set("aria-label", label)
    if not labels or labels != expected or len(labels) != detail["labels"]:
        raise ValueError("标题缺失、改名或顺序变化，请从原始 figure.draw.fodg 重新导出。")
    ET.register_namespace("", SVG[1:-1])
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    converted = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    with output.open("xb") as stream:
        stream.write(converted)
    return len(labels)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp" / "py"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="含 pair.json 的双图目录")
    parser.add_argument("saved", type=Path, help="用 Draw 从 figure.draw.fodg 导出的 SVG")
    parser.add_argument("output", type=Path, help="新的 SVG 文件名，不能覆盖已有文件")
    args = parser.parse_args()
    try:
        count = restore(args.directory, args.saved, args.output)
    except (OSError, ValueError, ET.ParseError, KeyError) as exc:
        sys.exit(str(exc))
    print(f"已保留 {count} 处对象标题并添加 aria-label，请对照 PDF 检查图形与标注。")
