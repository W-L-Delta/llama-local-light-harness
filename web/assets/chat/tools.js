(function () {
// tools.js —— 对话页模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // 工具策略/权限层（分级、风险、信任等级、会话权限菜单）已拆到 tools-policy.js，
  // 该文件在 chat.html 里先于本文件加载；本文件只保留工具循环与结果渲染。

  async function apiPost(url, body, signal) {
    const r = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body), signal,
    });
    let j = null;
    try { j = await r.json(); } catch (e) {}
    if (!r.ok) throw new Error((j && j.error) || ("HTTP " + r.status));
    return j;
  }

  // 每个会话上一轮发给模型的「权限 + 工具名单」签名：变了才提醒。
  // 用 Map 按会话隔离：换会话不能拿 A 的签名去和 B 比，否则会误报/漏报。
  const permSigs = new Map();
  function permissionSignature() {
    try {
      return JSON.stringify({ perm: String(effectivePerm() || ""),
        tools: (permTools() || []).map((t) => t.function.name).slice().sort() });
    } catch (e) { return ""; }
  }
  function permissionNoticeForTurn(convId) {
    const key = String(convId || "");
    const sig = permissionSignature();
    if (!sig) return "";
    const prev = permSigs.get(key) || "";
    permSigs.set(key, sig);
    if (permSigs.size > 200) permSigs.delete(permSigs.keys().next().value);
    if (!prev || prev === sig) return "";
    return permissionNoticeFromSignatures(prev, sig);
  }
  let streamBub = null;

  async function streamRound(messages, bub, tools, signal) {
    const r0 = performance.now();     // 只统计这一轮请求，工具往返不摊进来
    const payload = {
      model: modelId,
      messages,
      max_tokens: maxtokFor(modelId),
      stream: true,
      stream_options: { include_usage: true },
    };
    if (tools && tools.length) { payload.tools = tools; payload.tool_choice = "auto"; }
    // 思考档位：工具调用与多轮请求都带上（W2-05）。auto 时不传，交给模板默认。
    try {
      const tk = thinkingKwargs(cardOf(modelId) || {});
      if (tk && Object.keys(tk).length) payload.chat_template_kwargs = tk;
    } catch (e) { /* 老版本没有 pure.js/卡字段时保持原行为 */ }

    let answer = "", reasoning = "", finishReason = null, usage = null;
    let think = null, thinkBody = null;
    let firstTokAt = 0;               // 第一个 token（正文/思考/工具参数都算）
    const calls = [];

    const resp = await fetch(currentBase() + "/v1/chat/completions", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload), signal: signal,
    });
    if (!resp.ok || !resp.body) {
      let detail = "HTTP " + resp.status;
      try {
        const txtBody = await resp.text();
        try {
          const jj = JSON.parse(txtBody);
          detail = (jj.error && jj.error.message) || detail;
        } catch (e2) { if (txtBody && txtBody.length < 400) detail = txtBody; }
      } catch (e3) {}
      const err = new Error(detail);
      err.httpStatus = resp.status;
      throw err;
    }

    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    let interrupted = false, failure = "";
    // 流式渲染节流（P2-12）：以前每个 token 都整段 md() 重排一次，长回答会把主线程占满；
    // 这里把 delta 攒起来，最多每 STREAM_PAINT_MS 合并渲染一次（滚动也跟着合并成每拍一次）。
    // 流结束时再整段重绘一遍，公式与 Markdown 的最终排版不受影响。
    const STREAM_PAINT_MS = 50;
    let paintTimer = 0, paintDirty = false;
    const paintStream = () => {
      paintTimer = 0;
      if (!paintDirty) return;
      paintDirty = false;
      if (!think && reasoning) {
        const det = document.createElement("details");
        det.className = "think";
        det.innerHTML = '<summary>' + esc(I18N.t("思考中…")) + '</summary><div class="body"></div>';
        bub.appendChild(det);
        think = det; thinkBody = det.querySelector(".body");
      }
      if (think && thinkBody) thinkBody.textContent = reasoning;
      if (answer) {
        const thinkHTML = think ? think.outerHTML : "";
        bub.innerHTML = thinkHTML + md(answer, { noMath: true });
        if (thinkHTML) {
          think = bub.querySelector("details.think");
          thinkBody = think ? think.querySelector(".body") : null;
          if (thinkBody) thinkBody.textContent = reasoning;
        }
      }
      scrollBottom();
    };
    const schedulePaint = () => {
      paintDirty = true;
      if (paintTimer) return;
      paintTimer = setTimeout(paintStream, STREAM_PAINT_MS);
    };
    while (true) {
      let chunk;
      try {
        chunk = await reader.read();
      } catch (e) {
        // 用户点「停止」：把已经生成的部分留着，交给上层落库成「中断」消息
        if (e.name === "AbortError") { interrupted = true; break; }
        // 模型那头被关掉 / 断流：只要已经收到过内容，也按中断处理，保留半截
        if (answer || reasoning) { interrupted = true; failure = String((e && e.message) || e); break; }
        throw e;
      }
      const { value, done } = chunk;
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop();
      for (const raw of lines) {
        const ev = parseSseLine(raw);
        if (!ev) continue;
        if (ev.usage) usage = ev.usage;
        if (ev.finish) finishReason = ev.finish;
        const d = ev.delta;
        // 首 token 时间：解码速度的分母从这里开始，不把 prompt 预填充算进去
        if (!firstTokAt && (d.content || d.reasoning_content || d.tool_calls)) {
          firstTokAt = performance.now();
        }

        if (d.tool_calls) mergeToolCalls(calls, d.tool_calls);
        if (d.reasoning_content) {
          reasoning += d.reasoning_content;
          schedulePaint();
        }
        if (d.content) {
          answer += d.content;
          schedulePaint();
        }
      }
    }
    if (paintTimer) { clearTimeout(paintTimer); paintTimer = 0; }
    paintDirty = false;
    // 流式结束：先清掉漏出来的标签/前缀，再整段重绘（公式与 Markdown 才排版）
    answer = sanitizeAnswer(answer);
    if (reasoning || answer) {
      bub.innerHTML = (reasoning ? buildThink(reasoning) : "") + md(answer);
      enhanceCode(bub);
    }
    return { answer, reasoning, finishReason: interrupted ? "abort" : finishReason, usage, ms: Math.max(1, performance.now() - r0),
             ttft_ms: firstTokAt ? Math.round(firstTokAt - r0) : 0,
             decode_ms: firstTokAt ? Math.round(Math.max(1, performance.now() - firstTokAt)) : 0,
             toolCalls: interrupted ? [] : calls.filter(Boolean), interrupted, failure };
  }

  function releaseBusy(myCtrl) {
    if (ctrl === myCtrl) {
      streamingConv = null;
      setBusy(false);
      ctrl = null;
    }
  }

  async function send(opts) {
    // 服务端控制面（默认路径）：开关打开且这一轮它肯接，就让位给它。
    // 返回 null 只表示"这一轮不接"——现在只剩两种情况：设置里显式关掉了开关，
    // 或者 agentSend 在连模型失败后放弃。
    if (typeof window.agentSend === "function") {
      const handled = await window.agentSend(opts);
      if (handled !== null) return handled;
      if (typeof window.noteAgentFallback === "function"
          && typeof window.serverAgentEnabled === "function"
          && window.serverAgentEnabled(state && state.settings)) {
        window.noteAgentFallback("send");
      }
    }

    // ========================================================================
    // ⚠️ 下面这一整套是**旧控制面**，自阶段 4 起冻结：
    //    - 只在设置里关掉「工具循环走面板（实验）」时才执行；
    //    - 不要再往这里加功能。新行为请加到 panel/agent/* 与服务端；
    //    - 它还留着是因为"关机开关"必须真的能关回去，等这个开关退役时整段删除。
    // ========================================================================
    const regen = !!(opts && opts.regen);   // 重新生成：提问已经在会话里了，只重跑这一轮
    const fromQueue = !!(opts && opts.fromQueue);   // 队列任务：正文来自队列，不动输入框
    const wantConv = (opts && opts.convId) ? String(opts.convId) : "";
    const text = regen ? "" : (fromQueue ? String(opts.text || "") : $("input").value.trim());
    const atts = (regen || fromQueue) ? [] : pendingAtts.slice();
    const imgs = atts.filter((a) => a.kind === "image");
    const txts = atts.filter((a) => a.kind === "text");
    if (busy) return false;
    if (!regen && !text && !atts.length) return false;
    // 队列任务必须发到「排队时那个会话」：切走再发就是串会话（P2-16）。
    // 所有早退都返回 false，由 queueStartNext 把条目放回队列，不能静默丢。
    if (wantConv && (!conv() || conv().id !== wantConv)) return false;
    if (!modelId) {
      if (connecting) return false;          // 防止两个 Ctrl+Enter/按钮同时 await connect
      connecting = true;
      try { await connect(); } finally { connecting = false; }
      if (!modelId) return false;
    }
    // 先上锁再做任何 await：否则 buildSystem/maybeSummarize 期间用户能再发一条，
    // 两个流会互相覆盖 ctrl / streamingConv
    setBusy(true);
    streamingConv = conv().id;
    const myCtrl = new AbortController();
    ctrl = myCtrl;
    const convRef = conv();
    if (!convRef) { releaseBusy(myCtrl); return false; }
    // 这一轮从「准备/摘要」到「真正发出聊天请求」之间的状态：
    // chatStarted=false 时点停止 = 这一轮还没开始，不能补空的「用户中断」占位（P2-10）。
    let chatStarted = false;
    let aborted = false, failed = false;
    let userMsgRef = null, userRowEl = null, titleBefore = "", titleAfter = "";
    let inputCleared = false;
    let userMsgAdded = false;   // 这条提问是不是本次 send 新加的（重新生成时不能误删旧提问）
    // 请求还没真正开始就结束（停止 / 准备失败 / 模型切换取消）：撤销这次刚加的提问，
    // 把输入框和附件还原，避免历史里留下「有提问、没回答」又删不掉的记录。
    const rollbackBeforeStart = () => {
      if (userMsgAdded && userMsgRef) {
        const idx = convRef.messages.indexOf(userMsgRef);
        if (idx >= 0) convRef.messages.splice(idx, 1);
        if (userRowEl && userRowEl.parentNode) userRowEl.remove();
        userMsgRef = null;
        userRowEl = null;
        if (titleBefore && convRef.title === titleAfter) convRef.title = titleBefore;
        save();
      }
      if (!regen && !fromQueue && inputCleared) {
        const inp = $("input");
        if (inp && !inp.value.trim()) { inp.value = text; autoGrow(); }
        if (!pendingAtts.length && atts.length) { pendingAtts = atts.slice(); renderAttach(); }
        inputCleared = false;
      }
      if (typeof renderConvs === "function") renderConvs();
      if (typeof renderHeader === "function") renderHeader();
    };
    if (imgs.length && !visionOk()) {
      toast(I18N.t("当前模型不支持图片：先在控制台打开「视觉投影」并重启该模型"));
      releaseBusy(myCtrl);
      return false;
    }
    // 会话之前用的是别的模型 → 发送前提醒（取消时输入框内容保持原样）
    {
      const prev = convRef.model || lastAssistantModel(convRef) || "";
      if (prev && modelId && prev !== modelId) {
        const go = await dialog({
          title: I18N.t("这个会话换了模型"),
          body: '<div class="dlg-tip">' +
                I18N.t("本会话之前使用的是 <b>{prev}</b>，当前是 <b>{cur}</b>。",
                       { prev: esc(nameFor(prev)), cur: esc(nameFor(modelId)) }) + "</div>" +
                '<div class="hintx">' +
                I18N.t("换模型继续，上下文风格和能力会出现跳跃。建议先在控制台把模型换回「{prev}」，或新建一个会话再继续。",
                       { prev: esc(nameFor(prev)) }) + "</div>",
          ok: I18N.t("我已知晓，继续"),
          cancel: I18N.t("取消"),
          danger: false,
        });
        if (!go) {                // 取消：不发送、不清空输入（队列条目由上层放回）
          releaseBusy(myCtrl);
          return false;
        }
        if (myCtrl.signal.aborted) { releaseBusy(myCtrl); return false; }
      }
    }
    if (!regen && !fromQueue) {
      // 等待期间用户可能已经开始打下一句：只有输入框还是刚才那句时才清空
      const untouched = $("input").value.trim() === text;
      if (untouched) {
        $("input").value = ""; autoGrow();
        const c0 = conv(); if (c0) c0.draft = "";
        inputCleared = true;
      }
      pendingAtts = []; renderAttach();
      // 焦点还给输入框：连续打字不用再点一次
      $("input").focus();
    }

    let content = text;
    for (const a of txts) {
      const ext = (a.name.split(".").pop() || "").toLowerCase();
      content += "\n\n【附件：" + a.name + "】\n" + fence(a.text, CODE_LANG[ext] || "");
    }

    // 停止时要取消「已排队但还没执行」的工具；已经发出的工具调用补一条取消结果，
    // 否则历史里会留下没有 tool 回执的 assistant.tool_calls，下一轮模板可能直接报错。
    let pendingTools = null, pendingIdx = 0;
    const abortErr = () => abortError("aborted");
    const cancelPendingTools = (reason) => {
      if (!pendingTools) return;
      const note = reason || "（已取消：用户停止）";
      for (let i = pendingIdx; i < pendingTools.length; i++) {
        convRef.messages.push({
          role: "tool", tool_call_id: pendingTools[i].id, content: note,
        });
      }
      pendingTools = null;
    };
    if (!convRef.model && modelId) { convRef.model = modelId; save(); }
    if (!regen) {
      // at 是「实际发出去/被模型收到」的时间（队列里的任务是在出队发送时才记）
      const umsg = { role: "user", content: content, at: Date.now() };
      if (imgs.length) umsg.images = imgs.map((x) => x.url);
      if (txts.length) umsg.files = txts.map((a) => ({ name: a.name, chars: a.text.length }));
      convRef.messages.push(umsg);
      userMsgRef = umsg;
      userMsgAdded = true;
      titleBefore = convRef.title;
      autoTitle(convRef, text || (txts[0] && txts[0].name) || "图片");
      titleAfter = convRef.title;
      const ubub = addRow("user", text, umsg.images, umsg.files);
      // 提问气泡底部：发出时间 + 复制（被中断后再补删除入口）
      if (ubub && typeof appendUserMeta === "function") appendUserMeta(ubub, umsg);
      userRowEl = (ubub && ubub.closest) ? ubub.closest(".row") : null;
      if (typeof scrollBottom === "function") scrollBottom();
      if (convRef.messages.length === 1) renderChat();
    } else if (typeof lastUserIndex === "function") {
      // 重新生成：被中断时也算在这一轮的提问上
      const ui = lastUserIndex(convRef);
      if (ui >= 0) userMsgRef = convRef.messages[ui];
    }

    let sys = "";
    let summaryText = "";
    try {
      await loadPanelDefaults();
      if (myCtrl.signal.aborted) throw abortErr();
      sys = await buildSystem();
      if (myCtrl.signal.aborted) throw abortErr();
      summaryText = await maybeSummarize(convRef, myCtrl.signal);
      if (myCtrl.signal.aborted) throw abortErr();
    } catch (e) {
      // 准备/摘要阶段失败或被停止：这一轮还没真正开始，撤掉刚加的提问、不写占位（P2-10）
      rollbackBeforeStart();
      releaseBusy(myCtrl);
      if (!isAbortError(e)) {
        toast(I18N.t("准备请求失败：{msg}", { msg: e && e.message ? e.message : String(e) }));
      }
      if (typeof renderChat === "function") renderChat();
      return false;
    }
    const tools = permTools();

    streamingConv = convRef.id;
    const t0 = performance.now();
    let usage = null, interruptedSaved = false, finalizer = null;
    // 这两个数组被 finalizeInterrupted 闭包引用（中断收尾要写 created 文件）：
    // 必须在闭包定义之前声明，否则中断路径可能撞上 TDZ（审计 P3-17）。
    const turnMsgs = [];   // 仅本轮请求使用，不写进会话、不显示
    const turnFiles = [];  // 本轮生成的文件，回答后显示气泡

    try {
      // 用户点停止 / 模型半路断开：把已经生成的部分连同「中断」标记落库。
      // 历史里留一条 assistant 占位，模型才知道这一轮没说完；用户也可以整轮删掉。
      const finalizeInterrupted = (res, bubble) => {
        const pTok = res.usage ? (Number(res.usage.prompt_tokens) || 0) : 0;
        const cTok = res.usage ? (Number(res.usage.completion_tokens) || 0) : 0;
        const msg = {
          role: "assistant", content: res.answer || "", model: modelId, interrupted: true,
          meta: { p: pTok, c: cTok, t: pTok + cTok, ms: Math.round(res.ms || 0),
                  spd: Number((decodeTps(cTok, res.decode_ms) || 0).toFixed(1)),
                  ttft: Math.round(res.ttft_ms || 0), at: Date.now() },
        };
        if (res.reasoning) msg.reasoning = capReasoning(res.reasoning);
        if (res.failure) msg.failure = String(res.failure).slice(0, 200);
        if (turnFiles.length) msg.created = turnFiles;
        convRef.messages.push(msg);
        if (userMsgRef) userMsgRef.interrupted = true;   // 允许在提问上删除这一轮
        save();
        if (bubble) appendInterruptedMark(bubble, msg);
        interruptedSaved = true;
        renderConvs();
      };
      finalizer = finalizeInterrupted;
      const toolUse = { web_search: 0, web_fetch: 0 };
      toolBudgetLeft = 20000;   // 每轮重置工具输出预算
      const WEB_SEARCH_CAP = 3;
      const WEB_FETCH_CAP = 4;
      let nudged = false;
      // 信任等级：步数按「一条用户消息」重置，一次工具调用算一步
      const trust = trustPolicy();
      let stepsLeft = trust.steps;
      let stepsWarned = false;
      let answered = false;

      // 收尾统一走这里：正常最终回答、以及步数用尽后的兜底轮都用它
      const settle = (res, bub) => {
        if (!res.answer && !res.reasoning) {
          bub.innerHTML = '<span style="color:var(--dim2)">'
            + esc(I18N.t("（空回复，可能是 max_tokens 太小被思考吃光）")) + "</span>";
        }
        if (res.finishReason === "length") {
          const warn = document.createElement("div");
          warn.style.cssText = "color:var(--amber);font-size:11.5px;margin-top:8px";
          warn.textContent = I18N.t("⚠ 达到 max_tokens 上限被截断（当前 {n}），可在控制台这张卡上改大",
                                     { n: maxtokFor(modelId) });
          bub.appendChild(warn);
        }
        const pTok = res.usage ? (Number(res.usage.prompt_tokens) || 0) : 0;
        const cTok = res.usage ? (Number(res.usage.completion_tokens) || 0) : 0;
        const finalMsg = {
          role: "assistant", content: res.answer, model: modelId,
          meta: { p: pTok, c: cTok, t: pTok + cTok,
                  ms: Math.round(res.ms || 0),
                  spd: Number((decodeTps(cTok, res.decode_ms) || 0).toFixed(1)),
                  ttft: Math.round(res.ttft_ms || 0), at: Date.now() },
        };
        if (res.reasoning) finalMsg.reasoning = capReasoning(res.reasoning);
        if (turnFiles.length) finalMsg.created = turnFiles;
        convRef.messages.push(finalMsg);
        if (turnFiles.length) turnFiles.forEach((f) => renderFilePill($("thread"), f));
        appendMsgMeta(bub, finalMsg.meta, res.answer, true);
        usage = res.usage;
        convRef.ctxUsed = usage
          ? (usage.prompt_tokens || 0) + (usage.completion_tokens || 0)
          : estimateTokens(convRef);
        save();
        answered = true;
      };

      for (let round = 0; round <= trust.steps; round++) {
        // 停止后不要再发下一轮（尤其是模型已经吐出 tool_calls 时）
        if (myCtrl.signal.aborted) throw abortErr();
        // 联网工具用够次数就收走，避免小模型无限搜索
        // 注意：步数用尽也不要收走 tools —— 否则模型会把 <tool_call> 当正文吐出来；
        //       留着工具、在执行前拒绝，能看到「步数已用尽」的干净提示
        let roundTools = tools;
        if (roundTools) {
          roundTools = roundTools.filter((t) => {
            const n = t.function.name;
            if (n === "web_search" && toolUse.web_search >= WEB_SEARCH_CAP) return false;
            if (n === "web_fetch" && toolUse.web_fetch >= WEB_FETCH_CAP) return false;
            return true;
          });
        }
        // 只保留一条 system：部分模板（如 Qwen）只允许 system 出现在第 0 条，
        // 第二条 system 会直接抛 "System message must be at the beginning"
        const sysText = [sys, summaryText ? "【较早对话的摘要】\n" + summaryText : ""]
          .filter(Boolean).join("\n\n");
        const permNote = permissionNoticeForTurn(convRef.id);
        if (permNote) {
          try { toast(I18N.t("工具权限已更新，已提醒模型")); } catch (e) {}
        }
        const sysContent = [sysText, permNote].filter(Boolean).join("\n\n");
        const sysParts = sysContent ? [{ role: "system", content: sysContent }] : [];
        // 提醒必须追加在历史之后（模型才看得到“刚刚超预算了”）；
        // 且 role 用 user：llama.cpp 模板要求 system 只能在最开头，中途插 system 会直接报错
        const msgs = sysParts
          // 只发摘要之后的消息：被压缩掉的部分由 system 里的摘要代表。
          // 否则「压缩」只是往 system 里多加一段，历史照旧全发，越压越长。
          .concat(convRef.messages.slice(ctxCut(convRef)).map((m) => toApiMessage(m, null)))
          .concat(turnMsgs);
        const bub = (streamBub = addRow("assistant", "", null, null, null, modelId));
        const rowEl = bub.closest(".row");
        chatStarted = true;   // 从这一刻起才算「真正开始对话请求」，停止才写中断占位
        const res = await streamRound(msgs, bub, roundTools, myCtrl.signal);

        if (res.interrupted) {
          // 停止 / 断流：把这一轮的半截回答与思考落库，然后收尾（不重试、不计入工具结果）
          finalizeInterrupted(res, bub);
          aborted = true;
          break;
        }

        if (res.toolCalls.length) {
          const asstMsg = { role: "assistant", content: res.answer || "", tool_calls: res.toolCalls,
                            reasoning: capReasoning(res.reasoning), model: modelId };
          convRef.messages.push(asstMsg);
          save();
          pendingTools = res.toolCalls;
          pendingIdx = 0;
          for (let ti = 0; ti < res.toolCalls.length; ti++) {
            const tc = res.toolCalls[ti];
            pendingIdx = ti;
            if (myCtrl.signal.aborted) { cancelPendingTools(); throw abortErr(); }
            let args = {};
            try { args = JSON.parse(tc.function.arguments || "{}"); } catch (e) {}
            const meta = toolMeta(tc.function.name);
            let r = null;
            if (!meta) {
              r = { ok: false, error: "未知工具 " + tc.function.name,
                    hint: "可用工具见系统提示词里的 tools 列表" };
            } else if (stepsLeft <= 0) {
              // 信任等级给的步数用完了：不执行，直接把「没步数了」回给模型让它收尾
              r = { ok: false,
                    error: "工具步数已用尽（信任等级：" + (TRUST_LABEL[trust.level] || trust.level)
                           + "，最多 " + trust.steps + " 步）",
                    hint: "直接用已经拿到的信息回答，不要再调用工具" };
            } else {
              stepsLeft -= 1;
              // 审批走服务端（v0.2.5）：要不要问人由 /api/tools/check 判定，
              // 需要问时拿一张一次性票据，执行时由后端核销；票据缺失一律拒绝。
              const convId = convRef.id;
              const req = {
                name: tc.function.name, args, level: effectivePerm(),
                role: roleOfAlias(modelId), workspace: sandboxRoot(), conv: convId,
              };
              let r2 = null;
              try {
                const chk = await apiPost("/api/tools/check", req, myCtrl.signal);
                let ticket = "";
                if (chk && chk.needs_confirm) {
                  const t = await apiPost("/api/tools/confirm/request", req, myCtrl.signal);
                  if (!t || !t.ticket) {
                    r2 = { ok: false, error: (t && t.error) || "无法申请审批票据",
                           hint: "重试一次；一直失败就看控制台日志 panel/data/approval.log" };
                  } else {
                    const ans = await approveTool(tc.function.name, args, chk);
                    if (myCtrl.signal.aborted) { cancelPendingTools(); throw abortErr(); }
                    const allow = !!(ans && ans.ok);
                    try {
                      await apiPost("/api/tools/confirm/decide",
                        { ticket: t.ticket, allow, remember: !!(ans && ans.remember) }, myCtrl.signal);
                    } catch (e) {
                      if (myCtrl.signal.aborted) { cancelPendingTools(); throw abortErr(); }
                      /* 决定没送到后端时下面的 exec 也会被拒（fail closed） */
                    }
                    if (!allow) {
                      r2 = { ok: false, error: "用户拒绝执行",
                             hint: "换一种不需要批准的做法，或请用户在弹窗里点允许" };
                    } else {
                      ticket = t.ticket;
                    }
                  }
                }
                if (!r2) {
                  r2 = await apiPost("/api/tools/exec",
                    { ...req, ticket, lang: I18N.getLang() }, myCtrl.signal);
                }
              } catch (e) {
                if (myCtrl.signal.aborted) { cancelPendingTools(); throw abortErr(); }
                r2 = { ok: false, error: String(e.message || e) };
              }
              r = r2;
              await loadApproval(convId).catch(() => {});
            }
            // 失败统一成「❌ 工具 失败：原因 + 提示」，成功保持原样（read/grep 自带行号与路径）
            let out = r && r.ok ? String(r.output || "")
              : ("❌ " + tc.function.name + " 失败：" + ((r && r.error) || "未知错误")
                 + (r && r.hint ? "\n提示：" + r.hint : ""));
            out = clipToolOutput(out);
            renderTrace(bub, tc, out);
            scrollBottom();   // 流式中的轨迹是单条追加，滚一次即可（批量重绘走 renderChat 的统一滚动）
            trimWrittenArgs(tc, args, out);   // 正文已落盘，上下文里只留路径和字数
            { const cp = createdPath(tc, out); if (cp) turnFiles.push({ path: cp, name: cp.split(/[\\/]/).pop() }); }
            if (toolUse[tc.function.name] !== undefined) toolUse[tc.function.name] += 1;
            convRef.messages.push({ role: "tool", tool_call_id: tc.id, content: out });
            pendingIdx = ti + 1;
          }
          pendingTools = null;
          if (stepsLeft <= 0 && !stepsWarned) {
            stepsWarned = true;
            // 注意：llama.cpp 的 chat template 要求 system 只能出现在最开头，
            // 中途插 role:system 会让模板直接抛 "System message must be at the beginning"，
            // 所以这类提醒一律用 user 角色，并带【系统提醒】前缀
            turnMsgs.push({
              role: "user",
              content: "【系统提醒】工具步数已用尽（信任等级：" + (TRUST_LABEL[trust.level] || trust.level)
                       + "，最多 " + trust.steps + " 步）。不要再调用工具，直接根据已有信息回答用户。",
            });
          }
          if (!nudged && toolUse.web_search >= WEB_SEARCH_CAP) {
            nudged = true;
            turnMsgs.push({
              role: "user",
              content: "【系统提醒】已经检索到足够资料。请直接根据上面的搜索结果回答用户，不要再调用搜索工具；信息不足就说明不足。",
            });
          }
          if (!res.answer && !res.reasoning && rowEl) rowEl.remove();
          save();
          continue;
        }

        // 没有工具调用 → 这就是最终回答
        settle(res, bub);
        break;
      }

      if (!answered && !aborted) {
        // 步数用尽后模型还在调工具：强制一轮「不带工具」的收尾，保证一定有回答
        turnMsgs.push({
          role: "user",
          content: "【系统提醒】工具预算已经用完，这一轮不允许再调用工具。请直接用已经拿到的信息回答用户；信息不足就明说。",
        });
        const sysText2 = [sys, summaryText ? "【较早对话的摘要】\n" + summaryText : ""]
          .filter(Boolean).join("\n\n");
        const sysParts2 = sysText2 ? [{ role: "system", content: sysText2 }] : [];
        const msgs2 = sysParts2
          .concat(convRef.messages.slice(ctxCut(convRef)).map((m) => toApiMessage(m, null)))
          .concat(turnMsgs);
        const bub2 = addRow("assistant", "", null, null, null, modelId);
        chatStarted = true;
        const res2 = await streamRound(msgs2, bub2, null);
        if (res2.interrupted) { finalizeInterrupted(res2, bub2); aborted = true; }
        else settle(res2, bub2);
      }

      refreshCtx();
    } catch (e) {
      // 只认「这一轮的气泡」：会话切走了 / 气泡被重绘掉了，就什么都不写
      const bub = (conv() && conv().id === convRef.id && streamBub && streamBub.isConnected)
        ? streamBub : null;
      if (isAbortError(e)) {
        aborted = true;
        cancelPendingTools();
        if (!chatStarted) {
          // 请求还没真正发出：撤掉提问，不写空的「用户中断」占位（P2-10）
          rollbackBeforeStart();
        } else if (!interruptedSaved && finalizer) {
          // 已经真正开始请求：照旧留一条中断占位，历史和 UI 都说得清
          finalizer({ answer: "", reasoning: "", usage: null, ms: 0 }, bub);
        } else if (!interruptedSaved && bub) {
          bub.innerHTML += '<div style="color:var(--amber);font-size:11.5px;margin-top:6px">'
            + esc(I18N.t("已停止")) + "</div>";
        }
      } else {
        failed = true;
        const em = String(e.message || e);
        const truncated = /parse tool call|parse_error|missing closing quote|truncat/i.test(em);
        if (!chatStarted) {
          // 极少见：请求还没发出就出错 —— 撤销提问并提示，不留半截记录
          rollbackBeforeStart();
          toast(I18N.t("准备请求失败：{msg}", { msg: em }));
        } else {
          // P2-9：非 Abort 失败也要落库（带 failure 的 assistant 占位），刷新后仍能看到
          // 错误、可重新生成/删除这一轮；否则会只剩一条没有回答的提问，刷新后错误消失。
          // 队列由 finally 暂停，不会自动发下一条。
          cancelPendingTools("（已取消：请求失败）");
          if (userMsgRef) userMsgRef.interrupted = true;   // 提问上提供「删除这条提问」
          const meta = { p: 0, c: 0, t: 0, ms: 0, spd: 0, ttft: 0, at: Date.now() };
          const failureMsg = {
            role: "assistant", content: "", model: modelId, failed: true,
            failure: em.slice(0, 600), meta,
          };
          convRef.messages.push(failureMsg);
          save();
          const failureText = I18N.t("请求失败：{msg}", { msg: em.slice(0, 600) });
          if (bub) {
            bub.innerHTML = '<div class="failure-mark">' + esc(failureText) + "</div>" +
              (truncated
                ? '<div class="failure-hint">' +
                  esc(I18N.t("看起来是模型输出被截断（单次生成上限 {n} token），工具调用参数不完整。可以把任务拆小（例如分章写入），或在设置里调大 max_tokens。",
                             { n: maxtokFor(modelId) })) + "</div>"
                : "");
            if (typeof appendMsgMeta === "function") appendMsgMeta(bub, meta, failureText, true);
          }
          if (typeof renderConvs === "function") renderConvs();
          toast(I18N.t("请求失败，已记录在会话里（可重新生成或删除这一轮）"));
        }
      }
    } finally {
      if (ctrl === myCtrl) {
        streamingConv = null;
        setBusy(false);
        ctrl = null;
      }
      if (!aborted && !failed) renderConvs();
      else renderChat();   // 中断/失败：按落库后的历史重画，才有「删除/重新生成」入口
      // 队列（P2-16）：只动这一轮所属会话的队列；被停止/失败 → 暂停，不自动发下一条
      if (window.queueAfterTurn) queueAfterTurn(aborted, convRef.id, failed);
    }
    return chatStarted;
  }

  function autoGrow() {
    const t = $("input");
    t.style.height = "auto";
    t.style.height = Math.min(180, t.scrollHeight) + "px";
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.apiPost = apiPost;

  window.streamRound = streamRound;
  window.releaseBusy = releaseBusy;
  window.send = send;
  window.autoGrow = autoGrow;
})();
