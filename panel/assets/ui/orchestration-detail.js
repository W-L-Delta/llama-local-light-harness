// orchestration-detail.js —— 控制台编排详情面板与显式续跑/放弃操作
// 只读渲染运行/计划/worker/审批归属；操作按钮仅在中断或取消的运行上出现，
// 点击后必须二次确认再 POST /api/orchestration/*，不做任何自动重试或自动执行。
(function () {
  "use strict";

  var DECISION_TEXT = {
    approved: "已批准",
    denied: "已拒绝",
    timeout: "超时",
    gone: "票据失效",
    cancelled: "已取消",
    pending: "待审批",
    skipped: "已跳过",
  };
  var RUN_STATUS_TEXT = {
    idle: "空闲", model_round: "执行中", tool_batch: "执行中", planning: "规划中",
    plan_ready: "计划就绪", executing: "执行中", verifying: "执行中",
    dispatching: "执行中", workers_running: "运行中", collecting: "执行中",
    reviewing: "执行中", replanning: "规划中", finalizing: "执行中",
    done: "完成", failed: "失败", cancelled: "已取消", interrupted: "已中断",
  };
  var PLAN_STATUS_TEXT = {
    planning: "规划中", plan_ready: "计划就绪", executing: "执行中",
    verifying: "执行中", replanning: "规划中", done: "完成", failed: "失败",
    cancelled: "已取消", interrupted: "已中断",
  };
  var STEP_STATUS_TEXT = {
    pending: "待执行", running: "运行中", done: "完成", failed: "失败",
    skipped: "已跳过", interrupted: "已中断",
  };
  var AGENT_STATUS_TEXT = {
    queued: "待执行", running: "运行中", done: "完成", failed: "失败",
    cancelled: "已取消", interrupted: "已中断",
  };
  var TERMINATION_TEXT = {
    completed: "完成", failed: "失败", cancelled: "已取消", interrupted: "已中断",
  };
  var RESUME_INTERRUPTED = { interrupted: true, cancelled: true };

  function t(label, vars) {
    if (typeof T === "function") return T(label, vars);
    try {
      if (window.I18N && typeof window.I18N.t === "function") return window.I18N.t(label, vars);
    } catch (e) { /* 没有词表就用原文 */ }
    return String(label || "");
  }

  function textOf(map, value) {
    var key = String(value || "").trim().toLowerCase();
    if (key && map && map[key]) return t(map[key]);
    return String(value || "—");
  }

  function num(value) {
    var n = Number(value);
    return Number.isFinite(n) ? Math.max(0, Math.trunc(n)) : 0;
  }

  function limit(value) {
    var n = num(value);
    return n > 0 ? String(n) : "∞";
  }

  function fmtTime(seconds) {
    var n = Number(seconds);
    if (!Number.isFinite(n) || n <= 0) return "—";
    try { return new Date(n * 1000).toLocaleString(); } catch (e) { return "—"; }
  }

  function h(value) {
    return typeof esc === "function" ? esc(String(value === null || value === undefined ? "" : value))
      : String(value === null || value === undefined ? "" : value);
  }

  function stepsOf(plan) {
    return plan && Array.isArray(plan.steps) ? plan.steps : [];
  }

  function remainingOf(run) {
    return stepsOf(run && run.plan).filter(function (step) {
      var status = String((step && step.status) || "").toLowerCase();
      return status !== "done" && status !== "skipped";
    });
  }

  function canResume(run) {
    if (!run) return false;
    if (run.abandoned || run.resumed_by) return false;
    if (!RESUME_INTERRUPTED[String(run.status || "").toLowerCase()]) return false;
    if (budgetExhausted(run)) return false;
    var strategy = String(run.strategy || "");
    if (strategy === "plan_execute") {
      if (!run.plan) return false;
      if (String(run.plan.status || "").toLowerCase() === "cancelled") return false;
      return remainingOf(run).length > 0;
    }
    if (strategy === "manager_worker") {
      return Array.isArray(run.workers) && run.workers.length > 0;
    }
    return false;
  }

  function budgetExhausted(run) {
    var budget = run && run.budget && typeof run.budget === "object" ? run.budget : {};
    var used = budget.used && typeof budget.used === "object" ? budget.used : {};
    var limits = budget.limits && typeof budget.limits === "object" ? budget.limits : {};
    var pairs = [["rounds", "max_rounds"], ["active_ms", "max_active_ms"],
      ["total_tokens", "max_total_tokens"]];
    for (var i = 0; i < pairs.length; i++) {
      var limit = num(limits[pairs[i][1]]);
      if (limit > 0 && num(used[pairs[i][0]]) >= limit) return true;
    }
    return false;
  }

  function canAbandon(run) {
    if (!run || run.abandoned || run.resumed_by) return false;
    return !!RESUME_INTERRUPTED[String(run.status || "").toLowerCase()];
  }

  function approvalHtml(item) {
    var row = item && typeof item === "object" ? item : {};
    var decision = String(row.decision || "pending").toLowerCase();
    var label = DECISION_TEXT[decision] ? t(DECISION_TEXT[decision]) : decision;
    var line = t("审批：{agent} · {name} · {decision}", {
      agent: String(row.agent || "—"), name: String(row.name || "—"), decision: label,
    });
    var out = '<div class="hint">' + h(line) + '</div>';
    if (row.call_id) out += '<div class="hint">' + h("调用：" + String(row.call_id)) + '</div>';
    if (row.reason) {
      out += '<div class="hint">' + h(t("原因：{reason}", { reason: String(row.reason) })) + '</div>';
    }
    return out;
  }

  function approvalsFor(approvals, agent) {
    return (Array.isArray(approvals) ? approvals : []).filter(function (item) {
      return item && String(item.agent || "") === String(agent || "");
    });
  }

  function planHtml(plan) {
    if (!plan) return '<div class="orch-block"><div class="orch-block-title">' + h(t("计划")) +
      '</div><div class="hint">' + h(t("无计划")) + '</div></div>';
    var steps = stepsOf(plan);
    var done = 0;
    steps.forEach(function (step) {
      var status = String((step && step.status) || "").toLowerCase();
      if (status === "done" || status === "skipped") done++;
    });
    var out = [];
    out.push('<div class="orch-block"><div class="orch-block-title">' +
      h(t("计划步骤与证据")) + ' · ' + h(textOf(PLAN_STATUS_TEXT, plan.status)) + '</div>');
    if (plan.goal) out.push('<div class="hint">' + h(t("目标：{goal}", { goal: plan.goal })) + '</div>');
    out.push('<div class="hint">' + h(t("计划状态：{status} · 修订 {revision} · 重规划 {replans}/{maxReplans}", {
      status: textOf(PLAN_STATUS_TEXT, plan.status),
      revision: String(num(plan.revision)),
      replans: String(num(plan.replans)),
      maxReplans: String(num(plan.max_replans)),
    })) + '</div>');
    out.push('<div class="hint">' + h(t("已完成 {done} 步 · 剩余 {left} 步", {
      done: String(done), left: String(steps.length - done),
    })) + '</div>');
    if (!steps.length) out.push('<div class="hint">' + h(t("无步骤")) + '</div>');
    steps.forEach(function (step) {
      var item = step && typeof step === "object" ? step : {};
      out.push('<div class="orch-step">');
      out.push('<div class="orch-step-head"><b>' + h(item.id || "") + '</b> ' +
        h(item.title || "") + ' <span class="orch-badge">' +
        h(textOf(STEP_STATUS_TEXT, item.status)) + '</span></div>');
      if (item.acceptance) {
        out.push('<div class="hint">' + h(t("验收：{text}", { text: item.acceptance })) + '</div>');
      }
      if (Array.isArray(item.tools) && item.tools.length) {
        out.push('<div class="hint">' + h(t("工具：{text}", { text: item.tools.join("、") })) + '</div>');
      }
      var evidence = Array.isArray(item.evidence) ? item.evidence : [];
      if (evidence.length) {
        out.push('<div class="orch-evidence"><span class="hint">' + h(t("证据：")) + '</span><ul>');
        evidence.forEach(function (entry) { out.push('<li>' + h(entry) + '</li>'); });
        out.push('</ul></div>');
      } else {
        out.push('<div class="hint">' + h(t("（无证据）")) + '</div>');
      }
      if (item.error) {
        out.push('<div class="orch-error">' + h(t("错误：{msg}", { msg: item.error })) + '</div>');
      }
      out.push('</div>');
    });
    out.push('</div>');
    return out.join("");
  }

  function workerNodeHtml(node, childrenOf, approvals, seen) {
    var item = node && typeof node === "object" ? node : {};
    var id = String(item.id || "");
    if (seen[id]) return "";
    seen[id] = true;
    var budget = item.budget && typeof item.budget === "object" ? item.budget : {};
    var usage = item.usage && typeof item.usage === "object" ? item.usage : {};
    var out = ['<div class="orch-step">'];
    out.push('<div class="orch-step-head"><b>' + h(item.role || "worker") + '</b> ' +
      h(id) + ' <span class="orch-badge">' + h(textOf(AGENT_STATUS_TEXT, item.status)) +
      '</span></div>');
    out.push('<div class="hint">' + h(t("父：{parent} · 深度 {depth}", {
      parent: String(item.parent_id || "—"), depth: String(num(item.depth)),
    })) + '</div>');
    if (item.task) {
      out.push('<div class="hint">' + h(t("任务：{task}", { task: String(item.task) })) + '</div>');
    }
    if (Array.isArray(item.tools) && item.tools.length) {
      out.push('<div class="hint">' + h(t("工具：{text}", { text: item.tools.join("、") })) + '</div>');
    }
    out.push('<div class="hint">' + h(t("预算 {maxRounds} 轮 · 用量 {rounds} 轮 / {tokens} token", {
      maxRounds: String(num(budget.max_rounds)),
      rounds: String(num(usage.rounds)),
      tokens: String(num(usage.total_tokens)),
    })) + '</div>');
    if (item.summary) {
      out.push('<div class="hint">' + h(t("摘要：{summary}", { summary: String(item.summary) })) + '</div>');
    }
    if (item.result_ref) {
      out.push('<div class="hint">' + h(t("结果：{ref}", { ref: String(item.result_ref) })) + '</div>');
    }
    if (item.error) {
      out.push('<div class="orch-error">' + h(t("错误：{msg}", { msg: String(item.error) })) + '</div>');
    }
    var own = approvalsFor(approvals, id);
    own.forEach(function (entry) { out.push(approvalHtml(entry)); });
    (childrenOf[id] || []).forEach(function (child) {
      out.push(workerNodeHtml(child, childrenOf, approvals, seen));
    });
    out.push('</div>');
    return out.join("");
  }

  function workersHtml(run) {
    var workers = run && Array.isArray(run.workers) ? run.workers : [];
    var approvals = run && Array.isArray(run.approvals) ? run.approvals : [];
    var out = ['<div class="orch-block"><div class="orch-block-title">' + h(t("worker 层级")) +
      ' · ' + h(t("审批归属")) + '</div>'];
    if (!workers.length) {
      out.push('<div class="hint">' + h(t("无 worker")) + '</div>');
    } else {
      var byId = {};
      workers.forEach(function (worker) {
        if (worker && worker.id) byId[String(worker.id)] = worker;
      });
      var childrenOf = {};
      var roots = [];
      workers.forEach(function (worker) {
        if (!worker) return;
        var parentId = String(worker.parent_id || "root");
        if (parentId === "root" || !byId[parentId]) roots.push(worker);
        else {
          if (!childrenOf[parentId]) childrenOf[parentId] = [];
          childrenOf[parentId].push(worker);
        }
      });
      var seen = {};
      roots.forEach(function (worker) {
        out.push(workerNodeHtml(worker, childrenOf, approvals, seen));
      });
    }
    var rootApprovals = approvalsFor(approvals, "root");
    rootApprovals.forEach(function (entry) { out.push(approvalHtml(entry)); });
    var known = {};
    workers.forEach(function (worker) { if (worker && worker.id) known[String(worker.id)] = true; });
    approvals.forEach(function (entry) {
      var agent = String((entry && entry.agent) || "root");
      if (agent === "root" || known[agent]) return;
      out.push(approvalHtml(entry));
    });
    out.push('</div>');
    return out.join("");
  }

  function runActionsHtml(run) {
    if (canResume(run) || canAbandon(run)) {
      var out = ['<div class="rowline orch-actions">'];
      if (canResume(run)) {
        out.push('<button class="btn" type="button" data-orch-action="resume" data-orch-conv="' +
          h(run.conv || "") + '" data-orch-turn="' + h(run.turn_id || "") + '">' +
          h(t("继续剩余步骤…")) + '</button>');
      }
      if (canAbandon(run)) {
        out.push('<button class="btn" type="button" data-orch-action="abandon" data-orch-conv="' +
          h(run.conv || "") + '" data-orch-turn="' + h(run.turn_id || "") + '">' +
          h(t("放弃续跑…")) + '</button>');
      }
      out.push('</div>');
      var status = String((run && run.status) || "").toLowerCase();
      if (!canResume(run) && run && run.strategy === "plan_execute" && run.plan
          && RESUME_INTERRUPTED[status]
          && String(run.plan.status || "").toLowerCase() !== "cancelled") {
        if (budgetExhausted(run)) {
          out.push('<div class="hint">' + h(t("预算已耗尽，不能续跑")) + '</div>');
        } else {
          out.push('<div class="hint">' + h(t("无剩余步骤")) + '</div>');
        }
      }
      return out.join("");
    }
    if (run && run.abandoned) return '<div class="hint">' + h(t("已放弃续跑")) + '</div>';
    if (run && run.resumed_by) {
      return '<div class="hint">' + h(t("已续跑（续跑回合 {turn}）", { turn: String(run.resumed_by) })) + '</div>';
    }
    return "";
  }

  function runHtml(run, open) {
    var item = run && typeof run === "object" ? run : {};
    var out = [];
    out.push('<details class="orch-detail-run" data-orch-turn="' + h(item.turn_id || "") + '"' +
      (open ? " open" : "") + '><summary>');
    out.push('<b>' + h(item.turn_id || "—") + '</b> · ' +
      h(t("状态：{status}", { status: textOf(RUN_STATUS_TEXT, item.status) })) + ' · ' +
      h(t("策略：{label}", { label: strategyLabel(item.strategy) })) + ' · ' +
      h(String(item.conv || "—")) + '</summary>');
    out.push('<div class="orch-run">');
    if (item.parent_turn_id) {
      out.push('<div class="hint">' + h(t("续跑自回合 {turn}", { turn: String(item.parent_turn_id) })) + '</div>');
    }
    var info = item.resume_info && typeof item.resume_info === "object" ? item.resume_info : {};
    if (Array.isArray(info.remaining) && info.remaining.length) {
      out.push('<div class="hint">' + h(t("剩余步骤：{steps}", { steps: info.remaining.join("、") })) + '</div>');
    }
    if (Array.isArray(info.repaired_calls) && info.repaired_calls.length) {
      out.push('<div class="hint">' + h(t("已补中断回执：{calls}", { calls: info.repaired_calls.join("、") })) + '</div>');
    }
    if (info.budget_policy === "shared_parent_budget") {
      var parentBudget = info.parent_budget && typeof info.parent_budget === "object" ? info.parent_budget : {};
      var parentUsed = parentBudget.used && typeof parentBudget.used === "object" ? parentBudget.used : {};
      out.push('<div class="hint">' + h(t("预算与父运行共享：已计入父运行已用 {rounds} 轮 / {tokens} token", {
        rounds: String(num(parentUsed.rounds)), tokens: String(num(parentUsed.total_tokens)),
      })) + '</div>');
    }
    out.push(runActionsHtml(item));
    out.push(planHtml(item.plan));
    out.push(workersHtml(item));
    out.push(runBudgetHtml(item));
    out.push('</div></details>');
    return out.join("");
  }

  function strategyLabel(strategy) {
    var key = String(strategy || "").trim().toLowerCase();
    if (key === "plan_execute") return t("计划-执行");
    if (key === "manager_worker") return t("多代理协作（实验）");
    return t("线性执行");
  }

  function runBudgetHtml(run) {
    var budget = run && run.budget && typeof run.budget === "object" ? run.budget : {};
    var used = budget.used && typeof budget.used === "object" ? budget.used : {};
    var limits = budget.limits && typeof budget.limits === "object" ? budget.limits : {};
    var usage = run && run.usage && typeof run.usage === "object" ? run.usage : {};
    var out = ['<div class="orch-block"><div class="orch-block-title">' +
      h(t("预算、守卫与终止")) + '</div>'];
    out.push('<div class="hint">' + h(t("轮次 {rounds}/{maxRounds} · 活动 {activeMs}ms/{maxActiveMs}ms · token {tokens}/{maxTokens}", {
      rounds: String(num(used.rounds)), maxRounds: limit(limits.max_rounds),
      activeMs: String(num(used.active_ms)), maxActiveMs: limit(limits.max_active_ms),
      tokens: String(num(used.total_tokens)), maxTokens: limit(limits.max_total_tokens),
    })) + '</div>');
    out.push('<div class="hint">' + h(t("用量：{rounds} 轮 · {total} token", {
      rounds: String(num(usage.rounds)), total: String(num(usage.total_tokens)),
    })) + '</div>');
    if (run && run.termination) {
      var termination = textOf(TERMINATION_TEXT, run.termination);
      var reason = String(run.termination_reason || "");
      out.push('<div class="hint">' + h(reason
        ? t("终止：{termination}（{reason}）", { termination: termination, reason: reason })
        : t("终止：{termination}", { termination: termination })) + '</div>');
    } else {
      out.push('<div class="hint">' + h(t("未终止")) + '</div>');
    }
    if (run && run.fallback_reason) {
      out.push('<div class="orch-error">' + h(t("降级：{reason}", { reason: run.fallback_reason })) + '</div>');
    }
    out.push('<div class="hint">' + h(t("守卫：未关闭调用 {unclosed} · 中断调用 {interrupted}", {
      unclosed: String(Array.isArray(run && run.unclosed_calls) ? run.unclosed_calls.length : 0),
      interrupted: String(Array.isArray(run && run.interrupted_calls) ? run.interrupted_calls.length : 0),
    })) + '</div>');
    out.push('<div class="hint">' + h(t("最近更新 {time}", {
      time: fmtTime(run && run.updated_at),
    })) + '</div>');
    out.push('</div>');
    return out.join("");
  }

  function buildHtml(runs) {
    if (!Array.isArray(runs)) return "";
    if (!runs.length) return '<div class="hint">' + h(t("暂无编排运行可显示。")) + '</div>';
    var out = [];
    var firstResumable = runs.findIndex(function (run) { return canResume(run) || canAbandon(run); });
    if (firstResumable < 0) {
      out.push('<div class="hint">' + h(t("当前没有可续跑或可放弃的运行。")) + '</div>');
    }
    runs.forEach(function (run, index) {
      out.push(runHtml(run, index === firstResumable || (firstResumable < 0 && index === 0)));
    });
    return out.join("");
  }

  function findRun(conv, turn) {
    var data = state && state.data ? state.data.orchestration : null;
    var runs = data && Array.isArray(data.runs) ? data.runs : [];
    return runs.find(function (run) {
      return run && String(run.conv || "") === String(conv || "") &&
        String(run.turn_id || "") === String(turn || "");
    }) || null;
  }

  function runPrompt(run, action) {
    var goal = String((run && run.plan && run.plan.goal) || "—");
    var remaining = remainingOf(run).map(function (step) {
      return String((step && step.id) || "") + " " + String((step && step.title) || "");
    }).join("；") || "—";
    if (action === "resume") {
      return t("从剩余步骤续跑该计划？\n\n回合：{turn}\n目标：{goal}\n剩余步骤：{steps}\n\n续跑会新建一个回合，只执行剩余步骤，不重放已完成步骤，也不会自动执行任何工具；续跑与父运行共享预算，已用预算会继续累加，预算耗尽时不能续跑；审批仍在聊天页逐个确认。", {
        turn: String((run && run.turn_id) || ""), goal: goal, steps: remaining,
      });
    }
    return t("放弃该编排运行？\n\n回合：{turn}\n目标：{goal}\n\n放弃后计划标记为已取消，不能再续跑；不会调用模型或工具。", {
      turn: String((run && run.turn_id) || ""), goal: goal,
    });
  }

  async function act(button, action, conv, turn) {
    var run = findRun(conv, turn);
    if (!run) {
      if (typeof toast === "function") toast(t("操作失败：{msg}", { msg: t("数据缺失或格式异常") }), true);
      return;
    }
    if (typeof confirm !== "function" || !confirm(runPrompt(run, action))) return;
    button.disabled = true;
    try {
      var url = action === "resume" ? "/api/orchestration/resume" : "/api/orchestration/abandon";
      var out = await api(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ conv: conv, turn_id: turn }),
      });
      if (action === "resume") {
        if (typeof toast === "function") {
          toast(t("已启动续跑回合 {turn}，请在聊天页查看进度并处理审批", {
            turn: String((out && out.turn_id) || ""),
          }));
        }
      } else if (typeof toast === "function") {
        toast(t("已放弃该编排运行"));
      }
      if (typeof refresh === "function") await refresh();
    } catch (e) {
      if (typeof toast === "function") {
        toast(t("操作失败：{msg}", { msg: String((e && e.message) || e) }), true);
      }
    } finally {
      button.disabled = false;
    }
  }

  function onClick(event) {
    var target = event && event.target;
    var button = target && typeof target.closest === "function"
      ? target.closest("button[data-orch-action]") : null;
    if (!button || button.disabled) return;
    var action = String(button.getAttribute("data-orch-action") || "");
    if (action !== "resume" && action !== "abandon") return;
    var conv = String(button.getAttribute("data-orch-conv") || "");
    var turn = String(button.getAttribute("data-orch-turn") || "");
    if (!conv || !turn) return;
    void act(button, action, conv, turn);
  }

  function renderOrchestrationDetail(orch) {
    var box = typeof document !== "undefined" ? document.getElementById("orchDetail") : null;
    if (!box) return;
    var errorEl = document.getElementById("orchDetailError");
    var runs = orch && typeof orch === "object" && Array.isArray(orch.runs) ? orch.runs : null;
    if (!runs) {
      if (errorEl) {
        errorEl.hidden = false;
        errorEl.textContent = t("无法读取编排详情：{msg}", { msg: t("数据缺失或格式异常") });
      }
      box.innerHTML = "";
      if (box.dataset) box.dataset.orchDetailSig = "";
      return;
    }
    if (errorEl) {
      errorEl.hidden = true;
      errorEl.textContent = "";
    }
    var lang = window.I18N && typeof window.I18N.getLang === "function" ? window.I18N.getLang() : "";
    var sig = lang + "|" + JSON.stringify(runs);
    if (box.dataset && box.dataset.orchDetailSig === sig) return;
    if (box.dataset) box.dataset.orchDetailSig = sig;
    box.innerHTML = buildHtml(runs);
  }

  var box = typeof document !== "undefined" ? document.getElementById("orchDetail") : null;
  if (box && typeof box.addEventListener === "function") box.addEventListener("click", onClick);

  window.renderOrchestrationDetail = renderOrchestrationDetail;
})();
