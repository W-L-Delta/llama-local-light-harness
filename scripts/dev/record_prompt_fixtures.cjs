#!/usr/bin/env node
// record_prompt_fixtures.cjs —— C 迁移阶段 0 的 golden 录制器（**仅开发期工具**）
//
// 作用：把当前浏览器控制面（web/assets/chat/ 里的 send.js / render-msg.js / pure.js）
// 在给定输入下的输出，录成 tests/fixtures/agent/prompt/*.json，供 panel/agent/prompt.py
// 做逐字节等价对比。设计文档 §6 阶段 0 的退出标准就是"prompt.py 对 baseline 输入与当前 JS 等价"。
//
// 为什么放 scripts/dev/ 而不是 tests/js/：CI 会 `for f in tests/js/*.cjs; do node "$f"; done`，
// 放在那里会让录制器在 CI 里被执行并改写 fixture。
//
// 用法：
//   node scripts/dev/record_prompt_fixtures.cjs          # 重新生成（应幂等）
//   node scripts/dev/record_prompt_fixtures.cjs --check  # 只校验现有 fixture 是否仍与 JS 一致
//
// 约束：
//   - **不碰 DOM、不联网、不读会话文件**：buildSystem 依赖的 dirListing 走桩 apiGet。
//   - 输出必须确定性：不含时间戳、不含随机 id、键序固定、2 空格缩进 + 末尾换行。
//   - 不改生产代码；只读 web/assets/chat/*.js。

"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const CHAT = path.join(ROOT, "web", "assets", "chat");
const OUT_DIR = path.join(ROOT, "tests", "fixtures", "agent", "prompt");
const CHECK_ONLY = process.argv.includes("--check");

const read = (name) => fs.readFileSync(path.join(CHAT, name), "utf8");

// ---------------- 沙箱 ----------------
// send.js 顶层不碰 DOM（只有 let/函数声明/window 导出），所以裸 vm 就能加载；
// 这里仍给一个最小 document/navigator，是为了将来误加载别的模块时不至于立刻炸。
// tools.js 只导出 5 个符号，permissionSignature() 是内部函数。为了用它（而不是在录制器里
// 重抄一遍签名算法）在**内存里**注入一行导出：不写回磁盘、不改生产代码。
function injectExports(code, filename, names) {
  const marker = "\n})();";
  const idx = code.lastIndexOf(marker);
  if (idx < 0) throw new Error(filename + " 里找不到 IIFE 收尾，注入失败");
  const line = "\n  window.__record__ = {" + names.join(", ") + "};";
  return code.slice(0, idx) + line + code.slice(idx);
}

function makeCtx() {
  const ctx = {
    window: {},
    console,
    setTimeout: () => 0,
    clearTimeout: () => {},
    navigator: { userAgent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64)" },
    document: {
      addEventListener() {},
      createElement() {
        return {
          style: {}, dataset: {}, classList: { add() {}, remove() {}, toggle() {} },
          appendChild() {}, setAttribute() {}, addEventListener() {},
          querySelector() { return null; }, querySelectorAll() { return []; },
        };
      },
      querySelector() { return null; },
      querySelectorAll() { return []; },
      documentElement: { style: {}, classList: { add() {}, remove() {} } },
      body: { appendChild() {}, classList: { add() {}, remove() {} } },
    },
  };
  vm.createContext(ctx);
  // 加载顺序照 chat.html：pure → render-msg → send → tools。
  // 四个模块的顶层都只有声明与 window 导出（不碰 DOM），所以裸 vm 就能跑。
  vm.runInContext(read("pure.js"), ctx, { filename: "pure.js" });
  vm.runInContext(read("render-msg.js"), ctx, { filename: "render-msg.js" });
  vm.runInContext(read("send.js"), ctx, { filename: "send.js" });
  vm.runInContext(injectExports(read("tools.js"), "tools.js", ["permissionSignature"]),
    ctx, { filename: "tools.js" });
  hoist(ctx);   // pure.js 的 systemOverride 等是 buildSystem 的自由变量，靠这一步提升成全局
  return ctx;
}

// pure.js 是 IIFE，函数只在 window 上；classic script 之间靠"同处全局作用域"互相调用，
// 所以沙箱必须把 window 上的导出拷成 vm 全局，等价于浏览器里的效果。
function hoist(ctx) {
  for (const key of Object.keys(ctx.window)) {
    if (!(key in ctx)) ctx[key] = ctx.window[key];
  }
}

