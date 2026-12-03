# MS 发表图、类别组成与模块联动

三张模板的固定 id：`tpl-gcms-tic-overlay`、`tpl-ms-stick`、`tpl-gcms-class-composition`。模板默认 nature-single 期刊预设；TIC/杆谱使用 Okabe–Ito，组成使用 Paul Tol Muted 色盲友好配色，数据仍是可编辑的 chart inline 表格；不改原始数据。

## 模板与绘图工具

`figure_ms_figure` 请求 `{doc,template_id,result|data,parameters?,palette_id?,transform?}`，返回 `{ok,doc,template_id,summary,warnings}`。`result` 是路由的 result 对象；`data` 是显式 `{columns,rows}`，与 result 二选一。显式表格列顺序为 x、y、group（杆谱只有 x、y）；列名不限。所有参数和来源 summary 随图表的 `data.source_info.ms_summary` 留存。默认图表填满画布内 4 mm 页边距，transform 可覆盖。

结果或显式表格带 `decimated:true` / `omitted_points>0` 时默认拒绝投稿建图。若分析 summary 保留原 SHA-256 和提取参数，工具先以原参数、`max_points:10000` 重请求完整色谱或质谱，再检查是否仍截断；失败时不给部分成功图，并提示具体重请求方式。联动谱库匹配若用了截断查询，必须重新运行 `link/gcms-library` 并重新匹配，不能沿用原分数。只有显式 `parameters.allow_preview:true` 才允许原预览，warnings 和导出图注均标明 PREVIEW / 预览。超过接口 10000 点上限时仍拒绝完整图，不能把较大预览称作全分辨率。

重取请求仅使用 GC-MS 模板接受的输入参数和路由接受的 SHA/提取位置；`query_mode_resolved`、`query_mode_evidence`、`spectrum_bin_source`、`noise_threshold` 等输出证据不回放。`spectrum_bin_source:"query_mode"` 时省略已解析的 `spectrum_bin_da`，继续由原始 query_mode 决定分箱；显式分箱则保留。返回 warnings 汇总并去重原结果、嵌套 spectrum/match/library、各 trace 和 summary.steps 的警告，同时保留重取产生的新警告。

TIC 叠放在绘制时保持所选色盲友好色板的色相和顺序，将白底对比度不足的颜色等比例调暗，直到每条线及其对应运行标签达到至少 4.5:1；这是本工具的经验印刷显示策略，不是期刊合规保证。线与标签使用同一个调整后的颜色，包括已保存图表；不改色板注册表、杆谱、组成或非 MS 图表，也不改变强度或运行顺序。

| 模板 | result 形状 | 参数与显示约定 |
| --- | --- | --- |
| TIC 叠放 | `{traces:[{run_label,chart:{columns:["rt_min","raw",...],rows:[...]}}]}`；单个 chromatogram 结果也可用 | `offset_fraction=0.35`；偏移 = 运行序号 × 所有输入曲线最大强度 × 比例，写入图注。运行名沿共同右边界标在各自基线上。`peak_labels:[{x,label,run_label?}]` 指定候选标注；不传 run_label 时绑定第一条曲线。密集峰用 `numbered_labels:true` 生成编号和图下注释表，保留重复 RT/候选。 |
| EI 杆谱 | gcms/spectrum 的 `query_peaks`，hrms 的 `mz/intensity` 或 `peaks:[{mz,intensity}]`；link/gcms-library 的 `spectrum` 也可用 | 独立竖杆从零起，正负谱各自基峰 100%；`top_n=6` 为每侧标签数，0 禁用。`nominal_mass:true` 只把标签取整，不改变 m/z 数据；整数数据自动采用整数标签，HRMS 小数保留。`mirror_query_peaks:[[mz,intensity]]` 接受非负参考谱，在负侧绘制；`library_name`、`library_score` 写成候选参考谱图注，score 保留调用方量表，不冒充 NIST 分数。 |
| 类别组成 | `gcms/composition` 的结果 | 不二次归一；area basis 显示原始面积。`horizontal:true` 切换横向；`value_label_min_pct:5` 标注至少 5 的所有段值，窄段内可旋转；确实容纳不下时明确报错，需提高阈值或增大物理尺寸，不静默漏标。图例与堆叠顺序一致，单栏图例在下方、双栏在右侧。 |

