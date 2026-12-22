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
//
// 成功输出一行 JSON 并以 0 退出；失败打印原因并以 1 退出。

import { spawn } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, "..", "..");
const CLIENT = join(ROOT, "web", "assets", "chat", "agent-client.js");

// Node 20（CI 的 windows 测试镜像）没有全局 WebSocket；CDP 需要它。
// 这是测试环境缺失，不是产品失败：以 3 退出，Python 侧按 skip 处理。
if (typeof WebSocket === "undefined") {
  console.error("浏览器冒烟跳过：当前 Node 没有全局 WebSocket（需要 Node 21+）");
  process.exit(3);
}

const DEFAULTS = {
  "cdp-port": 9333,
  timeout: 45000,
  conv: "",
  prompt: "浏览器冒烟：你好",
};

function parseArgs(argv) {
  const out = { ...DEFAULTS };
  for (let i = 0; i < argv.length; i += 1) {
    const key = argv[i];
    if (!key.startsWith("--")) continue;
    out[key.slice(2)] = argv[i + 1];
    i += 1;
  }
  return out;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitForCdp(port, timeout) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    try {
      const resp = await fetch(`http://127.0.0.1:${port}/json/version`);
      if (resp.ok) return await resp.json();
    } catch (e) { /* 还没起来 */ }
    await sleep(200);
  }
  throw new Error("CDP 在超时内没有起来");
}

