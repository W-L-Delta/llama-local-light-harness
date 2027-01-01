// trust.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 信任等级 / 工具权限 ----------------
  const TRUST_META = {
    conservative: { label: "保守", ask: "always", desc: "每次写 / 删 / 执行都确认（读取不弹）" },
    standard: { label: "标准", ask: "kind", desc: "写 / 删 / 执行每类第一次问（读取不弹）" },
    lenient: { label: "宽松", ask: "risk", desc: "只有执行命令 / 删除 / 工作区外写才问" },
    custom: { label: "自定义", ask: "kind", desc: "自己定询问策略和每个工具的每轮次数" },
  };
  const TRUST_ASK_TEXT = { always: "每次都问", kind: "同类问一次", risk: "只问高危",
                            never: "从不询问（仅越界会问）" };
  const TRUST_TOOLS_TEXT = { off: "关闭", read: "只读", write: "可写", full: "可执行" };
  const TRUST_RANK = { conservative: 0, standard: 1, lenient: 2, custom: 1 };
  const trustSuggestCache = {};

  // 每工具每轮上限：0=每次都问，-1=不限，1..999
  const TRUST_TOOLS = ["list_dir", "read_file", "glob", "grep", "write_file", "edit_file",
                       "apply_patch", "delete_file", "move_file", "todo_write",
                       "web_search", "web_fetch", "run_command", "run_python",
                       "run_in_background", "read_output", "stop_background",
                       "list_jobs", "view_image",
                       "system_info", "get_time", "ask_user", "http_request",
                       "recall_context"];
  const STANDARD_LIMITS = {"list_dir": 10, "read_file": 15, "glob": 6, "grep": 8,
                           "write_file": 4, "edit_file": 5, "apply_patch": 3,
                           "delete_file": 2, "move_file": 2, "todo_write": 8,
                           "web_search": 4, "web_fetch": 5, "run_command": 2,
                           "run_python": 2, "run_in_background": 1, "read_output": 15,
                           "stop_background": 5, "list_jobs": 15,
                           "view_image": 8, "system_info": 4, "get_time": 6,
                           "ask_user": 3, "http_request": 4,
                           "recall_context": 12};
  const TIER_META = {
    tier1: { label: "档 1", desc: "极简通才：少而通用，适合小模型" },
    tier2: { label: "档 2", desc: "标准：补上搜索、文件管理、系统信息" },
    tier3: { label: "档 3", desc: "完整：所有工具，适合大模型/MoE" },
    custom: { label: "自定义", desc: "手动勾选这张卡可用的工具" },
  };
  let tierDraft = null;

  function limitsOf(m) {
    const raw = (m && m.trust_limits) || {};
    const out = {};
    TRUST_TOOLS.forEach((name) => {
      const v = Number(raw[name]);
      out[name] = Number.isFinite(v) ? Math.max(-1, Math.min(999, Math.trunc(v)))
        : (STANDARD_LIMITS[name] || 8);
    });
    return out;
  }

  function limitsSummary(limits) {
    return TRUST_TOOLS.map((n) => n + " " + (limits[n] === -1 ? "∞" : limits[n])).join(" · ");
  }

  // 2.5s 轮询会反复调 renderTrust()。自定义限额/工具等级这两块以前每次都 innerHTML
  // 重建整棵树 → 正在输入的数字框/复选框失焦、输入法组合中断。现在同一张卡已建好时
  // 只就地同步值（且不碰当前焦点所在的控件），只有切卡或工具清单变了才重建 DOM。
  let limitsBuiltRole = null;
  let tierBuiltRole = null;

  function renderLimitInputs(limits) {
    const box = $("#trustLimits");
    if (!box) return;
    if (limitsBuiltRole === state.selected) {
      const inputs = TRUST_TOOLS.map((name) => box.querySelector('input[data-limit="' + name + '"]'));
      if (inputs.length && inputs.every(Boolean)) {
        // 复用节点时说明文字仍要按当前语言重写（语言切换会走 renderTrust）
        const hintEl = box.querySelector(".hint");
        if (hintEl) hintEl.textContent = T("每轮每个工具各自的次数上限：0 = 每次都问，-1 = 不限");
        inputs.forEach((el, i) => {
          if (document.activeElement === el) return;
          const want = String(limits[TRUST_TOOLS[i]]);
          if (String(el.value) !== want) el.value = want;
        });
        return;
      }
    }
    box.innerHTML = '<div class="hint" style="margin:2px 0 3px">'
      + esc(T("每轮每个工具各自的次数上限：0 = 每次都问，-1 = 不限")) + "</div>"
      + '<div style="display:grid;grid-template-columns:repeat(3,minmax(120px,1fr));gap:4px 10px">'
      + TRUST_TOOLS.map((name) => '<label style="display:flex;gap:6px;align-items:center;font-size:12px">'
          + '<span style="flex:1">' + esc(name) + "</span>"
          + '<input type="number" data-limit="' + name + '" min="-1" max="999" step="1" value="'
          + limits[name] + '" style="width:74px">'
          + "</label>").join("")
      + "</div>";
    limitsBuiltRole = state.selected;
  }

  function collectLimits() {
    const out = {};
    TRUST_TOOLS.forEach((name) => {
      const el = document.querySelector('#trustLimits input[data-limit="' + name + '"]');
      const v = el ? Number(el.value) : NaN;
      out[name] = Number.isFinite(v) ? Math.max(-1, Math.min(999, Math.trunc(v)))
        : (STANDARD_LIMITS[name] || 8);
    });
    return out;
  }

  // 选「从不询问」：两道确认，第二道是最后一道闸
  function confirmNever() {
    const line1 = T("要把「询问」改成「从不询问」吗？\n\n"
      + "此后这张卡在下列操作上【不再弹窗】：\n"
      + "  • 执行命令（shell）\n"
      + "  • 删除文件（delete）\n"
      + "  • 写入 / 修改文件（含工作区内）\n\n"
      + "仍然会问的只剩两种：\n"
      + "  • 目标在工作区外（每一次都问）\n"
      + "  • 某个工具超过本轮次数上限（每一次都问）\n\n"
      + "模型可以在无人值守的情况下连续改文件、删文件、执行命令。\n"
      + "审计日志仍会记录，但不会阻止。");
    if (!confirm(line1)) return false;
    return confirm(T("最后确认：确定关闭这张卡的所有审批提示？此选择会写进配置文件。"));
  }

  // 「自定义」正在编辑时，轮询重绘不能被服务端旧值顶掉（实测：点自定义几秒后跳回去）
  let trustDraft = null;
  let trustAskSeq = 0;   // 预设档改询问策略的保存序号：慢回包/切卡不能清掉后来的编辑

  // 切模型卡时立刻作废草稿：
  // 以前只靠 2.5s 轮询里 renderTrust 的 role 检查，切卡后这段时间里点「保存」
  // 会把上一张卡的自定义 ask/steps 写到新卡上；切卡时同步清掉并立即重绘。
  function resetTrustDraft() {
    trustDraft = null;
    trustAskSeq += 1;
    tierDraft = null;
  }

  function trustCard() {
    const ms = (state.data && state.data.models) || {};
    return ms[state.selected] || {};
  }

  // 这张卡当前生效的询问策略：卡上 trust_ask 优先（可独立于等级覆盖），否则用该档默认。
  function effectiveAsk(m) {
    const lvl = (m && m.trust) || "standard";
    return (m && m.trust_ask) || (TRUST_META[lvl] || {}).ask || "kind";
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

  function renderTierCheckboxes(selected) {
    const box = $("#tierTools");
    if (!box) return;
    const picked = new Set(selected || []);
    const names = allToolNames();
    if (tierBuiltRole === state.selected) {
      const existing = Array.from(box.querySelectorAll("input[data-tier-tool]") || []);
      const sameTools = existing.length === names.length
        && names.every((name, i) => existing[i].dataset.tierTool === name);
      if (sameTools) {
        // 只同步勾选状态；焦点所在的复选框不动，避免轮询把键盘 Space 的切换/焦点冲掉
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
    ["#trustTools", "#trustAsk"].forEach((id) => {
      const el = $(id);
      if (el) TLSelect.sync(el);
    });
  }

  function renderTrust() {
    const m = trustCard();
    if (trustDraft && trustDraft.role !== state.selected) trustDraft = null;
    const baseLevel = m.trust || "standard";
    const level = trustDraft ? trustDraft.level : baseLevel;
    $("#trustWho").textContent = m.label ? T("当前卡片：{label}", { label: m.label }) : "—";
    document.querySelectorAll("#trustPills button").forEach((b) => {
      b.classList.toggle("on", b.dataset.trust === level);
    });
    const ask = trustDraft ? trustDraft.ask : effectiveAsk(m);
    const limits = trustDraft ? trustDraft.limits : limitsOf(m);
    // 这一长段询问策略/每轮限额不再直接堆在卡面上，收进旁边的问号圈；
    // title/data-tip 由 tooltip.js 在 hover/点击时显示完整纯文本。
    const presetAsk = (TRUST_META[baseLevel] || {}).ask || "kind";
    const askOverridden = baseLevel !== "custom" && ask !== presetAsk;
    const trustLineText = T("询问：{ask} · 每轮限额：{limits}", {
      ask: T(TRUST_ASK_TEXT[ask] || ask),
      limits: limitsSummary(limits),
    })
      + (level === "custom" || askOverridden
        ? "" : T("（{desc}）", { desc: T((TRUST_META[baseLevel] || {}).desc || "") }));
    const trustLine = $("#trustLine");
    if (trustLine) {
      trustLine.title = trustLineText;
      trustLine.setAttribute("data-tip", trustLineText);
      trustLine.setAttribute("aria-label", trustLineText);
    }
    $("#trustCustom").style.display = level === "custom" ? "flex" : "none";
    const limitsBox = $("#trustLimits");
    if (limitsBox) limitsBox.style.display = level === "custom" ? "block" : "none";
    // 询问策略对每个等级都可见可调（不再收在 #trustCustom 里）；只有自定义档的逐工具限额
    // 还需要草稿 + 保存按钮。
    $("#trustAsk").value = ask;
    if (level === "custom") renderLimitInputs(limits);
    const toolsSel = $("#trustTools");
    if (toolsSel) toolsSel.value = m.tools_level || "off";
    const toolsHint = $("#trustToolsHint");
    if (toolsHint) {
      toolsHint.title = T("只对这张卡生效；权限上限是硬闸门，工具档位只决定给模型看哪些工具。");
    }
    renderTierSection(m);
    if (typeof renderToolSurface === "function") renderToolSurface(m);
    const roundsEl = $("#maxRounds");
    if (roundsEl && document.activeElement !== roundsEl) {
      const r = Number(state.data && state.data.maxRounds);
      roundsEl.value = (Number.isFinite(r) && r >= 1 && r <= 999) ? String(Math.trunc(r)) : "50";
    }
    const dlEl = $("#downloadMaxMb");
    if (dlEl && document.activeElement !== dlEl) {
      const d = Number(state.data && state.data.downloadMaxMb);
      dlEl.value = (Number.isFinite(d) && d >= 1 && d <= 4096) ? String(Math.trunc(d)) : "512";
    }
    trustSyncSelects();
    renderTrustAuto(m.role, m);
  }

  let trustAutoSeq = 0;
  async function renderTrustAuto(role, m) {
    if (!role) return;
    // 慢回包可能晚于切卡才到：用序号 + 当前选中角色双重校验，旧角色/旧请求不能覆盖新卡的提示。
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
          if (autoEl) autoEl.textContent = "";
        }
        return;
      }
    }
    if (!stillCurrent()) return;
    const autoEl = $("#trustAuto");
    if (!autoEl) return;
    const reasons = (j.reasons || []).map(trustReasonText).join(" · ");
    const manual = m && m.trust_explicit && m.trust !== j.level;
    autoEl.innerHTML = T("自动判定：<b>{label}</b>（{reasons}）", {
      label: esc(T(j.label || j.level)),
      reasons: esc(reasons),
    })
      + (manual ? T(" · 当前为手动选择") : "")
      + (j.lenient_ok ? "<br>" + esc(T("这个模型能力足以用「宽松」——但宽松等于基本不设防，想清楚再选。")) : "");
  }

  async function setTrust(level, ask, limits) {
    const m = trustCard();
    if (!m || !m.exists) { toast(T("先选一张有模型文件的卡"), true); return false; }
    const payload = { model: state.selected, trust: level };
    if (level === "custom") {
      payload.ask = ask || $("#trustAsk").value;
      payload.limits = limits || collectLimits();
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

  // 预设档改「询问」：只保存 ask（等级与每轮限额不动）；自定义档仍走草稿 + 保存。
  async function setAsk(ask) {
    const m = trustCard();
    if (!m || !m.exists) { toast(T("先选一张有模型文件的卡"), true); return false; }
    try {
      await api("/api/trust", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: state.selected, ask }),
      });
      trustSuggestCache[state.selected] = null;
      await refresh();
      toast(T("询问策略已改：{ask}", { ask: T(TRUST_ASK_TEXT[ask] || ask) }));
      return true;
    } catch (e) { toast(e.message, true); return false; }
  }

  document.querySelectorAll("#trustPills button").forEach((b) => {
    b.addEventListener("click", () => {
      const level = b.dataset.trust;
      trustAskSeq += 1;   // 切档时作废还在飞的 ask 保存
      if (level === "custom") {
        // 只是进入编辑态：先存成草稿，轮询重绘也不会把胶囊弹回去
        const m = trustCard();
        trustDraft = {
          role: state.selected,
          level: "custom",
          ask: m.trust_ask || (TRUST_META.custom || {}).ask || "kind",
          limits: limitsOf(m),
        };
        renderTrust();
        return;
      }
      trustDraft = null;
      const cur = trustCard().trust || "standard";
      if (TRUST_RANK[level] > TRUST_RANK[cur]
        && !confirm(T("放宽到「{label}」：{desc}\n\n模型误操作的机会会变大，确定改吗？", {
          label: T(TRUST_META[level].label),
          desc: T(TRUST_META[level].desc),
        }))) return;
      setTrust(level);
    });
  });
  // 卡本身已保存为 custom 时没有草稿：直接改询问策略/限额也要先建草稿，
  // 否则下一次 2.5s 轮询会按服务端旧值把非焦点字段改回去。
  function ensureCustomDraft(askValue) {
    if (trustDraft && trustDraft.level === "custom" && trustDraft.role === state.selected) return trustDraft;
    const m = trustCard();
    if (!m || m.trust !== "custom") return null;
    trustDraft = {
      role: state.selected,
      level: "custom",
      ask: askValue || m.trust_ask || (TRUST_META.custom || {}).ask || "kind",
      limits: limitsOf(m),
    };
    return trustDraft;
  }
  const askEl = $("#trustAsk");
  if (askEl) {
    askEl.addEventListener("change", async () => {
      const m = trustCard();
      const want = askEl.value;
      if (want === "never" && !confirmNever()) {
        renderTrust();
        return;
      }
      // 自定义档：仍先建草稿，点「保存」才和每轮限额一起写
      if (m && m.trust === "custom") {
        if (!trustDraft || trustDraft.level !== "custom") ensureCustomDraft(want);
        if (trustDraft && trustDraft.level === "custom") trustDraft.ask = askEl.value;
        renderTrust();
        return;
      }
      if (!m || !m.exists) { toast(T("先选一张有模型文件的卡"), true); renderTrust(); return; }
      if (want === effectiveAsk(m)) { renderTrust(); return; }
      // 预设档（保守/标准/宽松）：询问策略也可单独改。先挂草稿顶住 2.5s 轮询，
      // 再只保存 ask；成功后清草稿，失败后 renderTrust 回填服务端值。
      const seq = ++trustAskSeq;
      const role = state.selected;
      trustDraft = { role, level: m.trust || "standard", ask: want, limits: limitsOf(m) };
      renderTrust();
      await setAsk(want);
      if (seq !== trustAskSeq) return;
      if (trustDraft && trustDraft.role === role) trustDraft = null;
      renderTrust();
    });
  }
  const limitsEl = $("#trustLimits");
  if (limitsEl) {
    limitsEl.addEventListener("input", () => {
      if (!trustDraft || trustDraft.level !== "custom") ensureCustomDraft();
      if (trustDraft && trustDraft.level === "custom") trustDraft.limits = collectLimits();
    });
    // 保存时若含 -1，单独再提示一次（-1 等于取消该工具的次数上限）
    $("#trustSave").addEventListener("click", (e) => {
      const limits = collectLimits();
      const unlimited = TRUST_TOOLS.filter((n) => limits[n] === -1);
      if (unlimited.length
        && !confirm(T("这些工具的次数上限被设为 -1（不限）：{list}\n\n"
          + "限额是超限后强制审批的依据，设为不限等于取消这道提示；"
          + "模型可以在一轮里反复调用它们。\n\n确定这样保存吗？",
          { list: unlimited.join(" / ") }))) {
        e.stopImmediatePropagation();
        e.preventDefault();
      }
    }, true);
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
        // 保存失败把下拉回填成服务端值：否则界面停在没写进去的权限上
        renderTrust();
      }
    });
  }
  $("#trustSave").addEventListener("click", async () => {
    const ask = $("#trustAsk").value;
    const ok = await setTrust("custom", ask, collectLimits());
    if (ok) {
      trustDraft = null;
      renderTrust();
    }
  });

  // 全局总回合上限：存在 [tools] max_rounds，所有模型卡共用；不在每工具限额里。
  const maxRoundsSaveBtn = $("#maxRoundsSave");
  if (maxRoundsSaveBtn) {
    maxRoundsSaveBtn.addEventListener("click", async () => {
      const input = $("#maxRounds");
      const raw = input ? Number(input.value) : NaN;
      if (!Number.isInteger(raw) || raw < 1 || raw > 999) {
        toast(T("总回合上限必须是 1–999 的整数"), true);
        return;
      }
      try {
        await api("/api/tools/config", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ max_rounds: raw }),
        });
        await refresh();
        toast(T("总回合上限已改为 {n}", { n: String(raw) }));
      } catch (e) { toast(e.message, true); }
    });
  }
  const maxRoundsInput = $("#maxRounds");
  if (maxRoundsInput) {
    maxRoundsInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && maxRoundsSaveBtn) maxRoundsSaveBtn.click();
    });
  }

  // 全局下载大小上限：存在 [tools] download_max_mb（默认 512MB），download_file 单次最多用到这里。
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

  // 自绘下拉：原生 select 的弹出层在 Linux 深色主题下会变纯黑
  if (window.TLSelect) {
    ["#trustTools", "#trustAsk"].forEach((id) => {
      const el = $(id);
      if (el) TLSelect.enhance(el);
    });
  }
