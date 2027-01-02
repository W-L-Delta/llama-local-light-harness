// migration.js —— 控制台配置 schema 迁移预检与显式应用
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
// 页面加载只读 /api/state 做检测；不会自动 POST、不会自动迁移。
// 只读预检与应用都调用既有的 /api/config/migrate（应用带 apply=true）。

  const MIG_STATUS_TEXT = {
    kept: "保留", renamed: "已改名", deduplicated: "已去重",
    ignored: "已忽略", unresolved: "未解析",
  };
  let migPreviewData = null;
  let migPreviewDesc = null;
  let migPreviewWasApply = false;
  let migBusy = false;
  let migUiSig = "";
  let migPreviewSig = "";

  function migSetBusy(busy) {
    migBusy = !!busy;
    const dryEl = $("#migrationDryRun");
    const applyEl = $("#migrationApply");
    if (dryEl) dryEl.disabled = migBusy;
    if (applyEl) applyEl.disabled = migBusy;
  }

  function migSetError(message) {
    const el = $("#migrationError");
    if (!el) return;
    el.textContent = message || "";
    el.hidden = !message;
    el.classList.toggle("hidden", !message);
  }

  function migStatusText(status) {
    const raw = String(status == null ? "" : status);
    if (!raw) return "";
    return T(MIG_STATUS_TEXT[raw] || raw);
  }

  function migListItemText(item) {
    if (!item || typeof item !== "object") return String(item == null ? "" : item);
    const from = item.old || item.field || "";
    const to = item.new || "";
    let text = from;
    if (to && to !== from) text = from ? (from + " → " + to) : to;
    if (!text) text = item.field || item.role || item.section || "";
    if (item.status) text += " [" + migStatusText(item.status) + "]";
    if (item.note) text += " (" + T(String(item.note)) + ")";
    return text;
  }

  function migWarningsHtml(list) {
    const rows = (Array.isArray(list) ? list : []).filter(Boolean);
    if (!rows.length) return "";
    return rows.map((item) => '<div class="migration-row">⚠ ' + esc(T(String(item))) + "</div>").join("");
  }

  function migFieldsHtml(fields) {
    return (Array.isArray(fields) ? fields : []).map((field) => {
      const oldText = field.old ? esc(T(String(field.old))) : "—";
      const newText = field.new !== "" ? esc(T(String(field.new))) : "—";
      return '<div class="migration-row"><code>' + esc(field.key) + "</code> "
        + '<span class="tm-old">' + oldText + "</span> → "
        + '<span class="tm-new">' + newText + "</span>"
        + (field.status ? ' <span class="hint">' + esc(migStatusText(field.status)) + "</span>" : "")
        + "</div>";
    }).join("");
  }

  function migSurfaceHtml(surface) {
    if (!surface) return "";
    const rows = [];
    if (surface.before.length || surface.after.length) {
      rows.push('<div class="migration-row"><b>' + esc(T("工具面")) + "</b> "
        + esc(T("迁移前")) + "：" + esc(surface.before.join("、") || "—")
        + " · " + esc(T("迁移后")) + "：" + esc(surface.after.join("、") || "—") + "</div>");
    }
    if (surface.added.length) {
      rows.push('<div class="migration-row">' + esc(T("新增工具")) + "：" + esc(surface.added.join("、")) + "</div>");
    }
    if (surface.removed.length) {
      rows.push('<div class="migration-row">' + esc(T("移除工具")) + "：" + esc(surface.removed.join("、")) + "</div>");
    }
    if (surface.message) rows.push('<div class="hint">' + esc(T(surface.message)) + "</div>");
    if (surface.changed === null) {
      rows.push('<div class="hint">' + esc(T("工具面变化：无法确定")) + "</div>");
    } else if (surface.changed === true) {
      rows.push('<div class="hint warn">' + esc(T("工具面会变化，请核对上面的工具清单。")) + "</div>");
    } else if (surface.changed === false && surface.known) {
      rows.push('<div class="hint">' + esc(T("工具面不变")) + "</div>");
    }
    return rows.join("");
  }

  function migSetHtml(set, label) {
    if (!set) return "";
    const parts = [];
    if (set.ids.length) parts.push(T("清单：{names}", { names: set.ids.join("、") }));
    if (set.preserved.length) parts.push(T("保留：{names}", { names: set.preserved.join("、") }));
    if (set.removed.length) parts.push(T("移除：{names}", { names: set.removed.join("、") }));
    if (set.added.length) parts.push(T("新增：{names}", { names: set.added.join("、") }));
    if (set.missing.length) parts.push(T("缺失：{names}", { names: set.missing.join("、") }));
    if (!parts.length) return "";
    return '<div class="migration-row"><b>' + esc(label) + "</b> " + esc(parts.join("；")) + "</div>";
  }

  function migToolsHtml(view) {
    if (!view) return "";
    const rows = [];
    if (view.surface) rows.push(migSurfaceHtml(view.surface));
    if (view.references.length) {
      rows.push('<div class="migration-row"><b>' + esc(T("工具引用")) + "</b></div>");
      view.references.forEach((ref) => {
        const field = ref.field || ref.old || "—";
        const to = ref.new || ref.old || "—";
        rows.push('<div class="migration-row"><code>' + esc(field) + "</code> → "
          + esc(T(to)) + ' <span class="hint">' + esc(migStatusText(ref.status)) + "</span>"
          + (ref.kind ? ' <span class="hint">' + esc(ref.kind) + "</span>" : "")
          + (ref.note ? ' <span class="hint">' + esc(T(ref.note)) + "</span>" : "") + "</div>");
      });
    }
    [["aliases", "别名"], ["renamed", "已改名"], ["deleted", "已删除"],
      ["invalid", "无效"], ["unresolved", "未解析"], ["injectedExternal", "外部注入"]]
      .forEach((item) => {
        const list = view[item[0]] || [];
        if (!list.length) return;
        rows.push('<div class="migration-row"><b>' + esc(T(item[1])) + "</b> "
          + esc(list.map(migListItemText).join("、")) + "</div>");
      });
    rows.push(migSetHtml(view.custom, T("自定义工具")));
    rows.push(migSetHtml(view.mcp, T("MCP 工具")));
    if (view.warnings.length) rows.push(migWarningsHtml(view.warnings));
    if (!rows.length) return "";
    return '<div class="migration-tools"><div class="migration-row"><b>'
      + esc(T("工具引用与工具面")) + "</b></div>" + rows.join("") + "</div>";
  }

  function migCardsHtml(desc) {
    const parts = [];
    if (desc.cards.length) {
      desc.cards.forEach((card) => {
        const role = card.role || card.section || "—";
        const schema = (card.oldSchemaVersion || card.newSchemaVersion)
          ? " · " + esc(T("schema {old}→{new}", {
            old: card.oldSchemaVersion || "—", new: card.newSchemaVersion || "—",
          }))
          : "";
        const badge = card.schemaChanged
          ? ' <span class="tm-badge tm-warn">' + esc(T("schema 升级")) + "</span>" : "";
        const convertBadge = card.tools && card.tools.converted
          ? ' <span class="tm-badge tm-warn">' + esc(T("旧卡转五维")) + "</span>" : "";
        parts.push('<div class="migration-card"><div class="migration-row"><b>' + esc(card.section || role)
          + "</b> <code>" + esc(role) + "</code>" + schema + badge + convertBadge + "</div>"
          + (card.fields.length ? migFieldsHtml(card.fields)
            : '<div class="hint">' + esc(T("没有字段变更")) + "</div>")
          + (card.warnings.length ? migWarningsHtml(card.warnings) : "")
          + (card.tools ? migToolsHtml(card.tools) : "")
          + "</div>");
      });
    } else if (desc.planRows.length) {
      const rows = desc.planRows.map((row) => '<div class="migration-row"><code>'
        + esc(row.section + "." + row.key) + "</code> → " + esc(T(row.value)) + "</div>").join("");
      parts.push('<div class="migration-card"><div class="migration-row"><b>'
        + esc(T("迁移计划（目标值）")) + "</b></div>" + rows
        + '<div class="hint">' + esc(T("后端未返回逐字段旧值，这里只展示计划写入的目标值；旧→新说明见 notes。"))
        + "</div></div>");
    }
    if (desc.notes.length) {
      parts.push('<div class="migration-card"><div class="migration-row"><b>'
        + esc(T("迁移说明")) + "</b></div>"
        + desc.notes.map((note) => '<div class="migration-row">' + esc(T(String(note))) + "</div>").join("")
        + "</div>");
    }
    return parts.join("");
  }

  function migBackupText(backup) {
    if (!backup) return "";
    const parts = [];
    if (backup.performed) {
      const where = backup.path || backup.directory;
      parts.push(where ? T("已备份：{path}", { path: where }) : T("已备份配置文件"));
      if (backup.verified === true) parts.push(T("备份已核验"));
      else if (backup.verified === false) parts.push(T("备份未通过核验"));
      else parts.push(T("备份核验：未提供"));
      if (backup.rollback) parts.push(T("回滚位置：{path}", { path: backup.rollback }));
    } else if (backup.required) {
      parts.push(T("应用前将先备份配置文件（当前未写入）"));
    } else {
      parts.push(T("本次无需备份（没有可写入的迁移项）"));
    }
    if (backup.error) parts.push(T("备份失败：{msg}", { msg: backup.error }));
    return parts.join(" · ");
  }

  function migVerifyText(verification) {
    if (!verification) return "";
    if (!verification.performed) return "";
    if (verification.ok) return T("迁移后核验：通过");
    const errors = verification.errors.length ? verification.errors.join("；") : "—";
    return T("迁移后核验：失败（{errors}）", { errors: errors });
  }

  function migSummaryText(desc) {
    if (migPreviewWasApply) {
      if (desc.changed) {
        return T("已应用迁移：{sections} 个配置段、{cards} 张卡；状态已刷新。", {
          sections: String(desc.sections.length), cards: String(desc.cards.length),
        });
      }
      return T("没有需要迁移的内容。");
    }
    if (desc.pending) {
      return T("预检发现可迁移项：{sections} 个配置段、{cards} 张卡；只读，未写入。", {
        sections: String(desc.sections.length), cards: String(desc.cards.length),
      });
    }
    return T("预检完成：未发现需要迁移的内容。");
  }

  function migRenderPreview() {
    const box = $("#migrationPreview");
    if (!box) return;
    const desc = migPreviewDesc;
    if (!desc) {
      box.hidden = true;
      return;
    }
    const lang = window.I18N && typeof window.I18N.getLang === "function" ? window.I18N.getLang() : "zh";
    const sig = JSON.stringify([lang, migPreviewWasApply, desc]);
    if (sig === migPreviewSig) return;
    migPreviewSig = sig;
    box.hidden = false;
    const summaryEl = $("#migrationSummary");
    if (summaryEl) summaryEl.textContent = migSummaryText(desc);
    const warningsEl = $("#migrationWarnings");
    if (warningsEl) warningsEl.innerHTML = migWarningsHtml(desc.warnings);
    const cardsEl = $("#migrationCards");
    if (cardsEl) cardsEl.innerHTML = migCardsHtml(desc);
    const toolsEl = $("#migrationTools");
    if (toolsEl) toolsEl.innerHTML = desc.tools
      ? '<div class="migration-row"><b>' + esc(T("工具引用与工具面（汇总）")) + "</b></div>"
        + migToolsHtml(desc.tools)
      : "";
    const backupEl = $("#migrationBackup");
    if (backupEl) backupEl.textContent = migBackupText(desc.backup);
    const verifyEl = $("#migrationVerify");
    if (verifyEl) verifyEl.textContent = migVerifyText(desc.verification);
  }

  function renderMigrationUi() {
    const core = window.TLConfigMigrationCore;
    if (!core) return;
    if (typeof state === "undefined" || !state || !state.data) return;
    const detect = core.detectLegacy(state.data);
    const lang = window.I18N && typeof window.I18N.getLang === "function" ? window.I18N.getLang() : "zh";
    const cardsText = detect.rows.map((row) => row.label + " v" + row.version + "→v" + row.supported)
      .join("、");
    const noticeText = detect.needs
      ? T("检测到旧 schema_version：{cards}。到「harness 功能（模型卡）→ 配置迁移」预检，不会自动写入。", {
        cards: cardsText,
      })
      : "";
    const detectText = detect.needs
      ? T("检测到 {n} 张旧 schema 配置卡：{cards}。不会自动迁移；先点「只读预检」查看差异。", {
        n: String(detect.count), cards: cardsText,
      })
      : T("未检测到旧 schema_version 配置卡（按当前状态判断）；可运行只读预检确认旧字段。");
    const statusText = detect.needs
      ? T("需迁移 {n} 张卡", { n: String(detect.count) }) : T("schema 已是最新");
    const sig = JSON.stringify([lang, detect, migBusy, noticeText, detectText, statusText]);
    if (sig === migUiSig) {
      migRenderPreview();
      return;
    }
    migUiSig = sig;
    const noticeEl = $("#migrationNotice");
    if (noticeEl) {
      noticeEl.textContent = noticeText;
      noticeEl.hidden = !detect.needs;
      noticeEl.classList.toggle("hidden", !detect.needs);
    }
    const detectEl = $("#migrationDetect");
    if (detectEl) detectEl.textContent = detectText;
    const statusEl = $("#migrationStatus");
    if (statusEl) statusEl.textContent = statusText;
    const cardEl = $("#migrationCard");
    if (cardEl) cardEl.classList.toggle("mig-detected", detect.needs);
    const dryEl = $("#migrationDryRun");
    if (dryEl) dryEl.disabled = migBusy;
    const applyEl = $("#migrationApply");
    if (applyEl) applyEl.disabled = migBusy;
    migRenderPreview();
  }

  async function migRunPreview() {
    migSetBusy(true);
    migSetError("");
    try {
      const j = await api("/api/config/migrate", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      migPreviewData = j;
      migPreviewDesc = window.TLConfigMigrationCore.describePreview(j);
      migPreviewWasApply = false;
      migPreviewSig = "";
      migRenderPreview();
      return j;
    } catch (e) {
      migPreviewData = null;
      migPreviewDesc = null;
      migPreviewSig = "";
      migRenderPreview();
      migSetError(T("迁移预检失败：{msg}", { msg: e.message }));
      throw e;
    } finally {
      migSetBusy(false);
      renderMigrationUi();
    }
  }

  async function migOnDryRun() {
    if (migBusy) return;
    try {
      await migRunPreview();
      toast(T("只读预检完成（未写入）"));
    } catch (e) {
      toast(T("迁移预检失败：{msg}", { msg: e.message }), true);
    }
  }

  async function migOnApply() {
    if (migBusy) return;
    migSetError("");
    if (!migPreviewDesc) {
      try {
        await migRunPreview();
      } catch (e) {
        toast(T("迁移预检失败：{msg}", { msg: e.message }), true);
        return;
      }
    }
    const desc = migPreviewDesc;
    if (!desc || !desc.pending) {
      toast(T("没有需要迁移的内容。"));
      return;
    }
    const warningText = desc.warnings.length
      ? "\n\n" + T("预检警告：{list}", { list: desc.warnings.join("；") }) : "";
    if (!confirm(T("应用配置迁移？\n\n应用前会先备份配置文件；不会自动重启服务。\n{detail}\n\n确定继续？", {
      detail: T("将写入 {sections} 个配置段、{cards} 张卡。", {
        sections: String(desc.sections.length), cards: String(desc.cards.length),
      }) + warningText,
    }))) return;
    migSetBusy(true);
    let verifyError = "";
    try {
      const j = await api("/api/config/migrate", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ apply: true }),
      });
      migPreviewData = j;
      migPreviewDesc = window.TLConfigMigrationCore.describePreview(j);
      migPreviewWasApply = true;
      migPreviewSig = "";
      migRenderPreview();
      if (j.verification && j.verification.performed && j.verification.ok === false) {
        const errors = Array.isArray(j.verification.errors) ? j.verification.errors.join("；") : "—";
        verifyError = T("迁移后核验失败：{errors}", { errors: errors || "—" });
      }
      try { await refresh(); } catch (e) { /* refresh 自己会提示 */ }
      if (verifyError) migSetError(verifyError);
      toast(j.changed === true ? T("配置迁移已应用（已备份）") : T("没有需要迁移的内容。"));
    } catch (e) {
      migSetError(T("迁移失败：{msg}", { msg: e.message }));
      toast(T("迁移失败：{msg}", { msg: e.message }), true);
    } finally {
      migSetBusy(false);
      renderMigrationUi();
    }
  }

  const migDryEl = $("#migrationDryRun");
  if (migDryEl) migDryEl.addEventListener("click", migOnDryRun);
  const migApplyEl = $("#migrationApply");
  if (migApplyEl) migApplyEl.addEventListener("click", migOnApply);
