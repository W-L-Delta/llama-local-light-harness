// recommend.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 一键推荐（按卡） ----------------
  const recMask = document.createElement("div");
  recMask.className = "rec-mask";
  recMask.innerHTML = '<div class="rec-dlg">'
    + '<div class="rec-h"><span data-i18n="一键推荐">一键推荐</span><span class="hint" id="recTitle"></span>'
    + '<span class="spacer"></span><button class="ghost" data-rec-close="1" data-i18n="关闭窗口">关闭窗口</button></div>'
    + '<div class="rec-b" id="recBody"></div><div class="rec-f" id="recFoot"></div></div>';
  document.body.appendChild(recMask);
  let recData = null;

  const REC_PURPOSES = [["chat", "聊天"], ["code", "代码"], ["longtext", "长文"], ["translate", "翻译"], ["rp", "角色/创意"]];
  const KV_TYPES = ["f16", "bf16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl"];
  const REC_KV = ["auto", ...KV_TYPES];
  const REC_SESSIONS = [1, 2, 3, 4, 5, 6, 7, 8];
  const REC_SAMPLING = ["temp", "top_p", "top_k", "min_p", "presence_penalty",
                        "frequency_penalty", "repeat_penalty", "repeat_last_n", "dry_multiplier"];
  let recLast = null;     // 上一次问卷答案，用于「返回修改」
  let recTune = null;     // /api/tune/status：当前卡的精调状态/过期信息
  let recTuneTimer = null;
  let recTuneToken = 0;

  function recClose() {
    recMask.classList.remove("show");
    recData = null;
    if (recTuneTimer) { clearTimeout(recTuneTimer); recTuneTimer = null; }
    recTuneToken++;
  }
  recMask.addEventListener("click", (e) => {
    if (e.target === recMask || e.target.closest("[data-rec-close]")) recClose();
  });

  function recCard() {
    const ms = (state.data && state.data.models) || {};
    return ms[state.selected] || {};
  }

  // ---------------- 自动精调（实测） ----------------
  function recTuneStopPoll() {
    if (recTuneTimer) { clearTimeout(recTuneTimer); recTuneTimer = null; }
  }

  function recTuneHtml() {
    const st = recTune || {};
    const ov = st.overview || {};
    const running = !!st.running;
    const tune = ov.tuned || null;
    const last = ov.last_tune || null;
    let status = "";
    if (running) {
      status += '<div class="hint">' + esc(T("正在精调：{phase}（已测 {used}/{max}）", {
        phase: st.phase || "…", used: st.used || 0, max: st.max_candidates || 0,
      })) + "</div>";
      const tail = (st.log || []).slice(-3).join("\n");
      if (tail) status += '<pre class="hint" style="white-space:pre-wrap;max-height:72px;overflow:auto;margin:4px 0">' + esc(tail) + "</pre>";
      status += '<button class="btn" id="recTuneCancel" type="button">' + esc(T("取消精调")) + "</button>";
    } else if (tune) {
      const accepted = tune.accepted !== false;
      const tuneStatus = T(accepted ? "已采纳" : "已保留公式基线");
      status += '<div class="hint">' + esc(T("上次精调：{build} · 中位提速 {delta}% · {status}", {
        build: tune.build || "—", delta: (tune.delta_pct || 0), status: tuneStatus,
      })) + "</div>";
      if (ov.stale) {
        const reasons = (ov.stale_reasons || []).map(esc).join("；");
        status += '<div style="color:var(--amber)">' + esc(T("精调结果可能过期：{reasons}", { reasons })) + "</div>";
      }
    } else if (last && last.accepted === false) {
      status += '<div class="hint">' + esc(T("上次尝试未采纳：{reason}", { reason: last.reason || "" })) + "</div>";
    }
    if (st.error) status += '<div style="color:var(--amber)">' + esc(T("精调失败：{msg}", { msg: st.error })) + "</div>";
    let buttons = "";
    if (!running) {
      buttons += '<button class="btn" id="recTuneStart" type="button">'
        + esc(tune ? T("重新精调") : T("开始精调")) + "</button>";
      if (tune && ov.has_baseline) {
        buttons += ' <button class="btn ghost" id="recTuneRevert" type="button">'
          + esc(T("回退公式基线")) + "</button>";
      }
    }
    return '<div class="rec-why" style="margin-top:10px"><b>' + esc(T("自动精调（实测）")) + "</b>"
      + '<div class="hint">' + esc(T("实测 3 类场景（短问答 / 长上下文 / 工具调用）；赢家领先 >4% 才写回")) + "</div>"
      + status + '<div style="margin-top:6px">' + buttons + "</div></div>";
  }

  function recRenderTune() {
    const el = $("#recTune");
    if (!el) return;
    el.innerHTML = recTuneHtml();
    const start = $("#recTuneStart");
    if (start) start.onclick = recTuneStart;
    const cancel = $("#recTuneCancel");
    if (cancel) cancel.onclick = recTuneCancel;
    const revert = $("#recTuneRevert");
    if (revert) revert.onclick = recTuneRevert;
  }

  async function recLoadTune() {
    if (!recMask.classList.contains("show")) return;
    const token = ++recTuneToken;
    const wasRunning = !!(recTune && recTune.running);
    try {
      const st = await api("/api/tune/status?model=" + encodeURIComponent(state.selected));
      if (token !== recTuneToken) return;
      recTune = st;
      recRenderTune();
      if (wasRunning && !st.running) {
        // 精调结束后刷新卡片状态；搜索/精调可能已写回，重新给一次建议
        await refresh();
        if (recMask.classList.contains("show")) await recReprobe();
      }
      recTuneStopPoll();
      if (st.running) recTuneTimer = setTimeout(recLoadTune, 1500);
    } catch (e) { /* 轮询失败保留旧状态 */ }
  }

  async function recTuneStart() {
    const answers = recLast || {};
    const reserve = (answers.ram_reserve_gb === undefined || answers.ram_reserve_gb === "") ? 3 : answers.ram_reserve_gb;
    if (!confirm(T("精调会短暂停止正在运行的服务以释放显存，结束后恢复；期间请勿聊天。继续？"))) return;
    try {
      const r = await api("/api/tune/start", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: state.selected, ram_reserve_gb: reserve }),
      });
      recTune = r.state || null;
      toast(T("精调已开始"));
      recRenderTune();
      recTuneStopPoll();
      recTuneTimer = setTimeout(recLoadTune, 800);
    } catch (e) {
      toast(e.message, true);
      recLoadTune();
    }
  }

  async function recTuneCancel() {
    try {
      const r = await api("/api/tune/cancel", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      recTune = r.state || recTune;
      recRenderTune();
    } catch (e) { toast(e.message, true); }
  }

  async function recTuneRevert() {
    if (!confirm(T("回退公式基线会写回精调前的参数并清除精调标记，继续？"))) return;
    try {
      await api("/api/tune/revert", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: state.selected }),
      });
      await refresh();
      if (state.data) fillForm();
      toast(T("已回退公式基线"));
      recLoadTune();
      if (recData) recReprobe();
    } catch (e) { toast(e.message, true); }
  }

  function recToggleLabel(el) {
    const box = el.closest(".rec-opt");
    if (box) box.classList.toggle("on", !!el.checked);
  }

  function recFormHtml(cur, m) {
    const sesOpts = REC_SESSIONS.map((v) => '<option value="' + v + '"'
      + (v === cur.sessions ? " selected" : "") + ">" + (v === 1 ? esc(T("1（单会话）")) : esc(T("{n} 个", { n: v }))) + "</option>").join("");
    const purposes = REC_PURPOSES.map(([v, l]) => '<label class="rec-opt' + (cur.purposes.indexOf(v) >= 0 ? " on" : "")
      + '"><input type="checkbox" name="recP" value="' + v + '"' + (cur.purposes.indexOf(v) >= 0 ? " checked" : "")
      + ">" + esc(T(l)) + "</label>").join("");
    const vDisabled = !m.vision_ok;
    return '<div class="rec-grid">'
      + '<div class="full"><div class="rec-q">' + esc(T("这张卡主要干什么（可多选）")) + '</div><div class="rec-opts">' + purposes + "</div></div>"
      + '<div class="full"><div class="rec-q">' + esc(T("显存 ↔ 质量：")) + '<b id="recQVal">' + cur.quality + "%</b>"
      + '<span class="hint">' + esc(T("（往右更准但更吃显存，往左更省显存）")) + "</span></div>"
      + '<input type="range" id="recQuality" min="0" max="100" step="5" value="' + cur.quality + '" style="width:100%"></div>'
      + '<div><div class="rec-q">' + esc(T("每个会话上下文")) + '</div>'
      + '<input type="number" id="recCtx" min="512" max="1048576" step="1024" value="' + esc(String(cur.ctx_per)) + '">'
      + '<div class="chips" style="margin-top:6px">' + TLRecCtx.chipsHtml(m.ctx_train) + '</div>'
      + '<div class="hint" style="margin-top:4px">' + esc(m.ctx_train ? T("模型原生上下文上限：{ctx}", { ctx: TLRecCtx.label(m.ctx_train) }) : T("读不到 GGUF 原生上下文，档位提供 8K–1M")) + '</div>'
      + '<div class="hint" id="recCtxWarn" style="display:none;color:var(--amber)" aria-live="polite"></div></div>'
      + '<div><div class="rec-q">' + esc(T("同时开几个会话")) + '</div><select id="recSessions">' + sesOpts + "</select></div>"
      + '<div><div class="rec-q">' + esc(T("系统内存预留（GB）")) + '</div>'
      + '<input type="number" id="recRamReserve" min="0" max="256" step="1" value="'
      + esc(String(cur.ram_reserve_gb === undefined ? 3 : cur.ram_reserve_gb)) + '">'
      + '<div class="hint">' + esc(T("默认 3 GB；留给系统和其他程序，CPU 专家预算会先扣掉它")) + "</div></div>"
      + '<div><div class="rec-q">' + esc(T("显存不够时")) + '</div><label class="rec-row"><input type="checkbox" id="recOffload"'
      + (cur.offload ? " checked" : "") + "> " + esc(T("允许溢出到内存（慢一点但跑得起来）")) + "</label></div>"
      + '<div><div class="rec-q">' + esc(T("能力开关")) + '</div><div class="rec-opts">'
      + '<label class="rec-opt' + (cur.vision && !vDisabled ? " on" : "") + '"'
      + (vDisabled ? ' title="' + esc(visionReasonText(m.vision_reason) || T("没有可用投影")) + '"' : "")
      + '><input type="checkbox" id="recVision"' + (cur.vision && !vDisabled ? " checked" : "")
      + (vDisabled ? " disabled" : "") + "> " + esc(T("图片")) + "</label></div></div>"
      + '<div class="full"><details><summary class="rec-q" style="cursor:pointer">' + esc(T("高级：KV 量化 / extra_args")) + '</summary>'
      + '<div style="display:flex;gap:14px;flex-wrap:wrap;margin-top:8px">'
      + '<label class="rec-row">KV <select id="recKv">' + REC_KV.map((v) => '<option value="' + v + '"'
      + (v === cur.kv ? " selected" : "") + ">" + v + "</option>").join("") + "</select></label>"
      + '<label class="rec-row" style="flex:1">extra_args <input id="recExtra" value="' + esc(cur.extra)
      + '" style="flex:1;min-width:240px"></label></div></details></div>'
      + "</div>";
  }

  function bindRecForm() {
    document.querySelectorAll("#recBody .rec-opt input").forEach((el) => {
      el.addEventListener("change", () => recToggleLabel(el));
    });
    const q = $("#recQuality");
    if (q) q.addEventListener("input", () => { $("#recQVal").textContent = q.value + "%"; });
    const ctxInput = $("#recCtx"), ctxWarn = $("#recCtxWarn");
    const syncCtxWarn = () => TLRecCtx.syncWarning(ctxInput, ctxWarn, recCard().ctx_train, T);
    if (ctxInput) ctxInput.addEventListener("input", syncCtxWarn);
    document.querySelectorAll("#recBody [data-rec-ctx]").forEach((b) => b.addEventListener("click", () => {
      if (ctxInput) { ctxInput.value = b.dataset.recCtx; syncCtxWarn(); }
    }));
    syncCtxWarn();
  }

  function bindRecPreview() {
    document.querySelectorAll("#recBody .rec-check input[type=checkbox]").forEach((el) => {
      el.addEventListener("change", () => {
        const label = el.closest(".rec-check")?.querySelector(".rec-check-label");
        if (label) label.textContent = T(el.checked ? "开" : "关");
      });
    });
  }

  function openRecommend() {
    const m = recCard();
    if (!m || !m.exists) { toast(T("先选一张有模型文件的卡"), true); return; }
    recTune = null;
    recTuneStopPoll();
    recTuneToken++;
    const cur = {
      purposes: ["chat"], quality: 60,
      ctx_per: Number(m.ctx) || 32768,
      sessions: Math.max(1, Math.min(8, Number(m.parallel) || 1)),
      ram_reserve_gb: 3,
      offload: true, vision: !!m.vision,
      kv: "auto", extra: m.extra_args || "",
    };
    $("#recTitle").textContent = (m.label || state.selected)
      + T("（{section}）", { section: m.section || state.selected });
    $("#recBody").innerHTML = recFormHtml(cur, m);
    $("#recFoot").innerHTML = '<span class="hint">' + esc(T("只写这张卡，不动别的卡；不会自动重启")) + '</span>'
      + '<span class="spacer"></span><button class="btn" id="recNext">' + esc(T("生成建议")) + "</button>";
    bindRecForm();
    $("#recNext").addEventListener("click", recAsk);
    recMask.classList.add("show");
    recLoadTune();
  }

  function recCollect() {
    const purposes = Array.from(document.querySelectorAll('input[name="recP"]:checked'))
      .map((x) => x.value);
    const visionEl = $("#recVision");
    return {
      purposes: purposes.length ? purposes : ["chat"],
      quality: Number($("#recQuality").value),
      ctx_per: Number($("#recCtx").value),
      sessions: Number($("#recSessions").value),
      ram_reserve_gb: (() => {
        const el = $("#recRamReserve");
        const v = el ? Number(el.value) : NaN;
        return (el && el.value !== "" && Number.isFinite(v)) ? v : 3;
      })(),
      offload: $("#recOffload").checked,
      vision: visionEl ? visionEl.checked : false,
      kv: $("#recKv").value,
      extra: $("#recExtra").value.trim(),
    };
  }

  const REC_SHOW = {
    vision: { true: "开", false: "关" },
    flash_attn: { on: "开", off: "关" },
    cpu_moe: { true: "开", false: "关" },
    engram_mode: { "": "不启用", ssd: "SSD 分页", ram: "内存", vram: "显存" },
  };
  function recShow(key, val) {
    const map = REC_SHOW[key];
    return (map && map[val] !== undefined) ? T(map[val]) : String(val);
  }

  function recFieldRow(key, label, kind, val, proposed) {
    // 「当前」列显示现在值；控件用建议值初始化（还能改）
    const init = (proposed === undefined || proposed === null || proposed === "") ? val : proposed;
    let ctl;
    if (kind === "number") {
      ctl = '<input type="number" data-rec-key="' + key + '" value="' + esc(init) + '">';
    } else if (kind === "kv") {
      ctl = '<select data-rec-key="' + key + '">' + KV_TYPES.map((t) => '<option' + (t === init ? " selected" : "") + ">" + t + "</option>").join("") + "</select>";
    } else if (kind === "fa") {
      ctl = '<select data-rec-key="' + key + '"><option' + (init !== "off" ? " selected" : "") + ">on</option><option" + (init === "off" ? " selected" : "") + ">off</option></select>";
    } else if (kind === "tools") {
      ctl = '<select data-rec-key="' + key + '">' + [["off", "关闭"], ["read", "只读"], ["write", "可写"], ["full", "可执行"]]
        .map(([v, l]) => '<option value="' + v + '"' + (v === init ? " selected" : "") + ">" + esc(T(l)) + "</option>").join("") + "</select>";
    } else if (kind === "engram") {
      ctl = '<select data-rec-key="' + key + '">'
        + [["", "不启用"], ["ssd", "SSD 分页"], ["ram", "内存"], ["vram", "显存"]]
          .map(([v, l]) => '<option value="' + v + '"' + (v === init ? " selected" : "") + ">" + esc(T(l)) + "</option>").join("")
        + "</select>";
    } else if (kind === "bool") {
      // 用标准左对齐复选框 + 随勾选变化的「开 / 关」标签；不要放进会被 width:108px
      // 放大的 .rec-table input 选择器里（Linux/Firefox 下曾出现居中的巨大勾选框）。
      const on = init === true || init === "true";
      ctl = '<label class="rec-check"><input type="checkbox" data-rec-key="' + key + '"'
        + ' aria-label="' + esc(label) + '"' + (on ? " checked" : "") + '>'
        + '<span class="rec-check-label">' + esc(T(on ? "开" : "关")) + "</span></label>";
    } else {
      ctl = '<input type="text" data-rec-key="' + key + '" value="' + esc(init) + '">';
    }
    const changed = String(proposed) !== String(val);
    return "<tr><td>" + label + "</td><td>" + esc(recShow(key, val)) + "</td><td"
      + (changed ? ' style="color:var(--accent)"' : "") + ">" + ctl + "</td></tr>";
  }

  // 「其它程序占显存」明细：进程名来自 nvidia-smi/进程表，不可信，一律 esc；
  // 拿不到名字时显示「PID n」，绝不把纯数字 PID 当程序名拼进 HTML
  function recForeignDetail(procs) {
    return (procs || []).slice(0, 3).map((x) => {
      const name = x && x.name ? esc(String(x.name)) : esc("PID " + ((x && x.pid) || "?"));
      const mb = (x && x.mb) || 0;
      return name + " " + esc(String(mb));
    }).join("、");
  }

  function renderRecPreview(r) {
    const b = r.budget || {};
    const foreignDetail = recForeignDetail(b.vram_foreign_procs);
    const p = r.proposed || {};
    const c = r.current || {};
    const rows = [
      ["n_gpu_layers", T("GPU 层数"), "number"],
      ...(Number(p.n_cpu_moe) > 0
        ? [["n_cpu_moe", T("专家放内存的层数（0=不启用）"), "number"]]
        : []),
      ...((Number(p.moe_cache_mib) > 0 || Number(c.moe_cache_mib) > 0)
        ? [["moe_cache_mib", T("MoE 专家 GPU 缓存（MiB，0=不启用）"), "number"]]
        : []),
      ...((p.moe_cache_cpu_share || c.moe_cache_cpu_share)
        ? [["moe_cache_cpu_share", T("MoE 缓存 CPU 份额（0~1，留空=默认）"), "text"]]
        : []),
      ["cpu_moe", T("专家全放内存"), "bool"],
      ...(p.engram_mode !== undefined
        ? [["engram_mode", T("Engram 位置"), "engram"]]
        : []),
      ["ctx_size", T("总上下文"), "number"],
      ["parallel", T("并发槽"), "number"],
      ...(p.ubatch_size !== undefined ? [["ubatch_size", "ubatch_size", "text"]] : []),
      ["cache_type_k", "KV K", "kv"],
      ["cache_type_v", "KV V", "kv"],
      ["flash_attn", "Flash Attn", "fa"],
      ["vision", T("视觉"), "bool"],
    ];
    const table = '<table class="rec-table"><thead><tr><th>' + esc(T("项")) + "</th><th>" + esc(T("当前")) + "</th><th>"
      + esc(T("建议（可改）")) + "</th></tr></thead><tbody>"
      + rows.map(([k, label, kind]) => recFieldRow(k, label, kind, c[k], p[k])).join("")
      + '<tr class="wide"><td>extra_args</td><td>' + esc(String(c.extra_args || "")) + "</td><td>"
      + '<input type="text" data-rec-key="extra_args" value="' + esc(String(p.extra_args || "")) + '"></td></tr>'
      + "</tbody></table>";
    const sampling = REC_SAMPLING.map((k) => k + " " + (p[k] || "—")).join(" · ");
    const fitsTxt = b.fits ? '<span style="color:#2fbf8f">' + esc(T("装得下")) + "</span>"
      : '<span style="color:var(--amber)">' + esc(T("装不下（会 OOM 或需要降配）")) + "</span>";
    const parts = r.parts || {};
    const modelParts = (parts.engram_mb || parts.mtp_mb || parts.mmproj_mb)
      ? '<br><span style="color:var(--dim2)">'
        + esc(T("模型构成：主干 {weights} MiB", { weights: parts.backbone_mb || 0 }))
        + (parts.engram_mb ? esc(T(" + Engram {mb}", { mb: parts.engram_mb })) : "")
        + (parts.mtp_mb ? esc(T(" + 草稿头 {mb}", { mb: parts.mtp_mb })) : "")
        + (parts.mmproj_mb ? esc(T(" + 投影 {mb}", { mb: parts.mmproj_mb })) : "")
        + esc(T(" = 合计 {mb} MiB", { mb: parts.total_mb || 0 }))
        + "</span>"
      : "";
    const budget = '<div class="rec-budget">'
      + T("显存：<b>{total}</b> MiB 总 · 其它实例占 {others} · 其它程序占 {foreign} · 预留 {reserve} → 可用 <b>{avail}</b> MiB", {
        total: b.vram_total_mb, others: b.vram_others_mb,
        foreign: (b.vram_foreign_mb || 0) + (foreignDetail ? "（" + foreignDetail + "）" : ""),
        reserve: b.reserve_mb, avail: b.available_mb,
      })
      + (b.vram_foreign_mb ? '<br><span style="color:var(--amber)">'
        + esc(T("检测到其它程序占用显存：推荐按当前状态给出，可能偏小；关掉后再点一次更准。")) + "</span>" : "")
      + '<br><span style="color:var(--dim2)">'
      + esc(T("预算按点击时的瞬时状态计算，结果受当时开着什么程序影响。"))
      + ' <button class="btn" id="recReprobe" type="button">' + esc(T("重新探测")) + "</button></span><br>"
      + T("本次占用（GPU 侧）：权重 {weights}/{weightsAll} + KV {kv}/{kvAll} + 缓冲 {buffer}", {
        weights: b.weights_gpu_mb, weightsAll: b.weights_mb, kv: b.kv_gpu_mb, kvAll: b.kv_mb, buffer: b.buffer_mb,
      })
      + (b.mmproj_mb ? T(" + 投影 {mb}", { mb: b.mmproj_mb }) : "")
      + (b.mtp_mb ? T(" + 草稿头 {mb}", { mb: b.mtp_mb }) : "")
      + (b.moe_cache_mib ? T(" + MoE 缓存 {mb}", { mb: b.moe_cache_mib }) : "")
      + (b.engram_gpu_mb ? T(" + Engram {mb}", { mb: b.engram_gpu_mb }) : "")
      + " = <b>" + b.peak_mb + "</b> MiB → " + fitsTxt
      + (b.gpu_share < 1 ? '<span style="color:var(--dim2)">' + esc(T("（GPU 份额 {pct}%）", { pct: Math.round(b.gpu_share * 100) })) + "</span>" : "")
      + (b.peak_mb > b.available_mb ? '<br><span style="color:var(--amber)">' + esc(T("超出 {mb} MiB", { mb: b.peak_mb - b.available_mb })) + "</span>" : "")
      + ((b.experts_ram_mb || 0) > 0
        ? '<br><span style="color:' + ((b.ram_spill_mb || 0) > 0 ? "var(--amber)" : "var(--dim2)") + '">'
          + esc(T("内存：CPU 侧专家约 {cpu} MiB / 可用 {room} MiB（总内存 {total} MiB − 已用 {used} MiB − 预留 {reserve} MiB）", {
            cpu: b.experts_ram_mb, room: b.ram_room_mb, total: b.ram_total_mb,
            used: b.ram_used_mb, reserve: b.ram_reserve_mb,
          }))
          + ((b.ram_spill_mb || 0) > 0
            ? esc(T("；超出 {spill} MiB，会走 mmap/SSD 页缓存（会变慢）", { spill: b.ram_spill_mb }))
            : "")
          + "</span>"
        : "")
      + modelParts
      + "<br>" + T("预计速度：<b>{tps}</b>（{src}）· 质量档：<b>{tier}</b>（经验值）", {
        tps: (r.estimate && r.estimate.tps) ? r.estimate.tps + " tok/s" : T("待实测"),
        src: esc(T((r.estimate && r.estimate.tps_src) || "")),
        tier: esc(T((r.estimate && r.estimate.quality_tier) || "未知")),
      })
      + ((r.estimate && r.estimate.params_b)
        ? ' · ' + esc(T("参数约 {n}B", { n: r.estimate.params_b })) : "")
      + "<br><span style=\"color:var(--dim2)\">" + esc(T("采样：{list}", { list: sampling })) + "</span>"
      + (r.gguf && r.gguf.ok ? "<br><span style=\"color:var(--dim2)\">" + esc(T("GGUF：{layers} 层 · {heads} 头 / KV {kv} · 训练上下文 {ctx}", {
          layers: r.gguf.layers, heads: r.gguf.heads, kv: r.gguf.heads_kv, ctx: r.gguf.ctx_train,
        })) + (r.gguf.experts ? esc(T(" · 专家 {n}", { n: r.gguf.experts })) : "") + "</span>" : "")
      + "</div>";
    const why = (r.reasons || []).length ? '<div class="rec-why">' + r.reasons.map(esc).join("<br>") + "</div>" : "";
    const notes = (r.notes || []).length ? '<div class="rec-notes">' + r.notes.map(esc).join("<br>") + "</div>" : "";
    if (r.gpu_missing) {
      // 探测不到显存：不给建议、不给写入，只解释原因
      $("#recBody").innerHTML = '<div class="rec-notes" style="margin-top:0">'
        + (r.notes || []).map(esc).join("<br>") + "</div>"
        + '<div class="rec-budget" style="margin-top:10px">' + T("当前配置保持不变：GPU 层数 {ngl} · 上下文 {ctx}", {
          ngl: esc(((r.current || {}).n_gpu_layers) || "—"),
          ctx: esc(((r.current || {}).ctx_size) || "—"),
        }) + "</div>";
      $("#recFoot").innerHTML = '<button class="btn ghost" id="recBack">' + esc(T("返回修改")) + "</button>"
        + '<span class="spacer"></span><span class="hint">' + esc(T("没有可写入的建议")) + "</span>";
      $("#recBack").addEventListener("click", recBackToForm);
      return;
    }
    $("#recBody").innerHTML = table + budget + why + notes + '<div id="recTune"></div>';
    bindRecPreview();
    const rb = $("#recReprobe");
    if (rb) rb.onclick = recReprobe;
    recRenderTune();
    $("#recFoot").innerHTML = '<button class="btn ghost" id="recBack">' + esc(T("返回修改")) + "</button>"
      + '<span class="spacer"></span>'
      + '<span class="hint">' + esc(T("只写配置，不重启")) + "</span>"
      + '<button class="primary" id="recApply">' + esc(T("写入这张卡")) + "</button>";
    $("#recBack").addEventListener("click", recBackToForm);
    $("#recApply").addEventListener("click", recApply);
  }

  function recBackToForm() {
    const cur = recLast || {
      purposes: ["chat"], quality: 60, ctx_per: 32768, sessions: 1, ram_reserve_gb: 3,
      offload: true, vision: false, kv: "auto", extra: "",
    };
    $("#recBody").innerHTML = recFormHtml(cur, recCard());
    bindRecForm();
    $("#recFoot").innerHTML = '<span class="hint">' + esc(T("只写这张卡，不动别的卡；不会自动重启")) + '</span>'
      + '<span class="spacer"></span><button class="btn" id="recNext">' + esc(T("生成建议")) + "</button>";
    $("#recNext").addEventListener("click", recAsk);
    $("#recTitle").textContent = (recCard().label || state.selected);
  }

  async function recAsk() {
    const answers = recCollect();
    recLast = answers;
    const btn = $("#recNext");
    if (btn) btn.disabled = true;
    try {
      const r = await api("/api/recommend", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: state.selected, answers }),
      });
      recData = r;
      renderRecPreview(r);
    } catch (e) {
      toast(e.message, true);
    } finally {
      const b = $("#recNext");
      if (b) b.disabled = false;
    }
  }

  async function recReprobe() {
    const btn = $("#recReprobe");
    if (btn) btn.disabled = true;
    try {
      const r = await api("/api/recommend", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: state.selected, answers: recLast || {} }),
      });
      recData = r;
      renderRecPreview(r);
    } catch (e) {
      toast(e.message, true);
    } finally {
      const b = $("#recReprobe");
      if (b) b.disabled = false;
    }
  }

  async function recApply() {
    const apply = {};
    document.querySelectorAll("[data-rec-key]").forEach((el) => {
      const k = el.dataset.recKey;
      apply[k] = el.type === "checkbox" ? (el.checked ? "true" : "false") : el.value;
    });
    const proposed = (recData && recData.proposed) || {};
    const card = ((state.data || {}).models || {})[state.selected] || {};
    const native = Number(card.ctx_train) || 0;
    const perCtx = Math.floor((Number(apply.ctx_size) || 0) / Math.max(1, Number(apply.parallel) || 1));
    if (TLRecCtx.over(perCtx, native)
        && !confirm(T("每会话上下文 {ctx} 超过模型原生上下文 {native}，可能出现质量下降、速度变慢或运行不稳定。", {
          ctx: TLRecCtx.label(perCtx), native: TLRecCtx.label(native),
        }) + "\n\n" + T("仍要写入这张卡吗？"))) return;
    // max_tokens 的入口已移到聊天输入区；一键推荐不能悄悄覆盖操作者在胶囊里改的上限。
    Object.keys(proposed).forEach((k) => { if (k !== "max_tokens" && apply[k] === undefined) apply[k] = proposed[k]; });
    // 兼容尚未重启的旧面板进程：旧 apply_recommend 在缺 max_tokens 时会回落到 16；
    // 先带上面板当前已知值，新后端的"缺省保留当前值"也会得到同一结果。
    if (apply.max_tokens === undefined) {
      const curModel = ((state.data || {}).models || {})[state.selected] || {};
      if (curModel.max_tokens != null) apply.max_tokens = curModel.max_tokens;
    }
    try {
      let r;
      try {
        r = await api("/api/recommend/apply", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: state.selected, apply }),
        });
      } catch (e) {
        // 推荐写入也走同一套冲突确认（额外启动参数优先）
        if (!(e && e.status === 409 && e.body && e.body.need_confirm)) throw e;
        if (!confirmExtraArgsConflicts(e.body.conflicts)) {
          toast(T("已取消：没有写入配置，也没有重启。"));
          return;
        }
        r = await api("/api/recommend/apply", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: state.selected, apply, force: true }),
        });
      }
      recClose();
      await refresh();
      if (state.data) fillForm();
      toast(T("已写入这张卡，点「应用并重启」后生效"));
      if (typeof setApplyNote === "function") setApplyNote("recommend");
      else $("#applyNote").textContent = T("一键推荐已写入（未重启）；点「应用并重启」生效");
    } catch (e) {
      toast(e.message, true);
    }
  }

  // 语言切换后：推荐弹窗开着的话按新语言重画（问卷页保留已选项，结果页直接用已有结果）
  function rerenderRecommendIfOpen() {
    if (!recMask.classList.contains("show")) return;
    if (recData) { renderRecPreview(recData); return; }
    try {
      const cur = recCollect();
      $("#recBody").innerHTML = recFormHtml(cur, recCard());
      bindRecForm();
      $("#recFoot").innerHTML = '<span class="hint">' + esc(T("只写这张卡，不动别的卡；不会自动重启")) + '</span>'
        + '<span class="spacer"></span><button class="btn" id="recNext">' + esc(T("生成建议")) + "</button>";
      $("#recNext").addEventListener("click", recAsk);
      $("#recTitle").textContent = (recCard().label || state.selected)
        + T("（{section}）", { section: recCard().section || state.selected });
    } catch (e) { /* 弹窗结构变了就保持原样，不打断操作者 */ }
  }

  $("#btnRecommend").addEventListener("click", openRecommend);
