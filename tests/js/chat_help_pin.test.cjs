"use strict";
// chat_help_pin.test.cjs —— 聊天设置「问号圆框」点击/键盘固定说明的行为回归。
// 用真实 web/assets/chat/tooltip.js + 最小 DOM/事件夹具：hover 保留、点击固定、再点/点外部/Esc 收起，
// 固定说明的 Esc 不冒泡到设置弹窗，弹窗关闭时 hideTooltip 连固定说明一起收起。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const SRC = fs.readFileSync(path.join(ROOT, "web", "assets", "chat", "tooltip.js"), "utf8");

function makeEnv() {
  const listeners = { document: Object.create(null), window: Object.create(null) };
  const timers = new Map();
  let nextTimer = 1;
  let dialogEsc = 0;

  function on(target) {
    return (type, fn, capture) => {
      const key = type + (capture ? ":capture" : ":bubble");
      (listeners[target][key] || (listeners[target][key] = [])).push(fn);
    };
  }

  class El {
    constructor(tag) {
      this.tagName = String(tag || "div").toUpperCase();
      this.attrs = Object.create(null);
      this.classes = new Set();
      this.style = {};
      this.hidden = false;
      this.textContent = "";
      this.offsetWidth = 160;
      this.offsetHeight = 28;
      this.parentNode = null;
      this.children = [];
      this.rect = { left: 100, top: 200, width: 15, height: 15, right: 115, bottom: 215 };
    }
    get className() { return Array.from(this.classes).join(" "); }
    set className(v) { this.classes = new Set(String(v || "").split(/\s+/).filter(Boolean)); }
    get isConnected() {
      let n = this;
      while (n) { if (n === body) return true; n = n.parentNode; }
      return false;
    }
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
    }
    setAttribute(name, value) { this.attrs[name] = String(value); }
    removeAttribute(name) { delete this.attrs[name]; }
    hasAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name); }
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; }
    closest(sel) {
      const parts = String(sel).split(",").map((s) => s.trim());
      for (let n = this; n; n = n.parentNode) {
        for (const p of parts) {
          if (p === ".help-dot" && n.classes.has("help-dot")) return n;
          if (p === "[title]" && n.hasAttribute("title")) return n;
          if (p === "[data-tip]" && n.hasAttribute("data-tip")) return n;
        }
      }
      return null;
    }
    contains(other) {
      for (let n = other; n; n = n.parentNode) if (n === this) return true;
      return false;
    }
    getBoundingClientRect() { return Object.assign({}, this.rect); }
  }

  const body = new El("body");
  const document = {
    body,
    createElement: (tag) => new El(tag),
    addEventListener: on("document"),
  };
  const windowObj = { innerWidth: 1024, addEventListener: on("window") };
  const sandbox = {
    document,
    window: windowObj,
    setTimeout(fn) { const id = nextTimer++; timers.set(id, fn); return id; },
    clearTimeout(id) { timers.delete(id); },
  };

  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox, { filename: "tooltip.js" });

  function event(target, extra) {
    return Object.assign({
      target,
      preventDefault() { this.defaultPrevented = true; },
      stopPropagation() { this.propagationStopped = true; },
    }, extra || {});
  }
  function call(target, type, phase, ev) {
    (listeners[target][type + ":" + phase] || []).forEach((fn) => fn(ev));
  }
  // 模拟 document 事件传播：capture → 目标 → bubble；bubble 阶段用计数器模拟设置弹窗的 Esc 处理。
  function fire(type, target, extra) {
    const ev = event(target, extra);
    call("document", type, "capture", ev);
    if (!ev.propagationStopped) {
      if (type === "keydown" && ev.key === "Escape" && !ev.isComposing && ev.keyCode !== 229) dialogEsc += 1;
      call("document", type, "bubble", ev);
    }
    return ev;
  }
  function fireWindow(type, extra) {
    const ev = event(body, extra);
    call("window", type, "capture", ev);
    if (!ev.propagationStopped) call("window", type, "bubble", ev);
    return ev;
  }
  function help(text) {
    const el = new El("span");
    el.className = "help-dot";
    el.setAttribute("role", "button");
    el.setAttribute("tabindex", "0");
    el.setAttribute("aria-label", "说明");
    el.setAttribute("aria-expanded", "false");
    el.setAttribute("title", text);
    el.setAttribute("data-i18n-title", text);
    body.appendChild(el);
    return el;
  }
  function other() {
    const el = new El("div");
    body.appendChild(el);
    return el;
  }
  function tip() {
    return body.children.find((c) => c.className === "tip");
  }
  return {
    sandbox, body, help, other, tip, fireWindow,
    dialogEsc: () => dialogEsc,
    over: (el) => fire("mouseover", el, { relatedTarget: null }),
    out: (el) => fire("mouseout", el, { relatedTarget: null }),
    click: (el) => fire("click", el),
    mousedown: (el) => fire("mousedown", el),
    key: (el, k, extra) => fire("keydown", el, Object.assign({ key: k }, extra || {})),
    flushTimers() {
      const pending = Array.from(timers.values());
      timers.clear();
      pending.forEach((fn) => fn());
    },
  };
}

