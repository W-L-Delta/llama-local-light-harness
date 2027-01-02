// my_tools_core.test.cjs —— 用 Node 直接测「我的工具」纯函数核心（不碰 DOM）
// 运行：node tests/js/my_tools_core.test.cjs （退出码 0 = 全过）
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const corePath = path.join(__dirname, "..", "..", "panel", "assets", "ui", "my-tools-core.js");
const code = fs.readFileSync(corePath, "utf8");
globalThis.window = {};
vm.runInThisContext(code, { filename: "my-tools-core.js" });
const C = globalThis.window.MyToolsCore;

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

const NAME_RE = /^custom_[a-z][a-z0-9_]{0,47}$/;

check("示例至少 3 个，全部是 custom_ 命名且默认不启用", () => {
  assert.ok(Array.isArray(C.EXAMPLES));
  assert.ok(C.EXAMPLES.length >= 3, "示例数量不足");
  const ids = new Set();
  for (const example of C.EXAMPLES) {
    assert.ok(!ids.has(example.id), "示例 id 重复: " + example.id);
    ids.add(example.id);
    const manifest = example.manifest;
    assert.ok(NAME_RE.test(manifest.name), "示例工具名不合规: " + manifest.name);
    assert.strictEqual(manifest.name.indexOf("custom_"), 0);
    assert.strictEqual(manifest.permission, "full", "示例必须显式 full 权限");
    assert.strictEqual(manifest.enabled, false, "示例不能自动启用");
    assert.strictEqual(manifest.params.type, "object");
    assert.ok(example.title && example.summary && example.risk, "示例缺说明/风险");
    assert.ok(String(example.code || "").indexOf("json.load(sys.stdin)") >= 0,
      "示例代码应按契约从 stdin 读 JSON");
    const writes = C.normalizeWrites(manifest.writes);
    const props = Object.keys(manifest.params.properties || {});
    for (const name of writes.params) {
      assert.ok(props.indexOf(name) >= 0, "writes.params 引用了不存在的参数: " + name);
    }
    assert.ok(String(example.risk).length > 10);
  }
  assert.ok(C.EXAMPLES.some((item) => C.normalizeWrites(item.manifest.writes).params.length > 0),
    "至少一个示例要如实声明写入");
  assert.ok(C.EXAMPLES.some((item) => C.normalizeWrites(item.manifest.writes).params.length === 0),
    "至少一个示例只做计算");
});

check("fromExample 强制 enabled=false 并替换成新名字", () => {
  const example = C.EXAMPLES[0];
  const base = C.fromExample(example, "custom_text_stats_2");
  assert.strictEqual(base.name, "custom_text_stats_2");
  assert.strictEqual(base.enabled, false);
  assert.strictEqual(base.permission, "full");
  assert.notStrictEqual(base, example.manifest);
  example.manifest.enabled = true;
  assert.strictEqual(C.fromExample(example, "x").enabled, false);
  example.manifest.enabled = false;
});

check("uniqueName 自动补 custom_ 前缀并避开已有名称", () => {
  assert.strictEqual(C.normalizeName("hello"), "custom_hello");
  assert.strictEqual(C.normalizeName("custom_hello"), "custom_hello");
  assert.strictEqual(C.normalizeName("  "), "");
  assert.strictEqual(C.uniqueName("custom_text_stats", []), "custom_text_stats");
  assert.strictEqual(C.uniqueName("custom_text_stats", ["custom_text_stats"]),
    "custom_text_stats_2");
  assert.strictEqual(
    C.uniqueName("custom_text_stats", ["custom_text_stats", "custom_text_stats_2"]),
    "custom_text_stats_3");
  assert.strictEqual(C.uniqueName("custom_text_stats", [], "copy"), "custom_text_stats_copy");
  assert.strictEqual(
    C.uniqueName("custom_text_stats", ["custom_text_stats_copy"], "copy"),
    "custom_text_stats_copy2");
  const longSlug = "a".repeat(48);
  const taken = ["custom_" + longSlug + "_copy"];
  const name = C.uniqueName("custom_" + longSlug, taken, "copy");
  assert.ok(NAME_RE.test(name), name);
  assert.ok(name.length <= 55, name);
  assert.ok(taken.indexOf(name) < 0);
});

