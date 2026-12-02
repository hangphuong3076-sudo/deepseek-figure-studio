# GC-MS 液相产物与分解产物分析

本模块提供导入后本地分析；HTTP 前缀为 `POST /api/ms/gcms/`。适用于催化、CO2RR 液相产物和电解液分解产物的色谱筛查、内标定量和保留指数计算；不内置谱库，不自动声称化学身份，也不由面积百分比推导摩尔分数或法拉第效率。

## 数据与导入

`andi_cdf` 读取 classic NetCDF CDF1/CDF2 的 ANDI-MS 扫描变量：`scan_index`、`point_count`、`mass_values`、`intensity_values`、`scan_acquisition_time`，应用各变量 `scale_factor` 后再加 `add_offset`。按 `scan_index` 切片，允许未引用间隙和空扫描，拒绝越界、重叠、缺失值、不完整扫描字段、负强度及不能确认的质量/时间单位。时间单位支持秒、分钟、毫秒及代码列出的英文单复数形式；扫描缓存统一为分钟，原 TIC 块保留文件时间单位与存储强度，新增 BPC 块。极性和 `experiment_type` 从全局属性或同名字符变量读取；缺失极性记 0，未知质心状态保守记 false 并警告。仅有原有 `total_intensity`/时间的文件仍保留 TIC，但不能得到 EIC/BPC/峰质谱。

E1947 是二维色谱协议，E2077 是质谱协议；没有质量数组的二维 E1947 文件不能恢复不存在的全扫描。本轮不声称实现所有 `ordinate_values` 型二维 AIA 布局、CDF5 或 NetCDF4/HDF5。[来源与边界](../references/ms/gcms.md)

`agilent_chemstation_d` 支持现有 ChemStation `GC / MS Data File` 签名的 `data.ms` 和包含它的 `.D.zip`，保留存储 TIC，新增 BPC 和完整扫描数组。m/z 保留 0.05 Da 存储精度，不自动归并整数质量；强度解码采用公开文档的二位指数和十四位尾数。`acquisition.tic_agreement` 返回解码求和相对存储 TIC 的最大/中位差。未知极性和质心状态不猜测。ZIP 路径/大小/压缩比沿用原有安全读取器。

读者附加 `ms_scans` 的七个标准 NumPy 数组，由现有 `store.capture` 写入 `ms_cache/<sha256>.npz` 后以 `ms_store` 摘要替换。分析请求使用导入结果的 `dataset.ms_store.sha256`，不接受本地任意路径或每次上传整批扫描。

## 模板与确认

所有分析路由都接受 `template`、`parameters`、`confirmed`；默认模板 `gcms-product-screen`。不传 `confirmed:true` 时仅返回 `requires_confirmation:true` 和完整解析参数，不进行分析。应先调用 `validate`，在 UI 展示导入警告和全部参数后让用户确认，再用同一参数提交。该确认是产品参数复核，不是仪器参数推断。

下表的数值选择均为 **经验默认值 (empirical defaults)**，不是药典要求或经过本仪器验证的设置；每份 `summary.defaults_basis` 都明确标注。

