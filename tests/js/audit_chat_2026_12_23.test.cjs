// audit_chat_2026_12_23.test.cjs —— 聊天前端审计修复的行为测试（node + vm，不碰浏览器）
//
// FE-02 首个事件前失败：输入/草稿/附件恢复、返回 false（队列条目回队首）、已 started 后不恢复；
// FE-03 agent-runs：页面可见时低频无条件发现/attach、隐藏不轮询、列表未变不重建侧栏；失败收尾主动对账；
// FE-06 mdCached 缓存键含 showSpaces；FE-11 approval 跟随当前会话 + 旧回包不覆盖 + renderAll 接线；
// FE-21 发送启动锁（带图双击只上传/发一轮）+ registerStream 不覆盖同 key。
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const CHAT = path.join(ROOT, "web", "assets", "chat");
const ROOT_CHAT = (name) => fs.readFileSync(path.join(CHAT, name), "utf8");
const tick = () => new Promise((r) => setTimeout(r, 0));
async function flush() { for (let i = 0; i < 10; i += 1) await tick(); }
function eqJson(actual, expected, message) {
  assert.strictEqual(JSON.stringify(actual), JSON.stringify(expected), message);
}

let passed = 0;
const failures = [];
async function check(name, fn) {
  try { await fn(); passed += 1; }
  catch (e) { failures.push(name + ": " + (e.stack || e.message)); }
}

// ============================================================ FE-20 后台会话队列暂停
function queuePausedEnv() {
  const convA = { id: "A", queue: [{ id: "q1", text: "A1", at: 1 }, { id: "q2", text: "A2", at: 2 }], queuePaused: false, draft: "" };
  const convB = { id: "B", queue: [], queuePaused: false, draft: "" };
  const state = { workspaces: [{ id: "w1", folder: "", convs: [convA, convB] }], activeWs: "w1", activeConv: "B" };
  const timers = [], saved = [], sent = [], toasts = [];
  const dock = { hidden: true, innerHTML: "", querySelector: () => null, querySelectorAll: () => [] };
  const env = {
    console, state, timers, saved, sent, toasts, dock,
    conv: () => state.workspaces[0].convs.find((c) => c.id === state.activeConv),
    modelId: "m1", convBusy: () => false,
    I18N: { t: (s, p) => (p ? String(s).replace(/\{(\w+)\}/g, (m, k) => (k in p ? String(p[k]) : m)) : String(s)) },
    esc: (s) => String(s),
    $: (id) => (id === "queueDock" ? dock : null),
    save: () => { saved.push(JSON.parse(JSON.stringify(state))); },
    toast: (m) => { toasts.push(m); },
    send: async (opts) => { sent.push(opts); return true; },
    setTimeout: (fn) => { timers.push(fn); return timers.length; },
  };
  env.window = env;
  vm.createContext(env);
  vm.runInContext(ROOT_CHAT("queue.js"), env, { filename: "queue.js" });
  return { env, state, convA, convB, timers, saved, sent, toasts, dock };
}

