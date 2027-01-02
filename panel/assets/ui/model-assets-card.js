// model-assets-card.js —— 模型卡右栏：LoRA / Skill 启用选择与 LoRA 缩放自动保存
// 说明：只做启用选择（上传/删除在 model-assets-core.js 的 harness 功能（全局））。
// checkbox 随模型卡保存/应用提交并纳入 dirty；scale 输入排除在 dirty 之外，失焦/停手自动保存。
(function () {
  "use strict";
  const A = window.ModelAssets || (window.ModelAssets = {});
  const store = A.store || (A.store = {
    loras: [], skills: [], loraLoaded: false, skillLoaded: false,
    loraLoading: false, skillLoading: false, loraError: "", skillError: "",
    loraUpload: null, skillUpload: null, loraBusy: false, skillBusy: false,
    scaleStatus: {},
  });
  function text(v) { return v == null ? "" : String(v); }
  function escAttr(v) { return esc(text(v)); }
  function arr(m, key) {
    return (m && Array.isArray(m[key])) ? m[key].map(text) : [];
  }
  function tokenOf(id) {
    const raw = text(id);
    let out = raw.replace(/[^A-Za-z0-9_-]/g, "_").slice(0, 36);
    let h = 0;
    for (let i = 0; i < raw.length; i += 1) h = (h * 31 + raw.charCodeAt(i)) >>> 0;
    return out + "_" + h.toString(36);
  }

  function baseText(l) {
    const b = l && (l.base || l.arch);
    if (!b) return "";
    if (typeof b === "string") return b;
    return text(b.family || b.arch || b.name);
  }

  function baseMismatch(l, m) {
    const base = baseText(l).toLowerCase();
    if (!base) return false;
    let fam = text(m && (m.base_family || m.family || m.arch)).toLowerCase();
    if (!fam || fam === "other") return false;
    fam = fam.replace(/[-_ ]/g, "");
    return base.indexOf(fam) < 0;
  }

  function currentModel() {
    const d = state.data;
    if (!d) return null;
    const m = (d.models || {})[state.selected] || (d.models || {})[d.active];
    return m ? { d: d, m: m } : null;
  }

  function isDirtyNow() {
    return typeof window.isFormDirty === "function" && window.isFormDirty();
  }

  function savedScale(role, id) {
    const m = state.data && state.data.models && state.data.models[role];
    const sc = m && m.lora_scales;
    if (sc && Object.prototype.hasOwnProperty.call(sc, id)) {
      const n = Number(sc[id]);
      if (Number.isFinite(n)) return n;
    }
    return 1;
  }

  function formatScale(v) {
    const n = Number(v);
    return Number.isFinite(n) ? n.toFixed(2) : "1.00";
  }

  function parseScale(raw) {
    const s = text(raw).trim();
    if (!/^\d+(?:\.\d+)?$/.test(s)) return null;
    const v = Number(s);
    if (!Number.isFinite(v) || v < 0 || v > 2) return null;
    return Math.round(v * 100) / 100;
  }

  // ---------------- 卡片 DOM 读取（保留未保存勾选/输入） ----------------
  function readCardDom(role) {
    const out = { lora: {}, skills: {} };
    const loraBox = $("#loraCardList");
    if (loraBox && loraBox.querySelectorAll) {
      loraBox.querySelectorAll("input[data-ms-lora]").forEach((el) => {
        const id = el.getAttribute("data-ms-lora");
        if (id == null) return;
        if (!out.lora[id]) out.lora[id] = { checked: !!el.checked, scale: undefined };
        out.lora[id].checked = !!el.checked;
      });
      loraBox.querySelectorAll("input[data-ms-scale]").forEach((el) => {
        const id = el.getAttribute("data-ms-scale");
        if (id == null) return;
        if (!out.lora[id]) out.lora[id] = { checked: false, scale: undefined };
        out.lora[id].scale = text(el.value);
      });
    }
    const skillBox = $("#skillCardList");
    if (skillBox && skillBox.querySelectorAll) {
      skillBox.querySelectorAll("input[data-ms-skill]").forEach((el) => {
        const id = el.getAttribute("data-ms-skill");
        if (id != null) out.skills[id] = { checked: !!el.checked };
      });
    }
    return { role: role, valid: store.cardRole === role, lora: out.lora, skills: out.skills };
  }

  function collectChecked(kind) {
    const box = $(kind === "lora" ? "#loraCardList" : "#skillCardList");
    if (!box || !box.querySelectorAll) return null;
    const attr = kind === "lora" ? "data-ms-lora" : "data-ms-skill";
    const out = [];
    box.querySelectorAll("input[" + attr + "]").forEach((el) => {
      if (el.checked) {
        const id = el.getAttribute(attr);
        if (id != null) out.push(id);
      }
    });
    return out;
  }

  function sameList(a, b) {
    const x = (a || []).slice().sort();
    const y = (b || []).slice().sort();
    if (x.length !== y.length) return false;
    for (let i = 0; i < x.length; i += 1) if (x[i] !== y[i]) return false;
    return true;
  }

  // ---------------- 缩放状态 ----------------
  function statusOf(role, id) {
    const rows = store.scaleStatus && store.scaleStatus[role];
    return (rows && rows[id]) || null;
  }

  function setStatus(role, id, st) {
    if (!store.scaleStatus) store.scaleStatus = {};
    if (!store.scaleStatus[role]) store.scaleStatus[role] = {};
    if (st) store.scaleStatus[role][id] = st;
    else delete store.scaleStatus[role][id];
  }

  function statusView(role, id) {
    const st = statusOf(role, id);
    if (!st) return { text: "", color: "", retry: false };
    if (st.kind === "pending") return { text: T("未保存…"), color: "var(--amber)", retry: false };
    if (st.kind === "ok") {
      return { text: T("已自动保存；下一条消息前生效（已加载时）"), color: "", retry: false };
    }
    if (st.kind === "invalid") {
      return { text: T("缩放需为 0–2 的数字，未保存"), color: "var(--red)", retry: true };
    }
    return {
      text: T("保存失败：{msg}（可重试）", { msg: st.msg || T("保存失败") }),
      color: "var(--red)", retry: true,
    };
  }

  function rowFor(kind, id) {
    const box = $(kind === "lora" ? "#loraCardList" : "#skillCardList");
    if (!box || !box.querySelectorAll) return null;
    const attr = kind === "lora" ? "data-ms-lora-row" : "data-ms-skill-row";
    const rows = box.querySelectorAll("[" + attr + "]");
    for (let i = 0; i < rows.length; i += 1) {
      if (rows[i].getAttribute(attr) === text(id)) return rows[i];
    }
    return null;
  }

  function renderRowStatus(role, id) {
    const row = rowFor("lora", id);
    if (!row || !row.querySelector) return;
    const view = statusView(role, id);
    const hint = row.querySelector("[data-ms-scale-hint]");
    if (hint) {
      hint.textContent = view.text;
      if (hint.style) hint.style.color = view.color;
    }
    const retry = row.querySelector("[data-ms-scale-retry]");
    if (retry) retry.hidden = !view.retry;
  }

  // ---------------- 卡片渲染 ----------------
  function loraRowHtml(item, ctx) {
    const id = text(item.id);
    const name = text(item.name || id || "—");
    const tok = tokenOf(id);
    const checked = !!ctx.checked;
    const scaleText = ctx.scaleText;
    const missingRef = !!ctx.missingRef;
    const meta = [T("大小 {size}", { size: A.fmtSize ? A.fmtSize(item.size) : "—" })];
    const base = baseText(item);
    meta.push(base ? T("基座：{base}", { base: base }) : T("基座：未读取到"));
    const st = statusView(ctx.role, id);
    const warns = [];
    if (missingRef) warns.push(T("不在全局 LoRA 清单（可能已缺失或被删除）；请重新上传，或取消勾选后保存"));
    if (item.file_exists === false) warns.push(T("文件缺失：应用并重启前请重新上传或删除该条目"));
    if (!missingRef && baseMismatch(item, ctx.m)) {
      warns.push(T("基座提示 {base} 与当前模型基座族 {family} 不一致（仅供参考，最终以引擎加载结果为准）",
        { base: base, family: text(ctx.m.base_family || ctx.m.family) }));
    }
    return `<div class="asset-pick" data-ms-lora-row="${escAttr(id)}" data-ms-role="${escAttr(ctx.role)}" role="group" aria-label="${escAttr(T("LoRA：{name}", { name: name }))}">
      <div class="asset-pick-head">
        <label class="asset-check" for="msLoraCb__${tok}">
          <input type="checkbox" id="msLoraCb__${tok}" data-ms-lora="${escAttr(id)}"${checked ? " checked" : ""}>
          <b class="asset-name">${esc(name)}</b>
        </label>
        <span class="hint">${esc(meta.join(" · "))}</span>
      </div>
      ${warns.map((w) => `<span class="hint warn" role="alert">${esc(w)}</span>`).join("")}
      <div class="asset-scale">
        <label for="msLoraScale__${tok}">${esc(T("缩放"))}</label>
        <input type="number" id="msLoraScale__${tok}" data-ms-scale="${escAttr(id)}" data-asset-scale="1" min="0" max="2" step="0.01" value="${escAttr(scaleText)}" aria-label="${escAttr(T("LoRA 缩放：{name}", { name: name }))}">
        <span class="hint asset-scale-status" data-ms-scale-hint role="status" style="color:${st.color}">${esc(st.text)}</span>
        <button class="btn ghost asset-retry" type="button" data-ms-scale-retry="${escAttr(id)}"${st.retry ? "" : " hidden"}>${esc(T("重试"))}</button>
      </div>
    </div>`;
  }

  function skillRowHtml(item, ctx) {
    const id = text(item.id);
    const name = text(item.name || id || "—");
    const tok = tokenOf(id);
    const missingRef = !!ctx.missingRef;
    const bits = [T("来源：{source}", { source: A.sourceLabel ? A.sourceLabel(item.source) : text(item.source) }),
      T("正文 {n} 字", { n: Number(item.body_chars) || 0 })];
    if (item.description) bits.push(text(item.description));
    const warns = [];
    if (missingRef) warns.push(T("不在全局技能清单（可能已缺失或被删除）；请重新上传，或取消勾选后保存"));
    if (item.parse_error) warns.push(T("解析警告：{msg}", { msg: text(item.parse_error) }));
    if (item.read_error) warns.push(T("读取失败：{msg}", { msg: text(item.read_error) }));
    if (item.file_exists === false) warns.push(T("文件缺失：启用前请重新上传或删除该条目"));
    return `<div class="asset-pick" data-ms-skill-row="${escAttr(id)}" data-ms-role="${escAttr(ctx.role)}" role="group" aria-label="${escAttr(T("技能：{name}", { name: name }))}">
      <label class="asset-check" for="msSkillCb__${tok}">
        <input type="checkbox" id="msSkillCb__${tok}" data-ms-skill="${escAttr(id)}"${ctx.checked ? " checked" : ""}>
        <b class="asset-name">${esc(name)}</b>
      </label>
      <span class="hint">${esc(bits.join(" · "))}</span>
      ${warns.map((w) => `<span class="hint warn" role="alert">${esc(w)}</span>`).join("")}
    </div>`;
  }

  function renderCard(m, d, opts) {
    if (!m) return;
    const role = text(m.role || state.selected);
    const preserve = !!(opts && opts.preserve);
    const dom = preserve && store.cardRole === role ? readCardDom(role) : null;
    const enabledL = arr(m, "lora_enabled");
    const enabledS = arr(m, "skills_enabled");
    const scales = (m.lora_scales && typeof m.lora_scales === "object") ? m.lora_scales : {};

    const loraBox = $("#loraCardList");
    const skillBox = $("#skillCardList");
    if (!loraBox && !skillBox) { store.cardRole = role; return; }
    store.cardRole = role;

    if (loraBox) {
      const rows = [];
      const seen = {};
      (store.loras || []).forEach((l) => {
        if (!l) return;
        const id = text(l.id);
        seen[id] = true;
        let checked = enabledL.indexOf(id) >= 0;
        if (dom) {
          const saved = dom.lora[id];
          if (saved && saved.checked !== undefined) checked = saved.checked;
        }
        let scaleText = formatScale(Object.prototype.hasOwnProperty.call(scales, id) ? scales[id] : 1);
        if (dom && dom.lora[id] && dom.lora[id].scale !== undefined) scaleText = dom.lora[id].scale;
        rows.push(loraRowHtml(l, { role: role, m: m, checked: checked, scaleText: scaleText, missingRef: false }));
      });
      enabledL.forEach((id) => {
        if (seen[id]) return;
        seen[id] = true;
        let checked = true;
        if (dom && dom.lora[id] && dom.lora[id].checked !== undefined) checked = dom.lora[id].checked;
        let scaleText = formatScale(Object.prototype.hasOwnProperty.call(scales, id) ? scales[id] : 1);
        if (dom && dom.lora[id] && dom.lora[id].scale !== undefined) scaleText = dom.lora[id].scale;
        rows.push(loraRowHtml({ id: id, name: id, file_exists: false }, {
          role: role, m: m, checked: checked, scaleText: scaleText, missingRef: true,
        }));
      });
      if (!rows.length) {
        const msg = !store.loraLoaded && store.loraError ? store.loraError
          : (!store.loraLoaded ? T("正在读取全局 LoRA 清单…")
            : T("全局还没有 LoRA；请到 harness 功能（全局）上传"));
        loraBox.innerHTML = `<div class="hint${store.loraError ? " warn" : ""}">${esc(msg)}</div>`;
      } else {
        loraBox.innerHTML = rows.join("");
      }
      if (loraBox.setAttribute) loraBox.setAttribute("data-ms-role", role);
    }

    if (skillBox) {
      const rows = [];
      const seen = {};
      (store.skills || []).forEach((s) => {
        if (!s) return;
        const id = text(s.id);
        seen[id] = true;
        let checked = enabledS.indexOf(id) >= 0;
        if (dom) {
          const saved = dom.skills[id];
          if (saved && saved.checked !== undefined) checked = saved.checked;
        }
        rows.push(skillRowHtml(s, { role: role, checked: checked, missingRef: false }));
      });
      enabledS.forEach((id) => {
        if (seen[id]) return;
        seen[id] = true;
        let checked = true;
        if (dom && dom.skills[id] && dom.skills[id].checked !== undefined) checked = dom.skills[id].checked;
        rows.push(skillRowHtml({ id: id, name: id, file_exists: false, source: "user" },
          { role: role, checked: checked, missingRef: true }));
      });
      if (!rows.length) {
        const msg = !store.skillLoaded && store.skillError ? store.skillError
          : (!store.skillLoaded ? T("正在读取全局技能清单…")
            : T("全局还没有技能；请到 harness 功能（全局）上传"));
        skillBox.innerHTML = `<div class="hint${store.skillError ? " warn" : ""}">${esc(msg)}</div>`;
      } else {
        skillBox.innerHTML = rows.join("");
      }
      if (skillBox.setAttribute) skillBox.setAttribute("data-ms-role", role);
    }
    updateCardSummaries(role, m);
  }

  // ---------------- 汇总与“待保存勾选 / 已自动保存缩放”提示 ----------------
  function updateCardSummaries(role, m) {
    const r = text(role || store.cardRole);
    const model = m || (state.data && state.data.models && state.data.models[r]);
    if (!model) return;
    const loraChecked = collectChecked("lora");
    if (loraChecked !== null) {
      let size = 0;
      let missing = 0;
      let baseWarn = 0;
      loraChecked.forEach((id) => {
        const item = A.findById ? A.findById(store.loras, id) : null;
        if (!item) { missing += 1; return; }
        size += Number(item.size) || 0;
        if (item.file_exists === false) missing += 1;
        if (baseMismatch(item, model)) baseWarn += 1;
      });
      const summary = $("#loraCardSummary");
      if (summary) {
        let s;
        if (!loraChecked.length) s = T("未启用 LoRA");
        else {
          s = T("已启用 {n} 个 LoRA · 合计约 {size}", { n: loraChecked.length, size: A.fmtSize ? A.fmtSize(size) : "—" });
          if (missing) s += " · " + T("{n} 个文件缺失或不在全局清单", { n: missing });
          if (baseWarn) s += " · " + T("{n} 个基座提示不一致（仅供参考）", { n: baseWarn });
        }
        summary.textContent = s;
        const warn = !!(missing || baseWarn);
        if (summary.style) summary.style.color = warn ? "var(--amber)" : "";
      }
      const hint = $("#loraCardHint");
      if (hint) {
        const dirty = !sameList(loraChecked, arr(model, "lora_enabled"));
        hint.textContent = dirty
          ? T("勾选有未保存修改：需点「保存设置」或「应用并重启」；缩放已自动保存")
          : T("勾选随模型卡保存提交，需「应用并重启」才加载/卸载；缩放自动保存，下一条消息前生效（已加载时）");
        if (hint.style) hint.style.color = dirty ? "var(--amber)" : "";
      }
    }
    const skillChecked = collectChecked("skill");
    if (skillChecked !== null) {
      let chars = 0;
      let missing = 0;
      skillChecked.forEach((id) => {
        const item = A.findById ? A.findById(store.skills, id) : null;
        if (!item) { missing += 1; return; }
        chars += Number(item.body_chars) || 0;
        if (item.file_exists === false) missing += 1;
      });
      const summary = $("#skillCardSummary");
      if (summary) {
        let s;
        if (!skillChecked.length) s = T("未启用技能");
        else {
          const tokens = Math.ceil(chars / 2);
          s = T("已启用 {n} 个技能 · 正文合计 {chars} 字（约 {tokens} tokens，粗估）",
            { n: skillChecked.length, chars: chars, tokens: tokens });
          if (missing) s += " · " + T("{n} 个技能缺失或不在全局清单", { n: missing });
        }
        summary.textContent = s;
        if (summary.style) summary.style.color = missing ? "var(--amber)" : "";
      }
      const hint = $("#skillCardHint");
      if (hint) {
        const dirty = !sameList(skillChecked, arr(model, "skills_enabled"));
        hint.textContent = dirty
        ? T("勾选有未保存修改：保存模型卡后下一条消息生效；未保存不生效")
        : T("勾选随模型卡保存提交，保存后下一条消息生效；未保存不生效");
        if (hint.style) hint.style.color = dirty ? "var(--amber)" : "";
      }
    }
  }

  // ---------------- 缩放自动保存（只写该项缩放） ----------------
  const scaleTimers = {};

  function timerKey(role, id) { return text(role) + "::" + text(id); }

  function schedule(role, id, el) {
    const key = timerKey(role, id);
    clearTimeout(scaleTimers[key]);
    scaleTimers[key] = setTimeout(() => {
      delete scaleTimers[key];
      saveScale(role, id, el && el.value);
    }, 700);
  }

  function clearScaleTimer(role, id) {
    const key = timerKey(role, id);
    if (scaleTimers[key]) { clearTimeout(scaleTimers[key]); delete scaleTimers[key]; }
  }

  async function saveScale(role, id, rawValue, opts) {
    const scale = parseScale(rawValue);
    if (scale === null) {
      setStatus(role, id, { kind: "invalid" });
      renderRowStatus(role, id);
      return false;
    }
    const saved = savedScale(role, id);
    if (!(opts && opts.force) && Math.abs(saved - scale) < 1e-9) {
      const st = statusOf(role, id);
      if (st && st.kind === "pending") setStatus(role, id, null);
      const row = rowFor("lora", id);
      if (row && row.querySelector) {
        const input = row.querySelector("input[data-ms-scale]");
        if (input) input.value = formatScale(scale);
      }
      renderRowStatus(role, id);
      return true;
    }
    setStatus(role, id, { kind: "pending" });
    renderRowStatus(role, id);
    try {
      const j = await api("/api/model/lora-scale", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: role, id: id, scale: scale }),
      });
      if (j && j.ok === false) throw new Error(j.error || T("保存失败"));
      const returned = Number(j && j.scale);
      const stored = (j && j.scale !== undefined && j.scale !== null && Number.isFinite(returned))
        ? returned : scale;
      const model = state.data && state.data.models && state.data.models[role];
      if (model) {
        if (!model.lora_scales || typeof model.lora_scales !== "object") model.lora_scales = {};
        model.lora_scales[id] = stored;
      }
      if (store.cardRole === role) {
        const row = rowFor("lora", id);
        if (row && row.querySelector) {
          const input = row.querySelector("input[data-ms-scale]");
          if (input) {
            const cur = parseScale(input.value);
            if (cur === null || Math.abs(cur - stored) < 1e-9) input.value = formatScale(stored);
          }
        }
      }
      setStatus(role, id, { kind: "ok" });
      if (store.cardRole === role) renderRowStatus(role, id);
      return true;
    } catch (e) {
      setStatus(role, id, { kind: "err", msg: (e && e.message) || String(e) });
      if (store.cardRole === role) renderRowStatus(role, id);
      return false;
    }
  }

  // ---------------- 事件 ----------------
  function roleFromRow(el, fallback) {
    const row = el && el.closest ? el.closest("[data-ms-lora-row]") : null;
    return (row && row.getAttribute("data-ms-role")) || fallback || state.selected;
  }

  function onLoraInput(ev) {
    const el = ev.target;
    if (!el || !el.getAttribute) return;
    const id = el.getAttribute("data-ms-scale");
    if (id == null) return;
    const role = roleFromRow(el, state.selected);
    setStatus(role, id, { kind: "pending" });
    renderRowStatus(role, id);
    schedule(role, id, el);
  }

  function onLoraChange(ev) {
    const el = ev.target;
    if (!el || !el.getAttribute) return;
    if (el.getAttribute("data-ms-lora") != null) updateCardSummaries(store.cardRole);
  }

  function onLoraFocusOut(ev) {
    const el = ev.target;
    if (!el || !el.getAttribute) return;
    const id = el.getAttribute("data-ms-scale");
    if (id == null) return;
    const role = roleFromRow(el, state.selected);
    clearScaleTimer(role, id);
    saveScale(role, id, el.value);
  }

  function onScaleKeydown(ev) {
    if (ev.key !== "Enter") return;
    const el = ev.target;
    if (!el || !el.getAttribute || el.getAttribute("data-ms-scale") == null) return;
    ev.preventDefault();
    if (typeof el.blur === "function") el.blur();
  }

  function onScaleRetry(ev) {
    const t = ev.target && ev.target.closest ? ev.target.closest("[data-ms-scale-retry]") : null;
    if (!t) return;
    const id = t.getAttribute("data-ms-scale-retry");
    if (id == null) return;
    const row = rowFor("lora", id);
    const input = row && row.querySelector ? row.querySelector("input[data-ms-scale]") : null;
    const role = roleFromRow(t, state.selected);
    clearScaleTimer(role, id);
    saveScale(role, id, input ? input.value : "", { force: true });
  }

  function onSkillChange(ev) {
    const el = ev.target;
    if (!el || !el.getAttribute) return;
    if (el.getAttribute("data-ms-skill") != null) updateCardSummaries(store.cardRole);
  }

  function bind() {
    const loraBox = $("#loraCardList");
    if (loraBox) {
      loraBox.addEventListener("input", onLoraInput);
      loraBox.addEventListener("change", onLoraChange);
      loraBox.addEventListener("focusout", onLoraFocusOut);
      loraBox.addEventListener("keydown", onScaleKeydown);
      loraBox.addEventListener("click", onScaleRetry);
    }
    const skillBox = $("#skillCardList");
    if (skillBox) skillBox.addEventListener("change", onSkillChange);
  }

  // ---------------- 与既有流程接线 ----------------
  function fillCard(d, m) {
    if (!m) return;
    const role = text(m.role || state.selected);
    if (!store.scaleStatus) store.scaleStatus = {};
    store.scaleStatus[role] = {};
    store.cardRole = role;
    renderCard(m, d, { fill: true });
    if (!store.loraLoaded && !store.loraLoading && typeof A.loadLoras === "function") A.loadLoras();
    if (!store.skillLoaded && !store.skillLoading && typeof A.loadSkills === "function") A.loadSkills();
  }

  function refreshCardFromLists() {
    const ctx = currentModel();
    if (!ctx) return;
    const clean = !isDirtyNow();
    renderCard(ctx.m, ctx.d, { preserve: true });
    if (clean && typeof window.captureFormBaseline === "function") window.captureFormBaseline();
  }

  function refreshTexts(d, m) {
    if (typeof A.renderAllGlobal === "function") A.renderAllGlobal();
    const ctx = (d && m) ? { d: d, m: m } : currentModel();
    if (!ctx) return;
    renderCard(ctx.m, ctx.d, { preserve: true });
  }

  function applyFields() {
    const lora = collectChecked("lora");
    const skills = collectChecked("skill");
    if (lora === null && skills === null) return null;
    const out = {};
    if (lora !== null) out.lora_enabled = lora;
    if (skills !== null) out.skills_enabled = skills;
    return out;
  }

  A.fillCard = fillCard;
  A.refreshTexts = refreshTexts;
  A.refreshCardFromLists = refreshCardFromLists;
  A.renderCard = renderCard;
  A.applyFields = applyFields;
  A.collectChecked = collectChecked;
  A.saveLoraScale = saveScale;
  A.scaleStatus = statusOf;
  A.setScaleStatus = setStatus;
  A.renderRowStatus = renderRowStatus;
  A.parseScale = parseScale;

  if (typeof $ === "function") bind();
})();
