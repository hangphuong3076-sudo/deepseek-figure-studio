# Shimadzu QGD 与 GCMSsolution 峰表导入

`shimadzu_qgd` 通过现有自注册机制接入仪器导入，技术类型 `gcms`。识别要求 `.qgd` 扩展名与完整 OLE 魔数同时成立；缺少 `GCMS Raw Data` 必需流时明确提示可能为仅 GC 数据。实现无新增依赖，不使用 xlrd compdoc 读取 QGD。[规范和来源](../references/ms/qgd.md)

## 容器与扫描布局

`instruments.cfb.CompoundFile(raw)` 接受文件 bytes；`list_streams()` 返回不含根目录名、以 `/` 分隔的流路径，`read_stream("GCMS Raw Data/MS Raw Data")` 返回流 bytes。支持 MS-CFB v3/512 字节和 v4/4096 字节扇区、头部及外置 DIFAT、FAT、miniFAT、64 字节 mini-stream。按目录左右兄弟/子节点指针遍历红黑树并展平，不依赖树排序或平衡性，也不校验红黑颜色约束。检查魔数、版本/字节序/扇区参数、分配表计数与标记、目录引用、链循环、扇区边界和流长度。构造时校验所有可达流的扇区归属，交叉链接报中文错误：普通扇区由 FAT、DIFAT、目录、miniFAT、根 mini-stream 容器或普通流分别占用；容器内部的 64 字节 mini-sector 另行检查，允许多个互不重叠的小流共享同一容器。v3 忽略流长度的高 DWORD，符合规范的旧实现兼容要求；流链容量可大于声明长度，返回时截取声明长度，但多余链容量仍属于该流，不能被另一个流占用。错误为中文。

本 reader 的 QGD 布局来自本轮任务简报与私有数据交叉核验，**不是厂商公开的 QGD 规范**。

| 流/记录字段 | 布局 | 校验 |
| --- | --- | --- |
| `GCMS Raw Data/Retention Time` | int32 LE，毫秒/扫描 | 非负、严格递增 |
| `Spectrum Index` | uint32 LE，记录在 `MS Raw Data` 中的字节偏移 | 从 0 开始、严格递增、不越界 |
| `TIC Data` | int64 LE，存储的总离子强度 | 与 RT 扫描数一致、非负 |
| 记录 +0/+4 | uint32 扫描编号/RT 毫秒 | 编号必须等于 0-based 索引，RT 必须逐扫描相等 |
| 记录 +20/+22 | uint16 强度字节宽度 w/点数 n | 只验证 w=2 或 3 |
| 记录 +32 | n 对 `uint16 m/z×20` 与 w 字节无符号小端强度 | 长度必须是 `32+n×(2+w)`，最后一条也检查到流尾 |

不按整数质量重新分箱；m/z 保留 0.05 的存储精度，强度原值转 float64。逐扫描 m/z 必须为正且递增。未知 w、截断、编号/时间/长度不一致均报错；不尝试猜测其他 SIM/MRM 或不同代际记录布局。

输出 `ms_scans`：`rt_min/mz/intensity` 为 float64；`offsets` 为 int64；`ms_level/polarity` 为 int8；`centroided` 为 bool。时间为分钟，MS level=1。极性 +1 的依据是任务提供并已用于核验的 EI 正离子采集背景，**未独立解码极性或电离字段**，该限制进入 acquisition 和 warnings。`centroided=true` 表示这些约 1 Da 采样的名义质量条谱供棒谱/峰列表使用，不代表执行了轮廓质心化；个别质量点缺失，不填零或插值。不能据此宣称高分辨质量准确度。

TIC 块保留 `TIC Data`，BPC 块由每扫描最大强度计算，均使用分钟轴。逐扫描整数求和与 TIC 比较，`acquisition.tic_agreement` 给出 exact、匹配扫描数、最大绝对/相对差；不相符保留原 TIC 并警告。物理强度单位尚未验证，标为“存储强度（单位未验证）”。现有 `store.capture` 按原文件 SHA-256 写入 `ms_cache/<sha256>.npz`，转换为 `ms_store` 后现有 GC-MS 路由即可使用。

