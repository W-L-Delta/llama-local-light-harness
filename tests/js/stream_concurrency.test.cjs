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
sandbox.I18N = { t: (x) => x };
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(ROOT, "web/assets/chat/core.js"), "utf8"),
  sandbox, { filename: "core.js" });
const w = sandbox;

const conv = (id, model) => ({ id, model, title: id, messages: [], queue: [] });
w.state = {
  workspaces: [{ id: "w1", name: "w", folder: "", convs: [conv("A", "a"), conv("B", "b")] }],
  activeWs: "w1", activeConv: "A",
};
w.conv = () => w.state.workspaces[0].convs.find((c) => c.id === w.state.activeConv);
w.loadedIds = new Set(["a"]);
w.poolCfg = { enabled: false, models: [], instances: {} };
w.modelCatalog = [{ id: "a", role: "base" }, { id: "b", role: "aux" }];
w.modelId = "a";

const a = w.registerStream("A", { model: "a", ctrl: { abort() {} }, follow: true });
assert.ok(w.convBusy("A"), "注册后 A 在流式输出");
assert.strictEqual(w.activeConvBusy(), true);
assert.strictEqual(w.anyStreaming(), true);
assert.strictEqual(w.busy, true);
assert.strictEqual(w.canStartTurn("A").reason, "busy", "同一会话不能并发第二轮");
assert.strictEqual(w.canStartTurn("B").reason, "single-model", "单模型时其它会话发送被拦截");

w.loadedIds = new Set(["a", "b"]);
w.poolCfg = {
  enabled: true,
  models: ["base", "aux"],
  instances: { base: { running: true, port: 8081 }, aux: { running: true, port: 8082 } },
};
assert.strictEqual(w.canStartTurn("B").ok, true, "多模型且选了另一个已加载模型 → 允许并发");
w.state.workspaces[0].convs[1].model = "a";
assert.strictEqual(w.canStartTurn("B").reason, "same-model", "同模型不能并发");
w.state.workspaces[0].convs[1].model = "c";
assert.strictEqual(w.canStartTurn("B").reason, "not-loaded", "未加载模型不能并发");
w.state.workspaces[0].convs[1].model = "b";
w.poolCfg.instances.aux.running = false;
assert.strictEqual(w.canStartTurn("B").reason, "single-model", "只剩一个常驻实例时按单模型拦截");

w.unregisterStream("A", a.ctrl);
assert.strictEqual(w.convBusy("A"), false);
assert.strictEqual(w.anyStreaming(), false);
assert.strictEqual(w.busy, false);
console.log("stream_concurrency: 13 项断言全部通过");
