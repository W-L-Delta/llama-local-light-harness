// mcp_component_entries.test.cjs —— MCP 编辑表单里已安装组件入口的选择与只读显示
"use strict";

const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.join(__dirname, "..", "..");
const SRC = fs.readFileSync(
  path.join(root, "panel", "assets", "ui", "mcp-component-entries.js"), "utf8");

function makeEnv(apiImpl) {
  const elements = {};
  function makeEl(tag) {
    const el = {
      tagName: String(tag).toUpperCase(), children: [], parent: null, style: {},
      _listeners: {}, _id: "", _html: "", value: "", disabled: false,
      title: "", placeholder: "", readOnly: false, type: "", textContent: "",
      appendChild(child) { child.parent = el; el.children.push(child); return child; },
      insertBefore(node, ref) {
        const idx = ref ? el.children.indexOf(ref) : -1;
        if (idx >= 0) el.children.splice(idx, 0, node); else el.children.push(node);
        node.parent = el;
        return node;
      },
      setAttribute() {},
      addEventListener(type, fn) { (el._listeners[type] = el._listeners[type] || []).push(fn); },
    };
    Object.defineProperty(el, "id", {
      get: () => el._id,
      set: (value) => { el._id = value; if (value) elements[value] = el; },
    });
    Object.defineProperty(el, "firstChild", { get: () => el.children[0] || null });
    Object.defineProperty(el, "nextSibling", {
      get: () => {
        if (!el.parent) return null;
        const index = el.parent.children.indexOf(el);
        return el.parent.children[index + 1] || null;
      },
    });
    Object.defineProperty(el, "innerHTML", {
      get: () => el._html,
      set: (value) => { el._html = String(value); el.children = []; },
    });
    return el;
  }
  const document = {
    getElementById: (id) => elements[id] || null,
    createElement: (tag) => makeEl(tag),
  };
  const calls = [];
  const api = async (url, opts) => {
    const body = opts && opts.body ? JSON.parse(opts.body) : null;
    calls.push({ url, body });
    return apiImpl(url, body);
  };
  const sandbox = {
    document, api, T: (key) => String(key), console,
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox, { filename: "mcp-component-entries.js" });
  const line = makeEl("div"), button = makeEl("button"), row = makeEl("div"), hint = makeEl("div");
  line.appendChild(button);
  row.appendChild(line);
  row.appendChild(hint);
  return { sandbox, calls, line, row, elements };
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

const LIST = {
  ok: true,
  index: [
    { id: "mcp.filesystem", name: "Filesystem MCP Server", category: "mcp" },
    { id: "mcp.other", name: "Other MCP", category: "mcp" },
  ],
  snapshot: { components: {
    "mcp.filesystem": { active: { version: "3.0.0", variant: "any-any-node24" } },
    "mcp.other": { active: { version: "1.0.0", variant: "any" } },
  } },
};
function suggestionFor(id) {
  if (id === "mcp.other") {
    return { component: id, version: "1.0.0", variant: "any",
      entry: "/components/mcp.other/server.py", server: { command: ["python", "/components/mcp.other/server.py"], args: [] } };
  }
  return { component: id, version: "3.0.0", variant: "any-any-node24",
    entry: "/components/mcp.filesystem/dist/index.js",
    server: { command: ["node", "/components/mcp.filesystem/dist/index.js"], args: [] } };
}

(async () => {
  const env = makeEnv(async (url, body) => {
    if (url === "/api/components/list") return LIST;
    if (url === "/api/components/mcp-suggestion") {
      return { ok: true, applied: false, suggestion: suggestionFor(body.id) };
    }
    throw new Error("unexpected API: " + url);
  });
  env.sandbox.MCPComponentEntries.attach(env.line, env.row);
  for (let i = 0; i < 30 && env.elements.mcpComponentSelect.children.length === 0; i++) await flush();
  const select = env.elements.mcpComponentSelect;
  const input = env.elements.mcpComponentEntry;
  assert.ok(select && input);
  assert.strictEqual(select.children.length, 2);
  assert.strictEqual(select.value, "mcp.filesystem");
  assert.ok(select.children[0].textContent.includes("Filesystem MCP Server"));
  assert.ok(select.children[0].textContent.includes("3.0.0 / any-any-node24"));
  assert.ok(select.children[0].textContent.includes("/components/mcp.filesystem/dist/index.js"));
  assert.strictEqual(input.value, "/components/mcp.filesystem/dist/index.js");
  select.value = "mcp.other";
  await Promise.all((select._listeners.change || []).map((fn) => fn({ target: select })));
  assert.strictEqual(input.value, "/components/mcp.other/server.py");
  assert.ok(env.calls.every((call) => call.url === "/api/components/list"
    || call.url === "/api/components/mcp-suggestion"));
  assert.ok(env.calls.every((call) => call.url !== "/api/mcp/add" && call.url !== "/api/mcp/update"));

  const broken = makeEnv(async () => { throw new Error("component api down"); });
  broken.sandbox.MCPComponentEntries.attach(broken.line, broken.row);
  await flush();
  assert.ok(broken.elements.mcpComponentSelect.innerHTML.includes("组件接口不可用"));
  assert.strictEqual(broken.elements.mcpComponentEntry.value, "");
  console.log("MCP component entries Node 测试：全部通过");
})().catch((err) => {
  console.error(err && err.stack || err);
  process.exitCode = 1;
});