类别组成路由参数 `merge_below_pct` 默认为 null，保持所有类别；图形工具缺省为 2%，将每个运行中均低于该阈值的类别合并为「其他（各条件均 <2%）」并在 summary/warnings 列出名称。此为**经验默认值，仅用于呈现**；未归类和合并组置于堆叠末端并用中性灰。其余按跨运行平均值降序，色板用尽后用纹理区分复用颜色。

### 投稿样式、语言和图注

所有模板 `parameters.language` 默认 `"en"`，可选 `"zh"`。坐标轴和内置说明随之切换；用户类别和运行名不悄悄机翻。可传 `label_map:{"吡嗪类":"Pyrazines","脂肪酸":"Fatty acids"}`，仅用于显示，inline 原类别保留。英文模式下未映射的中文类别保留原文，MCP `warnings` 和 SVG 的 `data-ms-warnings`/`desc` 明示 `Missing label_map: 类别`；内置“未归类”和合并组有固定双语标签。

`parameters.journal_id` 优先，其次文档 canvas 的期刊预设，最后 nature-single；从 `presets/journals.json` 取最终印刷尺寸下的 font_family、base_font_pt、line_width_pt。单/双栏都保留预设字号，不按图宽缩字；刻度朝内。图表默认没有顶部标题；已有 chart.title 作为第一条图注。画布尺寸由 `figure_create` 决定（例如 Nature 单栏 89 mm、双栏 183 mm）；选择 journal_id 不暗改现有画布。

组成图的百分比段值在单栏显示为整数、双栏显示到一位小数（均为显示四舍五入，不改数据或阈值判断）；这是为保留印刷字号的呈现约定。图宽不足以放入所请求的全部段值时明确报错。

`result.figure_notes`、`result.report_rule.rule_label` 和调用方 `parameters.figure_notes` 均作为图注逐行排版、自动折行，重复句子去重。组成后端另提供固定双语模板生成的 `figure_notes_en`（工作台逐峰复核表来源亦同步生成对应复核口径英文图注 `reviewed_notes_en`）；默认英文模式使用英文版本，中文模式保留中文 `figure_notes`。两者均打印百分比来源/分母（区分 `of_total` 占全部积分面积与 `renormalized` 保留峰重归一化为 100%）、真实规则、逐运行 kept share、未归类面积份额与已归类覆盖率（存在未归类面积时明示类别分布仅反映已归类部分），以及未验证 SI 的明确警告；不把 skip_rule 误写成通过 SI 阈值。用户原文、规则标签和无法对应固定英文模板的来源警告不机翻。百分比科学提醒始终保留，图形层只展示规则，不执行 SI/top-N 分析筛选。

`parameters.title`、`x_label`、`y_label` 可编辑标题图注和轴标签，也兼容直接图表的 `characterization.title/y_label/x_label`。组成图轴标签用所提供的条件名及单位，例如 `HTL temperature (°C)`。已归一的多运行叠图显示 `Relative TIC (offset)`；单曲线不打印垂直偏移句。杆谱/镜像图支持 `run_label`、`rt_min`、`background_window`（明确窗口字符串）、`query_name`、`library_name`、`library_record_id`、`library_score`、`score_scale`；英文默认、`language:zh` 切换内置措辞。从 gcms/spectrum 结果自动提取 RT、SHA 和实际背景扫描时间窗；没有运行名时以 SHA 标记而不猜文件名。镜像明确向上为查询、向下为候选参考；缺失记录或量表写 not supplied，不编造。匹配分数绝不当作 NIST SI。

TIC 和杆谱均支持 `x_range:[min,max]`，优先于自动取景；裁剪不会改变原始 inline 表格、归一分母或 TIC 全局偏移基准。杆谱/镜像在正负谱各自归一后，以任一谱达到基峰 0.1% 的点和固定标签共同确定范围，加 2.5% 余量并取整到友好边界/刻度。这是**经验显示阈值，不是 LOD 或去噪**；范围内的弱峰仍画出，范围外的点仍保留在原表。发生裁剪时，双语图注打印最终范围、自动/用户来源、阈值（自动时）和范围外点数；两侧范围始终共用。

