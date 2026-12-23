// session_authority_2026_12_23.test.cjs —— 权限菜单 / 工作区流程改走专用校验接口（node + vm）
//
// 钉住：🔒 权限切换必须先 POST /api/session/perm 成功再改本地状态（失败不改）；
// 总工作区 / 新建 / 迁移 / 启动补全都经 POST /api/workspaces 落盘，失败回滚 state。
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const CHAT = path.join(ROOT, "web", "assets", "chat");
const readChat = (name) => fs.readFileSync(path.join(CHAT, name), "utf8");
const flush = async () => { for (let i = 0; i < 6; i += 1) await new Promise((r) => setTimeout(r, 0)); };

let passed = 0;
const failures = [];
async function check(name, fn) {
  try { await fn(); passed += 1; }
  catch (e) { failures.push(name + ": " + (e.stack || e.message)); }
}

function t(s, params) {
  return params ? String(s).replace(/\{(\w+)\}/g, (m, k) => (k in params ? String(params[k]) : m)) : String(s);
}

// ------------------------------------------------------------------ 权限菜单沙箱
function fakeEl(tag) {
  const el = {
    tagName: String(tag || "div").toUpperCase(),
    className: "", style: {}, children: [], _handlers: {}, _attrs: {},
    textContent: "", title: "", innerHTML: "", offsetWidth: 200, offsetHeight: 120,
    classList: { toggle(k, on) { el._toggled = el._toggled || {}; el._toggled[k] = !!on; } },
    setAttribute(k, v) { el._attrs[k] = String(v); },
    getAttribute(k) { return el._attrs[k]; },
    addEventListener(type, fn) { el._handlers[type] = fn; },
    appendChild(c) { el.children.push(c); return c; },
    focus() {},
    contains() { return false; },
    getBoundingClientRect() { return { left: 10, top: 500, bottom: 530, right: 60 }; },
    querySelector(sel) {
      if (sel === "small") { el._small = el._small || { textContent: "" }; return el._small; }
      return null;
    },
  };
  return el;
}

