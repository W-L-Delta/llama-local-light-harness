// my-tools-actions.js —— 「我的工具」列表管理动作：复制、打开文件夹、在自定义模式中使用。
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
(function () {
  "use strict";

  function ui() {
    return window.MyToolsUI || {};
  }

  async function copyTool(name) {
    const ctx = ui();
    if (typeof ctx.setError === "function") ctx.setError("");
    try {
      const data = await api("/api/custom-tools/get", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name, include_source: true }),
      });
      if (!data || !data.tool) throw new Error(T("读取工具失败"));
      const base = window.MyToolsCore.fromTool(data.tool, { copy: true });
      base.name = window.MyToolsCore.uniqueName(
        data.tool.name, typeof ctx.knownNames === "function" ? ctx.knownNames() : [], "copy");
      if (typeof ctx.setHint === "function") {
        ctx.setHint(T("已复制工具并打开新建表单：{name}。请确认名称后保存。", { name: base.name }));
      }
      if (typeof ctx.openPreset === "function") {
        ctx.openPreset(base, "copy", String(data.tool.source_code || ""));
      }
    } catch (err) {
      if (typeof ctx.setError === "function") ctx.setError(apiErrorText(err));
    }
  }

  async function openToolFolder(name) {
    const ctx = ui();
    try {
      await api("/api/custom-tools/open-folder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name }),
      });
      if (typeof ctx.setError === "function") ctx.setError("");
      if (typeof ctx.setHint === "function") {
        ctx.setHint(T("已在文件管理器中打开工具文件夹"));
      }
    } catch (err) {
      if (typeof ctx.setHint === "function") ctx.setHint("");
      if (typeof ctx.setError === "function") ctx.setError(apiErrorText(err));
    }
  }

  async function useInCustomMode(name) {
    const ctx = ui();
    const tool = typeof ctx.findTool === "function" ? ctx.findTool(name) : null;
    if (!tool) {
      if (typeof ctx.setError === "function") {
        ctx.setError(T("未找到工具：{name}", { name: name }));
      }
      return;
    }
    if (typeof ctx.setError === "function") ctx.setError("");
    if (typeof trustCard !== "function" || typeof tsCollectDraft !== "function"
      || typeof state === "undefined" || !state) {
      if (typeof ctx.setError === "function") {
        ctx.setError(T("工具面编辑器未加载，无法切换当前卡"));
      }
      return;
    }
    const card = trustCard();
    if (!card || !card.exists) {
      if (typeof ctx.setError === "function") ctx.setError(T("先选一张有模型文件的卡"));
      return;
    }
    const role = String(state.selected || "");
    const draft = tsCollectDraft();
    const names = [];
    (Array.isArray(draft.custom_tools) ? draft.custom_tools : []).forEach((item) => {
      const picked = String(item || "");
      if (picked && names.indexOf(picked) < 0) names.push(picked);
    });
    if (names.indexOf(name) < 0) names.push(name);
    const fromMcp = String(draft.source || "tlh") === "mcp";
    if (!tool.enabled) {
      if (!confirm(T("工具 {name} 当前已停用。启用它并把当前卡切换到自定义模式？", {
        name: name,
      }))) return;
    }
    if (fromMcp) {
      if (!confirm(T("当前卡「{role}」的来源是 MCP。切到 TLH 自定义模式后，MCP 工具面会被整卡替换。确认切换来源？", {
        role: role,
      }))) return;
    }
    if (!confirm(T("将当前卡「{role}」切换为自定义模式并勾选 {name}？只改这张卡；权限上限、信任档与预算保持当前值，不会自动放宽。", {
      role: role, name: name,
    }))) return;
    const list = $("#myToolsList");
    if (list) list.setAttribute("aria-busy", "true");
    try {
      if (!tool.enabled) {
        await api("/api/custom-tools/set-enabled", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: name, enabled: true }),
        });
        if (typeof ctx.reloadTools === "function") await ctx.reloadTools();
      }
      await api("/api/trust", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          model: role,
          tools_source: "tlh",
          tools_mode: "custom",
          tools_tier: draft.tier,
          tools_level: draft.permission,
          tools_custom: names,
          tools_mcp: draft.mcp_tools,
          max_active_ms: draft.max_active_ms,
          max_total_tokens: draft.max_total_tokens,
        }),
      });
      if (typeof tsDraft !== "undefined") tsDraft = null;
      if (typeof tsPreviewSig !== "undefined") tsPreviewSig = "";
      if (typeof refresh === "function") await refresh();
      if (String(state.selected || "") !== role) {
        if (typeof ctx.setHint === "function") {
          ctx.setHint(T("当前卡已切换，但选中卡已变化；请重新选择原卡后确认"));
        }
        return;
      }
      const saved = trustCard();
      const savedDims = saved && saved.tool_dims && typeof saved.tool_dims === "object"
        ? saved.tool_dims : {};
      const perm = String(savedDims.permission || draft.permission || "off");
      if (perm !== "full") {
        const labels = typeof TRUST_TOOLS_TEXT !== "undefined" ? TRUST_TOOLS_TEXT : {};
        const permLabel = T(labels[perm] || perm);
        if (typeof ctx.setHint === "function") {
          ctx.setHint(T("已把当前卡切到自定义模式并勾选 {name}；权限上限仍为「{perm}」，未自动放宽。自定义工具需要「可执行」权限上限。", {
            name: name, perm: permLabel,
          }));
        }
      } else if (typeof ctx.setHint === "function") {
        ctx.setHint(T("已把当前卡切到自定义模式并勾选 {name}；权限上限、信任档与预算保持原值。", {
          name: name,
        }));
      }
      if (typeof tsOpenCustomPicker === "function") tsOpenCustomPicker();
    } catch (err) {
      if (typeof ctx.setHint === "function") ctx.setHint("");
      if (typeof ctx.setError === "function") ctx.setError(apiErrorText(err));
    } finally {
      if (list) list.setAttribute("aria-busy", "false");
    }
  }

  function apiErrorText(err) {
    const body = err && err.body;
    const rows = body && Array.isArray(body.errors) ? body.errors : [];
    const parts = [];
    rows.forEach((row) => {
      const field = String((row && row.field) || "");
      const msg = String((row && row.message) || "");
      if (field || msg) parts.push(field ? field + "：" + msg : msg);
    });
    if (parts.length) return parts.join("；");
    return String((body && body.error) || (err && err.message) || err);
  }

  window.MyToolsActions = {
    copyTool: copyTool,
    openToolFolder: openToolFolder,
    useInCustomMode: useInCustomMode,
  };
})();