## 核验与元数据边界

10 个真实文件共 81,000 次扫描、31,670,712 个点：七个数组逐文件 `np.array_equal` 为 true，dtype 相同，原文件 SHA-256 与索引相等，81,000 个扫描强度和均与 TIC 精确相同。最终实测约 14 MB 文件的全部 CFB 流读取为 0.009–0.012 s；解码并构建数据集为 0.15–0.18 s（单次本机测量，非跨机器性能保证）。真实数据与详细校验输出只存于用户指定分析目录，不进入仓库。

简报的“390–391 点、偏离整数 ≤0.2”是近似描述：油相最少可为 389 点，油相最大偏离为 0.5、水相为 0.25；本实现不以这些近似值裁剪原始质量。每份文件 RT 0.5–27.496666… min，间隔 0.2 s；实际 m/z 范围 10–400.2。

已暴露字段均由扫描本身得到，或通过独立流交叉验证：

- `start_time_min/end_time_min/scan_interval_s/observed_mz_range` 来自 RT 和扫描数组。
- `MS Parameter` 长度恰为 600 时，+44/+48/+52 的 uint32 分别与第一 RT、最后 RT+间隔、全部相邻 RT 差一致，才暴露 `method_time_verified`；结束值明确标为排他的 27.5 min。
- +60/+62 的两个 uint16÷20 与观测条谱的四舍五入名义质量端点一致时，暴露 `nominal_scan_range_mz` 和证据说明；不把名义 400 写成实际最大 m/z。

调查但不暴露的候选：`File Property` 中有版本/账户、GBK“未知物”、原 `.qgd/.qgm/.qgt/.qgb` 路径及疑似时间戳，但样品名、字段语义/时区缺少独立依据；柱温流内浮点数组可组成与总时长相符的候选程序，`Column-1` 有 `wax` 与整数尺寸候选，但单位/标识未独立确认；电离、电子能量、源温等字段尚未证实。路径中的方法名不是方法内容的证据。

发现三个文件的 `MC Peak Table/MC Peak Table2` 非空，且 `Spectrum Table/Search Results/Spectrum Compound Name` 包含结构化数据和候选名称；其余文件大多为空或只有占位结构。`Ident Peak Table`/`Ident Peak Table 2` 在十份文件均为全零，`Compound Results` 只有短小结构，不能当作已解码结果。**尚未验证记录字段、积分单位或与导出表的对应关系，不对外返回内嵌表。** 完整文件级证据见任务报告指定的私有输出。

## 峰表路由

`POST /api/ms/gcms/peak-table/import`：

```json
{"path":"D:/本地/峰表.xlsx"}
```

或 `{"file_name":"峰表.xlsx","data_base64":"..."}`。模块限制原文件 50 MiB；现有共享 HTTP JSON 上限 64 MiB 会进一步限制接近上限的 base64 上传，见后文集成限制。导入不运行峰识别或跨运行对齐，响应是现有 HTTP `{"ok":true,"result":...}` 包装，result 严格遵循本轮契约：

```json
{"workbook":{"file_name":"峰表.xlsx","sha256":"..."},
 "runs":[{"sheet":"合成运行","run_label":"合成运行",
 "columns":{"rt_min":"保留时间","area":"峰面积"},
 "peaks":[{"row":2,"rt_min":1.25,"area":100,"area_pct":null,"area_pct_computed":100,
 "height":null,"height_pct":null,"formula":null,"name":null,"name_zh":null,"mw":null,
 "category":null,"cas":null,"si":null,"extra":{}}],"warnings":[]}],
 "skipped_sheets":[],"summary":{"source_label":"GCMSsolution NIST 检索结果（用户导出）"}}
```

