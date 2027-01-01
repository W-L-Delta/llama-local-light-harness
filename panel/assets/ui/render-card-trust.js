// render-card-trust.js —— 新建模型卡弹窗的信任等级 / 工具档位自动判定
// 说明：由 render-card.js 的 newModelCard 调用 initNewCardTrust(mask, currentModel)；
// 与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  function initNewCardTrust(mask, currentModel) {
    // ---- 信任等级：按模型能力自动填充，改了就警告 ----
    const trustSel = mask.querySelector("#nmTrust");
    const trustAutoEl = mask.querySelector("#nmTrustAuto");
    const trustHint = mask.querySelector("#nmTrustHint");
    const trustAskEl = mask.querySelector("#nmTrustAsk");
    const tierSel = mask.querySelector("#nmToolTier");
    const tierHint = mask.querySelector("#nmTierHint");
    let autoTrust = "standard", autoInfo = null, trustTouched = false;
    let autoTier = "tier2", tierTouched = false;
    let trustSeq = 0;
    let askTouched = false;
    // 询问策略不再只在自定义档出现：建卡弹窗任何档位都能选；切到预设档时回到该档默认值。
    let lastAsk = (TRUST_META[trustSel.value] || {}).ask || "kind";
    trustAskEl.value = lastAsk;
    const applyPresetAsk = (level) => {
      if (level === "custom") return;
      lastAsk = (TRUST_META[level] || {}).ask || "kind";
      trustAskEl.value = lastAsk;
    };

    const syncTrustHint = () => {
      const cur = trustSel.value;
      if (autoInfo) {
        trustAutoEl.innerHTML = T("自动判定：<b>{label}</b>（{reasons}）", {
          label: esc(T(autoInfo.label || autoInfo.level)),
          reasons: esc((autoInfo.reasons || []).map(trustReasonText).join(" · ")),
        }) + (autoInfo.lenient_ok ? "<br>" + esc(T("这个模型能力足以用「宽松」，但宽松等于基本不设防。")) : "");
      } else {
        trustAutoEl.textContent = "";
      }
      if (cur !== autoTrust) {
        trustHint.style.color = "var(--amber)";
        trustHint.textContent = T("⚠ 已偏离自动判定（{label}）：{desc}", {
          // 表里的 label/desc 是中文源文，必须再包一层 T()，否则英文界面会漏中文
          label: T((TRUST_META[autoTrust] || {}).label || ""),
          desc: T((TRUST_META[cur] || {}).desc || ""),
        });
      } else {
        trustHint.style.color = "";
        trustHint.textContent = "";
      }
    };

    const syncTrust = async () => {
      const f = currentModel();
      if (!f) return;
      // 请求在飞时文件可能已被改掉：序号 + 当前文件都要匹配，慢回包不能覆盖新文件的建议
      const seq = ++trustSeq;
      const stillCurrent = () => seq === trustSeq && currentModel() === f;
      try {
        const r = await fetch("/api/trust/suggest?file=" + encodeURIComponent(f), { cache: "no-store" });
        const j = await r.json();
        if (!r.ok) return;
        if (!stillCurrent()) return;
        autoInfo = j;
        autoTrust = j.level;
        autoTier = j.tools_tier || "tier2";
        if (!trustTouched) trustSel.value = j.level;
        if (!askTouched) applyPresetAsk(trustSel.value);
        if (tierSel && !tierTouched && (autoTier === "tier1" || autoTier === "tier2" || autoTier === "tier3")) {
          tierSel.value = autoTier;
        }
        if (typeof applyNewCardTierSuggestion === "function") applyNewCardTierSuggestion(autoTier);
        if (tierHint) tierHint.textContent = T("自动推荐：{label}；建卡后可在左栏「信任与权限」调整", {
          label: T({ tier1: "档 1", tier2: "档 2", tier3: "档 3" }[autoTier] || "档 2"),
        });
        syncTrustHint();
      } catch (e) { /* 判定失败就用默认 */ }
    };
    if (tierSel) {
      tierSel.addEventListener("change", () => {
        tierTouched = true;
        if (tierHint) tierHint.textContent = T("已手动选择；建卡后可在左栏「信任与权限」调整");
      });
    }

    const confirmNever = () => {
      const line1 = T(
        "要把「询问」改成「从不询问」吗？\n\n"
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
    };
    trustAskEl.addEventListener("change", () => {
      if (trustAskEl.value === "never" && !confirmNever()) {
        trustAskEl.value = lastAsk;
        return;
      }
      lastAsk = trustAskEl.value;
      askTouched = true;
    });

    trustSel.addEventListener("change", () => {
      const v = trustSel.value;
      if (v !== autoTrust) {
        const wider = (TRUST_RANK[v] || 0) > (TRUST_RANK[autoTrust] || 0) || v === "custom";
        const msg = wider
          ? T("自动判定是「{auto}」，你要改成「{next}」。\n\n{desc}\n\n放宽后模型连续误操作的机会会变大（尤其小模型/工具调用不稳的）。确定改吗？", {
            auto: T((TRUST_META[autoTrust] || {}).label || ""),
            next: T((TRUST_META[v] || {}).label || ""),
            desc: T((TRUST_META[v] || {}).desc || ""),
          })
          : T("自动判定是「{auto}」，收紧成「{next}」：\n\n{desc}\n\n会更频繁打断你。确定改吗？", {
            auto: T((TRUST_META[autoTrust] || {}).label || ""),
            next: T((TRUST_META[v] || {}).label || ""),
            desc: T((TRUST_META[v] || {}).desc || ""),
          });
        if (!confirm(msg)) {
          trustSel.value = autoTrust;
          syncTrustHint();
          return;
        }
      }
      trustTouched = true;
      askTouched = false;
      applyPresetAsk(v);
      syncTrustHint();
    });

    return {
      sync: syncTrust,
      syncHint: syncTrustHint,
      trustSel: trustSel,
      trustAskEl: trustAskEl,
      tierSel: tierSel,
      get autoTier() { return autoTier; },
    };
  }
