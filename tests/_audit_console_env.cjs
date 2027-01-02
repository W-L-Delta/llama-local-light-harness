// _audit_console_env.cjs —— 控制台前端审计行为测试的共享工具（node + vm + 最小 DOM stub）
//
// 由 tests/js/audit_console_2026_12_23.test.cjs（表单/推荐/信任轮询）与
// tests/js/audit_console_render_2026_12_23.test.cjs（模型卡/新建卡/Engram/i18n）共用。
// CI 只直接执行 tests/js/*.cjs，本文件放 tests/ 下由测试 require，不是测试入口。
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

// 本文件在 tests/ 下（不是 tests/js/），仓库根是上一级
const ROOT = path.join(__dirname, "..");
const UI_DIR = path.join(ROOT, "panel", "assets", "ui");
const readUi = (name) => fs.readFileSync(path.join(UI_DIR, name), "utf8");
const read = (rel) => fs.readFileSync(path.join(ROOT, rel), "utf8");

// ---------------------------------------------------------------- 结果收集
const failures = [];
let passed = 0;
async function test(name, fn) {
  try {
    await fn();
    passed += 1;
  } catch (e) {
    failures.push(name + ": " + ((e && e.stack) || e));
    process.exitCode = 1;
  }
}
function ok(cond, msg) {
  if (!cond) throw new Error(msg);
}
const tick = () => new Promise((resolve) => setImmediate(resolve));
async function flush(n) {
  for (let i = 0; i < (n || 4); i += 1) await tick();
}

