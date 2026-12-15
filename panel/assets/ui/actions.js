// actions.js —— 控制台模块（表单 / Engram / 切页 / 关闭面板等零散绑定）
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 绑定 ----------------
  $("#nglRange").addEventListener("input", () => {
    $("#ngl").value = $("#nglRange").value;
    paintRange();
  });
  $("#ngl").addEventListener("input", () => {
    $("#nglRange").value = Math.min(128, Number($("#ngl").value) || 0);
    paintRange();
  });
  document.querySelectorAll("[data-ngl]").forEach((b) => b.addEventListener("click", () => {
    $("#ngl").value = b.dataset.ngl;
    $("#nglRange").value = Math.min(128, Number(b.dataset.ngl));
    paintRange();
  }));
  document.querySelectorAll("[data-ctx]").forEach((b) => b.addEventListener("click", () => {
    $("#ctx").value = b.dataset.ctx;
  }));
  $("#fa").addEventListener("change", () => { $("#faLbl").textContent = $("#fa").checked ? T("开启") : T("关闭"); });
  // 视觉投影自动配对：模型卡可能是手填绝对路径建的，扫描页当时没扫到同目录的 mmproj。
  // 交给后端按「同名优先、唯一通用投影次之」选一个并写进卡里。
  const autoMmBtn = $("#btnAutoMmproj");
  if (autoMmBtn) {
    autoMmBtn.addEventListener("click", async () => {
      if (!promptModel) return;
      autoMmBtn.disabled = true;
      try {
        const r = await fetch("/api/model-auto-mmproj", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ role: promptModel.role }),
        });
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        toast(T("已配对视觉投影：{file}", { file: j.mmproj }));
        if (typeof refresh === "function") await refresh();
      } catch (e) {
        toast(e.message, true);
      } finally {
        autoMmBtn.disabled = false;
      }
    });
  }

  $("#vision").addEventListener("change", () => { $("#visionLbl").textContent = $("#vision").checked ? T("开启") : T("关闭"); });

  // ---- W9：原生文件选择（只回填输入框；保存/生效仍走各自原有路径） ----
  function pickPathDir(p) {
    const s = String(p || "").trim().replace(/^["']|["']$/g, "");
    const i = Math.max(s.lastIndexOf("\\"), s.lastIndexOf("/"));
    return i >= 0 ? s.slice(0, i) : "";
  }
  function currentCardDir() {
    return pickPathDir((promptModel && (promptModel.path || promptModel.file)) || "");
  }
  async function pickIntoInput(kind, title, inputEl, fallbackDir) {
    if (!inputEl || typeof window.pickFile !== "function") return false;
    const start = pickPathDir(inputEl.value) || fallbackDir || "";
    const res = await window.pickFile(kind, start, title);
    if (!res.ok) { if (res.error) toast(res.error, true); return false; }
    inputEl.value = res.path;
    return true;
  }
  const btnPickModelFile = $("#btnPickModelFile");
  if (btnPickModelFile) btnPickModelFile.addEventListener("click", async () => {
    await pickIntoInput("model", T("选择模型文件"), $("#modelFile"), currentCardDir());
  });
  const btnPickMmproj = $("#btnPickMmproj");
  if (btnPickMmproj) btnPickMmproj.addEventListener("click", async () => {
    await pickIntoInput("mmproj", T("选择视觉投影"), $("#mmprojFile"), currentCardDir());
  });
  const btnPickMtp = $("#btnPickMtp");
  if (btnPickMtp) btnPickMtp.addEventListener("click", async () => {
    await pickIntoInput("mtp", T("选择 MTP 草稿文件"), $("#mtpModel"), currentCardDir());
  });
  const btnPickEngram = $("#btnPickEngram");
  if (btnPickEngram) btnPickEngram.addEventListener("click", async () => {
    await pickIntoInput("engram", T("选择 Engram 外置表"), $("#engramPath"), currentCardDir());
  });

  const btnSaveModelFile = $("#btnSaveModelFile");
  if (btnSaveModelFile) btnSaveModelFile.addEventListener("click", async () => {
    if (!promptModel) return;
    const file = ($("#modelFile").value || "").trim();
    btnSaveModelFile.disabled = true;
    try {
      const r = await fetch("/api/model/file", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role: promptModel.role, file: file }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      toast(T("模型文件已更换；点「应用并重启」生效"));
      if (typeof refresh === "function") await refresh();
      if (typeof renderFormTextsFromState === "function") renderFormTextsFromState();
    } catch (e) {
      toast(e.message, true);
    } finally {
      btnSaveModelFile.disabled = false;
    }
  });

  const btnSaveMmproj = $("#btnSaveMmproj");
  if (btnSaveMmproj) btnSaveMmproj.addEventListener("click", async () => {
    if (!promptModel) return;
    const path = ($("#mmprojFile").value || "").trim();
    btnSaveMmproj.disabled = true;
    try {
      const r = await fetch("/api/model-auto-mmproj", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role: promptModel.role, path: path }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      toast(T("投影已保存；点「应用并重启」生效"));
      if (typeof refresh === "function") await refresh();
      if (typeof renderFormTextsFromState === "function") renderFormTextsFromState();
    } catch (e) {
      toast(e.message, true);
    } finally {
      btnSaveMmproj.disabled = false;
    }
  });
  // Engram（W3-07）：保存位置/外置表；只写 conf，重启交给「应用并重启」
  async function saveEngram(path) {
    const btn = $("#engramSave");
    if (btn) btn.disabled = true;
    try {
      const r = await fetch("/api/model/engram", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: state.selected, mode: $("#engramMode").value, path: path }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      toast(T("Engram 设置已保存；点「应用并重启」后生效"));
      const m = state.data && state.data.models && state.data.models[state.selected];
      if (m) { m.engram_mode = j.engram_mode; m.engram_path_cfg = j.engram_path; }
    } catch (e) {
      toast(T("保存失败：{msg}", { msg: e.message }), true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  const engramSaveBtn = $("#engramSave");
  if (engramSaveBtn) {
    engramSaveBtn.addEventListener("click", () => saveEngram($("#engramPath").value.trim()));
  }
  const engramClearBtn = $("#engramClear");
  if (engramClearBtn) {
    engramClearBtn.addEventListener("click", () => {
      $("#engramPath").value = "";
      saveEngram("");
    });
  }

  $("#mtp").addEventListener("change", () => { $("#mtpLbl").textContent = $("#mtp").checked ? T("开启") : T("关闭"); });

  // 思考档位（W2-07）：保存即生效（对下一条聊天消息），不需要重启模型
  const thinkSel = $("#thinking");
  if (thinkSel) {
    thinkSel.addEventListener("change", async () => {
      try {
        await api("/api/model/thinking", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: state.selected, thinking: thinkSel.value }),
        });
        toast(T("已保存：下一条消息生效（无需重启）"));
        await refresh();
      } catch (e) {
        toast(T("保存失败：{msg}", { msg: e.message }));
      }
    });
  }

  // 请求级参数（max_tokens）单独保存：不启动任务、不重启模型，下一条消息立即生效。
  // 审计 §11.2：以前只能跟着「应用并重启」走，改一次就重启 llama-server。
  const maxTokSaveBtn = $("#sMaxTokSave");
  if (maxTokSaveBtn) {
    maxTokSaveBtn.addEventListener("click", async () => {
      try {
        const n = Number($("#sMaxTok").value);
        await api("/api/model/request-params", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: state.selected, max_tokens: n }),
        });
        toast(T("已保存：下一条消息生效（无需重启）"));
        await refresh();
      } catch (e) {
        toast(T("保存失败：{msg}", { msg: e.message }));
      }
    });
  }
  // 思考长度上限（W2-11）：这是 **启动参数**（--reasoning-budget），
  // 和 max_tokens 的「下一条生效」不同，必须应用并重启模型才生效。
  const thinkMaxSaveBtn = $("#sThinkMaxSave");
  if (thinkMaxSaveBtn) {
    thinkMaxSaveBtn.addEventListener("click", async () => {
      try {
        const t = Number($("#sThinkMax").value || 0);
        await api("/api/model/request-params", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: state.selected, think_max_tok: t }),
        });
        toast(T("已保存：应用并重启模型后生效（思考上限是启动参数）"));
        await refresh();
      } catch (e) {
        toast(T("保存失败：{msg}", { msg: e.message }));
      }
    });
  }
  // 「对话」：外壳里切回聊天面板；普通浏览器里开新标签（不动当前页）
  $("#btnApp").addEventListener("click", () => {
    try {
      if (window.__llamaShell) { window.__llamaShell({ type: "open-chat" }); return; }
      const wv = window.chrome && window.chrome.webview;
      if (wv) { wv.postMessage(JSON.stringify({ type: "open-chat" })); return; }
    } catch (e) { /* 退回浏览器方式 */ }
    window.open("/chat", "_blank", "noopener");
  });

  // 关闭面板：三选一（停模型并关闭 / 只关面板 / 取消）。
  // 之前是一句 confirm + 提示「llama-server 不受影响」，和 Windows 外壳的关窗询问不一致。
  function askExitMode() {
    return new Promise((resolve) => {
      const mask = document.createElement("div");
      mask.style.cssText = "position:fixed;inset:0;z-index:400;background:rgba(0,0,0,.45);"
        + "display:grid;place-items:center;padding:24px";
      const box = document.createElement("div");
      box.style.cssText = "max-width:470px;background:var(--panel);border:1px solid var(--line);"
        + "border-radius:14px;padding:18px 20px;box-shadow:0 18px 50px rgba(0,0,0,.35);"
        + "color:var(--text);font-size:13px;line-height:1.65";
      const btn = (act, label, cls) => '<button data-act="' + act + '"'
        + (cls ? ' class="' + cls + '"' : "") + ">" + esc(label) + "</button>";
      box.innerHTML = '<div style="font-weight:600;margin-bottom:8px">' + esc(T("关闭面板"))
        + "</div>"
        + '<div style="color:var(--muted);margin-bottom:14px">'
        + esc(T("是否同时停止模型服务？停掉的话保活任务会关闭，下次打开面板时自动恢复。"))
        + "</div>"
        + '<div style="display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap">'
        + btn("cancel", T("取消"), "ghost")
        + btn("keep", T("只关面板（模型继续运行）"))
        + btn("stop", T("停模型并关闭"), "primary")
        + "</div>";
      const done = (mode) => { mask.remove(); resolve(mode); };
      box.addEventListener("click", (ev) => {
        const el = ev.target.closest("[data-act]");
        if (el) done(el.getAttribute("data-act"));
      });
      mask.addEventListener("click", (ev) => { if (ev.target === mask) done("cancel"); });
      mask.appendChild(box);
      document.body.appendChild(mask);
    });
  }

  $("#btnQuit").addEventListener("click", async () => {
    const mode = await askExitMode();
    if (!mode || mode === "cancel") return;
    try {
      const url = mode === "stop" ? "/api/exit" : "/api/quit";
      const body = mode === "stop" ? JSON.stringify({ restore_keepalive: true }) : "{}";
      await api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body });
    } catch (e) { /* 面板可能已经在退出 */ }
    const msg = mode === "stop"
      ? T("面板已关闭，模型服务也已停止。可以关闭此标签页了。")
      : T("面板已关闭（模型仍在后台运行）。可以关闭此标签页了。");
    document.body.innerHTML = '<div style="display:grid;place-items:center;height:70vh;'
      + 'color:var(--muted);font-family:sans-serif;text-align:center;padding:0 20px">'
      + esc(msg) + "</div>";
  });
