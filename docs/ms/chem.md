# Mass chemistry, formula candidates, libraries and isotope labelling

Phase-1 pure computation in `mcp/py/ms/`; no UI, MCP tool exposure or new
dependencies. Import with `mcp/py` on `sys.path`:

```python
from ms import chem, formula, library, labeling
counts = chem.parse_formula("C6H12O6")
mz = chem.ion_mz(counts, "[M+H]+")  # 181.0706645565...
result = formula.search(mz, 2, 1, ["[M+H]+"])
```

Provenance, source excerpts, exact rules and algorithm conventions:
[references/ms/chem.md](../references/ms/chem.md).
Every analysis result dictionary has
`summary={template,parameters,engine_version,counts,warnings,timings}`.
Parameters are **effective values**, not inferred instrument metadata.
`engine_version="ms-chem/1.0"`; timings are elapsed seconds.
Scalar mass/parser/tolerance helpers return their documented scalar/dict types;
HTTP wrappers supply their summaries.

## Python API

### Neutral formulas and masses (`chem`)

`parse_formula(text) -> dict[str,int]`: element symbols, nested parentheses,
integer hydrate coefficients with `·` or `.`, `[13C]`, `[18O]`, and `D`
(canonical `[2H]`). Example `CuSO4.5H2O -> {Cu:1,S:1,O:9,H:10}`.
Dots always mean hydrates, never fractional atom counts. Leading coefficients
multiply the following hydrate component. Charge suffixes, radicals, unknown
isotopes, zero/negative counts and internal spaces raise Chinese `ValueError`.
Use a **neutral** composition and separate adduct/charge. Explicit isotopes are
fixed labels; unbracketed elements have natural abundance.

`composition(formula)` also accepts nonnegative integer count dictionaries,
ignoring zero entries. `format_formula(formula)` returns Hill ordering.
`monoisotopic_mass(formula)` and `average_mass(formula)` return floats in Da.
The former uses each element's most abundant isotope, not necessarily the
lowest mass isotope. The latter uses the table's representative natural
abundances, not an interval atomic weight.

`ADDUCTS` maps names to `{charge,multiplier,delta,mode,source}`. `delta`
is signed neutral-atom counts; `multiplier` scales the analyte formula.

| Mode | Accepted names |
| --- | --- |
| ESI+ | `[M+H]+`, `[M+Na]+`, `[M+K]+`, `[M+NH4]+`, `[M+2H]2+`, `[M+3H]3+`, `[M+H-H2O]+`, `[2M+H]+`, `[2M+Na]+`, `[M+H2O+H]+`, `[M+CH3CN+H]+` |
| ESI− | `[M-H]-`, `[M-2H]2-`, `[M+Cl]-`, `[M+Br]-`, `[M+HCOO]-`, `[M+CH3COO]-`, `[2M-H]-` |
| EI | `M+•` (aliases `M+.`, `[M]+`, `[M]+•`) |

`ion_mz(formula, adduct) -> float`:
`(neutral atom mass sum − signed_charge*electron_mass)/abs(charge)`.
Binding/electronic excitation mass contributions are neglected.
Electron mass is CODATA 2022: 0.0005485799090441 u. Neutral loss must have
enough atoms; explicitly labelled atoms are not automatically exchanged.

`ppm_error(observed,theoretical) = 1e6*(observed-theoretical)/theoretical`.
`tolerance_da(mz,tolerance_ppm)`, `mass_window(mz,tolerance_ppm)` and
`within_tolerance(observed,theoretical,tolerance_ppm)` use that convention.
`rdbe(formula)` / `dbe(formula)` implements standard-valence
`1+C+Si+(N+P-H-F-Cl-Br-I)/2`; unsupported metal valences fail explicitly.
RDBE is a heuristic for a neutral formula, not a graph/structure proof.

### Isotope patterns and profiles (`chem`)

```python
isotope_pattern(formula, charge=1, adduct=None, resolution=None, min_rel=1e-4)
gaussian_profile(peaks, resolution, x=None, points=4000)
```

Pattern returns `{peaks:[{mz,probability,relative_intensity}],charge,method,
retained_probability,displayed_probability,summary}`.
`relative_intensity` is base-peak normalized to 1; `probability` is not
renormalized after dropping small displayed peaks.

