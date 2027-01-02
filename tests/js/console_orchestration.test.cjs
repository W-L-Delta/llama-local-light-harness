// console_orchestration.test.cjs —— 控制台「Agent 编排」设置/保存/状态渲染运行时测试。
// 运行：node tests/js/console_orchestration.test.cjs（退出码 0 = 全过）
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SRC = fs.readFileSync(
  path.join(__dirname, "..", "..", "panel", "assets", "ui", "orchestration.js"), "utf8");

const fails = [];
function check(cond, msg) {
  if (!cond) fails.push(msg);
}

function makeEl(id) {
  return {
    id: id,
    value: "",
    textContent: "",
    innerHTML: "",
    hidden: false,
    disabled: false,
    dataset: {},
    options: [],
    title: "",
    classList: {
      toggle() {},
      add() {},
      remove() {},
      contains() { return false; },
    },
    addEventListener() {},
  };
}

function makeSandbox(card) {
  const els = {};
  const el = (id) => {
    if (!els[id]) els[id] = makeEl(id);
    return els[id];
  };
  const sel = el("orchestrationStrategy");
  sel.options = [
    { value: "linear" },
    { value: "plan_execute" },
    { value: "manager_worker" },
  ];
  const state = {
    selected: "base",
    data: {
      models: {
        base: Object.assign({ exists: true, orchestration: "linear", trust: "t3" }, card || {}),
      },
      orchestration: { schemaVersion: 1, runs: [] },
    },
  };
  function $(selector) {
    if (typeof selector !== "string") return null;
    if (selector.startsWith("#")) return el(selector.slice(1));
    return null;
  }
  const calls = { api: [], confirm: [], toast: [], refresh: 0, nextOrch: null };
  const sandbox = {
    state: state,
    $: $,
    T: (s, vars) => String(s).replace(/\{(\w+)\}/g,
      (m, k) => (vars && vars[k] !== undefined) ? String(vars[k]) : m),
    esc: (s) => String(s === null || s === undefined ? "" : s),
    document: { activeElement: null },
    window: {
      TLSelect: { enhance() {}, sync() {}, refreshAll() {} },
      I18N: { getLang: () => "zh" },
    },
    trustCard: () => state.data.models[state.selected] || {},
    api: async (url, opts) => {
      calls.api.push({ url: url, opts: opts, body: JSON.parse(opts.body) });
      return { ok: true };
    },
    refresh: async () => {
      calls.refresh++;
      const m = state.data.models[state.selected];
      if (m && calls.nextOrch) m.orchestration = calls.nextOrch;
    },
    toast: (msg, isError) => calls.toast.push({ msg: msg, isError: !!isError }),
    confirm: (msg) => {
      calls.confirm.push(msg);
      return calls.confirmResult !== undefined ? calls.confirmResult : true;
    },
    setTimeout: setTimeout,
    clearTimeout: clearTimeout,
    console: console,
  };
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox, { filename: "orchestration.js" });
  return { sandbox: sandbox, el: el, state: state, calls: calls };
}

const SAMPLE_RUN = {
  conv: "conv-1",
  turn_id: "turn-1",
  strategy: "manager_worker",
  status: "workers_running",
  plan: {
    goal: "整理证据并给出结论",
    status: "executing",
    revision: 2,
    replans: 1,
    max_replans: 2,
    steps: [
      {
        id: "s1", title: "查资料", status: "done", acceptance: "有可核验来源",
        tools: ["read_file"], evidence: ["证据A"], error: "",
      },
      { id: "s2", title: "写结论", status: "failed", evidence: [], error: "步骤超时" },
    ],
  },
  workers: [
    {
      id: "worker_1", parent_id: "root", role: "worker", task: "读日志",
      status: "done", depth: 1, budget: { max_rounds: 3 },
      usage: { rounds: 2, total_tokens: 120 }, summary: "找到 X",
      error: "", result_ref: "tool_result",
    },
    {
      id: "worker_2", parent_id: "root", role: "research", task: "查网页",
      status: "running", depth: 1, budget: { max_rounds: 4 },
      usage: {}, summary: "", error: "",
    },
  ],
  budget: {
    used: { rounds: 2, active_ms: 1500, total_tokens: 300 },
    limits: { max_rounds: 24, max_active_ms: 60000, max_total_tokens: 10000 },
  },
  usage: { rounds: 2, total_tokens: 300 },
  termination: "completed",
  termination_reason: "ok",
  fallback_reason: "规划阶段降级",
  unclosed_calls: ["call_1"],
  interrupted_calls: ["call_2"],
  updated_at: 1700000000,
};

