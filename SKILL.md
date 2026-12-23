---
name: figure-drawing
description: 用本地科研绘图工具导入表格、仪器数据或已有工程，生成 HER 与 Raman、酶动力学与 DSF 双图、其他数据图或实体关系图。支持期刊排版、工作台改图、数据溯源和 SVG、PDF、PNG、JPEG、TIFF 导出。
---

# 科研绘图

已有原始文件或工程时直接走对应入口。任务已明确时跳过无关工具、模板全表和源码检索。数据、单位、重复定义、比较方向及标注均以原始材料和用户明确要求为准。禁止伪造数值、n、误差、显著性和审阅记录。

## 两份原表做双栏图

一次调用 figure_data_pair，传 recipe、left_path、right_path 和新的空 output_directory，使用绝对路径。默认使用固定计算、布局、配色和标注。勿先建空文档、列期刊或手绘两幅子图。

| recipe | 左侧输入 | 右侧输入 | 还需核对 |
| --- | --- | --- | --- |
| her_raman | 极化 CSV，电位 V 与各组电流密度 | 双列 Raman TXT，保留采集注释 | 按实测点报告 D、G 峰，区分原始峰高比与线性扣基线峰高比 |
| kinetics_dsf | 底物浓度及各组重复列 | 温度 °C 和原始荧光 | 从实验记录或用户指定的比较方向取得 reference_group 和速率单位 y_label。ΔTm 等于另一组减参照组，严禁按列序或名称猜参照 |

轴名仅使用已知单位，不把导数当原始信号，不把重复列数解释为生物学重复。换表提供新路径、空输出目录和 refresh_project（优先保留已保存工程中的手调样式）或 refresh_from（原 pair.json），二选一。勿同时更改参照和轴名。查看 changes.preserved、warnings、pair.json 的 ok 与 checks。双图和多格式包仅按 ready_for_review 返回的 output_directory 与 delivery_files 列出交付物，不推测脚本路径，说明未迁移的编辑或待核实项。严格复现用 npm run figure -- --replay 指定原 pair.json 和对应的 --input、--output，细则见 docs/local-comparison.md。

## 其他图和已有工程

- 改已有图先 figure_load_project。新图用 figure_create 建画布，再用 figure_create_chart 建图。期刊或模板不明确才按条件查询 figure_journals、figure_templates。full 可建图，layout 只建空版式，unsupported 禁用。
- CHI 或 Autolab NOVA 原件直接传 data.instrument_path。依据声明的列、单位、扫描段和采集顺序，禁止按电位重排、合并重复值或跨缺口连线。其他折线按原顺序用 line_order=input。逐行有误差半宽时传 point_errors，例如 {"column":"sd","spread":"SD"}。
- CSV、JSON、TSV、双列光谱 TXT、Excel 首选 data.path。需核对表头、工作表或映射时调用 figure_open_data。工作表用 sheet_name，header_row 从 1 开始，改变后重读。只读公式缓存，缺失值不补算，不执行宏。仪器不明确时用 figure_detect_instrument 和 figure_open_instrument。
- 统计图只绘已有坐标和统计列，不推断拟合结论。Nyquist 保持等比例，核实虚部符号，禁止擅自取负。Bode 对数轴说明排除的非正值。独立分析、示意图和 MCP 调用示例按需查 docs/figure-tools.md。图中关系只来自明确材料。多数据槽同时指定 scene_id、node_id。
- 用 figure_add_anchor 标识面板。修改用 figure_apply_edits 一次提交相关 ops。位置和尺寸用 mm，字号与线宽用 pt。画布示例 {"op":"set_canvas","canvas":{"width_mm":183,"height_mm":86}}。替换原表必须获用户明确同意，set_chart_data 传 approved=true、source_ref、version 和数据，再核对映射与统计。禁止直接改工程对象。保存冲突先备份后核实。

## 会话与异常

- DSH 收到含 figure_ref 的 doc 时，直接将该对象作为下次 doc。编辑成功用新引用，失败保留原引用。工作簿 data 或仪器 table 引用原样传给 data.inline。先 figure_save_project 再跨会话，过期时重新加载。MCP 直连沿用完整对象。
- 遇到 needs_input、EDIT_INVALID 等错误，按 field、usage、next_action 和候选值定位。能依据当前材料确定的参数错误只改参数后再试。SCAN_ORDER、SCAN_GROUP 按实际扫描恢复，SCAN_MAPPING 核对列。SCAN_ROW、SCAN_COLUMNS 或缺少科学依据时，指出原表行号和疑点，集中询问。禁止原样重试、补点、改峰窗、改单位名代替换算或修改指纹。
- 用 figure_lineage 核对图元与来源，单行查询 lookup={element_id,source_row}，行号从 0 开始。改图后运行 figure_check。annotations.status 为 issue 时，确认原意后将 annotations.repair_ops 交 figure_apply_edits 再检查。needs_review 交作者核实，undo_or_refresh_pair 用撤销或原表重建。
- 多格式交付用 figure_export_bundle。单文件用 figure_export 指定 out_path。只有需要 SVG 原文时才调用 figure_render。核对文件、尺寸、负号、裁切、重叠及 warnings，partial 必须说明。要工作台时用 figure_open_viewer。
- 仅在需要时用 figure_review，fallback 必须说明为规则意见。自动检查与结构化审阅不能证明人工视觉验收或科学真实性。保护密钥和原表。SVG/HTML 先清理再渲染，不执行内嵌代码。
