# 科研绘图调用参考

仅在需要该功能时查对应章节。示例为 MCP 直连形式，尖括号标记要替换为真实上一步结果。DSH 对话中的 doc 也可以是会话引用，直接传回。

## 选工具和核对结果

- HER + 拉曼或动力学 + DSF 用一次 `figure_data_pair`，指定 `recipe`（`her_raman` 或 `kinetics_dsf`）、`left_path`、`right_path` 和空的 `output_directory`。动力学还要按实验记录指定 `reference_group`。需要先核对光谱时，用 `figure_open_data` 的 `path` 读带 `#` 注释的空格或制表符双列 TXT。原头保留在 `source_info.headers`，双图结果中的 `metrics.acquisition` 只列能确定的参数。
- 普通逐点误差棒用 `figure_create_chart`。例如长表列为 `x,v,sd,group`，传 `"chart_type":"line_multi","mapping":{"x":"x","y":"v","group":"group"},"point_errors":{"column":"sd","spread":"SD"}`。散点改用 `scatter` 和 `"color":"group"`。误差列需非负，误差含义须有来源。
- `figure_apply_edits` 的操作以工具说明为准。改画布用 `{"op":"set_canvas","canvas":{"width_mm":183,"height_mm":86,"dpi":300}}`。操作失败先检查报错中的索引与字段。
- 用 `figure_check` 看 `rendered_layout` 和双图标注，科研论证另查 `figure_scientific_audit` 的 `scientific_ready`、`coverage` 和警告。自动检查不能代替目视复核。
- 双图及 `figure_export_bundle` 只按 `ready_for_review` 回传的 `output_directory` 和 `delivery_files` 列出文件。合约中的路径只表达请求。若为 `partial`，先核对错误、实际文件和存在的结果记录，不能宣称全套交齐。

## 双图换表与复现

工作簿可用 `left_sheet`、`right_sheet` 指定可见页的完整名称，`left_header_row`、`right_header_row` 指定表头所在行（从 1 开始）。首次导入有多个可选页时，先核对候选页。换表会沿用上次实际选中的工作表和表头行，页签顺序变化不影响选择。目标隐藏、缺失或旧记录没有表名时，按 `needs_input` 提示确认后重新提交。严格重放不能改选工作表。可从 `worksheets` 核对实际绑定。

普通预览会为重名或空白列生成临时列名。双图使用所有列，自动补名可能与真实样本名相同。收到 `PAIR_HEADER_INVALID` 时，按提示核对工作表和单元格，在副本中补全唯一表头，确认参照组后重试。不要按列顺序猜测样本身份。旧工程若使用过重名列，请先核对原始记录，再用更正的副本重新生成。

修改轴名后先运行 `figure_check`。mM 与 10⁻³ M 量级相同。把 mM 改标为 10⁻³ mM，或把 °C 改为 °C/min，会阻止导出。需要换算时先处理数据并核对来源。缺失或无法判定的单位仍需人工复核。

## 导出、保存与恢复

`figure_export` 的 `out_path` 须匹配导出格式。遇到 `INVALID_EXPORT_TARGET` 时，为图件指定独立路径。已有合法图件可能被替换，想保留旧版请用新文件名。工作台另存时若遇同名文件会自动编号。

切换画布前，工作台会等待已提交编辑落盘。若提示切换期间修改未应用，请回到原画布核对并重新提交。发现构建不一致时，先备份未保存内容，再重新打开匹配的工作台。

遇到 `FIGURE_WRITE_UNCONFIRMED` 时，先检查目标路径和工程内容，已成功就不必重写。确需覆盖时用本次内容对应的确认号，不能复用其他文档的确认号。会话缓存容量有限，出现缓存警告时及时另存工程，重启前请保存所有草稿。

草稿按工具完成的顺序保护。旧回执延迟显示时，若没有足够空间保留旧分支，会提示 `session_capacity`，同一工程较新的未保存版本仍可另存。首次显示前已经等待 45 分钟的回执按过期处理，反复显示消息不会延长引用寿命。

若后端暂时无法接收更多输入，宿主按序等待管道恢复。最多允许 256 条未完成请求，等待发送的序列化内容上限为 64 MiB。此上限不含已交给管道的内容，也不代表整个进程的内存占用。`FIGURE_RPC_BUSY` 表示当前请求未发送，请等已有任务完成再提交。`FIGURE_RPC_NOT_SENT` 表示管道中断时该请求仍在排队，恢复后可重新提交。已发出的写入如果没有收到结果，仍按 `FIGURE_WRITE_UNCONFIRMED` 核对目标，插件不会自动重发。