function permEnv(opts) {
  const o = opts || {};
  const conv = { id: "c1", title: "会话", perm: o.perm || "off", model: "qwen" };
  const state = { workspaces: [{ id: "w1", folder: "D:/ws", convs: [conv] }], activeWs: "w1", activeConv: "c1" };
  const menu = fakeEl("div");
  menu.style.display = "none";
  const btn = fakeEl("button");
  const calls = [], toasts = [], saved = [], approvals = [], chips = [], dialogs = [];
  const created = [];
  const sandbox = {
    console, state,
    I18N: { t },
    navigator: { userAgent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64)" },
    $: (id) => (id === "permMenu" ? menu : (id === "btnPerm" ? btn : null)),
    document: {
      addEventListener() {},
      createElement(tag) { const el = fakeEl(tag); created.push(el); return el; },
      activeElement: null,
    },
    toast: (m) => toasts.push(m),
    save: () => saved.push(JSON.parse(JSON.stringify(conv))),
    dialog: async (d) => { dialogs.push(d); return o.dialog === undefined ? true : o.dialog; },
    loadApproval: async (cid) => { approvals.push(cid); },
    updatePermChip: () => chips.push(1),
    approvalGrants: () => [],
    conv: () => conv,
    findConv: (id) => (id === conv.id ? conv : null),
    ws: () => state.workspaces[0],
    modelCatalog: o.catalog || [{ id: "qwen", tools_level: o.ceiling || "full" }],
    modelId: "qwen",
    apiPost: async (url, body) => {
      calls.push({ url, body: JSON.parse(JSON.stringify(body)), permAtCall: conv.perm, rootAtCall: state.settings && state.settings.rootWorkspace });
      if (o.fail && url === o.fail) throw new Error(o.failMessage || "服务端拒绝");
      if (url === "/api/session/perm") return { ok: true, conv: body.conv, perm: body.perm };
      return { ok: true };
    },
    apiGet: async (url) => {
      calls.push({ url, body: null, get: true });
      return { conv: "c1", grants: [], asked: [] };
    },
    setTimeout, clearTimeout,
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(readChat("tools-policy.js"), sandbox, { filename: "tools-policy.js" });
  sandbox.window.toolCfg = { level: o.level || "read", tools: [], workspace: "D:/ws", max_rounds: 50 };
  return { sandbox, conv, state, menu, btn, calls, toasts, saved, approvals, chips, dialogs, created };
}

function menuItem(env, label) {
  const hit = env.created.filter((el) => String(el.innerHTML || "").includes(label) && !String(el.innerHTML).includes("这张卡上限"));
  assert.ok(hit.length, "菜单里应有「" + label + "」项");
  return hit[hit.length - 1];
}

async function permTests() {
  await check("权限切换：先 POST /api/session/perm 成功再改本地 perm，并清理旧批准", async () => {
    const env = permEnv({ perm: "off" });
    env.sandbox.window.openPermMenu();
    const it = menuItem(env, "只读");
    assert.ok(!/\bdisabled\b/.test(it.className), "只读项应可点");
    await it._handlers.click();
    await flush();
    const permCall = env.calls.find((c) => c.url === "/api/session/perm");
    assert.ok(permCall, "必须调用 /api/session/perm");
    assert.deepStrictEqual(permCall.body, { conv: "c1", perm: "read" });
    assert.strictEqual(permCall.permAtCall, "off", "调用接口时本地 perm 还没改（先服务端后本地）");
    assert.strictEqual(env.conv.perm, "read", "成功后本地 perm 更新");
    assert.ok(env.calls.some((c) => c.url === "/api/tools/confirm/revoke" && c.body.conv === "c1"),
      "换档位要作废旧批准");
    assert.strictEqual(env.conv.autoApprove.length, 0);
    assert.strictEqual(env.saved.length, 1, "成功后 save()");
    assert.ok(env.calls.some((c) => c.url === "/api/tools/approval?conv=c1"),
      "成功后 loadApproval(c1)");
    assert.ok(String(env.btn.textContent).includes("只读"), "成功后 updatePermChip() 刷新按钮");
    assert.ok(env.toasts.some((m) => m.includes("只读")), "成功提示显示实际档位");
  });

  await check("权限切换失败：toast 报错且本地 perm/autoApprove/save 都不动", async () => {
    const env = permEnv({ perm: "off", fail: "/api/session/perm", failMessage: "这张模型卡的工具上限是 read" });
    env.conv.autoApprove = ["run_command"];
    env.sandbox.window.openPermMenu();
    const it = menuItem(env, "可写");
    await it._handlers.click();
    await flush();
    assert.strictEqual(env.conv.perm, "off", "失败不能改本地 perm");
    assert.deepStrictEqual(env.conv.autoApprove, ["run_command"], "失败不清理旧批准");
    assert.strictEqual(env.saved.length, 0, "失败不保存");
    assert.ok(env.calls.every((c) => !String(c.url).startsWith("/api/tools/approval")), "失败不重拉批准");
    assert.ok(env.calls.every((c) => c.url !== "/api/tools/confirm/revoke"), "失败不撤销批准");
    assert.ok(env.toasts.some((m) => m.includes("保存失败") && m.includes("上限")), "失败要 toast 服务端原因");
  });

  await check("权限菜单：卡上限之上的档位仍灰掉不可点；full 需确认", async () => {
    const env = permEnv({ perm: "off", ceiling: "read", dialog: false });
    env.sandbox.window.openPermMenu();
    const full = menuItem(env, "完全");
    assert.ok(/\bdisabled\b/.test(full.className), "卡上限 read 时 full 必须禁用");
    await full._handlers.click();
    await flush();
    assert.strictEqual(env.calls.length, 0, "禁用档位不调接口");
    assert.strictEqual(env.conv.perm, "off");

    const env2 = permEnv({ perm: "off", ceiling: "full", dialog: false });
    env2.sandbox.window.openPermMenu();
    await menuItem(env2, "完全")._handlers.click();
    await flush();
    assert.strictEqual(env2.dialogs.length, 1, "full 先弹确认");
    assert.strictEqual(env2.calls.length, 0, "取消确认不调接口");
    assert.strictEqual(env2.conv.perm, "off");
  });
}

// ------------------------------------------------------------------ 工作区沙箱
function wsEnv(opts) {
  const o = opts || {};
  const state = {
    settings: { rootWorkspace: o.root === undefined ? "D:/root" : o.root },
    workspaces: JSON.parse(JSON.stringify(o.workspaces || [
      { id: "w1", name: "工作区", folder: "D:/root/ws1", legacy: false, convs: [{ id: "c1", title: "会话" }] },
    ])),
    activeWs: o.activeWs || "w1", activeConv: o.activeConv || "c1",
  };
  const calls = { api: [], fetch: [], toasts: [], saved: 0, renders: 0, wsRenders: 0 };
  let uidSeq = 0;
  const newConv = () => ({ id: "c-new-" + (++uidSeq), title: "新会话" });
  const normPath = (p) => String(p || "").replace(/\\/g, "/").toLowerCase().replace(/\/+$/, "");
  const sandbox = {
    console, state,
    I18N: { t },
    esc: (s) => String(s),
    fieldHTML: () => "",
    pickFolder: async () => "",
    toast: (m) => calls.toasts.push(String(m)),
    save: () => { calls.saved += 1; },
    flush: async () => {},
    renderAll: () => { calls.renders += 1; },
    renderWs: () => { calls.wsRenders += 1; },
    renderConvs: () => {},
    renderHeader: () => {},
    clearAttachments: () => {},
    wsNameText: (w) => (w && w.name) || "工作区",
    LEGACY_DEFAULTS: { wsDefault: "默认工作区", wsName: "工作区", convTitle: "新会话", copySuffix: "（副本）" },
    normPath,
    newConv,
    newWs: (name, folder) => ({ id: "w-new-" + (++uidSeq), name, folder, legacy: false, convs: [newConv()] }),
    apiPost: async (url, body) => {
      calls.api.push({ url, body: JSON.parse(JSON.stringify(body)),
        rootAtCall: state.settings.rootWorkspace,
        folders: state.workspaces.map((w) => w.folder) });
      if (o.failApi) throw new Error(o.failMessage || "工作区目录必须在总工作区或默认工作区内");
      if (url === "/api/workspaces") {
        return { ok: true, rootWorkspace: body.rootWorkspace || state.settings.rootWorkspace };
      }
      return { ok: true };
    },
    apiGet: async (url) => {
      calls.fetch.push({ url, method: "GET" });
      const q = decodeURIComponent(String(url).split("path=")[1] || "");
      return { entries: [], path: q, exists: true };
    },
    fetch: async (url, init) => {
      const body = init && init.body ? JSON.parse(init.body) : {};
      calls.fetch.push({ url, method: "POST", body });
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    },
    setTimeout, clearTimeout,
    dialog: async (d) => {
      if (d && typeof d.onOpen === "function") {
        try { d.onOpen({ querySelector: () => ({}) }, () => {}); } catch (e) { /* 仅建对话框 */ }
      }
      if (o.dialogResult !== undefined) return typeof o.dialogResult === "function" ? o.dialogResult(d) : o.dialogResult;
      return null;
    },
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(readChat("workspaces.js"), sandbox, { filename: "workspaces.js" });
  return { sandbox, state, calls };
}

async function wsTests() {
  await check("applyRoot：先 POST rootWorkspace（此时内存还没改），再迁移并 POST workspaces，最后 save/render", async () => {
    const env = wsEnv({ root: "D:/oldroot", workspaces: [
      { id: "w1", name: "工作区", folder: "D:/oldroot/ws1", legacy: false, convs: [{ id: "c1" }] },
    ] });
    env.sandbox.dialog = async (d) => {
      if (d && typeof d.onOpen === "function") { try { d.onOpen({ querySelector: () => ({}) }, () => {}); } catch (e) {} }
      return { ids: [0] };   // 勾选迁移
    };
    await env.sandbox.window.applyRoot("D:/newroot");
    const api = env.calls.api;
    assert.ok(api.length >= 2, "至少两次 /api/workspaces：" + api.length);
    assert.strictEqual(api[0].url, "/api/workspaces");
    assert.deepStrictEqual(api[0].body, { rootWorkspace: "D:/newroot" });
    assert.strictEqual(api[0].rootAtCall, "D:/oldroot", "root POST 成功前内存 root 不变");
    assert.strictEqual(env.state.settings.rootWorkspace, "D:/newroot");
    const move = env.calls.fetch.find((c) => c.url === "/api/fs/move");
    assert.ok(move, "迁移要调用 /api/fs/move");
    assert.deepStrictEqual(move.body, { src: "D:/oldroot/ws1", dst: "D:/newroot/工作区" });
    assert.strictEqual(env.state.workspaces[0].folder, "D:/newroot/工作区");
    assert.strictEqual(env.state.workspaces[0].legacy, false);
    const last = api[api.length - 1];
    assert.deepStrictEqual(last.body, { workspaces: [
      { id: "w1", name: "工作区", folder: "D:/newroot/工作区", legacy: false },
    ] });
    assert.ok(env.calls.saved >= 1, "持久化后 save()");
    assert.ok(env.calls.renders >= 1, "renderAll()");
  });

  await check("applyRoot：旧路径工作区未迁移时随 workspaces 提交原 folder/legacy=true", async () => {
    const env = wsEnv({ root: "D:/oldroot", workspaces: [
      { id: "w1", name: "工作区", folder: "D:/oldroot/ws1", legacy: false, convs: [{ id: "c1" }] },
    ] });
    await env.sandbox.window.applyRoot("D:/newroot");   // dialog 默认 null = 都不迁移
    const api = env.calls.api;
    assert.strictEqual(api[0].body.rootWorkspace, "D:/newroot");
    const last = api[api.length - 1];
    assert.deepStrictEqual(last.body.workspaces, [
      { id: "w1", name: "工作区", folder: "D:/oldroot/ws1", legacy: false },
    ], "客户端只报当前 folder/legacy；服务端按「保持磁盘原值」接受并标 legacy");
    assert.ok(env.calls.fetch.every((c) => !String(c.url).includes("/api/fs/move")), "未勾选不移动目录");
  });

  await check("createWorkspace：先入 state 再 POST 新工作区字段；成功后 save/render", async () => {
    const env = wsEnv({ root: "D:/root" });
    const w = await env.sandbox.window.createWorkspace("新工作区");
    const call = env.calls.api.find((c) => c.url === "/api/workspaces");
    assert.ok(call, "必须 POST /api/workspaces");
    assert.deepStrictEqual(call.body, { workspaces: [
      { id: w.id, name: "新工作区", folder: "D:/root/新工作区", legacy: false },
    ] });
    assert.strictEqual(env.state.workspaces.length, 2);
    assert.strictEqual(env.state.activeWs, w.id);
    assert.ok(env.calls.saved >= 1 && env.calls.renders >= 1);
    assert.ok(env.calls.fetch.some((c) => c.url === "/api/fs/mkdir" && c.body.path === "D:/root/新工作区"));
  });

  await check("createWorkspace 失败：toast 并回滚 state（含 active），不 save/render", async () => {
    const env = wsEnv({ root: "D:/root", failApi: true });
    let err = null;
    try { await env.sandbox.window.createWorkspace("失败"); } catch (e) { err = e; }
    assert.ok(err, "失败应抛出给调用方提示");
    assert.strictEqual(env.state.workspaces.length, 1, "半成品工作区要回滚");
    assert.strictEqual(env.state.activeWs, "w1", "activeWs 回滚");
    assert.strictEqual(env.state.activeConv, "c1");
    assert.ok(env.calls.toasts.some((m) => m.includes("创建工作区失败")), "要 toast 失败原因");
    assert.strictEqual(env.calls.saved, 0, "失败不 save");
    assert.strictEqual(env.calls.renders, 0, "失败不 renderAll");
  });

  await check("createDefaultWorkspace 失败：toast 并回滚 state", async () => {
    const env = wsEnv({ root: "D:/root", workspaces: [], failApi: true });
    let err = null;
    try { await env.sandbox.window.createDefaultWorkspace("D:/root"); } catch (e) { err = e; }
    assert.ok(err);
    assert.strictEqual(env.state.workspaces.length, 0, "默认工作区回滚");
    assert.ok(env.calls.toasts.some((m) => m.includes("创建默认工作区失败")));
  });

  await check("ensureRootAndMigrate：推断 root 时经 /api/workspaces 落盘，再持久化工作区", async () => {
    const env = wsEnv({ root: "", workspaces: [
      { id: "w1", name: "工作区", folder: "D:/root/ws1", legacy: false, convs: [{ id: "c1" }] },
    ] });
    const ok = await env.sandbox.window.ensureRootAndMigrate();
    assert.strictEqual(ok, true);
    assert.strictEqual(env.state.settings.rootWorkspace, "D:/root");
    const api = env.calls.api;
    assert.strictEqual(api[0].url, "/api/workspaces");
    assert.deepStrictEqual(api[0].body, { rootWorkspace: "D:/root" });
    const last = api[api.length - 1];
    assert.deepStrictEqual(last.body, { workspaces: [
      { id: "w1", name: "工作区", folder: "D:/root/ws1", legacy: false },
    ] });
    assert.strictEqual(env.calls.saved, 1);
  });

  await check("ensureRootAndMigrate：已有 root 时不重复写 root，但持久化缺失目录/legacy", async () => {
    const env = wsEnv({ root: "D:/root", workspaces: [
      { id: "w1", name: "工作区", folder: "D:/other/ws", legacy: false, convs: [{ id: "c1" }] },
      { id: "w2", name: "空目录", folder: "", legacy: false, convs: [{ id: "c2" }] },
    ] });
    env.state.activeWs = "w1";
    const ok = await env.sandbox.window.ensureRootAndMigrate();
    assert.strictEqual(ok, true);
    const api = env.calls.api;
    assert.ok(api.every((c) => !("rootWorkspace" in c.body)), "root 没变就不再写 root");
    const last = api[api.length - 1];
    assert.deepStrictEqual(last.body.workspaces, [
      { id: "w1", name: "工作区", folder: "D:/other/ws", legacy: true },
      { id: "w2", name: "空目录", folder: "D:/root/空目录", legacy: false },
    ]);
    assert.strictEqual(env.calls.saved, 1);
  });

  await check("ensureRootAndMigrate：首次无 root/无目录走 askRoot → applyRoot 补目录并持久化", async () => {
    const env = wsEnv({ root: "", dialogResult: "D:/picked", workspaces: [
      { id: "w1", name: "默认工作区", folder: "", legacy: false, convs: [{ id: "c1" }] },
    ] });
    const ok = await env.sandbox.window.ensureRootAndMigrate();
    assert.strictEqual(ok, true);
    assert.strictEqual(env.state.settings.rootWorkspace, "D:/picked");
    const api = env.calls.api;
    assert.deepStrictEqual(api[0].body, { rootWorkspace: "D:/picked" });
    assert.deepStrictEqual(api[api.length - 1].body, { workspaces: [
      { id: "w1", name: "默认工作区", folder: "D:/picked/默认工作区", legacy: false },
    ] });
    assert.ok(env.calls.fetch.some((c) => c.url === "/api/fs/mkdir" && c.body.path === "D:/picked/默认工作区"));
    assert.strictEqual(env.calls.saved, 1);
  });

  await check("migrateLegacyEntry：保留旧路径时也经 /api/workspaces 持久化", async () => {
    const env = wsEnv({ root: "D:/root", dialogResult: { ids: [] }, workspaces: [
      { id: "w1", name: "旧路径", folder: "D:/old/ws", legacy: true, convs: [{ id: "c1" }] },
    ] });
    const res = await env.sandbox.window.migrateLegacyEntry("D:/root");
    assert.ok(res, "返回迁移结果");
    const call = env.calls.api.find((c) => c.url === "/api/workspaces");
    assert.ok(call, "迁移后必须 POST /api/workspaces");
    assert.deepStrictEqual(call.body, { workspaces: [
      { id: "w1", name: "旧路径", folder: "D:/old/ws", legacy: true },
    ] });
    assert.strictEqual(env.calls.saved, 1);
  });

  await check("persistWorkspaces：只提交有目录的工作区（空目录不送校验）", async () => {
    const env = wsEnv({ root: "D:/root", workspaces: [
      { id: "w1", name: "有", folder: "D:/root/a", legacy: false, convs: [] },
      { id: "w2", name: "空", folder: "", legacy: false, convs: [] },
    ] });
    await env.sandbox.window.persistWorkspaces();
    const call = env.calls.api.find((c) => c.url === "/api/workspaces");
    assert.deepStrictEqual(call.body, { workspaces: [
      { id: "w1", name: "有", folder: "D:/root/a", legacy: false },
    ] });
  });
}

(async () => {
  await permTests();
  await wsTests();
  if (failures.length) {
    console.error(failures.join("\n"));
    console.error(`session_authority: ${failures.length} 项失败（通过 ${passed} 项）`);
    process.exitCode = 1;
  } else {
    console.log(`session_authority: ${passed} 项断言全部通过`);
  }
})();
