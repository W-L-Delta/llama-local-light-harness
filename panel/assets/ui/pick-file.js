(function () {
// pick-file.js —— 原生文件选择（聊天页 / 控制台共用）
// 说明：外壳 WebView2 里走 C# 的 OpenFileDialog（postMessage 桥）；纯浏览器或旧外壳
// 走面板的 POST /api/pick-file（Windows PowerShell / Linux zenity·kdialog）。
// pickFile：单文件，返回 {ok, canceled, path, error}；取消不算错误。
// pickFiles：多文件（lora=.gguf / skill=.md），返回 {ok, canceled, paths, path, error}，
// 其中 path 是 paths[0] 的兼容字段；其余 kind 仍按单选规则处理。

  function t(key) {
    try {
      if (window.I18N && typeof window.I18N.t === "function") return window.I18N.t(key);
      if (typeof T === "function") return T(key);
    } catch (e) { /* 没有词表就用原文 */ }
    return key;
  }

  function inShell() {
    return !!(window.chrome && window.chrome.webview
      && typeof window.chrome.webview.postMessage === "function");
  }

  function shellReady() {
    // 新外壳会在文档创建时注入 __tlhPickFileShell；旧外壳没有这个标记，
    // 自动回退到面板 API，不会发一条永远等不到回复的消息。
    return inShell() && window.__tlhPickFileShell === true;
  }

  const shellWaiters = new Map();
  let shellSeq = 0;
  let shellListening = false;

  function installShellListener() {
    if (shellListening || !inShell()
        || typeof window.chrome.webview.addEventListener !== "function") return;
    shellListening = true;
    window.chrome.webview.addEventListener("message", (ev) => {
      let data = ev && ev.data;
      if (typeof data === "string") {
        try { data = JSON.parse(data); } catch (e) { return; }
      }
      if (!data || data.type !== "pick-file-result") return;
      const id = String(data.id || "");
      const waiter = shellWaiters.get(id);
      if (!waiter) return;
      shellWaiters.delete(id);
      waiter(data);
    });
  }

  function validPick(kind, file) {
    if (kind === "server") return true;
    if (kind === "skill") return /\.md$/i.test(file);
    return /\.gguf$/i.test(file);
  }

  function suffixError(kind) {
    return kind === "skill" ? t("只能选择 .md 文件") : t("只能选择 .gguf 文件");
  }

  function normalizeShellResult(data) {
    const canceled = !!data.canceled;
    if (canceled) {
      return { ok: false, canceled: true, path: "", paths: [], error: "" };
    }
    const paths = [];
    if (Array.isArray(data.paths)) {
      for (const item of data.paths) {
        if (typeof item === "string" && item) paths.push(item);
      }
    }
    const single = String(data.path || "");
    if (paths.length === 0 && single) paths.push(single);
    if (!data.ok || paths.length === 0) {
      return { ok: false, canceled: false, path: "", paths: [],
               error: String(data.error || t("文件选择框没有返回路径，请手填路径")) };
    }
    return { ok: true, canceled: false, path: single || paths[0], paths: paths, error: "" };
  }

  function pickViaShell(kind, startDir, title, multi) {
    return new Promise((resolve) => {
      installShellListener();
      const id = "pick-" + (++shellSeq) + "-" + Date.now();
      let done = false;
      const timer = setTimeout(() => {
        finish({ ok: false, canceled: false, path: "", paths: [],
                 error: t("文件选择框响应超时，请手填路径") });
      }, 600000);
      function finish(result) {
        if (done) return;
        done = true;
        clearTimeout(timer);
        shellWaiters.delete(id);
        resolve(result);
      }
      shellWaiters.set(id, (data) => {
        finish(normalizeShellResult(data || {}));
      });
      try {
        const msg = { type: "pick-file", id: id, kind: kind,
                      startDir: startDir || "", title: title || "" };
        if (multi) msg.multi = true;
        window.chrome.webview.postMessage(JSON.stringify(msg));
      } catch (e) {
        finish({ ok: false, canceled: false, path: "", paths: [],
                 error: t("无法调用文件选择框") });
      }
    });
  }

  async function pickFile(kind, startDir, title) {
    const k = String(kind || "").trim().toLowerCase();
    if (shellReady()) {
      const data = await pickViaShell(k, startDir, title, false);
      if (!data.ok) {
        return { ok: false, canceled: !!data.canceled, path: "",
                 error: data.canceled ? "" : String(data.error || "") };
      }
      if (!validPick(k, data.path)) {
        return { ok: false, canceled: false, path: "", error: suffixError(k) };
      }
      return { ok: true, canceled: false, path: data.path, error: "" };
    }
    try {
      const resp = await fetch("/api/pick-file", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind: k, start_dir: String(startDir || ""), title: String(title || ""),
        }),
      });
      let data = null;
      try { data = await resp.json(); } catch (e) { data = null; }
      if (resp.ok && data && data.ok) {
        const path = String(data.path || "");
        if (!validPick(k, path)) {
          return { ok: false, canceled: false, path: "", error: suffixError(k) };
        }
        return { ok: true, canceled: false, path: path, error: "" };
      }
      if (resp.ok && data && data.canceled) {
        return { ok: false, canceled: true, path: "", error: "" };
      }
      return { ok: false, canceled: false, path: "",
               error: String((data && data.error) || ("HTTP " + resp.status)) };
    } catch (e) {
      return { ok: false, canceled: false, path: "",
               error: t("无法连接面板") + "：" + (e && e.message ? e.message : String(e)) };
    }
  }

  async function pickFiles(kind, startDir, title) {
    const k = String(kind || "").trim().toLowerCase();
    let result;
    if (shellReady()) {
      result = await pickViaShell(k, startDir, title, true);
    } else {
      try {
        const resp = await fetch("/api/pick-file", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            kind: k, start_dir: String(startDir || ""), title: String(title || ""),
            multi: true,
          }),
        });
        let data = null;
        try { data = await resp.json(); } catch (e) { data = null; }
        if (resp.ok && data && data.ok) {
          const files = [];
          if (Array.isArray(data.paths)) {
            for (const item of data.paths) {
              if (typeof item === "string" && item) files.push(item);
            }
          }
          if (files.length === 0 && typeof data.path === "string" && data.path) {
            files.push(data.path);
          }
          if (files.length === 0) {
            result = { ok: false, canceled: false, path: "", paths: [],
                       error: String(data.error || t("文件选择框没有返回路径，请手填路径")) };
          } else {
            result = { ok: true, canceled: false, path: files[0], paths: files, error: "" };
          }
        } else if (resp.ok && data && data.canceled) {
          result = { ok: false, canceled: true, path: "", paths: [], error: "" };
        } else {
          result = { ok: false, canceled: false, path: "", paths: [],
                     error: String((data && data.error) || ("HTTP " + resp.status)) };
        }
      } catch (e) {
        result = { ok: false, canceled: false, path: "", paths: [],
                   error: t("无法连接面板") + "：" + (e && e.message ? e.message : String(e)) };
      }
    }
    if (!result.ok) return result;
    for (const file of result.paths) {
      if (!validPick(k, file)) {
        return { ok: false, canceled: false, path: "", paths: [], error: suffixError(k) };
      }
    }
    return { ok: true, canceled: false, path: result.paths[0], paths: result.paths, error: "" };
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.pickFile = pickFile;
  window.pickFiles = pickFiles;
})();
