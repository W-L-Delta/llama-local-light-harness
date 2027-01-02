// tool_picker.test.cjs —— 自定义模式工具选择浮窗纯逻辑回归（node + vm，无浏览器）
//
// 逻辑在 panel/assets/ui/tool-picker-core.js（核心纯函数）与 tool-picker.js（DOM 控制器）。
// 这里直接加载核心，覆盖：搜索 / 标签与来源筛选 / 互斥自动取消 / 重叠对去重 /
// 当前档位导入 / schema 估算 / 确认取消清空 / 导入 / 键盘意图。
//
// 运行：node tests/js/tool_picker.test.cjs   （退出码 0 = 全过）
"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");

const corePath = path.join(__dirname, "..", "..", "panel", "assets", "ui", "tool-picker-core.js");
// 用同 realm 的 new Function 执行，避免跨 realm 数组原型导致 deepStrictEqual 误报。
const pickerWindow = {};
new Function("window", fs.readFileSync(corePath, "utf8"))(pickerWindow);
const C = pickerWindow.TLToolPickerCore;

assert.ok(C, "tool-picker-core.js 应挂载 window.TLToolPickerCore");

// 目录顺序固定：read_file/write_file/edit_file/apply_patch/create_docx/
// run_command/run_python/run_tests + 我的工具 + 互斥组样例 + MCP/meta/停用项。
const TOOLS = [
  {
    name: "read_file", source: "tlh", desc: "读取文本文件",
    tags: { standard: 1, office: 1, code: 1 },
    parameters: { type: "object", properties: { path: { type: "string" } } },
  },
  {
    name: "write_file", source: "tlh", desc: "写入文件",
    tags: { standard: 1, office: 1, code: 1 },
    overlaps: [{ with: "edit_file", reason: "write_file 新建/整体覆盖；局部修改用 edit_file" }],
    parameters: { type: "object", properties: { path: { type: "string" }, content: { type: "string" } } },
  },
  {
    name: "edit_file", source: "tlh", desc: "局部替换文件内容",
    tags: { standard: 2, office: 2, code: 1 },
    overlaps: [
      { with: "write_file", reason: "write_file 新建/整体覆盖；局部修改用 edit_file" },
      { with: "apply_patch", reason: "单点唯一替换用 edit_file；多处原子改动用 apply_patch" },
    ],
    parameters: { type: "object", properties: { path: { type: "string" } } },
  },
  {
    name: "apply_patch", source: "tlh", desc: "应用原子补丁",
    tags: { standard: 3, code: 2 },
    overlaps: [
      { with: "edit_file", reason: "单点唯一替换用 edit_file；多处原子改动用 apply_patch" },
      { with: "write_file", reason: "write_file 新建/整体覆盖；多处原子补丁用 apply_patch" },
    ],
    parameters: { type: "object", properties: { patch: { type: "string" } } },
  },
  {
    name: "create_docx", source: "tlh", desc: "创建 Word 文件",
    tags: { office: 2 },
    parameters: { type: "object", properties: {} },
  },
  {
    name: "run_command", source: "tlh", desc: "运行命令",
    tags: { standard: 3, code: 1 },
    overlaps: [
      { with: "run_python", reason: "Python 片段用 run_python；简单 shell 用 run_command" },
      { with: "run_tests", reason: "测试用结构化 run_tests；简单 shell 用 run_command" },
    ],
    parameters: { type: "object", properties: { command: { type: "string" } } },
  },
  {
    name: "run_python", source: "tlh", desc: "运行 Python 片段",
    tags: { standard: 3, code: 3 },
    overlaps: [{ with: "run_command", reason: "Python 片段用 run_python；简单 shell 用 run_command" }],
    parameters: { type: "object", properties: { code: { type: "string" } } },
  },
  {
    name: "run_tests", source: "tlh", desc: "运行结构化测试",
    tags: { code: 2 },
    overlaps: [{ with: "run_command", reason: "测试用结构化 run_tests；简单 shell 用 run_command" }],
    parameters: { type: "object", properties: { target: { type: "string" } } },
  },
  {
    name: "custom_hello", source: "tlh", custom: true, display_name: "你好工具",
    desc: "向操作者打招呼", tags: {},
    parameters: { type: "object", properties: { name: { type: "string" } } },
  },
  {
    name: "custom_named", source: "tlh", origin: "local", display_name: "本地小工具",
    desc: "按显示名搜索", tags: {},
    parameters: { type: "object", properties: {} },
  },
  {
    name: "alt_a", source: "tlh", desc: "互斥组候选 A", exclusive_group: "grp_x",
    tags: {}, parameters: {},
  },
  {
    name: "alt_b", source: "tlh", desc: "互斥组候选 B", exclusive_group: "grp_x",
    tags: {}, parameters: {},
  },
  {
    name: "alt_c", source: "tlh", desc: "互斥组候选 C", exclusive_group: "grp_y",
    tags: {}, parameters: {},
  },
  {
    name: "free_x", source: "tlh", desc: "无互斥组", exclusive_group: "  ",
    tags: {}, parameters: {},
  },
  // 不应进入 TLH 自定义列表的项
  { name: "mcp__srv__tool", source: "mcp", desc: "MCP 工具", tags: {}, parameters: {} },
  { name: "recall_context", source: "tlh", meta: true, desc: "元工具", tags: {}, parameters: {} },
  { name: "disabled_tool", source: "tlh", enabled: false, desc: "已停用", tags: {}, parameters: {} },
  { name: "read_file", source: "tlh", desc: "重复记录", tags: {}, parameters: {} },
];

