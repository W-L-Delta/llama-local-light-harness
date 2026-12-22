(function () {
// agent-status.js —— 回答气泡里的等待状态（准备 / Prefill / 工具调用 / 继续生成）
// 首字到达前必须有可见反馈；这里只维护气泡内一个 role=status 节点。

  function turnPendingLabel(kind, name) {
    if (kind === "prepare") return I18N.t("正在准备请求…");
    if (kind === "context") return I18N.t("正在处理上下文（Prefill）…");
    if (kind === "tool") return I18N.t("正在调用工具：{name}…", { name: name || "—" });
    if (kind === "continue") return I18N.t("正在继续生成回答…");
    if (kind === "generating") return I18N.t("正在生成回答…");
    return "";
  }

  function clearTurnPending(bubble) {
    if (!bubble || !bubble.querySelector) return;
    const old = bubble.querySelector(".turn-pending");
    if (old) old.remove();
  }

  function setTurnPending(bubble, kind, name) {
    if (!bubble || !bubble.querySelector) return;
    const label = turnPendingLabel(kind, name);
    if (!label) { clearTurnPending(bubble); return; }
    let el = bubble.querySelector(".turn-pending");
    if (!el) {
      el = document.createElement("div");
      el.className = "turn-pending";
      el.setAttribute("role", "status");
      el.setAttribute("aria-live", "polite");
      const dots = document.createElement("span");
      dots.className = "turn-pending-dots";
      dots.setAttribute("aria-hidden", "true");
      for (let i = 0; i < 3; i += 1) dots.appendChild(document.createElement("i"));
      const text = document.createElement("span");
      text.className = "turn-pending-text";
      el.appendChild(dots);
      el.appendChild(text);
      bubble.appendChild(el);
    }
    el.dataset.kind = kind;
    const text = el.querySelector(".turn-pending-text");
    if (text) text.textContent = label;
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.turnPendingLabel = turnPendingLabel;
  window.setTurnPending = setTurnPending;
  window.clearTurnPending = clearTurnPending;
})();
