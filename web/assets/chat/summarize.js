(function () {
// summarize.js —— 手动“摘要”按钮的浏览器侧接线。
//
// 压缩与落库都在服务端（`/api/agent/summarize`）：浏览器只发 conv，然后 loadState
// 重画。这里**不再**直连推理服务，也**不再**整包 save() 会话——
// 那两件事都已经归服务端控制面所有。

  async function summarizeNow() {
    const convRef = typeof conv === "function" ? conv() : null;
    if (!convRef) return;
    if (typeof window.activeConvBusy === "function" ? window.activeConvBusy() : window.busy) {
      window.toast(I18N.t("等这轮回答结束再摘要")); return;
    }
    const btn = document.getElementById("btnSum");
    if (btn) {
      btn.classList.add("busy");
      btn.textContent = I18N.t("摘要中…");
    }
    try {
      const r = await window.apiPost("/api/agent/summarize", { conv: convRef.id });
      if (!r || !r.ok) throw new Error((r && r.error) || I18N.t("摘要失败"));
      if (typeof window.loadState === "function") await window.loadState();
      if (typeof window.renderChat === "function") window.renderChat();
      if (typeof window.renderConvs === "function") window.renderConvs();
      if (typeof window.refreshCtx === "function") window.refreshCtx();
      window.toast(I18N.t("已压缩前 {n} 条消息（{chars} 字）", {
        n: Number(r.summary_up_to || 0), chars: Number(r.chars || 0),
      }));
    } catch (e) {
      window.toast(I18N.t("摘要失败：{msg}", { msg: e && e.message ? e.message : e }));
    } finally {
      if (btn) {
        btn.classList.remove("busy");
        btn.textContent = I18N.t("摘要");
      }
    }
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.summarizeNow = summarizeNow;
})();