| 参数 | gcms-product-screen | 含义 |
| --- | --- | --- |
| `kind`, `ions` | `tic`, `[]` | tic/bpc/eic；多个离子窗口取并集后求和，交叉窗口不重复计数 |
| `tolerance`, `tolerance_unit` | `0.5`, `Da` | m/z ± 容差；ppm 半窗为目标 m/z × ppm × 10⁻⁶ |
| `smooth_window`, `smooth_order` | `7`, `2` | SG，奇数扫描窗口，`mode=interp`；窗口 0 禁用 |
| `baseline_method` | `als` | 非对称最小二乘；`none` 表示不扣基线 |
| `baseline_lambda`, `baseline_p`, `baseline_iterations` | `10000000`, `0.001`, `10` | ALS 二阶差分惩罚、正残差权重、迭代次数 |
| `min_snr`, `min_prominence` | `5`, `0` | 峰高与 prominence 均须达到 max(min_prominence, min_snr×σ, 浮点下限) |
| `min_distance_min` | `0` | 默认不额外抑制已通过显著度门槛的局部极大值；显式设置正值时近峰保留较高者 |
| `boundary_fraction` | `0.01` | 从峰顶向两侧搜索至 max(峰高×该比例, σ)，相邻峰不跨谷底 |
| `noise_range_min` | `null` | 用户无峰噪声区间 `[起点,终点]`，至少 3 扫描；null 使用全曲线差分 |
| `apex_scans` | `2` | 平均峰顶 ±2 扫描，限制在检测峰起止内 |
| `background_scans`, `background_gap_scans` | `3`, `2` | 起止外两侧各取 3 扫描，与峰边界之间跳过 2 扫描；到文件边缘自动裁短 |
| `query_mode` | `auto` | 从所选前景/背景扫描的质量网格决定 nominal/exact，证据回显 |
| `spectrum_bin_da` | `0.1`（旧参数解析值） | 只有请求明确提供时才覆盖 query_mode；1 Da 箱中心为整数，其余沿用 round(m/z/bin)×bin |
| `spectrum_min_rel` | `0.001` | 剔除低于净谱基峰 0.1% 的正残差；经验默认值，0 禁用，非检出限 |
| `centroid_confirmed` | `false` | 仅在仪器记录确认已经质心化而文件头未知时设 true；不执行质心化 |
| `alignment_axis`, `alignment_tolerance` | `rt`, `0.1` | rt 单位 min，ri 单位指数；切换 ri 必须由用户另选合适容差 |
| `ri_method` | `programmed` | 程序升温 van den Dool–Kratz；`isothermal` 为 Kovats，须给死时间 |
| `max_points`, `max_peaks` | `2000`, `200` | 色谱/质谱点上限与表分页大小；分别允许 4–10000、1–1000 |
| `rt_tolerance_min` | `0.05` | 单运行参考比较的 RT 半窗，单位 min；经验默认值 |

`gcms-istd-quant` 继承上述设置，仅将 `kind` 改为 `eic`；`ions:[]` 刻意留空，必须由用户选择定量离子、内标、浓度单位和实测响应因子。`gcms-ri-calibration` 继承筛查设置，仅将 `min_snr` 改为 `10`；烷烃碳数/RT 和温度模式不自动填写。未知参数名、非法窗口、NaN、负容差均拒绝。

SG 和 ALS 按扫描序号工作；扫描间隔不均匀时警告，但宽度与积分仍用实际 RT。ALS 默认 λ 在固定种子合成测试中避开了较小 λ 导致的宽基线假峰；真实宽峰、强基线弯曲和不同采样率仍需人工复核，默认值不保证通用。

## 通用响应

现有 HTTP 分发器封装成功响应为 `{"ok":true,"result":{...}}`。下文示例只列 `result`；参数错误由 HTTP 返回 4xx。每份成功结果（包括确认预览和验证）均包含：

```json
{"summary":{"template":"gcms-product-screen","parameters":{"kind":"tic","request":{"sha256":"<64位小写摘要>"}},"engine_version":"gcms/1.1.0","counts":{"scans":2001},"warnings":[],"defaults_basis":"所有工作流阈值、窗口、容差与图表上限均为经验默认值 (empirical defaults)，需用户确认","timings":{"total_s":0.02}}}
```

`summary.parameters` 实际返回表中全部解析参数，并在 `request` 中保留本次路由的输入（标样、校准值、样本清单等），使一次批次只有一套参数；不是仅返回示例中的 kind。`total_s` 包括路由内加载和计算，不包括 HTTP 传输和 JSON 序列化。`warnings` 同步到 summary；每峰的局部警告保留在峰记录里。

### gcms/validate

