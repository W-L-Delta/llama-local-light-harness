// lightbox_a11y_2026_12_23.test.cjs —— §6 图片灯箱对话框语义/键盘打开/Esc 关闭/焦点还原
// 用真实 send.js + 最小 DOM：缩略图 Enter/Space 可打开，灯箱 role=dialog + aria-label，
// Esc / 点击关闭，关闭后焦点回到打开前的元素。
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const ROOT = path.join(__dirname, "..", "..");
const SEND = fs.readFileSync(path.join(ROOT, "web", "assets", "chat", "send.js"), "utf8");

function element(tag, doc) {
  const listeners = {};
  const el = {
    tagName: String(tag || "div").toUpperCase(), id: "", className: "", style: {}, dataset: {},
    attrs: {}, children: [], parentNode: null, value: "", src: "", innerHTML: "", textContent: "",
    _listeners: listeners,
    classList: {
      _s: new Set(),
      add(c) { this._s.add(c); }, remove(c) { this._s.delete(c); }, contains(c) { return this._s.has(c); },
    },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; },
    addEventListener(type, fn) { (listeners[type] || (listeners[type] = [])).push(fn); },
    appendChild(c) { c.parentNode = this; this.children.push(c); return c; },
    querySelector(sel) {
      if (!this._qs) this._qs = {};
      if (!this._qs[sel]) this._qs[sel] = element(sel === "img" ? "img" : "span", doc);
      return this._qs[sel];
    },
    focus() { doc.activeElement = this; },
    closest() { return null; },
    removeAttribute(k) { delete this.attrs[k]; },
  };
  return el;
}

function makeEnv() {
  const byId = new Map();
  const doc = {
    _listeners: {}, activeElement: null,
    createElement(tag) { return element(tag, doc); },
    getElementById(id) {
      if (!byId.has(id)) { const el = element("div", doc); el.id = id; byId.set(id, el); }
      return byId.get(id);
    },
    addEventListener(type, fn) { (this._listeners[type] || (this._listeners[type] = [])).push(fn); },
  };
  const EN = { "图片预览": "Image preview", "查看图片": "View image", "移除": "Remove" };
  const env = {
    console, document: doc,
    I18N: { t: (s, p) => (EN[s] || s) },
    isActivateKey: (e) => e.key === "Enter" || e.key === " ",
    $: (id) => doc.getElementById(id),
    esc: (s) => String(s),
    pendingAtts: [],
    setTimeout, clearTimeout,
  };
  env.window = env;
  vm.createContext(env);
  vm.runInContext(SEND, env, { filename: "send.js" });
  return { env, doc, byId };
}

let passed = 0;
const failures = [];
function check(name, fn) {
  try { fn(); passed += 1; }
  catch (e) { failures.push(name + ": " + (e.stack || e.message)); }
}

check("§6 缩略图 Enter 打开灯箱：dialog 语义、焦点移入，Esc 关闭并还原焦点", () => {
  const { env, doc } = makeEnv();
  const att = { kind: "image", name: "p.png", url: "data:image/png;base64,AA" };
  env.pendingAtts = [att];
  env.renderAttach();
  const strip = doc.getElementById("attachStrip");
  const thumb = strip.children[0];
  assert.ok(thumb, "应渲染缩略图");
  const img = thumb.querySelector("img");
  assert.strictEqual(img.src, att.url);
  assert.strictEqual(img.getAttribute("tabindex"), "0", "缩略图应可 Tab 聚焦");
  assert.strictEqual(img.getAttribute("role"), "button");
  assert.strictEqual(img.getAttribute("aria-label"), "View image", "缩略图 aria-label 应可译");
  assert.ok(img._listeners.keydown && img._listeners.keydown.length === 1, "缩略图应有键盘处理");

  const opener = element("img", doc);
  doc.activeElement = opener;
  let prevented = false;
  img._listeners.keydown[0]({ key: "Enter", preventDefault() { prevented = true; } });
  assert.ok(prevented, "Enter 应 preventDefault 并打开灯箱");
  const lb = doc.getElementById("lightbox");
  assert.strictEqual(lb.getAttribute("role"), "dialog", "灯箱容器应有 dialog 语义");
  assert.strictEqual(lb.getAttribute("aria-modal"), "true");
  assert.strictEqual(lb.getAttribute("tabindex"), "-1");
  assert.ok(lb.classList.contains("show"), "灯箱应显示");
  assert.strictEqual(lb.getAttribute("aria-label"), "Image preview", "灯箱应带可译 aria-label");
  assert.strictEqual(lb.querySelector("img").src, att.url);
  assert.strictEqual(doc.activeElement, lb, "焦点应移入灯箱（Esc 立即作用）");
  const keys = doc._listeners.keydown || [];
  assert.strictEqual(keys.length, 1, "应只注册一个 document keydown（lightboxBound 防重复）");

  let escPrevented = false;
  keys[0]({ key: "Escape", preventDefault() { escPrevented = true; } });
  assert.ok(escPrevented, "Esc 应 preventDefault");
  assert.ok(!lb.classList.contains("show"), "Esc 应关闭灯箱");
  assert.strictEqual(doc.activeElement, opener, "关闭后焦点应回到打开前的元素");

  // 再次打开（Space）→ 点灯箱本身关闭；重复 showImage 不重复绑定 document 监听
  env.showImage(att.url);
  assert.ok(lb.classList.contains("show"));
  assert.strictEqual((doc._listeners.keydown || []).length, 1, "重复打开不能叠监听");
  const click = lb._listeners.click || [];
  assert.strictEqual(click.length, 1, "灯箱点击关闭只绑定一次");
  click[0]({});
  assert.ok(!lb.classList.contains("show"), "点击灯箱应关闭");
  assert.strictEqual(doc.activeElement, opener, "点击关闭也还原焦点");
});

check("§6 缩略图 Space/click 也能打开；非激活键不拦截", () => {
  const { env, doc } = makeEnv();
  const att = { kind: "image", name: "p.png", url: "data:image/png;base64,BB" };
  env.pendingAtts = [att];
  env.renderAttach();
  const img = doc.getElementById("attachStrip").children[0].querySelector("img");
  let prevented = false;
  img._listeners.keydown[0]({ key: "Tab", preventDefault() { prevented = true; } });
  assert.ok(!prevented, "Tab 不应打开灯箱");
  assert.ok(!doc.getElementById("lightbox").classList.contains("show"));
  img._listeners.keydown[0]({ key: " ", preventDefault() {} });
  assert.ok(doc.getElementById("lightbox").classList.contains("show"), "Space 应打开灯箱");
  doc.getElementById("lightbox")._listeners.click[0]({});
  img._listeners.click[0]({});
  assert.ok(doc.getElementById("lightbox").classList.contains("show"), "缩略图点击应打开灯箱");
});

if (failures.length) {
  failures.forEach((f) => console.error("FAIL " + f));
  console.error("\n有断言失败（通过 " + passed + " 项）");
  process.exitCode = 1;
} else {
  console.log("lightbox_a11y_2026_12_23: " + passed + " 项行为测试全部通过");
}
