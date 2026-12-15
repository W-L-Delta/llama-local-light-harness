// console_dropdown.test.cjs —— 控制台自绘下拉（panel/assets/ui/dropdown.js）运行时测试。
//
// 背景（审计 2026-12-06 控制台 P2-1/2/3）：
//   1. 自绘菜单没有键盘支持：方向键/回车无效，Tab 走后菜单悬空；
//   2. 每个 select 都往 document 挂 click/keydown 监听 + MutationObserver，
//      menu 挂 body 且无 teardown —— 反复扫描/开关弹窗会持续累积 DOM 和监听；
//   3. document capture 的 scroll 一律关菜单，日志每 3s 自动滚动就把菜单关掉。
//
// dropdown.js 是 classic script（无 import/export），所以这里用 vm 造一个最小 DOM
// 把它整个跑起来：键盘导航、Escape/Tab、鼠标选择、滚动/缩放重定位、teardown 与
// 监听数量都用真实的事件派发来验证，而不是只做正则静态检查。
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SRC = fs.readFileSync(
  path.join(__dirname, "..", "..", "panel", "assets", "ui", "dropdown.js"), "utf8");

// ---------------------------------------------------------------- 最小 DOM

function createDom() {
  const observers = [];
  let activeElement = null;

  class Elem {
    constructor(tag) {
      this.nodeType = 1;
      this.tagName = String(tag || "div").toUpperCase();
      this.children = [];
      this.parentNode = null;
      this.attributes = Object.create(null);
      this.dataset = Object.create(null);
      this.style = {};
      this._classes = new Set();
      this._text = "";
      this._listeners = [];
      this._value = "";
      this.options = [];
      this.selectedIndex = 0;
      this.tabIndex = 0;
      this.disabled = false;
      this.offsetWidth = 120;
      this.offsetHeight = 90;
      this.scrollTop = 0;
      this.scrollHeight = 240;
      this.clientHeight = 120;
      this._rect = { left: 20, top: 40, width: 140, height: 26 };
    }

    get id() { return this.attributes.id || ""; }
    set id(v) { this.attributes.id = String(v); }
    get isConnected() {
      let n = this;
      while (n) {
        if (n === doc) return true;
        n = n.parentNode;
      }
      return false;
    }
    get classList() {
      const self = this;
      return {
        add(...cs) { cs.forEach((c) => self._classes.add(c)); },
        remove(...cs) { cs.forEach((c) => self._classes.delete(c)); },
        contains(c) { return self._classes.has(c); },
        toggle(c, on) {
          const has = self._classes.has(c);
          const next = (on === undefined) ? !has : !!on;
          if (next) self._classes.add(c); else self._classes.delete(c);
          return next;
        },
      };
    }
    get className() { return Array.from(this._classes).join(" "); }
    set className(v) { this._classes = new Set(String(v || "").split(/\s+/).filter(Boolean)); }
    get textContent() { return this._text; }
    set textContent(v) {
      this._clearChildren();
      this._text = String(v === null || v === undefined ? "" : v);
    }
    get innerHTML() { return ""; }
    set innerHTML(v) {
      this._clearChildren();
      const html = String(v || "");
      const re = /<(\w+)([^>]*)>([^<]*)<\/\1>/g;
      let m;
      while ((m = re.exec(html))) {
        const child = new Elem(m[1]);
        const cm = /class="([^"]*)"/.exec(m[2]);
        if (cm) child.className = cm[1];
        if (m[3]) child._text = m[3];
        this.appendChild(child);
      }
    }
    get value() { return this._value; }
    set value(v) { this._value = String(v); }

    _clearChildren() {
      const old = this.children;
      this.children = [];
      old.forEach((c) => {
        c.parentNode = null;
        queue({ type: "childList", target: this, addedNodes: [], removedNodes: [c] });
      });
    }
    appendChild(child) {
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      this.children.push(child);
      queue({ type: "childList", target: this, addedNodes: [child], removedNodes: [] });
      return child;
    }
    insertBefore(child, ref) {
      if (child.parentNode) child.parentNode.removeChild(child);
      child.parentNode = this;
      const i = ref ? this.children.indexOf(ref) : -1;
      if (i < 0) this.children.push(child); else this.children.splice(i, 0, child);
      queue({ type: "childList", target: this, addedNodes: [child], removedNodes: [] });
      return child;
    }
    removeChild(child) {
      const i = this.children.indexOf(child);
      if (i >= 0) this.children.splice(i, 1);
      child.parentNode = null;
      queue({ type: "childList", target: this, addedNodes: [], removedNodes: [child] });
      return child;
    }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
    contains(node) {
      let n = node;
      while (n) {
        if (n === this) return true;
        n = n.parentNode;
      }
      return false;
    }
    getBoundingClientRect() {
      const r = this._rect;
      return { left: r.left, top: r.top, width: r.width, height: r.height,
        right: r.left + r.width, bottom: r.top + r.height };
    }
    setAttribute(name, val) {
      this.attributes[name] = String(val);
      queue({ type: "attributes", target: this, attributeName: name });
    }
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
    }
    removeAttribute(name) {
      delete this.attributes[name];
      queue({ type: "attributes", target: this, attributeName: name });
    }
    addEventListener(type, fn, opts) {
      this._listeners.push({ type, fn, capture: !!(opts === true || (opts && opts.capture)) });
    }
    removeEventListener() { /* 测试用不到 */ }
    focus() { if (this.isConnected) activeElement = this; }
    scrollIntoView() { /* no-op */ }
    dispatchEvent(ev) { return dispatch(this, ev); }
    querySelector(sel) { return queryAll(this, sel)[0] || null; }
    querySelectorAll(sel) { return queryAll(this, sel); }
    closest(sel) {
      let n = this;
      while (n) {
        if (matches(n, sel)) return n;
        n = n.parentNode;
      }
      return null;
    }
  }

  function isDescendant(ancestor, node) {
    let n = node;
    while (n) {
      if (n === ancestor) return true;
      n = n.parentNode;
    }
    return false;
  }

  function matches(el, sel) {
    if (!el || el.nodeType !== 1) return false;
    let base = String(sel).trim();
    const attrs = [];
    base = base.replace(/\[([\w-]+)(?:="([^"]*)")?\]/g, (m, name, val) => {
      attrs.push({ name, val });
      return "";
    });
    for (const a of attrs) {
      const actual = el.getAttribute(a.name);
      if (a.val === undefined) {
        if (actual === null) return false;
      } else if (String(actual) !== a.val) return false;
    }
    const m = /^([A-Za-z0-9]*)((?:[.#][\w-]+)*)$/.exec(base);
    if (!m) return false;
    if (m[1] && el.tagName !== m[1].toUpperCase()) return false;
    for (const cls of m[2].match(/\.[\w-]+/g) || []) {
      if (!el._classes.has(cls.slice(1))) return false;
    }
    for (const id of m[2].match(/#[\w-]+/g) || []) {
      if (el.id !== id.slice(1)) return false;
    }
    return true;
  }

  function queryAll(root, sel) {
    const out = [];
    const walk = (node) => {
      for (const child of node.children) {
        if (matches(child, sel)) out.push(child);
        walk(child);
      }
    };
    if (root && root.children) walk(root);
    return out;
  }

  // ---- MutationObserver：记录 mutation，flush() 时按注册条件派发（模拟微任务）----
  function queue(rec) {
    observers.forEach((obs) => {
      if (!obs._regs.length) return;
      const hit = obs._regs.some(({ node, opts }) => {
        if (!(rec.target === node || (opts.subtree && isDescendant(node, rec.target)))) return false;
        if (rec.type === "childList") return !!opts.childList;
        if (rec.type === "attributes") {
          return !!opts.attributes
            && (!opts.attributeFilter || opts.attributeFilter.indexOf(rec.attributeName) >= 0);
        }
        return false;
      });
      if (hit) obs._queue.push(rec);
    });
  }

  class MutationObserver {
    constructor(cb) {
      this._cb = cb;
      this._regs = [];
      this._queue = [];
      observers.push(this);
    }
    observe(node, opts) { this._regs.push({ node, opts: opts || {} }); }
    disconnect() { this._regs = []; this._queue = []; }
  }

  function flush() {
    for (let round = 0; round < 60; round++) {
      const active = observers.filter((o) => o._queue.length);
      if (!active.length) return;
      active.forEach((o) => {
        const records = o._queue;
        o._queue = [];
        o._cb(records, o);
      });
    }
    throw new Error("MutationObserver 回调没有收敛（可能互相触发死循环）");
  }

  // ---- 事件派发：capture → target → bubble（bubbles=false 只在 capture/target 阶段）----
  function fire(node, ev, capturePhase) {
    for (const l of node._listeners.slice()) {
      if (ev._stop) return;
      if (l.type !== ev.type) continue;
      if (capturePhase !== l.capture) continue;
      ev.currentTarget = node;
      l.fn.call(node, ev);
    }
  }

  function dispatch(target, ev) {
    ev.target = target;
    ev.currentTarget = target;
    ev.defaultPrevented = !!ev.defaultPrevented;
    if (typeof ev.preventDefault !== "function") ev.preventDefault = () => { ev.defaultPrevented = true; };
    if (typeof ev.stopPropagation !== "function") ev.stopPropagation = () => { ev._stop = true; };
    const chain = [];
    let n = target;
    while (n) { chain.push(n); n = n.parentNode; }
    for (let i = chain.length - 1; i > 0; i--) fire(chain[i], ev, true);
    if (!ev._stop) fire(chain[0], ev, true);   // target 上的 capture 监听也触发（简化）
    if (!ev._stop) fire(chain[0], ev, false);
    if (!ev._stop && ev.bubbles) {
      for (let i = 1; i < chain.length; i++) fire(chain[i], ev, false);
    }
    return !ev.defaultPrevented;
  }

  // ---- document / window ----
  const doc = {
    nodeType: 9,
    readyState: "complete",
    body: null,
    documentElement: null,
    get activeElement() { return activeElement; },
    _listeners: [],
    createElement(tag) { return new Elem(tag); },
    addEventListener(type, fn, opts) {
      this._listeners.push({ type, fn, capture: !!(opts === true || (opts && opts.capture)) });
    },
    removeEventListener() {},
    dispatchEvent(ev) { return dispatch(this, ev); },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) { return queryAll(this.body, sel); },
    listenerCount(type) { return this._listeners.filter((l) => l.type === type).length; },
  };
  doc.parentNode = null;
  doc.documentElement = new Elem("html");
  doc.body = new Elem("body");
  doc.documentElement.appendChild(doc.body);
  doc.body.parentNode = doc;
  doc.documentElement.parentNode = doc;

  const win = {
    innerHeight: 800,
    innerWidth: 1200,
    _listeners: [],
    addEventListener(type, fn) { this._listeners.push({ type, fn }); },
    removeEventListener() {},
  };
  function fireWindow(type) {
    const ev = { type, target: win };
    win._listeners.filter((l) => l.type === type).forEach((l) => l.fn(ev));
  }

  class Event {
    constructor(type, opts) {
      this.type = type;
      this.bubbles = !!(opts && opts.bubbles);
      this.defaultPrevented = false;
      this._stop = false;
    }
    preventDefault() { this.defaultPrevented = true; }
    stopPropagation() { this._stop = true; }
    stopImmediatePropagation() { this._stop = true; }
  }

  function key(k) {
    return { type: "keydown", key: k, bubbles: true, defaultPrevented: false, _stop: false,
      preventDefault() { this.defaultPrevented = true; },
      stopPropagation() { this._stop = true; } };
  }

  function makeSelect(values, selected, disabledIndexes) {
    const sel = new Elem("select");
    sel.options = values.map((v, i) => ({ textContent: v, disabled: (disabledIndexes || []).indexOf(i) >= 0 }));
    sel.selectedIndex = selected || 0;
    return sel;
  }

  return {
    doc, win, Event, MutationObserver, Elem, key, makeSelect, flush, fireWindow,
    get activeElement() { return activeElement; },
    observerCount() { return observers.filter((o) => o._regs.length).length; },
    totalObserverCount() { return observers.length; },
  };
}

// ---------------------------------------------------------------- 断言

const fails = [];
function check(cond, msg) {
  if (!cond) fails.push(msg);
}

// ---------------------------------------------------------------- 场景

function boot() {
  const dom = createDom();
  const sandbox = {
    window: dom.win,
    document: dom.doc,
    MutationObserver: dom.MutationObserver,
    Event: dom.Event,
    HTMLSelectElement: class HTMLSelectElement {},
    console,
    setTimeout,
    clearTimeout,
  };
  Object.defineProperty(sandbox.HTMLSelectElement.prototype, "value", {
    configurable: true,
    get() { return this._value; },
    set(v) { this._value = v; },
  });
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox, { filename: "dropdown.js" });
  return { dom, sandbox, TLSelect: dom.win.TLSelect };
}

