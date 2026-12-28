/**
 * app/ai.js — AI 对话面板（v1-web-app）
 * Contract (APP-API.md):
 *   AiPanel.mount(panelEl)      固定对话区：自然问答 + 编辑预览 + 独立审阅
 *   AiPanel.chat(instruction)   FigAI.chat(messages,{json:false})，严格要求非空 {text}；
 *                               展示用户/模型消息、等待与真实错误重试，不虚构离线评价
 *   AiPanel.retryChat()         仅重试最近一次失败的问答，不重复追加用户消息
 *   AiPanel.ask(instruction)    FigAI.requestOps({doc, instruction, anchors, selection})
 *                               展示 explanation 与 ops 列表（逐条 FigOps.describe）
 *   AiPanel.applyPending()      App.commit(ops, {source:"ai"})
 *   AiPanel.discardPending()
 *   AiPanel.referenceElement(id) App.select 定位；复用匹配锚点，否则经
 *                               Anchors.addFromSelection 真实提交一次并追加一条 chip
 *   AiPanel.referenceAnchor(id) 直接引用已有原生锚点，不创建或提交
 *   AiPanel.appendAnchorRef(a)  输入框追加 [n]（幂等、保留正文）；chip 显示
 *                               [n]、@锚点id、元素名与 mm 坐标，不抢键盘焦点。
 *                               ask 时 [n]/裸数字按映射改写为原生 "@<锚点id>"，
 *                               引用了不同编号的子句拆分逐段请求，每个编号精确
 *                               路由到对应锚点，绝不靠模型猜（离线 fallback 同样有效）
 *   AiPanel.clearAnchorRefs()   清除本次 [n] 引用记录
 *   AiPanel.review()            仅明确 direct 模式栅格化画布；bridge/offline 均只用
 *                               无截图结构化上下文 → FigAI.requestReview → 逐条应用/忽略
 *   AiPanel.mode()              -> Promise<"model"|"fallback"|"mixed">
 *   AiPanel.refreshStatus()     桥检测/设置变更后刷新徽章；桥模式下用一次真实
 *                               chat 探测确认模型可用（而非 FigAI.enabled()），
 *                               探测有去重，不会在每次 ask 时多发模型请求
 *   AiPanel.statusText()        -> string|null  徽章当前文案（供设置面板状态行复用）
 *   AiPanel.hasPendingWork()    -> bool  有待应用 AI 操作/审阅意见或请求进行中
 *                                        （独立助手窗口据此决定能否安全刷新文档）
 * 「模型响应无法解析，已回退」；未配置 key 的独立窗口 → 传统离线模式。
 * 进度显示绝不伪造：AiPanel 在收集选区/文档 → 触达模型（桥路径下按 request_id
 * 轮询 GET /api/ai/progress 的真实阶段：model_pending → model_prepare →
 * model_stream（真实增量计数）→ model_complete）→ 解析输出 → 等待确认 →
 * 写入文档各阶段显示 indeterminate busy 条 + 阶段徽章（与模式徽章同色系），
 * 失败时显示真实原因；操作在「应用」前一律只是 intents 预览，绝不显示
 * 「已完成/已写入」。request_id 由 Settings.reserveRequestId 登记、fetch 钩子
 * 只附加到本机桥请求体（不影响 DeepSeek 官方参数），多组拆分请求各持各的 id。
 */
