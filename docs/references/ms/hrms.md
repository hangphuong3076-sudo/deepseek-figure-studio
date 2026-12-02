# HRMS 来源与经验规则登记

核验日期：2026-12-02。仅从规范与公开文档独立实现；没有移植 pyteomics 或 GPL/LGPL 代码。每个来源只摘录实际用到的短句/表值；其余为实现解释。

| 来源 | 核验的原文短摘录/表值 | 使用处 |
| --- | --- | --- |
| [NIST carbon isotope table](https://physics.nist.gov/cgi-bin/Compositions/stand_alone.pl?ele=C) | `12.0000000(00)`；`13.003 354 835 07(23)`；`0.0107(8)` | 相减后按任务要求舍入为 1.0033548 Da；可选碳模型使用 0.0107，天然丰度会随样本变化 |
| [NIST CODATA 2022 complete table](https://physics.nist.gov/cuu/Constants/Table/allascii.txt) | `proton mass in u 1.007 276 466 5789`；uncertainty `0.000 000 000 0083` | 默认载流粒子质量 1.0072764665789 u；不是中性氢原子质量 |
| [HUPO-PSI mzML 1.1.0 schema](https://raw.githubusercontent.com/HUPO-PSI/mzML/master/schema/schema_1.1/mzML1.1.0.xsd) | `Byte ordering is always little endian (Intel style).` | mzML binaryDataArray 解码；扫描、参数组与 precursor 结构 |
| [PSI-MS CV](https://raw.githubusercontent.com/HUPO-PSI/psi-ms-CV/master/psi-ms.obo) | `MS:1002312` — `MS-Numpress linear prediction compression` | Numpress 需明确拒绝；同时核对下表 accession |
| [SPC mzXML schema documentation](https://tools.proteomecenter.org/formats/mzXML/mzXML_xmlspy_docs.html) | `Byte order must be network.`；`m/z – intensity` | 峰数组顺序与端序；搜索索引曾返回官方页内容，但完整页直连 TLS 失败，3.2 schema 原链接也未成功打开，限制如下 |
| [Matrix Science MGF format](https://www.matrixscience.com/help/data_file_help.html) | `BEGIN IONS and END IONS` | 扫描边界、全局/局部 CHARGE、PEPMASS、RTINSECONDS；强度语义由产生峰表的软件决定 |
| [ProteoWizard filters](https://www.proteowizard.org/tools/filters.html) | `the peakPicking filter must be first in line` | msconvert 提示；供应商 centroiding 必须首先使用，峰提取参数需人确认 |
| [SciPy MAD official documentation](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.median_abs_deviation.html) | `approximately 0.67449` | 高斯一致 MAD 系数；一阶差分再除 √2 为独立噪声方差的直接推导 |
| [IUPAC resolution: peak width definition](https://goldbook.iupac.org/terms/view/12554) | `full width of the peak at half its maximum (FWHM) height` | 官方搜索摘要可核对这一定义；页面/纯文本直连403，未声称已读全文 |
| [Pyteomics LICENSE](https://raw.githubusercontent.com/levitsky/pyteomics/master/LICENSE)、[README](https://raw.githubusercontent.com/levitsky/pyteomics/master/README.rst)、[NOTICE](https://raw.githubusercontent.com/levitsky/pyteomics/master/NOTICE) | `Apache License`；`Version 2.0, January 2004` | 公开测试数据许可；仓库 README 标 Apache，LICENSE 与 NOTICE 原样附带，未复制其实现代码 |

PSI-MS accession 对照（中文说明为释义，实际读取 cvParam 的 accession）：

| accession | 解释 |
| --- | --- |
| MS:1000127 / 1000128 | 质心 / 轮廓谱 |
| MS:1000511 | MS 级别 |
| MS:1000130 / 1000129 | 正 / 负扫描 |
| MS:1000016 | 扫描起始时间 |
| MS:1000744 | 选定离子 m/z |
| MS:1000514 / 1000515 | m/z / 强度数组 |
| MS:1000521 / 1000523 | 32 / 64 位浮点 |
| MS:1000574 / 1000576 | zlib / 无压缩 |
| MS:1002312–1002314、1002746 等 | Numpress 或组合编码，不支持且明确报错 |
| UO:0000031 / 0000010 / 0000028 | min / s / ms，转换倍率为单位定义 |

无外部验证的**经验默认值**：模式判据的 16、0.8、0.5–1.5、0.5、0.25；基线20百分位；质心低强度半数噪声代理；snr_min=3；prominence 使用同一 S/N 门限；模板最大电荷6/60、最少峰2/电荷态3、缺峰上限1、5/10 ppm 与0.001/0.01 Da；固定箱宽0.001 Th；强度归一到100；首谱/TIC 约10000预览点；默认使用峰高、扫描求和、线性校准。均在代码/用户文档/summary 中标明经验性质。

局部抛物线、交点线性插值、梯形积分、多项式最小二乘为本实现选择，无声称特定仪器验证；相关公式在 docs/ms/hrms.md 完整写明。连续电荷阶梯与带容差的间距搜索为本实现的候选筛选规则；不据此声称结构鉴定或已知错误发现率。

可选 averagine 分支仅为碳主导 Poisson **经验近似**；0.04444 carbon/Da 未核验为 Senko 原文值，因此不把它作为 Senko 引用。不是完整元素 averagine，不宜在产品界面隐藏“近似”二字。完整元素模型由后续 chem.isotope_pattern 提供。

未核验/未使用：HUPO-PSI examples 仓库未取得明确数据再分发许可，因此没有把其 example 原文件加入仓库；PRIDE/MassIVE/MetaboLights 未额外引入。mzXML 3.2 XSD 直连未成功；按 network/交错编码规范与合成3.2、公开2.0数组的命名空间适配验证，不宣称真实原生3.2文件全面兼容。IUPAC 全文受403限制，定义仅核对官方搜索摘要。没有真实厂商 RAW/.d/.wiff 转换运行验证。
