// migration_core.test.cjs —— 配置迁移预检纯数据（Node + vm，不碰 DOM）
// 运行：node tests/js/migration_core.test.cjs
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const corePath = path.join(__dirname, "..", "..", "panel", "assets", "ui", "migration-core.js");
globalThis.window = {};
vm.runInThisContext(fs.readFileSync(corePath, "utf8"), { filename: "migration-core.js" });
const C = globalThis.window.TLConfigMigrationCore;

let passed = 0;
function check(name, fn) {
  try {
    fn();
    passed++;
  } catch (err) {
    console.error(`FAIL ${name}: ${err.message}`);
    process.exitCode = 1;
  }
}

check("旧 schema_version 检测：版本/标志/缺字段/空槽", () => {
  const data = {
    models: {
      base: { role: "base", label: "base 卡", schema_version: 1,
        schema_supported_version: 2, schema_needs_migration: true },
      qwen: { role: "qwen", label: "Qwen", schema_version: 2,
        schema_supported_version: 2, schema_needs_migration: false },
      legacy: { role: "legacy", label: "旧卡", schema_version: "1",
        schema_supported_version: "2" },
      flagOnly: { role: "flagOnly", label: "只给标志", schema_needs_migration: true },
      unknown: { role: "unknown", label: "没有字段" },
      empty: { role: "empty", empty: true, schema_version: 1,
        schema_supported_version: 2, schema_needs_migration: true },
    },
  };
  const out = C.detectLegacy(data);
  assert.strictEqual(out.needs, true);
  assert.deepStrictEqual(out.rows.map((r) => r.role), ["base", "empty", "flagOnly", "legacy"]);
  assert.strictEqual(out.rows.find((r) => r.role === "legacy").version, 1);
  assert.strictEqual(out.rows.find((r) => r.role === "empty").empty, undefined,
    "空槽也是配置卡段，不丢检测");
  const clean = C.detectLegacy({ models: { a: { schema_version: 2, schema_supported_version: 2 } } });
  assert.strictEqual(clean.needs, false);
  assert.strictEqual(clean.count, 0);
  assert.strictEqual(C.detectLegacy(null).needs, false);
  assert.strictEqual(C.detectLegacy({}).count, 0);
});

check("兼容旧响应：只有 plan/notes 也能生成待迁移项（旧值缺失）", () => {
  const resp = {
    ok: true, changed: false, sections: ["gpu"],
    plan: { gpu: { trust: "t2", trust_base: "t2", schema_version: "2", trust_ask: "" } },
    notes: ["trust:standard→t2", "gpu: schemaVersion 1→2"],
  };
  const out = C.describePreview(resp);
  assert.strictEqual(out.pending, true);
  assert.strictEqual(out.changed, false);
  assert.deepStrictEqual(out.sections, ["gpu"]);
  assert.strictEqual(out.planRows.length, 4);
  assert.deepStrictEqual(out.planRows[0], { section: "gpu", key: "trust", value: "t2" });
  assert.deepStrictEqual(out.notes, ["trust:standard→t2", "gpu: schemaVersion 1→2"]);
  assert.strictEqual(out.cards.length, 0);
  assert.strictEqual(out.tools, null);
  assert.strictEqual(out.backup, null);
  assert.strictEqual(out.verification, null);
  assert.deepStrictEqual(out.warnings, []);
});

check("缺失 sections 时从 plan 键推导；plan 为空则 pending=false", () => {
  const out = C.describePreview({ ok: true, changed: false, plan: { gpu: { trust: "t2" } } });
  assert.deepStrictEqual(out.sections, ["gpu"]);
  assert.strictEqual(out.pending, true);
  const none = C.describePreview({ ok: true, changed: false, sections: [], plan: {}, notes: [] });
  assert.strictEqual(none.pending, false);
});