async function fe20Tests() {
  await check("FE-20 后台会话回合结束：目标会话队列置 paused 并持久化，切回显示已暂停且不自动发", async () => {
    const q = queuePausedEnv();
    assert.strictEqual(q.state.activeConv, "B");
    q.env.queueAfterTurn(false, "A", false);
    assert.strictEqual(q.convA.queuePaused, true, "A 在后台结束时必须标 paused（不再静默等待）");
    assert.deepStrictEqual(q.convA.queue.map((x) => x.id), ["q1", "q2"], "消息不能丢、顺序不变");
    assert.strictEqual(q.convB.queuePaused, false, "不能误改当前会话 B");
    assert.strictEqual(q.timers.length, 0, "后台会话不能排自动发送定时器");
    assert.strictEqual(q.sent.length, 0, "后台结束不能自动发送 A 的队列");
    assert.ok(q.saved.length >= 1, "要通过 save() 持久化会话元数据");
    const snap = q.saved[q.saved.length - 1];
    const savedA = snap.workspaces[0].convs.find((c) => c.id === "A");
    const savedB = snap.workspaces[0].convs.find((c) => c.id === "B");
    assert.strictEqual(savedA.queuePaused, true, "save() 快照里 A 的 queuePaused 应为 true（随整份 state 落盘）");
    assert.deepStrictEqual(savedA.queue.map((x) => x.id), ["q1", "q2"]);
    assert.strictEqual(savedB.queuePaused, false);

    // 切回 A：renderQueue 显示「已暂停」而不是静默等待；仍不自动发
    q.state.activeConv = "A";
    q.env.renderQueue();
    assert.strictEqual(q.dock.hidden, false, "A 有队列时队列坞应显示");
    assert.ok(q.dock.innerHTML.includes("已暂停"), "切回 A 应显示「已暂停」: " + q.dock.innerHTML);
    assert.ok(q.dock.innerHTML.includes("队列 2 条"), "应保留两条消息:" + q.dock.innerHTML);
    assert.strictEqual(q.timers.length, 0, "切回后不自动排发送");
    assert.strictEqual(q.sent.length, 0, "切回后仍不自动发（操作者点 ▶ 才续发）");

    // 操作者手动点 ▶：恢复发送且条目按顺序消费
    q.env.queueStartNext({ convId: "A" });
    // queueStartNext 是 async，但 send 同步 resolve：等一拍
    await flush();
    assert.strictEqual(q.sent.length, 1, "点 ▶ 后才发送");
    eqJson(q.sent[0], { text: "A1", fromQueue: true, convId: "A" });
    assert.strictEqual(q.convA.queuePaused, false, "续发后清除暂停标记");
    assert.deepStrictEqual(q.convA.queue.map((x) => x.id), ["q2"], "剩余条目顺序不变");
  });

  await check("FE-20 当前会话正常结束仍按原语义自动续发（不误标 paused）", async () => {
    const q = queuePausedEnv();
    q.state.activeConv = "A";
    q.env.queueAfterTurn(false, "A", false);
    assert.strictEqual(q.convA.queuePaused, false, "正常结束且当前就在 A 时不应标暂停");
    assert.strictEqual(q.timers.length, 1, "仍应排 200ms 自动发送定时器");
    q.timers[0]();
    await flush();
    assert.strictEqual(q.sent.length, 1, "自动发送下一条");
    eqJson(q.sent[0], { text: "A1", fromQueue: true, convId: "A" });
    assert.deepStrictEqual(q.convA.queue.map((x) => x.id), ["q2"]);
  });
}

