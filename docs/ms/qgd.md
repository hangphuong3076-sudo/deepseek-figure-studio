# Shimadzu QGD 与 GCMSsolution 峰表导入

`shimadzu_qgd` 通过现有自注册机制接入仪器导入，技术类型 `gcms`。识别要求 `.qgd` 扩展名与完整 OLE 魔数同时成立；缺少 `GCMS Raw Data` 必需流时明确提示可能为仅 GC 数据。实现无新增依赖，不使用 xlrd compdoc 读取 QGD。[规范和来源](../references/ms/qgd.md)

## 容器与扫描布局

`instruments.cfb.CompoundFile(raw)` 接受文件 bytes；`list_streams()` 返回不含根目录名、以 `/` 分隔的流路径，`read_stream("GCMS Raw Data/MS Raw Data")` 返回流 bytes。支持 MS-CFB v3/512 字节和 v4/4096 字节扇区、头部及外置 DIFAT、FAT、miniFAT、64 字节 mini-stream。按目录左右兄弟/子节点指针遍历红黑树并展平，不依赖树排序或平衡性，也不校验红黑颜色约束。检查魔数、版本/字节序/扇区参数、分配表计数与标记、目录引用、链循环、扇区边界和流长度。v3 忽略流长度的高 DWORD，符合规范的旧实现兼容要求；流链容量可大于声明长度，返回时截取声明长度。错误为中文。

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

多 RT 列判为汇总表并写入跳过原因，没有 RT 列也跳过。缺少/非法 RT 的合计、备注行不算峰并警告；其他非法数值变 null，原单元格保留在 extra。工作表遇到单独的 `[Spectrum Process Table]` 等分节标记便停止，防止将后面的光谱处理行当作峰；这只是工作表区域边界，**不等于实现分节 ASCII 协议**。未找到可验证的 GCMSsolution `[MC Peak Table]/[Peak Table]` ASCII 布局公开规范，分节文本明确拒绝，用户可另导出普通分隔表。

文件 `area_pct` 保留原值（空就是 null）；`area_pct_computed` 仅以该表有效峰行的面积和计算，不冒充仪器报告值。**峰面积百分比不等于质量百分比或浓度，未应用响应因子。** 名称保持为“GCMSsolution NIST 检索结果（用户导出）”候选，不是本系统鉴定。分子式不修字；复用 `ms.chem` 检查单同位素/平均质量，**经验默认值**为与两者较近的差大于 1 Da 时警告；解析失败同样只警告。此容差用于兼容整数/平均 MW 的粗核对，不是化学鉴定标准。summary 回显容差、面积来源、警告和统计。

真实两份工作簿均返回 6 张可导入表，峰行数依序为 98、91、89、100、103、89；汇总表各跳过 1 张。最后的 Sheet3 在第 92 行分节处截断，保留前面 89 个峰；它与其他油相表内容有重叠，UI 应让用户选择单次运行，不能把所有工作表暗中合并统计。标注版的五个油相表 area_pct/height_pct 都保留 null。逐表列映射、公式核对和警告数量见私有验证 JSON 与任务报告。

## 测试与集成

`mcp/test_ms_qgd.py` 内建独立最小 CFB writer，生成 v3/v4、mini-stream、多扇区、外置 DIFAT 与 w=2/3 已知扫描，覆盖损坏输入、自动注册、HTTP 导入→缓存→色谱；真实十文件测试缺数据时跳过。`mcp/test_ms_peak_tables.py` 使用 openpyxl 生成工作簿、手写小型 BIFF8 验证 xlrd 路径，并核对真实两工作簿。

没有修改共享注册表、store、viewer。集成时唯一需要共享文件配合的是：若要求 HTTP 也能上传整个 50 MiB 原文件，需由共享文件所有者调整 `viewer.py::_handle_ms` 的 JSON 请求上限到至少 `4*((50*1024*1024+2)//3)+65536`；目前本地 path 和直接 Python/base64 调用支持完整 50 MiB，小文件 HTTP 已验证。