function addSelect(dom, values, selected, disabled) {
  const sel = dom.makeSelect(values, selected, disabled);
  dom.doc.body.appendChild(sel);
  return sel;
}

function click(dom, el) {
  return el.dispatchEvent(new dom.Event("click", { bubbles: true }));
}

function evInput(dom, sel) {
  const seen = [];
  sel.addEventListener("input", () => seen.push("input"));
  sel.addEventListener("change", () => seen.push("change"));
  return seen;
}

// ---- 1) 基础接管 + ARIA 属性 ----
{
  const { dom, sandbox, TLSelect } = boot();
  const sel = addSelect(dom, ["甲", "乙", "丙"], 1);
  dom.flush();
  const st = sel._tlsel;
  check(!!st, "select 没有被 TLSelect 接管");
  if (st) {
    check(dom.doc.body.children.includes(st.wrap), "包装 span 应该插到 select 原位置");
    check(st.wrap.children.includes(sel), "原生 select 应该保留在包装 span 里");
    check(dom.doc.body.children.includes(st.menu), "menu 应挂在 body 上");
    check(st.btn.getAttribute("aria-haspopup") === "listbox", "按钮缺 aria-haspopup=listbox");
    check(st.btn.getAttribute("aria-expanded") === "false", "初始 aria-expanded 应为 false");
    check(st.btn.getAttribute("aria-controls") === st.menu.id, "aria-controls 应指向菜单 id");
    check(st.menu.getAttribute("role") === "listbox", "菜单缺 role=listbox");
    check(st.menu.children.length === 3, "菜单项数量应等于 options 数量");
    check(st.menu.children.every((it) => it.getAttribute("role") === "option"), "菜单项缺 role=option");
    check(st.menu.children[1].getAttribute("aria-selected") === "true", "选中项的 aria-selected 应为 true");
    check(st.btn.querySelector(".tlsel-label").textContent === "乙", "按钮文案应初始化成选中项");
    check(sel.tabIndex === -1, "原生 select 应从 Tab 顺序里移除");
  }
}

