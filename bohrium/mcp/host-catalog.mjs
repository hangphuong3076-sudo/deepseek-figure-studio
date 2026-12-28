// DSH exposes only top-level parameters. Keep nested examples and recovery
// instructions here. Direct MCP clients continue to see the full tools.json.
// Registration is explicit and stable for the life of a host. It never depends
// on guessing intent or on provider support for deferred tool discovery.
const specialistTools = new Set([
  'figure_xrd_analyze', 'figure_battery_analyze', 'figure_ms_analyze', 'figure_ms_figure',
  'figure_fit_peaks', 'figure_analyze_bet', 'figure_fit_eis', 'figure_schematic',
])
const pairTools = new Set([
  'figure_data_pair', 'figure_load_project', 'figure_save_project', 'figure_apply_edits',
  'figure_anchors', 'figure_check', 'figure_lineage', 'figure_scientific_audit',
  'figure_history', 'figure_revert', 'figure_render', 'figure_export', 'figure_export_bundle',
  'figure_open_viewer',
])

export function selectHostTools(tools, profile = 'all') {
  if (profile === 'all') return tools
  if (profile === 'charts') return tools.filter(t => !specialistTools.has(t.name))
  if (profile === 'pairs') return tools.filter(t => pairTools.has(t.name))
  throw new Error('toolProfile 只能是 all、charts 或 pairs。')
}

const common = {
  doc: '原样传回最新 doc（可为 {figure_ref}）。',
  table: '{columns,rows} 或单区块 instrument-dataset。',
  approved: '仅用户明确确认后传 true 写回 chart_id，默认只读。',
  source: '实际操作者 user/ai。',
  journal_id: 'figure_journals 返回的预设 id。',
  palette_id: '配色 id，如 npg、aaas。',
  transform: '位置和尺寸 {x,y,w,h}，单位 mm。',
  data_base64: '与 file_name 配套，和 path 二选一，限 300 MiB。',
}

