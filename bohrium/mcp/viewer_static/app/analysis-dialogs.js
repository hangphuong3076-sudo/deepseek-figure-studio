/* analysis-dialogs.js — BET / EIS 分析对话框（属性面板入口）。
 * 计算走 /api/fit/bet、/api/fit/eis（纯计算），写回只经 FigOps.validateAll + app.commit，
 * 因而是一次可撤销编辑；EIS 虚部符号按列元数据/列名判定，判不出时必须由用户选择。 */
(function (global) {
  "use strict";

  var EIS_FIT_COLUMNS = ["Z′ fit (Ω)", "−Z″ fit (Ω)"];
  var EIS_PRESETS = ["R0-p(R1,CPE1)", "R0-p(R1,CPE1)-W1", "R0-p(R1,CPE1)-p(R2,CPE2)"];

  function node(tag, attrs, children) {
    var el = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (key) {
      if (key === "text") el.textContent = attrs[key];
      else if (key === "value") el.value = attrs[key];
      else if (key === "className") el.className = attrs[key];
      else el.setAttribute(key, attrs[key]);
    });
    (children || []).forEach(function (child) { if (child) el.appendChild(child); });
    return el;
  }
  function field(label, input) {
    return node("label", { className: "peak-fit-field" }, [node("span", { text: label }), input]);
  }
  function select(options, value, testid) {
    var s = node("select", testid ? { "data-testid": testid } : {});
    options.forEach(function (o) {
      var opt = node("option", { value: o[0], text: o[1] });
      if (o[0] === value) opt.selected = true;
      s.appendChild(opt);
    });
    return s;
  }
  function fmt(v, digits) {
    if (v === null || v === undefined || !isFinite(v)) return "—";
    return Number(v).toPrecision(digits || 4);
  }
  function post(url, body) {
    return fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body) }).then(function (r) { return r.json(); })
      .then(function (payload) {
        if (!payload.ok) throw new Error(payload.error || "计算失败");
        return payload.result;
      });
  }

  function techniqueOf(chart) {
    var info = (chart.data && chart.data.source_info) || {};
    var text = [String((chart.characterization || {}).technique || ""),
      String((info.instrument && info.instrument.technique) || ""),
      String(info.technique || "")].join(" ").toLowerCase();
    if (/\bbet\b/.test(text)) return "bet";
    if (/\beis\b/.test(text)) return "eis";
    return null;
  }
  function columnMeta(chart, name) {
    var blocks = ((chart.data && chart.data.source_info) || {}).blocks || [];
    for (var i = 0; i < blocks.length; i++) {
      var cols = blocks[i] && blocks[i].columns || [];
      for (var j = 0; j < cols.length; j++) if (cols[j] && cols[j].name === name) return cols[j];
    }
    return null;
  }
  // 与 server.eis_detect_convention 相同的规则：先看仪器 quantity，再看列名前缀。
  function detectConvention(name, meta) {
    var q = String((meta && meta.quantity) || "").toLowerCase();
    if (q === "minus_z_imag" || q === "-z_imag" || q === "neg_z_imag") return "-Z''";
    if (q === "z_imag" || q === "im_z" || q === "zimag") return "Z''";
    var t = String(name || "").replace(/″/g, "''").replace(/′′/g, "''").replace(/[−–]/g, "-")
      .replace(/\s+/g, "").toLowerCase();
    var imag = t.indexOf("im(z)") >= 0 || t.indexOf("z''") >= 0 || t.indexOf("zimag") >= 0 ||
      t.indexOf("z_imag") >= 0 || /^-?im/.test(t);
    if (!imag) return null;
    return t.charAt(0) === "-" ? "-Z''" : "Z''";
  }
  function betUnit(name) {
    var t = String(name || "").replace(/³/g, "3").replace(/\s+/g, "").toLowerCase();
    if (t.indexOf("mmol/g") >= 0) return "mmol/g";
    if (/cm3\/g|cc\/g|ml\/g/.test(t)) return "cm3/g STP";
    return null;
  }
  function inline(chart) {
    var data = chart.data && chart.data.inline;
    if (!data || !Array.isArray(data.columns) || !Array.isArray(data.rows)) {
      throw new Error("分析需要图表内联数据");
    }
    return data;
  }
  function annotationBox(el) {
    var t = el.transform || {};
    var x = Number(t.x) || 10, y = Number(t.y) || 10, w = Number(t.w) || 120, h = Number(t.h) || 90;
    if (w <= 2 || h <= 2) { x = 10; y = 10; w = 120; h = 90; }
    return { x: +(x + w * 0.45).toFixed(3), y: +(y + h * 0.08).toFixed(3),
      w: +(w * 0.5).toFixed(3), h: 6, rotation: 0 };
  }

  // 简单 SVG 绘图：series=[{points:[[x,y]], kind:"dot"|"line", color, r?}]
  function plot(series, opts) {
    var W = 360, H = 220, L = 46, R = 10, T = 10, B = 30;
    var xs = [], ys = [];
    series.forEach(function (s) { s.points.forEach(function (p) {
      if (isFinite(p[0]) && isFinite(p[1])) { xs.push(p[0]); ys.push(p[1]); } }); });
    var svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' + W + " " + H +
      '" width="100%" style="background:#fff;border:1px solid #ddd">';
    if (!xs.length) return svg + "</svg>";
    var x0 = Math.min.apply(null, xs), x1 = Math.max.apply(null, xs);
    var y0 = Math.min.apply(null, ys), y1 = Math.max.apply(null, ys);
    if (opts && opts.equal) { var span = Math.max(x1 - x0, y1 - y0); x1 = x0 + span; y1 = y0 + span; }
    if (x1 === x0) x1 = x0 + 1;
    if (y1 === y0) y1 = y0 + 1;
    var sx = function (v) { return L + (v - x0) / (x1 - x0) * (W - L - R); };
    var sy = function (v) { return H - B - (v - y0) / (y1 - y0) * (H - T - B); };
    svg += '<rect x="' + L + '" y="' + T + '" width="' + (W - L - R) + '" height="' + (H - T - B) +
      '" fill="none" stroke="#333"/>';
    if (opts && opts.band) {
      svg += '<rect data-role="range" x="' + sx(opts.band[0]) + '" y="' + T + '" width="' +
        Math.max(1, sx(opts.band[1]) - sx(opts.band[0])) + '" height="' + (H - T - B) +
        '" fill="#ffd54f" opacity="0.35"/>';
    }
    series.forEach(function (s) {
      var pts = s.points.filter(function (p) { return isFinite(p[0]) && isFinite(p[1]); });
      if (s.kind === "line") {
        svg += '<path fill="none" stroke="' + s.color + '" stroke-width="1.5" d="' + pts.map(function (p, i) {
          return (i ? "L" : "M") + sx(p[0]).toFixed(1) + "," + sy(p[1]).toFixed(1);
        }).join(" ") + '"/>';
      } else {
        pts.forEach(function (p) {
          svg += '<circle cx="' + sx(p[0]).toFixed(1) + '" cy="' + sy(p[1]).toFixed(1) + '" r="' +
            (s.r || 2) + '" fill="' + s.color + '"/>';
        });
      }
    });
    [[x0, L, H - B + 12, "start"], [x1, W - R, H - B + 12, "end"]].forEach(function (a) {
      svg += '<text x="' + a[1] + '" y="' + a[2] + '" font-size="9" text-anchor="' + a[3] + '">' + fmt(a[0], 3) + "</text>";
    });
    svg += '<text x="' + (L - 3) + '" y="' + (H - B) + '" font-size="9" text-anchor="end">' + fmt(y0, 3) + "</text>";
    svg += '<text x="' + (L - 3) + '" y="' + (T + 8) + '" font-size="9" text-anchor="end">' + fmt(y1, 3) + "</text>";
    if (opts && opts.xLabel) svg += '<text x="' + ((L + W - R) / 2) + '" y="' + (H - 4) + '" font-size="10" text-anchor="middle">' + opts.xLabel + "</text>";
    return svg + "</svg>";
  }
  function setPlot(host, series, opts) { host.innerHTML = plot(series, opts); }

  function commit(app, operations, label, status) {
    var validation = global.FigOps.validateAll(operations, app.doc);
    if (!validation || !validation.ok) {
      status.textContent = "写入校验失败：" + ((validation && validation.errors) || ["操作校验失败"]).join("；");
      return false;
    }
    return Promise.resolve(app.commit(operations, { label: label, source: "user" }))
      .then(function (res) {
        if (!res || !res.applied) { status.textContent = "未写入图表，请检查校验提示"; return false; }
        return true;
      }).catch(function (err) { status.textContent = "写入失败：" + err.message; return false; });
  }

  /* ------------------------------ BET ------------------------------ */
  function openBet(app, chartEl) {
    var chart = chartEl.chart, data = inline(chart), mapping = chart.mapping || {};
    var pi = data.columns.indexOf(mapping.x), ni = data.columns.indexOf(mapping.y);
    if (pi < 0 || ni < 0) throw new Error("图表未映射 p/p0 与吸附量列");
    var unit = betUnit(mapping.y);
    var acq = ((chart.data.source_info || {}).acquisition || {}).adsorptive;
    var gas = acq && acq.value !== undefined ? acq.value : acq;
    gas = ["N2", "Ar", "Kr"].indexOf(gas) >= 0 ? gas : "N2";
    var pts = data.rows.map(function (r) { return [Number(r[pi]), Number(r[ni])]; })
      .filter(function (p) { return isFinite(p[0]) && isFinite(p[1]); });
    var body = node("div", { className: "peak-fit-layout", "data-testid": "bet-dialog" });
    var controls = node("div", { className: "peak-fit-controls" });
    var preview = node("div", { className: "peak-fit-preview" });
    var lo = node("input", { type: "number", step: "any", min: "0", max: "1", placeholder: "自动",
      "data-testid": "bet-lo" });
    var hi = node("input", { type: "number", step: "any", min: "0", max: "1", placeholder: "自动",
      "data-testid": "bet-hi" });
    var unitSel = select([["cm3/g STP", "cm³/g STP"], ["mmol/g", "mmol/g"]], unit || "", "bet-unit");
    var gasSel = select([["N2", "N₂ (0.162 nm²)"], ["Ar", "Ar (0.142 nm²)"], ["Kr", "Kr (0.202 nm²)"]], gas);
    var bjhSel = select([["", "不计算 BJH"], ["desorption", "BJH：脱附支"], ["adsorption", "BJH：吸附支"]], "", "bet-bjh");
    var status = node("div", { className: "peak-fit-status", "data-testid": "bet-status",
      text: unit ? "按 Rouquerol 判据自动选区；也可手动输入范围。" : "无法从列名判断吸附量单位，请选择单位。" });
    var results = node("div", { "data-testid": "bet-results" });
    var plotBet = node("div", { "data-testid": "bet-plot" });
    var plotBjh = node("div", { "data-testid": "bjh-plot" });
    [field("p/p₀ 下限", lo), field("p/p₀ 上限", hi), field("吸附量单位", unitSel),
      field("吸附质", gasSel), field("孔径分布", bjhSel)].forEach(function (f) { controls.appendChild(f); });
    controls.appendChild(status);
    controls.appendChild(results);
    preview.appendChild(plotBet);
    preview.appendChild(plotBjh);
    body.appendChild(controls);
    body.appendChild(preview);
    var result = null;
    function drawTransform(band) {
      var ads = [], top = 0;
      pts.forEach(function (p, i) { if (p[0] > pts[top][0]) top = i; });
      pts.slice(0, top + 1).forEach(function (p) {
        if (p[0] > 0 && p[0] < 0.4 && p[1] > 0) ads.push([p[0], p[0] / (p[1] * (1 - p[0]))]);
      });
      var series = [{ points: ads, kind: "dot", color: "#607d8b" }];
      if (result) {
        var b = result.bet;
        series.push({ points: b.p_used.map(function (x, i) { return [x, x / (b.n_used[i] * (1 - x))]; }),
          kind: "dot", color: "#d32f2f", r: 3 });
        series.push({ points: [b.p_range_used[0], b.p_range_used[1]].map(function (x) {
          return [x, b.intercept + b.slope * x]; }), kind: "line", color: "#d32f2f" });
      }
      setPlot(plotBet, series, { band: band, xLabel: "p/p₀ — BET 变换 x/[n(1−x)]" });
    }
    function calc() {
      if (!unitSel.value) { status.textContent = "请先选择吸附量单位"; return Promise.reject(new Error("unit")); }
      var req = { p: pts.map(function (p) { return p[0]; }), n: pts.map(function (p) { return p[1]; }),
        unit: unitSel.value, adsorbate: gasSel.value };
      if (lo.value !== "" || hi.value !== "") req.p_range = [Number(lo.value), Number(hi.value)];
      if (bjhSel.value) req.bjh = { branch: bjhSel.value };
      status.textContent = "正在计算…";
      return post("/api/fit/bet", req).then(function (res) {
        result = res;
        var b = res.bet, names = { i_monotonic_n1mp: "n(1−p/p₀) 单调增", ii_C_positive: "C > 0",
          iii_pm_in_range: "p/p₀(n_m) 在范围内", iv_pm_consistent: "p/p₀(n_m) 与 1/(√C+1) 相差 ≤10%" };
        lo.value = b.p_range_used[0]; hi.value = b.p_range_used[1];
        results.innerHTML = "";
        results.appendChild(node("div", { "data-testid": "bet-sbet",
          text: "S_BET = " + fmt(b.S_BET_m2_g, 4) + " m² g⁻¹ · C = " + fmt(b.C, 4) +
            " · n_m = " + fmt(b.n_m, 4) + " " + b.n_m_unit + " · R² = " + fmt(b.r2, 6) +
            " · " + b.points_used + " 点" }));
        Object.keys(b.criteria).forEach(function (k) {
          results.appendChild(node("div", { "data-criterion": k,
            text: (b.criteria[k].pass ? "✓ " : "✗ ") + (names[k] || k) }));
        });
        b.warnings.forEach(function (w) { results.appendChild(node("div", { className: "peak-fit-warning", text: "⚠ " + w })); });
        if (res.bjh) {
          results.appendChild(node("div", { "data-testid": "bjh-summary", text: "BJH（" +
            (res.bjh.branch === "desorption" ? "脱附支" : "吸附支") + "）：累计孔体积 " +
            fmt(res.bjh.bjh_cumulative_volume_cm3_g, 4) + " cm³/g · 平均孔径 " +
            fmt(res.bjh.average_pore_diameter_bjh_nm, 4) + " nm" }));
          setPlot(plotBjh, [{ points: res.bjh.pore_diameter_nm.map(function (d, i) {
            return [d, res.bjh.dV_dlogD_cm3_g[i]]; }), kind: "line", color: "#1976d2" }],
            { xLabel: "孔径 D (nm) — dV/dlogD (cm³/g)" });
        } else {
          plotBjh.innerHTML = "";
          if (res.bjh_error) results.appendChild(node("div", { className: "peak-fit-warning", text: "BJH：" + res.bjh_error }));
        }
        status.textContent = b.range_mode === "rouquerol" ? "已按 Rouquerol 判据选区" : "已按手动范围计算";
        drawTransform(b.p_range_used);
        return res;
      }).catch(function (err) { status.textContent = err.message; throw err; });
    }
    function write() {
      var ready = result ? Promise.resolve(result) : calc();
      return ready.then(function () {
        var b = result.bet;
        var note = { schema: "bet-analysis/1", chart_id: chartEl.id, S_BET_m2_g: b.S_BET_m2_g,
          C: b.C, n_m: b.n_m, n_m_unit: b.n_m_unit, r2: b.r2, p_range_used: b.p_range_used,
          points_used: b.points_used, range_mode: b.range_mode, all_criteria_pass: b.all_criteria_pass,
          cross_section_nm2: b.cross_section_nm2, engine_version: b.engine_version };
        if (result.bjh) note.bjh = { branch: result.bjh.branch,
          bjh_cumulative_volume_cm3_g: result.bjh.bjh_cumulative_volume_cm3_g,
          average_pore_diameter_bjh_nm: result.bjh.average_pore_diameter_bjh_nm };
        var ops = [
          { op: "set_chart_properties", targets: [chartEl.id], properties: { characterization: {
            fit_model: "BET " + (b.range_mode === "rouquerol" ? "Rouquerol" : "手动范围") +
              ", p/p0 " + fmt(b.p_range_used[0]) + "–" + fmt(b.p_range_used[1]) +
              ", C=" + fmt(b.C) + ", R²=" + fmt(b.r2, 6), fit_source: "fitted_in_app" } } },
          { op: "add_element", element: { id: global.FigDoc.uid("bet-label"), type: "text",
            name: "BET 面积", text: "S_BET = " + Math.round(b.S_BET_m2_g) + " m² g⁻¹",
            transform: annotationBox(chartEl), style: { fontSizePt: 8, fill: "#000000" } } },
          { op: "note", note: JSON.stringify(note) }
        ];
        return commit(app, ops, "写入 BET 分析", status);
      }).catch(function () { return false; });
    }
    [lo, hi, unitSel, gasSel, bjhSel].forEach(function (el) {
      el.addEventListener("change", function () { result = null; });
    });
    drawTransform(null);
    return global.Ui.modal({
      title: "BET 比表面积 · " + (chartEl.name || "等温线"),
      className: "ui-modal-wide peak-fit-modal analysis-modal",
      body: body,
      actions: [
        { label: "计算", onClick: function () { return calc().then(function () { return false; }, function () { return false; }); } },
        { label: "写入图表", primary: true, onClick: function () { return write(); } }
      ]
    });
  }

  /* ------------------------------ EIS ------------------------------ */
  function eisGuess(names, f, zr, zi) {
    var order = f.map(function (_, i) { return i; }).sort(function (a, b) { return f[b] - f[a]; });
    var r0 = Math.max(zr[order[0]], 1e-6);
    var maxIm = Math.max.apply(null, zi.map(Math.abs));
    var arc = Math.max(zr[order[order.length - 1]] - r0, 2 * maxIm, 1e-3);
    var wMin = 2 * Math.PI * f[order[order.length - 1]], g = {}, rCount = 0;
    names.forEach(function (n) {
      if (/^R\d*$/.test(n)) { g[n] = rCount === 0 ? r0 : arc / rCount; rCount++; }
      else if (/^C\d*$/.test(n)) g[n] = 1e-5;
      else if (/^L\d*$/.test(n)) g[n] = 1e-7;
      else if (/_Q$/.test(n)) g[n] = 1e-5;
      else if (/_n$/.test(n)) g[n] = 0.9;
      else if (/^W\d*$/.test(n)) g[n] = Math.max(arc * 0.1 * Math.sqrt(wMin), 1e-6);
      else if (/_R$/.test(n)) g[n] = arc;
      else if (/_tau$/.test(n)) g[n] = 1;
    });
    return g;
  }
  function paramNames(circuit) {
    var names = [], re = /(CPE|Wo|Ws|W|R|C|L)(\d*)/g, m;
    var text = String(circuit).replace(/p\(/g, "(");
    while ((m = re.exec(text))) {
      var n = m[1] + m[2];
      if (m[1] === "CPE") names.push(n + "_Q", n + "_n");
      else if (m[1] === "Wo" || m[1] === "Ws") names.push(n + "_R", n + "_tau");
      else names.push(n);
    }
    return names;
  }

  function openEis(app, chartEl) {
    var chart = chartEl.chart, data = inline(chart), mapping = chart.mapping || {};
    var ri = data.columns.indexOf(mapping.x), ii = data.columns.indexOf(mapping.y);
    var fi = -1;
    data.columns.forEach(function (c, i) {
      var meta = columnMeta(chart, c);
      if (fi < 0 && (/^freq/i.test(c) || (meta && /^freq/.test(String(meta.quantity))))) fi = i;
    });
    if (ri < 0 || ii < 0) throw new Error("图表未映射 Z′ 与虚部列");
    if (fi < 0) throw new Error("图表数据中找不到频率列（freq…）");
    if (data.columns.indexOf(EIS_FIT_COLUMNS[0]) >= 0) throw new Error("图表已含 EIS 拟合列；请先撤销旧拟合");
    var used = [];
    data.rows.forEach(function (r, idx) {
      var f = Number(r[fi]), a = Number(r[ri]), b = Number(r[ii]);
      if (isFinite(f) && f > 0 && isFinite(a) && isFinite(b)) used.push([idx, f, a, b]);
    });
    if (used.length < 4) throw new Error("有效 EIS 数据点少于 4 个");
    var detected = detectConvention(mapping.y, columnMeta(chart, mapping.y));
    var body = node("div", { className: "peak-fit-layout", "data-testid": "eis-dialog" });
    var controls = node("div", { className: "peak-fit-controls" });
    var preview = node("div", { className: "peak-fit-preview", "data-testid": "eis-plot" });
    var preset = select(EIS_PRESETS.map(function (c) { return [c, c]; }).concat([["custom", "自定义…"]]),
      EIS_PRESETS[0], "eis-preset");
    var custom = node("input", { type: "text", value: EIS_PRESETS[0], "data-testid": "eis-circuit" });
    custom.disabled = true;
    var conv = select([["", "请选择"], ["-Z''", "列为 −Z″（容性为正）"], ["Z''", "列为 Z″（容性为负）"]],
      detected || "", "eis-convention");
    var weight = select([["modulus", "模值加权 |Z|"], ["proportional", "比例加权"], ["unit", "等权"]],
      "modulus", "eis-weighting");
    var table = node("table", { className: "peak-fit-table", "data-testid": "eis-params" });
    var status = node("div", { className: "peak-fit-status", "data-testid": "eis-status",
      text: detected ? "虚部约定由列「" + mapping.y + "」判定为 " + detected
        : "无法从列「" + mapping.y + "」判定虚部符号，请选择约定" });
    var stats = node("div", { "data-testid": "eis-stats" });
    [field("等效电路", preset), field("电路字符串", custom), field("虚部约定", conv),
      field("加权", weight)].forEach(function (f) { controls.appendChild(f); });
    controls.appendChild(table);
    controls.appendChild(stats);
    controls.appendChild(status);
    body.appendChild(controls);
    body.appendChild(preview);
    var result = null, inputs = {};
    function physical() {
      var sign = conv.value === "-Z''" ? -1 : 1;
      return used.map(function (u) { return sign * u[3]; });
    }
    function rebuild() {
      result = null;
      var names = paramNames(custom.value);
      var g = conv.value ? eisGuess(names, used.map(function (u) { return u[1]; }),
        used.map(function (u) { return u[2]; }), physical()) : {};
      table.innerHTML = "";
      table.appendChild(node("tr", {}, ["参数", "初值", "拟合值", "± 标准误", ""].map(function (t) {
        return node("th", { text: t }); })));
      inputs = {};
      names.forEach(function (n) {
        var input = node("input", { type: "number", step: "any", value: g[n] !== undefined ? +g[n].toPrecision(4) : "",
          "data-param": n });
        inputs[n] = input;
        table.appendChild(node("tr", { "data-row": n }, [node("td", { text: n }), node("td", {}, [input]),
          node("td", { "data-value": n, text: "—" }), node("td", { "data-err": n, text: "—" }),
          node("td", { "data-bound": n, text: "" })]));
      });
      draw();
    }
    function draw() {
      var sign = conv.value === "Z''" ? -1 : 1;
      var series = [{ points: used.map(function (u) { return [u[2], sign * u[3]]; }), kind: "dot", color: "#455a64" }];
      if (result) series.push({ points: result.Z_fit.real.map(function (v, i) {
        return [v, result.Z_fit.minus_imag[i]]; }), kind: "line", color: "#d32f2f" });
      setPlot(preview, series, { equal: true, xLabel: "Z′ (Ω) — −Z″ (Ω)" + (result ? "；红线为拟合" : "") });
    }
    function fit() {
      if (!conv.value) { status.textContent = "请先选择虚部约定"; return Promise.reject(new Error("conv")); }
      var initial = {};
      Object.keys(inputs).forEach(function (n) { if (inputs[n].value !== "") initial[n] = Number(inputs[n].value); });
      status.textContent = "正在拟合…";
      return post("/api/fit/eis", { f: used.map(function (u) { return u[1]; }),
        z_real: used.map(function (u) { return u[2]; }), im: used.map(function (u) { return u[3]; }),
        im_convention: conv.value, circuit: custom.value, initial: initial, weighting: weight.value
      }).then(function (res) {
        result = res;
        var active = res.convergence.active_bounds || [];
        res.param_names.forEach(function (n) {
          var v = table.querySelector('[data-value="' + n + '"]');
          var e = table.querySelector('[data-err="' + n + '"]');
          var b = table.querySelector('[data-bound="' + n + '"]');
          if (v) v.textContent = fmt(res.params[n]);
          if (e) e.textContent = res.std_errors[n] === null ? "—" : fmt(res.std_errors[n], 2);
          if (b) b.textContent = active.indexOf(n) >= 0 ? "⚠ 边界" : "";
        });
        stats.textContent = "χ² = " + fmt(res.chi2) + " · χ²/dof = " + fmt(res.reduced_chi2) +
          " · dof = " + res.dof + (res.warnings.length ? " · ⚠ " + res.warnings.join("；") : "");
        status.textContent = res.convergence.success ? "拟合完成" : "拟合未收敛：" + res.convergence.message;
        draw();
        return res;
      }).catch(function (err) { status.textContent = err.message; throw err; });
    }
    function write() {
      var ready = result ? Promise.resolve(result) : fit();
      return ready.then(function () {
        var fitRe = {}, fitMi = {};
        used.forEach(function (u, k) { fitRe[u[0]] = result.Z_fit.real[k]; fitMi[u[0]] = result.Z_fit.minus_imag[k]; });
        var columns = data.columns.concat(EIS_FIT_COLUMNS);
        var rows = data.rows.map(function (r, idx) {
          return r.concat([fitRe[idx] !== undefined ? fitRe[idx] : null, fitMi[idx] !== undefined ? fitMi[idx] : null]);
        });
        var merged = { columns: columns, rows: rows };
        var info = chart.data.source_info ? JSON.parse(JSON.stringify(chart.data.source_info)) : null;
        if (info && info.value_fingerprint && global.FigDiagram && typeof global.FigDiagram.hash === "function") {
          info.value_fingerprint = { algorithm: "canonical_columns_rows_json_sha256",
            sha256: global.FigDiagram.hash(merged), columns: columns, row_count: rows.length };
        }
        if (info) merged.source_info = info;
        var sourceRef = (info && (info.locator || info.uri || info.path || info.ref || info.id || info.file_name)) ||
          chart.data.source_ref || chart.data.ref || ("eis-fit:" + chartEl.id);
        var params = result.param_names.map(function (n) { return n + "=" + fmt(result.params[n]); }).join(", ");
        var rawSha = [chart.data.raw_source_sha256, chart.data.source_info && chart.data.source_info.sha256]
          .filter(function (v) { return typeof v === "string" && /^(sha256:)?[0-9a-fA-F]{64}$/.test(v); })[0];
        var dataOp = { op: "set_chart_data", targets: [chartEl.id], data: merged, approved: true,
          source_ref: sourceRef, version: "eis-fit/1" };
        if (rawSha) { dataOp.raw_source_sha256 = rawSha; dataOp.source_info = info; }
        else delete merged.source_info;
        var ops = [
          dataOp,
          { op: "set_chart_properties", targets: [chartEl.id], properties: { characterization: {
            fit_model: "EIS " + result.circuit + " (" + params + ")", fit_source: "fitted_in_app",
            curves: [{ role: "fit", column: EIS_FIT_COLUMNS[1], label: "拟合 " + result.circuit }] } } },
          { op: "note", note: JSON.stringify({ schema: "eis-fit/1", chart_id: chartEl.id,
            circuit: result.circuit, weighting: result.weighting, params: result.params,
            std_errors: result.std_errors, chi2: result.chi2, reduced_chi2: result.reduced_chi2,
            active_bounds: result.convergence.active_bounds, im_convention: result.im_convention,
            engine_version: result.engine_version }) }
        ];
        return commit(app, ops, "写入 EIS 拟合", status);
      }).catch(function () { return false; });
    }
    preset.addEventListener("change", function () {
      custom.disabled = preset.value !== "custom";
      if (preset.value !== "custom") custom.value = preset.value;
      rebuild();
    });
    custom.addEventListener("change", rebuild);
    conv.addEventListener("change", rebuild);
    weight.addEventListener("change", function () { result = null; draw(); });
    rebuild();
    return global.Ui.modal({
      title: "EIS 等效电路拟合 · " + (chartEl.name || "Nyquist"),
      className: "ui-modal-wide peak-fit-modal analysis-modal",
      body: body,
      actions: [
        { label: "拟合", onClick: function () { return fit().then(function () { return false; }, function () { return false; }); } },
        { label: "写入图表", primary: true, onClick: function () { return write(); } }
      ]
    });
  }

  function open(chartId) {
    var app = global.App, doc = app && app.doc;
    var chartEl = global.FigDoc && global.FigDoc.get(doc, chartId);
    if (!chartEl || chartEl.type !== "chart") throw new Error("未找到图表");
    if (!global.Ui || typeof global.Ui.modal !== "function") throw new Error("Ui.modal 不可用");
    var technique = techniqueOf(chartEl.chart || {});
    if (technique === "bet") return openBet(app, chartEl);
    if (technique === "eis") return openEis(app, chartEl);
    throw new Error("仅支持 BET / EIS 图表");
  }

  global.AnalysisDialogs = { open: open, techniqueOf: techniqueOf, detectConvention: detectConvention };
})(typeof globalThis !== "undefined" ? globalThis : this);
