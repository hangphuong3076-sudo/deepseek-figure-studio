/*
 * chart-render.js — ChartRender
 *
 * Shared chart-element renderer for type=chart elements
 * (see v2-server/SERVER-API.md: "此逻辑封装在 app/chart-render.js").
 *
 * The module is self-installing: on load it calls ChartRender.install(),
 * which wraps FigData.renderChartSVG in place (kernel files stay untouched)
 * so that every caller — the frozen kernel's FigRender.renderChart included
 * — transparently gets backend renders when a Backend adapter is present.
 * Editor does not need any change.
 *
 * Strategy for one chart element:
 *   1. If a Backend adapter is present and Backend.available is true, its
 *      Backend.renderChart(chartSpec, opts) result (matplotlib SVG) is used.
 *      That call is async, so FigData.renderChartSVG stays synchronous: the
 *      wrapper returns the best currently-known SVG immediately (cached
 *      backend SVG, else the original local FigData render) and kicks off
 *      the async backend render once; when it resolves the result is kept
 *      in an in-memory cache (no duplicate backend requests) and a repaint
 *      is triggered via a direct Editor.render() call — no App event, the
 *      event contract has no chart event.
 *   2. Without a backend the original FigData.renderChartSVG runs
 *      unchanged (pass-through wrapper).
 *   3. Only UnsupportedChartError.svgFragment with the controlled
 *      data-render=unsupported-preview marker may be shown as a local preview.
 *      Invalid size/data/mapping errors propagate. There is no catch-all or
 *      placeholder success fallback; explicit unbound composite panels are
 *      marked empty-layout instead of being presented as real data charts.
 *
 * Units: the original FigData.renderChartSVG returns a fragment in pixel
 * space (mm * dpi / 25.4) while FigRender.toSVG user space is millimetres,
 * so the fragment is wrapped in translate(x y) scale(25.4/dpi). Backend SVG
 * arrives as a full <svg> and is embedded as a nested <svg> positioned in
 * mm; both FigRender.renderChart and ChartRender.placeFragment handle that
 * shape, so the wrapper may return either.
 *
 * Load order: after lib/data.js + lib/render.js, before app/editor.js.
 */