// ---------------------------------------------------------------- 最小 DOM
function camelKey(k) {
  return k.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
}
function matchPart(el, part) {
  part = part.trim();
  if (!part) return false;
  if (part[0] === ".") return String(el.className || "").split(/\s+/).includes(part.slice(1));
  if (part[0] === "#") return el.id === part.slice(1);
  let m = part.match(/^\[([\w-]+)(?:="([^"]*)")?\]$/);
  if (m) {
    if (!el.hasAttribute(m[1])) return false;
    return m[2] === undefined || el.getAttribute(m[1]) === m[2];
  }
  m = part.match(/^([a-zA-Z]+)\[([\w-]+)(?:="([^"]*)")?\]$/);
  if (m) {
    if (el.tagName !== m[1].toUpperCase() || !el.hasAttribute(m[2])) return false;
    return m[3] === undefined || el.getAttribute(m[2]) === m[3];
  }
  return el.tagName === part.toUpperCase();
}
function matches(el, selector) {
  return String(selector).split(",").some((p) => matchPart(el, p));
}

function makeEnv() {
  const elements = new Map();
  const docQueries = {};
  const doc = {
    activeElement: null,
    _listeners: {},
    documentElement: { lang: "" },
    body: { appendChild() {}, innerHTML: "" },
    addEventListener(type, fn) {
      (this._listeners[type] = this._listeners[type] || []).push(fn);
    },
    querySelector(sel) {
      return queryAll(sel)[0] || null;
    },
    querySelectorAll(sel) {
      return queryAll(sel);
    },
    createElement(tag) {
      const el = makeElement(tag);
      el._mask = true;
      el.querySelector = (sel) => (String(sel).indexOf("#") === 0 ? get(sel.slice(1)) : null);
      return el;
    },
  };

  function descendants(root) {
    const out = [];
    for (const c of root.children || []) {
      out.push(c);
      out.push(...descendants(c));
    }
    return out;
  }

  function queryAll(sel) {
    sel = String(sel || "").trim();
    if (docQueries[sel]) return docQueries[sel];
    let m = sel.match(/^#([\w-]+)\s+(.+)$/);
    if (m) {
      const host = get(m[1]);
      return host.querySelectorAll ? host.querySelectorAll(m[2]) : [];
    }
    return [];
  }

  function makeElement(tag, opts) {
    opts = opts || {};
    const el = {
      tagName: String(tag || "div").toUpperCase(),
      id: opts.id || "",
      className: opts.className || "",
      _attrs: Object.assign({}, opts.attrs || {}),
      _listeners: {},
      children: [],
      parentElement: null,
      parentNode: null,
      dataset: {},
      style: { setProperty() {}, color: "", display: "", cssText: "" },
      value: opts.value != null ? String(opts.value) : "",
      checked: !!opts.checked,
      disabled: !!opts.disabled,
      textContent: opts.textContent || "",
      title: opts.title || "",
      src: "",
      max: "",
      type: opts.type || "text",
      selectionStart: 0,
      onclick: null,
      _innerHTML: "",
      _builds: 0,
      addEventListener(type, fn) {
        (this._listeners[type] = this._listeners[type] || []).push(fn);
      },
      remove() {},
      focus() {},
      setSelectionRange() {},
      appendChild(child) {
        child.parentElement = this;
        child.parentNode = this;
        this.children.push(child);
        return child;
      },
      click() {
        return fire(this, "click");
      },
      getAttribute(name) {
        if (name.indexOf("data-") === 0) {
          const key = camelKey(name.slice(5));
          if (Object.prototype.hasOwnProperty.call(this.dataset, key)) return String(this.dataset[key]);
        }
        return Object.prototype.hasOwnProperty.call(this._attrs, name) ? this._attrs[name] : null;
      },
      setAttribute(name, value) {
        this._attrs[name] = String(value);
        if (name.indexOf("data-") === 0) this.dataset[camelKey(name.slice(5))] = String(value);
        if (name === "title") this.title = String(value);
        if (name === "aria-label") this.ariaLabel = String(value);
      },
      hasAttribute(name) {
        if (name.indexOf("data-") === 0
          && Object.prototype.hasOwnProperty.call(this.dataset, camelKey(name.slice(5)))) return true;
        return Object.prototype.hasOwnProperty.call(this._attrs, name);
      },
      removeAttribute(name) {
        delete this._attrs[name];
        if (name.indexOf("data-") === 0) delete this.dataset[camelKey(name.slice(5))];
      },
      closest(sel) {
        let cur = this;
        while (cur && cur !== doc) {
          if (matches(cur, sel)) return cur;
          cur = cur.parentElement;
        }
        return null;
      },
      matches(sel) {
        return matches(this, sel);
      },
      querySelector(sel) {
        const s = String(sel || "");
        const m = s.match(/^input\[data-(limit|tier-tool)(?:="([^"]*)")?\]$/);
        if (m) return this.querySelectorAll(s)[0] || null;
        if (!this.children.length) return null;
        return descendants(this).find((d) => matches(d, s)) || null;
      },
      querySelectorAll(sel) {
        const s = String(sel || "");
        const m = s.match(/^input\[data-(limit|tier-tool)(?:="([^"]*)")?\]$/);
        if (m) {
          return (this.children || []).filter((c) => {
            if (m[1] === "limit") return c.dataset.limit !== undefined && (m[2] === undefined || c.dataset.limit === m[2]);
            return c.dataset.tierTool !== undefined && (m[2] === undefined || c.dataset.tierTool === m[2]);
          });
        }
        return descendants(this).filter((d) => matches(d, s));
      },
    };
    // dataset ← data-* attrs（createElement 时通过 attrs 传进来）
    for (const key of Object.keys(el._attrs)) {
      if (key.indexOf("data-") === 0) el.dataset[camelKey(key.slice(5))] = String(el._attrs[key]);
    }
    const classes = () => new Set(String(el.className || "").split(/\s+/).filter(Boolean));
    el.classList = {
      contains: (c) => classes().has(c),
      add: (c) => { const s = classes(); s.add(c); el.className = Array.from(s).join(" "); },
      remove: (c) => { const s = classes(); s.delete(c); el.className = Array.from(s).join(" "); },
      toggle: (c, on) => {
        const s = classes();
        const want = on === undefined ? !s.has(c) : !!on;
        if (want) s.add(c); else s.delete(c);
        el.className = Array.from(s).join(" ");
        return want;
      },
    };
    Object.defineProperty(el, "innerHTML", {
      get() { return el._innerHTML; },
      set(html) {
        el._innerHTML = String(html);
        el.children = [];
        el._builds += 1;
        if (el.id === "trustLimits") {
          const re = /<input[^>]*data-limit="([^"]+)"[^>]*>/g;
          let m;
          while ((m = re.exec(el._innerHTML))) {
            const v = m[0].match(/\bvalue="([^"]*)"/);
            const input = makeElement("input", { value: v ? v[1] : "" });
            input.dataset.limit = m[1];
            input.parentElement = el;
            el.children.push(input);
          }
        } else if (el.id === "tierTools") {
          const re = /<input[^>]*data-tier-tool="([^"]+)"[^>]*>/g;
          let m;
          while ((m = re.exec(el._innerHTML))) {
            const input = makeElement("input", { checked: /\bchecked\b/.test(m[0]) });
            input.dataset.tierTool = m[1];
            input.type = "checkbox";
            input.parentElement = el;
            el.children.push(input);
          }
        }
      },
    });
    Object.defineProperty(el, "ariaLabel", {
      get() { return el._attrs["aria-label"] || ""; },
      set(v) { el._attrs["aria-label"] = String(v); },
      configurable: true,
    });
    return el;
  }

  function get(id) {
    if (!elements.has(id)) elements.set(id, makeElement("div", { id }));
    return elements.get(id);
  }
  function $(sel) {
    if (typeof sel !== "string" || sel[0] !== "#") return null;
    return get(sel.slice(1));
  }

  async function fire(target, type, props) {
    const pathNodes = [];
    let cur = target;
    while (cur && cur !== doc) {
      pathNodes.push(cur);
      cur = cur.parentElement;
    }
    pathNodes.push(doc);
    const ev = Object.assign({
      type,
      target,
      currentTarget: null,
      defaultPrevented: false,
      _stopped: false,
      preventDefault() { this.defaultPrevented = true; },
      stopPropagation() { this._stopped = true; },
      stopImmediatePropagation() { this._stopped = true; },
      isComposing: false,
      repeat: false,
      key: "",
    }, props || {});
    for (const node of pathNodes) {
      if (ev._stopped) break;
      ev.currentTarget = node;
      const handlers = ((node._listeners || {})[type] || []).slice();
      for (const fn of handlers) {
        await fn.call(node, ev);
        if (ev._stopped) break;
      }
    }
    return ev;
  }

  function make(tag, opts) {
    return makeElement(tag, opts);
  }
  function mount(parent, child) {
    child.parentElement = parent;
    child.parentNode = parent;
    if (parent && parent.children) parent.children.push(child);
  }

  return { doc, elements, docQueries, $, get, make, mount, fire };
}

