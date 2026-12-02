# 在线质谱：QMS、DEMS、TPD-MS

实现位于 `mcp/py/ms/online.py`，无需新增依赖。技术标识 `online_ms`。
分析给出指定候选物种在指定模型下的信号或定量结果，不构成物种鉴定。
来源、原始谱数值表和未验证项目见 [参考依据](../references/ms/online.md)。

## 读取与真实性

| reader | 支持范围 | 证据状态 |
|---|---|---|
| `pfeiffer_online` | QUADERA 分组 MID：每个质量有自己的 `Time / Time Relative [s] / Ion Current [A]`，上一行给质量 | **已用公开真实文件验证**，各通道时间与长度分别保留 |
| `pfeiffer_online` | PV MassSpec `Time Relative (sec)` + `28_amu` 等制表符列；品牌标识下单张 `Mass [amu] / Ion Current [A]` analog/bar 谱 | **按文档实现、未用真实文件验证**；PV 数据若无单位必须确认，单谱保持 spectrum block |
| `hiden_online` | MASsoft 7：scans/DataLength、Scan ID 设置块、Environment、Data、`Time,ms,<名称>...` | **已用公开真实文件验证**；以 ms 数值列为时间，以 Scan 的 Start/Stop 为实测质量，不根据气体标签猜测 |
| `hiden_online` | Hiden MASsoft / QGA / HPR 标识，显式时间单位及 `m/z ...` / `Mass ...` / `... amu` 列的保守表格子集 | **按文档实现、未用真实文件验证**；不声称覆盖 QGA/HPR 所有版本 |
| `srs_online` | SRS 软件标识 + 显式时间/质量列或单谱质量/信号表的文本子集 | **按文档实现、未用真实文件验证**；未找到许可可核实的真实公开 SRS 文本样本 |
| `generic_online_csv` | CSV 第一条非空行必须含一个带单位时间列、至少两个显式质量列，其余只能为温度/压力 | 用户表格协议，有合成验证；不接管品牌标识、数字裸表头、混入电压/电流等非质谱列的表格 |

MKS/Inficon 未找到可核实许可的真实 RGA 样本，**没有添加伪造的品牌专用读取器**。
它们可由用户另行导出上述通用 CSV；通用识别遇品牌头主动让出。
无质量标识的 `Ion current (A)` 单独一列不能确定 m/z，拒绝猜测。
支持 tab、`,`、`;` 分隔及非逗号分隔表中的十进制逗号。

每个 MID 质量通道一个 block，保留时间单位、原始强度单位、附带温度/总压列。
acquisition 记录原文 emission、dwell、detector、electron_energy、单位；缺失字段为空。
MASsoft 百分比 dwell 保持原文，不能将 `100%` 解释成 100 ms。
实际样本 MASsoft 气体标签与质量设置并不等同：Nitrogen=14、Oxygen=31.5、Argon=39.5、Carbon dioxide=43.5。
其中未导出强度单位，定量前必须让用户确认，不能自动标成 A 或取整质量数。

MID 采用 dataset blocks 保留有符号信号和独立时间轴；不伪装成同一时刻全扫描。
现有 `store.py` 的单个扫描时间、非负 intensity 合约不能无损表达这些信息，因此本轮不改共享缓存。
单谱导出为 spectrum block；不将单谱当作时间序列。

## 数据与返回合约

全部请求 `POST /api/ms/online/<name>`，HTTP 包装为 `{"ok":true,"result":{...}}`。
所有成功结果含 `summary`：

```json
{"template":"online/unmix","parameters":{},"engine_version":"online-ms/1.0.0","counts":{"points":3},"warnings":[],"timings":{"seconds":0.001}}
```

路由还记录请求规范 JSON 的 `input_sha256`、通道单位/检测器等 `input_metadata`。
数组不在 summary 重复，但请求摘要可关联留存的输入；科学控制参数全部回显。
任何路由可用合法的 `template` 选择下表工作流，此路由须属于模板步骤。
缺参/未知参数报中文 ValueError，阻止拼写错误变成静默默认。

下文 `D` 是完整可内联数据对象（JSON 示例中需用这个对象替换 `D`）：

```json
{"time":[0,1,2],"time_unit":"s","channels":{"28":[1e-9,2e-9,1e-9],"44":[2e-9,4e-9,2e-9]},"channel_units":{"28":"A","44":"A"},"detectors":{"28":"Faraday","44":"Faraday"}}
```

质量通道键为数值字符串，可为小数。公共时间必须严格单调、至少两点。
时间换算支持 `s/sec/ms/min/h`，输出公共时间为秒。
绝对时间可由用户显式转换成同一 epoch；系统不猜测时区、日期顺序或实验起点。

