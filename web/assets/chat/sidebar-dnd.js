(function () {
// sidebar-dnd.js —— 工作区 / 会话侧栏的拖拽排序。
// 说明：render-sidebar.js 每渲染一行调用 window.sidebarBindDrag(el, kind, id)；
// 这里只负责拖拽事件、落点线指示与数组重排，顺序通过现有的 save() 持久化。

  let sidebarDragState = null;   // { kind: "ws" | "conv", id, el }
  let suppressUntil = 0;    // 拖拽结束后短暂忽略随之而来的 click，不误切会话

  function markJustDragged() { suppressUntil = Date.now() + 300; }
  function sidebarJustDragged() { return Date.now() < suppressUntil; }

  // 把 dragId 移到 targetId 的前/后；列表元素必须带 .id。返回是否真的改变了顺序。
  function sidebarReorder(list, dragId, targetId, after) {
    if (!Array.isArray(list) || dragId === targetId) return false;
    const from = list.findIndex((x) => x && x.id === dragId);
    if (from < 0) return false;
    if (!list.some((x) => x && x.id === targetId)) return false;
    const moved = list.splice(from, 1)[0];
    let at = list.findIndex((x) => x && x.id === targetId);
    if (at < 0) at = list.length;
    if (after) at += 1;
    list.splice(at, 0, moved);
    return true;
  }

  function clearMarks(root) {
    const scope = root || (typeof document !== "undefined" ? document : null);
    if (!scope || !scope.querySelectorAll) return;
    scope.querySelectorAll(".drop-before,.drop-after").forEach((n) => {
      n.classList.remove("drop-before", "drop-after");
    });
  }

  function droppedAfter(ev, el) {
    const r = el.getBoundingClientRect();
    return ev.clientY > r.top + r.height / 2;
  }

  function arrayOf(kind) {
    if (kind === "conv") {
      const w = (typeof window.ws === "function") ? window.ws() : null;
      return (w && Array.isArray(w.convs)) ? w.convs : null;
    }
    const st = window.state || null;
    return (st && Array.isArray(st.workspaces)) ? st.workspaces : null;
  }

  function sidebarMoveItem(kind, dragId, targetId, after) {
    if (!sidebarReorder(arrayOf(kind), dragId, targetId, after)) return false;
    if (typeof window.save === "function") window.save();
    if (kind === "conv") {
      if (typeof window.renderConvs === "function") window.renderConvs();
    } else if (typeof window.renderWs === "function") {
      window.renderWs();
    }
    return true;
  }

  function sidebarBindDrag(el, kind, id) {
    if (!el || !id || (kind !== "conv" && kind !== "ws")) return;
    el.draggable = true;
    el.classList.add("drag-sortable");
    let blocked = false;
    // 拖拽从重命名/删除按钮上按下时不要开始排序；另在 dragstart 前用 mousedown
    // 记录真实指针起点（dragstart 的 event.target 是 draggable 元素本身）。
    el.addEventListener("mousedown", (ev) => {
      blocked = !!(ev.target && ev.target.closest && ev.target.closest(".ren,.del"));
    });
    el.addEventListener("dragstart", (ev) => {
      if (blocked) { blocked = false; ev.preventDefault(); return; }
      sidebarDragState = { kind, id, el };
      markJustDragged();
      try {
        if (ev.dataTransfer) {
          ev.dataTransfer.effectAllowed = "move";
          ev.dataTransfer.setData("text/plain", kind + ":" + id);
        }
      } catch (e) { /* 老浏览器不允许 setData 时仍可拖 */ }
      el.classList.add("dragging");
    });
    el.addEventListener("dragend", () => {
      el.classList.remove("dragging");
      if (sidebarDragState && sidebarDragState.kind === kind && sidebarDragState.id === id) sidebarDragState = null;
      markJustDragged();
      clearMarks();
    });
    el.addEventListener("dragover", (ev) => {
      if (!sidebarDragState || sidebarDragState.kind !== kind || sidebarDragState.id === id) return;
      ev.preventDefault();
      try { if (ev.dataTransfer) ev.dataTransfer.dropEffect = "move"; } catch (e) {}
      const after = droppedAfter(ev, el);
      const parent = el.parentElement;
      if (parent) clearMarks(parent);
      el.classList.add(after ? "drop-after" : "drop-before");
    });
    el.addEventListener("dragleave", (ev) => {
      if (ev.relatedTarget && el.contains(ev.relatedTarget)) return;
      el.classList.remove("drop-before", "drop-after");
    });
    el.addEventListener("drop", (ev) => {
      if (!sidebarDragState) return;
      ev.preventDefault();
      ev.stopPropagation();
      // 落在自己或另一类列表（会话 ↔ 工作区）上：不排序，但要吞掉 drop，
      // 避免冒到全局拖放逻辑后被当成文件/文本拖入。
      if (sidebarDragState.kind !== kind || sidebarDragState.id === id) return;
      const after = droppedAfter(ev, el);
      const fromId = sidebarDragState.id;
      sidebarDragState = null;
      el.classList.remove("dragging");
      markJustDragged();
      if (el.parentElement) clearMarks(el.parentElement);
      sidebarMoveItem(kind, fromId, id, after);
    });
  }

  // ---- 显式导出：其余模块和 Node 单测只依赖这几个入口 ----
  window.sidebarReorder = sidebarReorder;
  window.sidebarMoveItem = sidebarMoveItem;
  window.sidebarBindDrag = sidebarBindDrag;
  window.sidebarJustDragged = sidebarJustDragged;
  window.sidebarDragActive = () => !!sidebarDragState;
})();
