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
  await cdp.send("Emulation.setDeviceMetricsOverride", {
    width: 1600, height: 1000, deviceScaleFactor: 1, mobile: false,
  }, sessionId);
  if (!(await waitFor("typeof state !== 'undefined' && !!(state.settings) && typeof fillSettings === 'function' && !!document.getElementById('openSettings')", 30000))) {
    const diag = await evaluate(`JSON.stringify({ state: typeof state, settings: !!(state && state.settings), fillSettings: typeof fillSettings, open: !!document.getElementById("openSettings"), toast: (document.getElementById("toast") || {}).textContent || "", body: document.body.innerText.slice(0, 260) })`);
    throw new Error("设置场景：聊天页没有就绪 " + diag + " errors=" + JSON.stringify(clientErrors.slice(0, 10)));
  }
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
    return JSON.stringify({
      mods, owners,
      gridCols: getComputedStyle(grid).gridTemplateColumns.split(" ").length,
      modalWidth: Math.round(dlg.getBoundingClientRect().width),
      noHorizontalOverflow: dlg.scrollWidth <= dlg.clientWidth + 1,
      initialBg: state.settings.background || "",
      previewHidden: document.getElementById("sBgImage").style.display === "none",
    });
  })()`));
  const upload = JSON.parse(await evaluate(`(async () => {
    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    // 1x1 PNG，足够通过 FileReader → Image → canvas → JPEG data URL → 面板 sidecar 校验。
    const b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
    const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
    const file = new File([bytes], "bg.png", { type: "image/png" });
    const dt = new DataTransfer(); dt.items.add(file);
    const input = document.getElementById("bgImageFile");
    document.getElementById("sUserName").value = "未保存草稿";
    input.files = dt.files;
    input.dispatchEvent(new Event("change", { bubbles: true }));
    for (let i = 0; i < 50 && !(state.settings.background || ""); i++) await sleep(100);
    await sleep(300);
    const preview = document.getElementById("sBgImage");
    const rev = state.settings.background || "";
    const layers = [document.getElementById("bgA"), document.getElementById("bgB")];
    const bgUrl = layers.map((l) => (l && l.style.backgroundImage) || "").join(" ");
    const cfg = window.__skinCfg || {};
    const modelSel = document.getElementById("model");
    let modelId = modelSel ? modelSel.value : "";
    if (!modelId && modelSel) {
      const opt = document.createElement("option");
      opt.value = "qwen"; opt.textContent = "qwen"; modelSel.appendChild(opt); modelSel.value = "qwen"; modelId = "qwen";
    }
    const modelRole = (window.__themeAlias && window.__themeAlias[modelId]) || modelId;
    // 模型卡覆盖：同一切换帧里模型自己的 bg 优先于全局默认（themeCfg 按 role 存，themeAlias 把下拉值映射到 role）。
    window.__themeCfg = {}; window.__themeCfg[modelRole] = { bg: "modelrev" };
    if (typeof window.__themeRefresh === "function") window.__themeRefresh();
    await sleep(120);
    const overrideUrl = layers.map((l) => (l && l.style.backgroundImage) || "").join(" ");
    window.__themeCfg = {};
    if (typeof window.__themeRefresh === "function") window.__themeRefresh();
    await sleep(120);
    const fallbackUrl = layers.map((l) => (l && l.style.backgroundImage) || "").join(" ");
    return JSON.stringify({
      rev, cfgBg: cfg.background || "", previewShown: preview.style.display !== "none",
      previewSrc: preview.getAttribute("src") || "", hint: (document.getElementById("sBgHint") || {}).textContent || "",
      defaultSkinApplied: bgUrl.includes("role=__default__") && bgUrl.includes(rev),
      overrideApplied: overrideUrl.includes("role=" + encodeURIComponent(modelRole)) && overrideUrl.includes("rev=modelrev"),
      overrideUrl, modelRole,
      fallbackRestored: fallbackUrl.includes("role=__default__") && fallbackUrl.includes(rev),
      hasBackgroundClass: !!window.__hasModelBackground,
      draftName: document.getElementById("sUserName").value,
    });
  })()`));
  const cleared = JSON.parse(await evaluate(`(async () => {
    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    document.getElementById("btnBgImageReset").click();
    for (let i = 0; i < 40 && state.settings.background; i++) await sleep(100);
    await sleep(180);
    const layers = [document.getElementById("bgA"), document.getElementById("bgB")];
    return JSON.stringify({ rev: state.settings.background || "", cfgBg: (window.__skinCfg || {}).background || "",
      previewHidden: document.getElementById("sBgImage").style.display === "none",
      hint: (document.getElementById("sBgHint") || {}).textContent || "",
      layerUrl: layers.map((l) => (l && l.style.backgroundImage) || "").join(" "),
      hasBackgroundClass: !!window.__hasModelBackground,
      draftName: document.getElementById("sUserName").value });
  })()`));
  if (args.screenshot) await captureScreenshot(session, args.screenshot, { fullPage: false });
  const out = { ok: true, mode: "settings-layout", snapshot: snap, upload, cleared, errors: clientErrors.slice(0, 12) };
  console.log(JSON.stringify(out));
  return 0;
}
