(function () {
// soft-refresh.js —— 原生壳「刷新」的服务内刷新：只重取模型/工具/外观/后台回合，
// 不重建文档，不关闭弹窗、不丢未保存表单、不切断进行中的 SSE 订阅。

  let softRefreshing = false;

  async function tlhSoftRefresh() {
    if (softRefreshing) return true;
    softRefreshing = true;
    try {
      const jobs = [];
      if (typeof window.loadPanelDefaults === "function") jobs.push(window.loadPanelDefaults());
      if (typeof window.loadTools === "function") jobs.push(window.loadTools());
      if (typeof window.refreshModelCards === "function") jobs.push(window.refreshModelCards());
      if (typeof window.loadModelLook === "function") jobs.push(window.loadModelLook());
      await Promise.all(jobs.map((p) => Promise.resolve(p).catch(() => {})));
      if (typeof window.syncAgentRuns === "function") await window.syncAgentRuns({ force: true });
      if (typeof window.toast === "function") window.toast(I18N.t("界面数据已刷新"));
      return true;
    } catch (e) {
      if (typeof window.toast === "function") window.toast(I18N.t("刷新失败：{msg}", { msg: (e && e.message) || String(e) }));
      return false;
    } finally {
      softRefreshing = false;
    }
  }

  function onShellMessage(ev) {
    let msg = ev && ev.data;
    if (typeof msg === "string") {
      try { msg = JSON.parse(msg); } catch (e) { msg = null; }
    }
    if (msg && msg.type === "soft-refresh") void tlhSoftRefresh();
  }

  try {
    const wv = window.chrome && window.chrome.webview;
    if (wv && typeof wv.addEventListener === "function") wv.addEventListener("message", onShellMessage);
  } catch (e) { /* 纯浏览器没有原生消息桥 */ }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.tlhSoftRefresh = tlhSoftRefresh;
})();