const catalog = {
  figure_xrd_analyze: {
    description: 'XRD 2θ/θ/d/Q 及跨波长换算、校准、扣背景、归一化后偏移，保留断口。也可诊断、原位修复并核验 SVG 文字。',
    mode: 'analyze/diagnose_svg/edit_svg/verify_svg。',
    patterns: '多谱 [{table 或 path,x,y,x_quantity,x_unit,wavelength_angstrom,target_wavelength_angstrom,zero_shift_deg,dwell_time_s,background,normalization,offset,draft_selector}]。',
    reference_peaks: '参考棒 {style:"stick",angle,intensity,phase,card} 或标注 {style:"label",angle,label,pattern,marker} 数组。',
    repairs: '仅文字 [{id?,selector?,match_text?,tspan_index?,attribute?,value}]，不改几何。',
    root: '相对路径的基准目录。',
  },
  figure_battery_analyze: {
    description: 'Neware/LAND/BioLogic 电池循环容量、库仑效率、保持率与分支 dQ/dV。缺活性质量保留 mAh，不猜质量或倍率。',
    column_roles: '角色→列名，如 cycle,step,state,time,voltage,current,capacity,charge_capacity,discharge_capacity,c_rate。',
    units: '角色或列名→实测单位。',
    dq_dv: '{grid_points,window}，平滑窗口为不超过网格点数的正奇数。',
  },
  figure_ms_analyze: {
    description: '本地质谱分析，先 validate 预检，需确认时经用户同意再传 confirmed=true。谱库匹配仅为候选，面积百分比不等于质量分数。',
    route: '仅注册路由，如 gcms/composition、link/gcms-library。',
    body: '对应路由请求体，详见 docs/ms/。',
  },
  figure_ms_figure: {
    description: '在 doc 绘制 GC-MS TIC 叠图、EI 棒谱或类别组成。result 与 data 二选一，不做自动鉴定或跨运行对齐。',
    template_id: 'tpl-gcms-tic-overlay/tpl-ms-stick/tpl-gcms-class-composition。',
    result: 'TIC 用 traces:[{run_label,chart}]，EI 用 query_peaks、mz+intensity 或 peaks，组成用 gcms/composition 结果。',
    data: '显式表 {columns,rows}，列序 x,y,group。',
    parameters: '按模板选 top_n,offset_fraction,run_label,title,peak_labels,merge_below_pct。',
  },
  figure_create: {
    description: '建空文档，默认 120×90 mm、300 DPI。将返回的 doc 传给 figure_create_chart。两种原表双图优先 figure_data_pair。',
    journal_id: '如 nature-single、custom-blank。',
  },
  figure_templates: {
    description: '查模板 id 和能力。full 可绘图，layout 仅空版式，unsupported 禁用且默认隐藏。',
    category: 'chart/diagram/composite。',
    chart_type: '如 bar、line、volcano。',
    capability: 'full/layout/unsupported。',
  },
  figure_journals: {
    description: '查期刊与用途预设 id、栏宽、字号下限和推荐 DPI。',
    category: 'journal/thesis/poster/magazine/presentation/custom。',
  },
  figure_open_data: {
    description: 'csv/json/path/xlsx_base64 四选一。行数见 stats.n_rows。TXT 不返回 data，建图复用 data.path。工作簿的 data 原样传给 figure_create_chart 的 data.inline（可为 {figure_ref}），勿转抄。',
    path: '本机 CSV/TSV/JSON/XLSX/XLSM/XLS 或 UTF-8 双列光谱 TXT（空格或制表符，保留 # 注释）。',
    xlsx_base64: '工作簿内容，限 20 MiB，附纯文件名 file_name。',
    sheet_name: '工作表名，与 sheet 别名保持一致。',
    header_row: '表头行号，从 1 起。',
  },
  figure_detect_instrument: {
    description: '只读仪器文件头，列出候选格式和依据，再用 figure_open_instrument。提供 path 或 file_name + data_base64。',
  },
  figure_open_instrument: {
    description: '解析 XRD/XPS/Raman/电化学等仪器文件，返回表与 source_info。XPS 元素需核验，漂移仅提示。伏安建图直接用 figure_create_chart 的 data.instrument_path。',
    format_id: '按 figure_detect_instrument 候选指定，勿猜。',
    layout: 'long/wide。',
    block_ids: '读取指定数据块 id 数组。',
  },
  figure_fit_peaks: {
    description: 'XPS/Raman 有界分峰，返回背景、包络、组分、残差和统计量。',
    data: '{columns,rows} 并指定 x_column、y_column，或改用 doc + chart_id。',
    spec: '{window:[lo,hi],background,components:[{id,shape,center,fwhm,height,eta}]}，如 pseudo_voigt 的峰参数用 {value,bounds:[min,max]}。',
  },
  figure_analyze_bet: {
    description: 'BET 比表面积分析，默认按 Rouquerol 四判据选区。单位不明先核实。',
    data: '{columns,rows} 并指定 p_column、n_column，或改用 doc + BET chart_id。',
    p_column: '相对压力 p/p₀ 列。',
    n_column: '吸附量列。',
    unit: 'cm3/g STP 或 mmol/g。',
    adsorbate: 'N2/Ar/Kr 或截面积 nm²。',
    p_range: '手动区间 [lo,hi]。',
    bjh: '可选 {branch}，desorption/adsorption，仅 N2 77 K。',
  },
  figure_fit_eis: {
    description: 'EIS 等效电路有界拟合，返回参数、标准误、χ² 和曲线。虚部符号不明或冲突时先核实。',
    data: '{columns,rows} 并指定 f_column、re_column、im_column，或改用 doc + chart_id。',
    f_column: '频率列，Hz。',
    im_convention: "Z'' 或 -Z''。",
    circuit: '如 R0-p(R1,CPE1)-W1。',
    initial: '参数数组或键值表。',
    bounds: '[lower,upper]。',
    weighting: 'modulus/unit/proportional。',
  },
  figure_create_chart: {
    description: '由数据建图并返回新 doc，默认推断模板。HER+拉曼、动力学+DSF 优先 figure_data_pair。SCAN_ORDER/SCAN_GROUP 按建议调整，SCAN_ROW/SCAN_COLUMNS 核对原表和通道，禁止补点盲试。遮挡查 layout_audit。',
    data: '仅选 csv/json/inline/path/xlsx_base64/instrument_path。inline 原样传回 {figure_ref} 或 {columns,rows}。工作簿可附 sheet_name/header_row。伏安原件优先 instrument_path，可附 format_id、block_ids。',
    template_id: '如 tpl-bar。layout 仅空版式，unsupported 禁用。',
    line_order: 'input 按采集顺序，x 升序。正回扫必须 input。',
    point_errors: 'line/line_multi/scatter 长表逐点误差棒 {column:"sd",spread:"SD"}，独立列为非负对称半宽，类型 SD/SEM/95CI 须有据。',
    mapping: '槽位→列名，覆盖推断。长表传 x、y，分组折线用 group，散点分组用 color。',
    scene_id: '示意图多槽位须同时指定 scene_id 和 node_id。',
    node_id: 'chart 节点 id，唯一槽位自动绑定，槽位与 transform 互斥。',
  },
  figure_apply_edits: {
    description: '按序整批编辑，失败不部分写入，按 ops[i] 零基索引修正。支持 move,resize,rotate,set_text,set_style,set_color,add_element,delete,group,ungroup,align,distribute,z_order,add_anchor,remove_anchor,update_anchor,apply_template,apply_journal,recolor,panel_layout,set_canvas,note,set_scientific_contract,set_chart_properties,apply_schematic,layout_schematic,apply_diagram_text,set_chart_data,set_doc_title,apply_chart_style。',
    ops: '操作数组，如 {op:"set_canvas",canvas:{width_mm:183,height_mm:86,dpi:300}}（兼容 update_canvas）。元素用 targets:[id]，set_text 传 text，set_style 传 style，set_chart_properties 传 properties:{axes?,presentation?}。apply_template 传 template_id、data:{columns,rows}（不包 inline）、options:{journal_id?,palette_id?}。set_chart_data 必须有明确授权 approved:true、source_ref 和 version。这两项的 data 可直接传表引用。校验失败按 field 和 usage 纠正。',
  },
  figure_apply_journal: {description: '套用期刊预设调整画布和字号，复核 warnings。'},
  figure_recolor: {
    description: '按配色方案重映射颜色，保留中性色。',
    strategy: 'byOrder/byHue（默认）/byRole。',
  },
  figure_add_anchor: {
    description: '添加命名锚点。bbox_norm（0–1）与 bbox_mm 二选一，均为 {x,y,w,h}，可关联 element_ids。',
  },
  figure_anchors: {description: '默认列锚点。传 element_query 只查当前元素，重名按位置核对，长文用 id 取全。'},
  figure_place: {
    description: '按左上角绝对毫米坐标放置，可同时改尺寸。',
    target: '元素 id 或 @锚点id。',
  },
  figure_panel_layout: {
    description: '将 panel 子元素排入行列网格，默认间距 2 mm，可附 labels 数组。',
  },
  figure_check: {
    description: '检查期刊、字号、DPI、越界和 300 DPI 渲染文字压线，查 rendered_layout。双图核对峰位、峰比、温差、n 和图例辅助线。查 annotations.issues，确认后将 repair_ops 交 figure_apply_edits 再查，needs_review 需人工核实。',
  },
  figure_render: {
    description: '传 format=svg 预览并查 rendered_layout。长 SVG 用 reply_mode=full 取全文。空版式不算成图，写盘用 figure_export。',
    format: '仅 svg。',
  },
  figure_export: {
    description: '导出单文件，默认全图。PDF/位图依赖 svg2pdf-py、pypdfium2、Pillow。多格式交付用 figure_export_bundle，导出后仍需人工看图。',
    format: 'svg/pdf/png/jpeg/tiff。',
    dpi: '默认沿用画布 DPI。',
    out_path: '默认在当前目录自动命名。',
    panel_id: '仅裁出唯一可见 panel/chart，找不到不回退全图。',
    transparent: '仅 PNG。',
  },
  figure_review: {
    description: 'DSH 只做结构化文本审阅，失败回退离线规则，不改走直连或发送图片。区分 mode=model/fallback，不能声称已看图或核实数据。最终 PDF 人工核验。',
    png_base64: 'DSH 不传图。Python 直连仅限 PNG/JPEG Base64 或 data URL，限 20 MiB，禁 SVG/远程地址。',
  },
  figure_history: {
    description: '每页 20 条版本摘要，含操作类型。回退前核对 origin_rev。完整记录用 reply_mode=full。',
    before_rev: '查更早一页，传 next_before_rev，null 时停止。',
  },
  figure_revert: {description: '回滚到指定 rev，追加历史记录，保留原历史。'},
  figure_save_project: {
    description: '保存 *.figureproj.json 工程与历史，保留 path 和 project_sha256 供恢复。',
    expected_sha256: '原路径更新校验原指纹。冲突时另存，勿自动换指纹。',
    create_only: '只新建，不覆盖。与指纹互斥。',
    assets: '可选资源映射 {名称:内容}。',
  },
  figure_load_project: {
    description: '从本机工程文件恢复 doc 与历史。',
    expected_sha256: '传保存时的 project_sha256 防止读错版本，不匹配时核对文件。',
  },
  figure_open_viewer: {description: '启动或复用本地工作台，传 doc 可推送显示，返回 URL。'},
  figure_scientific_contract: {
    description: '查写科学论证与逐图统计，省略 contract 或传 {} 只读。补丁保留省略字段，panels 整体替换。statistics 传 {} 保留、null 全清，单图对象整体替换，单图 null/{} 清该图。仅记录有证据的信息。',
    contract: '可填 schema_version,results_question,figure_claim,falsifier,archetype,hero_panel,panels:[{element_id,label,sequence,question,evidence_role,decisive_comparison,unique_gain,claim_dependency,destination}]。statistics 按图 id 映射 {n_definition,biological_replicates,technical_replicates,center,spread,uncertainty_source,uncertainty_column,test,correction,comparison,p_value,source_data,unit_x,unit_y}，spread=SD/SEM/95CI/range，uncertainty_source=replicates/column。',
  },
  figure_scientific_audit: {
    description: '离线审计论证、面板证据、统计溯源、单位、最终尺寸、成图碰撞及双图标注。支持长表 point_errors。查 scientific_ready、coverage 和 warnings，未覆盖不判通过，不猜 n、SD/SEM、检验或结论。',
  },
  figure_schematic: {
    description: '按用户提供的实体关系构建可编辑示意图。来源未核实，禁止外部代码。保留手动布局，显式 layout.auto_layout=true 才重排，preview=true 附 SVG。',
    contract: '{id,nodes,relations,sources,canvas?,layout?}。节点 role=question/method/evidence/conclusion，显式 kind/shape=chart 才是数据槽。关系 {source,target,kind} 引用节点 id，kind=activate/inhibit/include/associate/sequence。',
  },
  figure_lineage: {
    description: '查图元与源数据行的双向对应、版本及来源，未声明原始哈希记 unknown。',
    lookup: '{element_id?,source_row?}，行号从 0 起。',
  },
  figure_export_bundle: {
    description: '多格式导出，含可编辑工程、lineage、result.json 和 manifest。实际解码核验格式、尺寸与 DPI，缺源或失败标 partial。仅传已知模型配置，不传密钥。仅按 ready_for_review 的 output_directory 和 delivery_files 列交付物。',
    output_directory: '明确的新目录或空目录，不与原工程或已有文件共用目录。',
    output_contract: '如 {formats:["svg","pdf",{format:"png",dpi:300}]}，可指定 filename，另支持 jpeg/tiff。',
    input_source: '路径、{path,sha256?,locator?} 或数组，仅核对哈希。',
    case_id: '真实案例 id。',
    model_id: '实际模型 id，未知省略。',
    model_config: '明确提供的模型配置，未知省略。',
    ui_native_result_status: '宿主界面实际状态。',
    human_review: '仅记录已完成的人工复核。',
  },
  figure_data_pair: {
    description: '两种原表双图优先用此工具，一次读取、计算、排版并导出 SVG/PDF/300 DPI PNG 和工程。保留单位和正负号。遇 needs_input 按 next_action 核实或补齐，勿盲重试，转述 warnings。换表 refresh_from 与 refresh_project 二选一，不改参照或轴标题。仅按 ready_for_review 的 output_directory 和 delivery_files 列交付物。',
    recipe: 'her_raman 或 kinetics_dsf。',
    left_path: 'HER 电位 V + 各组电流密度 mA/cm² 宽表，或底物浓度 + 各组重复列（如 WT_1,WT_2,WT_3）。',
    right_path: '双列拉曼谱 TXT（cm⁻¹），或温度 °C + 各组原始荧光 a.u.。',
    left_sheet: '左工作簿可见表名。多表须指定，换表沿用已绑定名称。',
    right_sheet: '右工作簿可见表名。多表须指定，换表沿用已绑定名称。',
    left_header_row: '左表表头行，从 1 起。换表默认沿用。',
    right_header_row: '右表表头行，从 1 起。换表默认沿用。',
    output_directory: '使用新的空目录。',
    reference_group: '新建动力学图须按记录或用户指定 DSF 参照组原名，ΔTm=另一组减此组，禁按列序猜。',
    refresh_project: '已保存的双图工程 JSON 路径，按样品身份保留可识别的手动样式。',
    refresh_from: '上次验收的 pair.json 路径。',
    x_label: '左图横轴含单位，默认沿用表头。',
    y_label: '左图纵轴，动力学需给实测单位。',
  },
}

function entry(tool) {
  const name = typeof tool === 'string' ? tool : tool?.name
  return Object.hasOwn(catalog, name) ? catalog[name] : undefined
}

export function hostDescription(tool) {
  return entry(tool)?.description ?? tool?.description ?? ''
}

export function hostParameterDescription(tool, key, property) {
  const hints = entry(tool)
  if (hints) {
    if (key !== 'description' && Object.hasOwn(hints, key)) return hints[key]
    if (Object.hasOwn(common, key)) return common[key]
  }
  return property?.description ?? ''
}
