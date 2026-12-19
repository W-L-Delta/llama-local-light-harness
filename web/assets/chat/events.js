(function () {
// events.js —— 对话页的事件绑定（工具提示、上下文环、控制台入口、新建工作区）
// 说明：输入框相关、模型切换、设置弹窗已拆到 events-input / events-model / events-settings。
//       共享全局作用域（classic script），加载顺序见 main.js 的 import 图。

  // ---------------- 事件 ----------------
  function updateToolHint() {
    const on = (toolCfg.tools || []).filter((t) => t.enabled).map((t) => t.name);
    const base = toolCfg.level === "off"
      ? I18N.t("关闭：新会话默认不带工具")
      : I18N.t("新会话默认 {perm}（{tools}）", { perm: permText(toolCfg.level), tools: on.join(" / ") });
    const root = sandboxRoot();
    let hint = base + I18N.t(" · 沙箱根 {root}", { root: root || "—" });
    if (!((ws() && ws().folder) || "").trim() && toolCfg.workspace_note) {
      hint += I18N.t("（⚠ {note}）", { note: toolCfg.workspace_note });
    }
    const sb = toolCfg.sandbox;
    if (sb && sb.error) {
      hint += I18N.t(" · 沙箱状态读取失败");
    } else if (sb && sb.enabled) {
      hint += I18N.t(" · 沙箱 {level}", { level: sb.effective || "—" });
      if (sb.degraded) {
        hint += I18N.t(" · 沙箱降级：请求 {req}，实际 {eff}（缺 {missing}）", {
          req: sb.requested || "—", eff: sb.effective || "—",
          missing: (sb.missing || []).join("/") || "—",
        });
        if (sb.consent_required) {
          hint += I18N.t("；在控制台「权限与外观」确认风险前，触宿主机工具会被拦住");
        } else {
          hint += I18N.t("；已确认当前降级风险");
        }
      }
    }
    if (sb && sb.enabled && sb.details && sb.details.shell_note) {
      hint += I18N.t("；Windows 构建较旧：沙箱内 PowerShell 模块可能不可用，详情见控制台");
    }
    hint += I18N.t(" · 单个会话的权限在输入框左边的 🔒 按钮里改");
    $("toolHint").textContent = hint;
  }
  // 设置弹窗是后来注入的，用事件委托避免绑定时机问题
  document.addEventListener("click", (e) => {
    if (e.target && e.target.id === "btnPerm") {
      const m = $("permMenu");
      if (m && m.style.display === "block") closePermMenu(); else openPermMenu();
    }
  });

  document.addEventListener("change", async (e) => {
    if (!e.target || e.target.id !== "sToolLevel") return;
    try {
      toolCfg = await apiPost("/api/tools/config", { level: e.target.value });
      updateToolHint();
      const hit = (toolCfg.levels || []).find((x) => x.id === toolCfg.level) || {};
      toast(I18N.t("工具权限：{level}", { level: hit.label || toolCfg.level }));
    } catch (err) {
      toast(I18N.t("设置失败：{msg}", { msg: err.message }));
      e.target.value = toolCfg.level || "off";
    }
  });
  // 摘要按钮是 span（P2-13）：Tab 可聚焦 + Enter/Space 触发
  bindActivate($("btnSum"), summarizeNow);
  // 上下文环：点一下弹明细，点别处/按 Esc 关闭
  $("mCtx").addEventListener("click", (ev) => { ev.stopPropagation(); toggleCtxPop(); });
  document.addEventListener("click", (ev) => {
    if (!ev.target.closest || (!ev.target.closest("#ctxPop") && !ev.target.closest("#mCtx"))) closeCtxPop();
  });
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeCtxPop(); });
  window.addEventListener("resize", () => closeCtxPop());
  $("btnImg").addEventListener("click", () => $("fileImg").click());
  $("fileImg").addEventListener("change", async (e) => {
    await addFiles(e.target.files);
    e.target.value = "";
  });
  // 打开控制台：外壳内切面板 / 浏览器里开新标签（当前页不动）
  function openConsole() {
    try {
      if (window.__llamaShell) { window.__llamaShell({ type: "open-console" }); return; }
      const wv = window.chrome && window.chrome.webview;
      if (wv) { wv.postMessage(JSON.stringify({ type: "open-console" })); return; }
    } catch (e) { /* 退回浏览器方式 */ }
    window.open("/", "_blank", "noopener");
  }


  async function trySend() {
    const active = typeof window.activeConvBusy === "function" && window.activeConvBusy();
    if (active) {
      // 当前会话正在回答：不发新请求，先排到队列里，本轮结束后自动按顺序发送
      const text = $("input").value.trim();
      if (pendingAtts.length) {
        toast(I18N.t("排队暂不支持附件：请等这一轮结束再发"));
        return;
      }
      if (!text) return;
      if (!queueEnqueue(text)) return;
      $("input").value = ""; autoGrow();
      const c = conv();
      if (c) c.draft = "";
      save();
      toast(I18N.t("已加入队列：本轮结束后自动发送"));
      return;
    }
    const gate = typeof window.canStartTurn === "function"
      ? window.canStartTurn(conv() && conv().id) : { ok: true };
    if (!gate.ok) {
      // 其它会话在回答、且模型/加载状态不允许并发：只拦截发送，保留输入框里的字。
      toast(gate.message || I18N.t("等这轮回答结束再发送"));
      return;
    }
    const text = $("input").value.trim();
    const hasAtt = pendingAtts.length > 0;
    if (!text && !hasAtt) return;
    await send();
  }

  // 新建工作区：连点只允许一个在飞（会 await 弹窗 + 创建目录，不锁会叠弹窗/并发建目录）
  let wsNewBusy = false;
  $("wsNew").addEventListener("click", async () => {
    if (wsNewBusy) return;
    wsNewBusy = true;
    const newBtn = $("wsNew");
    if (newBtn) newBtn.disabled = true;
    try {
      const root = rootWorkspace();
      if (!root) { await ensureRootAndMigrate(); }
      const box = await dialog({
        title: I18N.t("新建工作区"),
        body: fieldHTML({ id: "nwName", label: I18N.t("名称"), value: I18N.t("工作区 {n}", { n: state.workspaces.length + 1 }) }) +
              '<div class="hintx">' + I18N.t("会在总工作区下创建同名子目录。") + '</div>',
        ok: I18N.t("创建"),
        onOpen(b, close) {
          b.querySelector("[data-yes]").onclick = () => {
            const name = b.querySelector("#nwName").value.trim() || window.LEGACY_DEFAULTS.wsName;
            close({ name });
          };
        },
      });
      if (!box) return;
      // 生成中也可以新建工作区；旧会话的流继续在后台跑，切回去能看实时内容。
      try {
        await createWorkspace(box.name);
      } catch (e) {
        toast(I18N.t("创建工作区失败：{msg}", { msg: e.message }));
      }
      $("input").focus();
    } finally {
      wsNewBusy = false;
      if (newBtn) newBtn.disabled = false;
    }
  });

  $("convNew").addEventListener("click", () => {
    saveDraft();
    // 流式期间也可以新建会话；旧会话的流继续在后台跑，切回去能看实时内容。
    clearAttachments();   // 新会话是空上下文：旧会话的待发附件不能带过来（P2-17）
    const c = newConv();
    ws().convs.unshift(c);
    state.activeConv = c.id;
    save(); renderAll(); applyDraft(); $("input").focus();
  });



  // 清单开关是 span（P2-13）：Tab 可聚焦 + Enter/Space 触发
  bindActivate($("chipListing"), () => {
    const w = ws();
    w.includeListing = !w.includeListing;
    save(); renderHeader();
    toast(I18N.t(w.includeListing ? "已开启：目录清单会进入上下文" : "已关闭目录清单"));
  });

  // 这批节点由 events-settings.js 在加载时注入（顺序见 test_frontend_modules 守卫）。
  // 加空值保护：顺序被改坏时至少不要让后面的发送/停止绑定全部不执行（审计 P2-18）。
  if ($("sAccent") && $("sAccentColor")) {
  $("sAccent").addEventListener("input", () => {
    accentCustom = true;
    $("accentHint").textContent = I18N.t("自定义颜色");
    const s = state.settings;
    s.accent = $("sAccent").value;
    syncSkinCfg();
  });
  $("sAccentAuto").onclick = () => {
    accentCustom = false;
    $("accentHint").textContent = I18N.t("未设置（白）");
    state.settings.accent = "";
    $("sAccent").value = window.DEFAULT_THEME || "#ffffff";
    syncSkinCfg();
  };
  $("sAccentColor").addEventListener("input", () => {
    accentColorCustom = true;
    $("accentColorHint").textContent = I18N.t("自定义颜色");
    state.settings.accentColor = $("sAccentColor").value;
    syncSkinCfg();
  });
  $("sAccentColorAuto").onclick = () => {
    accentColorCustom = false;
    $("accentColorHint").textContent = I18N.t("默认蓝色");
    state.settings.accentColor = "";
    $("sAccentColor").value = window.DEFAULT_ACCENT || "#4d6aff";
    syncSkinCfg();
  };
  }
  // ---- 发送 / 停止 / 输入框草稿 / 模型下拉 ----
  // 这几个监听在加载时就要求 trySend 已定义，所以当初留在本文件，不能跟着输入助手走。
  $("btnSend").addEventListener("click", trySend);
  $("btnStop").addEventListener("click", () => stopStream());
  $("input").addEventListener("input", () => {
    autoGrow();
    // 草稿跟着会话走：实时记到当前会话上，切走/刷新都不会串
    const c = conv();
    if (c) { c.draft = $("input").value; save(); }
  });

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.updateToolHint = updateToolHint;
  window.openConsole = openConsole;
  window.trySend = trySend;
  // 可变量用访问器导出：别的文件赋值也能落到本文件的闭包里
  Object.defineProperty(window, "wsNewBusy", {
    get: () => wsNewBusy, set: (v) => { wsNewBusy = v; }, configurable: true,
  });
})();
