// 聊天页等待/恢复场景的检查：Prefill 状态与进度条、软刷新、硬刷新续传、审批恢复。
import { sleep } from "./smoke-lib.mjs";

export async function checkPrefill(session, mode) {
  const { evaluate, waitFor } = session;
  // 上游在首帧前长时间准备（Python 侧设 delay_before）：气泡里必须有非空状态。
  const sawPending = await waitFor(`(() => {
    const el = document.querySelector("#thread .turn-pending");
    return !!(el && /Prefill/.test(el.textContent || ""));
  })()`, 15000);
  const before = JSON.parse(await evaluate(`JSON.stringify({
    pending: !!document.querySelector("#thread .turn-pending"),
    label: (document.querySelector("#thread .turn-pending-text") || {}).textContent || "",
    answer: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
    busy: !!(window.activeConvBusy && window.activeConvBusy()),
  })`));

  const progressSnap = () => evaluate(`JSON.stringify((() => {
    const wrap = document.querySelector("#thread .turn-pending-progress");
    const bar = document.querySelector("#thread .turn-pending-bar");
    const fill = document.querySelector("#thread .turn-pending-bar > i");
    return { hidden: !wrap || wrap.hidden, pct: (document.querySelector("#thread .turn-pending-pct") || {}).textContent || "",
      width: fill ? fill.style.width : "", role: bar ? bar.getAttribute("role") : "",
      now: bar ? bar.getAttribute("aria-valuenow") : "", valuetext: bar ? bar.getAttribute("aria-valuetext") : "" };
  })())`);
  let at40 = null, at80 = null;
  if (mode === "prefill-progress") {
    await waitFor('((document.querySelector("#thread .turn-pending-pct") || {}).textContent || "") === "40%"', 5000);
    at40 = JSON.parse(await progressSnap());
    await waitFor('((document.querySelector("#thread .turn-pending-pct") || {}).textContent || "") === "80%"', 5000);
    at80 = JSON.parse(await progressSnap());
  }
  const answerSeen = await waitFor(`(() => {
    const b = document.querySelector("#thread .row.assistant .bub");
    return !!(b && !b.querySelector(".turn-pending") && (b.textContent || "").trim());
  })()`, 30000);
  await sleep(120);
  const after = JSON.parse(await evaluate(`JSON.stringify({
    pending: !!document.querySelector("#thread .turn-pending"),
    answer: ((document.querySelector("#thread .row.assistant .bub") || {}).textContent || "").trim(),
  })`));
  if (!sawPending || !answerSeen) throw new Error("Prefill 状态或首字没有出现：" + JSON.stringify({ sawPending, answerSeen, before, after }));
  return { sawPending, answerSeen, before, after, at40, at80 };
}

export async function checkSoftRefresh(session) {
  const { evaluate, waitFor } = session;
  const partial = await waitFor(
    `!!((document.querySelector("#thread .stream-raw") || {}).textContent || "").trim()`, 15000);
  if (!partial) throw new Error("没有等到流式正文，无法测软刷新");
  await evaluate(`(() => {
    window.__softMarker = "same-document";
    document.getElementById("openSettings").click();
    return true;
  })()`);
  const opened = await waitFor(`!!(window.setMask && window.setMask.style.display !== "none")`, 5000);
  await evaluate(`(() => {
    document.getElementById("sSystem").value = "未保存的设置草稿（软刷新不能覆盖）";
    return true;
  })()`);
  const before = JSON.parse(await evaluate(`JSON.stringify({
    marker: window.__softMarker || "",
    open: !!window.setMask && window.setMask.style.display !== "none",
    draft: document.getElementById("sSystem").value,
    answer: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
    busy: !!(window.activeConvBusy && window.activeConvBusy()),
  })`));
  const soft = JSON.parse(await evaluate(`(async () => JSON.stringify({ ok: await window.tlhSoftRefresh() }))()`));
  const softImmediate = await evaluate(`document.getElementById("sSystem").value`);
  await sleep(500);
  const after = JSON.parse(await evaluate(`JSON.stringify({
    marker: window.__softMarker || "",
    open: !!window.setMask && window.setMask.style.display !== "none",
    draft: document.getElementById("sSystem").value,
    answer: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
    busy: !!(window.activeConvBusy && window.activeConvBusy()),
  })`));
  after.softImmediate = softImmediate;
  const check = { opened, soft, before, after,
    grew: after.answer.length > before.answer.length };
  await evaluate("window.setClose ? window.setClose() : true");
  return check;
}