// ============================================================ FE-02 / FE-21 的 agentSend 沙箱
function agentEnv(overrides) {
  const o = overrides || {};
  const calls = { addRow: [], toast: [], queueAfterTurn: [], sync: [], reload: 0, stream: [], uploads: 0 };
  const inputValue = o.input !== undefined ? o.input : "hello world";
  const conv = { id: "c1", model: "m1", title: "t", messages: [], queue: [], queuePaused: false,
    draft: o.draft !== undefined ? o.draft : inputValue };
  const input = { value: inputValue, disabled: false, style: {},
    focus() {}, setSelectionRange() {} };
  const mkBubble = () => {
    const b = { innerHTML: "", style: {}, dataset: {}, children: [],
      classList: { add() {}, remove() {}, toggle() {} },
      appendChild(c) { this.children.push(c); return c; },
      insertBefore(c) { this.children.push(c); return c; },
      querySelector() { return null; }, querySelectorAll() { return []; } };
    const row = { parentNode: null, remove() { row.removed = true; } };
    b.closest = (sel) => (sel === ".row" ? row : null);
    return b;
  };
  const env = {
    console, AbortController, setTimeout, clearTimeout,
    requestAnimationFrame: (fn) => setTimeout(fn, 0),
    I18N: { t: (s) => s },
    document: {
      createElement(tag) {
        return { tagName: String(tag).toUpperCase(), style: {}, dataset: {}, children: [],
          classList: { add() {}, remove() {} }, appendChild(c) { this.children.push(c); return c; },
          insertBefore(c) { this.children.push(c); return c; }, setAttribute() {},
          querySelector() { return tag === "details" ? { appendChild() {} } : null; } };
      },
      createTextNode() { return { appendData() {} }; },
      getElementById() { return null; }, querySelectorAll() { return []; }, body: {},
    },
    $: (id) => (id === "input" ? input : id === "chatScroll" ? { scrollTop: 0, scrollHeight: 0 } : null),
  };
  env.window = env;
  env.state = { settings: { stream: true, showSpaces: true }, activeConv: "c1" };
  env.modelId = "m1";
  env.conv = () => conv;
  env.canStartTurn = () => ({ ok: true, model: "m1" });
  env._stream = null;
  env.registerStream = (id, entry) => { env._stream = entry; return entry; };
  env.streamForConv = () => env._stream;
  env.unregisterStream = () => { env._stream = null; };
  env.addRow = (role, text) => { calls.addRow.push([role, text]); return mkBubble(); };
  env.setTurnPending = () => {};
  env.clearTurnPending = () => {};
  env.esc = (s) => String(s);
  env.md = (s) => String(s);
  env.sanitizeAnswer = (s) => s;
  env.enhanceCode = () => {};
  env.scrollBottom = () => {};
  env.scrollStream = () => {};
  env.scrollAfterReply = () => {};
  env.appendMsgMeta = () => {};
  env.renderAttach = () => {};
  env.toast = (m) => calls.toast.push(m);
  env.autoGrow = () => {};
  env.autoTitle = () => {};
  env.renderChat = () => {};
  env.renderConvs = () => {};
  env.refreshCtx = () => {};
  env.reloadAfterTurn = async () => { calls.reload += 1; };
  env.loadState = async () => ({});
  env.queueAfterTurn = (...a) => calls.queueAfterTurn.push(a);
  env.syncAgentRuns = (opts) => calls.sync.push(opts);
  env.apiPost = async (url) => {
    if (url === "/api/agent/upload") { calls.uploads += 1; return { id: "att-1" }; }
    return {};
  };
  env.pendingAtts = (o.atts || []).slice();
  env.streamAgentTurn = async (opts) => {
    calls.stream.push(opts);
    const e = new Error("这个会话正在回答");
    if (o.status) e.status = o.status;
    throw e;
  };
  if (o.apiPost) env.apiPost = o.apiPost;
  if (o.stream) env.streamAgentTurn = o.stream;
  vm.createContext(env);
  vm.runInContext(ROOT_CHAT("agent-render.js"), env, { filename: "agent-render.js" });
  return { env, conv, input, calls, mkBubble };
}

function queueEnv() {
  const conv = { id: "c1", queue: [{ id: "q1", text: "queued text", at: 1 }], queuePaused: false, draft: "" };
  const env = {
    console, toasts: [],
    I18N: { t: (s, p) => (p ? String(s).replace(/\{(\w+)\}/g, (m, k) => (k in p ? String(p[k]) : m)) : String(s)) },
    $: () => null, save: () => {}, renderQueue() {},
    state: { workspaces: [{ id: "w1", folder: "", convs: [conv] }], activeWs: "w1", activeConv: "c1" },
    conv: () => conv, modelId: "m1", convBusy: () => false,
    toast: (m) => env.toasts.push(m),
    send: async () => false,
  };
  env.window = env;
  vm.createContext(env);
  vm.runInContext(ROOT_CHAT("queue.js"), env, { filename: "queue.js" });
  return { env, conv };
}