// ---- 2) 键盘：Enter/Space/ArrowDown 打开，高亮移动，Enter 选择，Esc/Tab 关闭 ----
{
  const { dom, sandbox, TLSelect } = boot();
  const sel = addSelect(dom, ["甲", "乙", "丙"], 0, [1]);   // 中间项 disabled
  dom.flush();
  const st = sel._tlsel;

  const down = dom.key("ArrowDown");
  st.btn.dispatchEvent(down);
  check(down.defaultPrevented, "按钮上按 ArrowDown 应 preventDefault（避免滚动页面）");
  check(st.menu.classList.contains("show"), "按钮上按 ArrowDown 应打开菜单");
  check(st.btn.getAttribute("aria-expanded") === "true", "打开后 aria-expanded 应为 true");
  check(dom.activeElement === st.menu.children[0], "打开后焦点应在选中项上");
  check(st.menu.getAttribute("aria-activedescendant") === st.menu.children[0].id,
    "aria-activedescendant 应指向激活项");
  check(st.menu.children[0].tabIndex === 0 && st.menu.children[2].tabIndex === -1,
    "roving tabindex：只有激活项 tabIndex=0");

  // 跳过 disabled 的乙
  const ev1 = dom.key("ArrowDown");
  dom.activeElement.dispatchEvent(ev1);
  check(st.menu.children[2].classList.contains("active"), "ArrowDown 应跳过 disabled 项");
  check(dom.activeElement === st.menu.children[2], "移动高亮后焦点跟着走");
  check(st.menu.getAttribute("aria-activedescendant") === st.menu.children[2].id,
    "aria-activedescendant 应跟着高亮更新");
  check(st.menu.children[2].tabIndex === 0 && st.menu.children[0].tabIndex === -1,
    "roving tabindex 应跟着高亮移动");

  const home = dom.key("Home");
  dom.activeElement.dispatchEvent(home);
  check(st.menu.children[0].classList.contains("active"), "Home 应回到第一项");
  const end = dom.key("End");
  dom.activeElement.dispatchEvent(end);
  check(st.menu.children[2].classList.contains("active"), "End 应到最后一项");

  // 回车选择
  const seen = evInput(dom, sel);
  const enter = dom.key("Enter");
  dom.activeElement.dispatchEvent(enter);
  check(enter.defaultPrevented, "选项上按 Enter 应 preventDefault");
  check(sel.selectedIndex === 2, "Enter 应选中当前高亮项");
  check(seen.join(",") === "input,change", "选项选择应依次派发 input、change，实际：" + seen.join(","));
  check(!st.menu.classList.contains("show"), "选择后菜单应关闭");
  check(st.btn.getAttribute("aria-expanded") === "false", "选择后 aria-expanded 应回到 false");
  check(dom.activeElement === st.btn, "选择后焦点应回到按钮");

  // Space 打开、Escape 关闭
  const space = dom.key(" ");
  st.btn.dispatchEvent(space);
  check(st.menu.classList.contains("show"), "按钮上按 Space 应打开菜单");
  const esc = dom.key("Escape");
  dom.activeElement.dispatchEvent(esc);
  check(!st.menu.classList.contains("show"), "Escape 应关闭菜单");
  check(dom.activeElement === st.btn, "Escape 后焦点应回到按钮");
  check(st.menu.getAttribute("aria-activedescendant") === null, "关闭后应清掉 aria-activedescendant");

  // ArrowUp 打开时从末项开始
  const up = dom.key("ArrowUp");
  st.btn.dispatchEvent(up);
  check(st.menu.classList.contains("show"), "ArrowUp 也应能打开菜单");
  check(st.menu.children[2].classList.contains("active"), "ArrowUp 打开时应高亮最后一项");
  const esc2 = dom.key("Escape");
  dom.activeElement.dispatchEvent(esc2);

  // Tab 关闭菜单，焦点回按钮，且不吞掉 Tab 的默认行为
  st.btn.dispatchEvent(dom.key("ArrowDown"));
  check(st.menu.classList.contains("show"), "重新打开菜单");
  const tab = dom.key("Tab");
  dom.activeElement.dispatchEvent(tab);
  check(!st.menu.classList.contains("show"), "Tab 应关闭菜单");
  check(dom.activeElement === st.btn, "Tab 后焦点应回到按钮（默认 Tab 从按钮继续）");
  check(!tab.defaultPrevented, "Tab 不能 preventDefault，否则用户要按两次");
}

