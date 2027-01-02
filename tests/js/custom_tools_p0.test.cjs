// custom_tools_p0.test.cjs —— 自定义工具卡片显式启用候选与产物展示解析（node + vm）
"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.join(__dirname, "..", "..");
const pickerWindow = {};
new Function("window", fs.readFileSync(
  path.join(root, "panel", "assets", "ui", "tool-picker-core.js"), "utf8"))(pickerWindow);
const C = pickerWindow.TLToolPickerCore;

const TOOLS = [
  { name: "read_file", source: "tlh", tags: { standard: 1, office: 1, code: 1 } },
  { name: "custom_std", source: "tlh", origin: "user", custom: true,
    tags: { standard: 1, code: 2 } },
  { name: "custom_office", source: "tlh", origin: "user", custom: true,
    tags: { office: 1 } },
  { name: "custom_plain", source: "tlh", origin: "user", custom: true, tags: {} },
  { name: "custom_off", source: "tlh", origin: "user", custom: true,
    enabled: false, tags: { standard: 1 } },
  { name: "mcp__s__x", source: "mcp", tags: { standard: 1 } },
];

const names = (rows) => rows.map((tool) => tool.name);

assert.deepStrictEqual(names(C.customCandidates(TOOLS, "standard", "tier1")), ["custom_std"]);
assert.deepStrictEqual(names(C.customCandidates(TOOLS, "standard", "tier3")), ["custom_std"]);
assert.deepStrictEqual(names(C.customCandidates(TOOLS, "code", "tier1")), []);
assert.deepStrictEqual(names(C.customCandidates(TOOLS, "code", "tier2")), ["custom_std"]);
assert.deepStrictEqual(names(C.customCandidates(TOOLS, "office", "tier1")), ["custom_office"]);
assert.deepStrictEqual(names(C.customCandidates(TOOLS, "custom", "tier3")), []);
assert.deepStrictEqual(names(C.customCandidates(TOOLS, "office", "tier1"))
  .filter((name) => name === "read_file" || name === "mcp__s__x" || name === "custom_off"), []);

const uiWindow = {};
const sandbox = {
  window: uiWindow,
  I18N: { t: (key, vars) => String(key).replace(/\{(\w+)\}/g,
    (m, k) => (vars && k in vars ? String(vars[k]) : m)) },
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(
  path.join(root, "web", "assets", "chat", "tools-ui.js"), "utf8"), sandbox,
  { filename: "tools-ui.js" });
const ui = sandbox.window;
const resultText = "done\n[产物] notes/out.txt\n[产物] sub/b.txt";
assert.deepStrictEqual(Array.from(ui.artifactPaths(resultText)),
  ["notes/out.txt", "sub/b.txt"]);
assert.strictEqual(ui.createdPath({ function: { name: "custom_writer" } }, resultText),
  "notes/out.txt");
assert.strictEqual(ui.createdPath(
  { function: { name: "write_file" } }, "已写入 /tmp/a.txt（1 行，3 字节）"), "/tmp/a.txt");
const customTrace = ui.traceLabel(
  { function: { name: "custom_writer", arguments: JSON.stringify({ path: "notes/out.txt" }) } },
  resultText);
assert.strictEqual(customTrace.name, "custom_writer");
assert.ok(customTrace.meta.indexOf("2 个产物") >= 0, customTrace.meta);
assert.strictEqual(ui.createdPath({ function: { name: "custom_writer" } }, "no artifacts"), null);

console.log("custom tools P0 Node 测试：全部通过");
