// agent-render.js 的事件→动作映射测试（node + vm，不碰 DOM）。
// 只测纯函数 planAgentEvent：它决定了"哪种事件产生什么渲染动作"，
// DOM 应用层（agentSend）靠浏览器冒烟验证，node 里只保证模块能加载、导出齐全。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = path.join(__dirname, "..", "..", "web", "assets", "chat", "agent-render.js");
const sandbox = { window: {}, document: { createElement: () => ({}) } };
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(src, "utf8"), sandbox, { filename: "agent-render.js" });
const R = sandbox.window;

let passed = 0;
function ok(cond, message) {
  assert.ok(cond, message);
  passed += 1;
}
function eq(actual, expected, message) {
  // vm 沙箱里的对象原型与宿主不同，deepStrictEqual 会误判；比 JSON 更稳
  assert.strictEqual(JSON.stringify(actual), JSON.stringify(expected), message);
  passed += 1;
}

// ---- 导出齐全 ----
ok(typeof R.planAgentEvent === "function", "planAgentEvent 已导出");
ok(typeof R.agentSend === "function", "agentSend 已导出");

// ---- 正文 / 思考 ----
const st = { answer: "", reasoning: "", tools: {} };
eq(R.planAgentEvent({ type: "message.delta", data: { channel: "content", text: "你" } }, st),
  [{ kind: "content", text: "你" }], "正文增量");
R.planAgentEvent({ type: "message.delta", data: { channel: "content", text: "好" } }, st);
eq(st.answer, "你好", "正文累加");
eq(R.planAgentEvent({ type: "message.delta", data: { channel: "reasoning", text: "想" } }, st),
  [{ kind: "reasoning", text: "想" }], "思考增量");
eq(st.reasoning, "想", "思考累加");
eq(R.planAgentEvent({ type: "message.delta", data: { channel: "content", text: "" } }, st),
  [], "空增量不产生动作");

// ---- 工具配对 ----
const st2 = { answer: "", reasoning: "", tools: {} };
eq(R.planAgentEvent({ type: "tool.call",
  data: { call_id: "c1", name: "read", arguments: { path: "a.md" } } }, st2),
  [{ kind: "toolCall", callId: "c1", name: "read" }], "tool.call");
eq(R.planAgentEvent({ type: "tool.result",
  data: { call_id: "c1", ok: true, output: "内容", truncated: false } }, st2),
  [{ kind: "toolResult", callId: "c1", name: "read", arguments: { path: "a.md" },
     ok: true, output: "内容", truncated: false }], "tool.result 带上 call 的 name/参数");

// 没有 call 的孤立 result 也不能抛
eq(R.planAgentEvent({ type: "tool.result", data: { call_id: "ghost", ok: false, output: "x" } }, st2),
  [{ kind: "toolResult", callId: "ghost", name: "", arguments: {}, ok: false, output: "x",
     truncated: false }], "孤立 result 不崩");

// ---- usage / error / finished ----
eq(R.planAgentEvent({ type: "usage",
  data: { prompt_tokens: 3, completion_tokens: 2, type: "usage" } }, st),
  [{ kind: "usage", prompt: 3, completion: 2 }], "usage");
eq(R.planAgentEvent({ type: "error",
  data: { code: "upstream_http", message: "boom", error_id: "e_1" } }, st),
  [{ kind: "error", code: "upstream_http", message: "boom", errorId: "e_1" }], "error");
eq(R.planAgentEvent({ type: "turn.finished",
  data: { finish_reason: "abort", message: { content: "半", interrupted: true } } }, st),
  [{ kind: "finished", finishReason: "abort", message: { content: "半", interrupted: true } }],
  "turn.finished");

// ---- 未知事件 / 空事件 ----
eq(R.planAgentEvent({ type: "turn.started", data: {} }, st), [], "turn.started 不产生渲染动作");
eq(R.planAgentEvent(null, st), [], "空事件");
eq(R.planAgentEvent({ type: "weird" }, st), [], "未知类型");

// ---- 没有传 st 时自己建一个 ----
const ev = R.planAgentEvent({ type: "message.delta", data: { channel: "content", text: "x" } });
eq(ev, [{ kind: "content", text: "x" }], "不传 st 也能用");

// ---- 接线守卫：tools.js 里确实有让位分支 ----
const toolsSrc = fs.readFileSync(
  path.join(__dirname, "..", "..", "web", "assets", "chat", "tools.js"), "utf8");
ok(toolsSrc.includes("window.agentSend"), "tools.js 的 send() 里有 agentSend 分支");
ok(toolsSrc.includes("if (handled !== null) return handled;"), "分支会把处理权交回老路径");
const clientSrc = fs.readFileSync(
  path.join(__dirname, "..", "..", "web", "assets", "chat", "agent-client.js"), "utf8");
ok(clientSrc.includes("/api/agent/stream"), "客户端打的是 /api/agent/stream");

if (process.exitCode) {
  console.error("\n有断言失败（通过 " + passed + " 项）");
} else {
  console.log("agent-render.js: " + passed + " 项断言全部通过");
}
