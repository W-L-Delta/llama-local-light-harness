(function () {

  const LEGACY_DEFAULTS = { convTitle: "新会话", wsName: "工作区", wsDefault: "默认工作区", copySuffix: "（副本）" };
  function isDefaultConvTitle(title) {
    const t = String(title || "").trim();
    return !t || t === LEGACY_DEFAULTS.convTitle;
  }
  function copyConvTitle(c) {
    const title = String((c && c.title) || "");
    return (isDefaultConvTitle(title) ? LEGACY_DEFAULTS.convTitle : title) + LEGACY_DEFAULTS.copySuffix;
  }
  function convTitleText(c) {
    let title = String((c && c.title) || "");
    let copies = 0;
    const suffix = LEGACY_DEFAULTS.copySuffix;
    while (title.length > suffix.length && title.slice(-suffix.length) === suffix) {
      title = title.slice(0, -suffix.length);
      copies += 1;
    }
    let out = isDefaultConvTitle(title) ? I18N.t("新会话") : title;
    for (let i = 0; i < copies; i += 1) out += I18N.t("（副本）");
    return out;
  }
  function wsNameText(w) {
    const name = String((w && w.name) || "");
    if (!name || name === LEGACY_DEFAULTS.wsName) return I18N.t("工作区");
    if (name === LEGACY_DEFAULTS.wsDefault) return I18N.t("默认工作区");
    return name;
  }

  // ---------------- 状态 ----------------
  function newConv(title) { return { id: uid(), title: title || LEGACY_DEFAULTS.convTitle, createdAt: Date.now(), perm: null, autoApprove: [], trustAsked: [], ctxUsed: 0, messages: [], draft: "", queue: [], queuePaused: false }; }
  function newWs(name, folder) {
    return { id: uid(), name: name || LEGACY_DEFAULTS.wsName, folder: folder || "", convs: [newConv()] };
  }
  function normalize(raw) {
    const s = Object.assign({}, DEF_SETTINGS, raw.settings || {});
    delete s.base;
      const list = Array.isArray(raw.workspaces) ? raw.workspaces : [];
    const workspaces = list.map((w) => ({
      id: w.id || uid(),
      name: w.name || LEGACY_DEFAULTS.wsName,
      folder: w.folder || "",
      legacy: !!w.legacy,
      convs: (Array.isArray(w.convs) ? w.convs : []).map((c) => ({
        id: c.id || uid(), title: c.title || LEGACY_DEFAULTS.convTitle, createdAt: c.createdAt || Date.now(), perm: c.perm || null,
  autoApprove: Array.isArray(c.autoApprove) ? c.autoApprove : [],
  trustAsked: Array.isArray(c.trustAsked) ? c.trustAsked : [],
  draft: typeof c.draft === "string" ? c.draft : "",
  model: c.model || "",
  userPick: !!c.userPick,     // 是否在右上角下拉框里主动选过模型
  ctxUsed: Number(c.ctxUsed) || 0,
  summary: c.summary || "",
  summaryUpTo: Number(c.summaryUpTo) || 0,
        messages: Array.isArray(c.messages) ? c.messages.filter((x) => x && x.role !== "system") : [],
        queue: Array.isArray(c.queue) ? c.queue.filter((x) => x && typeof x.text === "string" && x.text.trim())
          .slice(-50).map((x) => ({ id: x.id || uid(), text: String(x.text).slice(0, 20000), at: Number(x.at) || 0 })) : [],
        queuePaused: !!c.queuePaused,
      })),
    }));
    if (!workspaces.length) workspaces.push(newWs(LEGACY_DEFAULTS.wsDefault, ""));
    workspaces.forEach((w) => { if (!w.convs.length) w.convs.push(newConv()); });
    let activeWs = raw.activeWs;
    if (!workspaces.some((w) => w.id === activeWs)) activeWs = workspaces[0].id;
    const ws = workspaces.find((w) => w.id === activeWs);
    let activeConv = raw.activeConv;
    if (!ws.convs.some((c) => c.id === activeConv)) activeConv = ws.convs[0].id;
    {
      let hadLocalMarker = false;
      try { hadLocalMarker = !!localStorage.getItem("llama-theme-v2"); } catch (e) {}
      if (!s.accentMigrated && !hadLocalMarker) s.accent = "";
      if (!s.accentMigrated) {
        s.accentMigrated = true;
        accentMigrationPending = true;   // loadState 落内存后 flush 回服务端
        try { localStorage.setItem("llama-theme-v2", "1"); } catch (e) {}
      }
    }

    return { v: 3, settings: s, workspaces, activeWs, activeConv,
             updatedAt: Number(raw.updatedAt) || 0 };
  }

  function mergeMissingLocalState(target, source) {
    if (!target || !source || !Array.isArray(target.workspaces)
        || !Array.isArray(source.workspaces)) return false;
    let added = false;
    for (const lw of source.workspaces) {
      if (!lw || !lw.id) continue;
      let sw = target.workspaces.find((x) => x && x.id === lw.id);
      if (!sw) {
        sw = JSON.parse(JSON.stringify(lw));
        target.workspaces.push(sw);
        added = true;
      }
      const have = new Set((sw.convs || []).map((c) => c && c.id));
      for (const lc of (lw.convs || [])) {
        if (!lc || !lc.id || have.has(lc.id)) continue;
        sw.convs = sw.convs || [];
        sw.convs.push(JSON.parse(JSON.stringify(lc)));
        added = true;
      }
    }
    return added;
  }

  function keepActiveSelection(target) {
    if (!state || !target || !Array.isArray(target.workspaces)) return false;
    const w = target.workspaces.find((x) => x && x.id === state.activeWs);
    if (!w) return false;
    const c = (w.convs || []).find((x) => x && x.id === state.activeConv);
    if (!c) return false;
    target.activeWs = w.id;
    target.activeConv = c.id;
    let local = null;
    for (const sw of state.workspaces || []) {
      for (const sc of (sw && sw.convs) || []) {
        if (sc && sc.id === state.activeConv) { local = sc; break; }
      }
      if (local) break;
    }
    if (!local || !local.model) return false;
    const changed = String(c.model || "") !== String(local.model);
    c.model = local.model;
    c.userPick = !!local.userPick;
    return changed;
  }

  function finishLoad(st) {
    const pendingSettings = (state && state.settings && settingsPending()) ? state.settings : null;
    state = st;
    if (pendingSettings && state && state.settings) {
      state.settings = Object.assign({}, state.settings, pendingSettings);
      dirty = true;
      save();
    }
    if (accentMigrationPending) {
      accentMigrationPending = false;
      dirty = true;
      save();   // 500ms 防抖后 flush，不阻塞首屏
    }
    return st;
  }
  async function loadState(opts) {
    let remote = null, err = null;
    try {
      const j = await apiGet("/api/sessions");
      if (j.exists && j.data) remote = j.data;
    } catch (e) { err = e; }

    let local = null;
    try { local = JSON.parse(localStorage.getItem(CACHE_KEY) || "null"); } catch (e) {}
    if (!local) {
      let old = null;
      try { old = JSON.parse(localStorage.getItem("llama-chat-v2") || "null"); } catch (e) {}
      if (old) local = old;
      else {
        let v1 = null;
        try { v1 = JSON.parse(localStorage.getItem("llama-chat-settings-v1") || "null"); } catch (e) {}
        if (v1) local = { settings: v1 };
      }
    }

    if (remote) {
      const r = normalize(remote);
      let addedLocal = false, modelRetry = false;
      if (opts && opts.preserveActive) {
        addedLocal = mergeMissingLocalState(r, state);
        modelRetry = keepActiveSelection(r);
      }
      const l = local ? normalize(local) : null;
      if (!(opts && opts.preserveActive) && l && (l.updatedAt || 0) > (r.updatedAt || 0)) {
        syncedAt = Number(r.updatedAt) || 0;
        dirty = true;
        accentMigrationPending = false;   // 下面的 flush(true) 会把迁移标记一起写回
        setSync(I18N.t("已恢复本地较新会话，正在写回服务端…"), false);
        const out = finishLoad(l);
        await flush(true);
        return out;
      }
      syncedAt = Number(r.updatedAt) || 0;
      const out = finishLoad(r);
      if (opts && opts.preserveActive) {
        if (preserveInputDraft(state, state.activeConv)) { dirty = true; save(); }
        if (addedLocal || modelRetry) { dirty = true; save(); }
      }
      setSync(I18N.t("已从服务端加载"));
      return out;
    }

    syncedAt = 0;
    const st = normalize(local || {});
    const out = finishLoad(st);
    await flush(true);
    setSync(err ? I18N.t("服务端不可用，已用本地缓存") : I18N.t("已创建服务端会话文件"), !!err);
    return out;
  }
  function setSync(text, bad) {
    const el = $("sync");
    if (!el) return;
    el.setAttribute("data-i18n-dynamic", "1");
    el.textContent = text;
    el.classList.toggle("bad", !!bad);
  }
  let retryTimer = null;
  let syncedAt = 0;   // 上一次成功从服务端读到/写回的 updatedAt（多窗口 CAS 基线）

  function preserveInputDraft(target, convId) {
    try {
      const inp = document.getElementById("input");
      const live = inp ? String(inp.value || "") : "";
      if (!live.trim() || !target) return false;
      const cid = String(convId || (state && state.activeConv) || "");
      for (const w of (target.workspaces || [])) {
        for (const c of (w.convs || [])) {
          if (!c || String(c.id) !== cid) continue;
          if (c.draft === live) return false;
          c.draft = live;
          return true;
        }
      }
    } catch (e) { /* 输入框还没就绪（首屏）时忽略 */ }
    return false;
  }
  let accentMigrationPending = false;
  let settingsRev = 0, settingsAckedRev = 0;
  function settingsPending() { return settingsRev > settingsAckedRev; }
  function markSettingsPending() {
    settingsRev += 1;
    dirty = true;
  }
  function save() {
    dirty = true;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => flush(), 500);
  }
  async function flush(immediate) {
    if (!state) return;
    if (!dirty && !immediate) return;
    dirty = false;
    const sentSettingsRev = settingsRev;
    state.updatedAt = Date.now();
    const snapshot = stateSnapshot();
    try { localStorage.setItem(CACHE_KEY, JSON.stringify(snapshot)); } catch (e) {}
    try {
      const r = await fetch("/api/sessions", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(stateSnapshot(true)),
      });
      if (r.status === 409) {
        let j = null;
        try { j = await r.json(); } catch (e) {}
        if (j && j.data) {
          const localState = state;
          const keepActive = state ? { ws: state.activeWs, conv: state.activeConv } : null;
          const keepModel = (() => {
            if (!state || !state.workspaces) return null;
            for (const w of state.workspaces) {
              for (const c of (w && w.convs) || []) {
                if (c && String(c.id) === String(state.activeConv)) {
                  return { id: c.id, model: c.model || "", userPick: !!c.userPick };
                }
              }
            }
            return null;
          })();
          const pendingSettings = (settingsPending() && localState && localState.settings)
            ? localState.settings : null;
          state = normalize(j.data);
          let addedLocal = false;
          if (localState && Array.isArray(localState.workspaces) && Array.isArray(state.workspaces)) {
            for (const lw of localState.workspaces) {
              if (!lw || !lw.id) continue;
              let sw = state.workspaces.find((x) => x && x.id === lw.id);
              if (!sw) {
                sw = JSON.parse(JSON.stringify(lw));
                state.workspaces.push(sw);
                addedLocal = true;
              }
              const have = new Set((sw.convs || []).map((c) => c && c.id));
              for (const lc of (lw.convs || [])) {
                if (!lc || !lc.id || have.has(lc.id)) continue;
                sw.convs = sw.convs || [];
                sw.convs.push(JSON.parse(JSON.stringify(lc)));
                addedLocal = true;
              }
            }
          }
          let modelRetry = false;
          if (keepActive && Array.isArray(state.workspaces)) {
            const w = state.workspaces.find((x) => x && x.id === keepActive.ws);
            const c = w && (w.convs || []).find((x) => x && x.id === keepActive.conv);
            if (w && c) {
              state.activeWs = w.id;
              state.activeConv = c.id;
              if (keepModel && keepModel.id === c.id && keepModel.model) {
                if (String(c.model || "") !== keepModel.model) modelRetry = true;
                c.model = keepModel.model;
                c.userPick = keepModel.userPick;
              }
            }
          }
          syncedAt = Number(state.updatedAt) || 0;
          dirty = false;
          if (pendingSettings && state.settings) {
            state.settings = Object.assign({}, state.settings, pendingSettings);
          }
          if (accentMigrationPending) {   // 服务端快照还没带迁移标记：下一拍补写
            accentMigrationPending = false;
            save();
          }
          if (addedLocal || modelRetry || pendingSettings) {
            dirty = true;
            save();
          }
          if (preserveInputDraft(state, state.activeConv)) { // 409 重载不能吞掉正在输入的新草稿
            dirty = true;
            save();
          }
          if (typeof renderAll === "function") renderAll();
          setSync(I18N.t("另一个窗口更新了会话，已重新加载"), true);
          return;
        }
        throw new Error(I18N.t("会话冲突"));
      }
      if (!r.ok) throw new Error("HTTP " + r.status);
      syncedAt = Number(state.updatedAt) || 0;
      settingsAckedRev = Math.max(settingsAckedRev, sentSettingsRev);
      if (settingsPending()) {
        dirty = true;
        save();
      }
      setSync(I18N.t("已保存 · {time}", { time: new Date().toLocaleTimeString() }));
      if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
    } catch (e) {
      dirty = true;
      setSync(I18N.t("服务端写入失败，正在重试…"), true);
      if (!retryTimer) retryTimer = setTimeout(() => { retryTimer = null; flush(); }, 3000);
    }
  }
  window.addEventListener("beforeunload", () => {
    if (!dirty) return;
    try { navigator.sendBeacon("/api/sessions", new Blob([JSON.stringify(stateSnapshot(true))], { type: "application/json" })); } catch (e) {}
  });

  const ws = () => state.workspaces.find((w) => w.id === state.activeWs);
  const conv = () => ws().convs.find((c) => c.id === state.activeConv);

  function baseForModel(alias) {
    if (!poolCfg.enabled || !alias) return "";
    const inst = (poolCfg.instances || {})[roleOfAlias(alias)] || null;
    return inst && inst.running && inst.base ? inst.base : "";
  }
  function currentBase() {
    let model = modelId;
    try { const c = conv(); if (c && c.model) model = c.model; } catch (e) {}
    return baseForModel(model) || panelBase;
  }
  function stateSnapshot(uiOnly) {
    if (!state || !state.settings) return state;
    const copy = Object.assign({}, state, { settings: Object.assign({}, state.settings) });
    copy.baseUpdatedAt = syncedAt;   // 多窗口 CAS：服务端只接受基于最新版本的整包写
    delete copy.settings.base;
    if (uiOnly) {
      copy.uiOnly = true;
      copy.workspaces = (state.workspaces || []).map((w) => {
        const wsCopy = Object.assign({}, w);
        wsCopy.convs = (w.convs || []).map((c) => {
          const convCopy = Object.assign({}, c);
          delete convCopy.messages;
          delete convCopy.summary;
          delete convCopy.summaryUpTo;
          return convCopy;
        });
        return wsCopy;
      });
    }
    return copy;
  }

  async function reloadAfterAbort(convId) {
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    const serverConv = () => {
      const st = state;
      const wsList = (st && Array.isArray(st.workspaces)) ? st.workspaces : [];
      for (const w of wsList) {
        const cs = (w && Array.isArray(w.convs)) ? w.convs : [];
        for (const c of cs) if (c && String(c.id) === String(convId)) return c;
      }
      return null;
    };
    const settled = () => {
      const c = serverConv();
      if (!c) return true;
      const msgs = Array.isArray(c.messages) ? c.messages : [];
      const last = msgs[msgs.length - 1];
      return !(last && last.role === "user");
    };
    await sleep(250);
    await loadState({ preserveActive: true });
    for (let i = 0; i < 20 && !settled(); i += 1) {
      await sleep(200);
      await loadState({ preserveActive: true });
    }
  }

  async function reloadAfterTurn(convId, aborted) {
    if (aborted) return reloadAfterAbort(convId);
    return loadState({ preserveActive: true });
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.LEGACY_DEFAULTS = LEGACY_DEFAULTS;
  window.isDefaultConvTitle = isDefaultConvTitle;
  window.copyConvTitle = copyConvTitle;
  window.convTitleText = convTitleText;
  window.wsNameText = wsNameText;
  window.newConv = newConv;
  window.newWs = newWs;
  window.normalize = normalize;
  async function refreshModelCards() {
    try {
      const d = await apiGet("/api/state");
      if (!d || !d.models || !state) return;
      state.models = d.models;
      if (typeof renderModels === "function") {
        try { renderModels(); } catch (e) {}
      }
    } catch (e) {}
  }

  window.loadState = loadState;
  window.reloadAfterAbort = reloadAfterAbort;
  window.reloadAfterTurn = reloadAfterTurn;
  window.refreshModelCards = refreshModelCards;
  window.setSync = setSync;
  window.markSettingsPending = markSettingsPending;
  window.save = save;
  window.flush = flush;
  window.baseForModel = baseForModel;
  window.currentBase = currentBase;
  window.stateSnapshot = stateSnapshot;
  window.ws = ws;
  window.conv = conv;
  Object.defineProperty(window, "retryTimer", {
    get: () => retryTimer, set: (v) => { retryTimer = v; }, configurable: true,
  });
})();
