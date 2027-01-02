(function () {
// agent-status.js —— 回答气泡里的等待状态（准备 / Prefill / 工具调用 / 继续生成）
// 首字到达前必须有可见反馈；这里只维护气泡内一个 role=status 节点。

  function turnPendingLabel(kind, name) {
    if (kind === "prepare") return I18N.t("正在准备请求…");
    if (kind === "context") return I18N.t("正在处理上下文（Prefill）…");
    if (kind === "tool") return I18N.t("正在调用工具：{name}…", { name: name || "—" });
    if (kind === "toolQueued") return I18N.t("排队") + " · " + (name || "—");
    if (kind === "toolWaitingResource") return I18N.t("等待资源：{name}…", { name: name || "—" });
    if (kind === "toolWaitingApproval") return I18N.t("等待审批：{name}…", { name: name || "—" });
    if (kind === "toolWaitingUser") return I18N.t("等待操作者回复：{name}…", { name: name || "—" });
    if (kind === "toolCancelled") return I18N.t("已取消") + " · " + (name || "—");
    if (kind === "continue") return I18N.t("正在继续生成回答…");
    if (kind === "generating") return I18N.t("正在生成回答…");
    return "";
  }

  function selectionOn(el) {
    return typeof window.selectionTouches === "function" && window.selectionTouches(el);
  }

  // 把「等待状态」的标签/百分比/阶段统一切换为最新值（不改节点本身，文本节点会被替换）。
  function applyTurnPending(el, kind, name, progress) {
    const label = turnPendingLabel(kind, name);
    const wasContext = el.dataset.kind === "context";
    el.dataset.kind = kind;
    const text = el.querySelector(".turn-pending-text");
    if (text) text.textContent = label;
    const wrap = el.querySelector(".turn-pending-progress");
    if (!wrap) return;
    const isContext = kind === "context";
    wrap.hidden = !isContext;
    if (!isContext) return;
    // 只有真正收到上游 prompt_progress 才显示百分比；进入 prefill 但上游还没报时从 0% 起，
    // 之后每次进度事件更新同一节点的宽度与数字（不重建气泡、不抢焦点）。
    let value = wasContext ? Number(el.dataset.progress) || 0 : 0;
    if (progress && Number(progress.total) > 0) {
      value = (Number(progress.processed) || 0) / Number(progress.total) * 100;
    }
    value = Math.max(0, Math.min(100, value));
    const rounded = Math.round(value);
    el.dataset.progress = String(value);
    const fill = el.querySelector(".turn-pending-bar > i");
    if (fill) fill.style.width = value.toFixed(1) + "%";
    const pct = el.querySelector(".turn-pending-pct");
    if (pct) pct.textContent = rounded + "%";
    const bar = el.querySelector(".turn-pending-bar");
    if (bar) {
      bar.setAttribute("aria-valuenow", String(rounded));
      bar.setAttribute("aria-valuetext", rounded + "%");
    }
  }

  // 选区还压在等待状态上（标签 / 百分比 / 整段）时，任何 dataset / 文本 / 宽度的修改都会
  // 换掉选中的文本节点或让选区失效：先记下最新状态，等选区收起后一次性补到最新值。
  function schedulePendingReconcile(el) {
    if (el.__tlhQueued) return;
    el.__tlhQueued = true;
    window.deferSelectionAction(el, () => {
      el.__tlhQueued = false;
      if (!el.isConnected) return;
      if (el.__tlhRemove) { el.remove(); return; }
      const a = el.__tlhPendingArgs;
      el.__tlhPendingArgs = null;
      if (a) applyTurnPending(el, a.kind, a.name, a.progress);
    });
  }

  function clearTurnPending(bubble) {
    if (!bubble || !bubble.querySelector) return;
    const old = bubble.querySelector(".turn-pending");
    if (!old) return;
    if (selectionOn(old) && typeof window.deferSelectionAction === "function") {
      old.__tlhRemove = true;
      old.__tlhPendingArgs = null;
      schedulePendingReconcile(old);
      return;
    }
    old.remove();
  }

  function setTurnPending(bubble, kind, name, progress) {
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
      const wrap = document.createElement("span");
      wrap.className = "turn-pending-progress";
      wrap.hidden = true;
      const bar = document.createElement("span");
      bar.className = "turn-pending-bar";
      bar.setAttribute("role", "progressbar");
      bar.setAttribute("aria-valuemin", "0");
      bar.setAttribute("aria-valuemax", "100");
      bar.setAttribute("aria-label", I18N.t("Prefill 进度"));
      const fill = document.createElement("i");
      fill.setAttribute("aria-hidden", "true");
      const pct = document.createElement("span");
      pct.className = "turn-pending-pct";
      pct.textContent = "0%";
      bar.appendChild(fill);
      wrap.appendChild(bar);
      wrap.appendChild(pct);
      el.appendChild(dots);
      el.appendChild(text);
      el.appendChild(wrap);
      bubble.appendChild(el);
    }
    if (selectionOn(el) && typeof window.deferSelectionAction === "function") {
      el.__tlhRemove = false;
      el.__tlhPendingArgs = { kind: kind, name: name || "", progress: progress || null };
      schedulePendingReconcile(el);
      return;
    }
    el.__tlhRemove = false;
    el.__tlhPendingArgs = null;
    applyTurnPending(el, kind, name, progress);
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.turnPendingLabel = turnPendingLabel;
  window.setTurnPending = setTurnPending;
  window.clearTurnPending = clearTurnPending;
})();
