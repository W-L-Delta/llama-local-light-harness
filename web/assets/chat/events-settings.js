(function () {
// events-settings.js —— 设置弹窗（构造、Esc 关闭、旧路径迁移、保存与重置）
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的 import 图。

  // 设置弹窗
  const setMask = document.createElement("div");
  setMask.className = "dlg-mask";
  setMask.id = "settingsMask";
  setMask.style.display = "none";
  setMask.innerHTML = `<div class="dlg settings-dlg">
    <div class="dlg-h"><span data-i18n="设置">设置</span><span class="spacer"></span><button class="ghost" data-close="1" data-i18n="关闭">关闭</button></div>
    <div class="dlg-b">
      <div class="set-grid">
        <section class="set-mod" id="setPersonal">
          <h3 class="set-mod-title" data-i18n="个性化">个性化</h3>
          <div class="fld"><label data-i18n="名字">名字</label><input id="sUserName" maxlength="20" data-i18n-placeholder="我" placeholder="我"></div>
          <div class="fld"><label data-i18n="头像">头像</label>
            <div class="rowline">
              <img id="sUserAvatarImg" class="av-preview" alt="">
              <button id="btnUserAvatar" type="button" data-i18n="上传…">上传…</button>
              <button id="btnUserAvatarReset" type="button" data-i18n="默认">默认</button>
              <input type="file" id="userAvatarFile" accept="image/*" hidden>
            </div>
          </div>
          <div class="hintx profile-note" data-i18n="仅用于界面显示：名字和头像不会进入模型上下文，也不影响回答、权限或任何功能。">仅用于界面显示：名字和头像不会进入模型上下文，也不影响回答、权限或任何功能。</div>
          <div class="fld"><label data-i18n="默认主题色">默认主题色</label>
            <div class="rowline">
              <input id="sAccent" type="color" style="flex:0 0 60px;width:60px;height:32px;padding:2px;border-radius:6px;cursor:pointer">
              <button id="sAccentAuto" data-i18n="恢复默认（白）">恢复默认（白）</button>
              <span class="hintx" style="margin:0" id="accentHint">未设置（白）</span>
            </div>
            <div class="hintx" data-i18n="模型卡没单独特配色时用这个；单个模型的配色在控制台「个性化设置」里改。">模型卡没单独特配色时用这个；单个模型的配色在控制台「个性化设置」里改。</div>
          </div>
          <div class="fld"><label data-i18n="默认强调色">默认强调色</label>
            <div class="rowline">
              <input id="sAccentColor" type="color" style="flex:0 0 60px;width:60px;height:32px;padding:2px;border-radius:6px;cursor:pointer">
              <button id="sAccentColorAuto" data-i18n="默认蓝色">默认蓝色</button>
              <span class="hintx" style="margin:0" id="accentColorHint">默认蓝色</span>
            </div>
            <div class="hintx" data-i18n="只影响有色的胶囊和按钮；未设置时用默认蓝色。">只影响有色的胶囊和按钮；未设置时用默认蓝色。</div>
          </div>
          <div class="fld"><label data-i18n="背景图">背景图</label>
            <div class="rowline bg-row">
              <img id="sBgImage" class="bg-preview" alt="">
              <button id="btnBgImage" type="button" data-i18n="上传…">上传…</button>
              <button id="btnBgImageReset" type="button" data-i18n="清除">清除</button>
              <input type="file" id="bgImageFile" accept="image/*" hidden>
            </div>
            <div class="hintx" id="sBgHint">未设置：使用主题渐变</div>
            <div class="hintx" data-i18n="全局默认聊天背景；模型卡单独设置的背景优先，未设置时用这里的兜底图。">全局默认聊天背景；模型卡单独设置的背景优先，未设置时用这里的兜底图。</div>
          </div>
        </section>

        <section class="set-mod" id="setFiles">
          <h3 class="set-mod-title" data-i18n="文件选取">文件选取</h3>
          <div class="fld"><label data-i18n="llama.cpp 可执行文件">llama.cpp 可执行文件</label>
            <div class="rowline">
              <input id="sLlamaExe" placeholder="留空 = 自动探测" data-i18n-placeholder="留空 = 自动探测">
              <button id="sPickLlama" type="button" data-i18n="浏览…">浏览…</button>
              <button id="sScanLlama" type="button" data-i18n="扫描">扫描</button>
            </div>
            <div class="rowline" id="sLlamaScanRow" hidden>
              <select id="sLlamaScan"></select>
              <button id="sUseLlamaScan" type="button" data-i18n="使用所选">使用所选</button>
            </div>
            <div class="rowline">
              <button id="sSaveLlama" type="button" data-i18n="保存路径">保存路径</button>
              <button id="sSaveRestartLlama" type="button" data-i18n="保存并重启">保存并重启</button>
            </div>
            <div class="hintx" id="sLlamaHint">—</div>
            <div class="hintx" data-i18n="留空 = 自动探测；非空时严格使用该文件，找不到或不可执行会直接报错，不回退。底部「保存」也会写入此路径；重启 llama-server 后生效。扫描只查安装目录 bin/ 与当前可执行文件所在目录，不执行候选文件。">留空 = 自动探测；非空时严格使用该文件，找不到或不可执行会直接报错，不回退。底部「保存」也会写入此路径；重启 llama-server 后生效。扫描只查安装目录 bin/ 与当前可执行文件所在目录，不执行候选文件。</div>
          </div>
          <div class="fld"><label data-i18n="总工作区">总工作区</label>
            <div class="rowline"><input id="sRootFolder"><button data-act="pickRoot" type="button" data-i18n="浏览…">浏览…</button><button id="sMigrateLegacy" type="button" disabled data-i18n="迁入旧路径">迁入旧路径</button></div>
            <div class="hintx" data-i18n="所有工作区都在这个目录下；修改时可选择是否迁移旧工作区。旧路径工作区也可以随时用右边按钮迁入当前总工作区。">所有工作区都在这个目录下；修改时可选择是否迁移旧工作区。旧路径工作区也可以随时用右边按钮迁入当前总工作区。</div>
          </div>
          <div class="fld" id="sConsoleRow" hidden>
            <label data-i18n="控制台">控制台</label>
            <div class="rowline"><button id="sOpenConsole" type="button" data-i18n="打开控制台">打开控制台</button></div>
            <div class="hintx" data-i18n="浏览器模式没有外壳工具栏：模型、参数、服务状态都在控制台里。">浏览器模式没有外壳工具栏：模型、参数、服务状态都在控制台里。</div>
          </div>
        </section>

        <section class="set-mod" id="setDisplay">
          <h3 class="set-mod-title" data-i18n="显示设置">显示设置</h3>
          <div class="fld"><label data-i18n="语言">语言</label>
            <select id="sLang">
              <option value="zh" data-i18n="简体中文">简体中文</option>
              <option value="en" data-i18n="English">English</option>
            </select>
            <div class="hintx" data-i18n="界面语言。技术日志、模型输出和部分动态技术文案仍保留原文。">界面语言。技术日志、模型输出和部分动态技术文案仍保留原文。</div>
          </div>
          <label class="dlg-tip set-switch">
            <input type="checkbox" id="sShowSpaces"> <span data-i18n="代码块里用「·」显示行首缩进">代码块里用「·」显示行首缩进</span>
          </label>
          <label class="dlg-tip set-switch">
            <input type="checkbox" id="sTextOutline"> <span data-i18n="背景图文字加淡轮廓">背景图文字加淡轮廓</span>
          </label>
          <div class="hintx set-switch-note" data-i18n="关闭后仍按背景明暗自动切换黑/白字">关闭后仍按背景明暗自动切换黑/白字</div>
          <label class="dlg-tip set-switch">
            <input type="checkbox" id="sStream"> <span data-i18n="流式传输">流式传输</span>
          </label>
          <div class="hintx set-switch-note" data-i18n="默认开启；关闭后回答完成再一次性显示">默认开启；关闭后回答完成再一次性显示</div>
          <div class="fld" style="margin-top:14px"><label data-i18n="回答结束后滚动到">回答结束后滚动到</label>
            <select id="sScrollReply">
              <option value="bottom" data-i18n="回答的最底部">回答的最底部</option>
              <option value="top" data-i18n="回答的开头">回答的开头</option>
            </select>
          </div>
        </section>

        <section class="set-mod" id="setHarness">
          <h3 class="set-mod-title" data-i18n="harness设置">harness设置</h3>
          <div class="fld"><label data-i18n="系统提示词">系统提示词</label><textarea id="sSystem" rows="3" style="width:100%"></textarea></div>
          <details class="sys-adv" id="sSysAdv">
            <summary><b data-i18n="buildSystem（高级）">buildSystem（高级）</b></summary>
            <div class="hintx" data-i18n="警告：开启接管后，工作区说明、工具与长文分章等内置提示都会被替换；文件工具可能找不到路径或行为异常。">警告：开启接管后，工作区说明、工具与长文分章等内置提示都会被替换；文件工具可能找不到路径或行为异常。</div>
            <label class="dlg-tip" style="display:flex;align-items:center;gap:7px;margin:6px 0">
              <input type="checkbox" id="sSysOverride"> <span data-i18n="完全接管 buildSystem">完全接管 buildSystem</span>
            </label>
            <div class="hintx" data-i18n="未勾选时这里显示的是当前 buildSystem 预览，修改不会生效；勾选「完全接管」后以它为基础改写。">未勾选时这里显示的是当前 buildSystem 预览，修改不会生效；勾选「完全接管」后以它为基础改写。</div>
            <div class="fld"><textarea id="sSysOverrideText" rows="6" style="width:100%" data-i18n-placeholder="在这里写完整的系统提示词…" placeholder="在这里写完整的系统提示词…"></textarea></div>
            <div class="rowline"><button type="button" id="sSysFill" data-i18n="填入当前 buildSystem 输出">填入当前 buildSystem 输出</button></div>
          </details>
          <div class="fld"><label data-i18n="新会话默认工具权限">新会话默认工具权限</label>
            <select id="sToolLevel">
              <option value="off" data-i18n="权限关闭">关闭</option>
              <option value="read" data-i18n="只读（列目录 / 读文件 / 搜索）">只读（列目录 / 读文件 / 搜索）</option>
              <option value="write" data-i18n="工作区可写（+ 写文件 / 改文件 / 删除）">工作区可写（+ 写文件 / 改文件 / 删除）</option>
              <option value="full" data-i18n="完全访问（+ 执行命令）">完全访问（+ 执行命令）</option>
            </select>
          </div>
          <div class="hintx" id="toolHint">—</div>
          <div class="hintx" id="modelPromptHint">—</div>
          <div class="hintx" id="sumHint">—</div>
        </section>
      </div>
    </div>
    <div class="dlg-f">
      <button id="sReset" data-i18n="恢复默认">恢复默认</button><button class="primary" id="sSave" data-i18n="保存">保存</button>
    </div>
  </div>`;
  document.body.appendChild(setMask);
  // 设置弹窗也是对话框：读屏要能识别（审计 P3-18）
  setMask.setAttribute("role", "dialog");
  setMask.setAttribute("aria-modal", "true");
  if (window.I18N) I18N.apply(setMask);
  const setClose = () => { setMask.style.display = "none"; };
  // Esc 关闭设置弹窗（与 dialog 行为一致）：输入法组合中不关，
  // 更上层还开着子对话框时也不关（交给子对话框自己的 Esc 处理）
  function otherDialogOpen() {
    // 统一用 core.js 的「最上层」判定：叠层时 Esc 只关最上面那一层（审计 P1-6）。
    const top = topDialogMask();
    return !!top && top !== setMask;
  }
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (e.isComposing || e.keyCode === 229) return;   // 输入法取消候选时不关弹窗
    if (setMask.style.display === "none") return;
    if (otherDialogOpen()) return;
    e.preventDefault();
    setClose();
  });
  setMask.querySelector("[data-close]").onclick = setClose;
  setMask.addEventListener("mousedown", (e) => { if (e.target === setMask) setClose(); });
  setMask.querySelector('[data-act="pickRoot"]').onclick = async () => {
    const p = await pickFolder($("sRootFolder").value.trim());
    if (p) $("sRootFolder").value = p;
  };

  // ---------------- llama.cpp 可执行文件（聊天页设置；[llama] server_exe） ----------------
  let llamaInfo = null;
  let llamaDirty = false;
  let llamaBusy = false;
  let llamaLoadSeq = 0;

  function llamaDirOf(p) {
    const s = String(p || "").trim().replace(/^["']|["']$/g, "");
    const i = Math.max(s.lastIndexOf("\\"), s.lastIndexOf("/"));
    return i >= 0 ? s.slice(0, i) : "";
  }
  function llamaSetBusy(busy) {
    llamaBusy = !!busy;
    ["sPickLlama", "sScanLlama", "sUseLlamaScan", "sSaveLlama", "sSaveRestartLlama"]
      .forEach((id) => { const el = $(id); if (el) el.disabled = !!busy; });
  }
  function llamaHintText(info) {
    const parts = [];
    if (info.error) parts.push(I18N.t("错误：{msg}", { msg: info.error }));
    if (info.path) {
      if (info.source === "config") parts.push(I18N.t("已指定：{path}", { path: info.path }));
      else parts.push(I18N.t("自动探测：{path}", { path: info.path }));
    }
    if (info.version) parts.push(I18N.t("文件版本：{version}", { version: info.version }));
    else if (info.version_error) parts.push(I18N.t("版本探测失败：{msg}", { msg: info.version_error }));
    if (info.running) {
      parts.push(I18N.t("运行中版本：{version}", { version: info.running_version || I18N.t("未知") }));
    } else {
      parts.push(I18N.t("llama-server 未运行"));
    }
    if (info.matches_running === false) parts.push(I18N.t("与文件版本不一致，重启后生效"));
    else if (info.matches_running === true) parts.push(I18N.t("与运行版本一致"));
    return parts.join("；");
  }
  function llamaApplyInfo(info, setInput) {
    llamaInfo = info || {};
    const hint = $("sLlamaHint");
    if (hint) {
      hint.textContent = llamaHintText(llamaInfo);
      hint.style.color = (llamaInfo.error || llamaInfo.matches_running === false) ? "var(--amber)" : "";
    }
    if (setInput) {
      const input = $("sLlamaExe");
      if (input) input.value = llamaInfo.configured || "";
    }
  }
  // 显式探测（S-03）：只有 POST /api/llama/probe 会执行 `llama-server --version`；
  // GET /api/llama 只读配置/运行状态，不再有执行副作用。打开设置、保存后、重启后都走这里。
  async function probeLlamaInfo(setInput) {
    const info = await apiPost("/api/llama/probe", {});
    llamaApplyInfo(info, setInput === undefined ? !llamaDirty : setInput);
    return info;
  }
  async function loadLlamaInfo() {
    const seq = ++llamaLoadSeq;
    const hint = $("sLlamaHint");
    if (hint) { hint.style.color = ""; hint.textContent = I18N.t("检测中…"); }
    try {
      const info = await apiPost("/api/llama/probe", {});
      if (seq !== llamaLoadSeq) return;
      llamaApplyInfo(info, !llamaDirty);
    } catch (e) {
      if (seq !== llamaLoadSeq) return;
      if (hint) {
        hint.style.color = "var(--amber)";
        hint.textContent = I18N.t("读取 llama.cpp 设置失败：{msg}",
          { msg: e && e.message ? e.message : String(e) });
      }
    }
  }
  async function saveLlamaPath(raw) {
    const r = await fetch("/api/llama/server-exe", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: raw }),
    });
    let j = null;
    try { j = await r.json(); } catch (e) { j = null; }
    if (!r.ok) throw new Error((j && j.error) || ("HTTP " + r.status));
    llamaLoadSeq++;
    llamaDirty = false;
    llamaApplyInfo(j, true);
    // 保存接口只校验+写配置（不执行）；保存后显式探测一次版本，仍能看到「文件版本/不一致」。
    try {
      const info = await apiPost("/api/llama/probe", {});
      llamaLoadSeq++;
      llamaApplyInfo(info, true);
      return j;
    } catch (e) {
      if (j && !j.version_error) {
        j.version_error = e && e.message ? e.message : String(e);
        llamaApplyInfo(j, true);
      }
      return j;
    }
  }
  async function waitLlamaRestart() {
    const deadline = Date.now() + 240000;
    while (Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 2000));
      if (setMask.style.display === "none") return;   // 关掉设置就不在后台刷了
      let job = null;
      try { job = await apiGet("/api/job"); } catch (e) { continue; }
      if (job && job.running) continue;
      try {
        // 重启后显式探测：POST 才会执行新文件；GET 只读状态、拿不到「文件版本」。
        await probeLlamaInfo(!llamaDirty);
      } catch (e) { /* 保持上次显示 */ }
      if (llamaInfo && llamaInfo.running) toast(I18N.t("llama-server 已重启，版本已刷新"));
      else toast(I18N.t("重启任务已结束，但服务未就绪；请查看控制台/日志"));
      return;
    }
    toast(I18N.t("重启超时，未在预期时间内完成；请查看控制台/日志"));
  }
  async function doSaveLlama(restart, silent) {
    if (llamaBusy) return null;
    llamaSetBusy(true);
    try {
      const raw = ($("sLlamaExe").value || "").trim();
      const saved = await saveLlamaPath(raw);
      if (!restart && !silent) {
        toast(I18N.t(saved.changed ? "llama.cpp 路径已保存" : "llama.cpp 路径未变化"));
      }
      if (restart) {
        try {
          const r = await fetch("/api/restart", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
          });
          let j = null;
          try { j = await r.json(); } catch (e) { j = null; }
          if (!r.ok) throw new Error((j && j.error) || ("HTTP " + r.status));
          toast(I18N.t("正在重启 llama-server…"));
          await waitLlamaRestart();
        } catch (e) {
          toast(I18N.t("重启失败：{msg}", { msg: e && e.message ? e.message : String(e) }));
        }
      }
      return saved;
    } finally {
      llamaSetBusy(false);
    }
  }
  $("sPickLlama").onclick = async () => {
    if (llamaBusy) return;
    if (typeof window.pickFile !== "function") { toast(I18N.t("文件选择功能未加载")); return; }
    const start = llamaDirOf(($("sLlamaExe").value || (llamaInfo && llamaInfo.path) || ""));
    const res = await window.pickFile("server", start, I18N.t("选择 llama-server 可执行文件"));
    if (!res.ok) { if (res.error) toast(res.error); return; }
    $("sLlamaExe").value = res.path;
    llamaDirty = true;
    const hint = $("sLlamaHint");
    if (hint) {
      hint.style.color = "";
      hint.textContent = I18N.t("已选择：{path}（保存后生效）", { path: res.path });
    }
  };
  $("sScanLlama").onclick = async () => {
    if (llamaBusy) return;
    llamaSetBusy(true);
    try {
      const j = await apiGet("/api/llama/scan");
      const cands = (j && j.candidates) || [];
      const row = $("sLlamaScanRow");
      const sel = $("sLlamaScan");
      if (!cands.length) {
        if (row) row.hidden = true;
        toast(I18N.t("没有扫描到 llama-server 可执行文件"));
        return;
      }
      sel.innerHTML = "";
      cands.forEach((c) => {
        const opt = document.createElement("option");
        opt.value = c.path || "";
        opt.textContent = c.label || c.path || "";
        sel.appendChild(opt);
      });
      const cur = ($("sLlamaExe").value || "").trim();
      if (cands.some((c) => c.path === cur)) sel.value = cur;
      else if (llamaInfo && cands.some((c) => c.path === llamaInfo.path)) sel.value = llamaInfo.path;
      if (row) row.hidden = false;
      toast(I18N.t("扫描到 {n} 个候选；选一个后点「使用所选」", { n: cands.length }));
    } catch (e) {
      toast(I18N.t("扫描失败：{msg}", { msg: e && e.message ? e.message : String(e) }));
    } finally {
      llamaSetBusy(false);
    }
  };
  $("sUseLlamaScan").onclick = () => {
    const sel = $("sLlamaScan");
    if (!sel || !sel.value) return;
    $("sLlamaExe").value = sel.value;
    llamaDirty = true;
    if ($("sLlamaScanRow")) $("sLlamaScanRow").hidden = true;
    const hint = $("sLlamaHint");
    if (hint) {
      hint.style.color = "";
      hint.textContent = I18N.t("已选择：{path}（保存后生效）", { path: sel.value });
    }
  };
  $("sSaveLlama").onclick = async () => {
    try { await doSaveLlama(false, false); }
    catch (e) {
      toast(I18N.t("保存 llama.cpp 路径失败：{msg}",
        { msg: e && e.message ? e.message : String(e) }));
    }
  };
  $("sSaveRestartLlama").onclick = async () => {
    try { await doSaveLlama(true, false); }
    catch (e) {
      toast(I18N.t("保存 llama.cpp 路径失败：{msg}",
        { msg: e && e.message ? e.message : String(e) }));
    }
  };
  $("sLlamaExe").addEventListener("input", () => { llamaDirty = true; });
  $("btnUserAvatar").onclick = () => $("userAvatarFile").click();
  $("userAvatarFile").addEventListener("change", async () => {
    const f = $("userAvatarFile").files && $("userAvatarFile").files[0];
    if (!f) return;
    try {
      userAvatarDraft = await resizeImageToDataUrl(f, 128);
      $("sUserAvatarImg").src = userAvatarDraft;
    } catch (e) {
      toast(I18N.t("头像读取失败：{msg}", { msg: e.message }));
    }
    $("userAvatarFile").value = "";
  });
  $("btnUserAvatarReset").onclick = () => {
    userAvatarDraft = "";
    $("sUserAvatarImg").src = "/assets/avatars/user.png";
  };

  // ---- 全局默认聊天背景（设置兜底，模型卡背景覆盖）----
  // 与模型卡背景同一套 sidecar/rev/URL 缓存；保留角色 __default__ 不属于任何模型卡。
  function resizeBackgroundToDataUrl(file) {
    return new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => {
        const img = new Image();
        img.onload = () => {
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
  async function saveDefaultBackground(payload) {
    const r = await fetch("/api/model-background", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
    return j;
  }
  $("btnBgImage").onclick = () => $("bgImageFile").click();
  $("bgImageFile").addEventListener("change", async () => {
    const file = $("bgImageFile").files && $("bgImageFile").files[0];
    if (!file) return;
    try {
      const dataUrl = await resizeBackgroundToDataUrl(file);
      const j = await saveDefaultBackground({ role: "__default__", background: dataUrl });
      state.settings.background = (j.look && j.look.bg) || "";
      syncSkinCfg();
      updateDefaultBackgroundUI();
      toast(I18N.t("背景图已更新"));
    } catch (e) {
      $("sBgHint").textContent = I18N.t("上传失败：{msg}", { msg: e && e.message ? e.message : String(e) });
    }
    $("bgImageFile").value = "";
  });
  $("btnBgImageReset").onclick = async () => {
    try {
      await saveDefaultBackground({ role: "__default__", clear: true });
      state.settings.background = "";
      syncSkinCfg();
      updateDefaultBackgroundUI();
      toast(I18N.t("已清除背景图"));
    } catch (e) {
      $("sBgHint").textContent = I18N.t("清除失败：{msg}", { msg: e && e.message ? e.message : String(e) });
    }
  };

  // 纯浏览器里没有外壳工具栏，把「控制台」入口放进设置。
  // 每次打开重算：GTK 壳是在页面加载后才注入 __llamaShell，早判会判错。
  function updateConsoleEntry() {
    const row = $("sConsoleRow");
    if (!row) return;
    const wv = window.chrome && window.chrome.webview;
    row.hidden = inNativeShell(!!window.__llamaShell, !!wv);
  }
  $("sOpenConsole").onclick = () => openConsole();

  // 「设置」入口是 div（P2-13）：Tab 可聚焦 + Enter/Space 打开
  bindActivate($("openSettings"), () => {
    llamaDirty = false;
    fillSettings();
    updateConsoleEntry();
    setMask.style.display = "flex";
    fillSysPreview();
    loadLlamaInfo();
  });

  // 旧路径工作区迁入入口：复用 migrateDialog，正常保存流程不受影响
  let migrateLegacyBusy = false;
  $("sMigrateLegacy").onclick = async () => {
    if (migrateLegacyBusy) return;
    const current = rootWorkspace();
    const typed = ($("sRootFolder").value || "").trim();
    if (!current) { toast(I18N.t("请先设置总工作区")); return; }
    if (typed && typed !== current) { toast(I18N.t("总工作区改过了，请先保存再迁入旧工作区")); return; }
    migrateLegacyBusy = true;
    const btn = $("sMigrateLegacy");
    if (btn) btn.disabled = true;
    try {
      await migrateLegacyEntry(current);
    } finally {
      migrateLegacyBusy = false;
      if (typeof refreshMigrateLegacyBtn === "function") refreshMigrateLegacyBtn();
      else if (btn) btn.disabled = false;
    }
  };

  // 折叠区展开 / 设置打开时，把当前 buildSystem 填进文本框作为预览：
  // 约定「给出当前内容，便于做少量修改」，而不是面对一个空框。
  let sysPreviewSeq = 0;
  async function fillSysPreview() {
    const el = $("sSysOverrideText");
    if (!el || !state.settings || state.settings.sysOverride) return;  // 已接管：显示自己的文本
    if (el.dataset.dirty === "1") return;                              // 改过，不要覆盖
    const seq = ++sysPreviewSeq;
    try {
      const text = await buildSystem(true);
      if (seq !== sysPreviewSeq || el.dataset.dirty === "1") return;
      el.value = text || "";
    } catch (e) { /* 预览失败就留空，可手动点「填入当前输出」 */ }
  }
  const sysTextEl = $("sSysOverrideText");
  if (sysTextEl) sysTextEl.addEventListener("input", () => { sysTextEl.dataset.dirty = "1"; });
  const sSysAdv = $("sSysAdv");
  if (sSysAdv) sSysAdv.addEventListener("toggle", () => { if (sSysAdv.open) fillSysPreview(); });

  // buildSystem 高级接管：把当前内置组装结果填进文本框，方便在它基础上改
  const sSysFillBtn = $("sSysFill");
  if (sSysFillBtn) {
    sSysFillBtn.onclick = async () => {
      try {
        const text = await buildSystem(true);
        $("sSysOverrideText").value = text || "";
        delete $("sSysOverrideText").dataset.dirty;
        if (!text) toast(I18N.t("当前 buildSystem 输出为空"));
      } catch (e) {
        toast(I18N.t("生成失败：{msg}", { msg: e && e.message ? e.message : String(e) }));
      }
    };
  }

  // 保存设置：连点保护 + 先校验后赋值（校验失败时不动任何内存字段）
  let sSaving = false;
  $("sSave").onclick = async () => {
    if (sSaving) return;
    const root = ($("sRootFolder").value || "").trim();
    if (!root) { toast(I18N.t("请先选择总工作区")); return; }
    if (!/^([a-zA-Z]:[\\/]|\\\\|\/)/.test(root)) { toast(I18N.t("总工作区需要绝对路径")); return; }
    if (isFilesystemRoot(root)) { toast(I18N.t("总工作区不能是盘符根/文件系统根，请选一个子目录")); return; }

    // buildSystem 高级接管：只在「接管生效且内容有变」时警告；
    // 未勾选时文本框是当前 buildSystem 预览，保存不写入、也不该每次弹警告。
    const prevSys = state.settings || {};
    const prevOn = !!prevSys.sysOverride;
    const prevText = prevSys.sysOverrideText || "";
    const nextOn = !!$("sSysOverride").checked;
    const nextText = ($("sSysOverrideText").value || "");
    if (nextOn && (!prevOn || nextText !== prevText)) {
      const ok = confirm(I18N.t("警告：接管 buildSystem 会跳过工作区、工具和长文分章等内置提示，文件工具可能找不到路径或行为异常。\n\n确定保存？"));
      if (!ok) return;
    }

    sSaving = true;
    const saveBtn = $("sSave");
    if (saveBtn) { saveBtn.disabled = true; saveBtn.textContent = I18N.t("保存中…"); }
    try {
      // llama.cpp 路径是服务端配置：只有改过才在总保存时一起写，
      // 避免一个已经失效的旧配置挡住其它聊天设置的保存。
      if (llamaDirty) {
        try {
          await doSaveLlama(false, true);
        } catch (e) {
          toast(I18N.t("保存 llama.cpp 路径失败：{msg}",
            { msg: e && e.message ? e.message : String(e) }));
          return;
        }
      }
      // 校验通过后才改内存字段：以前先赋值后校验 root，保存失败时
      // system/skin 等字段已被改掉，会被下一次任意 save() 顺带写盘。
      // 先快照表单：applyRoot 内部会 renderAll/fillSettings，不能让它把操作者
      // 尚未保存的 system/skin/头像等编辑覆盖掉。
      const draft = {
        system: $("sSystem").value,
        sysOverride: nextOn,
        // 未接管时文本框只是当前 buildSystem 预览：保留上一次保存的接管文本，不把预览写进配置
        sysOverrideText: nextOn ? nextText : prevText,
        userName: ($("sUserName").value || "").trim(),
        userAvatar: userAvatarDraft || "",
        showSpaces: $("sShowSpaces").checked,
        textOutline: $("sTextOutline").checked,
        scrollAfterReply: $("sScrollReply").value === "top" ? "top" : "bottom",
        stream: $("sStream").checked,
        accent: accentCustom ? ($("sAccent").value || "") : "",
    accentColor: accentColorCustom ? ($("sAccentColor").value || "") : "",
        language: $("sLang").value === "en" ? "en" : "zh",
      };
      const w = ws();
      let migration = null;
      if (root !== rootWorkspace()) {
        try {
          migration = await applyRoot(root);
        } catch (e) {
          toast(I18N.t("修改总工作区失败：{msg}", { msg: e.message }));
          return;
        }
      }
      const s = state.settings;
      s.system = draft.system;
      s.sysOverride = draft.sysOverride;
      s.sysOverrideText = draft.sysOverrideText;
      s.userName = draft.userName;
      s.userAvatar = draft.userAvatar;
      s.showSpaces = draft.showSpaces;
      s.textOutline = draft.textOutline;
      s.scrollAfterReply = draft.scrollAfterReply;
      s.stream = draft.stream;
      s.skin = draft.skin;
      s.accent = draft.accent;
    s.accentColor = draft.accentColor;
      s.language = draft.language;
      I18N.setLang(draft.language, { persist: true });

      save(); syncSkinCfg(); renderAll(); connect(); setClose();
      // 迁移失败/目录缺失的提示放在最后，不能被「设置已保存」覆盖
      const savedText = I18N.t("设置已保存");
      toast(migrationSummary(migration, savedText) || savedText);
    } finally {
      sSaving = false;
      if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = I18N.t("保存"); }
    }
  };
  $("sReset").onclick = () => {
    const keepRoot = state.settings.rootWorkspace || "";
    const hadBackground = !!state.settings.background;
    // 全局默认背景也恢复默认（内存 settings 清空 + sidecar 清理；模型卡自己的背景不受影响）。
    if (hadBackground) {
      fetch("/api/model-background", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role: "__default__", clear: true }),
      }).catch(() => {});
    }
    // accentMigrated 是「已经做过旧 accent 语义迁移」的服务端标记，恢复默认时也要保留：
    // 否则下次在别的浏览器打开会再清一次（那次清的是刚设置的新值）。
    state.settings = Object.assign({}, DEF_SETTINGS, { rootWorkspace: keepRoot, accentMigrated: true });
    accentCustom = false;
    userAvatarDraft = "";
    I18N.setLang("zh", { persist: true });
    save(); syncSkinCfg(); renderAll(); fillSettings(); connect(); toast(I18N.t("已恢复默认设置"));
  };

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.otherDialogOpen = otherDialogOpen;
  window.setMask = setMask;
  window.setClose = setClose;
  // 可变量用访问器导出：别的文件赋值也能落到本文件的闭包里
  Object.defineProperty(window, "migrateLegacyBusy", {
    get: () => migrateLegacyBusy, set: (v) => { migrateLegacyBusy = v; }, configurable: true,
  });
  Object.defineProperty(window, "sSaving", {
    get: () => sSaving, set: (v) => { sSaving = v; }, configurable: true,
  });
})();
