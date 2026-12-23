"""Build a portable, offline figure review from a successful local comparison."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from pathlib import Path


CASES = {
    "her_raman": ("极化与光谱", "析氢极化曲线与拉曼光谱", "HER  /  RAMAN"),
    "kinetics_dsf": ("动力学与热转移", "酶动力学与热转移曲线", "KINETICS  /  DSF"),
}
TYPES = {"png": "image/png", "pdf": "application/pdf", "svg": "image/svg+xml"}


def _asset(folder, run, ext):
    content = (folder / ("figure." + ext)).read_bytes()
    if sha256(content).hexdigest() != run["sha256"][ext]:
        raise ValueError(f"图件已改变，请重新核对 {folder.name}/figure.{ext}")
    return "data:" + TYPES[ext] + ";base64," + b64encode(content).decode("ascii")


def _notes(case, m):
    if case == "her_raman":
        value = f'{m["corrected_ratio"]:.4f}'
        heading = "扣基线后峰高比　I<sub>D</sub> / I<sub>G</sub>"
        facts = [("原始峰高比", f'{m["raw_ratio"]:.4f}')]
        facts.extend((k + " 峰", f'{m[k]:g} cm⁻¹') for k in ("D", "G"))
        bands = " 和 ".join(f"{a:g}–{b:g}" for a, b in m["baseline"]["windows"])
        method = (f"取 {bands} cm⁻¹ 两段数据拟合线性基线。"
                  "在 D、G 原始峰位分别扣除基线，再计算峰高比。")
        caption = ("左图比较相同电位下各组的电流密度。右图阴影标出基线拟合区间，"
                   f'扣除基线前后的峰高比分别为 {m["raw_ratio"]:.4f} 和 {value}。')
    else:
        target, reference = m["order"]
        delta = m["delta_tm"]
        heading = f"ΔT<sub>m</sub>　{escape(target)} − {escape(reference)}"
        facts = [(f"{escape(name)} 的 T<sub>m</sub>", f'{m["tm"][name]:g} °C')
                 for name in (target, reference)]
        facts.append(("每点重复数", f'n = {m["n"][target]}'))
        method = ("误差棒表示样本标准差，计算方差时除以 n − 1。重复类型需核实。"
                  "以荧光曲线中心割线斜率绝对值最大处的采样温度估计 T<sub>m</sub>。")
        if delta:
            difference = f"{abs(delta):.2f}" if abs(delta) >= 0.01 else f"{abs(delta):.2g}"
            value = ("+" if delta > 0 else "−") + difference + "<small> °C</small>"
            comparison = f'比 {escape(reference)} {"高" if delta > 0 else "低"} {difference} °C'
        else:
            value = "0.00<small> °C</small>"
            comparison = f'与 {escape(reference)} 相同'
        caption = ("左图比较各底物浓度下的平均初速。右图中，"
                   f"{escape(target)} 的 T<sub>m</sub> {comparison}。温差的精度受采样间隔限制。")
    lines = "".join(f"<div><dt>{name}</dt><dd>{val}</dd></div>" for name, val in facts)
    return (f'<div class="reading"><p>{heading}</p><strong>{value}</strong></div>'
            f'<dl>{lines}</dl><p class="method">{method}</p>'), caption


def _page(root, case, row, number, repeat, mode):
    _, title, field = CASES[case]
    notes, caption = _notes(case, row["metrics"])
    plots = []
    for arm, label in (("B", "插件成图"), ("A", "独立对照")):
        run, folder = row[arm], root / case / arm
        if not run["ok"] or (repeat > 1 and not all(run["identical"].get(k) for k in TYPES)):
            raise ValueError("图件未通过一致性复核，无法生成图集")
        links = []
        for ext in TYPES:
            src = _asset(folder, run, ext)
            if ext == "png":
                png = src
            links.append(f'<a href="{src}" download="{case}-{arm}.{ext}">{ext.upper()}</a>')
        plots.append(f'''<figure class="arm-{arm}">
          <button class="zoom" aria-label="放大{label}，{title}">
            <img alt="{label}，{title}" src="{png}" width="{run["px"][0]}" height="{run["px"][1]}">
          </button>
          <figcaption><span>{label}</span><span class="size">183 × 86 mm　300 DPI</span>
          <span class="files">{"".join(links)}</span></figcaption>
        </figure>''')
    warnings = "".join(f"<li>{escape(text)}</li>" for text in row.get("warnings", []))
    if warnings:
        warnings = f'<div class="warning"><b>需核对</b><ul>{warnings}</ul></div>'
    check = (f"两组各自 {repeat} 轮输出逐字节一致" if repeat > 1 else "仅运行一轮，未做跨轮复现检查")
    errors = f' · {row["bars"]} 根误差棒' if row["bars"] else ""
    return f'''<section class="page" data-case="{case}" aria-labelledby="head-{number}">
      <div class="title"><div><p class="eyebrow">FIG. {number:02}　/　{field}</p>
      <h1 id="head-{number}">{title}</h1></div>
      <span class="tag">{mode}</span></div>
      <div class="spread">
        <div class="frame">
          <div class="toolbar">
            <div role="group" aria-label="显示图件" class="modes">
              <button data-view="B" aria-pressed="true">插件成图</button>
              <button data-view="A" aria-pressed="false">独立对照</button>
              <button data-view="both" aria-pressed="false">并排</button>
            </div>
            <div class="tools">
              <button class="gray" aria-pressed="false" title="模拟灰度打印"><i></i>灰度</button>
              <button class="expand" aria-label="放大图件"><svg viewBox="0 0 20 20"><path d="M8 3H3v5m9-5h5v5M3 12v5h5m9-5v5h-5"/></svg>放大</button>
            </div>
          </div>
          <div class="plots">{"".join(plots)}</div>
        </div>
        <aside>{notes}</aside>
      </div>
      <div class="legend"><p><b>读图</b>{caption}</p>{warnings}</div>
      <details><summary>核对记录<span>{row["points"]} 个数据点{errors}</span></summary>
        <p>{check}。已核对两组计算结果，并从插件 SVG 回读点位。图面及科学解释仍需人工复核。</p>
        <p>插件 {row["B"]["seconds"]:.3f} 秒，Matplotlib 对照 {row["A"]["seconds"]:.3f} 秒。
        两组各启动 {repeat} 次，取中位数，包含进程启动与导出，不含人工审核与模型推理。</p>
      </details>
      <div class="folio">FIGURE STUDIO　 /　 {mode} <span>{number:02}</span></div>
    </section>'''


def write_gallery(root, summary):
    """Include only verified figures, displayed measurements and review notes."""
    cases = summary["cases"]
    if not cases or any(k not in CASES or not row.get("ok") for k, row in cases.items()):
        raise ValueError("仅可为通过自动检查的双图生成图集")
    mode = "合成示例" if summary["mode"] == "synthetic" else "本地输入"
    nav, pages = [], []
    for i, (case, row) in enumerate(cases.items(), 1):
        nav.append(f'<button data-page="{case}" aria-pressed="{str(i == 1).lower()}">'
                   f'<span>{i:02}</span>{CASES[case][0]}</button>')
        pages.append(_page(root, case, row, i, summary["repeat"], mode))
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    html = template.replace("<!--nav-->", "".join(nav)).replace("<!--pages-->", "".join(pages))
    (root / "gallery.html").write_text(html, encoding="utf8")
