// i18n_apply.test.cjs —— F-01 / F-03 / F-06 回归（node + vm，不碰真实浏览器）
//
// 覆盖：
// 1) I18N.apply 不再覆盖被动态接管/忙碌中的节点（#convHead/#btnPerm/#mCtx/#sMigrateLegacy、
//    #btnSum/#sSave 的忙碌文案）——静态节点仍随语言切换；
// 2) 工作区默认名/副本标题写路径落中文哨兵，显示层按语言翻译（不再把英文写进存储）；
// 3) 启动时服务端 settings.language 写回 localStorage（控制台读同一来源）。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const noop = () => {};

function makeEl(attrs, text, opts) {
  const a = Object.assign({}, attrs || {});
  const classes = new Set((opts && opts.classes) || []);
  const obj = {
    textContent: text || "",
    title: (opts && opts.title) || "",
    disabled: !!(opts && opts.disabled),
    _attrs: a,
    classList: {
      contains: (c) => classes.has(c),
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      toggle: (c, on) => { if (on === undefined ? !classes.has(c) : on) classes.add(c); else classes.delete(c); },
    },
    hasAttribute: (n) => Object.prototype.hasOwnProperty.call(a, n),
    getAttribute: (n) => (Object.prototype.hasOwnProperty.call(a, n) ? a[n] : null),
    setAttribute: (n, v) => { a[n] = String(v); if (n === "title") obj.title = String(v); },
  };
  return obj;
}

const store = {};
const els = {
  staticText: makeEl({ "data-i18n": "会话" }, "会话"),
  dynamicText: makeEl({ "data-i18n": "会话", "data-i18n-dynamic": "1" }, "会话 · 默认工作区"),
  staticTitle: makeEl({ "data-i18n-title": "上下文占用（点击看明细）" }, "", { title: "上下文占用（点击看明细）" }),
  dynamicTitle: makeEl({ "data-i18n-title": "本会话的工具权限", "data-i18n-dynamic": "1" }, "",
    { title: "本会话的工具权限：完全 · 信任等级：标准（同类问一次）" }),
  busyBtn: makeEl({ "data-i18n": "摘要" }, "摘要中…", { classes: ["busy"] }),
  disabledBtn: makeEl({ "data-i18n": "保存" }, "保存中…", { disabled: true }),
  placeholder: makeEl({ "data-i18n-placeholder": "发消息…（Enter 换行，Ctrl+Enter 发送）" }, ""),
  migrateBtn: makeEl({ "data-i18n": "迁入旧路径", "data-i18n-dynamic": "1" }, "迁入旧路径（2）"),
};
const all = Object.values(els);

const documentStub = {
  addEventListener: noop,
  dispatchEvent: noop,
  documentElement: { lang: "" },
  body: {},
  querySelectorAll(sel) {
    const attr = sel.replace(/^\[|\]$/g, "");
    return all.filter((e) => Object.prototype.hasOwnProperty.call(e._attrs, attr));
  },
};

const sandbox = {};
sandbox.window = sandbox;
Object.assign(sandbox, {
  document: documentStub,
  localStorage: {
    getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
  },
  addEventListener: noop,
  Headers: function () { this.set = noop; },
  URL,
  CustomEvent: function () {},
  navigator: { userAgent: "" },
  uid: () => "test-id",
});
vm.createContext(sandbox);
for (const rel of [
  "web/assets/i18n.js",
  "web/assets/chat/i18n.js",
  "web/assets/chat/state.js",
]) {
  vm.runInContext(fs.readFileSync(path.join(ROOT, rel), "utf8"), sandbox, { filename: rel });
}

let passed = 0;
function check(name, fn) {
  try {
    fn();
    passed += 1;
  } catch (e) {
    console.error(`FAIL ${name}: ${e.message}`);
    process.exitCode = 1;
  }
}

// ---------------- F-01：apply 不覆盖动态 / 忙碌节点 ----------------
check("英文切换：静态文本/标题/placeholder 正常翻译", () => {
  sandbox.I18N.setLang("en", { persist: false });
  assert.strictEqual(els.staticText.textContent, "Conversations");
  assert.strictEqual(els.staticTitle.title, "Context usage (click for details)");
  assert.match(els.placeholder.getAttribute("placeholder"), /^Message…/);
  assert.strictEqual(documentStub.documentElement.lang, "en");
});

check("英文切换：被动态接管的节点原样保留（#convHead/#btnPerm/#mCtx/#sMigrateLegacy）", () => {
  sandbox.I18N.setLang("en", { persist: false });
  assert.strictEqual(els.dynamicText.textContent, "会话 · 默认工作区");
  assert.strictEqual(els.dynamicTitle.title, "本会话的工具权限：完全 · 信任等级：标准（同类问一次）");
  assert.strictEqual(els.migrateBtn.textContent, "迁入旧路径（2）");
});

check("语言切换：忙碌中的按钮（.busy / disabled）不被 apply 重置", () => {
  sandbox.I18N.setLang("en", { persist: false });
  assert.strictEqual(els.busyBtn.textContent, "摘要中…");
  assert.strictEqual(els.disabledBtn.textContent, "保存中…");
});