check("扩展响应：cards 逐字段旧→新、schema 版本、卡片/工具警告合并去重", () => {
  const resp = {
    ok: true, changed: false, sections: ["gpu"],
    plan: { gpu: { trust: "t2", tools_mode: "standard" } },
    notes: ["trust:standard→t2"],
    warnings: ["top-warn", "same-warn"],
    cards: [{
      role: "base", section: "gpu", oldSchemaVersion: 1, newSchemaVersion: 2,
      schemaChanged: true, schemaVersionValid: true,
      fields: [
        { key: "trust", old: "standard", new: "t2" },
        { key: "trust_ask", old: "risk", new: "" },
        { key: "schema_version", old: null, new: "2" },
      ],
      warnings: ["same-warn", "card-warn"],
      tools: {
        references: [{ field: "tools_mode", old: "legacy", new: "standard", kind: "mode", status: "renamed" }],
        aliases: { legacy: "standard" },
        renamed: ["legacy"],
        custom: { ids: ["custom_a"], preserved: ["custom_a"], missing: ["custom_b"] },
        mcp: { ids: ["mcp_a"], preserved: [], missing: ["mcp_b"] },
        surface: { before: ["read_file"], after: ["read_file", "write_file"],
          added: ["write_file"], removed: [], changed: true, known: true },
        warnings: ["tool-warn"],
      },
    }],
    tools: { warnings: ["top-tool-warn"], references: [] },
  };
  const out = C.describePreview(resp);
  assert.strictEqual(out.pending, true);
  assert.strictEqual(out.cards.length, 1);
  const card = out.cards[0];
  assert.strictEqual(card.role, "base");
  assert.strictEqual(card.section, "gpu");
  assert.strictEqual(card.schemaChanged, true);
  assert.strictEqual(card.oldSchemaVersion, "1");
  assert.strictEqual(card.newSchemaVersion, "2");
  assert.deepStrictEqual(card.fields[0], { key: "trust", old: "standard", new: "t2", status: "" });
  assert.strictEqual(card.fields[1].new, "");
  assert.strictEqual(card.fields[2].old, "");
  assert.deepStrictEqual(out.warnings,
    ["top-warn", "same-warn", "card-warn", "tool-warn", "top-tool-warn"]);
  const tools = card.tools;
  assert.strictEqual(tools.references[0].status, "renamed");
  assert.deepStrictEqual(tools.aliases, ["legacy → standard"]);
  assert.deepStrictEqual(tools.surface.before, ["read_file"]);
  assert.deepStrictEqual(tools.surface.after, ["read_file", "write_file"]);
  assert.deepStrictEqual(tools.surface.added, ["write_file"]);
  assert.deepStrictEqual(tools.surface.removed, []);
  assert.strictEqual(tools.surface.changed, true);
  assert.strictEqual(tools.surface.known, true);
  assert.deepStrictEqual(tools.custom, {
    ids: ["custom_a"], preserved: ["custom_a"], removed: [], added: [], missing: ["custom_b"],
  });
  assert.deepStrictEqual(tools.mcp, {
    ids: ["mcp_a"], preserved: [], removed: [], added: [], missing: ["mcp_b"],
  });
  assert.deepStrictEqual(tools.renamed, ["legacy"]);
});

check("后端最终语义：引用对象数组、note、cardKind/converted、verified=null", () => {
  const out = C.describePreview({
    ok: true, changed: false, plan: { gpu: { tools_mcp: "mcp_a" } },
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
        deleted: [], invalid: [], unresolved: [], aliases: [],
        custom: { ids: ["custom_a"], preserved: ["custom_a"], removed: ["custom_old"],
          added: ["custom_new"], missing: [] },
        mcp: { ids: ["mcp_a"], preserved: ["mcp_a"], removed: [], added: [], missing: [] },
        surface: { before: ["grep", "recall_context"], after: ["search_text", "recall_context"],
          changed: true, added: ["search_text"], removed: ["grep"], known: true, message: "" },
        warnings: [],
      },
    }],
    backup: { required: true, performed: false, verified: null },
  });
  const tools = out.cards[0].tools;
  assert.strictEqual(tools.cardKind, "legacy");
  assert.strictEqual(tools.converted, true);
  assert.strictEqual(tools.references[0].note, "tools_custom→tools_mcp");
  assert.strictEqual(tools.references[0].status, "kept");
  assert.deepStrictEqual(tools.renamed, [{
    role: "", section: "", field: "tools_custom", old: "grep", new: "search_text",
    kind: "tool", status: "renamed", note: "",
  }]);
  assert.deepStrictEqual(tools.custom, {
    ids: ["custom_a"], preserved: ["custom_a"], removed: ["custom_old"],
    added: ["custom_new"], missing: [],
  });
  assert.deepStrictEqual(tools.surface.before, ["grep", "recall_context"]);
  assert.strictEqual(out.backup.verified, null, "null 表示回调未返回路径，不能当失败");
});