`resolution=None`: nominal mass-number polynomial convolution with exact-mass
first moments. Each nominal cluster is a probability-weighted centroid,
so M+1 can differ slightly from the pure 13C substitution mass.
Finite `resolution`: **resolving power R=m/z/FWHM at every peak**, not an
absolute Da width and not an inferred instrument setting. Multinomial isotope
compositions are convolved, probabilities below 1e-14 are pruned, and sorted
states with total group span ≤ one local FWHM are merged. At high R fine
structure separates; at low R it merges. State caps: 2,000,000 combinations
per element, 5,000,000 convolution pairs per step; exceeding either returns
an error recommending nominal aggregation. The retained probability exposes
fine pruning; displayed probability additionally reflects min_rel.

`adduct` determines charge when provided. At Python level `charge=1` is the
default sentinel and allows a negative/multiply charged adduct to set z;
nondefault incompatible charges fail. At HTTP level an **explicit** charge
must match the adduct, including explicit charge=1. Without adduct, `formula`
describes the ion's atoms and the electron term is still applied. For neutral
molecular mass use `monoisotopic_mass`.

Gaussian profiles sum area-normalized Gaussians with `σ=mz/R/(2√(2ln2))`.
Input can be a pattern result, peak dictionaries or `[mz,intensity]` pairs.
Return `{mz:[...],intensity:[...],summary}`. With no x grid, 4000 points span
the peaks plus four maximum FWHMs of padding. For separated very narrow
peaks, provide a sufficiently dense **explicit x** or a restricted mass range:
4000 default samples are a display convenience, not a sampling guarantee.

### Formula candidates (`formula`)

```python
search(mz, tolerance_ppm, charge, adducts,
       elements=None, rules=None, isotopes_observed=None, top=20)
```

Charge is signed and nonzero; every adduct must match it. `elements` maps
symbols (including explicit isotopes) to inclusive `[min,max]` integer bounds.
Default **empirical** domain: C0–60, H0–120, N0–10, O0–20, P0–3, S0–3.
Use explicit metal bounds and `rules="none"` for complexes.

Enumeration balances the products of range sizes into two vectorized grids,
sorts their masses and binary-searches the opposite grid within the exact
inverted ppm interval. Negative neutral losses and insufficient formulas are
discarded. Each half is capped at 2,000,000 states, matches at 200,000 per
adduct; excessive ranges fail instead of returning silently incomplete results.

Rules: `"organic"` / None (default), `"none"`, or an object containing
`{profile:"organic"|"none",filter:false,nitrogen:true,h_c:true,
heteroatom:true,element_probability:true,rdbe:true}`. Only supplied keys
override profile defaults. Each check returns `passed:true|false|null`,
`value`, `threshold`, `source`, `enabled`. Null means disabled/not applicable.
H/C, heteroatom and joint NOPS count thresholds are exactly tabulated in the
reference document; no full seven-rule completeness claim. **Default filter
is false**: unusual chemistry remains visible with failed checks. No carbon
means carbon ratios are not applicable; unsupported metals skip organic
parity/valence checks. Explicit isotopes skip nitrogen parity.

Scores (all **empirical**, not probabilities):

* mass component `max(0,1−abs(ppm_error)/tolerance_ppm)`;
* rules component = fraction of applicable enabled checks passed (1 if none);
* absent observed isotopes: `score=.5*mass+.5*rules`;
* given observed isotopes: `score=.3*mass+.2*rules+.5*isotope_similarity`.

Observed isotope peaks must be a **centroided, isolated nominal molecular-ion
cluster** in absolute m/z, passed as Nx2 pairs or a pattern-like dictionary.
Similarity is ordinary intensity cosine on the union of peaks, one-to-one
nearest matching within 0.1/|z| Da; unmatched peaks remain in norms. This is
not a profile/fine-window isotope score, nor does it estimate the monoisotopic
peak from a whole unsegmented scan. Cached scans used as an isotope cluster
must already contain only the selected cluster; phase 2 should crop it.

Result: `{candidates,ambiguity,summary}`. Each candidate has
`formula,composition,adduct,mz,ppm_error,rdbe,rule_checks,isotope_similarity,
score,status:"候选",ambiguity`.
Candidates sort by score descending, absolute ppm error ascending, formula
and adduct as deterministic ties. Ambiguity includes total candidate count
within tolerance **before rule filtering/top truncation**, count after rules,
top1–top2 gap (null if <2 candidates), and `ambiguous` (count !=1).
Uniqueness is only relative to supplied bounds/adducts, never proof of a structure.

### User libraries (`library`)

`load_msp(text, strict=False)`, `load_massbank(text, strict=False)`,
`load_jcamp(text, strict=False)` return
`{schema,format,records,diagnostics,summary}`; each record contains
`id,name,formula,mw,exact_mass,cas,ri,rt_min,peaks,metadata`. Original metadata retains
licence, source conditions and derivatization notes. MassBank CH$FORMULA can
describe a parent while peaks describe a derivative: do not silently assign it
to a molecular ion. No licensed NIST/Wiley library is supplied.