check("表单转 JSON Schema 与后端 form_to_params_schema 字段一致", () => {
  const built = C.formToSchema([
    { name: "text", type: "text", required: true, description: "文本" },
    { name: "count", type: "number", required: false, description: "次数" },
    { name: "loud", type: "boolean", description: "是否大写" },
    { name: "empty", type: "text", required: false, description: "  " },
  ]);
  assert.deepStrictEqual(built.errors, []);
  assert.deepStrictEqual(built.schema, {
    type: "object",
    properties: {
      text: { type: "string", description: "文本" },
      count: { type: "number", description: "次数" },
      loud: { type: "boolean", description: "是否大写" },
      empty: { type: "string" },
    },
    required: ["text"],
  });
  assert.deepStrictEqual(C.formToSchema([]).schema, { type: "object", properties: {} });
});

check("表单校验覆盖非法名称、重复名称与非法类型", () => {
  assert.strictEqual(C.formToSchema([{ name: "bad name", type: "text" }]).errors[0].code,
    "name_invalid");
  assert.strictEqual(C.formToSchema([{ name: "", type: "text" }]).errors[0].code,
    "name_invalid");
  assert.strictEqual(
    C.formToSchema([{ name: "a", type: "text" }, { name: "a", type: "number" }]).errors[0].code,
    "name_duplicate");
  assert.strictEqual(C.formToSchema([{ name: "a", type: "integer" }]).errors[0].code,
    "type_invalid");
});

check("schemaToForm 只接受简单顶层属性，可往返", () => {
  const schema = {
    type: "object",
    properties: {
      text: { type: "string", description: "文本" },
      loud: { type: "boolean" },
      count: { type: "number" },
    },
    required: ["text"],
  };
  const conv = C.schemaToForm(schema);
  assert.strictEqual(conv.ok, true);
  assert.deepStrictEqual(conv.items, [
    { name: "text", type: "text", required: true, description: "文本" },
    { name: "loud", type: "boolean", required: false, description: "" },
    { name: "count", type: "number", required: false, description: "" },
  ]);
  const rebuilt = C.formToSchema(conv.items);
  assert.deepStrictEqual(rebuilt.errors, []);
  assert.deepStrictEqual(rebuilt.schema, schema);
  for (const advanced of [
    { type: "object", properties: { n: { type: "integer" } } },
    { type: "object", properties: { t: { type: "string", enum: ["a"] } } },
    { type: "object", properties: { t: { type: "string", default: "a" } } },
    { type: "object", properties: { rows: { type: "array", items: { type: "string" } } } },
    { type: "object", properties: { x: { type: "object", properties: {} } } },
    { type: "object", additionalProperties: false, properties: {} },
    { type: "object", description: "top", properties: {} },
  ]) {
    assert.strictEqual(C.schemaToForm(advanced).ok, false, JSON.stringify(advanced));
  }
  assert.strictEqual(C.schemaToForm({ type: "array" }).ok, false);
  assert.strictEqual(C.schemaToForm({ type: "object", required: ["ghost"] }).ok, false);
  assert.strictEqual(C.schemaToForm({
    type: "object", properties: { a: { type: "string" } }, required: ["a", "a"],
  }).ok, false);
});

check("parseSchema 区分 JSON 语法错误与非对象", () => {
  assert.strictEqual(C.parseSchema("{bad").ok, false);
  assert.strictEqual(C.parseSchema("{bad").reason, "json");
  assert.strictEqual(C.parseSchema("[]").reason, "schema_not_object");
  assert.strictEqual(C.parseSchema("null").reason, "schema_not_object");
  assert.deepStrictEqual(C.parseSchema("").schema, {});
});

const TOOL = {
  name: "custom_demo",
  slug: "demo",
  display_name: "Demo",
  description: "演示说明",
  params: {
    type: "object",
    properties: { path: { type: "string" }, text: { type: "string" } },
    required: ["path"],
  },
  timeout_ms: 12000,
  output_chars: 3000,
  enabled: true,
  suggested: { modes: ["standard"], min_tier: 2 },
  writes: { params: ["path"], snapshot: true },
  exclusive_group: "grp",
  overlaps: ["other_tool"],
};

check("fromTool(copy) 带 manifest/code 信息但不复制互斥/重叠关系", () => {
  const base = C.fromTool(TOOL, { copy: true });
  assert.strictEqual(base.name, "custom_demo");
  assert.strictEqual(base.display_name, "Demo（副本）");
  assert.strictEqual(base.permission, "full");
  assert.strictEqual(base.enabled, true);
  assert.deepStrictEqual(base.writes, { params: ["path"], snapshot: true });
  assert.deepStrictEqual(base.suggested, { modes: ["standard"], min_tier: 2 });
  assert.deepStrictEqual(base.params, TOOL.params);
  assert.strictEqual("exclusive_group" in base, false);
  assert.strictEqual("overlaps" in base, false);
  const plain = C.fromTool(TOOL, { copy: false });
  assert.strictEqual(plain.exclusive_group, "grp");
  assert.deepStrictEqual(plain.overlaps, ["other_tool"]);
  assert.strictEqual(C.copyDisplayName("Demo（副本）"), "Demo（副本）");
});

