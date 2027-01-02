// model_assets_ui.test.cjs —— 控制台 LoRA / Skill（全局清单 + 模型卡启用）行为测试（Node + vm）
// 运行：node tests/js/model_assets_ui.test.cjs
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");
const UI = path.join(__dirname, "..", "panel", "assets", "ui");
const SRC = {
  core: fs.readFileSync(path.join(UI, "model-assets-core.js"), "utf8"),
  card: fs.readFileSync(path.join(UI, "model-assets-card.js"), "utf8"),
  form: fs.readFileSync(path.join(UI, "render-form.js"), "utf8"),
  apply: fs.readFileSync(path.join(UI, "actions-apply.js"), "utf8"),
};

let passed = 0;
const failures = [];
function check(cond, msg) {
  if (cond) { passed += 1; return; }
  failures.push(msg);
  console.error("FAIL " + msg);
}
function eq(actual, expected, msg) {
  check(JSON.stringify(actual) === JSON.stringify(expected),
    msg + "（实际 " + JSON.stringify(actual) + "，期望 " + JSON.stringify(expected) + "）");
}
const tick = (ms) => new Promise((r) => setTimeout(r, ms || 10));

function mkClassList() {
  const s = new Set();
  return {
    add(...x) { x.forEach((v) => s.add(v)); },
    remove(...x) { x.forEach((v) => s.delete(v)); },
    toggle(v, on) { const want = on === undefined ? !s.has(v) : !!on; if (want) s.add(v); else s.delete(v); },
    contains(v) { return s.has(v); },
  };
}

function parseAttrs(s) {
  const out = {};
  const re = /([A-Za-z0-9_:-]+)(?:="([^"]*)")?/g;
  let m;
  while ((m = re.exec(s))) out[m[1]] = m[2] !== undefined ? m[2] : "";
  return out;
}

function parseInputs(html) {
  const out = [];
  const re = /<input\b([^>]*)>/g;
  let m;
  while ((m = re.exec(html))) {
    const attrs = parseAttrs(m[1]);
    out.push({
      id: attrs.id || "",
      type: attrs.type || "text",
      checked: Object.prototype.hasOwnProperty.call(attrs, "checked"),
      value: attrs.value !== undefined ? attrs.value : "",
      style: {},
      getAttribute(n) { return Object.prototype.hasOwnProperty.call(attrs, n) ? attrs[n] : null; },
      hasAttribute(n) { return Object.prototype.hasOwnProperty.call(attrs, n); },
      closest() { return null; },
      addEventListener() {},
      focus() {},
    });
  }
  return out;
}

function makeEl(id) {
  return {
    id: id || "", textContent: "", innerHTML: "", hidden: false, value: "", checked: false,
    type: "text", style: { setProperty() {}, color: "", display: "" }, dataset: {}, _listeners: {},
    classList: mkClassList(),
    addEventListener(type, fn) { (this._listeners[type] = this._listeners[type] || []).push(fn); },
    setAttribute() {}, getAttribute() { return null; }, hasAttribute() { return false; },
    querySelector() { return null; }, querySelectorAll() { return []; },
    focus() {}, closest() { return null; },
  };
}

function makeContainer(id) {
  const el = makeEl(id);
  let html = "";
  let inputs = [];
  Object.defineProperty(el, "innerHTML", {
    get() { return html; },
    set(v) { html = String(v); inputs = parseInputs(html); },
  });
  el.querySelectorAll = function (sel) {
    const m = /^input\[(data-ms-[a-z-]+)\]$/.exec(String(sel));
    if (m) return inputs.filter((i) => i.hasAttribute(m[1]));
    if (sel === "input") return inputs.slice();
    return [];
  };
  el.querySelector = function (sel) { return this.querySelectorAll(sel)[0] || null; };
  el._inputs = () => inputs;
  return el;
}

const CONTAINERS = new Set([
  "loraGlobalList", "skillGlobalList", "loraUploadList", "skillUploadList",
  "loraCardList", "skillCardList",
]);
const STATIC_IDS = [
  "loraGlobalList", "skillGlobalList", "loraUploadList", "skillUploadList",
  "loraUploadStatus", "skillUploadStatus", "loraGlobalError", "skillGlobalError",
  "loraGlobalCount", "skillGlobalCount", "loraCardList", "skillCardList",
  "loraCardSummary", "skillCardSummary", "loraCardHint", "skillCardHint",
  "loraUpload", "loraRefresh", "skillUpload", "skillRefresh",
  "skillPreviewMask", "skillPreviewClose", "skillPreviewTitle", "skillPreviewMeta",
  "skillPreviewWarn", "skillPreviewBody", "harnessGroup", "toast",
];

