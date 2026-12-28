(function (global) {
  "use strict";
  var BIC_EVIDENCE_LIMITS = [2, 6, 10]; // 经验分级。
  var TEMPLATE_BIC_DELTA = 10; // 经验默认值。
  var REPORT_MIN_SNR = 3; // 经验默认值。
  var BIC_RSS_FLOOR = Math.pow(2, -1022); // 与 numpy.finfo(float).tiny 一致。

  function boundsText(flags) {
    var names = { center: "中心", fwhm: "FWHM", fwhm_low: "低侧 FWHM",
      fwhm_high: "高侧 FWHM", height: "高度", eta: "η" };
    return flags.length ? "顶界：" + flags.map(function (flag) {
      return names[flag] || flag;
    }).join("、") : "—";
  }

  function node(tag, attrs, children) {
    var svgTags = /^(svg|path|circle|line|text)$/i;
    var el = svgTags.test(tag)
      ? document.createElementNS("http://www.w3.org/2000/svg", tag)
      : document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (key) {
      if (key === "text") el.textContent = attrs[key];
      else if (key === "value") el.value = attrs[key];
      else if (key === "className") {
        if (svgTags.test(tag)) el.setAttribute("class", attrs[key]);
        else el.className = attrs[key];
      }
      else el.setAttribute(key, attrs[key]);
    });
    (children || []).forEach(function (child) { el.appendChild(child); });
    return el;
  }
  function field(label, input) {
    var wrap = node("label", { className: "peak-fit-field" });
    wrap.appendChild(node("span", { text: label }));
    wrap.appendChild(input);
    return wrap;
  }
  function valueInput(value, step, min, precision) {
    var number = Number(value);
    var shown = isFinite(number)
      ? (precision === 3 ? Number(number.toPrecision(3)).toString() : number.toFixed(2))
      : value;
    return node("input", { type: "number", value: shown, step: step || "any",
      min: min === undefined ? "" : min });
  }
  function chartData(chart) {
    var data = chart.data && chart.data.inline;
    if (!data || !Array.isArray(data.columns) || !Array.isArray(data.rows)) {
      throw new Error("分峰拟合需要图表内联数据");
    }
    var mapping = chart.mapping || {};
    var xi = data.columns.indexOf(mapping.x), yi = data.columns.indexOf(mapping.y);
    if (xi < 0 || yi < 0) throw new Error("图表未映射 x/y 数据列");
    var rows = data.rows.filter(function (row) {
      return row && isFinite(Number(row[xi])) && isFinite(Number(row[yi]));
    });
    if (rows.length < 5) throw new Error("有效拟合点少于 5 个");
    return { data: data, rows: rows, xi: xi, yi: yi,
      x: rows.map(function (row) { return Number(row[xi]); }),
      y: rows.map(function (row) { return Number(row[yi]); }) };
  }
  function svgPath(points, sx, sy) {
    return points.map(function (p, i) {
      return (i ? "L" : "M") + sx(p[0]).toFixed(2) + "," + sy(p[1]).toFixed(2);
    }).join(" ");
  }
  function movingMaxima(x, y, lo, hi) {
    var selected = x.map(function (v, i) { return [v, y[i]]; })
      .filter(function (p) { return p[0] >= lo && p[0] <= hi; })
      .sort(function (a, b) { return a[0] - b[0]; });
    var smooth = selected.map(function (_, i) {
      var a = Math.max(0, i - 2), b = Math.min(selected.length, i + 3);
      return selected.slice(a, b).reduce(function (sum, p) { return sum + p[1]; }, 0) / (b - a);
    });
    var peaks = [];
    for (var i = 1; i < smooth.length - 1; i++) {
      if (smooth[i] > smooth[i - 1] && smooth[i] >= smooth[i + 1]) {
        peaks.push({ position: selected[i][0], height: smooth[i] });
      }
    }
    return peaks.sort(function (a, b) { return b.height - a.height; }).slice(0, 12);
  }
  function componentLetter(index) {
    var value = index + 1, label = "";
    while (value > 0) {
      value--;
      label = String.fromCharCode(65 + value % 26) + label;
      value = Math.floor(value / 26);
    }
    return label;
  }
  function parseConstraintExpression(expression, parameter, ids, componentId) {
    var input = String(expression == null ? "" : expression).trim();
    if (!input) return { kind: "free" };
    if (/^fix$/i.test(input)) {
      if (parameter === "area") throw new Error("面积不支持 fix");
      return { kind: "fixed" };
    }
    var number = "[+-]?(?:\\d+(?:\\.\\d*)?|\\.\\d+)(?:[eE][+-]?\\d+)?";
    if (parameter !== "area") {
      var bounds = input.match(new RegExp("^(" + number + ")\\s*,\\s*(" + number + ")$"));
      if (bounds) {
        var lo = Number(bounds[1]), hi = Number(bounds[2]);
        if (!isFinite(lo) || !isFinite(hi) || lo >= hi) {
          throw new Error("范围必须是递增的两个有限数值");
        }
        return { kind: "bounds", bounds: [lo, hi] };
      }
    }
    if (parameter === "fwhm" && /^[A-Za-z]$/.test(input)) input += "*1";
    var match;
    if (parameter === "center") {
      match = input.match(new RegExp("^([A-Za-z])([+-])(" + number + ")(?:#(" + number + "))?$"));
    } else if (["fwhm", "area", "alpha", "beta", "gauss_fwhm", "eta"].indexOf(parameter) >= 0) {
      match = input.match(new RegExp("^([A-Za-z])\\*(" + number + ")(?:#(" + number + "))?$"));
    }
    if (!match) throw new Error("约束表达式格式无效");
    var letter = match[1].toUpperCase();
    var index = letter.charCodeAt(0) - 65;
    var reference = Array.isArray(ids) ? ids[index] : ids && ids[letter];
    if (!reference) throw new Error("引用字母 " + letter + " 不存在");
    if (reference === componentId) throw new Error("不能引用自身");
    var value = Number(match[parameter === "center" ? 3 : 2]);
    var tolerance = Number(match[parameter === "center" ? 4 : 3] || 0);
    if (parameter === "center" && value < 0) throw new Error("峰位偏移请使用单独的 + 或 - 号");
    if (!isFinite(value) || !isFinite(tolerance) || tolerance < 0) {
      throw new Error("约束值必须有限且容差不能小于 0");
    }
    if (parameter !== "center" && value - tolerance <= 0) {
      throw new Error("比例及其容差范围必须大于 0");
    }
    return { kind: "relation", relation: {
      type: "relation", component: componentId, reference: reference,
      parameter: parameter, op: parameter === "center" ? "+" : "*",
      value: parameter === "center" && match[2] === "-" ? -value : value,
      tolerance: tolerance
    } };
  }

  var RESULT_COLUMNS = ["sample/chart", "region", "component", "shape", "center", "center_err",
    "fwhm", "fwhm_err", "area", "area_pct", "area_pct_sd", "snr", "constraints", "charge_shift",
    "background", "r2", "reduced_chi2", "converged", "fit_mode", "calibration", "conflicts",
    "source_sha256", "offset_exceptions", "charge_reference", "charge_target_eV", "charge_reference_region",
    "source_file", "import_batch_id", "chart_id"];
  function relationConflictText(result, conflict) {
    var component = (result.components || []).find(function (item) { return item.id === conflict.component; });
    var parameter = {center: "中心", fwhm: "半峰宽", area: "面积"}[conflict.parameter] || conflict.parameter;
    var unit = ["center", "fwhm"].includes(conflict.parameter) ? " eV" : "";
    return "规则与范围冲突：" + (component ? component.label : conflict.component) + " " + parameter +
      "按规则应为 " + Number(conflict.expected).toFixed(2) + unit + "，已限制在范围 " +
      conflict.bounds.join("–") + unit + " 内（以有出处的范围为准）；实际 " +
      Number(conflict.actual).toFixed(2) + unit;
  }
  function componentConflicts(result, component) {
    return (result.relation_conflicts || []).filter(function (conflict) {
      return conflict.component === component.id;
    }).map(function (conflict) { return relationConflictText(result, conflict); }).join("；");
  }
  function constraintDescription(spec, component) {
    var cfg = (spec.components || []).find(function (c) { return c.id === component.id; }) || {};
    var fixed = Object.keys(cfg).filter(function (key) { return cfg[key] && cfg[key].fixed === true; });
    return JSON.stringify({ fixed: fixed, relations: (spec.constraints || []).filter(function (r) {
      return r.component === component.id || (r.components || []).indexOf(component.id) >= 0;
    }) });
  }
  function resultsCsv(entries) {
    var rows = [RESULT_COLUMNS];
    entries.forEach(function (entry) {
      var spec = entry.spec, result = entry.result, correction = spec.charge_correction || {};
      result.components.forEach(function (c) {
        var errors = c.standard_errors || {};
        var cfg = (spec.components || []).find(function (item) { return item.id === c.id; }) || {};
        rows.push([entry.chartEl.name || entry.chartEl.id, entry.region, c.label, c.shape || cfg.shape,
          c.center, c.center_sd == null ? errors.center : c.center_sd, c.fwhm,
          c.fwhm_sd == null ? errors.fwhm : c.fwhm_sd, c.area, c.area_percent, c.area_pct_sd,
          c.signal_to_noise == null && result.quality && result.quality.sigma
            ? c.height / result.quality.sigma : c.signal_to_noise,
          constraintDescription(spec, c), correction.shift || 0,
          typeof spec.background === "object" ? spec.background.type : spec.background,
          result.r_squared, result.reduced_chi2, result.converged, spec.fit_mode || "independent",
          c.calibration || cfg.calibration || "", componentConflicts(result, c), sourceHash(entry.chartEl),
          JSON.stringify((spec.shared || {}).offset_exceptions || []), correction.reference_component || "none / 未校正",
          correction.target_eV, correction.reference_region || "",
          (entry.chartEl.chart.data.source_info || {}).file_name || "",
          (entry.chartEl.chart.data.source_info || {}).import_batch_id || "", entry.chartEl.id]);
      });
    });
    return "\ufeff" + rows.map(function (row) {
      return row.map(function (v) { return '"' + String(v == null ? "" : v).replace(/"/g, '""') + '"'; }).join(",");
    }).join("\r\n");
  }
  function methodsText(entries) {
    return entries.map(function (entry) {
      var spec = entry.spec, result = entry.result, correction = spec.charge_correction || {};
      var software = spec.software || { name: "科研绘图工作台", version: "unknown" };
      var background = typeof spec.background === "object" ? spec.background.type : spec.background;
      var shapes = result.components.map(function (c) {
        var cfg = (spec.components || []).find(function (item) { return item.id === c.id; }) || {};
        var shape = c.shape || cfg.shape;
        return c.label + ": " + shape + " (fwhm=" + Number(c.fwhm).toFixed(4) + " eV" +
          (shape === "la" ? ", alpha=" + Number(c.alpha).toFixed(4) + ", beta=" + Number(c.beta).toFixed(4) +
            ", gauss_fwhm=" + Number(c.gauss_fwhm).toFixed(4) + " eV; area integrated within fit window" :
            ", eta=" + Number(c.eta).toFixed(4)) +
          "; calibration=" + (c.calibration || cfg.calibration || "none / 未标定") + ")";
      }).join("; ");
      var constraints = result.components.map(function (c) { return c.label + " " + constraintDescription(spec, c); }).join("; ");
      var uncertainty = result.uncertainty;
      var errorMethod = uncertainty ? "Monte Carlo 请求 " + uncertainty.requested + " 份，完成 " + uncertainty.completed + " 份" +
        (uncertainty.converged == null ? "" : "，其中 " + uncertainty.converged + " 份收敛") +
        " / Monte Carlo requested " + uncertainty.requested + ", completed " + uncertainty.completed +
        (uncertainty.converged == null ? "" : ", of which " + uncertainty.converged +
          " converged; SD uses converged refits only") +
        (uncertainty.timed_out ? "; 已超时 / timed out" : "") +
        " (Gaussian noise with residual SD; seed=" + (uncertainty.seed == null ? "unspecified" : uncertainty.seed) +
        "; time limit=" + (uncertainty.time_limit_seconds || 30) + " s)" :
        "covariance approximation / 协方差近似标准误";
      var reference = correction.reference_component || (correction.shift ? "manual / 手动" : "none / 未校正");
      var delta = Number(correction.shift || 0).toFixed(4);
      var target = correction.target_eV == null ? "—" : Number(correction.target_eV).toFixed(4) + " eV";
      var shared = spec.fit_mode === "global" ? JSON.stringify(spec.shared) : "off / 关闭";
      var positions = "";
      if (spec.fit_mode === "global" && spec.shared_result) {
        var sharing = spec.shared_result, labels = sharing.component_labels || {};
        function names(keys) { return (keys || []).map(function (id) { return labels[id] || id; }).join("、") || "无"; }
        positions = "。峰位共享：" + names(sharing.shared_offsets) +
          "；逐样品独立：" + names(sharing.independent_offsets) +
          "（相对首峰；保留样品内约束与绝对边界）";
      }
      return (entry.chartEl.name || entry.chartEl.id) + " · " + entry.region + "\n" +
        "中文方法：使用 " + software.name + " " + software.version + "（peak engine " + result.engine_version +
        "）分析 XPS；荷电校正基准 " + reference + "，目标 " + target + "，Δ=" + delta +
        " eV。背景为 " + background + "（端点平均 " + (spec.endpoint_points || 5) +
        " 点）；峰形及标定：" + shapes + "。约束：" + constraints + "。联合拟合设置：" + shared +
        positions + (correction.reference_source ? "。基准出处：" + correction.reference_source : "") +
        (spec.template_recommendation ? "。模板推荐：" + spec.template_recommendation.reason : "") +
        (spec.series_comparison ? "。系列比较：" + JSON.stringify(spec.series_comparison) : "") +
        "。误差方法：" + errorMethod + "。\n" +
        "English methods: XPS spectra were analyzed with " + software.name + " " + software.version +
        " (peak engine " + result.engine_version + "). Charge reference: " + reference + ", target " + target +
        ", Δ=" + delta + " eV. Background: " + background + " (" + (spec.endpoint_points || 5) +
        " endpoint points). Line shapes and calibration: " + shapes + ". Constraints: " + constraints +
        ". Global fitting settings: " + shared + ". Charge reference region: " + (correction.reference_region || "unspecified") +
        ". Charge reference source: " + (correction.reference_source || "unspecified") + ". Uncertainty: " + errorMethod + ".";
    }).join("\n\n");
  }
  function downloadText(content, name, type) {
    var blob = new Blob([content], { type: type || "text/plain;charset=utf-8" });
    var link = node("a", { href: URL.createObjectURL(blob), download: name });
    link.click();
    setTimeout(function () { URL.revokeObjectURL(link.href); }, 1000);
  }
  function sourceHash(el) {
    var data = el.chart && el.chart.data || {}, info = data.source_info || {};
    return String(info.sha256 || data.raw_source_sha256 || "").replace(/^sha256:/i, "").toLowerCase();
  }
  function chartRegion(el) {
    var info = el.chart.data.source_info || {};
    return info.block_label || info.block && info.block.label || el.name || "";
  }
  function normalizeXpsRegion(value) {
    var normalized = String(value || "").replace(/\s+(?:scan|region)\b.*$/i, "")
      .toLowerCase().replace(/\s+/g, "").replace(/[‐‑‒–—−]/g, "-");
    var subshell = normalized.match(/^([a-z]{1,2}\d[spdf])(?:\d(?:\/\d)?)?$/);
    if (subshell) return subshell[1];
    var table = global.FigPresets && global.FigPresets.xpsElementLines && global.FigPresets.xpsElementLines();
    var symbol = table && Object.keys(table.elements).find(function (key) { return key.toLowerCase() === normalized; });
    var main = symbol && table.elements[symbol].lines.find(function (line) { return line.role === "main"; });
    var shell = main && main.line.match(/\d[spdf]/i);
    if (shell) return normalized + shell[0].toLowerCase();
    return normalized === "c" ? "c1s" : normalized;
  }
  function xpsRegionElement(value) {
    var normalized = normalizeXpsRegion(value);
    var match = normalized.match(/^([a-z]{1,2})\d[spdf]/);
    var table = global.FigPresets && global.FigPresets.xpsElementLines && global.FigPresets.xpsElementLines();
    var elements = table && table.elements || {};
    var symbol = match && Object.keys(elements).find(function (key) { return key.toLowerCase() === match[1]; });
    return symbol && (elements[symbol].lines || []).some(function (line) {
      return normalizeXpsRegion(symbol + line.line) === normalized;
    }) ? symbol : null;
  }
  function loadUserTemplates() {
    return fetch("/api/xps/user-templates").then(function (response) { return response.json(); })
      .then(function (payload) {
        if (!payload.ok) throw new Error(payload.error || "读取用户模板失败");
        return payload.templates;
      });
  }
  function rawSpectrum(el) {
    var data = chartData(el.chart), columns = data.data.columns;
    var original = columns.indexOf("Original " + el.chart.mapping.x);
    var previous = ((el.chart.data.source_info || {}).instrument || {}).charge_correction;
    return { x: data.rows.map(function (row) {
      return original >= 0 ? Number(row[original]) : Number(row[data.xi]) - Number(previous && previous.shift || 0);
    }), y: data.y, chartEl: el };
  }
  function isSurvey(el) {
    var data = chartData(el.chart);
    return /wide|survey|全谱|宽谱|^su1s$/i.test(chartRegion(el)) ||
      Math.max.apply(null, data.x) - Math.min.apply(null, data.x) >= 500;
  }
  function elementRecord(charts) {
    var record;
    charts.some(function (el) {
      var info = el.chart.data.source_info || {};
      record = [info.elements, info.provenance && info.provenance.elements].find(function (item) {
        return item && Array.isArray(item.confirmed);
      });
      return !!record;
    });
    return record || {};
  }
  function automaticElements(record) {
    return (record.auto || record.detected || []).filter(function (item) {
      return typeof item === "string" || item.auto_checked !== false;
    }).map(function (item) { return typeof item === "string" ? item : item.symbol || item.element; });
  }
  function chargeReferencePicker(charts, prefix, initial) {
    initial = initial || { type: "c1s" };
    var select = node("select", { "data-testid": prefix + "-reference" });
    [["c1s", "外来碳 C 1s 284.8 eV（默认）"], ["au", "Au 4f7/2 84.0 eV"],
      ["custom", "自定义区域与目标结合能"], ["none", "不校正"],
      ["sp2", "石墨 sp² 284.4 eV（待核对，需原文；不推荐）"]].forEach(function (item) {
      var option = node("option", { value: item[0], text: item[1] });
      option.disabled = item[0] === "sp2"; select.appendChild(option);
    });
    select.value = initial.type;
    var regions = Array.from(new Set(charts.filter(function (el) { return !isSurvey(el); }).map(chartRegion)));
    var region = node("select", { "data-testid": prefix + "-reference-region" }, regions.map(function (name) {
      return node("option", { value: name, text: name });
    }));
    if (initial.region) region.value = initial.region;
    var target = valueInput(initial.target == null ? 284.8 : initial.target);
    target.setAttribute("data-testid", prefix + "-reference-target");
    var custom = node("div", {}, [field("基准区域", region), field("目标 BE (eV)", target)]);
    function sync() { custom.hidden = select.value !== "custom"; }
    select.addEventListener("change", sync); sync();
    return { element: node("div", {}, [field("荷电基准", select), custom]),
      read: function () {
        if (select.value === "custom" && (!region.value || target.value.trim() === "" || !isFinite(Number(target.value)))) {
          throw new Error("自定义基准需要区域与有限目标结合能");
        }
        return { type: select.value, region: region.value, target: Number(target.value) };
      } };
  }
  function resolveChargeReference(charts, setting) {
    setting = setting || { type: "c1s" };
    if (setting.type === "none") return { reference_type: "none", reference_component: "none / 不校正", shift: 0 };
    if (!["c1s", "au", "custom"].includes(setting.type)) throw new Error("未知荷电基准");
    var region = setting.type === "c1s" ? "C 1s" : setting.type === "au" ? "Au 4f" : setting.region;
    var target = setting.type === "c1s" ? 284.8 : setting.type === "au" ? 84.0 : Number(setting.target);
    if (!region || !isFinite(target)) throw new Error("荷电基准需要区域与有限目标结合能");
    var el = charts.find(function (item) { return normalizeXpsRegion(chartRegion(item)) === normalizeXpsRegion(region); });
    if (!el) throw new Error("缺少可用的同源 " + region + " 荷电校正基准");
    var data = rawSpectrum(el), lo = Math.min.apply(null, data.x), hi = Math.max.apply(null, data.x);
    var peaks = movingMaxima(data.x, data.y, lo, hi);
    // Au 4f7/2 is the stronger branch; the selected narrow region must contain the reference.
    var measured = peaks.length ? peaks[0].position : data.x[data.y.indexOf(Math.max.apply(null, data.y))];
    return { reference_type: setting.type, reference_region: region,
      reference_component: setting.type === "c1s" ? "外来碳 C 1s (C–C/C–H)" : setting.type === "au" ? "Au 4f7/2" : "自定义 " + region,
      reference_source: setting.type === "c1s" ? "docs/references/xps/carbon-shifts.md" :
        setting.type === "au" ? "docs/references/xps/noble.json · Thermo/Cardiff Au metal 84.0 eV（ISO 值为 83.96 eV）" : "用户指定目标值",
      target_eV: target, measured_position_eV: measured, shift: target - measured, apply_to_siblings: false };
  }
  function recommendTemplate(region, confirmedElements, spectrum) {
    var templates = global.FigPresets.peakReferences().templates.filter(function (item) { return item.technique === "xps"; });
    var normalized = normalizeXpsRegion(region), confirmed = confirmedElements || [];
    var matched = templates.find(function (item) { return normalizeXpsRegion(item.region) === normalized; }) ||
      templates.find(function (item) { return normalizeXpsRegion(item.region) === "m2p" && /^(fe|co|ni|mn|cu)2p$/.test(normalized); });
    function choice(id, reason) { return Promise.resolve({ templateId: id, reason: reason, candidates: [] }); }
    if (normalized !== "c1s") return choice(matched && matched.id, "沿用区域参考模板映射");
    if (confirmed.includes("Ru")) return choice("xps-ru3d-c1s", "确认含 Ru，推荐 Ru 3d + C 1s 处理重叠");
    if (confirmed.includes("F")) return choice("xps-c1s-fluorinated", "确认含 F，推荐氟化碳模板");
    var metal = templates.find(function (item) { return item.id === "xps-c1s-carbon-metal"; });
    var carbides = metal.components.find(function (c) { return c.include_when && /M.C|碳化物/.test(c.label); });
    if (carbides && confirmed.some(function (symbol) { return carbides.include_when.elements_any.includes(symbol); })) {
      return choice(metal.id, "确认含易形成碳化物的元素，沿用参考库元素列表推荐碳载金属模板");
    }
    var ids = ["xps-c1s-carbon-metal", "xps-c1s-merged-284p8"];
    if (!spectrum || !Array.isArray(spectrum.x) || !Array.isArray(spectrum.y)) return Promise.reject(new Error("C 1s 模板比较需要实际谱 x/y"));
    var chart = spectrum.chartEl || { id: "template-comparison", type: "chart", name: region,
      chart: { characterization: { technique: "XPS", x_reverse: true }, data: {
        inline: { columns: ["x", "y"], rows: spectrum.x.map(function (x, i) { return [x, spectrum.y[i]]; }) },
        source_info: { block_label: region, elements: { confirmed: confirmed } } }, mapping: { x: "x", y: "y" } } };
    var correction = spectrum.correction || resolveChargeReference([chart], { type: "c1s" });
    var windows = ids.map(function (id) { return templates.find(function (t) { return t.id === id; }).window_eV; });
    var win = [Math.max.apply(null, windows.map(function (w) { return w[0]; })),
      Math.min.apply(null, windows.map(function (w) { return w[1]; }))];
    return ids.reduce(function (chain, id) {
      return chain.then(function (candidates) {
        var control = open(chart.id, { chartEl: chart, prepareOnly: true, templateId: id,
          confirmedElements: confirmed, window: win, userTemplates: [] });
        return control.prepare(correction).then(function (item) {
          candidates.push({ id: id, bic: item.result.bic, k: item.result.n_free }); return candidates;
        });
      });
    }, Promise.resolve([])).then(function (candidates) {
      var merged = candidates[1], carbon = candidates[0];
      var winner = carbon.bic < merged.bic - TEMPLATE_BIC_DELTA ? carbon : merged;
      return { templateId: winner.id, candidates: candidates,
        reason: "同一实际谱与窗口比较碳载金属/合并主峰：BIC=" + carbon.bic.toFixed(2) + "/" + merged.bic.toFixed(2) +
          (Math.abs(carbon.bic - merged.bic) <= TEMPLATE_BIC_DELTA ? "，差 ≤10，推荐参数更少的合并主峰（经验默认值）" : "，差 >10，推荐 BIC 较低模型（经验默认值）") };
    });
  }
  function chargeChartOperations(el, correction) {
    var chart = el.chart, data = JSON.parse(JSON.stringify(chart.data.inline));
    var info = JSON.parse(JSON.stringify(chart.data.source_info || {}));
    var xi = data.columns.indexOf(chart.mapping.x);
    var original = data.columns.length;
    data.columns.push("Original " + chart.mapping.x);
    data.rows.forEach(function (row) {
      var rawX = Number(row[xi]);
      row[original] = rawX; row[xi] = rawX + Number(correction.shift || 0);
    });
    info.instrument = info.instrument || {};
    info.instrument.charge_correction = Object.assign({}, correction, { apply_to_siblings: false });
    delete info.instrument.charge_correction.already_applied;
    if (info.value_fingerprint && global.FigDiagram) info.value_fingerprint = {
      algorithm: "canonical_columns_rows_json_sha256", sha256: global.FigDiagram.hash(data),
      columns: data.columns, row_count: data.rows.length
    };
    var characterization = JSON.parse(JSON.stringify(chart.characterization));
    Object.keys(characterization).forEach(function (key) {
      if (characterization[key] == null) delete characterization[key];
    });
    delete characterization.fit_source; delete characterization.fit_model;
    characterization.curves = (characterization.curves || []).filter(function (curve) {
      return data.columns.includes(curve.column);
    });
    return [{ op: "set_chart_properties", targets: [el.id], properties: { fit: null, characterization: null, axes: {
      xLabel: ((chart.axes || {}).xLabel || chart.mapping.x) + " (荷电校正 Δ=" + Number(correction.shift).toFixed(2) + " eV)"
    } } }, { op: "set_chart_data", targets: [el.id], data: data, approved: true,
      source_ref: info.locator || info.uri || info.path || info.ref || info.file_name || ("xps-report:" + el.id),
      version: "peak-fit/1", source_info: info, raw_source_sha256: sourceHash(el) },
    { op: "set_chart_properties", targets: [el.id], properties: { characterization: characterization } }];
  }
  function open(chartId, options) {
    options = options || {};
    var app = global.App, doc = app && app.doc;
    var chartEl = options.chartEl || global.FigDoc && global.FigDoc.get(doc, chartId);
    if (!chartEl || chartEl.type !== "chart") throw new Error("未找到拟合图表");
    if (options.prepareOnly) {
      chartEl = JSON.parse(JSON.stringify(chartEl));
      var raw = chartEl.chart.data.inline, mapping = chartEl.chart.mapping;
      var originalIndex = raw.columns.indexOf("Original " + mapping.x), xIndex = raw.columns.indexOf(mapping.x);
      var previous = ((chartEl.chart.data.source_info || {}).instrument || {}).charge_correction;
      if (previous) raw.rows.forEach(function (row) {
        row[xIndex] = originalIndex >= 0 ? row[originalIndex] : Number(row[xIndex]) - Number(previous.shift || 0);
      });
      var keep = raw.columns.map(function (name, index) { return index; }).filter(function (index) {
        var name = raw.columns[index];
        return name !== "Background" && name !== "Envelope" && name !== "Residual" &&
          name.indexOf("Component: ") !== 0 && index !== originalIndex;
      });
      raw.columns = keep.map(function (index) { return raw.columns[index]; });
      raw.rows = raw.rows.map(function (row) { return keep.map(function (index) { return row[index]; }); });
      if (previous) delete chartEl.chart.data.source_info.instrument.charge_correction;
      if (chartEl.chart.axes && chartEl.chart.axes.xLabel) {
        chartEl.chart.axes.xLabel = chartEl.chart.axes.xLabel.replace(/\s*\(荷电校正 Δ=[^)]*\)/g, "");
      }
      delete chartEl.chart.fit;
    }
    if (options.confirmedElements) {
      chartEl.chart.data.source_info = chartEl.chart.data.source_info || {};
      chartEl.chart.data.source_info.elements = Object.assign({}, chartEl.chart.data.source_info.elements,
        { confirmed: options.confirmedElements });
    }
    var chart = chartEl.chart || {};
    var technique = String((chart.characterization || {}).technique || "").toLowerCase();
    if (technique !== "xps" && technique !== "raman") {
      throw new Error("仅支持 XPS/Raman 图表");
    }
    var table = chartData(chart);
    var software = { name: "科研绘图工作台", version: "unknown" };
    var metadataReady = fetch("/api/health").then(function (r) { return r.json(); }).then(function (payload) {
      if (payload.ok) software.version = payload.version;
    }).catch(function () {});
    var refs = global.FigPresets.peakReferences();
    var xReverse = chart.characterization.x_reverse === true;
    var templates = refs.templates.filter(function (item) { return item.technique === technique; });
    var sourceInfo = chart.data.source_info || {};
    var region = sourceInfo.block_label ||
      (sourceInfo.block && sourceInfo.block.label) || chartEl.name || "";
    var confirmedElements = sourceInfo.elements &&
      Array.isArray(sourceInfo.elements.confirmed) ? sourceInfo.elements.confirmed : [];
    var confirmedCategories = sourceInfo.elements && sourceInfo.elements.categories || {};
    var elementLineTable = global.FigPresets &&
      typeof FigPresets.xpsElementLines === "function"
      ? FigPresets.xpsElementLines() : null;
    var lineElements = elementLineTable && elementLineTable.elements || {};
    var MANUAL_TEMPLATE = "__manual__";
    function normalizeRegion(value) {
      return normalizeXpsRegion(value);
    }
    function xpsRegionMatch(template, value) {
      var target = normalizeRegion(template.region);
      var current = normalizeRegion(value);
      if (!target || !current) return false;
      if (target === "m2p") return /^(fe|co|ni|mn|cu)2p(?:\d|$)/.test(current);
      return current === target ||
        (current.indexOf(target) === 0 && /[\d/]/.test(current.charAt(target.length)));
    }
    var isC1s = technique === "xps" && xpsRegionMatch({ region: "C 1s" }, region);
    var suggested = technique === "xps"
      ? (templates.find(function (item) {
        return normalizeRegion(item.region) === normalizeRegion(region);
      }) || templates.find(function (item) { return xpsRegionMatch(item, region); }))
      : templates.find(function (item) {
        return region && new RegExp(item.id.indexOf("raman") === 0 ? "raman" :
          item.id.split("-")[1], "i").test(region);
      });
    if (isC1s && confirmedElements.length) {
      var preferredId = confirmedElements.indexOf("Ru") >= 0 ? "xps-ru3d-c1s" :
        (confirmedElements.indexOf("F") >= 0 ? "xps-c1s-fluorinated" :
        (confirmedElements.some(function (symbol) {
          return confirmedCategories[symbol] === "metal";
        }) ? "xps-c1s-carbon-metal" : "xps-c1s-carbon"));
      suggested = templates.find(function (item) { return item.id === preferredId; }) || suggested;
    }
    if (options.templateId) suggested = templates.find(function (item) { return item.id === options.templateId; });
    var body = node("div", { className: "peak-fit-layout", "data-testid": "peak-fit-dialog",
      "data-modal-shortcuts": "own", tabindex: "0" });
    var controls = node("div", { className: "peak-fit-controls" });
    var right = node("div", { className: "peak-fit-right" });
    var preview = node("div", { className: "peak-fit-preview" });
    var windowInputs = [valueInput(Math.min.apply(null, table.x)),
      valueInput(Math.max.apply(null, table.x))];
    var bg = node("select", {}, ["shirley", "linear", "none"].map(function (name) {
      var o = node("option", { value: name, text: name });
      return o;
    }));
    var nPoints = valueInput(5, 1, 1);
    var templateSelect = node("select", { "data-testid": "peak-fit-template" });
    var preserveManualModel = false;
    function addUserTemplates(records) {
      var matching = records.filter(function (item) { return normalizeRegion(item.region) === normalizeRegion(region); });
      if (!matching.length) return;
      var group = node("optgroup", { label: "我的模板" });
      matching.forEach(function (item) {
        var template = { id: "user:" + item.id, label: item.name, region: item.region,
          technique: "xps", window_eV: item.spec.window, components: item.model.components,
          user_model: item };
        templates.push(template);
        group.appendChild(node("option", { value: template.id, text: item.name + (item.default ? "（默认）" : "") }));
      });
      templateSelect.appendChild(group);
    }
    if (technique === "xps") {
      templateSelect.appendChild(node("option", { value: MANUAL_TEMPLATE,
        text: "不使用模板（手动添加组分）" }));
    }
    var templateGroups = [];
    templates.forEach(function (item) {
      var label = item.region || "其他";
      var group = templateGroups.find(function (entry) { return entry.label === label; });
      if (!group) {
        group = { label: label, items: [] };
        templateGroups.push(group);
      }
      group.items.push(item);
    });
    templateGroups.forEach(function (group) {
      var options = group.items.map(function (item) {
        return node("option", { value: item.id,
          text: (item.title || item.name || item.id) + (item.guidance_only ? "（仅参考，不自动生成峰）" : "") });
      });
      templateSelect.appendChild(node("optgroup", { label: group.label }, options));
    });
    if (suggested) templateSelect.value = suggested.id;
    else if (technique === "xps") templateSelect.value = MANUAL_TEMPLATE;
    var material = node("input", { type: "text", placeholder: "材料描述（可选）" });
    var elementRecommendation = node("div", {
      className: "peak-fit-element-recommendation", "data-testid": "peak-fit-recommendation"
    });
    if (suggested) {
      var suggestionBits = [];
      if (region) suggestionBits.push("区域 " + region);
      if (confirmedElements.length) suggestionBits.push("已确认元素 " + confirmedElements.join("、"));
      var suggestionPrefix = suggestionBits.length ? "按" + suggestionBits.join("、") + "推荐" : "推荐";
      elementRecommendation.textContent = "建议（可更改，不强制）：" + suggestionPrefix + "「" +
        (suggested.title || suggested.name || suggested.id) + "」。请先核对下方模板来源与限制，再从下拉菜单选择；更换模板会重新初始化组分。";
    } else {
      elementRecommendation.textContent = "未找到匹配的参考模板；可在下拉菜单中手动选择，或手动添加组分。";
    }
    var chargeSelect = node("select", { "data-testid": "peak-fit-charge" });
    var chargeSource = node("select", { "data-testid": "peak-fit-charge-source" });
    var chargeOn = node("input", { type: "checkbox", "data-testid": "peak-fit-charge-on" });
    var chargeMeasured = valueInput(Math.max.apply(null, table.x));
    chargeMeasured.setAttribute("data-testid", "peak-fit-charge-measured");
    var chargeTarget = valueInput(284.8);
    chargeTarget.setAttribute("data-testid", "peak-fit-charge-target");
    var manualDelta = valueInput(0);
    manualDelta.setAttribute("data-testid", "peak-fit-manual-delta");
    var manualDeltaField = field("手动 Δ (eV)", manualDelta);
    manualDeltaField.hidden = true;
    var chargeDelta = node("span", { className: "peak-fit-charge-delta",
      "data-testid": "peak-fit-charge-delta" });
    var chargeNote = node("div", { className: "peak-fit-charge-note",
      "data-testid": "peak-fit-charge-note" });
    var chargeWarning = node("div", { className: "peak-fit-charge-warning",
      "data-testid": "peak-fit-charge-warning" });
    var chargePick = node("button", { type: "button", className: "ui-btn",
      text: "在预览中选峰位", "data-testid": "peak-fit-charge-pick" });
    var chargeAuto = node("button", { type: "button", className: "ui-btn",
      text: "自动", "data-testid": "peak-fit-charge-auto" });
    var chargeSiblings = node("input", { type: "checkbox",
      "data-testid": "peak-fit-charge-siblings" });
    var peakList = node("div", { className: "peak-fit-components" });
    var stats = node("div", { className: "peak-fit-stats" });
    var rulesPanel = node("div", { className: "peak-fit-rules",
      "data-testid": "peak-fit-rules" });
    var autoFit = node("button", { type: "button", className: "ui-btn",
      text: "自动分峰", "data-testid": "peak-fit-auto" });
    var removeLowSnrButton = node("button", { type: "button", className: "ui-btn",
      text: "移除低信噪比组分并重新拟合", hidden: true,
      "data-testid": "peak-fit-remove-low-snr" });
    var mcButton = node("button", { type: "button", className: "ui-btn", text: "估计误差（Monte Carlo）",
      "data-testid": "peak-fit-mc" });
    mcButton.addEventListener("click", function () {
      mcButton.disabled = true;
      performFit({ monte_carlo: 50 }).catch(function () {}).finally(function () { mcButton.disabled = false; });
    });
    var batchButton = node("button", { type: "button", className: "ui-btn",
      text: "套用到其他图表…", disabled: true, "data-testid": "peak-fit-batch" });
    var status = node("div", { className: "peak-fit-status", "aria-live": "polite" });
    var showResidual = node("input", { type: "checkbox", "data-testid": "peak-fit-residual" });
    var components = [];
    var constraintRules = [];
    var ruleCards = [];
    var elementRuleOverrides = Object.create(null);
    var expressionErrors = [];
    var result = null;
    var uncertaintySpec = null;
    var writeSpecOverride = null;
    var laDefaults = { alpha: [1, 0.5, 3], beta: [1, 0.3, 3], gauss_fwhm: [0.5, 0.05, 3] };
    var calibrations = [];
    var calibrationControls = node("div");
    function acquisitionValue(key) {
      var value = (sourceInfo.acquisition || {})[key];
      if (value == null) value = (sourceInfo.instrument || {})[key];
      return value && typeof value === "object" && value.value !== undefined ? value.value : value;
    }
    function calibrationMatches(item) {
      return xpsRegionMatch({ region: item.region }, region) &&
        ["instrument", "pass_energy"].every(function (key) {
          var current = key === "instrument" ? acquisitionValue("model") || acquisitionValue("instrument") : acquisitionValue(key);
          return current == null || item[key] == null || JSON.stringify(current) === JSON.stringify(item[key]);
        });
    }
    function loadCalibrations() {
      return fetch("/api/xps/shape-calibrations").then(function (response) { return response.json(); })
        .then(function (payload) {
          if (!payload.ok) throw new Error(payload.error);
          calibrations = payload.calibrations.filter(calibrationMatches);
          renderCalibrations();
        }).catch(function (err) { status.textContent = "读取峰形标定失败：" + err.message; });
    }
    function renderCalibrations() {
      calibrationControls.replaceChildren();
      calibrations.forEach(function (item) {
        var component = components.find(function (c) { return c.label === item.component || c.id === item.component; });
        if (!component) return;
        var use = node("input", { type: "checkbox", "data-testid": "peak-fit-calibration-" + component.id });
        use.checked = component.calibration === item.id;
        use.addEventListener("change", function () {
          if (use.checked) {
            component._beforeCalibration = JSON.parse(JSON.stringify(component));
            component.shape = item.shape;
            Object.keys(item.params).forEach(function (key) {
              component[key] = item.params[key]; component[key + "_fixed"] = true;
              if (component[key + "_bounds"]) component[key + "_bounds"] = [item.params[key], item.params[key]];
              component.expressions = component.expressions || {};
              if (key !== "eta") component.expressions[key] = "fix";
            });
            component.calibration = item.id;
          } else if (component._beforeCalibration) {
            var previous = component._beforeCalibration;
            Object.keys(component).forEach(function (key) { delete component[key]; });
            Object.assign(component, previous);
          }
          result = null; draw();
        });
        calibrationControls.appendChild(field("使用标定峰形（锁定） · " + item.component, use));
      });
    }
    function saveCalibration() {
      if (!result) { status.textContent = "请先完成拟合"; return false; }
      var select = node("select", { "data-testid": "peak-fit-calibration-component" }, result.components.map(function (c) {
        return node("option", { value: c.id, text: c.label });
      }));
      return global.Ui.modal({ title: "保存为峰形标定", body: field("组分", select), actions: [
        { label: "保存", primary: true, onClick: function () {
          var c = result.components.find(function (item) { return item.id === select.value; });
          var params = {};
          ["fwhm", "alpha", "beta", "gauss_fwhm", "eta", "fwhm_low", "fwhm_high"].forEach(function (key) {
            if (c[key] != null) params[key] = c[key];
          });
          return fetch("/api/xps/shape-calibrations", { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ region: region, component: c.label, shape: c.shape, params: params,
              pass_energy: acquisitionValue("pass_energy") == null ? null : acquisitionValue("pass_energy"),
              instrument: acquisitionValue("model") || acquisitionValue("instrument") || null,
              source: sourceInfo.file_name || chartEl.name })
          }).then(function (r) { return r.json(); }).then(function (payload) {
            if (!payload.ok) throw new Error(payload.error);
            return loadCalibrations().then(function () { return true; });
          }).catch(function (err) { status.textContent = err.message; return false; });
        } }
      ] });
    }
    var activeDelta = 0;
    var preparedCorrection = null;
    var manualChargeMeasured = false;
    var pickingChargePosition = false;
    var aiController = null;
    var rawWindowMin = Math.min.apply(null, table.x);
    var rawWindowMax = Math.max.apply(null, table.x);
    var sourceInstrument = sourceInfo.instrument || {};
    var currentCorrection = sourceInstrument.charge_correction || null;
    var sourceSha = String(sourceInfo.sha256 || chart.data.raw_source_sha256 || "")
      .replace(/^sha256:/i, "").toLowerCase();
    var siblingCorrection = null;
    if (technique === "xps" && !isC1s && sourceSha && Array.isArray(doc.elements)) {
      doc.elements.some(function (el) {
        if (!el || el.id === chartId || el.type !== "chart" || !el.chart) return false;
        var siblingData = el.chart.data || {};
        var siblingInfo = siblingData.source_info || {};
        var siblingSha = String(siblingInfo.sha256 || siblingData.raw_source_sha256 || "")
          .replace(/^sha256:/i, "").toLowerCase();
        var siblingRegion = siblingInfo.block_label ||
          (siblingInfo.block && siblingInfo.block.label) || el.name || "";
        if (siblingSha !== sourceSha || !xpsRegionMatch({ region: "C 1s" }, siblingRegion)) {
          return false;
        }
        var fit = el.chart.fit || {};
        var fitCorrection = (fit.spec && fit.spec.charge_correction) ||
          (fit.result && fit.result.charge_correction);
        if (!fitCorrection || !isFinite(Number(fitCorrection.shift))) return false;
        siblingCorrection = fitCorrection;
        return true;
      });
    }
    var currentWasManual = /manual|手动/i.test(String(
      currentCorrection && currentCorrection.reference_component || ""));
    var reusedCorrection = !isC1s ? (siblingCorrection ||
      (currentCorrection && !currentWasManual &&
        isFinite(Number(currentCorrection.shift)) ? currentCorrection : null)) : null;
    var correctionAlreadyApplied = !!currentCorrection;
    if (!isC1s) {
      var inheritedOption = node("option", {
        value: "c1s", text: "沿用同源 C 1s 拟合的 Δ"
      });
      inheritedOption.disabled = !reusedCorrection;
      chargeSource.appendChild(inheritedOption);
      var manualOption = node("option", {
        value: "manual", text: "手动输入 Δ (eV)"
      });
      manualOption.disabled = correctionAlreadyApplied;
      chargeSource.appendChild(manualOption);
      chargeSource.appendChild(node("option", {
        value: "none", text: "不校正"
      }));
      chargeSource.value = reusedCorrection ? "c1s" : "none";
    }
    var activeTemplateWindow = null;
    var manualWindow = false;
    var windowLabel = technique === "xps" ? "能量窗口 (eV)" : "拉曼位移窗口 (cm⁻¹)";
    var windowNotice = node("div", { className: "peak-fit-window-notice",
      "data-testid": "peak-fit-window-notice" });
    var overlapNotice = node("div", {
      className: "peak-fit-window-notice", "data-testid": "peak-fit-overlap-notice"
    });
    function updateOverlapWarnings() {
      overlapNotice.textContent = "";
      if (technique !== "xps") return;
      var lineTable = lineElements;
      var ownSymbols = [], regionPattern = /([A-Z][a-z]?)\s*\d[spdf]/ig;
      var regionMatch;
      while ((regionMatch = regionPattern.exec(String(region)))) {
        var own = Object.keys(lineTable).find(function (symbol) {
          return symbol.toLowerCase() === regionMatch[1].toLowerCase();
        });
        if (own && ownSymbols.indexOf(own) < 0) ownSymbols.push(own);
      }
      var lo = Math.min(Number(windowInputs[0].value), Number(windowInputs[1].value)) - 3;
      var hi = Math.max(Number(windowInputs[0].value), Number(windowInputs[1].value)) + 3;
      var warnings = [];
      confirmedElements.forEach(function (symbol) {
        if (ownSymbols.indexOf(symbol) >= 0 || !lineTable[symbol]) return;
        lineTable[symbol].lines.forEach(function (line) {
          if (line.be_eV >= lo && line.be_eV <= hi) {
            warnings.push(symbol + " " + line.line + "（元素态参考 " +
              Number(line.be_eV).toFixed(1) +
              " eV，化合物中会有几 eV 化学位移）可能落在当前窗口内");
          }
        });
      });
      overlapNotice.textContent = warnings.join("；");
    }

    controls.appendChild(node("h3", { text: "拟合设置" }));
    var windowSection = node("details", { className: "peak-fit-section" });
    windowSection.open = true;
    windowSection.append(node("summary", { text: "窗口与背景" }),
      field(windowLabel, node("span", {}, windowInputs)),
      windowNotice, overlapNotice,
      field("背景", bg), field("端点平均点数", nPoints));
    controls.appendChild(windowSection);
    if (technique === "xps") {
      var chargeSection = node("details", { className: "peak-fit-section" });
      chargeSection.open = true;
      chargeSection.appendChild(node("summary", { text: "荷电校正" }));
      var referenceCharts = doc.elements.filter(function (el) {
        return el && el.chart && sourceHash(el) && sourceHash(el) === sourceHash(chartEl);
      });
      if (!referenceCharts.length) referenceCharts = [chartEl];
      var referencePicker = chargeReferencePicker(referenceCharts, "peak-fit",
        currentCorrection && { type: currentCorrection.reference_type || "c1s",
          region: currentCorrection.reference_region, target: currentCorrection.target_eV });
      var applyReference = node("button", { type: "button", className: "ui-btn", text: "应用所选基准",
        "data-testid": "peak-fit-apply-reference" });
      applyReference.addEventListener("click", function () {
        try {
          preparedCorrection = resolveChargeReference(referenceCharts, referencePicker.read());
          applyTemplate();
          status.textContent = preparedCorrection.reference_component + "；Δ=" + preparedCorrection.shift.toFixed(4) + " eV";
          recordModel(false);
        } catch (err) { status.textContent = err.message; }
      });
      chargeSection.append(referencePicker.element, applyReference);
      if (isC1s) {
        chargeSection.appendChild(field("启用", chargeOn));
        chargeSection.appendChild(field("参考组分", chargeSelect));
        chargeSection.appendChild(field("测得位置 eV",
          node("span", {}, [chargeMeasured, chargeAuto])));
        chargeSection.appendChild(field("目标 eV", chargeTarget));
      } else {
        chargeSection.appendChild(field("Δ 来源", chargeSource));
        chargeSection.appendChild(manualDeltaField);
      }
      var chargeLine = node("div", { className: "peak-fit-charge-line" });
      if (isC1s) chargeLine.appendChild(chargePick);
      chargeLine.appendChild(chargeDelta);
      chargeSection.appendChild(chargeLine);
      chargeSection.appendChild(chargeNote);
      if (!isC1s) chargeSection.appendChild(chargeWarning);
      chargeSection.appendChild(field("同时应用到同一文件的其他区域", chargeSiblings));
      controls.appendChild(chargeSection);
    }
    var templateSection = node("details", { className: "peak-fit-section" });
    templateSection.open = true;
    templateSection.appendChild(node("summary", { text: "模板与 AI 建议" }));
    var aiButton = node("button", { type: "button", className: "ui-btn", text: "AI 建议",
      "data-testid": "peak-fit-ai" });
    var aiCancel = node("button", { type: "button", className: "ui-btn", text: "取消",
      "data-testid": "peak-fit-ai-cancel" });
    aiCancel.disabled = true;
    var templateNote = node("div", { className: "peak-fit-template-note",
      "data-testid": "peak-fit-template-note" });
    templateSection.append(field("参考模板", templateSelect));
    if (elementRecommendation) templateSection.append(elementRecommendation);
    templateSection.append(field("材料描述", material),
      node("div", { className: "peak-fit-row" }, [
        aiButton, aiCancel,
        node("button", { type: "button", className: "ui-btn", text: "添加组分",
          "data-testid": "peak-fit-add" })
      ]), templateNote);
    controls.appendChild(templateSection);
    var componentSection = node("details", {
      className: "peak-fit-section peak-fit-component-section",
      "data-testid": "peak-fit-components"
    });
    componentSection.open = true;
    componentSection.appendChild(node("summary", { text: "组分表" }));
    componentSection.appendChild(rulesPanel);
    componentSection.appendChild(peakList);
    componentSection.appendChild(calibrationControls);
    var resultSection = node("details", { className: "peak-fit-section" });
    resultSection.open = true;
    resultSection.appendChild(node("summary", { text: "结果" }));
    resultSection.appendChild(node("div", { className: "peak-fit-actions" },
      [autoFit, batchButton, mcButton, removeLowSnrButton]));
    resultSection.appendChild(field("显示残差小图", showResidual));
    resultSection.appendChild(stats);
    resultSection.appendChild(status);
    right.appendChild(controls);
    right.appendChild(resultSection);
    body.appendChild(preview);
    body.appendChild(right);
    body.appendChild(componentSection);
    var history = [], historyIndex = -1, historyReady = false, restoring = false;
    var selectedComponent = 0, lastKeyTime = 0, schemes = {};
    var undoModel = node("button", { type: "button", className: "ui-btn", text: "撤销", "data-testid": "peak-fit-undo" });
    var redoModel = node("button", { type: "button", className: "ui-btn", text: "重做", "data-testid": "peak-fit-redo" });
    var comparePanel = node("div", { "data-testid": "peak-fit-model-comparison" });
    function modelSnapshot() {
      return JSON.parse(JSON.stringify({ components: components, ruleCards: ruleCards,
        constraintRules: constraintRules, elementRuleOverrides: elementRuleOverrides, result: result,
        window: windowInputs.map(function (input) { return input.value; }), background: bg.value,
        endpoint_points: nPoints.value, template: templateSelect.value, activeDelta: activeDelta,
        manualWindow: manualWindow, activeTemplateWindow: activeTemplateWindow, manualChargeMeasured: manualChargeMeasured,
        charge: { on: chargeOn.checked, measured: chargeMeasured.value, target: chargeTarget.value,
          source: chargeSource.value, manual: manualDelta.value, reference: chargeSelect.value,
          siblings: chargeSiblings.checked, prepared: preparedCorrection }, uncertainty: uncertaintySpec }));
    }
    function historyButtons() {
      undoModel.disabled = historyIndex <= 0;
      redoModel.disabled = historyIndex >= history.length - 1;
    }
    function recordModel(merge) {
      if (!historyReady || restoring) return;
      var snapshot = modelSnapshot();
      if (historyIndex >= 0 && JSON.stringify(history[historyIndex]) === JSON.stringify(snapshot)) return;
      history = history.slice(0, historyIndex + 1);
      if (merge && historyIndex > 0) history[historyIndex] = snapshot;
      else { history.push(snapshot); if (history.length > 50) history.shift(); }
      historyIndex = history.length - 1;
      historyButtons();
    }
    function restoreModel(saved) {
      restoring = true;
      var state = JSON.parse(JSON.stringify(saved));
      components = state.components; ruleCards = state.ruleCards; constraintRules = state.constraintRules;
      elementRuleOverrides = state.elementRuleOverrides; result = state.result;
      bg.value = state.background; nPoints.value = state.endpoint_points; templateSelect.value = state.template;
      activeDelta = state.activeDelta; manualWindow = state.manualWindow; activeTemplateWindow = state.activeTemplateWindow;
      manualChargeMeasured = state.manualChargeMeasured;
      preparedCorrection = state.charge.prepared || null;
      uncertaintySpec = state.uncertainty;
      windowInputs.forEach(function (input, i) { input.value = state.window[i]; });
      chargeOn.checked = state.charge.on; chargeMeasured.value = state.charge.measured;
      chargeTarget.value = state.charge.target; chargeSource.value = state.charge.source;
      manualDelta.value = state.charge.manual; chargeSiblings.checked = state.charge.siblings;
      chargeSelect.replaceChildren();
      components.forEach(function (c) { chargeSelect.appendChild(node("option", { value: c.id, text: c.label })); });
      chargeSelect.value = state.charge.reference;
      draw(); updateChargeLabel();
      if (result) renderFitStats(result); else stats.replaceChildren();
      batchButton.disabled = !result;
      removeLowSnrButton.hidden = !lowSnrComponents(result).length;
      removeLowSnrButton.disabled = removeLowSnrButton.hidden;
      restoring = false; historyButtons();
    }
    function travelModel(direction) {
      var next = historyIndex + direction;
      if (next < 0 || next >= history.length) return;
      historyIndex = next; restoreModel(history[next]); lastKeyTime = 0;
    }
    undoModel.addEventListener("click", function () { travelModel(-1); });
    redoModel.addEventListener("click", function () { travelModel(1); });
    controls.prepend(node("div", { className: "peak-fit-actions" }, [undoModel, redoModel]));
    ["input", "change", "click", "pointerup"].forEach(function (eventName) {
      body.addEventListener(eventName, function () {
        // An input may still have focus when an asynchronous C 1s comparison
        // finishes. Its text is not necessarily in the model history yet.
        if (eventName === "input" || eventName === "change") preserveManualModel = true;
        lastKeyTime = 0;
        queueMicrotask(function () { recordModel(false); });
      });
    });
    function moveParameter(index, parameter, value) {
      var c = components[index], ids = components.map(function (item) { return item.id; });
      var parsed = parseConstraintExpression((c.expressions || {})[parameter], parameter, ids, c.id);
      if (c[parameter + "_fixed"] || parsed.kind === "fixed" || parsed.kind === "relation") {
        status.textContent = "该参数已锁定或受关系约束，请调整参考峰"; return false;
      }
      var old = components.map(function (item) { return item[parameter]; });
      var bounds = c[parameter + "_bounds"] || (parameter === "center" ?
        [Number(windowInputs[0].value), Number(windowInputs[1].value)] : [0.05, Infinity]);
      c[parameter] = Math.max(bounds[0], Math.min(bounds[1], value));
      syncDependentValues(index, parameter);
      var invalid = components.some(function (item, i) {
        var limits = item[parameter + "_bounds"];
        return item[parameter + "_fixed"] && item[parameter] !== old[i] ||
          limits && (item[parameter] < limits[0] - 1e-9 || item[parameter] > limits[1] + 1e-9);
      });
      if (invalid) {
        components.forEach(function (item, i) { item[parameter] = old[i]; });
        status.textContent = "移动会使从峰超出 bounds 或改变锁定参数"; return false;
      }
      result = null; return true;
    }
    body.addEventListener("keydown", function (event) {
      if (event.target.matches("input,textarea,select,[contenteditable=true]")) return;
      event.stopPropagation();
      if (event.ctrlKey && /^(z|y)$/i.test(event.key)) {
        event.preventDefault(); event.stopPropagation(); travelModel(event.key.toLowerCase() === "z" ? -1 : 1); return;
      }
      if (!/^Arrow(Left|Right|Up|Down)$/.test(event.key) || !components[selectedComponent]) return;
      event.preventDefault(); event.stopPropagation();
      var parameter = /Left|Right/.test(event.key) ? "center" : "fwhm";
      var step = (event.shiftKey ? 0.2 : 0.05) * (/Left|Down/.test(event.key) ? -1 : 1);
      if (!moveParameter(selectedComponent, parameter, components[selectedComponent][parameter] + step)) return;
      var now = Date.now(), merge = now - lastKeyTime <= 500;
      draw(); recordModel(merge); lastKeyTime = now;
      body.focus();
    });
    function renderSchemes() {
      comparePanel.replaceChildren();
      var columns = node("div", { style: "display:flex;gap:12px" });
      ["A", "B"].forEach(function (name) {
        var saved = schemes[name];
        if (!saved) return;
        var section = node("div", { style: "flex:1;min-width:0" });
        section.appendChild(node("strong", { text: "方案 " + name }));
        if (saved.result) {
          var r = saved.result, lo = Math.min.apply(null, r.x), hi = Math.max.apply(null, r.x);
          var ys = r.data.concat(r.envelope), ymin = Math.min.apply(null, ys), ymax = Math.max.apply(null, ys);
          var svg = node("svg", { viewBox: "0 0 300 140", width: "100%", role: "img", "aria-label": "方案 " + name });
          [r.data, r.envelope].forEach(function (curve, i) {
            svg.appendChild(node("path", { d: svgPath(r.x.map(function (x, j) { return [x, curve[j]]; }),
              function (x) { return 8 + 284 * (x - lo) / (hi - lo); },
              function (y) { return 132 - 124 * (y - ymin) / Math.max(1e-12, ymax - ymin); }),
              fill: "none", stroke: i ? "#d46a28" : "#2878b5" }));
          });
          section.appendChild(svg);
        }
        var adopt = node("button", { type: "button", className: "ui-btn", text: "采用此方案 " + name });
        adopt.addEventListener("click", function () { restoreModel(saved); recordModel(false); });
        section.appendChild(adopt); columns.appendChild(section);
      });
      comparePanel.appendChild(columns);
      var table = node("table", { className: "peak-fit-results" });
      var head = node("tr");
      ["指标", "方案 A", "方案 B"].forEach(function (label) { head.appendChild(node("th", { text: label })); });
      table.appendChild(head);
      var metrics = [["R²", "r_squared"], ["reduced χ²", "reduced_chi2"], ["BIC", "bic"], ["AIC", "aic"], ["自由参数数", "n_free"]];
      var labels = [];
      Object.values(schemes).forEach(function (s) { ((s.result || {}).components || []).forEach(function (c) {
        if (labels.indexOf(c.label) < 0) labels.push(c.label);
      }); });
      metrics.concat(labels.map(function (label) { return [label + " 面积 %", label, true]; })).forEach(function (metric) {
        var row = node("tr", {}, [node("th", { text: metric[0] })]);
        ["A", "B"].forEach(function (name) {
          var r = schemes[name] && schemes[name].result, text = "—";
          if (r && metric[2]) {
            var c = r.components.find(function (item) { return item.label === metric[1]; });
            if (c) text = c.area_percent.toFixed(3) + (c.area_pct_sd == null ? "" : " ± " + c.area_pct_sd.toFixed(3));
          } else if (r && r[metric[1]] != null) text = Number(r[metric[1]]).toPrecision(6);
          row.appendChild(node("td", { text: text }));
        });
        table.appendChild(row);
      });
      comparePanel.appendChild(table);
      if (schemes.A && schemes.B && schemes.A.result && schemes.B.result) {
        var delta = Math.abs(schemes.A.result.bic - schemes.B.result.bic);
        comparePanel.appendChild(node("div", { text: "ΔBIC=" + delta.toFixed(3) + "：" +
          (delta < BIC_EVIDENCE_LIMITS[0] ? "无差别" : delta <= BIC_EVIDENCE_LIMITS[1] ? "弱" :
            delta <= BIC_EVIDENCE_LIMITS[2] ? "较强" : "强") +
          "（经验分级；较小 BIC 较优，仅适用于同一数据与窗口）" }));
      }
    }
    ["A", "B"].forEach(function (name) {
      var button = node("button", { type: "button", className: "ui-btn", text: "存为方案 " + name });
      button.addEventListener("click", function () { schemes[name] = modelSnapshot(); renderSchemes(); });
      resultSection.appendChild(button);
    });
    resultSection.appendChild(comparePanel);

    function setTemplateWindow(window) {
      var dataLo = rawWindowMin + activeDelta, dataHi = rawWindowMax + activeDelta;
      var lo = dataLo, hi = dataHi;
      if (Array.isArray(window) && window.length >= 2) {
        var templateLo = Math.min(Number(window[0]), Number(window[1]));
        var templateHi = Math.max(Number(window[0]), Number(window[1]));
        lo = Math.max(templateLo, dataLo);
        hi = Math.min(templateHi, dataHi);
        var count = table.x.filter(function (x) {
          var shifted = x + activeDelta;
          return shifted >= lo && shifted <= hi;
        }).length;
        if (hi < lo || count < 10) {
          lo = dataLo; hi = dataHi;
          windowNotice.textContent =
            "模板窗口与数据范围不重叠，已改用数据全范围；请检查荷电校正";
        } else windowNotice.textContent = "";
      } else windowNotice.textContent = "";
      windowInputs[0].value = lo.toFixed(2);
      windowInputs[1].value = hi.toFixed(2);
      updateOverlapWarnings();
    }
    function requestedChargeDelta() {
      if (preparedCorrection) return Number(preparedCorrection.shift) - Number(currentCorrection && currentCorrection.shift || 0);
      if (isC1s) return chargeOn.checked
        ? Number(chargeTarget.value) - Number(chargeMeasured.value) : 0;
      if (chargeSource.value === "c1s") {
        return reusedCorrection ? Number(reusedCorrection.shift) : 0;
      }
      return chargeSource.value === "manual" ? Number(manualDelta.value) : 0;
    }
    var EVIDENCE_LABELS = {
      compilation: "汇编（Thermo/Biesinger/NIST 类）",
      paper: "同行评议论文",
      extract: "检索摘录，待核对",
      single_paper: "单篇报道"
    };
    function sourceCitation(key) {
      return (refs && refs.sources && refs.sources[key]) || key;
    }
    function templateEvidenceSummary(template) {
      var comps = template.components || [];
      var summary = { total: comps.length, withEvidence: 0, withSources: 0, pending: 0, single: 0, counts: {} };
      comps.forEach(function (component) {
        var evidence = component.evidence ? String(component.evidence) : "";
        if (evidence) {
          summary.withEvidence += 1;
          summary.counts[evidence] = (summary.counts[evidence] || 0) + 1;
          if (evidence === "extract") summary.pending += 1;
          if (evidence === "single_paper") summary.single += 1;
        }
        if (Array.isArray(component.sources) && component.sources.length) summary.withSources += 1;
      });
      return summary;
    }
    function renderTemplateInfo(template) {
      templateNote.replaceChildren();
      if (!template) return;
      if (template.user_model) {
        templateNote.appendChild(node("div", { className: "peak-fit-template-notes",
          text: "用户保存的模板；其来源与证据以用户自己的记录为准。" }));
        return;
      }
      templateNote.appendChild(node("div", { className: "peak-fit-template-provenance-head",
        text: "模板来源与核对依据（推荐不是强制；请先核对来源后再选择）" }));
      if (template.elements && typeof template.elements === "object") {
        var tableEl = node("table", { className: "peak-fit-guidance-table",
          "data-testid": "peak-fit-guidance-table" });
        var bodyEl = node("tbody");
        function displayValue(value) {
          return Array.isArray(value) ? value.join("–") :
            (value && typeof value === "object" ? JSON.stringify(value) : String(value));
        }
        Object.keys(template.elements).forEach(function (group) {
          var entries = template.elements[group];
          if (entries && typeof entries === "object" && !Array.isArray(entries)) {
            Object.keys(entries).forEach(function (key) {
              bodyEl.appendChild(node("tr", {}, [
                node("th", { text: group + " · " + key }),
                node("td", { text: displayValue(entries[key]) })
              ]));
            });
          } else {
            bodyEl.appendChild(node("tr", {}, [
              node("th", { text: group }),
              node("td", { text: displayValue(entries) })
            ]));
          }
        });
        tableEl.appendChild(bodyEl);
        templateNote.appendChild(tableEl);
      }
      if (template.notes) {
        templateNote.appendChild(node("div", { className: "peak-fit-template-notes",
          text: template.notes }));
      }
      if (template.guidance_only === true) {
        templateNote.appendChild(node("div", { className: "peak-fit-template-caveat",
          text: "此模板为仅指导（guidance_only）：只展示参考信息，不会自动生成组分。" }));
      }
      var sourceKeys = Array.isArray(template.sources) ? template.sources.slice() : [];
      if (sourceKeys.length) {
        var sourceBox = node("div", { className: "peak-fit-template-sources" });
        sourceBox.appendChild(node("div", { className: "peak-fit-template-subhead",
          text: "模板级来源（" + sourceKeys.length + " 条）" }));
        var sourceList = node("ul");
        sourceKeys.forEach(function (key) {
          sourceList.appendChild(node("li", { text: sourceCitation(key) }));
        });
        sourceBox.appendChild(sourceList);
        templateNote.appendChild(sourceBox);
      } else {
        templateNote.appendChild(node("div", { className: "peak-fit-template-caveat",
          text: "该模板未提供模板级来源；请结合原始文献或样品信息核对。" }));
      }
      var summary = templateEvidenceSummary(template);
      if (summary.total) {
        var summaryText = "逐组分证据：" + summary.withEvidence + "/" + summary.total + " 个组分带 evidence 标签";
        if (summary.withSources) summaryText += "，" + summary.withSources + " 个组分带逐项来源";
        if (summary.pending) summaryText += "；其中 " + summary.pending + " 个为检索摘录、待核对";
        if (summary.single) summaryText += "；" + summary.single + " 个为单篇报道、分歧可能较大";
        templateNote.appendChild(node("div", { className: "peak-fit-template-caveat", text: summaryText + "。" }));
        if (summary.withEvidence || summary.withSources) {
          var evidenceBox = node("details", { className: "peak-fit-component-evidence",
            "data-testid": "peak-fit-component-evidence" });
          evidenceBox.appendChild(node("summary", { text: "展开逐组分证据与来源" }));
          (template.components || []).forEach(function (component) {
            var label = component.label || component.label_en || "";
            var evidence = component.evidence
              ? (EVIDENCE_LABELS[component.evidence] || String(component.evidence)) : "未标注证据";
            var citations = (Array.isArray(component.sources) ? component.sources : []).map(sourceCitation);
            var line = node("div", { className: "peak-fit-component-evidence-row" });
            line.appendChild(node("strong", { text: label }));
            line.appendChild(node("span", { className: "peak-fit-evidence-badge", text: " · " + evidence }));
            if (citations.length) {
              line.appendChild(node("span", { text: " · 来源：" + citations.join("；") }));
            }
            if (component.notes) {
              line.appendChild(node("span", { className: "peak-fit-component-evidence-note", text: " · " + component.notes }));
            }
            evidenceBox.appendChild(line);
          });
          templateNote.appendChild(evidenceBox);
        }
      } else {
        templateNote.appendChild(node("div", { className: "peak-fit-template-caveat",
          text: "模板未提供组分数据。" }));
      }
      templateNote.appendChild(node("div", { className: "peak-fit-template-caveat",
        text: "说明：峰位为文献/汇编范围；未单独注明的半峰宽多为单色 Al Kα、常用通能下的经验初值范围，不是出处原值。拟合统计量不能代替样品与归属判断。" }));
      if (refs && refs.notes) {
        var libraryNotes = node("details", { className: "peak-fit-reference-library-notes" });
        libraryNotes.appendChild(node("summary", { text: "查看参考峰库总体说明（v" + (refs.version || "?") + "）" }));
        libraryNotes.appendChild(node("div", { className: "peak-fit-template-notes", text: refs.notes }));
        templateNote.appendChild(libraryNotes);
        if (String(refs.notes).indexOf("docs/references/xps") >= 0) {
          templateNote.appendChild(node("div", { className: "peak-fit-template-caveat",
            text: "注意：当前安装包未包含 docs/references/xps/ 原始检索摘录；此处只展示内置来源条目，待核对项已标注。" }));
        }
      }
    }
    function findComponent(value) {
      return components.find(function (item) {
        return item.id === value || item.label === value;
      });
    }
    function findRuleComponent(value) {
      var match = findComponent(value);
      if (match || !/^[A-Z]$/i.test(String(value || ""))) return match;
      return components[value.toUpperCase().charCodeAt(0) - 65];
    }
    function proposalConstraints(proposal) {
      var constraints = Array.isArray(proposal.constraints) ? proposal.constraints.slice() : [];
      (proposal.components || []).forEach(function (component, index) {
        (Array.isArray(component.constraints) ? component.constraints : []).forEach(function (rule) {
          constraints.push(Object.assign({ component: component.id || "peak-" + (index + 1) }, rule));
        });
      });
      return constraints;
    }
    function expressionFor(reference, parameter, value, tolerance) {
      var index = components.indexOf(reference), letter = componentLetter(index);
      var expr = parameter === "center"
        ? letter + (Number(value) < 0 ? "-" : "+") + Math.abs(Number(value))
        : letter + "*" + Number(value);
      return tolerance ? expr + "#" + Number(tolerance) : expr;
    }
    function addRuleCard(target, reference, parameter, value, tolerance, origin, sources, note, active) {
      if (!target || !reference || !["center", "fwhm", "area"].includes(parameter)) return;
      var card = ruleCards.find(function (item) {
        return item.targetId === target.id && item.origin === origin &&
          JSON.stringify(item.sources) === JSON.stringify(sources || []);
      });
      if (!card) {
        card = { targetId: target.id, origin: origin, sources: (sources || []).slice(),
          note: note || "", expressions: {}, active: active === true };
        ruleCards.push(card);
      }
      card.expressions[parameter] = expressionFor(reference, parameter, value, tolerance);
      if (card.active) target.expressions[parameter] = card.expressions[parameter];
    }
    function initializeRuleCards(template, constraints, origin) {
      ruleCards = [];
      components.forEach(function (item) {
        item.expressions = { center: "", fwhm: "", area: "" };
        item.center_fixed = !!item.center_bounds && item.center_bounds[0] === item.center_bounds[1];
        if (item.center_fixed) item.expressions.center = "fix";
        item.fwhm_fixed = false;
      });
      (template && template.relations || []).forEach(function (relation) {
        var target = findRuleComponent(relation.target), reference = findRuleComponent(relation.ref);
        if (!target || !reference) return;
        addRuleCard(target, reference, relation.parameter, relation.value,
          relation.tolerance || 0, relation.origin === "literature" ? "文献值" : "经验值", relation.sources, relation.note,
          relation.default_on === true);
      });
      (constraints || []).forEach(function (rule) {
        var target = findRuleComponent(rule.component), reference = findRuleComponent(rule.reference);
        if (!target || !reference) return;
        var ruleOrigin = origin || "AI 建议";
        if (ruleOrigin === "模板" && rule.type === "doublet") {
          ruleOrigin = "元素规则";
        }
        if (ruleOrigin === "模板") ruleOrigin = "经验值";
        if (rule.type === "doublet") {
          addRuleCard(target, reference, "center", Number(rule.splitting_eV),
            Number(rule.tolerance_eV || 0), ruleOrigin, target.source_ids, target.reason, true);
          addRuleCard(target, reference, "area", Number(rule.area_ratio || 1),
            0, ruleOrigin, target.source_ids, target.reason, true);
          if (rule.shared_fwhm !== false) {
            addRuleCard(target, reference, "fwhm", 1, 0, ruleOrigin,
              target.source_ids, target.reason, true);
          }
        } else if (rule.type === "center_offset") {
          addRuleCard(target, reference, "center", Number(rule.offset_eV),
            0, ruleOrigin, target.source_ids, target.reason, true);
        } else if (rule.type === "tie") {
          addRuleCard(target, reference, rule.parameter,
            Number(rule.ratio == null ? 1 : rule.ratio), 0,
            ruleOrigin, target.source_ids, target.reason, true);
        } else if (rule.type === "relation") {
          addRuleCard(target, reference, rule.parameter, Number(rule.value),
            Number(rule.tolerance || 0), ruleOrigin, target.source_ids, target.reason, true);
        }
      });
      renderRuleCards();
    }
    function addElementDecisionCards(proposal, template) {
      (proposal.element_decisions || []).forEach(function (decision) {
        var target = components.find(function (item) {
          return item.label === decision.label || item.label.indexOf(decision.label + " ") === 0;
        });
        var templateComponent = (template.components || []).find(function (item) {
          return item.label === decision.label;
        }) || {};
        var condition = templateComponent.include_when || {};
        var text = decision.included
          ? decision.label + "：因确认含 " + decision.matched_elements.join("/") + " 加入"
          : decision.label + "：未确认 " +
            (condition.elements_any || []).join("/") +
            "，自动分峰不加入";
        if (decision.included && decision.replaces.length) {
          text += "；" + decision.replaces.join("、") + " 与其位置重叠，已合并";
        }
        ruleCards.push({
          targetId: target && target.id || null, origin: "元素规则",
          sources: decision.sources || [], note: decision.note || "",
          expressions: {}, active: decision.included,
          decision: { label: decision.label, eligible: decision.eligible,
            included: decision.included, matched_elements: decision.matched_elements,
            replaces: decision.replaces, text: text }
        });
      });
      renderRuleCards();
    }
    function ruleText(card) {
      var target = findComponent(card.targetId);
      if (!target) return "";
      var index = components.indexOf(target);
      var parts = [];
      ["center", "fwhm", "area"].forEach(function (parameter) {
        if (!card.expressions[parameter]) return;
        var expression = target.expressions[parameter] ||
          (card.active ? "" : card.expressions[parameter]);
        if (!expression) return;
        var parsed;
        try {
          parsed = global.PeakFitting.parseConstraintExpression(expression,
            parameter, components.map(function (item) { return item.id; }), target.id);
        } catch (_) {
          parts.push((parameter === "center" ? "峰位" : parameter === "fwhm" ? "半峰宽" : "面积") +
            " = " + expression);
          return;
        }
        if (parsed.kind !== "relation") {
          parts.push((parameter === "center" ? "峰位" : parameter === "fwhm" ? "半峰宽" : "面积") +
            " = " + (parsed.kind === "fixed" ? "固定" : expression));
          return;
        }
        var relation = parsed.relation, refIndex = components.findIndex(function (item) {
          return item.id === relation.reference;
        }), refLetter = componentLetter(refIndex);
        var label = parameter === "center" ? "峰位" : parameter === "fwhm" ? "半峰宽" : "面积";
        if (parameter === "center") {
          parts.push(label + " = " + refLetter + (relation.value < 0 ? " − " : " + ") +
            Math.abs(relation.value).toFixed(2) + " eV" +
            (relation.tolerance ? " ± " + relation.tolerance.toFixed(2) + " eV" : ""));
        } else {
          parts.push(label + " = " + refLetter +
            (relation.value === 1 ? "" : " × " + relation.value.toFixed(2)) +
            (relation.tolerance ? " ± " + relation.tolerance.toFixed(2) : ""));
        }
      });
      var label = String(target.label).replace(/K\s*2p.*?(3\/2|1\/2)/i,
        function (_, subshell) { return "K 2p" + (subshell === "3/2" ? "₃/₂" : "₁/₂"); });
      return label + "（" + componentLetter(index) + "）：" + parts.join("，");
    }
    function renderRuleCards() {
      if (!rulesPanel) return;
      rulesPanel.replaceChildren();
      ruleCards.forEach(function (card) {
        var target = findComponent(card.targetId);
        if (!target && !card.decision) return;
        var toggle = node("input", { type: "checkbox" });
        toggle.checked = card.active;
        toggle.disabled = !!(card.decision && !card.decision.eligible);
        toggle.addEventListener("change", function () {
          if (card.decision) {
            elementRuleOverrides[card.decision.label] = toggle.checked;
            applyTemplate();
            return;
          }
          card.active = toggle.checked;
          Object.keys(card.expressions).forEach(function (parameter) {
            target.expressions[parameter] = card.active ? card.expressions[parameter] : "";
          });
          draw();
        });
        var sources = node("span", { className: "peak-fit-citations" });
        (card.sources.length ? card.sources : card.origin === "AI 建议" ? ["model_inference"] : []).forEach(function (id) {
          var source = refs.sources[id];
          var reference = typeof source === "string" ? source :
            (source && (source.title || source.reference || source.url) || "");
          sources.appendChild(node("span", { className: "peak-fit-citation", title: reference || id,
            text: id }));
        });
        var cardAttributes = { className: "peak-fit-rule-card" };
        if (card.decision) {
          cardAttributes["data-testid"] = "peak-fit-element-rule";
          cardAttributes["data-element"] = card.decision.label;
        }
        rulesPanel.appendChild(node("div", cardAttributes, [
          toggle, node("span", { className: "peak-fit-rule-origin",
            text: ["模板", "手动"].includes(card.origin) ? "经验值" : card.origin }),
          node("span", { text: card.decision ? card.decision.text : ruleText(card) }),
          card.note ? node("span", { className: "peak-fit-rule-note", title: card.note,
            text: card.origin === "经验值" ? card.note : "ⓘ" }) : node("span"),
          node("span", { className: "peak-fit-rule-ranges", text: ruleRanges(card) }),
          sources
        ]));
      });
    }
    function ruleRanges(card) {
      if (!card.expressions.center) return "";
      var target = findComponent(card.targetId), parsed;
      try {
        parsed = global.PeakFitting.parseConstraintExpression(card.expressions.center,
          "center", components.map(function (item) { return item.id; }), card.targetId);
      } catch (_) { return ""; }
      if (parsed.kind !== "relation") return "";
      var reference = findComponent(parsed.relation.reference);
      var template = templates.find(function (item) { return item.id === templateSelect.value; });
      return [target, reference].filter(Boolean).map(function (component) {
        var original = (template && template.components || []).find(function (item) {
          return item.label === component.label;
        });
        var bounds = original && original.center_eV || component.center_bounds;
        var sources = original && original.sources || component.source_ids || template && template.sources || [];
        var names = sources.map(function (id) {
          return ({moulder1992: "Moulder", nist_srd20: "NIST", xpsfitting: "Biesinger",
            thermo_xps: "Thermo"})[id] || id;
        });
        return bounds ? component.label + " " + bounds.join("–") + " eV" +
          (names.length ? "（" + names.join("/") + "）" : "") : "";
      }).filter(Boolean).join("；");
    }
    function syncDependentValues(sourceIndex, parameter) {
      for (var pass = 0; pass < components.length; pass++) {
        components.forEach(function (target, targetIndex) {
          ["center", "fwhm"].forEach(function (fieldName) {
            if (fieldName !== parameter) return;
            var expression = target.expressions && target.expressions[fieldName];
            if (!expression) return;
            var parsed;
            try {
              parsed = global.PeakFitting.parseConstraintExpression(expression, fieldName,
                components.map(function (item) { return item.id; }), target.id);
            } catch (_) { return; }
            if (parsed.kind !== "relation") return;
            var referenceIndex = components.findIndex(function (item) {
              return item.id === parsed.relation.reference;
            });
            if (referenceIndex < 0 || referenceIndex === targetIndex) return;
            var reference = components[referenceIndex];
            target[fieldName] = fieldName === "center"
              ? reference.center + parsed.relation.value
              : reference.fwhm * parsed.relation.value;
            var bounds = target[fieldName + "_bounds"];
            if (bounds) target[fieldName] = Math.max(bounds[0], Math.min(bounds[1], target[fieldName]));
          });
        });
      }
    }
    function syncExpressionValidity() {
      expressionErrors = [];
      var ids = components.map(function (item) { return item.id; });
      components.forEach(function (component, index) {
        [["center", "position"], ["fwhm", "width-rule"], ["area", "area-rule"], ["alpha", "alpha"], ["beta", "beta"], ["gauss_fwhm", "gauss_fwhm"]]
          .forEach(function (pair) {
            var input = body.querySelector('[data-testid="peak-fit-' + pair[1] + '-' + index + '"]');
            if (!input) return;
            input.classList.remove("peak-fit-constraint-invalid");
            input.removeAttribute("title");
            var value = component.expressions && component.expressions[pair[0]] || "";
            try {
              var parsed = global.PeakFitting.parseConstraintExpression(value, pair[0], ids, component.id);
              if (parsed.kind === "relation") expressionErrors.push(parsed.relation);
              if (parsed.kind === "bounds") {
                component[pair[0] + "_bounds"] = parsed.bounds;
              }
              if (laDefaults[pair[0]]) component[pair[0] + "_fixed"] = parsed.kind === "fixed";
              if (pair[0] === "center") {
                if (parsed.kind === "fixed") component.center_fixed = true;
                else if (component._expressionCenterFixed) component.center_fixed = false;
                component._expressionCenterFixed = parsed.kind === "fixed";
                var fixedCenterInput = body.querySelector(
                  '[data-testid="peak-fit-fixed-center-' + index + '"]');
                if (fixedCenterInput) fixedCenterInput.checked = component.center_fixed === true;
              }
              if (pair[0] === "fwhm") {
                if (parsed.kind === "fixed") component.fwhm_fixed = true;
                else if (component._expressionWidthFixed) component.fwhm_fixed = false;
                component._expressionWidthFixed = parsed.kind === "fixed";
                var fixedWidthInput = body.querySelector(
                  '[data-testid="peak-fit-fixed-width-' + index + '"]');
                if (fixedWidthInput) fixedWidthInput.checked = component.fwhm_fixed === true;
              }
            } catch (err) {
              input.classList.add("peak-fit-constraint-invalid");
              input.title = err.message;
              expressionErrors.push({ error: err.message });
            }
          });
      });
      var graph = Object.create(null), visitState = Object.create(null);
      expressionErrors.forEach(function (relation) {
        if (relation.type === "relation") graph[relation.component + "|" + relation.parameter] =
          relation.reference + "|" + relation.parameter;
      });
      function visit(key) {
        if (visitState[key] === 1) throw new Error("关系约束存在循环依赖");
        if (visitState[key] === 2 || !graph[key]) return;
        visitState[key] = 1;
        visit(graph[key]);
        visitState[key] = 2;
      }
      try {
        Object.keys(graph).forEach(visit);
      } catch (err) {
        expressionErrors.push({ error: err.message });
        body.querySelectorAll('[data-testid^="peak-fit-position-"],' +
          '[data-testid^="peak-fit-width-rule-"],[data-testid^="peak-fit-area-rule-"]')
          .forEach(function (input) {
            input.classList.add("peak-fit-constraint-invalid");
            input.title = err.message;
          });
      }
      autoFit.disabled = !components.length || expressionErrors.some(function (item) {
        return item.error;
      });
      batchButton.disabled = !result || autoFit.disabled;
      var firstError = expressionErrors.find(function (item) { return item.error; });
      if (firstError) status.textContent = firstError.error;
      var modal = body.closest(".ui-modal");
      if (modal) Array.from(modal.querySelectorAll(".ui-modal-footer button")).forEach(function (button) {
        if (/重新拟合/.test(button.textContent)) button.disabled = autoFit.disabled;
      });
      return expressionErrors;
    }
    function updateChargeNote() {
      if (!isC1s && chargeSource.value === "c1s" && reusedCorrection) {
        chargeNote.textContent = "沿用 C 1s 的荷电校正 Δ=" +
          Number(reusedCorrection.shift).toFixed(2) + " eV" +
          (correctionAlreadyApplied ? "；当前区域已校正，不会重复平移" : "");
      } else if (correctionAlreadyApplied && (isC1s ? chargeOn.checked : true)) {
        chargeNote.textContent = "当前区域已记录荷电校正，不会重复平移";
      } else chargeNote.textContent = "";
    }
    function updateChargeWarning() {
      if (isC1s || correctionAlreadyApplied || activeDelta !== 0 || !components.length) {
        chargeWarning.textContent = "";
        return;
      }
      var main = movingMaxima(table.x, table.y, rawWindowMin, rawWindowMax)[0] ||
        { position: table.x[table.y.indexOf(Math.max.apply(null, table.y))] };
      var mainPeak = main.position + activeDelta;
      var distance = Math.min.apply(null, components.map(function (component) {
        return Math.abs(mainPeak - Number(component.center));
      }));
      chargeWarning.textContent = distance > 2
        ? "该区域可能未做荷电校正：建议先在 C 1s 子图完成校正并勾选“同时应用到同一文件的其他区域”，或在此手动输入 Δ"
        : "";
    }
    function updateChargeLabel() {
      var delta = requestedChargeDelta();
      if (preparedCorrection) delta = Number(preparedCorrection.shift);
      else if (isC1s && correctionAlreadyApplied && currentCorrection) delta = Number(currentCorrection.shift);
      chargeDelta.textContent = "Δ = " + (isFinite(delta) ? delta.toFixed(2) : "—") + " eV";
      manualDeltaField.hidden = isC1s || chargeSource.value !== "manual";
      updateChargeNote();
      updateChargeWarning();
    }
    function updateCorrection(rebase) {
      var next = requestedChargeDelta();
      var inherited = isC1s ? chargeOn.checked : chargeSource.value === "c1s";
      var effective = preparedCorrection ? next : correctionAlreadyApplied && inherited ? 0 : next;
      var shift = isFinite(effective) ? effective - activeDelta : 0;
      if (rebase && shift) {
        windowInputs.forEach(function (input) { input.value = (Number(input.value) + shift).toFixed(2); });
        if (isC1s) {
          components.forEach(function (component) {
            component.center += shift;
            if (component.center_bounds) component.center_bounds = component.center_bounds.map(function (v) {
              return v + shift;
            });
          });
        }
      }
      activeDelta = isFinite(effective) ? effective : 0;
      if (!manualWindow) setTemplateWindow(activeTemplateWindow);
      result = null;
      updateChargeLabel();
      drawPreview();
    }
    function initialHeight(center) {
      var lo = Number(windowInputs[0].value), hi = Number(windowInputs[1].value);
      var points = table.x.map(function (x, i) { return [x + activeDelta, table.y[i]]; })
        .filter(function (p) { return p[0] >= lo && p[0] <= hi; })
        .sort(function (a, b) { return a[0] - b[0]; });
      if (!points.length) return 1;
      var n = Math.max(1, Math.min(Number(nPoints.value) || 5, Math.floor(points.length / 2)));
      var y0 = points.slice(0, n).reduce(function (sum, p) { return sum + p[1]; }, 0) / n;
      var y1 = points.slice(-n).reduce(function (sum, p) { return sum + p[1]; }, 0) / n;
      var baseline = points.map(function (p) {
        return y0 + (p[0] - lo) / Math.max(1e-12, hi - lo) * (y1 - y0);
      });
      if (bg.value === "none") baseline = points.map(function () { return 0; });
      if (bg.value === "shirley" && points.length > 1) {
        for (var iteration = 0; iteration < 50; iteration++) {
          var cumulative = [0];
          for (var i = 1; i < points.length; i++) {
            var a = Math.max(0, points[i - 1][1] - baseline[i - 1]);
            var b = Math.max(0, points[i][1] - baseline[i]);
            cumulative.push(cumulative[i - 1] +
              (a + b) * (points[i][0] - points[i - 1][0]) / 2);
          }
          var total = cumulative[cumulative.length - 1];
          if (!total) break;
          var next = cumulative.map(function (value) { return y0 + (y1 - y0) * value / total; });
          var change = Math.max.apply(null, next.map(function (value, index) {
            return Math.abs(value - baseline[index]);
          }));
          baseline = next;
          if (change < 1e-6 * Math.max(1, Math.abs(y0), Math.abs(y1))) break;
        }
      }
      var nearestIndex = points.reduce(function (best, p, index) {
        return Math.abs(p[0] - center) < Math.abs(points[best][0] - center) ? index : best;
      }, 0);
      return Math.max(0.01, points[nearestIndex][1] - baseline[nearestIndex]);
    }
    function applyTemplate() {
      var template = templates.find(function (item) { return item.id === templateSelect.value; });
      manualWindow = false;
      if (technique === "xps" && templateSelect.value === MANUAL_TEMPLATE) {
        templateNote.replaceChildren();
        activeTemplateWindow = null;
        constraintRules = [];
        components = [];
        ruleCards = [];
        renderRuleCards();
        chargeSelect.replaceChildren();
        chargeSelect.disabled = true;
        if (isC1s) {
          chargeOn.checked = false;
          chargeTarget.value = "0";
        }
        activeDelta = correctionAlreadyApplied && !isC1s ? 0 : requestedChargeDelta();
        setTemplateWindow(null);
        result = null;
        status.textContent = "手动添加组分";
        updateChargeLabel();
        draw();
        return;
      }
      if (!template) return;
      var templateWindow = technique === "xps" ? template.window_eV : template.window_cm1;
      if (technique === "xps") {
        if (isC1s && !preparedCorrection) {
          var rawPeak = movingMaxima(table.x, table.y, rawWindowMin, rawWindowMax)[0] ||
            { position: table.x[table.y.indexOf(Math.max.apply(null, table.y))] };
          if (!manualChargeMeasured && rawPeak) chargeMeasured.value = rawPeak.position.toFixed(2);
          var defaultRef = xpsRegionMatch(template, region) && template.components
            ? template.components.find(function (component) {
              return /C\s*[–—-]\s*C|C\s*1s/i.test(String(component.label));
            }) : null;
          chargeOn.checked = !!defaultRef;
          chargeTarget.value = defaultRef ? "284.8" : "0";
          activeDelta = chargeOn.checked && !correctionAlreadyApplied
            ? Number(chargeTarget.value) - Number(chargeMeasured.value) : 0;
        } else {
          activeDelta = preparedCorrection ? requestedChargeDelta() : correctionAlreadyApplied ? 0 : requestedChargeDelta();
        }
        activeTemplateWindow = Array.isArray(templateWindow) ? templateWindow : null;
        setTemplateWindow(activeTemplateWindow);
        renderTemplateInfo(template);
      } else {
        renderTemplateInfo(template);
      }
      if (template.user_model) {
        var saved = template.user_model, model = saved.model;
        components = JSON.parse(JSON.stringify(model.components));
        ruleCards = JSON.parse(JSON.stringify(model.rule_cards || []));
        constraintRules = JSON.parse(JSON.stringify(model.constraint_rules || []));
        elementRuleOverrides = Object.assign({}, model.element_rule_overrides || {});
        bg.value = typeof saved.spec.background === "object" ? saved.spec.background.type : saved.spec.background;
        nPoints.value = saved.spec.endpoint_points || 5;
        chargeSelect.replaceChildren();
        components.forEach(function (c) { chargeSelect.appendChild(node("option", { value: c.id, text: c.label })); });
        chargeSelect.disabled = !components.length;
        var reference = components.find(function (c) { return /C\s*[–—-]\s*C|C\s*1s/i.test(c.label); });
        if (reference) chargeSelect.value = reference.id;
        result = null;
        status.textContent = "用户模板：" + saved.name;
        draw();
        return;
      }
      var guidanceOnly = technique === "xps" && template.guidance_only === true;
      if (guidanceOnly) {
        constraintRules = [];
        components = [];
        chargeSelect.replaceChildren();
        chargeSelect.disabled = true;
        activeTemplateWindow = null;
        setTemplateWindow(null);
        result = null;
        status.textContent = "该模板仅作参考，不会自动添加组分";
        updateChargeLabel();
        draw();
        return;
      }
      var optionalComponents = confirmedElements.indexOf("K") >= 0
        ? (template.components || []).filter(function (item) {
          return item.optional === true && /^K\s+2p/i.test(item.label || "");
        }).map(function (item) { return item.label; }) : [];
      var proposal = global.FigAI.templatePeakProposal(template,
        templateWindow || [Number(windowInputs[0].value), Number(windowInputs[1].value)],
        { includeOptional: optionalComponents, confirmedElements: confirmedElements,
          elementRuleOverrides: elementRuleOverrides });
      constraintRules = proposal.constraints || [];
      components = proposal.components.map(function (item) {
        return Object.assign({}, item, { height: initialHeight(item.center),
          fixed: false });
      });
      initializeRuleCards(template, proposal.constraints, "模板");
      addElementDecisionCards(proposal, template);
      constraintRules = [];
      if (technique === "xps" && components.length) {
        var strongest = Math.max.apply(null, components.map(function (c) { return c.height; }));
        components.forEach(function (component) {
          if (component.height >= strongest * 0.01) return;
          component.center = (component.center_bounds[0] + component.center_bounds[1]) / 2;
          component.fwhm = (component.fwhm_bounds[0] + component.fwhm_bounds[1]) / 2;
          component.height = Math.max(0.01, component.height);
          component.eta = 0.5;
          var fixedExpressions = {};
          if (!component.expressions.center) {
            component.center_fixed = true;
            component.expressions.center = fixedExpressions.center = "fix";
          }
          if (!component.expressions.fwhm) {
            component.fwhm_fixed = true;
            component.expressions.fwhm = fixedExpressions.fwhm = "fix";
          }
          component.height_fixed = true;
          component.eta_fixed = true;
          if (Object.keys(fixedExpressions).length) {
            ruleCards.push({ targetId: component.id, origin: "经验值",
              sources: (component.source_ids || []).slice(), note: "经验值：弱组分按模板中点固定初值以稳定拟合，非文献规则",
              expressions: fixedExpressions, active: true });
          }
        });
      }
      if (isC1s && components.length && !preparedCorrection) {
        chargeSelect.replaceChildren();
        components.forEach(function (component, index) {
          component.id = component.id || "peak-" + (index + 1);
          chargeSelect.appendChild(node("option", { value: component.id,
            text: component.label || ("组分 " + (index + 1)) }));
        });
        chargeSelect.disabled = false;
        chargeMeasured.disabled = false;
        chargeTarget.disabled = false;
        chargeAuto.disabled = false;
        chargePick.disabled = false;
        var reference = components.find(function (component) {
          return /C\s*[–—-]\s*C|C\s*1s/i.test(String(component.label));
        });
        chargeSelect.value = (chargeOn.checked && reference)
          ? reference.id : (components[0] && components[0].id);
        if (chargeOn.checked && reference) chargeTarget.value = "284.8";
        else {
          chargeOn.checked = false;
          var selectedReference = components[0];
          if (selectedReference) chargeTarget.value = Number(selectedReference.center).toFixed(2);
        }
      }
      if (technique === "xps") updateChargeLabel();
      bg.value = proposal.background;
      result = null;
      status.textContent = proposal.label;
      draw();
    }
    function draw() {
      renderCalibrations();
      var tableEl = node("table", { className: "peak-fit-table" });
      var head = node("thead");
      var headRow = node("tr");
      ["颜色", "名称", "中心 eV", "中心范围", "FWHM", "FWHM范围",
        "线形", "η", "固定", "位置约束", "半峰宽约束", "面积约束", "依据", "×"].forEach(function (label) {
        headRow.appendChild(node("th", { text: label }));
      });
      head.appendChild(headRow);
      tableEl.appendChild(head);
      var tbody = node("tbody");
      components.forEach(function (component, index) {
        var row = node("tr", { className: "peak-fit-component-row", "data-component-index": index });
        row.addEventListener("pointerdown", function () { selectedComponent = index; });
        row.addEventListener("focusin", function () { selectedComponent = index; });
        function parameterControl(input, parameter) {
          var lock = node("button", { type: "button", className: "ui-btn",
            text: component[parameter + "_fixed"] ? "🔒" : "🔓",
            "aria-label": parameter + " 锁定", "aria-pressed": String(component[parameter + "_fixed"] === true),
            "data-testid": "peak-fit-lock-" + parameter + "-" + index });
          lock.addEventListener("click", function () {
            selectedComponent = index;
            component[parameter + "_fixed"] = !component[parameter + "_fixed"];
            if (["center", "fwhm", "alpha", "beta", "gauss_fwhm"].indexOf(parameter) >= 0) {
              component.expressions[parameter] = component[parameter + "_fixed"] ? "fix" : "";
            }
            result = null; draw(); body.focus();
          });
          return node("span", {}, [input, lock]);
        }
        var color = ["#2878b5", "#e07b39", "#439b64", "#9b62a8", "#d0a52e", "#43a4a0"]
          [index % 6];
        var label = node("input", { type: "text", value: component.label,
          "aria-label": "组分名称" });
        var center = valueInput(component.center, "any");
        var width = valueInput(component.fwhm, "any", 0.001);
        var shape = node("select", { "aria-label": "峰形" });
        ["gaussian", "lorentzian", "pseudo_voigt", "split_pseudo_voigt", "la"].forEach(function (s) {
          shape.appendChild(node("option", { value: s, text: s === "la" ? "LA 不对称" : s.replace(/_/g, " ") }));
        });
        shape.value = component.shape;
        var eta = valueInput(component.eta == null ? 0.5 : component.eta, 0.01, 0);
        var height = valueInput(component.height || 1, "any", 0, 3);
        var remove = node("button", { type: "button", text: "×", className: "ui-btn",
          title: "移除组分", "aria-label": "移除组分" });
        var centerBounds = component.center_bounds || [component.center - 0.3, component.center + 0.3];
        var widthBounds = component.fwhm_bounds || [component.fwhm * 0.5, component.fwhm * 2];
        var heightBounds = component.height_bounds ||
          [0, Math.max(1, Math.max.apply(null, table.y) * 2)];
        var cLo = valueInput(centerBounds[0]), cHi = valueInput(centerBounds[1]);
        var wLo = valueInput(widthBounds[0], "any", 0.001);
        var wHi = valueInput(widthBounds[1], "any", 0.001);
        var hLo = valueInput(heightBounds[0], "any", 0);
        var hHi = valueInput(heightBounds[1], "any", 0);
        var fixedCenter = node("input", { type: "checkbox",
          "data-testid": "peak-fit-fixed-center-" + index });
        fixedCenter.checked = component.center_fixed === true;
        var fixedWidth = node("input", { type: "checkbox",
          "data-testid": "peak-fit-fixed-width-" + index });
        fixedWidth.checked = component.fwhm_fixed === true;
        var fixedHeight = node("input", { type: "checkbox" });
        fixedHeight.checked = component.height_fixed === true;
        var fixedEta = node("input", { type: "checkbox" });
        fixedEta.checked = component.eta_fixed === true;
        var splitLow = valueInput(component.fwhm_low || component.fwhm, "any", 0.001);
        var splitHigh = valueInput(component.fwhm_high || component.fwhm, "any", 0.001);
        component.expressions = component.expressions || { center: "", fwhm: "", area: "" };
        var centerExpr = node("input", { type: "text", value: component.expressions.center || "",
          placeholder: "A+2.8#0.1", "aria-label": "位置约束",
          "data-testid": "peak-fit-position-" + index });
        var widthExpr = node("input", { type: "text", value: component.expressions.fwhm || "",
          placeholder: "A*1", "aria-label": "半峰宽约束",
          "data-testid": "peak-fit-width-rule-" + index });
        var areaExpr = node("input", { type: "text", value: component.expressions.area || "",
          placeholder: "A*0.5", "aria-label": "面积约束",
          "data-testid": "peak-fit-area-rule-" + index });
        var sourceIds = Array.isArray(component.source_ids) ? component.source_ids : [];
        var citation = sourceIds.map(function (id) {
          var source = refs.sources[id];
          return id === "model_inference" ? "模型推断" :
            id + ": " + (typeof source === "string" ? source :
              (source && (source.title || source.reference || source.url) || ""));
        }).join("\n") || "模型推断";
        var citations = node("span", { className: "peak-fit-citations" });
        (sourceIds.length ? sourceIds : ["model_inference"]).forEach(function (id) {
          var source = refs.sources[id];
          var reference = typeof source === "string" ? source :
            (source && (source.title || source.reference || source.url) || "");
          citations.appendChild(node("span", { className: "peak-fit-citation",
            title: id === "model_inference" ? "模型推断，未引用参考文献" :
              id + ": " + reference, text: id }));
        });
        var evidenceLabels = { extract: "摘录待核对", single_paper: "单篇报道" };
        if (evidenceLabels[component.evidence]) {
          citations.appendChild(node("span", { className: "peak-fit-evidence-badge",
            title: "证据类型：" + component.evidence, text: evidenceLabels[component.evidence] }));
        }
        var cell = function (child, className) {
          return node("td", { className: className || "" }, [child]);
        };
        row.appendChild(cell(node("span", { className: "peak-fit-color-chip",
          title: color, style: "background:" + color })));
        row.appendChild(cell(label));
        if (component.calibration) label.parentNode.appendChild(node("span", { text: "已标定" }));
        row.appendChild(cell(parameterControl(center, "center")));
        row.appendChild(cell(node("span", { className: "peak-fit-range" }, [cLo, cHi])));
        row.appendChild(cell(parameterControl(width, "fwhm")));
        row.appendChild(cell(node("span", { className: "peak-fit-range" }, [wLo, wHi])));
        row.appendChild(cell(shape));
        row.appendChild(cell(parameterControl(eta, "eta")));
        row.appendChild(cell(fixedCenter));
        row.appendChild(cell(centerExpr));
        row.appendChild(cell(widthExpr));
        row.appendChild(cell(areaExpr));
        row.appendChild(cell(citations));
        row.appendChild(cell(remove));
        var advanced = node("details", { className: "peak-fit-advanced" });
        advanced.appendChild(node("summary", { text: "高级参数" }));
        advanced.append(node("div", { className: "peak-fit-advanced-grid" }, [
          field("高度", parameterControl(height, "height")), field("高度范围", node("span", { className: "peak-fit-range" }, [hLo, hHi])),
          field("FWHM 固定", fixedWidth), field("高度固定", fixedHeight),
          field("η 固定", fixedEta),
          field("低侧 FWHM", splitLow), field("高侧 FWHM", splitHigh)
        ]));
        advanced.querySelectorAll(".peak-fit-field").forEach(function (entry) {
          if (/低侧|高侧/.test(entry.textContent) &&
              component.shape !== "split_pseudo_voigt") entry.hidden = true;
        });
        if (component.shape === "la") {
          advanced.open = true;
          advanced.appendChild(node("div", { text: component.calibration ? "已标定" : "默认初值，未经标样标定" }));
          Object.keys(laDefaults).forEach(function (key) {
            var input = valueInput(component[key] == null ? laDefaults[key][0] : component[key]);
            input.setAttribute("aria-label", key);
            var expr = node("input", { type: "text", value: component.expressions[key] || "",
              placeholder: "fix / A*1", "data-testid": "peak-fit-" + key + "-" + index, "aria-label": key + " 约束" });
            input.addEventListener("change", function () { component[key] = Number(input.value); result = null; });
            expr.addEventListener("input", function () { component.expressions[key] = expr.value; result = null; syncExpressionValidity(); });
            advanced.appendChild(field(key, node("span", {}, [parameterControl(input, key), expr])));
          });
        }
        var advancedRow = node("tr", { className: "peak-fit-advanced-row" });
        advancedRow.appendChild(node("td", { colspan: "14" }, [advanced]));
        tbody.append(row, advancedRow);
        [label, center, width, shape, eta, height].forEach(function (input, inputIndex) {
          input.addEventListener("change", function () {
            if (inputIndex === 0) component.label = input.value;
            if (inputIndex === 1) {
              component.center = Number(input.value);
              if (component.center < centerBounds[0] || component.center > centerBounds[1]) {
                component.center_bounds = [component.center - 0.3, component.center + 0.3];
              }
              syncDependentValues(index, "center");
            }
            if (inputIndex === 2) {
              component.fwhm = Number(input.value);
              syncDependentValues(index, "fwhm");
            }
            if (inputIndex === 3) { component.shape = input.value; result = null; draw(); return; }
            if (inputIndex === 4) component.eta = Number(input.value);
            if (inputIndex === 5) component.height = Number(input.value);
            result = null;
            drawPreview();
          });
        });
        cLo.addEventListener("change", function () { component.center_bounds = [Number(cLo.value), Number(cHi.value)]; });
        cHi.addEventListener("change", function () { component.center_bounds = [Number(cLo.value), Number(cHi.value)]; });
        wLo.addEventListener("change", function () { component.fwhm_bounds = [Number(wLo.value), Number(wHi.value)]; });
        wHi.addEventListener("change", function () { component.fwhm_bounds = [Number(wLo.value), Number(wHi.value)]; });
        hLo.addEventListener("change", function () { component.height_bounds = [Number(hLo.value), Number(hHi.value)]; });
        hHi.addEventListener("change", function () { component.height_bounds = [Number(hLo.value), Number(hHi.value)]; });
        fixedCenter.addEventListener("change", function () {
          centerExpr.value = fixedCenter.checked ? "fix" : "";
          centerExpr.dispatchEvent(new Event("input", { bubbles: true }));
        });
        fixedWidth.addEventListener("change", function () {
          widthExpr.value = fixedWidth.checked ? "fix" : "";
          widthExpr.dispatchEvent(new Event("input", { bubbles: true }));
        });
        fixedHeight.addEventListener("change", function () { component.height_fixed = fixedHeight.checked; });
        fixedEta.addEventListener("change", function () { component.eta_fixed = fixedEta.checked; });
        splitLow.addEventListener("change", function () { component.fwhm_low = Number(splitLow.value); });
        splitHigh.addEventListener("change", function () { component.fwhm_high = Number(splitHigh.value); });
        [[centerExpr, "center"], [widthExpr, "fwhm"], [areaExpr, "area"]].forEach(function (pair) {
          pair[0].addEventListener("input", function () {
            component.expressions[pair[1]] = pair[0].value;
            var card = ruleCards.find(function (item) {
              return item.targetId === component.id && item.active;
            });
            if (card && pair[0].value.trim()) {
              card.expressions[pair[1]] = pair[0].value;
              card.origin = "经验值";
              card.sources = [];
              card.note = "经验值：用户手动设置，非文献原值";
            } else if (card && card.expressions[pair[1]]) {
              delete card.expressions[pair[1]];
              if (!Object.keys(card.expressions).length) {
                ruleCards = ruleCards.filter(function (item) { return item !== card; });
              }
            } else if (pair[0].value.trim()) {
              try {
                var parsed = global.PeakFitting.parseConstraintExpression(
                  pair[0].value, pair[1], components.map(function (item) { return item.id; }), component.id);
                if (parsed.kind !== "free") ruleCards.push({
                  targetId: component.id, origin: "经验值", sources: [], note: "经验值：用户手动设置，非文献原值",
                  expressions: (function () { var value = {}; value[pair[1]] = pair[0].value; return value; })(),
                  active: true
                });
              } catch (_) {}
            }
            result = null;
            syncDependentValues(index, pair[1]);
            renderRuleCards();
            syncExpressionValidity();
            drawPreview();
          });
        });
        remove.addEventListener("click", function () {
          components.splice(index, 1); result = null; draw();
        });
        splitLow.addEventListener("change", function () { component.fwhm_low = Number(splitLow.value); });
        splitHigh.addEventListener("change", function () { component.fwhm_high = Number(splitHigh.value); });
        cLo.addEventListener("change", function () { component.center_bounds = [Number(cLo.value), Number(cHi.value)]; });
        cHi.addEventListener("change", function () { component.center_bounds = [Number(cLo.value), Number(cHi.value)]; });
        wLo.addEventListener("change", function () { component.fwhm_bounds = [Number(wLo.value), Number(wHi.value)]; });
        wHi.addEventListener("change", function () { component.fwhm_bounds = [Number(wLo.value), Number(wHi.value)]; });
        hLo.addEventListener("change", function () { component.height_bounds = [Number(hLo.value), Number(hHi.value)]; });
        hHi.addEventListener("change", function () { component.height_bounds = [Number(hLo.value), Number(hHi.value)]; });
      });
      tableEl.appendChild(tbody);
      peakList.replaceChildren(tableEl);
      renderRuleCards();
      drawPreview();
      syncExpressionValidity();
      if (historyReady && !restoring) queueMicrotask(function () { recordModel(false); });
    }
    function drawPreview() {
      var lo = Number(windowInputs[0].value), hi = Number(windowInputs[1].value);
      var points = table.x.map(function (x, i) { return [x + activeDelta, table.y[i]]; })
        .filter(function (p) { return p[0] >= lo && p[0] <= hi; })
        .sort(function (a, b) { return a[0] - b[0]; });
      if (!points.length) {
        preview.textContent = "窗口内没有数据点";
        return;
      }
      var W = 720, H = 300, left = 66, right = 14, top = 20, bottom = 54;
      var ymin = Math.min.apply(null, points.map(function (p) { return p[1]; }));
      var ymax = Math.max.apply(null, points.map(function (p) { return p[1]; }));
      var sx = function (x) {
        var fraction = (x - lo) / (hi - lo);
        return xReverse ? W - right - fraction * (W - left - right) :
          left + fraction * (W - left - right);
      };
      var sy = function (y) { return top + (ymax - y) / Math.max(1e-12, ymax - ymin) * (H - top - bottom); };
      var baseStart = points.slice(0, Math.max(1, Number(nPoints.value)))
        .reduce(function (sum, p) { return sum + p[1]; }, 0) /
        Math.max(1, Math.min(points.length, Number(nPoints.value)));
      var baseEnd = points.slice(-Math.max(1, Number(nPoints.value)))
        .reduce(function (sum, p) { return sum + p[1]; }, 0) /
        Math.max(1, Math.min(points.length, Number(nPoints.value)));
      function baseAt(x) {
        if (!result || !result.x || !result.background) {
          return baseStart + (x - lo) / Math.max(1e-12, hi - lo) * (baseEnd - baseStart);
        }
        var xs = result.x, bs = result.background;
        var i = 1;
        while (i < xs.length && xs[i] < x) i++;
        if (i >= xs.length) return bs[bs.length - 1];
        if (i === 0) return bs[0];
        var t = (x - xs[i - 1]) / Math.max(1e-12, xs[i] - xs[i - 1]);
        return bs[i - 1] + t * (bs[i] - bs[i - 1]);
      }
      var svg = node("svg", { viewBox: "0 0 " + W + " " + H, role: "img",
        "aria-label": "分峰拟合预览", "data-testid": "peak-fit-preview" });
      svg.appendChild(node("path", { d: svgPath(points, sx, sy), class: "peak-fit-raw" }));
      for (var xt = 0; xt <= 4; xt++) {
        var xv = lo + (hi - lo) * xt / 4, xp = sx(xv);
        svg.appendChild(node("line", { x1: xp, x2: xp, y1: H - bottom, y2: H - bottom + 5,
          class: "peak-fit-axis", "data-axis-tick": "x" }));
        svg.appendChild(node("text", { x: xp, y: H - bottom + 19, "text-anchor": "middle",
          class: "peak-fit-tick", "data-axis-tick": "x",
          text: Number(xv.toPrecision(3)).toString() }));
      }
      for (var yt = 0; yt <= 4; yt++) {
        var yv = ymin + (ymax - ymin) * yt / 4, yp = sy(yv);
        svg.appendChild(node("line", { x1: left - 5, x2: left, y1: yp, y2: yp,
          class: "peak-fit-axis", "data-axis-tick": "y" }));
        svg.appendChild(node("text", { x: left - 8, y: yp + 4, "text-anchor": "end",
          class: "peak-fit-tick", "data-axis-tick": "y",
          text: Number(yv.toPrecision(3)).toString() }));
      }
      svg.appendChild(node("line", { x1: left, x2: W - right, y1: top, y2: top, class: "peak-fit-axis" }));
      svg.appendChild(node("line", { x1: left, x2: W - right, y1: H - bottom, y2: H - bottom, class: "peak-fit-axis" }));
      svg.appendChild(node("line", { x1: left, x2: left, y1: top, y2: H - bottom, class: "peak-fit-axis" }));
      svg.appendChild(node("line", { x1: W - right, x2: W - right, y1: top, y2: H - bottom, class: "peak-fit-axis" }));
      var axes = chart.axes || {}, mapping = chart.mapping || {};
      svg.appendChild(node("text", { x: (left + W - right) / 2, y: H - 7,
        "text-anchor": "middle", class: "peak-fit-axis-label",
        "data-testid": "peak-fit-xlabel", text: axes.xLabel || mapping.x || "x" }));
      svg.appendChild(node("text", { x: 16, y: (top + H - bottom) / 2,
        transform: "rotate(-90 16 " + ((top + H - bottom) / 2) + ")",
        "text-anchor": "middle", class: "peak-fit-axis-label",
        "data-testid": "peak-fit-ylabel", text: axes.yLabel || mapping.y || "y" }));
      if (result) {
        var xs = result.x;
        var curvePath = function (ys) {
          return svgPath(xs.map(function (x, i) { return [x, ys[i]]; }), sx, sy);
        };
        var colors = ["#2878b5", "#e07b39", "#439b64", "#9b62a8", "#d0a52e", "#43a4a0"];
        svg.appendChild(node("path", { d: curvePath(result.background), class: "peak-fit-background" }));
        result.components.forEach(function (component, index) {
          var componentY = component.curve.map(function (value, i) {
            return result.background[i] + value;
          });
          var baseline = svgPath(xs.map(function (x, i) {
            return [x, result.background[i]];
          }).reverse(), sx, sy);
          svg.appendChild(node("path", { d: curvePath(componentY) + " " +
            baseline.replace(/^M/, "L") + " Z",
          class: "peak-fit-component", style: "fill:" + colors[index % colors.length] +
            ";fill-opacity:.35;stroke:" + colors[index % colors.length] + ";stroke-width:.7" }));
        });
        svg.appendChild(node("path", { d: curvePath(result.envelope), class: "peak-fit-envelope" }));
        if (showResidual.checked) {
          var residualMax = Math.max(1e-12, Math.max.apply(null,
            result.residual.map(function (v) { return Math.abs(v); })));
          var syResidual = function (v) { return H - 15 - (v / residualMax) * 12; };
          svg.appendChild(node("line", { x1: left, x2: W - right, y1: H - 15, y2: H - 15,
            class: "peak-fit-residual-zero" }));
          svg.appendChild(node("path", { d: svgPath(xs.map(function (x, i) {
            return [x, result.residual[i]];
          }), sx, syResidual), class: "peak-fit-residual" }));
        }
      } else {
        var colors0 = ["#2878b5", "#e07b39", "#439b64", "#9b62a8", "#d0a52e", "#43a4a0"];
        components.forEach(function (component, index) {
          var height = Number(component.height) || (ymax - ymin) / 2;
          var etaValue = Number(component.eta == null ? 0.5 : component.eta);
          var profile = points.map(function (point) {
            var baseline = baseAt(point[0]);
            var width = Math.max(0.001, Number(component.fwhm) || 1);
            var sideWidth = point[0] < component.center
              ? Number(component.fwhm_low) || width : Number(component.fwhm_high) || width;
            var dx = (point[0] - component.center) / sideWidth;
            var gaussian = Math.exp(-4 * Math.LN2 * dx * dx);
            var lorentz = 1 / (1 + 4 * dx * dx);
            var value = component.shape === "gaussian" ? gaussian :
              component.shape === "lorentzian" ? lorentz :
                (1 - etaValue) * gaussian + etaValue * lorentz;
            return [point[0], baseline + height * value, baseline];
          });
          var baselinePath = svgPath(profile.map(function (point) {
            return [point[0], point[2]];
          }).reverse(), sx, sy);
          var fillPath = svgPath(profile, sx, sy) + " " +
            baselinePath.replace(/^M/, "L") + " Z";
          svg.appendChild(node("path", { d: fillPath, class: "peak-fit-component",
            style: "fill:" + colors0[index % colors0.length] +
              ";fill-opacity:.35;stroke:" + colors0[index % colors0.length] +
              ";stroke-width:.7" }));
        });
      }
      components.forEach(function (component, index) {
        var plotted = result && result.components[index] || component;
        var centerValue = Number(plotted.center), widthValue = Number(plotted.fwhm);
        var heightValue = plotted.height != null ? Number(plotted.height) : Number(component.height || 0);
        var markerColor = ["#2878b5", "#e07b39", "#439b64", "#9b62a8", "#d0a52e", "#43a4a0"][index % 6];
        var cx = sx(centerValue), cy = sy(baseAt(centerValue) + heightValue);
        var halfY = sy(baseAt(centerValue) + heightValue / 2);
        var marker = node("circle", { cx: cx, cy: cy, r: 6, class: "peak-fit-marker",
          style: "fill:" + markerColor + ";stroke:" + markerColor,
          tabindex: "0", "data-testid": "peak-fit-center-" + index });
        var widthLo = node("circle", { cx: sx(centerValue - widthValue / 2),
          cy: halfY, r: 4, class: "peak-fit-width-handle",
          style: "stroke:" + markerColor, "data-testid": "peak-fit-width-lo-" + index });
        var widthHi = node("circle", { cx: sx(centerValue + widthValue / 2),
          cy: halfY, r: 4, class: "peak-fit-width-handle",
          style: "stroke:" + markerColor, "data-testid": "peak-fit-width-hi-" + index });
        var start = null;
        marker.addEventListener("pointerdown", function (evt) {
          selectedComponent = index;
          if (component.center_fixed) return;
          start = { x: evt.clientX, center: centerValue };
          marker.setPointerCapture(evt.pointerId);
        });
        marker.addEventListener("pointermove", function (evt) {
          if (!start) return;
          if (!moveParameter(index, "center", start.center +
            (xReverse ? -1 : 1) * (evt.clientX - start.x) / (W - left - right) * (hi - lo))) return;
          components.forEach(function (item, itemIndex) {
            var itemMarker = svg.querySelector('[data-testid="peak-fit-center-' + itemIndex + '"]');
            var itemLo = svg.querySelector('[data-testid="peak-fit-width-lo-' + itemIndex + '"]');
            var itemHi = svg.querySelector('[data-testid="peak-fit-width-hi-' + itemIndex + '"]');
            var itemY = baseAt(item.center) + Number(item.height || 0);
            if (itemMarker) { itemMarker.setAttribute("cx", sx(item.center)); itemMarker.setAttribute("cy", sy(itemY)); }
            if (itemLo) { itemLo.setAttribute("cx", sx(item.center - item.fwhm / 2)); itemLo.setAttribute("cy", sy(baseAt(item.center) + item.height / 2)); }
            if (itemHi) { itemHi.setAttribute("cx", sx(item.center + item.fwhm / 2)); itemHi.setAttribute("cy", sy(baseAt(item.center) + item.height / 2)); }
          });
          result = null;
        });
        marker.addEventListener("pointerup", function () { start = null; draw(); body.focus(); });
        function dragWidth(handle) {
          var origin = null;
          handle.addEventListener("pointerdown", function (evt) {
            selectedComponent = index;
            if (component.fwhm_fixed) return;
            origin = { x: evt.clientX, width: component.fwhm };
            handle.setPointerCapture(evt.pointerId);
          });
          handle.addEventListener("pointermove", function (evt) {
            if (!origin) return;
            if (!moveParameter(index, "fwhm", origin.width +
              2 * (handle === widthLo ? -1 : 1) * (xReverse ? -1 : 1) *
              (evt.clientX - origin.x) / (W - left - right) * (hi - lo))) return;
            components.forEach(function (item, itemIndex) {
              var itemLo = svg.querySelector('[data-testid="peak-fit-width-lo-' + itemIndex + '"]');
              var itemHi = svg.querySelector('[data-testid="peak-fit-width-hi-' + itemIndex + '"]');
              if (itemLo) itemLo.setAttribute("cx", sx(item.center - item.fwhm / 2));
              if (itemHi) itemHi.setAttribute("cx", sx(item.center + item.fwhm / 2));
            });
            result = null;
          });
          handle.addEventListener("pointerup", function () { origin = null; draw(); body.focus(); });
        }
        dragWidth(widthLo); dragWidth(widthHi);
        svg.appendChild(widthLo);
        svg.appendChild(widthHi);
        svg.appendChild(marker);
      });
      svg.addEventListener("click", function (evt) {
        if (evt.target !== svg && !pickingChargePosition) return;
        var box = svg.getBoundingClientRect();
        var px = (evt.clientX - box.left) / box.width * W;
        var fraction = xReverse ? (W - right - px) / (W - left - right) :
          (px - left) / (W - left - right);
        var center = lo + fraction * (hi - lo);
        if (pickingChargePosition) {
          chargeOn.checked = true;
          chargeMeasured.value = (center - activeDelta).toFixed(2);
          manualChargeMeasured = true;
          pickingChargePosition = false;
          updateCorrection(true);
          chargePick.textContent = "在预览中选峰位";
          return;
        }
        components.push({ id: "peak-" + (components.length + 1), label: "新峰",
          center: center, center_bounds: [Math.max(lo, center - 0.3), Math.min(hi, center + 0.3)],
          fwhm: (hi - lo) / 20, fwhm_bounds: [(hi - lo) / 100, (hi - lo) / 5],
          shape: "pseudo_voigt", eta: 0.5, source_ids: ["model_inference"],
          height: (ymax + ymin) / 2 });
        draw();
      });
      preview.replaceChildren(svg);
    }
    function chargeCorrectionSpec() {
      if (preparedCorrection) return Object.assign({}, preparedCorrection,
        { apply_to_siblings: chargeSiblings.checked, already_applied: false,
          shift: Number(preparedCorrection.shift), previous_shift: Number(currentCorrection && currentCorrection.shift || 0) });
      if (isC1s) {
        if (!chargeOn.checked) return null;
        if (correctionAlreadyApplied && currentCorrection) return Object.assign({}, currentCorrection,
          { already_applied: true, apply_to_siblings: chargeSiblings.checked });
        var c1sCorrection = {
          reference_type: "c1s", reference_region: "C 1s", reference_source: "docs/references/xps/carbon-shifts.md",
          component_id: chargeSelect.value,
          reference_component: (components.find(function (c) {
            return c.id === chargeSelect.value;
          }) || {}).label,
          measured_position_eV: Number(chargeMeasured.value),
          target_eV: Number(chargeTarget.value),
          shift: activeDelta,
          apply_to_siblings: chargeSiblings.checked
        };
        if (correctionAlreadyApplied) c1sCorrection.already_applied = true;
        return c1sCorrection;
      }
      if (chargeSource.value === "c1s" && reusedCorrection) {
        var correction = Object.assign({}, reusedCorrection, {
          component_id: reusedCorrection.component_id,
          reference_component: reusedCorrection.reference_component || "C 1s",
          measured_position_eV: Number(reusedCorrection.measured_position_eV),
          target_eV: Number(reusedCorrection.target_eV),
          shift: Number(reusedCorrection.shift),
          apply_to_siblings: chargeSiblings.checked,
          reference_region: reusedCorrection.reference_region || "C 1s"
        });
        if (correctionAlreadyApplied) correction.already_applied = true;
        return correction;
      }
      if (chargeSource.value === "manual") {
        return {
          reference_component: "Manual Δ",
          shift: Number(manualDelta.value),
          apply_to_siblings: chargeSiblings.checked
        };
      }
      return null;
    }
    function fitSpec() {
      if (writeSpecOverride) return JSON.parse(JSON.stringify(writeSpecOverride));
      var win = [Number(windowInputs[0].value), Number(windowInputs[1].value)];
      var maxY = Math.max.apply(null, table.y);
      var parsedConstraints = syncExpressionValidity();
      var invalid = parsedConstraints.find(function (item) { return item.error; });
      if (invalid) throw new Error(invalid.error);
      return {
        window: win, background: bg.value, endpoint_points: Number(nPoints.value),
        software: Object.assign({}, software),
        uncertainty: uncertaintySpec, fit_mode: "independent",
        components: components.map(function (c, i) {
          var cb = c.center_bounds || [c.center - Math.max(0.3, (win[1] - win[0]) * 0.03),
            c.center + Math.max(0.3, (win[1] - win[0]) * 0.03)];
          var fb = c.fwhm_bounds || [Math.max(0.05, c.fwhm * 0.5), c.fwhm * 2];
          function initial(parameter, value, bounds) {
            var dependent = parsedConstraints.some(function (rule) {
              return rule.component === c.id && rule.parameter === parameter && rule.type === "relation";
            });
            return dependent ? Math.max(bounds[0], Math.min(bounds[1], Number(value))) : Number(value);
          }
          return {
            id: c.id || "peak-" + (i + 1), label: c.label, shape: c.shape,
            center: { value: initial("center", c.center, cb), bounds: cb, fixed: c.center_fixed === true },
            fwhm: { value: initial("fwhm", c.fwhm, fb), bounds: fb, fixed: c.fwhm_fixed === true },
            height: { value: Number(c.height || maxY / Math.max(components.length, 1)),
              bounds: c.height_bounds || [0, Math.max(1, maxY * 2)],
              fixed: c.height_fixed === true },
            eta: { value: Number(c.eta == null ? 0.5 : c.eta), bounds: [0, 1],
              fixed: c.eta_fixed === true },
            fwhm_low: { value: Number(c.fwhm_low || c.fwhm), bounds: fb,
              fixed: c.fwhm_fixed === true },
            fwhm_high: { value: Number(c.fwhm_high || c.fwhm), bounds: fb,
              fixed: c.fwhm_fixed === true },
            alpha: { value: c.alpha == null ? 1 : c.alpha, bounds: c.alpha_bounds || [0.5, 3], fixed: c.alpha_fixed === true },
            beta: { value: c.beta == null ? 1 : c.beta, bounds: c.beta_bounds || [0.3, 3], fixed: c.beta_fixed === true },
            gauss_fwhm: { value: c.gauss_fwhm == null ? 0.5 : c.gauss_fwhm, bounds: c.gauss_fwhm_bounds || [0.05, 3], fixed: c.gauss_fwhm_fixed === true },
            calibration: c.calibration || null,
            sources: (c.source_ids || []).slice(),
            evidence: c.evidence,
            expressions: Object.assign({}, c.expressions || {})
          };
        }),
        constraints: parsedConstraints.filter(function (item) { return item.type === "relation"; }),
        expressions: components.map(function (item) {
          return { component: item.id, label: item.label,
            expressions: Object.assign({}, item.expressions || {}) };
        }),
        charge_correction: chargeCorrectionSpec(),
        template_id: templateSelect.value,
        user_template: templateSelect.value.indexOf("user:") === 0 ? templateSelect.value.slice(5) : null,
        rule_cards: ruleCards.map(function (card) {
          return { target: card.targetId, origin: card.origin, sources: card.sources.slice(),
            target_label: (findComponent(card.targetId) || {}).label,
            note: card.note || "", expressions: Object.assign({}, card.expressions),
            active: card.active, decision: card.decision ? JSON.parse(JSON.stringify(card.decision)) : null };
        }),
        references_used: components.reduce(function (all, c) {
          (c.source_ids || []).forEach(function (id) { if (all.indexOf(id) < 0) all.push(id); });
          return all;
        }, [])
      };
    }
    function performFit(uncertainty) {
      return metadataReady.then(function () { return runFit(uncertainty); });
    }
    function runFit(uncertainty) {
      uncertaintySpec = uncertainty || null;
      var spec;
      try { spec = fitSpec(); }
      catch (err) { status.textContent = err.message; return Promise.resolve(null); }
      spec.charge_correction = null;
      status.textContent = "正在拟合…";
      var fitStarted = performance.now();
      removeLowSnrButton.disabled = true;
      return fetch("/api/fit/peaks", { method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ x: table.x.map(function (x) { return x + activeDelta; }),
          y: table.y, spec: spec })
      }).then(function (response) { return response.json(); }).then(function (payload) {
        if (!payload.ok) throw new Error(payload.error || "拟合失败");
        result = payload.result;
        result.components.forEach(function (component) {
          component.bounds_hit = reportedBounds(component);
        });
        result.runtime_ms = performance.now() - fitStarted;
        result.components.forEach(function (fitComponent, index) {
          if (!components[index]) return;
          components[index].center = fitComponent.center;
          components[index].fwhm = fitComponent.fwhm;
          components[index].height = fitComponent.height;
          components[index].eta = fitComponent.eta;
          Object.keys(laDefaults).forEach(function (key) { if (fitComponent[key] != null) components[index][key] = fitComponent[key]; });
          if (fitComponent.fwhm_low != null) components[index].fwhm_low = fitComponent.fwhm_low;
          if (fitComponent.fwhm_high != null) components[index].fwhm_high = fitComponent.fwhm_high;
        });
        var storedSpec = fitSpec();
        result.charge_correction = storedSpec.charge_correction;
        draw();
        renderFitStats(result);
        batchButton.disabled = false;
        removeLowSnrButton.hidden = !lowSnrComponents(result).length;
        removeLowSnrButton.disabled = removeLowSnrButton.hidden;
        right.scrollTop = right.scrollHeight;
        status.textContent = result.message;
        return result;
      }).catch(function (err) { status.textContent = err.message; throw err; });
    }
    function reportedBounds(component) {
      return (component.bounds_hit || []).filter(function (flag) { return flag !== "eta"; });
    }
    function lowSnrComponents(fitResult) {
      if (!fitResult) return [];
      var quality = fitResult.quality || fitQuality(fitResult);
      return quality.sigma > 0 ? fitResult.components.filter(function (component) {
        return component.height / quality.sigma < 3;
      }) : [];
    }
    function removeLowSnrAndRefit() {
      var removed = lowSnrComponents(result);
      if (!removed.length) return Promise.resolve(null);
      var removedIds = Object.create(null);
      removed.forEach(function (component) { removedIds[component.id] = true; });
      var previousIds = components.map(function (component) { return component.id; });
      var remaining = components.filter(function (component) { return !removedIds[component.id]; });
      function remainingExpression(expression, parameter, targetId) {
        try {
          var parsed = global.PeakFitting.parseConstraintExpression(
            expression, parameter, previousIds, targetId);
          if (parsed.kind !== "relation") return expression;
          var refIndex = remaining.findIndex(function (component) { return component.id === parsed.relation.reference; });
          return refIndex < 0 ? "" : expression.replace(/^(\s*)[A-Z]+/i, "$1" + componentLetter(refIndex));
        } catch (_) { return expression; }
      }
      remaining.forEach(function (component) {
        ["center", "fwhm", "area"].forEach(function (parameter) {
          component.expressions[parameter] = remainingExpression(
            component.expressions[parameter], parameter, component.id);
        });
      });
      ruleCards = ruleCards.filter(function (card) {
        if (removedIds[card.targetId]) return false;
        Object.keys(card.expressions || {}).forEach(function (parameter) {
          card.expressions[parameter] = remainingExpression(card.expressions[parameter], parameter, card.targetId);
          if (!card.expressions[parameter]) delete card.expressions[parameter];
        });
        return card.decision || Object.keys(card.expressions || {}).length > 0;
      });
      components = remaining;
      constraintRules = constraintRules.filter(function (rule) {
        return !removedIds[rule.component] && !removedIds[rule.reference];
      });
      var removedLabels = removed.map(function (component) { return component.label; });
      result = null;
      draw();
      return performFit().then(function (fitResult) {
        if (fitResult) status.textContent = "已移除 " + removedLabels.join("、") +
          "；" + (fitResult.message || (fitResult.converged ? "拟合完成" : "拟合未收敛"));
        return fitResult;
      });
    }
    function renderFitStats(fitResult) {
      var quality = fitQuality(fitResult);
      var tableEl = node("table", { className: "peak-fit-results" });
      var head = node("tr");
      ["组分", "中心 eV", "FWHM", "面积 %", "S/N", "±误差", "边界"].forEach(function (text) {
        head.appendChild(node("th", { text: text }));
      });
      tableEl.appendChild(node("thead", {}, [head]));
      var rows = node("tbody");
      fitResult.components.forEach(function (c) {
        rows.appendChild(node("tr", {}, [
          node("td", { text: c.label }),
          node("td", { text: c.center.toFixed(2) }),
          node("td", { text: c.fwhm.toFixed(2) }),
          node("td", { text: c.area_percent.toFixed(2) }),
          node("td", { text: quality.sigma ? (c.height / quality.sigma).toFixed(2) +
            ((c.height / quality.sigma) < 3 ? " · 低于 3：可能无法与噪声区分（经验阈值）" : "") : "—" }),
          node("td", { text: c.area_pct_sd != null ?
            "中心 ±" + Number(c.center_sd).toFixed(3) + " / FWHM ±" + Number(c.fwhm_sd).toFixed(3) +
            " / 面积 ±" + Number(c.area_pct_sd).toFixed(2) + "%" : "±" + Number(c.standard_errors.center || 0).toFixed(2) }),
          node("td", { text: boundsText(reportedBounds(c)) })
        ]));
      });
      tableEl.appendChild(rows);
      var tableWrap = node("div", { className: "peak-fit-results-wrap" }, [tableEl]);
      stats.replaceChildren(
        node("div", { text: "区域 SNR " + quality.regionSNR.toFixed(2) +
          " · σ " + quality.sigma.toPrecision(3) + " · R² " + fitResult.r_squared.toFixed(5) +
          " · χ²ᵣ " + Number(fitResult.reduced_chi2).toPrecision(4) +
          " · nfev " + (fitResult.nfev || fitResult.iterations) + " · " +
          (fitResult.converged ? "已收敛" : "未收敛"),
          title: "σ = 1.4826 × MAD(原始 y 的二阶差分) / √6" }),
        tableWrap);
      (fitResult.correlations || []).forEach(function (pair) {
        function caption(value) {
          var parts = value.split("."), c = fitResult.components.find(function (item) { return item.id === parts[0]; });
          return (c ? c.label : parts[0]) + " " + ({area: "面积",center: "峰位",fwhm: "半峰宽"}[parts[1]] || parts[1]);
        }
        stats.appendChild(node("div", { text: "无法独立确定：" + caption(pair.a) + " ↔ " + caption(pair.b) +
          " (r=" + pair.r.toFixed(2) + ")" }));
      });
      renderRelationConflicts(fitResult);
      if (fitResult.uncertainty) stats.appendChild(node("div", { text: "Monte Carlo 请求 " +
        fitResult.uncertainty.requested + " 份，完成 " + fitResult.uncertainty.completed + " 份" +
        (fitResult.uncertainty.converged == null ? "" : "，其中 " +
          fitResult.uncertainty.converged + " 份收敛；标准差仅用收敛份数") +
        (fitResult.uncertainty.timed_out ? "（已超时：" + (fitResult.uncertainty.time_limit_seconds || 30) + " s 时间上限）" : "") }));
      fitResult.quality = quality;
    }
    function renderRelationConflicts(fitResult) {
      (fitResult.relation_conflicts || []).forEach(function (conflict) {
        stats.appendChild(node("div", { className: "peak-fit-relation-conflict",
          text: relationConflictText(fitResult, conflict) }));
      });
    }
    removeLowSnrButton.addEventListener("click", removeLowSnrAndRefit);
    function fitQuality(fitResult) {
      function median(values) {
        var sorted = values.slice().sort(function (a, b) { return a - b; });
        var mid = Math.floor(sorted.length / 2);
        return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
      }
      var second = [];
      for (var i = 1; i + 1 < fitResult.data.length; i++) {
        second.push(fitResult.data[i + 1] - 2 * fitResult.data[i] + fitResult.data[i - 1]);
      }
      var center = median(second), mad = median(second.map(function (v) { return Math.abs(v - center); }));
      var sigma = 1.4826 * mad / Math.sqrt(6);
      var signal = Math.max.apply(null, fitResult.data.map(function (v, index) {
        return v - fitResult.background[index];
      }));
      return { sigma: sigma, regionSNR: sigma > 0 ? signal / sigma : 0 };
    }
    function batchTargetSpec(targetEl, sourceSpec) {
      var spec = JSON.parse(JSON.stringify(sourceSpec));
      var targetInfo = targetEl.chart.data.source_info || {};
      var confirmed = targetInfo.elements &&
        Array.isArray(targetInfo.elements.confirmed) ? targetInfo.elements.confirmed : [];
      var template = templates.find(function (item) { return item.id === spec.template_id; });
      if (!template) return spec;
      var overrides = Object.create(null);
      (spec.rule_cards || []).forEach(function (card) {
        if (card.decision) overrides[card.decision.label] = card.active === true;
      });
      var proposal = global.FigAI.templatePeakProposal(template, spec.window,
        { confirmedElements: confirmed, elementRuleOverrides: overrides });
      var decisions = proposal.element_decisions || [];
      var removed = Object.create(null);
      decisions.forEach(function (decision) {
        if (!decision.included) {
          spec.components.forEach(function (component) {
            if (component.label === decision.label ||
                String(component.label).indexOf(decision.label + " ") === 0) {
              removed[component.id] = true;
            }
          });
        }
        if (decision.included) {
          decision.replaces.forEach(function (label) {
            spec.components.forEach(function (component) {
              if (component.label === label) removed[component.id] = true;
            });
          });
        }
      });
      spec.components = spec.components.filter(function (component) { return !removed[component.id]; });
      decisions.forEach(function (decision) {
        if (decision.included) return;
        decision.replaces.forEach(function (label) {
          if (spec.components.some(function (component) { return component.label === label; })) return;
          var reference = (template.components || []).find(function (component) {
            return component.label === label;
          });
          if (!reference) return;
          var source = sourceSpec.components.find(function (component) {
            return component.label === decision.label;
          }) || {};
          spec.components.push({
            id: "batch-" + label.replace(/[^\w]+/g, "-"),
            label: label, shape: reference.shape || "pseudo_voigt",
            center: { value: (reference.center_eV[0] + reference.center_eV[1]) / 2,
              bounds: reference.center_eV.slice() },
            fwhm: { value: (reference.fwhm_eV[0] + reference.fwhm_eV[1]) / 2,
              bounds: reference.fwhm_eV.slice() },
            height: source.height ? JSON.parse(JSON.stringify(source.height)) :
              { value: 1, bounds: [0, 1000] },
            eta: source.eta ? JSON.parse(JSON.stringify(source.eta)) :
              { value: 0.5, bounds: [0, 1] },
            sources: reference.sources || template.sources || [],
            evidence: reference.evidence
          });
        });
      });
      var kept = Object.create(null);
      spec.components.forEach(function (component) { kept[component.id] = true; });
      spec.constraints = (spec.constraints || []).filter(function (rule) {
        return kept[rule.component] && kept[rule.reference];
      });
      var ids = (sourceSpec.components || []).map(function (component) { return component.id; });
      spec.expressions = (spec.expressions || []).filter(function (item) {
        if (!kept[item.component]) return false;
        return Object.keys(item.expressions || {}).every(function (parameter) {
          var expression = item.expressions[parameter];
          try {
            var parsed = global.PeakFitting.parseConstraintExpression(expression,
              parameter, ids, item.component);
            return parsed.kind !== "relation" || kept[parsed.relation.reference];
          } catch (_) { return false; }
        });
      });
      spec.rule_cards = (spec.rule_cards || []).filter(function (card) {
        return !card.decision && kept[card.target];
      });
      spec.rule_cards = spec.rule_cards.concat(decisions.map(function (decision) {
        return { target: null, origin: "元素规则", sources: decision.sources || [],
          note: decision.note || "", expressions: {}, active: decision.included,
          decision: { label: decision.label, eligible: decision.eligible,
            included: decision.included, matched_elements: decision.matched_elements,
            replaces: decision.replaces }
        };
      }));
      return spec;
    }
    function batchCorrection(targetEl, targetTable, spec) {
      var info = targetEl.chart.data.source_info || {};
      var saved = info.instrument && info.instrument.charge_correction;
      if (saved) return Object.assign({}, saved, {
        already_applied: true, apply_to_siblings: false
      });
      if (xpsRegionMatch({ region: "C 1s" }, region)) {
        var reference = (spec.components || []).find(function (component) {
          return component.id === (spec.charge_correction || {}).component_id;
        });
        if (!reference) return null;
        var target = Number((spec.charge_correction || {}).target_eV || 284.8);
        var expected = Number(reference.center.value);
        var maxima = movingMaxima(targetTable.x, targetTable.y,
          Number(spec.window[0]), Number(spec.window[1]));
        var measured = maxima.length ? maxima.reduce(function (best, peak) {
          return Math.abs(peak.position - expected) < Math.abs(best.position - expected) ? peak : best;
        }).position : expected;
        return { component_id: reference.id, reference_component: reference.label,
          measured_position_eV: measured, target_eV: target,
          shift: target - measured, apply_to_siblings: false };
      }
      var sourceInfo = chart.data.source_info || {};
      var sourceSha = String(sourceInfo.sha256 || "").toLowerCase();
      var sibling = (app.doc.elements || []).find(function (el) {
        var candidate = el && el.chart && el.chart.data && el.chart.data.source_info;
        return el && el.id !== chartId && el.type === "chart" &&
          candidate &&
          xpsRegionMatch({ region: "C 1s" },
            candidate.block_label || candidate.block && candidate.block.label || el.name) &&
          sourceSha && String(candidate.sha256 || "").toLowerCase() === sourceSha &&
          candidate.instrument && candidate.instrument.charge_correction;
      });
      var correction = sibling && sibling.chart.data.source_info.instrument.charge_correction;
      return correction ? Object.assign({}, correction, { apply_to_siblings: false }) : null;
    }
    function batchWriteOperations(item) {
      var old = { chartEl: chartEl, chart: chart, chartId: chartId, table: table,
        result: result, components: components, writeSpecOverride: writeSpecOverride };
      var temp = JSON.parse(JSON.stringify(item.chartEl));
      var inline = temp.chart.data.inline;
      var remove = [];
      inline.columns.forEach(function (name, index) {
        if (name === "Background" || name === "Envelope" || name === "Residual" ||
            name.indexOf("Component: ") === 0) remove.push(index);
      });
      if (remove.length) {
        inline.columns = inline.columns.filter(function (_, index) { return remove.indexOf(index) < 0; });
        inline.rows = inline.rows.map(function (row) {
          return row.filter(function (_, index) { return remove.indexOf(index) < 0; });
        });
      }
      try {
        chartEl = temp; chart = temp.chart; chartId = temp.id;
        table = chartData(chart); result = item.result; components = item.components;
        writeSpecOverride = item.spec;
        var operations = writeFit({ prepareOnly: true });
        if (!Array.isArray(operations)) throw new Error("拟合图表数据准备失败");
        return operations;
      } finally {
        chartEl = old.chartEl; chart = old.chart; chartId = old.chartId;
        table = old.table; result = old.result; components = old.components;
        writeSpecOverride = old.writeSpecOverride;
      }
    }
    function openBatchComparison(items) {
      var body = node("div", { className: "peak-fit-batch-comparison",
        "data-testid": "peak-fit-batch-comparison" });
      var batchStatus = node("div", { className: "peak-fit-status", "aria-live": "polite" });
      var tableEl = node("table", { className: "peak-fit-results" });
      var groupHead = node("tr");
      groupHead.appendChild(node("th", { text: "组分", rowspan: 2 }));
      items.forEach(function (item) {
        var quality = item.result.quality || fitQuality(item.result);
        var header = node("th", { colspan: 4, "data-chart-id": item.chartEl.id });
        header.appendChild(node("strong", { text: item.chartEl.name || item.region }));
        header.appendChild(node("div", { className: "peak-fit-batch-metrics",
          text: "Δ " + Number(item.delta || 0).toFixed(2) + " eV · R² " +
            Number(item.result.r_squared).toFixed(5) + " · " +
            (item.result.converged ? "收敛" : "未收敛") + " · nfev " +
            (item.result.nfev || item.result.iterations || 0) + " · " +
            (Number(item.result.runtime_ms || 0) / 1000).toFixed(2) + " s · 区域 SNR " +
            Number(quality.regionSNR).toFixed(2) }));
        groupHead.appendChild(header);
      });
      var subHead = node("tr");
      items.forEach(function (item) {
        ["中心 eV", "FWHM", "面积 %", "S/N"].forEach(function (label) {
          subHead.appendChild(node("th", { text: label, "data-chart-id": item.chartEl.id }));
        });
      });
      tableEl.appendChild(node("thead", {}, [groupHead, subHead]));
      var labels = [];
      items.forEach(function (item) {
        item.result.components.forEach(function (component) {
          if (!labels.some(function (entry) { return entry.id === component.id; })) {
            labels.push({ id: component.id, label: component.label });
          }
        });
      });
      var rows = node("tbody");
      function cell(value, flag) {
        var td = node("td", {}, [node("span", { text: value })]);
        if (flag) td.appendChild(node("span", { className: "peak-fit-flag", text: flag }));
        return td;
      }
      labels.forEach(function (entry) {
        var row = node("tr", { "data-component-id": entry.id }, [
          node("th", { scope: "row", text: entry.label })
        ]);
        items.forEach(function (item) {
          var component = item.result.components.find(function (candidate) {
            return candidate.id === entry.id;
          });
          if (!component) {
            for (var blank = 0; blank < 4; blank++) row.appendChild(node("td", { text: "—" }));
            return;
          }
          var snr = item.result.quality.sigma
            ? component.height / item.result.quality.sigma : 0;
          var bounds = reportedBounds(component);
          row.appendChild(cell(component.center.toFixed(2),
            bounds.indexOf("center") >= 0 ? "边界" : ""));
          row.appendChild(cell(component.fwhm.toFixed(2),
            bounds.some(function (flag) { return /^fwhm/.test(flag); }) ? "边界" : ""));
          row.appendChild(cell(component.area_percent.toFixed(1) + "%",
            bounds.indexOf("height") >= 0 ? "边界" : ""));
          row.appendChild(cell(snr.toFixed(1), snr < 3 ? "低 S/N" : ""));
        });
        rows.appendChild(row);
      });
      tableEl.appendChild(rows);
      body.appendChild(node("div", { className: "peak-fit-results-wrap" }, [tableEl]));
      body.appendChild(batchStatus);
      global.Ui.modal({
        title: "批量分峰结果比较", className: "ui-modal-wide peak-fit-modal",
        body: body, actions: [
          { label: "取消", onClick: function () { return true; } },
          { label: "全部写入", primary: true, "data-testid": "peak-fit-batch-write",
            onClick: function () {
              var operations = [];
              try {
                items.forEach(function (item) {
                  operations = operations.concat(batchWriteOperations(item));
                });
              } catch (err) {
                status.textContent = "批量拟合结果准备失败：" + err.message;
                return false;
              }
              var validation = global.FigOps.validateAll(operations, app.doc);
              if (!validation || !validation.ok) {
                batchStatus.textContent = "批量写入校验失败：" +
                  ((validation && validation.errors) || ["操作校验失败"]).join("；");
                return false;
              }
              return Promise.resolve(app.commit(operations, {
                label: "批量确认分峰拟合", source: "user"
              })).then(function (commitResult) {
                if (!commitResult || !commitResult.applied) {
                  batchStatus.textContent = "批量拟合结果未写入图表（操作数：" +
                    Number(commitResult && commitResult.applied || 0) + "）";
                  return false;
                }
                return true;
              }).catch(function (err) {
                batchStatus.textContent = "批量写入失败：" + err.message;
                return false;
              });
            }
          }
        ]
      });
    }
    function requestGlobalItems(selected, currentItem, offsetExceptions) {
      var items = [currentItem].concat(selected.map(function (selectedItem) {
        var el = selectedItem.el, data = chartData(el.chart), spec = batchTargetSpec(el, currentItem.spec);
        spec.charge_correction = batchCorrection(el, data, spec);
        return { chartEl: el, table: data, spec: spec, components: spec.components.map(function (c) {
          return { id: c.id, label: c.label, source_ids: c.sources || [], evidence: c.evidence, calibration: c.calibration };
        }), region: region };
      }));
      var shared = { share_fwhm: true, share_shape: true, share_offsets: true };
      if (offsetExceptions.length) shared.offset_exceptions = offsetExceptions;
      var engineSpec = JSON.parse(JSON.stringify(currentItem.spec));
      engineSpec.charge_correction = null;
      return fetch("/api/fit/peaks-global", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ datasets: items.map(function (item) {
          var correction = item.spec.charge_correction;
          var delta = correction && !correction.already_applied ? Number(correction.shift) || 0 : 0;
          item.delta = correction ? Number(correction.shift) || 0 : 0;
          var localSpec = JSON.parse(JSON.stringify(item.spec));
          localSpec.charge_correction = null;
          return { id: item.chartEl.id, x: item.table.x.map(function (x) { return x + delta; }), y: item.table.y, spec: localSpec };
        }), spec: engineSpec, shared: shared })
      }).then(function (r) { return r.json(); }).then(function (payload) {
        if (!payload.ok) throw new Error(payload.error || "联合拟合失败");
        items.forEach(function (item) {
          item.result = payload.result.results[item.chartEl.id];
          item.result.charge_correction = item.spec.charge_correction;
          item.result.quality = fitQuality(item.result);
          item.spec.fit_mode = "global"; item.spec.shared = shared;
          item.spec.shared_result = payload.result.shared;
          if (item.spec.charge_correction) item.spec.charge_correction.apply_to_siblings = false;
        });
        return items;
      });
    }
    function openBatchDialog() {
      if (!result) return;
      var candidates = (app.doc.elements || []).filter(function (el) {
        var targetRegion = el && el.chart && el.chart.data && el.chart.data.source_info &&
          (el.chart.data.source_info.block_label ||
            el.chart.data.source_info.block && el.chart.data.source_info.block.label) ||
          el && el.name;
        return el && el.id !== chartId && el.type === "chart" && el.chart &&
          normalizeRegion(targetRegion) === normalizeRegion(region) &&
          el.chart.characterization &&
          String(el.chart.characterization.technique || "").toLowerCase() === "xps";
      });
      if (!candidates.length) {
        status.textContent = "当前文档没有其他相同区域的 XPS 图表";
        return;
      }
      var checks = candidates.map(function (el) {
        var input = node("input", { type: "checkbox", checked: true,
          "data-testid": "peak-fit-batch-target-" + el.id });
        var row = node("label", { className: "peak-fit-batch-target" }, [
          input, node("span", { text: el.name || el.id })
        ]);
        row.dataset.chartId = el.id;
        return { el: el, input: input, row: row };
      });
      var body = node("div", { className: "peak-fit-batch-select",
        "data-testid": "peak-fit-batch-select" }, checks.map(function (item) { return item.row; }));
      var jointOn = node("input", { type: "checkbox", "data-testid": "peak-fit-batch-global" });
      body.appendChild(field("联合拟合（共享半峰宽/峰形/峰间距）", jointOn));
      var offsetChecks = components.map(function (component) {
        var input = node("input", { type: "checkbox", disabled: true,
          "data-testid": "peak-fit-offset-exception-" + component.id });
        body.appendChild(field(component.label + "：峰位逐样品独立", input));
        return { id: component.id, input: input };
      });
      body.appendChild(node("p", { text: "峰位独立仅解除跨样品共享，保留样品内约束与绝对边界。" }));
      jointOn.addEventListener("change", function () {
        offsetChecks.forEach(function (item) { item.input.disabled = !jointOn.checked; });
      });
      global.Ui.modal({
        title: "套用到其他图表", className: "ui-modal-wide peak-fit-modal",
        body: body, actions: [
          { label: "取消", onClick: function () { return true; } },
          { label: "比较拟合", primary: true, "data-testid": "peak-fit-batch-preview",
            onClick: function () {
              var selected = checks.filter(function (item) { return item.input.checked; });
              if (!selected.length) {
                status.textContent = "请至少选择一个图表";
                return false;
              }
              var currentSpec = fitSpec();
              var currentItem = { chartEl: chartEl, result: result,
                components: components, spec: currentSpec, table: table,
                delta: currentSpec.charge_correction && currentSpec.charge_correction.shift || 0,
                region: region };
              if (currentSpec.charge_correction) {
                currentSpec.charge_correction.apply_to_siblings = false;
              }
              currentItem.result.quality = currentItem.result.quality || fitQuality(currentItem.result);
              var pending = (jointOn.checked ? requestGlobalItems(selected, currentItem,
                offsetChecks.filter(function (item) { return item.input.checked; }).map(function (item) { return item.id; })) : selected.reduce(function (chain, selectedItem) {
                return chain.then(function (items) {
                  var targetEl = selectedItem.el, targetData = chartData(targetEl.chart);
                  var targetSpec = batchTargetSpec(targetEl, currentSpec);
                  var correction = batchCorrection(targetEl, targetData, targetSpec);
                  var delta = correction && !correction.already_applied
                    ? Number(correction.shift) || 0 : 0;
                  var displayedDelta = correction ? Number(correction.shift) || 0 : delta;
                  targetSpec.charge_correction = correction;
                  var engineSpec = JSON.parse(JSON.stringify(targetSpec));
                  engineSpec.charge_correction = null;
                  var fitStarted = performance.now();
                  function requestTargetFit(shift) {
                    return fetch("/api/fit/peaks", { method: "POST",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({ x: targetData.x.map(function (value) { return value + shift; }),
                        y: targetData.y, spec: engineSpec })
                    }).then(function (response) { return response.json(); });
                  }
                  return requestTargetFit(delta).then(function (payload) {
                    if (!payload.ok) throw new Error(payload.error || "拟合失败：" + targetEl.name);
                    var fitResult = payload.result;
                    var reference = correction && !correction.already_applied &&
                      fitResult.components.find(function (component) {
                        return component.id === correction.component_id;
                      });
                    var correctionError = reference
                      ? Number(correction.target_eV) - reference.center : 0;
                    if (Math.abs(correctionError) > 0.005) {
                      delta += correctionError;
                      correction.shift = delta;
                      displayedDelta = delta;
                      return requestTargetFit(delta).then(function (refit) {
                        if (!refit.ok) throw new Error(refit.error || "荷电校正后重新拟合失败：" +
                          targetEl.name);
                        fitResult = refit.result;
                        return finishTargetFit(fitResult);
                      });
                    }
                    return finishTargetFit(fitResult);
                    function finishTargetFit(finalResult) {
                      finalResult.runtime_ms = performance.now() - fitStarted;
                      finalResult.charge_correction = correction;
                      finalResult.quality = fitQuality(finalResult);
                      targetSpec.charge_correction = correction;
                      var batchComponents = targetSpec.components.map(function (component) {
                        return { id: component.id, label: component.label,
                          source_ids: component.sources || [], evidence: component.evidence };
                      });
                      items.push({ chartEl: targetEl, table: targetData, result: finalResult,
                        spec: targetSpec, components: batchComponents,
                        delta: displayedDelta, region: region });
                      return items;
                    }
                  });
                });
              }, Promise.resolve([currentItem]))).then(function (items) {
                openBatchComparison(items);
                return true;
              }).catch(function (err) {
                status.textContent = err.message;
                return false;
              });
            }
          }
        ]
      });
    }
    function writeFit(options) {
      options = options || {};
      if (!result) return false;
      var current = chart.data.inline, names = ["Background", "Envelope"].concat(
        result.components.map(function (c) { return "Component: " + c.label; }), ["Residual"]);
      if (chart.fit) {
        var keep = current.columns.map(function (_, i) { return i; }).filter(function (i) {
          return current.columns[i] !== "Background" && current.columns[i] !== "Envelope" &&
            current.columns[i] !== "Residual" && current.columns[i].indexOf("Component: ") !== 0;
        });
        current = { columns: keep.map(function (i) { return current.columns[i]; }),
          rows: current.rows.map(function (row) { return keep.map(function (i) { return row[i]; }); }) };
      }
      if (names.some(function (name) { return current.columns.indexOf(name) >= 0; })) {
        status.textContent = "图表已有同名拟合列"; return false;
      }
      var map = {};
        result.x.forEach(function (x, i) {
          map[Number(x)] = [result.background[i], result.envelope[i]].concat(
          result.components.map(function (c) { return result.background[i] + c.curve[i]; }),
          [result.residual[i]]);
      });
      var rows;
      var shift = result.charge_correction && !result.charge_correction.already_applied
        ? Number(result.charge_correction.shift || 0) - Number(result.charge_correction.previous_shift || 0) : 0;
      var originalXName = "Original " + chart.mapping.x;
      var columns = current.columns.slice();
      var originalXIndex = columns.indexOf(originalXName);
      if (shift && originalXIndex < 0) {
        originalXIndex = columns.length;
        columns.push(originalXName);
      }
      if (shift) {
        rows = current.rows.map(function (row) {
          var oldX = Number(row[table.xi]);
          var next = row.slice();
          next[table.xi] = isFinite(oldX) ? oldX + shift : row[table.xi];
          if (originalXIndex >= 0) {
            if (originalXIndex === columns.length - 1 && current.columns.indexOf(originalXName) < 0) {
              next.push(isFinite(oldX) ? oldX : null);
            }
          }
          var values = map[Number(next[table.xi])] || names.map(function () { return null; });
          return next.concat(values);
        });
      } else {
        rows = current.rows.map(function (row) {
          var values = map[Number(row[table.xi])] || names.map(function () { return null; });
          return row.concat(values);
        });
      }
      columns = columns.concat(names);
      var data = { columns: columns, rows: rows };
      var sourceInfo = chart.data.source_info
        ? JSON.parse(JSON.stringify(chart.data.source_info)) : null;
      if (sourceInfo) {
        if (sourceInfo.value_fingerprint && global.FigDiagram &&
            typeof global.FigDiagram.hash === "function") {
          sourceInfo.value_fingerprint = {
            algorithm: "canonical_columns_rows_json_sha256",
            sha256: global.FigDiagram.hash({ columns: columns, rows: rows }),
            columns: columns, row_count: rows.length
          };
        }
        ["version", "source_version"].forEach(function (key) {
          if (typeof sourceInfo[key] === "string") sourceInfo[key] = "peak-fit/1";
        });
        data.source_info = sourceInfo;
      }
      var sourceRef = sourceInfo &&
        (sourceInfo.locator || sourceInfo.uri || sourceInfo.path || sourceInfo.ref ||
          sourceInfo.id || sourceInfo.file_name);
      sourceRef = sourceRef || chart.data.source_ref || chart.data.ref || ("peak-fit:" + chartId);
      var spec = fitSpec();
      if (sourceInfo) {
        if (spec.user_template) sourceInfo.user_template = spec.user_template;
        else delete sourceInfo.user_template;
      }
      var fit = { schema: "peak-fit/1", engine_version: result.engine_version,
        spec: spec, result: { r_squared: result.r_squared,
          aic: result.aic, bic: result.bic, n_free: result.n_free,
          reduced_chi2: result.reduced_chi2, converged: result.converged,
          iterations: result.iterations, nfev: result.nfev || result.iterations,
          quality: result.quality, correlations: result.correlations, uncertainty: result.uncertainty,
          relation_conflicts: result.relation_conflicts,
          charge_correction: spec.charge_correction },
        components: result.components.map(function (c) {
          var source = components.find(function (item) { return item.id === c.id; }) || {};
          return { id: c.id, label: c.label, center: c.center, fwhm: c.fwhm,
            height: c.height, area: c.area, area_percent: c.area_percent,
            center_sd: c.center_sd, fwhm_sd: c.fwhm_sd, area_pct_sd: c.area_pct_sd,
            shape: c.shape, alpha: c.alpha, beta: c.beta, gauss_fwhm: c.gauss_fwhm, calibration: source.calibration || (spec.components.find(function (item) { return item.id === c.id; }) || {}).calibration,
            eta: c.eta, bounds_hit: reportedBounds(c), standard_errors: c.standard_errors,
            signal_to_noise: result.quality && result.quality.sigma
              ? c.height / result.quality.sigma : null,
            effective_relations: c.effective_relations || [],
            sources: (source.source_ids || []).slice(), evidence: source.evidence };
        }),
        references_used: spec.references_used, created_at: new Date().toISOString() };
      var curves = [
        { role: "baseline", column: "Background", label: "Background" },
        { role: "fit", column: "Envelope", label: "Envelope" }
      ].concat(result.components.map(function (c) {
        return { role: "component", column: "Component: " + c.label,
          label: String(c.label).replace(/\s*\([^)]*\)|\s*卫星峰$/, "") };
      }));
      var correction = spec.charge_correction;
      if (sourceInfo && correction && !correction.already_applied) {
        sourceInfo.instrument = sourceInfo.instrument || {};
        var savedCorrection = Object.assign({}, correction);
        delete savedCorrection.already_applied;
        sourceInfo.instrument.charge_correction = savedCorrection;
        data.source_info = sourceInfo;
      }
      if (sourceInfo && sourceInfo.value_fingerprint && global.FigDiagram &&
          typeof global.FigDiagram.hash === "function") {
        sourceInfo.value_fingerprint.sha256 = global.FigDiagram.hash({ columns: columns, rows: rows });
        sourceInfo.value_fingerprint.columns = columns;
        sourceInfo.value_fingerprint.row_count = rows.length;
      }
      var xLabel = (chart.axes && chart.axes.xLabel) ||
        (chart.characterization && chart.characterization.x_label) || chart.mapping.x;
      if (correction && !correction.already_applied) {
        xLabel = xLabel.replace(/\s*\(荷电校正 Δ=[^)]*\)/g, "") + " (荷电校正 Δ=" + correction.shift.toFixed(2) + " eV)";
      }
      var chartProperties = {
        characterization: { fit_source: "fitted_in_app", fit_model: "peak-fit/1",
          curves: curves, peak_annotations: [] },
        presentation: { version: 1, plot: { componentFill: true, lineWidthPt: 0.7,
          markerFill: "hollow", markerSizePt: 2.1 },
          legend: { position: "inside-tl", fontSizePt: 5, frame: false } },
        fit: fit
      };
      if (correction) chartProperties.axes = { xLabel: xLabel };
      var dataOperation = { op: "set_chart_data", targets: [chartId], data: data,
        approved: true, source_ref: sourceRef, version: "peak-fit/1", source_info: sourceInfo };
      var rawSha = chart.data.raw_source_sha256 ||
        (chart.data.source_info && chart.data.source_info.sha256);
      if (typeof rawSha === "string" && /^(?:sha256:)?[0-9a-f]{64}$/i.test(rawSha)) {
        dataOperation.raw_source_sha256 = rawSha;
      }
      var operations = [
        // Clear old curve references before replacing columns with another model.
        { op: "set_chart_properties", targets: [chartId], properties: { fit: null, characterization: { curves: [] } } },
        dataOperation,
        { op: "set_chart_properties", targets: [chartId], properties: chartProperties }
      ];
      if (correction && correction.apply_to_siblings && sourceInfo && sourceInfo.sha256) {
        var sourceSha = String(sourceInfo.sha256).replace(/^sha256:/i, "").toLowerCase();
        app.doc.elements.forEach(function (el) {
          if (!el || el.id === chartId || el.type !== "chart" || !el.chart) return;
          var siblingData = el.chart.data || {}, siblingInfo = siblingData.source_info || {};
          var siblingSha = String(siblingInfo.sha256 || "").replace(/^sha256:/i, "").toLowerCase();
          var inline = siblingData.inline, mapping = el.chart.mapping || {};
          var xi = inline && inline.columns.indexOf(mapping.x);
          if (!inline || siblingSha !== sourceSha || xi < 0 ||
              (siblingInfo.instrument && siblingInfo.instrument.charge_correction)) return;
          var siblingColumns = inline.columns.slice(), originalName = "Original " + mapping.x;
          if (siblingColumns.indexOf(originalName) >= 0) return;
          siblingColumns.push(originalName);
          var siblingRows = inline.rows.map(function (row) {
            var next = row.slice(), oldX = Number(row[xi]);
            next[xi] = oldX + correction.shift;
            next.push(oldX);
            return next;
          });
          var nextInfo = JSON.parse(JSON.stringify(siblingInfo));
          nextInfo.instrument = nextInfo.instrument || {};
          var siblingCorrectionInfo = Object.assign({}, correction);
          delete siblingCorrectionInfo.already_applied;
          nextInfo.instrument.charge_correction = siblingCorrectionInfo;
          if (nextInfo.value_fingerprint && global.FigDiagram &&
              typeof global.FigDiagram.hash === "function") {
            nextInfo.value_fingerprint = {
              algorithm: "canonical_columns_rows_json_sha256",
              sha256: global.FigDiagram.hash({ columns: siblingColumns, rows: siblingRows }),
              columns: siblingColumns, row_count: siblingRows.length
            };
          }
          var siblingRef = nextInfo.locator || nextInfo.uri || nextInfo.path ||
            nextInfo.ref || nextInfo.id || nextInfo.file_name ||
            siblingData.source_ref || siblingData.ref;
          var siblingLabel = (el.chart.axes && el.chart.axes.xLabel) || mapping.x;
          operations.push({ op: "set_chart_data", targets: [el.id],
            data: { columns: siblingColumns, rows: siblingRows }, approved: true,
            source_ref: siblingRef, version: "peak-fit/1", source_info: nextInfo,
            raw_source_sha256: siblingInfo.sha256 });
          operations.push({ op: "set_chart_properties", targets: [el.id],
            properties: { axes: { xLabel: siblingLabel + " (荷电校正 Δ=" +
              correction.shift.toFixed(2) + " eV)" } } });
        });
      }
      if (options.prepareOnly) return operations;
      var validation = global.FigOps.validateAll(operations, app.doc);
      if (!validation || !validation.ok) {
        status.textContent = "拟合结果校验失败：" +
          ((validation && validation.errors) || ["操作校验失败"]).join("；");
        return false;
      }
      return Promise.resolve(app.commit(operations, {
        label: "确认分峰拟合", source: "user"
      })).then(function (commitResult) {
        if (!commitResult || !commitResult.applied) {
          status.textContent = "拟合结果未写入图表，请检查校验提示";
          return false;
        }
        return true;
      }).catch(function (err) {
        status.textContent = "写入拟合结果失败：" + err.message;
        return false;
      });
    }
    function downloadCsv() {
      var entries = exportEntries();
      if (entries.length) downloadText(resultsCsv(entries), (chartEl.name || "peak-fit") + ".csv", "text/csv;charset=utf-8");
      else status.textContent = "请先完成拟合";
    }
    function exportEntries() {
      if (result) return [{ chartEl: chartEl, region: region, spec: fitSpec(), result: result }];
      var saved = chart.fit;
      return saved ? [{ chartEl: chartEl, region: region, spec: saved.spec,
        result: Object.assign({ engine_version: saved.engine_version }, saved.result, { components: saved.components }) }] : [];
    }
    var copyMethods = node("button", { type: "button", className: "ui-btn", text: "复制方法段落",
      "data-testid": "peak-fit-copy-methods" });
    copyMethods.addEventListener("click", function () {
      var text = methodsText(exportEntries());
      if (!text) { status.textContent = "请先完成拟合"; return; }
      navigator.clipboard.writeText(text).then(function () { status.textContent = "已复制中英文方法段落"; })
        .catch(function (err) { status.textContent = "复制失败：" + err.message; });
    });
    var downloadMethods = node("button", { type: "button", className: "ui-btn", text: "下载方法段落 .txt",
      "data-testid": "peak-fit-download-methods" });
    downloadMethods.addEventListener("click", function () {
      var entries = exportEntries();
      if (entries.length) downloadText(methodsText(entries), (chartEl.name || "peak-fit") + "-methods.txt");
      else status.textContent = "请先完成拟合";
    });
    resultSection.append(copyMethods, downloadMethods);
    function saveUserTemplate() {
      var name = node("input", { type: "text", value: region + " 模型", "data-testid": "xps-template-name" });
      var regionInput = node("input", { type: "text", value: normalizeRegion(region), "data-testid": "xps-template-region" });
      var defaultOn = node("input", { type: "checkbox", "data-testid": "xps-template-default" });
      var notice = node("div", { role: "status" });
      global.Ui.modal({ title: "保存为我的模板", body: node("div", {}, [field("名称", name),
        field("区域", regionInput), field("设为该区域默认", defaultOn), notice]),
        actions: [{ label: "保存", primary: true, onClick: function () {
          return metadataReady.then(function () {
            return fetch("/api/xps/user-templates", { method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ name: name.value, region: regionInput.value, default: defaultOn.checked,
                spec: fitSpec(), model: { components: components, rule_cards: ruleCards,
                  constraint_rules: constraintRules, element_rule_overrides: elementRuleOverrides },
                source: { chart: chartEl.name, software: software } }) });
          }).then(function (r) { return r.json(); }).then(function (payload) {
            if (!payload.ok) throw new Error(payload.error);
            addUserTemplates([payload.template]);
            status.textContent = "已保存用户模板：" + payload.template.name;
            return true;
          }).catch(function (err) { notice.textContent = err.message; return false; });
        } }] });
    }
    autoFit.addEventListener("click", function () { applyTemplate(); performFit(); });
    batchButton.addEventListener("click", openBatchDialog);
    templateSelect.addEventListener("change", function () {
      preserveManualModel = true;
      elementRuleOverrides = Object.create(null);
      applyTemplate();
    });
    chargeSource.addEventListener("change", function () { updateCorrection(true); });
    manualDelta.addEventListener("change", function () { updateCorrection(true); });
    chargeSelect.addEventListener("change", function () {
      var component = components.find(function (c) { return c.id === chargeSelect.value; });
      if (component && /C\s*[–—-]\s*C|C\s*1s/i.test(component.label)) {
        chargeTarget.value = "284.8";
      } else if (component) chargeTarget.value = Number(component.center).toFixed(2);
      updateCorrection(true);
    });
    chargeOn.addEventListener("change", function () { updateCorrection(true); });
    chargeMeasured.addEventListener("change", function () {
      manualChargeMeasured = true; updateCorrection(true);
    });
    chargeTarget.addEventListener("change", function () { updateCorrection(true); });
    chargeAuto.addEventListener("click", function () {
      manualChargeMeasured = false;
      var peak = movingMaxima(table.x, table.y,
        Number(windowInputs[0].value) - activeDelta,
        Number(windowInputs[1].value) - activeDelta)[0];
      if (peak) chargeMeasured.value = peak.position.toFixed(2);
      updateCorrection(true);
    });
    chargePick.addEventListener("click", function () {
      pickingChargePosition = true;
      chargePick.textContent = "请点击预览中的峰位";
    });
    windowInputs.forEach(function (input) {
      input.addEventListener("change", function () {
        manualWindow = true;
        updateOverlapWarnings();
        if (!manualChargeMeasured && chargeOn.checked) {
          var peak = movingMaxima(table.x, table.y,
            Number(windowInputs[0].value) - activeDelta,
            Number(windowInputs[1].value) - activeDelta)[0];
          if (peak) chargeMeasured.value = peak.position.toFixed(2);
          updateCorrection(true);
        } else { result = null; drawPreview(); }
      });
    });
    showResidual.addEventListener("change", drawPreview);
    body.querySelector('[data-testid="peak-fit-add"]').addEventListener("click", function () {
      components.push({ id: "peak-" + (components.length + 1), label: "新峰",
        center: (Number(windowInputs[0].value) + Number(windowInputs[1].value)) / 2,
        fwhm: (Number(windowInputs[1].value) - Number(windowInputs[0].value)) / 20,
        shape: "pseudo_voigt", eta: 0.5,
        source_ids: ["model_inference"] });
      draw();
    });
    body.querySelector('[data-testid="peak-fit-ai"]').addEventListener("click", function () {
      var win = [Number(windowInputs[0].value), Number(windowInputs[1].value)];
      var correctedX = table.x.map(function (x) { return x + activeDelta; });
      var summary = { window: win, point_count: table.x.length,
        local_maxima: movingMaxima(correctedX, table.y, win[0], win[1]),
        charge_corrected: chargeOn.checked ? {
          reference: (components.find(function (c) { return c.id === chargeSelect.value; }) || {}).label,
          target_eV: Number(chargeTarget.value), shift_eV: activeDelta
        } : null };
      var selected = templates.find(function (item) { return item.id === templateSelect.value; });
      aiController = typeof AbortController === "function" ? new AbortController() : null;
      aiButton.disabled = true;
      aiCancel.disabled = !aiController;
      status.textContent = "AI 正在分析峰形与参考范围…";
      var materialDescription = material.value.trim();
      if (confirmedElements.length) {
        materialDescription = "样品元素（人工确认）：" + confirmedElements.join("、") +
          (materialDescription ? "；" + materialDescription : "");
      }
      global.FigAI.requestPeakProposal({ technique: technique, region: region,
        material_description: materialDescription, data_summary: summary,
        acquisition: (chart.data.source_info || {}).acquisition || {},
        templateId: selected && selected.id, references: refs,
        confirmedElements: confirmedElements, elementRuleOverrides: elementRuleOverrides,
        signal: aiController && aiController.signal
      }).then(function (proposal) {
        components = proposal.components.map(function (c, index) {
          return Object.assign({}, c, { id: c.id || "peak-" + (index + 1),
            height: initialHeight(c.center) });
        });
        initializeRuleCards(selected, proposalConstraints(proposal), "AI 建议");
        constraintRules = [];
        bg.value = proposal.background;
        if (proposal.charge_reference && !chargeOn.checked) {
          var charge = proposal.charge_reference;
          var reference = components.find(function (c) {
            return c.label === charge.component || /C\s*[–—-]\s*C|C\s*1s/i.test(c.label);
          });
          if (reference) chargeSelect.value = reference.id;
          chargeMeasured.value = Number(charge.measured_eV).toFixed(2);
          chargeTarget.value = Number(charge.target_eV).toFixed(2);
          manualChargeMeasured = true;
          chargeOn.checked = false;
          updateChargeLabel();
          status.textContent = "AI 建议荷电校正：" + charge.component + "，" +
            Number(charge.measured_eV).toFixed(2) + " → " +
            Number(charge.target_eV).toFixed(2) + " eV；核对后勾选启用";
        } else status.textContent = proposal.label || (proposal.mode === "offline" ?
          "按参考模板初始化（未用 AI）" : "AI 建议已校验");
        draw();
      }).catch(function (err) {
        status.textContent = /取消|abort/i.test(err.message)
          ? "AI 建议已取消" : err.message;
      }).finally(function () {
        aiController = null;
        aiButton.disabled = false; aiCancel.disabled = true;
      });
    });
    aiCancel.addEventListener("click", function () {
      if (aiCancel.disabled) return;
      aiCancel.disabled = true;
      status.textContent = "正在取消 AI 建议…";
      if (aiController) aiController.abort();
    });
    var savedFitSpec = chart.fit && chart.fit.spec;
    if (options.userTemplates) {
      addUserTemplates(options.userTemplates);
      var defaultTemplate = options.userTemplates.find(function (item) {
        return item.default && normalizeRegion(item.region) === normalizeRegion(region);
      });
      if (defaultTemplate && !options.templateId) {
        templateSelect.value = "user:" + defaultTemplate.id;
        suggested = templates.find(function (item) { return item.id === templateSelect.value; });
      }
    }
    if (options.templateId) {
      templateSelect.value = options.templateId;
      suggested = templates.find(function (item) { return item.id === options.templateId; });
    }
    (savedFitSpec && savedFitSpec.rule_cards || []).forEach(function (card) {
      if (card.decision && card.decision.eligible) {
        elementRuleOverrides[card.decision.label] = card.active === true;
      }
    });
    if (savedFitSpec && templates.some(function (item) { return item.id === savedFitSpec.template_id; })) {
      templateSelect.value = savedFitSpec.template_id;
    }
    if (templates.length) applyTemplate();
    else draw();
    if (savedFitSpec && Array.isArray(savedFitSpec.window)) {
      windowInputs[0].value = Number(savedFitSpec.window[0]).toFixed(2);
      windowInputs[1].value = Number(savedFitSpec.window[1]).toFixed(2);
      if (savedFitSpec.background) bg.value = savedFitSpec.background;
    }
    if (savedFitSpec && Array.isArray(savedFitSpec.expressions)) {
      savedFitSpec.expressions.forEach(function (saved) {
        var component = components.find(function (item) { return item.id === saved.component; }) ||
          components.find(function (item) { return item.label === saved.label; });
        if (component && saved.expressions) component.expressions = Object.assign({}, saved.expressions);
      });
      (chart.fit.components || []).forEach(function (saved) {
        var component = components.find(function (item) { return item.id === saved.id; }) ||
          components.find(function (item) { return item.label === saved.label; });
        if (!component) return;
        if (saved.shape) component.shape = saved.shape;
        component.calibration = saved.calibration;
        var storedConfig = (savedFitSpec.components || []).find(function (item) { return item.id === saved.id; }) || {};
        ["center", "fwhm", "height", "eta", "alpha", "beta", "gauss_fwhm"].forEach(function (key) {
          if (storedConfig[key] && typeof storedConfig[key] === "object") {
            component[key + "_fixed"] = storedConfig[key].fixed === true;
            if (storedConfig[key].bounds) component[key + "_bounds"] = storedConfig[key].bounds.slice();
          }
        });
        ["center", "fwhm", "height", "eta", "alpha", "beta", "gauss_fwhm"].forEach(function (key) {
          if (isFinite(Number(saved[key]))) component[key] = Number(saved[key]);
        });
      });
      if (Array.isArray(savedFitSpec.rule_cards)) {
        ruleCards = savedFitSpec.rule_cards.map(function (item) {
          var target = components.find(function (component) {
            return component.id === item.target;
          }) || components.find(function (component) {
            return component.label === item.target_label;
          });
          return { targetId: target && target.id || item.target,
            origin: item.origin, sources: item.sources || [],
            note: item.note || "", expressions: item.expressions || {},
            active: item.active === true, decision: item.decision || null };
        });
      }
      draw();
      var storedQuality = chart.fit.result && chart.fit.result.quality;
      if (storedQuality) {
        var storedTable = node("table", { className: "peak-fit-results" });
        var storedBody = node("tbody");
        (chart.fit.components || []).forEach(function (item) {
          storedBody.appendChild(node("tr", {}, [
            node("td", { text: item.label }),
            node("td", { text: Number(item.center).toFixed(2) }),
            node("td", { text: Number(item.fwhm).toFixed(2) }),
            node("td", { text: Number(item.area_percent).toFixed(2) }),
            node("td", { text: item.signal_to_noise == null ? "—" :
              Number(item.signal_to_noise).toFixed(2) + (item.signal_to_noise < 3 ? " · 低于 3：可能无法与噪声区分（经验阈值）" : "") }),
            node("td", { text: boundsText(reportedBounds(item)) })
          ]));
        });
        storedTable.appendChild(storedBody);
        var storedTableWrap = node("div", { className: "peak-fit-results-wrap" }, [storedTable]);
        stats.replaceChildren(node("div", { text: "区域 SNR " +
          Number(storedQuality.regionSNR).toFixed(2) + " · σ " +
          Number(storedQuality.sigma).toPrecision(3) + " · R² " +
          Number(chart.fit.result.r_squared).toFixed(5) + " · χ²ᵣ " +
          Number(chart.fit.result.reduced_chi2).toPrecision(4) + " · 迭代 " +
          "nfev " + Number(chart.fit.result.nfev || chart.fit.result.iterations || 0) + " · " +
          (chart.fit.result.converged ? "已收敛" : "未收敛"),
          title: "σ = 1.4826 × MAD(原始 y 的二阶差分) / √6" }), storedTableWrap);
        renderRelationConflicts(chart.fit.result);
      }
    }
    if (options.prepareOnly) return {
      prepare: function (correction) {
        if (!suggested || suggested.guidance_only || !components.length) {
          return Promise.reject(new Error("没有可自动拟合的参考模板"));
        }
        if (correction) {
          preparedCorrection = Object.assign({}, correction, { apply_to_siblings: false });
          applyTemplate();
        }
        if (options.window) {
          windowInputs[0].value = options.window[0]; windowInputs[1].value = options.window[1];
        }
        return performFit().then(function (fitted) {
          if (!fitted) throw new Error(status.textContent || "拟合失败");
          if (fitted.quality.regionSNR < REPORT_MIN_SNR) throw new Error("信号不足（区域 SNR < 3，经验阈值）");
          var spec = fitSpec();
          if (spec.charge_correction) spec.charge_correction.apply_to_siblings = false;
          fitted.charge_correction = spec.charge_correction;
          return { chartEl: chartEl, table: table, region: region, spec: spec,
            result: fitted, components: components };
        });
      }, operations: batchWriteOperations,
      correctionOperations: function (correction) { return chargeChartOperations(chartEl, correction); }
    };
    if (technique === "xps") loadCalibrations();
    if (technique === "xps") {
      metadataReady = Promise.all([metadataReady, loadUserTemplates().then(function (records) {
        addUserTemplates(records);
        if (savedFitSpec && savedFitSpec.user_template) {
          templateSelect.value = "user:" + savedFitSpec.user_template;
          if (templateSelect.value) {
            applyTemplate();
            components.forEach(function (c) {
              var stored = (chart.fit.components || []).find(function (item) { return item.id === c.id; });
              var cfg = (savedFitSpec.components || []).find(function (item) { return item.id === c.id; });
              ["center", "fwhm", "height", "eta", "alpha", "beta", "gauss_fwhm"].forEach(function (key) {
                if (stored && stored[key] != null) c[key] = stored[key];
                if (cfg && cfg[key]) c[key + "_fixed"] = cfg[key].fixed === true;
              });
            });
            draw();
          }
        }
        if (!savedFitSpec && !options.templateId && templateSelect.value.indexOf("user:") !== 0) {
          return recommendTemplate(region, confirmedElements, Object.assign(rawSpectrum(chartEl), {
            correction: currentCorrection || undefined })).then(function (recommendation) {
            elementRecommendation.textContent = recommendation.reason;
            if (preserveManualModel || history.length > 1) {
              elementRecommendation.textContent += "。已保留当前编辑，未自动套用推荐模板。";
              return;
            }
            if (recommendation.templateId && templateSelect.value === (suggested && suggested.id)) {
              templateSelect.value = recommendation.templateId;
              suggested = templates.find(function (item) { return item.id === recommendation.templateId; });
              applyTemplate();
            }
          });
        }
      }).catch(function (err) { status.textContent = err.message; })]);
    }
    if (!global.Ui || typeof global.Ui.modal !== "function") throw new Error("Ui.modal 不可用");
    var modalResult = global.Ui.modal({
      title: "分峰拟合 · " + (region || chartEl.name || technique.toUpperCase()),
      className: "ui-modal-wide peak-fit-modal",
      body: body,
      actions: [
        { label: "保存为我的模板", onClick: function () { saveUserTemplate(); return false; } },
        { label: "保存为峰形标定", onClick: function () { saveCalibration(); return false; } },
        { label: "导出结果表", onClick: function () { downloadCsv(); return false; } },
        { label: "重新拟合", onClick: function () { return performFit().then(function () { return false; }); } },
        { label: "确认并写入图表", primary: true, onClick: function () { return writeFit(); } }
      ]
    });
    setTimeout(syncExpressionValidity, 0);
    historyReady = true; recordModel(false);
    return modalResult;
  }

  async function prepareSource(charts, settings) {
    settings = settings || {};
    var confirmed = settings.confirmedElements == null ? elementRecord(charts).confirmed : settings.confirmedElements;
    var entries = [], unfitted = [], correction = null, referenceError = "";
    try {
      if ((!settings.reference || settings.reference.type === "c1s") && confirmed && !confirmed.includes("C")) {
        throw new Error("元素未确认：C（可在元素核验中勾选后重新运行）");
      }
      correction = resolveChargeReference(charts, settings.reference);
    } catch (err) { referenceError = err.message; }
    for (var el of charts) {
      var region = chartRegion(el), element = xpsRegionElement(region), controller;
      if (settings.progress) settings.progress.textContent = "正在拟合 " + region + "…";
      try {
        controller = open(el.id, { chartEl: el, prepareOnly: true, userTemplates: settings.userTemplates || [],
          confirmedElements: confirmed, templateId: (settings.recommendations || {})[normalizeXpsRegion(region)] &&
            settings.recommendations[normalizeXpsRegion(region)].templateId });
        if (isSurvey(el)) throw new Error("全谱用于元素核验，请选窄谱进行分峰");
        if (confirmed && element && !confirmed.includes(element)) throw new Error("元素未确认：" + element + "（可在元素核验中勾选后重新运行）");
        if (referenceError) throw new Error(referenceError);
        var recommendation = (settings.recommendations || {})[normalizeXpsRegion(region)];
        if (!recommendation) {
          var user = (settings.userTemplates || []).find(function (t) { return t.default && normalizeXpsRegion(t.region) === normalizeXpsRegion(region); });
          recommendation = user ? { templateId: "user:" + user.id, reason: "使用该区域默认用户模板", candidates: [] } :
            await recommendTemplate(region, confirmed || [], Object.assign(rawSpectrum(el), { correction: correction }));
          controller = open(el.id, { chartEl: el, prepareOnly: true, userTemplates: settings.userTemplates || [],
            confirmedElements: confirmed, templateId: recommendation.templateId });
        }
        var item = await controller.prepare(correction);
        item.spec.template_recommendation = recommendation;
        item.controller = controller;
        entries.push(item);
      } catch (err) { unfitted.push({ chartEl: el, region: region, reason: err.message, controller: controller }); }
    }
    return { entries: entries, unfitted: unfitted, correction: correction };
  }
  function report(chartId, userTemplates, settings) {
    settings = settings || {};
    if (!Array.isArray(userTemplates)) return loadUserTemplates().then(function (items) { return report(chartId, items, settings); });
    var app = global.App, selected = global.FigDoc.get(app.doc, chartId);
    var hash = selected && sourceHash(selected);
    if (!hash) throw new Error("一键 XPS 报告需要同一导入文件的来源 SHA-256");
    var sourceCharts = app.doc.elements.filter(function (el) {
      if (!el || el.type !== "chart" || !el.chart || sourceHash(el) !== hash ||
          String((el.chart.characterization || {}).technique).toLowerCase() !== "xps") return false;
      return true;
    });
    var body = node("div", { "data-testid": "xps-report-summary" });
    var progress = node("div", { text: "正在准备同源窄谱…", "aria-live": "polite" });
    body.appendChild(progress);
    var entries = [], unfitted = [], correction = null;
    global.Ui.modal({ title: "一键 XPS 报告", className: "ui-modal-wide peak-fit-modal", body: body,
      actions: [{ label: "关闭", onClick: function () { return true; } }] });
    var referencePicker = chargeReferencePicker(sourceCharts, "xps-report", settings.reference);
    var rerun = node("button", { type: "button", className: "ui-btn", text: "按所选基准重新运行",
      "data-testid": "xps-report-rerun" });
    rerun.disabled = true;
    rerun.addEventListener("click", function () {
      try { report(chartId, userTemplates, { reference: referencePicker.read() }).catch(function (err) { progress.textContent = err.message; }); }
      catch (err) { progress.textContent = err.message; }
    });
    body.append(referencePicker.element, rerun);
    return prepareSource(sourceCharts, { userTemplates: userTemplates, reference: settings.reference,
      progress: progress }).then(function (prepared) {
      entries = prepared.entries; unfitted = prepared.unfitted; correction = prepared.correction;
      var operations = [];
      entries.forEach(function (item) { operations = operations.concat(item.controller.operations(item)); });
      if (correction) unfitted.forEach(function (item) {
        if (item.controller) operations = operations.concat(item.controller.correctionOperations(correction));
      });
      if (!operations.length) return;
      var validation = global.FigOps.validateAll(operations, app.doc);
      if (!validation.ok) throw new Error(validation.errors.join("；"));
      return Promise.resolve(app.commit(operations, { label: "一键 XPS 报告", source: "user" })).then(function (saved) {
        if (!saved || !saved.applied) throw new Error("报告拟合结果未写入");
      });
    }).then(function () {
      progress.textContent = "已拟合 " + entries.length + " 个区域；Δ=" +
        (correction ? Number(correction.shift).toFixed(4) : "未校正（缺少可用的 C 1s 基准）") + " eV；一次撤销可还原全部写入。";
      var info = selected.chart.data.source_info || {}, elements = info.elements || {};
      var automatic = elements.auto || elements.detected || [];
      body.appendChild(node("div", { text: "元素（自动）：" + automatic.map(function (item) {
        return typeof item === "string" ? item : item.symbol || item.element;
      }).join("、") + "；元素（确认）：" + (elements.confirmed || []).join("、") }));
      entries.forEach(function (item) {
        var table = node("table", { className: "peak-fit-results" });
        table.appendChild(node("caption", { text: item.region + " · R²=" + item.result.r_squared.toFixed(5) +
          " · 模板来源：" + (item.spec.user_template ? "我的模板 " + item.spec.user_template : "推荐模板 " + item.spec.template_id) +
          " · 推荐理由：" + (item.spec.template_recommendation || {}).reason +
          " · " + (item.result.converged ? "已收敛" : "未收敛") + " · 区域 SNR=" + item.result.quality.regionSNR.toFixed(2) }));
        var head = node("tr");
        ["组分", "峰形", "中心 eV", "FWHM", "面积 %", "S/N", "质量提示"].forEach(function (text) {
          head.appendChild(node("th", { text: text }));
        });
        table.appendChild(node("thead", {}, [head]));
        var rows = node("tbody");
        item.result.components.forEach(function (c) {
          var snr = item.result.quality.sigma ? c.height / item.result.quality.sigma : null;
          var row = node("tr");
          [c.label, c.shape, c.center.toFixed(3), c.fwhm.toFixed(3), c.area_percent.toFixed(2),
            snr == null ? "—" : snr.toFixed(2), (snr != null && snr < 3 ? "低信噪比；" : "") +
            [boundsText(c.bounds_hit || []), componentConflicts(item.result, c)].filter(Boolean).join("；")
          ].forEach(function (text) { row.appendChild(node("td", { text: text })); });
          rows.appendChild(row);
        });
        table.appendChild(rows); body.appendChild(table);
        (item.result.correlations || []).forEach(function (pair) {
          body.appendChild(node("div", { text: "无法独立确定：" + pair.a + " ↔ " + pair.b + " (r=" + pair.r.toFixed(2) + ")" }));
        });
      });
      unfitted.forEach(function (item) { body.appendChild(node("div", {
        "data-testid": "xps-report-unfitted", text: item.region + "：未拟合（" + item.reason + "）" })); });
      var csv = node("button", { className: "ui-btn", type: "button", text: "导出合并 CSV", "data-testid": "xps-report-csv" });
      csv.addEventListener("click", function () { downloadText(resultsCsv(entries), "xps-report.csv", "text/csv;charset=utf-8"); });
      var txt = node("button", { className: "ui-btn", type: "button", text: "下载方法段落 .txt", "data-testid": "xps-report-methods" });
      txt.addEventListener("click", function () { downloadText(methodsText(entries), "xps-report-methods.txt"); });
      body.append(csv, txt);
      body.setAttribute("data-complete", "true");
      rerun.disabled = false;
      return { entries: entries, unfitted: unfitted, correction: correction };
    }).catch(function (err) { progress.textContent = "报告失败：" + err.message; body.setAttribute("data-error", "true"); throw err; });
  }

  function seriesSources(doc) {
    var sources = [];
    (doc.elements || []).forEach(function (el) {
      if (!el || !el.chart || String((el.chart.characterization || {}).technique).toLowerCase() !== "xps" || !/^[0-9a-f]{64}$/.test(sourceHash(el))) return;
      var info = el.chart.data.source_info || {}, hash = sourceHash(el), batch = info.import_batch_id || "";
      var key = hash + ":" + batch;
      var source = sources.find(function (item) { return item.key === key; });
      if (!source) {
        source = { key: key, hash: hash, batch: batch, name: info.file_name || el.name || hash, charts: [] };
        sources.push(source);
      }
      source.charts.push(el);
    });
    return sources.sort(function (a, b) { return a.hash.localeCompare(b.hash); });
  }
  function confirmSourceElements(source, confirmed) {
    var record = JSON.parse(JSON.stringify(elementRecord(source.charts))), automatic = automaticElements(record);
    record.schema = "xps-elements/1"; record.confirmed = confirmed;
    record.added = confirmed.filter(function (symbol) { return !automatic.includes(symbol); });
    record.removed = automatic.filter(function (symbol) { return !confirmed.includes(symbol); });
    var elements = global.FigPresets.xpsElementLines().elements;
    record.categories = {};
    confirmed.forEach(function (symbol) { if (elements[symbol]) record.categories[symbol] = elements[symbol].category; });
    source.charts = source.charts.map(function (el) {
      var copy = JSON.parse(JSON.stringify(el)), info = copy.chart.data.source_info || {};
      info.elements = JSON.parse(JSON.stringify(record));
      if (info.provenance) info.provenance.elements = JSON.parse(JSON.stringify(record));
      copy.chart.data.source_info = info; return copy;
    });
  }
  async function seriesRecommendations(sources, userTemplates, progress) {
    var regions = Array.from(new Set(sources.flatMap(function (source) {
      return source.charts.filter(function (el) { return !isSurvey(el); }).map(function (el) { return normalizeXpsRegion(chartRegion(el)); });
    }))), recommendations = {};
    for (var region of regions) {
      progress.textContent = "正在比较 " + region + " 系列共同模板…";
      var spectra = [], confirmed = [];
      sources.forEach(function (source) {
        (elementRecord(source.charts).confirmed || []).forEach(function (symbol) { if (!confirmed.includes(symbol)) confirmed.push(symbol); });
        var chart = source.charts.find(function (el) { return normalizeXpsRegion(chartRegion(el)) === region; });
        var own = elementRecord(source.charts).confirmed || [], element = chart && xpsRegionElement(chartRegion(chart));
        if (!chart || element && !own.includes(element)) return;
        try { spectra.push(Object.assign(rawSpectrum(chart), { correction: resolveChargeReference(source.charts, source.reference), confirmedElements: own })); }
        catch (_) { /* This file's missing reference is reported by prepareSource. */ }
      });
      var user = userTemplates.find(function (t) { return t.default && normalizeXpsRegion(t.region) === region; });
      if (user) {
        recommendations[region] = { templateId: "user:" + user.id, reason: "系列同一区域统一使用默认用户模板", candidates: [] };
        continue;
      }
      if (!spectra.length) continue;
      var choices = [];
      // Element rules decide the family; optional components use each file's confirmation.
      var common = await recommendTemplate(region, confirmed, spectra[0]);
      if (!common.candidates.length) choices = [common];
      else for (var spectrum of spectra) {
        choices.push(spectrum === spectra[0] && confirmed.length === spectrum.confirmedElements.length ? common :
          await recommendTemplate(region, spectrum.confirmedElements, spectrum));
      }
      var recommendation = choices[0];
      if (recommendation.candidates.length) {
        var sums = recommendation.candidates.map(function (candidate) {
          return { id: candidate.id, bic: choices.reduce(function (sum, choice) {
            return sum + choice.candidates.find(function (c) { return c.id === candidate.id; }).bic;
          }, 0), k: choices.reduce(function (sum, choice) {
            return sum + choice.candidates.find(function (c) { return c.id === candidate.id; }).k;
          }, 0) };
        });
        var carbon = sums[0], merged = sums[1];
        recommendation = { templateId: carbon.bic < merged.bic - TEMPLATE_BIC_DELTA ? carbon.id : merged.id,
          candidates: sums, reason: "按所有文件 BIC 之和选择共同模板：碳载金属=" + carbon.bic.toFixed(2) +
            "、合并主峰=" + merged.bic.toFixed(2) + "；差 ≤10 时选合并主峰（经验默认值）" };
      }
      recommendation.reason += "；同一区域对所有文件使用同一模板以保证可比";
      recommendations[region] = recommendation;
    }
    return recommendations;
  }
  function canonicalizeSeriesComponents(items) {
    var labels = Array.from(new Set(items.flatMap(function (item) { return item.spec.components.map(function (c) { return c.label; }); })));
    items.forEach(function (item) {
      var ids = {};
      item.spec.components.forEach(function (c) { ids[c.id] = "series-p" + (labels.indexOf(c.label) + 1); });
      function mapped(value) { return ids[value] || value; }
      [item.spec.components, item.components, item.result.components].forEach(function (components) {
        components.forEach(function (c) { c.id = mapped(c.id); });
      });
      (item.spec.constraints || []).forEach(function (c) { c.component = mapped(c.component); c.reference = mapped(c.reference); });
      (item.spec.expressions || []).forEach(function (c) { c.component = mapped(c.component); });
      (item.spec.rule_cards || []).forEach(function (c) { c.target = mapped(c.target); });
      (item.result.relation_conflicts || []).forEach(function (c) { c.component = mapped(c.component); c.reference = mapped(c.reference); });
    });
  }
  function pooledIndependentQuality(items) {
    var n = 0, rss = 0, k = 0;
    items.forEach(function (item) {
      n += item.result.residual.length; k += item.result.n_free;
      item.result.residual.forEach(function (r) { rss += r * r; });
    });
    return { bic: n * Math.log(Math.max(BIC_RSS_FLOOR, rss / n)) + k * Math.log(n), n_free: k,
      converged: items.every(function (item) { return item.result.converged; }) };
  }
  async function requestSeriesJoint(items, exceptions, uncertainty) {
    var spec = JSON.parse(JSON.stringify(items[0].spec));
    spec.charge_correction = null; spec.uncertainty = uncertainty || null;
    var datasets = items.map(function (item) {
      var local = JSON.parse(JSON.stringify(item.spec)); local.charge_correction = null; local.uncertainty = null;
      return { id: item.chartEl.id, x: item.result.x, y: item.result.data, spec: local };
    });
    var body = { datasets: datasets, spec: spec };
    if (exceptions != null) body.offset_exceptions = exceptions;
    if (uncertainty) { delete body.offset_exceptions; body.shared = { offset_exceptions: exceptions || [] }; }
    var response = await fetch(uncertainty ? "/api/fit/peaks-global" : "/api/fit/peaks-series", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    var payload = await response.json();
    if (!payload.ok) throw new Error(payload.error || "系列联合比较失败");
    var joint = payload.result;
    joint.items = items.map(function (item) {
      var copy = Object.assign({}, item, { spec: JSON.parse(JSON.stringify(item.spec)), result: joint.results[item.chartEl.id] });
      copy.spec.fit_mode = "global"; copy.spec.shared = joint.shared.settings; copy.spec.shared_result = joint.shared;
      copy.result.charge_correction = copy.spec.charge_correction;
      copy.result.quality = item.result.quality;
      return copy;
    });
    return joint;
  }
  function seriesReport(chartId) {
    var app = global.App, sources = seriesSources(app.doc), selected = sources.find(function (source) {
      return source.charts.some(function (el) { return el.id === chartId; });
    });
    if (!selected) throw new Error("XPS 系列报告需要来源 SHA-256");
    var body = node("div", { "data-testid": "xps-series-dialog" });
    var progress = node("div", { role: "status", "data-testid": "xps-series-status" });
    body.appendChild(node("p", { text: "按来源 SHA-256 分组；默认选择同次导入的文件，重复导入按各次记录列出。确认元素和各文件基准后计算，汇总确认前不写入。" }));
    var table = node("table", { className: "peak-fit-results", "data-testid": "xps-series-elements" });
    table.appendChild(node("thead", {}, [node("tr", {}, ["选择 / 文件 / SHA-256", "自动检出", "已确认（可统一修改）", "荷电基准"].map(function (text) {
      return node("th", { text: text });
    }))]));
    var rows = node("tbody"), choices = sources.map(function (source, index) {
      var record = elementRecord(source.charts), check = node("input", { type: "checkbox", "data-testid": "xps-series-file" });
      check.checked = source === selected || !!selected.batch && source.batch === selected.batch;
      var confirmed = node("input", { type: "text", value: (record.confirmed || automaticElements(record)).join(", "),
        "data-testid": "xps-series-confirmed", "aria-label": source.name + " 确认元素" });
      var picker = chargeReferencePicker(source.charts, "xps-series-" + index);
      var row = node("tr", { "data-source-key": source.key }, [
        node("td", {}, [field(source.name + " · 导入记录 " + (index + 1), check),
          node("small", { text: "SHA-256 " + source.hash, style: "overflow-wrap:anywhere" })]),
        node("td", { text: automaticElements(record).join("、") || "无自动记录" }), node("td", {}, [confirmed]), node("td", {}, [picker.element])]);
      rows.appendChild(row);
      return { source: source, check: check, confirmed: confirmed, picker: picker };
    });
    table.appendChild(rows); body.append(table, progress);
    return global.Ui.modal({ title: "XPS 系列报告…", className: "ui-modal-wide peak-fit-modal", body: body,
      actions: [{ label: "取消" }, { label: "核验并计算系列报告", primary: true, onClick: async function () {
        try {
          var chosen = choices.filter(function (choice) { return choice.check.checked; });
          if (chosen.length < 2) throw new Error("请至少选择两个文件记录");
          var elementTable = global.FigPresets.xpsElementLines().elements;
          var prepared = chosen.map(function (choice) {
            var confirmed = Array.from(new Set(choice.confirmed.value.split(/[\s,，、;；]+/).filter(Boolean)));
            var unknown = confirmed.filter(function (symbol) { return !elementTable[symbol]; });
            if (unknown.length) throw new Error("未知元素符号：" + unknown.join("、"));
            var source = Object.assign({}, choice.source, { reference: choice.picker.read() });
            confirmSourceElements(source, confirmed); return source;
          });
          progress.textContent = "正在计算；Monte Carlo 默认关闭…";
          var userTemplates = await loadUserTemplates();
          var recommendations = await seriesRecommendations(prepared, userTemplates, progress);
          var entries = [], unfitted = [], corrections = [];
          for (var source of prepared) {
            var result = await prepareSource(source.charts, { confirmedElements: elementRecord(source.charts).confirmed,
              reference: source.reference, recommendations: recommendations, userTemplates: userTemplates, progress: progress });
            result.entries.forEach(function (item) { item.sourceKey = source.key; });
            entries = entries.concat(result.entries); unfitted = unfitted.concat(result.unfitted);
            corrections.push({ source: source, correction: result.correction });
          }
          if (!entries.length) throw new Error("无可拟合区域：" + unfitted.map(function (u) { return u.region + "：" + u.reason; }).join("；"));
          var regions = [];
          for (var region of Array.from(new Set(entries.map(function (item) { return normalizeXpsRegion(item.region); })))) {
            var items = entries.filter(function (item) { return normalizeXpsRegion(item.region) === region; });
            canonicalizeSeriesComponents(items);
            var group = { region: region, items: items, independent: pooledIndependentQuality(items), joint: null };
            if (new Set(items.map(function (item) { return item.sourceKey; })).size >= 2) {
              progress.textContent = "正在比较 " + region + " 联合 BIC 与峰位例外…";
              try { group.joint = await requestSeriesJoint(items); }
              catch (err) { group.error = err.message; }
            }
            regions.push(group);
          }
          openSeriesSummary(regions, unfitted, corrections);
          return true;
        } catch (err) { progress.textContent = "系列报告失败：" + err.message; return false; }
      } }] });
  }
  function openSeriesSummary(regions, unfitted, corrections) {
    var app = global.App, written = false, writtenEntries = [];
    var body = node("div", { "data-testid": "xps-series-summary", "data-complete": "true" });
    var progress = node("div", { role: "status", "data-testid": "xps-series-status", text: "候选已计算，尚未写入；Monte Carlo 默认未运行。" });
    var outputMode = node("select", { "data-testid": "xps-series-result-mode" }, [
      node("option", { value: "recommended", text: "选定结果：推荐联合（单文件区域使用独立）" }),
      node("option", { value: "independent", text: "选定结果：独立" })]);
    var tables = node("div"), controls = node("div");
    function selectedEntries(mode) {
      return regions.flatMap(function (group) { return mode !== "independent" && group.joint ? group.joint.items : group.items; });
    }
    function render() {
      tables.replaceChildren();
      corrections.forEach(function (item) {
        tables.appendChild(node("p", { text: item.source.name + " · 自动检出：" + automaticElements(elementRecord(item.source.charts)).join("、") +
          "；已确认：" + elementRecord(item.source.charts).confirmed.join("、") + "；" +
          (item.correction ? item.correction.reference_component + "，Δ=" + Number(item.correction.shift).toFixed(4) + " eV" : "未校正（基准不可用）") }));
      });
      regions.forEach(function (group) {
        var check = group.mcCheck || node("input", { type: "checkbox", "data-testid": "xps-series-mc-region" });
        check.checked = group.mcCheck ? check.checked : true; group.mcCheck = check;
        var section = node("section", { "data-region": group.region });
        section.append(field(group.region + "（选择以估计误差）", check), node("p", { text: group.items[0].spec.template_recommendation.reason }));
        var table = node("table", { className: "peak-fit-results", "data-testid": "xps-series-bic" });
        table.appendChild(node("thead", {}, [node("tr", {}, ["模型", "offset_exceptions", "BIC", "自由参数 k"].map(function (text) { return node("th", { text: text }); }))]));
        var rows = node("tbody");
        function row(name, exceptions, quality) { rows.appendChild(node("tr", {}, [name + (quality.converged === false ? "（未收敛）" : ""), (exceptions || []).join(", ") || "无", Number(quality.bic).toFixed(2), quality.n_free]
          .map(function (text) { return node("td", { text: text }); }))); }
        group.items.forEach(function (item) { row("独立：" + item.chartEl.name + " [" + item.chartEl.id + "]", [], item.result); });
        row("独立（合并似然）", [], group.independent);
        if (group.joint) {
          (group.joint.series_candidates || []).forEach(function (candidate) { row(candidate.offset_exceptions.length ? "联合候选" : "联合：全部共享", candidate.offset_exceptions, candidate); });
          row("推荐联合设置", group.joint.shared.offset_exceptions, group.joint.quality);
          section.appendChild(node("p", { "data-testid": "xps-series-reason", text: group.joint.series_selection.reason +
            "；推荐例外：" + (group.joint.shared.offset_exceptions.join("、") || "无") +
            "；独立与联合 BIC 差=" + (group.independent.bic - group.joint.quality.bic).toFixed(2) + "（正数支持联合，负数支持独立，可自行选择）" }));
          var exceptions = node("input", { type: "text", value: group.joint.shared.offset_exceptions.join(", "), "data-testid": "xps-series-exceptions" });
          var labels = group.joint.shared.component_labels;
          section.appendChild(node("small", { text: "组分 id：" + Object.keys(labels).map(function (id) { return id + "=" + labels[id]; }).join("；") }));
          var recalculate = node("button", { type: "button", className: "ui-btn", text: "按手动例外重算", "data-testid": "xps-series-recalculate" });
          recalculate.disabled = written;
          recalculate.addEventListener("click", async function () {
            recalculate.disabled = true; setBusy(true);
            try {
              group.joint = await requestSeriesJoint(group.items, exceptions.value.split(/[\s,，、;；]+/).filter(Boolean));
              render(); progress.textContent = "已按手动例外重算，尚未写入";
            } catch (err) { progress.textContent = err.message; }
            finally { setBusy(false); recalculate.disabled = written; }
          });
          section.append(field("峰位例外（id 或标签）", exceptions), recalculate);
        } else section.appendChild(node("p", { text: group.error ? "联合比较失败，保留独立结果：" + group.error : "仅一个文件含此区域，使用独立结果" }));
        table.appendChild(rows); section.appendChild(table); tables.appendChild(section);
      });
      unfitted.forEach(function (item) { tables.appendChild(node("p", { "data-testid": "xps-series-unfitted", text: (item.chartEl.name || item.chartEl.id) + "：未拟合（" + item.reason + "）" })); });
    }
    function setBusy(busy) {
      controls.querySelectorAll("button").forEach(function (button) { button.disabled = busy || written && button.dataset.write === "true"; });
      figures.disabled = busy || !written || !(global.XpsFigures && global.XpsFigures.build);
      mc.disabled = busy || written;
      tables.querySelectorAll('[data-testid="xps-series-recalculate"]').forEach(function (button) { button.disabled = busy || written; });
    }
    async function write(mode) {
      if (written) return;
      setBusy(true);
      try {
        var entries = selectedEntries(mode), operations = [];
        entries.forEach(function (item) {
          var group = regions.find(function (g) { return g.items.some(function (i) { return i.chartEl.id === item.chartEl.id; }); });
          item.spec.series_comparison = { independent_bic: group.independent.bic,
            joint_bic: group.joint && group.joint.quality.bic, selection: group.joint && group.joint.series_selection,
            candidates: group.joint && group.joint.series_candidates };
          operations = operations.concat(item.controller.operations(item));
        });
        corrections.forEach(function (source) {
          source.source.charts.forEach(function (el) {
            if (entries.some(function (item) { return item.chartEl.id === el.id; })) return;
            var unfit = unfitted.find(function (item) { return item.chartEl.id === el.id; });
            if (source.correction && unfit && unfit.controller) operations = operations.concat(unfit.controller.correctionOperations(source.correction));
            else {
              var info = el.chart.data.source_info;
              operations.push({ op: "set_chart_data", targets: [el.id], data: el.chart.data.inline,
                approved: true, source_ref: info.locator || info.uri || info.path || info.file_name || "xps-series:" + el.id,
                version: "peak-fit/1", source_info: info, raw_source_sha256: sourceHash(el) });
            }
          });
        });
        var validation = global.FigOps.validateAll(operations, app.doc);
        if (!validation.ok) throw new Error(validation.errors.join("；"));
        var saved = await app.commit(operations, { label: mode === "independent" ? "XPS 系列报告：独立结果" : "XPS 系列报告：推荐联合结果", source: "user" });
        if (!saved || !saved.applied) throw new Error("系列结果未写入");
        written = true; writtenEntries = entries;
        progress.textContent = "已写入 " + entries.length + " 张拟合图及全部元素核验和荷电基准；一次撤销还原全部。";
      } catch (err) { progress.textContent = "写入失败：" + err.message; }
      finally { setBusy(false); }
    }
    var independent = node("button", { type: "button", className: "ui-btn", text: "写入独立结果", "data-write": "true", "data-testid": "xps-series-write-independent" });
    var recommended = node("button", { type: "button", className: "ui-btn", text: "写入推荐联合结果", "data-write": "true", "data-testid": "xps-series-write-recommended" });
    independent.addEventListener("click", function () { write("independent"); });
    recommended.addEventListener("click", function () { write("recommended"); });
    var csv = node("button", { type: "button", className: "ui-btn", text: "导出合并 CSV", "data-testid": "xps-series-csv" });
    csv.addEventListener("click", function () { downloadText(resultsCsv(written ? writtenEntries : selectedEntries(outputMode.value)), "xps-series.csv", "text/csv;charset=utf-8"); });
    var txt = node("button", { type: "button", className: "ui-btn", text: "下载方法段落 .txt", "data-testid": "xps-series-methods" });
    txt.addEventListener("click", function () { downloadText(methodsText(written ? writtenEntries : selectedEntries(outputMode.value)), "xps-series-methods.txt"); });
    var figures = node("button", { type: "button", className: "ui-btn", text: "生成投稿组图", "data-testid": "xps-series-figures" });
    var figureNote = node("span", { text: global.XpsFigures && global.XpsFigures.build ? "写入结果后可生成投稿组图" : "投稿组图模块未加载" });
    figures.addEventListener("click", async function () {
      if (global.XpsFigures && global.XpsFigures.build) {
        figures.disabled = true;
        try {
          var result = await global.XpsFigures.build({ chartIds: writtenEntries.map(function (item) { return item.chartEl.id; }), residual: false, includeSurvey: true });
          figureNote.textContent = "已生成 " + result.figures.length + " 张投稿组图";
        } catch (err) { figureNote.textContent = err.message; }
        finally { setBusy(false); }
      }
    });
    var mc = node("button", { type: "button", className: "ui-btn", text: "对选定结果估计误差（Monte Carlo）", "data-testid": "xps-series-mc" });
    mc.addEventListener("click", async function () {
      setBusy(true); progress.textContent = "正在估计所选区域误差，完成后可写入…";
      try {
        for (var group of regions.filter(function (g) { return g.mcCheck.checked; })) {
          if (outputMode.value !== "independent" && group.joint) {
            var previous = group.joint;
            group.joint = await requestSeriesJoint(group.items, previous.shared.offset_exceptions, { monte_carlo: 50 });
            group.joint.series_candidates = previous.series_candidates; group.joint.series_selection = previous.series_selection;
          } else for (var item of group.items) {
            var spec = JSON.parse(JSON.stringify(item.spec)); spec.charge_correction = null; spec.uncertainty = { monte_carlo: 50 };
            var response = await fetch("/api/fit/peaks", { method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ x: item.result.x, y: item.result.data, spec: spec }) });
            var payload = await response.json(); if (!payload.ok) throw new Error(payload.error);
            payload.result.quality = item.result.quality; item.result = payload.result;
            item.result.charge_correction = item.spec.charge_correction;
          }
        }
        render(); progress.textContent = "已完成所选区域的 Monte Carlo；实际完成与收敛数写入结果和方法段。";
      } catch (err) { progress.textContent = "误差估计失败：" + err.message; }
      finally { setBusy(false); }
    });
    controls.append(independent, recommended, csv, txt, figures, figureNote, mc);
    body.append(progress, outputMode, tables, controls); render(); setBusy(false);
    return global.Ui.modal({ title: "XPS 系列报告 · 候选比较与确认", className: "ui-modal-wide peak-fit-modal", body: body,
      actions: [{ label: "关闭" }] });
  }

  function comparisonData(charts, options) {
    if (!Array.isArray(charts) || charts.length < 2) throw new Error("至少选择两个 XPS 图表");
    options = options || {};
    function interpolate(points, x) {
      if (!isFinite(x) || x < points[0][0] || x > points[points.length - 1][0]) throw new Error("结合能不在数据范围内");
      var lo = 0, hi = points.length - 1;
      while (hi - lo > 1) { var mid = Math.floor((lo + hi) / 2); if (points[mid][0] <= x) lo = mid; else hi = mid; }
      return points[lo][1] + (points[hi][1] - points[lo][1]) * (x - points[lo][0]) / (points[hi][0] - points[lo][0]);
    }
    var factors = [], spectra = charts.map(function (el) {
      var data = chartData(el.chart);
      var points = data.x.map(function (x, i) { return [x, data.y[i]]; }).sort(function (a, b) { return a[0] - b[0]; });
      if (points.some(function (p, i) { return i && p[0] <= points[i - 1][0]; })) throw new Error("比较要求各图结合能无重复点");
      var factor = 1, normalization = options.normalization || "none";
      if (normalization === "max") {
        var range = options.range || [], selected = points.filter(function (p) { return p[0] >= range[0] && p[0] <= range[1]; });
        if (range.length !== 2 || !selected.length) throw new Error("归一化区间内没有数据点");
        factor = Math.max.apply(null, selected.map(function (p) { return p[1]; }));
      } else if (normalization === "component") {
        var component = ((el.chart.fit || {}).components || []).find(function (c) { return c.label === options.component; });
        if (!component) throw new Error("所有图表都需要同名拟合组分");
        factor = component.area;
      } else if (normalization === "intensity") factor = interpolate(points, Number(options.energy));
      else if (normalization !== "none") throw new Error("未知归一化方法");
      if (!isFinite(factor) || factor <= 0) throw new Error("归一化因子必须大于零");
      factors.push(factor);
      return points.map(function (p) { return [p[0], p[1] / factor]; });
    });
    var rows = [], grids = [], baseline = Math.max(0, charts.findIndex(function (el) { return el.id === options.baseline; }));
    function label(index) { return (charts[index].name || "XPS") + " [" + (index + 1) + "]"; }
    spectra.forEach(function (points, index) {
      if (options.mode !== "difference") {
        points.forEach(function (p) { rows.push([p[0], p[1] + index * Number(options.offset || 0), label(index)]); });
        return;
      }
      if (index === baseline) return;
      var base = spectra[baseline], lo = Math.max(points[0][0], base[0][0]);
      var hi = Math.min(points[points.length - 1][0], base[base.length - 1][0]);
      if (hi <= lo) throw new Error("差谱需要重叠的结合能区间");
      function minStep(values) { return Math.min.apply(null, values.slice(1).map(function (p, i) { return p[0] - values[i][0]; })); }
      var step = Math.min(minStep(points), minStep(base));
      var count = Math.floor((hi - lo) / step + 1e-8) + 1;
      grids.push({ source: charts[index].id, baseline: charts[baseline].id, range: [lo, hi], step: step });
      for (var i = 0; i < count; i++) {
        var x = Math.min(hi, lo + i * step);
        rows.push([x, interpolate(points, x) - interpolate(base, x), label(index) + " − " + label(baseline)]);
      }
      rows.push([lo, 0, "零线"], [hi, 0, "零线"]);
    });
    return { columns: ["Binding Energy (eV)", "Intensity", "Sample"], rows: rows,
      provenance: { sources: charts.map(function (el, i) { return { chart_id: el.id, name: el.name,
        sha256: sourceHash(el), factor: factors[i], charge_correction: ((el.chart.data.source_info || {}).instrument || {}).charge_correction || null }; }),
        parameters: JSON.parse(JSON.stringify(options)), grids: grids } };
  }
  function compare(ids) {
    var app = global.App, charts = ids.map(function (id) { return global.FigDoc.get(app.doc, id); });
    if (charts.length < 2 || charts.some(function (el) {
      return !el || el.type !== "chart" || String((el.chart.characterization || {}).technique).toLowerCase() !== "xps";
    })) throw new Error("至少选择两个 XPS 图表");
    var normalization = node("select", { "data-testid": "xps-compare-normalization" });
    [["none", "无"], ["max", "区间最大值"], ["component", "拟合组分面积"], ["intensity", "指定结合能处强度"]].forEach(function (item) {
      normalization.appendChild(node("option", { value: item[0], text: item[1] }));
    });
    var common = ((charts[0].chart.fit || {}).components || []).map(function (c) { return c.label; }).filter(function (label) {
      return charts.every(function (el) { return ((el.chart.fit || {}).components || []).some(function (c) { return c.label === label; }); });
    });
    normalization.querySelector('[value="component"]').disabled = !common.length;
    var component = node("select", { "data-testid": "xps-compare-component" }, common.map(function (label) {
      return node("option", { value: label, text: label });
    }));
    var data = chartData(charts[0].chart), lo = valueInput(Math.min.apply(null, data.x)), hi = valueInput(Math.max.apply(null, data.x));
    lo.setAttribute("data-testid", "xps-compare-lo"); hi.setAttribute("data-testid", "xps-compare-hi");
    var energy = valueInput((Number(lo.value) + Number(hi.value)) / 2), offset = valueInput(0);
    energy.setAttribute("data-testid", "xps-compare-energy"); offset.setAttribute("data-testid", "xps-compare-offset");
    var mode = node("select", { "data-testid": "xps-compare-mode" }, [node("option", { value: "overlay", text: "叠加" }), node("option", { value: "difference", text: "差谱 X−A" })]);
    var baseline = node("select", { "data-testid": "xps-compare-baseline" }, charts.map(function (el) { return node("option", { value: el.id, text: el.name || el.id }); }));
    var notice = node("div", { role: "status", "data-testid": "xps-compare-status" });
    return global.Ui.modal({ title: "XPS 对比图", body: node("div", { "data-testid": "xps-compare-dialog" }, [
      node("p", { text: "使用各图已有荷电校正后的结合能轴；尚未校正的图请先完成校正。" }),
      field("归一化", normalization), field("BE 区间", node("span", {}, [lo, hi])), field("组分", component),
      field("结合能 eV", energy), field("显示", mode), field("基准 A", baseline), field("纵向偏移", offset), notice]),
      actions: [{ label: "生成对比图", primary: true, onClick: function () {
        try {
          var options = { normalization: normalization.value, range: [Number(lo.value), Number(hi.value)],
            component: component.value, energy: Number(energy.value), mode: mode.value,
            baseline: baseline.value, offset: Number(offset.value) };
          var data = comparisonData(charts, options), element = JSON.parse(JSON.stringify(charts[0]));
          element.id = global.FigDoc.uid("xps-comparison"); element.name = mode.value === "difference" ? "XPS 差谱" : "XPS 叠加对比";
          delete element.parent_id;
          element.transform = { x: 10, y: 10, w: 120, h: 90, rotation: 0 };
          element.style.panelRelative = false;
          element.chart = { chartType: "line", legend: "right", data: { inline: { columns: data.columns, rows: data.rows },
            source_info: { xps_comparison: data.provenance } },
            mapping: { x: data.columns[0], y: data.columns[1], group: data.columns[2] },
            axes: { xLabel: data.columns[0], yLabel: normalization.value === "none" ? "Intensity" : "Normalized intensity", xReverse: true },
            characterization: { technique: "XPS", x_reverse: true } };
          var ops = [{ op: "add_element", element: element }], valid = global.FigOps.validateAll(ops, app.doc);
          if (!valid.ok) throw new Error(valid.errors.join("；"));
          return Promise.resolve(app.commit(ops, { label: element.name, source: "user" })).then(function (saved) {
            if (!saved || !saved.applied) throw new Error("对比图未写入");
            return true;
          }).catch(function (err) { notice.textContent = err.message; return false; });
        } catch (err) { notice.textContent = err.message; return false; }
      } }] });
  }

  global.PeakFitting = {
    compare: compare, comparisonData: comparisonData,
    open: open, report: report, seriesReport: seriesReport, recommendTemplate: recommendTemplate,
    resolveChargeReference: resolveChargeReference, resultsCsv: resultsCsv, methodsText: methodsText,
    parseConstraintExpression: parseConstraintExpression,
    componentLetter: componentLetter
  };
})(typeof globalThis !== "undefined" ? globalThis : this);
