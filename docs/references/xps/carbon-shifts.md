# C 1s 含氧组分相对脂肪族 C–C/C–H 的位移核对

核对日期：2026-12-01。这里的 reference 是脂肪族 C–C/C–H，不是石墨 sp²。
绝对峰位、相对位移、荷电基准误差是不同量；不能把荷电误差直接当作关系容差。
以下完整列出本次已读来源的分歧，不判定哪一来源更正确；没有声称覆盖所有已发表数据。

## 已访问的直接相对位移原文

<a id="biesinger-carbon-shifts"></a>
### Biesinger：Using Adventitious Carbon for Charge Correcting

[原网页](https://www.xpsfitting.com/2008/10/using-adventitious-carbon-for-charge.html)，参考库 id：`biesinger_carbon_shifts`。
该页将外来碳主峰归为 alkyl C–C/C–H，采用 **284.8 eV**；另说明聚合物常采用 **285.0 eV**，便于与 Beamson & Briggs 比较。

| 组分 | 直接相对位移 / eV | 对应原文短摘录 |
|---|---|---|
| C–O（C–OH、C–O–C） | +1.5 | “constrained to be 1.5 eV above the main peak” |
| C=O | 约 +3 | “C=O at approximately 3 eV” |
| O–C=O | +3.8 至 +4.3 | “O-C=O at 3.8 to 4.3 eV” |

该网页不是 Moulder/NIST 绝对范围的中点计算。网页的等宽做法针对外来碳拟合，不能由此断言所有碳材料或 C–O/C–N 混合组分都等宽。

<a id="grey2024-carbon-shifts"></a>
### Grey、Nie、Biesinger，Applied Surface Science 653 (2024) 159319

[DOI](https://doi.org/10.1016/j.apsusc.2024.159319)；[开放原文，第 4 页 Table 4](https://www.surfacesciencewestern.com/wp-content/uploads/Applied-Surface-Science_2024_Grey.pdf#page=4)，参考库 id：`grey2024_carbon_shifts`。
表中 A 是 C–C/C–H，位置 **284.8 eV**，正文 §2.2 同样说明此基准；模型针对外来碳并包括 beta 位移峰。

| 组分 | Starting Position | Common Range（直接相对位移） | 原文范围端点短摘录 |
|---|---|---|---|
| C–O | A+1.5 | A+1.3 至 A+1.7 eV | “A + 1.3” … “A + 1.7” |
| C=O | A+3 | A+2.8 至 A+3.0 eV | “A + 2.8” … “A + 3.0” |
| O–C=O | A+4 | A+3.8 至 A+4.3 eV | “A + 3.8” … “A + 4.3” |

Table 5（第 5 页）的平均外来碳谱位置分别为 A+1.5、A+3、A+4.15；O–C=O 的短摘录为 “A + 4.15”，与 Table 4 的起始值 A+4 不同，但落在其范围内。
Table 4 对含氧峰使用 A*1 等宽；O–C=O 的脚注说明峰形明确时可取消等宽，故等宽不是普适的文献定值。

<a id="morgan2024-carbon-shifts"></a>
### Morgan：第二个多用户实验室的独立模型

[DOI](https://doi.org/10.1002/sia.7360)；[开放原文，第 3 页 Table 1](https://orca.cardiff.ac.uk/id/eprint/172365/1/sia.7360.pdf#page=3)，参考库 id：`morgan2024_carbon_shifts`。
开放稿标注 online 2024；正式卷期为 Surface and Interface Analysis 57 (2025) 28。表中两模型的 A 均为 **284.8 eV**。

| 组分 | 表中 Biesinger model | 表中 This work | This work 原文短摘录 |
|---|---|---|---|
| C–O / C–OH | A+1.3 至 1.7 | A+1.2 至 1.7 | “A+1.2 to 1.7” |
| C=O | A+2.8 至 3.0 | A+3.0 至 3.5 | “A+3.0 to 3.5” |
| O–C=O | A+3.8 至 4.3 | A+3.8 至 4.3 | “A+3.8 to 4.3” |

这些是直接给出的相对范围；C=O 分歧最明显。该研究排除了石墨材料、聚合物及有机物数据集（§2），因此不能把它当作这些材料的普适标准。

## Thermo Fisher：绝对峰位，不能伪装成直接位移

[Carbon 元素原页](https://www.thermofisher.com/us/en/home/materials-science/learning-center/periodic-table/non-metal/carbon.html)。
外来碳表的基准原文：“Charge referenced to adventitious C1s, C-C peak at 284.8eV.”

| 小节 / 化学态 | 绝对值 / eV（原文短摘录） | 本文作差所得相对值 / eV | 基准 |
|---|---|---|---|
| 外来碳 C–O–C | “C-O-C” “~286 eV” | 约 286−284.8 = +1.2 | 明示 284.8 |
| 外来碳 O–C=O | “O-C=O” “~288.5 eV” | 约 288.5−284.8 = +3.7 | 明示 284.8 |
| 聚合物 C–O | “C-O” “~286 eV” | 约 +1.2 | 同表 C–C=284.8；该小节未重复荷电说明 |
| 聚合物 C=O | “C=O” “288-290 eV” | +3.2 至 +5.2 | 同表 C–C=284.8；同上 |

最后两行是聚合物，不能与外来碳模型视作同一材料；本页没有给外来碳 C=O 的独立数值。
上述作差全部是**本文推算**，不是原文直接给出的化学位移，不用于把 relation 标记为 literature。
Thermo 的外来碳 O–C=O 约 +3.7，低于 Biesinger/Grey/Morgan 的 +3.8 下限；其 C–O–C 约 +1.2 与 Biesinger 的 +1.5 也不同，均保留记录。

## NIST、Beamson & Briggs 与未访问部分

- [NIST SRD 20](https://srdata.nist.gov/xps/) 首页可访问，原文短摘录：“There was a problem with the connection!”；本次未取得可追溯的具体碳化合物条目及其荷电基准，不能用数据库名给某条相对位移背书。现有模板的 Moulder/NIST 绝对区间按任务要求原样保留，本次并未重新验证这些区间。
- [Beamson & Briggs 书籍页面](https://www.wiley.com/en-us/High+Resolution+XPS+of+Organic+Polymers%3A+The+Scienta+ESCA300+Database-p-9780471935926)：403，**未能访问原文**。285.0 eV 的说明来自已读 Biesinger 网页，不是本次直接查阅该书所得；不引用记忆中的书籍位移。
- [Biesinger 2022 开放 PDF 地址](https://www.surfacesciencewestern.com/wp-content/uploads/ass22_biesinger.pdf) 多次读取超时，网页链接的 Google Drive 也只返回加载/登录页：**未能访问原文**。本文不把 Morgan 对其模型的转列表述冒充直接阅读 2022 论文。
- [Biesinger 有机碳汇编页](https://www.xpsfitting.com/2025/03/carbon-1s-for-organic-compounds.html) 直达请求受访问限制；[carbon 标签页](https://www.xpsfitting.com/search/label/carbon) 可读的说明称原书按 285.0、转载表改为 284.8。本次没有取得该图表数值，故不从其图片或书籍记忆补数。

## 模板编码与适用限制

所有组分 `center_eV`、`fwhm_eV` 及其原有来源不变。有出处的绝对范围优先；相对规则落在范围外时，由引擎限制并在界面显示 `relation_conflicts`。

纯 C–O、C=O、O–C=O 的 center relation 使用上述**直接相对位移**范围并集，`origin=literature`、`default_on=true`：

| 组分 | 直接范围并集 / eV | value ± tolerance / eV |
|---|---|---|
| C–O | 1.2–1.7 | 1.45 ± 0.25 |
| C=O | 2.8–3.5 | 3.15 ± 0.35 |
| O–C=O | 3.8–4.3 | 4.05 ± 0.25 |

中点±半宽只是当前约束表达式对文献范围的编码，**不是新的实测中心、统计误差或来源推荐的名义峰位**。
不在原文直接给出位移的 Thermo 作差值不混入此并集；它们的分歧仍在上表可见。
这些默认规则仅为模板初始化建议，引用的原始模型是外来碳；有本征碳、复杂化学环境或不同荷电基准时应由用户核对，不能据此确认归属。

`xps-c1s-carbon-metal` 的 **C–O / C–N** 合并项没有覆盖 C–N 的直接证据，保留旧值 1.5±0.3，`origin=empirical`、`default_on=false`。
其绝对范围中点 286.4−284.8 实际为 1.6 eV，与旧版 1.5 的近似并不精确一致；note 明写这一差异，不声称旧值是精确作差结果。
两份含 relations 的 C 1s 模板的全部 FWHM 等宽关系保持比值 1，作为迁移到碳材料/混合归属的经验稳定化选择，默认关闭；不把外来碳论文里的等宽假设升级为普适定值。
