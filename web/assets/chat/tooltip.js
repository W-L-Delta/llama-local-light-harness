(function () {
// tooltip.js —— title 主题化提示；.help-dot 点击/键盘固定，再点/点外/Esc 收起。
  let box = null, timer = 0, target = null, pin = null;
  const dotOf = (e) => e.target && e.target.closest ? e.target.closest(".help-dot") : null;
  function ensure() {
    if (box && box.isConnected) return box;
    box = document.createElement("div");
    box.className = "tip"; box.hidden = true;
    document.body.appendChild(box);
    return box;
  }
  function textOf(el) {
    const title = el.getAttribute("title");
    if (title && title.trim()) { el.setAttribute("data-tip", title); el.removeAttribute("title"); return title.trim(); }
    const s = el.getAttribute("data-tip");
    return s && s.trim() ? s.trim() : "";
  }
  function restore(el) {
    const s = el && el.getAttribute && el.getAttribute("data-tip");
    if (s && !el.getAttribute("title")) el.setAttribute("title", s);
  }
  function place(el, text) {
    const tip = ensure();
    tip.textContent = text; tip.hidden = false;
    const r = el.getBoundingClientRect(), w = tip.offsetWidth, h = tip.offsetHeight;
    const left = Math.max(6, Math.min(r.left + r.width / 2 - w / 2, window.innerWidth - w - 6));
    let top = r.top - h - 8;
    if (top < 6) top = r.bottom + 8;
    tip.style.left = Math.round(left) + "px"; tip.style.top = Math.round(top) + "px";
  }
  function hideTooltip(all) {
    clearTimeout(timer);
    if (target) restore(target);
    target = null;
    if (pin) {
      if (all !== true) return;
      restore(pin); pin.setAttribute("aria-expanded", "false"); pin = null;
    }
    if (box) box.hidden = true;
  }
  function togglePinned(el) {
    const same = pin === el;
    hideTooltip(true);
    if (same) return;
    pin = el; el.setAttribute("aria-expanded", "true"); place(el, textOf(el));
  }
  function over(e) {
    if (pin) return;
    const el = e.target && e.target.closest ? e.target.closest("[title],[data-tip]") : null;
    if (!el) { hideTooltip(); return; }
    if (el === target) return;
    hideTooltip();
    if (e.relatedTarget && el.contains(e.relatedTarget)) return;
    const text = textOf(el);
    if (!text) return;
    target = el;
    timer = setTimeout(() => { if (!pin && target === el && el.isConnected) place(el, text); }, 220);
  }
  document.addEventListener("mouseover", over, true);
  document.addEventListener("mouseout", (e) => {
    if (pin) return;
    if (!target) return;
    if (e.relatedTarget && target.contains(e.relatedTarget)) return;
    hideTooltip();
  }, true);
  window.addEventListener("scroll", hideTooltip, true);
  window.addEventListener("blur", hideTooltip);
  document.addEventListener("mousedown", hideTooltip, true);
  document.addEventListener("click", (e) => {
    const help = dotOf(e);
    if (!help) { if (pin) hideTooltip(true); return; }
    e.preventDefault(); e.stopPropagation(); togglePinned(help);
  }, true);
  document.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape") {
      if (pin) { e.preventDefault(); e.stopPropagation(); hideTooltip(true); return; }
      hideTooltip(); return;
    }
    if (e.key !== "Enter" && e.key !== " ") return;
    const help = dotOf(e);
    if (!help) return;
    e.preventDefault(); e.stopPropagation(); togglePinned(help);
  }, true);

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.hideTooltip = hideTooltip;
})();
