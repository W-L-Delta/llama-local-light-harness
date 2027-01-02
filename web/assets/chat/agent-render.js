(function () {

  const sendingConvs = new Set();   // 启动中的会话（上传附件/登记流之前）：防双击并发两轮

  function planAgentEvent(ev, st) {
    const state = st || { answer: "", reasoning: "", tools: {} };
    const type = ev && ev.type;
    const data = (ev && ev.data) || {};
    if (typeof window.planAgentEventV2 === "function") {
      const v2 = window.planAgentEventV2(ev, state);
      if (v2 && v2.length) return v2;
    }
    if (type === "message.delta") {
      const text = String(data.text || "");
      if (!text) return [];
      if (data.channel === "reasoning") {
        state.reasoning += text;
        return [{ kind: "reasoning", text: text }];
      }
      state.answer += text;
      return [{ kind: "content", text: text }];
    }
    if (type === "prompt.progress") {
      return [{
        kind: "prefill", total: Number(data.total) || 0, cache: Number(data.cache) || 0,
        processed: Number(data.processed) || 0, timeMs: Number(data.time_ms) || 0,
      }];
    }
    if (type === "tool.call") {
      state.tools[data.call_id] = { name: data.name, arguments: data.arguments || {} };
      return [{ kind: "toolCall", callId: data.call_id, name: data.name }];
    }
    if (type === "tool.ask") {
      return [{
        kind: "ask", callId: data.call_id, question: String(data.question || ""),
        options: Array.isArray(data.options) ? data.options : [],
        ticket: data.ticket || "", expiresIn: Number(data.expires_in) || 0,
      }];
    }
    if (type === "tool.result") {
      const call = state.tools[data.call_id] || {};
      return [{
        kind: "toolResult", callId: data.call_id, name: call.name || "",
        arguments: call.arguments || {},
        ok: !!data.ok, output: String(data.output || ""), truncated: !!data.truncated,
      }];
    }
    if (type === "tool.approval") {
      const approvalAction = {
        kind: "approval", callId: data.call_id, name: data.name,
        arguments: data.arguments || {}, ticket: data.ticket || "",
        reason: data.reason || "", risks: data.risks || [],
        expiresIn: Number(data.expires_in) || 0,
      };
      if (data.agent_id && data.agent_id !== "root") approvalAction.agentId = String(data.agent_id);
      return [approvalAction];
    }
    if (type === "usage") {
      return [{ kind: "usage", prompt: Number(data.prompt_tokens) || 0,
                completion: Number(data.completion_tokens) || 0 }];
    }
    if (type === "error") {
      return [{ kind: "error", code: data.code || "", message: data.message || "",
                errorId: data.error_id || "" }];
    }
    if (type === "guard.warning" || type === "guard.stop" || type === "budget.exhausted") {
      return [{ kind: "notice", stop: type === "guard.stop" || type === "budget.exhausted",
                text: String(data.text || data.reason || "") }];
    }
    if (type === "turn.finished") {
      const out = { kind: "finished", finishReason: data.finish_reason || "stop",
                    message: data.message || {} };
      if (data.usage) out.usage = data.usage;
      if (data.usage_total) out.usageTotal = data.usage_total;
      if (data.terminated_by) out.terminatedBy = data.terminated_by;
      if (data.guard) out.guard = data.guard;
      if (data.budget) out.budget = data.budget;
      return [out];
    }
    return [];
  }

  function el(id) {
    if (typeof $ === "function") return $(id);
    return document.getElementById(id);
  }

  function appendStreamChunk(span, text) {
    if (!text) return;
    const chunk = document.createElement("span");
    chunk.className = "stream-chunk";
    chunk.textContent = text;
    span.appendChild(chunk);
  }

  function t(key) {
    try {
      if (window.I18N && typeof window.I18N.t === "function") return window.I18N.t(key);
      if (typeof I18N !== "undefined" && I18N && typeof I18N.t === "function") return I18N.t(key);
    } catch (e) { /* 没有词表就用原文 */ }
    return key;
  }

  async function handleAgentApproval(action) {
    let allow = false;
    let remember = false;
    try {
      if (typeof window.approveTool === "function") {
        const ans = await window.approveTool(action.name, action.arguments || {}, action);
        allow = !!(ans && ans.ok);
        remember = !!(ans && ans.remember);
      }
    } catch (e) {
      allow = false;
    }
    try {
      if (typeof window.apiPost === "function" && action.ticket) {
        await window.apiPost("/api/tools/confirm/decide",
          { ticket: action.ticket, allow: allow, remember: remember });
      }
    } catch (e) { /* 决定没送到：服务端会等到超时并拒绝，不会放行 */ }
    return allow;
  }

  async function uploadPendingImages(atts) {
    const ids = [];
    for (const att of atts) {
      if (!att || att.kind !== "image") continue;
      const got = await window.apiPost("/api/agent/upload", { name: att.name, data: att.url });
      if (!got || !got.id) throw new Error(t("上传附件失败"));
      ids.push(got.id);
    }
    return ids;
  }

  async function agentSend(opts) {
    const o = opts || {};
    const attached = o.attach && typeof o.attach === "object" ? o.attach : null;
    const regen = !!o.regen || !!attached;        // 重新生成 / 刷新后重连：提问已在会话里
    if (!window.modelId && attached && attached.model) window.modelId = attached.model;
    if (!window.modelId) {
      try {
        if (typeof window.connect === "function") await window.connect();
      } catch (e) { /* 连不上就交给下面的判断 */ }
      if (!window.modelId) {
        if (typeof window.toast === "function") window.toast(t("模型还没连上，稍后再试"));
        return false;
      }
    }
    const convRef = window.conv();
    if (!convRef) return false;
    const gate = attached
      ? { ok: true, model: attached.model || convRef.model || window.modelId || "" }
      : ((typeof window.canStartTurn === "function")
        ? window.canStartTurn(convRef.id)
        : { ok: !window.busy, model: convRef.model || window.modelId || "" });
    if (!gate.ok) return false;
    const turnModel = String(gate.model || convRef.model || window.modelId || "");
    if (!convRef.model && turnModel) convRef.model = turnModel;
    const fromQueue = !!o.fromQueue;
    const text = regen ? "" : String((fromQueue ? o.text : (el("input") && el("input").value.trim())) || "");
    const atts = regen ? [] : (fromQueue ? [] : ((window.pendingAtts || []).slice()));
    const textFiles = atts.filter((a) => a && a.kind === "text")
      .map((a) => ({ name: a.name, text: a.text }));
    if (!regen && !text && !atts.length) return false;
    if (o.convId && String(convRef.id) !== String(o.convId)) return false;

    const sendKey = String(convRef.id);
    if (sendingConvs.has(sendKey)) return false;
    sendingConvs.add(sendKey);
    let attachmentIds = [];
    if (atts.length) {
      try {
        attachmentIds = await uploadPendingImages(atts);
      } catch (err) {
        sendingConvs.delete(sendKey);
        if (typeof window.toast === "function") window.toast(t("附件上传失败：") + (err.message || err));
        return false;                            // 不动输入框与待发附件，让操作者重试
      }
    }

    const myCtrl = new AbortController();
    const stream = typeof window.registerStream === "function"
      ? window.registerStream(convRef.id, { convId: convRef.id, model: turnModel, ctrl: myCtrl, follow: true })
      : null;
    sendingConvs.delete(sendKey);
    if (!stream) return false;

    if (!fromQueue && !regen) {
      const input = el("input");
      const untouched = input && input.value.trim() === text;
      if (untouched) {
        input.value = "";
        if (typeof window.autoGrow === "function") window.autoGrow();
        convRef.draft = "";
      }
      if (input) input.focus();
    }
    if (!regen) {
      if (typeof window.autoTitle === "function") {
        window.autoTitle(convRef, text || (textFiles[0] && textFiles[0].name) || t("图片"));
      }
      const imageUrls = atts.filter((a) => a && a.kind === "image").map((a) => a.url);
      const fileMeta = textFiles.length
        ? textFiles.map((f) => ({ name: f.name, chars: (f.text || "").length })) : null;
      if (typeof window.addRow === "function") {
        window.addRow("user", text, imageUrls.length ? imageUrls : null, fileMeta, null, "");
      }
      if (atts.length) {
        window.pendingAtts = [];
        if (typeof window.renderAttach === "function") window.renderAttach();
      }
    }
    if (typeof window.scrollBottom === "function") window.scrollBottom();
    let bubble = window.addRow("assistant", "", null, null, null, turnModel);
    if (typeof window.setTurnPending === "function") window.setTurnPending(bubble, "prepare");
    let roundAnswer = "", roundReasoning = "";

    const st = { answer: "", reasoning: "", tools: {} };
    let serverMeta = null;   // 服务端 meta（含 tok/s）
    let rolledBack = false;  // 服务端已回滚提问
    let startedSeen = false; // 是否已收到 turn.started
    let think = null, thinkBody = null;
    let thinkText = null, answerSpan = null;
    let scrollFrame = 0;
    let roundDone = false;   // tool.result 后换气泡
    const liveStream = !(window.state && window.state.settings
      && window.state.settings.stream === false);

    const scheduleScroll = () => {
      if (typeof window.scrollStream !== "function" || scrollFrame) return;
      const raf = (typeof window.requestAnimationFrame === "function")
        ? window.requestAnimationFrame.bind(window)
        : (fn) => setTimeout(fn, 16);
      scrollFrame = raf(() => {
        scrollFrame = 0;
        if (typeof window.scrollStream === "function") window.scrollStream(convRef.id);
      });
    };
    const ensureThink = () => {
      if (think) return;
      const det = document.createElement("details");
      det.className = "think";
      det.innerHTML = "<summary>" + window.esc(t("思考中…")) + "</summary><div class=\"body\"></div>";
      if (answerSpan && answerSpan.parentNode === bubble) bubble.insertBefore(det, answerSpan);
      else bubble.appendChild(det);
      think = det;
      thinkBody = det.querySelector(".body");
      thinkText = document.createTextNode("");
      if (thinkBody) thinkBody.appendChild(thinkText);
    };
    const ensureAnswer = () => {
      if (answerSpan) return;
      answerSpan = document.createElement("span");
      answerSpan.className = "stream-raw";
      bubble.appendChild(answerSpan);
    };
    const appendLive = (kind, text) => {
      if (!liveStream) return;
      if (kind === "reasoning") {
        ensureThink();
        if (thinkText) thinkText.appendData(text);
      } else {
        ensureAnswer();
        if (answerSpan) appendStreamChunk(answerSpan, text);
      }
      scheduleScroll();
    };
    const finalizeRound = () => {
      if (!roundAnswer && !roundReasoning) return;
      const target = bubble;
      const answer = roundAnswer, reasoning = roundReasoning;
      const text = typeof window.sanitizeAnswer === "function"
        ? window.sanitizeAnswer(answer) : answer;
      const selRoot = (target.closest && target.closest("#thread")) || target;
      const apply = () => {
        const keepSel = typeof window.captureSelection === "function"
          ? window.captureSelection(selRoot) : null;
        target.innerHTML = (reasoning && typeof window.buildThink === "function"
          ? window.buildThink(reasoning) : "")
          + (typeof window.md === "function" ? window.md(text) : "");
        if (typeof window.enhanceCode === "function") window.enhanceCode(target);
        if (keepSel && typeof window.restoreSelection === "function") {
          window.restoreSelection(selRoot, keepSel);
        }
      };
      if (typeof window.deferSelectionAction === "function"
          && typeof window.selectionTouches === "function"
          && window.selectionTouches(target)) {
        window.deferSelectionAction(target, apply);
        return;
      }
      apply();
      think = null; thinkBody = null; thinkText = null;
      answerSpan = null;
    };
    const startRound = () => {
      if (!roundAnswer && !roundReasoning) {
        const row = bubble.closest ? bubble.closest(".row") : null;
        if (row) row.remove();
      } else {
        finalizeRound();
      }
      bubble = window.addRow("assistant", "", null, null, null, turnModel);
      roundAnswer = ""; roundReasoning = "";
      roundDone = false; think = null; thinkBody = null;
      thinkText = null; answerSpan = null;
    };

    let usage = null, failure = "", finishReason = "stop", notices = [], eventLog = [];
    let wasFollowing = true;
    try {
      await window.streamAgentTurn({
        conv: convRef.id,
        prompt: text,
        regen: regen && !attached,
        attach: attached ? (attached.turnId || attached.turn_id || "") : "",
        since: Number(o.since) || 0,
        sinceSeq: Number(o.sinceSeq || (attached && attached.sinceSeq)) || 0,
        follow: true,
        attachments: attachmentIds,
        files: textFiles,
        signal: myCtrl.signal,
        onEvent: (ev) => {
          const seq = Number((ev && ev.seq) || (ev && ev.data && ev.data.seq)) || 0;
          if (seq > 0) {
            if (stream) stream.sinceSeq = seq;
            if (attached) attached.sinceSeq = seq;
          }
          if (ev.type === "turn.started") {
            startedSeen = true;
            if (stream) stream.turnId = (ev.data && ev.data.turn_id) || "";
            if (typeof window.setTurnPending === "function") window.setTurnPending(bubble, "context");
          }
          for (const action of planAgentEvent(ev, st)) {
            if (action.kind === "prefill") {
              if (typeof window.setTurnPending === "function") {
                window.setTurnPending(bubble, "context", null, action);
              }
            } else if (action.kind === "content" || action.kind === "reasoning") {
              if (roundDone) startRound();
              if (typeof window.clearTurnPending === "function") window.clearTurnPending(bubble);
              if (action.kind === "reasoning") {
                roundReasoning += action.text;
                appendLive("reasoning", action.text);
              } else {
                roundAnswer += action.text;
                appendLive("content", action.text);
              }
              if (!liveStream && typeof window.setTurnPending === "function") window.setTurnPending(bubble, "generating");
            } else if (action.kind === "toolCall") {
              if (typeof window.setTurnPending === "function") window.setTurnPending(bubble, "tool", action.name);
            } else if (action.kind === "ask") {
              if (typeof window.clearTurnPending === "function") window.clearTurnPending(bubble);
              if (typeof window.showAskQuestion === "function") {
                window.showAskQuestion(bubble, action);
              }
              if (typeof window.scrollStream === "function") window.scrollStream(convRef.id);
            } else if (action.kind === "toolResult") {
              const tc = {
                id: action.callId,
                function: { name: action.name, arguments: JSON.stringify(action.arguments || {}) },
              };
              if (action.name === "ask_user" && typeof window.settleAskUser === "function"
                  && window.settleAskUser(bubble, action)) {
              } else if (typeof window.renderTrace === "function") window.renderTrace(bubble, tc, action.output);
              const made = typeof window.createdPath === "function"
                ? window.createdPath(tc, action.output) : "";
              if (made && typeof window.renderFilePill === "function") {
                const row = bubble.closest ? bubble.closest(".row") : null;
                window.renderFilePill(row && row.parentNode ? row.parentNode : document.getElementById("thread"), {
                  path: made, name: made.replace(/\\/g, "/").split("/").pop(),
                });
              }
              roundDone = true;
              if (typeof window.setTurnPending === "function") window.setTurnPending(bubble, "continue");
              if (typeof window.scrollStream === "function") window.scrollStream(convRef.id);
            } else if (action.kind === "approval") {
              if (action.agentId && action.agentId !== "root" && Array.isArray(eventLog)) {
                eventLog.push({ agent: action.agentId, text: t("等待审批：{name}…").replace("{name}", String(action.name || "—") + " · @" + action.agentId) });
              }
              void handleAgentApproval(action);
            } else if (action.kind === "usage") {
              usage = { p: action.prompt, c: action.completion, t: action.prompt + action.completion };
            } else if (action.kind === "notice") {
              if (action.text && notices.indexOf(action.text) < 0) notices.push(action.text);
            } else if (action.kind === "error") {
              failure = action.message || action.code;
            } else if (action.kind === "finished") {
              finishReason = action.finishReason;
              if (action.message && action.message.meta) serverMeta = action.message.meta;
              if (action.usageTotal) serverMeta = Object.assign({}, serverMeta || {}, { usage_total: (serverMeta && serverMeta.usage_total) || action.usageTotal });
              if (action.terminatedBy) serverMeta = Object.assign({}, serverMeta || {}, { terminated_by: (serverMeta && serverMeta.terminated_by) || action.terminatedBy });
              if (action.message && action.message.rolled_back) rolledBack = true;
              if (action.finishReason === "error") failure = action.message.failure || failure;
            } else if (typeof window.applyAgentEventAction === "function") {
              window.applyAgentEventAction(action, bubble, eventLog);
            }
          }
        },
      });
    } catch (err) {
      if (err && err.name === "AbortError") finishReason = "abort";
      else { finishReason = "error"; failure = String((err && err.message) || err); }
    } finally {
      const cur = typeof window.streamForConv === "function"
        ? window.streamForConv(convRef.id) : null;
      wasFollowing = !cur || cur.follow !== false;
    }

    const releaseStream = () => {
      if (typeof window.unregisterStream !== "function") return;
      const cur = typeof window.streamForConv === "function"
        ? window.streamForConv(convRef.id) : null;
      if (cur && cur.ctrl === myCtrl) window.unregisterStream(convRef.id, myCtrl);
    };

    const preStartFail = finishReason === "error" && !startedSeen;
    if ((rolledBack || preStartFail) && !regen && !fromQueue) {
      const input = el("input");
      if (input && !input.value.trim()) {
        input.value = text;
        if (typeof window.autoGrow === "function") window.autoGrow();
        convRef.draft = text;
      }
      if (atts.length && !(window.pendingAtts && window.pendingAtts.length)) {
        window.pendingAtts = atts.slice();
        if (typeof window.renderAttach === "function") window.renderAttach();
      }
    }

    if (typeof window.clearTurnPending === "function") window.clearTurnPending(bubble);
    // ---- 流式结束：整段重绘 ----
    const lastRoundHadText = !!(roundAnswer || roundReasoning);
    if (lastRoundHadText) {
      finalizeRound();
    } else if (!roundDone && finishReason !== "abort" && finishReason !== "error") {
      bubble.innerHTML = '<span style="color:var(--dim2)">'
        + window.esc(t("（空回复，可能是 max_tokens 太小被思考吃光）")) + "</span>";
    }
    if (finishReason === "length" && lastRoundHadText) {
      const warn = document.createElement("div");
      warn.style.cssText = "color:var(--amber);font-size:11.5px;margin-top:8px";
      warn.textContent = t("⚠ 达到 max_tokens 上限被截断（当前 {n}），可点输入区的单轮上限按钮调大")
        .replace("{n}", String(typeof window.maxtokFor === "function" ? window.maxtokFor(turnModel) : ""));
      bubble.appendChild(warn);
    }
    for (const note of notices) {
      const box = document.createElement("div");
      box.className = "turn-notice";
      box.textContent = String(note || "");
      bubble.appendChild(box);
    }
    if (typeof window.appendAgentEvents === "function") window.appendAgentEvents(bubble, eventLog);

    const pTok = usage ? usage.p : 0, cTok = usage ? usage.c : 0;
    const acc = st.usage && st.usage.rounds > 0 ? st.usage : null;
    const meta = Object.assign({}, serverMeta || { p: pTok, c: cTok, t: pTok + cTok, ms: 0, spd: 0, ttft: 0, at: Date.now() });
    if (acc && !meta.usage_total) meta.usage_total = { prompt_tokens: acc.prompt, completion_tokens: acc.completion, total_tokens: acc.prompt + acc.completion, cached_tokens: acc.cached, reasoning_tokens: acc.reasoning, peak_prompt_tokens: acc.peakPrompt, rounds: acc.rounds };
    const liveMeta = finishReason !== "abort" && finishReason !== "error";
    if (typeof window.appendMsgMeta === "function") {
      window.appendMsgMeta(bubble, meta, roundAnswer, liveMeta, liveMeta);
    }
    if (failure && finishReason === "error" && typeof window.toast === "function") {
      window.toast(t("请求失败：") + failure);
    }
    const scrollBox = $("chatScroll");
    const prevTop = scrollBox ? scrollBox.scrollTop : 0;
    let reloaded = false;
    try {
      if (typeof window.loadState === "function") {
        await window.reloadAfterTurn(convRef.id, finishReason === "abort");
        reloaded = true;
      }
    } catch (e) {
    } finally {
      releaseStream();
    }
    if (reloaded) {
      const activeNow = !!(window.conv && window.conv() && String(window.conv().id) === String(convRef.id));
      if (activeNow) {
        if (typeof window.renderChat === "function") window.renderChat({ noScroll: true });
        if (typeof window.renderConvs === "function") window.renderConvs();
        if (typeof window.refreshCtx === "function") window.refreshCtx();
        if (wasFollowing) {
          if (typeof window.scrollAfterReply === "function") window.scrollAfterReply(convRef.id, true);
        } else if (scrollBox) {
          scrollBox.scrollTop = prevTop;
        }
      } else if (typeof window.renderConvs === "function") {
        window.renderConvs();
      }
    }
    if (typeof window.queueAfterTurn === "function") {
      try { window.queueAfterTurn(finishReason === "abort", convRef.id, finishReason === "error"); }
      catch (e) { /* 队列出错不能吞掉这一轮的结果 */ }
    }
    if (!attached && finishReason === "error" && typeof window.syncAgentRuns === "function") {
      try { window.syncAgentRuns({ force: true }); } catch (e) {}
    }
    return !preStartFail;
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.planAgentEvent = planAgentEvent;
  window.handleAgentApproval = handleAgentApproval;
  window.agentSend = agentSend;
})();
