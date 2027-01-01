// actions-pool.js —— 控制台模块（多模型常驻：预算 / 开关 / 单实例启停）
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---- 多模型常驻：估显存、开关、单实例启停 ----
  function poolRamBudget(models, pool) {
    let total = 0;
    (pool.models || []).forEach((role) => {
      const m = models[role];
      if (m) total += estimateRamGB(m, role);
    });
    return total;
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

  // ---- 常驻开关 / 模型列表交互（常驻勾选、复制、转卡、切卡） ----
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
    // 点「常驻」文字/标签（不是 checkbox 本体）：让 <label> 的原生激活去转发点击，
    // 这里不能落到下面的切卡分支（否则顺带弹 dirty 确认并覆盖未保存编辑）。
    if (ev.target.closest(".m-pool")) return;
    // 删卡由 render-card.js 的 document 级 [data-del] 监听处理；这里直接放行，
    // 同样不能穿透到切卡分支（否则点 × 先触发一次切卡/dirty 确认）。
    if (ev.target.closest("[data-del]")) return;
    const rename = ev.target.closest("[data-rename]");
    if (rename) {
      ev.stopPropagation();
      const role = rename.dataset.rename;
      const m = state.data && state.data.models && state.data.models[role];
      if (!m) return;
      const next = window.prompt(T("设置「{label}」在聊天页的显示名（留空恢复默认）", { label: m.label || m.alias || role }),
        m.display_name || "");
      if (next === null) return;
      const name = String(next).trim();
      try {
        const r = await fetch("/api/model-name", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ role, name }),
        });
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        toast(T("已保存聊天显示名：{name}", { name: name || m.label || m.alias || role }));
        const box = $("#modelList");
        if (box) box.dataset.sig = "";
        await refresh();
        if (state.selected === role) {
          const nameInput = $("#sModelName");
          if (nameInput && document.activeElement !== nameInput) nameInput.value = name;
          if (typeof renderFormTextsFromState === "function") renderFormTextsFromState();
        }
      } catch (err) {
        toast(T("保存失败：{msg}", { msg: err.message }), true);
      }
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
      let promotedRole = "";
      try {
        const jr = await api("/api/models/promote-base", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
        });
        toast(T("base 已转成普通卡：{role}", { role: jr.role || "" }));
        if (jr.role) {
          promotedRole = jr.role;
          state.selected = jr.role;
          if (typeof setApplyNote === "function") setApplyNote("");
        }
      } catch (err) {
        toast(T("转换失败：{msg}", { msg: err.message }), true);
      }
      await refresh();
      // 转卡后 base 被清空、新卡接管原配置：必须按新 role 重填表单并让 promptModel
      // 指向新卡，否则提示词/显示名/思考上限/模型文件等自动保存仍写到已清空的 base。
      if (promotedRole && typeof fillForm === "function") {
        if (state.data && state.data.models && state.data.models[promotedRole]) fillForm();
        else if (typeof promptModel !== "undefined") promptModel = null;
      }
      return;
    }
    const card = ev.target.closest(".model");
    if (!card) return;
    if (card.dataset.role !== state.selected
      && typeof isFormDirty === "function" && isFormDirty()) {
      if (window.confirm(T("当前模型有未保存的修改。是否先保存这些修改，再切换模型卡？"))) {
        if (typeof window.doSaveSettings !== "function"
          || !(await window.doSaveSettings())) return;
      } else if (!window.confirm(T("不保存这些修改并切换？"))) return;
    }
    state.selected = card.dataset.role;
    // 「一键推荐已写入（未重启）」只属于写它的那张卡；切卡就清掉。
    if (typeof setApplyNote === "function") setApplyNote("");
    // 切卡要立刻重绘权限卡并清掉上一张卡的「自定义」草稿：
    // 否则 2.5s 轮询之前这里仍显示上一张卡的权限，期间保存会把旧卡的 ask/steps
    // 写到新卡上。renderTrust 依赖 state.selected，所以必须在赋值之后调用。
    if (typeof resetTrustDraft === "function") resetTrustDraft();
    renderModels();
    fillForm();
    if (typeof renderTrust === "function") renderTrust();
    if (typeof refreshTips === "function") refreshTips();
  });

  // 模型卡键盘可达：卡片本身 role=button/tabindex=0，改名/复制/删除也各自可聚焦。
  // Enter/Space 走原生 click 的同一套委托（改名/复制/删卡/切卡都复用上面的处理），
  // 不重复实现逻辑；焦点在 checkbox/按钮等原生控件上时不拦截。
  $("#modelList").addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter" && ev.key !== " " && ev.key !== "Spacebar") return;
    if (ev.repeat || ev.isComposing) return;
    const target = ev.target;
    if (!target || typeof target.closest !== "function") return;
    const action = target.closest(".m-rename, .m-copy, .m-del");
    if (action) {
      ev.preventDefault();
      if (typeof action.click === "function") action.click();
      return;
    }
    const card = target.closest(".model");
    if (card && target === card) {
      ev.preventDefault();
      if (typeof card.click === "function") card.click();
    }
  });
