// agent-client.js 的纯解析测试：node + vm，不碰 DOM、不联网。
// 重点是把同一段 SSE 按 1/3/7/64 字节切开，结果必须一致——和上游解析那份测试同一个道理。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = path.join(__dirname, "..", "..", "web", "assets", "chat", "agent-client.js");
const sandbox = { window: {}, TextDecoder: TextDecoder, TextEncoder: TextEncoder, setTimeout: setTimeout };
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(src, "utf8"), sandbox, { filename: "agent-client.js" });
const A = sandbox.window;

let passed = 0;
function ok(cond, message) {
  assert.ok(cond, message);
  passed += 1;
}
function eq(actual, expected, message) {
  // 不能直接用 deepStrictEqual：对象来自 vm 沙箱，原型是沙箱里的 Object，
  // 与宿主的不是同一个，深度严格比较会因为原型不同而失败（看起来一模一样）。
  assert.strictEqual(JSON.stringify(actual), JSON.stringify(expected), message);
  passed += 1;
}

// ---- 单帧解析 ----
eq(A.parseAgentFrame("event: turn.started\ndata: {\"type\":\"turn.started\",\"proto\":1}"),
  { type: "turn.started", data: { type: "turn.started", proto: 1 } }, "标准帧");
eq(A.parseAgentFrame("data: {\"type\":\"usage\",\"prompt_tokens\":3}").type, "usage", "没有 event: 时退回 data.type");
eq(A.parseAgentFrame(""), null, "空帧");
eq(A.parseAgentFrame("   \n  "), null, "空白帧");
eq(A.parseAgentFrame("event: message.delta\ndata: 坏JSON"), { type: "message.delta", data: {} }, "坏 JSON 也不崩");

// ---- 一段完整的 SSE ----
const FRAMES = [
  "event: turn.started\ndata: {\"type\":\"turn.started\",\"turn_id\":\"t1\"}\n\n",
  "event: message.delta\ndata: {\"type\":\"message.delta\",\"channel\":\"reasoning\",\"text\":\"想\"}\n\n",
  "event: message.delta\ndata: {\"type\":\"message.delta\",\"channel\":\"content\",\"text\":\"你\"}\n\n",
  "event: message.delta\ndata: {\"type\":\"message.delta\",\"channel\":\"content\",\"text\":\"好\"}\n\n",
  "event: turn.finished\ndata: {\"type\":\"turn.finished\",\"finish_reason\":\"stop\"}\n\n",
].join("");

function collect(chunks) {
  const events = [];
  const reader = A.createAgentStreamReader((ev) => events.push(ev));
  for (const chunk of chunks) reader.push(chunk);
  reader.close();
  return events;
}

const whole = collect([FRAMES]);
eq(whole.map((e) => e.type),
  ["turn.started", "message.delta", "message.delta", "message.delta", "turn.finished"], "整块喂");
eq(whole.filter((e) => e.data.channel === "content").map((e) => e.data.text), ["你", "好"], "正文增量");

for (const size of [1, 3, 7, 64]) {
  const chunks = [];
  for (let i = 0; i < FRAMES.length; i += size) chunks.push(FRAMES.slice(i, i + size));
  const got = collect(chunks);
  eq(got, whole, "按 " + size + " 字节切块结果必须一致");
}

// ---- 半帧不该被提前派发 ----
{
  const events = [];
  const reader = A.createAgentStreamReader((ev) => events.push(ev));
  reader.push("event: turn.started\ndata: {\"type\":\"turn.started\"}");
  eq(events.length, 0, "没有空行结尾时不能派发");
  assert.ok(reader.pending().length > 0, "半帧应该留在缓冲里");
  passed += 1;
  reader.push("\n\n");
  eq(events.length, 1, "补齐空行后派发");
}

