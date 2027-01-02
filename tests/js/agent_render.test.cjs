// agent-render.js 的事件→动作映射测试（node + vm，不碰 DOM）。
// 只测纯函数 planAgentEvent：它决定了"哪种事件产生什么渲染动作"，
// DOM 应用层（agentSend）靠浏览器冒烟验证，node 里只保证模块能加载、导出齐全。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = path.join(__dirname, "..", "..", "web", "assets", "chat", "agent-render.js");
const v2src = path.join(__dirname, "..", "..", "web", "assets", "chat", "agent-events-v2.js");
const sandbox = { window: {}, document: { createElement: () => ({}) } };
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(v2src, "utf8"), sandbox, { filename: "agent-events-v2.js" });
vm.runInContext(fs.readFileSync(src, "utf8"), sandbox, { filename: "agent-render.js" });
const R = sandbox.window;
// 加载等待状态/事件动态文案模块（纯函数可测；I18N 用最小插值桩）
sandbox.I18N = { t: (key, vars) => String(key).replace(/\{(\w+)\}/g, (m, k) =>
  (vars && k in vars ? String(vars[k]) : m)) };
vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "..", "web", "assets", "chat", "agent-status.js"), "utf8"),
  sandbox, { filename: "agent-status.js" });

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
ok(typeof R.planAgentEventV2 === "function", "agent-events-v2.js 映射已挂到 window");
ok(typeof R.applyAgentEventAction === "function", "v2 渲染动作应用已挂到 window");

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
// ---- worker 审批归属：只有信封 agent_id 非 root 时才带 agentId，root/缺省形状不变 ----
eq(R.planAgentEvent({ type: "tool.approval", data: {
  call_id: "worker_1:r1:w1", name: "read_file", arguments: { path: "a.md" },
  ticket: "tk-w", reason: "越出工作区", risks: ["高风险"], expires_in: 120,
  agent_id: "worker_1",
} }, st),
  [{ kind: "approval", callId: "worker_1:r1:w1", name: "read_file",
     arguments: { path: "a.md" }, ticket: "tk-w", reason: "越出工作区",
     risks: ["高风险"], expiresIn: 120, agentId: "worker_1" }], "worker 审批归属");
eq(R.planAgentEvent({ type: "tool.approval", data: {
  call_id: "c3", name: "write", agent_id: "root",
} }, st),
  [{ kind: "approval", callId: "c3", name: "write", arguments: {}, ticket: "",
     reason: "", risks: [], expiresIn: 0 }], "root 审批不带 agentId");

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
eq(R.planAgentEvent({ type: "guard.stop", data: { text: "连续无进展", reason: "repeat" } }, st),
  [{ kind: "notice", stop: true, text: "连续无进展" }], "guard.stop → notice");
eq(R.planAgentEvent({ type: "budget.exhausted", data: { reason: "tokens" } }, st),
  [{ kind: "notice", stop: true, text: "tokens" }], "budget.exhausted → notice");
eq(R.planAgentEvent({ type: "guard.warning", data: { text: "换策略" } }, st),
  [{ kind: "notice", stop: false, text: "换策略" }], "guard.warning → notice");
eq(R.planAgentEvent({ type: "budget.updated", data: { text: "预算已用 10" } }, st),
  [{ kind: "notice", stop: false, text: "预算已用 10" }], "budget.updated → notice");

// ---- v2 model.usage：逐轮累计（旧 usage 仍是最终轮语义，不写进累计） ----
{
  const s = { answer: "", reasoning: "", tools: {} };
  const first = R.planAgentEvent({ type: "model.usage", data: {
    round: 1, prompt_tokens: 10, completion_tokens: 5, cached_tokens: 3,
    reasoning_tokens: 1, prompt_ms: 12.5, predicted_per_second: 40, agent_id: "root",
  } }, s)[0];
  ok(first.kind === "modelUsage" && first.round === 1 && first.prompt === 10 &&
    first.completion === 5 && first.cached === 3 && first.reasoning === 1 &&
    first.promptMs === 12.5 && first.predictedPerSecond === 40, "model.usage 单轮字段");
  const second = R.planAgentEvent({ type: "model.usage", data: {
    round: 2, prompt_tokens: 20, completion_tokens: 8, cached_tokens: 8,
    reasoning_tokens: 2,
  } }, s)[0];
  ok(second.round === 2 && second.totals.rounds === 2, "model.usage 轮数累计");
  eq(second.totals, { prompt: 30, completion: 13, cached: 11, reasoning: 3,
    peakPrompt: 20, rounds: 2 }, "model.usage 累计 prompt/completion/cached/峰值");
  eq(R.planAgentEvent({ type: "usage", data: { prompt_tokens: 3, completion_tokens: 2 } }, s),
    [{ kind: "usage", prompt: 3, completion: 2 }], "旧 usage 保持原动作形状");
  ok(s.usage.prompt === 30 && s.usage.completion === 13,
    "旧 usage 不会覆盖/污染 model.usage 累计");
  const clamp = R.planAgentEvent({ type: "model.usage", data: {
    prompt_tokens: 4, completion_tokens: 1, cached_tokens: 99,
  } }, { answer: "", reasoning: "", tools: {} })[0];
  ok(clamp.cached === 4, "cached_tokens 不超过当轮 prompt");
}

