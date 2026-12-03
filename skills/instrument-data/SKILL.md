---
name: instrument-data
description: 仪器原始数据直读与表征出图技能（属于 figure-drawing 插件包）。用户直接给出仪器导出文件（XPS .vms/.spe/.sle/Avantage .xlsx、拉曼 .wdf/LabSpec .txt、XRD .brml/.raw/.ras/.rasx/.xrdml 与 θ/d/Q 扫描表或待修复 SVG 图稿、红外 .spa/.jdx/OPUS、UV-Vis Cary/UVProbe、BET ASiQwin .txt/Micromeritics .xls 与文本报告/AIF、EDS .msa/.spc、电化学 CHI/BioLogic .mpt/.mpr/Gamry .DTA/Autolab NOVA、电池 Neware .ndax/LAND、热分析 NETZSCH/TA TRIOS/METTLER STARe 文本、GC-MS Shimadzu .qgd/ANDI .cdf/Agilent data.ms、高分辨质谱 mzML/mzXML/MGF/文本、在线质谱 QUADERA/MASsoft/RGA 文本等）时使用：识别格式 → 读成带单位与采集参数的数据 → 按测试类型推荐期刊风格模板出图 → XPS/拉曼按参考峰位库与用户交互分峰拟合（组分峰填色）→ XRD 坐标/波长换算与图稿无损自查修复 → BET 比表面积 / EIS 等效电路 / 电池循环（电压-容量、dQ/dV、库仑效率与倍率）/ 质谱色谱与候选谱库分析。触发说法：“这是仪器导出的数据”“帮我画 XPS 分峰”“C 1s 怎么分峰”“检查修复 XRD 图”“把 d 值/Mo 靶 XRD 换算成 Cu 靶 2θ”“画 Nyquist 图”“算 BET 比表面积”“分析电池充放电/dQ/dV/库仑效率”“直接读 .vms/.mpr/.DTA/.ndax/.qgd/.mzML/.raw/.brml 文件”。
---

# instrument-data —— 仪器原始数据直读与表征出图

本技能复用 figure-drawing 插件的 MCP 服务器与文档模型（见 `../figure-drawing/SKILL.md`），只补充“仪器文件 → 数据 → 表征图”这一段。

## 流程

1. **识别**：`figure_detect_instrument {path}`，只读文件头，返回按置信度排序的候选 `{format_id, technique, confidence, reasons}`。
   - 没有候选时如实告诉用户“无法识别为已支持的仪器格式”，并给出已尝试的格式；不要猜测格式，也不要让模型手工解析二进制。
   - 有多个接近的候选时，把候选和理由给用户选，或用 `format_id` 明确指定。
2. **读取**：`figure_open_instrument {path, format_id?, block_ids?, layout?}`，返回 `dataset`（区块、列的物理量/单位/角色、采集参数、警告）和可直接建图的 `table`。
   - 只报告文件里写明的仪器信息与参数；缺失就说缺失。
   - 读取器警告（如“未做荷电校正”、单位换算说明）必须转述给用户。
   - XPS 额外返回的元素检出只是建议；必须在导入向导由用户确认或编辑后，才会用于后续推荐和分峰。
3. **出图**：`figure_create_chart`，`data.inline` 用返回的 `table`，模板按技术类型选：
   - XPS：结合能横轴反向。
   - EIS：Nyquist 图（Z′ 对 −Z″，两轴等比例）或 Bode 图。
   - CV：电位对电流，注明参比电极（如果文件写明）。
   - XRD 用 2θ；TGA 用质量% 对温度，可加 DTG 右轴；BET 画吸附/脱附等温线；GCD/电池画循环曲线；GC-MS 画 TIC 对保留时间。
   - XPS 有多个区域时，每个区域一张子图（标出 C 1s、N 1s 等），排成组图。