```json
{"sha256":"<sha>","template":"gcms-product-screen","operation":"peaks","parameters":{"kind":"eic","ions":[43,57],"tolerance":0.5,"tolerance_unit":"Da"}}
```

返回 `{"valid":true,"errors":[],"warnings":[],"scan_count":2001,"point_count":6003,"mass_range":[43,91],"rt_range_min":[0,10],"polarities":[1],"centroided":true,"units":{"rt":"min","mass":"m/z"},"requires_confirmation":true,"summary":{...}}`。

检查时间递增、扫描数、MS1、质量范围、空扫描、极性、轮廓/质心状态、平滑窗口和 EIC 离子。`operation` 可取 chromatogram/peaks/spectrum/ri/quant/series/compare-reference；spectrum 要求质心状态确认；ri 需 `alkanes` 和等温时的 `dead_time_min`；quant 需下文 `quantification` 的模式与关键字段；series 的 RI 预检可用当前样本的 `alkanes`，实际执行逐样本校验。缓存缺失返回 404，结构问题明确报错，不伪造 valid。

预检不做滤波、峰检测或模型拟合；只读已有缓存和数组元数据/范围（首次缓存加载仍执行共享 store 的完整数组验证与排序，非字面零 CPU）。它无法从当前缓存恢复柱相、温度程序及导入时的全部元数据警告，UI 必须同时展示原 `dataset.acquisition`/`dataset.warnings`。

### gcms/chromatogram

```json
{"sha256":"<sha>","confirmed":true,"parameters":{"kind":"eic","ions":[43,57,91],"tolerance":10,"tolerance_unit":"ppm"}}
```

返回 `{"kind":"eic","chart":{"columns":["rt_min","raw","smoothed","baseline","corrected"],"rows":[[1.2,100,99,10,90]],"decimated":false,"total_scans":2001},"warnings":[],"summary":{...}}`。tic 为扫描存储强度求和（可能与导入保留的仪器 TIC 有量化差），bpc 为每扫描最大强度，空扫描为零。轮廓扫描允许求点和，但不把它称为质量轴连续积分。

仅绘图预览降采样：通常保留各桶 raw/corrected 极值；上限 4–5 点只保留 raw 极值。计算始终使用全部扫描。该 chart 是预览，不应用于后续积分或声称全分辨率导出。

### gcms/peaks

```json
{"sha256":"<sha>","confirmed":true,"parameters":{"noise_range_min":[0.1,1.5]},"offset":0}
```

返回 `{"peaks":[{"id":0,"apex_index":600,"start_index":551,"end_index":649,"rt_min":3.0,"start_min":2.755,"end_min":3.245,"height":999.2,"area":199.81,"fwhm_min":0.1883,"snr":1460.2,"noise_sigma":0.6843,"tailing_usp":0.9998,"resolution_next":9.3,"warnings":[]}],"next_offset":null,"chart":{...},"area_unit":"输入强度×min","noise_sigma":0.6843,"noise_definition":"...","warnings":[],"summary":{...}}`。数字为示意；不要用示例边界或 resolution 代替实际返回值。`next_offset` 非 null 时使用相同 sha/template/parameters 加该 offset 取下一页；summary.counts.peaks 为全量数量。

峰高、峰顶、FWHM 与对称因子取平滑并扣基线后的色谱。面积对原始信号减基线后按实际分钟作带符号梯形积分，不裁掉噪声负值。边界碰到邻峰谷底或数据边缘仍高于阈值时标记截断/重叠；未找到两侧半高或 5% 高度交点返回 null，不用 prominence 宽度冒充绝对峰高宽度。

噪声 σ = 一阶差分的 MAD / (Φ⁻¹(0.75)×√2)，以独立白高斯噪声为统计参照；这是明确的经验估计器。S/N=平滑后基线校正峰高/原始噪声 σ，**不是**药典峰峰噪声的 S/N。噪声为零返回 snr:null 并提示。它不包含共洗脱、采样或基线模型误差；不要据此直接宣称 LOD。

