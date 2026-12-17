// stream_concurrency.test.cjs —— 会话级流表与并发准入规则（纯 node，不碰 DOM）。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const sandbox = {
  window: {},
  document: { getElementById: () => null, addEventListener() {}, querySelectorAll: () => [] },
  navigator: { userAgent: "Mozilla/5.0" },
};
sandbox.window = sandbox;
// 测试里替换 {n} 占位符，和真实 I18N.t 一样（断言消息能带出槽位数）
sandbox.I18N = {
  t: (x, p) => (p ? String(x).replace(/\{(\w+)\}/g, (m, k) =>
    (p[k] !== undefined && p[k] !== null) ? String(p[k]) : m) : String(x)),
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(ROOT, "web/assets/chat/core.js"), "utf8"),
  sandbox, { filename: "core.js" });
const w = sandbox;

const conv = (id, model) => ({ id, model, title: id, messages: [], queue: [] });
w.state = {
  workspaces: [{ id: "w1", name: "w", folder: "", convs: [conv("A", "a"), conv("B", "b"), conv("C", "a")] }],
  activeWs: "w1", activeConv: "A",
};
w.conv = () => w.state.workspaces[0].convs.find((c) => c.id === w.state.activeConv);
w.loadedIds = new Set(["a"]);
w.poolCfg = { enabled: false, models: [], instances: {} };
w.modelCatalog = [{ id: "a", role: "base", parallel: 1 }, { id: "b", role: "aux", parallel: 1 }];
w.modelId = "a";

const a = w.registerStream("A", { model: "a", ctrl: { abort() {} }, follow: true });
assert.ok(w.convBusy("A"), "注册后 A 在流式输出");
assert.strictEqual(w.activeConvBusy(), true);
assert.strictEqual(w.anyStreaming(), true);
assert.strictEqual(w.busy, true);
assert.strictEqual(w.canStartTurn("A").reason, "busy", "同一会话不能并发第二轮");
assert.strictEqual(w.canStartTurn("B").reason, "single-model", "单模型且选了未加载的模型 → 按单模型拦截");

// ---- 多模型并行（原有逻辑）----
w.loadedIds = new Set(["a", "b"]);
w.poolCfg = {
  enabled: true,
  models: ["base", "aux"],
  instances: { base: { running: true, port: 8081 }, aux: { running: true, port: 8082 } },
};
assert.strictEqual(w.canStartTurn("B").ok, true, "多模型且选了另一个已加载模型 → 允许并发");
w.state.workspaces[0].convs[1].model = "a";
assert.strictEqual(w.canStartTurn("B").reason, "model-full", "默认并发槽 1 时，同模型另一个会话仍被拦截");
assert.ok(w.canStartTurn("B").message.includes("另一个会话"), "单槽提示保留旧文案");
w.state.workspaces[0].convs[1].model = "c";
assert.strictEqual(w.canStartTurn("B").reason, "not-loaded", "未加载模型不能并发");
w.state.workspaces[0].convs[1].model = "b";
w.poolCfg.instances.aux.running = false;
assert.strictEqual(w.canStartTurn("B").reason, "single-model", "只剩一个常驻实例时按单模型拦截");

// ---- 并发槽（parallel）> 1：同一个模型允许另一个会话同时回答 ----
w.poolCfg = { enabled: false, models: [], instances: {} };
w.loadedIds = new Set(["a"]);
w.modelCatalog[0].parallel = 2;
w.state.workspaces[0].convs[1].model = "a";
const allowed = w.canStartTurn("B");
assert.strictEqual(allowed.ok, true, "单模型但并行槽=2、只有 A 在回答 → B 可同时用同一模型");
assert.strictEqual(allowed.model, "a");

const b = w.registerStream("B", { model: "a", ctrl: { abort() {} }, follow: true });
assert.ok(w.convBusy("B"), "B 也进入回答");
assert.strictEqual(w.canStartTurn("C").reason, "model-full", "两个会话占满 2 个槽 → 第三个会话被拦截");
assert.ok(w.canStartTurn("C").message.includes("2 个会话"), "满槽提示带出并发槽数");

w.modelCatalog[0].parallel = 1;
assert.strictEqual(w.canStartTurn("C").reason, "model-full", "并发槽改回 1 后同模型仍只能一个会话");
w.modelCatalog[0].parallel = 3;
assert.strictEqual(w.canStartTurn("C").ok, true, "并发槽=3 且 2 个会话在回答 → 第三个同模型会话允许");

w.unregisterStream("B", b.ctrl);
assert.strictEqual(w.convBusy("B"), false);
w.unregisterStream("A", a.ctrl);
assert.strictEqual(w.convBusy("A"), false);
assert.strictEqual(w.anyStreaming(), false);
assert.strictEqual(w.busy, false);
assert.strictEqual(w.modelParallel("a"), 3);
assert.strictEqual(w.modelParallel("unknown"), 1);
console.log("stream_concurrency: 23 项断言全部通过");
