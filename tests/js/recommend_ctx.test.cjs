// recommend_ctx.test.cjs —— 一键推荐上下文档位/原生上限提示的纯 JS 回归
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const FILE = path.join(ROOT, "panel", "assets", "ui", "recommend-ctx.js");
const sandbox = {};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(FILE, "utf8"), sandbox, { filename: "recommend-ctx.js" });
const api = sandbox.TLRecCtx;
assert.ok(api, "recommend-ctx.js 必须导出 TLRecCtx");

const STEPS = [8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576];
assert.deepStrictEqual(Array.from(api.tiers(0)), STEPS, "读不到原生上限时给 8K–1M 全部标准档");
assert.deepStrictEqual(Array.from(api.tiers(131072)), STEPS.slice(0, 5), "128K 原生上限：8/16/32/64/128K");
assert.deepStrictEqual(Array.from(api.tiers(524288)), STEPS.slice(0, 7), "512K 原生上限：8..512K");
assert.deepStrictEqual(Array.from(api.tiers(204800)),
  [8192, 16384, 32768, 65536, 131072, 204800], "200K 原生上限：8..128K + 200K");
assert.strictEqual(api.label(204800), "200K");
assert.strictEqual(api.label(1048576), "1M");
assert.strictEqual(api.over(262144, 131072), true);
assert.strictEqual(api.over(131072, 131072), false);
assert.strictEqual(api.over(999999, 0), false, "原生上限未知时不提示超限");

const warn = { style: {}, textContent: "" };
const input = { value: "262144" };
let captured = null;
const T = (key, vars) => { captured = { key, vars }; return "warning"; };
api.syncWarning(input, warn, 131072, T);
assert.strictEqual(warn.style.display, "", "超限时显示提示");
assert.strictEqual(warn.textContent, "warning");
assert.strictEqual(JSON.stringify(captured.vars), JSON.stringify({ ctx: "256K", native: "128K" }));
input.value = "131072";
api.syncWarning(input, warn, 131072, T);
assert.strictEqual(warn.style.display, "none", "不超限时隐藏提示");
assert.strictEqual(warn.textContent, "");

console.log("recommend context helpers: 全部通过");