`resolution_next = 1.18×(后峰 RT−本峰 RT)/(两峰 FWHM 之和)`；USP 形状因子 `tailing_usp=W(5%高)/(2×前半侧5%宽)`，不是另一种在 10% 高处的 b/a。定义引用 [USP 协调文本](../references/ms/gcms.md)。相同 m/z 严重共洗脱可能只检测一个峰；谷底分割不进行组分解卷积。

### gcms/spectrum

```json
{"sha256":"<sha>","confirmed":true,"peak_id":0,"parameters":{"apex_scans":2,"background_scans":3,"background_gap_scans":2,"query_mode":"auto"}}
```

或给 `rt_min:3.0`，与 `peak_id` 二选一。峰模式按相同参数重新检测取得峰起止，再平均峰顶 ±n 扫描；RT 模式选最近实测扫描，在同参数检出峰中找到包含该扫描的峰，使用其完整起止取得峰外背景。没有包含峰时使用局部窗口并明确警告可能扣除宽峰信号。`background_boundary_indices` 报告实际边界；RT 超出采集范围、没有任何背景或质心状态未确认时拒绝；一侧背景可用时允许仅用该侧，返回实际下标供复核。

```json
{"rt_min":3.0,"apex_index":600,"query_peaks":[[43.0,100.0],[57.0,50.0]],"centroided":true,"foreground_indices":[598,599,600,601,602],"background_indices":[543,544,545,655,656,657],"negative_bins_clipped":2,"omitted_points":0,"warnings":["质谱为扫描均值减侧翼背景均值，负值截为零；共洗脱组分未解卷积"],"summary":{...}}
```

`query_peaks` 的形状严格为 **`list[[m/z:number, intensity:number], ...]`**，按 m/z 升序，只含正净强度，可直接传给 codex-3 计划的 `library.match(query_peaks=result["query_peaks"], ...)`。前景和背景均按实际扫描数取平均，每扫描未出现的箱算零。超过 max_points 时仅保留最强离子并重新按 m/z 排序，`omitted_points` 报告截断；匹配调用方应检查该字段。返回质心状态来自缓存或用户 `centroid_confirmed:true` 的明确确认，不意味着本模块进行了质心化。

1.2.0 新增的 `query_mode` 不读取文件名、参考名称或候选分数。`auto` 检查本次所有
前景和背景扫描：≥95% 点距最近整数≤0.25 Da、≥90% 相邻点间距在 0.8–1.2 Da、
每扫描每整数箱至多一点且无空扫描，才解析为 `nominal`；其他情况为 `exact`。
这些是区分密集单位质量网格与精确/稀疏质心谱的保守**经验规则**，不是分辨率测定。
仅“距整数≤0.5”对所有实数都成立，不能单独用作判据；本规则另外约束网格间距与碰撞。
稀疏名义谱会保守回退 exact，用户核对采集信息后可明确选择 nominal。

`nominal` 先按 `[n−0.5,n+0.5)` 求和到整数 n，再分别取扫描均值、扣背景，
最后截负并应用残差阈值；不会先对细箱截负再累加，否则会累加噪声正偏。
`exact` 不自动量化质量，按相同实测 m/z 合并/取均值；不同质量不会因为近邻而自动合并。
精确质量漂移的对齐须用户明确选分箱宽度，本操作不做校准或质量轴解卷积。
显式 `spectrum_bin_da` 始终优先：1.0 解析为 nominal，其他正值解析为 exact 的显式网格。
旧非单位网格仍保留 round 的半箱规则。结果和 summary.parameters 都返回
`query_mode_resolved`、`query_mode_evidence`、实际 `spectrum_bin_da`（无分箱时 null）、
`spectrum_bin_source`（explicit/query_mode）。确认预览中的旧解析值 0.1 不是 auto 的有效箱宽；
调用方若希望 auto 生效，不应把默认参数整包中的 0.1 当作显式选择再传回。

