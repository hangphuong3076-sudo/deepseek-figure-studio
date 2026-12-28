/* XPS publication figures: native panels/charts, one document transaction. */
(function (global) {
  "use strict";
  // Layout/heuristic defaults; documented as 经验默认值 in xps-peak-suggestions.md.
  var FIGURE_WIDTH_MM = 180, FONT_PT = 8, GAP_MM = 4;
  var SURVEY_SPAN_EV = 500, SURVEY_OFFSET_FRACTION = 0.8;
  var MAIN_LINE_SEARCH_EV = 6, Y_PADDING_FRACTION = 0.06;
  var RESIDUAL_GAP_FRACTION = 0.15;
  var SURVEY_LABEL_HEADROOM = 0.15;
  var COLOR_HUE_STEP_DEG = 137.508;
  var LEGEND_MIN_AREA_PCT = 0.05; // 经验默认值；只影响图例，不删除测量值或拟合曲线。
  var COMPONENT_COLORS = ["#4C72B0", "#DD8452", "#55A868", "#937860", "#B59A00", "#158A9C", "#343D8B"];
  var DOUBLET_COLORS = ["#7B2CBF", "#E0008A", "#984EA3", "#5D237A"];
  function copy(x) { return JSON.parse(JSON.stringify(x)); }
  function info(el) { return el.chart.data.source_info || {}; }
  function hash(el) {
    return String(info(el).sha256 || el.chart.data.raw_source_sha256 || "")
      .replace(/^sha256:/i, "").toLowerCase();
  }
  function region(el) {
    var source = info(el);
    return source.block_label || source.block && source.block.label || el.name || "XPS";
  }
  function regionKey(el) {
    var key = region(el).replace(/\s+(scan|region)\b.*$/i, "").toLowerCase().replace(/\s+/g, "");
    var shell = key.match(/^([a-z]{1,2}\d[spdf])(?:\d(?:\/\d)?)?$/);
    if (shell) return shell[1];
    var table = global.FigPresets.xpsElementLines(), elements = table && table.elements || {};
    var symbol = Object.keys(elements).find(function (s) { return s.toLowerCase() === key; });
    var main = symbol && elements[symbol].lines.find(function (l) { return l.role === "main"; });
    return main ? key + main.line.match(/\d[spdf]/i)[0].toLowerCase() : key;
  }
  function table(el) {
    var c = el.chart, d = c.data && c.data.inline;
    if (!d || !Array.isArray(d.rows) || !Array.isArray(d.columns)) throw new Error("XPS 组图需要内联数据");
    var xi = d.columns.indexOf(c.mapping.x), yi = d.columns.indexOf(c.mapping.y);
    if (xi < 0 || yi < 0) throw new Error("XPS 图表缺少 x/y 映射");
    var points = d.rows.filter(function (r) {
      return typeof r[xi] === "number" && isFinite(r[xi]) && typeof r[yi] === "number" && isFinite(r[yi]);
    }).map(function (r) { return [r[xi], r[yi]]; });
    if (!points.length) throw new Error("XPS 图表没有有效数据点");
    return points;
  }
  function survey(el) {
    if (/survey|wide|全谱|宽谱|^su1s$/i.test(region(el))) return true;
    var xs = table(el).map(function (p) { return p[0]; });
    return Math.max.apply(null, xs) - Math.min.apply(null, xs) >= SURVEY_SPAN_EV;
  }
  function correction(el) {
    return (info(el).instrument || {}).charge_correction ||
      (el.chart.fit && el.chart.fit.spec || {}).charge_correction;
  }
  function confirmed(el) {
    var s = info(el);
    return s.elements || s.provenance && s.provenance.elements;
  }
  function styleChart(el, colors, residual) {
    var c = el.chart, ch = c.characterization;
    el.style = Object.assign({}, el.style, {fontFamily:"Arial", fontSizePt:FONT_PT});
    c.axes = Object.assign({}, c.axes, {title:"", xMin:null, xMax:null, yMin:null, yMax:null});
    ch.x_reverse = true; ch.x_scale = "linear"; ch.normalize = "none"; ch.offset_each_series = null;
    ch.x_label = "Binding energy (eV)"; ch.y_label = ch.y_label || c.axes.yLabel || c.mapping.y;
    ch.peak_annotations = [];
    c.legend = "none";
    c.presentation = {version:1, legend:{position:"none", fontSizePt:FONT_PT, frame:false},
      axes:{x:{title:{fontSizePt:FONT_PT},tick:{fontSizePt:FONT_PT}},
        y:{title:{fontSizePt:FONT_PT},tick:{fontSizePt:FONT_PT}}},
      plot:{componentFill:true, markerFill:"hollow", markerSizePt:2, lineWidthPt:0.35}, series:{}};
    var styles = c.presentation.series;
    styles["raw|" + c.mapping.y + "|s:" + c.mapping.y] = {
      stroke:"#555B61", marker:"circle", markerFill:"hollow", markerSizePt:2, strokeWidthPt:0.3};
    (ch.curves || []).forEach(function (curve) {
      curve.label = curve.label || curve.column;
      styles["curve|" + curve.role + "|s:" + curve.column] = curve.role === "component"
        ? {stroke:colors[curve.label], strokeWidthPt:0.9}
        : curve.role === "fit" ? {stroke:"#C44E52", strokeWidthPt:1.25}
          : {stroke:"#888888", dash:"5 4", strokeWidthPt:0.8};
    });
    if (c.fit) {
      c.fit.legend_all_series = true;
      delete c.fit.residual_offset;
      if (residual && c.data.inline.columns.indexOf("Residual") >= 0) {
        var ys = table(el).map(function (p) { return p[1]; });
        var lo = Math.min.apply(null, ys), hi = Math.max.apply(null, ys);
        var ri = c.data.inline.columns.indexOf("Residual");
        var amplitude = c.data.inline.rows.reduce(function (m, row) {
          return typeof row[ri] === "number" && isFinite(row[ri]) ? Math.max(m, Math.abs(row[ri])) : m;
        }, 0);
        c.fit.residual_offset = lo - amplitude - (hi - lo || 1) * RESIDUAL_GAP_FRACTION;
      }
    }
  }
  function unifyY(charts) {
    var lo = Infinity, hi = -Infinity;
    charts.forEach(function (el) {
      var c = el.chart, d = c.data.inline;
      var columns = [c.mapping.y].concat((c.characterization.curves || []).map(function (cu) { return cu.column; }));
      columns.forEach(function (column) {
        var ci = d.columns.indexOf(column);
        d.rows.forEach(function (row) {
          var v = row[ci];
          if (typeof v === "number" && isFinite(v)) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
        });
      });
      if (c.fit && typeof c.fit.residual_offset === "number") {
        lo = Math.min(lo, c.fit.residual_offset); hi = Math.max(hi, c.fit.residual_offset);
        var ri = d.columns.indexOf("Residual");
        d.rows.forEach(function (row) {
          if (typeof row[ri] === "number" && isFinite(row[ri])) {
            lo = Math.min(lo, row[ri] + c.fit.residual_offset);
            hi = Math.max(hi, row[ri] + c.fit.residual_offset);
          }
        });
      }
    });
    var pad = (hi - lo || 1) * Y_PADDING_FRACTION;
    charts.forEach(function (el) { el.chart.axes.yMin = lo - pad; el.chart.axes.yMax = hi + pad; });
  }
  function palette(charts) {
    var colors = {}, normal = 0, doublet = 0;
    charts.forEach(function (el) {
      (el.chart.characterization.curves || []).forEach(function (cu) {
        if (cu.role !== "component") return;
        var label = cu.label || cu.column;
        if (colors[label]) return;
        var spin = /\d\s*\/\s*2|[₁₃₅₇]\/₂/.test(label);
        var list = spin ? DOUBLET_COLORS : COMPONENT_COLORS, index = spin ? doublet++ : normal++;
        // Larger user models keep distinct deterministic hues instead of cycling colors.
        colors[label] = list[index] || "hsl(" + ((index * COLOR_HUE_STEP_DEG) % 360).toFixed(1) + ",65%,38%)";
      });
    });
    return colors;
  }
  function makeSurvey(samples) {
    var rows = [], annotations = [], sources = [], elementSamples = {}, lineTable = global.FigPresets.xpsElementLines();
    var spans = samples.map(function (s) {
      var ys = table(s.survey).map(function (p) { return p[1]; });
      return Math.max.apply(null, ys) - Math.min.apply(null, ys);
    });
    var offset = (Math.max.apply(null, spans) || 1) * SURVEY_OFFSET_FRACTION;
    samples.forEach(function (s, i) {
      var own = correction(s.survey), shift = own ? Number(own.shift || 0) : s.shift;
      var points = table(s.survey).map(function (p) { return [p[0] + (own ? 0 : shift), p[1]]; });
      points.forEach(function (p) { rows.push([p[0], p[1] + i * offset, s.name]); });
      (s.elements && s.elements.confirmed || []).forEach(function (symbol) {
        if (!elementSamples[symbol]) elementSamples[symbol] = [];
        if (elementSamples[symbol].indexOf(s.name) < 0) elementSamples[symbol].push(s.name);
      });
      sources.push({chart_id:s.survey.id, sha256:s.hash, file_name:s.file, charge_shift_eV:shift, offset:i * offset});
    });
    Object.keys(elementSamples).forEach(function (symbol) {
      var element = lineTable && lineTable.elements[symbol];
      var main = element && element.lines.find(function (l) { return l.role === "main"; });
      if (!main) return;
      // Anchor a single orbital label to the topmost stacked spectrum near the main line.
      var near = rows.filter(function (p) { return Math.abs(p[0] - main.be_eV) <= MAIN_LINE_SEARCH_EV; });
      if (!near.length) return;
      var peak = near.reduce(function (a, b) { return b[1] > a[1] ? b : a; });
      var names = elementSamples[symbol], subset = names.join(", ");
      if (names.every(function (name) { return /^\d+$/.test(name); })) {
        names = names.slice().sort(function (a, b) { return Number(a) - Number(b); });
        var ranges = [];
        for (var i = 0; i < names.length; i++) {
          var start = i;
          while (i + 1 < names.length && Number(names[i + 1]) === Number(names[i]) + 1) i++;
          ranges.push(names[start] + (i > start ? "–" + names[i] : ""));
        }
        subset = ranges.join(", ");
      }
      annotations.push({x:peak[0], label:symbol + " " + main.line.replace(/\d\/\d$/, "") +
        (names.length < samples.length ? " (" + subset + ")" : "")});
    });
    var el = copy(samples[0].survey), c = el.chart;
    c.chartType = "line_multi"; c.mapping = {x:"BE", y:"Intensity", group:"Sample"};
    c.data = {inline:{columns:["BE", "Intensity", "Sample"], rows:rows}, source_info:{
      xps_figures:{kind:"survey", sources:sources, main_line_search_eV:MAIN_LINE_SEARCH_EV}}};
    delete c.fit;
    c.characterization = {technique:"XPS", curves:[]};
    styleChart(el, {}, false);
    c.presentation.plot.markerSizePt = 0;
    samples.forEach(function (s, i) {
      c.presentation.series["group|Sample|s:" + s.name] = {
        stroke:COMPONENT_COLORS[i] || DOUBLET_COLORS[i - COMPONENT_COLORS.length], strokeWidthPt:0.8, marker:"none"};
    });
    c.characterization.peak_annotations = annotations;
    unifyY([el]);
    var ys = rows.map(function (p) { return p[1]; });
    var top = Math.max.apply(null, ys), bottom = Math.min.apply(null, ys);
    c.axes.yMax = top + (top - bottom || 1) * SURVEY_LABEL_HEADROOM;
    return el;
  }
  async function build(options) {
    options = options || {};
    var language = options.language || "en", warnings = [];
    if (["en", "zh"].indexOf(language) < 0) throw new Error("language 必须是 en 或 zh");
    var references = global.FigPresets.peakReferences().templates.filter(function (t) { return t.technique === "xps"; });
    function translate(label, fit) {
      if (language === "zh") return label;
      var own = (fit.spec && fit.spec.components || []).find(function (c) { return c.label === label; });
      var template = references.find(function (t) { return t.id === (fit.spec || {}).template_id; });
      var candidates = (template ? template.components || [] : []).concat(references.reduce(function (all, t) {
        return all.concat(t.components || []);
      }, [])).slice().sort(function (a, b) { return b.label.length - a.label.length; });
      var ref = candidates.find(function (c) { return label === c.label || label.indexOf(c.label + " ") === 0; });
      if (own && own.label_en) return own.label_en;
      if (ref && ref.label_en) return ref.label_en + label.slice(ref.label.length);
      var warning = "Missing label_en: " + label;
      if (warnings.indexOf(warning) < 0) warnings.push(warning);
      return label;
    }
    var app = global.App, doc = app && app.doc;
    if (!doc || !Array.isArray(options.chartIds) || !options.chartIds.length) throw new Error("请指定 XPS 图表 chartIds");
    var samples = [], byHash = {}, regions = {}, order = [];
    options.chartIds.forEach(function (id) {
      var el = global.FigDoc.get(doc, id);
      if (!el || el.type !== "chart" || String((el.chart.characterization || {}).technique).toLowerCase() !== "xps") {
        throw new Error("不是 XPS 图表：" + id);
      }
      table(el);
      var sha = hash(el);
      if (!/^[a-f0-9]{64}$/.test(sha)) throw new Error("XPS 组图需要来源 SHA-256：" + id);
      if (!byHash[sha]) {
        var file = String(info(el).file_name || el.name || sha.slice(0, 8)).split(/[\\/]/).pop();
        var s = {hash:sha, file:file, name:file.replace(/\.[^.]+$/, ""), shift:0, elements:null};
        byHash[sha] = s; samples.push(s);
        doc.elements.forEach(function (sibling) {
          if (!sibling.chart || !sibling.chart.data || hash(sibling) !== sha) return;
          if (!s.elements && confirmed(sibling)) s.elements = confirmed(sibling);
          if (correction(sibling)) s.shift = Number(correction(sibling).shift || 0);
          if (!s.survey && survey(sibling)) s.survey = sibling;
        });
      }
      if (survey(el)) return;
      var key = regionKey(el);
      if (!regions[key]) { regions[key] = {}; order.push(key); }
      if (!regions[key][sha] || el.chart.fit) regions[key][sha] = el;
    });
    // Disambiguate same filenames from different sources without merging samples.
    samples.forEach(function (s) {
      if (samples.filter(function (other) { return other.file === s.file; }).length > 1) s.name += " · " + s.hash.slice(0, 6);
    });
    var operations = [], figures = [], y = doc.canvas.height_mm + GAP_MM;
    doc.elements.filter(function (e) { return !e.parent_id; }).forEach(function (el) {
      var box = global.FigDoc.bbox(doc, el.id, {recursive:true});
      if (box) y = Math.max(y, box.y + box.h + GAP_MM);
    });
    function append(charts, title, kind, names) {
      var sources = charts.map(function (el) { return {kind:"tab", el:el, srcDoc:{elements:[el]}}; });
      var structure = global.Compose._buildStructure(sources, {width:FIGURE_WIDTH_MM, x:0, y:y,
        layout:charts.length <= 3 ? "1xn" : "auto", gap:GAP_MM, aspect:4/3,
        labelFmt:"(a)", labelPt:FONT_PT, labelPos:"inside-top-left", fontFamily:"Arial", labelBold:false});
      var root = structure.elements[0];
      root.name = title;
      root.transform.h += global.FigDoc.SHARED_LEGEND_HEIGHT_MM;
      root.panelLayout.sharedLegend = true;
      var cells = structure.elements.filter(function (e) { return e.parent_id === root.id; });
      cells.forEach(function (cell, i) { cell.panelLayout.label = kind === "survey" ? "XPS survey" : "(" + String.fromCharCode(97 + i) + ") " + names[i]; });
      structure.elements.forEach(function (element) { operations.push({op:"add_element", element:element}); });
      operations.push({op:"panel_layout", targets:[root.id], panel:root.panelLayout});
      figures.push({id:root.id, title:title, kind:kind});
      y += root.transform.h + GAP_MM;
    }
    var surveys = samples.filter(function (s) { return !!s.survey; });
    if (options.includeSurvey !== false && surveys.length) append([makeSurvey(surveys)], "XPS survey", "survey", []);
    order.forEach(function (key) {
      var members = samples.filter(function (s) { return !!regions[key][s.hash]; });
      var originals = members.map(function (s) { return regions[key][s.hash]; });
      var prepared = originals.map(function (source) {
        var el = copy(source), c = el.chart, fit = c.fit || {}, omitted = [];
        (c.characterization.curves || []).forEach(function (cu) {
          if (cu.role !== "component") return;
          var component = (fit.components || []).find(function (item) { return cu.column === "Component: " + item.label; });
          var label = component ? component.label : cu.label || cu.column;
          cu.label = translate(label, fit);
          var ci = c.data.inline.columns.indexOf(cu.column), xi = c.data.inline.columns.indexOf(c.mapping.x);
          var drawn = ci >= 0 && c.data.inline.rows.filter(function (row) {
            return typeof row[xi] === "number" && isFinite(row[xi]) && typeof row[ci] === "number" && isFinite(row[ci]);
          }).length >= 2;
          if (!drawn || !component || !(component.area_percent > LEGEND_MIN_AREA_PCT)) {
            omitted.push({column:cu.column, label:cu.label, area_percent:component ? component.area_percent : null,
              reason:!drawn ? "not_drawn" : !component ? "area_unavailable" : "area_below_threshold"});
          }
        });
        c.data.source_info = c.data.source_info || {};
        c.data.source_info.xps_figures = {region:key, source_chart_id:source.id, language:language,
          legend_min_area_pct:LEGEND_MIN_AREA_PCT, legend_omitted:omitted};
        return el;
      }), colors = palette(prepared);
      function narrow(si) {
        var charts = prepared.map(function (source) {
          var el = copy(source); styleChart(el, colors, si);
          el.chart.data.source_info.xps_figures.kind = si ? "si" : "region";
          return el;
        });
        unifyY(charts);
        var title = key.charAt(0).toUpperCase() + key.slice(1);
        append(charts, title + (si ? " · SI" : ""), si ? "si" : "region", members.map(function (s) { return s.name; }));
      }
      narrow(false);
      if (options.residual === true) narrow(true);
    });
    if (!figures.length) return {figures:[], warnings:warnings};
    operations.push({op:"set_canvas", canvas:{width_mm:Math.max(doc.canvas.width_mm, FIGURE_WIDTH_MM), height_mm:y, dpi:300}});
    var check = global.FigOps.validateAll(operations, doc);
    if (!check.ok) throw new Error(check.errors.join("；"));
    var saved = await app.commit(operations, {label:"生成 XPS 投稿组图", source:"user"});
    if (!saved || !saved.applied) throw new Error("XPS 投稿组图未写入");
    app.select(figures.map(function (f) { return f.id; }));
    return {figures:figures, warnings:warnings};
  }
  global.XpsFigures = {build:build};
})(typeof globalThis !== "undefined" ? globalThis : this);
