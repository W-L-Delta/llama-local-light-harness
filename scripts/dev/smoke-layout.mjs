// 聊天页布局与表面场景：DSH 风格宽度拖柄/轮次条，以及 ask_user 卡片表面。
import { sleep } from "./smoke-lib.mjs";

export async function runLayoutMode(session, args) {
  const { cdp, sessionId, evaluate, waitFor, clientErrors } = session;
  // 纯前端布局场景：不请求模型，直接往当前会话注入 8 轮消息来驱动真实 DOM。
  await cdp.send("Emulation.setDeviceMetricsOverride", {
    width: 1600, height: 900, deviceScaleFactor: 1, mobile: false,
  }, sessionId);
  if (!(await waitFor("!!(window.state && window.conv && window.renderChat && window.TLHWidthControls && window.TLHTurnRail)", 30000))) {
    throw new Error("布局场景：聊天页或新模块没有就绪");
  }
  if (!(await waitFor("document.querySelectorAll('#turnRailMarks .turn-rail-mark').length === 8 && !document.getElementById('turnRail').hidden", 10000))) {
    throw new Error("布局场景：轮次选择条没有出现 8 个刻度");
  }
  await sleep(250);
  const snapshot = async () => JSON.parse(await evaluate(`(() => {
    const main = document.querySelector("main");
    const thread = document.querySelector(".thread");
    const composer = document.querySelector(".composer .inner");
    const rail = document.getElementById("turnRail");
    const marks = Array.from(document.querySelectorAll("#turnRailMarks .turn-rail-mark"));
    const preview = document.getElementById("turnRailPreview");
    const cs = main ? getComputedStyle(main) : null;
    const measure = (el) => el ? Number(el.getBoundingClientRect().width.toFixed(1)) : 0;
    const pseudo = (el, which) => el ? getComputedStyle(el, which).transform : "";
    return JSON.stringify({
      widthVar: cs ? cs.getPropertyValue("--tlh-chat-width").trim() : "",
      threadWidth: measure(thread), composerWidth: measure(composer),
      handles: document.querySelectorAll(".width-handle").length,
      railHidden: !!(rail && rail.hidden), marks: marks.length,
      active: (marks.find((m) => m.classList.contains("is-active")) || {}).dataset ? (marks.find((m) => m.classList.contains("is-active")) || {}).dataset.turn : "",
      restTransform: pseudo(marks[0], "::before"), activeTransform: pseudo(marks[marks.length - 1], "::before"),
      previewHidden: !!(preview && preview.hidden),
      previewPrompt: (document.getElementById("turnRailPreviewPrompt") || {}).textContent || "",
      previewResponse: (document.getElementById("turnRailPreviewResponse") || {}).textContent || "",
      scrollTop: Number((document.getElementById("chatScroll").scrollTop || 0).toFixed(1)),
      scrollHeight: document.getElementById("chatScroll").scrollHeight,
      clientHeight: document.getElementById("chatScroll").clientHeight,
      saved: localStorage.getItem(window.TLHWidthControls.WIDTH_KEY),
      // 宽度拖柄的 aria 范围随钳制（640..列宽-176）刷新
      columnWidth: Math.round((document.querySelector(".chat") || {}).clientWidth || 0),
      handleAria: (() => {
        const h = document.querySelector('.width-handle[data-side="right"]');
        return h ? { min: h.getAttribute("aria-valuemin"), max: h.getAttribute("aria-valuemax"),
          now: h.getAttribute("aria-valuenow") } : {};
      })(),
    });
  })()`));
  const before = await snapshot();
  const firstMark = JSON.parse(await evaluate(`(() => {
    const r = document.querySelector("#turnRailMarks .turn-rail-mark").getBoundingClientRect();
    return JSON.stringify({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
  })()`));
  await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: firstMark.x, y: firstMark.y }, sessionId);
  await sleep(180);
  const hovered = await snapshot();
  const hoveredClass = await evaluate("document.querySelector('#turnRailMarks .turn-rail-mark').classList.contains('is-preview')");
  if (before.scrollTop <= 0) throw new Error("布局场景：合成消息没有撑出滚动范围，无法测轮次跳转");
  await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", button: "left", buttons: 1, clickCount: 1, x: firstMark.x, y: firstMark.y }, sessionId);
  await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", button: "left", buttons: 0, clickCount: 1, x: firstMark.x, y: firstMark.y }, sessionId);
  const jumped = await waitFor("document.querySelector('#turnRailMarks .turn-rail-mark.is-active') && document.querySelector('#turnRailMarks .turn-rail-mark.is-active').dataset.turn === '1'", 3000);
  await sleep(800);
  const afterJump = await snapshot();
  const dragHandle = async (side, dx) => {
    const p = JSON.parse(await evaluate(`(() => {
      const r = document.querySelector('.width-handle[data-side="${side}"]').getBoundingClientRect();
      return JSON.stringify({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
    })()`));
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: p.x, y: p.y }, sessionId);
    await sleep(80);
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", button: "left", buttons: 1, clickCount: 1, x: p.x, y: p.y }, sessionId);
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", button: "left", buttons: 1, x: p.x + dx, y: p.y + 8 }, sessionId);
    await sleep(150);
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", button: "left", buttons: 0, clickCount: 1, x: p.x + dx, y: p.y + 8 }, sessionId);
    await sleep(180);
  };
  await dragHandle("right", 100);
  const afterRight = await snapshot();
  await dragHandle("left", -20);
  const afterLeft = await snapshot();
  await cdp.send("Page.reload", { ignoreCache: true }, sessionId);
  const reloadedReady = await waitFor("!!(window.state && window.conv && window.TLHWidthControls)", 30000);
  await sleep(300);
  const afterReload = await snapshot();
  // §6 移动抽屉 a11y：宽屏时侧栏常显不 inert；缩到窄屏且抽屉关闭（在屏外）应 inert+aria-hidden，
  // 打开后移除；Esc 关闭后重新 inert，且焦点从抽屉还回唤出按钮。
  await cdp.send("Emulation.setDeviceMetricsOverride", {
    width: 800, height: 900, deviceScaleFactor: 1, mobile: false,
  }, sessionId);
  await sleep(250);
  const drawer = JSON.parse(await evaluate(`(async () => {
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    const sidebar = document.getElementById("sidebar");
    const snap = () => ({
      inert: sidebar.hasAttribute("inert"),
      ariaHidden: sidebar.getAttribute("aria-hidden"),
      open: document.body.classList.contains("sidebar-open"),
      focus: (document.activeElement && document.activeElement.id) || "",
    });
    window.dispatchEvent(new Event("resize"));
    await sleep(250);
    const closed = snap();
    document.getElementById("mobileMenu").click();
    await sleep(350);
    const opened = snap();
    const conv = document.querySelector("#convList .conv");
    if (conv && conv.focus) conv.focus();
    const focusInDrawer = !!(sidebar.contains && sidebar.contains(document.activeElement));
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    await sleep(350);
    const closedAgain = snap();
    return JSON.stringify({ closed, opened, focusInDrawer, closedAgain });
  })()`));
  const out = {
    ok: true, mode: "layout", before, hovered, hoveredClass, jumped, afterJump,
    afterRight, afterLeft, reloadedReady, afterReload, drawer, errors: clientErrors.slice(0, 8),
  };
  console.log(JSON.stringify(out));
  return 0;
}

