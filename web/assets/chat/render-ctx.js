(function () {
// render-ctx.js —— 上下文占用环（圆环、明细浮层、估算）
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的 import 图。

  // ---------------- 上下文占用环 ----------------
  let ctxLimit = 0;
  const CTX_C = 47.12;

  function setCtx(used) {
    const fg = document.querySelector("#mCtx .fg");
    if (!fg) return;
    const raw = ctxLimit ? Math.min(100, (used / ctxLimit) * 100) : 0;
    const pct = Math.round(raw);
    const arc = raw > 0 ? Math.max(raw, 2) : 0;
    fg.style.strokeDashoffset = String(CTX_C * (1 - arc / 100));
    $("ctxPct").textContent = pct + "%";
    const el = $("mCtx");
    el.classList.toggle("warn", pct >= 70 && pct < 90);
    el.classList.toggle("danger", pct >= 90);
    // 动态标题（带用量）：apply 不再覆盖；语言切换由 renderAll→refreshCtx 重写（F-01）
    el.setAttribute("data-i18n-dynamic", "1");
    el.title = ctxLimit
      ? I18N.t("上下文占用：{used} / {limit} tokens（{pct}%）· 点击看明细",
               { used: Math.round(used).toLocaleString(), limit: ctxLimit.toLocaleString(), pct: pct })
      : I18N.t("上下文占用：未知（未连接）");
  }

  function refreshCtx() {
    const c = conv();
    // 被摘要裁掉的部分不再计入：优先用服务端回报的占用，没有就按裁剪后的历史估算
    setCtx(c && c.ctxUsed ? c.ctxUsed : estimateTokens(c, ctxCut(c)));
  }

  // ---- 点圆环弹明细（对齐 DSH：系统提示词 / 工具定义 / 对话消息）----
  function ctxSyncSystemTokens() {
    const c = conv();
    let text = ((cfgPrompt[modelId] || "").trim() + "\n" + (state.settings.system || "")).trim();
    // 摘要已经拼进真实请求的 system（见 tools.js），明细里也要算进去，否则总和对不上
    if (c && c.summary) text += "\n" + String(c.summary);
    try {
      const w = ws();
      if (w && w.folder) text += "\n" + I18N.t("当前工作区目录：") + w.folder;
    } catch (e) { /* 没有工作区时忽略 */ }
    return Math.round(text.length / 1.6);
  }
  function paintCtxPop(sysTok) {
    const pop = $("ctxPop");
    if (!pop) return;
    let toolTok = 0;
    try { toolTok = Math.round(JSON.stringify(permTools() || []).length / 3.5); } catch (e) { /* 忽略 */ }
    const c = conv();
    const msgTok = estimateTokens(c, ctxCut(c));
    const used = Math.max(Number(c && c.ctxUsed) || 0, sysTok + toolTok + msgTok);
    const limit = ctxLimit || 0;
    const pct = limit ? Math.min(100, Math.round((used / limit) * 100)) : 0;
    $("ctxPopPct").textContent = pct + "%";
    $("ctxPopTotal").textContent = "~" + fmtTok(used) + " / " + (limit ? fmtTok(limit) : "—");
    const base = limit || used || 1;
    const seg = (cls, v) => {
      const el = pop.querySelector(".ctx-pop-bar ." + cls);
      if (!el) return;
      // 占比很小时给个最小宽度，不然一圈下来根本看不见
      const w = v > 0 ? Math.max(0.8, Math.min(100, (v / base) * 100)) : 0;
      el.style.width = w + "%";
    };
    seg("sys", sysTok); seg("tool", toolTok); seg("msg", msgTok);
    $("ctxSys").textContent = "~" + fmtTok(sysTok);
    $("ctxTool").textContent = "~" + fmtTok(toolTok);
    $("ctxMsg").textContent = "~" + fmtTok(msgTok);
  }
  function placeCtxPop() {
    const pop = $("ctxPop"), ring = $("mCtx");
    if (!pop || !ring || pop.hidden) return;
    const r = ring.getBoundingClientRect();
    const pw = pop.offsetWidth || 330, ph = pop.offsetHeight || 150;
    const left = Math.max(8, Math.min(r.left - 10, window.innerWidth - pw - 8));
    let top = r.top - ph - 10;
    if (top < 8) top = r.bottom + 10;      // 上面放不下就翻到下面
    pop.style.left = Math.round(left) + "px";
    pop.style.top = Math.round(top) + "px";
  }
  function closeCtxPop() {
    const pop = $("ctxPop");
    if (pop) pop.hidden = true;
  }
  async function openCtxPop() {
    const pop = $("ctxPop");
    if (!pop) return;
    paintCtxPop(ctxSyncSystemTokens());   // 先用同步估算立刻显示（buildSystem 可能要去读目录）
    pop.hidden = false;
    placeCtxPop();
    try {
      const sys = await buildSystem();
      paintCtxPop(Math.round((sys || "").length / 1.6));
    } catch (e) { /* 构建失败就保留同步估算 */ }
  }
  function toggleCtxPop() {
    const pop = $("ctxPop");
    if (pop && !pop.hidden) { pop.hidden = true; return; }
    openCtxPop();
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.setCtx = setCtx;
  window.refreshCtx = refreshCtx;
  window.ctxSyncSystemTokens = ctxSyncSystemTokens;
  window.paintCtxPop = paintCtxPop;
  window.placeCtxPop = placeCtxPop;
  window.closeCtxPop = closeCtxPop;
  window.openCtxPop = openCtxPop;
  window.toggleCtxPop = toggleCtxPop;
  window.CTX_C = CTX_C;
  // 可变量用访问器导出：别的文件赋值也能落到本文件的闭包里
  Object.defineProperty(window, "ctxLimit", {
    get: () => ctxLimit, set: (v) => { ctxLimit = v; }, configurable: true,
  });
})();
