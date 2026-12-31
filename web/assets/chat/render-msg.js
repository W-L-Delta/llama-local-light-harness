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

  // 模型 id → 聊天显示名（控制台「显示名」里配的）：只用于消息气泡头像旁的名字行/头像 title。
  // 控制台模型卡、右栏标题、模型下拉、侧栏状态标题和 toast 都用 modelNameFor() 的真实模型名。
  function nameFor(id) {
    const t = String(id || "").trim();
    if (!t) return "";
    const c = (modelCatalog || []).find((x) => x.id === t);
    return cfgNames[t] || (c && c.label) || t;
  }

  // 模型 id → 真实模型名（卡片 label，回退 id）：除气泡名字行外的聊天页位置用这个。
  function modelNameFor(id) {
    const t = String(id || "").trim();
    if (!t) return "";
    const c = (modelCatalog || []).find((x) => x.id === t);
    return (c && c.label) || t;
  }

  // 模型有时会把历史里的 [标识] 学过去，或把 </think> 漏进正文，这里清掉
  // （气泡名字行直接用完整显示名 nameFor()，旧 shortModel 已删除）。

  // opts.container：批量渲染时传入 DocumentFragment，避免每行都往已经挂载的线程里插
  // （renderChat 一次插入并只滚一次；逐行 scrollBottom 在长会话里会强制 N 次重排）。
  // Markdown 渲染结果按源文本缓存：切换语言/重画长会话时
  // renderChat 会对每条消息重跑 md()，内容没变就没必要重算。
  const _mdCache = new Map();
  function mdCached(text) {
    // showSpaces 改变代码块缩进点渲染：缓存键必须带上它，否则已有气泡不刷新。
    const src = String(text || "");
    const key = (state && state.settings && state.settings.showSpaces === false ? "0" : "1") + "|" + src;
    if (_mdCache.has(key)) return _mdCache.get(key);
    const html = md(src);
    if (_mdCache.size > 200) _mdCache.clear();
    _mdCache.set(key, html);
    return html;
  }

  // ---- 重绘/定稿时保留聊天文字选区 ----
  // 回答结束 reloadAfterTurn → renderChat() 会整线程重建；流式气泡 finalizeRound() 也会
  // 整块替换 innerHTML。DOM 被替换后浏览器会清空选区（选中文字复制时来不及复制）。
  // 这里在替换前记下选区在 root 文本里的偏移 + 选中文字，替换后按文本位置恢复。
  function _selectionOffset(root, node, offset) {
    try {
      const doc = root.ownerDocument || document;
      if (node && node.nodeType === 3) {
        const walker = doc.createTreeWalker(root, 4);
        let total = 0, t;
        while ((t = walker.nextNode())) {
          if (t === node) return total + Math.min(offset, (t.nodeValue || "").length);
          total += (t.nodeValue || "").length;
        }
        return null;
      }
      // 元素/文档边界（如 selectNodeContents / 三击整段）：用 Range 取边界前的文本长度
      const r = doc.createRange();
      r.setStart(root, 0);
      r.setEnd(node, offset);
      return String(r.cloneContents().textContent || "").length;
    } catch (e) { return null; }
  }

  function _selectionPointAt(root, target, forEnd) {
    try {
      const doc = root.ownerDocument || document;
      const walker = doc.createTreeWalker(root, 4);
      let total = 0, t, last = null;
      while ((t = walker.nextNode())) {
        const len = (t.nodeValue || "").length;
        const end = total + len;
        if (target < end) return { node: t, offset: Math.max(0, target - total) };
        // 边界落在两个文本节点之间：起点尽量放进后一个节点，终点留在前一个节点末尾。
        // 否则跨块选区（如整段 selectNodeContents）恢复后 Range.toString() 会多出块间换行。
        if (target === end && forEnd) return { node: t, offset: len };
        total = end;
        last = t;
      }
      return last ? { node: last, offset: (last.nodeValue || "").length } : null;
    } catch (e) { return null; }
  }

  function captureSelection(root) {
    try {
      if (!root) return null;
      const doc = root.ownerDocument || document;
      const win = doc.defaultView || window;
      const sel = win.getSelection ? win.getSelection() : null;
      if (!sel || !sel.rangeCount || sel.isCollapsed) return null;
      const range = sel.getRangeAt(0);
      if (!root.contains(range.startContainer) || !root.contains(range.endContainer)) return null;
      const start = _selectionOffset(root, range.startContainer, range.startOffset);
      const end = _selectionOffset(root, range.endContainer, range.endOffset);
      if (start == null || end == null || end <= start) return null;
      const text = String(root.textContent || "").slice(start, end);
      return text ? { start, end, text } : null;
    } catch (e) { return null; }
  }

  function _selectionInRoot(root) {
    try {
      if (!root) return false;
      const doc = root.ownerDocument || document;
      const win = doc.defaultView || window;
      const sel = win.getSelection ? win.getSelection() : null;
      if (!sel || !sel.rangeCount || sel.isCollapsed) return false;
      const range = sel.getRangeAt(0);
      if (root.contains(range.startContainer) || root.contains(range.endContainer)) return true;
      return !!(range.intersectsNode && range.intersectsNode(root));
    } catch (e) { return false; }
  }

  function selectionTouches(node) {
    try {
      if (!node) return false;
      const doc = node.ownerDocument || document;
      const win = doc.defaultView || window;
      const sel = win.getSelection ? win.getSelection() : null;
      if (!sel || !sel.rangeCount || sel.isCollapsed) return false;
      const range = sel.getRangeAt(0);
      if (range.intersectsNode) return range.intersectsNode(node);
      return !!(node.contains(range.startContainer) || node.contains(range.endContainer));
    } catch (e) { return false; }
  }

  // 选区还压着某块 DOM 时，先别替换/删除它（保留原始节点供复制），等选区收起再执行。
  // 这是「含 markdown 标记的流式原文」的关键：定稿会去掉 ** / ` 等标记，任何按文字恢复
  // 都找不回原选区；只有延迟定稿、等复制完/点别处再替换才无损。
  const _selectionDeferred = [];

  function deferSelectionAction(node, fn) {
    if (typeof fn !== "function") return false;
    if (!selectionTouches(node)) { fn(); return false; }
    _selectionDeferred.push({ node, fn });
    return true;
  }

  function _flushSelectionDeferred() {
    for (let i = 0; i < _selectionDeferred.length;) {
      const item = _selectionDeferred[i];
      if (selectionTouches(item.node)) { i += 1; continue; }
      _selectionDeferred.splice(i, 1);
      try { if (item.node && item.node.isConnected) item.fn(); } catch (e) { /* 单条失败不影响其它 */ }
    }
  }

  function restoreSelection(root, snap) {
    try {
      if (!root || !snap || !snap.text) return false;
      const all = String(root.textContent || "");
      let start = -1;
      // 首选原偏移（回答追加在选区之后时完全精确）；内容被 markdown 重排则找最近的选中文字。
      if (all.substr(snap.start, snap.text.length) === snap.text) {
        start = snap.start;
      } else {
        let idx = all.indexOf(snap.text, 0), best = -1, dist = Infinity;
        while (idx >= 0) {
          const d = Math.abs(idx - snap.start);
          if (d < dist) { dist = d; best = idx; }
          idx = all.indexOf(snap.text, idx + 1);
        }
        start = best;
      }
      if (start < 0) return false;
      const a = _selectionPointAt(root, start, false);
      const b = _selectionPointAt(root, start + snap.text.length, true);
      if (!a || !b) return false;
      const doc = root.ownerDocument || document;
      const win = doc.defaultView || window;
      const sel = win.getSelection ? win.getSelection() : null;
      if (!sel) return false;
      const range = doc.createRange();
      range.setStart(a.node, a.offset);
      range.setEnd(b.node, b.offset);
      sel.removeAllRanges();
      sel.addRange(range);
      return true;
    } catch (e) { return false; }
  }

  function addRow(role, text, images, files, reasoning, model, opts) {
    // 新会话首条消息到达时，先把「开始新的对话」空态清掉。以前 streamingConv 守卫
    // 让 renderChat() 直接返回，占位会一直悬在对话上方。
    const threadBox = $("thread");
    const empty = threadBox && threadBox.querySelector(".empty");
    if (empty) empty.remove();
    if (typeof syncWelcomeState === "function") syncWelcomeState();
    const row = document.createElement("div");
    row.className = "row " + role;
    if (opts && opts.msgIndex !== undefined) row.dataset.msgIndex = String(opts.msgIndex);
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
    return bub;
  }

  // 注意：reasoning（思考过程）只存不传。回传会白吃几百到上千 token，
  // 且 DeepSeek 官方建议 reasoning_content 不放进后续 messages。
  // 思考过程落盘上限：避免把超长推演写进会话文件
  // 消息底栏/用量条、复制、失败与中断标注、代码块增强、回传消息整形已拆到 render-meta.js（本文件之前加载）。

  // 删除确认期间冻结线程重绘：停止后的异步 reload / 409 冲突都可能正好在确认窗口
  // 打开时调用 renderChat，把正在确认的那一轮（含删除入口）重建成另一版 DOM。
  let pendingTurnDelete = false;
  // 操作者正选中聊天文字时，renderChat 先不重建；等选区收起（复制完/点别处）再补一次重绘。
  let pendingChatRender = false;

  function flushDeferredChatRender() {
    if (!pendingChatRender) return;
    if (window.activeConvBusy && window.activeConvBusy()) return;
    const box = $("thread");
    if (_selectionInRoot(box)) return;
    const top = box ? box.scrollTop : null;
    pendingChatRender = false;
    renderChat({ noScroll: true });
    if (box && top != null) box.scrollTop = top;
    _flushSelectionDeferred();
  }

  if (typeof document !== "undefined" && document.addEventListener) {
    document.addEventListener("selectionchange", () => {
      if (pendingChatRender) flushDeferredChatRender();
      _flushSelectionDeferred();
    });
  }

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

  // 工具输出截断/预算已服务端化（panel/agent/executor.py）；旧 clipToolOutput / toolBudgetLeft 已删除。

  // 最后一轮是否真正收尾：末尾必须有最终 assistant 消息（带落库 meta、无 tool_calls、
  // 未被中断/失败）。工具调用链停在 assistant.tool_calls 或 tool 回执时没有 assistant
  // 元信息可挂「删除本轮」，必须在最后一条提问上给删除入口。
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
    // 同一会话且操作者正选中聊天文字：先别重建 DOM（markdown 定稿会去掉 ** 等标记，按文字
    // 恢复找不回原文）；等选区收起后由 flushDeferredChatRender 用最新 state 重绘。
    if (renderedConv && String(renderedConv) === String(activeId) && _selectionInRoot(box)) {
      pendingChatRender = true;
      return;
    }
    pendingChatRender = false;
    // 同一会话重绘时，旧 DOM 里的选区在清空后会被浏览器丢弃：先记下，建完新 DOM 再还原。
    const sameConv = !!(renderedConv && String(renderedConv) === String(activeId));
    const keepSel = sameConv
      ? captureSelection(box) : null;
    // 设置保存（例如切换文字轮廓）会重绘整个线程；noScroll 时不能把操作者
    // 正在看的滚到某处的位置丢掉：清空 thread 前记下 chatScroll.scrollTop，
    // 建完新 DOM 后原样还原（只有同一会话才保留，切换会话仍按原逻辑滚动）。
    const scroller = $("chatScroll");
    const keepTop = (sameConv && opts && opts.noScroll && scroller) ? scroller.scrollTop : null;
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
      return;
    }
    // 批量插入：行先进 DocumentFragment，末尾一次 append + 一次滚到底，
    // 不再每加一行就强制 scrollBottom（长会话/长回答会让滚动和布局反复抖动）。
    const frag = document.createDocumentFragment();
    const lastUser = lastUserIndex(c);
    c.messages.forEach((m, i) => {
      if (m.role === "tool" || m.role === "system") return;
      // 这一轮请求前权限/工具变了，模型已经收到新的工具列表（标记随提问落库）
      if (m.role === "user" && m.perm_changed) {
        const sep = document.createElement("div");
        sep.className = "perm-sep";
        sep.textContent = I18N.t("工具权限已更新，已提醒模型");
        frag.appendChild(sep);
      }
      const hasText = !!(m.content && m.content.trim());
      const rowModel = m.role === "assistant"
        ? (typeof window.assistantModelFor === "function" ? window.assistantModelFor(c, i) : "") : "";
      const bub = (m.tool_calls && !hasText && !m.reasoning)
        ? null : addRow(m.role, m.content, m.images, m.files, m.reasoning, rowModel,
                        { container: frag, msgIndex: i });
      // 失败原因要显示在用量条上面：刷新后仍能一眼看到「为什么没回答」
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
    if (keepSel) restoreSelection(box, keepSel);
    if (keepTop != null && scroller) scroller.scrollTop = keepTop;
    syncWelcomeState();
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
    app.classList.toggle("no-text-outline", !(state && state.settings && state.settings.textOutline === true));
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
  window.modelNameFor = modelNameFor;
  window.addRow = addRow;
  window.mdCached = mdCached;
  window.deleteInterruptedTurn = deleteInterruptedTurn;
  window.lastUserIndex = lastUserIndex;
  window.regenerateAnswer = regenerateAnswer;
  window.deleteRound = deleteRound;
  window.renderChat = renderChat;
  window.captureSelection = captureSelection;
  window.restoreSelection = restoreSelection;
  window.selectionTouches = selectionTouches;
  window.deferSelectionAction = deferSelectionAction;
  window.flushDeferredChatRender = flushDeferredChatRender;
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
