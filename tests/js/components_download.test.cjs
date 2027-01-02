// components_download.test.cjs —— 组件列表必须走 POST，并渲染 MCP/llama/TLH 分类与安装入口
"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.join(__dirname, "..", "..");
function clickable() {
  return { listeners: {}, addEventListener(type, fn) { this.listeners[type] = fn; } };
}
const elements = {
  componentsDownload: clickable(),
  componentsList: Object.assign({ innerHTML: "" }, clickable()),
  componentsReload: clickable(),
  componentsHint: { textContent: "—" },
  componentsError: { textContent: "", hidden: true },
  componentsMirrorOrder: { value: "" },
  componentsMirrorSave: clickable(),
};
const apiCalls = [];
let savedMirrors = [];
let liveTask = null;
const windowObj = {
  apiPost: async (url, body) => {
    apiCalls.push([url, body]);
    if (url === "/api/components/tasks/start") {
      liveTask = {
        taskId: "ct_test", component: body.id, kind: "install", status: "running",
        active: true, stage: "download", progress: "45% 1.2/3.4MB 1.1MB/s 3.2s",
      };
      return { ok: true, task: liveTask };
    }
    if (url === "/api/components/tasks/status") return { ok: true, task: liveTask };
    if (url === "/api/components/tasks/cancel") {
      liveTask = Object.assign({}, liveTask, { status: "cancelled", active: false });
      return { ok: true, task: liveTask };
    }
    if (url === "/api/components/mirror-order") {
      if (body && typeof body.order === "string") {
        savedMirrors = body.order.split(/[\s,;]+/).filter(Boolean);
      }
      const available = ["gh-proxy.com", "gh-proxy.org", "registry.npmmirror.com"];
      const effective = savedMirrors.concat(
        available.filter((host) => savedMirrors.indexOf(host) < 0));
      return {
        ok: true,
        mirrorOrder: {
          effective,
          configured: savedMirrors.slice(),
          env: "",
          envVar: "TLH_COMPONENTS_MIRROR_ORDER",
          source: savedMirrors.length ? "config" : "index",
          available,
        },
      };
    }
    return {
      ok: true,
      tasks: liveTask && liveTask.active ? [liveTask] : [],
      snapshot: { components: {} },
      index: [
        { id: "llama.cpp", name: "llama.cpp", category: "runtime",
          versions: [{ version: "b13893", variants: [{ name: "win-x64-cpu", platform: "win32", arch: "x64", installType: "archive" }] }] },
        { id: "mcp.filesystem", name: "Filesystem MCP Server", category: "mcp",
          versions: [{ version: "3.0.0", variants: [{ name: "any-any-node24", platform: "any", arch: "any", installType: "node-package" }] }] },
        { id: "tlh", name: "TL Harness", category: "app-update",
          versions: [{ version: "0.3.1", variants: [{ name: "win-x64", platform: "win32", arch: "x64", installType: "archive" }] }] },
      ],
    };
  },
  apiGet: async () => { throw new Error("GET 不应被用于组件列表"); },
};
const sandbox = {
  window: windowObj,
  document: { getElementById: (id) => elements[id] || null },
  I18N: { t: (key) => String(key) },
  esc: (value) => String(value == null ? "" : value),
  console,
  setTimeout,
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(
  path.join(root, "web", "assets", "chat", "components-download.js"), "utf8"),
  sandbox, { filename: "components-download.js" });

