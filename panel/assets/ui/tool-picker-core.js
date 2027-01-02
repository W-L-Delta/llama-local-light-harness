// tool-picker-core.js —— 自定义模式工具选择浮窗的纯逻辑（无 DOM、无网络）
// 说明：与同目录模块共享全局作用域，但本文件只把纯函数挂到 window.TLToolPickerCore。
(function () {
  "use strict";

  const TIER_IDS = ["tier1", "tier2", "tier3"];
  const TIER_RANK = { tier1: 1, tier2: 2, tier3: 3 };
  const PACK_IDS = ["standard", "office", "code"];
  const TABS = ["all", "standard", "office", "code", "selected", "builtin", "mine"];
  const CHARS_PER_TOKEN = 3.5;
  const LARGE_PICK_COUNT = 20;

  function text(value) {
    return String(value == null ? "" : value);
  }

  function toolName(tool) {
    return text(tool && tool.name);
  }

  // 我的工具（动态来源）带 custom/origin；内置工具没有这两个标记。
  // origin 只按“非 tlh/mcp”识别，不依赖后台具体取值。
  function isCustomTool(tool) {
    if (!tool) return false;
    if (tool.custom === true) return true;
    const origin = text(tool.origin);
    if (origin && origin !== "tlh" && origin !== "mcp") return true;
    return toolName(tool).indexOf("custom_") === 0;
  }

  function tagList(tool) {
    const tags = tool && tool.tags && typeof tool.tags === "object" ? tool.tags : {};
    const out = [];
    PACK_IDS.forEach((mode) => {
      const raw = tags[mode];
      const minTier = typeof raw === "boolean" ? 0 : Number(raw);
      if (Number.isInteger(minTier) && minTier >= 1 && minTier <= 3) {
        out.push({ mode: mode, tier: minTier });
      }
    });
    return out;
  }

  function pickerTools(rows) {
    const out = [];
    const seen = new Set();
    (Array.isArray(rows) ? rows : []).forEach((row) => {
      if (!row || typeof row !== "object") return;
      const name = toolName(row).trim();
      if (!name || seen.has(name)) return;
      if (row.meta) return;
      const source = text(row.source || "tlh").trim().toLowerCase();
      if (source === "mcp") return;
      if (row.enabled === false) return;
      seen.add(name);
      out.push(row);
    });
    return out;
  }

  function matchesQuery(tool, query) {
    const q = text(query).trim().toLowerCase();
    if (!q) return true;
    const haystack = [tool && tool.name, tool && tool.desc, tool && tool.desc_en,
      tool && tool.description, tool && tool.display_name];
    return haystack.some((part) => text(part).toLowerCase().indexOf(q) >= 0);
  }

  // 标准/办公/代码模式下可显式启用的自定义工具：只取已声明该用途包、且
  // 标签最低档不超过当前卡能力档的已启用项；缺声明/停用/内置都不进入候选。
  function customCandidates(tools, mode, tier) {
    const key = text(mode).trim().toLowerCase();
    if (PACK_IDS.indexOf(key) < 0) return [];
    const rank = TIER_RANK[tierRefOf(tier)] || 0;
    return pickerTools(tools).filter((tool) => {
      if (!isCustomTool(tool)) return false;
      const tags = tool.tags && typeof tool.tags === "object" ? tool.tags : {};
      const raw = tags[key];
      const minTier = typeof raw === "boolean" ? 0 : Number(raw);
      return Number.isInteger(minTier) && minTier >= 1 && minTier <= rank;
    });
  }

  function matchesTab(tool, tab, selected) {
    const key = text(tab || "all");
    const picked = selected instanceof Set ? selected : new Set(selected || []);
    if (key === "standard" || key === "office" || key === "code") {
      return tagList(tool).some((item) => item.mode === key);
    }
    if (key === "selected") return picked.has(toolName(tool));
    if (key === "builtin") return !isCustomTool(tool);
    if (key === "mine") return isCustomTool(tool);
    return true;
  }

  function filterTools(tools, options) {
    const opts = options || {};
    const selected = opts.selected instanceof Set ? opts.selected : new Set(opts.selected || []);
    return (Array.isArray(tools) ? tools : []).filter((tool) =>
      matchesQuery(tool, opts.query) && matchesTab(tool, opts.tab, selected));
  }

  function groupOf(tool) {
    return tool ? text(tool.exclusive_group).trim() : "";
  }

  function selectedInCatalogOrder(names, tools) {
    const list = Array.isArray(tools) ? tools : [];
    const set = names instanceof Set ? names : new Set(names || []);
    const out = [];
    const seen = new Set();
    list.forEach((tool) => {
      const name = toolName(tool);
      if (set.has(name) && !seen.has(name)) {
        seen.add(name);
        out.push(name);
      }
    });
    // 目录里已不存在的已选名也保留在末尾，避免确认时悄悄丢失。
    set.forEach((raw) => {
      const name = text(raw);
      if (name && !seen.has(name)) {
        seen.add(name);
        out.push(name);
      }
    });
    return out;
  }

  function enforceExclusive(names, tools) {
    const list = Array.isArray(tools) ? tools : [];
    const byName = new Map();
    list.forEach((tool) => { byName.set(toolName(tool), tool); });
    const usedGroups = new Set();
    const out = [];
    (Array.isArray(names) ? names : []).forEach((raw) => {
      const name = text(raw).trim();
      const tool = byName.get(name);
      if (!name || !tool || out.indexOf(name) >= 0) return;
      const group = groupOf(tool);
      if (group && usedGroups.has(group)) return;
      if (group) usedGroups.add(group);
      out.push(name);
    });
    return out;
  }

  function normalizeSelection(names, tools) {
    const list = Array.isArray(tools) ? tools : [];
    const known = new Set(list.map(toolName));
    const parts = Array.isArray(names) ? names
      : text(names).split(",");
    const wanted = new Set();
    parts.forEach((raw) => {
      const name = text(raw).trim();
      if (name && known.has(name)) wanted.add(name);
    });
    return enforceExclusive(selectedInCatalogOrder(wanted, list), list);
  }

  // 勾选/取消单个工具；勾选到互斥组时自动取消同组其它项。
  function toggleSelection(selected, targetName, checked, tools) {
    const list = Array.isArray(tools) ? tools : [];
    const byName = new Map();
    list.forEach((tool) => { byName.set(toolName(tool), tool); });
    const set = new Set(selected || []);
    const removed = [];
    const name = text(targetName);
    if (!byName.has(name)) {
      return { selected: normalizeSelection(Array.from(set), list), removed: removed };
    }
    if (checked) {
      const group = groupOf(byName.get(name));
      if (group) {
        Array.from(set).forEach((other) => {
          if (other !== name && groupOf(byName.get(other)) === group) {
            set.delete(other);
            removed.push(other);
          }
        });
      }
      set.add(name);
    } else {
      set.delete(name);
    }
    return { selected: selectedInCatalogOrder(set, list), removed: removed };
  }

  function overlapPairs(selectedNames, tools) {
    const list = Array.isArray(tools) ? tools : [];
    const byName = new Map();
    list.forEach((tool) => { byName.set(toolName(tool), tool); });
    const selected = new Set(selectedNames || []);
    const ordered = selectedInCatalogOrder(Array.from(selected), list);
    const out = [];
    const seen = new Set();
    ordered.forEach((name) => {
      const tool = byName.get(name);
      if (!tool) return;
      const rows = Array.isArray(tool.overlaps) ? tool.overlaps : [];
      rows.forEach((row) => {
        if (!row || typeof row !== "object") return;
        const other = text(row.with).trim();
        if (!other || other === name || !selected.has(other)) return;
        const key = name < other ? name + "\u0000" + other : other + "\u0000" + name;
        if (seen.has(key)) return;
        seen.add(key);
        out.push({ a: name, b: other, reason: text(row.reason || "") });
      });
    });
    return out;
  }

  function schemaChars(tool) {
    if (!tool) return 0;
    const params = tool.parameters === undefined ? {} : tool.parameters;
    try {
      return JSON.stringify(params).length;
    } catch (err) {
      return 0;
    }
  }

  function schemaEstimate(tools, selectedNames) {
    const list = Array.isArray(tools) ? tools : [];
    const byName = new Map();
    list.forEach((tool) => { byName.set(toolName(tool), tool); });
    const names = [];
    const seen = new Set();
    (selectedNames || []).forEach((raw) => {
      const name = text(raw);
      if (byName.has(name) && !seen.has(name)) {
        seen.add(name);
        names.push(name);
      }
    });
    let chars = 0;
    const byTool = {};
    names.forEach((name) => {
      const count = schemaChars(byName.get(name));
      byTool[name] = count;
      chars += count;
    });
    return {
      count: names.length,
      chars: chars,
      tokens: chars ? Math.ceil(chars / CHARS_PER_TOKEN) : 0,
      byTool: byTool,
    };
  }

  function tierRefOf(tier) {
    const raw = text(tier).trim().toLowerCase();
    if (TIER_RANK[raw]) return raw;
    return "tier2";
  }

  function tierToolNames(toolTiers, tier) {
    const rows = Array.isArray(toolTiers) ? toolTiers : [];
    const hit = rows.find((row) => row && (row.id === tier || row.tier === tier));
    return hit && Array.isArray(hit.tools) ? hit.tools.map((name) => text(name)) : null;
  }

  // 导入当前用途包/能力档的工具：内置模式按 tags[mode] <= 档位；自定义模式按
  // state.toolTiers 的当前档位参考（缺清单时回落到标准包标签）。
  function importNames(options) {
    const opts = options || {};
    const tools = Array.isArray(opts.tools) ? opts.tools : [];
    const mode = text(opts.mode || "custom").trim().toLowerCase();
    const tier = tierRefOf(opts.tier);
    const rank = TIER_RANK[tier] || 2;
    const names = [];
    if (PACK_IDS.indexOf(mode) >= 0) {
      tools.forEach((tool) => {
        const tags = tool && tool.tags && typeof tool.tags === "object" ? tool.tags : {};
        const raw = tags[mode];
        const minTier = typeof raw === "boolean" ? 0 : Number(raw);
        if (Number.isInteger(minTier) && minTier >= 1 && minTier <= rank) {
          names.push(toolName(tool));
        }
      });
    } else {
      const listed = tierToolNames(opts.toolTiers, tier);
      const available = new Set(tools.map(toolName));
      if (listed) {
        listed.forEach((name) => { if (available.has(name)) names.push(name); });
      } else {
        tools.forEach((tool) => {
          const raw = tool && tool.tags && tool.tags.standard;
          const minTier = typeof raw === "boolean" ? 0 : Number(raw);
          if (Number.isInteger(minTier) && minTier >= 1 && minTier <= rank) {
            names.push(toolName(tool));
          }
        });
      }
    }
    return enforceExclusive(names, tools);
  }

  function referenceInfo(options) {
    const opts = options || {};
    const tools = Array.isArray(opts.tools) ? opts.tools : [];
    const mode = text(opts.mode || "custom").trim().toLowerCase();
    const tier = tierRefOf(opts.tier);
    let names = [];
    let available = true;
    if (PACK_IDS.indexOf(mode) >= 0) {
      names = importNames({ tools: tools, toolTiers: opts.toolTiers, mode: mode, tier: tier });
    } else {
      const listed = tierToolNames(opts.toolTiers, tier);
      if (listed) {
        const known = new Set(tools.map(toolName));
        names = enforceExclusive(listed.filter((name) => known.has(name)), tools);
      } else {
        available = false;
      }
    }
    const est = schemaEstimate(tools, names);
    return {
      tier: tier,
      mode: mode,
      available: available,
      count: est.count,
      chars: est.chars,
      tokens: est.tokens,
      names: names,
    };
  }

  function warningFor(estimate, reference) {
    const est = estimate || { count: 0, chars: 0, tokens: 0 };
    const ref = reference || {};
    if (ref.available && (est.count > ref.count || est.chars > ref.chars)) {
      return {
        kind: "over",
        count: est.count,
        chars: est.chars,
        tokens: est.tokens,
        refTier: ref.tier,
        refCount: ref.count,
        refChars: ref.chars,
        refTokens: ref.tokens,
      };
    }
    if (est.count >= LARGE_PICK_COUNT) {
      return { kind: "many", count: est.count, chars: est.chars, tokens: est.tokens };
    }
    return null;
  }

  function keyIntent(event) {
    const ev = event || {};
    if (ev.isComposing || ev.keyCode === 229) return "ignore";
    const key = text(ev.key);
    if (key === "Escape" || key === "Esc") return "cancel";
    if (key === "Tab") return "focus";
    return "ignore";
  }

  function createSession(options) {
    const opts = options || {};
    const tools = pickerTools(opts.tools);
    const toolTiers = Array.isArray(opts.toolTiers) ? opts.toolTiers : [];
    const mode = text(opts.mode || "custom").trim().toLowerCase() || "custom";
    const tier = tierRefOf(opts.tier);
    const initial = normalizeSelection(opts.selected, tools);
    let confirmed = initial.slice();
    let draft = new Set(initial);
    const byName = new Map();
    tools.forEach((tool) => { byName.set(toolName(tool), tool); });
    return {
      tools: tools,
      mode: mode,
      tier: tier,
      confirmedNames: function () { return selectedInCatalogOrder(new Set(confirmed), tools); },
      selectedNames: function () { return selectedInCatalogOrder(draft, tools); },
      has: function (name) { return draft.has(name); },
      toggle: function (name, checked) {
        const result = toggleSelection(Array.from(draft), name, checked, tools);
        draft = new Set(result.selected);
        return result;
      },
      clear: function () {
        draft = new Set();
        return [];
      },
      importTier: function () {
        const names = importNames({ tools: tools, toolTiers: toolTiers, mode: mode, tier: tier });
        draft = new Set(names);
        return names.slice();
      },
      applySelection: function (names) {
        draft = new Set(normalizeSelection(names, tools));
        return selectedInCatalogOrder(draft, tools);
      },
      estimate: function () { return schemaEstimate(tools, Array.from(draft)); },
      reference: function () {
        return referenceInfo({ tools: tools, toolTiers: toolTiers, mode: mode, tier: tier });
      },
      overlaps: function () { return overlapPairs(Array.from(draft), tools); },
      // 只有确认才写入 confirmed；取消恢复草稿但不回写。
      confirm: function () {
        confirmed = Array.from(draft);
        return selectedInCatalogOrder(new Set(confirmed), tools);
      },
      cancel: function () {
        draft = new Set(confirmed);
        return null;
      },
    };
  }

  window.TLToolPickerCore = {
    TIER_IDS: TIER_IDS,
    TIER_RANK: TIER_RANK,
    PACK_IDS: PACK_IDS,
    TABS: TABS,
    CHARS_PER_TOKEN: CHARS_PER_TOKEN,
    LARGE_PICK_COUNT: LARGE_PICK_COUNT,
    isCustomTool: isCustomTool,
    tagList: tagList,
    pickerTools: pickerTools,
    matchesQuery: matchesQuery,
    matchesTab: matchesTab,
    filterTools: filterTools,
    customCandidates: customCandidates,
    normalizeSelection: normalizeSelection,
    toggleSelection: toggleSelection,
    overlapPairs: overlapPairs,
    schemaChars: schemaChars,
    schemaEstimate: schemaEstimate,
    tierRefOf: tierRefOf,
    importNames: importNames,
    referenceInfo: referenceInfo,
    warningFor: warningFor,
    keyIntent: keyIntent,
    createSession: createSession,
  };
})();
