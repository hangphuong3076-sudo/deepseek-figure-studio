# HRMS：读取、预检查与信号处理

实现归属 codex-2；技术标识 `ms`；引擎 `hrms/1.0.0`。只实现本地数值分析及 HTTP 路由，UI/MCP 工具接线属于第二阶段。

## 导入与缓存

自注册读取器：`mzml`、`mzxml`、`mgf`、`ms_text`、`ms_vendor_raw`。

- mzML 1.1：普通与 indexedmzML；little endian 32/64 位浮点；zlib/无压缩；支持 referenceableParamGroup。读取扫描模式、MS level、极性、扫描开始时间（min/s/ms → min）及 selected-ion precursor m/z。version 为空但 schemaLocation 明确 1.1 时接受并告警。遇到 Numpress、整数编码或其他未支持的二进制 cvParam，报含 accession/name 的中文错误。当前对二进制数组的编码/类型 CV 使用严格白名单，带额外辅助数组的文件可能需要先转换。
- mzXML 3.x：network byte order；32/64 位交错 m/z-int；zlib/none；支持嵌套扫描，输出按扫描开始标签顺序排列；解析 ISO 8601 PT...H...M...S 保留时间。2.x 明确拒绝。
- MGF：BEGIN/END IONS、TITLE、PEPMASS（m/z 与原字符串）、CHARGE（原字符串）、RTINSECONDS。全局参数可被局部覆盖；扫描作为 MS2 质心谱；前体电荷只用于极性，绝不赋给碎片。多个 PEPMASS 及 RT 范围明确拒绝，不猜作一次扫描。
- 两列文本：逗号、空白、TAB、分号；明确 m/z/Intensity 或 Abundance 两列表头；无表头仅对含独立 `hrms`、`esi`、`maldi`、`mass_spectrum` 词的文件名识别。普通数值 CSV 与 x,y 不识别。未给定采集信息时告警：极性未知、MS level=1、RT=0 min 只是占位。
- 原生 Thermo/Waters `.raw`、Bruker `.d`、SCIEX `.wiff`：只识别并给出中文 ProteoWizard msconvert → mzML 建议。原有 Bruker XRD RAW 签名保持原检测结果。目录路径在共享 registry 层先被拒绝，目录本身的友好提示还需第二阶段处理；上传单文件/ZIP 或显式传入 `.d` 文件名可得到转换建议。

XML 使用 iterparse 并从父元素移除处理完的扫描，不构造整份 DOM；共享 registry 仍会预读全部原始 bytes，数组也必须驻留内存，这不是磁盘到缓存的常量内存管线。没有随机索引查找或新的依赖。

每个 dataset 带完整 `ms_scans`，由共享 store 捕获为 `ms_cache/<sha256>.npz`。图表块只含首谱预览与多扫描 TIC。首谱最多约 10000 点，TIC 最多约 10000 行，抽稀有明确告警；完整数据不能从预览图回读。TIC 是逐扫描数组强度和，含所有 MS level/极性，不等同于厂商 TIC 或离子定量。

缺少 RT 时用 0 占位并告警；不要把缺失 RT 的数据用于窗口定量。共享缓存目前只保留布尔 centroided，不能保留其来自元数据还是启发式、RT 是否缺失；因此缓存路由始终提示核对导入告警。缺少极性不会默认为正离子。

## 模板与确认参数

参数在 `body.parameters` 内覆盖；未知模板/参数拒绝，所有实际参数逐项回显到 summary。数值门限均为**经验默认值（empirical default）**，不是厂商规格；物理常数另见参考文档。模板无需改动共享模板计数。

| 模板 | 操作链及经验默认值 |
| --- | --- |
| `hrms-small-molecule` | 质心化 → 噪声/SN → 同位素/电荷候选 → 分子式用峰表；snr_min=3，noise_sigma=null，baseline=null，intensity_mode=height，centroid_policy=perform，max_charge=6，tolerance_ppm=5，tolerance_da=0.001，min_peaks=2，max_missing=1，isotope_mode=small_molecule，averagine_carbon_per_da=0.04444 |
| `hrms-intact-deconv` | 质心化 → 噪声/SN → 连续电荷阶梯；snr_min=3，noise_sigma=null，baseline=null，intensity_mode=height，centroid_policy=perform，max_charge=60，min_charge_states=3，tolerance_ppm=10，tolerance_da=0.01，carrier_mass=1.0072764665789 |
| `hrms-recalibrate` | 用户指定观测/参考校准 m/z → 一次/二次校准；degree=1，calibrants=[]（空列表阻断） |