export async function runAskSurfaceMode(session, args) {
  const { cdp, sessionId, evaluate, waitFor, clientErrors } = session;
  // ask_user 卡片：模拟自定义背景图的「按背景亮度切字色」状态，检查历史/实时两种
  // 挂载方式与普通回答气泡同一背景，且卡内实色按钮/输入框恢复主题原字色（不白字白底）。
  await cdp.send("Emulation.setDeviceMetricsOverride", {
    width: 1400, height: 900, deviceScaleFactor: 1, mobile: false,
  }, sessionId);
  if (!(await waitFor("!!(window.state && window.conv && window.addRow && window.showAskQuestion && window.renderTrace && window.syncWelcomeState)", 30000))) {
    throw new Error("询问卡片场景：聊天页没有就绪");
  }
  const snapshot = JSON.parse(await evaluate(`(() => {
    const app = document.getElementById("app");
    const thread = document.getElementById("thread");
    window.__hasModelBackground = true;
    const liveBub = window.addRow("assistant", "普通回答", null, null, null, "qwen");
    window.showAskQuestion(liveBub, {
      callId: "live-ask", question: "实时询问：选一个", options: ["甲", "乙"], ticket: "surface-test",
    });
    const tc = { id: "hist-ask", type: "function", function: {
      name: "ask_user", arguments: JSON.stringify({ question: "历史询问：选一个", options: ["A", "B"] }),
    } };
    window.renderTrace(null, tc, "操作者回答：A", thread);
    window.syncWelcomeState();
    app.classList.add("has-model-bg", "bg-ink-light");
    app.classList.remove("bg-ink-dark", "no-text-outline");
    // 2026-12-23 审计 FE-17：实时提问卡片也挂到 #thread 顶层（与历史一致），不再放进 assistant
    // 气泡；否则下一轮 startRound/finalizeRound 的 innerHTML 会把它清掉。
    const liveCard = thread.querySelector('.ask-card[data-call-id="live-ask"]');
    const histCard = thread.querySelector('.ask-card[data-call-id="hist-ask"]');
    if (!liveCard || !histCard) throw new Error("ask cards missing");
    if (liveCard.parentElement.parentElement !== thread) throw new Error("live ask card is not attached to #thread");
    const cs = (el) => getComputedStyle(el);
    const pick = (el) => ({
      left: Number(el.getBoundingClientRect().left.toFixed(1)),
      width: Number(el.getBoundingClientRect().width.toFixed(1)),
      color: cs(el).color, bgColor: cs(el).backgroundColor, bgImage: cs(el).backgroundImage,
      radius: cs(el).borderRadius, borderTop: cs(el).borderTopWidth, padding: cs(el).padding,
    });
    const opt = histCard.querySelector(".ask-option");
    const liveOpt = liveCard.querySelector(".ask-option");
    const input = liveCard.querySelector(".ask-answer");
    const questionEl = histCard.querySelector(".ask-question");
    return JSON.stringify({
      bodyColor: cs(document.body).color,
      adaptive: cs(document.querySelector(".chat")).getPropertyValue("--text").trim(),
      hist: pick(histCard), liveBubble: pick(liveBub), liveCard: pick(liveCard),
      questionColor: cs(questionEl).color,
      liveQuestionColor: cs(liveCard.querySelector(".ask-question")).color,
      titleColor: cs(questionEl.previousElementSibling).color,
      optionColor: cs(opt).color, optionBg: cs(opt).backgroundColor, optionOpacity: cs(opt).opacity,
      liveOptionColor: cs(liveOpt).color, liveOptionBg: cs(liveOpt).backgroundColor,
      inputColor: cs(input).color, inputBg: cs(input).backgroundColor,
      placeholderColor: getComputedStyle(input, "::placeholder").color,
    });
  })()`));
  const out = { ok: true, mode: "ask-surface", snapshot, errors: clientErrors.slice(0, 8) };
  console.log(JSON.stringify(out));
  return 0;
}
