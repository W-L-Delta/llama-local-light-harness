// layout_controls.test.cjs —— DSH 风格回答宽度拖柄 + 轮次选择条的纯函数与接线守卫。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const noop = () => {};
const store = new Map();
const sandbox = {};
sandbox.window = sandbox;
sandbox.addEventListener = noop;
sandbox.localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => { store.set(k, String(v)); },
};
sandbox.document = {
  readyState: "complete",
  addEventListener: noop,
  querySelector: () => null,
  querySelectorAll: () => [],
  getElementById: () => null,
};
vm.createContext(sandbox);
for (const rel of ["web/assets/chat/width-controls.js", "web/assets/chat/turn-rail.js"]) {
  vm.runInContext(fs.readFileSync(path.join(ROOT, rel), "utf8"), sandbox, { filename: rel });
}

let passed = 0;
function check(name, fn) {
  try {
    fn();
    passed += 1;
  } catch (e) {
    console.error(`FAIL ${name}: ${e.stack || e.message}`);
    process.exitCode = 1;
  }
}

const W = sandbox.TLHWidthControls;
const R = sandbox.TLHTurnRail;

check("宽度：默认保持 TLH 原来的 860 上限，窄屏随列收缩", () => {
  assert.strictEqual(W.DEFAULT_WIDTH, 860);
  assert.strictEqual(W.resolveContentWidth(1280, null), 860);
  assert.strictEqual(W.resolveContentWidth(1720, null), 860);
  assert.strictEqual(W.resolveContentWidth(700, null), 700);
  assert.strictEqual(W.resolveContentWidth(0, null), 860);
});

check("宽度：保存值按 DSH 规则钳制在 640..对话列-176", () => {
  assert.strictEqual(W.resolveContentWidth(1280, 1000), 1000);
  assert.strictEqual(W.resolveContentWidth(1280, 400), 640);
  assert.strictEqual(W.resolveContentWidth(1280, 5000), 1104);
  assert.strictEqual(W.resolveContentWidth(1000, 900), 824);
  assert.strictEqual(W.resolveContentWidth(1280, "bogus"), 860, "坏值回退默认");
  assert.strictEqual(W.resolveContentWidth(1280, 0), 860, "0 不是有效宽度");
});

check("宽度：localStorage 键、取整写入和坏值安全读取", () => {
  store.clear();
  assert.strictEqual(W.readWidthPreference(), null);
  W.writeWidthPreference(777.6);
  assert.strictEqual(store.get(W.WIDTH_KEY), "778");
  assert.strictEqual(W.readWidthPreference(), 778);
  store.set(W.WIDTH_KEY, "-3");
  assert.strictEqual(W.readWidthPreference(), null);
  store.set(W.WIDTH_KEY, "not-a-number");
  assert.strictEqual(W.readWidthPreference(), null);
  assert.strictEqual(W.usableGutter(1280, 860), true);
  assert.strictEqual(W.usableGutter(900, 860), false);
});

check("轮次预览：取该轮提问与该轮最后一段非空回答，跳过工具消息", () => {
  const msgs = [
    { role: "user", content: "第一问\n  详情  " },
    { role: "assistant", content: "", tool_calls: [{ id: "t" }] },
    { role: "tool", content: "tool output" },
    { role: "assistant", content: "第一轮的最终回答" },
    { role: "user", content: "第二问" },
    { role: "assistant", content: "第二答" },
  ];
  const a = R.previewFromMessages(msgs, 0);
  assert.strictEqual(a.prompt, "第一问 详情");
  assert.strictEqual(a.response, "第一轮的最终回答");
  const b = R.previewFromMessages(msgs, 4);
  assert.strictEqual(b.prompt, "第二问");
  assert.strictEqual(b.response, "第二答");
  assert.strictEqual(R.previewFromMessages(msgs, 1), null);
  assert.strictEqual(R.previewFromMessages(msgs, 99), null);
});

check("轮次预览：无正文时用文件名兜底、空白回答可为空、截断有上限", () => {
  const files = [{ role: "user", content: "", files: [{ name: "notes.txt" }] }];
  assert.strictEqual(R.previewFromMessages(files, 0).prompt, "notes.txt");
  const only = R.previewFromMessages([{ role: "user", content: "问" }], 0);
  assert.strictEqual(only.response, "");
  assert.strictEqual(R.normalizePreview("  a \n b  ", 3), "a b");
  assert.strictEqual(R.normalizePreview("x".repeat(500), 300).length, 300);
});

check("接线：main.js 在 init 前加载两个模块；chat.html 有 DSH 同款控件锚点", () => {
  const main = fs.readFileSync(path.join(ROOT, "web/assets/chat/main.js"), "utf8");
  const widthAt = main.indexOf('import "./width-controls.js"');
  const railAt = main.indexOf('import "./turn-rail.js"');
  const initAt = main.indexOf('import "./init.js"');
  assert.ok(widthAt > 0 && railAt > widthAt && initAt > railAt, "加载顺序错误");
  const html = fs.readFileSync(path.join(ROOT, "web/chat.html"), "utf8");
  assert.ok(html.includes('href="/assets/chat-layout.css"'));
  assert.ok(html.includes('id="turnRail"'));
  assert.ok(html.includes('data-width-handle="left"') && html.includes('data-width-handle="right"'));
  assert.ok(html.indexOf("widthHandleLeft") < html.indexOf('<div class="composer">'));
});

if (!process.exitCode) console.log(`layout controls: ${passed} 项断言全部通过`);
