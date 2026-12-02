# MS 发表图、类别组成与模块联动

三张模板的固定 id：`tpl-gcms-tic-overlay`、`tpl-ms-stick`、`tpl-gcms-class-composition`。模板沿用 nature-single 期刊预设和 NPG 配色，数据仍是可编辑的 chart inline 表格；不改原始数据。

## 模板与绘图工具

`figure_ms_figure` 请求 `{doc,template_id,result|data,parameters?,palette_id?,transform?}`，返回 `{ok,doc,template_id,summary,warnings}`。`result` 是路由的 result 对象；`data` 是显式 `{columns,rows}`，与 result 二选一。显式表格列顺序为 x、y、group（杆谱只有 x、y）；列名不限。所有参数和来源 summary 随图表的 `data.source_info.ms_summary` 留存。默认图表填满画布内 4 mm 页边距，transform 可覆盖。

| 模板 | result 形状 | 参数与显示约定 |
| --- | --- | --- |
| TIC 叠放 | `{traces:[{run_label,chart:{columns:["rt_min","raw",...],rows:[...]}}]}`；单个 chromatogram 结果也可用 | `offset_fraction=0.35`；每条原始强度保留，偏移 = 运行序号 × 所有输入曲线最大强度 × 比例；在轴标题注明偏移，右端显示运行名。可传 `peak_labels:[{x,label}]`，不自动推断峰身份。 |
| EI 杆谱 | gcms/spectrum 的 `query_peaks`，hrms 的 `mz/intensity` 或 `peaks:[{mz,intensity}]`；link/gcms-library 的 `spectrum` 也可用 | 每个 m/z 从零画独立竖杆，基峰归一为 100%；`top_n=6`，0 禁用标签。可传 `mirror_query_peaks:[[mz,intensity]]`，负向参考谱独立归一；它仍是用户提供的参考/候选。 |
| 类别组成 | `gcms/composition` 的结果 | 保留输入数值的堆叠柱，不二次百分比归一；area basis 显示原始面积。显式表格默认 y 为面积百分比，须由调用方提供有意义的单位/条件标签。图内图注提醒面积百分比不等于质量分数或浓度。 |

偏移比例 0.35、标签数 6、显示上限 20、字体/间距及 4 mm 页边距均为**经验默认值**，不代表仪器或期刊硬性规则；无法容纳的标签会明确报错，需增大图高或减少 top_n。镜像不改变匹配分数。参考依据见 [科学与显示依据](../references/ms/figures.md)。

类别数超过期刊配色长度时，重复色使用向白色混合 40% / 向黑色混合 25% 的明暗变体（经验显示约定）；三轮以内可区分原色与两组变体。类别更多时应显式设置系列颜色或调整版式，不擅自合并类别。

渲染实现在 `app/chart-render.js`，只按显式 technique 选择 MS 分支，旧图仍走原渲染器。浏览器预览直接安装此适配器；MCP render/export 对含 MS 图的文档加载同一适配器，再调用 canonical `FigRender.toSVG` 和原 SVG/PDF/PNG 导出链路。没有 MS 图的文档保留原桥路径。此限定适配避免改动其他工人/集成人负责的 bridge。

集成负责人还需让 **HTTP viewer 服务的 render/export 路径** 加载 `chart-render.js`（推荐在 bridge.js 的固定内核加载完成后 `require('./viewer_static/app/chart-render.js')`）；否则该共享导出路径仍按旧内核将新 technique 当作普通折线。该共享文件不由本任务修改。当前 MCP 的 render/export 已具备适配，不依赖这项共享修改；UI 屏幕预览也已适配。

## gcms/composition（合同 4）

```json
{"runs":[{"run_label":"HTL-300-oil","condition":300,"condition_unit":"°C","peaks":[{"area":30,"area_pct":null,"category":"吡嗪类"},{"area":70,"area_pct":null,"category":""}]}],"parameters":{"basis":"area_pct_computed","unassigned_label":"未归类"}}
```

输出固定包含 `categories`、`table:[{category,values:{run_label:value}}]`、`chart_rows:[[condition,category,value]]`、`totals`、`warnings`、`summary`。无 condition 时用 run_label。每个 run_label 必须唯一；不按 RT、名称或分子式跨运行对齐。类别空格会去除，null/空类别保留在可配置标签下。

三个 basis 的含义：

