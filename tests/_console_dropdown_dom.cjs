// 控制台自绘下拉测试的共享 VM/DOM 夹具（tests/js/console_dropdown*.test.cjs 用）。
//
// dropdown.js 是 classic script（无 import/export），这里用 vm 造一个最小 DOM 把它整个
// 跑起来；测试文件只负责场景断言与结果输出。
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SRC = fs.readFileSync(
  path.join(__dirname, "..", "panel", "assets", "ui", "dropdown.js"), "utf8");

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

function finish(label) {
  if (fails.length) {
    console.error(label + "失败：\n  " + fails.join("\n  "));
    process.exit(1);
  }
  console.log(label + "：全部通过");
}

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

function createChecker() {
  return { check, finish };
}

module.exports = { createDom, createChecker, boot, addSelect, click, evInput };
