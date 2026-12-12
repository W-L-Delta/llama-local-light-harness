// render-card.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 扫描 models 目录 ----------------
  let scanCache = null;

  async function doScan() {
    const box = $("#scanBox");
    $("#scanHint").textContent = T("扫描中…");
    try {
      const r = await fetch("/api/models/scan", { cache: "no-store" });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      scanCache = j;
      renderScan(j);
      const shown = scanVisible(j.files);
      const un = shown.filter((f) => !f.configured_as).length;
      $("#scanHint").textContent = T("扫描到 {n} 个 gguf，其中 {u} 个未配置", { n: shown.length, u: un });
    } catch (e) {
      $("#scanHint").style.color = "var(--red)";
      $("#scanHint").textContent = T("扫描失败：{msg}", { msg: e.message });
    }
  }

  // 只列主模型：视觉投影 / MTP / Engram 都是附件，不在这里出现（W3-03）
  function scanVisible(files) {
    return (files || []).filter((f) => !f.mmproj && !f.mtp && !f.engram && f.split_primary !== false);
  }

  function renderScan(j) {
    const box = $("#scanBox");
    const slots = (j.slots || []).map((s) => `<option value="${esc(s.role)}">${esc(s.label)}</option>`).join("");
    const files = scanVisible(j.files)
      .slice().sort((a, b) => (a.configured_as ? 1 : 0) - (b.configured_as ? 1 : 0) || b.size - a.size);
    if (!files.length) {
      box.innerHTML = '<div class="hint">' + esc(T("目录里没有 gguf 文件")) + "</div>";
      box.style.display = "";
      return;
    }
    box.innerHTML = files.map((f, i) => {
      const done = !!f.configured_as;
      const tag = `<span class="scan-tag">${esc(f.quant || "?")}</span>`
        + (f.split_total > 1 ? `<span class="scan-tag">${esc(T("分片 {n}/{total}", { n: f.split_no || 1, total: f.split_total }))}</span>` : "");
      const state = done
        ? `<span class="scan-tag ok">${esc(T("已配置 → {label}", { label: f.role_label || f.configured_as }))}</span>`
        : `<select data-slot="${i}">${slots}</select>
           <button class="btn" data-assign="${i}" data-kind="model">${esc(T("写入配置"))}</button>`;
      return `<div class="scan-row">
        <span class="nm" title="${esc(f.rel)}">${esc(f.rel)}</span>
        ${tag}
        <span class="sz">${(f.size / 1024 ** 3).toFixed(2)} GB</span>
        ${state}
      </div>`;
    }).join("");
    box.style.display = "";
    box.querySelectorAll("[data-assign]").forEach((btn) => {
      btn.onclick = async () => {
        const i = Number(btn.getAttribute("data-assign"));
        const f = files[i];
        const sel = box.querySelector('[data-slot="' + i + '"]');
        const role = sel ? sel.value : "";
        const kind = btn.getAttribute("data-kind");
        btn.disabled = true;
        btn.textContent = T("写入中…");
        try {
          const body = { role, rel: f.rel };
          const r = await fetch("/api/models/assign", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          });
          const jr = await r.json();
          if (!r.ok) throw new Error(jr.error || ("HTTP " + r.status));
          scanCache = jr.scan || scanCache;
          renderScan(scanCache);
          $("#scanHint").textContent = T("{name} 已写入配置，重启后生效", { name: f.name });
          refresh();
        } catch (e) {
          btn.disabled = false;
          btn.textContent = T("失败：{msg}", { msg: e.message });
        }
      };
    });
  }

  // 语言切换后：扫描结果还在的话用新语言重画一次
  function rerenderScanIfOpen() {
    if (scanCache && $("#scanBox").style.display !== "none") renderScan(scanCache);
  }

  $("#btnScan").addEventListener("click", doScan);

  // ---------------- 新建模型卡 ----------------
  async function newModelCard() {
    let files = [];
    try {
      const r = await fetch("/api/models/scan", { cache: "no-store" });
      const j = await r.json();
      if (r.ok) files = j.files || [];
    } catch (e) {}
    const models = files.filter((f) => !f.mmproj && !f.mtp && f.split_primary !== false);
    let mmprojs = files.filter((f) => f.mmproj);

    // 与后端一致的「名字+版本」规范化，用于自动配对投影
    const nrm = (t) => String(t || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
    const baseName = (name) => String(name || "").replace(/\.gguf$/i, "")
      .replace(/-\d{5}-of-\d{5}$/i, "")
      .replace(/[._-]?(I?Q\d[\w]*|F16|F32|BF16|F8|MXFP4)$/i, "");
    // 投影名里的模型身份（去掉 mmproj/量化/扩展名后剩余的部分）；
    // 通用投影（mmproj-F16.gguf）这项为空，靠 llama-server 启动时校验维度
    const mmIdentity = (name) => nrm(String(name || "").replace(/\.gguf$/i, "")
      .replace(/-\d{5}-of-\d{5}$/i, "")
      .replace(/mmproj|projector/gi, "")
      .replace(/[._-]?(I?Q\d[\w]*|F16|F32|BF16|F8|MXFP4)$/i, ""));
    const mmMatches = (modelFile, mmFile) => {
      const b = nrm(baseName(modelFile));
      const m = mmIdentity(mmFile);
      if (!b) return false;
      if (!m) return true;                 // 通用投影
      return m.indexOf(b) >= 0 || b.indexOf(m) >= 0;
    };

    const mask = document.createElement("div");
    mask.className = "mcard-mask";
    const modelOpts = models.map((f) => `<option value="${esc(f.rel)}">${esc(f.name)} · ${(f.size / 1024 ** 3).toFixed(2)} GB</option>`).join("");
    const mmOpts = ['<option value="">' + esc(T("不使用视觉投影")) + "</option>"]
      .concat(mmprojs.map((f) => `<option value="${esc(f.rel)}">${esc(f.name)}</option>`)).join("");
    mask.innerHTML = `
      <div class="mcard-dlg">
        <div class="mcard-title">${esc(T("新建模型卡"))}</div>
        <div class="mcard-grid">
          <label>${esc(T("槽位名（自动小写，空格/点/横线/中文会变成下划线）"))}
            <input id="nmKey" type="text" placeholder="${esc(T("例如 qwen3_8b"))}">
          </label>
          <div class="hint" id="nmKeyHint" style="margin:-4px 0 2px"></div>
          <label>${esc(T("显示名（可留空，默认同槽位名）"))}
            <input id="nmLabel" type="text" placeholder="${esc(T("例如 千问3.8"))}">
          </label>
          <label>${esc(T("模型文件"))}
            <select id="nmFile">
              ${modelOpts || '<option value="">' + esc(T("（没扫描到 gguf，请先点「扫描」或手填路径）")) + "</option>"}
            </select>
          </label>
          <label>${esc(T("或手动填路径（相对仓库根，或绝对路径）"))}
            <input id="nmPath" type="text" placeholder="C:\\Temp\\Qwen4-35B-A3B\\xxx-00001-of-00002.gguf">
          </label>
          <div class="hint" style="margin:-4px 0 2px">${esc(T("支持绝对路径；文件放在 models 目录之外也可以"))}</div>
          <label>${esc(T("视觉投影（自动匹配；可手动改，不匹配会警告）"))}
            <select id="nmMmproj">${mmOpts}</select>
          </label>
          <div class="hint" id="nmMmHint" style="margin:-4px 0 2px"></div>
          <div style="display:flex;gap:10px">
            <label style="flex:1">${esc(T("上下文"))}
              <input id="nmCtx" type="number" value="32768" min="1024" step="1024">
            </label>
            <label style="flex:1">${esc(T("GPU 层数"))}
              <input id="nmNgl" type="number" value="99" min="0" max="256">
            </label>
          </div>
          <label>${esc(T("模型信任等级"))}
            <select id="nmTrust">
              <option value="conservative">${esc(T("保守 · 每次必问"))}</option>
              <option value="standard">${esc(T("标准 · 同类问一次"))}</option>
              <option value="lenient">${esc(T("宽松 · 只问高危"))}</option>
              <option value="custom">${esc(T("自定义"))}</option>
            </select>
          </label>
          <div class="hint" id="nmTrustAuto" style="margin:-4px 0 2px"></div>
          <div id="nmTrustCustom" style="display:none;gap:8px;align-items:center">
            <select id="nmTrustAsk" style="flex:1">
              <option value="always">${esc(T("每次都问"))}</option>
              <option value="kind">${esc(T("同类问一次"))}</option>
              <option value="risk">${esc(T("只问高危"))}</option>
              <option value="never">${esc(T("从不询问（仅越界会问）"))}</option>
            </select>

          </div>
          <div class="hint" id="nmTrustHint" style="margin:-4px 0 2px"></div>
        </div>
        <div class="mcard-row">
          <button class="btn ghost" id="nmCancel" type="button">${esc(T("取消"))}</button>
          <button class="btn" id="nmOk" type="button">${esc(T("创建"))}</button>
        </div>
        <div class="hint" id="nmHint" style="margin-top:8px"></div>
      </div>`;
    document.body.appendChild(mask);

    const keyInput = mask.querySelector("#nmKey");
    const labelInput = mask.querySelector("#nmLabel");
    const fileSel = mask.querySelector("#nmFile");
    const pathInput = mask.querySelector("#nmPath");
    const mmSel = mask.querySelector("#nmMmproj");
    const keyHint = mask.querySelector("#nmKeyHint");
    const mmHint = mask.querySelector("#nmMmHint");

    // 只替换非法字符，不删除尾随字符（否则刚敲的空格/点会立刻消失）
    const softSlug = (t) => String(t || "").toLowerCase().replace(/[^a-z0-9_]+/g, "_");
    const hardSlug = (t) => softSlug(t).replace(/_+/g, "_").replace(/^_|_$/g, "").slice(0, 32);

    // 手填路径：允许直接粘贴带引号的绝对路径（资源管理器「复制为路径」会带引号）
    const currentModel = () => String(pathInput.value || "").trim()
      .replace(/^["']|["']$/g, "") || fileSel.value || "";

    const syncKeyHint = () => {
      const v = keyInput.value.trim();
      const ok = /^[a-z0-9_]{2,32}$/.test(v);
      keyHint.style.color = ok ? "" : "var(--amber)";
      keyHint.textContent = ok ? T("将使用槽位名：{name}", { name: v })
        : T("槽位名最终只能用 a-z、0-9、下划线，2-32 字符（首尾下划线会被去掉）");
    };

    const autoPickMm = () => {
      const mf = currentModel();
      if (!mf) return;
      const generic = mmprojs.filter((f) => !mmIdentity(f.name));
      const hit = mmprojs.find((f) => mmIdentity(f.name) && mmMatches(mf, f.name))
        || (generic.length === 1 ? generic[0] : null);
      mmSel.value = hit ? hit.rel : "";
      syncMmHint();
    };

    // 手填绝对路径时，先扫一下模型所在目录，把同目录的 mmproj 也列出来
    // （扫描接口默认只扫 models/ 与已配置模型的目录；新卡还没配置，所以扫不到）
    const rebuildMmOptions = () => {
      mmSel.innerHTML = ['<option value="">' + esc(T("不使用视觉投影")) + "</option>"]
        .concat(mmprojs.map((f) => `<option value="${esc(f.rel)}">${esc(f.name)}</option>`)).join("");
    };
    const scanNearPath = async () => {
      const raw = String(pathInput.value || "").trim().replace(/^["']|["']$/g, "");
      if (!/^([a-zA-Z]:[\\/]|\\\\|\/)/.test(raw)) return;
      const dir = raw.replace(/[\\/][^\\/]*$/, "");
      try {
        const r = await fetch("/api/models/scan?dir=" + encodeURIComponent(dir), { cache: "no-store" });
        if (!r.ok) return;
        const j = await r.json();
        const local = (j.files || []).filter((f) => f.mmproj);
        let added = false;
        local.forEach((f) => {
          if (!mmprojs.some((x) => x.rel === f.rel)) { mmprojs.push(f); added = true; }
        });
        if (added) { rebuildMmOptions(); autoPickMm(); }
      } catch (e) { /* 目录扫不到就保持原样 */ }
    };

    const syncMmHint = () => {
      const mf = currentModel();
      const mm = mmSel.value;
      if (!mm) {
        mmHint.style.color = "";
        mmHint.textContent = T("未选择投影：这个槽位不能开视觉");
        return;
      }
      const mmFile = (mmprojs.find((f) => f.rel === mm) || {}).name || mm;
      if (!mmIdentity(mmFile || mm)) {
        mmHint.style.color = "var(--green)";
        mmHint.textContent = T("通用投影（名字里没有模型信息），加载时由 llama-server 校验维度");
        return;
      }
      if (mf && !mmMatches(mf, mmFile || mm)) {
        mmHint.style.color = "var(--red)";
        mmHint.textContent = T("⚠ 该投影与模型名不匹配，加载很可能失败（确认后仍会写入）");
      } else {
        mmHint.style.color = "var(--green)";
        mmHint.textContent = T("✓ 与模型名匹配");
      }
    };

    keyInput.addEventListener("input", () => {
      const pos = keyInput.selectionStart;
      const v = softSlug(keyInput.value);
      if (v !== keyInput.value) {
        keyInput.value = v;
        try { keyInput.setSelectionRange(pos, pos); } catch (e) {}
      }
      syncKeyHint();
    });
    labelInput.addEventListener("input", () => {
      if (!keyInput.value.trim()) { keyInput.value = softSlug(labelInput.value); syncKeyHint(); }
    });
    fileSel.addEventListener("change", () => { pathInput.value = ""; autoPickMm(); syncTrust(); });
    pathInput.addEventListener("change", async () => {
      await scanNearPath();
      autoPickMm();
      syncTrust();
    });
    mmSel.addEventListener("change", syncMmHint);

    // ---- 信任等级：按模型能力自动填充，改了就警告 ----
    const trustSel = mask.querySelector("#nmTrust");
    const trustAutoEl = mask.querySelector("#nmTrustAuto");
    const trustHint = mask.querySelector("#nmTrustHint");
    const trustCustomEl = mask.querySelector("#nmTrustCustom");
    const trustAskEl = mask.querySelector("#nmTrustAsk");
    let autoTrust = "standard", autoInfo = null, trustTouched = false;

    const syncTrustHint = () => {
      const cur = trustSel.value;
      trustCustomEl.style.display = cur === "custom" ? "flex" : "none";
      if (autoInfo) {
        trustAutoEl.innerHTML = T("自动判定：<b>{label}</b>（{reasons}）", {
          label: esc(autoInfo.label || autoInfo.level),
          reasons: esc((autoInfo.reasons || []).map(trustReasonText).join(" · ")),
        }) + (autoInfo.lenient_ok ? "<br>" + esc(T("这个模型能力足以用「宽松」，但宽松等于基本不设防。")) : "");
      } else {
        trustAutoEl.textContent = "";
      }
      if (cur !== autoTrust) {
        trustHint.style.color = "var(--amber)";
        trustHint.textContent = T("⚠ 已偏离自动判定（{label}）：{desc}", {
          label: (TRUST_META[autoTrust] || {}).label,
          desc: (TRUST_META[cur] || {}).desc,
        });
      } else {
        trustHint.style.color = "";
        trustHint.textContent = "";
      }
    };

    const syncTrust = async () => {
      const f = currentModel();
      if (!f) return;
      try {
        const r = await fetch("/api/trust/suggest?file=" + encodeURIComponent(f), { cache: "no-store" });
        const j = await r.json();
        if (!r.ok) return;
        autoInfo = j;
        autoTrust = j.level;
        if (!trustTouched) trustSel.value = j.level;
        syncTrustHint();
      } catch (e) { /* 判定失败就用默认 */ }
    };

    const confirmNever = () => {
      const line1 = T(
        "要把「询问」改成「从不询问」吗？\n\n"
        + "此后这张卡在下列操作上【不再弹窗】：\n"
        + "  • 执行命令（shell）\n"
        + "  • 删除文件（delete）\n"
        + "  • 写入 / 修改文件（含工作区内）\n\n"
        + "仍然会问的只剩两种：\n"
        + "  • 目标在工作区外（每一次都问）\n"
        + "  • 某个工具超过本轮次数上限（每一次都问）\n\n"
        + "模型可以在无人值守的情况下连续改文件、删文件、执行命令。\n"
        + "审计日志仍会记录，但不会阻止。");
      if (!confirm(line1)) return false;
      return confirm(T("最后确认：确定关闭这张卡的所有审批提示？此选择会写进配置文件。"));
    };
    trustAskEl.addEventListener("change", () => {
      if (trustAskEl.value === "never" && !confirmNever()) trustAskEl.value = "kind";
    });

    trustSel.addEventListener("change", () => {
      const v = trustSel.value;
      if (v !== autoTrust) {
        const wider = (TRUST_RANK[v] || 0) > (TRUST_RANK[autoTrust] || 0) || v === "custom";
        const msg = wider
          ? T("自动判定是「{auto}」，你要改成「{next}」。\n\n{desc}\n\n放宽后模型连续误操作的机会会变大（尤其小模型/工具调用不稳的）。确定改吗？", {
            auto: (TRUST_META[autoTrust] || {}).label,
            next: (TRUST_META[v] || {}).label,
            desc: (TRUST_META[v] || {}).desc,
          })
          : T("自动判定是「{auto}」，收紧成「{next}」：\n\n{desc}\n\n会更频繁打断你。确定改吗？", {
            auto: (TRUST_META[autoTrust] || {}).label,
            next: (TRUST_META[v] || {}).label,
            desc: (TRUST_META[v] || {}).desc,
          });
        if (!confirm(msg)) {
          trustSel.value = autoTrust;
          syncTrustHint();
          return;
        }
      }
      trustTouched = true;
      syncTrustHint();
    });

    const close = () => mask.remove();
    mask.querySelector("#nmCancel").onclick = close;
    mask.addEventListener("mousedown", (e) => { if (e.target === mask) close(); });
    const okBtn = mask.querySelector("#nmOk");
    let creating = false;       // 连点「创建」/连按回车只提交一次
    const submitCreate = async () => {
      if (creating) return;
      const hint = mask.querySelector("#nmHint");
      const key = hardSlug(keyInput.value);
      const label = labelInput.value.trim();
      const file = currentModel();
      if (!/^[a-z0-9_]{2,32}$/.test(key)) { hint.style.color = "var(--red)"; hint.textContent = T("槽位名不合法"); return; }
      if (!file) { hint.style.color = "var(--red)"; hint.textContent = T("请选择或填写模型文件"); return; }
      const mmFile = (mmprojs.find((f) => f.rel === mmSel.value) || {}).name || "";
      if (mmSel.value && !mmMatches(file, mmFile || mmSel.value)) {
        if (!confirm(T("这个视觉投影和模型名对不上，加载大概率会失败。\n确定还要这样配置吗？"))) return;
      }
      creating = true;
      if (okBtn) okBtn.disabled = true;
      hint.style.color = "var(--dim)"; hint.textContent = T("创建中…");
      try {
        const r = await fetch("/api/models/new", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key, label, file, mmproj: mmSel.value,
            ctx: Number(mask.querySelector("#nmCtx").value) || 32768,
            ngl: Number(mask.querySelector("#nmNgl").value) || 99,
            trust: trustSel.value,
            trust_ask: trustAskEl.value }),
        });
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        close();
        setTimeout(() => location.reload(), 400);
      } catch (e) {
        hint.style.color = "var(--red)";
        hint.textContent = T("失败：{msg}", { msg: e.message });
        creating = false;
        if (okBtn) okBtn.disabled = false;
      }
    };
    okBtn.onclick = submitCreate;
    // 输入框里按回车直接创建；输入法（拼音等）选词回车不触发
    mask.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      if (e.isComposing || e.keyCode === 229) return;
      const tag = ((e.target && e.target.tagName) || "").toLowerCase();
      if (tag !== "input") return;
      const type = ((e.target.type || "text") + "").toLowerCase();
      if (type !== "text") return;
      e.preventDefault();
      submitCreate();
    });

    syncKeyHint();
    autoPickMm();
    syncTrust();
  }

  document.addEventListener("click", async (e) => {
    const del = e.target.closest("[data-del]");
    if (!del) return;
    e.preventDefault();
    e.stopPropagation();
    const role = del.getAttribute("data-del");
    if (!confirm(T("删除模型卡「{role}」？\n只删除配置项，不会删模型文件。", { role }))) return;
    try {
      const r = await fetch("/api/models/remove", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key: role }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      setTimeout(() => location.reload(), 300);
    } catch (err) {
      alert(T("删除失败：{msg}", { msg: err.message }));
    }
  });

  $("#btnNewModel").addEventListener("click", newModelCard);