async function fe02Tests() {
  await check("FE-02 首个事件前 409：恢复输入/草稿/文本附件并返回 false，主动对账", async () => {
    const att = { kind: "text", name: "a.txt", text: "hi" };
    const { env, conv, input, calls } = agentEnv({ atts: [att] });
    const r = await env.agentSend({});
    assert.strictEqual(r, false, "启动失败必须返回 false，queueStartNext 才会回队首");
    assert.strictEqual(input.value, "hello world");
    assert.strictEqual(conv.draft, "hello world", "草稿也要还回去（切走/刷新不丢）");
    eqJson(env.pendingAtts, [att], "待发文本附件要还回去");
    assert.strictEqual(calls.reload, 1);
    eqJson(calls.queueAfterTurn, [[false, "c1", true]], "失败要暂停该会话队列");
    eqJson(calls.sync, [{ force: true }], "失败收尾要主动对账 /api/agent/runs");
    assert.strictEqual(env.streamForConv("c1"), null, "流登记要释放");
    assert.ok(calls.toast.some((m) => m.includes("请求失败")), "错误要提示");
  });

  await check("FE-02 首事件前 400/503/网络错误 + 图片附件：同样恢复并返回 false", async () => {
    for (const status of [400, 503, 0]) {
      const img = { kind: "image", name: "p.png", url: "data:image/png;base64,xx" };
      const { env, input, calls } = agentEnv({ atts: [img], status });
      const r = await env.agentSend({});
      assert.strictEqual(r, false, "status=" + status);
      assert.strictEqual(input.value, "hello world", "status=" + status);
      assert.strictEqual(env.pendingAtts.length, 1, "status=" + status + " 图片附件要恢复");
      assert.strictEqual(env.pendingAtts[0].name, "p.png");
      eqJson(calls.stream[0].attachments, ["att-1"], "上传仍只发生一次");
      assert.strictEqual(calls.uploads, 1);
    }
  });

  await check("FE-02 不覆盖操作者已重新输入的内容（文本/草稿/新附件）", async () => {
    const att = { kind: "text", name: "old.txt", text: "old" };
    const fresh = { kind: "text", name: "new.txt", text: "new" };
    const { env, conv, input } = agentEnv({ atts: [att] });
    env.streamAgentTurn = async () => {
      input.value = "new typed question";
      conv.draft = "new typed question";
      env.pendingAtts = [fresh];
      const e = new Error("conflict");
      e.status = 409;
      throw e;
    };
    const r = await env.agentSend({});
    assert.strictEqual(r, false);
    assert.strictEqual(input.value, "new typed question", "不许用旧问题覆盖新输入");
    assert.strictEqual(conv.draft, "new typed question");
    eqJson(env.pendingAtts, [fresh], "不许用旧附件覆盖新附件");
  });

  await check("FE-02 已收到 turn.started 后再出错：保持原语义（不恢复输入、返回 true）", async () => {
    const att = { kind: "text", name: "a.txt", text: "hi" };
    const { env, conv, input, calls } = agentEnv({ atts: [att] });
    env.streamAgentTurn = async (opts) => {
      calls.stream.push(opts);
      opts.onEvent({ type: "turn.started", data: { turn_id: "t1" } });
      const e = new Error("boom");
      e.status = 400;
      throw e;
    };
    const r = await env.agentSend({});
    assert.strictEqual(r, true, "回合已开始：不算启动失败");
    assert.strictEqual(input.value, "", "已开始后不把输入还回去（提问已落库）");
    assert.strictEqual(conv.draft, "");
    assert.strictEqual(env.pendingAtts.length, 0);
    eqJson(calls.sync, [{ force: true }], "流失败收尾仍要主动对账（续传失败后重新发现）");
  });

  await check("FE-02 rolled_back 语义保留：输入/草稿/附件还回、返回 true", async () => {
    const att = { kind: "text", name: "a.txt", text: "hi" };
    const { env, conv, input, calls } = agentEnv({ atts: [att] });
    env.streamAgentTurn = async (opts) => {
      // 服务端在首个事件前被停：发 turn.finished{rolled_back:true}
      opts.onEvent({ type: "turn.finished", data: { finish_reason: "abort", message: { rolled_back: true } } });
    };
    const r = await env.agentSend({});
    assert.strictEqual(r, true);
    assert.strictEqual(input.value, "hello world");
    assert.strictEqual(conv.draft, "hello world");
    eqJson(env.pendingAtts, [att]);
    eqJson(calls.queueAfterTurn, [[true, "c1", false]]);
  });

  await check("FE-02 fromQueue 启动失败返回 false → queueStartNext 把条目放回队首并暂停", async () => {
    const { env, input, calls } = agentEnv({ input: "", draft: "" });
    const r = await env.agentSend({ text: "queued text", fromQueue: true, convId: "c1" });
    assert.strictEqual(r, false, "排队消息发送失败必须返回 false");
    assert.strictEqual(input.value, "", "fromQueue 不往输入框塞东西");
    eqJson(calls.queueAfterTurn, [[false, "c1", true]]);

    const q = queueEnv();
    const started = await q.env.queueStartNext({ convId: "c1" });
    assert.strictEqual(started, false);
    assert.strictEqual(q.conv.queue.length, 1, "队列条目不能被吞");
    assert.strictEqual(q.conv.queue[0].id, "q1");
    assert.strictEqual(q.conv.queuePaused, true, "失败后要暂停");
    assert.ok(q.env.toasts.some((x) => x.includes("放回队列")), "要有放回队列提示");
  });
}

