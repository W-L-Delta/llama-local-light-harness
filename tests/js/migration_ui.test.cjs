// migration_ui.test.cjs —— 配置迁移 UI 的交互（Node + vm，最小 DOM/网络桩）
// 运行：node tests/js/migration_ui.test.cjs
// 重点：页面加载不 POST；预检只读；应用前预览并提示备份；成功刷新；失败显示错误。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.join(__dirname, "..", "..", "panel", "assets", "ui");
const coreCode = fs.readFileSync(path.join(root, "migration-core.js"), "utf8");
const uiCode = fs.readFileSync(path.join(root, "migration.js"), "utf8");

let passed = 0;
const pending = [];
function check(name, fn) {
  const result = fn();
  pending.push(Promise.resolve(result).then(
    () => { passed++; },
    (err) => { console.error(`FAIL ${name}: ${err.message}`); process.exitCode = 1; }
  ));
}

function makeEl() {
  return {
    hidden: false, disabled: false, textContent: "", innerHTML: "",
    classList: { toggle() {} },
    listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
  };
}

function load(handler) {
  const els = {};
  const ids = ["migrationDryRun", "migrationApply", "migrationError", "migrationPreview",
    "migrationSummary", "migrationWarnings", "migrationCards", "migrationTools",
    "migrationBackup", "migrationVerify", "migrationNotice", "migrationDetect",
    "migrationStatus", "migrationCard"];
  ids.forEach((id) => { els[id] = makeEl(); });
  els.migrationPreview.hidden = true;
  els.migrationError.hidden = true;
  els.migrationNotice.hidden = true;
  const calls = { api: [], confirm: [], refresh: 0, toast: [] };
  const sandbox = {
    window: { I18N: { getLang: () => "zh", isEnglish: () => false } },
    state: { data: { models: {
      base: { role: "base", label: "base 卡", schema_version: 1,
        schema_supported_version: 2, schema_needs_migration: true },
    } } },
    $: (sel) => els[String(sel).replace(/^#/, "")] || null,
    T: (s, vars) => {
      let out = String(s);
      if (vars) Object.keys(vars).forEach((k) => { out = out.split("{" + k + "}").join(String(vars[k])); });
      return out;
    },
    esc: (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch])),
    toast: (msg, err) => { calls.toast.push([msg, !!err]); },
    confirm: (msg) => { calls.confirm.push(msg); return true; },
    refresh: async () => { calls.refresh++; },
    api: async (url, opts) => {
      const body = opts && opts.body ? JSON.parse(opts.body) : {};
      calls.api.push({ url: url, body: body });
      return handler(url, body, calls);
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(coreCode, sandbox, { filename: "migration-core.js" });
  vm.runInContext(uiCode, sandbox, { filename: "migration.js" });
  return { sandbox, els, calls };
}

const PREVIEW = {
  ok: true, changed: false, sections: ["gpu"],
  plan: { gpu: { trust: "t2", schema_version: "2" } },
  notes: ["trust:standard→t2"],
};
const APPLIED = {
  ok: true, changed: true, sections: ["gpu"],
  plan: { gpu: { trust: "t2", schema_version: "2" } },
  notes: ["trust:standard→t2"],
  backup: { required: true, performed: true, directory: "C:/bak", verified: true },
  verification: { performed: true, ok: true, errors: [] },
};

check("检测提示来自 state；页面加载不调用迁移接口", async () => {
  const env = load(async () => PREVIEW);
  env.sandbox.renderMigrationUi();
  assert.strictEqual(env.els.migrationNotice.hidden, false);
  assert.ok(env.els.migrationDetect.textContent.includes("旧 schema"));
  assert.ok(env.els.migrationStatus.textContent.includes("需迁移"));
  assert.strictEqual(env.calls.api.length, 0, "加载只读 state，不应 POST");
  env.sandbox.state.data.models.base.schema_version = 2;
  env.sandbox.state.data.models.base.schema_needs_migration = false;
  env.sandbox.renderMigrationUi();
  assert.strictEqual(env.els.migrationNotice.hidden, true);
  assert.ok(env.els.migrationStatus.textContent.includes("最新"));
  assert.strictEqual(env.calls.api.length, 0);
});

check("只读预检：POST {}，展示结果且不 refresh/不确认", async () => {
  const env = load(async () => PREVIEW);
  env.sandbox.renderMigrationUi();
  await env.els.migrationDryRun.listeners.click();
  assert.strictEqual(env.calls.api.length, 1);
  assert.strictEqual(env.calls.api[0].url, "/api/config/migrate");
  assert.deepStrictEqual(env.calls.api[0].body, {});
  assert.strictEqual(env.els.migrationPreview.hidden, false);
  assert.ok(env.els.migrationSummary.textContent.includes("预检发现"));
  assert.ok(env.els.migrationCards.innerHTML.includes("trust"));
  assert.strictEqual(env.calls.confirm.length, 0);
  assert.strictEqual(env.calls.refresh, 0);
  assert.strictEqual(env.els.migrationError.hidden, true);
});

check("应用：先确认（含备份提示），再 POST apply=true，成功 refresh", async () => {
  const env = load(async (url, body) => (body.apply ? APPLIED : PREVIEW));
  env.sandbox.renderMigrationUi();
  await env.els.migrationDryRun.listeners.click();
  await env.els.migrationApply.listeners.click();
  assert.strictEqual(env.calls.api.length, 2);
  assert.strictEqual(env.calls.api[0].body.apply, undefined);
  assert.deepStrictEqual(env.calls.api[1].body, { apply: true });
  assert.strictEqual(env.calls.confirm.length, 1);
  assert.ok(env.calls.confirm[0].includes("备份"), "确认框要说明应用前先备份");
  assert.strictEqual(env.calls.refresh, 1);
  assert.ok(env.els.migrationSummary.textContent.includes("已应用迁移"));
  assert.ok(env.els.migrationBackup.textContent.includes("已备份"));
  assert.strictEqual(env.els.migrationError.hidden, true);
});

check("未预览直接点应用：先自动做只读预检，再确认并应用", async () => {
  const env = load(async (url, body) => (body.apply ? APPLIED : PREVIEW));
  env.sandbox.renderMigrationUi();
  await env.els.migrationApply.listeners.click();
  assert.strictEqual(env.calls.api.length, 2);
  assert.deepStrictEqual(env.calls.api[0].body, {});
  assert.deepStrictEqual(env.calls.api[1].body, { apply: true });
  assert.strictEqual(env.calls.confirm.length, 1);
  assert.ok(env.calls.confirm[0].includes("备份"));
  assert.strictEqual(env.calls.refresh, 1);
});

check("预检失败显示错误且不抛到页面外", async () => {
  const env = load(async () => { throw new Error("后端不可用"); });
  env.sandbox.renderMigrationUi();
  await env.els.migrationDryRun.listeners.click();
  assert.strictEqual(env.calls.api.length, 1);
  assert.strictEqual(env.els.migrationError.hidden, false);
  assert.ok(env.els.migrationError.textContent.includes("迁移预检失败：后端不可用"));
  assert.strictEqual(env.els.migrationPreview.hidden, true);
  assert.strictEqual(env.calls.refresh, 0);
});

check("应用失败显示错误，不 refresh，保留错误文案", async () => {
  const env = load(async (url, body) => {
    if (!body.apply) return PREVIEW;
    throw new Error("写入失败");
  });
  env.sandbox.renderMigrationUi();
  await env.els.migrationDryRun.listeners.click();
  await env.els.migrationApply.listeners.click();
  assert.strictEqual(env.calls.api.length, 2);
  assert.strictEqual(env.calls.refresh, 0);
  assert.strictEqual(env.els.migrationError.hidden, false);
  assert.ok(env.els.migrationError.textContent.includes("迁移失败：写入失败"));
});

check("没有可迁移项时不弹确认、不 POST apply", async () => {
  const empty = { ok: true, changed: false, sections: [], plan: {}, notes: [] };
  const env = load(async () => empty);
  env.sandbox.renderMigrationUi();
  await env.els.migrationDryRun.listeners.click();
  assert.strictEqual(env.calls.api.length, 1);
  await env.els.migrationApply.listeners.click();
  assert.strictEqual(env.calls.api.length, 1, "没有 pending 不应再发 apply");
  assert.strictEqual(env.calls.confirm.length, 0);
});

check("最终字段兼容：引用对象、removed/added、note、verified=null 都能展示", async () => {
  const rich = {
    ok: true, changed: false, sections: ["gpu"],
    plan: { gpu: { tools_mcp: "mcp_a" } },
    cards: [{
      role: "base", section: "gpu", oldSchemaVersion: 1, newSchemaVersion: 2,
      schemaChanged: true, fields: [{ key: "tools_mode", old: "custom", new: "custom" }],
      tools: {
        cardKind: "legacy", converted: true,
        references: [{ role: "base", section: "gpu", field: "tools_custom",
          old: "mcp__srv__a", new: "mcp__srv__a", kind: "mcp", status: "kept",
          note: "tools_custom→tools_mcp" }],
        renamed: [{ field: "tools_custom", old: "grep", new: "search_text",
          kind: "tool", status: "renamed" }],
        custom: { ids: ["custom_a"], preserved: ["custom_a"], removed: ["custom_old"],
          added: ["custom_new"], missing: [] },
        mcp: { ids: ["mcp_a"], preserved: [], removed: [], added: [], missing: [] },
        surface: { before: ["grep"], after: ["search_text"], changed: true,
          added: ["search_text"], removed: ["grep"], known: true, message: "" },
        warnings: [],
      },
    }],
    backup: { required: true, performed: false, verified: null },
  };
  const env = load(async () => rich);
  env.sandbox.renderMigrationUi();
  await env.els.migrationDryRun.listeners.click();
  const html = env.els.migrationCards.innerHTML;
  assert.ok(html.includes("search_text"));
  assert.ok(html.includes("tools_custom→tools_mcp"));
  assert.ok(html.includes("custom_old") && html.includes("custom_new"));
  assert.ok(html.includes("旧卡转五维"));
  assert.ok(!html.includes("[object Object]"), "引用对象必须格式化成文本");
  const backup = env.sandbox.migBackupText({ performed: true, verified: null,
    path: "C:/bak/a.ini" });
  assert.ok(backup.includes("未提供"), "verified=null 不能显示成失败");
  assert.ok(backup.includes("C:/bak/a.ini"));
});

Promise.all(pending).then(() => {
  if (process.exitCode) console.error(`失败：${passed} 项通过`);
  else console.log(`全部通过：${passed} 项`);
});
