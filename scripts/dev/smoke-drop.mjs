// 拖放回归（真浏览器）：文字、文本文件、图片文件、网页图片(data URL/HTML) 拖进聊天页都应被接收。
// - 拖到线程/页面空白：文字追加到输入框末尾；拖到输入框：插入光标处；
// - 拖入本地文件：图片进 pendingAtts(kind=image)，文本文件进 pendingAtts(kind=text)；
// - 拖入网页图片：<img src="data:..."> 或 text/html 图片 → 直接成为图片附件（不导航）。
import { sleep } from "./smoke-lib.mjs";

const PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";

export async function runDropMode(session, args) {
  const { evaluate: ev, waitFor, clientErrors } = session;
  const js = async (expr) => JSON.parse(await ev("(async()=>JSON.stringify(await (" + expr + ")))()"));
  const out = { ok: true, mode: "drop" };
  await waitFor("!!(window.state && window.conv && window.conv() && document.getElementById('input') && document.getElementById('thread'))", 30000);
  await sleep(1200);
  await ev(`(() => { window.state.settings.serverAgent = true; if (window.pendingAtts) window.pendingAtts = []; const i = document.getElementById("input"); i.value = ""; i.dispatchEvent(new Event("input", { bubbles: true })); return true; })()`);

  const drop = async (buildExpr, targetExpr) => js(`(async () => {
    const dt = new DataTransfer();
    ${buildExpr}
    const target = ${targetExpr};
    const evt = new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt });
    const notCancelled = target.dispatchEvent(evt);
    await new Promise((r) => setTimeout(r, 900));
    return { prevented: !notCancelled, path: location.pathname,
      input: document.getElementById("input").value,
      draft: window.conv() ? window.conv().draft : null,
      atts: (window.pendingAtts || []).map((a) => ({ kind: a.kind, name: a.name || "", text: a.text || "", url: a.url ? a.url.slice(0, 40) : "", len: (a.url || a.text || "").length })),
      attachChips: document.querySelectorAll(".att, .att-item, [data-att]").length };
  })()`);
  const clear = async () => { await ev(`(() => { if (window.pendingAtts) window.pendingAtts = []; if (window.renderAttach) window.renderAttach(); const i = document.getElementById("input"); i.value = ""; i.dispatchEvent(new Event("input", { bubbles: true })); return true; })()`); await sleep(200); };

  // 1) 拖到线程：纯文本追加到已有草稿后（换行分隔）
  await ev(`(() => { const i = document.getElementById("input"); i.value = "已有的草稿"; i.dispatchEvent(new Event("input", { bubbles: true })); return true; })()`);
  out.textToThread = await drop(`dt.setData("text/plain", "拖入的文字");`, `document.getElementById("thread")`);

  // 2) 拖到输入框本身：在光标处插入（空输入 → 内容为拖入文字）
  await clear();
  out.textToInput = await drop(`dt.setData("text/plain", "光标处文字");`, `document.getElementById("input")`);

  // 3) 文本文件（.txt）→ pendingAtts kind=text
  await clear();
  out.textFile = await drop(`dt.items.add(new File(["第一行\\n第二行\\n"], "笔记.txt", { type: "text/plain" }));`, `document.getElementById("thread")`);

  // 4) 图片文件（PNG）→ downscale → pendingAtts kind=image
  await clear();
  out.imageFile = await drop(`dt.items.add(new File([Uint8Array.from(atob("${PNG}"), (c) => c.charCodeAt(0))], "dot.png", { type: "image/png" }));`, `document.getElementById("thread")`);

  // 5) 网页里拖来的图片：text/html 的 <img src="data:image/png;base64,...">
  await clear();
  out.htmlImage = await drop(`dt.setData("text/html", '<img src="data:image/png;base64,${PNG}" alt="小图">');`, `document.getElementById("thread")`);

  // 6) 富文本拖拽没有 text/plain 时，从 HTML 里取文字插入
  await clear();
  out.htmlText = await drop(`dt.setData("text/html", '<p>富文本<b>文字</b></p>');`, `document.getElementById("thread")`);

  out.clientErrors = clientErrors.slice(0, 8);
  console.log(JSON.stringify(out));
  return 0;
}
