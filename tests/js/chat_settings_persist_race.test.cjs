// chat_settings_persist_race.test.cjs —— 设置保存不能被整包回载 / 409 回载吞掉
//
// 真 bug：设置弹窗点保存只先改内存并 save()（500ms 防抖）；期间回合结束的
// loadState、中断后的 reloadAfterAbort 轮询或 409 冲突回载会用服务端旧 settings
// 替换本地 state，随后防抖 flush 又把旧值写回。表现是轮廓开关第一次保存后回弹，
// 要再点一次才成功。这里用 vm 跑真实 state.js，验证：
// 1. 待确认设置在 loadState 后仍保留，最终 POST 仍是本地新值；
// 2. 409 回载保留本地设置并自动重试；
// 3. 旧请求成功不能把其后又保存的新设置标记为已确认；
// 4. 确认成功后，后续远端设置变化仍能正常生效。
"use strict";
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const STATE = path.join(ROOT, "web", "assets", "chat", "state.js");

const BASE_SETTINGS = {
  base: "http://127.0.0.1:8080", system: "", temp: 0.7, topp: 0.8,
  showSpaces: true, textOutline: false, skin: "auto", accent: "", accentColor: "",
  background: "", trustSig: "", userName: "", userAvatar: "", rootWorkspace: "",
  language: "zh", scrollAfterReply: "bottom", stream: true,
  sysOverride: false, sysOverrideText: "", accentMigrated: true,
};

function remoteState(settings, updatedAt) {
  return {
    v: 3,
    settings: Object.assign({}, BASE_SETTINGS, settings),
    workspaces: [{
      id: "w1", name: "W", folder: "",
      convs: [{
        id: "c1", title: "T", createdAt: 1, draft: "", messages: [],
        queue: [], queuePaused: false,
      }],
    }],
    activeWs: "w1", activeConv: "c1",
    updatedAt: updatedAt || Date.now() + 100000,
  };
}

let getSnapshot = remoteState({});
let posts = [];
let postHandler = async () => ({ ok: true, status: 200, json: async () => ({}) });
const localStore = new Map();

function fetchStub(url, init) {
  const opts = init || {};
  if (url === "/api/sessions" && (!opts.method || opts.method === "GET")) {
    return Promise.resolve({
      ok: true, status: 200,
      json: async () => ({ exists: true, data: JSON.parse(JSON.stringify(getSnapshot)) }),
    });
  }
  if (url === "/api/sessions" && opts.method === "POST") {
    const body = JSON.parse(opts.body);
    posts.push(body);
    return postHandler(body);
  }
  return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
}

const sandbox = {
  console,
  fetch: fetchStub,
  localStorage: {
    getItem: (k) => (localStore.has(k) ? localStore.get(k) : null),
    setItem: (k, v) => localStore.set(k, String(v)),
    removeItem: (k) => localStore.delete(k),
  },
  setTimeout: (fn, ms) => {
    const t = setTimeout(fn, ms);
    if (t.unref) t.unref();
    return t;
  },
  clearTimeout: (t) => clearTimeout(t),
  I18N: { t: (k) => k },
  DEF_SETTINGS: BASE_SETTINGS,
  uid: () => Math.random().toString(36).slice(2, 10),
  apiGet: async (url) => (await fetchStub(url, {})).json(),
  $: () => null,
  document: { getElementById: () => null },
  navigator: { sendBeacon: () => true },
  renderAll: () => {},
  Blob: Blob,
};
sandbox.window = sandbox;
sandbox.addEventListener = () => {};
vm.createContext(sandbox);

// core.js 里与 state.js 共享的全局状态（这里只放最小可运行子集）
vm.runInContext([
  "let state = null, saveTimer = null, dirty = false;",
  "const CACHE_KEY = \"llama-chat-cache-v3\";",
  "function newConv(title) { return { id: uid(), title: title || \"x\", createdAt: Date.now(), messages: [], draft: \"\", queue: [], queuePaused: false }; }",
  "function newWs(name, folder) { return { id: uid(), name: name || \"w\", folder: folder || \"\", convs: [] }; }",
  "Object.defineProperty(window, \"state\", { get: () => state, set: (v) => { state = v; }, configurable: true });",
  "Object.defineProperty(window, \"__saveTimer\", { get: () => saveTimer, configurable: true });",
].join("\n"), sandbox);
vm.runInContext(fs.readFileSync(STATE, "utf8"), sandbox, { filename: "state.js" });

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const tick = () => new Promise((resolve) => setImmediate(resolve));

