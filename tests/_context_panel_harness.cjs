// _context_panel_harness.cjs —— contexts 面板 JS 测试夹具：最小 DOM、真实模块的 VM 环境与可编排 fetch。
// 由 tests/js/context_panel_2026_12_23.test.cjs 使用；不单独作为测试运行。
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const ROOT = path.join(__dirname, "..");
const CHAT = path.join(ROOT, "web", "assets", "chat");
const VIEW_SRC = fs.readFileSync(path.join(CHAT, "context-view.js"), "utf8");
const PANEL_SRC = fs.readFileSync(path.join(CHAT, "context-panel.js"), "utf8");
const DIALOGS_SRC = fs.readFileSync(path.join(CHAT, "dialogs.js"), "utf8");
const I18N_SRC = fs.readFileSync(path.join(CHAT, "i18n.js"), "utf8");
const I18N_CONTEXT_SRC = fs.readFileSync(path.join(CHAT, "i18n-context.js"), "utf8");

// ---------------- 最小 DOM（只实现面板用到的 API；innerHTML 一律拒绝，防注入回退） ----------------
function makeDom() {
  class ClassList {
    constructor(el) { this.el = el; }
    _set() { return new Set(String(this.el.attrs.class || "").split(/\s+/).filter(Boolean)); }
    _save(s) { this.el.attrs.class = Array.from(s).join(" "); }
    add(...cs) { const s = this._set(); cs.forEach((c) => s.add(c)); this._save(s); }
    remove(...cs) { const s = this._set(); cs.forEach((c) => s.delete(c)); this._save(s); }
    contains(c) { return this._set().has(c); }
    toggle(c, on) { const s = this._set(); const want = on === undefined ? !s.has(c) : !!on; if (want) s.add(c); else s.delete(c); this._save(s); return want; }
  }
  class El {
    constructor(tag, doc) {
      this.tagName = String(tag).toUpperCase();
      this.ownerDocument = doc;
      this.attrs = {};
      this.children = [];
      this.parentNode = null;
      this.style = {};
      this.listeners = {};
      this.disabled = false;
      this.hidden = false;
      this.type = "";
      this._text = "";
      this.classList = new ClassList(this);
    }
    get id() { return this.attrs.id || ""; }
    set id(v) { this.attrs.id = String(v); }
    get className() { return this.attrs.class || ""; }
    set className(v) { this.attrs.class = String(v); }
    get title() { return this.attrs.title || ""; }
    set title(v) { this.attrs.title = String(v); }
    get firstChild() { return this.children[0] || null; }
    get textContent() { return this._text; }
    set textContent(v) {
      this._text = String(v == null ? "" : v);
      this.children.forEach((c) => { c.parentNode = null; });
      this.children = [];
    }
    get innerHTML() { return ""; }
    set innerHTML(v) { throw new Error("innerHTML 被禁止：" + String(v).slice(0, 40)); }
    setAttribute(k, v) {
      this.attrs[k] = String(v);
      if (k === "disabled") this.disabled = true;
      if (k === "hidden") this.hidden = true;
    }
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
    removeAttribute(k) { delete this.attrs[k]; if (k === "disabled") this.disabled = false; }
    appendChild(c) {
      if (c.parentNode) c.parentNode.removeChild(c);
      c.parentNode = this;
      this.children.push(c);
      return c;
    }
    removeChild(c) {
      const i = this.children.indexOf(c);
      if (i >= 0) this.children.splice(i, 1);
      c.parentNode = null;
      return c;
    }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
    contains(node) { for (let n = node; n; n = n.parentNode) if (n === this) return true; return false; }
    addEventListener(type, fn) { (this.listeners[type] || (this.listeners[type] = [])).push(fn); }
    dispatch(type, ev) {
      const e = ev || {};
      if (!e.target) e.target = this;
      if (!e.preventDefault) e.preventDefault = () => { e.defaultPrevented = true; };
      (this.listeners[type] || []).forEach((fn) => fn(e));
      return e;
    }
    click() { if (this.disabled) return; this.dispatch("click", { target: this, preventDefault() {} }); }
    focus() { this.ownerDocument.activeElement = this; }
    querySelectorAll(sel) { return queryAll(this, sel); }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  }
  function matchOne(el, part) {
    part = part.trim();
    const tag = part.match(/^[a-zA-Z][\w-]*/);
    if (tag) { if (el.tagName !== tag[0].toUpperCase()) return false; part = part.slice(tag[0].length); }
    const re = /#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:=["']?([^"'\]]*)["']?)?\]/g;
    let m;
    while ((m = re.exec(part))) {
      if (m[1] && el.id !== m[1]) return false;
      if (m[2] && !el.classList.contains(m[2])) return false;
      if (m[3]) {
        const got = el.getAttribute(m[3]);
        if (m[4] === undefined) { if (got == null) return false; } else if (got !== m[4]) return false;
      }
    }
    return true;
  }
  function matches(el, sel) { return String(sel).split(",").some((part) => matchOne(el, part)); }
  function queryAll(root, sel) {
    const out = [];
    const walk = (node) => {
      (node.children || []).forEach((c) => {
        if (matches(c, sel)) out.push(c);
        walk(c);
      });
    };
    walk(root);
    return out;
  }
  const body = new El("body", null);
  const doc = {
    body, activeElement: null, _listeners: {},
    createElement(tag) { return new El(tag, doc); },
    getElementById(id) { return queryAll(body, "#" + id)[0] || null; },
    querySelectorAll(sel) { return queryAll(body, sel); },
    querySelector(sel) { return queryAll(body, sel)[0] || null; },
    addEventListener(type, fn) { (this._listeners[type] || (this._listeners[type] = [])).push(fn); },
    dispatch(type, ev) { (this._listeners[type] || []).forEach((fn) => fn(ev || {})); },
    contains(node) { return body.contains(node); },
  };
  body.ownerDocument = doc;
  return { doc, El };
}
function allText(node) {
  let out = node.textContent || "";
  (node.children || []).forEach((c) => { out += "\n" + allText(c); });
  return out;
}

