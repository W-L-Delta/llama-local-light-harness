(function () {
// core.js —— 对话页核心：状态/流登记/主题外观/网络/基础工具（markdown 渲染在 markdown.js，弹窗在 dialogs.js）
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的显式 import 图。

  const $ = (id) => document.getElementById(id);
  const CACHE_KEY = "llama-chat-cache-v3";
  // 新账户 / 「恢复默认」的默认外观：白色主题 + 蓝色强调色。
// 空串是「未设置」的哨兵值，真正渲染时由 skins.js / 设置弹窗回落到这两个常量。
const DEFAULT_THEME = "#ffffff";
const DEFAULT_ACCENT = "#4d6aff";

const DEF_SETTINGS = { base: "http://127.0.0.1:8080",
                         system: "", temp: 0.7, topp: 0.8, showSpaces: true, textOutline: false, skin: "auto", accent: "", accentColor: "", background: "", trustSig: "", userName: "", userAvatar: "", rootWorkspace: "", language: "zh", scrollAfterReply: "bottom", stream: true,   // bottom=滚到回答最底 / top=滚到回答开头；stream=流式传输；textOutline=背景图文字淡轮廓
                         // buildSystem 显式接管（高级）：开启后完全替换内置组装，保存时会弹警告
                         sysOverride: false, sysOverrideText: "" };

  const uid = () => Math.random().toString(36).slice(2, 10);
  let state = null, modelId = "", ctrl = null;
  // 会话级流：多条会话可以同时有模型在回答；单实例和“同一模型”由前端准入规则拦截。
  const streams = new Map();
  function findConv(id) {
    const want = String(id || "");
    if (!want || !state || !Array.isArray(state.workspaces)) return null;
    for (const w of state.workspaces) {
      const hit = (w.convs || []).find((c) => c && String(c.id) === want);
      if (hit) return hit;
    }
    return null;
  }
  function localStreamForConv(id) { return streams.get(String(id || "")) || null; }
  function streamForConv(id) {
    return localStreamForConv(id)
      || (typeof window.remoteRunForConv === "function" ? window.remoteRunForConv(id) : null)
      || null;
  }
  function convBusy(id) { return !!streamForConv(id); }
  function activeConvId() {
    try {
      const c = window.conv && window.conv();
      return c ? String(c.id) : "";
    } catch (e) { return ""; }
  }
  function activeStream() {
    const id = activeConvId();
    return id ? streamForConv(id) : null;
  }
  function activeConvBusy() { return !!activeStream(); }
  function anyStreaming() { return streams.size > 0; }
  function syncStreamMirror() {
    const s = activeStream();
    ctrl = s ? s.ctrl : null;
    streamingConv = s ? s.convId : null;
  }
  function loadedModelIds() {
    const set = new Set();
    const cfg = window.poolCfg || {};
    if (cfg.enabled) {
      // 常驻模式下“加载好了”以实例真的在跑为准；/v1/models 只覆盖当前一个端口，
      // 不能拿它当全局已加载集合。
      Object.keys(cfg.instances || {}).forEach((role) => {
        const inst = cfg.instances[role];
        if (!inst || !inst.running) return;
        const hit = (window.modelCatalog || []).find((m) => m && m.role === role);
        if (hit && hit.id) set.add(String(hit.id));
      });
      return set;
    }
    if (window.loadedIds && typeof window.loadedIds.forEach === "function") {
      window.loadedIds.forEach((id) => { if (id) set.add(String(id)); });
    }
    return set;
  }
  // 一个模型能同时回答几个会话 = 卡上的并行槽（-np / --parallel）；上限对齐服务端 SSE 8 路。
  function modelParallel(alias) {
    const hit = (window.modelCatalog || []).find((m) => m && String(m.id) === String(alias));
    const n = Number(hit && hit.parallel) || 1;
    return Math.max(1, Math.min(8, n));
  }
  function canStartTurn(convId) {
    const cid = String(convId || activeConvId());
    const c = findConv(cid);
    if (!c) return { ok: false, reason: "no-conv", message: I18N.t("找不到这个会话") };
    const target = String(c.model || window.modelId || "");
    if (!target) return { ok: false, reason: "no-model", message: I18N.t("模型还没选") };
    if (convBusy(cid)) return { ok: false, reason: "busy", message: I18N.t("这个会话正在回答") };
    const others = Array.from(streams.values())
      .concat(typeof window.remoteRunList === "function" ? window.remoteRunList() : [])
      .filter((s) => String(s.convId) !== cid);
    if (!others.length) return { ok: true, model: target };
    const loaded = loadedModelIds();
    const slots = modelParallel(target);
    const sameBusy = others.filter((s) => String(s.model || "") === target).length;
    if (loaded.has(target)) {
      // 同一模型：并行槽 > 1 时允许另一个会话同时用它回答；只有占满槽位才拦。
      if (sameBusy >= slots) {
        const message = slots > 1
          ? I18N.t("这个模型的并发槽已满（{n} 个会话正在回答）：请等一个会话结束，或到控制台把「并发槽」调大后再发。", { n: slots })
          : I18N.t("这个模型正在另一个会话回答：请等它结束或换一个已加载的模型再发；打字不受影响。");
        return { ok: false, reason: "model-full", message };
      }
      return { ok: true, model: target };
    }
    if (loaded.size <= 1) {
      return { ok: false, reason: "single-model",
        message: I18N.t("当前只有一个模型在加载：可以先打字，但不能在另一个会话同时发送；请等它回答完，或在控制台再加载一个模型。") };
    }
    return { ok: false, reason: "not-loaded",
      message: I18N.t("所选模型还没加载：可以先打字，但另一个会话还在回答时不能发送。") };
  }
  function registerStream(convId, entry) {
    const key = String(convId || "");
    if (!key || !entry) return null;
    // 同一会话已有登记时拒绝覆盖：否则后一个请求的清理会注销前一个仍在跑的流。
    if (streams.has(key)) return null;
    const item = Object.assign({ convId: key, follow: true }, entry);
    streams.set(key, item);
    syncStreamMirror();
    try { if (typeof window.refreshBusyUI === "function") window.refreshBusyUI(); } catch (e) {}
    try { if (typeof window.renderConvs === "function") window.renderConvs(); } catch (e) {}
    return item;
  }
  function unregisterStream(convId, ownerCtrl) {
    const key = String(convId || "");
    const cur = streams.get(key);
    if (!cur) return;
    if (ownerCtrl && cur.ctrl !== ownerCtrl) return;
    streams.delete(key);
    syncStreamMirror();
    try { if (typeof window.discardThreadCache === "function") window.discardThreadCache(key); } catch (e) {}
    try { if (typeof window.refreshBusyUI === "function") window.refreshBusyUI(); } catch (e) {}
    try { if (typeof window.renderConvs === "function") window.renderConvs(); } catch (e) {}
  }
  // 服务地址在运行期算：单实例＝面板报告的 server.base，常驻＝本会话模型所在实例的端口。
  // 以前把 base 存进 settings 并落盘，换个端口/关掉常驻后就成了死地址。
  let panelBase = DEF_SETTINGS.base;
let accentCustom = false;      // 默认主题色是否手选过
let accentColorCustom = false; // 默认强调色是否手选过

function currentAccent() {
  const v = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim();
  return /^#[0-9a-f]{6}$/i.test(v) ? v : "#4c8dff";
}

// 把外观设置交给皮肤引擎（它在另一个 script 作用域里）
function syncSkinCfg() {
  const st = state && state.settings ? state.settings : {};
  // 设置弹窗的即时预览只存在于 window.__appearancePreview（见 settings.js）：
  // 它覆盖渲染，不改 state.settings；保存时提交、关闭时丢弃，所以自动保存不会带上预览值。
  const pv = window.__appearancePreview || null;
  const hasPv = (k) => !!(pv && typeof pv[k] === "string");
  const previewBg = !!(pv && (pv.backgroundDataUrl || pv.backgroundCleared));
  // skinCfg = 设置里的默认主题色；themeCfg = 每个模型卡自己的主题色/背景
  // accent = 默认主题色；accentColor = 默认强调色；background = 全局默认聊天背景的 rev（空=无）
  // 背景预览（data URL / 待清除）期间不暴露已保存的 rev，由 skins.js 直接铺预览 data URL。
  window.__skinCfg = {
    accent: hasPv("accent") ? pv.accent : (st.accent || ""),
    accentColor: hasPv("accentColor") ? pv.accentColor : (st.accentColor || ""),
    background: previewBg ? "" : (st.background || ""),
  };
  // 聊天页的 state 是「会话文档」，不含模型外观；只有带 modelLook 时才覆盖
  if (state && state.modelLook) window.__themeCfg = state.modelLook;
  if (typeof window.__skinRefresh === "function") window.__skinRefresh();
  if (typeof window.__themeRefresh === "function") window.__themeRefresh();
}

// 模型卡主题色/背景在面板 sidecar 里，单独拉一次（很小的 JSON）
async function loadModelLook() {
  try {
    const look = await apiGet("/api/model-look");
    if (look && typeof look === "object" && look.entries) {
      // 新形状：{entries: {role: {theme,accent,bg}}, aliases: {id/alias: role}}
      window.__themeCfg = look.entries;
      window.__themeAlias = look.aliases || {};
    } else if (look && typeof look === "object") {
      window.__themeCfg = look;          // 旧形状兜底
      window.__themeAlias = {};
    }
  } catch (e) { /* 面板没起来就先不套自定义主题 */ }
  if (typeof window.__themeRefresh === "function") window.__themeRefresh();
}
  let streamingConv = null;   // 正在流式输出的会话 id
  let saveTimer = null, dirty = false;

  // ---------------- 工具 ----------------
  function toast(text) {
    const t = $("toast");
    t.textContent = text; t.classList.add("on");
    clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("on"), 2200);
  }
  function esc(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  // ---- 键盘可访问性 ----
  // 会话/工作区/权限菜单这些「伪按钮」是 div/span：只有 click 的话键盘操作者根本到不了。
  // 统一用这个绑定：Tab 能聚焦（调用方加 tabindex/role），Enter/Space 等同点击。
  function isActivateKey(e) {
    return e.key === "Enter" || e.key === " " || e.key === "Spacebar"
      || e.keyCode === 13 || e.keyCode === 32;
  }
  function bindActivate(el, fn) {
    if (!el) return;
    el.addEventListener("click", (ev) => fn(ev));
    el.addEventListener("keydown", (ev) => {
      // 子元素（行内的重命名/删除）自己的键盘事件不在这里重复触发
      if (ev.target !== el || !isActivateKey(ev)) return;
      ev.preventDefault();
      fn(ev);
    });
  }
  // Markdown / 数学公式 / 思考过程渲染已拆到 markdown.js（window.md 等在那里导出）。

  async function apiGet(url) {
    const r = await fetch(url, { cache: "no-store" });
    if (!r.ok) {
      let msg = "HTTP " + r.status;
      try { const j = await r.json(); if (j.error) msg = j.error; } catch (e) {}
      throw new Error(msg);
    }
    return r.json();
  }


  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.currentAccent = currentAccent;
  window.syncSkinCfg = syncSkinCfg;
window.DEFAULT_THEME = DEFAULT_THEME;
window.DEFAULT_ACCENT = DEFAULT_ACCENT;
  window.loadModelLook = loadModelLook;
  window.toast = toast;
  window.esc = esc;
  window.isActivateKey = isActivateKey;
  window.bindActivate = bindActivate;
  window.streamForConv = streamForConv;
  window.localStreamForConv = localStreamForConv;
  window.convBusy = convBusy;
  window.activeConvBusy = activeConvBusy;
  window.activeStream = activeStream;
  window.anyStreaming = anyStreaming;
  window.loadedModelIds = loadedModelIds;
  window.canStartTurn = canStartTurn;
  window.modelParallel = modelParallel;
  window.registerStream = registerStream;
  window.unregisterStream = unregisterStream;
  window.syncStreamMirror = syncStreamMirror;
  window.apiGet = apiGet;
  window.$ = $;
  window.CACHE_KEY = CACHE_KEY;
  window.DEF_SETTINGS = DEF_SETTINGS;
  window.uid = uid;
  // 可变量用访问器导出：别的文件赋值也能落到本文件的闭包里
  Object.defineProperty(window, "state", {
    get: () => state, set: (v) => { state = v; }, configurable: true,
  });
  Object.defineProperty(window, "modelId", {
    get: () => modelId, set: (v) => { modelId = v; }, configurable: true,
  });
  Object.defineProperty(window, "busy", {
    get: () => anyStreaming(), set: () => {}, configurable: true,
  });
  Object.defineProperty(window, "ctrl", {
    get: () => ctrl, set: (v) => { ctrl = v; }, configurable: true,
  });
  Object.defineProperty(window, "panelBase", {
    get: () => panelBase, set: (v) => { panelBase = v; }, configurable: true,
  });
  Object.defineProperty(window, "accentCustom", {
    get: () => accentCustom, set: (v) => { accentCustom = v; }, configurable: true,
  });
  Object.defineProperty(window, "accentColorCustom", {
    get: () => accentColorCustom, set: (v) => { accentColorCustom = v; }, configurable: true,
  });
  Object.defineProperty(window, "streamingConv", {
    get: () => streamingConv, set: (v) => { streamingConv = v; }, configurable: true,
  });
  Object.defineProperty(window, "saveTimer", {
    get: () => saveTimer, set: (v) => { saveTimer = v; }, configurable: true,
  });
  Object.defineProperty(window, "dirty", {
    get: () => dirty, set: (v) => { dirty = v; }, configurable: true,
  });
})();
