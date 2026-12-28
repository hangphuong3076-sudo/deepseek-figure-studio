# DeepSeek Figure Studio：让科研图可修改、可追溯

**把数据、图形和修改记录放进同一个工作台，减少数据更新后重新排版的负担。** 项目面向需要反复修改论文图的研究生、科研人员和科研 Agent 开发者。v1.11.0 支持从原始表格和 TXT 光谱生成双图，保留逐点误差棒与数据出处。

## 下载与安装

从 [v1.11.0 发布页](https://github.com/hangphuong3076-sudo/deepseek-figure-studio/releases/tag/v1.11.0) 选择与你的工作环境匹配的附件。

| 使用环境 | 下载文件 | 开始使用 |
|---|---|---|
| DeepSeek Harness | `dsh-figure-studio-1.11.0.tgz` | 准备 Python 依赖，使用宿主插件管理器安装。[安装指南](INSTALL.md) |
| Windows x64 免安装工作台 | `DeepSeekFigureStudio-1.11.0-win64-portable.zip` | 完整解压后双击「启动工作台.bat」，内含 Python 和 Node.js。 |
| 玻尔·科学空间（Windows x64） | [`scix-figure-studio-1.16.3-win-x64.zip`](https://github.com/hangphuong3076-sudo/deepseek-figure-studio/releases/download/bohrium-v1.16.3/scix-figure-studio-1.16.3-win-x64.zip) | 在玻尔的插件管理里添加。[介绍和源码](bohrium/README.md) |

[图文操作手册](docs/user-guide.md) · [复评要求核对](docs/review-fixes.md)

## 双栏数据图与本地对比

点工作台的「数据双图」即可从两份原表预览 HER + Raman 或酶动力学 + DSF。已有双图可用「双图换表」核对指标变化，在新画布打开，保留原稿。无需模型。初次使用可执行 npm run demo 生成两批模拟数据和一份刻意标错温标的反例。

Agent 入口为 figure_data_pair。命令行可用 npm run figure 新建、换表或严格复现，用 npm run bench 执行独立 Matplotlib 对照与插件各三轮，用 npm run blind 生成离线盲评页。安装包验收命令为 npm run test:pack。详见[操作与对比指南](docs/local-comparison.md)及[离线图面盲评](docs/blind-review.md)。

双图手改后，可在左下角点「核对标注」。漏写温差负号、写错峰位或把 SD 写成 SEM 会阻止导出。核实后可一次恢复所选文字，保留位置与样式。无法判断的自写说明会提示复核。

单张电位–电流扫描图可直接在「导入数据」选择 CHI 或 Autolab NOVA 文本。按仪器列名、单位和采集顺序连线，正扫与回扫不按电位混排。Agent 可直接给 figure_create_chart 传 data.instrument_path。若扫描中间有坏行，会给出原文件行号并停止，详见[仪器输入和修复步骤](docs/local-comparison.md#单张伏安扫描图)。

在 DSH 对话中，改图时可直接传回上一步的 `doc` 引用。需要下次继续时先保存工程。参见[接续改图与纠错](docs/local-comparison.md#在-dsh-对话中接续改图)和[工具调用示例](docs/figure-tools.md)。

## 解决什么问题

科研绘图难在持续修改：更新数据后还要重调颜色和字号，拼图后发现标签太小，AI 改图又可能影响已确认内容。本项目希望让“从数据出图—局部修改—组合—导出”保留同一份可编辑工程，便于核对和返工。

## 怎样解决

CSV/Excel 导入后，用户先确认字段映射和统计含义，再创建图表。仪器导出的原始文件（XPS、拉曼、XRD、红外、BET、EDS、电化学、电池、热分析、GC-MS、高分辨质谱与在线质谱）可以直接拖进来：程序按文件内容识别格式，读出数据、单位和采集参数，按测试类型推荐模板出图，并记录文件校验码和读取器版本。XPS/拉曼可在荷电校正后按带出处的参考峰位库（或 AI 建议）设定组分，由用户确认后拟合；XRD 可换算坐标轴与靶材波长、扣除样品台背景并叠加多物相标准卡棒图；BET 按 Rouquerol 判据计算比表面积，EIS 可做等效电路拟合；电池循环可按语义列计算容量、库仑效率、保持率、电流阶段与分支 dQ/dV；GC-MS 可在工作台中完成检峰、候选谱库检索、复核表与发表模板出图。局部样式与数据绑定分开保存；AI 提交受约束的编辑操作，先显示前后预览，再由用户应用、撤销。数据来源、修改历史和导出文件可追溯。

工作台、DSH 插件与 MCP 共用 FigureDocument、EditOp 和 SVG 渲染核心，支持 SVG、PDF、PNG 等输出。项目重点是把可编辑性与可追溯性落实到交互流程中。

## 支持的仪器格式

目前有 44 个可直读格式读取器（另对封闭质谱原生容器给出转换指引）。每个都用至少一份公开或已核对真实样例检查过行数、首尾数值、单位与元数据，核对依据是原始文本/字节、厂商自带的文本导出或独立的第三方实现。实验室真实导出的各种版本仍在验证中。

| 类别 | 可直接读取 | 说明 |
|---|---|---|
| XPS | Thermo Avantage 导出 `.xlsx`（多区域）、VAMAS `.vms`、PHI MultiPak `.spe`、SPECS Prodigy `.sle` | PHI 只测过 VersaProbe 单区域文件；`.sle` 按 Prodigy 的方式合并多通道，与同一测量的厂商 VAMAS 导出逐点一致，目前只支持固定通能模式 |
| 拉曼 | Renishaw WiRE `.wdf`（单点、线扫、深度、Streamline）、HORIBA LabSpec `.txt`、Thermo OMNIC `.spa` | 超过 1 万条谱的大面扫 mapping 超出单次导入上限 |
| XRD | Bruker `.brml`、Bruker `.raw`（RAW1.01 / RAW4.00）、Rigaku `.ras`、Rigaku SmartLab `.rasx`、Malvern PANalytical `.xrdml` | `.rasx` 只测过一份 Omega 摇摆曲线；Bruker 旧版 RAW v1/v2 会提示未验证 |
| 红外 | Thermo OMNIC `.spa`、JCAMP-DX `.jdx/.dx`、Bruker OPUS（`.0` 等） | OPUS 只测过一份中红外吸光度文件 |
| UV-Vis | Agilent Cary WinUV `.csv`、Shimadzu UVProbe 文本导出 | %T/%R 仅按列名识别 |
| BET / 吸附 | Micromeritics `.xls` 报告与文本报告 / 表格导出、Quantachrome ASiQwin `.txt`、AIF | Micromeritics 文本报告只测过 MicroActive（Gemini）样式 |
| EDS | EMSA/MAS `.msa`、EDAX TEAM/Genesis `.spc` | |
| 电化学 | 辰华 CHI `.txt`（阻抗、CV、LSV、i-t）、BioLogic EC-Lab `.mpt`/`.mpr`、Gamry `.DTA`（EIS）、Metrohm Autolab NOVA 导出（CV、LSV、EIS） | CHI 的 LSV 仅以构造文件测试。NOVA 仅有电位和电流列时，不推定 CV 或 LSV |
| 电池 | 新威 `.ndax` 和 CSV 导出、蓝电 LAND CSV 导出 | |
| 热分析 | NETZSCH Proteus 文本导出、TA TRIOS 文本导出、METTLER STARe 文本导出 | TRIOS 只测过 DSC；STARe 公开样例的温度单位字符已损坏，按原文保留并提示 |
| GC-MS | 岛津 GCMSsolution `.qgd`（EI 全扫描与内嵌 TIC）、ANDI/AIA `.cdf`、Agilent ChemStation `data.ms` 或 `.D` 文件夹压缩包；另支持导入 GCMSsolution 峰表（`.xlsx`/`.xls`/文本） | `.qgd` 内嵌积分表未独立解码；Agilent 只验证了经典 ChemStation GC/MS 文件 |
| 高分辨质谱 | `mzML`、`mzXML`、`MGF`、通用 `m/z`—强度文本峰表 | Thermo/Waters `.raw`、Bruker `.d`、SCIEX `.wiff` 等封闭原生容器不猜测解码，返回 `ProteoWizard msconvert` 转换指引 |
| 在线质谱 | Pfeiffer QUADERA/PV、Hiden MASsoft/QGA、SRS RGA、通用多通道时间序列 CSV | 原文件未写明强度单位时保持空单位并提示确认 |

**尚不支持**：CHI 二进制 `.bin`、Oxford AZtec `.h5oina`、NETZSCH `.ngb`。原因都是找不到能核对读数的公开样例：`.h5oina` 公开文件里没有存谱图，`.ngb` 无法独立确认通道内容。导入这些文件时会明确提示不支持，不会按扩展名硬读。

分析功能：
- **XPS / 拉曼分峰**：荷电校正；Shirley/线性背景；高斯、洛伦兹、伪 Voigt、分裂伪 Voigt 与 LA 不对称线形；共用半峰宽、双峰间距和面积比等约束。结果给出近似标准误和顶到边界的参数。参考峰位库见 `presets/peak_references.json`（C 1s、N 1s、O 1s、S 2p、过渡金属 2p、拉曼 D/G 与五峰，每条有出处）。
- **BET / BJH**：在公开 Micromeritics 样例上算出 599.3 m²/g，仪器报告为 595.0 m²/g，相差 0.7%；同一 P/P0 区间与 pyGAPS 的结果一致。
- **EIS 等效电路**：在两个公开样例上，拟合参数与 impedance.py 一致。
- **质谱分析（GC-MS / HRMS / 在线质谱）**：支持全扫描色谱与峰质谱提取、开放谱库候选检索、逐峰复核表与类别面积组成、同位素簇/分子式候选及在线质谱解混/同位素标记校正。
- **电池循环性能**：按语义列与物理单位解析 Neware / LAND / BioLogic 循环表，输出充放电容量、库仑效率、容量保持率、连续电流阶段与分支微分容量 `dQ/dV`。
- **XRD 衍射换算、标准卡对照与 SVG 自查**：支持 `2θ / θ / d / Q` 与跨靶材波长（Bragg 定律）换算、零点校正、样品台背景扣除（保留负净强度）及多物相标准卡棒图对照，并支持外部导出 SVG 图稿的无损体检与几何锁定修复。

### XPS 分峰与参考库

- 规则卡支持表达式约束（如 `A+2.8#0.1`、`A*1`、`A*0.5`、`fix`）；拖动峰位时依赖组分同步移动。
- 自动分峰显示区域及组分 S/N；σ 根据原始信号二阶差分估计，S/N < 3 会标记提示。
- 可将拟合批量套用到同区域图表，并在写入前比较各图结果；批量写入支持一次撤销。
- 38 个参考模板覆盖贵金属、碳化物/氧化物和杂原子；3d 金属、Ag/V/Ce 与单原子位点仅作参考，每组分附来源与证据标记。
- 元素检测结合区域名与全谱多线匹配；窄谱无信号不会默认勾选，人工核验结果用于模板、K 2p、重叠警告和 AI 描述。组图支持共享图例；残差偏移线可选，主图通常省略。
- **LA 不对称峰形与标定**：可保存标样峰形，并按区域及已记录的仪器、通能匹配使用；未标定时明确提示默认初值。
- **联合拟合与 Monte Carlo 误差**：多样品共享峰宽、峰形与峰间距，支持逐组分峰位独立；给出参数相关性、顶界与规则冲突，误差只统计收敛重拟。
- **一键 / 系列报告**：核验元素后逐文件荷电校正和分峰，推荐共同模板与共享设置，用户确认后一次写入、一次撤销；导出结果表 CSV 与中英文方法段落。
- **荷电基准可选**：外来碳 284.8 eV、Au 4f₇/₂ 84.0 eV、自定义或不校正；石墨 284.4 eV 标为待核对。
- **我的模板与方案对比**：保存峰模型为用户模板，比较拟合方案；支持微调、锁定和撤销。
- **漂移检查、对比图与差谱**：保留逐块采集参数，按扫描次数和驻留时间换算漂移面积；不具备可比条件时说明原因；可生成归一化叠加图及插值差谱。
- **有出处的 K / Ca 双峰模板与 C 1s 规则**：文献核对的 C 1s 相对位移区分文献值与经验规则；新增固定 284.8 eV 的 C–C/C=C 合并主峰模型，不强行拆分 sp²/sp³。
- **投稿组图**：多样品全谱叠加与元素标注、窄谱共享纵轴和图例，另可生成带残差的 SI 版本；默认英文组分标签，只列实际绘制且面积占比大于 0.05% 的组分，并记录省略项。修复缓存命中时共享图例丢失，PNG 写入导出 DPI。
- [XPS 分峰建议与依据说明](docs/xps-peak-suggestions.md)

### 质谱分析与工作台

- **GC-MS 色谱与工作台**：支持 TIC/BPC/EIC 提取、平滑、ALS 基线与峰积分、S/N、USP 拖尾因子、侧翼背景扣除后的峰质谱及不改原结果的人工积分；参数预检确认后执行，支持多文件或跨标签页批量生成归一化 TIC 叠图。
- **开放谱库与高分辨/在线质谱**：接入用户提供的 MSP / MassBank / JCAMP-DX 谱库做 Stein–Scott 加权匹配（完全相同记录合并计歧义，结果一律标为「候选 + 得分 + 限制」，不作定性鉴定结论）；HRMS 支持质心化、同位素簇与电荷识别、多电荷去卷积、选定同位素包络的分子式候选及内标重校准；在线质谱支持时间对齐、背景扣除、NIST 碎片矩阵非负解混、DEMS $K^*$ 与法拉第效率、天然丰度同位素校正。
- **逐峰复核表与发表模板**：支持关联或独立建立逐峰复核表，按 SI 阈值、Top-N 或面积% 设定报告规则并列出排除原因与相邻同归属峰重复积分提示，导出复核 CSV 与 metadata；新增 `tpl-gcms-tic-overlay`、`tpl-ms-stick`、`tpl-gcms-class-composition` 三个模板及 `figure_ms_analyze`、`figure_ms_figure` 工具，提供非阻塞分步引导、双分母组成提醒与中英文图注草稿，组成图强制注明分母口径及「峰面积百分比不等于质量分数或浓度，未使用响应因子」。
- [质谱工作台说明](docs/ms/workbench.md) · [质谱发表图说明](docs/ms/figures.md) · [质谱报告阈值文献依据](docs/references/ms/reporting.md)

### 电池循环分析与模板

- **语义列与单位换算**：`figure_battery_analyze` 按语义角色解析 Neware、LAND（首列常为测试时间而非容量）、BioLogic 表格并换算物理单位（`V/mV`、`A/mA`、`s/min/h/HH:MM:SS`、`Ah/mAh/mAh g⁻¹`），有歧义时要求显式 `column_roles` 与 `units`，不把通用 `x/y` 猜成容量/电压。
- **保守量纲与统计边界**：未提供正数活性物质质量 `active_mass_mg` 且源表不是比容量时，保持绝对容量 `mAh` 并转述 `missing_active_mass` 警告，不推算 `mAh g⁻¹`；库仑效率按 `100 × discharge / charge` 计算且不裁剪到 100%；连续电流阶段标注实测 `mA`（仅源表提供 `c_rate` 时才标 C 倍率）。
- **分支 `dQ/dV` 与四个专用模板**：选定循环默认 `1/2/50/100` 圈（缺圈跳过并告警，不替补）；`dQ/dV` 先在固定电压网格线性插值，再对容量做奇数窗口居中移动平均后求导（默认 `grid_points=200`、`window=7`，参数如实记录并保留导数正负号）。配套 `tpl-battery-voltage-capacity`、`tpl-battery-dqdv`、`tpl-battery-retention-ce`（保持率左轴 + 库仑效率右轴 `axes.y2`）、`tpl-battery-rate-performance` 四个模板，默认刻度朝内且无背景网格线。

### XRD 衍射换算、标准卡对照与图稿自查

- **坐标、波长与样品台背景处理**：`figure_xrd_analyze` 读取通用表格、文本扫描或单块仪器数据（自动识别 `acquisition.wavelength_alpha1`，如 Bruker `.raw` 的 Mo Kα `0.7093 Å`），显式换算 `2θ / θ / d / Q` 与不同 X 射线靶材波长，超出 Bragg 衍射极限（`|sin θ| > 1`）时直接阻断；支持零点校正、驻留时间换算 `counts/s` 与样品台背景插值扣除（超出背景覆盖区标为缺失值不外推，扣除后的负净强度原样保留并提示），归一化严格在纵向错位前执行。
- **期刊衍射模板与多物相标准卡**：升级 `tpl-xrd` 与 `tpl-xrd-stack` 默认开启四边盒框、朝内主/次刻度（`mirrorTicks` / `minorTicks`）、无背景网格线与顶部峰标留白；`reference_peaks` 生成归一化标准卡棒图（`chart_references`，支持同一坐标系下多物相分行与避让峰区标签）及晶面峰顶防碰撞标注建议（`pk-xrd-*`）。
- **外部 SVG 图稿自查与几何锁定修复**：支持对外部软件导出的矢量 SVG 检查嵌入位图与文字转曲，按 `selector` / 唯一文本匹配无损修改标签或富文本 `tspan_index`（逐元素核对曲线路径与坐标框未发生几何漂移），并校验刻度方向、标签重叠与双面板高度差。
- [XRD 换算、制图与核对参考说明](docs/references/xrd.md)

格式清单与覆盖说明的唯一来源是 `mcp/py/instruments/registry.py`；`figure_open_instrument` 的工具说明由它自动生成。示例文件和操作流程见仓库外的 `示例数据/仪器原始数据/`（公开样例，仅供本地试用）。

## 同类项目与差异

| 项目 | 做什么 | 与本项目的关系 |
|---|---|---|
| CasaXPS、Avantage、LabSpec、EC-Lab、Proteus、Origin | 厂商或商业软件，各读自家（或经过滤器导入的）格式并分析 | 一台仪器一个软件；本项目把常见导出放进同一个可编辑工作台 |
| [KherveFitting](https://github.com/KherveFitting/KherveFitting)（BSD-3）/ [LG4X-V2](https://github.com/Julian-Hochhaus/LG4X-V2)（MIT） | 专业的 XPS（及拉曼）分峰 GUI，读取多种 XPS 格式 | XPS 拟合功能更深；本项目覆盖面更广，但不宣称拟合能力更强 |
| [fityk](https://fityk.nieto.pl/) + xylib（GPL） | 通用峰拟合 GUI | 许可不同；格式以 XRD/VAMAS 为主 |
| [SpectroChemPy](https://www.spectrochempy.fr/)（CeCILL-B）、[RosettaSciIO](https://rosettasciio.readthedocs.io/)（GPL-3）、[pynxtools-xps](https://github.com/FAIRmat-NFDI/pynxtools-xps)（Apache-2.0）、[yadg](https://github.com/dgbowl/yadg)（GPL-3） | 代码库：把仪器文件读成标准数据结构或 NeXus/NetCDF | 面向写代码的用户；本项目面向直接操作界面的科研人员，并把读取结果接到出图和修改流程 |
| [navani](https://github.com/be-smith/navani)（MIT，依赖 GPL 的 galvani）、[pyGAPS](https://github.com/pauliacomi/pyGAPS)（MIT）、[impedance.py](https://github.com/ECSHackWeek/impedance.py)（MIT） | 电池循环、吸附、EIS 的专门分析库 | 本项目的 BET/BJH 和 EIS 结果用 pyGAPS、impedance.py 做了交叉核对 |
| [Praxis](https://github.com/zmtsikriteas/praxis)（MIT） | Python 库 + SKILL，按表征技术分析并按期刊风格出图 | 定位最接近；它以代码和通用文本格式为主，本项目以 GUI、厂商原始格式和用户确认式拟合为主 |
| [SciLink](https://github.com/ziatdinovmax/SciLink) | 由 Agent 生成并执行分析代码，支持 MCP | 本项目不让模型解析文件或直接给结论：读取是确定性的，AI 只给有出处的初始建议 |

以上只比较定位和功能，没有做同等条件下的效果对比。

## 安装与运行

Windows 普通用户可解压 `DeepSeekFigureStudio-<版本>-win64-portable.zip` 后双击 `启动工作台.bat`；也可从源码目录运行联网安装器 `install.bat`。开发者可在 Python 3.13 + Node.js 22 环境中运行 `uv sync --locked --extra desktop`。详细步骤见 [INSTALL.md](INSTALL.md)。

独立运行时，AI 功能需要在工作台“设置”中配置 API Key；DSH 用户通过宿主桥接使用 AI，无需单独配置 key。

## 已验证的效果

本次审查抽查 **23 项测试，全部通过**，其中三组合成案例实际生成并解码了导出文件：

- 统计图更新为 12 行数据后保留系列颜色，并触发统计声明重审；89 mm、300 dpi 的 PNG 宽 1052 px。
- XPS 使用提供的拟合列，验证峰样式和反向轴；89 mm、600 dpi 的 PNG 宽 2103 px。
- 四面板只更新第 (d) 图，其余三图元素保持不变；183 mm、300 dpi 的 PNG 宽 2162 px。

这些结果证明对应流程可运行，**不能换算为画质或效率提升百分比**。[验证记录与限制](docs/review-2026-11-12/next-improvement-plan.md)

三组增益目前如实公开：

| 对照 | 已有结论 |
|---|---|
| 白板 Agent，不加载 SKILL | 尚无同条件实验，提升幅度待测 |
| 仅几句话的简单 Prompt | 尚无同条件实验，提升幅度待测 |
| GitHub 同领域优秀 SKILL | 已核查候选方案，尚无效果对照，提升幅度待测 |

同领域候选为 [Yuan1z0825 的 nature-figure](https://github.com/Yuan1z0825/nature-skills) 和 [K-Dense Inc. 的 scientific-visualization](https://github.com/K-Dense-AI/scientific-agent-skills)。高关注度不等于效果排名；它们已经重视数据真实性、多面板和交付检查。本项目拟重点验证交互编辑、数据更新与局部返工的成本优势，目前不宣称领先。

下一步将固定模型、工具权限、输入和预算，报告成功率、交付时间、修改正确率与盲评结果。现有其他 SKILL 的本地测评分数不计入本项目。

## 开发贡献与致谢

本项目的开发贡献是工作台、受控编辑操作、数据绑定展示覆盖及宿主接入的工程集成；不把通用科研绘图方法称为独创。

图件合同、多面板证据架构与 QA 方法参考 Yuan1z0825/nature-skills。配色来源包括 [Nan Xiao 的 ggsci](https://nanx.me/ggsci/)、[Brewer/Harrower 的 ColorBrewer](https://colorbrewer2.org/)、Okabe–Ito、Paul Tol、Matplotlib，以及 xuhangc、lcpmgh、Winn1y 的整理。感谢 DeepSeek Harness、svg2pdf-py、pypdfium2、Pillow、vamas、renishawWiRE、SciPy 等项目维护者；BET/EIS/Shirley 背景分别与 pyGAPS、impedance.py、lmfitxps 做了交叉核对，测试样例来自 Zenodo 等公开数据集（来源见 `mcp/fixtures/instruments/README.md`）。[逐项来源及待核事项](docs/review-2026-11-12/next-improvement-plan.md#5-引用原创与资产出处)

当前仍需修复期刊检查误报和峰标注 ID 保留，补验干净环境安装、原生窗口及真实模型流程；投稿组图可统一纵轴并生成共享图例。项目不恢复图片中的原始数据，也不保证期刊合规；分峰只在用户确认模型后执行，结果属于“所选模型下的拟合”，不能单独证明化学态归属。项目代码采用 MIT 许可证；第三方依赖与资产来源见 `THIRD_PARTY_NOTICES.md`。
