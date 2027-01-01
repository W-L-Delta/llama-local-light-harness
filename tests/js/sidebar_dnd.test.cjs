// sidebar_dnd.test.cjs —— 侧栏工作区/会话拖拽排序（纯数组重排 + 状态接线）
// 真实浏览器里的 dragstart/dragover/drop 见 headless 验收；这里用 vm 跑真实模块，
// 锁定“移到目标前/后”的索引计算，以及排序后 save()+只重绘对应列表、不重绘聊天。
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const MODULE = path.join(ROOT, "web", "assets", "chat", "sidebar-dnd.js");

const state = {
  workspaces: [
    { id: "w1", convs: [{ id: "a" }, { id: "b" }, { id: "c" }] },
    { id: "w2", convs: [{ id: "d" }] },
    { id: "w3", convs: [{ id: "e" }] },
  ],
};
const calls = { save: 0, renderWs: 0, renderConvs: 0 };
const sandbox = {
  console,
  state,
  document: { querySelectorAll: () => [] },
  ws: () => state.workspaces[0],
  save: () => { calls.save += 1; },
  renderWs: () => { calls.renderWs += 1; },
  renderConvs: () => { calls.renderConvs += 1; },
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(MODULE, "utf8"), sandbox, { filename: "sidebar-dnd.js" });

let passed = 0;
const failures = [];
function test(name, fn) {
  try { fn(); passed += 1; } catch (e) { failures.push(name + ": " + (e.stack || e.message)); }
}
const ids = (items) => items.map((x) => x.id);
const resetConv = () => { state.workspaces[0].convs = [{ id: "a" }, { id: "b" }, { id: "c" }]; };
const resetWs = () => {
  state.workspaces = [
    { id: "w1", convs: [{ id: "a" }] }, { id: "w2", convs: [{ id: "d" }] }, { id: "w3", convs: [{ id: "e" }] },
  ];
};
const resetCalls = () => { calls.save = 0; calls.renderWs = 0; calls.renderConvs = 0; };

test("reorder 移到目标前", () => {
  const list = [{ id: "a" }, { id: "b" }, { id: "c" }, { id: "d" }];
  assert.strictEqual(sandbox.sidebarReorder(list, "d", "b", false), true);
  assert.deepStrictEqual(ids(list), ["a", "d", "b", "c"]);
});
test("reorder 移到目标后", () => {
  const list = [{ id: "a" }, { id: "b" }, { id: "c" }, { id: "d" }];
  assert.strictEqual(sandbox.sidebarReorder(list, "a", "c", true), true);
  assert.deepStrictEqual(ids(list), ["b", "c", "a", "d"]);
});
test("reorder 自己/不存在/非数组时不变", () => {
  const list = [{ id: "a" }, { id: "b" }];
  assert.strictEqual(sandbox.sidebarReorder(list, "a", "a", true), false);
  assert.strictEqual(sandbox.sidebarReorder(list, "zz", "a", false), false);
  assert.strictEqual(sandbox.sidebarReorder(list, "a", "zz", false), false);
  assert.strictEqual(sandbox.sidebarReorder(null, "a", "b", false), false);
  assert.deepStrictEqual(ids(list), ["a", "b"]);
});
test("会话排序：只改当前工作区 convs，save 并只重绘会话列表", () => {
  resetConv(); resetCalls();
  assert.strictEqual(sandbox.sidebarMoveItem("conv", "a", "c", true), true);
  assert.deepStrictEqual(ids(state.workspaces[0].convs), ["b", "c", "a"]);
  assert.deepStrictEqual(calls, { save: 1, renderWs: 0, renderConvs: 1 });
  assert.strictEqual(sandbox.sidebarMoveItem("conv", "a", "a", false), false);
  assert.deepStrictEqual(calls, { save: 1, renderWs: 0, renderConvs: 1 });
});
test("工作区排序：改 workspaces 顺序，save 并只重绘工作区列表", () => {
  resetWs(); resetCalls();
  assert.strictEqual(sandbox.sidebarMoveItem("ws", "w1", "w3", false), true);
  assert.deepStrictEqual(ids(state.workspaces), ["w2", "w1", "w3"]);
  assert.strictEqual(state.workspaces[1].id, "w1", "工作区的会话必须跟着工作区一起移动");
  assert.deepStrictEqual(calls, { save: 1, renderWs: 1, renderConvs: 0 });
});
test("导出接口齐全", () => {
  assert.strictEqual(typeof sandbox.sidebarBindDrag, "function");
  assert.strictEqual(typeof sandbox.sidebarJustDragged, "function");
  assert.strictEqual(typeof sandbox.sidebarMoveItem, "function");
  assert.strictEqual(sandbox.sidebarDragActive(), false);
});

if (failures.length) {
  console.error(failures.join("\n\n"));
  process.exitCode = 1;
} else {
  console.log("sidebar dnd: " + passed + " 项断言全部通过");
}