let passed = 0;
const failures = [];
function check(name, fn) {
  try { fn(); passed += 1; }
  catch (e) { failures.push(name + ": " + e.message); }
}

check("加载后只导出 window.hideTooltip，不提前创建浮层", () => {
  const E = makeEnv();
  assert.strictEqual(typeof E.sandbox.window.hideTooltip, "function");
  assert.strictEqual(E.tip(), undefined);
});

check("悬停仍然延迟显示主题化浮层，移开隐藏并还原 title", () => {
  const E = makeEnv();
  const a = E.help("名字说明");
  E.over(a);
  assert.strictEqual(E.tip(), undefined, "220ms 延迟前不显示");
  E.flushTimers();
  const t = E.tip();
  assert.ok(t, "hover 后应创建 .tip");
  assert.strictEqual(t.hidden, false);
  assert.strictEqual(t.textContent, "名字说明");
  assert.strictEqual(a.getAttribute("title"), null, "hover 时 title 应移入 data-tip");
  assert.strictEqual(a.getAttribute("data-tip"), "名字说明");
  assert.ok(t.style.left.endsWith("px") && t.style.top.endsWith("px"));
  E.out(a);
  assert.strictEqual(t.hidden, true);
  assert.strictEqual(a.getAttribute("title"), "名字说明", "移开后应还原 title");
});

check("点击问号固定：阻止默认/冒泡，aria-expanded=true，悬停离开不关闭", () => {
  const E = makeEnv();
  const a = E.help("名字说明");
  const b = E.help("主题说明");
  E.mousedown(a);
  const ev = E.click(a);
  assert.strictEqual(ev.defaultPrevented, true);
  assert.strictEqual(ev.propagationStopped, true);
  assert.strictEqual(a.getAttribute("aria-expanded"), "true");
  const t = E.tip();
  assert.ok(t && t.hidden === false && t.textContent === "名字说明");
  assert.strictEqual(a.getAttribute("title"), null, "固定期间 title 仍应摘除，避免原生黑框");
  E.over(b);
  E.flushTimers();
  E.out(b);
  assert.strictEqual(t.hidden, false, "固定期间其它 hover 不替换/不关闭");
  assert.strictEqual(t.textContent, "名字说明");
});

check("再次点击同一问号收起并还原 title", () => {
  const E = makeEnv();
  const a = E.help("名字说明");
  E.mousedown(a);
  E.click(a);
  const t = E.tip();
  assert.strictEqual(t.hidden, false);
  E.mousedown(a);
  assert.strictEqual(t.hidden, false, "mousedown 固定问号不应提前收起");
  E.click(a);
  assert.strictEqual(a.getAttribute("aria-expanded"), "false");
  assert.strictEqual(a.getAttribute("title"), "名字说明");
  assert.strictEqual(t.hidden, true);
});

check("点击外部收起固定说明，且不拦截外部点击；固定时可切换到另一个问号", () => {
  const E = makeEnv();
  const a = E.help("A");
  const b = E.help("B");
  const o = E.other();
  E.click(a);
  E.mousedown(o);
  assert.strictEqual(a.getAttribute("aria-expanded"), "true", "mousedown 外部先不收起，由 click 决定");
  const outside = E.click(o);
  assert.strictEqual(outside.propagationStopped, undefined, "外部点击不能被拦截");
  assert.strictEqual(a.getAttribute("aria-expanded"), "false");
  assert.strictEqual(E.tip().hidden, true);
  assert.strictEqual(a.getAttribute("title"), "A");
  E.click(a);
  const evB = E.click(b);
  assert.strictEqual(evB.defaultPrevented, true);
  assert.strictEqual(a.getAttribute("aria-expanded"), "false");
  assert.strictEqual(b.getAttribute("aria-expanded"), "true");
  assert.strictEqual(E.tip().textContent, "B");
});