// ============================================================ FE-03 agent-runs 沙箱
function runsEnv(opts) {
  const o = opts || {};
  const intervals = [];
  const listeners = {};
  const calls = { apiPost: 0, renderConvs: 0, renderChat: 0, busy: 0, sync: 0, attach: [], loadState: 0 };
  const local = {};
  const env = {
    console, setTimeout, clearTimeout,
    document: { visibilityState: o.visibility || "visible", getElementById: () => null },
    setInterval: (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; },
    addEventListener: (name, fn) => { listeners[name] = fn; },
    runs: [],
    state: { activeConv: "A", workspaces: [{ id: "w1", folder: "",
      convs: [{ id: "A", model: "m" }, { id: "B", model: "m" }] }] },
    localStreamForConv: (id) => local[id] || null,
  };
  env.window = env;
  env.apiPost = async () => { calls.apiPost += 1; return { runs: env.runs.slice() }; };
  env.agentSend = async (opts2) => {
    calls.attach.push(opts2.attach);
    if (opts2.attach) local[opts2.attach.convId] = { convId: opts2.attach.convId, follow: true };
    return true;
  };
  env.renderConvs = () => { calls.renderConvs += 1; };
  env.renderChat = () => { calls.renderChat += 1; };
  env.refreshBusyUI = () => { calls.busy += 1; };
  env.refreshCtx = () => {};
  env.loadState = async () => { calls.loadState += 1; };
  vm.createContext(env);
  vm.runInContext(ROOT_CHAT("agent-runs.js"), env, { filename: "agent-runs.js" });
  return { env, calls, intervals, listeners, local };
}

