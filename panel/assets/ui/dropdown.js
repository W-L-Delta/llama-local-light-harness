// dropdown.js —— 共享下拉模块（控制台 + 对话页）
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
// 对话页也从 /ui-assets/ui/dropdown.js 加载（web/chat.html）；.tlsel* 样式在控制台
// panel/assets/ui.css 与对话页 web/assets/chat.css 各有一份（都走主题变量）。
//
// 原生 <select> 的弹出层由浏览器/GTK 绘制，Linux 深色系统主题下会出现
// 「浅色页面 + 纯黑下拉框」的割裂（用户反馈；控制台与对话页都有）。这里把所有
// select 包一层自绘菜单，颜色全部走主题变量；原生 select 仍保留（值/change 都照旧）。
// 动态插入的弹窗（一键推荐、新建模型卡、设置、移动会话）由 MutationObserver 自动接管。
//
// 键盘（审计 2026-12-06 控制台 P2-1）：
//   Enter / Space / ArrowDown 打开（ArrowUp 从末项打开）；
//   ArrowUp / ArrowDown / Home / End 移动高亮（跳过 disabled）；
//   Enter 选择、Esc 关闭并把焦点还给按钮、Tab 关闭后继续正常切焦点；
//   按钮 aria-haspopup / aria-expanded / aria-controls，菜单 role=listbox，
//   选项 role=option + roving tabindex，激活项写在 aria-activedescendant 上。
//   Esc 在**捕获阶段**处理并阻止继续传播：下拉打开时只关下拉，不连带关掉下层对话框。
//
// 语言切换：共享 i18n 改完 <option> 文案后派发 llama-langchange；本模块自己刷新
//   按钮文案（控制台 i18n.js 也会调 refreshAll，重复一次无副作用）。
//
// 泄漏（P2-2）：document 级 click / keydown / scroll / resize 监听只注册一份，
//   不再每个 select 挂两个 document 监听；容器被 innerHTML 换掉或弹窗 remove()
//   时，从 MutationObserver 的 removedNodes 里 teardown：删掉挂 body 的菜单、
//   disconnect 选项观察器、撤销 value 拦截。反复扫描/开关弹窗不再累积 DOM/监听。
//
// 滚动（P2-3）：菜单打开时记下按钮的视口矩形，只在按钮真实位置变了才重定位；
//   #logPre / #jobLog 自己的 scrollTop 变化不改变按钮位置，不会再关掉菜单。
(function () {
  const enhanced = new Set();   // 已接管的自绘 select（teardown / 语言切换重建用）
  let docObserver = null;
  let started = false;
  let openSel = null;           // 同一时刻最多开一个菜单
  let seq = 0;

  function isEl(n) {
    return !!(n && n.nodeType === 1);
  }

  // isConnected 在很老的 WebKit 上没有；退化成 documentElement.contains()
  function connected(n) {
    if (!n) return false;
    if (typeof n.isConnected === "boolean") return n.isConnected;
    const doc = n.ownerDocument;
    return !!(doc && doc.documentElement && doc.documentElement.contains(n));
  }

  function firstEnabled(sel) {
    const opts = Array.from(sel.options || []);
    for (let i = 0; i < opts.length; i++) if (!opts[i].disabled) return i;
    return -1;
  }

  function lastEnabled(sel) {
    const opts = Array.from(sel.options || []);
    for (let i = opts.length - 1; i >= 0; i--) if (!opts[i].disabled) return i;
    return -1;
  }

  function sync(sel) {
    if (!sel || !sel._tlsel) return;
    const st = sel._tlsel;
    const opt = sel.options[sel.selectedIndex];
    const label = st.btn.querySelector(".tlsel-label");
    if (label) label.textContent = opt ? opt.textContent : "";
    st.btn.disabled = !!sel.disabled;
    const title = sel.getAttribute("title") || "";
    if (title) st.btn.setAttribute("title", title);
    else st.btn.removeAttribute("title");
    Array.from(st.menu.children).forEach((it, i) => {
      const on = i === sel.selectedIndex;
      it.classList.toggle("sel", on);
      it.setAttribute("aria-selected", on ? "true" : "false");
    });
  }

  // 高亮某一项：roving tabindex（只有激活项可 Tab 聚焦）+ aria-activedescendant。
  // opts.focus = false 时只移动高亮，不动焦点（例如鼠标点击后同步高亮）。
  function setActive(sel, index, opts) {
    const st = sel && sel._tlsel;
    if (!st) return;
    const items = Array.from(st.menu.children);
    if (!items.length) return;
    let i = Number(index);
    if (!(i >= 0)) i = 0;
    if (i > items.length - 1) i = items.length - 1;
    st.activeIndex = i;
    items.forEach((it, k) => {
      const on = k === i;
      it.classList.toggle("active", on);
      it.tabIndex = on ? 0 : -1;
    });
    const item = items[i];
    st.menu.setAttribute("aria-activedescendant", item.id || "");
    if (!opts || opts.focus !== false) {
      try {
        if (typeof item.focus === "function") item.focus({ preventScroll: true });
      } catch (e) {
        try { item.focus(); } catch (e2) { /* 元素已不在文档里 */ }
      }
      try {
        if (typeof item.scrollIntoView === "function") item.scrollIntoView({ block: "nearest" });
      } catch (e) { /* 老 WebKit 不支持参数对象 */ }
    }
  }

  // 从当前高亮项往 dir 方向找下一个可选项（跳过 disabled，到边界回绕一次）
  function stepActive(sel, dir) {
    const st = sel && sel._tlsel;
    if (!st) return;
    const items = Array.from(st.menu.children);
    if (!items.length) return;
    let i = st.activeIndex;
    if (!(i >= 0)) i = sel.selectedIndex >= 0 ? sel.selectedIndex : 0;
    for (let n = 0; n < items.length - 1; n++) {
      i = (i + dir + items.length) % items.length;
      if (!items[i].classList.contains("disabled")) { setActive(sel, i); return; }
    }
    setActive(sel, i);
  }

  function edgeActive(sel, toEnd) {
    const st = sel && sel._tlsel;
    if (!st) return;
    const items = Array.from(st.menu.children);
    if (!items.length) return;
    let i = toEnd ? items.length - 1 : 0;
    while (items[i] && items[i].classList.contains("disabled")) {
      i += toEnd ? -1 : 1;
      if (i < 0 || i > items.length - 1) break;
    }
    if (items[i]) setActive(sel, i);
  }

  function buildMenu(sel) {
    const st = sel && sel._tlsel;
    if (!st) return;
    const menu = st.menu;
    menu.innerHTML = "";
    Array.from(sel.options).forEach((opt, i) => {
      const it = document.createElement("div");
      it.className = "tlsel-item" + (opt.disabled ? " disabled" : "");
      it.id = st.menuId + "-opt-" + i;
      it.setAttribute("role", "option");
      it.setAttribute("aria-selected", i === sel.selectedIndex ? "true" : "false");
      if (opt.disabled) it.setAttribute("aria-disabled", "true");
      it.textContent = opt.textContent;
      it.dataset.index = String(i);
      it.tabIndex = -1;     // roving tabindex：打开后由 setActive 给激活项 0
      it.addEventListener("click", (ev) => {
        ev.stopPropagation();
        if (sel.disabled || opt.disabled) return;
        if (sel.selectedIndex !== i) {
          sel.selectedIndex = i;
          // 模拟原生 <select> 的用户选择：先 input 后 change，两个都冒泡。
          // 以前只派发 change，监听 input 的模块收不到更新——「自定义」信任里选完
          // 「只问高危」后 trustDraft 不更新，2.5s 轮询又用服务端旧值把下拉弹回去。
          sel.dispatchEvent(new Event("input", { bubbles: true }));
          sel.dispatchEvent(new Event("change", { bubbles: true }));
        }
        close(sel, true);        // 鼠标点完把焦点还给按钮，避免焦点停在隐藏项上
        sync(sel);
      });
      menu.appendChild(it);
    });
    st.activeIndex = -1;
  }

  function refresh(sel) {
    if (!sel || !sel._tlsel) return;
    const st = sel._tlsel;
    buildMenu(sel);
    sync(sel);
    if (st.menu.classList.contains("show")) {
      const from = (sel.selectedIndex >= 0 && !sel.options[sel.selectedIndex].disabled)
        ? sel.selectedIndex : firstEnabled(sel);
      setActive(sel, from >= 0 ? from : 0);
      placeMenu(sel);
    }
  }

  // ---- 打开 / 关闭 ----

  function placeMenu(sel) {
    const st = sel && sel._tlsel;
    if (!st) return;
    const btn = st.btn;
    const menu = st.menu;
    const r = btn.getBoundingClientRect();
    // 记下按钮当前在视口里的位置：滚动处理时只比较这个矩形，
    // 内部容器（#logPre / #jobLog）自己滚动时按钮没动，就不会误关菜单。
    st.anchor = { left: r.left, top: r.top, width: r.width, height: r.height };
    menu.style.minWidth = Math.max(80, r.width) + "px";
    menu.style.left = "0px";
    menu.style.top = "0px";
    // 先显示再量高度，避免弹层被对话框的 overflow:auto 裁掉
    menu.classList.add("show");
    const w = menu.offsetWidth;
    const h = menu.offsetHeight;
    let left = r.left;
    let top = r.bottom + 4;
    if (top + h > window.innerHeight - 8) top = r.top - h - 4;
    if (left + w > window.innerWidth - 8) left = Math.max(8, window.innerWidth - w - 8);
    menu.style.left = Math.max(8, left) + "px";
    menu.style.top = Math.max(8, top) + "px";
  }

  function openMenu(sel, opts) {
    if (!sel || !sel._tlsel || sel.disabled) return;
    if (openSel && openSel !== sel) close(openSel, false);
    const st = sel._tlsel;
    buildMenu(sel);
    sync(sel);
    placeMenu(sel);
    st.wrap.classList.add("open");
    st.btn.setAttribute("aria-expanded", "true");
    openSel = sel;
    let start = -1;
    if (opts && opts.toEnd) start = lastEnabled(sel);
    if (start < 0) {
      start = (sel.selectedIndex >= 0 && !sel.options[sel.selectedIndex].disabled)
        ? sel.selectedIndex : firstEnabled(sel);
    }
    setActive(sel, start >= 0 ? start : 0);
  }

  // restoreFocus=true 时把焦点还给按钮（Esc / Tab / 选中之后）；鼠标点外面时不动焦点
  function close(sel, restoreFocus) {
    const st = sel && sel._tlsel;
    if (!st) return;
    const hadFocus = !!(document.activeElement && st.menu.contains && st.menu.contains(document.activeElement));
    st.menu.classList.remove("show");
    st.wrap.classList.remove("open");
    st.menu.removeAttribute("aria-activedescendant");
    st.btn.setAttribute("aria-expanded", "false");
    st.activeIndex = -1;
    if (openSel === sel) openSel = null;
    if (restoreFocus && hadFocus) {
      try { st.btn.focus({ preventScroll: true }); } catch (e) { try { st.btn.focus(); } catch (e2) {} }
    }
  }

  function closeAll() {
    const sel = openSel;
    if (sel) close(sel, false);
    // 兜底：理论上 openSel 唯一，但重绘/弹窗被外部清掉时可能留下 show 类
    document.querySelectorAll(".tlsel-menu.show").forEach((m) => m.classList.remove("show"));
    document.querySelectorAll(".tlsel.open").forEach((w) => w.classList.remove("open"));
    document.querySelectorAll('.tlsel-btn[aria-expanded="true"]').forEach((b) => {
      b.setAttribute("aria-expanded", "false");
    });
    sweepDetached();
  }

  // ---- 键盘 / 鼠标：document 级监听只注册一份 ----

  function onDocClick(ev) {
    const t = ev.target;
    if (t && t.closest && (t.closest(".tlsel") || t.closest(".tlsel-menu"))) return;
    if (openSel) close(openSel, false);
    sweepDetached();
  }

  function onDocKeydown(ev) {
    if (!openSel) return;
    const key = ev.key;
    if (key === "Escape" || key === "Esc") {
      ev.preventDefault();
      ev.stopPropagation();
      close(openSel, true);
      return;
    }
    if (key === "Tab") {
      // 关闭菜单、焦点先回到按钮，再让浏览器按默认行为从按钮往后 Tab。
      // 不 preventDefault：否则 Tab 会被吞掉，用户得按两次。
      close(openSel, true);
    }
  }

  // ---- 滚动 / 缩放：按钮真的动了才重定位 ----

  function onScroll() {
    if (!openSel) return;
    const st = openSel._tlsel;
    if (!st) { openSel = null; return; }
    if (!connected(st.btn)) { close(openSel, false); return; }
    const r = st.btn.getBoundingClientRect();
    const a = st.anchor;
    if (a && Math.abs(r.left - a.left) < 0.5 && Math.abs(r.top - a.top) < 0.5
      && Math.abs(r.width - a.width) < 0.5 && Math.abs(r.height - a.height) < 0.5) {
      return;   // 按钮没动：只是 #logPre / #jobLog 之类的内部容器在滚，菜单保持打开
    }
    if ((!r.width && !r.height) || r.bottom < 0 || r.top > window.innerHeight
      || r.right < 0 || r.left > window.innerWidth) {
      close(openSel, false);   // 按钮滚出视口/被隐藏，菜单不能悬空
      return;
    }
    placeMenu(openSel);
  }

  function onResize() {
    if (!openSel) return;
    const st = openSel._tlsel;
    if (!st || !connected(st.btn)) { close(openSel, false); return; }
    placeMenu(openSel);
  }

  // ---- 泄漏清理 ----

  function teardown(sel) {
    if (!sel || !sel._tlsel) return;
    const st = sel._tlsel;
    if (st.mo) {
      try { st.mo.disconnect(); } catch (e) { /* 已断开 */ }
    }
    if (st.menu && st.menu.parentNode) st.menu.parentNode.removeChild(st.menu);
    if (openSel === sel) openSel = null;
    // 撤销 value 拦截：delete 后回落到 HTMLSelectElement.prototype 的原生实现
    try { delete sel.value; } catch (e) { /* ignore */ }
    try { delete sel._tlsel; } catch (e) { sel._tlsel = null; }
    enhanced.delete(sel);
    return sel;
  }

  function teardownAll() {
    Array.from(enhanced).forEach(teardown);
  }

  // select 或包装 span 已经被移出文档（innerHTML 重建 / 弹窗 remove()）就清理
  function sweepDetached() {
    Array.from(enhanced).forEach((sel) => {
      const st = sel._tlsel;
      if (!st || !connected(sel) || (st.wrap && !connected(st.wrap))) teardown(sel);
    });
  }

  function teardownRemoved(node) {
    if (!isEl(node)) return;
    const wraps = [];
    if (node.classList && node.classList.contains("tlsel")) wraps.push(node);
    if (node.querySelectorAll) {
      Array.from(node.querySelectorAll(".tlsel")).forEach((w) => {
        if (wraps.indexOf(w) < 0) wraps.push(w);
      });
    }
    wraps.forEach((wrap) => {
      const sel = wrap.querySelector ? wrap.querySelector("select") : null;
      if (sel && sel._tlsel) teardown(sel);
    });
  }

  // ---- 接管 ----

  function enhance(sel) {
    if (!isEl(sel) || sel.tagName !== "SELECT" || sel._tlsel) return sel;
    if (sel.multiple || Number(sel.size) > 1) return sel;
    const wrap = document.createElement("span");
    wrap.className = "tlsel";
    // 保留原来的布局意图（有的 select 在 flex 行里靠 flex:1 / width 撑开）
    if (sel.style) {
      if (sel.style.width) wrap.style.width = sel.style.width;
      if (sel.style.flex) wrap.style.flex = sel.style.flex;
    }
    sel.parentNode.insertBefore(wrap, sel);
    wrap.appendChild(sel);

    seq += 1;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "tlsel-btn";
    btn.setAttribute("aria-haspopup", "listbox");
    btn.setAttribute("aria-expanded", "false");
    if (sel.getAttribute("aria-label")) btn.setAttribute("aria-label", sel.getAttribute("aria-label"));
    if (sel.getAttribute("title")) btn.setAttribute("title", sel.getAttribute("title"));
    btn.innerHTML = '<span class="tlsel-label"></span><span class="tlsel-caret">▾</span>';

    const menu = document.createElement("div");
    const menuId = "tlsel-menu-" + seq;
    menu.className = "tlsel-menu";
    menu.id = menuId;
    menu.setAttribute("role", "listbox");
    btn.setAttribute("aria-controls", menuId);

    wrap.appendChild(btn);
    document.body.appendChild(menu);   // 挂 body：不被对话框/卡片的 overflow 裁掉
    sel._tlsel = { wrap: wrap, btn: btn, menu: menu, menuId: menuId, mo: null, anchor: null, activeIndex: -1 };
    sel.tabIndex = -1;   // 原生 select 被藏起来了，Tab 只停在按钮上

    // 代码里直接 `sel.value = x` 时也刷新按钮文案
    const SelectProto = (typeof HTMLSelectElement !== "undefined") ? HTMLSelectElement.prototype : null;
    const proto = SelectProto ? Object.getOwnPropertyDescriptor(SelectProto, "value") : null;
    if (proto && proto.get && proto.set) {
      Object.defineProperty(sel, "value", {
        configurable: true,
        get() { return proto.get.call(sel); },
        set(v) { proto.set.call(sel, v); if (sel._tlsel) sync(sel); },
      });
    }

    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (sel.disabled) return;
      if (menu.classList.contains("show")) close(sel, true);
      else openMenu(sel);
    });
    btn.addEventListener("keydown", (ev) => {
      const key = ev.key;
      const isOpen = menu.classList.contains("show");
      if (key === "Enter" || key === " " || key === "Spacebar") {
        ev.preventDefault();
        if (isOpen) chooseActive(sel);
        else openMenu(sel);
        return;
      }
      if (key === "ArrowDown" || key === "Down") {
        ev.preventDefault();
        if (isOpen) stepActive(sel, 1);
        else openMenu(sel);
        return;
      }
      if (key === "ArrowUp" || key === "Up") {
        ev.preventDefault();
        if (isOpen) stepActive(sel, -1);
        else openMenu(sel, { toEnd: true });
        return;
      }
      if (isOpen && key === "Home") { ev.preventDefault(); edgeActive(sel, false); }
      else if (isOpen && key === "End") { ev.preventDefault(); edgeActive(sel, true); }
    });
    menu.addEventListener("keydown", (ev) => {
      const key = ev.key;
      if (key === "ArrowDown" || key === "Down") { ev.preventDefault(); stepActive(sel, 1); }
      else if (key === "ArrowUp" || key === "Up") { ev.preventDefault(); stepActive(sel, -1); }
      else if (key === "Home") { ev.preventDefault(); edgeActive(sel, false); }
      else if (key === "End") { ev.preventDefault(); edgeActive(sel, true); }
      else if (key === "Enter" || key === " " || key === "Spacebar") {
        ev.preventDefault();
        ev.stopPropagation();   // 别让对话框的「回车=提交」再吃一次
        chooseActive(sel);
      }
      // Esc / Tab 交给 document 级的共享监听，只注册一份
    });
    sel.addEventListener("change", () => sync(sel));
    // 选项是后来填进去的（模型卡、推荐弹窗）：选项一变就重建菜单
    if (typeof MutationObserver !== "undefined") {
      const mo = new MutationObserver(() => { if (sel._tlsel) refresh(sel); });
      mo.observe(sel, { childList: true, subtree: true, attributes: true,
                        attributeFilter: ["disabled", "title", "aria-label"] });
      sel._tlsel.mo = mo;
    }

    enhanced.add(sel);
    buildMenu(sel);
    sync(sel);
    return sel;
  }

  // 键盘选中：和鼠标点击走同一套事件语义（先 input 后 change）。
  function chooseActive(sel) {
    const st = sel && sel._tlsel;
    if (!st) return;
    const items = Array.from(st.menu.children);
    const it = items[st.activeIndex];
    if (!it) { close(sel, true); return; }
    const i = Number(it.dataset.index);
    if (it.classList.contains("disabled")) return;
    if (sel.selectedIndex !== i) {
      sel.selectedIndex = i;
      sel.dispatchEvent(new Event("input", { bubbles: true }));
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    }
    close(sel, true);
    sync(sel);
  }

  function enhanceAll(root) {
    if (!isEl(root)) return;
    if (root.tagName === "SELECT") enhance(root);
    if (!root.querySelectorAll) return;
    root.querySelectorAll("select").forEach(enhance);
  }

  // 语言切换后：按钮文案和已打开的菜单都要按新语言重建（选项 textContent 变了）
  function refreshAll() {
    sweepDetached();
    Array.from(enhanced).forEach((sel) => { if (sel._tlsel) refresh(sel); });
  }

  function start() {
    if (started) return;
    started = true;
    enhanceAll(document.body || document.documentElement);
    // capture：别的元素的 click 处理器 stopPropagation 也挡不住「点外面关菜单」
    document.addEventListener("click", onDocClick, true);
    // capture：Esc 只关下拉，不再冒泡去关下层对话框（对话页的设置/移动会话弹窗都监听 Esc）
    document.addEventListener("keydown", onDocKeydown, true);
    // 语言切换后刷新按钮文案 / 已打开的菜单（共享 i18n 先 apply 再派发事件）
    document.addEventListener("llama-langchange", refreshAll);
    document.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", onResize);
    if (typeof MutationObserver !== "undefined" && !docObserver) {
      docObserver = new MutationObserver((muts) => {
        muts.forEach((m) => {
          (m.removedNodes || []).forEach((n) => { if (isEl(n)) teardownRemoved(n); });
          (m.addedNodes || []).forEach((n) => { if (isEl(n)) enhanceAll(n); });
        });
        sweepDetached();
      });
      docObserver.observe(document.body || document.documentElement, { childList: true, subtree: true });
    }
  }

  window.TLSelect = {
    enhance: enhance,
    refresh: refresh,
    refreshAll: refreshAll,
    sync: sync,
    enhanceAll: enhanceAll,
    start: start,
    teardown: teardown,
    teardownAll: teardownAll,
    sweepDetached: sweepDetached,
    closeAll: closeAll,
    isOpen: function () { return !!openSel; },
    count: function () { return enhanced.size; },
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