// ---- 3) 鼠标：按钮开关、选项点击、点外面关闭 ----
{
  const { dom, sandbox, TLSelect } = boot();
  const sel = addSelect(dom, ["甲", "乙"], 0);
  dom.flush();
  const st = sel._tlsel;
  click(dom, st.btn);
  check(st.menu.classList.contains("show"), "鼠标点按钮应打开菜单");
  click(dom, st.btn);
  check(!st.menu.classList.contains("show"), "再点按钮应关闭菜单");
  click(dom, st.btn);
  const seen = evInput(dom, sel);
  click(dom, st.menu.children[1]);
  check(sel.selectedIndex === 1, "鼠标点选项应选中");
  check(seen.join(",") === "input,change", "鼠标选择也要派发 input + change");
  check(!st.menu.classList.contains("show"), "鼠标选择后菜单应关闭");
  click(dom, st.btn);
  dom.doc.body.dispatchEvent(new dom.Event("click", { bubbles: true }));
  check(!st.menu.classList.contains("show"), "点菜单外面应关闭菜单");
}

// ---- 4) document 级监听只注册一份；反复插删弹窗不累积 DOM / 监听 / observer ----
{
  const { dom, sandbox, TLSelect } = boot();
  const baseClick = dom.doc.listenerCount("click");
  const baseKey = dom.doc.listenerCount("keydown");
  const baseScroll = dom.doc.listenerCount("scroll");
  const baseResize = dom.win._listeners.filter((l) => l.type === "resize").length;
  check(baseClick === 1 && baseKey === 1 && baseScroll === 1,
    "document 级 click/keydown/scroll 应各只有一份共享监听，实际 click=" + baseClick
    + " keydown=" + baseKey + " scroll=" + baseScroll);
  check(baseResize === 1, "window resize 应只有一份共享监听");
  const baseMenu = dom.doc.querySelectorAll(".tlsel-menu").length;

  const wrapper = new dom.Elem("div");
  dom.doc.body.appendChild(wrapper);
  for (let round = 0; round < 12; round++) {
    const dialog = new dom.Elem("div");
    dialog.className = "mcard-mask";
    for (let i = 0; i < 3; i++) dialog.appendChild(dom.makeSelect(["a", "b"], 0));
    wrapper.appendChild(dialog);
    dom.flush();
    check(dom.doc.querySelectorAll(".tlsel").length === 3,
      "第 " + round + " 轮：当前弹窗里的 3 个 select 应被接管，实际 "
      + dom.doc.querySelectorAll(".tlsel").length);
    dialog.remove();
    dom.flush();
    check(dom.doc.querySelectorAll(".tlsel").length === 0,
      "第 " + round + " 轮：弹窗移除后包装 span 应全部消失");
    check(dom.doc.querySelectorAll(".tlsel-menu").length === baseMenu,
      "第 " + round + " 轮：挂在 body 上的菜单没有 teardown，DOM 持续增长");
  }
  check(dom.observerCount() === 1, "teardown 后应只剩 document 级 observer，实际 " + dom.observerCount());
  check(dom.doc.listenerCount("click") === baseClick
    && dom.doc.listenerCount("keydown") === baseKey
    && dom.doc.listenerCount("scroll") === baseScroll,
    "反复开关弹窗不应增加 document 级监听");
  check(dom.win._listeners.filter((l) => l.type === "resize").length === baseResize,
    "反复开关弹窗不应增加 window resize 监听");

  // 反复扫描/开关后仍能正常工作（不是把别的东西一起清掉了）
  const sel = dom.makeSelect(["x", "y"], 0);
  dom.doc.body.appendChild(sel);
  dom.flush();
  click(dom, sel._tlsel.btn);
  check(sel._tlsel.menu.classList.contains("show"), "反复开关弹窗后下拉仍应可用");
  sel._tlsel.btn.dispatchEvent(dom.key("Escape"));
  sel._tlsel.btn.dispatchEvent(dom.key("Escape"));
}