支持精简回复的工具在会话中将摘要文本限制为 12,288 个 UTF-8 字节。元素概览中超过 1,024 字节的名称或文字整项省略，保留 `name_omitted_bytes` 或 `text_omitted_bytes`。传入原文档引用和元素 ID，用 `figure_anchors` 的 `element_query` 读取完整标签。出现 `compact_omitted` 时按 `compact_hint` 核对宿主完整结果，不能把省略的警告当成已通过，也不要为了补读信息重复执行写入操作。这些字节数不等于计费 Token。

`figure_export_bundle` 需指定新目录或空目录。若返回 `partial`，请保留目录供排查，修复问题后换一个新目录再导出。

双联图在写出兼容副本之后，再核对原表、主图、可编辑工程、图注、数据映射和清单。交付目录以最后写入的 `result.json` 为准。若返回 `PAIR_DELIVERY_INCOMPLETE`，按 `review_pair_delivery` 提示检查文件占用和来源变化，确认后改用新空目录生成。换表或严格重放会核对同目录的完成状态和 `pair.json` 指纹。独立保存的历史配方仍可单独读取。

DSH 会话中，`figure_data_pair` 成功后默认显示配方、轴标签设置、指标、检查、警告、样式变化和输出目录。核对温差时看 `target_group` 减 `reference_group`。即使输出状态为 `ready_for_review`，仍须核对缺失单位和信号处理方式。

在输出目录中用 `pair.json` 查看完整的输入与输出指纹、绑定和重放配置。再次换表时把该文件路径传给 `refresh_from`，需要继承手动样式则改用 `refresh_project` 指向已保存的工程。不要把对话摘要当作重放记录。确需在新调用中查看完整结果时传 `reply_mode=full`。宿主完整返回值、无会话调用和 MCP 直连维持原格式。

同一批次内，纯矢量整页图可以共用一次 PDF 转换，再按各自的 DPI 生成不透明位图。含嵌入资源的图按 DPI 分开转换。每份位图仍单独检查像素上限。

生成 PDF 或经 PDF 转换的位图时，若当前引擎报告缺字，或普通可见标签在整页中全部丢失，工具会返回 `FONT_GLYPH_MISSING`。按 `review_font_coverage` 提示安装覆盖目标字符的字体或调整字体设置，在新目录重新导出并核对样本名。保留工程和已有清单供排查。独立 SVG 的显示取决于阅读端字体，仍需在交付环境复核。

双联图出现中文、全角数字或字母等东亚字符时，工具会尝试另存 `figure.compat.svg`。它按成品 PDF 的实际用字逐段指定字体，并按原 PDF 定位右对齐注释。只有本机回渲的文字和 144 DPI 像素均与 PDF 一致时才保留副本。实际字体、校验结果和副本哈希见 `pair.json` 的 `svg_compatibility`。若副本单独写入失败，会提示核对，仍可使用已通过核验的主图。

副本不内嵌字体。阅读端仍需安装列出的字体。若 `requires_font_review` 为真，部分阅读器可能忽略指定的扩展字形，优先使用成品 PDF 或 PNG，逐字核对组名后再使用 SVG。原始 `figure.svg` 始终保留，严格重放仍以原始 SVG、PDF、PNG 为准。若仅后两种输出有变化，请检查 `checks.replay.changed_formats`、字体、引擎和分辨率。

需要跨设备查看双图时，可让 `figure_data_pair` 使用 `outline_svg=true`，或为 `render_pair.py` 加 `--outline-svg`。通过检查后会另存 `figure.outlined.svg`，原图的文字转为矢量路径，保留每个标签的标题和可访问名称，阅读端无需安装出图字体。生成端仍须有原图所需字体。默认仅在兼容副本提示扩展汉字等易缺字标签时尝试转曲，`outline_svg=false` 或 `--no-outline-svg` 可关闭。

转曲会增加导出时间和文件大小。工具以 144 DPI 比对转换前后文字轮廓层的像素，`pair.json` 的 `svg_outline` 记录状态和指纹。遇到不支持的标签、校验或写入失败时，副本不列入交付，应使用成品 PDF 或 PNG。修改文字请打开原始 SVG 或工程，转曲副本不参与三种主图的严格重放。

