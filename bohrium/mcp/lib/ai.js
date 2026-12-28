/**
 * shared/lib/ai.js — FigAI
 * DeepSeek client, prompt builders and deterministic offline fallbacks.
 *
 * Frozen contract: shared/lib/API.md (section FigAI).
 * No dependencies, no module system. Loaded after figdoc/ops/palette/presets
 * via <script> tags; must also run standalone under Node.
 *
 * Load order: figdoc -> ops -> palette -> presets -> data -> render -> tiff
 *             -> export -> ai -> storage
 */
(function (global) {
  "use strict";

  var FigAI = {};

  // ------------------------------------------------------------------
  // Constants (frozen by API.md)
  // ------------------------------------------------------------------

  FigAI.DEFAULT_BASE_URL = "https://api.deepseek.com";
  FigAI.DEFAULT_MODEL = "deepseek-flash";
  FigAI.VISION_MODEL = "deepseek-flash";
  // 整图审阅回答通常远长于普通问答；调用时读取，测试可临时调低。
  FigAI.REVIEW_TIMEOUT_MS = 180000;

  var STATE = {
    apiKey: "",
    baseUrl: FigAI.DEFAULT_BASE_URL,
    model: FigAI.DEFAULT_MODEL,
    visionModel: FigAI.VISION_MODEL,
    proxyUrl: ""
  };

  // ------------------------------------------------------------------
  // config / enabled
  // ------------------------------------------------------------------

  /**
   * FigAI.config({apiKey, baseUrl, model, visionModel, proxyUrl}) -> void
   * Empty apiKey disables the model path (enabled() === false).
   * proxyUrl (if set) replaces the request URL entirely (v2 proxy mode).
   */
  FigAI.config = function (opts) {
    if (opts === undefined || opts === null) return;
    if (typeof opts !== "object") throw new Error("config 参数必须为对象");
    if ("apiKey" in opts) STATE.apiKey = opts.apiKey ? String(opts.apiKey) : "";
    if ("baseUrl" in opts && opts.baseUrl != null && opts.baseUrl !== "") {
      if (typeof opts.baseUrl !== "string") throw new Error("baseUrl 必须为字符串");
      STATE.baseUrl = opts.baseUrl;
    }
    if ("model" in opts && opts.model) {
      if (typeof opts.model !== "string") throw new Error("model 必须为字符串");
      STATE.model = opts.model;
    }
    if ("visionModel" in opts && opts.visionModel) {
      if (typeof opts.visionModel !== "string") throw new Error("visionModel 必须为字符串");
      STATE.visionModel = opts.visionModel;
    }
    if ("proxyUrl" in opts) {
      if (opts.proxyUrl != null && opts.proxyUrl !== "" && typeof opts.proxyUrl !== "string") {
        throw new Error("proxyUrl 必须为字符串");
      }
      STATE.proxyUrl = opts.proxyUrl ? String(opts.proxyUrl) : "";
    }
  };

  FigAI.enabled = function () {
    return !!STATE.apiKey;
  };

  // ------------------------------------------------------------------
  // Small utils (self-contained: ai.js must run without other lib files)
  // ------------------------------------------------------------------

  function trimSlash(s) {
    return String(s).replace(/\/+$/, "");
  }

  function round1(v) {
    return Math.round(Number(v) * 10) / 10;
  }

  function round2(v) {
    return Math.round(Number(v) * 100) / 100;
  }

  function escapeRegExp(s) {
    return String(s).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function oneLine(s) {
    return String(s == null ? "" : s).replace(/\s+/g, " ").trim();
  }

  function trunc(s, n) {
    s = String(s == null ? "" : s);
    return s.length > n ? s.slice(0, n - 1) + "…" : s;
  }

  function cell(s, n) {
    return trunc(oneLine(s).replace(/\|/g, "\\|"), n == null ? 24 : n);
  }

  function isObj(v) {
    return v !== null && typeof v === "object" && !Array.isArray(v);
  }

  function elementMap(doc) {
    var m = {};
    var els = (doc && doc.elements) || [];
    for (var i = 0; i < els.length; i++) {
      if (els[i] && els[i].id) m[els[i].id] = els[i];
    }
    return m;
  }

  /** Canvas size in mm; safe defaults for malformed docs. */
  function canvasSize(doc) {
    var c = (doc && doc.canvas) || {};
    return {
      w: typeof c.width_mm === "number" ? c.width_mm : 120,
      h: typeof c.height_mm === "number" ? c.height_mm : 90
    };
  }

  /**
   * Bounding box (mm) of an element; group/panel recurse over children.
   * Local implementation so ai.js works even if FigDoc is not loaded.
   */
  function elementBbox(el, byId, seen) {
    if (!el || !el.transform) return null;
    if (seen[el.id]) return null;
    seen[el.id] = true;
    var t = el.transform;
    var b = { x: Number(t.x) || 0, y: Number(t.y) || 0, w: Number(t.w) || 0, h: Number(t.h) || 0 };
    if ((el.type === "group" || el.type === "panel") && el.children && el.children.length) {
      for (var i = 0; i < el.children.length; i++) {
        var c = byId[el.children[i]];
        var cb = c ? elementBbox(c, byId, seen) : null;
        if (!cb) continue;
        var x2 = Math.max(b.x + b.w, cb.x + cb.w);
        var y2 = Math.max(b.y + b.h, cb.y + cb.h);
        b.x = Math.min(b.x, cb.x);
        b.y = Math.min(b.y, cb.y);
        b.w = x2 - b.x;
        b.h = y2 - b.y;
      }
    }
    return b;
  }

  function bboxIntersects(a, b) {
    if (!a || !b) return false;
    return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
  }

  // ------------------------------------------------------------------
  // Prompt builders
  // ------------------------------------------------------------------

  var OP_HELP = [
    "可用 EditOp 类型与关键字段（op 字段只能取这些值）：",
    "- move: {targets, dx, dy}（相对位移 mm）或 {targets, x, y}（绝对位置 mm）",
    "- resize: {targets, w, h}（mm，最小 0.1）",
    "- rotate: {targets, rotation}（绝对角度）或 {targets, angle}（相对角度）",
    "- set_text: {targets, text}（仅 type=text 元素）",
    "- set_style: {targets, style:{...}}（合并补丁：fontSizePt / fontWeight:normal|bold / fontStyle:normal|italic / textAlign:left|center|right / fill / stroke / strokeWidthPt / opacity / dash / fontFamily / lineHeight 等）",
    "- set_color: {targets, color, stroke?}（color 写入 style.fill，stroke 写入 style.stroke）",
    "- add_element: {element:{id?, type, transform:{x,y,w,h}, ...}}",
    "- delete: {targets}",
    "- group: {targets, id?}；ungroup: {targets}",
    "- align: {targets, mode: left|center|right|top|middle|bottom}（多目标对齐到共同包围盒；单目标对齐到画布）",
    "- distribute: {targets, orientation: horizontal|vertical}（≥3 个目标才生效）",
    "- z_order: {targets, to: front|back|forward|backward}",
    "- add_anchor: {anchor:{id?, label, bbox_mm 或 bbox_norm}}；update_anchor: {anchor:{id,...}}；remove_anchor: {anchor:{id}}",
    "- apply_template: {template_id}；apply_journal: {journal_preset_id}",
    "- apply_schematic: {contract:{id,nodes,relations,sources,canvas?,layout?,theme?,groups?},auto_layout?:false}（来源链接的严格声明式示意图；禁止猜实验体/方向）",
    "    示意图 contract 键：theme（图形风格，取 presets 的 diagram_themes，如 soft-card/outline-academic/numbered-card/side-bar/solid-block/mono-grey，null=通用样式）；layout.mode：layered 分层/grid 网格/manual 手动（默认）/flow DAG 分层（回边绕外）/snake 蛇形/stages 阶段容器/lanes 泳道/tree 树形/cycle 环形/timeline 时间轴（direction LR|TB、rows）；groups:[{id,label,color?}] 阶段分组；节点可选 group/step(徽标)/subtitle(第二行)/kind: decision(菱形)/shape: terminal(胶囊起止)|chevron(人字条)；关系 label 为出边文字（判断的 是/否 贴在线上）；中文换行遵守闭合标点不作行首、开括号不留行尾",
    "- layout_schematic: {diagram_id, auto_layout:true, layout?:{mode,...}, theme?:<themeId>}（按已保存合同显式重排；可同时改布局模式或主题）",
    "- apply_diagram_text: {text:'A -> B -> C\nA -> B : 是\n## 阶段名\n##2 结题?\n(结束)', layout?:{mode}, theme?:<themeId>}（文字语法一行一图：-> 连线、:标签为出边文字、## [id ]阶段名开 group、?/？结尾为判断、()包裹为起止；未知节点报行号；先 preview 再 commit）",
    "- set_scientific_contract: {contract:{schema_version?,results_question?,figure_claim?,falsifier?,archetype?,hero_panel?,panels?,statistics?}}（科学论证合同；statistics 存于各 chart，逐图申报）",
    "- set_chart_properties: {targets:[chartId], properties:{axes?, characterization?, presentation?, references?, bands?, significance?, letters?}}（图表属性唯一入口；不改 chartType 与原始数据行）",
    "    axes 键：xLabel/yLabel（字符串）、xScale/yScale（linear|log）、gridlines（布尔）、y2（右纵轴 {series:[系列名…], label?, min?, max?}，仅 line_multi/scatter，series=宽表列名或分组值，至少留 1 条在左轴；null 移除）、xMin/xMax/yMin/yMax（number|null 坐标范围；范围外数据计数进 warnings，不修改原始行；log 轴下界须 >0）",
    "    characterization 键：technique、x_reverse（布尔）、x_scale（linear|log10，注意与 axes 的 log 不同写法）、x_label/y_label、curves[{role:fit|component|baseline, column, label?}]（column 必须是内联数据真实列名）、fit_model、fit_source（固定 provided_by_user_fit）、peak_annotations[{x, label}]、normalize（none|max_to_unity）、offset_each_series（数字，仅视觉偏移）、equal_aspect（布尔）；null 清除表征",
    "    presentation 键（展示覆盖，不改数据/统计）：axes.{x,y}.{title,tick}.{fontSizePt,color,fontWeight}（tick 另支持 hidden:true 隐藏刻度线与数字）、legend.{position: none|right|top|bottom|inside-tr|inside-tl|inside-br|inside-bl|inside-best|inline（仅曲线图型，系列名写在曲线右端）,fontSizePt,color,frame}、plot.{frame: open|box, tickDirection: out|in, axisWidthPt(0=不画轴线), tickLengthPt(0=不画刻度线), markerSizePt, lineWidthPt, markerFill: solid|hollow, markerCycle, dashCycle, background, gridColor, seriesColors:{mode:gradient,palette:<顺序配色id>,reverse?,colorbar?}, componentFill:true（表征 component 曲线向基线填充）, errorStyle: bars|band（band 仅 line/line_multi 误差带）, lineOrder: input|x（仅普通折线，input 按原始行顺序保留往返扫描，x 按横坐标升序，换风格时勿修改）}、series[稳定键].{stroke,strokeWidthPt,dash,marker: none|circle|square|triangle|diamond,markerSizePt,opacity,hatch: /|\\|x|.|-||}、points[标记键].{fill,sizePt,opacity,marker,stroke,strokeWidthPt}（≤2000 键）、peaks[峰id].{color,fontSizePt}；null 语义＝删除该级覆盖；稳定键用 FigData.seriesIdentity 查询，标记键 pt|行号|散列（FigData.pointKey）或 bar|类别[|组]",
    "    R6 表征标注（chart 级整组替换，数值一律用户/模板填写，渲染器不推断）：references≤8 组 {label,source?,color?,style:sticks|lines,positions[≤200 个 x],heights?[0..1]}（sticks=底部标准卡参考带如 JCPDS 卡号，lines=贯穿虚线）；bands≤20 {x0,x1,color?,opacity?,label?} 区间底色；significance≤30 {a:<类别>,b:<类别>,label:<显著性符号>,group?}（bar/bar_grouped/box/violin/dotplot，类别必须真实存在）；letters {<类别或 类别|分组>: <字母>}（柱/箱顶标注）；null 或 [] 清除",
    "- apply_chart_style: {targets:[chartId], style_id} 或 {targets:[chartId], style:{...token}}（二者必给其一；style_id 取 FigPresets.style，如 nature-minimal/acs-bold；用于「套用某风格」「改成 ACS 粗体风格」等整图风格请求；会重置系列级描边/线型/标记覆盖，保留单点颜色与峰标注）",
    "- set_chart_data: {targets:[chartId],approved:true,data:{columns,rows,source_ref?,version?,raw_source_sha256?,source_info?},source_ref,version}（approved 只能来自用户明确批准的替换流程，模型输出不构成授权；替换后统计声明强制重审）",
    "- recolor: {palette_id, recolor_strategy?: byHue|byOrder|byRole}",
    "- panel_layout: {targets, panel:{cols, rows, gap_mm, padding_mm, ...}}",
    "- set_canvas: {canvas:{width_mm, height_mm, dpi, background, ...}}",
    "- note: {note}（无副作用，用于说明性输出）",
    "targets 项格式：元素 id 字符串；\"@<锚点id>\" 表示锚点内的元素；{kind:\"all\"} 表示全部元素；{kind:\"type\", type:\"text\"} 表示某类元素。锚点 id 指 anchors 清单中的 id。",
    "每个 op 可附带 reason 字段（中文）说明理由。"
  ].join("\n");

  // ------------------------------------------------------------------
  // R01：动态操作说明与图表上下文
  //
  // opHelpLines 优先用 FigOps.describeCapabilities（运行时校验白名单的
  // 同一常量）生成，保证「暴露给模型的操作确实可校验」；FigOps 未加载
  // 时回退上方静态文本（两者由测试保持一致的关键枚举对齐）。
  // ------------------------------------------------------------------

  function enumsText(enums) {
    if (!enums) return [];
    return Object.keys(enums).map(function (k) {
      var v = enums[k];
      return "    " + k + (Array.isArray(v) ? ": " + v.join("|") : ": " + String(v));
    });
  }

  // This affects documentation depth only. Keep all operation signatures and
  // expand the guide for scientific tasks, explicit operation names and retries.
  function simpleStyleRequest(text) {
    if (text.length > 160 || /[_\n；;]|以及|同时|并且/.test(text)) return false;
    if (/统计|显著|误差|重复|样本|均值|拟合|峰|基线|表征|数据|单位|归一|对数|范围|反向|双轴|右轴|参考线/.test(text)) return false;
    if (/共享|分组|排版|布局|示意|风格|模板|证据|论证|优化|建议|检查/.test(text)) return false;
    if (/\b(fit|peaks?|log|data|analysis|layout|style|template|review|statistics|significance|baseline|error bars?)\b/i.test(text)) return false;
    return /字号|字体|字重|粗体|斜体|颜色|换色|改色|线宽|线型|线条粗细|虚线|实线|点大小|网格线|刻度方向|图例位置|\b(font|color|colour|linewidth|dashed|bold|italic|gridlines)\b/i.test(text);
  }

  function opHelpLines(doc, selection, simpleStyle) {
    var F = global.FigOps;
    if (F && typeof F.describeCapabilities === "function" && F.OP_SPECS) {
      try {
        var caps = F.describeCapabilities({ doc: doc, selection: selection });
        var lines = ["可用 EditOp 类型与关键字段（op 字段只能取这些值；枚举与运行时校验白名单同源）："];
        if (simpleStyle) lines.push("以下按样式任务展开参数。保留原始数据、统计与采集顺序，峰位、显著性和区间只用用户或模板提供的值。");
        caps.ops.forEach(function (o) {
          if (o.op === "add_anchor" || o.op === "update_anchor" || o.op === "remove_anchor") {
            return; // 与锚点说明行合并，避免重复
          }
          lines.push("- " + o.usage);
          if (simpleStyle && o.op === "set_chart_properties" && o.enums) {
            // Use the live validator's keys and enums, including new presentation fields.
            var relevant = Object.assign({}, o.enums);
            ["axes.y2", "curves[].role", "characterization.keys",
              "characterization.fit_source", "characterization.normalize"].forEach(function (key) {
              delete relevant[key];
            });
            lines.push(enumsText(relevant).join("\n"));
            lines.push("    presentation.axes.{x,y}.{title,tick}.{fontSizePt,color,fontWeight}（tick 可设 hidden）；legend.{position,fontSizePt,color}；peaks[峰id].{color,fontSizePt}。使用图中系列稳定键和标记键，默认→plot→series→points，null 删除该级覆盖。");
            return;
          }
          if (simpleStyle && (o.op === "panel_layout" || o.op === "apply_diagram_text")) return;
          if (simpleStyle && o.op === "apply_chart_style") {
            lines.push("    整套风格会重置系列级覆盖，局部样式请用 set_chart_properties。");
            return;
          }
          if (o.fields) lines.push("    字段：" + o.fields.join(", "));
          if (simpleStyle && o.op === "set_scientific_contract") return;
          if (o.op === "set_style") lines.push('    原生线条、路径和边框可按元素 id 改线宽，例如 {"op":"set_style","targets":["元素id"],"style":{"strokeWidthPt":0.6}}。组内线条各有样式，请按目标宽度分别列出实际线条 id。');
          if (o.enums) enumsText(o.enums).forEach(function (t) { lines.push(t); });
          if (o.notes) o.notes.forEach(function (n) { lines.push("    注意：" + n); });
        });
        lines.push("- add_anchor: {anchor:{id?, label, bbox_mm 或 bbox_norm}}；" +
          "update_anchor: {anchor:{id,...}}；remove_anchor: {anchor:{id}}");
        var notApplicable = caps.ops.filter(function (o) { return !o.applies; });
        if (notApplicable.length) {
          lines.push("当前选择范围不适用（仅供了解，不要对当前选择使用）：");
          notApplicable.forEach(function (o) {
            lines.push("- " + o.op + "：" + (o.reason || "不适用"));
          });
        }
        lines.push("targets 项格式：元素 id 字符串；\"@<锚点id>\" 表示锚点内的元素；" +
          "{kind:\"all\"} 表示全部元素；{kind:\"type\", type:\"text\"} 表示某类元素。");
        lines.push("每个 op 可附带 reason 字段（中文）说明理由。");
        return lines.join("\n");
      } catch (e) { /* fall through to static text */ }
    }
    return OP_HELP;
  }

  // 图表结构摘要（R01/R03 图表上下文）：chartType、mapping、axes、
  // characterization 当前值、可用列名与缺失计数、统计声明状态。
  // 只输出元数据与计数，绝不包含原始数据行。
  function hasInlineChartRows(chart) {
    var inline = chart && chart.data && chart.data.inline;
    var rows = Array.isArray(inline) ? inline
      : (inline && Array.isArray(inline.rows) ? inline.rows : []);
    return rows.length > 0;
  }

  function emptyChartSlotLine(el) {
    return "### " + el.id +
      "（空图位：尚未放入图表，没有曲线、数据或系列；不要对它改系列样式）";
  }

  function chartContextLines(el) {
    var c = el.chart;
    if (!c || typeof c !== "object") return emptyChartSlotLine(el);
    if (!c.chartType || !hasInlineChartRows(c)) return emptyChartSlotLine(el);
    var lines = ["### " + el.id + "（" + (c.chartType || "未知图型") + "）"];
    if (c.mapping && Object.keys(c.mapping).length) {
      lines.push("- mapping: " + JSON.stringify(c.mapping));
    }
    lines.push("- axes: " + JSON.stringify(
      (c.axes && typeof c.axes === "object") ? c.axes : {}));
    if (global.FigData && typeof global.FigData.describeChartStyle === "function") {
      try {
        var st = el.style || {};
        var dcs = global.FigData.describeChartStyle(c, {
          fontSizePt: st.fontSizePt, fontFamily: st.fontFamily
        });
        lines.push("- 当前实际渲染样式（未单独设置的项为默认值）: " + JSON.stringify(dcs));
      } catch (e) { /* 样式摘要失败不阻塞上下文 */ }
    }
    if (c.characterization && Object.keys(c.characterization).length) {
      lines.push("- characterization: " + JSON.stringify(c.characterization));
    }
    if (c.legend) lines.push("- legend: " + c.legend);
    if (c.paletteId) lines.push("- paletteId: " + c.paletteId);
    var inline = c.data && c.data.inline;
    if (inline && Array.isArray(inline.columns)) {
      var rows = Array.isArray(inline.rows) ? inline.rows : [];
      var scan = Math.min(rows.length, 5000);
      var missing = inline.columns.map(function () { return 0; });
      for (var r = 0; r < scan; r++) {
        var row = rows[r];
        if (!Array.isArray(row)) continue;
        for (var ci = 0; ci < inline.columns.length; ci++) {
          var v = row[ci];
          if (v === null || v === undefined || v === "") missing[ci]++;
        }
      }
      lines.push("- 数据列（" + inline.columns.length + " 列 / " + rows.length +
        " 行，缺失计数）：");
      inline.columns.forEach(function (name, i) {
        lines.push("    - " + name + (missing[i] ? "（缺失 " + missing[i] + "）" : ""));
      });
    } else {
      lines.push("- 数据：未内联绑定（data_bound=false）");
    }
    if (c.statistics && Object.keys(c.statistics).length) {
      lines.push("- statistics: 已申报 " + Object.keys(c.statistics).length + " 项（改数据后需重审）");
    } else {
      lines.push("- statistics: 未申报");
    }
    if (global.FigData && typeof global.FigData.seriesIdentity === "function") {
      try {
        var ident = global.FigData.seriesIdentity(c);
        if (ident && ident.length) {
          lines.push("- 可编辑系列（稳定键，presentation.series 按此覆盖）：" +
            ident.slice(0, 12).map(function (s) {
              return s.key + (s.label && s.label !== s.key ? "(" + trunc(s.label, 20) + ")" : "");
            }).join("、") + (ident.length > 12 ? " 等" : ""));
        }
      } catch (e) { /* 身份计算失败不阻塞上下文 */ }
    }
    if (c.presentation && Object.keys(c.presentation).length) {
      var presBits = [];
      if (c.presentation.series) {
        presBits.push("series:" + Object.keys(c.presentation.series).length + " 项覆盖");
      }
      if (c.presentation.legend) presBits.push("legend 已覆盖");
      if (c.presentation.axes) presBits.push("axes 已覆盖");
      if (c.presentation.peaks) presBits.push("peaks:" + Object.keys(c.presentation.peaks).length + " 项");
      if (presBits.length) lines.push("- presentation: " + presBits.join("；"));
    }
    if (c.data && c.data.source_ref) {
      lines.push("- source_ref: " + trunc(oneLine(c.data.source_ref), 80));
    }
    var sourceInfo = c.data && c.data.source_info;
    var instrument = sourceInfo && sourceInfo.instrument;
    if (instrument && instrument.format_id) {
      var blockLabel = sourceInfo.block_label;
      if (!blockLabel && Array.isArray(sourceInfo.blocks) && sourceInfo.blocks.length === 1) {
        blockLabel = sourceInfo.blocks[0].label;
      }
      var technique = instrument.technique || sourceInfo.technique || instrument.format_id;
      var techniqueLabels = {
        xps: "XPS", raman: "Raman", xrd: "XRD", ftir: "FTIR",
        bet: "BET", uvvis: "UV-Vis", eds: "EDS", cv: "CV", eis: "EIS",
        gcd: "GCD", battery_cycle: "电池循环", tga: "TGA", dsc: "DSC",
        gcms: "GC-MS", ms: "质谱 (ESI/MALDI)", online_ms: "在线质谱"
      };
      var parts = [techniqueLabels[technique] || technique];
      if (blockLabel) parts.push(blockLabel);
      else if (Array.isArray(sourceInfo.blocks) && sourceInfo.blocks.length > 1) {
        parts.push(sourceInfo.blocks.length + "个区块");
      }
      var paramNames = {
        pass_energy: "通能", scan_rate: "扫描速率",
        excitation_wavelength: "激发波长", step_size: "步进",
        temperature: "温度", adsorbate: "吸附质"
      };
      var params = sourceInfo.acquisition || {};
      Object.keys(params).slice(0, 3).forEach(function (key) {
        var param = params[key];
        if (param && typeof param === "object" && param.value !== undefined) {
          parts.push((paramNames[key] || key) + " " + param.value +
            (param.unit ? " " + param.unit : ""));
        }
      });
      lines.push("- 仪器数据：" + trunc(oneLine(parts.join("，")), 180));
    }
    return lines.join("\n");
  }

  function renderChartContext(doc, selection) {
    var els = (doc && doc.elements) || [];
    var charts = els.filter(function (el) { return el && el.type === "chart"; });
    if (!charts.length) return "";
    var scoped = charts;
    if (Array.isArray(selection) && selection.length) {
      var picked = charts.filter(function (el) {
        return selection.indexOf(el.id) >= 0;
      });
      // 默认范围＝选中对象；选中非图表时仍给全文档图表摘要的最小清单
      // （仅 id 与图型），不发送整图细节。
      if (picked.length) scoped = picked;
      else return charts.slice(0, 8).map(function (el) {
        if (!el.chart || !el.chart.chartType || !hasInlineChartRows(el.chart)) {
          return emptyChartSlotLine(el);
        }
        return "- " + el.id + "（" + ((el.chart && el.chart.chartType) || "?") +
          "；未选中，如需修改请在指令中写该 chart id）";
      }).join("\n");
    }
    var cap = 8;
    var shown = scoped.slice(0, cap);
    var lines = shown.map(chartContextLines).filter(Boolean);
    if (scoped.length > cap) {
      lines.push("（其余 " + (scoped.length - cap) + " 个图表未展开；请按元素 id 指定）");
    }
    return lines.join("\n");
  }

  function renderElementTable(doc) {
    var els = (doc && doc.elements) || [];
    if (!els.length) return "（当前文档没有元素）";
    var byId = elementMap(doc);
    var indexById = {};
    var children = {};
    var roots = [];
    els.forEach(function (el, index) {
      if (!el || !el.id) return;
      indexById[el.id] = index;
      if (el.parent_id && byId[el.parent_id] && el.parent_id !== el.id) {
        (children[el.parent_id] || (children[el.parent_id] = [])).push(el);
      } else {
        roots.push(el);
      }
    });
    function typeRank(el) {
      return el.type === "text" ? 0 : el.type === "line" ? 1 :
        el.type === "path" ? 2 : 3;
    }
    function orderedElements() {
      var out = [], seen = {};
      function visit(el) {
        if (!el || !el.id || seen[el.id]) return;
        seen[el.id] = true;
        out.push(el);
        var kids = (children[el.id] || []).slice().sort(function (a, b) {
          return typeRank(a) - typeRank(b) || indexById[a.id] - indexById[b.id];
        });
        kids.forEach(visit);
      }
      roots.forEach(visit);
      els.forEach(visit);
      return out;
    }
    var lines = ["| id | type | name | bbox_mm(x,y,w,h) | text/说明 |", "|---|---|---|---|---|"];
    var ordered = orderedElements();
    for (var i = 0; i < ordered.length; i++) {
      var el = ordered[i];
      if (!el || !el.id) continue;
      var b = elementBbox(el, byId, {});
      var bbox = b ? round1(b.x) + "," + round1(b.y) + "," + round1(b.w) + "," + round1(b.h) : "-";
      var desc = el.type === "text" ? cell(el.text, 24) : cell(el.name || (el.chart && el.chart.chartType) || "", 24);
      var styleFacts = "";
      if (el.type !== "chart" && el.style) {
        var stroke = el.style.stroke == null ? "" : String(el.style.stroke).trim();
        var fill = el.style.fill == null ? "" : String(el.style.fill).trim();
        if (stroke && stroke.toLowerCase() !== "none") {
          styleFacts += " 描边 " + cell(stroke, 24);
        }
        if (fill && fill.toLowerCase() !== "none" && fill.toLowerCase() !== "transparent") {
          styleFacts += " 填充 " + cell(fill, 24);
        }
        if (el.type === "text" && el.style.fontSizePt != null) {
          styleFacts += " 字号 " + cell(el.style.fontSizePt, 12) + "pt";
        }
        var weight = el.style.fontWeight;
        var numericWeight = Number(weight);
        if (el.type === "text" && (String(weight).toLowerCase() === "bold" ||
            (weight != null && weight !== "" && isFinite(numericWeight) && numericWeight >= 600))) {
          styleFacts += " 粗体";
        }
      }
      var strokeWidthFact = el.style && el.style.strokeWidthPt != null
        ? " 描边 " + el.style.strokeWidthPt + "pt" : "";
      lines.push("| " + el.id + " | " + el.type + " | " + cell(el.name, 16) + " | " + bbox + " | " +
        desc + styleFacts + strokeWidthFact + (el.parent_id ? " 父组 " + el.parent_id : "") + " |");
    }
    return lines.join("\n");
  }

  function textStyleTargetProblem(doc, ops) {
    var props = {
      fontSizePt: true, fontWeight: true, fontStyle: true, fontFamily: true,
      textAlign: true, lineHeight: true
    };
    var byId = elementMap(doc);
    for (var i = 0; Array.isArray(ops) && i < ops.length; i++) {
      var op = ops[i], style = op && op.style;
      if (!op || op.op !== "set_style" || !isObj(style)) continue;
      var keys = Object.keys(style);
      if (!keys.length || !keys.every(function (key) { return !!props[key]; })) continue;
      var targets = Array.isArray(op.targets) ? op.targets : [op.targets];
      for (var j = 0; j < targets.length; j++) {
        var id = typeof targets[j] === "string" ? targets[j]
          : (targets[j] && typeof targets[j].id === "string" ? targets[j].id : null);
        var el = id && byId[id];
        if (el && el.type !== "text") {
          return id + " 是 " + el.type +
            "，字号/字体属性只对文字元素有效；请改为对应的文字元素 id";
        }
      }
    }
    return null;
  }

  function renderAnchorTable(anchors) {
    if (!anchors || !anchors.length) return "（当前文档没有锚点）";
    var lines = ["| id | label | bbox_mm(x,y,w,h) | note |", "|---|---|---|---|"];
    for (var i = 0; i < anchors.length; i++) {
      var a = anchors[i];
      if (!a || !a.id) continue;
      var m = a.bbox_mm || {};
      lines.push("| " + a.id + " | " + cell(a.label, 16) + " | " +
        (m.x != null ? round1(m.x) + "," + round1(m.y) + "," + round1(m.w) + "," + round1(m.h) : "-") +
        " | " + cell(a.note, 24) + (Array.isArray(a.element_ids) && a.element_ids.length ? " 元素：" + a.element_ids.join(", ") : "") + " |");
    }
    return lines.join("\n");
  }

  function renderHistoryTail(historyTail) {
    if (!historyTail || !historyTail.length) return "";
    var lines = ["最近操作历史（仅供参考，勿重复执行已完成的操作）："];
    var n = Math.min(historyTail.length, 10);
    for (var i = historyTail.length - n; i < historyTail.length; i++) {
      var item = historyTail[i];
      var text = item && item.ops ? JSON.stringify({ label: item.label, ops: item.ops }) : JSON.stringify(item);
      lines.push("- " + trunc(oneLine(text), 200));
    }
    return lines.join("\n");
  }

  function requireDoc(x, fnName) {
    if (!isObj(x)) throw new Error(fnName + " 缺少有效的 doc 参数");
  }

  function requireInstruction(x, fnName) {
    if (typeof x !== "string" || !x.trim()) throw new Error(fnName + " 缺少有效的 instruction 参数");
  }

  /**
   * FigAI.buildEditMessages({doc, instruction, anchors, selection, historyTail}) -> messages
   */
  FigAI.buildEditMessages = function (opts) {
    opts = opts || {};
    requireDoc(opts.doc, "buildEditMessages");
    requireInstruction(opts.instruction, "buildEditMessages");
    var doc = opts.doc;
    var anchors = Array.isArray(opts.anchors) ? opts.anchors : (doc.anchors || []);
    var selection = Array.isArray(opts.selection) ? opts.selection : [];
    var parts = [
      "你是一个科研绘图编辑器的 AI 助手。你只能通过输出 EditOp 操作来修改文档，绝不能直接声称已修改。",
      opHelpLines(doc, selection),
      "当前文档元素清单：",
      renderElementTable(doc),
      "锚点清单：",
      renderAnchorTable(anchors)
    ];
    var chartCtx = renderChartContext(doc, selection);
    if (chartCtx) {
      parts.push(selection.length
        ? "选中图表的结构摘要（当前值；不含原始数据行）："
        : "文档图表结构摘要（默认全部列出；不含原始数据行）：");
      parts.push(chartCtx);
    }
    if (selection.length) {
      parts.push("当前选中元素：" + selection.join(", "));
    }
    var hist = renderHistoryTail(opts.historyTail);
    if (hist) parts.push(hist);
    parts.push(
      "输出要求：只输出一个 JSON 对象：{\"ops\":[...],\"explanation\":\"...\"}。" +
      "ops 是 EditOp 数组，explanation 用一句中文说明你做了什么。" +
      "不要输出 markdown 代码块标记，不要输出 JSON 之外的任何文字。"
    );
    return [
      { role: "system", content: parts.join("\n") },
      { role: "user", content: "用户指令：" + oneLine(opts.instruction) }
    ];
  };

  /**
   * FigAI.buildAssistMessages({doc, instruction, anchors, selection, history,
   *   chartPart, checks, journalProfile}) -> messages
   * 对话+修改方案统一入口：system 给固定工作方式提示词 + 文档/锚点/图表上下文，
   * 末尾追加 history（原样）与 user 指令。模型输出 {"reply","ops"}。
   */
  FigAI.buildAssistMessages = function (opts) {
    opts = opts || {};
    requireDoc(opts.doc, "buildAssistMessages");
    requireInstruction(opts.instruction, "buildAssistMessages");
    var doc = opts.doc;
    var anchors = Array.isArray(opts.anchors) ? opts.anchors : (doc.anchors || []);
    var selection = Array.isArray(opts.selection) ? opts.selection : [];
    var parts = [
      "你是科研绘图编辑器里的助手，和用户一起改进当前这张图。你有两种能力：用中文回答问题；提出可以直接执行的修改方案（EditOp）。",
      "工作方式：",
      "1. 用户只是提问或讨论时，正常回答，ops 留空数组。对“适不适合/够不够好/有没有问题/能不能投某刊”等判断或评价问题，先直接回答并列出具体建议，ops 留空，在末尾询问是否需要生成修改方案；只有用户要求修改，或问“怎么改/帮我优化/给点建议”时才给 ops。",
      "2. 用户要求修改，或者问“怎么改更好”“给点建议”“帮我优化”这类问题时，必须给出具体修改方案：reply 里用编号列表逐条说明改什么、改成多少、为什么；ops 里放能实现这些修改的 EditOp，与 reply 的条目一一对应。数值要具体（例如“坐标轴标题字号 7pt 改为 8pt”），不要只说“适当调大”。",
      "3. 现有操作做不到的建议，在 reply 里单独列为“需要你手动处理”并说明原因，不要为它编造 op。",
      "4. 你不能直接改图。所有修改都要等用户点“同意并修改”后才执行，所以不要说“已修改”“已完成”，要说“我建议”。",
      "5. 下面“当前实际渲染样式”一行给出的就是图上现在生效的字号、线宽、刻度方向、边框、颜色等（未单独设置的项已按默认值列出）。请据此分析，不要说看不到这些设置。",
      "6. 你看到的是结构化文档和样式数值，不是渲染后的像素，也没有原始数据行。不要编造数据、显著性、样本量；不要评价科学结论是否成立；不要宣称符合某期刊的投稿要求。确实涉及这些时用一句话说明边界即可，不要每次回答都重复。",
      "7. 只修改用户提到的或与问题直接相关的对象；用户选中了对象或用 @锚点 指定了对象时，优先只改这些对象。不改图表类型，不改原始数据。当描述可能对应多个对象（如不同面板中的两条红曲线、两个 x 轴）时，在 reply 中列出候选项（元素 id + 所属面板或可见文字），只修改最可能的一项并说明理由；若无法可靠判断，请用户用锚点标记。",
      opHelpLines(doc, selection, !opts.fullOpHelp && simpleStyleRequest(opts.instruction)),
      "当前文档元素清单：",
      renderElementTable(doc),
      "锚点清单：",
      renderAnchorTable(anchors)
    ];
    var chartCtx = renderChartContext(doc, selection);
    if (chartCtx) {
      parts.push(selection.length
        ? "选中图表的结构摘要（当前值；不含原始数据行）："
        : "文档图表结构摘要（默认全部列出；不含原始数据行）：");
      parts.push(chartCtx);
    }
    if (selection.length) {
      parts.push("当前选中元素：" + selection.join(", "));
    }
    var cp = opts.chartPart;
    if (cp && cp.pointKey) {
      var what = cp.part === "bar" ? "柱子" : "数据点";
      parts.push("用户当前点选的图内对象：图表 " + (cp.chartId || "") +
        " 的" + what + "，标记键 " + cp.pointKey +
        (cp.seriesKey ? "，系列键 " + cp.seriesKey : ""));
    }
    var jp = opts.journalProfile;
    if (jp) {
      parts.push("期刊预设：" + (jp.name || jp.id || "") +
        "；栏宽 " + (jp.width_mm != null ? jp.width_mm + "mm" : "未限定") +
        "；正文字号 " + (jp.base_font_pt != null ? jp.base_font_pt + "pt" : "-") +
        "；最小字号 " + (jp.min_font_pt != null ? jp.min_font_pt + "pt" : "-"));
    }
    var checks = Array.isArray(opts.checks) ? opts.checks : [];
    if (checks.length) {
      parts.push("规则检查发现的问题：");
      checks.slice(0, 24).forEach(function (w) {
        parts.push("- [" + (w && w.code ? w.code : "?") + "] " +
          (w && w.message ? w.message : "") +
          (w && w.element_id ? "（" + w.element_id + "）" : ""));
      });
    }
    if (opts.historyOmitted) parts.push("部分早期对话已省略。若本次指令缺少必要的上下文，请向用户核实。");
    parts.push(
      "输出要求：只输出一个 JSON 对象 {\"reply\":\"...\",\"ops\":[...]}。reply 是给用户看的中文回答，可以分段和编号，用 \\n 换行，不要用 markdown 标题或代码块；ops 是 EditOp 数组，没有修改时为 []。不要输出 JSON 之外的任何文字。"
    );
    var messages = [{ role: "system", content: parts.join("\n") }];
    var hist = Array.isArray(opts.history) ? opts.history : [];
    for (var i = 0; i < hist.length; i++) {
      var m = hist[i];
      if (m && (m.role === "user" || m.role === "assistant") && typeof m.content === "string") {
        messages.push({ role: m.role, content: m.content });
      }
    }
    messages.push({ role: "user", content: opts.instruction });
    return messages;
  };

  /**
   * FigAI.requestAssist({doc, instruction, anchors, selection, history,
   *   chartPart, checks, journalProfile})
   *   -> Promise<{reply, ops, mode:"model", repaired?, ops_error?}>
   * 对话+修改方案：要求模型输出 {"reply","ops"}。ops 非空时用 FigOps.validateAll
   * 校验；形状或校验不通过则带原始输出重试一次，仍不通过则丢弃 ops 并回 ops_error。
   * 未配置 key / 网络 / HTTP 错误原样抛出（不做离线回退）。
   */
  FigAI.requestAssist = async function (opts) {
    opts = opts || {};
    requireDoc(opts.doc, "requestAssist");
    requireInstruction(opts.instruction, "requestAssist");
    if (!FigAI.enabled()) {
      throw new AIError("未配置 API Key，无法调用 AI 服务", 0, "no api key");
    }
    var doc = opts.doc;
    var messages = FigAI.buildAssistMessages(opts);

    function repairContext() {
      return simpleStyleRequest(opts.instruction)
        ? FigAI.buildAssistMessages(Object.assign({}, opts, { fullOpHelp: true })) : messages;
    }

    function opsErrors(ops) {
      var errs = [];
      var prob = opsProblem(ops);
      if (prob) { errs.push(prob); return errs; }
      var textTargetProblem = textStyleTargetProblem(doc, ops);
      if (textTargetProblem) errs.push(textTargetProblem);
      if (ops.length && global.FigOps && typeof global.FigOps.validateAll === "function") {
        try {
          var v = global.FigOps.validateAll(ops, doc);
          if (v && v.ok === false && Array.isArray(v.errors)) {
            errs = errs.concat(v.errors);
          }
        } catch (e) {
          errs.push("校验异常: " + (e && e.message ? e.message : String(e)));
        }
      }
      return errs;
    }

    function parseAssist(text) {
      var parsed;
      try { parsed = extractJSON(text); } catch (e) {
        if (typeof text === "string" && text.trim()) {
          return { reply: text.trim(), ops: [], parsedOk: false, parseError: e.message };
        }
        throw e;
      }
      if (Array.isArray(parsed)) {
        // 模型直接给了 ops 数组（无 reply 包装）→ 视为无回复文本
        var arr = parsed;
        var probArr = opsProblem(arr);
        return { reply: "", ops: probArr ? null : arr, rawOps: arr, parsedOk: true, noReply: true };
      }
      if (!isObj(parsed)) {
        return { reply: "", ops: [], parsedOk: false, parseError: "模型返回结构异常：缺少 reply" };
      }
      var reply = parsed.reply;
      if (typeof reply !== "string" || !reply.trim()) reply = parsed.explanation;
      if (typeof reply !== "string" || !reply.trim()) reply = parsed.text;
      if (typeof reply !== "string" || !reply.trim()) {
        return { reply: "", ops: [], parsedOk: false, parseError: "模型返回结构异常：缺少 reply" };
      }
      var ops = Array.isArray(parsed.ops) ? parsed.ops : [];
      return { reply: reply, ops: ops, rawOps: parsed.ops, parsedOk: true };
    }

    var res = await FigAI.chat(messages, { json: true });
    var first = parseAssist(res.text);
    var repairedJson = false;
    if (!first.parsedOk && looksLikeJSONAttempt(res.text)) {
      var repairMsgs = repairContext().concat([
        { role: "assistant", content: String(res.text).slice(0, 8000) },
        { role: "user", content: "上一条输出不是有效 JSON（解析错误：" +
          (first.parseError || "未知错误") + "）。请只输出修正后的 JSON 对象 " +
          "{\"reply\":\"...\",\"ops\":[...]}，不要输出解释或 Markdown 代码围栏。" }
      ]);
      res = await FigAI.chat(repairMsgs, { json: true });
      first = parseAssist(res.text);
      if (!first.parsedOk) {
        return {
          reply: "模型返回的 JSON 格式无法修复，未生成修改方案。",
          ops: [],
          ops_error: first.parseError || "模型输出不是有效 JSON",
          mode: "model",
          repaired: true
        };
      }
      repairedJson = true;
    }
    var ops = normalizeDashAliases(first.ops, doc);
    if (ops === null || ops === undefined) ops = [];

    // 纯文本 / 无 ops：直接返回
    if (!first.parsedOk || !ops.length) {
      var noOpsResult = { reply: first.reply, ops: [], mode: "model" };
      if (repairedJson) noOpsResult.repaired = true;
      return noOpsResult;
    }

    var errs = opsErrors(ops);
    if (!errs.length) {
      var validResult = { reply: first.reply, ops: ops, mode: "model" };
      if (repairedJson) validResult.repaired = true;
      return validResult;
    }

    if (repairedJson) {
      return {
        reply: first.reply,
        ops: [],
        ops_error: errs.join("；"),
        mode: "model",
        repaired: true
      };
    }

    // 校验失败 → 追加两条消息重试一次
    var repairMsgs = repairContext().concat([
      { role: "assistant", content: String(res.text).slice(0, 8000) },
      { role: "user", content: "上一条输出里的 ops 没有通过校验：" +
        errs.slice(0, 5).join("；") +
        "。请保持 reply 的意思不变，只输出修正后的 JSON 对象 {\"reply\":\"...\",\"ops\":[...]}；" +
        "确实无法用现有操作实现的条目从 ops 里去掉，并在 reply 里改列为需要手动处理。" }
    ]);
    var res2 = await FigAI.chat(repairMsgs, { json: true });
    var second;
    try {
      second = parseAssist(res2.text);
    } catch (e2) {
      second = { reply: first.reply, ops: null, parsedOk: false };
    }
    var ops2 = normalizeDashAliases((second && second.ops) || [], doc);
    if (second && second.parsedOk && ops2.length) {
      var errs2 = opsErrors(ops2);
      if (!errs2.length) {
        return { reply: second.reply || first.reply, ops: ops2, mode: "model", repaired: true };
      }
    }
    // 两次都不通过 → 丢弃 ops，保留第一次 reply
    return {
      reply: first.reply,
      ops: [],
      ops_error: errs.concat(second && second.ops ? opsErrors(second.ops) : []).join("；") ||
        "修改方案没有通过检查",
      mode: "model"
    };
  };

  /**
   * FigAI.buildReviewMessages({doc, imageDataUrl, journalPreset, checkResult}) -> messages
   */
  FigAI.buildReviewMessages = function (opts) {
    opts = opts || {};
    requireDoc(opts.doc, "buildReviewMessages");
    var doc = opts.doc;
    var preset = opts.journalPreset || null;
    var anchors = doc.anchors || [];
    var parts = [
      "你是一个科研投稿图表审阅助手。请审阅给定的图形文档" +
        (opts.imageDataUrl
          ? "（请求中包含当前渲染截图；仍不得据此保证真实视觉质量或审美/投稿验收）"
          : "（未提供渲染截图，只能依据结构化 FigureDocument、几何信息和规则告警；不得声称看过像素或完成视觉审美验收）") +
        "，从期刊规范与可读性角度找出问题。",
      "severity 取值：high=影响投稿或正确性，必须修；medium=明显影响可读性/规范性；low=建议优化。",
      "target 必须是元素 id 或锚点 id（文档级问题可用 doc.id）。",
      "op 是一个可选的 EditOp（格式见下），给出能直接修复该问题的操作；给不出就填 null。"
    ];
    if (preset) {
      parts.push(
        "期刊预设：" + (preset.name || preset.id || "") +
        "；栏宽 " + (preset.width_mm != null ? preset.width_mm + "mm" : "未限定") +
        "；最大高度 " + (preset.height_mm != null ? preset.height_mm + "mm" : "未限定") +
        "；正文字号 " + (preset.base_font_pt != null ? preset.base_font_pt + "pt" : "-") +
        "；最小字号 " + (preset.min_font_pt != null ? preset.min_font_pt + "pt" : "-") +
        "；最低 dpi " + (preset.dpi_min != null ? preset.dpi_min : "-") + "。"
      );
    }
    if (opts.checkResult && Array.isArray(opts.checkResult.warnings) && opts.checkResult.warnings.length) {
      parts.push("规则引擎已发现的告警：");
      opts.checkResult.warnings.forEach(function (w) {
        parts.push("- [" + (w.code || "?") + "] " + oneLine(w.message || "") +
          (w.element_id ? "（元素 " + w.element_id + "）" : ""));
      });
    }
    parts.push("EditOp 关键字段说明：", opHelpLines(doc, []));
    parts.push("当前文档元素清单：", renderElementTable(doc));
    var reviewChartCtx = renderChartContext(doc, []);
    if (reviewChartCtx) {
      parts.push("文档图表结构摘要（不含原始数据行）：", reviewChartCtx);
    }
    parts.push("锚点清单：", renderAnchorTable(anchors));
    parts.push(
      "输出要求：只输出一个 JSON 数组：[{\"severity\":\"high|medium|low\",\"target\":\"<element_id|anchor_id>\"," +
      "\"issue\":\"...\",\"suggestion\":\"...\",\"op\":<EditOp|null>}]" +
      "。没有问题输出 []。不要输出 markdown 代码块标记，不要输出 JSON 之外的任何文字。"
    );
    return [
      { role: "system", content: parts.join("\n") },
      { role: "user", content: "请审阅当前文档并列出问题。" }
    ];
  };

  // ------------------------------------------------------------------
  // AIError
  // ------------------------------------------------------------------

  /**
   * FigAI.AIError — carries .status (HTTP status, 0 for transport errors)
   * and .body (response body / detail, truncated to 500 chars).
   */
  function AIError(message, status, body) {
    var e = new Error(message);
    e.name = "AIError";
    e.status = typeof status === "number" ? status : 0;
    e.body = body == null ? "" : String(body).slice(0, 500);
    return e;
  }
  AIError.prototype = Object.create(Error.prototype);
  AIError.prototype.constructor = AIError;
  FigAI.AIError = AIError;

  // ------------------------------------------------------------------
  // chat()
  // ------------------------------------------------------------------

  function endpointUrl() {
    if (STATE.proxyUrl) return STATE.proxyUrl;
    return trimSlash(STATE.baseUrl) + "/chat/completions";
  }

  /**
   * FigAI.chat(messages, {json=true, model, timeoutMs=60000, imageDataUrl})
   *   -> Promise<{text, usage, raw}>
   * POST `${baseUrl}/chat/completions`, Bearer auth, body {model, messages, stream:false}.
   * imageDataUrl is attached to the last user message as an image_url part.
   * Non-2xx responses throw AIError with .status and .body (first 500 chars).
   */
  FigAI.chat = async function (messages, opts) {
    opts = opts || {};
    if (!Array.isArray(messages) || !messages.length) {
      throw new AIError("chat 的 messages 必须为非空数组", 0, "bad messages");
    }
    if (!STATE.apiKey) {
      throw new AIError("未配置 API Key，无法调用 AI 服务", 0, "no api key");
    }
    if (typeof fetch !== "function") {
      throw new AIError("当前运行环境不支持 fetch，无法调用 AI 服务", 0, "no fetch");
    }
    var timeoutMs = typeof opts.timeoutMs === "number" && opts.timeoutMs > 0 ? opts.timeoutMs : 60000;
    var model = opts.model || (opts.imageDataUrl ? STATE.visionModel : STATE.model);
    var msgs = [];
    for (var i = 0; i < messages.length; i++) {
      var m = messages[i];
      if (!m || (m.role !== "system" && m.role !== "user" && m.role !== "assistant")) {
        throw new AIError("messages 中存在非法消息（role 必须为 system/user/assistant）", 0, "bad role");
      }
      msgs.push({ role: m.role, content: m.content });
    }
    if (opts.imageDataUrl) {
      var idx = -1;
      for (var j = msgs.length - 1; j >= 0; j--) {
        if (msgs[j].role === "user") { idx = j; break; }
      }
      if (idx < 0) throw new AIError("附带图片时 messages 中必须至少有一条 user 消息", 0, "no user message");
      var last = msgs[idx];
      var contentArr = typeof last.content === "string"
        ? [{ type: "text", text: last.content }]
        : (Array.isArray(last.content) ? last.content.slice() : []);
      contentArr.push({ type: "image_url", image_url: { url: String(opts.imageDataUrl) } });
      msgs[idx] = { role: "user", content: contentArr };
    }
    var body = { model: model, messages: msgs, stream: false };
    if (opts.json !== false) body.response_format = { type: "json_object" };

    var ctrl = typeof AbortController === "function" ? new AbortController() : null;
    var timer = null;
    if (ctrl) timer = setTimeout(function () { ctrl.abort(); }, timeoutMs);
    var externalSignal = opts.signal;
    var abortFromCaller = function () { if (ctrl) ctrl.abort(); };
    if (externalSignal && externalSignal.aborted) abortFromCaller();
    else if (externalSignal && externalSignal.addEventListener) {
      externalSignal.addEventListener("abort", abortFromCaller, { once: true });
    }

    var res;
    try {
      res = await fetch(endpointUrl(), {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Authorization": "Bearer " + STATE.apiKey
        },
        body: JSON.stringify(body),
        signal: ctrl ? ctrl.signal : undefined
      });
    } catch (err) {
      if (timer) clearTimeout(timer);
      if (externalSignal && externalSignal.removeEventListener) {
        externalSignal.removeEventListener("abort", abortFromCaller);
      }
      if (err && (err.name === "AbortError" || /abort/i.test(String(err.message || "")))) {
        if (externalSignal && externalSignal.aborted) {
          throw new AIError("请求已取消", 0, "cancelled");
        }
        throw new AIError("请求超时（" + timeoutMs + "ms），请检查网络或增大 timeoutMs", 0, "timeout");
      }
      throw new AIError("网络请求失败：" + (err && err.message ? err.message : String(err)), 0,
        err && err.message ? String(err.message) : "network error");
    }
    if (timer) clearTimeout(timer);
    if (externalSignal && externalSignal.removeEventListener) {
      externalSignal.removeEventListener("abort", abortFromCaller);
    }

    if (!res.ok) {
      var text = "";
      try { text = await res.text(); } catch (e2) { text = ""; }
      throw new AIError("AI 服务返回错误（HTTP " + res.status + "）", res.status, text);
    }
    var data;
    try {
      data = await res.json();
    } catch (e3) {
      throw new AIError("AI 服务响应不是有效 JSON（HTTP " + res.status + "）", res.status, "invalid json");
    }
    var out = data && data.choices && data.choices[0] && data.choices[0].message &&
      typeof data.choices[0].message.content === "string"
      ? data.choices[0].message.content
      : null;
    if (out === null) {
      throw new AIError("AI 响应格式异常：缺少 choices[0].message.content", res.status,
        JSON.stringify(data).slice(0, 500));
    }
    return { text: out, usage: data.usage || null, raw: data };
  };

  // ------------------------------------------------------------------
  // JSON extraction from model output
  // ------------------------------------------------------------------

  function extractJSON(text) {
    if (typeof text !== "string" || !text.trim()) throw new Error("AI 返回内容为空");
    var s = text.trim()
      .replace(/^```(?:json)?\s*/i, "")
      .replace(/```\s*$/, "")
      .trim();
    var parseError;
    try { return JSON.parse(s); } catch (e) { parseError = e; }
    var o = s.indexOf("{");
    var p = s.lastIndexOf("}");
    var a = s.indexOf("[");
    var b = s.lastIndexOf("]");
    var cand = null;
    if (a >= 0 && b > a && (o < 0 || a < o)) cand = s.slice(a, b + 1);
    else if (o >= 0 && p > o) cand = s.slice(o, p + 1);
    if (cand) {
      try { return JSON.parse(cand); } catch (e2) { parseError = e2; }
    }
    var repairInput = cand || (o >= 0 ? s.slice(o) : a >= 0 ? s.slice(a) : s);
    var repairedCandidate = repairJSONCandidate(repairInput);
    try {
      return JSON.parse(repairedCandidate);
    } catch (e3) {
      parseError = e3;
    }
    var deletionResult = parseAfterDeletingCloser(repairInput, parseError, 60);
    if (deletionResult.found) return deletionResult.value;
    deletionResult = parseAfterDeletingCloser(
      repairedCandidate, parseError, 60 - deletionResult.attempts);
    if (deletionResult.found) return deletionResult.value;
    throw new Error("AI 返回内容不是有效 JSON" +
      (parseError && parseError.message ? "：" + parseError.message : ""));
  }

  function parseAfterDeletingCloser(text, error, limit) {
    var positions = [];
    var inString = false, escaped = false;
    for (var i = 0; i < text.length; i++) {
      var ch = text.charAt(i);
      if (inString) {
        if (escaped) escaped = false;
        else if (ch === "\\") escaped = true;
        else if (ch === "\"") inString = false;
      } else if (ch === "\"") inString = true;
      else if (ch === "}" || ch === "]") positions.push(i);
    }
    var match = /position\s+(\d+)/i.exec(error && error.message || "");
    var errorPosition = match ? Number(match[1]) : text.length;
    positions.sort(function (a, b) {
      var aBefore = a <= errorPosition, bBefore = b <= errorPosition;
      if (aBefore !== bBefore) return aBefore ? -1 : 1;
      return aBefore ? b - a : a - b;
    });
    var attempts = 0;
    for (var n = 0; n < Math.min(limit, positions.length); n++) {
      var candidate = text.slice(0, positions[n]) + text.slice(positions[n] + 1);
      attempts++;
      try { return { found: true, value: JSON.parse(candidate) }; } catch (e) {}
      try { return { found: true, value: JSON.parse(repairJSONCandidate(candidate)) }; } catch (e2) {}
    }
    return { found: false, attempts: attempts };
  }

  function repairJSONCandidate(text) {
    var out = "";
    var stack = [];
    var inString = false;
    var escaped = false;
    function appendCloser(ch) {
      var end = out.length - 1;
      while (end >= 0 && /\s/.test(out.charAt(end))) end--;
      if (end >= 0 && out.charAt(end) === ",") {
        out = out.slice(0, end) + out.slice(end + 1);
      }
      out += ch;
    }
    for (var i = 0; i < text.length; i++) {
      var ch = text.charAt(i);
      if (inString) {
        out += ch;
        if (escaped) escaped = false;
        else if (ch === "\\") escaped = true;
        else if (ch === "\"") inString = false;
        continue;
      }
      if (ch === "\"") {
        inString = true;
        out += ch;
      } else if (ch === "，") {
        out += ",";
      } else if (ch === "：") {
        out += ":";
      } else if (ch === "{" || ch === "[") {
        stack.push(ch);
        out += ch;
      } else if (ch === "}" || ch === "]") {
        var expected = ch === "}" ? "{" : "[";
        if (stack[stack.length - 1] === expected) {
          stack.pop();
          appendCloser(ch);
        }
      } else {
        out += ch;
      }
    }
    while (stack.length) {
      appendCloser(stack.pop() === "{" ? "}" : "]");
    }
    return out;
  }

  function looksLikeJSONAttempt(text) {
    if (typeof text !== "string") return false;
    var s = text.trim().replace(/^```(?:json)?\s*/i, "").replace(/```\s*$/, "").trim();
    return s.charAt(0) === "{" || /"ops"\s*:/.test(s);
  }

  function normalizeDashAliases(ops, doc) {
    if (!Array.isArray(ops)) return ops;
    var pattern = { dashed: "4 2", "--": "4 2", "- -": "4 2", 虚线: "4 2",
      dotted: "1 2", ":": "1 2", "..": "1 2", "...": "1 2", 点线: "1 2",
      dashdot: "4 2 1 2", "dash-dot": "4 2 1 2", "-.": "4 2 1 2",
      "-.-": "4 2 1 2", 点划线: "4 2 1 2" };
    var cycle = { dashed: "dash", "--": "dash", "- -": "dash", 虚线: "dash",
      dotted: "dot", ":": "dot", "..": "dot", "...": "dot", 点线: "dot",
      "dash-dot": "dashdot", "-.": "dashdot", "-.-": "dashdot", 点划线: "dashdot",
      "4 2": "dash", "1 2": "dot", "4 2 1 2": "dashdot" };
    function normalize(value, aliases, solid) {
      if (typeof value !== "string") return value;
      var key = value.trim().toLowerCase();
      if (key === "solid") return solid;
      return Object.prototype.hasOwnProperty.call(aliases, key) ? aliases[key] : value;
    }
    function cloneStyle(style) {
      if (!isObj(style) || !Object.prototype.hasOwnProperty.call(style, "dash")) return style;
      var copy = Object.assign({}, style);
      copy.dash = normalize(copy.dash, pattern, null);
      return copy;
    }
    var normalized = [];
    ops.forEach(function (op) {
      if (!isObj(op)) { normalized.push(op); return; }
      var copy = Object.assign({}, op);
      if (isObj(op.style)) copy.style = cloneStyle(op.style);
      if (isObj(op.properties) && isObj(op.properties.presentation)) {
        copy.properties = Object.assign({}, op.properties);
        var pres = Object.assign({}, op.properties.presentation);
        if (isObj(pres.series)) {
          pres.series = Object.assign({}, pres.series);
          Object.keys(pres.series).forEach(function (key) {
            pres.series[key] = cloneStyle(pres.series[key]);
          });
        }
        if (isObj(pres.plot) && Array.isArray(pres.plot.dashCycle)) {
          pres.plot = Object.assign({}, pres.plot);
          pres.plot.dashCycle = pres.plot.dashCycle.map(function (value) {
            return normalize(value, cycle, "solid");
          });
        }
        copy.properties.presentation = pres;
      }
      var colors = copy.properties && copy.properties.presentation &&
        copy.properties.presentation.plot && copy.properties.presentation.plot.seriesColors;
      if (Array.isArray(colors) && global.FigData &&
          typeof global.FigData.seriesIdentity === "function" && doc &&
          Array.isArray(doc.elements) && Array.isArray(copy.targets)) {
        var targets = copy.targets.map(function (id) {
          return doc.elements.find(function (el) {
            return el && el.id === id && el.type === "chart" && isObj(el.chart);
          });
        }).filter(Boolean);
        if (targets.length && targets.length === copy.targets.length) {
          targets.forEach(function (chartElement) {
            var identities;
            try { identities = global.FigData.seriesIdentity(chartElement.chart); } catch (e) { identities = []; }
            if (!Array.isArray(identities)) identities = [];
            var props = Object.assign({}, copy.properties);
            var nextPres = Object.assign({}, copy.properties.presentation);
            var plot = Object.assign({}, nextPres.plot);
            delete plot.seriesColors;
            nextPres.plot = plot;
            nextPres.series = Object.assign({}, nextPres.series || {});
            (identities || []).slice(0, Math.min(identities.length, colors.length))
              .forEach(function (identity, index) {
              if (!identity || typeof identity.key !== "string") return;
              nextPres.series[identity.key] = Object.assign(
                {}, nextPres.series[identity.key] || {}, { stroke: colors[index] });
            });
            props.presentation = nextPres;
            normalized.push(Object.assign({}, copy, { targets: [chartElement.id], properties: props }));
          });
          return;
        }
      }
      normalized.push(copy);
    });
    return normalized;
  }

  function firstArrayValue(obj) {
    var keys = Object.keys(obj);
    for (var i = 0; i < keys.length; i++) {
      if (Array.isArray(obj[keys[i]])) return obj[keys[i]];
    }
    return null;
  }

  function opsProblem(arr) {
    if (!Array.isArray(arr)) return "缺少 ops 数组";
    for (var i = 0; i < arr.length; i++) {
      if (!isObj(arr[i])) return "ops[" + i + "] 不是对象";
      if (typeof arr[i].op !== "string" || !arr[i].op) return "ops[" + i + "] 缺少字符串字段 op";
    }
    return null;
  }

  function parseOpsOutput(text) {
    var parsed;
    try { parsed = extractJSON(text); } catch (e) { return { problem: e.message }; }
    var ops = null, explanation = "";
    if (Array.isArray(parsed)) {
      ops = parsed;
    } else if (isObj(parsed)) {
      ops = Array.isArray(parsed.ops) ? parsed.ops : firstArrayValue(parsed);
      explanation = typeof parsed.explanation === "string" ? parsed.explanation : "";
    }
    var problem = opsProblem(ops);
    return problem ? { problem: problem } : { ops: ops, explanation: explanation };
  }

  function validReviewArray(arr) {
    if (!Array.isArray(arr)) return null;
    for (var i = 0; i < arr.length; i++) {
      if (!isObj(arr[i])) return null;
    }
    return arr;
  }

  function parseReviewOutput(text) {
    var parsed;
    try { parsed = extractJSON(text); } catch (e) { return { problem: e.message }; }
    var items = null;
    if (Array.isArray(parsed)) items = parsed;
    else if (isObj(parsed)) items = firstArrayValue(parsed);
    items = validReviewArray(items);
    return items ? { items: items } : { problem: "AI 返回的审阅意见不是合法的 JSON 数组" };
  }

  // ------------------------------------------------------------------
  // requestOps / requestReview / explainError
  // ------------------------------------------------------------------

  /**
   * FigAI.requestOps({doc, instruction, anchors, selection})
   *   -> Promise<{ops, explanation, mode:"model"|"fallback"}>
   * Falls back to fallbackOps when: no key, network failure, non-2xx,
   * or unparsable/invalid model output. Never throws for those cases.
   */
  FigAI.requestOps = async function (opts) {
    opts = opts || {};
    requireDoc(opts.doc, "requestOps");
    requireInstruction(opts.instruction, "requestOps");
    var fallback = function (reason, stage) {
      var r = FigAI.fallbackOps(opts);
      var out = { ops: r.ops, explanation: r.explanation, mode: "fallback" };
      if (reason) { out.fallback_reason = reason; out.fallback_stage = stage; }
      return out;
    };
    if (!FigAI.enabled()) return fallback();
    var messages, res;
    try {
      messages = FigAI.buildEditMessages({
        doc: opts.doc,
        instruction: opts.instruction,
        anchors: opts.anchors,
        selection: opts.selection,
        historyTail: opts.historyTail
      });
      res = await FigAI.chat(messages, { json: true });
    } catch (err) {
      return fallback(err && err.message ? err.message : String(err), "request");
    }
    var first = parseOpsOutput(res.text);
    if (!first.problem) first.problem = textStyleTargetProblem(opts.doc, first.ops);
    if (!first.problem) return {
      ops: normalizeDashAliases(first.ops, opts.doc), explanation: first.explanation, mode: "model"
    };
    try {
      var repairMessages = messages.concat([
        { role: "assistant", content: String(res.text).slice(0, 8000) },
        { role: "user", content: "上一条输出未通过 EditOp 校验：" + first.problem +
          "。请只输出修正后的 JSON 对象 {\"ops\":[...],\"explanation\":\"...\"}，每个 op 必须包含字符串字段 op，不要输出其他文字。" }
      ]);
      var repairRes = await FigAI.chat(repairMessages, { json: true });
      var second = parseOpsOutput(repairRes.text);
      if (!second.problem) second.problem = textStyleTargetProblem(opts.doc, second.ops);
      if (!second.problem) {
        return { ops: normalizeDashAliases(second.ops, opts.doc), explanation: second.explanation, mode: "model",
          repaired: true, first_problem: first.problem };
      }
      return fallback("模型输出未通过操作格式校验（" + first.problem + "；自我修正一次后仍不合法：" + second.problem + "）", "validate");
    } catch (err2) {
      return fallback("模型输出未通过操作格式校验（" + first.problem + "）；修正请求失败：" +
        (err2 && err2.message ? err2.message : String(err2)), "validate");
    }
  };

  /**
   * FigAI.requestReview({doc, imageDataUrl, journalPreset})
   *   -> Promise<{items, mode:"model"|"fallback", fallback_reason?, fallback_stage?}>
   * 与 requestOps 同一回退契约：请求失败/输出不可解析时回退离线审阅，
   * 但保留原因与阶段（request|validate），且对不可解析输出做一次自我修正。
   */
  FigAI.requestReview = async function (opts) {
    opts = opts || {};
    requireDoc(opts.doc, "requestReview");
    var fallback = function (reason, stage) {
      var r = FigAI.fallbackReview(opts);
      var out = { items: r.items, explanation: r.explanation, mode: "fallback" };
      if (reason) { out.fallback_reason = reason; out.fallback_stage = stage; }
      return out;
    };
    if (!FigAI.enabled()) return fallback();
    var timeoutMs = typeof FigAI.REVIEW_TIMEOUT_MS === "number" &&
      FigAI.REVIEW_TIMEOUT_MS > 0 ? FigAI.REVIEW_TIMEOUT_MS : 180000;
    try {
      var checkResult = opts.checkResult || null;
      if (!checkResult && global.FigPresets && typeof global.FigPresets.check === "function") {
        try { checkResult = global.FigPresets.check(opts.doc); } catch (e) { checkResult = null; }
      }
      var messages = FigAI.buildReviewMessages({
        doc: opts.doc,
        imageDataUrl: opts.imageDataUrl,
        journalPreset: opts.journalPreset,
        checkResult: checkResult
      });
      var chatOpts = {
        json: true,
        model: opts.imageDataUrl ? STATE.visionModel : undefined,
        imageDataUrl: opts.imageDataUrl,
        timeoutMs: timeoutMs
      };
      var res = await FigAI.chat(messages, chatOpts);
      var first = parseReviewOutput(res.text);
      if (!first.problem) {
        return { items: first.items, explanation: "", mode: "model" };
      }
      try {
        var repairMessages = messages.concat([
          { role: "assistant", content: String(res.text).slice(0, 8000) },
          { role: "user", content: "上一条输出未通过审阅格式校验：" + first.problem +
            "。请只输出修正后的 JSON 数组 [{\"severity\":\"high|medium|low\",\"target\":\"<id>\"," +
            "\"issue\":\"...\",\"suggestion\":\"...\",\"op\":<EditOp|null>}]，不要输出其他文字。" }
        ]);
        var repairRes = await FigAI.chat(repairMessages, chatOpts);
        var second = parseReviewOutput(repairRes.text);
        if (!second.problem) {
          return { items: second.items, explanation: "", mode: "model",
            repaired: true, first_problem: first.problem };
        }
        return fallback("模型输出未通过审阅格式校验（" + first.problem +
          "；自我修正一次后仍不合法：" + second.problem + "）", "validate");
      } catch (err2) {
        return fallback("模型输出未通过审阅格式校验（" + first.problem +
          "）；修正请求失败：" + (err2 && err2.message ? err2.message : String(err2)),
          "validate");
      }
    } catch (err) {
      return fallback(err && err.message ? err.message : String(err), "request");
    }
  };

  /**
   * FigAI.explainError(err) -> string  人类可读中文错误说明。
   */
  function peakReferenceLibrary(opts) {
    return opts.references || (global.FigPresets &&
      typeof global.FigPresets.peakReferences === "function"
      ? global.FigPresets.peakReferences() : null);
  }

  FigAI.buildPeakProposalMessages = function (opts) {
    opts = opts || {};
    if (opts.technique !== "xps" && opts.technique !== "raman") {
      throw new Error("peak proposal 仅支持 XPS/Raman");
    }
    var refs = peakReferenceLibrary(opts);
    if (!refs || !Array.isArray(refs.templates) || !refs.sources) {
      throw new Error("分峰参考库尚未加载");
    }
    var templates = refs.templates.filter(function (item) {
      return item.technique === opts.technique &&
        (!opts.templateId || item.id === opts.templateId);
    });
    if (!opts.templateId && opts.region) {
      var regionKey = String(opts.region).replace(/\s/g, "").toLowerCase();
      var regionTemplates = templates.filter(function (item) {
        var templateRegion = String(item.region || "").replace(/\s/g, "").toLowerCase();
        return templateRegion.indexOf(regionKey) >= 0 || regionKey.indexOf(templateRegion) >= 0;
      });
      if (regionTemplates.length) templates = regionTemplates;
    }
    var sourceIds = {};
    templates.forEach(function (item) {
      (item.sources || []).forEach(function (id) { sourceIds[id] = true; });
      (item.components || []).forEach(function (component) {
        (component.sources || item.sources || []).forEach(function (id) {
          sourceIds[id] = true;
        });
      });
      (item.relations || []).forEach(function (relation) {
        (relation.sources || []).forEach(function (id) { sourceIds[id] = true; });
      });
    });
    var sources = {};
    Object.keys(sourceIds).forEach(function (id) {
      if (refs.sources[id]) sources[id] = refs.sources[id];
    });
    var hasDoublet = templates.some(function (item) { return !!item.doublet; });
    var guidanceOnly = templates.some(function (item) { return item.guidance_only === true; });
    var needsChargeReference = opts.technique === "xps" &&
      /C\s*1s/i.test(String(opts.region || "")) &&
      !(opts.data_summary && opts.data_summary.charge_corrected);
    var referencePayload = { templates: templates, sources: sources };
    if (hasDoublet) referencePayload.doublet_rules = refs.doublet_rules || {};
    return [
      { role: "system", content: "你是 XPS/Raman 分峰建议助手。不能浏览或调用外部资料，只能使用用户给出的数据摘要和参考模板。只能引用给定 source id，不得新增来源。仅输出 JSON：{background,window,charge_reference?,components:[{label,center,center_bounds,fwhm,fwhm_bounds,shape,eta?,constraints?,source_ids:[...],reason}],cautions:[...]}。中心必须在 window 内，最多 12 个组分。无引用支持时 source_ids=[\"model_inference\"]。" +
        (guidanceOnly ? " 所选模板 guidance_only=true；elements 与 notes 仅供判断，不得自动展开为拟合组分。每个组分必须使用 source_ids=[\"model_inference\"]，除非该组分明确由所选模板 sources 中的来源直接支持，此时只能引用这些来源。" : "") +
        (needsChargeReference ? " 当前 C 1s 尚未荷电校正：不要把未校正的主峰强行放到参考模板中心；依据数据给出原始坐标下的组分，并必须返回 charge_reference:{component,measured_eV,target_eV}，让用户确认后再平移。" : "") },
      { role: "user", content: JSON.stringify({
        technique: opts.technique, region: opts.region || "",
        material_description: opts.material_description || "",
        data_summary: opts.data_summary || {}, acquisition: opts.acquisition || {},
        references: referencePayload
      }) }
    ];
  };

  FigAI.validatePeakProposal = function (value, opts) {
    opts = opts || {};
    var p = typeof value === "string" ? JSON.parse(value) : value;
    if (!p || typeof p !== "object" || Array.isArray(p)) throw new Error("AI 建议必须是 JSON 对象");
    var allowed = ["background", "window", "charge_reference", "components", "cautions"];
    Object.keys(p).forEach(function (key) {
      if (allowed.indexOf(key) < 0) throw new Error("AI 建议含未知字段：" + key);
    });
    var win = p.window || (opts.data_summary && opts.data_summary.window);
    if (!Array.isArray(win) || win.length !== 2 ||
        !win.every(function (n) { return typeof n === "number" && isFinite(n); }) ||
        win[0] >= win[1]) throw new Error("AI 建议 window 无效");
    var requestedWindow = opts.data_summary && opts.data_summary.window;
    if (Array.isArray(requestedWindow) &&
        (win[0] < requestedWindow[0] || win[1] > requestedWindow[1])) {
      throw new Error("AI 建议 window 超出数据范围");
    }
    if (["shirley", "linear", "none"].indexOf(p.background) < 0) {
      throw new Error("AI 建议 background 无效");
    }
    if (!Array.isArray(p.components) || p.components.length > 12) {
      throw new Error("AI 建议组分数量不得超过 12");
    }
    var chargeReference = p.charge_reference || null;
    if (chargeReference !== null) {
      if (!chargeReference || typeof chargeReference !== "object" ||
          Object.keys(chargeReference).some(function (key) {
            return ["component", "measured_eV", "target_eV"].indexOf(key) < 0;
          }) ||
          typeof chargeReference.component !== "string" ||
          !chargeReference.component.trim() ||
          !isFinite(Number(chargeReference.measured_eV)) ||
          !isFinite(Number(chargeReference.target_eV))) {
        throw new Error("AI charge_reference 无效");
      }
      chargeReference = { component: chargeReference.component,
        measured_eV: Number(chargeReference.measured_eV),
        target_eV: Number(chargeReference.target_eV) };
    }
    if (opts.technique === "xps" && /C\s*1s/i.test(String(opts.region || "")) &&
        !(opts.data_summary && opts.data_summary.charge_corrected) && !chargeReference) {
      throw new Error("未校正的 C 1s 建议必须包含 charge_reference");
    }
    var refs = peakReferenceLibrary(opts), known = {};
    var allowedSources = Object.keys((refs && refs.sources) || {});
    if (refs && Array.isArray(refs.templates) && (opts.templateId || opts.region)) {
      var sourceTemplates = refs.templates.filter(function (item) {
        if (item.technique !== opts.technique) return false;
        if (opts.templateId) return item.id === opts.templateId;
        var regionKey = String(opts.region).replace(/\s/g, "").toLowerCase();
        var templateRegion = String(item.region || "").replace(/\s/g, "").toLowerCase();
        return templateRegion.indexOf(regionKey) >= 0 || regionKey.indexOf(templateRegion) >= 0;
      });
      if (sourceTemplates.length || opts.templateId) {
        allowedSources = [];
        sourceTemplates.forEach(function (template) {
          (template.sources || []).forEach(function (id) {
            if (allowedSources.indexOf(id) < 0) allowedSources.push(id);
          });
          (template.components || []).forEach(function (component) {
            (component.sources || template.sources || []).forEach(function (id) {
              if (allowedSources.indexOf(id) < 0) allowedSources.push(id);
            });
          });
        });
      }
    }
    allowedSources.forEach(function (id) { known[id] = true; });
    var components = p.components.map(function (c) {
      if (!c || typeof c !== "object" || Array.isArray(c)) throw new Error("AI 组分格式无效");
      var keys = ["label", "center", "center_bounds", "fwhm", "fwhm_bounds",
        "shape", "eta", "constraints", "source_ids", "reason"];
      Object.keys(c).forEach(function (key) {
        if (keys.indexOf(key) < 0) throw new Error("AI 组分含未知字段：" + key);
      });
      if (typeof c.label !== "string" || !c.label.trim()) {
        throw new Error("AI 组分 label 必须是非空字符串");
      }
      if (typeof c.center !== "number" || !isFinite(c.center) ||
          c.center < win[0] || c.center > win[1]) throw new Error("AI 峰中心超出 window");
      if (!Array.isArray(c.center_bounds) || c.center_bounds.length !== 2 ||
          !c.center_bounds.every(function (v) { return typeof v === "number" && isFinite(v); }) ||
          c.center_bounds[0] > c.center || c.center_bounds[1] < c.center ||
          c.center_bounds[0] < win[0] || c.center_bounds[1] > win[1]) {
        throw new Error("AI center_bounds 无效");
      }
      if (typeof c.fwhm !== "number" || !isFinite(c.fwhm) || c.fwhm <= 0 ||
          !Array.isArray(c.fwhm_bounds) || c.fwhm_bounds.length !== 2 ||
          !c.fwhm_bounds.every(function (v) { return typeof v === "number" && isFinite(v); }) ||
          c.fwhm_bounds[0] <= 0 || c.fwhm_bounds[0] > c.fwhm ||
          c.fwhm_bounds[1] < c.fwhm) throw new Error("AI fwhm_bounds 无效");
      if (["gaussian", "lorentzian", "pseudo_voigt", "split_pseudo_voigt", "la"]
          .indexOf(c.shape) < 0) throw new Error("AI shape 无效");
      if (c.eta !== undefined && (typeof c.eta !== "number" || c.eta < 0 || c.eta > 1)) {
        throw new Error("AI eta 必须在 [0,1]");
      }
      if (c.constraints !== undefined && !Array.isArray(c.constraints)) {
        throw new Error("AI constraints 必须是数组");
      }
      var sourceIds = Array.isArray(c.source_ids)
        ? c.source_ids.filter(function (id) { return known[id]; }) : [];
      if (!sourceIds.length) sourceIds = ["model_inference"];
      return Object.assign({}, c, { source_ids: sourceIds });
    });
    return { background: p.background, window: win,
      charge_reference: chargeReference, components: components,
      cautions: Array.isArray(p.cautions) ? p.cautions.map(String) : [] };
  };

  FigAI.templatePeakProposal = function (template, window, options) {
    var components = [], constraints = [];
    options = options || {};
    var confirmed = Array.isArray(options.confirmedElements) ? options.confirmedElements : [];
    var decisions = [], selected = [];
    (template.components || []).forEach(function (item) {
      if (item.optional === true) {
        var condition = item.include_when || {};
        var elementList = Array.isArray(condition.elements_any) ? condition.elements_any : [];
        var matched = confirmed.filter(function (symbol) { return elementList.indexOf(symbol) >= 0; });
        var hasElementRule = elementList.length > 0;
        var eligible = hasElementRule ? matched.length > 0 :
          (/^K\s+2p/i.test(item.label || "")
            ? Array.isArray(options.includeOptional) &&
              options.includeOptional.indexOf(item.label) >= 0 : true);
        var override = options.elementRuleOverrides &&
          Object.prototype.hasOwnProperty.call(options.elementRuleOverrides, item.label)
          ? options.elementRuleOverrides[item.label] : eligible;
        var included = eligible && override !== false;
        if (hasElementRule) {
          decisions.push({ label: item.label, included: included, eligible: eligible,
            matched_elements: matched,
            replaces: Array.isArray(condition.replaces) ? condition.replaces.slice() : [],
            note: condition.note || item.notes || "",
            sources: (Array.isArray(item.sources) ? item.sources : (template.sources || [])).slice() });
        }
        if (!included) return;
      }
      selected.push(item);
    });
    var replaced = decisions.reduce(function (all, decision) {
      if (!decision.included) return all;
      decision.replaces.forEach(function (label) { if (all.indexOf(label) < 0) all.push(label); });
      return all;
    }, []);
    selected = selected.filter(function (item) { return replaced.indexOf(item.label) < 0; });
    selected.forEach(function (item) {
      var center = item.center_eV || item.center_cm1;
      var width = item.fwhm_eV || item.fwhm_cm1;
      if (!Array.isArray(center) || !Array.isArray(width)) return;
      var id = "peak-" + (components.length + 1);
      var shape = item.shape === "asymmetric" ? "la" :
        (item.shape || "pseudo_voigt");
      var first = {
        id: id, label: item.label,
        center: (center[0] + center[1]) / 2, center_bounds: center.slice(),
        fwhm: (width[0] + width[1]) / 2, fwhm_bounds: width.slice(),
        shape: shape,
        eta: 0.5,
        source_ids: (Array.isArray(item.sources) ? item.sources : (template.sources || [])).slice(),
        evidence: item.evidence,
        reason: item.notes || ""
      };
      components.push(first);
      var doublet = item.doublet && typeof item.doublet === "object"
        ? item.doublet : (item.doublet === true ? template.doublet : null);
      if (doublet && typeof doublet.splitting_eV === "number") {
        var partnerId = "peak-" + (components.length + 1);
        var subshellLabels = { p: ["3/2", "1/2"], d: ["5/2", "3/2"], f: ["7/2", "5/2"] }[
          doublet.subshell] || ["3/2", "1/2"];
        var ratio = doublet.area_ratio;
        var areaRatio = Array.isArray(ratio) && ratio.length === 2
          ? Number(ratio[1]) / Number(ratio[0]) : Number(ratio || 1);
        components.push(Object.assign({}, first, {
          id: partnerId, label: item.label + " " + subshellLabels[1],
          center: first.center + doublet.splitting_eV,
          center_bounds: first.center_bounds.map(function (v) {
            return v + doublet.splitting_eV;
          })
        }));
        constraints.push({
          type: "doublet", reference: id, component: partnerId,
          splitting_eV: doublet.splitting_eV,
          area_ratio: areaRatio, shared_fwhm: doublet.shared_fwhm !== false
        });
        first.label = item.label + " " + subshellLabels[0];
      }
    });
    var selectedLabels = selected.map(function (item) { return item.label; });
    var relations = (Array.isArray(template.relations) ? template.relations : []).filter(function (item) {
      return selectedLabels.indexOf(item.target) >= 0 && selectedLabels.indexOf(item.ref) >= 0;
    });
    return { background: template.background || "shirley",
      window: window || template.window_eV || template.window_cm1,
      components: components, constraints: constraints,
      element_decisions: decisions,
      relations: relations.map(function (item) {
        return Object.assign({}, item);
      }), cautions: [],
      mode: "offline", label: "按参考模板初始化（未用 AI）" };
  };

  FigAI.requestPeakProposal = async function (opts) {
    opts = opts || {};
    if (!FigAI.enabled()) {
      var refs = peakReferenceLibrary(opts);
      var template = refs && refs.templates.filter(function (item) {
        return item.id === opts.templateId;
      })[0];
      if (!template) throw new Error("离线初始化需要选择一个参考模板");
      return FigAI.templatePeakProposal(template,
        opts.data_summary && opts.data_summary.window, {
          confirmedElements: opts.confirmedElements,
          elementRuleOverrides: opts.elementRuleOverrides
        });
    }
    var messages = FigAI.buildPeakProposalMessages(opts);
    var chatOpts = { json: true, timeoutMs: 180000, signal: opts.signal };
    var response = await FigAI.chat(messages, chatOpts);
    try {
      return Object.assign(FigAI.validatePeakProposal(response.text, opts),
        { mode: "model", repaired: false });
    } catch (err) {
      var repair = messages.concat([
        { role: "assistant", content: String(response.text || "").slice(0, 12000) },
        { role: "user", content: "只修复 JSON 结构/约束错误，不得添加外部事实。错误：" +
          err.message + "。重新输出完整 JSON。" }
      ]);
      response = await FigAI.chat(repair, chatOpts);
      return Object.assign(FigAI.validatePeakProposal(response.text, opts),
        { mode: "model", repaired: true });
    }
  };

  FigAI.explainError = function (err) {
    if (!err) return "未知错误";
    var status = typeof err.status === "number" ? err.status : null;
    if (err.name === "AIError" || err instanceof AIError || status !== null) {
      if (status === 401) return "API Key 无效或未配置，请在设置中检查密钥。";
      if (status === 403) return "没有访问权限（HTTP 403），请检查 API Key 与账户状态。";
      if (status === 404) return "接口或模型不存在（HTTP 404），请检查 baseUrl 与 model 配置。";
      if (status === 429) return "请求过于频繁或额度不足（HTTP 429），请稍后再试。";
      if (status === 500 || status === 502 || status === 503 || status === 504) {
        return "AI 服务暂时不可用（HTTP " + status + "），请稍后重试。";
      }
      if (status === 0) {
        if (/timeout|超时/.test(String(err.message || "")) || String(err.body || "") === "timeout") {
          return "请求超时，请检查网络或增大 timeoutMs。";
        }
        return "网络请求失败：" + (err.message || "未知网络错误") + "。请检查网络与 baseUrl/proxyUrl 配置。";
      }
      if (status !== null) return "AI 请求失败（HTTP " + status + "）。" + trunc(oneLine(err.message), 80);
    }
    var msg = String(err.message || err);
    if (err.name === "AbortError" || /timeout|timed out|aborted/i.test(msg)) {
      return "请求超时，请检查网络或增大 timeoutMs。";
    }
    if (err instanceof TypeError || /fetch|network|ECONN/i.test(msg)) {
      return "网络请求失败，无法连接 AI 服务。请检查网络与 baseUrl/proxyUrl 配置。";
    }
    return "AI 调用出错：" + trunc(oneLine(msg), 120);
  };

  // ------------------------------------------------------------------
  // Offline fallback — target resolution
  // ------------------------------------------------------------------

  var BUILTIN_PALETTES = [
    ["npg", "NPG (Nature 系)"],
    ["aaas", "AAAS (Science 系)"],
    ["nejm", "NEJM"],
    ["lancet", "Lancet"],
    ["jco", "JCO"],
    ["npg-classic", "NPG 经典四色"],
    ["nature-skills-6", "nature-skills 六色"],
    ["show2know-01", "Show2Know 01"],
    ["show2know-05", "Show2Know 05"],
    ["okabe-ito", "Okabe-Ito 色盲友好"],
    ["colorbrewer-set2", "ColorBrewer Set2"],
    ["colorbrewer-dark2", "ColorBrewer Dark2"],
    ["viridis", "Viridis"],
    ["magma", "Magma"],
    ["blues", "Blues"],
    ["rdbu", "RdBu (发散)"],
    ["grayscale", "灰度（黑白印刷安全）"],
    ["accent-duo", "中性+信号 双色（审阅友好）"]
  ];

  function matchPalette(name) {
    var q = oneLine(name).toLowerCase();
    if (!q) return null;
    var list = null;
    var pal = global.FigPalette;
    if (pal && typeof pal.list === "function") {
      try {
        list = (pal.list() || []).map(function (p) { return { id: p.id, name: p.name || "" }; });
      } catch (e) { list = null; }
    }
    if (!list || !list.length) {
      list = BUILTIN_PALETTES.map(function (p) { return { id: p[0], name: p[1] }; });
    }
    var i, item, idLower, nameLower;
    for (i = 0; i < list.length; i++) {
      if (String(list[i].id).toLowerCase() === q) return list[i].id;
    }
    for (i = 0; i < list.length; i++) {
      if (oneLine(list[i].name).toLowerCase() === q) return list[i].id;
    }
    for (i = 0; i < list.length; i++) {
      nameLower = oneLine(list[i].name).toLowerCase();
      idLower = String(list[i].id).toLowerCase();
      if (nameLower.indexOf(q) >= 0 || (q.length >= 3 && q.indexOf(idLower) >= 0)) return list[i].id;
    }
    return null;
  }

  var COLOR_NAMES = {
    "红": "#FF0000", "红色": "#FF0000", "深红": "#8B0000",
    "蓝": "#0000FF", "蓝色": "#0000FF", "深蓝": "#00008B", "浅蓝": "#ADD8E6",
    "绿": "#008000", "绿色": "#008000", "深绿": "#006400", "浅绿": "#90EE90",
    "黄": "#FFFF00", "黄色": "#FFFF00",
    "黑": "#000000", "黑色": "#000000", "白": "#FFFFFF", "白色": "#FFFFFF",
    "灰": "#808080", "灰色": "#808080", "深灰": "#A9A9A9", "浅灰": "#D3D3D3",
    "橙": "#FFA500", "橙色": "#FFA500", "橘": "#FFA500", "橘色": "#FFA500",
    "紫": "#800080", "紫色": "#800080",
    "青": "#00FFFF", "青色": "#00FFFF",
    "品红": "#FF00FF", "洋红": "#FF00FF",
    "粉": "#FFC0CB", "粉色": "#FFC0CB",
    "棕": "#8B4513", "棕色": "#8B4513", "褐": "#8B4513", "褐色": "#8B4513",
    "金": "#FFD700", "金色": "#FFD700", "银": "#C0C0C0", "银色": "#C0C0C0",
    "red": "#FF0000", "blue": "#0000FF", "green": "#008000", "yellow": "#FFFF00",
    "black": "#000000", "white": "#FFFFFF", "gray": "#808080", "grey": "#808080",
    "orange": "#FFA500", "purple": "#800080", "cyan": "#00FFFF",
    "magenta": "#FF00FF", "pink": "#FFC0CB", "brown": "#8B4513"
  };

  var HEX_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/;

  /** "#FF0000" / "红色" / "红色的" -> hex or null. */
  function matchColor(token) {
    var s = oneLine(token);
    if (!s) return null;
    if (HEX_RE.test(s)) return s.toUpperCase();
    var t = s.toLowerCase().replace(/的$/, "").replace(/色$/, "");
    if (HEX_RE.test(t)) return t.toUpperCase();
    if (COLOR_NAMES[s.toLowerCase()]) return COLOR_NAMES[s.toLowerCase()];
    if (COLOR_NAMES[s]) return COLOR_NAMES[s];
    if (COLOR_NAMES[t.toLowerCase()]) return COLOR_NAMES[t.toLowerCase()];
    if (COLOR_NAMES[t]) return COLOR_NAMES[t];
    return null;
  }

  /**
   * Boundary-aware token match: finds whole tokens (ids, names, labels)
   * inside free-form Chinese/Latin instructions.
   */
  function tokenInText(token, text) {
    if (!token) return false;
    var re = new RegExp("(^|[^A-Za-z0-9_.:-])" + escapeRegExp(token) + "(?=$|[^A-Za-z0-9_.:-])");
    return re.test(text);
  }

  /**
   * Resolve <目标> mentioned in the instruction.
   * Priority: element id > element name > anchor label/id > keyword(全体/所有文本) > selection.
   * Returns {targets: array|null, via: string}.
   */
  function findTargets(doc, instruction, anchors, selection) {
    var text = String(instruction);
    var byId = elementMap(doc);
    var foundIds = [];

    // element ids, longest first so "t12" wins over "t1"
    var ids = Object.keys(byId).sort(function (a, b) { return b.length - a.length; });
    for (var i = 0; i < ids.length; i++) {
      if (tokenInText(ids[i], text) && foundIds.indexOf(ids[i]) < 0) foundIds.push(ids[i]);
    }

    // element names
    if (!foundIds.length) {
      for (var j = 0; j < ids.length; j++) {
        var el = byId[ids[j]];
        if (el && el.name && tokenInText(el.name, text)) foundIds.push(ids[j]);
      }
    }
    if (foundIds.length) return { targets: foundIds, via: "element" };

    // anchors by label or id
    var anchorList = Array.isArray(anchors) ? anchors : ((doc && doc.anchors) || []);
    var matched = [];
    for (var k = 0; k < anchorList.length; k++) {
      var a = anchorList[k];
      if (!a || !a.id) continue;
      if ((a.label && tokenInText(a.label, text)) || tokenInText(a.id, text)) matched.push(a);
    }
    if (matched.length) {
      var tg = [];
      for (var m = 0; m < matched.length; m++) tg.push("@" + matched[m].id);
      return { targets: tg, via: "anchor" };
    }

    // keywords: 全体 / 所有文本 / 所有元素
    if (/所有文本|全部文本|所有文字|全部文字|各文本/.test(text)) {
      return { targets: [{ kind: "type", type: "text" }], via: "keyword" };
    }
    if (/所有元素|全部元素|全体|所有|全部/.test(text)) {
      return { targets: [{ kind: "all" }], via: "keyword" };
    }

    if (Array.isArray(selection) && selection.length) {
      return { targets: selection.slice(), via: "selection" };
    }
    return { targets: null, via: "none" };
  }

  function findAnchorById(doc, anchors, anchorId) {
    var list = Array.isArray(anchors) ? anchors : ((doc && doc.anchors) || []);
    for (var i = 0; i < list.length; i++) {
      if (list[i] && list[i].id === anchorId) return list[i];
    }
    return null;
  }

  /**
   * Expand targets into concrete element ids:
   * "@anchorId" -> the anchor's element_ids, or elements intersecting its bbox;
   * {kind:"all"} / {kind:"type",type} -> matching element ids.
   * Elements whose parent is also in the set are dropped (parent moves carry them).
   */
  function resolveTargetIds(doc, targets, anchors) {
    var byId = elementMap(doc);
    var out = [];
    var push = function (id) {
      if (byId[id] && out.indexOf(id) < 0) out.push(id);
    };
    var list = Array.isArray(targets) ? targets : [];
    for (var i = 0; i < list.length; i++) {
      var tg = list[i];
      if (typeof tg === "string") {
        if (tg.charAt(0) === "@") {
          var a = findAnchorById(doc, anchors, tg.slice(1));
          if (!a) continue;
          if (Array.isArray(a.element_ids) && a.element_ids.length) {
            a.element_ids.forEach(push);
          } else if (a.bbox_mm) {
            for (var id in byId) {
              if (bboxIntersects(elementBbox(byId[id], byId, {}), a.bbox_mm)) push(id);
            }
          }
        } else {
          push(tg);
        }
      } else if (isObj(tg)) {
        if (tg.kind === "all") {
          for (var id2 in byId) push(id2);
        } else if (tg.kind === "type" && tg.type) {
          for (var id3 in byId) {
            if (byId[id3].type === tg.type) push(id3);
          }
        }
      }
    }
    // drop elements whose ancestor is also targeted (parent op moves them already)
    var set = {};
    out.forEach(function (id) { set[id] = true; });
    var kept = out.filter(function (id) {
      var el = byId[id];
      var pid = el && el.parent_id;
      var guard = 0;
      while (pid && set[pid] === undefined && guard++ < 100) {
        var p = byId[pid];
        pid = p && p.parent_id;
      }
      return !(pid && set[pid] === true);
    });
    return kept;
  }

  // ------------------------------------------------------------------
  // Offline fallback — fallbackOps
  // ------------------------------------------------------------------

  function noTargetResult(action) {
    return {
      ops: [],
      explanation: "离线模式识别出「" + action + "」指令，但没有找到目标元素或锚点；请用元素 id、锚点标签（如 a、(a)、标题）指定目标，或先在画布中选中元素。"
    };
  }

  function okResult(ops, what, n) {
    return {
      ops: ops,
      explanation: "离线模式：已识别「" + what + "」指令，对 " + n + " 个目标生成了 " + ops.length + " 条操作。"
    };
  }

  /**
   * FigAI.fallbackOps({doc, instruction, anchors, selection}) -> {ops, explanation}
   * Deterministic Chinese-instruction parser. Covered patterns:
   *   移动/移到 <目标> 到/往 左上|右上|左下|右下|居中   -> move
   *   字号 <n>(pt|磅)                                   -> set_style fontSizePt
   *   加粗 / 斜体 / 左对齐 / 居中 / 右对齐               -> set_style
   *   换成 <palette> 配色                               -> recolor
   *   颜色改为 <颜色名|#hex>                            -> set_color
   *   删除 <目标>                                       -> delete
   *   编组 <目标>                                       -> group
   *   (顶部/底部/垂直/水平)对齐 <目标>                   -> align
   *   <目标> 可为锚点 label、元素 id/name、全体/所有文本
   */
  FigAI.fallbackOps = function (opts) {
    opts = opts || {};
    requireDoc(opts.doc, "fallbackOps");
    requireInstruction(opts.instruction, "fallbackOps");
    var doc = opts.doc;
    var instruction = String(opts.instruction);
    var t = findTargets(doc, instruction, opts.anchors, opts.selection);
    var targets = t.targets;

    // --- 换成 <palette> 配色 -> recolor ---
    var mPal = instruction.match(/(?:换成|换为|使用|采用|应用)\s*(.+?)\s*(?:配色|色板|调色板)/);
    if (mPal) {
      var pid = matchPalette(mPal[1]);
      if (pid) {
        return {
          ops: [{ op: "recolor", palette_id: pid, reason: "离线模式：按指令切换配色为 " + pid }],
          explanation: "离线模式：已把配色切换为「" + pid + "」"
            + (global.FigPalette && global.FigPalette.get && global.FigPalette.get(pid)
              ? "（" + global.FigPalette.get(pid).name + "）" : "") + "。"
        };
      }
      // palette unresolvable: keep trying other patterns
    }

    // --- 移动/移到 <目标> 到/往 <方向> -> move ---
    var mDir = instruction.match(/(左上|右上|左下|右下|居中|中间|中心|正中)/);
    var mVerb = instruction.match(/移动|移到|移至|移往|挪到|挪至|放到|放置到|摆到/);
    if (mVerb && mDir) {
      if (!targets) return noTargetResult("移动到" + mDir[1]);
      var ids = resolveTargetIds(doc, targets, opts.anchors);
      if (!ids.length) {
        return { ops: [], explanation: "离线模式：目标锚点内没有可移动的元素，请确认锚点位置或直接指定元素 id。" };
      }
      var canvas = canvasSize(doc);
      var byId = elementMap(doc);
      var moveOps = [];
      for (var i = 0; i < ids.length; i++) {
        var b = elementBbox(byId[ids[i]], byId, {});
        if (!b) continue;
        var x, y;
        if (mDir[1] === "居中" || mDir[1] === "中间" || mDir[1] === "中心" || mDir[1] === "正中") {
          x = (canvas.w - b.w) / 2;
          y = (canvas.h - b.h) / 2;
        } else {
          x = mDir[1].indexOf("左") >= 0 ? 0 : canvas.w - b.w;
          y = mDir[1].indexOf("上") >= 0 ? 0 : canvas.h - b.h;
        }
        moveOps.push({
          op: "move", targets: [ids[i]],
          x: Math.max(0, round2(x)), y: Math.max(0, round2(y)),
          reason: "离线模式：按指令把元素移动到画布" + mDir[1]
        });
      }
      if (!moveOps.length) {
        return { ops: [], explanation: "离线模式：目标元素缺少 transform，无法计算移动位置。" };
      }
      return okResult(moveOps, "移动到" + mDir[1], ids.length);
    }

    var width = instruction.match(/(?:线宽|描边宽度)\s*(?:改成|改为|设为|设置为|调整为|调为|为|到)?\s*(\d+(?:\.\d+)?)\s*(?:pt|磅)\s*[。！!]?$/i);
    if (width && !/[，；;。\n]|不要|别改|不改|是否|能否|如何|\d\s*(?:pt|磅)/i.test(instruction.slice(0, width.index))) {
      if (!targets) return noTargetResult("修改线宽");
      var strokes = new Set();
      var explicitMembers = new Set();
      if (t.via === "anchor") targets.forEach(function (ref) {
        var anchor = findAnchorById(doc, opts.anchors, ref.slice(1));
        (anchor && anchor.element_ids || []).forEach(function (id) { explicitMembers.add(id); });
      });
      global.FigOps.resolveTargets(doc, targets).forEach(function (id) {
        var el = global.FigDoc.get(doc, id);
        global.FigDoc.strokeElements(doc, el, t.via !== "anchor" || explicitMembers.has(id))
          .forEach(function (node) { strokes.add(node.id); });
      });
      if (strokes.size && isFinite(Number(width[1]))) return okResult([{
        op: "set_style", targets: Array.from(strokes), style: {strokeWidthPt: Number(width[1])}
      }], "线宽设为 " + width[1] + "pt", strokes.size);
    }

    // --- 字号 <n>(pt|磅) -> set_style fontSizePt ---
    var mFont = instruction.match(/(?:字号|字体大小)[^0-9.]{0,4}(\d+(?:\.\d+)?)\s*(?:pt|PT|磅)?/);
    if (mFont) {
      var pt = parseFloat(mFont[1]);
      if (!(pt > 0) || pt > 200) {
        return { ops: [], explanation: "离线模式：字号 " + mFont[1] + " 不在合理范围（0–200pt），未生成操作。" };
      }
      var stTargets = targets || [{ kind: "type", type: "text" }];
      return okResult([{
        op: "set_style", targets: stTargets, style: { fontSizePt: pt },
        reason: "离线模式：按指令设置字号 " + pt + "pt"
      }], "字号 " + pt + "pt", 1);
    }

    // --- 删除 <目标> -> delete ---
    // "去掉加粗/斜体/边框" are style or color phrasings, not deletions.
    var mDel = /删除|删掉|移除|清除/.test(instruction) ||
      (/去掉/.test(instruction) && !/加粗|粗体|斜体|边框|描边|填充/.test(instruction));
    if (mDel) {
      if (!targets) return noTargetResult("删除");
      return okResult([{ op: "delete", targets: targets, reason: "离线模式：按指令删除目标" }], "删除", targets.length);
    }

    // --- 编组 <目标> -> group ---
    if (/编组|打组|成组|合并(?:为|成)?(?:一)?组|组合(?:为|成)?(?:一)?组/.test(instruction)) {
      if (!targets) return noTargetResult("编组");
      return okResult([{ op: "group", targets: targets, reason: "离线模式：按指令编组目标" }], "编组", targets.length);
    }

    // --- (方向)对齐 <目标> -> align（文本目标且为左右居中时转 set_style.textAlign）---
    if (/对齐/.test(instruction)) {
      var am = instruction.match(/(垂直|水平|顶部?|顶端|底[部端]?|上|下|左|右)?\s*对齐/);
      var mode = "center";
      var word = am && am[1] ? am[1] : "";
      if (word === "垂直") mode = "middle";
      else if (word === "水平") mode = "center";
      else if (word === "顶" || word === "顶部" || word === "顶端" || word === "上") mode = "top";
      else if (word === "底" || word === "底部" || word === "底端" || word === "下") mode = "bottom";
      else if (word === "左") mode = "left";
      else if (word === "右") mode = "right";
      var alTargets = targets;
      var alIds = alTargets ? resolveTargetIds(doc, alTargets, opts.anchors) : [];
      var byId2 = elementMap(doc);
      var allText = alIds.length > 0 && alIds.every(function (id) { return byId2[id] && byId2[id].type === "text"; });
      var selectorText = alTargets && alTargets.length === 1 && isObj(alTargets[0]) &&
        alTargets[0].kind === "type" && alTargets[0].type === "text";
      var wantTextAlign = (mode === "left" || mode === "right" || mode === "center") &&
        (allText || (selectorText && !alIds.length) || !alTargets);
      if (wantTextAlign) {
        if (!alTargets) alTargets = [{ kind: "type", type: "text" }];
        return okResult([{
          op: "set_style", targets: alTargets, style: { textAlign: mode },
          reason: "离线模式：按指令设置文本" + (mode === "left" ? "左" : mode === "right" ? "右" : "居中") + "对齐"
        }], "文字" + word + "对齐", alIds.length || 1);
      }
      if (!alTargets) alTargets = [{ kind: "type", type: "text" }];
      return okResult([{
        op: "align", targets: alTargets, mode: mode,
        reason: "离线模式：按指令对齐目标（" + mode + "）"
      }], (word || "默认") + "对齐", alIds.length || alTargets.length);
    }

    // --- 加粗 / 斜体 / 左对齐 / 居中 / 右对齐 -> set_style ---
    var stylePatch = null;
    var bits = [];
    if (/(取消|去掉|解除|不要)\s*.{0,6}?(加粗|粗体)/.test(instruction)) {
      stylePatch = stylePatch || {};
      stylePatch.fontWeight = "normal";
      bits.push("取消加粗");
    } else if (/加粗|粗体|bold/i.test(instruction)) {
      stylePatch = stylePatch || {};
      stylePatch.fontWeight = "bold";
      bits.push("加粗");
    }
    if (/(取消|去掉|解除|不要)\s*.{0,6}?(斜体|倾斜)/.test(instruction) || /正体/.test(instruction)) {
      stylePatch = stylePatch || {};
      stylePatch.fontStyle = "normal";
      bits.push("取消斜体");
    } else if (/斜体|italic/i.test(instruction)) {
      stylePatch = stylePatch || {};
      stylePatch.fontStyle = "italic";
      bits.push("斜体");
    }
    if (/左对齐|靠左|居左/.test(instruction)) {
      stylePatch = stylePatch || {};
      stylePatch.textAlign = "left";
      bits.push("左对齐");
    } else if (/右对齐|靠右|居右/.test(instruction)) {
      stylePatch = stylePatch || {};
      stylePatch.textAlign = "right";
      bits.push("右对齐");
    } else if (/居中|中间/.test(instruction)) {
      stylePatch = stylePatch || {};
      stylePatch.textAlign = "center";
      bits.push("文字居中");
    }
    if (stylePatch) {
      var sTargets = targets || [{ kind: "type", type: "text" }];
      return okResult([{
        op: "set_style", targets: sTargets, style: stylePatch,
        reason: "离线模式：按指令设置样式（" + bits.join("、") + "）"
      }], bits.join("、"), 1);
    }

    // --- 颜色改为 <颜色名|#hex> -> set_color ---
    if (/颜色|填充|边框|描边|改成|换(?:为|成)|变为|设为|涂成|染成/.test(instruction)) {
      var isStroke = /边框|描边|轮廓/.test(instruction);
      var mColor = instruction.match(
        /(?:颜色|填充|边框|描边|轮廓)?\s*(?:改为|换成|换为|变为|设为|设置成|改成|调成|涂成|染成|用|为)\s*([^\s,，。;；]+)/
      );
      var color = mColor ? matchColor(mColor[1]) : null;
      if (color) {
        var cTargets = targets || (Array.isArray(opts.selection) && opts.selection.length
          ? opts.selection.slice() : [{ kind: "all" }]);
        var cOp = { op: "set_color", targets: cTargets, reason: "离线模式：按指令修改颜色为 " + color };
        if (isStroke) cOp.stroke = color; else cOp.color = color;
        return okResult([cOp], "颜色改为 " + color, 1);
      }
    }

    return {
      ops: [],
      explanation: "离线模式无法理解该指令，请补充关键词。支持：把<目标>移动/移到 左上|右上|左下|右下|居中、字号 <n>(pt)、加粗、斜体、左对齐/居中/右对齐、顶部/底部/垂直/水平对齐、换成<配色名或id>配色、颜色改为<颜色名|#hex>、删除<目标>、编组<目标>；目标可用锚点标签（如 a、(a)、标题）、元素 id 或「全体/所有文本」。"
    };
  };

  // ------------------------------------------------------------------
  // Offline fallback — fallbackReview
  // ------------------------------------------------------------------

  // minimal color utils (no FigPalette dependency)
  function hexToRgbLocal(hex) {
    var s = String(hex || "").trim();
    var m = s.match(/^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/);
    if (!m) return null;
    var h = m[1];
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    return {
      r: parseInt(h.slice(0, 2), 16),
      g: parseInt(h.slice(2, 4), 16),
      b: parseInt(h.slice(4, 6), 16)
    };
  }

  function luminanceLocal(hex) {
    var rgb = hexToRgbLocal(hex);
    if (!rgb) return null;
    var f = function (c) {
      c = c / 255;
      return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * f(rgb.r) + 0.7152 * f(rgb.g) + 0.0722 * f(rgb.b);
  }

  function contrastRatioLocal(a, b) {
    var la = luminanceLocal(a), lb = luminanceLocal(b);
    if (la === null || lb === null) return null;
    var hi = Math.max(la, lb), lo = Math.min(la, lb);
    return (hi + 0.05) / (lo + 0.05);
  }

  function isNeutralFillLocal(hex) {
    var s = String(hex == null ? "" : hex).trim().toLowerCase();
    if (!s || s === "none" || s === "transparent") return true;
    var rgb = hexToRgbLocal(s);
    if (!rgb) return true;
    var max = Math.max(rgb.r, rgb.g, rgb.b), min = Math.min(rgb.r, rgb.g, rgb.b);
    return max - min <= 24; // grays / white / black
  }

  function resolvePreset(doc, journalPreset) {
    if (journalPreset && typeof journalPreset === "object") return journalPreset;
    var presets = global.FigPresets;
    var pid = doc && doc.canvas && doc.canvas.journal_preset_id;
    if (presets && typeof presets.journal === "function" && pid) {
      try { return presets.journal(pid); } catch (e) { return null; }
    }
    return null;
  }

  var CHECK_SEVERITY = {
    FONT_TOO_SMALL: "high",
    WIDTH_MISMATCH: "medium",
    DPI_TOO_LOW: "high",
    HEIGHT_TOO_TALL: "medium",
    PANEL_OVERFLOW: "medium",
    LOW_CONTRAST: "medium",
    NO_ANCHOR: "low"
  };

  var CHECK_SUGGESTION = {
    FONT_TOO_SMALL: "把该元素字号提高到期刊最小字号以上",
    WIDTH_MISMATCH: "套用期刊预设调整画布宽度",
    DPI_TOO_LOW: "把导出 dpi 提高到期刊最低要求",
    HEIGHT_TOO_TALL: "压缩内容高度或改用整页版式",
    PANEL_OVERFLOW: "把面板内元素收回面板内边距范围",
    LOW_CONTRAST: "换用与背景对比更强的颜色",
    NO_ANCHOR: "用选框工具为关键区域添加锚点，便于 AI 定位"
  };

  /**
   * FigAI.fallbackReview({doc, journalPreset}) -> {items, explanation}
   * Rules: 字号过小 / 无锚点 / 无标题 / 配色中性缺失 / 元素越界 /
   *        对比度不足 / 面板未对齐 (+ FigPresets.check warnings when available,
   *        and journal width/height/dpi rules when a preset is given).
   */
  FigAI.fallbackReview = function (opts) {
    opts = opts || {};
    requireDoc(opts.doc, "fallbackReview");
    var doc = opts.doc;
    var preset = resolvePreset(doc, opts.journalPreset);
    var canvas = canvasSize(doc);
    var minFont = preset && typeof preset.min_font_pt === "number" ? preset.min_font_pt : 5;
    var items = [];
    var seen = {};

    var push = function (severity, target, code, issue, suggestion, op) {
      var key = code + "|" + target;
      if (seen[key]) return;
      seen[key] = true;
      items.push({ severity: severity, target: target, issue: issue, suggestion: suggestion, op: op || null });
    };

    var docTarget = (doc && doc.id) ? doc.id : "doc";
    var byId = elementMap(doc);
    var els = doc.elements || [];
    var hasPresetsCheck = !!(global.FigPresets && typeof global.FigPresets.check === "function");

    // 1) FigPresets.check warnings (authoritative when available)
    if (hasPresetsCheck) {
      var cr = null;
      try { cr = global.FigPresets.check(doc); } catch (e) { cr = null; }
      if (cr && Array.isArray(cr.warnings)) {
        cr.warnings.forEach(function (w) {
          var code = w.code || "UNKNOWN";
          var target = w.element_id || docTarget;
          var op = null;
          if (code === "FONT_TOO_SMALL" && w.element_id) {
            op = { op: "set_style", targets: [w.element_id], style: { fontSizePt: minFont },
              reason: "离线审阅：字号低于下限 " + minFont + "pt" };
          } else if (code === "DPI_TOO_LOW" && preset && preset.dpi_min) {
            op = { op: "set_canvas", canvas: { dpi: preset.dpi_min }, reason: "离线审阅：dpi 低于期刊下限" };
          } else if (code === "WIDTH_MISMATCH" && preset && preset.id) {
            op = { op: "apply_journal", journal_preset_id: preset.id, reason: "离线审阅：套用期刊预设修正版面" };
          } else if (code === "LOW_CONTRAST" && w.element_id) {
            op = { op: "set_color", targets: [w.element_id], color: "#333333",
              reason: "离线审阅：提高与背景的对比度" };
          }
          push(CHECK_SEVERITY[code] || "medium", target, code,
            oneLine(w.message) || code, CHECK_SUGGESTION[code] || "按期刊规范修正", op);
        });
      }
    } else {
      // local re-implementation of the check codes
      for (var i = 0; i < els.length; i++) {
        var el = els[i];
        if (!el || el.type !== "text") continue;
        var fs = el.style && typeof el.style.fontSizePt === "number" ? el.style.fontSizePt : null;
        if (fs !== null && fs < minFont) {
          push(fs < minFont * 0.8 ? "high" : "medium", el.id, "FONT_TOO_SMALL",
            "文本字号 " + fs + "pt 低于下限 " + minFont + "pt",
            CHECK_SUGGESTION.FONT_TOO_SMALL,
            { op: "set_style", targets: [el.id], style: { fontSizePt: minFont },
              reason: "离线审阅：字号低于下限 " + minFont + "pt" });
        }
      }
      if (preset) {
        if (typeof preset.width_mm === "number" && Math.abs(canvas.w - preset.width_mm) > 0.5) {
          push("medium", docTarget, "WIDTH_MISMATCH",
            "画布宽度 " + canvas.w + "mm 与期刊预设 " + preset.width_mm + "mm 不一致",
            CHECK_SUGGESTION.WIDTH_MISMATCH,
            preset.id ? { op: "apply_journal", journal_preset_id: preset.id,
              reason: "离线审阅：套用期刊预设修正版面" } : null);
        }
        if (typeof preset.height_mm === "number" && canvas.h > preset.height_mm) {
          push("medium", docTarget, "HEIGHT_TOO_TALL",
            "画布高度 " + canvas.h + "mm 超过期刊推荐上限 " + preset.height_mm + "mm",
            CHECK_SUGGESTION.HEIGHT_TOO_TALL, null);
        }
        if (typeof preset.dpi_min === "number" &&
            typeof doc.canvas.dpi === "number" && doc.canvas.dpi < preset.dpi_min) {
          push("high", docTarget, "DPI_TOO_LOW",
            "画布 dpi " + doc.canvas.dpi + " 低于期刊最低要求 " + preset.dpi_min,
            CHECK_SUGGESTION.DPI_TOO_LOW,
            { op: "set_canvas", canvas: { dpi: preset.dpi_min }, reason: "离线审阅：dpi 低于期刊下限" });
        }
      }
      if (!doc.anchors || !doc.anchors.length) {
        push("low", docTarget, "NO_ANCHOR", "文档没有任何锚点，AI 无法按区域定位内容",
          CHECK_SUGGESTION.NO_ANCHOR, null);
      }
      for (var j = 0; j < els.length; j++) {
        var el2 = els[j];
        if (!el2 || !el2.style || el2.style.panelRelative !== true) continue;
        var tr = el2.transform || {};
        if (tr.x < 0 || tr.y < 0 || tr.x + (tr.w || 0) > 1 || tr.y + (tr.h || 0) > 1) {
          push("medium", el2.id, "PANEL_OVERFLOW",
            "面板相对坐标越界（" + [tr.x, tr.y, tr.w, tr.h].map(round2).join(",") + "）",
            CHECK_SUGGESTION.PANEL_OVERFLOW, null);
        }
      }
      var bg = doc.canvas && doc.canvas.background ? doc.canvas.background : "#FFFFFF";
      for (var k = 0; k < els.length; k++) {
        var el3 = els[k];
        if (!el3 || !el3.style || el3.style.fill == null) continue;
        if (isNeutralFillLocal(el3.style.fill)) continue;
        var ratio = contrastRatioLocal(el3.style.fill, bg);
        if (ratio !== null && ratio < 2.5) {
          push("medium", el3.id, "LOW_CONTRAST",
            "元素填充色与画布背景对比度不足（比值 " + round2(ratio) + "）",
            CHECK_SUGGESTION.LOW_CONTRAST,
            { op: "set_color", targets: [el3.id], color: "#333333",
              reason: "离线审阅：提高与背景的对比度" });
        }
      }
    }

    // 2) 元素越界（超出画布边界）— checked regardless of FigPresets availability
    for (var oi = 0; oi < els.length; oi++) {
      var oel = els[oi];
      if (!oel || !oel.transform) continue;
      var ob = elementBbox(oel, byId, {});
      if (!ob) continue;
      if (ob.x < -0.01 || ob.y < -0.01 || ob.x + ob.w > canvas.w + 0.01 || ob.y + ob.h > canvas.h + 0.01) {
        var nx = Math.max(0, Math.min(ob.x, canvas.w - ob.w));
        var ny = Math.max(0, Math.min(ob.y, canvas.h - ob.h));
        push("medium", oel.id, "OUT_OF_CANVAS",
          "元素超出画布边界（bbox " + [ob.x, ob.y, ob.w, ob.h].map(round2).join(",") +
          "，画布 " + canvas.w + "x" + canvas.h + "mm）",
          "把元素移回画布范围内",
          { op: "move", targets: [oel.id], x: round2(nx), y: round2(ny),
            reason: "离线审阅：把越界元素移回画布内" });
      }
    }

    // 3) 无标题
    var hasText = els.some(function (e) { return e && e.type === "text" && e.text && String(e.text).trim(); });
    if (!hasText) {
      push("medium", docTarget, "NO_TITLE",
        "文档内没有任何文本元素，缺少标题或标注",
        "添加主标题文本元素",
        {
          op: "add_element",
          element: {
            type: "text",
            transform: { x: 2, y: 2, w: Math.max(20, round2(canvas.w * 0.6)), h: 8 },
            text: "标题",
            style: { fontSizePt: (preset && preset.base_font_pt) || 7, fontWeight: "bold" }
          },
          reason: "离线审阅：补充标题文本"
        });
    }

    // 4) 配色中性缺失
    var hasNonNeutral = els.some(function (e) {
      return e && e.style && e.style.fill != null && !isNeutralFillLocal(e.style.fill);
    });
    if (els.length && !hasNonNeutral) {
      push("low", docTarget, "NO_COLOR",
        "所有元素填充均为中性色（白/黑/灰/无填充），缺少信息色",
        "换成一套学术配色（如 npg）",
        { op: "recolor", palette_id: "npg", reason: "离线审阅：为文档引入非中性配色" });
    }

    // 5) 面板未对齐
    var panels = els.filter(function (e) { return e && e.type === "panel"; });
    if (panels.length >= 2) {
      var ws = panels.map(function (p) { return Number(p.transform && p.transform.w) || 0; });
      var hs = panels.map(function (p) { return Number(p.transform && p.transform.h) || 0; });
      var dw = Math.max.apply(null, ws) - Math.min.apply(null, ws);
      var dh = Math.max.apply(null, hs) - Math.min.apply(null, hs);
      if (dw > 1.5 || dh > 1.5) {
        var ids = panels.map(function (p) { return p.id; });
        push("low", ids[0], "PANEL_MISALIGNED",
          "各面板尺寸不一致（宽度差 " + round2(dw) + "mm，高度差 " + round2(dh) + "mm）",
          "统一各面板宽高（复合图面板建议对齐，容差 1.5pt）",
          { op: "align", targets: ids, mode: "top", reason: "离线审阅：对齐面板顶边" });
      }
    }

    var high = items.filter(function (x) { return x.severity === "high"; }).length;
    var mid = items.filter(function (x) { return x.severity === "medium"; }).length;
    var low = items.filter(function (x) { return x.severity === "low"; }).length;
    var explanation = items.length
      ? "离线审阅：共 " + items.length + " 条意见（高 " + high + " / 中 " + mid + " / 低 " + low + "）。"
      : "离线审阅：未发现问题。";
    return { items: items, explanation: explanation };
  };

  // ------------------------------------------------------------------
  // Export
  // ------------------------------------------------------------------

  (typeof globalThis !== "undefined" ? globalThis : this).FigAI = FigAI;
})(typeof globalThis !== "undefined" ? globalThis : this);