// ---------------- 输入 -> 沙箱状态 ----------------
// c 的字段就是 fixture 里 "input" 的字段，prompt.py 的 PromptInput 与之一一对应。
function installState(ctx, c) {
  ctx.modelId = "m1";
  ctx.cfgPrompt = c.model_prompt ? { m1: c.model_prompt } : {};
  ctx.state = {
    settings: {
      system: c.user_system,
      sysOverride: !!c.sys_override,
      sysOverrideText: c.sys_override_text || "",
    },
    workspaces: [{
      id: "w1",
      folder: c.workspace_folder || "",
      includeListing: !!c.include_listing,
    }],
    activeWs: "w1",
    activeConv: "c1",
  };
  ctx.ws = () => ctx.state.workspaces[0];
  ctx.convPerm = () => c.perm;
  ctx.toolCfg = {
    level: "off",
    tools: [],
    workspace: "",
    max_rounds: 8,
    workspace_note: c.workspace_note || "",
  };
  ctx.window.listingCache = { path: "", at: 0, text: "" };  // 20s 缓存会串用例，必须重置
  ctx.apiGet = async () => listingResponse(c);
}

// apiGet 的桩：模拟 GET /api/fs 的正常返回 / 回落 / 报错三种形状（见 send.js:18 的判定）
function listingResponse(c) {
  if (c.listing === "entries") {
    return {
      path: c.workspace_folder,
      exists: true,
      entries: [
        { name: "docs", dir: true },
        { name: "src", dir: true },
        { name: "README.md", dir: false },
        { name: "notes.txt", dir: false },
      ],
    };
  }
  if (c.listing === "fell_back") return { path: "D:/somewhere/else", fell_back: true, entries: [{ name: "x", dir: false }] };
  if (c.listing === "error") return { error: "boom", entries: [] };
  return { path: c.workspace_folder, exists: true, entries: [] };
}

// ---------------- 采集 ----------------
async function recordSystem(ctx, scenario) {
  const c = scenario.input;
  installState(ctx, c);
  // 目录清单文本是 prompt.py 的**输入**（纯函数不能做 IO），所以这里先把它取出来记进 fixture。
  // 必须排在 buildSystem 之前：buildSystem 内部会再调一次 dirListing，命中同一份 20s 缓存。
  // `listing` 只是录制器用来选桩返回的开关，不属于 prompt.py 的输入，落盘前删掉。
  const listingText = (c.workspace_folder && c.include_listing)
    ? await ctx.window.dirListing(c.workspace_folder)
    : "";
  const system = await ctx.window.buildSystem(false);
  const input = Object.assign({}, c, { dir_listing: listingText });
  delete input.listing;
  return {
    input,
    expect: { system },
  };
}

// 逐字照抄 web/assets/chat/tools.js:431-445 的 system 拼装（前端没有独立的 assemble 函数，
// 这段逻辑内联在 send() 里，所以只能在录制器里复述一遍；toApiMessage / ctxCut 用真 JS 实现）。
function assembleGolden(ctx, system, summary, permNote, history, summaryUpTo, turnMsgs) {
  const cut = ctx.window.ctxCut({ messages: history, summaryUpTo });
  const sysText = [system, summary ? "【较早对话的摘要】\n" + summary : ""]
    .filter(Boolean).join("\n\n");
  const sysContent = [sysText, permNote].filter(Boolean).join("\n\n");
  const sysParts = sysContent ? [{ role: "system", content: sysContent }] : [];
  return sysParts
    .concat(history.slice(cut).map((m) => ctx.window.toApiMessage(m, null)))
    .concat(turnMsgs || []);
}

function recordMessages(ctx, scenario) {
  const c = scenario.input;
  return {
    input: c,
    expect: {
      messages: assembleGolden(ctx, c.system, c.summary, c.perm_note,
        c.history, c.summary_up_to, c.turn_msgs),
    },
  };
}

