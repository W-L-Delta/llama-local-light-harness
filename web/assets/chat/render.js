(function () {
// render.js —— 对话页的渲染编排与连接
// 说明：分块已拆到 render-sidebar.js / render-ctx.js / render-msg.js；
//       这里只剩 renderAll() 与 /v1/models 连接逻辑。共享全局作用域，加载顺序见 main.js 的 import 图。

  function renderAll(opts) {
    // 设置弹窗打开期间的重绘（后台 409 重载、软刷新等）不能把未保存的表单覆盖回已保存值。
    const settingsOpen = !!(window.setMask && window.setMask.style.display !== "none");
    // 设置弹窗打开期间的重绘（保存设置、后台 409 软刷新）保留当前阅读位置，
    // 不能因为 renderChat() 默认 scrollBottom 而把操作者拉回最后一轮。
    const keepScroll = !!(opts && opts.noScroll) || settingsOpen;
    renderWs(); renderConvs(); renderHeader(); renderChat(keepScroll ? { noScroll: true } : undefined);
    if (!settingsOpen) fillSettings();
    else if (typeof window.refreshSettingsTexts === "function") window.refreshSettingsTexts();
    updatePermChip(); refreshCtx();
    // 切换会话/新建/切工作区/重绘后按当前会话重拉自动批准，权限气泡与菜单才跟得上。
    if (typeof window.refreshApproval === "function") void window.refreshApproval();
    if (typeof window.syncStreamMirror === "function") window.syncStreamMirror();
    if (typeof window.refreshBusyUI === "function") window.refreshBusyUI();
    if (window.I18N) I18N.apply(document);
    if (typeof window.agentAfterRender === "function") window.agentAfterRender();
  }

  // 下拉选项的签名：内容不变时 connect() 不重建 <option>。
  // 8 秒轮询重建会触发共享下拉的 MutationObserver 刷新，把正在浏览的高亮/焦点拉回选中项。
  // 下拉文本只用模型 id（不读 display_name / cfgNames）：聊天显示名只用于气泡头像旁的名字行。
  function modelListSignature(list) {
    const cat = (modelCatalog || []).map((c) => {
      const inst = (poolCfg.instances || {})[c.role] || null;
      return c.id + ":" + (loadedIds.has(c.id) ? "1" : "0") + ":"
        + (inst && inst.running ? "r" + (inst.port || "") : "n");
    }).join(",");
    const extra = (list || []).map((m) => m.id).join(",");
    return (poolCfg.enabled ? "1" : "0") + "|" + cat + "|" + extra;
  }
  function modelMenuOpen(sel) {
    if (!sel) return false;
    if (sel._tlsel && sel._tlsel.wrap && sel._tlsel.wrap.classList
        && sel._tlsel.wrap.classList.contains("open")) return true;
    return !!(sel.closest && sel.closest(".tlsel.open"));
  }

  // ---------------- 连接 ----------------
  let modelMisses = 0;
  async function connect() {
    try {
      const j = await apiGet(currentBase() + "/v1/models");
      const list = j.data || [];
      const sel = $("model");
      // 单模型模式：status 只用来判断是否已载入
      loadedIds = new Set(
        list.filter((m) => !m.status || m.status.value === "loaded").map((m) => m.id)
      );
      const keep = sel.value;
      const sig = modelListSignature(list);
      // 菜单打开中：即使列表变了也推迟重建，等下一轮（8s 后）菜单关了再重建；
      // 列表没变：直接跳过，不重置正在浏览的高亮/键盘焦点。
      if (sel.dataset.sig !== sig && !modelMenuOpen(sel)) {
        sel.innerHTML = "";
        const seen = new Set();
        // 先是所有配置过的模型（标注载入状态），再补上服务端额外暴露的
        modelCatalog.forEach((c) => {
          const o = document.createElement("option");
          o.value = c.id;
          const loaded = loadedIds.has(c.id);
          const inst = (poolCfg.instances || {})[c.role] || null;
          const resident = !!(inst && inst.running);
          const poolTag = poolCfg.enabled ? (resident ? I18N.t("（常驻）") : I18N.t("（未常驻）")) : "";
          o.textContent = c.id + poolTag + (loaded && !poolCfg.enabled ? "" : (resident ? "" : (poolCfg.enabled ? "" : I18N.t("（未载入）"))));
          o.title = resident ? I18N.t("常驻实例：端口 {port}（切换不用重启）", { port: inst.port })
            : (poolCfg.enabled ? I18N.t("未常驻：{id} —— 去控制台「加载的模型」勾选常驻", { id: c.id })
               : (loaded ? I18N.t("已载入：{id}", { id: c.id }) : I18N.t("未载入：{id} —— 需要先在控制台切换", { id: c.id })));
          o.dataset.loaded = loaded ? "1" : "0";
          seen.add(c.id);
          sel.appendChild(o);
        });
        list.forEach((m) => {
          if (seen.has(m.id)) return;
          const o = document.createElement("option");
          o.value = m.id; o.textContent = m.id; o.dataset.loaded = "1";
          sel.appendChild(o);
        });
        sel.dataset.sig = sig;
      }
      if (keep) sel.value = keep;
      const c0 = conv();
      // 优先用「这个会话选中的模型」（右上角下拉的值），其次当前值，最后列表第一个
      const want = (c0 && c0.model) || modelId;
      const cur = list.find((m) => m.id === want) || list[0] || {};
      // 常驻模式下当前 base 只暴露它自己那一个模型，不能因为「列表里没有」
      // 就把会话模型静默改写成别的（那是单实例重启换模型时才需要的跟随）
      const adopted = !!(!poolCfg.enabled && c0 && c0.model && cur.id && cur.id !== c0.model);
      modelId = (poolCfg.enabled && want) ? want : (cur.id || "");
      if (adopted) {
        // 服务端已经不忍这个模型（重启换了），静默跟随，不当成切换
        c0.model = modelId;
        c0.userPick = false;
        save();
      }
      window.__modelHints = list.map((m) => m.id).concat([modelId]).filter(Boolean);
      if (modelId) sel.value = modelId;
      updatePermChip();   // modelId 定了之后按这张卡刷新权限/信任提示
      updateMaxtokInfo();
      if (typeof window.renderThinkingPill === "function") window.renderThinkingPill();
      // 常驻实例知道自己真实的 ctx，比从 /v1/models 猜更准
      const instCtx = ((poolCfg.instances || {})[roleOfAlias(modelId)] || {}).ctx;
      const ctx = instCtx || (cur.meta || {}).n_ctx;
      ctxLimit = ctx ? Number(ctx) : 0;
      refreshCtx();
      $("dot").classList.add("on");
      const stat = $("stat");
      if (stat) { stat.setAttribute("data-i18n-dynamic", "1"); stat.textContent = I18N.t("已连接"); }
      if (typeof window.renderSideStatus === "function") window.renderSideStatus();
      modelMisses = 0;
    } catch (e) {
      $("dot").classList.remove("on");
      const stat = $("stat");
      if (stat) { stat.setAttribute("data-i18n-dynamic", "1"); stat.textContent = I18N.t("未连接"); }
      if (typeof window.renderSideStatus === "function") window.renderSideStatus();
      modelMisses++;
      // 连续两次拿不到模型（服务停了 / 没加载模型）→ 清空下拉，皮肤回落成全黑
      if (modelMisses >= 2 && !poolCfg.enabled) {
        const sel = $("model");
        if (sel) { sel.innerHTML = ""; delete sel.dataset.sig; }
        modelId = "";
        if (typeof window.renderThinkingPill === "function") window.renderThinkingPill();
        ctxLimit = 0; refreshCtx();
      } else if (poolCfg.enabled) {
        // 常驻模式：8080 通常是停的，当前会话的模型也可能没常驻 —— 下拉框照样
        // 用配置里的模型目录填满，不然页面一打开就没有任何可选项
        const sel = $("model");
        if (sel && !sel.options.length && modelCatalog.length) {
          const wanted = (conv() && conv().model) || modelId;
          modelCatalog.forEach((c) => {
            const o = document.createElement("option");
            o.value = c.id;
            const inst = (poolCfg.instances || {})[c.role] || null;
            o.textContent = c.id + (inst && inst.running ? I18N.t("（常驻）") : I18N.t("（未常驻）"));
            o.dataset.loaded = "0";
            sel.appendChild(o);
          });
          if (wanted) { sel.value = wanted; modelId = wanted; }
        }
      }
    }
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.renderAll = renderAll;
  window.connect = connect;
  window.modelListSignature = modelListSignature;
  window.modelMenuOpen = modelMenuOpen;
  // 可变量用访问器导出：别的文件赋值也能落到本文件的闭包里
  Object.defineProperty(window, "modelMisses", {
    get: () => modelMisses, set: (v) => { modelMisses = v; }, configurable: true,
  });
})();
