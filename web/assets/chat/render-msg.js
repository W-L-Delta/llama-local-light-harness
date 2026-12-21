(function () {
// render-msg.js —— 消息渲染（气泡、思考过程、用量条、代码复制、重新生成/删除本轮）
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的 import 图。

  function modelAvatar(id) {
    if (!id) return "/skins/icons/default.png";
    if (cfgAvatars[id]) return cfgAvatars[id];
    // 不再按模型家族选图：家族概念已移除，默认图标只有一张
    return "/skins/icons/default.png";
  }

  function userAvatar() {
    return (state && state.settings && state.settings.userAvatar) || "/assets/avatars/user.png";
  }

  // 模型 id → 显示名（控制台「显示名」里配的，没配就用 id）
  function nameFor(id) {
    const t = String(id || "").trim();
    if (!t) return "";
    const c = (modelCatalog || []).find((x) => x.id === t);
    return cfgNames[t] || (c && c.label) || t;
  }

  // 模型有时会把历史里的 [标识] 学过去，或把 </think> 漏进正文，这里清掉
  // （气泡名字行直接用完整显示名 nameFor()，旧 shortModel 已删除，DC-06）。

  // opts.container：批量渲染时传入 DocumentFragment，避免每行都往已经挂载的线程里插
  // （renderChat 一次插入并只滚一次；逐行 scrollBottom 在长会话里会强制 N 次重排）。
  // Markdown 渲染结果按源文本缓存（审计 P3-21）：切换语言/重画长会话时
  // renderChat 会对每条消息重跑 md()，内容没变就没必要重算。
  const ICON_COPY = '<svg class="btn-ico" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="8" y="8" width="11" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h2"/></svg>';
  const ICON_REGEN = '<svg class="btn-ico" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 11a8 8 0 1 0 1 4M20 4v7h-7"/></svg>';
  const ICON_DEL = '<svg class="btn-ico" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3m-8 0 1 13h8l1-13M10 11v5m4-5v5"/></svg>';
  const ICON_OK = '<svg class="btn-ico" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 12 4 4L19 7"/></svg>';
  const ICON_BAD = '<svg class="btn-ico" viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg>';
  const _mdCache = new Map();
  function mdCached(text) {
    const key = String(text || "");
    if (_mdCache.has(key)) return _mdCache.get(key);
    const html = md(key);
    if (_mdCache.size > 200) _mdCache.clear();
    _mdCache.set(key, html);
    return html;
  }

  // 背景图模式下文字的自适应底色块：给每个可见文字片段套一层 span.ink-chip，
  // CSS 再按 bg-ink-* 选固定反色块（深字白块 / 浅字黑块）。只包透明文字，
  // 跳过本来不透明的岛（代码/思考/表头/附件/轨迹/头像）、按钮、数学公式。
  const INK_SKIP = ".ink-chip, pre, code, .code-wrap, details.think, .think, .approve-args, .file-chip, .file-pill, .trace-pill, .av, th, .katex, .katex-display, button, textarea, input, select, option, script, style, noscript";
  function decorateInkChips(root) {
    const app = $("app");
    if (!root || !app || !app.classList.contains("has-model-bg")) return;
    if (!app.classList.contains("bg-ink-light") && !app.classList.contains("bg-ink-dark")) return;
    if (!root.querySelectorAll) return;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const nodes = [];
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      if (!n.nodeValue || !n.nodeValue.trim()) continue;
      const pe = n.parentElement;
      if (!pe || pe.closest(INK_SKIP)) continue;
      nodes.push(n);
    }
    nodes.forEach((node) => {
      const chip = document.createElement("span");
      chip.className = "ink-chip";
      chip.textContent = node.nodeValue;
      node.parentNode.replaceChild(chip, node);
    });
  }

  function addRow(role, text, images, files, reasoning, model, opts) {
    // 新会话首条消息到达时，先把「开始新的对话」空态清掉。以前 streamingConv 守卫
    // 让 renderChat() 直接返回，占位会一直悬在对话上方（审计 P1-3）。
    const threadBox = $("thread");
    const empty = threadBox && threadBox.querySelector(".empty");
    if (empty) empty.remove();
    if (typeof syncWelcomeState === "function") syncWelcomeState();
    const row = document.createElement("div");
    row.className = "row " + role;
    const isUser = role === "user";
    const userName = (state && state.settings && state.settings.userName) || I18N.t("我");
    // 名字行用完整显示名（太长由 CSS 省略号截断）；模型优先用卡上的自定义显示名。
    const label = isUser ? userName : (nameFor(model) || "AI");
    const av = isUser ? userAvatar() : modelAvatar(model);
    // 气泡上方显示"谁在说话"（QQ 群聊的样式）：模型用卡上的显示名，提问方用设置里的名字。
    // 以前 label 只算不渲染，名字只能靠头像的 title 悬停看到。
    row.innerHTML = '<div class="av' + (isUser ? "" : " model") + '" title="'
      + esc(isUser ? userName : (nameFor(model) || "AI") + (model && nameFor(model) !== model ? I18N.t("（{model}）", { model }) : ""))
      + '"><img src="' + esc(av) + '" alt=""></div>'
      + '<div class="body"><div class="name">' + esc(label) + '</div><div class="bub"></div></div>';
    const bub = row.querySelector(".bub");
    bub.innerHTML = mdCached(text || "");
    enhanceCode(bub);   // 代码块加复制按钮
    // 思考过程：只用于显示，绝不回传给模型（见 toApiMessage）
    if (role === "assistant" && reasoning) {
      bub.insertAdjacentHTML("afterbegin", buildThink(reasoning));
    }
    if (files && files.length) {
      const fbox = document.createElement("div");
      fbox.className = "msg-files";
      files.forEach((f) => {
        const c = document.createElement("span");
        c.className = "file-chip";
        c.textContent = "📄 " + I18N.t("{name}（{chars} 字）", { name: f.name, chars: f.chars });
        fbox.appendChild(c);
      });
      bub.appendChild(fbox);
    }
    if (images && images.length) {
      const box = document.createElement("div");
      box.className = "msg-imgs";
      images.forEach((u) => {
        const im = document.createElement("img");
        im.src = u;
        im.addEventListener("click", () => showImage(u));
        box.appendChild(im);
      });
      bub.appendChild(box);
    }
    (opts && opts.container ? opts.container : $("thread")).appendChild(row);
    decorateInkChips(row);
    return bub;
  }

  // 注意：reasoning（思考过程）只存不传。回传会白吃几百到上千 token，
  // 且 DeepSeek 官方建议 reasoning_content 不放进后续 messages。
  // 思考过程落盘上限：避免把超长推演写进会话文件
      // ---------------- 每条回答的用量条 ----------------
  // meta = { p: prompt, c: completion, t: 合计, ms: 本轮耗时, at: 完成时间戳 }
  // 跟 reasoning 一样存进消息对象 → 随会话落盘，刷新/换设备后还在；不会回传给模型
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
    return I18N.t("（用户中断了这一轮）");
  }
  function appendInterruptedMark(bub, msg) {
    if (!bub || bub.querySelector(".interrupted-mark")) return;
    const d = document.createElement("div");
    d.className = "interrupted-mark";
    d.textContent = interruptedNote(msg);
    bub.appendChild(d);
    decorateInkChips(bub);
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
    decorateInkChips(bub);
  }

  // 删除确认期间冻结线程重绘：停止后的异步 reload / 409 冲突都可能正好在确认窗口
  // 打开时调用 renderChat，把正在确认的那一轮（含删除入口）重建成另一版 DOM。
  let pendingTurnDelete = false;

  // 按对象引用找下标；重载后对象换了就用 at + 正文找回原提问，避免删错/静默失效。
  function findTurnIndex(c, target) {
    if (!c || !target) return -1;
    let idx = c.messages.indexOf(target);
    if (idx >= 0) return idx;
    const at = Number(target.at) || 0;
    const text = String(target.content || "");
    for (let i = c.messages.length - 1; i >= 0; i -= 1) {
      const m = c.messages[i];
      if (!m || m.role !== "user") continue;
      if (at && Number(m.at || 0) !== at) continue;
      if (text && String(m.content || "") !== text) continue;
      return i;
    }
    return -1;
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
    decorateInkChips(box);
  }

  // 删除「半路停止」的那一轮：消息由服务端拥有，浏览器只发下标，落库后重载。
  async function deleteInterruptedTurn(userMsg) {
    if (pendingTurnDelete) return;
    if ((typeof window.activeConvBusy === "function" ? window.activeConvBusy() : busy) || !userMsg) return;
    let c = conv();
    if (!c || findTurnIndex(c, userMsg) < 0) return;
    pendingTurnDelete = true;
    let rendered = false;
    try {
      const ok = await confirmDlg(I18N.t("删除这条提问"),
        I18N.t("删掉这条提问、未完成的回答和思考？此操作不可撤销。"));
      if (!ok) return;
      // 确认期间可能刚完成 stop 的重载：重新在当前 state 里找下标，旧对象引用不再可靠。
      c = conv();
      const idx = findTurnIndex(c, userMsg);
      if (idx < 0) {
        toast(I18N.t("删除失败：{msg}", { msg: I18N.t("消息已更新，请重试") }));
        return;
      }
      await window.apiPost("/api/agent/delete", { conv: c.id, index: idx });
      if (typeof window.loadState === "function") await window.loadState();
      renderChat({ force: true });
      rendered = true;
      if (typeof window.renderConvs === "function") window.renderConvs();
      if (typeof refreshCtx === "function") refreshCtx();
      toast(I18N.t("已删除这条提问"));
    } catch (e) {
      toast(I18N.t("删除失败：{msg}", { msg: e && e.message ? e.message : e }));
    } finally {
      pendingTurnDelete = false;
      if (!rendered && typeof renderChat === "function") renderChat({ force: true });
    }
  }

  // canDelete 默认跟 isLast 一致；中断的最后一轮要能删但不能重新生成，
  // 所以单独给一个开关（实测反馈：中途停止后没有删除入口了）。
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
    decorateInkChips(box);
  }

  // 给渲染出来的代码块加「复制」按钮（放在代码块上方单独一行；innerHTML 重绘后要重新加）
  function enhanceCode(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll("pre").forEach((pre) => {
      if (pre.parentElement && pre.parentElement.classList.contains("code-wrap")) return;
      const code = pre.querySelector("code");
      if (!code || !code.textContent.trim()) return;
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
    decorateInkChips(root);
  }

  // 工具输出截断/预算已服务端化（panel/agent/executor.py）；旧 clipToolOutput /
  // toolBudgetLeft 已删除（DC-02）。

  // 最后一轮是否真正收尾：末尾必须有最终 assistant 消息（带落库 meta、无 tool_calls、
  // 未被中断/失败）。工具调用链停在 assistant.tool_calls 或 tool 回执时没有 assistant
  // 元信息可挂「删除本轮」，必须在最后一条用户提问上给删除入口（这次实测的缺口）。
  function lastTurnCompleted(c) {
    const ms = c && c.messages ? c.messages : [];
    const tail = ms[ms.length - 1];
    return !!(tail && tail.role === "assistant" && !tail.tool_calls
      && !tail.interrupted && !tail.failed && tail.meta);
  }

  // 「重新生成」和「删除本轮」都只作用于最后一轮：中间的轮次一动，后面的 tool_calls 配对就断了
  function lastUserIndex(c) {
    for (let i = c.messages.length - 1; i >= 0; i--) {
      if (c.messages[i].role === "user") return i;
    }
    return -1;
  }
  async function regenerateAnswer() {
    if (typeof window.activeConvBusy === "function" ? window.activeConvBusy() : busy) return;
    const c = conv();
    const ui = lastUserIndex(c);
    if (ui < 0) return;
    // 与迁移前的顺序一致：**先把旧回答从视图里去掉，再重新生成**（旧实现是
    // `splice(ui + 1)` → `renderChat()` → `send({regen:true})`）。服务端在 regen
    // 分支里也会 `drop_after_last_user()`，两边各管各的：浏览器只同步视图、不保存，
    // 避免又变成浏览器整包写会话。
    c.messages.splice(ui + 1);      // 丢掉这轮的回答（含工具消息），提问保留
    if (typeof renderChat === "function") renderChat();
    await send({ regen: true });
  }
  async function deleteRound() {
    if (pendingTurnDelete) return;
    if (typeof window.activeConvBusy === "function" ? window.activeConvBusy() : busy) return;
    let c = conv();
    if (!c || lastUserIndex(c) < 0) return;
    pendingTurnDelete = true;
    let rendered = false;
    try {
      const ok = await confirmDlg(I18N.t("删除这一轮"), I18N.t("删掉这一轮的提问和回答？此操作不可撤销。"));
      if (!ok) return;
      c = conv();
      if (!c || lastUserIndex(c) < 0) return;
      await window.apiPost("/api/agent/delete", { conv: c.id });
      if (typeof window.loadState === "function") await window.loadState();
      renderChat({ force: true });
      rendered = true;
      if (typeof window.renderConvs === "function") window.renderConvs();
      if (typeof refreshCtx === "function") refreshCtx();
      toast(I18N.t("已删除这一轮"));
    } catch (e) {
      toast(I18N.t("删除失败：{msg}", { msg: e && e.message ? e.message : e }));
    } finally {
      pendingTurnDelete = false;
      if (!rendered && typeof renderChat === "function") renderChat({ force: true });
    }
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
      const note = I18N.t("（用户中断了这一轮，上面的回答没有写完）");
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
  // 会话级线程缓存：切走一个还在流式回答的会话时，把它的 DOM（含实时气泡和
  // 新发的提问气泡）整体摘下；切回来时原样挂上。气泡节点引用不变，事件继续
  // 往同一个节点写，不需要重建服务端历史。后台流结束时丢弃缓存。
  let renderedConv = "";
  const threadCache = new Map();
  const threadScroll = new Map();
  const isConvBusy = (id) => (typeof window.convBusy === "function" ? window.convBusy(id) : false);
  function stashThread(convId) {
    const box = $("thread");
    if (!box || !convId || !isConvBusy(convId)) return;
    const frag = document.createDocumentFragment();
    while (box.firstChild) frag.appendChild(box.firstChild);
    threadCache.set(convId, frag);
    const sc = $("chatScroll");
    if (sc) threadScroll.set(convId, sc.scrollTop);
  }
  function discardThreadCache(convId) {
    const id = String(convId || "");
    threadCache.delete(id);
    threadScroll.delete(id);
  }
  function restoreThread(convId, box) {
    const frag = threadCache.get(convId);
    if (!frag) return false;
    box.innerHTML = "";
    box.appendChild(frag);
    decorateInkChips(box);
    threadCache.delete(convId);
    const sc = $("chatScroll");
    const s = (typeof window.streamForConv === "function") ? window.streamForConv(convId) : null;
    const saved = threadScroll.get(convId);
    threadScroll.delete(convId);
    if (sc) sc.scrollTop = (s && s.follow === false && typeof saved === "number")
      ? saved : sc.scrollHeight;
    return true;
  }

  function renderChat(opts) {
    // 删除确认期间的异步 reload/409 冲突不能重建线程，否则确认窗口背后的
    // 中断回答和「删除」入口会瞬间消失；确认/取消完成后再用 force 重绘。
    if (pendingTurnDelete && !(opts && opts.force)) return;
    const activeId = (state && conv()) ? String(conv().id) : "";
    // 当前会话自身在流式输出：保留实时气泡，不要重建线程。
    // renderedConv 为空时也可能刚由 agentSend 建好行、init 的首次 renderAll 才到
    // （浏览器冒烟/快速点击会撞到），此时同样不能拿空会话把实时泡泡擦掉。
    if (isConvBusy(activeId) && (!renderedConv || String(renderedConv) === activeId)) return;
    // 从另一个还在输出的会话切走：先把那个线程整体摘下（不重建实时气泡）。
    if (renderedConv && String(renderedConv) !== activeId && isConvBusy(renderedConv)) {
      stashThread(renderedConv);
    }
    const box = $("thread");
    if (isConvBusy(activeId) && threadCache.has(activeId)) {
      restoreThread(activeId, box);
      renderedConv = activeId;
      return;
    }
    box.innerHTML = "";
    const c = conv();
    if (!c.messages.length) {
      box.innerHTML = '<div class="empty welcome">' +
        '<img class="welcome-mark" src="/assets/app.png" alt="" aria-hidden="true" draggable="false">' +
        '<div class="welcome-eyebrow">' + esc(I18N.t("本地 · 私密 · LLAMA.CPP")) + '</div>' +
        '<b>' + esc(I18N.t("你好，这里是 TL Harness")) + '</b>' +
        '<p>' + esc(I18N.t("在下面输入问题，或把文件拖进来开始对话。")) + '</p>' +
        '</div>';
      renderedConv = activeId;
      syncWelcomeState();
      decorateInkChips(box);
      return;
    }
    // 批量插入（P2-12）：行先进 DocumentFragment，末尾一次 append + 一次滚到底，
    // 不再每加一行就强制 scrollBottom（长会话/长回答会让滚动和布局反复抖动）。
    const frag = document.createDocumentFragment();
    const lastUser = lastUserIndex(c);
    c.messages.forEach((m, i) => {
      if (m.role === "tool" || m.role === "system") return;
      // W8-03：这一轮请求前权限/工具变了，模型已经收到新的工具列表（标记随提问落库）
      if (m.role === "user" && m.perm_changed) {
        const sep = document.createElement("div");
        sep.className = "perm-sep";
        sep.textContent = I18N.t("工具权限已更新，已提醒模型");
        frag.appendChild(sep);
      }
      const hasText = !!(m.content && m.content.trim());
      const bub = (m.tool_calls && !hasText && !m.reasoning)
        ? null : addRow(m.role, m.content, m.images, m.files, m.reasoning, m.model || c.model || "",
                        { container: frag });
      // 失败原因要显示在用量条上面（P2-9）：刷新后仍能一眼看到「为什么没回答」
      if (bub && m.failed) appendFailureMark(bub, m);
      // 历史回答：用量条跟思考过程一样从消息里恢复（只有最后一条显示重新生成/删除）；
      // 被中断的那条不提供重新生成，删除入口放在对应的提问上
      if (bub && m.role === "assistant" && m.meta) {
        appendMsgMeta(bub, m.meta, m.content,
          i === c.messages.length - 1 && !m.interrupted,   // 中断的最后一轮不给「重新生成」
          i === c.messages.length - 1);                     // 但「删除本轮」要有
      }
      if (bub && m.role === "user") {
        const next = c.messages[i + 1];
        // 末尾只有提问（停止时回答占位没落成/已被删）也算未完成，仍要给删除入口。
        const dangling = !next && i === c.messages.length - 1;
        const unfinished = i === lastUser && !lastTurnCompleted(c);
        appendUserMeta(bub, m, dangling || unfinished || !!(next && next.role === "assistant"
          && (next.interrupted || next.failed)));
      }
      if (bub && m.interrupted) appendInterruptedMark(bub, m);
      if (m.role === "assistant" && Array.isArray(m.created)) m.created.forEach((f) => renderFilePill(frag, f));
      if (m.tool_calls) {
        m.tool_calls.forEach((tc) => {
          const tr = c.messages.slice(i + 1).find((x) => x.role === "tool" && x.tool_call_id === tc.id);
          renderTrace(bub, tc, tr ? tr.content : "", frag);
        });
      }
    });
    box.appendChild(frag);
    renderedConv = activeId;
    syncWelcomeState();
    decorateInkChips(box);
    if (!(opts && opts.noScroll) && !isConvBusy(activeId)) scrollBottom();
  }
  // 欢迎空态（磨砂氛围 + 彭罗斯三角）只看会话是否为空，与有没有模型卡背景无关；
  // has-model-bg 只是让样式知道该把背景图模糊成磨砂（而不是盖主题渐变）。
  // 有一条消息就撤掉 welcome-empty，背景图从模糊渐变回清晰。skins.js 在背景变化时也会调用这里。
  function syncWelcomeState() {
    const app = $("app"), thread = $("thread");
    if (!app || !thread) return;
    app.classList.toggle("welcome-empty", !!thread.querySelector(".empty"));
    app.classList.toggle("has-model-bg", !!window.__hasModelBackground);
  }
  function scrollBottom() { const c = $("chatScroll"); if (c) c.scrollTop = c.scrollHeight; }
  // 流式跟随：只有操作者没有往上翻（stream.follow 未被滚动监听器关掉）且看的
  // 正是这个会话时才滚；后台会话或正在读旧回答时绝不抢滚动条。
  function scrollStream(convId) {
    const id = String(convId || "");
    const s = (typeof window.streamForConv === "function") ? window.streamForConv(id) : null;
    if (!s || s.follow === false) return;
    const c = (window.conv && window.conv()) || null;
    if (!c || String(c.id) !== id) return;
    const box = $("chatScroll");
    if (box) box.scrollTop = box.scrollHeight;
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.modelAvatar = modelAvatar;
  window.userAvatar = userAvatar;
  window.nameFor = nameFor;
  window.addRow = addRow;
  window.copyText = copyText;
  window.appendMsgMeta = appendMsgMeta;
  window.appendUserMeta = appendUserMeta;
  window.appendInterruptedMark = appendInterruptedMark;
  window.failureNote = failureNote;
  window.appendFailureMark = appendFailureMark;
  window.decorateInkChips = decorateInkChips;
  window.deleteInterruptedTurn = deleteInterruptedTurn;
  window.enhanceCode = enhanceCode;
  window.lastUserIndex = lastUserIndex;
  window.regenerateAnswer = regenerateAnswer;
  window.deleteRound = deleteRound;
  window.toApiMessage = toApiMessage;
  window.renderChat = renderChat;
  window.syncWelcomeState = syncWelcomeState;
  // 回答结束后滚到哪：设置里可选「回答最底部」（默认）或「回答开头」。
  function scrollAfterReply(convId, allowScroll) {
    if (convId && window.conv && window.conv() && String(window.conv().id) !== String(convId)) return;
    if (allowScroll === false) return;
    const mode = (window.state && window.state.settings
      && window.state.settings.scrollAfterReply) || "bottom";
    if (mode === "top") {
      const rows = document.querySelectorAll("#thread .row.assistant");
      const last = rows[rows.length - 1];
      if (last && typeof last.scrollIntoView === "function") {
        last.scrollIntoView({ block: "start", behavior: "smooth" });
      }
      return;
    }
    scrollBottom();
  }

  window.scrollBottom = scrollBottom;
  window.scrollStream = scrollStream;
  window.scrollAfterReply = scrollAfterReply;
  window.discardThreadCache = discardThreadCache;
})();
