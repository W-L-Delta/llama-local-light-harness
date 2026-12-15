// chat_i18n_defaults.test.cjs —— 默认会话标题/默认工作区在英文界面下要显示英文，
// 但存储值和后端 merge_ui_state 仍要保留中文哨兵「新会话」。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const noop = () => {};
const sandbox = {};
sandbox.window = sandbox;
sandbox.addEventListener = noop;
sandbox.uid = () => "test-id";
sandbox.document = {
  addEventListener: noop,
  dispatchEvent: noop,
  querySelectorAll: () => [],
  documentElement: { lang: "" },
  body: {},
  getElementById: () => null,
};
sandbox.localStorage = { getItem: () => null, setItem: noop };
sandbox.Headers = function () { this.set = noop; };
sandbox.URL = URL;
sandbox.CustomEvent = function () {};
sandbox.navigator = { userAgent: "" };

vm.createContext(sandbox);
for (const rel of [
  "web/assets/i18n.js",
  "web/assets/chat/i18n.js",
  "web/assets/chat/state.js",
]) {
  const file = path.join(ROOT, rel);
  vm.runInContext(fs.readFileSync(file, "utf8"), sandbox, { filename: rel });
}

let passed = 0;
function check(name, fn) {
  try {
    fn();
    passed += 1;
  } catch (e) {
    console.error(`FAIL ${name}: ${e.message}`);
    process.exitCode = 1;
  }
}

check("英文：旧默认会话标题翻译为 New conversation", () => {
  sandbox.I18N.setLang("en", { persist: false });
  assert.strictEqual(sandbox.convTitleText({ title: "新会话" }), "New conversation");
});

check("英文：用户自定义标题原样显示", () => {
  sandbox.I18N.setLang("en", { persist: false });
  assert.strictEqual(sandbox.convTitleText({ title: "My notes" }), "My notes");
});

check("英文：旧默认工作区名翻译为 Default workspace", () => {
  sandbox.I18N.setLang("en", { persist: false });
  assert.strictEqual(sandbox.wsNameText({ name: "默认工作区" }), "Default workspace");
});

check("存储哨兵不随语言改写（后端仍按中文标题识别默认值）", () => {
  sandbox.I18N.setLang("en", { persist: false });
  assert.strictEqual(sandbox.newConv().title, "新会话");
  assert.strictEqual(sandbox.newConv("My chat").title, "My chat");
});

check("中文：默认会话标题/默认工作区保持中文", () => {
  sandbox.I18N.setLang("zh", { persist: false });
  assert.strictEqual(sandbox.convTitleText({ title: "新会话" }), "新会话");
  assert.strictEqual(sandbox.wsNameText({ name: "默认工作区" }), "默认工作区");
});

if (!process.exitCode) console.log(`chat i18n defaults: ${passed} 项断言全部通过`);
