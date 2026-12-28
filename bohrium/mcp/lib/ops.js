/* =====================================================================
 * ops.js — FigOps
 *
 * The single mutation entry point for AI and UI. Every edit is expressed
 * as EditOp[] (see shared/schema/edit-op.schema.json), validated, applied
 * and recorded into doc.history. Undo / redo / revert prefer the
 * non-enumerable doc.__snapshots runtime cache, then replay events forward
 * from persisted meta.history_origin={rev,doc}; the origin contains neither
 * history nor recursive recovery/runtime/credential fields.
 *
 * Depends on FigDoc (figdoc.js, loaded first). FigPalette / FigPresets are
 * required only by the recolor / apply_template / apply_journal ops; FigDiagram
 * is required only by schematic/data-content operations.
 *
 * No build step, no module system, no third-party dependencies.
 * ===================================================================== */
(function (global) {
  "use strict";

  // ------------------------------------------------------------------
  // Runtime whitelist: base EditOps plus bundle schematic/data operations.
  // ------------------------------------------------------------------

  var OP_TYPES = [
    "move", "resize", "rotate", "set_text", "set_style", "set_color",
    "add_element", "delete", "group", "ungroup", "align", "distribute",
    "z_order", "add_anchor", "remove_anchor", "update_anchor",
    "apply_template", "apply_journal", "recolor", "panel_layout",
    "set_canvas", "note", "set_scientific_contract", "set_chart_properties",
    "apply_schematic", "layout_schematic", "apply_diagram_text",
    "set_chart_data", "set_doc_title", "apply_chart_style"
  ];

  var MAX_HISTORY = 200;

  var ELEMENT_TYPES = ["rect", "ellipse", "line", "arrow", "path", "text",
    "image", "chart", "group", "panel", "connector"];
  var ALIGN_MODES = ["left", "center", "right", "top", "middle", "bottom"];
  var ORIENTATIONS = ["horizontal", "vertical"];
  var Z_ORDER_TO = ["front", "back", "forward", "backward"];
  var RECOLOR_STRATEGIES = ["byOrder", "byHue", "byRole"];

  // Ops that address existing elements through op.targets
  var TARGET_OPS = ["move", "resize", "rotate", "set_text", "set_style",
    "set_color", "delete", "group", "ungroup", "align", "distribute",
    "z_order", "panel_layout", "set_chart_properties", "set_chart_data",
    "apply_chart_style"];

  // ------------------------------------------------------------------
  // set_chart_properties — chartSpec 白名单补丁（表征参数编辑的唯一入口）
  // 只允许 axes 的既有键与 characterization 的统一数据契约字段；从不触及
  // chartType 与 data.inline（原始数据永不被本操作改写）。
  // ------------------------------------------------------------------

  var CP_AXES_KEYS = ["xLabel", "yLabel", "xScale", "yScale", "gridlines", "y2",
    "xMin", "xMax", "yMin", "yMax"];
  var CP_AXES_SCALES = ["linear", "log"]; // 与 figure-document.schema.json 一致
  var CP_CHAR_KEYS = ["technique", "x_reverse", "x_scale", "x_label", "y_label",
    "curves", "fit_model", "fit_source", "peak_annotations", "normalize",
    "offset_each_series", "equal_aspect"];
  var CP_CURVE_KEYS = ["role", "column", "label"];
  var CP_CURVE_ROLES = ["fit", "component", "baseline"];
  var CP_CHAR_X_SCALES = ["linear", "log10"];
  var CP_CHAR_NORMALIZE = ["none", "max_to_unity"];
  // 来源申报固定值：拟合曲线必须来自用户已产生的拟合结果，而非本工具推断
  var CP_FIT_SOURCES = ["provided_by_user_fit", "fitted_in_app"];

  // R04：presentation 展示覆盖（chart.presentation）白名单。
  // 只允许样式字段；null 语义＝删除该级覆盖（恢复继承）；
  // series/peaks 的键为稳定语义键/峰 id，不校验其存在性（数据替换后
  // 暂不匹配的覆盖保留，不转移）。
  var CP_PRES_KEYS = ["version", "axes", "legend", "series", "peaks", "plot", "points"];
  var CP_PRES_TEXT_KEYS = ["fontSizePt", "color", "fontWeight"];
  var CP_PRES_AXIS_KEYS = ["x", "y"];
  var CP_PRES_AXIS_PART_KEYS = ["title", "tick"];
  var CP_PRES_LEGEND_KEYS = ["position", "fontSizePt", "color", "frame"];
  var CP_PRES_LEGEND_POS = ["none", "right", "top", "bottom",
    "inside-tr", "inside-tl", "inside-br", "inside-bl", "inside-best", "inline"];
  var CP_PRES_SERIES_KEYS = ["stroke", "strokeWidthPt", "dash", "marker", "markerSizePt", "opacity", "hatch", "markerFill"];
  var CP_PRES_HATCH = ["/", "\\", "x", ".", "-", "|"];
  var CP_PRES_MARKERS = ["none", "circle", "square", "triangle", "diamond"];
  var CP_PRES_PEAK_KEYS = ["color", "fontSizePt"];
  var CP_PRES_PLOT_KEYS = ["frame", "tickDirection", "mirrorTicks", "minorTicks", "axisWidthPt", "tickLengthPt",
    "markerSizePt", "lineWidthPt", "markerFill", "markerCycle", "dashCycle",
    "background", "gridColor", "seriesColors", "componentFill", "errorStyle", "lineOrder", "breakAtMissing", "peakLabels"];
  var CP_PRES_ERROR_STYLE = ["bars", "band"];
  var CP_PRES_LINE_ORDER = ["input", "x"];
  var CP_PRES_PLOT_FRAME = ["open", "box"];
  var CP_PRES_PLOT_TICKDIR = ["out", "in"];
  var CP_PRES_MARKER_FILL = ["solid", "hollow"];
  var CP_PRES_DASH_CYCLE = ["solid", "dash", "dot", "dashdot"];
  // R5：apply_chart_style 内联 style token 顶层允许键（styles.json schema）
  var CS_TOKEN_KEYS = ["id", "name", "tags", "description", "refs",
    "font", "palette", "plot", "markers", "dashes", "legend", "grid", "background"];
  var CS_FONT_KEYS = ["family", "basePt", "tickPt", "titleWeight", "tickWeight"];
  var CS_WEIGHT = ["normal", "bold"];
  var CP_PRES_POINT_KEYS = ["fill", "sizePt", "opacity", "marker", "stroke", "strokeWidthPt"];
  var CP_PRES_POINT_MARKERS = ["circle", "square", "triangle", "diamond"];
  var CP_PRES_POINTS_MAX = 2000;
  // 稳定键/标记键统一规则：1–200 字符、无控制字符、不撞原型键。
  // 允许中文与空格（系列键含用户列名/分组值）。
  function isPresKey(k) {
    if (typeof k !== "string" || k.length < 1 || k.length > 200) return false;
    if (k === "__proto__" || k === "constructor" || k === "prototype") return false;
    for (var i = 0; i < k.length; i++) {
      var c = k.charCodeAt(i);
      if (c <= 0x1f || c === 0x7f) return false;
    }
    return true;
  }
  var CP_PRES_KEY_PATTERN = isPresKey;

  var ID_PATTERN = /^[A-Za-z0-9_.:-]+$/;

  // ------------------------------------------------------------------
  // set_scientific_contract — 科学论证合同（lib/science.js 的持久层）
  // 统计数据的唯一来源是 chart.statistics；meta.scientific_contract 不留
  // statistics 镜像。字段白名单 + 合理长度限制，全部字段 optional。
  // ------------------------------------------------------------------

  var SC_CONTRACT_KEYS = [
    "schema_version", "results_question", "figure_claim", "falsifier",
    "archetype", "hero_panel", "panels", "statistics"
  ];
  var SC_ARCHETYPES = ["quantitative_grid", "schematic_led_composite",
    "image_plate_quant", "asymmetric_mixed"];
  var SC_EVIDENCE_ROLES = ["setup", "example", "primary", "control", "decomposition",
    "stratification", "orthogonal", "perturbation", "boundary", "mechanistic"];
  var SC_DESTINATIONS = ["main", "extended", "other", "discard"];
  var SC_PANEL_KEYS = ["element_id", "label", "sequence", "question", "evidence_role",
    "decisive_comparison", "unique_gain", "claim_dependency", "destination"];
  var SC_STATS_KEYS = ["n_definition", "biological_replicates", "technical_replicates",
    "center", "spread", "uncertainty_source", "uncertainty_column",
    "test", "correction", "comparison", "p_value", "source_data",
    "unit_x", "unit_y"];
  var SC_SPREADS = ["SD", "SEM", "95CI", "range"];
  var SC_SOURCES = ["replicates", "column"];
  var SC_LIMITS = {
    results_question: 500, figure_claim: 500, falsifier: 500,
    panel_label: 60, panel_question: 300, panel_comparison: 300,
    panel_gain: 300, panel_dependency: 300, stat_string: 200, hero_panel: 120,
    element_id: 120
  };
  var SC_SCHEMA_VERSION = 1;

  function scClamp(v, max) {
    if (v === undefined || v === null || v === "") return null;
    var s = String(v);
    return s.length > max ? s.slice(0, max) : s;
  }

  function scNum(v) {
    if (v === undefined || v === null || v === "") return null;
    var n = Number(v);
    return isFinite(n) && n >= 0 && Math.floor(n) === n ? n : null;
  }

  function scHas(input, key) {
    return Object.prototype.hasOwnProperty.call(input, key);
  }

  function currentScientificContract(doc) {
    var out = {
      schema_version: SC_SCHEMA_VERSION,
      results_question: null,
      figure_claim: null,
      falsifier: null,
      archetype: null,
      hero_panel: null,
      panels: [],
      statistics: {}
    };
    var meta = doc && doc.meta && typeof doc.meta === "object" ? doc.meta : {};
    var stored = meta.scientific_contract && typeof meta.scientific_contract === "object" &&
      !Array.isArray(meta.scientific_contract) ? meta.scientific_contract : {};
    var scalarKeys = ["results_question", "figure_claim", "falsifier", "archetype", "hero_panel"];
    out.schema_version = stored.schema_version != null ? stored.schema_version : SC_SCHEMA_VERSION;
    for (var i = 0; i < scalarKeys.length; i++) {
      var key = scalarKeys[i];
      if (stored[key] !== undefined) out[key] = deepCopy(stored[key]);
    }
    if (Array.isArray(stored.panels)) out.panels = deepCopy(stored.panels);
    var elements = doc && Array.isArray(doc.elements) ? doc.elements : [];
    for (var j = 0; j < elements.length; j++) {
      var el = elements[j];
      if (!el || el.type !== "chart" || !el.chart || typeof el.chart !== "object") continue;
      var st = el.chart.statistics;
      if (st && typeof st === "object" && !Array.isArray(st) && Object.keys(st).length) {
        out.statistics[el.id] = deepCopy(st);
      }
    }
    return out;
  }

  // Whitelist + clamp + structural checks. The result is the complete merged
  // view needed by validation/apply, but only explicitly supplied input fields
  // participate in the patch. A single chart statistics object is replaced as
  // a whole; null and {} clear it, and statistics:null clears every chart.
  function normalizeScientificContract(input, doc) {
    var errors = [];
    if (!input || typeof input !== "object" || Array.isArray(input)) {
      return { ok: false, errors: ["set_scientific_contract 需要 contract 对象"], contract: null };
    }
    var keys = Object.keys(input);
    for (var i = 0; i < keys.length; i++) {
      if (SC_CONTRACT_KEYS.indexOf(keys[i]) < 0) {
        errors.push("contract 含未知字段：" + keys[i]);
      }
    }
    if (input.schema_version !== undefined && input.schema_version !== null &&
        input.schema_version !== SC_SCHEMA_VERSION) {
      errors.push("contract.schema_version 只支持 " + SC_SCHEMA_VERSION);
    }
    var out = currentScientificContract(doc);
    if (scHas(input, "schema_version")) out.schema_version = SC_SCHEMA_VERSION;

    var scalarKeys = ["results_question", "figure_claim", "falsifier", "hero_panel"];
    for (i = 0; i < scalarKeys.length; i++) {
      var scalar = scalarKeys[i];
      if (scHas(input, scalar)) out[scalar] = scClamp(input[scalar], SC_LIMITS[scalar]);
    }
    if (scHas(input, "archetype")) {
      out.archetype = null;
      if (input.archetype !== undefined && input.archetype !== null && input.archetype !== "") {
        if (SC_ARCHETYPES.indexOf(input.archetype) < 0) {
          errors.push("archetype 必须是 " + SC_ARCHETYPES.join("/") + " 之一");
        } else {
          out.archetype = input.archetype;
        }
      }
    }
    if (scHas(input, "panels")) {
      out.panels = [];
      if (input.panels !== undefined && input.panels !== null && !Array.isArray(input.panels)) {
        errors.push("panels 必须是数组");
      }
      var panels = Array.isArray(input.panels) ? input.panels : [];
      for (var p = 0; p < panels.length; p++) {
        var raw = panels[p];
        if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
          errors.push("panels[" + p + "] 必须是对象");
          continue;
        }
        var pk = Object.keys(raw);
        for (var q = 0; q < pk.length; q++) {
          if (SC_PANEL_KEYS.indexOf(pk[q]) < 0) errors.push("panels[" + p + "] 含未知字段：" + pk[q]);
        }
        var panel = {
          element_id: scClamp(raw.element_id, SC_LIMITS.element_id),
          label: scClamp(raw.label, SC_LIMITS.panel_label),
          sequence: scNum(raw.sequence),
          question: scClamp(raw.question, SC_LIMITS.panel_question),
          evidence_role: scClamp(raw.evidence_role, 40),
          decisive_comparison: scClamp(raw.decisive_comparison, SC_LIMITS.panel_comparison),
          unique_gain: scClamp(raw.unique_gain, SC_LIMITS.panel_gain),
          claim_dependency: scClamp(raw.claim_dependency, SC_LIMITS.panel_dependency),
          destination: scClamp(raw.destination, 40)
        };
        if (panel.evidence_role !== null && SC_EVIDENCE_ROLES.indexOf(panel.evidence_role) < 0) {
          errors.push("panels[" + p + "].evidence_role 必须是 " + SC_EVIDENCE_ROLES.join("/") + " 之一");
        }
        if (panel.destination !== null && SC_DESTINATIONS.indexOf(panel.destination) < 0) {
          errors.push("panels[" + p + "].destination 必须是 " + SC_DESTINATIONS.join("/") + " 之一");
        }
        out.panels.push(panel);
      }
    }
    if (scHas(input, "statistics")) {
      var stats = input.statistics;
      if (stats === null) {
        out.statistics = {};
      } else if (!stats || typeof stats !== "object" || Array.isArray(stats)) {
        errors.push("statistics 必须是 {element_id: {...}}、null 映射或 null");
      } else {
        var sids = Object.keys(stats);
        for (var s = 0; s < sids.length; s++) {
          var sid = sids[s];
          var rawS = stats[sid];
          if (rawS === null) {
            delete out.statistics[sid];
            continue;
          }
          if (!rawS || typeof rawS !== "object" || Array.isArray(rawS)) {
            errors.push("statistics[" + sid + "] 必须是对象或 null");
            continue;
          }
          var sk = Object.keys(rawS);
          for (var t = 0; t < sk.length; t++) {
            if (SC_STATS_KEYS.indexOf(sk[t]) < 0) errors.push("statistics[" + sid + "] 含未知字段：" + sk[t]);
          }
          var entry = {};
          for (var u = 0; u < SC_STATS_KEYS.length; u++) {
            var key = SC_STATS_KEYS[u];
            var val = rawS[key];
            if (val === undefined || val === null || val === "") continue;
            if (key === "biological_replicates" || key === "technical_replicates") {
              var nv = scNum(val);
              if (nv === null) errors.push("statistics[" + sid + "]." + key + " 必须是非负整数");
              else entry[key] = nv;
            } else if (key === "spread") {
              if (SC_SPREADS.indexOf(val) < 0) {
                errors.push("statistics[" + sid + "].spread 必须是 " + SC_SPREADS.join("/") + " 之一");
              } else entry[key] = val;
            } else if (key === "uncertainty_source") {
              if (SC_SOURCES.indexOf(val) < 0) {
                errors.push("statistics[" + sid + "].uncertainty_source 必须是 " + SC_SOURCES.join("/") + " 之一");
              } else entry[key] = val;
            } else {
              var sv = scClamp(val, SC_LIMITS.stat_string);
              if (sv !== null) entry[key] = sv;
            }
          }
          if (Object.keys(entry).length) out.statistics[sid] = entry;
          else delete out.statistics[sid];
        }
      }
    }
    return { ok: errors.length === 0, errors: errors, contract: out };
  }

  // ------------------------------------------------------------------
  // Small helpers
  // ------------------------------------------------------------------

  function figdoc() {
    var F = global.FigDoc;
    if (!F) throw new Error("FigOps 依赖 FigDoc，请先加载 figdoc.js");
    return F;
  }

  function nowIso() { return new Date().toISOString(); }

  function safeStr(v) {
    if (v === undefined) return "undefined";
    if (v === null) return "null";
    try { return JSON.stringify(v); } catch (e) { return String(v); }
  }

  function cloneDoc(obj) {
    var seen = new WeakMap();
    function copy(value, key) {
      if (!value || typeof value !== "object") return value;
      if (key === "inline" && !Array.isArray(value) &&
          Array.isArray(value.columns) && Array.isArray(value.rows)) return value;
      if (seen.has(value)) return seen.get(value);
      var out = Array.isArray(value) ? [] : {};
      seen.set(value, out);
      Object.keys(value).forEach(function (name) {
        out[name] = copy(value[name], name);
      });
      return out;
    }
    var c = copy(obj, "");
    // __snapshots is a runtime cache and must never leak into copies.
    if (c && typeof c === "object" && Object.prototype.hasOwnProperty.call(c, "__snapshots")) {
      try { delete c.__snapshots; } catch (e) { /* ignore */ }
    }
    return c;
  }

  function deepCopy(obj) { return cloneDoc(obj); }

  function stableStringify(value) {
    if (value === undefined) return "undefined";
    if (value === null) return "null";
    var t = typeof value;
    if (t === "number" || t === "boolean" || t === "string") return JSON.stringify(value);
    if (Array.isArray(value)) return "[" + value.map(stableStringify).join(",") + "]";
    if (t === "object") {
      var keys = Object.keys(value).sort();
      return "{" + keys.map(function (k) {
        return JSON.stringify(k) + ":" + stableStringify(value[k]);
      }).join(",") + "}";
    }
    return String(value);
  }

  function deepEq(a, b) { return stableStringify(a) === stableStringify(b); }

  // ------------------------------------------------------------------
  // Snapshot cache (doc.__snapshots, non-enumerable runtime cache)
  // ------------------------------------------------------------------

  function getCache(doc) {
    if (!doc || typeof doc !== "object") return null;
    // Runtime snapshots are non-enumerable. Never promote a user-supplied
    // JSON field of the same name into a trusted revision.
    var prop = Object.getOwnPropertyDescriptor(doc, "__snapshots");
    return prop && !prop.enumerable ? prop.value : null;
  }

  function attachCache(doc, cache) {
    if (!doc || typeof doc !== "object" || !cache) return doc;
    try {
      Object.defineProperty(doc, "__snapshots", {
        value: cache, enumerable: false, configurable: true, writable: true
      });
    } catch (e) { /* Frozen input: skip runtime caching. */ }
    return doc;
  }

  function inheritSnapshots(target, source) {
    var cache = getCache(source);
    if (cache) attachCache(target, copyCache(cache));
    return target;
  }

  function ensureCache(doc) {
    var c = getCache(doc);
    if (!c) { c = Object.create(null); attachCache(doc, c); }
    return c;
  }

  function assertDoc(doc) {
    if (!doc || typeof doc !== "object" || Array.isArray(doc)) {
      throw new Error("doc 不能为空");
    }
    if (!Array.isArray(doc.elements)) throw new Error("doc.elements 必须是数组");
  }

  function lastRevOf(doc) {
    var hist = (doc && doc.history) || [];
    return hist.length ? (hist[hist.length - 1].rev || 0) : 0;
  }

  // The rev of the document content the caller currently sees. Revert
  // records (kind === "revert") are bookkeeping only, so the content
  // playhead jumps to their revert_to target.
  function contentRevOf(doc) {
    var hist = (doc && doc.history) || [];
    if (!hist.length) return 0;
    var rec = hist[hist.length - 1];
    var visited = Object.create(null);
    while (rec && rec.kind === "revert" && !visited[rec.rev]) {
      visited[rec.rev] = true;
      var t = rec.revert_to == null ? 0 : rec.revert_to;
      var next = null;
      for (var i = 0; i < hist.length; i++) {
        if (hist[i].rev === t) { next = hist[i]; break; }
      }
      if (!next) return t; // pruned record: fall back to the numeric rev
      rec = next;
    }
    return rec ? (rec.rev || 0) : 0;
  }

  // A persisted recovery checkpoint contains content, never another history
  // timeline or runtime/credential field. Build the JSON-shaped copy before
  // cloning so a DOM value (if supplied by a host app) is excluded by key.
  function checkpointCopy(value, root) {
    if (value === null || typeof value !== "object") return value;
    if (Array.isArray(value)) {
      return value.map(function (item) { return checkpointCopy(item, false); });
    }
    var out = {};
    var keys = Object.keys(value);
    for (var i = 0; i < keys.length; i++) {
      var key = keys[i];
      if (key === "history_origin" || key === "__snapshots" ||
          key === "key" || key === "DOM" || key === "saveToken" ||
          (root && key === "history")) continue;
      out[key] = checkpointCopy(value[key], false);
    }
    return out;
  }

  // Return a document equipped with a durable replay base at its actual
  // content playhead. This is also the public API for storage/import code.
  function captureHistoryOrigin(doc, explicitRev) {
    assertDoc(doc);
    var rev = explicitRev === undefined || explicitRev === null
      ? contentRevOf(doc) : explicitRev;
    if (typeof rev !== "number" || !isFinite(rev) || Math.floor(rev) !== rev || rev < 0) {
      throw new Error("history_origin.rev 必须是非负整数");
    }
    var next = cloneDoc(doc);
    next.meta = next.meta || {};
    next.meta.history_origin = {
      rev: rev,
      doc: checkpointCopy(doc, true)
    };
    return next;
  }

  // Before record_source, figure_create_chart appended provenance *before*
  // applying add_element. Reuse the exact descriptor from those transactions
  // only. A pasted chart or a later edit is not evidence of a new import.
  function legacyImport(rec) {
    if (!rec || rec.source !== "template" || !/^(创建图表|绑定数据 slot)（/.test(rec.label) ||
        !Array.isArray(rec.ops) || rec.ops.some(function (op) { return op.record_source != null; })) {
      return null;
    }
    return rec.ops.find(function (op) {
      var el = op.op === "add_element" && op.element;
      var info = el && el.type === "chart" && el.chart && el.chart.data && el.chart.data.source_info;
      return info && typeof info === "object" && !Array.isArray(info);
    });
  }

  function replayOps(rec) {
    var imported = legacyImport(rec);
    if (!imported) return rec.ops || [];
    return rec.ops.map(function (op) {
      return op === imported ? Object.assign({}, op, { record_source: true }) : op;
    });
  }

  function historyOriginOf(doc) {
    var origin = doc && doc.meta && doc.meta.history_origin;
    if (origin === undefined || origin === null) return null;
    if (typeof origin !== "object" || Array.isArray(origin) ||
        typeof origin.rev !== "number" || !isFinite(origin.rev) ||
        Math.floor(origin.rev) !== origin.rev || origin.rev < 0 ||
        !origin.doc || typeof origin.doc !== "object" || Array.isArray(origin.doc) ||
        !Array.isArray(origin.doc.elements)) {
      throw new Error("meta.history_origin 持久化检查点无效，无法用于历史恢复");
    }
    // The first import could leak a single source into an empty rev 0.
    // Repair only that exact signature, on a copy. Preserve unrelated metadata.
    var meta = origin.doc.meta;
    var first = doc.history && doc.history[0];
    if (origin.rev === 0 && !origin.doc.elements.length && meta && meta.source_info &&
        Array.isArray(meta.data_sources) && meta.data_sources.length === 1 &&
        first && first.rev === 1 && first.base_rev === 0) {
      var op = legacyImport(first);
      if (op) {
        var info = stableStringify(op.element.chart.data.source_info);
        if (info === stableStringify(meta.source_info) && info === stableStringify(meta.data_sources[0])) {
          origin = deepCopy(origin);
          delete origin.doc.meta.source_info;
          delete origin.doc.meta.data_sources;
        }
      }
    }
    return origin;
  }

  function inheritHistoryOrigin(target, source) {
    var origin = historyOriginOf(source);
    if (!origin) return target;
    target.meta = target.meta || {};
    target.meta.history_origin = deepCopy(origin);
    return target;
  }

  // Forward replay starts at the persisted origin when an older version is
  // requested. Ops are not invertible, so a pre-origin target without an
  // exact runtime cache is always an explicit checkpoint-compatibility error.
  function ensureSnapshot(doc, rev, cache) {
    cache = cache || getCache(doc) || Object.create(null);
    if (cache[rev] != null) return cache[rev];
    var P = contentRevOf(doc);
    var origin = historyOriginOf(doc);
    if (origin && rev < origin.rev) {
      throw new Error("无法恢复版本 " + rev + "：缺少该版本的 older cache；持久化 history_origin 检查点位于 rev " +
        origin.rev + "，目标早于检查点，不能从不完整历史伪造恢复");
    }
    if (rev === P) {
      cache[P] = cloneDoc(doc);
      return cache[P];
    }

    var state = null;
    var cur = null;
    if (rev > P) {
      state = cloneDoc(doc);
      cur = P;
    } else if (origin && origin.rev <= rev) {
      state = cloneDoc(origin.doc);
      cur = origin.rev;
    } else {
      throw new Error("无法恢复版本 " + rev +
        "：缺少可重放的 history_origin 持久化检查点或运行期快照，旧版本不能逆向恢复");
    }

    var hist = (doc.history || []).slice().sort(function (a, b) { return a.rev - b.rev; });
    for (var i = 0; i < hist.length; i++) {
      var r = hist[i];
      var rv = r.rev || 0;
      if (rv <= cur || rv > rev) continue;
      if (r.kind === "revert") {
        var t = r.revert_to == null ? 0 : r.revert_to;
        ensureSnapshot(doc, t, cache);
        state = cloneDoc(cache[t]);
      } else {
        if (r.base_rev != null && r.base_rev !== cur) {
          throw new Error("无法恢复版本 " + rev + "：从检查点 rev " + cur +
            " 向前重放失败，历史记录不连续");
        }
        var ops = replayOps(r);
        for (var j = 0; j < ops.length; j++) {
          state = apply(state, ops[j], {
            replay: true, ts: r.ts, source: r.source
          }).doc;
        }
        state.meta = state.meta || {};
        state.meta.updated = r.ts;
      }
      cur = rv;
    }
    if (cur === rev) {
      inheritHistoryOrigin(state, doc);
      cache[rev] = cloneDoc(state);
      return cache[rev];
    }
    throw new Error("无法恢复版本 " + rev + "：从检查点 rev " + cur +
      " 向前重放的历史不完整，缺少目标版本记录");
  }

  function copyCache(cache) {
    var copy = Object.create(null);
    if (!cache) return copy;
    for (var rev in cache) {
      if (Object.prototype.hasOwnProperty.call(cache, rev)) copy[rev] = cache[rev];
    }
    return copy;
  }

  function replaceCacheContents(target, source) {
    if (!target) return;
    for (var rev in target) {
      if (Object.prototype.hasOwnProperty.call(target, rev) &&
          !Object.prototype.hasOwnProperty.call(source, rev)) delete target[rev];
    }
    for (var next in source) {
      if (Object.prototype.hasOwnProperty.call(source, next)) target[next] = source[next];
    }
  }

  function requiredOriginRev(doc, hist) {
    var origin = historyOriginOf(doc);
    var current = origin ? origin.rev : 0;
    // Start with the oldest reference, not with the current origin: after
    // pruning rev1, rev2.base_rev (and any retained revert target) is the base
    // that must survive JSON serialization.
    var required = null;
    for (var j = 0; j < hist.length; j++) {
      var kept = hist[j] || {};
      var base = kept.kind === "revert"
        ? (kept.revert_to == null ? 0 : kept.revert_to) : kept.base_rev;
      if (typeof base !== "number" || !isFinite(base) || base < current) continue;
      if (required === null || base < required) required = base;
    }
    return required === null ? current : required;
  }

  // Check the exact retained timeline from its proposed durable origin. This
  // includes revert targets and post-origin base_rev links; no inverse ops are
  // inferred. The caller verifies a clone before deleting anything.
  function verifyRetainedHistory(doc) {
    var origin = historyOriginOf(doc);
    if (!origin) {
      throw new Error("缺少可持久化 history_origin，无法建立裁剪后的恢复基线");
    }
    var state = cloneDoc(origin.doc);
    var cur = origin.rev;
    var hist = (doc.history || []).slice().sort(function (a, b) { return a.rev - b.rev; });
    // Replay every operation, but only reverts can consume an earlier state.
    // null marks a requested revision that has not actually been reached.
    var snapshots = Object.create(null);
    for (var k = 0; k < hist.length; k++) {
      var entry = hist[k];
      if (entry.kind === "revert") snapshots[entry.revert_to == null ? 0 : entry.revert_to] = null;
    }
    if (snapshots[cur] === null) snapshots[cur] = cloneDoc(state);
    for (var i = 0; i < hist.length; i++) {
      var rec = hist[i];
      var rev = rec.rev || 0;
      if (rev <= cur) continue;
      if (rec.kind === "revert") {
        var target = rec.revert_to == null ? 0 : rec.revert_to;
        if (snapshots[target] == null) {
          throw new Error("revert rev " + rev + " 仍需 rev " + target +
            "，但该恢复基线早于 origin 或没有真实文档");
        }
        state = cloneDoc(snapshots[target]);
      } else {
        if (rec.base_rev != null && rec.base_rev !== cur) {
          throw new Error("rev " + rev + " 的 base_rev=" + rec.base_rev +
            " 与恢复播放头 rev " + cur + " 不连续");
        }
        var ops = replayOps(rec);
        for (var j = 0; j < ops.length; j++) {
          // This state is private to verification. The origin and every
          // saved target are isolated copies, so no per-op copy is needed.
          state = applyOne(state, ops[j], {
            replay: true, ts: rec.ts, source: rec.source
          }, true).doc;
        }
        state.meta = state.meta || {};
        state.meta.updated = rec.ts;
      }
      cur = rev;
      if (snapshots[cur] === null) snapshots[cur] = cloneDoc(state);
    }
  }

  function pruneHistory(work, cache) {
    var original = work.history || (work.history = []);
    if (original.length <= MAX_HISTORY) return;
    var planned = cloneDoc(work);
    var plannedCache = copyCache(cache);
    while (planned.history.length > MAX_HISTORY) {
      var idx = -1;
      for (var i = 0; i < planned.history.length; i++) {
        if (!planned.history[i].checkpoint) { idx = i; break; }
      }
      if (idx < 0 || idx === planned.history.length - 1) {
        throw new Error("无法裁剪历史：旧记录均为检查点，不能删除最新操作。请先另存备份。");
      }
      var remaining = planned.history.filter(function (rec, i) { return i !== idx; });
      var nextOriginRev = requiredOriginRev(planned, remaining);
      var oldOrigin = historyOriginOf(planned);
      var oldOriginRev = oldOrigin ? oldOrigin.rev : 0;
      var candidate = cloneDoc(planned);
      candidate.history = remaining;
      try {
        if (nextOriginRev > oldOriginRev || !oldOrigin) {
          var base = ensureSnapshot(planned, nextOriginRev, plannedCache);
          candidate.meta = candidate.meta || {};
          candidate.meta.history_origin = {
            rev: nextOriginRev,
            doc: checkpointCopy(base, true)
          };
        }
        verifyRetainedHistory(candidate);
      } catch (e) {
        throw new Error("无法裁剪历史：保留当前恢复能力所需的物化基线无法构造；" +
          "未删除历史或快照。原因：" + e.message);
      }
      planned = candidate;
      var keep = Object.create(null);
      keep[nextOriginRev] = true;
      for (var j = 0; j < remaining.length; j++) {
        var rec = remaining[j] || {};
        if (rec.rev != null) keep[rec.rev] = true;
        var ref = rec.kind === "revert"
          ? (rec.revert_to == null ? 0 : rec.revert_to) : rec.base_rev;
        if (ref != null) keep[ref] = true;
      }
      for (var rev in plannedCache) {
        if (!keep[rev]) delete plannedCache[rev];
      }
    }
    work.history = planned.history;
    if (planned.meta && planned.meta.history_origin) {
      work.meta = work.meta || {};
      work.meta.history_origin = planned.meta.history_origin;
    }
    replaceCacheContents(cache, plannedCache);
  }

  function touchDoc(work, ts) {
    work.meta = work.meta || {};
    work.meta.updated = ts || nowIso();
  }

  // ------------------------------------------------------------------
  // Element helpers
  // ------------------------------------------------------------------

  function getEl(doc, id) {
    var els = doc.elements;
    for (var i = 0; i < els.length; i++) if (els[i].id === id) return els[i];
    return null;
  }

  function findAnchor(doc, id) {
    var list = doc.anchors || [];
    for (var i = 0; i < list.length; i++) if (list[i].id === id) return list[i];
    return null;
  }

  function maxZOf(doc, excludeId) {
    var z = 0;
    for (var i = 0; i < doc.elements.length; i++) {
      var el = doc.elements[i];
      if (excludeId != null && el.id === excludeId) continue;
      var ez = el.z || 0;
      if (ez > z) z = ez;
    }
    return z;
  }

  function minZOf(doc, excludeId) {
    var z = 0;
    for (var i = 0; i < doc.elements.length; i++) {
      var el = doc.elements[i];
      if (excludeId != null && el.id === excludeId) continue;
      var ez = el.z || 0;
      if (ez < z) z = ez;
    }
    return z;
  }

  function unionBbox(a, b) {
    var x1 = Math.min(a.x, b.x), y1 = Math.min(a.y, b.y);
    var x2 = Math.max(a.x + a.w, b.x + b.w), y2 = Math.max(a.y + a.h, b.y + b.h);
    return { x: x1, y: y1, w: x2 - x1, h: y2 - y1 };
  }

  // Inner (padding-relative) rect of a panel, in mm.
  function panelInnerRect(panel) {
    var t = panel.transform || { x: 0, y: 0, w: 0, h: 0 };
    var pad = (panel.panelLayout && panel.panelLayout.padding_mm) || 0;
    return {
      x: t.x + pad,
      y: t.y + pad,
      w: Math.max(0.1, t.w - 2 * pad),
      h: Math.max(0.1, t.h - 2 * pad)
    };
  }

  function findParentPanelOf(doc, id) {
    var F = figdoc();
    var anc = F.ancestors(doc, id) || [];
    for (var i = 0; i < anc.length; i++) if (anc[i].type === "panel") return anc[i];
    return null;
  }

  // Shift an element by (dx, dy) mm and recursively shift its children.
  // Children listed in `skip` are not touched here (they are targets of
  // the same op and get shifted by their own iteration). Panel-relative
  // children keep their normalized geometry when an ancestor translates.
  function shiftRecursive(doc, el, dx, dy, skip) {
    var t = el.transform;
    if (!t || typeof t !== "object") t = el.transform = { x: 0, y: 0, w: 0, h: 0 };
    if (el.style && el.style.panelRelative === true) {
      var panel = findParentPanelOf(doc, el.id);
      if (panel) {
        var inner = panelInnerRect(panel);
        t.x += dx / (inner.w || 1);
        t.y += dy / (inner.h || 1);
      } else {
        t.x += dx; t.y += dy;
      }
    } else {
      t.x += dx; t.y += dy;
    }
    var F = figdoc();
    var kids = F.children(doc, el.id) || [];
    for (var i = 0; i < kids.length; i++) {
      var kid = kids[i];
      if (!kid) continue;
      if (skip && skip.has(kid.id)) continue;
      if (kid.style && kid.style.panelRelative === true) continue;
      shiftRecursive(doc, kid, dx, dy, skip);
    }
  }

  function collectDescendants(map, id, out) {
    var el = map[id];
    if (!el || !Array.isArray(el.children)) return;
    for (var i = 0; i < el.children.length; i++) {
      var cid = el.children[i];
      if (out[cid]) continue;
      out[cid] = true;
      collectDescendants(map, cid, out);
    }
  }

  // Remove an element, its descendants, dangling children references and
  // anchor element_ids references (cascade, mirroring FigDoc semantics).
  function removeCascade(doc, id) {
    var F = figdoc();
    var doomed = Object.create(null);
    doomed[id] = true;
    var desc = F.descendants(doc, id, { includeSelf: false }) || [];
    for (var i = 0; i < desc.length; i++) doomed[desc[i].id] = true;
    var stranded = [];
    doc.elements.forEach(function (el) {
      if (!el || el.type !== "connector" || doomed[el.id] || !el.relation) return;
      var diagramId = el.diagramId || el.diagram_id;
      var missing = [el.relation.source, el.relation.target].some(function (ref) {
        if (doomed[ref]) return true;
        return doc.elements.some(function (node) {
          return node && node.type === "group" && node.diagramNodeId === ref &&
            (node.diagramId || node.diagram_id) === diagramId && doomed[node.id];
        });
      });
      if (!missing) return;
      stranded.push({ action: "remove_stranded_connector", connector_id: el.id,
        source: el.relation.source, target: el.relation.target, reason: "referenced node removed" });
      doomed[el.id] = true;
      if (typeof el.label_element_id === "string") doomed[el.label_element_id] = true;
    });
    if (stranded.length) {
      doc.meta = doc.meta || {};
      if (!Array.isArray(doc.meta.connector_audit)) doc.meta.connector_audit = [];
      doc.meta.connector_audit = doc.meta.connector_audit.concat(stranded);
    }
    var kept = [];
    for (var j = 0; j < doc.elements.length; j++) {
      if (!doomed[doc.elements[j].id]) kept.push(doc.elements[j]);
    }
    doc.elements = kept;
    for (var k = 0; k < doc.elements.length; k++) {
      var el = doc.elements[k];
      if (Array.isArray(el.children) && el.children.length) {
        el.children = el.children.filter(function (cid) { return !doomed[cid]; });
      }
    }
    var anchors = doc.anchors || [];
    for (var m = 0; m < anchors.length; m++) {
      if (Array.isArray(anchors[m].element_ids) && anchors[m].element_ids.length) {
        anchors[m].element_ids = anchors[m].element_ids.filter(function (cid) {
          return !doomed[cid];
        });
      }
    }
  }

  // ------------------------------------------------------------------
  // Target resolution
  // ------------------------------------------------------------------

  // targets item forms:
  //   "el-1"                 element id
  //   "@anchor-a"            anchor reference: its element_ids, or (when the
  //                          anchor has no element_ids) elements whose bbox
  //                          center falls inside the anchor bbox_mm
  //   {kind:"all"}           every element
  //   {kind:"type", type}    every element of that type
  // Returns a deduplicated list of element ids (input order preserved for
  // explicit ids, document order for selectors). Missing element ids are
  // passed through so that apply() can degrade to changed=false; missing
  // anchors contribute nothing.
  function resolveTargets(doc, targets) {
    assertDoc(doc);
    if (targets == null) return [];
    if (!Array.isArray(targets)) throw new Error("targets 必须是数组");
    var F = figdoc();
    var out = [];
    var seen = Object.create(null);
    function push(id) {
      if (id != null && !seen[id]) { seen[id] = true; out.push(id); }
    }
    for (var i = 0; i < targets.length; i++) {
      var t = targets[i];
      if (typeof t === "string") {
        if (t.charAt(0) === "@") {
          var anchor = findAnchor(doc, t.slice(1));
          if (!anchor) continue; // missing anchor: resolves to nothing
          var refIds = Array.isArray(anchor.element_ids) ? anchor.element_ids : [];
          if (refIds.length) {
            for (var j = 0; j < refIds.length; j++) {
              if (F.get(doc, refIds[j])) push(refIds[j]);
            }
          } else if (anchor.bbox_mm) {
            var bb = anchor.bbox_mm;
            var els = doc.elements || [];
            for (var k = 0; k < els.length; k++) {
              var b = F.bbox(doc, els[k].id, { recursive: true });
              if (!b) continue;
              var cx = b.x + b.w / 2, cy = b.y + b.h / 2;
              if (cx >= bb.x && cx <= bb.x + bb.w && cy >= bb.y && cy <= bb.y + bb.h) {
                push(els[k].id);
              }
            }
          }
        } else {
          push(t);
        }
      } else if (t && typeof t === "object") {
        if (t.kind === "all") {
          for (var m = 0; m < doc.elements.length; m++) push(doc.elements[m].id);
        } else if (t.kind === "type") {
          var typed = F.byType(doc, t.type) || [];
          for (var n = 0; n < typed.length; n++) push(typed[n].id);
        } else {
          throw new Error("无法识别的选择器: " + safeStr(t));
        }
      } else {
        throw new Error("无法识别的目标: " + safeStr(t));
      }
    }
    return out;
  }

  function anchorIdFromOp(op) {
    if (op.anchor && op.anchor.id) return op.anchor.id;
    if (op.id) return op.id;
    if (Array.isArray(op.targets)) {
      for (var i = 0; i < op.targets.length; i++) {
        var t = op.targets[i];
        if (typeof t === "string" && t.charAt(0) === "@") return t.slice(1);
      }
    }
    return null;
  }

  // ------------------------------------------------------------------
  // Op handlers (each mutates `work` and returns changed; except
  // opApplyJournal which returns {doc, changed})
  // ------------------------------------------------------------------

  function opMove(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var skip = new Set(ids);
    var any = false;
    for (var i = 0; i < ids.length; i++) {
      var el = getEl(doc, ids[i]);
      if (!el || !el.transform) continue;
      var dx, dy;
      if (op.x != null || op.y != null) {
        var nx = op.x != null ? op.x : el.transform.x;
        var ny = op.y != null ? op.y : el.transform.y;
        dx = nx - el.transform.x;
        dy = ny - el.transform.y;
      } else {
        dx = op.dx || 0;
        dy = op.dy || 0;
      }
      if (dx === 0 && dy === 0) continue;
      shiftRecursive(doc, el, dx, dy, skip);
      if (el.diagramNodeId) {
        el.layout_override = true;
        el.diagram_manual_layout = true;
        el.declared_transform = deepCopy(el.transform);
        doc.meta = doc.meta || {};
        var stored = doc.meta.diagrams && doc.meta.diagrams[el.diagramId];
        if (stored) {
          if (!stored.layout_overrides) stored.layout_overrides = {};
          stored.layout_overrides[el.diagramNodeId] = deepCopy(el.transform);
        }
      }
      any = true;
    }
    return any;
  }

  function opResize(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var any = false;
    for (var i = 0; i < ids.length; i++) {
      var el = getEl(doc, ids[i]);
      if (!el) continue;
      var t = el.transform;
      if (!t || typeof t !== "object") t = el.transform = { x: 0, y: 0, w: 0, h: 0 };
      if (op.w != null) { t.w = Math.max(0.1, op.w); any = true; }
      if (op.h != null) { t.h = Math.max(0.1, op.h); any = true; }
    }
    return any;
  }

  function opRotate(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var any = false;
    for (var i = 0; i < ids.length; i++) {
      var el = getEl(doc, ids[i]);
      if (!el) continue;
      var t = el.transform;
      if (!t || typeof t !== "object") t = el.transform = { x: 0, y: 0, w: 0, h: 0 };
      if (op.rotation != null) {
        t.rotation = op.rotation;
        any = true;
      } else if (typeof op.angle === "number") {
        t.rotation = (t.rotation || 0) + op.angle;
        any = true;
      }
    }
    return any;
  }

  function opSetText(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var any = false;
    for (var i = 0; i < ids.length; i++) {
      var el = getEl(doc, ids[i]);
      if (!el || el.type !== "text") continue; // set_text only applies to text
      el.text = op.text;
      any = true;
    }
    return any;
  }

  function opSetStyle(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var patch = op.style;
    var any = false;
    for (var i = 0; i < ids.length; i++) {
      var el = getEl(doc, ids[i]);
      if (!el) continue;
      el.style = Object.assign({}, el.style || {}, patch);
      any = true;
    }
    return any;
  }

  function opSetColor(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var any = false;
    for (var i = 0; i < ids.length; i++) {
      var el = getEl(doc, ids[i]);
      if (!el) continue;
      var st = el.style = Object.assign({}, el.style || {});
      if (op.color !== undefined) { st.fill = op.color; any = true; }
      if (op.stroke !== undefined) { st.stroke = op.stroke; any = true; }
    }
    return any;
  }

  function opAddElement(doc, op) {
    var src = op.element;
    if (!src || typeof src !== "object" || Array.isArray(src)) {
      throw new Error("add_element 缺少 element 对象");
    }
    if (!src.type || ELEMENT_TYPES.indexOf(src.type) < 0) {
      throw new Error("add_element 的元素类型非法: " + safeStr(src.type));
    }
    var el = deepCopy(src);
    el.id = el.id || op.id || figdoc().uid("el");
    op.element.id = el.id; // history/replay must retain the first normalized id
    if (!ID_PATTERN.test(el.id)) throw new Error("元素 id 含非法字符: " + el.id);
    if (getEl(doc, el.id)) throw new Error("元素 id 已存在: " + el.id);
    if (findAnchor(doc, el.id)) throw new Error("元素 id 与锚点 id 冲突: " + el.id);
    if (el.parent_id != null) {
      var parent = getEl(doc, el.parent_id);
      if (!parent) throw new Error("父元素不存在: " + el.parent_id);
      if (parent.type !== "group" && parent.type !== "panel") {
        throw new Error("父元素必须是 group 或 panel: " + el.parent_id);
      }
    }
    if (!el.transform || typeof el.transform !== "object") {
      throw new Error("add_element 的元素缺少 transform");
    }
    if (op.record_source === true) {
      var source = el.type === "chart" && el.chart && el.chart.data && el.chart.data.source_info;
      if (!source || typeof source !== "object" || Array.isArray(source)) {
        throw new Error("记录图表来源需要 chart.data.source_info 对象");
      }
      var meta = doc.meta = doc.meta || {};
      if (!Array.isArray(meta.data_sources)) meta.data_sources = [];
      meta.data_sources.push(deepCopy(source));
      meta.source_info = deepCopy(source);
    }
    if (el.z == null) el.z = maxZOf(doc) + 1;
    doc.elements.push(el);
    if (el.parent_id != null) {
      var p = getEl(doc, el.parent_id);
      if (p) {
        if (!Array.isArray(p.children)) p.children = [];
        if (p.children.indexOf(el.id) < 0) p.children.push(el.id);
      }
    }
    return true;
  }

  function opDelete(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var any = false;
    for (var i = 0; i < ids.length; i++) {
      if (!getEl(doc, ids[i])) continue;
      removeCascade(doc, ids[i]);
      any = true;
    }
    return any;
  }

  function opGroup(doc, op, ctx) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var F = figdoc();
    // Drop ids that live inside another target: they follow their parent.
    var keep = ids.filter(function (id) {
      var anc = F.ancestors(doc, id) || [];
      var ancIds = anc.map(function (a) { return a.id; });
      return !ids.some(function (other) {
        return other !== id && ancIds.indexOf(other) >= 0;
      });
    });
    if (!keep.length) return false;
    if (ctx.replay && !op.id) {
      throw new Error("旧分组记录缺少 group id，无法精确恢复组及其后续操作");
    }
    var groupId = op.id || F.uid("group");
    if (!ID_PATTERN.test(groupId)) throw new Error("元素 id 含非法字符: " + groupId);
    if (getEl(doc, groupId)) throw new Error("元素 id 已存在: " + groupId);
    if (findAnchor(doc, groupId)) throw new Error("元素 id 与锚点 id 冲突: " + groupId);
    var members = keep.map(function (id) { return getEl(doc, id); })
      .filter(Boolean)
      .sort(function (a, b) { return (a.z || 0) - (b.z || 0); }); // stable: ties keep doc order
    if (!members.length) return false;
    var bb = null;
    for (var i = 0; i < members.length; i++) {
      var b = F.bbox(doc, members[i].id, { recursive: true });
      bb = bb ? unionBbox(bb, b) : { x: b.x, y: b.y, w: b.w, h: b.h };
    }
    var parents = members.map(function (m) { return m.parent_id || null; });
    var commonParent = parents.every(function (p) { return p === parents[0]; }) ? parents[0] : null;
    var maxZ = 0;
    for (var j = 0; j < members.length; j++) if ((members[j].z || 0) > maxZ) maxZ = members[j].z || 0;
    var group = {
      id: groupId,
      type: "group",
      transform: { x: bb.x, y: bb.y, w: bb.w, h: bb.h, rotation: 0 },
      children: members.map(function (m) { return m.id; }),
      z: maxZ + 1,
      parent_id: commonParent,
      style: {}
    };
    op.id = groupId; // Subsequent edits address this group by its original id.
    doc.elements.push(group);
    if (commonParent) {
      var p = getEl(doc, commonParent);
      if (p) {
        if (!Array.isArray(p.children)) p.children = [];
        p.children.push(groupId);
      }
    }
    for (var k = 0; k < members.length; k++) {
      var m = members[k];
      if (m.parent_id && m.parent_id !== groupId) {
        var old = getEl(doc, m.parent_id);
        if (old && Array.isArray(old.children)) {
          old.children = old.children.filter(function (cid) { return cid !== m.id; });
        }
      }
      m.parent_id = groupId;
    }
    return true;
  }

  function opUngroup(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var any = false;
    for (var i = 0; i < ids.length; i++) {
      var el = getEl(doc, ids[i]);
      if (!el || (el.type !== "group" && el.type !== "panel")) continue;
      var grandParentId = el.parent_id || null;
      var kids = Array.isArray(el.children) ? el.children.slice() : [];
      for (var j = 0; j < kids.length; j++) {
        var child = getEl(doc, kids[j]);
        if (!child) continue;
        // Panel-relative children must be converted to world mm coordinates.
        if (child.style && child.style.panelRelative === true && el.type === "panel") {
          var inner = panelInnerRect(el);
          var t = child.transform || (child.transform = { x: 0, y: 0, w: 0, h: 0 });
          child.transform = {
            x: inner.x + t.x * inner.w,
            y: inner.y + t.y * inner.h,
            w: t.w * inner.w,
            h: t.h * inner.h,
            rotation: t.rotation || 0
          };
          child.style = Object.assign({}, child.style);
          child.style.panelRelative = false;
        }
        child.parent_id = grandParentId;
        if (grandParentId) {
          var gp = getEl(doc, grandParentId);
          if (gp) {
            if (!Array.isArray(gp.children)) gp.children = [];
            if (gp.children.indexOf(child.id) < 0) gp.children.push(child.id);
          }
        }
      }
      doc.elements = doc.elements.filter(function (e) { return e.id !== el.id; });
      if (grandParentId) {
        var p = getEl(doc, grandParentId);
        if (p && Array.isArray(p.children)) {
          p.children = p.children.filter(function (cid) { return cid !== el.id; });
        }
      }
      var anchors = doc.anchors || [];
      for (var m = 0; m < anchors.length; m++) {
        if (Array.isArray(anchors[m].element_ids)) {
          anchors[m].element_ids = anchors[m].element_ids.filter(function (cid) {
            return cid !== el.id;
          });
        }
      }
      any = true;
    }
    return any;
  }

  function opAlign(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var F = figdoc();
    var rects = [];
    for (var i = 0; i < ids.length; i++) {
      if (!getEl(doc, ids[i])) continue;
      rects.push({ id: ids[i], bb: F.bbox(doc, ids[i], { recursive: true }) });
    }
    if (!rects.length) return false;
    var target;
    if (rects.length === 1) {
      // A single target aligns to the canvas.
      target = { x: 0, y: 0, w: doc.canvas.width_mm, h: doc.canvas.height_mm };
    } else {
      target = rects[0].bb;
      for (var j = 1; j < rects.length; j++) target = unionBbox(target, rects[j].bb);
    }
    var skip = new Set(ids);
    var any = false;
    for (var k = 0; k < rects.length; k++) {
      var r = rects[k];
      var dx = 0, dy = 0;
      switch (op.mode) {
        case "left": dx = target.x - r.bb.x; break;
        case "center": dx = (target.x + target.w / 2) - (r.bb.x + r.bb.w / 2); break;
        case "right": dx = (target.x + target.w) - (r.bb.x + r.bb.w); break;
        case "top": dy = target.y - r.bb.y; break;
        case "middle": dy = (target.y + target.h / 2) - (r.bb.y + r.bb.h / 2); break;
        case "bottom": dy = (target.y + target.h) - (r.bb.y + r.bb.h); break;
      }
      if (dx === 0 && dy === 0) continue;
      var el = getEl(doc, r.id);
      if (!el) continue;
      shiftRecursive(doc, el, dx, dy, skip);
      any = true;
    }
    return any;
  }

  function opDistribute(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (ids.length < 3) return false; // takes effect with 3+ targets only
    var F = figdoc();
    var vertical = op.orientation === "vertical";
    var key = vertical ? "y" : "x";
    var sizeKey = vertical ? "h" : "w";
    var items = [];
    for (var i = 0; i < ids.length; i++) {
      if (!getEl(doc, ids[i])) continue;
      items.push({ id: ids[i], bb: F.bbox(doc, ids[i], { recursive: true }) });
    }
    if (items.length < 3) return false;
    items.sort(function (a, b) { return a.bb[key] - b.bb[key]; });
    var first = items[0], last = items[items.length - 1];
    var span = (last.bb[key] + last.bb[sizeKey]) - first.bb[key];
    var sum = 0;
    for (var j = 0; j < items.length; j++) sum += items[j].bb[sizeKey];
    var gap = (span - sum) / (items.length - 1);
    var skip = new Set(ids);
    var any = false;
    var cursor = first.bb[key] + first.bb[sizeKey];
    for (var k = 1; k < items.length - 1; k++) {
      var desired = cursor + gap;
      var delta = desired - items[k].bb[key];
      if (delta !== 0) {
        var el = getEl(doc, items[k].id);
        if (el) {
          if (vertical) shiftRecursive(doc, el, 0, delta, skip);
          else shiftRecursive(doc, el, delta, 0, skip);
          any = true;
        }
      }
      cursor = desired + items[k].bb[sizeKey];
    }
    return any;
  }

  function opZOrder(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var any = false;
    for (var i = 0; i < ids.length; i++) {
      var el = getEl(doc, ids[i]);
      if (!el) continue;
      var oldZ = el.z || 0;
      if (op.to === "front") {
        var nz = maxZOf(doc, el.id) + 1;
        if (nz !== oldZ) { el.z = nz; any = true; }
      } else if (op.to === "back") {
        var bz = minZOf(doc, el.id) - 1;
        if (bz !== oldZ) { el.z = bz; any = true; }
      } else {
        var dir = op.to === "forward" ? 1 : -1;
        var cands = [];
        for (var j = 0; j < doc.elements.length; j++) {
          var other = doc.elements[j];
          if (other.id === el.id) continue;
          var oz = other.z || 0;
          if (dir === 1 ? oz > oldZ : oz < oldZ) cands.push(other);
        }
        if (!cands.length) continue; // already at the edge
        var best = dir === 1 ? Infinity : -Infinity;
        for (var k = 0; k < cands.length; k++) {
          var cz = cands[k].z || 0;
          if (dir === 1 ? cz < best : cz > best) best = cz;
        }
        var swap = null;
        for (var m = 0; m < doc.elements.length; m++) {
          if (doc.elements[m] !== el && (doc.elements[m].z || 0) === best) { swap = doc.elements[m]; break; }
        }
        el.z = best;
        if (swap) swap.z = oldZ;
        any = true;
      }
    }
    return any;
  }

  function opAddAnchor(doc, op) {
    var a = op.anchor ? deepCopy(op.anchor) : {};
    a.id = a.id || op.id || figdoc().uid("anchor");
    if (findAnchor(doc, a.id)) throw new Error("锚点 id 已存在: " + a.id);
    var W = doc.canvas.width_mm, H = doc.canvas.height_mm;
    if (!a.bbox_mm && a.bbox_norm) {
      a.bbox_mm = {
        x: a.bbox_norm.x * W, y: a.bbox_norm.y * H,
        w: a.bbox_norm.w * W, h: a.bbox_norm.h * H
      };
    } else if (!a.bbox_norm && a.bbox_mm) {
      a.bbox_norm = {
        x: a.bbox_mm.x / W, y: a.bbox_mm.y / H,
        w: a.bbox_mm.w / W, h: a.bbox_mm.h / H
      };
    } else if (!a.bbox_mm && !a.bbox_norm) {
      throw new Error("add_anchor 需要 bbox_mm 或 bbox_norm");
    }
    if (!Array.isArray(doc.anchors)) doc.anchors = [];
    doc.anchors.push(a);
    return true;
  }

  function opRemoveAnchor(doc, op) {
    var aid = anchorIdFromOp(op);
    if (!aid) return false;
    var list = doc.anchors || [];
    for (var i = 0; i < list.length; i++) {
      if (list[i].id === aid) {
        list.splice(i, 1);
        return true;
      }
    }
    return false;
  }

  function opUpdateAnchor(doc, op) {
    var aid = anchorIdFromOp(op);
    if (!aid) return false;
    var a = findAnchor(doc, aid);
    if (!a) return false;
    var patch = op.anchor || {};
    var touchedBboxNorm = false, touchedBboxMm = false;
    for (var key in patch) {
      if (!Object.prototype.hasOwnProperty.call(patch, key)) continue;
      if (key === "id") continue;
      a[key] = deepCopy(patch[key]);
      if (key === "bbox_norm") touchedBboxNorm = true;
      if (key === "bbox_mm") touchedBboxMm = true;
    }
    // Keep the two bbox representations consistent after a partial update.
    var W = doc.canvas.width_mm, H = doc.canvas.height_mm;
    if (touchedBboxNorm && !touchedBboxMm && a.bbox_norm) {
      a.bbox_mm = {
        x: a.bbox_norm.x * W, y: a.bbox_norm.y * H,
        w: a.bbox_norm.w * W, h: a.bbox_norm.h * H
      };
    } else if (touchedBboxMm && !touchedBboxNorm && a.bbox_mm) {
      a.bbox_norm = {
        x: a.bbox_mm.x / W, y: a.bbox_mm.y / H,
        w: a.bbox_mm.w / W, h: a.bbox_mm.h / H
      };
    }
    return true;
  }

  function templateApplicability(templateId) {
    var GP = global.FigPresets;
    if (!GP || typeof GP.validateTemplateCapability !== "function") {
      return { ok: false, errors: ["FigPresets 模板能力注册未加载，拒绝应用模板"], capability: null };
    }
    try {
      var verdict = GP.validateTemplateCapability(templateId);
      if (!verdict || typeof verdict.ok !== "boolean" || !Array.isArray(verdict.errors)) {
        return { ok: false, errors: ["模板能力注册返回无效结果，拒绝应用模板"], capability: null };
      }
      return verdict;
    } catch (e) {
      return { ok: false, errors: ["模板能力校验失败：" + e.message], capability: null };
    }
  }

  function materializedTemplate(op) {
    var mat = op.materialized_template;
    if (mat === undefined || mat === null) return null;
    if (typeof mat !== "object" || Array.isArray(mat) || !Array.isArray(mat.elements) ||
        !mat.elements.length) {
      throw new Error("materialized_template 必须包含非空 elements 数组");
    }
    if (mat.template_id !== op.template_id) {
      throw new Error("materialized_template.template_id 与 apply_template.template_id 不一致");
    }
    var seen = Object.create(null);
    for (var i = 0; i < mat.elements.length; i++) {
      var el = mat.elements[i];
      if (!el || typeof el !== "object" || Array.isArray(el) ||
          typeof el.id !== "string" || !ID_PATTERN.test(el.id)) {
        throw new Error("materialized_template.elements[" + i + "] 缺少合法 id");
      }
      if (seen[el.id]) throw new Error("materialized_template 含重复元素 id: " + el.id);
      seen[el.id] = true;
      if (!el.type || ELEMENT_TYPES.indexOf(el.type) < 0 ||
          !el.transform || typeof el.transform !== "object" || Array.isArray(el.transform)) {
        throw new Error("materialized_template.elements[" + i + "] 的类型或 transform 非法");
      }
    }
    return mat;
  }

  function opApplyTemplate(doc, op, ctx) {
    var applicability = templateApplicability(op.template_id);
    if (!applicability.ok) {
      throw new Error("模板不可应用，当前文档保持不变：" + applicability.errors.join("；"));
    }
    var mat = materializedTemplate(op);
    if (!mat && ctx && ctx.replay === true) {
      throw new Error("旧历史中的 apply_template 缺少 materialized_template 物化结果，无法确定性重放；请重新应用模板生成兼容历史");
    }
    if (!mat) {
      var GP = global.FigPresets;
      if (!GP || typeof GP.template !== "function" || typeof GP.templateFromStats !== "function") {
        throw new Error("FigPresets 未加载，无法应用模板");
      }
      var tpl = GP.template(op.template_id);
      if (!tpl) throw new Error("模板不存在: " + op.template_id);
      if (op.data !== undefined && op.data !== null &&
          (typeof op.data !== "object" || Array.isArray(op.data) ||
           !Array.isArray(op.data.columns) || !Array.isArray(op.data.rows))) {
        throw new Error("apply_template.data 需要 {columns, rows} 或 null");
      }
      if (op.options !== undefined && op.options !== null &&
          (typeof op.options !== "object" || Array.isArray(op.options))) {
        throw new Error("apply_template.options 必须是对象或 null");
      }
      // H2：op.options 未给 canvas 且模板非 diagram 类时，按当前文档画布排版；
      // 不改写 op.options 本身，物化结果照旧存 op.materialized_template，重放不受影响。
      var builtOpts = op.options || {};
      if (builtOpts.canvas == null && tpl.category !== "diagram" &&
          doc && doc.canvas &&
          typeof doc.canvas.width_mm === "number" && doc.canvas.width_mm > 0 &&
          typeof doc.canvas.height_mm === "number" && doc.canvas.height_mm > 0) {
        builtOpts = Object.assign({}, builtOpts, {
          canvas: { width_mm: doc.canvas.width_mm, height_mm: doc.canvas.height_mm }
        });
      }
      var built = GP.templateFromStats(op.template_id, op.data == null ? null : op.data,
        builtOpts);
      op.materialized_template = {
        template_id: tpl.id,
        template_name: tpl.name,
        elements: deepCopy(built.elements)
      };
      if (built.diagram_meta) {
        op.materialized_template.diagram_id = built.diagram_meta.contract.id;
        op.materialized_template.diagram_meta = deepCopy(built.diagram_meta);
      }
      mat = op.materialized_template;
    }
    // History replay clones the exact first materialization. It never calls a
    // generator or issues new ids, even if the template library has changed.
    doc.elements = deepCopy(mat.elements);
    doc.meta = doc.meta || {};
    doc.meta.template_id = mat.template_id;
    doc.meta.template_name = mat.template_name !== undefined ? mat.template_name : null;
    if (mat.diagram_meta && mat.diagram_id) {
      if (!doc.meta.diagrams || typeof doc.meta.diagrams !== "object" || Array.isArray(doc.meta.diagrams)) doc.meta.diagrams = {};
      doc.meta.diagrams[mat.diagram_id] = deepCopy(mat.diagram_meta);
    }
    var ids = doc.elements.map(function (el) { return el.id; });
    (doc.anchors || []).forEach(function (anchor) {
      if (Array.isArray(anchor.element_ids)) {
        anchor.element_ids = anchor.element_ids.filter(function (id) { return ids.indexOf(id) >= 0; });
      }
    });
    return true;
  }

  function modeFontSize(doc) {
    var counts = Object.create(null);
    var best = null, bestN = 0;
    for (var i = 0; i < doc.elements.length; i++) {
      var el = doc.elements[i];
      if (el.type !== "text" || !el.style || el.style.fontSizePt == null) continue;
      var v = el.style.fontSizePt;
      counts[v] = (counts[v] || 0) + 1;
      if (counts[v] > bestN) { bestN = counts[v]; best = v; }
    }
    return best;
  }

  function opApplyJournal(doc, op, ctx) {
    var GP = global.FigPresets;
    if (!GP || typeof GP.journal !== "function") {
      throw new Error("FigPresets 未加载，无法套用期刊预设");
    }
    var preset = GP.journal(op.journal_preset_id);
    if (!preset) throw new Error("期刊预设不存在: " + op.journal_preset_id);
    if (preset.width_mm != null) doc.canvas.width_mm = preset.width_mm;
    if (preset.height_mm != null) doc.canvas.height_mm = preset.height_mm;
    doc.canvas.journal_preset_id = preset.id;
    // Scale text font sizes: ratio = preset base / current user base.
    var fromPt = (doc.meta && doc.meta.base_font_pt != null) ? doc.meta.base_font_pt : modeFontSize(doc);
    if (fromPt != null && preset.base_font_pt != null && fromPt !== preset.base_font_pt) {
      if (typeof GP.scaleFonts === "function") {
        doc = GP.scaleFonts(doc, fromPt, preset.base_font_pt);
      } else {
        var ratio = preset.base_font_pt / fromPt;
        for (var i = 0; i < doc.elements.length; i++) {
          var el = doc.elements[i];
          if (el.type === "text" && el.style && el.style.fontSizePt != null) {
            el.style.fontSizePt = el.style.fontSizePt * ratio;
          }
        }
      }
    }
    doc.meta = doc.meta || {};
    doc.meta.journal_preset_id = preset.id;
    doc.meta.base_font_pt = preset.base_font_pt;
    return { doc: doc, changed: true };
  }

  // Neutral colors (white / transparent / black stroke / gray) never take
  // part in recoloring, mirroring FigPalette.isNeutral.
  function isRecolorable(color, GP) {
    if (color == null) return false;
    if (typeof color !== "string") return false;
    var c = color.trim();
    if (!c || c.toLowerCase() === "none") return false;
    if (GP && typeof GP.isNeutral === "function") return !GP.isNeutral(c);
    var up = c.toUpperCase();
    return up !== "#FFF" && up !== "#FFFFFF" && up !== "#000" && up !== "#000000" && up !== "#808080";
  }

  function normHex(color, GP) {
    if (GP && typeof GP.hexToRgb === "function" && typeof GP.rgbToHex === "function") {
      try { return GP.rgbToHex(GP.hexToRgb(color)); } catch (e) { /* fall through */ }
    }
    return String(color).trim().toUpperCase();
  }

  function opRecolor(doc, op) {
    var GP = global.FigPalette;
    if (!GP || typeof GP.get !== "function") {
      throw new Error("FigPalette 未加载，无法应用配色");
    }
    var pal = GP.get(op.palette_id);
    if (!pal) throw new Error("配色不存在: " + op.palette_id);
    var colors = (typeof GP.colors === "function" ? GP.colors(op.palette_id) : null) || pal.colors || [];
    if (!colors.length) throw new Error("配色为空: " + op.palette_id);
    var strategy = op.recolor_strategy || "byHue";

    // Collect distinct colors in first-appearance order (fill first, then
    // stroke, scanning elements in document order).
    var entries = [];
    var byNorm = Object.create(null);
    for (var i = 0; i < doc.elements.length; i++) {
      var st = doc.elements[i].style;
      if (!st) continue;
      var channels = ["fill", "stroke"];
      for (var c = 0; c < channels.length; c++) {
        var color = st[channels[c]];
        if (!isRecolorable(color, GP)) continue;
        var norm = normHex(color, GP);
        var ent = byNorm[norm];
        if (!ent) {
          ent = { norm: norm, refs: [] };
          byNorm[norm] = ent;
          entries.push(ent);
        }
        ent.refs.push({ el: doc.elements[i], key: channels[c] });
      }
    }

    // byOrder: appearance order pairs the palette in order.
    // byHue: appearance order is hue-sorted first, then paired in order.
    // byRole: elements whose style.role / role hits the palette roles map
    //         take that color; everything else falls back to byHue.
    var seq = entries.slice();
    if (strategy === "byHue" || strategy === "byRole") {
      var sorted;
      if (typeof GP.sortByHue === "function") {
        sorted = GP.sortByHue(entries.map(function (e) { return e.norm; }));
      } else {
        sorted = entries.map(function (e) { return e.norm; });
      }
      var order = Object.create(null);
      for (var s = 0; s < sorted.length; s++) order[sorted[s]] = s;
      seq.sort(function (a, b) { return (order[a.norm] || 0) - (order[b.norm] || 0); });
    }
    var mapping = Object.create(null);
    for (var m = 0; m < seq.length; m++) mapping[seq[m].norm] = colors[m % colors.length];

    for (var n = 0; n < doc.elements.length; n++) {
      var el = doc.elements[n];
      if (el.chart) el.chart.paletteId = op.palette_id;
      if (!el.style) continue;
      var role = el.style.role !== undefined ? el.style.role : el.role;
      if (strategy === "byRole" && role != null && typeof GP.roleColor === "function") {
        var rc = GP.roleColor(op.palette_id, role);
        if (rc && isRecolorable(el.style.fill, GP)) {
          el.style.fill = rc;
          continue;
        }
      }
      for (var d = 0; d < 2; d++) {
        var key = d === 0 ? "fill" : "stroke";
        var cur = el.style[key];
        if (!isRecolorable(cur, GP)) continue;
        var nc = mapping[normHex(cur, GP)];
        if (nc) el.style[key] = nc;
      }
    }
    doc.meta = doc.meta || {};
    doc.meta.palette_id = op.palette_id;
    return true;
  }

  // panelLayout.areas：与 panel.children 顺序对齐的跨格声明
  // [{col,row,colSpan,rowSpan}]（0 基、整数、cols×rows 界内、互不重叠）。
  // 长度可少于 children：其余子元素按行主序填剩余空位；也可多于
  // children（多余声明被忽略）。此处做防御性归一化——非法项直接跳过，
  // 严格校验由 validate 的 panelAreasError 负责（ops 层拒绝）。
  function normalizePanelAreas(raw, cols, rows) {
    if (!Array.isArray(raw)) return [];
    var out = [];
    var used = {};
    for (var i = 0; i < raw.length; i++) {
      var a = raw[i];
      if (!a || typeof a !== "object" || Array.isArray(a)) continue;
      var col = a.col, row = a.row, cs = a.colSpan, rs = a.rowSpan;
      if (typeof col !== "number" || typeof row !== "number" ||
          typeof cs !== "number" || typeof rs !== "number" ||
          !isFinite(col) || !isFinite(row) || !isFinite(cs) || !isFinite(rs)) continue;
      col = Math.floor(col); row = Math.floor(row);
      cs = Math.floor(cs); rs = Math.floor(rs);
      if (col < 0 || row < 0 || cs < 1 || rs < 1) continue;
      if (col + cs > cols || row + rs > rows) continue;
      var clash = false;
      for (var r = row; r < row + rs && !clash; r++) {
        for (var c = col; c < col + cs && !clash; c++) {
          if (used[c + "," + r]) clash = true;
        }
      }
      if (clash) continue;
      for (var r2 = row; r2 < row + rs; r2++) {
        for (var c2 = col; c2 < col + cs; c2++) used[c2 + "," + r2] = true;
      }
      out.push({ col: col, row: row, colSpan: cs, rowSpan: rs });
    }
    return out;
  }

  // 校验 panel.areas：返回 null 表示合法，否则返回中文错误串。
  function panelAreasError(areas, cols, rows) {
    if (areas === undefined || areas === null) return null;
    if (!Array.isArray(areas)) return "panel.areas 必须是数组";
    var used = {};
    for (var i = 0; i < areas.length; i++) {
      var a = areas[i];
      var tag = "panel.areas[" + i + "]";
      if (!a || typeof a !== "object" || Array.isArray(a)) {
        return tag + " 必须是 {col,row,colSpan,rowSpan} 对象";
      }
      var keys = ["col", "row", "colSpan", "rowSpan"];
      for (var k = 0; k < keys.length; k++) {
        var v = a[keys[k]];
        if (typeof v !== "number" || !isFinite(v) || Math.floor(v) !== v) {
          return tag + "." + keys[k] + " 必须是整数";
        }
      }
      if (a.col < 0 || a.row < 0 || a.colSpan < 1 || a.rowSpan < 1) {
        return tag + " 的 col/row 须 ≥0，colSpan/rowSpan 须 ≥1";
      }
      if (a.col + a.colSpan > cols || a.row + a.rowSpan > rows) {
        return tag + " 超出 " + cols + "×" + rows + " 网格";
      }
      for (var r = a.row; r < a.row + a.rowSpan; r++) {
        for (var c = a.col; c < a.col + a.colSpan; c++) {
          var key = c + "," + r;
          if (used[key]) return tag + " 与先前区域重叠（" + key + "）";
          used[key] = true;
        }
      }
    }
    return null;
  }

  function opPanelLayout(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var patch = Object.assign({}, op.panel || {});
    // order 是操作级字段（调整 children 顺序），不写进 panelLayout。
    var order = Array.isArray(patch.order) ? patch.order : null;
    delete patch.order;
    var any = false;
    for (var i = 0; i < ids.length; i++) {
      var el = getEl(doc, ids[i]);
      if (!el || el.type !== "panel") continue;
      el.panelLayout = Object.assign({}, el.panelLayout || {}, patch);
      if (order) {
        var kids = Array.isArray(el.children) ? el.children.slice() : [];
        var valid = {};
        kids.forEach(function (cid) { valid[cid] = true; });
        var head = [];
        var seen = {};
        order.forEach(function (cid) {
          if (typeof cid === "string" && valid[cid] && !seen[cid]) {
            seen[cid] = true;
            head.push(cid);
          }
        });
        el.children = head.concat(kids.filter(function (cid) { return !seen[cid]; }));
      }
      relayoutPanelChildren(doc, el);
      any = true;
    }
    return any;
  }

  // Rearrange the panel children on the cols x rows grid. Children flagged
  // style.panelRelative get normalized values (relative to the padded inner
  // area, 0..1); the others get absolute mm values.
  function relayoutPanelChildren(doc, panel) {
    var layout = panel.panelLayout || {};
    var cols = Math.max(1, layout.cols || 1);
    var rows = Math.max(1, layout.rows || 1);
    var gap = layout.gap_mm != null ? layout.gap_mm : 2;
    var pad = layout.padding_mm || 0;
    var t = panel.transform || { x: 0, y: 0, w: 0, h: 0 };
    var innerW = Math.max(0.1, t.w - 2 * pad);
    var legendH = layout.sharedLegend === true
      ? figdoc().SHARED_LEGEND_HEIGHT_MM : 0;
    var innerH = Math.max(0.1, t.h - 2 * pad - legendH);
    var cellW = Math.max(0.1, (innerW - (cols - 1) * gap) / cols);
    var cellH = Math.max(0.1, (innerH - (rows - 1) * gap) / rows);
    var kids = Array.isArray(panel.children) ? panel.children : [];
    // areas 跨格布局：声明过的子元素占据 {col,row,colSpan,rowSpan} 区域
    // （宽 = colSpan 格 + 之间 gap），未声明的按行主序填剩余空位。
    var areas = normalizePanelAreas(layout.areas, cols, rows);
    var occupied = {};
    function cellKey(c, r) { return c + "," + r; }
    function markCells(a) {
      for (var r = a.row; r < a.row + a.rowSpan; r++) {
        for (var c = a.col; c < a.col + a.colSpan; c++) occupied[cellKey(c, r)] = true;
      }
    }
    function cellsFree(a) {
      for (var r = a.row; r < a.row + a.rowSpan; r++) {
        for (var c = a.col; c < a.col + a.colSpan; c++) {
          if (occupied[cellKey(c, r)]) return false;
        }
      }
      return true;
    }
    function firstFreeCell() {
      for (var r = 0; r < rows; r++) {
        for (var c = 0; c < cols; c++) {
          if (!occupied[cellKey(c, r)]) return { col: c, row: r };
        }
      }
      return { col: 0, row: 0 };
    }
    var placements = new Array(kids.length);
    var ai = 0;
    for (var i = 0; i < kids.length; i++) {
      var a = null;
      while (ai < areas.length) {
        if (cellsFree(areas[ai])) { a = areas[ai]; ai++; break; }
        ai++;
      }
      if (a) {
        markCells(a);
        placements[i] = { col: a.col, row: a.row,
          colSpan: a.colSpan, rowSpan: a.rowSpan };
      } else {
        var fc = firstFreeCell();
        occupied[cellKey(fc.col, fc.row)] = true;
        placements[i] = { col: fc.col, row: fc.row, colSpan: 1, rowSpan: 1 };
      }
    }
    for (var j = 0; j < kids.length; j++) {
      var child = getEl(doc, kids[j]);
      if (!child) continue;
      var p = placements[j];
      var px = p.col * (cellW + gap);
      var pw = p.colSpan * cellW + (p.colSpan - 1) * gap;
      var py = p.row * (cellH + gap);
      var ph = p.rowSpan * cellH + (p.rowSpan - 1) * gap;
      var ct = child.transform || (child.transform = { x: 0, y: 0, w: 0, h: 0 });
      if (child.style && child.style.panelRelative === true) {
        ct.x = px / innerW;
        ct.y = py / innerH;
        ct.w = pw / innerW;
        ct.h = ph / innerH;
      } else {
        if (child.type === "group" && ct.w > 0 && ct.h > 0) {
          var contents = figdoc().descendants(doc, child.id, {includeSelf:false});
          figdoc().fitElements(contents, ct, {x:t.x + pad + px, y:t.y + pad + py, w:pw, h:ph});
        }
        ct.x = t.x + pad + px;
        ct.y = t.y + pad + py;
        ct.w = pw;
        ct.h = ph;
        if (child.type === "panel") relayoutPanelChildren(doc, child);
      }
    }
  }

  var CANVAS_FIELDS = ["width_mm", "height_mm", "dpi", "background", "color_mode",
                       "journal_preset_id", "bleed_mm"];

  function canvasPatchErrors(op) {
    var cv = op.canvas;
    if (!cv || typeof cv !== "object" || Array.isArray(cv) || !Object.keys(cv).length) {
      return ["set_canvas 需要非空 canvas 对象，请将尺寸放入 canvas.width_mm / canvas.height_mm"];
    }
    var errors = [];
    var unknown = Object.keys(cv).filter(function (k) { return CANVAS_FIELDS.indexOf(k) < 0; });
    if (unknown.length) {
      errors.push("set_canvas 未知字段 " + unknown.join(", ") + "，可用 " + CANVAS_FIELDS.join(", "));
    }
    ["width_mm", "height_mm", "dpi"].forEach(function (k) {
      if (cv[k] !== undefined && (!Number.isFinite(cv[k]) || cv[k] <= 0)) {
        errors.push("set_canvas 的 " + k + " 必须是大于 0 的数字");
      }
    });
    if (cv.bleed_mm !== undefined && (!Number.isFinite(cv.bleed_mm) || cv.bleed_mm < 0)) {
      errors.push("set_canvas 的 bleed_mm 必须是非负数字");
    }
    ["background", "color_mode", "journal_preset_id"].forEach(function (key) {
      if (cv[key] != null && typeof cv[key] !== "string") {
        errors.push("set_canvas 的 " + key + " 必须是字符串");
      }
    });
    return errors;
  }

  function opSetCanvas(doc, op, ctx) {
    var patch = op.canvas;
    // Historical operations may contain fields from a previous release.
    if (!ctx || !ctx.replay) {
      var errors = canvasPatchErrors(op);
      if (errors.length) throw new Error(errors.join("；"));
    }
    var keys = Object.keys(patch);
    for (var i = 0; i < keys.length; i++) {
      doc.canvas[keys[i]] = deepCopy(patch[keys[i]]);
    }
    return keys.length > 0;
  }

  function actorOf(source) {
    if (source === "ai" || source === "user") return source;
    return "system";
  }

  function opNote(doc, op, ctx) {
    var text = op.note != null ? op.note : op.reason;
    if (!Array.isArray(doc.meta.provenance)) doc.meta.provenance = [];
    doc.meta.provenance.push({
      ts: (ctx && ctx.ts) || nowIso(),
      actor: actorOf(ctx && ctx.source),
      action: "note",
      detail: text || ""
    });
    return true;
  }

  // R4：画布标题。写 doc.title（trim 后 1–120 字符），值不变时 no-op。
  function opSetDocTitle(doc, op) {
    var title = typeof op.title === "string" ? op.title.trim() : "";
    if (!title || title.length > 120) {
      throw new Error("set_doc_title 需要 1–120 字符的非空标题");
    }
    if (doc.title === title) return false;
    doc.title = title;
    return true;
  }

  // Persist the science contract. ONLY two things may change: the affected
  // charts' chart.statistics and doc.meta.scientific_contract (mirror of
  // statistics removed — chart.statistics is the single source of truth).
  // History / undo / snapshot replay stay intact because the op itself is
  // replayed verbatim by FigOps.ensureSnapshot. Statistics entries whose
  // element is missing/non-chart are skipped here (validate reports them);
  // this matches FigScience.applyContract's STATS_NOT_ATTACHED behavior.
  function opSetScientificContract(doc, op) {
    var norm = normalizeScientificContract(op.contract, doc);
    if (!norm.ok) {
      throw new Error("set_scientific_contract 校验失败：" + norm.errors.join("；"));
    }
    var before = currentScientificContract(doc);
    delete before.statistics;
    var contract = norm.contract;
    var stats = deepCopy(contract.statistics);
    delete contract.statistics; // 镜像不入 meta：chart.statistics 是唯一来源
    var contractChanged = !deepEq(before, contract);
    var changed = contractChanged;
    for (var i = 0; i < doc.elements.length; i++) {
      var el = doc.elements[i];
      if (!el || el.type !== "chart") continue;
      el.chart = el.chart || {};
      var hasNext = Object.prototype.hasOwnProperty.call(stats, el.id);
      var previous = el.chart.statistics && typeof el.chart.statistics === "object" &&
        !Array.isArray(el.chart.statistics) && Object.keys(el.chart.statistics).length
        ? el.chart.statistics : undefined;
      var next = hasNext ? stats[el.id] : undefined;
      if (deepEq(previous, next)) continue;
      if (hasNext) el.chart.statistics = deepCopy(next);
      else delete el.chart.statistics;
      changed = true;
    }
    if (contractChanged) {
      doc.meta = doc.meta || {};
      doc.meta.scientific_contract = contract;
    }
    return changed;
  }

  // ------------------------------------------------------------------
  // set_chart_properties — chartSpec 白名单补丁（表征参数编辑的唯一入口）
  // properties.axes 与既有 chart.axes 逐键合并；properties.characterization
  // 与 chart.characterization 逐键合并（数组字段整体替换，深拷贝），显式
  // null 清除表征块（回到通用渲染，可 undo）。永不修改 chartType 与
  // data.inline；补丁未引起实际变化时不记录变更。
  // ------------------------------------------------------------------

  function cpPatchAxes(current, patch) {
    var next = Object.assign({}, current || {});
    var keys = Object.keys(patch);
    for (var i = 0; i < keys.length; i++) {
      var k = keys[i];
      if (CP_AXES_KEYS.indexOf(k) < 0) continue; // 未知键由 validate 拦截
      var v = patch[k];
      if (v === undefined) continue;
      next[k] = typeof v === "object" ? deepCopy(v) : v;
    }
    return next;
  }

  function cpPatchCharacterization(current, patch) {
    var next = (current && typeof current === "object" && !Array.isArray(current))
      ? deepCopy(current) : {};
    var keys = Object.keys(patch);
    for (var i = 0; i < keys.length; i++) {
      var k = keys[i];
      if (CP_CHAR_KEYS.indexOf(k) < 0) continue;
      var v = patch[k];
      if (v === undefined) continue;
      next[k] = Array.isArray(v) ? deepCopy(v) : v;
    }
    return next;
  }

  // R4-HB：图表右轴（axes.y2）的系列名清单——宽表=ys 列名；长表=分组/颜色分组值
  function chartY2SeriesNames(cel) {
    var chart = (cel && cel.chart) || {};
    var type = chart.chartType;
    var mapping = chart.mapping || {};
    var inline = chart.data && chart.data.inline;
    var cols = (inline && Array.isArray(inline.columns)) ? inline.columns : [];
    var rows = (inline && Array.isArray(inline.rows)) ? inline.rows : [];
    if (type !== "line_multi" && type !== "scatter") return [];
    var ys = Array.isArray(mapping.ys)
      ? mapping.ys.filter(function (n) { return typeof n === "string" && n !== ""; }) : null;
    if (ys && ys.length >= 2) return ys.slice();
    var groupCol = type === "line_multi" ? mapping.group : mapping.color;
    if (typeof groupCol !== "string" || groupCol === "") return [];
    var at = cols.indexOf(groupCol);
    if (at < 0) return [];
    var seen = {}, vals = [];
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      if (!Array.isArray(row)) continue;
      var v = row[at];
      if (v === null || v === undefined || v === "") continue;
      v = String(v);
      if (!seen[v]) { seen[v] = true; vals.push(v); }
    }
    return vals;
  }

  function validateChartY2(cel, y2val, errors) {
    var chart = (cel && cel.chart) || {};
    var type = chart.chartType;
    if (type !== "line_multi" && type !== "scatter") {
      errors.push("目标 " + cel.id + " 的图表类型不支持右轴（仅 line_multi/scatter）");
      return;
    }
    var names = chartY2SeriesNames(cel);
    var seen = {}, rightCount = 0;
    for (var i = 0; i < y2val.series.length; i++) {
      var n = y2val.series[i];
      if (typeof n !== "string" || n === "") {
        errors.push("axes.y2.series 必须是非空字符串");
        return;
      }
      if (seen[n]) {
        errors.push("axes.y2.series 含重复系列名：" + n);
        return;
      }
      seen[n] = true;
      if (names.indexOf(n) < 0) {
        errors.push("目标 " + cel.id + " 的 axes.y2.series 引用了不存在的系列：「" + n + "」");
        return;
      }
      rightCount++;
    }
    if (names.length && rightCount >= names.length) {
      errors.push("目标 " + cel.id + " 的 axes.y2 不能把所有系列都放到右轴（至少保留 1 个在左轴）");
      return;
    }
    if (y2val.min != null && y2val.max != null && !(y2val.min < y2val.max)) {
      errors.push("axes.y2.min 必须小于 axes.y2.max");
    }
  }

  // R6：chart 级标注数组校验。references≤8组/组≤200位；bands≤20；
  // significance≤30；letters 为 {键: 短字符串}。数值一律用户填写，
  // 渲染器不计算不推断。
  function isNumOrNull(v) { return v === null || (typeof v === "number" && isFinite(v)); }
  function validateChartExtras(cp, errors) {
    if (cp.references !== undefined && cp.references !== null) {
      var refs = cp.references;
      if (!Array.isArray(refs) || refs.length > 8) {
        errors.push("references 必须是 ≤8 组的数组");
      } else {
        refs.forEach(function (r, i) {
          var w = "references[" + i + "]";
          if (!r || typeof r !== "object" || Array.isArray(r)) { errors.push(w + " 必须是对象"); return; }
          if (typeof r.label !== "string" || !r.label) errors.push(w + ".label 必须是非空字符串");
          if (r.source !== undefined && r.source !== null && typeof r.source !== "string") errors.push(w + ".source 必须是字符串");
          if (r.color !== undefined && r.color !== null && !isHexColor(r.color)) errors.push(w + ".color 必须是 #hex");
          if (["sticks", "lines"].indexOf(r.style) < 0) errors.push(w + ".style 必须是 sticks/lines");
          if (!Array.isArray(r.positions) || !r.positions.length || r.positions.length > 200 ||
              r.positions.some(function (p) { return typeof p !== "number" || !isFinite(p); })) {
            errors.push(w + ".positions 必须是 1–200 个数字的数组");
          }
          if (r.heights !== undefined && r.heights !== null) {
            if (!Array.isArray(r.heights) || r.heights.length !== (r.positions || []).length ||
                r.heights.some(function (h) { return typeof h !== "number" || !(h >= 0 && h <= 1); })) {
              errors.push(w + ".heights 长度须等于 positions 且每项为 0–1 的数字");
            }
          }
        });
      }
    }
    if (cp.bands !== undefined && cp.bands !== null) {
      var bands = cp.bands;
      if (!Array.isArray(bands) || bands.length > 20) {
        errors.push("bands 必须是 ≤20 项的数组");
      } else {
        bands.forEach(function (b, i) {
          var w = "bands[" + i + "]";
          if (!b || typeof b !== "object" || Array.isArray(b)) { errors.push(w + " 必须是对象"); return; }
          if (typeof b.x0 !== "number" || !isFinite(b.x0) || typeof b.x1 !== "number" || !isFinite(b.x1)) {
            errors.push(w + " 的 x0/x1 必须是数字");
          }
          if (b.color !== undefined && b.color !== null && !isHexColor(b.color)) errors.push(w + ".color 必须是 #hex");
          if (b.opacity !== undefined && b.opacity !== null &&
              (typeof b.opacity !== "number" || !(b.opacity >= 0 && b.opacity <= 1))) {
            errors.push(w + ".opacity 必须是 0–1 的数字");
          }
          if (b.label !== undefined && b.label !== null && typeof b.label !== "string") errors.push(w + ".label 必须是字符串");
        });
      }
    }
    if (cp.significance !== undefined && cp.significance !== null) {
      var sigs = cp.significance;
      if (!Array.isArray(sigs) || sigs.length > 30) {
        errors.push("significance 必须是 ≤30 项的数组");
      } else {
        sigs.forEach(function (s, i) {
          var w = "significance[" + i + "]";
          if (!s || typeof s !== "object" || Array.isArray(s)) { errors.push(w + " 必须是对象"); return; }
          if (typeof s.a !== "string" || !s.a) errors.push(w + ".a 必须是非空类别名");
          if (typeof s.b !== "string" || !s.b) errors.push(w + ".b 必须是非空类别名");
          if (typeof s.label !== "string" || !s.label) errors.push(w + ".label 必须是非空字符串（显著性符号由用户填写）");
          if (s.group !== undefined && s.group !== null && typeof s.group !== "string") errors.push(w + ".group 必须是字符串");
        });
      }
    }
    if (cp.letters !== undefined && cp.letters !== null) {
      var lt = cp.letters;
      if (typeof lt !== "object" || Array.isArray(lt)) {
        errors.push("letters 必须是 {类别或 类别|分组: 字母} 对象");
      } else {
        Object.keys(lt).forEach(function (k) {
          if (typeof lt[k] !== "string" || !lt[k] || lt[k].length > 4) {
            errors.push("letters[" + safeStr(k) + "] 必须是 1–4 字符的字母/标注");
          }
        });
      }
    }
  }

  // chart 级标注的类别存在性校验（significance/letters 需命中真实类别）
  function chartCatLabels(cel) {
    var chart = (cel && cel.chart) || {};
    var inline = chart.data && chart.data.inline;
    var cols = (inline && Array.isArray(inline.columns)) ? inline.columns : [];
    var rows = (inline && Array.isArray(inline.rows)) ? inline.rows : [];
    var mapping = chart.mapping || {};
    var xi = cols.indexOf(mapping.x);
    if (xi < 0) return { cats: [], groups: [] };
    var seen = {}, cats = [], gseen = {}, groups = [];
    var gi = mapping.group ? cols.indexOf(mapping.group) : -1;
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      if (!Array.isArray(row)) continue;
      var v = row[xi];
      if (v === null || v === undefined || v === "") continue;
      v = String(v);
      if (!seen[v]) { seen[v] = true; cats.push(v); }
      if (gi >= 0) {
        var g = row[gi];
        if (g !== null && g !== undefined && g !== "") {
          g = String(g);
          if (!gseen[g]) { gseen[g] = true; groups.push(g); }
        }
      }
    }
    return { cats: cats, groups: groups };
  }

  function validateChartExtrasTargets(doc, op, errors) {
    if (op.properties.significance === undefined && op.properties.letters === undefined &&
        op.properties.references === undefined && op.properties.bands === undefined) return;
    var ids;
    try { ids = resolveTargets(doc, op.targets); } catch (e) { return; }
    for (var i = 0; i < ids.length; i++) {
      var cel = getEl(doc, ids[i]);
      if (!cel || cel.type !== "chart") continue;
      var type = cel.chart && cel.chart.chartType;
      if (op.properties.significance !== undefined && op.properties.significance !== null) {
        // violin/dotplot 当前无本地渲染器（unsupported-preview），但字段契约
        // 与 bar/bar_grouped/box 一致，先放行避免模板数据被拒。
        if (["bar", "bar_grouped", "box", "violin", "dotplot"].indexOf(type) < 0) {
          errors.push("目标 " + cel.id + " 的图表类型不支持显著性括号（bar/bar_grouped/box/violin/dotplot）");
        } else {
          var lc = chartCatLabels(cel);
          op.properties.significance.forEach(function (s, si) {
            if (!s || typeof s !== "object") return;
            if (lc.cats.indexOf(String(s.a)) < 0) errors.push("significance[" + si + "].a 类别不存在：「" + s.a + "」");
            if (lc.cats.indexOf(String(s.b)) < 0) errors.push("significance[" + si + "].b 类别不存在：「" + s.b + "」");
            if (s.group != null && lc.groups.length && lc.groups.indexOf(String(s.group)) < 0) {
              errors.push("significance[" + si + "].group 分组值不存在：「" + s.group + "」");
            }
          });
        }
      }
      if (op.properties.letters !== undefined && op.properties.letters !== null &&
          typeof op.properties.letters === "object") {
        var lc2 = chartCatLabels(cel);
        Object.keys(op.properties.letters).forEach(function (k) {
          var parts = String(k).split("|");
          if (lc2.cats.indexOf(parts[0]) < 0) {
            errors.push("letters 键的类别不存在：「" + parts[0] + "」");
          } else if (parts[1] != null && lc2.groups.length &&
                     lc2.groups.indexOf(parts[1]) < 0) {
            errors.push("letters 键的分组值不存在：「" + parts[1] + "」");
          }
        });
      }
    }
  }

  // FigOps.apply 也可单独调用。校验与直接应用均按补丁后的状态检查，允许清除误设的 x。
  function checkScanEdit(chart, props) {
    var source = chart.data && chart.data.source_info;
    if (!source || source.line_order !== "input" || !source.scan_mapping ||
        (chart.chartType !== "line" && chart.chartType !== "line_multi")) return;
    if (!global.FigData || typeof global.FigData.linePathOrder !== "function") {
      throw new Error("校验伏安扫描绑定需要加载 FigData");
    }
    global.FigData.linePathOrder({
      chartType: chart.chartType, mapping: chart.mapping, data: chart.data,
      presentation: props.presentation === undefined ? chart.presentation :
        cpPatchPresentation(chart.presentation, props.presentation)
    });
  }

  function opSetChartProperties(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var props = op.properties;
    var any = false;
    for (var i = 0; i < ids.length; i++) {
      var el = getEl(doc, ids[i]);
      if (!el || el.type !== "chart") continue;
      var chart = el.chart = el.chart || {};
      checkScanEdit(chart, props);
      if (props.axes) {
        var nextAxes = cpPatchAxes(chart.axes, props.axes);
        if (!deepEq(chart.axes || {}, nextAxes)) {
          chart.axes = nextAxes;
          any = true;
        }
      }
      if (props.characterization !== undefined) {
        if (props.characterization === null) {
          if (chart.characterization !== undefined) {
            delete chart.characterization;
            any = true;
          }
        } else {
          var nextChar = cpPatchCharacterization(chart.characterization,
            props.characterization);
          if (!deepEq(chart.characterization || {}, nextChar)) {
            chart.characterization = nextChar;
            any = true;
          }
        }
      }
      if (props.presentation !== undefined) {
        if (props.presentation === null) {
          if (chart.presentation !== undefined) {
            delete chart.presentation;
            any = true;
          }
        } else {
          var nextPres = cpPatchPresentation(chart.presentation, props.presentation);
          if (nextPres === null) {
            if (chart.presentation !== undefined) {
              delete chart.presentation;
              any = true;
            }
          } else if (nextPres !== chart.presentation &&
              !deepEq(chart.presentation || {}, nextPres)) {
            chart.presentation = nextPres;
            any = true;
          }
        }
      }
      // R6：chart 级标注（整组替换；null/[] 清除）
      ["references", "bands", "significance"].forEach(function (k) {
        if (props[k] === undefined) return;
        var v = props[k];
        if (v === null || (Array.isArray(v) && !v.length)) {
          if (chart[k] !== undefined) { delete chart[k]; any = true; }
        } else {
          if (!deepEq(chart[k] || null, deepCopy(v))) {
            chart[k] = deepCopy(v);
            any = true;
          }
        }
      });
      if (props.letters !== undefined) {
        var lv = props.letters;
        if (lv === null || (typeof lv === "object" && !Array.isArray(lv) && !Object.keys(lv).length)) {
          if (chart.letters !== undefined) { delete chart.letters; any = true; }
        } else {
          if (!deepEq(chart.letters || null, deepCopy(lv))) {
            chart.letters = deepCopy(lv);
            any = true;
          }
        }
      }
      if (props.fit !== undefined) {
        if (props.fit === null) {
          if (chart.fit !== undefined) { delete chart.fit; any = true; }
        } else if (!deepEq(chart.fit || null, deepCopy(props.fit))) {
          chart.fit = deepCopy(props.fit);
          any = true;
        }
      }
    }
    return any;
  }

  function diagramModule() {
    var D = global.FigDiagram;
    if (!D || typeof D.build !== "function") throw new Error("FigDiagram 未加载，无法应用实体关系示意图");
    return D;
  }

  function schematicContract(op, doc) {
    var D = diagramModule(), candidates = [];
    ["contract", "spec", "diagram"].forEach(function (key) {
      if (op[key] !== undefined && op[key] !== null) candidates.push({ key: key, value: op[key] });
    });
    if (!candidates.length && op.op === "layout_schematic") {
      var sid = op.diagram_id || op.scene_id || op.id;
      var entry = doc.meta && doc.meta.diagrams && doc.meta.diagrams[sid];
      if (!entry) throw new Error("layout_schematic 找不到已有示意图：" + String(sid));
      return deepCopy(entry.contract || entry.spec);
    }
    if (!candidates.length) throw new Error(op.op + " 需要 contract（完整 nodes/relations/sources 合同）");
    for (var i = 1; i < candidates.length; i++) {
      if (!D.sameContract(candidates[0].value, candidates[i].value)) {
        throw new Error("contract/spec/diagram 别名内容冲突");
      }
    }
    return candidates[0].value;
  }

  function materializedSchematic(op, ctx) {
    var mat = op.materialized_schematic;
    if (!mat || typeof mat !== "object" || Array.isArray(mat) || !Array.isArray(mat.elements) ||
        !mat.elements.length || !mat.contract || !mat.diagram_meta) {
      throw new Error("materialized_schematic 必须保存 contract、diagram_meta 和非空 elements");
    }
    var D = diagramModule(), normalized = D.normalize(mat.contract);
    if (mat.contract_sha256 !== D.hash(normalized)) throw new Error("materialized_schematic 契约哈希不匹配，拒绝重放");
    mat.elements.forEach(function (el, i) {
      if (!el || typeof el !== "object" || typeof el.id !== "string" || !ID_PATTERN.test(el.id) ||
          el.diagram_id !== normalized.id || ELEMENT_TYPES.indexOf(el.type) < 0 ||
          !el.transform || typeof el.transform !== "object") {
        throw new Error("materialized_schematic.elements[" + i + "] 类型、归属或 id 非法");
      }
    });
    if (ctx && ctx.replay === true && (typeof mat.generated_at !== "string" || !mat.generated_at)) {
      throw new Error("历史示意图物化结果缺少正常 commit 的 generated_at，拒绝伪造生成时间");
    }
    return mat;
  }

  function installSchematic(doc, mat) {
    var sid = mat.contract.id, doomed = Object.create(null);
    doc.elements.forEach(function (el) { if (el && el.diagram_id === sid) doomed[el.id] = true; });
    var kept = doc.elements.filter(function (el) { return !doomed[el.id]; });
    var occupied = Object.create(null);
    kept.forEach(function (el) { occupied[el.id] = true; });
    mat.elements.forEach(function (el) {
      if (occupied[el.id]) throw new Error("示意图物化元素与无关文档元素 id 冲突：" + el.id);
    });
    kept.forEach(function (el) {
      if (Array.isArray(el.children)) el.children = el.children.filter(function (id) { return !doomed[id]; });
    });
    doc.elements = kept.concat(deepCopy(mat.elements));
    (doc.anchors || []).forEach(function (a) {
      if (Array.isArray(a.element_ids)) a.element_ids = a.element_ids.filter(function (id) { return !doomed[id]; });
    });
    if (Array.isArray(doc.panels)) doc.panels = doc.panels.filter(function (p) { return !doomed[p.element_id]; });
    doc.canvas = Object.assign({}, doc.canvas, deepCopy(diagramModule().normalize(mat.contract).canvas));
    doc.meta = doc.meta || {};
    if (!doc.meta.diagrams || typeof doc.meta.diagrams !== "object" || Array.isArray(doc.meta.diagrams)) doc.meta.diagrams = {};
    doc.meta.diagrams[sid] = deepCopy(mat.diagram_meta);
  }

  // R5：apply_chart_style — 把整套风格 token 落到每张目标图表。
  // 替换式语义：风格拥有的键全部由 tokens 重建，tokens 未提供的键回到
  // 渲染默认（不残留上一个风格的值）——先套 acs-bold 再套 nature-minimal
  // 与直接套 nature-minimal 结果一致。一次提交内完成：paletteId/字体/
  // plot/legend/grid + 系列覆盖重置 + styleRef；保留 points/peaks/轴标签
  // 文本/y2 配置/数据与 mapping，以及用户自定义的颜色类覆盖
  // （legend.color、axes.*.color、series.opacity、points、peaks）。
  var CS_PLOT_TOKEN_KEYS = ["frame", "tickDirection", "mirrorTicks", "minorTicks", "axisWidthPt", "tickLengthPt",
    "markerSizePt", "lineWidthPt", "markerFill", "markerCycle", "dashCycle",
    "background", "gridColor"];

  function csApplyTokensToChart(el, tokens, sid, sname) {
    var chart = el.chart = el.chart || {};
    el.style = el.style || {};
    var font = (tokens.font && typeof tokens.font === "object") ? tokens.font : {};
    var oldPres = (chart.presentation && typeof chart.presentation === "object" &&
      !Array.isArray(chart.presentation)) ? chart.presentation : {};
    var pres = JSON.parse(JSON.stringify(oldPres));
    pres.version = 1;

    // palette：tokens 未给 → 删除覆盖，回到默认调色板
    if (typeof tokens.palette === "string" && tokens.palette) {
      chart.paletteId = tokens.palette;
    } else if (chart.paletteId !== undefined) {
      delete chart.paletteId;
    }

    // 字体：family/basePt → 元素样式；tickPt → axes.tickLabelSizePt；
    // title/tick 字号字重 → presentation.axes（title←basePt/titleWeight，
    // tick←tickPt/tickWeight）；legend.fontSizePt←basePt
    if (typeof font.family === "string" && font.family) el.style.fontFamily = font.family;
    else if (el.style.fontFamily !== undefined) delete el.style.fontFamily;
    if (typeof font.basePt === "number") el.style.fontSizePt = font.basePt;
    else if (el.style.fontSizePt !== undefined) delete el.style.fontSizePt;
    chart.axes = (chart.axes && typeof chart.axes === "object" && !Array.isArray(chart.axes))
      ? chart.axes : {};
    if (typeof font.tickPt === "number") chart.axes.tickLabelSizePt = font.tickPt;
    else if (chart.axes.tickLabelSizePt !== undefined) delete chart.axes.tickLabelSizePt;

    // 网格开关
    if (tokens.grid && typeof tokens.grid === "object" &&
        typeof tokens.grid.show === "boolean") {
      chart.axes.gridlines = tokens.grid.show;
    } else if (chart.axes.gridlines !== undefined) {
      delete chart.axes.gridlines;
    }

    // presentation.plot：全部风格键由 tokens 重建（缺省 → 渲染默认）
    var plotIn = {};
    var sp = tokens.plot;
    if (sp && typeof sp === "object") {
      CS_PLOT_TOKEN_KEYS.forEach(function (k) {
        if (sp[k] !== undefined) plotIn[k] = sp[k];
      });
    }
    if (tokens.markers && typeof tokens.markers === "object") {
      if (tokens.markers.fill === "solid" || tokens.markers.fill === "hollow") {
        plotIn.markerFill = tokens.markers.fill;
      }
      if (Array.isArray(tokens.markers.cycle) && tokens.markers.cycle.length) {
        plotIn.markerCycle = tokens.markers.cycle.slice();
      }
    }
    if (Array.isArray(tokens.dashes) && tokens.dashes.length) {
      plotIn.dashCycle = tokens.dashes.slice();
    }
    if (tokens.background !== undefined) plotIn.background = tokens.background;
    if (tokens.grid && typeof tokens.grid === "object" && tokens.grid.color !== undefined) {
      plotIn.gridColor = tokens.grid.color;
    }
    var newPlot = {};
    // 连线顺序随目标图的数据保留，不从其他图的风格 token 复制。
    if (oldPres.plot && oldPres.plot.lineOrder != null) newPlot.lineOrder = oldPres.plot.lineOrder;
    CS_PLOT_TOKEN_KEYS.forEach(function (k) {
      if (plotIn[k] !== undefined) {
        newPlot[k] = Array.isArray(plotIn[k]) ? plotIn[k].slice() : plotIn[k];
      }
    });
    if (Object.keys(newPlot).length) pres.plot = newPlot;
    else if (pres.plot !== undefined) delete pres.plot;

    // presentation.legend：position/frame/fontSizePt 由 tokens 重建；
    // color 属用户自定义，保留
    var legIn = (tokens.legend && typeof tokens.legend === "object") ? tokens.legend : {};
    var oldLeg = (pres.legend && typeof pres.legend === "object" &&
      !Array.isArray(pres.legend)) ? pres.legend : {};
    var newLeg = {};
    if (legIn.position !== undefined) newLeg.position = legIn.position;
    if (legIn.frame !== undefined) newLeg.frame = legIn.frame === true;
    if (typeof font.basePt === "number") newLeg.fontSizePt = font.basePt;
    if (oldLeg.color !== undefined) newLeg.color = oldLeg.color;
    if (Object.keys(newLeg).length) pres.legend = newLeg;
    else if (pres.legend !== undefined) delete pres.legend;

    // presentation.axes.{x,y}.{title,tick}：字号/字重由 tokens 重建；
    // color 属用户自定义，保留
    var oldAxesPres = (pres.axes && typeof pres.axes === "object" &&
      !Array.isArray(pres.axes)) ? pres.axes : {};
    var newAxesPres = {};
    ["x", "y"].forEach(function (ax) {
      var oldAx = (oldAxesPres[ax] && typeof oldAxesPres[ax] === "object")
        ? oldAxesPres[ax] : {};
      var newAx = {};
      ["title", "tick"].forEach(function (part) {
        var oldP = (oldAx[part] && typeof oldAx[part] === "object") ? oldAx[part] : {};
        var newP = {};
        if (oldP.color !== undefined) newP.color = oldP.color;
        if (part === "title") {
          if (typeof font.basePt === "number") newP.fontSizePt = font.basePt;
          if (font.titleWeight === "bold" || font.titleWeight === "normal") {
            newP.fontWeight = font.titleWeight;
          }
        } else {
          if (typeof font.tickPt === "number") newP.fontSizePt = font.tickPt;
          if (font.tickWeight === "bold" || font.tickWeight === "normal") {
            newP.fontWeight = font.tickWeight;
          }
        }
        if (Object.keys(newP).length) newAx[part] = newP;
      });
      if (Object.keys(newAx).length) newAxesPres[ax] = newAx;
    });
    if (Object.keys(newAxesPres).length) pres.axes = newAxesPres;
    else if (pres.axes !== undefined) delete pres.axes;

    // 系列级样式覆盖重置（stroke/strokeWidthPt/dash/marker/markerSizePt），
    // 保留 opacity；逐点 points/peaks/轴标签/y2/数据不动
    if (pres.series && typeof pres.series === "object" && !Array.isArray(pres.series)) {
      var RESET_SERIES_KEYS = ["stroke", "strokeWidthPt", "dash", "marker", "markerSizePt"];
      Object.keys(pres.series).forEach(function (key) {
        var sv = pres.series[key];
        if (!sv || typeof sv !== "object" || Array.isArray(sv)) return;
        RESET_SERIES_KEYS.forEach(function (k) { delete sv[k]; });
        if (!Object.keys(sv).length) delete pres.series[key];
      });
      if (!Object.keys(pres.series).length) delete pres.series;
    }
    // presentation 只剩 version（无任何覆盖）→ 移除整块
    var presKeys = Object.keys(pres).filter(function (k) { return k !== "version"; });
    if (presKeys.length) chart.presentation = pres;
    else if (chart.presentation !== undefined) delete chart.presentation;
    chart.styleRef = { id: sid, name: sname };
    return true;
  }

  function opApplyChartStyle(doc, op) {
    var ids = resolveTargets(doc, op.targets);
    if (!ids.length) return false;
    var tokens = null, sid = "custom", sname = "自定义风格";
    if (op.style_id != null) {
      var GP = global.FigPresets;
      if (!GP || typeof GP.style !== "function") {
        throw new Error("FigPresets 未加载，无法解析风格 " + safeStr(op.style_id));
      }
      var st = GP.style(op.style_id);
      if (!st) throw new Error("风格不存在: " + safeStr(op.style_id));
      tokens = st;
      sid = st.id;
      sname = typeof st.name === "string" && st.name ? st.name : st.id;
    } else {
      tokens = op.style;
      sid = (typeof tokens.id === "string" && tokens.id) ? tokens.id : "custom";
      sname = (typeof tokens.name === "string" && tokens.name) ? tokens.name : sid;
    }
    // palette 存在性在应用时检查（渲染 resolvePalette 对未知 id 直接抛错）
    if (typeof tokens.palette === "string" && tokens.palette) {
      var FP = global.FigPalette;
      var palOk = false;
      try {
        palOk = !!(FP && typeof FP.colors === "function" && FP.colors(tokens.palette));
      } catch (e) { palOk = false; }
      if (!palOk) throw new Error("风格调色板不存在: " + safeStr(tokens.palette));
    }
    var any = false;
    for (var i = 0; i < ids.length; i++) {
      var el = getEl(doc, ids[i]);
      if (!el || el.type !== "chart") continue;
      csApplyTokensToChart(el, tokens, sid, sname);
      any = true;
    }
    return any;
  }

  function opApplySchematic(doc, op, ctx) {
    var D = diagramModule();
    if (op.op === "apply_diagram_text" && op.contract == null && typeof op.text === "string") {
      var reparsed = D.parseText(op.text, { id: op.id, template_id: op.template_id || op.template,
        layout: op.layout, theme: op.theme, canvas: op.canvas });
      if (!reparsed.ok) {
        throw new Error("文字生成解析失败：" + reparsed.errors.map(function (pe) {
          return "第 " + pe.line + " 行 " + pe.message;
        }).join("；"));
      }
      op.contract = reparsed.input;
    }
    var normalized = D.normalize(schematicContract(op, doc)), auto = op.auto_layout === true;
    op.contract = deepCopy(normalized);
    var existing = doc.meta && doc.meta.diagrams && doc.meta.diagrams[normalized.id];
    if (existing && !auto && D.sameContract(existing.contract || existing.spec, normalized)) return { doc: doc, changed: false };

    var mat = op.materialized_schematic == null ? null : materializedSchematic(op, ctx);
    if (!mat) {
      if (ctx && ctx.replay === true) {
        throw new Error("历史 apply_schematic 缺少 materialized_schematic，不能重新生成 id 或覆盖手动布局");
      }
      var ts = (ctx && ctx.ts) || (ctx && ctx.validation ? null : nowIso());
      var built = D.build(doc, normalized, { auto_layout: auto, generated_at: ts });
      mat = {
        schema_version: D.SCHEMA_VERSION, contract: deepCopy(normalized),
        elements: deepCopy(built.doc.elements.filter(function (el) { return el.diagram_id === normalized.id; })),
        diagram_meta: deepCopy(built.doc.meta.diagrams[normalized.id]),
        warnings: deepCopy(built.warnings), contract_sha256: D.hash(normalized), generated_at: ts
      };
      op.materialized_schematic = deepCopy(mat);
    } else if (!(ctx && ctx.replay === true) && ctx && ctx.ts) {
      mat.generated_at = ctx.ts;
      mat.diagram_meta.generated_at = ctx.ts;
      op.materialized_schematic.generated_at = ctx.ts;
      op.materialized_schematic.diagram_meta.generated_at = ctx.ts;
    }
    if (!mat.diagram_meta || typeof mat.diagram_meta !== "object") throw new Error("示意图物化结果缺少 meta.diagrams 条目");
    mat.diagram_meta.generated_at = mat.generated_at;
    installSchematic(doc, mat);
    op.contract = deepCopy(mat.contract);
    op.warnings = deepCopy(mat.warnings || []);
    return { doc: doc, changed: true };
  }

  function normalizeInlineData(input) {
    if (!input || typeof input !== "object" || Array.isArray(input) ||
        !Array.isArray(input.columns) || !Array.isArray(input.rows)) {
      throw new Error("set_chart_data.data 必须是 {columns,rows}");
    }
    ["columns", "rows", "source_ref", "sourceRef", "version"].forEach(function (k) {
      if (!Object.prototype.hasOwnProperty.call(input, k) && k !== "columns" && k !== "rows") return;
    });
    Object.keys(input).forEach(function (k) {
      if (["columns", "rows", "source_ref", "sourceRef", "version",
           "raw_source_sha256", "source_info"].indexOf(k) < 0) {
        throw new Error("set_chart_data.data 含未知字段：" + k);
      }
    });
    var columns = input.columns.map(function (c, i) {
      if (typeof c !== "string" || !c.trim()) throw new Error("数据第 " + (i + 1) + " 列名必须是非空字符串");
      return c;
    });
    if ((new Set(columns)).size !== columns.length) throw new Error("数据列名不能重复");
    var rows = input.rows.map(function (row, ri) {
      if (!Array.isArray(row) || row.length !== columns.length) throw new Error("数据第 " + (ri + 1) + " 行长度与 columns 不一致");
      return row.map(function (v, ci) {
        if (typeof v === "number" && !isFinite(v)) throw new Error("数据第 " + (ri + 1) + " 行第 " + (ci + 1) + " 列不是有限数");
        if (v !== null && ["string", "number", "boolean"].indexOf(typeof v) < 0) throw new Error("数据单元格只接受 string/number/boolean/null");
        return v;
      });
    });
    return { columns: columns, rows: rows };
  }

  function rawSha256(value, where, errors) {
    if (typeof value !== "string") {
      errors.push(where + " 必须是 64 位 SHA-256 hex 或 sha256: 前缀字符串");
      return null;
    }
    var match = /^sha256:([0-9a-fA-F]{64})$/.exec(value) || /^([0-9a-fA-F]{64})$/.exec(value);
    if (!match) {
      errors.push(where + " 必须是有效的 raw source SHA-256，不能是 unknown 或 inline content hash 别名");
      return null;
    }
    return match[1].toLowerCase();
  }

  function validateSourceMetadataJson(value, where, errors) {
    if (value === null || typeof value === "string" || typeof value === "boolean") return;
    if (typeof value === "number") {
      if (!isFinite(value)) errors.push(where + " 不能包含 NaN/Infinity");
      return;
    }
    if (!value || typeof value !== "object") {
      errors.push(where + " 只接受 JSON 数据");
      return;
    }
    Object.keys(value).forEach(function (key) {
      if (key === "__proto__" || key === "prototype" || key === "constructor") {
        errors.push(where + " 含不安全键：" + key);
      } else {
        validateSourceMetadataJson(value[key], where + "." + key, errors);
      }
    });
  }

  function replacementSourceIdentity(op, declaredSource, declaredVersion, nextData) {
    var inputData = op.data || {}, errors = [];
    var explicit = scHas(op, "raw_source_sha256") || scHas(inputData, "raw_source_sha256") ||
      scHas(op, "source_info") || scHas(inputData, "source_info");
    var suppliedHashes = [];
    if (scHas(op, "raw_source_sha256")) suppliedHashes.push([op.raw_source_sha256, "raw_source_sha256"]);
    if (scHas(inputData, "raw_source_sha256")) suppliedHashes.push([inputData.raw_source_sha256, "data.raw_source_sha256"]);
    var rawInfo = scHas(op, "source_info") ? op.source_info : undefined;
    if (scHas(inputData, "source_info")) {
      if (rawInfo !== undefined && !deepEq(rawInfo, inputData.source_info)) {
        errors.push("data.source_info 与 op.source_info 冲突");
      }
      rawInfo = inputData.source_info;
    }
    var info = null;
    if (rawInfo !== undefined && rawInfo !== null) {
      if (!rawInfo || typeof rawInfo !== "object" || Array.isArray(rawInfo)) {
        errors.push("source_info 必须是对象或 null");
      } else {
        info = deepCopy(rawInfo);
        validateSourceMetadataJson(info, "source_info", errors);
        ["sha256", "raw_source_sha256", "source_sha256"].forEach(function (key) {
          if (scHas(info, key)) suppliedHashes.push([info[key], "source_info." + key]);
        });
        ["kind", "source_type", "format", "locator", "uri", "path", "ref", "id",
         "file_name", "source_identity"].forEach(function (key) {
          if (info[key] !== undefined && info[key] !== null &&
              (typeof info[key] !== "string" || !info[key].trim())) {
            errors.push("source_info." + key + " 必须是非空字符串或 null");
          }
        });
        ["version", "source_version"].forEach(function (key) {
          if (info[key] !== undefined && info[key] !== null &&
              (typeof info[key] !== "string" || !info[key].trim())) {
            errors.push("source_info." + key + " 必须是非空字符串或 null");
          }
          if (typeof info[key] === "string" && info[key] && info[key] !== declaredVersion) {
            errors.push("source_info." + key + " 与新 version 不一致");
          }
        });
        var locators = ["locator", "uri", "path", "ref", "id", "file_name"].filter(function (key) {
          return typeof info[key] === "string" && info[key];
        }).map(function (key) { return info[key]; });
        if (locators.length && typeof declaredSource === "string" && locators.indexOf(declaredSource) < 0) {
          errors.push("source_info locator/file_name 与新 source_ref 不一致");
        }
        if (info.bytes !== undefined && info.bytes !== null &&
            (typeof info.bytes !== "number" || !isFinite(info.bytes) || info.bytes < 0 || Math.floor(info.bytes) !== info.bytes)) {
          errors.push("source_info.bytes 必须是非负整数或 null");
        }
        if (info.verification_status !== undefined && info.verification_status !== null &&
            (typeof info.verification_status !== "string" || !info.verification_status.trim())) {
          errors.push("source_info.verification_status 必须是非空字符串或 null");
        }
        if (info.verification_status === "verified") {
          errors.push("set_chart_data 不能把未读取 raw 字节的声明标为 verified");
        } else if (!info.verification_status) {
          info.verification_status = "user_provided_source_metadata_unverified";
        }
      }
    }
    var sha = null;
    suppliedHashes.forEach(function (entry) {
      var normalized = rawSha256(entry[0], entry[1], errors);
      if (normalized && sha && normalized !== sha) errors.push("本次替换的 raw source SHA 声明互相冲突");
      if (normalized) sha = normalized;
    });
    if (info) {
      ["sha256", "raw_source_sha256", "source_sha256"].forEach(function (key) {
        if (scHas(info, key) && typeof info[key] === "string") {
          var parsed = /^sha256:([0-9a-fA-F]{64})$/.exec(info[key]) || /^([0-9a-fA-F]{64})$/.exec(info[key]);
          if (parsed) info[key] = parsed[1].toLowerCase();
        }
      });
      if (info.content_version && sha && info.content_version !== "sha256:" + sha) {
        errors.push("source_info.content_version 与 raw source SHA 不一致");
      }
      if (info.value_fingerprint !== undefined && info.value_fingerprint !== null) {
        var fp = info.value_fingerprint;
        if (!fp || typeof fp !== "object" || Array.isArray(fp)) {
          errors.push("source_info.value_fingerprint 必须是对象或 null");
        } else {
          var contentHash = global.FigDiagram && typeof global.FigDiagram.hash === "function"
            ? global.FigDiagram.hash(nextData) : null;
          if (fp.algorithm !== "canonical_columns_rows_json_sha256" ||
              fp.sha256 !== contentHash || !deepEq(fp.columns, nextData.columns) ||
              fp.row_count !== nextData.rows.length) {
            errors.push("source_info.value_fingerprint 必须与本次 columns/rows 完全一致，不能沿用旧 inline 指纹");
          }
        }
      }
    }
    return { explicit: explicit, sha256: sha, source_info: info, errors: errors };
  }

  function chartDataProblems(doc, op) {
    var errors = [];
    if (op.approved !== true) errors.push("set_chart_data 只有用户显式 approved=true 才能替换 inline 数据");
    var next = null;
    try { next = normalizeInlineData(op.data); } catch (e) { errors.push(e.message); }
    if (op.source_ref !== undefined && op.source_ref !== null && typeof op.source_ref !== "string") errors.push("source_ref 必须是字符串或 null");
    if (op.sourceRef !== undefined && op.sourceRef !== null && typeof op.sourceRef !== "string") errors.push("sourceRef 必须是字符串或 null");
    if (op.source_ref !== undefined && op.sourceRef !== undefined && op.source_ref !== op.sourceRef) errors.push("source_ref/sourceRef 值冲突");
    if (op.version !== undefined && op.version !== null && typeof op.version !== "string") errors.push("version 必须是字符串或 null");
    if (!op.data || typeof op.data !== "object") return errors;
    if (op.data.source_ref !== undefined && op.source_ref !== undefined && op.data.source_ref !== op.source_ref) errors.push("data.source_ref 与 op.source_ref 冲突");
    if (op.data.sourceRef !== undefined && op.sourceRef !== undefined && op.data.sourceRef !== op.sourceRef) errors.push("data.sourceRef 与 op.sourceRef 冲突");
    if (op.data.version !== undefined && op.version !== undefined && op.data.version !== op.version) errors.push("data.version 与 op.version 冲突");
    var declaredSource = op.source_ref !== undefined ? op.source_ref : op.sourceRef;
    if (declaredSource === undefined) declaredSource = op.data.source_ref !== undefined ? op.data.source_ref : op.data.sourceRef;
    var declaredVersion = op.version !== undefined ? op.version : op.data.version;
    if (typeof declaredSource !== "string" || !declaredSource.trim()) errors.push("set_chart_data 必须提供非空 source_ref，明确本次 inline 数据的来源");
    if (typeof declaredVersion !== "string" || !declaredVersion.trim()) errors.push("set_chart_data 必须提供非空 version，禁止用来源变化暗中冒充版本更新");
    if (!next) return errors;
    var identity = replacementSourceIdentity(op, declaredSource, declaredVersion, next);
    identity.errors.forEach(function (message) { errors.push(message); });
    var ids = [];
    try { ids = resolveTargets(doc, op.targets); } catch (e) { errors.push(e.message); }
    ids.forEach(function (id) {
      var el = getEl(doc, id);
      if (!el || el.type !== "chart" || !el.chart) { errors.push("目标不是有效 chart：" + id); return; }
      var mapping = el.chart.mapping || {};
      Object.keys(mapping).forEach(function (role) {
        var col = mapping[role];
        // R4-HB：mapping.ys 是列名数组，逐列校验
        if (role === "ys" && Array.isArray(col)) {
          col.forEach(function (yc) {
            if (typeof yc !== "string" || yc === "" || next.columns.indexOf(yc) < 0) {
              errors.push("目标 " + id + " 的 mapping.ys 引用了新数据中不存在的列：" + String(yc));
            }
          });
          return;
        }
        if (col !== null && col !== undefined && col !== "" &&
            (typeof col !== "string" || next.columns.indexOf(col) < 0)) {
          errors.push("目标 " + id + " 的 mapping." + role + " 引用了新数据中不存在的列：" + String(col));
        }
      });
      var curves = el.chart.characterization && el.chart.characterization.curves;
      if (Array.isArray(curves)) curves.forEach(function (curve) {
        if (curve && typeof curve.column === "string" && next.columns.indexOf(curve.column) < 0) {
          errors.push("目标 " + id + " 的表征曲线引用不存在列：" + curve.column);
        }
      });
    });
    return errors;
  }

  function opSetChartData(doc, op) {
    var problems = chartDataProblems(doc, op);
    if (problems.length) throw new Error("set_chart_data 校验失败：" + problems.join("；"));
    var nextData = normalizeInlineData(op.data), inputData = op.data;
    var suppliedSource = op.source_ref !== undefined ? op.source_ref : op.sourceRef;
    if (suppliedSource === undefined && inputData.source_ref !== undefined) suppliedSource = inputData.source_ref;
    if (suppliedSource === undefined && inputData.sourceRef !== undefined) suppliedSource = inputData.sourceRef;
    var suppliedVersion = op.version !== undefined ? op.version : inputData.version;
    var declaredSource = suppliedSource === undefined ? inputData.source_ref : suppliedSource;
    var identity = replacementSourceIdentity(op, declaredSource, suppliedVersion, nextData);
    op.data = { columns: deepCopy(nextData.columns), rows: deepCopy(nextData.rows) };
    if (suppliedSource !== undefined) op.source_ref = suppliedSource;
    if (suppliedVersion !== undefined) op.version = suppliedVersion;
    if (identity.sha256) op.raw_source_sha256 = identity.sha256;
    if (identity.source_info) op.source_info = deepCopy(identity.source_info);
    var ids = resolveTargets(doc, op.targets), any = false, notices = [];
    op.originals = op.originals || {};
    for (var i = 0; i < ids.length; i++) {
      var el = getEl(doc, ids[i]), chart = el.chart;
      if (!Object.prototype.hasOwnProperty.call(op.originals, el.id)) {
        op.originals[el.id] = {
          inline: deepCopy(chart.data && chart.data.inline || null),
          source_ref: chart.data && chart.data.source_ref !== undefined ? chart.data.source_ref : chart.data && chart.data.ref || null,
          version: chart.data && chart.data.version !== undefined ? chart.data.version : null,
          data: deepCopy(chart.data || {})
        };
      }
      var source = suppliedSource === undefined
        ? (chart.data && chart.data.source_ref !== undefined ? chart.data.source_ref : chart.data && chart.data.ref || null) : suppliedSource;
      var version = suppliedVersion === undefined ? (chart.data && chart.data.version !== undefined ? chart.data.version : null) : suppliedVersion;
      var previousSource = chart.data && chart.data.source_ref !== undefined
        ? chart.data.source_ref : chart.data && chart.data.ref;
      var previousVersion = chart.data && chart.data.version !== undefined ? chart.data.version : null;
      var previousData = chart.data || {}, previousInfo = previousData.source_info;
      var previousRaw = null;
      [previousData.raw_source_sha256, previousData.source_sha256,
       previousInfo && previousInfo.sha256, previousInfo && previousInfo.raw_source_sha256,
       previousInfo && previousInfo.source_sha256].forEach(function (candidate) {
        if (previousRaw || typeof candidate !== "string") return;
        var match = /^sha256:([0-9a-fA-F]{64})$/.exec(candidate) || /^([0-9a-fA-F]{64})$/.exec(candidate);
        if (match) previousRaw = match[1].toLowerCase();
      });
      var identitySame = !identity.explicit || (previousRaw === identity.sha256 &&
        deepEq(previousInfo === undefined ? null : previousInfo, identity.source_info));
      if (deepEq(previousData.inline, nextData) && deepEq(previousSource, source) &&
          deepEq(previousVersion, version) && identitySame) continue;
      chart.data = previousData;
      if (!Array.isArray(chart.data_history)) chart.data_history = [];
      chart.data_history.push({
        data: deepCopy(chart.data), mapping: deepCopy(chart.mapping || {}),
        archived_at: null, reason: "set_chart_data 替换前版本（含 raw source hash/file_name/source_info）；仅供回溯，不参与当前渲染"
      });
      chart.data.inline = deepCopy(nextData);
      chart.data.source_ref = source;
      chart.data.ref = source;
      chart.data.version = version;
      delete chart.data.source_version;
      delete chart.data.source_sha256;
      delete chart.data.source_info;
      delete chart.data.raw_source;
      delete chart.data.source;
      chart.data.raw_source_sha256 = identity.explicit && identity.sha256 ? identity.sha256 : "unknown";
      if (identity.explicit && identity.source_info) chart.data.source_info = deepCopy(identity.source_info);
      chart.data.field_mapping = nextData.columns.map(function (column, index) {
        return { column: column, column_index: index };
      });
      chart.data.row_mapping = nextData.rows.map(function (row, index) {
        return { inline_row_index: index, source_row_index: null };
      });
      if (global.FigDiagram && typeof global.FigDiagram.hash === "function") {
        chart.data.content_sha256 = global.FigDiagram.hash(nextData);
      }
      var stats = chart.statistics || {}, missing = [];
      if (!stats.n_definition && stats.biological_replicates == null && stats.technical_replicates == null) missing.push("样本量 n");
      var hasUnit = function (declared, label) {
        if (typeof declared === "string" && declared.trim()) return true;
        return typeof label === "string" && (/[\[(][^\])]+[\])]/.test(label) || /[%°Ωμ]/.test(label));
      };
      if (!hasUnit(stats.unit_x, chart.axes && chart.axes.xLabel || chart.characterization && chart.characterization.x_label) ||
          !hasUnit(stats.unit_y, chart.axes && chart.axes.yLabel || chart.characterization && chart.characterization.y_label)) missing.push("坐标单位");
      chart.statistics_review = {
        status: "required", reason: "approved inline 数据已替换；mapping/style/原始统计 metadata 不变，须重新复核",
        missing: missing, source_ref: source, version: version,
        raw_source_sha256: chart.data.raw_source_sha256
      };
      notices.push(el.id + "：" + (missing.length ? missing.join("、") + "待复核" : "统计定义、样本量与单位仍待复核"));
      any = true;
    }
    op.review_notices = notices;
    return any;
  }

  // Dispatch one op against a mutable working copy.
  function execOp(work, op, ctx) {
    switch (op.op) {
      case "move": return { doc: work, changed: opMove(work, op) };
      case "resize": return { doc: work, changed: opResize(work, op) };
      case "rotate": return { doc: work, changed: opRotate(work, op) };
      case "set_text": return { doc: work, changed: opSetText(work, op) };
      case "set_style": return { doc: work, changed: opSetStyle(work, op) };
      case "set_color": return { doc: work, changed: opSetColor(work, op) };
      case "add_element": return { doc: work, changed: opAddElement(work, op) };
      case "delete": return { doc: work, changed: opDelete(work, op) };
      case "group": return { doc: work, changed: opGroup(work, op, ctx) };
      case "ungroup": return { doc: work, changed: opUngroup(work, op) };
      case "align": return { doc: work, changed: opAlign(work, op) };
      case "distribute": return { doc: work, changed: opDistribute(work, op) };
      case "z_order": return { doc: work, changed: opZOrder(work, op) };
      case "add_anchor": return { doc: work, changed: opAddAnchor(work, op) };
      case "remove_anchor": return { doc: work, changed: opRemoveAnchor(work, op) };
      case "update_anchor": return { doc: work, changed: opUpdateAnchor(work, op) };
      case "apply_template": return { doc: work, changed: opApplyTemplate(work, op, ctx) };
      case "apply_journal": return opApplyJournal(work, op, ctx);
      case "recolor": return { doc: work, changed: opRecolor(work, op) };
      case "panel_layout": return { doc: work, changed: opPanelLayout(work, op) };
      case "set_canvas": return { doc: work, changed: opSetCanvas(work, op, ctx) };
      case "note": return { doc: work, changed: opNote(work, op, ctx) };
      case "set_scientific_contract": return { doc: work, changed: opSetScientificContract(work, op) };
      case "set_chart_properties": return { doc: work, changed: opSetChartProperties(work, op) };
      case "apply_schematic":
      case "layout_schematic":
      case "apply_diagram_text": return opApplySchematic(work, op, ctx);
      case "set_chart_data": return { doc: work, changed: opSetChartData(work, op) };
      case "set_doc_title": return { doc: work, changed: opSetDocTitle(work, op) };
      case "apply_chart_style": return { doc: work, changed: opApplyChartStyle(work, op) };
      default:
        throw new Error("未知操作类型: " + safeStr(op.op));
    }
  }

  // ------------------------------------------------------------------
  // Public: apply / applyAll
  // ------------------------------------------------------------------

  // Apply a single op. Falls through silently (changed=false) when the
  // targets resolve to nothing; structural errors throw (Chinese message).
  function apply(doc, op, ctx) {
    // Public callers always get a copy, even if they request replay.
    return applyOne(doc, op, ctx, false);
  }

  function applyOne(doc, op, ctx, privateReplay) {
    assertDoc(doc);
    if (!op || typeof op !== "object" || Array.isArray(op)) {
      throw new Error("op 必须是对象");
    }
    if (typeof op.op !== "string" || OP_TYPES.indexOf(op.op) < 0) {
      throw new Error("未知操作类型: " + safeStr(op.op));
    }
    var cache = getCache(doc);
    var work = privateReplay ? doc : cloneDoc(doc);
    var r = execOp(work, op, ctx || {});
    if (r.changed && !(ctx && ctx.replay === true)) {
      if (!(r.doc.meta && r.doc.meta.history_origin)) {
        var initialized = captureHistoryOrigin(doc, contentRevOf(doc));
        r.doc.meta = r.doc.meta || {};
        r.doc.meta.history_origin = deepCopy(initialized.meta.history_origin);
      }
      touchDoc(r.doc, ctx && ctx.ts);
    } else if (r.changed) {
      touchDoc(r.doc, ctx && ctx.ts);
    }
    if (cache) attachCache(r.doc, cache);
    return { doc: r.doc, changed: r.changed };
  }

  function validateAll(ops, doc) {
    if (!Array.isArray(ops)) return { ok: false, errors: ["ops 必须是数组"] };
    var errors = [];
    var simulated = null;
    var firstFailure = null;
    for (var i = 0; i < ops.length; i++) {
      var state = simulated || doc;
      var v = validate(ops[i], state);
      if (!v.ok && !firstFailure) {
        var name = ops[i] && ops[i].op;
        var spec = OP_TYPES.indexOf(name) >= 0 && OP_SPECS[name];
        firstFailure = { index: i, usage: spec ? spec.usage : "可用操作 " + OP_TYPES.join(", ") };
      }
      for (var j = 0; j < v.errors.length; j++) {
        errors.push("ops[" + i + "] " + v.errors[j]);
      }
      if (v.ok) {
        if (!simulated) simulated = cloneDoc(doc);
        try {
          simulated = apply(simulated, deepCopy(ops[i]), { validation: true }).doc;
        } catch (e) {
          errors.push("ops[" + i + "] 应用失败: " + e.message);
          if (!firstFailure) firstFailure = { index: i, usage: (OP_SPECS[ops[i].op] || {}).usage };
          break;
        }
      }
    }
    var result = { ok: errors.length === 0, errors: errors };
    if (firstFailure) result.first_failure = firstFailure;
    return result;
  }

  function applyAll(doc, ops, opts) {
    assertDoc(doc);
    var o = opts || {};
    if (!Array.isArray(ops)) throw new Error("ops 必须是数组");
    var v = validateAll(ops, doc);
    if (!v.ok) {
      if (o.returnValidation === true) return { validation: v };
      throw new Error("操作校验失败，未应用任何变更: " + v.errors.join("；"));
    }
    var ts = o.ts || nowIso();
    var source = o.source || "ai";
    var label = o.label || "";
    // Each returned branch owns its revision map. Never publish its redo
    // trims or reused revision numbers into the caller's snapshot map.
    var cache = copyCache(getCache(doc));
    var work = cloneDoc(doc);
    attachCache(work, cache);

    var P = contentRevOf(work);
    var base_rev = P;
    if (cache[base_rev] == null) cache[base_rev] = cloneDoc(work);

    var changed = false;
    var applied = 0;
    for (var i = 0; i < ops.length; i++) {
      var r = apply(work, ops[i], { ts: ts, source: source });
      work = r.doc;
      if (r.changed) { applied++; changed = true; }
    }
    // A no-op is neither a new revision nor a new branch: preserve the exact
    // document, redo tail, snapshots and updated timestamp.
    if (applied === 0) return { doc: doc, changed: false, applied: 0 };

    // Only a real edit truncates the redo tail.
    if (Array.isArray(work.history) && work.history.length) {
      work.history = work.history.filter(function (r) { return (r.rev || 0) <= P; });
      for (var key in cache) {
        if (Number(key) > P) delete cache[key];
      }
    } else {
      work.history = [];
    }

    var lastRev = work.history.length ? (work.history[work.history.length - 1].rev || 0) : 0;
    // A branch starting exactly at the pruned origin has no retained rows.
    var rev = Math.max(P, lastRev) + 1;
    work.history.push({
      rev: rev,
      ts: ts,
      label: label,
      source: source,
      base_rev: base_rev,
      ops: deepCopy(ops),
      doc_sha256: null,
      checkpoint: !!o.checkpoint
    });
    touchDoc(work, ts);
    cache[rev] = cloneDoc(work);
    attachCache(work, cache);
    pruneHistory(work, cache);
    return { doc: work, changed: changed, applied: applied };
  }

  // Fill in doc_sha256 for one history record (async, WebCrypto via FigDoc).
  function finalizeHistory(doc, rev) {
    var F = figdoc();
    assertDoc(doc);
    var rec = null;
    var hist = doc.history || [];
    for (var i = 0; i < hist.length; i++) {
      if (hist[i].rev === rev) { rec = hist[i]; break; }
    }
    if (!rec) throw new Error("历史记录不存在: rev " + rev);
    var work = cloneDoc(doc);
    var wrec = null;
    for (var j = 0; j < work.history.length; j++) {
      if (work.history[j].rev === rev) { wrec = work.history[j]; break; }
    }
    return Promise.resolve()
      .then(function () { return F.sha256(work); })
      .then(function (hash) {
        wrec.doc_sha256 = hash;
        var cache = getCache(doc);
        if (cache) attachCache(work, cache);
        return work;
      });
  }

  // ------------------------------------------------------------------
  // Public: undo / redo / revertTo
  // ------------------------------------------------------------------

  function revertToRev(doc, rev, kind) {
    var cache = copyCache(getCache(doc));
    var snap = cache ? cache[rev] : null;
    if (!snap) throw new Error("无法回到版本 " + rev + "：缺少运行期快照");
    var hist = doc.history || [];
    var C = lastRevOf(doc);
    // Content comes from the snapshot; history is kept in full (append a
    // revert record, then advance origin before any pruning is committed).
    var work = cloneDoc(snap);
    work.id = doc.id;
    work.history = deepCopy(hist);
    inheritHistoryOrigin(work, doc);
    var labelMap = { undo: "撤销", redo: "重做", revert: "回退" };
    work.history.push({
      rev: C + 1,
      ts: nowIso(),
      label: labelMap[kind] + "：回到版本 " + rev,
      source: "system",
      base_rev: C,
      ops: [],
      doc_sha256: null,
      checkpoint: false,
      kind: "revert",
      revert_to: rev,
      revert_kind: kind
    });
    touchDoc(work);
    cache[C + 1] = cloneDoc(work);
    attachCache(work, cache);
    pruneHistory(work, cache);
    return work;
  }

  function undo(doc) {
    assertDoc(doc);
    var hist = doc.history || [];
    if (!hist.length) throw new Error("没有可撤销的操作");
    var cache = ensureCache(doc);
    var P = contentRevOf(doc);
    if (cache[P] == null) cache[P] = cloneDoc(doc);
    var target = null;
    for (var i = hist.length - 1; i >= 0; i--) {
      var r = hist[i];
      if ((r.rev || 0) > P) continue;
      if (r.kind === "revert") continue;
      target = r;
      break;
    }
    if (!target) throw new Error("没有可撤销的操作");
    var T = target.base_rev == null ? 0 : target.base_rev;
    ensureSnapshot(doc, T, cache);
    return revertToRev(doc, T, "undo");
  }

  function redo(doc) {
    assertDoc(doc);
    var hist = doc.history || [];
    if (!hist.length) throw new Error("没有可重做的操作");
    var cache = ensureCache(doc);
    var P = contentRevOf(doc);
    if (cache[P] == null) cache[P] = cloneDoc(doc);
    var target = null;
    for (var i = 0; i < hist.length; i++) {
      var r = hist[i];
      if ((r.rev || 0) <= P) continue;
      if (r.kind === "revert") continue;
      target = r;
      break;
    }
    if (!target) throw new Error("没有可重做的操作");
    ensureSnapshot(doc, target.rev, cache);
    return revertToRev(doc, target.rev, "redo");
  }

  function revertTo(doc, rev) {
    assertDoc(doc);
    if (typeof rev !== "number" || !isFinite(rev) || Math.floor(rev) !== rev || rev < 0) {
      throw new Error("rev 必须是非负整数");
    }
    var cache = ensureCache(doc);
    var C = lastRevOf(doc);
    if (rev > C) throw new Error("目标版本不存在: " + rev);
    ensureSnapshot(doc, rev, cache);
    return revertToRev(doc, rev, "revert");
  }

  // ------------------------------------------------------------------
  // Public: diff (structural difference -> replayable EditOp[])
  // ------------------------------------------------------------------

  function diffKeys(a, b) {
    var keys = Object.create(null);
    var k;
    for (k in (a || {})) keys[k] = true;
    for (k in (b || {})) keys[k] = true;
    var patch = {};
    var aOnly = false;
    for (k in keys) {
      var av = a ? a[k] : undefined;
      var bv = b ? b[k] : undefined;
      if (!deepEq(av, bv)) {
        if (bv === undefined) aOnly = true; // merged patches cannot delete keys
        else patch[k] = deepCopy(bv);
      }
    }
    return { changed: Object.keys(patch).length > 0 || aOnly, aOnly: aOnly, patch: patch };
  }

  function diff(docA, docB) {
    if (!docA || typeof docA !== "object" || !docB || typeof docB !== "object") {
      throw new Error("diff 需要两个文档对象");
    }
    var ops = [];
    var nAdd = 0, nDel = 0, nMod = 0;
    var nAnchorAdd = 0, nAnchorDel = 0, nAnchorMod = 0;
    var canvasChanged = false;

    // --- canvas ---
    var canvasPatch = {};
    var ckeys = Object.create(null);
    var ck;
    for (ck in (docA.canvas || {})) ckeys[ck] = true;
    for (ck in (docB.canvas || {})) ckeys[ck] = true;
    for (ck in ckeys) {
      var av = docA.canvas ? docA.canvas[ck] : undefined;
      var bv = docB.canvas ? docB.canvas[ck] : undefined;
      if (!deepEq(av, bv)) canvasPatch[ck] = bv === undefined ? null : deepCopy(bv);
    }
    if (Object.keys(canvasPatch).length) {
      ops.push({ op: "set_canvas", canvas: canvasPatch });
      canvasChanged = true;
    }

    // --- elements ---
    var mapA = Object.create(null), mapB = Object.create(null);
    var i;
    for (i = 0; i < docA.elements.length; i++) mapA[docA.elements[i].id] = docA.elements[i];
    for (i = 0; i < docB.elements.length; i++) mapB[docB.elements[i].id] = docB.elements[i];

    var addedEls = [];
    for (i = 0; i < docB.elements.length; i++) {
      if (!mapA[docB.elements[i].id]) addedEls.push(docB.elements[i]);
    }

    var rebuild = Object.create(null);
    function markRebuild(id) {
      if (rebuild[id]) return;
      rebuild[id] = true;
      collectDescendants(mapA, id, rebuild);
      collectDescendants(mapB, id, rebuild);
    }
    // Removed elements (and their descendants, which the cascade delete in
    // replay would take with them) must be emitted as delete ops.
    for (i = 0; i < docA.elements.length; i++) {
      if (!mapB[docA.elements[i].id]) markRebuild(docA.elements[i].id);
    }

    var moveCands = [];
    var HANDLED = { id: 1, transform: 1, style: 1, text: 1, panelLayout: 1 };
    for (i = 0; i < docA.elements.length; i++) {
      var a = docA.elements[i];
      var b = mapB[a.id];
      if (!b || rebuild[a.id]) continue;
      var ta = a.transform || {}, tb = b.transform || {};
      var xCh = !deepEq(ta.x, tb.x), yCh = !deepEq(ta.y, tb.y);
      var wCh = !deepEq(ta.w, tb.w), hCh = !deepEq(ta.h, tb.h);
      var rCh = !deepEq(ta.rotation || 0, tb.rotation || 0);
      var textCh = !deepEq(a.text, b.text);
      var styleD = diffKeys(a.style, b.style);
      var plD = diffKeys(a.panelLayout, b.panelLayout);
      var otherCh = false;
      var keys = Object.create(null), kk;
      for (kk in a) keys[kk] = true;
      for (kk in b) keys[kk] = true;
      for (kk in keys) {
        if (HANDLED[kk]) continue;
        if (!deepEq(a[kk], b[kk])) { otherCh = true; break; }
      }
      if (!xCh && !yCh && !wCh && !hCh && !rCh && !textCh && !styleD.changed && !plD.changed && !otherCh) continue;
      if (otherCh || styleD.aOnly || plD.aOnly) { markRebuild(a.id); continue; }
      if (xCh || yCh) moveCands.push({ id: a.id, dx: (tb.x || 0) - (ta.x || 0), dy: (tb.y || 0) - (ta.y || 0) });
      if (wCh || hCh) ops.push({ op: "resize", targets: [a.id], w: tb.w != null ? tb.w : null, h: tb.h != null ? tb.h : null });
      if (rCh) ops.push({ op: "rotate", targets: [a.id], rotation: tb.rotation || 0 });
      if (textCh) ops.push({ op: "set_text", targets: [a.id], text: b.text });
      if (styleD.changed && Object.keys(styleD.patch).length) {
        ops.push({ op: "set_style", targets: [a.id], style: styleD.patch });
      }
      if (plD.changed && Object.keys(plD.patch).length) {
        ops.push({ op: "panel_layout", targets: [a.id], panel: plD.patch });
      }
      nMod++;
    }

    // Skip descendant moves that a container move already implies.
    var candById = Object.create(null);
    var ci;
    for (ci = 0; ci < moveCands.length; ci++) candById[moveCands[ci].id] = moveCands[ci];
    for (ci = 0; ci < moveCands.length; ci++) {
      var cand = moveCands[ci];
      var pid = mapB[cand.id] ? mapB[cand.id].parent_id : null;
      var implied = false;
      while (pid) {
        var pc = candById[pid];
        if (pc && pc.dx === cand.dx && pc.dy === cand.dy) { implied = true; break; }
        pid = mapB[pid] ? mapB[pid].parent_id : null;
      }
      if (implied) continue;
      if (cand.dx !== 0 || cand.dy !== 0) {
        ops.push({ op: "move", targets: [cand.id], x: null, y: null, dx: cand.dx, dy: cand.dy });
      }
    }

    // Deletes first (cascade covers descendants), containers before members.
    function hasAncestorIn(id, set, map) {
      var pid = map[id] ? map[id].parent_id : null;
      while (pid) {
        if (set[pid]) return true;
        pid = map[pid] ? map[pid].parent_id : null;
      }
      return false;
    }
    for (i = 0; i < docA.elements.length; i++) {
      var da = docA.elements[i];
      if (rebuild[da.id] && !hasAncestorIn(da.id, rebuild, mapA)) {
        ops.push({ op: "delete", targets: [da.id] });
        nDel++;
      }
    }

    // Adds next: rebuilt survivors and brand-new elements, parents first.
    var addSet = Object.create(null);
    for (var rid in rebuild) if (mapB[rid]) addSet[rid] = true;
    for (i = 0; i < addedEls.length; i++) addSet[addedEls[i].id] = true;
    function depthInB(el) {
      var d = 0;
      var pid = el.parent_id;
      while (pid && mapB[pid]) { d++; pid = mapB[pid].parent_id; }
      return d;
    }
    var addList = [];
    for (var aid in addSet) if (mapB[aid]) addList.push(mapB[aid]);
    addList.sort(function (x, y) { return depthInB(x) - depthInB(y); });
    for (i = 0; i < addList.length; i++) {
      var el = deepCopy(addList[i]);
      if (el.parent_id && !mapB[el.parent_id]) el.parent_id = null;
      ops.push({ op: "add_element", element: el });
      nAdd++;
    }

    // --- anchors ---
    var ancA = Object.create(null), ancB = Object.create(null);
    var listA = docA.anchors || [], listB = docB.anchors || [];
    for (i = 0; i < listA.length; i++) ancA[listA[i].id] = listA[i];
    for (i = 0; i < listB.length; i++) ancB[listB[i].id] = listB[i];
    for (i = 0; i < listA.length; i++) {
      if (!ancB[listA[i].id]) {
        ops.push({ op: "remove_anchor", anchor: { id: listA[i].id } });
        nAnchorDel++;
      }
    }
    var AKEYS = ["label", "bbox_norm", "bbox_mm", "note", "element_ids"];
    for (i = 0; i < listB.length; i++) {
      var ab = listB[i];
      if (!ancA[ab.id]) {
        ops.push({ op: "add_anchor", anchor: deepCopy(ab) });
        nAnchorAdd++;
        continue;
      }
      var aa = ancA[ab.id];
      var patch = {};
      for (var q = 0; q < AKEYS.length; q++) {
        if (!deepEq(aa[AKEYS[q]], ab[AKEYS[q]])) patch[AKEYS[q]] = deepCopy(ab[AKEYS[q]]);
      }
      if (Object.keys(patch).length) {
        patch.id = ab.id;
        ops.push({ op: "update_anchor", anchor: patch });
        nAnchorMod++;
      }
    }

    var parts = [];
    if (nAdd) parts.push("新增 " + nAdd + " 个元素");
    if (nDel) parts.push("删除 " + nDel + " 个元素");
    if (nMod) parts.push("修改 " + nMod + " 个元素");
    if (canvasChanged) parts.push("画布已修改");
    if (nAnchorAdd) parts.push("新增 " + nAnchorAdd + " 个锚点");
    if (nAnchorDel) parts.push("删除 " + nAnchorDel + " 个锚点");
    if (nAnchorMod) parts.push("更新 " + nAnchorMod + " 个锚点");
    var summary = parts.length ? parts.join("，") : "无结构差异";
    return { ops: ops, summary: summary };
  }

  // ------------------------------------------------------------------
  // Public: validate / validateAll
  // ------------------------------------------------------------------

  function numOrNull(v) { return v === null || typeof v === "number"; }

  // set_chart_properties 的 characterization 补丁逐键类型校验。
  // technique / fit_model / fit_source / peak_annotations 只接受用户申报的
  // 值：峰位与拟合模型不做任何推断，缺申报即校验失败，绝不默认 D/G、C-C。
  function validateCharPatch(patch, errors) {
    if (!patch || typeof patch !== "object" || Array.isArray(patch)) {
      errors.push("properties.characterization 必须是对象或 null");
      return;
    }
    var keys = Object.keys(patch);
    if (!keys.length) {
      errors.push("properties.characterization 不能为空对象");
      return;
    }
    for (var i = 0; i < keys.length; i++) {
      var k = keys[i], v = patch[k];
      if (CP_CHAR_KEYS.indexOf(k) < 0) {
        errors.push("characterization 不允许的键: " + safeStr(k));
        continue;
      }
      if (v === undefined) continue;
      switch (k) {
        case "technique":
        case "fit_model":
          if (typeof v !== "string" || !v.trim()) {
            errors.push("characterization." + k + " 必须是非空字符串（由用户申报）");
          }
          break;
        case "x_label":
        case "y_label":
          if (typeof v !== "string") errors.push("characterization." + k + " 必须是字符串");
          break;
        case "x_reverse":
        case "equal_aspect":
          if (typeof v !== "boolean") errors.push("characterization." + k + " 必须是布尔值");
          break;
        case "x_scale":
          if (CP_CHAR_X_SCALES.indexOf(v) < 0) {
            errors.push("characterization.x_scale 必须是 linear/log10");
          }
          break;
        case "normalize":
          if (CP_CHAR_NORMALIZE.indexOf(v) < 0) {
            errors.push("characterization.normalize 必须是 none/max_to_unity");
          }
          break;
        case "offset_each_series":
          if (typeof v !== "number" || !isFinite(v)) {
            errors.push("characterization.offset_each_series 必须是有限数字（仅表示视觉位置，不参与统计）");
          }
          break;
        case "fit_source":
          if (CP_FIT_SOURCES.indexOf(v) < 0) {
            errors.push("characterization.fit_source 必须是 provided_by_user_fit 或 fitted_in_app");
          }
          break;
        case "curves":
          if (!Array.isArray(v)) { errors.push("characterization.curves 必须是数组"); break; }
          for (var c = 0; c < v.length; c++) {
            var cv = v[c];
            if (!cv || typeof cv !== "object" || Array.isArray(cv)) {
              errors.push("curves[" + c + "] 必须是对象");
              continue;
            }
            var cks = Object.keys(cv);
            for (var ck = 0; ck < cks.length; ck++) {
              if (CP_CURVE_KEYS.indexOf(cks[ck]) < 0) {
                errors.push("curves[" + c + "] 不允许的键: " + safeStr(cks[ck]));
              }
            }
            if (CP_CURVE_ROLES.indexOf(cv.role) < 0) {
              errors.push("curves[" + c + "].role 必须是 fit/component/baseline");
            }
            if (typeof cv.column !== "string" || !cv.column.trim()) {
              errors.push("curves[" + c + "].column 必须是非空字符串（用户已导入的数据列）");
            }
            if (cv.label !== undefined && cv.label !== null && typeof cv.label !== "string") {
              errors.push("curves[" + c + "].label 必须是字符串");
            }
          }
          break;
        case "peak_annotations":
          if (!Array.isArray(v)) { errors.push("characterization.peak_annotations 必须是数组"); break; }
          var seenPeakIds = {};
          for (var p = 0; p < v.length; p++) {
            var pv = v[p];
            if (!pv || typeof pv !== "object" || Array.isArray(pv)) {
              errors.push("peak_annotations[" + p + "] 必须是对象");
              continue;
            }
            var pks = Object.keys(pv);
            for (var pk = 0; pk < pks.length; pk++) {
              if (pks[pk] !== "x" && pks[pk] !== "label" && pks[pk] !== "id") {
                errors.push("peak_annotations[" + p + "] 不允许的键: " + safeStr(pks[pk]));
              }
            }
            if (typeof pv.x !== "number" || !isFinite(pv.x)) {
              errors.push("peak_annotations[" + p + "].x 必须是有限数字（峰位只能由用户申报）");
            }
            if (typeof pv.label !== "string" || !pv.label.trim()) {
              errors.push("peak_annotations[" + p + "].label 必须是非空字符串");
            }
            if (pv.id !== undefined && pv.id !== null) {
              if (typeof pv.id !== "string" || !/^pk-[A-Za-z0-9-]{1,40}$/.test(pv.id)) {
                errors.push("peak_annotations[" + p + "].id 必须是 pk- 前缀的稳定 id");
              } else if (seenPeakIds[pv.id]) {
                errors.push("peak_annotations[" + p + "].id 重复：" + pv.id);
              } else {
                seenPeakIds[pv.id] = true;
              }
            }
          }
          break;
      }
    }
  }

  // R04：presentation 补丁逐键类型校验。样式值非法立即报错；series/peaks
  // 键只需匹配稳定键模式（存在性由渲染时的匹配决定，缺数据时覆盖保留）。
  function isHexColor(v) {
    return typeof v === "string" && /^#[0-9a-fA-F]{3,8}$/.test(v);
  }

  function validatePresTextStyle(v, where, errors) {
    if (v === null) return; // null = 恢复继承
    if (typeof v !== "object" || Array.isArray(v)) {
      errors.push(where + " 必须是对象或 null");
      return;
    }
    Object.keys(v).forEach(function (k) {
      if (CP_PRES_TEXT_KEYS.indexOf(k) < 0) errors.push(where + " 不允许的键: " + safeStr(k));
    });
    if (v.fontSizePt !== undefined && v.fontSizePt !== null &&
        (typeof v.fontSizePt !== "number" || !(v.fontSizePt >= 1 && v.fontSizePt <= 200))) {
      errors.push(where + ".fontSizePt 必须是 1–200 的数字");
    }
    if (v.color !== undefined && v.color !== null && !isHexColor(v.color)) {
      errors.push(where + ".color 必须是 #hex 颜色");
    }
    if (v.fontWeight !== undefined && v.fontWeight !== null &&
        ["normal", "bold"].indexOf(v.fontWeight) < 0) {
      errors.push(where + ".fontWeight 必须是 normal/bold");
    }
  }

  function validatePresentationPatch(patch, errors) {
    if (patch === null) return; // 整块清除
    if (typeof patch !== "object" || Array.isArray(patch)) {
      errors.push("properties.presentation 必须是对象或 null");
      return;
    }
    Object.keys(patch).forEach(function (k) {
      if (CP_PRES_KEYS.indexOf(k) < 0) {
        errors.push("presentation 不允许的键: " + safeStr(k));
      }
    });
    if (patch.version !== undefined && patch.version !== 1) {
      errors.push("presentation.version 只能是 1");
    }
    if (patch.axes !== undefined && patch.axes !== null) {
      if (typeof patch.axes !== "object" || Array.isArray(patch.axes)) {
        errors.push("presentation.axes 必须是对象");
      } else {
        Object.keys(patch.axes).forEach(function (ax) {
          if (CP_PRES_AXIS_KEYS.indexOf(ax) < 0) {
            errors.push("presentation.axes 不允许的轴: " + safeStr(ax));
            return;
          }
          var axv = patch.axes[ax];
          if (axv === null) return;
          if (typeof axv !== "object" || Array.isArray(axv)) {
            errors.push("presentation.axes." + ax + " 必须是对象或 null");
            return;
          }
          Object.keys(axv).forEach(function (part) {
            if (CP_PRES_AXIS_PART_KEYS.indexOf(part) < 0) {
              errors.push("presentation.axes." + ax + " 不允许的键: " + safeStr(part));
              return;
            }
            var tv = axv[part];
            if (part === "tick" && tv && typeof tv === "object" && !Array.isArray(tv)) {
              // R6：tick 额外允许 hidden:true（隐藏刻度线与刻度数字，轴标题保留）
              Object.keys(tv).forEach(function (tk) {
                if (tk === "hidden") {
                  if (typeof tv.hidden !== "boolean") {
                    errors.push("presentation.axes." + ax + ".tick.hidden 必须是 true/false");
                  }
                } else if (CP_PRES_TEXT_KEYS.indexOf(tk) < 0) {
                  errors.push("presentation.axes." + ax + ".tick 不允许的键: " + safeStr(tk));
                }
              });
              var tk2 = {};
              Object.keys(tv).forEach(function (tk3) { if (tk3 !== "hidden") tk2[tk3] = tv[tk3]; });
              validatePresTextStyle(tk2, "presentation.axes." + ax + ".tick", errors);
            } else {
              validatePresTextStyle(tv, "presentation.axes." + ax + "." + part, errors);
            }
          });
        });
      }
    }
    if (patch.legend !== undefined && patch.legend !== null) {
      if (typeof patch.legend !== "object" || Array.isArray(patch.legend)) {
        errors.push("presentation.legend 必须是对象或 null");
      } else {
        Object.keys(patch.legend).forEach(function (k) {
          if (CP_PRES_LEGEND_KEYS.indexOf(k) < 0) {
            errors.push("presentation.legend 不允许的键: " + safeStr(k));
          }
        });
        if (patch.legend.position !== undefined && patch.legend.position !== null &&
            CP_PRES_LEGEND_POS.indexOf(patch.legend.position) < 0) {
          errors.push("presentation.legend.position 必须是 " + CP_PRES_LEGEND_POS.join("/"));
        }
        if (patch.legend.fontSizePt !== undefined && patch.legend.fontSizePt !== null &&
            (typeof patch.legend.fontSizePt !== "number" ||
              !(patch.legend.fontSizePt >= 1 && patch.legend.fontSizePt <= 200))) {
          errors.push("presentation.legend.fontSizePt 必须是 1–200 的数字");
        }
        if (patch.legend.color !== undefined && patch.legend.color !== null &&
            !isHexColor(patch.legend.color)) {
          errors.push("presentation.legend.color 必须是 #hex 颜色");
        }
        if (patch.legend.frame !== undefined && patch.legend.frame !== null &&
            typeof patch.legend.frame !== "boolean") {
          errors.push("presentation.legend.frame 必须是 true/false");
        }
      }
    }
    if (patch.series !== undefined && patch.series !== null) {
      if (typeof patch.series !== "object" || Array.isArray(patch.series)) {
        errors.push("presentation.series 必须是 {稳定系列键: 样式|null}");
      } else {
        Object.keys(patch.series).forEach(function (key) {
          if (!CP_PRES_KEY_PATTERN(key)) {
            errors.push("presentation.series 的键不符合稳定键格式: " + safeStr(key));
            return;
          }
          var sv = patch.series[key];
          if (sv === null) return; // null = 恢复继承
          if (typeof sv !== "object" || Array.isArray(sv)) {
            errors.push("presentation.series." + key + " 必须是对象或 null");
            return;
          }
          Object.keys(sv).forEach(function (k) {
            if (CP_PRES_SERIES_KEYS.indexOf(k) < 0) {
              errors.push("presentation.series." + key + " 不允许的键: " + safeStr(k));
            }
          });
          if (sv.stroke !== undefined && sv.stroke !== null && !isHexColor(sv.stroke)) {
            errors.push("presentation.series." + key + ".stroke 必须是 #hex 颜色");
          }
          if (sv.strokeWidthPt !== undefined && sv.strokeWidthPt !== null &&
              (typeof sv.strokeWidthPt !== "number" ||
                !(sv.strokeWidthPt >= 0.1 && sv.strokeWidthPt <= 20))) {
            errors.push("presentation.series." + key + ".strokeWidthPt 必须是 0.1–20 的数字");
          }
          if (sv.dash !== undefined && sv.dash !== null &&
              (typeof sv.dash !== "string" || sv.dash.length > 40 || !/^[\d\s.,]*$/.test(sv.dash))) {
            errors.push("presentation.series." + key + ".dash 必须是如 \"4 2\" 的虚线样式");
          }
          if (sv.marker !== undefined && sv.marker !== null &&
              CP_PRES_MARKERS.indexOf(sv.marker) < 0) {
            errors.push("presentation.series." + key + ".marker 必须是 " + CP_PRES_MARKERS.join("/"));
          }
          if (sv.markerSizePt !== undefined && sv.markerSizePt !== null &&
              (typeof sv.markerSizePt !== "number" ||
                !(sv.markerSizePt >= 0.5 && sv.markerSizePt <= 40))) {
            errors.push("presentation.series." + key + ".markerSizePt 必须是 0.5–40 的数字");
          }
          if (sv.opacity !== undefined && sv.opacity !== null &&
              (typeof sv.opacity !== "number" || !(sv.opacity >= 0.05 && sv.opacity <= 1))) {
            errors.push("presentation.series." + key + ".opacity 必须是 0.05–1 的数字");
          }
          if (sv.hatch !== undefined && sv.hatch !== null &&
              CP_PRES_HATCH.indexOf(sv.hatch) < 0) {
            errors.push("presentation.series." + key + ".hatch 必须是 " + CP_PRES_HATCH.join("/") + " 之一");
          }
          if (sv.markerFill !== undefined && sv.markerFill !== null &&
              CP_PRES_MARKER_FILL.indexOf(sv.markerFill) < 0) {
            errors.push("presentation.series." + key + ".markerFill 必须是 solid/hollow 之一");
          }
        });
      }
    }
    if (patch.peaks !== undefined && patch.peaks !== null) {
      if (typeof patch.peaks !== "object" || Array.isArray(patch.peaks)) {
        errors.push("presentation.peaks 必须是 {峰标注id: 样式|null}");
      } else {
        Object.keys(patch.peaks).forEach(function (id) {
          if (!/^pk-[A-Za-z0-9-]{1,40}$/.test(id)) {
            errors.push("presentation.peaks 的键必须是 pk- 前缀的峰标注 id: " + safeStr(id));
            return;
          }
          var pv = patch.peaks[id];
          if (pv === null) return;
          if (typeof pv !== "object" || Array.isArray(pv)) {
            errors.push("presentation.peaks." + id + " 必须是对象或 null");
            return;
          }
          Object.keys(pv).forEach(function (k) {
            if (CP_PRES_PEAK_KEYS.indexOf(k) < 0) {
              errors.push("presentation.peaks." + id + " 不允许的键: " + safeStr(k));
            }
          });
          if (pv.color !== undefined && pv.color !== null && !isHexColor(pv.color)) {
            errors.push("presentation.peaks." + id + ".color 必须是 #hex 颜色");
          }
          if (pv.fontSizePt !== undefined && pv.fontSizePt !== null &&
              (typeof pv.fontSizePt !== "number" || !(pv.fontSizePt >= 1 && pv.fontSizePt <= 200))) {
            errors.push("presentation.peaks." + id + ".fontSizePt 必须是 1–200 的数字");
          }
        });
      }
    }
    if (patch.plot !== undefined && patch.plot !== null) {
      if (typeof patch.plot !== "object" || Array.isArray(patch.plot)) {
        errors.push("presentation.plot 必须是对象或 null");
      } else {
        Object.keys(patch.plot).forEach(function (k) {
          if (CP_PRES_PLOT_KEYS.indexOf(k) < 0) {
            errors.push("presentation.plot 不允许的键: " + safeStr(k));
          }
        });
        var pv2 = patch.plot;
        if (pv2.frame !== undefined && pv2.frame !== null &&
            CP_PRES_PLOT_FRAME.indexOf(pv2.frame) < 0) {
          errors.push("presentation.plot.frame 必须是 " + CP_PRES_PLOT_FRAME.join("/"));
        }
        if (pv2.tickDirection !== undefined && pv2.tickDirection !== null &&
            CP_PRES_PLOT_TICKDIR.indexOf(pv2.tickDirection) < 0) {
          errors.push("presentation.plot.tickDirection 必须是 " + CP_PRES_PLOT_TICKDIR.join("/"));
        }
        if (pv2.mirrorTicks !== undefined && pv2.mirrorTicks !== null &&
            typeof pv2.mirrorTicks !== "boolean") {
          errors.push("presentation.plot.mirrorTicks 必须是布尔值或 null");
        }
        if (pv2.minorTicks !== undefined && pv2.minorTicks !== null &&
            typeof pv2.minorTicks !== "boolean") {
          errors.push("presentation.plot.minorTicks 必须是布尔值或 null");
        }
        if (pv2.axisWidthPt !== undefined && pv2.axisWidthPt !== null &&
            (typeof pv2.axisWidthPt !== "number" || !(pv2.axisWidthPt >= 0 && pv2.axisWidthPt <= 5))) {
          errors.push("presentation.plot.axisWidthPt 必须是 0–5 的数字（0 表示不画轴线）");
        }
        if (pv2.tickLengthPt !== undefined && pv2.tickLengthPt !== null &&
            (typeof pv2.tickLengthPt !== "number" || !(pv2.tickLengthPt >= 0 && pv2.tickLengthPt <= 20))) {
          errors.push("presentation.plot.tickLengthPt 必须是 0–20 的数字");
        }
        if (pv2.markerSizePt !== undefined && pv2.markerSizePt !== null &&
            (typeof pv2.markerSizePt !== "number" || !(pv2.markerSizePt >= 0.5 && pv2.markerSizePt <= 40))) {
          errors.push("presentation.plot.markerSizePt 必须是 0.5–40 的数字");
        }
        if (pv2.lineWidthPt !== undefined && pv2.lineWidthPt !== null &&
            (typeof pv2.lineWidthPt !== "number" || !(pv2.lineWidthPt >= 0.1 && pv2.lineWidthPt <= 20))) {
          errors.push("presentation.plot.lineWidthPt 必须是 0.1–20 的数字");
        }
        if (pv2.markerFill !== undefined && pv2.markerFill !== null &&
            CP_PRES_MARKER_FILL.indexOf(pv2.markerFill) < 0) {
          errors.push("presentation.plot.markerFill 必须是 " + CP_PRES_MARKER_FILL.join("/"));
        }
        if (pv2.markerCycle !== undefined && pv2.markerCycle !== null) {
          if (!Array.isArray(pv2.markerCycle) || !pv2.markerCycle.length ||
              pv2.markerCycle.length > 12 ||
              pv2.markerCycle.some(function (m) { return CP_PRES_MARKERS.indexOf(m) < 0; })) {
            errors.push("presentation.plot.markerCycle 必须是 1–12 个 " + CP_PRES_MARKERS.join("/") + " 组成的数组");
          }
        }
        if (pv2.dashCycle !== undefined && pv2.dashCycle !== null) {
          if (!Array.isArray(pv2.dashCycle) || !pv2.dashCycle.length ||
              pv2.dashCycle.length > 12 ||
              pv2.dashCycle.some(function (d) { return CP_PRES_DASH_CYCLE.indexOf(d) < 0; })) {
            errors.push("presentation.plot.dashCycle 必须是 1–12 个 " + CP_PRES_DASH_CYCLE.join("/") + " 组成的数组");
          }
        }
        if (pv2.background !== undefined && pv2.background !== null && !isHexColor(pv2.background)) {
          errors.push("presentation.plot.background 必须是 #hex 颜色或 null");
        }
        if (pv2.gridColor !== undefined && pv2.gridColor !== null && !isHexColor(pv2.gridColor)) {
          errors.push("presentation.plot.gridColor 必须是 #hex 颜色或 null");
        }
        // R6：渐变系列色 / 分峰填充 / 误差带
        if (pv2.componentFill !== undefined && pv2.componentFill !== null &&
            typeof pv2.componentFill !== "boolean") {
          errors.push("presentation.plot.componentFill 必须是 true/false");
        }
        if (pv2.peakLabels != null && pv2.peakLabels !== "near") {
          errors.push("presentation.plot.peakLabels 仅允许 near 或 null");
        }
        if (pv2.breakAtMissing != null && typeof pv2.breakAtMissing !== "boolean") {
          errors.push("presentation.plot.breakAtMissing 必须是 true/false");
        }
        if (pv2.lineOrder != null && CP_PRES_LINE_ORDER.indexOf(pv2.lineOrder) < 0) {
          errors.push("presentation.plot.lineOrder 仅允许 input、x 或 null");
        }
        if (pv2.errorStyle !== undefined && pv2.errorStyle !== null &&
            CP_PRES_ERROR_STYLE.indexOf(pv2.errorStyle) < 0) {
          errors.push("presentation.plot.errorStyle 必须是 " + CP_PRES_ERROR_STYLE.join("/"));
        }
        if (pv2.seriesColors !== undefined && pv2.seriesColors !== null) {
          var sc = pv2.seriesColors;
          if (typeof sc !== "object" || Array.isArray(sc) || sc.mode !== "gradient") {
            errors.push("presentation.plot.seriesColors 目前仅支持 {mode:\"gradient\",palette:<配色id>,reverse?,colorbar?}");
          } else {
            if (typeof sc.palette !== "string" || !sc.palette) {
              errors.push("presentation.plot.seriesColors.palette 必须是非空配色 id");
            } else {
              var FPsc = global.FigPalette;
              var scOk = false;
              try {
                scOk = !!(FPsc && typeof FPsc.colors === "function" && FPsc.colors(sc.palette));
              } catch (eSc) { scOk = false; }
              if (!scOk) errors.push("presentation.plot.seriesColors.palette 配色不存在: " + safeStr(sc.palette));
            }
            if (sc.reverse !== undefined && sc.reverse !== null && typeof sc.reverse !== "boolean") {
              errors.push("presentation.plot.seriesColors.reverse 必须是 true/false");
            }
            if (sc.colorbar !== undefined && sc.colorbar !== null) {
              var cb = sc.colorbar;
              if (typeof cb !== "object" || Array.isArray(cb) || typeof cb.show !== "boolean") {
                errors.push("presentation.plot.seriesColors.colorbar 必须是 {show:bool,label?,min?,max?}");
              } else {
                if (cb.label !== undefined && cb.label !== null && typeof cb.label !== "string") {
                  errors.push("presentation.plot.seriesColors.colorbar.label 必须是字符串");
                }
                ["min", "max"].forEach(function (k3) {
                  if (cb[k3] !== undefined && cb[k3] !== null &&
                      (typeof cb[k3] !== "number" || !isFinite(cb[k3]))) {
                    errors.push("presentation.plot.seriesColors.colorbar." + k3 + " 必须是数字或 null");
                  }
                });
                if (cb.min != null && cb.max != null && !(cb.min < cb.max)) {
                  errors.push("presentation.plot.seriesColors.colorbar.min 必须小于 max");
                }
              }
            }
          }
        }
      }
    }
    if (patch.points !== undefined && patch.points !== null) {
      if (typeof patch.points !== "object" || Array.isArray(patch.points)) {
        errors.push("presentation.points 必须是 {标记键: 样式|null}");
      } else {
        var pointKeys = Object.keys(patch.points);
        if (pointKeys.length > CP_PRES_POINTS_MAX) {
          errors.push("presentation.points 单次最多 " + CP_PRES_POINTS_MAX + " 个键");
        }
        pointKeys.forEach(function (key) {
          if (!isPresKey(key)) {
            errors.push("presentation.points 的键不符合标记键格式: " + safeStr(key));
            return;
          }
          var pv3 = patch.points[key];
          if (pv3 === null) return;
          if (typeof pv3 !== "object" || Array.isArray(pv3)) {
            errors.push("presentation.points." + key + " 必须是对象或 null");
            return;
          }
          Object.keys(pv3).forEach(function (k) {
            if (CP_PRES_POINT_KEYS.indexOf(k) < 0) {
              errors.push("presentation.points." + key + " 不允许的键: " + safeStr(k));
            }
          });
          if (pv3.fill !== undefined && pv3.fill !== null && !isHexColor(pv3.fill)) {
            errors.push("presentation.points." + key + ".fill 必须是 #hex 颜色");
          }
          if (pv3.stroke !== undefined && pv3.stroke !== null && !isHexColor(pv3.stroke)) {
            errors.push("presentation.points." + key + ".stroke 必须是 #hex 颜色");
          }
          if (pv3.sizePt !== undefined && pv3.sizePt !== null &&
              (typeof pv3.sizePt !== "number" || !(pv3.sizePt >= 0.5 && pv3.sizePt <= 40))) {
            errors.push("presentation.points." + key + ".sizePt 必须是 0.5–40 的数字");
          }
          if (pv3.opacity !== undefined && pv3.opacity !== null &&
              (typeof pv3.opacity !== "number" || !(pv3.opacity >= 0.05 && pv3.opacity <= 1))) {
            errors.push("presentation.points." + key + ".opacity 必须是 0.05–1 的数字");
          }
          if (pv3.marker !== undefined && pv3.marker !== null &&
              CP_PRES_POINT_MARKERS.indexOf(pv3.marker) < 0) {
            errors.push("presentation.points." + key + ".marker 必须是 " + CP_PRES_POINT_MARKERS.join("/"));
          }
          if (pv3.strokeWidthPt !== undefined && pv3.strokeWidthPt !== null &&
              (typeof pv3.strokeWidthPt !== "number" || !(pv3.strokeWidthPt >= 0 && pv3.strokeWidthPt <= 10))) {
            errors.push("presentation.points." + key + ".strokeWidthPt 必须是 0–10 的数字");
          }
        });
      }
    }
  }

  // R5：apply_chart_style 内联 style token 校验（与 presets/styles.json 同构）。
  // 只校验类型/枚举/范围；palette 是否存在由应用时按需检查。
  function validateChartStyleTokens(st, where, errors) {
    if (typeof st !== "object" || st === null || Array.isArray(st)) {
      errors.push(where + " 必须是风格 token 对象");
      return;
    }
    Object.keys(st).forEach(function (k) {
      if (CS_TOKEN_KEYS.indexOf(k) < 0) {
        errors.push(where + " 不允许的键: " + safeStr(k));
      }
    });
    if (st.id !== undefined && st.id !== null &&
        (typeof st.id !== "string" || !/^[a-z0-9][a-z0-9-]{0,60}$/.test(st.id))) {
      errors.push(where + ".id 必须是小写字母/数字/连字符组成的字符串");
    }
    if (st.name !== undefined && st.name !== null &&
        (typeof st.name !== "string" || st.name.length > 40)) {
      errors.push(where + ".name 必须是不超过 40 字的字符串");
    }
    if (st.tags !== undefined && st.tags !== null &&
        (!Array.isArray(st.tags) || st.tags.length > 12 ||
         st.tags.some(function (t) { return typeof t !== "string" || t.length > 20; }))) {
      errors.push(where + ".tags 必须是不超过 12 个短字符串的数组");
    }
    if (st.font !== undefined && st.font !== null) {
      var f = st.font;
      if (typeof f !== "object" || Array.isArray(f)) {
        errors.push(where + ".font 必须是对象或 null");
      } else {
        Object.keys(f).forEach(function (k) {
          if (CS_FONT_KEYS.indexOf(k) < 0) errors.push(where + ".font 不允许的键: " + safeStr(k));
        });
        if (f.family !== undefined && f.family !== null &&
            (typeof f.family !== "string" || f.family.length > 80)) {
          errors.push(where + ".font.family 必须是不超过 80 字的字符串");
        }
        ["basePt", "tickPt"].forEach(function (k) {
          if (f[k] !== undefined && f[k] !== null &&
              (typeof f[k] !== "number" || !(f[k] >= 1 && f[k] <= 200))) {
            errors.push(where + ".font." + k + " 必须是 1–200 的数字");
          }
        });
        ["titleWeight", "tickWeight"].forEach(function (k) {
          if (f[k] !== undefined && f[k] !== null && CS_WEIGHT.indexOf(f[k]) < 0) {
            errors.push(where + ".font." + k + " 必须是 " + CS_WEIGHT.join("/"));
          }
        });
      }
    }
    if (st.palette !== undefined && st.palette !== null &&
        (typeof st.palette !== "string" || !st.palette)) {
      errors.push(where + ".palette 必须是非空字符串或 null");
    }
    if (st.plot !== undefined && st.plot !== null) {
      var pl = st.plot;
      if (typeof pl !== "object" || Array.isArray(pl)) {
        errors.push(where + ".plot 必须是对象或 null");
      } else {
        if (pl.lineOrder !== undefined) {
          errors.push(where + ".plot.lineOrder 不属于视觉风格，请通过 set_chart_properties 指定");
        }
        var pseudo = { plot: pl };
        var sub = [];
        validatePresentationPatch(pseudo, sub);
        sub.forEach(function (m) { errors.push(where + "." + m); });
      }
    }
    if (st.markers !== undefined && st.markers !== null) {
      var mk = st.markers;
      if (typeof mk !== "object" || Array.isArray(mk)) {
        errors.push(where + ".markers 必须是对象或 null");
      } else {
        Object.keys(mk).forEach(function (k) {
          if (k !== "cycle" && k !== "fill") errors.push(where + ".markers 不允许的键: " + safeStr(k));
        });
        if (mk.cycle !== undefined && mk.cycle !== null &&
            (!Array.isArray(mk.cycle) || !mk.cycle.length || mk.cycle.length > 12 ||
             mk.cycle.some(function (m) { return CP_PRES_MARKERS.indexOf(m) < 0; }))) {
          errors.push(where + ".markers.cycle 必须是 1–12 个 " + CP_PRES_MARKERS.join("/") + " 组成的数组");
        }
        if (mk.fill !== undefined && mk.fill !== null &&
            CP_PRES_MARKER_FILL.indexOf(mk.fill) < 0) {
          errors.push(where + ".markers.fill 必须是 " + CP_PRES_MARKER_FILL.join("/"));
        }
      }
    }
    if (st.dashes !== undefined && st.dashes !== null &&
        (!Array.isArray(st.dashes) || !st.dashes.length || st.dashes.length > 12 ||
         st.dashes.some(function (d) { return CP_PRES_DASH_CYCLE.indexOf(d) < 0; }))) {
      errors.push(where + ".dashes 必须是 1–12 个 " + CP_PRES_DASH_CYCLE.join("/") + " 组成的数组");
    }
    if (st.legend !== undefined && st.legend !== null) {
      var lg = st.legend;
      if (typeof lg !== "object" || Array.isArray(lg)) {
        errors.push(where + ".legend 必须是对象或 null");
      } else {
        Object.keys(lg).forEach(function (k) {
          if (k !== "position" && k !== "frame") errors.push(where + ".legend 不允许的键: " + safeStr(k));
        });
        if (lg.position !== undefined && lg.position !== null &&
            CP_PRES_LEGEND_POS.indexOf(lg.position) < 0) {
          errors.push(where + ".legend.position 必须是 " + CP_PRES_LEGEND_POS.join("/"));
        }
        if (lg.frame !== undefined && lg.frame !== null && typeof lg.frame !== "boolean") {
          errors.push(where + ".legend.frame 必须是 true/false");
        }
      }
    }
    if (st.grid !== undefined && st.grid !== null) {
      var gd = st.grid;
      if (typeof gd !== "object" || Array.isArray(gd)) {
        errors.push(where + ".grid 必须是对象或 null");
      } else {
        Object.keys(gd).forEach(function (k) {
          if (k !== "show" && k !== "color") errors.push(where + ".grid 不允许的键: " + safeStr(k));
        });
        if (gd.show !== undefined && gd.show !== null && typeof gd.show !== "boolean") {
          errors.push(where + ".grid.show 必须是 true/false");
        }
        if (gd.color !== undefined && gd.color !== null && !isHexColor(gd.color)) {
          errors.push(where + ".grid.color 必须是 #hex 颜色");
        }
      }
    }
    if (st.background !== undefined && st.background !== null && !isHexColor(st.background)) {
      errors.push(where + ".background 必须是 #hex 颜色或 null");
    }
    if (st.palette !== undefined && st.palette !== null &&
        typeof st.palette === "string" && st.palette) {
      var FPv = global.FigPalette;
      var pvOk = false;
      try {
        pvOk = !!(FPv && typeof FPv.colors === "function" && FPv.colors(st.palette));
      } catch (e) { pvOk = false; }
      if (!pvOk) errors.push(where + ".palette 调色板不存在: " + safeStr(st.palette));
    }
  }

  // R04：presentation 深合并（null 删除语义）。返回是否变化。
  function cpPatchPresentation(current, patch) {
    var next = (current && typeof current === "object" && !Array.isArray(current))
      ? deepCopy(current) : { version: 1 };
    if (patch === null) {
      return Object.keys(next).length ? null : next; // 整块清除
    }
    var changed = false;
    if (patch.axes) {
      next.axes = next.axes || {};
      CP_PRES_AXIS_KEYS.forEach(function (ax) {
        var pax = patch.axes[ax];
        if (pax === undefined) return;
        if (pax === null) {
          if (next.axes[ax] !== undefined) { delete next.axes[ax]; changed = true; }
          return;
        }
        var target = next.axes[ax] || {};
        CP_PRES_AXIS_PART_KEYS.forEach(function (part) {
          var pv = pax[part];
          if (pv === undefined) return;
          if (pv === null) {
            if (target[part] !== undefined) { delete target[part]; changed = true; }
            return;
          }
          var sub = target[part] || {};
          var subKeys = part === "tick"
            ? CP_PRES_TEXT_KEYS.concat(["hidden"]) : CP_PRES_TEXT_KEYS;
          subKeys.forEach(function (k) {
            if (pv[k] === undefined) return;
            if (pv[k] === null) {
              if (sub[k] !== undefined) { delete sub[k]; changed = true; }
            } else if (sub[k] !== pv[k]) {
              sub[k] = pv[k]; changed = true;
            }
          });
          if (Object.keys(sub).length) target[part] = sub;
          else if (target[part] !== undefined) { delete target[part]; changed = true; }
        });
        if (Object.keys(target).length) next.axes[ax] = target;
        else if (next.axes[ax] !== undefined) { delete next.axes[ax]; changed = true; }
      });
      if (!Object.keys(next.axes).length) delete next.axes;
    }
    if (patch.legend) {
      next.legend = next.legend || {};
      CP_PRES_LEGEND_KEYS.forEach(function (k) {
        var v = patch.legend[k];
        if (v === undefined) return;
        if (v === null) {
          if (next.legend[k] !== undefined) { delete next.legend[k]; changed = true; }
        } else if (next.legend[k] !== v) {
          next.legend[k] = v; changed = true;
        }
      });
      if (!Object.keys(next.legend).length) delete next.legend;
    }
    if (patch.series) {
      next.series = next.series || {};
      Object.keys(patch.series).forEach(function (key) {
        var v = patch.series[key];
        if (v === null) {
          if (next.series[key] !== undefined) { delete next.series[key]; changed = true; }
          return;
        }
        var sub = next.series[key] || {};
        CP_PRES_SERIES_KEYS.forEach(function (k) {
          if (v[k] === undefined) return;
          if (v[k] === null) {
            if (sub[k] !== undefined) { delete sub[k]; changed = true; }
          } else if (sub[k] !== v[k]) {
            sub[k] = v[k]; changed = true;
          }
        });
        if (Object.keys(sub).length) next.series[key] = sub;
        else if (next.series[key] !== undefined) { delete next.series[key]; changed = true; }
      });
      if (!Object.keys(next.series).length) delete next.series;
    }
    if (patch.peaks) {
      next.peaks = next.peaks || {};
      Object.keys(patch.peaks).forEach(function (id) {
        var v = patch.peaks[id];
        if (v === null) {
          if (next.peaks[id] !== undefined) { delete next.peaks[id]; changed = true; }
          return;
        }
        var sub = next.peaks[id] || {};
        CP_PRES_PEAK_KEYS.forEach(function (k) {
          if (v[k] === undefined) return;
          if (v[k] === null) {
            if (sub[k] !== undefined) { delete sub[k]; changed = true; }
          } else if (sub[k] !== v[k]) {
            sub[k] = v[k]; changed = true;
          }
        });
        if (Object.keys(sub).length) next.peaks[id] = sub;
        else if (next.peaks[id] !== undefined) { delete next.peaks[id]; changed = true; }
      });
      if (!Object.keys(next.peaks).length) delete next.peaks;
    }
    if (patch.plot === null) {
      if (next.plot !== undefined) { delete next.plot; changed = true; }
    } else if (patch.plot) {
      next.plot = next.plot || {};
      CP_PRES_PLOT_KEYS.forEach(function (k) {
        var v = patch.plot[k];
        if (v === undefined) return;
        if (v === null) {
          if (next.plot[k] !== undefined) { delete next.plot[k]; changed = true; }
        } else if (k === "seriesColors") {
          // R6：嵌套对象按值比较并深拷贝，避免与 op 载荷共享引用
          if (!deepEq(next.plot[k] || null, v)) {
            next.plot[k] = deepCopy(v); changed = true;
          }
        } else if (next.plot[k] !== v) {
          next.plot[k] = v; changed = true;
        }
      });
      if (!Object.keys(next.plot).length) delete next.plot;
    }
    if (patch.points === null) {
      if (next.points !== undefined) { delete next.points; changed = true; }
    } else if (patch.points) {
      next.points = next.points || {};
      Object.keys(patch.points).forEach(function (key) {
        var v = patch.points[key];
        if (v === null) {
          if (next.points[key] !== undefined) { delete next.points[key]; changed = true; }
          return;
        }
        var sub = next.points[key] || {};
        CP_PRES_POINT_KEYS.forEach(function (k) {
          if (v[k] === undefined) return;
          if (v[k] === null) {
            if (sub[k] !== undefined) { delete sub[k]; changed = true; }
          } else if (sub[k] !== v[k]) {
            sub[k] = v[k]; changed = true;
          }
        });
        if (Object.keys(sub).length) next.points[key] = sub;
        else if (next.points[key] !== undefined) { delete next.points[key]; changed = true; }
      });
      if (!Object.keys(next.points).length) delete next.points;
    }
    return changed ? next : current;
  }

  function checkTargets(op, doc, errors) {
    var raw = op.targets;
    if (!Array.isArray(raw) || raw.length === 0) {
      errors.push("缺少 targets");
      return;
    }
    var F = global.FigDoc;
    var i, t;
    for (i = 0; i < raw.length; i++) {
      t = raw[i];
      if (typeof t === "string") {
        if (t.charAt(0) === "@") {
          if (!findAnchor(doc, t.slice(1))) errors.push("锚点不存在: " + t);
        } else if (!F.get(doc, t)) {
          errors.push("目标不存在: " + t);
        }
      } else if (t && typeof t === "object") {
        if (t.kind === "type") {
          if (!t.type || ELEMENT_TYPES.indexOf(t.type) < 0) {
            errors.push("未知元素类型: " + safeStr(t.type));
          }
        } else if (t.kind !== "all") {
          errors.push("无法识别的选择器: " + safeStr(t));
        }
      } else {
        errors.push("无法识别的目标: " + safeStr(t));
      }
    }
    try {
      if (!resolveTargets(doc, raw).length) errors.push("targets 未解析到任何元素");
    } catch (e) {
      errors.push(e.message);
    }
  }

  function checkResolvedTypes(op, doc, errors, type) {
    try {
      var ids = resolveTargets(doc, op.targets);
      for (var i = 0; i < ids.length; i++) {
        var el = global.FigDoc.get(doc, ids[i]);
        if (el && el.type !== type) {
          errors.push("目标 " + ids[i] + " 不是 " + type + " 元素");
        }
      }
    } catch (e) {
      errors.push(e.message);
    }
  }

  function validate(op, doc) {
    if (!doc || typeof doc !== "object" || Array.isArray(doc)) {
      return { ok: false, errors: ["doc 不能为空"] };
    }
    if (!global.FigDoc) return { ok: false, errors: ["FigDoc 未加载，无法校验"] };
    if (!op || typeof op !== "object" || Array.isArray(op)) {
      return { ok: false, errors: ["op 必须是对象"] };
    }
    var errors = [];
    var type = op.op;
    if (typeof type !== "string" || OP_TYPES.indexOf(type) < 0) {
      return { ok: false, errors: ["未知操作类型: " + safeStr(type)] };
    }
    var F = global.FigDoc;

    if (TARGET_OPS.indexOf(type) >= 0) checkTargets(op, doc, errors);

    var i;
    switch (type) {
      case "move":
        if (op.dx == null && op.dy == null && op.x == null && op.y == null) {
          errors.push("move 需要 dx/dy 或 x/y");
        }
        ["dx", "dy"].forEach(function (k) {
          if (op[k] != null && typeof op[k] !== "number") errors.push(k + " 必须是数字");
        });
        ["x", "y"].forEach(function (k) {
          if (op[k] !== undefined && !numOrNull(op[k])) errors.push(k + " 必须是数字或 null");
        });
        break;
      case "resize":
        if (op.w == null && op.h == null) errors.push("resize 需要 w 或 h");
        ["w", "h"].forEach(function (k) {
          if (op[k] != null && (typeof op[k] !== "number" || op[k] <= 0)) {
            errors.push("resize 的 " + k + " 必须是大于 0 的数字");
          }
        });
        break;
      case "rotate":
        if (op.rotation == null && op.angle == null) errors.push("rotate 需要 rotation 或 angle");
        if (op.rotation !== undefined && op.rotation !== null && typeof op.rotation !== "number") {
          errors.push("rotation 必须是数字或 null");
        }
        if (op.angle != null && typeof op.angle !== "number") errors.push("angle 必须是数字");
        break;
      case "set_text":
        if (typeof op.text !== "string") errors.push("set_text 需要字符串 text");
        checkResolvedTypes(op, doc, errors, "text");
        break;
      case "set_style":
        if (!op.style || typeof op.style !== "object" || Array.isArray(op.style)
            || !Object.keys(op.style).length) {
          errors.push("set_style 需要非空 style 对象");
        }
        break;
      case "set_color":
        if (op.color === undefined && op.stroke === undefined) {
          errors.push("set_color 需要 color 或 stroke");
        }
        ["color", "stroke"].forEach(function (k) {
          if (op[k] !== undefined && op[k] !== null && typeof op[k] !== "string") {
            errors.push("set_color 的 " + k + " 必须是字符串或 null");
          }
        });
        break;
      case "add_element": {
        var el = op.element;
        if (!el || typeof el !== "object" || Array.isArray(el)) {
          errors.push("add_element 缺少 element 对象");
          break;
        }
        if (!el.type || ELEMENT_TYPES.indexOf(el.type) < 0) {
          errors.push("add_element 的元素类型非法: " + safeStr(el.type));
        }
        if (!el.transform || typeof el.transform !== "object") {
          errors.push("add_element 的元素缺少 transform");
        } else {
          ["x", "y", "w", "h"].forEach(function (k) {
            if (typeof el.transform[k] !== "number") {
              errors.push("add_element 的 transform." + k + " 必须是数字");
            }
          });
        }
        var newId = el.id || op.id;
        if (newId) {
          if (!ID_PATTERN.test(newId)) errors.push("元素 id 含非法字符: " + newId);
          if (F.get(doc, newId)) errors.push("元素 id 已存在: " + newId);
        }
        if (el.parent_id != null) {
          var parent = F.get(doc, el.parent_id);
          if (!parent) errors.push("父元素不存在: " + el.parent_id);
          else if (parent.type !== "group" && parent.type !== "panel") {
            errors.push("父元素必须是 group 或 panel: " + el.parent_id);
          }
        }
        break;
      }
      case "group": {
        var gid = op.id;
        if (gid) {
          if (!ID_PATTERN.test(gid)) errors.push("元素 id 含非法字符: " + gid);
          if (F.get(doc, gid)) errors.push("元素 id 已存在: " + gid);
        }
        break;
      }
      case "ungroup":
        try {
          var uids = resolveTargets(doc, op.targets);
          for (var u = 0; u < uids.length; u++) {
            var ue = F.get(doc, uids[u]);
            if (ue && ue.type !== "group" && ue.type !== "panel") {
              errors.push("目标 " + uids[u] + " 不是 group/panel，无法解组");
            }
          }
        } catch (e) { errors.push(e.message); }
        break;
      case "align":
        if (!op.mode || ALIGN_MODES.indexOf(op.mode) < 0) {
          errors.push("align 需要 mode（left/center/right/top/middle/bottom）");
        }
        break;
      case "distribute":
        if (!op.orientation || ORIENTATIONS.indexOf(op.orientation) < 0) {
          errors.push("distribute 需要 orientation（horizontal/vertical）");
        }
        break;
      case "z_order":
        if (!op.to || Z_ORDER_TO.indexOf(op.to) < 0) {
          errors.push("z_order 需要 to（front/back/forward/backward）");
        }
        break;
      case "add_anchor": {
        var an = op.anchor ? op.anchor : {};
        var anId = an.id || op.id;
        if (!an.id && !op.id) errors.push("add_anchor 需要 anchor.id 或 id");
        if (anId && findAnchor(doc, anId)) errors.push("锚点 id 已存在: " + anId);
        var hasNorm = an.bbox_norm != null, hasMm = an.bbox_mm != null;
        if (!hasNorm && !hasMm) {
          errors.push("add_anchor 需要 bbox_mm 或 bbox_norm");
        } else {
          ["bbox_norm", "bbox_mm"].forEach(function (k) {
            if (an[k] == null) return;
            ["x", "y", "w", "h"].forEach(function (f) {
              if (typeof an[k][f] !== "number") {
                errors.push("add_anchor 的 " + k + "." + f + " 必须是数字");
              }
            });
          });
        }
        break;
      }
      case "remove_anchor": {
        var rid = anchorIdFromOp(op);
        if (!rid) errors.push("remove_anchor 需要 anchor.id、id 或 @锚点 targets");
        else if (!findAnchor(doc, rid)) errors.push("锚点不存在: " + rid);
        break;
      }
      case "update_anchor": {
        var uid2 = anchorIdFromOp(op);
        if (!uid2) errors.push("update_anchor 需要 anchor.id、id 或 @锚点 targets");
        else if (!findAnchor(doc, uid2)) errors.push("锚点不存在: " + uid2);
        var patchKeys = 0;
        if (op.anchor) {
          for (var pk in op.anchor) {
            if (pk !== "id" && Object.prototype.hasOwnProperty.call(op.anchor, pk)) patchKeys++;
          }
        }
        if (!patchKeys) errors.push("update_anchor 缺少要更新的字段");
        break;
      }
      case "apply_template": {
        if (!op.template_id || typeof op.template_id !== "string") {
          errors.push("apply_template 需要 template_id");
          break;
        }
        var applicability = templateApplicability(op.template_id);
        if (!applicability.ok) {
          for (var ac = 0; ac < applicability.errors.length; ac++) {
            errors.push("模板不可应用：" + applicability.errors[ac]);
          }
        }
        try { materializedTemplate(op); }
        catch (e) { errors.push(e.message); }
        break;
      }
      case "apply_journal": {
        if (!op.journal_preset_id || typeof op.journal_preset_id !== "string") {
          errors.push("apply_journal 需要 journal_preset_id");
          break;
        }
        var GPj = global.FigPresets;
        if (!GPj || typeof GPj.journal !== "function") {
          errors.push("FigPresets 未加载，无法套用期刊预设");
        } else if (!GPj.journal(op.journal_preset_id)) {
          errors.push("期刊预设不存在: " + op.journal_preset_id);
        }
        break;
      }
      case "recolor": {
        if (!op.palette_id || typeof op.palette_id !== "string") {
          errors.push("recolor 需要 palette_id");
          break;
        }
        if (op.recolor_strategy != null && RECOLOR_STRATEGIES.indexOf(op.recolor_strategy) < 0) {
          errors.push("recolor_strategy 必须是 byOrder/byHue/byRole");
        }
        var GPr = global.FigPalette;
        if (!GPr || typeof GPr.get !== "function") {
          errors.push("FigPalette 未加载，无法应用配色");
        } else if (!GPr.get(op.palette_id)) {
          errors.push("配色不存在: " + op.palette_id);
        }
        break;
      }
      case "panel_layout": {
        if (!op.panel || typeof op.panel !== "object" || Array.isArray(op.panel)
            || !Object.keys(op.panel).length) {
          errors.push("panel_layout 需要非空 panel 对象");
          break;
        }
        if (op.panel.order !== undefined &&
            (!Array.isArray(op.panel.order) ||
             op.panel.order.some(function (x) { return typeof x !== "string" || !x; }))) {
          errors.push("panel.order 必须是元素 id 字符串数组");
        }
        if (op.panel.sharedLegend !== undefined && typeof op.panel.sharedLegend !== "boolean") {
          errors.push("panel.sharedLegend 必须是布尔值");
        }
        if (op.panel.areas !== undefined) {
          var tids = resolveTargets(doc, op.targets) || [];
          for (var ti = 0; ti < tids.length; ti++) {
            var tel = getEl(doc, tids[ti]);
            if (!tel || tel.type !== "panel") continue;
            var effCols = typeof op.panel.cols === "number" ? op.panel.cols
              : ((tel.panelLayout && tel.panelLayout.cols) || 1);
            var effRows = typeof op.panel.rows === "number" ? op.panel.rows
              : ((tel.panelLayout && tel.panelLayout.rows) || 1);
            var aerr = panelAreasError(op.panel.areas, effCols, effRows);
            if (aerr) { errors.push(aerr); break; }
          }
        }
        checkResolvedTypes(op, doc, errors, "panel");
        break;
      }
      case "set_canvas":
        errors = errors.concat(canvasPatchErrors(op));
        break;
      case "note":
        if (!(typeof op.note === "string" && op.note.length)
            && !(typeof op.reason === "string" && op.reason.length)) {
          errors.push("note 需要 note 或 reason 字段");
        }
        break;
      case "set_scientific_contract": {
        var norm = normalizeScientificContract(op.contract, doc);
        for (var se = 0; se < norm.errors.length; se++) errors.push(norm.errors[se]);
        break;
      }
      case "set_chart_properties": {
        var cp = op.properties;
        if (!cp || typeof cp !== "object" || Array.isArray(cp) || !Object.keys(cp).length) {
          errors.push("set_chart_properties 需要非空 properties 对象");
          break;
        }
        var cpTop = Object.keys(cp);
        for (var ct = 0; ct < cpTop.length; ct++) {
          if (["axes", "characterization", "presentation",
               "references", "bands", "significance", "letters", "fit"].indexOf(cpTop[ct]) < 0) {
            errors.push("properties 不允许的键: " + safeStr(cpTop[ct]));
          }
        }
        if (cp.axes !== undefined && cp.axes !== null) {
          if (typeof cp.axes !== "object" || Array.isArray(cp.axes)) {
            errors.push("properties.axes 必须是对象");
          } else if (!Object.keys(cp.axes).length) {
            errors.push("properties.axes 不能为空对象");
          } else {
            var axesKeys = Object.keys(cp.axes);
            for (var ai = 0; ai < axesKeys.length; ai++) {
              var akey = axesKeys[ai], aval = cp.axes[akey];
              if (CP_AXES_KEYS.indexOf(akey) < 0) {
                errors.push("axes 不允许的键: " + safeStr(akey));
                continue;
              }
              if (aval === undefined) continue;
              if (akey === "xLabel" || akey === "yLabel") {
                if (typeof aval !== "string") errors.push("axes." + akey + " 必须是字符串");
              } else if (akey === "xScale" || akey === "yScale") {
                if (CP_AXES_SCALES.indexOf(aval) < 0) {
                  errors.push("axes." + akey + " 必须是 linear/log");
                }
              } else if (akey === "gridlines") {
                if (typeof aval !== "boolean") errors.push("axes.gridlines 必须是布尔值");
              } else if (["xMin", "xMax", "yMin", "yMax"].indexOf(akey) >= 0) {
                if (aval !== null &&
                    (typeof aval !== "number" || !isFinite(aval))) {
                  errors.push("axes." + akey + " 必须是数字或 null");
                }
              } else if (akey === "y2") {
                // R4-HB：右轴 {series:[名称…], label, min, max}；null 表示移除
                if (aval !== null) {
                  if (typeof aval !== "object" || Array.isArray(aval)) {
                    errors.push("axes.y2 必须是对象或 null");
                  } else {
                    if (!Array.isArray(aval.series) || !aval.series.length ||
                        aval.series.some(function (n) { return typeof n !== "string" || n === ""; })) {
                      errors.push("axes.y2.series 必须是非空字符串数组");
                    }
                    if (aval.label !== undefined && aval.label !== null && typeof aval.label !== "string") {
                      errors.push("axes.y2.label 必须是字符串或 null");
                    }
                    ["min", "max"].forEach(function (k2) {
                      if (aval[k2] !== undefined && aval[k2] !== null &&
                          (typeof aval[k2] !== "number" || !isFinite(aval[k2]))) {
                        errors.push("axes.y2." + k2 + " 必须是数字或 null");
                      }
                    });
                  }
                }
              }
            }
          }
        }
        if (cp.characterization !== undefined && cp.characterization !== null) {
          validateCharPatch(cp.characterization, errors);
        }
        if (cp.presentation !== undefined) {
          validatePresentationPatch(cp.presentation, errors);
        }
        if (cp.fit !== undefined && cp.fit !== null) {
          var fit = cp.fit;
          if (typeof fit !== "object" || Array.isArray(fit)) {
            errors.push("properties.fit 必须是对象或 null");
          } else {
            var fitKeys = ["schema", "engine_version", "spec", "result",
              "components", "references_used", "created_at"];
            Object.keys(fit).forEach(function (key) {
              if (fitKeys.indexOf(key) < 0) errors.push("fit 不允许的键: " + safeStr(key));
            });
            if (fit.schema !== "peak-fit/1") errors.push("fit.schema 必须是 peak-fit/1");
            if (typeof fit.engine_version !== "string" || !fit.engine_version) {
              errors.push("fit.engine_version 必须是非空字符串");
            }
            if (!fit.spec || typeof fit.spec !== "object" || Array.isArray(fit.spec)) {
              errors.push("fit.spec 必须是对象");
            }
            if (!fit.result || typeof fit.result !== "object" || Array.isArray(fit.result)) {
              errors.push("fit.result 必须是摘要对象");
            }
            if (!Array.isArray(fit.components) || fit.components.length > 12) {
              errors.push("fit.components 必须是最多 12 个组分的数组");
            }
            if (!Array.isArray(fit.references_used)) {
              errors.push("fit.references_used 必须是数组");
            }
            if (typeof fit.created_at !== "string" || !fit.created_at) {
              errors.push("fit.created_at 必须是非空字符串");
            }
          }
        }
        // R6：chart 级表征标注（references/bands/significance/letters）结构校验
        validateChartExtras(cp, errors);
        try {
          var cids = resolveTargets(doc, op.targets);
          var hasCurves = cp.characterization && typeof cp.characterization === "object"
            && Array.isArray(cp.characterization.curves);
          for (var ci = 0; ci < cids.length; ci++) {
            var cel = F.get(doc, cids[ci]);
            if (!cel) continue;
            if (cel.type !== "chart") {
              errors.push("目标 " + cids[ci] + " 不是 chart 元素");
              continue;
            }
            checkScanEdit(cel.chart || {}, cp);
            if (cp.presentation && cp.presentation.plot && cp.presentation.plot.lineOrder != null) {
              var targetSpec = cel.chart || {};
              var charMode = cp.characterization !== undefined ? cp.characterization : targetSpec.characterization;
              if (["line", "line_multi"].indexOf(targetSpec.chartType) < 0 || charMode) {
                errors.push("lineOrder 仅适用于普通 line 和 line_multi 折线");
              }
            }
            if (hasCurves && cel.chart && cel.chart.data && cel.chart.data.inline
                && Array.isArray(cel.chart.data.inline.columns)) {
              var cols = cel.chart.data.inline.columns;
              for (var cvi = 0; cvi < cp.characterization.curves.length; cvi++) {
                var cvc = cp.characterization.curves[cvi];
                var colName = cvc && typeof cvc.column === "string" ? cvc.column : null;
                if (colName && cols.indexOf(colName) < 0) {
                  errors.push("目标 " + cids[ci] + " 的内联数据中不存在曲线列「" + colName + "」");
                }
              }
            }
            // R4-HB：axes.y2 语义校验（结构校验已过才进这里；null=移除跳过）
            if (cp.axes && cp.axes.y2 !== undefined && cp.axes.y2 !== null &&
                typeof cp.axes.y2 === "object" && !Array.isArray(cp.axes.y2)) {
              validateChartY2(cel, cp.axes.y2, errors);
            }
            // R6：坐标范围语义校验（min<max；log 轴下界必须 >0）
            if (cp.axes && ["xMin", "xMax", "yMin", "yMax"].some(function (k) {
                  return cp.axes[k] !== undefined; })) {
              var effAx = cpPatchAxes(cel.chart && cel.chart.axes, cp.axes);
              [["xMin", "xMax", "xScale", "x"], ["yMin", "yMax", "yScale", "y"]]
                .forEach(function (pr) {
                  var lo = effAx[pr[0]], hi = effAx[pr[1]];
                  if (typeof lo === "number" && typeof hi === "number" && !(lo < hi)) {
                    errors.push("目标 " + cids[ci] + " 的 axes." + pr[0] + " 必须小于 " + pr[1]);
                  }
                  if (effAx[pr[2]] === "log") {
                    [pr[0], pr[1]].forEach(function (bk) {
                      var bv = effAx[bk];
                      if (typeof bv === "number" && bv <= 0) {
                        errors.push("目标 " + cids[ci] + " 的 log " + pr[3] + " 轴范围必须大于 0");
                      }
                    });
                  }
                });
            }
            // R6：references/bands/significance/letters 目标级校验
            validateChartExtrasTargets(doc, { targets: [cids[ci]], properties: cp }, errors);
          }
        } catch (e) {
          errors.push(e.message);
        }
        break;
      }
      case "apply_schematic":
      case "layout_schematic": {
        try {
          op.contract = deepCopy(diagramModule().normalize(schematicContract(op, doc)));
          if (op.auto_layout !== undefined && typeof op.auto_layout !== "boolean") errors.push("auto_layout 必须是布尔值");
          if (op.materialized_schematic !== undefined && op.materialized_schematic !== null) materializedSchematic(op, {});
        } catch (e) { errors.push(e.message); }
        break;
      }
      case "apply_diagram_text": {
        try {
          var D = diagramModule();
          if (typeof op.text !== "string" || !op.text.trim()) throw new Error("apply_diagram_text 需要非空字符串 text");
          if (op.auto_layout !== undefined && typeof op.auto_layout !== "boolean") throw new Error("auto_layout 必须是布尔值");
          if (op.theme !== undefined && op.theme !== null && typeof op.theme !== "string") throw new Error("theme 必须是字符串或 null");
          var parsed = D.parseText(op.text, { id: op.id, template_id: op.template_id || op.template,
            layout: op.layout, theme: op.theme, canvas: op.canvas });
          if (!parsed.ok) {
            parsed.errors.forEach(function (pe) {
              errors.push("文字生成第 " + pe.line + " 行：" + pe.message);
            });
            break;
          }
          op.contract = deepCopy(D.normalize(parsed.input));
        } catch (e) { errors.push(e.message); }
        break;
      }
      case "set_chart_data": {
        var dataProblems = chartDataProblems(doc, op);
        for (var dpe = 0; dpe < dataProblems.length; dpe++) errors.push(dataProblems[dpe]);
        break;
      }
      case "set_doc_title": {
        if (typeof op.title !== "string") {
          errors.push("set_doc_title 需要字符串 title");
        } else {
          var tl = op.title.trim();
          if (!tl) errors.push("set_doc_title 的 title 不能为空");
          else if (tl.length > 120) errors.push("set_doc_title 的 title 不能超过 120 字符");
        }
        break;
      }
      case "apply_chart_style": {
        var hasSid = op.style_id !== undefined && op.style_id !== null;
        var hasSty = op.style !== undefined && op.style !== null;
        if (hasSid === hasSty) {
          errors.push("apply_chart_style 必须且只能提供 style_id 或 style 之一");
          break;
        }
        if (hasSid) {
          if (typeof op.style_id !== "string" || !op.style_id) {
            errors.push("apply_chart_style 的 style_id 必须是非空字符串");
            break;
          }
          var GPs = global.FigPresets;
          if (!GPs || typeof GPs.style !== "function") {
            errors.push("FigPresets 未加载，无法校验风格 " + safeStr(op.style_id));
          } else if (!GPs.style(op.style_id)) {
            errors.push("风格不存在: " + safeStr(op.style_id));
          }
        } else {
          validateChartStyleTokens(op.style, "style", errors);
        }
        checkResolvedTypes(op, doc, errors, "chart");
        break;
      }
    }
    return { ok: errors.length === 0, errors: errors };
  }

  // ------------------------------------------------------------------
  // R06：跨子图统一实验组颜色（显式动作，纯函数）
  //
  // 对文档内全部含数据绑定的 chart 计算 seriesIdentity；同一稳定键在
  // 各子图统一为同一颜色（默认取该键首次出现子图的有效颜色，未覆盖时
  // 按全局首次出现顺序分配调色板色）。返回一组 set_chart_properties
  // （presentation.series 补丁）——由调用方经一次 commit 提交，不静默
  // 改任何文档。同名但不同语义的键（分组列不同）不合并；色板不足时给
  // 出 warnings，不静默循环合并。
  // ------------------------------------------------------------------
  function unifySeriesColors(doc, opts) {
    opts = opts || {};
    if (!doc || typeof doc !== "object" || Array.isArray(doc)) {
      throw new Error("unifySeriesColors 需要有效的 doc");
    }
    var FigDataNS = global.FigData;
    if (!FigDataNS || typeof FigDataNS.seriesIdentity !== "function") {
      throw new Error("unifySeriesColors 需要 FigData.seriesIdentity");
    }
    var FALLBACK = ["#3C5488", "#E64B35", "#00A087", "#4DBBD5", "#F39B7F",
      "#8491B4", "#91D1C2", "#DC0000", "#7E6148", "#B09C85"];
    var palette = FALLBACK;
    if (opts.palette_id && global.FigPalette && typeof global.FigPalette.colors === "function") {
      var pcs = global.FigPalette.colors(opts.palette_id);
      if (pcs && pcs.length) palette = pcs;
    }
    var charts = [];
    (doc.elements || []).forEach(function (el) {
      if (el && el.type === "chart" && el.chart && el.chart.data &&
          el.chart.data.inline && Array.isArray(el.chart.data.inline.rows) &&
          el.chart.data.inline.rows.length) {
        charts.push(el);
      }
    });
    // 全局键序（首次出现）与各键的当前有效颜色
    var keyOrder = [];
    var keyColor = {};
    var perChart = charts.map(function (el) {
      var ident;
      try { ident = FigDataNS.seriesIdentity(el.chart); } catch (e) { ident = []; }
      var pres = (el.chart.presentation && el.chart.presentation.series) || {};
      return { el: el, ident: ident, pres: pres };
    });
    perChart.forEach(function (pc) {
      pc.ident.forEach(function (s, i) {
        if (keyOrder.indexOf(s.key) < 0) {
          keyOrder.push(s.key);
          var o = pc.pres[s.key];
          keyColor[s.key] = (o && o.stroke) ? o.stroke : palette[(keyOrder.length - 1) % palette.length];
        }
      });
    });
    var warnings = [];
    if (keyOrder.length > palette.length) {
      warnings.push("不同实验组键共 " + keyOrder.length + " 个，超过色板 " + palette.length +
        " 色；已循环使用颜色。请补色或改用其他视觉编码（形状/线型），不要静默合并不同组");
    }
    var ops = [];
    perChart.forEach(function (pc) {
      var patch = {};
      pc.ident.forEach(function (s) {
        patch[s.key] = { stroke: keyColor[s.key] };
      });
      if (!Object.keys(patch).length) return;
      ops.push({
        op: "set_chart_properties",
        targets: [pc.el.id],
        properties: { presentation: { version: 1, series: patch } },
        reason: "R06 统一实验组颜色：" + Object.keys(patch).length + " 个语义键"
      });
    });
    return { ops: ops, warnings: warnings, keyOrder: keyOrder, keyColor: keyColor };
  }

  // ------------------------------------------------------------------
  // Public: OP_SPECS + describeCapabilities（R01）
  //
  // 操作描述与运行时校验共用同一批字段常量（CP_*/SC_*），保证「暴露给
  // 模型的操作确实可校验」：描述里的每个枚举都来自 validate 实际比对
  // 的白名单，改白名单必同步这里（describeCapabilities 直接引用常量，
  // 不复制字符串）。ai.js 优先读取本表生成提示词；FigOps 未加载时才用
  // ai.js 自带的静态回退文本。
  // ------------------------------------------------------------------

  var STYLE_KEYS = ["fontSizePt", "fontWeight", "fontStyle", "textAlign",
    "fill", "stroke", "strokeWidthPt", "opacity", "dash", "fontFamily", "lineHeight"];

  var OP_SPECS = {
    move: { usage: "move: {targets, dx, dy}（相对位移 mm）或 {targets, x, y}（绝对位置 mm）" },
    resize: { usage: "resize: {targets, w, h}（mm，最小 0.1）" },
    rotate: { usage: "rotate: {targets, rotation}（绝对角度）或 {targets, angle}（相对角度）" },
    set_text: { usage: "set_text: {targets, text}（仅 type=text 元素）", requiresType: "text" },
    set_style: {
      usage: "set_style: {targets, style:{...}}（合并补丁）",
      fields: STYLE_KEYS,
      enums: { fontWeight: ["normal", "bold"], fontStyle: ["normal", "italic"],
               textAlign: ["left", "center", "right"] }
    },
    set_color: { usage: "set_color: {targets, color, stroke?}（color→fill，stroke→描边色）" },
    add_element: { usage: "add_element: {element:{id?, type, transform:{x,y,w,h}, ...}}" },
    delete: { usage: "delete: {targets}" },
    group: { usage: "group: {targets, id?}" },
    ungroup: { usage: "ungroup: {targets}（须为 group/panel）" },
    align: { usage: "align: {targets, mode}（多目标对齐共同包围盒；单目标对齐画布）",
             enums: { mode: ALIGN_MODES } },
    distribute: { usage: "distribute: {targets, orientation}（≥3 个目标）",
                  enums: { orientation: ORIENTATIONS } },
    z_order: { usage: "z_order: {targets, to}", enums: { to: Z_ORDER_TO } },
    add_anchor: { usage: "add_anchor: {anchor:{id?, label, bbox_mm 或 bbox_norm}}" },
    remove_anchor: { usage: "remove_anchor: {anchor:{id}}" },
    update_anchor: { usage: "update_anchor: {anchor:{id,...}}" },
    apply_template: { usage: "apply_template: {template_id, data?, options?}" },
    apply_journal: { usage: "apply_journal: {journal_preset_id}" },
    recolor: { usage: "recolor: {palette_id, recolor_strategy?}",
               enums: { recolor_strategy: RECOLOR_STRATEGIES } },
    panel_layout: {
      usage: "panel_layout: {targets, panel:{cols, rows, gap_mm, padding_mm, areas?, order?, label?, labelStyle?, labelPosition?, sharedLegend?}}（目标须为 panel）",
      notes: [
        "组图结构：外层 panel（panelLayout 网格）→ 每格一个子 panel（自身 panelLayout.label/labelStyle/labelPosition 绘制子图字母）→ 子 panel 内含 chart/image/group 元素",
        "sharedLegend=true 时隐藏子图图例，在网格下方绘制一个去重共享图例，并为其预留 10 mm",
        "panelLayout.areas 与 children 顺序对齐：[{col,row,colSpan,rowSpan}] 0 基整数、cols×rows 界内、互不重叠；可少于 children（其余按行主序填空位），用于上一大两小/左大右二等跨格版式",
        "panel.order 为子元素 id 数组，调整 children 顺序（未列出的保持原相对顺序排在后面）；areas/order 是 op.panel 的键，不写入 panelLayout 持久字段",
        "子图字母 labelPosition：top-left（框外左上）/top-right/below/inside-top-left（框内左上）；labelStyle {fontSizePt,fontFamily,fontWeight,fill}"
      ]
    },
    set_canvas: { usage: "set_canvas: {canvas:{width_mm, height_mm, dpi, background, ...}}", fields: CANVAS_FIELDS },
    note: { usage: "note: {note}（无副作用说明）" },
    set_scientific_contract: {
      usage: "set_scientific_contract: {contract:{...}}（科学论证合同，可撤销）",
      fields: SC_CONTRACT_KEYS,
      enums: { archetype: SC_ARCHETYPES, evidence_role: SC_EVIDENCE_ROLES,
               destination: SC_DESTINATIONS, spread: SC_SPREADS,
               uncertainty_source: SC_SOURCES }
    },
    set_chart_properties: {
      usage: "set_chart_properties: {targets:[chartId], properties:{axes?, characterization?, presentation?, references?, bands?, significance?, letters?, fit?}}（图表属性唯一入口；不改 chartType 与原始数据行）",
      requiresType: "chart",
      fields: ["axes", "characterization", "presentation", "references", "bands", "significance", "letters", "fit"],
      enums: {
        "axes.keys": CP_AXES_KEYS,
        "axes.xScale/yScale": CP_AXES_SCALES,
        "characterization.keys": CP_CHAR_KEYS,
        "characterization.x_scale": CP_CHAR_X_SCALES,
        "characterization.normalize": CP_CHAR_NORMALIZE,
        "characterization.fit_source": CP_FIT_SOURCES,
        "axes.y2": "{series:[系列名…], label?, min?, max?} 或 null（仅 line_multi/scatter；series 名=宽表列名或分组值，至少留 1 个系列在左轴）",
        "curves[].role": CP_CURVE_ROLES,
        "presentation.keys": CP_PRES_KEYS,
        "presentation.legend.position": CP_PRES_LEGEND_POS,
        "presentation.plot.keys": CP_PRES_PLOT_KEYS,
        "presentation.plot.lineOrder": CP_PRES_LINE_ORDER,
        "presentation.plot.frame": CP_PRES_PLOT_FRAME,
        "presentation.plot.tickDirection": CP_PRES_PLOT_TICKDIR,
        "presentation.series[键].keys": CP_PRES_SERIES_KEYS,
        "presentation.series[键].marker": CP_PRES_MARKERS,
        "presentation.points[键].keys": CP_PRES_POINT_KEYS,
        "presentation.points[键].marker": CP_PRES_POINT_MARKERS
      },
      notes: [
        "通用轴对数：axes.xScale/yScale 取 " + CP_AXES_SCALES.join("/") +
          "；表征参数对数：characterization.x_scale 取 " + CP_CHAR_X_SCALES.join("/") + "。两者是不同枚举，不能混写",
        "反向 X 轴（XPS/NMR 等表征约定）用 characterization.x_reverse:true；axes 无反向键",
        "curves[] 为 {role, column, label?}，column 必须是该 chart 内联数据中真实存在的列名",
        "peak_annotations[] 为 {x, label, id?}，峰位只能由用户申报，不得推断；id 为稳定峰 id（缺省确定性补全）",
        "characterization:null 表示清除表征参数回到通用渲染",
        "presentation 为展示覆盖（不改数据/统计/绑定列）：axes.{x,y}.{title,tick}.{fontSizePt,color,fontWeight}（tick 另支持 hidden:true 隐藏刻度线与数字）、" +
          "legend.{position,fontSizePt,color}（position 另支持 inline 行内标签/inside-best 自动角）、series[稳定键].{stroke,strokeWidthPt,dash,marker,markerSizePt,opacity,hatch,markerFill}、" +
          "plot.{frame,tickDirection,mirrorTicks,minorTicks,axisWidthPt,tickLengthPt,markerSizePt,lineWidthPt,markerFill,markerCycle,dashCycle,background,gridColor,seriesColors,componentFill,errorStyle,lineOrder}、" +
          "points[标记键].{fill,sizePt,opacity,marker,stroke,strokeWidthPt}（单次≤" + CP_PRES_POINTS_MAX + " 键）、" +
          "peaks[峰id].{color,fontSizePt}；null 语义＝删除该级覆盖（恢复继承），presentation:null 清除整块",
        "R6 表征标注（chart 级，整组替换）：axes.xMin/xMax/yMin/yMax 为 number|null 坐标范围（刻度限于范围内、超范围数据计数进 warnings）；" +
          "references≤8 组 {label,source?,color?,style:sticks|lines,positions[≤200],heights?[0..1]} 标准卡参考线（sticks 画底部带、lines 画贯穿虚线）；" +
          "bands≤20 {x0,x1,color?,opacity?,label?} 区间底色；significance≤30 {a,b,label,group?} 显著性括号（仅 bar/bar_grouped/box，类别须存在）；" +
          "letters {类别或 类别|分组: 字母} 顶部字母标注；series[key].hatch ∈ / \\ x . - | 斜线填充；" +
          "plot.seriesColors={mode:gradient,palette,reverse?,colorbar?} 渐变系列色；plot.componentFill 仅表征 component 曲线；plot.errorStyle=bars|band（band 仅 line/line_multi）；普通折线 plot.lineOrder=input 按采集行连接，x 按横坐标升序；" +
          "所有标注数值（峰位/显著性/字母/区间）必须由用户或模板提供，渲染器不计算不推断",
        "系列稳定键先用 FigData.seriesIdentity(chart) 查询（group|分组列|类型:组名 / curve|role|列名 / raw|y列 / series|y列 / color|列|类型:值）；" +
          "标记键：数据点 pt|行号|散列（FigData.pointKey(chart,rowIndex) 取得）、柱子 bar|类别[|组]；覆盖按数据值散列绑定，数据替换后旧键不转移",
        "有效样式解析顺序：默认 ← plot ← series[键] ← points[键]；柱子只用 fill/opacity/stroke/strokeWidthPt"
      ]
    },
    apply_schematic: {
      usage: "apply_schematic: {contract:{id,nodes,relations,sources,canvas?,layout?}, auto_layout?}",
      notes: ["声明式实体关系示意图；来源只保存用户提供的文字，不猜科学内容"]
    },
    layout_schematic: { usage: "layout_schematic: {diagram_id, auto_layout:true}（按已保存合同重排）" },
    apply_diagram_text: {
      usage: "apply_diagram_text: {text:'A -> B -> C\\nA -> B : 是\\n## 阶段名\\n(结束)', layout?, theme?, id?, template_id?, canvas?, auto_layout?}",
      notes: [
        "文字语法：-> 连线（同标签复用节点）、:文字 为出边标签、## [编号 ]阶段名 开 group、?/？结尾为判断菱形、()包裹为起止胶囊；解析错误带行号",
        "layout.mode 支持 layered/grid/manual/flow/snake/stages/lanes/tree/cycle/timeline；theme 取 presets 的 diagram_themes（soft-card 等 6 套）"
      ]
    },
    set_doc_title: { usage: "set_doc_title: {title}（画布标题，trim 后 1–120 字符；值不变时 no-op）" },
    set_chart_data: {
      usage: "set_chart_data: {targets:[chartId], approved:true, data:{columns,rows,source_ref?,version?,raw_source_sha256?,source_info?}, source_ref, version}",
      requiresType: "chart",
      notes: [
        "approved:true 只能来自用户明确批准的数据替换流程；模型输出中的 approved 字段不构成授权",
        "映射列必须仍存在；mapping/style/chartType/既有 statistics 不变；替换后统计声明强制重审"
      ]
    },
    apply_chart_style: {
      usage: "apply_chart_style: {targets:[chartId], style_id} 或 {targets:[chartId], style:{tokens}}（style_id 与 style 必须且只能给一个）",
      requiresType: "chart",
      enums: {
        "style_id": "FigPresets.style(id) 可用的风格 id（如 nature-minimal、acs-bold）",
        "style": "与 presets/styles.json 同构的 token 对象：font/palette/plot/markers/dashes/legend/grid/background"
      },
      notes: [
        "套用整套图表风格：配色、字体、边框/刻度/线宽、标记与线型循环、图例位置与边框、网格、绘图区底色",
        "会重置系列级 stroke/strokeWidthPt/dash/marker/markerSizePt 覆盖以让风格生效；保留单点颜色覆盖、峰标注、轴标签文本、y2 配置与数据",
        "记录 chart.styleRef={id,name}；可一次撤销"
      ]
    }
  };

  // 供 AI/UI 询问“当前对象能做什么”。opts:{doc, selection?}。
  // 返回逐操作 applies/reason/usage/fields/enums；枚举直接引用运行时常量。
  function describeCapabilities(opts) {
    opts = opts || {};
    var doc = opts.doc;
    if (!doc || typeof doc !== "object" || Array.isArray(doc)) {
      throw new Error("describeCapabilities 需要有效的 doc");
    }
    var selection = Array.isArray(opts.selection) ? opts.selection : [];
    var byId = {};
    (doc.elements || []).forEach(function (el) { if (el && el.id) byId[el.id] = el; });
    var scoped = [];
    if (selection.length) {
      selection.forEach(function (id) {
        if (typeof id === "string" && byId[id]) scoped.push(byId[id]);
      });
    }
    // 无选择时范围是全文档（描述能力用，不代表允许发送全部数据行）
    var scopeEls = scoped.length ? scoped : Object.keys(byId).map(function (k) { return byId[k]; });
    var types = {};
    scopeEls.forEach(function (el) { types[el.type] = (types[el.type] || 0) + 1; });
    var chartIds = scopeEls.filter(function (el) { return el.type === "chart"; })
      .map(function (el) { return el.id; });

    var ops = [];
    OP_TYPES.forEach(function (name) {
      var spec = OP_SPECS[name] || { usage: name };
      var applies = true, reason = null;
      if (spec.requiresType) {
        var have = (types[spec.requiresType] || 0) > 0;
        applies = have;
        if (!have) {
          var docCount = 0;
          (doc.elements || []).forEach(function (el) {
            if (el && el.type === spec.requiresType) docCount++;
          });
          reason = docCount
            ? "当前选择范围内没有 " + spec.requiresType + " 元素（文档里有 " + docCount +
              " 个；请在 targets 里写 chart 元素 id）"
            : "文档中没有 " + spec.requiresType + " 元素";
        }
      }
      ops.push({
        op: name, applies: applies, reason: reason,
        usage: spec.usage,
        fields: spec.fields || null,
        enums: spec.enums || null,
        notes: spec.notes || null
      });
    });
    return {
      scope: selection.length ? "selection" : "document",
      selectionCount: selection.length,
      types: types,
      chartIds: chartIds,
      ops: ops
    };
  }

  // ------------------------------------------------------------------
  // Public: describe (human readable Chinese)
  // ------------------------------------------------------------------

  function elementTypeNameOf(type) {
    if (global.FigDoc && typeof global.FigDoc.elementTypeName === "function") {
      return global.FigDoc.elementTypeName(type);
    }
    return String(type || "元素");
  }

  function elementLabelOf(el) {
    if (!el || typeof el !== "object") return null;
    if (typeof el.name === "string" && el.name.trim()) return el.name.trim();
    return elementTypeNameOf(el.type);
  }

  function findElementById(doc, id) {
    var els = doc && Array.isArray(doc.elements) ? doc.elements : [];
    for (var i = 0; i < els.length; i++) {
      if (els[i] && els[i].id === id) return els[i];
    }
    return null;
  }

  // 面向用户的目标称呼：元素 id 解析为「名称或类型中文名」，解析不到才回退 id
  function targetLabel(op, doc) {
    var ts = op && op.targets;
    if (!Array.isArray(ts) || ts.length === 0) return "目标";
    if (ts.length === 1) {
      var t = ts[0];
      if (typeof t === "string") {
        if (t.charAt(0) === "@") return "锚点 " + t.slice(1) + " 内的元素";
        var nm = elementLabelOf(doc ? findElementById(doc, t) : null);
        return nm || t;
      }
      if (t && typeof t === "object") {
        if (t.kind === "all") return "全部元素";
        if (t.kind === "type") return elementTypeNameOf(t.type) + "元素";
      }
      return "目标";
    }
    return ts.length + " 个元素";
  }

  var ALIGN_NAMES = { left: "左", center: "水平居中", right: "右", top: "上", middle: "垂直居中", bottom: "下" };
  var Z_NAMES = { front: "置于最前", back: "置于最后", forward: "上移一层", backward: "下移一层" };
  var SCALE_NAMES = { linear: "线性刻度", log: "对数刻度", log10: "对数刻度" };
  var LEGEND_POS_NAMES = { none: "不显示", right: "右侧", top: "上方", bottom: "下方" };
  var MARKER_NAMES = { none: "无标记", circle: "圆点", square: "方块", triangle: "三角", diamond: "菱形" };
  var FRAME_NAMES = { open: "只画左、下两条轴", box: "四边方框" };
  var TICKDIR_NAMES = { out: "朝外", in: "朝内" };
  var RECOLOR_STRATEGY_NAMES = { byOrder: "按顺序", byHue: "按色相", byRole: "按角色" };
  var STYLE_KEY_NAMES = {
    fontSizePt: "字号", fontWeight: "字重", fontStyle: "斜体", textAlign: "对齐",
    fill: "填充色", stroke: "描边色", strokeWidthPt: "描边粗细", opacity: "不透明度",
    dash: "线型", fontFamily: "字体", lineHeight: "行距"
  };
  var CANVAS_KEY_NAMES = {
    width_mm: "宽", height_mm: "高", dpi: "分辨率",
    background: "背景色", journal_preset_id: "期刊预设"
  };

  function truncate(s, n) {
    s = String(s == null ? "" : s);
    return s.length > n ? s.slice(0, n) + "…" : s;
  }

  function safeStr(v) { return String(v == null ? "" : v); }

  function templateDisplayName(id) {
    try {
      if (global.FigPresets && typeof global.FigPresets.template === "function") {
        var tpl = global.FigPresets.template(id);
        if (tpl && tpl.name) return tpl.name;
      }
    } catch (e) { /* 名称查不到时回退通用说法 */ }
    return null;
  }

  function journalDisplayName(id) {
    try {
      if (global.FigPresets && typeof global.FigPresets.journal === "function") {
        var j = global.FigPresets.journal(id);
        if (j && j.name) return j.name;
      }
    } catch (e) { /* 名称查不到时回退通用说法 */ }
    return null;
  }

  function paletteDisplayName(id) {
    try {
      if (global.FigPalette && typeof global.FigPalette.get === "function") {
        var p = global.FigPalette.get(id);
        if (p && p.name) return p.name;
      }
    } catch (e) { /* 名称查不到时回退通用说法 */ }
    return null;
  }

  // set_chart_properties 的白话逐项描述。返回字符串数组（每项一句）。
  function describeChartPatch(doc, op) {
    var props = op && op.properties && typeof op.properties === "object" ? op.properties : {};
    var bits = [];
    var axes = props.axes && typeof props.axes === "object" ? props.axes : null;
    if (axes) {
      if (axes.xLabel !== undefined) {
        bits.push(axes.xLabel === null ? "横轴标题恢复默认"
          : "横轴标题改为「" + truncate(axes.xLabel, 24) + "」");
      }
      if (axes.yLabel !== undefined) {
        bits.push(axes.yLabel === null ? "纵轴标题恢复默认"
          : "纵轴标题改为「" + truncate(axes.yLabel, 24) + "」");
      }
      if (axes.xScale !== undefined) {
        bits.push(axes.xScale === null ? "横轴刻度恢复默认"
          : "横轴改为" + (SCALE_NAMES[axes.xScale] || "线性刻度"));
      }
      if (axes.yScale !== undefined) {
        bits.push(axes.yScale === null ? "纵轴刻度恢复默认"
          : "纵轴改为" + (SCALE_NAMES[axes.yScale] || "线性刻度"));
      }
      if (axes.gridlines !== undefined) {
        bits.push(axes.gridlines === null ? "网格线恢复默认"
          : axes.gridlines ? "显示网格线" : "隐藏网格线");
      }
      if (axes.y2 !== undefined) {
        bits.push(axes.y2 === null ? "右轴恢复默认"
          : "右轴系列改为「" + truncate(((axes.y2.series || []).join("、")), 40) + "」");
      }
    }
    if (props.characterization === null) {
      bits.push("表征图设置恢复默认");
    } else if (props.characterization && typeof props.characterization === "object") {
      bits.push("更新表征图设置");
    }
    var pres = props.presentation;
    if (pres === null) {
      bits.push("外观设置全部恢复默认");
    } else if (pres && typeof pres === "object") {
      // 系列稳定键 → 显示名（seriesIdentity 与渲染器同规则）
      var seriesNames = {};
      try {
        var chartEl = null;
        var ts = Array.isArray(op.targets) ? op.targets : [];
        for (var ti = 0; ti < ts.length && !chartEl; ti++) {
          if (typeof ts[ti] === "string") chartEl = findElementById(doc, ts[ti]);
        }
        var spec = chartEl && chartEl.chart;
        if (spec && global.FigData && typeof global.FigData.seriesIdentity === "function") {
          (global.FigData.seriesIdentity(spec) || []).forEach(function (s) {
            if (s && s.key) seriesNames[s.key] = s.label || s.key;
          });
        }
      } catch (e) { /* 查不到就用“某个系列” */ }
      function seriesLabel(key) {
        return seriesNames[key] ? ("系列「" + seriesNames[key] + "」") : "某个系列";
      }
      function nullOr(v, make) {
        return v === null ? null : make(v);
      }
      var pAxes = pres.axes && typeof pres.axes === "object" ? pres.axes : null;
      if (pAxes) {
        [["x", "横轴"], ["y", "纵轴"]].forEach(function (ax) {
          var axv = pAxes[ax[0]];
          if (!axv || typeof axv !== "object") return;
          [["title", "标题"], ["tick", "刻度"]].forEach(function (pt) {
            var pv = axv[pt[0]];
            if (!pv || typeof pv !== "object") return;
            var who = ax[1] + pt[1];
            if (pv.fontSizePt !== undefined) {
              bits.push(pv.fontSizePt === null ? who + "字号恢复默认"
                : who + "字号改为 " + pv.fontSizePt + " pt");
            }
            if (pv.color !== undefined) {
              bits.push(pv.color === null ? who + "颜色恢复默认"
                : who + "颜色改为 " + safeStr(pv.color));
            }
            if (pv.fontWeight !== undefined) {
              bits.push(pv.fontWeight === null ? who + "字重恢复默认"
                : who + (pv.fontWeight === "bold" ? "加粗" : "字重改为 " + safeStr(pv.fontWeight)));
            }
          });
        });
      }
      var legend = pres.legend && typeof pres.legend === "object" ? pres.legend : null;
      if (legend) {
        if (legend.position !== undefined) {
          bits.push(legend.position === null ? "图例位置恢复默认"
            : "图例" + (LEGEND_POS_NAMES[legend.position] ? "移到" + LEGEND_POS_NAMES[legend.position] : "位置改为 " + safeStr(legend.position)));
        }
        if (legend.fontSizePt !== undefined) {
          bits.push(legend.fontSizePt === null ? "图例字号恢复默认"
            : "图例字号改为 " + legend.fontSizePt + " pt");
        }
        if (legend.color !== undefined) {
          bits.push(legend.color === null ? "图例颜色恢复默认"
            : "图例颜色改为 " + safeStr(legend.color));
        }
      }
      var series = pres.series && typeof pres.series === "object" ? pres.series : null;
      if (series) {
        Object.keys(series).forEach(function (key) {
          var sv = series[key];
          var who = seriesLabel(key);
          if (sv === null) { bits.push(who + "外观恢复默认"); return; }
          if (!sv || typeof sv !== "object") return;
          var seg = [];
          if (sv.stroke !== undefined) {
            seg.push(sv.stroke === null ? "颜色恢复默认" : "颜色改为 " + safeStr(sv.stroke));
          }
          if (sv.strokeWidthPt !== undefined) {
            seg.push(sv.strokeWidthPt === null ? "线宽恢复默认" : "线宽改为 " + sv.strokeWidthPt + " pt");
          }
          if (sv.dash !== undefined) {
            seg.push(sv.dash === null ? "线型恢复默认"
              : (sv.dash ? "改为虚线" : "改为实线"));
          }
          if (sv.marker !== undefined) {
            seg.push(sv.marker === null ? "标记恢复默认"
              : "标记改为" + (MARKER_NAMES[sv.marker] || safeStr(sv.marker)));
          }
          if (sv.markerSizePt !== undefined) {
            seg.push(sv.markerSizePt === null ? "点大小恢复默认" : "点大小改为 " + sv.markerSizePt + " pt");
          }
          if (sv.opacity !== undefined) {
            seg.push(sv.opacity === null ? "不透明度恢复默认" : "不透明度改为 " + sv.opacity);
          }
          if (seg.length) bits.push(who + seg.join("、"));
        });
      }
      var plot = pres.plot && typeof pres.plot === "object" ? pres.plot : null;
      if (plot) {
        if (plot.lineOrder !== undefined) {
          bits.push(plot.lineOrder === null ? "连线顺序恢复默认"
            : (plot.lineOrder === "input" ? "按原始行顺序连线" : "按横坐标升序连线"));
        }
        if (plot.frame !== undefined) {
          bits.push(plot.frame === null ? "边框恢复默认"
            : "边框改为" + (FRAME_NAMES[plot.frame] || safeStr(plot.frame)));
        }
        if (plot.tickDirection !== undefined) {
          bits.push(plot.tickDirection === null ? "刻度朝向恢复默认"
            : "刻度" + (TICKDIR_NAMES[plot.tickDirection] || safeStr(plot.tickDirection)));
        }
        if (plot.mirrorTicks !== undefined) {
          bits.push(plot.mirrorTicks === null ? "对边镜像刻度恢复默认"
            : (plot.mirrorTicks ? "开启四边镜像刻度" : "关闭对边镜像刻度"));
        }
        if (plot.minorTicks !== undefined) {
          bits.push(plot.minorTicks === null ? "次刻度恢复默认"
            : (plot.minorTicks ? "开启次刻度" : "关闭次刻度"));
        }
        if (plot.axisWidthPt !== undefined) {
          bits.push(plot.axisWidthPt === null ? "轴线粗细恢复默认" : "轴线粗细改为 " + plot.axisWidthPt + " pt");
        }
        if (plot.tickLengthPt !== undefined) {
          bits.push(plot.tickLengthPt === null ? "刻度长度恢复默认" : "刻度长度改为 " + plot.tickLengthPt + " pt");
        }
        if (plot.markerSizePt !== undefined) {
          bits.push(plot.markerSizePt === null ? "数据点大小恢复默认" : "数据点大小改为 " + plot.markerSizePt + " pt");
        }
        if (plot.lineWidthPt !== undefined) {
          bits.push(plot.lineWidthPt === null ? "线条粗细恢复默认" : "线条粗细改为 " + plot.lineWidthPt + " pt");
        }
      }
      var points = pres.points && typeof pres.points === "object" ? pres.points : null;
      if (points) {
        var pk = Object.keys(points);
        var nullOnly = pk.length > 0 && pk.every(function (k) { return points[k] === null; });
        if (nullOnly) {
          bits.push(pk.length + " 个数据点（或柱子）样式恢复默认");
        } else if (pk.length) {
          var kinds = {};
          pk.forEach(function (k) {
            var pv = points[k];
            if (!pv || typeof pv !== "object") return;
            if (pv.fill !== undefined || pv.stroke !== undefined) kinds.color = 1;
            if (pv.sizePt !== undefined || pv.strokeWidthPt !== undefined || pv.opacity !== undefined) kinds.size = 1;
            if (pv.marker !== undefined) kinds.shape = 1;
          });
          var kindText = [kinds.color ? "颜色" : null, kinds.size ? "大小/线宽/不透明度" : null,
            kinds.shape ? "形状" : null].filter(Boolean).join("、") || "样式";
          bits.push(pk.length + " 个数据点（或柱子）的" + kindText + "已更新");
        }
      }
    }
    return bits;
  }

  function describe(op, doc) {
    if (!op || typeof op !== "object" || typeof op.op !== "string") return "无效操作";
    var name = targetLabel(op, doc);
    switch (op.op) {
      case "move": {
        if (op.x != null || op.y != null) {
          return "把 " + name + " 移到 (" + (op.x != null ? op.x : "不变") + ", " + (op.y != null ? op.y : "不变") + ")mm";
        }
        var dx = op.dx || 0, dy = op.dy || 0;
        if (dx !== 0 && dy === 0) return "把 " + name + (dx > 0 ? " 右移 " : " 左移 ") + Math.abs(dx) + "mm";
        if (dy !== 0 && dx === 0) return "把 " + name + (dy > 0 ? " 下移 " : " 上移 ") + Math.abs(dy) + "mm";
        return "把 " + name + " 平移 (" + dx + ", " + dy + ")mm";
      }
      case "resize":
        return "把 " + name + " 尺寸设为 " + (op.w != null ? op.w : "不变") + "×" + (op.h != null ? op.h : "不变") + "mm";
      case "rotate":
        if (op.rotation != null) return "把 " + name + " 旋转到 " + op.rotation + "°";
        return "把 " + name + " 旋转 " + (op.angle || 0) + "°";
      case "set_text":
        return "把 " + name + " 的文本设为“" + truncate(op.text, 20) + "”";
      case "set_style": {
        var keys = op.style ? Object.keys(op.style) : [];
        var head = keys.slice(0, 3).map(function (k) {
          return (STYLE_KEY_NAMES[k] || "样式") + "改为 " + truncate(op.style[k], 12);
        }).join("、");
        return "把 " + name + " 的外观更新（" + head + (keys.length > 3 ? " 等" : "") + "）";
      }
      case "set_color": {
        var segs = [];
        if (op.color !== undefined) segs.push("填充色设为 " + safeStr(op.color));
        if (op.stroke !== undefined) segs.push("描边色设为 " + safeStr(op.stroke));
        return "把 " + name + " 的 " + segs.join("、");
      }
      case "add_element": {
        var el = op.element || {};
        var etn = elementTypeNameOf(el.type);
        var elnm = typeof el.name === "string" && el.name.trim() ? "「" + truncate(el.name.trim(), 20) + "」" : "";
        return "添加" + etn + "元素" + elnm;
      }
      case "delete":
        return "删除 " + name;
      case "group":
        return "把 " + name + " 编组";
      case "ungroup":
        return "解组 " + name;
      case "align": {
        var mn = ALIGN_NAMES[op.mode] || op.mode;
        var single = Array.isArray(op.targets) && op.targets.length === 1;
        return single ? ("把 " + name + " 在画布内" + mn + "对齐") : ("把 " + name + " 按" + mn + "对齐");
      }
      case "distribute":
        return (op.orientation === "vertical" ? "纵向" : "横向") + "等间距分布 " + name;
      case "z_order":
        return "把 " + name + (Z_NAMES[op.to] ? Z_NAMES[op.to] : "调整层级");
      case "add_anchor":
        return "添加锚点 " + ((op.anchor && op.anchor.id) || op.id || "");
      case "remove_anchor":
        return "删除锚点 " + ((op.anchor && op.anchor.id) || op.id || "");
      case "update_anchor":
        return "更新锚点 " + ((op.anchor && op.anchor.id) || op.id || "");
      case "apply_template": {
        var tn = templateDisplayName(op.template_id);
        return tn ? ("应用「" + tn + "」模板") : "应用模板";
      }
      case "apply_journal": {
        var jn = journalDisplayName(op.journal_preset_id);
        return jn ? ("套用「" + jn + "」期刊预设") : "套用期刊预设";
      }
      case "recolor": {
        var pn = paletteDisplayName(op.palette_id);
        var rs = RECOLOR_STRATEGY_NAMES[op.recolor_strategy || "byHue"] || "按色相";
        return "按" + rs + "将文档配色换为" + (pn ? "「" + pn + "」" : "所选配色");
      }
      case "panel_layout": {
        var pl = op.panel || {};
        return "设置 " + name + " 的面板布局（" + (pl.cols || "?") + "×" + (pl.rows || "?") + "）";
      }
      case "set_canvas": {
        var cv = op.canvas && typeof op.canvas === "object" ? op.canvas : {};
        var ckeys = Object.keys(cv);
        if (!ckeys.length) return "修改画布";
        var cparts = ckeys.slice(0, 4).map(function (k) {
          var kn = CANVAS_KEY_NAMES[k] || "画布";
          var v = cv[k];
          if (k === "journal_preset_id") {
            var jv = journalDisplayName(v);
            return kn + "改为" + (jv ? "「" + jv + "」" : "所选期刊预设");
          }
          return kn + "改为 " + truncate(v, 16);
        });
        return "修改画布：" + cparts.join("、") + (ckeys.length > 4 ? " 等" : "");
      }
      case "note":
        return "备注：" + truncate(op.note != null ? op.note : op.reason, 40);
      case "set_scientific_contract": {
        var c = op.contract || {};
        var parts = [];
        if (c.results_question) parts.push("问题");
        if (c.figure_claim) parts.push("结论");
        if (c.falsifier) parts.push("反证条件");
        if (Array.isArray(c.panels) && c.panels.length) parts.push(c.panels.length + " 个面板");
        if (c.statistics && Object.keys(c.statistics).length) parts.push(Object.keys(c.statistics).length + " 项统计");
        return "更新科学论证合同（" + (parts.length ? parts.join("、") : "空轮廓") + "）";
      }
      case "set_chart_properties": {
        var bits = describeChartPatch(doc, op);
        if (!bits.length) return "更新 " + name + " 的图表外观";
        return "更新 " + name + " 的图表外观：" + bits.join("；");
      }
      case "apply_schematic":
      case "layout_schematic":
      case "apply_diagram_text": {
        var schematic = op.contract || {};
        var scene = schematic.id || op.diagram_id || op.scene_id || op.id || "未命名";
        return (op.op === "layout_schematic" ? "重排" : "应用") + "实体关系示意图「" + scene + "」（" +
          (Array.isArray(schematic.nodes) ? schematic.nodes.length : 0) + " 个节点，" +
          (Array.isArray(schematic.relations) ? schematic.relations.length : 0) + " 条关系）";
      }
      case "set_chart_data":
        return "经用户批准替换 " + name + " 的图表数据，保留映射、样式与原始统计声明并要求重审";
      case "apply_chart_style": {
        var sname = null;
        if (op.style_id != null && global.FigPresets && typeof global.FigPresets.style === "function") {
          var sref = global.FigPresets.style(op.style_id);
          if (sref) sname = sref.name || sref.id;
        } else if (op.style && typeof op.style === "object") {
          sname = (typeof op.style.name === "string" && op.style.name) ||
            (typeof op.style.id === "string" && op.style.id) || "自定义风格";
        }
        return "为 " + name + " 套用「" + (sname || "所选") + "」图表风格";
      }
      default:
        return "无法识别的操作类型";
    }
  }

  // ------------------------------------------------------------------
  // Export
  // ------------------------------------------------------------------

  var FigOps = {
    OP_TYPES: OP_TYPES,
    MAX_HISTORY: MAX_HISTORY,
    validate: validate,
    validateAll: validateAll,
    apply: apply,
    applyAll: applyAll,
    captureHistoryOrigin: captureHistoryOrigin,
    contentRev: contentRevOf,
    ensureSnapshot: ensureSnapshot,
    inheritSnapshots: inheritSnapshots,
    finalizeHistory: finalizeHistory,
    undo: undo,
    redo: redo,
    revertTo: revertTo,
    diff: diff,
    describe: describe,
    describeCapabilities: describeCapabilities,
    unifySeriesColors: unifySeriesColors,
    resolveTargets: resolveTargets,
    OP_SPECS: OP_SPECS,
    CHART_PROPERTIES: {
      AXES_KEYS: CP_AXES_KEYS,
      AXES_SCALES: CP_AXES_SCALES,
      CHARACTERIZATION_KEYS: CP_CHAR_KEYS,
      CURVE_KEYS: CP_CURVE_KEYS,
      CURVE_ROLES: CP_CURVE_ROLES,
      CHAR_X_SCALES: CP_CHAR_X_SCALES,
      CHAR_NORMALIZE: CP_CHAR_NORMALIZE,
      FIT_SOURCES: CP_FIT_SOURCES,
      PRESENTATION_KEYS: CP_PRES_KEYS,
      PRESENTATION_SERIES_KEYS: CP_PRES_SERIES_KEYS,
      PRESENTATION_LEGEND_POS: CP_PRES_LEGEND_POS,
      PRESENTATION_MARKERS: CP_PRES_MARKERS
    },
    SCIENTIFIC_CONTRACT: {
      KEYS: SC_CONTRACT_KEYS,
      ARCHETYPES: SC_ARCHETYPES,
      EVIDENCE_ROLES: SC_EVIDENCE_ROLES,
      DESTINATIONS: SC_DESTINATIONS,
      PANEL_KEYS: SC_PANEL_KEYS,
      STATS_KEYS: SC_STATS_KEYS,
      SPREADS: SC_SPREADS,
      SOURCES: SC_SOURCES,
      SCHEMA_VERSION: SC_SCHEMA_VERSION,
      normalize: normalizeScientificContract
    }
  };

  global.FigOps = FigOps;
})(typeof globalThis !== "undefined" ? globalThis : this);
