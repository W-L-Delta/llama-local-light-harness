// mcp_servers_ui.test.cjs —— 控制台 MCP 编辑表单的「从组件填充」行为回归
// 运行真实 panel/assets/ui/mcp-servers.js；只允许读组件列表/建议，禁止写 MCP 配置。
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SRC = fs.readFileSync(
  path.join(__dirname, "..", "..", "panel", "assets", "ui", "mcp-servers.js"), "utf8");
const MUTATIONS = ["/api/mcp/add", "/api/mcp/update", "/api/mcp/set-enabled",
  "/api/mcp/remove", "/api/mcp/discover", "/api/mcp/rediscover", "/api/trust"];

let passed = 0;
const failures = [];
function check(cond, msg) {
  if (!cond) throw new Error(msg);
}
async function test(name, fn) {
  try {
    await fn();
    passed += 1;
  } catch (err) {
    failures.push(name + ": " + ((err && err.stack) || err));
    process.exitCode = 1;
  }
}
function flush() { return new Promise((resolve) => setImmediate(resolve)); }

function makeElement(tag, id) {
  const el = {
    tagName: String(tag || "div").toUpperCase(), id: id || "", value: "", checked: false,
    disabled: false, hidden: false, textContent: "", title: "", className: "", type: "",
    style: {}, children: [], parentNode: null, parentElement: null, _listeners: {},
    addEventListener(type, fn) { (this._listeners[type] = this._listeners[type] || []).push(fn); },
    appendChild(child) {
      child.parentNode = this; child.parentElement = this; this.children.push(child); return child;
    },
    insertAdjacentElement(pos, node) {
      if (pos !== "afterend" || !this.parentNode) return null;
      const parent = this.parentNode, idx = parent.children.indexOf(this);
      if (idx >= 0) parent.children.splice(idx + 1, 0, node); else parent.children.push(node);
      node.parentNode = parent; node.parentElement = parent; return node;
    },
    closest(sel) {
      let cur = this;
      while (cur) {
        if (sel === "label" && cur.tagName === "LABEL") return cur;
        if (sel[0] === "#" && cur.id === sel.slice(1)) return cur;
        cur = cur.parentElement;
      }
      return null;
    },
    matches() { return false; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    getAttribute() { return null; },
  };
  all.push(el);
  return el;
}

const all = [];
const elements = {};
function ensure(id, tag) {
  if (elements[id]) return elements[id];
  elements[id] = makeElement(tag, id);
  return elements[id];
}
function $(sel) {
  if (typeof sel !== "string" || sel[0] !== "#") return null;
  const id = sel.slice(1);
  return all.slice().reverse().find((el) => el.id === id) || null;
}
function fire(el, type) {
  return Promise.all(((el && el._listeners[type]) || []).map((fn) => fn({ target: el })));
}

function mountLabel(inputId, tag) {
  const label = makeElement("label"), input = ensure(inputId, tag);
  documentBody.appendChild(label); label.appendChild(input);
}

const documentBody = makeElement("body");
const ids = ["mcpEditor", "mcpEditorTitle", "mcpId", "mcpName", "mcpTransport",
  "mcpCommand", "mcpArgs", "mcpUrl", "mcpProfile", "mcpEnabled", "mcpTimeout", "mcpPinned",
  "mcpEnv", "mcpHeaders", "mcpSave", "mcpCancel", "mcpSupport", "mcpProfileHint", "mcpError",
  "mcpHint", "mcpSummary", "mcpPanel", "mcpToggle", "mcpReload", "mcpList", "mcpEmpty",
  "mcpNew", "mcpEmptyAdd", "mcpSecretsSummary", "mcpSecretName", "mcpSecretValue",
  "mcpSecretSave", "mcpToolsBox", "mcpSaveSelection", "tsMcpTools", "tsSource", "tsSave",
  "mcpStdioFields", "mcpRemoteFields"];
ids.forEach((id) => ensure(id, "div"));
mountLabel("mcpRoots", "textarea");
mountLabel("mcpTimeout", "input");
ensure("mcpTransport", "select").value = "stdio";
ensure("mcpProfile", "select").value = "read";

const doc = {
  activeElement: null, _listeners: {},
  addEventListener(type, fn) { (this._listeners[type] = this._listeners[type] || []).push(fn); },
  querySelectorAll() { return []; },
  createElement(tag) { return makeElement(tag); },
};

function makeSandbox(apiImpl) {
  for (const el of all) el._listeners = {};
  const calls = [];
  async function api(url, opts) {
    const body = opts && opts.body ? JSON.parse(opts.body) : null;
    calls.push({ url, body });
    return apiImpl(url, body);
  }
  const T = (text, vars) => String(text).replace(/\{(\w+)\}/g,
    (m, key) => vars && vars[key] !== undefined ? String(vars[key]) : m);
  const sandbox = {
    $, document: doc, T, esc: (v) => String(v == null ? "" : v), api,
    confirm: () => true, alert: () => {}, setTimeout: () => 0, clearTimeout() {},
    Event: class Event { constructor(type) { this.type = type; } },
    console,
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox, { filename: "mcp-servers.js" });
  return { sandbox, calls };
}

const LIST = {
  ok: true,
  index: [
    { id: "llama.cpp", name: "llama.cpp", category: "runtime" },
    { id: "mcp.filesystem", name: "Filesystem MCP Server", category: "mcp" },
    { id: "mcp.inactive", name: "Inactive MCP", category: "mcp" },
  ],
  snapshot: { components: {
    "llama.cpp": { active: { version: "1", variant: "x" } },
    "mcp.filesystem": { active: { version: "3.0.0", variant: "any-any-node24" } },
    "mcp.inactive": { active: null },
  } },
};
const SUGGESTION = {
  schemaVersion: 1, component: "mcp.filesystem", version: "3.0.0",
  variant: "any-any-node24", installType: "node-package",
  server: { command: ["node", "/components/mcp.filesystem/dist/index.js"],
    args: ["/work", "/work2"], env: {} },
  allowedRoots: ["/work", "/work2"], needsAllowedRoots: false,
  executionProfile: "read", requiresConfirmation: true, applied: false,
  toolInjection: false, trustChanged: false,
  steps: ["step-one", "step-two"], notes: ["note-one"],
};

function baseApi(list, suggestion) {
  return async (url, body) => {
    if (url === "/api/secrets/list") return { ok: true, names: [], backend: "test" };
    if (url === "/api/mcp/profile-support") {
      return { ok: true, profile_status: { allowed: true, profile: "read", mode: "sandbox", reason: "test" } };
    }
    if (url === "/api/components/list") {
      if (list instanceof Error) throw list;
      return list;
    }
    if (url === "/api/components/mcp-suggestion") {
      if (suggestion instanceof Error) throw suggestion;
      return { ok: true, applied: false, suggestion: suggestion, body: body };
    }
    throw new Error("unexpected API: " + url);
  };
}

async function open(apiImpl) {
  const env = makeSandbox(apiImpl);
  await fire(ensure("mcpNew", "button"), "click");
  await flush(); await flush();
  return env;
}

(async () => {
  await test("组件建议正确拆分 command/args 并填充表单，不触发写接口", async () => {
    const env = await open(baseApi(LIST, SUGGESTION));
    ensure("mcpRoots").value = "/work\n/work2";
    ensure("mcpProfile").value = "full";
    const before = env.calls.length;
    await fire($("#mcpComponentFill"), "click");
    await flush();
    const added = env.calls.slice(before);
    check(added.some((c) => c.url === "/api/components/list"), "应先读取组件列表");
    const suggestion = added.find((c) => c.url === "/api/components/mcp-suggestion");
    check(suggestion, "应调用组件建议接口");
    check(JSON.stringify(suggestion.body) === JSON.stringify({ id: "mcp.filesystem", roots: ["/work", "/work2"] }),
      "建议请求 body 应只含组件 id 与表单 roots");
    check(added.every((c) => MUTATIONS.indexOf(c.url) < 0), "填充不能调用保存/启用/发现等写接口");
    check(ensure("mcpId").value === "mcp-filesystem", "应生成合法 MCP server id");
    check(ensure("mcpName").value === "Filesystem MCP Server", "应填充组件名称");
    check(ensure("mcpCommand").value === "node", "command 首项应作为命令字符串");
    check(ensure("mcpArgs").value === "/components/mcp.filesystem/dist/index.js\n/work\n/work2",
      "args 应保留命令剩余参数与所有 roots");
    check(ensure("mcpRoots").value === "/work\n/work2", "roots 不应丢失");
    check(ensure("mcpProfile").value === "read", "应填充建议执行档案");
    const hint = $("#mcpComponentHint").textContent;
    check(hint.indexOf("step-one") >= 0 && hint.indexOf("note-one") >= 0, "应显示 steps/notes");
    check(hint.indexOf("需要确认") >= 0 && hint.indexOf("不会自动保存") >= 0, "应显示待确认提示");
    check(ensure("mcpTransport").value === "stdio", "组件填充应保持在 stdio");
  });

  await test("空 roots 给出提示且不请求建议", async () => {
    const env = await open(baseApi(LIST, SUGGESTION));
    ensure("mcpRoots").value = "";
    const before = env.calls.length;
    await fire($("#mcpComponentFill"), "click");
    await flush();
    const added = env.calls.slice(before);
    check(!added.some((c) => c.url === "/api/components/mcp-suggestion"), "空 roots 不应调用建议接口");
    check(!added.some((c) => MUTATIONS.indexOf(c.url) >= 0), "空 roots 不应写配置");
    check(ensure("mcpError").textContent.indexOf("工作区根") >= 0, "空 roots 应显示清晰错误");
  });

  await test("列表接口不可用时安全降级，不抛异常", async () => {
    const env = await open(baseApi(new Error("404 /api/components/list"), SUGGESTION));
    ensure("mcpRoots").value = "/work";
    const before = env.calls.length;
    await fire($("#mcpComponentFill"), "click");
    await flush();
    const added = env.calls.slice(before);
    check(added.every((c) => c.url !== "/api/components/mcp-suggestion"), "列表不可用时不应调用建议接口");
    check(added.every((c) => MUTATIONS.indexOf(c.url) < 0), "降级不能写配置");
    check($("#mcpComponentHint").textContent.indexOf("组件接口不可用") >= 0,
      "旧后端应提示降级为手动填写");
  });

  await test("没有 active MCP 组件时给出提示，不请求建议", async () => {
    const env = await open(baseApi({
      ok: true, index: [{ id: "mcp.filesystem", category: "mcp" }],
      snapshot: { components: { "mcp.filesystem": { active: null } } },
    }, SUGGESTION));
    ensure("mcpRoots").value = "/work";
    const before = env.calls.length;
    await fire($("#mcpComponentFill"), "click");
    await flush();
    const added = env.calls.slice(before);
    check(added.every((c) => c.url !== "/api/components/mcp-suggestion"), "无 active 组件时不应请求建议");
    check($("#mcpComponentHint").textContent.indexOf("未发现已安装/active") >= 0,
      "应提示没有可填充的已安装组件");
  });

  await test("建议接口失败时保留原表单并显示错误", async () => {
    const env = await open(baseApi(LIST, new Error("组件未安装")));
    ensure("mcpRoots").value = "/work";
    ensure("mcpCommand").value = "python";
    const before = env.calls.length;
    await fire($("#mcpComponentFill"), "click");
    await flush();
    const added = env.calls.slice(before);
    check(added.every((c) => MUTATIONS.indexOf(c.url) < 0), "建议失败不能写配置");
    check(ensure("mcpCommand").value === "python", "建议失败不应改写命令");
    check(ensure("mcpError").textContent.indexOf("组件建议失败") >= 0, "应显示建议失败原因");
  });

  await test("选定已安装组件入口后按所选组件填充", async () => {
    const two = {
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
    const env = await open(baseApi(two, SUGGESTION));
    ensure("mcpRoots").value = "/work";
    ensure("mcpComponentSelect", "select").value = "mcp.other";
    const before = env.calls.length;
    await fire($("#mcpComponentFill"), "click");
    await flush();
    const added = env.calls.slice(before);
    const suggestion = added.find((c) => c.url === "/api/components/mcp-suggestion");
    check(suggestion && suggestion.body.id === "mcp.other", "应使用下拉框选中的组件入口");
    check(JSON.stringify(suggestion.body.roots) === JSON.stringify(["/work"]), "应保留表单 roots");
    check(added.every((c) => MUTATIONS.indexOf(c.url) < 0), "选择入口不能写 MCP 配置");
  });

  if (failures.length) {
    console.error("控制台 MCP 组件填充测试失败：\n  " + failures.join("\n  "));
  } else {
    console.log("控制台 MCP 组件填充测试：" + passed + " 项全部通过");
  }
})();
