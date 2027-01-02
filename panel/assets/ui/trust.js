// trust.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 信任等级 / 工具权限 ----------------
  const TRUST_META = {
    t1: { label: "T1 谨慎", desc: "小模型或量化较重：多数工具 0 次，只读少量免询问" },
    t2: { label: "T2 基础", desc: "读 / 写少量免询问，极高危工具每次询问" },
    t3: { label: "T3 熟练", desc: "普通工具约 12–25 次；高频高危 8–15 次，极高危仍收紧" },
    t4: { label: "T4 充裕", desc: "强模型且量化不过重：普通工具 30–70 次，长任务少打断" },
    custom: { label: "自定义", desc: "以某个 T 档为基准，逐工具覆盖免询问次数" },
  };
  const TRUST_TOOLS_TEXT = { off: "关闭", read: "只读", write: "可写", full: "可执行" };
  const TRUST_RANK = { t1: 0, t2: 1, t3: 2, t4: 3, custom: 4 };
  const TRUST_MODE_TEXT = { standard: "标准", office: "办公", code: "代码", custom: "自定义" };
  const TRUST_TIER_TEXT = { tier1: "档 1", tier2: "档 2", tier3: "档 3" };
  const trustSuggestCache = {};

  const TIER_META = {
    tier1: { label: "档 1", desc: "极简通才：少而通用，适合小模型" },
    tier2: { label: "档 2", desc: "标准：补上搜索、文件管理、系统信息" },
    tier3: { label: "档 3", desc: "完整：所有工具，适合大模型/MoE" },
    custom: { label: "自定义", desc: "手动勾选这张卡可用的工具" },
  };
  let tierDraft = null;
  let trustDraft = null;

  function trustToolNames() {
    const rows = (state.data && state.data.tools) || [];
    return rows.map((x) => String((x && x.name) || "")).filter(Boolean);
  }

  function trustBaseLimits(level) {
    const p = state.data && state.data.trustPresets && state.data.trustPresets[level];
    return (p && p.limits) || {};
  }

  function clampTrustCount(v) {
    const n = Number(v);
    return Number.isFinite(n) ? Math.max(0, Math.min(999, Math.trunc(n))) : 0;
  }

  function limitsOf(m) {
    const raw = (m && m.trust_limits) || {};
    const out = {};
    trustToolNames().forEach((name) => {
      const v = Number(raw[name]);
      out[name] = Number.isFinite(v) ? clampTrustCount(v) : 0;
    });
    return out;
  }

  function limitsSummary(limits) {
    return trustToolNames().filter((n) => Number(limits[n]) > 0)
      .map((n) => n + "×" + limits[n]).join(" · ");
  }

  // 切模型卡时立刻作废草稿，避免上一张卡的自定义值写到新卡。
  function resetTrustDraft() {
    trustDraft = null;
    tierDraft = null;
  }

  function trustCard() {
    const ms = (state.data && state.data.models) || {};
    return ms[state.selected] || {};
  }

  function tierCatalogTools(tier) {
    const rows = (state.data && state.data.toolTiers) || [];
    const hit = rows.find((x) => x.id === tier);
    return hit && Array.isArray(hit.tools) ? hit.tools.slice() : [];
  }

  function allToolNames() {
    const rows = (state.data && state.data.tools) || [];
    // 上下文维护 meta 工具（recall_context）不进能力档位/自定义勾选，视图层单独放行。
    return rows.filter((x) => x && !x.meta).map((x) => String(x.name || "")).filter(Boolean);
  }

  function tierBuiltSig() {
    return state.selected + "|" + allToolNames().join(",");
  }

  let tierBuiltRole = null;
  let tierBuiltRaw = "";

  function renderTierCheckboxes(selected) {
    const box = $("#tierTools");
    if (!box) return;
    const picked = new Set(selected || []);
    const names = allToolNames();
    if (tierBuiltRole === state.selected && tierBuiltRaw === tierBuiltSig()) {
      const existing = Array.from(box.querySelectorAll("input[data-tier-tool]") || []);
      if (existing.length === names.length) {
        existing.forEach((el) => {
          if (document.activeElement === el) return;
          const want = picked.has(el.dataset.tierTool);
          if (el.checked !== want) el.checked = want;
        });
        return;
      }
    }
    box.innerHTML = names.map((name) => '<label style="display:flex;gap:6px;align-items:center;font-size:12px">'
      + '<input type="checkbox" data-tier-tool="' + esc(name) + '"' + (picked.has(name) ? " checked" : "") + ">"
      + "<span>" + esc(name) + "</span></label>").join("");
    tierBuiltRole = state.selected;
    tierBuiltRaw = tierBuiltSig();
  }

  function collectTierTools() {
    const out = [];
    document.querySelectorAll('#tierTools input[data-tier-tool]').forEach((el) => {
      if (el.checked) out.push(el.dataset.tierTool);
    });
    return out;
  }

  function renderTierSection(m) {
    if (tierDraft && tierDraft.role !== state.selected) tierDraft = null;
    const tier = tierDraft ? "custom" : (m.tools_tier || "tier2");
    document.querySelectorAll("#tierPills button").forEach((b) => {
      b.classList.toggle("on", b.dataset.tier === tier);
    });
    const custom = tierDraft ? tierDraft.custom
      : (m.tools_tier === "custom" ? (m.tools_custom || []) : tierCatalogTools(tier));
    const line = $("#tierLine");
    if (line) {
      const meta = TIER_META[tier] || TIER_META.tier2;
      const n = tier === "custom" ? custom.length : tierCatalogTools(tier).length;
      let text = T("当前工具档位：<b>{label}</b> · {n} 个工具（{desc}）", {
        label: esc(T(meta.label)), n: n, desc: esc(T(meta.desc)),
      });
      if (!tierDraft && m.tools_tier_explicit === false && m.tools_tier_suggested) {
        text += " " + T("（自动推荐，可在任意时候改）");
      }
      line.innerHTML = text;
    }
    const customBox = $("#tierCustom");
    if (customBox) customBox.style.display = tier === "custom" ? "block" : "none";
    if (tier === "custom") {
      renderTierCheckboxes(tierDraft ? tierDraft.custom : (m.tools_custom || []));
    }
  }

  async function setToolTier(tier, custom) {
    const m = trustCard();
    if (!m || !m.exists) { toast(T("先选一张有模型文件的卡"), true); return false; }
    const payload = { model: state.selected, tools_tier: tier };
    if (tier === "custom") payload.tools_custom = custom || [];
    try {
      await api("/api/trust", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      await refresh();
      toast(T("工具等级已改：{label}", { label: T((TIER_META[tier] || {}).label || tier) }));
      return true;
    } catch (e) { toast(e.message, true); return false; }
  }

  function trustSyncSelects() {
    if (!window.TLSelect) return;
    ["#trustTools", "#trustBase"].forEach((id) => {
      const el = $(id);
      if (el) TLSelect.sync(el);
    });
  }

  // 自定义信任的逐工具上限：只重建结构，不覆盖焦点输入框。
  let limitsBuiltRole = null;
  let limitsBuiltSig = "";

  function renderLimitInputs(limits, baseLimits, overrides) {
    const box = $("#trustLimits");
    if (!box) return;
    const names = trustToolNames();
    const sig = state.selected + "|" + names.join(",");
    if (limitsBuiltRole === state.selected && limitsBuiltSig === sig) {
      names.forEach((name) => {
        const el = box.querySelector('input[data-limit="' + name + '"]');
        if (!el) return;
        if (document.activeElement !== el) el.value = String(clampTrustCount(limits[name]));
        el.title = overrides[name] !== undefined
          ? T("自定义覆盖") : T("跟随基准：{n} 次", { n: String((baseLimits[name] || 0)) });
      });
      return;
    }
    box.innerHTML = '<div style="display:grid;grid-template-columns:repeat(3,minmax(120px,1fr));gap:4px 10px">'
      + names.map((name) => '<label style="display:flex;gap:6px;align-items:center;font-size:12px">'
          + '<span style="flex:1">' + esc(name) + "</span>"
          + '<input type="number" data-limit="' + name + '" min="0" max="999" step="1" value="'
          + clampTrustCount(limits[name]) + '" style="width:74px">'
          + "</label>").join("")
      + "</div>";
    limitsBuiltRole = state.selected;
    limitsBuiltSig = sig;
  }

  function collectLimits() {
    const out = {};
    trustToolNames().forEach((name) => {
      const el = document.querySelector('#trustLimits input[data-limit="' + name + '"]');
      out[name] = el ? clampTrustCount(el.value) : 0;
    });
    return out;
  }

  function overridesFromLimits(limits, base) {
    const baseLimits = trustBaseLimits(base);
    const out = {};
    trustToolNames().forEach((name) => {
      const v = clampTrustCount(limits[name]);
      if (v !== clampTrustCount(baseLimits[name] || 0)) out[name] = v;
    });
    return out;
  }

  function ensureCustomDraft() {
    if (trustDraft && trustDraft.level === "custom" && trustDraft.role === state.selected) return trustDraft;
    const m = trustCard();
    if (!m || m.trust !== "custom") return null;
    const base = (m.trust_base && TRUST_META[m.trust_base]) ? m.trust_base : "t2";
    trustDraft = {
      role: state.selected, level: "custom", base: base,
      limits: limitsOf(m), overrides: m.trust_overrides || {},
    };
    return trustDraft;
  }

  let trustAutoSeq = 0;

  function refreshModelHarnessSummary() {
    const m = trustCard();
    if (!m || !m.exists) return;
    const label = (TRUST_META[m.trust] || {}).label || m.trust || "—";
    const elTrust = $("#mhTrust");
    if (elTrust) elTrust.textContent = T("信任：{label}", { label: T(label) });
    const dims = m.tool_dims || null;
    let mode = "";
    if (dims) {
      mode = T("{mode}/{tier}", {
        mode: T(TRUST_MODE_TEXT[dims.mode] || dims.mode || "—"),
        tier: T(TRUST_TIER_TEXT[dims.tier] || dims.tier || "—"),
      });
    } else {
      mode = T(TRUST_TIER_TEXT[m.tools_tier] || m.tools_tier || "—");
    }
    const elMode = $("#mhMode");
    if (elMode) elMode.textContent = T("工具：{mode}", { mode: mode });
    const elPerm = $("#mhPerm");
    if (elPerm) elPerm.textContent = T("权限：{perm}", {
      perm: T(TRUST_TOOLS_TEXT[m.tools_level] || m.tools_level || "—"),
    });
    const elRounds = $("#mhRounds");
    if (elRounds) elRounds.textContent = T("轮次：{n}", {
      n: String(m.max_rounds || m.max_rounds_suggested || "—"),
    });
  }

  function renderTrust() {
    const m = trustCard();
    if (trustDraft && trustDraft.role !== state.selected) trustDraft = null;
    const baseLevel = m.trust || "t2";
    const level = trustDraft ? trustDraft.level : baseLevel;
    $("#trustWho").textContent = m.label ? T("当前卡片：{label}", { label: m.label }) : "—";
    document.querySelectorAll("#trustPills button").forEach((b) => {
      b.classList.toggle("on", b.dataset.trust === level);
    });
    const limits = trustDraft ? trustDraft.limits : limitsOf(m);
    const base = trustDraft ? trustDraft.base
      : (level === "custom" ? (m.trust_base || "t2") : level);
    const overrides = trustDraft ? trustDraft.overrides : (m.trust_overrides || {});
    const customBox = $("#trustCustom");
    if (customBox) customBox.style.display = level === "custom" ? "flex" : "none";
    const baseSel = $("#trustBase");
    if (baseSel && TRUST_META[base] && TRUST_META[base].label) {
      baseSel.value = base;
    }
    if (level === "custom") renderLimitInputs(limits, trustBaseLimits(base), overrides);
    const toolsSel = $("#trustTools");
    if (toolsSel) toolsSel.value = m.tools_level || "off";
    const toolsHint = $("#trustToolsHint");
    if (toolsHint) {
      toolsHint.title = T("只对这张卡生效；权限上限是硬闸门，工具档位只决定给模型看哪些工具。");
    }
    renderTierSection(m);
    if (typeof renderToolSurface === "function") renderToolSurface(m);
    if (typeof renderOrchestration === "function") renderOrchestration(m);
    const roundsEl = $("#maxRounds");
    if (roundsEl && document.activeElement !== roundsEl) {
      const r = Number(m.max_rounds);
      roundsEl.value = (Number.isFinite(r) && r >= 1 && r <= 999) ? String(Math.trunc(r)) : "24";
    }
    const roundsHelp = $("#maxRoundsHelp");
    if (roundsHelp) {
      const rec = Number(m.max_rounds_suggested) || 24;
      const e = Number(m.ability_e);
      roundsHelp.title = T("自动推荐：{n} 轮（E≈{e}）；当前为{cur}。", {
        n: String(rec), e: Number.isFinite(e) ? String(e) : "—",
        cur: m.max_rounds_explicit ? T("手动设置") : T("自动推荐"),
      });
      roundsHelp.setAttribute("data-tip", roundsHelp.title);
      roundsHelp.setAttribute("aria-label", roundsHelp.title);
    }
    const dlEl = $("#downloadMaxMb");
    if (dlEl && document.activeElement !== dlEl) {
      const d = Number(state.data && state.data.downloadMaxMb);
      dlEl.value = (Number.isFinite(d) && d >= 1 && d <= 4096) ? String(Math.trunc(d)) : "512";
    }
    trustSyncSelects();
    renderTrustAuto(m.role, m);
    refreshModelHarnessSummary();
    if (typeof renderTrustMatrix === "function") renderTrustMatrix(m);
    if (typeof renderMigrationUi === "function") renderMigrationUi();
    if (typeof renderOrchestrationStatus === "function") {
      renderOrchestrationStatus(state.data && state.data.orchestration);
    }
  }

  async function renderTrustAuto(role, m) {
    if (!role) return;
    const seq = ++trustAutoSeq;
    const stillCurrent = () => seq === trustAutoSeq && state.selected === role;
    let j = trustSuggestCache[role];
    if (!j) {
      try {
        const r = await fetch("/api/trust/suggest?model=" + encodeURIComponent(role), { cache: "no-store" });
        j = await r.json();
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        if (!stillCurrent()) return;
        trustSuggestCache[role] = j;
      } catch (e) {
        if (stillCurrent()) {
          const autoEl = $("#trustAuto");
          if (autoEl) autoEl.textContent = "?";
        }
        return;
      }
    }
    if (!stillCurrent()) return;
    const autoEl = $("#trustAuto");
    if (!autoEl) return;
    const reasons = (j.reasons || []).map(trustReasonText).join(" · ");
    const manual = m && m.trust_explicit && m.trust !== j.level;
    const text = T("自动判定：{label}（{reasons}）", {
      label: T(j.label || j.level), reasons: reasons,
    }) + (manual ? T(" · 当前为手动选择") : "");
    autoEl.title = text;
    autoEl.setAttribute("data-tip", text);
    autoEl.setAttribute("aria-label", text);
  }

  async function setTrust(level, base, overrides) {
    const m = trustCard();
    if (!m || !m.exists) { toast(T("先选一张有模型文件的卡"), true); return false; }
    const payload = { model: state.selected, trust: level };
    if (level === "custom") {
      payload.trust_base = base || "t2";
      payload.limits = overrides || {};
    }
    try {
      await api("/api/trust", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      trustSuggestCache[state.selected] = null;
      await refresh();
      toast(T("信任等级已改：{label}", { label: T((TRUST_META[level] || {}).label || level) }));
      return true;
    } catch (e) { toast(e.message, true); return false; }
  }

  document.querySelectorAll("#trustPills button").forEach((b) => {
    b.addEventListener("click", () => {
      const level = b.dataset.trust;
      if (level === "custom") {
        const m = trustCard();
        const base = (m.trust === "custom" && TRUST_META[m.trust_base])
          ? m.trust_base
          : ((TRUST_META[m.trust] && m.trust !== "custom" && m.trust) || "t2");
        const limits = m.trust === "custom" ? limitsOf(m) : Object.assign({}, trustBaseLimits(base));
        trustDraft = {
          role: state.selected, level: "custom", base: base, limits: limits,
          overrides: m.trust === "custom" ? (m.trust_overrides || {}) : {},
        };
        renderTrust();
        return;
      }
      trustDraft = null;
      const cur = trustCard().trust || "t2";
      if ((TRUST_RANK[level] || 0) > (TRUST_RANK[cur] || 0)
        && !confirm(T("放宽到「{label}」：{desc}\n\n模型误操作的机会会变大，确定改吗？", {
          label: T(TRUST_META[level].label), desc: T(TRUST_META[level].desc),
        }))) return;
      setTrust(level);
    });
  });

  const trustBaseSel = $("#trustBase");
  if (trustBaseSel) {
    trustBaseSel.addEventListener("change", () => {
      const draft = ensureCustomDraft();
      if (!draft) return;
      draft.base = trustBaseSel.value;
      draft.limits = Object.assign({}, trustBaseLimits(draft.base), draft.overrides);
      renderTrust();
    });
  }

  const limitsEl = $("#trustLimits");
  if (limitsEl) {
    limitsEl.addEventListener("input", () => {
      const draft = ensureCustomDraft();
      if (!draft) return;
      draft.limits = collectLimits();
      draft.overrides = overridesFromLimits(draft.limits, draft.base);
      if (typeof renderTrustMatrix === "function") renderTrustMatrix(trustCard());
    });
  }

  const trustSaveBtn = $("#trustSave");
  if (trustSaveBtn) {
    trustSaveBtn.addEventListener("click", async () => {
      const draft = ensureCustomDraft();
      if (!draft) return;
      draft.limits = collectLimits();
      const overrides = overridesFromLimits(draft.limits, draft.base);
      const ok = await setTrust("custom", draft.base, overrides);
      if (ok) {
        trustDraft = null;
        renderTrust();
      }
    });
  }

  // 每张卡的最大工具轮次：1..999；自动推荐按总参数 × 量化，与信任档独立。
  const maxRoundsSaveBtn = $("#maxRoundsSave");
  if (maxRoundsSaveBtn) {
    maxRoundsSaveBtn.addEventListener("click", async () => {
      const input = $("#maxRounds");
      const raw = input ? Number(input.value) : NaN;
      if (!Number.isInteger(raw) || raw < 1 || raw > 999) {
        toast(T("最大工具轮次必须是 1–999 的整数"), true);
        return;
      }
      try {
        await api("/api/trust", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: state.selected, max_rounds: raw }),
        });
        await refresh();
        toast(T("最大工具轮次已改为 {n}", { n: String(raw) }));
      } catch (e) { toast(e.message, true); }
    });
  }
  const maxRoundsInput = $("#maxRounds");
  if (maxRoundsInput) {
    maxRoundsInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && maxRoundsSaveBtn) maxRoundsSaveBtn.click();
    });
  }

  // 全局下载大小上限：存在 [tools] download_max_mb（默认 512MB）。
  const downloadMaxSaveBtn = $("#downloadMaxMbSave");
  if (downloadMaxSaveBtn) {
    downloadMaxSaveBtn.addEventListener("click", async () => {
      const input = $("#downloadMaxMb");
      const raw = input ? Number(input.value) : NaN;
      if (!Number.isInteger(raw) || raw < 1 || raw > 4096) {
        toast(T("下载大小上限必须是 1–4096 的整数"), true);
        return;
      }
      try {
        await api("/api/tools/config", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ download_max_mb: raw }),
        });
        await refresh();
        toast(T("下载大小上限已改为 {n} MB", { n: String(raw) }));
      } catch (e) { toast(e.message, true); }
    });
  }
  const downloadMaxInput = $("#downloadMaxMb");
  if (downloadMaxInput) {
    downloadMaxInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && downloadMaxSaveBtn) downloadMaxSaveBtn.click();
    });
  }

  document.querySelectorAll("#tierPills button").forEach((b) => {
    b.addEventListener("click", async () => {
      const tier = b.dataset.tier;
      if (tier === "custom") {
        const m = trustCard();
        const cur = m.tools_tier === "custom" ? (m.tools_custom || [])
          : tierCatalogTools(m.tools_tier || "tier2");
        tierDraft = { role: state.selected, custom: cur.slice() };
        renderTrust();
        return;
      }
      tierDraft = null;
      await setToolTier(tier);
    });
  });
  const tierToolsBox = $("#tierTools");
  if (tierToolsBox) {
    tierToolsBox.addEventListener("change", () => {
      const picked = collectTierTools();
      tierDraft = { role: state.selected, custom: picked };
    });
  }
  const tierSaveBtn = $("#tierSave");
  if (tierSaveBtn) {
    tierSaveBtn.addEventListener("click", async () => {
      const custom = collectTierTools();
      const ok = await setToolTier("custom", custom);
      if (ok) {
        tierDraft = null;
        renderTrust();
      }
    });
  }
  const trustToolsSel = $("#trustTools");
  if (trustToolsSel) {
    trustToolsSel.addEventListener("change", async () => {
      const m = trustCard();
      if (!m || !m.exists) { toast(T("先选一张有模型文件的卡"), true); return; }
      try {
        await api("/api/trust", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: state.selected, tools_level: trustToolsSel.value }),
        });
        await refresh();
        toast(T("工具权限已改：{label}", {
          label: T(TRUST_TOOLS_TEXT[trustToolsSel.value] || trustToolsSel.value),
        }));
      } catch (e) {
        toast(e.message, true);
        renderTrust();
      }
    });
  }

  // 自绘下拉：原生 select 的弹出层在 Linux 深色主题下会变纯黑
  if (window.TLSelect) {
    ["#trustTools", "#trustBase"].forEach((id) => {
      const el = $(id);
      if (el) TLSelect.enhance(el);
    });
  }
