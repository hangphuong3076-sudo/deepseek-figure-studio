/*
 * ViewerBoot — v3 查看器与本地服务 (viewer.py) 的集成层（app/viewer-boot.js）。
 *
 * 职责（PLUGIN-API.md：viewer_static = 编辑 + 导出 + 历史的复核查看器）：
 *   1. 页面加载时优先从 GET /api/current 载入当前 doc（含 history，可撤销）；
 *      服务端暂无文档（200 + exists:false；旧服务端为 404）或服务不在
 *      （如 file:// 直开）时回退为前端新建空文档。
 *   2. doc:changed（包括 commit，不含 boot）是唯一保存入口，发布时同步把
 *      evt.doc debounce POST 回 /api/current，不等待 commit Promise 回调。
 *      GET 提供 save_token，POST 必须带本次保存自己的 base_token；空文档
 *      初次保存使用 null。真正无变化的 commit 不发布事件，也不触发保存。
 *   3. 保存严格串行：A 在途时产生的 B 会在 A 后 drain；响应只确认该请求的
 *      版本和 save_token。失败保留最新未确认文档并明确标脏，不自动无限重试；
 *      409 save_conflict 后禁止本会话继续自动覆盖，需导出备份并刷新核对。
 *      页面关闭/隐藏时只补发最新且未在途的版本；sendBeacon 返回 true 仅
 *      表示浏览器接受排队，绝不据此认定已经落盘。
 *
 * 本文件在 app/store.js 之后、app/main.js 之前加载（index.html 中注明），
 * 同时用于主工作台与常驻 AI 面板的服务接入。挂在 globalThis.ViewerBoot。
 */