// ---- 请求体：附件只传 id ----
(async () => {
  const sent = [];
  const fakeBody = { getReader: () => ({ read: async () => ({ done: true }) }) };
  sandbox.fetch = async (url, init) => {
    sent.push({ url, body: JSON.parse(init.body) });
    return { ok: true, status: 200, body: fakeBody, json: async () => ({}) };
  };
  await A.streamAgentTurn({ conv: "c1", prompt: "看图", attachments: ["abc", "def"] });
  eq(sent[0].url, "/api/agent/stream", "打的是事件流端点");
  eq(sent[0].body, { conv: "c1", prompt: "看图", attachments: ["abc", "def"] }, "附件只传 id");

  sent.length = 0;
  await A.streamAgentTurn({ conv: "c1", prompt: "纯文本" });
  ok(!("attachments" in sent[0].body), "没有附件时不要带这个字段");

  // ---- 阶段 4：开关已退役，客户端不再有 serverAgentEnabled ----
  eq(typeof A.serverAgentEnabled, "undefined", "开关函数应该已经删掉");
  const coreSrc = require("fs").readFileSync(
    require("path").join(__dirname, "..", "..", "web", "assets", "chat", "core.js"), "utf8");
  ok(!/serverAgent/.test(coreSrc), "设置里不该再出现 serverAgent");

  // ---- attach 请求：只带会话、回合 id 与已收到事件数 ----
  const readDone = { getReader: () => ({ read: async () => ({ done: true }) }) };
  sent.length = 0;
  sandbox.fetch = async (url, init) => {
    sent.push({ url, body: JSON.parse(init.body) });
    return { ok: true, status: 200, body: readDone, json: async () => ({}) };
  };
  await A.streamAgentTurn({ conv: "c1", attach: "t_abc", since: 5 });
  eq(sent[0].url, "/api/agent/attach", "重连打 attach 端点");
  eq(sent[0].body, { conv: "c1", turn_id: "t_abc", since: 5 }, "游标与回合 id 传给服务端");

  // ---- followAgentTurn：连接意外结束，不带终止事件时按已收事件数续订阅 ----
  const encoder = new TextEncoder();
  const sse = (type, data) => "event: " + type + "\ndata: " + JSON.stringify(data) + "\n\n";
  const part = [
    sse("turn.started", { type: "turn.started", turn_id: "t_live", conv: "c1" }),
    sse("message.delta", { type: "message.delta", channel: "reasoning", text: "想" }),
    sse("message.delta", { type: "message.delta", channel: "content", text: "你" }),
  ].join("");
  const tail = [
    sse("message.delta", { type: "message.delta", channel: "content", text: "好" }),
    sse("turn.finished", { type: "turn.finished", turn_id: "t_live", finish_reason: "stop", message: {} }),
  ].join("");
  function chunksResponse(text) {
    const chunks = [encoder.encode(text)];
    let i = 0;
    return { ok: true, status: 200, body: { getReader: () => ({ read: async () =>
      i < chunks.length ? { done: false, value: chunks[i++] } : { done: true } }) } };
  }
  sent.length = 0;
  sandbox.fetch = async (url, init) => {
    sent.push({ url, body: JSON.parse(init.body) });
    return chunksResponse(sent.length === 1 ? part : tail);
  };
  const followed = [];
  await A.streamAgentTurn({ conv: "c1", prompt: "hi", follow: true,
    onEvent: (ev) => followed.push([ev.type, ev.data.text || ""]) });
  eq(sent[0].url, "/api/agent/stream", "首连启动新回合");
  eq(sent[1].url, "/api/agent/attach", "意外断流后续订 attach");
  eq(sent[1].body, { conv: "c1", turn_id: "t_live", since: 3 }, "从已收 3 个事件之后续订");
  eq(followed.map((x) => x[0]), ["turn.started", "message.delta", "message.delta",
    "message.delta", "turn.finished"], "续订不重放已收到的事件");
  eq(followed.filter((x) => x[0] === "message.delta").map((x) => x[1]).join(""), "想你好",
    "续订前后正文连续");

  // 汇总必须放在异步块里：否则会在 await 之前打印，数字是错的
  if (process.exitCode) {
    console.error("\n有断言失败（通过 " + passed + " 项）");
  } else {
    console.log("agent-client.js: " + passed + " 项断言全部通过");
  }
})();
