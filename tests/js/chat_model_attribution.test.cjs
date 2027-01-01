// chat_model_attribution.test.cjs —— 中间思考消息的模型归属
// 工具轮的中间 assistant（只有 reasoning/tool_calls）旧历史没有 model 字段；切过模型后
// 不能拿会话当前 model 或当前加载模型顶上，必须按同一 user 轮内带 model 的 assistant 推定。
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const MODULE = path.join(ROOT, "web", "assets", "chat", "model-attribution.js");
const sandbox = { console };
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(MODULE, "utf8"), sandbox, { filename: "model-attribution.js" });
const fn = sandbox.assistantModelFor;
assert.strictEqual(typeof fn, "function", "model-attribution.js 必须导出 assistantModelFor");

const QWEN = "Qwen4-35B-A3B-ALL";
const GLM = "GLM-4.7-Flash";
let passed = 0;
const failures = [];
function test(name, body) {
  try { body(); passed += 1; } catch (e) { failures.push(name + ": " + (e.stack || e.message)); }
}

test("中间思考向前找到同一轮的最终回答模型", () => {
  const c = { model: GLM, messages: [
    { role: "user", content: "q" },
    { role: "assistant", content: "", reasoning: "234", tool_calls: [{ id: "c1" }] },
    { role: "tool", tool_call_id: "c1", content: "r1" },
    { role: "assistant", content: "", reasoning: "551", tool_calls: [{ id: "c2" }] },
    { role: "tool", tool_call_id: "c2", content: "r2" },
    { role: "assistant", content: "", reasoning: "2302", tool_calls: [{ id: "c3" }] },
    { role: "tool", tool_call_id: "c3", content: "r3" },
    { role: "assistant", content: "正文", model: QWEN, reasoning: "final" },
  ] };
  assert.strictEqual(fn(c, 1), QWEN);
  assert.strictEqual(fn(c, 3), QWEN);
  assert.strictEqual(fn(c, 5), QWEN);
  assert.strictEqual(fn(c, 7), QWEN, "带 model 的消息优先用自己的 model");
});

test("中间某条已有 model 时自己的 model 优先", () => {
  const c = { model: GLM, messages: [
    { role: "user", content: "q" },
    { role: "assistant", content: "", model: "Another-Model", tool_calls: [{ id: "c1" }] },
    { role: "tool", tool_call_id: "c1", content: "r" },
  ] };
  assert.strictEqual(fn(c, 1), "Another-Model");
});

test("同一轮没有带 model 的消息才回退会话 model", () => {
  const c = { model: GLM, messages: [
    { role: "user", content: "q" },
    { role: "assistant", content: "", reasoning: "x", tool_calls: [{ id: "c1" }] },
  ] };
  assert.strictEqual(fn(c, 1), GLM);
});

test("不跨 user 轮次找模型", () => {
  const c = { model: GLM, messages: [
    { role: "user", content: "q1" },
    { role: "assistant", content: "", reasoning: "old", tool_calls: [{ id: "c1" }] },
    { role: "user", content: "q2" },
    { role: "assistant", content: "new", model: QWEN },
  ] };
  assert.strictEqual(fn(c, 1), GLM, "上一轮缺 model 不能拿下一轮 Qwen 的正文模型");
  assert.strictEqual(fn(c, 3), QWEN);
});

test("向后找不到时也能从同轮前面的 assistant 找", () => {
  const c = { model: GLM, messages: [
    { role: "user", content: "q" },
    { role: "assistant", content: "", model: QWEN, tool_calls: [{ id: "c1" }] },
    { role: "tool", tool_call_id: "c1", content: "r" },
    { role: "assistant", content: "", reasoning: "aborted", interrupted: true },
  ] };
  assert.strictEqual(fn(c, 3), QWEN);
});

test("非 assistant / 越界返回空串", () => {
  const c = { model: GLM, messages: [{ role: "user", content: "q" }] };
  assert.strictEqual(fn(c, 0), "");
  assert.strictEqual(fn(c, 99), "");
  assert.strictEqual(fn(null, 0), "");
});

if (failures.length) {
  console.error(failures.join("\n\n"));
  process.exitCode = 1;
} else {
  console.log("assistant model attribution: " + passed + " 项断言全部通过");
}
