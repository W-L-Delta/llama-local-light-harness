// trust-matrix.js —— 控制台「工具信任矩阵」只读视图与草稿快捷操作
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
// 矩阵数据全部来自 /api/state 的 tools / trustPresets 与当前卡字段；
// 重置/导入只改信任草稿（trustDraft），保存仍走既有的信任保存路径。

  const TM_SOURCE_TEXT = { builtin: "TLH 内置", custom: "自定义", mcp: "MCP" };
  const TM_PACK_TEXT = { standard: "标准", office: "办公", code: "代码" };
  let tmBuiltSig = "";

  function tmRiskSentence(scopeLabel, risk) {
    if (!risk || risk.level === "none") return "";
    if (risk.level === "open") {
      if (!risk.openNames.length && risk.allWide) {
        return T("{scope}：全放开（全部 {total} 个写/命令/需审批工具每回合免询问 ≥ {n} 次）。", {
          scope: scopeLabel, total: String(risk.highCount), n: String(window.TLTrustMatrixCore.WIDE_LIMIT),
        });
      }
      return T("{scope}：全放开（{names} 的每回合免询问次数 ≥ {n} 或未设上限）。", {
        scope: scopeLabel, names: risk.openNames.join("、"),
        n: String(window.TLTrustMatrixCore.OPEN_LIMIT),
      });
    }
    return T("{scope}：大范围放宽（{wide}/{total} 个写/命令/需审批工具每回合免询问 ≥ {n} 次）。", {
      scope: scopeLabel, wide: String(risk.wideCount), total: String(risk.highCount),
      n: String(window.TLTrustMatrixCore.WIDE_LIMIT),
    });
  }

  function tmRiskLines(matrix) {
    const lines = [];
    matrix.tiers.forEach((tier) => {
      const sentence = tmRiskSentence(T(tier.label), tier.risk);
      if (sentence) lines.push({ level: tier.risk.level, text: sentence });
    });
    const scope = matrix.current.draft ? T("草稿") : T("当前卡");
    const current = tmRiskSentence(scope, matrix.current.risk);
    if (current) lines.push({ level: matrix.current.risk.level, text: current });
    return lines;
  }

  function tmReadFilters() {
    const sourceEl = $("#tmSource");
    const modeEl = $("#tmMode");
    const searchEl = $("#tmSearch");
    const cardEl = $("#tmOnlyCard");
    return {
      source: sourceEl ? sourceEl.value : "all",
      mode: modeEl ? modeEl.value : "all",
      query: searchEl ? searchEl.value : "",
      onlyCard: !!(cardEl && cardEl.checked),
    };
  }

  function tmCountCellHtml(n, known, wide) {
    const numeric = String(n);
    if (n < 0) {
      return '<td class="tm-num' + (wide ? " tm-cell-wide" : "") + '" title="'
        + esc(T("负数表示不限次数")) + '">' + esc(T("不限"))
        + '<span class="tm-sub">' + esc(T("免询问")) + "</span></td>";
    }
    const status = n === 0 ? T("每次确认") : T("超限后每次确认");
    let sub = esc(status);
    if (!known) sub = esc(T("未设 · 每次确认"));
    const title = n === 0
      ? T("每回合每次调用都会确认")
      : T("每回合前 {n} 次免询问，超限后每次确认", { n: numeric });
    return '<td class="tm-num' + (wide ? " tm-cell-wide" : "") + '" title="' + esc(title) + '">'
      + esc(numeric) + '<span class="tm-sub">' + sub + "</span>"
      + (wide ? '<span class="tm-sub">' + esc(T("明显放宽")) + "</span>" : "")
      + "</td>";
  }

  function tmRowHtml(row, core) {
    const packs = (row.packs || []).map((pack) => T("{mode} 档 {n}", {
      mode: T((core.PACK_TEXT && core.PACK_TEXT[pack.mode]) || TM_PACK_TEXT[pack.mode] || pack.mode),
      n: String(pack.tier),
    })).join(" · ");
    const badges = ['<span class="tm-badge">' + esc(T(TM_SOURCE_TEXT[row.sourceKey] || row.sourceKey))
      + "</span>"];
    if (row.isMeta) badges.push('<span class="tm-badge tm-meta">' + esc(T("元工具")) + "</span>");
    if (row.inCard) badges.push('<span class="tm-badge tm-in">' + esc(T("当前卡有效面")) + "</span>");
    (row.wideTiers || []).forEach((level) => {
      badges.push('<span class="tm-badge tm-warn">' + esc(level.toUpperCase() + " " + T("明显放宽"))
        + "</span>");
    });
    const english = !!(window.I18N && typeof window.I18N.isEnglish === "function" && window.I18N.isEnglish());
    const desc = english ? (row.descEn || row.desc) : row.desc;
    let html = '<tr' + (row.inCard ? ' class="tm-in-card"' : "") + ">"
      + '<td><span class="tm-name">' + esc(row.display) + "</span>"
      + (row.display !== row.name ? ' <code class="tm-alias">' + esc(row.name) + "</code>" : "")
      + " " + badges.join(" ")
      + (desc ? '<span class="tm-sub">' + esc(desc) + "</span>" : "")
      + '<span class="tm-sub">' + esc(packs || T("未归入用途包")) + "</span>"
      + "</td>"
      + "<td>" + esc(T(row.levelLabel)) + "</td>"
      + '<td title="' + esc(T("审批标记来自工具目录；超限后仍会强制确认。")) + '">'
      + esc(row.approval ? T("需要审批") : T("无需审批")) + "</td>";
    (core.TIERS || []).forEach((level) => {
      const n = row.limits[level];
      const wide = !!(row.highImpact && n !== null && n >= core.WIDE_LIMIT);
      if (n === null || n === undefined) {
        html += '<td class="tm-num tm-off" title="'
          + esc(T("该档未配置此工具的免询问次数（按 0 处理，每次确认）")) + '">—'
          + '<span class="tm-sub">' + esc(T("未设 · 每次确认")) + "</span></td>";
      } else {
        html += tmCountCellHtml(n, true, wide);
      }
    });
    const currentWide = !!(row.highImpact && row.current >= core.WIDE_LIMIT);
    let currentCell = tmCountCellHtml(row.current, row.currentKnown, currentWide)
      .replace('class="tm-num', 'class="tm-num tm-cell-current');
    if (row.override) {
      currentCell = currentCell.replace("</td>",
        '<span class="tm-sub">' + esc(T("自定义覆盖")) + "</span></td>");
    }
    html += currentCell;
    return html + "</tr>";
  }

  function tmHeaderHtml(matrix, core, visibleCount) {
    let html = "<tr><th>" + esc(T("工具")) + "</th><th>" + esc(T("所需权限")) + "</th><th>"
      + esc(T("审批标记")) + "</th>";
    matrix.tiers.forEach((tier) => {
      const risk = tier.risk || {};
      const badge = risk.level && risk.level !== "none"
        ? '<span class="tm-tier-risk">' + esc(T(risk.level === "open" ? "全放开" : "大范围放宽")) + "</span>"
        : "";
      html += "<th>" + esc(T(tier.label))
        + '<span class="tm-sub">'
        + esc(tier.rounds === null ? T("轮次 —") : T("每回合 {n} 轮", { n: String(tier.rounds) }))
        + "</span>" + badge + "</th>";
    });
    html += "<th>" + esc(T("当前卡")) + '<span class="tm-sub">' + esc(T("显示 {n} 个", { n: String(visibleCount) }))
      + "</span></th></tr>";
    return html;
  }

  function renderTrustMatrix(m) {
    const core = window.TLTrustMatrixCore;
    const head = $("#tmHead");
    const body = $("#tmBody");
    if (!core || !head || !body) return;
    const data = state.data;
    if (!data) return;
    const card = m || trustCard();
    if (!card) return;
    const draft = (typeof trustDraft !== "undefined" && trustDraft
      && trustDraft.role === state.selected) ? trustDraft : null;
    const matrix = core.buildMatrix(data, card, draft);
    const filters = tmReadFilters();
    const visible = core.filterRows(matrix.rows, filters);
    const lang = window.I18N && typeof window.I18N.getLang === "function" ? window.I18N.getLang() : "zh";
    const riskLines = tmRiskLines(matrix);
    const presetEl = $("#trustMatrixPreset");
    const surfaceEl = $("#trustMatrixSurface");
    const helpEl = $("#trustMatrixHelp");
    const riskEl = $("#tmRisk");
    const emptyEl = $("#tmEmpty");
    const sectionEl = $("#trustMatrixSection");
    const presetBase = matrix.current.base || (card.trust === "custom" ? (card.trust_base || "t2") : (card.trust || "t2"));
    const basePreset = (data.trustPresets || {})[presetBase] || {};
    const presetLabel = matrix.current.trust === "custom"
      ? T("自定义（基准 {base}）", { base: T((TRUST_META[presetBase] || {}).label || presetBase) })
      : T((TRUST_META[matrix.current.trust] || {}).label || matrix.current.trust || "—");
    const presetRounds = presetBase && Number(basePreset.rounds) ? String(Number(basePreset.rounds)) : "—";
    const cardRounds = card.max_rounds ? String(card.max_rounds) : "—";
    const presetText = matrix.current.draft
      ? T("草稿：{label} · 预设轮次 {presetRounds} · 本卡最大轮次 {cardRounds}（未保存）", {
        label: presetLabel, presetRounds: presetRounds, cardRounds: cardRounds,
      })
      : T("当前卡：{label} · 预设轮次 {presetRounds} · 本卡最大轮次 {cardRounds}", {
        label: presetLabel, presetRounds: presetRounds, cardRounds: cardRounds,
      });
    const dims = card.tool_dims && typeof card.tool_dims === "object" ? card.tool_dims : null;
    const allowedCount = Array.isArray(card.tools_allowed) ? card.tools_allowed.length : 0;
    let surfaceText = T("当前卡有效面清单（已保存，不含元工具）：{n} 个工具", { n: String(allowedCount) });
    if (dims) {
      surfaceText += " · " + T("来源 {source} · 用途包 {mode} · 能力档 {tier} · 权限上限 {perm}", {
        source: T(TM_SOURCE_TEXT[dims.source] || dims.source || "—"),
        mode: T(TM_PACK_TEXT[dims.mode] || dims.mode || "—"),
        tier: T(({ tier1: "档 1", tier2: "档 2", tier3: "档 3" })[dims.tier] || dims.tier || "—"),
        perm: T(({ off: "关闭", read: "只读", write: "可写", full: "可执行" })[dims.permission] || dims.permission || "—"),
      });
      const extraCount = Array.isArray(dims.extra_custom_tools) ? dims.extra_custom_tools.length : 0;
      if (extraCount) {
        surfaceText += " · " + T("显式启用的自定义工具 {n} 个", { n: String(extraCount) });
      }
    } else {
      surfaceText += " · " + T("旧卡（按旧工具等级映射）");
    }
    const helpText = T("只读对照：工具所需权限、T1–T4 每回合每工具免询问次数与超限确认。写/命令/需审批工具在任一档每回合免询问 ≥ {wide} 次标为明显放宽；≥ {open} 次或全部写/命令/需审批工具都 ≥ {wide} 次标为全放开。越界写、高危命令、定时新增与既有硬底线始终确认。", {
      wide: String(core.WIDE_LIMIT), open: String(core.OPEN_LIMIT),
    });
    const sig = JSON.stringify([lang, state.selected, card.role, card.trust, card.trust_base,
      draft ? [draft.base, draft.limits, draft.overrides] : null,
      matrix.rows.map((r) => [r.name, r.display, r.desc, r.level, r.approval, r.sourceKey,
        r.packs, r.isMeta, r.enabled, r.inCard, r.limits, r.wideTiers, r.current, r.currentKnown, r.override]),
      matrix.tiers.map((t) => [t.level, t.rounds, t.risk]),
      visible.map((r) => r.name), filters, presetText, surfaceText, riskLines,
      helpText]);
    if (sig === tmBuiltSig) return;
    tmBuiltSig = sig;
    if (presetEl) presetEl.textContent = presetText;
    if (surfaceEl) surfaceEl.textContent = surfaceText;
    if (helpEl) {
      helpEl.title = helpText;
      helpEl.setAttribute("data-tip", helpText);
      helpEl.setAttribute("aria-label", helpText);
    }
    if (riskEl) {
      riskEl.hidden = !riskLines.length;
      riskEl.classList.toggle("tm-open", riskLines.some((line) => line.level === "open"));
      riskEl.innerHTML = riskLines.map((line) => '<div class="tm-risk-line">'
        + esc(T("风险提示（只读）：")) + esc(line.text)
        + "</div>").join("");
    }
    if (sectionEl) sectionEl.classList.toggle("tm-has-risk", riskLines.length > 0);
    head.innerHTML = tmHeaderHtml(matrix, core, visible.length);
    body.innerHTML = visible.map((row) => tmRowHtml(row, core)).join("");
    if (emptyEl) emptyEl.hidden = visible.length > 0;
  }

  function tmResetSelection() {
    const m = trustCard();
    if (!m || !m.exists) {
      toast(T("先选一张有模型文件的卡"), true);
      return;
    }
    if (typeof resetTrustDraft === "function") resetTrustDraft();
    tmBuiltSig = "";
    if (typeof renderTrust === "function") renderTrust();
    toast(T("已重置为当前卡默认选择（未保存）"));
  }

  function tmImportPreset() {
    const m = trustCard();
    if (!m || !m.exists) {
      toast(T("先选一张有模型文件的卡"), true);
      return;
    }
    const sameDraft = typeof trustDraft !== "undefined" && trustDraft && trustDraft.role === state.selected;
    let base;
    if (sameDraft && trustDraft.base && TRUST_META[trustDraft.base]) {
      base = trustDraft.base;
    } else if (m.trust === "custom" && TRUST_META[m.trust_base]) {
      base = m.trust_base;
    } else {
      base = TRUST_META[m.trust] ? m.trust : "t2";
    }
    trustDraft = {
      role: state.selected,
      level: "custom",
      base: base,
      limits: Object.assign({}, trustBaseLimits(base)),
      overrides: {},
    };
    tmBuiltSig = "";
    if (typeof renderTrust === "function") renderTrust();
    const customBox = $("#trustCustom");
    if (customBox && typeof customBox.scrollIntoView === "function") {
      customBox.scrollIntoView({ block: "nearest" });
    }
    toast(T("已导入当前预设到自定义基准（未保存）"));
  }

  ["#tmSource", "#tmMode"].forEach((id) => {
    const el = $(id);
    if (el) {
      el.addEventListener("change", () => {
        tmBuiltSig = "";
        renderTrustMatrix(trustCard());
      });
    }
  });
  const tmSearchEl = $("#tmSearch");
  if (tmSearchEl) {
    tmSearchEl.addEventListener("input", () => {
      tmBuiltSig = "";
      renderTrustMatrix(trustCard());
    });
  }
  const tmOnlyCardEl = $("#tmOnlyCard");
  if (tmOnlyCardEl) {
    tmOnlyCardEl.addEventListener("change", () => {
      tmBuiltSig = "";
      renderTrustMatrix(trustCard());
    });
  }
  const tmResetEl = $("#tmReset");
  if (tmResetEl) tmResetEl.addEventListener("click", tmResetSelection);
  const tmImportEl = $("#tmImport");
  if (tmImportEl) tmImportEl.addEventListener("click", tmImportPreset);
  if (window.TLSelect) {
    ["#tmSource", "#tmMode"].forEach((id) => {
      const el = $(id);
      if (el) TLSelect.enhance(el);
    });
  }
