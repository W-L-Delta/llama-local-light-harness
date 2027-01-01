(function () {
// state.js —— 对话页模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的 import 图。

  // 历史默认值：服务端 merge_ui_state / 旧会话文件也按这几个中文哨兵识别，不能直接随
  // 界面语言改写；显示层用下面的 helper 翻译。
  const LEGACY_DEFAULTS = { convTitle: "新会话", wsName: "工作区", wsDefault: "默认工作区", copySuffix: "（副本）" };
  function isDefaultConvTitle(title) {
    const t = String(title || "").trim();
    return !t || t === LEGACY_DEFAULTS.convTitle;
  }
  // 副本标题也存哨兵：默认会话的副本存「新会话（副本）」，显示层按当前语言翻译
  // （以前把 I18N.t(...) 结果落盘，英文下变 New conversation (copy)，切回中文不翻译）。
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
    // base 是运行期算出来的（面板地址 / 常驻实例端口），旧版本存进会话文件的值直接丢掉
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
    // v0.2.4 迁移：settings.accent 的语义从「强调色」变成「默认主题色（整套配色的种子）」。
    // 旧值是个高亮色（例如 #4dfcff），直接拿来推导底色会把界面变成浅色主题，所以一次性清掉。
    //
    // v0.2.6：迁移标记改存服务端 settings.accentMigrated（以前只打 localStorage）。
    // 只打 localStorage 时换浏览器/清 profile 会再命中一次，把后来手动选的 accent 清空；
    // 现在以服务端标记为准 —— 任何浏览器写过一次，其它浏览器/设备都认这个标记。
    // localStorage 的旧标记只当兼容提示：已经迁移过的老 profile 不再重复清 accent。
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

  // 服务端快照可能还没有本地刚建的工作区/会话（保存撞 409 或后台流刷新期间）；
  // 把本地新增项合并回服务端快照，避免切到新会话后被旧 active 抢回去或丢失。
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

  // 把当前选择（以及当前会话的模型）保留到目标状态；返回是否需要补存模型。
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

  // loadState 的所有出口都走这里：先把 state 落到内存，再把 pending 的迁移标记写回服务端。
  // 不写回的话，下一次换浏览器又会被当成「没迁移过」再清一次。
  function finishLoad(st) {
    const pendingSettings = (state && state.settings && settingsPending()) ? state.settings : null;
    state = st;
    if (pendingSettings && state && state.settings) {
      // 整包回载（回合结束/中断轮询/启动时 initAgentRuns/多窗口）拿到的是服务端旧
      // 设置快照：本地刚点保存但还没确认的 settings 必须盖回去并重投。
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

    // 先读本地缓存：服务端写入失败时，本地可能比服务端新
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
      // 后台回答结束时的重载不能把操作者刚切到的会话抢回服务端索引里的旧 active；
      // 本地新建的会话也可能还没写进服务端，先补进快照再保留当前选择。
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
    // 同步状态由各流程按当前语言写入，语言切换时不能被 I18N.apply 重置回初始文案
    el.setAttribute("data-i18n-dynamic", "1");
    el.textContent = text;
    el.classList.toggle("bad", !!bad);
  }
  let retryTimer = null;
  let syncedAt = 0;   // 上一次成功从服务端读到/写回的 updatedAt（多窗口 CAS 基线）

  // 输入框里正在输入的文字优先于服务端旧草稿：发送中又打了下一条、后台回合结束重载、
  // 409 冲突重载时，不能把刚输入（还没来得及保存）的草稿被旧快照吞掉。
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
  // normalize() 里发现「这台浏览器还没写过 accent 迁移标记」时会置位，
  // 等 state 真正落到内存（loadState 返回前）再把标记 flush 回服务端。
  let accentMigrationPending = false;
  // 操作者点「保存」提交设置后，save() 还有 500ms 防抖，且 POST 可能撞 409。
  // settingsRev 是本地提交的修订号；只有 flush 里那一次 POST 成功才把它记进
  // settingsAckedRev。确认前任何整包回载/409 回载都必须保留本地 settings，
  // 否则旧快照会把刚保存的设置覆盖回去，下一拍防抖又把旧值写回服务端。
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
        // 另一个窗口先写了：不能用旧快照覆盖（否则它的新会话会被归档）。
        // 直接接受服务端状态，避免「后写整包覆盖」导致数据丢失。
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
          // 本地刚新建、还没被服务端保存的工作区/会话，在 409 时也要合并回来：
          // 它们不在服务端快照里，否则切到新会话会被旧 active 抢走，新会话也会丢。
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
          // 后台流写入会更新服务端 updatedAt；此时操作者切会话/改模型的保存会撞
          // 409。不能因为一次保存冲突就把当前会话（以及刚选的模型）抢回旧值。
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
          // 设置待确认：409 表示这次写入没成功，本地设置不能被服务端旧快照吞掉，
          // 合并回来并在下一拍用新的 syncedAt 重新提交。
          if (pendingSettings && state.settings) {
            state.settings = Object.assign({}, state.settings, pendingSettings);
          }
          if (accentMigrationPending) {   // 服务端快照还没带迁移标记：下一拍补写
            accentMigrationPending = false;
            save();
          }
          if (addedLocal || modelRetry || pendingSettings) {
            // 本地新建的会话/工作区/模型选择/待确认设置要在下一拍补存到服务端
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
        // 这次 POST 发出之后操作者又保存了更新的设置：不能因为旧请求成功就把它当成已确认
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

  // 会话模型 → 常驻实例地址；没开常驻或实例没跑就返回空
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
  // 落盘前把 base 摘掉：它是派生值，写进会话文件只会在下次打开时误导 boot。
  // uiOnly=true 时连消息/摘要一起摘掉：服务端 `/api/sessions` 会用磁盘上的值补回，
  // 浏览器不再拥有会话消息（避免旧窗口/旧缓存把服务端刚写的内容覆盖掉）。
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

  // 中断回合落库有延迟：浏览器 abort() 立即断流，服务端要等探活/下一次写帧才发现断线，
  // 才写 interrupted 占位并给提问打标记。紧接着的 loadState 常只看到提问（旧状态重绘后
  // 连中断气泡和「删除本轮」都没了）。这里等一拍后轮询到
  // 服务端会话末尾不再是 user（assistant 的中断/失败占位已落库，或提问已被回滚）。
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
  // 只刷新模型卡：控制台改了思考档位/卡片设置后，已经打开的对话页不能等整页重载
  // 才生效（之前 state.models 只在启动时读一次，改完不重开页就一直用旧值）。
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
  // 可变量用访问器导出：别的文件赋值也能落到本文件的闭包里
  Object.defineProperty(window, "retryTimer", {
    get: () => retryTimer, set: (v) => { retryTimer = v; }, configurable: true,
  });
})();
