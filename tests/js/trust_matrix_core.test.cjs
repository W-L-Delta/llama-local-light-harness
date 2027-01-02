// trust_matrix_core.test.cjs —— 工具信任矩阵纯数据（Node + vm，不碰 DOM）
// 运行：node tests/js/trust_matrix_core.test.cjs
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const corePath = path.join(__dirname, "..", "..", "panel", "assets", "ui", "trust-matrix-core.js");
globalThis.window = {};
vm.runInThisContext(fs.readFileSync(corePath, "utf8"), { filename: "trust-matrix-core.js" });
const C = globalThis.window.TLTrustMatrixCore;

let passed = 0;
function check(name, fn) {
  try {
    fn();
    passed++;
  } catch (err) {
    console.error(`FAIL ${name}: ${err.message}`);
    process.exitCode = 1;
  }
}

const TOOLS = [
  { name: "read_file", source: "tlh", level: "read", approval: false,
    tags: { standard: 1, office: 2, code: 1 }, desc: "读文件", desc_en: "Read a file", enabled: true },
  { name: "write_file", source: "tlh", level: "write", approval: true,
    tags: { standard: 2, office: 2, code: 2 }, desc: "写文件", enabled: true },
  { name: "run_command", source: "tlh", level: "full", approval: true,
    tags: { code: 2 }, desc: "执行命令", enabled: true },
  { name: "make_doc", source: "tlh", level: "write", approval: true,
    tags: { office: 1 }, desc: "生成文档", enabled: true },
  { name: "apply_patch2", source: "tlh", level: "write", approval: true,
    tags: { standard: 1, code: 3 }, desc: "补丁", enabled: true },
  { name: "archive2", source: "tlh", level: "write", approval: true,
    tags: { standard: 2, office: 3 }, desc: "归档", enabled: true },
  { name: "custom_demo", source: "tlh", level: "full", approval: true, custom: true,
    tags: { standard: 1 }, desc: "我的工具", enabled: true },
  { name: "mcp__srv__tool", source: "mcp", level: "read", approval: true,
    desc: "远程工具", enabled: true },
  { name: "recall_context", source: "tlh", level: "read", approval: false, meta: true,
    tags: { standard: 1 }, desc: "上下文", enabled: true },
  { name: "disabled_tool", source: "tlh", level: "read", approval: false,
    tags: { standard: 1 }, desc: "停用", enabled: false },
  { name: "bad_tags", source: "tlh", origin: "external", level: "read", approval: false,
    tags: { standard: true, office: 4, code: 0 }, desc: "标签异常", enabled: true },
  { name: "read_file", source: "tlh", level: "read", approval: false, tags: {}, desc: "重复", enabled: true },
];

const PRESETS = {
  t1: { rounds: 12, limits: { read_file: 3, write_file: 0, run_command: 0, make_doc: 0,
    apply_patch2: 0, archive2: 0, recall_context: 12 } },
  t2: { rounds: 24, limits: { read_file: 8, write_file: 2, run_command: 0, make_doc: 1,
    apply_patch2: 1, archive2: 1, recall_context: 12 } },
  t3: { rounds: 50, limits: { read_file: 25, write_file: 15, run_command: 8, make_doc: 12,
    apply_patch2: 12, archive2: 12, recall_context: 12 } },
  t4: { rounds: 100, limits: { read_file: 70, write_file: 40, run_command: 40, make_doc: 35,
    apply_patch2: 35, archive2: 30, recall_context: 12 } },
};

const CARD = {
  role: "base", trust: "t3", trust_base: "t3", max_rounds: 50,
  trust_limits: { read_file: 25, write_file: 15, run_command: 8, make_doc: 12,
    apply_patch2: 12, archive2: 12, recall_context: 12 },
  trust_overrides: {},
  tools_allowed: ["read_file", "write_file", "custom_demo"],
  tool_dims: { source: "tlh", mode: "standard", tier: "t2", permission: "write" },
};

function matrix(card, draft) {
  return C.buildMatrix({ tools: TOOLS, trustPresets: PRESETS }, card || CARD, draft || null);
}