async function fe03Tests() {
  await check("FE-03 空闲低频轮询发现别的窗口新回合，切入该会话时 attach", async () => {
    const { env, calls, intervals } = runsEnv();
    await env.initAgentRuns();
    const idle = intervals.find((x) => x.ms === 4000);
    assert.ok(idle, "应有页面可见时的 4s 空闲轮询（不依赖 runsRemote.size）");
    const before = calls.apiPost;
    env.runs = [{ conv: "B", turn_id: "t1", model: "m" }];
    idle.fn();
    await flush();
    assert.ok(calls.apiPost > before, "空闲也要打 /api/agent/runs");
    assert.ok(env.remoteRunForConv("B"), "B 应进入远程占位（convBusy 才能看出它忙）");
    eqJson(env.remoteRunList().map((r) => r.convId), ["B"]);
    assert.ok(calls.renderConvs > 0, "发现新回合要刷新侧栏运行标记");

    const rc = calls.renderConvs;
    idle.fn();
    await flush();
    assert.strictEqual(calls.renderConvs, rc, "列表未变不应重建侧栏（不抢焦点）");
    assert.strictEqual(calls.attach.length, 0, "非当前会话只占位、不 attach");

    env.state.activeConv = "B";
    env.agentAfterRender();
    await flush();
    assert.strictEqual(calls.attach.length, 1, "切到 B 后应 attach");
    assert.strictEqual(calls.attach[0].convId, "B");
    assert.strictEqual(calls.attach[0].turnId, "t1");
    assert.ok(env.localStreamForConv("B"));
    assert.strictEqual(env.remoteRunForConv("B"), null, "attach 后清远程占位");
  });

  await check("FE-03 当前会话正被别的窗口跑：空闲轮询直接 attach 接回", async () => {
    const { env, calls, intervals } = runsEnv();
    await env.initAgentRuns();
    env.runs = [{ conv: "A", turn_id: "tA", model: "m" }];
    intervals.find((x) => x.ms === 4000).fn();
    await flush();
    assert.strictEqual(calls.attach.length, 1);
    assert.strictEqual(calls.attach[0].turnId, "tA");
    assert.ok(env.localStreamForConv("A"));
  });

  await check("FE-03 页面隐藏时两个轮询都不发请求；可见后恢复发现", async () => {
    const { env, calls, intervals } = runsEnv({ visibility: "hidden" });
    await env.initAgentRuns();
    env.runs = [{ conv: "B", turn_id: "t2", model: "m" }];
    const before = calls.apiPost;
    intervals.forEach((x) => x.fn());
    await flush();
    assert.strictEqual(calls.apiPost, before, "hidden 时不许轮询");
    assert.strictEqual(env.remoteRunForConv("B"), null);
    env.document.visibilityState = "visible";
    intervals.find((x) => x.ms === 4000).fn();
    await flush();
    assert.ok(calls.apiPost > before, "可见后低频轮询恢复");
    assert.ok(env.remoteRunForConv("B"));
  });

  await check("FE-03 focus 时也主动对账（即使没有跟踪中的远程回合）", async () => {
    const { env, calls, listeners } = runsEnv();
    await env.initAgentRuns();
    env.runs = [{ conv: "B", turn_id: "t3", model: "m" }];
    const before = calls.apiPost;
    listeners.focus();
    await flush();
    assert.ok(calls.apiPost > before);
    assert.ok(env.remoteRunForConv("B"));
  });
}

// ============================================================ FE-06 mdCached
function markdownEnv() {
  const env = { navigator: { userAgent: "Mozilla/5.0" }, console };
  env.window = env;
  env.document = { getElementById: () => null, addEventListener() {}, querySelectorAll: () => [],
    documentElement: { style: {}, lang: "" } };
  vm.createContext(env);
  for (const name of ["pure.js", "core.js", "markdown.js", "render-msg.js"]) {
    vm.runInContext(ROOT_CHAT(name), env, { filename: name });
  }
  return env;
}

async function fe06Tests() {
  await check("FE-06 mdCached 缓存键含 showSpaces：同一段代码块切换后立即变化", async () => {
    const env = markdownEnv();
    const text = "```js\n  let a = 1;\n```";
    env.state = { settings: { showSpaces: true } };
    const on = env.mdCached(text);
    env.state = { settings: { showSpaces: false } };
    const off = env.mdCached(text);
    assert.ok(on.includes('class="ind"'), "开启缩进点时应有 ind 渲染");
    assert.ok(!off.includes('class="ind"'), "关闭后不能命中旧缓存");
    assert.notStrictEqual(on, off);
    env.state = { settings: { showSpaces: true } };
    assert.strictEqual(env.mdCached(text), on, "切回开启态应命中开启态缓存");
    env.state = { settings: {} };
    assert.strictEqual(env.mdCached(text), on, "缺省（undefined）按开启处理");
  });
}