(async () => {
  await sandbox.window.ComponentsDownload.refresh();
  assert.strictEqual(apiCalls.length, 2);
  assert.strictEqual(apiCalls[0][0], "/api/components/list");
  assert.deepStrictEqual(Object.keys(apiCalls[0][1]), []);
  assert.strictEqual(apiCalls[1][0], "/api/components/mirror-order");
  assert.strictEqual(Object.keys(apiCalls[1][1]).length, 0);
  const html = elements.componentsList.innerHTML;
  for (const token of [
    "推理运行时", "MCP 服务器", "TLH 更新",
    "llama.cpp", "Filesystem MCP Server", "TL Harness",
    'data-comp="mcp.filesystem"', 'data-act="install"',
  ]) {
    assert.ok(html.indexOf(token) >= 0, "组件列表缺少：" + token);
  }
  assert.strictEqual(elements.componentsError.hidden, true);
  assert.strictEqual(elements.componentsMirrorOrder.value,
    "gh-proxy.com, gh-proxy.org, registry.npmmirror.com");
  elements.componentsMirrorOrder.value = "gh-proxy.org, gh-proxy.com";
  elements.componentsMirrorSave.listeners.click();
  await new Promise((resolve) => setTimeout(resolve, 10));
  const saved = apiCalls.filter((call) => call[0] === "/api/components/mirror-order").pop();
  assert.strictEqual(JSON.stringify(saved[1]),
    JSON.stringify({ order: "gh-proxy.org, gh-proxy.com" }));
  assert.strictEqual(elements.componentsMirrorOrder.value, "gh-proxy.org, gh-proxy.com");
  elements.componentsMirrorOrder.value = "";
  elements.componentsMirrorSave.listeners.click();
  await new Promise((resolve) => setTimeout(resolve, 10));
  const reset = apiCalls.filter((call) => call[0] === "/api/components/mirror-order").pop();
  assert.strictEqual(JSON.stringify(reset[1]), JSON.stringify({ order: "" }));
  assert.strictEqual(elements.componentsMirrorOrder.value,
    "gh-proxy.com, gh-proxy.org, registry.npmmirror.com");

  function clickAct(act, cid) {
    const row = { querySelector: () => ({ value: "" }), getAttribute: () => "0" };
    const btn = {
      getAttribute: (name) => ({ "data-act": act, "data-comp": cid }[name] || ""),
      closest: (sel) => (sel === "[data-comp-row]" ? row : btn),
    };
    elements.componentsList.listeners.click({ target: btn });
  }
  clickAct("install", "mcp.filesystem");
  await new Promise((resolve) => setTimeout(resolve, 30));
  const started = apiCalls.filter((call) => call[0] === "/api/components/tasks/start").pop();
  assert.strictEqual(started[1].id, "mcp.filesystem");
  assert.ok(elements.componentsHint.textContent.indexOf("45%") >= 0,
    "进度未显示：" + elements.componentsHint.textContent);
  assert.ok(elements.componentsList.innerHTML.indexOf('data-act="cancel"') >= 0,
    "运行中应显示取消按钮");
  assert.ok(elements.componentsList.innerHTML.indexOf("取消") >= 0);
  clickAct("cancel", "mcp.filesystem");
  await new Promise((resolve) => setTimeout(resolve, 30));
  const cancelled = apiCalls.filter((call) => call[0] === "/api/components/tasks/cancel").pop();
  assert.deepStrictEqual(Object.keys(cancelled[1]), ["id"]);
  assert.strictEqual(cancelled[1].id, "mcp.filesystem");
  await new Promise((resolve) => setTimeout(resolve, 700));
  assert.ok(elements.componentsList.innerHTML.indexOf('data-act="cancel"') < 0,
    "取消后应恢复安装按钮");
  liveTask = null;
  clickAct("install", "mcp.filesystem");
  await new Promise((resolve) => setTimeout(resolve, 30));
  liveTask = { taskId: "ct_fail", component: "mcp.filesystem", status: "failed",
    active: false, error: "checksum failed" };
  await new Promise((resolve) => setTimeout(resolve, 700));
  assert.ok(elements.componentsError.textContent.indexOf("checksum failed") >= 0,
    "失败信息未显示：" + elements.componentsError.textContent);
  console.log("components download Node 测试：全部通过");
})().catch((err) => {
  console.error(err && err.stack || err);
  process.exitCode = 1;
});