const TOOL_TIERS = [
  { id: "tier1", tools: ["read_file", "write_file", "custom_hello"] },
  { id: "tier2", tools: ["read_file", "write_file", "edit_file", "custom_hello"] },
  { id: "tier3", tools: ["read_file", "write_file", "edit_file", "apply_patch",
    "run_command", "run_python", "run_tests", "custom_hello", "alt_a", "alt_b"] },
];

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

check("pickerTools 去重并排除 meta/MCP/停用项", () => {
  const list = C.pickerTools(TOOLS);
  const names = list.map((t) => t.name);
  assert.deepStrictEqual(names, [
    "read_file", "write_file", "edit_file", "apply_patch", "create_docx",
    "run_command", "run_python", "run_tests", "custom_hello", "custom_named",
    "alt_a", "alt_b", "alt_c", "free_x",
  ]);
  assert.strictEqual(list.filter((t) => t.name === "read_file").length, 1);
  assert.strictEqual(list[0].desc, "读取文本文件");
});

check("isCustomTool 识别 custom 标记、非 builtin 来源与 custom_ 前缀", () => {
  const byName = new Map(TOOLS.map((t) => [t.name, t]));
  assert.strictEqual(C.isCustomTool(byName.get("custom_hello")), true);
  assert.strictEqual(C.isCustomTool(byName.get("custom_named")), true);
  assert.strictEqual(C.isCustomTool(byName.get("read_file")), false);
  assert.strictEqual(C.isCustomTool({ name: "custom_prefix" }), true);
  assert.strictEqual(C.isCustomTool({ name: "plain_tool", custom: false }), false);
});

check("搜索按 name/desc/display_name 即时过滤且不区分大小写", () => {
  const tools = C.pickerTools(TOOLS);
  assert.deepStrictEqual(C.filterTools(tools, { query: "READ_FILE", tab: "all" })
    .map((t) => t.name), ["read_file"]);
  assert.deepStrictEqual(C.filterTools(tools, { query: "打招呼", tab: "all" })
    .map((t) => t.name), ["custom_hello"]);
  assert.deepStrictEqual(C.filterTools(tools, { query: "你好工具", tab: "all" })
    .map((t) => t.name), ["custom_hello"]);
  assert.deepStrictEqual(C.filterTools(tools, { query: "文件", tab: "all" })
    .map((t) => t.name), ["read_file", "write_file", "edit_file", "create_docx"]);
  assert.strictEqual(C.filterTools(tools, { query: "", tab: "all" }).length, tools.length);
});

check("标签筛选：全部/标准/办公/代码/已选/内置/我的工具", () => {
  const tools = C.pickerTools(TOOLS);
  const names = (opts) => C.filterTools(tools, opts).map((t) => t.name);
  assert.deepStrictEqual(names({ tab: "standard" }),
    ["read_file", "write_file", "edit_file", "apply_patch", "run_command", "run_python"]);
  assert.deepStrictEqual(names({ tab: "office" }),
    ["read_file", "write_file", "edit_file", "create_docx"]);
  assert.deepStrictEqual(names({ tab: "code" }),
    ["read_file", "write_file", "edit_file", "apply_patch", "run_command",
      "run_python", "run_tests"]);
  assert.deepStrictEqual(names({ tab: "selected", selected: new Set(["read_file", "custom_hello"]) }),
    ["read_file", "custom_hello"]);
  const builtin = names({ tab: "builtin" });
  assert.ok(builtin.includes("read_file"));
  assert.ok(!builtin.includes("custom_hello"));
  assert.ok(!builtin.includes("custom_named"));
  assert.deepStrictEqual(names({ tab: "mine" }), ["custom_hello", "custom_named"]);
  assert.deepStrictEqual(names({ tab: "code", query: "run" }),
    ["run_command", "run_python", "run_tests"]);
});

