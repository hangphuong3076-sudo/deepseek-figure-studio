# QGD / CFB / 峰表来源

核查日期：2026-12-02。实现为独立编写，没有复制第三方读取器代码，没有增加依赖。MS-CFB 是容器公开标准；下列厂商报表只能证明名称及字段存在，不能作为 QGD 二进制字段规范。

## Microsoft MS-CFB

| 章节及 URL | 短摘录 | 实现范围 |
| --- | --- | --- |
| [§2.2 Compound File Header](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-cfb/05060311-bfce-4b12-874d-71fd4ce63aea) | “If Major Version is 3, the Sector Shift MUST be 0x0009” | OLE 魔数、v3/512 与 v4/4096、LE 字节序、mini shift=6、cutoff=4096、计数/头填充 |
| [§2.3 FAT Sectors](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-cfb/30e1013a-a0ff-4404-9ccf-d75d835ff404) | “(sector number + 1) x Sector Size” | 小端 FAT、特殊扇区标记、标准链、文件偏移 |
| [§2.4 Mini FAT Sectors](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-cfb/c5d235f7-b73c-4ec5-bf8d-5c08306cd023) | “sector number x 64 bytes” | miniFAT 自身通过 FAT 分配，根 mini-stream 及 64 字节小扇区 |
| [§2.5 DIFAT Sectors](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-cfb/0afa4e43-b18f-432a-9917-4f276eca7a73) | “the first 109 FAT sectors are represented within the header itself” | 头部 109 项、外置 DIFAT 尾指针与结束标记 |
| [§2.6 Directory Sectors](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-cfb/a94d7445-c4be-49cd-b6b9-2f4abc663817) | “the root storage directory entry as the first directory entry at stream ID 0” | 目录 FAT 链、根对象 |
| [§2.6.1 Directory Entry](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-cfb/60fe8611-66c3-496b-b70d-a504c94c9ace)（[同规范日文站点内容](https://learn.microsoft.com/ja-jp/openspecs/windows_protocols/ms-cfb/60fe8611-66c3-496b-b70d-a504c94c9ace)） | “The directory entry size is fixed at 128 bytes.” | UTF-16LE 名称、对象类型、左右兄弟与 child 指针、起始扇区与大小；遍历红黑树，不验证颜色/平衡或实现厂商特定的名称大小写比较 |
| [§2.6.2 Root Directory Entry](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-cfb/026fde6e-143d-41bf-a7da-c08b2130d50e) | “store the size and starting sector for the mini stream” | 根 mini-stream 大小、起点 |
| [§2.6.3 Other Directory Entries](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-cfb/b37413bb-f3ef-4adc-b18e-29bddd62c26e) | “current implementations MUST accept uninitialized high DWORD for the Stream Size field” | v3 只用低 DWORD；小于 4096 字节通过 miniFAT，较大的走 FAT |
| [§2.7 User-Defined Data Sectors](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-cfb/b089deda-be20-4b4a-aad5-fbe68bb19672) | “greater than or equal to the stream size” | 保证链容量容纳声明流，允许尾部额外容量，截取实际声明字节 |
| [§2.9 Size Limits](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-cfb/d4c8084a-e583-473f-b2f4-4af13b3101d9) | “at least three sectors in length” | 最小头/FAT/目录长度检查；大文件入口继续沿用项目既有仪器文件上限 |

英文 §2.6.1 页面本次部分正文未显示；同一 Microsoft 规范的其他语言站点返回了字段全文。未使用不明来源的 CFB 实现补齐代码。

## GCMSsolution 可见报表与导出范围

- [Shimadzu Analysis Guidebook: Pharmaceutical Analyses，Clinical and Forensic Medicine 章节，印刷页 75 / PDF 页 79](https://www.shimadzu.co.kr/sites/shimadzu.co.kr/files/pim/pim_document_file/brochures/9755/jpz12004.pdf#page=79)：原厂截图的列头短摘录为 “Name, Ret.Time, m/z, Area, Height, Search, SI”。支持英文名、RT、面积、峰高、相似度字段确实存在；并不证明某个分隔文本的字节/分节格式。
- [Anschütz，硕士论文附录 C，PDF 页 100](https://monami.hs-mittweida.de/frontdoor/deliver/index/docId/15769/file/Master_thesis_Ansch%C3%BCtz_Sari_52323.pdf#page=100)：实验者本人给出的 GCMSsolution Qualitative Table 截图，短摘录 “Ret.Time | Area | Area% | Height | Height% | Name”。本次检索可读该截图描述，直接下载端点未成功，不据此声称验证分节 ASCII。
- [Reaction Chemistry & Engineering 2024，d3re00674c 补充材料，PDF 页 3–4](https://www.rsc.org/suppdata/d3/re/d3re00674c/d3re00674c1.pdf#page=3)：原始 GCMSsolution 报表列有 “Peak# R.Time I.Time F.Time Area Area%”，后续检索报表字段有 “SI:70 Formula:C8 H12 O CAS:10054-74-7 MolWeight:124”。这说明 `R.Time/Formula/CAS/MolWeight/SI` 的实际拼写；不据此解释 SI 为概率，也不从候选名称声称鉴定。
- 实际中文表头直接来自任务指定、只读的两份 xlsx 文件。`化学名/类别` 为用户标注而非读取器生成。未知列和空白表头列不猜测含义，保留在 extra。

没有找到可以验证 `[MC Peak Table]` / `[Peak Table]` ASCII 分节完整布局的原厂公开规范，因此实现仅支持普通分隔表，对分节文本明确报错。没有采用搜索命中的第三方 QGD 读取器代码或关于未验证字段的推测。

## QGD 私有核验依据

任务 `common.md` 提供四条扫描流、32 字节头、m/z×20、2/3 字节强度布局；本轮以全部 10 个原文件与独立预解码缓存进行数组级比对，并用每扫描 TIC 作独立冗余校验。RT ms→min 为 ÷60000；m/z 为存储 uint16÷20，均由给定布局和真实数据核验，不冒称源于公开厂商规范。

MS Parameter +44/+48/+52 的三个 uint32 与 RT 流全扫描相互验证；+60/+62 uint16÷20 与观测名义质量端点验证。EI 正离子背景由任务与样本范围提供，未验证对应二进制位，必须保留该推断依据。条谱语义来自每扫描约 389–391 点、约 1 Da 采样及缓存约定；没有实施质心化算法。原始数值比简报近似描述更宽，见 [布局文档](../../ms/qgd.md)。

私有原始数据、预解码缓存、文件路径细节、逐表结果和截图不提交；任务报告给出本机证据路径。

## 公式/MW 与经验值

复用 `ms.chem.parse_formula/monoisotopic_mass/average_mass` 以及其 NIST 同位素数据，具体物理常数来源沿用 [chem 引用](chem.md)。分子量差的 **1 Da 是经验默认值**，用于粗核对整数 MW 或平均 MW，不来自厂商精度规格，不修正原单元格。面积归一化 `area / Σ area ×100` 是算术定义，不是响应校正；导入 summary 明确区分文件值与计算值。

## 合成测试资料

CFB fixture writer 按上表规范独立编写。额外的 xls 测试只用少量 BIFF8 记录，让 xlrd 读取真正二进制工作簿而非 mock：

- [MS-XLS §2.1.4 Record](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-xls/170e90ce-87d7-4758-9331-dcf14cd72388)：短摘录 “a record type, a record size, and the record data”。
- [MS-XLS §2.4.21 BOF](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-xls/4d6a3d1e-d7c5-405f-bbae-d01e9cb79366)：短摘录 “The value MUST be 0x0600.”；工作簿/工作表子流。
- [MS-XLS §2.4.28 BoundSheet8](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-xls/b9ec509a-235d-424e-871d-f8e721106501)：短摘录 “the stream position of the start of the BOF record”。
- [MS-XLS Record Enumeration](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-xls/43684742-8fcd-4fcd-92df-157d8d7241f9)：Label=516（0x0204）、Number=515（0x0203），只用于测试构造；生产 xls 解析完全委托已有 xlrd。
