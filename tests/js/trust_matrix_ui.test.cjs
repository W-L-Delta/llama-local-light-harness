// trust_matrix_ui.test.cjs —— 信任矩阵 UI 的渲染与草稿快捷操作（Node + vm）
// 运行：node tests/js/trust_matrix_ui.test.cjs
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.join(__dirname, "..", "..", "panel", "assets", "ui");
const coreCode = fs.readFileSync(path.join(root, "trust-matrix-core.js"), "utf8");
const uiCode = fs.readFileSync(path.join(root, "trust-matrix.js"), "utf8");

const PRESETS = {
  t1: { label: "T1 谨慎", rounds: 12, limits: { read_file: 3, write_file: 0, run_command: 0,
    make_doc: 0, apply_patch: 0, archive: 0 } },
  t2: { label: "T2 基础", rounds: 24, limits: { read_file: 8, write_file: 2, run_command: 0,
    make_doc: 1, apply_patch: 1, archive: 1 } },
  t3: { label: "T3 熟练", rounds: 50, limits: { read_file: 25, write_file: 15, run_command: 8,
    make_doc: 12, apply_patch: 12, archive: 12 } },
  t4: { label: "T4 充裕", rounds: 100, limits: { read_file: 70, write_file: 40, run_command: 40,
    make_doc: 35, apply_patch: 35, archive: 30 } },
};
const TOOLS = [
  { name: "read_file", source: "tlh", level: "read", approval: false,
    tags: { standard: 1 }, desc: "读文件", enabled: true },
  { name: "write_file", source: "tlh", level: "write", approval: true,
    tags: { standard: 2 }, desc: "写文件", enabled: true },
  { name: "run_command", source: "tlh", level: "full", approval: true,
    tags: { code: 2 }, desc: "执行命令", enabled: true },
  { name: "make_doc", source: "tlh", level: "write", approval: true,
    tags: { office: 1 }, desc: "文档", enabled: true },
  { name: "apply_patch", source: "tlh", level: "write", approval: true,
    tags: { standard: 1, code: 3 }, desc: "补丁", enabled: true },
  { name: "archive", source: "tlh", level: "write", approval: true,
    tags: { standard: 2 }, desc: "归档", enabled: true },
  { name: "mcp__s__tool", source: "mcp", level: "read", approval: true,
    desc: "远程工具", enabled: true },
];

function makeEl(id) {
  return {
    id: id, hidden: false, disabled: false, textContent: "", innerHTML: "",
    value: id === "tmSource" || id === "tmMode" ? "all" : "",
    checked: false,
    classList: { toggle() {} },
    listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
    setAttribute() {},
  };
}