转曲副本优先用可精确还原的相对坐标，回渲像素有变化时再以绝对坐标重新校验。相同进程、同一字体库下，只有页面和文字层指纹一致时才复用已核验的文字路径。最多缓存 4 份，每份路径数据不超过 384 KiB，超出时照常生成但不缓存。曲线、数据点和交付清单每次重新生成，来源文件与最终产物仍逐次核对。

首次转曲在内存里生成两份不压缩的临时 PDF，用于提取文字路径和校验回渲结果。仅对本次生成且格式可识别的文字层批量读取坐标，遇到不支持的结构就交由 PDFium 逐点读取。交付的 PDF 保持原有压缩方式。为避免部分使用 librsvg 的排版工具漏掉整行标签，普通文字路径用两级 1/256 缩放，旋转标签保留原变换。导入期刊模板后请核对组名、上下标和旋转轴标题，尤其注意排版软件重新保存或合并变换后的效果。

原表表头、轴标签和已绑定的旧工程都需要核对单位。以电流密度为例，`10 A/m²` 与 `1 mA/cm²` 等价，`10 A/m²/kg` 另有质量归一化，不能沿用同一纵轴。改标签不会重算数据。确认额外倍率或量纲冲突时，请恢复正确单位，或先按实验记录换算原表再生成图件。

## 在 LibreOffice Draw 中保留双图标签

在双图工具中设置 `draw_document=true`，或给 `scripts/render_pair.py` 加 `--draw-document`。这会同时生成 `figure.outlined.svg` 和 `figure.draw.fodg`。不需要预装 LibreOffice，默认不生成 Draw 副本。

1. 用 Draw 打开 `figure.draw.fodg`。每条文字轮廓都有独立的对象标题。直接打开转曲 SVG 再另存时，Draw 可能丢弃标签。修改文字请使用原始工程。
2. 从 Draw 导出 SVG，保留原始尺寸。导出的对象标题包含标签原文。如果交付系统还要求显式的 `aria-label`，在插件根目录运行下方命令。三个参数依次为原交付目录、Draw 导出的 SVG、新文件名。

   ```sh
   python scripts/draw_labels.py output saved.svg accessible.svg
   ```

3. 程序核对交付文件指纹、页面尺寸、标题原文与顺序，将每个对象自己的标题写入对应 SVG 组。遇到标题丢失、改名、顺序变化或输出文件已存在时停止。该检查不判断手改曲线是否仍与实验数据一致，交付前请对照 PDF 核对最终图件。

## 定位大画布中的元素与恢复指定工程

DSH 默认模式下，概览最多列出 60 个元素。用 `figure_anchors` 传同一份 `doc` 和可选的 `element_query`，只读查询当前画布。省略查询参数仍列锚点。MCP 直连和关闭简洁回复的宿主可直接查看完整 `doc.elements`。

| 目的 | element_query |
| --- | --- |
| 查温差标签 | `{"type":"text","text":"ΔTm"}` |
| 按轴名查旧图 | `{"type":"chart","text":"Current (mA)"}` |
| 取某个元素的完整文字 | `{"id":"<上一步的元素 ID>"}` |
| 从第一个元素开始浏览 | `{}` |

条件取交集。ID 和类型精确匹配，文字在当前文本、名称、图题和显式轴名中区分大小写查找连续片段（不含渲染时自动拼接的标题），保留正负号与单位。每页最多 12 条，翻页沿用同一引用和条件，把 `next_offset` 传给 `offset`，遇到 null 即停止。出现 `truncated` 时用 ID 取全再改。重名时按父元素和位置核对，不能确定就先确认。查询不创建新引用，不会从历史或表格数据中选取目标。

用本会话引用和明确 ID 成功执行 `set_text`、`set_chart_properties` 时，概览可能只列编辑目标，标记为 `scope=edit_targets`。用编辑成功后返回的新引用加 `figure_anchors` 的 `element_query` 查询其余元素。数据和历史仍在完整工程中。

保存时记录 `figure_save_project` 返回的 `path` 和 `project_sha256`。换会话或引用失效后，调用 `figure_load_project`，将该值传给 `expected_sha256`。校验范围包括整个文件的字节，换行、BOM 或重新排版也会改变结果。遇到 `PROJECT_CHANGED` 先找回原文件或确认要切换版本，勿自行去掉校验或替换指纹。省略指纹会读取路径下的现有文件。版本号和概览相同也可能来自不同分支，未保存的编辑无法由文件恢复。