杆谱 `peak_labels:[{x,label,down?:false}]` 固定实际 m/z 的标签，`down:true` 指参考谱；额外添加到 top-N 标签，不挤掉各侧基峰。标签必须对应该侧真实非零峰；无匹配时报错，不标到邻峰。自动范围包含固定峰；显式 x_range 外的标签遵从用户裁剪不显示。近邻 m/z 标签按最终字号留空并逐级错开，保留所有已请求标签，空间不足时要求增加图高，不静默删基峰或固定标签。`top_n:0` 仍可关闭自动标签，固定标签独立保留。TIC 的标注只显示范围内峰，带引线并避让；编号表放在图注区。`normalization_note` 接受明确字符串；传 true 时，TIC 说明保留原始强度及垂直偏移，杆谱说明各侧基峰独立归一为 100%，不隐式归一 TIC。

偏移比例 0.35、类别图合并阈值 2%、标签数 6、显示上限 20、间距、段值显示精度及 4 mm 页边距均为**经验呈现默认值**，不代表仪器或期刊硬性规则；字体与线宽取期刊预设。无法容纳的标签会明确报错，需调整物理尺寸、阈值或 top_n。镜像不改变匹配分数。参考依据见 [科学与显示依据](../references/ms/figures.md)。

类别图默认使用现有 Paul Tol Muted 色板的九个彩色值，用尽后为复用色叠加纹理。任何色板中的中性/近中性色（8 位 RGB 最大与最小通道差 ≤24，经验呈现边界）均从真实类别颜色中排除；全灰色板退回 Okabe–Ito 七个彩色值。可显式覆盖 palette_id；未归类固定 #777777，展示合并组固定 #B8B8B8，两者不消耗真实类别色序。“含氮杂环（其他）”等真实类别照常用彩色，不能仅凭含“其他”就用灰色。图例色块与柱段共用最终颜色/纹理。阈值合并名称会保留在结果警告中。

报告规则图注分两条：用户 rule_label 原文只打印一次，解析后的 SI 尺度、面积门槛和 top-N/并列规则另打印一次。中文相同 SI 跳过警告合并列出所有相关运行，重复积分警告合并保留各运行组数；逐运行 kept share 保留。详细原始 warnings 不变。旧项目中已经保存的自定义图注原文不会被重写，需从分析结果重新建图以更新图注措辞。

渲染实现在 `app/chart-render.js`，只按显式 technique 选择 MS 分支，旧图仍走原渲染器。浏览器预览与 bridge 均加载此适配器，再调用 canonical `FigRender.toSVG` 和原 SVG/PDF/PNG 导出链路。在查看器界面中，当画布恰好选中单张图表（如刚从质谱工作台或批量 TIC 插入的图表）打开「导出图像」对话框时，导出范围默认设为「仅选中的图表或图组」并显示可读图表标题与文件名；未选中、多选或选中普通面板时仍默认导出整个画布，且可随时一键切换。

类别合并后的峰表/route 原始结果仍保留每一输入行；面积汇总不代表物质质量、浓度或化学鉴定结论。

## gcms/composition（合同 4）

```json
{"runs":[{"run_label":"HTL-300-oil","condition":300,"condition_unit":"°C","peaks":[{"area":30,"area_pct":null,"category":"吡嗪类"},{"area":70,"area_pct":null,"category":""}]}],"parameters":{"basis":"area_pct_computed","unassigned_label":"未归类","merge_below_pct":null}}
```

输出固定包含 `categories`、`table:[{category,values:{run_label:value}}]`、`chart_rows:[[bar_key,category,value]]`、`bars`、`totals`、`warnings`、`summary`。**bar_key 默认是 run_label，已不再是 condition**；条件、`condition_unit`、可选 `condition_label` 留在 totals/bars 元数据。每个 run_label 必须唯一；相同显示条件的多个运行默认是分别标注运行名的独立柱，绝不把百分比相加。无 condition 时用 run_label。不按 RT、名称或分子式跨运行对齐。