// 权限签名与提醒：用**真** permissionSignature()（tools.js:22）与
// permissionNoticeFromSignatures()（pure.js:206），桩掉它们依赖的 effectivePerm/permTools。
function recordNotice(ctx, scenario) {
  const c = scenario.input;
  const signatureFor = (parts) => {
    ctx.effectivePerm = () => parts.perm;
    ctx.permTools = () => (parts.tools.length
      ? parts.tools.map((n) => ({ type: "function", function: { name: n } }))
      : null);
    return ctx.window.__record__.permissionSignature();
  };
  const prevSig = c.prev === null ? "" : signatureFor(c.prev);
  const nextSig = signatureFor(c.next);
  const notice = ctx.window.permissionNoticeFromSignatures(prevSig, nextSig);
  return {
    input: c,
    expect: { prev_signature: prevSig, next_signature: nextSig, notice },
  };
}

// ---------------- 用例定义 ----------------
const PROMPTS = [
  { model_prompt: "", user_system: "" },
  { model_prompt: "你是助手。", user_system: "" },
  { model_prompt: "", user_system: "回答尽量简短。" },
  { model_prompt: "你是助手。", user_system: "回答尽量简短。" },
];
const PERMS = ["off", "read", "write", "full"];
const BASE = {
  model_prompt: "",
  user_system: "",
  perm: "read",
  workspace_folder: "",
  include_listing: false,
  listing: "entries",
  workspace_note: "",
  sys_override: false,
  sys_override_text: "",
};
const mk = (over) => Object.assign({}, BASE, over);

// 目录相关的 6 种形态（对应 buildSystem 里 if (w.folder) / else if (workspace_note) 的分支）
const WORKSPACE_VARIANTS = [
  { name: "no-folder-no-note", patch: { workspace_folder: "", workspace_note: "" } },
  { name: "no-folder-with-note", patch: { workspace_folder: "", workspace_note: "配置里的工作区不存在或不可访问：D:/nope" } },
  { name: "folder-no-listing", patch: { workspace_folder: "D:/w", include_listing: false, workspace_note: "这段备注在有 folder 时必须被忽略" } },
  { name: "folder-listing", patch: { workspace_folder: "D:/w", include_listing: true, listing: "entries" } },
  { name: "folder-empty-listing", patch: { workspace_folder: "D:/w", include_listing: true, listing: "empty" } },
  { name: "folder-listing-fell-back", patch: { workspace_folder: "D:/w", include_listing: true, listing: "fell_back" } },
];

function buildSystemSuites() {
  const suites = {};

  const prompts = [];
  for (const p of PROMPTS) {
    for (const perm of PERMS) {
      const tag = [p.model_prompt ? "model" : "nomodel", p.user_system ? "user" : "nouser", perm].join("-");
      prompts.push({
        name: "prompts/" + tag,
        input: mk(Object.assign({}, p, { perm })),
      });
    }
  }
  suites["system_prompts.json"] = prompts;

  const ws = [];
  for (const v of WORKSPACE_VARIANTS) {
    for (const perm of PERMS) {
      ws.push({
        name: "workspace/" + v.name + "/" + perm,
        input: mk(Object.assign({ model_prompt: "你是助手。" }, v.patch, { perm })),
      });
    }
  }
  suites["system_workspace.json"] = ws;

  const ov = [
    { name: "override-off-text-ignored", patch: { sys_override: false, sys_override_text: "这段在关闭时不该出现" } },
    { name: "override-on-empty", patch: { sys_override: true, sys_override_text: "" } },
    { name: "override-on-text", patch: { sys_override: true, sys_override_text: "  自定义系统提示  \n" } },
  ];
  const override = [];
  for (const v of ov) {
    for (const perm of PERMS) {
      override.push({
        name: "override/" + v.name + "/" + perm,
        // 同时给上模型/用户提示词与工作区：验证"接管时整体替换、其余全部丢弃"
        input: mk(Object.assign({
          model_prompt: "你是助手。",
          user_system: "回答尽量简短。",
          workspace_folder: "D:/w",
          include_listing: true,
        }, v.patch, { perm })),
      });
    }
  }
  suites["system_override.json"] = override;

  return suites;
}

