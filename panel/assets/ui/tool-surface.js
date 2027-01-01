// tool-surface.js —— 控制台「工具和信任」的五维工具面编辑与保存
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  const TS_TIER_IDS = ["tier1", "tier2", "tier3"];
  const TS_LEGACY_TRUST = {
    conservative: "t1", standard: "t2", lenient: "t3", custom: "custom",
  };
  const TS_TRUST_LABELS = {
    t1: "T1 谨慎", t2: "T2 基础", t3: "T3 熟练", t4: "T4 充裕", custom: "自定义",
  };
  let tsDraft = null;
  let tsPreviewSeq = 0;
  let tsPreviewTimer = null;
  let tsPreviewSig = "";
  let tsBuiltRole = null;
  let tsBuiltSig = "";

  function tsToolRows() {
    const rows = (state.data && state.data.tools) || [];
    return rows.filter((x) => x && !x.meta);
  }

  function tsAllToolNames() {
    return tsToolRows().map((x) => String(x.name || "")).filter(Boolean);
  }

  function tsLegacyTrust(raw) {
    return TS_LEGACY_TRUST[String(raw || "").toLowerCase()] || "t2";
  }

  function tsIsLegacy(m) {
    return !(m && m.tool_dims && typeof m.tool_dims === "object");
  }

  // 当前卡的五维基线：新卡直接读 tool_dims；旧卡按 core.tool_card 的保真映射做镜像。
  function tsBaseDims(m) {
    const d = m && m.tool_dims;
    if (d && typeof d === "object") {
      return {
        source: String(d.source || "tlh"),
        mode: String(d.mode || "standard"),
        tier: TS_TIER_IDS.indexOf(String(d.tier || "")) >= 0 ? String(d.tier) : "tier2",
        trust: String(d.trust || tsLegacyTrust(m && m.trust)),
        permission: String(d.permission || m.tools_level || "off"),
        custom_tools: (Array.isArray(d.custom_tools) ? d.custom_tools : []).map(String),
        mcp_tools: (Array.isArray(d.mcp_tools) ? d.mcp_tools : []).map(String),
      };
    }
    const rawTier = String((m && m.tools_tier) || "").toLowerCase();
    const suggested = String((m && m.tools_tier_suggested) || "").toLowerCase();
    const tier = TS_TIER_IDS.indexOf(rawTier) >= 0 ? rawTier
      : (TS_TIER_IDS.indexOf(suggested) >= 0 ? suggested : "tier2");
    const names = new Set(tsAllToolNames());
    const allowed = Array.isArray(m && m.tools_allowed)
      ? m.tools_allowed.map(String).filter((n) => names.has(n))
      : Array.from(names);
    return {
      source: "tlh",
      mode: "custom",
      tier: tier,
      trust: tsLegacyTrust(m && m.trust),
      permission: String((m && m.tools_level) || "off"),
      custom_tools: allowed,
      mcp_tools: [],
    };
  }

  function tsRenderChecks(pickedNames) {
    const box = $("#tsCustomTools");
    if (!box) return;
    const names = tsAllToolNames();
    const picked = new Set(pickedNames || []);
    const sig = state.selected + "|" + names.join(",");
    if (tsBuiltRole === state.selected && tsBuiltSig === sig) {
      Array.from(box.querySelectorAll("input[data-ts-tool]")).forEach((el) => {
        if (document.activeElement === el) return;
        const want = picked.has(el.dataset.tsTool);
        if (el.checked !== want) el.checked = want;
      });
      return;
    }
    box.innerHTML = names.map((name) => '<label style="display:flex;gap:6px;align-items:center;font-size:12px">'
      + '<input type="checkbox" data-ts-tool="' + esc(name) + '"' + (picked.has(name) ? " checked" : "") + ">"
      + "<span>" + esc(name) + "</span></label>").join("");
    tsBuiltRole = state.selected;
    tsBuiltSig = sig;
  }

  function tsCollectDraft() {
    const m = trustCard();
    const base = tsBaseDims(m);
    const sourceEl = $("#tsSource");
    const modeEl = $("#tsMode");
    const tierEl = $("#tsTier");
    const permEl = $("#trustTools");
    const mcpEl = $("#tsMcpTools");
    const custom = [];
    document.querySelectorAll("#tsCustomTools input[data-ts-tool]").forEach((el) => {
      if (el.checked) custom.push(el.dataset.tsTool);
    });
    return {
      role: state.selected,
      source: sourceEl ? sourceEl.value : base.source,
      mode: modeEl ? modeEl.value : base.mode,
      tier: tierEl && tierEl.value ? tierEl.value : base.tier,
      trust: tsLegacyTrust(m && m.trust),
      permission: permEl ? permEl.value : base.permission,
      custom_tools: custom,
      mcp_tools: mcpEl
        ? mcpEl.value.split(",").map((s) => s.trim()).filter(Boolean)
        : base.mcp_tools,
    };
  }

  function tsSetSelect(el, value) {
    if (!el) return;
    if (Array.from(el.options || []).some((o) => o.value === value)) el.value = value;
  }

  function tsSchedulePreview() {
    const d = tsCollectDraft();
    const sig = JSON.stringify([d.role, d.source, d.mode, d.tier, d.permission,
      d.custom_tools, d.mcp_tools]);
    if (sig === tsPreviewSig) return;
    tsPreviewSig = sig;
    if (tsPreviewTimer) clearTimeout(tsPreviewTimer);
    const seq = ++tsPreviewSeq;
    tsPreviewTimer = setTimeout(() => { tsPreviewNow(seq); }, 220);
  }

  async function tsPreviewNow(seq) {
    const role = state.selected;
    if (seq !== tsPreviewSeq || !role) return;
    const box = $("#tsPreview");
    if (box) {
      box.style.color = "";
      box.textContent = T("预览中…");
    }
    const d = tsCollectDraft();
    try {
      const j = await api("/api/trust/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          model: role, tools_source: d.source, tools_mode: d.mode,
          tools_tier: d.tier, tools_level: d.permission,
          tools_custom: d.custom_tools, tools_mcp: d.mcp_tools,
        }),
      });
      if (seq !== tsPreviewSeq || state.selected !== role || !box) return;
      const names = Array.isArray(j.tool_names) ? j.tool_names : [];
      box.style.color = "";
      box.textContent = names.length
        ? T("将解析为 {n} 个工具：{names}", { n: names.length, names: names.join("、") })
        : T("预览为空：这张卡不会向模型暴露任何工具");
      if (j.legacy) box.textContent += " " + T("（预览含旧卡保真映射）");
    } catch (e) {
      if (seq !== tsPreviewSeq || state.selected !== role) return;
      if (box) {
        box.style.color = "var(--red)";
        box.textContent = T("预览失败：{msg}", { msg: e.message });
      }
    }
  }

  function renderToolSurface(m) {
    if (!m) return;
    if (tsDraft && tsDraft.role !== state.selected) tsDraft = null;
    const base = tsBaseDims(m);
    if (tsDraft) tsDraft.trust = base.trust;
    const legacy = tsIsLegacy(m);
    const cur = tsDraft || base;
    const sourceEl = $("#tsSource");
    const modeEl = $("#tsMode");
    const tierEl = $("#tsTier");
    tsSetSelect(sourceEl, cur.source);
    tsSetSelect(modeEl, cur.mode);
    tsSetSelect(tierEl, cur.tier);
    const isMcp = cur.source === "mcp";
    const isCustom = cur.mode === "custom";
    if (modeEl) modeEl.disabled = isMcp;
    if (tierEl) tierEl.disabled = isMcp || isCustom;
    const customBox = $("#tsCustomBox");
    if (customBox) customBox.style.display = !isMcp && isCustom ? "block" : "none";
    const mcpBox = $("#tsMcpBox");
    if (mcpBox) mcpBox.style.display = isMcp ? "block" : "none";
    const mcpEl = $("#tsMcpTools");
    if (mcpEl && document.activeElement !== mcpEl) {
      mcpEl.value = (cur.mcp_tools || []).join(", ");
    }
    tsRenderChecks(cur.custom_tools);
    const legacyBox = $("#legacyTierBox");
    if (legacyBox) legacyBox.style.display = legacy ? "" : "none";
    const legacyNote = $("#tsLegacyNote");
    if (legacyNote) {
      legacyNote.textContent = legacy
        ? T("旧卡（兼容模式）：当前仍按旧「工具等级」+ 清单运行；保存下方五维设置后切换为新字段并启用五维解析。")
        : T("当前：新五维卡片（工具面由下方设置解析）。");
    }
    const trustInfo = $("#tsTrustInfo");
    if (trustInfo) {
      trustInfo.textContent = T("信任档：{trust}（由上方信任等级映射）· 权限上限：{perm}", {
        trust: T(TS_TRUST_LABELS[cur.trust] || cur.trust),
        perm: T(TRUST_TOOLS_TEXT[cur.permission] || cur.permission),
      });
    }
    if (window.TLSelect && typeof TLSelect.sync === "function") {
      [sourceEl, modeEl, tierEl, $("#trustTools")].forEach((el) => {
        if (el) TLSelect.sync(el);
      });
    }
    tsSchedulePreview();
  }

  function tsOnChange() {
    tsDraft = tsCollectDraft();
    renderToolSurface(trustCard());
  }

  async function tsSave() {
    const m = trustCard();
    if (!m || !m.exists) {
      toast(T("先选一张有模型文件的卡"), true);
      return;
    }
    const d = tsCollectDraft();
    if (tsIsLegacy(m) && !confirm(T("旧卡保存后会切换为新五维字段，并按上方预览的工具面运行。确定保存？"))) {
      return;
    }
    try {
      await api("/api/trust", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          model: state.selected,
          tools_source: d.source,
          tools_mode: d.mode,
          tools_tier: d.tier,
          tools_level: d.permission,
          tools_custom: d.custom_tools,
          tools_mcp: d.mcp_tools,
        }),
      });
      tsDraft = null;
      tsPreviewSig = "";
      await refresh();
      toast(T("五维工具设置已保存"));
    } catch (e) {
      toast(e.message, true);
    }
  }

  ["#tsSource", "#tsMode", "#tsTier"].forEach((id) => {
    const el = $(id);
    if (el) el.addEventListener("change", tsOnChange);
  });
  const tsCustomToolsBox = $("#tsCustomTools");
  if (tsCustomToolsBox) tsCustomToolsBox.addEventListener("change", tsOnChange);
  const tsMcpInput = $("#tsMcpTools");
  if (tsMcpInput) {
    tsMcpInput.addEventListener("input", () => {
      tsDraft = tsCollectDraft();
      tsSchedulePreview();
    });
  }
  const tsPermSelect = $("#trustTools");
  if (tsPermSelect) {
    tsPermSelect.addEventListener("change", () => {
      tsDraft = tsCollectDraft();
      tsSchedulePreview();
    });
  }
  const tsSaveBtn = $("#tsSave");
  if (tsSaveBtn) tsSaveBtn.addEventListener("click", tsSave);
  if (window.TLSelect) {
    ["#tsSource", "#tsMode", "#tsTier"].forEach((id) => {
      const el = $(id);
      if (el) TLSelect.enhance(el);
    });
  }
