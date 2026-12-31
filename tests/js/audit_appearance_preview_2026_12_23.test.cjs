// audit_appearance_preview_2026_12_23.test.cjs —— FE-15 外观「预览层 + 保存提交」行为测试
// 节点 + vm + 最小 DOM 加载真实模块：预览不改 state.settings、关闭还原、保存才提交（背景 POST 失败可重试）、
// 自动 save 不携带预览、恢复默认清预览、skins.tick 用预览 data URL 且模型卡背景优先。
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const ROOT = path.join(__dirname, "..", "..");
const CHAT = path.join(ROOT, "web", "assets", "chat");
const readChat = (name) => fs.readFileSync(path.join(CHAT, name), "utf8");
const PREVIEW_DATA_URL = "data:image/jpeg;base64,UFJFVklFVw==";
const tick = () => new Promise((r) => setImmediate(r));
async function flush(n = 8) { for (let i = 0; i < n; i += 1) await tick(); }
let passed = 0;
const failures = [];
async function check(name, fn) {
  try { await fn(); passed += 1; }
  catch (e) { failures.push(name + ": " + (e.stack || e.message)); }
}
// ---------------------------------------------------------------- 最小 DOM
function makeElement(tag, doc) {
  const listeners = {};
  const el = {
    tagName: String(tag || "div").toUpperCase(),
    id: "", className: "", style: {}, dataset: {}, attrs: {}, children: [],
    parentNode: null, parentElement: null,
    value: "", checked: false, disabled: false, hidden: false, src: "", title: "",
    textContent: "", innerHTML: "", files: [], open: false,
    _listeners: listeners,
    classList: {
      _s: new Set(),
      add(...c) { c.forEach((x) => this._s.add(x)); },
      remove(...c) { c.forEach((x) => this._s.delete(x)); },
      toggle(c, on) {
        const want = on === undefined ? !this._s.has(c) : !!on;
        if (want) this._s.add(c); else this._s.delete(c);
        return want;
      },
      contains(c) { return this._s.has(c); },
    },
    setAttribute(k, v) { this.attrs[k] = String(v); if (k === "id") this.id = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) { (listeners[type] || (listeners[type] = [])).push(fn); },
    removeEventListener(type, fn) { listeners[type] = (listeners[type] || []).filter((f) => f !== fn); },
    appendChild(c) { c.parentNode = this; c.parentElement = this; this.children.push(c); return c; },
    querySelector(sel) {
      if (!this._qs) this._qs = {};
      return this._qs[sel] || (this._qs[sel] = makeElement("div", doc));
    },
    querySelectorAll() { return []; },
    closest() { return null; },
    contains(n) { return n === this || this.children.includes(n); },
    focus() { doc.activeElement = this; },
    click() {
      const ev = { type: "click", target: this, currentTarget: this, preventDefault() {}, stopPropagation() {} };
      if (typeof this.onclick === "function") return this.onclick(ev);
      let out;
      (listeners.click || []).slice().forEach((fn) => { out = fn(ev); });
      return out;
    },
    remove() {
      const p = this.parentNode;
      if (p) { const i = p.children.indexOf(this); if (i >= 0) p.children.splice(i, 1); }
      this.parentNode = null;
    },
    getContext() { return { drawImage() {} }; },
    toDataURL() { return PREVIEW_DATA_URL; },
  };
  return el;
}
function makeDocument() {
  const byId = new Map();
  const doc = {
    _listeners: {}, activeElement: null,
    documentElement: { style: { setProperty() {}, colorScheme: "" } },
    createElement(tag) { return makeElement(tag, doc); },
    getElementById(id) {
      if (!byId.has(id)) { const el = makeElement("div", doc); el.id = id; byId.set(id, el); }
      return byId.get(id);
    },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener(type, fn) { (this._listeners[type] || (this._listeners[type] = [])).push(fn); },
    removeEventListener(type, fn) {
      this._listeners[type] = (this._listeners[type] || []).filter((f) => f !== fn);
    },
  };
  doc.body = makeElement("body", doc);
  // 真实页面里 setMask 是 appendChild 到 body 的：按 id 登记，让 getElementById 拿到同一节点。
  const bodyAppend = doc.body.appendChild;
  doc.body.appendChild = (c) => {
    if (c && c.id) byId.set(c.id, c);
    return bodyAppend.call(doc.body, c);
  };
  doc.activeElement = doc.body;
  return doc;
}
// 触发元素上的监听（input/change/mousedown…）；返回最后一个监听器的返回值。
function fire(doc, el, type, extra) {
  const ev = Object.assign({ type, target: el, currentTarget: el, preventDefault() {}, stopPropagation() {} }, extra || {});
  let out;
  (el._listeners[type] || []).slice().forEach((fn) => { out = fn(ev); });
  return out;
}
// 触发 document 上的监听（Esc 等）。
function fireDoc(doc, type, extra) {
  const ev = Object.assign({ type, target: doc.body, preventDefault() {}, stopPropagation() {} }, extra || {});
  let out;
  (doc._listeners[type] || []).slice().forEach((fn) => { out = fn(ev); });
  return out;
}
// ---------------------------------------------------------------- 聊天设置 VM 环境
function appEnv(opts) {
  const o = opts || {};
  const doc = makeDocument();
  const calls = { save: [], fetch: [], renderAll: 0, connect: 0, skinRefresh: 0, themeRefresh: 0 };
  const state = {
    settings: Object.assign({
      system: "", sysOverride: false, sysOverrideText: "", userName: "", userAvatar: "",
      showSpaces: true, textOutline: false, scrollAfterReply: "bottom", stream: true,
      accent: "#111111", accentColor: "#222222", background: "rev1", language: "zh",
      rootWorkspace: "C:/ws", skin: "auto",
    }, o.settings || {}),
    workspaces: [{
      id: "w1", name: "Ws", folder: "C:/ws",
      convs: [{ id: "c1", title: "t", messages: [], draft: "", queue: [], queuePaused: false, model: "m1" }],
    }],
    activeWs: "w1", activeConv: "c1",
  };
  const env = {
    console, document: doc,
    I18N: {
      lang: "zh",
      t(s, p) {
        return p ? String(s).replace(/\{(\w+)\}/g, (m, k) => (k in p ? String(p[k]) : m)) : String(s);
      },
      apply() {}, setLang(l) { this.lang = l; },
    },
    setTimeout: () => 0, clearTimeout: () => {}, setInterval: () => 0,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    confirm: () => true,
    isFilesystemRoot: () => false,
    rootWorkspace: () => state.settings.rootWorkspace || "",
    ws: () => state.workspaces[0],
    conv: () => state.workspaces[0].convs[0],
    applyRoot: async () => null,
    migrationSummary: () => "",
    save: () => { calls.save.push(JSON.parse(JSON.stringify(state.settings))); }, markSettingsPending: () => {},
    renderAll: () => { calls.renderAll += 1; },
    connect: () => { calls.connect += 1; },
    apiPost: async () => ({}),
    apiGet: async () => ({}),
    summarizeNow: () => {},
    autoGrow: () => {},
    pendingAtts: [],
    toolCfg: { level: "off", tools: [] },
    permText: () => "",
    sandboxRoot: () => "C:/ws",
    legacyWorkspaces: () => [],
    inNativeShell: () => false,
    topDialogMask: () => null,
    closeCtxPop: () => {},
    restoreDialogFocus: (el) => { if (el && el.focus) el.focus(); },
    focusDialog: (el) => { if (el && el.focus) el.focus(); },
    buildSystem: async () => "built system",
    pickFolder: async () => "",
    updateToolHint: () => {},
    refreshLlamaHint: () => {},
    openConsole: () => {},
    addEventListener() {},
    fetch: async (url, init) => {
      const body = init && init.body ? JSON.parse(init.body) : null;
      calls.fetch.push({ url: String(url), body });
      if (env.fetchHandler) return env.fetchHandler(url, init, body);
      return { ok: true, json: async () => ({ look: { bg: "newrev" } }) };
    },
    __skinRefresh: () => { calls.skinRefresh += 1; },
    __themeRefresh: () => { calls.themeRefresh += 1; },
    // 背景上传：FileReader → Image → canvas → data URL，最小同步替身
    FileReader: function FakeFileReader() {
      this.onload = null; this.onerror = null; this.result = "";
      this.readAsDataURL = () => {
        this.result = "data:image/png;base64,AA";
        if (this.onload) this.onload();
      };
    },
    Image: function FakeImage() {
      this.width = 32; this.height = 32; this.onload = null; this.onerror = null;
      Object.defineProperty(this, "src", {
        get() { return this._src; },
        set(v) { this._src = v; if (this.onload) this.onload(); },
      });
    },
  };
  env.window = env;
  vm.createContext(env);
  for (const name of ["settings-markup.js", "core.js", "settings.js", "events-settings.js", "events.js"]) {
    vm.runInContext(readChat(name), env, { filename: name });
  }
  env.state = state;
  const get = (id) => doc.getElementById(id);
  return { env, state, calls, get, doc, fire: (el, type, extra) => fire(doc, el, type, extra) };
}
async function openSettings(ctx) {
  ctx.get("openSettings").click();
  await flush(6);
  assert.notStrictEqual(ctx.get("settingsMask").style.display, "none", "设置弹窗应已打开");
}
async function closeByEscape(ctx) {
  fireDoc(ctx.doc, "keydown", { key: "Escape", keyCode: 27 });
  await flush(2);
}
function settingsJSON(ctx) { return JSON.stringify(ctx.state.settings); }
// ============================================================ 1. syncSkinCfg 预览合并
async function mergeTests() {
  await check("FE-15 syncSkinCfg 合并预览值但不改 state.settings，重置后回到已保存值", async () => {
    const ctx = appEnv();
    const { env, state } = ctx;
    env.syncSkinCfg();
    const skinCfg = () => JSON.parse(JSON.stringify(env.__skinCfg));
    assert.deepStrictEqual(skinCfg(), { accent: "#111111", accentColor: "#222222", background: "rev1" });
    env.setAppearancePreview({ accent: "#ff0000", accentColor: "#00ff00" });
    assert.strictEqual(env.__skinCfg.accent, "#ff0000");
    assert.strictEqual(env.__skinCfg.accentColor, "#00ff00");
    assert.strictEqual(env.__skinCfg.background, "rev1", "只改选色时背景仍用已保存 rev");
    assert.strictEqual(state.settings.accent, "#111111", "选色预览不能写 state.settings.accent");
    assert.strictEqual(state.settings.accentColor, "#222222");
    env.setAppearancePreview({ backgroundDataUrl: PREVIEW_DATA_URL, backgroundCleared: false });
    assert.strictEqual(env.__skinCfg.background, "", "背景预览期间不暴露已保存 rev（避免先闪旧图）");
    assert.strictEqual(state.settings.background, "rev1");
    env.setAppearancePreview({ backgroundDataUrl: "", backgroundCleared: true });
    assert.strictEqual(env.__skinCfg.background, "", "待清除预览同样不暴露 rev");
    assert.strictEqual(state.settings.background, "rev1");
    env.resetAppearancePreview();
    assert.strictEqual(env.__appearancePreview, null);
    assert.deepStrictEqual(skinCfg(), { accent: "#111111", accentColor: "#222222", background: "rev1" });
    assert.strictEqual(state.settings.accent, "#111111");
  });
  await check("FE-15 refreshSettingsTexts 按预览判断自定义提示，且不写输入值", async () => {
    const ctx = appEnv();
    await openSettings(ctx);
    ctx.get("sAccent").value = "#ff0000";
    ctx.fire(ctx.get("sAccent"), "input");
    // 未保存的 accent 预览：提示保持「自定义颜色」，不能被重译回未设置
    ctx.env.I18N.lang = "en";
    ctx.env.refreshSettingsTexts();
    assert.strictEqual(ctx.get("accentHint").textContent, "自定义颜色", "英文未收录该键时回退源文，但不应变回未设置");
    assert.strictEqual(ctx.get("sSystem").value, "", "重译不能写输入值");
    ctx.env.I18N.lang = "zh";
    ctx.env.setAppearancePreview({ backgroundDataUrl: PREVIEW_DATA_URL });
    ctx.env.updateDefaultBackgroundUI();
    assert.ok(ctx.get("sBgHint").textContent.includes("已选择背景图（保存后生效）"));
    assert.strictEqual(ctx.get("sBgImage").src, PREVIEW_DATA_URL);
    assert.strictEqual(ctx.get("sBgImage").style.display, "");
    ctx.env.resetAppearancePreview();
    assert.ok(ctx.get("sBgHint").textContent.includes("已设置自定义背景"), "重置后回到已保存背景提示");
  });
}
// ============================================================ 2. 选色预览 / 关闭还原 / 保存提交
async function accentTests() {
  await check("FE-15 选色只进预览：自动保存不带预览值，Esc 关闭还原，保存后才写入 state.settings", async () => {
    const ctx = appEnv();
    const { env, state } = ctx;
    await openSettings(ctx);
    ctx.get("sAccent").value = "#ff0000";
    ctx.fire(ctx.get("sAccent"), "input");
    ctx.get("sAccentColor").value = "#00ff00";
    ctx.fire(ctx.get("sAccentColor"), "input");
    assert.strictEqual(state.settings.accent, "#111111", "输入主题色不能直接改 state.settings");
    assert.strictEqual(state.settings.accentColor, "#222222", "输入强调色不能直接改 state.settings");
    assert.strictEqual(env.__skinCfg.accent, "#ff0000", "页面应立刻应用主题色预览");
    assert.strictEqual(env.__skinCfg.accentColor, "#00ff00");
    assert.strictEqual(ctx.get("accentHint").textContent, "自定义颜色");
    // 聊天输入触发的自动 save()：只带已保存外观，预览值不在 state 里
    const input = ctx.get("input");
    input.value = "自动保存草稿";
    ctx.fire(input, "input");
    assert.strictEqual(ctx.calls.save.length, 1, "输入应触发自动保存");
    const saved = ctx.calls.save[ctx.calls.save.length - 1];
    assert.strictEqual(saved.accent, "#111111", "自动保存不能带未保存的 accent 预览");
    assert.strictEqual(saved.accentColor, "#222222", "自动保存不能带未保存的 accentColor 预览");
    assert.ok(!JSON.stringify(state).includes("#ff0000"), "预览值不能出现在 state 里");
    assert.ok(!JSON.stringify(state).includes("#00ff00"));
    // Esc 关闭（未保存）→ 预览丢弃、视觉回退、state 不变
    await closeByEscape(ctx);
    assert.ok(!env.__appearancePreview, "关闭后预览层应清空");
    assert.strictEqual(env.__skinCfg.accent, "#111111", "关闭后视觉回退已保存主题色");
    assert.strictEqual(env.__skinCfg.accentColor, "#222222");
    assert.strictEqual(state.settings.accent, "#111111");
    assert.strictEqual(ctx.get("settingsMask").style.display, "none");
    assert.strictEqual(ctx.calls.save.length, 1, "关闭设置本身不应再触发保存");
    // 重开 → 表单从已保存值开始；再预览并点保存 → 提交
    await openSettings(ctx);
    assert.strictEqual(ctx.get("sAccent").value, "#111111", "重开表单应回到已保存主题色");
    assert.strictEqual(ctx.get("sAccentColor").value, "#222222");
    ctx.get("sAccent").value = "#ff0000";
    ctx.fire(ctx.get("sAccent"), "input");
    ctx.get("sAccentColor").value = "#00ff00";
    ctx.fire(ctx.get("sAccentColor"), "input");
    await ctx.get("sSave").click();
    await flush(6);
    assert.strictEqual(state.settings.accent, "#ff0000", "点保存后 accent 才写入 state.settings");
    assert.strictEqual(state.settings.accentColor, "#00ff00");
    assert.strictEqual(env.__skinCfg.accent, "#ff0000", "保存后仍显示刚保存的主题色");
    assert.ok(!env.__appearancePreview, "保存关闭后预览层清空");
    assert.strictEqual(ctx.get("settingsMask").style.display, "none");
    assert.strictEqual(ctx.calls.save.length, 2, "保存应触发落盘");
    assert.strictEqual(ctx.calls.save[1].accent, "#ff0000");
    assert.ok(ctx.get("toast").textContent.includes("设置已保存"), "保存成功提示");
  });
  await check("FE-15 点遮罩/× 关闭同样丢弃预览；恢复默认也清预览", async () => {
    const ctx = appEnv();
    const { env, state } = ctx;
    await openSettings(ctx);
    ctx.get("sAccent").value = "#abcdef";
    ctx.fire(ctx.get("sAccent"), "input");
    assert.strictEqual(env.__skinCfg.accent, "#abcdef");
    // 点遮罩（target === setMask）
    const mask = ctx.get("settingsMask");
    fire(ctx.doc, mask, "mousedown");
    await flush(2);
    assert.ok(!env.__appearancePreview, "遮罩关闭应丢弃预览");
    assert.strictEqual(env.__skinCfg.accent, "#111111");
    assert.strictEqual(state.settings.accent, "#111111");
    await openSettings(ctx);
    ctx.get("sAccent").value = "#abcdef";
    ctx.fire(ctx.get("sAccent"), "input");
    ctx.get("sSysOverride").checked = false;
    // 恢复默认：清空预览 + 默认 state + 已保存背景走旧逻辑 POST clear
    env.fetchHandler = async () => ({ ok: true, json: async () => ({ ok: true }) });
    ctx.get("sReset").click();
    await flush(6);
    assert.ok(!env.__appearancePreview, "恢复默认应同步清预览");
    assert.strictEqual(env.__skinCfg.accent, "", "恢复默认后外观回到默认");
    assert.strictEqual(state.settings.accent, "");
    assert.strictEqual(state.settings.background, "");
    const clear = ctx.calls.fetch.find((f) => f.url === "/api/model-background");
    assert.ok(clear && clear.body.clear === true && clear.body.role === "__default__",
      "有已保存背景时恢复默认仍按旧逻辑 POST clear");
    assert.strictEqual(ctx.get("sBgImage").style.display, "none");
    assert.ok(ctx.get("sBgHint").textContent.includes("主题渐变"));
  });
}
// ============================================================ 3. 背景上传预览 / 取消不写 sidecar
async function backgroundPreviewTests() {
  await check("FE-15 背景上传只进预览：即时可见、自动保存不带、Esc 关闭还原且不写 sidecar", async () => {
    const ctx = appEnv({ settings: { background: "" } });
    const { env, state, calls } = ctx;
    await openSettings(ctx);
    assert.strictEqual(ctx.get("sBgImage").style.display, "none");
    ctx.get("sUserName").value = "未保存草稿";
    const fileInput = ctx.get("bgImageFile");
    fileInput.files = [{}];
    await ctx.fire(fileInput, "change");
    await flush(6);
    const pv = env.__appearancePreview;
    assert.ok(pv && pv.backgroundDataUrl === PREVIEW_DATA_URL, "上传应写入预览 data URL");
    assert.strictEqual(state.settings.background, "", "上传不能立刻改 state.settings.background");
    assert.strictEqual(calls.fetch.filter((f) => f.url === "/api/model-background").length, 0,
      "上传预览阶段不能 POST sidecar");
    assert.strictEqual(env.__skinCfg.background, "", "预览期间配置不暴露旧 rev");
    assert.strictEqual(ctx.get("sBgImage").src, PREVIEW_DATA_URL, "设置弹窗预览图应是 data URL");
    assert.strictEqual(ctx.get("sBgImage").style.display, "");
    assert.ok(ctx.get("sBgHint").textContent.includes("已选择背景图（保存后生效）"));
    assert.strictEqual(ctx.get("sUserName").value, "未保存草稿", "上传背景不能覆盖其它未保存草稿");
    // 自动保存（输入框）不携带预览 data URL
    const input = ctx.get("input");
    input.value = "x";
    ctx.fire(input, "input");
    const saved = calls.save[calls.save.length - 1];
    assert.strictEqual(saved.background, "", "自动保存不能带背景预览");
    assert.ok(!JSON.stringify(state).includes("data:image"), "state 里不能出现预览 data URL");
    // Esc 关闭 → 预览丢弃；设置弹窗预览图隐藏；页面上也无预览背景；sidecar 仍未写
    await closeByEscape(ctx);
    assert.ok(!env.__appearancePreview);
    assert.strictEqual(ctx.get("sBgImage").style.display, "none");
    assert.strictEqual(ctx.get("sBgImage").getAttribute("src"), null, "清空预览后应移除预览图 src");
    assert.ok(ctx.get("sBgHint").textContent.includes("主题渐变"), "关闭后回到已保存（无背景）提示");
    assert.strictEqual(env.__skinCfg.background, "");
    assert.strictEqual(state.settings.background, "");
    assert.strictEqual(calls.fetch.filter((f) => f.url === "/api/model-background").length, 0,
      "取消后仍不能写 sidecar");
    assert.strictEqual(ctx.get("sUserName").value, "未保存草稿");
  });
  await check("FE-15 背景上传保存：先 POST __default__ background，再写 rev 并 save；清除同理", async () => {
    const ctx = appEnv({ settings: { background: "" } });
    const { env, state, calls } = ctx;
    await openSettings(ctx);
    const fileInput = ctx.get("bgImageFile");
    fileInput.files = [{}];
    await ctx.fire(fileInput, "change");
    await flush(4);
    assert.strictEqual(state.settings.background, "", "保存前仍是空");
    await ctx.get("sSave").click();
    await flush(6);
    const posts = calls.fetch.filter((f) => f.url === "/api/model-background");
    assert.strictEqual(posts.length, 1, "保存时才 POST 一次背景");
    assert.deepStrictEqual(posts[0].body, { role: "__default__", background: PREVIEW_DATA_URL });
    assert.strictEqual(state.settings.background, "newrev", "保存后 state.settings.background 应为新 rev");
    assert.ok(!env.__appearancePreview, "保存关闭后预览层清空");
    assert.strictEqual(env.__skinCfg.background, "newrev", "渲染改用持久 rev");
    assert.strictEqual(ctx.get("sBgImage").src, "/api/model-background?role=__default__&rev=newrev");
    assert.strictEqual(ctx.get("sBgImage").style.display, "");
    assert.ok(ctx.get("sBgHint").textContent.includes("已设置自定义背景"));
    const saved = calls.save[calls.save.length - 1];
    assert.strictEqual(saved.background, "newrev", "save() 应带新 rev");
    assert.ok(ctx.get("toast").textContent.includes("设置已保存"));
    assert.ok(ctx.get("toast").textContent.includes("背景图已更新"));
    // 清除：先预览（隐藏），保存才 POST clear
    await openSettings(ctx);
    assert.strictEqual(ctx.get("sBgImage").src, "/api/model-background?role=__default__&rev=newrev");
    ctx.get("btnBgImageReset").click();
    await flush(3);
    assert.strictEqual(state.settings.background, "newrev", "清除预览不能立刻改 state.settings");
    assert.strictEqual(calls.fetch.filter((f) => f.url === "/api/model-background").length, 1,
      "清除预览阶段不能 POST");
    assert.strictEqual(ctx.get("sBgImage").style.display, "none");
    assert.ok(ctx.get("sBgHint").textContent.includes("已清除背景图（保存后生效）"));
    assert.strictEqual(env.__skinCfg.background, "", "预览清除后页面立即不铺全局背景");
    assert.ok(env.__appearancePreview && env.__appearancePreview.backgroundCleared);
    // 不保存、Esc 关闭 → 恢复已保存背景
    await closeByEscape(ctx);
    assert.ok(!env.__appearancePreview);
    assert.strictEqual(state.settings.background, "newrev");
    assert.strictEqual(env.__skinCfg.background, "newrev", "取消清除后已保存背景回来");
    assert.strictEqual(ctx.get("sBgImage").src, "/api/model-background?role=__default__&rev=newrev");
    assert.ok(ctx.get("sBgHint").textContent.includes("已设置自定义背景"));
    assert.strictEqual(calls.fetch.filter((f) => f.url === "/api/model-background").length, 1);
    // 重开 → 清除 → 保存 → POST clear，state 清空
    await openSettings(ctx);
    ctx.get("btnBgImageReset").click();
    await flush(2);
    await ctx.get("sSave").click();
    await flush(6);
    const posts2 = calls.fetch.filter((f) => f.url === "/api/model-background");
    assert.strictEqual(posts2.length, 2, "保存清除时 POST 一次 clear");
    assert.deepStrictEqual(posts2[1].body, { role: "__default__", clear: true });
    assert.strictEqual(state.settings.background, "", "清除保存后 settings.background 为空");
    assert.strictEqual(env.__skinCfg.background, "");
    assert.strictEqual(ctx.get("sBgImage").style.display, "none");
    assert.ok(ctx.get("sBgHint").textContent.includes("主题渐变"));
    assert.ok(ctx.get("toast").textContent.includes("已清除背景图"));
  });
  await check("FE-15 背景保存失败：提示、不提交其它字段、保留预览可重试", async () => {
    const ctx = appEnv({ settings: { background: "rev1" } });
    const { env, state, calls } = ctx;
    let fail = true;
    env.fetchHandler = async () => {
      if (fail) return { ok: false, status: 500, json: async () => ({ error: "磁盘满了" }) };
      return { ok: true, json: async () => ({ look: { bg: "retryrev" } }) };
    };
    await openSettings(ctx);
    ctx.get("sUserName").value = "本次也不应提交";
    ctx.get("sAccent").value = "#ff0000";
    ctx.fire(ctx.get("sAccent"), "input");
    const fileInput = ctx.get("bgImageFile");
    fileInput.files = [{}];
    await ctx.fire(fileInput, "change");
    await flush(4);
    const savesBefore = calls.save.length;
    await ctx.get("sSave").click();
    await flush(6);
    assert.strictEqual(state.settings.userName, "", "背景提交失败时其它设置字段不能提交");
    assert.strictEqual(state.settings.accent, "#111111", "背景提交失败时 accent 不能提交");
    assert.strictEqual(state.settings.background, "rev1", "背景提交失败时保留旧 rev");
    assert.strictEqual(calls.save.length, savesBefore, "失败时不应触发 save()");
    assert.ok(env.__appearancePreview && env.__appearancePreview.backgroundDataUrl === PREVIEW_DATA_URL,
      "失败后预览保留，可重试");
    assert.ok(ctx.get("sBgHint").textContent.includes("保存失败：磁盘满了"), "失败提示写到背景 hint");
    assert.ok(ctx.get("toast").textContent.includes("保存失败：磁盘满了"));
    assert.notStrictEqual(ctx.get("settingsMask").style.display, "none", "失败时弹窗保持打开");
    assert.strictEqual(ctx.get("sSave").disabled, false, "失败后保存按钮恢复可点");
    // 重试成功
    fail = false;
    await ctx.get("sSave").click();
    await flush(6);
    assert.strictEqual(state.settings.background, "retryrev", "重试后背景 rev 生效");
    assert.strictEqual(state.settings.accent, "#ff0000", "重试成功后其它字段一起提交");
    assert.strictEqual(state.settings.userName, "本次也不应提交");
    assert.ok(!env.__appearancePreview);
    assert.strictEqual(ctx.get("settingsMask").style.display, "none");
    const posts = calls.fetch.filter((f) => f.url === "/api/model-background");
    assert.strictEqual(posts.length, 2, "失败一次 + 重试一次");
  });
}
// ============================================================ 4. skins.tick 用 data URL 预览
async function skinsTests() {
  await check("FE-15 skins.tick：预览 data URL 铺图，模型卡背景仍优先，清预览回已保存 rev", async () => {
    const byId = new Map();
    const setVars = {};
    const doc = {
      documentElement: { style: { setProperty(k, v) { setVars[k] = v; }, colorScheme: "" } },
      getElementById(id) {
        if (!byId.has(id)) {
          const el = makeElement("div", doc);
          el.id = id;
          if (id === "model") { el.value = "qwen"; el.addEventListener = () => {}; }
          if (id === "app") el.className = "";
          byId.set(id, el);
        }
        return byId.get(id);
      },
      createElement() { return makeElement("canvas", doc); },
    };
    const bgA = makeElement("div", doc); const bgB = makeElement("div", doc);
    byId.set("bgA", bgA); byId.set("bgB", bgB);
    const app = makeElement("div", doc); app.id = "app"; byId.set("app", app);
    const tint = makeElement("div", doc); tint.id = "tint"; byId.set("tint", tint);
    const env = {
      console, document: doc, chrome: null,
      I18N: { t: (s) => s },
      setTimeout, clearTimeout, setInterval: () => 0,
      localStorage: { setItem() {}, getItem: () => null },
      fetch: async () => ({
        ok: true,
        json: async () => ({
          fallback: "night",
          families: { night: {
            title: "TL Harness", bg0: "#ffffff", bg1: "#f0f0f0", panel: "#ffffff", panel2: "#eeeeee",
            line: "#cccccc", line2: "#bbbbbb", text: "#111111", dim: "#555555", accent: "#4d6aff",
            accentSoft: "rgba(77,106,255,.2)", userBg: "#eef2ff", userLine: "#ccd6ff",
          } },
        }),
      }),
      Image: function FakeImage() {
        this.onload = null; this.onerror = null;
        Object.defineProperty(this, "src", {
          set() { if (this.onerror) this.onerror(); }, get() { return ""; },
        });
      },
      __skinCfg: { accent: "", accentColor: "", background: "rev1" },
      __themeCfg: {},
      __themeAlias: {},
      __hasModelBackground: false,
    };
    env.window = env;
    vm.createContext(env);
    vm.runInContext(readChat("skins.js"), env, { filename: "skins.js" });
    for (let i = 0; i < 10 && typeof env.__skinRefresh !== "function"; i += 1) await tick();
    assert.strictEqual(typeof env.__skinRefresh, "function", "skins 应完成 boot");
    env.__enableSkins();
    env.__skinRefresh();
    // 只有当前 active 的图层可见；旧图层保留上一次 backgroundImage 字符串但不能当「已铺图」。
    const activeBg = () => [bgA, bgB].filter((l) => l.classList.contains("on"))
      .map((l) => l.style.backgroundImage || "").join(" ");
    assert.strictEqual(env.__hasModelBackground, true, "已保存 rev1 时应标记有背景");
    assert.ok(activeBg().includes("rev=rev1"), "已保存 rev 应铺到 active 图层");
    // 预览 data URL（未保存）：直接铺图，不改 cfg.background
    env.__appearancePreview = { backgroundDataUrl: PREVIEW_DATA_URL };
    env.__skinRefresh();
    assert.strictEqual(env.__hasModelBackground, true, "预览背景也要启用空态/自适应背景标记");
    assert.strictEqual(tint.style.opacity, "0", "预览背景时不再压暗");
    let both = activeBg();
    assert.ok(both.includes(PREVIEW_DATA_URL), "应把预览 data URL 铺到背景层: " + both);
    // 模型卡背景优先于预览 data URL
    env.__themeCfg = { qwen: { bg: "modelrev" } };
    env.__themeRefresh();
    both = activeBg();
    assert.ok(both.includes("role=qwen") && both.includes("rev=modelrev"), "模型卡背景应覆盖预览: " + both);
    assert.ok(!both.includes(PREVIEW_DATA_URL), "模型卡覆盖时不应出现预览 data URL");
    // 去掉模型卡覆盖 → 回到预览 data URL
    env.__themeCfg = {};
    env.__themeRefresh();
    both = activeBg();
    assert.ok(both.includes(PREVIEW_DATA_URL), "模型卡覆盖移除后应回到预览背景");
    // 预览清除（backgroundCleared）：不铺图；取消预览后恢复已保存 rev。
    // 真实流程里 core.syncSkinCfg 预览期间把 __skinCfg.background 置空，这里同步模拟该合并结果。
    env.__appearancePreview = { backgroundCleared: true };
    env.__skinCfg.background = "";
    env.__skinRefresh();
    both = activeBg();
    assert.strictEqual(env.__hasModelBackground, false, "预览清除后应无背景标记");
    assert.ok(!both.includes("data:image"), "预览清除不应铺 data URL");
    env.__appearancePreview = null;
    env.__skinCfg.background = "rev1";
    env.__skinRefresh();
    assert.strictEqual(env.__hasModelBackground, true);
    both = activeBg();
    assert.ok(both.includes("rev=rev1"), "取消预览后回到已保存 rev");
  });
}
(async () => {
  await mergeTests();
  await accentTests();
  await backgroundPreviewTests();
  await skinsTests();
  if (failures.length) {
    failures.forEach((f) => console.error("FAIL " + f));
    console.error("\n有断言失败（通过 " + passed + " 项）");
    process.exitCode = 1;
  } else {
    console.log("audit_appearance_preview_2026_12_23: " + passed + " 项行为测试全部通过");
  }
})().catch((e) => {
  console.error(e && e.stack ? e.stack : e);
  process.exit(1);
});