`parameters.replicate_mode` 默认 `"separate"`；只有显式 `"mean"` 才按相同 condition + condition_unit 分组，对**各运行先计算的类别值等权平均**，不按总面积加权。`table`、`totals` 和 kept share 仍逐运行保留；`bars` 提供 key、label、condition/unit/label、run_labels、n、各类别 sd。SD 是样本标准差（分母 n−1），n=1 时为 null，图注显示 NA；图注逐类别打印 mean +/- SD 和 n。合并类别后从逐运行合并值重新算 SD，不能把 SD 相加。`"sum"` 和其他模式在预检/执行均拒绝。直接显式表格须由调用方把运行身份放在 x 列，不能用相同的条件文字冒充多个运行。

三个 basis 的含义：

- `area_pct_reported`：按文件 `area_pct` 求和。任一运行全部缺失（包括空表）时，预检和执行均阻断整个请求，点名运行并提示显式改用 `area_pct_computed`；部分缺失时 `missing_rows:{run_label:[原表行号]}`、warnings、figure_notes 同时列明，仍保留 totals.missing_value_rows 兼容字段。缺失检查基于筛选前全部输入行，不被 top-N 隐藏；不会用 area 或预计算值补齐，也不重归一。
- `area_pct_computed`（**经验默认值**）：每个运行内按 `area / Σ有效area × 100` 计算，再按类别求和；不信任可能过期的 `area_pct_computed` 字段。分母包含未归类和其他/外源，不能把它们悄悄去掉。
- `area`：原始 area 按类别求和，保留面积尺度；百分比合计字段为 null。

`totals[run_label]` 含 total、area、percent_sum、sum_to_100、missing_value_rows、uncategorized_rows、exogenous_categories、peak_count、condition、condition_unit。百分比合计容差 1 个百分点为**经验默认值**（仅用于提示舍入/缺项，不证明定量正确）；不在 100±1、总面积为零、缺失数值/类别以及用户已标注的“其他/外源”均告警，原类别保留。负数、非有限值和重复 run_label 拒绝。

这是确定性的已导入峰表求和，不重新寻峰/积分；请求带 `validate:true` 可只验证形状与参数，返回 valid 和 summary。计算默认直接返回合同 4 的结果，调用方应在 UI 核对 basis 和类别列后再提交。面积百分比**不等于质量分数或浓度**，没有响应因子校准。组成图不表明库检索候选已被鉴定。

### 显式报告规则（polish1）

`parameters.report_rule` 可省略或为 null，保持原有不过滤行为；显式 `{}` 也不筛选，百分比缺省为 `of_total`。没有隐藏的 SI=75 或 top-50 默认值：

```json
{"report_rule":{"min_similarity":75,"similarity_scale":"0-100","top_n_by_area":50,"min_area_pct":null,"percent_basis":"of_total","rule_label":"课题组选择：SI≥75，面积前50","on_missing_similarity":"error"}}
```

所有键可省略。`min_similarity`、`min_area_pct` 缺省 null，分别为包含等号的下限；`top_n_by_area` 缺省 null，否则须为正整数；`similarity_scale` 缺省 `0-100`，表示阈值单位，输入 run 可各自为 `0-1`、`0-100` 或 `0-999`，不把分数解释为鉴定概率。`percent_basis` 仅支持 `of_total`（缺省）与 `renormalized`；`rule_label` 只补充显示，不改变真实规则。`basis=area` 与 report_rule 的百分比契约不兼容，明确报错；应改为两个面积百分比 basis 之一。

固定顺序：**相似度筛选 → min_area_pct → 按原始 area 取 top-N（相同面积按 RT 升序，RT 缺失排后，再按输入顺序）→ 百分比分母处理 → 类别求和 → merge_below_pct**。若原始 area 不完整，top-N 统一按当前 basis 的全部面积百分比排序并告警，不混用面积与百分比数值。min_area_pct 在筛选前的全部面积百分比上判断，不随前一步筛掉的峰重算。保留未归类/外源类别，重复 RT 不自动去重；top-N 可能将拆分峰重复计数，必须提示。