`load(source=None,data_dir=None,*,path=None,text=None,format=None,strict=False)` accepts
one explicit path or text, auto-detects msp/massbank/jcamp unless format is
given, and caches under `<data_dir>/ms_library_cache/<sha256>.json`.
SHA-256 hashes original source bytes. Cache reuse checks parser schema and
format and strictness; returned data adds `sha256,cache_hit`. Byte input must be UTF-8/BOM;
convert legacy encodings explicitly first. A positional `Path` is a file;
a positional string is text. `load_cached(data_dir,sha256)` loads by cache ID.

MSP: Name/Formula/MW/CAS/CAS#/Num Peaks/RI, multiple pairs per line,
comments, quoted peak annotations, case-insensitive fields, count checks.
MassBank: `//` record boundaries, PK$NUM_PEAK, PK$PEAK absolute intensity
(third relative column optional), metadata including RETENTION_INDEX.
JCAMP: discrete MS AFFN/PAC `(XY..XY)`, factors and LINK children; compressed
ASDF, continuous spectra and NTUPLES are explicitly rejected. See references
for the exact supported format subset.

解析器 `ms-library/2` 默认宽容处理可选 MW、EXACTMASS、RI、RT：空值、负值
（包括未知值 −1）、非纯数值均置为 null，原文保留在 metadata；
`diagnostics.optional_numeric_invalid` 按规范字段名计数，summary.counts 和 warnings
同步报告。缺名、缺峰、声明峰数不符、坏峰行只跳过当前记录；
`records_seen/records_skipped/skip_reasons/skip_examples` 提供完整计数和前五个例子。
没有任何可用谱图时仍抛出含诊断的 ValueError。`strict=True` 对无效数值或坏记录立即
报错，不能借宽容模式缓存绕过；旧 schema 要求重新加载。JCAMP 不支持的压缩/连续
记录遵循同一跳过/严格报错策略，不会部分解释其数据。

```python
match(query_peaks, library, top=5, mode="identity",
      ri=None, ri_tol=None, ion_tol_da=0.5,
      prefilter_k=200, exhaustive=False, group_duplicates=True, approximate=False)
match_many(queries, library, **parameters)
```

Input must already be centroided and background/deconvolution corrected.
One-to-one nearest mass alignment within inclusive ion_tol_da; duplicate
exact masses are summed, zero-intensity peaks dropped, negative/nonfinite
signals rejected. Weights `w=mz³*I^0.6`. The **explicit NIST-style variant** is:
`D=(q·r)^2/(||q||²||r||²)`, neighbor term R = mean `min(t,1/t)` over Nc−1
adjacent matched pairs using raw intensity ratios,
`C=(Nq*D+Nc*R)/(Nq+Nc)`; C=D for only one matched peak, C=0 for zero.
`reverse_match` removes sample-only peaks from the sample norm and retains
all reference peaks. These are 0–1 squared-cosine scores; the published
normalization convention and commercial Match Factor compatibility limits
are detailed in references.

Identity ranks composite C; similarity ranks weighted D (no neutral-loss
structural similarity inference). If RI is provided, ri_tol is mandatory and
the user must confirm comparable conditions. Both modes multiply by
`exp(-.5*(ΔRI/ri_tol)^2)` when the record has RI. Identity additionally filters
records with ΔRI>ri_tol. Missing library RI stays visible without RI support.

Returns `{hits,ambiguity,summary}`. Hits expose `score,weighted_dot,
reverse_match,neighbor_ratio,composite,matched_peaks,ri_delta,ri_penalty`,
record identity fields, score gap and status:
`"low confidence"` if score<.7 or <3 matched peaks;
otherwise `"supported by RI"` if RI within tolerance, else `"tentative"`.
`status_label` supplies Chinese display text. Status thresholds and gap<.05
ambiguity cutoff are **empirical**; no status is “identified”.

默认 `approximate=False` 对全部 RI 合格记录使用精确质量容差、复合/反向/邻峰比值
公式评分，再按原规则排序、去重、截取 top；结果和 `exhaustive=True` 完全一致。
`prefilter_k` 不会限制默认候选。对相同组的完全相同规范峰表复用谱分数，RI 过滤和
惩罚、名称排序及组代表选择仍逐记录进行；`exhaustive=True` 保留逐记录独立计算。