`spectrum_min_rel=0.001` 在扣背景并截负后剔除 `0 < I < 0.001×max(I)` 的箱，
保留恰等于阈值的箱。依据是限制无穷小正残差进入 m/z³ I^0.6 加权范数和峰数；
0.1% 是公开的、可关闭的相对强度经验门槛，未经本仪器噪声标定，不称为统计噪声σ或 LOD。
阈值同样可能去掉弱诊断离子，需看 `unfiltered_query_peaks` 复核并可设 0 做敏感性比较。
`noise_threshold` 回显 method、相对阈值、实际强度阈值、基峰、删除箱数和删除强度和；
这些过滤不计入原有 `omitted_points`（该字段仍只指 max_points 截断）。原始质量和
完整强度始终保留在 SHA 对应只读扫描缓存，可通过 exact 模式和返回扫描下标追溯。

### gcms/integrate

```json
{"sha256":"<sha>","start_min":2.5,"end_min":3.5,"baseline":"linear","peak_id":0,"parameters":{"kind":"tic","smooth_window":7},"confirmed":true}
```

`baseline` 默认为 linear，可选 als/none；与请求中用于重算原检出峰的
`parameters.baseline_method` 分别回显，不改变原检测方法。边界须为采集范围内的
有限数、start<end、闭区间内至少 3 个实测扫描。`gcms/validate` 的
`operation:"integrate"` 检查这些条件，不做滤波或检测；原 peak_id 是否存在执行时再检查。
未确认仍只返回 requires_confirmation。peak_id 可省略，此时 original=null；提供时
返回同一参数重算的原峰，包括原面积/边界/警告，不限制用户新窗口必须覆盖原峰。

返回 `{peak,original,chart,baseline,area_unit,noise_definition,warnings,summary}`。
peak 含 gcms/peaks 的全部字段，另有 manual=true、bounds_source="user"、
baseline_method；id=null，不能覆盖原峰。起止为精确用户时间，非采样点时线性插值端点；
start_index/end_index 是窗内首末实测扫描，apex_index 始终是实测扫描。
chart 提供 rt/raw/baseline/corrected 数组，并保留相同 columns/rows 格式与 smoothed，
窗口内不降采样。linear 连接原始信号在两个用户端点的插值强度；ALS 使用整运行平滑曲线
及相同 λ/p/迭代数拟合，避免局部窗口截断改变基线；none 为零基线。
面积为窗内原始信号减基线的带符号梯形积分，单位输入强度×min。

峰顶/峰高、FWHM、5% 拖尾因子沿用平滑校正曲线的同一计算；噪声沿用全运行或
noise_range_min 的一阶差分 MAD 定义。resolution_next 使用窗口右侧第一个检出峰，
任一半高宽不可得时为 null，避免将原峰因人工基线产生的小位移误当成“下一个峰”。
窗口含多个检出峰会警告面积是整个窗口的总净面积；不做单组分面积分配或共洗脱解卷积。
缓存与检出结果均不写回，UI 应并列保留 original 与 manual，用户复核后选择。

### gcms/compare-reference

```json
{"sha256":"<sha>","confirmed":true,"reference_peaks":[{"rt_min":3.02,"area":1200,"height":100,"name":"用户导出候选"}],"parameters":{"rt_tolerance_min":0.05}}
```

使用同一 TIC 检测/积分流程，全量峰参与比较，不受 max_peaks 分页限制。容差内先
最大化一对一匹配数量，再最小化总绝对 ΔRT；同一引擎峰不能重复满足两条参考。
返回 `matches`（每行包含 reference_index/reference/engine_peak 或 null/
delta_rt_min/area_ratio/height_ratio/engine_candidates_within_tolerance）、
`unmatched_reference`、`unmatched_engine`、`statistics` 和通用 summary。
`statistics` 包括匹配率、带符号及绝对 ΔRT、面积比和峰高比分布的
n/median/q1/q3/iqr/min/max；无有效值为 null。比值方向始终 **引擎/参考**，
参考面积/峰高缺失或为零时相应比值为 null。不会拟合换算因子或改变参考数值。
参考名称标为「GCMSsolution NIST 检索结果（用户导出）」；RT 相符不等于同物质。