class Cdp {
  constructor(ws) {
    this.ws = ws;
    this.seq = 0;
    this.pending = new Map();
    this.listeners = [];
    ws.addEventListener("message", (ev) => {
      let msg = null;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message || "CDP error"));
        else resolve(msg.result);
        return;
      }
      for (const fn of this.listeners) fn(msg);
    });
  }

  send(method, params = {}, sessionId) {
    const id = ++this.seq;
    const payload = { id, method, params };
    if (sessionId) payload.sessionId = sessionId;
    this.ws.send(JSON.stringify(payload));
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      setTimeout(() => {
        if (this.pending.has(id)) {
          this.pending.delete(id);
          reject(new Error(`CDP 超时：${method}`));
        }
      }, 20000);
    });
  }

  once(method) {
    return new Promise((resolve) => {
      const fn = (msg) => {
        if (msg.method === method) {
          this.listeners = this.listeners.filter((x) => x !== fn);
          resolve(msg.params);
        }
      };
      this.listeners.push(fn);
    });
  }
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const browser = args.browser || "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe";
  const port = Number(args["cdp-port"]);
  const timeout = Number(args.timeout);
  const url = args.url;
  if (!url) throw new Error("缺少 --url");

  const profile = mkdtempSync(join(tmpdir(), "dsh-cdp-"));
  const proc = spawn(browser, [
    "--headless=new",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    `--remote-debugging-port=${port}`,
    `--user-data-dir=${profile}`,
    "about:blank",
  ], { stdio: "ignore" });

  let cdp = null;
  try {
    const version = await waitForCdp(port, Math.min(timeout, 20000));
    const ws = new WebSocket(version.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
      ws.addEventListener("open", resolve, { once: true });
      ws.addEventListener("error", () => reject(new Error("CDP WebSocket 连接失败")), { once: true });
    });
    cdp = new Cdp(ws);

    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
    await cdp.send("Page.enable", {}, sessionId);
    await cdp.send("Runtime.enable", {}, sessionId);

    // 注入与 chat.html 完全相同的 agent-client.js
    const source = readFileSync(CLIENT, "utf8");
    await cdp.send("Page.addScriptToEvaluateOnNewDocument", { source }, sessionId);

    const clientErrors = [];
    cdp.listeners.push((msg) => {
      if (msg.method === "Runtime.exceptionThrown") {
        const d = msg.params && msg.params.exceptionDetails;
        clientErrors.push((d && (d.text || (d.exception && d.exception.description))) || "unknown");
      } else if (msg.method === "Runtime.consoleAPICalled" && msg.params.level === "error") {
        clientErrors.push(msg.params.args.map((a) => a.value || a.description || "").join(" "));
      }
    });

    const loaded = cdp.once("Page.loadEventFired");
    await cdp.send("Page.navigate", { url }, sessionId);
    await Promise.race([loaded, sleep(15000)]);

    const evaluate = async (expression) => {
      const result = await cdp.send("Runtime.evaluate", {
        expression, awaitPromise: true, returnByValue: true,
      }, sessionId);
      if (result.exceptionDetails) {
        const details = result.exceptionDetails;
        const desc = details.exception && details.exception.description;
        throw new Error("页面里执行失败：" + String(desc || details.text || JSON.stringify(details)));
      }
      return result.result.value;
    };
    const waitFor = async (expression, ms = 30000) => {
      const deadline = Date.now() + ms;
      while (Date.now() < deadline) {
        try {
          if (await evaluate(expression)) return true;
        } catch (e) { /* 页面还没就绪 */ }
        await sleep(250);
      }
      return false;
    };

    const waitForSelector = (selector, ms = 45000) =>
      waitFor(`!!document.querySelector(${JSON.stringify(selector)})`, ms);

    if (String(args.mode || "") === "console-redesign") {
      // 真 / 控制台：两栏顺序、模块边界、折叠默认值、MoE 字段搬移、自动保存提示。
      await cdp.send("Emulation.setDeviceMetricsOverride", {
        width: 1500, height: 1000, deviceScaleFactor: 1, mobile: false,
      }, sessionId);
      if (!(await waitFor("typeof state !== 'undefined' && !!(state.data && state.data.models) && typeof fillForm === 'function' && !!document.getElementById('harnessGroup')", 30000))) {
        const diag = await evaluate(`JSON.stringify({ href: location.href, title: document.title, state: typeof state, data: !!(state.data), models: !!(state.data && state.data.models), fillForm: typeof fillForm, harness: !!document.getElementById("harnessGroup"), toast: (document.getElementById("toast") || {}).textContent || "" })`);
        throw new Error("控制台场景：页面没有就绪 " + diag + " errors=" + JSON.stringify(clientErrors.slice(0, 8)));
      }
      const snap = await evaluate(`(() => {
        const box = (id) => {
          const el = document.getElementById(id);
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return { top: Math.round(r.top), left: Math.round(r.left), width: Math.round(r.width) };
        };
        const ids = ["modelsCard","statusGroup","permsGroup","lookCard","applyBar","paramsCard","filesCard","harnessGroup","diagGroup"];
        const order = ids.map((id) => ({ id, ...(box(id) || {}) }));
        const leftcol = box("modelsCard"), rightcol = box("paramsCard");
        const action = document.getElementById("applyBar");
        const harness = document.getElementById("harnessGroup");
        const summary = (id) => (document.getElementById(id) || {}).textContent || "";
        // 模拟非 MoE / MoE 两种能力，验证同一批节点被搬到正确位置，不复制 id。
        arrangeModelSpecificFields({ experts: 0 });
        const dense = {
          switchParent: document.getElementById("moeSwitchField").parentElement.id,
          numericParent: document.getElementById("moeNumericField").parentElement.id,
          advancedHidden: document.getElementById("advancedStartup").classList.contains("hidden"),
        };
        arrangeModelSpecificFields({ experts: 128 });
        const moe = {
          switchParent: document.getElementById("moeSwitchField").parentElement.id,
          numericParent: document.getElementById("moeNumericField").parentElement.id,
          advancedHidden: document.getElementById("advancedStartup").classList.contains("hidden"),
        };
        const cur = state.data.models[state.selected] || {};
        arrangeModelSpecificFields(cur);
        const sw = document.querySelector("#paramSwitches .switch-grid");
        const fileRows = Array.from(document.querySelectorAll("#filesCard .file-item")).map((el) => el.id);
        const params = document.getElementById("paramsCard");
        const visibleInside = (sel, root) => Array.from(root.querySelectorAll(sel)).filter((el) => {
          const d = el.closest("details");
          return !d || d.open;
        }).length;
        return JSON.stringify({
          order, leftcol, rightcol,
          overflowX: document.documentElement.scrollWidth > window.innerWidth + 1,
          actionPosition: getComputedStyle(action).position,
          harnessOpen: harness.open,
          harnessSummary: summary("harnessSummary"),
          harnessNet: summary("harnessNet"), harnessRounds: summary("harnessRounds"),
          harnessSandbox: summary("harnessSandbox"),
          fileRows,
          visibleSwitches: visibleInside(".switch-cell", sw || params),
          visibleSamplerMain: visibleInside(".sampling-main input", params),
          dense, moe,
          selectedLabel: (document.getElementById("editModelName") || {}).textContent || "",
          primary: document.getElementById("btnApply").textContent.trim(),
          reg: document.getElementById("btnRecommend").textContent.trim(),
          thinkSaveBtn: !!document.getElementById("sThinkMaxSave"),
          thinkHint: (document.getElementById("thinkMaxHint") || {}).textContent || "",
        });
      })()`);
      const behavior = JSON.parse(await evaluate(`(async () => {
        const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
        // think_max_tok：拦截请求证明输入后自动 POST；不碰临时面板的配置。
        const realFetch = window.fetch;
        const calls = [];
        window.fetch = async (url, opts) => {
          if (String(url).includes("/api/model/request-params")) {
            calls.push(JSON.parse((opts && opts.body) || "{}"));
            return new Response(JSON.stringify({ ok: true }), { status: 200, headers: { "Content-Type": "application/json" } });
          }
          return realFetch(url, opts);
        };
        try {
          fillForm();
          const max = document.getElementById("sThinkMax");
          max.value = "321";
          max.dispatchEvent(new Event("input", { bubbles: true }));
          const dirtyWhileThinkAuto = isFormDirty();
          await sleep(1150);
          const autoHint = document.getElementById("thinkMaxHint").textContent;
          // 普通启动参数改动 → dirty；重新 fillForm 后恢复干净。
          fillForm();
          const ctx = document.getElementById("ctx");
          ctx.value = String((Number(ctx.value) || 0) + 1024);
          const dirtyAfterCtx = isFormDirty();
          const baselineReset = fillForm() === undefined && !isFormDirty();

          // 问号圈：点击固定显示完整说明，再点关闭。
          const dot = document.querySelector("#statusGroup .help-dot");
          dot.click();
          const tip = document.querySelector(".tip");
          const helpOpen = { expanded: dot.getAttribute("aria-expanded"), visible: !!(tip && !tip.hidden), text: tip ? tip.textContent : "" };
          dot.click();
          const helpClosed = { expanded: dot.getAttribute("aria-expanded"), hidden: !tip || tip.hidden };

          // 模型卡：去掉下方重复的别名行；上方「改名」走真实 /api/model-name。
          const base = state.data.models[state.selected];
          Object.assign(base, { empty: false, exists: true, label: "旧名字", display_name: "",
            file: base.file || "demo.gguf", size: base.size || 1024, bundle_size: base.bundle_size || 1024,
            weights_size: base.weights_size || 1024, ctx: base.ctx || 8192, ngl: base.ngl || 35 });
          renderModels();
          const beforeName = (document.querySelector(".model .m-name") || {}).textContent || "";
          const hadAliasRow = document.querySelectorAll(".model .m-alias").length;
          const oldPrompt = window.prompt;
          window.prompt = () => "新名字";
          try { document.querySelector(".model [data-rename]").click(); } finally { window.prompt = oldPrompt; }
          for (let i = 0; i < 25 && ((state.data.models[state.selected] || {}).display_name || "") !== "新名字"; i++) await sleep(100);
          // 临时 conf 没有真实模型文件：refresh 会把 empty 置回 true，重新标记只为看刷新后的显示名。
          const refreshedBase = state.data.models[state.selected];
          refreshedBase.empty = false; refreshedBase.exists = true;
          renderModels();
          const rename = { beforeName, afterName: (document.querySelector(".model .m-name") || {}).textContent || "",
            hadAliasRow, renameEntry: !!document.querySelector(".model [data-rename]"),
            copyEntry: !!document.querySelector(".model .m-copy"), serverName: state.data.models[state.selected].display_name || "",
            nameInput: (document.getElementById("sModelName") || {}).value || "" };
          return JSON.stringify({ calls, dirtyWhileThinkAuto, autoHint, dirtyAfterCtx, baselineReset,
            help: { open: helpOpen, closed: helpClosed }, rename });
        } finally {
          window.fetch = realFetch;
        }
      })()`));
      if (args.screenshot) {
        const metrics = await cdp.send("Page.getLayoutMetrics", {}, sessionId);
        const cs = metrics.cssContentSize || metrics.contentSize || {};
        const shot = await cdp.send("Page.captureScreenshot", {
          format: "png", captureBeyondViewport: true,
          clip: { x: 0, y: 0, width: Math.max(1, Math.ceil(cs.width || 1500)), height: Math.min(3200, Math.max(1, Math.ceil(cs.height || 1000))), scale: 1 },
        }, sessionId);
        writeFileSync(args.screenshot, Buffer.from(shot.data, "base64"));
      }
      const out = { ok: true, mode: "console-redesign", snapshot: JSON.parse(snap), behavior, errors: clientErrors.slice(0, 12) };
      console.log(JSON.stringify(out));
      return 0;
    }

    if (String(args.mode || "") === "layout") {
      // 纯前端布局场景：不请求模型，直接往当前会话注入 8 轮消息来驱动真实 DOM。
      await cdp.send("Emulation.setDeviceMetricsOverride", {
        width: 1600, height: 900, deviceScaleFactor: 1, mobile: false,
      }, sessionId);
      if (!(await waitFor("!!(window.state && window.conv && window.renderChat && window.TLHWidthControls && window.TLHTurnRail)", 30000))) {
        throw new Error("布局场景：聊天页或新模块没有就绪");
      }
      if (!(await waitFor("document.querySelectorAll('#turnRailMarks .turn-rail-mark').length === 8 && !document.getElementById('turnRail').hidden", 10000))) {
        throw new Error("布局场景：轮次选择条没有出现 8 个刻度");
      }
      await sleep(250);
      const snapshot = async () => JSON.parse(await evaluate(`(() => {
        const main = document.querySelector("main");
        const thread = document.querySelector(".thread");
        const composer = document.querySelector(".composer .inner");
        const rail = document.getElementById("turnRail");
        const marks = Array.from(document.querySelectorAll("#turnRailMarks .turn-rail-mark"));
        const preview = document.getElementById("turnRailPreview");
        const cs = main ? getComputedStyle(main) : null;
        const measure = (el) => el ? Number(el.getBoundingClientRect().width.toFixed(1)) : 0;
        const pseudo = (el, which) => el ? getComputedStyle(el, which).transform : "";
        return JSON.stringify({
          widthVar: cs ? cs.getPropertyValue("--tlh-chat-width").trim() : "",
          threadWidth: measure(thread), composerWidth: measure(composer),
          handles: document.querySelectorAll(".width-handle").length,
          railHidden: !!(rail && rail.hidden), marks: marks.length,
          active: (marks.find((m) => m.classList.contains("is-active")) || {}).dataset ? (marks.find((m) => m.classList.contains("is-active")) || {}).dataset.turn : "",
          restTransform: pseudo(marks[0], "::before"), activeTransform: pseudo(marks[marks.length - 1], "::before"),
          previewHidden: !!(preview && preview.hidden),
          previewPrompt: (document.getElementById("turnRailPreviewPrompt") || {}).textContent || "",
          previewResponse: (document.getElementById("turnRailPreviewResponse") || {}).textContent || "",
          scrollTop: Number((document.getElementById("chatScroll").scrollTop || 0).toFixed(1)),
          scrollHeight: document.getElementById("chatScroll").scrollHeight,
          clientHeight: document.getElementById("chatScroll").clientHeight,
          saved: localStorage.getItem(window.TLHWidthControls.WIDTH_KEY),
        });
      })()`));
      const before = await snapshot();
      const firstMark = JSON.parse(await evaluate(`(() => {
        const r = document.querySelector("#turnRailMarks .turn-rail-mark").getBoundingClientRect();
        return JSON.stringify({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
      })()`));
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: firstMark.x, y: firstMark.y }, sessionId);
      await sleep(180);
      const hovered = await snapshot();
      const hoveredClass = await evaluate("document.querySelector('#turnRailMarks .turn-rail-mark').classList.contains('is-preview')");
      if (before.scrollTop <= 0) throw new Error("布局场景：合成消息没有撑出滚动范围，无法测轮次跳转");
      await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", button: "left", buttons: 1, clickCount: 1, x: firstMark.x, y: firstMark.y }, sessionId);
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", button: "left", buttons: 0, clickCount: 1, x: firstMark.x, y: firstMark.y }, sessionId);
      const jumped = await waitFor("document.querySelector('#turnRailMarks .turn-rail-mark.is-active') && document.querySelector('#turnRailMarks .turn-rail-mark.is-active').dataset.turn === '1'", 3000);
      await sleep(800);
      const afterJump = await snapshot();
      const dragHandle = async (side, dx) => {
        const p = JSON.parse(await evaluate(`(() => {
          const r = document.querySelector('.width-handle[data-side="${side}"]').getBoundingClientRect();
          return JSON.stringify({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
        })()`));
        await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: p.x, y: p.y }, sessionId);
        await sleep(80);
        await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", button: "left", buttons: 1, clickCount: 1, x: p.x, y: p.y }, sessionId);
        await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", button: "left", buttons: 1, x: p.x + dx, y: p.y + 8 }, sessionId);
        await sleep(150);
        await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", button: "left", buttons: 0, clickCount: 1, x: p.x + dx, y: p.y + 8 }, sessionId);
        await sleep(180);
      };
      await dragHandle("right", 100);
      const afterRight = await snapshot();
      await dragHandle("left", -20);
      const afterLeft = await snapshot();
      await cdp.send("Page.reload", { ignoreCache: true }, sessionId);
      const reloadedReady = await waitFor("!!(window.state && window.conv && window.TLHWidthControls)", 30000);
      await sleep(300);
      const afterReload = await snapshot();
      const out = {
        ok: true, mode: "layout", before, hovered, hoveredClass, jumped, afterJump,
        afterRight, afterLeft, reloadedReady, afterReload, errors: clientErrors.slice(0, 8),
      };
      console.log(JSON.stringify(out));
      return 0;
    }

    if (String(args.mode || "") === "language-autonyms") {
      // 语言下拉：切到 English 后菜单项仍应是“简体中文 / English”两个自称，不能变成
      // “Simplified Chinese / English”。通过真实设置弹窗 + 自绘 TLSelect 菜单验证。
      if (!(await waitFor("!!(window.I18N && window.I18N.setLang && document.getElementById('openSettings'))", 30000))) {
        throw new Error("语言场景：聊天页没有就绪");
      }
      const snap = async () => JSON.parse(await evaluate(`(() => {
        const sel = document.getElementById("sLang");
        const st = sel && sel._tlsel;
        return JSON.stringify({
          lang: document.documentElement.lang,
          options: sel ? Array.from(sel.options).map((o) => o.textContent) : [],
          button: st ? st.btn.textContent : "",
          items: st ? Array.from(st.menu.querySelectorAll(".tlsel-item")).map((x) => x.textContent) : [],
          menuOpen: !!(st && st.menu.classList.contains("show")),
        });
      })()`));
      await evaluate('(() => { window.I18N.setLang("en", { persist: false }); return true; })()');
      await sleep(150);
      await evaluate('(() => { document.getElementById("openSettings").click(); return true; })()');
      await sleep(150);
      const en = await snap();
      await evaluate("(() => { const s = document.getElementById('sLang'); if (s && s._tlsel) s._tlsel.btn.click(); return true; })()");
      await sleep(120);
      const enOpen = await snap();
      await evaluate('(() => { window.I18N.setLang("zh", { persist: false }); return true; })()');
      await sleep(150);
      const zh = await snap();
      const out = { ok: true, mode: "language-autonyms", en, enOpen, zh, errors: clientErrors.slice(0, 8) };
      console.log(JSON.stringify(out));
      return 0;
    }

    if (String(args.mode || "") === "settings-layout") {
      // 设置弹窗：四栏模块 + 全局默认背景（设置兜底，模型卡覆盖）。用真实 /chat 和临时面板。
      await cdp.send("Emulation.setDeviceMetricsOverride", {
        width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
      }, sessionId);
      if (!(await waitFor("typeof state !== 'undefined' && !!(state.settings) && typeof fillSettings === 'function' && !!document.getElementById('openSettings')", 30000))) {
        const diag = await evaluate(`JSON.stringify({ state: typeof state, settings: !!(state && state.settings), fillSettings: typeof fillSettings, open: !!document.getElementById("openSettings"), toast: (document.getElementById("toast") || {}).textContent || "", body: document.body.innerText.slice(0, 260) })`);
        throw new Error("设置场景：聊天页没有就绪 " + diag + " errors=" + JSON.stringify(clientErrors.slice(0, 10)));
      }
      await evaluate('(() => { document.getElementById("openSettings").click(); return true; })()');
      if (!(await waitFor("document.getElementById('settingsMask').style.display !== 'none' && !!document.querySelector('.settings-dlg .set-grid')", 10000))) {
        throw new Error("设置场景：设置弹窗没有打开");
      }
      await sleep(250);
      const snap = JSON.parse(await evaluate(`(() => {
        const grid = document.querySelector(".settings-dlg .set-grid");
        const mods = Array.from(grid.children).map((el) => ({
          id: el.id, title: (el.querySelector(".set-mod-title") || {}).textContent || "",
          left: Math.round(el.getBoundingClientRect().left), top: Math.round(el.getBoundingClientRect().top),
          width: Math.round(el.getBoundingClientRect().width),
        }));
        const owner = (id) => { const el = document.getElementById(id); return el && el.closest(".set-mod") ? el.closest(".set-mod").id : ""; };
        const groups = {
          personal: ["sUserName", "sUserAvatarImg", "sAccent", "sAccentColor", "sBgImage", "btnBgImage", "btnBgImageReset"],
          files: ["sLlamaExe", "sPickLlama", "sScanLlama", "sRootFolder", "sMigrateLegacy"],
          display: ["sLang", "sShowSpaces", "sTextOutline", "sStream", "sScrollReply"],
          harness: ["sSystem", "sSysAdv", "sToolLevel", "sSysOverride", "sSysOverrideText"],
        };
        const owners = {};
        Object.keys(groups).forEach((g) => { owners[g] = groups[g].map((id) => owner(id)); });
        const dlg = document.querySelector(".settings-dlg");
        return JSON.stringify({
          mods, owners,
          gridCols: getComputedStyle(grid).gridTemplateColumns.split(" ").length,
          modalWidth: Math.round(dlg.getBoundingClientRect().width),
          noHorizontalOverflow: dlg.scrollWidth <= dlg.clientWidth + 1,
          initialBg: state.settings.background || "",
          previewHidden: document.getElementById("sBgImage").style.display === "none",
        });
      })()`));
      const upload = JSON.parse(await evaluate(`(async () => {
        const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
        // 1x1 PNG，足够通过 FileReader → Image → canvas → JPEG data URL → 面板 sidecar 校验。
        const b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
        const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
        const file = new File([bytes], "bg.png", { type: "image/png" });
        const dt = new DataTransfer(); dt.items.add(file);
        const input = document.getElementById("bgImageFile");
        document.getElementById("sUserName").value = "未保存草稿";
        input.files = dt.files;
        input.dispatchEvent(new Event("change", { bubbles: true }));
        for (let i = 0; i < 50 && !(state.settings.background || ""); i++) await sleep(100);
        await sleep(300);
        const preview = document.getElementById("sBgImage");
        const rev = state.settings.background || "";
        const layers = [document.getElementById("bgA"), document.getElementById("bgB")];
        const bgUrl = layers.map((l) => (l && l.style.backgroundImage) || "").join(" ");
        const cfg = window.__skinCfg || {};
        const modelSel = document.getElementById("model");
        let modelId = modelSel ? modelSel.value : "";
        if (!modelId && modelSel) {
          const opt = document.createElement("option");
          opt.value = "qwen"; opt.textContent = "qwen"; modelSel.appendChild(opt); modelSel.value = "qwen"; modelId = "qwen";
        }
        const modelRole = (window.__themeAlias && window.__themeAlias[modelId]) || modelId;
        // 模型卡覆盖：同一切换帧里模型自己的 bg 优先于全局默认（themeCfg 按 role 存，themeAlias 把下拉值映射到 role）。
        window.__themeCfg = {}; window.__themeCfg[modelRole] = { bg: "modelrev" };
        if (typeof window.__themeRefresh === "function") window.__themeRefresh();
        await sleep(120);
        const overrideUrl = layers.map((l) => (l && l.style.backgroundImage) || "").join(" ");
        window.__themeCfg = {};
        if (typeof window.__themeRefresh === "function") window.__themeRefresh();
        await sleep(120);
        const fallbackUrl = layers.map((l) => (l && l.style.backgroundImage) || "").join(" ");
        return JSON.stringify({
          rev, cfgBg: cfg.background || "", previewShown: preview.style.display !== "none",
          previewSrc: preview.getAttribute("src") || "", hint: (document.getElementById("sBgHint") || {}).textContent || "",
          defaultSkinApplied: bgUrl.includes("role=__default__") && bgUrl.includes(rev),
          overrideApplied: overrideUrl.includes("role=" + encodeURIComponent(modelRole)) && overrideUrl.includes("rev=modelrev"),
          overrideUrl, modelRole,
          fallbackRestored: fallbackUrl.includes("role=__default__") && fallbackUrl.includes(rev),
          hasBackgroundClass: !!window.__hasModelBackground,
          draftName: document.getElementById("sUserName").value,
        });
      })()`));
      const cleared = JSON.parse(await evaluate(`(async () => {
        const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
        document.getElementById("btnBgImageReset").click();
        for (let i = 0; i < 40 && state.settings.background; i++) await sleep(100);
        await sleep(180);
        const layers = [document.getElementById("bgA"), document.getElementById("bgB")];
        return JSON.stringify({ rev: state.settings.background || "", cfgBg: (window.__skinCfg || {}).background || "",
          previewHidden: document.getElementById("sBgImage").style.display === "none",
          hint: (document.getElementById("sBgHint") || {}).textContent || "",
          layerUrl: layers.map((l) => (l && l.style.backgroundImage) || "").join(" "),
          hasBackgroundClass: !!window.__hasModelBackground,
          draftName: document.getElementById("sUserName").value });
      })()`));
      if (args.screenshot) {
        const shot = await cdp.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false }, sessionId);
        writeFileSync(args.screenshot, Buffer.from(shot.data, "base64"));
      }
      const out = { ok: true, mode: "settings-layout", snapshot: snap, upload, cleared, errors: clientErrors.slice(0, 12) };
      console.log(JSON.stringify(out));
      return 0;
    }

    if (String(args.mode || "") === "ask-surface") {
      // ask_user 卡片：模拟自定义背景图的「按背景亮度切字色」状态，检查历史/实时两种
      // 挂载方式与普通回答气泡同一背景，且卡内实色按钮/输入框恢复主题原字色（不白字白底）。
      await cdp.send("Emulation.setDeviceMetricsOverride", {
        width: 1400, height: 900, deviceScaleFactor: 1, mobile: false,
      }, sessionId);
      if (!(await waitFor("!!(window.state && window.conv && window.addRow && window.showAskQuestion && window.renderTrace && window.syncWelcomeState)", 30000))) {
        throw new Error("询问卡片场景：聊天页没有就绪");
      }
      const snapshot = JSON.parse(await evaluate(`(() => {
        const app = document.getElementById("app");
        const thread = document.getElementById("thread");
        window.__hasModelBackground = true;
        const liveBub = window.addRow("assistant", "普通回答", null, null, null, "qwen");
        window.showAskQuestion(liveBub, {
          callId: "live-ask", question: "实时询问：选一个", options: ["甲", "乙"], ticket: "surface-test",
        });
        const tc = { id: "hist-ask", type: "function", function: {
          name: "ask_user", arguments: JSON.stringify({ question: "历史询问：选一个", options: ["A", "B"] }),
        } };
        window.renderTrace(null, tc, "用户回答：A", thread);
        window.syncWelcomeState();
        app.classList.add("has-model-bg", "bg-ink-light");
        app.classList.remove("bg-ink-dark", "no-text-outline");
        const liveCard = liveBub.querySelector(".ask-card");
        const histCard = thread.querySelector(":scope > .ask-row .ask-card");
        if (!liveCard || !histCard) throw new Error("ask cards missing");
        const cs = (el) => getComputedStyle(el);
        const pick = (el) => ({
          left: Number(el.getBoundingClientRect().left.toFixed(1)),
          width: Number(el.getBoundingClientRect().width.toFixed(1)),
          color: cs(el).color, bgColor: cs(el).backgroundColor, bgImage: cs(el).backgroundImage,
          radius: cs(el).borderRadius, borderTop: cs(el).borderTopWidth, padding: cs(el).padding,
        });
        const opt = histCard.querySelector(".ask-option");
        const liveOpt = liveCard.querySelector(".ask-option");
        const input = liveCard.querySelector(".ask-answer");
        const questionEl = histCard.querySelector(".ask-question");
        return JSON.stringify({
          bodyColor: cs(document.body).color,
          adaptive: cs(document.querySelector(".chat")).getPropertyValue("--text").trim(),
          hist: pick(histCard), liveBubble: pick(liveBub), liveCard: pick(liveCard),
          questionColor: cs(questionEl).color,
          liveQuestionColor: cs(liveCard.querySelector(".ask-question")).color,
          titleColor: cs(questionEl.previousElementSibling).color,
          optionColor: cs(opt).color, optionBg: cs(opt).backgroundColor, optionOpacity: cs(opt).opacity,
          liveOptionColor: cs(liveOpt).color, liveOptionBg: cs(liveOpt).backgroundColor,
          inputColor: cs(input).color, inputBg: cs(input).backgroundColor,
          placeholderColor: getComputedStyle(input, "::placeholder").color,
        });
      })()`));
      const out = { ok: true, mode: "ask-surface", snapshot, errors: clientErrors.slice(0, 8) };
      console.log(JSON.stringify(out));
      return 0;
    }

    let switchGate = null;
    let scrollCheck = null;
    let deleteCheck = null;
    let prefillCheck = null;
    let softRefreshCheck = null;
    let hardReloadCheck = null;
    let toolPendingCheck = null;
    let reloadApprovalCheck = null;
    let messagesBefore = 0;
    const chatMode = String(args.mode || "chat");
    if (String(args.mode || "module") === "chat" ||
        String(args.mode || "").startsWith("approval") ||
        String(args.mode || "") === "abort" ||
        String(args.mode || "") === "abort-delete" ||
        String(args.mode || "") === "switch" ||
        String(args.mode || "") === "scroll" ||
        chatMode === "prefill" || chatMode === "prefill-progress" || chatMode === "soft-refresh" || chatMode === "hard-reload" ||
        chatMode === "hard-reload-approval") {
      // 真聊天页：开开关 → 往输入框发一句 → 等服务端把消息写回来
      if (!(await waitFor("!!(window.state && window.conv && window.conv())", 30000))) {
        throw new Error("聊天页没就绪（state/conv 拿不到）");
      }
      if (args["new-conv"]) {
        const newId = await evaluate(`(() => {
          const w = window.state.workspaces.find((x) => x.id === window.state.activeWs);
          if (!w) return "";
          const c = window.newConv(${JSON.stringify(String(args["conv-title"] || "冒烟测试"))});
          if (${JSON.stringify(String(args.model || ""))}) c.model = ${JSON.stringify(String(args.model || ""))};
          w.convs.push(c);
          window.state.activeConv = c.id;
          window.save();
          window.renderAll();
          return c.id;
        })()`);
        if (!newId) throw new Error("没有工作区，无法新建测试会话");
        await sleep(1000);
      }
      if (args["conv-id"]) {
        await evaluate(`(() => {
          const want = ${JSON.stringify(String(args["conv-id"]))};
          for (const w of window.state.workspaces || []) {
            const hit = (w.convs || []).find((c) => c && String(c.id) === want);
            if (hit) {
              window.state.activeWs = w.id;
              window.state.activeConv = hit.id;
              window.save();
              window.renderAll();
              return true;
            }
          }
          return false;
        })()`);
        await sleep(600);
      }
      messagesBefore = Number(await evaluate("window.conv() ? window.conv().messages.length : 0")) || 0;
      await evaluate(`(() => {
        window.state.settings.serverAgent = true;
        window.modelId = window.conv().model || window.modelId || "qwen";
        const input = document.getElementById("input");
        input.value = ${JSON.stringify(String(args.prompt))};
        window.send();
        return true;
      })()`);

      const mode = String(args.mode || "chat");
      if (mode === "prefill" || mode === "prefill-progress") {
        // 上游在首帧前长时间准备（Python 侧设 delay_before）：气泡里必须有非空状态。
        const sawPending = await waitFor(`(() => {
          const el = document.querySelector("#thread .turn-pending");
          return !!(el && /Prefill/.test(el.textContent || ""));
        })()`, 15000);
        const before = JSON.parse(await evaluate(`JSON.stringify({
          pending: !!document.querySelector("#thread .turn-pending"),
          label: (document.querySelector("#thread .turn-pending-text") || {}).textContent || "",
          answer: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
          busy: !!(window.activeConvBusy && window.activeConvBusy()),
        })`));

        const progressSnap = () => evaluate(`JSON.stringify((() => {
          const wrap = document.querySelector("#thread .turn-pending-progress");
          const bar = document.querySelector("#thread .turn-pending-bar");
          const fill = document.querySelector("#thread .turn-pending-bar > i");
          return { hidden: !wrap || wrap.hidden, pct: (document.querySelector("#thread .turn-pending-pct") || {}).textContent || "",
            width: fill ? fill.style.width : "", role: bar ? bar.getAttribute("role") : "",
            now: bar ? bar.getAttribute("aria-valuenow") : "", valuetext: bar ? bar.getAttribute("aria-valuetext") : "" };
        })())`);
        let at40 = null, at80 = null;
        if (mode === "prefill-progress") {
          await waitFor('((document.querySelector("#thread .turn-pending-pct") || {}).textContent || "") === "40%"', 5000);
          at40 = JSON.parse(await progressSnap());
          await waitFor('((document.querySelector("#thread .turn-pending-pct") || {}).textContent || "") === "80%"', 5000);
          at80 = JSON.parse(await progressSnap());
        }
        const answerSeen = await waitFor(`(() => {
          const b = document.querySelector("#thread .row.assistant .bub");
          return !!(b && !b.querySelector(".turn-pending") && (b.textContent || "").trim());
        })()`, 30000);
        await sleep(120);
        const after = JSON.parse(await evaluate(`JSON.stringify({
          pending: !!document.querySelector("#thread .turn-pending"),
          answer: ((document.querySelector("#thread .row.assistant .bub") || {}).textContent || "").trim(),
        })`));
        if (!sawPending || !answerSeen) throw new Error("Prefill 状态或首字没有出现：" + JSON.stringify({ sawPending, answerSeen, before, after }));
        prefillCheck = { sawPending, answerSeen, before, after, at40, at80 };
      }
      if (mode === "soft-refresh") {
        const partial = await waitFor(
          `!!((document.querySelector("#thread .stream-raw") || {}).textContent || "").trim()`, 15000);
        if (!partial) throw new Error("没有等到流式正文，无法测软刷新");
        await evaluate(`(() => {
          window.__softMarker = "same-document";
          document.getElementById("openSettings").click();
          return true;
        })()`);
        const opened = await waitFor(`!!(window.setMask && window.setMask.style.display !== "none")`, 5000);
        await evaluate(`(() => {
          document.getElementById("sSystem").value = "未保存的设置草稿（软刷新不能覆盖）";
          return true;
        })()`);
        const before = JSON.parse(await evaluate(`JSON.stringify({
          marker: window.__softMarker || "",
          open: !!window.setMask && window.setMask.style.display !== "none",
          draft: document.getElementById("sSystem").value,
          answer: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
          busy: !!(window.activeConvBusy && window.activeConvBusy()),
        })`));
        const soft = JSON.parse(await evaluate(`(async () => JSON.stringify({ ok: await window.tlhSoftRefresh() }))()`));
        const softImmediate = await evaluate(`document.getElementById("sSystem").value`);
        await sleep(500);
        const after = JSON.parse(await evaluate(`JSON.stringify({
          marker: window.__softMarker || "",
          open: !!window.setMask && window.setMask.style.display !== "none",
          draft: document.getElementById("sSystem").value,
          answer: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
          busy: !!(window.activeConvBusy && window.activeConvBusy()),
        })`));
        after.softImmediate = softImmediate;
        softRefreshCheck = { opened, soft, before, after,
          grew: after.answer.length > before.answer.length };
        await evaluate("window.setClose ? window.setClose() : true");
      }
      if (mode === "hard-reload") {
        const partial = await waitFor(
          `!!((document.querySelector("#thread .stream-raw") || {}).textContent || "").trim()`, 15000);
        if (!partial) throw new Error("没有等到流式正文，无法测硬刷新");
        const before = JSON.parse(await evaluate(`JSON.stringify({
          conv: window.conv().id,
          answer: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
          busy: !!(window.activeConvBusy && window.activeConvBusy()),
          roles: window.conv().messages.map((m) => m.role),
        })`));
        await evaluate(`(() => { window.__beforeReloadMarker = "old-document"; return true; })()`);
        await cdp.send("Page.reload", { ignoreCache: true }, sessionId);
        const ready = await waitFor(`!!(window.state && window.conv && window.conv() && window.tlhSoftRefresh)`, 30000);
        if (!ready) throw new Error("硬刷新后聊天页没就绪");
        const markerGone = await evaluate(`typeof window.__beforeReloadMarker === "undefined"`);
        const trace = [];
        let reattached = false;
        const traceStart = Date.now();
        for (let i = 0; i < 160; i += 1) {
          let snap = null;
          try {
            snap = JSON.parse(await evaluate(`JSON.stringify({
              busy: !!(window.activeConvBusy && window.activeConvBusy()),
              local: !!(window.localStreamForConv && window.localStreamForConv(window.conv().id)),
              remote: !!(window.remoteRunForConv && window.remoteRunForConv(window.conv().id)),
              pending: !!document.querySelector("#thread .turn-pending"),
              pendingLabel: (document.querySelector("#thread .turn-pending-text") || {}).textContent || "",
              raw: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
              roles: window.conv().messages.map((m) => m.role),
              modelId: window.modelId || "",
              convModel: window.conv().model || "",
              remoteEntry: window.remoteRunForConv ? window.remoteRunForConv(window.conv().id) : null,
            })`));
          } catch (e) { snap = { error: String(e).slice(0, 120) }; }
          const prev = trace[trace.length - 1] || {};
          if (snap && snap.roles && (i === 0 || (snap.busy !== prev.busy
              || snap.roles.length !== (prev.roles || []).length
              || !!snap.raw !== !!prev.raw || !!snap.modelId !== !!prev.modelId))) {
            trace.push(Object.assign({ ms: Date.now() - traceStart }, snap));
          }
          if (snap && snap.busy && snap.raw && snap.raw.trim()) { reattached = true; break; }
          if (snap && snap.roles && !snap.busy && snap.roles.includes("assistant")) break;
          await sleep(100);
        }
        const during = JSON.parse(await evaluate(`JSON.stringify({
          conv: window.conv().id,
          markerGone: typeof window.__beforeReloadMarker === "undefined",
          busy: !!(window.activeConvBusy && window.activeConvBusy()),
          answer: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
          pending: !!document.querySelector("#thread .turn-pending"),
          roles: window.conv().messages.map((m) => m.role),
        })`));
        if (!reattached) throw new Error("硬刷新后没有重新接上正在生成的回答：" + JSON.stringify({ before, during, trace, errors: clientErrors.slice(-8) }));
        hardReloadCheck = { before, ready, markerGone, reattached, during, trace };
      }
      if (mode === "hard-reload-approval") {
        const opened = await waitForSelector(".dlg .approve-args", 20000);
        if (!opened) throw new Error("硬刷新前没有出现审批框");
        await evaluate(`(() => { window.__beforeReloadMarker = "old-document"; return true; })()`);
        await cdp.send("Page.reload", { ignoreCache: true }, sessionId);
        const ready = await waitFor(`!!(window.state && window.conv && window.conv() && window.tlhSoftRefresh)`, 30000);
        const reopened = ready && await waitForSelector(".dlg .approve-args", 20000);
        const snap = reopened ? JSON.parse(await evaluate(`JSON.stringify({
          markerGone: typeof window.__beforeReloadMarker === "undefined",
          busy: !!(window.activeConvBusy && window.activeConvBusy()),
          approvalOpen: !!document.querySelector(".dlg .approve-args"),
          pending: (document.querySelector("#thread .turn-pending-text") || {}).textContent || "",
        })`)) : {};
        reloadApprovalCheck = { ready, reopened, snap };
        if (!reopened) throw new Error("硬刷新后审批框没有恢复：" + JSON.stringify(reloadApprovalCheck));
        // 点恢复后的允许按钮，等正常收尾。
        for (let i = 0; i < 80; i += 1) {
          const done = await evaluate(`(() => {
            const pre = document.querySelector(".dlg .approve-args");
            if (!pre) return true;
            const dlg = pre.closest(".dlg");
            const btn = dlg && dlg.querySelector("[data-yes]");
            if (btn) btn.click();
            return false;
          })()`);
          if (done) break;
          await sleep(200);
        }
      }
      if (mode === "approval-status") {
        // 无正文/思考、模型先调用工具：审批等待期间气泡里也要有「正在调用工具」。
        const sawCall = await waitFor(`(() => {
          const el = document.querySelector("#thread .turn-pending-text");
          return !!(el && /正在调用工具：write_file/.test(el.textContent || ""));
        })()`, 15000);
        const snap = JSON.parse(await evaluate(`JSON.stringify({
          pending: !!document.querySelector("#thread .turn-pending"),
          label: (document.querySelector("#thread .turn-pending-text") || {}).textContent || "",
          raw: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
          think: !!document.querySelector("#thread details.think"),
          approvalOpen: !!document.querySelector(".dlg .approve-args"),
        })`));
        if (!sawCall || !snap.pending || snap.raw || snap.think) {
          throw new Error("先调工具时没有可见提示：" + JSON.stringify(snap));
        }
        toolPendingCheck = { sawCall, snap };
      }
      if (mode.startsWith("approval")) {
        if (!(await waitForSelector("[data-yes]", 45000))) {
          throw new Error("没等到审批弹窗");
        }
        const selector = mode === "approval-deny" ? "[data-no]" : "[data-yes]";
        // 页面上可能同时叠着别的弹窗（首次运行会弹设置），所以只点**审批框**里的按钮：
        // 它由 approveTool 渲染，body 里一定有 .approve-args。
        // 另外弹窗元素先出现、onclick 后绑定，点一次可能落空 —— 点到它消失为止。
        const click = `(() => {
          const pre = document.querySelector(".dlg .approve-args");
          const dlg = pre ? pre.closest(".dlg") : null;
          if (!dlg) return false;
          const btn = dlg.querySelector(${JSON.stringify(selector)});
          if (btn) btn.click();
          return !document.querySelector(".dlg .approve-args");
        })()`;
        let closed = false;
        for (let i = 0; i < 60; i += 1) {
          closed = await evaluate(click);
          if (closed) break;
          await sleep(250);
        }
        if (!closed) {
          const info = await evaluate(`JSON.stringify({
            count: document.querySelectorAll("[data-yes]").length,
            titles: Array.from(document.querySelectorAll(".dlg-h")).map((n) => n.textContent),
            agent: !!(window.state && window.state.settings && window.state.settings.serverAgent),
            roles: (window.conv ? window.conv().messages : []).map((m) => m.role),
            thread: ((document.querySelector("#thread") || {}).textContent || "").slice(-300),
          })`);
          throw new Error("审批弹窗点不掉：" + info + " | 页面错误：" + clientErrors.slice(0, 3).join(" ; "));
        }
      }
      if (mode === "abort" || mode === "abort-delete") {
        // 给上游留出吐前几段的时间再点停止；太早停止等同"还没开始"，测不到中断落库
        if (args["abort-when-text"]) {
          await waitFor("!!document.querySelector('#thread .row.assistant .bub .stream-raw') || [...document.querySelectorAll('#thread details.think summary')].some((s) => s.textContent.indexOf('思考中') >= 0)", 20000);
        } else {
          await sleep(Number(args["abort-after"] || 1200));
        }
        await evaluate("window.stopStream(); true");
        // 不手动 loadState：页面自己要在断线后等落库再重绘（2026-12-14 修复），
        // 这里只等 agent-render/state 的轮询把中断占位和删除入口带回来。
      }
      if (mode === "abort-delete") {
        const delSelector = String(args["delete-selector"] || ".delq");
        if (!(await waitForSelector("#thread " + delSelector, 20000))) {
          throw new Error("停止后没有出现删除入口：" + delSelector);
        }
        const before = JSON.parse(await evaluate(`JSON.stringify({
          answer: !!document.querySelector("#thread .row.assistant .bub"),
          delq: document.querySelectorAll("#thread .delq").length,
          del: document.querySelectorAll("#thread .del").length,
        })`));
        await evaluate("document.querySelector('#thread " + delSelector + "').click(); true");
        if (!(await waitForSelector(".dlg [data-yes]", 5000))) {
          throw new Error("点击删除后没有确认窗口");
        }
        // 模拟确认窗口打开期间另一个 reload/409 冲突重绘线程。
        await evaluate("(async () => { await window.loadState({ preserveActive: true }); window.renderAll(); return true; })()");
        await sleep(400);
        const during = JSON.parse(await evaluate(`JSON.stringify({
          dialog: !!document.querySelector(".dlg [data-yes]"),
          answer: !!document.querySelector("#thread .row.assistant .bub"),
          delq: document.querySelectorAll("#thread .delq").length,
          del: document.querySelectorAll("#thread .del").length,
        })`));
        await evaluate("document.querySelector('.dlg [data-yes]').click(); true");
        const deleted = await waitFor(`!document.querySelector('.dlg [data-yes]') && window.conv().messages.length === ${messagesBefore} && !window.busy`, 20000);
        const after = JSON.parse(await evaluate(`JSON.stringify({
          messages: window.conv().messages.length,
          answer: !!document.querySelector("#thread .row.assistant .bub"),
        })`));
        deleteCheck = { before, during, after, deleted, messagesBefore };
        console.log(JSON.stringify({ ok: deleted, mode: "abort-delete", deleteCheck }));
        return deleted ? 0 : 1;
      }
      if (mode === "switch") {
        // 回答中切到新会话：旧流必须继续，且新会话发送要按单模型规则被拦截。
        const c1 = await evaluate("(() => { window.__c1 = window.conv().id; return window.__c1; })()");
        await evaluate("document.getElementById('convNew').click(); true");
        const switched = await waitFor(
          `window.conv().id !== ${JSON.stringify(c1)} && !!(document.querySelector('.conv-busy'))`, 10000);
        if (!switched) throw new Error("切会话后没出现运行标记，或旧会话流被中止");
        await evaluate(`(() => {
          const input = document.getElementById("input");
          input.value = "另一个会话里的草稿";
          input.dispatchEvent(new Event("input", { bubbles: true }));
          document.getElementById("btnSend").click();
          return true;
        })()`);
        await sleep(350);
        switchGate = JSON.parse(await evaluate(`JSON.stringify({
          busy: !!window.busy,
          active: window.conv().id,
          queue: window.conv().queue.length,
          messages: window.conv().messages.length,
          input: document.getElementById("input").value,
          spinners: document.querySelectorAll(".conv-busy").length,
        })`));
        // 等过保存防抖：后台流更新服务端 updatedAt 时，切会话的保存会撞 409；
        // 当前选择不能被服务端旧 active 抢回去。
        await sleep(800);
        switchGate.stayed = JSON.parse(await evaluate(`JSON.stringify({
          active: window.conv().id, busy: !!window.busy,
        })`));
        // 在旧流还没结束前切回去，检验会话线程缓存/实时气泡没有丢。
        await evaluate(`(() => {
          const rows = Array.from(document.querySelectorAll("#convList .conv"));
          const old = rows.find((r) => r.textContent.includes("浏览器冒烟")) || rows[1];
          if (old) old.click();
          else { window.state.activeConv = window.__c1; window.save(); window.renderAll(); }
          return true;
        })()`);
        await waitFor(`window.conv().id === ${JSON.stringify(c1)}`, 10000);
      }
      if (mode === "scroll") {
        // 等答案已经撑出滚动空间后把滚动条拉到顶部：回答继续增长时不能把它抢回底部。
        const obs = [];
        let hadScroll = false;
        for (let i = 0; i < 100; i += 1) {
          const x = JSON.parse(await evaluate(`(() => {
            const b = document.getElementById("chatScroll");
            const t = document.getElementById("thread");
            return JSON.stringify({ busy: !!window.busy, h: b ? b.scrollHeight : 0,
              c: b ? b.clientHeight : 0, text: (t || {}).textContent ? t.textContent.length : 0,
              rows: document.querySelectorAll("#thread .row").length,
              stream: !!(window.streamForConv && window.conv() && window.streamForConv(window.conv().id)),
              msg: (window.conv() ? window.conv().messages.length : -1) });
          })()`));
          if (i % 4 === 0) obs.push(x);
          if (x.busy && x.h > x.c + 200) { hadScroll = true; break; }
          await sleep(250);
        }
        if (!hadScroll) throw new Error("滚动测试时回答没有持续输出或没有撑出页面高度：" + JSON.stringify(obs.slice(-6)));
        await evaluate("document.getElementById('chatScroll').scrollTop = 0; true");
        await sleep(1200);
        scrollCheck = { during: JSON.parse(await evaluate(`(() => {
          const b = document.getElementById("chatScroll");
          return JSON.stringify({ top: b.scrollTop, height: b.scrollHeight, client: b.clientHeight, busy: !!window.busy });
        })()`)) };
      }

      const ok = await waitFor(
        `window.conv().messages.some((m) => m.role === "assistant")
          && !(typeof window.activeConvBusy === "function" && window.activeConvBusy())`, 60000);
      if (!ok) {
        const diag = await evaluate(`JSON.stringify({
          busy: !!window.busy,
          roles: (window.conv ? window.conv().messages : []).map((m) => m.role),
          dialog: !!document.querySelector("[data-yes]"),
          thread: ((document.querySelector("#thread") || {}).textContent || "").slice(0, 300),
          ctrl: !!window.ctrl,
        })`);
        throw new Error("聊天页没有出现回答：" + diag);
      }
      const messages = JSON.parse(await evaluate("JSON.stringify(window.conv().messages)"));
      const assistant = messages.filter((m) => m.role === "assistant").pop() || {};
      const user = messages.filter((m) => m.role === "user").pop() || {};
      if (!user.content) throw new Error("提问没有落库：" + JSON.stringify(messages));
      if (!assistant.content && !assistant.interrupted && !assistant.failed) {
        throw new Error("助手消息是空的：" + JSON.stringify(assistant));
      }
      const deleteButtons = JSON.parse(await evaluate(`JSON.stringify({
        question: document.querySelectorAll("#thread .delq").length,
        round: document.querySelectorAll("#thread .del").length,
      })`));
      if (scrollCheck) {
        scrollCheck.after = JSON.parse(await evaluate(`(() => {
          const b = document.getElementById("chatScroll");
          return JSON.stringify({ top: b.scrollTop, height: b.scrollHeight, client: b.clientHeight, busy: !!window.busy });
        })()`));
      }
      const out = {
        ok: true, mode: mode, user: user.content, content: assistant.content,
        interrupted: !!assistant.interrupted, failed: !!assistant.failed,
        roles: messages.map((m) => m.role),
        tools: messages.filter((m) => m.role === "tool").map((m) => m.content),
        deleteButtons: deleteButtons,
      };
      if (switchGate) out.switchGate = switchGate;
      if (scrollCheck) out.scrollCheck = scrollCheck;
      if (prefillCheck) out.prefillCheck = prefillCheck;
      if (softRefreshCheck) out.softRefreshCheck = softRefreshCheck;
      if (hardReloadCheck) out.hardReloadCheck = hardReloadCheck;
      if (toolPendingCheck) out.toolPendingCheck = toolPendingCheck;
      if (reloadApprovalCheck) out.reloadApprovalCheck = reloadApprovalCheck;
      console.log(JSON.stringify(out));
      return 0;
    }

    const expression = `(async () => {
      const events = [];
      await window.streamAgentTurn({
        conv: ${JSON.stringify(String(args.conv || ""))},
        prompt: ${JSON.stringify(String(args.prompt))},
        onEvent: (e) => events.push({ type: e.type, data: e.data }),
      });
      return JSON.stringify(events);
    })()`;
    const result = await cdp.send("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    }, sessionId);
    if (result.exceptionDetails) {
      throw new Error("页面里执行失败：" + JSON.stringify(result.exceptionDetails.text || result.exceptionDetails));
    }
    const events = JSON.parse(result.result.value);
    const types = events.map((e) => e.type);
    const problems = [];
    if (types[0] !== "turn.started") problems.push("第一帧不是 turn.started: " + types.join(","));
    if (!types.includes("turn.finished")) problems.push("没有收到 turn.finished");
    if (!types.includes("message.delta")) problems.push("没有收到任何 message.delta");
    if (problems.length) throw new Error(problems.join(" / "));

    const finished = events[events.length - 1].data || {};
    console.log(JSON.stringify({
      ok: true,
      types,
      finish_reason: finished.finish_reason,
      content: (finished.message || {}).content || "",
    }));
    return 0;
  } finally {
    if (cdp) {
      try { cdp.ws.close(); } catch (e) { /* ignore */ }
    }
    proc.kill();
    await sleep(300);
    try { rmSync(profile, { recursive: true, force: true }); } catch (e) { /* ignore */ }
  }
}

main().then((code) => process.exit(code)).catch((err) => {
  const message = err && err.message ? err.message : String(err);
  // 退出码 3 = 环境问题（浏览器起不来/连不上 CDP），调用方应当 skip 而不是判红；
  // 其余失败都是"我们的代码真的有问题"。
  const envProblem = /CDP 在超时内没有起来|CDP WebSocket 连接失败|spawn|ENOENT|WebSocket is not defined/i.test(message);
  console.error("浏览器冒烟失败：" + message);
  process.exit(envProblem ? 3 : 1);
});
