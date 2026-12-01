# K 2p / Ca 2p 模板取值记录

核对日期：2026-12-01。能量为结合能。FWHM 是经验初值范围，非下述来源报告的测量值。

K 2p 直接沿用 `xps-c1s-carbon-metal` 的 K⁺ 组分及来源：292.2–293.4 eV、分裂 2.8 eV、面积比 2:1。未加入新的 K 科学数值。可选 C 1s 尾部将库中碳酸盐（288.7–289.9）与 π–π*（290.3–291.8）合并为覆盖区间 288.7–291.8 eV；这是一种重叠模型，不能当成独立化学态。

Ca 的两个来源均已打开原文核对；web 阅读器访问 Biesinger 遭重定向，使用 Python urllib 成功读取同一原文页（47080 字符），不是仅靠搜索摘录。

| 来源 | 原文短摘录 | 取值与说明 |
| --- | --- | --- |
| [Thermo Fisher Calcium](https://www.thermofisher.com/ca/en/home/materials-science/learning-center/periodic-table/alkaline-earth-metal/calcium.html) | “CaCO₃ … 347.2 eV”; “Ca₃(PO₄)₂ … 347.4 eV”; “Ca2p peak has clearly-spaced spin-orbit components (Δcarbonate=3.5eV).” | 原文以外来碳 C 1s=284.8 eV 为基准；采用其 3.5 eV 分裂。 |
| [M. C. Biesinger, Calcium](https://www.xpsfitting.com/search/label/Calcium) | “splitting is 3.55 eV (for CaCO3)”; “Ca 2p3/2: 346.5-347.0 eV”; “Ca 2p3/2: 348.3 eV” | 后两项分别为 CaCO₃ 与 CaSO₄；模板 346.5–348.3 eV 是覆盖这两种标准样数值的范围，不宣称整个区间都是单个化学态的测量误差。 |

Biesinger 另列 CaPO₄ 347.3 eV；该页未明确给出统一荷电基准，不能消除它与 Thermo 数值的差异。分裂保留 Thermo 的 3.5 eV，不沿用上一轮未经核对的 3.55±0.1 eV。面积比 1/2 来自 p 轨道 j=1/2 与 j=3/2 的简并度之比 (2j+1)，共享 FWHM/eta 是当前模板的约束选择。两页都提示 Mg KLL 会与 Ca 2p 重叠，应结合 Ca 2s。
