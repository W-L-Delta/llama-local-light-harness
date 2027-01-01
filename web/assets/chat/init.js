  // 方向键滚动会话：输入框/文本域里不抢（那里方向键是移光标）。
  // 自绘下拉（TLSelect）的按钮/菜单里也不抢，且已被它 preventDefault 的键不再处理。
  // PageUp/PageDown 走一屏，Home/End 直接到头尾。
  document.addEventListener("keydown", (e) => {
    if (e.defaultPrevented) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    if (t && t.closest && (t.closest(".tlsel") || t.closest(".tlsel-menu"))) return;
    const tag = (t && t.tagName ? t.tagName : "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select"
      || (t && t.isContentEditable)) return;
    const box = document.getElementById("chatScroll");
    if (!box) return;
    const page = Math.max(160, Math.round(box.clientHeight * 0.85));
    let dy = 0;
    if (e.key === "ArrowDown") dy = 64;
    else if (e.key === "ArrowUp") dy = -64;
    else if (e.key === "PageDown") dy = page;
    else if (e.key === "PageUp") dy = -page;
    else if (e.key === "Home") { box.scrollTop = 0; e.preventDefault(); return; }
    else if (e.key === "End") { box.scrollTop = box.scrollHeight; e.preventDefault(); return; }
    else return;
    box.scrollBy({ top: dy, behavior: "smooth" });
    e.preventDefault();
  });

