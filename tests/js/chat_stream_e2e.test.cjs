// 聊天链路 E2E（流解析层）：把一段真实形态的 SSE 按"任意断点"切开，
// 断言 reasoning/content/tool_calls/usage/finish 都能拼对。
const assert = require("assert"), fs = require("fs"), path = require("path"), vm = require("vm");
const code = fs.readFileSync(path.join(__dirname, "..", "..", "web", "assets", "chat", "pure.js"), "utf8");
const sb = { window: {} };
vm.createContext(sb); vm.runInContext(code, sb, { filename: "pure.js" });
const parse = sb.window.parseSseLine, merge = sb.window.mergeToolCalls;

const events = [
  { choices: [{ delta: { role: "assistant" } }] },
  { choices: [{ delta: { reasoning_content: "先想" } }] },
  { choices: [{ delta: { reasoning_content: "一下" } }] },
  { choices: [{ delta: { content: "答" } }] },
  { choices: [{ delta: { tool_calls: [{ index: 0, id: "c1", function: { name: "read", arguments: "{\"pa" } }] } }] },
  { choices: [{ delta: { tool_calls: [{ index: 0, function: { arguments: "th\":\"a\"}" } }] } }] },
  { choices: [{ delta: {}, finish_reason: "tool_calls" }], usage: { prompt_tokens: 5, completion_tokens: 9 } },
];
const stream = events.map((e) => "data: " + JSON.stringify(e) + "\n\n").join("") + "data: [DONE]\n\n";

function drive(parts) {
  let buf = "", reasoning = "", answer = "", finish = null, usage = null, calls = [];
  for (const part of parts) {
    buf += part;
    const lines = buf.split("\n");
    buf = lines.pop();
    for (const raw of lines) {
      const ev = parse(raw);
      if (!ev) continue;
      if (ev.usage) usage = ev.usage;
      if (ev.finish) finish = ev.finish;
      const d = ev.delta || {};
      if (d.reasoning_content) reasoning += d.reasoning_content;
      if (d.content) answer += d.content;
      if (d.tool_calls) merge(calls, d.tool_calls);
    }
  }
  return { reasoning, answer, finish, usage, calls };
}

const whole = drive([stream]);
assert.strictEqual(whole.reasoning, "先想一下");
assert.strictEqual(whole.answer, "答");
assert.strictEqual(whole.finish, "tool_calls");
assert.strictEqual(whole.usage.completion_tokens, 9);
assert.strictEqual(whole.calls[0].function.name, "read");
assert.deepStrictEqual(JSON.parse(whole.calls[0].function.arguments), { path: "a" });

// 关键：任意断点（包括把一行 JSON 从中间劈开）结果必须一致
for (const size of [1, 3, 7, 13, 64]) {
  const parts = [];
  for (let i = 0; i < stream.length; i += size) parts.push(stream.slice(i, i + size));
  const got = drive(parts);
  assert.deepStrictEqual(got.calls, whole.calls, "chunk size " + size);
  assert.strictEqual(got.reasoning, whole.reasoning, "chunk size " + size);
  assert.strictEqual(got.answer, whole.answer, "chunk size " + size);
}
// 坏行/空行/[DONE]/注释行都要被忽略
assert.strictEqual(parse("data: {bad json"), null);
assert.strictEqual(parse("data: [DONE]"), null);
assert.strictEqual(parse(": keep-alive"), null);
assert.strictEqual(parse(""), null);
console.log("chat stream: all assertions passed");
