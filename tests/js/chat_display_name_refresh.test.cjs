// chat_display_name_refresh.test.cjs —— 控制台改「显示名」后，已打开的对话页要同步名字
//
// 气泡上方头像旁的名字行（addRow 的 .name）用 nameFor() 现算，依赖
// cfgNames / modelCatalog.label；模型下拉显示模型 id，不读 display_name / cfgNames。
// 之前 loadPanelDefaults() 只更新了变量，已画好的 DOM 仍是旧名（要整页刷新才变）。
// 这里用 vm 加载真实 settings.js，验证只有名字真的变了才重绘气泡名与侧栏状态标题，
// 且不重建模型下拉；首轮/未变时不额外重绘。
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const SETTINGS = path.join(ROOT, "web", "assets", "chat", "settings.js");

function makeModel(displayName, label) {
  return {
    alias: "m1", label: label || "Model One Long Name", display_name: displayName || "",
    role: "m1", exists: true, empty: false, max_tokens: 4096,
    trust: "standard", trust_ask: "kind", trust_limits: {}, avatar: "",
  };
}

let response = { models: { m1: makeModel("", "Model One Long Name") }, server: {}, pool: {}, chat: {} };
const calls = { renderChat: 0, renderSideStatus: 0, connect: 0, lastRenderOpts: null };

const sandbox = { console };
sandbox.window = sandbox;
Object.assign(sandbox, {
  $: () => null,
  apiGet: async () => JSON.parse(JSON.stringify(response)),
  I18N: { t: (k) => k },
  conv: () => ({ trustAsked: [] }),
  state: { settings: {} },
  save: () => {},
  updatePermChip: () => {},
  renderChat: (opts) => { calls.renderChat += 1; calls.lastRenderOpts = opts || null; },
  renderSideStatus: () => { calls.renderSideStatus += 1; },
  connect: async () => { calls.connect += 1; },
});
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(SETTINGS, "utf8"), sandbox, { filename: "settings.js" });

const resetCalls = () => {
  calls.renderChat = 0; calls.renderSideStatus = 0; calls.connect = 0; calls.lastRenderOpts = null;
};

(async () => {
  let passed = 0;
  const failures = [];
  async function test(name, fn) {
    try { await fn(); passed += 1; }
    catch (e) { failures.push(name + ": " + (e.stack || e.message)); }
  }

  await test("首轮加载只记录名字，不应额外触发重绘", async () => {
    resetCalls();
    await sandbox.loadPanelDefaults();
    assert.strictEqual(sandbox.modelCatalog[0].label, "Model One Long Name");
    assert.strictEqual(Object.keys(sandbox.cfgNames).length, 0);
    assert.deepStrictEqual(calls, { renderChat: 0, renderSideStatus: 0, connect: 0, lastRenderOpts: null });
  });

  await test("名字没变时不重绘 DOM", async () => {
    resetCalls();
    await sandbox.loadPanelDefaults();
    await sandbox.loadPanelDefaults();
    assert.strictEqual(calls.renderChat + calls.renderSideStatus + calls.connect, 0);
  });

  await test("显示名改了：气泡名要重绘（noScroll）+ 侧栏标题刷新，不重建模型下拉", async () => {
    response = { models: { m1: makeModel("Qwen", "Model One Long Name") }, server: {}, pool: {}, chat: {} };
    resetCalls();
    await sandbox.loadPanelDefaults();
    assert.strictEqual(sandbox.cfgNames.m1, "Qwen");
    assert.strictEqual(sandbox.modelCatalog[0].label, "Model One Long Name",
                       "modelCatalog.label 保持真实模型名；显示名只在 cfgNames 里");
    assert.strictEqual(calls.renderChat, 1, "应调用 renderChat 以刷新气泡名字行");
    assert.strictEqual(calls.lastRenderOpts && calls.lastRenderOpts.noScroll, true, "重绘不应把正在看的滚动位置拉到底");
    assert.strictEqual(calls.renderSideStatus, 1);
    assert.strictEqual(calls.connect, 0, "模型下拉显示模型 id，显示名变化不应重建下拉");
  });

  await test("同样的显示名轮询多次：不再重绘", async () => {
    resetCalls();
    await sandbox.loadPanelDefaults();
    await sandbox.loadPanelDefaults();
    assert.strictEqual(calls.renderChat + calls.renderSideStatus + calls.connect, 0);
  });

  await test("清空显示名（回默认 label）：也触发重绘并回落 label", async () => {
    response = { models: { m1: makeModel("", "Model One Long Name") }, server: {}, pool: {}, chat: {} };
    resetCalls();
    await sandbox.loadPanelDefaults();
    assert.strictEqual(Object.keys(sandbox.cfgNames).length, 0);
    assert.strictEqual(sandbox.modelCatalog[0].label, "Model One Long Name");
    assert.strictEqual(calls.renderChat, 1);
  });

  await test("只改模型卡 label（无 display_name）同样影响气泡回落名并触发重绘", async () => {
    response = { models: { m1: makeModel("", "Renamed Card Label") }, server: {}, pool: {}, chat: {} };
    resetCalls();
    await sandbox.loadPanelDefaults();
    assert.strictEqual(sandbox.modelCatalog[0].label, "Renamed Card Label");
    assert.strictEqual(calls.renderChat, 1);
  });

  await test("只是 trust 等非名字字段变化：不触发名字重绘", async () => {
    const m = makeModel("", "Renamed Card Label");
    m.trust = "lenient"; m.trust_ask = "risk";
    response = { models: { m1: m }, server: {}, pool: {}, chat: {} };
    resetCalls();
    await sandbox.loadPanelDefaults();
    assert.strictEqual(calls.renderChat + calls.renderSideStatus + calls.connect, 0);
  });

  if (failures.length) {
    console.error(failures.join("\n"));
    process.exitCode = 1;
  } else {
    console.log(passed + " passed");
  }
})();