function buildMessageSuite() {
  const hist = [
    { role: "user", content: "你好" },
    { role: "assistant", content: "你好！有什么可以帮你的？" },
  ];
  return [
    {
      name: "messages/plain",
      input: { system: "你是助手。", summary: "", perm_note: "", history: hist, summary_up_to: 0, turn_msgs: [] },
    },
    {
      name: "messages/empty-system",
      input: { system: "", summary: "", perm_note: "", history: hist, summary_up_to: 0, turn_msgs: [] },
    },
    {
      name: "messages/empty-everything",
      input: { system: "", summary: "", perm_note: "", history: [], summary_up_to: 0, turn_msgs: [] },
    },
    {
      name: "messages/tool-roundtrip",
      input: {
        system: "你是助手。", summary: "", perm_note: "", summary_up_to: 0, turn_msgs: [],
        history: [
          { role: "user", content: "看看 README" },
          {
            role: "assistant", content: "", reasoning: "先读文件",
            tool_calls: [{ id: "c1", type: "function", function: { name: "read", arguments: "{\"path\":\"README.md\"}" } }],
          },
          { role: "tool", tool_call_id: "c1", content: "README.md（第 1-40 行，共 120 行）\n# 标题" },
          { role: "assistant", content: "它是个说明文件。" },
        ],
      },
    },
    {
      name: "messages/interrupted-with-content",
      input: {
        system: "", summary: "", perm_note: "", summary_up_to: 0, turn_msgs: [],
        history: [
          { role: "user", content: "讲讲历史", interrupted: true },
          { role: "assistant", content: "春秋时期，", interrupted: true, failure: "net::ERR_CONNECTION_RESET" },
        ],
      },
    },
    {
      name: "messages/interrupted-empty",
      input: {
        system: "", summary: "", perm_note: "", summary_up_to: 0, turn_msgs: [],
        history: [
          { role: "user", content: "你好", interrupted: true },
          { role: "assistant", content: "", interrupted: true },
        ],
      },
    },
    {
      name: "messages/failed",
      input: {
        system: "", summary: "", perm_note: "", summary_up_to: 0, turn_msgs: [],
        history: [
          { role: "user", content: "你好" },
          { role: "assistant", content: "", failed: true, failure: "HTTP 500" },
        ],
      },
    },
    {
      name: "messages/images-with-text",
      input: {
        system: "", summary: "", perm_note: "", summary_up_to: 0, turn_msgs: [],
        history: [
          { role: "user", content: "这张图里是什么？", images: ["data:image/jpeg;base64,AAA"] },
        ],
      },
    },
    {
      name: "messages/images-no-text",
      input: {
        system: "", summary: "", perm_note: "", summary_up_to: 0, turn_msgs: [],
        history: [{ role: "user", content: "", images: ["data:image/png;base64,BBB"] }],
      },
    },
    {
      name: "messages/summary-prefix",
      input: { system: "你是助手。", summary: "用户问过天气。", perm_note: "", history: hist, summary_up_to: 0, turn_msgs: [] },
    },
    {
      name: "messages/perm-note",
      input: { system: "你是助手。", summary: "", perm_note: "（系统提示：本会话工具权限已提升为「可写」。）", history: hist, summary_up_to: 0, turn_msgs: [] },
    },
    {
      name: "messages/summary-and-note",
      input: { system: "你是助手。", summary: "用户问过天气。", perm_note: "（系统提示：本会话工具权限已提升为「可写」。）", history: hist, summary_up_to: 0, turn_msgs: [] },
    },
    {
      name: "messages/cut-skips-old",
      input: {
        system: "你是助手。", summary: "前面聊过天气。", perm_note: "", summary_up_to: 2, turn_msgs: [],
        history: [
          { role: "user", content: "第一轮问题" },
          { role: "assistant", content: "第一轮回答" },
          { role: "user", content: "第二轮问题" },
          { role: "assistant", content: "第二轮回答" },
        ],
      },
    },
    {
      name: "messages/turn-msgs",
      input: {
        system: "你是助手。", summary: "", perm_note: "", summary_up_to: 0,
        history: [{ role: "user", content: "搜一下" }],
        turn_msgs: [{ role: "user", content: "【系统提醒】已经检索到足够资料。请直接根据上面的搜索结果回答用户，不要再调用搜索工具；信息不足就说明不足。" }],
      },
    },
  ];
}

