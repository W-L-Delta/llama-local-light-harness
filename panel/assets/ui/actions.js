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
    if (typeof updateParallelHint === "function") updateParallelHint();
  }));
  $("#fa").addEventListener("change", () => { $("#faLbl").textContent = $("#fa").checked ? T("开启") : T("关闭"); });
  // CPU-MoE 两个入口互斥：勾选“专家全放内存”清层数，填层数取消勾选。
  const cpuMoeBox = $("#cpuMoe");
  const nCpuMoeBox = $("#nCpuMoe");
  if (cpuMoeBox && nCpuMoeBox) {
    cpuMoeBox.addEventListener("change", () => { if (cpuMoeBox.checked) nCpuMoeBox.value = ""; });
    nCpuMoeBox.addEventListener("input", () => { if (Number(nCpuMoeBox.value) > 0) cpuMoeBox.checked = false; });
  }
  // 视觉投影自动配对：模型卡可能是手填绝对路径建的，扫描页当时没扫到同目录的 mmproj。
  // 交给后端按「同名优先、唯一通用投影次之」选一个并写进卡里。
  const autoMmBtn = $("#btnAutoMmproj");
  if (autoMmBtn) {
    autoMmBtn.addEventListener("click", async () => {
      if (!promptModel) return;
      const role = promptModel.role;
      autoMmBtn.disabled = true;
      try {
        const r = await fetch("/api/model-auto-mmproj", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ role }),
        });
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        toast(T("已配对视觉投影：{file}", { file: j.mmproj }));
        if (typeof refresh === "function") await refresh();
        // 回包只回写仍属于请求那张卡的视图（切卡后不能用旧卡结果覆盖新卡表单）
        if (promptModel && promptModel.role === role && state.selected === role) {
          const m = state.data && state.data.models && state.data.models[role];
          const mmEl = $("#mmprojFile");
          if (mmEl && document.activeElement !== mmEl) mmEl.value = (m && m.mmproj) || j.mmproj || "";
          const vEl = $("#vision");
          if (m && vEl) vEl.disabled = !m.vision_ok;
          if (typeof renderFormTextsFromState === "function") renderFormTextsFromState();
        }
      } catch (e) {
        toast(e.message, true);
      } finally {
        autoMmBtn.disabled = false;
      }
    });
  }

  $("#vision").addEventListener("change", () => { $("#visionLbl").textContent = $("#vision").checked ? T("开启") : T("关闭"); });

  // ---- 原生文件选择（只回填输入框；保存/生效仍走各自原有路径） ----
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
    const picked = await pickIntoInput("mtp", T("选择草稿头文件"), $("#mtpModel"), currentCardDir());
    if (picked && typeof syncDraftTypeFromFile === "function") syncDraftTypeFromFile($("#mtpModel").value);
  });
  const btnPickEngram = $("#btnPickEngram");
  if (btnPickEngram) btnPickEngram.addEventListener("click", async () => {
    await pickIntoInput("engram", T("选择 Engram 外置表"), $("#engramPath"), currentCardDir());
  });

  // 编辑卡时也可扫描模型所在目录，回填 Engram / 草稿头 / mmproj（只填表单）
  const btnAutoDiscover = $("#btnAutoDiscover");
  if (btnAutoDiscover) btnAutoDiscover.addEventListener("click", async () => {
    if (!promptModel) return;
    const input = $("#modelFile");
    const raw = String((input && input.value) || promptModel.path || "").trim()
      .replace(/^["']|["']$/g, "");
    if (!raw) { toast(T("请先选择模型文件"), true); return; }
    const absRe = /^([a-zA-Z]:[\\/]|\\\\|\/)/;
    const dir = absRe.test(raw) ? pickPathDir(raw) : currentCardDir();
    if (!dir) { toast(T("模型路径不是绝对路径，无法扫描同目录"), true); return; }
    btnAutoDiscover.disabled = true;
    try {
      const r = await fetch("/api/models/scan?dir=" + encodeURIComponent(dir), { cache: "no-store" });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      const files = j.files || [];
      const mainAbs = absRe.test(raw);
      const rawDirKey = pickPathDir(raw).replace(/\\/g, "/").toLowerCase();
      const inDir = (f) => {
        const p = mainAbs && f.abs ? f.abs : f.rel;
        return pickPathDir(p).replace(/\\/g, "/").toLowerCase() === rawDirKey;
      };
      const local = files.filter(inDir);
      const mainName = raw.split(/[\\/]/).pop();
      const base = (p) => String(p || "").split(/[\\/]/).pop();
      const nrm = (t) => String(t || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
      const strip = (name) => String(name || "").replace(/\.gguf$/i, "")
        .replace(/-\d{5}-of-\d{5}$/i, "")
        .replace(/^engram[-_.]?/i, "")
        .replace(/^(?:mtp|dspark|eagle[-_.]?3)[-_.]?/i, "")
        .replace(/mmproj|projector/gi, "")
        .replace(/[._-]?(I?Q\d[\w]*|F16|F32|BF16|F8|MXFP4)$/i, "")
        .replace(/[-_.]?UD$/i, "");
      const ident = (name) => nrm(strip(name));
      const same = (a, b) => {
        const x = ident(a), y = ident(b);
        return !!x && !!y && (x === y || x.indexOf(y) >= 0 || y.indexOf(x) >= 0);
      };
      const embedded = local.find((f) => f.engram && f.engram_of
        && base(f.engram_of) === mainName) || null;
      const extList = local.filter((f) => f.engram && !f.split_no);
      const ext = embedded ? null : (extList.find((f) => same(mainName, f.name))
        || (extList.length === 1 ? extList[0] : null));
      const mtpList = local.filter((f) => f.mtp);
      const mtp = mtpList.find((f) => same(mainName, f.name))
        || (mtpList.length === 1 ? mtpList[0] : null);
      const mmList = local.filter((f) => f.mmproj);
      const mmNamed = mmList.filter((f) => ident(f.name))
        .find((f) => same(mainName, f.name)) || null;
      const mmGeneric = mmList.filter((f) => !ident(f.name));
      const mm = mmNamed || (mmGeneric.length === 1 ? mmGeneric[0]
        : (mmList.length === 1 ? mmList[0] : null));
      if (mtp && $("#mtpModel")) $("#mtpModel").value = mtp.rel;
      if (ext && $("#engramPath")) $("#engramPath").value = ext.rel;
      if (mm && $("#mmprojFile")) $("#mmprojFile").value = mm.rel;
      // 自动发现的草稿头也按文件名识别类型（DSpark 文件自动切到 DSpark）
      if (mtp && typeof syncDraftTypeFromFile === "function") syncDraftTypeFromFile(mtp.rel);
      if (!embedded && !ext && !mtp && !mm) {
        toast(T("没有发现同目录的 Engram / 草稿头 / 投影"), true);
        return;
      }
      let msg = T("已回填同目录附件（不自动保存）");
      if (embedded) msg += "；" + T("检测到内置 Engram 表，外置表留空");
      toast(msg);
    } catch (e) {
      toast(e.message, true);
    } finally {
      btnAutoDiscover.disabled = false;
    }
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
  // Engram：保存位置/外置表；只写 conf，重启交给「应用并重启」
  async function saveEngram(path) {
    const btn = $("#engramSave");
    // 请求开始时锁定角色：切卡后回包只能回写原卡，不能串到新选中的卡
    const role = state.selected;
    if (btn) btn.disabled = true;
    try {
      const r = await fetch("/api/model/engram", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: role, mode: $("#engramMode").value, path: path }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      toast(T("Engram 设置已保存；点「应用并重启」后生效"));
      const m = state.data && state.data.models && state.data.models[role];
      if (m) { m.engram_mode = j.engram_mode; m.engram_path_cfg = j.engram_path; }
      // #engramStatus 依赖 /api/state 计算的 engram_present / engram_size / engram_error，
      // 只改 mode/path 两个字段不够：重新拉状态后再按当前卡重绘文案。
      if (typeof refresh === "function") await refresh();
      if (state.selected === role && typeof renderFormTextsFromState === "function") renderFormTextsFromState();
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

  // ---- 草稿头（MTP / DSpark / Eagle3）：类型切换 + 文件名自动识别的监听 ----
  // helper（applyDraftNMaxDefault / syncDraftTypeFromFile）与 dirty 标记在 render-form.js。
  // 手改 #draftType 后文件不再自动改类型；未手改 #draftNMax 时切类型自动套类型默认值。
  {
    const draftTypeSelect = $("#draftType");
    if (draftTypeSelect) draftTypeSelect.addEventListener("change", () => {
      if (typeof draftTypeDirty !== "undefined") draftTypeDirty = true;
      if (typeof applyDraftNMaxDefault === "function") applyDraftNMaxDefault();
      if (typeof renderFormTextsFromState === "function") renderFormTextsFromState();
    });
    // #draftNMax 手改（input/change）置脏：fillFormValues 重置，未脏时切类型自动套默认值。
    const draftNMaxEl = $("#draftNMax");
    if (draftNMaxEl) {
      draftNMaxEl.addEventListener("input", () => { draftNMaxDirty = true; });
      draftNMaxEl.addEventListener("change", () => { draftNMaxDirty = true; });
    }
    const mtpModelInput = $("#mtpModel");
    if (mtpModelInput) {
      const onDraftFileChanged = () => {
        if (typeof syncDraftTypeFromFile === "function") syncDraftTypeFromFile(mtpModelInput.value);
      };
      mtpModelInput.addEventListener("input", onDraftFileChanged);
      mtpModelInput.addEventListener("change", onDraftFileChanged);
    }
  }

  // 思考长度上限改为输入停手自动保存（render-form.js），不再有单独保存按钮。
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
