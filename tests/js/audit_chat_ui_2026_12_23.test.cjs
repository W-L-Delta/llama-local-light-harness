// audit_chat_ui_2026_12_23.test.cjs —— 2026-12-23 聊天前端审计（UI 行为）测试（node + vm + 最小 DOM）
//
// FE-14 拖柄/轮次条 aria-label 随语言切换、设置打开时动态提示重译（不写输入值）；
// FE-16 设置同款弹窗组件的焦点管理：无输入框 dialog 入内聚焦、Tab 陷阱、Esc/遮罩关闭还原焦点、
//       aria-labelledby/tabindex、叠层 Esc 只关最上层；
// FE-17 ask_user 实时卡片挂 #thread：下一轮清气泡/换行不清掉，settle 后就地收尾，历史重载不重复。
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const CHAT = path.join(ROOT, "web", "assets", "chat");
const readChat = (name) => fs.readFileSync(path.join(CHAT, name), "utf8");
const tick = (ms) => new Promise((r) => setTimeout(r, ms || 0));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let passed = 0;
const failures = [];
async function check(name, fn) {
  try { await fn(); passed += 1; }
  catch (e) { failures.push(name + ": " + (e.stack || e.message)); }
}

// ============================================================ 最小 DOM（dialog / ask 卡片用）
class FakeEl {
  constructor(tag, doc) {
    this.tagName = String(tag || "div").toUpperCase();
    this.doc = doc;
    this.children = [];
    this.parentNode = null;
    this.className = "";
    this.dataset = {};
    this.style = {};
    this.attributes = {};
    this._text = "";
    this._html = "";
    this.disabled = false;
    this.hidden = false;
    this.tabIndex = undefined;
  }
  get textContent() { return this._text; }
  set textContent(v) { this._text = String(v == null ? "" : v); this.children = []; }
  get innerHTML() { return this._html; }
  set innerHTML(v) { this._html = String(v == null ? "" : v); this.children = []; this._text = ""; if (this._html.includes('role="dialog"')) this._parseDialog(this._html); }
  _parseDialog(html) {
    const mk = (tag, cls) => { const e = new FakeEl(tag, this.doc); if (cls) e.className = cls; return e; };
    const dm = /class="dlg([^"]*)"/.exec(html) || [];
    const box = mk("div", "dlg" + (dm[1] || ""));
    const aria = /aria-labelledby="([^"]+)"/.exec(html);
    if (aria) box.attributes["aria-labelledby"] = aria[1];
    box.attributes.role = "dialog";
    box.attributes["aria-modal"] = "true";
    box.attributes.tabindex = "-1";
    box.tabIndex = -1;
    const tm = /<div class="dlg-h" id="([^"]+)">([\s\S]*?)<\/div>/.exec(html) || [];
    const head = mk("div", "dlg-h");
    head.id = tm[1] || "";
    head.attributes.id = head.id;
    head._text = tm[2] || "";
    const bodyHtml = (/<div class="dlg-b">([\s\S]*?)<\/div>\s*<div class="dlg-f">/.exec(html) || [])[1] || "";
    const body = mk("div", "dlg-b");
    const im = /<input[^>]*id="([^"]+)"[^>]*>/.exec(bodyHtml);
    if (im) {
      const inp = mk("input");
      inp.id = im[1];
      inp.attributes.id = inp.id;
      inp.value = (/value="([^"]*)"/.exec(im[0]) || [])[1] || "";
      inp.tabIndex = 0;
      body.appendChild(inp);
    }
    const foot = mk("div", "dlg-f");
    const no = mk("button", "ghost");
    no.attributes["data-no"] = "1"; no.tabIndex = 0; no._text = "取消";
    const yes = mk("button", "primary");
    yes.attributes["data-yes"] = "1"; yes.tabIndex = 0; yes._text = "允许";
    foot.appendChild(no); foot.appendChild(yes);
    box.appendChild(head); box.appendChild(body); box.appendChild(foot);
    this.appendChild(box);
  }
  setAttribute(k, v) { this.attributes[k] = String(v); if (k === "tabindex") this.tabIndex = Number(v); }
  getAttribute(k) { return this.attributes[k]; }
  removeAttribute(k) { delete this.attributes[k]; }
  addEventListener(type, fn) { (this._listeners = this._listeners || {})[type] = fn; }
  dispatch(type, ev) { const fn = this._listeners && this._listeners[type]; if (fn) fn(ev || {}); }
  appendChild(c) { if (c.parentNode) c.parentNode.removeChild(c); c.parentNode = this; this.children.push(c); return c; }
  removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); c.parentNode = null; return c; }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  focus() { this.doc._active = this; }
  _all() { const out = []; const walk = (n) => { for (const c of n.children) { out.push(c); walk(c); } }; walk(this); return out; }
  matches(sel) {
    return String(sel).split(",").some((raw) => {
      const s = raw.trim();
      if (!s) return false;
      if (s.startsWith(".")) return String(this.className).split(/\s+/).includes(s.slice(1));
      if (s.startsWith("#")) return this.id === s.slice(1);
      if (s === "[data-no]") return this.attributes["data-no"] !== undefined;
      if (s === "[data-yes]") return this.attributes["data-yes"] !== undefined;
      if (s === "[tabindex]:not([tabindex='-1'])") return this.attributes.tabindex !== undefined && this.attributes.tabindex !== "-1";
      if (s === "a[href]") return this.tagName === "A" && this.attributes.href !== undefined;
      return this.tagName === s.toUpperCase();
    });
  }
  querySelectorAll(sel) { return this._all().filter((c) => c.matches(sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

function makeDoc() {
  const doc = {
    _active: null, _key: [], _byId: {},
    createElement(tag) { return new FakeEl(tag, doc); },
    getElementById(id) { return doc._byId[id] || null; },
    querySelectorAll(sel) { return doc.body.querySelectorAll(sel); },
    addEventListener(type, fn) { if (type === "keydown") doc._key.push(fn); },
    removeEventListener(type, fn) { if (type === "keydown") doc._key = doc._key.filter((x) => x !== fn); },
    contains(el) { let n = el; while (n) { if (n === doc) return true; n = n.parentNode; } return false; },
    fireKey(key, shiftKey) {
      const ev = { key, shiftKey: !!shiftKey, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
      doc._key.slice().forEach((fn) => fn(ev));
      return ev;
    },
  };
  doc.body = new FakeEl("body", doc);
  doc.body.parentNode = doc;
  Object.defineProperty(doc, "activeElement", { get: () => doc._active });
  return doc;
}

// ============================================================ FE-16 dialog 焦点
function dialogEnv() {
  const doc = makeDoc();
  const env = { console, document: doc, setTimeout, clearTimeout, I18N: { t: (s) => s }, esc: (s) => String(s) };
  env.window = env;
  vm.createContext(env);
  vm.runInContext(readChat("dialogs.js"), env, { filename: "dialogs.js" });
  const opener = new FakeEl("button", doc);
  doc.body.appendChild(opener);
  doc._active = opener;
  return { env, doc, opener };
}
function topMask(doc) { return doc.body.children.find((c) => String(c.className).includes("dlg-mask")); }

async function fe16Tests() {
  await check("FE-16 无输入框确认框：焦点入内（取消按钮）、Tab 陷阱、Esc 关闭并还原焦点、aria-labelledby/tabindex", async () => {
    const { env, doc, opener } = dialogEnv();
    let result;
    const p = env.dialog({ title: "删除会话", body: '<div class="dlg-tip">确定？</div>', ok: "删除", cancel: "取消", danger: true });
    p.then((v) => { result = v; });
    const mask = topMask(doc);
    assert.ok(mask, "应挂出遮罩");
    const box = mask.querySelector(".dlg");
    assert.strictEqual(box.getAttribute("role"), "dialog");
    assert.strictEqual(box.getAttribute("aria-modal"), "true");
    assert.strictEqual(box.getAttribute("tabindex"), "-1");
    const titleId = box.getAttribute("aria-labelledby");
    assert.ok(titleId, "应有 aria-labelledby");
    assert.strictEqual(box.querySelector(".dlg-h").id, titleId, "aria-labelledby 指向标题");
    const items = mask.querySelectorAll("button");
    assert.strictEqual(items.length, 2);
    assert.strictEqual(doc.activeElement, items[0], "无输入框时初始焦点给取消按钮（不能留在背景）");
    items[1].focus();
    let ev = doc.fireKey("Tab", false);
    assert.ok(ev.defaultPrevented, "Tab 到末尾要 preventDefault");
    assert.strictEqual(doc.activeElement, items[0], "Tab 从最后回到第一个");
    ev = doc.fireKey("Tab", true);
    assert.ok(ev.defaultPrevented);
    assert.strictEqual(doc.activeElement, items[1], "Shift+Tab 从第一个回到最后一个");
    opener.focus();
    doc.fireKey("Tab", false);
    assert.strictEqual(doc.activeElement, items[0], "焦点在弹窗外时 Tab 要拉回弹窗");
    doc.fireKey("Escape", false);
    await tick();
    assert.strictEqual(result, null, "Esc 关闭 resolve(null)");
    assert.ok(!doc.body.children.includes(mask), "关闭后遮罩移除");
    assert.strictEqual(doc.activeElement, opener, "Esc 关闭后焦点还原到触发元素");
  });

  await check("FE-16 带输入框 dialog：仍聚焦输入框；点允许关闭后还原焦点", async () => {
    const { env, doc, opener } = dialogEnv();
    const p = env.dialog({ title: "新建工作区", body: '<div class="fld"><input id="nwName" value="新工作区"></div>', ok: "创建" });
    const mask = topMask(doc);
    await sleep(45);
    const input = mask.querySelector("input");
    assert.strictEqual(doc.activeElement, input, "有输入框时保持原行为：聚焦输入框");
    mask.querySelector("[data-yes]").onclick();
    const v = await p;
    assert.ok(v, "点允许 resolve(box)");
    assert.ok(!doc.body.children.includes(mask));
    assert.strictEqual(doc.activeElement, opener, "点按钮关闭后焦点还原");
  });

  await check("FE-16 点遮罩关闭 + 叠层 Esc 只关最上层（现有行为保留）并还原焦点", async () => {
    const { env, doc, opener } = dialogEnv();
    const p1 = env.dialog({ title: "外层", body: "<div>x</div>" });
    const p2 = env.dialog({ title: "内层", body: "<div>y</div>" });
    const [m1, m2] = doc.body.children.filter((c) => String(c.className).includes("dlg-mask"));
    assert.ok(m1 && m2, "两层弹窗都在");
    doc.fireKey("Escape", false);
    await tick();
    assert.ok(!doc.body.children.includes(m2), "Esc 先关最上层");
    assert.ok(doc.body.children.includes(m1), "下层保留");
    m1.dispatch("mousedown", { target: m1 });
    await tick();
    assert.strictEqual(await p1, null);
    assert.strictEqual(await p2, null);
    assert.ok(!doc.body.children.includes(m1), "点遮罩关闭");
    assert.strictEqual(doc.activeElement, opener, "点遮罩关闭也还原焦点");
  });
}

// ============================================================ FE-14 拖柄 / 轮次条 / 设置动态提示
async function fe14Tests() {
  await check("FE-14 宽度拖柄的 aria-label/title 随 llama-langchange 更新", async () => {
    const listeners = {};
    const handles = [0, 1].map(() => ({
      attrs: {}, style: {},
      setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return this.attrs[k]; },
      addEventListener() {},
    }));
    const klass = { toggle() {}, add() {}, remove() {} };
    const main = { style: { setProperty() {} }, classList: klass, clientWidth: 1280 };
    const chat = { clientWidth: 1280 };
    const env = {
      console,
      I18N: { lang: "zh", t(s) { return env.I18N.lang === "en" && s === "拖动调整回答宽度" ? "Drag to resize the answer" : s; } },
      document: {
        readyState: "complete",
        addEventListener(n, fn) { listeners[n] = fn; },
        querySelector: (s) => (s === "main" ? main : s === ".chat" ? chat : null),
        querySelectorAll: (s) => (s === ".width-handle" ? handles : []),
      },
      localStorage: { getItem: () => null, setItem() {} },
    };
    env.window = env;
    env.addEventListener = () => {};
    vm.createContext(env);
    vm.runInContext(readChat("width-controls.js"), env, { filename: "width-controls.js" });
    assert.strictEqual(handles[0].attrs["aria-label"], "拖动调整回答宽度");
    assert.strictEqual(handles[0].attrs.title, "拖动调整回答宽度");
    assert.strictEqual(typeof listeners["llama-langchange"], "function", "width-controls 必须监听 llama-langchange");
    env.I18N.lang = "en";
    listeners["llama-langchange"]();
    assert.strictEqual(handles[0].attrs["aria-label"], "Drag to resize the answer");
    assert.strictEqual(handles[0].attrs.title, "Drag to resize the answer");
    assert.strictEqual(handles[1].attrs["aria-label"], "Drag to resize the answer");
  });

  await check("FE-14 轮次条 nav 与刻度 aria-label 随 llama-langchange 更新", async () => {
    const listeners = {};
    const mk = (tag) => {
      const e = {
        tagName: String(tag || "div").toUpperCase(), attrs: {}, dataset: {}, children: [],
        style: { setProperty() {}, getPropertyValue: () => "" }, hidden: false,
        clientWidth: 0, clientHeight: 0, scrollHeight: 0, scrollTop: 0, offsetTop: 0, offsetHeight: 10,
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
        setAttribute(k, v) { e.attrs[k] = String(v); }, getAttribute(k) { return e.attrs[k]; },
        removeAttribute(k) { delete e.attrs[k]; }, addEventListener() {},
        appendChild(c) { e.children.push(c); c.parentNode = e; return c; },
        querySelectorAll() { return []; }, querySelector() { return null; },
        getBoundingClientRect() { return { top: 0, bottom: 0 }; },
      };
      return e;
    };
    const rows = [0, 1].map((i) => ({ dataset: { msgIndex: String(i * 2) }, getBoundingClientRect: () => ({ top: i * 40 }),
      querySelector: () => ({ textContent: "问" + i }) }));
    const thread = mk("div");
    thread.querySelectorAll = (s) => (s === ".row.user" ? rows : []);
    const scrollBox = mk("div"); scrollBox.scrollHeight = 500; scrollBox.scrollTop = 500; scrollBox.clientHeight = 300;
    const main = mk("main"); main.clientWidth = 1280;
    const chat = mk("div"); chat.clientWidth = 1280;
    const rail = mk("div"); const frame = mk("nav"); const scroller = mk("div");
    scroller.clientHeight = 200;
    const marks = mk("div"); const preview = mk("div"); preview.hidden = true;
    const ids = { thread, chatScroll: scrollBox, turnRail: rail, turnRailFrame: frame,
      turnRailScroller: scroller, turnRailMarks: marks, turnRailPreview: preview,
      turnRailPreviewPrompt: mk("div"), turnRailPreviewResponse: mk("div") };
    const env = {
      console,
      I18N: { lang: "zh", t(s, p) {
        if (env.I18N.lang === "en") {
          if (s === "轮次选择") return "Turn navigator";
          if (s === "跳到第 {turn} 轮") return "Jump to turn " + (p && p.turn);
        }
        return p ? String(s).replace(/\{(\w+)\}/g, (m, k) => (k in p ? String(p[k]) : m)) : s;
      } },
      document: {
        readyState: "complete", addEventListener(n, fn) { listeners[n] = fn; },
        querySelector: (s) => (s === "main" ? main : s === ".chat" ? chat : null),
        getElementById: (id) => ids[id] || null, createElement: (tag) => mk(tag),
      },
      getComputedStyle: () => ({ getPropertyValue: () => "860px" }),
    };
    env.window = env;
    env.addEventListener = () => {};
    vm.createContext(env);
    vm.runInContext(readChat("turn-rail.js"), env, { filename: "turn-rail.js" });
    assert.strictEqual(frame.attrs["aria-label"], "轮次选择");
    assert.strictEqual(marks.children.length, 2, "两轮应生成两个刻度");
    assert.strictEqual(marks.children[0].attrs["aria-label"], "跳到第 1 轮");
    assert.strictEqual(typeof listeners["llama-langchange"], "function", "turn-rail 必须监听 llama-langchange");
    env.I18N.lang = "en";
    listeners["llama-langchange"]();
    assert.strictEqual(frame.attrs["aria-label"], "Turn navigator");
    assert.strictEqual(marks.children[0].attrs["aria-label"], "Jump to turn 1");
    assert.strictEqual(marks.children[1].attrs["aria-label"], "Jump to turn 2");
  });

  await check("FE-14 设置打开时外部切语言：动态提示重译，不写任何输入值", async () => {
    const els = {};
    const get = (id) => (els[id] || (els[id] = { id, textContent: "", style: {}, dataset: {}, attrs: {}, src: "", hidden: false,
      setAttribute(k, v) { this.attrs[k] = String(v); }, removeAttribute(k) { delete this.attrs[k]; } }));
    const EN = {
      "自定义颜色": "Custom color",
      "默认蓝色": "Default blue",
      "已设置自定义背景": "Custom background set",
      "历史摘要：占用超过 {pct}% 时压缩旧对话，保留最近 {n} 轮（在控制台调整）": "History summary above {pct}%, keep {n} turns",
      "迁入旧路径": "Migrate old paths",
      "迁入旧路径（{n}）": "Migrate old paths ({n})",
      "当前没有旧路径工作区（正常流程不用管这个）": "No old-path workspaces",
      "当前模型没有专属提示词（可在控制台「模型提示词」里添加）": "No model prompt",
    };
    const env = {
      console,
      I18N: { lang: "zh", t(s, p) {
        const base = env.I18N.lang === "en" ? (EN[s] || s) : s;
        return p ? String(base).replace(/\{(\w+)\}/g, (m, k) => (k in p ? String(p[k]) : m)) : base;
      } },
      $: get, state: { settings: { accent: "#123456", accentColor: "", background: "rev1" } },
      chatCfg: { summarize: true, sum_threshold: 0.75, sum_keep: 4 }, cfgPrompt: { m1: "" }, modelId: "m1",
      ws: () => ({ folder: "" }), rootWorkspace: () => "", legacyWorkspaces: () => [],
      updateToolHint() { env.calls.toolHint += 1; },
      calls: { toolHint: 0, llama: 0 },
    };
    env.window = env;
    env.refreshLlamaHint = () => { env.calls.llama += 1; };
    env.cfgPrompt = { m1: "" };
    vm.createContext(env);
    vm.runInContext(readChat("settings.js"), env, { filename: "settings.js" });
    // 输入值（未保存草稿）不能被重译函数碰
    get("sSystem").value = "unsaved system prompt";
    get("sUserName").value = "draft name";
    get("sLang").value = "zh";
    env.refreshSettingsTexts();
    assert.strictEqual(get("accentHint").textContent, "自定义颜色");
    assert.strictEqual(get("accentColorHint").textContent, "默认蓝色");
    assert.strictEqual(get("sBgHint").textContent, "已设置自定义背景");
    assert.strictEqual(get("modelPromptHint").textContent, "当前模型没有专属提示词（可在控制台「模型提示词」里添加）");
    assert.ok(get("sumHint").textContent.includes("历史摘要："));
    assert.strictEqual(env.calls.toolHint, 1, "应调用 updateToolHint 重译工具提示");
    assert.strictEqual(env.calls.llama, 1, "应调用 refreshLlamaHint 重译 llama 提示");
    env.I18N.lang = "en";
    env.refreshSettingsTexts();
    assert.strictEqual(get("accentHint").textContent, "Custom color");
    assert.strictEqual(get("accentColorHint").textContent, "Default blue");
    assert.strictEqual(get("sBgHint").textContent, "Custom background set");
    assert.strictEqual(get("modelPromptHint").textContent, "No model prompt");
    assert.ok(get("sumHint").textContent.includes("History summary"));
    assert.strictEqual(get("sMigrateLegacy").textContent, "Migrate old paths");
    assert.strictEqual(get("sSystem").value, "unsaved system prompt", "重译不能写输入值");
    assert.strictEqual(get("sUserName").value, "draft name");
    assert.strictEqual(get("sLang").value, "zh");
  });
}

// ============================================================ FE-17 ask_user 实时卡片
async function fe17Tests() {
  await check("FE-17 实时 ask 卡片挂 #thread：下一轮清气泡不清卡片，settle 后仍一张，历史重载不重复", async () => {
    const doc = makeDoc();
    const thread = new FakeEl("div", doc);
    thread.id = "thread";
    thread.className = "thread";
    doc.body.appendChild(thread);
    doc._byId.thread = thread;
    const row = new FakeEl("div", doc); row.className = "row assistant";
    const body = new FakeEl("div", doc); body.className = "body";
    const bubble = new FakeEl("div", doc); bubble.className = "bub";
    body.appendChild(bubble); row.appendChild(body); thread.appendChild(row);
    const env = { console, document: doc, I18N: { t: (s) => s }, esc: (s) => String(s),
      $: (id) => doc.getElementById(id), apiPost: async () => ({ ok: true }) };
    env.window = env;
    vm.createContext(env);
    vm.runInContext(readChat("tools-ui.js"), env, { filename: "tools-ui.js" });
    const action = { callId: "call-1", question: "继续吗？", options: ["继续", "停止"], ticket: "tk-1" };
    env.showAskQuestion(bubble, action);
    assert.strictEqual(thread.querySelectorAll(".ask-card").length, 1, "卡片应挂在 #thread 顶层");
    assert.strictEqual(bubble.querySelectorAll(".ask-card").length, 0, "不能挂进会被覆写的气泡");
    // 下一轮：气泡 innerHTML 被覆写 + 无正文的空气泡所在行被移除
    bubble.innerHTML = "<p>下一轮正文</p>";
    thread.removeChild(row);
    const row2 = new FakeEl("div", doc); row2.className = "row assistant";
    const bubble2 = new FakeEl("div", doc); bubble2.className = "bub";
    row2.appendChild(bubble2); thread.appendChild(row2);
    assert.strictEqual(thread.querySelectorAll(".ask-card").length, 1, "清掉下一轮气泡后已答问题卡片仍在");
    // 重连重放同一 call_id：不重复挂卡
    env.showAskQuestion(bubble2, action);
    assert.strictEqual(thread.querySelectorAll(".ask-card").length, 1, "同一 call_id 重放不重复");
    // tool.result → settle 用 thread 找到卡片，就地禁用并显示回答
    const settled = env.settleAskUser(bubble2, { callId: "call-1", ok: true, output: "用户回答：继续" });
    assert.strictEqual(settled, true);
    const card = thread.querySelector(".ask-card");
    assert.ok(card.querySelector(".ask-status").textContent.includes("你的回答：继续"));
    assert.ok(card.querySelectorAll("button,textarea").every((el) => el.disabled === true), "settle 后控件禁用");
    // 结束重载：线程重建 + 历史 renderTrace 只渲染一张卡片（不重复）
    thread.innerHTML = "";
    const tc = { id: "call-1", function: { name: "ask_user", arguments: JSON.stringify({ question: "继续吗？", options: ["继续", "停止"] }) } };
    env.renderTrace(null, tc, "用户回答：继续", thread);
    assert.strictEqual(thread.querySelectorAll(".ask-card").length, 1, "历史重载只出现一张卡片");
    assert.strictEqual(thread.querySelectorAll(".ask-option").length, 2);
  });
}

(async () => {
  await fe16Tests();
  await fe14Tests();
  await fe17Tests();
  if (failures.length) {
    failures.forEach((f) => console.error("FAIL " + f));
    console.error("\n有断言失败（通过 " + passed + " 项）");
    process.exitCode = 1;
  } else {
    console.log("audit_chat_ui_2026_12_23: " + passed + " 项行为测试全部通过");
  }
})();