// ---- 5) 语言切换：refreshAll 重建按钮文案和已打开菜单 ----
{
  const { dom, sandbox, TLSelect } = boot();
  const sel = addSelect(dom, ["Off", "Auto"], 0);
  dom.flush();
  const st = sel._tlsel;
  st.btn.dispatchEvent(dom.key("ArrowDown"));
  check(st.menu.children[0].textContent === "Off", "菜单初始文案");
  sel.options[0].textContent = "关闭";
  sel.options[1].textContent = "自动";
  TLSelect.refreshAll();
  check(st.btn.querySelector(".tlsel-label").textContent === "关闭", "语言切换后按钮文案应重建");
  check(st.menu.children[0].textContent === "关闭" && st.menu.children[1].textContent === "自动",
    "已打开的菜单也要按新词条重建");
  check(st.menu.classList.contains("show"), "refreshAll 不应把打开着的菜单关掉");
  dom.flush();
}

// ---- 6) 滚动：内部容器滚动不关菜单，按钮真移动才重定位，滚出视口才关闭 ----
{
  const { dom, sandbox, TLSelect } = boot();
  // 页面里放一个像 #logPre 那样的滚动容器
  const logBox = new dom.Elem("pre");
  logBox.id = "logPre";
  dom.doc.body.appendChild(logBox);
  const sel = addSelect(dom, ["甲", "乙"], 0);
  dom.flush();
  const st = sel._tlsel;
  const topBefore = () => st.menu.style.top;
  st.btn.dispatchEvent(dom.key("ArrowDown"));
  check(st.menu.classList.contains("show"), "菜单应打开");
  const pos0 = topBefore();

  // 日志自动滚动：scroll 事件发在 #logPre 上，按钮没动 → 菜单必须留着
  for (let i = 0; i < 3; i++) {
    logBox.scrollTop = 100 * (i + 1);
    logBox.dispatchEvent(new dom.Event("scroll"));
  }
  check(st.menu.classList.contains("show"), "#logPre 自身滚动不应关闭下拉菜单");
  check(topBefore() === pos0, "#logPre 自身滚动不应移动菜单");

  // 页面滚动：按钮位置变了 → 菜单跟着重定位
  st.btn._rect = { left: 20, top: 140, width: 140, height: 26 };
  dom.doc.dispatchEvent(new dom.Event("scroll"));
  check(st.menu.classList.contains("show"), "页面滚动（按钮移动）后菜单应保持打开并重定位");
  const pos1 = topBefore();
  check(pos1 !== pos0, "按钮位置变化后菜单 top 应更新，实际仍是 " + pos1);

  // 窗口缩放：重新量位置，菜单仍开
  st.btn._rect = { left: 400, top: 200, width: 160, height: 26 };
  dom.fireWindow("resize");
  check(st.menu.classList.contains("show"), "resize 后菜单应保持打开并重定位");
  check(topBefore() !== pos1, "resize 后菜单位置应更新");

  // 按钮滚出视口：菜单不能悬空
  st.btn._rect = { left: 20, top: -500, width: 140, height: 26 };
  dom.doc.dispatchEvent(new dom.Event("scroll"));
  check(!st.menu.classList.contains("show"), "按钮滚出视口后菜单应关闭");
}