1.1.0 的两项修正有独立合成依据：去掉默认 0.03 min 距离过滤，以免删除间隔
0.02 min、σ=0.003 min 的两个已分离局部峰；显式设置的间距仍尊重。RT 提谱改用
完整检测峰的外侧背景，避免宽峰被自己的近峰顶扫描扣除。宽高斯峰合成回归中，
原局部窗口净强度小于 40，峰外背景后大于 980（真值 1000，含五扫描平均）。
没有调整 SG、ALS、显著度或边界比例以追随 GCMSsolution；未实现共洗脱解卷积。

### gcms/ri

```json
{"template":"gcms-ri-calibration","confirmed":true,"rt_min":[2,3,4,8],"alkanes":[{"carbon":8,"rt_min":2},{"carbon":9,"rt_min":4},{"carbon":10,"rt_min":7}],"parameters":{"ri_method":"programmed"}}
```

返回 `{"rt_min":[2,3,4,8],"ri":[800,850,900,null],"method":"programmed","warnings":["部分峰不在标样范围内，RI 返回 null，不外推",...],"summary":{...}}`。不要求 sha，输入小型 RT 数组。正构烷烃须为用户在可比较条件下实测，碳数连续递增，时间严格递增。程序升温使用两侧邻烷烃的线性时间内插；等温设置 `ri_method:isothermal` 并传 `dead_time_min`，对每个 RT 减死时间后作对数内插，调整后必须为正。超出烷烃包围范围返回 null，不外推。[NIST 定义与适用性](../references/ms/gcms.md)

### gcms/quant

面积百分比：

```json
{"confirmed":true,"quantification":{"mode":"area_percent","areas":[1,3]}}
```

返回 `{"area_percent":[25,75],"warnings":["面积百分比不是摩尔分数、质量分数或法拉第效率；不同化合物响应不同"],"summary":{...}}`。调用方先从 peaks 选择一致积分方式的面积，不默认混入溶剂、内标或未知峰。

内标响应因子：

```json
{"template":"gcms-istd-quant","confirmed":true,"quantification":{"mode":"istd","areas":[20,40],"istd_area":10,"istd_concentration":5,"response_factor":2,"concentration_unit":"mmol/L"}}
```

返回 `{"concentration":[5,10],"concentration_unit":"mmol/L","response_factor_definition":"RF=(A分析物/C分析物)/(A内标/C内标)","warnings":["内标响应因子由用户标样确定；未包含稀释、回收率与系统误差"],"summary":{...}}`。计算 C=A/A内标×C内标/RF。明确用户 RF 的方向，禁止把其倒数误填；不同分析物响应不同，应分别传其对应 RF。这里一次请求的 areas 使用同一个 RF。

多点校准：

```json
{"confirmed":true,"quantification":{"mode":"calibration","model":"linear","concentrations":[0,1,2,3,4,5],"responses":[3.1,4.9,7,9,10.9,13.1],"unknown_responses":[7],"response_sigma":0.2,"concentration_unit":"mmol/L"}}
```

返回 `{"model":"linear","slope":2,"intercept":3,"r_squared":0.99943,"residual_sigma":0.1,"response_sigma":0.2,"sigma_source":"user_supplied","lod":0.33,"loq":1,"fitted":[3,5,7,9,11,13],"residuals":[0.1,-0.1,0,0,-0.1,0.1],"concentration":[2],"concentration_unit":"mmol/L","warnings":[...],"summary":{...}}`，浮点值仅展示舍入。