4. **分峰拟合（XPS / 拉曼）**：
   - 参考峰位库：`presets/peak_references.json`。每条都有出处，例如碳材料 C 1s 的 sp² C=C、sp³ C–C、C–O、C=O、O–C=O、π–π*；N 1s 的吡啶氮、吡咯氮、石墨氮、氧化氮；S 2p 和过渡金属 2p 双峰规则；拉曼 D/G 两峰和五峰。
   - 先和用户确认：拟合窗口、背景（Shirley / 线性）、荷电校正参考（如 C–C 284.8 eV），以及每个组分的峰位范围、半峰宽范围、线形、约束（共用半峰宽、双峰间距和面积比）。
   - 先给建议，**由用户确认后才拟合**。建议里每个组分都注明依据是参考库的哪一条；库外的推断标注“模型推断”。
   - 调用 `figure_fit_peaks {data|chart_id, x_column, y_column, spec}` 只返回结果；用户确认要写入时才带 `chart_id` 和 `approved:true`。写入后图中各组分峰按不同颜色半透明填充，带包络线、背景线，可选残差。
   - 结果要同时给出：峰位、半峰宽、面积、面积占比、近似标准误、R² 和 χ²ᵣ，并指出哪些参数顶到了边界。
   - 工作台里的「分峰拟合」对话框做的是同一件事，带拖动峰位和实时预览，适合用户手动微调。
5. **BET / EIS**：BET 按 Rouquerol 判据选 P/P0 区间，逐条报告判据是否通过；BJH 要说明所用分支和假设。EIS 要说明所用电路、加权方式和参数标准误。结果都写成“基于所选模型的计算结果”。

## MS：GC-MS、峰表与发表图

1. 用 `figure_detect_instrument` / `figure_open_instrument` 读取支持的文件（Shimadzu `.qgd`、ANDI `.cdf`、Agilent `data.ms`、HRMS `mzML`/`mzXML`/`MGF`/文本、在线质谱 QUADERA/MASsoft/RGA 文本等），核对 RT 单位、扫描模式、极性与导入警告；Thermo/Waters `.raw`、Bruker `.d`、SCIEX `.wiff` 等供应商封闭原生容器会返回 `msconvert` 转换指引，不猜测解码。扫描缓存使用 `dataset.ms_store.sha256`。
2. 用 `figure_ms_analyze {route:"gcms/validate",body:{sha256,...}}` 预检；展示模板和全部经验默认值，用户核对后给 `gcms/chromatogram`、`peaks`、`spectrum` 请求加 `confirmed:true`。一批运行使用同一参数集，保留 summary；不得为了贴近 GCMSsolution 数值偷偷调参。
3. 用户导出的峰表通过 `gcms/peak-table/import` 读取，保留工作簿、sheet、原行号、手工化学名/类别和缺失字段。其英文库名只能标为“GCMSsolution NIST 检索结果（用户导出）”，不是本工具的鉴定。没有峰面积%时显式选择 `area_pct_computed`，不要冒称仪器报告值。
4. `gcms/composition` 按运行对类别列求和；basis 为 `area_pct_reported`、`area_pct_computed` 或 `area`。空类别配置成“未归类”，保留其他/外源并提醒用户；检查缺项和百分比合计。**峰面积百分比不等于质量分数或浓度，未使用响应因子**；不自动跨运行对齐或制作用户正在重做的化合物汇总表。
5. 峰谱可用 `link/gcms-library` 送入用户明确提供的谱库；结果措辞必须是“候选 + 得分 + 歧义/限制”。HRMS 通过 `link/hrms-formula` 显式选择峰和电荷；在线同位素通过 `link/online-label` 处理用户确认已校正的同位素通道，不能把原始通道直接当富集度。
6. `figure_ms_figure` 用 `tpl-gcms-tic-overlay`、`tpl-ms-stick`、`tpl-gcms-class-composition` 建图，传路由 result 或显式表格。注明 TIC 偏移比例、杆谱基峰归一、组成百分比来源及面积不等于质量分数的图注。导出保留 project 和 summary，检查 PNG 标签重叠/裁切，再交付 SVG/PDF/PNG。精确形状和当前 HTTP 导出集成边界见 `docs/ms/figures.md`。

## 电池：充放电、dQ/dV、保持率与倍率

1. 对 Neware / LAND / BioLogic 或整理后的电池循环表，先调用 `figure_battery_analyze {table, column_roles?, units?, active_mass_mg?, selected_cycles?, dq_dv?}`；有歧义列时显式传 `column_roles` 和 `units`，不把通用 `x/y` 猜成电压/容量（LAND 的 x 可能是时间）。
2. 未提供正数活性物质质量 `active_mass_mg` 且源表不是比容量时，保持绝对容量 `mAh` 并转述缺质量警告，**不推算 `mAh g⁻¹`**；源表已是比容量时原样保留。
3. 选定循环默认 `1/2/50/100` 圈，缺圈跳过并告警，不替补；`dQ/dV` 先在电压网格线性插值再对 Q 做奇数窗口居中移动平均后求导（默认 `grid_points=200`、`window=7`，在参数里如实记录）；库仑效率按 `100 × discharge / charge` 计算且不裁剪，倍率档位标注实测 `mA`（仅源表给出 `c_rate` 时才标 C 倍率）。
4. 用分析结果表配合四个模板出图：`tpl-battery-voltage-capacity`（选定圈电压-容量，按圈渐变色）、`tpl-battery-dqdv`（微分容量 dQ/dV，保留导数符号）、`tpl-battery-retention-ce`（容量保持率左轴 + 库仑效率右轴 `axes.y2`）、`tpl-battery-rate-performance`（倍率阶段容量）。画布默认刻度朝内且无背景网格线。