check("构建矩阵：去重、包含元工具、逐档数值来自 trustPresets", () => {
  const m = matrix();
  assert.strictEqual(m.rows.length, 11, "重复工具名应去重");
  assert.deepStrictEqual(m.tiers.map((t) => t.rounds), [12, 24, 50, 100]);
  const read = m.rows.find((r) => r.name === "read_file");
  assert.deepStrictEqual(read.limits, { t1: 3, t2: 8, t3: 25, t4: 70 });
  assert.strictEqual(read.current, 25);
  assert.strictEqual(read.currentKnown, true);
  const recall = m.rows.find((r) => r.name === "recall_context");
  assert.strictEqual(recall.isMeta, true);
  assert.strictEqual(recall.limits.t4, 12);
  assert.strictEqual(recall.inCard, false, "有效面清单不含元工具");
});

check("当前卡有效面、自定义覆盖与未设值按真实结构展示", () => {
  const card = Object.assign({}, CARD, {
    trust: "custom", trust_base: "t3",
    trust_limits: Object.assign({}, CARD.trust_limits, { write_file: 40, custom_demo: 7 }),
    trust_overrides: { write_file: 40, custom_demo: 7 },
  });
  const m = matrix(card);
  const read = m.rows.find((r) => r.name === "read_file");
  const write = m.rows.find((r) => r.name === "write_file");
  const custom = m.rows.find((r) => r.name === "custom_demo");
  const mcp = m.rows.find((r) => r.name === "mcp__srv__tool");
  assert.strictEqual(read.inCard, true);
  assert.strictEqual(write.override, true);
  assert.strictEqual(write.current, 40);
  assert.strictEqual(custom.current, 7);
  assert.strictEqual(custom.currentKnown, true);
  assert.strictEqual(custom.override, true);
  assert.strictEqual(mcp.limits.t1, null, "预设没有的动态工具不能凭空造次数");
  assert.strictEqual(mcp.current, 0, "缺省按 0 处理");
  assert.strictEqual(mcp.currentKnown, false);
  assert.strictEqual(m.current.trust, "custom");
  assert.strictEqual(m.current.base, "t3");
  assert.strictEqual(m.summary.inCard, 3);
});

check("来源识别：TLH 内置 / 自定义 / MCP；异常标签不生效", () => {
  const m = matrix();
  const by = (name) => m.rows.find((r) => r.name === name);
  assert.strictEqual(by("read_file").source, "builtin");
  assert.strictEqual(by("custom_demo").source, "custom");
  assert.strictEqual(by("mcp__srv__tool").source, "mcp");
  assert.strictEqual(C.sourceOf({ name: "custom_x" }), "custom");
  assert.strictEqual(C.sourceOf({ name: "x", origin: "other-origin" }), "custom");
  assert.strictEqual(by("bad_tags").packs.length, 0, "布尔/越界标签不算用途包");
  assert.strictEqual(by("bad_tags").customSelectable, true);
  assert.strictEqual(by("mcp__srv__tool").customSelectable, false);
  assert.strictEqual(by("recall_context").customSelectable, false);
  assert.strictEqual(by("disabled_tool").customSelectable, false);
});

check("筛选：来源、用途包（标准/办公/代码/自定义）、搜索、只看当前卡", () => {
  const rows = matrix().rows;
  const names = (list) => list.map((r) => r.name).sort();
  assert.deepStrictEqual(names(C.filterRows(rows, { source: "mcp" })), ["mcp__srv__tool"]);
  assert.deepStrictEqual(names(C.filterRows(rows, { source: "custom" })), ["bad_tags", "custom_demo"]);
  assert.deepStrictEqual(names(C.filterRows(rows, { mode: "standard" })),
    ["apply_patch2", "archive2", "custom_demo", "disabled_tool", "read_file", "recall_context", "write_file"]);
  assert.deepStrictEqual(names(C.filterRows(rows, { mode: "office" })),
    ["archive2", "make_doc", "read_file", "write_file"]);
  assert.deepStrictEqual(names(C.filterRows(rows, { mode: "code" })),
    ["apply_patch2", "read_file", "run_command", "write_file"]);
  assert.deepStrictEqual(names(C.filterRows(rows, { mode: "custom" })),
    ["apply_patch2", "archive2", "bad_tags", "custom_demo", "make_doc",
      "read_file", "run_command", "write_file"]);
  assert.deepStrictEqual(names(C.filterRows(rows, { query: "命令" })), ["run_command"]);
  assert.deepStrictEqual(names(C.filterRows(rows, { query: "read a file" })), ["read_file"]);
  assert.deepStrictEqual(names(C.filterRows(rows, { onlyCard: true })),
    ["custom_demo", "read_file", "write_file"]);
  assert.deepStrictEqual(names(C.filterRows(rows, { source: "custom", mode: "office" })), []);
  assert.strictEqual(C.filterRows(rows, { query: "不存在的关键字" }).length, 0);
});

