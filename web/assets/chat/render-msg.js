(function () {

  function modelAvatar(id) {
    if (!id) return "/skins/icons/default.png";
    if (cfgAvatars[id]) return cfgAvatars[id];
    return "/skins/icons/default.png";
  }

  function userAvatar() {
    return (state && state.settings && state.settings.userAvatar) || "/assets/avatars/user.png";
  }

  function nameFor(id) {
    const t = String(id || "").trim();
    if (!t) return "";
    const c = (modelCatalog || []).find((x) => x.id === t);
    return cfgNames[t] || (c && c.label) || t;
  }

  function modelNameFor(id) {
    const t = String(id || "").trim();
    if (!t) return "";
    const c = (modelCatalog || []).find((x) => x.id === t);
    return (c && c.label) || t;
  }


  const _mdCache = new Map();
  function mdCached(text) {
    const src = String(text || "");
    const key = (state && state.settings && state.settings.showSpaces === false ? "0" : "1") + "|" + src;
    if (_mdCache.has(key)) return _mdCache.get(key);
    const html = md(src);
    if (_mdCache.size > 200) _mdCache.clear();
    _mdCache.set(key, html);
    return html;
  }

  // ---- 重绘/定稿时保留聊天文字选区 ----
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
    const threadBox = $("thread");
    const empty = threadBox && threadBox.querySelector(".empty");
    if (empty) empty.remove();
    if (typeof syncWelcomeState === "function") syncWelcomeState();
    const row = document.createElement("div");
    row.className = "row " + role;
    if (opts && opts.msgIndex !== undefined) row.dataset.msgIndex = String(opts.msgIndex);
    const isUser = role === "user";
    const userName = (state && state.settings && state.settings.userName) || I18N.t("我");
    const label = isUser ? userName : (nameFor(model) || "AI");
    const av = isUser ? userAvatar() : modelAvatar(model);
    row.innerHTML = '<div class="av' + (isUser ? "" : " model") + '" title="'
      + esc(isUser ? userName : (nameFor(model) || "AI") + (model && nameFor(model) !== model ? I18N.t("（{model}）", { model }) : ""))
      + '"><img src="' + esc(av) + '" alt=""></div>'
      + '<div class="body"><div class="name">' + esc(label) + '</div><div class="bub"></div></div>';
    const bub = row.querySelector(".bub");
    bub.innerHTML = mdCached(text || "");
    enhanceCode(bub);   // 代码块加复制按钮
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


  let pendingTurnDelete = false;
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


  function lastTurnCompleted(c) {
    const ms = c && c.messages ? c.messages : [];
    const tail = ms[ms.length - 1];
    return !!(tail && tail.role === "assistant" && !tail.tool_calls
      && !tail.interrupted && !tail.failed && tail.meta);
  }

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
    if (pendingTurnDelete && !(opts && opts.force)) return;
    const activeId = (state && conv()) ? String(conv().id) : "";
    if (isConvBusy(activeId) && (!renderedConv || String(renderedConv) === activeId)) return;
    if (renderedConv && String(renderedConv) !== activeId && isConvBusy(renderedConv)) {
      stashThread(renderedConv);
    }
    const box = $("thread");
    if (isConvBusy(activeId) && threadCache.has(activeId)) {
      restoreThread(activeId, box);
      renderedConv = activeId;
      return;
    }
    if (renderedConv && String(renderedConv) === String(activeId) && _selectionInRoot(box)) {
      pendingChatRender = true;
      return;
    }
    pendingChatRender = false;
    const sameConv = !!(renderedConv && String(renderedConv) === String(activeId));
    const keepSel = sameConv
      ? captureSelection(box) : null;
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
    const frag = document.createDocumentFragment();
    const lastUser = lastUserIndex(c);
    c.messages.forEach((m, i) => {
      if (m.role === "tool" || m.role === "system") return;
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
      if (bub && m.failed) appendFailureMark(bub, m);
      if (bub && m.role === "assistant" && m.meta) {
        appendMsgMeta(bub, m.meta, m.content,
          i === c.messages.length - 1 && !m.interrupted,   // 中断的最后一轮不给「重新生成」
          i === c.messages.length - 1);                     // 但「删除本轮」要有
      }
      if (bub && m.role === "user") {
        const next = c.messages[i + 1];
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
  function syncWelcomeState() {
    const app = $("app"), thread = $("thread");
    if (!app || !thread) return;
    app.classList.toggle("welcome-empty", !!thread.querySelector(".empty"));
    app.classList.toggle("has-model-bg", !!window.__hasModelBackground);
    app.classList.toggle("no-text-outline", !(state && state.settings && state.settings.textOutline === true));
  }
  function scrollBottom() { const c = $("chatScroll"); if (c) c.scrollTop = c.scrollHeight; }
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