(async () => {
  // ---- 设置回显：切卡/刷新后 select 跟随模型卡策略，并给 T1/T2 与 T3/T4 不同推荐 ----
  {
    const { sandbox, el } = makeSandbox({ trust: "t4" });
    vm.runInContext(
      'renderOrchestration({ exists: true, trust: "t4", orchestration: "manager_worker" });',
      sandbox);
    check(el("orchestrationStrategy").value === "manager_worker", "未回显 manager_worker 策略");
    check(el("orchestrationDesc").textContent.includes("T4"), "T4 推荐文案缺失");
    check(el("orchestrationDesc").textContent.includes("实验"), "多代理说明缺失");
    check(el("orchestrationHint").textContent.includes("仅新回合生效"), "新回合生效提示缺失");
    check(el("mhOrch").textContent.includes("多代理协作"), "折叠摘要未显示当前策略");
    vm.runInContext(
      'renderOrchestration({ exists: true, trust: "t1", orchestration: "linear" });',
      sandbox);
    check(el("orchestrationStrategy").value === "linear", "切回 linear 未回显");
    check(el("orchestrationDesc").textContent.includes("偏紧"), "T1 推荐文案缺失");
  }

  // ---- 保存 payload：只带 model + orchestration，确认后才 POST；成功后 refresh ----
  {
    const { sandbox, el, state, calls } = makeSandbox({ trust: "t3" });
    state.data.models.base.orchestration = "linear";
    calls.nextOrch = "plan_execute";
    const ok = await vm.runInContext('saveOrchestration("plan_execute")', sandbox);
    check(ok === true, "保存应成功");
    check(calls.api.length === 1, "应调用一次 /api/trust");
    check(calls.api[0].url === "/api/trust", "保存接口不是 /api/trust");
    check(calls.api[0].opts.method === "POST", "保存方法不是 POST");
    check(JSON.stringify(calls.api[0].body) === JSON.stringify({
      model: "base", orchestration: "plan_execute",
    }), "保存 payload 多带或少带字段：" + JSON.stringify(calls.api[0].body));
    check(calls.confirm.length === 1, "切换策略应先确认");
    check(calls.confirm[0].includes("仅在新回合生效"), "确认文案缺少新回合生效提示");
    check(calls.refresh === 1, "保存后应 refresh 回显");
    check(state.data.models.base.orchestration === "plan_execute", "保存后状态未切换");
    check(el("orchestrationStrategy").disabled === false, "保存完成后下拉应恢复可用");
    check(calls.toast.length === 1 && !calls.toast[0].isError, "保存成功应有 toast");
  }

  // ---- 取消确认：不 POST，并回显已保存值 ----
  {
    const { sandbox, el, state, calls } = makeSandbox({ trust: "t3" });
    state.data.models.base.orchestration = "linear";
    el("orchestrationStrategy").value = "manager_worker";
    calls.confirmResult = false;
    const ok = await vm.runInContext('saveOrchestration("manager_worker")', sandbox);
    check(ok === false, "取消确认应返回 false");
    check(calls.api.length === 0, "取消后不应 POST");
    check(el("orchestrationStrategy").value === "linear", "取消后下拉未回显已保存策略");
    check(el("orchestrationHint").textContent.includes("线性执行"), "取消后提示未回显已保存策略");
  }

  // ---- 保存失败：保留已保存策略，显示错误且不破坏页面 ----
  {
    const { sandbox, el, state, calls } = makeSandbox({ trust: "t3" });
    state.data.models.base.orchestration = "linear";
    sandbox.api = async () => { throw new Error("boom"); };
    const ok = await vm.runInContext('saveOrchestration("plan_execute")', sandbox);
    check(ok === false, "保存失败应返回 false");
    check(el("orchestrationStrategy").value === "linear", "保存失败后下拉未回显已保存策略");
    check(el("orchestrationHint").textContent.includes("保存失败"), "保存失败提示缺失");
    check(calls.toast.length === 1 && calls.toast[0].isError, "保存失败应有错误 toast");
  }

  // ---- 状态区：无运行时的简洁摘要 ----
  {
    const { sandbox, el, state } = makeSandbox({ trust: "t3" });
    state.data.orchestration = { schemaVersion: 1, runs: [] };
    vm.runInContext("renderOrchestrationStatus(state.data.orchestration);", sandbox);
    check(el("orchCur").textContent === "策略：线性执行", "无运行时摘要策略不对：" + el("orchCur").textContent);
    check(el("orchPlan").textContent === "计划：无计划", "无运行时计划摘要不对");
    check(el("orchWorkers").textContent === "无运行", "无运行时 worker 摘要不对");
    check(el("orchError").hidden === true, "无运行时不应显示错误");
    check(el("orchRuns").innerHTML.includes("暂无编排运行"), "无运行时应给下一回合提示");
  }

  // ---- 状态区：计划步骤/证据、worker 父子/状态/预算、守卫与终止摘要 ----
  {
    const { sandbox, el, state } = makeSandbox({ trust: "t3" });
    state.data.orchestration = { schemaVersion: 1, runs: [SAMPLE_RUN] };
    vm.runInContext("renderOrchestrationStatus(state.data.orchestration);", sandbox);
    check(el("orchCur").textContent === "策略：多代理协作（实验）", "运行策略摘要不对");
    check(el("orchPlan").textContent === "计划：1/2 步", "计划进度摘要不对：" + el("orchPlan").textContent);
    check(el("orchWorkers").textContent === "worker：1/2 运行", "worker 摘要不对");
    const html = el("orchRuns").innerHTML;
    for (const needle of [
      "整理证据并给出结论", "查资料", "证据A", "写结论", "步骤超时",
      "worker_1", "worker_2", "root", "找到 X", "读日志", "查网页",
      "预算 3 轮 · 用量 2 轮 / 120 token", "轮次 2/24", "活动 1500ms/60000ms",
      "token 300/10000", "终止：完成（ok）", "降级：规划阶段降级",
      "未关闭调用 1", "中断调用 1",
    ]) {
      check(html.includes(needle), "状态区缺少：" + needle);
    }
    check(el("orchUpdated").textContent.includes("1 条运行记录"), "运行条数/更新时间未显示");
    check(el("orchError").hidden === true, "正常状态不应显示错误");
  }

  // ---- 状态区：字段缺失/格式异常时显示错误但不抛异常 ----
  {
    const { sandbox, el, state } = makeSandbox({ trust: "t3" });
    state.data.orchestration = {};
    let threw = false;
    try {
      vm.runInContext("renderOrchestrationStatus(state.data.orchestration);", sandbox);
    } catch (e) {
      threw = true;
    }
    check(!threw, "异常状态不应抛错");
    check(el("orchError").hidden === false, "异常状态应显示错误");
    check(el("orchError").textContent.includes("无法读取编排状态"), "错误文案缺失");
    check(el("orchCur").textContent === "状态不可用", "异常状态摘要不对");
    check(el("orchRuns").innerHTML === "", "异常状态不应残留旧运行详情");
  }

  if (fails.length) {
    console.error("控制台编排测试失败：\n  " + fails.join("\n  "));
    process.exit(1);
  }
  console.log("控制台编排测试：全部通过");
})().catch((e) => {
  console.error(e && e.stack ? e.stack : e);
  process.exit(1);
});