所有模板共有：polarity=null（优先输入值，不猜极性）、aggregation=sum、mz_bin_da=0.001 Th、ms_level=null（窗口筛选）、normalization=none。aggregation 支持 mean；normalization 在 `hrms/spectrum` 中支持 base_peak/tic（归一至 100）。质心/峰表/解卷积的强度保留分析用尺度，不自动套用谱图显示归一化。

确认页面应先调用 validate，展示所有参数和导入告警，再允许用户启动分析；服务端不伪造一次人工确认。用户显式 polarity 覆盖会被记录。`centroid_policy=require` 遇到 profile 阻断；perform 明确授权先质心化。

## 数学方法及边界

模式：元数据优先。无元数据的经验规则为至少 16 点、≥80% 相邻 m/z 步长在中位步长 0.5–1.5 倍、相邻强度相关 ≥0.5、局部极大值比例 <0.25 时判断 profile，否则暂作 centroid。启发式可能误判稀疏 profile 或等间隔质心峰，必须人工确认。

轮廓质心化：局部极大值；高度与 prominence 均至少 snr_min×sigma；三个邻点在局部 m/z 坐标上做抛物线峰顶插值。没有平滑或多峰拟合。height 为扣基线后的插值峰高；area 为最近两侧局部极小值之间扣基线、截为非负后的梯形积分（强度×Th）。默认输出 height；S/N 始终使用 height/sigma。噪声下局部极小值可截短积分区间，因此 area 不等于拟合模型的全峰面积。

FWHM：在峰顶半高两侧寻找最近交点并线性插值；R=m/z/FWHM。未跨越半高或已有质心峰表返回 null，不能从质心点间距伪造峰宽。重叠未分开的峰没有进行峰形解混，其宽度只是观测宽度。validate 的 R 仅用最强峰粗略半高跨度估算，不运行完整质心化。

噪声：profile 用一阶差分的 MAD/(0.6744897501960817×√2)，适用于独立加性近似高斯噪声；默认基线取强度第20百分位（经验选择）。相关噪声、密集峰或截零会有偏差。质心峰表无基线采样，默认只用低强度半数的 MAD/0.6744897501960817 作**经验代理**，基线为0，明确告警；建议输入 noise_sigma。baseline/noise_sigma 都可显式指定。零噪声时 snr=null，正 S/N 门限拒绝；用户可明确 snr_min=0。只报告加性噪声尺度，不把系统/峰形/校准误差混成总不确定度。

同位素：13C−12C=1.0033548 Da，搜索 z=1..max_charge，间距为差值/|z|；容差 max(tolerance_da, target_mz×tolerance_ppm×1e−6)。每步先找一个同位素间距，再允许至多 max_missing 个内部缺失；同一步有多候选时选最近者并标 ambiguous_link。不同 z 与不同起点的簇可共享峰，不做排他分配；这不是所有组合的穷举。缺失单同位素峰不可仅靠间距确定，返回 missing_leading=0..max_missing 的候选单同位素 m/z，永远标为候选。电荷符号由明确极性确定；峰上给出所有 charge_candidates，仅唯一电荷时提供 charge，其余为 null。不同 z 的倍间距别名可能并存。

`isotope_mode=averagine` 是可选的**碳主导 averagine 经验近似**：carbon_count≈neutral_mass×averagine_carbon_per_da，lambda=carbon_count×0.0107，以 Poisson 权重与观测簇强度的余弦相似度给出 missing-leading 候选分数。0.04444 carbon/Da 为未独立验证的经验参数，不宣称完整 Senko 元素 averagine；不含 N/O/S/H 重同位素、未观测峰的检测模型或多加合物。不适合用作小分子元素组成证据。若需完整元素模式，接 codex-3 的 `chem.isotope_pattern(...)`。