## 实体—关系—来源—导出的可核验工作流

对用户提供或用户已明确提取的实体关系，使用 `figure_schematic`。合同使用 `{id,nodes,relations,sources,canvas?,layout?}`；不得用模板名臆造生物学，不把用户声明升级为已核实证据。节点 role 为 `question/method/evidence/conclusion`，shape/kind 等仅为通用图形声明；关系 source/target 必须有效，激活/时序用箭头，抑制用 T 端，include 为包含层级，associate 为并列线，不能用 direction 反转关系类型。

原始参数 builder 为 `mcp/lib/diagram.js` 的 `build(doc,spec)`、`supportsTemplate(tpl)` 与 `previewSVG(spec)`。提交使用 `apply_schematic`，同完整合同保持同一布局和元素 ID，提交时间仅进入历史/metadata；默认保留同语义节点的手工布局，明确要求 `auto_layout` 才重排。历史物化冻结首次元素 ID，普通 group/text 与动态 connector 可独立编辑，渲染按真实 bbox 更新关系而不是保留静态路径。

只有节点显式 `kind:"chart"` 或 `shape:"chart"` 才声明数据 slot，role/entity 绝不自动转数据。slot 保留原生 group、主体文字和虚线区域；随后 `figure_create_chart` 复用正常模板生成真实 chart 并填入区域。唯一 slot 可自动绑定；多 slot 必须同时给 `scene_id`、`node_id`，否则明确拒绝，slot 绑定与 `transform` 互斥。重新生成场景保留同 slot 的 chart/用户内容、稳定 element id 及完整数据/style；`meta.layout.resolution` 和历史物化保存可复现的新旧位置依据。

connector 在同节点同侧按稳定 connector id 分散：1 条取 50%，2 条以 25%/75% 为基准并最多偏移 12.5% 跟随真实方向，更多在距角至少 2mm（边长比例 10%–25%）的边带等距分布。自动折线与 renderer/audit 共用实际 points，箭头按端点切向绘制，不改变 source/target 或 activate/inhibit 的方向。全文档审计另报告普通 chart/panel 与实体的真实碰撞 bbox、面积和 slot 改绑路径；slot 内重叠只有显式声明才豁免。

用 `figure_lineage` 查节点、关系、图例相关来源，以及图表字段映射、零起始原始行号与图元 lookup。`set_chart_data` 仅在 `approved=true` 后替换 inline columns/rows，版本、原数据和 history 不可覆盖；mapping/style/旧统计声明不变，但统计、n、单位必须重新复核。用 `figure_export_bundle` 把 doc、四种导出、lineage 与 `result.json/manifest.json` 写入调用方指定的真实目录。完全保留 output_contract 的公开字段与 case_id；artifact 的 path/sha256、格式、DPI（位图）与 MediaBox（PDF）真实解码后才记录，未知扩展名、缺来源、不可读/不一致 hash 和失败导出保持 `partial`。无真实人类复核记录时 `human_review=null`，未知模型 id/config 同样为 `null`，没有自动视觉验收或官方评分。

合成调用示例（不是论文、固定案例或答案）：

```json
{"contract": {"id": "synthetic-demo", "nodes": [{"id": "q", "label": "合成问题", "role": "question", "evidence": ["note"]}, {"id": "m", "label": "合成方法", "role": "method", "evidence": ["note"]}], "relations": [{"id": "r", "source": "q", "target": "m", "kind": "sequence", "evidence": ["note"]}], "sources": [{"id": "note", "locator": "synthetic-note-v1", "version": "v1"}]}, "preview": true}
```

随后传 `doc`、`lookup` 或真实 `output_directory` 调用上述溯源/结果包工具。不要将 PDF 当背景截图，不执行来源脚本，不读正式 `current.figureproj.json`，不冒称完成官方三例。