- `area_pct_reported`：按文件 `area_pct` 求和。缺失值不贡献数值，明确列出缺失行；不会用 area 或预计算值补齐，也不重归一。
- `area_pct_computed`（**经验默认值**）：每个运行内按 `area / Σ有效area × 100` 计算，再按类别求和；不信任可能过期的 `area_pct_computed` 字段。分母包含未归类和其他/外源，不能把它们悄悄去掉。
- `area`：原始 area 按类别求和，保留面积尺度；百分比合计字段为 null。

`totals[run_label]` 含 total、area、percent_sum、sum_to_100、missing_value_rows、uncategorized_rows、exogenous_categories、peak_count、condition、condition_unit。百分比合计容差 1 个百分点为**经验默认值**（仅用于提示舍入/缺项，不证明定量正确）；不在 100±1、总面积为零、缺失数值/类别以及用户已标注的“其他/外源”均告警，原类别保留。负数、非有限值和重复 run_label 拒绝。

这是确定性的已导入峰表求和，不重新寻峰/积分；请求带 `validate:true` 可只验证形状与参数，返回 valid 和 summary。计算默认直接返回合同 4 的结果，调用方应在 UI 核对 basis 和类别列后再提交。面积百分比**不等于质量分数或浓度**，没有响应因子校准。组成图不表明库检索候选已被鉴定。

## 三条联动路由（合同 6）

均需 `confirmed:true`；否则只回显待确认参数，不加载数据或执行分析。成功结果的 `summary.steps` 保留每一步原始 summary；一步失败即返回具体错误，不伪造部分成功。经由现有 Python 路由调用模块函数，不发 HTTP。

`link/gcms-library`：

```json
{"sha256":"<扫描缓存sha>","rt_min":5.439,"parameters":{"apex_scans":2},"library_sha256":"<谱库sha>","match":{"top":5,"mode":"similarity","ion_tol_da":0.5},"confirmed":true}
```

rt_min 与 peak_id 二选一；template/parameters 原样送 gcms/spectrum。`library_sha256` 与 `library:{path|text,format?}` 二选一，后者调用既有 library/load。match 支持 top、mode、ri、ri_tol、ion_tol_da、ionization，默认值完全沿用现有 chem/library/match。结果 `{spectrum,match,library?,summary}`，不把候选写成鉴定结论。

`link/hrms-formula`：

```json
{"spectrum":{"mz":[47.04914,48.05249],"intensity":[100,2.2],"centroided":true,"polarity":1,"parameters":{"snr_min":0}},"peak_index":0,"search":{"charge":1,"adducts":["[M+H]+"],"tolerance_ppm":3,"elements":{"C":[0,20],"H":[0,40],"O":[0,10]}},"confirmed":true}
```

spectrum 是原 hrms/peaks 请求（可使用 sha256 + scan_index/rt_window）。必须显式选 peak_index 和 search.charge；不自动把第一个簇/峰当成单同位素峰，不从有歧义电荷猜 charge。选中 m/z 和完整峰表作为 formula.search 证据；search 的其余参数遵循 chem/formula-search。结果 `{peaks,selected_peak,formula,summary}`；formula 仍是候选。

`link/online-label`：

```json
{"channels":{"data":{"time":[0,1],"time_unit":"s","channels":{"28":[80,60],"29":[20,40]},"channel_units":{"28":"A","29":"A"}}},"label":{"species":"CO","tracer":"13C"},"corrections_confirmed":true,"confirmed":true}
```

channels 是 online/channels 请求，输入必须已由用户完成背景、响应与碎片干扰校正；corrections_confirmed 只是用户声明，不证明校正正确。时间序列须显式对齐公共时间网格；逐时间点调用 labeling.gas_enrichment，不把数组直接传给标量接口。负背景残差、缺主要通道等沿用原气体模型的错误；不自动截负/凑通道。结果 `{channels,labeling:{time_s,results,summary},summary}`；results 每项保留气体模型的原始 summary，返回重同位素总原子分数，仍包含示踪元素天然丰度，不是 excess enrichment。

## 通用 MCP 入口

`figure_ms_analyze`：`{"route":"gcms/composition","body":{...}}` → `{ok,result}`。仅允许 `ms.discover()` 后实际出现在 `ms.ROUTES` 中的名字；使用 `FIGPATHS.data_dir()`，未知路由/缺缓存/参数错误不绕过正常错误返回。它也能调用其他工人集成后自动发现的路由，无需另写名单。