(function (global) {
  "use strict";

  var CURRENT_URL = "/api/current";
  var HEALTH_URL = "/api/health";
  var DEBOUNCE_MS = 800;          // 实际 doc:changed 发布后等待回写的防抖时长
  var SAVE_TIMEOUT_MS = 10000;    // 单次回写超时
  var INLINE_BLOB_THRESHOLD = 64 * 1024;
  var inlineHashCache = new WeakMap();
  var serverKnownBlobs = new Set();
  var HEALTH_INTERVAL_MS = 15000; // 后端存活轮询间隔
  var HEALTH_TIMEOUT_MS = 5000;   // 单次健康检查超时
  var BACKEND_DOWN_TEXT =
    "后台服务已断开：保存、导出、拆分和 AI 暂不可用。请从 DSH 重新打开窗口";

  var saveTimer = null;
  var pending = null;             // 最新未发送版本 {doc,version,reason}
  var active = null;              // 当前在途版本，禁止用旧响应确认新文档
  var drainPromise = null;
  var baseToken = null;           // 最后一次由服务端确认的 save_token
  var queuedVersion = 0;
  var acknowledgedVersion = 0;
  var failureToast = null;
  var attached = false;
  var lastSavedAt = 0;
  var dirty = false;
  var saveConflict = null;
  var beaconHeld = false;         // 无响应 beacon 后保持 dirty，不盲目重发同一版本
  var beaconReceipt = null;       // 仅供服务端在条件保存锁内核对此前的补发
  var backendDown = false;        // /api/health 连续不可达 → 常驻横幅
  var healthTimer = null;
  var healthInFlight = false;
  var healthFails = 0;            // 连续失败次数；满 2 次才亮横幅（防抖）
  var healthRecheckTimer = null;
  var backendBanner = null;
  var backendVersionBanner = null;
  var buildMismatch = "";
  var pageBuild = null;
  var expectedHost = null;
  try {
    var meta = global.document && document.querySelector('meta[name="figure-build"]');
    if (meta) pageBuild = {
      build_id: meta.getAttribute("content"), build_protocol: Number(meta.getAttribute("data-protocol"))
    };
  } catch (e) {}
  try {
    var query = new URLSearchParams(global.location.search);
    if (query.has("expect") || query.has("expect_build") || query.has("expect_protocol")) {
      expectedHost = {
        version: query.get("expect"), build_id: query.get("expect_build"),
        build_protocol: Number(query.get("expect_protocol"))
      };
    }
  } catch (e) {}
  // Do not let the first edit or pagehide race a delayed health response.
  if (pageBuild || expectedHost) buildMismatch = "正在核验工作台构建，请稍后再保存。";

  function has(name) {
    return typeof global[name] !== "undefined" && global[name] !== null;
  }

  function msgOf(err) {
    return err && err.message ? err.message : String(err);
  }

  function status(text) {
    if (has("App") && typeof App.status === "function") App.status(text);
  }

  function notifyError(text) {
    if (has("App") && typeof App.error === "function") App.error(text);
    if (has("Ui") && typeof Ui.toast === "function") {
      Ui.toast(text, { type: "error", ms: 8000 });
    }
  }

  function resultState(extra) {
    return {
      ok: !saveConflict && !dirty && !buildMismatch,
      dirty: dirty,
      save_conflict: !!saveConflict,
      version: acknowledgedVersion,
      extra: extra || null
    };
  }

  // ------------------------------------------------------------------
  // 1. 启动载入：GET /api/current 优先，失败回退空文档（由 main.js 兜底）
  // ------------------------------------------------------------------

  async function loadInitialDoc() {
    baseToken = null;
    beaconReceipt = null;
    if (typeof fetch !== "function") return null;
    try {
      var res = await fetch(CURRENT_URL, { cache: "no-store" });
      if (res.status === 404) {
        // 旧版服务端的空态是 404；新版为 200 + exists:false（见下）。
        // 空文档初次保存必须把 base_token 明确发送为 null。
        console.info("[ViewerBoot] 服务端暂无文档，将新建空文档");
        return null;
      }
      if (!res.ok) throw new Error("HTTP " + res.status);
      var j = await res.json();
      if (j && j.ok && j.exists === false) {
        // 显式空态是正常响应（console.info），不是需要警告的异常；
        // baseToken 保持 null，首次保存以 base_token:null 条件写入。
        console.info("[ViewerBoot] 服务端暂无文档（exists:false），将新建空文档");
        return null;
      }
      if (j && j.ok && j.doc && typeof j.doc === "object" && j.doc.canvas) {
        baseToken = typeof j.save_token === "string" ? j.save_token : null;
        status("已从查看器服务载入文档（GET " + CURRENT_URL + "）");
        return j.doc;
      }
      console.warn("[ViewerBoot] /api/current 响应异常，将新建空文档：", j);
      return null;
    } catch (err) {
      // 服务不在时同样从 null 开始；若服务恢复后已有文档，条件保存会返回
      // 409，而不是把可能已经存在的正式文档当作空文档覆盖。
      console.warn("[ViewerBoot] 未能从查看器服务载入文档（" + msgOf(err) +
        "），将新建空文档");
      return null;
    }
  }

  // ------------------------------------------------------------------
  // 2. 条件回写与有界 drain
  // ------------------------------------------------------------------

  function conflictError(payload) {
    var err = new Error("save_conflict：服务端文档已被其他窗口或外部请求替换");
    err.saveConflict = true;
    err.status = 409;
    err.payload = payload || null;
    return err;
  }

  function inlineData(value) {
    return !!value && typeof value === "object" && !Array.isArray(value) &&
      Array.isArray(value.columns) && Array.isArray(value.rows);
  }

  async function packDoc(doc, force) {
    var records = new WeakMap(), blobs = Object.create(null), uploaded = [];
    var seen = new WeakSet(), encoder = new TextEncoder();
    async function scan(value) {
      if (!value || typeof value !== "object" || seen.has(value)) return;
      seen.add(value);
      if (Array.isArray(value)) {
        for (var i = 0; i < value.length; i++) await scan(value[i]);
        return;
      }
      var keys = Object.keys(value);
      for (var i = 0; i < keys.length; i++) {
        var key = keys[i], child = value[key];
        if (key === "inline" && inlineData(child)) {
          var record = inlineHashCache.get(child);
          if (!record) {
            var text = JSON.stringify(child);
            if (encoder.encode(text).byteLength <= INLINE_BLOB_THRESHOLD) continue;
            if (!global.crypto || !global.crypto.subtle) {
              throw new Error("当前浏览器不支持内联数据 SHA-256 保存");
            }
            var digest = await global.crypto.subtle.digest("SHA-256", encoder.encode(text));
            record = {
              hash: Array.from(new Uint8Array(digest)).map(function (b) {
                return b.toString(16).padStart(2, "0");
              }).join(""),
              text: text
            };
            inlineHashCache.set(child, record);
          }
          records.set(child, record);
          if (!serverKnownBlobs.has(record.hash) || force.has(record.hash)) {
            if (!Object.prototype.hasOwnProperty.call(blobs, record.hash)) {
              blobs[record.hash] = record.text;
              uploaded.push(record.hash);
            }
          }
        } else {
          await scan(child);
        }
      }
    }
    await scan(doc);
    var packed = JSON.parse(JSON.stringify(doc, function (key, value) {
      if (key === "inline" && inlineData(value) && records.has(value)) {
        return { "$blob": records.get(value).hash };
      }
      return value;
    }));
    return { doc: packed, blobs: blobs, uploaded: uploaded };
  }

  function postDocPayload(url, payload, extra, requireToken) {
    extra = extra || {};
    var forced = new Set();
    return (async function () {
      for (var attempt = 0; attempt < 2; attempt++) {
        // A tab switch, close or restore is conditional too, but has no doc.
        var packed = payload.doc ? await packDoc(payload.doc, forced) : { uploaded: [] };
        if (buildMismatch) throw new Error(buildMismatch);
        var requestBody = Object.assign({}, payload);
        if (payload.doc) requestBody.doc = packed.doc;
        if (pageBuild) requestBody.expected_build = pageBuild;
        if (packed.uploaded.length) requestBody.blobs = packed.blobs;
        var body = JSON.stringify(requestBody);
        var opts = {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: body
        };
        if (extra.keepalive && new TextEncoder().encode(body).byteLength <= 65536) {
          opts.keepalive = true;
        }
        var ctrl = typeof AbortController === "function" ? new AbortController() : null;
        var timer = null;
        if (ctrl) {
          opts.signal = ctrl.signal;
          timer = setTimeout(function () { ctrl.abort(); }, SAVE_TIMEOUT_MS);
        }
        var res, j;
        try {
          res = await fetch(url, opts);
          j = await res.json().catch(function () { return {}; });
        } finally {
          if (timer) clearTimeout(timer);
        }
        var missing = res.status === 409 && Array.isArray(j && j.missing_blobs)
          ? j.missing_blobs : [];
        if (missing.length && attempt === 0) {
          missing.forEach(function (hash) {
            if (typeof hash === "string") {
              serverKnownBlobs.delete(hash);
              forced.add(hash);
            }
          });
          continue;
        }
        var code = j && (j.error || j.code || j.error_code);
        var namedConflict = j && (j.save_conflict === true || code === "save_conflict" ||
          (code && code.code === "save_conflict"));
        if (res.status === 409 && (namedConflict || !missing.length)) throw conflictError(j);
        if (!res.ok) {
          if (res.status === 412 && j && j.error_code === "BUILD_MISMATCH") {
            setBackendVersion(j);
          }
          var error = new Error("HTTP " + res.status + (code ? "：" + code : ""));
          error.status = res.status;
          throw error;
        }
        if (!j || !j.ok) throw new Error(code ? String(code) : "服务端返回异常");
        if (requireToken && (typeof j.save_token !== "string" || !j.save_token)) {
          throw new Error("保存响应缺少 save_token，未确认后续保存基准");
        }
        packed.uploaded.forEach(function (hash) { serverKnownBlobs.add(hash); });
        return j;
      }
      throw new Error("服务器缺少 blob，重传一次后仍未能保存");
    })();
  }

  function postDoc(doc, reason, token, extra) {
    return postDocPayload(CURRENT_URL, {
      doc: doc,
      reason: reason || "auto",
      base_token: token === undefined ? null : token,
      after_beacon: beaconReceipt || undefined,
      client_saved_at: new Date().toISOString()
    }, extra, true);
  }

  function scheduleSave(doc, reason) {
    queuedVersion += 1;
    pending = { doc: doc, version: queuedVersion, reason: reason || "" };
    dirty = true;
    // beacon 没有响应；只有出现更新版本或用户明确保存时才再次尝试。
    beaconHeld = false;
    if (saveTimer) clearTimeout(saveTimer);
    if (saveConflict) {
      status("修改仅保留在本页：save_conflict 未解决，自动保存已停止");
      return;
    }
    if (buildMismatch) {
      status("修改仅保留在本页，核对工作台构建后请手动保存。");
      return;
    }
    saveTimer = setTimeout(function () {
      ViewerBoot.flush().catch(function () {});
    }, DEBOUNCE_MS);
  }

  function keepLatestAfterFailure(batch) {
    if (!pending || pending.version < batch.version) pending = batch;
    active = null;
    dirty = true;
  }

  function reportFailure(err) {
    var text = "自动回写文档失败（最新修改仍保留在本页，未确认落盘）：" + msgOf(err);
    console.warn("[ViewerBoot] " + text);
    var summary = "自动保存失败，本页修改仍未落盘。" +
      (/children 不一致/.test(text) ? "SVG 分组关系不一致。" : "") + "可点击保存重试。";
    status(summary);
    if (has("Ui") && typeof Ui.toast === "function") {
      if (failureToast && failureToast.toastMessage !== text) failureToast.remove();
      failureToast = Ui.toast(text, { type: "error", summary: summary, ms: 8000 });
    } else notifyError(summary);
    // 保存失败可能意味着后端已退出：立刻补一次健康检查，不等下一个轮询点。
    checkBackendHealth();
  }

  function blockOnConflict(err) {
    saveConflict = err || conflictError();
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
    var text = "保存冲突（save_conflict）：服务端已有更新文档。当前所有修改仍保留在本页，" +
      "自动保存已停止，绝不会自动覆盖；请先用“历史→导出工程”备份，再刷新页面核对并手动合并。";
    console.warn("[ViewerBoot] " + text);
    notifyError(text);
  }

  function flush(opts) {
    opts = opts || {};
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
    if (opts.force) beaconHeld = false;
    if (saveConflict) return Promise.resolve(resultState());
    if (beaconHeld && !opts.force) return Promise.resolve(resultState("beacon-unconfirmed"));
    if (buildMismatch) return Promise.resolve(resultState("build-mismatch"));
    if (drainPromise) return drainPromise;
    if (!pending) return Promise.resolve(resultState());

    drainPromise = (async function () {
      while (pending && !saveConflict) {
        var batch = pending;
        pending = null;
        active = batch;
        dirty = true;
        try {
          // baseToken 在进入本批次时固定；B 必须等待 A 的新令牌后再发送。
          var j = await postDoc(batch.doc, batch.reason || "auto", baseToken, opts);
          baseToken = j.save_token;
          beaconReceipt = null;
          acknowledgedVersion = Math.max(acknowledgedVersion, batch.version);
          active = null;
          if (failureToast) { failureToast.remove(); failureToast = null; }
          lastSavedAt = Date.now();
          dirty = !!pending;
          status("已自动回写文档到查看器服务（" +
            new Date(lastSavedAt).toLocaleTimeString() + "）");
          if (j.path) console.info("[ViewerBoot] 文档已落盘：" + j.path);
        } catch (err) {
          var hasNewer = !!(pending && pending.version > batch.version);
          keepLatestAfterFailure(batch);
          if (err && err.saveConflict) {
            blockOnConflict(err);
            break;
          }
          reportFailure(err);
          // 不重试同一个失败版本；若 A 在途时已产生 B，则仍尝试一次完整
          // 的 B。若服务端其实已写入 A，B 的旧 base_token 会安全地得到 409。
          if (!hasNewer) break;
        }
      }
      return resultState();
    })().catch(function (err) {
      // 非网络异常也不得破坏队列或丢掉最新文档。
      if (active) keepLatestAfterFailure(active);
      dirty = true;
      reportFailure(err);
      return resultState();
    }).finally(function () {
      active = null;
      drainPromise = null;
    });
    return drainPromise;
  }

  // 页面关闭/隐藏前的尽力补发。任何分支都不会清除 pending 或确认版本。
  function flushBeacon() {
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
    if (saveConflict || buildMismatch || !pending) return false;
    if (active || drainPromise) {
      // 在途 A 尚未取得新令牌，不能再发 B，更不能用重复 beacon 让 A 晚于 B。
      status("仍有保存请求在途，最新未确认文档继续保留为本页未保存状态");
      return false;
    }
    if (beaconHeld) return false;

    // Keep at most one unconfirmed beacon. Further edits use the normal
    // response-bearing conditional save, even on another pagehide.
    if (!beaconReceipt && typeof navigator !== "undefined" &&
        typeof navigator.sendBeacon === "function") {
      try {
        var key = null;
        if (pageBuild && global.crypto && typeof global.crypto.getRandomValues === "function") {
          key = Array.from(global.crypto.getRandomValues(new Uint8Array(32)), function (b) {
            return b.toString(16).padStart(2, "0");
          }).join("");
        }
        var body = JSON.stringify({
          doc: pending.doc,
          reason: "pagehide",
          expected_build: pageBuild || undefined,
          base_token: baseToken,
          beacon_id: key || undefined,
          client_saved_at: new Date().toISOString()
        });
        var blob = new Blob([body], { type: "application/json" });
        if (navigator.sendBeacon(CURRENT_URL, blob)) {
          beaconReceipt = key;
          beaconHeld = true;
          dirty = true;
          status("关闭前补发已被浏览器接收，但 sendBeacon=true 不代表已落盘；仍保留未保存标记");
          return true;
        }
      } catch (err) { /* 落到可由响应确认的 keepalive 分支 */ }
    }
    flush({ keepalive: true, force: true }).catch(function () {});
    return false;
  }

  // ------------------------------------------------------------------
  // 2b. 后端存活监视：窗口还开着但 viewer.py 已退出时给出常驻提示。
  //     file:// 直开没有后端可连，不启用；恢复后自动撤下横幅。
  // ------------------------------------------------------------------

  function ensureBackendBanner() {
    if (backendBanner || typeof document === "undefined" || !document.body) return backendBanner;
    backendBanner = document.createElement("div");
    backendBanner.setAttribute("data-backend-down", "true");
    backendBanner.setAttribute("role", "alert");
    backendBanner.textContent = BACKEND_DOWN_TEXT;
    backendBanner.style.cssText =
      "position:fixed;left:50%;top:10px;transform:translateX(-50%);z-index:9999;" +
      "max-width:80%;padding:8px 16px;border-radius:8px;background:#7f1d1d;color:#fff;" +
      "font-size:13px;line-height:1.5;box-shadow:0 2px 10px rgba(0,0,0,.3);display:none;";
    document.body.appendChild(backendBanner);
    return backendBanner;
  }

  function setBackendDown(down) {
    if (down === backendDown) return;
    backendDown = down;
    var banner = ensureBackendBanner();
    if (banner) banner.style.display = down ? "block" : "none";
    if (!down) status("后台服务已恢复连接");
  }

  function setBackendVersion(health) {
    health = health || {};
    function matches(peer) {
      return peer && peer.build_id && peer.build_protocol &&
        peer.build_id === health.build_id && peer.build_protocol === health.build_protocol &&
        (!peer.version || peer.version === health.version);
    }
    function describe(peer) {
      return (peer && peer.version ? peer.version + " / " : "") +
        (peer && peer.build_id || "缺少标识") + " / 协议 " + (peer && peer.build_protocol || "未知");
    }
    // Leave standalone legacy pages without either marker on their original path.
    if ((!pageBuild && !expectedHost && !health.build_id) ||
        (matches(pageBuild) && (!expectedHost || matches(expectedHost)))) {
      buildMismatch = "";
      if (backendVersionBanner) backendVersionBanner.style.display = "none";
      return;
    }
    buildMismatch = "工作台构建无法确认一致，已暂停回写。页面 " + describe(pageBuild) +
      "，服务 " + describe(health) + (expectedHost ? "，插件 " + describe(expectedHost) : "") +
      "。请先通过“历史 → 导出工程”备份本页修改，再重启工作台并核对版本。";
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
    if (typeof document === "undefined" || !document.body) return;
    if (!backendVersionBanner) {
      backendVersionBanner = document.createElement("div");
      backendVersionBanner.setAttribute("role", "alert");
      backendVersionBanner.style.cssText =
        "position:fixed;left:50%;top:10px;transform:translateX(-50%);z-index:10000;" +
        "max-width:85%;padding:10px 16px;border-radius:8px;background:#92400e;color:#fff;" +
        "font-size:13px;line-height:1.5;box-shadow:0 2px 10px rgba(0,0,0,.3);";
      document.body.appendChild(backendVersionBanner);
    }
    backendVersionBanner.textContent = buildMismatch;
    backendVersionBanner.style.overflowWrap = "anywhere";
    backendVersionBanner.style.display = "block";
  }

  function checkBackendHealth() {
    if (healthInFlight || typeof fetch !== "function") return Promise.resolve();
    if (global.location && global.location.protocol === "file:") {
      return Promise.resolve();
    }
    healthInFlight = true;
    var ctrl = typeof AbortController === "function" ? new AbortController() : null;
    var timer = null;
    if (ctrl) timer = setTimeout(function () { ctrl.abort(); }, HEALTH_TIMEOUT_MS);
    return fetch(HEALTH_URL, {
      cache: "no-store",
      signal: ctrl ? ctrl.signal : undefined
    }).then(function (res) {
      // 服务端能应答即视为存活；业务字段不影响连接判定。
      if (res && res.ok) {
        healthFails = 0;
        if (healthRecheckTimer) { clearTimeout(healthRecheckTimer); healthRecheckTimer = null; }
        setBackendDown(false);
        return res.json().then(function (health) {
          setBackendVersion(health);
        }).catch(function () { setBackendVersion(null); });
      } else {
        noteHealthFail();
      }
    }).catch(function () {
      noteHealthFail();
    }).finally(function () {
      if (timer) clearTimeout(timer);
      healthInFlight = false;
    });
  }

  // 单次失败不亮横幅（可能是瞬时抖动）；连续失败才提示，且失败后
  // 2s 立即复查一次，让真实断开在一个轮询周期内即可被确认。
  function noteHealthFail() {
    healthFails += 1;
    if (healthFails >= 2) {
      setBackendDown(true);
      return;
    }
    if (!healthRecheckTimer) {
      healthRecheckTimer = setTimeout(function () {
        healthRecheckTimer = null;
        checkBackendHealth();
      }, 2000);
    }
  }

  function startHealthWatch() {
    if (healthTimer || typeof fetch !== "function") return;
    if (global.location && global.location.protocol === "file:") return;
    checkBackendHealth();
    healthTimer = setInterval(checkBackendHealth, HEALTH_INTERVAL_MS);
  }

  // ------------------------------------------------------------------
  // 3. 挂接统一文档发布入口
  // ------------------------------------------------------------------

  function attachAutoSave() {
    if (!has("App") || typeof App.commit !== "function") {
      throw new Error("ViewerBoot.attachAutoSave：App 模块未就绪（app/state.js）");
    }
    if (attached) return;
    attached = true;

    if (typeof App.on === "function") {
      App.on("doc:changed", function (evt) {
        var reason = evt && evt.reason;
        if (!evt || !evt.doc || reason === "boot" ||
            /^tab-(new|switch|close|restore)$/.test(reason)) return;
        // doc:changed 是唯一保存入口，并在事务发布时同步接收实际发布的
        // document。不能再等 App.commit 外层 Promise：自动快照或后续 undo
        // 可能先完成，旧 result.doc 回调会覆盖已经排队的新文档。
        scheduleSave(evt.doc, reason || "");
      });
    }

    if (typeof global.addEventListener === "function") {
      global.addEventListener("pagehide", flushBeacon);
    }
    if (global.document && typeof global.document.addEventListener === "function") {
      global.document.addEventListener("visibilitychange", function () {
        if (global.document.visibilityState === "hidden") flushBeacon();
      });
    }

    startHealthWatch();
  }

  // Adopt before publishing the already-persisted tab. The queue must be
  // empty after flush; never discard an unexpected local change or rebase it.
  function adoptServerDoc(doc, token) {
    if (doc && typeof doc === "object") {
      if (dirty || active || pending || saveConflict) {
        var conflict = conflictError();
        blockOnConflict(conflict);
        throw conflict;
      }
      baseToken = typeof token === "string" && token ? token : null;
    }
  }

  // ------------------------------------------------------------------
  // 4. 科研绘图助理：从右侧面板上传的数据在此一次性领取并打开推荐向导
  // ------------------------------------------------------------------

  function consumeAssistantImport() {
    if (!global.location || typeof fetch !== "function" || typeof global.atob !== "function") {
      return Promise.resolve(false);
    }
    var query;
    try { query = new URLSearchParams(global.location.search); } catch (e) { return Promise.resolve(false); }
    var token = query.get("assistant");
    if (!token) return Promise.resolve(false);
    function clearToken() {
      try {
        query.delete("assistant");
        var tail = query.toString();
        global.history.replaceState(null, "",
          global.location.pathname + (tail ? "?" + tail : "") + (global.location.hash || ""));
      } catch (e) { /* 地址栏清理失败不影响导入 */ }
    }
    return fetch("/api/assistant/pending?token=" + encodeURIComponent(token),
      { cache: "no-store" }).then(function (res) {
      if (!res || !res.ok) throw new Error("HTTP " + (res && res.status));
      return res.json();
    }).then(function (payload) {
      if (!payload || payload.ok !== true) throw new Error((payload && payload.error) || "待导入数据不可用");
      var files = Array.isArray(payload.files) ? payload.files : [];
      if (!files.length) return false;
      if (!has("Import") || typeof global.Import.importFile !== "function") {
        throw new Error("Import 模块未就绪");
      }
      var first = files[0];
      var binary = global.atob(String(first.data_base64 || ""));
      var bytes = new Uint8Array(binary.length);
      for (var i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      var file = new global.File([bytes], String(first.name || "upload.dat"),
        { type: String(first.mime || "application/octet-stream") });
      clearToken();
      if (files.length > 1 && has("Ui") && typeof Ui.toast === "function") {
        Ui.toast("已载入 " + file.name + "；其余文件已保存到项目目录，可在工作台继续导入",
          { type: "info", ms: 6000 });
      }
      global.Import.importFile(file);
      return true;
    }).catch(function (err) {
      console.warn("[ViewerBoot] 自动导入失败：", err);
      if (has("Ui") && typeof Ui.toast === "function") {
        Ui.toast("未能自动导入上传的数据：" + msgOf(err) + "。请在右侧面板重新上传，或使用「导入数据」。",
          { type: "error", ms: 8000 });
      }
      return false;
    });
  }

  global.ViewerBoot = {
    loadInitialDoc: loadInitialDoc,
    attachAutoSave: attachAutoSave,
    consumeAssistantImport: consumeAssistantImport,
    flush: flush,
    saveNow: function () { return flush({ force: true }); },
    flushBeacon: flushBeacon,
    checkBackendHealth: checkBackendHealth,
    baseToken: function () { return baseToken; },
    postDocRequest: function (url, payload) {
      return postDocPayload(url, payload, {}, true);
    },
    hasConflict: function () { return !!saveConflict; },
    adoptServerDoc: adoptServerDoc
  };
})(typeof globalThis !== "undefined" ? globalThis : this);
