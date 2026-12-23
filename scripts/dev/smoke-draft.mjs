// 聊天页草稿清理场景：发送后服务端/内存草稿应与输入框一致为空；
// 删别的会话/重新加载不能把已发送内容带回；发送中重新输入的新草稿要保留。
import { sleep } from "./smoke-lib.mjs";

export async function runDraftMode(session, args) {
  const { cdp, sessionId, evaluate: ev, waitFor, clientErrors } = session;
  const js = async (expr) => JSON.parse(await ev("(async()=>JSON.stringify(await (" + expr + ")))()"));
  const snap = () => js(`(async () => {
    const c = (window.conv && window.conv && window.conv()) || null;
    const s = await fetch("/api/sessions", { cache: "no-store" }).then((r) => r.json());
    const cs = ((s.data && s.data.workspaces) || []).flatMap((w) => w.convs || []);
    const c1 = cs.find((x) => x.id === "c1") || {};
    return { input: (document.getElementById("input") || {}).value || "",
      convDraft: c ? c.draft : null, active: c ? c.id : null,
      convs: cs.map((x) => x.id), serverDraft: c1.draft,
      msgs: c ? (c.messages || []).length : 0,
      busy: !!(window.activeConvBusy && window.activeConvBusy()) };
  })()`);
  const ready = () => waitFor(`!!(window.state && window.conv && window.conv() && window.applyDraft
    && document.getElementById("input"))`, 30000);
  const out = { ok: true, mode: "draft" };
  await ready();
  await waitFor(`document.activeElement && document.activeElement.id === "input"`, 20000);
  await sleep(1200);   // 等首屏 trustSig/默认值保存落定，避免与输入防抖的第一次 flush 抢 CAS
  await ev(`(() => { window.state.settings.serverAgent = true; window.modelId = window.conv().model || "qwen"; return true; })()`);

  // 1) 输入 -> 等防抖保存 -> 发送 -> 回合结束：草稿应为空（内存/服务端）
  const SENT = "DRAFT-SENT-12345";
  await ev(`(() => { const i = document.getElementById("input"); i.value = ${JSON.stringify(SENT)};
    i.dispatchEvent(new Event("input", { bubbles: true })); return true; })()`);
  await sleep(1000);
  out.afterTyping = await snap();
  await ev(`document.getElementById("btnSend").click()`);
  out.turn1Done = await waitFor(`(() => { const c = window.conv && window.conv(); if (!c) return false;
    const ms = c.messages || [];
    return !(window.activeConvBusy && window.activeConvBusy())
      && ms.some((m) => m.role === "assistant" && String(m.content || "").includes("DRAFT-ANSWER-1")); })()`, 30000);
  await sleep(800);
  out.afterTurn = await snap();

  // 2) 删另一个空会话（会调 applyDraft；修复前这里会把已发文本填回输入框）
  await ev(`(() => { const els = Array.from(document.querySelectorAll("#convList .conv"));
    const c2 = els.find((el) => (el.querySelector(".tt") || {}).textContent === "另一个会话");
    if (c2) c2.querySelector(".del").click(); return true; })()`);
  // 删除走 save() 的 500ms 防抖 + 服务端 CAS，慢机/CI 上固定 sleep 可能还没落盘：轮询等 c2 消失
  let deleteSettled = false;
  for (let k = 0; k < 40; k += 1) {
    await sleep(200);
    const cur = await snap();
    if (cur.convs.join(",") === "c1" && cur.input === "") { deleteSettled = true; break; }
  }
  await sleep(150);
  out.deleteSettled = deleteSettled;
  out.afterDeleteOther = await snap();

  // 3) 硬重载（等价于重启）：草稿不能复活
  await cdp.send("Page.reload", {}, sessionId);
  await sleep(900);
  await ready();
  await waitFor(`document.activeElement && document.activeElement.id === "input"`, 20000);
  await sleep(400);
  out.afterReload = await snap();

  // 4) 发送中重新输入下一条：服务端清草稿不能误清新内容；新草稿重启后仍在
  const FIRST = "DRAFT-SECOND-FIRST";
  const NEXT = "NEXT-DRAFT-456";
  await ev(`(() => { window.state.settings.serverAgent = true; window.modelId = window.conv().model || "qwen";
    const i = document.getElementById("input"); i.value = ${JSON.stringify(FIRST)};
    i.dispatchEvent(new Event("input", { bubbles: true })); return true; })()`);
  await sleep(900);
  await ev(`document.getElementById("btnSend").click()`);
  const started2 = await waitFor(`!!(window.activeConvBusy && window.activeConvBusy())`, 8000);
  await ev(`(() => { const i = document.getElementById("input"); i.value = ${JSON.stringify(NEXT)};
    i.dispatchEvent(new Event("input", { bubbles: true })); return true; })()`);
  out.turn2Done = await waitFor(`(() => { const c = window.conv && window.conv(); if (!c) return false;
    const ms = c.messages || [];
    return !(window.activeConvBusy && window.activeConvBusy())
      && ms.some((m) => m.role === "assistant" && String(m.content || "").includes("DRAFT-SECOND-END")); })()`, 30000);
  out.started2 = started2;
  await sleep(800);
  out.afterTypingDuringSend = await snap();

  await cdp.send("Page.reload", {}, sessionId);
  await sleep(900);
  await ready();
  await waitFor(`document.activeElement && document.activeElement.id === "input"`, 20000);
  await sleep(400);
  out.afterReloadWithNewDraft = await snap();
  out.clientErrors = clientErrors.slice(0, 6);
  console.log(JSON.stringify(out));
  return 0;
}