check("surface.changed=null 表示无法确定，不能当成 false", () => {
  const out = C.describePreview({
    ok: true, changed: false, plan: {},
    tools: { surface: { before: [], after: [], added: [], removed: [], changed: null, known: false,
      message: "无法解析" } },
  });
  assert.strictEqual(out.tools.surface.changed, null);
  assert.strictEqual(out.tools.surface.known, false);
  assert.strictEqual(out.tools.surface.message, "无法解析");
  assert.strictEqual(out.pending, false);
});

check("仅工具引用/改名/删除/工具面变化也会让 pending=true", () => {
  const base = { ok: true, changed: false, plan: {}, sections: [] };
  assert.strictEqual(C.describePreview(Object.assign({}, base, {
    tools: { references: [{ field: "tools_custom", old: "a", new: "b", status: "renamed" }] },
  })).pending, true);
  assert.strictEqual(C.describePreview(Object.assign({}, base, {
    tools: { renamed: ["old"] },
  })).pending, true);
  assert.strictEqual(C.describePreview(Object.assign({}, base, {
    tools: { surface: { before: ["a"], after: ["b"], changed: true } },
  })).pending, true);
  assert.strictEqual(C.describePreview(Object.assign({}, base, {
    tools: { references: [{ field: "tools_custom", old: "a", new: "a", status: "kept" }] },
  })).pending, false, "status=kept 不算变更");
  assert.strictEqual(C.describePreview(Object.assign({}, base, {
    cards: [{ role: "x", section: "x", schemaChanged: true, fields: [] }],
  })).pending, true);
});

check("apply 响应：changed/backup/verification 原样归一化", () => {
  const out = C.describePreview({
    ok: true, changed: true, sections: ["gpu"], plan: { gpu: { trust: "t2" } }, notes: [],
    backup: { required: true, performed: true, directory: "C:/bak", path: "",
      verified: true, rollback: "C:/bak/rollback.ini" },
    verification: { performed: true, ok: false, errors: ["trust 未写入"] },
  });
  assert.strictEqual(out.changed, true);
  assert.strictEqual(out.pending, true);
  assert.deepStrictEqual(out.backup, {
    required: true, performed: true, directory: "C:/bak", path: "",
    verified: true, rollback: "C:/bak/rollback.ini", error: "",
  });
  assert.strictEqual(out.verification.performed, true);
  assert.strictEqual(out.verification.ok, false);
  assert.deepStrictEqual(out.verification.errors, ["trust 未写入"]);
  assert.strictEqual(out.verification.checks, null);
  assert.deepStrictEqual(out.verification.secretRefFields, []);
  const failed = C.describePreview({
    ok: true, changed: false, plan: {}, backup: { required: true, performed: false, error: "磁盘只读" },
  });
  assert.strictEqual(failed.backup.performed, false);
  assert.strictEqual(failed.backup.error, "磁盘只读");
  assert.ok(failed.warnings.includes("磁盘只读"), "备份错误也要进入警告汇总");
});

check("空/畸形输入不抛异常，值转文本安全", () => {
  const out = C.describePreview(null);
  assert.strictEqual(out.pending, false);
  assert.strictEqual(out.ok, true);
  assert.strictEqual(C.describePreview("bad").pending, false);
  assert.strictEqual(C.describePreview({ cards: "not-array" }).cards.length, 0);
  assert.strictEqual(C.valueText(0), "0");
  assert.strictEqual(C.valueText(false), "false");
  assert.strictEqual(C.valueText(null), "");
  assert.strictEqual(C.valueText({ a: 1 }), "{\"a\":1}");
  assert.strictEqual(C.detectLegacy({ models: "bad" }).needs, false);
});

if (process.exitCode) {
  console.error(`失败：${passed} 项通过`);
} else {
  console.log(`全部通过：${passed} 项`);
}
