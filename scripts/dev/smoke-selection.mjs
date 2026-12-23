// 聊天文字选区：回答流式结束 / 流式气泡定稿后，已选中的文字不能被重绘清掉。
// 场景 A：回答还在流式输出时，选中「旧回答」——回合结束 renderChat 重建线程后仍保持。
// 场景 B：选中正在流式输出的回答本身——finalizeRound 替换气泡内容 & 回合结束重建后仍保持。
import { sleep } from "./smoke-lib.mjs";

export async function runSelectionMode(session, args) {
  const { evaluate: ev, waitFor, clientErrors } = session;
  const js = async (expr) => JSON.parse(await ev("(async()=>JSON.stringify(await (" + expr + ")))()"));
  const out = { ok: true, mode: "selection" };
  const selState = () => js(`(() => {
    const sel = window.getSelection ? window.getSelection() : null;
    const r = sel && sel.rangeCount ? sel.getRangeAt(0) : null;
    const thread = document.getElementById("thread");
    return { text: sel ? sel.toString() : "", ranges: sel ? sel.rangeCount : -1,
      connected: !!(r && r.startContainer && r.startContainer.isConnected),
      inThread: !!(r && thread && thread.contains(r.startContainer)),
      busy: !!(window.activeConvBusy && window.activeConvBusy()),
      active: document.activeElement ? (document.activeElement.id || document.activeElement.tagName) : "",
      msgs: (window.conv && window.conv()) ? (window.conv().messages || []).length : null };
  })()`);
  const selectIn = (exprEl, start, end) => js(`(() => {
    const el = ${exprEl};
    if (!el) return { error: "no element" };
    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    let t, seen = 0, sn = null, so = 0, en = null, eo = 0;
    while ((t = w.nextNode())) {
      const len = t.nodeValue.length;
      if (!sn && ${start} < seen + len) { sn = t; so = ${start} - seen; }
      if (sn && ${end} <= seen + len) { en = t; eo = ${end} - seen; break; }
      seen += len;
    }
    if (!sn || !en) return { error: "range out of text", len: el.textContent.length };
    const r = document.createRange();
    r.setStart(sn, so); r.setEnd(en, eo);
    const sel = window.getSelection();
    sel.removeAllRanges(); sel.addRange(r);
    return { text: sel.toString() };
  })()`);
  const ready = () => waitFor(`!!(window.state && window.conv && window.conv() && document.getElementById("input")
    && document.querySelectorAll("#thread .row.assistant .bub").length >= 1)`, 30000);
  const beginTurn = async (text) => {
    await ev(`(() => {
      window.state.settings.serverAgent = true;
      window.modelId = window.conv().model || "qwen";
      const i = document.getElementById("input");
      i.value = ${JSON.stringify(text)};
      i.dispatchEvent(new Event("input", { bubbles: true }));
      return true;
    })()`);
    await sleep(700);
    await ev(`document.getElementById("btnSend").click()`);
    await waitFor(`!!(window.activeConvBusy && window.activeConvBusy())`, 8000);
  };

  await ready();
  await sleep(1400);   // 等首屏默认值/自动保存落定
  await ev(`(() => { window.state.settings.serverAgent = true; window.modelId = window.conv().model || "qwen"; return true; })()`);

  // ---------- A：流式中选旧回答 ----------
  await beginTurn("选区测试一：请流式输出");
  await waitFor(`(() => { const b = document.querySelectorAll("#thread .row.assistant .bub");
    return b.length >= 2 && /STREAM-A-/.test(b[b.length - 1].textContent || ""); })()`, 15000);
  const oldSel = await selectIn(`document.querySelectorAll("#thread .row.assistant .bub")[0]`, 5, 24);
  out.oldSelected = oldSel;
  await sleep(300);
  out.oldDuring = await selState();
  await waitFor(`(() => { const ms = (window.conv().messages || []).filter((m) => m.role === "assistant");
    const last = ms[ms.length - 1] || {};
    return !(window.activeConvBusy && window.activeConvBusy()) && /STREAM-A-END/.test(String(last.content || "")); })()`, 30000);
  await sleep(800);
  out.oldAfterEnd = await selState();
  await sleep(3200);   // 再等一轮空闲轮询，选区仍在
  out.oldAfterIdle = await selState();

  // ---------- B：选中正在流式输出的气泡 ----------
  await beginTurn("选区测试二：请再流式输出");
  await waitFor(`(() => { const b = document.querySelectorAll("#thread .row.assistant .bub");
    return b.length >= 3 && /STREAM-B-0/.test(b[b.length - 1].textContent || "") && /STREAM-B-1/.test(b[b.length - 1].textContent || ""); })()`, 15000);
  const streamSel = await selectIn(`document.querySelectorAll("#thread .row.assistant .bub")[document.querySelectorAll("#thread .row.assistant .bub").length - 1]`, 2, 19);
  out.streamSelected = streamSel;
  await sleep(300);
  out.streamDuring = await selState();
  await waitFor(`(() => { const ms = (window.conv().messages || []).filter((m) => m.role === "assistant");
    const last = ms[ms.length - 1] || {};
    return !(window.activeConvBusy && window.activeConvBusy()) && /STREAM-B-END/.test(String(last.content || "")); })()`, 30000);
  await sleep(800);
  out.streamAfterEnd = await selState();
  await sleep(3200);
  out.streamAfterIdle = await selState();

  // ---------- C：整段选中（元素边界 selectNodeContents）后手动 renderChat 重绘 ----------
  out.renderSelected = await js(`(() => {
    const el = document.querySelectorAll("#thread .row.assistant .bub")[0];
    const r = document.createRange(); r.selectNodeContents(el);
    const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(r);
    return { text: sel.toString() };
  })()`);
  await ev(`(() => { if (window.renderChat) window.renderChat({ noScroll: true }); return true; })()`);
  await sleep(500);
  out.renderAfter = await selState();
  await sleep(1200);
  out.renderAfterIdle = await selState();

  // ---------- D：流式阶段选原始 markdown（含 ** 标记），定稿后标记被渲染掉 ----------
  await beginTurn("选区测试三：markdown 流式");
  await waitFor(`(() => { const b = document.querySelectorAll("#thread .row.assistant .bub");
    const t = b.length ? (b[b.length - 1].textContent || "") : "";
    return /\\*\\*加粗开头\\*\\*/.test(t) && /行内代码/.test(t); })()`, 15000);
  const mdSel = await selectIn(`(() => { const b = document.querySelectorAll("#thread .row.assistant .bub"); return b[b.length - 1]; })()`, 0, 10);
  out.mdSelected = mdSel;
  await sleep(250);
  out.mdDuring = await selState();
  await waitFor(`(() => { const ms = (window.conv().messages || []).filter((m) => m.role === "assistant");
    const last = ms[ms.length - 1] || {};
    return !(window.activeConvBusy && window.activeConvBusy()) && /STREAM-C-END/.test(String(last.content || "")); })()`, 30000);
  await sleep(800);
  out.mdAfterEnd = await selState();
  await sleep(1800);
  out.mdAfterIdle = await selState();
  // 选区还在时应保留原始 markdown（未定稿/未重绘）；清掉选区后应自动补定稿+重绘成 <strong>。
  out.mdBeforeCollapse = await js(`(() => ({
    marked: /\\*\\*加粗开头\\*\\*/.test(document.getElementById("thread").textContent || ""),
    strong: !!document.querySelector("#thread strong") }))()`);
  await ev(`(() => { const s = window.getSelection(); if (s) s.removeAllRanges(); return true; })()`);
  await sleep(1000);
  out.mdAfterCollapse = await js(`(() => ({
    marked: /\\*\\*加粗开头\\*\\*/.test(document.getElementById("thread").textContent || ""),
    strong: !!document.querySelector("#thread strong"),
    busy: !!(window.activeConvBusy && window.activeConvBusy()),
    selLen: String(window.getSelection() || "").length }))()`);
  // ---------- E：选中等待状态（Prefill 标签+百分比）→ 首 token 改状态标签/进度 ----------
  await beginTurn("选区测试四：等待状态");
  await waitFor(`(() => { const b = document.querySelectorAll("#thread .row.assistant .bub");
    const last = b[b.length - 1]; const p = last && last.querySelector(".turn-pending");
    return !!(p && /正在处理上下文（Prefill）/.test(p.textContent || "")); })()`, 9000);
  out.pendingSelected = await js(`(() => {
    const b = document.querySelectorAll("#thread .row.assistant .bub");
    const p = b[b.length - 1].querySelector(".turn-pending");
    const r = document.createRange(); r.selectNodeContents(p);
    const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(r);
    return { text: sel.toString(), rawLen: p.textContent.length };
  })()`);
  await sleep(200);
  out.pendingDuring = await selState();
  await waitFor(`(() => { const ms = (window.conv().messages || []).filter((m) => m.role === "assistant");
    const last = ms[ms.length - 1] || {};
    return !(window.activeConvBusy && window.activeConvBusy()) && /STREAM-D-END/.test(String(last.content || "")); })()`, 30000);
  await sleep(800);
  out.pendingAfterEnd = await selState();
  await sleep(1500);
  out.pendingAfterIdle = await selState();
  await ev(`(() => { const s = window.getSelection(); if (s) s.removeAllRanges(); return true; })()`);
  await sleep(900);
  out.pendingAfterCollapse = await js(`(() => {
    const b = document.querySelectorAll("#thread .row.assistant .bub");
    const last = b[b.length - 1];
    const p = last ? last.querySelector(".turn-pending") : null;
    return { pendingText: p ? p.textContent : "", hasPending: !!p,
      selLen: String(window.getSelection() || "").length,
      busy: !!(window.activeConvBusy && window.activeConvBusy()) };
  })()`);
  // ---------- F：流式思考过程正文选中 → 后续 reasoning delta / 回答定稿 ----------
  await beginTurn("选区测试五：思考过程");
  await waitFor(`(() => { const b = document.querySelectorAll("#thread .row.assistant .bub");
    const body = b.length ? b[b.length - 1].querySelector(".think .body") : null;
    return !!(body && (body.textContent || "").trim().length >= 10); })()`, 15000);
  await ev(`(() => { const b = document.querySelectorAll("#thread .row.assistant .bub");
    const d = b.length ? b[b.length - 1].querySelector(".think") : null;
    if (d) d.open = true; return true; })()`);
  await sleep(150);
  out.thinkSelected = await selectIn(`(() => { const b = document.querySelectorAll("#thread .row.assistant .bub");
    return b[b.length - 1].querySelector(".think .body"); })()`, 3, 18);
  await sleep(250);
  out.thinkDuring = await selState();
  await waitFor(`(() => { const ms = (window.conv().messages || []).filter((m) => m.role === "assistant");
    const last = ms[ms.length - 1] || {};
    return !(window.activeConvBusy && window.activeConvBusy()) && /STREAM-F-END/.test(String(last.content || "")); })()`, 30000);
  await sleep(800);
  out.thinkAfterEnd = await selState();
  await sleep(1500);
  out.thinkAfterIdle = await selState();

  // ---------- G：真实根因——鼠标拖选后 activeElement=body；syncAgentRuns→refreshBusyUI 不得抢焦点回输入框 ----------
  await ev(`(() => { const s = window.getSelection(); if (s) s.removeAllRanges(); return true; })()`);
  await sleep(800);
  out.focusSelected = await selectIn(`document.querySelectorAll("#thread .row.assistant .bub")[0]`, 5, 24);
  out.focusBlur = await js(`(() => {
    const a = document.activeElement;
    if (a && typeof a.blur === "function") a.blur();
    return { active: document.activeElement ? (document.activeElement.id || document.activeElement.tagName) : "",
      text: String(window.getSelection() || "") };
  })()`);
  await sleep(200);
  out.focusAfterBlur = await selState();
  await ev(`(async () => { if (window.syncAgentRuns) await window.syncAgentRuns({ force: true }); return true; })()`);
  await sleep(700);
  out.focusAfterSync = await selState();
  await sleep(1300);
  out.focusAfterIdle = await selState();
  out.clientErrors = clientErrors.slice(0, 8);
  console.log(JSON.stringify(out));
  return 0;
}