check("互斥组：勾选自动取消同组其它项，空组不互斥，不同组互不影响", () => {
  const tools = C.pickerTools(TOOLS);
  let out = C.toggleSelection(["alt_a"], "alt_b", true, tools);
  assert.deepStrictEqual(out.selected, ["alt_b"]);
  assert.deepStrictEqual(out.removed, ["alt_a"]);
  out = C.toggleSelection(["alt_b", "alt_c"], "alt_a", true, tools);
  assert.deepStrictEqual(out.selected, ["alt_a", "alt_c"]);
  assert.deepStrictEqual(out.removed, ["alt_b"]);
  out = C.toggleSelection(["alt_a", "free_x"], "free_x", true, tools);
  assert.deepStrictEqual(out.selected, ["alt_a", "free_x"]);
  assert.deepStrictEqual(out.removed, []);
  out = C.toggleSelection(["alt_a", "free_x"], "alt_a", false, tools);
  assert.deepStrictEqual(out.selected, ["free_x"]);
  // 初始名单里同组多个 -> 归一后只保留目录顺序中的第一个
  assert.deepStrictEqual(C.normalizeSelection(["alt_b", "alt_a", "alt_b"], tools), ["alt_a"]);
});

check("重叠提醒：双方都选中才出对，去重并保留原因；可同时选择不被阻止", () => {
  const tools = C.pickerTools(TOOLS);
  assert.deepStrictEqual(C.overlapPairs(["write_file"], tools), []);
  const pairs = C.overlapPairs(["write_file", "edit_file", "apply_patch"], tools);
  assert.strictEqual(pairs.length, 3);
  const keys = pairs.map((p) => [p.a, p.b].sort().join("|")).sort();
  assert.deepStrictEqual(keys, ["apply_patch|edit_file", "apply_patch|write_file", "edit_file|write_file"]);
  for (const pair of pairs) assert.ok(pair.reason.length > 0);
  const run = C.overlapPairs(["run_command", "run_python", "run_tests"], tools);
  assert.strictEqual(run.length, 2);
  assert.deepStrictEqual(run.map((p) => [p.a, p.b].sort().join("|")).sort(),
    ["run_command|run_python", "run_command|run_tests"]);
  // 勾选本身允许重叠对同时存在
  const out = C.toggleSelection(["write_file"], "edit_file", true, tools);
  assert.deepStrictEqual(out.selected, ["write_file", "edit_file"]);
});

check("schema 字符估算与 token 估算（chars/3.5 向上取整）", () => {
  const tools = C.pickerTools(TOOLS);
  const readChars = JSON.stringify(TOOLS[0].parameters).length;
  const writeChars = JSON.stringify(TOOLS[1].parameters).length;
  assert.strictEqual(C.schemaChars(TOOLS[0]), readChars);
  const est = C.schemaEstimate(tools, ["read_file", "write_file", "unknown_tool"]);
  assert.strictEqual(est.count, 2);
  assert.strictEqual(est.chars, readChars + writeChars);
  assert.strictEqual(est.tokens, Math.ceil((readChars + writeChars) / 3.5));
  assert.strictEqual(est.byTool.read_file, readChars);
  assert.deepStrictEqual(C.schemaEstimate(tools, []), { count: 0, chars: 0, tokens: 0, byTool: {} });
  assert.strictEqual(C.schemaChars({ name: "x" }), 2);
});

check("从用途包导入当前档位：内置 mode 按 tags，自定义 mode 按 toolTiers", () => {
  const tools = C.pickerTools(TOOLS);
  const imp = (mode, tier, rows) => C.importNames({
    tools, toolTiers: rows === undefined ? TOOL_TIERS : rows, mode, tier,
  });
  assert.deepStrictEqual(imp("standard", "tier1"), ["read_file", "write_file"]);
  assert.deepStrictEqual(imp("standard", "tier2"),
    ["read_file", "write_file", "edit_file"]);
  assert.deepStrictEqual(imp("office", "tier1"), ["read_file", "write_file"]);
  assert.deepStrictEqual(imp("office", "tier2"),
    ["read_file", "write_file", "edit_file", "create_docx"]);
  assert.deepStrictEqual(imp("code", "tier2"),
    ["read_file", "write_file", "edit_file", "apply_patch", "run_command", "run_tests"]);
  assert.deepStrictEqual(imp("custom", "tier2"),
    ["read_file", "write_file", "edit_file", "custom_hello"]);
  assert.deepStrictEqual(imp("custom", "custom"),
    ["read_file", "write_file", "edit_file", "custom_hello"]);
  // tier3 清单含 alt_a/alt_b 同组：导入后只留目录顺序第一个
  assert.deepStrictEqual(imp("custom", "tier3"),
    ["read_file", "write_file", "edit_file", "apply_patch", "run_command",
      "run_python", "run_tests", "custom_hello", "alt_a"]);
  // toolTiers 缺失时自定义模式回落到标准包标签
  assert.deepStrictEqual(imp("custom", "tier1", []), ["read_file", "write_file"]);
  assert.strictEqual(C.tierRefOf("bogus"), "tier2");
  assert.strictEqual(C.tierRefOf("tier3"), "tier3");
});