### online/validate

请求：`{"data":D,"species":["CO","CO2"],"condition_limit":1000000,"saturation_limits":{"28":1e-6}}`。
可选 `overrides` 为用户碎片矩阵。响应：`{"valid":true,"errors":[],"templates":{...},"summary":{...}}`。
可选 `calibration:{"mode":"gas","sensitivities":{"CO":0.001,"CO2":0.002},"output_unit":"mbar"}`，
或 `calibration:{"mode":"dems","K_star_C_per_mol":0.005,"n":2}` 预检标定；缺失标定警告，负灵敏度/K* 或缺电子数阻断。
检查通道存在、物种矩阵秩、单调时间、单位/检测器一致性、仪器 `data.saturated` 标志及用户饱和阈值。
单位缺失/不同或检测器混用阻断；检测器缺失警告；无饱和阈值明确声明没有执行饱和检查。
没有仅凭平台顶端形状猜测饱和。`condition_limit=1e6` 是**经验默认值**，不是科学可分离性阈值。

### online/channels

请求之一：`{"data":D}`，返回规范 `data`。
请求之二：`{"data":<导入的完整dataset>}`，返回 `series`（每个质量自己的 `time_s,signal,unit,detector`）。
可显式加 `target_time_s:[3,4,5]` 插值为公共 `data`；网格必须在**所有通道**实测范围内，拒绝外推。
请求之三：`{"sha256":"<64位源哈希>","windows":{"44":[43.5,44.5],"45":[44.5,45.5]}}`。
从共享 store.load 缓存按闭区间质量窗口求和。缓存时间不严格递增或单谱会阻断。
输出 `data,time_unit=s`；缓存本身不保存单位/检测器，用户必须另行补充，不能凭缓存猜测。
共享缓存只在此路由接受；其他步骤使用提取并确认过的 `data`。

同位素入口只提供处理后各同位素体窗口的通道信号，先通过 background / 用户已确认的干扰矩阵处理。
不会自动套用未标记天然谱到富集样品，也不会计算富集度。
二期调用点：

```python
# r = online.channels(data=corrected_data) 的结果
channels = r['data']['channels']  # {"44": [...], "45": [...], "46": [...]}
answer = labeling.gas_enrichment(channels, species, tracer)
```

该函数由 codex-3 提供；本模块仅返回 `labeling_call` 接口说明，不依赖尚不存在的模块。

### online/align

```json
{"data":D,"reference":{"time":[0,0.5,1,1.5,2],"time_unit":"s","signals":{"temperature":[300,301,302,303,304]}},"method":"offset","offset_s":0,"confirmed":false}
```

响应：`{"offset_s":0,"correlation":null,"requires_confirmation":true,"data":null,"preview":D2,"reference":{...},"summary":{...}}`。
偏移定义为 `参考时间 = 质谱时间 + offset_s`，仅取重叠范围，在参考日志时间上作线性插值。
`method:"marker"` 必须给 `marker_channel`、`max_offset_s`、`step_s`，参考日志含 `signals.marker`。
搜索离散偏移，对重叠标记计算归一化相关系数，返回候选值及相关系数；常量标记或无重叠拒绝计算。
这是重叠区域归一化互相关的直接实现，未推断时钟漂移或反卷积传输展宽。

用户确认：先 `confirmed:false`，UI 叠加标记、温度或电化学事件，显示偏移符号、秒数和重叠范围；
用户确认后再发 `method:"offset",offset_s:<确认值>,confirmed:true` 才返回可供下游使用的 `data`。
相关峰在搜索边界或周期信号时提示复核，最大相关不视为人工确认。

### online/background

请求：`{"data":D,"method":"constant","windows_s":[[0,1]]}`。
响应：`{"data":<校正通道>,"baselines":{"28":[...]},"normalization_factor":[1,1,1],"summary":{...}}`。
`constant` 用每通道窗口内均值；`linear` 在显式一个或多个窗口拟合各自线性漂移。
不自动选择反应前区间，不截断负残差。
可选 `internal_standard:"40",standard_value:<同单位参考信号>`，或 He `"4"`；
分母是原始内标信号，归一化因子 `standard_value/raw_standard(t)`。
总压可选 `total_pressure:[...],pressure_reference:...,pressure_unit:"mbar"`，乘 `P_ref/P(t)`。
两者同时给出时因子相乘，须由用户判断是否重复校正；分母必须为正。

### online/unmix

