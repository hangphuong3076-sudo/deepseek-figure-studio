# MS 图表与组成计算的依据

核对日期：2026-12-02。本页只支撑新增显示与按运行求和规则；寻峰、谱库、HRMS 和同位素算法沿用对应模块的参考文档，不另设算法常数。

1. IUPAC Gold Book，intensity (relative to base peak), in mass spectrometry，I03073；https://www.old.goldbook.iupac.org/html/I/I03073.html 。摘录：“the height of the base peak being taken as 100”。支持杆谱基峰归一为 100。新版 `/terms/view/I03073/plain` 访问失败；旧版官方域页面可经检索核对。
2. IUPAC Gold Book，base peak，B00608；https://goldbook.iupac.org/terms/view/B00608/plain 。摘录：“the separated ion beam which has the greatest intensity”。基峰取最大强度；正向/负向参考谱分开归一只是镜像显示约定，不是新物理强度尺度。
3. Agilent OpenLab CDS 2.8，Glossary，Area percent；https://openlab.help.agilent.com/2.8/en/mergedProjects/Glossary/Glossary.htm 。摘录：“a percentage of the total area of all peaks in the run”。支持每运行独立分母，按类别求和只是加法；不按多运行峰池重新归一。
4. Agilent，Response type and response factor；https://openlab.help.agilent.com/en/mergedProjects/DataAnalysis/36028800423844747.htm 。摘录：“The response factor (RF) is a measure of the extent to which the signal changes”。结合 Glossary 的 calibration 定义，未用化合物响应校准的面积百分比不能作为质量分数/浓度。
5. Agilent，Normalization；https://openlab.help.agilent.com/en/mergedProjects/DataAnalysis/DARef_Normalization.htm 。摘录：“Excluding selected peaks from a normalization analysis will change the reported results”。因此未归类、其他/外源不静默剔除；这是分母完整性规则，不是污染物鉴定。

经验默认值（无外部科学标准来源）：TIC 偏移 0.35×所有输入最大强度、最强标签数 6、显示标签上限 20、百分比合计告警容差 1 个百分点、空类别标签“未归类”、默认 basis=area_pct_computed，以及字号/间距/页边距。均在代码、工作流文档和 summary 中标为经验默认值；图形选择不改变原始数据或分析分数。百分比合计接近 100 不代表积分完整或定量准确。

大类别图重复配色的向白色混合 40% / 向黑色混合 25% 是经验显示约定，仅帮助区分类别，不表达丰度或类别关系。