`of_total` 保持全部积分面积为分母，保留峰合计可小于 100%，不会因此报“百分比不在 100±1”错误；`renormalized` 仅将有效保留峰归一到 100%。无有效保留面积时返回零并告警，不虚构 100%。`area_pct_reported` 先保留源百分比，缺失值不补算；`renormalized` 再除以保留百分比和；全部源百分比不接近 100% 仍告警。`kept_share_of_total` 优先用保留原始 area / 全部有效 area；报告百分比模式中，原始 area 不完整或总面积为零时采用保留报告百分比和，原始 area 不完整另行告警。因此保留份额与有舍入/缺失的报告百分比合计可能略有差异。

运行缺相似度列且设置 min_similarity：预检和执行均以含 run_label 的 ValueError **阻断整个请求**，不返回貌似成功的部分统计。只有显式 `on_missing_similarity:"skip_rule"` 才跳过该运行的相似度步骤（其余规则继续），warnings 与 figure_notes 均写出“未验证 SI 合格”。相似度列存在但某行为空，该峰按 missing_similarity 排除；全空列仍逐峰排除，不能通过 skip_rule 假装合格。导入/尺度推断规则见 [科学依据和表头证据](../references/ms/reporting.md)。

结果新增：

- `report_rule`：解析后的全部规则及 `resolved_similarity_scales:{run_label:scale}`，未设置为 null；summary.parameters 也保留规则。
- `excluded_peaks:[{run_label,row,rt_min,name,area_pct,reasons}]`：每个排除峰一条，area_pct 是筛选前、当前 basis 的全部面积占比；reasons 记录按执行顺序首次排除的原因（similarity_below、missing_similarity、below_min_area_pct、outside_top_n），不把未执行的后续步骤冒充排除理由。
- `kept_share_of_total:{run_label:pct}`：各运行保留面积份额，不是跨运行汇总。
- `figure_notes`：中文规则、百分比基准、逐运行保留份额、歧义/跳过警告、area % 不等于质量分数。绘图调用方应逐句打印，不删去缺 SI 警告。
- `totals` 增加 input_peak_count、of_total_percent_sum、renormalized_percent_sum；peak_count 是保留峰数，area 仍是全部输入有效面积。类别合并不改变上述分母或总和。

用户标注工作簿没有 SI，因此可选择 `{top_n_by_area:50,percent_basis:"of_total"}`，不能声称同时执行了 SI≥75。不同论文使用 quality>40%、similarity>75%、>90% 或 NIST score≥600，**无可通用套用的统一阈值**，详见上述来源页。

## 三条联动路由（合同 6）

均需 `confirmed:true`；否则只回显待确认参数，不加载数据或执行分析。成功结果的 `summary.steps` 保留每一步原始 summary；一步失败即返回具体错误，不伪造部分成功。经由现有 Python 路由调用模块函数，不发 HTTP。

`link/gcms-library`：

```json
{"sha256":"<扫描缓存sha>","rt_min":5.439,"parameters":{"apex_scans":2},"library_sha256":"<谱库sha>","match":{"top":5,"mode":"similarity","ion_tol_da":0.5},"confirmed":true}
```

rt_min 与 peak_id 二选一；template/parameters 原样送 gcms/spectrum。`library_sha256` 与 `library:{path|text,format?}` 二选一，后者调用既有 library/load。match 支持 chem/library/match 的全部评分选项：top、mode、ri、ri_tol、ion_tol_da、group_duplicates、prefilter_k、exhaustive、approximate，以及条件记录 ionization；由直接/批量入口共用的选项表校验，未知选项仍报错。默认 `approximate:false` 对全部合格记录精确评分，有限 K 不是默认；`exhaustive:true` 可显式选择逐记录诊断路径，并优先于 approximate。只有显式 approximate=true 的有限 K 检索可能改变全局排名。结果 `{spectrum,match,library?,summary}`，不把候选写成鉴定结论。

`link/hrms-formula`：