正确性依据：邻峰比值 R∈[0,1]，所以精确前向分数 D 和匹配数 Nc 已知时有
`C≤(Nq*D+Nc)/(Nq+Nc)`（Nc≤1 时 C=D）。但当前名义质量 CSR 的分箱 D 不是
任意精确质量容差/一对一匹配下 D 的上界，且按 D 排序不能按 C 排序；例如整数谱
也可有 D=.7891、C=.6471 的记录排在 D=.7544、C=.8772 的记录前面。
分数未知时只有 `score≤RI_penalty≤1` 的一般界，不能安全地截断有限 K；本版采用
完整评分回退，不声称有可证明的自适应 K 剪枝。平分也保留全部记录参与原名称排序。

只有显式 `approximate=True`、`exhaustive=False`、`ion_tol_da≤0.5` 且候选多于 K
时启用旧名义质量 CSR 点积预筛，K=`max(top,prefilter_k)`（200 为**经验默认值**）。
这可能改变候选、排名和歧义分差，结果带“近似检索”警告。`exhaustive=True` 优先
于 approximate；大容差或候选不多时仍完整评分。summary 回显 `approximate`、
`ranking_guarantee:"exhaustive"|"approximate"`、`prefilter_used`、`scored_candidates`、
`index_cache_hit`；这些分数和歧义均不是鉴定概率或全库后验概率。

矩阵缓存为 `<data_dir>/ms_library_cache/<library_sha256>.<parameter_hash>.npz`，
键包括解析器、索引版本、指数和记录数；原始库内容变化或权重/索引版本变化会失效。
同一已加载库在内存复用峰数组和索引，按 SHA 加载 JSON 也按文件修改时间/大小复用。
加载后的 records 视为只读；修改谱图应重新 load，不能保留旧 SHA 后原位修改。

`POST /api/ms/chem/library/match-batch` 接受
`{"library_sha256":"<sha>","centroided":true,"queries":[[[43,100],[57,50]],[[43,90],[57,40]]],"top":5}`，
可选参数与 match 相同，整个批次使用同一套参数。返回 `{results:[match结果,...],summary}`；
每项保留自己的候选、歧义、完整有效参数和计时。`chem/validate` 支持
`operation:"library/match-batch"` 的输入预检。

### 二期谱库实测（2026-12-02，仅汇总数值）

MS-DIAL 外部 EI 库 28,220/28,220 条载入，跳过 0；总计 1,697,515 个有效峰。
EXACTMASS 空值 1,222、非数值 110，共 1,332 个 null；RI 的负哨兵 102 个；
RT 的负哨兵 23,090 个。原始元数据均保留，不能把未知量补成零。

500 条随机合成库在三份查询、identity/similarity 两模式下前五名与穷举一致，
另测零重叠时的名称排序。真实库等间距抽取 2,000 条，20 份等间距选择的实际
参考 RT 提谱查询（覆盖五份运行）前五名 20/20 与穷举一致；可选真实测试另用
单运行 20 份检测峰谱验证。**这些是样本召回验证，不是有限 K 的普遍排名证明**。

Ryzen 9 9950X3D、Windows、同一 Python 环境，28,220 条全库，K=200，top=5，
使用 71 份真实查询：批量路由在新进程复用磁盘索引需 2.818 s（包含 JSON 库读取与
索引加载），同进程复用需 1.447 s，结果 JSON 序列化约 0.002 s。热查询中位数
0.01757 s、P95 0.02287 s，但一次暂停达到 0.16835 s；冷进程首条含索引初始化
0.922 s。因此批次低于 10 s，典型单条低于 0.1 s，**所有单条均低于 0.1 s 的
硬上限未达成**。缓存读入和查询分开计时，未隐藏初始化或尾延迟。

481 份参考 RT 谱均成功提取。峰检测/积分使用 GC-MS 文档默认值；提谱另明确设
`spectrum_bin_da=1.0`，依据已验证采集质量偏离整数≤0.2 Da 的名义质谱精度，
避免默认 0.1 Da 网格把同一名义离子拆成多箱。其余提谱参数为默认五扫描平均和
峰外侧翼背景，库容差 0.5 Da，无 RI 约束。不是逐文件调参。

保守名称规范化仅做大小写/标点、去分号后的仪器说明、根名与逗号后取代基换序，
不外查同义词、不删除化学位点或推断异构体。名称一致：top-1 **6/481（1.25%）**、
top-5 **7/481（1.46%）**。其中含明确 TMS 衍生物候选，排除此类名称混淆后为
**5/481（1.04%）** 与 **6/481（1.25%）**；同名且同分子式为 0/481。
名称可在未明确衍生化的库中直接规范化找到的参考只有 27/481，属于保守的字面
覆盖率，无法反推全部同义词覆盖率。库中同名条目的分子式也存在母体/离子/衍生物
或错误元数据问题，不能将名称相同宣称为经谱学证实的同一化合物。