async function init(textOutline) {
  posts = [];
  postHandler = async () => ({ ok: true, status: 200, json: async () => ({}) });
  localStore.clear();
  getSnapshot = remoteState({ textOutline: !!textOutline }, Date.now() + 100000);
  await sandbox.loadState({ preserveActive: true });
  assert.strictEqual(sandbox.state.settings.textOutline, !!textOutline);
}

async function cleanupTimers() {
  const t = sandbox.__saveTimer;
  if (t) clearTimeout(t);
}

(async () => {
  let passed = 0;
  const failures = [];
  async function test(name, fn) {
    try { await fn(); passed += 1; } finally { await cleanupTimers(); }
  }

  await test("待确认设置在 loadState 回载后仍保留并最终写回 true", async () => {
    await init(false);
    getSnapshot = remoteState({ textOutline: false }, Date.now() + 200000);
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    postHandler = async () => {
      await gate;
      return { ok: true, status: 200, json: async () => ({}) };
    };
    sandbox.state.settings.textOutline = true;
    sandbox.markSettingsPending();
    const inFlight = sandbox.flush(true);
    await tick();
    assert.strictEqual(posts.length, 1);
    assert.strictEqual(posts[0].settings.textOutline, true, "首个 POST 应带新设置");

    // 模拟回合结束 / 中断轮询：服务端旧快照在设置写入确认前到达
    await sandbox.loadState({ preserveActive: true });
    assert.strictEqual(sandbox.state.settings.textOutline, true,
      "loadState 不能用服务端旧设置覆盖待确认的本地设置");

    release();
    await inFlight;
    await sleep(650);
    assert.ok(posts.length >= 2, "回载后应补写待确认设置");
    assert.strictEqual(posts[posts.length - 1].settings.textOutline, true,
      "补写内容必须仍是本地新设置");
  });

  await test("409 冲突回载保留本地设置并自动重试成功", async () => {
    await init(false);
    getSnapshot = remoteState({ textOutline: false }, Date.now() + 300000);
    let first = true;
    postHandler = async () => {
      if (first) {
        first = false;
        return {
          ok: false, status: 409,
          json: async () => ({ data: JSON.parse(JSON.stringify(getSnapshot)) }),
        };
      }
      return { ok: true, status: 200, json: async () => ({}) };
    };
    sandbox.state.settings.textOutline = true;
    sandbox.markSettingsPending();
    await sandbox.flush(true);
    assert.strictEqual(posts.length, 1);
    assert.strictEqual(sandbox.state.settings.textOutline, true,
      "409 回载后轮廓开关不能回弹");

    await sleep(650);
    assert.ok(posts.length >= 2, "409 后应在下一拍自动重试保存");
    assert.strictEqual(posts[posts.length - 1].settings.textOutline, true,
      "重试的 POST 必须带本地新设置");

    // 成功确认后不再有待确认设置：远端后续变化应正常生效
    getSnapshot = remoteState({ textOutline: false }, Date.now() + 400000);
    await sandbox.loadState({ preserveActive: true });
    assert.strictEqual(sandbox.state.settings.textOutline, false,
      "确认成功后应重新接受服务端设置");
  });

  await test("旧请求在飞行中又保存一次：成功后仍须补写最新值", async () => {
    await init(false);
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    let first = true;
    postHandler = async () => {
      if (first) {
        first = false;
        await gate;
      }
      return { ok: true, status: 200, json: async () => ({}) };
    };
    sandbox.state.settings.textOutline = true;
    sandbox.markSettingsPending();
    const inFlight = sandbox.flush(true);
    await tick();
    assert.strictEqual(posts.length, 1);
    // 第一个 POST（true）还没回来，操作者又保存了一次（false）
    sandbox.state.settings.textOutline = false;
    sandbox.markSettingsPending();
    sandbox.save();
    release();
    await inFlight;
    await sleep(650);
    assert.ok(posts.length >= 2, "旧请求成功后必须再写最新设置");
    assert.strictEqual(posts[0].settings.textOutline, true);
    assert.strictEqual(posts[posts.length - 1].settings.textOutline, false,
      "后一次保存的 false 不能被旧请求的确认吞掉");
    assert.strictEqual(sandbox.state.settings.textOutline, false);
  });

  await test("没有待确认设置时普通回载仍采用远端设置", async () => {
    await init(false);
    getSnapshot = remoteState({ textOutline: true }, Date.now() + 500000);
    await sandbox.loadState({ preserveActive: true });
    assert.strictEqual(sandbox.state.settings.textOutline, true);
  });

  await cleanupTimers();
  if (failures.length) {
    console.error(failures.join("\n\n"));
    process.exitCode = 1;
  } else {
    console.log(passed + " passed");
  }
})().catch((e) => {
  console.error(e.stack || e);
  process.exitCode = 1;
});
