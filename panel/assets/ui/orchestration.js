// orchestration.js —— 控制台「Agent 编排」模型卡策略与只读状态区
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
// 策略保存在模型卡（POST /api/trust 的 orchestration 字段），运行摘要来自 /api/state.orchestration。

  const ORCH_STRATEGY_META = {
    linear: {
      label: "线性执行",
      desc: "默认：沿用现有工具循环，不建计划，也不派发 worker。",
    },
    plan_execute: {
      label: "计划-执行",
      desc: "先规划再执行：回合开始做一次 JSON 规划，失败会降级为线性；步骤、状态与证据显示在下方状态区。",
    },
    manager_worker: {
      label: "多代理协作（实验）",
      desc: "实验：主代理派发只读、单层 worker，默认串行、最多 4 个；与父回合共享预算和账本，worker 不能写文件或执行命令。",
    },
  };
  const ORCH_RUN_STATUS_TEXT = {
    idle: "空闲",
    model_round: "执行中",
    tool_batch: "执行中",
    planning: "规划中",
    plan_ready: "计划就绪",
    executing: "执行中",
    verifying: "执行中",
    dispatching: "执行中",
    workers_running: "运行中",
    collecting: "执行中",
    reviewing: "执行中",
    replanning: "规划中",
    finalizing: "执行中",
    done: "完成",
    failed: "失败",
    cancelled: "已取消",
    interrupted: "已中断",
  };
  const ORCH_PLAN_STATUS_TEXT = {
    planning: "规划中",
    plan_ready: "计划就绪",
    executing: "执行中",
    verifying: "执行中",
    replanning: "规划中",
    done: "完成",
    failed: "失败",
    cancelled: "已取消",
    interrupted: "已中断",
  };
  const ORCH_STEP_STATUS_TEXT = {
    pending: "待执行",
    running: "运行中",
    done: "完成",
    failed: "失败",
    skipped: "已跳过",
    interrupted: "已中断",
  };
  const ORCH_AGENT_STATUS_TEXT = {
    queued: "待执行",
    running: "运行中",
    done: "完成",
    failed: "失败",
    cancelled: "已取消",
    interrupted: "已中断",
  };
  const ORCH_TERMINATION_TEXT = {
    completed: "完成",
    failed: "失败",
    cancelled: "已取消",
    interrupted: "已中断",
  };
  const ORCH_ACTIVE_RUN_STATUS = { done: true, failed: true, cancelled: true, interrupted: true };
  let orchPendingSave = null;
  let orchSaveError = null;
  let orchSaving = false;

  function orchStrategyKey(value) {
    const key = String(value || "").trim().toLowerCase();
    return ORCH_STRATEGY_META[key] ? key : "linear";
  }

  function orchLabel(value) {
    return T(ORCH_STRATEGY_META[orchStrategyKey(value)].label);
  }

  function orchNum(value) {
    const n = Number(value);
    return Number.isFinite(n) ? Math.max(0, Math.trunc(n)) : 0;
  }

  function orchLimit(value) {
    const n = orchNum(value);
    return n > 0 ? String(n) : "∞";
  }

  function orchText(map, value) {
    const key = String(value || "").trim().toLowerCase();
    const label = key && map ? map[key] : "";
    return label ? T(label) : String(value || "—");
  }

  function orchTrustLevel(m) {
    const raw = String((m && m.trust) || "t2").trim().toLowerCase();
    const base = raw === "custom"
      ? String((m && m.trust_base) || "t2").trim().toLowerCase()
      : raw;
    return /^t[1-4]$/.test(base) ? base : "t2";
  }

  function orchRecommendation(m) {
    const trust = orchTrustLevel(m).toUpperCase();
    if (trust === "T3" || trust === "T4") {
      return T("推荐：当前信任 {trust}，可尝试计划-执行；多代理协作仍为实验，worker 只读、默认串行、共享回合预算。", {
        trust: trust,
      });
    }
    return T("当前信任 {trust} 偏紧，建议保持线性执行；计划-执行通常需要 T3/T4，多代理协作仍为实验。", {
      trust: trust,
    });
  }

  function orchFmtTime(seconds) {
    const n = Number(seconds);
    if (!Number.isFinite(n) || n <= 0) return "—";
    try {
      return new Date(n * 1000).toLocaleString();
    } catch (e) {
      return "—";
    }
  }

  function orchPlanStats(plan) {
    const steps = plan && Array.isArray(plan.steps) ? plan.steps : [];
    let done = 0;
    steps.forEach((step) => {
      const status = String((step && step.status) || "").toLowerCase();
      if (status === "done" || status === "skipped") done++;
    });
    return { done: done, total: steps.length, steps: steps };
  }

  function orchWorkerStats(run) {
    const workers = run && Array.isArray(run.workers) ? run.workers : [];
    const running = workers.filter((worker) => String((worker && worker.status) || "") === "running").length;
    return { running: running, total: workers.length, workers: workers };
  }

  function orchPickRun(runs) {
    const list = Array.isArray(runs) ? runs : [];
    const active = list.find((run) => run && !ORCH_ACTIVE_RUN_STATUS[String(run.status || "").toLowerCase()]);
    return active || list[0] || null;
  }

  function orchSummary(orch, card) {
    const runs = orch && typeof orch === "object" && Array.isArray(orch.runs) ? orch.runs : null;
    if (!runs) {
      return {
        ok: false, run: null, cur: T("状态不可用"), plan: "—", workers: "—",
      };
    }
    const run = orchPickRun(runs);
    if (!run) {
      const policy = orchStrategyKey(card && card.orchestration);
      return {
        ok: true,
        run: null,
        cur: T("策略：{label}", { label: orchLabel(policy) }),
        plan: T("计划：无计划"),
        workers: T("无运行"),
      };
    }
    const plan = run.plan && typeof run.plan === "object" ? run.plan : null;
    const stats = plan ? orchPlanStats(plan) : null;
    const workers = orchWorkerStats(run);
    return {
      ok: true,
      run: run,
      cur: T("策略：{label}", { label: orchLabel(run.strategy) }),
      plan: stats
        ? T("计划：{done}/{total} 步", { done: String(stats.done), total: String(stats.total) })
        : T("计划：无计划"),
      workers: workers.total
        ? T("worker：{running}/{total} 运行", {
            running: String(workers.running), total: String(workers.total),
          })
        : T("无 worker"),
    };
  }

  function renderOrchestration(m) {
    const sel = $("#orchestrationStrategy");
    if (!sel) return;
    const card = m || (typeof trustCard === "function" ? trustCard() : {});
    const role = state && state.selected;
    if (orchPendingSave && orchPendingSave.role !== role) orchPendingSave = null;
    if (orchSaveError && orchSaveError.role !== role) orchSaveError = null;
    const saved = orchStrategyKey(card && card.orchestration);
    const value = orchPendingSave ? orchPendingSave.strategy : saved;
    if (Array.from(sel.options || []).some((option) => option.value === value)) sel.value = value;
    sel.disabled = !!orchSaving;
    const desc = $("#orchestrationDesc");
    if (desc) {
      desc.textContent = T(ORCH_STRATEGY_META[value].desc) + " " + orchRecommendation(card);
    }
    const hint = $("#orchestrationHint");
    if (hint) {
      let text = T("当前卡策略：{label} · 仅新回合生效", { label: orchLabel(saved) });
      if (orchPendingSave) {
        text = T("正在保存：{label}…", { label: orchLabel(value) });
      } else if (orchSaveError && orchSaveError.role === role) {
        text = T("保存失败：{msg}；当前仍为「{label}」", {
          msg: orchSaveError.message, label: orchLabel(saved),
        });
      }
      hint.textContent = text;
      if (hint.classList && typeof hint.classList.toggle === "function") {
        hint.classList.toggle("warn", !!orchPendingSave || !!(orchSaveError && orchSaveError.role === role));
      }
    }
    const mh = $("#mhOrch");
    if (mh) mh.textContent = T("编排：{label}", { label: orchLabel(saved) });
    if (window.TLSelect && typeof window.TLSelect.sync === "function") window.TLSelect.sync(sel);
  }

  function orchSaveFailed(role, value, message) {
    if (orchPendingSave && orchPendingSave.role === role && orchPendingSave.strategy === value) {
      orchPendingSave = null;
    }
    orchSaving = false;
    if (state.selected === role) orchSaveError = { role: role, message: String(message || "") };
    renderOrchestration(trustCard());
    toast(T("保存失败：{msg}", { msg: String(message || "") }), true);
  }

  async function saveOrchestration(next) {
    const card = trustCard();
    if (!card || !card.exists) {
      toast(T("先选一张有模型文件的卡"), true);
      renderOrchestration(card);
      return false;
    }
    if (orchSaving) return false;
    const value = orchStrategyKey(next);
    const role = state.selected;
    const saved = orchStrategyKey(card.orchestration);
    if (value === saved) {
      renderOrchestration(card);
      return true;
    }
    const meta = ORCH_STRATEGY_META[value];
    if (!confirm(T("将编排策略改为「{label}」？\n\n{desc}\n\n切换仅在新回合生效，当前回合不受影响。", {
      label: T(meta.label), desc: T(meta.desc),
    }))) {
      renderOrchestration(card);
      return false;
    }
    orchSaving = true;
    orchPendingSave = { role: role, strategy: value };
    orchSaveError = null;
    renderOrchestration(card);
    try {
      await api("/api/trust", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: role, orchestration: value }),
      });
    } catch (e) {
      orchSaveFailed(role, value, (e && e.message) || e);
      return false;
    }
    if (orchPendingSave && orchPendingSave.role === role && orchPendingSave.strategy === value) {
      orchPendingSave = null;
    }
    orchSaving = false;
    renderOrchestration(trustCard());
    await refresh();
    toast(T("编排策略已保存：{label}（仅新回合生效）", { label: T(meta.label) }));
    return true;
  }

  function orchBuildRunHtml(run) {
    const out = [];
    const strategy = orchStrategyKey(run && run.strategy);
    const workers = orchWorkerStats(run);
    const plan = run && run.plan && typeof run.plan === "object" ? run.plan : null;
    out.push('<div class="orch-run">');
    out.push('<div class="orch-run-head"><b>' + esc(T("最近运行")) + '</b> · '
      + esc(T("状态：{status}", { status: orchText(ORCH_RUN_STATUS_TEXT, run && run.status) })) + ' · '
      + esc(T("策略：{label}", { label: orchLabel(strategy) })) + ' · '
      + esc(String((run && run.conv) || "—")) + ' / '
      + esc(String((run && run.turn_id) || "—")) + '</div>');
    if (plan) {
      const stats = orchPlanStats(plan);
      out.push('<div class="orch-block"><div class="orch-block-title">'
        + esc(T("计划")) + ' · ' + esc(orchText(ORCH_PLAN_STATUS_TEXT, plan.status)) + ' · '
        + esc(T("计划：{done}/{total} 步", {
          done: String(stats.done), total: String(stats.total),
        })) + '</div>');
      if (plan.goal) out.push('<div class="hint">' + esc(T("目标：{goal}", { goal: plan.goal })) + '</div>');
      out.push('<div class="hint">' + esc(T("修订 {revision} · 重规划 {replans}/{maxReplans}", {
        revision: String(orchNum(plan.revision)),
        replans: String(orchNum(plan.replans)),
        maxReplans: String(orchNum(plan.max_replans)),
      })) + '</div>');
      if (!stats.steps.length) out.push('<div class="hint">' + esc(T("无步骤")) + '</div>');
      stats.steps.forEach((step) => {
        const item = step && typeof step === "object" ? step : {};
        out.push('<div class="orch-step">');
        out.push('<div class="orch-step-head"><b>' + esc(String(item.id || "")) + '</b> '
          + esc(String(item.title || "")) + ' <span class="orch-badge">'
          + esc(orchText(ORCH_STEP_STATUS_TEXT, item.status)) + '</span></div>');
        if (item.acceptance) {
          out.push('<div class="hint">' + esc(T("验收：{text}", { text: item.acceptance })) + '</div>');
        }
        if (Array.isArray(item.tools) && item.tools.length) {
          out.push('<div class="hint">' + esc(T("工具：{text}", { text: item.tools.join("、") })) + '</div>');
        }
        const evidence = Array.isArray(item.evidence) ? item.evidence : [];
        if (evidence.length) {
          out.push('<div class="orch-evidence"><span class="hint">' + esc(T("证据：")) + '</span><ul>');
          evidence.forEach((entry) => out.push('<li>' + esc(String(entry)) + '</li>'));
          out.push('</ul></div>');
        } else {
          out.push('<div class="hint">' + esc(T("（无证据）")) + '</div>');
        }
        if (item.error) {
          out.push('<div class="orch-error">' + esc(T("错误：{msg}", { msg: item.error })) + '</div>');
        }
        out.push('</div>');
      });
      out.push('</div>');
    } else {
      out.push('<div class="orch-block"><div class="orch-block-title">' + esc(T("计划"))
        + '</div><div class="hint">' + esc(T("无计划")) + '</div></div>');
    }
    out.push('<div class="orch-block"><div class="orch-block-title">worker');
    if (workers.total) {
      out.push(' · ' + esc(T("worker：{running}/{total} 运行", {
        running: String(workers.running), total: String(workers.total),
      })));
    }
    out.push('</div>');
    if (!workers.total) {
      out.push('<div class="hint">' + esc(T("无 worker")) + '</div>');
    } else {
      workers.workers.forEach((worker) => {
        const node = worker && typeof worker === "object" ? worker : {};
        const budget = node.budget && typeof node.budget === "object" ? node.budget : {};
        const usage = node.usage && typeof node.usage === "object" ? node.usage : {};
        out.push('<div class="orch-step">');
        out.push('<div class="orch-step-head"><b>' + esc(String(node.role || "worker")) + '</b> '
          + esc(String(node.id || "")) + ' <span class="orch-badge">'
          + esc(orchText(ORCH_AGENT_STATUS_TEXT, node.status)) + '</span></div>');
        out.push('<div class="hint">' + esc(T("父：{parent} · 深度 {depth}", {
          parent: String(node.parent_id || "—"), depth: String(orchNum(node.depth)),
        })) + '</div>');
        if (node.task) out.push('<div class="hint">' + esc(T("任务：{task}", { task: node.task })) + '</div>');
        out.push('<div class="hint">' + esc(T("预算 {maxRounds} 轮 · 用量 {rounds} 轮 / {tokens} token", {
          maxRounds: String(orchNum(budget.max_rounds)),
          rounds: String(orchNum(usage.rounds)),
          tokens: String(orchNum(usage.total_tokens)),
        })) + '</div>');
        if (node.summary) {
          out.push('<div class="hint">' + esc(T("摘要：{summary}", { summary: node.summary })) + '</div>');
        }
        if (node.result_ref) {
          out.push('<div class="hint">' + esc(T("结果：{ref}", { ref: node.result_ref })) + '</div>');
        }
        if (node.error) {
          out.push('<div class="orch-error">' + esc(T("错误：{msg}", { msg: node.error })) + '</div>');
        }
        out.push('</div>');
      });
    }
    out.push('</div>');
    const budget = run && run.budget && typeof run.budget === "object" ? run.budget : {};
    const used = budget.used && typeof budget.used === "object" ? budget.used : {};
    const limits = budget.limits && typeof budget.limits === "object" ? budget.limits : {};
    const usage = run && run.usage && typeof run.usage === "object" ? run.usage : {};
    out.push('<div class="orch-block"><div class="orch-block-title">'
      + esc(T("预算、守卫与终止")) + '</div>');
    out.push('<div class="hint">' + esc(T("轮次 {rounds}/{maxRounds} · 活动 {activeMs}ms/{maxActiveMs}ms · token {tokens}/{maxTokens}", {
      rounds: String(orchNum(used.rounds)),
      maxRounds: orchLimit(limits.max_rounds),
      activeMs: String(orchNum(used.active_ms)),
      maxActiveMs: orchLimit(limits.max_active_ms),
      tokens: String(orchNum(used.total_tokens)),
      maxTokens: orchLimit(limits.max_total_tokens),
    })) + '</div>');
    out.push('<div class="hint">' + esc(T("用量：{rounds} 轮 · {total} token", {
      rounds: String(orchNum(usage.rounds)),
      total: String(orchNum(usage.total_tokens)),
    })) + '</div>');
    if (run && run.termination) {
      const termination = orchText(ORCH_TERMINATION_TEXT, run.termination);
      const reason = String(run.termination_reason || "");
      out.push('<div class="hint">' + esc(reason
        ? T("终止：{termination}（{reason}）", { termination: termination, reason: reason })
        : T("终止：{termination}", { termination: termination })) + '</div>');
    } else {
      out.push('<div class="hint">' + esc(T("未终止")) + '</div>');
    }
    if (run && run.fallback_reason) {
      out.push('<div class="orch-error">' + esc(T("降级：{reason}", { reason: run.fallback_reason })) + '</div>');
    }
    out.push('<div class="hint">' + esc(T("守卫：未关闭调用 {unclosed} · 中断调用 {interrupted}", {
      unclosed: String(Array.isArray(run && run.unclosed_calls) ? run.unclosed_calls.length : 0),
      interrupted: String(Array.isArray(run && run.interrupted_calls) ? run.interrupted_calls.length : 0),
    })) + '</div>');
    out.push('</div>');
    out.push('</div>');
    return out.join("");
  }

  function orchBuildStatusHtml(orch, card) {
    const runs = orch && typeof orch === "object" && Array.isArray(orch.runs) ? orch.runs : null;
    if (!runs) {
      return '<div class="hint">' + esc(T("无法读取编排状态：{msg}", {
        msg: T("数据缺失或格式异常"),
      })) + '</div>';
    }
    const run = orchPickRun(runs);
    if (!run) {
      return '<div class="hint">' + esc(T("暂无编排运行；下一回合将使用当前卡策略「{label}」。", {
        label: orchLabel(orchStrategyKey(card && card.orchestration)),
      })) + '</div>';
    }
    return orchBuildRunHtml(run);
  }

  function renderOrchestrationStatus(orch) {
    const curEl = $("#orchCur");
    if (!curEl) return;
    const card = typeof trustCard === "function" ? trustCard() : {};
    const runs = orch && typeof orch === "object" && Array.isArray(orch.runs) ? orch.runs : null;
    if (typeof window.renderOrchestrationDetail === "function") window.renderOrchestrationDetail(orch);
    const summary = orchSummary(orch, card);
    const planEl = $("#orchPlan");
    const workersEl = $("#orchWorkers");
    const errorEl = $("#orchError");
    const runsBox = $("#orchRuns");
    const updatedEl = $("#orchUpdated");
    curEl.textContent = summary.cur;
    if (planEl) planEl.textContent = summary.plan;
    if (workersEl) workersEl.textContent = summary.workers;
    if (!runs) {
      if (errorEl) {
        errorEl.hidden = false;
        errorEl.textContent = T("无法读取编排状态：{msg}", { msg: T("数据缺失或格式异常") });
      }
      if (updatedEl) updatedEl.textContent = "—";
      if (runsBox) {
        runsBox.innerHTML = "";
        if (runsBox.dataset) runsBox.dataset.orchSig = "";
      }
      return;
    }
    if (errorEl) {
      errorEl.hidden = true;
      errorEl.textContent = "";
    }
    const run = summary.run || null;
    if (updatedEl) {
      updatedEl.textContent = run
        ? T("共 {n} 条运行记录 · 最近更新 {time}", {
            n: String(runs.length), time: orchFmtTime(run.updated_at),
          })
        : "—";
    }
    if (!runsBox) return;
    const lang = window.I18N && typeof window.I18N.getLang === "function" ? window.I18N.getLang() : "";
    const sig = lang + "|" + String((card && card.orchestration) || "") + "|" + JSON.stringify(runs);
    if (runsBox.dataset && runsBox.dataset.orchSig === sig) return;
    if (runsBox.dataset) runsBox.dataset.orchSig = sig;
    runsBox.innerHTML = orchBuildStatusHtml(orch, card);
  }

  const orchStrategySelect = $("#orchestrationStrategy");
  if (orchStrategySelect) {
    orchStrategySelect.addEventListener("change", () => {
      if (orchSaving) return;
      saveOrchestration(orchStrategySelect.value);
    });
    if (window.TLSelect && typeof window.TLSelect.enhance === "function") {
      window.TLSelect.enhance(orchStrategySelect);
    }
  }