更弱的检查：任意 top-1/top-5 分子式相符 **51/481、88/481**；
MW（缺失时用 exact_mass）与用户表分子量差≤0.5 Da 为 **135/481、164/481**。
此 0.5 Da 是经验核对窗，不等于结构相符。未提供 NIST 原始参考谱，没有定量的
去卷积纯度或独立鉴定真值；结果仅报告检索候选与上述一致性指标。

### Isotope labelling (`labeling`)

```python
correct_natural_abundance(measured, formula, tracer="13C",
                         tracer_purity=0.99, charge=1, derivatization=None)
correction_matrix(formula, tracer="13C", tracer_purity=0.99,
                  derivatization=None, bins=None)
gas_enrichment(channels, species, tracer)
```

`measured` is **contiguous nominal M+0,M+1,...** signal, including zero odd
bins for 18O. At least `n*label_mass_shift+1` bins are required. `formula`
is the retained analyte formula before adding derivatization atoms;
`derivatization` is an **additional retained atom formula**, all natural,
including any tracer-element atoms. Account explicitly for exchanged/lost
atoms in the analyte formula; the function does not infer reaction chemistry.
For MS/MS use the fragment's retained atom formula, not the intact metabolite.
The bin origin is the sum of the **lightest natural isotope of each unfixed
element** and any explicit fixed labels; this can precede the most-abundant
isotope peak for metals such as Fe. `bin_origin_mz` and the convention are
returned so callers can align channels explicitly. Include retained ion/adduct
atoms in the supplied formulas where their natural isotopes contribute.

Supported tracer keys: 13C, 15N, 18O, 2H, D. Formula tracer sites must be
unbracketed; fixed tracer-element isotope labels are rejected. At column j,
n−j tracer sites have natural abundance, j sites have per-atom purity p
specified heavy isotope and (1−p) lightest isotope. Non-tracer and derivative
natural distributions are convolved in. Truncated column tails are **not**
renormalized; coverage is exposed. Charge sets m/z spacing, not correction
probabilities. This model requires **nominal clusters**, not HR fine windows.

SciPy `nnls(A,y)` fits nonnegative x to normalized y with equal channel
weights. Normalize x to sum one after fitting. Return
`corrected_fractions,corrected_intensities,measured_normalized,
fitted_normalized,correction_matrix,column_coverage,residual_l2,
residual_relative,rank,condition_number,bin_origin_mz,summary` plus
`mean_enrichment=Σj*f_j` (atoms/molecule),
`fractional_enrichment=Σj*f_j/n` (atom fraction),
`labeled_molecule_fraction=1−f_0`.
The fractional enrichment here counts ideal tracer-derived atoms after
purity and natural-abundance correction. A large residual is a diagnostic,
not a confidence interval. Default p=.99 must be replaced by the certificate.

Gas `channels` maps integer/JSON-string nominal m/z to calibrated molar
signals. Single gas, one tracer, **singly charged molecular-ion channels**:

| Species / tracer | Required channels | Additional accepted channels |
| --- | --- | --- |
| CO2 / 13C | 44,45 | 46,47,48,49 |
| CO2 / 18O | 44,46,48 | 45,47,49 |
| CO / 13C | 28,29 | 30,31 |
| CO / 18O | 28,30 | 29,31 |
| N2 / 15N | 28,29,30 | — |
| O2 / 18O | 32,34,36 | 33,35 |
| H2 / D or 2H | 2,3,4 (H2,HD,D2) | — |

Zero channels must be supplied explicitly. Missing main channels/unknown
channels fail. No binomial scrambling is imposed: each isotopologue fraction
is independently fitted nonnegatively. Non-tracer element natural isotopes
are removed (e.g. natural oxygen for 13CO2, natural carbon for CO2/18O).
Returns `label_atom_fraction,isotopologue_fractions` (composition, label atom
count, nominal m/z, fraction), residual, fitted channels, warnings and summary.
This gas fraction is **total heavy-isotope atom fraction**, retaining the
tracer element's own natural abundance, unlike `fractional_enrichment` above.

17O is a nuisance state for oxygen tracing. If nominal channels cannot resolve
its combinations (always for O2/CO2 oxygen tracing), results explicitly assume
**17O=0**, issue a warning and echo `oxygen17_assumption="zero"`. They are
conditional, not uniquely established for an arbitrary oxygen mixture.
CO/18O can separately fit 17O if its extra channel is present.
NH3 is rejected: no verified NH3-specific model is supplied.