// init.js —— 对话页模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的 import 图。

  // ---------------- 启动 ----------------
  (async () => {
    try {
      state = await loadState();
      // 用上次持久化的信任签名做基线：没变就不要清「已批准」记录
      // 语言以服务端 settings.language 为准并写回 localStorage（控制台只读 localStorage）
      I18N.adoptServerLang(state.settings && state.settings.language);
      document.title = I18N.t("TL Harness");
      document.addEventListener("llama-langchange", () => {
        document.title = I18N.t("TL Harness");
        // 动态文案（顶栏/设置/tool hint）和模型下拉都要按新语言重建
        try { if (typeof renderAll === "function") renderAll(); } catch (e) {}
        try { if (typeof connect === "function") connect(); } catch (e) {}
      });
      trustSig = (state.settings && state.settings.trustSig) || "";
      const rooted = await ensureRootAndMigrate();
      if (!rooted) setSync(I18N.t("未设置总工作区（可稍后在设置里补选）"), true);
      await loadPanelDefaults();
      await loadTools();
      await loadApproval();    // v0.2.5：本会话「始终允许」的后端状态，只用于显示
      syncSkinCfg();          // 启动时把外观设置交给皮肤引擎
  await loadModelLook();  // 每个模型卡自己的主题色/背景
  // 此时 state.settings 与 model-look 都到齐了，才允许皮肤引擎首次套色；
  // 在它之前 theme-boot.js 已同步贴好上次的整套调色板，不能先落回默认白/蓝。
  if (typeof window.__enableSkins === "function") window.__enableSkins();
  // 一次聚焦只刷一次：以前两个 focus 监听都调 loadTools()，
  // 一次聚焦打两次请求；页面隐藏时全部跳过。
  function refreshPeripheral() {
    if (document.visibilityState === "hidden") return;
    loadPanelDefaults();
    loadTools();
    refreshModelCards();   // 控制台改的思考档位要立刻作用到已打开的对话页
    loadModelLook();
  }
  window.refreshPeripheral = refreshPeripheral;
  // notify 工具写入 panel/data/notifications.json；聊天页每 4s 取一次当前会话的待展示提醒并弹应用内 toast。
  let notifyPollBusy = false;
  async function pollNotifications() {
    if (notifyPollBusy || document.visibilityState === "hidden") return;
    if (!state || !state.activeConv || typeof apiGet !== "function") return;
    notifyPollBusy = true;
    try {
      const j = await apiGet("/api/notifications?conv=" + encodeURIComponent(state.activeConv));
      const items = (j && Array.isArray(j.items)) ? j.items : [];
      items.forEach((it) => {
        try { if (typeof window.toast === "function") window.toast(String((it && it.message) || "")); } catch (e) {}
      });
    } catch (e) { /* 面板暂时不可达：下一拍再取 */ }
    finally { notifyPollBusy = false; }
  }
  window.pollNotifications = pollNotifications;
  window.addEventListener("focus", () => { refreshPeripheral(); pollNotifications(); });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") refreshPeripheral();
  });
      renderAll();
      applyDraft();          // 恢复上次没发出的草稿（按会话存）
      connect();
      if (typeof window.initAgentRuns === "function") window.initAgentRuns();
      // 只有当前会话在回答时跳过轮询；别的会话后台回答不影响当前模型列表刷新。
      setInterval(() => { if (!window.activeConvBusy || !window.activeConvBusy()) connect(); }, 8000);
      const scrollBox = $("chatScroll");
      if (scrollBox) {
        scrollBox.addEventListener("scroll", () => {
          const s = (typeof window.activeStream === "function") ? window.activeStream() : null;
          if (!s) return;
          const near = scrollBox.scrollHeight - scrollBox.scrollTop - scrollBox.clientHeight <= 80;
          s.follow = near;
        });
      }
      // 信任等级/卡设置改了要尽快生效：20s 轮询 + 切回标签页时立刻刷新。
      // 隐藏时不再空转。
      setInterval(() => { if (document.visibilityState !== "hidden") refreshPeripheral(); }, 20000);
      pollNotifications();
      setInterval(pollNotifications, 4000);
      // 配置色在 WebView2 里不一定触发 focus：保留一条很轻的 5 秒兜底
      setInterval(() => { if (document.visibilityState !== "hidden") loadModelLook(); }, 5000);
      $("input").focus();
    } catch (e) {
      console.error(e);
      try { toast(I18N.t("启动失败：{msg}", { msg: e && e.message ? e.message : e })); } catch (_) {}
      try { setSync(I18N.t("启动失败，请刷新或检查面板"), true); } catch (_) {}
      // 尽量把已有状态渲染出来，至少让设置/工作区还能操作
      // 启动失败也允许皮肤引擎兜底，避免永远停在旧缓存；正常情况下上面 state/model-look 齐了才放行。
      try { if (typeof window.__enableSkins === "function") window.__enableSkins(); } catch (_) {}
      try {
        if (state) { renderAll(); applyDraft(); connect(); }
      } catch (_) {}
    }
  })();

  // 窄屏侧栏抽屉 + Ctrl/Cmd+K 新建会话（按钮上的 kbd 提示必须有真实快捷键）。
  (function initMobileChrome() {
    const menu = $("mobileMenu"), scrim = $("sideScrim"), sidebar = $("sidebar");
    // 窄屏关闭的抽屉还在 DOM 里、只是移出屏外：补 inert + aria-hidden，Tab 不会跑到看不见的
    // 侧栏控件上。桌面宽屏侧栏常显，不加这两个属性（否则读屏/键盘都进不去）。
    function syncSidebarA11y(open) {
      if (!sidebar) return;
      const hidden = (window.innerWidth || 0) <= 960 && !open;
      if (hidden) {
        sidebar.setAttribute("inert", "");
        sidebar.setAttribute("aria-hidden", "true");
      } else {
        sidebar.removeAttribute("inert");
        sidebar.removeAttribute("aria-hidden");
      }
    }
    function setSidebar(open) {
      // 先记下焦点是否在抽屉里（套上 inert 后浏览器会先把焦点移走），关闭时好把它还回唤出按钮。
      const focusInside = !!(sidebar && document.activeElement
        && typeof sidebar.contains === "function" && sidebar.contains(document.activeElement));
      document.body.classList.toggle("sidebar-open", !!open);
      if (scrim) scrim.setAttribute("aria-hidden", open ? "false" : "true");
      syncSidebarA11y(!!open);
      if (!open && focusInside && menu && (window.innerWidth || 0) <= 960) {
        try { menu.focus(); } catch (e) {}
      }
    }
    syncSidebarA11y(false);
    if (menu) menu.addEventListener("click", () => setSidebar(!document.body.classList.contains("sidebar-open")));
    if (scrim) scrim.addEventListener("click", () => setSidebar(false));
    const closeOnPick = () => { if (window.innerWidth <= 960) setSidebar(false); };
    ["convList", "wsList"].forEach((id) => {
      const el = $(id);
      if (el) el.addEventListener("click", closeOnPick);
    });
    const newBtn = $("convNew");
    if (newBtn) newBtn.addEventListener("click", closeOnPick);
    const newHead = $("convNewHead");
    if (newHead) newHead.addEventListener("click", closeOnPick);
    window.addEventListener("resize", () => {
      if (window.innerWidth > 960) setSidebar(false);
      // 跨过 960px 断点但没开/关过抽屉：也要同步 inert，窄屏关闭时不能继续 Tab 到屏外侧栏。
      else syncSidebarA11y(document.body.classList.contains("sidebar-open"));
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && document.body.classList.contains("sidebar-open")) {
        setSidebar(false);
        return;
      }
      const mod = e.ctrlKey || e.metaKey;
      if (!mod || e.altKey || e.shiftKey || (e.key !== "k" && e.key !== "K")) return;
      const modals = Array.from(document.querySelectorAll(".dlg-mask"));
      if (modals.some((m) => m.style.display !== "none")) return;
      e.preventDefault();
      if (newBtn) newBtn.click();
    });
  })();

  // 输入区底部：单轮回答 token 数上限胶囊。点开贴着胶囊的小浮层（不是全局模态），
  // Enter 保存 / Esc 关闭 / 点外面关闭；保存走 /api/model/request-params。
  (function initMaxTokButton() {
    const btn = $("maxtokInfo"), menu = $("maxtokMenu");
    if (!btn || !menu) return;
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (btn.disabled) return;
      if (menu.hidden) { if (typeof window.editMaxTokens === "function") window.editMaxTokens(); }
      else if (typeof window.closeMaxTokMenu === "function") window.closeMaxTokMenu();
    });
    const save = $("maxTokSave");
    if (save) save.addEventListener("click", () => {
      if (typeof window.saveMaxTokens === "function") window.saveMaxTokens();
    });
    const input = $("maxTokEdit");
    if (input) {
      input.addEventListener("input", () => {
        if (typeof window.syncMaxTokChips === "function") window.syncMaxTokChips();
      });
      input.addEventListener("keydown", (e) => {
        if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
        e.preventDefault();
        if (typeof window.saveMaxTokens === "function") window.saveMaxTokens();
      });
    }
    document.addEventListener("click", (e) => {
      if (menu.hidden) return;
      if (e.target.closest && (e.target.closest("#maxtokMenu") || e.target.closest("#maxtokInfo"))) return;
      if (typeof window.closeMaxTokMenu === "function") window.closeMaxTokMenu();
    });
    document.addEventListener("keydown", (e) => {
      if (!menu.hidden && e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        if (typeof window.closeMaxTokMenu === "function") window.closeMaxTokMenu(true);
      }
    });
  })();

  // 思考等级胶囊：点开 listbox，选项来自当前模型的 thinking_levels，保存走 /api/model/thinking。
  (function initThinkingMenu() {
    const btn = $("thinkBtn"), menu = $("thinkMenu");
    if (!btn || !menu) return;
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (btn.disabled) return;
      if (menu.hidden) {
        if (typeof window.closeMaxTokMenu === "function") window.closeMaxTokMenu();
        if (window.openThinkingMenu) window.openThinkingMenu();
      } else if (window.closeThinkingMenu) window.closeThinkingMenu();
    });
    menu.addEventListener("click", async (e) => {
      const opt = e.target.closest && e.target.closest(".think-option");
      if (!opt) return;
      e.stopPropagation();
      if (window.setThinkingLevel) await window.setThinkingLevel(opt.dataset.value);
    });
    menu.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); if (window.closeThinkingMenu) window.closeThinkingMenu(); btn.focus(); return; }
      const opts = Array.from(menu.querySelectorAll(".think-option"));
      const i = opts.indexOf(document.activeElement);
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (!opts.length) return;
        const n = e.key === "ArrowDown" ? (i + 1 + opts.length) % opts.length : (i - 1 + opts.length) % opts.length;
        opts[n].focus();
      } else if ((e.key === "Enter" || e.key === " ") && i >= 0) {
        e.preventDefault();
        opts[i].click();
      }
    });
    document.addEventListener("click", (e) => {
      if (!menu.hidden && !(e.target.closest && (e.target.closest("#thinkMenu") || e.target.closest("#thinkBtn")))) {
        if (window.closeThinkingMenu) window.closeThinkingMenu();
      }
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !menu.hidden) {
        e.stopPropagation();
        if (window.closeThinkingMenu) window.closeThinkingMenu();
        btn.focus();
      }
    });
    if (typeof window.renderThinkingPill === "function") window.renderThinkingPill();
  })();
