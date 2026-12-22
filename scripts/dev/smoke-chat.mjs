// 真聊天页场景：开开关发一句 → 等服务端落库；覆盖审批、停止/删除、切会话与滚动。
import { sleep } from "./smoke-lib.mjs";
import {
  checkApprovalStatus, checkHardReload, checkHardReloadApproval,
  checkPrefill, checkSoftRefresh,
} from "./smoke-chat-states.mjs";

export function isChatMode(mode) {
  return mode === "chat" || mode.startsWith("approval") || mode === "abort" ||
    mode === "abort-delete" || mode === "switch" || mode === "scroll" ||
    mode === "prefill" || mode === "prefill-progress" || mode === "soft-refresh" ||
    mode === "hard-reload" || mode === "hard-reload-approval";
}

export async function runChatMode(session, args) {
  const { evaluate, waitFor, waitForSelector, clientErrors } = session;
  let switchGate = null;
  let scrollCheck = null;
  let deleteCheck = null;
  let prefillCheck = null;
  let softRefreshCheck = null;
  let hardReloadCheck = null;
  let toolPendingCheck = null;
  let reloadApprovalCheck = null;
  let messagesBefore = 0;
  const mode = String(args.mode || "chat");
  // 真聊天页：开开关 → 往输入框发一句 → 等服务端把消息写回来
  if (!(await waitFor("!!(window.state && window.conv && window.conv())", 30000))) {
    throw new Error("聊天页没就绪（state/conv 拿不到）");
  }
  if (args["new-conv"]) {
    const newId = await evaluate(`(() => {
      const w = window.state.workspaces.find((x) => x.id === window.state.activeWs);
      if (!w) return "";
      const c = window.newConv(${JSON.stringify(String(args["conv-title"] || "冒烟测试"))});
      if (${JSON.stringify(String(args.model || ""))}) c.model = ${JSON.stringify(String(args.model || ""))};
      w.convs.push(c);
      window.state.activeConv = c.id;
      window.save();
      window.renderAll();
      return c.id;
    })()`);
    if (!newId) throw new Error("没有工作区，无法新建测试会话");
    await sleep(1000);
  }
  if (args["conv-id"]) {
    await evaluate(`(() => {
      const want = ${JSON.stringify(String(args["conv-id"]))};
      for (const w of window.state.workspaces || []) {
        const hit = (w.convs || []).find((c) => c && String(c.id) === want);
        if (hit) {
          window.state.activeWs = w.id;
          window.state.activeConv = hit.id;
          window.save();
          window.renderAll();
          return true;
        }
      }
      return false;
    })()`);
    await sleep(600);
  }
  messagesBefore = Number(await evaluate("window.conv() ? window.conv().messages.length : 0")) || 0;
  await evaluate(`(() => {
    window.state.settings.serverAgent = true;
    window.modelId = window.conv().model || window.modelId || "qwen";
    const input = document.getElementById("input");
    input.value = ${JSON.stringify(String(args.prompt))};
    window.send();
    return true;
  })()`);
  if (mode === "prefill" || mode === "prefill-progress") {
    prefillCheck = await checkPrefill(session, mode);
  }
  if (mode === "soft-refresh") {
    softRefreshCheck = await checkSoftRefresh(session);
  }
  if (mode === "hard-reload") {
    hardReloadCheck = await checkHardReload(session);
  }
  if (mode === "hard-reload-approval") {
    reloadApprovalCheck = await checkHardReloadApproval(session);
  }
  if (mode === "approval-status") {
    toolPendingCheck = await checkApprovalStatus(session);
  }
  if (mode.startsWith("approval")) {
    if (!(await waitForSelector("[data-yes]", 45000))) {
      throw new Error("没等到审批弹窗");
    }
    const selector = mode === "approval-deny" ? "[data-no]" : "[data-yes]";
    // 页面上可能同时叠着别的弹窗（首次运行会弹设置），所以只点**审批框**里的按钮：
    // 它由 approveTool 渲染，body 里一定有 .approve-args。
    // 另外弹窗元素先出现、onclick 后绑定，点一次可能落空 —— 点到它消失为止。
    const click = `(() => {
      const pre = document.querySelector(".dlg .approve-args");
      const dlg = pre ? pre.closest(".dlg") : null;
      if (!dlg) return false;
      const btn = dlg.querySelector(${JSON.stringify(selector)});
      if (btn) btn.click();
      return !document.querySelector(".dlg .approve-args");
    })()`;
    let closed = false;
    for (let i = 0; i < 60; i += 1) {
      closed = await evaluate(click);
      if (closed) break;
      await sleep(250);
    }
    if (!closed) {
      const info = await evaluate(`JSON.stringify({
        count: document.querySelectorAll("[data-yes]").length,
        titles: Array.from(document.querySelectorAll(".dlg-h")).map((n) => n.textContent),
        agent: !!(window.state && window.state.settings && window.state.settings.serverAgent),
        roles: (window.conv ? window.conv().messages : []).map((m) => m.role),
        thread: ((document.querySelector("#thread") || {}).textContent || "").slice(-300),
      })`);
      throw new Error("审批弹窗点不掉：" + info + " | 页面错误：" + clientErrors.slice(0, 3).join(" ; "));
    }
  }
  if (mode === "abort" || mode === "abort-delete") {
    // 给上游留出吐前几段的时间再点停止；太早停止等同"还没开始"，测不到中断落库
    if (args["abort-when-text"]) {
      await waitFor("!!document.querySelector('#thread .row.assistant .bub .stream-raw') || [...document.querySelectorAll('#thread details.think summary')].some((s) => s.textContent.indexOf('思考中') >= 0)", 20000);
    } else {
      await sleep(Number(args["abort-after"] || 1200));
    }
    await evaluate("window.stopStream(); true");
    // 不手动 loadState：页面自己要在断线后等落库再重绘（2026-12-14 修复），
    // 这里只等 agent-render/state 的轮询把中断占位和删除入口带回来。
  }
  if (mode === "abort-delete") {
    const delSelector = String(args["delete-selector"] || ".delq");
    if (!(await waitForSelector("#thread " + delSelector, 20000))) {
      throw new Error("停止后没有出现删除入口：" + delSelector);
    }
    const before = JSON.parse(await evaluate(`JSON.stringify({
      answer: !!document.querySelector("#thread .row.assistant .bub"),
      delq: document.querySelectorAll("#thread .delq").length,
      del: document.querySelectorAll("#thread .del").length,
    })`));
    await evaluate("document.querySelector('#thread " + delSelector + "').click(); true");
    if (!(await waitForSelector(".dlg [data-yes]", 5000))) {
      throw new Error("点击删除后没有确认窗口");
    }
    // 模拟确认窗口打开期间另一个 reload/409 冲突重绘线程。
    await evaluate("(async () => { await window.loadState({ preserveActive: true }); window.renderAll(); return true; })()");
    await sleep(400);
    const during = JSON.parse(await evaluate(`JSON.stringify({
      dialog: !!document.querySelector(".dlg [data-yes]"),
      answer: !!document.querySelector("#thread .row.assistant .bub"),
      delq: document.querySelectorAll("#thread .delq").length,
      del: document.querySelectorAll("#thread .del").length,
    })`));
    await evaluate("document.querySelector('.dlg [data-yes]').click(); true");
    const deleted = await waitFor(`!document.querySelector('.dlg [data-yes]') && window.conv().messages.length === ${messagesBefore} && !window.busy`, 20000);
    const after = JSON.parse(await evaluate(`JSON.stringify({
      messages: window.conv().messages.length,
      answer: !!document.querySelector("#thread .row.assistant .bub"),
    })`));
    deleteCheck = { before, during, after, deleted, messagesBefore };
    console.log(JSON.stringify({ ok: deleted, mode: "abort-delete", deleteCheck }));
    return deleted ? 0 : 1;
  }
  if (mode === "switch") {
    // 回答中切到新会话：旧流必须继续，且新会话发送要按单模型规则被拦截。
    const c1 = await evaluate("(() => { window.__c1 = window.conv().id; return window.__c1; })()");
    await evaluate("document.getElementById('convNew').click(); true");
    const switched = await waitFor(
      `window.conv().id !== ${JSON.stringify(c1)} && !!(document.querySelector('.conv-busy'))`, 10000);
    if (!switched) throw new Error("切会话后没出现运行标记，或旧会话流被中止");
    await evaluate(`(() => {
      const input = document.getElementById("input");
      input.value = "另一个会话里的草稿";
      input.dispatchEvent(new Event("input", { bubbles: true }));
      document.getElementById("btnSend").click();
      return true;
    })()`);
    await sleep(350);
    switchGate = JSON.parse(await evaluate(`JSON.stringify({
      busy: !!window.busy,
      active: window.conv().id,
      queue: window.conv().queue.length,
      messages: window.conv().messages.length,
      input: document.getElementById("input").value,
      spinners: document.querySelectorAll(".conv-busy").length,
    })`));
    // 等过保存防抖：后台流更新服务端 updatedAt 时，切会话的保存会撞 409；
    // 当前选择不能被服务端旧 active 抢回去。
    await sleep(800);
    switchGate.stayed = JSON.parse(await evaluate(`JSON.stringify({
      active: window.conv().id, busy: !!window.busy,
    })`));
    // 在旧流还没结束前切回去，检验会话线程缓存/实时气泡没有丢。
    await evaluate(`(() => {
      const rows = Array.from(document.querySelectorAll("#convList .conv"));
      const old = rows.find((r) => r.textContent.includes("浏览器冒烟")) || rows[1];
      if (old) old.click();
      else { window.state.activeConv = window.__c1; window.save(); window.renderAll(); }
      return true;
    })()`);
    await waitFor(`window.conv().id === ${JSON.stringify(c1)}`, 10000);
  }
  if (mode === "scroll") {
    // 等答案已经撑出滚动空间后把滚动条拉到顶部：回答继续增长时不能把它抢回底部。
    const obs = [];
    let hadScroll = false;
    for (let i = 0; i < 100; i += 1) {
      const x = JSON.parse(await evaluate(`(() => {
        const b = document.getElementById("chatScroll");
        const t = document.getElementById("thread");
        return JSON.stringify({ busy: !!window.busy, h: b ? b.scrollHeight : 0,
          c: b ? b.clientHeight : 0, text: (t || {}).textContent ? t.textContent.length : 0,
          rows: document.querySelectorAll("#thread .row").length,
          stream: !!(window.streamForConv && window.conv() && window.streamForConv(window.conv().id)),
          msg: (window.conv() ? window.conv().messages.length : -1) });
      })()`));
      if (i % 4 === 0) obs.push(x);
      if (x.busy && x.h > x.c + 200) { hadScroll = true; break; }
      await sleep(250);
    }
    if (!hadScroll) throw new Error("滚动测试时回答没有持续输出或没有撑出页面高度：" + JSON.stringify(obs.slice(-6)));
    await evaluate("document.getElementById('chatScroll').scrollTop = 0; true");
    await sleep(1200);
    scrollCheck = { during: JSON.parse(await evaluate(`(() => {
      const b = document.getElementById("chatScroll");
      return JSON.stringify({ top: b.scrollTop, height: b.scrollHeight, client: b.clientHeight, busy: !!window.busy });
    })()`)) };
  }

  const ok = await waitFor(
    `window.conv().messages.some((m) => m.role === "assistant")
      && !(typeof window.activeConvBusy === "function" && window.activeConvBusy())`, 60000);
  if (!ok) {
    const diag = await evaluate(`JSON.stringify({
      busy: !!window.busy,
      roles: (window.conv ? window.conv().messages : []).map((m) => m.role),
      dialog: !!document.querySelector("[data-yes]"),
      thread: ((document.querySelector("#thread") || {}).textContent || "").slice(0, 300),
      ctrl: !!window.ctrl,
    })`);
    throw new Error("聊天页没有出现回答：" + diag);
  }
  const messages = JSON.parse(await evaluate("JSON.stringify(window.conv().messages)"));
  const assistant = messages.filter((m) => m.role === "assistant").pop() || {};
  const user = messages.filter((m) => m.role === "user").pop() || {};
  if (!user.content) throw new Error("提问没有落库：" + JSON.stringify(messages));
  if (!assistant.content && !assistant.interrupted && !assistant.failed) {
    throw new Error("助手消息是空的：" + JSON.stringify(assistant));
  }
  const deleteButtons = JSON.parse(await evaluate(`JSON.stringify({
    question: document.querySelectorAll("#thread .delq").length,
    round: document.querySelectorAll("#thread .del").length,
  })`));
  if (scrollCheck) {
    scrollCheck.after = JSON.parse(await evaluate(`(() => {
      const b = document.getElementById("chatScroll");
      return JSON.stringify({ top: b.scrollTop, height: b.scrollHeight, client: b.clientHeight, busy: !!window.busy });
    })()`));
  }
  const out = {
    ok: true, mode: mode, user: user.content, content: assistant.content,
    interrupted: !!assistant.interrupted, failed: !!assistant.failed,
    roles: messages.map((m) => m.role),
    tools: messages.filter((m) => m.role === "tool").map((m) => m.content),
    deleteButtons: deleteButtons,
  };
  if (switchGate) out.switchGate = switchGate;
  if (scrollCheck) out.scrollCheck = scrollCheck;
  if (prefillCheck) out.prefillCheck = prefillCheck;
  if (softRefreshCheck) out.softRefreshCheck = softRefreshCheck;
  if (hardReloadCheck) out.hardReloadCheck = hardReloadCheck;
  if (toolPendingCheck) out.toolPendingCheck = toolPendingCheck;
  if (reloadApprovalCheck) out.reloadApprovalCheck = reloadApprovalCheck;
  console.log(JSON.stringify(out));
  return 0;
}
