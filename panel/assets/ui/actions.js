// actions.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 动作 ----------------
  function watchJob() {
    clearInterval(state.jobTimer);
    state.jobTimer = setInterval(async () => {
      try {
        const job = await api("/api/job");
        if (state.data) { state.data.job = job; renderStatus(); }
        if (!job.running) {
          clearInterval(state.jobTimer);
          await refresh();
          const doneText = {
            apply: T("模型已切换/参数已生效"),
            restart: T("服务已重启"),
            stop: T("服务已停止"),
            "pool-apply": T("常驻实例参数已生效"),
            "pool-restart": T("常驻实例已重启"),
            "pool-off": T("已恢复单实例 8080"),
          }[job.kind] || T("操作完成");
          if (job.ok) toast(T("完成：{text}", { text: doneText }));
          else toast(T("启动失败，请查看下方日志"), true);
        }
      } catch (e) { /* 轮询失败忽略 */ }
    }, 900);
  }

  async function doApply() {
    const payload = {
      model: state.selected,
      ngl: Number($("#ngl").value),
      ctx: Number($("#ctx").value),
      threads: Number($("#threads").value),
      threads_batch: $("#threadsBatch").value.trim(),
      batch_size: $("#batchSize").value.trim(),
      ubatch_size: $("#ubatchSize").value.trim(),
      cont_batching: $("#contBatching").checked,
      no_kv_offload: $("#noKvOffload").checked,
      no_op_offload: $("#noOpOffload").checked,
      mlock: $("#mlock").checked,
      no_mmap: $("#noMmap").checked,
      cpu_moe: $("#cpuMoe").checked,
      n_cpu_moe: $("#nCpuMoe").value.trim(),
      parallel: Number($("#parallel").value),
      ctk: $("#ctk").value,
      ctv: $("#ctv").value,
      flash_attn: $("#fa").checked,
      vision: $("#vision").checked,
      temp: $("#sTemp").value,
      top_p: $("#sTopP").value,
      top_k: $("#sTopK").value,
      min_p: $("#sMinP").value,
      presence_penalty: $("#sPres").value,
      frequency_penalty: $("#sFreq").value,
      repeat_penalty: $("#sRep").value,
      repeat_last_n: $("#sRepN").value,
      dry_multiplier: $("#sDry").value,
      seed: $("#sSeed").value,
      typical_p: $("#sTypical").value,
      n_predict: $("#sNPredict").value,
      xtc_probability: $("#sXtcP").value,
      xtc_threshold: $("#sXtcT").value,
      mirostat: $("#sMirostat").value,
      mirostat_tau: $("#sMirostatTau").value,
      mirostat_eta: $("#sMirostatEta").value,
      dry_base: $("#sDryBase").value,
      dry_allowed_length: $("#sDryAllowed").value,
      dry_penalty_last_n: $("#sDryLastN").value,
      max_tokens: $("#sMaxTok").value,
      extra_args: $("#extraArgs").value.trim(),
      mtp: $("#mtp").checked,
      mtp_model: $("#mtpModel").value.trim(),
    };
    const d = state.data || {};
    const pool = d.pool || {};
    const inst = (pool.instances || {})[state.selected] || null;
    const inPool = !!(pool.models || []).includes(state.selected);
    const poolMode = !!pool.enabled && (pool.models || []).length > 0;
    let tip;
    if (poolMode) {
      const where = inPool
        ? T("常驻实例 :{port}{state}", {
            port: inst ? inst.port : "?",
            state: inst && inst.running ? T("（运行中，重启后生效）") : T("（未运行，会启动它）"),
          })
        : T("不在常驻集合（只写配置，不重启任何服务）");
      tip = T("将写入配置：\n模型 {model} · ngl {ngl} · ctx {ctx}\n\n常驻模式：{where}\n8080 单实例不受影响。继续？", {
        model: state.selected, ngl: payload.ngl, ctx: payload.ctx, where,
      });
    } else {
      tip = T("将写入配置并重启服务：\n模型 {model} · ngl {ngl} · ctx {ctx}\n\n当前服务会短暂中断。继续？", {
        model: state.selected, ngl: payload.ngl, ctx: payload.ctx,
      });
    }
    if (!confirm(tip)) return;
    const logEl = $("#jobLog");
    try {
      // 上一次的「无任务」提示作废，避免和本次结果混在一起
      state.jobNote = "";
      logEl.classList.remove("empty");
      logEl.textContent = T("正在写入配置…");
      let r;
      try {
        r = await api("/api/apply", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      } catch (e) {
        // 额外启动参数与卡片参数冲突：后端先给 409 + 冲突列表，确认后带 force 重发
        if (!(e && e.status === 409 && e.body && e.body.need_confirm)) throw e;
        if (!confirmExtraArgsConflicts(e.body.conflicts)) {
          logEl.classList.remove("empty");
          logEl.textContent = T("已取消：没有写入配置，也没有重启。");
          return;
        }
        r = await api("/api/apply", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...payload, force: true }) });
      }
      if (r && r.message) toast(r.message);
      if (r && r.job && r.job.running) {
        state.data.job = { running: true, kind: r.job.kind || "apply", elapsed: 0, output: [T("正在写入配置…"), T("启动 llama-server…")] };
        renderStatus();
        watchJob();
      } else {
        await refresh();
        // 没有后台任务的成功路径（常驻模式只写配置 / 该模型不在常驻集合）：
        // 以前这里什么都不写，jobLog 就永远停在「正在写入配置…」。
        // 把后端 message 固定到 jobLog，renderStatus 的轮询不会再用旧 job 输出盖掉它。
        const doneText = (r && r.message) || T("配置已写入（无需重启）");
        state.jobNote = doneText;
        logEl.classList.remove("empty");
        logEl.textContent = doneText;
        const stateEl = $("#jobState");
        if (stateEl) stateEl.textContent = T("上次操作成功");
        const timeEl = $("#jobTime");
        if (timeEl) timeEl.textContent = "";
      }
    } catch (e) {
      // 同步/写配置失败也要落到 jobLog：只弹 toast 的话日志区会一直停在「正在写入配置…」
      const failText = T("失败：{msg}", { msg: e.message });
      state.jobNote = failText;
      logEl.classList.remove("empty");
      logEl.textContent = failText;
      const stateEl = $("#jobState");
      if (stateEl) stateEl.textContent = T("上次操作失败");
      const timeEl = $("#jobTime");
      if (timeEl) timeEl.textContent = "";
      toast(e.message, true);
    }
  }

  async function doRestart() {
    const d = state.data || {};
    const pool = d.pool || {};
    const n = (pool.models || []).length;
    const poolMode = !!pool.enabled && n > 0;
    if (poolMode && !confirm(T("重启全部常驻实例（{n} 个）？\n\n会逐个停掉再启动，可能要一两分钟；8080 单实例不参与。继续？", { n }))) return;
    try {
      state.jobNote = "";
      const r = await api("/api/restart", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      if (r && r.message) toast(r.message);
      state.data.job = { running: true, kind: (r.job && r.job.kind) || "restart", elapsed: 0, output: [T("正在重启…")] };
      renderStatus();
      watchJob();
    } catch (e) { toast(e.message, true); }
  }

  async function doStop() {
    const d = state.data || {};
    const pool = d.pool || {};
    const n = (pool.models || []).length;
    const poolMode = !!pool.enabled && n > 0;
    const tip = poolMode
      ? T("停止全部常驻实例（最多 {n} 个）？\n\n常驻集合保留，之后可以再启动；保活任务（每 3 分钟）会把它们重新拉起。", { n })
      : T("停止 llama-server？\n保活任务（每 3 分钟）会把它重新拉起。");
    if (!confirm(tip)) return;
    try {
      state.jobNote = "";
      const r = await api("/api/stop", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      toast(r.message || (r.ok ? T("已停止") : T("停止失败：{out}", { out: (r.output || "") })), !r.ok);
      setTimeout(refresh, 600);
    } catch (e) { toast(e.message, true); }
  }

  let testBusy = false;
  async function doTest() {
    if (testBusy) return;              // 连点/连按回车只允许一个请求在飞
    testBusy = true;
    const btn = $("#btnTest");
    btn.disabled = true;
    btn.textContent = T("生成中…");
    $("#testText").classList.remove("empty");
    $("#testText").textContent = T("等待模型响应…");
    try {
      const r = await api("/api/test", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ prompt: $("#testPrompt").value, max_tokens: 64 }),
      });
      $("#mTps").textContent = r.tps || "—";
      $("#mTokens").textContent = r.completion_tokens ?? "—";
      $("#mMs").textContent = r.elapsed_ms;
      $("#testText").textContent = (r.text || "").trim() || T("（空响应）");
      toast(T("生成完成：{tps} tok/s", { tps: r.tps }));
    } catch (e) {
      $("#testText").textContent = T("失败：{msg}", { msg: e.message });
      toast(e.message, true);
    } finally {
      testBusy = false;
      btn.disabled = false;
      btn.textContent = T("运行");
    }
  }

  // ---------------- 日志 ----------------
  async function renderLogs() {
    try {
      const file = $("#logFile").value;
      const r = await api(`/api/logs?file=${encodeURIComponent(file)}&lines=240`);
      const pre = $("#logPre");
      if (!r.lines || !r.lines.length) {
        pre.textContent = r.exists ? T("（日志为空）") : T("（文件不存在）");
        pre.classList.add("empty");
        return;
      }
      pre.classList.remove("empty");
      pre.innerHTML = r.lines.map((line) => {
        const cls = /\bE\b|\berror\b|failed/i.test(line) ? "e" : /\bW\b|\bwarn/i.test(line) ? "w" : "";
        return `<span class="log-line ${cls}">${esc(line)}</span>`;
      }).join("");
      pre.scrollTop = pre.scrollHeight;
    } catch (e) { /* ignore */ }
  }

  // ---------------- 绑定 ----------------
  // ---- 多模型常驻：估显存、开关、单实例启停 ----
  function estimateVramGB(m) {
    const weights = (m.size || 0) / (1024 ** 3);
    const kv = ((m.ctx || 0) * (m.ngl || 0) * 2 * 0.5) / (1024 ** 3);   // q4_0 粗估
    return weights + kv;
  }
  function poolRamBudget(models, pool) {
    let total = 0;
    (pool.models || []).forEach((role) => {
      const m = models[role];
      if (m) total += estimateRamGB(m, role);
    });
    return total;
  }
  function estimateRamGB(m, role) {
    const size = (m.size || 0) / (1024 ** 3);
    const isMoe = /moe|a3b|a2b|a22b|a3b/i.test(String(m.file || "")) || (m.ngl || 99) < 20;
    if (isMoe) {
      const kv = ((m.ctx || 0) / 1024) * Math.max(0, 48 - (m.ngl || 0)) * 0.45 / 1024;
      return size * 0.9 + kv;
    }
    return size * 0.1;
  }

  function poolBudget(models, pool) {
    let total = 0;
    (pool.models || []).forEach((role) => { if (models[role]) total += estimateVramGB(models[role]); });
    return total;
  }
  async function poolSetConfig(patch) {
    const r = await fetch("/api/pool", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch),
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
    return j;
  }
  async function poolInstance(role, action) {
    toast((action === "start" ? T("正在加载 {role}…", { role }) : T("正在停止 {role}…", { role })));
    const r = await fetch("/api/pool/instance", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ role, action }),
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
    // 202：后端改成了后台任务（不再同步等 280 秒）。这里不等结果，
    // 控制台 2.5s 轮询会把实例状态/运行日志刷新出来。
    if (j.queued) {
      toast(j.message || T("已提交后台任务，稍后自动刷新状态"));
      return j;
    }
    if (!j.ok) throw new Error((j.output || T("启动失败")).split("\n").slice(-3).join(" "));
    return j;
  }

  $("#poolOn").addEventListener("change", async (e) => {
    const on = e.target.checked;
    const d = state.data || {};
    const models = d.models || {};
    const pool = d.pool || {};
    if (on) {
      const roles = Object.keys(models).filter((k) => models[k].exists);
      const needV = poolBudget(models, { models: roles });
      const needR = poolRamBudget(models, { models: roles });
      const haveV = ((d.gpu && (d.gpu.total_mb || d.gpu.total)) || 0) / (d.gpu && d.gpu.total_mb ? 1024 : 1024);
      const haveR = (d.memory && d.memory.total_gb) || 0;
      const shortV = haveV > 0 && needV > haveV;
      const shortR = haveR > 0 && needR > haveR;
      if (shortV || shortR) {
        const lines = [T("开启「多模型常驻」可能跑不动"), ""];
        if (shortV) {
          lines.push(T("· 显存：需要约 {need} GB，可用约 {have} GB", { need: needV.toFixed(1), have: haveV.toFixed(1) }));
        }
        if (shortR) {
          lines.push(T("· 内存：需要约 {need} GB，本机共 {have} GB", { need: needR.toFixed(1), have: haveR.toFixed(1) }));
        }
        lines.push("");
        lines.push(T("不够时后加载的模型会直接失败（不影响已经跑起来的），"));
        lines.push(T("也可能把系统拖慢。建议先取消用不到的勾选，或调低上下文 / GPU 层数。"));
        const go = await confirm(lines.join("\n"));
        if (!go) { e.target.checked = false; return; }
      }
      if (!(pool.models || []).length) {
        const first = Object.keys(models).find((k) => models[k].exists);
        try {
          const j = await poolSetConfig({ enabled: true, models: first ? [first] : [] });
          if (j && j.message) toast(j.message);
        }
        catch (err) { toast(T("开启失败：{msg}", { msg: err.message }), true); e.target.checked = false; return; }
      } else {
        try {
          const j = await poolSetConfig({ enabled: true });
          if (j && j.message) toast(j.message);
        }
        catch (err) { toast(T("开启失败：{msg}", { msg: err.message }), true); e.target.checked = false; return; }
      }
    } else {
      try {
        const j = await poolSetConfig({ enabled: false });
        if (j && j.message) toast(j.message);
      }
      catch (err) { toast(T("关闭失败：{msg}", { msg: err.message }), true); e.target.checked = true; return; }
    }
    refresh();
  });

  $("#modelList").addEventListener("click", async (ev) => {
    const poolBox = ev.target.closest("[data-pool]");
    if (poolBox) {
      ev.stopPropagation();
      const role = poolBox.dataset.pool;
      const d = state.data || {};
      const cur = (d.pool && d.pool.models) || [];
      const next = poolBox.checked ? Array.from(new Set(cur.concat([role]))) : cur.filter((x) => x !== role);
      try {
        await poolSetConfig({ models: next });
        // 取消勾选时后端改集合前已按旧端口停掉实例，这里不再重复调用 stop
        if (poolBox.checked) await poolInstance(role, "start");
      } catch (err) {
        toast(err.message, true);
        poolBox.checked = !poolBox.checked;
      }
      refresh();
      return;
    }
    const copy = ev.target.closest(".m-copy");
    if (copy) {
      ev.stopPropagation();
      navigator.clipboard?.writeText(copy.dataset.copy).then(() => toast(T("已复制模型 ID：{id}", { id: copy.dataset.copy })));
      return;
    }
    const promote = ev.target.closest("[data-promote]");
    if (promote) {
      ev.stopPropagation();
      const ok = window.confirm(T("把 base 的模型、参数、别名搬成一张普通卡？转换后 base 变成空占位槽；旧会话仍用同一个模型 ID，不用重选。"));
      if (!ok) return;
      try {
        const jr = await api("/api/models/promote-base", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
        });
        toast(T("base 已转成普通卡：{role}", { role: jr.role || "" }));
        if (jr.role) state.selected = jr.role;
      } catch (err) {
        toast(T("转换失败：{msg}", { msg: err.message }), true);
      }
      refresh();
      return;
    }
    const card = ev.target.closest(".model");
    if (!card) return;
    state.selected = card.dataset.role;
    // 切卡要立刻重绘权限卡并清掉上一张卡的「自定义」草稿（控制台 P2-4）：
    // 否则 2.5s 轮询之前这里仍显示上一张卡的权限，期间保存会把旧卡的 ask/steps
    // 写到新卡上。renderTrust 依赖 state.selected，所以必须在赋值之后调用。
    if (typeof resetTrustDraft === "function") resetTrustDraft();
    renderModels();
    fillForm();
    if (typeof renderTrust === "function") renderTrust();
    if (typeof refreshTips === "function") refreshTips();
  });

  $("#nglRange").addEventListener("input", () => {
    $("#ngl").value = $("#nglRange").value;
    paintRange();
  });
  $("#ngl").addEventListener("input", () => {
    $("#nglRange").value = Math.min(128, Number($("#ngl").value) || 0);
    paintRange();
  });
  document.querySelectorAll("[data-ngl]").forEach((b) => b.addEventListener("click", () => {
    $("#ngl").value = b.dataset.ngl;
    $("#nglRange").value = Math.min(128, Number(b.dataset.ngl));
    paintRange();
  }));
  document.querySelectorAll("[data-ctx]").forEach((b) => b.addEventListener("click", () => {
    $("#ctx").value = b.dataset.ctx;
  }));
  $("#fa").addEventListener("change", () => { $("#faLbl").textContent = $("#fa").checked ? T("开启") : T("关闭"); });
  // 视觉投影自动配对：模型卡可能是手填绝对路径建的，扫描页当时没扫到同目录的 mmproj。
  // 交给后端按「同名优先、唯一通用投影次之」选一个并写进卡里。
  const autoMmBtn = $("#btnAutoMmproj");
  if (autoMmBtn) {
    autoMmBtn.addEventListener("click", async () => {
      if (!promptModel) return;
      autoMmBtn.disabled = true;
      try {
        const r = await fetch("/api/model-auto-mmproj", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ role: promptModel.role }),
        });
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        toast(T("已配对视觉投影：{file}", { file: j.mmproj }));
        if (typeof refresh === "function") await refresh();
      } catch (e) {
        toast(e.message, true);
      } finally {
        autoMmBtn.disabled = false;
      }
    });
  }

  $("#vision").addEventListener("change", () => { $("#visionLbl").textContent = $("#vision").checked ? T("开启") : T("关闭"); });
  // Engram（W3-07）：保存位置/外置表；只写 conf，重启交给「应用并重启」
  async function saveEngram(path) {
    const btn = $("#engramSave");
    if (btn) btn.disabled = true;
    try {
      const r = await fetch("/api/model/engram", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: state.selected, mode: $("#engramMode").value, path: path }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      toast(T("Engram 设置已保存；点「应用并重启」后生效"));
      const m = state.data && state.data.models && state.data.models[state.selected];
      if (m) { m.engram_mode = j.engram_mode; m.engram_path_cfg = j.engram_path; }
    } catch (e) {
      toast(T("保存失败：{msg}", { msg: e.message }), true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  const engramSaveBtn = $("#engramSave");
  if (engramSaveBtn) {
    engramSaveBtn.addEventListener("click", () => saveEngram($("#engramPath").value.trim()));
  }
  const engramClearBtn = $("#engramClear");
  if (engramClearBtn) {
    engramClearBtn.addEventListener("click", () => {
      $("#engramPath").value = "";
      saveEngram("");
    });
  }

  $("#mtp").addEventListener("change", () => { $("#mtpLbl").textContent = $("#mtp").checked ? T("开启") : T("关闭"); });

  $("#btnApply").addEventListener("click", doApply);

  // 思考档位（W2-07）：保存即生效（对下一条聊天消息），不需要重启模型
  const thinkSel = $("#thinking");
  if (thinkSel) {
    thinkSel.addEventListener("change", async () => {
      try {
        await api("/api/model/thinking", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: state.selected, thinking: thinkSel.value }),
        });
        toast(T("已保存：下一条消息生效（无需重启）"));
        await refresh();
      } catch (e) {
        toast(T("保存失败：{msg}", { msg: e.message }));
      }
    });
  }

  // 请求级参数（max_tokens）单独保存：不启动任务、不重启模型，下一条消息立即生效。
  // 审计 §11.2：以前只能跟着「应用并重启」走，改一次就重启 llama-server。
  const maxTokSaveBtn = $("#sMaxTokSave");
  if (maxTokSaveBtn) {
    maxTokSaveBtn.addEventListener("click", async () => {
      try {
        const n = Number($("#sMaxTok").value);
        await api("/api/model/request-params", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: state.selected, max_tokens: n }),
        });
        toast(T("已保存：下一条消息生效（无需重启）"));
        await refresh();
      } catch (e) {
        toast(T("保存失败：{msg}", { msg: e.message }));
      }
    });
  }
  // 思考长度上限（W2-11）：这是 **启动参数**（--reasoning-budget），
  // 和 max_tokens 的「下一条生效」不同，必须应用并重启模型才生效。
  const thinkMaxSaveBtn = $("#sThinkMaxSave");
  if (thinkMaxSaveBtn) {
    thinkMaxSaveBtn.addEventListener("click", async () => {
      try {
        const t = Number($("#sThinkMax").value || 0);
        await api("/api/model/request-params", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: state.selected, think_max_tok: t }),
        });
        toast(T("已保存：应用并重启模型后生效（思考上限是启动参数）"));
        await refresh();
      } catch (e) {
        toast(T("保存失败：{msg}", { msg: e.message }));
      }
    });
  }
  // 「对话」：外壳里切回聊天面板；普通浏览器里开新标签（不动当前页）
  $("#btnApp").addEventListener("click", () => {
    try {
      if (window.__llamaShell) { window.__llamaShell({ type: "open-chat" }); return; }
      const wv = window.chrome && window.chrome.webview;
      if (wv) { wv.postMessage(JSON.stringify({ type: "open-chat" })); return; }
    } catch (e) { /* 退回浏览器方式 */ }
    window.open("/chat", "_blank", "noopener");
  });

  $("#btnRestart").addEventListener("click", doRestart);
  $("#btnStop").addEventListener("click", doStop);
  $("#btnTest").addEventListener("click", doTest);
  $("#testPrompt").addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    if (e.isComposing || e.keyCode === 229) return;   // 输入法选词回车不触发
    e.preventDefault();
    doTest();
  });
  $("#btnLogRefresh").addEventListener("click", renderLogs);
  $("#logFile").addEventListener("change", renderLogs);
  $("#logAuto").addEventListener("change", () => {
    if ($("#logAuto").checked) renderLogs();
  });
  $("#keepalive").addEventListener("change", async (ev) => {
    const enabled = ev.target.checked;
    ev.target.disabled = true;
    try {
      const r = await api("/api/keepalive", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled }),
      });
      if (!r.ok) throw new Error(r.output || T("切换失败"));
      toast(enabled ? T("保活已开启：服务挂掉会自动拉起") : T("保活已关闭：服务停止后不再自动拉起"));
      if (state.data) { state.data.keepalive = r.state; }
    } catch (err) {
      ev.target.checked = !enabled;
      toast(err.message, true);
    } finally {
      ev.target.disabled = false;
      if (state.data) renderStatus();
    }
  });

  // 关闭面板：三选一（停模型并关闭 / 只关面板 / 取消）。
  // 之前是一句 confirm + 提示「llama-server 不受影响」，和 Windows 外壳的关窗询问不一致。
  function askExitMode() {
    return new Promise((resolve) => {
      const mask = document.createElement("div");
      mask.style.cssText = "position:fixed;inset:0;z-index:400;background:rgba(0,0,0,.45);"
        + "display:grid;place-items:center;padding:24px";
      const box = document.createElement("div");
      box.style.cssText = "max-width:470px;background:var(--panel);border:1px solid var(--line);"
        + "border-radius:14px;padding:18px 20px;box-shadow:0 18px 50px rgba(0,0,0,.35);"
        + "color:var(--text);font-size:13px;line-height:1.65";
      const btn = (act, label, cls) => '<button data-act="' + act + '"'
        + (cls ? ' class="' + cls + '"' : "") + ">" + esc(label) + "</button>";
      box.innerHTML = '<div style="font-weight:600;margin-bottom:8px">' + esc(T("关闭面板"))
        + "</div>"
        + '<div style="color:var(--muted);margin-bottom:14px">'
        + esc(T("是否同时停止模型服务？停掉的话保活任务会关闭，下次打开面板时自动恢复。"))
        + "</div>"
        + '<div style="display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap">'
        + btn("cancel", T("取消"), "ghost")
        + btn("keep", T("只关面板（模型继续运行）"))
        + btn("stop", T("停模型并关闭"), "primary")
        + "</div>";
      const done = (mode) => { mask.remove(); resolve(mode); };
      box.addEventListener("click", (ev) => {
        const el = ev.target.closest("[data-act]");
        if (el) done(el.getAttribute("data-act"));
      });
      mask.addEventListener("click", (ev) => { if (ev.target === mask) done("cancel"); });
      mask.appendChild(box);
      document.body.appendChild(mask);
    });
  }

  // ---- 命令审计：只读展示，不改任何状态 ----
  function fmtAuditEntry(e) {
    const at = e.at || "";
    const kind = e.event === "shell-run" ? T("执行") : T("拒绝");
    let line = at + "  " + kind;
    if (e.reason) line += "  " + e.reason;
    if (e.exit !== undefined && e.exit !== null) line += "  exit=" + e.exit;
    if (e.elapsed !== undefined && e.elapsed !== null) line += "  " + e.elapsed + "s";
    if (e.level) line += "  [" + e.level + "]";
    if (e.command) line += "\n    " + e.command;
    if (Array.isArray(e.risks) && e.risks.length) line += "\n    " + T("风险：") + e.risks.join("、");
    return line;
  }

  async function loadAudit() {
    const pre = $("#auditPre");
    if (!pre) return;
    try {
      const r = await api("/api/shell-audit?lines=50");
      const list = (r && r.entries) || [];
      pre.textContent = list.length
        ? list.map(fmtAuditEntry).join("\n\n")
        : T("还没有记录：shell 工具一次都没执行过");
    } catch (e) {
      pre.textContent = T("读取失败：{msg}", { msg: e.message });
    }
  }

  const auditBtn = $("#btnAuditRefresh");
  if (auditBtn) auditBtn.addEventListener("click", () => { loadAudit(); });

  $("#btnQuit").addEventListener("click", async () => {
    const mode = await askExitMode();
    if (!mode || mode === "cancel") return;
    try {
      const url = mode === "stop" ? "/api/exit" : "/api/quit";
      const body = mode === "stop" ? JSON.stringify({ restore_keepalive: true }) : "{}";
      await api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body });
    } catch (e) { /* 面板可能已经在退出 */ }
    const msg = mode === "stop"
      ? T("面板已关闭，模型服务也已停止。可以关闭此标签页了。")
      : T("面板已关闭（模型仍在后台运行）。可以关闭此标签页了。");
    document.body.innerHTML = '<div style="display:grid;place-items:center;height:70vh;'
      + 'color:var(--muted);font-family:sans-serif;text-align:center;padding:0 20px">'
      + esc(msg) + "</div>";
  });