// ============================================================ FE-11 approval 状态跟随会话
function policyEnv() {
  const btn = { attrs: {}, title: "", textContent: "", _classes: new Set() };
  btn.setAttribute = (k, v) => { btn.attrs[k] = String(v); };
  btn.classList = {
    toggle: (c, on) => { const next = on === undefined ? !btn._classes.has(c) : !!on;
      if (next) btn._classes.add(c); else btn._classes.delete(c); return next; },
    contains: (c) => btn._classes.has(c),
  };
  const convs = [
    { id: "A", perm: "write", autoApprove: [], model: "m1" },
    { id: "B", perm: "write", autoApprove: [], model: "m1" },
  ];
  const env = {
    console, navigator: { userAgent: "Mozilla/5.0 (Windows NT 10.0; Win64; x64)" },
    document: { addEventListener() {}, getElementById: () => null, querySelectorAll: () => [] },
    I18N: { t: (x, p) => String(x).replace(/\{(\w+)\}/g, (m, k) => (p && k in p ? String(p[k]) : m)) },
    $: (id) => (id === "btnPerm" ? btn : null),
    modelCatalog: [], modelId: "m1", save: () => {}, toast: () => {}, apiPost: async () => ({ ok: true }),
    active: "A", grants: { A: ["list_dir"], B: ["run_command"] }, pending: {},
  };
  env.window = env;
  env.ws = () => ({ folder: "" });
  env.state = { workspaces: [{ id: "w1", folder: "", convs }], activeWs: "w1", activeConv: "A" };
  env.conv = () => convs.find((c) => c.id === env.active);
  env.apiGet = (url) => {
    const cid = decodeURIComponent((/conv=([^&]+)/.exec(url) || [])[1] || "");
    if (env.pending[cid]) return env.pending[cid];
    return Promise.resolve({ conv: cid, grants: env.grants[cid] || [], asked: [] });
  };
  vm.createContext(env);
  vm.runInContext(ROOT_CHAT("tools-policy.js"), env, { filename: "tools-policy.js" });
  env.toolCfg = { level: "write", tools: [], workspace: "", max_rounds: 8 };
  return { env, btn };
}

async function fe11Tests() {
  await check("FE-11 切会话后 approval 跟随当前会话（气泡 title + 菜单 grants）", async () => {
    const { env, btn } = policyEnv();
    await env.loadApproval();
    eqJson(env.approvalGrants(), ["list_dir"]);
    env.updatePermChip();
    assert.ok(btn.title.includes("list_dir"), "A 会话气泡应显示自动批准");
    env.active = "B";
    eqJson(env.approvalGrants(), [], "切会话后回包前不显示上一会话的批准");
    env.updatePermChip();
    assert.ok(!btn.title.includes("list_dir"), "切会话后气泡仍显示上一会话批准（FE-11）");
    await env.refreshApproval();
    eqJson(env.approvalGrants(), ["run_command"]);
    assert.ok(btn.title.includes("run_command") && !btn.title.includes("list_dir"));
  });

  await check("FE-11 旧会话的慢回包不覆盖新会话的 approval", async () => {
    const { env, btn } = policyEnv();
    await env.loadApproval();                       // A
    env.active = "B";
    let releaseA;
    env.pending.A = new Promise((resolve) => { releaseA = resolve; });
    const slow = env.loadApproval("A");
    await env.refreshApproval();                    // B 先回
    eqJson(env.approvalGrants(), ["run_command"]);
    releaseA({ conv: "A", grants: ["list_dir"], asked: [] });
    await slow;
    eqJson(env.approvalGrants(), ["run_command"], "旧会话慢回包不能覆盖当前会话");
    assert.ok(!btn.title.includes("list_dir"));
  });

  await check("FE-11 renderAll 调 refreshApproval；设置打开时只重译动态提示不 fillSettings", async () => {
    const env = {
      console, I18N: { apply() {} },
      document: { addEventListener() {}, getElementById: () => null, querySelectorAll: () => [] },
      setMask: { style: { display: "none" } },
      c: { fill: 0, texts: 0, approval: 0 },
      renderWs() {}, renderConvs() {}, renderHeader() {}, renderChat() {},
      fillSettings() { env.c.fill += 1; }, updatePermChip() {}, refreshCtx() {},
      syncStreamMirror() {}, refreshBusyUI() {}, agentAfterRender() {},
      refreshApproval() { env.c.approval += 1; }, refreshSettingsTexts() { env.c.texts += 1; },
    };
    env.window = env;
    vm.createContext(env);
    vm.runInContext(ROOT_CHAT("render.js"), env, { filename: "render.js" });
    env.renderAll();
    assert.strictEqual(env.c.fill, 1);
    assert.strictEqual(env.c.texts, 0);
    assert.strictEqual(env.c.approval, 1, "renderAll 必须刷新当前会话 approval");
    env.setMask.style.display = "flex";
    env.renderAll();
    assert.strictEqual(env.c.fill, 1, "设置打开时不能 fillSettings（保草稿）");
    assert.strictEqual(env.c.texts, 1, "设置打开时重译动态提示");
    assert.strictEqual(env.c.approval, 2);
  });
}

