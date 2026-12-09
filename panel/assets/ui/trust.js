// trust.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 信任等级 / 工具权限 ----------------
  const TRUST_META = {
    conservative: { label: "保守", ask: "always", steps: 3, desc: "每次写 / 删 / 执行都确认（读取不弹）" },
    standard: { label: "标准", ask: "kind", steps: 8, desc: "写 / 删 / 执行每类第一次问（读取不弹）" },
    lenient: { label: "宽松", ask: "risk", steps: 15, desc: "只有执行命令 / 删除 / 工作区外写才问" },
    custom: { label: "自定义", ask: "kind", steps: 8, desc: "自己定询问策略和步数" },
  };
  const TRUST_ASK_TEXT = { always: "每次都问", kind: "同类问一次", risk: "只问高危",
                            never: "从不询问（高危除外）" };
  const TRUST_TOOLS_TEXT = { off: "关闭", read: "只读", write: "可写", full: "可执行" };
  const TRUST_RANK = { conservative: 0, standard: 1, lenient: 2, custom: 1 };
  const trustSuggestCache = {};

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
    const steps = trustDraft ? trustDraft.steps
      : (m.trust_steps || (TRUST_META[baseLevel] || {}).steps || 8);
    $("#trustLine").innerHTML = T("询问：<b>{ask}</b> · 最多 <b>{steps}</b> 步", {
      ask: esc(T(TRUST_ASK_TEXT[ask] || ask)),
      steps: steps,
    })
      + (level === "custom" ? "" : T("（{desc}）", { desc: esc(T((TRUST_META[baseLevel] || {}).desc || "")) }));
    $("#trustCustom").style.display = level === "custom" ? "flex" : "none";
    if (level === "custom") {
      $("#trustAsk").value = ask;
      $("#trustSteps").value = steps;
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

  async function setTrust(level, ask, steps) {
    const m = trustCard();
    if (!m || !m.exists) { toast(T("先选一张有模型文件的卡"), true); return false; }
    const payload = { model: state.selected, trust: level };
    if (level === "custom") {
      payload.ask = ask || $("#trustAsk").value;
      payload.steps = steps != null ? steps : Number($("#trustSteps").value);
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
          steps: Number(m.trust_steps) || (TRUST_META.custom || {}).steps || 8,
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
  ["#trustAsk", "#trustSteps"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.addEventListener("input", () => {
      if (trustDraft && trustDraft.level === "custom") {
        trustDraft.ask = $("#trustAsk").value;
        trustDraft.steps = Number($("#trustSteps").value) || 8;
      }
    });
  });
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
    const steps = Number($("#trustSteps").value) || 8;
    const ok = await setTrust("custom", ask, steps);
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