// ---------------------------------------------------------------- 控制台 vm 沙箱
function consoleSandbox(env, extra) {
  const sandbox = Object.assign({
    state: { selected: "a", data: null },
    $: env.$,
    document: env.doc,
    window: null,
    T: (s, vars) => String(s).replace(/\{(\w+)\}/g,
      (m, k) => (vars && vars[k] !== undefined) ? String(vars[k]) : m),
    esc: (s) => String(s == null ? "" : s),
    toast: () => {},
    confirm: () => true,
    alert: () => {},
    fetch: async () => ({ ok: true, json: async () => ({}) }),
    setTimeout: () => 0,
    clearTimeout: () => {},
    setInterval: () => 0,
    clearInterval: () => {},
    navigator: { clipboard: { writeText: async () => {} } },
    location: { reload() {} },
    visionReasonText: () => "",
    trustReasonText: (r) => String(r || ""),
    currentAvatarUrl: () => "",
    refreshLook: () => {},
    refreshHarnessSummary: () => {},
    console,
  }, extra || {});
  sandbox.window = sandbox;
  return sandbox;
}
function load(sandbox, names) {
  const ctx = vm.createContext(sandbox);
  for (const name of names) {
    vm.runInContext(readUi(name), ctx, { filename: name });
  }
  return ctx;
}

