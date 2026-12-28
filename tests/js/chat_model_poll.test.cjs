// chat_model_poll.test.cjs —— F-09：8 秒轮询不能重置模型下拉的选项/高亮
//
// 场景：connect() 每 8 秒跑一次。以前每次都对 <select id="model"> 执行 innerHTML = ""
// 重建 <option>，共享下拉（dropdown.js）的 MutationObserver 会 refresh 菜单并把高亮/
// 键盘焦点拉回当前选中项。现在：
//   * 列表签名没变 → 完全不重建；
//   * 下拉菜单打开期间列表变了 → 本轮先不重建（等下一轮菜单关了再更新）；
//   * 列表真的变了且菜单没开 → 重建并更新签名。
//
// 这里用 vm 加载真实 render.js，用最小 DOM/全局桩驱动 connect()。
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const ROOT = path.join(__dirname, "..", "..");
const noop = () => {};

function makeSelect() {
  const sel = {
    value: "",
    dataset: {},
    options: [],
    rebuilds: 0,
    closest: () => null,
  };
  let html = "";
  Object.defineProperty(sel, "innerHTML", {
    get: () => html,
    set: (v) => {
      html = String(v);
      if (html === "") {
        sel.options = [];
        sel.rebuilds += 1;
      }
    },
  });
  sel.appendChild = (o) => { sel.options.push(o); };
  return sel;
}

const sel = makeSelect();
const dot = { classList: { add: noop, remove: noop } };
const stat = { textContent: "", attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } };

let menuOpen = false;
let serverModels = [
  { id: "m1", status: { value: "loaded" } },
  { id: "m2", status: { value: "loaded" } },
];
const convRef = { model: "", userPick: false };

const sandbox = {};
sandbox.window = sandbox;
Object.assign(sandbox, {
  $: (id) => ({ model: sel, dot, stat }[id] || null),
  document: {
    createElement: () => ({ value: "", textContent: "", title: "", dataset: {} }),
  },
  apiGet: async () => ({ data: serverModels }),
  currentBase: () => "http://127.0.0.1:8080",
  I18N: { t: (k) => k },
  conv: () => convRef,
  modelCatalog: [{ id: "m1", role: "base" }, { id: "m2", role: "base" }],
  poolCfg: { enabled: false, instances: {} },
  cfgNames: {},
  loadedIds: new Set(),
  modelId: "",
  ctxLimit: 0,
  roleOfAlias: () => "base",
  updatePermChip: noop,
  updateMaxtokInfo: noop,
  refreshCtx: noop,
  save: noop,
  renderWs: noop,
  renderConvs: noop,
  renderHeader: noop,
  renderChat: noop,
  fillSettings: noop,
});
vm.createContext(sandbox);
vm.runInContext(
  fs.readFileSync(path.join(ROOT, "web", "assets", "chat", "render.js"), "utf8"),
  sandbox, { filename: "render.js" }
);

let passed = 0;
const failures = [];
function check(name, fn) {
  return Promise.resolve()
    .then(fn)
    .then(() => { passed += 1; })
    .catch((e) => { failures.push(`${name}: ${e.message}`); });
}
const ids = () => sel.options.map((o) => o.value);

const main = async () => {
  await check("首次 connect 建选项并记录签名", async () => {
    menuOpen = false;
    await sandbox.connect();
    assert.strictEqual(sel.rebuilds, 1, "首次应重建一次");
    assert.deepStrictEqual(ids(), ["m1", "m2"]);
    assert.strictEqual(typeof sel.dataset.sig, "string");
    assert.strictEqual(stat.attrs["data-i18n-dynamic"], "1", "连接状态是动态文案");
  });

  await check("列表没变：再次 connect 不重建、不换 option 对象（高亮/焦点不丢）", async () => {
    const firstOption = sel.options[0];
    await sandbox.connect();
    await sandbox.connect();
    assert.strictEqual(sel.rebuilds, 1, "签名没变不该重建 <option>");
    assert.strictEqual(sel.options[0], firstOption, "option 对象应保持不变");
  });

  await check("菜单打开期间列表变了：本轮推迟重建（不打断浏览）", async () => {
    serverModels = [
      { id: "m1", status: { value: "loaded" } },
      { id: "m2", status: { value: "loaded" } },
      { id: "m3", status: { value: "loaded" } },
    ];
    menuOpen = true;
    sel.closest = (q) => (menuOpen && q === ".tlsel.open" ? {} : null);
    assert.strictEqual(sandbox.modelMenuOpen(sel), true);
    await sandbox.connect();
    assert.strictEqual(sel.rebuilds, 1, "菜单打开时不该重建");
    assert.deepStrictEqual(ids(), ["m1", "m2"], "选项保持原样");
  });

  await check("菜单关闭后的下一轮：补上变化并更新签名", async () => {
    menuOpen = false;
    sel.closest = () => null;
    assert.strictEqual(sandbox.modelMenuOpen(sel), false);
    await sandbox.connect();
    assert.strictEqual(sel.rebuilds, 2);
    assert.deepStrictEqual(ids(), ["m1", "m2", "m3"]);
  });

  await check("签名覆盖 载入状态 / 常驻 / 常驻开关；显示名不进入下拉签名和选项文本", async () => {
    const base = sandbox.modelListSignature([{ id: "m1" }, { id: "m2" }]);
    sandbox.cfgNames = { m1: "卡一" };
    assert.strictEqual(sandbox.modelListSignature([{ id: "m1" }, { id: "m2" }]), base,
                       "显示名只改气泡名字行，不该让模型下拉变签名");
    sel.dataset.sig = "";   // 强制真实重建一轮：选项文本必须是模型 id，不是显示名
    await sandbox.connect();
    assert.strictEqual(sel.options[0].textContent, "m1", "模型下拉不应显示 display_name（卡一）");
    sandbox.cfgNames = {};
    sandbox.poolCfg = { enabled: true, instances: { base: { running: true, port: 8081 } } };
    assert.notStrictEqual(sandbox.modelListSignature([{ id: "m1" }, { id: "m2" }]), base, "常驻状态变化要变签名");
    sandbox.poolCfg = { enabled: false, instances: {} };
    assert.strictEqual(sandbox.modelListSignature([{ id: "m1" }, { id: "m2" }]), base);
    sel._tlsel = { wrap: { classList: { contains: (c) => c === "open" } } };
    assert.strictEqual(sandbox.modelMenuOpen(sel), true, "也认 _tlsel.wrap.open");
    delete sel._tlsel;
  });

  if (failures.length) {
    failures.forEach((f) => console.error("FAIL " + f));
    console.error(`\n有断言失败（通过 ${passed} 项）`);
    process.exitCode = 1;
  } else {
    console.log(`render.js connect/poll: ${passed} 项断言全部通过`);
  }
};

main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