`model:origin` 为强制过原点 y=slope×C；linear 为普通最小二乘 y=slope×C+intercept，均不加权。至少三个点、至少两个不同非负浓度；少于五个浓度水平会提示 ICH 的验证建议。R² 始终用中心化的 `1−SSE/Σ(y−均值)²`，过原点可为负，恒定响应则 null。`response_sigma` 不传时采用 `sqrt(SSE/(n−参数数))`；可以明确传入空白/低浓度验证获得的响应标准差。ICH σ/S 估计 LOD=3.3σ/slope、LOQ=10σ/slope，单位与浓度一致；结果明确要求低浓度实验验证，不能把完美拟合的零残差当作实际零检出限。未知样品在校准范围外警告，不裁剪负预测值。没有稀释/萃取回收率校正，也没有仪器间可迁移的默认 RF。[ICH 与内标定义](../references/ms/gcms.md)

### gcms/series

```json
{"confirmed":true,"parameters":{"alignment_axis":"rt","alignment_tolerance":0.1},"runs":[{"sample":"A","sha256":"<shaA>"},{"sample":"B","sha256":"<shaB>"}],"offset":0}
```

返回 `{"samples":["A","B"],"alignment_axis":"rt","aligned_peaks":[{"id":0,"reference":3.0,"present":[true,true],"areas":[199.8,201.1],"rt_min":[3.0,3.04],"peak_ids":[0,0]},{"id":1,"reference":6.05,"present":[true,false],"areas":[148.6,null],"rt_min":[6.05,null],"peak_ids":[1,null]}],"next_offset":null,"ambiguities":[],"sample_counts":[{"sample":"A","scans":2001,"peaks":2},{"sample":"B","scans":2001,"peaks":1}],"warnings":[...],"summary":{...}}`。

一批一个请求、一个 summary、一套参数，逐样本处理后输出一张对齐表。按输入样本顺序建立固定参考：同一样本先处理大面积峰，与容差内最近可用参考配对，每组每样本至多一个峰，不允许 RT 逐样本漂移链式扩大容差。多个可用组时在 `ambiguities` 记录，避免把相近 RT 等同于同物质。absent/null 表示未检出，不表示浓度为零或物质不存在。

可设 `alignment_axis:ri`，由用户明确提供指数容差（例如 5）及每个 run 的 `alkanes` 和等温时 `dead_time_min`；RI 未被标样覆盖时拒绝该批，不退回 RT。RT 不提供非线性漂移校正。`max_peaks` 与 offset 用于对齐行分页，所有样本仍使用全量检测峰计算。

## 二期真实数据评估（2026-12-02，仅汇总数值）

直接用 openpyxl 读取原始导出表，独立于产品导入器；标注版另行核对，RT、面积、
峰高均一致，但名称、分子式和分子量有少量人工修改，因此本次以原始导出的 NIST
候选字段为比较基准。每份缓存 8100 扫描、间隔 0.2 s。使用上表默认 TIC 参数，
RT 比较容差 0.05 min。无跨运行对齐或组分汇总。

| 运行温度 / °C | 参考峰 | 引擎峰 | 匹配 | 匹配率 | 未匹配参考 / 引擎 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 260 | 98 | 146 | 87 | 88.78% | 11 / 59 |
| 280 | 91 | 156 | 87 | 95.60% | 4 / 69 |
| 300 | 89 | 158 | 80 | 89.89% | 9 / 78 |
| 320 | 100 | 167 | 94 | 94.00% | 6 / 73 |
| 340 | 103 | 166 | 97 | 94.17% | 6 / 69 |

合计 445/481（92.52%）。匹配 ΔRT 中位数 −0.000333 min，q1/q3
−0.001333/0.000667 min，IQR 0.002000 min，范围 −0.019667 至 0.048667 min。
36 条未匹配参考中，22 条在 RT 容差内与别的参考竞争同一引擎峰，14 条落在已积分
区间但无足够近的独立峰顶；这支持共洗脱/肩峰未分离的解释，不等于其组分已经
确定。额外引擎峰不自动当作假阳性，因为参考导出表不是完整真值。去掉距离过滤
并未改变这五份数据的计数，剩余限制不能靠调小间距修复。