check("风险判定：写/命令/需审批工具在某档明显放宽，纯只读工具不计", () => {
  const m = matrix();
  assert.strictEqual(m.tiers[0].risk.level, "none");
  assert.strictEqual(m.tiers[1].risk.level, "none");
  assert.strictEqual(m.tiers[2].risk.level, "none");
  assert.strictEqual(m.tiers[3].risk.level, "wide", "T4 有 5 个有预设的写/命令工具 ≥30");
  assert.strictEqual(m.tiers[3].risk.wideCount, 5);
  const read = m.rows.find((r) => r.name === "read_file");
  assert.deepStrictEqual(read.wideTiers, [], "只读工具 70 次不算写/命令类放宽");
  const write = m.rows.find((r) => r.name === "write_file");
  assert.deepStrictEqual(write.wideTiers, ["t4"]);
  assert.strictEqual(write.highImpact, true);
});

check("全放开（单工具 ≥200/负值，或全部高风险工具都 ≥30）", () => {
  const card = Object.assign({}, CARD, {
    trust: "custom", trust_base: "t4",
    trust_limits: Object.assign({}, PRESETS.t4.limits, { write_file: 200 }),
    trust_overrides: { write_file: 200 },
  });
  const m = matrix(card);
  assert.strictEqual(m.tiers[3].risk.level, "wide");
  assert.strictEqual(m.current.risk.level, "open");
  assert.deepStrictEqual(m.current.risk.openNames, ["write_file"]);
  const allWide = {};
  matrix().rows.filter((r) => r.highImpact).forEach((r) => { allWide[r.name] = 30; });
  const m2 = matrix(Object.assign({}, CARD, {
    trust: "custom", trust_base: "t4", trust_limits: allWide, trust_overrides: allWide,
  }));
  assert.strictEqual(m2.current.risk.level, "open");
  assert.strictEqual(m2.current.risk.allWide, true);
  const unlimited = Object.assign({}, CARD, {
    trust: "custom", trust_base: "t2",
    trust_limits: Object.assign({}, CARD.trust_limits, { run_command: -1 }),
    trust_overrides: { run_command: -1 },
  });
  assert.strictEqual(matrix(unlimited).current.risk.level, "open");
});

check("草稿覆盖当前列与风险，且不改写传入的卡片对象", () => {
  const before = JSON.stringify(CARD);
  const draft = { role: "base", base: "t4", limits: Object.assign({}, PRESETS.t4.limits), overrides: {} };
  const m = matrix(CARD, draft);
  assert.strictEqual(m.current.draft, true);
  assert.strictEqual(m.current.base, "t4");
  assert.strictEqual(m.current.risk.level, "wide");
  assert.strictEqual(m.rows.find((r) => r.name === "run_command").current, 40);
  assert.strictEqual(JSON.stringify(CARD), before, "只读展示不能改卡片");
  assert.strictEqual(CARD.trust, "t3");
});

check("空数据/缺字段输入不抛异常", () => {
  const empty = C.buildMatrix({}, {}, null);
  assert.strictEqual(empty.rows.length, 0);
  assert.strictEqual(empty.tiers.length, 4);
  assert.strictEqual(empty.current.risk.level, "none");
  assert.deepStrictEqual(C.filterRows(null, null), []);
  assert.strictEqual(C.buildMatrix(null, null, null).summary.total, 0);
  assert.strictEqual(C.WIDE_LIMIT, 30);
  assert.strictEqual(C.OPEN_LIMIT, 200);
});

if (process.exitCode) {
  console.error(`失败：${passed} 项通过`);
} else {
  console.log(`全部通过：${passed} 项`);
}
