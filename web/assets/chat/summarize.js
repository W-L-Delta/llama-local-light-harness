(function () {
// summarize.js —— 旧历史摘要：把较早的对话压成要点，给上下文腾地方
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
// 只负责「摘要」这一件事；切轮次的下标计算在 pure.js，发送流程在 send.js。

  const COMPRESSOR = "你是一个对话压缩器。把下面的对话压缩成要点，要求：保留事实、数字、结论、"
    + "用户的偏好和明确要求；保留未完成的任务；删掉寒暄和重复。用中文，条目式，不超过 200 字。";

  // 摘要 [from, upto) 这一段。第一次 from=0；之后只把新增的那段并进已有摘要，
  // 避免每轮都把整段历史重新压一遍（那是「越用越慢」的直接原因）。
  // signal：发送流程里点「停止」要能连带取消摘要请求（以前 fetch 不带 signal，
  // 摘要阶段点停止没反应，还会在 await 之后补一条空的「用户中断」占位）。
  async function summarizeHistory(convRef, from, upto, signal) {
    if (signal && signal.aborted) throw abortError("aborted");
    const older = convRef.messages.slice(from, upto)
      .filter((m) => m.role === "user" || m.role === "assistant");
    if (!older.length) return "";
    const lines = older.map((m) => (m.role === "user" ? "用户：" : "助手：") + (m.content || "").slice(0, 1200));
    const prev = from > 0 ? String(convRef.summary || "").trim() : "";
    const body = (prev ? "已有摘要（其中的事实与结论必须保留）：\n" + prev + "\n\n新增对话：\n" : "")
      + lines.join("\n\n");
    const payload = {
      model: modelId,
      messages: [
        { role: "system", content: COMPRESSOR },
        { role: "user", content: body },
      ],
      max_tokens: 900,      // 要留够空间：思考模式会先吃掉几百 token
      temperature: 0.3,
      stream: false,
    };
    const r = await fetch(currentBase() + "/v1/chat/completions", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: signal || undefined,
    });
    if (signal && signal.aborted) throw abortError("aborted");
    if (!r.ok) throw new Error("HTTP " + r.status);
    const j = await r.json();
    if (signal && signal.aborted) throw abortError("aborted");
    return ((j.choices || [])[0] || {}).message?.content?.trim() || "";
  }

  // 占用比例：优先用服务端回报的 prompt 数；没有就用裁剪后的估算。
  function ctxRatio(convRef) {
    const used = convRef.ctxUsed || estimateTokens(convRef, ctxCut(convRef));
    if (!ctxLimit) return 0;
    return used / ctxLimit;
  }

  // 摘要落地：写回摘要与裁剪点，并把 ctxUsed 清零，
  // 让占用环按「裁剪后的历史」重算，而不是停在上一轮的旧数字上。
  function applySummary(convRef, sum, cut) {
    convRef.summary = sum;
    convRef.summaryUpTo = cut;
    convRef.ctxUsed = 0;
    save();
  }

  async function summarizeNow() {
    const convRef = conv();
    if (busy) { toast("等这轮回答结束再摘要"); return; }
    const keep = Math.max(1, Number(chatCfg.sum_keep) || 4);
    const cut = splitIndex(convRef.messages, keep);
    const from = ctxCut(convRef);
    if (cut <= from) { toast("没有可摘要的新内容（保留最近 " + keep + " 轮）"); return; }
    const btn = $("btnSum");
    btn.classList.add("busy");
    btn.textContent = I18N.t("摘要中…");
    try {
      const sum = await summarizeHistory(convRef, from, cut);
      if (!sum) { toast("摘要结果为空，稍后再试"); return; }
      applySummary(convRef, sum, cut);
      await flush(true);
      refreshCtx();
      toast("已压缩前 " + cut + " 条消息（" + sum.length + " 字）");
    } catch (e) {
      toast("摘要失败：" + e.message);
    } finally {
      btn.classList.remove("busy");
      btn.textContent = I18N.t("摘要");
    }
  }

  // 发送前的自动摘要。signal 由发送流程传入：用户点停止时这里要立刻中断，
  // 且每个 await 之后都不能继续往后走（否则会在已中止的请求上继续拼 payload）。
  async function maybeSummarize(convRef, signal) {
    const checkAbort = () => { if (signal && signal.aborted) throw abortError("aborted"); };
    if (chatCfg.summarize === false) return "";
    const keep = Math.max(1, Number(chatCfg.sum_keep) || 4);
    const need = Number(chatCfg.sum_threshold) || 0.5;
    if (ctxRatio(convRef) < need) return convRef.summary || "";
    const cut = splitIndex(convRef.messages, keep);
    const from = ctxCut(convRef);
    if (cut <= from) return convRef.summary || "";   // 没有新的可压，别重复调用模型
    try {
      checkAbort();
      const sum = await summarizeHistory(convRef, from, cut, signal);
      checkAbort();                                    // await 之后：用户可能刚点停止
      if (sum) {
        applySummary(convRef, sum, cut);
        try { await flush(true); } catch (e) {}        // 摘要立即落盘，不等 500ms 防抖
        checkAbort();
        refreshCtx();
      }
      return sum || convRef.summary || "";
    } catch (e) {
      // 中止必须继续往上抛：发送流程要靠它判断「这一轮没真正开始」，
      // 不能吞掉后当成摘要失败返回旧摘要继续发请求。
      if (isAbortError(e)) throw e;
      return convRef.summary || "";
    }
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.summarizeHistory = summarizeHistory;
  window.ctxRatio = ctxRatio;
  window.applySummary = applySummary;
  window.summarizeNow = summarizeNow;
  window.maybeSummarize = maybeSummarize;
})();
