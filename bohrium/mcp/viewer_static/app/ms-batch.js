/* Batch GC-MS overlay. Workbench helpers are private; discovery/chart/commit follow its contract. */
(function (global) {
  "use strict";
  function copy(value) { return JSON.parse(JSON.stringify(value)); }
  function h(tag, attrs, children) { return global.Ui.h(tag, attrs || {}, children || []); }
  function control(tag, id, attrs) { return h(tag, Object.assign({"data-testid":"ms-batch-" + id}, attrs)); }
  function field(label, input) { return h("label", {class:"ms-batch-field"}, [h("span", {text:label}), input]); }
  function eligible(info) { return info && info.ms_store && info.instrument && info.instrument.technique === "gcms"; }
  async function json(url, opts) {
    var res = await fetch(url, opts), body = await res.json();
    if (!res.ok || !body.ok) throw new Error(body.error || "读取失败（" + res.status + "）");
    return body;
  }
  async function chromatogram(info) {
    var body = await json("/api/ms/gcms/chromatogram", {method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({sha256:info.ms_store.sha256, confirmed:true,
        parameters:{kind:"tic", baseline_method:"none", smooth_window:0, max_points:10000}})});
    var result = body.result;
    if (result.chart.decimated || result.chart.rows.length !== result.chart.total_scans)
      throw new Error(info.file_name + " 超过当前服务的完整输出上限（10000 扫描），未插图；不能用抽稀数据替代原始数据。");
    return result;
  }
  function source(dataset) {
    return Object.assign({}, dataset.source, {instrument:Object.assign({}, dataset.instrument, {technique:dataset.technique}),
      ms_store:dataset.ms_store, acquisition:dataset.acquisition || {}, reader_warnings:dataset.warnings || [],
      ms_blocks:(dataset.blocks || []).map(function (b) { return {id:b.id, label:b.label}; })});
  }
  async function openRuns(doc) {
    var runs = [], seen = new Set();
    function add(info) {
      if (!eligible(info) || seen.has(info.ms_store.sha256)) return;
      seen.add(info.ms_store.sha256); runs.push(info);
    }
    function read(d) {
      (d.elements || []).forEach(function (el) {
        var info = el.chart && el.chart.data && el.chart.data.source_info;
        add(info);
        ((info && info.ms_batch && info.ms_batch.runs) || []).forEach(function (r) { add(r.source_info); });
      });
    }
    read(doc);
    var listing = await json("/api/tabs", {cache:"no-store"});
    for (var tab of listing.tabs || []) {
      if (tab.id !== doc.id) read((await json("/api/tabs/doc?id=" + encodeURIComponent(tab.id), {cache:"no-store"})).doc);
    }
    return runs;
  }
  // Display only: retain both extrema per bucket. Normalisation always uses the complete arrays.
  function decimate(rows) {
    if (rows.length <= 800) return rows;
    var indices = new Set([0, rows.length-1]), width = Math.ceil((rows.length-2)/399);
    for (var start = 1; start < rows.length-1; start += width) {
      var low = start, high = start;
      for (var i = start+1; i < Math.min(start+width, rows.length-1); i++) {
        if (rows[i][1] < rows[low][1]) low = i;
        if (rows[i][1] > rows[high][1]) high = i;
      }
      indices.add(low); indices.add(high);
    }
    return Array.from(indices).sort(function (a,b) { return a-b; }).map(function (i) { return rows[i]; });
  }
  function normalize(rows, mode) {
    var divisor = 1;
    if (mode === "max") divisor = rows.reduce(function (m,p) { return Math.max(m,p[1]); }, 0);
    if (mode === "area") {
      divisor = 0;
      for (var i = 1; i < rows.length; i++) divisor += (rows[i][0]-rows[i-1][0])*(rows[i][1]+rows[i-1][1])/2;
    }
    if (!(divisor > 0) || !Number.isFinite(divisor)) throw new Error("TIC 最大值或面积为零，无法进行所选归一化；请选择“无”或取消该运行。");
    return {rows:rows.map(function (p) { return [p[0],p[1]/divisor]; }), divisor:divisor};
  }
  var notes = {
    none:"保留原始 TIC 强度；跨运行比较需核对进样量与采集条件。",
    max:"每条 TIC 除以自身最大值；用于比较峰形，不能比较绝对峰强。",
    area:"每条 TIC 除以自身全程 TIC 面积（梯形积分，强度×min）；用于比较相对分布，不代表质量分数或浓度。"
  };
  function chart(rows, runs, mode) {
    var id = global.FigPresets.template("tpl-gcms-tic-overlay") ? "tpl-gcms-tic-overlay" : "tpl-xrd-stack";
    var built = global.FigPresets.templateFromStats(id, {columns:["RT","Intensity","Run"], rows:rows},
      {title:"GC-MS TIC 多运行叠图", mapping:{x:"RT",y:"Intensity",group:"Run"}, journal_id:null});
    var el = built.elements.find(function (e) { return e.type === "chart"; });
    if (!el) throw new Error("叠图模板未生成图表");
    el.parent_id = null; el.children = []; el.name = "GC-MS TIC 多运行叠图";
    var note = notes[mode] + " 垂直间距为归一化后全局最大强度的 1.2 倍（经验显示默认值）。";
    var info = copy(runs[0].source_info);
    info.ms_batch = {schema:"ms-batch/1", full_resolution:true, normalization:mode, offset_each_series:1.2,
      data_transformation:note, runs:copy(runs)};
    info.ms_figure = {language:"zh", title:el.name, normalization_note:notes[mode]};
    el.chart.data.source_info = info;
    el.chart.data.raw_source_sha256 = info.sha256;
    // Data are already normalised; renderMS only adds the documented vertical offset.
    el.chart.characterization = Object.assign({}, el.chart.characterization,
      {technique:"GC-MS TIC overlay", normalize:"none", offset_each_series:1.2, x_reverse:false, peak_annotations:[],
        x_label:"保留时间 (min)", y_label:mode === "none" ? "原始 TIC（偏移）" : mode === "area" ? "面积归一 TIC / min⁻¹（偏移）" : "相对 TIC（偏移）"});
    el.chart.axes = Object.assign({}, el.chart.axes, {title:el.name, xLabel:"保留时间 (min)", yLabel:el.chart.characterization.y_label});
    return el;
  }
  async function insert(el, docId, summaries) {
    var doc = global.App.doc;
    if (doc.id !== docId) throw new Error("画布已切换，请重新打开批量叠图");
    var y = doc.elements.length ? doc.canvas.height_mm : 0;
    doc.elements.filter(function (e) { return !e.parent_id; }).forEach(function (e) {
      var box = global.FigDoc.bbox(doc,e.id,{recursive:true});
      if (box) y = Math.max(y,box.y+box.h);
    });
    el.transform = {x:5,y:y+5,w:170,h:110,rotation:0};
    var ops = [{op:"add_element",element:el}, {op:"set_canvas",canvas:{width_mm:Math.max(180,doc.canvas.width_mm),height_mm:y+120}},
      {op:"note",note:JSON.stringify({schema:"ms-batch/1",summaries:summaries})}];
    var check = global.FigOps.validateAll(ops,doc);
    if (!check.ok) throw new Error(check.errors.join("；"));
    var result = await global.App.commit(ops,{label:"插入批量 GC-MS 叠图",source:"user"});
    if (!result || !result.applied) throw new Error("叠图未写入");
    global.App.select([el.id]);
  }
  function open(ctx) {
    var docId = global.App.doc.id, runs = [], prepared = null, busy = false, closed = false, dragged = null;
    var root = h("div",{class:"ms-batch"}), form = h("fieldset"), list = control("div","runs",{class:"ms-batch-runs"});
    var status = control("p","status",{role:"status",text:"选择文件，或勾选已打开的运行。"});
    var preview = control("div","preview",{class:"ms-batch-preview",text:"填写条件并选择归一化后，点击“预览叠图”。"});
    var unit = control("input","unit",{type:"text",placeholder:"例如 °C、min、MPa","aria-label":"条件单位"});
    var mode = control("select","normalization",{});
    [["none","无（保留原始强度）"],["max","各自最大值"],["area","各自 TIC 面积"]].forEach(function (v) { mode.appendChild(h("option",{value:v[0],text:v[1]})); });
    var pages = control("input","pages",{type:"checkbox"});
    var files = control("input","files",{type:"file",multiple:true,accept:".qgd,.cdf,.nc,.mzml,.mzxml","aria-label":"选择多个 GC-MS 文件"});
    var modal;
    function actionButtons() { return modal.dialog.querySelectorAll(".ui-modal-footer button[data-testid]"); }
    function invalidate() {
      prepared = null; preview.replaceChildren(h("p",{text:"设置已更新；请预览后再插入。"}));
      modal.dialog.querySelector('[data-testid="ms-batch-insert"]').disabled = true;
    }
    function button(text, id, fn) {
      return control("button",id,{type:"button",text:text,onclick:function () { execute(fn); }});
    }
    async function execute(fn) {
      if (busy) return;
      busy = true; form.disabled = true; root.setAttribute("aria-busy","true");
      actionButtons().forEach(function (b) { b.disabled = true; });
      try { await fn(); } catch (e) { status.textContent = e.message; }
      finally {
        busy = false; form.disabled = false; root.setAttribute("aria-busy","false");
        actionButtons().forEach(function (b) { b.disabled = b.dataset.testid === "ms-batch-insert" && !prepared; });
      }
    }
    function add(info, selected) {
      if (!eligible(info) || runs.some(function (r) { return r.info.ms_store.sha256 === info.ms_store.sha256; })) return;
      // A run keeps acquisition provenance, not the previous overlay's nested run list.
      info = copy(info); delete info.ms_batch; delete info.ms_figure; delete info.ms_workbench;
      var index = runs.length, enabled = control("input","choose-"+index,{type:"checkbox","aria-label":"选择 "+info.file_name});
      enabled.checked = selected;
      var name = control("input","name-"+index,{value:info.file_name.replace(/\.[^.]+$/,""),"aria-label":"运行名"});
      var condition = control("input","condition-"+index,{type:"number",step:"any",placeholder:"用户填写","aria-label":"条件数值"});
      var row = {info:info,enabled:enabled,name:name,condition:condition};
      row.el = h("div",{class:"ms-batch-run",draggable:"true"}, [enabled,field("运行名",name),field("条件数值",condition),
        h("div",{class:"ms-batch-order"}, [button("↑","up-"+index,function () { move(row,-1); }),button("↓","down-"+index,function () { move(row,1); })]),
        h("small",{text:info.file_name})]);
      row.el.addEventListener("dragstart",function (e) { if(busy){e.preventDefault();return;} dragged = row; e.dataTransfer.setData("text/plain",info.file_name); });
      row.el.addEventListener("dragover",function (e) { e.preventDefault(); });
      row.el.addEventListener("drop",function (e) {
        e.preventDefault(); if (busy || !dragged || dragged === row) return;
        runs.splice(runs.indexOf(dragged),1); runs.splice(runs.indexOf(row),0,dragged); render(); invalidate();
      });
      row.el.addEventListener("dragend",function () { dragged = null; });
      [enabled,name,condition].forEach(function (c) { c.addEventListener("input",invalidate); });
      runs.push(row); render();
    }
    function render() { list.replaceChildren.apply(list,runs.map(function (r) { return r.el; })); }
    function move(row,delta) {
      var i = runs.indexOf(row), j = i+delta;
      if (j < 0 || j >= runs.length) return;
      runs.splice(i,1); runs.splice(j,0,row); render(); invalidate();
    }
    function chosen() {
      var rows = runs.filter(function (r) { return r.enabled.checked; }), names = rows.map(function (r) { return r.name.value.trim(); });
      if (rows.length < 2) throw new Error("请至少选择两个 GC-MS 运行");
      if (names.some(function (n,i) { return !n || names.indexOf(n) !== i; })) throw new Error("运行名不能为空或重复");
      if (!unit.value.trim() || rows.some(function (r) { return r.condition.value === "" || !Number.isFinite(Number(r.condition.value)); }))
        throw new Error("请填写每个所选运行的条件数值和条件单位；不会从文件名自动推断。");
      return rows;
    }
    async function loadFiles() {
      invalidate();
      var errors = [], selected = Array.from(files.files);
      for (var file of selected) {
        status.textContent = "正在导入 " + file.name + "（仅建立扫描缓存）…";
        try {
          var body = await json("/api/instrument/open?file_name="+encodeURIComponent(file.name),
            {method:"POST",headers:{"Content-Type":"application/octet-stream"},body:file});
          var info = source(body.dataset);
          if (!eligible(info)) throw new Error("不是带扫描缓存的 GC-MS 文件");
          add(info,true);
        } catch (e) { errors.push(file.name+"："+e.message); }
      }
      files.value = "";
      status.textContent = "当前共 " + runs.length + " 个运行；未创建工作页。" + (errors.length ? " 导入失败："+errors.join("；") : "");
    }
    files.addEventListener("change",function () { execute(loadFiles); });
    unit.addEventListener("input",invalidate); mode.addEventListener("change",invalidate);
    form.append(h("h3",{text:"1　选择文件与运行"}),field("选择多个 GC-MS 文件",files),
      button("从已打开的运行中选择","load-runs",async function () {
        invalidate(); (await openRuns(global.App.doc)).forEach(function (r) { add(r,false); });
        status.textContent = "发现 " + runs.length + " 个运行，请勾选参与叠图的运行。";
      }), h("p",{text:"运行名默认取文件名，可修改；条件请依据实验记录填写，不会从文件名推断。"}),
      h("h3",{text:"2　填写条件与排序"}),field("条件单位（所有运行共用）",unit),
      button("按条件从小到大排序","sort",function () { chosen(); runs.sort(function (a,b) { return Number(a.condition.value)-Number(b.condition.value); }); render(); invalidate(); }),
      h("p",{text:"也可拖动运行行，或用 ↑ ↓ 调序；列表从上到下对应叠图从下到上。"}),list,
      h("h3",{text:"3　归一化与预览"}),field("归一化",mode),
      h("p",{text:"TIC 不平滑、不扣基线；面积用全程原始 TIC 对保留时间（min）做梯形积分。预览每运行最多 800 点，插图保留全部扫描。"}),
      field("同时为每个文件建立工作页（插图后创建，单独保留）",pages));
    root.append(status,h("div",{class:"ms-batch-layout"},[form,h("section",{class:"ms-batch-result"},[h("h3",{text:"叠图预览"}),preview])]));
    modal = global.Ui.modal({title:"GC-MS 批量 TIC 叠图",className:"ms-batch-modal",body:root,onClosed:function () { closed = true; },actions:[
      {label:"关闭"},
      {label:"预览叠图","data-testid":"ms-batch-preview-button",onClick:async function () {
        await execute(async function () {
          invalidate(); var selected = chosen(), full = [], summaries = [], metadata = [], previewRows = [], allRows = [];
          for (var row of selected) {
            status.textContent = "正在读取完整 TIC："+row.name.value+"…";
            var result = await chromatogram(row.info), normalized = normalize(result.chart.rows,mode.value);
            var label = row.name.value.trim(), condition = Number(row.condition.value), labelWithCondition = label+"（"+condition+" "+unit.value.trim()+"）";
            full.push(result.chart.rows.map(function (p) { return [p[0],p[1]]; })); summaries.push(result.summary);
            metadata.push({label:label,display_label:labelWithCondition,condition:condition,condition_unit:unit.value.trim(),
              sha256:row.info.ms_store.sha256,source_info:copy(row.info),normalization_divisor:normalized.divisor,total_scans:result.chart.total_scans});
            normalized.rows.forEach(function (p) { allRows.push([p[0],p[1],labelWithCondition]); });
            decimate(normalized.rows).forEach(function (p) { previewRows.push([p[0],p[1],labelWithCondition]); });
          }
          if (closed) return;
          var el = chart(previewRows,metadata,mode.value);
          var svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 680 440" role="img" aria-label="TIC 叠图抽稀预览"><rect width="680" height="440" fill="white"/>'+
            global.FigData.renderChartSVG(el.chart,{width_mm:170,height_mm:110,dpi:101.6})+'</svg>';
          preview.innerHTML = svg;
          preview.append(h("p",{text:selected.length+" 个运行 · "+previewRows.length+" 个预览点 / "+allRows.length+" 个完整点"}),
            h("p",{text:notes[mode.value]}),h("p",{text:"垂直间距：归一化后全局最大强度的 1.2 倍（经验显示默认值）。请核对峰形、运行顺序与条件后插图。"}));
          var warnings = selected.flatMap(function (r) { return r.info.reader_warnings || []; }).concat(summaries.flatMap(function (s) { return s.warnings || []; }));
          if (warnings.length) preview.append(h("details",{},[h("summary",{text:"读取告警与技术细节"}),h("pre",{text:Array.from(new Set(warnings)).join("\n")})]));
          prepared = {element:chart(allRows,metadata,mode.value),summaries:summaries,full:full,runs:metadata};
          status.textContent = "预览已就绪；插图将保留全部扫描，一次撤销可移除叠图。";
        }); return false;
      }},
      {label:"插入叠图（一次撤销）",primary:true,disabled:true,"data-testid":"ms-batch-insert",onClick:async function () {
        await execute(async function () {
          if (!prepared) throw new Error("请先预览当前设置");
          var ready = prepared;
          await insert(ready.element,docId,ready.summaries); prepared = null;
          var created = 0;
          if (pages.checked) {
            for (var i = 0; i < ready.runs.length; i++) {
              var run = Object.assign({},ready.runs[i],{normalization_divisor:1,display_label:ready.runs[i].label});
              var single = chart(ready.full[i].map(function (p) { return [p[0],p[1],run.label]; }),[run],"none");
              var doc = global.FigDoc.create({title:run.label,width_mm:180,height_mm:120});
              single.transform = {x:5,y:5,w:170,h:110,rotation:0};
              doc = global.FigOps.applyAll(doc,[{op:"add_element",element:single}],{source:"user",label:"批量导入工作页"}).doc;
              if (!await global.Tabs.newTab(doc)) throw new Error("叠图已插入；已建 "+created+" 个工作页，其余工作页创建失败。");
              created++;
            }
            if (!await global.Tabs.switchTab(docId)) throw new Error("叠图已插入且工作页已建，请在标签栏切回叠图。");
            global.App.select([ready.element.id]);
          }
          status.textContent = "已插入完整 TIC 叠图（"+ready.runs.length+" 个运行）；一次撤销可移除叠图。"+(created ? " 已另建 "+created+" 个工作页，工作页独立保留。" : "");
        }); return false;
      }}]});
    var info = ctx && (ctx.info || ctx.source_info || ctx.run || ctx);
    if (eligible(info)) add(info,true);
    return modal;
  }
  global.MSBatch = {open:open};
  function mount() {
    var toolbar = document.getElementById("toolbar");
    if (toolbar && !document.getElementById("btn-ms-batch")) toolbar.appendChild(h("button",{id:"btn-ms-batch",text:"批量 TIC",title:"选择多个 GC-MS 文件并预览叠图",onclick:function () { open(); }}));
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded",mount); else mount();
})(typeof globalThis !== "undefined" ? globalThis : this);