| 运行温度 / °C | 面积比中位数 [q1,q3] | 峰高比中位数 [q1,q3] |
| --- | --- | --- |
| 260 | 0.019385 [0.015132,0.029004] | 1.05577 [0.95860,1.21917] |
| 280 | 0.018787 [0.016303,0.026578] | 1.05867 [0.99794,1.23345] |
| 300 | 0.018154 [0.016186,0.024597] | 1.02649 [0.99420,1.14048] |
| 320 | 0.026999 [0.020813,0.038567] | 1.25443 [1.14744,1.49255] |
| 340 | 0.024858 [0.020949,0.031378] | 1.18017 [1.10361,1.39206] |

比值均为引擎/参考，面积分母为用户原值，尚未作单位换算。汇总面积比中位数
0.021707，IQR 0.013817；峰高比中位数 1.12229，IQR 0.27310。参考面积/引擎
counts·min 面积中位数 46.068，q1/q3=32.024/57.439，并非恒定比例。
峰高相差不超过 10% 的 174 对仅用于诊断，其该比值中位数 56.293，
q1/q3=50.855/61.472。结合峰高近同量级和参考有效峰宽，数据支持参考面积以秒
而引擎以分钟积分，即时间单位因子 60；不支持未乘步长的扫描和因子 300，也不
支持因子 1。**这是数据推断，不是已解码的厂商处理元数据**。即使换算为秒，
引擎/参考面积中位数仍为 1.3024，说明 ALS 基线、边界和重叠分割差异显著，
不能用一个拟合比例掩盖。未改变基线模型以逼近厂商结果；面积 % 不代表质量 %
或浓度。

8100 扫描缓存的路由计算中位数范围：chromatogram 0.0644–0.0727 s，peaks
0.0709–0.0746 s，spectrum（RT，含检测峰边界）0.0636–0.0776 s；每路由重复
3 次，含缓存查找与验证，不含 HTTP/JSON。共享 store 已有四项 LRU，首次加载约
0.083–0.103 s，重复约 0.0001 s，不是重复调用瓶颈，因此未请求修改 store.py。
这些数值是共享 Windows 主机测量，不是实时延迟承诺。谱库召回/速度另见
[chem.md](chem.md)。完整逐峰匹配、双向未匹配清单和谱图只保存在任务指定外部目录。

## 二期 UI 接入

先展示导入 TIC/BPC 与采集警告、扫描数、质量范围、单位、极性、质心状态和 ChemStation TIC 一致性；将模板参数表做成确认步骤，图中显示噪声区、基线、峰顶/起止和积分面积。切换提取离子时明确 Da/ppm、多个离子求和方式。峰表附 FWHM、S/N 定义、邻峰分离度、USP 因子和局部警告，允许用户用不同参数重算。

选峰打开平均/背景扣除质谱面板，标出前景与背景扫描、分箱宽度和截断数量；只将 query_peaks 发送给用户选择的谱库匹配，并显示候选/歧义而不是身份确认。RI 面板显示烷烃点、温度模式、死时间和包围范围；定量面板显示单位、内标 RF 方向、校准曲线/残差、LOD/LOQ 来源与外推提示；批次面板展示一张 present/absent/area 表以及对齐歧义。分析预览降采样不应直接成为全分辨率数据导出。

本轮未更改 UI、MCP tool schema 或共享扫描存储契约。想要的新增读取器：许可清楚、含逐扫描质量和强度的 Shimadzu GCMSsolution ASCII 或通用 RT+spectrum 文本；本次检索未找到能够同时核实格式与独立样本授权的候选，未凭空添加解析器。
