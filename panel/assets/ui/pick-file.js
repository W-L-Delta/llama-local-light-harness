(function () {
// pick-file.js —— W9：原生文件选择（聊天页 / 控制台共用）
// 说明：外壳 WebView2 里走 C# 的 OpenFileDialog（postMessage 桥）；纯浏览器或旧外壳
// 走面板的 POST /api/pick-file（Windows PowerShell / Linux zenity·kdialog）。
// 返回 {ok, canceled, path, error}；取消不算错误。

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

  function pickViaShell(kind, startDir, title) {
    return new Promise((resolve) => {
      installShellListener();
      const id = "pick-" + (++shellSeq) + "-" + Date.now();
      const timer = setTimeout(() => {
        shellWaiters.delete(id);
        resolve({ ok: false, canceled: false, path: "",
                  error: t("文件选择框响应超时，请手填路径") });
      }, 600000);
      shellWaiters.set(id, (data) => {
        clearTimeout(timer);
        const path = String(data.path || "");
        const canceled = !!data.canceled;
        const ok = !!data.ok && !canceled && !!path;
        resolve({
          ok: ok,
          canceled: canceled,
          path: ok ? path : "",
          error: ok ? "" : String(data.error
            || (canceled ? "" : t("文件选择框没有返回路径，请手填路径"))),
        });
      });
      try {
        window.chrome.webview.postMessage(JSON.stringify({
          type: "pick-file", id: id, kind: kind,
          startDir: startDir || "", title: title || "",
        }));
      } catch (e) {
        clearTimeout(timer);
        shellWaiters.delete(id);
        resolve({ ok: false, canceled: false, path: "", error: t("无法调用文件选择框") });
      }
    });
  }

  async function pickFile(kind, startDir, title) {
    const k = String(kind || "").trim().toLowerCase();
    if (shellReady()) {
      const res = await pickViaShell(k, startDir, title);
      if (res.ok && k !== "server" && !/\.gguf$/i.test(res.path)) {
        return { ok: false, canceled: false, path: "", error: t("只能选择 .gguf 文件") };
      }
      return res;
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
        if (k !== "server" && !/\.gguf$/i.test(path)) {
          return { ok: false, canceled: false, path: "",
                   error: t("只能选择 .gguf 文件") };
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

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.pickFile = pickFile;
})();
