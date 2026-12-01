import sqlite3, json, io
# 用法：python scripts/gen_xps_element_lines.py <xraydb 4.6.2 包内 xraydb.sqlite 路径>
import sys
c = sqlite3.connect(sys.argv[1])
Z = {r[1]: r[0] for r in c.execute("select atomic_number, element from elements")}
SYM = {v: k for k, v in Z.items()}
SKIP = {"H", "He", "Ne", "Ar", "Kr", "Xe", "Rn", "Tc", "Pm", "Po", "At", "Fr", "Ra", "Ac", "Pa"}
NONMETAL = {"B", "C", "N", "O", "F", "P", "S", "Cl", "Se", "Br", "I"}
METALLOID = {"Si", "Ge", "As", "Sb", "Te"}
LBL = {"K": "1s", "L1": "2s", "L2": "2p1/2", "L3": "2p3/2", "M1": "3s", "M2": "3p1/2", "M3": "3p3/2",
       "M4": "3d3/2", "M5": "3d5/2", "N1": "4s", "N2": "4p1/2", "N3": "4p3/2", "N4": "4d3/2", "N5": "4d5/2",
       "N6": "4f5/2", "N7": "4f7/2"}
PAIRS = {"L3": "L2", "M3": "M2", "M5": "M4", "N3": "N2", "N5": "N4", "N7": "N6"}
OVERRIDE = {("C", "K"): 284.8, ("N", "K"): 400.0, ("O", "K"): 531.0, ("F", "K"): 685.0}
MAXBE = 1400.0

def main_level(z, sym):
    if z <= 12: return "K"
    if z <= 32: return "L3"
    if z <= 61: return "M5"
    if z <= 71: return "N5"
    return "N7"
SECONDARY = {"K": ["L1"], "L3": ["L1"], "M5": ["M3"], "N5": ["N3"], "N7": ["N5"]}

out = {}
for z in range(3, 93):
    sym = SYM.get(z)
    if not sym or sym in SKIP: continue
    lv = {r[0]: r[1] for r in c.execute("select iupac_symbol, absorption_edge from xray_levels where element=?", (sym,))}
    for (s, k), v in OVERRIDE.items():
        if s == sym: lv[k] = v
    m = main_level(z, sym)
    if m not in lv or lv[m] > MAXBE: continue
    lines = []
    def add(level, role):
        be = lv.get(level)
        if be is None or be > MAXBE or be < 10: return
        lab = LBL[level]
        lines.append({"line": lab, "be_eV": be, "role": role})
    if m in PAIRS and PAIRS[m] in lv and lv[PAIRS[m]] - lv[m] < 1.0:
        lines.append({"line": LBL[m][:2], "be_eV": lv[m], "role": "main"})
    else:
        add(m, "main")
        if m in PAIRS and lv.get(PAIRS[m], 9e9) - lv[m] >= 2.0: add(PAIRS[m], "partner")
    for s in (SECONDARY[m] if z > 10 else []):
        if s in PAIRS and PAIRS[s] in lv and lv[PAIRS[s]] - lv[s] < 1.0:
            if 10 <= lv[s] <= MAXBE: lines.append({"line": LBL[s][:2], "be_eV": lv[s], "role": "secondary"})
        else:
            add(s, "secondary")
    if sym == "Mg": add("L3", "secondary")
    cat = "nonmetal" if sym in NONMETAL else "metalloid" if sym in METALLOID else "metal"
    if not any(l["role"] == "main" for l in lines): continue
    out[sym] = {"z": z, "category": cat, "lines": lines}
doc = {
  "schema": "xps-element-lines/1",
  "excitation": "Al Kα 1486.6 eV；只收录结合能 10–1400 eV 的谱线",
  "source": "芯能级结合能取自 X-ray Data Booklet 表 1-1（G. P. Williams，LBNL，元素态、相对费米能级），经 xraydb 4.6.2（MIT 许可）的 xray_levels 表读取。https://xdb.lbl.gov/Section1/Table_1-1.pdf",
  "overrides": "N 1s、O 1s、F 1s 在原表中为气相值（409.9/543.1/696.7 eV），改为常见固体值 400.0/531.0/685.0 eV；C 1s 改为外来碳 284.8 eV（与荷电校正基准一致）。依据：Thermo Fisher XPS 元素参考页。",
  "notes": "主谱线按常规选取：Z≤12 用 1s，Z 13–32 用 2p3/2，Z 33–61 用 3d5/2，Z 62–71 用 4d，Z≥72 用 4f7/2。partner 为自旋轨道双峰的另一支（间距 <2 eV 时不单列，<1 eV 时合并）；secondary 为同元素另一条较强谱线，用于交叉确认。化合物相对元素态的化学位移通常为 −3 至 +6 eV。",
  "auger_al_ka": [
    {"label": "O KLL", "be_eV": [970, 985]}, {"label": "C KLL", "be_eV": [1210, 1230]},
    {"label": "N KLL", "be_eV": [1100, 1115]}, {"label": "F KLL", "be_eV": [825, 840]},
    {"label": "Na KLL", "be_eV": [490, 500]}],
  "auger_note": "俄歇峰位置按动能约 O 510、C 263–272、N 379、F 656、Na 990 eV 换算为 Al Kα 下的表观结合能，只用于提示“可能是俄歇峰”，不参与元素判定。",
  "nondiagnostic_bands": [{"label": "O 2s / 价带区", "be_eV": [0, 30]}],
  "nondiagnostic_note": "0–30 eV 内的峰（O 2s、价带）不作为元素主线证据，例如 Ta/Hf 4f 需由 4d 等其他谱线支持。",
  "elements": out}
p = str(__import__("pathlib").Path(__file__).resolve().parents[1] / "presets" / "xps_element_lines.json")
json.dump(doc, io.open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
