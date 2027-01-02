// agent-runs.js 的续传游标测试：node + vm，不碰真实 DOM/网络。
// 只需要锁两件事：服务端描述里带 seq 时原样交给 agentSend；流失败后回退到从头重放。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = path.join(__dirname, "..", "..", "web", "assets", "chat", "agent-runs.js");
const text = fs.readFileSync(src, "utf8");

function makeEnv(agentSend) {
  const calls = { attach: [], renderConvs: 0, busy: 0 };
  const env = {
    console, setTimeout, clearTimeout,
    document: { visibilityState: "visible", getElementById: () => null },
    setInterval: () => 0, addEventListener: () => {},
    state: { activeConv: "B" },
    localStreamForConv: () => null,
    apiPost: async () => ({ runs: [{ conv: "B", turn_id: "t1", model: "m", since_seq: 4 }] }),
    agentSend: async (opts) => { calls.attach.push(opts); return agentSend(); },
    loadState: async () => {}, renderConvs: () => { calls.renderConvs += 1; },
    renderChat: () => {}, refreshBusyUI: () => { calls.busy += 1; }, refreshCtx: () => {},
  };
  env.window = env;
  vm.createContext(env);
  vm.runInContext(text, env, { filename: "agent-runs.js" });
  return { env, calls };
}

let passed = 0;
function ok(cond, message) { assert.ok(cond, message); passed += 1; }

(async () => {
  const okEnv = makeEnv(() => true);
  await okEnv.env.initAgentRuns();
  await new Promise((r) => setTimeout(r, 0));
  ok(okEnv.calls.attach.length === 1, "应调用一次 agentSend attach");
  const sentEntry = okEnv.calls.attach[0].attach;
  ok(sentEntry && sentEntry.sinceSeq === 4, "run 描述里的 since_seq 原样进入 attach entry");
  ok(okEnv.env.remoteRunForConv("B") === null, "attach 成功后清掉远程占位");

  const failEnv = makeEnv(() => false);
  await failEnv.env.initAgentRuns();
  await new Promise((r) => setTimeout(r, 0));
  const kept = failEnv.env.remoteRunForConv("B");
  ok(!!kept, "attach 失败后保留远程占位等待重试");
  ok(kept.sinceSeq === 0, "失败后游标归零：下次裁尾并从 0 重放，避免丢事件/重复渲染");
  ok(failEnv.calls.attach.length === 1, "失败后只尝试了一次（重试交给下一拍）");

  if (process.exitCode) console.error("\n有断言失败（通过 " + passed + " 项）");
  else console.log("agent-runs.js: " + passed + " 项断言全部通过");
})();
