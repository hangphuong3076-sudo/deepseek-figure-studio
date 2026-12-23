/* Two-file preview. Only the explicit apply action may publish a document. */
(function (G) {
  "use strict";

  const h = G.Ui.h;
  const recipes = {
    her_raman: {
      title: "HER 极化曲线 + 拉曼光谱",
      left: "极化曲线", leftHint: "首列为电位 (V)，其余各列为电流密度 (mA/cm²)。",
      right: "拉曼光谱", rightHint: "两列分别为位移 (cm⁻¹) 和强度。采集信息可用 # 开头。",
      extension: ".txt"
    },
    kinetics_dsf: {
      title: "酶动力学 + DSF",
      left: "酶动力学", leftHint: "首列为底物浓度。重复列按组名编号，如 WT_1、WT_2。",
      right: "热转变曲线", rightHint: "首列为温度 (°C)，其余两列为同名样品组的原始荧光。",
      extension: ".csv,.tsv"
    }
  };
  const launch = document.getElementById("btn-data-pair");
  const annotations = document.getElementById("btn-pair-annotations");
  const back = document.getElementById("btn-pair-original");
  const origins = new Map();
  let active = false;

  function supportsRefresh(doc) {
    const meta = doc && doc.meta;
    return !!(meta && meta.pair_bindings && Object.hasOwn(recipes, meta.recipe));
  }

  function updateEntry() {
    const doc = G.App.doc;
    launch.textContent = supportsRefresh(doc) ? "双图换表" : "数据双图";
    annotations.hidden = !supportsRefresh(doc);
    back.hidden = !doc || !origins.has(doc.id);
  }

  function label(text, control, hint) {
    return h("label", { class: "pair-field" }, [
      h("strong", { text }), control, hint && h("small", { text: hint })
    ]);
  }

  function upload(side) {
    const input = h("input", { type: "file", id: "pair-" + side, "data-modal-keys": "own" });
    const name = h("strong");
    const hint = h("small");
    const root = h("label", { class: "pair-field pair-upload" }, [name, input, hint]);
    return { root, input, set: function (recipe, index) {
      input.value = "";
      input.accept = side === "left" ? ".csv,.tsv" : recipe.extension;
      name.textContent = index + "　" + recipe[side] + " · " + formats(input);
      hint.textContent = recipe[side + "Hint"];
    }};
  }

  function formats(input) {
    return input.accept.split(",").map(ext => ext.slice(1).toUpperCase()).join(" / ");
  }

  async function readInput(input) {
    const file = input.files[0];
    if (!file) throw new Error("请上传两份数据文件。");
    if (!input.accept.split(",").some(ext => file.name.toLowerCase().endsWith(ext))) {
      input.focus();
      throw new Error(file.name + " 格式不符，请选择 " + formats(input) + " 文件。");
    }
    if (!file.size || file.size > 20 * 1024 * 1024) {
      throw new Error(file.name + " 为空或超过 20 MiB，请核对文件。");
    }
    const bytes = await file.arrayBuffer();
    try {
      return { name: file.name, text: new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes) };
    } catch (error) {
      throw new Error(file.name + " 无法按 UTF-8 读取，请将原表另存为 UTF-8。");
    }
  }

  function sampleList(doc) {
    const binding = doc.meta.pair_bindings;
    if (!binding) return null;
    const names = doc.meta.recipe === "her_raman" ? binding.left.slice(1) : binding.right.slice(1);
    return h("div", { class: "pair-samples", text: "样品　" + names.join("、") });
  }

  function metricsView(before, after) {
    const table = h("table", { class: "pair-metrics" });
    const head = h("tr", {}, [h("th", { text: "计算结果" }),
      before && h("th", { text: "原稿" }), h("th", { text: "本次" })]);
    table.appendChild(h("thead", {}, head));
    const body = h("tbody");
    table.appendChild(body);
    function row(name, value) {
      const current = value(after);
      const prior = before && value(before);
      body.appendChild(h("tr", {}, [
        h("th", { scope: "row", text: name }), before && h("td", { text: prior }),
        h("td", { text: current, class: before && prior !== current ? "pair-updated" : "" })
      ]));
    }
    if (after.tm) {
      for (const key of Object.keys(after.tm)) {
        row(key + " · Tm", m => m.tm[key] + " °C");
      }
      row("ΔTm (" + after.order.join(" − ") + ")", m =>
        (m.delta_tm > 0 ? "+" : "") + m.delta_tm.toFixed(2) + " °C");
      row("每组重复数", m => String(Object.values(m.n)[0]));
    } else {
      row("D 峰", m => m.D + " cm⁻¹");
      row("G 峰", m => m.G + " cm⁻¹");
      row("原始峰高比", m => m.raw_ratio.toFixed(4));
      row("扣基线后峰高比", m => m.corrected_ratio.toFixed(4));
    }
    return table;
  }

  function open() {
    if (active) return;
    if (!G.Tabs || !G.Tabs.available()) {
      G.Ui.toast("请在本地工作台使用数据双图。", { type: "error" });
      return;
    }
    const original = G.App.doc;
    const canReuse = supportsRefresh(original);
    const meta = original && original.meta;
    const mode = h("select", { id: "pair-mode" }, [
      canReuse && h("option", { value: "refresh", text: "沿用当前双图设置换表" }),
      ...Object.keys(recipes).map(key => h("option", { value: key, text: "新建 · " + recipes[key].title }))
    ]);
    const left = upload("left"), right = upload("right");
    const reference = h("select", { id: "pair-reference" });
    const referenceField = label("参照组", reference, "ΔTm = 另一组 Tm − 参照组 Tm");
    const x = h("input", { id: "pair-x", placeholder: "沿用首列表头" });
    const y = h("input", { id: "pair-y", placeholder: "仅在单位已确认时填写" });
    const overrides = h("details", { class: "pair-axis" }, [
      h("summary", { text: "左图坐标标题（可选）" }), label("横轴", x), label("纵轴", y)
    ]);
    const panel = h("div", { class: "pair-controls" }, [
      label("绘图任务", mode), left.root, right.root, referenceField, overrides
    ]);
    const message = h("div", { role: "status", "aria-live": "polite", class: "pair-message" });
    const display = h("div", { class: "pair-result" });
    const body = h("div", { class: "pair-grid" }, [
      panel, h("section", { class: "pair-preview" }, [message, display])
    ]);

    let version = 0, pending, current, url, modal, committing = false;
    function refresh() { return mode.value === "refresh"; }
    function recipe() { return refresh() ? meta.recipe : mode.value; }

    function notice(text, error) {
      message.textContent = text;
      message.classList.toggle("pair-error", !!error);
    }
    function release() {
      version++;
      if (pending) pending.abort();
      pending = null;
      if (url) URL.revokeObjectURL(url);
      url = null;
      current = null;
      display.replaceChildren();
    }
    function actions() {
      const ready = !!current;
      modal.setActions([
        { label: "取消", disabled: committing },
        { label: pending ? "正在计算…" : "生成预览", primary: !ready,
          "data-pair-preview": "1", disabled: committing || !!pending, onClick: preview },
        { label: committing ? "正在打开…" : "在新画布打开", primary: ready,
          "data-pair-apply": "1", disabled: !ready || committing, onClick: apply }
      ]);
    }
    function reset() {
      release();
      notice("选择两份 UTF-8 文件后生成预览。仅在本机处理，确认后另开画布，原稿保留。");
      if (refresh()) {
        display.appendChild(sampleList(original));
        display.appendChild(h("p", { text: "保持样品名、单位和重复列一致，允许重新排序。新数据将沿用已有图形设置，并重算指标与标注。" }));
      } else {
        const model = recipes[recipe()];
        const hints = recipe() === "her_raman"
          ? ["保留电位与电流的正负号", "标记 D / G 峰和基线窗口，比较原始与校正后的峰高比"]
          : ["绘制各组均值和样本标准差", "标出两组 Tm，并按选定参照组计算温差"];
        display.appendChild(h("div", { class: "pair-outline" }, hints.map((text, i) =>
          h("div", {}, [h("strong", { text: (i ? "b　" + model.right : "a　" + model.left) }), h("p", { text })]))));
        display.appendChild(h("p", { text: "双栏 · 183 × 86 mm　/　300 DPI　/　可编辑图表" }));
      }
      actions();
    }
    function setReferences(names) {
      reference.replaceChildren(h("option", { value: "", text: names.length ? "请选择参照组" : "请先选择 DSF 表格" }));
      for (const name of names) reference.appendChild(h("option", { value: name, text: name }));
      reference.disabled = refresh() || !names.length;
      if (refresh()) reference.value = meta.pair_bindings.reference_group || "";
    }
    function setMode() {
      const selected = recipes[recipe()];
      left.set(selected, "a");
      right.set(selected, "b");
      referenceField.hidden = recipe() !== "kinetics_dsf";
      const fixed = refresh() && meta.pair_bindings.reference_group;
      setReferences(fixed ? [fixed] : []);
      overrides.hidden = refresh();
      x.value = y.value = "";
      reset();
    }
    async function suggestReferences() {
      reset();
      if (refresh() || referenceField.hidden) return;
      setReferences([]);
      const file = right.input.files[0];
      if (!file) return;
      try {
        const header = await file.slice(0, 16384).text();
        if (file !== right.input.files[0] || refresh()) return;
        const names = G.FigData.parseCSV(header.trimStart().split(/\r?\n/)[0]).columns.slice(1);
        if (names.length === 2) setReferences(names);
      } catch (error) { /* The server returns definitive candidates and diagnostics. */ }
    }
    async function preview() {
      reset();
      const rev = version;
      pending = new AbortController();
      actions();
      display.replaceChildren();
      notice("正在本机读取数据、重新计算并检查图面…");
      try {
        if (!refresh() && !reference.disabled && !reference.value) {
          reference.focus();
          throw new Error("请根据实验记录选择参照组。");
        }
        const files = await Promise.all([readInput(left.input), readInput(right.input)]);
        if (version !== rev) return false;
        const payload = { recipe: recipe(), left: files[0], right: files[1] };
        if (refresh()) payload.previous_doc = original;
        else {
          if (!referenceField.hidden && reference.value) payload.reference_group = reference.value;
          if (x.value.trim()) payload.x_label = x.value.trim();
          if (y.value.trim()) payload.y_label = y.value.trim();
        }
        const response = await fetch("/api/data-pair/preview", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload), signal: pending.signal
        });
        const data = await response.json();
        if (version !== rev) return false;
        if (!response.ok || !data.ok) {
          if (!refresh() && Array.isArray(data.candidates)) setReferences(data.candidates);
          let errors = [data.error || "未生成预览，请核对输入。"];
          if (Array.isArray(data.conflicts) && data.conflicts.length) {
            const fields = { left_path: "左表", right_path: "右表", x_label: "左图横轴",
              y_label: "左图纵轴", right_x_label: "右图横轴", right_y_label: "右图纵轴" };
            errors = ["请核对下列项目，未自动换算或更改数据。",
              ...data.conflicts.map(c => (fields[c.field] || c.field) + "「" + c.header + "」 " + c.expected)];
          }
          if (data.left_groups && data.right_groups) {
            errors.push("左表 " + data.left_groups.join("、"), "右表 " + data.right_groups.join("、"));
          }
          if (Array.isArray(data.expected) && Array.isArray(data.actual)) {
            errors.push("原列 " + data.expected.join("、"), "新列 " + data.actual.join("、"));
          }
          const target = { left_path: left.input, right_path: right.input, x_label: x,
            y_label: y, reference_group: reference }[data.field];
          if (target && !target.disabled && target.offsetWidth) target.focus();
          throw new Error(errors.join("\n"));
        }
        if (!data.doc || !data.metrics || typeof data.svg !== "string") throw new Error("预览结果不完整。");
        const img = h("img", { alt: "双图预览" });
        url = URL.createObjectURL(new Blob([data.svg], { type: "image/svg+xml" }));
        img.src = url;
        await img.decode();
        if (version !== rev) return false;
        const diff = data.changes || {};
        const warnings = [...new Set([...(data.warnings || []), ...(diff.warnings || [])])];
        notice(recipes[recipe()].title + "　·　确认后另开画布，保留原稿");
        if (warnings.length) {
          display.appendChild(h("ul", { class: "pair-warnings" }, warnings.map(text => h("li", { text }))));
        }
        display.appendChild(img);
        if (!data.metrics.tm) display.appendChild(sampleList(data.doc));
        display.appendChild(metricsView(refresh() && meta.metrics, data.metrics));
        if (diff.preserved && diff.preserved.length) {
          display.appendChild(h("p", { class: "pair-preserved", text: "已保留　" + diff.preserved.join("、") }));
        }
        if (data.caption) {
          display.appendChild(h("details", { class: "pair-caption" }, [
            h("summary", { text: "查看图注和计算口径" }), h("div", { text: data.caption })
          ]));
        }
        current = data.doc;
        if (G.matchMedia("(max-width:730px)").matches) message.scrollIntoView({ block: "start" });
      } catch (error) {
        if (version === rev) notice(error.message, true);
      } finally {
        if (version === rev) { pending = null; actions(); }
      }
      return false;
    }
    async function apply() {
      if (!current || committing) return false;
      if (G.App.doc !== original) {
        reset();
        notice("当前画布已变化，请关闭对话框并从新画布重新预览。", true);
        return false;
      }
      committing = true;
      panel.inert = true;
      actions();
      try {
        if (G.AiPanel && G.AiPanel.hasPendingWork && G.AiPanel.hasPendingWork()) {
          const proceed = await G.Ui.confirm("切换画布将丢弃当前未应用的 AI 方案，仍要打开新画布吗？");
          if (!proceed) {
            committing = false;
            panel.inert = false;
            actions();
            return false;
          }
        }
        if (original && current.id === original.id) current.id = G.FigDoc.uid("doc");
        const opened = await G.Tabs.newTab(current);
        if (!opened || !opened.doc) throw new Error("未能新建画布。请确认当前工程保存成功后重试。");
        if (G.Editor && G.Editor.fit) G.Editor.fit();
        if (original && original.elements.length) {
          origins.set(opened.doc.id, original.id);
          updateEntry();
        }
        return true;
      } catch (error) {
        notice(error.message, true);
        committing = false;
        panel.inert = false;
        actions();
        return false;
      }
    }

    modal = G.Ui.modal({
      title: "数据双图", body: body, className: "pair-modal",
      onClosed: function () { release(); active = false; }
    });
    active = true;
    mode.addEventListener("change", setMode);
    left.input.addEventListener("change", reset);
    right.input.addEventListener("change", suggestReferences);
    reference.addEventListener("change", reset);
    x.addEventListener("input", reset);
    y.addEventListener("input", reset);
    setMode();
  }

  // Only an explicit user request sends the current document for review.
  async function checkAnnotations() {
    const original = G.App.doc;
    if (active || !supportsRefresh(original)) return;
    const payload = JSON.stringify({ doc: original });
    const request = new AbortController();
    const status = h("div", { role: "status", class: "pair-message", text: "正在本机核对双图标注…" });
    const list = h("div", { class: "pair-issues" });
    const choices = [];
    let committing = false, blocking = 0;
    const modal = G.Ui.modal({
      title: "核对标注", body: h("div", {}, [status, list]), className: "pair-review",
      onClosed: function () { request.abort(); unsubscribe(); active = false; }
    });
    active = true;
    const unsubscribe = G.App.on("doc:changed", function () {
      if (!committing && G.App.doc !== original) stale();
    });

    function fail(message) {
      status.textContent = message;
      status.classList.add("pair-error");
      list.replaceChildren();
      modal.setActions([{ label: "关闭" }, supportsRefresh(G.App.doc) && {
        label: "重新核对", primary: true, onClick: function () { modal.close(); checkAnnotations(); }
      }].filter(Boolean));
    }
    function stale() {
      request.abort();
      fail("画布已变化，原核对结果已失效。请重新核对后再恢复。");
    }
    function selected() { return choices.filter(c => c.input.checked); }
    function actions() {
      const count = selected().length;
      modal.setActions([
        { label: "取消", disabled: committing },
        { label: committing ? "正在恢复…" : "恢复所选（" + count + "）", primary: true,
          "data-pair-restore": "1", disabled: committing || !count, onClick: restore }
      ]);
    }
    async function restore() {
      if (committing || request.signal.aborted) return false;
      if (original !== G.App.doc || payload !== JSON.stringify({ doc: G.App.doc })) {
        stale();
        return false;
      }
      const ops = selected().map(({ issue }) =>
        ({ op: "set_text", targets: [issue.element_id], text: issue.expected }));
      if (!ops.length) return false;
      committing = true;
      list.inert = true;
      actions();
      try {
        const result = await G.App.commit(ops, {
          label: "恢复双图标注", source: "user", expectedDoc: original
        });
        if (result.stale) { stale(); return false; }
        if (!result.applied) throw new Error("未能恢复标注，请检查画布后重试。");
        const remaining = blocking - selected().filter(c => c.issue.blocking).length;
        G.Ui.toast("已恢复 " + result.applied + " 项标注，可一次撤销。" +
          (remaining ? "仍有 " + remaining + " 项阻止导出。" : ""), { type: remaining ? "info" : "success" });
        return true;
      } catch (error) {
        fail(error.message);
        return false;
      }
    }
    try {
      const response = await fetch("/api/data-pair/annotations", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: payload, signal: request.signal
      });
      const report = await response.json();
      if (request.signal.aborted) return;
      if (!response.ok || !report.ok) throw new Error(report.error || "核对失败，请重试。");
      const issues = report.issues;
      if (!Array.isArray(issues) || !Array.isArray(report.repairable)) throw new Error("核对结果不完整。");
      if (!issues.length) {
        if (report.status !== "pass") throw new Error("无法确认标注，请重新核对。");
        status.classList.add("pair-preserved");
        status.textContent = "核对通过，双图标注与绑定数据一致。";
        return;
      }
      blocking = issues.filter(i => i.blocking).length;
      status.textContent = "阻止导出 " + blocking + " 项 · 需复核 " + (issues.length - blocking) +
        " 项。仅恢复勾选的文字，保留位置和样式。";
      const names = { "peak-D": "D 峰", "peak-G": "G 峰", "note-a": "左图说明",
        "note-b": "右图说明", "plot-a": "左图", "plot-b": "右图" };
      for (const issue of issues.sort((a, b) => Number(b.blocking) - Number(a.blocking))) {
        const id = issue.element_id;
        const el = original.elements.find(e => e.id === id);
        const canRepair = report.repairable.includes(id) && typeof id === "string" && !id.startsWith("@") &&
          el && el.type === "text" && el.text === issue.actual && typeof issue.expected === "string" &&
          !choices.some(c => c.issue.element_id === id);
        const input = canRepair && h("input", { type: "checkbox", value: id, checked: issue.blocking === true,
          "aria-label": "恢复 " + id, onchange: actions });
        if (canRepair) choices.push({ input, issue });
        const name = (el && el.name) || names[id] || "标注";
        list.appendChild(h("div", { class: "pair-issue" }, [
          h("label", { class: "pair-issue-title" }, [input, h("strong", { text: name + (id ? " · " + id : "") }),
            h("span", { class: issue.blocking ? "pair-blocking" : "pair-review-needed",
              text: issue.blocking ? "阻止导出" : "需复核" })]),
          h("div", { text: issue.message }),
          h("div", { class: "pair-values" }, [
            h("span", { text: "当前" }), h("span", { text: issue.actual || "（无）" }),
            h("span", { text: "建议" }), h("strong", { text: issue.expected || "（无）" })
          ]),
          !canRepair && h("small", { text: id === "plot-b"
            ? "请撤销图例或辅助线的修改，或用原表重新生成双图。" : "此项无法直接恢复，请核对原表和画布。" })
        ]));
      }
      if (choices.length) actions();
    } catch (error) {
      if (!request.signal.aborted) fail(error.message);
    }
  }

  launch.addEventListener("click", open);
  annotations.addEventListener("click", checkAnnotations);
  back.addEventListener("click", async function () {
    const doc = G.App.doc;
    const id = doc && origins.get(doc.id);
    if (!id) return;
    if (G.AiPanel && G.AiPanel.hasPendingWork && G.AiPanel.hasPendingWork() &&
        !(await G.Ui.confirm("返回原稿将丢弃当前未应用的 AI 方案，仍要切换吗？"))) return;
    if (await G.Tabs.switchTab(id)) {
      if (G.Editor && G.Editor.fit) G.Editor.fit();
    } else {
      G.Ui.toast("未能返回原稿。如已关闭，请在画布的「已关闭」列表恢复。", { type: "error" });
    }
  });
  G.App.on("doc:changed", updateEntry);
  G.DataPair = { open, checkAnnotations };
  updateEntry();
})(globalThis);
