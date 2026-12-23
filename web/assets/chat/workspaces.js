(function () {
// workspaces.js —— 总工作区 / 工作区目录 / 首次选择与迁移
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的 import 图。
//
// 结构：总工作区（设置里唯一）→ 工作区（根下一级目录）→ 会话
// 旧结构的工作区允许保留原路径，标记 legacy；新建工作区一定在总工作区下。

  function rootWorkspace() {
    return String((state && state.settings && state.settings.rootWorkspace) || "").trim();
  }

  function wsFolderName(name) {
    let s = String(name || "").replace(/[\\/:*?"<>|]/g, "_").replace(/\s+/g, " ").trim();
    s = s.replace(/^[.\s]+|[.\s]+$/g, "");
    return s || I18N.t("工作区");
  }

  function isFilesystemRoot(root) {
    const s = String(root || "").trim();
    return s === "/" || /^[a-zA-Z]:[\\/]?$/.test(s);
  }

  function cleanRootPath(root) {
    let s = String(root || "").trim();
    if (/^[a-zA-Z]:[\\/]?$/.test(s)) return s.slice(0, 2) + "\\";
    s = s.replace(/[\\/]+$/, "");
    return s || "/";
  }

  function joinPath(root, name) {
    const base = String(root || "").replace(/[\\/]+$/, "");
    const sep = /^[a-zA-Z]:$/.test(base) || base.includes("\\") ? "\\" : "/";
    return base + sep + name;
  }

  // 已有工作区但没有总工作区时，用第一个工作区目录的父目录作为总工作区。
  // 这样「设置丢了/旧版配置升级」不会每次进入都弹窗；新建工作区仍会落到这个根下。
  function rootFromWorkspaces() {
    const first = (state.workspaces || []).find((w) => String(w.folder || "").trim());
    if (!first) return "";
    const folder = String(first.folder).trim().replace(/[\\/]+$/, "");
    const cut = Math.max(folder.lastIndexOf("/"), folder.lastIndexOf("\\"));
    if (cut <= 1) return "";
    const parent = folder.slice(0, cut);
    return parent && !isFilesystemRoot(parent) ? parent : "";
  }


  function isUnderRoot(folder, root) {
    if (!folder || !root) return false;
    const p = normPath(folder), r = normPath(root);
    if (!r) return true;
    return p === r || p.startsWith(r + "/");
  }

  async function postJSON(url, body) {
    const r = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    let j = {};
    try { j = await r.json(); } catch (e) {}
    if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
    return j;
  }

  async function postWorkspaces(body) {
    if (typeof apiPost === "function") return apiPost("/api/workspaces", body);
    return postJSON("/api/workspaces", body);
  }

  // 只提交有目录的工作区：专用接口会校验目录绝对、存在且在总工作区/默认工作区内。
  async function persistWorkspaces(list) {
    const items = (Array.isArray(list) ? list : (state.workspaces || []))
      .filter((w) => w && String(w.folder || "").trim())
      .map((w) => ({ id: w.id, name: w.name, folder: w.folder, legacy: !!w.legacy }));
    return postWorkspaces({ workspaces: items });
  }

  async function fsEntries(path) {
    try {
      const j = await apiGet("/api/fs?path=" + encodeURIComponent(path));
      return j.entries || [];
    } catch (e) { return []; }
  }

  // 列目录并判断「源目录是否真的存在」：后端在目录不存在时曾回落到 home，
  // 直接把 entries.length 当项数会显示成别的目录的内容（例如「55 项」）——不可信。
  // 兼容三种后端行为：明确 fell_back / exists=false；直接报错；返回的 path 与请求不一致。
  async function fsProbe(path) {
    const requested = String(path || "").trim();
    const norm = (p) => String(p || "").replace(/\\/g, "/").replace(/\/+$/, "").toLowerCase();
    try {
      const j = await apiGet("/api/fs?path=" + encodeURIComponent(requested));
      const entries = Array.isArray(j.entries) ? j.entries : [];
      const returned = String(j.path || "");
      const fellBack = j.fell_back === true || j.exists === false;
      const moved = !!returned && norm(returned) !== norm(requested);
      if (fellBack || moved || j.error) {
        const fallback = fellBack ? I18N.t("目录不存在") : I18N.t("列目录失败");
        return { entries: [], missing: true,
                 error: String(j.error || fallback),
                 reason: String(j.error || fallback) };
      }
      return { entries, missing: false, error: "", reason: "" };
    } catch (e) {
      return { entries: [], missing: true, error: String((e && e.message) || e),
               reason: String((e && e.message) || e) };
    }
  }

  // 旧路径工作区（不在当前总工作区下）：设置里「迁入旧路径工作区」入口用
  function legacyWorkspaces(root) {
    const r = String(root || rootWorkspace() || "").trim();
    if (!r) return [];
    return state.workspaces.filter((w) => w.folder && !isUnderRoot(w.folder, r));
  }

  // 迁移结果统一成一条明确提示：失败提示必须留到最后，不能被「设置已保存」盖掉
  function shortMsg(s) {
    const t = String(s || "").trim().split("\n")[0];
    return t.length > 60 ? t.slice(0, 60) + "…" : t;
  }
  function migrationSummary(result, doneText) {
    if (!result || !result.total) return "";
    const done = doneText || "";
    const failed = result.failed || [];
    const missing = result.missing || [];
    if (failed.length) {
      const first = failed[0];
      const msg = I18N.t("{n} 个工作区迁移失败（{name}：{msg}）", {
        n: failed.length, name: first.name, msg: shortMsg(first.message),
      });
      return done ? I18N.t("{done}，但 {msg}", { done, msg }) : msg;
    }
    if (missing.length) {
      const msg = I18N.t("{n} 个工作区目录不存在，已保留旧路径", { n: missing.length });
      return done ? I18N.t("{done}，{msg}", { done, msg }) : msg;
    }
    if (result.cancelled) return done ? I18N.t("{done}；旧路径工作区未迁移", { done })
                                        : I18N.t("旧路径工作区未迁移");
    if (result.migrated) {
      const msg = I18N.t("已迁移 {n} 个旧路径工作区", { n: result.migrated });
      return done ? I18N.t("{done}；{msg}", { done, msg }) : msg;
    }
    return "";
  }

  async function uniqueSubdir(root, name) {
    const base = wsFolderName(name);
    const names = new Set((await fsEntries(root)).map((e) => String(e.name || "").toLowerCase()));
    let candidate = base, i = 2;
    while (names.has(candidate.toLowerCase())) { candidate = base + "-" + i; i += 1; }
    return candidate;
  }

  async function ensureDir(path) {
    await postJSON("/api/fs/mkdir", { path });
  }

  async function askRoot(initial) {
    const box = await dialog({
      title: I18N.t("选择总工作区"),
      body: fieldHTML({ id: "rootPath", label: I18N.t("总工作区"), value: initial || "",
                        placeholder: I18N.t("例如 D:\\llama工作区 或 /home/me/llama工作区"),
                        button: { act: "pick", text: I18N.t("浏览…") } }) +
            '<div class="dlg-tip">' + I18N.t("所有工作区都会作为子目录放在这里，会话本身仍存在面板数据里。") +
            I18N.t("首次使用必须选择；点“退出”会先不启用工作区，可稍后在设置里补选。") + '</div>',
      ok: I18N.t("使用这个目录"),
      cancel: I18N.t("退出"),
      onOpen(b, close) {
        b.querySelector('[data-act="pick"]').onclick = async () => {
          const p = await pickFolder(b.querySelector("#rootPath").value.trim());
          if (p) b.querySelector("#rootPath").value = p;
        };
        b.querySelector("[data-yes]").onclick = () => {
          const p = b.querySelector("#rootPath").value.trim();
          if (!p) { toast(I18N.t("请先选择目录")); return; }
          if (!/^([a-zA-Z]:[\\/]|\\\\|\/)/.test(p)) { toast(I18N.t("需要绝对路径")); return; }
          if (isFilesystemRoot(p)) { toast(I18N.t("总工作区不能是盘符根/文件系统根，请选一个子目录")); return; }
          close(p);
        };
      },
    });
    return box ? String(box).trim() : null;
  }

  async function migrateDialog(root) {
    const items = [];
    for (const w of state.workspaces) {
      if (!w.folder || isUnderRoot(w.folder, root)) {
        if (w.folder) w.legacy = false;
        continue;
      }
      const probe = await fsProbe(w.folder);
      items.push({ w, count: probe.entries.length, missing: probe.missing,
                   error: probe.error, reason: probe.reason });
    }
    // 返回给保存/迁移流程：失败提示要在最后一起给出，不能被「设置已保存」覆盖
    const result = {
      total: items.length, checked: 0, migrated: 0, kept: 0, failed: [],
      missing: items.filter((it) => it.missing).map((it) => ({ name: wsNameText(it.w), folder: it.w.folder })),
      cancelled: false,
    };
    if (!items.length) return result;
    const body = '<div class="dlg-tip">' +
      I18N.t("这些工作区不在新总工作区下。勾选的会移动目录；不勾选的保留原路径，标记为「旧路径」。") + '</div>' +
      items.map((it, i) => {
        // 源目录不存在时后端可能回落 home：不能把 entries.length 当真实项数
        const count = it.missing ? I18N.t("目录不存在") : I18N.t("{n} 项", { n: it.count });
        const warn = it.missing
          ? `<span class="hintx" style="margin:0;color:var(--amber)" title="${esc(it.reason || I18N.t("目录不存在"))}">⚠ ${esc(I18N.t("目录不存在，默认不迁移"))}</span>`
          : `<span class="hintx" style="margin:0">${esc(it.w.folder)}</span>`;
        return `<label class="dlg-tip" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">` +
          `<input type="checkbox" data-mv="${i}"${it.missing ? "" : " checked"}> ${esc(wsNameText(it.w))} · ${count}` +
          warn + `</label>`;
      }).join("");
    const box = await dialog({
      title: I18N.t("迁移工作区"),
      body,
      ok: I18N.t("迁移勾选的"),
      cancel: I18N.t("都不迁移"),
      onOpen(b, close) {
        b.querySelector("[data-yes]").onclick = () => {
          const ids = Array.from(b.querySelectorAll("[data-mv]:checked")).map((x) => Number(x.dataset.mv));
          close({ ids });
        };
      },
    });
    if (!box) { result.cancelled = true; return result; }
    const ids = Array.isArray(box.ids) ? box.ids : [];
    result.checked = ids.length;
    for (let i = 0; i < items.length; i++) {
      const it = items[i];
      if (!ids.includes(i)) { it.w.legacy = true; result.kept += 1; continue; }
      try {
        const sub = await uniqueSubdir(root, it.w.name);
        const dst = joinPath(root, sub);
        await postJSON("/api/fs/move", { src: it.w.folder, dst });
        it.w.folder = dst;
        it.w.legacy = false;
        result.migrated += 1;
      } catch (e) {
        it.w.legacy = true;
        result.failed.push({ name: wsNameText(it.w), folder: it.w.folder,
                             message: String((e && e.message) || e) });
      }
    }
    return result;
  }

  // 设置里的「迁入旧路径工作区」入口：复用 migrateDialog，不影响正常保存流程
  async function migrateLegacyEntry(root) {
    const r = String(root || rootWorkspace() || "").trim();
    if (!r) { toast(I18N.t("请先设置总工作区")); return null; }
    if (!legacyWorkspaces(r).length) { toast(I18N.t("没有需要迁移的旧路径工作区")); return null; }
    const res = await migrateDialog(r);
    if (!res) return null;
    try { await persistWorkspaces(); } catch (e) {
      toast(I18N.t("保存失败：{msg}", { msg: e && e.message ? e.message : String(e) }));
      return null;
    }
    save();
    // 只刷新列表/标题，不重填设置表单（避免盖掉正在编辑、还没保存的内容）
    if (typeof renderWs === "function") renderWs();
    if (typeof renderConvs === "function") renderConvs();
    if (typeof renderHeader === "function") renderHeader();
    if (!res.total) { toast(I18N.t("没有需要迁移的旧路径工作区")); return res; }
    if (res.failed.length) {
      toast(migrationSummary(res, ""));
    } else if (res.migrated && res.cancelled) {
      toast(I18N.t("已迁移 {n} 个；其余保留旧路径", { n: res.migrated }));
    } else if (res.migrated) {
      toast(I18N.t("已迁移 {n} 个旧路径工作区", { n: res.migrated }));
    } else if (res.cancelled) {
      toast(I18N.t("未迁移旧路径工作区"));
    } else {
      toast(I18N.t("未选中任何工作区，已全部保留旧路径"));
    }
    return res;
  }

  async function createDefaultWorkspace(root) {
    // 目录名按当前语言；存储名写中文哨兵，显示层用 wsNameText 翻译
    const folderName = I18N.t("默认工作区");
    const sub = await uniqueSubdir(root, folderName);
    const dst = joinPath(root, sub);
    await ensureDir(dst);
    const w = newWs(window.LEGACY_DEFAULTS.wsDefault, dst);
    const prevWs = state.activeWs, prevConv = state.activeConv;
    state.workspaces.push(w);
    state.activeWs = w.id;
    state.activeConv = w.convs[0].id;
    try {
      await persistWorkspaces([w]);
    } catch (e) {
      state.workspaces = state.workspaces.filter((x) => x.id !== w.id);
      state.activeWs = prevWs;
      state.activeConv = prevConv;
      toast(I18N.t("创建默认工作区失败：{msg}", { msg: e && e.message ? e.message : String(e) }));
      throw e;
    }
    clearAttachments();   // 新工作区/新会话：旧会话的待发附件不能带过来
    return w;
  }

  async function applyRoot(root) {
    const clean = cleanRootPath(root);
    await ensureDir(clean);
    // 先经受校验接口落盘总工作区（/api/fs/move 才允许进入新根），再改内存状态
    const saved = await postWorkspaces({ rootWorkspace: clean });
    state.settings.rootWorkspace = (saved && saved.rootWorkspace) || clean;
    let migration = null;
    if (!state.workspaces.length) {
      await createDefaultWorkspace(clean);
    } else {
      // 旧数据里没设文件夹的工作区：补到根下
      for (const w of state.workspaces) {
        if (!w.folder) {
          const sub = await uniqueSubdir(clean, wsNameText(w) || w.name);
          const dst = joinPath(clean, sub);
          await ensureDir(dst);
          w.folder = dst;
          w.legacy = false;
        }
      }
      migration = await migrateDialog(clean);
    }
    state.workspaces.forEach((w) => { if (!w.convs.length) w.convs.push(newConv()); });
    await persistWorkspaces();
    save();
    renderAll();
    return migration || { total: 0, checked: 0, migrated: 0, kept: 0,
                          failed: [], missing: [], cancelled: false };
  }

  async function ensureRootAndMigrate() {
    let root = rootWorkspace();
    if (!root) {
      // 老配置 / 设置被清过：已经有工作区目录时从它的父目录恢复总工作区，
      // 不再每次进入页面都弹「选择总工作区」
      const inferred = rootFromWorkspaces();
      if (inferred) {
        try {
          const res = await postWorkspaces({ rootWorkspace: inferred });
          root = String((res && res.rootWorkspace) || inferred);
          state.settings.rootWorkspace = root;
        } catch (e) {
          toast(I18N.t("设置总工作区失败：{msg}", { msg: e && e.message ? e.message : String(e) }));
          root = "";
        }
      }
    }
    if (!root) {
      root = await askRoot("");
      if (!root) {
        toast(I18N.t("未设置总工作区，可稍后在设置里补选"));
        return false;
      }
      try {
        const migration = await applyRoot(root);
        const note = migrationSummary(migration, "");
        if (note) toast(note);
      } catch (e) {
        toast(I18N.t("设置总工作区失败：{msg}", { msg: e && e.message ? e.message : e }));
        return false;
      }
      return true;
    }
    if (!state.workspaces.length) {
      await createDefaultWorkspace(root);
    } else {
      for (const w of state.workspaces) {
        if (!w.folder) {
          const sub = await uniqueSubdir(root, w.name);
          const dst = joinPath(root, sub);
          await ensureDir(dst);
          w.folder = dst;
          w.legacy = false;
        } else {
          w.legacy = !isUnderRoot(w.folder, root);
        }
      }
      await persistWorkspaces();
    }
    state.workspaces.forEach((w) => { if (!w.convs.length) w.convs.push(newConv()); });
    save();
    return true;
  }

  async function createWorkspace(name) {
    let root = rootWorkspace();
    if (!root) {
      root = await askRoot("");
      if (!root) throw new Error(I18N.t("未设置总工作区"));
      const migration = await applyRoot(root);
      const note = migrationSummary(migration, "");
      if (note) toast(note);
      root = rootWorkspace();
    }
    // 存储名可能是中文哨兵（默认工作区/工作区），目录名按当前语言生成
    const sub = await uniqueSubdir(root, wsNameText({ name }) || name);
    const dst = joinPath(root, sub);
    await ensureDir(dst);
    const w = newWs(name, dst);
    const prevWs = state.activeWs, prevConv = state.activeConv;
    state.workspaces.push(w);
    state.activeWs = w.id;
    state.activeConv = w.convs[0].id;
    try {
      await persistWorkspaces([w]);
    } catch (e) {
      state.workspaces = state.workspaces.filter((x) => x.id !== w.id);
      state.activeWs = prevWs;
      state.activeConv = prevConv;
      toast(I18N.t("创建工作区失败：{msg}", { msg: e && e.message ? e.message : String(e) }));
      throw e;
    }
    clearAttachments();   // 新建工作区会切到新会话：旧会话的待发附件不能带过来
    save();
    renderAll();
    return w;
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.rootWorkspace = rootWorkspace;
  window.rootFromWorkspaces = rootFromWorkspaces;
  window.wsFolderName = wsFolderName;
  window.isFilesystemRoot = isFilesystemRoot;
  window.cleanRootPath = cleanRootPath;
  window.joinPath = joinPath;
  window.isUnderRoot = isUnderRoot;
  window.postJSON = postJSON;
  window.postWorkspaces = postWorkspaces;
  window.persistWorkspaces = persistWorkspaces;
  window.fsEntries = fsEntries;
  window.fsProbe = fsProbe;
  window.legacyWorkspaces = legacyWorkspaces;
  window.shortMsg = shortMsg;
  window.migrationSummary = migrationSummary;
  window.uniqueSubdir = uniqueSubdir;
  window.ensureDir = ensureDir;
  window.askRoot = askRoot;
  window.migrateDialog = migrateDialog;
  window.migrateLegacyEntry = migrateLegacyEntry;
  window.createDefaultWorkspace = createDefaultWorkspace;
  window.applyRoot = applyRoot;
  window.ensureRootAndMigrate = ensureRootAndMigrate;
  window.createWorkspace = createWorkspace;
})();