(function (global) {
  'use strict';

  var MM_PER_INCH = 25.4;

  // Cache of backend render results, keyed by stable JSON of
  // {chartSpec, w, h, dpi, journal, palette}. Values:
  //   { state: "pending" | "ok" | "failed", elementId, svg?, warnings?, error? }
  var backendCache = {};

  function fail(msg) {
    throw new Error('ChartRender：' + msg);
  }

  function isObj(v) {
    return v !== null && typeof v === 'object' && !Array.isArray(v);
  }

  // Deterministic key: sort object keys so property order cannot change it.
  function stableJson(v) {
    if (v === null || typeof v !== 'object') return JSON.stringify(v);
    if (Array.isArray(v)) {
      var parts = [];
      for (var i = 0; i < v.length; i++) parts.push(stableJson(v[i]));
      return '[' + parts.join(',') + ']';
    }
    var keys = Object.keys(v).sort();
    var out = [];
    for (var k = 0; k < keys.length; k++) {
      if (typeof v[keys[k]] === 'function') continue;
      out.push(JSON.stringify(keys[k]) + ':' + stableJson(v[keys[k]]));
    }
    return '{' + out.join(',') + '}';
  }

  function esc(s) {
    return String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function fmt(v) {
    var r = Math.round(Number(v) * 1000) / 1000;
    return String(r === 0 ? 0 : r);
  }

  // ------------------------------------------------------------------
  // deterministic placeholder (mm space, origin at element top-left)
  // ------------------------------------------------------------------

  function placeholderSVG(w, h, lines) {
    w = Math.max(0, w);
    h = Math.max(0, h);
    var textLines = Array.isArray(lines) && lines.length ? lines : ['图表不可用'];
    var fs = Math.min(2.6, Math.max(1.4, h / 6));
    var parts = [
      '<rect width="' + fmt(w) + '" height="' + fmt(h) + '"' +
        ' fill="#F7F7F7" stroke="#999999" stroke-width="0.3"/>',
      '<rect x="0.6" y="0.6" width="' + fmt(Math.max(0, w - 1.2)) +
        '" height="' + fmt(Math.max(0, h - 1.2)) + '" fill="none"' +
        ' stroke="#BBBBBB" stroke-width="0.25" stroke-dasharray="1 1"/>'
    ];
    for (var i = 0; i < textLines.length; i++) {
      var y = h / 2 + (i - (textLines.length - 1) / 2) * fs * 1.5;
      parts.push('<text x="' + fmt(w / 2) + '" y="' + fmt(y) +
        '" text-anchor="middle" font-family="Arial" font-size="' + fmt(fs) +
        '" fill="#666666">' + esc(textLines[i]) + '</text>');
    }
    return '<g data-render="placeholder">' + parts.join('') + '</g>';
  }

  // ------------------------------------------------------------------
  // local (FigData) rendering
  // ------------------------------------------------------------------

  function isUnsupportedPreview(svg) {
    return typeof svg === 'string' && /data-render=["']unsupported-preview["']/.test(svg) &&
      /data-real-data=["']false["']/.test(svg);
  }

  function isUnsupportedError(err) {
    return !!(err && err.name === 'UnsupportedChartError' && isUnsupportedPreview(err.svgFragment));
  }

  function isEmptyLayoutChart(chart) {
    if (!isObj(chart) || (chart.chartType !== null && chart.chartType !== undefined)) return false;
    var mapping = isObj(chart.mapping) ? chart.mapping : {};
    var hasMapping = Object.keys(mapping).some(function (key) {
      return mapping[key] !== null && mapping[key] !== undefined && mapping[key] !== '';
    });
    if (hasMapping) return false;
    var inline = isObj(chart.data) && isObj(chart.data.inline) ? chart.data.inline : null;
    return !inline || !Array.isArray(inline.rows) || inline.rows.length === 0;
  }

  function emptyLayoutSVG(t, w, h) {
    var svg = placeholderSVG(w, h, ['空版式 · 未绑定图表', '不会自动填图'])
      .replace('data-render="placeholder"', 'data-render="empty-layout" data-real-data="false"');
    return '<g transform="translate(' + fmt(t.x) + ' ' + fmt(t.y) + ')">' + svg + '</g>';
  }

  function localFragment(chartSpec, w, h, dpi, elementStyle) {
    if (!global.FigData || typeof global.FigData.renderChartSVG !== 'function') {
      fail('需要 FigData.renderChartSVG，无法生成真实图表');
    }
    var style = isObj(elementStyle) ? elementStyle : {};
    try {
      var frag = String(global.FigData.renderChartSVG(chartSpec, {
        width_mm: w,
        height_mm: h,
        dpi: dpi,
        fontFamily: style.fontFamily,
        fontSizePt: style.fontSizePt
      }));
      if (!frag.trim()) throw new Error('FigData 返回空 SVG，未生成真实图表');
      return frag;
    } catch (e) {
      if (isUnsupportedError(e)) return e.svgFragment;
      var type = isObj(chartSpec) && chartSpec.chartType !== undefined
        ? String(chartSpec.chartType) : '(missing)';
      var error = e instanceof Error ? e : new Error(String(e));
      error.message = 'ChartRender：图表类型「' + type + '」渲染失败（实际原因：' +
        (e && e.message ? e.message : String(e)) + '）';
      throw error;
    }
  }

  // Put a rendered chart into the document mm space at the element's box.
  function placeFragment(svg, t, w, h, dpi) {
    var s = String(svg).trim();
    if (/^<svg(\s|>)/i.test(s)) {
      // Nested full <svg>: force position and size in millimetres.
      s = s
        .replace(/\sx\s*=\s*"[^"]*"/i, '')
        .replace(/\sy\s*=\s*"[^"]*"/i, '')
        .replace(/\swidth\s*=\s*"[^"]*"/i, '')
        .replace(/\sheight\s*=\s*"[^"]*"/i, '')
        .replace(/<svg/i, '<svg x="' + fmt(t.x) + '" y="' + fmt(t.y) +
          '" width="' + fmt(w) + 'mm" height="' + fmt(h) + 'mm"');
      return s;
    }
    // px-space fragment: translate to the element box and scale px -> mm.
    // The scale factor gets extra precision: a 3-decimal rounding would
    // introduce a ~0.4% size error.
    var k = MM_PER_INCH / dpi;
    var ks = String(Math.round(k * 1e6) / 1e6);
    return '<g transform="translate(' + fmt(t.x) + ' ' + fmt(t.y) + ') scale(' +
      ks + ')">' + s + '</g>';
  }

  // ------------------------------------------------------------------
  // geometry
  // ------------------------------------------------------------------

  // Mirror of FigRender.resolveBox: when style.panelRelative is true and the
  // parent is a panel, x/y/w/h are 0-1 fractions of the parent's inner
  // padding box. One level, exactly like the frozen kernel.
  function resolveBoxMm(doc, element) {
    var t = element.transform;
    var out = {
      x: Number(t.x) || 0,
      y: Number(t.y) || 0,
      w: Number(t.w) || 0,
      h: Number(t.h) || 0
    };
    var style = isObj(element.style) ? element.style : {};
    if (style.panelRelative === true && element.parent_id && isObj(doc) &&
        Array.isArray(doc.elements)) {
      var parent = null;
      for (var i = 0; i < doc.elements.length; i++) {
        var e = doc.elements[i];
        if (e && e.id === element.parent_id) { parent = e; break; }
      }
      if (parent && parent.type === 'panel' && isObj(parent.transform)) {
        var lay = isObj(parent.panelLayout) ? parent.panelLayout : {};
        var pad = lay.padding_mm === undefined ? 0 : Number(lay.padding_mm);
        if (!isFinite(pad) || pad < 0) pad = 0;
        var ix = Number(parent.transform.x) + pad;
        var iy = Number(parent.transform.y) + pad;
        var iw = Math.max(0, Number(parent.transform.w) - 2 * pad);
        var ih = Math.max(0, Number(parent.transform.h) - 2 * pad);
        out.x = ix + out.x * iw;
        out.y = iy + out.y * ih;
        out.w = out.w * iw;
        out.h = out.h * ih;
      }
    }
    return out;
  }

  // ------------------------------------------------------------------
  // backend adapter
  // ------------------------------------------------------------------

  function backend() {
    var b = global.Backend;
    if (b && b.available === true && typeof b.renderChart === 'function') return b;
    return null;
  }

  // Journal preset of the current document, via App.canvas(). App.canvas()
  // throws before a doc exists, so guard every access.
  function journalId() {
    try {
      if (global.App && typeof global.App.canvas === 'function') {
        var c = global.App.canvas();
        if (isObj(c) && c.journal_preset_id !== undefined) {
          return c.journal_preset_id;
        }
      }
    } catch (e) { /* no app state yet */ }
    return null;
  }

  // Cache key from what every call site can see (chart spec + render size +
  // journal/palette via App.canvas): calls originating from FigRender (no
  // doc object available) and from elementSVG dedupe onto the same entry.
  // 大数据下 spec 含全部 inline.rows，stableJson 每次调用代价高；改用
  // FigData.chartSignature（去 rows 的 JSON + 行指纹，按对象/数组缓存）。
  function specSig(spec) {
    if (global.FigData && typeof global.FigData.chartSignature === 'function') {
      var s = global.FigData.chartSignature(spec);
      if (s !== null && s !== undefined) return s;
    }
    return stableJson(isObj(spec) ? spec : {});
  }

  function specKey(spec, w, h, dpi) {
    var s = isObj(spec) ? spec : {};
    return specSig(s) + '|' + w + '|' + h + '|' + dpi + '|' + journalId() + '|' +
      (s.paletteId === undefined ? '' : s.paletteId);
  }

  // Repaint trigger. A direct Editor.render() call only — App events are
  // restricted to the fixed contract names, which include no chart event.
  function notifyRefresh() {
    try {
      if (global.Editor && typeof global.Editor.render === 'function') {
        global.Editor.render();
      }
    } catch (e) { /* editor not ready or refresh loop guarded by cache */ }
  }

  function requestBackend(spec, key, w, h, dpi, elementId) {
    var b = backend();
    if (!b || backendCache[key]) return;
    var entry = {
      state: 'pending',
      elementId: elementId === undefined ? null : elementId
    };
    backendCache[key] = entry;
    Promise.resolve().then(function () {
      return b.renderChart(spec, {
        width_mm: w,
        height_mm: h,
        dpi: dpi,
        journal_id: journalId(),
        palette_id: isObj(spec) && spec.paletteId !== undefined ? spec.paletteId : null
      });
    }).then(function (res) {
      var svg = res && res.svg ? String(res.svg) : '';
      if (!svg.trim()) throw new Error('后端返回了空的 SVG');
      entry.state = 'ok';
      entry.svg = svg;
      entry.warnings = res && res.warnings ? res.warnings : [];
      notifyRefresh();
    }).catch(function (err) {
      // Negative cache: do not retry the same spec on every repaint.
      entry.state = 'failed';
      entry.error = err && err.message ? String(err.message) : String(err);
      notifyRefresh();
    });
  }

  // ------------------------------------------------------------------
  // public entry points
  // ------------------------------------------------------------------

  function resolveInput(doc, element, opts) {
    if (!isObj(doc)) fail('doc 必须是 FigureDocument 对象');
    if (!isObj(element)) fail('element 必须是元素对象');
    if (element.type !== 'chart') {
      fail('elementSVG 仅支持 type=chart 元素，收到：' + esc(element.type));
    }
    if (!isObj(element.transform)) fail('元素缺少 transform：' + esc(element.id));
    var dpi = opts && typeof opts.dpi === 'number' && isFinite(opts.dpi) && opts.dpi > 0
      ? opts.dpi
      : (isObj(doc.canvas) && typeof doc.canvas.dpi === 'number' &&
         isFinite(doc.canvas.dpi) && doc.canvas.dpi > 0 ? doc.canvas.dpi : 300);
    var box = resolveBoxMm(doc, element);
    return {
      t: box,
      w: Math.max(0, box.w),
      h: Math.max(0, box.h),
      dpi: dpi
    };
  }

  // ChartRender.elementSVG(doc, element, {dpi, useBackend}) -> string
  // Synchronous SVG fragment for one chart element, positioned in the
  // document's mm space. See file header for the backend/preview strategy.
  function elementSVG(doc, element, opts) {
    var g = resolveInput(doc, element, opts);
    if (element.visible === false) return '';
    if (!(g.w > 0) || !(g.h > 0)) fail('图表 width_mm/height_mm 必须是正数');
    if (isEmptyLayoutChart(element.chart)) return emptyLayoutSVG(g.t, g.w, g.h);

    var key = specKey(element.chart, g.w, g.h, g.dpi);
    var useBackend = !isMS(element.chart) && !(opts && opts.useBackend === false);

    // 1. A resolved backend SVG wins whenever we have one.
    if (useBackend && backendCache[key] && backendCache[key].state === 'ok') {
      try {
        return placeFragment(backendCache[key].svg, g.t, g.w, g.h, g.dpi);
      } catch (e) {
        delete backendCache[key]; // malformed backend output, re-render locally
      }
    }

    // 2. Kick off (or skip if already pending/failed) the async backend call.
    if (useBackend) requestBackend(element.chart, key, g.w, g.h, g.dpi, element.id);

    // 3. Real local SVG or explicitly marked unsupported-preview. Other errors throw.
    return placeFragment(localFragment(element.chart, g.w, g.h, g.dpi, element.style),
      g.t, g.w, g.h, g.dpi);
  }

  // ChartRender.elementSVGAsync(doc, element, {dpi}) -> Promise<{svg, source, warnings}>
  // Awaitable variant for callers that can wait (e.g. previews). Supported
  // local charts may still be used when a backend fails; local data/mapping
  // errors reject. Unsupported previews are never labelled source=local.
  function elementSVGAsync(doc, element, opts) {
    var g = resolveInput(doc, element, opts);
    if (isEmptyLayoutChart(element.chart)) {
      return Promise.resolve({ svg: emptyLayoutSVG(g.t, g.w, g.h),
        source: 'empty-layout', warnings: ['仅空版式，未绑定图表，不会自动填图'], preview: true });
    }
    function localPack() {
      var frag = localFragment(element.chart, g.w, g.h, g.dpi, element.style);
      if (isUnsupportedPreview(frag)) {
        return { svg: placeFragment(frag, g.t, g.w, g.h, g.dpi),
          source: 'unsupported-preview', preview: true,
          warnings: ['暂不支持真实生成：仅示意，禁止应用与成功导出'] };
      }
      return { svg: placeFragment(frag, g.t, g.w, g.h, g.dpi), source: 'local', warnings: [] };
    }
    var b = !isMS(element.chart) && !(opts && opts.useBackend === false) ? backend() : null;
    if (!b) return Promise.resolve().then(localPack);
    var key = specKey(element.chart, g.w, g.h, g.dpi);
    var spec = element.chart || {};
    return Promise.resolve().then(function () {
      return b.renderChart(spec, {
        width_mm: g.w,
        height_mm: g.h,
        dpi: g.dpi,
        journal_id: journalId(),
        palette_id: isObj(spec) && spec.paletteId !== undefined ? spec.paletteId : null
      });
    }).then(function (res) {
      var svg = res && res.svg ? String(res.svg) : '';
      if (!svg.trim()) throw new Error('后端返回了空的 SVG');
      backendCache[key] = { state: 'ok', svg: svg, warnings: res.warnings || [] };
      return { svg: placeFragment(svg, g.t, g.w, g.h, g.dpi), source: 'backend',
               warnings: res.warnings || [] };
    }).catch(function (err) {
      var pack = localPack();
      pack.warnings = (pack.warnings || []).concat([
        '后端渲染失败：' + (err && err.message ? err.message : String(err))]);
      return pack;
    });
  }

  // ChartRender.clearCache(elementId?) — drop backend cache so the next
  // render retries the backend (e.g. after the backend becomes available).
  // Entries created by the wrapped FigData.renderChartSVG carry no element
  // id; clearCache() without an argument drops the whole cache.
  function clearCache(elementId) {
    if (elementId === undefined || elementId === null) {
      backendCache = {};
      return;
    }
    var keys = Object.keys(backendCache);
    for (var i = 0; i < keys.length; i++) {
      if (backendCache[keys[i]].elementId === elementId) {
        delete backendCache[keys[i]];
      }
    }
  }

  // ------------------------------------------------------------------
  // self-install
  // ------------------------------------------------------------------

  // MS rendering is opt-in by declared technique; every existing chart keeps
  // the exact original renderer. No change to raw inline rows or kernel schema.
  function isMS(spec) {
    var technique = spec && spec.characterization && spec.characterization.technique;
    return technique === 'MS stick' || technique === 'GC-MS TIC overlay' || technique === 'GC-MS class composition';
  }

  function renderComposition(original, spec, opts) {
    var dpi = opts.dpi || 300, u = dpi / 72;
    var W = opts.width_mm * dpi / 25.4, H = opts.height_mm * dpi / 25.4;
    var meta = spec.data && spec.data.source_info && spec.data.source_info.ms_figure || {};
    var note = meta.caption || '峰面积百分比不等于质量分数或浓度；未应用响应因子';
    var prepared = JSON.parse(JSON.stringify(spec)), table = prepared.data.inline;
    var xi = table.columns.indexOf(prepared.mapping.x), yi = table.columns.indexOf(prepared.mapping.y);
    var gi = table.columns.indexOf(prepared.mapping.group), categories = [], conditions = [], rowsByCondition = Object.create(null);
    var sourceRows = Object.create(null);
    table.rows.forEach(function (row) {
      var condition = String(row[xi]), category = String(row[gi]), value = Number(row[yi]);
      if (categories.indexOf(category) < 0) categories.push(category);
      if (conditions.indexOf(condition) < 0) {
        conditions.push(condition);
        rowsByCondition[condition] = {x:row[xi], values:Object.create(null)};
        sourceRows[condition] = Object.create(null);
      }
      rowsByCondition[condition].values[category] = (rowsByCondition[condition].values[category] || 0) + value;
      if (!sourceRows[condition][category]) sourceRows[condition][category] = row.slice();
    });
    var sourceSummary = spec.data.source_info && spec.data.source_info.ms_summary &&
      spec.data.source_info.ms_summary.source_summary || {};
    var sourceParams = sourceSummary.parameters || {};
    var unassigned = meta.unassigned_label || sourceParams.unassigned_label || '未归类';
    var threshold = meta.merge_below_pct;
    var alreadyMerged = Array.isArray(meta.merged_categories) && meta.merged_categories.length > 0;
    var merged = [];
    if (!alreadyMerged && typeof threshold === 'number') {
      merged = categories.filter(function (category) {
        return category !== unassigned && !/^其他（各条件均 </.test(category) &&
          conditions.every(function (condition) { return (rowsByCondition[condition].values[category] || 0) < threshold; });
      });
    }
    var mergedLabel = merged.length ? '其他（各条件均 <' + Number(threshold).toString() + '%）' : null;
    if (mergedLabel) {
      conditions.forEach(function (condition) {
        var values = rowsByCondition[condition].values;
        values[mergedLabel] = merged.reduce(function (sum, category) { return sum + (values[category] || 0); }, 0);
        merged.forEach(function (category) { delete values[category]; });
      });
      categories = categories.filter(function (category) { return merged.indexOf(category) < 0; });
      categories.push(mergedLabel);
    }
    var categoryOrder = categories.slice().sort(function (a, b) {
      var aSpecial = a === unassigned ? 2 : /^其他（各条件均 </.test(a) ? 3 : 0;
      var bSpecial = b === unassigned ? 2 : /^其他（各条件均 </.test(b) ? 3 : 0;
      if (aSpecial !== bSpecial) return aSpecial - bSpecial;
      var aMean = conditions.reduce(function (sum, condition) { return sum + (rowsByCondition[condition].values[a] || 0); }, 0);
      var bMean = conditions.reduce(function (sum, condition) { return sum + (rowsByCondition[condition].values[b] || 0); }, 0);
      return bMean - aMean || categories.indexOf(a) - categories.indexOf(b);
    });
    table.rows = conditions.flatMap(function (condition) {
      return categoryOrder.map(function (category) {
        var source = sourceRows[condition][category] || sourceRows[condition][Object.keys(sourceRows[condition])[0]];
        var row = source ? source.slice() : new Array(table.columns.length);
        row[xi] = rowsByCondition[condition].x;
        row[yi] = rowsByCondition[condition].values[category] || 0;
        row[gi] = category;
        return row;
      });
    });
    var palette = global.FigPalette && global.FigPalette.get(prepared.paletteId || 'npg');
    var colors = palette && palette.colors && palette.colors.length >= 12 ? palette.colors : [
      '#4477AA','#EE6677','#228833','#CCBB44','#66CCEE','#AA3377',
      '#332288','#88CCEE','#44AA99','#117733','#999933','#DDCC77'
    ];
    var hatches = ['/', '\\', 'x', '.', '-', '|'];
    var paletteLength = palette && palette.colors ? palette.colors.length : 0;
    prepared.presentation = prepared.presentation || {};
    prepared.presentation.series = prepared.presentation.series || {};
    categoryOrder.forEach(function (category, i) {
      var key = 'group|' + prepared.mapping.group + '|s:' + category;
      var existing = prepared.presentation.series[key] || {};
      if (category === unassigned || /^其他（各条件均 </.test(category)) {
        prepared.presentation.series[key] = Object.assign({}, existing, {
          stroke: category === unassigned ? '#777777' : '#B8B8B8'
        });
      } else if (i >= paletteLength || categoryOrder.length > paletteLength) {
        var generated = {stroke:colors[i % colors.length]};
        if (i >= colors.length) generated.hatch = hatches[Math.floor(i / colors.length - 1) % hatches.length];
        prepared.presentation.series[key] = Object.assign(generated, existing);
      }
    });
    var fragment = original(prepared, Object.assign({}, opts, {height_mm: opts.height_mm - 9}));
    return '<g data-render="ms-composition">' + fragment + '<text x="' + fmt(W / 2) + '" y="' + fmt(H - 3 * u) +
      '" text-anchor="middle" font-family="Arial, Microsoft YaHei, sans-serif" font-size="' + fmt(7 * u) + '">' + esc(note) + '</text></g>';
  }

  function renderMS(spec, opts) {
    opts = opts || {};
    var table = spec.data && spec.data.inline, map = spec.mapping || {}, ch = spec.characterization;
    if (!table || !Array.isArray(table.columns) || !Array.isArray(table.rows) || !table.rows.length) fail('MS 图表需要非空 inline 数据');
    var xi = table.columns.indexOf(map.x), yi = table.columns.indexOf(map.y), gi = table.columns.indexOf(map.group);
    if (xi < 0 || yi < 0) fail('MS 图表 x/y 映射列不存在');
    var meta = spec.data.source_info && spec.data.source_info.ms_figure || {};
    var stick = ch.technique === 'MS stick', groups = [], max = 0;
    table.rows.forEach(function (row) {
      var x = row[xi], y = row[yi], label = gi < 0 ? map.y : String(row[gi]);
      if (typeof x !== 'number' || !isFinite(x) || typeof y !== 'number' || !isFinite(y)) fail('MS x/y 必须是有限数值');
      if (x < 0 || (!stick && y < 0)) fail('MS 质量/时间或 TIC 强度不能为负');
      var group = groups.find(function (g) { return g.label === label; });
      if (!group) { group = { label: label, points: [] }; groups.push(group); }
      group.points.push([x, y]); max = Math.max(max, Math.abs(y));
    });
    var dpi = opts.dpi || 300, u = dpi / 72, W = opts.width_mm * dpi / 25.4, H = opts.height_mm * dpi / 25.4;
    if (!(W > 0 && H > 0)) fail('MS 图表需要正数物理尺寸');
    var fs = (opts.fontSizePt || 8) * u, font = opts.fontFamily || 'Arial, Microsoft YaHei, sans-serif';
    var colors = ['#3C5488', '#E64B35', '#00A087', '#4DBBD5', '#7E6148', '#8491B4'];
    if (global.FigPalette && spec.paletteId) {
      var palette = global.FigPalette.get(spec.paletteId);
      if (palette && palette.colors && palette.colors.length) colors = palette.colors;
    }
    var longest = Math.max.apply(null, groups.map(function (g) { return g.label.length; }));
    var right = stick ? 12 * u : Math.min(W * 0.35, Math.max(45 * u, longest * fs * 0.57 + 10 * u));
    var left = 48 * u, top = 12 * u, bottom = H - 35 * u, pw = W - left - right, ph = bottom - top;
    if (pw < 40 * u || ph < 40 * u) fail('MS 图表过小，请增大画布');
    var axes = spec.axes || {}, fraction = ch.offset_each_series == null ? 0.35 : ch.offset_each_series;
    if (!isFinite(fraction) || fraction < 0) fail('TIC 偏移比例必须为非负有限数值');
    var all = [], ymin = 0, ymax = 0;
    groups.forEach(function (g, index) {
      g.points.sort(function (a, b) { return a[0] - b[0]; });
      var positive = Math.max.apply(null, g.points.map(function (p) { return Math.max(0, p[1]); }));
      var negative = Math.max.apply(null, g.points.map(function (p) { return Math.max(0, -p[1]); }));
      g.points = g.points.map(function (p) {
        var y = stick ? (p[1] >= 0 ? (positive ? p[1] / positive * 100 : 0) : p[1] / negative * 100) : p[1] + index * fraction * max;
        var point = [p[0], y]; all.push(point); ymin = Math.min(ymin, y); ymax = Math.max(ymax, y); return point;
      });
    });
    var xs = all.map(function (p) { return p[0]; }), xmin = Math.min.apply(null, xs), xmax = Math.max.apply(null, xs);
    var dx = xmax - xmin || 1;
    xmin = axes.xMin == null ? Math.max(0, xmin - dx * 0.025) : axes.xMin;
    xmax = axes.xMax == null ? xmax + dx * 0.025 : axes.xMax;
    ymin = axes.yMin == null ? (ymin < 0 ? ymin * 1.4 : 0) : axes.yMin;
    ymax = axes.yMax == null ? (ymax || 1) * (stick ? 1.4 : 1.08) : axes.yMax;
    if (stick && all.some(function (p) { return p[1] < 0; }) && ymin === 0) ymin = -140;
    if (!(xmax > xmin && ymax > ymin) || (stick && (ymin > 0 || ymax < 0))) fail('MS 坐标范围无效；杆谱必须包含零');
    function sx(x) { return left + (x - xmin) / (xmax - xmin) * pw; }
    function sy(y) { return bottom - (y - ymin) / (ymax - ymin) * ph; }
    var out = [], labels = [];
    function text(x, y, value, anchor, color, extra) {
      out.push('<text x="' + fmt(x) + '" y="' + fmt(y) + '" font-size="' + fmt(fs) + '" text-anchor="' + (anchor || 'middle') + '" fill="' + (color || '#222222') + '"' + (extra || '') + '>' + esc(value) + '</text>');
    }
    function line(x1, y1, x2, y2, color, extra) {
      out.push('<line x1="' + fmt(x1) + '" y1="' + fmt(y1) + '" x2="' + fmt(x2) + '" y2="' + fmt(y2) + '" stroke="' + color + '" stroke-width="' + fmt(0.65 * u) + '"' + (extra || '') + '/>');
    }
    line(left, top, left, bottom, '#222222'); line(left, bottom, left + pw, bottom, '#222222');
    if (stick) line(left, sy(0), left + pw, sy(0), '#888888');
    var targetStep = (xmax - xmin) / 5, magnitude = Math.pow(10, Math.floor(Math.log10(targetStep)));
    var ratio = targetStep / magnitude, step = (ratio < 1.5 ? 1 : ratio < 3.5 ? 2 : ratio < 7.5 ? 5 : 10) * magnitude;
    for (var xv = Math.ceil(xmin / step) * step; xv <= xmax + step * 1e-8; xv += step) {
      line(sx(xv), bottom, sx(xv), bottom + 3 * u, '#222222');
      text(sx(xv), bottom + fs * 1.6, +xv.toPrecision(8));
    }
    if (stick) [0, 50, 100, -50, -100].forEach(function (value) {
      if (value < ymin || value > ymax) return;
      line(left - 3 * u, sy(value), left, sy(value), '#222222'); text(left - 5 * u, sy(value) + fs * 0.32, Math.abs(value), 'end');
    });
    var clipId = 'ms-' + Math.abs(hashCode(stableJson(spec)));
    out.push('<defs><clipPath id="' + clipId + '"><rect x="' + fmt(left) + '" y="' + fmt(top) + '" width="' + fmt(pw) + '" height="' + fmt(ph) + '"/></clipPath></defs><g clip-path="url(#' + clipId + ')">');
    groups.forEach(function (g, index) {
      var color = colors[index % colors.length];
      if (stick) g.points.forEach(function (p) {
        line(sx(p[0]), sy(0), sx(p[0]), sy(p[1]), color, ' data-ms-stick="true" data-mz="' + fmt(p[0]) + '" data-abundance="' + fmt(p[1]) + '"');
      });
      else out.push('<polyline points="' + g.points.map(function (p) { return fmt(sx(p[0])) + ',' + fmt(sy(p[1])); }).join(' ') + '" fill="none" stroke="' + color + '" stroke-width="' + fmt(0.7 * u) + '" data-ms-offset="' + fmt(index * fraction * max) + '"/>');
    });
    out.push('</g>');
    if (!stick) groups.forEach(function (g, index) {
      var p = g.points[g.points.length - 1];
      text(left + pw + 5 * u, sy(p[1]) + fs * 0.3, g.label, 'start', colors[index % colors.length], ' data-ms-trace-label="true"');
    });
    var n = meta.top_n === undefined ? 6 : meta.top_n; // 经验默认值：最强 6 个 m/z 标签。
    if (!Number.isInteger(n) || n < 0 || n > 20) fail('top_n 必须是 0–20 的整数（经验显示上限）');
    var candidates = stick ? all.filter(function (p) { return p[1] !== 0 && p[0] >= xmin && p[0] <= xmax && p[1] >= ymin && p[1] <= ymax; })
      .sort(function (a, b) { return Math.abs(b[1]) - Math.abs(a[1]) || a[0] - b[0]; }).slice(0, n)
      .map(function (p) { return {x:p[0], y:p[1], label:String(+p[0].toFixed(2))}; })
      : (ch.peak_annotations || []).map(function (pa) {
        var nearest = all.reduce(function (a, b) { return Math.abs(b[0] - pa.x) < Math.abs(a[0] - pa.x) ? b : a; });
        return {x:pa.x, y:nearest[1], label:pa.label || String(pa.x)};
      });
    candidates.forEach(function (p) {
      var width = p.label.length * fs * 0.6 + fs * 0.6, sign = p.y < 0 ? 1 : -1;
      var x = Math.max(left + width / 2, Math.min(left + pw - width / 2, sx(p.x)));
      var near = all.filter(function (q) { return Math.abs(sx(q[0]) - x) < width / 2 && (q[1] < 0) === (p.y < 0); });
      var y = (sign < 0 ? Math.min.apply(null, near.map(function (q) { return sy(q[1]); })) : Math.max.apply(null, near.map(function (q) { return sy(q[1]); }))) + sign * fs * 0.7;
      if (!isFinite(y)) y = sy(p.y) + sign * fs;
      while (labels.some(function (box) { return Math.abs(box.x - x) < (box.w + width) / 2 && Math.abs(box.y - y) < fs * 1.45; })) y += sign * fs * 1.5;
      if (y - fs < 0 || y + fs * 0.4 > bottom) fail('MS 峰标签空间不足，请增大图高或减少 top_n');
      labels.push({x:x, y:y, w:width});
      if (!stick) line(sx(p.x), sy(p.y), x, y + (sign < 0 ? fs * 0.3 : -fs), '#777777');
      text(x, y, p.label, 'middle', null, ' data-ms-peak-label="true" data-label-width="' + fmt(width) + '"');
    });
    text(left + pw / 2, H - fs * 0.3, ch.x_label || axes.xLabel || 'm/z');
    var ylabel = stick ? (ch.y_label || 'Relative abundance (%)') : 'Intensity (a.u.; offset = ' + fraction + ' × max)';
    out.push('<text transform="translate(' + fmt(13 * u) + ' ' + fmt(top + ph / 2) + ') rotate(-90)" text-anchor="middle" font-size="' + fmt(fs) + '">' + esc(ylabel) + '</text>');
    return '<g data-render="ms-publication" font-family="' + esc(font) + '" data-ms-zero-y="' + fmt(sy(0)) + '">' + out.join('') + '</g>';
  }

  function hashCode(value) {
    var hash = 0;
    for (var i = 0; i < value.length; i++) hash = (hash * 31 + value.charCodeAt(i)) | 0;
    return hash;
  }

  // ChartRender.install() -> boolean
  // Wraps FigData.renderChartSVG in place. With a Backend adapter: a cached
  // backend SVG wins; otherwise one async Backend.renderChart request is
  // kicked off (guarded by the in-memory cache) and the original local
  // render is returned for this call; on backend failure the original
  // implementation is used. Without a backend the wrapper is a pass-through.
  // Returns true when the wrapper was installed by this call.
  function install() {
    var fd = global.FigData;
    if (!fd || typeof fd.renderChartSVG !== 'function') return false;
    var original = fd.renderChartSVG;
    if (original.__chartRenderWrapped) return false; // already installed
    // 本地片段缓存同时保存图例数据，命中时回放 legendCapture。
    // 拖动预览每帧重渲染整图时，未变图表直接命中缓存（签名按内容计算，
    // 克隆文档同样命中）。上限 24 项 FIFO。
    var localFragCache = {};
    var localFragKeys = [];
    var LOCAL_FRAG_MAX = 24;
    function localFragKey(chartSpec, opts) {
      var o = isObj(opts) ? opts : {};
      return specSig(chartSpec) + '|' +
        (global.FigData && typeof global.FigData.COMPACT_MARKS_THRESHOLD === 'number'
          ? global.FigData.COMPACT_MARKS_THRESHOLD : '') + '|' +
        (o.width_mm === undefined ? '' : o.width_mm) + '|' +
        (o.height_mm === undefined ? '' : o.height_mm) + '|' +
        (o.dpi === undefined ? '' : o.dpi) + '|' +
        (o.fontSizePt === undefined ? '' : o.fontSizePt) + '|' +
        (o.fontFamily === undefined ? '' : o.fontFamily) + '|' +
        (o.compactMarks === true ? '1' : '');
    }
    function callOriginal(chartSpec, opts) {
      var key = localFragKey(chartSpec, opts);
      var entry = localFragCache[key];
      if (entry === undefined) {
        var capture = {};
        var svg = original(chartSpec, Object.assign({}, opts, { legendCapture: capture }));
        entry = { svg: svg, legendItems: capture.items || [] };
        if (localFragKeys.length >= LOCAL_FRAG_MAX) {
          delete localFragCache[localFragKeys.shift()];
        }
        localFragKeys.push(key);
        localFragCache[key] = entry;
      }
      if (opts && isObj(opts.legendCapture)) opts.legendCapture.items = entry.legendItems;
      return entry.svg;
    }
    var wrapped = function (chartSpec, opts) {
      if (chartSpec && chartSpec.characterization && chartSpec.characterization.technique === 'GC-MS class composition') return renderComposition(original, chartSpec, opts || {});
      if (isMS(chartSpec)) return renderMS(chartSpec, opts);
      if (!backend()) return callOriginal(chartSpec, opts);
      var w = opts && isFinite(Number(opts.width_mm)) ? Number(opts.width_mm) : 0;
      var h = opts && isFinite(Number(opts.height_mm)) ? Number(opts.height_mm) : 0;
      var dpi = opts && isFinite(Number(opts.dpi)) && Number(opts.dpi) > 0
        ? Number(opts.dpi) : 300;
      var key = specKey(chartSpec, w, h, dpi);
      var hit = backendCache[key];
      if (hit && hit.state === 'ok') {
        if (opts && isObj(opts.legendCapture)) callOriginal(chartSpec, opts);
        // Backend SVG is a full <svg>; FigRender.renderChart and
        // placeFragment embed it as a nested <svg> in mm space.
        return String(hit.svg);
      }
      if (!hit) requestBackend(chartSpec, key, w, h, dpi, null);
      // This call keeps the synchronous local answer; the backend SVG takes
      // over from the next repaint (notifyRefresh -> Editor.render()).
      return callOriginal(chartSpec, opts);
    };
    wrapped.__chartRenderWrapped = true;
    fd.renderChartSVG = wrapped;
    return true;
  }

  global.ChartRender = {
    elementSVG: elementSVG,
    elementSVGAsync: elementSVGAsync,
    resolveBoxMm: resolveBoxMm,
    placeholderSVG: placeholderSVG,
    clearCache: clearCache,
    install: install
  };

  // Self-install so the wrapper is active as soon as the kernel is loaded.
  // Call ChartRender.install() again manually if FigData arrives later.
  install();
})(typeof globalThis !== 'undefined' ? globalThis : this);
