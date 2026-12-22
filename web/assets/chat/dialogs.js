(function () {
// dialogs.js —— 对话页弹窗、文件夹选择与图片压缩（从 core.js 拆出）
// 运行时依赖 core.js 导出的 esc / apiGet 与全局 I18N。

  // 最上层弹窗：叠层时只有它该处理 Esc（每个 dialog 各挂 keydown，以前不判最上层，
  // 设置弹窗里再开确认框按一次 Esc 会两层一起消失，审计 P1-6）。
  function topDialogMask() {
    const masks = Array.from(document.querySelectorAll(".dlg-mask"));
    for (let i = masks.length - 1; i >= 0; i--) {
      if (masks[i].style.display !== "none") return masks[i];
    }
    return null;
  }

  // ---- 弹窗焦点：可聚焦项 / Tab 首尾循环 / 打开入内 / 关闭还原（dialog 与设置弹窗共用）----
  function dialogFocusables(mask) {
    if (!mask || !mask.querySelectorAll) return [];
    return Array.from(mask.querySelectorAll(
      "button, input, textarea, select, a[href], [tabindex]:not([tabindex='-1'])"
    )).filter((el) => !el.disabled && !el.hidden);
  }
  function trapDialogTab(mask, e) {
    if (!mask || !e || e.key !== "Tab") return false;
    const items = dialogFocusables(mask);
    if (!items.length) return false;
    const first = items[0], last = items[items.length - 1];
    const active = document.activeElement;
    const inside = !!(active && mask.contains && mask.contains(active));
    if (e.shiftKey && (active === first || !inside)) { e.preventDefault(); last.focus(); return true; }
    if (!e.shiftKey && (active === last || !inside)) { e.preventDefault(); first.focus(); return true; }
    return false;
  }
  function focusDialog(mask, prefer) {
    if (!mask || !mask.querySelector) return null;
    const target = (prefer && mask.querySelector(prefer))
      || mask.querySelector("input,textarea")
      || mask.querySelector("[data-no]")
      || dialogFocusables(mask)[0]
      || mask.querySelector(".dlg");
    if (target && typeof target.focus === "function") {
      try { target.focus(); } catch (e) { /* 不可聚焦就保持现状 */ }
    }
    return target || null;
  }
  function restoreDialogFocus(el) {
    if (!el || typeof el.focus !== "function") return;
    if (document.contains && !document.contains(el)) return;
    try { el.focus(); } catch (e) { /* 触发元素已移除 */ }
  }

  // ---------------- 弹窗 ----------------
  function dialog({ title, body, ok = I18N.t("确定"), cancel = I18N.t("取消"), danger = false, onOpen, className = "" }) {
    return new Promise((resolve) => {
      const prevFocus = document.activeElement;
      const mask = document.createElement("div");
      mask.className = "dlg-mask";
      const titleId = "dlg-h-" + Math.random().toString(36).slice(2, 8);
      // 无障碍（审计 P3-18）：role/aria-modal/aria-labelledby + tabindex + Tab 焦点陷阱
      mask.innerHTML = `<div class="dlg${className ? " " + className : ""}" role="dialog" aria-modal="true" aria-labelledby="${titleId}" tabindex="-1">
        <div class="dlg-h" id="${titleId}">${esc(title)}</div>
        <div class="dlg-b">${body}</div>
        <div class="dlg-f">
          <button class="ghost" data-no="1">${esc(cancel)}</button>
          <button class="${danger ? "danger" : "primary"}" data-yes="1">${esc(ok)}</button>
        </div></div>`;
      document.body.appendChild(mask);
      const box = mask.querySelector(".dlg");
      let done = false;
      const close = (v) => {
        if (done) return;
        done = true;
        mask.remove();
        document.removeEventListener("keydown", onKey);
        restoreDialogFocus(prevFocus);
        resolve(v);
      };
      const onKey = (e) => {
        if (e.key === "Tab") {
          // 焦点在弹窗内循环，不要 Tab 到背后的页面（审计 P3-18）
          trapDialogTab(mask, e);
          return;
        }
        if (e.key !== "Escape" || e.isComposing || e.keyCode === 229) return;
        if (topDialogMask() !== mask) return;   // 只关最上面那层
        close(null);
      };
      document.addEventListener("keydown", onKey);
      mask.addEventListener("mousedown", (e) => { if (e.target === mask) close(null); });
      box.querySelector("[data-no]").onclick = () => close(null);
      const yes = box.querySelector("[data-yes]");
      yes.onclick = () => close(box);
      if (onOpen) onOpen(box, close);
      const first = box.querySelector("input,textarea");
      if (first) setTimeout(() => { first.focus(); first.select && first.select(); }, 30);
      else focusDialog(mask);   // 无输入框的确认框：焦点进弹窗（取消按钮/容器），不能留在背景
    });
  }
  function fieldHTML(f) {
    return `<div class="fld"><label>${esc(f.label)}</label>
      <div class="rowline"><input id="${f.id}" value="${esc(f.value || "")}" placeholder="${esc(f.placeholder || "")}">
      ${f.button ? `<button data-act="${f.button.act}">${esc(f.button.text)}</button>` : ""}</div>
      ${f.hint ? `<div class="hintx">${esc(f.hint)}</div>` : ""}</div>`;
  }
  async function confirmDlg(title, text, danger = true) {
    const box = await dialog({ title, body: `<div class="dlg-tip">${esc(text)}</div>`,
                               ok: danger ? I18N.t("删除") : I18N.t("确定"), danger });
    return !!box;
  }

  // ---------------- 文件夹选择 ----------------
  async function pickFolder(start) {
    let cur = start || "";
    let chosen = null;
    const box = await dialog({
      title: I18N.t("选择工作区文件夹"),
      body: `<div class="pick-path"><input id="pkPath" value="${esc(start || "")}" placeholder="${esc(I18N.t("留空可浏览磁盘"))}">
               <button id="pkGo">${esc(I18N.t("转到"))}</button></div>
             <div class="pick-list" id="pkList"><div class="pick-empty">${esc(I18N.t("正在读取…"))}</div></div>
             <div class="hintx">${esc(I18N.t("只读浏览，不会修改目录内容。双击进入子目录。"))}</div>`,
      ok: I18N.t("选择此文件夹"),
      className: "picker-dlg",
      onOpen(b, close) {
        const list = b.querySelector("#pkList");
        const input = b.querySelector("#pkPath");
        const bind = (el, fn) => { el.onclick = fn; el.ondblclick = fn; };

        async function show(p) {
          list.innerHTML = '<div class="pick-empty">' + esc(I18N.t("读取中…")) + '</div>';
          try {
            const j = await apiGet("/api/fs?path=" + encodeURIComponent(p || ""));
            cur = j.path || "";
            chosen = cur;
            input.value = cur;
            const rows = [];
            if (!p) {
              (j.roots || []).forEach((r) => rows.push({ label: r, go: r }));
            } else {
              if (j.parent) rows.push({ label: "..", go: j.parent });
              // 分隔符跟随当前路径：POSIX 用 /，Windows 用 \
              const sep = cur.startsWith("/") ? "/" : "\\";
              (j.entries || []).filter((e) => e.dir).forEach((e) => {
                const base = cur.replace(/[\\/]+$/, "");
                rows.push({ label: e.name + sep, go: base + sep + e.name });
              });
            }
            if (!rows.length) { list.innerHTML = '<div class="pick-empty">' + esc(I18N.t("（没有子文件夹）")) + '</div>'; return; }
            list.innerHTML = "";
            rows.forEach((r) => {
              const it = document.createElement("div");
              it.className = "pick-item";
              it.innerHTML = '<span class="ico" aria-hidden="true"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4l1.8 2.2h7.2A1.5 1.5 0 0 1 19 9.7v7.8A1.5 1.5 0 0 1 17.5 19h-13A1.5 1.5 0 0 1 3 17.5z"/></svg></span><span></span>';
              it.querySelector("span:last-child").textContent = r.label;
              bind(it, () => show(r.go));
              list.appendChild(it);
            });
          } catch (e) {
            list.innerHTML = `<div class="pick-err">${esc(e.message)}</div>`;
          }
        }
        b.querySelector("#pkGo").onclick = () => show(input.value.trim());
        input.addEventListener("keydown", (e) => {
          if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
          e.preventDefault();
          show(input.value.trim());
        });
        b.querySelector("[data-yes]").onclick = () => close(chosen ? { path: chosen } : null);
        show(start || "");
      },
    });
    return box && box.path ? box.path : null;
  }

// 把选的图片压成 128×128 JPEG data URL（头像用）
function resizeImageToDataUrl(file, size) {
  size = size || 128;
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => {
      const img = new Image();
      img.onload = () => {
        const s = Math.min(img.width, img.height);
        const c = document.createElement("canvas");
        c.width = c.height = size;
        c.getContext("2d").drawImage(img, (img.width - s) / 2, (img.height - s) / 2, s, s, 0, 0, size, size);
        resolve(c.toDataURL("image/jpeg", 0.85));
      };
      img.onerror = reject;
      img.src = fr.result;
    };
    fr.onerror = reject;
    fr.readAsDataURL(file);
  });
}

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.dialog = dialog;
  window.topDialogMask = topDialogMask;
  window.dialogFocusables = dialogFocusables;
  window.trapDialogTab = trapDialogTab;
  window.focusDialog = focusDialog;
  window.restoreDialogFocus = restoreDialogFocus;
  window.fieldHTML = fieldHTML;
  window.confirmDlg = confirmDlg;
  window.pickFolder = pickFolder;
  window.resizeImageToDataUrl = resizeImageToDataUrl;
})();
