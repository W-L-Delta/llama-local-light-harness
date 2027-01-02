// model-assets-core.js —— 控制台「全局 LoRA / Skill 清单」：上传、删除、预览与逐项结果
// 说明：classic script，与同目录模块共享运行时全局（T/$/api/state 等），接口挂在 window.ModelAssets；
// 模型卡上的启用选择与缩放自动保存在 model-assets-card.js。上传/删除入口只在 harness 功能（全局）。
(function () {
  "use strict";

  const A = window.ModelAssets || (window.ModelAssets = {});

  const store = A.store || (A.store = {
    loras: [], skills: [],
    loraLoaded: false, skillLoaded: false,
    loraLoading: false, skillLoading: false,
    loraError: "", skillError: "",
    loraUpload: null, skillUpload: null,
    loraBusy: false, skillBusy: false,
    scaleStatus: {},
  });

  function post(path, payload) {
    return api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
  }

  function basename(p) {
    const s = String(p || "");
    const i = Math.max(s.lastIndexOf("\\"), s.lastIndexOf("/"));
    return i >= 0 ? s.slice(i + 1) : s;
  }

  function fmtSize(bytes) {
    const n = Number(bytes) || 0;
    if (n <= 0) return "—";
    if (n >= 1073741824) return (n / 1073741824).toFixed(2) + " GB";
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MB";
    return (n / 1024).toFixed(0) + " KB";
  }

  function sourceLabel(source) {
    return source === "builtin" ? T("内置") : T("上传项");
  }

  function isBuiltin(item) {
    return !!(item && (item.source === "builtin" || item.readonly === true));
  }

  function baseText(item) {
    const b = item && (item.base || item.arch);
    if (!b) return "";
    if (typeof b === "string") return b;
    return String(b.family || b.arch || b.name || "");
  }

  function findById(list, id) {
    return (list || []).find((x) => x && String(x.id) === String(id)) || null;
  }

  function errorText(kind) {
    const key = kind === "lora" ? "loraError" : "skillError";
    return store[key] || "";
  }

  function setError(kind, text) {
    if (kind === "lora") store.loraError = text || "";
    else store.skillError = text || "";
  }

  function notifyCard() {
    if (typeof A.refreshCardFromLists === "function") A.refreshCardFromLists();
  }

  // ---------------- 全局清单读取 ----------------
  async function loadList(kind) {
    const lora = kind === "lora";
    const loadingKey = lora ? "loraLoading" : "skillLoading";
    if (store[loadingKey]) return false;
    store[loadingKey] = true;
    renderAllGlobal();
    try {
      const r = await post(lora ? "/api/loras/list" : "/api/skills/list", {});
      const items = lora ? (r && (r.loras || r.items)) : (r && r.skills);
      store[lora ? "loras" : "skills"] = Array.isArray(items) ? items : [];
      store[lora ? "loraLoaded" : "skillLoaded"] = true;
      setError(kind, "");
    } catch (e) {
      setError(kind, T(lora ? "读取全局 LoRA 清单失败：{msg}" : "读取全局技能清单失败：{msg}",
        { msg: (e && e.message) || String(e) }));
    } finally {
      store[loadingKey] = false;
    }
    renderAllGlobal();
    notifyCard();
    return !errorText(kind);
  }

  function loadLoras() { return loadList("lora"); }
  function loadSkills() { return loadList("skill"); }
  function loadAll() { return Promise.all([loadLoras(), loadSkills()]); }

  // ---------------- 全局清单渲染 ----------------
  function warnSpan(text) {
    return `<span class="hint warn" role="alert">${esc(text)}</span>`;
  }

  function loraRowHtml(l) {
    const id = String(l.id || "");
    const name = String(l.name || id || "—");
    const bits = [T("大小 {size}", { size: fmtSize(l.size) })];
    const base = baseText(l);
    bits.push(base ? T("基座：{base}", { base: base }) : T("基座：未读取到"));
    return `<div class="asset-row" data-lora-row="${esc(id)}">
      <div class="asset-main">
        <b class="asset-name">${esc(name)}</b>
        <span class="hint">${esc(bits.join(" · "))}</span>
        ${l.file_exists === false ? warnSpan(T("文件缺失：启动前请重新上传或删除该条目")) : ""}
      </div>
      <button class="btn ghost" type="button" data-lora-del="${esc(id)}" aria-label="${esc(T("删除 LoRA：{name}", { name }))}">${esc(T("删除"))}</button>
    </div>`;
  }

  function skillRowHtml(s) {
    const id = String(s.id || "");
    const name = String(s.name || id || "—");
    const builtin = isBuiltin(s);
    const bits = [T("来源：{source}", { source: sourceLabel(s.source) }),
      T("正文 {n} 字", { n: Number(s.body_chars) || 0 })];
    if (s.description) bits.push(String(s.description));
    const actions = builtin
      ? `<span class="hint">${esc(T("内置 · 只读"))}</span>`
      : `<button class="btn ghost" type="button" data-skill-preview="${esc(id)}" aria-label="${esc(T("预览技能正文：{name}", { name }))}">${esc(T("预览正文"))}</button>
         <button class="btn ghost" type="button" data-skill-del="${esc(id)}" aria-label="${esc(T("删除技能：{name}", { name }))}">${esc(T("删除"))}</button>`;
    return `<div class="asset-row" data-skill-row="${esc(id)}">
      <div class="asset-main">
        <b class="asset-name">${esc(name)}</b>
        <span class="hint">${esc(bits.join(" · "))}</span>
        ${s.parse_error ? warnSpan(T("解析警告：{msg}", { msg: String(s.parse_error) })) : ""}
        ${s.read_error ? warnSpan(T("读取失败：{msg}", { msg: String(s.read_error) })) : ""}
        ${s.file_exists === false ? warnSpan(T("文件缺失：启用前请重新上传或删除该条目")) : ""}
      </div>
      <div class="asset-actions">${actions}</div>
    </div>`;
  }

  function renderGlobalError(kind) {
    const el = $(kind === "lora" ? "#loraGlobalError" : "#skillGlobalError");
    if (!el) return;
    const text = errorText(kind);
    el.textContent = text;
    if (text) el.classList.remove("hidden");
    else el.classList.add("hidden");
  }

  function classifyImport(r) {
    if (r && r.ok) return (r.duplicate || r.deduplicated) ? "duplicate" : "success";
    if (r && (r.duplicate || r.deduplicated)) return "duplicate";
    const code = String((r && (r.code || "")) || "").toLowerCase();
    if (/conflict/.test(code)) return "conflict";
    if (/duplicate|exists|already/.test(code)) return "duplicate";
    return "error";
  }

  const RESULT_LABEL = () => ({
    success: T("成功"),
    duplicate: T("重复"),
    conflict: T("冲突"),
    error: T("错误"),
  });

  function resultMessage(r, kind) {
    const c = classifyImport(r);
    if (r && r.error) return String(r.error);
    if (c === "duplicate") return T("内容已存在，未重复保存");
    if (c === "conflict") return T("同名但内容不同，请改名后重新上传");
    if (c === "error") return String((r && r.code) || T("导入失败"));
    return kind === "lora" ? T("已加入全局 LoRA") : T("已加入全局技能");
  }

  function renderUpload(kind) {
    const up = kind === "lora" ? store.loraUpload : store.skillUpload;
    const statusEl = $(kind === "lora" ? "#loraUploadStatus" : "#skillUploadStatus");
    const listEl = $(kind === "lora" ? "#loraUploadList" : "#skillUploadList");
    if (!statusEl || !listEl) return;
    if (!up) {
      statusEl.textContent = "";
      statusEl.classList.add("hidden");
      statusEl.classList.remove("warn");
      listEl.innerHTML = "";
      listEl.classList.add("hidden");
      return;
    }
    statusEl.classList.remove("hidden");
    listEl.classList.remove("hidden");
    if (up.overallError) {
      statusEl.textContent = T("导入失败：{msg}", { msg: up.overallError });
      statusEl.classList.add("warn");
      listEl.innerHTML = "";
      return;
    }
    const c = up.counts || { success: 0, duplicate: 0, conflict: 0, error: 0 };
    const okPhrase = kind === "lora"
      ? T("已加入全局 LoRA，未在任何模型卡启用")
      : T("已加入全局技能，未在任何模型卡启用");
    const counts = T("成功 {ok} 个，重复 {dup} 个，冲突 {conflict} 个，错误 {err} 个",
      { ok: c.success, dup: c.duplicate, conflict: c.conflict, err: c.error });
    if (c.success > 0) {
      statusEl.textContent = okPhrase + " · " + counts;
      statusEl.classList.remove("warn");
    } else {
      statusEl.textContent = kind === "lora"
        ? T("导入失败：没有文件加入全局 LoRA（见下方逐项结果）")
        : T("导入失败：没有文件加入全局技能（见下方逐项结果）");
      statusEl.classList.add("warn");
    }
    const labels = RESULT_LABEL();
    const rows = (up.results || []).map((r, i) => {
      const cls = classifyImport(r);
      const input = (up.paths || [])[Number(r && r.index)] || (up.paths || [])[i] || "";
      const name = (r && (r.name || r.input || r.path)) || input || (r && r.id) || T("（未知文件）");
      const msg = resultMessage(r, kind);
      return `<div class="asset-row" role="listitem">
        <span class="asset-badge asset-${cls}">${esc(labels[cls] || labels.error)}</span>
        <span class="asset-name">${esc(basename(name))}</span>
        <span class="hint">${esc(msg)}</span>
      </div>`;
    });
    listEl.innerHTML = rows.join("");
  }

  function renderGlobalLora() {
    renderGlobalError("lora");
    const count = $("#loraGlobalCount");
    if (count) {
      count.textContent = store.loraLoaded ? T("共 {n} 个", { n: store.loras.length })
        : (store.loraLoading ? T("加载中…") : "—");
    }
    const box = $("#loraGlobalList");
    if (box) {
      if (!store.loraLoaded && store.loraLoading) {
        box.innerHTML = `<div class="hint">${esc(T("加载中…"))}</div>`;
      } else if (!store.loraLoaded && errorText("lora")) {
        box.innerHTML = `<div class="hint warn">${esc(T("全局 LoRA 清单不可用"))}</div>`;
      } else if (!store.loras.length) {
        box.innerHTML = `<div class="hint">${esc(T("全局还没有 LoRA；点「上传 LoRA…」添加。上传后不会自动在任何模型卡启用。"))}</div>`;
      } else {
        box.innerHTML = store.loras.map(loraRowHtml).join("");
      }
    }
    renderUpload("lora");
  }

  function renderGlobalSkill() {
    renderGlobalError("skill");
    const count = $("#skillGlobalCount");
    if (count) {
      count.textContent = store.skillLoaded ? T("共 {n} 个", { n: store.skills.length })
        : (store.skillLoading ? T("加载中…") : "—");
    }
    const box = $("#skillGlobalList");
    if (box) {
      if (!store.skillLoaded && store.skillLoading) {
        box.innerHTML = `<div class="hint">${esc(T("加载中…"))}</div>`;
      } else if (!store.skillLoaded && errorText("skill")) {
        box.innerHTML = `<div class="hint warn">${esc(T("全局技能清单不可用"))}</div>`;
      } else if (!store.skills.length) {
        box.innerHTML = `<div class="hint">${esc(T("全局还没有技能；点「上传技能…」添加。上传后不会自动在任何模型卡启用。"))}</div>`;
      } else {
        box.innerHTML = store.skills.map(skillRowHtml).join("");
      }
    }
    renderUpload("skill");
  }

  function renderAllGlobal() {
    renderGlobalLora();
    renderGlobalSkill();
  }

  // ---------------- 导入 ----------------
  function countResults(results) {
    const c = { success: 0, duplicate: 0, conflict: 0, error: 0 };
    (results || []).forEach((r) => { c[classifyImport(r)] += 1; });
    return c;
  }

  async function runImport(kind, paths) {
    const lora = kind === "lora";
    const list = Array.isArray(paths) ? paths.filter(Boolean) : [];
    if (!list.length) return false;
    if (store[lora ? "loraBusy" : "skillBusy"]) return false;
    store[lora ? "loraBusy" : "skillBusy"] = true;
    setError(kind, "");
    renderAllGlobal();
    try {
      const r = await post(lora ? "/api/loras/import" : "/api/skills/import", { paths: list });
      const results = Array.isArray(r && r.results) ? r.results : [];
      const items = lora
        ? (r && (r.loras || r.items))
        : (r && (r.skills || r.items));
      store[lora ? "loraUpload" : "skillUpload"] = {
        results, paths: list, counts: countResults(results),
        overallError: (!results.length && r && r.error) ? String(r.error) : "",
      };
      if (Array.isArray(items)) {
        store[lora ? "loras" : "skills"] = items;
        store[lora ? "loraLoaded" : "skillLoaded"] = true;
      } else {
        await loadList(kind);
      }
    } catch (e) {
      store[lora ? "loraUpload" : "skillUpload"] = {
        results: [], paths: list, counts: countResults([]),
        overallError: (e && e.message) || String(e),
      };
    } finally {
      store[lora ? "loraBusy" : "skillBusy"] = false;
    }
    renderAllGlobal();
    notifyCard();
    return true;
  }

  async function uploadFiles(kind) {
    const lora = kind === "lora";
    if (typeof window.pickFiles !== "function") {
      store[lora ? "loraUpload" : "skillUpload"] = {
        results: [], paths: [], counts: countResults([]),
        overallError: T("当前环境不支持多选文件选择框，请升级外壳或面板"),
      };
      renderAllGlobal();
      return false;
    }
    let res = null;
    try {
      res = await window.pickFiles(kind, "",
        lora ? T("选择 LoRA 适配器（可多选）") : T("选择技能文件（可多选）"));
    } catch (e) {
      res = { ok: false, canceled: false, paths: [], error: (e && e.message) || String(e) };
    }
    if (!res || res.canceled) return false;
    const paths = Array.isArray(res.paths) ? res.paths.filter(Boolean) : [];
    if (!res.ok || !paths.length) {
      store[lora ? "loraUpload" : "skillUpload"] = {
        results: [], paths, counts: countResults([]),
        overallError: String(res.error || T("文件选择框没有返回路径")),
      };
      renderAllGlobal();
      return false;
    }
    return runImport(kind, paths);
  }

  // ---------------- 删除（受影响模型卡二次确认） ----------------
  async function deleteAsset(kind, id, name) {
    if (!id) return false;
    const lora = kind === "lora";
    const url = lora ? "/api/loras/delete" : "/api/skills/delete";
    try {
      let r = await post(url, { id });
      if (r && r.ok === false && r.need_confirm) {
        const affected = Array.isArray(r.affected) ? r.affected : [];
        const lines = affected.map((a) => "· " + String((a && (a.label || a.role)) || "?"));
        const msg = (r.message ? String(r.message) + "\n\n" : "")
          + T("以下模型卡正在启用它：") + "\n"
          + (lines.length ? lines.join("\n") : T("（无）")) + "\n\n"
          + T("确认从全局删除，并从这些模型卡移除引用？");
        if (!confirm(msg)) return false;
        r = await post(url, { id, confirm: true });
      }
      if (!r || r.ok === false) {
        throw new Error((r && (r.error || r.message)) || T("删除失败"));
      }
      toast(lora ? T("已删除全局 LoRA：{name}", { name: name || id })
        : T("已删除全局技能：{name}", { name: name || id }));
      store[lora ? "loraUpload" : "skillUpload"] = null;
      await loadList(kind);
      if (typeof refresh === "function") await refresh();
      notifyCard();
      return true;
    } catch (e) {
      setError(kind, T(lora ? "删除全局 LoRA 失败：{msg}" : "删除全局技能失败：{msg}",
        { msg: (e && e.message) || String(e) }));
      renderAllGlobal();
      toast(errorText(kind), true);
      return false;
    }
  }

  // ---------------- Skill 正文预览 ----------------
  let previewReturnFocus = null;

  function closeSkillPreview() {
    const mask = $("#skillPreviewMask");
    if (!mask) return;
    mask.hidden = true;
    mask.setAttribute("aria-hidden", "true");
    if (previewReturnFocus && typeof previewReturnFocus.focus === "function") previewReturnFocus.focus();
    previewReturnFocus = null;
  }

  async function openSkillPreview(id) {
    try {
      const r = await post("/api/skills/get", { id });
      if (!r || r.ok === false) throw new Error((r && r.error) || T("读取失败"));
      const s = (r && r.skill) ? r.skill : r;
      const mask = $("#skillPreviewMask");
      if (!mask) return false;
      const titleEl = $("#skillPreviewTitle");
      const metaEl = $("#skillPreviewMeta");
      const warnEl = $("#skillPreviewWarn");
      const bodyEl = $("#skillPreviewBody");
      const body = s && s.body != null ? String(s.body) : "";
      if (titleEl) titleEl.textContent = (s && (s.name || s.id)) || id || "—";
      if (metaEl) {
        const bits = [
          T("来源：{source}", { source: sourceLabel(s && s.source) }),
          T("正文 {n} 字", { n: Number(s && s.body_chars) || body.length }),
        ];
        if (s && s.description) bits.push(String(s.description));
        metaEl.textContent = bits.join(" · ");
      }
      if (warnEl) {
        const warns = [];
        if (s && s.parse_error) warns.push(T("解析警告：{msg}", { msg: String(s.parse_error) }));
        if (s && s.read_error) warns.push(T("读取失败：{msg}", { msg: String(s.read_error) }));
        warnEl.textContent = warns.join(" · ");
        if (warns.length) warnEl.classList.remove("hidden");
        else warnEl.classList.add("hidden");
      }
      if (bodyEl) bodyEl.textContent = body;
      const active = document.activeElement;
      previewReturnFocus = active && active !== mask ? active : null;
      mask.hidden = false;
      mask.setAttribute("aria-hidden", "false");
      const closeBtn = $("#skillPreviewClose");
      if (closeBtn && typeof closeBtn.focus === "function") closeBtn.focus();
      return true;
    } catch (e) {
      toast(T("读取技能正文失败：{msg}", { msg: (e && e.message) || String(e) }), true);
      return false;
    }
  }

  // ---------------- 绑定 ----------------
  function bind() {
    const loraUp = $("#loraUpload");
    if (loraUp) loraUp.addEventListener("click", () => { uploadFiles("lora"); });
    const skillUp = $("#skillUpload");
    if (skillUp) skillUp.addEventListener("click", () => { uploadFiles("skill"); });
    const loraRefresh = $("#loraRefresh");
    if (loraRefresh) loraRefresh.addEventListener("click", () => { loadLoras(); });
    const skillRefresh = $("#skillRefresh");
    if (skillRefresh) skillRefresh.addEventListener("click", () => { loadSkills(); });
    const loraList = $("#loraGlobalList");
    if (loraList) loraList.addEventListener("click", (ev) => {
      const btn = ev.target && ev.target.closest ? ev.target.closest("[data-lora-del]") : null;
      if (!btn) return;
      const id = btn.getAttribute("data-lora-del");
      const item = findById(store.loras, id);
      deleteAsset("lora", id, item && item.name);
    });
    const skillList = $("#skillGlobalList");
    if (skillList) skillList.addEventListener("click", (ev) => {
      const target = ev.target && ev.target.closest ? ev.target.closest("[data-skill-preview],[data-skill-del]") : null;
      if (!target) return;
      const preview = target.hasAttribute("data-skill-preview");
      const id = target.getAttribute(preview ? "data-skill-preview" : "data-skill-del");
      if (preview) { openSkillPreview(id); return; }
      const item = findById(store.skills, id);
      deleteAsset("skill", id, item && item.name);
    });
    const group = $("#harnessGroup");
    if (group) group.addEventListener("toggle", () => { if (group.open) loadAll(); });
    const closeBtn = $("#skillPreviewClose");
    if (closeBtn) closeBtn.addEventListener("click", closeSkillPreview);
    const mask = $("#skillPreviewMask");
    if (mask) mask.addEventListener("click", (ev) => { if (ev.target === mask) closeSkillPreview(); });
    document.addEventListener("keydown", (ev) => {
      const m = $("#skillPreviewMask");
      if (!m || m.hidden) return;
      if (ev.key === "Escape") { ev.preventDefault(); closeSkillPreview(); return; }
      if (ev.key !== "Tab") return;
      const focusables = m.querySelectorAll("button, [href], input, select, textarea, [tabindex]:not([tabindex='-1'])");
      if (!focusables.length) return;
      const first = focusables[0], last = focusables[focusables.length - 1];
      if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
      else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
    });
  }

  A.store = store;
  A.basename = basename;
  A.fmtSize = fmtSize;
  A.sourceLabel = sourceLabel;
  A.isBuiltin = isBuiltin;
  A.findById = findById;
  A.loadLoras = loadLoras;
  A.loadSkills = loadSkills;
  A.loadAll = loadAll;
  A.uploadFiles = uploadFiles;
  A.runImport = runImport;
  A.deleteAsset = deleteAsset;
  A.openSkillPreview = openSkillPreview;
  A.closeSkillPreview = closeSkillPreview;
  A.renderAllGlobal = renderAllGlobal;
  A.classifyImport = classifyImport;

  if (typeof $ === "function" && typeof api === "function" && typeof document !== "undefined") {
    bind();
    renderAllGlobal();
    loadAll();
  }
})();
