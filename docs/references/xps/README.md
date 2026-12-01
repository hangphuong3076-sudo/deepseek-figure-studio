# XPS 参考数据检索记录

本目录保存 `presets/peak_references.json` v2.0 新增模板的原始检索记录（2026-12）。每条数值都附有来源链接或 DOI、不超过 25 词的原文摘录，以及该来源使用的荷电基准。

| 文件 | 内容 |
|---|---|
| `noble.json` | Pt 4f、Pd 3d、Ru 3d、Ru 3p、Ir 4f、Rh 3d、Au 4f、Ag 3d |
| `tm_sac.json` | Fe、Co、Ni、Cu、Mn、Zn 的 2p（含 Cu LMM、Mn 3s、Zn LMM），以及单原子 M–N–C 位点 |
| `carbide_oxide.json` | Mo 3d、W 4f、Ti 2p、V 2p、Ce 3d、Sn 3d、Bi 4f，以及含金属时的 C 1s（碳化物、碳酸盐、K 2p 重叠） |
| `hetero.json` | P 2p、B 1s、F 1s、Cl 2p、N 1s、O 1s、S 2p，以及 C 1s 中的杂原子组分 |

## 来源与可信程度

- **主要来源**：Thermo Fisher XPS 元素参考页、Biesinger 的 xpsfitting.com 及其论文（Appl. Surf. Sci. 2010/2011、SIA 2017），以及 NIST SRD 20 的化合物页面或 Biesinger 整理的 NIST 平均值。
- **补充来源**：已打开原文的同行评议论文（Freakley 2017、Halim 2016、Susi 2015 等），以及单原子催化剂的单篇论文。
- **仅有检索摘录的文献**：部分文献的原文被出版商网站拦截，摘录只能取自搜索结果页。这类记录都带有 `access_note` 或 `note` 字段，写入参考库时 evidence 标为 `extract`，界面显示「摘录待核对」。
- **表格图片转录**：Biesinger 页面上的部分数值是以图片形式给出的表格，由人工读取转录，记录中已注明。

## 已知分歧与缺口

各文件的 `open_questions` 字段列出了来源之间的分歧和尚未找到可靠出处的数值。主要有：
- PtO 结合能：Thermo 为 72.4 eV，NIST 平均值为 74.0 eV。
- Ag 氧化物相对 Ag 金属的化学位移，正负号在不同来源中不一致。
- ZnO：不同来源相差约 1 eV。
- Thermo 给出的 V₂O₃ 值与其他来源矛盾，未采用。
- B–N、B₂O₃，以及具体金属磷化物（如 Ni₂P、CoP）没有找到可靠出处。
- 单原子 M–Nx 位点只有单篇论文的报道值，且各文献使用的校准基准不一致。

这些记录只用于追溯参考库数值的来源。数据的使用范围和局限，见 `docs/xps-peak-suggestions.md`。
