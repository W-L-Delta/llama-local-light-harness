// math_kaomoji.test.cjs —— 颜文字不能被裸 LaTeX 兜底规则当成数学公式
// 运行：node tests/js/math_kaomoji.test.cjs（退出码 0 = 全过）
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.join(__dirname, "..", "..");
const pure = fs.readFileSync(path.join(root, "web", "assets", "chat", "pure.js"), "utf8");
const core = fs.readFileSync(path.join(root, "web", "assets", "chat", "core.js"), "utf8");
const markdown = fs.readFileSync(path.join(root, "web", "assets", "chat", "markdown.js"), "utf8");

const sandbox = {
  window: { katex: { renderToString: (tex) => "<math>" + tex + "</math>" } },
  document: { getElementById: () => null, documentElement: {} },
  localStorage: { getItem: () => null, setItem: () => {} },
  getComputedStyle: () => ({ getPropertyValue: () => "" }),
  console,
  setTimeout,
  clearTimeout,
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  navigator: {},
};
vm.createContext(sandbox);
vm.runInContext(pure, sandbox, { filename: "pure.js" });
vm.runInContext(core, sandbox, { filename: "core.js" });
vm.runInContext(markdown, sandbox, { filename: "markdown.js" });

const W = sandbox.window;
let passed = 0;
const fail = [];
function check(name, fn) {
  try { fn(); passed += 1; } catch (e) { fail.push(name + ": " + e.message); }
}
const wrap = (s) => W.autoWrapBareMath(s, (html) => html);
const isMath = (s) => wrap(s).indexOf("<math>") >= 0;

check("looksLikeCaretMath 拒绝泰文猫爪颜文字", () => {
  assert.strictEqual(W.looksLikeCaretMath("(ฅ^•ω•^)ฅ"), false);
});
check("looksLikeCaretMath 拒绝 (^_^)", () => {
  assert.strictEqual(W.looksLikeCaretMath("(^_^)"), false);
});
check("looksLikeCaretMath 接受正常上标", () => {
  assert.strictEqual(W.looksLikeCaretMath("x^2 + y^2"), true);
  assert.strictEqual(W.looksLikeCaretMath("(x+1)^2"), true);
  assert.strictEqual(W.looksLikeCaretMath("2^{10}"), true);
});
check("looksLikeCaretMath 拒绝孤立的 ^ 与带空格的 ^", () => {
  assert.strictEqual(W.looksLikeCaretMath("C++ ^ operator"), false);
  assert.strictEqual(W.looksLikeCaretMath("x^"), false);
  assert.strictEqual(W.looksLikeCaretMath("^2"), false);
});
check("颜文字不会被包成数学", () => {
  assert.strictEqual(isMath("(ฅ^•ω•^)ฅ"), false);
  assert.strictEqual(isMath("主人喵 (ฅ^•ω•^)ฅ"), false);
  assert.strictEqual(isMath("(^_^)"), false);
});
check("正常裸上标仍然渲染", () => {
  assert.strictEqual(isMath("x^2 + y^2"), true);
  assert.strictEqual(isMath("质能方程 E=mc^2"), true);
});
check("带反斜杠命令的裸 LaTeX 不受影响", () => {
  assert.strictEqual(isMath("\\frac{1}{2}"), true);
});

if (fail.length) {
  fail.forEach((f) => console.error("FAIL " + f));
  process.exitCode = 1;
} else {
  console.log(`math_kaomoji: ${passed} 项断言全部通过`);
}