check("固定说明按 Esc 只收起说明并拦截冒泡，第二次 Esc 才交给设置弹窗", () => {
  const E = makeEnv();
  const a = E.help("A");
  E.click(a);
  const before = E.dialogEsc();
  const ev = E.key(a, "Escape");
  assert.strictEqual(ev.defaultPrevented, true);
  assert.strictEqual(ev.propagationStopped, true);
  assert.strictEqual(E.dialogEsc(), before, "设置弹窗的 Esc 处理不应被调用");
  assert.strictEqual(a.getAttribute("aria-expanded"), "false");
  assert.strictEqual(E.tip().hidden, true);
  const ev2 = E.key(a, "Escape");
  assert.notStrictEqual(ev2.propagationStopped, true);
  assert.strictEqual(E.dialogEsc(), before + 1, "没有固定说明时 Esc 交给弹窗");
});

check("仅悬停显示时 Esc 只收起浮层，不拦截设置弹窗", () => {
  const E = makeEnv();
  const a = E.help("A");
  E.over(a);
  E.flushTimers();
  assert.strictEqual(E.tip().hidden, false);
  const before = E.dialogEsc();
  const ev = E.key(a, "Escape");
  assert.notStrictEqual(ev.propagationStopped, true);
  assert.strictEqual(E.tip().hidden, true);
  assert.strictEqual(E.dialogEsc(), before + 1);
});

check("输入法组合中的 Esc 不收起固定说明、不拦截", () => {
  const E = makeEnv();
  const a = E.help("A");
  E.click(a);
  const before = E.dialogEsc();
  const ev = E.key(a, "Escape", { isComposing: true, keyCode: 229 });
  assert.notStrictEqual(ev.propagationStopped, true);
  assert.strictEqual(a.getAttribute("aria-expanded"), "true");
  assert.strictEqual(E.tip().hidden, false);
  assert.strictEqual(E.dialogEsc(), before);
});

check("Enter/Space 在问号上切换固定；其它元素上的 Enter 不拦截", () => {
  const E = makeEnv();
  const a = E.help("A");
  const o = E.other();
  const ev = E.key(a, "Enter");
  assert.strictEqual(ev.defaultPrevented, true);
  assert.strictEqual(ev.propagationStopped, true);
  assert.strictEqual(a.getAttribute("aria-expanded"), "true");
  assert.strictEqual(E.tip().textContent, "A");
  const ev2 = E.key(a, " ");
  assert.strictEqual(ev2.propagationStopped, true);
  assert.strictEqual(a.getAttribute("aria-expanded"), "false");
  assert.strictEqual(E.tip().hidden, true);
  const ev3 = E.key(o, "Enter");
  assert.notStrictEqual(ev3.propagationStopped, true);
  assert.notStrictEqual(ev3.defaultPrevented, true);
});

check("弹窗关闭调用 hideTooltip(true) 会连固定说明一起收起", () => {
  const E = makeEnv();
  const a = E.help("A");
  E.click(a);
  E.sandbox.window.hideTooltip(true);
  assert.strictEqual(a.getAttribute("aria-expanded"), "false");
  assert.strictEqual(a.getAttribute("title"), "A");
  assert.strictEqual(E.tip().hidden, true);
});

check("滚动/blur 不关闭固定说明；仅悬停时滚动收起", () => {
  const E = makeEnv();
  const a = E.help("A");
  E.click(a);
  const t = E.tip();
  E.fireWindow("scroll");
  assert.strictEqual(t.hidden, false, "滚动不应关闭固定说明");
  E.fireWindow("blur");
  assert.strictEqual(t.hidden, false, "blur 不关闭固定说明");
  E.click(a);
  const b = E.help("B");
  E.over(b);
  E.flushTimers();
  const t2 = E.tip();
  assert.strictEqual(t2.hidden, false);
  E.fireWindow("scroll");
  assert.strictEqual(t2.hidden, true, "仅悬停的浮层滚动时收起");
  assert.strictEqual(b.getAttribute("title"), "B");
});

if (failures.length) {
  failures.forEach((f) => console.error("FAIL " + f));
  console.error("\n问号固定失败 " + failures.length + " 项，通过 " + passed + " 项");
  process.exitCode = 1;
} else {
  console.log("chat_help_pin: " + passed + " 项全部通过");
}