**codex-4 integration:** first remove background, response-factor differences,
CO/N2 overlap at 28/29/30, CO2→CO+ contributions there, NO at 30, N2O at
44–46, H3+/He at 3/4, Ar36 and overlapping fragments as applicable, using
source-backed fragmentation correction. Passing raw shared channels directly
cannot isolate a species. Do not interpret H2O18 as atomic 18O labelling.
No fragment coefficients or instrument response assumptions are inferred here.

## HTTP routes and confirmation contract

All endpoints are `POST /api/ms/chem/<suffix>`, JSON body.
Successful HTTP envelope: `{"ok":true,"result":<object>}`; errors are
Chinese messages through the shared MS dispatcher. Route examples below show
the inner result and omit the common summary for brevity.

1. **`formula/parse`**
   Request `{"formula":"CuSO4·5H2O"}`.
   Response `{"composition":{"Cu":1,"S":1,"O":9,"H":10},
   "formula":"CuH10O9S","rdbe":null,"summary":{...}}`.
   Unsupported valence yields null RDBE plus a warning, not a failed parse.
2. **`mass`**
   Request `{"formula":"C6H12O6","adduct":"[M+H]+"}`.
   Response `{"formula":"C6H12O6","monoisotopic_mass":180.06338810418,
   "average_mass":180.1561...,"unit":"Da","mz":181.0706645565...,
   "adduct":"[M+H]+","charge":1,"summary":{...}}`.
   Adduct optional; confirm neutral formula, source table and ion species.
3. **`isotope-pattern`**
   Request `{"formula":"C6H12O6","adduct":"[M+H]+",
   "resolution":60000,"min_rel":0.0001,"profile":true,"profile_points":4000}`.
   Response `{peaks:[{mz,probability,relative_intensity}],charge:1,method,
   retained_probability,displayed_probability,profile:{mz:[],intensity:[],summary},summary}`.
   Defaults charge=1, adduct=null, resolution=null, min_rel=1e-4, profile=false.
   Optional `profile_mz` supplies an explicit grid. Confirm R, charge and grid.
4. **`formula-search`**
   Request `{"mz":181.07066456,"tolerance_ppm":2,"charge":1,
   "adducts":["[M+H]+"],"centroided":true,"elements":{"C":[0,60],
   "H":[0,120],"N":[0,10],"O":[0,20]},"rules":"organic","top":20}`.
   Response `{candidates:[{formula,composition,adduct,mz,ppm_error,rdbe,
   rule_checks,isotope_similarity,score,status,ambiguity}],ambiguity,summary}`.
   mz/tolerance/charge/adducts required; centroid confirmation required inline.
   Optional `isotopes_observed` is a selected cluster. Optional `polarity:±1`
   must agree with charge; `calibration` is echoed or emits missing-record warning.
5. **`library/load`**
   Request `{"text":"Name: example\nNum Peaks: 1\n31 100\n","format":"msp"}`
   or `{"path":"E:\\libraries\\user.msp"}`.
   Response `{sha256,format,cache_hit,record_count,records:[metadata without peaks],summary}`.
   Source licence/ionization/conditions must be reviewed. Full peaks remain in
   the cache and are returned by the Python API. Format auto-detection default.
6. **`library/match`**
   Request `{"query_peaks":[[31,100],[45,40],[46,20]],"centroided":true,
   "library_sha256":"<load result sha>","mode":"identity","ion_tol_da":0.5,
   "ri":450,"ri_tol":20,"top":5}`.
   Response `{hits:[{name,formula,cas,score,weighted_dot,reverse_match,
   neighbor_ratio,composite,matched_peaks,ri,ri_delta,ri_penalty,status,status_label,
   ambiguity}],ambiguity,summary}`. ri/ri_tol default null; other defaults as shown.
   Optional `ionization` is echoed; it does not infer compatibility.
7. **`labeling/correct`**
   Request `{"measured":[0.8,0.15,0.05],"formula":"C2","tracer":"13C",
   "tracer_purity":0.99,"charge":1,"derivatization":null}`.
   Response `{corrected_fractions:[...],fractional_enrichment,mean_enrichment,
   labeled_molecule_fraction,correction_matrix,residual_l2,residual_relative,
   rank,condition_number,column_coverage,measured_normalized,fitted_normalized,
   corrected_intensities,summary}`. measured/formula required; defaults as shown.