支持 openpyxl 读取 xlsx、xlrd 读取 xls，以及 tab/comma/semicolon 普通分隔 csv/txt；文本支持 UTF-8、GBK/GB18030、带 BOM 的 UTF-16。根据表头名称映射，支持用户中文列和 GCMSsolution 常见 `Ret.Time/R.Time/Area/Area%/Height/Height%/Name/Formula/CAS/SI/MolWeight`。空白/合并表头与其他列作为 `extra`，空白列使用 `column_N`，重复列加 `@N`；不因列次序变化错位，也不读取嵌入式结构图片。

CSV/TXT 使用标准库 `csv.reader(strict=True)`，保留合法的带引号换行、转义双引号和空值；未闭合引号、闭合引号后非法字符等解析错误返回中文错误，含出错的物理行号与该记录的起始行号。即使表格被合法跳过，仍检查剩余文本，不返回部分成功。

工作表在逐行展开前执行资源预检：每张表的矩形工作量 **最大行号 × 最大列号不得超过 2,000,000**，空行、空列间隙也计入；行号不得超过 1,048,576，列号不得超过 16,384。XLSX 每个 worksheet XML 的 ZIP 声明解压大小不得超过 **50 MiB**，在打开该 XML 前检查；随后流式检查声明维度及实际行/单元格坐标，防止省略或缩小 dimension 后绕过预算。超限时返回含工作表名和原因的中文错误，用户应缩小范围或拆表。这些是本系统导入资源限制，不是仪器或化学阈值。XLSX 工作簿逐一核验声明工作表的关系及数据文件；缺失、重复引用、无效类型/XML 结构导致整次导入失败，不能以剩余表充当完整结果。合法的非峰表仍进入 `skipped_sheets`。

重复 RT 只作提示，经验容差仍为 0.002 min；按 RT 排序并滑动窗口统计所有配对，复杂度 O(n log n)，最多生成 **100 对** `possible_duplicates` 明细及对应逐对警告。明细按 RT 扫描选取后按源行号排序；超限时另有中文警告说明总数、展示数、省略数和全部峰行保留。`run.duplicate_diagnostics` 含 `total_pairs`、`detailed_pairs`、`omitted_pairs`、`truncated`、`detail_limit`；`summary.counts.possible_duplicate_pairs` 统计完整配对数，新增 `possible_duplicate_pairs_detailed` / `possible_duplicate_pairs_omitted`。没有截断时原有明细和警告不变；面积缺失时警告显示“未提供”，原峰及明细中的面积仍为 null。不会去重、合并或删除任何有效峰行。

多 RT 列判为汇总表并写入跳过原因，没有 RT 列也跳过。缺少/非法 RT 的合计、备注行不算峰并警告；其他非法数值变 null，原单元格保留在 extra。工作表遇到单独的 `[Spectrum Process Table]` 等分节标记便停止，防止将后面的光谱处理行当作峰；这只是工作表区域边界，**不等于实现分节 ASCII 协议**。未找到可验证的 GCMSsolution `[MC Peak Table]/[Peak Table]` ASCII 布局公开规范，分节文本明确拒绝，用户可另导出普通分隔表。

文件 `area_pct` 保留原值（空就是 null）；`area_pct_computed` 仅以该表有效峰行的面积和计算，不冒充仪器报告值。**峰面积百分比不等于质量百分比或浓度，未应用响应因子。** 名称保持为“GCMSsolution NIST 检索结果（用户导出）”候选，不是本系统鉴定。分子式不修字；复用 `ms.chem` 检查单同位素/平均质量，**经验默认值**为与两者较近的差大于 1 Da 时警告；解析失败同样只警告。此容差用于兼容整数/平均 MW 的粗核对，不是化学鉴定标准。summary 回显容差、面积来源、警告和统计。

真实两份工作簿均返回 6 张可导入表，峰行数依序为 98、91、89、100、103、89；汇总表各跳过 1 张。最后的 Sheet3 在第 92 行分节处截断，保留前面 89 个峰；它与其他油相表内容有重叠，UI 应让用户选择单次运行，不能把所有工作表暗中合并统计。标注版的五个油相表 area_pct/height_pct 都保留 null。逐表列映射、公式核对和警告数量见私有验证 JSON 与任务报告。