check("当前档位参考：可用时给数量/字符/token，缺失时标记不可用", () => {
  const tools = C.pickerTools(TOOLS);
  const ref = C.referenceInfo({ tools, toolTiers: TOOL_TIERS, mode: "custom", tier: "tier2" });
  assert.strictEqual(ref.available, true);
  assert.strictEqual(ref.tier, "tier2");
  assert.strictEqual(ref.count, 4);
  assert.deepStrictEqual(ref.names, ["read_file", "write_file", "edit_file", "custom_hello"]);
  assert.ok(ref.chars > 0);
  assert.strictEqual(ref.tokens, Math.ceil(ref.chars / 3.5));
  const missing = C.referenceInfo({ tools, toolTiers: [], mode: "custom", tier: "tier2" });
  assert.strictEqual(missing.available, false);
  assert.strictEqual(missing.count, 0);
  const std = C.referenceInfo({ tools, toolTiers: TOOL_TIERS, mode: "standard", tier: "tier1" });
  assert.strictEqual(std.available, true);
  assert.strictEqual(std.count, 2);
});

check("超档位参考 / 大量勾选只提示、不阻止", () => {
  const over = C.warningFor({ count: 5, chars: 999, tokens: 286 },
    { available: true, tier: "tier2", count: 4, chars: 100, tokens: 29 });
  assert.strictEqual(over.kind, "over");
  assert.strictEqual(over.refTier, "tier2");
  assert.strictEqual(over.refCount, 4);
  const byChars = C.warningFor({ count: 2, chars: 500, tokens: 143 },
    { available: true, tier: "tier1", count: 4, chars: 100, tokens: 29 });
  assert.strictEqual(byChars.kind, "over");
  const many = C.warningFor({ count: 20, chars: 10, tokens: 3 }, { available: false });
  assert.strictEqual(many.kind, "many");
  assert.strictEqual(C.warningFor({ count: 19, chars: 10, tokens: 3 }, { available: false }), null);
  assert.strictEqual(C.warningFor({ count: 1, chars: 10, tokens: 3 },
    { available: true, tier: "tier3", count: 9, chars: 100, tokens: 29 }), null);
  // 不可用参考不按 0 比较，避免空清单误报
  assert.strictEqual(C.warningFor({ count: 3, chars: 30, tokens: 9 },
    { available: false, count: 0, chars: 0 }), null);
});

check("确认/取消/清空/导入：只有确认写入，取消恢复草稿", () => {
  const s = C.createSession({
    tools: TOOLS, toolTiers: TOOL_TIERS, mode: "custom", tier: "tier2",
    selected: ["read_file"],
  });
  assert.deepStrictEqual(s.selectedNames(), ["read_file"]);
  s.toggle("write_file", true);
  s.toggle("alt_b", true);
  assert.deepStrictEqual(s.selectedNames(), ["read_file", "write_file", "alt_b"]);
  s.cancel();
  assert.deepStrictEqual(s.selectedNames(), ["read_file"]);
  assert.deepStrictEqual(s.confirm(), ["read_file"]);
  s.clear();
  assert.strictEqual(s.estimate().count, 0);
  s.cancel();
  assert.deepStrictEqual(s.selectedNames(), ["read_file"]);
  s.importTier();
  assert.deepStrictEqual(s.selectedNames(),
    ["read_file", "write_file", "edit_file", "custom_hello"]);
  assert.deepStrictEqual(s.confirm(),
    ["read_file", "write_file", "edit_file", "custom_hello"]);
  s.toggle("alt_a", true);
  s.toggle("alt_b", true);
  assert.deepStrictEqual(s.selectedNames(),
    ["read_file", "write_file", "edit_file", "custom_hello", "alt_b"]);
  s.clear();
  assert.deepStrictEqual(s.confirm(), []);
});

check("键盘意图：Escape 取消，Tab 用于焦点环，输入法组合中忽略", () => {
  assert.strictEqual(C.keyIntent({ key: "Escape" }), "cancel");
  assert.strictEqual(C.keyIntent({ key: "Esc" }), "cancel");
  assert.strictEqual(C.keyIntent({ key: "Tab" }), "focus");
  assert.strictEqual(C.keyIntent({ key: "Enter" }), "ignore");
  assert.strictEqual(C.keyIntent({ key: "Escape", isComposing: true }), "ignore");
  assert.strictEqual(C.keyIntent({ key: "Escape", keyCode: 229 }), "ignore");
});

console.log(`tool-picker-core 测试：${passed} 项全部通过`);