8. **`labeling/gas`**
   Request `{"channels":{"28":0.1,"29":0.4,"30":0.5},"species":"N2","tracer":"15N"}`.
   Response `{species:"N2",tracer:"15N",label_atom_fraction:0.7,
   isotopologue_fractions:[{nominal_mz:28,label_atoms:0,fraction:0.1,composition:{...}},...],
   residual_l2,channels,fitted_normalized,warnings,summary}`.
   All parameters required. Confirm upstream correction and any 17O assumption.
9. **`validate`**
   Request is any planned analysis body plus `"operation":"formula-search"`
   (or another suffix above, excluding validate). Optional `mass_range:[lo,hi]`,
   `scan_count`, `mz_unit:"m/z"|"Th"`, `polarity` and `calibration` support the
   preflight panel. Response `{valid:true|false,errors:[],warnings:[],summary}`.
   Checks local formula syntax, centroid declaration, charge/polarity/adduct,
   positive ranges/resolution/counts, units, required parameters and calibration
   presence without convolution, enumeration, reading files or fitting.
   A valid preflight does not guarantee a cached scan/file exists or is
   centroided: execution checks its actual data. No implicit centroiding.

Cached-scan input for library matching or isotope-assisted search replaces
inline peaks with `{"sha256":"<scan cache>","scan_index":0,...}`.
The route calls `store.load(ctx["data_dir"],sha256)` and `store.scan(...)`;
actual `centroided` and (if charge supplied) polarity are enforced. Inline
`centroided:true` cannot override a cached profile flag.
Missing library caches use `NotFound` (404); invalid data use ValueError.

## Templates and phase-2 panels

Templates are fixed operation names in `summary.template`, not free-form
engine choices: formula-parse, mass, isotope-pattern, gaussian-profile,
formula-search, library-load, library-identity, library-similarity,
natural-abundance-nnls, gas-isotopologues, chem-validate.
Defaults and limitations above should be displayed **before confirmation**;
then send the explicitly confirmed body. Do not guess polarity, ionization,
mass resolution, reagent purity or response calibration from a filename.

Phase 2 should offer:

* Neutral/ion mass cards with isotope-table version, signed charge and electron
  convention; formula parse diagnostics and unsupported-RDBE explanations.
* Stick/optional Gaussian isotope overlays with R, isotope probabilities,
  retained/displayed probability, and sample/model uncertainty notes.
* Formula candidate table with ppm, RDBE, each rule check, isotope similarity,
  total candidate count and top-score gap. Keep alternatives available.
* Query/library mirror spectra, direct/reverse/composite/neighbor scores,
  source record conditions and RI evidence; labels always remain candidates.
* Raw/fitted/corrected isotopologue bars, correction matrix/coverage, residual,
  mean/fractional enrichment, and explicit derivative retained atoms/purity.
* Gas isotopologue bars and total atom fraction with upstream fragmentation
  provenance, channel response confirmation and conditional 17O warning.

No shared-file change is required for these routes: `routes_chem.py` is
auto-discovered. HR-MS/GC-MS should call the Python API directly for pure
computation; centroids and selected isotope clusters come from their modules.
Online-MS should call gas enrichment only after its own fragmentation and
response calibration. Full-instrument integration and UI rendering remain
phase-2 work, outside this worker's file ownership.

## Polish 2：参考记录与保守去重

`POST /api/ms/chem/library/record` 请求
`{"library_sha256":"<sha>","record_id":"7228"}`，返回 `{record,summary}`。
record 包括原 id/name/formula/mw/cas/ri/exact_mass/rt_min/peaks/metadata；
原许可、能量、离子模式、来源、INCHIKEY、SMILES 等字段不改写。
仅从该 SHA 的现有库缓存查找；无库/无记录为 NotFound（HTTP 404），非法 SHA
或非字符串/空 record_id 为 ValueError。该路由不重载源文件，也不要求质心声明。
`chem/validate operation="library/record"` 只检查请求形状，不查缓存。

match 和 match-batch 默认 `group_duplicates:true`。名称做 Unicode NFKC、casefold、
首尾/连续空白归一，再与按质量排序并合并相同质量后的**完全相同数值峰表**组成键。
不做化学同义词、标点、异构体、衍生物或相对强度缩放归并；同名称的不同实测谱仍是不同组。
group_id 为该规范键的完整 SHA-256，跨加载稳定；需要连同 library_sha256 使用。
每个 hit 保留全部旧字段，增加 record_id（等于 id）、group_id/group_size/group_record_ids。
组内得分最高的合格记录代表该组，平分沿用原排名顺序；RI 条件仍逐记录生效。
组记录清单包含所有源记录，即使其中某条被 RI 筛除，许可应逐个通过 record 接口核对。

