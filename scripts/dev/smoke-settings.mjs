// 聊天设置场景：语言选项自称、四栏设置弹窗与全局默认背景。
import { sleep } from "./smoke-lib.mjs";
import { captureScreenshot } from "./smoke-session.mjs";

export async function runLanguageAutonymsMode(session, args) {
  const { evaluate, waitFor, clientErrors } = session;
  // 语言下拉：切到 English 后菜单项仍应是“简体中文 / English”两个自称，不能变成
  // “Simplified Chinese / English”。通过真实设置弹窗 + 自绘 TLSelect 菜单验证。
  if (!(await waitFor("!!(window.I18N && window.I18N.setLang && document.getElementById('openSettings'))", 30000))) {
    throw new Error("语言场景：聊天页没有就绪");
  }
  const snap = async () => JSON.parse(await evaluate(`(() => {
    const sel = document.getElementById("sLang");
    const st = sel && sel._tlsel;
    return JSON.stringify({
      lang: document.documentElement.lang,
      options: sel ? Array.from(sel.options).map((o) => o.textContent) : [],
      button: st ? st.btn.textContent : "",
      items: st ? Array.from(st.menu.querySelectorAll(".tlsel-item")).map((x) => x.textContent) : [],
      menuOpen: !!(st && st.menu.classList.contains("show")),
    });
  })()`));
  await evaluate('(() => { window.I18N.setLang("en", { persist: false }); return true; })()');
  await sleep(150);
  await evaluate('(() => { document.getElementById("openSettings").click(); return true; })()');
  await sleep(150);
  const en = await snap();
  await evaluate("(() => { const s = document.getElementById('sLang'); if (s && s._tlsel) s._tlsel.btn.click(); return true; })()");
  await sleep(120);
  const enOpen = await snap();
  await evaluate('(() => { window.I18N.setLang("zh", { persist: false }); return true; })()');
  await sleep(150);
  const zh = await snap();
  const out = { ok: true, mode: "language-autonyms", en, enOpen, zh, errors: clientErrors.slice(0, 8) };
  console.log(JSON.stringify(out));
  return 0;
}

