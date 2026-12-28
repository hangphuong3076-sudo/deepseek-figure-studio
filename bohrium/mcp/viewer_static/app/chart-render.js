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

  function prepareMSComposition(spec) {
    var meta = spec.data && spec.data.source_info && spec.data.source_info.ms_figure || {};
    var table = spec.data.inline;
    var xi = table.columns.indexOf(spec.mapping.x), yi = table.columns.indexOf(spec.mapping.y);
    var gi = table.columns.indexOf(spec.mapping.group), categories = [], conditions = [], rowsByCondition = Object.create(null);
    table.rows.forEach(function (row) {
      var condition = String(row[xi]), category = String(row[gi]), value = Number(row[yi]);
      if (categories.indexOf(category) < 0) categories.push(category);
      if (conditions.indexOf(condition) < 0) {
        conditions.push(condition);
        rowsByCondition[condition] = {x:row[xi], values:Object.create(null)};
      }
      rowsByCondition[condition].values[category] = (rowsByCondition[condition].values[category] || 0) + value;
      if (!isFinite(value) || value < 0) fail('MS 组成值必须是非负有限数值');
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
    var bars = meta.bars || sourceSummary.bars || [];
    return {categories:categoryOrder, conditions:conditions, values:rowsByCondition, unassigned:unassigned, bars:bars};
  }

  /* MS-only layout: physical point sizes, conservative CJK/Latin text bounds,
     and explicit failure when the requested content cannot fit at print size. */
  function msWidth(value, fs) {
    return Array.from(String(value)).reduce(function (n, c) {
      return n + (c.charCodeAt(0) >= 0x2E80 ? 1.05 : /[MW@%]/.test(c) ? 0.95 : /[ .,;:!|il']/.test(c) ? 0.35 : 0.65);
    }, 0) * fs;
  }

  function msWrap(value, width, fs) {
    var lines = [], line = '';
    String(value).split(/\n/).forEach(function (paragraph) {
      paragraph.split(/(\s+|(?=[\u2E80-\uFFFF]))/).filter(Boolean).forEach(function (word) {
        if (line && msWidth(word, fs) <= width && msWidth(line + word, fs) > width) { lines.push(line.trim()); line = ''; }
        Array.from(word).forEach(function (c) {
          if (line && msWidth(line + c, fs) > width) { lines.push(line.trim()); line = ''; }
          line += c;
        });
      });
      if (line.trim()) lines.push(line.trim());
      line = '';
    });
    return lines;
  }

  function msContext(spec, opts) {
    var meta = spec.data && spec.data.source_info && spec.data.source_info.ms_figure || {};
    var preset = global.FigPresets && global.FigPresets.journal(spec.journalId || 'nature-single') || {};
    var dpi = opts.dpi || 300, u = dpi / 72;
    var c = {meta:meta, zh:meta.language === 'zh', u:u, W:opts.width_mm * dpi / 25.4, H:opts.height_mm * dpi / 25.4,
      fs:(opts.fontSizePt || preset.base_font_pt || 7) * u,
      font:opts.fontFamily || preset.font_family || 'Arial', lw:(preset.line_width_pt || 0.75) * u, out:[], warnings:[]};
    if (!(c.W > 0 && c.H > 0)) fail('MS 图表需要正数物理尺寸');
    if (meta.language && ['en','zh'].indexOf(meta.language) < 0) fail('language 必须是 en 或 zh');
    var palette = global.FigPalette && global.FigPalette.get(spec.paletteId || 'okabe-ito');
    c.colors = palette && palette.colors || ['#0072B2','#E69F00','#009E73','#D55E00','#CC79A7','#56B4E9','#F0E442','#666666'];
    c.text = function (x, y, value, anchor, extra, color, rotated) {
      var w = msWidth(value, c.fs), x0 = anchor === 'start' ? x : anchor === 'end' ? x - w : x - w / 2;
      var box = rotated ? [x-c.fs*.68,y-c.fs*.32-w/2,c.fs*1.25,w] : [x0,y-c.fs,w,c.fs*1.25];
      c.out.push('<text x="' + fmt(x) + '" y="' + fmt(y) + '" text-anchor="' + (anchor || 'middle') +
        '" font-size="' + fmt(c.fs) + '" fill="' + (color || '#222222') + '" data-ms-text-box="' +
        box.map(fmt).join(',') + '"' + (rotated ? ' transform="rotate(-90 '+fmt(x)+' '+fmt(y-c.fs*.32)+')"' : '') +
        (extra || '') + '>' + esc(value) + '</text>');
    };
    c.line = function (x1, y1, x2, y2, color, extra) {
      c.out.push('<line x1="' + fmt(x1) + '" y1="' + fmt(y1) + '" x2="' + fmt(x2) + '" y2="' + fmt(y2) +
        '" stroke="' + (color || '#222222') + '" stroke-width="' + fmt(c.lw) + '"' + (extra || '') + '/>');
    };
    c.label = function (value) {
      value = String(value);
      if (c.zh || !/[\u2E80-\uFFFF]/.test(value)) return value;
      if (meta.label_map && meta.label_map[value]) return meta.label_map[value];
      if (value === (meta.unassigned_label || '未归类')) return 'Unassigned';
      var merged = /^其他（各条件均 <([\d.]+)%）$/.exec(value);
      if (merged) return 'Other (each <' + merged[1] + '%)';
      var warning = 'Missing label_map: ' + value;
      if (c.warnings.indexOf(warning) < 0) c.warnings.push(warning);
      return value;
    };
    c.finish = function (kind, extra) {
      return '<g data-render="' + kind + '" font-family="' + esc(c.font + ', Microsoft YaHei, sans-serif') +
        '" data-ms-warnings="' + esc(JSON.stringify(c.warnings)) + '"' + (extra || '') + '>' +
        (c.warnings.length ? '<desc>' + esc(c.warnings.join('; ')) + '</desc>' : '') + c.out.join('') + '</g>';
    };
    return c;
  }

  function msNotes(c, spec, defaults) {
    var m = c.meta, info = spec.data.source_info || {}, notes = [];
    function add(value) { if (typeof value === 'string' && value && notes.indexOf(value) < 0) notes.push(value); }
    // Source notes and reporting labels are verbatim evidence, never machine translated.
    add(m.title || spec.characterization.title || spec.title || (spec.axes || {}).title);
    var summary = info.ms_summary && info.ms_summary.source_summary || {};
    var sourceNotes = m.figure_notes || [];
    if (!c.zh && (summary.reviewed_notes_en || summary.figure_notes_en) && JSON.stringify(sourceNotes) === JSON.stringify(summary.figure_notes)) sourceNotes = summary.reviewed_notes_en || summary.figure_notes_en;
    sourceNotes.concat(info.figure_notes || []).forEach(add);
    var rule = m.report_rule || info.report_rule;
    if (rule && !notes.some(function(n){return rule.rule_label && n.indexOf(rule.rule_label)>=0;})) add(rule.rule_label);
    (defaults || []).forEach(function(value) {
      var areaNote=/no response factors|响应因子/.test(value);
      if (!notes.some(function(n){return n.indexOf(value)>=0 || (areaNote && /no response factors|响应因子/.test(n));})) add(value);
    });
    if (m.normalization_note) add(m.normalization_note);
    if (m.library_name) add((c.zh ? '参考谱（候选）：' : 'Library reference (candidate): ') + m.library_name);
    if (m.library_score !== undefined) add((c.zh ? '谱库分数 = ' : 'Library score = ') + m.library_score);
    if (spec.characterization.technique === 'MS stick') {
      var wb = info.ms_workbench || {}, spectrum = wb.spectrum || {};
      var run = m.run_label || wb.run_label || wb.file_name || info.file_name || (info.source || {}).file_name;
      var rt = m.rt_min === undefined ? spectrum.rt_min : m.rt_min;
      if (run || rt !== undefined) add((c.zh ? '运行：' : 'Run: ') + (run || (c.zh ? '未提供' : 'not supplied')) + '; RT ' + (rt === undefined ? (c.zh ? '未提供' : 'not supplied') : rt + ' min'));
      if (m.background_window) add((c.zh ? '背景窗口：' : 'Background window: ') + m.background_window);
      else if (spectrum.background_indices) add((c.zh ? '背景扫描：' : 'Background scans: ') + spectrum.background_indices.join(', '));
      if (run || rt !== undefined || m.mirror) add((c.zh ? '向上：查询谱 ' : 'Up: query ') + (m.query_name || (c.zh ? '输入谱' : 'input spectrum')) + (m.mirror ? (c.zh ? '；向下：候选参考谱 ' : '; down: library candidate ') + (m.library_name || (c.zh ? '未提供' : 'not supplied')) : ''));
      if (m.mirror || m.library_record_id) add((c.zh ? '记录 ID：' : 'Record ID: ') + (m.library_record_id || (c.zh ? '未提供' : 'not supplied')) + '; ' + (c.zh ? '分数量表：' : 'score scale: ') + (m.score_scale || (c.zh ? '未提供' : 'not supplied')));
      if (m.background_subtracted || spectrum.background_indices) add(c.zh ? '扫描均值减侧翼背景；共洗脱组分未解卷积。' : 'Scan mean minus flanking background; coeluting components not deconvolved.');
    }
    return notes.flatMap(function (note) { return msWrap(note, c.W - 8*c.u, c.fs); });
  }

  function msCaption(c, lines) {
    lines.forEach(function (value, i) {
      c.text(4*c.u, c.H - (lines.length-1-i)*c.fs*1.5 - c.fs*0.35, value, 'start', ' data-ms-caption="true"');
    });
  }

  function msTicks(min, max) {
    var target = (max-min)/5, mag = Math.pow(10,Math.floor(Math.log10(target))), ratio = target/mag;
    var step = (ratio < 1.5 ? 1 : ratio < 3.5 ? 2 : ratio < 7.5 ? 5 : 10)*mag, values=[];
    for (var x = Math.ceil(min/step)*step; x <= max+step*1e-8; x+=step) values.push(+x.toPrecision(8));
    return values;
  }

  function renderComposition(original, spec, opts) {
    var c = msContext(spec, opts), m = c.meta, fs = c.fs, u = c.u, p = prepareMSComposition(spec);
    var horizontal = m.horizontal === true, categories = p.categories, conditions = p.conditions;
    function barLabel(key) { var bar=p.bars.find(function(b){return b.key===key;}); return bar ? bar.label : key; }
    var raw = (spec.characterization.y_label || '').indexOf('a.u.') >= 0;
    var notes = msNotes(c, spec, [m.caption || (c.zh ? (raw ? '峰面积不等于质量；未应用响应因子' : '峰面积百分比不等于质量分数或浓度；未应用响应因子') :
      (raw ? 'Peak area is not mass; no response factors applied.' : 'Peak area % is not mass % or concentration; no response factors applied.'))]);
    p.bars.filter(function(b){return b.run_labels.length>1 || /\(mean\)$/.test(b.label);}).forEach(function(b) {
      var line=b.label+'; n = '+b.n+'; '+(c.zh?'均值 ± 样本 SD：':'mean +/- sample SD: ')+categories.map(function(k){return c.label(k)+' '+Number(p.values[b.key].values[k]||0).toFixed(2)+' +/- '+(b.sd[k]===null?'NA':Number(b.sd[k]).toFixed(2));}).join('; ');
      notes=notes.concat(msWrap(line,c.W-8*u,fs));
    });
    var legendWidth = c.W - 12*u, legend = [], legendY = 0;
    categories.forEach(function (category, i) {
      var lines = msWrap(c.label(category), legendWidth - 18*u, fs);
      legend.push({category:category, lines:lines, y:legendY, i:i});
      legendY += lines.length*fs*1.45;
    });
    // At double-column width the legend sits beside the plot; at single-column
    // width it flows below it, keeping all category names at the preset size.
    var side = c.W/u > 360;
    if (side) {
      legendWidth = Math.min(c.W*0.36, Math.max.apply(null, categories.map(function (s) { return msWidth(c.label(s),fs)+22*u; })));
      legendY = 0;
      legend.forEach(function (e) { e.lines=msWrap(c.label(e.category),legendWidth-20*u,fs); e.y=legendY; legendY+=e.lines.length*fs*1.45; });
    }
    var left = horizontal ? Math.max(43*u,Math.max.apply(null,conditions.map(function(s){return msWidth(barLabel(s),fs); }))+25*u) : 43*u;
    var right = c.W - (side ? legendWidth+10*u : 8*u), top = 9*u;
    var bottom = c.H - notes.length*fs*1.5 - 40*u - (side ? 0 : legendY+8*u);
    if (right-left < 45*u || bottom-top < 45*u || (side && legendY > bottom-top)) fail('MS 组成图空间不足，请增大图高/图宽以容纳图例与图注');
    var total = Math.max.apply(null, conditions.map(function (s) { return categories.reduce(function (v,k){return v+(p.values[s].values[k]||0);},0); }));
    var limit = Math.max(raw ? 1 : 100, total)*1.02, pw=right-left, ph=bottom-top;
    // Neutral greys belong only to missing assignment and the presentation merge.
    var colors = c.colors.filter(function(color) {
      var rgb = color.replace('#','').match(/../g).map(function(v){return parseInt(v,16);});
      return Math.max.apply(null,rgb)-Math.min.apply(null,rgb)>24;
    });
    if (!colors.length) colors=['#0072B2','#E69F00','#009E73','#D55E00','#CC79A7','#56B4E9','#F0E442'];
    var fills = [], realIndex=0;
    categories.forEach(function (category,i) {
      var special=category===p.unassigned || /^其他（各条件均 </.test(category);
      var color = category === p.unassigned ? '#777777' : special ? '#B8B8B8' : colors[realIndex%colors.length];
      var fill = color;
      if (!special && realIndex >= colors.length) {
        var id='ms-hatch-'+Math.abs(hashCode(category+stableJson(spec)));
        c.out.push('<defs><pattern id="'+id+'" width="'+fmt(5*u)+'" height="'+fmt(5*u)+'" patternUnits="userSpaceOnUse"><rect width="100%" height="100%" fill="'+color+'"/><path d="M0 0L'+fmt(5*u)+' '+fmt(5*u)+'" stroke="#222" stroke-opacity="0.55" stroke-width="'+fmt(0.5*u)+'"/></pattern></defs>');
        fill='url(#'+id+')';
      }
      fills.push(fill);
      if (!special) realIndex++;
    });
    c.line(left,top,left,bottom); c.line(left,bottom,right,bottom);
    msTicks(0,limit).forEach(function (v) {
      if (horizontal) { var x=left+v/limit*pw; c.line(x,bottom-3*u,x,bottom); c.text(x,bottom+fs*1.6,v); }
      else { var y=bottom-v/limit*ph; c.line(left,y,left+3*u,y); c.text(left-5*u,y+fs*.32,v,'end'); }
    });
    var valueThreshold = m.value_label_min_pct === undefined ? null : m.value_label_min_pct;
    conditions.forEach(function (condition, index) {
      var band=(horizontal?ph:pw)/conditions.length, pos=(horizontal?top:left)+band*(index+.5), sum=0;
      categories.forEach(function (category,i) {
        var value=p.values[condition].values[category]||0, start=sum/limit, size=value/limit; sum+=value;
        var x=horizontal?left+start*pw:pos-band*.32, y=horizontal?pos-band*.32:bottom-(start+size)*ph;
        var w=horizontal?size*pw:band*.64, h=horizontal?band*.64:size*ph;
        c.out.push('<rect x="'+fmt(x)+'" y="'+fmt(y)+'" width="'+fmt(w)+'" height="'+fmt(h)+'" fill="'+fills[i]+'" data-chart-part="series" data-ms-run="'+esc(condition)+'" data-ms-category="'+esc(category)+'" data-ms-value="'+fmt(value)+'"/>');
        var label=+value.toFixed(!raw && c.W/u<=360 ? 0 : 1)+(raw?'':'%');
        var rotated = w < msWidth(label,fs)+2*u && w >= fs*1.35 && h >= msWidth(label,fs)+2*u;
        if (valueThreshold !== null && value >= valueThreshold) {
          if (!((h >= fs*1.35 && w >= msWidth(label,fs)+2*u) || rotated)) fail('MS 组成值标签空间不足：'+condition+' / '+category+'；请提高 value_label_min_pct 或增大图宽/图高');
          // White backing keeps print contrast independent of series colours.
          var bw=rotated?fs*1.35:msWidth(label,fs)+2*u, bh=rotated?msWidth(label,fs)+2*u:fs*1.35;
          c.out.push('<rect x="'+fmt(x+w/2-bw/2)+'" y="'+fmt(y+h/2-bh/2)+'" width="'+fmt(bw)+'" height="'+fmt(bh)+'" fill="white" fill-opacity="0.9"/>');
          c.text(x+w/2,y+h/2+fs*.32,label,null,' data-ms-value-label="true"',null,rotated);
        }
      });
      c.text(horizontal?left-6*u:pos,horizontal?pos+fs*.32:bottom+fs*1.6,barLabel(condition),horizontal?'end':'middle');
    });
    var xlabel=m.x_label || spec.characterization.x_label || (spec.axes||{}).xLabel || (c.zh?'条件':'Condition');
    var units=Array.from(new Set(p.bars.map(function(b){return b.condition_unit;}).filter(Boolean)));
    var conditionLabel=p.bars.map(function(b){return b.condition_label;}).find(Boolean);
    if (conditionLabel && !m.x_label) xlabel=conditionLabel;
    if (units.length===1 && xlabel.indexOf(units[0])<0) xlabel+=' ('+units[0]+')';
    var ylabel=m.y_label || (c.zh?(raw?'峰面积 (a.u.)':'峰面积 (%)'):(raw?'Peak area (a.u.)':'Peak area (%)'));
    c.text((left+right)/2,bottom+fs*3.5,horizontal?ylabel:xlabel);
    c.out.push('<text transform="translate('+fmt(12*u)+' '+fmt((top+bottom)/2)+') rotate(-90)" text-anchor="middle" font-size="'+fmt(fs)+'">'+esc(horizontal?xlabel:ylabel)+'</text>');
    legend.forEach(function (e) {
      var x=side?right+10*u:6*u, y=(side?top+fs:bottom+fs*5.2)+e.y;
      c.out.push('<rect x="'+fmt(x)+'" y="'+fmt(y-fs*.8)+'" width="'+fmt(9*u)+'" height="'+fmt(fs*.8)+'" fill="'+fills[e.i]+'" data-ms-swatch="'+esc(e.category)+'"/>');
      e.lines.forEach(function (s,j){c.text(x+14*u,y+j*fs*1.45,s,'start',' data-ms-legend="true" data-ms-category="'+esc(e.category)+'"');});
    });
    if (opts.legendCapture) opts.legendCapture.items=categories.map(function(category,i){return {label:c.label(category),style:{stroke:fills[i],fill:fills[i]},fontFamily:c.font,fontSizePt:fs/u};});
    msCaption(c,notes);
    return c.finish('ms-composition');
  }

  function msTraceColor(color) {
    // Empirical print policy: preserve palette hue/order, darken for white paper.
    var rgb=color.slice(1).match(/../g).map(function(v){return parseInt(v,16);});
    function luminance() {
      return rgb.reduce(function(sum,v,i){
        v/=255;return sum+[.2126,.7152,.0722][i]*(v<=.04045?v/12.92:Math.pow((v+.055)/1.055,2.4));
      },0);
    }
    while(1.05/(luminance()+.05)<4.5) rgb=rgb.map(function(v){return Math.floor(v*.95);});
    return '#'+rgb.map(function(v){return ('0'+v.toString(16)).slice(-2);}).join('').toUpperCase();
  }

  function renderMS(spec, opts) {
    opts = opts || {};
    var table=spec.data && spec.data.inline, map=spec.mapping||{}, ch=spec.characterization;
    if (!table || !Array.isArray(table.columns) || !Array.isArray(table.rows) || !table.rows.length) fail('MS 图表需要非空 inline 数据');
    var xi=table.columns.indexOf(map.x), yi=table.columns.indexOf(map.y), gi=table.columns.indexOf(map.group);
    if (xi<0 || yi<0) fail('MS 图表 x/y 映射列不存在');
    var c=msContext(spec,opts), m=c.meta, fs=c.fs, u=c.u, stick=ch.technique==='MS stick', groups=[], max=0;
    if(!stick) c.colors=c.colors.map(msTraceColor);
    table.rows.forEach(function(row) {
      var x=row[xi], y=row[yi], label=gi<0?map.y:String(row[gi]);
      if (typeof x!=='number' || !isFinite(x) || typeof y!=='number' || !isFinite(y)) fail('MS x/y 必须是有限数值');
      if (x<0 || (!stick && y<0)) fail('MS 质量/时间或 TIC 强度不能为负');
      var group=groups.find(function(g){return g.label===label;});
      if (!group) {group={label:label,points:[]};groups.push(group);}
      group.points.push([x,y]);max=Math.max(max,Math.abs(y));
    });
    var fraction=ch.offset_each_series==null?.35:ch.offset_each_series, axes=spec.axes||{}, all=[];
    if (!isFinite(fraction)||fraction<0) fail('TIC 偏移比例必须为非负有限数值');
    groups.forEach(function(g,index) {
      g.points.sort(function(a,b){return a[0]-b[0];});
      var positive=Math.max.apply(null,g.points.map(function(p){return Math.max(0,p[1]);}));
      var negative=Math.max.apply(null,g.points.map(function(p){return Math.max(0,-p[1]);}));
      g.points=g.points.map(function(p){return [p[0],stick?(p[1]>=0?(positive?p[1]/positive*100:0):p[1]/negative*100):p[1]+index*fraction*max];});
      all=all.concat(g.points);
    });
    var annotations=m.peak_labels||ch.peak_annotations||[], pinned=[];
    if (stick) annotations.forEach(function(pa) {
      var points=all.filter(function(p){return p[1]!==0 && (p[1]<0)===(pa.down===true);});
      if (!points.length) fail('MS 固定标签所在方向没有非零峰');
      var point=points.reduce(function(a,b){return Math.abs(b[0]-pa.x)<Math.abs(a[0]-pa.x)?b:a;});
      if (Math.abs(point[0]-pa.x)>1e-6) fail('MS 固定标签 x 必须对应实际 m/z');
      pinned.push({x:point[0],y:point[1],label:pa.label,down:pa.down===true});
    });
    // Empirical display threshold only: retain every input point and normalize
    // against the full spectrum, then frame both independently normalized sides.
    var rangePoints=stick?all.filter(function(p){return Math.abs(p[1])>=.1;}):all;
    if (!rangePoints.length) rangePoints=all;
    rangePoints=rangePoints.concat(pinned.map(function(p){return [p.x,p.y];}));
    var xs=rangePoints.map(function(p){return p[0];}), xmin=Math.min.apply(null,xs), xmax=Math.max.apply(null,xs), dx=xmax-xmin||1;
    xmin=m.x_range?m.x_range[0]:axes.xMin==null?Math.max(0,xmin-dx*.025):axes.xMin;
    xmax=m.x_range?m.x_range[1]:axes.xMax==null?xmax+dx*.025:axes.xMax;
    if (stick && !m.x_range && axes.xMin==null && axes.xMax==null) {
      var ticks=msTicks(xmin,xmax), step=ticks.length>1?(ticks[1]-ticks[0])/2:1;
      xmin=Math.max(0,Math.floor(xmin/step)*step);xmax=Math.ceil(xmax/step)*step;
    }
    if (!(xmax>xmin)) fail('MS x_range 必须递增');
    var visible=all.filter(function(p){return p[0]>=xmin && p[0]<=xmax;});
    if (!visible.length) fail('MS 裁剪范围内没有数据');
    var negative=stick && visible.some(function(p){return p[1]<0;});
    var ymin=negative?-105:0, ymax=stick?105:Math.max.apply(null,visible.map(function(p){return p[1];}))*1.08||1;
    if (axes.yMin!=null && !(negative&&axes.yMin===0)) ymin=axes.yMin;
    if (axes.yMax!=null) ymax=axes.yMax;
    if (!(ymax>ymin) || (stick&&(ymin>0||ymax<0))) fail('MS 坐标范围无效；杆谱必须包含零');
    var n=m.top_n===undefined?6:m.top_n;
    if (!Number.isInteger(n)||n<0||n>20) fail('top_n 必须是 0–20 的整数（经验显示上限）');
    var nominal=m.nominal_mass===true || (m.nominal_mass!==false && all.every(function(p){return Math.abs(p[0]-Math.round(p[0]))<1e-8;}));
    var candidates=[];
    if (stick) [false,true].forEach(function(down) {
      if (down&&!negative) return;
      visible.filter(function(p){return p[1]!==0 && (p[1]<0)===down && p[1]>=ymin && p[1]<=ymax;})
        .sort(function(a,b){return Math.abs(b[1])-Math.abs(a[1])||a[0]-b[0];}).slice(0,n)
        .forEach(function(p){candidates.push({x:p[0],y:p[1],label:String(nominal?Math.round(p[0]):+p[0].toFixed(2)),down:down});});
    });
    if (stick) pinned.forEach(function(p) {
      if(p.x<xmin || p.x>xmax) return; // Explicit x_range takes precedence.
      var existing=candidates.find(function(q){return q.x===p.x && q.down===p.down;});
      if(existing) existing.label=p.label; else candidates.push(p);
    });
    else annotations.forEach(function(pa,index) {
      if (pa.x<xmin || pa.x>xmax) return;
      var g=pa.run_label===undefined?groups[0]:groups.find(function(g){return g.label===pa.run_label;});
      if (!g) fail('peak_labels.run_label 不存在：'+pa.run_label);
      var p=g.points.reduce(function(a,b){return Math.abs(b[0]-pa.x)<Math.abs(a[0]-pa.x)?b:a;});
      candidates.push({x:pa.x,y:p[1],label:m.numbered_labels?String(index+1):pa.label,source:pa.label,run:g.label,number:index+1,down:false});
    });
    var defaults=stick||groups.length===1?[]:[(c.zh?'垂直偏移 = ':'Vertical offset = ')+fraction+' × '+(c.zh?'全局最大强度':'global max intensity')];
    var cropped=all.filter(function(p){return p[0]<xmin || p[0]>xmax;}).length;
    var userRange=m.x_range || axes.xMin!=null || axes.xMax!=null;
    if(cropped) defaults.push(c.zh?'显示范围裁剪为 '+xmin+'–'+xmax+(stick?' m/z':' min')+'（'+(userRange?'用户指定':'自动取景：各谱 ≥0.1% 基峰，含固定标签；经验显示阈值')+'）；范围外 '+cropped+' 个点保留在原数据中。':
      'Display cropped to '+xmin+'–'+xmax+(stick?' m/z':' min')+' ('+(userRange?'user range':'auto: each spectrum >=0.1% of base peak, plus pinned labels; empirical display threshold')+'); '+cropped+' points outside range retained in source data.');
    if (m.normalization_note===true) c.meta=Object.assign({},m,{normalization_note:stick?
      (c.zh?'各谱基峰独立归一为 100%':'Each spectrum normalized independently to base peak = 100%.'):
      (c.zh?'保留原始 TIC 强度':'Raw TIC intensities retained.')});
    var notes=msNotes(c,spec,defaults);
    if (m.numbered_labels) {
      var annotationRuns=Array.from(new Set(candidates.map(function(p){return p.run;})));
      if (annotationRuns.length===1) notes=notes.concat(msWrap((c.zh?'峰标注：':'Peak labels: ')+c.label(annotationRuns[0]),c.W-8*u,fs));
      candidates.forEach(function(p) {
        notes=notes.concat(msWrap(p.number+'. '+(annotationRuns.length>1?c.label(p.run)+': ':'')+p.source,c.W-8*u,fs));
      });
    }
    var longest=Math.max.apply(null,groups.map(function(g){return msWidth(c.label(g.label),fs);}));
    var left=43*u, right=c.W-(stick?16*u:longest+14*u), pw=right-left;
    if (pw<45*u) fail('MS 图表过窄，请增大图宽');
    function sx(x){return left+(x-xmin)/(xmax-xmin)*pw;}
    // Labels occupy reserved lanes outside the signal region. A leader keeps
    // each nominal mass or compound attached to its actual observed peak.
    var lanes=[[],[]], boxes=[];
    candidates.sort(function(a,b){return a.x-b.x;}).forEach(function(p) {
      var w=msWidth(p.label,fs)+fs*.5;
      if(w>pw) fail('MS 峰标签过长，请用 numbered_labels 或增大图宽');
      var x=Math.max(left+w/2,Math.min(right-w/2,sx(p.x))), side=p.down?1:0, lane=0;
      while(lanes[side][lane] && lanes[side][lane].some(function(b){return Math.abs(b.x-x)<(b.w+w)/2+fs*.6;})) lane++;
      if(!lanes[side][lane]) lanes[side][lane]=[];
      var box={x:x,w:w,lane:lane,p:p};lanes[side][lane].push(box);boxes.push(box);
    });
    var top=9*u+lanes[0].length*fs*1.65;
    var bottom=c.H-notes.length*fs*1.5-36*u-lanes[1].length*fs*1.65;
    if(bottom-top<45*u) fail('MS 峰标签空间不足，请增大图高或用 numbered_labels/减少 top_n');
    var ph=bottom-top;
    function sy(y){return bottom-(y-ymin)/(ymax-ymin)*ph;}
    var axisBottom=bottom+lanes[1].length*fs*1.65;
    c.line(left,top,left,axisBottom);c.line(left,axisBottom,right,axisBottom);
    if(stick) c.line(left,sy(0),right,sy(0),'#888888');
    var xticks=msTicks(xmin,xmax);
    if (stick && nominal) xticks=xticks.filter(Number.isInteger);
    xticks.forEach(function(x){c.line(sx(x),axisBottom-3*u,sx(x),axisBottom);c.text(sx(x),axisBottom+fs*1.6,x);});
    if(stick) [0,50,100,-50,-100].forEach(function(v) {
      if(v<ymin||v>ymax) return;
      c.line(left,sy(v),left+3*u,sy(v));c.text(left-5*u,sy(v)+fs*.32,Math.abs(v),'end');
    });
    var clip='ms-'+Math.abs(hashCode(stableJson(spec)));
    c.out.push('<defs><clipPath id="'+clip+'"><rect x="'+fmt(left)+'" y="'+fmt(top)+'" width="'+fmt(pw)+'" height="'+fmt(ph)+'"/></clipPath></defs><g clip-path="url(#'+clip+')">');
    groups.forEach(function(g,index) {
      var color=c.colors[index%c.colors.length];
      if(stick) g.points.forEach(function(p){c.line(sx(p[0]),sy(0),sx(p[0]),sy(p[1]),p[1]<0?c.colors[3%c.colors.length]:color,' data-ms-stick="true" data-mz="'+fmt(p[0])+'" data-abundance="'+fmt(p[1])+'"');});
      else c.out.push('<polyline points="'+g.points.map(function(p){return fmt(sx(p[0]))+','+fmt(sy(p[1]));}).join(' ')+'" fill="none" stroke="'+color+'" stroke-width="'+fmt(c.lw)+'" data-ms-offset="'+fmt(index*fraction*max)+'"/>');
    });
    c.out.push('</g>');
    if(!stick) {
      var traceLabels=groups.map(function(g,index){return {g:g,i:index,y:sy(index*fraction*max)};}).sort(function(a,b){return a.y-b.y;});
      traceLabels.forEach(function(e,i){e.y=Math.max(top+fs,Math.min(bottom-fs*.3,e.y));if(i)e.y=Math.max(e.y,traceLabels[i-1].y+fs*1.5);});
      if(traceLabels[traceLabels.length-1].y>bottom) fail('TIC 运行标签空间不足，请增大图高或偏移比例');
      traceLabels.sort(function(a,b){return a.i-b.i;}).forEach(function(e){c.text(right+6*u,e.y,c.label(e.g.label),'start',' data-ms-trace-label="true"',c.colors[e.i%c.colors.length]);});
    }
    var placed=[];
    boxes.forEach(function(b) {
      var p=b.p, y=p.down?bottom+(b.lane+1)*fs*1.65:top-(b.lane+.45)*fs*1.65;
      if (stick) {
        var near=visible.filter(function(q){return (q[1]<0)===p.down && Math.abs(sx(q[0])-b.x)<b.w/2+fs*.6;});
        var edge=(p.down?Math.max:Math.min).apply(null,near.map(function(q){return sy(q[1]);}));
        y=edge+(p.down?fs*1.3:-fs*.7);
        while(placed.some(function(a){return Math.abs(a.x-b.x)<(a.w+b.w)/2+fs*.6 && Math.abs(a.y-y)<fs*1.8;})) y+=p.down?fs*1.85:-fs*1.85;
      }
      if (y-fs<0 || y+fs*.3>c.H) fail('MS 峰标签空间不足，请增大图高或减少 top_n');
      placed.push({x:b.x,y:y,w:b.w,p:p});
      c.line(sx(p.x),sy(p.y),b.x,y+(p.down?-fs:fs*.3),'#777777',' data-ms-leader="true"');
    });
    // Draw all leaders first; opaque label backing prevents a neighbouring
    // leader from crossing text in dense TIC clusters and mirror ion pairs.
    placed.forEach(function(b) {
      var w=msWidth(b.p.label,fs)+fs*.3;
      c.out.push('<rect x="'+fmt(b.x-w/2)+'" y="'+fmt(b.y-fs*1.05)+'" width="'+fmt(w)+'" height="'+fmt(fs*1.35)+'" fill="white" data-ms-label-backing="true"/>');
      c.text(b.x,b.y,b.p.label,null,' data-ms-peak-label="true" data-label-width="'+fmt(b.w)+'"');
    });
    c.text((left+right)/2,bottom+lanes[1].length*fs*1.65+fs*3.5,stick?'m/z':c.zh?'保留时间 (min)':'Retention time (min)');
    var normalized=ch.normalize && ch.normalize!=='none';
    var ylabel=m.y_label || ch.y_label || axes.yLabel || (stick?(c.zh?'相对丰度 (%)':'Relative abundance (%)'):(c.zh?'强度 (a.u.)':'Intensity (a.u.)'));
    if (c.zh && !m.y_label) ylabel=({'Relative abundance (%)':'相对丰度 (%)','Intensity (a.u.)':'强度 (a.u.)'})[ylabel] || ylabel;
    if (!stick && normalized && groups.length>1) ylabel=m.y_label || (c.zh?'相对 TIC（偏移）':'Relative TIC (offset)');
    c.out.push('<text transform="translate('+fmt(12*u)+' '+fmt((top+bottom)/2)+') rotate(-90)" text-anchor="middle" font-size="'+fmt(fs)+'">'+esc(ylabel)+'</text>');
    msCaption(c,notes);
    return c.finish('ms-publication',' data-ms-zero-y="'+fmt(sy(0))+'" data-ms-nominal="'+nominal+'" data-ms-x-min="'+xmin+'" data-ms-x-max="'+xmax+'" data-ms-cropped-points="'+cropped+'"');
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
