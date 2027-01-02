// render-form.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
  // 表单渲染拆两半：
  //   fillFormValues  把服务端状态写进 input/select（会覆盖未保存的编辑，只该在
  //                   首次加载 / 切模型卡 / 显式刷新时调用）
  //   renderFormTexts 只重绘随语言或状态变化的文案 / 动态提示，不碰控件值
  // 以前语言切换也调 fillForm()，结果是正在改的参数（ngl/ctx/采样/提示词…）
  // 被服务端旧值整份冲掉；现在 storage 事件只调 renderFormTexts。
  function formModel() {
    const d = state.data;
    if (!d) return null;
    const m = d.models[state.selected] || d.models[d.active];
    if (!m) return null;
    return { d: d, m: m };
  }
function fillForm() {
    const ctx = formModel();
    if (!ctx) return;
    fillFormValues(ctx.d, ctx.m);
    renderFormTexts(ctx.d, ctx.m);
    captureFormBaseline();
  }
  // ---- 当前模型能力决定参数位置：MoE 字段直接展示，非 MoE 收进「高级启动参数」----
  function arrangeModelSpecificFields(m) {
    const swGrid = $("#switchFields");
    const numGrid = $("#numericFields");
    const adv = $("#advancedStartup");
    const advBody = $("#advancedStartupFields");
    const moeSwitch = $("#moeSwitchField");
    const moeNum = $("#moeNumericField");
    if (!swGrid || !numGrid || !adv || !advBody || !moeSwitch || !moeNum) return;
    const isMoe = Number(m && m.experts) > 0;
    const swParent = isMoe ? swGrid : advBody;
    const numParent = isMoe ? numGrid : advBody;
    if (typeof swParent.appendChild === "function" && moeSwitch.parentElement !== swParent) swParent.appendChild(moeSwitch);
    if (typeof numParent.appendChild === "function" && moeNum.parentElement !== numParent) numParent.appendChild(moeNum);
    // 目前高级启动参数只承载不适用于当前模型的 MoE 项；以后有别的条件项也按此逻辑。
    const advancedCount = advBody.children ? advBody.children.length : 1;
    if (adv.classList && typeof adv.classList.toggle === "function") adv.classList.toggle("hidden", !advancedCount);
  }
  // ---- 启动参数未保存改动保护：只比较需要「应用并重启」的当前模型控件 ----
  // think_max_tok 是自动保存项，不纳入；模型提示词/显示名同样自动保存。
  let formDirtyBaseline = {};
  function formDirtySnapshot() {
    const snap = {};
    if (typeof document.querySelectorAll !== "function") return snap;
    document.querySelectorAll("#paramsCard input[id], #paramsCard select[id], #filesCard input[id], #filesCard select[id]").forEach((el) => {
      if (el.id === "sThinkMax") return;
      if (String(el.id || "").indexOf("msLoraScale__") === 0) return;
      snap[el.id] = el.type === "checkbox" ? (el.checked ? "1" : "0") : el.value;
    });
    return snap;
  }
  function captureFormBaseline() {
    formDirtyBaseline = formDirtySnapshot();
  }
  function isFormDirty() {
    if (state.applyNote === "recommend") return true;
    const cur = formDirtySnapshot();
    const keys = Object.keys(cur);
    if (keys.length !== Object.keys(formDirtyBaseline).length) return true;
    for (const k of keys) if (cur[k] !== formDirtyBaseline[k]) return true;
    return false;
  }
  window.captureFormBaseline = captureFormBaseline;
  window.isFormDirty = isFormDirty;

  // ---- 草稿头（MTP / DSpark / Eagle3）helper：MTP 2；Eagle3 3；DSpark block size（读不到 7），未手改才随类型 ----
  let draftTypeDirty = false;
  let draftNMaxDirty = false;
  function applyDraftNMaxDefault() {
    const nMaxEl = $("#draftNMax"), typeEl = $("#draftType");
    const m = (typeof promptModel !== "undefined" && promptModel)
      || (typeof state !== "undefined" && state && state.data && state.data.models ? (state.data.models[state.selected] || state.data.models[state.data.active]) : null);
    const block = Number(m && m.draft_block_size) || 0;
    if (nMaxEl && !draftNMaxDirty) { const t = (typeEl && typeEl.value) || "mtp"; nMaxEl.value = t === "dspark" ? String(block > 0 ? block : 7) : (t === "eagle3" ? "3" : "2"); }
  }
  // 文件名（basename）含 dspark / eagle3 / mtp → 对应类型；无关键字不动；手改过类型不再自动覆盖。
  function syncDraftTypeFromFile(name) {
    const typeEl = $("#draftType");
    if (!typeEl || draftTypeDirty) return;
    const base = String(name || "").split(/[\\/]/).pop();  // 只看文件名，不看目录
    const want = /dspark/i.test(base) ? "dspark" : (/eagle[-_ ]?3/i.test(base) ? "eagle3" : (/mtp/i.test(base) ? "mtp" : ""));
    if (!want || typeEl.value === want) return;
    typeEl.value = want;
    if (window.TLSelect && typeof window.TLSelect.sync === "function") window.TLSelect.sync(typeEl);
    applyDraftNMaxDefault();
    if (typeof renderFormTextsFromState === "function") renderFormTextsFromState();
  }

  // 语言切换专用入口：只按当前 state 重绘文案，不动任何控件值。
  function renderFormTextsFromState() {
    const ctx = formModel();
    if (!ctx) return;
    renderFormTexts(ctx.d, ctx.m);
  }

  function fillFormValues(d, m) {
    $("#ngl").value = m.ngl;
    $("#nglRange").value = Math.min(128, m.ngl);
    paintRange();
    $("#ctx").value = m.ctx;
    // 线程（-t）也按卡：卡上没写就回落 [server]（build_models 已算好有效值）
    $("#threads").value = m.threads || d.settings.threads;
    // 批处理线程（-tb）按卡：空 = 跟随上面的线程数（llama.cpp 默认）
    const tbEl = $("#threadsBatch");
    if (tbEl && document.activeElement !== tbEl) tbEl.value = m.threads_batch || "";
    // 批大小（-b / -ub）留空 = llama.cpp 默认；连续批处理默认开
    const bsEl = $("#batchSize");
    if (bsEl && document.activeElement !== bsEl) bsEl.value = m.batch_size || "";
    const ubEl = $("#ubatchSize");
    if (ubEl && document.activeElement !== ubEl) ubEl.value = m.ubatch_size || "";
    const cbEl = $("#contBatching");
    if (cbEl && document.activeElement !== cbEl) cbEl.checked = m.cont_batching !== false;
    // 卸载 / 内存：开关按卡回显；n_cpu_moe 空 = 不启用
    [["#noKvOffload", "no_kv_offload"], ["#noOpOffload", "no_op_offload"],
     ["#mlock", "mlock"], ["#noMmap", "no_mmap"], ["#cpuMoe", "cpu_moe"]].forEach(([sel, key]) => {
      const el = $(sel);
      if (el && document.activeElement !== el) el.checked = !!m[key];
    });
    const nCpuMoeEl = $("#nCpuMoe");
    if (nCpuMoeEl && document.activeElement !== nCpuMoeEl) {
      nCpuMoeEl.value = (m.n_cpu_moe || 0) > 0 ? String(m.n_cpu_moe) : "";
    }
    // 两个入口互斥时，回显以 n_cpu_moe 为准（避免旧配置同时为 true 时界面误导）。
    if ((m.n_cpu_moe || 0) > 0) {
      const cpuMoeEl = $("#cpuMoe");
      if (cpuMoeEl && document.activeElement !== cpuMoeEl) cpuMoeEl.checked = false;
    }
    // MoE GPU 缓存：0/空 = 不启用
    const mcMibEl = $("#moeCacheMib");
    if (mcMibEl && document.activeElement !== mcMibEl) {
      mcMibEl.value = (m.moe_cache_mib || 0) > 0 ? String(m.moe_cache_mib) : "";
    }
    const mcShareEl = $("#moeCacheCpuShare");
    if (mcShareEl && document.activeElement !== mcShareEl) {
      mcShareEl.value = m.moe_cache_cpu_share || "";
    }
    // Engram：位置 + 外置表配置值（真正生效要「应用并重启」）
    const emEl = $("#engramMode");
    if (emEl && document.activeElement !== emEl) emEl.value = m.engram_mode || "";
    const epEl = $("#engramPath");
    if (epEl && document.activeElement !== epEl) epEl.value = m.engram_path_cfg || "";
    const modelFileEl = $("#modelFile");
    if (modelFileEl && document.activeElement !== modelFileEl) modelFileEl.value = m.file || "";
    const mmprojFileEl = $("#mmprojFile");
    if (mmprojFileEl && document.activeElement !== mmprojFileEl) mmprojFileEl.value = m.mmproj || "";
    $("#parallel").value = m.parallel || 1;      // 并发槽按卡
    $("#ctk").value = m.ctk;
    $("#ctv").value = m.ctv;
    $("#fa").checked = m.flash_attn !== undefined ? !!m.flash_attn : !!d.settings.flash_attn;
    const visionAllowed = m.vision_ok;
    $("#vision").disabled = !visionAllowed;
    // 视觉也按卡：卡上写过的直接用，没写过才回落全局/按模型的意愿
    const wantedVision = (m.vision !== undefined) ? !!m.vision
      : ((m.vision_wanted !== undefined) ? !!m.vision_wanted : !!d.settings.vision);
    $("#vision").checked = visionAllowed && wantedVision;
    // 草稿头（MTP / DSpark / Eagle3）：开关 + 类型 + 共享草稿文件 + 额外参数（文案/提示放 renderFormTexts）
    const mtpEl = $("#mtp");
    if (mtpEl) {
      mtpEl.checked = !!m.mtp;
      // 正在输入时不覆盖（这些值只在「应用并重启」时提交）
      if (document.activeElement !== $("#mtpModel")) $("#mtpModel").value = m.mtp_model || "";
      if (document.activeElement !== $("#extraArgs")) $("#extraArgs").value = m.extra_args || "";
      const draftTypeEl = $("#draftType");
      if (draftTypeEl && document.activeElement !== draftTypeEl) {
        draftTypeEl.value = m.draft_type || "mtp";
        if (window.TLSelect && typeof window.TLSelect.sync === "function") window.TLSelect.sync(draftTypeEl);
      }
      draftTypeDirty = draftNMaxDirty = false;      // 重新载入表单 = 回到服务端值
      const dtEl = $("#draftThreads"), dtbEl = $("#draftThreadsBatch");
      const dnMaxEl = $("#draftNMax"), dnMinEl = $("#draftNMin");
      if (dtEl && document.activeElement !== dtEl) dtEl.value = m.draft_threads || "";
      if (dtbEl && document.activeElement !== dtbEl) dtbEl.value = m.draft_threads_batch || "";
      if (dnMaxEl && document.activeElement !== dnMaxEl) {
        // DSpark 默认用草稿头 block size（读不到 7）；MTP 默认 2
        dnMaxEl.value = m.draft_n_max || (m.draft_type === "dspark" ? String((Number(m.draft_block_size) || 0) > 0 ? Number(m.draft_block_size) : 7) : (m.draft_type === "eagle3" ? "3" : "2"));
      }
      if (dnMinEl && document.activeElement !== dnMinEl) dnMinEl.value = m.draft_n_min || "";
    }
    const s = m.sampling || d.sampling || {};
    $("#sTemp").value = s.temp ?? "";
    $("#sTopP").value = s.top_p ?? "";
    $("#sTopK").value = s.top_k ?? "";
    $("#sMinP").value = s.min_p ?? "";
    $("#sPres").value = s.presence_penalty ?? "";
    $("#sFreq").value = s.frequency_penalty ?? "";
    $("#sRep").value = s.repeat_penalty ?? "";
    $("#sRepN").value = s.repeat_last_n ?? "";
    $("#sDry").value = s.dry_multiplier ?? "";
    // 高级采样（可选参数，留空表示用默认）：键名 → 控件 id
    const advMap = {
      seed: "sSeed", typical_p: "sTypical", n_predict: "sNPredict",
      xtc_probability: "sXtcP", xtc_threshold: "sXtcT",
      mirostat: "sMirostat", mirostat_tau: "sMirostatTau", mirostat_eta: "sMirostatEta",
      dry_base: "sDryBase", dry_allowed_length: "sDryAllowed",
      dry_penalty_last_n: "sDryLastN",
    };
    // 无条件回填（空值回落 ""）：后端给每张卡补齐全部采样键，空串表示「用默认」。
    // 以前只在非空时赋值，切到没设高级采样的卡会残留上一张卡的 seed/n_predict/mirostat，
    // 「应用并重启」时就被写进新卡的段里。
    Object.keys(advMap).forEach((k) => {
      const el = $("#" + advMap[k]);
      if (el) el.value = s[k] ?? "";
    });
    if ($("#sThinkMax")) $("#sThinkMax").value = (m && m.think_max_tok) || 0;
    const pool = d.pool || {};
    const poolOn = $("#poolOn");
    if (poolOn) poolOn.checked = !!pool.enabled;
    const chat = d.chat || {};
    $("#sumOn").checked = !!chat.summarize;
    $("#sumThreshold").value = Math.round((chat.sum_threshold || 0.75) * 100);
    $("#sumKeep").value = chat.sum_keep || 4;

    const web = d.web || {};
    $("#webRender").value = web.render || "auto";
    $("#webSiteApi").checked = !!web.site_api;
    $("#webFallbackSearch").checked = !!web.search_fallback;
    const wj = $("#webJina"); if (wj) wj.checked = web.jina !== false;
    const wp = $("#webProxy"); if (wp) wp.checked = !!web.use_system_proxy;
    const wsx = $("#webSearxng"); if (wsx && document.activeElement !== wsx) wsx.value = web.searxng || "";
    const wca = $("#webCustomApi"); if (wca && document.activeElement !== wca) wca.value = web.custom_api || "";
    $("#sModelPrompt").value = m.system_prompt || "";
    $("#sModelName").value = m.display_name || "";
    const av = $("#sModelAvatar"); if (av) av.src = currentAvatarUrl(m);
    arrangeModelSpecificFields(m);
    if (window.ModelAssets && typeof window.ModelAssets.fillCard === "function") window.ModelAssets.fillCard(d, m);
  }

  // 只写文案/提示/动态选项，不改任何可编辑的值。
  // 语言切换（i18n.js 的 storage 事件）调用的就是这里。
  function updateParallelHint() {
    const hintEl = $("#parallelHint");
    if (!hintEl) return;
    const par = Math.max(1, Math.min(16, Number(($("#parallel") || {}).value) || 1)), ctx = Math.max(0, Number(($("#ctx") || {}).value) || 0), per = par > 0 ? Math.floor(ctx / par) : 0;
    const perText = ctx > 0 ? (typeof fmtNum === "function" ? fmtNum(per) : String(per)) : "—";
    const native = Number((((formModel() || {}).m) || {}).ctx_train) || 0;
    const warnEl = $("#ctxMaxHint"), warn = native > 0 && per > native;
    if (warnEl) { warnEl.style.display = warn ? "" : "none"; warnEl.textContent = warn ? T("每会话上下文 {ctx} 超过模型原生上下文 {native}，可能出现质量下降、速度变慢或运行不稳定。", { ctx: perText, native: typeof fmtNum === "function" ? fmtNum(native) : String(native) }) : ""; }
    hintEl.textContent = par > 1
      ? T("并发 {n} 槽：同一模型可同时在 {n} 个会话回答；每会话上下文 {ctx}", {
          n: par, ctx: perText,
        })
      : T("单会话：同一模型同一时间只回答一个会话");
  }

  function renderFormTexts(d, m) {
    if (!d || !m) return;
    // 模型卡提示：ngl 超过实际层数不再有额外效果（99 只是「全部上卡」的常用写法）
    const nglMaxEl = $("#nglMaxHint");
    if (nglMaxEl) {
      const maxLayers = Number(m.layers) || 0;
      nglMaxEl.textContent = maxLayers > 0
        ? T("本模型最大有效 ngl：{n} 层（≥{n} 即全部上卡）", { n: maxLayers })
        : T("层数未知（读不到 GGUF 头）");
    }
    updateParallelHint();
    $("#faLbl").textContent = $("#fa").checked ? T("开启") : T("关闭");
    $("#visionLbl").textContent = $("#vision").checked ? T("开启") : T("关闭");
    $("#visionHint").textContent = visionReasonText(m.vision_reason) || ($("#vision").disabled ? T("当前模型不可用") : T("可用"));
    $("#visionHint").title = m.mmproj ? T("投影文件：{file}", { file: m.mmproj }) : "";
    // 草稿头（MTP / DSpark / Eagle3）：类型文案按 DOM 里 #draftType 当前值（切类型未保存也立刻更新）
    const mtpEl = $("#mtp");
    if (mtpEl) {
      const draftType = (($("#draftType") || {}).value) || "mtp", typeHintEl = $("#draftTypeHint");
      const hintKey = draftType === "dspark" ? "DSpark：需选独立草稿头文件（.gguf）；--spec-type draft-dspark；draft_n_max 按草稿头 block size" : (draftType === "eagle3" ? "Eagle3：需选独立草稿头文件（.gguf）；--spec-type draft-eagle3；draft_n_max 默认 3" : "MTP：可用模型内置 MTP 头（文件留空）或独立 MTP 文件；--spec-type draft-mtp");
      if (typeHintEl) typeHintEl.textContent = T(hintKey);  // 按 DOM 当前类型
      $("#mtpLbl").textContent = mtpEl.checked ? T("开启") : T("关闭");
      const mtpFile = m.mtp_model || "";
      $("#mtpHint").textContent = mtpFile
        ? (m.mtp_ok ? T("草稿头文件：{file}", { file: mtpFile.split(/[\\/]/).pop() }) : T("草稿头文件不存在"))
        : (mtpEl.checked ? (draftType === "eagle3" ? T("Eagle3 需要选择草稿头文件") : (draftType === "dspark" ? T("DSpark 需要选择草稿头文件") : T("使用模型内置 MTP 头"))) : "");
      $("#mtpHint").title = mtpFile || "";
      const mtpGb = (Number(m.mtp_size) || 0) / 1024 ** 3;
      $("#mtpVramHint").textContent = mtpGb > 0
        ? T("草稿头文件额外占约 {gb} GB 显存/内存；草稿头开启时一键推荐计入", { gb: mtpGb.toFixed(2) })
        : T("草稿头会额外占显存/内存（草稿头文件大小）；草稿头开启时一键推荐计入");
    }
    // Engram：状态行 = 内置/外置 · 精度 · 体积；外置时给实际 --ple 路径
    const esEl = $("#engramStatus");
    if (esEl) {
      const gb = (Number(m.engram_size) || 0) / 1024 ** 3;
      // engram_mode 为空 = 禁用外置表（路径留着但不加载、不计预算）；旧代码当成「未检测到」
      const disabledExternal = !m.engram_present && m.engram_path_cfg && !m.engram_mode && !m.engram_embedded;
      const bits = [];
      if (m.engram_present) {
        bits.push(T(m.engram_embedded ? "内置 · {quant} · {gb} GB" : "外置 · {quant} · {gb} GB",
          { quant: m.engram_quant || "?", gb: gb.toFixed(2) }));
      } else if (disabledExternal) {
        bits.push(T("外置 Engram 表未启用（Engram 位置选「不启用」时不加载、不计预算）：{file}",
          { file: String(m.engram_path_cfg || "").split(/[\\/]/).pop() }));
      } else {
        bits.push(T("未检测到 Engram 表"));
      }
      if (m.engram_external && m.engram_path) bits.push(T("--ple：{path}", { path: m.engram_path }));
      if (m.engram_override_embedded) bits.push(T("外置表替代内置表"));
      if (m.engram_error) bits.push(m.engram_error);
      esEl.textContent = bits.join(" · ");
      esEl.style.color = m.engram_error ? "var(--amber)" : "";
    }
    const pool = d.pool || {};
    if ($("#poolOn")) {
      $("#poolLbl").textContent = T("多模型常驻");
      const ch = $("#cardHint");
      if (ch) {
        const pmap = pool.ports || {};
        const list = (pool.models || []).map((r) => r + (pmap[r] ? "@" + pmap[r] : "")).join("、");
        ch.textContent = pool.enabled
          ? T("常驻集合：{list}", { list: (list || T("（未选）")) + (list ? "" : T(" · 端口 {port} 起", { port: pool.port_base || 8081 })) })
          : T("同一时刻只能常驻一个模型");
      }
    }
    const chat = d.chat || {};
    $("#sumOnLbl").textContent = chat.summarize ? T("开启") : T("关闭");

    const web = d.web || {};
    $("#webSiteApiLbl").textContent = web.site_api ? T("站点接口") : T("站点接口关");
    $("#webFallbackSearchLbl").textContent = web.search_fallback ? T("搜索兜底") : T("搜索兜底关");
    const wjLbl = $("#webJinaLbl"); if (wjLbl) wjLbl.textContent = ($("#webJina") && $("#webJina").checked) ? T("Jina 兜底") : T("Jina 兜底关");
    const wpLbl = $("#webProxyLbl"); if (wpLbl) wpLbl.textContent = ($("#webProxy") && $("#webProxy").checked) ? T("系统代理") : T("直连");
    const we = $("#webEngines");
    if (we) {
      const st = web.engines || {};
      const parts = Object.keys(st).map((k) => {
        const e = st[k] || {};
        let s = k;
        if (e.configured === false) s += T("（未配置）");
        if (e.cooling) s += T("（熔断 {left}s）", { left: e.left });
        if (e.lastError) s += "：" + e.lastError;
        return s;
      });
      we.textContent = T("引擎：{list}", { list: parts.length ? parts.join(" · ") : "—" });
    }
    const wh = $("#webHint");
    if (wh) wh.textContent = T("搜索 {engine} · 单页 {chars} 字符 · 内网访问已拦截；联网工具由工具等级与权限控制", { engine: web.engine || "bing", chars: web.max_chars || 8000 });
    const ah = $("#avatarHint"); if (ah) ah.textContent = m.avatar ? T("自定义头像") : T("默认图标");
    // refreshLook 只按 state 里的外观 sidecar 写提示/拾色器（改色即时保存，不存在未保存值）
    refreshLook(m);
    $("#nameHint").style.color = "";
    $("#nameHint").textContent = m.display_name
      ? T("对话里显示为「{name}」", { name: m.display_name })
      : T("留空则用模型 id（{id}）", { id: (m.alias || m.label) });
    {
      const isLoaded = !!(d.loaded && d.loaded.id === m.alias);
      const loadedLabel = d.loaded ? (d.models[Object.keys(d.models).find((k) => d.models[k].alias === d.loaded.id)] || {}).label || d.loaded.id : T("无");
      $("#promptHint").style.color = isLoaded ? "" : "var(--amber)";
      $("#promptHint").textContent = isLoaded
        ? T("与对话程序设置里的系统提示词叠加；改完自动保存，下一条消息生效")
        : T("这条提示词只给「{label}」用，当前运行的是「{loaded}」，切过去才生效", { label: m.label, loaded: loadedLabel });
    }
    $("#sectHint").textContent = T("写入 [{section}] 段", { section: m.section });
    const editName = $("#editModelName");
    if (editName) editName.textContent = m.label || m.alias || m.role || "—";
    promptModel = m;
    const samplingHint = $("#samplingHint");
    if (samplingHint) samplingHint.title = T("该模型自己的段");
    const tmh = $("#thinkMaxHint");
    if (tmh) {
      tmh.style.color = "";
      tmh.textContent = T("0 = 不限；自动保存，应用并重启模型后生效");
    }
    if (window.ModelAssets && typeof window.ModelAssets.refreshTexts === "function") window.ModelAssets.refreshTexts(d, m);
    refreshHarnessSummary();
  }

  // 全局 harness 折叠条上的状态摘要；沙箱由 sandbox.js 单独更新。
  function refreshHarnessSummary() {
    const d = state.data;
    if (!d) return;
    const web = d.web || {};
    const chat = d.chat || {};
    const net = $("#harnessNet");
    if (net) net.textContent = T("联网：{state}", { state: web.enabled === false ? T("关") : T("开") });
    const sum = $("#harnessSum");
    if (sum) sum.textContent = T("摘要：{state}", { state: chat.summarize ? T("开") : T("关") });
    const dl = $("#harnessDownload");
    if (dl) dl.textContent = T("下载：{n} MB", { n: String(d.downloadMaxMb || 512) });
  }
  window.refreshHarnessSummary = refreshHarnessSummary;

  let promptTimer = null;

  async function savePrompt(silent) {
    if (!promptModel) return;
    const text = $("#sModelPrompt").value;
    try {
      const r = await fetch("/api/model-prompt", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role: promptModel.role, text }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      promptModel.system_prompt = text.trim();
      $("#promptHint").style.color = "";
      $("#promptHint").textContent = T("已保存 · {time}（{size}）", {
        time: new Date().toLocaleTimeString(),
        size: text.trim() ? T("{n} 字", { n: text.trim().length }) : T("已清空"),
      });
    } catch (e) {
      $("#promptHint").style.color = "var(--red)";
      $("#promptHint").textContent = T("保存失败：{msg}", { msg: e.message });
    }
  }

  // 思考长度上限：输入停手后自动保存到模型卡（不再有单独「保存上限」按钮）。
  // 它仍是启动参数，所以保存后要明确提示「待应用并重启」，不自动重启模型。
  let thinkMaxTimer = null;
  async function saveThinkMax(role, rawValue) {
    const owner = role || (promptModel && promptModel.role);
    const hint = $("#thinkMaxHint");
    if (!owner) return;
    const raw = String(rawValue == null ? ($("#sThinkMax") ? $("#sThinkMax").value : "") : rawValue).trim();
    const t = raw === "" ? 0 : Number(raw);
    const stillOwner = () => !!(promptModel && promptModel.role === owner);
    if (!Number.isInteger(t) || t < 0 || t > 65536) {
      if (hint && stillOwner()) {
        hint.style.color = "var(--red)";
        hint.textContent = T("思考长度上限需为 0–65536 的整数（0=不限），未保存");
      }
      return;
    }
    try {
      const r = await fetch("/api/model/request-params", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: owner, think_max_tok: t }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      if (stillOwner()) {
        promptModel.think_max_tok = t;
        if (hint) {
          hint.style.color = "";
          hint.textContent = T("已自动保存 · {time}；应用并重启模型后生效", { time: new Date().toLocaleTimeString() });
        }
      }
    } catch (e) {
      if (hint && stillOwner()) {
        hint.style.color = "var(--red)";
        hint.textContent = T("保存失败：{msg}", { msg: e.message });
      }
    }
  }

  const thinkMaxEl = $("#sThinkMax");
  if (thinkMaxEl) {
    thinkMaxEl.addEventListener("input", () => {
      if (!promptModel) return;
      const role = promptModel.role;
      const value = thinkMaxEl.value;
      const hint = $("#thinkMaxHint");
      if (hint) {
        hint.style.color = "var(--amber)";
        hint.textContent = T("未保存…（停手一会儿会自动保存）");
      }
      clearTimeout(thinkMaxTimer);
      thinkMaxTimer = setTimeout(() => saveThinkMax(role, value), 900);
    });
    thinkMaxEl.addEventListener("blur", () => {
      if (!promptModel) return;
      const role = promptModel.role;
      clearTimeout(thinkMaxTimer);
      saveThinkMax(role, thinkMaxEl.value);
    });
    thinkMaxEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); thinkMaxEl.blur(); }
    });
  }

  let nameTimer = null;
  async function saveName(silent) {
    if (!promptModel) return;
    const name = $("#sModelName").value.trim();
    try {
      const r = await fetch("/api/model-name", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role: promptModel.role, name }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      promptModel.display_name = name;
      $("#nameHint").style.color = "";
      $("#nameHint").textContent = name
        ? T("已保存 · 对话里显示为「{name}」", { name: name })
        : T("已清空 · 对话里用模型 id（{id}）", { id: (promptModel.alias || promptModel.label) });
    } catch (e) {
      $("#nameHint").style.color = "var(--red)";
      $("#nameHint").textContent = T("保存失败：{msg}", { msg: e.message });
    }
  }

  $("#sModelName").addEventListener("input", () => {
    $("#nameHint").style.color = "var(--amber)";
    $("#nameHint").textContent = T("未保存…（停手一会儿会自动存）");
    clearTimeout(nameTimer);
    nameTimer = setTimeout(() => saveName(true), 800);
  });
  $("#sModelName").addEventListener("blur", () => {
    clearTimeout(nameTimer);
    saveName(true);
  });

  $("#sModelPrompt").addEventListener("input", () => {
    $("#promptHint").style.color = "var(--amber)";
    $("#promptHint").textContent = T("未保存…（停手一会儿会自动存）");
    clearTimeout(promptTimer);
    promptTimer = setTimeout(() => savePrompt(true), 900);
  });
  $("#sModelPrompt").addEventListener("blur", () => {
    clearTimeout(promptTimer);
    savePrompt(true);
  });

  // 保存失败一律回填成服务端已知值：
  // 以前 webRender / webSearxng / webCustomApi / 摘要开关等失败后只 alert，
  // 控件还停在没写进去的新值上，看起来像保存成功了。
  function revertChatCfgFromState() {
    const chat = (state.data && state.data.chat) || {};
    $("#sumOn").checked = !!chat.summarize;
    $("#sumThreshold").value = Math.round((chat.sum_threshold || 0.75) * 100);
    $("#sumKeep").value = chat.sum_keep || 4;
    renderFormTextsFromState();
  }

  async function saveChatCfg(patch) {
    try {
      const r = await fetch("/api/chat/config", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      state.data.chat = j;
      renderFormTextsFromState();
    } catch (err) {
      revertChatCfgFromState();
      alert(T("保存失败：{msg}", { msg: err.message }));
    }
  }

  $("#sumOn").addEventListener("change", (e) => saveChatCfg({ summarize: e.target.checked }));
  $("#sumThreshold").addEventListener("change", (e) => saveChatCfg({ sum_threshold: (Number(e.target.value) || 75) / 100 }));
  $("#sumKeep").addEventListener("change", (e) => saveChatCfg({ sum_keep: Number(e.target.value) || 4 }));

  function revertWebFromState() {
    const web = (state.data && state.data.web) || {};
    $("#webRender").value = web.render || "auto";
    $("#webSiteApi").checked = !!web.site_api;
    $("#webFallbackSearch").checked = !!web.search_fallback;
    const wj = $("#webJina"); if (wj) wj.checked = web.jina !== false;
    const wp = $("#webProxy"); if (wp) wp.checked = !!web.use_system_proxy;
    const wsx = $("#webSearxng"); if (wsx) wsx.value = web.searxng || "";
    const wca = $("#webCustomApi"); if (wca) wca.value = web.custom_api || "";
    if (window.TLSelect && typeof window.TLSelect.sync === "function") {
      const wr = $("#webRender");
      if (wr) window.TLSelect.sync(wr);
    }
    renderFormTextsFromState();
  }

  async function saveWeb(patch) {
    try {
      const r = await fetch("/api/web/config", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      state.data.web = j;
      renderFormTextsFromState();
    } catch (err) {
      revertWebFromState();
      alert(T("保存失败：{msg}", { msg: err.message }));
    }
  }

  $("#webRender").addEventListener("change", (e) => saveWeb({ render: e.target.value }));
  $("#webSiteApi").addEventListener("change", (e) => saveWeb({ site_api: e.target.checked }));
  $("#webFallbackSearch").addEventListener("change", (e) => saveWeb({ search_fallback: e.target.checked }));
  $("#webJina").addEventListener("change", (e) => saveWeb({ jina: e.target.checked }));
  $("#webProxy").addEventListener("change", (e) => saveWeb({ use_system_proxy: e.target.checked }));
  const wsxEl = $("#webSearxng");
  if (wsxEl) wsxEl.addEventListener("change", (e) => saveWeb({ searxng: e.target.value.trim() }));
  const wcaEl = $("#webCustomApi");
  if (wcaEl) wcaEl.addEventListener("change", (e) => saveWeb({ custom_api: e.target.value.trim() }));

  $("#btnSavePrompt").addEventListener("click", () => {
    clearTimeout(promptTimer);
    savePrompt(false);
  });

  function paintRange() {
    const r = $("#nglRange");
    const pct = (Number(r.value) / Number(r.max)) * 100;
    r.style.setProperty("--fill", pct + "%");
  }

  const parallelInputEl = $("#parallel");
  if (parallelInputEl) parallelInputEl.addEventListener("input", updateParallelHint);
  const ctxInputEl = $("#ctx");
  if (ctxInputEl) ctxInputEl.addEventListener("input", updateParallelHint);
