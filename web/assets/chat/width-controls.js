(function () {
  // width-controls.js —— DSH 风格的回答区域宽度拖柄（两侧各一条，拖动改宽，localStorage 记住）。
  // 只控制 CSS 宽度轴：回答列（.thread）和输入卡片（.composer .inner）一起变宽/变窄，
  // 默认值保持 TLH 原来的 860px；没有保存值时不会改变既有布局。
  const WIDTH_KEY = "tlh.conversation.contentWidth";
  const CONTENT_MIN = 640;
  const CONTENT_EDGE_BUDGET = 176;
  const DEFAULT_WIDTH = 860;
  const DRAG_STEP = 16;

  function readWidthPreference() {
    try {
      const raw = window.localStorage.getItem(WIDTH_KEY);
      if (raw === null || raw === undefined) return null;
      const value = Number(raw);
      return Number.isFinite(value) && value > 0 ? value : null;
    } catch (e) {
      return null;
    }
  }

  function writeWidthPreference(value) {
    try {
      window.localStorage.setItem(WIDTH_KEY, String(Math.round(value)));
    } catch (e) { /* 隐私模式/配额满：本次拖动仍生效，只是不持久化 */ }
  }

  // DSH 的钳制规则：最小 640；最大随对话列增长，给两侧手柄和安全区留 176px。
  // 没有偏好时保留 TLH 原来的 860px 上限（窄于 860 时随容器收缩），不改既有观感。
  function resolveContentWidth(columnWidth, preference) {
    const column = Number(columnWidth) > 0 ? Number(columnWidth) : DEFAULT_WIDTH;
    const max = Math.max(CONTENT_MIN, column - CONTENT_EDGE_BUDGET);
    if (preference !== null && preference !== undefined) {
      const value = Number(preference);
      if (Number.isFinite(value) && value > 0) {
        return Math.min(Math.max(value, CONTENT_MIN), max);
      }
    }
    return Math.min(DEFAULT_WIDTH, column);
  }

  function usableGutter(columnWidth, width) {
    return (Number(columnWidth) - Number(width)) / 2 >= 50;
  }

  let wcMain = null;
  let wcChat = null;
  let handles = [];
  let drag = null;

  function columnWidth() {
    if (!wcChat) return DEFAULT_WIDTH;
    return Number(wcChat.clientWidth || wcMain && wcMain.clientWidth) || DEFAULT_WIDTH;
  }

  function setDisplayWidth(rawWidth) {
    const column = columnWidth();
    const width = resolveContentWidth(column, rawWidth);
    // 与 resolveContentWidth 的钳制同一口径：最小 640，最大随对话列增长（列宽-176），
    // 随窗口/容器刷新一起更新，读屏才知道当前可调范围。
    const maxWidth = Math.max(CONTENT_MIN, column - CONTENT_EDGE_BUDGET);
    wcMain.style.setProperty("--tlh-chat-width", Math.round(width) + "px");
    wcMain.classList.toggle("width-handles-off", !usableGutter(column, width));
    handles.forEach((h) => {
      h.setAttribute("aria-valuemin", String(CONTENT_MIN));
      h.setAttribute("aria-valuemax", String(Math.round(maxWidth)));
      h.setAttribute("aria-valuenow", String(Math.round(width)));
    });
    if (typeof window.refreshTurnRail === "function") window.refreshTurnRail();
    return width;
  }

  function refreshWidth() {
    if (!wcMain) return;
    const column = columnWidth();
    if (!column) return;
    setDisplayWidth(readWidthPreference());
  }

  function setGlow(handle, event) {
    try {
      const box = handle.getBoundingClientRect();
      handle.style.setProperty("--tlh-width-glow-y", (event.clientY - box.top) + "px");
    } catch (e) { /* 量不到时退回 CSS 的 50% */ }
  }

  function dragDelta(event) {
    if (!drag || event.clientX === drag.lastX) return;
    const dx = event.clientX - drag.lastX;
    drag.lastX = event.clientX;
    const outward = drag.side === "right" ? dx : -dx;
    drag.rawWidth += outward * 2; // 居中列两边同时动：指针走 1px，宽度变 2px
    drag.moved = true;
    setDisplayWidth(drag.rawWidth);
  }

  function finishDrag(event, cancelled) {
    if (!drag || drag.pointerId !== event.pointerId) return;
    const handle = drag.handle;
    if (!cancelled) dragDelta(event);
    const moved = drag.moved;
    const rawWidth = drag.rawWidth;
    drag = null;
    handle.removeAttribute("data-dragging");
    wcMain.classList.remove("chat-width-dragging");
    try {
      if (handle.hasPointerCapture && handle.hasPointerCapture(event.pointerId)) {
        handle.releasePointerCapture(event.pointerId);
      }
    } catch (e) { /* 已释放忽略 */ }
    if (!cancelled && moved) writeWidthPreference(resolveContentWidth(columnWidth(), rawWidth));
    refreshWidth();
  }

  function onPointerDown(event) {
    if (event.button !== 0) return;
    const handle = event.currentTarget;
    event.preventDefault();
    drag = {
      handle,
      side: handle.getAttribute("data-side") === "left" ? "left" : "right",
      pointerId: event.pointerId,
      originX: event.clientX,
      lastX: event.clientX,
      rawWidth: resolveContentWidth(columnWidth(), readWidthPreference()),
      moved: false,
    };
    try { handle.setPointerCapture(event.pointerId); } catch (e) { /* 旧 WebView 无捕获也能拖 */ }
    handle.setAttribute("data-dragging", "");
    wcMain.classList.add("chat-width-dragging");
    setGlow(handle, event);
  }

  function onPointerMove(event) {
    if (!drag || drag.handle !== event.currentTarget || drag.pointerId !== event.pointerId) return;
    try {
      if (event.currentTarget.hasPointerCapture && !event.currentTarget.hasPointerCapture(event.pointerId)) return;
    } catch (e) { /* 忽略 */ }
    dragDelta(event);
    setGlow(event.currentTarget, event);
  }

  function onPointerUp(event) {
    if (!drag || drag.handle !== event.currentTarget) return;
    finishDrag(event, false);
  }

  function onPointerCancel(event) {
    if (!drag || drag.handle !== event.currentTarget) return;
    finishDrag(event, true);
  }

  function onLostPointerCapture(event) {
    if (drag && drag.handle === event.currentTarget) finishDrag(event, true);
  }

  function wheelDeltaY(event, scrollBox) {
    if (event.deltaMode === 1) {
      let lineHeight = NaN;
      try { lineHeight = Number.parseFloat(getComputedStyle(scrollBox).lineHeight); } catch (e) {}
      return event.deltaY * (Number.isFinite(lineHeight) ? lineHeight : 16);
    }
    if (event.deltaMode === 2) return event.deltaY * scrollBox.clientHeight;
    return event.deltaY;
  }

  function onWheel(event) {
    const scrollBox = document.getElementById("chatScroll");
    if (!scrollBox || event.ctrlKey || event.deltaY === 0) return;
    const dy = wheelDeltaY(event, scrollBox);
    if (typeof scrollBox.scrollBy === "function") scrollBox.scrollBy({ top: dy });
    else scrollBox.scrollTop += dy;
    event.preventDefault();
  }

  function onKeyDown(event) {
    const direction = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!direction) return;
    event.preventDefault();
    const handle = event.currentTarget;
    const outward = handle.getAttribute("data-side") === "left" ? -direction : direction;
    const current = resolveContentWidth(columnWidth(), readWidthPreference());
    const next = resolveContentWidth(columnWidth(), current + outward * DRAG_STEP);
    writeWidthPreference(next);
    setDisplayWidth(next);
  }

  // 语言切换（llama-langchange）时重设拖柄的 aria-label / title，不重建拖柄本身。
  function relabelWidthHandles() {
    if (!window.I18N || typeof window.I18N.t !== "function") return;
    const label = window.I18N.t("拖动调整回答宽度");
    handles.forEach((handle) => {
      handle.setAttribute("aria-label", label);
      handle.setAttribute("title", label);
    });
  }

  function initWidthControls() {
    wcMain = document.querySelector ? document.querySelector("main") : null;
    wcChat = document.querySelector ? document.querySelector(".chat") : null;
    if (!wcMain || !wcChat) return;
    handles = Array.from(document.querySelectorAll(".width-handle"));
    handles.forEach((handle) => {
      handle.addEventListener("pointerdown", onPointerDown);
      handle.addEventListener("pointermove", onPointerMove);
      handle.addEventListener("pointerup", onPointerUp);
      handle.addEventListener("pointercancel", onPointerCancel);
      handle.addEventListener("lostpointercapture", onLostPointerCapture);
      handle.addEventListener("wheel", onWheel, { passive: false });
      handle.addEventListener("keydown", onKeyDown);
      handle.setAttribute("tabindex", "0");
      handle.setAttribute("role", "separator");
      handle.setAttribute("aria-orientation", "vertical");
    });
    relabelWidthHandles();
    document.addEventListener("llama-langchange", relabelWidthHandles);
    refreshWidth();
    if (typeof ResizeObserver === "function") {
      try { new ResizeObserver(refreshWidth).observe(wcChat); } catch (e) {}
    }
    window.addEventListener("resize", refreshWidth);
  }

  const TLHWidthControls = {
    WIDTH_KEY, CONTENT_MIN, CONTENT_EDGE_BUDGET, DEFAULT_WIDTH,
    readWidthPreference, writeWidthPreference, resolveContentWidth, usableGutter,
    refreshWidth, initWidthControls, relabel: relabelWidthHandles,
  };
  const refreshChatWidth = refreshWidth;
  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.TLHWidthControls = TLHWidthControls;
  window.refreshChatWidth = refreshChatWidth;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", initWidthControls);
  else initWidthControls();
})();
