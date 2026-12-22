(function () {
  // turn-rail.js —— DSH 风格的轮次选择条：每条横线是一轮提问，点它跳到那一轮，
  // 悬停/聚焦显示提问与最终回答预览。只在至少两轮且左侧留白足够时出现，窄屏不挡内容。
  const RAIL_GUTTER_MIN = 74;
  const TURN_OFFSET = 24;
  const FOLLOW_THRESHOLD = 25;
  const PROMPT_MAX = 160;
  const RESPONSE_MAX = 300;

  function normalizePreview(raw, limit) {
    const text = String(raw || "").replace(/\s+/g, " ").trim();
    return limit > 0 ? text.slice(0, limit) : text;
  }

  // 从会话消息数组（历史渲染）取一轮的预览；没有数据返回 null，由 DOM 兜底。
  function previewFromMessages(messages, index) {
    if (!Array.isArray(messages)) return null;
    const user = messages[index];
    if (!user || user.role !== "user") return null;
    let prompt = normalizePreview(user.content, PROMPT_MAX);
    if (!prompt && Array.isArray(user.files) && user.files.length) {
      prompt = normalizePreview(user.files.map((f) => f && f.name).filter(Boolean).join(" "), PROMPT_MAX);
    }
    let response = "";
    for (let i = index + 1; i < messages.length; i++) {
      const msg = messages[i];
      if (!msg || msg.role === "user") break;
      if (msg.role === "assistant" && msg.content && String(msg.content).trim()) {
        response = normalizePreview(msg.content, RESPONSE_MAX);
      }
    }
    return { prompt, response };
  }

  function domPreviewText(el) {
    if (!el) return "";
    let clone;
    try { clone = el.cloneNode(true); } catch (e) { return normalizePreview(el.textContent, RESPONSE_MAX); }
    if (clone.querySelectorAll) {
      [".amsg-meta", ".umsg-meta", "details.think", ".failure-hint", ".code-copy",
       ".code-head", ".turn-pending", ".trace-row", ".trace-pill"].forEach((sel) => {
        clone.querySelectorAll(sel).forEach((node) => node.remove());
      });
    }
    return normalizePreview(clone.textContent, RESPONSE_MAX);
  }

  function previewFromDom(row, index) {
    const prompt = domPreviewText(row.querySelector ? row.querySelector(".bub") : null);
    let response = "";
    let next = row.nextElementSibling;
    while (next) {
      const cl = next.classList;
      if (cl && cl.contains("row") && cl.contains("user")) break;
      if (cl && cl.contains("row") && cl.contains("assistant")) {
        const bub = next.querySelector ? next.querySelector(".bub") : null;
        const raw = bub ? bub.querySelector(".stream-raw") : null;
        const text = raw ? normalizePreview(raw.textContent, RESPONSE_MAX) : domPreviewText(bub);
        if (text) response = text;
      }
      next = next.nextElementSibling;
    }
    return { prompt: normalizePreview(prompt, PROMPT_MAX), response };
  }

  let railMain = null;
  let railChat = null;
  let railFrame = null;
  let thread = null;
  let scrollBox = null;
  let rail = null;
  let scroller = null;
  let marks = null;
  let preview = null;
  let previewPrompt = null;
  let previewResponse = null;
  let rows = [];
  let buttons = [];
  let activeIndex = -1;
  let previewIndex = -1;
  let pointerInside = false;
  let framePending = false;
  let lockUntil = 0;
  let lockTimer = null;

  function prefersReducedMotion() {
    try {
      return typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
    } catch (e) { return false; }
  }

  function scheduleFrame(fn) {
    if (framePending) return;
    framePending = true;
    const run = () => { framePending = false; try { fn(); } catch (e) {} };
    if (typeof requestAnimationFrame === "function") requestAnimationFrame(run);
    else setTimeout(run, 16);
  }

  function currentMessages() {
    try {
      const c = window.conv && window.conv();
      return c && Array.isArray(c.messages) ? c.messages : null;
    } catch (e) { return null; }
  }

  function chatGutter() {
    let width = NaN;
    try {
      width = Number.parseFloat(getComputedStyle(railMain).getPropertyValue("--tlh-chat-width"));
      if (!Number.isFinite(width) || width <= 0 && railMain.style) {
        width = Number.parseFloat(railMain.style.getPropertyValue("--tlh-chat-width"));
      }
    } catch (e) {}
    if (!Number.isFinite(width) || width <= 0) {
      const own = window.TLHWidthControls;
      width = own ? own.resolveContentWidth(railChat.clientWidth, null) : 860;
    }
    const column = Number(railChat.clientWidth || railMain.clientWidth) || 0;
    return (column - width) / 2;
  }

  function updateFade() {
    if (!scroller || !scroller.classList) return;
    const max = scroller.scrollHeight - scroller.clientHeight;
    scroller.classList.toggle("fade-top", scroller.scrollTop > 1);
    scroller.classList.toggle("fade-bottom", scroller.scrollTop < max - 1);
  }

  function clearPreview() {
    previewIndex = -1;
    if (preview) preview.hidden = true;
    buttons.forEach((b) => {
      if (b.classList) b.classList.remove("is-preview");
      b.removeAttribute("aria-describedby");
    });
  }

  function previewFor(index) {
    const row = rows[index];
    if (!row) return { prompt: "", response: "" };
    const fromState = previewFromMessages(currentMessages(), Number(row.dataset && row.dataset.msgIndex));
    const dom = previewFromDom(row, index);
    return {
      prompt: (fromState && fromState.prompt) || dom.prompt || "",
      response: (fromState && fromState.response) || dom.response || "",
    };
  }

  function showPreview(index) {
    if (!preview || !buttons[index]) return;
    previewIndex = index;
    buttons.forEach((b, i) => {
      if (!b.classList) return;
      b.classList.toggle("is-preview", i === index && i !== activeIndex);
      if (i === index) b.setAttribute("aria-describedby", "turnRailPreview");
      else b.removeAttribute("aria-describedby");
    });
    const item = previewFor(index);
    const turn = index + 1;
    previewPrompt.textContent = item.prompt || (window.I18N ? window.I18N.t("第 {turn} 轮", { turn }) : "第 " + turn + " 轮");
    previewResponse.textContent = item.response;
    previewResponse.hidden = !item.response;
    preview.hidden = false;
    try {
      const button = buttons[index];
      const y = button.offsetTop + button.offsetHeight / 2 - (scroller ? scroller.scrollTop : 0);
      preview.style.setProperty("--tlh-turn-preview-center", y + "px");
    } catch (e) { /* CSS clamp 的 50% 兜底 */ }
  }

  function updatePreviewIfShown() {
    if (previewIndex >= 0) showPreview(previewIndex);
  }

  function centerActiveInRail(index) {
    if (pointerInside || !scroller || !buttons[index]) return;
    const button = buttons[index];
    const top = button.offsetTop;
    const height = button.offsetHeight || 10;
    const viewHeight = scroller.clientHeight;
    if (!viewHeight) return;
    const pad = 24;
    if (top + height > scroller.scrollTop + pad && top < scroller.scrollTop + viewHeight - pad) return;
    const target = Math.max(0, Math.min(scroller.scrollHeight - viewHeight, top + height / 2 - viewHeight / 2));
    const behavior = prefersReducedMotion() ? "auto" : "smooth";
    if (typeof scroller.scrollTo === "function") scroller.scrollTo({ top: target, behavior });
    else scroller.scrollTop = target;
  }

  function setActive(index, center) {
    if (index < 0 || index >= rows.length) return;
    if (activeIndex !== index) {
      if (buttons[activeIndex] && buttons[activeIndex].classList) {
        buttons[activeIndex].classList.remove("is-active");
        buttons[activeIndex].removeAttribute("aria-current");
      }
      activeIndex = index;
      const button = buttons[index];
      if (button && button.classList) {
        button.classList.add("is-active");
        button.setAttribute("aria-current", "true");
      }
      updatePreviewIfShown();
    }
    if (center) centerActiveInRail(index);
  }

  function recomputeActive() {
    if (!rows.length || !scrollBox) return;
    const nearBottom = scrollBox.scrollHeight - scrollBox.scrollTop - scrollBox.clientHeight <= FOLLOW_THRESHOLD;
    let index = rows.length - 1;
    if (!nearBottom) {
      const box = scrollBox.getBoundingClientRect();
      const line = box.top + Math.min(96, scrollBox.clientHeight * 0.2);
      let reading = 0;
      for (let i = 0; i < rows.length; i++) {
        if (rows[i].getBoundingClientRect().top <= line) reading = i;
        else break;
      }
      index = reading;
    }
    setActive(index, true);
    updateFade();
  }

  function navigate(index) {
    const row = rows[index];
    if (!row || !scrollBox) return;
    const box = scrollBox.getBoundingClientRect();
    const rawTop = row.getBoundingClientRect().top - box.top + scrollBox.scrollTop - TURN_OFFSET;
    const target = Math.max(0, Math.min(scrollBox.scrollHeight - scrollBox.clientHeight, rawTop));
    lockUntil = Date.now() + 650;
    if (lockTimer) clearTimeout(lockTimer);
    lockTimer = setTimeout(() => { lockUntil = 0; scheduleFrame(recomputeActive); }, 680);
    setActive(index, true);
    const behavior = prefersReducedMotion() ? "auto" : "smooth";
    if (typeof scrollBox.scrollTo === "function") scrollBox.scrollTo({ top: target, behavior });
    else scrollBox.scrollTop = target;
  }

  function rebuildMarks() {
    if (!marks) return;
    marks.innerHTML = "";
    buttons = [];
    activeIndex = -1;
    previewIndex = -1;
    rows.forEach((row, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "turn-rail-mark";
      button.dataset.turn = String(index + 1);
      button.setAttribute("aria-label", window.I18N ? window.I18N.t("跳到第 {turn} 轮", { turn: index + 1 }) : "跳到第 " + (index + 1) + " 轮");
      button.addEventListener("pointerenter", () => { pointerInside = true; showPreview(index); });
      button.addEventListener("focus", () => showPreview(index));
      button.addEventListener("click", () => navigate(index));
      marks.appendChild(button);
      buttons.push(button);
    });
  }

  function refreshTurnRail() {
    if (!thread || !rail || !railMain || !railChat) return;
    const nextRows = Array.from(thread.querySelectorAll(".row.user"));
    let changed = nextRows.length !== rows.length;
    if (!changed) {
      for (let i = 0; i < rows.length; i++) {
        if (rows[i] !== nextRows[i]) { changed = true; break; }
      }
    }
    if (changed) {
      rows = nextRows;
      rebuildMarks();
      if (preview) preview.hidden = true;
      previewIndex = -1;
    }
    const available = rows.length >= 2 && chatGutter() >= RAIL_GUTTER_MIN;
    if (!available) {
      rail.hidden = true;
      pointerInside = false;
      if (preview) preview.hidden = true;
      previewIndex = -1;
      return;
    }
    rail.hidden = false;
    if (changed || activeIndex < 0) recomputeActive();
    else updatePreviewIfShown();
    updateFade();
  }

  // 语言切换（llama-langchange）时重设 nav 与各刻度的 aria-label（不重建 DOM、不动滚动位置）。
  function relabelTurnRail() {
    if (railFrame && window.I18N && typeof window.I18N.t === "function") {
      railFrame.setAttribute("aria-label", window.I18N.t("轮次选择"));
    }
    buttons.forEach((b) => {
      const turn = Number(b.dataset && b.dataset.turn) || 1;
      if (window.I18N) b.setAttribute("aria-label", window.I18N.t("跳到第 {turn} 轮", { turn }));
    });
    updatePreviewIfShown();
  }

  function initTurnRail() {
    railMain = document.querySelector ? document.querySelector("main") : null;
    railChat = document.querySelector ? document.querySelector(".chat") : null;
    thread = document.getElementById ? document.getElementById("thread") : null;
    scrollBox = document.getElementById ? document.getElementById("chatScroll") : null;
    rail = document.getElementById ? document.getElementById("turnRail") : null;
    railFrame = document.getElementById ? document.getElementById("turnRailFrame") : null;
    scroller = document.getElementById ? document.getElementById("turnRailScroller") : null;
    marks = document.getElementById ? document.getElementById("turnRailMarks") : null;
    preview = document.getElementById ? document.getElementById("turnRailPreview") : null;
    previewPrompt = document.getElementById ? document.getElementById("turnRailPreviewPrompt") : null;
    previewResponse = document.getElementById ? document.getElementById("turnRailPreviewResponse") : null;
    if (!railMain || !railChat || !thread || !scrollBox || !rail || !scroller || !marks || !preview) return;
    relabelTurnRail();
    document.addEventListener("llama-langchange", relabelTurnRail);
    rail.addEventListener("pointerenter", () => { pointerInside = true; });
    rail.addEventListener("pointerleave", () => { pointerInside = false; clearPreview(); });
    rail.addEventListener("focusout", (event) => {
      if (!rail.contains || !rail.contains(event.relatedTarget)) clearPreview();
    });
    scroller.addEventListener("scroll", () => {
      updateFade();
      updatePreviewIfShown();
    }, { passive: true });
    scrollBox.addEventListener("scroll", () => {
      if (Date.now() < lockUntil) return;
      scheduleFrame(recomputeActive);
    }, { passive: true });
    window.addEventListener("resize", () => scheduleFrame(refreshTurnRail));
    if (typeof MutationObserver === "function") {
      new MutationObserver(() => scheduleFrame(() => {
        refreshTurnRail();
        updatePreviewIfShown();
      })).observe(thread, { childList: true, subtree: true, characterData: true });
    }
    refreshTurnRail();
  }

  const TLHTurnRail = {
    RAIL_GUTTER_MIN, FOLLOW_THRESHOLD, TURN_OFFSET,
    normalizePreview, previewFromMessages, previewFromDom,
    refresh: refreshTurnRail, init: initTurnRail, relabel: relabelTurnRail,
  };
  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.TLHTurnRail = TLHTurnRail;
  window.refreshTurnRail = refreshTurnRail;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", initTurnRail);
  else initTurnRail();
})();
