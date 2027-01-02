// trust-matrix-core.js —— 工具信任矩阵的纯数据（无 DOM、无网络）
// 说明：只消费 /api/state 的 tools 与 trustPresets，以及当前卡的信任字段；
// 这里只做归一化、筛选与风险判定，不保存、不改写任何配置。
(function () {
  "use strict";

  const TMC_TIERS = ["t1", "t2", "t3", "t4"];
  const TMC_TIER_LABEL = { t1: "T1 谨慎", t2: "T2 基础", t3: "T3 熟练", t4: "T4 充裕" };
  const TMC_PERM_LABEL = { off: "关闭", read: "只读", write: "可写", full: "可执行" };
  const TMC_SOURCE_LABEL = { builtin: "TLH 内置", custom: "自定义", mcp: "MCP" };
  const TMC_PACK_MODES = ["standard", "office", "code"];
  const TMC_PACK_LABEL = { standard: "标准", office: "办公", code: "代码" };
  const TMC_WIDE_LIMIT = 30;     // 写/命令/需审批工具免询问达到此值视为明显放宽
  const TMC_OPEN_LIMIT = 200;    // 单工具接近不限（或负数=不限）
  const TMC_WIDE_MIN = 5;        // 至少这么多写/命令/需审批工具同时放宽才算大范围

  function tmcText(value) {
    return String(value == null ? "" : value);
  }

  function tmcNumber(value) {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }

  function tmcPackList(tool) {
    const tags = tool && tool.tags && typeof tool.tags === "object" ? tool.tags : {};
    const out = [];
    TMC_PACK_MODES.forEach((mode) => {
      const raw = tags[mode];
      const minTier = typeof raw === "boolean" ? 0 : Number(raw);
      if (Number.isInteger(minTier) && minTier >= 1 && minTier <= 3 && raw !== true) {
        out.push({ mode: mode, tier: minTier });
      }
    });
    return out;
  }

  function tmcSource(tool) {
    const name = tmcText(tool && tool.name).trim();
    const raw = tmcText(tool && tool.source).trim().toLowerCase();
    if (raw === "mcp") return "mcp";
    if (tool && tool.custom === true) return "custom";
    if (name.indexOf("custom_") === 0) return "custom";
    const origin = tmcText(tool && tool.origin).trim().toLowerCase();
    if (origin && origin !== "tlh" && origin !== "mcp") return "custom";
    return "builtin";
  }

  function tmcIsHighImpact(tool) {
    const level = tmcText(tool && tool.level).trim().toLowerCase();
    return !!(tool && tool.approval) || level === "write" || level === "full";
  }

  function tmcCustomSelectable(tool, source) {
    if (!tool || tool.meta) return false;
    if (tool.enabled === false) return false;
    return source !== "mcp";
  }

  function tmcCount(limits, name) {
    if (!limits || typeof limits !== "object") return null;
    if (!Object.prototype.hasOwnProperty.call(limits, name)) return null;
    return tmcNumber(limits[name]);
  }

  function tmcLimits(presets, level) {
    const p = presets && presets[level];
    return p && p.limits && typeof p.limits === "object" ? p.limits : {};
  }

  function tmcScopeRisk(limits, rows) {
    const high = (rows || []).filter((row) => row.highImpact);
    const wide = high.filter((row) => {
      const n = tmcCount(limits, row.name);
      return n !== null && n >= TMC_WIDE_LIMIT;
    });
    const open = (rows || []).filter((row) => {
      const n = tmcCount(limits, row.name);
      return n !== null && (n < 0 || n >= TMC_OPEN_LIMIT);
    });
    const allWide = high.length > 0 && wide.length === high.length;
    const fullOpen = open.length > 0 || allWide;
    const wideScope = !fullOpen && wide.length >= TMC_WIDE_MIN;
    return {
      level: fullOpen ? "open" : (wideScope ? "wide" : "none"),
      openNames: open.map((row) => row.name),
      wideNames: wide.map((row) => row.name),
      wideCount: wide.length,
      highCount: high.length,
      allWide: allWide,
    };
  }

  // 输入 state.data（tools / trustPresets）、当前卡、以及可选的信任草稿。
  function tmcBuildMatrix(data, card, draft) {
    const tools = Array.isArray(data && data.tools) ? data.tools : [];
    const presets = (data && data.trustPresets) || {};
    const allowed = new Set((card && Array.isArray(card.tools_allowed) ? card.tools_allowed : [])
      .map((name) => tmcText(name)));
    const cardLimits = (card && card.trust_limits) || {};
    const cardOverrides = (card && card.trust_overrides) || {};
    const draftActive = !!(draft && draft.limits && typeof draft.limits === "object");
    const currentLimits = draftActive ? draft.limits : cardLimits;
    const currentOverrides = draftActive ? (draft.overrides || {}) : cardOverrides;
    const tiers = TMC_TIERS.map((level) => {
      const preset = presets[level] || {};
      return {
        level: level,
        label: TMC_TIER_LABEL[level],
        rounds: tmcNumber(preset.rounds),
        limits: tmcLimits(presets, level),
      };
    });
    const seen = new Set();
    const rows = [];
    tools.forEach((tool) => {
      if (!tool || typeof tool !== "object") return;
      const name = tmcText(tool.name).trim();
      if (!name || seen.has(name)) return;
      seen.add(name);
      const level = tmcText(tool.level).trim().toLowerCase() || "off";
      const source = tmcSource(tool);
      const packs = tmcPackList(tool);
      const highImpact = tmcIsHighImpact(tool);
      const limits = {};
      const wideTiers = [];
      tiers.forEach((tier) => {
        const n = tmcCount(tier.limits, name);
        limits[tier.level] = n;
        if (highImpact && n !== null && n >= TMC_WIDE_LIMIT) wideTiers.push(tier.level);
      });
      const currentRaw = tmcCount(currentLimits, name);
      const current = currentRaw === null ? 0 : currentRaw;
      rows.push({
        name: name,
        display: tmcText(tool.display_name || tool.name) || name,
        desc: tmcText(tool.desc || tool.description),
        descEn: tmcText(tool.desc_en || tool.description_en),
        level: level,
        levelLabel: TMC_PERM_LABEL[level] || level,
        approval: !!(tool && tool.approval),
        highImpact: highImpact,
        source: source,
        sourceKey: source,
        packs: packs,
        packText: packs.map((p) => (TMC_PACK_LABEL[p.mode] || p.mode) + " " + p.tier).join(" · "),
        isMeta: !!(tool && tool.meta),
        customSelectable: tmcCustomSelectable(tool, source),
        enabled: tool.enabled !== false,
        inCard: allowed.has(name),
        limits: limits,
        wideTiers: wideTiers,
        current: current,
        currentKnown: currentRaw !== null,
        override: Object.prototype.hasOwnProperty.call(currentOverrides, name),
      });
    });
    tiers.forEach((tier) => { tier.risk = tmcScopeRisk(tier.limits, rows); });
    const current = {
      trust: draftActive ? "custom" : tmcText(card && card.trust),
      base: draftActive ? tmcText(draft.base || (card && card.trust_base) || "t2")
        : tmcText((card && card.trust) === "custom" ? (card && card.trust_base) : (card && card.trust)),
      draft: draftActive,
      limits: currentLimits,
      risk: tmcScopeRisk(currentLimits, rows),
    };
    return {
      tiers: tiers,
      rows: rows,
      current: current,
      summary: {
        total: rows.length,
        inCard: rows.filter((row) => row.inCard).length,
        highImpact: rows.filter((row) => row.highImpact).length,
      },
    };
  }

  function tmcFilterRows(rows, filters) {
    const opts = filters || {};
    const query = tmcText(opts.query).trim().toLowerCase();
    const source = tmcText(opts.source || "all");
    const mode = tmcText(opts.mode || "all");
    const onlyCard = !!opts.onlyCard;
    return (Array.isArray(rows) ? rows : []).filter((row) => {
      if (!row) return false;
      if (onlyCard && !row.inCard) return false;
      if (source !== "all" && row.source !== source) return false;
      if (mode === "custom") {
        if (!row.customSelectable) return false;
      } else if (mode !== "all") {
        if (!row.packs.some((pack) => pack.mode === mode)) return false;
      }
      if (!query) return true;
      const hay = [row.name, row.display, row.desc, row.descEn, row.levelLabel,
        row.sourceKey, row.packText].join(" ").toLowerCase();
      return hay.indexOf(query) >= 0;
    });
  }

  window.TLTrustMatrixCore = {
    TIERS: TMC_TIERS,
    WIDE_LIMIT: TMC_WIDE_LIMIT,
    OPEN_LIMIT: TMC_OPEN_LIMIT,
    WIDE_MIN: TMC_WIDE_MIN,
    SOURCE_TEXT: TMC_SOURCE_LABEL,
    PACK_TEXT: TMC_PACK_LABEL,
    buildMatrix: tmcBuildMatrix,
    filterRows: tmcFilterRows,
    scopeRisk: tmcScopeRisk,
    sourceOf: tmcSource,
  };
})();