// ============================================================ FE-21 启动锁 / 流登记
async function fe21Tests() {
  await check("FE-21 registerStream 不覆盖同 key 流；非 owner 的 unregister 不删前一个", async () => {
    const env = { console, navigator: { userAgent: "Mozilla/5.0" }, I18N: { t: (x) => x },
      document: { getElementById: () => null, addEventListener() {}, querySelectorAll: () => [] } };
    env.window = env;
    env.state = { workspaces: [{ id: "w1", folder: "", convs: [{ id: "A", model: "m" }] }], activeWs: "w1", activeConv: "A" };
    env.conv = () => env.state.workspaces[0].convs[0];
    vm.createContext(env);
    vm.runInContext(ROOT_CHAT("core.js"), env, { filename: "core.js" });
    const c1 = { name: "c1" }, c2 = { name: "c2" };
    const first = env.registerStream("A", { model: "m", ctrl: c1, follow: true });
    assert.ok(first);
    assert.strictEqual(env.registerStream("A", { model: "m", ctrl: c2, follow: true }), null,
      "同一会话第二次登记必须被拒绝（不能覆盖正在跑的流）");
    assert.strictEqual(env.localStreamForConv("A").ctrl, c1);
    env.unregisterStream("A", c2);
    assert.ok(env.convBusy("A"), "后一个的清理不能注销前一个的登记");
    env.unregisterStream("A", c1);
    assert.ok(!env.convBusy("A"));
  });

  await check("FE-21 带图快速双击：启动锁只放行一次上传/一轮请求，流登记不被清", async () => {
    let releaseUpload;
    const gate = new Promise((r) => { releaseUpload = r; });
    const img = { kind: "image", name: "p.png", url: "data:image/png;base64,xx" };
    const { env, calls } = agentEnv({
      input: "看图", atts: [img],
      apiPost: async (url) => {
        if (url === "/api/agent/upload") { calls.uploads += 1; await gate; return { id: "att-1" }; }
        return {};
      },
      stream: async (opts) => { calls.stream.push(opts); await new Promise((r) => setTimeout(r, 5)); },
    });
    const p1 = env.agentSend({});
    await tick();
    const r2 = await env.agentSend({});      // 第一次还在上传：双击的第二次
    assert.strictEqual(r2, false, "启动中的第二次发送必须让位");
    assert.strictEqual(calls.uploads, 1, "不能重复上传附件");
    releaseUpload();
    const r1 = await p1;
    assert.strictEqual(r1, true, "第一轮应正常走完");
    assert.strictEqual(calls.stream.length, 1, "只应发起一轮 /api/agent/stream");
    eqJson(calls.stream[0].attachments, ["att-1"]);
    assert.strictEqual(env.streamForConv("c1"), null, "结束后流登记已释放");
  });
}

(async () => {
  await fe02Tests();
  await fe03Tests();
  await fe06Tests();
  await fe11Tests();
  await fe20Tests();
  await fe21Tests();
  if (failures.length) {
    failures.forEach((f) => console.error("FAIL " + f));
    console.error("\n有断言失败（通过 " + passed + " 项）");
    process.exitCode = 1;
  } else {
    console.log("audit_chat_2026_12_23: " + passed + " 项行为测试全部通过");
  }
})();