function buildNoticeSuite() {
  return [
    {
      name: "notices/no-change",
      input: { prev: { perm: "read", tools: ["glob", "list", "read"] }, next: { perm: "read", tools: ["read", "list", "glob"] } },
    },
    {
      name: "notices/perm-up",
      input: { prev: { perm: "read", tools: ["glob", "list", "read"] }, next: { perm: "write", tools: ["glob", "list", "read"] } },
    },
    {
      name: "notices/perm-down",
      input: { prev: { perm: "write", tools: ["glob", "list", "read"] }, next: { perm: "read", tools: ["glob", "list", "read"] } },
    },
    {
      name: "notices/tools-added-only",
      input: { prev: { perm: "read", tools: ["read"] }, next: { perm: "read", tools: ["grep", "read"] } },
    },
    {
      name: "notices/tools-removed-only",
      input: { prev: { perm: "read", tools: ["grep", "read"] }, next: { perm: "read", tools: ["read"] } },
    },
    {
      name: "notices/tools-swapped",
      input: { prev: { perm: "read", tools: ["glob", "read"] }, next: { perm: "read", tools: ["grep", "read"] } },
    },
    {
      name: "notices/off-to-read",
      input: { prev: { perm: "off", tools: [] }, next: { perm: "read", tools: ["list"] } },
    },
    {
      name: "notices/read-to-off",
      input: { prev: { perm: "read", tools: ["list"] }, next: { perm: "off", tools: [] } },
    },
    {
      name: "notices/perm-and-tools-up",
      input: {
        prev: { perm: "read", tools: ["read", "list"] },
        next: { perm: "full", tools: ["read", "list", "write", "shell"] },
      },
    },
    {
      name: "notices/perm-and-tools-down",
      input: {
        prev: { perm: "full", tools: ["read", "list", "write", "shell"] },
        next: { perm: "write", tools: ["read", "list", "write"] },
      },
    },
    {
      name: "notices/next-has-no-tools",
      input: { prev: { perm: "off", tools: [] }, next: { perm: "read", tools: [] } },
    },
    {
      name: "notices/first-ever-empty-signature",
      input: { prev: null, next: { perm: "read", tools: ["list"] } },
    },
  ];
}

// ---------------- 主流程 ----------------
async function main() {
  const ctx = makeCtx();
  const suites = buildSystemSuites();
  const files = {};

  for (const fname of Object.keys(suites)) {
    const cases = [];
    for (const scenario of suites[fname]) {
      const recorded = await recordSystem(ctx, scenario);
      cases.push({
        name: scenario.name,
        input: recorded.input,
        expect: recorded.expect,
      });
    }
    files[fname] = cases;
  }

  const msgCases = [];
  for (const scenario of buildMessageSuite()) {
    const recorded = recordMessages(ctx, scenario);
    msgCases.push({ name: scenario.name, input: recorded.input, expect: recorded.expect });
  }
  files["messages.json"] = msgCases;

  const noticeCases = [];
  for (const scenario of buildNoticeSuite()) {
    const recorded = recordNotice(ctx, scenario);
    noticeCases.push({ name: scenario.name, input: recorded.input, expect: recorded.expect });
  }
  files["notices.json"] = noticeCases;

  let changed = 0;
  for (const fname of Object.keys(files)) {
    const body = JSON.stringify({
      version: 1,
      proto: 0,
      generated_by: "scripts/dev/record_prompt_fixtures.cjs",
      note: "golden：由当前浏览器控制面录制，prompt.py 必须逐字节复现",
      cases: files[fname],
    }, null, 2) + "\n";
    const target = path.join(OUT_DIR, fname);
    const before = fs.existsSync(target) ? fs.readFileSync(target, "utf8") : null;
    if (CHECK_ONLY) {
      if (before !== body) {
        console.error(`[drift] ${fname} 与当前 JS 不一致`);
        process.exitCode = 1;
      }
      continue;
    }
    if (before !== body) {
      fs.mkdirSync(OUT_DIR, { recursive: true });
      fs.writeFileSync(target, body, "utf8");
      changed += 1;
      console.log(`written ${fname} (${files[fname].length} cases)`);
    } else {
      console.log(`unchanged ${fname} (${files[fname].length} cases)`);
    }
  }
  if (CHECK_ONLY) {
    if (!process.exitCode) console.log("fixtures 与当前 JS 一致");
    return;
  }
  console.log(`done: ${changed} file(s) changed`);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
