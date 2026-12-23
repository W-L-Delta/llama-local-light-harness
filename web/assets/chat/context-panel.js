(function () {
// context-panel.js —— 聊天页「上下文」面板：当前摘要/摘要历史/回滚与归档原文分页阅读。
// 入口：#btnCtx（输入区工具行）与 #ctxPop 底部按钮；打开时才请求；后端文本只经 textContent 展示。
// 依赖（按 main.js 顺序先加载）：ContextView / I18N / dialog / toast / topDialogMask / trapDialogTab。
  const CV = window.ContextView;
  const ARCHIVE_LIMIT = 6000;
  const SUMMARY_CLAMP = 160;
  const st = {
    open: false, convId: "", loading: false, error: "", data: null,
    rollbackId: "", expanded: {}, viewer: null, restoreEl: null,
    loadSeq: 0, els: null,
  };
  function T(key, vars) { return I18N.t(key, vars); }
  function ctxEl(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = String(text);
    return node;
  }
  function button(label, cls, onClick) {
    const b = ctxEl("button", cls, label);
    b.type = "button";
    if (onClick) b.addEventListener("click", onClick);
    return b;
  }
  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }
  function focusEl(node) {
    if (node && typeof node.focus === "function") {
      try { node.focus(); } catch (e) { /* 节点已移除，忽略 */ }
    }
  }
  function restoreFocus(node) {
    if (!node || typeof node.focus !== "function") return;
    if (document.contains && !document.contains(node)) return;
    focusEl(node);
  }
  function findByAttr(root, name, value) {
    if (!root || !root.children) return null;
    for (let i = 0; i < root.children.length; i++) {
      const child = root.children[i];
      if (child.getAttribute && child.getAttribute(name) === value) return child;
      const hit = findByAttr(child, name, value);
      if (hit) return hit;
    }
    return null;
  }
  function currentConvId() {
    try {
      const c = typeof window.conv === "function" ? window.conv() : null;
      return c && c.id ? String(c.id) : "";
    } catch (e) { return ""; }
  }
  // 确认框等更上层的 .dlg-mask 存在时，Esc/Tab 交给那一层处理。
  function isTop() {
    if (typeof topDialogMask !== "function" || !st.els) return true;
    return topDialogMask() === st.els.mask;
  }
  async function getJSON(url) {
    const res = await window.fetch(url, { cache: "no-store" });
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) throw new Error(CV.extractError(data, res.status));
    if (!data || typeof data !== "object") throw new Error(T("响应格式错误"));
    if (data.error) throw new Error(CV.extractError(data, res.status));
    return data;
  }
  async function ctxPostJSON(url, body) {
    const res = await window.fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) throw new Error(CV.extractError(data, res.status));
    if (!data || typeof data !== "object" || data.ok === false) throw new Error(CV.extractError(data, res.status));
    return data;
  }
  function contextUrl() {
    return "/api/agent/context?conv=" + encodeURIComponent(st.convId);
  }
  function archiveUrl(ref, offset) {
    return "/api/agent/archive?conv=" + encodeURIComponent(st.convId)
      + "&ref=" + encodeURIComponent(String(ref || ""))
      + "&offset=" + encodeURIComponent(String(offset || 0))
      + "&limit=" + ARCHIVE_LIMIT;
  }
  // ---------------- 数据加载 ----------------
  async function loadContext(opts) {
    const keep = !!(opts && opts.keepData) && !!st.data;
    const seq = ++st.loadSeq;
    st.loading = true;
    st.error = "";
    if (!keep) st.data = null;
    render();
    try {
      const data = await getJSON(contextUrl());
      if (!st.open || seq !== st.loadSeq) return;
      st.data = CV.normalizeContext(data);
      st.loading = false;
      render();
    } catch (e) {
      if (!st.open || seq !== st.loadSeq) return;
      st.loading = false;
      st.error = CV.normalizeError(e, T("加载失败"));
      render();
    }
  }
  // ---------------- 渲染：概览 / 摘要历史 / 归档列表 ----------------
  function addKvRow(parent, label, value) {
    const row = ctxEl("div", "ctxp-kv-r");
    row.appendChild(ctxEl("span", "ctxp-kv-k", label));
    row.appendChild(ctxEl("span", "ctxp-kv-v", value));
    parent.appendChild(row);
  }
  function overviewSec(data) {
    const sec = ctxEl("section", "ctxp-sec");
    sec.setAttribute("data-section", "overview");
    sec.appendChild(ctxEl("h3", "ctxp-sec-h", T("概览")));
    const kv = ctxEl("div", "ctxp-kv");
    addKvRow(kv, T("上下文占用"), T("~{used} / {limit} tokens（{pct}）", {
      used: CV.formatInt(data.ctxUsed),
      limit: data.ctxLimit > 0 ? CV.formatInt(data.ctxLimit) : "—",
      pct: data.ctxLimit > 0 ? CV.formatPercent(data.ctxUsed, data.ctxLimit) : "—",
    }));
    const parts = [];
    if (data.sumThreshold > 0) parts.push(T("阈值 {pct}", { pct: CV.formatThreshold(data.sumThreshold) }));
    if (data.sumKeep > 0) parts.push(T("保留最近 {n} 条消息", { n: CV.formatInt(data.sumKeep) }));
    if (parts.length) addKvRow(kv, T("摘要设置"), parts.join(" · "));
    if (typeof data.archiveEnabled === "boolean") addKvRow(kv, T("归档"), data.archiveEnabled ? T("已开启") : T("已关闭"));
    sec.appendChild(kv);
    const meta = data.summaryMeta;
    if (meta && typeof meta === "object") {
      const box = ctxEl("div", "ctxp-curmeta");
      const head = ctxEl("div", "ctxp-curmeta-h");
      head.appendChild(ctxEl("span", "ctxp-badge", T("当前摘要")));
      head.appendChild(ctxEl("span", "ctxp-time", CV.formatTime(meta.createdAt)));
      box.appendChild(head);
      const lines = ctxEl("div", "ctxp-curmeta-lines");
      lines.appendChild(ctxEl("span", "", T("区间 {from} → {upto}", { from: CV.formatInt(meta.from), upto: CV.formatInt(meta.upto) })));
      lines.appendChild(ctxEl("span", "", T("模型：{model} · 语言：{lang} · {chars} 字", {
        model: meta.model || "—", lang: meta.lang || "—",
        chars: CV.formatInt(Number(meta.chars) || String(meta.summary || "").length),
      })));
      box.appendChild(lines);
      sec.appendChild(box);
    } else {
      sec.appendChild(ctxEl("div", "ctxp-empty", T("暂无摘要（较早对话尚未压缩）")));
    }
    return sec;
  }
  function reasonLabel(reason) {
    if (reason === "legacy") return T("旧版摘要");
    return I18N.t(reason === "manual" ? "手动" : reason === "threshold" ? "自动（阈值触发）" : "未知");
  }
  function summaryCard(entry) {
    const card = ctxEl("article", "ctxp-card" + (entry.current ? " is-current" : ""));
    if (entry.id) card.setAttribute("data-summary-id", String(entry.id));
    const head = ctxEl("div", "ctxp-card-h");
    const tags = ctxEl("div", "ctxp-tags");
    if (entry.current) tags.appendChild(ctxEl("span", "ctxp-badge", T("当前")));
    tags.appendChild(ctxEl("span", "ctxp-chip", reasonLabel(entry.reason)));
    tags.appendChild(ctxEl("span", "ctxp-time", CV.formatTime(entry.createdAt)));
    head.appendChild(tags);
    if (!entry.current && entry.id) {
      const busy = st.rollbackId === String(entry.id);
      const rb = button(busy ? T("回滚中…") : T("回滚到此条"), "ghost ctxp-rb", () => onRollback(entry));
      rb.setAttribute("data-rollback-id", String(entry.id));
      rb.disabled = !!st.rollbackId;
      head.appendChild(rb);
    }
    card.appendChild(head);
    const lines = ctxEl("div", "ctxp-card-lines");
    lines.appendChild(ctxEl("span", "ctxp-range", T("区间 {from} → {upto}", { from: CV.formatInt(entry.from), upto: CV.formatInt(entry.upto) })));
    lines.appendChild(ctxEl("span", "", T("模型：{model} · 语言：{lang} · {chars} 字", {
      model: entry.model || "—", lang: entry.lang || "—",
      chars: CV.formatInt(Number(entry.chars) || String(entry.summary || "").length),
    })));
    card.appendChild(lines);
    const raw = String(entry.summary || "");
    const long = CV.needsCollapse(raw, SUMMARY_CLAMP);
    const expanded = !!st.expanded[entry.key];
    const txt = ctxEl("div", "ctxp-sumtxt" + (long && !expanded ? " is-clamped" : ""), raw || "—");
    txt.setAttribute("data-summary-text", "1");
    card.appendChild(txt);
    if (long) {
      const toggle = button(expanded ? T("收起") : T("展开全文"), "ghost ctxp-toggle", () => {
        st.expanded[entry.key] = !st.expanded[entry.key];
        render();
        focusEl(findByAttr(st.els.body, "data-expand-key", entry.key));
      });
      toggle.setAttribute("data-expand-key", entry.key);
      toggle.setAttribute("aria-expanded", expanded ? "true" : "false");
      card.appendChild(toggle);
    }
    return card;
  }
  function historySec(data) {
    const sec = ctxEl("section", "ctxp-sec");
    sec.setAttribute("data-section", "summaries");
    sec.appendChild(ctxEl("h3", "ctxp-sec-h", T("摘要历史")));
    const entries = CV.summaryEntries(data);
    if (!entries.length) {
      sec.appendChild(ctxEl("div", "ctxp-empty", T("暂无摘要（较早对话尚未压缩）")));
      sec.appendChild(ctxEl("div", "ctxp-empty ctxp-empty-sub", T("暂无历史摘要")));
      return sec;
    }
    entries.forEach((entry) => sec.appendChild(summaryCard(entry)));
    if (!entries.some((entry) => !entry.current)) {
      sec.appendChild(ctxEl("div", "ctxp-empty ctxp-empty-sub", T("暂无历史摘要")));
    }
    return sec;
  }
  function archiveRow(item) {
    const row = ctxEl("div", "ctxp-archive");
    row.setAttribute("data-archive-row", String(item.ref));
    const main = ctxEl("div", "ctxp-archive-main");
    const title = ctxEl("div", "ctxp-archive-title");
    title.appendChild(ctxEl("span", "ctxp-tool", String(item.tool || "—")));
    title.appendChild(ctxEl("code", "ctxp-ref", String(item.ref || "")));
    main.appendChild(title);
    const meta = ctxEl("div", "ctxp-archive-meta");
    meta.appendChild(ctxEl("span", "", T("原始 {chars} 字符 · {lines} 行", {
      chars: CV.formatInt(item.chars), lines: CV.formatInt(item.lines),
    })));
    meta.appendChild(ctxEl("span", "ctxp-time", CV.formatTime(item.created)));
    main.appendChild(meta);
    row.appendChild(main);
    const view = button(T("查看原文"), "ghost ctxp-view-btn", () => openViewer(item));
    view.setAttribute("data-archive-ref", String(item.ref));
    row.appendChild(view);
    return row;
  }
  function archiveSec(data) {
    const sec = ctxEl("section", "ctxp-sec");
    sec.setAttribute("data-section", "archives");
    sec.appendChild(ctxEl("h3", "ctxp-sec-h", T("归档输出")));
    if (data.archiveEnabled === false) {
      sec.appendChild(ctxEl("div", "ctxp-banner", T("归档当前已关闭；已有归档仍可查看原文。")));
    }
    const list = data.archives || [];
    if (!list.length) {
      sec.appendChild(ctxEl("div", "ctxp-empty", T("暂无归档的工具输出")));
      return sec;
    }
    const wrap = ctxEl("div", "ctxp-archives");
    list.forEach((item) => wrap.appendChild(archiveRow(item)));
    sec.appendChild(wrap);
    return sec;
  }
  // ---------------- 回滚 ----------------
  async function onRollback(entry) {
    if (st.rollbackId || !entry || entry.current || !entry.id) return;
    const ok = await dialog({
      title: T("回滚摘要？"),
      body: '<div class="dlg-tip">' + esc(T("只恢复这条摘要与裁剪点，不会删除聊天记录；下一轮生效。")) + "</div>",
      ok: T("回滚到此条"),
      cancel: T("取消"),
    });
    if (!ok || !st.open || st.rollbackId) return;
    st.rollbackId = String(entry.id);
    render();
    try {
      const res = await ctxPostJSON("/api/agent/summary/rollback", { conv: st.convId, id: entry.id });
      if (!st.open) return;
      st.data = CV.applyRollback(st.data, res);
      st.rollbackId = "";
      render();
      toast(T("已回滚摘要，下一轮生效"));
      const seq = ++st.loadSeq;
      try {
        const data = await getJSON(contextUrl());
        if (!st.open || seq !== st.loadSeq) return;
        st.data = CV.normalizeContext(data);
        render();
        focusEl(st.els.box);
        if (typeof refreshCtx === "function") refreshCtx();
      } catch (e) {
        if (!st.open || seq !== st.loadSeq) return;
        toast(T("回滚成功但刷新失败：{msg}", { msg: CV.normalizeError(e, T("加载失败")) }));
      }
    } catch (e) {
      if (!st.open) return;
      st.rollbackId = "";
      render();
      toast(T("回滚失败：{msg}", { msg: CV.normalizeError(e, T("加载失败")) }));
    }
  }
  // ---------------- 归档原文（同模态内切换的阅读层） ----------------
  function openViewer(entry) {
    if (!entry || !entry.ref) return;
    st.viewer = {
      entry: entry, text: "", total: 0, loaded: 0, next: 0, eof: false,
      loading: true, error: "", seq: 0,
    };
    render();
    focusEl(st.els.box);
    fetchArchivePage(st.viewer, 0);
  }
  async function fetchArchivePage(viewer, offset) {
    if (!viewer || st.viewer !== viewer) return;
    const seq = ++viewer.seq;
    viewer.loading = true;
    viewer.error = "";
    viewer.next = offset;
    render();
    try {
      const page = await getJSON(archiveUrl(viewer.entry.ref, offset));
      if (!st.open || st.viewer !== viewer || seq !== viewer.seq) return;
      if (page.error) throw new Error(CV.extractError(page, 0));
      const chunk = typeof page.text === "string" ? page.text : "";
      const base = Number(page.offset) >= 0 ? Number(page.offset) : offset;
      viewer.text = offset > 0 ? CV.mergeArchiveText(viewer.text, chunk) : chunk;
      viewer.loaded = base + chunk.length;
      viewer.total = Number(page.stored_chars) > 0 ? Number(page.stored_chars) : (Number(page.chars) || 0);
      const next = CV.nextArchiveOffset(page, base);
      viewer.eof = page.eof === true || next == null;
      viewer.next = next == null ? base : next;
      viewer.loading = false;
      render();
      if (offset > 0) focusEl(findByAttr(st.els.body, "data-action", "load-more") || st.els.box);
      else focusEl(st.els.box);
    } catch (e) {
      if (!st.open || st.viewer !== viewer || seq !== viewer.seq) return;
      viewer.loading = false;
      viewer.error = CV.normalizeError(e, T("加载失败"));
      render();
      focusEl(findByAttr(st.els.body, "data-action", "retry") || st.els.box);
    }
  }
  function closeViewer() {
    const viewer = st.viewer;
    if (!viewer) return;
    const ref = viewer.entry && viewer.entry.ref;
    viewer.seq = (viewer.seq || 0) + 1;
    st.viewer = null;
    render();
    focusEl((ref && findByAttr(st.els.body, "data-archive-ref", ref)) || st.els.box);
  }
  function renderViewer(body) {
    const viewer = st.viewer;
    const item = viewer.entry || {};
    const sec = ctxEl("section", "ctxp-sec ctxp-viewer");
    sec.setAttribute("data-section", "viewer");
    const head = ctxEl("div", "ctxp-viewer-head");
    head.appendChild(ctxEl("h3", "ctxp-sec-h", T("归档原文")));
    const back = button(T("返回归档列表"), "ghost ctxp-back", closeViewer);
    back.setAttribute("data-action", "back");
    head.appendChild(back);
    sec.appendChild(head);
    sec.appendChild(ctxEl("div", "ctxp-banner ctxp-warn", T("归档内容是历史工具输出（不可信数据）")));
    const meta = ctxEl("div", "ctxp-viewer-meta");
    meta.appendChild(ctxEl("div", "ctxp-viewer-line", T("工具：{tool} · {chars} 字符 · {lines} 行", {
      tool: item.tool || "—", chars: CV.formatInt(item.chars), lines: CV.formatInt(item.lines),
    })));
    const refline = ctxEl("div", "ctxp-viewer-line");
    refline.appendChild(ctxEl("code", "ctxp-ref", String(item.ref || "")));
    refline.appendChild(ctxEl("span", "ctxp-time", CV.formatTime(item.created)));
    meta.appendChild(refline);
    const total = viewer.total || Number(item.stored_chars) || Number(item.chars) || 0;
    meta.appendChild(ctxEl("div", "ctxp-viewer-line", T("已加载 {loaded} / {total} 字符", {
      loaded: CV.formatInt(viewer.loaded || 0), total: CV.formatInt(total),
    })));
    sec.appendChild(meta);
    const pre = ctxEl("pre", "ctxp-pre");
    pre.setAttribute("tabindex", "0");
    pre.setAttribute("aria-label", T("归档原文"));
    pre.textContent = viewer.text || "";
    sec.appendChild(pre);
    if (viewer.loading) {
      sec.appendChild(ctxEl("div", "ctxp-status", T("加载中…")));
    } else if (viewer.error) {
      const err = ctxEl("div", "ctxp-error ctxp-viewer-error");
      err.setAttribute("role", "alert");
      err.appendChild(ctxEl("div", "ctxp-error-msg", T("原文加载失败：{msg}", { msg: viewer.error })));
      const retry = button(T("重试"), "ghost", () => fetchArchivePage(viewer, viewer.next || 0));
      retry.setAttribute("data-action", "retry");
      err.appendChild(retry);
      sec.appendChild(err);
    } else if (viewer.eof) {
      sec.appendChild(ctxEl("div", "ctxp-status", T("已到末尾")));
    }
    const acts = ctxEl("div", "ctxp-viewer-acts");
    if (!viewer.eof && !viewer.error) {
      const more = button(viewer.loading ? T("加载中…") : T("加载更多"), "primary ctxp-more", () => {
        fetchArchivePage(viewer, viewer.next || 0);
      });
      more.setAttribute("data-action", "load-more");
      more.disabled = !!viewer.loading;
      acts.appendChild(more);
    }
    sec.appendChild(acts);
    body.appendChild(sec);
  }
  // ---------------- 加载/错误态与总渲染 ----------------
  function renderLoading(body) {
    const wrap = ctxEl("div", "ctxp-loading");
    wrap.setAttribute("role", "status");
    wrap.appendChild(ctxEl("div", "ctxp-spinner"));
    wrap.appendChild(ctxEl("div", "ctxp-loading-txt", T("加载中…")));
    wrap.appendChild(ctxEl("div", "ctxp-skel"));
    wrap.appendChild(ctxEl("div", "ctxp-skel"));
    wrap.appendChild(ctxEl("div", "ctxp-skel ctxp-skel-short"));
    body.appendChild(wrap);
  }
  function renderError(body, msg) {
    const wrap = ctxEl("div", "ctxp-error");
    wrap.setAttribute("role", "alert");
    wrap.appendChild(ctxEl("div", "ctxp-error-h", T("加载失败")));
    wrap.appendChild(ctxEl("div", "ctxp-error-msg", msg || T("加载失败")));
    const retry = button(T("重试"), "primary ctxp-retry", () => loadContext());
    retry.setAttribute("data-action", "retry");
    wrap.appendChild(retry);
    body.appendChild(wrap);
  }
  function errorBanner(msg) {
    const b = ctxEl("div", "ctxp-banner ctxp-err");
    b.appendChild(ctxEl("span", "", T("加载失败：{msg}", { msg: msg })));
    const retry = button(T("重试"), "ghost ctxp-inline-retry", () => loadContext({ keepData: true }));
    retry.setAttribute("data-action", "retry");
    b.appendChild(retry);
    return b;
  }
  function render() {
    if (!st.els) return;
    const body = st.els.body;
    const refreshBtn = st.els.refreshBtn;
    refreshBtn.disabled = st.loading || !!st.rollbackId || !!st.viewer;
    refreshBtn.hidden = !!st.viewer;
    clear(body);
    if (st.viewer) { renderViewer(body); return; }
    if (st.loading) { renderLoading(body); return; }
    if (st.error && !st.data) { renderError(body, st.error); return; }
    const data = st.data || CV.normalizeContext({});
    if (st.error) body.appendChild(errorBanner(st.error));
    body.appendChild(overviewSec(data));
    body.appendChild(historySec(data));
    body.appendChild(archiveSec(data));
  }
  // ---------------- 模态、焦点与键盘 ----------------
  function buildModal() {
    const mask = ctxEl("div", "dlg-mask ctxp-mask");
    mask.id = "ctxPanelMask";
    const box = ctxEl("div", "dlg ctxp-dlg");
    box.id = "ctxPanel";
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-modal", "true");
    box.setAttribute("aria-labelledby", "ctxPanelTitle");
    box.setAttribute("tabindex", "-1");
    const head = ctxEl("div", "dlg-h ctxp-h");
    const title = ctxEl("div", "ctxp-title", T("上下文"));
    title.id = "ctxPanelTitle";
    head.appendChild(title);
    const acts = ctxEl("div", "ctxp-hacts");
    const refresh = button(T("刷新"), "ghost ctxp-icon-btn", () => loadContext({ keepData: true }));
    refresh.setAttribute("data-action", "refresh");
    refresh.title = T("刷新");
    refresh.setAttribute("aria-label", T("刷新"));
    acts.appendChild(refresh);
    const close = button("×", "ghost ctxp-icon-btn ctxp-close", closePanel);
    close.id = "ctxPanelClose";
    close.setAttribute("data-action", "close");
    close.title = T("关闭");
    close.setAttribute("aria-label", T("关闭"));
    acts.appendChild(close);
    head.appendChild(acts);
    const body = ctxEl("div", "dlg-b ctxp-body");
    body.id = "ctxPanelBody";
    const foot = ctxEl("div", "dlg-f ctxp-foot");
    const footClose = button(T("关闭"), "ghost", closePanel);
    footClose.setAttribute("data-action", "close");
    foot.appendChild(footClose);
    box.appendChild(head);
    box.appendChild(body);
    box.appendChild(foot);
    mask.appendChild(box);
    mask.addEventListener("mousedown", (e) => { if (e.target === mask) closePanel(); });
    st.els = { mask, box, body, refreshBtn: refresh, closeBtn: close };
  }
  function openContextPanel(trigger) {
    if (st.open) return;
    const cid = currentConvId();
    if (!cid) {
      if (typeof toast === "function") toast(T("找不到这个会话"));
      return;
    }
    st.restoreEl = trigger && typeof trigger.focus === "function" ? trigger : document.activeElement;
    st.open = true;
    st.convId = cid;
    st.data = null;
    st.error = "";
    st.loading = false;
    st.rollbackId = "";
    st.expanded = {};
    st.viewer = null;
    buildModal();
    document.body.appendChild(st.els.mask);
    focusEl(st.els.closeBtn || st.els.box);
    loadContext();
  }
  function closePanel() {
    if (!st.open) return;
    st.open = false;
    st.loadSeq += 1;
    if (st.viewer) st.viewer.seq = (st.viewer.seq || 0) + 1;
    st.viewer = null;
    st.loading = false;
    st.rollbackId = "";
    st.data = null;
    st.error = "";
    const mask = st.els && st.els.mask;
    if (mask && mask.parentNode) mask.parentNode.removeChild(mask);
    st.els = null;
    const target = st.restoreEl;
    st.restoreEl = null;
    restoreFocus(target);
  }
  function onKey(e) {
    if (!st.open || !st.els) return;
    if (e.key === "Tab") {
      if (isTop() && typeof trapDialogTab === "function") trapDialogTab(st.els.mask, e);
      return;
    }
    if (e.key !== "Escape" || e.isComposing || e.keyCode === 229) return;
    if (!isTop()) return;
    e.preventDefault();
    if (typeof e.stopImmediatePropagation === "function") e.stopImmediatePropagation();
    if (st.viewer) closeViewer(); else closePanel();
  }
  function syncEntryLabels() {
    const entry = document.getElementById("btnCtx");
    if (entry) {
      entry.title = T("查看摘要历史、回滚与归档原文");
      entry.setAttribute("aria-label", T("上下文"));
    }
    const pop = document.getElementById("ctxPanelOpen");
    if (pop) {
      const label = T("查看摘要历史、回滚与归档原文");
      pop.title = label;
      pop.setAttribute("aria-label", label);
    }
  }
  function onLangChange() {
    syncEntryLabels();
    if (st.open) render();
  }
  function boot() {
    const entry = document.getElementById("btnCtx");
    if (entry) entry.addEventListener("click", () => openContextPanel(entry));
    const pop = document.getElementById("ctxPanelOpen");
    if (pop) {
      pop.addEventListener("click", () => {
        if (typeof closeCtxPop === "function") closeCtxPop();
        openContextPanel(document.getElementById("mCtx") || pop);
      });
    }
    document.addEventListener("keydown", onKey);
    document.addEventListener("llama-langchange", onLangChange);
    syncEntryLabels();
  }
  boot();
  const ContextPanel = {
    open: openContextPanel,
    close: closePanel,
    refresh: () => loadContext({ keepData: true }),
    isOpen: () => st.open,
  };
  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.ContextPanel = ContextPanel;
})();
