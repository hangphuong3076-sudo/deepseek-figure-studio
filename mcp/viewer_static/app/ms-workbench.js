/* GC-MS workbench: cached scans stay server-side; writes use one App.commit. */
(function (global) {
  "use strict";
  var SOURCE = "GCMSsolution NIST 检索结果（用户导出）";
  // Extension point: future techniques register their own open/eligible pair here.
  var panels = {};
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
  function field(text, control) { return node("label", {className:"ms-field"}, [node("span", {text:text}), control]); }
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
    var y = function (v) { return 198 - v / top * 163; };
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
        var d = s.points.map(function (p) { return "M" + x(p[0]) + ",198V" + y(p[1]); }).join("");
        traces.appendChild(svgNode("path", {d:d, stroke:color, "stroke-width":1.2, fill:"none"}));
      } else traces.appendChild(svgNode("polyline", {points:s.points.map(function (p) { return x(p[0]) + "," + y(p[1]); }).join(" "), stroke:color, "stroke-width":1.4, fill:"none"}));
    });
    if (opts.cursor != null) traces.appendChild(svgNode("line", {x1:x(opts.cursor),x2:x(opts.cursor),y1:12,y2:198,stroke:"#c03e52","stroke-dasharray":"4 3"}));
    svg.appendChild(traces);
    svg.appendChild(svgNode("path", {d:"M58,12V198H738",stroke:"#84909b",fill:"none"}));
    function textAt(t, px, py, anchor) {
      var tEl = svgNode("text", {x:px,y:py,"font-size":11,fill:"currentColor","text-anchor":anchor || "middle"}); tEl.textContent = t; svg.appendChild(tEl);
    }
    for (var j = 0; j <= 5; j++) { var v = lo + (hi-lo)*j/5; textAt(opts.formatX ? opts.formatX(v) : fmt(v), x(v), 215); }
    textAt(fmt(top), 53, 25, "end"); textAt("0", 53, 199, "end"); textAt(opts.label, 398, 235);
    (opts.labels || []).forEach(function (p) {
      var px = Array.isArray(p) ? p[0] : p.x, py = Array.isArray(p) ? p[1] : p.y;
      textAt(p.label || fmt(px), x(px), Math.max(12,y(py)-6));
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
    el.chart.characterization = Object.assign({}, el.chart.characterization, characterization, {technique:"GC-MS", x_reverse:false});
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
      el.transform = {x:5, y:y, w:170, h:100, rotation:0}; y += 105;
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
    var state = {parameters:{}, peaks:[], selected:null, spectrum:null, chart:null, overview:[], next:null, reference:null, checked:null, range:null, spectrumRequest:0};
    var root = node("div", {className:"ms-workbench", "data-testid":"ms-workbench"});
    var status = node("div", {className:"ms-status", role:"status", "data-testid":"ms-status", text:"正在读取扫描摘要…"});
    var overview = node("div", {className:"ms-overview", "data-testid":"ms-overview"});
    var overviewPlot = node("div", {className:"ms-plot", "data-testid":"ms-overview-plot"});
    root.append(overview, overviewPlot, status);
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
        try { p[k] = c.type === "checkbox" ? c.checked : c.type === "number" ? Number(c.value) : c.dataset.json ? JSON.parse(c.value) : c.value; }
        catch (e) { throw new Error(k + " 必须为有效 JSON（区间用 [起点,终点]，未指定用 null）"); }
      }); return p;
    }
    function invalidate() { confirm.disabled = true; state.checked = null; validation.textContent = "参数已变更，请重新预检后确认。"; }
    function renderParameters(p) {
      paramGrid.replaceChildren(); controls = {};
      Object.keys(p).filter(function (k) { return k !== "request"; }).forEach(function (k) {
        var v = p[k], c;
        if (typeof v === "boolean") { c = input("param-" + k, "", "checkbox"); c.checked = v; }
        else if (typeof v === "number") { c = input("param-" + k, v, "number"); c.step = "any"; }
        else if (v === null || Array.isArray(v) || typeof v === "object") { c = input("param-" + k, JSON.stringify(v)); c.dataset.json = "true"; }
        else c = input("param-" + k, v);
        c.addEventListener("input", invalidate); controls[k] = c;
        var labels = {noise_range_min:"噪声窗口 [min,min] / null",centroid_confirmed:"依据仪器记录确认质心",kind:"色谱 tic / bpc / eic",ions:"提取离子 m/z 数组",tolerance:"质量容差",tolerance_unit:"容差单位 Da / ppm",max_points:"预览点数上限",max_peaks:"每页峰数",
          smooth_window:"平滑窗口 / 扫描（0 为禁用）",smooth_order:"平滑多项式阶数",baseline_method:"基线 als / none",baseline_lambda:"基线平滑惩罚",baseline_p:"基线非对称权重",baseline_iterations:"基线迭代次数",min_snr:"最低 S/N",min_prominence:"最低显著度 / 强度",min_distance_min:"峰顶最小间距 / min",boundary_fraction:"边界峰高比例",apex_scans:"峰顶两侧平均扫描数",background_scans:"每侧背景扫描数",background_gap_scans:"背景间隔扫描数",spectrum_bin_da:"质谱分箱 / Da",alignment_tolerance:"对齐容差（本页不执行）",alignment_axis:"对齐轴（本页不执行）",ri_method:"RI 方法（本页不执行）"};
        paramGrid.appendChild(field((labels[k] || k) + " · " + k, c));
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
    templateSelect.addEventListener("change", function () { invalidate(); validate(true).catch(fail); });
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
    var topN = input("top-n", "8", "number"); topN.min = 0; topN.max = 50;
    var plots = node("div", {className:"ms-linked"}, [chrom, spec]);
    linked.append(node("div", {className:"ms-row"}, [field("色谱", kind),field("m/z 列表（逗号分隔）",ions),field("容差（经验默认值）",tolerance),field("单位",toleranceUnit),
      button("显示色谱", "chrom-load", loadChrom),button("重置缩放", "reset-zoom", function () { state.range = null; drawChrom(); })]),
      node("p", {text:"点击 / 拖动选 RT 或范围内最高峰；滚轮缩放；Shift + 拖动平移。橙色为背景窗口，虚线为 RT 光标。"}), plots,
      node("div", {className:"ms-row"}, [field("RT / min",rtInput),button("查看此 RT 质谱", "spectrum-load", function () { return spectrum(null, Number(rtInput.value)); }),field("标注最强 N 个 m/z（经验默认值）",topN)]), windows);
    var peakSection = section("引擎峰表 · 面积 % ≠ 质量分数或浓度");
    var table = node("div", {className:"ms-table-scroll", "data-testid":"ms-peaks"});
    var commonPeakWarnings = node("p", {"data-testid":"ms-common-peak-warnings"});
    commonPeakWarnings.hidden = true;
    var more = button("加载下一页", "more-peaks", function () { return detect(state.next); }); more.hidden = true;
    var areaNote = node("p", {text:"面积单位：输入强度×min；面积 % 仅表示本次检测峰面积的相对份额，未校正响应因子。"});
    peakSection.append(areaNote, commonPeakWarnings, table, more);
    var referenceSection = section("外部参考峰表（保留引擎数值）");
    var refFile = input("reference-file", "", "file"); refFile.accept = ".xlsx,.xls,.csv,.txt"; refFile.hidden = true;
    var sheet = select([], "sheet"), refNote = node("p", {"data-testid":"ms-reference-status",text:SOURCE + "；仅按最近 RT 关联，名称与类别不构成自动鉴定。"});
    referenceSection.append(button("导入 GCMSsolution 峰表", "reference-import", function () { refFile.click(); }), refFile, field("匹配本次运行的工作表", sheet), refNote);
    refFile.addEventListener("change", async function () {
      try {
        var f = refFile.files[0]; if (!f) return;
        if (f.size > 50*1024*1024) throw new Error("参考峰表不能超过 50 MB");
        var encoded = await new Promise(function (resolve, reject) { var r = new FileReader(); r.onload = function () { resolve(r.result.split(",")[1]); }; r.onerror = reject; r.readAsDataURL(f); });
        var r = await post("gcms/peak-table/import", {file_name:f.name, data_base64:encoded});
        state.reference = r; sheet.replaceChildren();
        (r.runs || []).forEach(function (run, i) { sheet.appendChild(node("option", {value:i, text:run.sheet})); });
        var stem = info.file_name.replace(/\.[^.]+$/, "").toLowerCase();
        var suggested = (r.runs || []).findIndex(function (run) { return String(run.run_label || run.sheet).toLowerCase() === stem; });
        if (suggested >= 0) sheet.value = suggested;
        refNote.textContent = SOURCE + "；" + (suggested >= 0 ? "已按文件名建议工作表，请核对。" : "未找到同名工作表，请选择。") + " " + JSON.stringify(r.summary || {});
        renderPeaks();
      } catch (e) { refNote.textContent = e.status === 404 ? "当前服务尚未提供 gcms/peak-table/import；请集成峰表模块后重试。" : e.message; fail(e); }
    });
    sheet.addEventListener("change", renderPeaks);
    var librarySection = section("用户谱库 · 候选匹配");
    var libPath = input("library-path", ""), libFile = input("library-file", "", "file"); libFile.accept = ".msp,.txt,.jdx,.dx,.jcamp";
    var libFormat = select([["msp","MSP"],["massbank","MassBank"],["jcamp","JCAMP"]], "library-format");
    var ri = input("ri", "", "number"), riTol = input("ri-tol", "", "number"), ionTol = input("ion-tol", "0.5", "number"); ionTol.step = "any";
    var candidates = node("div", {"data-testid":"ms-candidates"});
    librarySection.append(node("div", {className:"ms-row"}, [field("本地谱库路径",libPath),field("或上传谱库",libFile),field("格式",libFormat),
      button("加载谱库", "library-load", async function () {
        var body = {format:libFormat.value};
        if (libFile.files[0]) body.text = await libFile.files[0].text(); else body.path = libPath.value;
        var r = await post("chem/library/load", body); state.library = r;
        candidates.textContent = "已加载 " + r.record_count + " 条谱库记录；" + JSON.stringify(r.summary);
      }),field("查询 RI（可选，须确认柱型/程序）",ri),field("RI 容差（与 RI 同时提供）",riTol),field("离子容差 Da（经验默认值）",ionTol),
      button("检索所选峰的候选", "library-match", async function () {
        if (!state.library || !state.spectrum || !state.selected) throw new Error("请先加载谱库并选择一个引擎峰");
        if (!!ri.value !== !!riTol.value) throw new Error("RI 与 RI 容差须同时填写");
        if (state.spectrum.omitted_points) throw new Error("质谱预览已截断，请提高预览上限并重新选择峰后再检索");
        var body = {library_sha256:state.library.sha256, query_peaks:state.spectrum.query_peaks, centroided:true, ion_tol_da:Number(ionTol.value)};
        if (ri.value) { body.ri = Number(ri.value); body.ri_tol = Number(riTol.value); }
        var r = await post("chem/library/match", body);
        candidates.replaceChildren(node("p", {text:"歧义：" + JSON.stringify(r.ambiguity) + "；相似度不是鉴定概率。"}));
        (r.hits || []).forEach(function (hit) { candidates.appendChild(node("p", {text:(hit.status_label || "候选") + " · " + hit.name + " · 得分 " + fmt(hit.score) + " · ΔRI " + fmt(hit.ri_delta) + " · 歧义 " + JSON.stringify(hit.ambiguity)})); });
        candidates.appendChild(node("details", {}, [node("summary", {text:"候选检索记录"}),node("pre", {text:JSON.stringify(r.summary,null,2)})]));
      })]), candidates);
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
          elements.push(specEl); summaries.push(s.summary);
        }
        if (!elements.length) throw new Error("请至少选择一种图表");
        await insertCharts(elements,docId,summaries); status.textContent = "已插入 " + elements.length + " 张完整分辨率图表；一次撤销可全部移除。";
      }));
    var overlayRuns = node("div", {"data-testid":"ms-overlay-runs"});
    var compositionBasis = select([["area_pct_reported","参考表报告的面积 %"],["area_pct_computed","参考表面积归一化 %"],["area","参考表原始面积"]],"composition-basis");
    var compositionCondition = input("composition-condition","","number"), compositionUnit = input("composition-unit",""); compositionCondition.step = "any";
    insertSection.append(field("当前参考工作表的类别统计口径",compositionBasis),field("运行条件（数值，用户填写）",compositionCondition),field("条件单位（如 °C）",compositionUnit),button("插入当前运行类别组成图", "composition-insert", async function () {
      var run = state.reference && state.reference.runs[Number(sheet.value)];
      if (!run) throw new Error("请先导入并选择当前运行的参考峰表");
      if (compositionCondition.value === "" || !Number.isFinite(Number(compositionCondition.value))) throw new Error("请填写当前运行的数值条件；不会从文件名猜测实验条件");
      var label = run.run_label || run.sheet;
      var r = await post("gcms/composition",{runs:[{run_label:label,condition:Number(compositionCondition.value),condition_unit:compositionUnit.value,peaks:run.peaks}],parameters:{basis:compositionBasis.value,unassigned_label:"未归类"}});
      var el = chartElement(r.chart_rows,["Run","Category","Value"],{x:"Run",group:"Category",y:"Value"},template("tpl-gcms-class-composition","tpl-bar-stacked"),label + " · 类别面积组成（" + SOURCE + "）",info,
        {x_label:"实验条件（" + compositionUnit.value + "）",y_label:compositionBasis.value === "area" ? "Peak area (reference table)" : "Area (%) ≠ mass / concentration",normalize:"none",offset_each_series:null,peak_annotations:[]});
      el.chart.data.source_info.ms_workbench.reference = {source_label:SOURCE,workbook:state.reference.workbook,sheet:run.sheet,basis:compositionBasis.value};
      await insertCharts([el],docId,[r.summary]); status.textContent = "已插入当前运行类别组成；面积 % ≠ 质量分数或浓度。";
    }));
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
        r.chart.rows.forEach(function (p) { rows.push([p[0],p[1],row.msLabel.value.trim()]); }); summaries.push(r.summary);
      }
      var el = chartElement(rows,["RT","Intensity","Run"],{x:"RT",y:"Intensity",group:"Run"},template("tpl-gcms-tic-overlay","tpl-xrd-stack"),"GC-MS TIC 多运行叠图",info,
        {x_label:"Retention time (min)",y_label:"Relative TIC + offset",normalize:"max_to_unity",offset_each_series:1.2,peak_annotations:[]});
      el.chart.data.source_info.ms_workbench.runs = chosen.map(function (row) { return {sha256:row.msRun.ms_store.sha256,label:row.msLabel.value.trim()}; });
      await insertCharts([el],docId,summaries); status.textContent = "已插入完整 TIC 叠图；每条归一化到 1，垂直间距 1.2 为经验显示默认值。";
    }));
    function intensityUnit() { return info.acquisition && info.acquisition.intensity_unit || "输入强度单位"; }
    function relative(points) { var max = points.reduce(function (m,p) { return Math.max(m,p[1]); },0) || 1; return points.map(function (p) { return [p[0],p[1]/max*100]; }); }
    function topLabels(points) { return points.slice().sort(function (a,b) { return b[1]-a[1]; }).slice(0,Math.max(0,Math.min(50,Number(topN.value)||0))).map(function (p) { return {x:p[0],y:p[1],label:fmt(p[0])}; }); }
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
    function renderPeaks() {
      var t = node("table"), header = node("tr");
      ["标注","RT / min","面积 / 强度·min","面积 %","峰高","S/N","FWHM / min","拖尾因子","告警","Name / 化学名","化学式","类别","ΔRT / min（参考−引擎）"].forEach(function (v) { header.appendChild(node("th", {text:v})); }); t.appendChild(header);
      var refs = state.reference && state.reference.runs[Number(sheet.value)];
      var associates = {};
      if (refs && state.next == null) refs.peaks.forEach(function (ref) {
        if (ref.rt_min == null || !state.peaks.length) return;
        var nearest = state.peaks.reduce(function (a,b) { return Math.abs(b.rt_min-ref.rt_min) < Math.abs(a.rt_min-ref.rt_min) ? b : a; });
        (associates[nearest.id] || (associates[nearest.id] = [])).push(ref);
      });
      var total = state.peaks.reduce(function (s,p) { return s + p.area; },0), complete = state.next == null;
      var common = state.peaks.length ? (state.peaks[0].warnings || []).filter(function (warning) {
        return state.peaks.every(function (peak) { return (peak.warnings || []).indexOf(warning) >= 0; });
      }) : [];
      (refs && Array.isArray(refs.warnings) ? refs.warnings : []).forEach(function (warning) {
        if (common.indexOf(warning) < 0) common.push(warning);
      });
      commonPeakWarnings.hidden = !common.length;
      commonPeakWarnings.textContent = common.length ? "所有已加载峰的共同告警：" + common.join("；") : "";
      state.peaks.forEach(function (p) {
        var mark = input("label-" + p.id,"","checkbox"); mark.checked = !!p.msLabel; mark.onchange = function () { p.msLabel = mark.checked; };
        var choose = button(fmt(p.rt_min), "peak-" + p.id, function () { return spectrum(p); });
        var row = node("tr", {"data-peak-id":p.id, "aria-selected":state.selected && state.selected.id === p.id ? "true" : "false"},[node("td",{},[mark]),node("td",{},[choose])]);
        var references = associates[p.id] || [];
        var specificWarnings = (p.warnings || []).filter(function (warning) { return common.indexOf(warning) < 0; });
        var values = [fmt(p.area),p.area_pct != null ? fmt(p.area_pct) : p.area_percent != null ? fmt(p.area_percent) : complete && total > 0 ? fmt(p.area/total*100) : "待全部分页加载",fmt(p.height),fmt(p.snr),fmt(p.fwhm_min),fmt(p.tailing_usp),specificWarnings.join("；"),
          references.map(function (r) { return [r.name,r.name_zh].filter(Boolean).join(" / "); }).join("；"),references.map(function (r) { return r.formula||"—"; }).join("；"),references.map(function (r) { return r.category||"—"; }).join("；"),references.map(function (r) { return fmt(r.rt_min-p.rt_min); }).join("；")];
        values.forEach(function (v) { row.appendChild(node("td",{text:v})); }); t.appendChild(row);
      });
      table.replaceChildren(t); more.hidden = state.next == null;
      areaNote.textContent = "面积单位：输入强度×min；面积 % ≠ 质量分数或浓度（未校正响应因子）。" + (complete ? " 本次检测峰面积归一化。" : " 峰表尚有分页，加载完成后计算全局面积 % 并关联最近 RT 的参考行。") + (state.noiseDefinition || "");
    }
    async function detect(offset) {
      if (offset === 0) {
        if (state.checked !== JSON.stringify(params())) throw new Error("参数已变化，请重新预检并确认");
        state.parameters = copy(params()); state.analysisTemplate = templateSelect.value; state.peaks = []; state.selected = null; state.spectrum = null; state.spectrumRequest++; spec.replaceChildren(); candidates.replaceChildren();
      }
      status.textContent = "正在检测峰…";
      var r = await post("gcms/peaks",req(state.parameters,{offset:offset,template:state.analysisTemplate}));
      state.peaks = state.peaks.concat(r.peaks); state.next = r.next_offset; state.noiseDefinition = r.noise_definition;
      state.chart = r.chart; state.chromParameters = copy(state.parameters); state.chromTemplate = state.analysisTemplate; kind.value = state.parameters.kind; state.range = null;
      renderPeaks(); drawChrom(); status.textContent = "已加载 " + state.peaks.length + " 个峰" + (r.next_offset == null ? "（完整峰表）" : "（还有下一页）") + "；" + (r.warnings || []).join("；");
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
      candidates.replaceChildren(); drawSpectrum(); drawChrom(); renderPeaks();
      windows.textContent = "RT " + fmt(r.rt_min) + " min；前景扫描 " + JSON.stringify(r.foreground_indices) + "；背景扫描 " + JSON.stringify(r.background_indices) + "（橙带按平均扫描间隔近似定位，准确位置以上述扫描下标为准）；" + (r.warnings || []).join("；") + (r.omitted_points ? "；预览省略 " + r.omitted_points + " 个离子" : "");
      status.textContent = "峰质谱已显示；" + r.query_peaks.length + " 个质量棒。";
    }
    function drawChrom() {
      if (!state.chart) return;
      var bands = [], check = state.validation;
      if (state.spectrum && check && check.scan_count > 1) {
        var range = check.rt_range_min, dt = (range[1]-range[0])/(check.scan_count-1), indices = state.spectrum.background_indices;
        // shortcut: irregular scan axes use approximate band RT; exact scan indices are printed below.
        indices.forEach(function (i) { bands.push([range[0]+(i-0.5)*dt,range[0]+(i+0.5)*dt]); });
      }
      var drawing = plot(chrom,[{points:state.chart.rows.map(function (r) { return [r[0],r[1]]; })}],{range:state.range,label:"Retention time (min) · " + (state.chromParameters.kind || "tic").toUpperCase() + (state.chart.decimated ? "（抽稀预览）" : ""),cursor:state.spectrum && state.spectrum.rt_min,bands:bands});
      if (!drawing) return;
      var start = null;
      drawing.svg.addEventListener("pointerdown",function (e) { if(e.button !== 0) return; start = {rt:drawing.at(e),shift:e.shiftKey,clientX:e.clientX}; drawing.svg.setPointerCapture(e.pointerId); });
      drawing.svg.addEventListener("pointerup",function (e) {
        if (!start) return; var end = drawing.at(e), from = start; start = null;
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
        node("details",{},[node("summary",{text:"文件与采集记录（保留原文与单位）"}),node("pre",{text:JSON.stringify({sha256:sha,instrument:info.instrument,acquisition:info.acquisition,ms_store:info.ms_store},null,2)})]));
      if (!check.valid) return;
      var data = await Promise.all(["tic","bpc"].map(function (k) { return post("gcms/chromatogram",req({kind:k,baseline_method:"none",smooth_window:0,max_points:1200})); }));
      state.overview = data; state.chart = data[0].chart; state.chromParameters = {kind:"tic",baseline_method:"none",smooth_window:0};
      var previews = data.map(function (d,i) {
        var block = (info.ms_block_previews||[]).find(function (b) { return b.kind === ["tic","bpc"][i]; });
        return block || {rows:d.chart.rows.map(function (r) { return [r[0],r[1]]; }),decimated:d.chart.decimated};
      });
      plot(overviewPlot,previews.map(function (d) { return {points:d.rows}; }),{label:"Retention time (min) · TIC 蓝 / BPC 棕（" + (previews.some(function (d) { return d.decimated; }) ? "抽稀预览" : "完整色谱预览") + "；强度为输入单位）"}); drawChrom();
      status.textContent = "TIC / BPC 已显示；预检通过，尚未检测峰。";
    })().catch(fail);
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