显式近似检索的 K 预筛在分组开启时选前 K 个不同组，并精算这些组内所有合格记录，
避免重复谱占满预算。`group_duplicates:false` 返回逐记录列表；近似检索时使用 K 记录
预筛，默认仍完整评分；所有新分组字段仍提供。
旧 ambiguity.candidate_count/scored_candidates/top1_top2_score_gap 仍是逐记录计数/分差；
新增 distinct_candidate_count（全体 RI 合格记录的不同组数）、scored_distinct_candidates、
top1_top2_distinct_gap（已精算不同组分差，少于两组为 null）。ambiguous 使用不同组
分差<0.05，避免相同源谱重复产生假歧义；不同实测谱仍可使同名候选有真实谱型歧义。
字段保留但语义修正如上，消费者应展示 distinct 分差；不是化学身份唯一性或全库后验概率。

summary 增加 group_duplicates、duplicate_group_definition、library_groups。
分组不改动或丢弃原库记录，仍可通过每个 record_id 逐条检查来源和谱图。
有限 K 对复合排名仍无全局保证；Polish 3 已关闭默认预筛并回退完整评分，修复
Polish 2 默认输入上抽样 top-5 与穷举不一致的问题；下面数字为历史有限 K 结果。

### Polish 2 实测汇总

同一外部 MS-DIAL 库 28,220 条归为 **14,157 组**（14,063 条重复记录）；组大小
分布为 212 个单条组、13,886 个双条组、59 个四条组。未丢弃记录或许可证。
同一 481 条原始工作表参考 RT，沿用二期 evaluate.py 的名称规范化、分子式及
MW±0.5 Da 弱核对规则；无 RI、top=5、K=200。冻结 addbab5 重跑基线：

| 查询准备 | 名称 top-1 / top-5 | 分子式 top-1 / top-5 | MW top-1 / top-5 |
| --- | ---: | ---: | ---: |
| 审计旧默认 0.1 Da、无残差阈值、逐记录 | 3 / 3 | 20 / 35 | 59 / 67 |
| 二期明确 1 Da、无残差阈值、逐记录 | 6 / 7 | 51 / 88 | 135 / 164 |
| 新 auto、0.1% 阈值、逐记录 | 4 / 5 | 74 / 105 | 152 / 183 |
| 新 auto、0.1% 阈值、分组默认 | 4 / 8 | 74 / 115 | 152 / 190 |

分母均481。**相对二期基线，名称 top-1 从6降为4**；不能只报告其他上升的数字。
469 条自动判 nominal；12 条因所选扫描中出现整数箱碰撞而保守回退 exact。
二期 evaluate.py 的 2000 条库样本/20 条等间距查询上，新默认前五名与穷举仅
**17/20** 相同，旧输入为20/20。该限制只保留在 Polish 3 显式近似模式，默认完整评分。
这些都是与用户导出候选的一致性，不是独立鉴定正确率，低字面覆盖率仍未解决。

另对全部481条按固定种子20261202无放回随机选20条，全部判为nominal，逐一看了
0.1 Da/auto 和 auto/候选参考两组镜像；独立字典分箱对20份未过滤净谱逐点数值核对通过。
未见整数归并引入新主峰，但合并细箱可改变相对强度，多份候选与谱图明显不符。
该抽样不能证明所有弱离子保真或化学身份。完整谱、镜像、逐项视觉记录和逐查询检索
保存在任务指定外部目录，不在仓库分发用户数据或谱库。

### Polish 3：默认完整评分验证

同一 481 条查询重新从原扫描缓存和工作表 RT 提取，与 Polish 2 auto/默认阈值输入
逐点相同；使用全部 28,220 条记录、14,157 组。最终默认有 **481/481** 的有序
top-5 ID、分数、完整 hit 和 ambiguity 与冻结的修改前逐记录穷举实现完全相同。
名称 top-1/top-5 为 **4/8**，分子式 **74/115**，MW±0.5 Da **151/190**；
MW top-1 比历史有限 K 的152少1，保留该差异，不以用户导出名称调参。
这些仍只是与 GCMSsolution NIST 检索结果（用户导出）的一致性。
实际单查询、71 条批次、481 条批次分别为 **0.629 / 73.161 / 488.746 秒**，
共用已准备索引，不含文件加载、谱提取、HTTP/JSON；相关测试曾短暂并行运行，
共享主机计时不是隔离基准或加速比。完整评分比有限 K 近似路径更慢。
两个合成回归覆盖复合分数反转与小数质量跨名义箱边界导致的预筛漏检；默认均与穷举一致。
完整逐查询结果、冻结参考实现及命令保存在本轮任务指定外部输出目录。
