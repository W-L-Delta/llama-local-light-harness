// update_assistant_progress.test.cjs —— TLH 更新暂存走后台任务：显示进度/取消并恢复按钮
"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.join(__dirname, "..", "..");
const elements = {};
function makeElement() {
  return {
    textContent: "", hidden: false, disabled: false, listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
    appendChild(node) { this.child = node; },
  };
}
function el(id) {
  if (!elements[id]) elements[id] = makeElement();
  return elements[id];
}
[
  "tlhUpdateVersion", "tlhUpdateStatus", "tlhUpdateStage", "tlhUpdateCheck",
  "tlhUpdateApply", "tlhUpdateRefresh", "tlhUpdateHint", "tlhUpdateError",
  "tlhUpdateLinks", "tlhUpdateResult", "tlhUpdateGroupTitle", "tlhUpdateTitle",
  "tlhUpdateApplyHint", "tlhUpdateRollbackHint",
].forEach(el);

const calls = [];
let taskState = null;
function reply(data) {
  return Promise.resolve({ ok: true, status: 200, json: async () => data });
}
async function fetchMock(url, opts) {
  const body = JSON.parse((opts && opts.body) || "{}");
  calls.push([url, body]);
  if (url === "/api/components/tasks/status") return reply({ ok: true, task: taskState });
  if (url === "/api/components/tasks/start") {
    taskState = {
      taskId: "ct_update", component: "tlh", kind: "update", status: "running", active: true,
      stage: "download", stageText: "下载", progress: "45% 1.2/3.4MB 1.1MB/s 3.2s",
    };
    return reply({ ok: true, task: taskState });
  }
  if (url === "/api/components/tasks/cancel") {
    taskState = {
      taskId: "ct_update", component: "tlh", kind: "update", status: "succeeded",
      active: false, stage: "done", stageText: "完成", progress: "100% 3/3MB 1MB/s 3s",
    };
    return reply({ ok: true, task: taskState });
  }
  if (url === "/api/components/update/status" || url === "/api/components/update/check") {
    return reply({
      ok: true, status: "update-available", currentVersion: "0.3.1",
      targetVersion: "0.4.0", upstreamLinks: [],
    });
  }
  return reply({ ok: true });
}
const windowObj = {
  I18N: { t: (key) => String(key), register() { /* 词表注册在真实页面完成 */ } },
  UI_I18N_UPDATE: {},
  confirm: () => true,
  addEventListener() {},
};
const sandbox = {
  window: windowObj,
  document: {
    readyState: "complete",
    getElementById: (id) => elements[id] || null,
    createElement: () => makeElement(),
    createTextNode: (text) => ({ textContent: text }),
    addEventListener() {},
  },
  fetch: fetchMock,
  console,
  setTimeout,
  clearTimeout,
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(
  path.join(root, "panel", "assets", "ui", "update-assistant.js"), "utf8"),
  sandbox, { filename: "update-assistant.js" });

function wait(ms) { return new Promise((resolve) => setTimeout(resolve, ms)); }

(async () => {
  await wait(40);
  assert.ok(calls.some((call) => call[0] === "/api/components/update/status"),
    "启动应先查询更新状态");
  assert.strictEqual(elements.tlhUpdateStage.textContent, "暂存更新");

  elements.tlhUpdateStage.listeners.click();
  await wait(40);
  const started = calls.filter((call) => call[0] === "/api/components/tasks/start").pop();
  assert.ok(started, "暂存应调用后台任务启动");
  assert.strictEqual(JSON.stringify(started[1]), JSON.stringify({ id: "tlh", kind: "update" }));
  assert.ok(elements.tlhUpdateHint.textContent.indexOf("45%") >= 0,
    "进度未显示：" + elements.tlhUpdateHint.textContent);
  assert.ok(elements.tlhUpdateHint.textContent.indexOf("下载") >= 0);
  assert.strictEqual(elements.tlhUpdateStage.textContent, "取消");
  assert.strictEqual(calls.filter((call) => call[0] === "/api/components/update/stage").length, 0);

  elements.tlhUpdateStage.listeners.click();
  await wait(40);
  const cancelled = calls.filter((call) => call[0] === "/api/components/tasks/cancel").pop();
  assert.ok(cancelled, "再次点击应取消后台任务");
  assert.strictEqual(JSON.stringify(cancelled[1]), JSON.stringify({ id: "tlh", kind: "update" }));
  await wait(720);
  assert.strictEqual(elements.tlhUpdateStage.textContent, "暂存更新",
    "任务结束后应恢复暂存按钮");
  assert.strictEqual(elements.tlhUpdateStage.disabled, false);

  taskState = {
    taskId: "ct_resume", component: "tlh", kind: "update", status: "running", active: true,
    stage: "verify", stageText: "校验", progress: "100% 3/3MB 2MB/s 4s",
  };
  sandbox.window.TLHUpdateAssistant.open();
  await wait(40);
  assert.strictEqual(elements.tlhUpdateStage.textContent, "取消",
    "重新打开卡片应接上运行中任务");
  assert.ok(elements.tlhUpdateHint.textContent.indexOf("校验") >= 0);
  assert.ok(elements.tlhUpdateHint.textContent.indexOf("100%") >= 0);
  taskState = { taskId: "ct_resume", status: "failed", active: false, error: "stage failed" };
  await wait(720);
  assert.strictEqual(elements.tlhUpdateStage.textContent, "暂存更新");
  assert.ok(elements.tlhUpdateError.textContent.indexOf("stage failed") >= 0,
    "失败信息未显示：" + elements.tlhUpdateError.textContent);
  console.log("update assistant progress Node 测试：全部通过");
})().catch((err) => {
  console.error(err && err.stack || err);
  process.exitCode = 1;
});
