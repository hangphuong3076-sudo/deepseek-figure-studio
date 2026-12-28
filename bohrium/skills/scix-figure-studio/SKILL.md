---
name: scix-figure-studio
description: 在玻尔本地项目中从 TXT 光谱、CSV、Excel、原始仪器数据或可编辑工程生成科研图，支持 HER 与拉曼、动力学与 DSF 双图、逐点误差棒、改图、标注复核与投稿导出。
user-invocable: true
---

# 科研绘图工作台

在当前玻尔项目里工作，使用项目内路径。只读用户指定的数据。单位、参照组、峰比口径、重复定义不明确时先核实，不能补造。不要对原请求盲目重试。

- 画数据图先用一次 `figure_quick`，传 `paths`，需要时传 `variant`。它按固定规则读取、出图并写出全部文件。返回的 `ask.y` 表示文件没写单位，先问用户再带 `y_label` 重画；`ask.technique` 表示没写明是什么测量，问过后带 `technique` 重画；`unused`、`notes`、`warnings` 要如实转告。
- 改名、不画某条曲线或只画一段横轴，再调用一次 `figure_quick`，带 `samples` 或 `x_range`，不用打开工程。
- 其余 `figure_*` 工具在本会话第一次调用 `figure_quick` 之后才出现。只需要它们、不需要出图时，不传 `paths` 调用一次即可。
- HER + 拉曼用一次 `figure_data_pair`，传 `recipe=her_raman`、`left_path`（V 和 mA/cm² 宽表）、`right_path`（双列 cm⁻¹ 原始光谱，可含 # 注释）和新的 `output_directory`。
- 动力学 + DSF 用 `recipe=kinetics_dsf`，左表底物浓度和每组重复列，右表温度与原始荧光，按实验记录明确 `reference_group`。需要时给 `y_label`。逐点使用均值与 SD，温差按目标组减参照组报告。
- 仪器先用 `figure_detect_instrument` / `figure_open_instrument`。普通表格用 `figure_open_data`。建图用 `figure_create` 和 `figure_create_chart`。长表逐点误差棒用 `point_errors={"column":"sd","spread":"SD"}`。不要用误差带替代。
- 现有工程用 `figure_load_project`，原样传回最新 doc。用 `figure_apply_edits` 修改，`figure_save_project` 存到新路径。要完整工作台时才调用 `figure_open_viewer`，替换画布前先核实未保存改动，返回本机地址。
- 用户给出参考截图时，先用读图工具打开截图，看清图型、分面、配色、标注和坐标范围，再用上面的工具重建。数值只取自数据文件，不从截图读数。
- 用 `figure_check` 查碰撞与标注，`figure_scientific_audit` 查证据和统计。审阅工具只做离线规则检查。多格式交付用 `figure_export_bundle`，`input_source` 传项目内文件路径数组。
- 只按 ready_for_review 返回的 output_directory 和 delivery_files 列出交付物。说明 warnings，partial 不声称已交齐。合成示例须明确标记，不能用作实验结论。