## XRD：图稿自查、换算与期刊出图

1. **先做四路径决策**：① **原位矢量修复**（`figure_xrd_analyze {mode:"edit_svg", svg|svg_path, repairs}`）：仅当原稿是可编辑 SVG 且曲线几何无误、只需修文字/单位/样品名时采用，工具自动锁定全部 `<path>`/`<polyline>`/`<polygon>`/`<line>`/`viewBox` 几何不变（富文本多 `<tspan>` 须显式指定 `tspan_index`）；② **原始数据重绘**（`mode:"analyze"` → `figure_create_chart`）：当曲线移位/截断/缺参考棒或需重新换算横纵轴时采用；③ **复杂精修/织构/定量定制分析**（如 Rietveld 残差与排除区间断口、Williamson–Hall、Harris 织构系数、内标法非晶定量）：核对公式见 `docs/references/xrd.md`；④ **纯栅格原图或内嵌 `<image>` 的伪矢量**：`mode:"diagnose_svg"` 检出后如实告知可验证边界，禁止手绘补峰。
2. **横轴布拉格与波长换算**：用 `figure_open_instrument` 读取 Bruker `.brml`/`.raw`、Rigaku `.ras`/`.rasx`、PANalytical `.xrdml` 或文本表后，经 `figure_xrd_analyze` 显式处理横轴——**仅源数据明确为 `θ` 时才乘 2**；`d`（Å/nm）、`Q`（Å⁻¹/nm⁻¹）或跨波长换算（`wavelength_angstrom → target_wavelength_angstrom`，如 Mo/Co 靶换算至 Cu Kα）必须使用已证实的精确波长并校验 `|sin θ| ≤ 1`，禁止猜测波长；零点漂移按 `2θ_corr = 2θ_raw − zero_shift_deg` 记录。
3. **计数率、背景扣除与断口保留**：不同曝光时间对比时传 `dwell_time_s` 换算为 `counts/s`；扣除空支架背景时只在背景实测角度区间内线性插值（不外推，超界置空告警），**默认保留负净值并转述告警**；归一化（`max100`/`max1`/`area`）严格在纵向 `offset` 之前完成；原始采集顺序与 `NaN`/缺测断口原样保留，禁止跨断口连线。
4. **期刊模板与闭环核验**：单谱用 `tpl-xrd`，多谱叠放用 `tpl-xrd-stack`（默认闭合框、四边朝内主/次刻度 `mirrorTicks`+`minorTicks`、无背景网格线、叠图右侧 `inline` 直标与隐藏任意单位纵轴刻度）；底部标准卡通过图表 `references`（`style:"sticks"`，附相名与 PDF/ICSD/COD 卡号，多物相自动分行）绘制，峰位相近不能单独定相。交付前用 `mode:"verify_svg"` 按各自 `axes_*`/图表作用域从刻度反演曲线坐标与源数据逐点核对，并检查导出 PNG 无峰标重叠或裁切。

## 边界

- 参考峰位是经验范围，会随校准方式、化学环境、仪器分辨率和通能变化。拟合结果是“在用户确认的模型下”的结果，不能证明化学态归属，也不能代替审稿意见。
- 过渡金属 2p 的多重分裂和卫星峰复杂，参考库只给指导，不自动生成组分。按 Biesinger 2011 等文献建模时，图注里要写明所用模型。
- 工作台里的 AI 走 DSH 桥接，**不能联网**，只能引用参考库里的出处。在 DSH 对话里用本技能时，可以用宿主自带的检索工具查文献补充依据；查到的内容要给出可核对的出处，用户确认后再采用。
- 不把读取器没有声明支持的格式说成已支持。覆盖范围以 `figure_open_instrument` 的工具说明为准。
- 原始文件只在本机读取，不执行其中的宏或脚本。
