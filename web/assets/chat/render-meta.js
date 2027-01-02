(function () {
// render-meta.js —— 消息底栏/用量条、复制、失败与中断标注、代码块增强、回传消息整形
// 说明：从 render-msg.js 拆出；先于 render-msg.js 加载，render-msg 的 addRow/renderChat 在运行时调用这里的全局。

  const ICON_COPY = '<svg class="btn-ico" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="8" y="8" width="11" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h2"/></svg>';
  const ICON_REGEN = '<svg class="btn-ico" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 11a8 8 0 1 0 1 4M20 4v7h-7"/></svg>';
  const ICON_DEL = '<svg class="btn-ico" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3m-8 0 1 13h8l1-13M10 11v5m4-5v5"/></svg>';
  const ICON_OK = '<svg class="btn-ico" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 12 4 4L19 7"/></svg>';
  const ICON_BAD = '<svg class="btn-ico" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg>';

      async function copyText(text) {
    const t = String(text || "");
    if (!t) return false;
    try { await navigator.clipboard.writeText(t); return true; } catch (e) { /* 回退 */ }
    try {
      const ta = document.createElement("textarea");
      ta.value = t;
      ta.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return !!ok;
    } catch (e) { return false; }
  }

  // 一轮被中断（点停止 / 模型半路断开）：气泡里补一句，历史里也留了 assistant 占位
  function interruptedNote(msg) {
    if (msg && msg.failure) return I18N.t("（生成中断，回答不完整）");
    return I18N.t("（操作者中断了这一轮）");
  }
  function appendInterruptedMark(bub, msg) {
    if (!bub || bub.querySelector(".interrupted-mark")) return;
    const d = document.createElement("div");
    d.className = "interrupted-mark";
    d.textContent = interruptedNote(msg);
    bub.appendChild(d);
  }

  // 请求失败（非操作者中止）：气泡里显示落库的失败原因；刷新后按消息里的 failure 重画。
  // 输出被截断（工具调用参数不完整）时补一句「怎么办」——迁移前在 catch 里按同一组关键词判断。
  const FAILURE_TRUNCATED_RE = /parse tool call|parse_error|missing closing quote|truncat/i;
  function failureNote(msg) {
    return I18N.t("请求失败：{msg}", { msg: String((msg && msg.failure) || "").slice(0, 600) });
  }
  function failureHint(msg) {
    const text = String((msg && msg.failure) || "");
    if (!FAILURE_TRUNCATED_RE.test(text)) return "";
    const n = typeof window.maxtokFor === "function"
      ? window.maxtokFor(msg.model || window.modelId) : "";
    return I18N.t("看起来是模型输出被截断（单次生成上限 {n} token），工具调用参数不完整。可以把任务拆小（例如分章写入），或点输入区的单轮上限按钮调大。", { n: n });
  }
  function appendFailureMark(bub, msg) {
    if (!bub || !msg || bub.querySelector(".failure-mark")) return;
    const d = document.createElement("div");
    d.className = "failure-mark";
    d.textContent = failureNote(msg);
    bub.appendChild(d);
    const hint = failureHint(msg);
    if (hint) {
      const h = document.createElement("div");
      h.className = "failure-hint";
      h.textContent = hint;
      bub.appendChild(h);
    }
  }

  // 提问消息底栏：发出时间 + 复制；只有被中断的那一轮才多一个「删除这条提问」
  // `interruptedRound` 由 renderChat 推导（下一条 assistant 是否 interrupted/failed），
  // 不再只依赖服务端给提问打的标记——断线时那个标记可能来不及写。
  function appendUserMeta(bub, msg, interruptedRound) {
    if (!bub || !msg) return;
    const box = document.createElement("div");
    box.className = "umsg-meta";
    const at = Number(msg.at) || 0;
    box.innerHTML =
      (at ? '<span class="atime" title="' + esc(I18N.t("发出时间")) + '">' + fmtClock(at) + "</span>" : "")
      + '<button class="copy" type="button" title="' + esc(I18N.t("复制这条提问的原文")) + '">' + ICON_COPY + " " + esc(I18N.t("复制")) + "</button>"
      + ((msg.interrupted || interruptedRound)
        ? '<button class="act delq" type="button" title="' + esc(I18N.t("删除这条提问和未完成的回答，避免污染上下文")) + '">' + ICON_DEL + " "
          + esc(I18N.t("删除这条提问")) + "</button>"
        : "");
    const copy = box.querySelector(".copy");
    if (copy) {
      copy.addEventListener("click", async () => {
        const ok = await copyText(msg.content);
        copy.classList.toggle("ok", ok);
        copy.innerHTML = (ok ? ICON_OK : ICON_BAD) + " " + esc(I18N.t(ok ? "已复制" : "复制失败"));
        clearTimeout(copy._t);
        copy._t = setTimeout(() => {
          copy.innerHTML = ICON_COPY + " " + esc(I18N.t("复制"));
          copy.classList.remove("ok");
        }, 1500);
      });
    }
    const del = box.querySelector(".delq");
    if (del) del.addEventListener("click", () => deleteInterruptedTurn(msg));
    bub.appendChild(box);
  }

      // ---------------- 每条回答的用量条 ----------------
  // meta = { p: prompt, c: completion, t: 合计, ms: 本轮耗时, at: 完成时间戳 }
  // 跟 reasoning 一样存进消息对象 → 随会话落盘，刷新/换设备后还在；不会回传给模型
  // canDelete 默认跟 isLast 一致；中断的最后一轮要能删但不能重新生成，
  // 所以单独给一个开关（实测：中途停止后没有删除入口了）。
  function appendMsgMeta(bub, meta, text, isLast, canDelete) {
    if (canDelete === undefined) canDelete = isLast;
    if (!bub || !meta) return;
    // ⚡ 与 tok/s 都只用 completion：prompt 另计，避免把总数和纯解码速度并排误解。
    const totalTok = Math.max(0, Number(meta.t) || 0);
    const pTok = Number(meta.p) || 0;
    const cTok = Number(meta.c) || 0;
    const tok = cTok > 0 ? cTok : totalTok;
    const ms = Math.max(0, Number(meta.ms) || 0);
    // 优先用落库时算好的解码速度（不含 prompt 预填充/工具往返）；老消息回退到旧口径
    const spd = Number(meta.spd) > 0 ? Number(meta.spd)
      : ((Number(meta.c) > 0 && ms > 0) ? (Number(meta.c) / (ms / 1000)) : 0);
    const spdTitle = Number(meta.spd) > 0
      ? I18N.t("completion ÷ 解码耗时（不含 prompt 预填充与工具往返）")
      : I18N.t("completion ÷ 本轮耗时（旧消息：可能含预填充）");
    const ended = meta.terminated_by && typeof meta.terminated_by === "object"
      ? meta.terminated_by : null;
    const stopLabel = ended && ended.kind === "guard_stop"
      ? I18N.t("已停止：连续无进展")
      : (ended && ended.kind === "budget_exhausted" ? I18N.t("已停止：预算用尽") : "");
    const totals = meta.usage_total && typeof meta.usage_total === "object" ? meta.usage_total : null;
    const tRounds = Number(totals && totals.rounds) || 0;
    const tPrompt = Number(totals && totals.prompt_tokens) || 0;
    const tComp = Number(totals && totals.completion_tokens) || 0;
    const tTotal = Math.max(0, Number(totals && totals.total_tokens) || (tPrompt + tComp));
    const tCached = Number(totals && totals.cached_tokens) || 0;
    const tPeak = Number(totals && totals.peak_prompt_tokens) || 0;
    const totalTitle = tRounds ? I18N.t("本回合累计（{n} 轮）：prompt {p} · completion {c} · 缓存 {k} · 峰值 {peak}",
      { n: tRounds, p: tPrompt, c: tComp, k: tCached, peak: tPeak }) : "";
    const totalLabel = tRounds ? I18N.t("合计 {t} tok · {n} 轮 · 峰值 {peak}",
      { t: fmtTok(tTotal), n: tRounds, peak: fmtTok(tPeak) }) : "";
    const box = document.createElement("div");
    box.className = "amsg-meta";
    box.innerHTML =
      '<button class="copy" type="button" title="' + esc(I18N.t("复制这条回答的原文")) + '">' + ICON_COPY + " "
      + esc(I18N.t("复制")) + "</button>"
      // 只有最后一条回答能重新生成/删除：中间的轮次一改，后面的对话和工具调用就接不上了
      + (isLast ? '<button class="act regen" type="button" title="' + esc(I18N.t("重新生成这条回答"))
                  + '">' + ICON_REGEN + " " + esc(I18N.t("重新生成")) + "</button>" : "")
      + (canDelete ? '<button class="act del" type="button" title="' + esc(I18N.t("删除这一轮（提问+回答）"))
                  + '">' + ICON_DEL + " " + esc(I18N.t("删除本轮")) + "</button>" : "")
      + (tok ? '<span class="tok" title="' + esc(I18N.t("⚡ 为 completion tokens（{c}）；prompt {p} 另计", { p: pTok, c: cTok }))
              + '">⚡ ' + fmtTok(tok) + " tok</span>" : "")
      + (spd ? '<span class="spd" title="' + esc(spdTitle) + '">' + spd.toFixed(1) + " tok/s</span>" : "")
      + (totalLabel ? '<span class="utotal" title="' + esc(totalTitle) + '">' + esc(totalLabel) + "</span>" : "")
      + (stopLabel ? '<span class="stop-reason" title="' + esc(String(ended.reason || ""))
              + '">' + esc(stopLabel) + "</span>" : "")
      + '<span class="spacer"></span>'
      + (meta.at ? '<span class="atime" title="' + esc(I18N.t("回答完成时间")) + '">' + fmtClock(meta.at) + "</span>" : "");
    const btn = box.querySelector(".copy");
    if (btn) {
      btn.addEventListener("click", async () => {
        const ok = await copyText(text);
        btn.classList.toggle("ok", ok);
        btn.innerHTML = (ok ? ICON_OK : ICON_BAD) + " " + esc(I18N.t(ok ? "已复制" : "复制失败"));
        clearTimeout(btn._t);
        btn._t = setTimeout(() => {
          btn.innerHTML = ICON_COPY + " " + esc(I18N.t("复制"));
          btn.classList.remove("ok");
        }, 1500);
      });
    }
    const regen = box.querySelector(".regen");
    if (regen) regen.addEventListener("click", () => regenerateAnswer());
    const del = box.querySelector(".del");
    if (del) del.addEventListener("click", () => deleteRound());
    bub.appendChild(box);
  }

  // 给渲染出来的代码块加「复制」按钮（放在代码块上方单独一行；innerHTML 重绘后要重新加）
  function enhanceCode(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll("pre").forEach((pre) => {
      if (pre.parentElement && pre.parentElement.classList.contains("code-wrap")) return;
      const code = pre.querySelector("code");
      if (!code) return;   // 空代码块也套上标题行/复制按钮，避免只剩 27px 空白条
      const wrap = document.createElement("div");
      wrap.className = "code-wrap";
      const head = document.createElement("div");
      head.className = "code-head";
      const btn = document.createElement("button");
      btn.className = "code-copy";
      btn.type = "button";
      btn.textContent = I18N.t("复制");
      btn.title = I18N.t("复制这段代码");
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const ok = await copyText(code.textContent.replace(/\n$/, ""));
        btn.classList.toggle("ok", ok);
        btn.textContent = ok ? I18N.t("已复制") : I18N.t("复制失败");
        clearTimeout(btn._t);
        btn._t = setTimeout(() => { btn.textContent = I18N.t("复制"); btn.classList.remove("ok"); }, 1400);
      });
      head.appendChild(btn);
      wrap.appendChild(head);
      pre.replaceWith(wrap);
      wrap.appendChild(pre);
      const langCls = Array.from(code.classList || []).find((c) => c.indexOf("lang-") === 0);
      if (langCls && !/lang-(plain|text|auto)$/.test(langCls)) {
        const label = document.createElement("span");
        label.className = "code-lang";
        label.textContent = langCls.slice(5).toUpperCase();
        head.insertBefore(label, btn);
      }
    });
  }

  // 这个会话里参与过的模型（去重，含当前选中的）

  // 多模型会话：给每条助手消息加 [模型名] 前缀，让当前模型知道哪句是谁说的
  function toApiMessage(m, tag) {
    const withTag = (msg) => {
      // 已移除多模型会话：不再给助手消息加 [模型名] 前缀
      return msg;
    };
    if (m.role === "tool") return { role: "tool", tool_call_id: m.tool_call_id, content: m.content };
    if (m.role === "assistant" && m.interrupted) {
      // 让模型知道这一轮没说完：半截回答后面补一句说明，空回答就只留占位
      const base = String(m.content || "").trim();
      const note = I18N.t("（操作者中断了这一轮，上面的回答没有写完）");
      return { role: "assistant", content: base ? base + "\n\n" + note : note };
    }
    if (m.role === "assistant" && m.failed) {
      // 请求失败落库的占位：把失败原因简要告诉模型，避免历史里出现一条空回答
      const base = String(m.content || "").trim();
      const note = I18N.t("（上一次生成请求失败：{msg}）", { msg: String(m.failure || "").slice(0, 200) });
      return { role: "assistant", content: base ? base + "\n\n" + note : note };
    }
    if (m.role === "assistant" && m.tool_calls) {
      return { role: "assistant", content: m.content || "", tool_calls: m.tool_calls };
    }
    if (!m.images || !m.images.length) {
      const msg = { role: m.role, content: m.content };
      return withTag(msg);
    }
    const parts = [];
    if (m.content) parts.push({ type: "text", text: m.content });
    m.images.forEach((u) => parts.push({ type: "image_url", image_url: { url: u } }));
    return withTag({ role: m.role, content: parts });
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.copyText = copyText;
  window.appendMsgMeta = appendMsgMeta;
  window.appendUserMeta = appendUserMeta;
  window.appendInterruptedMark = appendInterruptedMark;
  window.failureNote = failureNote;
  window.appendFailureMark = appendFailureMark;
  window.enhanceCode = enhanceCode;
  window.toApiMessage = toApiMessage;
})();
