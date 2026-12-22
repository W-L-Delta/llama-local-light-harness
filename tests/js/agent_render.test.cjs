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

// ---- 审批事件 ----
eq(R.planAgentEvent({ type: "tool.approval", data: {
  call_id: "c1", name: "write", arguments: { path: "a.md" },
  ticket: "tk-1", reason: "写文件", risks: ["高风险"], expires_in: 300,
} }, st),
  [{ kind: "approval", callId: "c1", name: "write", arguments: { path: "a.md" },
     ticket: "tk-1", reason: "写文件", risks: ["高风险"], expiresIn: 300 }], "tool.approval");
eq(R.planAgentEvent({ type: "tool.approval", data: { call_id: "c2", name: "shell" } }, st),
  [{ kind: "approval", callId: "c2", name: "shell", arguments: {}, ticket: "",
     reason: "", risks: [], expiresIn: 0 }], "approval 缺字段也不崩");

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

// ---- prompt.progress：prefill 进度动作（不改变正文/思考累积） ----
eq(R.planAgentEvent({ type: "prompt.progress", data: { type: "prompt.progress",
  total: 1000, cache: 200, processed: 650, time_ms: 123.5 } }, st),
  [{ kind: "prefill", total: 1000, cache: 200, processed: 650, timeMs: 123.5 }], "prompt.progress → prefill");
eq(R.planAgentEvent({ type: "prompt.progress", data: { total: 0, processed: 0 } }, st),
  [{ kind: "prefill", total: 0, cache: 0, processed: 0, timeMs: 0 }], "无/零值也保留动作，不产生 NaN");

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
ok(toolsSrc.includes("return window.agentSend(opts);"), "send() 是 agentSend 的委托");
ok(!toolsSrc.includes("streamRound"), "旧控制面已经删除");
const clientSrc = fs.readFileSync(
  path.join(__dirname, "..", "..", "web", "assets", "chat", "agent-client.js"), "utf8");
ok(clientSrc.includes("/api/agent/stream"), "客户端打的是 /api/agent/stream");

// ---- 旧控制面兜底计数已删除（DC-04）：不要再有 noteAgentFallback / __agentFallbacks ----
ok(R.noteAgentFallback === undefined, "noteAgentFallback 已删除");
ok(R.__agentFallbacks === undefined, "__agentFallbacks 计数已删除");
{
  const ar = fs.readFileSync(
    path.join(__dirname, "..", "..", "web", "assets", "chat", "agent-render.js"), "utf8");
  ok(!ar.includes("noteAgentFallback"), "agent-render.js 里不该再提旧控制面兜底");
  ok(!ar.includes("__agentFallbacks"), "agent-render.js 里不该再有 __agentFallbacks");
}

// ---- 审批回传（异步）：拿不到审批框时必须拒绝 ----
(async () => {
  const calls = [];
  R.approveTool = undefined;
  R.apiPost = async (url, body) => { calls.push([url, body]); return {}; };
  ok(await R.handleAgentApproval({ name: "write", arguments: {}, ticket: "tk" }) === false,
    "没有审批框时默认拒绝");
  eq(calls, [["/api/tools/confirm/decide",
              { ticket: "tk", allow: false, remember: false }]], "仍然把拒绝回传给服务端");

  R.approveTool = async () => ({ ok: true, remember: true });
  calls.length = 0;
  ok(await R.handleAgentApproval({ name: "write", arguments: {}, ticket: "tk2" }) === true,
    "用户允许");
  eq(calls, [["/api/tools/confirm/decide",
              { ticket: "tk2", allow: true, remember: true }]], "允许也回传");

  // SEC-03：handleAgentApproval 把 action 全量传给 approveTool（不能只传 {reason,risks}）
  let seen = null;
  R.approveTool = async (name, args, verdict) => { seen = [name, args, verdict]; return { ok: true }; };
  calls.length = 0;
  const fullAction = { kind: "approval", callId: "c9", name: "write_file",
    arguments: { path: '"D:\\\\outside\\\\x.txt"' }, ticket: "tk-full",
    reason: "越出工作区：D:\\\\outside\\\\x.txt", risks: ["关机 / 重启"], expiresIn: 300 };
  ok(await R.handleAgentApproval(fullAction) === true, "全量 action 审批允许");
  ok(seen && seen[0] === "write_file", "把工具名传给 approveTool");
  eq(seen[1], { path: '"D:\\\\outside\\\\x.txt"' }, "把参数传给 approveTool");
  eq(seen[2], fullAction, "action 全量透传（含 reason/risks/ticket/kind/callId）");
  ok(seen[2].reason === fullAction.reason && seen[2].risks === fullAction.risks,
    "reason/risks 原样透传（服务端 verdict 展示依据）");
  eq(calls, [["/api/tools/confirm/decide",
              { ticket: "tk-full", allow: true, remember: false }]], "决定仍回传服务端");

  // 弹框抛错 / 决定送不出去：都当拒绝，不能放行
  R.approveTool = async () => { throw new Error("boom"); };
  calls.length = 0;
  ok(await R.handleAgentApproval({ name: "write", arguments: {}, ticket: "tk3" }) === false,
    "弹框抛错按拒绝处理");

  R.approveTool = async () => ({ ok: true });
  R.apiPost = async () => { throw new Error("offline"); };
  ok(await R.handleAgentApproval({ name: "write", arguments: {}, ticket: "tk4" }) === true,
    "决定送不出去不影响本地返回值（服务端会超时拒绝）");

  if (process.exitCode) {
    console.error("\n有断言失败（通过 " + passed + " 项）");
  } else {
    console.log("agent-render.js: " + passed + " 项断言全部通过");
  }
})();
