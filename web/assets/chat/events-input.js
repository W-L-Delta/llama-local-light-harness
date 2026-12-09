(function () {
// events-input.js —— 输入框相关：代码块包裹、粘贴自动识别、整窗拖放
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---- 代码块：手动包裹 + 粘贴自动识别 ----
    const CODE_LANG = { py: "python", js: "js", ts: "ts", json: "json", c: "c", h: "c",
    cpp: "cpp", hpp: "cpp", cs: "csharp", java: "java", go: "go", rs: "rust",
    sql: "sql", html: "html", css: "css", ps1: "powershell", sh: "bash", bat: "bat",
    yml: "yaml", yaml: "yaml", ini: "ini", toml: "toml", md: "markdown" };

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
    }
    autoGrow();
  }

  function wrapAsCode() {
    const t = $("input");
    const s0 = t.selectionStart, s1 = t.selectionEnd;
    const sel = t.value.slice(s0, s1);
    if (sel.trim()) {
      t.setRangeText(fence(sel), s0, s1, "end");
      autoGrow();
    } else {
      insertAtCursor("```\n\n```");
      const pos = t.value.lastIndexOf("```");
      t.selectionStart = t.selectionEnd = Math.max(0, pos);
    }
    t.focus();
  }

  $("btnCode").addEventListener("click", wrapAsCode);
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
      // 调试埋点只记类型/数量：剪贴板正文和 file:// 路径可能含隐私（P2-11），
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
      if (e.dataTransfer) e.preventDefault();
    }, true);
  });
  document.addEventListener("drop", async (e) => {
    const dt = e.dataTransfer;
    if (!dt) return;
    try {
      // 同上：拖放埋点也只记类型/数量，不把文件名之外的正文/URI 写进日志（P2-11）
      const types = dt.types ? Array.from(dt.types) : [];
      uiLog("drop types=" + JSON.stringify(types) +
            " files=" + (dt.files ? dt.files.length : 0));
    } catch (err) {}
    if (dt.files && dt.files.length) {
      e.preventDefault();
      e.stopPropagation();
      await addFiles(dt.files);
      return;
    }
    const uri = (dt.getData && (dt.getData("text/uri-list") || dt.getData("text/plain"))) || "";
    const path = localImagePath(uri);
    if (path) {
      e.preventDefault();
      e.stopPropagation();
      await attachFromPath(path);
      return;
    }
    // 没命中附件分支也必须阻止默认：拖一段普通文本/链接会把整个 SPA 导航走
    // （Windows 外壳没有后退按钮，草稿直接丢 —— 审计 P1-4）。
    e.preventDefault();
    e.stopPropagation();
  }, true);
  $("model").addEventListener("change", async (e) => {
    if (busy) {                             // 流式输出期间不允许切模型（下拉框同时也被禁用）
      e.target.value = conv().model || modelId;
      return;
    }
    const next = e.target.value;
    const prev = conv().model || modelId;
    const ok = await handleModelChange(next);
    if (!ok) e.target.value = prev;      // 取消/未载入 → 下拉回退
  });

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.fence = fence;
  window.insertAtCursor = insertAtCursor;
  window.wrapAsCode = wrapAsCode;
  window.lineIndent = lineIndent;
  window.CODE_LANG = CODE_LANG;
  window.PAIRS = PAIRS;
})();
