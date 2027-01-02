// orchestration_detail.test.cjs —— 控制台编排详情/审批归属/显式续跑运行时测试。
// 运行：node tests/js/orchestration_detail.test.cjs（退出码 0 = 全过）
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SRC = fs.readFileSync(
  path.join(__dirname, "..", "..", "panel", "assets", "ui", "orchestration-detail.js"), "utf8");

const fails = [];
function check(cond, msg) {
  if (!cond) fails.push(msg);
}

function makeEl(id) {
  return {
    id: id,
    innerHTML: "",
    textContent: "",
    hidden: true,
    disabled: false,
    dataset: {},
    _listeners: {},
    addEventListener(type, fn) {
      if (!this._listeners[type]) this._listeners[type] = [];
      this._listeners[type].push(fn);
    },
  };
}

function makeSandbox() {
  const els = {};
  const el = (id) => {
    if (!els[id]) els[id] = makeEl(id);
    return els[id];
  };
  const calls = { api: [], confirm: [], toast: [], refresh: 0 };
  const sandbox = {
    state: { data: { orchestration: { schemaVersion: 1, runs: [] } } },
    window: { I18N: { getLang: () => "zh", t: (s) => String(s) } },
    document: { getElementById: el },
    T: (s, vars) => String(s).replace(/\{(\w+)\}/g,
      (m, k) => (vars && vars[k] !== undefined) ? String(vars[k]) : m),
    esc: (s) => String(s === null || s === undefined ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;"),
    confirm: (msg) => {
      calls.confirm.push(msg);
      return sandbox.confirmResult !== false;
    },
    api: async (url, opts) => {
      calls.api.push({ url: url, opts: opts, body: JSON.parse(opts.body) });
      return { ok: true, turn_id: "t_new" };
    },
    refresh: async () => { calls.refresh += 1; },
    toast: (msg, isError) => calls.toast.push({ msg: msg, isError: !!isError }),
    console: console,
    setTimeout: setTimeout,
  };
  vm.createContext(sandbox);
  vm.runInContext(SRC, sandbox, { filename: "orchestration-detail.js" });
  sandbox.renderOrchestrationDetail = sandbox.window.renderOrchestrationDetail;
  return { sandbox: sandbox, el: el, calls: calls };
}

function tick() {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

function click(box, action, conv, turn) {
  const attrs = { "data-orch-action": action, "data-orch-conv": conv, "data-orch-turn": turn };
  const button = {
    disabled: false,
    getAttribute: (name) => attrs[name] || null,
    closest: () => button,
  };
  const handlers = box._listeners.click || [];
  check(handlers.length === 1, "详情区应注册一个点击委托");
  handlers[0]({ target: button });
  return button;
}

const BASE = {
  conv: "c1", turn_id: "t1", strategy: "plan_execute", status: "interrupted",
  plan: {
    id: "plan_1", goal: "整理证据", status: "interrupted", revision: 2,
    replans: 1, max_replans: 2,
    steps: [
      { id: "s1", title: "查资料", status: "done", acceptance: "有来源",
        tools: ["read_file"], evidence: ["证据A", "证据B"], error: "" },
      { id: "s2", title: "写结论", status: "interrupted", acceptance: "可核验",
        tools: [], evidence: [], error: "" },
      { id: "s3", title: "复核", status: "pending", acceptance: "", tools: [],
        evidence: [], error: "" },
    ],
  },
  workers: [], approvals: [],
  budget: {
    used: { rounds: 2, active_ms: 1500, total_tokens: 300 },
    limits: { max_rounds: 24, max_active_ms: 60000, max_total_tokens: 10000 },
  },
  usage: { rounds: 2, total_tokens: 300 },
  termination: "interrupted", termination_reason: "回合未正常收尾",
  fallback_reason: "", unclosed_calls: ["c1", "c2"], interrupted_calls: ["c2"],
  parent_turn_id: "", resume_info: {}, abandoned: false, resumed_by: "",
  updated_at: 1700000000,
};

(async () => {
  // ---- 空态：无运行时给出空态文案，不出现操作按钮 ----
  {
    const { sandbox, el, calls } = makeSandbox();
    sandbox.renderOrchestrationDetail({ schemaVersion: 1, runs: [] });
    const html = el("orchDetail").innerHTML;
    check(html.includes("暂无编排运行可显示"), "空态缺少提示");
    check(!html.includes("data-orch-action"), "空态不应出现操作按钮");
    check(el("orchDetailError").hidden === true, "空态不应显示错误");
    check(calls.confirm.length === 0 && calls.api.length === 0, "渲染空态不得产生任何操作");
  }

  // ---- 字段缺失/格式异常：错误文案可见且清空旧详情 ----
  {
    const { sandbox, el } = makeSandbox();
    el("orchDetail").innerHTML = "旧内容";
    sandbox.renderOrchestrationDetail(null);
    check(el("orchDetailError").hidden === false, "异常状态应显示错误");
    check(el("orchDetailError").textContent.includes("无法读取编排详情"), "错误文案缺失");
    check(el("orchDetail").innerHTML === "", "异常状态不应残留旧详情");
  }

  // ---- 完整详情：计划步骤/证据/重规划、worker 父子/状态/预算/摘要、审批归属 ----
  {
    const { sandbox, el, calls } = makeSandbox();
    const run = Object.assign({}, BASE, {
      strategy: "manager_worker", status: "interrupted",
      plan: Object.assign({}, BASE.plan, { status: "interrupted" }),
      workers: [
        { id: "worker_1", parent_id: "root", role: "research", task: "读日志",
          status: "done", depth: 1, tools: ["read_file"], budget: { max_rounds: 3 },
          usage: { rounds: 2, total_tokens: 120 }, summary: "找到 X", error: "",
          result_ref: "tool_result" },
        { id: "worker_2", parent_id: "worker_1", role: "check", task: "复核",
          status: "failed", depth: 2, tools: ["search_text"],
          budget: { max_rounds: 2 }, usage: { rounds: 1, total_tokens: 30 },
          summary: "", error: "子任务超时", result_ref: "" },
      ],
      approvals: [
        { call_id: "c0", agent: "root", name: "write_file", reason: "越出工作区",
          decision: "approved" },
        { call_id: "worker_1:r1:w1", agent: "worker_1", name: "read_file",
          reason: "上限 0", decision: "pending" },
        { call_id: "worker_2:r1:w1", agent: "worker_2", name: "search_text",
          reason: "工作区之外", decision: "timeout" },
      ],
    });
    const runs = [run];
    sandbox.state.data.orchestration.runs = runs;
    sandbox.renderOrchestrationDetail({ schemaVersion: 1, runs: runs });
    const html = el("orchDetail").innerHTML;
    for (const needle of [
      "整理证据", "查资料", "写结论", "复核", "证据A", "证据B",
      "计划状态：已中断", "修订 2", "重规划 1/2", "已完成 1 步 · 剩余 2 步",
      "worker 层级", "审批归属", "worker_1", "worker_2", "父：root · 深度 1",
      "父：worker_1 · 深度 2", "预算 3 轮 · 用量 2 轮 / 120 token",
      "摘要：找到 X", "结果：tool_result", "子任务超时",
      "审批：root · write_file · 已批准", "审批：worker_1 · read_file · 待审批",
      "审批：worker_2 · search_text · 超时", "原因：上限 0",
      "未关闭调用 2", "中断调用 1", "轮次 2/24", "活动 1500ms/60000ms",
      "token 300/10000",
    ]) {
      check(html.includes(needle), "详情缺少：" + needle);
    }
    check(html.includes('data-orch-action="abandon"'), "中断运行应提供放弃按钮");
    check(html.includes('data-orch-action="resume"'), "主从协作运行有 worker 时应提供续跑按钮");
    check(calls.api.length === 0 && calls.confirm.length === 0, "详情渲染不得自动触发操作");
  }

  // ---- 失败运行：显示失败/降级/守卫信息，不提供续跑 ----
  {
    const { sandbox, el } = makeSandbox();
    const run = Object.assign({}, BASE, {
      turn_id: "t_failed", status: "failed", fallback_reason: "规划阶段降级",
      plan: Object.assign({}, BASE.plan, { status: "failed", steps: [
        { id: "s1", title: "查资料", status: "done", evidence: ["证据A"] },
        { id: "s2", title: "写结论", status: "failed", error: "步骤超时", evidence: [] },
      ] }),
      termination: "failed", termination_reason: "计划存在未完成/失败步骤",
    });
    const runs = [run];
    sandbox.state.data.orchestration.runs = runs;
    sandbox.renderOrchestrationDetail({ schemaVersion: 1, runs: runs });
    const html = el("orchDetail").innerHTML;
    for (const needle of [
      "状态：失败", "步骤超时", "降级：规划阶段降级",
      "终止：失败（计划存在未完成/失败步骤）", "当前没有可续跑或可放弃的运行。",
    ]) {
      check(html.includes(needle), "失败运行详情缺少：" + needle);
    }
    check(!html.includes("data-orch-action"), "失败运行不应出现续跑/放弃按钮");
  }

  // ---- 续跑：确认前不请求；取消不请求；确认后 POST /api/orchestration/resume ----
  {
    const { sandbox, el, calls } = makeSandbox();
    const run = Object.assign({}, BASE);
    const runs = [run];
    sandbox.state.data.orchestration.runs = runs;
    sandbox.renderOrchestrationDetail({ schemaVersion: 1, runs: runs });
    const box = el("orchDetail");
    check(box.innerHTML.includes("继续剩余步骤…"), "可续跑运行缺少续跑按钮");
    check(box.innerHTML.includes('data-orch-action="resume"'), "续跑按钮缺少动作标记");
    check(calls.api.length === 0, "渲染不应自动续跑");

    sandbox.confirmResult = false;
    const btn = click(box, "resume", "c1", "t1");
    await tick();
    check(calls.confirm.length === 1, "续跑点击应先确认");
    check(calls.confirm[0].includes("只执行剩余步骤"), "确认文案缺少安全说明：" + calls.confirm[0]);
    check(calls.confirm[0].includes("共享预算"), "确认文案缺少共享预算说明：" + calls.confirm[0]);
    check(calls.api.length === 0, "取消确认后不得请求续跑");
    check(calls.toast.length === 0, "取消确认不应提示成功");
    check(btn.disabled === false, "取消后按钮应恢复可用");

    sandbox.confirmResult = true;
    const btn2 = click(box, "resume", "c1", "t1");
    await tick();
    check(calls.api.length === 1, "确认后应调用一次续跑接口");
    check(calls.api[0].url === "/api/orchestration/resume", "续跑接口地址不对");
    check(calls.api[0].opts.method === "POST", "续跑应使用 POST");
    check(JSON.stringify(calls.api[0].body) === JSON.stringify({ conv: "c1", turn_id: "t1" }),
      "续跑请求体不对：" + JSON.stringify(calls.api[0].body));
    check(calls.refresh === 1, "续跑成功后应刷新状态");
    check(calls.toast.length === 1 && !calls.toast[0].isError, "续跑成功应有 toast");
    check(calls.toast[0].msg.includes("已启动续跑回合"), "续跑成功提示缺少回合号");
    check(btn2.disabled === false, "请求结束后按钮应恢复可用");
  }

  // ---- 放弃：同样需要确认，走 /api/orchestration/abandon ----
  {
    const { sandbox, el, calls } = makeSandbox();
    const run = Object.assign({}, BASE);
    const runs = [run];
    sandbox.state.data.orchestration.runs = runs;
    sandbox.renderOrchestrationDetail({ schemaVersion: 1, runs: runs });
    const box = el("orchDetail");
    check(box.innerHTML.includes("放弃续跑…"), "可放弃运行缺少放弃按钮");
    sandbox.confirmResult = true;
    click(box, "abandon", "c1", "t1");
    await tick();
    check(calls.api.length === 1, "确认后应调用一次放弃接口");
    check(calls.api[0].url === "/api/orchestration/abandon", "放弃接口地址不对");
    check(calls.confirm[0].includes("不能再续跑"), "放弃确认文案缺少后果说明");
    check(calls.toast.length === 1 && calls.toast[0].msg.includes("已放弃"), "放弃成功应有提示");
  }

  // ---- 共享预算：续跑详情说明父已用；父预算耗尽时不提供续跑 ----
  {
    const { sandbox, el } = makeSandbox();
    const resumedRun = Object.assign({}, BASE, {
      turn_id: "t_child", status: "interrupted",
      resume_info: { mode: "resume", budget_policy: "shared_parent_budget",
        parent_budget: { used: { rounds: 5, active_ms: 100, total_tokens: 500 } } },
    });
    const exhaustedRun = Object.assign({}, BASE, {
      turn_id: "t_exhausted",
      budget: { used: { rounds: 24, active_ms: 0, total_tokens: 0 },
        limits: { max_rounds: 24, max_active_ms: 60000, max_total_tokens: 10000 } },
    });
    const runs = [resumedRun, exhaustedRun];
    sandbox.state.data.orchestration.runs = runs;
    sandbox.renderOrchestrationDetail({ schemaVersion: 1, runs: runs });
    const html = el("orchDetail").innerHTML;
    check(html.includes("预算与父运行共享：已计入父运行已用 5 轮 / 500 token"),
      "续跑详情缺少共享预算说明");
    check(html.includes("预算已耗尽，不能续跑"), "预算耗尽的运行缺少提示");
    const exhaustedBlock = html.slice(html.indexOf('data-orch-turn="t_exhausted"'));
    check(exhaustedBlock.includes('data-orch-action="abandon"'), "预算耗尽的运行仍应可放弃");
    check(!exhaustedBlock.includes('data-orch-action="resume"'),
      "预算耗尽的运行不应提供续跑按钮");
  }

  // ---- 已放弃 / 已续跑 / 无剩余步骤：不提供操作，并给出状态文案 ----
  {
    const { sandbox, el } = makeSandbox();
    const abandoned = Object.assign({}, BASE, { turn_id: "t_ab", abandoned: true });
    const resumed = Object.assign({}, BASE, { turn_id: "t_rs", resumed_by: "t_child" });
    const done = Object.assign({}, BASE, {
      turn_id: "t_done", plan: Object.assign({}, BASE.plan, { status: "interrupted", steps: [
        { id: "s1", title: "查资料", status: "done", evidence: [] },
        { id: "s2", title: "写结论", status: "skipped", evidence: [] },
      ] }),
    });
    const runs = [abandoned, resumed, done];
    sandbox.state.data.orchestration.runs = runs;
    sandbox.renderOrchestrationDetail({ schemaVersion: 1, runs: runs });
    const html = el("orchDetail").innerHTML;
    check(html.includes("已放弃续跑"), "已放弃运行缺少文案");
    check(html.includes("已续跑（续跑回合 t_child）"), "已续跑运行缺少文案");
    check(html.includes("无剩余步骤"), "无剩余步骤缺少文案");
    check(!html.includes('data-orch-action="resume"'), "无剩余步骤不应出现续跑按钮");
    check(html.includes('data-orch-action="abandon"'), "无剩余步骤仍可显式放弃运行");
    const abandonedBlock = html.slice(html.indexOf('data-orch-turn="t_ab"'),
      html.indexOf('data-orch-turn="t_rs"'));
    const resumedBlock = html.slice(html.indexOf('data-orch-turn="t_rs"'),
      html.indexOf('data-orch-turn="t_done"'));
    check(!abandonedBlock.includes("data-orch-action"), "已放弃运行不应出现按钮");
    check(!resumedBlock.includes("data-orch-action"), "已续跑运行不应出现按钮");
  }

  // ---- 操作失败：接口异常给出错误提示，不破坏页面 ----
  {
    const { sandbox, el, calls } = makeSandbox();
    sandbox.api = async () => { throw new Error("boom"); };
    const runs = [Object.assign({}, BASE)];
    sandbox.state.data.orchestration.runs = runs;
    sandbox.renderOrchestrationDetail({ schemaVersion: 1, runs: runs });
    sandbox.confirmResult = true;
    click(el("orchDetail"), "resume", "c1", "t1");
    await tick();
    check(calls.toast.length === 1 && calls.toast[0].isError, "失败应有错误 toast");
    check(calls.toast[0].msg.includes("boom"), "错误 toast 应带原因");
  }

  if (fails.length) {
    console.error("控制台编排详情测试失败：\n  " + fails.join("\n  "));
    process.exit(1);
  }
  console.log("控制台编排详情测试：全部通过");
})().catch((e) => {
  console.error(e && e.stack ? e.stack : e);
  process.exit(1);
});
