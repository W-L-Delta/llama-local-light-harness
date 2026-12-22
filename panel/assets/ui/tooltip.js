(function () {
// tooltip.js —— 控制台页的主题化提示（和聊天页同一套逻辑，样式走 ui.css 的变量）
// hover 时把 title 摘下来放进 data-tip，原生黑框就不会再弹；移开再还原。
// 另外「问号圈」.help-dot 支持点击/Enter/Space 固定展开，再点、点外面或 Esc 收起。
// 这对控制台密集的注释很有用：说明内容按需浮出，默认只保留一个小圆圈。

  let box = null;
  let timer = 0;
  let target = null;   // hover 的当前目标
  let pinned = null;   // 点击固定的问号圈

  function ensure() {
    if (box && box.isConnected) return box;
    box = document.createElement("div");
    box.className = "tip";
    box.hidden = true;
    document.body.appendChild(box);
    return box;
  }

  function textOf(el) {
    const title = el.getAttribute("title");
    if (title && title.trim()) {
      el.setAttribute("data-tip", title);
      el.removeAttribute("title");
      return title.trim();
    }
    const saved = el.getAttribute("data-tip");
    return saved && saved.trim() ? saved.trim() : "";
  }

  function restore(el) {
    if (!el || !el.getAttribute) return;
    const saved = el.getAttribute("data-tip");
    if (saved != null && !el.getAttribute("title")) el.setAttribute("title", saved);
  }

  function place(el, text) {
    const tip = ensure();
    tip.textContent = text;
    tip.hidden = false;
    const r = el.getBoundingClientRect();
    const w = tip.offsetWidth;
    const h = tip.offsetHeight;
    let left = r.left + r.width / 2 - w / 2;
    left = Math.max(6, Math.min(left, window.innerWidth - w - 6));
    let top = r.top - h - 8;
    if (top < 6) top = r.bottom + 8;
    tip.style.left = Math.round(left) + "px";
    tip.style.top = Math.round(top) + "px";
  }

  function hide() {
    clearTimeout(timer);
    if (target) restore(target);
    target = null;
    if (pinned) {
      // hover 离开不能把点击固定的说明一起关掉。
      const saved = pinned.getAttribute("data-tip") || pinned.getAttribute("title") || "";
      if (saved) place(pinned, saved.trim());
      return;
    }
    if (box) box.hidden = true;
  }

  function clearPinned() {
    if (!pinned) return;
    restore(pinned);
    pinned.setAttribute("aria-expanded", "false");
    pinned = null;
    if (box) box.hidden = true;
  }

  function togglePinned(el) {
    const text = textOf(el);
    if (pinned === el) { clearPinned(); return; }
    if (pinned) {
      restore(pinned);
      pinned.setAttribute("aria-expanded", "false");
      pinned = null;
    }
    if (!text) return;
    // 鼠标正好悬停着也没关系：固定后 hide() 会保留这个 tip。
    if (target && target !== el) hide();
    pinned = el;
    el.setAttribute("aria-expanded", "true");
    place(el, text);
  }

  function over(e) {
    if (pinned) return;
    const el = e.target && e.target.closest ? e.target.closest("[title],[data-tip]") : null;
    if (!el) { hide(); return; }
    if (el === target) return;
    hide();
    if (e.relatedTarget && el.contains(e.relatedTarget)) return;
    const text = textOf(el);
    if (!text) return;
    target = el;
    timer = setTimeout(() => {
      if (!pinned && target === el && el.isConnected) place(el, text);
    }, 220);
  }

  document.addEventListener("mouseover", over, true);
  document.addEventListener("mouseout", (e) => {
    if (pinned) return;
    if (!target) return;
    if (e.relatedTarget && target.contains(e.relatedTarget)) return;
    hide();
  }, true);
  window.addEventListener("scroll", hide, true);
  window.addEventListener("blur", hide);
  document.addEventListener("mousedown", hide, true);
  document.addEventListener("click", (e) => {
    const help = e.target && e.target.closest ? e.target.closest(".help-dot") : null;
    if (help) {
      // capture 阶段：问号圈在 <summary>/<label> 里时不能顺带展开折叠区或切换输入。
      e.preventDefault();
      e.stopPropagation();
      togglePinned(help);
      return;
    }
    if (pinned) {
      if (target) hide();
      clearPinned();
    }
  }, true);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (target) hide();
      clearPinned();
      return;
    }
    if (e.key !== "Enter" && e.key !== " ") return;
    const el = e.target && e.target.closest ? e.target.closest(".help-dot") : null;
    if (!el) return;
    e.preventDefault();
    e.stopPropagation();
    togglePinned(el);
  }, true);
})();
