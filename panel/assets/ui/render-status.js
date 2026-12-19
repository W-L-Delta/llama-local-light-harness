// render-status.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // 一键推荐只写配置、尚未重启。提示由 state.applyNote 驱动，不能再由 recApply
  // 一次性写死 DOM 后没人清理；应用/重启成功或切卡时清掉，轮询和语言切换都按状态重画。
  const APPLY_NOTE_DEFAULT = "改动写入 llama.conf.ini 后重启服务";
  const APPLY_NOTE_RECOMMEND = "一键推荐已写入（未重启）；点「应用并重启」生效";
  const APPLY_DONE_KINDS = new Set(["apply", "restart", "pool-apply", "pool-restart"]);

  function renderApplyNote() {
    const el = $("#applyNote");
    if (!el) return;
    el.textContent = T(state && state.applyNote === "recommend"
      ? APPLY_NOTE_RECOMMEND : APPLY_NOTE_DEFAULT);
  }

  function setApplyNote(value) {
    if (!state) return;
    state.applyNote = value === "recommend" ? "recommend" : "";
    renderApplyNote();
  }

  function clearApplyNoteAfterJob(kind, ok) {
    if (ok && APPLY_DONE_KINDS.has(String(kind || ""))) setApplyNote("");
  }

  function renderStatus() {
    const d = state.data;
    if (!d) return;
    renderApplyNote();
    const job = d.job || {};
    const busy = !!job.running;
    const poolInfo = d.pool || {};
    const poolInstList = Object.values(poolInfo.instances || {});
    const poolUp = poolInstList.filter((x) => x.running).length;
    const poolMode = !!poolInfo.enabled && poolInstList.length > 0;
    const pill = $("#pill");
    pill.className = "pill";
    if (busy) { pill.classList.add("busy"); pill.textContent = T("加载中"); }
    else if (poolMode) {
      // 常驻模式下 8080 本来就是停的，不能用它的 health 判断「运行中」
      pill.classList.add(poolUp ? "on" : "off");
      pill.textContent = poolUp ? T("常驻 {on}/{total}", { on: poolUp, total: poolInstList.length }) : T("常驻：实例未启动");
      pill.title = poolInstList.map((x) => (x.running ? "● " : "○ ") + x.role + " :" + x.port).join("\n");
    }
    else if (d.running) { pill.classList.add("on"); pill.textContent = T("运行中"); }
    else { pill.classList.add("off"); pill.textContent = T("已停止"); }

    $("#subPath").textContent = d.root;
    $("#footConf").textContent = d.conf;

    const loaded = d.loaded;
    // 状态卡：单模型显示当前模型；多模型常驻显示实例概况
    const poolNow = d.pool || {};
    if (poolNow.enabled) {
      const list = Object.values(poolNow.instances || {});
      const on = list.filter((x) => x.running);
      $("#loadedName").textContent = T("多模型常驻");
      $("#loadedAlias").textContent = T("{on}/{total} 个实例运行中", { on: on.length, total: list.length });
      $("#loadedAlias").title = list.map((x) => (x.running ? "● " : "○ ") + x.label + " :" + x.port).join("\n");
    } else {
      const key = loaded
        ? Object.keys(d.models || {}).find((k) => (d.models[k] || {}).alias === loaded.id)
        : "";
      $("#loadedName").textContent = loaded
        ? ((key && d.models[key].label) || loaded.id)
        : (d.running ? T("加载中…") : T("未运行"));
      $("#loadedAlias").textContent = loaded ? loaded.id : "—";
      $("#loadedAlias").title = "";
    }
    $("#fCtx").textContent = loaded && loaded.n_ctx ? fmtNum(loaded.n_ctx) : "—";
    // 并发会话：每个槽可同时回答一个会话；每会话上下文 = 总上下文 / 并发槽（llama.cpp 的 -c 是总量）
    const parEl = $("#fParallel");
    if (parEl) {
      if (poolNow.enabled) {
        const runningNow = Object.values(poolNow.instances || {}).filter((x) => x.running);
        if (runningNow.length) {
          parEl.textContent = T("按实例");
          parEl.title = runningNow.map((x) => {
            const card = Object.values(d.models || {}).find((m) => m && m.role === x.role) || {};
            const par = Math.max(1, Number(card.parallel) || 1);
            return (x.label || x.role) + " · " + T("{n} 个", { n: par });
          }).join("\n");
        } else {
          parEl.textContent = "—";
          parEl.title = "";
        }
      } else {
        const liveKey = loaded
          ? Object.keys(d.models || {}).find((k) => (d.models[k] || {}).alias === loaded.id)
          : "";
        const liveCard = liveKey ? (d.models[liveKey] || {}) : {};
        const par = Math.max(1, Number(liveCard.parallel) || 1);
        // /v1/models 的 meta.n_ctx 是每槽上下文（llama.cpp 把 -c 总量分给 parallel 个槽），
        // 这里直接显示它，不再除一次。
        const slotCtx = loaded && loaded.n_ctx ? Number(loaded.n_ctx) : 0;
        parEl.textContent = loaded
          ? (par > 1 ? T("{n} 槽 · 每会话 {ctx}", { n: par, ctx: fmtNum(slotCtx) }) : T("单会话"))
          : "—";
        parEl.title = loaded
          ? T("同一模型可同时在 {n} 个会话中回答；每会话上下文 = 总上下文 / 并发槽", { n: par })
          : "";
      }
    }
    $("#fQuant").textContent = loaded ? `${loaded.ftype || "?"} / ${loaded.n_params ? (loaded.n_params / 1e9).toFixed(2) + "B" : "?"}` : "—";
    $("#fPid").textContent = d.pid || "—";
    $("#fTps").textContent = d.last_eval ? `${d.last_eval.tps} tok/s` : "—";
    $("#uptime").textContent = d.uptime ? T("已运行 {uptime}", { uptime: fmtUptime(d.uptime) }) : "";

    if (d.gpu) {
      const pct = Math.min(100, Math.round(d.gpu.used_mb / d.gpu.total_mb * 100));
      $("#gpuName").textContent = PRIVACY ? T("本机 GPU") : d.gpu.name;
      $("#gpuVal").textContent = PRIVACY ? T("已隐藏") : `${d.gpu.used_mb} / ${d.gpu.total_mb} MiB (${pct}%)`;
    applyPrivacy();
      const bar = $("#gpuBar");
      const seg = $("#gpuSeg");
      const legend = $("#gpuLegend");
      const poolSeg = (d.pool && d.pool.enabled) ? Object.values(d.pool.instances || {}) : [];
      if (poolSeg.length && seg && legend) {
        // 多模型常驻：按实例画分段（实际显存拿不到时用配置估算）
        const colors = ["#4f9dff", "#2fbf8f", "#e0a33a", "#c76bff", "#ff7b72", "#6bd5e0"];
        bar.style.width = "0%";
        seg.innerHTML = "";
        legend.innerHTML = "";
        legend.style.display = "flex";
        let acc = 0;
        poolSeg.forEach((inst, i) => {
          const mb = inst.vram_measured_mb || inst.vram_mb || inst.vram_est_mb || 0;
          const label = (inst.vram_measured_mb || inst.vram_mb) ? "" : T("（估算）");
          // 同内存条：未运行的实例不占显存，只进图例，不进分段
          if (inst.running) {
            const w = Math.min(100 - acc, (mb / d.gpu.total_mb) * 100);
            if (w > 0) {
              const el = document.createElement("i");
              el.style.width = w + "%";
              el.style.background = colors[i % colors.length];
              el.title = inst.label + " · " + Math.round(mb) + " MiB" + label;
              seg.appendChild(el);
              acc += w;
            }
          }
          legend.insertAdjacentHTML("beforeend",
            '<span><b style="background:' + colors[i % colors.length] + '"></b>' +
            esc(inst.label) + " · " + Math.round(mb) + " MiB" + label +
            " · :" + inst.port + (inst.running ? "" : esc(T("（未运行）"))) + "</span>");
        });
        const rest = Math.max(0, 100 - acc);
        legend.insertAdjacentHTML("beforeend",
          '<span><b style="background:var(--line-strong)"></b>' + esc(T("其余/空闲 {pct}%", { pct: rest.toFixed(0) })) + "</span>");
      } else {
        if (seg) seg.innerHTML = "";
        if (legend) { legend.innerHTML = ""; legend.style.display = "none"; }
        bar.style.width = pct + "%";
      }
      bar.className = pct >= 97 ? "crit" : pct >= 88 ? "hot" : "";
    }

    if (d.memory && d.memory.total_gb) {
      const m = d.memory;
      const totalGb = Number(m.total_gb) || 0;
      const usedGb = Math.max(0, Math.min(totalGb, Number(m.used_gb) || 0));
      const cacheGb = Math.max(0, Math.min(totalGb - usedGb, Number(m.cached_gb) || 0));
      const freeGb = Math.max(0, totalGb - usedGb - cacheGb);
      const pct = Math.min(100, m.percent || (totalGb ? Math.round(usedGb / totalGb * 100) : 0));
      $("#ramVal").textContent = PRIVACY ? T("已隐藏") : `${usedGb} / ${totalGb} GB (${pct}%)`;
      const rb = $("#ramBar");
      const rseg = $("#ramSeg");
      const rlegend = $("#ramLegend");
      const ramPool = (d.pool && d.pool.enabled) ? Object.values(d.pool.instances || {}) : [];
      if (rseg && rlegend) {
        const colors = ["#4f9dff", "#2fbf8f", "#e0a33a", "#c76bff", "#ff7b72", "#6bd5e0"];
        const usedColor = pct >= 93
          ? "linear-gradient(90deg,#d9534f,#ef6b6b)"
          : pct >= 85 ? "linear-gradient(90deg,#d99a2b,#f0b64b)"
            : "linear-gradient(90deg,var(--accent-strong),var(--accent))";
        rseg.innerHTML = "";
        rlegend.innerHTML = "";
        rlegend.style.display = "flex";
        let racc = 0;
        const addSeg = (gb, color) => {
          if (!(gb > 0.05) || totalGb <= 0) return;
          const w = Math.min(100 - racc, gb / totalGb * 100);
          if (!(w > 0)) return;
          const el = document.createElement("i");
          el.style.width = w + "%";
          el.style.background = color;
          rseg.appendChild(el);
          racc += w;
        };
        const addLegend = (color, html) => rlegend.insertAdjacentHTML("beforeend",
          '<span><b style="background:' + color + '"></b>' + html + "</span>");
        let instGb = 0;
        // 常驻多实例：先画每个实例的 RSS（它们是「已用」的一部分）
        ramPool.forEach((inst, i) => {
          const mb = inst.ram_measured_mb || inst.ram_est_mb || 0;
          if (inst.running) { instGb += mb / 1024; addSeg(mb / 1024, colors[i % colors.length]); }
          addLegend(colors[i % colors.length],
            esc(inst.label) + " · " + Math.round(mb) + " MiB" +
            ((inst.ram_measured_mb || inst.ram_mb) ? "" : esc(T("（估算）"))) +
            " · :" + inst.port + (inst.running ? "" : esc(T("（未运行）"))));
        });
        const otherUsed = Math.max(0, usedGb - instGb);
        if (instGb > 0.05) {
          addSeg(otherUsed, usedColor);
          addLegend(usedColor, esc(T("其它已用 {gb} GB", { gb: otherUsed.toFixed(1) })));
        } else {
          addSeg(usedGb, usedColor);
          addLegend(usedColor, esc(T("已用 {gb} GB", { gb: usedGb.toFixed(1) })));
        }
        if (cacheGb > 0.05) {
          // 可回收缓存画斜纹：它是「能还回来」的内存，和已用区分开（mmap 的模型文件在这）
          const cacheBg = "repeating-linear-gradient(45deg,var(--line2) 0 3px,transparent 3px 6px)";
          addSeg(cacheGb, cacheBg);
          addLegend(cacheBg, esc(T("可回收缓存 {gb} GB", { gb: cacheGb.toFixed(1) })));
        }
        addLegend("var(--line-strong)", esc(T("空闲 {gb} GB", { gb: freeGb.toFixed(1) })));
        if (rb) { rb.style.width = "0%"; rb.className = ""; }
      } else if (rb) {
        rb.style.width = pct + "%";
        rb.className = pct >= 93 ? "crit" : pct >= 85 ? "hot" : "";
      }
      const procTxt = m.proc_gb ? T("llama-server 工作集 {gb} GB", { gb: m.proc_gb }) : "";
      const cacheTxt = cacheGb >= 1
        ? T("可回收缓存 {gb} GB：mmap 的模型文件算在这里，需要内存时会自动让出", { gb: cacheGb.toFixed(1) })
        : "";
      $("#ramProc").textContent = [procTxt, cacheTxt].filter(Boolean).join(" · ");
    }

    // Linux 版：面板由 systemd 守护，不要让操作者从页面里关掉
    if (d.platform === "linux") {
      const q = $("#btnQuit");
      if (q) q.style.display = "none";
    }
    const ka = d.keepalive || {};
    const kaKnown = ka.exists === true || ka.exists === false;
    const isLinux = d.platform === "linux";
    const kaBox = $("#keepalive");
    kaBox.checked = ka.enabled === true;
    kaBox.disabled = !kaKnown || (ka.exists === false && ka.installable !== true)
      || ka.readonly === true;
    const nextVal = $("#fNextRun");
    const nextRow = nextVal && nextVal.closest ? nextVal.closest(".fact") : null;
    if (isLinux) {
      // Linux 保活 = 独立的 systemd user timer（每 3 分钟 --ensure），服务本身不自动重启
      if (nextRow) nextRow.style.display = "none";
      $("#fKeepalive").textContent = !kaKnown ? T("无法查询")
        : ka.exists === false ? ((ka.state === "not-installed" || ka.installable) ? T("未安装") : T("不可用"))
          : ka.enabled ? T("已启用") : T("已关闭");
      $("#kaWrap").title = ka.exists === false
        ? (ka.installable
          ? T("保活未安装：点击右侧开关会安装并启用 systemd timer")
          : T("systemd 保活单元 tlh-keepalive.timer 未安装或不可用：先跑 scripts/setup-linux.sh"))
        : T("保活：每 3 分钟检查一次 llama-server")
          + (ka.enabled ? T("（已启用）") : T("（未启用：systemctl --user enable --now tlh-keepalive.timer）"))
          + (ka.state ? T("\n当前状态：{state}", { state: ka.state }) : "");
    } else {
      if (nextRow) nextRow.style.display = "";
      $("#fKeepalive").textContent = ka.exists === false ? T("未注册")
        : !kaKnown ? T("无法查询") : (ka.enabled ? T("已启用") : T("已关闭"));
      nextVal.textContent = (kaKnown && ka.exists && ka.nextRun) ? ka.nextRun : "—";
      $("#kaWrap").title = ka.exists === false
        ? T("计划任务 tlh-keepalive 未注册")
        : T("保活：每 3 分钟检查一次 llama-server")
          + (ka.lastRun ? T("\n上次：{time}", { time: ka.lastRun }) : "")
          + (ka.nextRun ? T("\n下次：{time}", { time: ka.nextRun }) : "");
    }

    const JOB_TEXT = {
      apply: T("正在应用并重启…"), restart: T("正在重启…"), stop: T("正在停止…"),
      "pool-apply": T("正在重启常驻实例…"), "pool-restart": T("正在重启全部常驻实例…"),
      "pool-instance": T("正在启停常驻实例…"),
      "pool-off": T("正在恢复单实例 8080…"),
    };
    $("#jobState").textContent = busy ? (JOB_TEXT[job.kind] || T("处理中…")) : (job.started ? (job.ok ? T("上次操作成功") : T("上次操作失败")) : T("空闲"));
    $("#jobTime").textContent = busy ? job.elapsed + "s" : "";
    if (busy) state.jobNote = "";   // 新任务开始，上一次的「无任务」结果说明作废
    if (state.jobNote && !busy) {
      // 「应用并重启」没有后台任务的路径（常驻模式只写配置等）：把结果说明固定住，
      // 否则会被上一次 job 的旧输出（poll 每 2.5s 重写）盖掉。
      $("#jobLog").classList.remove("empty");
      $("#jobLog").textContent = state.jobNote;
      $("#jobLog").scrollTop = $("#jobLog").scrollHeight;
    } else if (job.output && job.output.length) {
      $("#jobLog").classList.remove("empty");
      $("#jobLog").textContent = job.output.join("\n");
      $("#jobLog").scrollTop = $("#jobLog").scrollHeight;
    }

    // 常驻模式下「重启/停止」是实例语义，按钮文案跟着变，避免误会成 8080
    const btnRestart = $("#btnRestart"), btnStop = $("#btnStop");
    if (btnRestart) {
      btnRestart.textContent = poolMode ? T("重启全部") : T("重启");
      btnRestart.title = poolMode ? T("逐个重启全部常驻实例（8080 单实例不参与）") : T("重启 llama-server");
    }
    if (btnStop) {
      btnStop.textContent = poolMode ? T("停止全部") : T("停止");
      btnStop.title = poolMode ? T("停掉全部常驻实例（常驻集合保留）") : T("停止 llama-server");
    }
    // 选中的是空槽（如清空后的 base）：没有模型文件，禁用「应用并重启 / 一键推荐」，
    // 免得点了才被后端拒（2026-12-13）
    const selCard = state.data && state.data.models ? state.data.models[state.selected] : null;
    const emptySel = !!(selCard && (selCard.empty || !selCard.exists));
    ["#btnApply", "#btnRestart", "#btnStop", "#btnTest"].forEach((s) => { $(s).disabled = busy; });
    ["#btnApply", "#btnRecommend"].forEach((s) => {
      const btn = $(s);
      if (!btn) return;
      btn.disabled = busy || emptySel;
      btn.title = emptySel ? T("这张卡是空槽，没有模型文件，不能应用启动参数") : "";
    });

  }

  function fmtUptime(sec) {
    if (sec < 60) return T("{n} 秒", { n: sec });
    if (sec < 3600) return T("{n} 分钟", { n: Math.floor(sec / 60) });
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
    return T("{h} 小时 {m} 分", { h, m });
  }

  // 隐私模式（截图分享用）：地址加 ?privacy=1
  const PRIVACY = (() => {
    try { return new URLSearchParams(location.search).get("privacy") === "1"; } catch (e) { return false; }
  })();
  function applyPrivacy() {
    if (!PRIVACY) return;
    const set = (sel, txt) => { const el = document.querySelector(sel); if (el) el.textContent = txt; };
    const hide = (sel) => { const el = document.querySelector(sel); if (el) el.style.visibility = "hidden"; };
    set("#subPath", "—");
    set("#gpuName", T("本机 GPU"));
    set("#gpuVal", T("已隐藏"));
    set("#ramVal", T("已隐藏"));
    set("#ramProc", "");
    document.querySelectorAll(".hint").forEach((el) => {
      if (/rtx|geforce|gtx|radeon/i.test(el.textContent || "")) el.textContent = "";
    });
    set("#fPid", "—");
    set("#fTps", "—");
    // 进程号、最近日志速度也属于本机数据
    document.querySelectorAll(".metric .v, .kv .v").forEach((el) => {
      if (/^\d+$/.test((el.textContent || "").trim())) el.textContent = "—";
    });
    document.querySelectorAll("textarea,input").forEach((el) => {
      if (el.id === "sModelPrompt" && el.value) { el.value = T("（隐私模式已隐藏）"); }
    });
  }

  // ---------------- 调参参考（按本机 + 当前模型动态生成） ----------------
  let tipsLast = null;
  let tipsSeq = 0;
  const TIP_TEXT = {
    no_model: "未选择模型。",
    no_gpu: "未检测到可用 NVIDIA 显卡；以下建议只适用于 CPU 推理。",
    ngl_all: "-ngl 已是全部 {layers} 层上 GPU；再往上加没有收益，往下调通常省不了多少显存、却会明显掉速度。",
    ngl_partial: "-ngl 当前只 {ngl}/{layers} 层上 GPU；显存有余量时优先提高它，接近上限时再考虑降低（速度会掉）。",
    ngl_unknown: "模型层数未知；先按当前值和实测显存调整。",
    vram_high: "显存已用 {used}/{total} MiB（{pct}%）；优先降 ctx 或 KV 量化，再考虑降 ngl / 换量化。",
    vram_headroom: "显存还有余量（约 {free}/{total} MiB）；可以尝试提高 ngl 或上下文，再用测速验证。",
    ctx_over_train: "上下文 {ctx} 超过模型训练上下文 {train}；建议降到 {train} 以内。",
    ctx_large: "当前上下文 {ctx} tokens，KV 估算约 {kv} MiB（混合注意力只算全注意力层）；长上下文先看 KV 占用。",
    kv_quant: "当前 KV 估算约 {kv} MiB（{ctk}/{ctv}）；显存紧张可试 q8_0→q4_0，质量略降。",
    kv_low: "KV 已经是 {ctk}/{ctv}，继续压缩空间有限；优先降 ctx。",
    flash_off: "Flash Attn 关闭；llama.cpp 支持时开启通常更省显存、更快。",
    moe_hint: "检测到 MoE（{experts} experts）；可试 --n-cpu-moe 把专家放内存，显存降、速度也会降。",
    moe_active: "已启用 CPU MoE（--cpu-moe / --n-cpu-moe）：专家在 CPU，优先保证注意力层在 GPU。",
    parallel: "并发 {parallel} × 每会话 ctx = 总上下文 {ctx}；并发越高总 KV 越大。",
    engram_mode_unset: "检测到 Engram 表（{size} GB），但 `engram_mode` 没配：现在按普通权重估算；设为 ssd / ram / vram 后预算才分开。",
    engram_ssd: "Engram 表按 SSD 分页（{size} GB）：显存/内存都不计整张表，只留 {cache} MiB 行缓存（OS page cache 另算）。",
    engram_ram: "Engram 表常驻内存（{size} GB）：内存预算已加回。",
    engram_vram: "Engram 表常驻显存（{size} GB）：显存预算已加回，可能放不下；放不下会启动失败，建议改 SSD / 内存。",
    bench: "最近一次测速：{tps} tok/s（短文本单次测速，实测深度约 {depth} tokens；不代表长上下文速度）。",
    recommend_hint: "需要按用途 / 质量 / 并发重算一套具体数值：点右上角「一键推荐」。",
  };
  const TIP_META = "本机 {gpu} · 显存已用 {used}/{total} MiB · {model} · ngl {ngl}/{layers} · ctx {ctx}";

  function renderTips(data) {
    tipsLast = data;
    const meta = $("#tipsMeta");
    const list = $("#tipsList");
    if (!meta || !list) return;
    const f = (data && data.facts) || {};
    meta.textContent = T(TIP_META, {
      gpu: f.gpu || T("未检测到"),
      used: f.vram_used || 0,
      total: f.vram_total || 0,
      model: f.model || f.label || "—",
      ngl: f.ngl ?? "—",
      layers: f.layers || "—",
      ctx: f.ctx || "—",
    });
    list.replaceChildren();
    const items = (data && data.items) || [];
    if (!items.length) {
      const row = document.createElement("div");
      row.className = "tip-row tip-info";
      row.textContent = T("暂无额外建议；先选一个模型。");
      list.appendChild(row);
      return;
    }
    items.forEach((it) => {
      const text = TIP_TEXT[it.code] || it.code;
      const row = document.createElement("div");
      row.className = "tip-row tip-" + (it.level || "info");
      const dot = document.createElement("span");
      dot.className = "tip-dot";
      dot.textContent = it.level === "warn" ? "▲" : (it.level === "ok" ? "●" : "•");
      const body = document.createElement("span");
      body.textContent = T(text, it.values || {});
      row.appendChild(dot); row.appendChild(body);
      list.appendChild(row);
    });
  }

  async function refreshTips() {
    if (!state || !state.selected) return;
    const seq = ++tipsSeq;
    try {
      const data = await api("/api/tuning-reference?role=" + encodeURIComponent(state.selected), { cache: "no-store" });
      if (seq !== tipsSeq) return;
      renderTips(data);
    } catch (e) {
      if (seq !== tipsSeq) return;
      const meta = $("#tipsMeta");
      if (meta) meta.textContent = T("读取本机参考失败：{msg}", { msg: e.message });
    }
  }

  window.renderTips = renderTips;
  window.refreshTips = refreshTips;