check("buildPayload 创建：简单表单走 form_items，写入声明按当前参数裁剪", () => {
  const base = C.fromTool(TOOL, { copy: true });
  base.name = "custom_demo_copy";
  const payload = C.buildPayload({
    editing: null,
    name: "demo_copy",
    base: base,
    displayName: "Demo（副本）",
    description: "新说明",
    timeoutMs: 5000,
    enabled: false,
    code: "print(1)\n",
    mode: "simple",
    formItems: [{ name: "text", type: "text", required: true, description: " 文本 " }],
  });
  assert.strictEqual(payload.name, "custom_demo_copy");
  assert.strictEqual(payload.permission, "full");
  assert.strictEqual(payload.enabled, false);
  assert.strictEqual("params" in payload, false);
  assert.deepStrictEqual(payload.form_items, [
    { name: "text", type: "text", required: true, description: "文本" },
  ]);
  assert.deepStrictEqual(payload.writes, { params: [], snapshot: true });
  assert.deepStrictEqual(payload.suggested, { modes: ["standard"], min_tier: 2 });
  assert.strictEqual(payload.output_chars, 3000);
  assert.strictEqual("exclusive_group" in payload, false);
  assert.strictEqual("overlaps" in payload, false);
  assert.strictEqual(payload.description, "新说明");
});

check("buildPayload 创建：高级 schema 走 params 且原样保留写入声明", () => {
  const base = C.fromTool(TOOL, { copy: true });
  const params = { type: "object", properties: { path: { type: "string" } } };
  const payload = C.buildPayload({
    editing: null,
    name: "custom_demo_copy",
    base: base,
    displayName: "",
    description: "D",
    timeoutMs: 9000,
    enabled: true,
    code: "x",
    mode: "advanced",
    params: params,
    formItems: [{ name: "ignored", type: "text" }],
  });
  assert.deepStrictEqual(payload.params, params);
  assert.strictEqual("form_items" in payload, false);
  assert.deepStrictEqual(payload.writes, { params: ["path"], snapshot: true });
  assert.strictEqual("display_name" in payload, false);
});

check("buildPayload 更新：不带 permission/writes，名称不可变", () => {
  const base = C.fromTool(TOOL, { copy: false });
  const simple = C.buildPayload({
    editing: "custom_demo",
    name: "ignored",
    base: base,
    displayName: "Demo 2",
    description: "D2",
    timeoutMs: 6000,
    enabled: false,
    code: "x",
    mode: "simple",
    formItems: [{ name: "path", type: "text", required: true, description: "" }],
  });
  assert.strictEqual(simple.name, "custom_demo");
  assert.strictEqual("permission" in simple, false);
  assert.strictEqual("writes" in simple, false);
  assert.strictEqual("params" in simple, false);
  assert.deepStrictEqual(simple.form_items, [
    { name: "path", type: "text", required: true, description: "" },
  ]);
  const advanced = C.buildPayload({
    editing: "custom_demo",
    name: "ignored",
    base: base,
    displayName: "Demo 2",
    description: "D2",
    timeoutMs: 6000,
    enabled: true,
    code: "x",
    mode: "advanced",
    params: { type: "object", properties: {} },
    formItems: null,
  });
  assert.strictEqual(advanced.name, "custom_demo");
  assert.strictEqual("permission" in advanced, false);
  assert.strictEqual("writes" in advanced, false);
  assert.deepStrictEqual(advanced.params, { type: "object", properties: {} });
});

check("modelPreview 输出模型将看到的 name/description/parameters", () => {
  const schema = { type: "object", properties: { text: { type: "string" } } };
  const parsed = JSON.parse(C.modelPreview("text_stats", "统计文本", schema));
  assert.strictEqual(parsed.name, "custom_text_stats");
  assert.strictEqual(parsed.description, "统计文本");
  assert.deepStrictEqual(parsed.parameters, schema);
  assert.strictEqual(JSON.parse(C.modelPreview("custom_x", "", schema)).description, "");
});

if (process.exitCode) {
  console.error(`失败：${passed} 项通过`);
} else {
  console.log(`全部通过：${passed} 项`);
}