(function () {
  "use strict";

  var g = globalThis;
  var AiPanel = {};
  function logAi(event, requestId, fields) {
    try {
      if (g.App && typeof g.App.log === "function") {
        g.App.log(event, Object.assign({ request_id: requestId || null }, fields || {}));
      }
    } catch (e) {}
  }
  g.AiPanel = AiPanel;

  // ------------------------------------------------------------------
  // state
  // ------------------------------------------------------------------
  var els = { root: null, badge: null, input: null, sendBtn: null,
              chatLog: null, taskDetails: null, copyAllBtn: null,
              pendingBox: null, pendingTitleEl: null, pendingModeEl: null, pendingExpEl: null,
              pendingSegmentsEl: null, pendingStaleEl: null, previewDetails: null,
              pendingList: null, pendingBtnRow: null,
              applyBtn: null, discardBtn: null, reviewBtn: null, reviewList: null,
              refChips: null };
  var state = {
    pendingOps: null,        // EditOp[] | null
    pendingExplanation: "",
    pendingInstruction: "",
    pendingVersion: null,    // 生成时的文档对象、id、内容 sha 与事件代次
    pendingStale: false,
    pendingMode: null,       // 本批预览自己的模式，不受后续问答/审阅覆盖
    pendingSegments: [],     // 多编号分组的逐段 mode/error
    pendingPreview: null,    // R05 图形预览（buildVisualPreview 结果，仅内存）
    pendingAnchorIds: null,  // 本次请求引用的锚点 [{id,label}]；应用成功后随方案一并移除
    applying: null,          // pending 与单条 review 共用的在途应用 Promise
    documentEpoch: 0,        // 每次 doc:changed 都递增；不以 rev 充当变更锁
    anchorLedgerDocId: null,
    knownAnchorIds: {},
    anchorTombstones: {},    // 本文件生命周期内删除过的 anchor id，防止旧引用复活
    lastMode: null,          // "model" | "fallback" | "mixed"
    busy: false,
    reviewItems: [],         // 当前展示的审阅意见
    reviewVersion: null,     // 审阅生成时的 base document/history epoch
    reviewStale: false,
    lastBadge: null,         // {kind, detail, src:"ask"|"probe", at} 最近徽章状态
    anchorRefs: [],          // 本次会话的 [n] @anchor-id 引用记录
    messages: [],            // 用户、模型与本地错误消息；只保存文本，不写入文档
    lastChatText: "",
    lastChatError: null,     // 仅最近一次失败显示重试，避免旧按钮重试错请求
    activeChatMessage: null
  };

  // ------------------------------------------------------------------
  // 阶段进度（真实阶段，绝不伪造百分比）
  // ------------------------------------------------------------------
  var progress = {
    kind: null,              // PHASE_DEFS 的 key；null = 无阶段可显示
    detail: "",
    groupIndex: 0,           // 多组拆分（多编号）时当前组序号（1 起），0 = 不分组
    groupTotal: 0,
    requestId: null,         // 最近一次登记的 request_id（仅用于展示追踪）
    busyLabel: "",           // 非空 = busy 条可见（indeterminate，无百分比）
    waitStart: 0             // busy 开始时刻；>0 时进度行附带已等待秒数
  };
  var els2 = {};             // 进度区 DOM（与 els 分开，mount 时填充）
  var pollTimer = null;
  var pollGen = 0;           // 轮询代次：stop 后在途 tick 的迟到响应一律丢弃
  var waitTimer = null;      // 等待秒数的 1s 重渲染定时器
  var askSeq = 0;
  var reviewSeq = 0;
  var POLL_INTERVAL_MS = 1000;

  var PHASE_DEFS = {
    collect:        { text: "收集选区与文档", tone: "idle" },
    local_answer:   { text: "整理对话与文档上下文（尚未请求模型）", tone: "idle" },
    model_pending:  { text: "已提交模型请求，等待响应", tone: "idle" },
    model_prepare:  { text: "模型请求准备中", tone: "model" },
    model_stream:   { text: "模型返回中", tone: "model" },
    model_complete: { text: "模型返回完成", tone: "model" },
    parse:          { text: "解析模型输出", tone: "idle" },
    chat_forward:   { text: "请求已转发到模型桥", tone: "idle" },
    bridge_done:    { text: "模型桥返回完成", tone: "model" },
    bridge_error:   { text: "模型桥请求失败", tone: "error" },
    model_error:    { text: "模型请求失败", tone: "error" },
    review_wait:    { text: "等你确认：下面的修改还没有执行", tone: "fallback" },
    applying:       { text: "正在写入文档", tone: "model" },
    apply_error:    { text: "写入未生效，待应用操作已保留", tone: "error" },
    applied_done:   { text: "已写入文档", tone: "model" },
    offline:        { text: "未连接 AI（未调用模型）", tone: "fallback" }
  };

  // tone 与模式徽章同色系（STYLE_* 在下方定义，此处延迟解析）。
  function toneStyle(tone) {
    if (tone === "model") return STYLE_MODEL;
    if (tone === "fallback") return STYLE_FALLBACK;
    if (tone === "error") return STYLE_ERROR;
    return STYLE_IDLE;
  }

  // busy 条自包含样式：indeterminate 滑动条，无百分比——阶段文字才是真实信息。
  function ensureProgressStyles() {
    if (document.getElementById("ai-progress-style")) return;
    var css =
      ".ai-busy-track{height:6px;border-radius:3px;background:#e5e7eb;overflow:hidden;position:relative;width:100%;}" +
      ".ai-busy-fill{position:absolute;top:0;left:0;height:100%;width:30%;background:#2f6fed;border-radius:3px;" +
      "animation:ai-busy-slide 1.1s linear infinite;}" +
      "@keyframes ai-busy-slide{0%{left:-30%}100%{left:100%}}" +
      ".ai-phase-chip{display:inline-block;padding:1px 8px;border-radius:10px;font-size:11px;font-weight:bold;}";
    var el = document.createElement("style");
    el.id = "ai-progress-style";
    el.textContent = css;
    document.head.appendChild(el);
  }

  function setProgressPhase(kind, detail, meta) {
    progress.kind = PHASE_DEFS[kind] ? kind : null;
    progress.detail = detail || "";
    if (meta) {
      if (meta.gi != null) progress.groupIndex = meta.gi;
      if (meta.gt != null) progress.groupTotal = meta.gt;
      progress.requestId = meta.rid || null;
    }
    renderProgress();
  }

  function setProgressBusy(label) {
    progress.busyLabel = label || "";
    if (label) {
      if (!progress.waitStart) progress.waitStart = Date.now();
      if (!waitTimer) waitTimer = setInterval(renderProgress, 1000);
    } else {
      progress.waitStart = 0;
      if (waitTimer) { clearInterval(waitTimer); waitTimer = null; }
    }
    renderProgress();
  }

  function clearProgress() {
    progress.kind = null;
    progress.detail = "";
    progress.groupIndex = 0;
    progress.groupTotal = 0;
    progress.requestId = null;
    progress.busyLabel = "";
    progress.waitStart = 0;
    if (waitTimer) { clearInterval(waitTimer); waitTimer = null; }
    renderProgress();
  }

  function renderProgress() {
    if (!els2.wrap) return;
    // 待定方案卡片本身已说明状态；存在方案时收起进度/阶段行给对话区让位
    // （请求仍在进行时 pendingOps 为空，busy/phase 行照常显示）。
    var hasPending = !!(state.pendingOps && state.pendingOps.length);
    var show = !hasPending && !!(progress.busyLabel || progress.kind);
    els2.wrap.style.display = show ? "block" : "none";
    if (!show) return;
    els2.busyRow.style.display = progress.busyLabel ? "flex" : "none";
    var waited = progress.waitStart
      ? "（已等待 " + Math.max(1, Math.floor((Date.now() - progress.waitStart) / 1000)) + " 秒）"
      : "";
    els2.busyLabel.textContent = (progress.busyLabel || "") + waited;
    els2.phaseRow.style.display = progress.kind ? "flex" : "none";
    if (progress.kind) {
      var def = PHASE_DEFS[progress.kind];
      els2.chip.setAttribute("style", toneStyle(def.tone) + "white-space:nowrap;");
      els2.chip.textContent = def.text;
      var groupText = progress.groupTotal > 1
        ? "第 " + progress.groupIndex + "/" + progress.groupTotal + " 组 · " : "";
      var detailText = (def.text.indexOf("预览") >= 0 ? "" : groupText) + (progress.detail || "");
      els2.detail.style.display = detailText ? "block" : "none";
      els2.detail.textContent = detailText;
      els2.detail.title = progress.requestId ? ("request_id: " + progress.requestId) : "";
    }
  }

  function startProgressPolling(rid, gi, gt) {
    stopProgressPolling();
    if (!rid || typeof fetch !== "function") return;
    if (!(g.Settings && typeof g.Settings.bridgeMode === "function" && g.Settings.bridgeMode())) return;
    var gen = ++pollGen;
    var tick = function () {
      fetch("/api/ai/progress?request_id=" + encodeURIComponent(rid), { cache: "no-store" })
        .then(function (r) { return r && r.ok ? r.json() : null; })
        .then(function (j) {
          // 已停止（gen 已过期）或在途旧代次的迟到响应：不覆盖当前阶段 UI
          if (gen !== pollGen) return;
          if (!j || !j.ok || !j.task || j.task.request_id !== rid) return;
          var t = j.task;
          var detail = t.error || t.detail || "";
          setProgressPhase(t.phase, detail, { gi: gi, gt: gt, rid: rid });
        })
        .catch(function () { /* 状态查询失败不打扰用户，下一轮再试 */ });
    };
    tick();
    pollTimer = setInterval(tick, POLL_INTERVAL_MS);
  }

  function stopProgressPolling() {
    pollGen += 1; // 使在途 tick 的响应失效
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  }

  // 本页是否为独立助手窗口（assistant.html）——决定标题按钮形态。
  var IS_ASSISTANT_PAGE = /(^|\/)assistant\.html$/.test(String(location.pathname));

  // ------------------------------------------------------------------
  // small DOM helpers（不依赖 app/ui.js，避免跨模块耦合）
  // ------------------------------------------------------------------
  function h(tag, attrs, children) {
    return g.Ui.h(tag, attrs, children);
  }

  function toast(text, opts) {
    if (g.Ui && typeof g.Ui.toast === "function") {
      try { g.Ui.toast(text, opts || {}); return; } catch (e) { /* fallthrough */ }
    }
    try { console.log("[AiPanel] " + text); } catch (e) { /* ignore */ }
  }

  // App.commit 可能是同步也可能返回 Promise，统一处理。
  function doCommit(ops, opts) {
    var r = g.App.commit(ops, opts);
    if (r && typeof r.then === "function") return r;
    return Promise.resolve(r);
  }

  function requireApp() {
    if (!g.App || !g.App.doc) throw new Error("App 尚未初始化，无法使用 AI 面板");
  }

  // ------------------------------------------------------------------
  // mode badge —— 绝不伪装
  // ------------------------------------------------------------------
  var STYLE_MODEL = "display:inline-block;padding:2px 10px;border-radius:10px;" +
    "background:#e6f4ea;color:#1a7f37;font-weight:bold;font-size:12px;";
  var STYLE_FALLBACK = "display:inline-block;padding:2px 10px;border-radius:10px;" +
    "background:#ffd21e;color:#7a2e00;font-weight:bold;font-size:13px;border:2px solid #d97706;";
  var STYLE_ERROR = "display:inline-block;padding:2px 10px;border-radius:10px;" +
    "background:#fde8e8;color:#b91c1c;font-weight:bold;font-size:13px;border:2px solid #dc2626;";
  var STYLE_IDLE = "display:inline-block;padding:2px 10px;border-radius:10px;" +
    "background:#f0f0f0;color:#666;font-weight:bold;font-size:12px;";

  var BADGE_KINDS = {
    "model":          { text: "当前模式：DeepSeek 模型", style: STYLE_MODEL },
    "mixed":          { text: "当前模式：混合（模型 + 离线规则）", style: STYLE_FALLBACK },
    "model-bridge":   { text: "当前模式：DeepSeek 模型（DSH 桥）", style: STYLE_MODEL },
    "bridge-probing": { text: "正在检测 DSH 桥…", style: STYLE_IDLE },
    "bridge-down":    { text: "DSH 桥未连接", style: STYLE_ERROR },
    "model-timeout":  { text: "模型响应超时（未断开）", style: STYLE_ERROR },
    "model-error":    { text: "模型请求失败，已回退", style: STYLE_ERROR },
    "parse-error":    { text: "模型响应无法解析，已回退", style: STYLE_FALLBACK },
    "offline":        { text: "未连接 AI（在「设置」里连接）", style: STYLE_FALLBACK },
    "fallback":       { text: "未连接 AI（未调用模型）", style: STYLE_FALLBACK },
    "idle":           { text: "当前模式：未调用", style: STYLE_IDLE }
  };

  // 探测/配置推导可以覆盖的徽章种类；ask/review 的真实请求结果不被探测覆盖。
  var PROBE_OWNED_KINDS = {
    "bridge-probing": 1, "model-bridge": 1, "bridge-down": 1, "idle": 1, "offline": 1
  };

  function badgeDef(kind) {
    return BADGE_KINDS[kind] || BADGE_KINDS.idle;
  }

  function renderBadge() {
    if (!els.badge) return;
    var b = state.lastBadge;
    var def = badgeDef(b ? b.kind : "idle");
    els.badge.textContent = def.text;
    els.badge.setAttribute("style", def.style);
    els.badge.title = (b && b.detail) ? b.detail : "";
  }

  function badgeShortText() {
    return badgeDef(state.lastBadge ? state.lastBadge.kind : "idle")
      .text.replace(/^当前模式：/, "");
  }

  function setBadge(kind, detail, src) {
    state.lastBadge = { kind: kind, detail: detail || "", src: src || "probe", at: Date.now() };
    renderBadge();
  }

  // 当前配置形态："bridge"（DSH 桥，零 key）| "direct"（用户自填 key）| "off"（传统离线）
  function configKind() {
    if (g.Settings && typeof g.Settings.bridgeMode === "function") {
      try { if (g.Settings.bridgeMode()) return "bridge"; } catch (e) { /* fallthrough */ }
    }
    return (g.FigAI && typeof g.FigAI.enabled === "function" && g.FigAI.enabled())
      ? "direct" : "off";
  }

  // 统一的 chat 失败分类（Settings.chatErrorKind 的三种结果）：
  //   timeout   → model-timeout（附已等待秒数）
  //   transport → 桥模式 bridge-down，其它模式 model-error
  //   other     → 桥已应答但模型/HTTP 失败 → model-error（带真实信息）
  function classifyChatFailure(errKind, message, timeoutMs) {
    if (errKind === "timeout") {
      var secs = timeoutMs ? Math.round(timeoutMs / 1000) : 0;
      return {
        kind: "model-timeout",
        detail: "模型响应超时（未断开）" + (secs ? "，已等待约 " + secs + " 秒" : "") +
          (message ? "：" + message : "")
      };
    }
    if (errKind === "transport") {
      return configKind() === "bridge"
        ? { kind: "bridge-down", detail: message || "DSH 桥请求失败" }
        : { kind: "model-error", detail: message || "模型请求失败" };
    }
    return { kind: "model-error", detail: message || "模型请求失败" };
  }

  // 从错误对象本身分类（chat .catch 路径没有 lastModelCall 记录可用时）。
  function classifyChatError(err, fallbackMsg) {
    var kind = "other";
    if (g.Settings && typeof g.Settings.chatErrorKind === "function") {
      try { kind = g.Settings.chatErrorKind(err) || "other"; } catch (e) { kind = "other"; }
    }
    var msg = fallbackMsg ||
      ((g.FigAI && g.FigAI.explainError) ? g.FigAI.explainError(err)
        : (err && err.message ? err.message : String(err)));
    var tmo = 0;
    var m = /请求超时（(\d+)ms）/.exec(msg) || /(\d+)\s*ms/.exec(msg);
    if (m) tmo = parseInt(m[1], 10) || 0;
    return classifyChatFailure(kind, msg, tmo);
  }

  // 最近一次失败 chat 记录 → {kind, detail}；超时与真实断开分开标注。
  function causeFromRecord(rec) {
    if (!rec) return null;
    return classifyChatFailure(rec.errKind || "other",
      rec.message || "", rec.timeoutMs || 0);
  }

  // requestOps/requestReview 返回 mode="fallback" 时，结合包裹层记录的
  // 最近一次 FigAI.chat 结果推断真实原因（内核 lib/ai.js 会吞掉所有错误）。
  function fallbackCause(sinceT0) {
    var rec = (g.Settings && typeof g.Settings.lastModelCall === "function")
      ? g.Settings.lastModelCall() : null;
    if (rec && rec.at >= sinceT0 && !rec.ok) {
      return causeFromRecord(rec);
    }
    if (rec && rec.at >= sinceT0 && rec.ok) {
      return { kind: "parse-error", detail: "模型已返回内容，但无法解析为可用的操作" };
    }
    var enabled = !!(g.FigAI && typeof g.FigAI.enabled === "function" && g.FigAI.enabled());
    return enabled ? { kind: "fallback", detail: "" } : { kind: "offline", detail: "" };
  }

  // ------------------------------------------------------------------
  // DSH 桥连通性探测（真实 chat 请求，非 enabled() 推断）
  // ------------------------------------------------------------------
  var PROBE_MIN_INTERVAL_MS = 30000;
  var PROBE_TIMEOUT_MS = 15000;
  var probe = { inFlight: false, lastAt: 0, ok: null, detail: "", configKind: null };

  function lastRecordSince(t0) {
    var rec = (g.Settings && typeof g.Settings.lastModelCall === "function")
      ? g.Settings.lastModelCall() : null;
    return (rec && rec.at >= t0 && !rec.ok) ? rec : null;
  }

  function maybeProbeBridge() {
    if (configKind() !== "bridge") return;
    if (state.busy || state.applying) return; // 请求在途时不抢发探测
    if (probe.inFlight) return;
    if (probe.lastAt && Date.now() - probe.lastAt < PROBE_MIN_INTERVAL_MS) return;
    if (!g.FigAI || typeof g.FigAI.chat !== "function") return;
    probe.inFlight = true;
    var t0 = Date.now();
    if (!state.lastBadge || PROBE_OWNED_KINDS[state.lastBadge.kind]) {
      setBadge("bridge-probing", "", "probe");
    }
    g.FigAI.chat(
      [{ role: "user", content: "连通性测试，请只回复两个字：正常" }],
      { json: false, timeoutMs: PROBE_TIMEOUT_MS }
    ).then(function () {
      probe.ok = true;
      probe.detail = "";
    }, function (err) {
      probe.ok = false;
      var rec = lastRecordSince(t0);
      probe.detail = rec ? rec.message
        : ((g.FigAI && g.FigAI.explainError) ? g.FigAI.explainError(err)
          : (err && err.message ? err.message : String(err)));
    }).then(function () {
      probe.inFlight = false;
      probe.lastAt = Date.now();
      if (!state.lastBadge || PROBE_OWNED_KINDS[state.lastBadge.kind]) {
        setBadge(probe.ok ? "model-bridge" : "bridge-down", probe.detail, "probe");
      }
    });
  }

  function defaultBadge() {
    var kind = configKind();
    if (kind === "off") return { kind: "offline", detail: "" };
    if (kind === "direct") return { kind: "idle", detail: "" };
    if (probe.ok === true) return { kind: "model-bridge", detail: "" };
    if (probe.ok === false) return { kind: "bridge-down", detail: probe.detail };
    return { kind: "bridge-probing", detail: "" };
  }

  /** AiPanel.refreshStatus() —— 桥检测/设置变更后刷新徽章并按需探测桥。 */
  AiPanel.refreshStatus = function () {
    var kind = configKind();
    if (probe.configKind !== kind) {
      // 配置形态变化后，旧的探测与请求结论不再可信，全部重置。
      probe.configKind = kind;
      probe.lastAt = 0;
      probe.ok = null;
      probe.detail = "";
      state.lastBadge = null;
    }
    if (!state.lastBadge) {
      var d = defaultBadge();
      setBadge(d.kind, d.detail, "probe");
    } else {
      renderBadge();
    }
    maybeProbeBridge();
  };

  /** AiPanel.statusText() -> string|null（设置面板状态行复用徽章文案） */
  AiPanel.statusText = function () {
    if (!els.badge) return null;
    var text = badgeShortText();
    var b = state.lastBadge;
    if (b && b.detail) text += "（" + b.detail + "）";
    return text;
  };

  /** AiPanel.mode() -> Promise<"model"|"fallback"|"mixed"> */
  AiPanel.mode = function () {
    return Promise.resolve(state.lastMode || (g.FigAI && g.FigAI.enabled() ? "model" : "fallback"));
  };

  // ------------------------------------------------------------------
  // pending ops rendering
  // ------------------------------------------------------------------
  function describeOp(op, doc) {
    try {
      if (g.FigOps && typeof g.FigOps.describe === "function") {
        var s = g.FigOps.describe(op, doc);
        if (s) return s;
      }
    } catch (e) { /* fallthrough to raw text */ }
    return op && op.op ? "(" + op.op + ")" : "(未知操作)";
  }

  function captureDocumentVersion(doc) {
    var history = Array.isArray(doc.history) ? doc.history : [];
    var stamp = history.map(function (r) {
      return [r && r.rev, r && r.kind, r && r.base_rev,
        r && r.revert_to, r && r.doc_sha256];
    });
    var contentHash = null;
    for (var i = history.length - 1; i >= 0; i--) {
      if (history[i] && history[i].doc_sha256) {
        contentHash = String(history[i].doc_sha256);
        break;
      }
    }
    return {
      doc: doc,
      docId: String(doc.id || ""),
      contentHash: contentHash,
      historyStamp: JSON.stringify(stamp),
      epoch: state.documentEpoch
    };
  }

  function documentVersionIsCurrent(version) {
    if (!version || !g.App || !g.App.doc) return false;
    var current = captureDocumentVersion(g.App.doc);
    return version.doc === g.App.doc && version.docId === current.docId &&
      version.epoch === state.documentEpoch && version.contentHash === current.contentHash &&
      version.historyStamp === current.historyStamp;
  }

  // ------------------------------------------------------------------
  // R05：可视化修改预览（真实渲染链，不用简化渲染器）
  //
  // 读取既有文档 → 深拷贝基线 → validateAll → applyAll（副本）→
  // FigRender 生成前后 SVG → 冻结物化操作（副本历史中的新 ID/模板物化
  // 结果）→ 展示；应用时核对版本签名后提交同一批物化操作。副本写入的
  // 历史只留在副本里，不连自动保存，不污染撤销栈。
  // ------------------------------------------------------------------

  function cloneJson(v) {
    return JSON.parse(JSON.stringify(v));
  }

  function affectedIdsOf(ops, baseDoc, afterDoc) {
    var ids = [];
    var push = function (id) { if (id && ids.indexOf(id) < 0) ids.push(id); };
    (ops || []).forEach(function (op) {
      if (!op) return;
      if (Array.isArray(op.targets)) {
        try {
          g.FigOps.resolveTargets(baseDoc, op.targets).forEach(push);
        } catch (e) { /* 原样保留 */ op.targets.forEach(function (t) {
          if (typeof t === "string") push(t.charAt(0) === "@" ? t.slice(1) : t);
        }); }
      }
      if (op.op === "add_element" && op.element && op.element.id) push(op.element.id);
      if (op.op === "group" && op.id) push(op.id);
      if (op.op === "add_anchor" && op.anchor && op.anchor.id) push(op.anchor.id);
    });
    return ids;
  }

  function overlayBoxes(svg, doc, ids) {
    // 在 after SVG 尾部追加受影响对象的虚线高亮框（mm 坐标系与根 viewBox 一致）
    if (!svg || !ids || !ids.length) return svg;
    var parts = [];
    ids.forEach(function (id) {
      var el = g.FigDoc && typeof g.FigDoc.get === "function" ? g.FigDoc.get(doc, id) : null;
      if (!el) return;
      try {
        var b = g.FigDoc.bbox(doc, id, { recursive: true });
        if (!b) return;
        parts.push('<rect x="' + (b.x - 0.6) + '" y="' + (b.y - 0.6) + '" width="' +
          (b.w + 1.2) + '" height="' + (b.h + 1.2) +
          '" fill="none" stroke="#f59e0b" stroke-width="0.5" stroke-dasharray="2 1.2" ' +
          'data-preview-affected="' + id + '"/>');
      } catch (e) { /* 无 bbox 的对象跳过 */ }
    });
    if (!parts.length) return svg;
    var at = svg.lastIndexOf("</svg>");
    if (at < 0) return svg;
    return svg.slice(0, at) + parts.join("") + svg.slice(at);
  }

  /** AiPanel.buildVisualPreview(doc, ops) -> 纯函数预览（不写正式文档） */
  AiPanel.buildVisualPreview = function (doc, ops) {
    if (!g.FigOps || !g.FigRender || !g.FigDoc) {
      return { ok: false, error: "缺少 FigOps/FigRender/FigDoc，无法生成图形预览" };
    }
    if (!Array.isArray(ops) || !ops.length) {
      return { ok: false, error: "没有待预览的操作" };
    }
    try {
      var copy = g.FigDoc.clone(doc);
      var v = g.FigOps.validateAll(ops, copy);
      if (!v.ok) return { ok: false, error: "操作未通过校验：" + v.errors.join("；") };
      var applied = g.FigOps.applyAll(copy, cloneJson(ops), {
        label: "预览（不写入正式文档）", source: "ai-preview"
      });
      var afterDoc = applied.doc;
      // 冻结物化操作：副本历史最后一条的 ops 已回写新 ID/物化模板；
      // applied=0 时无历史，回退原 ops。
      var hist = Array.isArray(afterDoc.history) ? afterDoc.history : [];
      var entry = hist.length ? hist[hist.length - 1] : null;
      var materialized = entry && Array.isArray(entry.ops) && entry.ops.length
        ? cloneJson(entry.ops) : cloneJson(ops);
      var affected = affectedIdsOf(materialized, doc, afterDoc);
      return {
        ok: true,
        changed: applied.changed,
        appliedCount: applied.applied,
        beforeSvg: g.FigRender.toSVG(doc, { scale: 1, includeGuides: false }),
        afterSvg: g.FigRender.toSVG(afterDoc, { scale: 1, includeGuides: false }),
        afterDoc: afterDoc,
        materializedOps: materialized,
        affectedIds: affected
      };
    } catch (err) {
      return { ok: false, error: err && err.message ? err.message : String(err) };
    }
  };

  // 预览视图状态（仅本面板内存）
  var previewView = { mode: "after", highlight: true };

  function renderPendingVisual() {
    if (!els.pendingVisual || !els.pendingVisualWrap) return;
    els.pendingVisualWrap.style.display = "none";
    els.pendingVisual.textContent = "";
    var pv = state.pendingPreview;
    if (!pv || !pv.ok || !pv.beforeSvg || !pv.afterSvg) {
      if (pv && pv.error) {
        els.pendingVisualWrap.style.display = "block";
        els.pendingVisual.appendChild(h("div", {
          style: "font-size:11px;color:#b45309;",
          text: "图形预览不可用：" + pv.error + "（下方文字操作清单仍有效）"
        }));
      }
      return;
    }
    els.pendingVisualWrap.style.display = "block";
    var modeBtns = { before: null, after: null, side: null };
    function makeModeBtn(mode, label) {
      var b = h("button", {
        text: label,
        style: "padding:1px 8px;font-size:11px;cursor:pointer;" +
          (previewView.mode === mode
            ? "background:#1f6feb;color:#fff;border:1px solid #1f6feb;" : ""),
        onClick: function () { previewView.mode = mode; renderPendingVisual(); }
      });
      return b;
    }
    var hl = h("input", { type: "checkbox" });
    hl.checked = previewView.highlight;
    hl.addEventListener("change", function () {
      previewView.highlight = hl.checked;
      renderPendingVisual();
    });
    var toolbar = h("div", {
      style: "display:flex;gap:4px;align-items:center;flex-wrap:wrap;margin-bottom:4px;"
    }, [
      makeModeBtn("before", "修改前"),
      makeModeBtn("after", "修改后"),
      makeModeBtn("side", "并排"),
      h("span", { style: "flex:1;" }),
      h("label", { style: "display:flex;gap:3px;align-items:center;font-size:11px;" }, [
        hl, document.createTextNode("高亮受影响对象")
      ])
    ]);
    els.pendingVisual.appendChild(toolbar);

    var affected = pv.affectedIds || [];
    function svgPane(svgString, withHighlight, caption) {
      var box = h("div", {
        style: "border:1px solid #ddd;border-radius:4px;background:#fff;overflow:hidden;" +
          (previewView.mode === "side" ? "flex:1 1 0;min-width:0;" : "")
      });
      if (caption) {
        box.appendChild(h("div", {
          style: "font-size:10px;color:#666;padding:1px 4px;background:#f3f5f7;",
          text: caption
        }));
      }
      var shown = withHighlight ? overlayBoxes(svgString, pv.afterDoc, affected) : svgString;
      var holder = h("div", {
        style: "width:100%;overflow:hidden;",
        "data-preview-pane": caption || ""
      });
      holder.innerHTML = shown.replace(/^<svg /,
        '<svg style="width:100%;height:auto;display:block;" ');
      box.appendChild(holder);
      return box;
    }

    if (previewView.mode === "side") {
      var row = h("div", { style: "display:flex;gap:4px;max-height:240px;overflow:auto;" }, [
        svgPane(pv.beforeSvg, false, "修改前"),
        svgPane(pv.afterSvg, previewView.highlight, "修改后")
      ]);
      els.pendingVisual.appendChild(row);
    } else if (previewView.mode === "before") {
      els.pendingVisual.appendChild(h("div", { style: "max-height:240px;overflow:auto;" },
        [svgPane(pv.beforeSvg, false, null)]));
    } else {
      els.pendingVisual.appendChild(h("div", { style: "max-height:240px;overflow:auto;" },
        [svgPane(pv.afterSvg, previewView.highlight, null)]));
    }
    if (affected.length) {
      els.pendingVisual.appendChild(h("div", {
        style: "font-size:10px;color:#92400e;margin-top:2px;",
        text: "受影响对象：" + affected.slice(0, 12).join("、") +
          (affected.length > 12 ? " 等 " + affected.length + " 个" : "")
      }));
    }
  }

  // 方案卡片作为 #ai-chat-log 的最后一个子节点进入滚动流；
  // 没有待定方案时不进入 DOM 流。renderConversation 重建消息后会重新调用本函数。
  function placePendingCard() {
    if (!els.chatLog || !els.pendingBox) return;
    var hasPending = !!(state.pendingOps && state.pendingOps.length);
    var attached = els.pendingBox.parentNode === els.chatLog;
    if (hasPending) {
      var last = els.chatLog.children[els.chatLog.children.length - 1];
      if (!attached || last !== els.pendingBox) {
        els.chatLog.appendChild(els.pendingBox); // appendChild 会先脱离旧父节点再挂到末尾
      }
      els.pendingBox.style.display = "block";
    } else {
      if (attached) els.chatLog.removeChild(els.pendingBox);
      els.pendingBox.style.display = "none";
    }
  }

  // 卡片顶部「来源说明」：只写真实来源，不写 DeepSeek/AI 模式这类内部措辞。
  function pendingSourceText() {
    var mode = state.pendingMode;
    if (mode === "model") return "由 AI 模型生成";
    if (mode === "fallback") return "由内置规则生成（没有连接 AI 模型）";
    if (mode === "mixed") return "由 AI 模型与内置规则共同生成";
    var segs = state.pendingSegments || [];
    if (segs.length) {
      var mc = segs.filter(function (s) { return s.mode === "model"; }).length;
      if (mc === segs.length) return "由 AI 模型生成";
      if (!mc) return "由内置规则生成（没有连接 AI 模型）";
      return "由 AI 模型与内置规则共同生成";
    }
    return "";
  }

  function renderPending() {
    renderProgress(); // 方案出现/消失时同步进度行显隐
    if (!els.pendingBox || !els.pendingList) return;
    var hasPending = !!(state.pendingOps && state.pendingOps.length);
    var stale = hasPending && (state.pendingStale || !documentVersionIsCurrent(state.pendingVersion));
    if (!hasPending) { renderPendingVisual(); placePendingCard(); return; }
    if (els.pendingTitleEl) {
      els.pendingTitleEl.textContent = "修改方案（" + state.pendingOps.length + " 项）· 还没有执行";
    }
    if (els.pendingModeEl) {
      els.pendingModeEl.style.display = "";
      els.pendingModeEl.textContent = pendingSourceText();
    }
    if (els.pendingExpEl) {
      els.pendingExpEl.style.display = state.pendingExplanation ? "" : "none";
      els.pendingExpEl.textContent = state.pendingExplanation || "";
    }
    if (els.pendingStaleEl) {
      els.pendingStaleEl.style.display = stale ? "" : "none";
      els.pendingStaleEl.textContent = stale
        ? "图在这之后又被改过，这份方案已失效，请重新发送。" : "";
    }
    if (els.previewDetails) {
      var pv = state.pendingPreview;
      els.previewDetails.style.display = (pv && (pv.ok || pv.error)) ? "" : "none";
    }
    if (els.pendingSegmentsEl) {
      els.pendingSegmentsEl.style.display = state.pendingSegments.length > 1 ? "block" : "none";
      els.pendingSegmentsEl.textContent = state.pendingSegments.map(function (seg) {
        return "第 " + seg.groupIndex + "/" + seg.groupTotal + " 组：" +
          (seg.mode === "model" ? "模型" : "离线规则") +
          (seg.error ? "；错误：" + seg.error : "");
      }).join("\n");
    }
    els.pendingList.textContent = "";
    var doc = state.pendingVersion ? state.pendingVersion.doc : g.App.doc;
    state.pendingOps.forEach(function (op) {
      els.pendingList.appendChild(h("li", { style: "margin:3px 0;" }, [
        h("span", { text: describeOp(op, doc) })
      ]));
    });
    renderPendingVisual();
    els.pendingBtnRow.style.display = "";
    if (els.applyBtn) {
      els.applyBtn.textContent = "同意并修改";
      els.applyBtn.disabled = stale || !!state.applying;
      els.applyBtn.title = stale ? "图在这之后又被改过，这份方案已失效，请重新发送。" :
        (state.applying ? "另一项 AI 操作正在写入" : "将这份方案写入当前文档");
    }
    if (els.discardBtn) {
      els.discardBtn.textContent = "不改";
      els.discardBtn.disabled = !!state.applying;
    }
    placePendingCard();
    // 新方案或重绘后把卡片滚进视野（fake DOM 无 scrollIntoView 时跳过）。
    if (els.applyBtn && typeof els.applyBtn.scrollIntoView === "function") {
      try { els.applyBtn.scrollIntoView({ block: "nearest" }); } catch (e) { /* ignore */ }
    }
  }

  function clearPending() {
    state.pendingOps = null;
    state.pendingRequestId = null;
    state.pendingExplanation = "";
    state.pendingInstruction = "";
    state.pendingVersion = null;
    state.pendingStale = false;
    state.pendingMode = null;
    state.pendingSegments = [];
    state.pendingPreview = null; // 放弃/应用即释放预览内存
    state.pendingAnchorIds = null;
    renderPending();
  }

  // ------------------------------------------------------------------
  // review items rendering
  // ------------------------------------------------------------------
  var SEV_STYLE = {
    high:   "display:inline-block;padding:0 6px;border-radius:4px;background:#fde8e8;color:#b91c1c;font-size:11px;font-weight:bold;",
    medium: "display:inline-block;padding:0 6px;border-radius:4px;background:#fef3c7;color:#92400e;font-size:11px;font-weight:bold;",
    low:    "display:inline-block;padding:0 6px;border-radius:4px;background:#e5e7eb;color:#4b5563;font-size:11px;font-weight:bold;"
  };
  var SEV_LABEL = { high: "高", medium: "中", low: "低" };

  function reviewIsStale() {
    return !!state.reviewStale || !documentVersionIsCurrent(state.reviewVersion);
  }

  function beginApply(work) {
    if (state.applying) return state.applying;
    var run = Promise.resolve().then(work);
    var tracked = run.finally(function () {
      if (state.applying === tracked) state.applying = null;
      setActionsBusy(state.busy);
      setProgressBusy("");
      renderPending();
      renderReview();
    });
    state.applying = tracked;
    setActionsBusy(true);
    renderPending();
    renderReview();
    return tracked;
  }

  // 「整图检查结果」details：无任何检查结果时整体隐藏；有结果时显示并展开，
  // 给方案卡片让出对话区空间。
  function syncTaskDetails() {
    if (!els.taskDetails) return;
    var has = !!(state.reviewItems && state.reviewItems.length);
    els.taskDetails.style.display = has ? "" : "none";
    if (has) els.taskDetails.open = true;
  }

  function renderReview() {
    syncTaskDetails();
    if (!els.reviewList) return;
    els.reviewList.textContent = "";
    if (!state.reviewItems.length) {
      els.reviewList.appendChild(h("div", { style: "color:#888;font-size:12px;", text: "暂无审阅意见。" }));
      return;
    }
    var stale = reviewIsStale();
    if (stale) {
      els.reviewList.appendChild(h("div", {
        "data-review-stale": "true",
        style: "color:#b91c1c;margin:4px 0;white-space:pre-wrap;",
        text: "【审阅结果已过期】文档在审阅生成后发生变化，已禁止应用；请重新审阅。"
      }));
    }
    state.reviewItems.forEach(function (item, idx) {
      if (!item) return;
      var sev = SEV_LABEL[item.severity] ? item.severity : "low";
      var row = h("div", { style: "border:1px solid #ddd;border-radius:6px;padding:6px 8px;margin:6px 0;" }, [
        h("div", {}, [
          h("span", { style: SEV_STYLE[sev], text: SEV_LABEL[sev] }),
          h("span", { style: "color:#555;margin-left:6px;font-size:11px;",
            text: "目标：" + (item.target != null ? String(item.target) : "—") })
        ]),
        h("div", { style: "margin:3px 0;", text: item.issue || "" }),
        item.suggestion ? h("div", { style: "color:#374151;font-size:12px;", text: "建议：" + item.suggestion }) : null,
        h("div", { style: "margin-top:5px;" }, [
          item.op && item.op.op ? h("button", {
            text: "应用", style: "margin-right:6px;padding:2px 10px;cursor:pointer;",
            disabled: !!state.applying || stale,
            "data-review-action": "apply", "data-review-index": idx,
            onClick: function () { return applyReviewItem(item); }
          }) : null,
          h("button", {
            text: "忽略", style: "padding:2px 10px;cursor:pointer;",
            disabled: !!state.applying,
            onClick: function () { ignoreReviewItem(item); }
          })
        ])
      ]);
      els.reviewList.appendChild(row);
    });
  }

  function applyReviewItem(item) {
    if (state.applying) return state.applying;
    if (!item || state.reviewItems.indexOf(item) < 0 || !item.op || !item.op.op) {
      return Promise.resolve({ doc: g.App && g.App.doc, applied: 0 });
    }
    requireApp();
    if (reviewIsStale()) {
      state.reviewStale = true;
      renderReview();
      var staleError = new Error("审阅结果已过期：文档在审阅生成后发生变化，未写入任何操作。请重新审阅");
      setProgressPhase("apply_error", staleError.message);
      toast(staleError.message, { type: "error" });
      return Promise.reject(staleError);
    }
    return beginApply(function () {
      setProgressBusy("正在写入审阅修复");
      setProgressPhase("applying", "正在应用该审阅意见的操作");
      return doCommit([item.op], {
        label: "AI 审阅：" + String(item.issue || "").slice(0, 40),
        source: "ai"
      }).then(function (r) {
        if (r && r.applied > 0) {
          var currentIndex = state.reviewItems.indexOf(item);
          if (currentIndex >= 0) state.reviewItems.splice(currentIndex, 1);
          setProgressPhase(state.reviewItems.length ? "review_wait" : "applied_done",
            state.reviewItems.length
              ? "该条已写入；文档已变化，剩余旧审阅意见已过期禁用，请重新审阅"
              : "审阅修复已写入文档");
          toast("已应用该审阅意见", { type: "success" });
        } else {
          setProgressPhase("apply_error", "该审阅意见的操作未能应用（目标可能已不存在）");
          toast("该审阅意见的操作未能应用（目标可能已不存在）", { type: "error" });
        }
        renderReview();
        return r;
      }).catch(function (err) {
        setProgressPhase("apply_error", err && err.message ? err.message : String(err));
        toast("应用失败：" + (err && err.message ? err.message : err), { type: "error" });
        throw err;
      });
    });
  }

  function ignoreReviewItem(item) {
    if (state.applying) return;
    var idx = state.reviewItems.indexOf(item);
    if (idx < 0) return;
    state.reviewItems.splice(idx, 1);
    renderReview();
    if (!state.reviewItems.length &&
        !(state.pendingOps && state.pendingOps.length)) {
      clearProgress();
    }
  }

  // ------------------------------------------------------------------
  // anchor references（选框/选区建锚点后自动注入 [n] 引用）
  // 输入框里的人读标记是 [1][2]（也兼容 @1 / @<anchorid>）。ask 时把编号按
  // 映射改写为原生 "@<anchorid>"，并把引用了不同编号的子句拆分成多次请求，
  // 使每个编号的操作精确路由到对应锚点；模型与离线 fallback 都按 anchors
  // 清单解析 "@<锚点id>"，数字标记只是人读形式，路由绝不靠模型猜。
  // 编号映射来自本次引用记录与 doc.anchors 中现有的数字标签。
  // ------------------------------------------------------------------

  var MARKER_SRC = "(?:\\[\\s*[^\\[\\]\\n]{1,24}\\s*\\]|@\\s*\\d{1,4}(?![0-9A-Za-z_.:-])|@anchor-[A-Za-z0-9_-]+)";
  // 引用记号：[编号或标签] / @n / 原生 @anchor-id / 裸数字。裸数字前后不能是
  // id 字符（避免命中 8pt、1.5、t12），后面不能是顿号逗号等列举标点（避免把
  // 步骤编号“1、”当成锚点引用）。
  var REF_RE = new RegExp(
    "@(anchor-[A-Za-z0-9_-]+)|\\[\\s*([^\\[\\]\\n]{1,24}?)\\s*\\]|@\\s*(\\d{1,4})(?![0-9A-Za-z_.:-])|" +
    "(^|[^0-9A-Za-z_.:-])(\\d{1,4})(?=$|[^0-9A-Za-z_.:-])(?![、，。；;])", "g");
  function bareNumberIsValue(text, index, digits) {
    var source = String(text);
    var after = source.slice(index + String(digits).length);
    if (/^\s*(?:pt|mm|cm|px|dpi|%|％|°)(?![A-Za-z])/i.test(after) ||
        /^\s*(?:磅|毫米|厘米|像素|度|倍|行高|行距)/i.test(after)) return true;
    var before = source.slice(0, index);
    return /(?:字号|字体大小|行高|行距|间距|宽度|高度|角度|旋转|透明度|缩放|尺寸|半径|粗细|边距|dpi)\s*(?:为|设为|设置为|改为|改成|调成|调整到|设置成|=|:|：)?\s*$/i.test(before);
  }

  // 只匹配首尾成串的引用记号（选框后自动追加的上下文标记）。
  var EDGE_MARKERS_RE = new RegExp(
    "^\\s*" + MARKER_SRC + "(?:[\\s，、,]*" + MARKER_SRC + ")*[\\s，、,]*");

  function refCoordsText(ref) {
    var m = ref && ref.bbox_mm;
    if (!m || typeof m.x !== "number") return "";
    return "(" + m.x + "," + m.y + " · " + m.w + "×" + m.h + " mm)";
  }

  function refToken(id) {
    return "@" + String(id);
  }

  function docAnchorList() {
    try { return (g.App.doc && g.App.doc.anchors) || []; } catch (e) { return []; }
  }

  function docAnchorIds() {
    var ids = {};
    docAnchorList().forEach(function (a) { if (a && a.id) ids[a.id] = true; });
    return ids;
  }

  // 编号/标签 -> 锚点 id。本次引用优先，其次补齐 doc.anchors 现有标签：
  // num 是纯数字标签（“1”“2”，供裸数字与 [1] 记号查表），label 是任意
  // 文本标签（供 [柱状图区] 这类记号查表）。清空引用后直接输入“把1的……”
  // 也能通过 doc.anchors 的数字标签路由到正确锚点。
  function refMap() {
    var map = { num: {}, label: {} };
    var put = function (raw, id) {
      raw = String(raw == null ? "" : raw).trim();
      if (!raw || !id || state.anchorTombstones[String(id)]) return;
      id = String(id);
      var n = parseInt(raw, 10);
      if (isFinite(n) && n > 0 && String(n) === raw) {
        if (!map.num[raw]) map.num[raw] = id;
      } else if (raw.length <= 24 && !map.label[raw]) {
        map.label[raw] = id;
      }
    };
    state.anchorRefs.forEach(function (r) { put(r.label, r.id); });
    docAnchorList().forEach(function (a) { if (a) put(a.label, a.id); });
    return map;
  }

  // 文本里出现的引用 key：数字编号返回 "n:<编号>"，文本标签返回 "L:<标签>"，
  // 原生 @anchor-id 返回 "id:<id>"。
  function refKeys(text, map, opts) {
    var keys = [];
    var push = function (k) { if (k && keys.indexOf(k) < 0) keys.push(k); };
    var allowMarkers = !opts || opts.markers !== false;
    var m;
    var source = String(text);
    REF_RE.lastIndex = 0;
    while ((m = REF_RE.exec(source))) {
      if (m[1]) { // 原生 @anchor-id（已被改写或用户粘贴）
        if (docAnchorIds()[m[1]] && !state.anchorTombstones[m[1]]) push("id:" + m[1]);
      } else if (m[2] != null) { // [编号或标签]
        if (!allowMarkers) continue;
        var inner = m[2].trim();
        if (/^\d{1,4}$/.test(inner)) {
          if (map.num[inner]) push("n:" + inner);
        } else if (map.label[inner]) {
          push("L:" + inner);
        }
      } else if (m[3] != null) { // @n
        if (allowMarkers) {
          var k = String(parseInt(m[3], 10));
          if (map.num[k]) push("n:" + k);
        }
      } else if (m[5] != null) { // 裸数字
        var numberAt = m.index + m[0].length - m[5].length;
        if (bareNumberIsValue(source, numberAt, m[5])) continue;
        var k2 = String(parseInt(m[5], 10));
        if (map.num[k2]) push("n:" + k2);
      }
    }
    return keys;
  }

  // 剥离首尾成串的引用记号（自动追加的上下文），只在剩余文本仍以裸数字
  // 点名了锚点时才采用剥离结果——避免把未点名的编号卷进操作目标。
  function stripEdgeMarkers(text, map) {
    var s = String(text);
    var m = EDGE_MARKERS_RE.exec(s);
    if (!m || !m[0]) return s;
    var rest = s.slice(m[0].length);
    if (!rest.trim()) return s; // 只剩标记：保留原样
    var trailRe = new RegExp("[\\s，、,]*" + MARKER_SRC.slice(0) + "(?:[\\s，、,]*" + MARKER_SRC + ")*\\s*$");
    var t = trailRe.exec(rest);
    var candidate = t && t[0] ? rest.slice(0, rest.length - t[0].length) : rest;
    if (refKeys(candidate, map, { markers: false }).length) return candidate;
    return s;
  }

  // 按编号把指令拆成若干组：出现了新引用编号的子句开启新组，无引用的子句
  // 归入当前组。每组只携带自己点名到的锚点，模型与 fallback 都不会串组。
  function splitByRefs(text, map) {
    var keys = refKeys(text, map);
    if (!keys.length) return [{ text: text, keys: [] }];
    var parts = String(text).split(/([，,；;。\n]+)/);
    var groups = [];
    var curText = "", curKeys = [];
    for (var i = 0; i < parts.length; i += 2) {
      var content = parts[i] || "";
      var delim = parts[i + 1] || "";
      var ks = refKeys(content, map);
      if (ks.length && curText.trim()) {
        groups.push({ text: curText, keys: curKeys });
        curText = "";
        curKeys = [];
      }
      curText += content + delim;
      ks.forEach(function (k) { if (curKeys.indexOf(k) < 0) curKeys.push(k); });
    }
    if (curText.trim()) groups.push({ text: curText, keys: curKeys });
    return groups.length ? groups : [{ text: text, keys: keys }];
  }

  // 编号/标签记号 -> 原生 "@<anchorid>"；key 为 "id:" 前缀的已是原生 id，原样保留。
  function rewriteGroup(text, keys, map) {
    var ids = {};
    keys.forEach(function (k) {
      if (k.indexOf("id:") === 0) ids[k.slice(3)] = k.slice(3);
      else if (k.indexOf("n:") === 0) { var a = map.num[k.slice(2)]; if (a) ids[a] = a; }
      else if (k.indexOf("L:") === 0) { var b = map.label[k.slice(2)]; if (b) ids[b] = b; }
    });
    if (!Object.keys(ids).length) return text;
    return String(text).replace(REF_RE, function (all, native, inner, atN, pre, bare, offset, whole) {
      if (native) return all; // 已是原生 id，原样保留
      var id = null;
      if (inner != null) {
        var t = inner.trim();
        id = /^\d{1,4}$/.test(t) ? map.num[t] : map.label[t];
      } else if (atN != null) {
        id = map.num[String(parseInt(atN, 10))];
      } else if (bare != null) {
        var numberAt = offset + all.length - bare.length;
        if (bareNumberIsValue(whole, numberAt, bare)) return all;
        id = map.num[String(parseInt(bare, 10))];
      }
      if (!id || !ids[id]) return all;
      if (bare != null) return (pre || "") + "@" + id;
      return "@" + id;
    });
  }

  function renderAnchorRefs() {
    if (!els.refChips) return;
    els.refChips.textContent = "";
    els.refChips.style.display = state.anchorRefs.length ? "flex" : "none";
    state.anchorRefs.forEach(function (ref) {
      var chip = h("span", {
        className: "ai-anchor-chip",
        "data-anchor-id": ref.id,
        title: "锚点 " + ref.label + "（id " + ref.id + "）" +
          ((ref.element_names || []).length ? "；元素 " + ref.element_names.join("、") : "") +
          (refCoordsText(ref) ? " " + refCoordsText(ref) : ""),
        style: "display:inline-flex;align-items:center;gap:4px;padding:1px 6px;" +
          "border:1px solid #b7d3f2;border-radius:10px;background:#e8f1fb;font-size:11px;"
      }, [
        h("span", { text: "[" + ref.label + "]", style: "font-weight:bold;color:#1c4d8f;" }),
        h("span", { text: refToken(ref.id), style: "color:#2f6fbf;font-size:10px;" }),
        (ref.element_names || []).length ? h("span", {
          text: ref.element_names.join("、"), style: "color:#26374a;max-width:140px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"
        }) : null,
        refCoordsText(ref) ? h("span", { text: refCoordsText(ref), style: "color:#5a6b7f;" }) : null,
        h("button", {
          type: "button", text: "×",
          title: "清除本次引用 " + "[" + ref.label + "]",
          style: "border:none;background:transparent;cursor:pointer;font-size:12px;" +
            "color:#5a6b7f;padding:0 2px;line-height:1;",
          onClick: function () { removeAnchorRef(ref.id); }
        })
      ]);
      els.refChips.appendChild(chip);
    });
    if (state.anchorRefs.length) {
      els.refChips.appendChild(h("button", {
        type: "button", text: "清除引用",
        title: "移除全部锚点引用标记（不影响已创建的锚点）",
        style: "border:none;background:transparent;cursor:pointer;font-size:11px;" +
          "color:#5a6b7f;text-decoration:underline;padding:0 2px;",
        onClick: function () { clearAnchorRefs(); }
      }));
    }
  }

  function removeMarkerFromInput(ref) {
    if (!els.input || !ref || !ref.autoMarker) return;
    var v = String(els.input.value || "");
    var marker = "[" + ref.label + "]";
    var at = v.indexOf(marker);
    if (at < 0) return;
    var from = at > 0 && v.charAt(at - 1) === " " ? at - 1 : at;
    els.input.value = v.slice(0, from) + v.slice(at + marker.length);
  }

  function renameMarkerInInput(ref, nextLabel) {
    if (!els.input || !ref || !ref.autoMarker) return true;
    var v = String(els.input.value || "");
    var oldMarker = "[" + ref.label + "]";
    var at = v.indexOf(oldMarker);
    if (at < 0) return false;
    els.input.value = v.slice(0, at) + "[" + nextLabel + "]" + v.slice(at + oldMarker.length);
    return true;
  }

  function removeAnchorRef(id) {
    var gone = null;
    state.anchorRefs = state.anchorRefs.filter(function (r) {
      if (r.id === id) { gone = r; return false; }
      return true;
    });
    if (gone) removeMarkerFromInput(gone);
    renderAnchorRefs();
  }

  function clearAnchorRefs() {
    if (!state.anchorRefs.length) return;
    state.anchorRefs.slice().forEach(removeMarkerFromInput);
    state.anchorRefs = [];
    renderAnchorRefs();
  }

  // 发送时快照本次引用的锚点 [{id,label}]；应用成功后随同一事务移除，
  // 放弃/失败/过期则原样保留。
  function anchorIdsForPending() {
    return (state.anchorRefs || []).map(function (r) {
      return { id: r.id, label: r.label };
    }).filter(function (r) { return r.id; });
  }

  // 固定下栏不切换上半栏的工具 tab，也不抢输入焦点。
  function revealAiTab() {
    try {
      var panel = document.getElementById("panel-ai") ||
        document.getElementById("panel-assistant-ai");
      if (!panel) return;
      panel.classList.remove("hidden");
      panel.dispatchEvent(new CustomEvent("ai:reveal", { bubbles: true }));
    } catch (e) { /* ignore */ }
  }

  // 即使没有输入正文，也追加新的引用；只补入尚不存在的标记，保留用户原文和光标。
  function appendMarkerToInput(label) {
    if (!els.input) return false;
    var v = String(els.input.value || "");
    var marker = "[" + label + "]";
    if (v.indexOf(marker) >= 0) return false;
    els.input.value = (v ? v.replace(/\s+$/, "") + " " : "") + marker;
    return true;
  }

  function elementNames(ids) {
    var names = [];
    (ids || []).forEach(function (id) {
      var el = null;
      try { el = g.FigDoc && typeof g.FigDoc.get === "function" ? g.FigDoc.get(g.App.doc, id) : null; }
      catch (e) { el = null; }
      names.push(el && el.name ? String(el.name) : String(id));
    });
    return names;
  }

  /**
   * AiPanel.appendAnchorRef(anchor) — 新建锚点后由 Editor/Anchors 调用。
   * 在输入框追加 "[n]" 引用标记（幂等，不重复追加），并在输入框上方展示
   * [n] @id、元素名称与坐标 chip；不抢占输入焦点，不修改文档。
   */
  AiPanel.appendAnchorRef = function (anchor) {
    if (!anchor || !anchor.id) return false;
    var id = String(anchor.id);
    if (state.anchorTombstones[id]) {
      toast("锚点引用已失效（" + id + "）；请从当前文档重新明确选择锚点", { type: "error" });
      return false;
    }
    for (var i = 0; i < state.anchorRefs.length; i++) {
      if (state.anchorRefs[i].id === id) return true;
    }
    var ids = Array.isArray(anchor.element_ids) ? anchor.element_ids.slice() : [];
    var label = String(anchor.label != null ? anchor.label : id);
    state.anchorRefs.push({
      id: id,
      label: label,
      bbox_mm: anchor.bbox_mm || null,
      element_ids: ids,
      element_names: elementNames(ids),
      autoMarker: appendMarkerToInput(label)
    });
    renderAnchorRefs();
    revealAiTab();
    return true;
  };

  function findElement(id) {
    requireApp();
    var el = g.FigDoc && typeof g.FigDoc.get === "function"
      ? g.FigDoc.get(g.App.doc, String(id)) : null;
    if (!el) throw new Error("找不到要发送给 AI 的元素：" + id);
    return el;
  }

  function elementBbox(id) {
    try {
      return g.FigDoc && typeof g.FigDoc.bbox === "function"
        ? g.FigDoc.bbox(g.App.doc, id, { recursive: true }) : null;
    } catch (e) { return null; }
  }

  function sameIdSet(a, b) {
    return Array.isArray(a) && a.length === b.length &&
      b.every(function (id) { return a.indexOf(id) >= 0; });
  }

  function editorSelectionBbox(ids) {
    var union = null;
    for (var i = 0; i < ids.length; i++) {
      var b = elementBbox(ids[i]);
      if (!b) return null;
      if (!union) union = { x: b.x, y: b.y, w: b.w, h: b.h };
      else {
        var x2 = Math.max(union.x + union.w, b.x + b.w);
        var y2 = Math.max(union.y + union.h, b.y + b.h);
        union.x = Math.min(union.x, b.x);
        union.y = Math.min(union.y, b.y);
        union.w = x2 - union.x;
        union.h = y2 - union.y;
      }
    }
    if (!union) return null;
    ["x", "y", "w", "h"].forEach(function (k) {
      union[k] = Math.round(union[k] * 1000) / 1000;
    });
    return union;
  }

  function sameEditorBbox(a, b) {
    return !!(a && b) && Math.abs(a.x - b.x) < 0.01 && Math.abs(a.y - b.y) < 0.01 &&
      Math.abs(a.w - b.w) < 0.01 && Math.abs(a.h - b.h) < 0.01;
  }

  function anchorForSelection(ids) {
    var list = docAnchorList();
    for (var i = 0; i < list.length; i++) {
      var a = list[i];
      if (a && a.id && !state.anchorTombstones[a.id] && sameIdSet(a.element_ids, ids)) return a;
    }
    var exact = editorSelectionBbox(ids);
    for (var j = 0; j < list.length; j++) {
      var b = list[j];
      if (b && b.id && !state.anchorTombstones[b.id] && sameEditorBbox(b.bbox_mm, exact)) return b;
    }
    return null;
  }

  function referenceError(err) {
    var text = err && err.message ? err.message : String(err);
    setProgressBusy("");
    setProgressPhase("model_error", text);
    toast(text, { type: "error" });
    return null;
  }

  /** 右键发送：定位选区，复用匹配锚点；没有时才经 Anchors 真实提交一次。 */
  AiPanel.referenceElement = function (elementId) {
    return Promise.resolve().then(function () {
      requireApp();
      var id = String(elementId || "");
      findElement(id);
      var current = typeof g.App.selection === "function" ? g.App.selection() : [];
      var ids = current.length > 1 && current.indexOf(id) >= 0 ? current.slice() : [id];
      ids.forEach(findElement);
      g.App.select(ids);
      var existing = anchorForSelection(ids);
      if (existing) {
        AiPanel.appendAnchorRef(existing);
        return existing;
      }
      if (!g.Anchors || typeof g.Anchors.addFromSelection !== "function") {
        throw new Error("锚点功能未加载，无法从选区创建引用");
      }
      return Promise.resolve(g.Anchors.addFromSelection()).then(function (created) {
        if (!created) throw new Error("未能创建锚点，请检查选区是否具有有效包围盒");
        // addFromSelection 已回调 appendAnchorRef；仅在旧宿主未回调时补一次。
        if (!state.anchorRefs.some(function (r) { return r.id === created.id; })) {
          AiPanel.appendAnchorRef(created);
        }
        return created;
      });
    }).catch(referenceError);
  };

  /** 已存在锚点直接引用：不再创建锚点，也不重复提交。 */
  AiPanel.referenceAnchor = function (anchorId) {
    return Promise.resolve().then(function () {
      requireApp();
      var id = String(anchorId || "");
      var anchor = docAnchorList().filter(function (a) { return a && a.id === id; })[0];
      if (!anchor) throw new Error("找不到要发送给 AI 的锚点：" + id);
      // 当前文档中的一次明确点击可以再次引用撤销后恢复的原 id；旧自动引用不会因此复活。
      delete state.anchorTombstones[id];
      if (!AiPanel.appendAnchorRef(anchor)) throw new Error("该锚点引用已失效，请重新选择");
      return anchor;
    }).catch(referenceError);
  };

  /** AiPanel.clearAnchorRefs() — 清除本次 [n] 引用（不动已创建的锚点） */
  AiPanel.clearAnchorRefs = clearAnchorRefs;

  /** doc:changed 后登记 id tombstone、同步引用，并只移除失效的自动标记。 */
  function syncAnchorRefsWithDoc() {
    var docId = String(g.App && g.App.doc && g.App.doc.id || "");
    if (state.anchorLedgerDocId !== docId) {
      clearAnchorRefs();
      state.anchorLedgerDocId = docId;
      state.knownAnchorIds = {};
      state.anchorTombstones = {};
    }
    var byId = {};
    var currentIds = {};
    docAnchorList().forEach(function (a) {
      if (!a || !a.id) return;
      byId[a.id] = a;
      currentIds[a.id] = String(a.label != null ? a.label : a.id);
    });
    Object.keys(state.knownAnchorIds).forEach(function (id) {
      if (!currentIds[id]) state.anchorTombstones[id] = true;
    });
    state.knownAnchorIds = currentIds;

    var next = [];
    var changed = false;
    var removed = [];
    var renameFailures = [];
    state.anchorRefs.forEach(function (r) {
      var a = byId[r.id];
      if (!a || state.anchorTombstones[r.id]) {
        changed = true;
        removed.push(r);
        removeMarkerFromInput(r);
        return;
      }
      var label = String(a.label != null ? a.label : r.id);
      if (label !== r.label && !renameMarkerInInput(r, label)) {
        changed = true;
        removed.push(r);
        renameFailures.push("[" + r.label + "] → [" + label + "]");
        return;
      }
      var bbox = a.bbox_mm || null;
      if (label !== r.label || bbox !== r.bbox_mm) changed = true;
      var ids = Array.isArray(a.element_ids) ? a.element_ids.slice() : [];
      next.push({ id: r.id, label: label, bbox_mm: bbox,
        element_ids: ids, element_names: elementNames(ids), autoMarker: r.autoMarker });
    });
    if (changed || next.length !== state.anchorRefs.length) {
      state.anchorRefs = next;
      renderAnchorRefs();
    }
    if (removed.length) {
      toast("已移除 " + removed.length + " 个失效锚点引用；剩余有效编号保持不变", { type: "info" });
    }
    if (renameFailures.length) {
      toast("以下锚点自动标记已失效并移出引用，请重新明确选择：" + renameFailures.join("、"), { type: "error" });
    }
  }

  /** AiPanel.anchorRefs() -> 当前引用的浅拷贝（供测试/其他模块读取） */
  AiPanel.anchorRefs = function () {
    return state.anchorRefs.slice();
  };

  /**
   * AiPanel.hasPendingWork() -> bool —— 供文档同步与版本冲突保护判断：
   * 请求进行中、有待应用 AI 操作预览或待处理审阅意见时，都不能静默刷新文档。
   */
  AiPanel.hasPendingWork = function () {
    return !!state.busy || !!state.applying ||
      !!(state.pendingOps && state.pendingOps.length) ||
      !!(state.reviewItems && state.reviewItems.length);
  };

  // ------------------------------------------------------------------
  // conversation（自然语言问答与编辑预览共用记录，但请求路径严格分开）
  // ------------------------------------------------------------------
  var CHAT_HISTORY_TURNS = 5;
  var CHAT_HISTORY_BYTES = 12 * 1024;
  var MAX_MESSAGES = 60;

  function appendMessage(message) {
    state.messages.push(message);
    if (state.messages.length > MAX_MESSAGES) {
      state.messages = state.messages.slice(state.messages.length - MAX_MESSAGES);
    }
    renderConversation();
    return message;
  }

  function renderConversation() {
    if (!els.chatLog) return;
    els.chatLog.textContent = "";
    if (!state.messages.length) {
      els.chatLog.appendChild(h("div", {
        className: "ai-chat-hint",
        style: "color:#6b7280;font-size:12px;line-height:1.55;padding:8px;user-select:text;",
        text: "直接说想改什么，例如“把坐标轴字号调大一点”“把散点换成蓝色”。AI 会先给出修改方案，你点“同意并修改”后才会改图。AI 依据的是这张图的结构和样式数值，不是屏幕截图。"
      }));
      placePendingCard();
      return;
    }
    state.messages.forEach(function (m, mi) {
      var isUser = m.role === "user";
      var isError = m.role === "error";
      var label = isUser ? "你" : (m.role === "assistant" ? "AI" : "操作状态");
      if (isError) label = "未能获得模型回复";
      var row = h("div", {
        className: "ai-message ai-message-" + m.role,
        "data-message-role": m.role,
        "data-message-kind": m.kind || "local",
        "data-message-status": m.status || "done",
        style: "margin:6px 0;display:flex;justify-content:" + (isUser ? "flex-end" : "flex-start") + ";"
      });
      var children = [
        h("div", { style: "font-size:10px;color:#64748b;margin-bottom:3px;display:flex;align-items:center;gap:6px;", }, [
          h("span", { text: label + (m.kind === "edit" ? " · 编辑预览" : "") }),
          m.historyOmitted && mi === state.messages.length - 1 && !isError
            ? h("span", { text: "本次已省略较早对话", title: "仅随请求发送最近的完整问答，本地记录仍可查看。" }) : null,
          (!isUser && m.status === "done" && typeof m.text === "string" && m.text)
            ? h("button", {
                type: "button", text: "复制", "data-action": "copy-message",
                "data-message-index": String(mi),
                style: "padding:0 6px;font-size:10px;cursor:pointer;line-height:1.4;",
                onClick: function () { AiPanel.copyMessage(mi); }
              }) : null
        ]),
        h("div", { style: "white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;line-height:1.55;" +
          "user-select:text;-webkit-user-select:text;cursor:text;",
          text: m.text || "" })
      ];
      if (isError && m.kind === "chat" && state.lastChatError === m && !state.busy) {
        children.push(h("button", {
          type: "button", text: "重试这次问答", "data-action": "retry-chat",
          style: "margin-top:6px;padding:2px 10px;cursor:pointer;font-size:11px;",
          onClick: function () {
            var p = (m.retryVia === "send") ? AiPanel.retrySend() : AiPanel.retryChat();
            p.catch(function () {});
          }
        }));
      }
      row.appendChild(h("div", {
        style: "max-width:94%;box-sizing:border-box;padding:7px 9px;border-radius:8px;" +
          (isUser ? "background:#dcecff;color:#172b4d;" :
            (isError ? "background:#fff1f0;color:#a51d1d;border:1px solid #ffd0cc;" :
              "background:#f3f4f6;color:#1f2937;border:1px solid #e5e7eb;"))
      }, children));
      els.chatLog.appendChild(row);
    });
    placePendingCard();
    els.chatLog.scrollTop = els.chatLog.scrollHeight;
  }

  function setActionsBusy(busy) {
    [els.sendBtn, els.reviewBtn].forEach(function (btn) {
      if (btn) btn.disabled = !!busy;
    });
  }

  // ------------------------------------------------------------------
  // R05：停止等待
  //
  // 点击后使本次请求身份失效：在途/后续响应一律丢弃，不再生成可应用
  // 预览；进行中的分组请求不再发出。后端没有取消接口时不声称「已取消
  // 模型请求」，只如实显示「已停止等待」；模型请求可能仍在服务端完成，
  // 但其结果不会再显示或应用。
  // ------------------------------------------------------------------
  AiPanel.stopWaiting = function () {
    if (!state.busy && !state.applying) return false;
    if (state.applying) {
      // 正在写入文档的操作不可中断（原子提交），只停止等待模型结果。
      toast("正在写入文档的操作不可中断；本次仅停止等待模型结果", { type: "info" });
    }
    askSeq += 1;   // 使 ask() 的生成身份失效：其 then/finally 检查后自弃
    reviewSeq += 1;
    var wasBusy = state.busy;
    state.busy = false;
    stopProgressPolling();
    setActionsBusy(false);
    setProgressBusy("");
    if (wasBusy) {
      setProgressPhase("offline", "已停止等待：模型结果（如仍在途）将被丢弃，不会显示或应用");
      appendMessage({ role: "local", kind: "edit", status: "done",
        text: "已停止等待模型结果。后端未提供取消接口时不声称已取消请求；在途结果已被丢弃。" });
    }
    renderPending();
    return true;
  };

  function boundedValue(value, depth) {
    if (value == null || typeof value === "boolean" || typeof value === "number") return value;
    if (typeof value === "string") return value.length > 500 ? value.slice(0, 499) + "…" : value;
    if (depth <= 0) return "[省略]";
    if (Array.isArray(value)) return value.slice(0, 20).map(function (v) { return boundedValue(v, depth - 1); });
    if (typeof value !== "object") return String(value);
    var out = {};
    Object.keys(value).slice(0, 40).forEach(function (k) {
      if (k === "apiKey" || k === "authorization") return;
      out[k] = boundedValue(value[k], depth - 1);
    });
    return out;
  }

  function emptyChartSlot(chart) {
    var inline = chart && chart.data && chart.data.inline;
    var rows = Array.isArray(inline) ? inline
      : (inline && Array.isArray(inline.rows) ? inline.rows : []);
    return !chart || !chart.chartType || !rows.length;
  }

  function chartSummary(chart, id) {
    if (emptyChartSlot(chart)) {
      return "### " + id +
        "（空图位：尚未放入图表，没有曲线、数据或系列；不要对它改系列样式）";
    }
    if (!chart || typeof chart !== "object") return null;
    var out = {};
    Object.keys(chart).forEach(function (k) {
      if (k !== "data") out[k] = boundedValue(chart[k], 4);
    });
    var data = chart.data || {};
    var inline = data.inline;
    var rows = Array.isArray(inline) ? inline
      : (inline && Array.isArray(inline.rows) ? inline.rows : []);
    var columns = inline && !Array.isArray(inline) && Array.isArray(inline.columns)
      ? inline.columns.slice(0, 40)
      : (rows.length && rows[0] && typeof rows[0] === "object" && !Array.isArray(rows[0])
        ? Object.keys(rows[0]).slice(0, 40) : []);
    out.data_summary = {
      row_count: rows.length,
      columns: columns,
      has_external_data: !!data.ref
    };
    return out;
  }

  function elementSummary(el) {
    var emptyChart = el.type === "chart" && emptyChartSlot(el.chart);
    var out = {
      id: el.id, type: el.type, name: el.name || "",
      transform: boundedValue(el.transform || null, 2),
      style: emptyChart ? null : boundedValue(el.style || null, 3),
      parent_id: el.parent_id || null,
      children: Array.isArray(el.children) ? el.children.slice(0, 40) : []
    };
    if (el.type === "text") out.text = String(el.text || "").slice(0, 500);
    if (el.type === "chart") out.chart = chartSummary(el.chart, el.id);
    if (el.statistics && !emptyChart) out.declared_statistics = boundedValue(el.statistics, 4);
    return out;
  }

  function buildChatContext() {
    var doc = g.App.doc;
    var selection = typeof g.App.selection === "function" ? g.App.selection() : [];
    var refs = state.anchorRefs.map(function (r) {
      var current = docAnchorList().filter(function (a) { return a && a.id === r.id; })[0] || r;
      var ids = Array.isArray(current.element_ids) ? current.element_ids : (r.element_ids || []);
      return {
        role: "用户通过右键/选框指定的原生文档区域",
        id: current.id, label: current.label,
        bbox_mm: current.bbox_mm || null,
        bbox_norm: current.bbox_norm || null,
        element_ids: ids,
        element_names: elementNames(ids),
        note: current.note || ""
      };
    });
    var checks = [];
    if (g.FigPresets && typeof g.FigPresets.check === "function") {
      try {
        var result = g.FigPresets.check(doc);
        checks = ((result && result.warnings) || []).slice(0, 24).map(function (w) {
          return { code: w.code || "", severity: w.severity || "",
            element_id: w.element_id || null, message: w.message || "" };
        });
      } catch (e) { checks = []; }
    }
    var profile = null;
    if (typeof g.App.currentJournal === "function") {
      var p = g.App.currentJournal();
      if (p) profile = { id: p.id || null, name: p.name || "", width_mm: p.width_mm,
        height_mm: p.height_mm, base_font_pt: p.base_font_pt,
        min_font_pt: p.min_font_pt, dpi_min: p.dpi_min };
    }
    return {
      scope: "figure_conversation_not_edit_not_science_argument_audit",
      evidence_limits: "依据结构化 FigureDocument 和可计算检查；未直接观察渲染像素，未证明原始数据完整性或统计正确性。",
      document: {
        id: doc.id, title: doc.title || "", canvas: doc.canvas || {},
        journal_profile: profile,
        panels: boundedValue(doc.panels || [], 3),
        anchors: boundedValue(doc.anchors || [], 3),
        elements: (doc.elements || []).slice(0, 80).map(elementSummary)
      },
      selected_element_ids: selection,
      referenced_anchors: refs,
      computable_layout_checks: checks
    };
  }

  function chatHistory() {
    var history = state.messages.filter(function (m) {
      return m.kind === "chat" && m.status === "done" &&
        ((m.role === "user" && m.text.trim()) || (m.role === "assistant" && m.text.trim()));
    }).map(function (m) {
      return { role: m.role, content: m.modelContent || m.text };
    });
    // Budget only complete prior turns. A failed request may leave a trailing
    // user message; retries append the current instruction separately, once.
    var messages = [], omitted = false, used = 2; // outer JSON array brackets
    var encoder = typeof TextEncoder === "function" ? new TextEncoder() : null;
    for (var i = history.length - 1; i > 0; i--) {
      if (history[i].role !== "assistant" || history[i - 1].role !== "user") continue;
      var user = history[i - 1], answer = history[i];
      if (messages.length >= CHAT_HISTORY_TURNS * 2 ||
          user.content.length + answer.content.length > CHAT_HISTORY_BYTES) {
        omitted = true;
        break;
      }
      var json = JSON.stringify([user, answer]);
      var size = encoder ? encoder.encode(json).length
        : encodeURIComponent(json).replace(/%[\dA-F]{2}/g, "x").length;
      used += size - 2 + (messages.length ? 1 : 0); // unwrap this pair and count its separator
      if (used > CHAT_HISTORY_BYTES) {
        omitted = true;
        break;
      }
      messages.unshift(user, answer);
      i--;
    }
    return { messages: messages, omitted: omitted };
  }

  function routedChatText(text) {
    var map = refMap();
    var keys = refKeys(text, map);
    return keys.length ? rewriteGroup(text, keys, map) : text;
  }

  function runChat(text, isRetry) {
    requireApp();
    if (state.busy) return Promise.reject(new Error("正在处理上一条请求，请稍候"));
    state.busy = true;
    setActionsBusy(true);
    state.lastChatText = text;
    state.lastChatError = null;
    var routed = routedChatText(text);
    var history = chatHistory();
    if (!isRetry) {
      appendMessage({ role: "user", kind: "chat", status: "done",
        text: text, modelContent: routed });
      if (els.input) els.input.value = "";
    }
    var active = {
      role: "assistant", kind: "chat", status: "waiting",
      historyOmitted: history.omitted,
      text: "正在等待模型回复…（尚未生成评价，也未修改文档）"
    };
    state.activeChatMessage = active;
    appendMessage(active);
    setProgressBusy("正在整理图中文档与最近对话");
    setProgressPhase("local_answer", "准备自然语言请求，不生成编辑操作");

    var rid = null;
    return Promise.resolve().then(function () {
      if (configKind() === "bridge" && g.Settings && typeof g.Settings.reserveRequestId === "function") {
        rid = g.Settings.reserveRequestId("chat");
      }
      var system = [
        "你是科研绘图编辑器里的对话助手。用户在讨论当前这张图，不是在要求你输出 EditOp，也不是在要求自动改图。",
        "请用自然、具体、克制的中文先回答问题，再据需要给少量布局/可读性建议；不要输出 JSON 或代码块。",
        "你可以讨论整体排版是否协调、图表面板、字号、颜色、布局与已声明的统计呈现；机制图只讨论视觉流程是否清楚，不认定机制或实验结论正确。",
        "回答只能依据所给结构化 FigureDocument、引用的原生元素/锚点 bbox/style/chart/statistics、期刊 profile 和可计算告警。",
        "你没有直接看到渲染像素，也不能证明原始数据完整、单位可比、统计方法适当或结论成立；涉及时必须明确这些边界。",
        "统计字段是作者已声明的信息，不是重新计算或独立核验的事实。不要编造未记录的数据、显著性、样本量或来源。",
        "此问答与整图科学问题/多面板证据作用的论证工作不同，也不是逐条修复的 AI 审阅；不要宣称通过论文审美、投稿或科学正确性验收。",
        "当前结构化上下文：" + JSON.stringify(buildChatContext())
      ].join("\n");
      if (history.omitted) system += "\n部分早期对话已省略。若本次问题缺少必要的上下文，请向用户核实。";
      var messages = [{ role: "system", content: system }].concat(history.messages,
        [{ role: "user", content: routed }]);
      setProgressPhase(configKind() === "off" ? "offline" : "model_pending",
        configKind() === "off" ? "当前没有可用模型，不能生成 AI 评价" : "正在等待 AI 回复",
        { rid: rid });
      startProgressPolling(rid, 0, 0);
      return g.FigAI.chat(messages, { json: false });
    }).then(function (res) {
      if (!res || typeof res.text !== "string" || !res.text.trim()) {
        logAi("ai.reply.parse_fail", rid, { mode: "chat", error: "模型返回结构异常" });
        throw new Error("模型返回结构异常：自然语言问答要求非空 {text}，未生成评价");
      }
      var answer = { text: res.text.trim() };
      logAi("ai.reply.parse_ok", rid, { mode: "chat" });
      active.role = "assistant";
      active.status = "done";
      active.text = answer.text;
      state.lastMode = "model";
      state.lastChatError = null;
      setBadge("model", "", "chat");
      setProgressPhase("model_complete", "自然语言回复已返回；未生成编辑操作，文档未修改", { rid: rid });
      renderConversation();
      return answer;
    }).catch(function (err) {
      var msg = configKind() === "off"
        ? "当前没有可用模型连接，未生成 AI 评价。请在「设置」里连接 DSH 或填写 API Key。"
        : ((g.FigAI && g.FigAI.explainError) ? g.FigAI.explainError(err)
          : (err && err.message ? err.message : String(err)));
      active.role = "error";
      active.status = "error";
      active.text = msg + "。本次没有获得 AI 回复；可检查连接后重试。";
      state.lastChatError = active;
      var chatCause = classifyChatError(err, msg);
      if (chatCause.kind === "bridge-down" || /bridge/i.test(chatCause.kind)) {
        logAi("ai.request.bridge_error", rid, { error: chatCause.detail || msg });
      } else if (/timeout|timed.?out/i.test((chatCause.kind || "") + " " + msg)) {
        logAi("ai.request.timeout", rid, { error: chatCause.detail || msg });
      }
      setBadge(chatCause.kind, chatCause.detail, "chat");
      setProgressPhase(chatCause.kind === "bridge-down" ? "bridge_error" : "model_error",
        chatCause.detail, { rid: rid });
      renderConversation();
      throw err;
    }).finally(function () {
      stopProgressPolling();
      if (rid && g.Settings && typeof g.Settings.releaseRequestId === "function") {
        g.Settings.releaseRequestId(rid);
      }
      state.busy = false;
      state.activeChatMessage = null;
      setActionsBusy(false);
      setProgressBusy("");
      renderConversation();
    });
  }

  /** AiPanel.chat(instruction) -> Promise<{text}>；绝不回退成虚构的模型评价。 */
  AiPanel.chat = function (instruction) {
    var text = String(instruction == null ? (els.input ? els.input.value : "") : instruction).trim();
    if (!text) return Promise.reject(new Error("请先输入想讨论的问题"));
    if (!g.FigAI || typeof g.FigAI.chat !== "function") {
      var err = new Error("AI 功能未加载，无法请求模型");
      toast(err.message, { type: "error" });
      return Promise.reject(err);
    }
    return runChat(text, false);
  };

  AiPanel.retryChat = function () {
    if (!state.lastChatText) return Promise.reject(new Error("没有可重试的问答"));
    if (!g.FigAI || typeof g.FigAI.chat !== "function") {
      return Promise.reject(new Error("AI 功能未加载，无法重试"));
    }
    return runChat(state.lastChatText, true);
  };

  AiPanel.chatMessages = function () {
    return state.messages.map(function (m) {
      return { role: m.role, kind: m.kind, status: m.status, text: m.text };
    });
  };

  // ------------------------------------------------------------------
  // H2：复制 —— navigator.clipboard 优先，失败退回 execCommand
  // ------------------------------------------------------------------
  function copyTextToClipboard(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).then(function () { return true; })
        .catch(function () { return legacyCopy(text); });
    }
    return Promise.resolve(legacyCopy(text));
  }
  function legacyCopy(text) {
    try {
      var ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      var ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return !!ok;
    } catch (e) { return false; }
  }

  /** AiPanel.copyMessage(index) —— 复制某条已完成消息的文本 */
  AiPanel.copyMessage = function (index) {
    var m = state.messages[index];
    if (!m || typeof m.text !== "string" || !m.text) {
      toast("没有可复制的内容", { type: "info" });
      return Promise.resolve(false);
    }
    return copyTextToClipboard(m.text).then(function (ok) {
      if (ok) toast("已复制", { type: "success" });
      else toast("复制失败，请手动选择文本复制", { type: "error" });
      return ok;
    });
  };

  /** AiPanel.copyAll() —— 复制整段对话（你：… / AI：…） */
  AiPanel.copyAll = function () {
    var lines = [];
    state.messages.forEach(function (m) {
      if (!m || typeof m.text !== "string" || !m.text.trim()) return;
      var who = m.role === "user" ? "你" : (m.role === "assistant" ? "AI" : "操作状态");
      lines.push(who + "：" + m.text);
    });
    if (!lines.length) {
      toast("没有可复制的内容", { type: "info" });
      return Promise.resolve(false);
    }
    return copyTextToClipboard(lines.join("\n\n")).then(function (ok) {
      if (ok) toast("已复制", { type: "success" });
      else toast("复制失败，请手动选择文本复制", { type: "error" });
      return ok;
    });
  };

  // ------------------------------------------------------------------
  // core actions
  // ------------------------------------------------------------------

  function modeFractionText(segments, mode) {
    if (!segments || !segments.length) return mode === "model" ? "DeepSeek 模型" : "离线规则";
    var modelCount = segments.filter(function (s) { return s.mode === "model"; }).length;
    var total = segments.length;
    if (modelCount === total) return "DeepSeek 模型（" + total + "/" + total + " 组）";
    if (!modelCount) return "离线规则（0/" + total + " 组模型）";
    return "混合（模型 " + modelCount + "/" + total + " 组，离线规则 " +
      (total - modelCount) + "/" + total + " 组）";
  }

  // 多组请求逐段保留真实来源；只有全模型才是 model，全离线才是 fallback。
  function mergeResults(results, segments) {
    var ops = [];
    var expl = [];
    var modelCount = 0;
    var resultCount = 0;
    results.forEach(function (r) {
      if (!r) return;
      resultCount += 1;
      (Array.isArray(r.ops) ? r.ops : []).forEach(function (op) { if (op) ops.push(op); });
      if (r.explanation) expl.push(r.explanation);
      if (r.mode === "model") modelCount += 1;
    });
    var mode = resultCount && modelCount === resultCount ? "model" :
      (modelCount ? "mixed" : "fallback");
    return { ops: ops, explanation: expl.join("\n"), mode: mode,
      segments: (segments || []).slice() };
  }

  /** AiPanel.ask(instruction) -> Promise<{ops, explanation, mode}> */
  AiPanel.ask = function (instruction) {
    requireApp();
    var text = String(instruction == null ? (els.input ? els.input.value : "") : instruction).trim();
    if (!text) return Promise.reject(new Error("请输入自然语言指令"));
    if (state.busy || state.applying) return Promise.reject(new Error("正在处理上一条请求，请稍候"));
    var generation = ++askSeq;
    state.busy = true;
    setActionsBusy(true);
    appendMessage({ role: "user", kind: "edit", status: "done", text: text });
    if (els.input) els.input.value = "";
    setProgressBusy("AI 编辑请求进行中（阶段实时更新，非百分比）");
    setProgressPhase("local_answer", "构建编辑请求前，先收集选区与结构化文档");

    // [n] 引用路由：编号映射 -> 剥离首尾自动追加的标记 -> 按编号拆分子句 ->
    // 每组把编号改写为原生 "@<锚点id>" 后单独请求。单编号/无编号指令退化为
    // 一次请求，行为与从前一致。
    var map = refMap();
    var workText = text;
    if (Object.keys(map.num).length || Object.keys(map.label).length) {
      var stripped = stripEdgeMarkers(text, map);
      if (stripped !== text) workText = stripped;
    }
    var groups = splitByRefs(workText, map);
    var requestVersion = captureDocumentVersion(g.App.doc);
    var pendingAnchorIds = anchorIdsForPending();
    var reqs = groups.map(function (gp, gi) {
      return {
        groupIndex: gi + 1,
        groupTotal: groups.length,
        payload: {
          doc: requestVersion.doc,
          instruction: gp.keys.length ? rewriteGroup(gp.text, gp.keys, map) : gp.text,
          anchors: (requestVersion.doc && requestVersion.doc.anchors) || [],
          selection: (typeof g.App.selection === "function") ? g.App.selection() : []
        }
      };
    });

    var t0 = Date.now();
    var results = [];
    var segments = [];
    var requestIds = [];
    var chain = Promise.resolve();
    reqs.forEach(function (rq) {
      chain = chain.then(function () {
        if (generation !== askSeq) return;
        // 桥路径下登记本组专属 request_id（进度互不覆盖）；离线/直连不登记。
        var rid = null;
        if (configKind() === "bridge" && g.Settings &&
            typeof g.Settings.reserveRequestId === "function") {
          rid = g.Settings.reserveRequestId("ask");
        }
        if (rid) requestIds.push(rid);
        setProgressPhase(rid ? "model_pending" : (configKind() === "off" ? "offline" : "model_pending"),
          rid ? "已提交模型请求，等待响应" : (configKind() === "direct" ? "直连模型请求中" : "离线规则生成操作"),
          { gi: rq.groupIndex, gt: rq.groupTotal, rid: rid });
        startProgressPolling(rid, rq.groupIndex, rq.groupTotal);
        var groupT0 = Date.now();
        return g.FigAI.requestOps(rq.payload).then(function (res) {
          if (generation === askSeq) stopProgressPolling();
          if (rid && g.Settings && typeof g.Settings.releaseRequestId === "function") {
            g.Settings.releaseRequestId(rid);
          }
          results.push(res);
          if (res && res.fallback_stage === "validate") {
            logAi("ai.reply.parse_fail", rid, { error: res.fallback_reason || "" });
            logAi("ai.op.validation_fail", rid, { errors: res.fallback_reason || "" });
          } else if (res && res.mode === "model") {
            logAi("ai.reply.parse_ok", rid, { mode: "ops" });
          }
          if (res && (res.repaired || res.fallback_stage === "validate")) {
            logAi("ai.self_correction.attempted", rid, { first_error: res.first_problem || res.fallback_reason || "" });
            logAi("ai.self_correction.result", rid, {
              ok: !!res.repaired, error: res.repaired ? null : (res.fallback_reason || "")
            });
          }
          var segment = {
            groupIndex: rq.groupIndex, groupTotal: rq.groupTotal,
            mode: res && res.mode === "model" ? "model" : "fallback", error: "", errorKind: ""
          };
          if (res && res.repaired) {
            res.explanation = (res.explanation || "") + "（模型首次输出未通过操作格式检查：" +
              res.first_problem + "；已请模型自我修正一次，修正结果仍需你确认后才会应用）";
          }
          if (segment.mode === "fallback" && res && res.fallback_stage === "validate") {
            segment.error = res.fallback_reason;
            segment.errorKind = "parse-error";
          } else if (segment.mode === "fallback" && res && res.fallback_stage === "request") {
            var failed = lastRecordSince(groupT0);
            if (failed) {
              var segCause = classifyChatFailure(failed.errKind || "other",
                failed.message || "", failed.timeoutMs || 0);
              if (segCause.kind === "bridge-down") {
                logAi("ai.request.bridge_error", rid, { error: segCause.detail || "" });
              } else if (/timeout|timed.?out/i.test((segCause.kind || "") + " " + (segCause.detail || ""))) {
                logAi("ai.request.timeout", rid, { error: segCause.detail || "" });
              }
              segment.errorKind = segCause.kind;
              segment.error = segCause.detail;
            } else {
              segment.error = res.fallback_reason || "";
              segment.errorKind = "model-error";
            }
          } else if (segment.mode === "fallback") {
            var segmentCause = fallbackCause(groupT0);
            if (segmentCause.kind !== "fallback" && segmentCause.kind !== "offline") {
              segment.error = segmentCause.detail || badgeDef(segmentCause.kind).text;
              segment.errorKind = segmentCause.kind;
            }
          }
          segments.push(segment);
          if (generation === askSeq && rq.groupIndex < rq.groupTotal) {
            setProgressPhase("parse", "本组返回完成，准备下一组请求",
              { gi: rq.groupIndex, gt: rq.groupTotal, rid: rid });
          }
        }, function (err) {
          if (generation === askSeq) stopProgressPolling();
          if (rid && g.Settings && typeof g.Settings.releaseRequestId === "function") {
            g.Settings.releaseRequestId(rid);
          }
          throw err;
        });
      });
    });
    return chain.then(function () {
      var res = mergeResults(results, segments);
      if (generation !== askSeq) return res;
      setProgressBusy("");
      setProgressPhase("parse", "解析模型输出");
      state.lastMode = res.mode;
      var errorCause = null;
      if (res.mode === "model") {
        setBadge("model", "", "ask");
      } else if (res.mode === "mixed") {
        var failedSegment = segments.filter(function (s) { return !!s.error; })[0];
        if (failedSegment) {
          errorCause = { kind: failedSegment.errorKind, detail: failedSegment.error };
          setBadge("mixed", failedSegment.error, "ask");
          toast(failedSegment.error, { type: "error", ms: 8000 });
        } else {
          setBadge("mixed", modeFractionText(segments, "mixed"), "ask");
        }
      } else {
        var cause = segments.length === 1 && segments[0].error
          ? { kind: segments[0].errorKind, detail: segments[0].error } : fallbackCause(t0);
        setBadge(cause.kind, cause.detail, "ask");
        // 内核静默回退不代表没有发生错误：桥/直连失败、响应不可解析都要如实可见。
        if (cause.kind !== "fallback" && cause.kind !== "offline") {
          errorCause = cause;
          toast(cause.detail || badgeShortText(), { type: "error", ms: 8000 });
        }
      }
      state.pendingOps = Array.isArray(res.ops) ? res.ops : [];
      state.pendingRequestId = requestIds.length ? requestIds[requestIds.length - 1] : null;
      state.pendingExplanation = res.explanation || "";
      state.pendingInstruction = text;
      state.pendingVersion = requestVersion;
      state.pendingStale = !documentVersionIsCurrent(requestVersion);
      state.pendingMode = res.mode;
      state.pendingSegments = segments.slice();
      state.pendingAnchorIds = pendingAnchorIds;
      // R05：在基线副本上构建真实渲染的前后图形预览（不写正式文档）。
      // 基线以 requestVersion.doc 为准（生成时的版本），与过期检查同源。
      state.pendingPreview = state.pendingOps.length && !state.pendingStale
        ? AiPanel.buildVisualPreview(requestVersion.doc, state.pendingOps)
        : null;
      renderPending();
      if (state.pendingOps.length) {
        logAi("ai.plan.shown", state.pendingRequestId, {
          request_ids: requestIds, operation_count: state.pendingOps.length
        });
      }
      if (state.pendingOps.length) {
        // intents 预览：绝不在「应用」前显示已完成/已写入。
        if (state.pendingStale) {
          setProgressPhase("apply_error", "文档在生成期间已变化；旧预览已禁用，请放弃并重新生成");
        } else if (res.mode === "model") {
          setProgressPhase("review_wait", "共 " + state.pendingOps.length +
            " 条操作待确认；点「应用」才会写入文档");
        } else if (res.mode === "mixed") {
          setProgressPhase("review_wait", modeFractionText(segments, "mixed") + "；共 " +
            state.pendingOps.length + " 条操作待确认" +
            (errorCause ? "；离线组错误：" + errorCause.detail : ""));
        } else if (errorCause) {
          setProgressPhase(errorCause.kind === "bridge-down" ? "bridge_error" : "model_error",
            (errorCause.detail || badgeShortText()) +
            "｜已回退离线规则，以下 " + state.pendingOps.length + " 条操作仅为预览");
        } else {
          setProgressPhase("offline", "离线规则生成 " + state.pendingOps.length +
            " 条操作预览；点「应用」才会写入文档");
        }
      } else {
        setProgressPhase(res.mode === "model" ? "model_complete" : "offline",
          res.explanation || (res.mode === "mixed" ? modeFractionText(segments, "mixed") + "；没有生成可应用的操作" : "没有生成可应用的操作"));
      }
      if (!state.pendingOps.length) {
        toast(res.explanation || "没有生成可应用的操作，请补充或澄清指令", { type: "info" });
      }
      var messagePrefix = res.mode === "mixed"
        ? "分组编辑预览：" + modeFractionText(segments, "mixed") + "；共 "
        : (res.mode === "model" ? "模型" : "离线规则") + "生成了 ";
      appendMessage({
        role: res.mode === "model" ? "assistant" : "local", kind: "edit", status: "done",
        text: messagePrefix + state.pendingOps.length +
          " 条编辑操作预览，尚未写入文档。" +
          (segments.filter(function (s) { return !!s.error; }).map(function (s) {
            return "\n第 " + s.groupIndex + "/" + s.groupTotal + " 组离线回退错误：" + s.error;
          }).join("")) +
          (res.explanation ? "\n" + res.explanation : "") +
          "\n请在下方“编辑预览与审阅结果”中确认或放弃。"
      });
      if (els.taskDetails && state.pendingOps.length) els.taskDetails.open = true;
      return res;
    }).catch(function (err) {
      if (generation === askSeq) {
        var msg = (g.FigAI && g.FigAI.explainError) ? g.FigAI.explainError(err)
          : (err && err.message ? err.message : String(err));
        setProgressPhase("model_error", msg);
        appendMessage({ role: "error", kind: "edit", status: "error",
          text: "编辑请求失败：" + msg + "；文档未修改。" });
        toast(msg, { type: "error" });
      }
      throw err;
    }).finally(function () {
      if (generation !== askSeq) return;
      state.busy = false;
      setProgressBusy("");
      stopProgressPolling();
      setActionsBusy(!!state.applying);
    });
  };

  // ------------------------------------------------------------------
  // H2：统一「发送」入口 —— 对话 + 可执行修改方案
  // ------------------------------------------------------------------

  function chatChecksAndProfile() {
    var ctx = buildChatContext();
    return {
      checks: (ctx && ctx.computable_layout_checks) || [],
      journalProfile: (ctx && ctx.document && ctx.document.journal_profile) || null
    };
  }

  function showAssistPlan(res, requestVersion, instructionText, mode, anchorIds, requestId) {
    var ops = Array.isArray(res && res.ops) ? res.ops : [];
    if (!ops.length) return false;
    var pv = AiPanel.buildVisualPreview(requestVersion.doc, ops);
    if (!pv || !pv.ok) {
      var why = pv && pv.error ? pv.error : "未知错误";
      var active = state.activeChatMessage;
      if (active) {
        active.text = (active.text || "") +
          "\n\n（修改方案没能通过检查：" + why + "。图没有改动。）";
        renderConversation();
      }
      return false;
    }
    state.pendingOps = ops;
    state.pendingRequestId = requestId || null;
    state.pendingExplanation = "";
    state.pendingInstruction = instructionText;
    state.pendingVersion = requestVersion;
    state.pendingStale = !documentVersionIsCurrent(requestVersion);
    state.pendingMode = mode || "model";
    state.pendingSegments = [];
    state.pendingAnchorIds = anchorIds ? anchorIds.slice() : null;
    state.pendingPreview = pv;
    renderPending();
    logAi("ai.plan.shown", requestId, { operation_count: ops.length });
    return true;
  }

  /** AiPanel.send(instruction[, isRetry]) -> Promise<{reply, ops, mode}> */
  AiPanel.send = function (instruction, isRetry) {
    requireApp();
    var text = String(instruction == null ? (els.input ? els.input.value : "") : instruction).trim();
    if (!text) return Promise.reject(new Error("请先输入内容"));
    if (state.busy || state.applying) return Promise.reject(new Error("正在处理上一条请求，请稍候"));
    var generation = ++askSeq;
    state.busy = true;
    setActionsBusy(true);
    var routed = routedChatText(text);
    state.lastChatText = text;
    state.lastChatError = null;
    var requestVersion = captureDocumentVersion(g.App.doc);
    var anchorIdsAtSend = anchorIdsForPending();
    var doc = requestVersion.doc;
    var selection = (typeof g.App.selection === "function") ? g.App.selection() : [];
    var history = chatHistory(); // 不含本条（本条尚未追加）
    var cp = chatChecksAndProfile();

    if (!isRetry) {
      if (state.pendingOps && state.pendingOps.length) {
        clearPending();
        appendMessage({ role: "local", kind: "chat", status: "done",
          text: "上一份没有执行的修改方案已作废。" });
      }
      appendMessage({ role: "user", kind: "chat", status: "done",
        text: text, modelContent: routed });
      if (els.input) els.input.value = "";
    }
    var active = {
      role: "assistant", kind: "chat", status: "waiting",
      historyOmitted: history.omitted,
      text: "正在等待 AI 回复…（图还没有任何改动）"
    };
    state.activeChatMessage = active;
    appendMessage(active);
    setProgressBusy("AI 请求进行中（阶段实时更新，非百分比）");
    setProgressPhase("local_answer", "收集选区与结构化文档上下文");

    function finishBusy() {
      if (generation !== askSeq) return;
      state.busy = false;
      state.activeChatMessage = null;
      stopProgressPolling();
      setActionsBusy(!!state.applying);
      setProgressBusy("");
      renderConversation();
    }

    // ---- 无模型：内置规则 fallback ----
    if (configKind() === "off") {
      var fb = { ops: [], explanation: "" };
      try {
        fb = g.FigAI.fallbackOps({ doc: doc, instruction: routed,
          anchors: (doc && doc.anchors) || [], selection: selection }) || fb;
      } catch (e) { fb = { ops: [], explanation: "" }; }
      var fbOps = Array.isArray(fb.ops) ? fb.ops : [];
      if (!fbOps.length) {
        var emsg = "当前没有可用的 AI 模型，内置规则也没有识别出可以执行的修改。" +
          "请在「设置」里连接 DSH 或填写 API Key。";
        active.role = "error"; active.status = "error"; active.text = emsg;
        active.retryVia = "send";
        state.lastChatError = active;
        setBadge("offline", emsg, "chat");
        setProgressPhase("offline", emsg);
        renderConversation();
        finishBusy();
        return Promise.reject(new Error(emsg));
      }
      var fbpv = AiPanel.buildVisualPreview(doc, fbOps);
      if (!fbpv || !fbpv.ok) {
        var fwhy = fbpv && fbpv.error ? fbpv.error : "未知错误";
        active.role = "assistant"; active.status = "done";
        active.text = "当前没有连接 AI 模型，下面是按内置规则识别出的修改：" +
          (fb.explanation || "") +
          "\n\n（修改方案没能通过检查：" + fwhy + "。图没有改动。）";
        setBadge("offline", "", "chat");
        setProgressPhase("offline", "已按内置规则给出方案说明；图没有改动");
        renderConversation();
        finishBusy();
        return Promise.resolve({ reply: active.text, ops: [], mode: "fallback" });
      }
      state.pendingOps = fbOps;
      state.pendingExplanation = "当前没有连接 AI 模型，下面是按内置规则识别出的修改：" +
        (fb.explanation || "");
      state.pendingInstruction = text;
      state.pendingVersion = requestVersion;
      state.pendingStale = !documentVersionIsCurrent(requestVersion);
      state.pendingMode = "fallback";
      state.pendingSegments = [];
      state.pendingAnchorIds = anchorIdsAtSend.slice();
      state.pendingPreview = fbpv;
      active.role = "assistant"; active.status = "done";
      active.text = "当前没有连接 AI 模型，已按内置规则生成修改方案（见下方），确认后才会改图。";
      setBadge("offline", "", "chat");
      setProgressPhase("review_wait", "已按内置规则给出修改方案，等你确认；图还没有改动");
      renderPending();
      renderConversation();
      finishBusy();
      return Promise.resolve({ reply: active.text, ops: fbOps, mode: "fallback" });
    }

    // ---- 有模型：requestAssist ----
    var rid = null;
    return Promise.resolve().then(function () {
      if (configKind() === "bridge" && g.Settings &&
          typeof g.Settings.reserveRequestId === "function") {
        rid = g.Settings.reserveRequestId("chat");
      }
      setProgressPhase("model_pending", "等待 AI 回复（reply + ops）", { rid: rid });
      startProgressPolling(rid, 0, 0);
      return g.FigAI.requestAssist({
        doc: doc, instruction: routed,
        anchors: (doc && doc.anchors) || [],
        selection: selection, history: history.messages, historyOmitted: history.omitted,
        chartPart: (g.App.ui && g.App.ui.chartPart) || null,
        checks: cp.checks, journalProfile: cp.journalProfile
      });
    }).then(function (res) {
      if (generation !== askSeq) return res;
      stopProgressPolling();
      if (rid && g.Settings && typeof g.Settings.releaseRequestId === "function") {
        g.Settings.releaseRequestId(rid);
      }
      var reply = (res && typeof res.reply === "string") ? res.reply : "";
      logAi("ai.reply.parse_ok", rid, { mode: "assist" });
      if (res && res.ops_error) {
        logAi("ai.op.validation_fail", rid, { errors: res.ops_error });
        logAi("ai.self_correction.attempted", rid, { error: res.ops_error });
        logAi("ai.self_correction.result", rid, { ok: false, error: res.ops_error });
      } else {
        if (res && res.repaired) {
          logAi("ai.self_correction.attempted", rid, { first_error: res.first_problem || "" });
          logAi("ai.self_correction.result", rid, { ok: true });
        }
      }
      if (res && res.ops_error) {
        reply += "\n\n（这次的修改方案没有通过检查，已省略。可以换个说法再试一次。）";
      }
      active.role = "assistant"; active.status = "done"; active.text = reply;
      state.lastMode = "model"; state.lastChatError = null;
      setBadge("model", "", "chat");
      var ops = Array.isArray(res && res.ops) ? res.ops : [];
      if (ops.length) {
        var shown = showAssistPlan(res, requestVersion, text, "model", anchorIdsAtSend, rid);
        if (shown) {
          setProgressPhase("review_wait", "已给出修改方案，等你确认；图还没有改动");
        } else {
          setProgressPhase("model_complete", "已回复；图没有改动");
        }
      } else {
        setProgressPhase("model_complete", "已回复；图没有改动");
      }
      renderConversation();
      return res;
    }).catch(function (err) {
      if (generation === askSeq) {
        var msg = (g.FigAI && g.FigAI.explainError) ? g.FigAI.explainError(err)
          : (err && err.message ? err.message : String(err));
        active.role = "error"; active.status = "error";
        active.text = msg + "。本次没有获得 AI 回复；可检查连接后重试。";
        active.retryVia = "send";
        state.lastChatError = active;
        var sendCause = classifyChatError(err, msg);
        if (sendCause.kind === "bridge-down" || /bridge/i.test(sendCause.kind)) {
          logAi("ai.request.bridge_error", rid, { error: sendCause.detail || msg });
        } else if (/timeout|timed.?out/i.test((sendCause.kind || "") + " " + msg)) {
          logAi("ai.request.timeout", rid, { error: sendCause.detail || msg });
        }
        setBadge(sendCause.kind, sendCause.detail, "chat");
        setProgressPhase(sendCause.kind === "bridge-down" ? "bridge_error" : "model_error",
          sendCause.detail, { rid: rid });
        renderConversation();
      }
      throw err;
    }).finally(function () {
      finishBusy();
    });
  };

  /** AiPanel.retrySend() —— 仅重试最近一次失败的发送，不重复追加用户消息 */
  AiPanel.retrySend = function () {
    if (!state.lastChatText) return Promise.reject(new Error("没有可重试的请求"));
    return AiPanel.send(state.lastChatText, true);
  };

  /** AiPanel.applyPending() —— 用户点「同意并修改」才写入文档 */
  AiPanel.applyPending = function () {
    if (state.applying) return state.applying;
    if (!state.pendingOps || !state.pendingOps.length) {
      toast("没有待应用的 AI 操作", { type: "info" });
      return Promise.resolve({ doc: g.App.doc, applied: 0 });
    }
    requireApp();
    if (state.pendingStale || !documentVersionIsCurrent(state.pendingVersion)) {
      state.pendingStale = true;
      renderPending();
      var staleError = new Error("AI 预览已过期：文档在生成后发生变化，未写入任何操作。请放弃并重新生成");
      setProgressBusy("");
      setProgressPhase("apply_error", staleError.message);
      toast(staleError.message, { type: "error" });
      return Promise.reject(staleError);
    }
    var ops = state.pendingOps;
    // R05：优先提交预览冻结的物化操作（新 ID/模板物化结果与预览一致）；
    // 无图形预览（如空操作/预览失败）时回退原 ops，仍走同一校验。
    var pv = state.pendingPreview;
    var commitOps = pv && pv.ok && Array.isArray(pv.materializedOps) && pv.materializedOps.length
      ? pv.materializedOps : ops;
    // 本次请求引用的锚点随同一事务移除：一次 Ctrl+Z 同时恢复修改与锚点；
    // 方案自身已删除的锚点不重复加 op，已不存在的锚点跳过。
    var removedAnchorLabels = [];
    var pendingAnchors = Array.isArray(state.pendingAnchorIds) ? state.pendingAnchorIds : [];
    if (pendingAnchors.length) {
      var liveAnchorIds = {};
      ((g.App.doc && g.App.doc.anchors) || []).forEach(function (a) {
        if (a && a.id) liveAnchorIds[a.id] = true;
      });
      var planRemoves = {};
      commitOps.forEach(function (op) {
        if (op && op.op === "remove_anchor") {
          var aid = op.anchor && op.anchor.id ? op.anchor.id :
            (typeof op.id === "string" && op.id ? op.id : null);
          if (aid) planRemoves[aid] = true;
        }
      });
      var anchorOps = [];
      pendingAnchors.forEach(function (ref) {
        if (ref && ref.id && liveAnchorIds[ref.id] && !planRemoves[ref.id]) {
          anchorOps.push({ op: "remove_anchor", anchor: { id: ref.id },
            reason: "AI 修改应用后清除本次引用的锚点" });
          removedAnchorLabels.push("[" + (ref.label != null ? ref.label : ref.id) + "]");
        }
      });
      if (anchorOps.length) commitOps = commitOps.concat(anchorOps);
    }
    var label = "AI：" + (state.pendingInstruction || "编辑指令").slice(0, 40);
    return beginApply(function () {
      setProgressBusy("正在修改图…");
      setProgressPhase("applying", "正在执行 " + commitOps.length + " 项修改");
      return doCommit(commitOps, { label: label, source: "ai" }).then(function (r) {
        if (r && r.applied > 0) {
          var n = r.applied;
          logAi("ai.applied", state.pendingRequestId, { operation_count: n });
          if (state.pendingOps === ops) clearPending();
          setProgressPhase("applied_done", "已写入文档（" + n + " 条操作）");
          var anchorNote = removedAnchorLabels.length
            ? "，本次使用的锚点 " + removedAnchorLabels.join("、") + " 已清除" : "";
          appendMessage({ role: "local", kind: "edit", status: "done",
            text: "已按方案修改 " + n + " 项" + anchorNote + "。不满意可以按 Ctrl+Z 撤销。" });
          if (removedAnchorLabels.length) clearAnchorRefs();
          return r;
        }
        setProgressPhase("apply_error", "操作校验未通过或目标不存在；待应用操作已保留，可修改后重试");
        toast("操作未能应用，请检查目标是否存在", { type: "error" });
        return r;
      }).catch(function (err) {
        setProgressPhase("apply_error", err && err.message ? err.message : String(err));
        throw err;
      });
    });
  };

  /** AiPanel.discardPending(text?) — text 可选自定义本地说明 */
  AiPanel.discardPending = function (text) {
    logAi("ai.discarded", state.pendingRequestId, {
      operation_count: state.pendingOps ? state.pendingOps.length : 0
    });
    clearPending();
    clearProgress();
    appendMessage({ role: "local", kind: "edit", status: "done",
      text: typeof text === "string" && text ? text :
        "已放弃这份修改方案，图没有变化。" });
  };

  /** 测试钩子：注入一份待执行方案（等价于 requestOps 成功后的 pending 态），
   *  供标签页切换「作废未执行方案」等 UI 测试使用；不走网络。 */
  AiPanel.__setPendingForTest = function (ops) {
    state.pendingOps = Array.isArray(ops) ? ops.slice() : [];
    state.pendingVersion = captureDocumentVersion(g.App.doc);
    state.pendingStale = false;
    state.pendingMode = "model";
    state.pendingSegments = [];
    state.pendingPreview = null;
    renderPending();
  };

  function blobToDataURL(blob) {
    return new Promise(function (resolve, reject) {
      var fr = new FileReader();
      fr.onload = function () { resolve(String(fr.result)); };
      fr.onerror = function () { reject(new Error("读取栅格图像失败（FileReader 出错）")); };
      fr.readAsDataURL(blob);
    });
  }

  /** AiPanel.review() -> Promise<{items, mode}> */
  AiPanel.review = function () {
    requireApp();
    if (state.busy || state.applying) return Promise.reject(new Error("正在处理上一条请求，请稍候"));
    var generation = ++reviewSeq;
    var kind = configKind();
    var withImage = kind === "direct";
    if (withImage && (!g.FigExport || typeof g.FigExport.toRasterBlob !== "function")) {
      return Promise.reject(new Error("图像导出功能未加载，无法生成画布图像"));
    }
    var requestVersion = captureDocumentVersion(g.App.doc);
    state.busy = true;
    setActionsBusy(true);
    if (els.taskDetails) els.taskDetails.open = true;
    setProgressBusy("AI 审阅进行中（阶段实时更新，非百分比）");
    setProgressPhase("collect", withImage
      ? "正在栅格化画布作为审阅输入"
      : (kind === "off" ? "离线审阅不生成截图，仅使用结构化文档与规则检查"
        : "DSH 桥仅支持文本：本次不发送截图，仅使用结构化文档与规则检查"));

    var dpi = (g.App.canvas && g.App.canvas() && g.App.canvas().dpi) || 300;
    var t0 = Date.now();
    var reviewRequestId = null;
    return Promise.resolve()
      .then(function () {
        if (!withImage) return null;
        return g.FigExport.toRasterBlob(requestVersion.doc, { format: "png", dpi: dpi })
          .then(blobToDataURL);
      })
      .then(function (dataUrl) {
        if (generation !== reviewSeq) return { items: [], mode: "fallback" };
        setProgressPhase("collect", withImage
          ? "审阅输入已就绪，准备模型请求"
          : "无截图的结构化审阅上下文已就绪，未声称视觉审阅");
        var request = {
          doc: requestVersion.doc,
          imageDataUrl: withImage ? dataUrl : null,
          journalPreset: (typeof g.App.currentJournal === "function") ? g.App.currentJournal() : null
        };
        if (g.SciencePanel && typeof g.SciencePanel.reviewContext === "function") {
          request.checkResult = g.SciencePanel.reviewContext();
        }
        var rid = null;
        if (kind === "bridge" && g.Settings &&
            typeof g.Settings.reserveRequestId === "function") {
          rid = g.Settings.reserveRequestId("review");
        }
        reviewRequestId = rid;
        setProgressPhase(rid || kind === "direct" ? "model_pending" : "offline",
          rid ? "已提交审阅请求，等待模型响应" : (kind === "direct" ? "直连模型请求中" : "离线规则审阅"),
          { rid: rid });
        startProgressPolling(rid, 0, 0);
        return g.FigAI.requestReview(request).then(function (res) {
          stopProgressPolling();
          if (rid && g.Settings && typeof g.Settings.releaseRequestId === "function") {
            g.Settings.releaseRequestId(rid);
          }
          if (generation === reviewSeq) {
            setProgressBusy("");
            setProgressPhase("parse", "解析审阅意见");
          }
          if (res && res.fallback_stage === "validate") {
            logAi("ai.reply.parse_fail", rid, { mode: "review", error: res.fallback_reason || "" });
          } else if (res && res.mode === "model") {
            logAi("ai.reply.parse_ok", rid, { mode: "review" });
          }
          if (res && (res.repaired || res.fallback_stage === "validate")) {
            logAi("ai.self_correction.attempted", rid, { first_error: res.first_problem || res.fallback_reason || "" });
            logAi("ai.self_correction.result", rid, {
              ok: !!res.repaired, error: res.repaired ? null : (res.fallback_reason || "")
            });
          }
          return res;
        }, function (err) {
          stopProgressPolling();
          if (rid && g.Settings && typeof g.Settings.releaseRequestId === "function") {
            g.Settings.releaseRequestId(rid);
          }
          throw err;
        });
      })
      .then(function (res) {
        if (generation !== reviewSeq) return res;
        state.lastMode = res.mode;
        var errorCause = null;
        if (res.mode === "model") {
          setBadge("model", "", "ask");
        } else {
          // 与 ask 分段同一契约：validate=输出不可解析；request=调用失败，
          // 由最近一次 chat 记录区分超时（未断开）与真实断开。
          var cause;
          if (res.fallback_stage === "validate") {
            cause = { kind: "parse-error",
              detail: res.fallback_reason || "模型响应无法解析，已回退" };
          } else {
            cause = fallbackCause(t0);
            if (res.fallback_stage === "request") {
              // 与分段/聊天同一分类：以最近一次 chat 记录为准（超时≠断开，
              // 桥已应答的 HTTP/模型错误是 model-error 而非 bridge-down）。
              var rec = lastRecordSince(t0);
              if (rec) {
                cause = classifyChatFailure(rec.errKind || "other",
                  rec.message || res.fallback_reason || "", rec.timeoutMs || 0);
              } else if ((cause.kind === "fallback" || cause.kind === "offline") &&
                  res.fallback_reason) {
                cause = { kind: "model-error", detail: res.fallback_reason };
              }
            }
          }
          if (res.fallback_stage === "request") {
            if (cause.kind === "bridge-down") {
              logAi("ai.request.bridge_error", reviewRequestId, { error: cause.detail || "" });
            } else if (/timeout|timed.?out/i.test((cause.kind || "") + " " + (cause.detail || ""))) {
              logAi("ai.request.timeout", reviewRequestId, { error: cause.detail || "" });
            }
          }
          setBadge(cause.kind, cause.detail, "ask");
          if (cause.kind !== "fallback" && cause.kind !== "offline") {
            errorCause = cause;
            toast("审阅回退离线：" + (cause.detail || badgeShortText()),
              { type: "error", ms: 8000 });
          }
        }
        state.reviewItems = Array.isArray(res.items) ? res.items.filter(Boolean) : [];
        state.reviewVersion = requestVersion;
        state.reviewStale = !documentVersionIsCurrent(requestVersion);
        renderReview();
        if (state.reviewStale) {
          setProgressPhase("apply_error", "文档在审阅生成期间已变化；旧审阅结果已禁用，请重新审阅");
        } else if (state.reviewItems.length) {
          if (res.mode === "model") {
            setProgressPhase("review_wait", (withImage ? "" : "无截图结构化审阅；") +
              "共 " + state.reviewItems.length + " 条意见待处理；单条「应用」才会写入文档");
          } else if (errorCause) {
            setProgressPhase(errorCause.kind === "bridge-down" ? "bridge_error" : "model_error",
              "审阅回退：" + (errorCause.detail || badgeShortText()) +
              "｜以下 " + state.reviewItems.length + " 条意见来自离线规则");
          } else {
            setProgressPhase("offline", "离线审阅共 " + state.reviewItems.length +
              " 条意见；单条「应用」才会写入文档");
          }
        } else {
          setProgressPhase(res.mode === "model" ? "model_complete" : "offline",
            withImage ? "审阅完成：没有发现问题" : "结构化审阅未发现问题；未进行像素级视觉审美验收");
        }
        if (!state.reviewItems.length) {
          toast(withImage ? "审阅完成：没有发现问题" : "结构化审阅未发现问题；未进行像素级视觉审美验收",
            { type: "success" });
        }
        return res;
      })
      .catch(function (err) {
        if (generation === reviewSeq) {
          var msg = (g.FigAI && g.FigAI.explainError) ? g.FigAI.explainError(err)
            : (err && err.message ? err.message : String(err));
          if (/timeout|timed.?out/i.test(msg)) logAi("ai.request.timeout", reviewRequestId, { error: msg });
          else if (/bridge/i.test(msg)) logAi("ai.request.bridge_error", reviewRequestId, { error: msg });
          setProgressPhase("model_error", msg);
          toast("审阅失败：" + msg, { type: "error" });
        }
        throw err;
      })
      .finally(function () {
        if (generation !== reviewSeq) return;
        state.busy = false;
        setProgressBusy("");
        stopProgressPolling();
        setActionsBusy(!!state.applying);
      });
  };

  // ------------------------------------------------------------------
  // mount
  // ------------------------------------------------------------------
  AiPanel.mount = function (panelEl) {
    if (!panelEl) throw new Error("AiPanel.mount：panelEl 不能为空");
    els.root = panelEl;
    panelEl.textContent = "";
    panelEl.style.display = "flex";
    panelEl.style.flexDirection = "column";
    panelEl.style.minHeight = "0";
    panelEl.style.height = "100%";
    panelEl.style.boxSizing = "border-box";
    panelEl.style.overflow = "hidden";
    ensureProgressStyles();

    var titleBtn = IS_ASSISTANT_PAGE ? h("button", {
      text: "打开主工作台", title: "回到完整编辑器（同一绘图服务的主窗口）",
      style: "padding:2px 10px;cursor:pointer;font-size:12px;white-space:nowrap;",
      onClick: function () {
        try { window.open("/", "figure-workbench"); } catch (e) { /* ignore */ }
      }
    }) : null;
    var title = h("div", {
      style: "display:flex;align-items:center;gap:6px;margin-bottom:5px;flex:0 0 auto;white-space:nowrap;"
    }, [
      h("strong", { text: "AI 对话" }),
      els.badge = h("span", { text: "当前模式：未调用" }),
      h("span", { style: "flex:1;" }),
      els.copyAllBtn = h("button", {
        id: "ai-copy-all", text: "复制全部", title: "复制整段对话记录",
        style: "padding:1px 8px;font-size:11px;cursor:pointer;white-space:nowrap;",
        onClick: function () { AiPanel.copyAll(); }
      }),
      titleBtn
    ]);
    AiPanel.refreshStatus();

    els.chatLog = h("div", {
      id: "ai-chat-log", role: "log", "aria-live": "polite",
      style: "flex:1 1 auto;min-height:48px;overflow-y:auto;overflow-x:hidden;padding:2px 3px;" +
        "border:1px solid #e3e7ed;border-radius:6px;background:#fff;" +
        "user-select:text;-webkit-user-select:text;cursor:text;"
    });

    els2.busyBar = h("div", { className: "ai-busy-track" }, [
      h("div", { className: "ai-busy-fill" })
    ]);
    els2.busyLabel = h("span", { style: "font-size:11px;color:#475569;white-space:nowrap;" });
    els2.stopBtn = h("button", {
      id: "ai-stop-waiting", text: "停止等待",
      title: "停止接收模型结果：在途响应将被丢弃，不会生成可应用预览；后端未提供取消接口时不声称已取消请求",
      style: "padding:1px 8px;font-size:11px;cursor:pointer;flex:0 0 auto;",
      onClick: function () { AiPanel.stopWaiting(); }
    });
    els2.busyRow = h("div", {
      style: "display:none;align-items:center;gap:8px;margin:5px 0 3px 0;flex:0 0 auto;"
    }, [els2.busyBar, els2.busyLabel, els2.stopBtn]);
    els2.chip = h("span", { className: "ai-phase-chip", text: "" });
    els2.detail = h("span", { style: "font-size:11px;color:#64748b;", text: "" });
    els2.phaseRow = h("div", {
      style: "display:none;align-items:center;gap:6px;margin:4px 0;flex-wrap:wrap;flex:0 0 auto;"
    }, [els2.chip, els2.detail]);
    els2.wrap = h("div", { style: "display:none;flex:0 0 auto;" }, [els2.busyRow, els2.phaseRow]);
    renderProgress();

    els.input = h("textarea", {
      id: "ai-chat-input", maxLength: "4000",
      placeholder: "说说想怎么改这张图，或者直接提问。右键画布元素可以「发送给 AI」指定对象。Enter 发送，Shift+Enter 换行",
      style: "width:100%;height:58px;box-sizing:border-box;font-size:13px;margin-top:6px;resize:none;flex:0 0 auto;"
    });
    els.input.addEventListener("keydown", function (evt) {
      if (evt.key !== "Enter") return;
      if (evt.shiftKey) return;                 // Shift+Enter 换行
      if (evt.isComposing || evt.keyCode === 229) return; // 输入法组字中不发送
      evt.preventDefault();
      onAction(AiPanel.send());
    });
    els.refChips = h("div", {
      className: "ai-anchor-refs",
      style: "display:none;flex-wrap:wrap;gap:4px;margin-top:4px;align-items:center;" +
        "max-height:52px;overflow-y:auto;flex:0 0 auto;"
    });

    function onAction(promise) {
      promise.catch(function (err) {
        if (err) toast(err.message || String(err), { type: "error" });
      });
    }
    els.sendBtn = h("button", {
      id: "ai-send-btn", text: "发送", title: "发送：由指令生成回复与可执行修改方案，确认后才改图",
      style: "padding:4px 12px;cursor:pointer;white-space:nowrap;font-weight:bold;",
      onClick: function () { onAction(AiPanel.send()); }
    });
    els.reviewBtn = h("button", {
      id: "ai-review-btn", text: "检查整图", title: "检查整图：独立审阅当前画布、布局、可读性与统计声明",
      style: "padding:4px 10px;cursor:pointer;white-space:nowrap;",
      onClick: function () { onAction(AiPanel.review()); }
    });
    var actions = h("div", {
      style: "display:flex;gap:5px;flex-wrap:wrap;margin:6px 0;flex:0 0 auto;"
    }, [els.sendBtn, els.reviewBtn]);

    // 方案卡片：作为 #ai-chat-log 的最后一个子节点进入滚动流（见 placePendingCard），
    // 不再是对话记录与输入框之间的独立固定区域。
    els.pendingBox = h("div", {
      "data-plan-card": "true",
      style: "display:none;margin:8px 0;padding:8px 10px;background:#fefce8;" +
        "border:1px solid #fde68a;border-radius:8px;font-size:12px;"
    });
    els.pendingTitleEl = h("div", {
      style: "font-weight:bold;font-size:12px;margin-bottom:4px;color:#1f2937;"
    });
    els.pendingList = h("ol", {
      style: "margin:2px 0 6px 20px;padding:0;font-size:12px;line-height:1.5;"
    });
    els.pendingModeEl = h("div", { style: "margin:2px 0;font-size:11px;color:#92400e;" });
    els.pendingExpEl = h("div", {
      style: "display:none;margin:3px 0;white-space:pre-wrap;font-size:12px;color:#374151;"
    });
    els.pendingSegmentsEl = h("div", {
      "data-pending-segments": "true",
      style: "display:none;margin:3px 0;white-space:pre-wrap;font-size:11px;color:#7c2d12;"
    });
    els.pendingStaleEl = h("div", {
      "data-plan-stale": "true",
      style: "display:none;margin:4px 0;padding:4px 6px;border-radius:4px;" +
        "background:#fef2f2;border:1px solid #fecaca;color:#b91c1c;font-size:11px;"
    });
    els.pendingVisualWrap = h("div", {
      "data-pending-visual": "true",
      style: "display:none;margin:4px 0;"
    });
    els.pendingVisual = h("div", {});
    els.pendingVisualWrap.appendChild(els.pendingVisual);
    els.previewDetails = h("details", {
      "data-plan-preview": "true",
      style: "display:none;margin:4px 0;"
    }, [
      h("summary", { text: "查看修改前后对比", style: "cursor:pointer;color:#475569;font-size:11px;" }),
      els.pendingVisualWrap
    ]);
    els.applyBtn = h("button", { text: "同意并修改", style: "padding:3px 16px;cursor:pointer;font-weight:bold;",
      onClick: function () { onAction(AiPanel.applyPending()); } });
    els.discardBtn = h("button", { text: "不改", style: "padding:3px 16px;cursor:pointer;margin-left:8px;",
      onClick: function () { AiPanel.discardPending(); } });
    els.pendingBtnRow = h("div", { style: "margin-top:6px;" }, [els.applyBtn, els.discardBtn]);
    els.pendingBox.appendChild(els.pendingTitleEl);
    els.pendingBox.appendChild(els.pendingList);
    els.pendingBox.appendChild(els.pendingModeEl);
    els.pendingBox.appendChild(els.pendingSegmentsEl);
    els.pendingBox.appendChild(els.pendingExpEl);
    els.pendingBox.appendChild(els.previewDetails);
    els.pendingBox.appendChild(els.pendingStaleEl);
    els.pendingBox.appendChild(els.pendingBtnRow);

    els.reviewList = h("div", { style: "margin-top:4px;font-size:12px;" });
    els.taskDetails = h("details", {
      style: "flex:0 1 auto;min-height:24px;max-height:180px;overflow-y:auto;margin-top:2px;font-size:12px;"
    }, [
      h("summary", { text: "整图检查结果", style: "cursor:pointer;color:#475569;padding:3px 0;" }),
      h("div", { style: "font-weight:bold;margin-top:4px;", text: "AI 审阅当前图" }),
      els.reviewList
    ]);

    panelEl.appendChild(title);
    panelEl.appendChild(els.chatLog);
    panelEl.appendChild(els2.wrap);
    panelEl.appendChild(els.input);
    panelEl.appendChild(els.refChips);
    panelEl.appendChild(actions);
    panelEl.appendChild(els.taskDetails);

    if (g.App && g.App.doc) syncAnchorRefsWithDoc();
    renderConversation();
    renderPending();
    renderReview();
    renderAnchorRefs();

    if (g.App && typeof g.App.on === "function") {
      g.App.on("doc:changed", function () {
        state.documentEpoch += 1;
        if (state.pendingOps && state.pendingOps.length) state.pendingStale = true;
        if (state.reviewItems.length) state.reviewStale = true;
        syncAnchorRefsWithDoc();
        renderPending();
        renderReview();
      });
    }
  };
})();
