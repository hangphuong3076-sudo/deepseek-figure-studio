/**
 * export.js — Exporter (v1 web app)
 *
 * Export dialog on top of the frozen kernel FigExport (lib/export.js):
 *   - formats png/jpeg/tiff/svg/pdf, DPI input, live pixel size preview
 *     (FigExport.pixelSize), editable filename (FigExport.suggestFilename)
 *   - journal preset preferred_formats are highlighted and sorted first
 *   - progress display during export; failures get a Chinese reason plus
 *     troubleshooting hints (e.g. "use v2 server export" when the browser
 *     cannot handle a format)
 *   - quickExport(format) for one-click export from the top bar
 *
 * Loads after lib/* and app/state.js, app/ui.js per index.html order.
 * No build step, no modules: IIFE attached to globalThis as `Exporter`.
 * The dialog is a self-contained overlay (no dependency on Ui.modal internals);
 * notifications prefer Ui.toast, falling back to App.status / App.error.
 */
(function (root) {
  "use strict";

  var G = root;

  // ------------------------------------------------------------------
  // Format metadata
  // ------------------------------------------------------------------

  var EXPORT_FORMATS = ["png", "jpeg", "tiff", "svg", "pdf"];

  var FORMAT_META = {
    png:  { label: "PNG",  ext: "png",  desc: "无损位图，通用格式，适合屏幕预览与投稿备选" },
    jpeg: { label: "JPEG", ext: "jpg",  desc: "有损压缩位图，适合照片类图像（白色背景合成）" },
    tiff: { label: "TIFF", ext: "tiff", desc: "未压缩 RGB 位图，多数期刊投稿首选位图格式" },
    svg:  { label: "SVG",  ext: "svg",  desc: "矢量格式，文字与线条可缩放、保持可编辑" },
    pdf:  { label: "PDF",  ext: "pdf",  desc: "v1 为栅格化单页 PDF；需要矢量 PDF 请改用 v2" }
  };

  // journals.json preferred_formats tokens -> v1 formats (uppercase tokens)
  var PRESET_TO_FORMAT = { TIFF: "tiff", PNG: "png", JPEG: "jpeg", JPG: "jpeg", PDF: "pdf", SVG: "svg" };

  // Preferred journal formats that v1 cannot produce (vector source files)
  var PRESET_EXTERNAL = ["AI", "EPS"];

  // Conservative browser raster limits used for pre-export warnings
  var MAX_SIDE_PX = 16384;
  var MAX_AREA_PX = 120000000; // ~120 MP

  var state = {
    mounted: false,
    busy: false,
    dialog: null,
    boundButton: null,
    styleInjected: false
  };

  // ------------------------------------------------------------------
  // Small helpers
  // ------------------------------------------------------------------

  function formatBytes(n) {
    if (typeof n !== "number" || !(n >= 0)) return "";
    if (n >= 1048576) return (n / 1048576).toFixed(2) + " MB";
    if (n >= 1024) return (n / 1024).toFixed(1) + " KB";
    return n + " B";
  }

  function notify(text, opts) {
    try {
      if (G.Ui && typeof G.Ui.toast === "function") { G.Ui.toast(text, opts || {}); return; }
    } catch (e) { /* fall through */ }
    try {
      if (G.App && typeof G.App.status === "function") { G.App.status(text); return; }
    } catch (e2) { /* fall through */ }
    try { console.log("[Exporter] " + text); } catch (e3) { /* ignore */ }
  }

  function notifyError(text) {
    try {
      if (G.Ui && typeof G.Ui.toast === "function") { G.Ui.toast(text, { type: "error", ms: 6000 }); return; }
    } catch (e) { /* fall through */ }
    try {
      if (G.App && typeof G.App.error === "function") { G.App.error(text); return; }
    } catch (e2) { /* fall through */ }
    try { console.error("[Exporter] " + text); } catch (e3) { /* ignore */ }
  }

  function requireDocContext(fnName) {
    if (typeof G.App === "undefined" || !G.App || !G.App.doc) {
      throw new Error(fnName + "：应用尚未初始化，缺少当前文档 App.doc");
    }
    return G.App.doc;
  }

  // Shallow copy of doc with canvas.dpi overridden; only used for read-only
  // previews (FigExport.pixelSize / suggestFilename), never mutated by them.
  function probeDoc(doc, dpi) {
    var canvas = {};
    var key;
    for (key in doc.canvas) {
      if (Object.prototype.hasOwnProperty.call(doc.canvas, key)) canvas[key] = doc.canvas[key];
    }
    if (dpi > 0) canvas.dpi = dpi;
    var out = {};
    for (key in doc) {
      if (Object.prototype.hasOwnProperty.call(doc, key)) out[key] = doc[key];
    }
    out.canvas = canvas;
    return out;
  }

  function singleSelectedScope(doc) {
    var ids = G.App && typeof G.App.selection === "function" ? G.App.selection() : [];
    if (!Array.isArray(ids) || ids.length !== 1) return null;
    var id = ids[0];
    var elements = Array.isArray(doc.elements) ? doc.elements : [];
    for (var i = 0; i < elements.length; i++) {
      if (elements[i] && elements[i].id === id &&
          (elements[i].type === "panel" || elements[i].type === "chart")) return elements[i];
    }
    return null;
  }

  function requireSingleSelectedScope(doc) {
    var scopeElement = singleSelectedScope(doc);
    if (!scopeElement) {
      throw new Error("请返回画布，只选中一张图表或一个图组后再导出；也可在导出范围中选择整个画布。");
    }
    return scopeElement;
  }

  function scopeName(element, doc) {
    var info = element.chart && element.chart.data && element.chart.data.source_info;
    var name = element.name !== element.id && !/^\([a-z0-9]+\)$/i.test(element.name || "") && element.name;
    return (element.chart && element.chart.title) ||
      name || (info && (info.block_label || info.file_name)) || element.label ||
      ((element.type === "chart" ? "图表 " : "图组 ") +
        (doc.elements.filter(function (item) { return item.type === element.type; }).indexOf(element) + 1));
  }

  function scopeFilename(doc, ext, opts) {
    var filename = G.FigExport.suggestFilename(doc, ext, opts);
    if (opts.panel_id) {
      var selected = doc.elements.find(function (item) { return item.id === opts.panel_id; });
      var name = scopeName(selected, doc).replace(/[<>:"/\\|?*\u0000-\u001f]/g, "_");
      filename = filename.replace("_" + opts.panel_id + "_", "_" + name + "_");
    }
    return filename;
  }

  // Read just the existing chart frames and axis titles. The editor may compact
  // marks, so never derive the chart's size from the bounding box of its points.
  function clippingNotice(doc, scope) {
    var svg = G.App.stage && G.App.stage.svgEl;
    if (!svg || !svg.isConnected || G.App.doc !== doc || !G.FigDoc) return "";
    try {
      var layers = Array.from(svg.querySelectorAll("g[data-fig-id]"));
      var root = scope ? layers.find(function (g) { return g.dataset.figId === scope.id; }) : svg;
      if (!root) return "";
      var area = scope ? G.FigRender.panelBBox(doc, scope.id) :
        { x: 0, y: 0, w: doc.canvas.width_mm, h: doc.canvas.height_mm };
      // Scoped SVG exports omit the selected layer's ancestors. Cancel their
      // transforms along with zoom and scrolling, but retain title rotation.
      var toPage = (scope ? root.parentElement : svg).getScreenCTM().inverse();
      var notes = [];
      var hasFrame = false, hasTitle = false;
      function inspect(chart, part, node, x, y, w, h) {
        if (!(w > 0 && h > 0)) return;
        var matrix = toPage.multiply(node.getScreenCTM());
        var corners = [[x, y], [x + w, y], [x, y + h], [x + w, y + h]].map(function (p) {
          return new DOMPoint(p[0], p[1]).matrixTransform(matrix);
        });
        var sides = [];
        // Allow for rounding of millimetres and rendered SVG coordinates.
        if (corners.some(p => p.x < area.x - 0.01)) sides.push("左");
        if (corners.some(p => p.x > area.x + area.w + 0.01)) sides.push("右");
        if (corners.some(p => p.y < area.y - 0.01)) sides.push("上");
        if (corners.some(p => p.y > area.y + area.h + 0.01)) sides.push("下");
        if (!sides.length) return;
        if (part === "图框") hasFrame = true;
        else hasTitle = true;
        var name = String(chart.name || chart.id);
        if (name.length > 28) name = name.slice(0, 27) + "…";
        notes.push("「" + name + "」的" + part + "超出" + sides.join("、") + "边界");
      }
      var elements = new Map(doc.elements.map(el => [el.id, el]));
      layers.forEach(function (group) {
        if (!group.hasAttribute("data-chart-type") || !root.contains(group)) return;
        var chart = elements.get(group.dataset.figId);
        if (!chart || chart.visible === false || chart.type !== "chart") return;
        var box = G.FigDoc.bbox(doc, chart.id, { recursive: false });
        inspect(chart, "图框", group.parentElement, box.x, box.y, box.w, box.h);
        group.querySelectorAll('text[data-chart-part^="axis-title-"]').forEach(function (title) {
          var axis = title.dataset.chartPart.slice("axis-title-".length);
          var part = ({ x: "横轴", y: "纵轴", y2: "右轴" })[axis] || "坐标轴";
          var b = title.getBBox();
          inspect(chart, part + "标题", title, b.x, b.y, b.width, b.height);
        });
      });
      if (!notes.length) return "";
      var advice = [];
      if (hasFrame) advice.push("将图表移入导出范围");
      if (hasTitle) advice.push("缩短轴标题或减小字号，保留单位");
      return notes.slice(0, 2).join("，") + (notes.length > 2 ? "等 " + notes.length + " 处" : "") +
        "，导出时可能被裁切。请" + advice.join("，并") + "。";
    } catch (e) { return ""; } // A missing stage or SVG measurement must not block export.
  }

  function resolveDpi(canvas, dpiOverride) {
    if (typeof dpiOverride === "number" && dpiOverride > 0) return dpiOverride;
    if (canvas && typeof canvas.dpi === "number" && canvas.dpi > 0) return canvas.dpi;
    return 300;
  }

  function currentPreset() {
    try {
      if (G.App && typeof G.App.currentJournal === "function") return G.App.currentJournal();
    } catch (e) { /* no preset */ }
    return null;
  }

  // Preferred journal formats first, then the remaining v1 formats.
  function formatOrder() {
    var order = [];
    var recommended = {};
    var preset = currentPreset();
    if (preset && preset.preferred_formats && preset.preferred_formats.length) {
      for (var i = 0; i < preset.preferred_formats.length; i++) {
        var token = String(preset.preferred_formats[i]).toUpperCase();
        var f = PRESET_TO_FORMAT[token];
        if (f && order.indexOf(f) === -1) {
          order.push(f);
          recommended[f] = true;
        }
      }
    }
    for (var j = 0; j < EXPORT_FORMATS.length; j++) {
      if (order.indexOf(EXPORT_FORMATS[j]) === -1) order.push(EXPORT_FORMATS[j]);
    }
    return { order: order, recommended: recommended, preset: preset };
  }

  // Preferred tokens that v1 cannot export (AI / EPS)
  function externalPreferredTokens(preset) {
    var out = [];
    if (preset && preset.preferred_formats && preset.preferred_formats.length) {
      for (var i = 0; i < preset.preferred_formats.length; i++) {
        var token = String(preset.preferred_formats[i]).toUpperCase();
        if (PRESET_EXTERNAL.indexOf(token) !== -1 && out.indexOf(token) === -1) out.push(token);
      }
    }
    return out;
  }

  function pixelSizeFor(doc, dpi, panelId) {
    if (typeof G.FigExport === "undefined" || !G.FigExport || typeof G.FigExport.pixelSize !== "function") {
      throw new Error("导出功能未加载（缺少渲染内核），请刷新页面重试");
    }
    return G.FigExport.pixelSize(probeDoc(doc, dpi), { panel_id: panelId });
  }

  // Human-readable warning when the requested pixel size exceeds what
  // browsers usually allow for canvas rasterization.
  function pixelLimitWarning(w, h) {
    if (w > MAX_SIDE_PX || h > MAX_SIDE_PX) {
      return "像素尺寸 " + w + " × " + h + " px 超过浏览器画布单边上限（约 " + MAX_SIDE_PX + " px），导出很可能失败，请降低 DPI 或改用 v2 服务端导出。";
    }
    if (w * h > MAX_AREA_PX) {
      return "像素尺寸 " + w + " × " + h + " px（约 " + Math.round(w * h / 1000000) + " MP）过大，导出可能缓慢或被浏览器拒绝，建议降低 DPI 或改用 v2 服务端导出。";
    }
    return null;
  }

  // ------------------------------------------------------------------
  // Export pipeline (calls the frozen kernel FigExport)
  // ------------------------------------------------------------------

  // FigExport.toSVGBlob is synchronous per API.md; the raster/TIFF/PDF
  // exporters return Promises. Normalize everything to a Promise.
  function asPromise(value) {
    return (value && typeof value.then === "function") ? value : Promise.resolve(value);
  }

  function boundPair(doc) {
    return !!(doc && doc.meta && (doc.meta.pair_bindings || Object.hasOwn(doc.meta, "pair_measurements_v1")));
  }

  // Use the same checked page for browser downloads, quick exports and saves.
  // Never retry a refused export using the standalone browser renderer.
  async function checkedDownload(doc, format, opts) {
    var response = await G.fetch("/api/export", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ doc: doc, format: format, dpi: opts.dpi, quality: opts.quality,
        panel_id: opts.panel_id || null, transparent: opts.transparent === true, filename: opts.filename })
    }).catch(function () {
      throw new Error("无法连接本机导出服务，请确认工作台已启动。");
    });
    var type = format === "pdf" ? "application/pdf" : "image/" + (format === "svg" ? "svg+xml" : format);
    if (!response.ok || (response.headers.get("Content-Type") || "").split(";")[0] !== type) {
      var data = await response.json().catch(function () { return {}; });
      throw new Error(data.error || "本机服务未能导出，请检查工作台连接。");
    }
    var blob = await response.blob();
    if (!blob.size) throw new Error("本机服务返回的导出文件为空。");
    return { blob: blob, review_count: Number(response.headers.get("X-Figure-Review-Count")) };
  }

  function exportOne(doc, format, opts) {
    var o = opts || {};
    if (typeof G.FigExport === "undefined" || !G.FigExport) {
      return Promise.reject(new Error("导出功能未加载（缺少渲染内核），请刷新页面重试"));
    }
    try {
      if (boundPair(doc) || (G.location && /^https?:$/.test(G.location.protocol))) {
        return checkedDownload(doc, format, o);
      }
      if (format === "png" || format === "jpeg") {
        return asPromise(G.FigExport.toRasterBlob(doc, {
          format: format, dpi: o.dpi, quality: o.quality,
          panel_id: o.panel_id, transparent: o.transparent === true
        }));
      }
      if (format === "tiff") {
        return asPromise(G.FigExport.toTIFFBlob(doc, {
          dpi: o.dpi, panel_id: o.panel_id, transparent: o.transparent === true
        }));
      }
      if (format === "svg") {
        return asPromise(G.FigExport.toSVGBlob(doc, {
          panel_id: o.panel_id, transparent: o.transparent === true
        }));
      }
      if (format === "pdf") {
        return asPromise(G.FigExport.toPDFBlob(doc, {
          dpi: o.dpi, panel_id: o.panel_id, transparent: o.transparent === true
        }));
      }
      return Promise.reject(new Error("不支持的导出格式：" + format + "（支持 png/jpeg/tiff/svg/pdf）"));
    } catch (e) {
      // FigExport throws synchronously on invalid input — normalize to rejection
      return Promise.reject(e instanceof Error ? e : new Error(String(e)));
    }
  }

  // Runs one export and triggers the browser download.
  // opts: { dpi, quality, filename, onStage(text) }
  function doExport(doc, format, opts) {
    var o = opts || {};
    return new Promise(function (resolve, reject) {
      function stage(text) {
        try { if (typeof o.onStage === "function") o.onStage(text); } catch (e) { /* ignore */ }
      }
      stage("正在准备导出…");
      // Small delay so the progress UI paints before heavy synchronous work
      setTimeout(function () {
        exportOne(doc, format, o).then(function (result) {
          var blob = result instanceof Blob ? result : result && result.blob;
          if (!(blob instanceof Blob)) {
            throw new Error("导出模块未返回 Blob 文件");
          }
          stage("正在触发浏览器下载…");
          G.FigExport.download(blob, o.filename);
          var exported = { format: format, filename: o.filename, blob: blob, bytes: blob.size };
          if (result.review_count) exported.review_count = result.review_count;
          resolve(exported);
        }).catch(reject);
      }, 50);
    });
  }

  // Chinese reason + troubleshooting hints for a failed export.
  function diagnose(format, err) {
    var meta = FORMAT_META[format] || { label: String(format) };
    var msg = (err && err.message) ? err.message : String(err);
    if (msg.indexOf("版面核验未通过") !== -1) return msg;
    if (boundPair(G.App && G.App.doc)) {
      return "双图导出失败：" + msg + (pairConflict(msg) ? " 可在左下角「核对标注」。" : "");
    }
    var tips = [];
    try {
      var doc = G.App && G.App.doc;
      if (doc && doc.canvas && (format === "png" || format === "jpeg" || format === "tiff" || format === "pdf")) {
        var dpi = (state.dialog && state.dialog.ui) ? state.dialog.ui.lastDpi : null;
        var panelId = (state.dialog && state.dialog.ui) ? state.dialog.ui.lastPanelId : null;
        var px = pixelSizeFor(doc, dpi > 0 ? dpi : undefined, panelId);
        var limit = pixelLimitWarning(px.width, px.height);
        if (limit) tips.push(limit);
      }
    } catch (e) { /* context unavailable */ }
    if (format === "tiff") {
      tips.push("TIFF 导出需要图像编码组件，当前未加载，请刷新页面重试。");
    }
    if (format === "png" || format === "jpeg") {
      tips.push("请确认 DPI 没有过大（超出浏览器画布上限会失败），可降低 DPI 后重试；若文档含外部图片，请确保其已内联为 data URL。");
    }
    if (format === "pdf") {
      tips.push("v1 的 PDF 为栅格化单页实现；如需矢量 PDF/EPS/AI，请改用 v2 服务端导出。");
    }
    if (format === "svg") {
      tips.push("SVG 导出不依赖 canvas，失败通常是文档渲染出错，请检查文档元素数据是否完整。");
    }
    tips.push("若反复失败，请改用 v2 服务端导出（v2-server），或更换最新版 Chrome/Edge 后重试。");
    return "导出 " + meta.label + " 失败：" + msg + "。建议：" + tips.join(" ");
  }

  // ------------------------------------------------------------------
  // Public API
  // ------------------------------------------------------------------

  function quickExport(format) {
    if (state.busy) {
      return Promise.reject(new Error("已有导出任务正在进行，请等待其完成后再试"));
    }
    if (EXPORT_FORMATS.indexOf(format) === -1) {
      return Promise.reject(new Error("Exporter.quickExport：不支持的格式 " + JSON.stringify(format) + "，支持 png/jpeg/tiff/svg/pdf"));
    }
    var doc;
    try {
      doc = requireDocContext("Exporter.quickExport");
    } catch (e) {
      return Promise.reject(e);
    }
    if (typeof G.FigExport === "undefined" || !G.FigExport || typeof G.FigExport.suggestFilename !== "function") {
      return Promise.reject(new Error("导出功能未加载（缺少渲染内核），请刷新页面重试"));
    }
    var meta = FORMAT_META[format];
    var dpi = resolveDpi(doc.canvas, null);
    var filename;
    try {
      filename = G.FigExport.suggestFilename(doc, meta.ext);
    } catch (e) {
      return Promise.reject(e);
    }
    state.busy = true;
    var notice = clippingNotice(doc, null);
    notify("正在导出 " + meta.label + "（" + dpi + " DPI）…" + notice,
      { type: "info", ms: notice ? 9000 : 3000 });
    return doExport(doc, format, { dpi: dpi, quality: 0.92, filename: filename }).then(function (res) {
      state.busy = false;
      showExportSuccess(doc, res);
      return res;
    }, function (err) {
      state.busy = false;
      var reason = new Error(diagnose(format, err));
      notifyError(reason.message);
      throw reason;
    });
  }

  // ------------------------------------------------------------------
  // Dialog (self-contained overlay, mounted into #modal-root when present)
  // ------------------------------------------------------------------

  function injectStyle() {
    if (state.styleInjected) return;
    state.styleInjected = true;
    var css = "@keyframes exporter-progress-slide{0%{transform:translateX(-100%)}100%{transform:translateX(340%)}}" +
              ".exporter-progress-fill{width:30%;height:100%;background:#2f6fed;border-radius:4px;animation:exporter-progress-slide 1.1s linear infinite}";
    var styleEl = document.createElement("style");
    styleEl.id = "exporter-progress-style";
    styleEl.textContent = css;
    document.head.appendChild(styleEl);
  }

  function el(tag, style, text) {
    var node = document.createElement(tag);
    if (style) {
      for (var k in style) {
        if (Object.prototype.hasOwnProperty.call(style, k)) node.style[k] = style[k];
      }
    }
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function buildDialog() {
    injectStyle();

    var overlay = el("div", {
      position: "fixed", left: "0", top: "0", right: "0", bottom: "0",
      background: "rgba(0,0,0,0.45)", display: "flex",
      alignItems: "center", justifyContent: "center", zIndex: "1000"
    });

    var panel = el("div", {
      background: "#FFFFFF", color: "#222222", borderRadius: "10px",
      width: "470px", maxWidth: "92vw", maxHeight: "88vh",
      display: "flex", flexDirection: "column", overflow: "hidden",
      padding: "0", boxSizing: "border-box",
      fontFamily: '"Segoe UI","Microsoft YaHei",Arial,sans-serif', fontSize: "13px",
      boxShadow: "0 8px 30px rgba(0,0,0,0.35)"
    });
    panel.setAttribute("data-export-dialog", "true");
    overlay.appendChild(panel);

    var title = el("div", { fontSize: "16px", fontWeight: "bold", marginBottom: "10px" }, "导出图像");
    panel.appendChild(title);

    var journalInfo = el("div", {
      background: "#F5F7FA", border: "1px solid #E3E8EF", borderRadius: "6px",
      padding: "8px 10px", marginBottom: "10px", lineHeight: "1.5", color: "#444"
    });
    panel.appendChild(journalInfo);

    // --- export scope ---
    panel.appendChild(el("div", { fontWeight: "bold", margin: "6px 0 4px" }, "导出范围"));
    var scopeSelect = el("select", {
      width: "100%", boxSizing: "border-box", padding: "6px 8px",
      border: "1px solid #C9D1DB", borderRadius: "4px", background: "#FFFFFF"
    });
    var wholeOption = el("option", null, "整个画布（含所有图表）");
    wholeOption.value = "canvas";
    var panelOption = el("option", null, "仅选中的图表或图组");
    panelOption.value = "panel";
    scopeSelect.appendChild(wholeOption);
    scopeSelect.appendChild(panelOption);
    panel.appendChild(scopeSelect);
    var scopeHint = el("div", { margin: "5px 0 0", color: "#555", lineHeight: "1.5" });
    panel.appendChild(scopeHint);
    var clippingHint = el("div", {
      margin: "6px 0 0", padding: "7px 10px", borderLeft: "3px solid #B45309",
      background: "#FEF6E7", color: "#85420A", lineHeight: "1.5", overflowWrap: "anywhere"
    });
    clippingHint.setAttribute("data-export-clipping", "");
    clippingHint.setAttribute("role", "status");
    panel.appendChild(clippingHint);

    // --- format list ---
    panel.appendChild(el("div", { fontWeight: "bold", margin: "6px 0 4px" }, "格式"));
    var fmtList = el("div");
    panel.appendChild(fmtList);

    var transparentRow = el("label", {
      display: "flex", alignItems: "center", gap: "7px", margin: "8px 0 0",
      lineHeight: "1.5", cursor: "pointer"
    });
    var transparentInput = el("input");
    transparentInput.type = "checkbox";
    transparentRow.appendChild(transparentInput);
    transparentRow.appendChild(document.createTextNode("PNG 透明背景（仅 PNG；保留显式白色图元，去除默认画布底色）"));
    panel.appendChild(transparentRow);

    var fmtRows = {};
    var ui = {
      overlay: overlay,
      journalInfo: journalInfo,
      scopeSelect: scopeSelect,
      scopeHint: scopeHint,
      transparentInput: transparentInput,
      fmtList: fmtList,
      fmtRows: fmtRows,
      selectedFormat: null,
      dpiInput: null,
      qualityRow: null,
      qualityInput: null,
      qualityValue: null,
      pixelLine: null,
      warnLine: null,
      filenameInput: null,
      filenameDirty: false,
      saveModeDownloadRadio: null,
      saveModeDirRadio: null,
      progressArea: null,
      progressText: null,
      exportBtn: null,
      lastDpi: null,
      lastExport: null
    };

    function selectedMeta() { return FORMAT_META[ui.selectedFormat]; }

    function renderFormatRows() {
      var ord = formatOrder();
      fmtList.textContent = "";
      ui.fmtRows = {};
      ui.order = ord.order;
      ui.recommended = ord.recommended;
      for (var i = 0; i < ord.order.length; i++) {
        (function (format) {
          var meta = FORMAT_META[format];
          var row = el("div", {
            display: "flex", alignItems: "center", gap: "8px",
            border: "1px solid #D9DFE7", borderRadius: "6px",
            padding: "7px 10px", marginBottom: "6px", cursor: "pointer",
            background: "#FFFFFF"
          });
          var dot = el("span", {
            width: "12px", height: "12px", borderRadius: "50%",
            border: "2px solid #B8C2CE", flexShrink: "0", boxSizing: "border-box"
          });
          var name = el("span", { fontWeight: "bold", minWidth: "44px" }, meta.label);
          var badge = null;
          if (ord.recommended[format]) {
            badge = el("span", {
              background: "#E7F0FF", color: "#2F6FED", borderRadius: "4px",
              padding: "1px 6px", fontSize: "11px", flexShrink: "0"
            }, "期刊推荐");
          }
          var desc = el("span", { color: "#666", fontSize: "12px" }, meta.desc);
          row.appendChild(dot);
          row.appendChild(name);
          if (badge) row.appendChild(badge);
          row.appendChild(desc);
          row.addEventListener("click", function () {
            ui.selectedFormat = format;
            ui.filenameDirty = false; // regenerate filename with the new extension
            refresh();
          });
          fmtList.appendChild(row);
          ui.fmtRows[format] = { row: row, dot: dot };
        })(ord.order[i]);
      }
      if (!ui.selectedFormat || ord.order.indexOf(ui.selectedFormat) === -1) {
        ui.selectedFormat = ord.order[0];
      }
    }

    // --- DPI ---
    panel.appendChild(el("div", { fontWeight: "bold", margin: "10px 0 4px" }, "DPI（分辨率）"));
    var dpiRow = el("div", { display: "flex", alignItems: "center", gap: "6px" });
    var dpiInput = el("input", { width: "90px", padding: "5px 6px", border: "1px solid #C9D1DB", borderRadius: "4px" });
    dpiInput.type = "number";
    dpiInput.min = "36";
    dpiInput.max = "2400";
    dpiInput.step = "1";
    dpiRow.appendChild(dpiInput);
    var quickDpis = [72, 150, 300, 600];
    var preset = currentPreset();
    if (preset && typeof preset.dpi_recommended === "number" && quickDpis.indexOf(preset.dpi_recommended) === -1) {
      quickDpis.push(preset.dpi_recommended);
    }
    for (var qi = 0; qi < quickDpis.length; qi++) {
      (function (v) {
        var b = el("button", {
          padding: "4px 8px", border: "1px solid #C9D1DB", borderRadius: "4px",
          background: "#F5F7FA", cursor: "pointer", fontSize: "12px"
        }, String(v));
        b.type = "button";
        b.addEventListener("click", function () {
          dpiInput.value = String(v);
          refresh();
        });
        dpiRow.appendChild(b);
      })(quickDpis[qi]);
    }
    panel.appendChild(dpiRow);

    // --- pixel size preview ---
    var pixelLine = el("div", { margin: "8px 0 0", color: "#333", lineHeight: "1.5" });
    panel.appendChild(pixelLine);

    // --- jpeg quality ---
    var qualityRow = el("div", { display: "flex", alignItems: "center", gap: "8px", margin: "8px 0 0" });
    qualityRow.appendChild(el("span", null, "JPEG 质量"));
    var qualityInput = el("input", { width: "140px" });
    qualityInput.type = "range";
    qualityInput.min = "0.3";
    qualityInput.max = "1";
    qualityInput.step = "0.01";
    qualityInput.value = "0.92";
    var qualityValue = el("span", { color: "#555" }, "92%");
    qualityRow.appendChild(qualityInput);
    qualityRow.appendChild(qualityValue);
    panel.appendChild(qualityRow);

    // --- filename ---
    panel.appendChild(el("div", { fontWeight: "bold", margin: "10px 0 4px" }, "文件名"));
    var filenameInput = el("input", {
      width: "100%", boxSizing: "border-box", padding: "6px 8px",
      border: "1px solid #C9D1DB", borderRadius: "4px", fontFamily: "Consolas,monospace"
    });
    filenameInput.type = "text";
    panel.appendChild(filenameInput);

    // --- R07/R08 保存方式：浏览器下载（默认）或服务端直接写入本机文件夹 ---
    // 受限窗口（内嵌浏览器）下载可能不落地；写盘模式走同一 canonical SVG
    // + figraster 服务端链，任何窗口可用，产物在用户数据目录 exports/ 下。
    panel.appendChild(el("div", { fontWeight: "bold", margin: "10px 0 4px" }, "保存方式"));
    var saveModeRow = el("div", { display: "flex", gap: "14px", flexWrap: "wrap", margin: "4px 0 0" });
    var dlRadio = el("input"); dlRadio.type = "radio"; dlRadio.name = "export-save-mode";
    var dirRadio = el("input"); dirRadio.type = "radio"; dirRadio.name = "export-save-mode";
    var SAVE_MODE_KEY = "figstudio.export.saveMode";
    try {
      var savedMode = G.localStorage.getItem(SAVE_MODE_KEY);
      dirRadio.checked = savedMode === "dir";
      dlRadio.checked = savedMode !== "dir";
    } catch (e) { dlRadio.checked = true; }
    function rememberMode() {
      try { G.localStorage.setItem(SAVE_MODE_KEY, dirRadio.checked ? "dir" : "download"); }
      catch (e2) { /* localStorage 不可用时保持默认 */ }
    }
    dlRadio.addEventListener("change", rememberMode);
    dirRadio.addEventListener("change", rememberMode);
    // 注意：el(tag, style, text) 第三参是文本，不能传子节点数组——手动组装
    var dlLabel = el("label", { display: "flex", gap: "5px", alignItems: "center", cursor: "pointer" });
    dlLabel.appendChild(dlRadio);
    dlLabel.appendChild(el("span", null, "浏览器下载"));
    saveModeRow.appendChild(dlLabel);
    var dirLabel = el("label", { display: "flex", gap: "5px", alignItems: "center", cursor: "pointer" });
    dirLabel.appendChild(dirRadio);
    dirLabel.appendChild(el("span", null, "保存到本机文件夹（受限窗口可用）"));
    saveModeRow.appendChild(dirLabel);
    panel.appendChild(saveModeRow);
    var dirHint = el("div", {
      color: "#555", fontSize: "11px", margin: "4px 0 0", lineHeight: "1.5"
    }, "写盘模式：文件保存到用户数据目录 exports/ 文件夹（导出后显示完整路径），同名自动加序号不覆盖。");
    dirHint.style.display = dirRadio.checked ? "block" : "none";
    dirRadio.addEventListener("change", function () { dirHint.style.display = dirRadio.checked ? "block" : "none"; });
    dlRadio.addEventListener("change", function () { dirHint.style.display = dirRadio.checked ? "none" : "block"; });
    panel.appendChild(dirHint);
    ui.saveModeDownloadRadio = dlRadio;
    ui.saveModeDirRadio = dirRadio;

    // --- warning line ---
    var warnLine = el("div", {
      color: "#B45309", background: "#FEF6E7", border: "1px solid #F5D9A8",
      borderRadius: "6px", padding: "6px 10px", margin: "10px 0 0",
      lineHeight: "1.5", display: "none"
    });
    panel.appendChild(warnLine);

    // --- progress area ---
    var progressArea = el("div", {
      margin: "12px 0 0", padding: "8px 10px", background: "#F0F6FF",
      border: "1px solid #C9DCFA", borderRadius: "6px", display: "none"
    });
    var barTrack = el("div", {
      height: "8px", background: "#DCE7F7", borderRadius: "4px",
      overflow: "hidden", marginBottom: "6px"
    });
    var barFill = el("div", null);
    barFill.setAttribute("class", "exporter-progress-fill");
    barTrack.appendChild(barFill);
    var progressText = el("div", { color: "#2A4B8D", fontSize: "12px" }, "");
    progressArea.appendChild(barTrack);
    progressArea.appendChild(progressText);
    panel.appendChild(progressArea);

    // --- footer buttons（固定在对话框底部，不随内容滚动） ---
    var footer = el("div", {
      display: "flex", justifyContent: "flex-end", gap: "8px",
      flex: "0 0 auto", padding: "12px 20px",
      borderTop: "1px solid #E3E8EF", background: "#FFFFFF"
    });
    var cancelBtn = el("button", {
      padding: "7px 14px", border: "1px solid #C9D1DB", borderRadius: "6px",
      background: "#FFFFFF", cursor: "pointer"
    }, "关闭");
    cancelBtn.type = "button";
    var exportBtn = el("button", {
      padding: "7px 16px", border: "1px solid #2F6FED", borderRadius: "6px",
      background: "#2F6FED", color: "#FFFFFF", cursor: "pointer", fontWeight: "bold"
    }, "导出");
    exportBtn.type = "button";
    exportBtn.addEventListener("click", function () { runDialogExport(); });
    footer.appendChild(cancelBtn);
    footer.appendChild(exportBtn);
    panel.appendChild(footer);

    // 三段式布局：标题固定在上；中间全部控件进可滚动 body；按钮行固定在底部。
    // panel 已是 flex 列且 overflow:hidden，这里只重排既有子节点，不改任何控件/逻辑。
    var header = el("div", { flex: "0 0 auto", padding: "16px 20px 0" });
    var body = el("div", {
      flex: "1 1 auto", minHeight: "0", overflowY: "auto", padding: "6px 20px 10px"
    });
    header.appendChild(title);                 // 标题移入固定头部
    Array.prototype.slice.call(panel.children).forEach(function (child) {
      if (child !== footer) body.appendChild(child);  // 其余内容（除 footer）移入滚动体
    });
    panel.appendChild(header);
    panel.appendChild(body);
    panel.appendChild(footer);                 // footer 已是最后一个，appendChild 移到末尾

    ui.dpiInput = dpiInput;
    ui.qualityRow = qualityRow;
    ui.qualityInput = qualityInput;
    ui.qualityValue = qualityValue;
    ui.pixelLine = pixelLine;
    ui.warnLine = warnLine;
    ui.filenameInput = filenameInput;
    ui.progressArea = progressArea;
    ui.progressText = progressText;
    ui.exportBtn = exportBtn;
    ui.cancelBtn = cancelBtn;

    function getDpi() {
      var v = parseFloat(dpiInput.value);
      if (!(v > 0)) return 0;
      return Math.round(v);
    }

    function refresh() {
      var doc;
      try { doc = requireDocContext("Exporter.refresh"); } catch (e) { return; }
      var dpi = getDpi();
      var meta = selectedMeta();
      var probe = (dpi > 0) ? probeDoc(doc, dpi) : doc;
      var presetNow = currentPreset();
      var wantsPanel = scopeSelect.value === "panel";
      var selectedScope = singleSelectedScope(doc);
      var scopeOpts = { panel_id: wantsPanel && selectedScope ? selectedScope.id : null };
      var notice = wantsPanel && !selectedScope ? "" : clippingNotice(doc, wantsPanel ? selectedScope : null);
      clippingHint.textContent = notice;
      clippingHint.hidden = !notice;

      if (ui.selectedFormat !== "png") transparentInput.checked = false;
      transparentInput.disabled = ui.selectedFormat !== "png";
      transparentInput.parentNode.style.color = transparentInput.disabled ? "#888888" : "#222222";
      if (!wantsPanel) {
        scopeHint.style.color = "#555555";
        scopeHint.textContent = "将导出整个画布，包含画布上的所有图表、文字和图片。";
      } else if (!selectedScope) {
        scopeHint.style.color = "#B45309";
        scopeHint.textContent = "请返回画布，只选中一张图表或一个图组；也可改选整个画布。";
      } else if (selectedScope.type === "chart") {
        scopeHint.style.color = "#2A4B8D";
        scopeHint.textContent = "已选图表：" + scopeName(selectedScope, doc) + "；仅导出这张图。需要全部内容时，可在上方改选整个画布。";
      } else {
        scopeHint.style.color = "#2A4B8D";
        scopeHint.textContent = "已选图组：" + scopeName(selectedScope, doc) + "；仅导出该图组及其标签。";
      }

      // format row highlight
      for (var f in ui.fmtRows) {
        if (Object.prototype.hasOwnProperty.call(ui.fmtRows, f)) {
          var sel = (f === ui.selectedFormat);
          ui.fmtRows[f].row.style.border = sel ? "2px solid #2F6FED" : "1px solid #D9DFE7";
          ui.fmtRows[f].row.style.background = sel ? "#EEF5FF" : "#FFFFFF";
          ui.fmtRows[f].dot.style.border = sel ? "2px solid #2F6FED" : "2px solid #B8C2CE";
          ui.fmtRows[f].dot.style.background = sel ? "#2F6FED" : "transparent";
        }
      }

      // journal info
      var external = externalPreferredTokens(presetNow);
      if (presetNow && presetNow.preferred_formats && presetNow.preferred_formats.length) {
        var text = "当前期刊预设：" + presetNow.name + "；投稿首选格式：" + presetNow.preferred_formats.join("、") + "。";
        if (external.length) {
          text += "其中 " + external.join("、") + " 为矢量源文件格式，v1 无法导出，请改用 v2 服务端导出或在专业矢量软件中处理。";
        }
        journalInfo.textContent = text;
      } else {
        journalInfo.textContent = "未应用期刊预设 —— 可在右侧“期刊预设”面板应用后，此处将推荐该期刊的首选格式。";
      }

      // quality row visibility
      qualityRow.style.display = (ui.selectedFormat === "jpeg") ? "flex" : "none";
      qualityValue.textContent = Math.round(parseFloat(qualityInput.value) * 100) + "%";

      // pixel size preview (FigExport.pixelSize)
      try {
        if (wantsPanel && !selectedScope) requireSingleSelectedScope(doc);
        var px = G.FigExport.pixelSize(probe, scopeOpts);
        var box = scopeOpts.panel_id ? G.FigRender.panelBBox(doc, scopeOpts.panel_id) : doc.canvas;
        var boxW = scopeOpts.panel_id ? box.w : box.width_mm;
        var boxH = scopeOpts.panel_id ? box.h : box.height_mm;
        pixelLine.textContent = "像素尺寸：" + px.width + " × " + px.height + " px（" +
          (selectedScope && scopeOpts.panel_id ? scopeName(selectedScope, doc) : "画布") + " " +
          boxW + " × " + boxH + " mm" + (dpi > 0 ? "，" + dpi + " DPI" : "") + "）";
      } catch (e) {
        pixelLine.textContent = "像素尺寸计算失败：" + e.message;
      }

      // filename (FigExport.suggestFilename); respect manual edits unless
      // the format changed (then regenerate so the extension follows)
      try {
        if (wantsPanel && !selectedScope) requireSingleSelectedScope(doc);
        var suggested = scopeFilename(probe, meta.ext, scopeOpts);
        if (!ui.filenameDirty) {
          filenameInput.value = suggested;
        } else {
          // keep user's base name, swap only the extension
          var base = filenameInput.value.replace(/\.[A-Za-z0-9]+$/, "");
          if (base.length > 0) filenameInput.value = base + "." + meta.ext;
          else filenameInput.value = suggested;
        }
      } catch (e) {
        filenameInput.value = "";
      }

      // warnings: selection + pixel limits + journal dpi floor
      var warnings = [];
      if (wantsPanel && !selectedScope) warnings.push("只选中一张图表或一个图组后才能单独导出。");
      try {
        var px2 = G.FigExport.pixelSize(probe, scopeOpts);
        var w = pixelLimitWarning(px2.width, px2.height);
        if (w) warnings.push(w);
      } catch (e2) { /* already shown in pixelLine */ }
      if (presetNow && typeof presetNow.dpi_min === "number" && dpi > 0 && dpi < presetNow.dpi_min) {
        warnings.push("当前 DPI " + dpi + " 低于期刊「" + presetNow.name + "」的最低要求 " + presetNow.dpi_min + " DPI，投稿前请提高分辨率。");
      }
      // R07：逐条期刊规则检查（区分 必须修复/建议/待人工确认；允许带
      // 建议/未知项继续导出，硬性 fail 明确标出）
      try {
        if (G.FigPresets && typeof G.FigPresets.checkJournalRules === "function") {
          var ruleRes = G.FigPresets.checkJournalRules(probe);
          var failText = ruleRes.results.filter(function (r) { return r.status === "fail"; })
            .map(function (r) {
              return "【必须修复】" + r.rule_id + "：" + (r.suggestion || r.property);
            });
          var warnText = ruleRes.results.filter(function (r) { return r.status === "warning"; })
            .map(function (r) {
              return "【建议调整】" + r.rule_id + "：" + (r.suggestion || r.property);
            });
          var unkText = ruleRes.results.filter(function (r) { return r.status === "unknown"; })
            .map(function (r) {
              return "【待人工确认】" + r.rule_id + "：" + (r.suggestion || r.property) +
                (r.verification !== "verified" ? "（规则未经官方页核对）" : "");
            });
          warnings = warnings.concat(failText, warnText, unkText);
        }
      } catch (e3) { /* 规则检查失败不阻断导出对话框 */ }
      if (warnings.length) {
        warnLine.textContent = warnings.join("  ");
        warnLine.style.display = "block";
      } else {
        warnLine.style.display = "none";
      }

      if (!state.busy) {
        exportBtn.textContent = "导出 " + (meta ? meta.label : ui.selectedFormat);
      }
      ui.lastDpi = dpi;
      ui.lastPanelId = scopeOpts.panel_id;
    }

    ui.refresh = refresh;
    ui.renderFormatRows = renderFormatRows;

    ui.getOpts = function () {
      var meta = selectedMeta();
      var doc = requireDocContext("Exporter.getOpts");
      var panelId = scopeSelect.value === "panel" ? requireSingleSelectedScope(doc).id : null;
      var transparent = transparentInput.checked === true;
      if (transparent && ui.selectedFormat !== "png") {
        throw new Error("transparent=true 仅支持 PNG；请先关闭透明背景或改选 PNG");
      }
      var dpi = getDpi();
      if (!ui.filenameDirty) {
        filenameInput.value = scopeFilename(probeDoc(doc, dpi), meta.ext, { panel_id: panelId });
      }
      return {
        format: ui.selectedFormat,
        dpi: dpi,
        quality: parseFloat(qualityInput.value) || 0.92,
        panel_id: panelId,
        transparent: transparent,
        filename: filenameInput.value
      };
    };

    ui.stage = function (text) {
      progressText.textContent = text;
    };

    ui.setBusy = function (busy) {
      state.busy = busy;
      barTrack.hidden = !busy;
      exportBtn.disabled = busy;
      exportBtn.textContent = busy ? "导出中…" : "导出 " + (selectedMeta() ? selectedMeta().label : ui.selectedFormat);
      progressArea.style.display = busy ? "block" : "none";
      if (!busy) progressText.textContent = "";
    };

    // events
    scopeSelect.addEventListener("change", function () {
      ui.filenameDirty = false;
      refresh();
    });
    dpiInput.addEventListener("input", refresh);
    dpiInput.addEventListener("change", refresh);
    qualityInput.addEventListener("input", function () {
      qualityValue.textContent = Math.round(parseFloat(qualityInput.value) * 100) + "%";
    });
    filenameInput.addEventListener("input", function () {
      ui.filenameDirty = true;
    });

    return ui;
  }

  function closeDialog() {
    var dlg = state.dialog;
    if (!dlg) return;
    state.dialog = null;
    try { document.removeEventListener("keydown", dlg.onKeydown, true); } catch (e) { /* ignore */ }
    try {
      if (dlg.ui.overlay && dlg.ui.overlay.parentNode) {
        dlg.ui.overlay.parentNode.removeChild(dlg.ui.overlay);
      }
    } catch (e2) { /* ignore */ }
    if (typeof dlg.resolve === "function") dlg.resolve(dlg.ui.lastExport || null);
  }

  function open() {
    if (state.busy) {
      var busyErr = new Error("已有导出任务正在进行，请等待其完成后再试");
      notifyError(busyErr.message);
      return Promise.reject(busyErr);
    }
    var doc;
    try {
      doc = requireDocContext("Exporter.open");
    } catch (e) {
      notifyError(e.message);
      return Promise.reject(e);
    }
    if (typeof G.FigExport === "undefined" || !G.FigExport) {
      var missing = new Error("导出功能未加载（缺少渲染内核），请刷新页面重试");
      notifyError(missing.message);
      return Promise.reject(missing);
    }

    // Idempotent: a double-bound #btn-export or repeated open() must not
    // rebuild the dialog — hand back the existing dialog promise instead.
    if (state.dialog && state.dialog.promise) {
      return state.dialog.promise;
    }

    closeDialog(); // never two dialogs at once

    var ui = buildDialog();
    var selected = singleSelectedScope(doc);
    ui.scopeSelect.value = selected && selected.type === "chart" ? "panel" : "canvas";
    ui.renderFormatRows();
    ui.dpiInput.value = String(resolveDpi(doc.canvas, null));
    ui.refresh();

    var host = document.getElementById("modal-root") || document.body;
    host.appendChild(ui.overlay);

    function onKeydown(evt) {
      if (evt.key === "Escape") {
        evt.stopPropagation();
        closeDialog();
      }
    }
    document.addEventListener("keydown", onKeydown, true);
    ui.overlay.addEventListener("click", function (evt) {
      if (evt.target === ui.overlay) closeDialog();
    });
    ui.cancelBtn.addEventListener("click", function () { closeDialog(); });

    var promise = new Promise(function (resolve) {
      state.dialog = {
        ui: ui,
        resolve: resolve,
        onKeydown: onKeydown,
        promise: null
      };
    });
    state.dialog.promise = promise;
    return promise;
  }

  function pairConflict(message) {
    return /^PAIR_(?:ANNOTATION|GUIDE)_CONFLICT\b/.test(message);
  }

  function appendPairCheck(ui) {
    var check = G.Ui.button({ label: "核对标注", variant: "primary", onClick: function () {
      closeDialog();
      G.DataPair.checkAnnotations();
    } });
    check.setAttribute("data-pair-check", "1");
    ui.progressText.appendChild(check);
    check.focus();
  }

  function offerPairCheck(dlg, doc, err) {
    if (state.dialog !== dlg || doc !== G.App.doc || !boundPair(doc) || !pairConflict(err && err.message) ||
        !G.DataPair || !G.DataPair.checkAnnotations) return false;
    var ui = dlg.ui;
    ui.progressArea.style.display = "block";
    ui.progressText.setAttribute("role", "alert");
    ui.progressText.style.overflowWrap = "anywhere";
    ui.progressText.textContent = err.message.startsWith("PAIR_GUIDE_CONFLICT")
      ? "图例或辅助线与计算结果不符，未导出。" : "双图标注与计算结果不符，未导出。";
    appendPairCheck(ui);
    return true;
  }

  function showExportSuccess(doc, result, dlg) {
    var count = boundPair(doc) && Number.isSafeInteger(result.review_count) && result.review_count > 0
      ? result.review_count : 0;
    var notice = count ? "有 " + count + " 项标注需复核" : "";
    var issues = result.export_bounds && result.export_bounds.issues || [];
    var file = result.filename + "（" + formatBytes(result.bytes) + "）";
    if (dlg && state.dialog === dlg) {
      var ui = dlg.ui;
      ui.progressArea.style.display = "block";
      ui.progressText.setAttribute("role", "status");
      ui.progressText.style.whiteSpace = "pre-wrap";
      ui.progressText.style.overflowWrap = "anywhere";
      ui.progressText.textContent = (result.path ? "已保存到本机：\n" : "已下载 ") + file +
        (notice ? "\n" + notice : "") +
        issues.map(function (item) { return "\n" + item.message; }).join("") +
        (result.export_bounds && result.export_bounds.truncated ? "\n另有图表待核对。" : "");
      if (notice && doc === G.App.doc && G.DataPair && G.DataPair.checkAnnotations) appendPairCheck(ui);
    }
    var hint = notice ? "。" + notice + "，点「核对标注」查看。" : "";
    if (issues.length) hint += "。请核对图表边界，详见导出窗口。";
    notify((result.path ? "已导出到 " : "已导出 ") + file + hint,
      { type: "success", ms: notice || result.path ? 9000 : 3000 });
  }

  function runDialogExport() {
    var dlg = state.dialog;
    if (!dlg || state.busy) return;
    var ui = dlg.ui;
    var doc;
    try { doc = requireDocContext("Exporter.export"); } catch (e) {
      notifyError(e.message);
      return;
    }
    var opts;
    try {
      opts = ui.getOpts();
    } catch (e) {
      notifyError(e.message);
      return;
    }
    if (!opts.filename || opts.filename.trim().length === 0) {
      try {
        opts.filename = G.FigExport.suggestFilename(probeDoc(doc, opts.dpi), FORMAT_META[opts.format].ext, {
          panel_id: opts.panel_id
        });
        ui.filenameInput.value = opts.filename;
        ui.filenameDirty = false;
      } catch (e) {
        notifyError("文件名不能为空，且自动生成失败：" + e.message);
        return;
      }
    }
    ui.setBusy(true);
    // R07/R08：写盘模式 → 服务端 canonical 链直接保存到 exports/ 并回显路径
    if (ui.saveModeDirRadio && ui.saveModeDirRadio.checked && typeof G.fetch === "function") {
      try { ui.stage("正在通过服务端导出到文件夹…"); } catch (e) { /* ignore */ }
      G.fetch("/api/export-to-dir", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          doc: doc,
          format: opts.format,
          dpi: opts.dpi,
          quality: opts.format === "jpeg" ? opts.quality : undefined,
          panel_id: opts.panel_id || null,
          transparent: opts.transparent === true,
          filename: opts.filename.trim()
        })
      }).then(function (r) { return r.json(); }).then(function (j) {
        ui.setBusy(false);
        if (!j || j.ok !== true) throw new Error((j && j.error) || "服务端导出失败");
        ui.lastExport = { format: opts.format, filename: j.path, bytes: j.bytes, path: j.path };
        if (j.review_count) ui.lastExport.review_count = j.review_count;
        if (j.export_bounds) ui.lastExport.export_bounds = j.export_bounds;
        showExportSuccess(doc, ui.lastExport, dlg);
      }, function (err) {
        ui.setBusy(false);
        notifyError("服务端导出失败：" + (err && err.message ? err.message : String(err)));
      }).catch(function (err2) {
        ui.setBusy(false);
        if (offerPairCheck(dlg, doc, err2)) return;
        notifyError("服务端导出失败：" + (err2 && err2.message ? err2.message : String(err2)));
      });
      return;
    }
    doExport(doc, opts.format, {
      dpi: opts.dpi,
      quality: opts.quality,
      panel_id: opts.panel_id,
      transparent: opts.transparent,
      filename: opts.filename.trim(),
      onStage: ui.stage
    }).then(function (res) {
      ui.setBusy(false);
      ui.lastExport = res;
      showExportSuccess(doc, res, dlg);
    }, function (err) {
      ui.setBusy(false);
      if (offerPairCheck(dlg, doc, err)) return;
      var reason = diagnose(opts.format, err);
      notifyError(reason);
      if (state.dialog === dlg) {
        ui.progressArea.style.display = "block";
        ui.progressText.setAttribute("role", "alert");
        ui.progressText.style.whiteSpace = "pre-wrap";
        ui.progressText.style.overflowWrap = "anywhere";
        ui.progressText.textContent = "导出失败：" + reason;
      }
    });
  }

  // ------------------------------------------------------------------
  // mount
  // ------------------------------------------------------------------

  function findExportButton(rootEl) {
    if (rootEl && rootEl.tagName === "BUTTON") return rootEl;
    if (rootEl && typeof rootEl.querySelector === "function") {
      var hit = rootEl.querySelector("#btn-export");
      if (hit) return hit;
    }
    try { return document.getElementById("btn-export"); } catch (e) { return null; }
  }

  function mount(rootEl) {
    if (state.mounted) return;
    state.mounted = true;

    var btn = findExportButton(rootEl);
    if (btn && !btn.__exporterBound) {
      btn.__exporterBound = true;
      btn.addEventListener("click", function () { open(); });
      state.boundButton = btn;
    }

    // Refresh an open dialog when the document changes (size / dpi / preset)
    try {
      if (G.App && typeof G.App.on === "function") {
        G.App.on("doc:changed", function () {
          if (state.dialog && state.dialog.ui && typeof state.dialog.ui.refresh === "function") {
            state.dialog.ui.renderFormatRows();
            state.dialog.ui.refresh();
          }
        });
        G.App.on("selection:changed", function () {
          if (state.dialog && state.dialog.ui && typeof state.dialog.ui.refresh === "function") {
            state.dialog.ui.refresh();
          }
        });
      }
    } catch (e) { /* state module not ready; dialog still works */ }
  }

  var Exporter = {
    FORMATS: EXPORT_FORMATS,
    mount: mount,
    open: open,
    quickExport: quickExport
  };

  G.Exporter = Exporter;
})(typeof globalThis !== "undefined" ? globalThis : this);
