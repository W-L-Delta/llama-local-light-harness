// render-card-trust.js —— 新建模型卡弹窗的信任等级 / 最大轮次自动判定
// 说明：由 render-card.js 的 newModelCard 调用 initNewCardTrust(mask, currentModel)；
// 与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  function initNewCardTrust(mask, currentModel) {
    const trustSel = mask.querySelector("#nmTrust");
    const trustAutoEl = mask.querySelector("#nmTrustAuto");
    const trustHint = mask.querySelector("#nmTrustHint");
    const roundsEl = mask.querySelector("#nmMaxRounds");
    const roundsHelp = mask.querySelector("#nmMaxRoundsHelp");
    const tierSel = mask.querySelector("#nmToolTier");
    const tierHint = mask.querySelector("#nmTierHint");
    let autoTrust = "t2", autoInfo = null, trustTouched = false;
    let autoRounds = 24, roundsTouched = false;
    let autoTier = "t2", tierTouched = false;
    let trustSeq = 0;

    const syncTrustHint = () => {
      const cur = trustSel.value;
      if (autoInfo) {
        const text = T("自动判定：{label}（{reasons}）", {
          label: T(autoInfo.label || autoInfo.level),
          reasons: (autoInfo.reasons || []).map(trustReasonText).join(" · "),
        });
        trustAutoEl.title = text;
        trustAutoEl.setAttribute("data-tip", text);
        trustAutoEl.setAttribute("aria-label", text);
      } else {
        trustAutoEl.title = T("自动判定");
        trustAutoEl.setAttribute("aria-label", T("自动判定"));
      }
      if (cur !== autoTrust) {
        trustHint.style.color = "var(--amber)";
        trustHint.textContent = T("⚠ 已偏离自动判定（{label}）：{desc}", {
          label: T((TRUST_META[autoTrust] || {}).label || ""),
          desc: T((TRUST_META[cur] || {}).desc || ""),
        });
      } else {
        trustHint.style.color = "";
        trustHint.textContent = "";
      }
    };

    const syncRoundsHelp = () => {
      if (!roundsHelp) return;
      const cur = roundsEl ? Number(roundsEl.value) : NaN;
      const text = T("自动推荐：{auto} 轮（可改）；当前为{cur}。", {
        auto: String(autoRounds),
        cur: roundsTouched && Number.isFinite(cur) ? T("手动设置") : T("自动推荐"),
      });
      roundsHelp.title = text;
      roundsHelp.setAttribute("data-tip", text);
      roundsHelp.setAttribute("aria-label", text);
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
        autoRounds = Number(j.max_rounds) || 24;
        autoTier = j.tools_tier || "tier2";
        if (!trustTouched) trustSel.value = j.level;
        if (roundsEl && !roundsTouched) roundsEl.value = String(autoRounds);
        if (tierSel && !tierTouched && (autoTier === "tier1" || autoTier === "tier2" || autoTier === "tier3")) {
          tierSel.value = autoTier;
        }
        if (typeof applyNewCardTierSuggestion === "function") applyNewCardTierSuggestion(autoTier);
        if (tierHint) tierHint.textContent = T("自动推荐：{label}；建卡后可在左栏「harness 功能（模型卡）」调整", {
          label: T({ tier1: "档 1", tier2: "档 2", tier3: "档 3" }[autoTier] || "档 2"),
        });
        syncTrustHint();
        syncRoundsHelp();
      } catch (e) { /* 判定失败就用默认 */ }
    };
    if (tierSel) {
      tierSel.addEventListener("change", () => {
        tierTouched = true;
        if (tierHint) tierHint.textContent = T("已手动选择；建卡后可在左栏「harness 功能（模型卡）」调整");
      });
    }
    if (roundsEl) {
      roundsEl.addEventListener("input", () => {
        roundsTouched = true;
        syncRoundsHelp();
      });
    }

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
      syncTrustHint();
    });

    return {
      sync: syncTrust,
      syncHint: syncTrustHint,
      trustSel: trustSel,
      roundsEl: roundsEl,
      tierSel: tierSel,
      get autoTier() { return autoTier; },
    };
  }