辅助工具：`figure_xrd_analyze`（XRD 布拉格/波长换算、空支架背景扣除及 SVG 图稿几何锁定修复与刻度反演核验）、`figure_battery_analyze`（Neware/LAND/BioLogic 语义电池循环分析：容量、CE、保持率、连续电流阶段与分支 dQ/dV）、`figure_ms_analyze` / `figure_ms_figure`（GC-MS/HRMS/在线质谱分析与发表图）、`figure_schematic`（明确实体—关系合同）、`figure_lineage`（图元—来源回溯）、`figure_export_bundle`（SVG/PNG/PDF 与来源清单）、`figure_journals`（列期刊预设）、`figure_apply_journal`（套期刊）、`figure_recolor`（换配色）、`figure_place` / `figure_panel_layout`（定位与多面板）、`figure_history` / `figure_revert`（历史与回滚）、`figure_save_project` / `figure_load_project`（工程文件）、`figure_open_viewer`（人工复核查看器）。

示意图使用结构化 `{id,nodes,relations,sources,canvas?,layout?}`：节点必须明确 label/role，关系必须明确 source/target/kind；include 表示原生包含分组，associate 为无向并列线，activate/sequence 为箭头，inhibit 为 T 端。提交走 `apply_schematic` 历史事务，移动节点时动态 connector 按真实 bbox 重算；同语义节点默认保留手动布局，只有 `layout.auto_layout=true` 才显式重排。`set_chart_data` 只有用户显式 `approved=true` 才可替换 inline 数据，并要求 source_ref/version；mapping/style 和统计 metadata 不变，原始版本归档，缺 n 或单位时要求统计重审。

侧栏「实体关系」支持结构化 JSON、实体/关系/来源逐行编辑、不确定性、真实人工记录、隔离 FigRender 预览和历史提交。来源文字只是用户提供内容，不执行代码、不声称 verified。手动文本/层叠/颜色保持原生可编辑；不能用像素外观冒充来源正确性、论文复现、GUI 视觉验收或官方评分。

## 模板能力与科学坐标限制

模板能力以当前 figure_templates 的结果为准。


- `full`：图表可从有效数据与映射本地真实生成 SVG；无数据行或 render 异常是失败，不是占位成功。已支持的示意图 `full` 仅表示可用明确 `contract.nodes/relations/sources` 生成原生可编辑矢量，`auto_generate=false`，不做数据自动关联或科学内容推断。四阶段 Graphical Abstract 内置标签仅为合成示例，不是论文、官方三例或评分结果。
- `layout`：**只创建复合空版式**，必须告诉用户不会自动填图，再逐面板提供数据与图表。
- `unsupported`：若存在未支持的图型，默认不推荐、图库默认隐藏；仅可预览示意图，明显标注且禁止应用。AI/MCP/`apply_template` 入口都必须实际校验，不能只禁用 UI。

ROC/PCA、火山图、生存曲线等统计图模板仅绘制用户已提供的坐标/统计列（如 FPR/TPR、PC1/PC2、log2FC/p 值、生存率曲线），不会从原始样本数据自动拟合 ROC/AUC、主成分、差异检验或生存模型；必须向用户核对输入列含义。

EIS Nyquist 只使用用户提供的 Z′ 和已经取负的 −Z″ 数值列，单位标签真实，横纵轴保持同一个 px/Ω 比例，非等比拉伸禁止；不擅自取负、改写原始行或做等效电路拟合。Bode 频率轴为 log10，非正值排除并明确报告数量。

服务端 MCP/HTTP 的所有格式都从 canonical `FigRender` SVG 生成：SVG 直出，svg2pdf-py 生成矢量 PDF，pypdfium2 负责栅格化与 PDF 验证，Pillow 只编码/校验位图。`panel_id` 可参照一个 `type=panel` 或 `type=chart`：panel 仅包含目标及后代，范围含 transform/padding，top-left/top-right 标签向上扩 0.6mm + 一字号，below 标签扩 1.2 字号；chart 仅把完整 canonical SVG 的根 `width/height/viewBox` 裁成该 chart 的实际 mm 范围，不改源 doc/canvas/data/映射或图元坐标。其他 chart 的画幅外矢量可保留在 SVG，但最终 PNG/PDF 不得混入。未知 id、rect/group、重复 id 或不可见元素精确拒绝，不回退整图。默认文件名区分 `_panel-id` 与 `_chart-id`，MCP `px`、位图尺寸与 PDF 物理范围一致。透明 **only PNG**，只移除默认画布底色，不删除显式白色图元。浏览器本地 PDF 仍为栅格单页；旧 Pillow-only renderer 仅是旧 API 兼容，不是正式回退。

## Excel 工作簿导入