请求：`{"data":D,"species":["CO","CO2"],"sensitivities":{"CO":0.001,"CO2":0.002},"output_unit":"mbar"}`。
可选 `overrides:{"CO":{"12":0.05,"28":1},...}` 完整替换该物种谱列；不与 NIST 列暗中混合。
灵敏度是各物种**完整谱基峰**的信号/输出单位，单位必须与输入信号一致。
求解 `I(m,t) = Σ relative(m,s)*sensitivity(s)*quantity(s,t)`，每个时间点非负最小二乘。
无 sensitivity 时只输出各完整谱基峰信号幅度，明确禁止解释为组成或分压。
输出：`species_signals`、`fitted`、`residuals`、逐时间 `residual_rms`、实际 `matrix/masses/species/sources`、
列归一化后的条件数 `condition_number`、`rank/separable/ambiguity` 和单位。
`online/validate` 和 `online/unmix` 共用同一定义：每列除以其 L2 范数，
`κ₂=σ_max(A_normalized)/σ_min(A_normalized)`，秩也在该归一矩阵上判定；
满列秩时返回 κ₂，缺列或秩不足时为 null 并拒绝可分离解释。
两接口都返回 `rank/condition_number/column_norms`，summary 回显
`condition_number_definition:"2-norm of unit-L2 columns"`。
`column_norms` 单独保留实际矩阵每列 L2 范数，用于检查绝对响应大小，不能当作
谱形共线性；validate 是原始碎片列，unmix 如有 sensitivity 则包含其标定缩放。
它不是噪声、检出限或组分不确定度估计。条件数阈值 1e6 是经验默认值。
例如 diag(1,1e-8) 的原矩阵 κ₂=1e8，但两个正交谱列的归一 κ₂=1，两接口均
不报谱形病态；[[1,1],[0,1e-7]] 的归一 κ₂≈2e7，两接口均警告病态。
若缺通道或秩不足（如仅 28 区分 CO/N2），`separable:false`，信号/拟合/残差为 null，拒绝任意比例。
有满秩但条件数大时仍返回候选结果并标记 ambiguity，未报告假精确组分置信区间。
NIST 数值谱和每次输入摘要均可追溯；16 个可用谱的电子能量未注明，按 EI 70 eV 使用属于**经验默认值**。
He 的 NIST 端点未提供谱，若要参与解混必须用用户标定覆盖；He4 内标归一化不需要谱。

### online/calibrate

单点/多点气体标定请求：

```json
{"signal":[2.5,4.5],"signal_unit":"nA","output_unit":"Pa","standards":{"quantity":[0,10,20],"signal":[0.5,2.5,4.5]},"fit_intercept":true}
```

响应：`{"calibrated":[10,20],"unit":"Pa","sensitivity":0.2,"intercept":0.5,"standard_residuals":[...],"summary":{...}}`。
也可直接给 `sensitivity`、显式 `intercept`（默认 0 表示已扣背景）。标准量可为分压或通量，输出单位原样记录；
不会用气体状态方程、未知流量或传输效率暗中转换。
`fit_intercept:false` 为已知截距最小二乘，单点需非零标准；拟合截距至少两个不同标准。
默认零截距是**经验默认值**，假设已扣背景，结果会提示确认。
标准与样品须保持背景、内标、总压归一化、检测器、增益及实验条件一致。

DEMS 标定请求：

```json
{"mode":"dems","ion_charge_C":1e-8,"electrochemical_charge_C":0.3859413284932401,"n":2,"known_fe":1,"reaction":"空白电解液 H2 析出；已确认 FE=1"}
```

响应：`{"K_star_C_per_mol":0.005,"unit":"C/mol","summary":{...}}`。
本模块固定采用 **K* = Q_MS n F / (Q_EC FE_known)**（C/mol），匹配参考论文的 `I_I=I_F*K*/(nF)`。
文献也有无量纲 `Q_MS/Q_EC` 或把 F 吸收于不同系数的定义，不能直接混用数值。
H2 析出或 CO stripping 可用于已知反应，须用户声明产物、n、已知 FE，且 K* 属于该物种和装置。

### online/faradaic

```json
{"time":[0,1,2],"time_unit":"s","ion_current":[0,5,0],"ion_unit":"nA","electrochemical_current":[-0.4824266606165501,-0.4824266606165501,-0.4824266606165501],"electrochemical_unit":"A","window_s":[0,2],"K_star_C_per_mol":0.005,"n":2,"electrochemical_sign":-1,"assumptions":["已对齐并扣背景与电容电流；传输效率和标定相同"]}
```

响应：`{"ion_charge_C":5e-9,"electrochemical_charge_C":0.9648533212331002,"product_mol":1e-6,"FE":0.2,"FE_percent":20,"summary":{...}}`。
梯形积分，窗口端点线性插值，单位先转 A/s；
`N=Q_MS/K*`，`FE=n F N/Q_EC`。电化学符号必须显式 ±1，不逐点取绝对值；先扣电容/副反应电荷。
FE>100% 保留原值并警告；负产物积分或方向错误阻断；不再次乘已经包含在 K* 中的收集效率。

