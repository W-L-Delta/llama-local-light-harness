// console_apply_note.test.cjs —— 控制台「一键推荐已写入（未重启）」提示的生命周期。
// 回归：recApply 一次写成后，doApply / doRestart 成功也没人清掉；切卡也还留着。
// 现在提示只由 state.applyNote 驱动：成功后清掉、失败保留、非应用类任务不动它。
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SRC = fs.readFileSync(path.join(__dirname, "..", "..", "panel", "assets", "ui", "render-status.js"), "utf8");
const els = { applyNote: { textContent: "改动写入 llama.conf.ini 后重启服务" } };
const state = { applyNote: "", data: null, selected: "base" };
function $(sel) {
  if (typeof sel !== "string") return null;
  if (sel.startsWith("#")) return els[sel.slice(1)] || null;
  return null;
}
const sandbox = {
  state, $,
  T: (s) => String(s),
  esc: (s) => String(s === null || s === undefined ? "" : s),
  window: {},
  document: { querySelectorAll: () => [], getElementById: (id) => els[id] || null },
  location: { search: "" },
  console,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(SRC, sandbox, { filename: "render-status.js" });

let failed = 0;
function check(cond, msg) {
  if (!cond) { failed += 1; console.error("FAIL: " + msg); }
}

const DEFAULT = "改动写入 llama.conf.ini 后重启服务";
const PENDING = "一键推荐已写入（未重启）；点「应用并重启」生效";
const SAVED = "设置已保存（未重启）；点「应用并重启」生效";

// 推荐写入后显示待重启提示
sandbox.setApplyNote("recommend");
check(els.applyNote.textContent === PENDING, "推荐写入后应显示待重启提示");
check(state.applyNote === "recommend", "pending 应记在 state 上而不是只写 DOM");

// 保存设置（未重启）也要显示待重启提示
sandbox.setApplyNote("saved");
check(els.applyNote.textContent === SAVED, "保存设置后应显示待重启提示");
check(state.applyNote === "saved", "saved 应记在 state 上");
sandbox.clearApplyNoteAfterJob("apply", true);
check(els.applyNote.textContent === DEFAULT, "应用并重启成功后 saved 提示应消失");

// 应用并重启成功：提示恢复默认
sandbox.clearApplyNoteAfterJob("apply", true);
check(els.applyNote.textContent === DEFAULT, "apply 成功后待重启提示应消失");
check(state.applyNote === "", "成功后 state.applyNote 应清空");

// 重启成功也清掉（推荐已写配置，重启即生效）
sandbox.setApplyNote("recommend");
sandbox.clearApplyNoteAfterJob("restart", true);
check(els.applyNote.textContent === DEFAULT, "restart 成功后提示应消失");

// 常驻池的应用/重启成功同样清掉
for (const kind of ["pool-apply", "pool-restart"]) {
  sandbox.setApplyNote("recommend");
  sandbox.clearApplyNoteAfterJob(kind, true);
  check(els.applyNote.textContent === DEFAULT, kind + " 成功后提示应消失");
}

// 失败不能清掉（配置已写、还没生效，提示仍然成立）
sandbox.setApplyNote("recommend");
sandbox.clearApplyNoteAfterJob("apply", false);
check(els.applyNote.textContent === PENDING, "应用失败时应保留待重启提示");

// 停止服务不是应用成功，不能把待重启提示清掉
sandbox.clearApplyNoteAfterJob("stop", true);
check(els.applyNote.textContent === PENDING, "停止服务不应清掉待应用提示");

// 切卡由 setApplyNote("") 清掉
sandbox.setApplyNote("");
check(els.applyNote.textContent === DEFAULT, "切卡/显式清空后应恢复默认文案");

// 再次推荐写入后仍能显示（状态机可重复使用）
sandbox.setApplyNote("recommend");
check(els.applyNote.textContent === PENDING, "重新推荐后应再次显示待重启提示");
sandbox.setApplyNote("recommend");
sandbox.clearApplyNoteAfterJob("apply", true);
sandbox.setApplyNote("recommend");
check(els.applyNote.textContent === PENDING, "状态清空后应能再次进入 pending");

// 渲染轮询按 state 重画（语言切换/refresh 不会把 pending 或已清状态画错）
state.applyNote = "recommend";
sandbox.renderApplyNote();
check(els.applyNote.textContent === PENDING, "轮询重画应保留 state 中的 pending");
state.applyNote = "";
sandbox.renderApplyNote();
check(els.applyNote.textContent === DEFAULT, "轮询重画应反映已清空的状态");

if (failed) {
  console.error(`console applyNote 测试失败：${failed} 项`);
  process.exit(1);
}
console.log("控制台 applyNote 生命周期测试：全部通过");