- `figure_open_data` 接受本机 .xlsx/.xlsm/.xls `path`，或真实工作簿 Base64 `xlsx_base64` + `file_name`；不支持 .xlsb。`sheet` / `sheet_name` 选择工作表，`header_row` 从 1 开始，改变后必须重新读取。返回遵守共同结构：`data:{columns,rows}`、`sheets`、`sheet_name`、`header_row`、`notices`、`source_info:{file_name,sha256,...}`，另有 `stats/recommended`。
- 后续 `figure_create_chart` 可将返回 `data` 原样放在 `data.inline`，也可直接在同一工具的 `data` 中传 `xlsx_base64/path` 及所选工作表、表头。数字和布尔值保持类型；只使用所选工作表的持久化 rows，不自动算术或重算公式。
- .xlsx/.xlsm 由 openpyxl 只读打开，不执行宏/公式、不加载外部工作簿链接。公式只取缓存；缺缓存置空，notices 显示实际单元格位置，最多列 50 个并报告余数。旧 .xls 由 xlrd 读取 BIFF 存储值，不能提供逐公式缓存缺失诊断。单文件最多 20 MiB，另限制工作表、行列、单元格与 XML 解压量。
- GUI 的「导入数据」在模板推荐前展示文件/工作表选择/表头行/刷新解析、notices、真实列统计及前几行；预览和重新解析不改 doc/history。用户确认后现有 `App.commit` 的 note 记录 file/sheet/header row/SHA-256。GUI 将实际文件字节分块转 Base64 发给本机 `POST /api/import-spreadsheet`，错误会明确说明需要正在运行的图工作台服务；preview 不请求模型、不传 API key。CSV/JSON/TSV 的本地 parse-modal 流程不变。**没有 XLSX 导出。**

SVG/HTML 静态导入必须遵循 **先 sanitize、后 rasterize**；不直接执行 HTML、嵌入活动 DOM 或加载远程资源。

## MCP 直连调用示例

协议：stdio 上一行一个 JSON-RPC 2.0 请求；`tools/call` 返回 `result.content[0].text`，是顶层含 `ok` 的 JSON 字符串；失败时 `ok:false` 且 `error` 为中文消息。单条命令示例（在插件根目录运行，`<doc>` 原样填入上一步返回的 doc 对象）：

```bash
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"figure_create","arguments":{"journal_id":"nature-single","title":"组间比较","dpi":300}}}' | python mcp/server.py
```

