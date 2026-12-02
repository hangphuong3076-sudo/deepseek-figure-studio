# 在线 MS 参考依据与证据边界

核验日期：2026-12-02。数值来自实际下载/打开的资料；没有用记忆补写缺失谱或仪器设置。
下载脚本、原 JCAMP、研究网页临时保存在本 worktree 的 git-ignored `docs/optimization/online-research/`，不提交谱库。
提交的是用户要求的少量气体相对碎片矩阵，不提供 NIST/Wiley 搜索谱库或候选鉴定功能。

## 仪器布局

### QUADERA

[Pfeiffer QUADERA Help 4.50，ENEA 保存的厂家手册](https://www.afs.enea.it/project/protosphera/Proto-Sphera_Full_Documents/Documentazione_Macchina/SPHERA/task_diagnostiche/progetto_vuoto/vuoto/QMG220/quadera.pdf)，
印刷 p.86 / PDF p.96：原文短摘录 “ASCII will export the displayed data in the text-only format.”
同页说明分隔符、日期、十进制逗号取决于操作系统区域设置。
支持 analog spectrum 和 MID 的依据还包括 p.91 Trend / MID 说明；实现不推断区域日期格式，而用相对时间。

真实布局依据 [CyanoTools 自带示例](https://www.cyano.tools/MIMS)，
[上游 QUADERA 文件](https://raw.githubusercontent.com/Zastupic/cyano-tools/main/website/static/files/examples/mims/Example%20file%20Quadera.asc)：

```text
Sourcefile<TAB>20130121 072818 Tomas.qmp
<空><TAB><空><TAB>32<TAB><空><TAB><空><TAB>40 ...
Time<TAB>Time Relative [s]<TAB>Ion Current [A]<TAB>Time<TAB>Time Relative [s]<TAB>Ion Current [A] ...
...<TAB>0.000<TAB>1.350171e-008<TAB>...<TAB>0.543<TAB>9.062092e-010 ...
```

这些是每质量独立三列；尾部某些通道比其他通道少一个点。不能合并行号当作同一时刻。
公开文件 license 与大小见 `mcp/fixtures/instruments/SOURCES-ms_online.md`。
只声称该 MID 布局真实验证；analog/bar 单谱子集仅合成验证。

### PV MassSpec

[厂家补充说明](https://www.shop.buschgroup.com/api/empolis/resource/environment/project1_p/documents/pfeifferSharepointProd/1514-bg6003ben_e.pdf)
说明 ASCII 导出，但没有完整数值样本。
[ixdat PVMassSpec 格式文档](https://ixdat.readthedocs.io/en/user_ready/_modules/ixdat/readers/pfeiffer.html)
提供布局证据：制表符、列标题位于第 7 行、`Time Relative (sec)`、`<x>_amu`。
仅阅读布局，解析器为本轮自行用 stdlib csv 编写，没有复制第三方实现；没有引入 pandas。
未取得许可核实的真实 PV MassSpec 文件，所以按文档实现、未用真实文件验证。

### Hiden

[厂家 MASsoft PC 软件说明](https://www.hidenanalytical.com/wp-content/uploads/2019/10/MASsoft-PC-Win-10-Software.pdf)
PDF p.2 支持 MID、bar/profile、数据导出；原文短摘录 “Data is automatically saved, and can be exported on the fly and/or post acquisition.”
实际 CSV 数值布局来自 [上游 MASsoft 7 示例](https://raw.githubusercontent.com/Zastupic/cyano-tools/main/website/static/files/examples/mims/Example%20file%20MassSoft%207.csv)：

```text
0000004391,scans,0000000078,DataLength
"Scan ID","Mode","Input","Scanned","Start","Stop","Increment","Dwell","Settle","RS","RelSEM"
"Scan 1","RGA","Faraday","mass",14.00,14.00,0.01,100.000%,100.000%,0.623000,1.000000,
"electron-energy",70.0,"V"
"emission",250.000,"uA"
"Time","ms","Nitrogen","Oxygen","Argon","Carbon dioxide",
00:00:01,1532,6.21186e-08,2.34999e-07,2.14999e-08,8.29279e-08,
```

未把百分比 dwell 换算成毫秒，未将气体名当实际扫描质量，未补写缺失强度单位。
QGA / HPR 只有显式质量表头子集的合成验证，无完整版本兼容性声明。
尝试访问厂家 MASsoft V7 training manual PDF 链接已重定向成产品页，不能作为已读完整手册。

### SRS / MKS / Inficon

[SRS RGA120 手册](https://www.thinksrs.com/downloads/pdfs/manuals/RGA120m.pdf)，Scan Data Saving：
可导出 CSV 文本；[厂家产品说明](https://www.thinksrs.com/products/rga120.html)列出 Torr/Bar/Pa/A。
SRS reader 仅支持带品牌标识和显式时间/质量标题的文本子集，不声称所有 legacy P-vs-T 结构可读。
[厂家 Analog Scan 文件说明](https://www.thinksrs.com/downloads/pdfs/other%20stuff/RGA_analog_scan_format.pdf)
实际是二进制 `.ANA`（`ANALOG_RGA_SCAN`），本轮明确未冒充为文本或加入未经样本验证的二进制解析。
未找到许可可核实的公开 SRS/MKS/Inficon RGA 文本样本；无 MKS/Inficon 专用实现。
通用 CSV 是本模块显式输入协议；对现有全部 32 个仪器夹具保存变更前检测结果并回归。

## 常数、DEMS 与 TPD

[BIPM SI defining constants](https://www.bipm.org/en/measurement-units/si-defining-constants) 数值表：

| e (C) | k (J/K) | N_A (mol^-1) |
|---|---|---|
| 1.602176634e-19 | 1.380649e-23 | 6.02214076e23 |

代码由此计算 F=e*N_A=96485.33212331002 C/mol、R=k*N_A=8.31446261815324 J/(mol K)。
[BIPM SI Brochure](https://www.bipm.org/documents/20126/41483022/SI-Brochure-9.pdf) 英文 p.130，式 `t/°C=T/K−273.15`。
时间与 SI 前缀倍率来自同一 SI 单位定义；面积积分用梯形法，端点线性插值，未增加物理修正因子。

[Bondue, Koper & Tschulik, ACS Measurement Science Au 2023, DOI 10.1021/acsmeasuresciau.3c00009](https://pubs.acs.org/doi/10.1021/acsmeasuresciau.3c00009)，
[公开全文入口](https://pmc.ncbi.nlm.nih.gov/articles/PMC10436368/)，eq.(1)：
`I_I(x)=I_F(x)/(z F) * N(x) * K°(x) = I_F(x)/(z F) * K*(x)`。
因此本实现定义 K* 的单位为 C/mol，包含传输效率 N；由已知反应电荷标定时显式保留已知 FE。
检索索引可读取该式；直接打开 ACS/PMC 正文遇到访问/验证码限制，未声称通读全文。
H2 空白析出校准例子还来自 [Bondue et al., JACS 2021, DOI 10.1021/jacs.0c10397](https://pubs.acs.org/doi/10.1021/jacs.0c10397)
的 Calibration 段索引内容：无 CO2 的规定实验条件下 H2 FE=100%。这不是对任意电极/电解液的通用保证。
Q_product=n F*(Q_MS/K*)，FE=Q_product/Q_EC 是上述定义和法拉第定律的推导；n 不默认。

[Redhead, Thermal desorption of gases, Vacuum 12 (1962) 203–211](https://doi.org/10.1016/0042-207X(62)90978-8)
可读摘要说明一级反应可由峰温估算能量；本轮未取得原文全文。
公式的可读依据为 [Ligterink & Minissale 2023](https://doi.org/10.1051/0004-6361/202346436)
及[作者预印本](https://arxiv.org/abs/2306.09071)，式：
`E/R=Tp*[ln(nu*Tp/beta)-3.64]`，此处 E/R 的单位为 K。
全文网页打不开，检索索引已提供相同公式；不把无法核实的指前因子写成事实。
`prefactor_s` 必须由用户显式给出，作为假设回显；没有默认 1e13 s^-1。

[Kissinger, NBS 57 (1956) p.217](https://upload.wikimedia.org/wikipedia/commons/1/1e/Variation_of_peak_temperature_with_heating_rate_in_differential_thermal_analysis_%28IA_jresv57n4p217%29.pdf)
的公开扫描，及 [Vyazovkin 2020, Kissinger Method in Kinetics of Materials](https://pmc.ncbi.nlm.nih.gov/articles/PMC7357084/)，
使用式 `ln(beta/Tp²)=constant−E/(R Tp)`；斜率为 -E/R。
至少三个不同速率是本实现的**经验最低数据规则**（两点无法检查直线残差），不是原理论常数。
Redhead 时间日志的恒速一致性 1% 容差同样是**经验默认值**。
条件数警告阈值 1e6、generic CSV 至少两质量列均是**经验默认/工程规则**，没有冒称文献定论。
气体标准曲线默认零截距是**经验默认值**：假设信号已扣背景；可显式改截距或拟合。

噪声与模型系统误差没有混成一个置信区间：unmix 返回观测残差；Kissinger 返回回归残差/R²。
它们都不包括谱差异、标定、传输效率、再吸附、多步骤动力学等系统误差。

## NIST 相对碎片矩阵

全部数值由实际下载的 WebBook JCAMP `##PEAK TABLE` 读取，基峰全谱最大值归一化为 1；
未按测到的通道子集重新归一化。JSON 存储每谱 URL、原文件 SHA-256、NIST 编号及能量状态。
原谱具有 NIST 版权声明，本仓库不分发原 JCAMP 或 NIST/Wiley 谱库；仅保留任务指定气体的相对数值矩阵。
WebBook 文件没有 electron-energy 字段，不能声称谱值已核实为 EI 70 eV：
**70 eV 为经验默认使用条件**，每次用预设解混均警告，用户标定谱可逐物种覆盖。
He 的 `Spectrum not found.` 是实际端点响应，故不杜撰 `4:1` 的 NIST 谱。

下表为实际使用的原始数值（m/z:相对强度；除以每行最大值即 JSON 中 relative）。

| Species | NIST mass-spec no. / JCAMP URL | PEAK TABLE |
|---|---|---|
| H2 | [245692](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C1333740&Index=0&Type=Mass) | 1:210, 2:9999 |
| He | [unavailable](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C7440597&Index=0&Type=Mass) | Spectrum not found. |
| CH4 | [61313](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C74828&Index=0&Type=Mass) | 12:380, 13:1069, 14:2042, 15:8879, 16:9999, 17:164 |
| H2O | [7](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C7732185&Index=0&Type=Mass) | 16:90, 17:2122, 18:9999, 19:50, 20:30 |
| NH3 | [6](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C7664417&Index=0&Type=Mass) | 14:220, 15:751, 16:8007, 17:9999, 18:40 |
| N2 | [61309](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C7727379&Index=0&Type=Mass) | 14:1379, 28:9999, 29:74 |
| CO | [19](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C630080&Index=0&Type=Mass) | 12:470, 16:170, 28:9999, 29:120 |
| C2H4 | [18814](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C74851&Index=0&Type=Mass) | 2:10, 12:50, 13:90, 14:210, 15:30, 24:230, 25:781, 26:5295, 27:6236, 28:9999, 29:230, 30:10 |
| C2H6 | [23](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C74840&Index=0&Type=Mass) | 2:20, 12:40, 13:100, 14:300, 15:440, 16:10, 24:50, 25:350, 26:2322, 27:3323, 28:9999, 29:2152, 30:2622, 31:50 |
| O2 | [61306](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C7782447&Index=0&Type=Mass) | 16:2180, 32:9999 |
| Ar | [34321](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C7440371&Index=0&Type=Mass) | 20:1462, 36:30, 38:5, 40:9999 |
| CO2 | [69](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C124389&Index=0&Type=Mass) | 12:871, 16:961, 22:190, 28:981, 29:10, 44:9999, 45:120, 46:40 |
| N2O | [70](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C10024972&Index=0&Type=Mass) | 14:1291, 15:10, 16:500, 28:1081, 29:10, 30:3113, 31:10, 44:9999, 45:70 |
| NO | [31](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C10102439&Index=0&Type=Mass) | 14:751, 15:240, 16:150, 30:9999, 31:40, 32:20 |
| CH3OH | [229809](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C67561&Index=0&Type=Mass) | 2:30, 12:20, 13:60, 14:169, 15:1239, 16:10, 17:30, 18:70, 19:10, 28:459, 29:4459, 30:649, 31:9999, 32:7439, 33:119, 34:10 |
| C2H5OH | [118507](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C64175&Index=0&Type=Mass) | 12:20, 13:139, 14:145, 15:664, 17:70, 18:55, 19:279, 24:61, 25:246, 26:985, 27:2241, 28:345, 29:2985, 30:812, 31:9999, 33:31, 41:137, 42:474, 43:1144, 44:71, 45:5149, 46:2163, 47:73 |
| HCOOH | [81](https://webbook.nist.gov/cgi/cbook.cgi?JCAMP=C64186&Index=0&Type=Mass) | 12:330, 13:290, 14:40, 16:520, 17:1712, 19:20, 28:1722, 29:9999, 30:170, 31:60, 32:20, 44:1001, 45:4764, 46:6095, 47:100, 48:30 |