function load(withDom) {
  const els = {};
  const ids = ["tmHead", "tmBody", "tmEmpty", "trustMatrixPreset", "trustMatrixSurface",
    "trustMatrixHelp", "tmRisk", "trustMatrixSection", "tmSource", "tmMode", "tmSearch",
    "tmOnlyCard", "tmReset", "tmImport", "trustCustom"];
  ids.forEach((id) => { els[id] = makeEl(id); });
  const calls = { renderTrust: 0, toast: [], api: 0 };
  const sandbox = {
    window: { I18N: { getLang: () => "zh", isEnglish: () => false } },
    $: (sel) => (withDom ? els[String(sel).replace(/^#/, "")] || null : null),
    state: { selected: "base", data: { tools: TOOLS, trustPresets: PRESETS } },
    T: (s, vars) => {
      let out = String(s);
      if (vars) Object.keys(vars).forEach((k) => { out = out.split("{" + k + "}").join(String(vars[k])); });
      return out;
    },
    esc: (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch])),
    toast: (msg, err) => { calls.toast.push([msg, !!err]); },
    TRUST_META: {
      t1: { label: "T1 谨慎" }, t2: { label: "T2 基础" }, t3: { label: "T3 熟练" },
      t4: { label: "T4 充裕" }, custom: { label: "自定义" },
    },
    trustBaseLimits: (level) => Object.assign({}, (PRESETS[level] || {}).limits || {}),
    trustCard: () => ({ exists: true, role: "base", trust: "t3", trust_base: "t3",
      max_rounds: 50, trust_limits: Object.assign({}, PRESETS.t3.limits),
      trust_overrides: {}, tools_allowed: [], tool_dims: null }),
    resetTrustDraft: () => { sandbox.trustDraft = null; },
    renderTrust: () => { calls.renderTrust++; },
    api: () => { calls.api++; throw new Error("只读视图不应调用保存接口"); },
    trustDraft: null,
  };
  vm.createContext(sandbox);
  vm.runInContext(coreCode, sandbox, { filename: "trust-matrix-core.js" });
  vm.runInContext(uiCode, sandbox, { filename: "trust-matrix.js" });
  return { sandbox, els, calls };
}

let passed = 0;
const pending = [];
function check(name, fn) {
  pending.push(Promise.resolve().then(fn).then(
    () => { passed++; },
    (err) => { console.error(`FAIL ${name}: ${err.message}`); process.exitCode = 1; }
  ));
}

check("导入当前预设到自定义：只建草稿、不改保存、不调接口", () => {
  const env = load(false);
  assert.strictEqual(env.sandbox.trustDraft, null);
  env.sandbox.tmImportPreset();
  const draft = env.sandbox.trustDraft;
  assert.ok(draft, "应产生自定义草稿");
  assert.strictEqual(draft.role, "base");
  assert.strictEqual(draft.level, "custom");
  assert.strictEqual(draft.base, "t3", "非自定义卡导入当前 T 档");
  assert.strictEqual(JSON.stringify(draft.limits), JSON.stringify(PRESETS.t3.limits));
  assert.strictEqual(JSON.stringify(draft.overrides), "{}");
  assert.strictEqual(env.calls.renderTrust, 1);
  assert.strictEqual(env.calls.api, 0, "导入不能自动保存");
  assert.strictEqual(env.calls.toast.length, 1);
  assert.ok(env.calls.toast[0][0].includes("未保存"));
});

check("自定义卡导入：以 trust_base 为基准；已有草稿则按草稿基准重置", () => {
  const env = load(false);
  env.sandbox.trustCard = () => ({ exists: true, role: "base", trust: "custom", trust_base: "t2",
    max_rounds: 24, trust_limits: { write_file: 9 }, trust_overrides: { write_file: 9 },
    tools_allowed: [], tool_dims: null });
  env.sandbox.tmImportPreset();
  assert.strictEqual(env.sandbox.trustDraft.base, "t2");
  assert.strictEqual(JSON.stringify(env.sandbox.trustDraft.limits), JSON.stringify(PRESETS.t2.limits));
  assert.strictEqual(JSON.stringify(env.sandbox.trustDraft.overrides), "{}");
  env.sandbox.trustDraft = { role: "base", level: "custom", base: "t4",
    limits: { write_file: 3 }, overrides: { write_file: 3 } };
  env.sandbox.tmImportPreset();
  assert.strictEqual(env.sandbox.trustDraft.base, "t4");
  assert.strictEqual(JSON.stringify(env.sandbox.trustDraft.limits), JSON.stringify(PRESETS.t4.limits));
  assert.strictEqual(JSON.stringify(env.sandbox.trustDraft.overrides), "{}");
  assert.strictEqual(env.calls.api, 0);
});

check("重置为默认选择：丢弃草稿并重绘，不保存", () => {
  const env = load(false);
  env.sandbox.trustDraft = { role: "base", level: "custom", base: "t4",
    limits: { write_file: 99 }, overrides: { write_file: 99 } };
  env.sandbox.tmResetSelection();
  assert.strictEqual(env.sandbox.trustDraft, null);
  assert.strictEqual(env.calls.renderTrust, 1);
  assert.strictEqual(env.calls.api, 0);
  assert.ok(env.calls.toast[0][0].includes("默认选择"));
});

check("无模型卡时导入/重置只提示，不改草稿", () => {
  const env = load(false);
  env.sandbox.trustCard = () => ({ exists: false });
  env.sandbox.tmImportPreset();
  env.sandbox.tmResetSelection();
  assert.strictEqual(env.sandbox.trustDraft, null);
  assert.strictEqual(env.calls.renderTrust, 0);
  assert.strictEqual(env.calls.api, 0);
  assert.strictEqual(env.calls.toast.length, 2);
  assert.strictEqual(env.calls.toast[0][1], true);
});

check("矩阵渲染：逐工具/逐档数值、风险提示、当前卡有效面", () => {
  const env = load(true);
  const card = { exists: true, role: "base", trust: "t4", trust_base: "t4",
    max_rounds: 100, trust_limits: Object.assign({}, PRESETS.t4.limits),
    trust_overrides: {}, tools_allowed: ["write_file"],
    tool_dims: { source: "tlh", mode: "standard", tier: "t3", permission: "write" } };
  env.sandbox.trustCard = () => card;
  env.sandbox.renderTrustMatrix(card);
  const body = env.els.tmBody.innerHTML;
  assert.ok(body.includes("read_file") && body.includes("write_file"), "完整矩阵");
  assert.ok(body.includes("mcp__s__tool"), "动态来源也在矩阵里");
  assert.ok(body.includes("tm-cell-wide"), "T4 写工具明显放宽要标出");
  assert.ok(body.includes("tm-in-card"), "当前卡有效面标记");
  assert.ok(body.includes("未设 · 每次确认"), "动态工具没有预设次数按未设展示");
  assert.ok(env.els.tmHead.innerHTML.includes("T4 充裕"));
  assert.ok(env.els.tmHead.innerHTML.includes("100"), "档位轮次来自 trustPresets");
  assert.strictEqual(env.els.tmRisk.hidden, false);
  assert.ok(env.els.tmRisk.innerHTML.includes("大范围放宽"));
  assert.ok(env.els.trustMatrixPreset.textContent.includes("T4 充裕"));
  assert.ok(env.els.trustMatrixPreset.textContent.includes("100"));
  assert.ok(env.els.trustMatrixSurface.textContent.includes("1 个工具"));
  assert.strictEqual(env.calls.api, 0, "渲染只读");
});

check("筛选：来源/用途包/搜索/只看当前卡实时重建表体", () => {
  const env = load(true);
  const card = { exists: true, role: "base", trust: "t4", trust_base: "t4",
    max_rounds: 100, trust_limits: Object.assign({}, PRESETS.t4.limits),
    trust_overrides: {}, tools_allowed: ["write_file"],
    tool_dims: { source: "tlh", mode: "standard", tier: "t3", permission: "write" } };
  env.sandbox.trustCard = () => card;
  env.sandbox.renderTrustMatrix(card);
  env.els.tmSource.value = "mcp";
  env.els.tmSource.listeners.change();
  assert.ok(env.els.tmBody.innerHTML.includes("mcp__s__tool"));
  assert.ok(!env.els.tmBody.innerHTML.includes("run_command"), "来源筛选生效");
  env.els.tmSource.value = "all";
  env.els.tmMode.value = "office";
  env.els.tmMode.listeners.change();
  assert.ok(env.els.tmBody.innerHTML.includes("make_doc"));
  assert.ok(!env.els.tmBody.innerHTML.includes("run_command"), "用途包筛选生效");
  env.els.tmMode.value = "all";
  env.els.tmSearch.value = "执行命令";
  env.els.tmSearch.listeners.input();
  assert.ok(env.els.tmBody.innerHTML.includes("run_command"));
  assert.ok(!env.els.tmBody.innerHTML.includes("write_file"), "搜索生效");
  env.els.tmSearch.value = "";
  env.els.tmOnlyCard.checked = true;
  env.els.tmOnlyCard.listeners.change();
  assert.ok(env.els.tmBody.innerHTML.includes("write_file"));
  assert.ok(!env.els.tmBody.innerHTML.includes("run_command"), "只看当前卡生效");
  assert.strictEqual(env.calls.api, 0);
});

Promise.all(pending).then(() => {
  if (process.exitCode) console.error(`失败：${passed} 项通过`);
  else console.log(`全部通过：${passed} 项`);
});