## 相似度导入与内嵌检索结果调查（polish1）

普通表格新增 `peak.similarity`（源数值或 null，兼容 si 同值）、`run.similarity_column`（原表头或 null）、`run.similarity_scale` 和 `similarity_scale_ambiguous`。支持 SI、Similarity、Similarity Index、相似度、相似度(%)、Sim.、Match；CompName 也映射为 name。表头/单元格显式尺度优先于数值范围推断，0–1/0–100 范围有歧义必须提示；不把 SI 当作概率，不偷偷归一化。含 Hit#/Hit #/Hit 排名列的长表只导入第一候选（数值 1 或 Hit 1/Hit #1），其他候选行明确告警并跳过，防止重复计算同一积分面积。分节 ASCII、PDF 排版和宽式 Hit 1 分组仍不猜测解析；证据、尺度与限制见 [报告规则依据](../references/ms/reporting.md)。

三个有数据的文件再次按记录核对：HTL-320-oil 与 HTL-340-oil 均 N=80，ap-280 N=82；Search Results 长度为 12+N×208，Spectrum Table 为 16+N×72，Spectrum Compound Name 为 16+N×136，MC Peak Table 为 N×208。调查候选偏移如下，**不是可泛化的产品读取协议**：

- 名称：Spectrum Compound Name 每记录 +8 的 128 字节 NUL 字符串，与 MC Peak Table 每记录 +80 字符串在 80/80/82 条内部吻合。
- MC Peak Table +4 uint32 毫秒疑似插值峰顶 RT；Spectrum Table +12 uint32 毫秒是对应谱扫描 RT，二者不能混称。
- 与标注 xlsx 按去首尾空格后的完整 Name 匹配，HTL-320-oil 为 63/80，HTL-340-oil 为 59/80；再要求 RT 与三位小数导出精度一致（差≤0.000500001 min），同时吻合为 **62/80、54/80**。其余记录未获交叉验证，不能当作现有 xlsx 的替代；ap-280 无对应 xlsx 表。
- Search Results 每记录首 uint16 疑似候选数；+8 起每 8 字节疑似 uint32 库条目、uint16 库序号、uint16 分数。数值形态像 SI，但 xlsx 无 SI 可独立核实，因此仅在用户 F: 分析目录的 `qgd_search_investigation.json` 以 **unverified_similarity** 保存。未找到可独立核对的 CAS/Formula 字段；库条目号不等于 CAS。

**reader 未作检索字段扩展，任何上述候选都不通过 reader 暴露。** 用户需从同一份已保存 qgd 的 GCMSsolution 处理结果导出：峰号、峰顶 RT、谱扫描 RT、Hit#、CompName、SI/Similarity（附分数尺度）、库名/条目号、CAS、Formula；每峰首候选及若干峰的全部候选都要包含。只有与该导出逐项吻合，才可将 SI 字段升级为产品功能；不能仅凭 0–100 的形态认定其含义。

## 测试与集成

`mcp/test_ms_qgd.py` 内建独立最小 CFB writer，生成 v3/v4、mini-stream、多扇区、外置 DIFAT 与 w=2/3 已知扫描，覆盖损坏输入、自动注册、HTTP 导入→缓存→色谱；真实十文件测试缺数据时跳过。`mcp/test_ms_peak_tables.py` 使用 openpyxl 生成工作簿、手写小型 BIFF8 验证 xlrd 路径，并核对真实两工作簿。

没有修改共享注册表、store、viewer。集成时唯一需要共享文件配合的是：若要求 HTTP 也能上传整个 50 MiB 原文件，需由共享文件所有者调整 `viewer.py::_handle_ms` 的 JSON 请求上限到至少 `4*((50*1024*1024+2)//3)+65536`；目前本地 path 和直接 Python/base64 调用支持完整 50 MiB，小文件 HTTP 已验证。