### online/tpd

```json
{"temperature":[300,310,320,330,340],"temperature_unit":"K","signals":{"CO2":[0,1,2,1,0]},"signal_unit":"nA","windows_K":{"CO2":[[300,340]]},"prominence":0.2,"heating_rate_K_s":2}
```

响应：`{"species":{"CO2":{"peaks":[{"temperature_K":320,"height":2}],"areas":[{"window_K":[300,340],"area_signal_K":40,"area_signal_s":20,"peaks":[...]}]}},"energy":null,"area_units":{"temperature":"nA*K","time":"nA*s"},"summary":{...}}`。
每物种须指定积分窗口，全部局部峰按用户 prominence 检测，不自动猜阈值或分配重叠峰。
温度 `C` 转 K；只支持严格递增升温段。面积包含用户窗口内全部信号，不能宣称窗口内每个峰单独解卷积面积。
可提供 `time/time_unit`，时间面积按真实时间积分；否则只有显式恒速 beta 才计算 `area_signal_K/beta`。
未提供时间/升温速率时仍返回温度面积，时间面积为 null；未标定不能解释为脱附量。

能量可选：

- `energy_method:"redhead",prefactor_s:<用户假设>,heating_rate_K_s:<恒速>`：
  `E=R Tp[ln(prefactor_s*Tp/beta)-3.64]`，无自动指前因子；假设一级脱附、无再吸附、能垒不随覆盖度改变。
  若同时给时间日志，逐段升温速率须与指定值一致（1% 是经验检查阈值）。
- `energy_method:"kissinger",peak_temperatures_K:[...],heating_rates_K_s:[...]`：
  至少三个不同正速率，对应同一脱附过程的峰；回归 `ln(beta/Tp²)` 对 `1/Tp`，`E=-R*slope`。
  返回残差、R²、斜率和能量；不以 R² 替代动力学适用性判断。未实现 Chan–Aris–Weinberg。

## 模板与批次

模板为命名、可预检的阶段计划，不静默串联科学步骤；UI 每一步显式发出用户确认的参数。

| template | 默认 | 必须确认 |
|---|---|---|
| `dems-product-fe` | background=null、calibration=null | 时间偏移、背景、干扰谱、K* 反应、n、电荷窗口 |
| `tpd-ms` | energy_method=null、prefactor_s=null | 温标、物种、积分窗口、prominence、beta、动力学假设 |
| `qms-gas-composition` | normalization=null、calibration=null | 单位/检测器、内标/总压、物种谱与灵敏度 |
| `isotope-label-online` | enrichment=null | 质量窗口、干扰/背景、species/tracer；交给 codex-3 |

模板清单由 validate 返回；默认空值表示用户尚未确认，不能替用户猜标定或仪器设置。
低成本 validate 先于重计算；所有控制值写入每步 summary。

channels/background/unmix/align/validate 可单次提交一批，统一参数、返回一个 aligned_table 和 job_count=1：

```json
{"parameters":{"species":["CO","CO2"],"template":"qms-gas-composition"},"batch":[{"id":"A","data":D},{"id":"B","data":D}]}
```

响应 `samples:[{id,result}],aligned_table:{columns:[time_s,"A / CO",...],rows:[...]},job_count:1,summary`。
须先显式对齐公共时间网格；不自动插值不同实验。输入数据不允许覆盖共享科学参数。
validate 的批次表为 sample/valid/errors。标定、DEMS FE 与 TPD 保持单输入接口。

## 二期 UI 应提供

1. 读取证据、实际质量、时间单位、SEM/Faraday、发射电流、dwell 和缺失字段确认面板。
2. 预检阻断/警告和模板参数表；标记是否是真实样本验证的读取布局。
3. 独立时间通道叠图、参考电流/温度日志、偏移候选、互相关与重叠区间；明确确认按钮。
4. 背景窗口、基线和校正后信号、内标/总压因子；保留负残差可见。
5. 物种碎片矩阵、谱来源与能量未知提示、秩/条件数、逐质量实测-拟合-残差图；不可分离不画组成饼图。
6. 气体标准曲线/残差；DEMS K* 定义、积分窗口、Q_MS/Q_EC、n、假设与 FE。
7. TPD 温度曲线、峰温、窗口面积及面积单位；Redhead 假设标签或多升温速率 Kissinger 图。
8. 同位素体校正通道预览与 codex-3 接口；完整 summary 和批次表导出。

本轮不编辑 UI、共享注册表或工具定义，也不新增自动任务/外部服务。
