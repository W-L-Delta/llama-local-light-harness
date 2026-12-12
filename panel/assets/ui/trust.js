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
  const TRUST_TOOLS = ["list", "glob", "grep", "read", "todo", "write", "edit",
                       "apply_patch", "delete", "web_search", "web_fetch", "shell"];
  const STANDARD_LIMITS = {"list": 10, "glob": 6, "grep": 8, "read": 15, "todo": 8,
                           "write": 4, "edit": 5, "apply_patch": 3, "delete": 2,
                           "web_search": 4, "web_fetch": 5, "shell": 2};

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

  function renderLimitInputs(limits) {
    const box = $("#trustLimits");
    if (!box) return;
    box.innerHTML = '<div class="hint" style="margin:2px 0 3px">'
      + esc(T("每轮每个工具各自的次数上限：0 = 每次都问，-1 = 不限")) + "</div>"
      + '<div style="display:grid;grid-template-columns:repeat(3,minmax(120px,1fr));gap:4px 10px">'
      + TRUST_TOOLS.map((name) => '<label style="display:flex;gap:6px;align-items:center;font-size:12px">'
          + '<span style="flex:1">' + esc(name) + "</span>"
          + '<input type="number" data-limit="' + name + '" min="-1" max="999" step="1" value="'
          + limits[name] + '" style="width:74px">'
          + "</label>").join("")
      + "</div>";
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

  // 「自定义」正在编辑时，轮询重绘不能被服务端旧值顶掉（用户反馈：点自定义几秒后跳回去）
  let trustDraft = null;
  let globalCeiling = "";

  // 切模型卡时立刻作废草稿（控制台 P2-4）：
  // 以前只靠 2.5s 轮询里 renderTrust 的 role 检查，切卡后这段时间里点「保存」
  // 会把上一张卡的自定义 ask/steps 写到新卡上；切卡时同步清掉并立即重绘。
  function resetTrustDraft() {
    trustDraft = null;
  }

  function trustCard() {
    const ms = (state.data && state.data.models) || {};
    return ms[state.selected] || {};
  }

  function trustSyncSelects() {
    if (!window.TLSelect) return;
    ["#trustTools", "#trustAsk", "#trustGlobalCeiling"].forEach((id) => {
      const el = $(id);
      if (el) TLSelect.sync(el);
    });
  }

  async function loadToolsConfig() {
    try {
      const j = await fetch("/api/tools", { cache: "no-store" }).then((r) => r.json());
      globalCeiling = j.ceiling || j.level || "full";
      const sel = $("#trustGlobalCeiling");
      if (sel) { sel.value = globalCeiling; TLSelect && TLSelect.sync(sel); }
      const hint = $("#trustCeilingHint");
      if (hint) {
        hint.textContent = T("本机上限：{perm}（对所有卡生效；会话权限取它和上面的卡上限中更小的）",
          { perm: T(TRUST_TOOLS_TEXT[globalCeiling] || globalCeiling) });
      }
    } catch (e) { /* 面板刚起时读不到，下一轮再试 */ }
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
    const ask = trustDraft ? trustDraft.ask
      : (m.trust_ask || (TRUST_META[baseLevel] || {}).ask || "kind");
    const limits = trustDraft ? trustDraft.limits : limitsOf(m);
    $("#trustLine").innerHTML = T("询问：<b>{ask}</b> · 每轮限额：{limits}", {
      ask: esc(T(TRUST_ASK_TEXT[ask] || ask)),
      limits: esc(limitsSummary(limits)),
    })
      + (level === "custom" ? "" : T("（{desc}）", { desc: esc(T((TRUST_META[baseLevel] || {}).desc || "")) }));
    $("#trustCustom").style.display = level === "custom" ? "flex" : "none";
    const limitsBox = $("#trustLimits");
    if (limitsBox) limitsBox.style.display = level === "custom" ? "block" : "none";
    if (level === "custom") {
      $("#trustAsk").value = ask;
      renderLimitInputs(limits);
    }
    const toolsSel = $("#trustTools");
    if (toolsSel) toolsSel.value = m.tools_level || "off";
    const toolsHint = $("#trustToolsHint");
    if (toolsHint) {
      toolsHint.textContent = T("只对这张卡生效：只读 = 只能读文件，可写 = 能改文件，可执行 = 能跑命令");
    }
    trustSyncSelects();
    renderTrustAuto(m.role, m);
  }

  async function renderTrustAuto(role, m) {
    if (!role) return;
    let j = trustSuggestCache[role];
    if (!j) {
      try {
        const r = await fetch("/api/trust/suggest?model=" + encodeURIComponent(role), { cache: "no-store" });
        j = await r.json();
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        trustSuggestCache[role] = j;
      } catch (e) {
        $("#trustAuto").textContent = "";
        return;
      }
    }
    const reasons = (j.reasons || []).map(trustReasonText).join(" · ");
    const manual = m && m.trust_explicit && m.trust !== j.level;
    $("#trustAuto").innerHTML = T("自动判定：<b>{label}</b>（{reasons}）", {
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

  document.querySelectorAll("#trustPills button").forEach((b) => {
    b.addEventListener("click", () => {
      const level = b.dataset.trust;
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
  const askEl = $("#trustAsk");
  if (askEl) {
    askEl.addEventListener("change", () => {
      if (askEl.value === "never" && !confirmNever()) {
        askEl.value = (trustDraft && trustDraft.ask) || "kind";
        return;
      }
      if (trustDraft && trustDraft.level === "custom") trustDraft.ask = askEl.value;
    });
  }
  const limitsEl = $("#trustLimits");
  if (limitsEl) {
    limitsEl.addEventListener("input", () => {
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
        // 保存失败把下拉回填成服务端值（控制台 P2-6）：否则界面停在没写进去的权限上
        renderTrust();
      }
    });
  }
  const trustCeilingSel = $("#trustGlobalCeiling");
  if (trustCeilingSel) {
    trustCeilingSel.addEventListener("change", async () => {
      try {
        await api("/api/tools/config", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ceiling: trustCeilingSel.value }),
        });
        globalCeiling = trustCeilingSel.value;
        toast(T("本机工具上限已改：{perm}", {
          perm: T(TRUST_TOOLS_TEXT[trustCeilingSel.value] || trustCeilingSel.value),
        }));
        await loadToolsConfig();
      } catch (e) { toast(e.message, true); await loadToolsConfig(); }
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

  // 自绘下拉：原生 select 的弹出层在 Linux 深色主题下会变纯黑
  if (window.TLSelect) {
    ["#trustTools", "#trustAsk", "#trustGlobalCeiling"].forEach((id) => {
      const el = $(id);
      if (el) TLSelect.enhance(el);
    });
  }
  loadToolsConfig();