ESI 解卷积：对每峰枚举 z，M=|z|×(m/z−polarity×carrier_mass)，默认质子载流；在中性质量容差窗口内选每 z 最近的一个峰，要求至少 min_charge_states 个**连续整数电荷**，且不能一个峰充当两个电荷。返回强度加权 M、各电荷的 m/z/峰索引/强度/独立 M、范围 spread 与 RMS；保留竞争候选，去除同一阶梯的子集。未做完整同位素/加合物反卷积，所选峰不保证是单同位素峰；谐波、多加合物、混合蛋白可多解。spread 是状态间一致性，不是质量准确度或置信区间。

校准：calibrants 为用户给定观测峰与已知 calibrant/lock-mass 的成对 m/z（不要输入中性质量）。拟合 reference−observed = c0+c1×observed(+c2×observed²)。至少 degree+1 个互异观测点，校正后非正或不单调拒绝。输出每点前后 ppm=(observed−reference)/reference×1e6 和 RMS。拟合内残差不代表验证精度；校准范围外是外推；不自动查库挑锁质量、不覆盖缓存。

RT 窗口：闭区间，单位 min。禁止混合 MS level、极性、profile/centroid；可显式筛 MS level/极性。质心谱以 floor(m/z/mz_bin_da+0.5) 分箱、强度求和、m/z 强度加权（零总强度用普通均值）；网格边界可能分裂同峰。profile 只允许完全相同质量网格，不静默插值。mean 除以所选扫描总数，缺峰按0贡献。

## HTTP 路由

统一 `POST /api/ms/hrms/<name>`，成功包装 `{"ok":true,"result":...}`；字段错误由共享 HTTP 层转为中文 4xx，缓存缺失为404。以下列出 result，不重复外层包装。

共用输入任选：

```json
{"sha256":"64位小写hex","scan_index":0,"template":"hrms-small-molecule","parameters":{"noise_sigma":1}}
```

```json
{"sha256":"64位小写hex","rt_window":[1.0,2.0],"parameters":{"aggregation":"mean","mz_bin_da":0.001,"ms_level":1,"polarity":1}}
```

```json
{"mz":[100,101.0033548,102.0067096],"intensity":[100,50,25],"centroided":true,"polarity":1,"parameters":{"noise_sigma":1}}
```

`scan_index` 从0计；scan_index 和 rt_window 互斥。没有选择时默认首谱。inline 省略 centroided 会触发上述经验规则并回显证据；unknown polarity=0 会阻断电荷/解卷积。非零 scan_count 从缓存获取。所有结果都带以下完整 summary：

```json
{"summary":{"template":"hrms-small-molecule","parameters":{"所有实际参数":"逐项回显"},"engine_version":"hrms/1.0.0","counts":{"scans":1,"input_points":3,"peaks":3,"clusters":1,"candidates":0},"warnings":["阈值为经验默认值，请确认"],"timings":{"total_seconds":0.001},"operation":"peaks","input":{"centroided":true,"polarity":1,"ms_level":1}}}
```

所有六个 `hrms/*` 路由（包括 validate）还在 result 顶层返回可复用的 `source`；图表消费者应原样保留它，用 `sha256` 关联导入文件，用 RT 字段生成来源说明：

```json
{"source":{"kind":"cache","sha256":"64位小写hex","scan_indices":[0],"rt_window":null,"rt_min":0.004935,"request":{"sha256":"64位小写hex","scan_index":0,"template":"hrms-small-molecule","parameters":{"所有受该模板支持的参数":"执行输入值"}}}}
```

`scan_indices` 是实际参与分析的扫描（窗口筛选后）；`rt_window` 是用户请求的闭区间分钟范围，逐扫描输入时为 null。仅有一条所选扫描时 `rt_min` 是缓存中的该扫描 RT，多扫描窗口为 null，不发明代表时间。缺失 RT 的缓存仍可能存 0 占位，必须保留导入/分析告警。缓存不含文件名，消费者通过 SHA 关联已有导入记录或显示 SHA，不猜文件名。

`source.request` 可直接作为同一 `hrms/<operation>` 的请求重放（operation 见 summary）。它只含接受的输入键：缓存为 sha256、scan_index 或 rt_window、template、parameters；默认扫描显式记录为 scan_index=0。parameters 只含所选模板支持的实际执行输入参数，在从扫描解析默认 polarity 之前记录，避免将派生结果混入重放请求。请求中的 summary、scan_indices、rt_min 或其他输出/未知字段不会复制进去；输出峰、簇与 mode_evidence 也不会成为参数。