// ---- v2 tool.state：可见等待状态；不破坏 call_id 配对 ----
{
  const s = { answer: "", reasoning: "", tools: {} };
  R.planAgentEvent({ type: "tool.call", data: { call_id: "c1", name: "read", arguments: { path: "a.md" } } }, s);
  const wait = R.planAgentEvent({ type: "tool.state", data: {
    call_id: "c1", state: "waiting_resource", reason: "capacity", resource: "gpu",
    position: 2, agent_id: "worker-1",
  } }, s)[0];
  ok(wait.kind === "toolState" && wait.callId === "c1" && wait.name === "read" &&
    wait.state === "waiting_resource" && wait.resource === "gpu" && wait.position === 2 &&
    wait.agentId === "worker-1", "tool.state → toolState（带归属/资源/位置）");
  for (const state of ["queued", "running", "waiting_approval", "waiting_user", "cancelled"]) {
    const act = R.planAgentEvent({ type: "tool.state", data: { call_id: "c1", state: state } }, s)[0];
    ok(act && act.kind === "toolState" && act.state === state, "tool.state " + state);
  }
  eq(R.planAgentEvent({ type: "tool.state", data: { call_id: "c1", state: "future_state" } }, s),
    [], "未知 tool.state 忽略");
  eq(R.planAgentEvent({ type: "tool.result", data: { call_id: "c1", ok: true, output: "x" } }, s),
    [{ kind: "toolResult", callId: "c1", name: "read", arguments: { path: "a.md" },
       ok: true, output: "x", truncated: false }], "tool.state 不破坏 call_id 配对");
}

// ---- v2 resource / plan / agent：结构化动作 + 可读 notice ----
{
  const s = { answer: "", reasoning: "", tools: {} };
  R.planAgentEvent({ type: "tool.call", data: { call_id: "c2", name: "shell", arguments: {} } }, s);
  const rq = R.planAgentEvent({ type: "resource.queued", data: {
    request_id: "r1", resource: "gpu", key: "pool-a", reason: "capacity",
    position: 3, tool_call_id: "c2", priority: 2, agent_id: "root",
  } }, s)[0];
  ok(rq.kind === "resource" && rq.phase === "queued" && rq.requestId === "r1" &&
    rq.resource === "gpu" && rq.key === "pool-a" && rq.position === 3 &&
    rq.name === "shell" && rq.priority === 2, "resource.queued 字段（等待池/位置/归属）");
  const rg = R.planAgentEvent({ type: "resource.granted", data: {
    request_id: "r1", resource: "gpu", key: "pool-a", wait_ms: 120,
    tool_call_id: "c2", lease: "L1",
  } }, s)[0];
  ok(rg.kind === "resource" && rg.phase === "granted" && rg.waitMs === 120 &&
    rg.lease === "L1" && rg.name === "shell", "resource.granted 字段");
  const pc = R.planAgentEvent({ type: "plan.created", data: {
    plan_id: "p1", revision: 1, goal: "整理文档", status: "ready",
    steps: [{ id: "s1", title: "先读文件", status: "pending" }],
  } }, s)[0];
  ok(pc.kind === "plan" && pc.phase === "created" && pc.planId === "p1" &&
    pc.goal === "整理文档" && pc.steps.length === 1, "plan.created");
  const pu = R.planAgentEvent({ type: "plan.updated", data: {
    plan_id: "p1", revision: 2, goal: "整理文档（修订）", status: "executing",
    steps: [{ id: "s1", title: "先读文件", status: "running" }],
  } }, s)[0];
  ok(pu.kind === "plan" && pu.phase === "updated" && pu.revision === 2 &&
    pu.steps[0].status === "running", "plan.updated");
  const ps = R.planAgentEvent({ type: "plan.step_updated", data: {
    plan_id: "p1", step_id: "s1", status: "done", revision: 2, note: "已读完",
  } }, s)[0];
  ok(ps.kind === "plan" && ps.phase === "step" && ps.stepId === "s1" &&
    ps.status === "done" && ps.title === "先读文件" && ps.note === "已读完",
    "plan.step_updated 带步骤标题/备注");
  ok(s.plans.p1.steps[0].status === "done", "plan 状态在 st 中累积");
  const as = R.planAgentEvent({ type: "agent.spawned", data: {
    agent: "w1", parent: "root", role: "worker", task: "读文档", model: "m",
    tools: ["read"], agent_id: "root",
  } }, s)[0];
  ok(as.kind === "agent" && as.phase === "spawned" && as.agent === "w1" &&
    as.ownerAgent === "root" && as.role === "worker" && as.task === "读文档",
    "agent.spawned");
  const ast = R.planAgentEvent({ type: "agent.state", data: {
    agent: "w1", state: "running", step: "s1", agent_id: "w1",
  } }, s)[0];
  ok(ast.kind === "agent" && ast.phase === "state" && ast.state === "running" &&
    ast.step === "s1" && ast.ownerAgent === "w1", "agent.state");
  const af = R.planAgentEvent({ type: "agent.finished", data: {
    agent: "w1", state: "done", summary: "读完", usage: { prompt_tokens: 1 },
    agent_id: "w1",
  } }, s)[0];
  ok(af.kind === "agent" && af.phase === "finished" && af.state === "done" &&
    af.summary === "读完" && af.usage.prompt_tokens === 1, "agent.finished");
  ok(s.agents.w1.state === "done", "agent 状态在 st 中累积");
  ok(R.agentEventNotice(rq).indexOf("gpu/pool-a") >= 0 &&
    R.agentEventNotice(rq).indexOf("#3") >= 0 && R.agentEventNotice(rq).indexOf("shell") >= 0,
    "resource.queued notice 可读（池/位置/归属）");
  ok(R.agentEventNotice(rg).indexOf("120 ms") >= 0, "resource.granted notice 带等待耗时");
  ok(R.agentEventNotice(pc).indexOf("整理文档") >= 0 && R.agentEventNotice(pc).indexOf("1") >= 0,
    "plan notice 可读");
  ok(R.agentEventNotice(ps).indexOf("先读文件") >= 0 && R.agentEventNotice(ps).indexOf("done") >= 0,
    "plan.step_updated notice 可读");
  ok(R.agentEventNotice(as).indexOf("w1") >= 0 && R.agentEventNotice(as).indexOf("worker") >= 0,
    "agent.spawned notice 可读");
  ok(R.agentEventNotice(ast).indexOf("w1") >= 0 && R.agentEventNotice(ast).indexOf("running") >= 0,
    "agent.state notice 可读");
  ok(R.agentEventNotice(af).indexOf("读完") >= 0, "agent.finished notice 可读");
  ok(R.agentEventNotice({ kind: "weird" }) === "", "未知动作不产生 notice");
}