```json
{"spectrum":{"mz":[47.04914,48.05249,500],"intensity":[100,2.2,1000000],"centroided":true,"polarity":1,"parameters":{"snr_min":0}},"peak_index":0,"envelope_peak_indices":[0,1],"search":{"charge":1,"adducts":["[M+H]+"],"tolerance_ppm":3,"elements":{"C":[0,20],"H":[0,40],"O":[0,10]}},"confirmed":true}
```

spectrum 是原 hrms/peaks 请求（可使用 sha256 + scan_index/rt_window）。必须显式选 peak_index 和 search.charge；所选 m/z 仅是用户指定的单同位素假设。`envelope_peak_indices` 是**本次 hrms/peaks 输出峰表**的0基索引（非原始轮廓采样索引），须非空、互异、有效且包含 peak_index；只把这些峰送入同位素评分。也可改用 `cluster_id:"iso-1"`，必须来自相同输入与参数的峰表、包含所选峰且电荷与 search.charge 一致；保留簇的 mono/歧义信息。

未提供这两者时采用保守策略：主结果 formula **省略同位素评分**（isotope_similarity=null，使用质量/规则权重0.5/0.5），即使只检测到一个簇也不自动选定，绝不使用全谱。结果增加 `envelope:{source,automatic:false,cluster_id,peak_indices,peaks_used,isotope_scoring,reason}`，并在主结果和联动 summary 的 isotope_evidence 中保留同样证据与中文告警。

未选包络时，所有包含所选峰的簇及其每个 monoisotopic_candidate 分别返回在 `formula_hypotheses`；显式 cluster_id 时也分别返回该簇的 mono 假设。每项含 cluster_id、charge、monoisotopic_mz、missing_leading、peak_indices、ambiguous、ambiguous_link、isotope_evidence、formula、reason，不跨假设排名或自动采纳首项。假设的 isotope_evidence.automatic=true 表示按包含所选峰自动枚举，reason 说明并未选定包络；缺少匹配加合物时 isotope_scoring=false，实际使用峰为空。显式索引表示用户已选择包络，不再推断簇。簇假设评分仅使用该簇成员，不是全谱；缺失 mono 按预测质量假设搜索，不捏造观测峰。主结果仍只对应显式 peak_index 的 m/z 与 search.charge。

`search.adducts` 可显式列出不同电荷的加合物，例如 `["[M+H]+","[M+2H]2+"]`，联动按每个假设的电荷分别筛选后调用 formula.search；主结果须至少有一个匹配 search.charge 的加合物。没有匹配加合物的簇假设仍返回，但 formula=null 并说明未搜索，不猜加合物。search 的其余参数遵循 chem/formula-search，禁止覆盖 mz、sha256、isotopes_observed。完整结果 `{peaks,selected_peak,formula,envelope,formula_hypotheses,summary}`；所有 formula 仍是候选。评分的缺失/额外峰规则见 [HRMS 文档](hrms.md#分子式联动与包络评分)。

`link/online-label`：

```json
{"channels":{"data":{"time":[0,1],"time_unit":"s","channels":{"28":[80,60],"29":[20,40]},"channel_units":{"28":"A","29":"A"}}},"label":{"species":"CO","tracer":"13C"},"corrections_confirmed":true,"confirmed":true}
```

channels 是 online/channels 请求，输入必须已由用户完成背景、响应与碎片干扰校正；corrections_confirmed 只是用户声明，不证明校正正确。时间序列须显式对齐公共时间网格；逐时间点调用 labeling.gas_enrichment，不把数组直接传给标量接口。负背景残差、缺主要通道等沿用原气体模型的错误；不自动截负/凑通道。结果 `{channels,labeling:{time_s,results,summary},summary}`；results 每项保留气体模型的原始 summary，返回重同位素总原子分数，仍包含示踪元素天然丰度，不是 excess enrichment。

## 通用 MCP 入口

`figure_ms_analyze`：`{"route":"gcms/composition","body":{...}}` → `{ok,result}`。仅允许 `ms.discover()` 后实际出现在 `ms.ROUTES` 中的名字；使用 `FIGPATHS.data_dir()`，未知路由/缺缓存/参数错误不绕过正常错误返回。它也能调用其他工人集成后自动发现的路由，无需另写名单。
