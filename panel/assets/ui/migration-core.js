// migration-core.js —— 配置 schema 迁移预检的纯展示数据（无 DOM、无网络）
// 说明：兼容现有 /api/config/migrate 的 ok/changed/sections/plan/notes，
// 同时消费扩展字段 cards/tools/warnings/backup/verification；缺字段时降级展示。
(function () {
  "use strict";

  function migcText(value) {
    return String(value == null ? "" : value);
  }

  function migcValueText(value) {
    if (value === null || value === undefined) return "";
    if (typeof value === "string") return value;
    if (typeof value === "number" || typeof value === "boolean") return String(value);
    try {
      return JSON.stringify(value);
    } catch (e) {
      return String(value);
    }
  }

  function migcStringList(value) {
    if (Array.isArray(value)) {
      return value.map(migcValueText).filter((s) => s !== "");
    }
    if (typeof value === "string") return value ? [value] : [];
    if (value === null || value === undefined) return [];
    return [migcValueText(value)];
  }

  function migcNameList(value) {
    if (Array.isArray(value)) {
      return value.map(migcValueText).filter((s) => s !== "");
    }
    if (value && typeof value === "object") {
      return Object.keys(value).map((key) => migcText(key) + " → " + migcValueText(value[key]))
        .filter((s) => s !== "");
    }
    if (value === null || value === undefined || value === "") return [];
    return [migcValueText(value)];
  }

  function migcRefView(item) {
    const raw = item && typeof item === "object" ? item : {};
    return {
      role: migcText(raw.role),
      section: migcText(raw.section),
      field: migcText(raw.field),
      old: migcValueText(raw.old),
      new: migcValueText(raw.new),
      kind: migcText(raw.kind),
      status: migcText(raw.status),
      note: migcText(raw.note),
    };
  }

  function migcMixedList(value) {
    if (Array.isArray(value)) {
      return value.map((item) => (item && typeof item === "object"
        ? migcRefView(item) : migcValueText(item)))
        .filter((item) => item !== "" && item !== null && item !== undefined);
    }
    if (value && typeof value === "object") {
      return Object.keys(value).map((key) => migcText(key) + " → " + migcValueText(value[key]));
    }
    if (value === null || value === undefined || value === "") return [];
    return [migcValueText(value)];
  }

  function migcFieldRows(fields) {
    if (Array.isArray(fields)) {
      return fields.map((item) => {
        const raw = item && typeof item === "object" ? item : {};
        return {
          key: migcText(raw.key),
          old: migcValueText(raw.old),
          new: migcValueText(raw.new),
          status: migcText(raw.status),
        };
      }).filter((row) => row.key || row.new !== "" || row.old !== "");
    }
    if (fields && typeof fields === "object") {
      return Object.keys(fields).map((key) => ({
        key: migcText(key), old: "", new: migcValueText(fields[key]), status: "",
      }));
    }
    return [];
  }

  function migcSurfaceView(raw) {
    if (!raw || typeof raw !== "object") return null;
    const changed = raw.changed === null || raw.changed === undefined ? null : !!raw.changed;
    return {
      before: migcNameList(raw.before),
      after: migcNameList(raw.after),
      added: migcNameList(raw.added),
      removed: migcNameList(raw.removed),
      changed: changed,
      known: raw.known !== false,
      message: migcText(raw.message),
    };
  }

  function migcSetView(raw) {
    if (!raw || typeof raw !== "object") return null;
    return {
      ids: migcNameList(raw.ids),
      preserved: migcNameList(raw.preserved),
      removed: migcNameList(raw.removed),
      added: migcNameList(raw.added),
      missing: migcNameList(raw.missing),
    };
  }

  function migcToolView(raw) {
    if (!raw || typeof raw !== "object") return null;
    const references = (Array.isArray(raw.references) ? raw.references : [])
      .map(migcRefView);
    return {
      cardKind: migcText(raw.cardKind),
      converted: raw.converted === true,
      references: references,
      surface: migcSurfaceView(raw.surface),
      aliases: migcMixedList(raw.aliases),
      renamed: migcMixedList(raw.renamed),
      deleted: migcMixedList(raw.deleted),
      invalid: migcMixedList(raw.invalid),
      unresolved: migcMixedList(raw.unresolved),
      injectedExternal: migcMixedList(raw.injectedExternal),
      custom: migcSetView(raw.custom),
      mcp: migcSetView(raw.mcp),
      warnings: migcStringList(raw.warnings),
    };
  }

  function migcToolsPending(view) {
    if (!view) return false;
    if ((view.references || []).some((row) => row.status && row.status !== "kept")) return true;
    if (view.surface && view.surface.changed === true) return true;
    const lists = ["renamed", "deleted", "invalid", "unresolved"];
    return lists.some((key) => Array.isArray(view[key]) && view[key].length > 0);
  }

  function migcDescribePreview(data) {
    const src = data && typeof data === "object" ? data : {};
    const plan = src.plan && typeof src.plan === "object" ? src.plan : {};
    const sectionSet = new Set();
    (Array.isArray(src.sections) ? src.sections : []).forEach((s) => {
      const text = migcText(s);
      if (text) sectionSet.add(text);
    });
    Object.keys(plan).forEach((s) => sectionSet.add(migcText(s)));
    const sections = Array.from(sectionSet).sort();
    const planRows = [];
    sections.forEach((section) => {
      const fields = plan[section];
      if (!fields || typeof fields !== "object") return;
      Object.keys(fields).forEach((key) => {
        planRows.push({ section: section, key: migcText(key), value: migcValueText(fields[key]) });
      });
    });
    const notes = migcStringList(src.notes);
    const warnings = [];
    const addWarnings = (value) => {
      migcStringList(value).forEach((text) => {
        if (text && warnings.indexOf(text) < 0) warnings.push(text);
      });
    };
    addWarnings(src.warnings);
    const cards = (Array.isArray(src.cards) ? src.cards : []).map((item) => {
      const raw = item && typeof item === "object" ? item : {};
      const view = {
        role: migcText(raw.role),
        section: migcText(raw.section || raw.role),
        oldSchemaVersion: migcValueText(raw.oldSchemaVersion),
        newSchemaVersion: migcValueText(raw.newSchemaVersion),
        schemaChanged: raw.schemaChanged === true,
        schemaVersionRaw: migcValueText(raw.schemaVersionRaw),
        schemaVersionValid: raw.schemaVersionValid !== false,
        fields: migcFieldRows(raw.fields),
        warnings: migcStringList(raw.warnings),
        tools: migcToolView(raw.tools),
      };
      return view;
    });
    cards.forEach((card) => {
      addWarnings(card.warnings);
      if (card.tools) addWarnings(card.tools.warnings);
    });
    const tools = migcToolView(src.tools);
    if (tools) addWarnings(tools.warnings);
    const backupRaw = src.backup && typeof src.backup === "object" ? src.backup : null;
    const backup = backupRaw ? {
      required: !!backupRaw.required,
      performed: !!backupRaw.performed,
      directory: migcText(backupRaw.directory),
      path: migcText(backupRaw.path),
      verified: backupRaw.verified === true ? true
        : (backupRaw.verified === false ? false : null),
      rollback: migcText(backupRaw.rollback),
      error: migcText(backupRaw.error),
    } : null;
    if (backup && backup.error) addWarnings(backup.error);
    const verifyRaw = src.verification && typeof src.verification === "object" ? src.verification : null;
    const verification = verifyRaw ? {
      performed: !!verifyRaw.performed,
      ok: verifyRaw.ok !== false,
      errors: migcStringList(verifyRaw.errors),
      checks: verifyRaw.checks && typeof verifyRaw.checks === "object" ? verifyRaw.checks : null,
      secretRefFields: migcNameList(verifyRaw.secretRefFields),
    } : null;
    const pending = planRows.length > 0
      || cards.some((card) => card.schemaChanged || card.fields.length > 0 || migcToolsPending(card.tools))
      || migcToolsPending(tools);
    return {
      ok: src.ok !== false,
      changed: src.changed === true,
      pending: pending,
      sections: sections,
      planRows: planRows,
      notes: notes,
      warnings: warnings,
      cards: cards,
      tools: tools,
      backup: backup,
      verification: verification,
    };
  }

  function migcDetectLegacy(data) {
    const models = data && data.models && typeof data.models === "object" ? data.models : {};
    const rows = [];
    Object.keys(models).forEach((role) => {
      const m = models[role] && typeof models[role] === "object" ? models[role] : {};
      const hasVersion = m.schema_version !== undefined && m.schema_version !== null
        && m.schema_version !== "";
      const hasFlag = typeof m.schema_needs_migration === "boolean";
      if (!hasVersion && !hasFlag) return;
      const versionRaw = Number(m.schema_version);
      const supportedRaw = Number(m.schema_supported_version);
      const version = Number.isFinite(versionRaw) ? versionRaw : 1;
      const supported = Number.isFinite(supportedRaw) ? supportedRaw : 2;
      const needs = m.schema_needs_migration === true || version < supported;
      if (!needs) return;
      rows.push({
        role: migcText(m.role || role),
        label: migcText(m.label || m.role || role),
        version: version,
        supported: supported,
      });
    });
    rows.sort((a, b) => (a.role < b.role ? -1 : (a.role > b.role ? 1 : 0)));
    return { needs: rows.length > 0, count: rows.length, rows: rows };
  }

  window.TLConfigMigrationCore = {
    detectLegacy: migcDetectLegacy,
    describePreview: migcDescribePreview,
    valueText: migcValueText,
  };
})();
