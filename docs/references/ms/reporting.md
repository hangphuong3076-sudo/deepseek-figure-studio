# GC–MS 化合物报告规则的依据与边界

核查日期：2026-12-02。以下是打开原文后摘录的作者用法，**不是统一标准，也不是产品默认阈值**。不同仪器、搜索算法、背景扣除、样品和谱库会影响分数；SI/quality/Match 不能当作鉴定概率，线性尺度换算也不意味着不同算法可互换。Top 50 与 SI≥75 只能作为用户明确选择的报告规则，不能悄悄作为“鉴定标准”。面积百分比不等于质量分数或浓度。

## 真实论文的不同阈值

1. Amadei 等，2024，*Hydrothermal Liquefaction of Organic Waste Model Compounds: The Effect of the Heating Rate on Biocrude Yield and Quality from Mixtures of Cellulose–Albumin–Sunflower Oil*，ACS Omega 9, 41194–41207，§3.3：
   > with a quality higher than 40%

   [PMC 原文](https://pmc.ncbi.nlm.nih.gov/articles/PMC11465250/)、[DOI](https://doi.org/10.1021/acsomega.4c01510)、[Europe PMC 原始全文 XML](https://www.ebi.ac.uk/europepmc/webservices/rest/PMC11465250/fullTextXML)。PMC 网页本次触发验证码；实际打开并解析 Europe PMC 的全文 XML，核对了该措辞。原段同时要求考虑具体碎裂路径，讨论范围限于能经 GC 洗脱的生物原油组分，不能理解为单凭 40% 即可靠鉴定。

2. *Hydrothermal Liquefaction of Sugarcane Bagasse and Straw: Effect of Operational Conditions on Product Fractionation and Bio-Oil Composition*，Energies 2024, 17, 5439，§2.5.2（GCMSsolution 4.20 / NIST5、NIST5s、NIST21）：
   > Assignments with a similarity higher than 75% were considered for correspondence.

   [出版社原文](https://www.mdpi.com/1996-1073/17/21/5439)。这是严格大于 75% 的作者用法；本产品契约 `min_similarity:75` 明确采用 **≥75**，并在图注写出比较关系，不声称逐字复现该文。

3. Upneja 等，2016，*Sustainable waste mitigation: biotemplated nanostructured ZnO for photocatalytic water treatment via extraction of biofuels from hydrothermal carbonization of banana stalk*，RSC Advances 6, 92813–92823，§2.1、PDF 第 3 页：
   > Peaks are only reported if their NIST-library identification similarity was greater than 90%.

   [作者机构全文 PDF](https://sites.bu.edu/eme2/files/2016/11/Upneja-et-al-2016.pdf)、[DOI](https://doi.org/10.1039/C6RA21663C)。同段采用面积最大的 25 峰，且作者把结果限定为定性比较；并非通用 top-50 规定。

4. Calcan 等，*Valorization of Vine Prunings by Slow Pyrolysis in a Fixed-Bed Reactor*，Processes 2022, 10, 37，§2.5：
   > with a match criteria of at least 600.

   [出版社原文](https://www.mdpi.com/2227-9717/10/1/37)。该句描述 NIST MS Search 2.3 的匹配分数；不能把 600 直接读成 600% 或未经说明改写成 SI≥60。

这些用法足以说明不存在可不加条件套用的统一 SI 门槛；产品不设默认 `min_similarity` 或 `top_n_by_area`。任务线索中的 DOE BETO 2021 / OSTI“SI 61–97”表本次未定位到可核验原表，因此不将该范围作为已经证实的依据。

## GCMSsolution 的真实字段与可导入边界

- Shimadzu，*Linear Retention Index Function (LRI) in GCMSsolution 2.4*，SCA_280_066，图 6–8 的检索列表表头含 **Hit#、Similarity、Compound Name、Mol Wt、Formula、Library**，正文用词：
  > Two lists of matches with decreasing similarity indices SI are shown.

  [厂家原链接](https://www.shimadzu.com/an/sites/shimadzu.com.an/files/pim/pim_document_file/applications/application_note/12093/appl_gcms_ret-index_07c_066_en.pdf)、[同一厂家文档的镜像](https://labrulez.com/pdf/appl_gcms_ret_index_07c_066_en_3974500a1f/appl_gcms_ret-index_07c_066_en.pdf)。本次厂家链接重定向为页面，镜像搜索索引可读；下方另有直接打开的真实导出报告依据，不把镜像视为 ASCII 格式规范。
- RSC 原始补充材料（d3re00674c），PDF 第 4 页（文件内页码 1/6），GCMSsolution `Similarity Search Result` 导出含：
  > Hit#:1
  > SI:70
  > Formula:C8 H12 O
  > CAS:10054-74-7
  > CompName:2,5-Cyclooctadien-1-ol

  [出版社原始报告 PDF](https://www.rsc.org/suppdata/d3/re/d3re00674c/d3re00674c1.pdf)。报告还显示 `R.Time`、`MolWeight` 和后续 Hit#:2 等。这支持 `SI`/`CompName`/`Hit#` 的字段语义；它不是任意版本的文本导出协议。

`SI`、`Similarity` 是上述材料中实际可核查的名称；`相似度`、`相似度(%)`、`Sim.`、`Match` 是按用户要求兼容的别名，**未声称每个拼写都由所有 GCMSsolution 版本原生导出**。导入普通 xlsx/xls/csv/txt 表：一行一积分峰；若含 `Hit #`/`Hit#`/`Hit` 排名列，只读数值 1 或 `Hit 1`/`Hit #1` 行，避免一个峰的多个谱库候选重复贡献面积。宽表 `Hit 1` 分组、多行 PDF 排版及分节 ASCII 尚无经过核验的布局，不猜测解析。

## 分数尺度的显式约定

`peak.similarity` 保留源数值（或 null），兼容字段 `si` 同值；**不默默归一化**。`run.similarity_column` 保留真实表头，缺失为 null；`run.similarity_scale` 为 `0-1`、`0-100`、`0-999` 或未知 null。

检测顺序：表头显式 `SI (0-1)`/`SI (0-100)`/`SI (0-999)` → 表头/单元格 `%` → 数值范围。最大值 >100 且 ≤999 推定 `0-999`；≤1 暂定 `0-1`；其余 ≤100 暂定 `0-100`。后两者可能是较大尺度下的低分，必须警告有歧义；全空分数保持尺度未知。负数、非有限数或超出已声明尺度的单元格置 null，原值保存在 extra 并警告。若厂商使用其他尺度，须先明确转换，不能按本约定强行解释。

报告规则 `similarity_scale` 指 **min_similarity 的单位**，缺省 `0-100`；每个 run 的输入尺度单独解析并在 `report_rule.resolved_similarity_scales` 回显。比较公式 `score / input_max ≥ min_similarity / threshold_max`，其中上限分别为 1、100、999；仅为数值尺度换算，不是匹配概率换算。歧义警告进入 warnings 和 figure_notes，用户核实后可设置 run.similarity_scale 并将 similarity_scale_ambiguous 设为 false。

处理顺序、百分比分母和缺失 SI 的阻断见 [组成契约](../../ms/figures.md#gcmscomposition合同-4)。qgd 中疑似分数未被独立导出验证，不能借用其数值为现有 xlsx 补 SI。
