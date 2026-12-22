// language_autonyms.test.cjs —— 语言选择项必须永远用自称，不随当前 UI 语言翻译。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const noop = () => {};
const sandbox = {};
sandbox.window = sandbox;
sandbox.addEventListener = noop;
sandbox.document = {
  addEventListener: noop, dispatchEvent: noop,
  querySelectorAll: () => [], documentElement: { lang: "" }, body: {},
  getElementById: () => null,
};
sandbox.localStorage = { getItem: () => null, setItem: noop };
sandbox.Headers = function () { this.set = noop; };
sandbox.URL = URL;
sandbox.CustomEvent = function () {};
sandbox.navigator = { userAgent: "" };
vm.createContext(sandbox);
for (const rel of ["web/assets/i18n.js", "web/assets/chat/i18n.js"]) {
  vm.runInContext(fs.readFileSync(path.join(ROOT, rel), "utf8"), sandbox, { filename: rel });
}

let passed = 0;
function check(name, fn) {
  try { fn(); passed += 1; } catch (e) {
    console.error(`FAIL ${name}: ${e.stack || e.message}`);
    process.exitCode = 1;
  }
}

check("简体中文在任何界面语言下都翻回自称，不会变成 Simplified Chinese", () => {
  for (const lang of ["zh", "en"]) {
    sandbox.I18N.setLang(lang, { persist: false });
    assert.strictEqual(sandbox.I18N.t("简体中文"), "简体中文");
    assert.strictEqual(sandbox.I18N.t("English"), "English");
  }
});

check("语言下拉仍是两个值，zh 用中文自称、en 用英文自称，且仍声明 data-i18n", () => {
  const src = fs.readFileSync(path.join(ROOT, "web/assets/chat/events-settings.js"), "utf8");
  assert.ok(src.includes('<option value="zh" data-i18n="简体中文">简体中文</option>'));
  assert.ok(src.includes('<option value="en" data-i18n="English">English</option>'));
  const zh = fs.readFileSync(path.join(ROOT, "web/assets/chat/i18n.js"), "utf8");
  assert.ok(!zh.includes('"简体中文": "Simplified Chinese"'));
  assert.ok(zh.includes('"简体中文": "简体中文"'));
});

if (!process.exitCode) console.log(`language autonyms: ${passed} 项断言全部通过`);
