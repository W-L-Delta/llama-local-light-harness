(function () {
// agent-render.js —— 只渲染服务端回合事件：复用 md / addRow / renderTrace / appendMsgMeta；返回 false 表示本轮没有开始。

  const sendingConvs = new Set();   // 启动中的会话（上传附件/登记流之前）：防双击并发两轮

  // 事件 → 动作（纯函数，node 里可测；st 累积本轮正文/思考）
  function planAgentEvent(ev, st) {
    const state = st || { answer: "", reasoning: "", tools: {} };
    const type = ev && ev.type;
    const data = (ev && ev.data) || {};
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
      // llama.cpp prompt_progress：按 processed/total 画进度条。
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
      return [{
        kind: "approval", callId: data.call_id, name: data.name,
        arguments: data.arguments || {}, ticket: data.ticket || "",
        reason: data.reason || "", risks: data.risks || [],
        expiresIn: Number(data.expires_in) || 0,
      }];
    }
    if (type === "usage") {
      return [{ kind: "usage", prompt: Number(data.prompt_tokens) || 0,
                completion: Number(data.completion_tokens) || 0 }];
    }
    if (type === "error") {
      return [{ kind: "error", code: data.code || "", message: data.message || "",
                errorId: data.error_id || "" }];
    }
    if (type === "turn.finished") {
      return [{ kind: "finished", finishReason: data.finish_reason || "stop",
                message: data.message || {} }];
    }
    return [];
  }

  function el(id) {
    if (typeof $ === "function") return $(id);
    return document.getElementById(id);
  }

  // 新正文 delta 只 append chunk，避免整段重播动画闪烁。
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

  // 审批：只管弹框并回传决定；任何环节失败都当拒绝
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

  // 上传待发图片拿 id；任何一张失败就整体放弃（fail-closed）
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

  // 服务端控制面的一轮。返回 false = 本轮没有开始。
  async function agentSend(opts) {
    const o = opts || {};
    const attached = o.attach && typeof o.attach === "object" ? o.attach : null;
    const regen = !!o.regen || !!attached;        // 重新生成 / 刷新后重连：提问已在会话里
    if (!window.modelId && attached && attached.model) window.modelId = attached.model;
    if (!window.modelId) {
      // 还没选模型：先连一次再继续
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

    // 启动锁：登记流之前 activeConvBusy 仍是 false，双击会并发两轮。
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

    // 上锁：会话级流表；同一会话只允许一轮，其它会话按模型/加载状态准入。
    const myCtrl = new AbortController();
    const stream = typeof window.registerStream === "function"
      ? window.registerStream(convRef.id, { convId: convRef.id, model: turnModel, ctrl: myCtrl, follow: true })
      : null;
    sendingConvs.delete(sendKey);
    if (!stream) return false;

    if (!fromQueue && !regen) {
      // 等待期间可能已开始打下一句：只有输入框还是刚才那句才清空，否则会吞掉新打的字。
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
      // 第一轮提问定标题，否则浏览器保存会把标题覆盖回「新会话」
      if (typeof window.autoTitle === "function") {
        window.autoTitle(convRef, text || (textFiles[0] && textFiles[0].name) || t("图片"));
      }
      // 不往 conv.messages 塞消息、也不 save()（服务端拥有会话）；提问气泡立刻画，结束后重绘
      const imageUrls = atts.filter((a) => a && a.kind === "image").map((a) => a.url);
      // 文本附件带展示元数据，气泡下面才有「📄 名称（N 字）」芯片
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
    // 一轮一个气泡：轨迹在 #thread，下一轮新气泡排在后面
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
    // 本轮定稿：整段 md + 代码增强
    const finalizeRound = () => {
      if (!roundAnswer && !roundReasoning) return;
      const target = bubble;
      const answer = roundAnswer, reasoning = roundReasoning;
      const text = typeof window.sanitizeAnswer === "function"
        ? window.sanitizeAnswer(answer) : answer;
      // 定稿替换 innerHTML：先记下选区（可能跨气泡），替换后还原。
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
      // 选区压在本气泡（含 markdown 标记）：保留原 DOM 供复制，选区收起后再定稿。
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
    // 下轮开始：收尾上一轮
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

    let usage = null, failure = "", finishReason = "stop";
    let wasFollowing = true;
    try {
      await window.streamAgentTurn({
        conv: convRef.id,
        prompt: text,
        regen: regen && !attached,
        attach: attached ? (attached.turnId || attached.turn_id || "") : "",
        since: Number(o.since) || 0,
        follow: true,
        attachments: attachmentIds,
        files: textFiles,
        signal: myCtrl.signal,
        onEvent: (ev) => {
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
              // 工具之后又来正文 = 新一轮：换气泡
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
              // 服务端在等这个 ticket；别在 onEvent 里 await，交给内嵌卡片回答。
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
                // 实时提问卡片已经就地收尾，不再画第二条普通工具轨迹。
              } else if (typeof window.renderTrace === "function") window.renderTrace(bubble, tc, action.output);
              // 写/改成功的文件药丸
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
              // 不 await：服务端在等这张票（事件流不会往下走）；弹窗是模态的，等它回来再 decide。
              void handleAgentApproval(action);
            } else if (action.kind === "usage") {
              usage = { p: action.prompt, c: action.completion, t: action.prompt + action.completion };
            } else if (action.kind === "error") {
              failure = action.message || action.code;
            } else if (action.kind === "finished") {
              finishReason = action.finishReason;
              // 服务端 meta（含 tok/s）先用它画，别等 loadState 重绘才出现速度
              if (action.message && action.message.meta) serverMeta = action.message.meta;
              // 请求还没真正发出就被停：服务端把提问回滚了，输入框/附件要还回去
              if (action.message && action.message.rolled_back) rolledBack = true;
              if (action.finishReason === "error") failure = action.message.failure || failure;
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

    // 保持 busy 到重载完成，避免旧删除按钮在重载前打开确认窗。
    const releaseStream = () => {
      if (typeof window.unregisterStream !== "function") return;
      const cur = typeof window.streamForConv === "function"
        ? window.streamForConv(convRef.id) : null;
      if (cur && cur.ctrl === myCtrl) window.unregisterStream(convRef.id, myCtrl);
    };

    // 回滚 / 首个事件前失败（没收到 turn.started）：输入框、草稿与待发附件还回去；
    // 已重新输入的内容不覆盖：只补空输入框与空的待发附件条。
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
      // 最后一轮定稿（前面轮次已在 startRound 里定稿）
      finalizeRound();
    } else if (!roundDone && finishReason !== "abort" && finishReason !== "error") {
      // 一个字都没有时给个能看懂的解释，别留空气泡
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

    const pTok = usage ? usage.p : 0, cTok = usage ? usage.c : 0;
    const meta = serverMeta || { p: pTok, c: cTok, t: pTok + cTok, ms: 0, spd: 0, ttft: 0, at: Date.now() };
    const liveMeta = finishReason !== "abort" && finishReason !== "error";
    if (typeof window.appendMsgMeta === "function") {
      window.appendMsgMeta(bubble, meta, roundAnswer, liveMeta, liveMeta);
    }
    if (failure && finishReason === "error" && typeof window.toast === "function") {
      window.toast(t("请求失败：") + failure);
    }
    // 从服务端重新取一次：消息与标题都是后端写的；reloadAfterTurn 会等落库再返回。
    const scrollBox = $("chatScroll");
    const prevTop = scrollBox ? scrollBox.scrollTop : 0;
    let reloaded = false;
    try {
      if (typeof window.loadState === "function") {
        await window.reloadAfterTurn(convRef.id, finishReason === "abort");
        reloaded = true;
      }
    } catch (e) {
      /* 重载失败不影响本轮已经显示的内容 */
    } finally {
      releaseStream();
    }
    if (reloaded) {
      const activeNow = !!(window.conv && window.conv() && String(window.conv().id) === String(convRef.id));
      if (activeNow) {
        // 重建当前会话时不要默认强制滚底：操作者可能在翻前面。
        if (typeof window.renderChat === "function") window.renderChat({ noScroll: true });
        if (typeof window.renderConvs === "function") window.renderConvs();
        if (typeof window.refreshCtx === "function") window.refreshCtx();
        if (wasFollowing) {
          if (typeof window.scrollAfterReply === "function") window.scrollAfterReply(convRef.id, true);
        } else if (scrollBox) {
          scrollBox.scrollTop = prevTop;
        }
      } else if (typeof window.renderConvs === "function") {
        // 后台会话结束：不动当前会话线程/滚动，只刷新列表运行标记。
        window.renderConvs();
      }
    }
    // 队列：本轮结束后由队列模块决定是否自动发下一条；停止/失败要暂停并带本轮会话 id。
    if (typeof window.queueAfterTurn === "function") {
      try { window.queueAfterTurn(finishReason === "abort", convRef.id, finishReason === "error"); }
      catch (e) { /* 队列出错不能吞掉这一轮的结果 */ }
    }
    // 失败收尾：服务端回合可能仍在跑（别的窗口 / 续传失败）；本地登记已释放，主动对账一次
    // 让 agent-runs 重新发现并 attach；attach 自身失败留给低频轮询重试。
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