check("切回中文：静态恢复中文，动态节点不被动过", () => {
  sandbox.I18N.setLang("zh", { persist: false });
  assert.strictEqual(els.staticText.textContent, "会话");
  assert.strictEqual(els.dynamicText.textContent, "会话 · 默认工作区");
  assert.strictEqual(els.busyBtn.textContent, "摘要中…");
});

check("setSync 写入时把 #sync 标成动态，后续 apply 不会重置同步状态", () => {
  const attrs = {};
  let toggled = null;
  const syncEl = {
    textContent: "",
    setAttribute: (k, v) => { attrs[k] = v; },
    hasAttribute: (k) => Object.prototype.hasOwnProperty.call(attrs, k),
    getAttribute: (k) => attrs[k],
    classList: { toggle: (c, on) => { toggled = [c, on]; } },
  };
  sandbox.document = Object.assign({}, documentStub, {
    getElementById: (id) => (id === "sync" ? syncEl : null),
  });
  sandbox.$ = (id) => (id === "sync" ? syncEl : null);
  sandbox.setSync("已保存 · 12:00", false);
  assert.strictEqual(syncEl.textContent, "已保存 · 12:00");
  assert.strictEqual(attrs["data-i18n-dynamic"], "1");
  assert.deepStrictEqual(toggled, ["bad", false]);
});

// ---------------- F-03：写路径落中文哨兵，显示层翻译 ----------------
check("写路径：normalize({}) 默认工作区落哨兵，英文显示翻译", () => {
  sandbox.DEF_SETTINGS = { language: "zh", system: "", accent: "", accentColor: "", rootWorkspace: "" };
  sandbox.I18N.setLang("en", { persist: false });
  const st = sandbox.normalize({});
  assert.strictEqual(st.workspaces[0].name, "默认工作区", "存储必须是中文哨兵");
  assert.strictEqual(sandbox.wsNameText(st.workspaces[0]), "Default workspace");
  sandbox.I18N.setLang("zh", { persist: false });
  assert.strictEqual(sandbox.wsNameText(st.workspaces[0]), "默认工作区");
});

check("写路径：newWs() 空名落哨兵「工作区」，英文显示 Workspaces", () => {
  sandbox.I18N.setLang("en", { persist: false });
  const w = sandbox.newWs();
  assert.strictEqual(w.name, "工作区");
  assert.strictEqual(sandbox.wsNameText(w), "Workspaces");
  assert.strictEqual(sandbox.newWs("", "/tmp/x").name, "工作区");
  assert.strictEqual(sandbox.newWs("我的项目", "/tmp/y").name, "我的项目");
});

check("副本标题：默认会话副本存「新会话（副本）」，中英都按语言显示", () => {
  sandbox.I18N.setLang("en", { persist: false });
  const copy = { title: sandbox.copyConvTitle({ title: "新会话" }) };
  assert.strictEqual(copy.title, "新会话（副本）", "副本标题也要存中文哨兵");
  assert.strictEqual(sandbox.convTitleText(copy), "New conversation (copy)");
  sandbox.I18N.setLang("zh", { persist: false });
  assert.strictEqual(sandbox.convTitleText(copy), "新会话（副本）");
});

check("副本标题：自定义标题副本保留原题，后缀随语言；多次复制也能翻", () => {
  sandbox.I18N.setLang("en", { persist: false });
  const custom = { title: sandbox.copyConvTitle({ title: "我的笔记" }) };
  assert.strictEqual(custom.title, "我的笔记（副本）");
  assert.strictEqual(sandbox.convTitleText(custom), "我的笔记 (copy)");
  const twice = { title: sandbox.copyConvTitle(custom) };
  assert.strictEqual(twice.title, "我的笔记（副本）（副本）");
  assert.strictEqual(sandbox.convTitleText(twice), "我的笔记 (copy) (copy)");
  sandbox.I18N.setLang("zh", { persist: false });
  assert.strictEqual(sandbox.convTitleText(custom), "我的笔记（副本）");
});

// ---------------- F-06：服务端语言写回 localStorage ----------------
check("F-06：服务端语言优先并写回 localStorage；没存过时保留本机语言", () => {
  for (const k of Object.keys(store)) delete store[k];
  sandbox.I18N.setLang("zh", { persist: true });
  assert.strictEqual(store["llama-lang"], "zh");
  // 服务端是 en，本机是 zh → 以服务端为准并回写（控制台读 localStorage 就一致了）
  assert.strictEqual(sandbox.I18N.adoptServerLang("en"), "en");
  assert.strictEqual(sandbox.I18N.getLang(), "en");
  assert.strictEqual(store["llama-lang"], "en");
  // 服务端没存过语言 → 保留本机
  assert.strictEqual(sandbox.I18N.adoptServerLang(""), "en");
  // 服务端 zh 覆盖本机 en
  assert.strictEqual(sandbox.I18N.adoptServerLang("zh"), "zh");
  assert.strictEqual(store["llama-lang"], "zh");
});

if (process.exitCode) {
  console.error(`\n有断言失败（通过 ${passed} 项）`);
} else {
  console.log(`i18n apply/defaults: ${passed} 项断言全部通过`);
}