// ---- v2 turn.finished：累计用量 / 终止摘要透传；旧形状保持不变 ----
{
  const s = { answer: "", reasoning: "", tools: {} };
  const fin = R.planAgentEvent({ type: "turn.finished", data: {
    finish_reason: "guard_stop", message: { meta: { p: 1, c: 2 } },
    usage_total: { prompt_tokens: 30, completion_tokens: 13, total_tokens: 43,
      cached_tokens: 11, reasoning_tokens: 3, peak_prompt_tokens: 20, rounds: 2 },
    terminated_by: { kind: "guard_stop", reason: "repeat", scope: "turn" },
    guard: { action: "stop" }, budget: { used: {}, limits: {} },
  } }, s)[0];
  ok(fin.kind === "finished" && fin.finishReason === "guard_stop" &&
    fin.usageTotal.rounds === 2 && fin.usageTotal.peak_prompt_tokens === 20 &&
    fin.terminatedBy.kind === "guard_stop" && fin.guard && fin.budget,
    "turn.finished 透传 usage_total/terminated_by/guard/budget");
  const budget = R.planAgentEvent({ type: "turn.finished", data: {
    finish_reason: "budget_exhausted", message: {},
  } }, s)[0];
  ok(budget.finishReason === "budget_exhausted" && budget.kind === "finished" &&
    budget.usageTotal === undefined, "budget_exhausted 仍是正常收尾动作，缺字段不硬塞");
}

// ---- 工具等待状态文案（中英文词表里的键） ----
ok(R.turnPendingLabel("toolWaitingResource", "read · gpu").indexOf("等待资源") >= 0 &&
  R.turnPendingLabel("toolWaitingResource", "read · gpu").indexOf("gpu") >= 0,
  "等待资源状态可见");
ok(R.turnPendingLabel("toolWaitingApproval", "shell").indexOf("等待审批") >= 0,
  "等待审批状态可见");
ok(R.turnPendingLabel("toolWaitingUser", "ask_user").indexOf("操作者") >= 0,
  "等待操作者回复状态可见");
ok(R.turnPendingLabel("toolCancelled", "shell").indexOf("已取消") >= 0,
  "工具取消状态可见");
ok(R.turnPendingLabel("toolQueued", "shell").indexOf("排队") >= 0,
  "工具排队状态可见");
ok(R.turnPendingLabel("tool", "shell").indexOf("正在调用工具") >= 0,
  "运行中复用原有工具状态");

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
    "允许");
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