export async function checkHardReload(session) {
  const { cdp, sessionId, evaluate, waitFor, clientErrors } = session;
  const partial = await waitFor(
    `!!((document.querySelector("#thread .stream-raw") || {}).textContent || "").trim()`, 15000);
  if (!partial) throw new Error("没有等到流式正文，无法测硬刷新");
  const before = JSON.parse(await evaluate(`JSON.stringify({
    conv: window.conv().id,
    answer: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
    busy: !!(window.activeConvBusy && window.activeConvBusy()),
    roles: window.conv().messages.map((m) => m.role),
  })`));
  await evaluate(`(() => { window.__beforeReloadMarker = "old-document"; return true; })()`);
  await cdp.send("Page.reload", { ignoreCache: true }, sessionId);
  const ready = await waitFor(`!!(window.state && window.conv && window.conv() && window.tlhSoftRefresh)`, 30000);
  if (!ready) throw new Error("硬刷新后聊天页没就绪");
  const markerGone = await evaluate(`typeof window.__beforeReloadMarker === "undefined"`);
  const trace = [];
  let reattached = false;
  const traceStart = Date.now();
  for (let i = 0; i < 160; i += 1) {
    let snap = null;
    try {
      snap = JSON.parse(await evaluate(`JSON.stringify({
        busy: !!(window.activeConvBusy && window.activeConvBusy()),
        local: !!(window.localStreamForConv && window.localStreamForConv(window.conv().id)),
        remote: !!(window.remoteRunForConv && window.remoteRunForConv(window.conv().id)),
        pending: !!document.querySelector("#thread .turn-pending"),
        pendingLabel: (document.querySelector("#thread .turn-pending-text") || {}).textContent || "",
        raw: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
        roles: window.conv().messages.map((m) => m.role),
        modelId: window.modelId || "",
        convModel: window.conv().model || "",
        remoteEntry: window.remoteRunForConv ? window.remoteRunForConv(window.conv().id) : null,
      })`));
    } catch (e) { snap = { error: String(e).slice(0, 120) }; }
    const prev = trace[trace.length - 1] || {};
    if (snap && snap.roles && (i === 0 || (snap.busy !== prev.busy
        || snap.roles.length !== (prev.roles || []).length
        || !!snap.raw !== !!prev.raw || !!snap.modelId !== !!prev.modelId))) {
      trace.push(Object.assign({ ms: Date.now() - traceStart }, snap));
    }
    if (snap && snap.busy && snap.raw && snap.raw.trim()) { reattached = true; break; }
    if (snap && snap.roles && !snap.busy && snap.roles.includes("assistant")) break;
    await sleep(100);
  }
  const during = JSON.parse(await evaluate(`JSON.stringify({
    conv: window.conv().id,
    markerGone: typeof window.__beforeReloadMarker === "undefined",
    busy: !!(window.activeConvBusy && window.activeConvBusy()),
    answer: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
    pending: !!document.querySelector("#thread .turn-pending"),
    roles: window.conv().messages.map((m) => m.role),
  })`));
  if (!reattached) throw new Error("硬刷新后没有重新接上正在生成的回答：" + JSON.stringify({ before, during, trace, errors: clientErrors.slice(-8) }));
  return { before, ready, markerGone, reattached, during, trace };
}

export async function checkHardReloadApproval(session) {
  const { cdp, sessionId, evaluate, waitFor, waitForSelector } = session;
  const opened = await waitForSelector(".dlg .approve-args", 20000);
  if (!opened) throw new Error("硬刷新前没有出现审批框");
  await evaluate(`(() => { window.__beforeReloadMarker = "old-document"; return true; })()`);
  await cdp.send("Page.reload", { ignoreCache: true }, sessionId);
  const ready = await waitFor(`!!(window.state && window.conv && window.conv() && window.tlhSoftRefresh)`, 30000);
  const reopened = ready && await waitForSelector(".dlg .approve-args", 20000);
  const snap = reopened ? JSON.parse(await evaluate(`JSON.stringify({
    markerGone: typeof window.__beforeReloadMarker === "undefined",
    busy: !!(window.activeConvBusy && window.activeConvBusy()),
    approvalOpen: !!document.querySelector(".dlg .approve-args"),
    pending: (document.querySelector("#thread .turn-pending-text") || {}).textContent || "",
  })`)) : {};
  const check = { ready, reopened, snap };
  if (!reopened) throw new Error("硬刷新后审批框没有恢复：" + JSON.stringify(check));
  // 点恢复后的允许按钮，等正常收尾。
  for (let i = 0; i < 80; i += 1) {
    const done = await evaluate(`(() => {
      const pre = document.querySelector(".dlg .approve-args");
      if (!pre) return true;
      const dlg = pre.closest(".dlg");
      const btn = dlg && dlg.querySelector("[data-yes]");
      if (btn) btn.click();
      return false;
    })()`);
    if (done) break;
    await sleep(200);
  }
  return check;
}

export async function checkApprovalStatus(session) {
  const { evaluate, waitFor } = session;
  // 无正文/思考、模型先调用工具：审批等待期间气泡里也要有「正在调用工具」。
  const sawCall = await waitFor(`(() => {
    const el = document.querySelector("#thread .turn-pending-text");
    return !!(el && /正在调用工具：write_file/.test(el.textContent || ""));
  })()`, 15000);
  const snap = JSON.parse(await evaluate(`JSON.stringify({
    pending: !!document.querySelector("#thread .turn-pending"),
    label: (document.querySelector("#thread .turn-pending-text") || {}).textContent || "",
    raw: (document.querySelector("#thread .stream-raw") || {}).textContent || "",
    think: !!document.querySelector("#thread details.think"),
    approvalOpen: !!document.querySelector(".dlg .approve-args"),
  })`));
  if (!sawCall || !snap.pending || snap.raw || snap.think) {
    throw new Error("先调工具时没有可见提示：" + JSON.stringify(snap));
  }
  return { sawCall, snap };
}