function baseState(modelOverrides) {
  return {
    selected: "a", applyNote: "", jobTimer: null,
    data: {
      active: "a",
      settings: { threads: 8, flash_attn: true, vision: false },
      loaded: null,
      pool: { enabled: false, models: [], instances: {}, ports: {} },
      chat: { summarize: true, sum_threshold: 0.75, sum_keep: 4 },
      web: { enabled: true, render: "auto", site_api: false, search_fallback: false,
        jina: true, use_system_proxy: false, searxng: "", custom_api: "",
        engine: "bing", max_chars: 8000, engines: {} },
      sampling: {},
      models: {
        a: Object.assign({
          role: "a", label: "A", alias: "a-alias", section: "a", base_family: "qwen",
          ngl: 33, ctx: 4096, parallel: 1, ctk: "q8_0", ctv: "q8_0",
          flash_attn: true, vision_ok: false, vision: false, vision_reason: "",
          mtp: false, mtp_model: "", mtp_ok: false, mtp_size: 0,
          draft_type: "mtp", draft_block_size: 0, draft_threads: "",
          draft_threads_batch: "", draft_n_max: "2", draft_n_min: "",
          sampling: {}, system_prompt: "", display_name: "", file: "models/a.gguf",
          mmproj: "", layers: 32, experts: 0, engram_present: false, engram_embedded: false,
          engram_external: false, engram_path: "", engram_path_cfg: "", engram_mode: "",
          engram_size: 0, engram_quant: "", engram_error: "", engram_override_embedded: false,
          exists: true, empty: false, builtin: false,
          lora_enabled: [], lora_scales: {}, skills_enabled: [],
        }, modelOverrides || {}),
      },
    },
  };
}

function listHandler(lists, extra) {
  return async function (url, body) {
    if (extra) {
      const hit = await extra(url, body);
      if (hit !== undefined) return hit;
    }
    if (url === "/api/loras/list") return { ok: true, loras: lists.loras || [] };
    if (url === "/api/skills/list") return { ok: true, skills: lists.skills || [] };
    throw new Error("unexpected API " + url);
  };
}

function makeEnv(opts) {
  opts = opts || {};
  const els = {};
  for (const id of STATIC_IDS) els[id] = CONTAINERS.has(id) ? makeContainer(id) : makeEl(id);
  const apiCalls = [];
  const confirms = [];
  const toasts = [];
  const doc = {
    activeElement: null, _listeners: {},
    addEventListener(type, fn) { (this._listeners[type] = this._listeners[type] || []).push(fn); },
    querySelector() { return null; }, querySelectorAll() { return []; },
  };
  const sandbox = {
    state: opts.state || baseState(),
    $: (sel) => {
      if (typeof sel !== "string" || sel[0] !== "#") return null;
      const id = sel.slice(1);
      if (!els[id]) els[id] = makeEl(id);
      return els[id];
    },
    document: doc,
    T: (s, vars) => String(s).replace(/\{(\w+)\}/g,
      (m, k) => (vars && vars[k] !== undefined) ? String(vars[k]) : m),
    esc: (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;",
    }[ch])),
    toast: (m) => { toasts.push(String(m)); },
    confirm: (m) => {
      confirms.push(String(m));
      return opts.confirmResult === undefined ? true : !!opts.confirmResult;
    },
    api: async (url, o) => {
      const body = o && o.body ? JSON.parse(o.body) : null;
      apiCalls.push({ url, body, method: o && o.method });
      if (opts.handler) return opts.handler(url, body, apiCalls.length);
      throw new Error("no API handler for " + url);
    },
    fetch: async () => ({ ok: true, json: async () => ({}) }),
    setTimeout, clearTimeout, console,
  };
  sandbox.window = sandbox;
  if (opts.pickFiles) sandbox.pickFiles = opts.pickFiles;
  vm.createContext(sandbox);
  for (const name of (opts.load || [])) {
    vm.runInContext(SRC[name], sandbox, { filename: name + ".js" });
  }
  return { sandbox, els, apiCalls, confirms, toasts };
}

function inputBy(env, boxId, attr, id) {
  return env.els[boxId]._inputs().find((i) => i.getAttribute(attr) === id) || null;
}
function fire(el, type, target) {
  const list = (el._listeners && el._listeners[type]) || [];
  for (const fn of list) fn({ target: target || el, currentTarget: el, preventDefault() {} });
}

const LORAS = [
  { id: "l1", name: "L1", size: 1073741824, file_exists: true, base: "qwen3" },
  { id: "l2", name: "L2", size: 2097152, file_exists: false, base: "qwen3" },
];
const SKILLS = [
  { id: "s1", name: "S1", source: "builtin", body_chars: 120, description: "builtin", file_exists: true },
  { id: "s2", name: "S2", source: "user", body_chars: 80, parse_error: "bad frontmatter", file_exists: false },
];

async function loadAssets(opts) {
  const env = makeEnv(Object.assign({}, opts, { load: [] }));
  for (const name of ["core", "card"].concat(opts.extra || [])) {
    vm.runInContext(SRC[name], env.sandbox, { filename: name + ".js" });
  }
  await tick(30);
  return env;
}

function report() {
  if (failures.length) {
    console.error("失败 " + failures.length + " 项，通过 " + passed + " 项");
    process.exitCode = 1;
  } else {
    console.log("全部通过：" + passed + " 项");
  }
}

module.exports = {
  vm, SRC, check, eq, tick, baseState, listHandler, makeEnv, loadAssets,
  inputBy, fire, LORAS, SKILLS, report,
};