export async function runSettingsLayoutMode(session, args) {
  const { cdp, sessionId, evaluate, waitFor, clientErrors } = session;
  // 设置弹窗：四栏模块 + 全局默认背景（设置兜底，模型卡覆盖）。用真实 /chat 和临时面板。
  // FE-15 新语义：上传/清除/选色先只进「预览层」（即时可见，不改 state.settings、不写 sidecar），
  // 关闭（Esc/关闭按钮）未保存要还原；点「保存」才 POST sidecar / 写 settings 并落盘。
  await cdp.send("Emulation.setDeviceMetricsOverride", {
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
  }, sessionId);
  if (!(await waitFor("typeof state !== 'undefined' && !!(state.settings) && typeof fillSettings === 'function' && !!document.getElementById('openSettings')", 30000))) {
    const diag = await evaluate(`JSON.stringify({ state: typeof state, settings: !!(state && state.settings), fillSettings: typeof fillSettings, open: !!document.getElementById("openSettings"), toast: (document.getElementById("toast") || {}).textContent || "", body: document.body.innerText.slice(0, 260) })`);
    throw new Error("设置场景：聊天页没有就绪 " + diag + " errors=" + JSON.stringify(clientErrors.slice(0, 10)));
  }
  // 小工具：预览层/背景层/服务端设置的状态快照（供各阶段复用，避免重复长脚本）。
  await evaluate(`(() => {
    const layers = () => [document.getElementById("bgA"), document.getElementById("bgB")].filter(Boolean);
    window.__smokeSettings = {
      sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
      bgState: () => {
        const all = layers();
        return {
          active: all.filter((l) => l.classList.contains("on")).map((l) => l.style.backgroundImage || "").join(" "),
          all: all.map((l) => l.style.backgroundImage || "").join(" "),
          has: !!window.__hasModelBackground,
        };
      },
      sidecarStatus: async () => {
        try { return (await fetch("/api/model-background?role=__default__", { cache: "no-store" })).status; }
        catch (e) { return -1; }
      },
      serverSettings: async () => {
        try {
          const j = await fetch("/api/sessions", { cache: "no-store" }).then((r) => r.json());
          return (j && j.data && j.data.settings) || {};
        } catch (e) { return {}; }
      },
      uploadBg: async () => {
        // 1x1 PNG，足够通过 FileReader → Image → canvas → JPEG data URL 的预览链路。
        const b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
        const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
        const file = new File([bytes], "bg.png", { type: "image/png" });
        const dt = new DataTransfer(); dt.items.add(file);
        const input = document.getElementById("bgImageFile");
        input.files = dt.files;
        input.dispatchEvent(new Event("change", { bubbles: true }));
      },
      open: async () => {
        document.getElementById("openSettings").click();
        for (let i = 0; i < 60 && document.getElementById("settingsMask").style.display === "none"; i++) await window.__smokeSettings.sleep(100);
        await window.__smokeSettings.sleep(250);
      },
    };
    return true;
  })()`);
  // 这个场景从干净的全局背景开始：先清 sidecar（state.settings.background 为空，避免上一次残留）。
  await evaluate('(async () => { await fetch("/api/model-background", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ role: "__default__", clear: true }) }); return true; })()');
  await evaluate('(() => { document.getElementById("openSettings").click(); return true; })()');
  if (!(await waitFor("document.getElementById('settingsMask').style.display !== 'none' && !!document.querySelector('.settings-dlg .set-grid')", 10000))) {
    throw new Error("设置场景：设置弹窗没有打开");
  }
  await sleep(250);
  const snap = JSON.parse(await evaluate(`(() => {
    const grid = document.querySelector(".settings-dlg .set-grid");
    const mods = Array.from(grid.children).map((el) => ({
      id: el.id, title: (el.querySelector(".set-mod-title") || {}).textContent || "",
      left: Math.round(el.getBoundingClientRect().left), top: Math.round(el.getBoundingClientRect().top),
      width: Math.round(el.getBoundingClientRect().width),
    }));
    const owner = (id) => { const el = document.getElementById(id); return el && el.closest(".set-mod") ? el.closest(".set-mod").id : ""; };
    const groups = {
      personal: ["sUserName", "sUserAvatarImg", "sAccent", "sAccentColor", "sBgImage", "btnBgImage", "btnBgImageReset"],
      files: ["sLlamaExe", "sPickLlama", "sScanLlama", "sRootFolder", "sMigrateLegacy"],
      display: ["sLang", "sShowSpaces", "sTextOutline", "sStream", "sScrollReply"],
      harness: ["sSystem", "sSysAdv", "sToolLevel", "sSysOverride", "sSysOverrideText"],
    };
    const owners = {};
    Object.keys(groups).forEach((g) => { owners[g] = groups[g].map((id) => owner(id)); });
    const dlg = document.querySelector(".settings-dlg");
    const tabButtons = Array.from(document.querySelectorAll(".set-tabs [data-set-tab]"));
    const tabs = tabButtons.map((el) => ({
      id: el.id, target: el.getAttribute("data-set-tab"),
      selected: el.getAttribute("aria-selected") === "true",
    }));
    const tabChecks = {};
    tabButtons.forEach((tab) => {
      tab.click();
      const panel = document.getElementById(tab.getAttribute("data-set-tab"));
      const open = Array.from(document.querySelectorAll(".set-grid .set-mod")).filter((el) =>
        !el.hidden && getComputedStyle(el).display !== "none").map((el) => el.id);
      tabChecks[tab.getAttribute("data-set-tab")] = {
        active: panel.classList.contains("is-active"),
        hidden: panel.hidden,
        display: getComputedStyle(panel).display,
        overflowY: getComputedStyle(panel).overflowY,
        open,
      };
    });
    const filesTab = document.getElementById("setTabFiles");
    const filesPanel = document.getElementById("setFiles");
    filesTab.click();
    filesPanel.scrollTop = 120;
    const filesScrolled = filesPanel.scrollTop;
    const filesScrollHeight = filesPanel.scrollHeight;
    const filesClientHeight = filesPanel.clientHeight;
    document.getElementById("setTabPersonal").click();
    filesTab.click();
    const filesRestored = filesPanel.scrollTop;
    document.getElementById("setTabPersonal").click();
    return JSON.stringify({
      mods, owners,
      tabs, tabChecks,
      filesScroll: {
        scrolled: filesScrolled, restored: filesRestored,
        scrollHeight: filesScrollHeight, clientHeight: filesClientHeight,
      },
      gridCols: getComputedStyle(grid).gridTemplateColumns.split(" ").length,
      modalWidth: Math.round(dlg.getBoundingClientRect().width),
      modalHeight: Math.round(dlg.getBoundingClientRect().height),
      noHorizontalOverflow: dlg.scrollWidth <= dlg.clientWidth + 1,
      initialBg: state.settings.background || "",
      initialAccent: state.settings.accent || "",
      previewHidden: document.getElementById("sBgImage").style.display === "none",
      bg: window.__smokeSettings.bgState(),
    });
  })()`));

  // ---- 阶段 1：上传 + 选色只进预览；页面即时生效；sidecar / settings / 服务端都没写 ----
  const uploadPreview = JSON.parse(await evaluate(`(async () => {
    const S = window.__smokeSettings, sleep = S.sleep;
    document.getElementById("sUserName").value = "未保存草稿";
    await S.uploadBg();
    for (let i = 0; i < 60 && !(window.__appearancePreview && window.__appearancePreview.backgroundDataUrl); i++) await sleep(100);
    await sleep(350);
    const pv = window.__appearancePreview || {};
    const preview = document.getElementById("sBgImage");
    const previewSrc = preview.getAttribute("src") || "";
    // 默认主题色也走预览层：即时生效但 state.settings 不变
    const acc = document.getElementById("sAccent");
    acc.value = "#123456";
    acc.dispatchEvent(new Event("input", { bubbles: true }));
    await sleep(250);
    const bg = S.bgState();
    const modelSel = document.getElementById("model");
    let modelId = modelSel ? modelSel.value : "";
    if (!modelId && modelSel) {
      const opt = document.createElement("option");
      opt.value = "qwen"; opt.textContent = "qwen"; modelSel.appendChild(opt); modelSel.value = "qwen"; modelId = "qwen";
    }
    const modelRole = (window.__themeAlias && window.__themeAlias[modelId]) || modelId;
    // 模型卡覆盖：同一切换帧里模型自己的 bg 优先于全局预览（themeCfg 按 role 存）。
    window.__themeCfg = {}; window.__themeCfg[modelRole] = { bg: "modelrev" };
    if (typeof window.__themeRefresh === "function") window.__themeRefresh();
    await sleep(150);
    const overrideBg = S.bgState();
    window.__themeCfg = {};
    if (typeof window.__themeRefresh === "function") window.__themeRefresh();
    await sleep(150);
    const fallbackBg = S.bgState();
    return JSON.stringify({
      previewFlag: !!(pv && pv.backgroundDataUrl),
      stateBg: state.settings.background || "",
      cfgBg: (window.__skinCfg || {}).background || "",
      previewShown: preview.style.display !== "none",
      previewSrc,
      previewIsDataUrl: previewSrc.indexOf("data:image/") === 0,
      hint: (document.getElementById("sBgHint") || {}).textContent || "",
      bg, layerUrl: bg.active,
      previewApplied: bg.active.indexOf("data:image/") >= 0,
      overrideApplied: overrideBg.active.indexOf("role=" + encodeURIComponent(modelRole)) >= 0
        && overrideBg.active.indexOf("rev=modelrev") >= 0,
      modelCardWins: overrideBg.active.indexOf("data:image/") < 0,
      fallbackIsPreview: fallbackBg.active.indexOf("data:image/") >= 0,
      hasBackgroundClass: bg.has,
      draftName: document.getElementById("sUserName").value,
      accentPreviewSkin: (window.__skinCfg || {}).accent || "",
      accentPreviewState: state.settings.accent || "",
      sidecarStatus: await S.sidecarStatus(),
      serverSettingsBg: (await S.serverSettings()).background || "",
      serverSettingsAccent: (await S.serverSettings()).accent || "",
    });
  })()`));

  // ---- 阶段 2：Esc 关闭（未保存）→ 预览丢弃、视觉还原、不写 sidecar/state ----
  const afterCancel = JSON.parse(await evaluate(`(async () => {
    const S = window.__smokeSettings, sleep = S.sleep;
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    await sleep(350);
    const preview = document.getElementById("sBgImage");
    const bg = S.bgState();
    return JSON.stringify({
      open: document.getElementById("settingsMask").style.display !== "none",
      previewNull: !window.__appearancePreview,
      stateBg: state.settings.background || "",
      cfgBg: (window.__skinCfg || {}).background || "",
      previewHidden: preview.style.display === "none",
      previewSrc: preview.getAttribute("src") || "",
      hint: (document.getElementById("sBgHint") || {}).textContent || "",
      bg, layerUrl: bg.active,
      hasBackgroundClass: bg.has,
      accentState: state.settings.accent || "",
      accentSkin: (window.__skinCfg || {}).accent || "",
      stateUserName: state.settings.userName || "",
      sidecarStatus: await S.sidecarStatus(),
    });
  })()`));

  // ---- 阶段 3：关闭后在输入框打字触发自动保存 → 服务端 settings 不得带预览值 ----
  const autosave = JSON.parse(await evaluate(`(async () => {
    const S = window.__smokeSettings, sleep = S.sleep;
    const input = document.getElementById("input");
    input.value = "自动保存不带预览";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await sleep(1700);
    const srv = await S.serverSettings();
    let draft = "";
    for (const w of state.workspaces || []) {
      for (const c of w.convs || []) if (c.id === state.activeConv) draft = c.draft || "";
    }
    return JSON.stringify({
      inputValue: input.value,
      stateBg: state.settings.background || "",
      stateAccent: state.settings.accent || "",
      stateDraft: draft,
      serverSettingsBg: srv.background || "",
      serverAccent: srv.accent || "",
      serverSettingCount: Object.keys(srv).length,
    });
  })()`));

  // ---- 阶段 4：再次上传 + 选色 → 点保存 → sidecar/settings/服务端才写 ----
  const saved = JSON.parse(await evaluate(`(async () => {
    const S = window.__smokeSettings, sleep = S.sleep;
    // 「保存」会校验总工作区：临时索引没写 rootWorkspace 时用当前工作区目录补上（等价于已配置）。
    if (!state.settings.rootWorkspace) {
      const folder = (state.workspaces[0] && state.workspaces[0].folder) || "";
      if (folder) state.settings.rootWorkspace = folder;
    }
    const rootInput = document.getElementById("sRootFolder");
    if (rootInput && !rootInput.value && state.settings.rootWorkspace) rootInput.value = state.settings.rootWorkspace;
    await S.open();
    await S.uploadBg();
    for (let i = 0; i < 60 && !(window.__appearancePreview && window.__appearancePreview.backgroundDataUrl); i++) await sleep(100);
    const acc = document.getElementById("sAccent");
    acc.value = "#123456";
    acc.dispatchEvent(new Event("input", { bubbles: true }));
    await sleep(400);
    document.getElementById("sSave").click();
    for (let i = 0; i < 80 && (document.getElementById("settingsMask").style.display !== "none"
        || !(state.settings.background || "")); i++) await sleep(100);
    await sleep(1300);
    const preview = document.getElementById("sBgImage");
    const bg = S.bgState();
    const srv = await S.serverSettings();
    return JSON.stringify({
      open: document.getElementById("settingsMask").style.display !== "none",
      rev: state.settings.background || "",
      stateBg: state.settings.background || "",
      cfgBg: (window.__skinCfg || {}).background || "",
      sidecarStatus: await S.sidecarStatus(),
      previewShown: preview.style.display !== "none",
      previewSrc: preview.getAttribute("src") || "",
      hint: (document.getElementById("sBgHint") || {}).textContent || "",
      bg, layerUrl: bg.active,
      hasBackgroundClass: bg.has,
      previewNull: !window.__appearancePreview,
      toast: (document.getElementById("toast") || {}).textContent || "",
      stateAccent: state.settings.accent || "",
      accentSkin: (window.__skinCfg || {}).accent || "",
      serverSettingsBg: srv.background || "",
      serverAccent: srv.accent || "",
    });
  })()`));

  // ---- 阶段 5：清除先预览（视觉立即去掉；sidecar/settings 不动） ----
  const clearPreview = JSON.parse(await evaluate(`(async () => {
    const S = window.__smokeSettings, sleep = S.sleep;
    await S.open();
    document.getElementById("btnBgImageReset").click();
    await sleep(400);
    const preview = document.getElementById("sBgImage");
    const bg = S.bgState();
    return JSON.stringify({
      stateBg: state.settings.background || "",
      sidecarStatus: await S.sidecarStatus(),
      previewClear: !!(window.__appearancePreview && window.__appearancePreview.backgroundCleared),
      cfgBg: (window.__skinCfg || {}).background || "",
      previewHidden: preview.style.display === "none",
      previewSrc: preview.getAttribute("src") || "",
      hint: (document.getElementById("sBgHint") || {}).textContent || "",
      bg, layerUrl: bg.active,
      hasBackgroundClass: bg.has,
    });
  })()`));

  // ---- 阶段 6：点关闭按钮 ×（未保存）→ 已保存背景回来、sidecar 仍 200 ----
  const clearCancel = JSON.parse(await evaluate(`(async () => {
    const S = window.__smokeSettings, sleep = S.sleep;
    const closeBtn = document.querySelector("#settingsMask [data-close]");
    if (closeBtn) closeBtn.click();
    await sleep(400);
    const preview = document.getElementById("sBgImage");
    const bg = S.bgState();
    return JSON.stringify({
      open: document.getElementById("settingsMask").style.display !== "none",
      previewNull: !window.__appearancePreview,
      stateBg: state.settings.background || "",
      cfgBg: (window.__skinCfg || {}).background || "",
      previewShown: preview.style.display !== "none",
      previewSrc: preview.getAttribute("src") || "",
      hint: (document.getElementById("sBgHint") || {}).textContent || "",
      bg, layerUrl: bg.active,
      hasBackgroundClass: bg.has,
      sidecarStatus: await S.sidecarStatus(),
    });
  })()`));

  // ---- 阶段 7：重开 → 清除 → 保存 → sidecar 清空、settings 清空、提示回主题渐变 ----
  const cleared = JSON.parse(await evaluate(`(async () => {
    const S = window.__smokeSettings, sleep = S.sleep;
    await S.open();
    document.getElementById("btnBgImageReset").click();
    await sleep(400);
    document.getElementById("sSave").click();
    for (let i = 0; i < 80 && (document.getElementById("settingsMask").style.display !== "none"
        || (state.settings.background || "")); i++) await sleep(100);
    await sleep(1300);
    const preview = document.getElementById("sBgImage");
    const bg = S.bgState();
    const srv = await S.serverSettings();
    return JSON.stringify({
      open: document.getElementById("settingsMask").style.display !== "none",
      rev: state.settings.background || "",
      stateBg: state.settings.background || "",
      cfgBg: (window.__skinCfg || {}).background || "",
      sidecarStatus: await S.sidecarStatus(),
      previewHidden: preview.style.display === "none",
      previewSrc: preview.getAttribute("src") || "",
      hint: (document.getElementById("sBgHint") || {}).textContent || "",
      bg, layerUrl: bg.active,
      hasBackgroundClass: bg.has,
      previewNull: !window.__appearancePreview,
      toast: (document.getElementById("toast") || {}).textContent || "",
      serverSettingsBg: srv.background || "",
    });
  })()`));

  if (args.screenshot) await captureScreenshot(session, args.screenshot, { fullPage: false });
  const out = {
    ok: true, mode: "settings-layout", snapshot: snap, uploadPreview, afterCancel,
    autosave, saved, clearPreview, clearCancel, cleared, errors: clientErrors.slice(0, 12),
  };
  console.log(JSON.stringify(out));
  return 0;
}