握手（每个会话一次）：

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"agent","version":"1"}}}
```

1. 建画布（套 Nature 单栏预设 89×170mm）：

```json
{"jsonrpc":"2.0","id":10,"method":"tools/call","params":{"name":"figure_create","arguments":{"journal_id":"nature-single","title":"组间比较","dpi":300}}}
```

2. 建图（`data` 使用单一 csv/json 文本源或 inline；工作簿使用 `figure_open_data` 返回的 `data` 作为 inline，或传 path/xlsx_base64 与选择项）：

```json
{"jsonrpc":"2.0","id":11,"method":"tools/call","params":{"name":"figure_create_chart","arguments":{"doc":<doc>,"data":{"csv":"category,group,value,error,time,value2\nA,g1,11.270,0.568,2026-01-05,14.824\nA,g1,11.043,0.987,2026-01-12,12.697"},"template_id":"tpl-bar-grouped","journal_id":"nature-single","palette_id":"npg","transform":{"x":10,"y":12,"w":70,"h":60}}}}
```

3. 建锚点（之后可用 `@<锚点id>` 指代该区域）：

```json
{"jsonrpc":"2.0","id":12,"method":"tools/call","params":{"name":"figure_add_anchor","arguments":{"doc":<doc>,"label":"(a) 主图","bbox_norm":{"x":0.06,"y":0.08,"w":0.6,"h":0.72},"note":"主论断：B 组均值显著高于 A 组"}}}
```

4. 自然语言改图（把用户指令解析成 EditOp[]；元素 id 以 doc 内实际 id 为准）：

```json
{"jsonrpc":"2.0","id":13,"method":"tools/call","params":{"name":"figure_apply_edits","arguments":{"doc":<doc>,"ops":[{"op":"move","targets":["txt-title"],"x":6,"y":5,"reason":"标题移到左上角"},{"op":"set_style","targets":["txt-title"],"style":{"fontSizePt":8},"reason":"字号 8pt，高于 Nature 最小 5pt"}]}}}
```

5. 结构检查与审阅：

```json
{"jsonrpc":"2.0","id":14,"method":"tools/call","params":{"name":"figure_check","arguments":{"doc":<doc>}}}
```

```json
{"jsonrpc":"2.0","id":15,"method":"tools/call","params":{"name":"figure_review","arguments":{"doc":<doc>,"journal_id":"nature-single"}}}
```

6. 渲染 SVG 预览与导出（`out_path` 建议绝对路径）：

```json
{"jsonrpc":"2.0","id":16,"method":"tools/call","params":{"name":"figure_render","arguments":{"doc":<doc>,"format":"svg"}}}
```

```json
{"jsonrpc":"2.0","id":17,"method":"tools/call","params":{"name":"figure_export","arguments":{"doc":<doc>,"format":"tiff","dpi":300,"out_path":"out/fig1.tiff"}}}
```

7. 历史与回滚、工程文件：

```json
{"jsonrpc":"2.0","id":18,"method":"tools/call","params":{"name":"figure_revert","arguments":{"doc":<doc>,"rev":2}}}
```

```json
{"jsonrpc":"2.0","id":19,"method":"tools/call","params":{"name":"figure_save_project","arguments":{"doc":<doc>,"path":"out/fig1.figureproj.json"}}}
```

其余工具的入参/出参以 `tools/list` 返回的 inputSchema 为准。

## 用合成数据检查移动、来源和导出

以下只是通用实体与虚构表格的 **DEMO**，没有论文、单位、官方三例或评分。图表替换中的 `approved:true` 只能由实际用户确认，DeepSeek 不得自行伪装授权。

```json
{"contract":{"id":"demo-flow","template":"flow","nodes":[{"id":"q","label":"DEMO question","role":"question","shape":"box","evidence":["s-demo"]},{"id":"m","label":"DEMO method","role":"method","shape":"process","evidence":["s-demo"]}],"relations":[{"id":"r","source":"q","target":"m","kind":"sequence","direction":"forward","evidence":["s-demo"]}],"sources":[{"id":"s-demo","locator":"DEMO synthetic narrative §1","version":"demo-v1","text":"Only synthetic user text; not a paper."}],"canvas":{"width_mm":120,"height_mm":60,"dpi":96}},"preview":true}
```

把该对象作为 `figure_schematic.arguments` 调用后：

1. 从返回 doc 确认实际 `q`、`m`、`r` 与来源，不把模板文案当科学结论；需要 Graphical Abstract 时另设 `template:"graphical_abstract"`，并明确提供 question/method/evidence/conclusion 四角色。
2. 调用 `figure_apply_edits`，`ops:[{"op":"move","targets":["q"],"dx":5,"dy":3}]`；重新 `figure_render`，普通节点的文字仍可编辑，connector 按新 bbox 生成而非残留静态路径。默认再次 `figure_schematic` 保留这个手动布局。
3. 调用 `figure_open_viewer({"doc":<doc>})` 人工检查。只有真实复核人完成检查后，才在合同 `human_review` 中记录 reviewer/checked_at/outcome/notes；自动 `not_recorded` 不得改写成“人类已通过”。
4. 替换已有 chart 时，实际用户批准后使用 `figure_apply_edits`，op 为 `{"op":"set_chart_data","targets":["<真实chart-id>"],"approved":true,"data":{"columns":["condition","response"],"rows":[["CONTROL",6],["TREATMENT",8]]},"source_ref":"DEMO-v2.csv","version":"v2"}`。保留 mapping/style/统计原声明；旧 rows 入 `data_history`，统计标为 required，inline 下标不冒称原文件行号。`figure_lineage` 的 `lookup` 再做实际字段/行反查。改变来源说明或外部对象本身绝不能更新已批准的 rows。
5. 用 `figure_export` 分别输出 `svg`、`png`、`pdf`；需要完整可追溯包时用 `figure_export_bundle`，明确 `output_directory`、实际 `input_source`、`case_id:"DEMO-not-official"` 与所需格式。检查真实文件、SHA-256、result/manifest 与解码结果；缺材料、非法形状、引用悬挂、转换失败必须分别保留失败状态，不能用预览占位代替成功。

## 单位与坐标约定

- 文档内一律 **mm**（位置、尺寸）与 **pt**（字号、线宽）。
- `bbox_norm` 是 0–1 归一化坐标（相对画布）；换算 `x_mm = norm.x × canvas.width_mm`。
- `transform` 的 x/y 是元素外接框**左上角**。
