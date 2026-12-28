/*
 * import.js — Import
 *
 * Data and image import for the v1 web app (see v1-web-app/APP-API.md):
 *   Import.mount(panelEl)             panel buttons (data / image / svg)
 *   Import.openData(cb)               selected bytes -> actual SHA-256 (unverified origin)
 *                                     -> same CSV/JSON/TSV parser/stats/template flow;
 *                                     xlsx/xlsm/xls reuse the service hash for those bytes
 *                                     -> sheet/header preview -> templateFromStats
 *                                     -> App.commit(add_element... + source_info/note,
 *                                     preserving value fingerprints and import provenance)
 *   Import.openImage(cb)              image -> data URL -> type=image element
 *                                     (optional asBackground placement)
 *   Import.openSvg(cb)                svg/svgz -> choice dialog -> editable
 *                                     per-element import (SvgImport, dynamic
 *                                     app/svg-import.js) or sanitized SVG -> PNG
 *                                     static image (no vector editing capability)
 *   Import.pasteImageFromClipboard()  document-level paste listener
 *
 * All document mutations go through App.commit (ops carry source:"import").
 * UI dialogs use Ui.modal/Ui.toast when available and fall back to minimal
 * local DOM otherwise, so this module stays testable without the full shell.
 */
(function (global) {
  'use strict';

  var pasteBound = false;
  var pasteCb = null; // latest callback passed to pasteImageFromClipboard

  // ------------------------------------------------------------------
  // small helpers
  // ------------------------------------------------------------------

  function fail(msg) {
    throw new Error('Import：' + msg);
  }

  function isObj(v) {
    return v !== null && typeof v === 'object' && !Array.isArray(v);
  }

  function esc(s) {
    return String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  // Minimal element builder (mirrors Ui.h; kept local so dialogs work even
  // before ui.js registers itself).
  function h(tag, attrs, children) {
    return global.Ui.h(tag, attrs, children);
  }

  function toast(text, opts) {
    try {
      if (global.Ui && typeof global.Ui.toast === 'function') {
        global.Ui.toast(text, opts);
        return;
      }
    } catch (e) { /* fall through */ }
    try {
      if (global.App && typeof global.App.status === 'function') {
        global.App.status(text);
        return;
      }
    } catch (e) { /* fall through */ }
    // eslint-disable-next-line no-console
    if (global.console) console.log('[Import] ' + text);
  }

  function toastError(text) {
    toast(text, { type: 'error' });
    try {
      if (global.App && typeof global.App.error === 'function') global.App.error(text);
    } catch (e) { /* ignore */ }
  }

  function templateNameOf(templateId) {
    try {
      if (global.FigPresets && typeof global.FigPresets.template === 'function') {
        var tpl = global.FigPresets.template(templateId);
        if (tpl && tpl.name) return tpl.name;
      }
    } catch (e) { /* 名称查不到时回退通用说法 */ }
    return null;
  }

  function requireApp() {
    if (!global.App || !isObj(global.App.doc) || typeof global.App.commit !== 'function') {
      fail('编辑器尚未初始化，无法导入');
    }
    return global.App;
  }

  // Modal wrapper: Ui.modal first, minimal fallback overlay second.
  function openModal(opts) {
    try {
      if (global.Ui && typeof global.Ui.modal === 'function') {
        var m = global.Ui.modal(opts);
        if (m && typeof m.close === 'function') return m;
      }
    } catch (e) { /* fall through */ }
    return fallbackModal(opts);
  }

  function fallbackModal(opts) {
    var closed = false;
    var overlay = h('div', {
      style: 'position:fixed;inset:0;background:rgba(0,0,0,0.45);z-index:9999;' +
        'display:flex;align-items:center;justify-content:center'
    });
    var actionRow = h('div', { style: 'display:flex;gap:8px;justify-content:flex-end' });
    var box = h('div', {
      style: 'background:#fff;color:#222;border-radius:8px;min-width:320px;max-width:520px;' +
        'max-height:70vh;overflow:auto;padding:16px;box-shadow:0 8px 30px rgba(0,0,0,0.3)'
    }, [
      h('div', { style: 'font-weight:bold;margin-bottom:10px', text: opts.title || '' }),
      h('div', { style: 'margin-bottom:12px' },
        // 字符串 body 按纯文本插入（可能含工程标题等用户数据），不解析 HTML。
        [typeof opts.body === 'string'
          ? h('div', { text: opts.body, style: 'white-space:pre-wrap' })
          : opts.body]),
      actionRow
    ]);
    overlay.appendChild(box);
    function close() {
      if (closed) return;
      closed = true;
      if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
    }
    (opts.actions || []).forEach(function (a) {
      var b = h('button', {
        text: a.label,
        style: 'padding:6px 14px;border-radius:4px;border:1px solid #999;cursor:pointer;' +
          (a.primary ? 'background:#1f6feb;color:#fff;' : 'background:#f5f5f5;color:#222;')
      });
      b.addEventListener('click', function () {
        if (typeof a.onClick !== 'function') { close(); return; }
        var result = a.onClick();
        if (result && typeof result.then === 'function') {
          // Mirror Ui.modal: close only when the async action succeeds.
          result.then(function (v) { if (v !== false) close(); });
          return;
        }
        if (result === false) return; // keep the dialog open
        close();
      });
      actionRow.appendChild(b);
    });
    (document.getElementById('modal-root') || document.body).appendChild(overlay);
    return { close: close };
  }

  function fileInput(accept, onFile) {
    var input = h('input', { type: 'file', accept: accept, style: 'display:none' });
    input.addEventListener('change', function () {
      // The node must stay attached until the dialog closes, so removal
      // happens here, not right after click().
      if (input.parentNode) input.parentNode.removeChild(input);
      var f = input.files && input.files[0];
      if (f && onFile) onFile(f);
      input.value = ''; // allow re-selecting the same file
    });
    document.body.appendChild(input);
    return input;
  }

  function readFile(file, as) {
    return new Promise(function (resolve, reject) {
      var r = new FileReader();
      r.onload = function () {
        resolve(as === 'arrayBuffer' ? r.result : String(r.result));
      };
      r.onerror = function () { reject(new Error('读取文件失败：' + file.name)); };
      if (as === 'dataURL') r.readAsDataURL(file);
      else if (as === 'arrayBuffer') r.readAsArrayBuffer(file);
      else r.readAsText(file);
    });
  }

  function readArrayBuffer(file) {
    if (file && typeof file.arrayBuffer === 'function') {
      return Promise.resolve().then(function () { return file.arrayBuffer(); });
    }
    return readFile(file, 'arrayBuffer');
  }

  function extOf(name) {
    var m = /\.([A-Za-z0-9]+)$/.exec(String(name || ''));
    return m ? m[1].toLowerCase() : '';
  }

  function baseName(name) {
    return String(name || '数据').replace(/\.[A-Za-z0-9]+$/, '');
  }

  function isSpreadsheetFile(file) {
    return ['xlsx', 'xlsm', 'xls'].indexOf(extOf(file && file.name)) >= 0;
  }

  function arrayBufferToBase64(buffer) {
    var bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer);
    var binary = '';
    var chunkSize = 0x8000;
    for (var start = 0; start < bytes.length; start += chunkSize) {
      binary += String.fromCharCode.apply(null, bytes.subarray(start, start + chunkSize));
    }
    return btoa(binary);
  }

  function spreadsheetServiceError(detail) {
    return new Error('Excel 导入需要正在运行的图工作台服务' +
      '（POST /api/import-spreadsheet）；请通过该服务工作台打开页面。' +
      (detail ? '服务错误：' + detail : ''));
  }

  function postSpreadsheet(payload) {
    if (typeof global.fetch !== 'function') {
      return Promise.reject(spreadsheetServiceError('当前环境没有 fetch'));
    }
    var request = {
      data_base64: payload.data_base64,
      file_name: payload.file_name,
      sheet: payload.sheet,
      header_row: payload.header_row
    };
    Object.keys(request).forEach(function (key) {
      if (request[key] === undefined || request[key] === null) delete request[key];
    });
    var response;
    try {
      response = global.fetch('/api/import-spreadsheet', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(request)
      });
    } catch (err) {
      return Promise.reject(spreadsheetServiceError(err.message));
    }
    return Promise.resolve(response).then(function (res) {
      return res.text().then(function (text) {
        var body;
        try {
          body = JSON.parse(text);
        } catch (err) {
          throw spreadsheetServiceError('HTTP ' + res.status + ' 返回的不是有效 JSON');
        }
        if (!res.ok || !body || body.ok === false) {
          throw new Error('Excel 解析失败：' +
            ((body && body.error) || ('HTTP ' + res.status + '，未返回错误详情')));
        }
        if (!body.data || !Array.isArray(body.data.columns) || !Array.isArray(body.data.rows)) {
          throw spreadsheetServiceError('服务响应缺少 data:{columns,rows}');
        }
        return body;
      });
    }, function (err) {
      throw spreadsheetServiceError(err && err.message);
    });
  }

  function postInstrumentDetect(file) {
    var head = file.slice(0, 65536);
    return readArrayBuffer(head).then(function (buffer) {
      return global.fetch('/api/instrument/detect', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          file_name: file.name,
          size: file.size,
          head_base64: arrayBufferToBase64(buffer)
        })
      });
    }).then(function (res) {
      return res.text().then(function (text) {
        var body;
        try { body = JSON.parse(text); }
        catch (err) { throw new Error('仪器检测服务返回的不是有效 JSON'); }
        if (!res.ok || !body || body.ok === false) {
          throw new Error((body && body.error) || ('仪器检测失败：HTTP ' + res.status));
        }
        return body;
      });
    });
  }

  function postInstrumentOpen(file, formatId) {
    var url = '/api/instrument/open?file_name=' + encodeURIComponent(file.name);
    if (formatId) url += '&format_id=' + encodeURIComponent(formatId);
    return global.fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: file
    }).then(function (res) {
      return res.text().then(function (text) {
        var body;
        try { body = JSON.parse(text); }
        catch (err) { throw new Error('仪器读取服务返回的不是有效 JSON'); }
        if (!res.ok || !body || body.ok === false) {
          throw new Error((body && body.error) || ('仪器读取失败：HTTP ' + res.status));
        }
        if (!body.dataset || !body.table) throw new Error('仪器读取服务响应缺少数据集或表格');
        return body;
      });
    });
  }

  // ------------------------------------------------------------------
  // data import
  // ------------------------------------------------------------------

  function utf8Bytes(text) {
    if (typeof global.TextEncoder === 'function') return new global.TextEncoder().encode(String(text));
    var encoded = unescape(encodeURIComponent(String(text)));
    var bytes = new Uint8Array(encoded.length);
    for (var index = 0; index < encoded.length; index++) bytes[index] = encoded.charCodeAt(index);
    return bytes;
  }

  function sha256Bytes(input) {
    var bytes = input instanceof Uint8Array ? input : new Uint8Array(input);
    var constants = [
      0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
      0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
      0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
      0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
      0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
      0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
      0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
      0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
    ];
    var bitLength = bytes.length * 8;
    var padded = new Uint8Array((Math.floor((bytes.length + 8) / 64) + 1) * 64);
    padded.set(bytes);
    padded[bytes.length] = 0x80;
    var view = new DataView(padded.buffer);
    view.setUint32(padded.length - 8, Math.floor(bitLength / 4294967296), false);
    view.setUint32(padded.length - 4, bitLength >>> 0, false);
    var state = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
      0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
    var words = new Uint32Array(64);
    for (var offset = 0; offset < padded.length; offset += 64) {
      for (var index = 0; index < 16; index++) words[index] = view.getUint32(offset + index * 4, false);
      for (index = 16; index < 64; index++) {
        var x = words[index - 15], y = words[index - 2];
        var s0 = ((x >>> 7) | (x << 25)) ^ ((x >>> 18) | (x << 14)) ^ (x >>> 3);
        var s1 = ((y >>> 17) | (y << 15)) ^ ((y >>> 19) | (y << 13)) ^ (y >>> 10);
        words[index] = (words[index - 16] + s0 + words[index - 7] + s1) >>> 0;
      }
      var a = state[0], b = state[1], c = state[2], d = state[3];
      var e = state[4], f = state[5], g = state[6], hh = state[7];
      for (index = 0; index < 64; index++) {
        var upper = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
        var choice = (e & f) ^ (~e & g);
        var temp1 = (hh + upper + choice + constants[index] + words[index]) >>> 0;
        var lower = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
        var majority = (a & b) ^ (a & c) ^ (b & c);
        var temp2 = (lower + majority) >>> 0;
        hh = g; g = f; f = e; e = (d + temp1) >>> 0;
        d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
      }
      state = [(state[0] + a) >>> 0, (state[1] + b) >>> 0, (state[2] + c) >>> 0,
        (state[3] + d) >>> 0, (state[4] + e) >>> 0, (state[5] + f) >>> 0,
        (state[6] + g) >>> 0, (state[7] + hh) >>> 0];
    }
    return state.map(function (word) { return word.toString(16).padStart(8, '0'); }).join('');
  }

  function canonicalValue(value) {
    if (Array.isArray(value)) return value.map(canonicalValue);
    if (isObj(value)) {
      var result = {};
      Object.keys(value).sort().forEach(function (key) { result[key] = canonicalValue(value[key]); });
      return result;
    }
    return value;
  }

  function tableValueInfo(data) {
    var values = { columns: data.columns, rows: data.rows };
    return {
      algorithm: 'canonical_columns_rows_json_sha256',
      sha256: sha256Bytes(utf8Bytes(JSON.stringify(canonicalValue(values)))),
      columns: data.columns.slice(),
      row_count: data.rows.length
    };
  }

  function sourceInfoForTable(data, filename, rawBytes, existing, rawText) {
    var source = existing ? JSON.parse(JSON.stringify(existing)) : {};
    var bytes = rawBytes ? (rawBytes instanceof Uint8Array ? rawBytes : new Uint8Array(rawBytes)) : null;
    var kind = extOf(filename) === 'json' ? 'json' : (source.format || extOf(filename) || 'csv');
    if (bytes) {
      source.kind = kind;
      source.format = kind;
      source.locator = String(filename || 'provided_' + kind + '_text');
      source.locator_kind = 'provided_file_name_not_path';
      source.file_name = String(filename || 'provided_' + kind + '_text');
      source.input_mode = 'selected_local_file_bytes';
      source.sha256 = sha256Bytes(bytes);
      source.bytes = bytes.byteLength;
    } else {
      source.kind = source.kind || kind;
      source.locator = source.locator || String(filename || ('provided_' + kind + '_text'));
      source.locator_kind = source.locator_kind || (existing ? 'provided_base64_bytes' : 'provided_file_name_not_path');
      source.input_mode = source.input_mode || (existing ? 'provided_base64_bytes' : 'provided_text_utf8_bytes');
      if (!existing) {
        bytes = utf8Bytes(rawText || '');
        source.sha256 = sha256Bytes(bytes);
        source.bytes = bytes.byteLength;
        source.locator_kind = 'provided_text_not_a_file';
      }
    }
    source.version = source.version === undefined ? null : source.version;
    source.content_version = source.sha256 ? 'sha256:' + source.sha256 : null;
    source.verification_status = 'input_bytes_hashed_unverified_origin';
    source.source_identity = source.source_identity ||
      (existing ? 'provided_workbook_not_publication_verification' : 'provided_text_input_not_publication_verification');
    source.value_fingerprint = tableValueInfo(data);
    return source;
  }

  function parseTable(text, filename) {
    var ext = extOf(filename);
    if (!global.FigData || typeof global.FigData.parseCSV !== 'function') {
      fail('数据解析功能未加载');
    }
    if (ext === 'json') return global.FigData.parseJSON(text);
    return global.FigData.parseCSV(text, { delimiter: 'auto', header: true });
  }

  // ---- G19/G20：分隔文本的「读取方式」接缝 ------------------------------
  // 仅 csv/tsv/txt（及粘贴的非 JSON 文本）提供 parse 配置；JSON/Excel/G21
  // 复用模式不显示「读取方式」行。
  function isDelimitedTextFile(filename) {
    var ext = extOf(filename);
    return ext !== 'json' && ext !== 'xlsx' && ext !== 'xls' &&
      ext !== 'ods' && ext !== 'numbers';
  }

  function sniffForText(text, delimiter) {
    try {
      if (global.FigData && typeof global.FigData.sniffNumberFormat === 'function') {
        return global.FigData.sniffNumberFormat(text, { delimiter: delimiter || 'auto' });
      }
    } catch (e) { /* sniff 失败不阻断导入 */ }
    return null;
  }

  function reparseDelimitedText(rawText, options, header) {
    var detected = null;
    try {
      if (global.FigData && typeof global.FigData.detectDelimiter === 'function') {
        detected = global.FigData.detectDelimiter(rawText);
      }
    } catch (e) { /* keep null */ }
    var opts = {
      delimiter: options && options.delimiter && options.delimiter !== 'auto'
        ? options.delimiter : (detected || 'auto'),
      header: header !== false
    };
    if (options && options.numberFormat && options.numberFormat !== 'plain') {
      opts.numberFormat = options.numberFormat;
    }
    var data = global.FigData.parseCSV(rawText, opts);
    var hint = sniffForText(rawText, detected);
    return { data: data, detectedDelimiter: detected, hint: hint };
  }

  function templateApplicability(templateId) {
    if (!global.FigPresets || typeof global.FigPresets.validateTemplateCapability !== 'function') {
      return { ok: false, errors: ['模板能力信息未加载，暂时不能应用'], capability: null };
    }
    try {
      return global.FigPresets.validateTemplateCapability(templateId);
    } catch (err) {
      return { ok: false, errors: ['模板能力校验失败：' + err.message], capability: null };
    }
  }

  function onlyApplicable(recs) {
    return (Array.isArray(recs) ? recs : []).filter(function (rec) {
      return rec && templateApplicability(rec.template_id).ok;
    });
  }

  // 表格数据导入的推荐排序：category 为 "chart" 的模板排在前面（稳定排序，
  // 不删除任何模板），避免全是文本列时把示意图/复合模板排到最前。
  function chartCategoryFirst(recs) {
    function isChart(r) {
      try {
        var tpl = (global.FigPresets && typeof global.FigPresets.template === 'function')
          ? global.FigPresets.template(r.template_id) : null;
        return !!(tpl && tpl.category === 'chart');
      } catch (e) { return false; }
    }
    return recs.map(function (r, i) { return { r: r, i: i, c: isChart(r) ? 0 : 1 }; })
      .sort(function (a, b) { return a.c - b.c || a.i - b.i; })
      .map(function (x) { return x.r; });
  }

  // R7：模板 chart_overrides 的后置 ops——在默认风格 op 之后追加，
  // 保证「默认风格先套、模板 overrides 后套」。buildResult/built 形如
  // templateFromStats 返回值（{elements:[…]}）；取其中 chart 元素 id。
  function templateOverrideOpsFor(templateId, built) {
    try {
      if (!global.FigPresets || typeof FigPresets.templateOverrideOps !== 'function') return [];
      var els = built && Array.isArray(built.elements) ? built.elements : [];
      var ids = els.filter(function (el) { return el && el.type === 'chart' && el.id; })
        .map(function (el) { return el.id; });
      return FigPresets.templateOverrideOps(templateId, ids);
    } catch (e) { return []; }
  }

  function recommendList(stats, opts, provenance) {
    // Templates.recommend is the APP-API reuse point; fall back to the kernel.
    // R7：向导第 2 步需要全量可用模板（推荐/可用/不适合徽标按分数区分），
    // 因此向导路径传 n:WIZARD_RECOMMEND_N；旧推荐对话框仍用默认 n=5。
    var spectrum = provenance && provenance.reader === 'spectrum_text';
    var n = spectrum ? WIZARD_RECOMMEND_N : ((opts && opts.n) || 5);
    function rank(list) {
      var ranked = chartCategoryFirst(onlyApplicable(list));
      if (spectrum) {
        var line = ranked.findIndex(function (rec) { return rec.template_id === 'tpl-line'; });
        if (line > 0) ranked.unshift(ranked.splice(line, 1)[0]);
      }
      return ranked;
    }
    try {
      if (global.Templates && typeof global.Templates.recommend === 'function') {
        var list = global.Templates.recommend(stats, { n: n });
        if (Array.isArray(list) && list.length) return rank(list);
      }
    } catch (e) { /* fall through to kernel */ }
    return rank(global.FigPresets.recommend(stats, { n: n }));
  }
  // 向导模板列表上限：覆盖当前全部模板并留增长余量（recommend 返回
  // 全部模板按分数排序后截断，n 只是截断长度）。
  var WIZARD_RECOMMEND_N = 200;

  function recommendDialog(filename, recs, onSubmit) {
    var appName = baseName(filename);
    var radios = [];
    var list = h('div', { style: 'display:flex;flex-direction:column;gap:6px;margin-bottom:12px' });
    recs.forEach(function (r, i) {
      var tpl = (global.FigPresets && global.FigPresets.template(r.template_id)) || null;
      var label = h('label', {
        style: 'display:flex;gap:8px;align-items:flex-start;padding:6px 8px;' +
          'border:1px solid #ddd;border-radius:6px;cursor:pointer'
      });
      var radio = h('input', { type: 'radio', name: 'import-template-choice' });
      radio.checked = i === 0;
      radios.push({ radio: radio, id: r.template_id });
      label.appendChild(radio);
      label.appendChild(h('div', {}, [
        h('div', { text: (tpl ? tpl.name : r.template_id) + '（匹配度 ' + r.score + '）',
          style: 'font-weight:bold;font-size:13px' }),
        h('div', { text: (r.reasons || []).join('；') || '—', style: 'font-size:12px;color:#666' })
      ]));
      list.appendChild(label);
    });
    var titleInput = h('input', {
      type: 'text', value: appName,
      style: 'width:100%;box-sizing:border-box;padding:6px;border:1px solid #bbb;border-radius:4px'
    });
    var body = h('div', {}, [
      h('div', { text: '根据数据特征推荐以下模板（按匹配度排序）：', style: 'margin-bottom:8px;font-size:13px' }),
      list,
      h('div', { text: '图表标题（可留空）：', style: 'margin-bottom:4px;font-size:13px' }),
      titleInput
    ]);
    openModal({
      title: '导入数据：' + filename,
      body: body,
      actions: [
        { label: '取消' },
        {
          label: '生成图表',
          primary: true,
          onClick: function () {
            var picked = null;
            radios.forEach(function (r) { if (r.radio.checked) picked = r.id; });
            if (!picked) {
              toastError('请先选择一个模板');
              return false; // keep the dialog open
            }
            var applicability = templateApplicability(picked);
            if (!applicability.ok) {
              toastError('模板不可应用：' + applicability.errors.join('；'));
              return false;
            }
            // Return the commit promise so the modal stays open until the
            // async App.commit resolves (Ui.modal closes only on success).
            return onSubmit(picked, titleInput.value.trim());
          }
        }
      ]
    });
  }

  // Build add_element ops from templateFromStats output, panel first.
  // Templates are authored for their own journal_default, so content sized for
  // an 89 mm column can overflow a smaller canvas entirely. Scale the generated
  // content (geometry and typography) down so it always fits the canvas.
  function round2(n) {
    return Math.round(n * 100) / 100;
  }

  function fitBuiltIntoCanvas(built, canvas) {
    if (!built || !Array.isArray(built.elements) || !built.elements.length) return;
    var margin = 4;
    var availW = Math.max(1, (Number(canvas && canvas.width_mm) || 120) - margin * 2);
    var availH = Math.max(1, (Number(canvas && canvas.height_mm) || 90) - margin * 2);
    var box = null;
    built.elements.forEach(function (el) {
      if (!isObj(el) || !isObj(el.transform)) return;
      if (isObj(el.style) && el.style.panelRelative === true) return;
      var t = el.transform;
      var x0 = Number(t.x) || 0;
      var y0 = Number(t.y) || 0;
      var x1 = x0 + (Number(t.w) || 0);
      var y1 = y0 + (Number(t.h) || 0);
      if (!box) box = { x: x0, y: y0, x1: x1, y1: y1 };
      else {
        box.x = Math.min(box.x, x0);
        box.y = Math.min(box.y, y0);
        box.x1 = Math.max(box.x1, x1);
        box.y1 = Math.max(box.y1, y1);
      }
    });
    if (!box) return;
    var bw = box.x1 - box.x;
    var bh = box.y1 - box.y;
    if (!(bw > 0) || !(bh > 0)) return;
    var k = Math.min(1, availW / bw, availH / bh);
    if (!isFinite(k) || k > 0.999) return;
    built.elements.forEach(function (el) {
      if (!isObj(el) || !isObj(el.transform)) return;
      if (isObj(el.style) && el.style.panelRelative === true) return;
      var t = el.transform;
      t.x = margin + ((Number(t.x) || 0) - box.x) * k;
      t.y = margin + ((Number(t.y) || 0) - box.y) * k;
      t.w = (Number(t.w) || 0) * k;
      t.h = (Number(t.h) || 0) * k;
      var s = el.style;
      if (isObj(s)) {
        if (typeof s.fontSizePt === 'number') s.fontSizePt = round2(s.fontSizePt * k);
        if (typeof s.strokeWidthPt === 'number') s.strokeWidthPt = round2(s.strokeWidthPt * k);
      }
      var lay = el.panelLayout;
      if (isObj(lay) && isObj(lay.labelStyle) && typeof lay.labelStyle.fontSizePt === 'number') {
        lay.labelStyle.fontSizePt = round2(lay.labelStyle.fontSizePt * k);
      }
    });
  }

  function attachSourceInfo(elements, provenance) {
    if (!provenance) return;
    elements.forEach(function (element) {
      if (!element || element.type !== 'chart' || !isObj(element.chart) || !isObj(element.chart.data)) return;
      var stored = JSON.parse(JSON.stringify(provenance));
      element.chart.data.source_info = stored;
      if (stored.line_order === 'input' && ['line', 'line_multi'].indexOf(element.chart.chartType) >= 0) {
        var presentation = element.chart.presentation || (element.chart.presentation = {});
        presentation.plot = Object.assign({}, presentation.plot || {}, { lineOrder: 'input' });
      }
      if (stored.locator) {
        element.chart.data.source_ref = stored.locator;
        element.chart.data.ref = stored.locator;
      }
      if (stored.version !== null && stored.version !== undefined) {
        element.chart.data.version = String(stored.version);
      }
    });
  }

  function buildTableOps(built, filename, templateId, provenance, notePrefix) {
    var ops = [];
    if (!Array.isArray(built.elements) || !built.elements.length) {
      fail('模板未生成任何元素');
    }
    attachSourceInfo(built.elements, provenance);
    built.elements.forEach(function (el) {
      ops.push({ op: 'add_element', element: el });
    });
    var source = '';
    if (provenance) {
      if (provenance.sheet_name !== undefined && provenance.sheet_name !== null) {
        source += '，工作表 ' + provenance.sheet_name + '，表头第 ' + provenance.header_row + ' 行';
      }
      if (provenance.sha256) source += '，输入字节 SHA-256 ' + provenance.sha256 + '（来源身份未核验）';
      // G19/G20：手工修改与读取方式在历史 note 中如实记录
      if (provenance.manual_edits && provenance.manual_edits.count > 0) {
        source += '；导入时手工修改了 ' + provenance.manual_edits.count +
          ' 个单元格（原值已记录）';
      }
      if (provenance.parse_options && provenance.parse_options.number_format &&
          provenance.parse_options.number_format !== 'plain') {
        source += '；数字写法：' +
          (provenance.parse_options.number_format === 'comma_decimal' ? '逗号是小数点' : '逗号是千分位');
      }
      if (provenance.parse_options && provenance.parse_options.delimiter &&
          provenance.parse_options.delimiter !== 'auto') {
        var dl = provenance.parse_options.delimiter;
        source += '；分隔符：' + (dl === '\t' ? '制表符' : dl === ';' ? '分号' : '逗号');
      }
    }
    ops.push({
      op: 'note',
      note: (notePrefix || ('导入数据文件 ' + filename)) + '，应用模板 ' + templateId + source +
        (built.warnings && built.warnings.length ? '；告警：' + built.warnings.join('；') : '')
    });
    return ops;
  }

  // ---- R02 数据映射向导 ------------------------------------------------
  //
  // 统一「数据预览 → 字段映射 → 图表和画布预览 → 创建」流程。DataWizard
  // 动态加载；不可用时回退旧 recommendDialog，
  // 保证旧入口与环境仍可用。构建（buildDraft）与提交（onCreate）共用
  // templateFromStats + fitBuiltIntoCanvas：预览与最终创建来自同一构建结果。

  var dataWizardPromise = null;

  function ensureDataWizard() {
    if (global.DataWizard && typeof global.DataWizard.open === 'function') {
      return Promise.resolve(global.DataWizard);
    }
    if (!dataWizardPromise) {
      dataWizardPromise = new Promise(function (resolve, reject) {
        var s = document.createElement('script');
        s.src = 'app/data-wizard.js';
        s.onload = function () {
          if (global.DataWizard && typeof global.DataWizard.open === 'function') {
            resolve(global.DataWizard);
          } else {
            reject(new Error('data-wizard.js 加载后缺少 DataWizard'));
          }
        };
        s.onerror = function () { reject(new Error('无法加载 app/data-wizard.js')); };
        (document.head || document.body).appendChild(s);
      });
    }
    return dataWizardPromise;
  }

  // 画布选择 → effective canvas + 需要额外提交的 apply_journal op。
  // keep：当前画布不动；explicit_preset：用户确认套模板期刊预设；
  // explicit_size：用户输入 W×H。
  function canvasChoiceResult(app, choice, panelCount) {
    var canvas = (app.doc && app.doc.canvas) || { width_mm: 120, height_mm: 90, dpi: 300 };
    var ops = [];
    var effective = canvas;
    if (choice && choice.mode === 'explicit_preset' && choice.preset && choice.preset.id) {
      try {
        var ap = global.FigPresets.applyCanvas(choice.preset.id, app.doc);
        if (ap && ap.op) {
          ops.push(ap.op);
          effective = ap.doc.canvas;
        }
      } catch (e) { /* 保留当前画布并回退缩放 */ }
    } else if (choice && choice.mode === 'explicit_size') {
      var w = Math.max(10, Math.min(2000, Number(choice.width_mm) || 120));
      var hgt = Math.max(10, Math.min(2000, Number(choice.height_mm) || 90));
      var op = { op: 'set_canvas', canvas: { width_mm: w, height_mm: hgt } };
      ops.push(op);
      effective = Object.assign({}, canvas, { width_mm: w, height_mm: hgt });
    }
    if ((!choice || choice.mode === 'keep') && panelCount >= 3 &&
        global.Compose && typeof global.Compose._gridFor === 'function') {
      var grid = global.Compose._gridFor('auto', panelCount);
      var gap = 3;
      var neededW = grid.cols * 60 + gap * (grid.cols - 1) + 10;
      var neededH = grid.rows * 45 + gap * (grid.rows - 1) + 10;
      var width = Math.max(Number(effective.width_mm) || 120, neededW);
      var height = Math.max(Number(effective.height_mm) || 90, neededH);
      if (width !== effective.width_mm || height !== effective.height_mm) {
        effective = Object.assign({}, effective, { width_mm: width, height_mm: height });
        ops.push({ op: 'set_canvas', canvas: { width_mm: width, height_mm: height } });
      }
    }
    return { ops: ops, canvas: effective };
  }

  // G19/G20/G21：由向导 ctx 生成提交用来源记录（在原 provenance 深拷贝上）。
  // sha256/bytes 等原始字节信息不变；value_fingerprint 与写入的 inline 一致；
  // 有修改时加 manual_edits；读取方式非默认时加 parse_options；
  // 没有修改、读取方式默认时与原 provenance 逐键一致。
  function provenanceForCommit(base, ctx) {
    // R4：base 为空（如 G21 复用无 source_info 的图表）→ 不得凭空生成来源记录
    if (!base) return null;
    var prov = JSON.parse(JSON.stringify(base));
    if (ctx && ctx.data) {
      prov.value_fingerprint = tableValueInfo(ctx.data);
    }
    if (ctx && Array.isArray(ctx.edits) && ctx.edits.length) {
      prov.manual_edits = {
        count: ctx.edits.length,
        cells: ctx.edits.map(function (e) {
          return { row: e.row, column: e.column, from: e.from, to: e.to };
        }),
        parsed_value_fingerprint: ctx.parsedData
          ? tableValueInfo(ctx.parsedData) : prov.value_fingerprint
      };
    }
    if (ctx && ctx.parseOptions) {
      prov.parse_options = {
        delimiter: ctx.parseOptions.delimiter,
        number_format: ctx.parseOptions.numberFormat
      };
    }
    return prov;
  }

  function openDataWizard(app, data, filename, recs, provenance, cb, parseInfo, wizardOpts) {
    wizardOpts = wizardOpts || {};
    var appName = baseName(filename);
    function instrumentCharacterization(built, mapping) {
      var flow = wizardOpts.instrumentFlow;
      if (!flow) return;
      var info = flow.techniqueInfo || {};
      var labels = (info.labels && info.labels.en) || [];
      var firstBlock = flow.blocks[0];
      function axisLabel(name, quantity, fallback) {
        var column = firstBlock && firstBlock.columns.filter(function (item) {
          return item.name === name;
        })[0];
        var expectedUnit = (fallback || '').match(/\(([^)]+)\)/);
        if (column && column.quantity === quantity) {
          if (!expectedUnit) return fallback || name;
          if (column.unit && column.unit === expectedUnit[1]) return fallback || name;
        }
        if (column && name) {
          var unit = String(column.unit || '').trim();
          if (unit && unit !== '1' &&
              !(column.quantity === 'mass_to_charge' && unit === 'Th') &&
              !/未验证|[()（）]/.test(unit) &&
              name.indexOf('(' + unit + ')') < 0 && name.indexOf('[' + unit + ']') < 0) {
            return name + ' (' + unit + ')';
          }
          return name;
        }
        return name || fallback || '—';
      }
      var xLabel = axisLabel(mapping && mapping.x, info.default_x, labels[0]);
      var yLabel = axisLabel(mapping && mapping.y, info.default_y, labels[1]);
      if (['cv', 'lsv', 'voltammetry'].indexOf(flow.dataset.technique) >= 0) {
        var params = flow.dataset.acquisition || {};
        var ref = Object.keys(params).filter(function (key) {
          return /reference.*electrode|参比电极/i.test(key);
        })[0];
        if (ref) {
          var refValue = params[ref] && params[ref].value !== undefined
            ? params[ref].value : params[ref];
          var potential = firstBlock.columns.find(function (c) { return mapping && c.name === mapping.x; });
          if (potential && /^potential/.test(potential.quantity)) {
            xLabel = 'Potential vs ' + refValue + (potential.unit ? ' (' + potential.unit + ')' : '');
          }
        }
      }
      var techniqueNames = {
        xps: 'XPS', raman: 'Raman', xrd: 'XRD', ftir: 'FTIR',
        bet: 'BET', uvvis: 'UV-Vis', eds: 'EDS', cv: 'Cyclic voltammetry',
        lsv: 'Linear sweep voltammetry', voltammetry: 'Voltammetry',
        eis: 'EIS Nyquist', gcd: 'Galvanostatic cycling',
        battery_cycle: 'Battery cycling', amperometric: 'Amperometric i-t',
        tga: 'TGA', dsc: 'DSC',
        gcms: 'GC-MS', ms: '质谱 (ESI/MALDI)', online_ms: '在线质谱'
      };
      (built.elements || []).forEach(function (element) {
        if (!element || element.type !== 'chart' || !element.chart) return;
        var chart = element.chart;
        chart.axes = Object.assign({}, chart.axes || {}, {
          xLabel: xLabel,
          yLabel: yLabel
        });
        if (flow.dataset.line_order === 'input') {
          ['x', 'y'].forEach(function (axis) {
            var column = firstBlock.columns.find(function (c) { return mapping && mapping[axis] === c.name; });
            if (column && column.unit) {
              chart.statistics = chart.statistics || {};
              chart.statistics['unit_' + axis] = column.unit;
            }
          });
        }
        chart.characterization = Object.assign({}, chart.characterization || {}, {
          technique: techniqueNames[flow.dataset.technique] || flow.dataset.technique,
          x_reverse: info.x_reversed === true,
          equal_aspect: info.aspect === 'equal',
          x_label: xLabel,
          y_label: yLabel
        });
      });
    }
    function composeInstrumentBuilds(builds, canvas) {
      function shownLabel(label) {
        var value = String(label || "");
        var region = /^([A-Z][a-z]?)(?:\s*)(\d+[spdf])$/i.exec(value);
        if (region) return region[1] + " " + region[2];
        return value.replace(/^Reference\b/i, 'Ref.')
          .replace(/(\d+)\.00\b/g, '$1')
          .replace(/\s*°C\/min to\s*/g, '°C/min → ')
          .replace(/\s*°C\b/g, '°C');
      }
      function labelChart(chart, label) {
        if (!chart || !label) return;
        chart.name = label;
        if (chart.chart) chart.chart.axes = Object.assign({}, chart.chart.axes || {}, {
          title: label
        });
      }
      if (builds.length === 1) {
        labelChart((builds[0].elements || []).filter(function (e) {
          return e && e.type === "chart";
        })[0], shownLabel(builds[0]._instrumentBlockLabel));
        return builds[0];
      }
      var C = global.Compose;
      if (!C || typeof C._buildStructure !== 'function' ||
          typeof C._gridFor !== 'function') {
        fail('组图排版功能未加载，无法把多个仪器区块放到同一画布');
      }
      var charts = builds.map(function (built) {
        return (built.elements || []).filter(function (element) {
          return element && element.type === 'chart';
        })[0];
      });
      if (charts.some(function (chart) { return !chart; })) {
        fail('仪器模板没有生成可组图的 chart 元素');
      }
      var width = Math.max(20, (Number(canvas.width_mm) || 120) - 10);
      var height = Math.max(20, (Number(canvas.height_mm) || 90) - 10);
      var grid = C._gridFor('auto', charts.length);
      var gap = 3;
      var cellW = (width - gap * (grid.cols - 1)) / grid.cols;
      var cellH = (height - gap * (grid.rows - 1)) / grid.rows;
      var sel = charts.map(function (chart, index) {
        return {
          kind: 'current',
          tabId: 'instrument-import',
          tabTitle: '仪器数据',
          el: chart,
          srcDoc: { elements: builds[index].elements, canvas: canvas }
        };
      });
      var structure = C._buildStructure(sel, {
        layout: 'auto',
        width: width,
        x: 5,
        y: 5,
        gap: gap,
        aspect: cellW / cellH
      });
      var panels = structure.elements.filter(function (element) {
        return element && element.type === 'panel' &&
          element.parent_id === structure.rootId;
      });
      builds.forEach(function (built, index) {
        var label = built._instrumentBlockLabel;
        var displayLabel = shownLabel(label);
        var chart = charts[index];
        labelChart(chart, displayLabel);
        var panel = panels[index];
        if (!label || !panel) return;
        panel.name = displayLabel;
        var chartCopy = structure.elements.filter(function (element) {
          return element && element.type === "chart" && element.parent_id === panel.id;
        })[0];
        labelChart(chartCopy, displayLabel);
      });
      return {
        elements: structure.elements,
        warnings: builds.reduce(function (all, built) {
          return all.concat(built.warnings || []);
        }, []),
        effectiveCanvas: canvas,
        _canvasOps: builds[0]._canvasOps || []
      };
    }
    // 预览与最终创建共用同一构建函数：同一 draft 状态 → 同一几何/映射/
    // 有效画布（元素 id 因构建而不同，但提交后即固定进历史）。
    // G19/G20：ctx.data 为生效数据（含单元格修改），缺省回退闭包 data。
    function buildDraftShared(templateId, mapping, canvasChoice, title, ctx) {
      var buildData = (ctx && ctx.data) || data;
      var applicability = templateApplicability(templateId);
      if (!applicability.ok) fail('模板不可应用：' + applicability.errors.join('；'));
      var panelCount = ctx && ctx.instrumentMode === 'each' &&
        Array.isArray(ctx.instrumentSelection) ? ctx.instrumentSelection.length : 0;
      var canvasRes = canvasChoiceResult(app, canvasChoice, panelCount);
      var opts = {
        journal_id: null, // 画布选择独立处理；模板默认仅在用户确认后生效
        palette_id: null,
        title: title || undefined,
        // H1：按目标画布直接排版（fitBuiltIntoCanvas 保留作兜底，不再缩放）
        canvas_fill: ctx && ctx.canvasFill,
        canvas: { width_mm: canvasRes.canvas.width_mm, height_mm: canvasRes.canvas.height_mm }
      };
      if (mapping && Object.keys(mapping).length) opts.mapping = mapping;
      // R4-HB：向导右轴选择 → opts.axes.y2（预览与提交共用同一 ctx）
      if (ctx && ctx.axesExtra && typeof ctx.axesExtra === 'object') {
        opts.axes = ctx.axesExtra;
      }
      var built = global.FigPresets.templateFromStats(templateId, buildData, opts);
      if (opts.canvas_fill == null) fitBuiltIntoCanvas(built, canvasRes.canvas);
      instrumentCharacterization(built, mapping);
      if (provenance && provenance.reader === 'spectrum_text') {
        // Match the committed chart even if the acquired x values reverse direction.
        attachSourceInfo(built.elements, provenance);
      }
      var flow = wizardOpts.instrumentFlow;
      if (flow && flow.dataset.line_order === 'input' && ctx && ctx.instrumentMode === 'overlay' &&
          ctx.instrumentSelection && ctx.instrumentSelection.length > 1) {
        // Check the preview as well as the commit, before any new tab is opened.
        (built.elements || []).forEach(function (el) {
          var spec = el.chart;
          if (!spec || (spec.chartType !== 'line' && spec.chartType !== 'line_multi')) return;
          global.FigData.linePathOrder(Object.assign({}, spec, {
            data: { source_info: { line_order: 'input', scan_mapping: { group: 'Block' } } }
          }));
        });
      }
      built.effectiveCanvas = canvasRes.canvas;
      built._canvasOps = canvasRes.ops;
      return built;
    }
    function openWith(DW) {
      var parseCfg = null;
      if (parseInfo && parseInfo.rawText) {
        parseCfg = {
          options: { delimiter: 'auto', numberFormat: 'plain' },
          reparse: function (options) {
            return reparseDelimitedText(parseInfo.rawText, options, parseInfo.header);
          },
          detectedDelimiter: parseInfo.detectedDelimiter || null,
          hint: parseInfo.sniff || null
        };
      }
      var handle = DW.open({
        filename: filename,
        data: data,
        // R7：第 2 步模板列表给全量可用模板（按分数排序，徽标区分
        // 推荐/可用/不适合）；recs 仍保留给回退推荐对话框。
        recommendations: wizardOpts.instrumentFlow
          ? wizardOpts.instrumentFlow.recommendations : (function () {
          try {
            var st = global.FigData.columnStats(data);
            var big = recommendList(st, { n: WIZARD_RECOMMEND_N }, provenance);
            if (big.length) return big;
          } catch (e) { /* 回退 recs */ }
          return recs;
        })(),
        appName: appName,
        sourceInfo: provenance || null,
        currentCanvas: (app.doc && app.doc.canvas) || { width_mm: 120, height_mm: 90, dpi: 300 },
        buildDraft: buildDraftShared,
        parse: parseCfg,
        recommend: function (d) {
          if (wizardOpts.instrumentFlow) {
            return wizardOpts.instrumentFlow.recommendations;
          }
          try {
            var st = global.FigData.columnStats(d);
            return recommendList(st, { n: WIZARD_RECOMMEND_N }, provenance);
          } catch (e) { return recs; }
        },
        allowCellEdit: wizardOpts.allowCellEdit !== false,
        instrumentFlow: wizardOpts.instrumentFlow || null,
        defaultMapping: wizardOpts.defaultMapping || null,
        canPlaceNewTab: !!(global.Tabs && typeof Tabs.available === "function" &&
          Tabs.available() && app.doc && Array.isArray(app.doc.elements) &&
          app.doc.elements.length > 0),
        reuseNote: wizardOpts.reuseNote || null,
        skipMemory: wizardOpts.skipMemory === true,
        modalTitle: wizardOpts.modalTitle || null,
        onCreate: function (templateId, mapping, canvasChoice, title, ctx) {
          return Promise.resolve().then(function () {
            // 与预览共用同一 buildDraft：提交的就是预览看到的构建结果
            // （元素、几何、映射、有效画布一致；同一 draft 状态确定性重建）。
            var buildResult;
            var commitProv;
            var ops;
            if (wizardOpts.instrumentFlow) {
              var flow = wizardOpts.instrumentFlow;
              var selectedIds = ctx.instrumentSelection || flow.blocks.map(function (block) {
                return block.id;
              });
              var selectedBlocks = flow.blocks.filter(function (block) {
                return selectedIds.indexOf(block.id) >= 0;
              });
              if (!selectedBlocks.length) fail('请至少选择一个仪器数据区块');
              if (ctx.instrumentMode === 'each') {
                var blockBuilds = selectedBlocks.map(function (block) {
                  var blockMapping = {};
                  Object.keys(mapping || {}).forEach(function (key) {
                    var value = mapping[key];
                    if (Array.isArray(value)) {
                      var valid = value.filter(function (name) {
                        return block.data.columns.indexOf(name) >= 0;
                      });
                      if (valid.length) blockMapping[key] = valid;
                    } else if (value == null || block.data.columns.indexOf(value) >= 0) {
                      blockMapping[key] = value;
                    }
                  });
                  if (!blockMapping.x || !blockMapping.y) {
                    blockMapping = flow.mappingFor('each', [block]);
                  }
                  var blockCtx = Object.assign({}, ctx, {
                    data: block.data,
                    parsedData: block.data,
                    edits: [],
                    axesExtra: null
                  });
                  var built = buildDraftShared(templateId, blockMapping, canvasChoice,
                    title ? title + ' · ' + block.label : block.label, blockCtx);
                  built._instrumentBlockLabel = block.label;
                  (built.elements || []).forEach(function (element) {
                    if (element && element.type === 'chart' && element.chart) {
                      element.name = block.label;
                    }
                  });
                  var blockProv = JSON.parse(JSON.stringify(flow.sourceInfo));
                  blockProv.blocks = [{ id: block.id, label: block.label }];
                  blockProv.block_id = block.id;
                  blockProv.block_label = block.label;
                  var blockElements = xpsElementsForCommit(flow, ctx.confirmedElements);
                  if (blockElements) blockProv.elements = blockElements;
                  attachSourceInfo(built.elements, provenanceForCommit(blockProv, blockCtx));
                  return built;
                });
                var canvas = blockBuilds[0].effectiveCanvas;
                buildResult = composeInstrumentBuilds(blockBuilds, canvas);
                commitProv = flow.sourceInfo;
                ops = (buildResult._canvasOps || []).concat(
                  buildTableOps(buildResult, filename, templateId, null, wizardOpts.notePrefix));
              } else {
                buildResult = buildDraftShared(templateId, mapping, canvasChoice, title, ctx);
                commitProv = provenanceForCommit(flow.sourceInfo, ctx);
                if (commitProv.scan_mapping) {
                  commitProv.blocks = selectedBlocks.map(function (b) { return { id: b.id, label: b.label }; });
                  if (selectedBlocks.length > 1) commitProv.scan_mapping.group = 'Block';
                }
                var confirmedElements = xpsElementsForCommit(flow, ctx.confirmedElements);
                if (confirmedElements) commitProv.elements = confirmedElements;
                attachSourceInfo(buildResult.elements, commitProv);
                ops = (buildResult._canvasOps || []).concat(
                  buildTableOps(buildResult, filename, templateId, null, wizardOpts.notePrefix));
              }
            } else {
              buildResult = buildDraftShared(templateId, mapping, canvasChoice, title, ctx);
              commitProv = provenanceForCommit(provenance, ctx);
              ops = (buildResult._canvasOps || []).concat(
                buildTableOps(buildResult, filename, templateId, commitProv, wizardOpts.notePrefix));
            }
            var label = wizardOpts.historyLabel || ('导入数据：' + filename);
            // R3 #5：向导选择「新建画布标签页」→ 先开新标签（空文档、
            // 按向导所选画布尺寸），再把图表作为一笔历史提交进去。
            if (ctx && ctx.placeIn === 'new-tab' &&
                global.Tabs && typeof Tabs.newTab === 'function' &&
                typeof global.FigDoc !== 'undefined' && global.FigDoc.create) {
              var ec = buildResult.effectiveCanvas || {};
              var curDoc = app.doc || {};
              var curCanvas = curDoc.canvas || {};
              // 标签标题取导入文件名（去扩展名）；没有重命名 op，
              // 只能在创建时写入 doc.title。
              var fileStem = String(filename || '').split(/[\\/]/).pop()
                .replace(/\.[^.]+$/, '').trim();
              var fresh = global.FigDoc.create({
                app: 'figure-app', app_version: '1.0',
                width_mm: ec.width_mm != null ? ec.width_mm : (curCanvas.width_mm || 120),
                height_mm: ec.height_mm != null ? ec.height_mm : (curCanvas.height_mm || 90),
                dpi: ec.dpi != null ? ec.dpi : (curCanvas.dpi || 300),
                background: curCanvas.background || 'white',
                title: fileStem || '数据画布'
              });
              return Tabs.newTab(fresh).then(function (j) {
                if (!j) return false; // 冲突/失败：向导保持打开
                ops = ops.concat(global.StyleGallery ? global.StyleGallery.defaultStyleOpsForOps(ops) : []);
                // R7：模板 overrides 在默认风格之后再套（见 templates.js）
                ops = ops.concat(templateOverrideOpsFor(templateId, buildResult));
                return app.commit(ops, { label: label, source: 'import' })
                  .then(function (res) { return finishCreate(res, buildResult, commitProv, templateId); });
              });
            }
            ops = ops.concat(global.StyleGallery ? global.StyleGallery.defaultStyleOpsForOps(ops) : []);
            ops = ops.concat(templateOverrideOpsFor(templateId, buildResult));
            return app.commit(ops, { label: label, source: 'import' })
              .then(function (res) { return finishCreate(res, buildResult, commitProv, templateId); });
          }).catch(function (err) {
            toastError('导入失败：' + err.message);
            if (cb) cb(err);
            return false;
          });
        }
      });
      function finishCreate(res, buildResult, commitProv, templateId) {
        if (!res || !res.applied) {
          if (cb) cb(new Error('操作未应用'));
          return false;
        }
        var ids = buildResult.elements.map(function (el) { return el.id; });
        (buildResult.warnings || []).forEach(function (w) { toast(w, { type: 'info' }); });
        toast(wizardOpts.successToast ||
          ('已导入 ' + filename + '，生成了「' + (templateNameOf(templateId) || '所选模板') + '」'),
          { type: 'success' });
        try {
          if (typeof app.select === 'function') app.select(ids);
        } catch (e) { /* selection is cosmetic */ }
        if (cb) cb(null, { template_id: templateId, element_ids: ids,
          source_info: commitProv, warnings: buildResult.warnings || [] });
        if (global.MsWorkbench) setTimeout(function () { global.MsWorkbench.offer(commitProv); }, 0);
        return true;
      }
      return handle;
    }
    // DataWizard 已加载时同步打开（浏览器 index.html 预载 / 测试 require）。
    // 未加载时：真实浏览器（script onload 可用）动态加载；headless/受限
    // 环境不等待永不触发的 onload，直接回退旧推荐对话框保持可用。
    if (global.DataWizard && typeof global.DataWizard.open === 'function') {
      return openWith(global.DataWizard);
    }
    function canDynamicLoad() {
      try {
        return typeof document === 'object' && !!document.head &&
          typeof document.createElement === 'function' &&
          'onload' in document.createElement('script');
      } catch (e) { return false; }
    }
    if (canDynamicLoad()) {
      ensureDataWizard().then(openWith).catch(fallbackToLegacy);
      return null;
    }
    fallbackToLegacy(new Error('当前环境不支持动态脚本加载'));
    return null;

    function fallbackToLegacy(err) {
      // data-wizard.js 不可用（如脱离服务的静态页）：回退旧推荐对话框
      toast('数据映射向导不可用（' + (err && err.message || '加载失败') +
        '），回退到简单模板选择', { type: 'info' });
      recommendDialog(filename, recs, function (templateId, title) {
        return legacyCreateFromTemplate(app, data, filename, templateId, title, provenance, cb);
      });
    }
  }

  // 旧路径（无向导）：沿用既有「空文档自动套期刊 + 缩放」行为。
  function legacyCreateFromTemplate(app, data, filename, templateId, title, provenance, cb) {
    var built;
    try {
      var applicability = templateApplicability(templateId);
      if (!applicability.ok) fail('模板不可应用：' + applicability.errors.join('；'));
      built = global.FigPresets.templateFromStats(templateId, data, {
        journal_id: null,
        palette_id: null,
        title: title || undefined
      });
    } catch (err) {
      toastError('生成模板失败：' + err.message);
      if (cb) cb(err);
      return Promise.resolve(false);
    }
    var ops = [];
    var tpl = null;
    try {
      tpl = global.FigPresets.template(templateId);
    } catch (e) { /* template lookup is optional */ }
    var canvas = (app.doc && app.doc.canvas) || { width_mm: 120, height_mm: 90 };
    var emptyDoc = !(app.doc && app.doc.elements && app.doc.elements.length);
    var journalId = tpl && tpl.journal_default;
    if (emptyDoc && journalId && !canvas.journal_preset_id) {
      try {
        var ap = global.FigPresets.applyCanvas(journalId, app.doc);
        if (ap && ap.op) {
          ops.push(ap.op);
          canvas = ap.doc.canvas;
        }
      } catch (e) { /* keep the current canvas and fall back to scaling */ }
    }
    fitBuiltIntoCanvas(built, canvas);
    ops = ops.concat(buildTableOps(built, filename, templateId, provenance));
    ops = ops.concat(global.StyleGallery ? global.StyleGallery.defaultStyleOpsForOps(ops) : []);
    // R7：模板 overrides 在默认风格之后再套（见 templates.js）
    ops = ops.concat(templateOverrideOpsFor(templateId, built));
    return Promise.resolve().then(function () {
      return app.commit(ops, { label: '导入数据：' + filename, source: 'import' });
    }).then(function (res) {
      if (!res || !res.applied) {
        if (cb) cb(new Error('操作未应用'));
        return false;
      }
      var ids = built.elements.map(function (el) { return el.id; });
      (built.warnings || []).forEach(function (w) { toast(w, { type: 'info' }); });
      toast('已导入 ' + filename + '，生成了「' + (templateNameOf(templateId) || '所选模板') + '」', { type: 'success' });
      try {
        if (typeof app.select === 'function') app.select(ids);
      } catch (e) { /* selection is cosmetic */ }
      if (cb) cb(null, { template_id: templateId, element_ids: ids,
        source_info: provenance || null, warnings: built.warnings || [] });
      return true;
    }).catch(function (err) {
      toastError('导入失败：' + err.message);
      if (cb) cb(err);
      return false;
    });
  }

  function applyParsedDataTable(data, filename, cb, provenance, parseInfo, wizardOpts) {
    var app = requireApp();
    var stats, recs;
    try {
      stats = global.FigData.columnStats(data);
      recs = recommendList(stats, null, provenance);
    } catch (err) {
      toastError('解析数据失败：' + err.message);
      if (cb) cb(err);
      return;
    }
    if (!recs.length) {
      toastError('没有可推荐的模板');
      if (cb) cb(new Error('没有可推荐的模板'));
      return;
    }
    openDataWizard(app, data, filename, recs, provenance, cb, parseInfo, wizardOpts);
  }

  // The workbench, MCP and two-panel reader share the same byte-level parser.
  // Only explicitly identified tables can use the generic delimiter controls.
  function applyTxt(bytes, filename, cb) {
    setReadingStatus(filename, true);
    return global.fetch('/api/import-txt', {
      method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: bytes
    }).then(function (res) {
      return res.json().then(function (result) {
        if (!res.ok || !result.ok) throw new Error(result.error || 'TXT 解析失败');
        if (result.kind === 'table') {
          var text = new global.TextDecoder('utf-8', { fatal: true }).decode(bytes);
          if (result.skip_lines) text = text.split(/\r\n?|\n/).slice(result.skip_lines).join('\n');
          return applyDataTable(text, filename, cb, bytes, result);
        }
        if (result.kind !== 'spectrum' || !result.data) throw new Error('TXT 解析结果不完整');
        var source = sourceInfoForTable(result.data, filename, bytes);
        source.headers = result.headers;
        source.reader = 'spectrum_text';
        source.line_order = 'input';
        return applyParsedDataTable(result.data, filename, cb, source, null, {
          skipMemory: true,
          reuseNote: '已读取 ' + result.data.rows.length + ' 个双列数据点，保留 ' +
            result.headers.length + ' 行注释或表头。请核对横纵轴含义和单位。'
        });
      });
    }).finally(function () { setReadingStatus(filename, false); });
  }

  function applyDataTable(text, filename, cb, rawBytes, txtTable) {
    if (extOf(filename) === 'txt' && !txtTable) {
      return applyTxt(rawBytes || utf8Bytes(text), filename, cb);
    }
    var data, provenance, parseInfo = null;
    try {
      if (isDelimitedTextFile(filename)) {
        var parsedText = reparseDelimitedText(text, null, txtTable && txtTable.header);
        data = parsedText.data;
        parseInfo = {
          rawText: text,
          header: txtTable && txtTable.header,
          sniff: parsedText.hint,
          detectedDelimiter: parsedText.detectedDelimiter ||
            (parsedText.hint && parsedText.hint.delimiter) || null
        };
      } else {
        data = parseTable(text, filename);
      }
      provenance = sourceInfoForTable(data, filename, rawBytes || null, null, text);
      if (txtTable) {
        provenance.headers = txtTable.headers;
        provenance.has_header = txtTable.header;
      }
    } catch (err) {
      toastError('解析数据失败：' + err.message);
      if (cb) cb(err);
      return;
    }
    return applyParsedDataTable(data, filename, cb, provenance, parseInfo);
  }

  function instrumentTables(result) {
    var summaryBlocks = result.dataset.blocks || [];
    var sourceTable = result.table;
    if (!summaryBlocks.length || !sourceTable ||
        !Array.isArray(sourceTable.columns) || !Array.isArray(sourceTable.rows)) {
      throw new Error('仪器数据没有可预览的数据块');
    }
    var long = summaryBlocks.length > 1 && sourceTable.columns[0] === 'Block';
    var rowOffset = 0;
    return summaryBlocks.map(function (block) {
      var names = block.columns.map(function (column) { return column.name; });
      var blockRows = sourceTable.rows.slice(rowOffset, rowOffset + block.row_count);
      rowOffset += block.row_count;
      var rows = long ? blockRows.map(function (row) {
        return names.map(function (name) {
          var index = sourceTable.columns.indexOf(name);
          return index >= 0 ? row[index] : null;
        });
      }) : blockRows;
      var columns = block.columns;
      if (result.dataset.technique === 'xps') {
        var kinetic = columns.findIndex(function (column) {
          return column.role === 'x' && /kinetic|\bke\b/i.test(column.quantity + ' ' + column.name);
        });
        if (kinetic >= 0) {
          var sourceEnergy = (result.dataset.acquisition || {}).source_energy;
          sourceEnergy = Number(sourceEnergy && typeof sourceEnergy === 'object' ? sourceEnergy.value : sourceEnergy);
          if (!isFinite(sourceEnergy) || sourceEnergy <= 0) throw new Error('动能轴转换为结合能需要 X 射线源能量');
          names = names.concat('Binding Energy (eV)');
          columns = columns.map(function (column, index) {
            return index === kinetic ? Object.assign({}, column, { role: 'aux' }) : column;
          }).concat({ name: 'Binding Energy (eV)', quantity: 'binding_energy', unit: 'eV', role: 'x' });
          rows = rows.map(function (row) { return row.concat(sourceEnergy - Number(row[kinetic])); });
        }
      }
      return {
        id: block.id,
        label: block.label,
        columns: columns,
        data: { columns: names, rows: rows }
      };
    });
  }

  function instrumentSourceInfo(dataset, blocks) {
    var instrument = {
      format_id: dataset.format_id,
      reader_version: dataset.reader_version,
      technique: dataset.technique
    };
    ['vendor', 'model', 'software'].forEach(function (key) {
      if (dataset.instrument && dataset.instrument[key] != null) {
        instrument[key] = dataset.instrument[key];
      }
    });
    var out = {
      file_name: dataset.source.file_name,
      sha256: dataset.source.sha256,
      size: dataset.source.size,
      instrument: instrument,
      acquisition: dataset.acquisition || {},
      blocks: blocks.map(function (block) {
        return { id: block.id, label: block.label };
      })
    };
    if (dataset.line_order === 'input') {
      out.line_order = 'input';
      var axes = {};
      out.warnings = dataset.warnings || [];
      out.column_units = {};
      blocks[0].columns.forEach(function (column) {
        if (column.unit) out.column_units[column.name] = column.unit;
        if (column.role === 'x' || column.role === 'y') axes[column.role] = column.name;
      });
      if (axes.x && axes.y) out.scan_mapping = axes;
    }
    if (blocks.length === 1) {
      out.block_id = blocks[0].id;
      out.block_label = blocks[0].label;
    }
    return out;
  }

  function xpsElementsForCommit(flow, confirmed) {
    var detection = flow.elements;
    if (!detection || detection.schema !== 'xps-elements/1') return null;
    var table = global.FigPresets &&
      typeof FigPresets.xpsElementLines === 'function'
      ? FigPresets.xpsElementLines() : null;
    var detected = (detection.elements || []).map(function (item) {
      return { symbol: item.symbol, confidence: item.confidence,
        auto_checked: item.auto_checked === true };
    });
    var automatic = detected.filter(function (item) {
      return item.auto_checked;
    }).map(function (item) { return item.symbol; });
    confirmed = Array.from(new Set(confirmed || []));
    var categories = {};
    confirmed.forEach(function (symbol) {
      var found = (detection.elements || []).find(function (item) {
        return item.symbol === symbol;
      });
      var record = table && table.elements && table.elements[symbol];
      var category = (found && found.category) || (record && record.category);
      if (category) categories[symbol] = category;
    });
    return {
      schema: detection.schema,
      detected: detected,
      confirmed: confirmed,
      added: confirmed.filter(function (symbol) { return automatic.indexOf(symbol) < 0; }),
      removed: automatic.filter(function (symbol) { return confirmed.indexOf(symbol) < 0; }),
      categories: categories,
      charge_shift_eV: detection.charge_shift_eV,
      survey_block: detection.survey_block
    };
  }

  function makeInstrumentFlow(dataset, detection, blocks, elements, drift) {
    var info = dataset.technique_info || {};
    var defaultSelection = blocks.map(function (block) { return block.id; });
    if (dataset.format_id === 'bruker_opus') {
      var processed = blocks.filter(function (block) {
        return block.columns.some(function (column) {
          return column.quantity === 'absorbance' || column.quantity === 'transmittance';
        });
      });
      var primary = processed.filter(function (block) {
        return /sample/i.test(block.label || '');
      })[0] || processed[0] ||
        blocks.filter(function (block) {
          return /sample/i.test(block.label || '') &&
            /single channel/i.test(block.label || '');
        })[0] || blocks[0];
      defaultSelection = primary ? [primary.id] : [];
    }
    var betBranchBlocks = dataset.technique === 'bet' && blocks.length > 1 &&
      blocks.some(function (block) { return /adsorp/i.test(block.label || ''); }) &&
      blocks.some(function (block) { return /desorp/i.test(block.label || ''); });
    function betBranches(block) {
      return (block.columns || []).filter(function (column) {
        return column.role === 'y' && /adsorp|desorp/i.test(column.quantity + ' ' + column.name);
      });
    }
    var betWideBranches = dataset.technique === 'bet' &&
      blocks.some(function (block) { return betBranches(block).length > 1; });
    var defaultMode = blocks.length > 12 ? 'overlay' :
      (dataset.technique === 'xps' ? 'each' :
      (betBranchBlocks || ['cv', 'lsv', 'voltammetry', 'eis', 'battery_cycle'].indexOf(dataset.technique) >= 0
        ? 'overlay' : 'each'));
    var plainScan = dataset.line_order === 'input' && dataset.technique !== 'cv';
    if (plainScan) defaultMode = blocks.length > 1 ? 'overlay' : 'each';
    function columnFor(block, quantity, role) {
      var match = block.columns.filter(function (column) {
        return (quantity && column.quantity === quantity) || column.role === role;
      })[0];
      return match ? match.name : null;
    }
    function negativeImaginary(block) {
      return block.columns.filter(function (column) {
        return column.quantity === 'minus_z_imag';
      })[0];
    }
    function rawImaginary(block) {
      return block.columns.filter(function (column) {
        return column.quantity === 'z_imag' ||
          /z\s*imag|im\s*\(\s*z|imaginary\s*\(?z/i.test(column.name || '');
      })[0];
    }
    function negativeImaginaryName(column) {
      return '−Z″ (' + (column.unit || 'Ω') + ')';
    }
    function prepared(block) {
      if (dataset.technique !== 'eis' || negativeImaginary(block)) return block;
      var source = rawImaginary(block);
      if (!source) return block;
      var index = block.data.columns.indexOf(source.name);
      var name = negativeImaginaryName(source);
      return Object.assign({}, block, {
        columns: block.columns.concat([{
          name: name, quantity: 'minus_z_imag', unit: source.unit, role: 'y'
        }]),
        data: {
          columns: block.data.columns.concat(name),
          rows: block.data.rows.map(function (row) {
            return row.concat(typeof row[index] === 'number' ? -row[index] : null);
          })
        }
      });
    }
    function mappingFor(mode, selected) {
      var block = prepared(selected[0]);
      var mapping = {
        x: columnFor(block, info.default_x, 'x'),
        y: columnFor(block, info.default_y, 'y')
      };
      if (['tga', 'dsc'].indexOf(dataset.technique) >= 0) {
        var mass = columnFor(block, 'mass_percent', null);
        var heatFlow = columnFor(block, 'heat_flow', null);
        if (mass && heatFlow) mapping.y = mass;
      }
      if (dataset.technique === 'eis') {
        var nyquist = negativeImaginary(block);
        var rawImaginaryValue = rawImaginary(block);
        if (nyquist) mapping.y = nyquist.name;
        else if (rawImaginaryValue) mapping.y = negativeImaginaryName(rawImaginaryValue);
      }
      if (dataset.technique === 'battery_cycle') {
        var dischargeCapacity = block.columns.filter(function (column) {
          return /discharge.*capacity|capacity.*discharge/i.test(
            column.quantity + ' ' + column.name);
        })[0];
        var capacity = block.columns.filter(function (column) {
          return /capacity/i.test(column.quantity + ' ' + column.name);
        })[0];
        if (dischargeCapacity || capacity) {
          mapping.x = (dischargeCapacity || capacity).name;
        }
      }
      if (mode === 'overlay') mapping.group = 'Block';
      if (dataset.technique === 'bet') {
        var branches = betBranches(block);
        if (branches.length > 1) {
          mapping.ys = branches.map(function (column) { return column.name; });
          mapping.y = mapping.ys[0];
          delete mapping.group;
        } else {
          var branch = block.columns.filter(function (column) {
            return column.role === 'group' || /branch|adsorption.?desorption|adsorption.?desorption/i.test(
              column.quantity + ' ' + column.name);
          })[0];
          if (branch) mapping.group = branch.name;
          else if (mode === 'overlay' && selected.length > 1) mapping.group = 'Block';
          else delete mapping.group;
        }
      }
      if (dataset.technique === 'battery_cycle' && selected.length === 1) {
        var cycle = block.columns.filter(function (column) {
          return column.quantity === 'cycle_index' || /cycle/i.test(column.name || '');
        })[0];
        if (cycle) mapping.group = cycle.name;
      }
      var dtg = block.columns.filter(function (column) {
        return /dtg|derivative|mass_loss_rate/i.test(
          column.quantity + ' ' + column.name);
      })[0];
      if (dataset.technique === 'tga' && dtg && mapping.y) {
        mapping.ys = [mapping.y, dtg.name];
      }
      return mapping;
    }
    function dataFor(mode, selected) {
      if (mode === 'each') {
        var only = prepared(selected[0]);
        return only.data;
      }
      selected = selected.map(prepared);
      var columns = ['Block'];
      selected.forEach(function (block) {
        block.data.columns.forEach(function (name) {
          if (columns.indexOf(name) < 0) columns.push(name);
        });
      });
      var rows = [];
      selected.forEach(function (block) {
        var indexes = block.data.columns.map(function (name) { return columns.indexOf(name); });
        block.data.rows.forEach(function (row) {
          var combined = new Array(columns.length).fill(null);
          combined[0] = block.label;
          row.forEach(function (value, index) { combined[indexes[index]] = value; });
          rows.push(combined);
        });
      });
      return { columns: columns, rows: rows };
    }
    var templateIds = (info.templates || []).slice();
    if (plainScan) templateIds = [defaultMode === 'overlay' ? 'tpl-line-multi' : 'tpl-line'];
    if (dataset.technique === 'bet' && !betBranchBlocks && !betWideBranches) {
      var lineTemplate = templateIds.indexOf('tpl-line');
      if (lineTemplate > 0) {
        templateIds.splice(lineTemplate, 1);
        templateIds.unshift('tpl-line');
      }
    }
    var recommendations = templateIds.map(function (id, index) {
      var provenance = null;
      try {
        if (global.FigPresets && typeof FigPresets.templateProvenance === 'function') {
          provenance = FigPresets.templateProvenance(FigPresets.template(id));
        }
      } catch (e) { provenance = null; }
      return { template_id: id, score: Math.max(1, 100 - index),
        reasons: ['按仪器数据推荐（文件格式与检出技术）'], provenance: provenance };
    });
    var sourceInfo = instrumentSourceInfo(dataset, blocks);
    if (dataset.technique === 'xps') sourceInfo.import_batch_id = global.FigDoc.uid('xps-import');
    if (dataset.technique === 'xps' && (dataset.blocks || []).some(function (block) {
      return block.columns.some(function (column) { return column.role === 'x' && /kinetic|\bke\b/i.test(column.quantity + ' ' + column.name); });
    })) sourceInfo.instrument.energy_conversion = { formula: 'BE = source_energy - KE', source_energy: dataset.acquisition.source_energy };
    if (drift) sourceInfo.xps_drift = drift;
    if (dataset.technique === 'eis' && blocks.some(function (block) {
      return !negativeImaginary(block) && !!rawImaginary(block);
    })) {
      sourceInfo.instrument = sourceInfo.instrument || {};
      sourceInfo.instrument.derived_columns = [{
        name: negativeImaginaryName(rawImaginary(blocks.filter(rawImaginary)[0])),
        derived_from: rawImaginary(blocks.filter(rawImaginary)[0]).name,
        operation: "negate"
      }];
    }
    return {
      dataset: dataset,
      detection: detection || [],
      elements: elements || null,
      drift: drift || null,
      blocks: blocks,
      techniqueInfo: info,
      defaultMode: defaultMode,
      defaultSelection: defaultSelection,
      largeBlockNote: blocks.length > 12
        ? '区块超过 12 个，已默认叠加以避免生成无法导出的密集面板；可在此步改为逐区块。' : null,
      recommendations: recommendations,
      dataFor: dataFor,
      mappingFor: mappingFor,
      sourceInfo: sourceInfo
    };
  }

  function openInstrumentFile(file, detection, cb) {
    setReadingStatus(file.name, true);
    return postInstrumentOpen(file, detection.format_id).then(function (result) {
      var blocks = instrumentTables(result);
      var flow = makeInstrumentFlow(
        result.dataset, result.detection || [detection], blocks, result.elements, result.drift);
      if (global.MsWorkbench) global.MsWorkbench.attach(flow, result.dataset);
      if (result.dataset.technique === 'gcms') {
        // One file is one run; TIC/BPC blocks are not separate temperatures.
        flow.defaultMode = 'each';
        var tic = blocks.find(function (block) { return /^tic$/i.test(block.id); }) || blocks[0];
        flow.defaultSelection = tic ? [tic.id] : [];
        flow.recommendations = [{ template_id: 'tpl-line', score: 100,
          name: 'GC-MS TIC / BPC 色谱（单运行）',
          reasons: ['每个色谱区块一张曲线图；多运行比较请到质谱工作台添加运行'],
          provenance: {
            kind: 'gcms_instrument_library',
            label: 'GC-MS 仪器读取 + 内置 MassBank EI 候选库',
            origin: 'TIC / BPC 由当前仪器文件直接解析；EI 质谱候选检索可用内置 MassBank 2026.11 EI 子集（逐条保留 DB#、License 与来源页面）。',
            note: '图表版式依据内置模板规则；谱库匹配结果只是候选。',
            caveat: '谱库得分不是鉴定概率，也不等同于 NIST Match Factor / SI；需核对 EI 能量、仪器条件、保留指数与标准品。',
            sources: [],
            library: { id: 'massbank-ei-open', name: 'MassBank EI 开放子集', version: 'MassBank 2026.11',
              records: 1964, license: 'CC BY 4.0 / CC BY-SA 4.0', source_url: 'https://massbank.eu/MassBank/',
              note: 'MassBank 2026.11 EI 子集；全 EI 子集含 CC BY-NC-SA 记录（仅非商业），可在质谱工作台选择。' }
          } }];
      }
      if (!flow.recommendations.length) {
        throw new Error('该技术没有可用的图表模板');
      }
      var selectedIds = flow.defaultSelection || blocks.map(function (block) { return block.id; });
      var selected = blocks.filter(function (block) { return selectedIds.indexOf(block.id) >= 0; });
      var data = flow.dataFor(flow.defaultMode, selected);
      var mapping = flow.mappingFor(flow.defaultMode, selected);
      return applyParsedDataTable(data, file.name, cb, flow.sourceInfo, null, {
        instrumentFlow: flow,
        defaultMapping: mapping,
        allowCellEdit: false,
        skipMemory: true
      });
    }).catch(function (err) {
      toastError(err.message);
      if (cb) cb(err);
      return null;
    }).then(function (value) {
      setReadingStatus(file.name, false);
      return value;
    });
  }

  function legacyTableImport(file, cb) {
    if (isSpreadsheetFile(file)) return applySpreadsheetFile(file, cb);
    return applyDataFile(file, cb);
  }

  function routeInstrumentOrTable(file, cb) {
    var type = String(file && file.type || '').toLowerCase();
    var ext = extOf(file && file.name);
    if (ext !== 'txt' && (['tsv', 'json'].indexOf(ext) >= 0 ||
        type === 'application/json' ||
        type === 'text/tab-separated-values')) {
      return applyDataFile(file, cb);
    }
    return postInstrumentDetect(file).then(function (result) {
      var candidate = result.candidates && result.candidates[0];
      if (candidate && candidate.supported === true) {
        return openInstrumentFile(file, candidate, cb);
      }
      if (isSpreadsheetFile(file) || extOf(file && file.name) === 'txt' ||
          extOf(file && file.name) === 'csv' || type === 'text/csv' ||
          String(file && file.type || '').toLowerCase() === 'text/plain') {
        return legacyTableImport(file, cb);
      }
      var tried = (result.tried || []).join('、') || '已支持的仪器格式';
      var detail = candidate
        ? '；候选 ' + candidate.format_id + ' 尚无可用 reader'
        : '';
      var error = new Error('无法识别为已支持的仪器格式：' + file.name +
        '；已尝试 ' + tried + detail);
      toastError(error.message);
      if (cb) cb(error);
      return null;
    }).catch(function (err) {
      if (ext !== 'txt' && (isSpreadsheetFile(file) ||
          ext === 'csv' || type === 'text/csv' || type === 'text/plain')) {
        return legacyTableImport(file, cb);
      }
      toastError(err.message);
      if (cb) cb(err);
      return null;
    });
  }

  // 大文件解析是同步长任务：先在状态栏显示「正在读取…」并让出一帧，
  // 让 UI 先画出反馈再进入 parseCSV/columnStats。
  function yieldFrame() {
    return new Promise(function (resolve) {
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(function () { resolve(); });
      } else {
        setTimeout(resolve, 0);
      }
    });
  }

  function setReadingStatus(fileName, on) {
    var st = (typeof document !== 'undefined') && document.getElementById
      ? document.getElementById('status-text') : null;
    if (!st) return null;
    if (on) {
      if (!st.getAttribute('data-prev-text')) {
        st.setAttribute('data-prev-text', st.textContent || '');
      }
      st.textContent = '正在读取 ' + fileName + '…';
    } else {
      var prev = st.getAttribute('data-prev-text');
      st.textContent = (prev === null || prev === '') ? '就绪' : prev;
      st.removeAttribute('data-prev-text');
    }
    return st;
  }

  var LARGE_TABLE_TEXT = 1000000; // ~1MB 文本视为大文件

  function applyDataFile(file, cb) {
    requireApp();
    return readArrayBuffer(file).then(function (buffer) {
      var bytes = new Uint8Array(buffer);
      if (extOf(file.name) === 'txt') return applyTxt(bytes, file.name, cb);
      if (typeof global.TextDecoder !== 'function') throw new Error('当前环境缺少 UTF-8 TextDecoder');
      var text = new global.TextDecoder('utf-8').decode(bytes);
      if (text.length > LARGE_TABLE_TEXT) {
        setReadingStatus(file.name, true);
        return yieldFrame().then(function () {
          try {
            return applyDataTable(text, file.name, cb, bytes);
          } finally {
            // 向导打开是同步 DOM；延迟一拍恢复状态栏，避免闪回。
            setTimeout(function () { setReadingStatus(file.name, false); }, 300);
          }
        });
      }
      return applyDataTable(text, file.name, cb, bytes);
    }).catch(function (err) {
      setReadingStatus(file && file.name, false);
      toastError(err.message);
      if (cb) cb(err);
      return null;
    });
  }

  function clearChildren(el) {
    while (el.firstChild) el.removeChild(el.firstChild);
    el.textContent = '';
  }

  function cellText(value) {
    if (value === null || value === undefined) return '';
    if (typeof value === 'object') {
      try { return JSON.stringify(value); } catch (e) { return String(value); }
    }
    return String(value);
  }

  function spreadsheetPreviewDialog(filename, dataBase64, initial, cb) {
    var result = initial;
    var sequence = 0;
    var busy = false;
    var dirty = false; // 用户改过工作表/表头选择后，关闭前先确认
    var sheetSelect = h('select', {
      'data-role': 'spreadsheet-sheet',
      style: 'max-width:240px;padding:4px;margin-left:6px'
    });
    (initial.sheets || []).forEach(function (name) {
      sheetSelect.appendChild(h('option', { value: name, text: name }));
    });
    sheetSelect.value = initial.sheet_name;
    var headerInput = h('input', {
      type: 'number', min: '1', max: '10000', step: '1', value: String(initial.header_row || 1),
      'data-role': 'spreadsheet-header-row',
      style: 'width:80px;padding:4px;margin-left:6px'
    });
    var refreshButton = h('button', {
      type: 'button', text: '刷新解析', 'data-role': 'spreadsheet-refresh',
      style: 'margin-left:8px;padding:4px 10px'
    });
    var status = h('div', {
      'data-role': 'spreadsheet-status', text: '',
      style: 'font-size:12px;color:#8a3b12;margin:6px 0'
    });
    var info = h('div', {
      'data-role': 'spreadsheet-info', style: 'font-size:12px;color:#555;margin-bottom:6px'
    });
    var notices = h('div', {
      'data-role': 'spreadsheet-notices', style: 'font-size:12px;color:#8a5a00;margin-bottom:8px'
    });
    var stats = h('div', {
      'data-role': 'spreadsheet-stats', style: 'font-size:12px;margin-bottom:8px'
    });
    var preview = h('div', {
      'data-role': 'spreadsheet-preview', style: 'overflow:auto;max-height:240px;margin-bottom:8px'
    });
    var body = h('div', { 'data-role': 'spreadsheet-dialog' }, [
      h('div', {
        text: '文件：' + filename + '；仅在本机图工作台服务中读取，不执行公式、宏或外部工作簿链接。',
        style: 'font-size:13px;margin-bottom:8px'
      }),
      h('div', { style: 'display:flex;align-items:center;flex-wrap:wrap;gap:4px' }, [
        h('label', { text: '工作表' }), sheetSelect,
        h('label', { text: '表头行（从 1 开始）' }), headerInput, refreshButton
      ]),
      status, info, notices, stats, preview,
      h('div', {
        text: '切换工作表或表头只更新上方预览；点击“继续：选择模板”后才会按现有导入事务建图。',
        style: 'font-size:12px;color:#666'
      })
    ]);

    function renderResult() {
      var data = result.data;
      clearChildren(info);
      clearChildren(notices);
      clearChildren(stats);
      clearChildren(preview);
      var infoText = '工作表：' + result.sheet_name + '；表头行：' + result.header_row +
        '；列：' + data.columns.length + '；数据行：' + data.rows.length +
        ((result.source_info && result.source_info.sha256)
          ? '；校验码 ' + String(result.source_info.sha256).slice(0, 12) : '');
      var infoTitle = (result.source_info && result.source_info.sha256)
        ? '内容校验值（SHA-256）：' + result.source_info.sha256 : '';
      info.appendChild(h('div', { text: infoText, title: infoTitle || undefined }));
      (result.notices || []).forEach(function (notice) {
        notices.appendChild(h('div', {
          text: '· ' + (notice.message || notice.code || '工作簿提示'),
          style: 'white-space:pre-wrap;overflow-wrap:anywhere;margin:3px 0'
        }));
      });
      var columnStats = global.FigData.columnStats(data);
      stats.appendChild(h('div', { text: '实际列统计：', style: 'font-weight:bold;margin-bottom:3px' }));
      columnStats.columns.forEach(function (column) {
        stats.appendChild(h('span', {
          text: column.name + ' [' + column.kind + '，缺失 ' + column.missing + ']',
          style: 'display:inline-block;border:1px solid #ddd;border-radius:4px;padding:2px 5px;margin:2px'
        }));
      });
      var table = h('table', {
        'data-role': 'spreadsheet-table',
        style: 'border-collapse:collapse;font-size:12px;min-width:100%'
      });
      var head = h('tr');
      data.columns.forEach(function (name) {
        head.appendChild(h('th', {
          text: name,
          style: 'border:1px solid #ccc;padding:3px 6px;text-align:left;background:#f3f5f7'
        }));
      });
      table.appendChild(h('thead', {}, [head]));
      var tbody = h('tbody');
      data.rows.slice(0, 8).forEach(function (row) {
        var tr = h('tr');
        data.columns.forEach(function (_, index) {
          tr.appendChild(h('td', {
            text: cellText(row[index]),
            style: 'border:1px solid #ddd;padding:3px 6px;white-space:pre-wrap;max-width:260px;overflow-wrap:anywhere'
          }));
        });
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      preview.appendChild(table);
    }

    function refresh() {
      var rawHeader = String(headerInput.value || '').trim();
      var header = rawHeader ? Number(rawHeader) : null;
      if (header !== null && (!Number.isInteger(header) || header < 1 || header > 10000)) {
        status.textContent = '表头行必须是 1 到 10000 的整数；留空则自动识别';
        return Promise.resolve(null);
      }
      var current = ++sequence;
      busy = true;
      refreshButton.disabled = true;
      status.textContent = '正在本机重新解析…';
      return postSpreadsheet({
        data_base64: dataBase64,
        file_name: filename,
        sheet: sheetSelect.value,
        header_row: header
      }).then(function (next) {
        if (current !== sequence) return null;
        result = next;
        sheetSelect.value = result.sheet_name;
        headerInput.value = String(result.header_row);
        renderResult();
        status.textContent = '预览已更新；尚未写入画布或历史。';
        return result;
      }).catch(function (err) {
        if (current === sequence) status.textContent = err.message;
        toastError(err.message);
        return null;
      }).then(function (value) {
        if (current === sequence) {
          busy = false;
          refreshButton.disabled = false;
        }
        return value;
      });
    }

    sheetSelect.addEventListener('change', function () {
      dirty = true;
      headerInput.value = '';
      refresh();
    });
    headerInput.addEventListener('input', function () { dirty = true; });
    refreshButton.addEventListener('click', refresh);
    renderResult();
    var actions = [
      { label: '取消' },
      {
        label: '继续：选择模板', primary: true,
        onClick: function () {
          if (busy) {
            toastError('请等待当前工作表解析完成');
            return false;
          }
          if (!result || !result.data) return false;
          var provenance = {};
          Object.keys(result.source_info || {}).forEach(function (key) {
            provenance[key] = result.source_info[key];
          });
          provenance.sheet_name = result.sheet_name;
          provenance.header_row = result.header_row;
          provenance = sourceInfoForTable(result.data, filename, null, provenance);
          return applyParsedDataTable(result.data, filename, cb, provenance);
        }
      }
    ];
    var modal = openModal({
      title: 'Excel 导入预览：' + filename, body: body, actions: actions,
      // busy：异步重解析进行中也视为脏，避免解析结果写进已关闭的对话框。
      isDirty: function () { return dirty || busy; },
      discardText: '放弃本次 Excel 导入？'
    });
    return {
      modal: modal, body: body, actions: actions, refresh: refresh,
      getResult: function () { return result; },
      sheetSelect: sheetSelect, headerInput: headerInput
    };
  }

  function applySpreadsheetBuffer(buffer, filename, cb) {
    requireApp();
    var dataBase64;
    try {
      if (!buffer || !(buffer.byteLength > 0)) fail('工作簿内容为空');
      if (buffer.byteLength > 20 * 1024 * 1024) fail('工作簿不得超过 20 MiB');
      dataBase64 = arrayBufferToBase64(buffer);
    } catch (err) {
      toastError('Excel 导入失败：' + err.message);
      if (cb) cb(err);
      return Promise.reject(err);
    }
    return postSpreadsheet({
      data_base64: dataBase64, file_name: filename
    }).then(function (result) {
      return spreadsheetPreviewDialog(filename, dataBase64, result, cb);
    }).catch(function (err) {
      toastError(err.message);
      if (cb) cb(err);
      return null;
    });
  }

  function applySpreadsheetFile(file, cb) {
    requireApp();
    return readArrayBuffer(file).then(function (buffer) {
      return applySpreadsheetBuffer(buffer, file.name, cb);
    }).catch(function (err) {
      toastError(err.message);
      if (cb) cb(err);
      return null;
    });
  }

  // ------------------------------------------------------------------
  // image import
  // ------------------------------------------------------------------

  function measureImage(dataUrl) {
    return new Promise(function (resolve, reject) {
      var img = new Image();
      img.onload = function () {
        resolve({ width: img.naturalWidth || img.width, height: img.naturalHeight || img.height });
      };
      img.onerror = function () { reject(new Error('图片无法解码，请确认文件格式')); };
      img.src = dataUrl;
    });
  }

  function defaultImageBox(pxW, pxH, canvas) {
    // Natural size at canvas DPI, then fit into 80% of the canvas, centered.
    var dpi = canvas.dpi && canvas.dpi > 0 ? canvas.dpi : 300;
    var mmW = pxW * 25.4 / dpi;
    var mmH = pxH * 25.4 / dpi;
    var maxW = canvas.width_mm * 0.8;
    var maxH = canvas.height_mm * 0.8;
    var k = Math.min(maxW / mmW, maxH / mmH, 1);
    mmW *= k;
    mmH *= k;
    return {
      x: Math.round((canvas.width_mm - mmW) / 2 * 100) / 100,
      y: Math.round((canvas.height_mm - mmH) / 2 * 100) / 100,
      w: Math.round(mmW * 100) / 100,
      h: Math.round(mmH * 100) / 100
    };
  }

  function imageDialog(dataUrl, name, px, onPlace) {
    var canvas = global.App.canvas();
    var checked = { background: false };
    var box = h('div', {}, [
      h('img', {
        src: dataUrl,
        style: 'max-width:100%;max-height:180px;display:block;margin-bottom:8px;' +
          'border:1px solid #ddd;background:#fff'
      }),
      h('div', {
        text: name + '（' + px.width + ' × ' + px.height + ' px，建议 ' +
          defaultImageBox(px.width, px.height, canvas).w + ' × ' +
          defaultImageBox(px.width, px.height, canvas).h + ' mm）',
        style: 'font-size:12px;color:#666;margin-bottom:8px'
      }),
      h('div', {
        'data-image-capability': 'raster-only',
        text: '位图将作为整张图片图层置入，可移动、缩放；插件不会识别图中文字/数据，' +
          '不会自动仿绘或恢复原始数据。如需重绘，请导入真实数据表或用「实体关系」明确声明内容。',
        style: 'font-size:12px;color:#7c2d12;background:#fff7ed;border:1px solid #fed7aa;' +
          'border-radius:4px;padding:6px;margin-bottom:8px'
      }),
      h('label', { style: 'display:flex;gap:6px;align-items:center;font-size:13px' }, (function () {
        var cb = h('input', { type: 'checkbox' });
        cb.addEventListener('change', function () { checked.background = cb.checked; });
        return [cb, document.createTextNode('作为画布底图（asBackground，铺满画布并置于最底层）')];
      })())
    ]);
    openModal({
      title: '置入图片',
      body: box,
      actions: [
        { label: '取消' },
        {
          label: '置入画布',
          primary: true,
          onClick: function () { return onPlace(checked.background); }
        }
      ]
    });
  }

  function applyImageData(dataUrl, name, cb) {
    var app = requireApp();
    var px;
    measureImage(dataUrl).then(function (size) {
      px = size;
      if (!(px.width > 0) || !(px.height > 0)) px = { width: 300, height: 150 };
      imageDialog(dataUrl, name, px, function (asBackground) {
        placeImage(app, dataUrl, name, px, asBackground, cb);
      });
    }).catch(function (err) {
      toastError(err.message);
      if (cb) cb(err);
    });
  }

  function placeImage(app, dataUrl, name, px, asBackground, cb) {
    var canvas = app.canvas();
    var el;
    if (asBackground) {
      el = {
        id: global.FigDoc.uid('img'),
        name: name,
        type: 'image',
        transform: { x: 0, y: 0, w: canvas.width_mm, h: canvas.height_mm, rotation: 0 },
        style: { imageFit: 'stretch' },
        src: dataUrl,
        asBackground: true
      };
    } else {
      var box = defaultImageBox(px.width, px.height, canvas);
      el = {
        id: global.FigDoc.uid('img'),
        name: name,
        type: 'image',
        transform: { x: box.x, y: box.y, w: box.w, h: box.h, rotation: 0 },
        style: { imageFit: 'contain' },
        src: dataUrl,
        asBackground: false,
        // R07：原始像素尺寸（导入时实测），供有效 DPI 检查；
        // 缺失时检查器如实给 unknown，不用 dpi 标签冒充。
        pxWidth: px.width,
        pxHeight: px.height
      };
    }
    var ops = [{ op: 'add_element', element: el }];
    if (asBackground) ops.push({ op: 'z_order', targets: [el.id], to: 'back' });
    // Image provenance travels inside the same commit as a note op; doc.meta
    // is not touched after commit (see the commit rules in APP-API.md).
    ops.push({
      op: 'note',
      note: '置入图片文件 ' + name + (asBackground ? '（作为画布底图）' : '')
    });
    // App.commit is async: keep the dialog open until it resolves.
    return Promise.resolve().then(function () {
      return app.commit(ops, { label: '置入图片：' + name, source: 'import' });
    }).then(function (res) {
      if (!res || !res.applied) {
        if (cb) cb(new Error('操作未应用'));
        return false; // keep the dialog open
      }
      // No res.doc mutation here: image provenance was carried by the note op
      // inside the commit above, so history and doc_sha256 stay exact.
      toast('已置入图片 ' + name + (asBackground ? '（底图）' : ''), { type: 'success' });
      try {
        if (typeof app.select === 'function') app.select([el.id]);
      } catch (e) { /* cosmetic */ }
      if (cb) cb(null, el.id);
      return true;
    }).catch(function (err) {
      toastError('置入图片失败：' + err.message);
      if (cb) cb(err);
      return false;
    });
  }

  // ------------------------------------------------------------------
  // svg import (editable per-element or static image)
  // ------------------------------------------------------------------

  // svg-import.js 由 index.html 静态加载；这里只解析已就绪的全局，
  // 不在使用时再注入 script 标签。
  function ensureSvgImport() {
    if (global.SvgImport && typeof global.SvgImport.convert === 'function') {
      return Promise.resolve(global.SvgImport);
    }
    return Promise.reject(new Error('页面缺少 SVG 转换组件，请刷新窗口'));
  }

  function isSvgFile(file) {
    var ext = extOf(file && file.name);
    var type = String((file && file.type) || '').toLowerCase();
    return ext === 'svg' || ext === 'svgz' ||
      type === 'image/svg+xml' || type === 'image/svg+xml-gzip';
  }

  function isSvgzFile(file) {
    var ext = extOf(file && file.name);
    var type = String((file && file.type) || '').toLowerCase();
    return ext === 'svgz' || type === 'image/svg+xml-gzip';
  }

  function svgToDataUrl(text) {
    return 'data:image/svg+xml;base64,' +
      btoa(unescape(encodeURIComponent(String(text))));
  }

  function rasterizeSvgDataUrl(svgDataUrl) {
    return new Promise(function (resolve, reject) {
      var img = new Image();
      img.onload = function () {
        try {
          var w = Math.round(img.naturalWidth || img.width);
          var h = Math.round(img.naturalHeight || img.height);
          if (!(w > 0) || !(h > 0)) throw new Error('SVG 没有可栅格化的尺寸');
          if (w * h > 16 * 1024 * 1024) {
            throw new Error('SVG 静态图超过 1600 万像素上限，请先缩小尺寸');
          }
          var canvasEl = document.createElement('canvas');
          canvasEl.width = w;
          canvasEl.height = h;
          var ctx = canvasEl.getContext('2d');
          if (!ctx) throw new Error('当前浏览器无法创建静态图栅格化画布');
          ctx.clearRect(0, 0, w, h);
          ctx.drawImage(img, 0, 0, w, h);
          var png = canvasEl.toDataURL('image/png');
          if (!/^data:image\/png;base64,/i.test(png)) {
            throw new Error('浏览器未返回有效 PNG，静态 SVG 未置入');
          }
          resolve(png);
        } catch (err) {
          reject(new Error('静态 SVG 栅格化失败：' + err.message));
        }
      };
      img.onerror = function () {
        reject(new Error('静态 SVG 栅格化失败：清理后的 SVG 无法解码'));
      };
      img.src = svgDataUrl;
    });
  }

  function decompressSvgz(file) {
    if (typeof global.DecompressionStream !== 'function') {
      return Promise.reject(new Error(
        '当前浏览器缺少 gzip 解压能力，无法导入 .svgz，请先解压为 .svg 再导入'));
    }
    return Promise.resolve().then(function () {
      var stream = file.stream().pipeThrough(new global.DecompressionStream('gzip'));
      return new Response(stream).text();
    }).catch(function () {
      throw new Error('.svgz 解压失败，文件可能已损坏');
    });
  }

  function applySvgText(text, name, cb) {
    requireApp();
    ensureSvgImport().then(function (Sv) {
      var conv;
      try {
        conv = Sv.convert(text);
      } catch (err) {
        toastError('解析 SVG 失败：' + err.message);
        if (cb) cb(err);
        return;
      }
      svgChoiceDialog(name, text, Sv, conv, cb);
    }).catch(function (err) {
      toastError('导入 SVG 失败：' + err.message);
      if (cb) cb(err);
    });
  }

  function applySvgFile(file, cb) {
    var gz = isSvgzFile(file);
    Promise.resolve()
      .then(function () { return gz ? decompressSvgz(file) : readFile(file, 'text'); })
      .then(function (text) { applySvgText(text, file.name, cb); })
      .catch(function (err) {
        toastError(err.message);
        if (cb) cb(err);
      });
  }

  function svgChoiceDialog(name, svgText, Sv, conv, cb) {
    var app = requireApp();
    var summary = h('div', { style: 'font-size:12px;color:#666;margin-bottom:10px' }, [
      h('div', {
        text: '识别到 ' + conv.elements.length + ' 个可编辑元素' +
          (conv.skipped ? '，' + conv.skipped + ' 个元素被跳过' : '') +
          '（画布尺寸约 ' + conv.size_mm.w + ' × ' + conv.size_mm.h + ' mm）',
        style: 'margin-bottom:4px'
      })
    ]);
    (conv.warnings || []).forEach(function (w) {
      summary.appendChild(h('div', { text: '· ' + w, style: 'color:#8a6d3b' }));
    });
    openModal({
      title: '导入 SVG：' + name,
      body: h('div', {}, [
        summary,
        h('div', {
          text: '逐元素导入（默认）：形状/文本转换为可独立选中、移动、改色的图元；' +
            '不承诺逐锚点编辑既有 path。',
          style: 'font-size:12px;margin-bottom:4px'
        }),
        h('div', {
          text: '作为静态图置入：安全清理后栅格化为 PNG，仅能整体缩放移动，不保留矢量编辑能力。',
          style: 'font-size:12px;color:#666'
        })
      ]),
      actions: [
        { label: '取消' },
        {
          label: '作为静态图置入',
          onClick: function () {
            return Promise.resolve().then(function () {
              var cleanText = conv.svgText;
              if (typeof cleanText !== 'string' && typeof Sv.sanitize === 'function') {
                cleanText = Sv.sanitize(svgText).svgText;
              }
              if (typeof cleanText !== 'string') {
                throw new Error('SVG 尚未完成安全清理，拒绝静态置入');
              }
              return rasterizeSvgDataUrl(svgToDataUrl(cleanText));
            }).then(function (pngDataUrl) {
              return applyImageData(pngDataUrl, name, cb);
            }).then(function () { return true; });
          }
        },
        {
          label: '逐元素导入',
          primary: true,
          onClick: function () { return commitSvgEditable(app, name, Sv, conv, cb); }
        }
      ]
    });
  }

  function commitSvgEditable(app, name, Sv, conv, cb) {
    var canvas = app.canvas();
    var used = {};
    (app.doc.elements || []).forEach(function (el) { if (el && el.id) used[el.id] = true; });
    var ids = {};
    var elements = conv.elements.map(function (source) {
      var el = JSON.parse(JSON.stringify(source));
      var id = source.id;
      while (!id || used[id]) id = global.FigDoc.uid('svg');
      used[id] = true;
      ids[source.id] = id;
      el.id = id;
      return el;
    });
    elements.forEach(function (el) {
      if (el.parent_id != null) el.parent_id = ids[el.parent_id];
      if (Array.isArray(el.children)) {
        el.children = el.children.map(function (id) { return ids[id]; });
      }
    });
    var k = Sv.fitToCanvas(elements, canvas);
    var topIds = elements.filter(function (el) { return el.parent_id == null; })
      .map(function (el) { return el.id; });
    var ops = elements.map(function (el) {
      return { op: 'add_element', element: el };
    });
    var note = '导入 SVG ' + name + '：逐元素转换 ' + elements.length + ' 个元素' +
      (k !== 1 ? '，已整体缩放至 ' + Math.round(k * 100) + '%' : '') +
      (conv.skipped ? '，跳过 ' + conv.skipped + ' 个' : '') +
      ((conv.warnings && conv.warnings.length) ? '；' + conv.warnings.join('；') : '');
    ops.push({ op: 'note', note: note });
    return Promise.resolve().then(function () {
      return app.commit(ops, { label: '导入SVG：' + name, source: 'import' });
    }).then(function (res) {
      if (!res || !res.applied) {
        toastError('SVG 未通过文档校验，未导入任何元素；请查看当前状态栏的校验错误');
        if (cb) cb(new Error('操作未应用'));
        return false; // keep the dialog open so the user can retry
      }
      toast('已导入 SVG ' + name + '（' + elements.length + ' 个可编辑元素）',
        { type: 'success' });
      if (conv.warnings && conv.warnings.length) {
        toast('SVG 转换提示：' + conv.warnings.join('；'), { type: 'info' });
      }
      try {
        if (typeof app.select === 'function') app.select(topIds);
      } catch (e) { /* selection is cosmetic */ }
      if (cb) cb(null, { element_ids: topIds, count: elements.length });
      return true;
    }).catch(function (err) {
      toastError('导入 SVG 失败：' + err.message);
      if (cb) cb(err);
      return false;
    });
  }

  // ------------------------------------------------------------------
  // clipboard paste
  // ------------------------------------------------------------------

  function pickImageItem(items) {
    if (!items) return null;
    for (var i = 0; i < items.length; i++) {
      if (items[i].kind === 'file' && /^image\//.test(items[i].type || '')) return items[i];
    }
    return null;
  }

  // Import.pasteImageFromClipboard(cb?) — install the paste listener once
  // (idempotent); the latest cb is used for subsequent pastes. Returns a
  // detach function so callers (Editor/main) keep an API-shaped handle.
  function pasteImageFromClipboard(cb) {
    pasteCb = typeof cb === 'function' ? cb : pasteCb;
    if (!pasteBound) {
      pasteBound = true;
      document.addEventListener('paste', function (evt) {
        var item = pickImageItem(evt.clipboardData && evt.clipboardData.items);
        if (!item) return; // plain-text paste stays with the editor
        evt.preventDefault();
        var file = item.getAsFile();
        if (!file) {
          toastError('剪贴板中的图片无法读取');
          return;
        }
        if (isSvgFile(file)) {
          applySvgFile(file, pasteCb);
          return;
        }
        readFile(file, 'dataURL').then(function (dataUrl) {
          applyImageData(dataUrl, '剪贴板图片', pasteCb);
        }).catch(function (err) {
          toastError(err.message);
        });
      });
    }
    return function detach() { /* single shared listener; kept for API shape */ };
  }

  // ------------------------------------------------------------------
  // public API
  // ------------------------------------------------------------------

  // Import.mount(panelEl) — "导入数据 / 导入图片" buttons; idempotent.
  function mount(panelEl) {
    if (!panelEl || typeof panelEl.appendChild !== 'function') return;
    if (panelEl.getAttribute && panelEl.getAttribute('data-import-mounted') === '1') return;
    if (panelEl.setAttribute) panelEl.setAttribute('data-import-mounted', '1');
    function btn(label, onClick) {
      var b = h('button', {
        text: label,
        style: 'margin:4px 4px 4px 0;padding:5px 12px;border:1px solid #bbb;' +
          'border-radius:4px;background:#fff;cursor:pointer;font-size:13px'
      });
      b.addEventListener('click', onClick);
      panelEl.appendChild(b);
      return b;
    }
    btn('导入数据', function () {
      try { openData(); } catch (err) { toastError('打开文件选择失败：' + err.message); }
    }).title = '导入仪器数据或表格（含 GC-MS .qgd、mzML、XPS .vms…）';
    btn('粘贴数据', function () {
      try { openDataPaste(); } catch (err) { toastError('打开粘贴导入失败：' + err.message); }
    }).title = '直接粘贴 CSV/TSV/JSON 文本建图（不依赖文件选择框）';
    btn('导入图片', function () { openImage(); }).title =
      '置入为位图图层；不做 OCR/图表识别，不自动仿绘或恢复原始数据';
    btn('导入 SVG', function () { openSvg(); });
    pasteImageFromClipboard();
    bindDropImport();
  }

  // Import.openData(cb?) — text data stays local; Excel uses the local workbench API.
  function openData(cb) {
    requireApp();
    // The registry detects content, including extensionless/numbered files.
    // Accept all files rather than maintaining a second, incomplete format list.
    var input = fileInput('', function (file) {
      picked = true;
      routeInstrumentOrTable(file, cb);
    });
    var picked = false;
    input.click();
    // 受限环境（如内嵌浏览器）可能不弹文件选择框：给出可操作的替代路径，
    // 而不是静默失败。用户可能仍在选文件，所以 6 秒后仅提示一次、非错误语气。
    // change 处理会清空 input.value，因此以 picked 判断是否已选过文件。
    setTimeout(function () {
      if (!picked && (!input.files || !input.files.length)) {
        toast('如果刚才没有弹出文件选择框：当前窗口可能不支持选择本地文件，' +
          '可改点「粘贴数据」直接贴入 CSV/JSON，或用 start-native-viewer.bat 打开独立窗口',
          { type: 'info', ms: 9000 });
      }
    }, 6000);
    return input;
  }

  // Import.openDataPaste(cb?) — 粘贴 CSV/TSV/JSON 文本建图（不依赖文件
  // 选择对话框；受限环境与快速试用均可走此路径，与文件导入同一解析/向导链）。
  function openDataPaste(cb) {
    requireApp();
    var area = h('textarea', {
      'data-role': 'paste-data-area',
      placeholder: '在此粘贴 CSV / TSV / JSON 文本（第一行为表头）…\n' +
        '例如：\ncondition,value_a,value_b\nctrl,1.2,10.1\ntreat,2.1,20.3',
      style: 'width:100%;height:180px;box-sizing:border-box;font-family:monospace;' +
        'font-size:12px;padding:6px;border:1px solid #bbb;border-radius:4px;resize:vertical;'
    });
    openModal({
      title: '粘贴数据建图',
      body: h('div', {}, [
        area,
        h('div', {
          text: '解析与文件导入完全一致（自动探测分隔符）；来源按「粘贴文本」记录。' +
            'Excel 二进制文件请使用「导入数据」文件方式。',
          style: 'font-size:11px;color:#666;margin-top:6px;'
        })
      ]),
      isDirty: function () { return String(area.value || '').trim().length > 0; },
      discardText: '放弃本次粘贴？',
      actions: [
        { label: '取消' },
        {
          label: '解析并建图',
          primary: true,
          onClick: function () {
            var text = String(area.value || '').trim();
            if (!text) {
              toastError('请先粘贴数据文本');
              return false;
            }
            applyDataTable(text, 'pasted-data.csv', cb);
            return true;
          }
        }
      ]
    });
  }

  // Import.openImage(cb?) — pick an image and place it (dialog asks about
  // asBackground); cb(elementId) fires after the commit. SVG/SVGZ routes to
  // the editable-import dialog instead of the raster path.
  function openImage(cb) {
    requireApp();
    var input = fileInput('image/*,.svg,.svgz', function (file) {
      if (isSvgFile(file)) {
        applySvgFile(file, cb);
        return;
      }
      readFile(file, 'dataURL').then(function (dataUrl) {
        applyImageData(dataUrl, file.name, cb);
      }).catch(function (err) {
        toastError(err.message);
        if (cb) cb(err);
      });
    });
    input.click();
  }

  // Import.openSvg(cb?) — pick .svg/.svgz and run the editable-import dialog.
  function openSvg(cb) {
    requireApp();
    var input = fileInput('.svg,.svgz,image/svg+xml', function (file) {
      if (!isSvgFile(file)) {
        var err = new Error('请选择 .svg 或 .svgz 文件');
        toastError(err.message);
        if (cb) cb(err);
        return;
      }
      applySvgFile(file, cb);
    });
    input.click();
  }

  // Import.importFile(file) — dispatch a dropped/picked File to the matching
  // importer by extension/MIME. Returns true when an import path was taken.
  function importFile(file) {
    if (!file) return false;
    var name = String(file.name || '');
    var lower = name.toLowerCase();
    var ext = extOf(name);
    var type = String(file.type || '').toLowerCase();
    try { requireApp(); } catch (e) { toastError(e.message); return false; }
    // 工程文件须先于通用 .json 判定（*.figureproj.json 也以 .json 结尾）
    if (lower.slice(-('.figureproj.json'.length)) === '.figureproj.json') {
      if (global.History && typeof global.History.importProject === 'function') {
        global.History.importProject(file);
        return true;
      }
      toast('工程文件请用「工程 → 导入工程文件」打开', { type: 'info' });
      return false;
    }
    if (isSvgFile(file)) { applySvgFile(file); return true; }
    // Windows also gives Rigaku .ras and Bruker .raw an image type.
    if (/^image\/(png|jpe?g|gif|webp|bmp|avif|tiff?)$/.test(type)) {
      readFile(file, 'dataURL').then(function (dataUrl) {
        applyImageData(dataUrl, name);
      }).catch(function (err) { toastError(err.message); });
      return true;
    }
    routeInstrumentOrTable(file);
    return true;
  }

  function anyModalOpen() {
    try {
      return !!(typeof document !== 'undefined' && document.querySelector &&
        document.querySelector('.ui-modal-overlay'));
    } catch (e) { return false; }
  }

  // Window-level drag/drop import. Bound once; only reacts to drags that carry
  // files (dataTransfer.types contains "Files"), so in-page column drags in the
  // data wizard (text/* types) are unaffected.
  var dropBound = false;
  function bindDropImport() {
    if (dropBound || typeof window === 'undefined' || !window.addEventListener) return;
    dropBound = true;
    var hint = null;
    function ensureHint() {
      if (hint && hint.parentNode) return hint;
      hint = h('div', { class: 'drop-hint', text: '松开鼠标，导入这个文件' });
      if (document.body) document.body.appendChild(hint);
      return hint;
    }
    function hideHint() {
      if (hint && hint.parentNode) hint.parentNode.removeChild(hint);
      hint = null;
    }
    function hasFiles(dt) {
      if (!dt) return false;
      var types = dt.types;
      if (!types) return !!(dt.files && dt.files.length);
      if (typeof types.contains === 'function') return types.contains('Files');
      if (typeof types.indexOf === 'function') return types.indexOf('Files') >= 0;
      return String(types).indexOf('Files') >= 0;
    }
    window.addEventListener('dragenter', function (evt) {
      if (!hasFiles(evt.dataTransfer)) return;
      evt.preventDefault();
      ensureHint();
    });
    window.addEventListener('dragover', function (evt) {
      if (!hasFiles(evt.dataTransfer)) return;
      evt.preventDefault(); // required to permit drop
      try { if (evt.dataTransfer) evt.dataTransfer.dropEffect = 'copy'; } catch (e) { /* noop */ }
      ensureHint();
    });
    window.addEventListener('dragleave', function (evt) {
      if (evt.relatedTarget) return; // still inside the window
      hideHint();
    });
    window.addEventListener('drop', function (evt) {
      if (!hasFiles(evt.dataTransfer)) return;
      evt.preventDefault();
      hideHint();
      var files = evt.dataTransfer && evt.dataTransfer.files;
      if (!files || !files.length) return;
      if (files.length > 1) {
        toast('一次只导入一个文件，已取第一个：' + files[0].name, { type: 'info' });
      }
      if (anyModalOpen()) {
        toast('请先关闭当前对话框再拖入文件', { type: 'info' });
        return;
      }
      importFile(files[0]);
    });
  }

  // ---- G21：用同一份数据再建一张图 -------------------------------------
  // 深拷贝 chart.data.inline 与 source_info（原样保留 manual_edits /
  // parse_options），走与导入完全相同的向导；不重新计算来源 sha256。
  function newChartFromChart(elementId, cb) {
    var app = requireApp();
    var el = null;
    try {
      if (app.doc && Array.isArray(app.doc.elements)) {
        el = app.doc.elements.filter(function (e) {
          return e && e.id === elementId;
        })[0] || null;
      }
    } catch (e) { el = null; }
    if (!el || el.type !== 'chart' || !el.chart || !el.chart.data ||
        !isObj(el.chart.data.inline) || !Array.isArray(el.chart.data.inline.columns)) {
      toastError('该元素没有可复用的图表数据');
      if (cb) cb(new Error('元素没有内联数据'));
      return;
    }
    var inline = el.chart.data.inline;
    var data = {
      columns: (inline.columns || []).slice(),
      rows: (inline.rows || []).map(function (r) {
        return Array.isArray(r) ? r.slice() : r;
      })
    };
    var srcInfo = el.chart.data.source_info;
    var provenance = srcInfo ? JSON.parse(JSON.stringify(srcInfo)) : null;
    var chartName = el.name || el.chart && el.chart.title || '';
    var filename = (provenance && (provenance.file_name || provenance.locator)) ||
      (chartName ? chartName + ' 的数据' : '已导入的数据');
    var stats, recs;
    try {
      stats = global.FigData.columnStats(data);
      recs = recommendList(stats, null, provenance);
    } catch (err) {
      toastError('解析数据失败：' + err.message);
      if (cb) cb(err);
      return;
    }
    if (!recs.length) {
      toastError('没有可推荐的模板');
      if (cb) cb(new Error('没有可推荐的模板'));
      return;
    }
    openDataWizard(app, data, filename, recs, provenance, cb, null, {
      modalTitle: '用已有数据新建图表：' + filename,
      allowCellEdit: false,
      skipMemory: true,
      reuseNote: '数据取自画布上的图表「' + (chartName || elementId) +
        '」，新图表与它共用同一份数据来源。要改数据请重新导入文件。',
      historyLabel: '用已有数据新建图表：' + filename,
      notePrefix: '用图表 ' + elementId + ' 的数据新建图表',
      successToast: '已用同一份数据新建图表；它和原图重叠在一起，拖动它来排版'
    });
  }

  global.Import = {
    mount: mount,
    newChartFromChart: newChartFromChart,
    openData: openData,
    openDataPaste: openDataPaste,
    openImage: openImage,
    openSvg: openSvg,
    importFile: importFile,
    pasteImageFromClipboard: pasteImageFromClipboard,
    // exposed for tests / other modules; not part of the frozen contract
    _applyImageData: applyImageData,
    _applyDataTable: applyDataTable,
    _applyDataFile: applyDataFile,
    _sha256Bytes: sha256Bytes,
    _sourceInfoForTable: sourceInfoForTable,
    _applySpreadsheetFile: applySpreadsheetFile,
    _applySpreadsheetBuffer: applySpreadsheetBuffer,
    _spreadsheetPreviewDialog: spreadsheetPreviewDialog,
    _arrayBufferToBase64: arrayBufferToBase64,
    _readArrayBuffer: readArrayBuffer,
    _applySvgFile: applySvgFile,
    _applySvgText: applySvgText,
    _importFile: importFile,
    _decompressSvgz: decompressSvgz,
    _svgToDataUrl: svgToDataUrl
  };
})(typeof globalThis !== 'undefined' ? globalThis : this);