const SAMPLING_KEYS = ["temp", "top_p", "top_k", "min_p", "presence_penalty", "frequency_penalty",
  "repeat_penalty", "repeat_last_n", "dry_multiplier", "seed", "typical_p", "n_predict",
  "xtc_probability", "xtc_threshold", "mirostat", "mirostat_tau", "mirostat_eta",
  "dry_base", "dry_allowed_length", "dry_penalty_last_n"];
function sampling(overrides) {
  const out = {};
  SAMPLING_KEYS.forEach((k) => { out[k] = ""; });
  return Object.assign(out, overrides || {});
}
function model(role, overrides) {
  return Object.assign({
    role, label: role.toUpperCase(), alias: role + "-alias", section: role,
    ngl: 33, ctx: 4096, parallel: 1, ctk: "q8_0", ctv: "q8_0",
    flash_attn: true, vision_ok: false, vision: false, vision_reason: "",
    mtp: false, mtp_model: "", mtp_ok: false, mtp_size: 0,
    draft_type: "mtp", draft_block_size: 0, draft_threads: "",
    draft_threads_batch: "", draft_n_max: "2", draft_n_min: "",
    sampling: sampling(), system_prompt: "", display_name: "",
    file: "models/" + role + ".gguf", mmproj: "", mmproj_size: 0,
    layers: 32, experts: 0, engram_present: false, engram_embedded: false,
    engram_external: false, engram_path: "", engram_path_cfg: "", engram_mode: "",
    engram_size: 0, engram_quant: "", engram_error: "", engram_override_embedded: false,
    exists: true, empty: false, builtin: false,
  }, overrides || {});
}
function baseState(models, selected) {
  return {
    selected: selected || "a",
    applyNote: "",
    modelsExpanded: null,
    data: {
      active: selected || "a",
      settings: { threads: 8, flash_attn: true, vision: false },
      loaded: null,
      pool: { enabled: false, models: [], instances: {}, ports: {} },
      chat: { summarize: true, sum_threshold: 0.75, sum_keep: 4 },
      web: { enabled: true, render: "auto", site_api: false, search_fallback: false,
        jina: true, use_system_proxy: false, searxng: "", custom_api: "",
        engine: "bing", max_chars: 8000, engines: {} },
      sampling: {},
      models: models,
      trustPresets: {
        t1: { label: "T1 谨慎", limits: { read_file: 3, write_file: 0, run_command: 0 } },
        t2: { label: "T2 基础", limits: { read_file: 8, write_file: 2, run_command: 0 } },
        t3: { label: "T3 熟练", limits: { read_file: 25, write_file: 15, run_command: 8 } },
        t4: { label: "T4 充裕", limits: { read_file: 70, write_file: 40, run_command: 40 } },
      },
      downloadMaxMb: 512,
      tools: [{ name: "read_file" }, { name: "write_file" }, { name: "run_command" }],
      toolTiers: [
        { id: "tier1", tools: ["read_file"] },
        { id: "tier2", tools: ["read_file", "write_file"] },
        { id: "tier3", tools: ["read_file", "write_file", "run_command"] },
      ],
    },
  };
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

function mountToDoc(env, el) {
  env.mount(env.doc, el);
}

function report() {
  if (failures.length) {
    console.error("审计控制台行为测试失败：\n  " + failures.join("\n  "));
    process.exitCode = 1;
  } else {
    console.log(`审计控制台行为测试：${passed} 项全部通过`);
  }
}

module.exports = {
  vm, read, readUi, test, ok, tick, flush, deferred,
  makeEnv, consoleSandbox, load, sampling, model, baseState,
  mountToDoc, report,
};
