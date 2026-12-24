(function () {
// tools-policy.js —— 工具策略与权限（分级 / 风险 / 信任等级 / 会话权限菜单）
// 说明：与同目录模块共享全局作用域（classic script）。
//       必须在 tools.js 之前加载（加载顺序见 main.js 的 import 图；新增模块要同步进安装/更新清单）。

  // ---------------- 工具（照 DSH 分级） ----------------
  let toolCfg = { level: "off", tools: [], workspace: "", max_rounds: 50 };
  let connecting = false;
  async function loadTools() {
    try { toolCfg = await apiGet("/api/tools"); } catch (e) {}
  }
  function toolMeta(name) { return (toolCfg.tools || []).find((t) => t.name === name); }

  // 只有这些工具会碰文件系统；它们才可能触发「工作区外」询问

  // 路径比较统一用 /；Windows 不分大小写，Linux 分
  const IS_WINDOWS = /Windows/i.test(navigator.userAgent || "");
  function normPath(p) {
    let s = String(p || "").replace(/\\/g, "/");
    if (IS_WINDOWS) s = s.toLowerCase();
    return s.replace(/\/+$/, "");
  }

  // 相对路径按 workspace 拼成绝对路径后再折叠 . / ..（浏览器里没有 realpath，
  // 词法折叠就是等价能力）；绝对路径只折叠自身。不做这一步的话
  // `../../Windows/System32/x` 会被当成「相对路径 = 工作区内」，越界写风险被算成 mid。
  function resolveAgainstWorkspace(root, p) {
    const raw = String(p || "").replace(/\\/g, "/");
    // 绝对路径判定要和后端同平台语义：盘符只在 Windows 算绝对路径，
    // Linux 上 "C:/x" 是普通相对路径（Path("C:/x").is_absolute() == false）。
    const isAbs = /^\//.test(raw) || (IS_WINDOWS && /^[a-zA-Z]:\//.test(raw));
    let s = isAbs ? raw : (String(root || "").replace(/\/+$/, "") + "/" + raw);
    let prefix = "";
    if (/^[a-zA-Z]:/.test(s)) {
      prefix = s.slice(0, 2);
      s = s.slice(2);
    } else if (s.startsWith("//")) {
      prefix = "//";
      s = s.slice(2);
    } else if (s.startsWith("/")) {
      prefix = "/";
      s = s.slice(1);
    }
    const parts = [];
    for (const seg of s.split("/")) {
      if (!seg || seg === ".") continue;
      if (seg === "..") { parts.pop(); continue; }
      parts.push(seg);
    }
    let out;
    if (prefix === "//") out = "//" + parts.join("/");
    else if (prefix === "/") out = "/" + parts.join("/");
    else if (prefix) out = prefix + "/" + parts.join("/");   // Windows 盘符：d:/a/b
    else out = parts.join("/");
    if (IS_WINDOWS) out = out.toLowerCase();
    return out.replace(/\/+$/, "");
  }

  // 当前会话的工具沙箱根：工作区文件夹优先，没设才回落到控制台的默认值
  function sandboxRoot() {
    const f = ((ws() && ws().folder) || "").trim();
    return f || (toolCfg.workspace || "");
  }

  function outsideWorkspace(p) {
    if (!p) return false;
    const raw = String(p);
    const base = sandboxRoot();
    if (!base) return true;
    const root = normPath(base);
    if (!root) return false;   // 沙箱根就是 "/"：所有绝对路径都在内
    // 相对路径先按工作区解析，绝对路径原样折叠：两边都在同一口径上再判前缀
    const t = resolveAgainstWorkspace(root, raw);
    return !(t === root || t.indexOf(root + "/") === 0);
  }

  // ---------------- 信任等级：问不问 / 每个工具每轮能用几次 ----------------
  // 工具分类只有一份：/api/tools 的 catalog 带 kind，这里不再自己维护映射
  // （两份映射漂移过，前端与后端对同一个工具判成不同类别）。
  const KIND_LABEL = { read: "读取", write: "写入", delete: "删除", move: "移动", exec: "执行命令", background: "后台任务", web: "联网", http: "HTTP 请求", ask: "向操作者提问", other: "其它" };
  const KIND_RISK = { read: "low", write: "mid", delete: "high", move: "high", exec: "high", background: "high", web: "mid", http: "high", ask: "low", other: "mid" };
  const RISK_LABEL = { high: "高危", mid: "中等风险", low: "低风险" };
  const TRUST_LABEL = { conservative: "保守", standard: "标准", lenient: "宽松", custom: "自定义" };
  // never = C 方案（既定）：工作区内写/删/shell 都不弹窗；只有越界路径与超限仍会问。
  const ASK_LABEL = { always: "每次都问", kind: "同类问一次", risk: "只问高危",
                      never: "从不询问（越界/超限仍问）" };

  function trustPolicy() {
    const c = cardOf(modelId) || {};
    return {
      level: c.trust || "standard",
      ask: c.trust_ask || "kind",
      limits: c.trust_limits || {},
    };
  }

  function toolKind(name) {
    const meta = toolMeta(name);
    return (meta && meta.kind) || "other";   // 唯一来源：后端 catalog 的 kind
  }

  function riskOf(name, args) {
    const kind = toolKind(name);
    const a = args || {};
    if (kind === "write" && outsideWorkspace(a.path || a.file || a.dir || a.rel)) return "high";
    return KIND_RISK[kind] || "mid";
  }

  // ---------------- 审批状态（v0.2.5：判定在后端） ----------------
  // 前端只显示「本会话始终允许了哪些工具」，要不要问人、票据怎么签都由
  // 服务端 agent loop/ctl 走 approval.check/request 决定（见 panel/core/approval.py）；
  // 前端现役接口是 /api/tools/approval 与 /api/tools/confirm/{decide,grant,revoke}。
  let approvalState = { conv: "", grants: [], asked: [] };

  async function loadApproval(convId) {
    const id = String(convId || (conv() && conv().id) || "");
    if (!id) {
      approvalState = { conv: "", grants: [], asked: [] };
      return approvalState;
    }
    let got;
    try {
      got = await apiGet("/api/tools/approval?conv=" + encodeURIComponent(id));
    } catch (e) {
      return approvalState;   // 网络抖动就沿用上一次，不打断对话
    }
    // 回包可能晚于切会话：只接受仍属于当前会话的一份，别把旧会话的批准显示到新会话。
    if (String((conv() && conv().id) || "") !== id) return approvalState;
    approvalState = Object.assign({}, got || {}, { conv: id });
    // 老版本把「本会话不再询问」存在会话快照里：一次性搬到后端，然后清掉本地字段
    const c = conv();
    const legacy = (c && c.autoApprove) || [];
    if (c && c.id === id && !(approvalState.grants || []).length && legacy.length) {
      for (const name of legacy) {
        try { await apiPost("/api/tools/confirm/grant", { conv: id, name }); } catch (e) {}
      }
      c.autoApprove = [];
      save();
      try {
        const again = await apiGet("/api/tools/approval?conv=" + encodeURIComponent(id));
        if (String((conv() && conv().id) || "") === id) {
          approvalState = Object.assign({}, again || {}, { conv: id });
        }
      } catch (e) {}
    }
    return approvalState;
  }

  // 自动批准只属于它被加载时的那个会话：回包未到 / 切走后不显示上一会话的批准。
  function approvalGrants() {
    const cur = String((conv() && conv().id) || "");
    if (approvalState.conv && cur && String(approvalState.conv) !== cur) return [];
    return (approvalState.grants || []).slice();
  }

  // 切会话 / 新建会话 / 切工作区 / renderAll 后：重拉当前会话的自动批准并刷新 🔒 气泡/菜单。
  async function refreshApproval() {
    await loadApproval();
    updatePermChip();
  }

  const PERM_RANK = { off: 0, read: 1, write: 2, full: 3 };
  const PERM_LABEL = { off: "关闭", read: "只读", write: "可写", full: "完全" };
  const PERM_DESC = {
    off: "模型收不到任何工具",
    read: "列目录 / 读文件 / 搜索",
    write: "再加写文件、改文件、删除（限工作区）",
    full: "再加执行命令，可访问工作区外",
  };
  function permText(p) {
    if (p === "off") return I18N.t("权限关闭");
    return I18N.t(PERM_LABEL[p] || "关闭");
  }
  function permDesc(p) { return I18N.t(PERM_DESC[p] || ""); }

  function convPerm() {
    const c = conv();
    return (c && c.perm) || toolCfg.level || "off";
  }

  // 每张卡自己的策略：工具上限 / 联网（来自 /api/state 的 models[role]）
  function cardOf(alias) {
    return (modelCatalog || []).find((c) => c.id === alias) || null;
  }
  function cardCeiling() {
    const c = cardOf(modelId);
    // 卡上没写 tools_level 时用默认工具权限兜底（全局上限已删除，不再有第二道上限）
    return (c && c.tools_level) || toolCfg.level || "off";
  }
  // 会话里选得再高，也不能越过这张卡的上限
  function effectivePermCeiling() {
    return cardCeiling();
  }
  function effectivePerm() {
    const mine = convPerm();
    const ceil = effectivePermCeiling();
    return (PERM_RANK[mine] <= PERM_RANK[ceil]) ? mine : ceil;
  }

  // 工具描述的语言：目录只有服务端那一份（catalog 同时给 desc 与 desc_en），
  // 这里按界面语言挑一个——以前固定发中文，英文界面的模型收到的是中文描述。
  function toolDesc(t) {
    const lang = (window.I18N && typeof window.I18N.getLang === "function")
      ? String(window.I18N.getLang() || "").toLowerCase() : "";
    if (lang.startsWith("en") && t.desc_en) return t.desc_en;
    return t.desc;
  }

  function permTools() {
    const perm = effectivePerm();
    if (perm === "off") return null;
    const card = cardOf(modelId) || {};
    const tierFilter = Array.isArray(card.tools_allowed);
    const allowed = new Set(card.tools_allowed || []);
    const list = (toolCfg.tools || []).filter((t) => {
      if (PERM_RANK[t.level] > PERM_RANK[perm]) return false;
      if (tierFilter && !allowed.has(t.name)) return false;
      return true;
    });
    if (!list.length) return null;
    return list.map((t) => ({
      type: "function",
      function: { name: t.name, description: toolDesc(t), parameters: t.parameters || { type: "object", properties: {} } },
    }));
  }

  function updatePermChip() {
    const btn = $("btnPerm");
    if (!btn) return;
    if (!state || !ws()) return;   // 会话还没加载完时别让这里把整页渲染打断
    const perm = effectivePerm();
    const raw = convPerm();
    // 按钮文案/标题都是动态的（权限 + 信任 + 自动批准）：apply 不覆盖，语言切换由 renderAll 重写
    btn.setAttribute("data-i18n-dynamic", "1");
    btn.textContent = "🔒 " + permText(perm);
    btn.classList.toggle("on", perm !== "off");
    btn.classList.toggle("warn", perm === "full");
    const auto = approvalGrants();
    const pol = trustPolicy();
    const clamp = PERM_RANK[raw] > PERM_RANK[perm]
      ? I18N.t("（这张卡上限 {perm}，已按上限收着）", { perm: permText(cardCeiling()) }) : "";
    btn.title = I18N.t("本会话的工具权限：{perm}", { perm: permText(perm) }) + clamp +
      I18N.t(" · 信任等级：{trust}（{ask}）",
             { trust: I18N.t(TRUST_LABEL[pol.level] || pol.level),
               ask: I18N.t(ASK_LABEL[pol.ask] || pol.ask) }) +
      (auto.length ? I18N.t(" · 自动批准：{list}", { list: auto.join(" / ") }) : "") + I18N.t("（点击修改）");
  }

  function closePermMenu() {
    const m = $("permMenu");
    if (!m || m.style.display === "none") return;
    const hadFocus = m.contains(document.activeElement);
    m.style.display = "none";
    if (hadFocus) { const btn = $("btnPerm"); if (btn) btn.focus(); }   // 焦点还给触发按钮
  }

  // 菜单项是 div：键盘需要 Tab 到、Enter/Space 触发。
  // bindActivate 在 core.js 里；单测沙箱只加载本文件时回退成纯点击绑定。
  function itemActivate(el, fn) {
    if (typeof bindActivate === "function") bindActivate(el, fn);
    else el.addEventListener("click", fn);
  }

  function openPermMenu() {
    const menu = $("permMenu");
    const btn = $("btnPerm");
    menu.innerHTML = "";
    menu.setAttribute("role", "menu");
    menu.setAttribute("aria-label", I18N.t("本会话的工具权限"));
    // 旧 WebKit 兼容：不用空值合并运算符，显式判 undefined
    const effRank = PERM_RANK[effectivePermCeiling()];
    const ceilingRank = effRank === undefined ? 3 : effRank;
    let blockedAny = false;
    ["off", "read", "write", "full"].forEach((id) => {
      // 被模型卡上限挡掉的档位也要显示（灰掉），否则以为菜单少了东西
      const blocked = PERM_RANK[id] > ceilingRank;
      if (blocked) blockedAny = true;
      const it = document.createElement("div");
      it.className = "it" + (convPerm() === id ? " sel" : "") + (blocked ? " disabled" : "");
      it.innerHTML = "<div>" + permText(id) + "</div><small></small>";
      it.querySelector("small").textContent = permDesc(id);
      it.setAttribute("role", "menuitem");
      it.setAttribute("aria-label", permText(id) + " " + permDesc(id));
      if (blocked) {
        it.setAttribute("tabindex", "-1");
        it.setAttribute("aria-disabled", "true");
      } else {
        it.setAttribute("tabindex", "0");
      }
      itemActivate(it, async () => {
        if (blocked) return;
        closePermMenu();
        if (id === "full") {
          const ok = await dialog({
            title: I18N.t("开启「完全访问」？"),
            body: '<div style="font-size:12.5px;line-height:1.8">' +
                  I18N.t("这个会话里的模型将可以：") + "<br>" +
                  I18N.t("· 执行任意 PowerShell 命令") + "<br>" +
                  I18N.t("· 读写工作区之外的文件") + "<br><br>" +
                  '<span style="color:var(--amber)">' + I18N.t("只在你自己盯着的时候用，跑完建议调回「只读」。") + '</span></div>',
            ok: I18N.t("我明白，开启"), cancel: I18N.t("取消"), danger: true,
          });
          if (!ok) return;
        }
        const c = conv();
        const cid = c && c.id;
        if (!cid) return;
        let applied = id;
        // 权限是服务端权威：先经受校验接口落盘成功，再改本地状态；失败保持原档位
        try {
          const r = await apiPost("/api/session/perm", { conv: cid, perm: id });
          applied = (r && r.perm) || id;
        } catch (e) {
          toast(I18N.t("保存失败：{msg}", { msg: e && e.message ? e.message : String(e) }));
          updatePermChip();
          return;
        }
        c.perm = applied;
        // 换权限档位就作废本会话的「始终允许」——旧档位批过的工具不能顺延到更高权限
        try { await apiPost("/api/tools/confirm/revoke", { conv: cid }); } catch (e) {}
        c.autoApprove = [];
        save();
        await loadApproval(cid);
        updatePermChip();
        toast(I18N.t("本会话权限：{perm}", { perm: permText(applied) }));
      });
      menu.appendChild(it);
    });
    if (blockedAny) {
      const tip = document.createElement("div");
      tip.className = "it disabled";
      tip.style.cursor = "default";
      tip.setAttribute("tabindex", "-1");
      tip.setAttribute("aria-disabled", "true");
      // 被这张卡上限挡住的档位：明确告知操作者去控制台哪一项改
      tip.textContent = I18N.t("这张卡上限：{perm}（在控制台「模型权限」里改）",
        { perm: permText(cardCeiling()) });
      menu.appendChild(tip);
    }
    const auto = approvalGrants();
    if (auto.length) {
      const sep = document.createElement("div");
      sep.style.cssText = "border-top:1px solid var(--line2);margin:6px 2px";
      menu.appendChild(sep);
      const clr = document.createElement("div");
      clr.className = "it";
      clr.innerHTML = "<div>" + I18N.t("清除自动批准") + "</div><small></small>";
      clr.querySelector("small").textContent = I18N.t("当前：{list}", { list: auto.join(" / ") });
      clr.setAttribute("role", "menuitem");
      clr.setAttribute("tabindex", "0");
      itemActivate(clr, async () => {
        try { await apiPost("/api/tools/confirm/revoke", { conv: conv().id }); } catch (e) {}
        conv().autoApprove = [];
        save();
        await loadApproval(conv().id);
        updatePermChip();
        closePermMenu();
        toast(I18N.t("已清除本会话的自动批准"));
      });
      menu.appendChild(clr);
    }

    const r = btn.getBoundingClientRect();
    menu.style.display = "block";
    const mw = menu.offsetWidth, mh = menu.offsetHeight;
    menu.style.left = Math.max(8, Math.min(r.left, window.innerWidth - mw - 8)) + "px";
    // 权限入口在输入区底栏：优先在按钮上方展开；空间不够再夹回视口。
    const above = r.top - mh - 8;
    const top = above >= 8 ? above : Math.min(window.innerHeight - mh - 8, r.bottom + 8);
    menu.style.top = Math.max(8, top) + "px";
    // 打开后焦点交给第一个可用档位：键盘不用再 Tab 一圈才能进菜单
    const first = menu.querySelector('.it[tabindex="0"]');
    if (first) first.focus();
  }

  document.addEventListener("click", (e) => {
    const menu = $("permMenu");
    if (!menu || menu.style.display === "none") return;
    if (menu.contains(e.target) || e.target.id === "btnPerm") return;
    closePermMenu();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closePermMenu(); });

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.loadTools = loadTools;
  window.toolMeta = toolMeta;
  window.normPath = normPath;
  window.sandboxRoot = sandboxRoot;
  window.outsideWorkspace = outsideWorkspace;
  window.trustPolicy = trustPolicy;
  window.toolKind = toolKind;
  window.riskOf = riskOf;
  window.approvalGrants = approvalGrants;
  window.loadApproval = loadApproval;
  window.refreshApproval = refreshApproval;
  window.permText = permText;
  window.permDesc = permDesc;
  window.convPerm = convPerm;
  window.cardOf = cardOf;
  window.cardCeiling = cardCeiling;
  window.effectivePerm = effectivePerm;
  window.permTools = permTools;
  window.updatePermChip = updatePermChip;
  window.closePermMenu = closePermMenu;
  window.openPermMenu = openPermMenu;
  window.IS_WINDOWS = IS_WINDOWS;
  window.KIND_LABEL = KIND_LABEL;
  window.KIND_RISK = KIND_RISK;
  window.RISK_LABEL = RISK_LABEL;
  window.TRUST_LABEL = TRUST_LABEL;
  window.ASK_LABEL = ASK_LABEL;
  window.PERM_RANK = PERM_RANK;
  window.PERM_LABEL = PERM_LABEL;
  window.PERM_DESC = PERM_DESC;
  // 可变量用访问器导出：别的文件赋值也能落到本文件的闭包里
  Object.defineProperty(window, "toolCfg", {
    get: () => toolCfg, set: (v) => { toolCfg = v; }, configurable: true,
  });
  Object.defineProperty(window, "connecting", {
    get: () => connecting, set: (v) => { connecting = v; }, configurable: true,
  });
})();
