// actions-apply.js —— 控制台模块（动作：应用 / 重启 / 停止 / 测试 / 任务轮询 / 日志）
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
          if (job.ok) {
            toast(T("完成：{text}", { text: doneText }));
            // 应用/重启成功后，上次「已写入（未重启）」的提示必须消失。
            if (typeof clearApplyNoteAfterJob === "function") clearApplyNoteAfterJob(job.kind, true);
          } else toast(T("启动失败，请查看下方日志"), true);
        }
      } catch (e) { /* 轮询失败忽略 */ }
    }, 900);
  }

  let applyIntent = "restart";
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
      moe_cache_mib: $("#moeCacheMib").value.trim(),
      moe_cache_cpu_share: $("#moeCacheCpuShare").value.trim(),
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
      extra_args: $("#extraArgs").value.trim(),
      mtp: $("#mtp").checked,
      draft_type: $("#draftType").value,
      mtp_model: $("#mtpModel").value.trim(),
      draft_threads: $("#draftThreads").value.trim(),
      draft_threads_batch: $("#draftThreadsBatch").value.trim(),
      draft_n_max: $("#draftNMax").value.trim(),
      draft_n_min: $("#draftNMin").value.trim(),
    };
    // LoRA / Skill 启用集合由模型卡控件决定；缩放不在此提交（走 /api/model/lora-scale 自动保存）。
    // 模块/控件缺失时省略字段，避免老页面把已保存的选择误清空。
    const assetFields = (window.ModelAssets && typeof window.ModelAssets.applyFields === "function")
      ? window.ModelAssets.applyFields(state.selected) : null;
    if (assetFields) {
      if (Array.isArray(assetFields.lora_enabled)) payload.lora_enabled = assetFields.lora_enabled;
      if (Array.isArray(assetFields.skills_enabled)) payload.skills_enabled = assetFields.skills_enabled;
    }
    const d = state.data || {};
    const card = ((d.models || {})[state.selected]) || {};
    const nativeCtx = Number(card.ctx_train) || 0;
    const perCtx = Math.floor(payload.ctx / Math.max(1, payload.parallel || 1));
    const numText = (n) => (typeof fmtNum === "function" ? fmtNum(n) : String(n));
    const saveOnly = applyIntent === "save";
    const pool = d.pool || {};
    const inst = (pool.instances || {})[state.selected] || null;
    const inPool = !!(pool.models || []).includes(state.selected);
    const poolMode = !!pool.enabled && (pool.models || []).length > 0;
    let tip = "";
    if (saveOnly) {
      if (nativeCtx > 0 && perCtx > nativeCtx) {
        tip = T("每会话上下文 {ctx} 超过模型原生上下文 {native}，可能出现质量下降、速度变慢或运行不稳定。", {
          ctx: numText(perCtx), native: numText(nativeCtx),
        }) + "\n\n" + T("仍要保存这些设置吗？");
      }
    } else {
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
      if (nativeCtx > 0 && perCtx > nativeCtx) {
        tip = T("每会话上下文 {ctx} 超过模型原生上下文 {native}，可能出现质量下降、速度变慢或运行不稳定。", {
          ctx: numText(perCtx), native: numText(nativeCtx),
        }) + "\n\n" + tip;
      }
    }
    if (!saveOnly || tip) {
      if (!confirm(tip)) return;
    }
    const logEl = $("#jobLog");
    try {
      // 上一次的「无任务」提示作废，避免和本次结果混在一起
      state.jobNote = "";
      logEl.classList.remove("empty");
      logEl.textContent = T("正在写入配置…");
      const reqBody = saveOnly ? { ...payload, save_only: true } : payload;
      let r;
      try {
        r = await api("/api/apply", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(reqBody) });
      } catch (e) {
        // 额外启动参数与卡片参数冲突：后端先给 409 + 冲突列表，确认后带 force 重发
        if (!(e && e.status === 409 && e.body && e.body.need_confirm)) throw e;
        if (!confirmExtraArgsConflicts(e.body.conflicts)) {
          logEl.classList.remove("empty");
          logEl.textContent = T("已取消：没有写入配置，也没有重启。");
          return;
        }
        r = await api("/api/apply", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...reqBody, force: true }) });
      }
      if (r && r.message && !saveOnly) toast(r.message);
      if (saveOnly) {
        await refresh();
        if (state.data) fillForm();
        if (typeof setApplyNote === "function") setApplyNote("saved");
        const doneText = T("设置已保存（未重启）；点「应用并重启」生效");
        state.jobNote = doneText;
        logEl.classList.remove("empty");
        logEl.textContent = doneText;
        const stateEl = $("#jobState");
        if (stateEl) stateEl.textContent = T("上次操作成功");
        const timeEl = $("#jobTime");
        if (timeEl) timeEl.textContent = "";
        return true;
      }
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
        // 无后台任务的同步成功路径同样已经应用，清掉「未重启」提示。
        if (typeof setApplyNote === "function") setApplyNote("");
        logEl.classList.remove("empty");
        logEl.textContent = doneText;
        const stateEl = $("#jobState");
        if (stateEl) stateEl.textContent = T("上次操作成功");
        const timeEl = $("#jobTime");
        if (timeEl) timeEl.textContent = "";
      }
      return true;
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

  async function doSaveSettings() {
    applyIntent = "save";
    try { return await doApply(); } finally { applyIntent = "restart"; }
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
      $("#mMs").textContent = r.decode_ms ?? r.elapsed_ms;
      const summary = $("#testSummary");
      if (summary) {
        summary.textContent = r.sample_count
          ? T("中位 {tps} tok/s · 范围 {lo}–{hi} tok/s · {n} 次采样 · 总墙钟 {ms} ms · 实测深度约 {depth} tokens", {
              tps: r.tps, lo: r.tps_min, hi: r.tps_max, n: r.sample_count,
              ms: r.elapsed_ms, depth: r.tested_depth,
            })
          : "";
      }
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

  // ---- 事件绑定：应用 / 重启 / 停止 / 测试 / 日志 / 保活 ----
  $("#btnApply").addEventListener("click", doApply);
  const btnSave = $("#btnSave");
  if (btnSave) btnSave.addEventListener("click", doSaveSettings);
  window.doSaveSettings = doSaveSettings;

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
