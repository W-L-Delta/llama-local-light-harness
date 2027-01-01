(function () {
// settings.js —— 对话页模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的 import 图。

  // ---------------- 设置（工作区 + 全局）----------------
  let cfgMaxTok = {};
  let cfgVision = {};
  let cfgPrompt = {};
  let poolCfg = { enabled: false, models: [], instances: {} };
  let cfgNames = {};      // 模型 id → 控制台里设置的显示名
  let cfgAvatars = {};    // 模型 id → 自定义头像 data URL
  let panelNamesReady = false; // 已加载过一次模型名/显示名（用于判断后续轮询是否变更）
  let userAvatarDraft = "";
  let modelCatalog = [];  // 所有配置过的模型：[{id, label}]，不区分是否已载入
  let trustSig = "";      // 信任等级签名：变了就清空本会话「已问过」
  let loadedIds = new Set(); // 服务端当前真的载入了哪些
  let chatCfg = { summarize: true, sum_threshold: 0.75, sum_keep: 4 };
  async function loadPanelDefaults() {
    try {
      const j = await apiGet("/api/state");
      // 服务端口可能被改过：以面板返回的 server.base 为准，别写死 8080
      if (j && j.server && j.server.base) panelBase = j.server.base;
      const prevNamesSig = panelNamesReady ? JSON.stringify([
        cfgNames,
        (modelCatalog || []).map((c) => [c && c.id, c && c.label]),
      ]) : "";
      // 多模型常驻：base 由 currentBase() 按当前会话的模型现算，这里只刷新实例信息
      poolCfg = (j && j.pool) || { enabled: false, models: [], instances: {} };
      const map = {}, vis = {}, prompts = {}, names = {}, avatars = {};
      Object.keys(j.models || {}).forEach((k) => {
        const m = j.models[k];
        if (!m || !m.alias) return;
        if (m.max_tokens) map[m.alias] = Number(m.max_tokens);
        vis[m.alias] = !!m.vision;
        prompts[m.alias] = m.system_prompt || "";
        if (m.display_name) names[m.alias] = m.display_name;
        if (m.avatar) avatars[m.alias] = m.avatar;
      });
      cfgMaxTok = map; cfgVision = vis; cfgPrompt = prompts; cfgNames = names; cfgAvatars = avatars;
      // 收集所有配置过的模型，供下拉框列全（已载入/未载入）。
      // 空槽 / 文件不在磁盘上的卡不列：它们启动不了，选进去只会报错（base 清空后就是空槽）
      const cat = [];
      Object.keys(j.models || {}).forEach((k) => {
        const m = j.models[k];
        if (!m || !m.alias) return;
        if (m.empty || !m.exists) return;
        cat.push({ id: m.alias, label: m.label || m.alias, role: k, exists: !!m.exists,
                   family: m.family || "", avatar: m.avatar || "",
                   vision: !!m.vision,
                   ctx: Number(m.ctx) || 0,
                   tools_level: m.tools_level || "off", parallel: m.parallel || 1,
                   tools_tier: m.tools_tier || "", tools_custom: m.tools_custom || [],
                   tools_allowed: Array.isArray(m.tools_allowed) ? m.tools_allowed.slice() : null,
                   trust: m.trust || "standard", trust_ask: m.trust_ask || "kind",
                   trust_limits: m.trust_limits || {},
                   thinking: m.thinking || "auto",
                   thinking_levels: Array.isArray(m.thinking_levels) ? m.thinking_levels.slice() : [],
                   thinking_kwarg: m.thinking_kwarg || "" });
      });
      // 信任等级变了（可能改了卡）→ 本会话「已问过」记录作废，免得上一条的批准沿用到新等级。
      // 签名要持久化：只在内存里比较的话，每次刷新首次拉状态都会误判成“变了”，
      // 把本会话已批准的记录清空（表现为“同类只问一次”刷新后就失效）。
      // 服务端用 conv.toolsSig（含信任/询问/限额）变化时清审批状态 asked；
      // 这里只负责清历史遗留的 conv.trustAsked，兼容旧会话快照。
      const sig = cat.map((c) => c.id + ":" + c.trust + ":" + c.trust_ask + ":" +
        JSON.stringify(c.trust_limits || {})).join("|");
      if (sig !== trustSig) {
        trustSig = sig;
        if (conv()) conv().trustAsked = [];
        if (state && state.settings) { state.settings.trustSig = sig; save(); }
      }
      modelCatalog = cat;
      const namesSig = JSON.stringify([
        cfgNames,
        cat.map((c) => [c.id, c.label]),
      ]);
      if (panelNamesReady && namesSig !== prevNamesSig) {
        // 气泡上方头像旁的名字行用 nameFor() 现算（cfgNames、modelCatalog.label）。
        // 控制台改「显示名」后，已打开的对话页这里只更新了变量，旧 DOM 还是旧名字；
        // 只在名字口径真的变了时重绘气泡名字行与侧栏状态标题。模型下拉显示模型 id，
        // 不读 display_name / cfgNames，所以不需要为显示名重建下拉。
        try { if (typeof window.renderChat === "function") window.renderChat({ noScroll: true }); } catch (e) {}
        try { if (typeof window.renderSideStatus === "function") window.renderSideStatus(); } catch (e) {}
      }
      panelNamesReady = true;
      if (typeof window.renderThinkingPill === "function") window.renderThinkingPill();
      updateMaxtokInfo();
      updatePermChip();   // 卡信息（信任/上限/联网）到位后重刷一次
      if (j.chat) chatCfg = j.chat;
    } catch (e) {}
  }
  const MAXTOK_STEPS = [16, 32, 64, 128, 256, 512, 1024, 2048, 4096,
                        8192, 16384, 32768, 65536, 131072];
  function maxtokLabel(v) {
    return Number(v) >= 1024 ? (Math.round(Number(v) / 1024 * 10) / 10) + "K" : String(v);
  }
  function maxtokEntryFor(model) {
    const id = String(model || "");
    const list = window.modelCatalog || modelCatalog || [];
    for (let i = 0; i < list.length; i += 1) {
      if (list[i] && String(list[i].id) === id) return list[i];
    }
    return null;
  }
  function maxtokCapFor(model) {
    const entry = maxtokEntryFor(model);
    const ctx = Number(entry && entry.ctx) || 0;
    const par = Math.max(1, Number(entry && entry.parallel) || 1);
    if (ctx <= 0) return 131072;
    return Math.max(16, Math.min(131072, Math.floor(ctx / par)));
  }
  function maxtokSteps(cap) {
    const out = MAXTOK_STEPS.filter((v) => v < cap);
    out.push(cap);
    return out.filter((v, i, a) => a.indexOf(v) === i);
  }
  function syncMaxTokChips() {
    const input = $("maxTokEdit"), wrap = $("maxTokChips");
    if (!input || !wrap) return;
    const cur = String(input.value || "").trim();
    Array.prototype.forEach.call(wrap.children, (b) => {
      const on = String(b.getAttribute("data-maxtok") || "") === cur;
      b.classList.toggle("on", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }
  function renderMaxTokChips() {
    const wrap = $("maxTokChips"), input = $("maxTokEdit");
    if (!wrap) return;
    const cap = maxtokCapFor(String(window.modelId || ""));
    const steps = maxtokSteps(cap);
    wrap.setAttribute("aria-label", I18N.t("快捷档位"));
    const sig = cap + ":" + steps.join(",");
    if (wrap.dataset.sig !== sig || !wrap.children.length) {
      wrap.dataset.sig = sig;
      wrap.innerHTML = steps.map((v) =>
        '<button type="button" data-maxtok="' + v + '">' + maxtokLabel(v) + "</button>").join("");
    }
    if (!wrap._maxtokBound) {
      wrap._maxtokBound = true;
      wrap.addEventListener("click", (e) => {
        const b = e.target && e.target.closest ? e.target.closest("[data-maxtok]") : null;
        const input = $("maxTokEdit");
        if (!b || !input) return;
        input.value = b.getAttribute("data-maxtok") || "";
        syncMaxTokChips();
        try { input.focus(); } catch (e2) {}
      });
    }
    if (input) input.max = String(cap);
    const hint = $("maxtokHint");
    if (hint) hint.textContent = I18N.t("最多 {max}（受当前上下文限制，硬上限 128K）· 下一条消息生效，无需重启", { max: maxtokLabel(cap) });
    syncMaxTokChips();
  }
  function maxtokFor(model) {
    const v = Number(cfgMaxTok[model]);
    return Math.min(v >= 16 ? v : 4096, maxtokCapFor(model));
  }
  function currentMaxEntry() {
    const id = String(window.modelId || "");
    return maxtokEntryFor(id);
  }
  function updateMaxtokInfo() {
    const el = $("maxtokInfo");
    if (!el) return;
    const entry = currentMaxEntry();
    el.setAttribute("data-i18n-dynamic", "1");
    el.disabled = !entry;
    // 胶囊上只留最短可读文案；完整说明放在 title 和编辑对话框里。
    el.textContent = I18N.t("单轮上限：{n}", { n: entry ? maxtokFor(modelId) : "—" });
    el.title = entry
      ? I18N.t("点击修改单轮回答 token 数上限（下一条消息生效，无需重启）")
      : I18N.t("当前没有可用模型");
    const menu = $("maxtokMenu");
    el.setAttribute("aria-expanded", menu && !menu.hidden ? "true" : "false");
    if (!entry) closeMaxTokMenu(false);
  }

  // 输入区底部的单轮上限胶囊：点开是贴着胶囊的小浮层（不是全局模态），
  // 和思考菜单同一种视觉语言；保存仍走原请求级接口。
  function closeMaxTokMenu(restoreFocus) {
    const menu = $("maxtokMenu"), btn = $("maxtokInfo");
    if (menu) menu.hidden = true;
    if (btn) btn.setAttribute("aria-expanded", "false");
    if (restoreFocus && btn) { try { btn.focus(); } catch (e) {} }
  }
  function openMaxTokMenu() {
    const btn = $("maxtokInfo"), menu = $("maxtokMenu"), entry = currentMaxEntry();
    if (!btn || !menu || !entry || !entry.role || btn.disabled) return;
    if (typeof window.closeThinkingMenu === "function") window.closeThinkingMenu();
    const input = $("maxTokEdit");
    if (input) input.value = String(maxtokFor(entry.id));
    renderMaxTokChips();
    menu.hidden = false;
    btn.setAttribute("aria-expanded", "true");
    const inner = btn.closest(".composer .inner") || menu.parentElement;
    if (inner) {
      const br = btn.getBoundingClientRect(), ir = inner.getBoundingClientRect();
      const mw = menu.offsetWidth || 268;
      const maxLeft = Math.max(8, ir.width - mw - 8);
      menu.style.left = Math.max(8, Math.min(br.left - ir.left, maxLeft)) + "px";
    }
    if (input) setTimeout(() => { try { input.focus(); input.select(); } catch (e) {} }, 0);
  }
  // 保留既有函数名供 init/测试接线；现在打开的是输入区里的小浮层。
  function editMaxTokens() { openMaxTokMenu(); }
  async function saveMaxTokens() {
    const entry = currentMaxEntry();
    const input = $("maxTokEdit");
    if (!entry || !entry.role || !input || input.disabled) return;
    const raw = input.value.trim(), n = Number(raw);
    const cap = maxtokCapFor(entry.id);
    if (raw === "" || !Number.isInteger(n) || n < 16 || n > cap) {
      toast(I18N.t("请输入 16–{max} 之间的整数", { max: cap }));
      try { input.focus(); input.select(); } catch (e) {}
      return;
    }
    input.disabled = true;
    try {
      const r = await apiPost("/api/model/request-params", { model: entry.role, max_tokens: n });
      window.cfgMaxTok[String(entry.id)] = Number((r && r.max_tokens) || n);
      updateMaxtokInfo();
      closeMaxTokMenu(true);
      toast(I18N.t("已保存：下一条消息生效（无需重启）"));
    } catch (e) {
      toast(I18N.t("保存失败：{msg}", { msg: e && e.message ? e.message : String(e) }));
    } finally {
      input.disabled = false;
    }
  }

  // ---------------- 外观即时预览层 ----------------
  // 选色 / 背景上传 / 清除先写这里：core.syncSkinCfg 合并 accent/accentColor/background，
  // skins.tick 用 backgroundDataUrl 直接铺图，设置弹窗用 updateDefaultBackgroundUI 显示预览。
  // 预览不写 state.settings、不写 sidecar；关闭设置时丢弃，保存时由 events-settings 提交。
  function setAppearancePreview(patch) {
    const pv = window.__appearancePreview || (window.__appearancePreview = {});
    Object.assign(pv, patch || {});
    syncSkinCfg();
  }
  // 丢弃预览并回到已保存的 state.settings 外观（关闭 / 打开设置 / 恢复默认时用）。
  function resetAppearancePreview() {
    if (!window.__appearancePreview) return;
    window.__appearancePreview = null;
    syncSkinCfg();
    updateDefaultBackgroundUI();
  }

  function fillSettings() {
    const s = state.settings, w = ws();
    accentCustom = !!(s.accent && s.accent.length);
    $("sLang").value = s.language || "zh";
    // 未设置时显示默认白/蓝：拾色器要和界面实际颜色一致
    $("sAccent").value = s.accent || window.DEFAULT_THEME || "#ffffff";
    $("sAccentColor").value = s.accentColor || window.DEFAULT_ACCENT || currentAccent();
    accentColorCustom = !!s.accentColor;
    $("sSystem").value = s.system;
    $("sSysOverride").checked = !!s.sysOverride;
    $("sSysOverrideText").value = s.sysOverrideText || "";
    delete $("sSysOverrideText").dataset.dirty;
    $("sUserName").value = s.userName || "";
    $("sUserAvatarImg").src = s.userAvatar || "/assets/avatars/user.png";
    userAvatarDraft = s.userAvatar || "";
    $("sToolLevel").value = toolCfg.level || "off";
    $("sShowSpaces").checked = s.showSpaces !== false;
    $("sTextOutline").checked = s.textOutline === true;
    $("sScrollReply").value = s.scrollAfterReply === "top" ? "top" : "bottom";
    $("sStream").checked = s.stream !== false;
    $("sRootFolder").value = rootWorkspace();
    refreshSettingsTexts();
    if (window.I18N) I18N.apply(document);
  }

  // 只重译设置弹窗里的动态提示：外部切语言 / 后台重绘时调用，不写任何输入值（保住未保存草稿）。
  // 外观提示按「预览优先」判断是否自定义：选色还没保存时也不能被重译回未设置。
  function refreshSettingsTexts() {
    const s = (state && state.settings) || {};
    const pv = window.__appearancePreview || null;
    const mp = (cfgPrompt[modelId] || "").trim();
    const accentOn = (pv && typeof pv.accent === "string") ? !!pv.accent : !!s.accent;
    const accentColorOn = (pv && typeof pv.accentColor === "string") ? !!pv.accentColor : !!s.accentColor;
    $("accentColorHint").textContent = accentColorOn ? I18N.t("自定义颜色") : I18N.t("默认蓝色");
    $("accentHint").textContent = accentOn ? I18N.t("自定义颜色") : I18N.t("未设置（白）");
    updateDefaultBackgroundUI();
    $("modelPromptHint").textContent = mp
      ? I18N.t("当前模型提示词：{text}（在控制台改）", { text: mp.length > 60 ? mp.slice(0, 60) + "…" : mp })
      : I18N.t("当前模型没有专属提示词（可在控制台「模型提示词」里添加）");
    updateToolHint();
    $("sumHint").textContent = chatCfg.summarize === false
      ? I18N.t("历史摘要：已关闭（在控制台开启）")
      : I18N.t("历史摘要：占用超过 {pct}% 时压缩旧对话，保留最近 {n} 轮（在控制台调整）",
               { pct: Math.round((chatCfg.sum_threshold || 0.75) * 100), n: chatCfg.sum_keep || 4 });
    refreshMigrateLegacyBtn();
    if (typeof window.refreshLlamaHint === "function") window.refreshLlamaHint();
  }

  // 只刷新全局背景的预览/状态，不动设置弹窗里其它尚未保存的输入。
  // 预览层优先：上传 data URL 显示预览图，清除则先隐藏；两者都只影响这次弹窗会话。
  function updateDefaultBackgroundUI() {
    const s = (state && state.settings) || {};
    const pv = window.__appearancePreview || null;
    const pvUpload = !!(pv && pv.backgroundDataUrl);
    const pvClear = !!(pv && pv.backgroundCleared);
    const bgImg = $("sBgImage"), bgHint = $("sBgHint");
    if (bgImg) {
      if (pvUpload) {
        bgImg.src = pv.backgroundDataUrl;
        bgImg.style.display = "";
      } else if (pvClear || !s.background) {
        bgImg.removeAttribute("src");
        bgImg.style.display = "none";
      } else {
        // 全局默认背景：面板 sidecar 的保留角色 __default__，只把 rev 存在 settings 里。
        bgImg.src = "/api/model-background?role=__default__&rev=" + encodeURIComponent(s.background);
        bgImg.style.display = "";
      }
    }
    if (bgHint) {
      if (pvUpload) bgHint.textContent = I18N.t("已选择背景图（保存后生效）");
      else if (pvClear) bgHint.textContent = I18N.t("已清除背景图（保存后生效）");
      else bgHint.textContent = s.background ? I18N.t("已设置自定义背景") : I18N.t("未设置：使用主题渐变");
    }
  }

  // 旧路径工作区迁入入口：没有可迁移项时置灰，避免点了才发现没事可做
  function refreshMigrateLegacyBtn() {
    const migBtn = $("sMigrateLegacy");
    if (!migBtn) return;
    // 文案带数量/动态标题，标记后 apply 不覆盖；语言切换由 fillSettings 重写
    migBtn.setAttribute("data-i18n-dynamic", "1");
    const legacy = legacyWorkspaces(rootWorkspace());
    migBtn.disabled = legacy.length === 0;
    migBtn.textContent = legacy.length
      ? I18N.t("迁入旧路径（{n}）", { n: legacy.length })
      : I18N.t("迁入旧路径");
    migBtn.title = legacy.length
      ? I18N.t("把 {n} 个仍在使用旧路径的工作区移动到当前总工作区下", { n: legacy.length })
      : I18N.t("当前没有旧路径工作区（正常流程不用管这个）");
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.loadPanelDefaults = loadPanelDefaults;
  window.maxtokFor = maxtokFor;
  window.syncMaxTokChips = syncMaxTokChips;
  window.updateMaxtokInfo = updateMaxtokInfo;
  window.editMaxTokens = editMaxTokens;
  window.openMaxTokMenu = openMaxTokMenu;
  window.closeMaxTokMenu = closeMaxTokMenu;
  window.saveMaxTokens = saveMaxTokens;
  window.fillSettings = fillSettings;
  window.setAppearancePreview = setAppearancePreview;
  window.resetAppearancePreview = resetAppearancePreview;
  window.refreshSettingsTexts = refreshSettingsTexts;
  window.updateDefaultBackgroundUI = updateDefaultBackgroundUI;
  window.refreshMigrateLegacyBtn = refreshMigrateLegacyBtn;
  // 可变量用访问器导出：别的文件赋值也能落到本文件的闭包里
  Object.defineProperty(window, "cfgMaxTok", {
    get: () => cfgMaxTok, set: (v) => { cfgMaxTok = v; }, configurable: true,
  });
  Object.defineProperty(window, "cfgVision", {
    get: () => cfgVision, set: (v) => { cfgVision = v; }, configurable: true,
  });
  Object.defineProperty(window, "cfgPrompt", {
    get: () => cfgPrompt, set: (v) => { cfgPrompt = v; }, configurable: true,
  });
  Object.defineProperty(window, "poolCfg", {
    get: () => poolCfg, set: (v) => { poolCfg = v; }, configurable: true,
  });
  Object.defineProperty(window, "cfgNames", {
    get: () => cfgNames, set: (v) => { cfgNames = v; }, configurable: true,
  });
  Object.defineProperty(window, "cfgAvatars", {
    get: () => cfgAvatars, set: (v) => { cfgAvatars = v; }, configurable: true,
  });
  Object.defineProperty(window, "userAvatarDraft", {
    get: () => userAvatarDraft, set: (v) => { userAvatarDraft = v; }, configurable: true,
  });
  Object.defineProperty(window, "modelCatalog", {
    get: () => modelCatalog, set: (v) => { modelCatalog = v; }, configurable: true,
  });
  Object.defineProperty(window, "trustSig", {
    get: () => trustSig, set: (v) => { trustSig = v; }, configurable: true,
  });
  Object.defineProperty(window, "loadedIds", {
    get: () => loadedIds, set: (v) => { loadedIds = v; }, configurable: true,
  });
  Object.defineProperty(window, "chatCfg", {
    get: () => chatCfg, set: (v) => { chatCfg = v; }, configurable: true,
  });
})();