内联输入为 `{"kind":"inline","scan_indices":[],"rt_window":null,"rt_min":null,"request":{...}}`，无虚构 SHA/文件名/RT。request 保留 mz、intensity 及实际提供的 centroided、polarity、ms_level，加上 template 和受支持的 parameters；未声明模式时仍按原启发式重放。即使质心化、归一化或重校准改变了结果数组，request 保存的仍是原始输入，原始缓存不会被覆盖。

| 路由 | 请求差异 | 响应主要字段 |
| --- | --- | --- |
| `hrms/validate` | 共用输入；可选任一模板 | valid、blocking_errors、warnings、centroided、polarity、mz_range、resolving_power_estimate、noise、scan_count（缓存总数）、selected_scan_count、units、templates、confirmation_parameters、summary；只做预检查，零噪声无法用正 S/N 门限等情况提前阻断 |
| `hrms/spectrum` | 共用输入；normalization=none/base_peak/tic | mz、intensity、centroided、polarity、ms_level、scan_count、scan_indices（缓存输入）、normalization、summary |
| `hrms/centroid` | small-molecule/intact-deconv 模板；snr_min/noise_sigma/baseline/intensity_mode/centroid_policy | mz、intensity、peaks、centroided=true、input_mode、noise、intensity_mode、warnings、summary |
| `hrms/peaks` | small-molecule 模板；同位素/电荷参数 | peak_list_schema=hrms-peaks/1、peaks、clusters、noise、input_mode、summary |
| `hrms/deconvolve` | 默认 intact-deconv；max_charge/min_charge_states/ppm/Da/carrier_mass | candidates（neutral_mass、charge_states、spread_da/ppm、rms_da、ambiguous 等）、peaks、noise、summary |
| `hrms/recalibrate` | 默认 recalibrate；degree 与 calibrants | mz、intensity、centroided、coefficients、equation、residuals、rms_before_ppm、rms_after_ppm、warnings、summary |

校准请求例：

```json
{"mz":[100,200],"intensity":[10,20],"centroided":true,"parameters":{"degree":1,"calibrants":[{"observed_mz":100,"reference_mz":99.99},{"observed_mz":200,"reference_mz":199.99}]}}
```

对应 result 的 mz 为 [99.99,199.99]，coefficients≈[-0.01,0]，rms_after_ppm≈0；仍有拟合内残差告警。

## 给 codex-3 的峰表约定

`hrms/peaks.result.peaks` 是供化学步骤选择包络的 list[dict]，必含数值 `mz` 和 `intensity`，并带 `snr`、`height`、`fwhm`、`resolving_power`（不能估时 null）、`charge`（有符号整数或 null）、`charge_candidates`（有符号整数数组）、`cluster_ids`（字符串数组）、`ambiguous`。面积模式另外有 area。单位：m/z=Th，fwhm=Th，intensity 为 height/area 所声明尺度。

分子式联动使用 `link/hrms-formula`，显式选择 peak_index、search.charge 和可选包络；不要把完整峰表当作单个分子的包络。实际公式函数为 `formula.search(mz, tolerance_ppm, charge, adducts, ..., isotopes_observed=包络)`；不把 precursor charge 当作峰电荷。charge=null 时必须枚举或让用户选择；有单一 charge 仍不意味着单同位素峰已证明。不要默认取第一个 cluster id 或第一个 monoisotopic_candidate 作为确定事实。

簇例（仅示意）：

```json
{"id":"iso-1","charge":2,"peak_indices":[0,1,2],"isotope_orders_from_first":[0,1,2],"spacing_da":0.5016774,"spacing_errors_ppm":[0,0],"monoisotopic_candidates":[{"missing_leading":0,"monoisotopic_mz":200},{"missing_leading":1,"monoisotopic_mz":199.4983226}],"ambiguous":true,"ambiguous_link":false,"mode":"small_molecule","status":"候选"}
```

## 分子式联动与包络评分

