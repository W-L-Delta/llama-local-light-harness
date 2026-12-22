// render-look.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  function defaultAvatarFor(m) {
    // 家族概念已移除：默认头像统一一张
    return "/skins/icons/default.png";
  }
  function currentAvatarUrl(m) { return (m && m.avatar) || defaultAvatarFor(m); }

  // ---- 模型外观（主题色 / 聊天背景）：存在面板 sidecar，/api/state 的 modelLook 里下发 ----
  // 设置里的默认主题色/强调色：模型卡没配时，拾色器要显示这个值（不是假的黑色）
  let defaultLook = { theme: "", accent: "", background: "" };
  async function loadDefaultLook() {
    try {
      const r = await fetch("/api/sessions", { cache: "no-store" });
      if (!r.ok) return;
      const j = await r.json();
      const s = (j && j.data && j.data.settings) || {};
      const next = { theme: s.accent || "", accent: s.accentColor || "", background: s.background || "" };
      if (next.theme !== defaultLook.theme || next.accent !== defaultLook.accent || next.background !== defaultLook.background) {
        defaultLook = next;
        if (promptModel) refreshLook(promptModel);
      }
    } catch (e) { /* 面板刚起时读不到，下一轮再试 */ }
  }
  loadDefaultLook();
  setInterval(loadDefaultLook, 5000);

  function lookOf(role) {
    const map = (state.data && state.data.modelLook) || {};
    return map[String(role || "").toLowerCase()] || {};
  }

  function refreshLook(m) {
    const look = lookOf(m && m.role);
    const bg = $("#sModelBg");
    if (bg) {
      if (look.bg) {
        // 背景通过独立 URL 取（带 rev，可长期缓存），不再把 data URL 塞进 state
        bg.src = "/api/model-background?role=" + encodeURIComponent(String((m && m.role) || ""))
          + "&rev=" + look.bg;
        bg.style.display = "";
      } else {
        bg.removeAttribute("src");
        bg.style.display = "none";
      }
    }
    const bh = $("#bgHint");
    if (bh) bh.textContent = (look.bg || look.background) ? T("已设置自定义背景")
      : (defaultLook.background ? T("跟随设置里的默认背景") : T("不传则只显示默认渐变"));
    // 主题色（全局主色）与强调色（胶囊/按钮）分开显示；
    // 未配置时显示「设置里的默认值」，这样看到的颜色就是实际生效的颜色
    const th = $("#sModelTheme");
    if (th) th.value = look.theme || defaultLook.theme || (window.DEFAULT_THEME || "#ffffff");
    const thh = $("#themeHint");
    if (thh) {
      thh.textContent = look.theme ? T("自定义主题色")
        : (defaultLook.theme ? T("跟随设置里的默认主题色") : T("未设置（默认白）"));
    }
    const ac = $("#sModelAccent");
    if (ac) ac.value = look.accent || look.theme || defaultLook.accent || (window.DEFAULT_ACCENT || "#4d6aff");
    const ah = $("#accentHint2");
    if (ah) ah.textContent = look.accent ? T("自定义强调色")
      : (look.theme ? T("跟随主题色")
        : (defaultLook.accent ? T("跟随设置里的默认强调色") : T("未设置（默认蓝）")));
  }

  async function postLook(url, body) {
    const r = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
    return j.look || {};
  }

  function readBgFile(file) {
    return new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => {
        const img = new Image();
        img.onload = () => {
          // 缩到最宽 1920，JPEG 0.82：sidecar 存的是 data URL，别让它无限膨胀
          const scale = Math.min(1, 1920 / Math.max(1, img.width));
          const c = document.createElement("canvas");
          c.width = Math.round(img.width * scale);
          c.height = Math.round(img.height * scale);
          c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
          resolve(c.toDataURL("image/jpeg", 0.82));
        };
        img.onerror = reject;
        img.src = fr.result;
      };
      fr.onerror = reject;
      fr.readAsDataURL(file);
    });
  }

  function rememberLook(role, look) {
    if (!state.data) state.data = {};
    if (!state.data.modelLook) state.data.modelLook = {};
    const key = String(role || "").toLowerCase();
    // 主题色 / 强调色 / 背景 三者任意一个都算「有外观」；
    // 只写 theme 时（模型外观卡的主题色）不能当成"已清除"，否则拾色器会立刻弹回黑色。
    if (look && (look.theme || look.accent || look.background || look.bg)) {
      state.data.modelLook[key] = look;
    } else {
      delete state.data.modelLook[key];
    }
    refreshLook(promptModel);
  }

  function readAvatarFile(file) {
    return new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => {
        const img = new Image();
        img.onload = () => {
          const s = Math.min(img.width, img.height);
          const c = document.createElement("canvas");
          c.width = c.height = 128;
          const ctx = c.getContext("2d");
          ctx.drawImage(img, (img.width - s) / 2, (img.height - s) / 2, s, s, 0, 0, 128, 128);
          resolve(c.toDataURL("image/jpeg", 0.85));
        };
        img.onerror = reject;
        img.src = fr.result;
      };
      fr.onerror = reject;
      fr.readAsDataURL(file);
    });
  }

  async function postAvatar(avatar) {
    if (!promptModel) return;
    const r = await fetch("/api/model-avatar", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ role: promptModel.role, avatar }),
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
    promptModel.avatar = j.avatar || "";
    $("#sModelAvatar").src = currentAvatarUrl(promptModel);
    $("#avatarHint").textContent = promptModel.avatar ? T("已保存自定义头像") : T("已恢复默认图标");
  }

  $("#btnAvatarUpload").onclick = () => $("#avatarFile").click();
  $("#avatarFile").addEventListener("change", async () => {
    const file = $("#avatarFile").files && $("#avatarFile").files[0];
    if (!file) return;
    try {
      await postAvatar(await readAvatarFile(file));
    } catch (e) {
      $("#avatarHint").textContent = T("上传失败：{msg}", { msg: e.message });
    }
    $("#avatarFile").value = "";
  });
  $("#btnAvatarReset").onclick = async () => {
    try { await postAvatar(""); } catch (e) { $("#avatarHint").textContent = T("重置失败：{msg}", { msg: e.message }); }
  };

  // ---- 聊天背景 ----
  const bgUpload = $("#btnBgUpload");
  if (bgUpload) bgUpload.onclick = () => $("#bgFile").click();
  const bgFile = $("#bgFile");
  if (bgFile) bgFile.addEventListener("change", async () => {
    const file = bgFile.files && bgFile.files[0];
    if (!file || !promptModel) return;
    try {
      const dataUrl = await readBgFile(file);
      const look = await postLook("/api/model-background", { role: promptModel.role, background: dataUrl });
      rememberLook(promptModel.role, look);
    } catch (e) {
      $("#bgHint").textContent = T("上传失败：{msg}", { msg: e.message });
    }
    bgFile.value = "";
  });
  const bgReset = $("#btnBgReset");
  if (bgReset) bgReset.onclick = async () => {
    if (!promptModel) return;
    try {
      const look = await postLook("/api/model-background", { role: promptModel.role, clear: true });
      rememberLook(promptModel.role, look);
    } catch (e) {
      $("#bgHint").textContent = T("清除失败：{msg}", { msg: e.message });
    }
  };

  // ---- 模型主题色 ----
  const themeEl = $("#sModelTheme");
  if (themeEl) themeEl.addEventListener("change", async () => {
    if (!promptModel) return;
    try {
      const look = await postLook("/api/model-theme", { role: promptModel.role, theme: themeEl.value });
      rememberLook(promptModel.role, look);
    } catch (e) {
      $("#themeHint").textContent = T("保存失败：{msg}", { msg: e.message });
    }
  });
  const themeReset = $("#btnThemeReset");
  if (themeReset) themeReset.onclick = async () => {
    if (!promptModel) return;
    try {
      const look = await postLook("/api/model-theme", { role: promptModel.role, theme: "" });
      rememberLook(promptModel.role, look);
    } catch (e) {
      $("#themeHint").textContent = T("保存失败：{msg}", { msg: e.message });
    }
  };

  const accentEl = $("#sModelAccent");
  if (accentEl) accentEl.addEventListener("change", async () => {
    if (!promptModel) return;
    try {
      const look = await postLook("/api/model-theme", { role: promptModel.role, accent: accentEl.value });
      rememberLook(promptModel.role, look);
    } catch (e) {
      $("#accentHint2").textContent = T("保存失败：{msg}", { msg: e.message });
    }
  });
  const accentReset = $("#btnAccentReset");
  if (accentReset) accentReset.onclick = async () => {
    if (!promptModel) return;
    try {
      const look = await postLook("/api/model-theme", { role: promptModel.role, accent: "" });
      rememberLook(promptModel.role, look);
    } catch (e) {
      $("#accentHint2").textContent = T("保存失败：{msg}", { msg: e.message });
    }
  };
