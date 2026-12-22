(function () {
// tools.js —— 浏览器侧只剩"入口"（控制面已迁到服务端）
//
// 旧控制面（直连推理服务、解析上游 SSE、多轮工具循环、客户端 prompt 组装、
// 权限签名提醒）已经整体搬到面板：见 panel/agent/ 的 events / prompt / transport / executor / loop。
// 这里只留三件小事：发请求、把一轮交给 agentSend、输入框自适应高度。
//
// **不要在这里复活旧循环。** 新行为写到 panel/agent/*（服务端）或 agent-render.js（渲染）。

  async function apiPost(url, body, signal) {
    const r = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body), signal,
    });
    let j = null;
    try { j = await r.json(); } catch (e) {}
    if (!r.ok) throw new Error((j && j.error) || ("HTTP " + r.status));
    return j;
  }

  // 一轮对话的唯一入口。真正的控制面在服务端，浏览器只渲染事件。
  async function send(opts) {
    if (typeof window.agentSend !== "function") {
      // agent-render.js 与本文件同页加载；缺失说明页面装配坏了，显式报错好过静默无响应
      throw new Error(I18N.t("控制面未加载：agent-render.js 缺失"));
    }
    return window.agentSend(opts);
  }

  function autoGrow() {
    const t = $("input");
    t.style.height = "auto";
    t.style.height = Math.min(180, t.scrollHeight) + "px";
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.apiPost = apiPost;
  window.send = send;
  window.autoGrow = autoGrow;
})();
