#!/usr/bin/env node
// browser_sse_smoke.mjs —— 用无头浏览器验证「浏览器真的能消费服务端的事件流」。
//
// 为什么需要它：协议、事件顺序、审批、落库都有 Python 测试，但它们证明不了
// `agent-client.js` 在真实浏览器里能不能把 `/api/agent/stream` 的 SSE 帧解出来——
// 那是 fetch 流、TextDecoder 和跨 chunk 分帧的真实行为。
//
// 做法：CDP 起一个无头 Edge/Chrome，用 Page.addScriptToEvaluateOnNewDocument 把
// agent-client.js 注入页面（和 chat.html 里加载的是同一份源码），再在页面上下文里
// 调 streamAgentTurn() 打真面板。不碰聊天 UI，只验证「消费者」这一层。
//
// 用法：
//   node scripts/dev/browser_sse_smoke.mjs --url http://127.0.0.1:8090/api/ping
// 可选：--browser <exe> --cdp-port <n> --conv <id> --prompt <text> --timeout <ms>
//       --mode <module|chat|layout|...> 切换场景；各场景按职责在同目录 smoke-*.mjs。
//
// 成功输出一行 JSON 并以 0 退出；失败打印原因并以 1 退出；
// 环境缺件（Node 无 WebSocket / CDP 起不来）以 3 退出，调用方按 skip 处理。

import { isEnvProblem, parseArgs } from "./smoke-lib.mjs";
import { openSmokeSession } from "./smoke-session.mjs";
import { runConsoleRedesign } from "./smoke-console.mjs";
import { runAskSurfaceMode, runLayoutMode } from "./smoke-layout.mjs";
import { runLanguageAutonymsMode, runSettingsLayoutMode } from "./smoke-settings.mjs";
import { isChatMode, runChatMode } from "./smoke-chat.mjs";
import { runModuleMode } from "./smoke-module.mjs";
import { runContextPanelMode } from "./smoke-context.mjs";
import { runDraftMode } from "./smoke-draft.mjs";
import { runSelectionMode } from "./smoke-selection.mjs";
import { runDropMode } from "./smoke-drop.mjs";

// Node 20（CI 的 windows 测试镜像）没有全局 WebSocket；CDP 需要它。
// 这是测试环境缺失，不是产品失败：以 3 退出，Python 侧按 skip 处理。
if (typeof WebSocket === "undefined") {
  console.error("浏览器冒烟跳过：当前 Node 没有全局 WebSocket（需要 Node 21+）");
  process.exit(3);
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const session = await openSmokeSession(args);
  try {
    const mode = String(args.mode || "");
    if (mode === "console-redesign") return await runConsoleRedesign(session, args);
    if (mode === "layout") return await runLayoutMode(session, args);
    if (mode === "language-autonyms") return await runLanguageAutonymsMode(session, args);
    if (mode === "settings-layout") return await runSettingsLayoutMode(session, args);
    if (mode === "ask-surface") return await runAskSurfaceMode(session, args);
    if (mode === "context-panel") return await runContextPanelMode(session, args);
    if (mode === "draft") return await runDraftMode(session, args);
    if (mode === "selection") return await runSelectionMode(session, args);
    if (mode === "drop") return await runDropMode(session, args);
    if (isChatMode(mode)) return await runChatMode(session, args);
    return await runModuleMode(session, args);
  } finally {
    await session.close();
  }
}

main().then((code) => process.exit(code)).catch((err) => {
  const message = err && err.message ? err.message : String(err);
  console.error("浏览器冒烟失败：" + message);
  process.exit(isEnvProblem(message) ? 3 : 1);
});
