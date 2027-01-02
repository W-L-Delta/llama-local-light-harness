// resource_status_ui.test.cjs —— 控制台「资源与并发」只读区的渲染与刷新（Node + vm）
// 运行：node tests/js/resource_status_ui.test.cjs
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.join(__dirname, "..", "..", "panel", "assets", "ui");
const uiCode = fs.readFileSync(path.join(root, "resource-status.js"), "utf8");

const IDS = [
  "resourceStatusGroup", "resourceSumPools", "resourceSumLeases", "resourceSumWaiting",
  "resourceUpdated", "resourceRefresh", "resourceStatusHint", "resourceError",
  "resourcePolicy", "resourcePools", "resourcePoolsEmpty", "resourceLeases",
  "resourceLeasesEmpty", "resourceWaiting", "resourceWaitingEmpty",
];

let passed = 0;
const pending = [];
function check(name, fn) {
  pending.push(Promise.resolve(resultOf(fn)).then(
    () => { passed++; },
    (err) => { console.error(`FAIL ${name}: ${err.message}`); process.exitCode = 1; }
  ));
}
function resultOf(fn) {
  try { return fn(); } catch (err) { return Promise.reject(err); }
}

function makeEl(id) {
  return {
    id,
    hidden: id.endsWith("Empty") || id === "resourceError",
    disabled: false,
    open: false,
    textContent: "",
    innerHTML: "",
    classList: { toggle() {} },
    listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
    closest() { return null; },
  };
}

function load(handler) {
  const els = {};
  IDS.forEach((id) => { els[id] = makeEl(id); });
  const calls = { api: [] };
  const sandbox = {
    window: {},
    state: { data: {} },
    $: (sel) => els[String(sel).replace(/^#/, "")] || null,
    T: (s, vars) => {
      let out = String(s);
      if (vars) Object.keys(vars).forEach((k) => {
        out = out.split("{" + k + "}").join(String(vars[k]));
      });
      return out;
    },
    esc: (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch])),
    api: async (url) => {
      calls.api.push(url);
      return handler(url, calls);
    },
  };
  vm.createContext(sandbox);
  vm.runInContext(uiCode, sandbox, { filename: "resource-status.js" });
  return { sandbox, els, calls };
}

function richResources() {
  return {
    pools: {
      read: { capacity: 4, used: 1, available: 3, waiting: 2, leases: 1, queue: ["rq1", "rq2"] },
      heavy: { capacity: 1, used: 0, available: 1, waiting: 0, leases: 0, queue: [] },
    },
    leases: [{
      lease_id: "lease-1", bucket: "read", pool: "read", key: "",
      request_id: "c1", turn_id: "t1", agent_id: "root", priority_name: "turn",
      units: 1, acquired_at: Date.now() / 1000 - 5, waited_ms: 12,
    }],
    waiting: [{
      bucket: "mcp:fs", pool: "mcp:fs", key: "", position: 1,
      request_id: "c2", priority_name: "worker", priority: 2,
      reason: "capacity+ram", waited_ms: 1500, timeout_ms: null,
      turn_id: "t2", agent_id: "root",
    }],
    summary: { leases: 1, waiting: 1 },
    parallel: {
      read_only: true, policy: "conservative",
      trust_caps: { t1: 0, t2: 0, t3: 2, t4: 4 },
      tool_caps: { read: 2, write: 1, heavy: 1 },
      source_caps: { tlh: 4, mcp: 1, custom: 1 },
      classes: ["read", "write", "heavy"],
    },
  };
}

check("空态/旧后端：无 resources 或 pools 为空都安全降级", () => {
  const env = load(async () => ({ resources: {} }));
  env.sandbox.renderResourceStatus({});
  assert.ok(env.els.resourceStatusHint.textContent.includes("资源状态不可用"));
  assert.strictEqual(env.els.resourcePoolsEmpty.hidden, false);
  assert.strictEqual(env.els.resourceLeasesEmpty.hidden, false);
  assert.strictEqual(env.els.resourceWaitingEmpty.hidden, false);
  assert.ok(env.els.resourcePolicy.innerHTML.includes("后端未提供"));
  assert.ok(env.els.resourceSumPools.textContent.includes("池：0"));
  env.sandbox.renderResourceStatus({ resources: { pools: {}, leases: [], waiting: [] } });
  assert.ok(env.els.resourceStatusHint.textContent.includes("只读视图"));
  assert.ok(env.els.resourcePolicy.innerHTML.includes("后端未提供"));
  assert.strictEqual(env.els.resourceError.hidden, true);
});

