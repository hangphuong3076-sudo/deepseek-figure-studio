/* GC-MS workbench: cached scans stay server-side; writes use one App.commit. */
(function (global) {
  "use strict";
  var SOURCE = "GCMSsolution NIST 检索结果（用户导出）";
  // Extension point: future techniques register their own open/eligible pair here.
  var panels = {};
  // Workbook bytes live in a browser cache; documents contain only their identity.
  function workbookCache(sha, body) {
    return new Promise(function (resolve, reject) {
      var request = indexedDB.open("ms-workbench", 1);
      request.onupgradeneeded = function () { request.result.createObjectStore("workbooks"); };
      request.onerror = function () { reject(request.error); };
      request.onsuccess = function () {
        var db = request.result, tx = db.transaction("workbooks", body ? "readwrite" : "readonly");
        var op = body ? tx.objectStore("workbooks").put(body, sha) : tx.objectStore("workbooks").get(sha);
        tx.oncomplete = function () { db.close(); resolve(op.result); };
        tx.onerror = function () { db.close(); reject(tx.error); };
      };
    });
  }
  function savedRecord(doc, sha) {
    var notes = doc.meta.provenance || [];
    for (var i = notes.length-1; i >= 0; i--) {
      try {
        var record = JSON.parse(notes[i].detail);
        if (record.schema === "ms-workbench-run/1" && record.sha256 === sha) return record;
      } catch (_) { /* Other document notes are unrelated. */ }
    }
    return null;
  }
  function technical(value) {
    return node("details", {}, [node("summary", {text:"查看技术细节"}), node("pre", {text:JSON.stringify(value,null,2)})]);
  }
  function copy(x) { return JSON.parse(JSON.stringify(x)); }
  function node(tag, attrs, children) {
    var el = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "text") el.textContent = attrs[k];
      else if (k === "className") el.className = attrs[k];
      else if (k === "value") el.value = attrs[k];
      else el.setAttribute(k, attrs[k]);
    });
    (children || []).forEach(function (c) { el.appendChild(c); });
    return el;
  }
  function field(text, control, key) {
    var title=node("span",{text:text});if(key)title.appendChild(node("small",{text:key}));
    return node("label", {className:"ms-field"}, [title, control]);
  }
  function input(id, value, type) { return node("input", {"data-testid":"ms-" + id, type:type || "text", value:value}); }
  function select(items, id) {
    return node("select", {"data-testid":"ms-" + id}, items.map(function (v) {
      return node("option", {value:v[0], text:v[1]});
    }));
  }
  function fmt(v) { return v == null || !Number.isFinite(+v) ? "—" : (+v).toPrecision(5); }
  async function post(route, body) {
    var res = await fetch("/api/ms/" + route, {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
    var data = await res.json();
    if (!res.ok || !data.ok) {
      var error = new Error(data.error || "质谱请求失败"); error.status = res.status; throw error;
    }
    return data.result;
  }
  function eligible(info) { return !!(info && info.ms_store && info.instrument && info.instrument.technique === "gcms"); }
  function sourceOf(el) { return el && el.chart && el.chart.data && el.chart.data.source_info; }
  function runsIn(doc) {
    var seen = {}, runs = [];
    (doc.elements || []).forEach(function (el) {
      var s = sourceOf(el);
      if (eligible(s) && !seen[s.ms_store.sha256]) { seen[s.ms_store.sha256] = true; runs.push(s); }
    });
    return runs;
  }
  async function openRuns() {
    var runs = runsIn(global.App.doc), seen = new Set(runs.map(function (s) { return s.ms_store.sha256; }));
    var listing = await fetch("/api/tabs", {cache:"no-store"}).then(function (r) { return r.json(); });
    if (!listing.ok) throw new Error("无法读取已打开的画布标签页");
    for (var tab of listing.tabs || []) {
      if (tab.id === global.App.doc.id) continue;
      var loaded = await fetch("/api/tabs/doc?id=" + encodeURIComponent(tab.id), {cache:"no-store"}).then(function (r) { return r.json(); });
      if (!loaded.ok) throw new Error("无法读取标签页：" + tab.title);
      runsIn(loaded.doc).forEach(function (s) {
        if (!seen.has(s.ms_store.sha256)) { seen.add(s.ms_store.sha256); runs.push(s); }
      });
    }
    return runs;
  }
  function attach(flow, dataset) {
    if (dataset.technique !== "gcms" || !dataset.ms_store) return;
    // The generic line template expects categorical X; GC-MS needs numeric RT.
    if (global.FigPresets.template("tpl-gcms-tic-overlay")) {
      flow.recommendations = [{template_id:"tpl-gcms-tic-overlay",score:100,reasons:["GC-MS 数值保留时间色谱"]}];
      flow.defaultMode = "overlay";
    }
    flow.sourceInfo.ms_store = copy(dataset.ms_store);
    flow.sourceInfo.reader_warnings = copy(dataset.warnings || []);
    flow.sourceInfo.ms_blocks = copy(dataset.blocks || []);
    flow.sourceInfo.ms_block_previews = flow.blocks.filter(function (b) { return /^(tic|bpc)$/i.test(b.id); }).map(function (b) {
      var xi = b.columns.findIndex(function (c) { return c.role === "x"; });
      var yi = b.columns.findIndex(function (c) { return c.role === "y"; });
      var unit = xi >= 0 ? String(b.columns[xi].unit || "").toLowerCase() : "";
      var factors = {min:1,minute:1,minutes:1,s:1/60,sec:1/60,second:1/60,seconds:1/60,ms:1/60000,millisecond:1/60000,milliseconds:1/60000};
      if (xi < 0 || yi < 0 || factors[unit] === undefined || !b.data.rows.length) return null;
      var rows = b.data.rows, chosen = new Set([0,rows.length-1]);
      // 1200 is an empirical display limit; retain each bucket's measured extrema.
      var width = Math.max(1,Math.ceil((rows.length-2)/599));
      for (var start = 1; start < rows.length-1; start += width) {
        var low = start, high = start;
        for (var i = start+1; i < Math.min(rows.length-1,start+width); i++) {
          if (rows[i][yi] < rows[low][yi]) low = i;
          if (rows[i][yi] > rows[high][yi]) high = i;
        }
        chosen.add(low); chosen.add(high);
      }
      return {kind:b.id.toLowerCase(),label:b.label,unit:b.columns[yi].unit,total_points:rows.length,
        decimated:chosen.size < rows.length,rows:Array.from(chosen).sort(function (a,c) { return a-c; }).map(function (i) { return [rows[i][xi]*factors[unit],rows[i][yi]]; })};
    }).filter(Boolean);
  }
  function offer(info) {
    if (!eligible(info)) return;
    global.Ui.modal({title:"GC-MS 数据已导入", body:"已保留扫描缓存、采集信息和读取告警，可继续查看色谱、峰质谱与谱库候选。",
      actions:[{label:"稍后"}, {label:"打开质谱工作台", primary:true, onClick:function () { setTimeout(function () { open(info); }, 0); }}]});
  }
  function svgNode(tag, attrs) {
    var el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    Object.keys(attrs || {}).forEach(function (k) { el.setAttribute(k, attrs[k]); });
    return el;
  }
  // Bounded SVG previews only; canvas/export data are fetched separately without decimation.
  function plot(host, series, opts) {
    host.replaceChildren();
    var all = series.flatMap(function (s) { return s.points; });
    if (!all.length) { host.appendChild(node("p", {text:"暂无有效数据"})); return null; }
    var lo = opts.range ? opts.range[0] : Math.min.apply(null, all.map(function (p) { return p[0]; }));
    var hi = opts.range ? opts.range[1] : Math.max.apply(null, all.map(function (p) { return p[0]; }));
    var top = all.reduce(function (a, p) { return Math.max(a, p[1]); }, 0) || 1;
    var x = function (v) { return 58 + (v - lo) / (hi - lo || 1) * 680; };
    var floor = Math.min(0,all.reduce(function (a,p) { return Math.min(a,p[1]); },0));
    var y = function (v) { return 198 - (v-floor) / (top-floor) * 163; };
    var svg = svgNode("svg", {viewBox:"0 0 760 240", role:"img", "aria-label":opts.label});
    var clipId = global.FigDoc.uid("ms-clip");
    var defs = svgNode("defs"), clip = svgNode("clipPath", {id:clipId});
    clip.appendChild(svgNode("rect", {x:58,y:12,width:680,height:186})); defs.appendChild(clip); svg.appendChild(defs);
    var traces = svgNode("g", {"clip-path":"url(#" + clipId + ")"});
    (opts.bands || []).forEach(function (band) {
      traces.appendChild(svgNode("rect", {x:x(band[0]), y:12, width:Math.max(2,x(band[1])-x(band[0])), height:186, fill:"#f0b348", opacity:0.25}));
    });
    series.forEach(function (s, i) {
      var color = s.color || ["#236ca4", "#a34e26", "#367d57"][i % 3];
      if (opts.stick) {
        var d = s.points.map(function (p) { return "M" + x(p[0]) + "," + y(0) + "V" + y(p[1]); }).join("");
        traces.appendChild(svgNode("path", {d:d, stroke:color, "stroke-width":1.2, fill:"none"}));
      } else traces.appendChild(svgNode("polyline", {points:s.points.map(function (p) { return x(p[0]) + "," + y(p[1]); }).join(" "), stroke:color, "stroke-width":1.4, fill:"none"}));
    });
    if (opts.cursor != null) traces.appendChild(svgNode("line", {x1:x(opts.cursor),x2:x(opts.cursor),y1:12,y2:198,stroke:"#c03e52","stroke-dasharray":"4 3"}));
    (opts.originalBounds || []).forEach(function(v){traces.appendChild(svgNode("line",{x1:x(v),x2:x(v),y1:12,y2:198,stroke:"#555","stroke-dasharray":"3 3","data-ms-original-bound":v}));});
    (opts.bounds || []).forEach(function (v,i) {
      traces.appendChild(svgNode("line", {x1:x(v),x2:x(v),y1:12,y2:198,stroke:"#8660a6","stroke-width":3,"data-ms-bound":i,tabindex:0,role:"slider","aria-label":i ? "积分终点" : "积分起点","aria-valuenow":v}));
    });
    if (floor < 0) traces.appendChild(svgNode("line",{x1:58,x2:738,y1:y(0),y2:y(0),stroke:"#84909b"}));
    svg.appendChild(traces);
    svg.appendChild(svgNode("path", {d:"M58,12V198H738",stroke:"#84909b",fill:"none"}));
    function textAt(t, px, py, anchor) {
      var tEl = svgNode("text", {x:px,y:py,"font-size":11,fill:"currentColor","text-anchor":anchor || "middle"}); tEl.textContent = t; svg.appendChild(tEl);
    }
    for (var j = 0; j <= 5; j++) { var v = lo + (hi-lo)*j/5; textAt(opts.formatX ? opts.formatX(v) : fmt(v), x(v), 215); }
    textAt(fmt(top), 53, 25, "end"); textAt(fmt(opts.stick ? Math.abs(floor) : floor), 53, 199, "end"); textAt(opts.label, 398, 235);
    var labelBoxes = [];
    (opts.labels || []).forEach(function (p) {
      var px = Array.isArray(p) ? p[0] : p.x, py = Array.isArray(p) ? p[1] : p.y;
      var text = p.label || fmt(px), width = text.length*6+4, left = Math.max(58,Math.min(738-width,x(px)-width/2));
      var labelY = Math.max(24,y(py)-6);
      while (labelY > 24 && labelBoxes.some(function (b) { return left < b.right && left+width > b.left && Math.abs(labelY-b.y) < 14; })) labelY -= 14;
      if (labelBoxes.some(function (b) { return left < b.right && left+width > b.left && Math.abs(labelY-b.y) < 14; })) return;
      if (Math.abs(labelY-(y(py)-6)) > 8) svg.appendChild(svgNode("line",{x1:x(px),x2:left+width/2,y1:y(py)-2,y2:labelY+3,stroke:"#84909b","stroke-width":0.5}));
      textAt(text,left+width/2,labelY);
      svg.lastChild.setAttribute("data-ms-spectrum-label","");
      labelBoxes.push({left:left,right:left+width,y:labelY});
    });
    host.appendChild(svg);
    return {svg:svg, lo:lo, hi:hi, at:function (evt) {
      var p = svg.createSVGPoint(); p.x = evt.clientX; p.y = evt.clientY;
      return Math.max(lo, Math.min(hi, lo + (p.matrixTransform(svg.getScreenCTM().inverse()).x-58)/680*(hi-lo)));
    }};
  }
  function template(primary, fallback) { return global.FigPresets.template(primary) ? primary : fallback; }
  function chartElement(rows, columns, mapping, id, title, info, characterization) {
    var built = global.FigPresets.templateFromStats(id, {columns:columns, rows:rows}, {title:title, mapping:mapping, journal_id:null});
    var el = built.elements.find(function (e) { return e.type === "chart"; });
    if (!el) throw new Error("模板没有生成图表：" + id);
    el.parent_id = null; el.children = []; el.name = title;
    el.chart.data.source_info = copy(info);
    el.chart.data.raw_source_sha256 = info.sha256;
    el.chart.data.source_info.ms_workbench = {full_resolution:true, template:id};
    var techniques = {"tpl-gcms-tic-overlay":"GC-MS TIC overlay","tpl-ms-stick":"MS stick","tpl-gcms-class-composition":"GC-MS class composition"};
    el.chart.characterization = Object.assign({}, el.chart.characterization, characterization, {technique:techniques[id] || "GC-MS", x_reverse:false});
    el.chart.axes = Object.assign({}, el.chart.axes, {title:title, xLabel:characterization.x_label, yLabel:characterization.y_label});
    return el;
  }
  async function insertCharts(elements, docId, summaries) {
    var app = global.App, doc = app.doc;
    if (doc.id !== docId) throw new Error("画布已切换，请重新打开工作台后插图");
    var y = doc.canvas.height_mm;
    doc.elements.filter(function (el) { return !el.parent_id; }).forEach(function (el) {
      var box = global.FigDoc.bbox(doc,el.id,{recursive:true});
      if (box) y = Math.max(y,box.y + box.h);
    });
    y += 5;
    elements.forEach(function (el) {
      // The real 23-category composition needs room for its full reporting-rule notes.
      var height = el.chart.characterization.technique === "GC-MS class composition" || (el.chart.data.source_info.ms_figure || {}).mirror ? 160 : 100;
      el.transform = {x:5, y:y, w:170, h:height, rotation:0}; y += height+5;
    });
    var ops = elements.map(function (el) { return {op:"add_element", element:el}; });
    ops.push({op:"set_canvas", canvas:{width_mm:Math.max(180,doc.canvas.width_mm), height_mm:y}});
    ops.push({op:"note", note:JSON.stringify({schema:"ms-workbench/1", summaries:summaries})});
    var check = global.FigOps.validateAll(ops, doc);
    if (!check.ok) throw new Error(check.errors.join("；"));
    var result = await app.commit(ops, {label:"插入 GC-MS 工作台图表", source:"user"});
    if (!result || !result.applied) throw new Error("图表未写入");
    app.select(elements.map(function (el) { return el.id; }));
  }
  function open(infoOrId) {
    var info = typeof infoOrId === "string" ? sourceOf(global.FigDoc.get(global.App.doc, infoOrId)) : infoOrId;
    if (!eligible(info)) throw new Error("请选择包含 GC-MS 扫描缓存的图表");
    var docId = global.App.doc.id, sha = info.ms_store.sha256;
    var saved = savedRecord(global.App.doc,sha);
    var state = {parameters:{}, peaks:[], selected:null, spectrum:null, chart:null, overview:[], next:null, reference:null, checked:null, range:null, spectrumRequest:0,manuals:[],reviewed:[],comparison:null,restoring:false};
    var root = node("div", {className:"ms-workbench ms-loading", "data-testid":"ms-workbench","aria-busy":"true"});
    var status = node("div", {className:"ms-status", role:"status", "data-testid":"ms-status", text:"正在读取扫描摘要…"});
    var overview = node("div", {className:"ms-overview", "data-testid":"ms-overview"});
    var overviewPlot = node("div", {className:"ms-plot", "data-testid":"ms-overview-plot"});
    var recovery = node("div",{className:"ms-warning","data-testid":"ms-recovery",role:"status"}); recovery.hidden = true;
    root.append(overview, overviewPlot, status, recovery);
    function recoveryNote(message) { recovery.hidden = false; recovery.appendChild(node("p",{text:message})); }
    async function saveRecord() {
      if (state.restoring) return;
      if (global.App.doc.id !== docId) throw new Error("画布已切换，未保存工作台记录；请返回原画布后重试。");
      var ref = currentReference();
      var record = {schema:"ms-workbench-run/1",sha256:sha,file_name:info.file_name,
        parameters:state.analysisTemplate ? state.parameters : state.spectrumParameters || {},template:state.analysisTemplate || state.spectrumTemplate,detected:!!state.analysisTemplate,
        workbook:state.reference ? Object.assign({},state.reference.workbook,{sheet:ref ? ref.sheet : null,tolerance_min:Number(refTolerance.value)}) : state.workbookIdentity || null,
        library:state.libraryIdentity || null,selected:state.spectrum ? {peak_id:state.selected ? state.selected.id : null,rt_min:state.spectrum.rt_min} : null,
        reviewed_links:state.reviewed,labels:state.peaks.filter(function(p){return p.msLabel;}).map(function(p){return p.id;}),
        manual_integrations:state.manuals.map(function(m){return m.request;}).concat(state.pendingManuals || []),candidate:state.candidate ? state.candidate.record.id : null,
        match:state.matchParameters || null};
      var text = JSON.stringify(record);
      var previous = savedRecord(global.App.doc,sha);
      if (previous && JSON.stringify(previous) === text) return;
      var result = await global.App.commit([{op:"note",note:text}],{label:"保存 GC-MS 工作台记录",source:"user"});
      if (!result || !result.applied) throw new Error("工作台记录未保存");
    }
    function fail(err) { status.textContent = err.message; }
    function button(text, id, fn) {
      var b = node("button", {type:"button", "data-testid":"ms-" + id, text:text});
      b.addEventListener("click", async function () {
        b.disabled = true;
        try { await fn(); } catch (e) { fail(e); } finally { b.disabled = false; }
      });
      return b;
    }
    function section(title) {
      var s = node("section", {className:"ms-section"}, [node("h3", {text:title})]); root.appendChild(s); return s;
    }
    function req(parameters, extra) { return Object.assign({sha256:sha, template:templateSelect.value, parameters:parameters, confirmed:true}, extra); }
    var parametersSection = section("峰检测 · 先预检，再确认参数");
    var templateSelect = select([["gcms-product-screen","产物筛查"],["gcms-istd-quant","内标工作流（本页仅峰检测）"],["gcms-ri-calibration","RI 标样工作流（本页仅峰检测）"]], "template");
    var paramGrid = node("div", {className:"ms-params", "data-testid":"ms-parameters"}), controls = {};
    var validation = node("div", {"data-testid":"ms-validation"});
    var confirm = button("确认以上参数并检测峰", "confirm-peaks", async function () { await detect(0); }); confirm.disabled = true;
    function params() {
      var p = {};
      Object.keys(controls).forEach(function (k) {
        var c = controls[k];
        try { if(k==="spectrum_bin_da" && c.value==="")return;p[k] = c.type === "checkbox" ? c.checked : c.type === "number" ? Number(c.value) : c.dataset.json ? JSON.parse(c.value) : c.value; }
        catch (e) { throw new Error(k + " 必须为有效 JSON（区间用 [起点,终点]，未指定用 null）"); }
      }); return p;
    }
    function invalidate() { confirm.disabled = true; state.checked = null; validation.textContent = "参数已变更，请重新预检后确认。"; }
    function renderParameters(p) {
      paramGrid.replaceChildren(); controls = {};
      Object.keys(p).filter(function (k) { return k !== "request" && k !== "rt_tolerance_min"; }).forEach(function (k) {
        var v = p[k], c;
        if (typeof v === "boolean") { c = input("param-" + k, "", "checkbox"); c.checked = v; }
        else if (typeof v === "number") { c = input("param-" + k, v, "number"); c.step = "any"; }
        else if (v === null || Array.isArray(v) || typeof v === "object") { c = input("param-" + k, JSON.stringify(v)); c.dataset.json = "true"; }
        else c = input("param-" + k, v);
        if(k==="spectrum_bin_da" && p.query_mode!==undefined && !state.explicitSpectrumBin){c.value="";c.placeholder="自动（由查询质量模式决定）";}
        if(k==="spectrum_bin_da")c.addEventListener("input",function(){state.explicitSpectrumBin=c.value!=="";});
        c.addEventListener("input", invalidate); controls[k] = c;
        var labels = {noise_range_min:"噪声窗口 [min,min] / null",centroid_confirmed:"依据仪器记录确认质心",kind:"色谱 tic / bpc / eic",ions:"提取离子 m/z 数组",tolerance:"质量容差",tolerance_unit:"容差单位 Da / ppm",max_points:"预览点数上限",max_peaks:"每页峰数",
          smooth_window:"平滑窗口 / 扫描（0 为禁用）",smooth_order:"平滑多项式阶数",baseline_method:"基线 als / none",baseline_lambda:"基线平滑惩罚",baseline_p:"基线非对称权重",baseline_iterations:"基线迭代次数",min_snr:"最低 S/N",min_prominence:"最低显著度 / 强度",min_distance_min:"峰顶最小间距 / min",boundary_fraction:"边界峰高比例",apex_scans:"峰顶两侧平均扫描数",background_scans:"每侧背景扫描数",background_gap_scans:"背景间隔扫描数",spectrum_bin_da:"显式覆盖质谱分箱 / Da（空为自动）",spectrum_min_rel:"净谱相对强度下限（经验默认值）",query_mode:"查询质量模式 auto / nominal / exact",rt_tolerance_min:"参考 RT 容差 / min（经验默认值 0.05）",alignment_tolerance:"对齐容差（本页不执行）",alignment_axis:"对齐轴（本页不执行）",ri_method:"RI 方法（本页不执行）"};
        paramGrid.appendChild(field(labels[k] || "分析参数", c, k));
      });
    }
    async function validate(reset) {
      status.textContent = "正在预检（不运行峰检测）…";
      var p = reset ? {} : params();
      var result = await post("gcms/validate", req(p, {operation:"peaks", confirmed:false}));
      renderParameters(result.summary.parameters);
      validation.textContent = (result.valid ? "预检通过；请核对全部经验默认值后确认。" : "预检阻断：" + result.errors.join("；")) + "\n" + (result.warnings || []).join("；");
      confirm.disabled = !result.valid; state.checked = result.valid ? JSON.stringify(params()) : null;
      state.validation = result;
      status.textContent = "预检完成；尚未检测峰。";
      return result;
    }
    templateSelect.addEventListener("change", function () { state.explicitSpectrumBin=false; invalidate(); validate(true).catch(fail); });
    parametersSection.append(field("分析模板", templateSelect), node("p", {text:"所有工作流阈值、窗口和容差均为经验默认值；本页不执行内标定量或 RI 标定。"}), paramGrid,
      button("预检参数", "validate", function () { return validate(false); }), confirm, validation);
    var linked = section("色谱与峰质谱联动");
    var kind = select([["tic","TIC"],["bpc","BPC"],["eic","EIC（离子窗口并集）"]], "kind");
    var ions = input("ions", "43,57,91"), tolerance = input("tolerance", "0.5", "number"); tolerance.step = "any";
    var toleranceUnit = select([["Da","Da"],["ppm","ppm"]], "tolerance-unit");
    var rtInput = input("rt", "", "number"); rtInput.step = "any";
    var chrom = node("div", {className:"ms-plot ms-interactive", "data-testid":"ms-chromatogram", tabindex:0, "aria-label":"色谱：点击选择 RT，拖动选择峰，滚轮缩放，Shift 拖动平移"});
    var spec = node("div", {className:"ms-plot", "data-testid":"ms-spectrum"});
    var windows = node("p", {"data-testid":"ms-background", text:"选择色谱位置或峰表中的峰查看质谱。"});
    var topN = input("top-n", "8", "number"); topN.min = 0; topN.max = 20;
    var plots = node("div", {className:"ms-linked"}, [chrom, spec]);
    linked.append(node("div", {className:"ms-row"}, [field("色谱", kind),field("m/z 列表（逗号分隔）",ions),field("容差（经验默认值）",tolerance),field("单位",toleranceUnit),
      button("显示色谱", "chrom-load", loadChrom),button("重置缩放", "reset-zoom", function () { state.range = null; drawChrom(); })]),
      node("p", {text:"点击 / 拖动选 RT 或范围内最高峰；滚轮缩放；Shift + 拖动平移。橙色为背景窗口，虚线为 RT 光标。"}), plots,
      node("div", {className:"ms-row"}, [field("RT / min",rtInput),button("查看此 RT 质谱", "spectrum-load", function () { return spectrum(null, Number(rtInput.value)); }),field("标注最强 N 个 m/z（0–20，默认 8）",topN)]), windows);
    var boundStart = input("bound-start","","number"), boundEnd = input("bound-end","","number"); boundStart.step = boundEnd.step = "any";
    var manualBaseline = select([["linear","端点线性基线"],["als","ALS 基线"],["none","不扣基线"]],"manual-baseline");
    var integrationResults = node("div",{"data-testid":"ms-integrations"});
    linked.append(node("p",{text:"蓝：原信号；棕：基线；绿：校正信号；紫色边界可拖动（方向键微调）或输入。手动积分保留原结果，不能将两份积分相加。"}),
      node("div",{className:"ms-row"},[field("积分起点 / min",boundStart),field("积分终点 / min",boundEnd),field("手动积分基线",manualBaseline),
        button("计算手动积分","integrate",async function () { await integrate(); await saveRecord(); })]), integrationResults);
    [boundStart,boundEnd].forEach(function(c){c.addEventListener("input",drawChrom);});
    var peakSection = section("引擎峰表 · 面积 % ≠ 质量分数或浓度");
    var table = node("div", {className:"ms-table-scroll", "data-testid":"ms-peaks"});
    var commonPeakWarnings = node("p", {"data-testid":"ms-common-peak-warnings"});
    commonPeakWarnings.hidden = true;
    var more = button("加载下一页", "more-peaks", function () { return detect(state.next); }); more.hidden = true;
    var areaNote = node("p", {text:"面积单位：输入强度×min；面积 % 仅表示本次检测峰面积的相对份额，未校正响应因子。"});
    peakSection.append(areaNote, commonPeakWarnings, table, more, button("导出关联峰表 CSV", "csv-export", exportLinkedCsv));
    var referenceSection = section("外部参考峰表（保留引擎数值）");
    var refFile = input("reference-file", "", "file"); refFile.accept = ".xlsx,.xls,.csv,.txt"; refFile.hidden = true;
    var sheet = select([["","请选择工作表"]], "sheet"), refNote = node("p", {"data-testid":"ms-reference-status",text:SOURCE + "；按明确 RT 容差一对一关联，名称与类别不构成自动鉴定。"});
    var refTolerance = input("reference-tolerance","0.05","number"); refTolerance.step = "any"; refTolerance.min = 0;
    var mismatch = node("p",{className:"ms-warning",role:"alert","data-testid":"ms-sample-mismatch"}); mismatch.hidden = true;
    var referenceRows = node("div",{className:"ms-table-scroll","data-testid":"ms-reference-links"});
    var refDetails = node("pre");
    referenceSection.append(button("导入 GCMSsolution 峰表", "reference-import", function () { refFile.click(); }), refFile, field("匹配本次运行的工作表", sheet),
      field("参考 RT 容差 / min（经验默认值 0.05）",refTolerance,"rt_tolerance_min"),button("按当前容差重新关联","reference-compare",async function(){await compareReference(); await saveRecord();}),mismatch, refNote,referenceRows,
      node("details",{},[node("summary",{text:"查看技术细节"}),refDetails]));
    function setReference(r, chosen) {
      state.reference = r; state.workbookIdentity = r.workbook; state.comparison = null; state.reviewed = [];
      sheet.replaceChildren(node("option",{value:"",text:"请选择工作表（未选择）"}));
      (r.runs || []).forEach(function(run,i){sheet.appendChild(node("option",{value:i,text:run.sheet}));});
      var stem = info.file_name.replace(/\.[^.]+$/, "").toLowerCase();
      var suggested = (r.runs || []).findIndex(function(run){return String(run.run_label || run.sheet).toLowerCase() === stem;});
      var choice = chosen === undefined ? suggested : r.runs.findIndex(function(run){return run.sheet === chosen;});
      sheet.value = choice >= 0 ? String(choice) : "";
      refDetails.textContent = JSON.stringify({summary:r.summary,skipped_sheets:r.skipped_sheets},null,2);
      renderPeaks(); clearComposition();
    }
    refFile.addEventListener("change", async function () {
      try {
        var f = refFile.files[0]; if (!f) return;
        if (f.size > 50*1024*1024) throw new Error("参考峰表不能超过 50 MB");
        refNote.textContent = "正在读取参考峰表…";
        var encoded = await new Promise(function (resolve, reject) { var r = new FileReader(); r.onload = function () { resolve(r.result.split(",")[1]); }; r.onerror = reject; r.readAsDataURL(f); });
        var body = {file_name:f.name,data_base64:encoded}, r = await post("gcms/peak-table/import",body);
        try { await workbookCache(r.workbook.sha256,body); } catch(e) { recoveryNote("参考表浏览器缓存写入失败；重新打开时请重新导入 " + f.name + "（SHA " + r.workbook.sha256 + "）。"); }
        setReference(r); await compareReference(); await saveRecord();
      } catch (e) { refNote.textContent = e.status === 404 ? "当前服务尚未提供 gcms/peak-table/import；请集成峰表模块后重试。" : e.message; fail(e); }
    });
    sheet.addEventListener("change", function () { state.reviewed=[]; clearComposition(); compareReference().then(saveRecord).catch(fail); });
    refTolerance.addEventListener("input",function(){state.comparison=null;state.reviewed=[];renderPeaks();});
    refTolerance.addEventListener("change",function(){compareReference().then(saveRecord).catch(fail);});
    var librarySection = section("用户谱库 · 候选匹配");
    var libPath = input("library-path", ""), libFile = input("library-file", "", "file"); libFile.accept = ".msp,.txt,.jdx,.dx,.jcamp";
    var libFormat = select([["msp","MSP"],["massbank","MassBank"],["jcamp","JCAMP"]], "library-format");
    var ri = input("ri", "", "number"), riTol = input("ri-tol", "", "number"), ionTol = input("ion-tol", "0.5", "number"); ionTol.step = "any";
    var libraryStatus = node("p", {"data-testid":"ms-library-status",text:"尚未加载谱库；检索结果仅为候选。"});
    var candidates = node("div", {"data-testid":"ms-candidates"});
    librarySection.append(node("div", {className:"ms-row"}, [field("本地谱库路径",libPath),field("或上传谱库",libFile),field("格式",libFormat),
      button("加载谱库", "library-load", async function () {
        libraryStatus.textContent = "正在加载谱库…";
        var body = {format:libFormat.value};
        if (libFile.files[0]) body.text = await libFile.files[0].text(); else body.path = libPath.value;
        try {
          var r = await post("chem/library/load", body); state.library = r; state.candidate=null; mirror.replaceChildren(); metadata.replaceChildren();
          state.libraryIdentity = {sha256:r.sha256,path:body.path || null,label:libFile.files[0] ? libFile.files[0].name : libPath.value,format:libFormat.value};
          libraryStatus.textContent = "已加载 " + r.record_count + " 条谱库记录；" + (libFile.files[0] ? libFile.files[0].name : libPath.value) + "。选择峰后可反复检索。";
          candidates.replaceChildren(node("p",{text:libraryStatus.textContent}),technical(r.summary)); await saveRecord();
        } catch (e) { libraryStatus.textContent = "谱库加载失败：" + e.message; throw e; }
      }),field("查询 RI（可选，须确认柱型/程序）",ri),field("RI 容差（与 RI 同时提供）",riTol),field("离子容差 Da（经验默认值）",ionTol),
      button("检索所选峰的候选", "library-match", async function () { await matchLibrary(); await saveRecord(); })]), libraryStatus, candidates);
    var mirror = node("div",{className:"ms-plot","data-testid":"ms-mirror"}), metadata = node("div",{"data-testid":"ms-record-metadata"});
    librarySection.append(mirror,metadata,button("插入候选镜像谱图","mirror-insert",async function(){
      if (!state.candidate || !state.spectrum) throw new Error("请先选择一条候选并查看参考谱");
      if (!global.FigPresets.template("tpl-ms-stick")) throw new Error("当前服务缺少 tpl-ms-stick 镜像模板；请更新模板后重试。");
      var candidate = state.candidate, record = candidate.record;
      var full = await post("gcms/spectrum",req(Object.assign({},state.spectrumParameters,{max_points:10000}),Object.assign({template:state.spectrumTemplate},state.spectrumSelector)));
      if (full.omitted_points) throw new Error("查询谱已截断，不能插入镜像谱图");
      var figure = {top_n:Math.min(20,Math.max(0,Number(topN.value)||0)),library_name:record.name,library_score:candidate.hit.score,
        mirror:true,query_name:info.file_name,run_label:info.file_name,rt_min:full.rt_min,library_record_id:record.id,score_scale:"0–1（非 NIST SI）",background_subtracted:true,
        mirror_query_peaks:record.peaks,library_sha256:state.library.sha256,record_id:record.id,language:"zh",
        figure_notes:["谱库 SHA " + state.library.sha256,
          "来源 " + (state.libraryIdentity.label || "用户谱库") + "；许可 " + metadataValue(record,["LICENSE","LICENCE"]),
          "上：查询谱；下：谱库参考（候选）；谱库得分非 NIST SI，非鉴定概率"]};
      var el = chartElement(relative(full.query_peaks).concat(relative(record.peaks).map(function(p){return [p[0],-p[1]];})),["m/z","Relative abundance"],{x:"m/z",y:"Relative abundance"},"tpl-ms-stick",info.file_name + " · 候选镜像",info,
        {x_label:"m/z",y_label:"Relative abundance (%)",normalize:"none",peak_annotations:[]});
      el.chart.data.source_info.ms_figure = figure;
      el.chart.data.source_info.ms_workbench.spectrum = {rt_min:full.rt_min,foreground_indices:full.foreground_indices,background_indices:full.background_indices};
      el.chart.data.source_info.ms_workbench.library_record = {library_sha256:state.library.sha256,record_id:record.id,name:record.name,metadata:record.metadata};
      await insertCharts([el],docId,[full.summary,candidate.summary]); status.textContent="已插入候选镜像谱图；查询在上、谱库在下，记录身份已写入图注元数据。";
    }));
    async function matchLibrary() {
        if (!state.library || !state.spectrum || !state.selected) throw new Error("请先加载谱库并选择一个引擎峰");
        if (!!ri.value !== !!riTol.value) throw new Error("RI 与 RI 容差须同时填写");
        if (state.spectrum.omitted_points) throw new Error("质谱预览已截断，请提高预览上限并重新选择峰后再检索");
        var body = {library_sha256:state.library.sha256, query_peaks:state.spectrum.query_peaks, centroided:true, ion_tol_da:Number(ionTol.value),group_duplicates:true};
        if (ri.value) { body.ri = Number(ri.value); body.ri_tol = Number(riTol.value); }
        candidates.textContent = "正在检索 RT " + fmt(state.spectrum.rt_min) + " min 的谱库候选…";
        var r;
        try { r = await post("chem/library/match", body); } catch(e) {
          if (e.status === 404) throw new Error("谱库缓存缺失，请重新加载 " + (state.libraryIdentity.path || state.libraryIdentity.label) + "（SHA " + state.library.sha256 + "）。" + e.message);
          throw e;
        }
        state.matchParameters = {ion_tol_da:body.ion_tol_da,ri:body.ri,ri_tol:body.ri_tol};
        state.lastHits=r.hits || [];state.candidate=null; mirror.replaceChildren(); metadata.replaceChildren();
        var ambiguity = r.ambiguity || {}, grouped = (r.hits || []).every(function(hit){return hit.group_id != null && hit.group_size != null;}) && ambiguity.top1_top2_distinct_gap !== undefined;
        var gapThreshold=r.summary && r.summary.parameters && r.summary.parameters.ambiguity_gap_threshold;
        if(gapThreshold == null)gapThreshold=.05; // Existing library documented empirical gap default.
        var distinctAmbiguous=ambiguity.distinct_candidate_count>1 && ambiguity.top1_top2_distinct_gap!=null && ambiguity.top1_top2_distinct_gap<gapThreshold;
        candidates.replaceChildren(node("p", {text:grouped ? "不同候选组 " + ambiguity.distinct_candidate_count + "；组间分差 " + fmt(ambiguity.top1_top2_distinct_gap) + "；" + (distinctAmbiguous ? "存在歧义" : "当前分差未提示歧义") + "（分差 <"+gapThreshold+" 为经验提示）；相似度不是鉴定概率。" : "当前服务尚未提供重复谱图分组及不同组分差；无法可靠展示去重候选歧义，请更新谱库模块。"}));
        var seen = new Set();
        (r.hits || []).forEach(function (hit) {
          if (grouped && seen.has(hit.group_id)) return; seen.add(hit.group_id);
          candidates.appendChild(button((hit.status_label || "候选") + " · " + hit.name + (hit.group_size > 1 ? " · ×" + hit.group_size + " 条相同谱图" : "") + " · 检索得分（非导入 SI） " + fmt(hit.score) + " · ΔRI " + fmt(hit.ri_delta),"candidate-" + (hit.record_id || hit.id),async function(){await chooseCandidate(hit); await saveRecord();}));
        });
        candidates.appendChild(technical({ambiguity:r.ambiguity,summary:r.summary}));
    }
    function metadataValue(record, keys) {
      var fields = record.metadata || {}, values = [];
      Object.keys(fields).forEach(function(k){if(keys.includes(k.toUpperCase())) values.push(Array.isArray(fields[k]) ? fields[k].join("；") : fields[k]);});
      return values.length ? values.join("；") : "未提供";
    }
    async function chooseCandidate(hit) {
      var id = hit.record_id == null ? hit.id : hit.record_id, r;
      state.candidate=null;mirror.replaceChildren();metadata.replaceChildren();
      try { r = await post("chem/library/record",{library_sha256:state.library.sha256,record_id:id}); }
      catch(e) { throw new Error(e.status === 404 ? "无法读取候选参考谱：当前服务可能尚未提供 chem/library/record，或谱库缓存已丢失；请更新模块或重新加载 " + (state.libraryIdentity.path || state.libraryIdentity.label) + "（SHA " + state.library.sha256 + "）。" : e.message); }
      if (!r.record || !Array.isArray(r.record.peaks) || !r.record.peaks.length) throw new Error("当前服务未返回候选完整参考谱，请更新 chem/library/record。");
      state.candidate={record:r.record,hit:hit,summary:r.summary};
      candidates.querySelectorAll("button").forEach(function(b){b.setAttribute("aria-pressed",String(b.getAttribute("data-testid")==="ms-candidate-"+id));});
      var record=r.record;
      metadata.replaceChildren(node("p",{text:"上：查询谱 " + info.file_name + " · RT " + fmt(state.spectrum.rt_min) + " min；下：谱库参考（候选） " + record.name}));
      var dl=node("dl",{className:"ms-metadata"});
      [["分子式",record.formula],["CAS",record.cas],["InChIKey",metadataValue(record,["INCHIKEY","CH$INCHIKEY"])],["保留指数 RI",record.ri],
        ["电离方式",metadataValue(record,["IONIZATION","IONISATION"])],["离子模式",metadataValue(record,["IONMODE"])],["能量",metadataValue(record,["COLLISIONENERGY","IONIZATIONENERGY","ELECTRONENERGY"])],
        ["许可",metadataValue(record,["LICENSE","LICENCE"])],["来源记录 ID",record.id],["同组来源记录",(hit.group_record_ids || [record.id]).join("、")]].forEach(function(pair){dl.append(node("dt",{text:pair[0]}),node("dd",{text:pair[1] == null || pair[1] === "" ? "未提供" : pair[1]}));});
      metadata.append(dl,technical({library_sha256:state.library.sha256,record:record,summary:r.summary})); drawMirror();
    }
    function drawMirror() {
      if (!state.candidate || !state.spectrum) return;
      plot(mirror,[{points:relative(state.spectrum.query_peaks),color:"#236ca4"},{points:relative(state.candidate.record.peaks).map(function(p){return [p[0],-p[1]];}),color:"#a34e26"}],{stick:true,label:"上：查询谱；下：谱库参考谱（候选） · m/z · 相对丰度 %"});
    }
    var insertSection = section("插入画布 · 完整分辨率 · 一次撤销");
    var wantChrom = input("insert-chrom", "", "checkbox"), wantSpec = input("insert-spectrum", "", "checkbox"); wantChrom.checked = wantSpec.checked = true;
    insertSection.append(field("插入当前色谱与勾选的峰标签",wantChrom),field("插入当前所选峰质谱",wantSpec),
      button("插入所选图表", "insert", async function () {
        var p = copy(state.parameters), elements = [], summaries = [];
        if (wantChrom.checked) {
          var c = await post("gcms/chromatogram", req(Object.assign({},p,state.chromParameters,{max_points:10000}),{template:state.chromTemplate || templateSelect.value}));
          if (c.chart.decimated) throw new Error("当前色谱超过路由完整输出上限（10000 点），不能以抽稀数据插图；请使用完整缓存导出接口。");
          var chromTemplate = template("tpl-gcms-tic-overlay","tpl-line"), columns = ["RT","Intensity"], mapping = {x:"RT",y:"Intensity"};
          var rows = c.chart.rows.map(function (r) { return r.slice(0,2); });
          if (Object.prototype.hasOwnProperty.call(global.FigPresets.template(chromTemplate).default_mapping || {},"group")) {
            columns.push("Run"); mapping.group = "Run"; rows.forEach(function (r) { r.push(info.file_name); });
          }
          var el = chartElement(rows, columns, mapping, chromTemplate, info.file_name + " · " + (state.chromParameters.kind || "tic").toUpperCase(), info,
            {x_label:"Retention time (min)",y_label:"Intensity (" + intensityUnit() + ")",normalize:"none",offset_each_series:null,peak_annotations:selectedLabels()});
          // Empirical display headroom for selected labels in the crowded 23 min region.
          if (selectedLabels().length) el.chart.axes.yMax = rows.reduce(function (m,r) { return Math.max(m,r[1]); },0)*1.4;
          elements.push(el); summaries.push(c.summary);
        }
        if (wantSpec.checked) {
          if (!state.spectrum) throw new Error("请先选择峰或 RT 并查看质谱");
          var s = await post("gcms/spectrum", req(Object.assign({},state.spectrumParameters,{max_points:10000}), Object.assign({template:state.spectrumTemplate},state.spectrumSelector)));
          if (s.omitted_points) throw new Error("质谱超过路由完整输出上限（10000 点），不能使用截断数据插图");
          var rows = relative(s.query_peaks), sticks = [];
          // Zero-return triples preserve the complete stick spectrum even with tpl-line fallback.
          rows.forEach(function (r) { sticks.push([r[0],0],r,[r[0],0]); });
          var specEl = chartElement(sticks,["m/z","Relative abundance"],{x:"m/z",y:"Relative abundance"},template("tpl-ms-stick","tpl-line"),info.file_name + " · RT " + fmt(s.rt_min),info,
            {x_label:"m/z",y_label:"Relative abundance (%)",normalize:"none",offset_each_series:null,peak_annotations:topLabels(rows).map(function (p) { return {x:p.x,label:p.label}; })});
          specEl.chart.data.source_info.ms_workbench.spectrum = {rt_min:s.rt_min, foreground_indices:s.foreground_indices, background_indices:s.background_indices};
          specEl.chart.data.source_info.ms_figure = {top_n:Math.min(20,Math.max(0,Number(topN.value)||0))};
          elements.push(specEl); summaries.push(s.summary);
        }
        if (!elements.length) throw new Error("请至少选择一种图表");
        await insertCharts(elements,docId,summaries); status.textContent = "已插入 " + elements.length + " 张完整分辨率图表；一次撤销可全部移除。";
      }));
    var overlayRuns = node("div", {"data-testid":"ms-overlay-runs"});
    var compositionSection = section("类别组成 · 显式报告规则");
    var compositionBasis = select([["area_pct_computed","按参考表全部积分峰面积计算 %"],["area_pct_reported","参考表报告的面积 %"]],"composition-basis");
    var compositionCondition = input("composition-condition","","number"), compositionUnit = input("composition-unit",""); compositionCondition.step = "any";
    var rulePreset = select([["none","不过滤"],["lab","课题组惯例：SI≥75 且按面积前 50"],["custom","自定义"]],"rule-preset");
    var ruleSI = input("rule-si","","number"), ruleTop = input("rule-top","","number"), ruleArea = input("rule-area","","number");
    ruleSI.min = ruleArea.min = 0; ruleSI.max = ruleArea.max = 100; ruleSI.step = ruleArea.step = "any"; ruleTop.min = 1; ruleTop.step = 1;
    var percentBasis = select([["of_total","占全部积分峰面积"],["renormalized","保留峰重新归一化为 100%"]],"rule-percent-basis");
    var missingSI = select([["error","阻止计算，补充 SI 后重试"],["skip_rule","缺列时跳过 SI 规则"]],"rule-missing-si");
    var compositionStatus = node("p",{role:"status","data-testid":"ms-composition-status",text:"默认不过滤；SI 阈值和前 50 为课题组惯例，不是统一标准。"});
    var compositionResults = node("div",{"data-testid":"ms-composition-results"});
    function clearComposition() { compositionResults.replaceChildren(); compositionStatus.textContent = "设置已变更，请重新预览报告规则。"; }
    function presetChanged() {
      ruleSI.value = rulePreset.value === "lab" ? "75" : "";
      ruleTop.value = rulePreset.value === "lab" ? "50" : ""; ruleArea.value = "";
      [ruleSI,ruleTop,ruleArea].forEach(function (c) { c.disabled = rulePreset.value !== "custom"; });
      clearComposition();
    }
    rulePreset.addEventListener("change",presetChanged); presetChanged();
    [ruleSI,ruleTop,ruleArea,percentBasis,missingSI,compositionBasis,compositionCondition,compositionUnit].forEach(function (c) { c.addEventListener("input",clearComposition); });
    function reportRule() {
      function optional(c, name, max, integer) {
        if (c.value === "") return null;
        var v = Number(c.value);
        if (!Number.isFinite(v) || v < (integer ? 1 : 0) || (max != null && v > max) || (integer && !Number.isInteger(v))) throw new Error(name + "数值无效");
        return v;
      }
      var si = optional(ruleSI,"最低 SI",100), top = optional(ruleTop,"前 N 个峰",null,true), area = optional(ruleArea,"最低面积 %",100);
      var label = rulePreset.value === "lab" ? "课题组惯例：SI≥75 且按面积前 50" : rulePreset.value === "none" ? "不过滤" :
        "自定义：" + [si == null ? null : "SI≥" + si,top == null ? null : "按面积前 " + top,area == null ? null : "面积≥" + area + "%"].filter(Boolean).join("；");
      return {min_similarity:si,similarity_scale:"0-100",top_n_by_area:top,min_area_pct:area,percent_basis:percentBasis.value,rule_label:label,on_missing_similarity:missingSI.value};
    }
    var reasonLabels = {similarity_below:"SI 低于阈值",missing_similarity:"缺少 SI",outside_top_n:"不在面积前 N",below_min_area_pct:"面积 % 低于阈值"};
    function compositionMissingRows(result,run) {
      if(Array.isArray(result.missing_rows))return result.missing_rows;
      return Object.keys(result.missing_rows || {}).flatMap(function(label){return result.missing_rows[label].map(function(row){
        return Object.assign({},run.peaks.find(function(p){return p.row===row;}),{run_label:label,row:row});
      });});
    }
    function totalsText(totals) {
      return Object.keys(totals || {}).map(function(label){var v=totals[label];
        return label + "：" + (typeof v === "number" ? fmt(v) : "组成合计 " + fmt(v.total) + "；原始面积合计 " + fmt(v.area) + "；百分比合计 " + fmt(v.percent_sum) + "%；输入峰 " + fmt(v.input_peak_count) + "；保留峰 " + fmt(v.peak_count) + "；缺失行数 " + (Array.isArray(v.missing_value_rows) ? v.missing_value_rows.length : fmt(v.missing_value_rows)));
      }).join("；");
    }
    async function compose() {
      compositionResults.replaceChildren();
      try {
        var run = currentReference();
        if (!run) throw new Error("请先导入并选择当前运行的参考峰表");
        if (compositionCondition.value === "" || !Number.isFinite(Number(compositionCondition.value))) throw new Error("请填写当前运行的数值条件；不会从文件名猜测实验条件");
        var rule = reportRule(), missing = rule.min_similarity != null ? run.peaks.filter(function (p) { return p.similarity == null; }) : [];
        if (compositionBasis.value === "area_pct_reported" && run.peaks.every(function (p) { return p.area_pct == null; })) {
          compositionResults.appendChild(node("p",{text:"缺失原表行：" + run.peaks.map(function(p){return p.row;}).join("、") + "；有效报告百分比总量：0（全部缺失）。"}));
          throw new Error("参考表的报告面积 % 全部含空值，不能把空值当作 0 插图；请选择按全部积分峰面积计算 %，或补齐报告值。");
        }
        if (missing.length && missingSI.value === "error") throw new Error("所选工作表有 " + missing.length + " 个峰缺少 SI（相似度）；当前行为为阻止计算。请补充 SI，或明确选择缺列时跳过 SI 规则（不表示 SI 合格）。未应用报告规则。");
        var label = run.run_label || run.sheet;
        compositionStatus.textContent = "正在计算报告规则与排除明细…";
        var r, legacyNote = "";
        var body = {runs:[{run_label:label,condition:Number(compositionCondition.value),condition_unit:compositionUnit.value,peaks:run.peaks,similarity_column:run.similarity_column,similarity_scale:run.similarity_scale,similarity_scale_ambiguous:run.similarity_scale_ambiguous,possible_duplicates:run.possible_duplicates||[]}],parameters:{basis:compositionBasis.value,unassigned_label:"未归类",report_rule:rule}};
        var legacyAllowed = rulePreset.value === "none" && percentBasis.value === "of_total" && compositionBasis.value === "area_pct_computed";
        try {
          r = await post("gcms/composition",body);
        } catch (e) {
          if (!legacyAllowed || e.status !== 400 || !/report_rule|组成参数只支持/.test(e.message)) throw new Error("报告规则未应用：当前服务拒绝此请求（可能尚不支持 report_rule）。" + e.message);
          delete body.parameters.report_rule;
          r = await post("gcms/composition",body);
        }
        var echo = r.report_rule;
        compositionResults.append(node("p",{text:"返回警告：" + (r.warnings || []).join("；"),className:"ms-warning","data-testid":"ms-composition-warnings"}),
          node("p",{text:"组成总量：" + totalsText(r.totals),"data-testid":"ms-composition-totals"}));
        var missingRows=compositionMissingRows(r,run);
        if (missingRows.length) {
          var missingTable=node("table"), mh=node("tr"); ["运行","缺失原表行","RT / min","候选名称"].forEach(function(v){mh.appendChild(node("th",{text:v}));});missingTable.appendChild(mh);
          missingRows.forEach(function(p){var tr=node("tr");[p.run_label,p.row,fmt(p.rt_min),p.name].forEach(function(v){tr.appendChild(node("td",{text:v == null ? "—" : v}));});missingTable.appendChild(tr);});
          compositionResults.appendChild(node("div",{className:"ms-table-scroll","data-testid":"ms-missing-rows"},[missingTable]));
        }
        if (!Array.isArray(r.chart_rows) || !r.chart_rows.length || !r.chart_rows.some(function(row){return Number.isFinite(row[2]) && row[2] > 0;})) throw new Error("组成结果为空或总量为零；已显示返回的缺失行、总量和警告，未插图。");
        // Phase-2 compatibility is limited to the explicit, mathematically unchanged no-filter case.
        if (!echo && legacyAllowed) {
          var totalArea = run.peaks.reduce(function (sum,p) { return sum + (p.area || 0); },0);
          if (!(totalArea > 0)) throw new Error("全部积分峰总面积为零，不能计算组成百分比。");
          legacyNote = "当前服务不支持 report_rule；仅按所选「不过滤」计算，未启用筛选。";
          r.report_rule = rule; r.excluded_peaks = []; r.kept_share_of_total = {}; r.kept_share_of_total[label] = 100;
          r.figure_notes = [legacyNote,"报告规则：不过滤；百分比口径：占全部积分峰面积",label + "：保留峰占全部积分峰面积 100%","面积 % 不等于质量分数或浓度；未应用响应因子"];
          r.summary = Object.assign({},r.summary,{ui_compatibility:legacyNote,report_rule:rule,figure_notes:r.figure_notes});
          echo = rule;
        }
        if (!echo || Object.keys(rule).some(function (k) { return echo[k] !== rule[k]; }) || !Array.isArray(r.excluded_peaks) || !r.kept_share_of_total || !Number.isFinite(r.kept_share_of_total[label]) || !Array.isArray(r.figure_notes) || !r.figure_notes.length) {
          throw new Error("报告规则未应用：当前服务未回显 report_rule 或缺少排除明细、保留占比、图注；可能忽略了规则，请更新服务后重试。未插图。");
        }
        compositionStatus.textContent = legacyNote + rule.rule_label + "；" + percentBasis.selectedOptions[0].textContent + "；面积 % ≠ 质量分数或浓度。" + r.figure_notes.filter(function (note) { return /未验证|缺少|跳过/.test(note); }).join("；");
        Object.keys(r.kept_share_of_total).forEach(function (label) { compositionResults.appendChild(node("p",{text:label + " · 保留峰占全部积分峰面积：" + fmt(r.kept_share_of_total[label]) + "%"})); });
        var excluded = node("table"), head = node("tr");
        ["运行","原表行","RT / min","候选名称","面积 %（全部积分峰）","排除原因"].forEach(function (v) { head.appendChild(node("th",{text:v})); }); excluded.appendChild(head);
        r.excluded_peaks.forEach(function (p) {
          var tr = node("tr"); [p.run_label,p.row,fmt(p.rt_min),p.name||"—",fmt(p.area_pct),(p.reasons||[]).map(function (v) { return reasonLabels[v] || v; }).join("；")].forEach(function (v) { tr.appendChild(node("td",{text:v})); }); excluded.appendChild(tr);
        });
        compositionResults.append(node("p",{text:"已排除 " + r.excluded_peaks.length + " 个峰"}),node("div",{className:"ms-table-scroll","data-testid":"ms-exclusions"},[excluded]),
          node("p",{text:r.figure_notes.join("；")}),technical({warnings:r.warnings,totals:r.totals,missing_rows:r.missing_rows,summary:r.summary}));
        status.textContent="组成预览已计算；请核对总量、缺失行与警告后插入。";
        return {result:r,run:run,missingRows:missingRows};
      } catch (e) { compositionStatus.textContent = e.message; throw e; }
    }
    compositionSection.append(node("div",{className:"ms-params"},[
      field("报告规则预设",rulePreset),field("最低相似度 SI / 0–100（空为不限）",ruleSI),field("按面积保留前 N 个（空为不限）",ruleTop),field("最低面积 %（空为不限）",ruleArea),
      field("筛选后的百分比分母",percentBasis),field("启用 SI 筛选但缺少 SI 时",missingSI),field("输入面积口径",compositionBasis),field("运行条件（数值，用户填写）",compositionCondition),field("条件单位（如 °C）",compositionUnit)]),
      node("p",{text:"课题组惯例须主动选择；不会把用户导出候选或引擎检索得分当作缺失的 SI。顺序：SI → 最低面积 % → 按面积前 N（同面积按 RT）→ 百分比口径 → 类别求和 → 可选小类合并。"}),
      button("预览报告规则与排除明细","composition-preview",compose),button("插入当前运行类别组成图", "composition-insert", async function () {
        var data = await compose(), r = data.result, run = data.run, label = run.run_label || run.sheet;
        // Returned omissions and totals must be reviewed before an insertion decision.
        var acknowledged = await new Promise(function(resolve){global.Ui.modal({title:"核对组成结果后插入",body:node("div",{},[
          node("p",{text:compositionStatus.textContent}),node("p",{text:"总量：" + totalsText(r.totals)}),
          node("p",{text:"缺失行：" + data.missingRows.map(function(p){return p.row;}).join("、")}),node("p",{text:(r.warnings || []).join("；")})]),
          actions:[{label:"返回复核",onClick:function(){resolve(false);}},{label:"确认插入组成图",primary:true,onClick:function(){resolve(true);}}],onClosed:function(){resolve(false);}});});
        if (!acknowledged) return;
        var el = chartElement(r.chart_rows,["Run","Category","Value"],{x:"Run",group:"Category",y:"Value"},template("tpl-gcms-class-composition","tpl-bar-stacked"),label + " · 类别面积组成（" + SOURCE + "）",info,
          {x_label:"实验条件（" + compositionUnit.value + "）",y_label:"Area (%) ≠ mass / concentration",normalize:"none",offset_each_series:null,peak_annotations:[],report_rule:r.report_rule,rule_label:r.report_rule.rule_label,figure_notes:r.figure_notes});
        el.chart.data.source_info.ms_workbench.reference = {source_label:SOURCE,workbook:state.reference.workbook,sheet:run.sheet,basis:compositionBasis.value};
        Object.assign(el.chart.data.source_info.ms_workbench,{report_rule:r.report_rule,rule_label:r.report_rule.rule_label,figure_notes:r.figure_notes,kept_share_of_total:r.kept_share_of_total,excluded_peaks:r.excluded_peaks});
        el.chart.data.source_info.ms_figure = {report_rule:r.report_rule,rule_label:r.report_rule.rule_label,figure_notes:r.figure_notes,caption:r.report_rule.rule_label,kept_share_of_total:r.kept_share_of_total};
        el.chart.data.source_info.ms_summary = {source_summary:r.summary};
        await insertCharts([el],docId,[r.summary]); status.textContent = "已插入当前运行类别组成；" + r.report_rule.rule_label + "；" + percentBasis.selectedOptions[0].textContent + "；面积 % ≠ 质量分数或浓度。";
      }),compositionStatus,compositionResults);
    insertSection.append(button("选择已打开的 GC-MS 运行", "overlay-runs-load", async function () {
      var runs = await openRuns(); overlayRuns.replaceChildren();
      runs.forEach(function (run,i) {
        var enabled = input("run-" + i,"","checkbox"), label = input("run-label-" + i,run.file_name.replace(/\.[^.]+$/,"")); enabled.checked = true;
        var row = node("div", {className:"ms-row"},[field(run.file_name,enabled),field("曲线标签",label)]); row.msRun = run; row.msEnabled = enabled; row.msLabel = label; overlayRuns.appendChild(row);
      });
    }), overlayRuns, button("插入多运行 TIC 叠图", "overlay-insert", async function () {
      var chosen = Array.from(overlayRuns.children).filter(function (row) { return row.msEnabled.checked; });
      if (chosen.length < 2) throw new Error("请至少选择两个 GC-MS 运行");
      var labels = chosen.map(function (r) { return r.msLabel.value.trim(); });
      if (labels.some(function (v,i) { return !v || labels.indexOf(v) !== i; })) throw new Error("曲线标签须非空且不重复");
      var rows = [], summaries = [];
      for (var row of chosen) {
        var r = await post("gcms/chromatogram", {sha256:row.msRun.ms_store.sha256,confirmed:true,parameters:{kind:"tic",baseline_method:"none",smooth_window:0,max_points:10000}});
        if (r.chart.decimated) throw new Error("运行 " + row.msLabel.value + " 超过完整输出上限；未插图");
        var max = r.chart.rows.reduce(function (m,p) { return Math.max(m,p[1]); },0) || 1;
        r.chart.rows.forEach(function (p) { rows.push([p[0],p[1]/max,row.msLabel.value.trim()]); }); summaries.push(r.summary);
      }
      var el = chartElement(rows,["RT","Intensity","Run"],{x:"RT",y:"Intensity",group:"Run"},template("tpl-gcms-tic-overlay","tpl-xrd-stack"),"GC-MS TIC 多运行叠图",info,
        {x_label:"Retention time (min)",y_label:"Relative TIC + offset",normalize:"max_to_unity",offset_each_series:1.2,peak_annotations:[]});
      el.chart.data.source_info.ms_workbench.runs = chosen.map(function (row) { return {sha256:row.msRun.ms_store.sha256,label:row.msLabel.value.trim()}; });
      el.chart.data.source_info.ms_workbench.data_transformation = "每运行 TIC 除以本运行最大值；完整点数，原信号保留在扫描缓存";
      await insertCharts([el],docId,summaries); status.textContent = "已插入完整 TIC 叠图；每条归一化到 1，垂直间距 1.2 为经验显示默认值。";
    }));
    function intensityUnit() { return info.acquisition && info.acquisition.intensity_unit || "输入强度单位"; }
    function relative(points) { var max = points.reduce(function (m,p) { return Math.max(m,p[1]); },0) || 1; return points.map(function (p) { return [p[0],p[1]/max*100]; }); }
    function topLabels(points) { return points.slice().sort(function (a,b) { return b[1]-a[1]; }).slice(0,Math.max(0,Math.min(20,Number(topN.value)||0))).map(function (p) { return {x:p[0],y:p[1],label:fmt(p[0])}; }); }
    topN.addEventListener("input", drawSpectrum);
  function drawSpectrum() {
      if (!state.spectrum) return;
      var pts = relative(state.spectrum.query_peaks);
      var formatMz = mzFormatter(pts);
      plot(spec,[{points:pts}],{stick:true,label:"m/z · 相对丰度 (%)",formatX:formatMz,
        labels:topLabels(pts).map(function (p) { return {x:p.x,y:p.y,label:formatMz(p.x)}; })});
    }
    function selectedLabels() {
      return state.peaks.filter(function (p) { return p.msLabel; }).map(function (p) { return {x:p.rt_min,label:"RT " + fmt(p.rt_min)}; });
    }
    function mzFormatter(points) {
      var values = points.map(function (p) { return p[0]; });
      var nominal = values.length > 0 && values.every(function (v) { return Math.abs(v - Math.round(v)) <= 0.01; }) &&
        new Set(values.map(Math.round)).size === values.length;
      if (nominal) return function (v) { return String(Math.round(v)); };
      var unitResolution = values.length > 0 && values.every(function (v) { return Math.abs(v - Math.round(v * 10) / 10) < 1e-7; });
      if (unitResolution) return function (v) { return Number(v).toFixed(1); };
      var decimals = Math.min(8, values.reduce(function (max, v) {
        var parts = String(v).toLowerCase().split("e"), fraction = (parts[0].split(".")[1] || "").length;
        return Math.max(max, fraction - (Number(parts[1]) || 0));
      }, 1));
      return function (v) { return Number(v).toFixed(decimals); };
    }
    function currentReference() { return sheet.value === "" ? null : state.reference && state.reference.runs[Number(sheet.value)]; }
    async function compareReference() {
      state.comparison = null; renderPeaks();
      var run=currentReference();
      if (!run || !state.peaks.length || state.next != null) return;
      var tolerance=Number(refTolerance.value);
      if (refTolerance.value === "" || !Number.isFinite(tolerance) || tolerance < 0) throw new Error("参考 RT 容差须为非负数，单位 min");
      refNote.textContent="正在按 ±" + tolerance + " min 一对一关联…";
      try {
        var r=await post("gcms/compare-reference",req(Object.assign({},state.parameters,{rt_tolerance_min:tolerance}),{template:state.analysisTemplate,reference_peaks:run.peaks}));
        if (!Array.isArray(r.matches)) throw new Error("当前服务未返回一对一参考关联明细，请更新 gcms/compare-reference");
        if (run !== currentReference() || tolerance !== Number(refTolerance.value)) return;
        state.comparison=r; renderPeaks();
      } catch(e) { refNote.textContent=e.status===404 ? "当前服务尚未提供 gcms/compare-reference；未关联任何参考行，请更新参考比较模块。" : e.message; throw e; }
    }
    function linkedReferences() {
      var associates = {};
      if (state.comparison) state.comparison.matches.forEach(function(m) {
        if (m.engine_peak) (associates[m.engine_peak.id] || (associates[m.engine_peak.id]=[])).push(m.reference);
      });
      return associates;
    }
    function renderReferenceLinks() {
      referenceRows.replaceChildren();
      var run=currentReference(), stem=info.file_name.replace(/\.[^.]+$/,"").toLowerCase();
      var matchedName=run && String(run.run_label || run.sheet).toLowerCase()===stem;
      var sameSheetExists=state.reference && state.reference.runs.some(function(r){return String(r.run_label || r.sheet).toLowerCase()===stem;});
      mismatch.hidden=!state.reference || matchedName;
      mismatch.textContent=(!run && sameSheetExists ? "尚未选择工作表：当前运行 " : "样品名不一致：当前运行 ") + info.file_name + "；工作簿 " + (state.reference && state.reference.workbook.file_name) + (run ? "；已选择 " + run.sheet + "，请核对样品来源。" : "；" + (sameSheetExists ? "" : "无同名工作表，") + "未选择、未关联，请显式选择。") ;
      if (!run) {
        refNote.textContent=state.reference ? "未找到或未选择同名工作表，请选择。现有工作表：" + state.reference.runs.map(function(r){return r.sheet;}).join("、") : SOURCE + "；尚未导入参考表。";
        return;
      }
      refNote.textContent=SOURCE + "；当前工作表 " + run.sheet + "，" + run.peaks.length + " 行。SI 列：" + (run.similarity_column || "未提供（缺失不等于 0）") + "；RT 容差 ±" + refTolerance.value + " min（经验默认值 0.05），一对一；RT 相符不等于同物质。" + (!state.comparison ? "尚未关联，请加载全部峰并重新关联。" : "匹配 " + state.comparison.matches.filter(function(m){return m.engine_peak;}).length + "；未匹配 " + state.comparison.matches.filter(function(m){return !m.engine_peak;}).length + "。");
      refDetails.textContent=JSON.stringify({summary:state.reference.summary,skipped_sheets:state.reference.skipped_sheets,warnings:run.warnings,possible_duplicates:run.possible_duplicates,comparison:state.comparison && state.comparison.summary},null,2);
      if (!state.comparison) return;
      var t=node("table"), head=node("tr"); ["复核","原表行 / RT","参考候选","关联状态","引擎峰 / ΔRT（参考−引擎）","竞争参考行","重复积分提示"].forEach(function(v){head.appendChild(node("th",{text:v}));}); t.appendChild(head);
      state.comparison.matches.forEach(function(m){
        var engine=m.engine_peak, candidates=engine ? run.peaks.filter(function(r){return Math.abs(r.rt_min-engine.rt_min)<=Number(refTolerance.value);}) : [];
        var review=input("review-"+m.reference_index,"","checkbox"); review.checked=state.reviewed.some(function(r){return r.reference_index===m.reference_index;});
        review.onchange=function(){state.reviewed=state.reviewed.filter(function(r){return r.reference_index!==m.reference_index;});if(review.checked)state.reviewed.push({reference_index:m.reference_index,row:m.reference.row,engine_peak_id:engine ? engine.id : null});saveRecord().catch(fail);};
        var tr=node("tr",{"data-reference-index":m.reference_index},[node("td",{},[review])]);
        [m.reference.row + " / " + fmt(m.reference.rt_min),m.reference.name || m.reference.name_zh || "—",
          engine ? (candidates.length>1 || m.engine_candidates_within_tolerance>1 ? "已一对一分配；有多个候选，待核对" : "容差内一对一分配") : (m.engine_candidates_within_tolerance ? "未匹配：容差内峰已分配给其他参考（竞争）" : "未匹配：容差内无引擎峰"),
          engine ? engine.id + " / " + fmt(m.reference.rt_min-engine.rt_min) : "—",candidates.length>1 ? candidates.map(function(r){return r.row;}).join("、") : "—",duplicateNote(m.reference,run)].forEach(function(v,i){tr.appendChild(node("td",{text:v,className:i===5 && v ? "ms-duplicate" : ""}));});
        t.appendChild(tr);
      }); referenceRows.appendChild(t);
    }
    function duplicateNote(ref, run) {
      var others = (run && run.possible_duplicates || []).filter(function (pair) { return pair.row_a === ref.row || pair.row_b === ref.row; })
        .map(function (pair) { return pair.row_a === ref.row ? pair.row_b : pair.row_a; });
      // Older imports provide only warning text; use its explicit source row numbers.
      if (!others.length) (run && run.warnings || []).filter(function (w) { return /可能重复\/重叠积分/.test(w); }).forEach(function (w) {
        var rows = Array.from(w.matchAll(/第\s*(\d+)\s*行/g)).map(function (m) { return Number(m[1]); });
        if (rows.includes(ref.row)) others = others.concat(rows.filter(function (r) { return r !== ref.row; }));
      });
      return others.length ? "原表行 " + ref.row + " ↔ " + Array.from(new Set(others)).join("、") + "：可能重复/重叠积分（均保留）" : "";
    }
    function engineAreaPct(p) {
      var total = state.peaks.reduce(function (s,p) { return s + p.area; },0);
      return p.area_pct != null ? p.area_pct : p.area_percent != null ? p.area_percent : state.next == null && total > 0 ? p.area/total*100 : null;
    }
    function exportLinkedCsv() {
      var run = currentReference();
      if (!state.peaks.length || state.next != null || (run && !state.comparison)) throw new Error("请加载全部引擎峰；选择参考表后须先按容差完成关联再导出 CSV");
      var associates = linkedReferences();
      var rows = [["引擎来源文件","引擎峰ID","引擎RT_min","引擎面积_输入强度乘min","引擎面积_pct","引擎峰高","引擎S_N","引擎FWHM_min","引擎拖尾因子","引擎告警",
        "参考来源","参考工作簿","参考工作表","参考原表行","参考RT_min","参考峰面积_原文件单位","参考面积_pct_文件原值","参考面积_pct_按全部峰计算","参考Name_候选","参考化学名","参考化学式","参考类别","参考SI_原文件尺度","参考SI列名","参考SI尺度","关联deltaRT_min_参考减引擎","参考重复积分提示","积分来源","积分起点_min","积分终点_min","关联状态","参考RT容差_min","已复核"]];
      function csvRow(p,r,source,linkStatus) {
        rows.push([info.file_name,p && p.id,p && p.rt_min,p && p.area,p && source === "引擎原始积分" ? engineAreaPct(p) : null,p && p.height,p && p.snr,p && p.fwhm_min,p && p.tailing_usp,p ? (p.warnings||[]).join("；") : "",
          r ? SOURCE : "",r ? state.reference.workbook.file_name : "",r ? run.sheet : "",r && r.row,r && r.rt_min,r && r.area,r && r.area_pct,r && r.area_pct_computed,
          r && r.name,r && r.name_zh,r && r.formula,r && r.category,r && r.similarity,r ? run.similarity_column : "",r ? run.similarity_scale : "",r && p ? r.rt_min-p.rt_min : null,r ? duplicateNote(r,run) : "",
          source,p && p.start_min,p && p.end_min,linkStatus,refTolerance.value,r ? state.reviewed.some(function(v){return v.row === r.row;}) : false]);
      }
      state.peaks.forEach(function (p) {
        (associates[p.id] && associates[p.id].length ? associates[p.id] : [null]).forEach(function (r) {
          csvRow(p,r,"引擎原始积分",r ? "容差内一对一" : "无参考匹配");
        });
      });
      if(state.comparison) state.comparison.matches.filter(function(m){return !m.engine_peak;}).forEach(function(m){csvRow(null,m.reference,"","未匹配参考" + (m.engine_candidates_within_tolerance ? "（竞争）" : "（容差外）"));});
      state.manuals.forEach(function(m){csvRow(m.result.peak,null,"手动积分","保留原积分，单独列出，不重复求和");});
      var csv = "\ufeff" + rows.map(function (row) { return row.map(function (v) { return '"' + String(v == null ? "" : v).replace(/"/g,'""') + '"'; }).join(","); }).join("\r\n");
      var url = URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"}));
      var a = node("a",{href:url,download:info.file_name.replace(/\.[^.]+$/,"") + "-linked-peaks.csv"});
      document.body.appendChild(a); a.click(); a.remove(); setTimeout(function () { URL.revokeObjectURL(url); },1000);
      status.textContent = "已导出关联峰表 CSV；含未匹配参考、积分来源和手动积分；原积分与手动积分不可重复求和。";
    }
    function renderPeaks() {
      var t = node("table"), header = node("tr");
      ["标注","引擎 RT / min","引擎面积 / 强度·min","引擎面积 %","参考 Name（候选）","参考化学名","参考类别","参考 SI（原尺度）","ΔRT / min（参考−引擎）","参考重复积分提示","引擎峰高","引擎 S/N","参考化学式","FWHM / min","拖尾因子","引擎告警"].forEach(function (v) { header.appendChild(node("th", {text:v})); }); t.appendChild(header);
      var refs = currentReference(), associates = linkedReferences();
      var complete = state.next == null;
      var common = state.peaks.length ? (state.peaks[0].warnings || []).filter(function (warning) {
        return state.peaks.every(function (peak) { return (peak.warnings || []).indexOf(warning) >= 0; });
      }) : [];
      commonPeakWarnings.hidden = !common.length;
      commonPeakWarnings.textContent = common.length ? "所有已加载峰的共同告警：" + common.join("；") : "";
      state.peaks.forEach(function (p) {
        var mark = input("label-" + p.id,"","checkbox"); mark.checked = !!p.msLabel; mark.onchange = function () { p.msLabel = mark.checked; saveRecord().catch(fail); };
        var choose = button(fmt(p.rt_min), "peak-" + p.id, function () { return spectrum(p); });
        var row = node("tr", {"data-peak-id":p.id, "aria-selected":state.selected && state.selected.id === p.id ? "true" : "false"},[node("td",{},[mark]),node("td",{},[choose])]);
        var references = associates[p.id] || [];
        var specificWarnings = (p.warnings || []).filter(function (warning) { return common.indexOf(warning) < 0; });
        function annotations(key) { return references.map(function (r) { return r[key] == null || r[key] === "" ? "—" : r[key]; }).join("\n"); }
        var values = [fmt(p.area),engineAreaPct(p) == null ? "待全部分页加载" : fmt(engineAreaPct(p)),annotations("name"),annotations("name_zh"),annotations("category"),annotations("similarity"),
          references.map(function (r) { return fmt(r.rt_min-p.rt_min); }).join("\n"),references.map(function (r) { return duplicateNote(r,refs); }).filter(Boolean).join("\n"),
          fmt(p.height),fmt(p.snr),annotations("formula"),fmt(p.fwhm_min),fmt(p.tailing_usp),specificWarnings.join("；")];
        values.forEach(function (v,i) { row.appendChild(node("td",{text:v,className:i === 7 && v ? "ms-duplicate" : ""})); }); t.appendChild(row);
      });
      table.replaceChildren(t); more.hidden = state.next == null;
      areaNote.textContent = "面积单位：输入强度×min；面积 % ≠ 质量分数或浓度（未校正响应因子）。" + (complete ? " 本次检测峰面积归一化。" : " 峰表尚有分页，加载完成后计算全局面积 % 并按容差一对一关联。") + (state.noiseDefinition || "");
      renderReferenceLinks();
    }
    async function detect(offset) {
      if (offset === 0) {
        if (state.checked !== JSON.stringify(params())) throw new Error("参数已变化，请重新预检并确认");
        state.parameters = copy(params()); state.analysisTemplate = templateSelect.value; state.peaks = []; state.selected = null; state.spectrum = null; state.spectrumRequest++; spec.replaceChildren(); candidates.replaceChildren();
        state.comparison=null; state.reviewed=[]; state.candidate=null; state.matchParameters=null; mirror.replaceChildren(); metadata.replaceChildren(); boundStart.value=boundEnd.value="";
      }
      status.textContent = "正在检测峰…";
      var r = await post("gcms/peaks",req(state.parameters,{offset:offset,template:state.analysisTemplate}));
      state.peaks = state.peaks.concat(r.peaks); state.next = r.next_offset; state.noiseDefinition = r.noise_definition;
      state.chart = r.chart; state.chromParameters = copy(state.parameters); state.chromTemplate = state.analysisTemplate; kind.value = state.parameters.kind; state.range = null;
      renderPeaks(); drawChrom(); status.textContent = "已加载 " + state.peaks.length + " 个峰" + (r.next_offset == null ? "（完整峰表）" : "（还有下一页）") + "；" + (r.warnings || []).join("；");
      if (state.next == null) await compareReference();
      await saveRecord();
    }
    async function loadChrom() {
      var p = Object.assign({},params(),{kind:kind.value,ions:kind.value === "eic" ? ions.value.split(/[,，\s]+/).filter(Boolean).map(Number) : [],tolerance:Number(tolerance.value),tolerance_unit:toleranceUnit.value});
      var r = await post("gcms/chromatogram",req(p)); state.chart = r.chart; state.chromParameters = p; state.chromTemplate = templateSelect.value; state.range = null; drawChrom();
      status.textContent = kind.value.toUpperCase() + " · " + (r.chart.decimated ? "抽稀预览" : "完整色谱预览") + " " + r.chart.rows.length + " / " + r.chart.total_scans + " 扫描；更改检测信号请在参数卡中修改 kind / ions 并重新确认。";
    }
    async function spectrum(peak, rt) {
      var token = ++state.spectrumRequest;
      var p = state.peaks.length ? copy(state.parameters) : params();
      var selector = peak ? {peak_id:peak.id} : {rt_min:rt};
      status.textContent = "正在读取峰质谱…";
      var selectedTemplate = state.peaks.length ? state.analysisTemplate : templateSelect.value;
      var r = await post("gcms/spectrum",req(p,Object.assign({template:selectedTemplate},selector)));
      if (token !== state.spectrumRequest) return;
      state.selected = peak; state.spectrum = r; state.spectrumSelector = selector; state.spectrumParameters = p; state.spectrumTemplate = selectedTemplate; rtInput.value = Number(r.rt_min).toFixed(3);
      state.candidate=null; state.matchParameters=null; mirror.replaceChildren(); metadata.replaceChildren();
      boundStart.value=peak && peak.start_min != null ? peak.start_min : ""; boundEnd.value=peak && peak.end_min != null ? peak.end_min : "";
      candidates.replaceChildren(); drawSpectrum(); drawChrom(); renderPeaks();
      windows.textContent = "RT " + fmt(r.rt_min) + " min；前景扫描 " + JSON.stringify(r.foreground_indices) + "；背景扫描 " + JSON.stringify(r.background_indices) + "（橙带按平均扫描间隔近似定位，准确位置以上述扫描下标为准）；" + (r.warnings || []).join("；") + (r.omitted_points ? "；预览省略 " + r.omitted_points + " 个离子" : "") + "；查询质量模式：" + (r.query_mode_resolved || "当前服务未回显 query_mode_resolved，请更新引擎核对分箱") + (r.spectrum_bin_da == null ? "" : "；实际分箱 " + r.spectrum_bin_da + " Da");
      status.textContent = "峰质谱已显示；" + r.query_peaks.length + " 个质量棒。";
      await saveRecord();
    }
    async function integrate(request) {
      if (!request) {
        if (!state.selected || !state.analysisTemplate) throw new Error("请先确认参数并选择一个引擎峰，再修改积分边界");
        var start=Number(boundStart.value),end=Number(boundEnd.value);
        if (boundStart.value==="" || boundEnd.value==="" || !Number.isFinite(start) || !Number.isFinite(end) || start>=end) throw new Error("积分起点必须小于终点，单位 min");
        request={sha256:sha,start_min:start,end_min:end,baseline:manualBaseline.value,peak_id:state.selected.id,parameters:copy(state.parameters),template:state.analysisTemplate,confirmed:true};
      }
      var r;
      try { r=await post("gcms/integrate",request); }
      catch(e) { throw new Error(e.status===404 ? "当前服务尚未提供 gcms/integrate；请集成单峰积分模块后重试，原积分已保留。" : e.message); }
      if (!r.peak || r.peak.manual !== true || !r.chart || !(Array.isArray(r.chart.rt) && Array.isArray(r.chart.baseline) && Array.isArray(r.chart.corrected) || Array.isArray(r.chart.rows) && Array.isArray(r.chart.columns))) throw new Error("当前服务未返回手动积分及曲线，请更新 gcms/integrate；原积分已保留。");
      if(state.selected && request.peak_id===state.selected.id){boundStart.value=request.start_min;boundEnd.value=request.end_min;}
      state.manuals.push({request:copy(request),result:r}); renderIntegrations(); drawChrom();
      status.textContent="手动积分已计算；原始与手动结果均保留，面积单位为输入强度×min。";
    }
    function renderIntegrations() {
      integrationResults.replaceChildren();
      var t=node("table"),h=node("tr"); ["积分来源","原峰 ID","起点 / min","终点 / min","面积 / 输入强度·min","峰高","告警"].forEach(function(v){h.appendChild(node("th",{text:v}));}); t.appendChild(h);
      state.manuals.forEach(function(m){
        [m.result.original || state.peaks.find(function(p){return p.id===m.request.peak_id;}),m.result.peak].forEach(function(p,i){
          if (!p) return;
          var tr=node("tr",{"data-integration-source":i ? "manual" : "engine"});
          [i ? "手动积分" : "引擎原始积分",m.request.peak_id,fmt(p.start_min),fmt(p.end_min),fmt(p.area),fmt(p.height),(p.warnings||[]).join("；")].forEach(function(v){tr.appendChild(node("td",{text:v}));}); t.appendChild(tr);
        });
      });
      integrationResults.append(t);
      if(state.manuals.length) integrationResults.appendChild(technical(state.manuals.map(function(m){return m.result.summary;})));
    }
    function drawChrom() {
      if (!state.chart) return;
      var bands = [], check = state.validation;
      if (state.spectrum && check && check.scan_count > 1) {
        var range = check.rt_range_min, dt = (range[1]-range[0])/(check.scan_count-1), indices = state.spectrum.background_indices;
        // shortcut: irregular scan axes use approximate band RT; exact scan indices are printed below.
        indices.forEach(function (i) { bands.push([range[0]+(i-0.5)*dt,range[0]+(i+0.5)*dt]); });
      }
      var chart=state.chart, series=[], bounds=[];
      var columns=chart.columns || [];
      ["raw","baseline","corrected"].forEach(function(key,i){var ix=columns.indexOf(key);if(ix>=0)series.push({points:chart.rows.map(function(r){return [r[0],r[ix]];}),color:["#236ca4","#a34e26","#367d57"][i]});});
      if(!series.length)series.push({points:chart.rows.map(function(r){return [r[0],r[1]];})});
      var manual=state.manuals.slice().reverse().find(function(m){return state.selected && m.request.peak_id===state.selected.id;});
      if(manual) {
        var mc=manual.result.chart;
        if (Array.isArray(mc.rt) && Array.isArray(mc.baseline) && Array.isArray(mc.corrected)) {
          series.push({points:mc.rt.map(function(rt,i){return [rt,mc.baseline[i]];}),color:"#a34e26"},{points:mc.rt.map(function(rt,i){return [rt,mc.corrected[i]];}),color:"#367d57"});
        } else if(Array.isArray(mc.rows) && Array.isArray(mc.columns)) {
          ["baseline","corrected"].forEach(function(key,i){var ix=mc.columns.indexOf(key);if(ix>=0)series.push({points:mc.rows.map(function(r){return [r[0],r[ix]];}),color:["#a34e26","#367d57"][i]});});
        }
      }
      if(state.selected && boundStart.value!=="" && boundEnd.value!=="") bounds=[Number(boundStart.value),Number(boundEnd.value)];
      var drawing = plot(chrom,series,{range:state.range,label:"Retention time (min) · " + (state.chromParameters.kind || "tic").toUpperCase() + (state.chart.decimated ? "（抽稀预览）" : ""),cursor:state.spectrum && state.spectrum.rt_min,bands:bands,bounds:bounds,originalBounds:state.selected ? [state.selected.start_min,state.selected.end_min] : []});
      if (!drawing) return;
      var start = null;
      drawing.svg.addEventListener("pointerdown",function (e) { if(e.button !== 0) return; start = {rt:drawing.at(e),shift:e.shiftKey,clientX:e.clientX,bound:e.target.getAttribute("data-ms-bound")}; drawing.svg.setPointerCapture(e.pointerId); });
      drawing.svg.addEventListener("pointermove",function(e){
        if(!start || start.bound==null) return;
        var v=drawing.at(e),line=drawing.svg.querySelector('[data-ms-bound="'+start.bound+'"]'),px=58+(v-drawing.lo)/(drawing.hi-drawing.lo)*680;
        (start.bound==="0" ? boundStart : boundEnd).value=v.toFixed(6);
        line.setAttribute("x1",px);line.setAttribute("x2",px);line.setAttribute("aria-valuenow",v);
      });
      drawing.svg.querySelectorAll("[data-ms-bound]").forEach(function(line){line.addEventListener("keydown",function(e){
        if(e.key!=="ArrowLeft" && e.key!=="ArrowRight")return;
        e.preventDefault();e.stopPropagation();var c=line.getAttribute("data-ms-bound")==="0"?boundStart:boundEnd;
        c.value=(Number(c.value)+(e.key==="ArrowLeft"?-1:1)*.001).toFixed(6);drawChrom();
      });});
      drawing.svg.addEventListener("pointerup",function (e) {
        if (!start) return; var end = drawing.at(e), from = start; start = null;
        if(from.bound!=null){(from.bound==="0"?boundStart:boundEnd).value=end.toFixed(6);drawChrom();return;}
        if (from.shift) { setRange(drawing.lo + from.rt-end,drawing.hi + from.rt-end); return; }
        var between = state.peaks.filter(function (p) { return p.rt_min >= Math.min(from.rt,end) && p.rt_min <= Math.max(from.rt,end); });
        var peak = Math.abs(e.clientX-from.clientX) > 5 && between.length ? between.reduce(function (a,b) { return a.height > b.height ? a : b; }) : null;
        spectrum(peak,end).catch(fail);
      });
      drawing.svg.addEventListener("wheel",function (e) {
        e.preventDefault(); var at = drawing.at(e), factor = e.deltaY > 0 ? 1.25 : 0.8;
        setRange(at+(drawing.lo-at)*factor,at+(drawing.hi-at)*factor);
      },{passive:false});
    }
    function setRange(lo, hi) {
      var rows = state.chart.rows, min = rows[0][0], max = rows[rows.length-1][0], span = Math.min(max-min,hi-lo);
      lo = Math.max(min,Math.min(max-span,lo)); state.range = [lo,lo+span]; drawChrom();
    }
    var modal = global.Ui.modal({title:"质谱工作台 · " + info.file_name,className:"ms-modal",body:root,actions:[{label:"关闭"}]});
    (async function () {
      var check = await validate(true);
      overview.append(node("strong",{text:info.file_name}),node("p",{text:"扫描 " + check.scan_count + " · RT " + check.rt_range_min.map(fmt).join("–") + " min · m/z " + (check.mass_range||[]).map(fmt).join("–") + " · 质心证据：" + (check.centroided ? "缓存全部为质心谱" : "轮廓或状态未确认，请依据采集记录确认")}),
        node("p",{text:"导入块：" + (info.ms_blocks||info.blocks||[]).map(function (b) { return b.label || b.id; }).join(" / ") + "；" + ((info.ms_block_previews||[]).length ? "下图保留导入块的实测 TIC / BPC；联动分析使用扫描缓存重建信号。" : "没有导入块预览，下图由扫描缓存重建 TIC / BPC。")}),
        node("p",{text:"读取告警：" + (info.reader_warnings||[]).join("；")}),
        technical({sha256:sha,instrument:info.instrument,acquisition:info.acquisition,ms_store:info.ms_store}));
      if (!check.valid) return;
      var data = await Promise.all(["tic","bpc"].map(function (k) { return post("gcms/chromatogram",req({kind:k,baseline_method:"none",smooth_window:0,max_points:1200})); }));
      state.overview = data; state.chart = data[0].chart; state.chromParameters = {kind:"tic",baseline_method:"none",smooth_window:0};
      var previews = data.map(function (d,i) {
        var block = (info.ms_block_previews||[]).find(function (b) { return b.kind === ["tic","bpc"][i]; });
        return block || {rows:d.chart.rows.map(function (r) { return [r[0],r[1]]; }),decimated:d.chart.decimated};
      });
      plot(overviewPlot,previews.map(function (d) { return {points:d.rows}; }),{label:"Retention time (min) · TIC 蓝 / BPC 棕（" + (previews.some(function (d) { return d.decimated; }) ? "抽稀预览" : "完整色谱预览") + "；强度为输入单位）"}); drawChrom();
      status.textContent = "TIC / BPC 已显示；预检通过，尚未检测峰。";
      if (saved) await restoreRecord();
    })().catch(function(e){if(e.status===404)recoveryNote("扫描缓存缺失，请重新导入原始文件 " + info.file_name + "（SHA " + sha + "）。");fail(e);}).finally(function(){root.classList.remove("ms-loading");root.setAttribute("aria-busy","false");});
    async function restoreRecord() {
      state.restoring=true; status.textContent="正在从缓存恢复已确认的工作台记录…";
      try {
        if(saved.workbook) {
          state.workbookIdentity=saved.workbook; refTolerance.value=saved.workbook.tolerance_min;
          try {
            var body=await workbookCache(saved.workbook.sha256);
            if(!body)throw new Error("浏览器中没有对应工作簿缓存");
            var r=await post("gcms/peak-table/import",body);
            if(r.workbook.sha256!==saved.workbook.sha256)throw new Error("工作簿 SHA 不符");
            setReference(r,saved.workbook.sheet);
          } catch(e){recoveryNote("参考表缓存缺失或无法读取，请重新导入 " + saved.workbook.file_name + "，工作表「" + (saved.workbook.sheet || "未选择") + "」，SHA " + saved.workbook.sha256 + "。" + e.message);}
        }
        if(saved.detected || saved.selected) {
          state.explicitSpectrumBin=Object.prototype.hasOwnProperty.call(saved.parameters,"spectrum_bin_da");
          templateSelect.value=saved.template; renderParameters(saved.parameters);var check=await validate(false);
          if(!check.valid)throw new Error("保存参数的预检不通过，请核对后重新确认");
          if(saved.detected){await detect(0);while(state.next!=null)await detect(state.next);}
          state.peaks.forEach(function(p){p.msLabel=(saved.labels || []).includes(p.id);});
        }
        if(saved.selected)await spectrum(state.peaks.find(function(p){return p.id===saved.selected.peak_id;}) || null,saved.selected.rt_min);
        state.reviewed=(saved.reviewed_links || []).filter(function(r){return state.comparison && state.comparison.matches.some(function(m){return m.reference_index===r.reference_index && (m.engine_peak ? m.engine_peak.id : null)===r.engine_peak_id;});});
        state.pendingManuals=[];
        for(var request of saved.manual_integrations || []) {
          try{await integrate(request);}catch(e){state.pendingManuals.push(request);recoveryNote("未能恢复一条手动积分（"+request.start_min+"–"+request.end_min+" min）："+e.message);}
        }
        if(saved.library) {
          state.libraryIdentity=saved.library;state.library={sha256:saved.library.sha256};libPath.value=saved.library.path || "";libFormat.value=saved.library.format;
          libraryStatus.textContent="已恢复谱库身份：" + saved.library.label + "；SHA " + saved.library.sha256;
          try {
            if(state.spectrum && state.selected) {
              if(saved.match){ionTol.value=saved.match.ion_tol_da;ri.value=saved.match.ri == null ? "" : saved.match.ri;riTol.value=saved.match.ri_tol == null ? "" : saved.match.ri_tol;}
              await matchLibrary();
              if(saved.candidate != null)await chooseCandidate(state.lastHits.find(function(hit){return (hit.record_id == null ? hit.id : hit.record_id)===saved.candidate;}) || {record_id:saved.candidate});
            } else {
              await post("chem/library/match",{library_sha256:saved.library.sha256,query_peaks:[[43,1]],centroided:true,top:1});
            }
          } catch(e){libraryStatus.textContent=e.message;recoveryNote("谱库无法恢复，请重新加载 " + (saved.library.path || saved.library.label) + "（SHA " + saved.library.sha256 + "）。" + e.message);}
        }
        renderPeaks();renderIntegrations();drawChrom();
        status.textContent="已从缓存恢复工作台记录："+state.peaks.length+" 个引擎峰、"+state.manuals.length+" 条手动积分；原始积分均保留。";
      } finally {state.restoring=false;}
    }
    return modal;
  }
  panels.gcms = {eligible:eligible,open:open};
  function mount() {
    var host = document.getElementById("toolbar");
    if (!host || document.getElementById("btn-ms-workbench")) return;
    var b = node("button",{id:"btn-ms-workbench",text:"MS","aria-label":"质谱工作台",title:"质谱工作台：选择 GC-MS 图表后打开；也可从已打开的标签页选择运行"});
    b.addEventListener("click",async function () {
      try {
        var selected = global.App.selection().map(function (id) { return sourceOf(global.FigDoc.get(global.App.doc,id)); }).find(eligible);
        if (selected) { open(selected); return; }
        var runs = await openRuns();
        if (!runs.length) throw new Error("请先导入带扫描缓存的 GC-MS 仪器文件");
        var choice = select(runs.map(function (s,i) { return [i,s.file_name]; }),"run-choice");
        global.Ui.modal({title:"选择 GC-MS 运行",body:choice,actions:[{label:"打开质谱工作台",primary:true,onClick:function () { setTimeout(function () { open(runs[Number(choice.value)]); },0); }}]});
      } catch (e) { global.Ui.toast(e.message,{type:"error"}); }
    }); host.appendChild(b);
  }
  global.MsWorkbench = {open:open,attach:attach,offer:offer,panels:panels};
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded",mount); else mount();
})(typeof globalThis !== "undefined" ? globalThis : this);
