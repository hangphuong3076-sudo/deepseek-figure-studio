"""Offline pairwise review. Only the self-contained HTML files in send/ are for reviewers."""

import argparse
import base64
from hashlib import sha256
from html import escape
import io
import json
from pathlib import Path
import random
from uuid import uuid4

from PIL import Image

SCHEMA = "figure-review/1"
CASES = {"her_raman": "HER 极化与拉曼光谱", "kinetics_dsf": "酶动力学与热转变"}
RUBRIC = {
    "meaning": ("科学表达", "曲线、单位、正负号、分组与计算口径能否对应核对值？"),
    "labels": ("标注可读", "轴名、刻度、图例和峰标是否易读，样品是否容易区分？"),
    "clearance": ("遮挡与裁切", "标注是否压线、出边界或相互遮挡？请放大检查。"),
    "publication": ("交付质量", "双栏图的层次、对齐和留白是否便于阅读，哪张需要的返工更少？"),
}
CHOICES = {"first": "图 1 更好", "tie": "相当", "second": "图 2 更好", "na": "无法判断"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def save(path, value):
    with path.open("x", encoding="utf8") as file:
        json.dump(value, file, ensure_ascii=False, indent=2, allow_nan=False)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def facts(case, m):
    if case == "her_raman":
        return (
            f"D 峰 {m['D']:g} cm⁻¹，G 峰 {m['G']:g} cm⁻¹。"
            f"原始峰高比 {m['raw_ratio']:.4f}，线性扣基线后 {m['corrected_ratio']:.4f}。"
            "任一种比值都须说明口径。"
        )
    group, ref = m["order"]
    labels = "，".join(f"{name} 的 Tm 为 {m['tm'][name]:g} °C" for name in (group, ref))
    return (
        f"{labels}。ΔTm（{group} − {ref}）为 {m['delta_tm']:+.2f} °C。"
        f"速率为均值与样本 SD，每组每点 {m['n'][ref]} 个重复值。"
    )


def image_pair(folder, row):
    images = {}
    for arm in ("A", "B"):
        raw = (folder / arm / "figure.png").read_bytes()
        info = row[arm]
        fingerprint = sha256(raw).hexdigest()
        require(
            info["ok"] is True
            and fingerprint == info["sha256"]["png"] == row["trials"][0][arm]["sha256"]["png"],
            "图件与首轮验证记录不一致",
        )
        with Image.open(io.BytesIO(raw)) as im:
            require(
                im.format == "PNG"
                and list(im.size) == info["px"]
                and im.width * im.height <= 16_000_000,
                "图件尺寸或格式异常",
            )
            images[arm] = im.convert("RGBA")
    # Match canvas dimensions without resampling, discarding encoder metadata.
    size = max(im.width for im in images.values()), max(im.height for im in images.values())
    sources = {}
    for arm, im in images.items():
        canvas = Image.new("RGB", size, "white")
        canvas.paste(im, ((size[0] - im.width) // 2, (size[1] - im.height) // 2), im)
        data = io.BytesIO()
        canvas.save(data, format="PNG")
        sources[arm] = base64.b64encode(data.getvalue()).decode("ascii")
    return sources


def section(i, case, order, sources, evidence):
    cards = "".join(
        f'<button type="button" class="zoom"><b>图 {j}</b> · 点击放大'
        f'<img alt="第 {i+1} 题图 {j}" src="data:image/png;base64,{sources[arm]}"></button>'
        for j, arm in enumerate(order, 1)
    )
    fields = []
    for criterion, (title, hint) in RUBRIC.items():
        options = "".join(
            f'<label><input type="radio" name="{i}-{criterion}" value="{value}">{caption}</label>'
            for value, caption in CHOICES.items()
        )
        fields.append(f"<fieldset><legend>{title}</legend><p>{hint}</p>{options}</fieldset>")
    return (
        f'<article><h2>{i+1:02d}　{CASES[case]}</h2><div class="pictures">{cards}</div>'
        f'<p class="facts"><strong>核对值　</strong>{escape(evidence)}</p>'
        f'<div class="grid">{"".join(fields)}</div>'
        f'<label class="notes">备注（可选）<textarea maxlength="1000" '
        f'name="{i}-notes" placeholder="请注明图号、具体问题及位置，避免写入个人信息。"></textarea>'
        "</label></article>"
    )


PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; script-src 'unsafe-inline'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>科研双栏图 · 匿名评阅</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f4f7f8;color:#162f43;font:16px/1.6 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:1800px;margin:auto;padding:24px 3% 60px}h1,h2,p{margin:0 0 10px}h1{font-size:30px}h2{font-size:22px}
header{padding:12px 0;border-bottom:2px solid #17566b}small{color:#36687b;font-weight:600}
article{padding:24px 0}button,textarea,input{font:inherit}button{cursor:pointer;padding:7px 15px;border:1px solid #afc2cb;border-radius:6px;color:inherit;background:white}
button:hover,label:has(:checked){background:#dbf2f1;color:#123e48}.pictures,.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.zoom{text-align:left;padding:10px;color:#386077;font-size:14px;cursor:zoom-in}.zoom img{width:100%;display:block}
.facts{padding:12px 14px;background:#e6f0f4;margin:12px 0}fieldset{border:1px solid #ccdbe1;background:white;border-radius:6px;min-width:0}
legend{font-weight:650}fieldset p{font-size:15px}label{cursor:pointer;display:inline-block;padding:5px;border-radius:4px}
input{accent-color:#006b68;margin-right:5px}.notes{display:block}textarea{display:block;resize:vertical;width:100%;height:70px;padding:8px;border:1px solid #afc2cb;border-radius:4px}
footer{display:flex;gap:10px;align-items:center;flex-wrap:wrap;border-top:1px solid #bdd1da;padding:20px 0}
output{flex:1 0 200px}#submit{background:#075f5a;color:white}#submit:disabled{background:#658581;cursor:not-allowed}
dialog{max-width:98vw;width:98vw;max-height:96vh;padding:10px;border:none}dialog::backdrop{background:#102432b8}
dialog div{overflow:auto;max-height:80vh;margin-top:8px}dialog img{display:block}dialog img.fit{width:100%}
@media(max-width:960px){.pictures,.grid{grid-template-columns:1fr}h1{font-size:25px}label{font-size:15px}}
</style></head><body><main>
<header><small>图面评阅　/　__MODE__</small><h1>科研双栏图 · 匿名评阅</h1>
<p>每题比较两张图，图号仅对本题有效。请独立判断四项表现。两图均好或均差可选“相当”，证据不足请选择“无法判断”。</p>
<p>核对值来自本次数据计算。仅评价图中可见的表达，不推断原始数据真实性、实验方法适用性或文件可编辑性。离开前请保存草稿或导出评阅记录。</p></header>
<form autocomplete="off">__SECTIONS__</form>
<footer><output aria-live="polite"></output>
<button id="save">保存草稿</button><button id="resume">继续草稿</button><input hidden type="file" accept=".json" id="file">
<button id="submit" disabled>导出评阅记录</button></footer>
<dialog><button id="close">关闭</button> <button id="fit">适应窗口</button><div><img alt="原图"></div></dialog>
</main><script>
const poll = "__POLL__", version = "__VERSION__", count = __COUNT__;
const criteria = __CRITERIA__, choices = __CHOICES__;
const get = id => document.getElementById(id);
const form = document.querySelector("form"), statusBox = document.querySelector("output");
const modal = document.querySelector("dialog"), picture = modal.querySelector("img");
document.querySelectorAll(".zoom").forEach(btn => btn.onclick = () => {
  const img = btn.querySelector("img");
  picture.src = img.src; picture.alt = img.alt; picture.className = "";
  get("fit").textContent = "适应窗口";
  modal.showModal(); picture.parentElement.scrollTo(0, 0);
});
get("close").onclick = () => modal.close();
get("fit").onclick = () => get("fit").textContent = picture.classList.toggle("fit") ? "原始大小" : "适应窗口";
function update() {
  const n = form.querySelectorAll("input:checked").length, total = criteria.length * count;
  statusBox.textContent = "已评 " + n + " / " + total + " 项";
  get("submit").disabled = n !== total;
}
form.oninput = update; form.onsubmit = e => e.preventDefault(); update();
function download(final) {
  const answers = Object.fromEntries(new FormData(form));
  const data = JSON.stringify({version, poll, final, answers}, null, 2);
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([data], {type:"application/json"}));
  link.download = (final ? "review-" : "draft-") + poll + ".json";
  document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 3000);
  statusBox.textContent = final ? "请将评阅记录 JSON 交回组织者" : "请保留草稿与本页文件";
}
get("save").onclick = () => download(false);
get("submit").onclick = () => download(true);
get("resume").onclick = () => get("file").click();
get("file").onchange = async event => {
  const f = event.target.files[0]; if (!f) return;
  try {
    if (f.size > 64000) throw Error();
    const record = JSON.parse(await f.text());
    if (record.poll !== poll || record.version !== version || record.final !== false) throw Error();
    const entries = Object.entries(record.answers);
    for (const [name, value] of entries) {
      const el = form.elements.namedItem(name);
      if (!el || typeof value !== "string" || (name.endsWith("-notes") ? value.length > 1000 : !choices.includes(value))) throw Error();
    }
    form.reset();
    entries.forEach(([name, value]) => form.elements.namedItem(name).value = value);
    update();
  } catch { statusBox.textContent = "无法读取，请选择本页保存的草稿"; }
  event.target.value = "";
};
</script></body></html>"""


def create(run, dest, reviewers=1):
    require(1 <= reviewers <= 30, "每批可生成 1 至 30 份独立问卷")
    raw = (run / "summary.json").read_bytes()
    summary = json.loads(raw)
    cases = summary["cases"]
    require(cases and set(cases).issubset(CASES), "没有可评阅的受支持任务")
    mode = {"synthetic": "模拟数据", "user": "自备数据"}[summary["mode"]]
    images, evidence = {}, {}
    for case, row in cases.items():
        require(
            row["ok"] is True and row["layout"]["status"] == "pass",
            f"自动验收未通过，无法评阅 {case}",
        )
        images[case] = image_pair(run / case, row)
        evidence[case] = facts(case, row["metrics"])
    dest.mkdir(parents=True, exist_ok=False)
    (dest / "private").mkdir()
    (dest / "send").mkdir()
    rng = random.SystemRandom()
    key = dict(version=SCHEMA, mode=mode, summary_sha256=sha256(raw).hexdigest(), polls={})
    schedules = {}
    for case in cases:
        # Balance left/right placement within each task across the batch.
        sides = ["AB", "BA"] * (reviewers // 2)
        if reviewers % 2:
            sides.append(rng.choice(["AB", "BA"]))
        rng.shuffle(sides)
        schedules[case] = sides
    for n in range(reviewers):
        poll = uuid4().hex
        sequence = list(cases)
        rng.shuffle(sequence)
        mapping = [(case, schedules[case][n]) for case in sequence]
        key["polls"][poll] = mapping
        sections = "\n".join(
            section(i, case, order, images[case], evidence[case])
            for i, (case, order) in enumerate(mapping)
        )
        html = (
            PAGE.replace("__POLL__", poll)
            .replace("__VERSION__", SCHEMA)
            .replace("__COUNT__", str(len(sequence)))
            .replace("__MODE__", mode)
            .replace("__CRITERIA__", json.dumps(list(RUBRIC)))
            .replace("__CHOICES__", json.dumps(list(CHOICES)))
            .replace("__SECTIONS__", sections)
        )
        (dest / "send" / f"review-{n+1:02d}.html").write_text(html, encoding="utf8")
    save(dest / "private/key.json", key)


def reveal(key_path, records):
    key = load(key_path)
    require(key["version"] == SCHEMA and key["polls"] and records, "需要有效的本批密钥和评阅记录")
    seen = set()
    results, notes = {}, []
    for path in records:
        require(path.stat().st_size <= 64000, "评阅文件超出大小限制")
        record = load(path)
        require(record["version"] == SCHEMA and record["final"] is True, "草稿不能计入评阅结果")
        poll = record["poll"]
        require(poll in key["polls"], "该记录不属于本批评阅")
        require(poll not in seen, "同一份问卷不能重复计入")
        seen.add(poll)
        mapping = key["polls"][poll]
        answers = record["answers"]
        expected = {f"{i}-{item}" for i in range(len(mapping)) for item in (*RUBRIC, "notes")}
        require(isinstance(answers, dict) and set(answers) == expected, "答卷字段缺失或多余")
        for i, (case, order) in enumerate(mapping):
            require(case in CASES and order in ("AB", "BA"), "评阅密钥格式不符")
            comment = answers[f"{i}-notes"]
            require(isinstance(comment, str) and len(comment) <= 1000, "备注格式不符")
            if comment.strip():
                notes.append({"case": case, "图1": order[0], "图2": order[1], "备注": comment})
            for criterion, (title, _) in RUBRIC.items():
                choice = answers[f"{i}-{criterion}"]
                require(choice in CHOICES, "答卷包含无效选项")
                winner = {"first": order[0], "second": order[1]}.get(choice, choice)
                votes = results.setdefault(case, {}).setdefault(title, dict(A=0, B=0, tie=0, na=0))
                votes[winner] += 1
    return dict(
        version=SCHEMA,
        mode=key["mode"],
        summary_sha256=key["summary_sha256"],
        received=len(seen),
        invited=len(key["polls"]),
        groups={"A": "Matplotlib 对照", "B": "插件", "tie": "相当", "na": "无法判断"},
        votes=results,
        notes=notes,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("create", help="从本地通过验收的比较目录生成盲评")
    start.add_argument("run", type=Path)
    start.add_argument("--output", type=Path, help="新目录，默认本次比较目录下的 blind-review")
    start.add_argument("--reviewers", type=int, default=1)
    finish = commands.add_parser("reveal", help="核对已导出的正式答卷并按题目揭盲")
    finish.add_argument("key", type=Path)
    finish.add_argument("records", type=Path, nargs="+")
    finish.add_argument("--output", type=Path, help="可选的汇总 JSON 文件，不覆盖已有文件")
    args = parser.parse_args()
    try:
        if args.command == "create":
            dest = args.output or args.run / "blind-review"
            create(args.run, dest, args.reviewers)
            print(
                f"问卷保存在 {dest / 'send'}，每人只提供其中一份 HTML。private 目录仅供本地揭盲。"
            )
        else:
            report = reveal(args.key, args.records)
            if args.output:
                save(args.output, report)
            print(json.dumps(report, ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, TypeError, IndexError, AttributeError) as exc:
        parser.error(f"评阅数据无效或文件不可用。{exc}")


if __name__ == "__main__":
    main()
