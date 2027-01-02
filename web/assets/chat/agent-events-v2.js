(function () {
// agent-events-v2.js —— 事件协议 v2 扩展事件：纯函数映射 + 气泡内动态（渲染动作）。

  const TOOL_STATES = { queued: 1, running: 1, waiting_resource: 1, waiting_approval: 1, waiting_user: 1, cancelled: 1 };
  function num(v) { const n = Number(v); return Number.isFinite(n) && n > 0 ? n : 0; }
  function bucket(state, key) { if (!state[key] || typeof state[key] !== "object") state[key] = {}; return state[key]; }

  // 只处理 v2 扩展事件；其它事件返回 [] 交回 agent-render 的既有分支。
  function planAgentEventV2(ev, st) {
    const state = st || { answer: "", reasoning: "", tools: {} };
    const type = ev && ev.type;
    const data = (ev && ev.data) || {};
    if (type === "tool.state") {
      const cid = String(data.call_id || ""), name = String(data.state || "");
      if (!cid || !TOOL_STATES[name]) return [];
      const call = bucket(state, "tools")[cid] || (state.tools[cid] = { name: "", arguments: {} });
      call.state = name;
      return [{ kind: "toolState", callId: cid, name: call.name || "", state: name, reason: String(data.reason || ""), resource: String(data.resource || ""), position: Math.max(0, Number(data.position) || 0), agentId: data.agent_id || "root" }];
    }
    if (type === "tool.approval") {
      // worker 的待审批也在根回合流里逐个确认；归属 agent 由信封 agent_id 给出。
      const approval = { kind: "approval", callId: String(data.call_id || ""),
        name: String(data.name || ""),
        arguments: data.arguments && typeof data.arguments === "object" ? data.arguments : {},
        ticket: String(data.ticket || ""), reason: String(data.reason || ""),
        risks: Array.isArray(data.risks) ? data.risks.slice() : [],
        expiresIn: Math.max(0, Number(data.expires_in) || 0) };
      if (data.agent_id && data.agent_id !== "root") approval.agentId = String(data.agent_id);
      return [approval];
    }
    if (type === "model.usage") {
      const u = bucket(state, "usage");
      if (u.rounds === undefined) u.prompt = u.completion = u.cached = u.reasoning = u.peakPrompt = u.rounds = 0;
      const p = num(data.prompt_tokens), c = num(data.completion_tokens), k = Math.min(num(data.cached_tokens), p), r = num(data.reasoning_tokens);
      u.prompt += p; u.completion += c; u.cached += k; u.reasoning += r; u.peakPrompt = Math.max(u.peakPrompt, p); u.rounds += 1; u.last = { prompt: p, completion: c, cached: k, reasoning: r };
      return [{ kind: "modelUsage", round: num(data.round) || u.rounds, prompt: p, completion: c, cached: k, reasoning: r, promptMs: num(data.prompt_ms), predictedPerSecond: num(data.predicted_per_second), agentId: data.agent_id || "root", totals: { prompt: u.prompt, completion: u.completion, cached: u.cached, reasoning: u.reasoning, peakPrompt: u.peakPrompt, rounds: u.rounds } }];
    }
    if (type === "budget.updated") {
      return [{ kind: "notice", stop: false, text: String(data.text || data.reason || "") }];
    }
    if (type === "resource.queued" || type === "resource.granted") {
      const granted = type === "resource.granted", toolId = String(data.tool_call_id || "");
      const call = state.tools && state.tools[toolId] ? state.tools[toolId] : {};
      const base = { kind: "resource", phase: granted ? "granted" : "queued", requestId: String(data.request_id || ""), resource: String(data.resource || ""), key: String(data.key || ""), toolCallId: toolId, name: call.name || "", agentId: data.agent_id || "root" };
      if (granted) return [Object.assign(base, { waitMs: Math.max(0, Number(data.wait_ms) || 0), lease: String(data.lease || "") })];
      return [Object.assign(base, { reason: String(data.reason || ""), position: Math.max(0, Number(data.position) || 0), priority: Number(data.priority) || 0 })];
    }
    if (type === "plan.created" || type === "plan.updated") {
      const planId = String(data.plan_id || ""), steps = Array.isArray(data.steps) ? data.steps.slice() : [];
      const plans = bucket(state, "plans");
      plans[planId] = { planId: planId, revision: Math.max(1, Number(data.revision) || 1), goal: String(data.goal || ""), status: String(data.status || ""), steps: steps };
      return [{ kind: "plan", phase: type === "plan.created" ? "created" : "updated", planId: planId, revision: plans[planId].revision, goal: plans[planId].goal, status: plans[planId].status, steps: steps, reason: String(data.reason || ""), agentId: data.agent_id || "root" }];
    }
    if (type === "plan.step_updated") {
      const planId = String(data.plan_id || ""), stepId = String(data.step_id || ""), status = String(data.status || "pending");
      const plan = bucket(state, "plans")[planId], step = plan && Array.isArray(plan.steps) ? plan.steps.find((x) => x && String(x.id) === stepId) : null;
      if (step) step.status = status;
      return [{ kind: "plan", phase: "step", planId: planId, stepId: stepId, status: status, revision: Math.max(0, Number(data.revision) || 0), note: String(data.note || ""), title: step ? String(step.title || "") : "", agentId: data.agent_id || "root" }];
    }
    if (type === "agent.spawned" || type === "agent.state" || type === "agent.finished") {
      const agent = String(data.agent || ""), agents = bucket(state, "agents"), old = agents[agent] || {};
      const base = { kind: "agent", agent: agent, ownerAgent: data.agent_id || "root" };
      if (type === "agent.spawned") {
        const rec = { agent: agent, parent: String(data.parent || "root"), role: String(data.role || ""), task: String(data.task || ""), model: String(data.model || ""), tools: Array.isArray(data.tools) ? data.tools.slice() : [], state: "queued" };
        agents[agent] = rec;
        return [Object.assign(base, { phase: "spawned", parent: rec.parent, role: rec.role, task: rec.task, model: rec.model, tools: rec.tools })];
      }
      const stName = String(data.state || (type === "agent.finished" ? "done" : (old.state || "")));
      old.state = stName;
      if (type === "agent.state") return [Object.assign(base, { phase: "state", state: stName, step: String(data.step || ""), budget: data.budget && typeof data.budget === "object" ? data.budget : null })];
      return [Object.assign(base, { phase: "finished", state: stName, summary: String(data.summary || ""), error: String(data.error || ""), resultRef: String(data.result_ref || ""), usage: data.usage && typeof data.usage === "object" ? data.usage : null })];
    }
    return [];
  }

  function agentEventNotice(action) {
    if (!action || !action.kind) return "";
    if (action.kind === "resource") {
      const parts = [];
      if (action.resource) parts.push(action.resource + (action.key ? "/" + action.key : ""));
      if (action.position > 0) parts.push("#" + action.position);
      const owner = action.name || action.toolCallId || "";
      if (owner) parts.push(owner);
      if (action.agentId && action.agentId !== "root") parts.push("@" + action.agentId);
      if (action.phase === "granted") {
        if (action.waitMs > 0) parts.push(action.waitMs + " ms");
        return I18N.t("获得资源：{detail}", { detail: parts.join(" · ") || "—" });
      }
      return I18N.t("等待资源：{detail}", { detail: parts.join(" · ") || "—" });
    }
    if (action.kind === "plan") {
      const suffix = action.agentId && action.agentId !== "root" ? " · @" + action.agentId : "";
      if (action.phase === "step") {
        const parts = [];
        const step = action.title || action.stepId || "";
        if (step) parts.push(step);
        if (action.status) parts.push(String(action.status));
        if (action.note) parts.push(String(action.note));
        return I18N.t("计划步骤：{detail}", { detail: parts.join(" · ") || "—" }) + suffix;
      }
      const goal = action.goal || action.planId || "—";
      return I18N.t("计划：{goal}（{n} 步）", { goal: goal, n: Array.isArray(action.steps) ? action.steps.length : 0 }) + suffix;
    }
    if (action.kind === "agent") {
      const parts = [];
      if (action.agent) parts.push(String(action.agent));
      if (action.role) parts.push(String(action.role));
      if (action.phase === "spawned") parts.push(I18N.t("已启动"));
      else if (action.state) parts.push(String(action.state));
      if (action.phase === "finished") {
        if (action.error) parts.push(String(action.error).slice(0, 160));
        else if (action.summary) parts.push(String(action.summary).slice(0, 120));
      }
      if (action.step) parts.push(String(action.step));
      if (action.parent && action.parent !== "root") parts.push(String(action.parent));
      return I18N.t("子代理：{detail}", { detail: parts.join(" · ") || "—" });
    }
    return "";
  }

  function appendAgentEvents(bubble, entries) {
    if (!bubble || !Array.isArray(entries) || !entries.length) return;
    const det = document.createElement("details");
    det.className = "turn-events";
    det.open = true;
    const sum = document.createElement("summary");
    sum.textContent = I18N.t("执行动态（{n}）", { n: entries.length });
    det.appendChild(sum);
    for (const entry of entries) {
      if (!entry || !entry.text) continue;
      const line = document.createElement("div");
      line.className = "turn-event" + (entry.agent && entry.agent !== "root" ? " child" : "");
      if (entry.agent) line.dataset.agent = String(entry.agent);
      line.textContent = String(entry.text);
      det.appendChild(line);
    }
    if (det.children.length > 1) bubble.appendChild(det);
  }

  function applyAgentEventAction(action, bubble, eventLog) {
    if (!action) return false;
    if (action.kind === "modelUsage") return true;
    if (action.kind === "toolState") {
      if (typeof window.setTurnPending === "function" && bubble) {
        const nm = action.name || "—";
        if (action.state === "running") window.setTurnPending(bubble, "tool", nm);
        else if (action.state === "waiting_resource") window.setTurnPending(bubble, "toolWaitingResource", nm + (action.resource ? " · " + action.resource : ""));
        else if (action.state === "waiting_approval") window.setTurnPending(bubble, "toolWaitingApproval", nm);
        else if (action.state === "waiting_user") window.setTurnPending(bubble, "toolWaitingUser", nm);
        else if (action.state === "queued") window.setTurnPending(bubble, "toolQueued", nm);
        else if (action.state === "cancelled") window.setTurnPending(bubble, "toolCancelled", nm);
      }
      return true;
    }
    if (action.kind === "plan" || action.kind === "agent" || action.kind === "resource") {
      const text = agentEventNotice(action);
      if (text && Array.isArray(eventLog)) eventLog.push({ agent: action.kind === "agent" ? (action.agent || action.ownerAgent || "") : (action.agentId || ""), text: text });
      return true;
    }
    return false;
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.planAgentEventV2 = planAgentEventV2;
  window.agentEventNotice = agentEventNotice;
  window.appendAgentEvents = appendAgentEvents;
  window.applyAgentEventAction = applyAgentEventAction;
})();
