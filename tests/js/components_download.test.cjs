// components_download.test.cjs —— 组件列表必须走 POST，并渲染 MCP/llama/TLH 分类与安装入口
"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.join(__dirname, "..", "..");
const elements = {
  componentsDownload: { addEventListener() {} },
  componentsList: { innerHTML: "", addEventListener() {} },
  componentsReload: { addEventListener() {} },
  componentsHint: { textContent: "—" },
  componentsError: { textContent: "", hidden: true },
};
const apiCalls = [];
const windowObj = {
  apiPost: async (url, body) => {
    apiCalls.push([url, body]);
    return {
      ok: true,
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
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(
  path.join(root, "web", "assets", "chat", "components-download.js"), "utf8"),
  sandbox, { filename: "components-download.js" });

(async () => {
  await sandbox.window.ComponentsDownload.refresh();
  assert.strictEqual(apiCalls.length, 1);
  assert.strictEqual(apiCalls[0][0], "/api/components/list");
  assert.deepStrictEqual(Object.keys(apiCalls[0][1]), []);
  const html = elements.componentsList.innerHTML;
  for (const token of [
    "推理运行时", "MCP 服务器", "TLH 更新",
    "llama.cpp", "Filesystem MCP Server", "TL Harness",
    'data-comp="mcp.filesystem"', 'data-act="install"',
  ]) {
    assert.ok(html.indexOf(token) >= 0, "组件列表缺少：" + token);
  }
  assert.strictEqual(elements.componentsError.hidden, true);
  console.log("components download Node 测试：全部通过");
})().catch((err) => {
  console.error(err && err.stack || err);
  process.exitCode = 1;
});
