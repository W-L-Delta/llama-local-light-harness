// render-card.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 新建模型卡 ----------------
  async function newModelCard() {
    let files = [];
    try {
      const r = await fetch("/api/models/scan", { cache: "no-store" });
      const j = await r.json();
      if (r.ok) files = j.files || [];
    } catch (e) {}
    const models = files.filter((f) => !f.mmproj && !f.mtp && !f.engram && f.split_primary !== false);
    const baseFiles = files.slice();
    let scanFiles = baseFiles.slice();
    let mmprojs = scanFiles.filter((f) => f.mmproj);
    let externalEngrams = scanFiles.filter((f) => f.engram && !f.split_no);
    let mtps = scanFiles.filter((f) => f.mtp);

    // 与后端一致的「名字+版本」规范化，用于自动配对投影
    const nrm = (t) => String(t || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
    const baseName = (name) => String(name || "").replace(/\.gguf$/i, "")
      .replace(/-\d{5}-of-\d{5}$/i, "")
      .replace(/[._-]?(I?Q\d[\w]*|F16|F32|BF16|F8|MXFP4)$/i, "");
    // 投影名里的模型身份（去掉 mmproj/量化/扩展名后剩余的部分）；
    // 通用投影（mmproj-F16.gguf）这项为空：名字不参与匹配；保存/自动配对时由后端
    // 读取 GGUF 校验维度并与名字不匹配等情况一起只给出警告
    const mmIdentity = (name) => nrm(String(name || "").replace(/\.gguf$/i, "")
      .replace(/-\d{5}-of-\d{5}$/i, "")
      .replace(/mmproj|projector/gi, "")
      .replace(/[._-]?(I?Q\d[\w]*|F16|F32|BF16|F8|MXFP4)$/i, ""));
    const mmMatches = (modelFile, mmFile) => {
      const b = nrm(baseName(modelFile));
      const m = mmIdentity(mmFile);
      if (!b) return false;
      if (!m) return true;                 // 通用投影：名字放行，交给 GGUF 维度校验
      return m.indexOf(b) >= 0 || b.indexOf(m) >= 0;
    };

    const mask = document.createElement("div");
    mask.className = "mcard-mask";
    mask.setAttribute("role", "dialog");
    mask.setAttribute("aria-modal", "true");
    mask.setAttribute("aria-labelledby", "nmTitle");
    const modelOpts = models.map((f) => `<option value="${esc(f.rel)}">${esc(f.name)} · ${(f.size / 1024 ** 3).toFixed(2)} GB</option>`).join("");
    const mmOpts = ['<option value="">' + esc(T("不使用视觉投影")) + "</option>"]
      .concat(mmprojs.map((f) => `<option value="${esc(f.rel)}">${esc(f.name)}</option>`)).join("");
    mask.innerHTML = `
      <div class="mcard-dlg">
        <div class="mcard-title" id="nmTitle">${esc(T("新建模型卡"))}</div>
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
              ${modelOpts || '<option value="">' + esc(T("（下拉为空时直接手填下面的路径）")) + "</option>"}
            </select>
          </label>
          <label>${esc(T("或手动填路径（相对仓库根，或绝对路径）"))}
            <div style="display:flex;gap:8px;margin-top:3px">
              <input id="nmPath" type="text" style="flex:1;min-width:0;margin-top:0" placeholder="C:\\Temp\\Qwen4-35B-A3B\\xxx-00001-of-00002.gguf">
              <button class="btn ghost" id="nmBrowse" type="button">${esc(T("浏览…"))}</button>
            </div>
          </label>
          <div class="hint" style="margin:-4px 0 2px">${esc(T("支持绝对路径；文件放在 models 目录之外也可以"))}</div>
          <label>${esc(T("视觉投影（自动匹配；可手动改，校验不通过只警告）"))}
            <div style="display:flex;gap:8px;margin-top:3px">
              <select id="nmMmproj" style="flex:1;min-width:0;margin-top:0">${mmOpts}</select>
              <button class="btn ghost" id="nmMmBrowse" type="button">${esc(T("浏览…"))}</button>
            </div>
          </label>
          <div class="hint" id="nmMmHint" style="margin:-4px 0 2px"></div>
          <label>${esc(T("Engram 表（自动发现；不需要外置表时留空）"))}
            <div style="display:flex;gap:8px;margin-top:3px">
              <select id="nmEngram" style="flex:1;min-width:0;margin-top:0"></select>
              <button class="btn ghost" id="nmEngramBrowse" type="button">${esc(T("浏览…"))}</button>
            </div>
          </label>
          <div class="hint" id="nmEngramHint" style="margin:-4px 0 2px"></div>
          <label>${esc(T("草稿头类型"))}
            <select id="nmDraftType">
              <option value="mtp">${esc(T("MTP"))}</option>
              <option value="dspark">${esc(T("DSpark"))}</option>
              <option value="eagle3">${esc(T("Eagle3"))}</option>
            </select>
          </label>
          <label>${esc(T("草稿头文件（可选；Eagle3 / DSpark 需选）"))}
            <div style="display:flex;gap:8px;margin-top:3px">
              <select id="nmMtp" style="flex:1;min-width:0;margin-top:0"></select>
              <button class="btn ghost" id="nmMtpBrowse" type="button">${esc(T("浏览…"))}</button>
            </div>
          </label>
          <label style="display:flex;align-items:center;gap:6px;margin-top:2px">
            <input type="checkbox" id="nmMtpOn" style="width:auto;margin:0"> ${esc(T("启用草稿头"))}
          </label>
          <div class="hint" id="nmMtpHint" style="margin:-4px 0 2px"></div>
          <div style="display:flex;gap:10px">
            <label style="flex:1">${esc(T("上下文"))}
              <input id="nmCtx" type="number" value="32768" min="1024" step="1024">
            </label>
            <label style="flex:1">${esc(T("GPU 层数"))}
              <input id="nmNgl" type="number" value="99" min="0" max="256">
            </label>
          </div>
          <label style="display:flex;align-items:center;gap:6px;margin-top:2px">
            <input type="checkbox" id="nmCpuMoe" style="width:auto;margin:0" checked>
            ${esc(T("专家全放内存（MoE；显存不足时推荐）"))}
          </label>
          <label>${esc(T("专家放内存层数（可选；0=全部）"))}
            <input id="nmNCpuMoe" type="number" min="0" max="256" placeholder="0">
          </label>
          <div class="hint" style="margin:-4px 0 2px">${esc(T("MoE 新卡默认把专家放内存；稠密模型自动忽略。与上面的开关二选一"))}</div>
          <label>${esc(T("模型信任等级"))}
            <select id="nmTrust">
              <option value="t1">${esc(T("T1 谨慎"))}</option>
              <option value="t2">${esc(T("T2 基础"))}</option>
              <option value="t3">${esc(T("T3 熟练"))}</option>
              <option value="t4">${esc(T("T4 充裕"))}</option>
              <option value="custom">${esc(T("自定义"))}</option>
            </select>
          </label>
          <div style="display:flex;align-items:center;gap:8px;margin:-4px 0 2px">
            <span class="help-dot" id="nmTrustAuto" role="button" tabindex="0" aria-label="说明" data-i18n-aria-label="说明" aria-expanded="false" title="自动判定">?</span>
            <span class="hint" id="nmTrustHint"></span>
          </div>
          <label>${esc(T("最大工具轮次"))}
            <div style="display:flex;align-items:center;gap:8px">
              <input id="nmMaxRounds" type="number" min="1" max="999" step="1" value="24" style="width:90px;margin-top:0">
              <span class="help-dot" id="nmMaxRoundsHelp" role="button" tabindex="0" aria-label="说明" data-i18n-aria-label="说明" aria-expanded="false" title="自动推荐">?</span>
            </div>
          </label>
          <div id="nmSurfaceBox"><select id="nmToolTier" style="display:none"><option value="tier1">${esc(T("档 1"))}</option><option value="tier2">${esc(T("档 2"))}</option><option value="tier3">${esc(T("档 3"))}</option></select><span id="nmTierHint" style="display:none"></span></div>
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
    const engSel = mask.querySelector("#nmEngram");
    const engHint = mask.querySelector("#nmEngramHint");
    const engBrowse = mask.querySelector("#nmEngramBrowse");
    const mtpSel = mask.querySelector("#nmMtp");
    const mtpOn = mask.querySelector("#nmMtpOn");
    const mtpHint = mask.querySelector("#nmMtpHint");
    const mtpBrowse = mask.querySelector("#nmMtpBrowse");
    const draftTypeSel = mask.querySelector("#nmDraftType");
    const cpuMoeEl = mask.querySelector("#nmCpuMoe");
    const nCpuMoeEl = mask.querySelector("#nmNCpuMoe");
    if (cpuMoeEl && nCpuMoeEl) {
      cpuMoeEl.addEventListener("change", () => {
        if (cpuMoeEl.checked) nCpuMoeEl.value = "";
      });
      nCpuMoeEl.addEventListener("input", () => {
        if (Number(nCpuMoeEl.value) > 0) cpuMoeEl.checked = false;
      });
    }

    // 只替换非法字符，不删除尾随字符（否则刚敲的空格/点会立刻消失）
    const softSlug = (t) => String(t || "").toLowerCase().replace(/[^a-z0-9_]+/g, "_");
    const hardSlug = (t) => softSlug(t).replace(/_+/g, "_").replace(/^_|_$/g, "").slice(0, 32);

    // 手填路径：允许直接粘贴带引号的绝对路径（资源管理器「复制为路径」会带引号）
    const currentModel = () => String(pathInput.value || "").trim()
      .replace(/^["']|["']$/g, "") || fileSel.value || "";
    const dirOf = (p) => {
      const s = String(p || "").trim().replace(/^["']|["']$/g, "");
      const i = Math.max(s.lastIndexOf("\\"), s.lastIndexOf("/"));
      return i >= 0 ? s.slice(0, i) : "";
    };
    // 主模型 / 草稿头 / Engram 的自动配对（去掉量化、分片、UD 和附件前缀后比对）
    const fileBase = (p) => String(p || "").trim().replace(/^["']|["']$/g, "")
      .split(/[\\/]/).pop();
    const stripAttach = (name) => String(name || "").replace(/\.gguf$/i, "")
      .replace(/-\d{5}-of-\d{5}$/i, "")
      .replace(/^engram[-_.]?/i, "")
      .replace(/^(?:mtp|dspark|eagle[-_.]?3)[-_.]?/i, "")
      .replace(/[._-]?(I?Q\d[\w]*|F16|F32|BF16|F8|MXFP4)$/i, "")
      .replace(/[-_.]?UD$/i, "");
    const attachIdentity = (name) => nrm(stripAttach(name));
    const sameAttach = (mainName, attachName) => {
      const a = attachIdentity(mainName), b = attachIdentity(attachName);
      if (!a || !b) return false;
      return a === b || a.indexOf(b) >= 0 || b.indexOf(a) >= 0;
    };
    const dirKey = (p) => dirOf(p).replace(/\\/g, "/").toLowerCase();
    const isAbsPath = (p) => /^([a-zA-Z]:[\\/]|\\\\|\/)/.test(String(p || ""));
    const scanPath = (f, mf) => (isAbsPath(mf) && f.abs) ? f.abs : f.rel;
    const inSameDir = (a, b) => dirKey(a) === dirKey(b);
    const inMainDir = (f, mf) => inSameDir(mf, scanPath(f, mf));
    const embeddedEngramFor = (mf) => {
      const want = fileBase(mf);
      return scanFiles.find((f) => f.engram && f.engram_of && fileBase(f.engram_of) === want
        && inMainDir(f, mf)) || null;
    };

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
      // 优先只配同目录的附件，别选到别的模型目录里的通用投影
      const pool = mmprojs.filter((f) => inMainDir(f, mf));
      const generic = pool.filter((f) => !mmIdentity(f.name));
      const hit = pool.find((f) => mmIdentity(f.name) && mmMatches(mf, f.name))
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
        applyScanFiles(j.files || []);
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
        // 通用投影名字不参与匹配，保存/自动配对时会读 GGUF 校验维度；不匹配只警告。
        mmHint.style.color = "";
        mmHint.textContent = T("通用投影（名字里不含模型信息）：会读取 GGUF 校验维度；不匹配只警告，仍可保存");
        return;
      }
      if (mf && !mmMatches(mf, mmFile || mm)) {
        mmHint.style.color = "var(--amber)";
        mmHint.textContent = T("⚠ 投影与模型名不匹配；仍可保存，运行失败时再换投影");
      } else {
        mmHint.style.color = "var(--green)";
        mmHint.textContent = T("✓ 与模型名匹配");
      }
    };

    // Engram / 草稿头（MTP / DSpark / Eagle3）候选与预填（同目录扫描结果；主模型变化时重新发现）
    let mtpTouched = false;
    // 草稿头类型：默认 mtp；文件名含 dspark / eagle3 的文件（含浏览手动添加的）自动切对应类型。
    const isDsparkName = (name) => /dspark/i.test(String(name || ""));
    const isEagle3Name = (name) => /eagle[-_ ]?3/i.test(String(name || ""));
    const draftTypeFromName = (name) => /dspark/i.test(String(name || "")) ? "dspark" : (isEagle3Name(name) ? "eagle3" : "mtp");
    const draftTypeOf = () => ((draftTypeSel && draftTypeSel.value) || "mtp");
    const syncSelect = (sel) => {
      if (sel && window.TLSelect && typeof window.TLSelect.sync === "function") window.TLSelect.sync(sel);
    };
    const rebuildEngramOptions = () => {
      engSel.innerHTML = ['<option value="">' + esc(T("不使用外置 Engram")) + "</option>"]
        .concat(externalEngrams.map((f) =>
          `<option value="${esc(f.rel)}">${esc(f.name)}</option>`)).join("");
    };
    const rebuildMtpOptions = () => {
      mtpSel.innerHTML = ['<option value="">' + esc(T("不使用草稿头")) + "</option>"]
        .concat(mtps.map((f) =>
          `<option value="${esc(f.rel)}">${esc(f.name)}</option>`)).join("");
    };
    const applyScanFiles = (list) => {
      scanFiles = (list || []).slice();
      mmprojs = scanFiles.filter((f) => f.mmproj);
      externalEngrams = scanFiles.filter((f) => f.engram && !f.split_no);
      mtps = scanFiles.filter((f) => f.mtp);
      rebuildMmOptions();
      rebuildEngramOptions();
      rebuildMtpOptions();
    };
    const syncEngramHint = () => {
      const mf = currentModel();
      const embedded = mf ? embeddedEngramFor(mf) : null;
      // 内置表存在时也允许选择/浏览其他外置表；留空才用内置表，选外置表就替代内置表。
      engSel.disabled = false;
      if (engBrowse) engBrowse.disabled = false;
      if (embedded && engSel.value) {
        engHint.style.color = "var(--green)";
        engHint.textContent = T("外置 Engram 表：{file}（将替换内置表）",
          { file: fileBase(engSel.value) });
      } else if (embedded) {
        engHint.style.color = "var(--green)";
        engHint.textContent = T("内置 Engram 表：{file}（自动随主模型分片加载）",
          { file: embedded.name });
      } else if (engSel.value) {
        engHint.style.color = "";
        engHint.textContent = T("外置 Engram 表：{file}", { file: fileBase(engSel.value) });
      } else {
        engHint.style.color = "";
        engHint.textContent = T("没有发现同目录的 Engram 表");
      }
    };
    const autoPickEngram = () => {
      const mf = currentModel();
      const embedded = mf ? embeddedEngramFor(mf) : null;
      if (embedded) {
        engSel.value = "";
        syncEngramHint();
        return;
      }
      const pool = mf ? externalEngrams.filter((f) => inMainDir(f, mf)) : [];
      const hit = (mf && (pool.find((f) => sameAttach(fileBase(mf), f.name))
        || (pool.length === 1 && !attachIdentity(pool[0].name) ? pool[0] : null))) || null;
      engSel.value = hit ? hit.rel : "";
      syncEngramHint();
    };
    const syncMtpHint = () => {
      const type = draftTypeOf();
      const picked = mtpSel.value;
      if (picked) {
        mtpHint.style.color = "";
        mtpHint.textContent = T("草稿头文件：{file}", { file: fileBase(picked) });
      } else if (type === "dspark" || type === "eagle3") {
        mtpHint.style.color = "var(--amber)";
        mtpHint.textContent = T(type === "eagle3" ? "Eagle3 需要选择草稿头文件" : "DSpark 需要选择草稿头文件");
      } else {
        mtpHint.style.color = "";
        mtpHint.textContent = mtpOn.checked ? T("使用模型内置 MTP 头") : "";
      }
      // MTP 内置头合法 → 无文件也可启用；DSpark / Eagle3 必须有独立草稿头文件才可启用。
      mtpOn.disabled = (type === "dspark" || type === "eagle3") && !picked;
    };
    const autoPickMtp = () => {
      const mf = currentModel();
      const pool = mf ? mtps.filter((f) => inMainDir(f, mf)) : [];
      const hit = (mf && (pool.find((f) => sameAttach(fileBase(mf), f.name))
        || (pool.length === 1 && !attachIdentity(pool[0].name) ? pool[0] : null))) || null;
      mtpSel.value = hit ? hit.rel : "";
      if (!mtpTouched) mtpOn.checked = !!hit;
      // 命中 DSpark / Eagle3 草稿头 → 自动切对应类型；命中 MTP → MTP；没命中保留当前类型选择
      if (hit && draftTypeSel) {
        draftTypeSel.value = hit.eagle3 ? "eagle3" : (hit.dspark ? "dspark" : draftTypeFromName(hit.name));
        syncSelect(draftTypeSel);
      }
      syncSelect(mtpSel);
      syncMtpHint();
    };
    const refreshPicks = () => {
      autoPickMm();
      autoPickEngram();
      autoPickMtp();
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
    fileSel.addEventListener("change", () => {
      pathInput.value = "";
      mtpTouched = false;
      applyScanFiles(baseFiles);
      refreshPicks();
      trustCtl.sync();
    });
    pathInput.addEventListener("change", async () => {
      mtpTouched = false;
      await scanNearPath();
      refreshPicks();
      trustCtl.sync();
    });
    mmSel.addEventListener("change", syncMmHint);
    engSel.addEventListener("change", syncEngramHint);
    mtpSel.addEventListener("change", () => {
      mtpTouched = true;
      mtpOn.checked = !!mtpSel.value;
      // 手动选文件：DSpark / Eagle3 文件名 → 切对应类型；否则按 MTP（清空选择时不动类型）
      if (mtpSel.value && draftTypeSel) {
        const picked = mtps.find((f) => f.rel === mtpSel.value);
        const name = (picked && picked.name) || fileBase(mtpSel.value);
        draftTypeSel.value = picked && picked.eagle3 ? "eagle3" : ((picked && picked.dspark) || isDsparkName(name) ? "dspark" : draftTypeFromName(name));
        syncSelect(draftTypeSel);
      }
      if (draftTypeOf() !== "mtp" && !mtpSel.value) mtpOn.checked = false;
      syncMtpHint();
    });
    mtpOn.addEventListener("change", () => { mtpTouched = true; syncMtpHint(); });
    if (draftTypeSel) {
      draftTypeSel.addEventListener("change", () => {
        // DSpark / Eagle3 且没选文件：不能勾选启用（即使勾着也清掉）；提示给出原因
        if (draftTypeOf() !== "mtp" && !mtpSel.value) mtpOn.checked = false;
        syncMtpHint();
      });
    }
    // 原生文件选择（外壳里走 C# OpenFileDialog，浏览器里走 /api/pick-file）
    const nmBrowse = mask.querySelector("#nmBrowse");
    if (nmBrowse) {
      nmBrowse.onclick = async () => {
        if (typeof window.pickFile !== "function") return;
        const res = await window.pickFile("model", dirOf(currentModel()), T("选择模型文件"));
        if (!res.ok) { if (res.error) toast(res.error, true); return; }
        pathInput.value = res.path;
        mtpTouched = false;
        await scanNearPath();
        refreshPicks();
        trustCtl.sync();
      };
    }
    const nmMmBrowse = mask.querySelector("#nmMmBrowse");
    if (nmMmBrowse) {
      nmMmBrowse.onclick = async () => {
        if (typeof window.pickFile !== "function") return;
        const res = await window.pickFile("mmproj", dirOf(currentModel()), T("选择视觉投影"));
        if (!res.ok) { if (res.error) toast(res.error, true); return; }
        const name = res.path.split(/[\\/]/).pop();
        if (!mmprojs.some((f) => f.rel === res.path)) {
          mmprojs.push({ rel: res.path, name: name });
          rebuildMmOptions();
        }
        mmSel.value = res.path;
        syncMmHint();
      };
    }
    // 新建卡也可以手动补 Engram / 草稿头（仍优先自动发现）
    if (engBrowse) {
      engBrowse.onclick = async () => {
        if (typeof window.pickFile !== "function") return;
        const res = await window.pickFile("engram", dirOf(currentModel()), T("选择 Engram 外置表"));
        if (!res.ok) { if (res.error) toast(res.error, true); return; }
        if (!externalEngrams.some((f) => f.rel === res.path)) {
          externalEngrams.push({ rel: res.path, name: fileBase(res.path) });
          rebuildEngramOptions();
        }
        engSel.value = res.path;
        syncEngramHint();
      };
    }
    if (mtpBrowse) {
      mtpBrowse.onclick = async () => {
        if (typeof window.pickFile !== "function") return;
        const res = await window.pickFile("mtp", dirOf(currentModel()), T("选择草稿头文件"));
        if (!res.ok) { if (res.error) toast(res.error, true); return; }
        const pickedName = fileBase(res.path);
        if (!mtps.some((f) => f.rel === res.path)) {
          mtps.push({ rel: res.path, name: pickedName, dspark: isDsparkName(pickedName), eagle3: isEagle3Name(pickedName) });
          rebuildMtpOptions();
        }
        mtpSel.value = res.path;
        mtpOn.checked = true;
        mtpTouched = true;
        if (draftTypeSel) {
          draftTypeSel.value = draftTypeFromName(pickedName);
          syncSelect(draftTypeSel);
        }
        syncSelect(mtpSel);
        syncMtpHint();
      };
    }

    const trustCtl = initNewCardTrust(mask, currentModel);
    const surfaceCtl = typeof initNewCardSurface === "function" ? initNewCardSurface(mask, trustCtl)
      : { source: () => "", mode: () => "", tier: () => (trustCtl.tierSel ? trustCtl.tierSel.value : trustCtl.autoTier),
          permission: () => "", customTools: () => [], extraCustomTools: () => [], mcpTools: () => "" };

    // Esc 关闭（document 冒泡阶段：自绘下拉的 Esc 已在 capture 阶段 stopPropagation，
    // 不会误关整张弹窗）；关闭时同时撤掉监听。
    const onMaskKey = (e) => {
      if (e.key !== "Escape" || e.isComposing || e.keyCode === 229) return;
      if (mask.parentNode === null) return;
      e.preventDefault();
      close();
    };
    const close = () => {
      document.removeEventListener("keydown", onMaskKey);
      mask.remove();
    };
    document.addEventListener("keydown", onMaskKey);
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
      creating = true;
      if (okBtn) okBtn.disabled = true;
      hint.style.color = "var(--dim)"; hint.textContent = T("创建中…");
      try {
        const nmCpuCount = Number(mask.querySelector("#nmNCpuMoe").value) || 0;
        // DSpark / Eagle3 没选草稿头文件时不能启用（即使复选框还勾着）；MTP 无文件 = 内置头，合法。
        const mtpOnValue = draftTypeSel.value !== "mtp"
          ? (!!mtpSel.value && mtpOn.checked) : mtpOn.checked;
        const r = await fetch("/api/models/new", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key, label, file, mmproj: mmSel.value,
            engram: engSel.value, mtp: mtpSel.value, mtp_on: mtpOnValue,
            draft_type: draftTypeSel.value,
            cpu_moe: nmCpuCount > 0 ? false : (cpuMoeEl ? cpuMoeEl.checked : true),
            n_cpu_moe: nmCpuCount,
            ctx: Number(mask.querySelector("#nmCtx").value) || 32768,
            ngl: Number(mask.querySelector("#nmNgl").value) || 99,
            trust: trustCtl.trustSel.value,
            max_rounds: Number(trustCtl.roundsEl ? trustCtl.roundsEl.value : 24),
            tools_source: surfaceCtl.source(),
            tools_mode: surfaceCtl.mode(),
            tools_tier: surfaceCtl.tier(),
            tools_level: surfaceCtl.permission(),
            tools_custom: surfaceCtl.customTools(),
            tools_custom_extra: surfaceCtl.extraCustomTools(),
            tools_mcp: surfaceCtl.mcpTools() }),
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
    rebuildEngramOptions();
    rebuildMtpOptions();
    refreshPicks();
    trustCtl.sync();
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
