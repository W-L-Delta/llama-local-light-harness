(function () {
// render-sidebar.js —— 工作区 / 会话列表 / 顶部栏的渲染与会话操作
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的 import 图。

  // 轻量内联 SVG 图标：统一 24 视口 / 线性笔画 / currentColor，随主题和皮肤走。
  const WS_ICON = '<span class="ws-ico" aria-hidden="true"><svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4l1.8 2.2h7.2A1.5 1.5 0 0 1 19 9.7v7.8A1.5 1.5 0 0 1 17.5 19h-13A1.5 1.5 0 0 1 3 17.5z"/></svg></span>';
  const ICON_CHAT = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 15a3 3 0 0 1-3 3H9l-4 3V6a3 3 0 0 1 3-3h9a3 3 0 0 1 3 3Z"/></svg>';
  const ICON_RENAME = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m4 20 4.2-1 10.4-10.4a2 2 0 0 0-2.8-2.8L5.4 16.2 4 20Z"/><path d="m13.8 7.8 2.8 2.8"/></svg>';
  const ICON_DELETE = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3m-8 0 1 13h8l1-13M10 11v5m4-5v5"/></svg>';

  // ---------------- 渲染 ----------------
  function renderWs() {
    const box = $("wsList");
    box.innerHTML = "";
    state.workspaces.forEach((w) => {
      const el = document.createElement("div");
      el.className = "ws" + (w.id === state.activeWs ? " active" : "");
      // 键盘可访问性（P2-13）：整行可 Tab 聚焦，Enter/Space 等同点击；
      // 行内的重命名/删除也是独立可聚焦按钮（span 用 role=button 模拟）。
      el.innerHTML = WS_ICON + '<span class="nm"></span>'
        + '<span class="ren" role="button" tabindex="0" title="' + I18N.t("重命名工作区")
        + '" aria-label="' + I18N.t("重命名工作区") + '">' + ICON_RENAME + '</span>'
        + '<span class="del" role="button" tabindex="0" title="' + I18N.t("删除工作区")
        + '" aria-label="' + I18N.t("删除工作区") + '">' + ICON_DELETE + '</span>';
      el.querySelector(".nm").textContent = wsNameText(w);
      el.title = (w.folder || wsNameText(w)) + (w.legacy ? I18N.t("（旧路径）") : "");
      el.setAttribute("tabindex", "0");
      el.setAttribute("role", "button");
      el.setAttribute("aria-label", wsNameText(w));
      bindActivate(el, (ev) => {
        if (ev.target && ev.target.closest && ev.target.closest(".ren,.del")) return;
        if (w.id === state.activeWs) return;
        saveDraft();
        // 切工作区不中止模型回答；答完的会话仍在后台运行，回来可继续看实时内容。
        clearAttachments();   // 切工作区：A 的待发附件不能带到 B（P2-17）
        state.activeWs = w.id;
        state.activeConv = w.convs[0].id;
        save(); renderAll(); applyDraft();
        $("input").focus();
      });
      bindActivate(el.querySelector(".ren"), (ev) => {
        ev.stopPropagation();
        renameWs(w);
      });
      bindActivate(el.querySelector(".del"), async (ev) => {
        ev.stopPropagation();
        const ok = await confirmDlg(I18N.t("删除工作区"), I18N.t("删除「{name}」及其 {n} 个会话？此操作不可撤销。", { name: wsNameText(w), n: w.convs.length }));
        if (!ok) return;
        w.convs.forEach((cc) => {
          if (typeof window.convBusy === "function" && window.convBusy(cc.id)) stopStream(cc.id);
        });
        state.workspaces = state.workspaces.filter((x) => x.id !== w.id);
        if (!state.workspaces.length) {
          try { await createWorkspace(window.LEGACY_DEFAULTS.wsDefault); } catch (e) { toast(I18N.t("创建默认工作区失败：{msg}", { msg: e.message })); }
          return;
        }
        if (!state.workspaces.some((x) => x.id === state.activeWs)) {
          state.activeWs = state.workspaces[0].id;
          state.activeConv = state.workspaces[0].convs[0].id;
          clearAttachments();
        }
        save(); renderAll(); applyDraft();
      });
      box.appendChild(el);
    });
    const head = $("convHead");
    if (head) {
      // 动态文案（带工作区名）：apply 不再覆盖；语言切换由 renderAll→renderWs 重写（F-01）
      head.setAttribute("data-i18n-dynamic", "1");
      head.textContent = I18N.t("会话 · {name}", { name: wsNameText(ws()) });
    }
  }
  async function convActions(c) {
    const action = await dialog({
      title: I18N.t("会话操作"),
      body: `<div class="conv-actions">
        <button class="ghost" data-act="rename">${I18N.t("重命名")}</button>
        <button class="ghost" data-act="copy">${I18N.t("复制到工作区…")}</button>
        <button class="ghost" data-act="move">${I18N.t("移动到工作区…")}</button>
      </div><div class="hintx">${esc(I18N.t("「{name}」", { name: convTitleText(c) }))}</div>`,
      ok: I18N.t("关闭"),
      cancel: I18N.t("取消"),
      onOpen(b, close) {
        b.querySelectorAll("[data-act]").forEach((btn) => {
          btn.onclick = () => close(btn.dataset.act);
        });
      },
    });
    if (action === "rename") return renameConv(c);
    if (action === "copy" || action === "move") return convToWorkspace(c, action);
  }

  async function convToWorkspace(c, mode) {
    const src = ws();
    const targets = state.workspaces.filter((w) => w.id !== src.id);
    if (!targets.length) { toast(I18N.t("只有一个工作区，先在左侧新建一个")); return; }
    const box = await dialog({
      title: I18N.t(mode === "copy" ? "复制到工作区" : "移动到工作区"),
      body: '<div class="fld"><label>' + I18N.t("目标工作区") + '</label><select id="cvWs">' +
        targets.map((w) => `<option value="${w.id}">${esc(wsNameText(w))}${w.legacy ? I18N.t("（旧路径）") : ""}</option>`).join("") +
        '</select></div><div class="hintx">' +
        I18N.t(mode === "copy" ? "复制会生成一个新会话，原会话保留。" : "移动后原会话从当前工作区移除。") +
        '</div>',
      ok: I18N.t(mode === "copy" ? "复制" : "移动"),
    });
    if (!box) return;
    const target = state.workspaces.find((w) => w.id === box.querySelector("#cvWs").value);
    if (!target || target.id === src.id) return;

    if (mode === "copy") {
      const copy = JSON.parse(JSON.stringify(c));
      copy.id = uid();
      copy.title = copyConvTitle(c);
      copy.createdAt = Date.now();
      copy.autoApprove = [];
      copy.trustAsked = [];
      copy.draft = "";
      target.convs.unshift(copy);
      save(); renderAll();
      toast(I18N.t("已复制到「{name}」", { name: wsNameText(target) }));
      return;
    }

    if (target.convs.some((x) => x.id === c.id)) { toast(I18N.t("目标工作区已有同一会话，已取消")); return; }
    src.convs = src.convs.filter((x) => x.id !== c.id);
    if (!src.convs.length) src.convs.push(newConv());
    target.convs.unshift(c);
    state.activeWs = target.id;
    state.activeConv = c.id;
    clearAttachments();   // 会话被移动到别的工作区：待发附件属于旧上下文（P2-17）
    save(); renderAll(); applyDraft();
    toast(I18N.t("已移动到「{name}」", { name: wsNameText(target) }));
  }

  async function renameConv(c) {
    const box = await dialog({
      title: I18N.t("重命名会话"),
      body: '<div class="fld"><label>' + I18N.t("名称") + '</label><input id="rnName" maxlength="60" placeholder="' + I18N.t("会话名称") + '"></div>' +
            '<div class="hintx">' + I18N.t("留空则恢复为「新会话」，下次发消息会自动取首条内容命名。") + '</div>',
      ok: I18N.t("保存"),
      onOpen(b, close) {
        const input = b.querySelector("#rnName");
        input.value = isDefaultConvTitle(c.title) ? "" : c.title;
        const submit = () => close({ name: input.value.trim() });
        b.querySelector("[data-yes]").onclick = submit;
        input.addEventListener("keydown", (e) => {
          if (e.key !== "Enter") return;
          if (e.isComposing || e.keyCode === 229) return;   // 输入法候选回车不提交
          e.preventDefault(); submit();
        });
      },
    });
    if (!box) return;
    // 空名或直接接受翻译后的默认标题「新会话」时，存储仍写中文哨兵（F-03）
    c.title = (!box.name || box.name === I18N.t("新会话"))
      ? window.LEGACY_DEFAULTS.convTitle : box.name;
    save(); renderConvs(); renderHeader();
  }

  async function renameWs(w) {
    const box = await dialog({
      title: I18N.t("重命名工作区"),
      body: '<div class="fld"><label>' + I18N.t("名称") + '</label><input id="rwName" maxlength="40" placeholder="' + I18N.t("工作区名称") + '"></div>' +
            '<div class="hintx">' + I18N.t("只改显示名，不影响文件夹路径。") + '</div>',
      ok: I18N.t("保存"),
      onOpen(b, close) {
        const input = b.querySelector("#rwName");
        input.value = wsNameText(w);
        const submit = () => {
          const val = input.value.trim();
          // 输入框显示的是翻译后的名字：没改就保留原中文哨兵，避免把 Default workspace 落盘（F-03）；
          // 清空仍按旧行为回落到默认名「工作区」（由下面 w.name 赋值兜底）。
          const keep = val === wsNameText(w);
          close({ name: keep ? w.name : val });
        };
        b.querySelector("[data-yes]").onclick = submit;
        input.addEventListener("keydown", (e) => {
          if (e.key !== "Enter") return;
          if (e.isComposing || e.keyCode === 229) return;   // 输入法候选回车不提交
          e.preventDefault(); submit();
        });
      },
    });
    if (!box) return;
    w.name = box.name || window.LEGACY_DEFAULTS.wsName;
    save(); renderWs(); renderConvs(); renderHeader();
  }

  // 每个会话自己的草稿：切走时存，切回时恢复
  function saveDraft() {
    const c = conv();
    if (c) c.draft = $("input").value;
  }
  function applyDraft() {
    const c = conv();
    $("input").value = (c && typeof c.draft === "string") ? c.draft : "";
    autoGrow();
  }

  function convPreviewText(c) {
    const msgs = (c.messages || []).filter((m) => m && m.role !== "system" && m.role !== "tool");
    let text = "";
    for (let i = msgs.length - 1; i >= 0; i -= 1) {
      const raw = String(msgs[i].content || msgs[i].reasoning || "").trim();
      if (raw) { text = raw; break; }
    }
    if (!text) text = String(c.draft || "").trim();
    text = text.replace(/```[\s\S]*?```/g, " ")
      .replace(/[#>*_`~\[\]()!|]/g, " ").replace(/-{2,}/g, " ").replace(/\s+/g, " ").trim();
    if (!text) return I18N.t("开始新的对话");
    return text.length > 72 ? text.slice(0, 72).trim() + "…" : text;
  }
  function convActivityAt(c) {
    let at = Number(c.createdAt) || 0;
    (c.messages || []).forEach((m) => {
      if (!m) return;
      at = Math.max(at, Number(m.at) || 0, Number(m.meta && m.meta.at) || 0);
    });
    return at;
  }
  function fmtRelativeTime(at) {
    const ts = Number(at) || 0;
    if (!ts) return "";
    const diff = Math.max(0, Date.now() - ts);
    const min = Math.floor(diff / 60000);
    if (min < 1) return I18N.t("刚刚");
    if (min < 60) return I18N.t("{n} 分钟前", { n: min });
    const hr = Math.floor(min / 60);
    if (hr < 24) return I18N.t("{n} 小时前", { n: hr });
    const day = Math.floor(hr / 24);
    if (day < 7) return I18N.t("{n} 天前", { n: day });
    return fmtClock(ts);
  }

  function renderConvs() {
    const box = $("convList");
    box.innerHTML = "";
    ws().convs.forEach((c) => {
      const el = document.createElement("div");
      el.className = "conv" + (c.id === state.activeConv ? " active" : "");
      const running = typeof window.convBusy === "function" && window.convBusy(c.id);
      // 正在执行任务的会话在图标上显示转圈，单独占一格，不和标题/按钮重叠。
      el.innerHTML = '<span class="conv-glyph">' + ICON_CHAT + (running
        ? '<span class="conv-busy" role="status" aria-label="' + I18N.t("正在执行任务") + '"></span>'
        : '') + '</span>'
        + '<span class="t"><span class="tt"></span></span>'
        + '<small class="conv-sub"></small>'
        + '<span class="ren" role="button" tabindex="0" title="' + I18N.t("会话操作（重命名 / 复制 / 移动）")
        + '" aria-label="' + I18N.t("会话操作（重命名 / 复制 / 移动）") + '">' + ICON_RENAME + '</span>'
        + '<span class="del" role="button" tabindex="0" title="' + I18N.t("删除会话")
        + '" aria-label="' + I18N.t("删除会话") + '">' + ICON_DELETE + '</span>';
      el.querySelector(".tt").textContent = convTitleText(c);
      const sub = el.querySelector(".conv-sub");
      if (sub) sub.textContent = convPreviewText(c) + " · " + fmtRelativeTime(convActivityAt(c));
      el.setAttribute("tabindex", "0");
      el.setAttribute("role", "button");
      el.setAttribute("aria-label", I18N.t("会话：{name}", { name: convTitleText(c) }));
      bindActivate(el, (ev) => {
        if (ev.target && ev.target.closest && ev.target.closest(".ren,.del")) return;
        if (c.id === state.activeConv) return;
        saveDraft();
        // 切会话不中止模型回答；发送准入由 canStartTurn 按模型/加载状态拦截。
        clearAttachments();   // 切会话：A 的待发附件不能带到 B（P2-17）
        state.activeConv = c.id;
        save(); renderAll(); applyDraft();
        $("input").focus();
      });
      bindActivate(el.querySelector(".ren"), (ev) => { ev.stopPropagation(); convActions(c); });
      bindActivate(el.querySelector(".del"), async (ev) => {
        ev.stopPropagation();
        // 空会话（没消息也没草稿）删掉不用问：本来就没有可丢的内容
        const empty = !(c.messages || []).length && !(c.draft || "").trim();
        // 先问再停：点「取消」不该把正在输出的流一起中止
        if (!empty) {
          const ok = await confirmDlg(I18N.t("删除会话"), I18N.t("删除「{name}」？此操作不可撤销。", { name: convTitleText(c) }));
          if (!ok) return;
        }
        if (typeof window.convBusy === "function" && window.convBusy(c.id)) stopStream(c.id);
        const w = ws();
        w.convs = w.convs.filter((x) => x.id !== c.id);
        if (!w.convs.length) w.convs.push(newConv());
        if (!w.convs.some((x) => x.id === state.activeConv)) {
          state.activeConv = w.convs[0].id;
          clearAttachments();
        }
        save(); renderAll(); applyDraft();
      });
      box.appendChild(el);
    });
    fitConvTitles();
    try { if (window.renderQueue) renderQueue(); } catch (e) {}
  }

  // 会话标题：放不下就标成 .long（左对齐 + 右侧淡出），悬停时来回滚动看完。
  // 滚动距离按真实溢出量算，短名字不会动。
  function fitConvTitles() {
    const box = $("convList");
    if (!box) return;
    requestAnimationFrame(() => {
      box.querySelectorAll(".conv .t").forEach((t) => {
        const inner = t.querySelector(".tt");
        if (!inner) return;
        const shift = inner.scrollWidth - t.clientWidth;
        if (shift > 1) {
          t.classList.add("long");
          t.style.setProperty("--shift", shift + "px");
          t.style.setProperty("--dur", Math.max(2.5, Math.min(14, shift / 32)) + "s");
        } else {
          t.classList.remove("long");
          t.style.removeProperty("--shift");
          t.style.removeProperty("--dur");
        }
      });
    });
  }
  let convResizeTimer = 0;
  window.addEventListener("resize", () => {
    clearTimeout(convResizeTimer);
    convResizeTimer = setTimeout(fitConvTitles, 150);
  });
  // 线条风格文件夹图标（跟随文字颜色，透明背景）
  const ICON_FOLDER =
    '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" ' +
    'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4l1.8 2.2h7.2A1.5 1.5 0 0 1 19 9.7v7.8A1.5 1.5 0 0 1 17.5 19h-13A1.5 1.5 0 0 1 3 17.5z"/>' +
    '</svg>';


  function renderSideStatus() {
    const title = $("sideStatusTitle"), tag = $("sideStatusTag"), dot = $("sideStatusDot");
    if (!title && !tag && !dot) return;
    const live = !!($("dot") && $("dot").classList.contains("on"));
    const modelName = modelId ? ((typeof window.nameFor === "function") ? window.nameFor(modelId) : modelId) : "";
    if (title) {
      title.textContent = modelName || "llama-server";
      title.title = modelName || "llama-server";
    }
    if (tag) {
      tag.textContent = live ? I18N.t("已连接") : I18N.t("未连接");
      tag.classList.toggle("off", !live);
      tag.setAttribute("data-i18n-dynamic", "1");
    }
    if (dot) dot.classList.toggle("on", live);
  }

  // ---- thinking-level pill in the composer ----
  function currentThinkEntry() {
    const id = String(window.modelId || modelId || "");
    const list = window.modelCatalog || [];
    for (let i = 0; i < list.length; i += 1) {
      if (list[i] && String(list[i].id) === id) return list[i];
    }
    return null;
  }
  function thinkLevelText(v) {
    if (v === "auto") return I18N.t("默认");
    if (v === "off") return I18N.t("关闭");
    if (v === "on") return I18N.t("开启");
    if (v === "low") return I18N.t("低");
    if (v === "medium") return I18N.t("中");
    if (v === "high") return I18N.t("高");
    if (v === "xhigh") return I18N.t("极高");
    return String(v);
  }
  function thinkLevelHint(v) {
    if (v === "auto") return I18N.t("跟随模型默认");
    if (v === "off") return I18N.t("关闭思考");
    if (v === "on") return I18N.t("开启思考");
    if (v === "low") return I18N.t("少想一点，回答更快");
    if (v === "medium") return I18N.t("平衡思考与速度");
    if (v === "high") return I18N.t("多想一点，回答更稳");
    if (v === "xhigh") return I18N.t("想得最久，适合难题");
    return "";
  }
  function thinkLevelsOf(entry) {
    const raw = entry && Array.isArray(entry.thinking_levels) ? entry.thinking_levels : [];
    const out = [];
    raw.forEach((v) => { if (v && v !== "auto" && out.indexOf(v) < 0) out.push(v); });
    return out;
  }
  function fillThinkMenu(entry, levels, cur) {
    const menu = $("thinkMenu");
    if (!menu) return;
    menu.innerHTML = "";
    const title = document.createElement("div");
    title.className = "think-menu-title";
    title.textContent = I18N.t("思考强度");
    menu.appendChild(title);
    ["auto"].concat(levels).forEach((v) => {
      const opt = document.createElement("button");
      opt.type = "button";
      opt.className = "think-option" + (v === cur ? " selected" : "");
      opt.setAttribute("role", "option");
      opt.setAttribute("aria-selected", v === cur ? "true" : "false");
      opt.dataset.value = v;
      const main = document.createElement("span");
      main.className = "think-option-main";
      main.textContent = thinkLevelText(v);
      const hint = document.createElement("span");
      hint.className = "think-option-hint";
      hint.textContent = thinkLevelHint(v);
      opt.appendChild(main);
      if (hint.textContent) opt.appendChild(hint);
      menu.appendChild(opt);
    });
    if (levels.indexOf("off") < 0) {
      const note = document.createElement("div");
      note.className = "think-menu-note";
      note.textContent = I18N.t("该模型只能调档位，不能关闭思考");
      menu.appendChild(note);
    }
  }
  function closeThinkingMenu() {
    const menu = $("thinkMenu"), btn = $("thinkBtn");
    if (menu) menu.hidden = true;
    if (btn) btn.setAttribute("aria-expanded", "false");
  }
  function openThinkingMenu() {
    const btn = $("thinkBtn"), menu = $("thinkMenu"), entry = currentThinkEntry();
    if (!btn || !menu || !entry) return;
    const levels = thinkLevelsOf(entry);
    if (!levels.length) return;
    let cur = entry.thinking || "auto";
    if (cur !== "auto" && levels.indexOf(cur) < 0) cur = "auto";
    fillThinkMenu(entry, levels, cur);
    menu.hidden = false;
    btn.setAttribute("aria-expanded", "true");
    const sel = menu.querySelector(".think-option.selected") || menu.querySelector(".think-option");
    if (sel) setTimeout(() => { try { sel.focus(); } catch (e) {} }, 0);
  }
  function renderThinkingPill() {
    const btn = $("thinkBtn"), lab = $("thinkLabel");
    if (!btn || !lab) return;
    const entry = currentThinkEntry(), levels = thinkLevelsOf(entry), supported = levels.length > 0;
    let cur = (entry && entry.thinking) || "auto";
    if (cur !== "auto" && levels.indexOf(cur) < 0) cur = "auto";
    btn.disabled = !supported;
    btn.classList.toggle("unsupported", !supported);
    lab.textContent = supported ? I18N.t("思考：{level}", { level: thinkLevelText(cur) }) : I18N.t("思考：不支持");
    lab.setAttribute("data-i18n-dynamic", "1");
    btn.title = supported ? I18N.t("思考强度（当前模型）") : I18N.t("该模型模板不支持思考开关");
    const menu = $("thinkMenu");
    if (menu && !menu.hidden) {
      if (!supported) closeThinkingMenu();
      else fillThinkMenu(entry, levels, cur);
    }
    btn.setAttribute("aria-expanded", menu && !menu.hidden ? "true" : "false");
  }
  async function setThinkingLevel(value) {
    const entry = currentThinkEntry();
    if (!entry || !entry.role) return false;
    const prev = entry.thinking || "auto";
    if (value === prev) { closeThinkingMenu(); renderThinkingPill(); return true; }
    try {
      const r = await window.apiPost("/api/model/thinking", { model: entry.role, thinking: value });
      entry.thinking = (r && r.thinking) || value;
      if (r && Array.isArray(r.thinking_levels)) entry.thinking_levels = r.thinking_levels;
      closeThinkingMenu();
      renderThinkingPill();
      toast(I18N.t("已保存：下一条消息生效（无需重启）"));
      return true;
    } catch (e) {
      toast(I18N.t("保存失败：{msg}", { msg: e && e.message ? e.message : String(e) }));
      renderThinkingPill();
      return false;
    }
  }

  function renderHeader() {
    const w = ws(), c = conv();
    $("convTitle").textContent = convTitleText(c);
    // 顶部 chip 的文案/标题都是动态拼的（含路径/开关状态），标记后 apply 不覆盖
    const chipFolder = $("chipFolder");
    chipFolder.setAttribute("data-i18n-dynamic", "1");
    chipFolder.innerHTML = ICON_FOLDER + "<span>" + esc(w.folder || I18N.t("未设置")) + "</span>";
    chipFolder.title = (w.folder || I18N.t("未设置")) + (w.legacy ? I18N.t("（旧路径，可在设置里迁移）") : I18N.t("（只读；总工作区在设置里改）"));
    const chipListing = $("chipListing");
    chipListing.setAttribute("data-i18n-dynamic", "1");
    chipListing.textContent = I18N.t(w.includeListing ? "清单 开" : "清单 关");
    chipListing.classList.toggle("on", !!w.includeListing);
    chipListing.title = w.includeListing
      ? I18N.t("sent 时会把该目录的顶层清单放进系统提示词") : I18N.t("点击开关：把目录清单放进上下文");

    // 会话绑定的模型 vs 服务端当前模型
    const sel = $("model");
    const warn = $("modelWarn");
    const bound = c.model || "";
    if (sel && bound) {
      const has = Array.prototype.some.call(sel.options, (o) => o.value === bound);
      if (has && !(typeof window.convBusy === "function" && window.convBusy(c.id))) {
        sel.value = bound;
        // 常驻多模型：会话绑定的才是真正要用的模型；否则 modelId 会停在上一张卡，
        // 导致请求发到 Y、权限/工具上限却按 X 算（8 秒轮询窗口内可越权）。
        if (poolCfg && poolCfg.enabled) window.modelId = bound;
      }
      if (bound && modelId && bound !== modelId) {
        warn.setAttribute("data-i18n-dynamic", "1");
        warn.style.display = "";
        warn.textContent = I18N.t("≠ 原用 {name}", { name: bound });
        warn.title = I18N.t("本会话之前用的是「{prev}」，当前服务端加载的是「{cur}」", { prev: bound, cur: modelId });
      } else {
        warn.style.display = "none";
      }
    } else if (warn) {
      warn.style.display = "none";
    }
    updatePermChip();   // 换模型后工具上限/联网跟着这张卡变
    updateMaxtokInfo();
    renderSideStatus();
    renderThinkingPill();
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.renderWs = renderWs;
  window.convActions = convActions;
  window.convToWorkspace = convToWorkspace;
  window.renameConv = renameConv;
  window.renameWs = renameWs;
  window.saveDraft = saveDraft;
  window.applyDraft = applyDraft;
  window.renderConvs = renderConvs;
  window.renderHeader = renderHeader;
  window.ICON_FOLDER = ICON_FOLDER;
  window.renderSideStatus = renderSideStatus;
  window.renderThinkingPill = renderThinkingPill;
  window.openThinkingMenu = openThinkingMenu;
  window.closeThinkingMenu = closeThinkingMenu;
  window.setThinkingLevel = setThinkingLevel;
})();