// ---------------- VM 环境：真实模块 + 词表 + 可编排 fetch / dialog ----------------
function loadEn() {
  const EN = {};
  const ctx = { console, I18N: { register(map) { Object.assign(EN, map); } } };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(I18N_SRC, ctx, { filename: "i18n.js" });
  vm.runInContext(I18N_CONTEXT_SRC, ctx, { filename: "i18n-context.js" });
  return EN;
}
const EN = loadEn();

function makeEnv() {
  const { doc } = makeDom();
  const mk = (id) => { const b = doc.createElement("button"); b.id = id; doc.body.appendChild(b); return b; };
  const entry = mk("btnCtx");
  const ring = mk("mCtx");
  const popBtn = mk("ctxPanelOpen");
  const state = {
    lang: "zh", toast: [], confirm: [], calls: [], closedPop: 0, refreshCtx: 0,
    dialogResult: true, routes: null, conv: { id: "c1" }, trapped: 0,
  };
  const env = { console, document: doc, setTimeout, clearTimeout };
  env.window = env;
  env.I18N = {
    t(key, vars) {
      let s = state.lang === "en" ? (EN[key] || key) : key;
      if (vars) s = s.replace(/\{([A-Za-z0-9_]+)\}/g, (m, k) => (Object.prototype.hasOwnProperty.call(vars, k) ? String(vars[k]) : m));
      return s;
    },
  };
  env.toast = (msg) => { state.toast.push(String(msg)); };
  env.closeCtxPop = () => { state.closedPop += 1; };
  env.conv = () => state.conv;
  env.refreshCtx = () => { state.refreshCtx += 1; };
  env.esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  env.fetch = async (url, init) => {
    state.calls.push({ url: String(url), method: (init && init.method) || "GET", body: init && init.body ? String(init.body) : "" });
    if (!state.routes) throw new Error("unexpected fetch: " + url);
    const res = await state.routes(String(url), init || {});
    return { ok: res.status >= 200 && res.status < 300, status: res.status, json: async () => res.body };
  };
  vm.createContext(env);
  vm.runInContext(VIEW_SRC, env, { filename: "context-view.js" });
  vm.runInContext(DIALOGS_SRC, env, { filename: "dialogs.js" });
  env.trapDialogTab = () => { state.trapped += 1; };
  env.dialog = (opts) => {
    state.confirm.push(opts);
    return Promise.resolve(typeof state.dialogResult === "function" ? state.dialogResult(opts) : state.dialogResult);
  };
  vm.runInContext(PANEL_SRC, env, { filename: "context-panel.js" });
  return { env, doc, entry, ring, popBtn, state };
}

const settle = async () => { await new Promise((r) => setTimeout(r, 0)); await new Promise((r) => setTimeout(r, 0)); };
const reply = (status, body) => async () => ({ status, body });

const SUMMARY_META = {
  id: "s_cur", from: 0, upto: 8, summary: "当前摘要：目标与约束都在。", createdAt: 1766500000000,
  model: "qwen3", lang: "zh", reason: "threshold", chars: 16, estBefore: 900, estAfter: 300,
};
const HISTORY = [
  { id: "s_1", from: 0, upto: 6, summary: "旧摘要一：较早的裁剪点。", createdAt: 1766400000000, model: "qwen3", lang: "zh", reason: "manual", chars: 14 },
  { id: "s_2", from: 0, upto: 4, summary: "旧摘要二：最早的记录。", createdAt: 1766300000000, model: "qwen3", lang: "zh", reason: "threshold", chars: 13 },
];
const ARCHIVES = [
  { ref: "ctx_aaaaaaaaaaaaaaaa", tool: "read_file", chars: 60000, stored_chars: 60000, lines: 1200, sha256: "aa", created: 1766500100 },
  { ref: "ctx_bbbbbbbbbbbbbbbb", tool: "run_command", chars: 48000, stored_chars: 48000, lines: 900, sha256: "bb", created: 1766490000 },
];
function contextData(over) {
  return Object.assign({
    ok: true, conv: "c1", summary: SUMMARY_META.summary, summaryUpTo: 8,
    summaryMeta: SUMMARY_META, summaryHistory: HISTORY, archives: ARCHIVES,
    ctxUsed: 12345, ctxLimit: 32768, sumThreshold: 0.75, sumKeep: 4, archiveEnabled: true,
  }, over || {});
}

module.exports = { makeEnv, settle, reply, contextData, SUMMARY_META, HISTORY, ARCHIVES, allText, EN };
