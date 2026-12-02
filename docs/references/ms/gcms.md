# GC-MS 来源、定义与经验参数

核查日期：2026-12-02。仅根据公开文档和数据独立实现；未复制 GPL/LGPL 代码、未内置商业谱库。以下摘录只保留所用公式、字段或短句，参数选值另标经验默认值。

## 格式

1. [ChemStation .ms 公开二进制格式说明](https://rainbow-api.readthedocs.io/en/latest/agilent/ms.html)，已打开全文，仅阅读格式文档而非该项目实现代码。所用表项：`0x10A` 为大端 short 的头长度（short 单位），`0x142` 为 GC-MS 小端 short 的扫描数；段头 18 bytes，尾 10 bytes，点为两个大端 unsigned short。文档公式摘录：`base * 8^power`；power 为最高 2 bits，base 为剩余 14 bits；m/z=原始 short/20。文档示例 `41737 → 8969×8² = 574016` 用作独立编码测试。段尾含 32 位大端 TIC，说明其可能不同于解码强度之和。现有代码的时间换算 ms/60000 与 yellow 样本递增时间一致；格式变体、SIM 采集语义与未知页脚不作通用支持声明。

2. [Unidata NetCDF 属性约定](https://docs.unidata.ucar.edu/netcdf-c/current/attribute_conventions.html)，已打开。所用原文短句： “the data are first scaled before the offset is added.” 应用变量自己的 scale_factor/add_offset；填充值在缩放前检查。缺少已确认单位时拒绝，而不把秒、分钟和质量单位混用。

3. [ASTM E2077 公共说明](https://store.astm.org/e2077-00r24.html) 与 [E1947 公共说明](https://store.astm.org/standards/e1947)，已打开公共范围说明。E2077 标题摘录：“Analytical Data Interchange Protocol for Mass Spectrometric Data”；E1947 标题摘录：“Analytical Data Interchange Protocol for Chromatographic Data”。只核实这两个协议的范围差别，未获得付费字段全文，**不声称逐条符合 ASTM 全规范**。扫描变量名、M/Z 单位和 polarity/experiment_type 的实际行为以既有 ANDI 文件头直接核实（见下文原始数据）；只支持所测试的 classic NetCDF 形态。

## 基线、峰形与噪声

4. [Eilers & Boelens, Baseline Correction with Asymmetric Least Squares Smoothing, 2005](https://prod-dcd-datasets-public-files-eu-west-1.s3.eu-west-1.amazonaws.com/dd7c1919-302c-4ba0-8f88-8aa61e86bb9d)，原文 PDF 已打开，§2 式 (2)、(3) 与权重定义。所用公式：`Σwᵢ(yᵢ−zᵢ)² + λΣ(Δ²zᵢ)²`，`(W+λDᵀD)z=Wy`，正残差权重 p，其他 1−p。短摘录：“Both have to be tuned to the data at hand.” 只依据数学方法独立用 SciPy sparse 实现，不移植示例代码。λ=10⁷、p=.001、10 次迭代仍作为本产品经验默认值；尤其 λ 不能从论文的范围选择自动变成适用于任意色谱的已验证设置。

5. [SciPy Savitzky–Golay 文档](https://docs.scipy.org/doc/scipy-1.14.0/reference/generated/scipy.signal.savgol_filter.html)，已打开。原文摘录：“polyorder must be less than window_length.” 使用 deriv=0、mode=interp；7 扫描、2 阶、奇数窗口约束是本产品明确选择的经验默认值，非仪器厂商推荐值。窗口不适合扫描数时要求用户改变，不静默缩小。

6. [USP 色谱协调文本，November 2021](https://www.usp.org/sites/default/files/usp/document/harmonization/gen-chapter/harmonization-november-2021-m99380.pdf)。网页浏览工具无法打开，但通过 Python 标准库 urllib 成功下载了官方 PDF（1,236,011 bytes；SHA-256 `a2c758b729153ccab41cdcea0afe16149e141ef65b06ea15397b8b685376bbc1`），以现有 pdftotext/pypdfium2 核查；仅用于阅读来源，不引入运行依赖。PDF 页 12：`Rs = 1.18(tR2−tR1)/(Wh1+Wh2)`，Wh 为半高宽；页 15：`As = W0.05/(2d)`。短摘录：“width of the peak at one-twentieth of the peak height”。d 是峰顶垂线至前沿在同一高度的时间距离。本实现使用这一 USP 对称/拖尾因子，未混用另一种 10% 高度后半宽/前半宽定义。缺少真实交点则返回 null；不以邻峰 prominence 的相对宽度代替绝对峰高宽度。

7. 噪声估计是 **经验统计定义**：一阶差分 MAD / (Φ⁻¹(.75)√2)。若原始相邻噪声为独立同方差高斯，差分标准差为 √2σ，标准正态绝对值中位数为 Φ⁻¹(.75)；该归一化由数学分布定义得到，代码用 scipy.stats.norm.ppf 而非隐藏常数。S/N=平滑并扣基线后的峰高/原始噪声σ；全曲线估计可能受密集峰、非白噪声或基线误差影响，建议用户指定无峰噪声区间。**这不是 USP 使用峰峰噪声的 S/N，不能互换阈值。** 固定种子已知 σ=.8 的合成测试按 ±.12 检查估计值，不能据此声称真实仪器噪声和方法检出限已验证。

峰检测的 5σ/10σ、.03 min 间距、1%/σ 边界、固定质量箱、背景窗口、对齐容差、图表上限，以及近峰按谷底分割规则均为 **经验默认值/工程约定**。无自动身份判定，无分离度合格线，无预装 EI 碎片强度参考。峰面积对原始信号减基线作梯形积分；高斯面积与 FWHM 的合成真值来自其数学积分和半高方程，不是外部物理常数。

## RI 与定量

8. [NIST Chemistry WebBook: Gas Chromatographic Retention Data](https://webbook.nist.gov/chemistry/gc-ri/)，已打开。所用公式摘录：等温 `I=100n+100[log(tx)−log(tn)]/[log(tn+1)−log(tn)]`；程序升温 `I=100n+100(tx−tn)/(tn+1−tn)`。NIST 指向 Kovats (1958) 和 van den Dool & Kratz (1963) 原论文。本模块要求相邻碳数烷烃；等温 tx、tn 均用实测 RT 减用户死时间后的调整 RT，程序升温线性差分中同一死时间会相消。未包围的峰返回 null。RI 比较需同柱相/温度模式，不能用于身份确认。

   [Shimadzu 原厂 GC-MS 保留指数说明](https://www.shimadzu.co.uk/service-support/technical-support/gas-chromatograph-mass-spectrometry/analysis-results/retention/retention.html)，已打开 Retention Time Parameters、Retention Index(Isothermal)、Linear Retention Index 三节，核查等温使用 adjusted RT、程序升温可用绝对 RT；短摘录：“Absolute retention times are sufficient for calculating the retention index.” 调整 RT 定义为目标 RT 减未保留化合物 RT，因此等温需要用户明确死时间。

9. [ICH Q2(R2), 2023-11-30 版本](https://database.ich.org/sites/default/files/ICH_Q2(R2)_Guideline_2023_1130.pdf)，已打开 PDF §3.2.2.1、§3.2.3.3、§3.2.3.5。所用公式：`DL=3.3σ/S`，`QL=10σ/S`。短摘录：“σ = the standard deviation of the response”。S 为校准斜率，允许通过空白响应、低浓度校准残差等估计 σ；本实现可以由用户明确传 response_sigma，否则用自由度校正残差标准差，结果警告仍需低浓度确认。本模块数学上允许 ≥3 点、≥2 不同浓度（工程最低要求），少于 ICH 建议的五个浓度水平时明确警告，不宣称完成药典/监管验证。R² 采用中心化定义，过原点模型仍使用该定义并说明可为负。

10. 内标响应因子采用明确定义 `RF=(A/C)/(Ais/Cis)`，从而 `C=(A/Ais)×Cis/RF`；这是响应比的代数定义，方向不靠惯例猜测。USP 上述 PDF 页 24 的 Internal Standard Method 核查了以分析物/内标峰面积比和标样量比构建校准函数的原则。area%=100A/ΣA 为纯归一化约定，不代表含量/选择性/法拉第效率。浓度单位由用户给出，不自动进行体积、摩尔质量、稀释或回收率换算。

## 已有公开文件与许可

| 文件 | 来源、许可与限制 | 实际核查 |
| --- | --- | --- |
| `andi_18254686_B_201.CDF`，11,848,272 bytes | [Zenodo 18254686](https://zenodo.org/records/18254686)，页面 Rights 已核实 CC-BY-4.0；Joaquim Jaumot，2026，DOI 10.5281/zenodo.18254686 | 主仓库 ignored fixture，未复制进工作树；4662 扫描、1423437 点；文件头 Seconds/M/Z、centroid、positive、scale=1。它实际上来自 LC×LC–ESI-MS 数据，且该文件 separation 字段为 No Chromatography，因此仅验证 ANDI 解码，**不是 GC-MS 化学方法验证样品**；读取器保留这项警告。 |
| `yellow.D/data.ms`，847,212 bytes | [rainbow 测试数据目录](https://github.com/evanyeyeye/rainbow/tree/main/tests/inputs/yellow.D)，主仓库已有 `SOURCES-thermal_gcms.md` 记录来自 LGPL-3.0 仓库，但样本独立授权不明确；本轮 GitHub 目录/许可链接未能直接打开 | 仅按任务明确要求读取已有 ignored 副本 `agilent_chemstation_d_rainbow_yellow_data.ms`；不下载、不重新分发、不提交样本、不复制实现代码。1307 扫描、197291 点，m/z 100.1–299.2；TIC 最大绝对差 30、最大相对差 .0003024346、中位相对差 .00001192179，127 扫描完全相同。相对差分母 max(存储 TIC,1)。 |

新 reader 的样本必须独立满足公开和许可清楚；Shimadzu ASCII/通用 RT+spectrum 文本本轮仅列 wanted，不声称已验证。测试生成的数据纯数学合成，无用户实验数据。

## 未能验证的来源

IUPAC Gold Book `R05360`（网页/plain/PDF）及 1993 色谱建议原文链接均被 403 或浏览工具访问失败；未将其列为已读原文，RI 主公式依据已读 NIST 页面。ASTM 字段全文付费未读。USP 网页工具失败已以上述官方 PDF 标准库下载核实；不是从搜索摘要记忆引用。SciPy latest 文档访问失败后使用已打开的 1.14.0 官方文档。部分 ChemStation 文档不解释的页脚/采集标志不作推断。

## 二期参考比较与提谱修正（2026-12-02）

11. [SciPy linear_sum_assignment](https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.linear_sum_assignment.html)，已直接打开。
    原文短摘：“Solve the linear sum assignment problem.” 本项目构造容差内 RT
    距离与未匹配虚拟列，虚拟代价大于全部合法距离之和，因而先最大匹配数、再最小
    总 |ΔRT|。容差 0.05 min、分位数报告及不拟合面积尺度属于工程定义，均为经验
    默认值，不是厂商一致性标准。IQR=q3−q1，分位数使用 NumPy 默认线性插值。

12. [Shimadzu LabSolutions CL 1.40 Data Acquisition & Processing Theory Guide,
    225-45843](https://www.shimadzu.com/an/ivd/O/225-45843.pdf)，官方 PDF 已直接打开，
    2022-06-06，页 2–6。短摘：“Area (uV∙sec), Height (uV)”。文档解释了按宽度/
    斜率寻找起止，以及重叠峰的垂直分割、基线分割和肩峰处理。**这是 LabSolutions
    CL 的资料，不是这批 GCMSsolution 方法文件的直接证据**；不能把其默认参数
    或电压强度单位移植到 MS TIC。本次分钟/秒关系由实际面积/峰高比较支持，具体
    GCMSsolution 积分边界、基线和处理设置未解码，60 倍关系仅为时间单位解释，
    不是对所有峰的拟合校正。保留用户导出面积，不替换、不归一化成质量含量。

13. 两个算法修正采用独立合成真值：两个窄高斯峰（中心相差 0.02 min，σ=0.003 min）
    已有独立局部极大值，固定 0.03 min 距离会误删一个，因此默认去掉该额外过滤，
    显著度门槛不变；显式用户间距仍有效。宽高斯峰的侧翼背景必须在完整检测峰外，
    否则近峰顶窗口会把分析物本身作为背景扣除。数值为测试构造与经验设置，不是
    在五份真实文件上拟合的阈值。仍不做共洗脱组分解卷积。

14. [NIST SP 811, chapter 5, units outside SI](https://www.nist.gov/pml/special-publication-811/nist-guide-si-chapter-5-units-outside-si)，
    用于时间单位换算：1 min=60 s；扫描求和与积分的关系另依实际采样间隔。
    本数据间隔 0.2 s，故未乘步长的扫描强度和约为 counts·min 面积的 300 倍；
    这与秒/分钟的 60 倍不是同一个量。

## Polish 2：可审计的查询准备与人工积分（2026-12-02）

15. auto 的 95%、0.25 Da、90%、0.8–1.2 Da、禁止每扫描箱碰撞/空扫描是本项目
    **经验规则**，没有外部标准背书。依据为质量网格几何：所有实数都距某整数≤0.5，
    所以该条件本身不能区分名义与精确质量；近整数、近单位间距且无碰撞的密集网格
    提供更强的采集表示证据。只检查本次前景/背景扫描，不能证明整份文件或仪器分辨率。
    独立合成测试将同一个整数离子按扫描偏移±0.15，证明 0.1 Da 会拆箱而 1 Da
    可保留离子总量；另外以箱内多个精确质心、非整数网格、稀疏谱验证保守回退。
    实际 QGD 数组是提供的只读证据，不使用 GCMSsolution 名称或匹配得分来选阈值。
    较早 brief 的“最大偏移≤0.2”并非所有点成立；二期 reader 报告已测到油相≤0.5、
    水相≤0.25，规则按比例判断并回显实测比例，不把这些例外抹去。

16. 净谱相对阈值 Icut=0.001×净谱基峰为**经验默认值**，不是引用的检出限或统计噪声。
    数学依据是现有加权范数使用 m/z³ I^0.6（来源见 chem.md 第9项）；很小的
    高质量正残差仍会影响分母，而且进入 Nq 与邻峰比项。统一的相对强度门槛对信号
    整体缩放不变，不依赖参考名称。弱诊断离子也可能被去掉，因此参数可设0，返回
    未过滤净谱、实际删除数量/强度，并做全481查询及20个随机镜像的敏感性检查。
    不能把视觉一致性解释为组分纯度或独立化学鉴定。负箱仍截零；先名义聚合、再
    背景差分/截零，避免对细网格分别截零后累加的正偏。这是明确的算法次序约定。

17. 人工 linear 基线为端点直线：z(t)=y(a)+(t−a)(y(b)−y(a))/(b−a)，
    y(a)/y(b) 为原始色谱在用户边界的线性插值，面积为 ∫a^b(raw−z)dt 的梯形和。
    这来自直线和分段线性积分的数学定义，无新增物理常数或厂商算法声明。
    ALS 仍使用第4项方法和既有经验设置，在完整运行拟合；none 的 z=0。
    最少3个实测点是峰形指标的工程最低要求，不是色谱采样充分性的标准。
    合成高斯已知面积 A=hσ√(2π)、FWHM=2σ√(2ln2)，叠加已知斜线基线分别
    检查 linear/ALS，零基线检查 none；另以两个高斯叠加验证窗口面积为总和并警告
    多峰，不宣称分离。USP 因子和分离度仍沿用第6项定义，缺交点不填造宽度。