`link/hrms-formula` 接受顶层 `envelope_peak_indices` 或 `cluster_id`，两者互斥。索引来自相同 spectrum 请求生成的 hrms/peaks 结果，包含所选 peak_index；簇必须包含所选峰且匹配 search.charge。回显 envelope 的峰索引、实际 m/z/强度、来源与理由。未显式选包络时，主结果省略同位素评分并告警；本实现不自动选择包络。所有涉及所选峰的簇/电荷/mono 假设各自返回 formula_hypotheses，保留歧义；只有用户给出的匹配电荷加合物才被搜索。详见 [联动请求与返回约定](figures.md)。

直接 `chem/formula-search` 的 `sha256` + `scan_index` 输入遵循相同的显式包络/省略约定，绝不把缓存全扫描隐式当作分子包络。可传 `envelope_peak_indices`（缓存原扫描按 m/z 排序的零基索引，非 S/N 过滤后的 HRMS 峰表索引），或互斥的 `cluster_id`。直接路径的簇在完整缓存质心峰表上，按 hrms-small-molecule 默认同位素参数生成（不做 S/N 过滤）；实际参数回显在 summary.isotope_evidence.cluster_parameters，不能套用其他模板/过滤参数生成的簇 ID。需自定义峰提取或簇参数时使用 link/hrms-formula。

显式包络必须包含与请求 mz 在 tolerance_ppm 内一致的峰；簇还须匹配 charge。不替用户选 mono 或电荷假设。无显式选择时 isotope_similarity=null、仅按质量/规则评分，并在 summary.warnings 与 summary.isotope_evidence.reason 说明原因。summary.isotope_evidence 同时保留缓存 SHA、扫描索引、包络来源、峰索引与精确 peaks_used；summary.parameters.isotopes_observed 仅为这些实际使用峰，省略评分时为 null。缓存请求不能另传 isotopes_observed，以免来源冲突；内联 centroided=true + isotopes_observed 仍表示调用方已核对的分子包络。

`formula.search` 的 isotopes_observed 应为一个已核对的分子包络，调用方负责范围选择。定义为**名义同位素通道并集上的未平方余弦**，不用 m/z/强度幂权重：

`similarity = Σ(O_k × P_k) / (sqrt(Σ O_k²) × sqrt(Σ P_k²))`。

P 是候选离子组成（含加合物、电荷）的天然同位素预测，默认名义聚合、min_rel=1e-4（相对最强预测通道的显示截断，经验值，非检测限）。每个正强度观测峰归入距离最近且在 `0.1/|z| Th` 内的预测通道，等距取低 m/z；多个已分辨细峰落在同一名义通道时**强度求和**。该质量容差沿用既有经验值，与分子式质量检索的 ppm 容差不同；不得视作仪器分辨率或校准精度。

缺失的理论通道（包括未观测尾部、缺 M+1 或 Cl/Br 的 M+2）保留 P，O 填0；不按观测范围截短预测，不捏造缺峰。包络内未匹配的额外峰作为独立通道，保留 O，P 填0。二者都降低相似度，但程度取决于缺失/额外强度；包络外的峰根本不传入评分。未观测峰不等于仪器真实零信号，这一规则只是透明的拟合约定，不含检测概率、饱和、同位素响应校正或置信区间。强度整体缩放不改变分数。summary.parameters.isotope_similarity_definition 回显完整规则。

有同位素证据时经验综合权重仍为 mass=0.3、rules=0.2、isotopes=0.5；省略时为 mass=0.5、rules=0.5。不是鉴定概率。碳间距簇可能漏掉含 Cl/Br 或不同元素贡献的通道，显式索引适用于人工核对后的完整包络；自动簇不保证完整或化学纯净。

## 第二阶段 UI

导入摘要同时显示首谱、逐扫描 TIC、扫描数、MS level、极性、模式来源/告警；抽稀预览必须标记。支持扫描索引与 RT 窗口、MS level/极性筛选和 sum/mean。先显示 validate 结果与模板参数确认，再运行分析。面板提供原始轮廓+质心杆谱、噪声/SN 阈值、FWHM/R 表、可共享成员的同位素簇和电荷候选、缺失 mono 假设、neutral-mass 候选+逐电荷证据表、校准前后 ppm 残差图和校准范围。峰表可送化学步骤，summary 应随导出保留；全谱导出从完整缓存取数据。