// ---- 7) 弹窗整体移除时，挂在 body 的菜单也要被清理 ----
{
  const { dom, sandbox, TLSelect } = boot();
  const dialog = new dom.Elem("div");
  dialog.className = "rec-mask";
  const sel = dom.makeSelect(["甲", "乙"], 0);
  dialog.appendChild(sel);
  dom.doc.body.appendChild(dialog);
  dom.flush();
  check(TLSelect.count() === 1, "弹窗里的 select 应被接管");
  check(dom.doc.querySelectorAll(".tlsel-menu").length === 1, "菜单应挂到 body");
  dialog.remove();
  dom.flush();
  check(TLSelect.count() === 0, "弹窗移除后应 teardown");
  check(dom.doc.querySelectorAll(".tlsel-menu").length === 0, "弹窗移除后挂 body 的菜单应删除");
  check(dom.observerCount() === 1, "弹窗移除后每个 select 的选项 observer 应 disconnect");
}

// ---- 8) 用 innerHTML 换掉弹窗内容（推荐弹窗的用法）也要 teardown 旧 select ----
{
  const { dom, sandbox, TLSelect } = boot();
  const host = new dom.Elem("div");
  host.id = "recBody";
  dom.doc.body.appendChild(host);
  dom.flush();
  const inner = new dom.Elem("div");
  for (let i = 0; i < 2; i++) inner.appendChild(dom.makeSelect(["甲", "乙"], 0));
  host.appendChild(inner);
  dom.flush();
  check(TLSelect.count() === 2, "innerHTML 首次内容里的 select 应被接管");
  check(dom.doc.querySelectorAll(".tlsel-menu").length === 2, "应有两个 body 菜单");

  host.innerHTML = "";     // 推荐弹窗换页 / 返回修改：整块内容被替换
  dom.flush();
  check(TLSelect.count() === 0, "innerHTML 换掉内容后旧 select 应 teardown");
  check(dom.doc.querySelectorAll(".tlsel-menu").length === 0, "innerHTML 换掉内容后旧菜单应删除");
  check(dom.observerCount() === 1, "innerHTML 换掉内容后旧选项 observer 应 disconnect");

  // 换进来的新内容还能正常接管
  const inner2 = new dom.Elem("div");
  const sel2 = dom.makeSelect(["丙", "丁"], 0);
  inner2.appendChild(sel2);
  host.appendChild(inner2);
  dom.flush();
  check(TLSelect.count() === 1, "新内容里的 select 应被接管");
  click(dom, sel2._tlsel.btn);
  check(sel2._tlsel.menu.classList.contains("show"), "新接管的下拉应能正常打开");
}

// ---------------------------------------------------------------- 结果

if (fails.length) {
  console.error("控制台自绘下拉测试失败：\n  " + fails.join("\n  "));
  process.exit(1);
}
console.log("控制台自绘下拉测试：全部通过");
