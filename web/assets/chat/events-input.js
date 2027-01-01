(function () {
// events-input.js —— 输入框相关：粘贴自动识别、整窗拖放
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的 import 图。

  // ---- 粘贴自动识别（手动代码块按钮已移除；fence 仍用于粘贴的代码围栏） ----
  // 文本附件按扩展名选语言围栏的逻辑在服务端（panel/agent/prompt.py CODE_LANG）；
  // 前端旧 CODE_LANG 表已删除。

  function fence(text, lang) {
    const body = text.replace(/```/g, "ʼʼʼ");
    return "```" + (lang || "") + "\n" + body.replace(/\n$/, "") + "\n```";
  }

  function insertAtCursor(text) {
    const t = $("input");
    t.focus();
    let ok = false;
    try { ok = document.execCommand("insertText", false, text); } catch (e) { ok = false; }
    if (!ok) {
      const s0 = t.selectionStart, s1 = t.selectionEnd;
      t.setRangeText(text, s0, s1, "end");
      t.dispatchEvent(new Event("input", { bubbles: true }));
    }
    autoGrow();
  }

  // ---- 拖入：文字 / 网页图片 / 本地图片与文本文件都接 ----
  // 拖到输入框：在光标处插入；拖到页面其它地方：追加到输入框末尾（已有文字时换行分隔）。
  function insertDroppedText(text, targetEl) {
    const clean = String(text || "").replace(/\r\n?/g, "\n");
    if (!clean.trim()) return false;
    const t = $("input");
    if (!t) return false;
    const onInput = !!(targetEl && (targetEl === t || (t.contains && t.contains(targetEl))));
    t.focus();
    if (onInput) { insertAtCursor(clean); return true; }
    const cur = t.value || "";
    const sep = cur && !/\s$/.test(cur) && !/^\s/.test(clean) ? "\n" : "";
    t.setRangeText(sep + clean, cur.length, cur.length, "end");
    autoGrow();
    t.dispatchEvent(new Event("input", { bubbles: true }));
    return true;
  }

  function droppedImageFromHtml(html) {
    try {
      const doc = new DOMParser().parseFromString(String(html || ""), "text/html");
      const img = doc.querySelector("img");
      if (!img) return null;
      return { src: (img.getAttribute("src") || "").trim(), alt: (img.getAttribute("alt") || "").trim() };
    } catch (e) { return null; }
  }

  function looksLikeImageUrl(url) {
    return /^data:image\//i.test(url) || /\.(png|jpe?g|webp|gif|bmp|avif)(?:[?#].*)?$/i.test(url);
  }

  // 拖来的图片：data URL 直接收；本地路径交面板代读；http(s)/同源地址先 fetch 成 blob 再走 addFiles。
  // 拿不到（跨域、非图片）就返回 false，让调用方回退成把地址当文字插入，绝不静默丢弃。
  async function attachDroppedImage(src, alt) {
    const url = String(src || "").trim();
    if (!url) return false;
    try {
      if (/^data:image\//i.test(url)) {
        const shrunk = await shrinkDataUrl(url);
        pendingAtts.push({ kind: "image", url: shrunk, name: alt || (I18N.t("图片") + ".png") });
        renderAttach();
        return true;
      }
      const local = normalizeLocalImagePath(url);
      if (local) { await attachFromPath(local); return true; }
      if (!/^(https?:)?\/\//i.test(url) && !url.startsWith("/")) return false;
      const resp = await fetch(url, { credentials: "same-origin" });
      if (!resp.ok) return false;
      const blob = await resp.blob();
      if (!(blob.type || "").startsWith("image/")) return false;
      let name = alt || (I18N.t("图片") + ".png");
      try {
        const last = new URL(url, location.href).pathname.split("/").pop();
        if (last) name = decodeURIComponent(last);
      } catch (e) { /* 保留 alt / 默认名 */ }
      await addFiles([new File([blob], name, { type: blob.type })]);
      return true;
    } catch (e) { return false; }
  }

  const PAIRS = { "{": "}", "[": "]", "(": ")" };
  function lineIndent(t) {
    const s0 = t.selectionStart;
    const before = t.value.slice(0, s0);
    const line = before.slice(before.lastIndexOf("\n") + 1);
    const m = line.match(/^[ \t]*/);
    return m ? m[0] : "";
  }

  $("input").addEventListener("keydown", (e) => {
    const t = e.target;
    if (e.isComposing || e.keyCode === 229) return;   // 输入法组合中（回车用于选词）
    // Ctrl/Cmd+Enter 发送
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.shiftKey) {
      e.preventDefault();
      trySend();
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;

    const pos = t.selectionStart, selEnd = t.selectionEnd, val = t.value;

    // Tab 缩进 4 空格
    if (e.key === "Tab") {
      e.preventDefault();
      insertAtCursor("    ");
      return;
    }
    // 空括号对里按退格：一起删掉
    if (e.key === "Backspace" && pos === selEnd && pos > 0) {
      const a = val[pos - 1], b = val[pos];
      if (PAIRS[a] && PAIRS[a] === b) {
        e.preventDefault();
        t.setRangeText("", pos - 1, pos + 1, "end");
        autoGrow();
        return;
      }
    }
    // 输入 { [ ( 自动补全配对
    if (PAIRS[e.key] && pos === selEnd) {
      e.preventDefault();
      insertAtCursor(e.key + PAIRS[e.key]);
      t.selectionStart = t.selectionEnd = pos + 1;
      return;
    }
    // 光标在两括号中间按 Enter → 展开并缩进（VS Code 行为）
    if (e.key === "Enter" && pos === selEnd && pos > 0) {
      const a = val[pos - 1], b = val[pos] || "";
      if (PAIRS[a] && PAIRS[a] === b) {
        e.preventDefault();
        const base = lineIndent(t);
        const inner = base + "    ";
        insertAtCursor("\n" + inner + "\n" + base);
        t.selectionStart = t.selectionEnd = pos + inner.length + 1;
        autoGrow();
        return;
      }
    }
  });

  $("input").addEventListener("paste", async (e) => {
    const cd = e.clipboardData || {};
    try {
      // 调试埋点只记类型/数量：剪贴板正文和 file:// 路径可能含隐私，
      // 以前把前 120 字 POST 到 panel/data/ui-debug.log，浏览器里谁都可能看到。
      const types = cd.types ? Array.from(cd.types) : [];
      uiLog("paste types=" + JSON.stringify(types) +
            " files=" + (cd.files ? cd.files.length : 0));
    } catch (err) {}
    let files = Array.from(cd.items || [])
      .filter((i) => i.kind === "file" && (i.type || "").startsWith("image/"))
      .map((i) => i.getAsFile())
      .filter(Boolean);
    // GTK/WebKit 里粘贴图片时 items 可能为空，改从 files 取
    if (!files.length && cd.files && cd.files.length) {
      files = Array.from(cd.files).filter((f) => (f.type || "").startsWith("image/"));
    }
    // 有些平台只给 file:// 路径（在文件管理器里复制文件就属于这种）；
    // Windows 资源管理器给的是 C:\... 或 file:///C:/...，同样交给面板代读
    if (!files.length) {
      const raw = (cd.getData && (cd.getData("text/uri-list") || cd.getData("text/plain"))) || "";
      const path = localImagePath(raw);
      if (path) {
        e.preventDefault();
        await attachFromPath(path);
        return;
      }
      // 粘贴的是一整段话里夹着图片路径（很常见：先写问题，再粘路径）
      const hit = findImagePathInText(raw);
      if (hit) {
        e.preventDefault();
        const rest = raw.replace(hit.rawText, "").trim();
        if (rest) insertAtCursor(rest);
        await attachFromPath(hit.path);
        return;
      }
    }
    if (files.length) { e.preventDefault(); await addFiles(files); return; }
    const text = (e.clipboardData && e.clipboardData.getData) ? e.clipboardData.getData("text") : "";
    if (text && looksLikeCode(text)) {
      e.preventDefault();
      insertAtCursor(fence(text));
    }
  });
  // 拖放：整个窗口都接受，避免 WebKit 把图片当成链接直接打开
  // 只要拖动里带了东西就阻止默认行为，否则 WebKit 会直接把窗口导航到 file:// 图片
  ["dragenter", "dragover"].forEach((ev) => {
    document.addEventListener(ev, (e) => {
      if (e.dataTransfer) {
        e.preventDefault();
        try { e.dataTransfer.dropEffect = "copy"; } catch (err) {}
      }
    }, true);
  });
  document.addEventListener("drop", async (e) => {
    // 侧栏会话/工作区排序拖拽：目标行自己有 drop 处理，不能被下面的文件/文本
    // 拖入逻辑在捕获阶段拦掉；落在侧栏排序行之外时仍由这里阻止默认导航。
    if (typeof window.sidebarDragActive === "function" && window.sidebarDragActive()) {
      const target = e.target;
      if (target && target.closest && target.closest(".drag-sortable")) return;
      e.preventDefault();
      e.stopPropagation();
      return;
    }
    const dt = e.dataTransfer;
    if (!dt) return;
    try {
      // 同上：拖放埋点也只记类型/数量，不把文件名之外的正文/URI 写进日志
      const types = dt.types ? Array.from(dt.types) : [];
      uiLog("drop types=" + JSON.stringify(types) +
            " files=" + (dt.files ? dt.files.length : 0));
    } catch (err) {}
    // 任何分支都先阻止默认：拖普通文本/链接/图片会把整个 SPA 导航走或打开文件
    // （Windows 外壳没有后退按钮，草稿直接丢）。
    e.preventDefault();
    e.stopPropagation();
    const targetEl = e.target;
    // 1) 本地文件（图片/文本文件）——资源管理器/桌面拖入
    if (dt.files && dt.files.length) { await addFiles(dt.files); return; }
    let html = "", plain = "", uri = "";
    try { html = dt.getData("text/html") || ""; } catch (err) {}
    try { plain = dt.getData("text/plain") || ""; } catch (err) {}
    try { uri = dt.getData("text/uri-list") || ""; } catch (err) {}
    // 2) 网页里拖来的图片：<img src>（data URL / 本地路径 / 可抓取的 http(s)）
    const img = droppedImageFromHtml(html);
    if (img && await attachDroppedImage(img.src, img.alt)) return;
    // 3) 图片地址本身被拖进来：先尝试抓成附件；抓不到再把地址当文字插入
    const rawUrl = (plain || uri).trim();
    if (/^https?:\/\//i.test(rawUrl) && looksLikeImageUrl(rawUrl)
        && await attachDroppedImage(rawUrl, "")) return;
    // 4) 本地图片路径（file:// 或 Windows 路径）；整段里夹着路径也认（先插其余文字再附图）
    const path = localImagePath(uri || plain);
    if (path) { await attachFromPath(path); return; }
    if (!/^https?:\/\//i.test(rawUrl)) {
      const hit = findImagePathInText(rawUrl);
      if (hit) {
        const rest = rawUrl.replace(hit.rawText, "").trim();
        if (rest) insertDroppedText(rest, targetEl);
        await attachFromPath(hit.path);
        return;
      }
    }
    // 5) 普通文字：text/plain 优先；富文本拖拽没给纯文本时从 HTML 取文字
    let text = plain || uri;
    if (!text && html) {
      try { text = new DOMParser().parseFromString(html, "text/html").body.textContent || ""; } catch (err) {}
    }
    if (text) insertDroppedText(text, targetEl);
  }, true);
  $("model").addEventListener("change", async (e) => {
    if (typeof window.activeConvBusy === "function" && window.activeConvBusy()) {
      e.target.value = conv().model || modelId;
      return;
    }
    const next = e.target.value;
    const prev = conv().model || modelId;
    const ok = await handleModelChange(next);
    if (!ok) e.target.value = prev;      // 取消/未载入 → 下拉回退
  });

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  // 注意：window.fence 是浏览器 Fenced Frames 的只读属性；本函数只在本模块内使用，不导出。
  window.insertAtCursor = insertAtCursor;
  window.lineIndent = lineIndent;
  window.PAIRS = PAIRS;
})();
