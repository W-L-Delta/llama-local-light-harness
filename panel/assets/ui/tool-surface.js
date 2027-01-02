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
  let tsSurfaceCtxSig = "";
  let tsExtraSig = "";

  function tsToolRows() {
    const rows = (state.data && state.data.tools) || [];
    return rows.filter((x) => x && !x.meta);
  }

  function tsAllToolNames() {
    return tsToolRows().map((x) => String(x.name || "")).filter(Boolean);
  }

  function tsLegacyTrust(raw) {
    const text = String(raw || "").toLowerCase();
    if (text === "t1" || text === "t2" || text === "t3" || text === "t4") return text;
    return TS_LEGACY_TRUST[text] || "t2";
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
        extra_custom_tools: (Array.isArray(d.extra_custom_tools) ? d.extra_custom_tools : []).map(String),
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
      extra_custom_tools: [],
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
    // 卡面只显示摘要，真正的勾选在独立浮窗里；这里保留隐藏复选框作为保存读取源。
    box.innerHTML = names.map((name) => '<input type="checkbox" data-ts-tool="' + esc(name) + '"'
      + (picked.has(name) ? " checked" : "") + ">").join("");
    tsBuiltRole = state.selected;
    tsBuiltSig = sig;
  }

  function tsRenderCustomSummary(pickedNames) {
    const el = $("#tsCustomSummary");
    if (!el) return;
    const known = new Set(tsAllToolNames());
    const count = (pickedNames || []).map(String).filter((name) => known.has(name)).length;
    el.textContent = T("已选 {n} 个工具", { n: String(count) });
  }

  function tsExtraCandidates(mode, tier) {
    const core = window.TLToolPickerCore;
    if (!core || typeof core.customCandidates !== "function") return [];
    return core.customCandidates(tsToolRows(), mode, tier);
  }

  function tsRenderExtraChecks(candidates, pickedNames) {
    const box = $("#tsExtraCustomTools");
    if (!box) return;
    const picked = (pickedNames || []).map(String);
    const pickedSet = new Set(picked);
    const names = candidates.map((tool) => String(tool.name || ""));
    const keep = picked.filter((name) => names.indexOf(name) < 0);
    const sig = state.selected + "|" + names.join(",") + "|" + picked.join(",");
    if (tsExtraSig === sig) return;
    box.innerHTML = candidates.map((tool) => {
      const name = String(tool.name || "");
      return '<label class="ts-extra-row"><input type="checkbox" data-ts-extra-tool="' + esc(name) + '"'
        + (pickedSet.has(name) ? " checked" : "") + "><span>" + esc(String(tool.display_name || name))
        + " <code>" + esc(name) + "</code></span></label>";
    }).join("") + keep.map((name) => '<input type="hidden" data-ts-extra-keep value="'
      + esc(name) + '">').join("");
    tsExtraSig = sig;
  }

  function tsRenderExtraSummary(pickedNames) {
    const el = $("#tsExtraCustomSummary");
    if (!el) return;
    const known = new Set(tsAllToolNames());
    const count = (pickedNames || []).filter((name) => known.has(String(name))
      && String(name).indexOf("custom_") === 0).length;
    el.textContent = T("已显式启用 {n} 个自定义工具（只在声明支持当前用途包时生效）", {
      n: String(count),
    });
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
    const extra = [];
    document.querySelectorAll("#tsExtraCustomTools input[data-ts-extra-tool]").forEach((el) => {
      if (el.checked) extra.push(el.dataset.tsExtraTool);
    });
    document.querySelectorAll("#tsExtraCustomTools input[data-ts-extra-keep]").forEach((el) => {
      if (el.value && extra.indexOf(el.value) < 0) extra.push(el.value);
    });
    return {
      role: state.selected,
      source: sourceEl ? sourceEl.value : base.source,
      mode: modeEl ? modeEl.value : base.mode,
      tier: tierEl && tierEl.value ? tierEl.value : base.tier,
      trust: tsLegacyTrust(m && m.trust),
      permission: permEl ? permEl.value : base.permission,
      custom_tools: custom,
      extra_custom_tools: extra,
      mcp_tools: mcpEl
        ? mcpEl.value.split(",").map((s) => s.trim()).filter(Boolean)
        : base.mcp_tools,
      max_active_ms: Number(($("#tsMaxActiveMs") || {}).value || 0),
      max_total_tokens: Number(($("#tsMaxTotalTokens") || {}).value || 0),
    };
  }

  function tsApplyCustomSelection(names) {
    tsRenderChecks(names || []);
    tsDraft = tsCollectDraft();
    renderToolSurface(trustCard());
  }

  function tsApplyExtraSelection(names) {
    const d = tsCollectDraft();
    const candidates = tsExtraCandidates(d.mode, d.tier);
    const namesNow = candidates.map((tool) => String(tool.name || ""));
    const keep = (d.extra_custom_tools || []).filter((name) => namesNow.indexOf(name) < 0);
    tsRenderExtraChecks(candidates, (names || []).concat(keep));
    tsDraft = tsCollectDraft();
    renderToolSurface(trustCard());
  }

  function tsOpenCustomPicker() {
    if (!window.TLToolPicker || typeof window.TLToolPicker.open !== "function") {
      toast(T("工具选择器未加载"), true);
      return;
    }
    const m = trustCard();
    if (!m || !m.exists) {
      toast(T("先选一张有模型文件的卡"), true);
      return;
    }
    const d = tsCollectDraft();
    if (d.source !== "tlh" || d.mode !== "custom") return;
    const tier = TS_TIER_IDS.indexOf(String(d.tier || "")) >= 0 ? String(d.tier) : "tier2";
    window.TLToolPicker.open({
      role: state.selected,
      source: d.source,
      mode: d.mode,
      tier: tier,
      tools: tsToolRows(),
      toolTiers: (state.data && state.data.toolTiers) || [],
      selected: d.custom_tools.slice(),
      trustLimits: m.trust_limits || {},
      onConfirm: function (names) { tsApplyCustomSelection(names); },
    });
  }

  function tsOpenExtraPicker() {
    if (!window.TLToolPicker || typeof window.TLToolPicker.open !== "function") {
      toast(T("工具选择器未加载"), true);
      return;
    }
    const m = trustCard();
    if (!m || !m.exists) {
      toast(T("先选一张有模型文件的卡"), true);
      return;
    }
    const d = tsCollectDraft();
    if (d.source !== "tlh" || d.mode === "custom") return;
    const tier = TS_TIER_IDS.indexOf(String(d.tier || "")) >= 0 ? String(d.tier) : "tier2";
    window.TLToolPicker.open({
      role: state.selected,
      source: d.source,
      mode: d.mode,
      tier: tier,
      tools: tsExtraCandidates(d.mode, tier),
      toolTiers: [],
      selected: d.extra_custom_tools.slice(),
      trustLimits: m.trust_limits || {},
      onConfirm: function (names) { tsApplyExtraSelection(names); },
    });
  }

  function tsSetSelect(el, value) {
    if (!el) return;
    if (Array.from(el.options || []).some((o) => o.value === value)) el.value = value;
  }

  function tsSchedulePreview() {
    const d = tsCollectDraft();
    const sig = JSON.stringify([d.role, d.source, d.mode, d.tier, d.permission,
      d.custom_tools, d.extra_custom_tools, d.mcp_tools]);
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
          tools_custom: d.custom_tools, tools_custom_extra: d.extra_custom_tools,
          tools_mcp: d.mcp_tools,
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
    const ctxSig = [state.selected, cur.source, cur.mode].join("|");
    if (tsSurfaceCtxSig && tsSurfaceCtxSig !== ctxSig
      && window.TLToolPicker && typeof window.TLToolPicker.isOpen === "function"
      && window.TLToolPicker.isOpen() && typeof window.TLToolPicker.close === "function") {
      // 切卡/来源/模式：丢弃浮窗里尚未确认的草稿，下次打开按新上下文重新初始化。
      window.TLToolPicker.close();
    }
    tsSurfaceCtxSig = ctxSig;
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
    const extraBox = $("#tsExtraCustomBox");
    if (extraBox) extraBox.style.display = !isMcp && !isCustom ? "block" : "none";
    if (!isMcp && !isCustom) {
      const extraPicked = Array.isArray(cur.extra_custom_tools) ? cur.extra_custom_tools : [];
      const candidates = tsExtraCandidates(cur.mode, cur.tier);
      tsRenderExtraChecks(candidates, extraPicked);
      tsRenderExtraSummary(extraPicked);
    }
    const mcpBox = $("#tsMcpBox");
    if (mcpBox) mcpBox.style.display = isMcp ? "block" : "none";
    const mcpEl = $("#tsMcpTools");
    if (mcpEl && document.activeElement !== mcpEl) {
      mcpEl.value = (cur.mcp_tools || []).join(", ");
    }
    tsRenderChecks(cur.custom_tools);
    tsRenderCustomSummary(cur.custom_tools);
    const legacyBox = $("#legacyTierBox");
    if (legacyBox) legacyBox.style.display = legacy ? "" : "none";
    const helpParts = [
      legacy
        ? T("旧卡（兼容模式）：当前仍按旧「工具等级」+ 清单运行；保存下方五维设置后切换为新字段并启用五维解析。")
        : T("当前：新五维卡片（工具面由下方设置解析）。"),
      T("信任档：{trust}（由上方信任等级映射）· 权限上限：{perm}", {
        trust: T(TS_TRUST_LABELS[cur.trust] || cur.trust),
        perm: T(TRUST_TOOLS_TEXT[cur.permission] || cur.permission),
      }),
      T("自定义模式下能力档仅作参考；MCP 来源整卡替换 TLH 工具面。"),
      T("自定义工具默认只在自定义模式；标准/办公/代码模式需在「自定义工具」中显式勾选，且只在其声明支持当前用途包与能力档时生效。"),
    ];
    if (isMcp) {
      helpParts.push(T("MCP 来源只使用已配置 server 的工具缓存；请先在下方管理 server 并勾选工具，再点「保存工具设置」。"));
    }
    const helpText = helpParts.join("\n");
    const helpEl = $("#tsHelp");
    if (helpEl) {
      helpEl.title = helpText;
      helpEl.setAttribute("data-tip", helpText);
      helpEl.setAttribute("aria-label", helpText);
    }
    const bma = $("#tsMaxActiveMs");
    if (bma && document.activeElement !== bma) bma.value = String(m.budget_max_active_ms || 0);
    const bmt = $("#tsMaxTotalTokens");
    if (bmt && document.activeElement !== bmt) bmt.value = String(m.budget_max_total_tokens || 0);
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
          tools_custom_extra: d.extra_custom_tools,
          tools_mcp: d.mcp_tools,
          max_active_ms: d.max_active_ms,
          max_total_tokens: d.max_total_tokens,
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
  const tsCustomPickBtn = $("#tsCustomPick");
  if (tsCustomPickBtn) tsCustomPickBtn.addEventListener("click", tsOpenCustomPicker);
  const tsExtraToolsBox = $("#tsExtraCustomTools");
  if (tsExtraToolsBox) tsExtraToolsBox.addEventListener("change", tsOnChange);
  const tsExtraPickBtn = $("#tsExtraCustomPick");
  if (tsExtraPickBtn) tsExtraPickBtn.addEventListener("click", tsOpenExtraPicker);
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

  // ---------------- 新建模型卡弹窗的五维字段 ----------------
  let nmSurfaceTierTouched = false;

  function applyNewCardTierSuggestion(tier) {
    if (TS_TIER_IDS.indexOf(String(tier || "")) < 0) return;
    const sel = document.querySelector("#nmTsTier");
    if (!sel) return;
    if (!nmSurfaceTierTouched) sel.value = tier;
    const hint = document.querySelector("#nmTsTierHint");
    if (hint) {
      const label = { tier1: "档 1", tier2: "档 2", tier3: "档 3" }[sel.value] || sel.value;
      hint.textContent = nmSurfaceTierTouched
        ? T("已手动选择；建卡后可在左栏「harness 功能（模型卡）」调整")
        : T("自动推荐：{label}；建卡后可在左栏「harness 功能（模型卡）」调整", { label: T(label) });
    }
    if (window.TLSelect && typeof TLSelect.sync === "function") TLSelect.sync(sel);
  }

  function initNewCardSurface(mask, trustCtl) {
    const box = mask && mask.querySelector("#nmSurfaceBox");
    if (!box) {
      return {
        source: () => "tlh", mode: () => "standard", tier: () => "tier2",
        permission: () => "off", customTools: () => [], mcpTools: () => "",
      };
    }
    const names = tsAllToolNames();
    box.innerHTML = `
      <div class="hint" style="margin:6px 0 2px">${esc(T("五维工具面"))}</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <label style="flex:1">${esc(T("来源"))}
          <select id="nmTsSource" style="width:100%;margin-top:0">
            <option value="tlh">${esc(T("TLH 内置与自定义工具"))}</option>
            <option value="mcp">${esc(T("MCP 工具"))}</option>
          </select>
        </label>
        <label style="flex:1">${esc(T("用途包"))}
          <select id="nmTsMode" style="width:100%;margin-top:0">
            <option value="standard">${esc(T("标准（通用）"))}</option>
            <option value="office">${esc(T("办公"))}</option>
            <option value="code">${esc(T("代码"))}</option>
            <option value="custom">${esc(T("自定义"))}</option>
          </select>
        </label>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <label style="flex:1">${esc(T("能力档"))}
          <select id="nmTsTier" style="width:100%;margin-top:0">
            <option value="tier1">${esc(T("档 1"))}</option>
            <option value="tier2">${esc(T("档 2"))}</option>
            <option value="tier3">${esc(T("档 3"))}</option>
          </select>
        </label>
        <label style="flex:1">${esc(T("权限上限"))}
          <select id="nmTsLevel" style="width:100%;margin-top:0">
            <option value="off">${esc(T("关闭"))}</option>
            <option value="read">${esc(T("只读"))}</option>
            <option value="write">${esc(T("可写"))}</option>
            <option value="full">${esc(T("可执行"))}</option>
          </select>
        </label>
      </div>
      <div class="hint" id="nmTsTierHint" style="margin:-4px 0 2px"></div>
      <div class="hint" style="margin:-4px 0 2px">${esc(T("新卡默认权限为「关闭」；需要显式选择后才能使用工具。"))}</div>
      <div id="nmTsCustomBox" style="display:none">
        <div class="hint">${esc(T("自定义工具清单"))}</div>
        <div id="nmTsCustomTools" style="display:grid;grid-template-columns:repeat(3,minmax(90px,1fr));gap:4px 8px;margin:4px 0;max-height:160px;overflow:auto"></div>
      </div>
      <div id="nmTsExtraCustomBox" style="display:none">
        <div class="hint">${esc(T("自定义工具（显式启用，仅当前用途包声明支持的项）"))}</div>
        <div id="nmTsExtraCustomTools" style="display:grid;grid-template-columns:repeat(2,minmax(120px,1fr));gap:4px 8px;margin:4px 0;max-height:160px;overflow:auto"></div>
      </div>
      <div id="nmTsMcpBox" style="display:none">
        <label>${esc(T("MCP 工具名（逗号分隔）"))}
          <input id="nmTsMcpTools" type="text" placeholder="mcp_tool_a, mcp_tool_b" style="width:100%">
        </label>
        <div class="hint">${esc(T("工具名由 MCP server 发现后缓存；建卡后可在左栏「harness 功能（模型卡）」里管理 server 与勾选。"))}</div>
      </div>`;
    const src = box.querySelector("#nmTsSource");
    const mode = box.querySelector("#nmTsMode");
    const tier = box.querySelector("#nmTsTier");
    const level = box.querySelector("#nmTsLevel");
    const customBox = box.querySelector("#nmTsCustomBox");
    const customTools = box.querySelector("#nmTsCustomTools");
    const extraBox = box.querySelector("#nmTsExtraCustomBox");
    const extraTools = box.querySelector("#nmTsExtraCustomTools");
    const extraPicked = new Set();
    const mcpBox = box.querySelector("#nmTsMcpBox");
    const mcpInput = box.querySelector("#nmTsMcpTools");
    const tierHint = box.querySelector("#nmTsTierHint");
    customTools.innerHTML = names.map((name) => '<label style="display:flex;gap:5px;align-items:center;font-size:12px">'
      + '<input type="checkbox" data-nm-ts-tool="' + esc(name) + '"><span>' + esc(name) + "</span></label>").join("");
    const renderExtra = () => {
      const candidates = tsExtraCandidates(mode.value, tier.value);
      extraTools.innerHTML = candidates.map((tool) => {
        const name = String(tool.name || "");
        return '<label style="display:flex;gap:5px;align-items:center;font-size:12px">'
          + '<input type="checkbox" data-nm-ts-extra="' + esc(name) + '"'
          + (extraPicked.has(name) ? " checked" : "") + "><span>" + esc(String(tool.display_name || name))
          + " <code>" + esc(name) + "</code></span></label>";
      }).join("");
    };
    extraTools.addEventListener("change", (ev) => {
      const el = ev.target;
      if (!el || !el.dataset || !el.dataset.nmTsExtra) return;
      if (el.checked) extraPicked.add(el.dataset.nmTsExtra);
      else extraPicked.delete(el.dataset.nmTsExtra);
    });
    nmSurfaceTierTouched = false;
    tier.value = (trustCtl && TS_TIER_IDS.indexOf(String(trustCtl.autoTier || "")) >= 0)
      ? trustCtl.autoTier : "tier2";
    const sync = () => {
      const isMcp = src.value === "mcp";
      const isCustom = mode.value === "custom";
      mode.disabled = isMcp;
      tier.disabled = isMcp || isCustom;
      customBox.style.display = !isMcp && isCustom ? "block" : "none";
      extraBox.style.display = !isMcp && !isCustom ? "block" : "none";
      renderExtra();
      mcpBox.style.display = isMcp ? "block" : "none";
      const label = { tier1: "档 1", tier2: "档 2", tier3: "档 3" }[tier.value] || tier.value;
      if (tierHint) {
        tierHint.textContent = nmSurfaceTierTouched
          ? T("已手动选择；建卡后可在左栏「harness 功能（模型卡）」调整")
          : T("自动推荐：{label}；建卡后可在左栏「harness 功能（模型卡）」调整", { label: T(label) });
      }
      if (window.TLSelect && typeof TLSelect.sync === "function") {
        [src, mode, tier, level].forEach((el) => { if (el) TLSelect.sync(el); });
      }
    };
    src.addEventListener("change", sync);
    mode.addEventListener("change", sync);
    tier.addEventListener("change", () => { nmSurfaceTierTouched = true; sync(); });
    if (window.TLSelect) {
      [src, mode, tier, level].forEach((el) => { if (el) TLSelect.enhance(el); });
    }
    sync();
    return {
      source: () => src.value,
      mode: () => mode.value,
      tier: () => tier.value,
      permission: () => level.value,
      customTools: () => Array.from(customTools.querySelectorAll("input[data-nm-ts-tool]"))
        .filter((el) => el.checked).map((el) => el.dataset.nmTsTool),
      extraCustomTools: () => tsExtraCandidates(mode.value, tier.value)
        .map((tool) => String(tool.name || "")).filter((name) => extraPicked.has(name)),
      mcpTools: () => mcpInput.value,
    };
  }