check("有 pools/leases/waiting/parallel：逐字段展示且转义", () => {
  const env = load(async () => ({ resources: richResources() }));
  env.sandbox.renderResourceStatus({ resources: richResources() });
  const pools = env.els.resourcePools.innerHTML;
  assert.ok(pools.includes("read") && pools.includes("heavy"));
  assert.ok(pools.includes(">4<") && pools.includes(">1<") && pools.includes(">3<"));
  assert.ok(pools.includes(">2<"), "等待队列数量要展示");
  assert.ok(pools.includes('title="rq1, rq2"'), "池的等待队列标题要展示请求 id");
  const leases = env.els.resourceLeases.innerHTML;
  for (const text of ["lease-1", "c1", "t1", "root", "turn", "秒", "毫秒"]) {
    assert.ok(leases.includes(text), "租约表缺 " + text);
  }
  const waiting = env.els.resourceWaiting.innerHTML;
  for (const text of ["mcp:fs", "c2", "worker", "容量不足 + 内存", "1.5 秒", "t2"]) {
    assert.ok(waiting.includes(text), "等待表缺 " + text);
  }
  const policy = env.els.resourcePolicy.innerHTML;
  for (const text of ["T1 0", "T2 0", "T3 2", "T4 4", "只读 2", "写 1", "重型 1",
    "TLH 4", "MCP 1", "自定义 1", "只读 / 写 / 重型"]) {
    assert.ok(policy.includes(text), "策略展示缺 " + text);
  }
  assert.strictEqual(env.els.resourcePoolsEmpty.hidden, true);
  assert.strictEqual(env.els.resourceLeasesEmpty.hidden, true);
  assert.strictEqual(env.els.resourceWaitingEmpty.hidden, true);
  assert.ok(env.els.resourceSumLeases.textContent.includes("租约：1"));
  assert.ok(env.els.resourceSumWaiting.textContent.includes("等待：1"));
  assert.ok(env.els.resourceStatusHint.textContent.includes("只读视图"));
  assert.strictEqual(env.calls.api.length, 0, "纯渲染不得请求接口");
});

check("刷新成功：GET /api/state、更新 state.data、清错误", async () => {
  const env = load(async () => ({ resources: richResources() }));
  env.els.resourceError.hidden = false;
  env.els.resourceError.textContent = "旧错误";
  assert.strictEqual(await env.sandbox.refreshResourceStatus(), true);
  assert.strictEqual(env.calls.api.length, 1);
  assert.strictEqual(env.calls.api[0], "/api/state");
  assert.strictEqual(env.els.resourceError.hidden, true);
  assert.ok(env.sandbox.state.data.resources.leases.length === 1);
  assert.ok(env.els.resourceLeases.innerHTML.includes("lease-1"));
  assert.strictEqual(env.els.resourceRefresh.disabled, false);
});

check("刷新失败：显示错误、保留旧渲染、不抛出", async () => {
  const env = load(async () => { throw new Error("后端不可用"); });
  env.sandbox.renderResourceStatus({ resources: richResources() });
  assert.strictEqual(await env.sandbox.refreshResourceStatus(), false);
  assert.strictEqual(env.els.resourceError.hidden, false);
  assert.ok(env.els.resourceError.textContent.includes("资源状态刷新失败：后端不可用"));
  assert.ok(env.els.resourceLeases.innerHTML.includes("lease-1"), "失败时保留旧数据");
  assert.strictEqual(env.els.resourceRefresh.disabled, false);
});

check("按需刷新：按钮点击与展开分组触发，收起不触发", async () => {
  const env = load(async () => ({ resources: richResources() }));
  await env.els.resourceRefresh.listeners.click();
  assert.strictEqual(env.calls.api.length, 1, "点击刷新才请求 /api/state");
  env.els.resourceStatusGroup.open = true;
  await env.els.resourceStatusGroup.listeners.toggle();
  assert.strictEqual(env.calls.api.length, 2, "展开分组时按需刷新");
  env.els.resourceStatusGroup.open = false;
  assert.strictEqual(env.els.resourceStatusGroup.listeners.toggle(), false);
  assert.strictEqual(env.calls.api.length, 2, "收起不请求接口");
});

check("旧后端缺少 parallel 字段：策略区降级但不影响池/租约展示", () => {
  const resources = richResources();
  delete resources.parallel;
  const env = load(async () => ({ resources }));
  env.sandbox.renderResourceStatus({ resources });
  assert.ok(env.els.resourcePolicy.innerHTML.includes("后端未提供"));
  assert.ok(env.els.resourceLeases.innerHTML.includes("lease-1"));
  assert.strictEqual(env.els.resourceLeasesEmpty.hidden, true);
});

Promise.all(pending).then(() => {
  if (process.exitCode) console.error(`失败：${passed} 项通过`);
  else console.log(`全部通过：${passed} 项`);
});
