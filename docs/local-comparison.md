# 双栏数据图与本地对比

在项目根目录运行。推荐 Node.js 22、Python 3.10 以上和项目锁定的导出依赖。已有项目虚拟环境时可直接执行下面的命令。新环境先按 INSTALL.md 安装插件依赖，并在同一环境额外安装 Matplotlib、NumPy 用于 A 组。若使用 uv，可执行 `uv sync --locked` 后执行 `uv pip install matplotlib`。插件 B 组不使用 Matplotlib 作图。用环境变量 FIGURE_PYTHON 指定外部解释器。

## 在 DSH 对话中接续改图

遇到 `FIGURE_WRITE_PENDING` 时等待原任务结束。若出现 `FIGURE_WRITE_UNCONFIRMED`，先核对当前工程或目标文件，勿直接重发。保存和导出的详细恢复步骤见 [升级前后核对工程](../INSTALL.md#升级前后核对工程)。

固定本地字体和转换引擎时，多字体单页 PDF 会在满足已知输出结构时按稳定顺序写出。旧版混排 PDF 的指纹可能与新输出不同。严格重放继续校验原始字节，遇到差异请保留两份文件并分别核对输入、文字、位置和像素。

遇到 HER 和 Raman、动力学和 DSF 两类双图时，先用 `figure_data_pair`。它直接返回输出目录、测量结果、核对项和警告。已有工程可用 `figure_load_project` 打开，再用 `figure_apply_edits` 处理改稿。

DSH 在提供会话标识时默认给模型显示精简结果。文档和表格仍保留完整内容，查询版本或溯源时可以只取摘要。请原样传回工具给出的引用。

| 收到的结果 | 下一步 |
| --- | --- |
| `doc` 中有 `figure_ref` | 把整个 `doc` 放到下一个工具的 `doc` 中，不拼接其他字段。定位看 `overview.elements`，最多显示 60 个元素，超出时保留最后追加的图表。其余图表 ID 可用 figure_lineage 查询。编辑成功后使用新返回的引用 |
| `figure_open_data` 的工作簿 `data`，或 `figure_open_instrument` 的 `table` | 作为 `figure_create_chart` 的 `data.inline`，避免转抄行。选择别的工作表、表头、数据块或换文件后重新导入。经明确授权的 set_chart_data 也能把表引用放入操作的 data，仍要填写来源和版本 |
| `EDIT_INVALID` | 读取 `field`、`usage` 和原因，保留旧引用。按真实输入改参数后重交整批。画布尺寸放在 `canvas.width_mm` 和 `canvas.height_mm`，禁止把像素当毫米 |
| `doc_state` | `saved` 表示载入的工程有可核对的版本。新建或编辑后返回 `unsaved`，请保存这份新引用。只有 `figure_save_project` 成功返回路径和 `project_sha256` 才确认该引用已保存，其他分支保持原状态 |
| `cache_warning` | 缓存接近上限，先将要保留的修改另存为工程。若提供 `base_project_sha256`，它仅对应当前分支已知的上次保存或读取版本，后续修改仍待保存 |
| `FIGURE_REF_EXPIRED` | 用 `figure_load_project` 打开保存回执中的路径，把对应的 `project_sha256` 传给 `expected_sha256`，若版本不一致请找原备份。表格要核对文件版本、工作表、表头及所选数据块。禁止自动改用最近工程或重试旧引用 |
| `reference_unavailable` | 单份超限或当前没有可分配的空间。旧引用保留。表格可分块或经 MCP 直连处理。文档可从宿主完整返回值另存，无法取得时请重新打开已保存版本，切勿自动重复编辑 |
| 需要某个模板或期刊的完整说明 | 向 `figure_templates` 或 `figure_journals` 传 `detail_id` 和相同筛选条件 |
| 查找早期操作 | 用同一个文档引用调用 `figure_history`。每页 20 条，`operation_types` 列出该版操作类别。把 `next_before_rev` 传给下次的 `before_rev`，为 null 时停止 |
| 恢复旧版 | 先核对 `origin_rev` 和要恢复的版本号。历史不完整、早于起点或旧分组缺少 ID 时保留当前版本，查找早期备份。切勿猜测原表或覆盖原工程 |
| 核对数据来源 | 给 `figure_lineage` 传 `lookup`，指定 `element_id` 和从 0 起算的 `source_row`。超过 6 条匹配或单个聚合点涉及超过 6 行时，显示前 6 项摘要及总数 |

引用指向一次不可变快照。每个插件实例最多保留 24 份、总计 64 MiB 的 JSON 快照。份数或字节数达到 80% 时，新引用会附带保存提示。容量不足时，按各会话的占用量分配空间，在相应会话中优先淘汰最久未访问的快照。其他会话不能挤掉本会话最后一份引用或最新的未保存文档。本会话持续编辑仍会淘汰旧版本。

快照只保存在内存中。空闲 45 分钟、插件重启或卸载后失效。跨会话或升级前先用 `figure_save_project` 保存，未保存的修改无法凭失效引用找回。需要完整数据时，可在支持该参数的工具上传 `reply_mode="full"`。依赖原有返回格式的宿主可在插件配置中设 `compactReplies: false`。没有明确会话标识的宿主返回完整对象，不在不同对话间共享引用。

MCP 直连默认保留完整输出。DSH 用文档引用调用 figure_history 或 figure_lineage 时，后端默认生成精简结果，两种接口均可显式传 reply_mode。查历史时，full 不带 before_rev 返回完整保留记录，带 before_rev 则返回该版本之前最多 20 条明细。摘要不含原表、操作参数和各版哈希。回退之后继续修改会建立分支，原工程请先另存。

溯源摘要仍检查所有图的字段、行映射及导入值指纹。即使只查一行，其他图发生数据变化也会报错。聚合点的 source_rows 只预览前 6 个行号，指定行的实测值看 raw_point。omitted_matches 是未展开的匹配条数，不能当作缺测数。需要全部逐点记录时才使用 full。

查 Excel 文件时，lookup 的 source_row 仍从 0 起算。表头、空行和双图拆列可能使它与工作表行号不同。已记录行映射且图中数值仍与导入记录一致时，在 matches 中读取 sheet_name 和从 1 起算的 sheet_row。双图按每个点保存的来源行定位。旧工程缺少映射、记录不完整或导入值已改变时，不能据图中序号推断 Excel 行号。此核对不重新打开外部文件。

DSH 的光谱预览、建图和成功的双图摘要最多展示 8 行完整表头，序列化后不超过 1 KiB，优先保留采集参数。headers_omitted 表示省略的行数。判定依据中的过长原文另以 header_omitted_bytes 标记。检查、警告、工程和引用均保留，完整表头可从 pair.json 或 reply_mode=full 查阅。超过 8 个空行间隔时，摘要中的 row_gap_count 只表示间隔数。

若同一 DSH 实例只承担固定任务，可在其插件配置下设置 toolProfile，重载插件后生效。默认 all 注册全部 36 个工具。charts 注册 28 个，保留常规建图、仪器读取、双图、编辑和审计，省略 XRD、电池、质谱、分峰、BET、EIS 专项工具和示意图。pairs 注册 14 个，包含双图新建与换表、工程存取、编辑、历史和回退、检查、溯源、科学审计、渲染和导出，不提供通用建图。切换前请先保存工程。MCP 直连始终保留完整工具清单。

工作台对话每次保留最近 5 轮完整问答，上限为 12 KiB 的序列化历史。省略较早内容时会提示，本轮问题完整保留。简单样式修改先给模型精简的操作说明，校验失败时带完整说明纠正。该限制不裁剪图稿、原表或工程历史。

**比较时请区分工具声明、请求参数、可见文本和宿主完整返回。** `node --test mcp/test_host_replies.mjs` 离线检查同一会话内的调用、结果复制、跨会话拒绝、过期、明细和异常。UTF-8 字节数反映输入输出的大小。实际模型的分词、历史重放、缓存与账单要看同模型实测记录，不能从字节数推算节省比例。

DSH 会话中，双图输入冲突的精简回复保留所有冲突及核对动作。原文太长时，header_omitted_bytes 给出被省略的表头字节数，header_terms 只用于在原文件里查找关键词。关键词可能出现在否定句中，请结合上下文确认。失败时没有 pair.json，直接核对原文件即可。需要完整错误原文时可以使用 reply_mode=full。

## Excel 首次和再次打开的离线对照

source_info.parser 为 ooxml 时，工具直接解析单张普通 .xlsx 工作表，支持无特殊格式的数字、普通内联文本及共享字符串。工作表 XML 上限为 4 MiB，元数据和共享字符串各部件上限为 256 KiB。超过这个范围、含公式、非默认样式、富文本、多工作表或不规则范围时，改由 openpyxl 从同一份原始字节读取。两种路径均保留文件与数值指纹、空行位置、资源检查和表头推断规则。旧 .xls 仍用 xlrd。

以下命令在候选版本根目录运行。--baseline 和 --candidate 指向各自含 mcp 目录的本地版本，--output 要指定新目录。建议用同一解释器、相同安装方式和相近路径长度。

~~~powershell
$env:ELECTRON_RUN_AS_NODE = $null
& .\.venv\Scripts\python.exe -B scripts\benchmark_workbook.py --baseline ..\previous --candidate . --output dist\workbook-check-01 --pairs 8
~~~

程序只生成合成数据，交替先后顺序，每个版本每轮单独启动本地 stdio MCP。direct 统计启动并直接打开工作簿。mixed 依次列工具、创建两次画布、读 TXT、读同一张 XLSX 两次。start_to_xlsx_first 是启动至表格首次返回的累计时间，xlsx_again 只计同进程第二次读取。报告保留运行顺序、各阶段时长、配对差值、P90、代码与输入指纹。除实际解析器标签外，表格结果、值指纹、来源位置、统计和诊断须一致。脚本不调用模型，不度量桌面 UI 打开速度。

单表工作簿中的普通数值可以带常用表头样式，包括加粗、填色和居中。内置常规、整数及两位小数格式按存储值读取，计算保留完整精度。日期、百分比、自定义格式、多工作表和公式仍走完整读取流程，保留原有校验与定位。

## 在工作台试用

1. 运行 npm run demo，在 dist/figure-demo 中生成两个批次及错误温标示例。也可以用 npm run demo -- --output ./dist/my-demo 指定尚不存在的目录。数据均为模拟数据。
2. 在本地工作台点「数据双图」，选择任务，上传同一批次的两份 UTF-8 文件。左表用 CSV，右侧拉曼用 TXT，DSF 用 CSV。每份上限 20 MiB。本机处理，预览不覆盖当前工程。
3. 选择「生成预览」，核对单位、样品、计算口径和图面。动力学需要按实验记录选择参照组。示例中为 WT，初始速率单位可填 Initial rate (a.u.)。如果误选 check-units/fahrenheit.csv，重选正确的 dsf.csv 后再选参照并预览。
4. 选「在新画布打开」，调整线条颜色。再用「双图换表」选择第二批，比较原稿和本次数据。示例中的 D 峰从 1352 移到 1366 cm⁻¹，两组 Tm 均升高 1 °C，ΔTm 仍为 −6.50 °C。确认会另开画布。当前会话可用「返回原稿」，刷新后可用原画布标签切回。导出图件前建议保存可编辑工程。

## 手改标注后核对

已有绑定的两种双图在左下角显示「核对标注」。例如把示例温差 −6.50 改为 6.50 后点击核对。面板会并列显示当前文字和按原数据生成的建议。确认后点「恢复所选」，只改文字，可一次撤销。核对期间若画布又改过，需要重新核对。浏览器下载、快捷导出和保存到本机均通过本机服务检查，服务未启动时需先恢复连接。普通图保留原导出路径。

| 核对结果 | 工作台或 Agent 的处理办法 |
| --- | --- |
| PAIR_ANNOTATION_CONFLICT | 检查内置峰标、扣基线比、温差方向与符号、样本 SD 及重复数。确认要保留原口径时，用 figure_check 返回的 annotations.repair_ops 一次调用 figure_apply_edits，复查后导出 |
| PAIR_GUIDE_CONFLICT | 检查右图的原始峰比、基线、峰高线或 Tm 辅助线与图例。撤销冲突编辑或换表重算，文字恢复不会重画辅助线 |
| PAIR_DATA_CHANGED | 图中测量或映射已变动，不能恢复旧数值。撤销修改或用新原表重算 |
| needs_review | 自定义说法、删除的说明或无法验证的旧图例需要人工核对。默认不选，不自动覆盖，允许带提醒导出 |

仅对带测量绑定的内置双图对象生效。允许与测量值相符的常见四舍五入。新增自由文字、没有绑定的早期工程、外部源文件变化不在自动核验范围内。请保存图注和原表，核对最终 PNG。通过 POST /api/data-pair/annotations 发送仅含 doc 的对象可获取核对结果，不写入工程。

## 单张伏安扫描图

从「导入数据」选择 CHI 或 NOVA 文本，核对预览的电位、电流及原始单位，再创建。多个 Scan 段可分组叠加，同一编号在中断后再次出现也分开。NOVA 表头没有具体方法时只记录伏安数据，不凭文件名、折返或列数判定 CV/LSV。原始扫描点不代表平行重复，若申报统计量或误差，仍须核对统计来源。

Agent 使用 figure_create 生成空画布后，将 doc 和下面的 data 一起传给 figure_create_chart。路径换成实际文件的绝对路径。已知数据块时可在 data 内传 block_ids，不能混传另一个数据源。此快捷入口限能确认电位与电流列的文件，其他仪器用 figure_open_instrument 查阅原表和可用列。

~~~json
{"data":{"instrument_path":"D:/experiment/scan.txt"}}
~~~

可以省略映射，程序按仪器声明选列。若刻意指定其他列，请核实横纵轴及单位。普通表格按 x 升序连线，传 line_order 为 input 可按原始行连线。仪器绑定扫描禁止改为 x 排序。往返扫描不能按相同 x 聚合误差带。

| error_code | 可执行的下一步 |
| --- | --- |
| SCAN_ORDER | 去掉 line_order 或采用 suggested_line_order 再建图 |
| SCAN_GROUP | 使用 line_multi 保留 Block 分组，或明确只选某一段 |
| SCAN_MAPPING | 查阅 figure_open_instrument 返回的列角色和单位，确认目标后重选文件或映射 |
| SCAN_COLUMNS | 核对表头、候选通道和单位。若同时存在施加电位与实测电位，请明确所用通道后单独导出 |
| SCAN_ROW | 依据 line 定位原文件行，包含表头和空行，从 1 开始。按 column（若提供）核实原始记录，重新导出或分段导入，禁止插值补零或跳过坏行 |

上述错误均返回 retry_unchanged=false。参数错误可以在已有证据支持下调整再试。原始记录不明确时请先让实验者确认，不要自动修改文件。执行 figure_lineage 查看原文件与导入值的核对结果。重复电位保留，不能把真实改动解释为浮点显示差异。

## 日常出图和复现

按下表准备两个文件，进入插件目录运行。日常出图无需模型、密钥或 Matplotlib。请使用新目录或空目录。

~~~powershell
npm run figure -- --case her_raman --input ./input --output ./dist/run-01
npm run figure -- --replay ./dist/run-01/pair.json --input ./input --output ./dist/replay-01
~~~

第一条从原表生成新图，第二条从原始数据重新计算、绘制并逐个比较文件 SHA-256，不读取旧图缓存。可在第一条增加 --x-label 和 --y-label 指定实际左图轴名和单位。

### 动力学与 DSF

~~~powershell
npm run figure -- --case kinetics_dsf --reference WT --input ./batch-01 --output ./dist/dsf-01
npm run figure -- --refresh ./dist/dsf-01/pair.json --input ./batch-02 --output ./dist/dsf-02
npm run figure -- --replay ./dist/dsf-02/pair.json --input ./batch-02 --output ./dist/dsf-check
~~~

以上示例假设实验记录明确指定 WT 为参照组，另一组为 K142A。实际使用时请换成原表中的真实参照组名，区分大小写。若两组 Tm 为 59.0 和 52.5 °C，K142A 减 WT 得到 −6.50 °C。只调换列位置不改变温差。要改变比较方向，请用 --case 重新指定 --reference。

| 操作 | 允许变化 | 不会自动继承的内容 |
| --- | --- | --- |
| --case 新建 | 重新指定参照、输入和轴标题 | 之前的参数 |
| --refresh 从 pair.json 换数据 | 数值、采样点及非横轴列顺序可变化，沿用生成记录中的设置 | 该记录生成后新增的编辑 |
| --refresh-project 从工程换数据 | 从已保存的双图工程提取可识别的手工编辑，按样品及对象身份匹配 | 任意新增对象、手写结论、单点修改、轴范围、图表缩放或旋转 |
| --replay 严格复现 | 允许更换目录，原文件内容、设置和输出指纹须相同 | 仅检查以前保存的图件不能替代重新计算 |

使用已调整过的工程时可运行以下命令。

~~~powershell
npm run figure -- --refresh-project ./edited.figureproj.json --input ./batch-02 --left kinetics.csv --right dsf.csv --output ./dist/edited-02
npm run figure -- --replay ./dist/edited-02/pair.json --input ./batch-02 --output ./dist/edited-check
~~~

工程换表会保留可识别的线色、点型、字体、轴标题和相对位置。峰位和温差始终从新数据算出，旧版工程缺少可信的初始位置时按新图定位。核对 pair.json 的 changes.preserved 与 warnings，再决定是否接受。新画布的显示范围随数据调整。

新建和工程换表默认使用下表中的文件名。按 pair.json 换表默认找原记录中的同名文件。两种换表和新建都能用 --left 和 --right 指定输入目录下的文件名，严格复现要求原名。横轴表头、其他列名、重复列和样品集合须与旧记录一致。检测到字段增删、改名或表头中标明的单位变化时停止，先核对原始记录再新建。保持相同表头却改变单位的情况无法自动识别。换表结果写在新目录，pair.json 中的 refresh 记录工程换表的编辑迁移情况，或按生成记录换表时有变化的文件。旧记录没有 bindings 时仅支持原数据严格复现，不能用于换表。

- 复现时沿用原轴名，核验两个输入、预设和三种图件。指纹变化会使命令返回非零。同一配方换表用 --refresh 和新目录。
- 字节一致的范围为同一插件、运行环境和字体下的 SVG、PDF 和 PNG。请保持 DejaVu Sans 可用。跨系统、字体替代或依赖版本变化可能影响输出。工程与溯源文件仍记录真实路径和运行信息。
- 双栏等宽，物理边距、图例、配色、点型、峰搜索窗口与统计口径均按规则确定。坐标、峰位、样本数、误差和标注内容来自当次输入。动力学和 DSF 按相同的组名顺序分配颜色。HER 首次按输入列顺序分配颜色，换表沿用原样品顺序。新工程在检查和导出时核对图中数据、映射、统计设置与原计算信息。若出现 PAIR_DATA_CHANGED，请撤销曲线数据的手动修改，或从原表换表重算。单独修改字号与颜色不触发该检查。旧工程没有这项保护，需人工复核。

图例按预设角落顺序避开数据点、折线、误差棒和辅助线。四角都没有空间时尝试留出顶部区域。若仍放不下，停止并报告版面问题。手动指定位置后按用户选择放置。不同字体和超长标注仍需看图复核。

## 离线审图

在项目根目录执行以下命令，使用合成数据生成两页图集。

~~~powershell
npm run bench -- --gallery
~~~

打开结果目录下的 index.html，进入 gallery.html。切换到独立对照可查看 Matplotlib 的结果，选择并排可同时检查两个版本。点击图件放大，灰度预览可检查黑白辨识度。打印图集始终输出全部彩色插件图，每组一页。建议使用 A4 横向、100% 缩放并关闭浏览器页眉和页脚。

只有选中的任务都通过检查才会生成图集。每种格式都与对应的 SHA-256 核对后才嵌入。单个 HTML 可离线查看，也可下载两组的原始 PNG、SVG、PDF。图集中不附输入表或工程文件，但图形、样品名、核对提示和数值仍可能包含敏感信息，请留在本地。人工盲评应使用独立的盲评页面。

新建热转移图用实线和虚线区分两组。自动图例会逐项核对文字、颜色、线宽和线型。旧配方按保存时的线型回放。空白画布上首次套用单图数据模板时，版式按当前画布计算，可用 transform 指定位置和尺寸，单位为毫米。显式指定的越界位置不会自动缩回。已有内容、复合模板与图表占位区沿用原有布局规则。

## 工作台 TXT 导入

工作台优先识别仪器格式。对普通 UTF-8 双列光谱，工作台、figure_open_data 和双图入口共用数值解析规则。无表头时保留首个数值点，按采集顺序读取。用 # 标记采集说明。数字与标签混在同一行、分隔符旁存在空列或编码损坏时，先核对提示行和源文件，不要删除数据或补零。工作台另支持有分隔符的普通多列表格，纯数值首行仍属于数据。单份通用光谱限 20 MiB。

## 导出前检查裁切和文字重叠

工作台导出对话框会按当前选择的整页或子图范围，检查画布中可见的图框和坐标轴标题。出现提示后，先确认导出范围，再移动图框或增大页面。标题过长时可缩短措辞或调整字号，保留物理量和单位。修改后重新查看提示。本机工作台的快捷下载、导出对话框和保存到文件夹均复用服务端检查。

| 调用 | 需要复核时的结果 |
| --- | --- |
| figure_create_chart | 空白画布首次放置单图时，如手动指定的图框超出页面，会返回 partial_layout_review，保留位置 |
| figure_check | warnings 中标明图层、边界方向和超出的毫米数，rendered_layout 同时记录问题 |
| figure_render | 保留可定位问题的 SVG 预览，status 为 needs_layout_review 时按 rendered_layout.issues 修正 |
| figure_export | 正式导出前检查遮挡、越界及裁切。失败返回 EXPORT_LAYOUT_ISSUE 或 EXPORT_LAYOUT_UNVERIFIED，原文件不变 |
| figure_export_bundle | 同一次检查覆盖各个格式。版面不合格时不写出图件。缺字时保留可编辑工程和 partial 记录 |

只有用户明确要求排版草稿时，才在 figure_export 或 figure_export_bundle 的顶层传入 `"layout_draft": true`。单件标记 needs_layout_review，交付包标记 partial。该选项无法绕过标注矛盾或缺字检查。不得因正式导出失败自动切换到草稿。

图框超出页面不代表所有点都被裁掉。图框越界时，程序检查 SVG 里的圆形、方形、三角形和菱形标记。clipped_marks 记录被裁的标记数，row_indices 最多列 6 个图内行号，从 0 开始。使用 figure_lineage 的 element_id 和 source_row 可回查来源。不要把这些数字直接当作 Excel 工作表行号。

工作台用浏览器当前字体检查标题。导出服务对可能越界的标题单独测量 PDF 字形，两个环境的字体和边距可能略有差异。单次最多测量 12 个疑似越界标题，单项超过 2048 个字符或无法测量时提醒手动核对。单次最多列出 12 项问题，truncated 为 true 时还有未展开的检查。检查针对物理页面，不能排除绘图区内部裁剪、所有文字重叠或科学表达问题。

紧凑会话回复中，内容完全相同的 source 与 sources 只保留 sources，重复的 audit_uncertainty 与 uncertainty 只保留 uncertainty。内容不同的字段均保留。完整结果仍可从 result_path 或 reply_mode=full 获取。

同一进程再次导出时，最多复用 128 条成功的坐标轴标题测量结果。内存条目仅记录标题片段的摘要、页面坐标与字形边界。标题文字、字体、字号、旋转、缩放或导出范围变化会触发重新判断，字体引擎重载后旧记录失效。测量失败下次重试。每次仍按当前文档生成图件和检查意见，图框与点位不会沿用上次的结果。

## 本地 A/B 对比

默认每题独立启动三轮，按 AB、BA 交替执行并延续到下一题。两题合计各组先执行三次。只测一题时，建议用 --repeat 4 使先后次数相等。报告显示顺序、各轮耗时、中位数、范围和 P90。三轮样本的 P90 只供描述。每轮验收数值和产物，任一组的 SVG、PDF 或 PNG 跨轮不一致都会使命令失败，报告列明组别、格式和差异轮次。A 组另从 SVG 核对两种峰比、峰位、Tm、重复数和温差标注。时间戳和内部 ID 也会改变文件字节，不能据此判定画面优劣。追加 --repeat 1 只跑一次，跳过复现检查。支持 1 至 10 轮。

```powershell
npm run bench
```

终端会打印本次目录。打开 `dist/comparisons/<时间>/index.html` 并排查看两组原图，点图放大。缺省使用 scripts/pair_samples.py 新生成的模拟数据，特意选取不同的峰位、采集参数和热转变温度。文件不覆盖旧结果。需要评价图面时，根据[离线盲评指南](blind-review.md)分发匿名图对并回收正式答卷。未回收答卷时没有人工评分。

```powershell
npm run bench -- --input ./input --case her_raman
npm run bench -- --input ./input --case kinetics_dsf --reference WT --rate-label "Initial rate (a.u.)"
npm run bench -- --input ./input --case her_raman --require-original
```

第二条仅在速率确为任意单位时使用该标签。缺省只显示 Initial rate。两题一起跑时省略 --case 并保留 --reference。默认模拟数据已在测试配置中指定 WT，真实输入不推断参照组。最后一条严格检查报告列出的两个 SHA-256 前缀，模拟数据或不匹配的文件会失败。前缀不能证明来源真实性。报告没有给出动力学文件指纹，不能据此认定是同一批输入。

| 预设 | 左图文件和列序 | 右图文件和列序 |
| --- | --- | --- |
| her_raman | her_polarization.csv 首列电位 V，之后每列一种催化剂的电流密度 mA/cm²。第一行填实际轴名和系列名 | raman_ru_nc.txt 每行位移 cm⁻¹ 和强度 a.u.，UTF-8，可有 BOM，支持制表符或空格。采集条件用 # 起行 |
| kinetics_dsf | kinetics.csv 首列底物浓度，其余如 WT_1,WT_2,WT_3,K142A_1,K142A_2,K142A_3 | dsf.csv 首列温度 °C，随后两列原始荧光 a.u.，例如 WT,K142A。两张表的组名须一致 |

CSV 和 TSV 表头须完整、唯一，首行全为数字时会要求核对表头。光谱中的制表符按列分隔符处理，空列不能用额外制表符代替。两图都要求横坐标唯一、数值有限。原数据的单位、参比电极、重复类型由实验记录确定。软件不转换单位。未声明的实验参数不要从示例复制。将已求导曲线、预先汇总的 SD 或其他格式直接套入上述配方，会改变计算含义。

## 计算和检查

- A 组用独立 NumPy 和 Matplotlib 脚本。对照 v2 同样标明原始和校正峰比、基线区间、重复数、各组 Tm 及比较方向。颜色随组名对应，固定 SVG 标识并去掉 SVG/PDF 的生成时间戳。早期版本没有完全对齐这些信息，不跨版本比较耗时或盲评分。B 组启动本包 stdio MCP，核对工具清单后调用一次 figure_data_pair，复用 FigureDocument、原生 JS 渲染、figure_export_bundle 和来源核查。两组读取同一批文件，每轮串行执行并交替先后，各限 240 秒。比较前后重算输入哈希。报告记录运行环境、耗时、实际尺寸和逐项结果。离线回归不测模型触发率、Token、盲评分或人机交互时间。
- 双栏默认 183 × 86 mm。设计参数在 presets/data-pair.json。两个渲染器像素取整相差 1 px 属正常。对照脚本的尺寸和计算窗口独立固定，单改插件预设可能让回归失败。
- HER 保留原始带符号的电位和电流。D、G 在 1250–1450、1500–1650 cm⁻¹ 内分别寻找唯一的内部最高采样点。另用 1000–1200 和 1700–1900 cm⁻¹ 的点做普通最小二乘直线，按同一峰位扣基线。图中显示原始和扣基线后的比值，阴影标出拟合窗口，虚线标出基线和峰高。图注给出两种结果和原始头信息。缺峰或基线采样不足时停止。仅在原题哈希前缀匹配后才检查截图所列峰位、比值、指定电位下的电流和采集参数。
- 动力学按每个浓度的重复列计算平均值和样本 SD，分母 n−1。允许每组两个以上且相等的重复数。DSF 取采样点两侧的割线斜率绝对值最大处估计 Tm，ΔTm 为目标组减指定参照组。该方法适用于单一明确转变，不提供米氏参数拟合或多转变解卷积。
- 两组各自解码 SVG、单页 PDF 和 300 DPI PNG。B 组另回读 SVG 路径、误差棒上下端、基线窗口、峰高线、Tm 辅助线、轴标题、单位、图例及标注。用实际导出引擎分层栅格化文字和数据标记，检查文字与轴框、曲线、误差棒相交以及画布边界。独立文字按 300 DPI 墨迹检查，峰位和结果标注另做分层核对。同一富文本对象的子片段、极浅字迹、其他设备替换字体后的版面仍须人工核看。缺依赖、失败或超时不会算作通过。
- 当插件拒绝输入时，报告会显示具体原因，B/diagnostic.json 记录可用的出错字段和下一步。两组任一失败时整题不通过，对照组即使画出了图也不能据此认定单位和结论正确。
- summary.json 为两组汇总，A/reference.json 为独立数值，B/content_map.csv 的行号从首个数据行 1 开始，不计列名、空行和注释。B/figure.figureproj.json 可重新打开。B/caption.txt、pair.json、lineage.json、result.json 和 manifest.json 分别保留图注、计算口径、原表与派生表的校验信息和输出文件记录。更换数据后应重跑配方，以同步更新标注和统计值。

## 从插件直接生成

调用 figure_data_pair 时输入文件名可自定，请用绝对路径，输出目录需为空。以下为参数示例。

```json
{
  "recipe": "her_raman",
  "left_path": "D:/experiment/her_polarization.csv",
  "right_path": "D:/experiment/raman_ru_nc.txt",
  "output_directory": "D:/experiment/output-01"
}
```

动力学新建时补充 reference_group。换表传 refresh_from 指向上次的 pair.json，或传 refresh_project 指向手调后的工程 JSON。保留 recipe、两份输入路径和新的输出目录，不同时指定参照组或轴名。输出的 semantics.evidence 保留可识别的表头线索，warnings 提醒待核对的事项。

| 返回状态或代码 | Agent 应采取的动作 |
| --- | --- |
| DSF_REFERENCE_REQUIRED / DSF_REFERENCE_UNKNOWN | 根据用户已明确的实验信息核对 candidates。仍有歧义时询问参照组，补齐 reference_group 再调用 |
| DSF_GROUP_MISMATCH / PAIR_SCHEMA_CHANGED | 展示两表组名或预期与实际表头。核对原文件，禁止按位置配对 |
| PAIR_INVALID_VALUE | 指出 field、column、data_row，数据行从 1 开始。用户核实后再读入，禁止擅自填零或删除 |
| REPLICATE_MISSING / REPLICATE_COUNT_MISMATCH / REPLICATE_LABEL | 指出重复列问题，核对真实重复测量和命名，不补造测量 |
| PAIR_HEADER_INVALID / PAIR_TABLE_SHAPE / PAIR_WIDTH / PAIR_TEXT_FORMAT | 核对文件、编码、原始表头和列数，不对重名样品自动编号 |
| PAIR_DUPLICATE_X / REPLICATE_DUPLICATE / PAIR_SUMMARY_COLUMNS | 核对分组与真实重复列，不把均值或 SD 当成新测量 |
| PAIR_UNIT_CONFLICT / PAIR_AXIS_CONFLICT / PAIR_SIGNAL_CONFLICT | 集中展示 conflicts 的字段、表头和预期要求。选错文件或错填轴名时更正参数，不做隐式换算 |
| RAMAN_COLUMNS / RAMAN_SAMPLING / RAMAN_BASELINE / RAMAN_AMBIGUOUS_PEAK / RAMAN_PEAK_HEIGHT | 检查单条原始谱、采样范围、峰及基线，不自动改窗口或生成缺失点 |
| PAIR_LEGEND_NO_SPACE / PAIR_PREVIEW_CHECK | 展示版面问题，核对样品简称或重新排版，保留原稿 |
| DSF_SAMPLING / DSF_AMBIGUOUS_TM | 指明受影响组，核对原始曲线和方法，不擅取局部峰 |
| PAIR_LEGACY | 从真实实验记录重新确定参照组和单位，再使用新建模式 |

当 status 为 needs_input 且 retry_unchanged 为 false，不原样重复调用。先检查已提供的信息，能确定的参数错误直接修正，实验意图不清时集中询问。不因软件提示而改动原始测量。其他错误按返回的 error 定位，不能把未通过的产物当作已验收。

独立折线、多折线或散点可用 figure_create_chart，传入长表、mapping 和 `"point_errors":{"column":"sd","spread":"SD"}`。多折线以 group 分组，散点以 color 分组。误差列必须为非负对称半宽，可显式声明 SD、SEM 或 95CI，不推测重复数。画布编辑使用 `{"op":"set_canvas","canvas":{"width_mm":183,"height_mm":86}}`，同结构的 update_canvas 也可识别。

## 安装包验收

### 仅限本地的归档与回放

在 Git 工作区根目录使用已有 Python 环境和本地 Node.js 执行下列命令。

~~~powershell
& .\.venv\Scripts\python.exe -B scripts\check_pack.py --local-only
~~~

此模式不启动 npm、DSH 或查看器。脚本按 package.json 的文件清单选择 Git 已跟踪文件的当前工作区内容，排除本地项目、未跟踪文件和运行缓存。在新建的 dist/pack-check 子目录中写入 TGZ，按清单逐项核对后，从独立目录执行入口加载、定向回归、双图比较与回放。新增代码需先纳入 Git 跟踪。现有工作区的未提交修改也可能进入归档，使用前应核对 Git 状态。

查看 check.json 中的 local_archive.verified_files 获取已核验文件数。host 字段为 not_checked，DSH 宿主注册仍需另行验证。离线工作台测试需本机安装 Playwright 和 Chromium，也可设置 CHROME_PATH 指向已有 Chrome。未具备浏览器条件时查看 commands.log 中的跳过记录。

### 包管理器及宿主安装检查

```powershell
npm run test:pack
```

若 dsh 不在 PATH 中，先将环境变量 DSH_CLI 设为真实 dsh.cmd 或 dsh 路径。脚本在 dist/pack-check 下建立独立 DSH_HOME 和数据目录，执行 npm pack、离线安装和无头加载，核对宿主注册日志，再从安装目录运行对比、复现、换序、工程改色换表、生成模拟数据及盲评页面。没有 DSH 时仅执行 npm 离线安装和 MCP 回归，check.json 中的 host 为 not_checked。入口解析检查不等于前端面板已在所有宿主实测。若工具声明不一致，请先检查仪器依赖是否齐全，再用同一解释器运行 `python -B mcp/tools_spec.py`。

设计参考包括 [review-01](https://github.com/jgwy/research-skills/tree/main/review-01) 的逐项证据核查、[graphics-02](https://github.com/jgwy/research-skills/tree/main/graphics-02) 的标记回读与数据单元格对应，以及 [graphics-05](https://github.com/jgwy/research-skills/tree/main/graphics-05) 的固定布局思路。代码复用本插件现有绘图和导出内核。
