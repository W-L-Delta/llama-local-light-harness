// render.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  let promptModel = null;

  // 后端给的判定/原因文案是中文，已知的句式和句首按词表换成英文；
  // 认不出来的（新的后端文案）原样显示，属于「后端细节保持原样」。
  function trustReasonText(reason) {
    const r = String(reason || "");
    if (!r) return "";
    const tool = r.match(/^模板支持工具，但只有约 ([\d.]+)B，工具调用容易跑偏$/);
    if (tool) return T("模板支持工具，但只有约 {n}B，工具调用容易跑偏", { n: tool[1] });
    const params = r.match(/^约 ([\d.]+)B$/);
    if (params) return T("约 {n}B", { n: params[1] });
    const quant = r.match(/^量化 (.+) ×([\d.]+)$/);
    if (quant) return T("量化 {q} ×{v}", { q: quant[1], v: quant[2] });
    const score = r.match(/^E≈([\d.]+)$/);
    if (score) return T("E≈{n}", { n: score[1] });
    return T(r);
  }

  function visionReasonText(reason) {
    const r = String(reason || "");
    if (!r) return "";
    const missing = r.match(/^投影文件不存在：(.*)$/);
    if (missing) return T("投影文件不存在：{file}", { file: missing[1] });
    // 兼容旧版本状态文案（只读展示）
    const mismatchOld = r.match(/^投影与模型名不匹配，已禁用：(.*)$/);
    if (mismatchOld) return T("投影与模型名不匹配，已禁用：{file}", { file: mismatchOld[1] });
    const dimBadOld = r.match(/^投影维度与模型不匹配（(\d+) ≠ (\d+)），已禁用：(.*)$/);
    if (dimBadOld) {
      return T("投影维度与模型不匹配（{proj} ≠ {embd}），已禁用：{file}",
        { proj: dimBadOld[1], embd: dimBadOld[2], file: dimBadOld[3] });
    }
    const mismatch = r.match(/^投影与模型名不匹配，仍可使用：(.*)$/);
    if (mismatch) return T("投影与模型名不匹配，仍可使用：{file}", { file: mismatch[1] });
    const dimBad = r.match(/^投影维度与模型不匹配（(\d+) ≠ (\d+)），仍可使用：(.*)$/);
    if (dimBad) {
      return T("投影维度与模型不匹配（{proj} ≠ {embd}），仍可使用：{file}",
        { proj: dimBad[1], embd: dimBad[2], file: dimBad[3] });
    }
    const dimUnknown = r.match(/^投影维度无法校验（GGUF 元数据不可读），仍可使用：(.*)$/);
    if (dimUnknown) return T("投影维度无法校验（GGUF 元数据不可读），仍可使用：{file}", { file: dimUnknown[1] });
    const dimReady = r.match(/^视觉可用（(.*)，维度匹配）$/);
    if (dimReady) return T("视觉可用（{file}，维度匹配）", { file: dimReady[1] });
    const ready = r.match(/^视觉可用（(.*)）$/);
    if (ready) return T("视觉可用（{file}）", { file: ready[1] });
    return T(r);
  }

  // /api/state.warning：配置文件为空/损坏时后端只给一句提示（照常出页面），
  // 以前前端从不读它，#confBanner 是死元素——会把它当成「全新安装」继续写坏配置。
  function confWarningText(warning) {
    const w = String(warning || "");
    if (!w) return "";
    const broken = w.match(/^配置文件为空或无法解析：(.*)（当前按默认值显示；写配置前请先检查该文件是否损坏）$/);
    if (broken) {
      return T("配置文件为空或无法解析：{conf}（当前按默认值显示；写配置前请先检查该文件是否损坏）",
        { conf: broken[1] });
    }
    return T(w);
  }

  function renderConfBanner(warning) {
    const el = $("#confBanner");
    if (!el) return;
    const text = confWarningText(warning);
    if (text) {
      // 2.5s 轮询会反复进来：文字没变就别重写节点，否则 role="alert" 会反复读屏播报
      if (el.textContent !== text) el.textContent = text;
      el.classList.remove("hidden");
    } else {
      el.textContent = "";
      el.classList.add("hidden");
    }
  }

  // ---------------- 渲染 ----------------
  function renderModels() {
    const d = state.data;
    if (!d) return;
    const box = $("#modelList");
    // 空卡槽（没有模型文件的卡，比如清空后的 base）不显示：没有模型卡时直接给空状态，
    // 不再留一张「空卡槽」占位
    const list = Object.values(d.models).filter((m) => !m.empty);
    // 卡片超过 6 张时默认折叠第 7 张起；
    // state.modelsExpanded 为 null 表示「按默认走」，点过按钮后按操作者的选择来
    const FOLD_AFTER = 6;
    const folded = list.length > FOLD_AFTER;
    const selIdx = list.findIndex((m) => m.role === state.selected);
    const autoExpand = folded && selIdx >= FOLD_AFTER;   // 选中的卡在折叠区：自动展开
    const expanded = folded && (state.modelsExpanded === null || state.modelsExpanded === undefined
      ? autoExpand
      : !!state.modelsExpanded);
    // 签名里要带上常驻池状态：卡片上渲染了常驻勾选框/端口/显存，
    // 只比 models 字段的话，开常驻、启动实例后卡片不会重建（看起来像没生效）
    const sig = list.map((m) => [
      m.role, m.exists, m.size, m.bundle_size, m.weights_size,
      m.label,
      m.engram_quant, m.engram_size, m.mtp_size, m.mmproj_size,
      m.alias, m.ngl, m.ctx,
      m.schema_version, m.schema_supported_version, m.schema_needs_migration,
      d.loaded && d.loaded.id === m.alias,
    ].join("|")).join(";") + "||" + JSON.stringify(d.pool || {});
    if (box.dataset.sig === sig) {
      box.classList.toggle("show-all", expanded);
      syncModelsFoldButton();
      box.querySelectorAll(".model").forEach((el) => {
        el.classList.toggle("selected", el.dataset.role === state.selected);
      });
      return;
    }
    box.dataset.sig = sig;
    if (!list.length) {
      // 一张模型卡都没有（全空槽，比如刚清空 base）：直接提示去新建，不留占位卡
      box.classList.remove("show-all");
      box.innerHTML = `<p style="grid-column:1/-1;color:#8a97a8;font-size:12px;margin:0">`
        + esc(T("还没有模型卡 · 点「＋ 新建模型卡」添加一张")) + `</p>`;
      syncModelsFoldButton();
      return;
    }
    const partGB = (n) => {
      const v = Number(n) || 0;
      return (v / 1024 ** 3).toFixed(2);
    };
    box.innerHTML = list.map((m, i) => {
      const running = (d.loaded && d.loaded.id === m.alias);
      // 空槽已被过滤掉；这里只可能是「配了卡但模型文件不在磁盘上」的坏卡，照样显示，
      // 让操作者能删掉它或改路径，不至于凭空消失
      const missing = !m.exists;
      // 模型卡用卡自己的名字；display_name 只是聊天页的显示名，不改卡面
      const name = m.label;
      const totalBytes = (m.bundle_size != null) ? m.bundle_size : m.size;
      const meta = missing
        ? T("原文件不在磁盘上：{file} · 请改配置里的路径或删除这张卡", { file: esc(String(m.file || "").split(/[\\/]/).pop()) })
        : fmtGB(totalBytes) + " · ctx " + fmtNum(m.ctx) + " · ngl " + m.ngl;
      // 卡详情四分量（主干 / Engram / 草稿头 / 投影）与合计；只对带附件的卡展开
      const partLine = (!missing && (m.engram_present || (m.mtp_size || 0) > 0 || (m.mmproj_size || 0) > 0))
        ? `<div class="m-parts">${[
            esc(T("主干 {quant} {gb} GB", {
              quant: m.quant || quantOf(m.file) || "?",
              gb: partGB(m.weights_size != null ? m.weights_size : m.size),
            })),
            esc(T("Engram {quant} {gb} GB", {
              quant: m.engram_quant || "?", gb: partGB(m.engram_size),
            })),
            esc(T("草稿头 {gb} GB", { gb: partGB(m.mtp_size) })),
            esc(T("投影 {gb} GB", { gb: partGB(m.mmproj_size) })),
            esc(T("合计 {gb} GB", { gb: partGB(totalBytes) })),
          ].join(" · ")}</div>`
        : "";
      const pool = d.pool || {};
      const inst = (pool.instances || {})[m.role] || null;
      const resident = !!(inst && inst.running);
      const poolOn = !!pool.enabled && !missing;
      const box = poolOn
        ? `<label class="m-pool" title="${esc(T("勾选后这个模型会一直占着显存"))}"><input type="checkbox" data-pool="${esc(m.role)}"${(pool.models || []).includes(m.role) ? " checked" : ""}><span>${esc(T("常驻"))}</span></label>`
        : "";
      const instMeta = poolOn && inst
        ? (inst.running
            ? T(" · 端口 {port} · 显存 {vram} MiB · 内存 {ram} MiB", {
                port: inst.port,
                vram: Math.round(inst.vram_measured_mb || inst.vram_mb || inst.vram_est_mb || 0),
                ram: Math.round(inst.ram_measured_mb || inst.ram_est_mb || 0),
              })
            : (inst.port_busy
                ? (inst.port_owner
                    ? T(" · 端口 {port} 被占用（{owner}）", { port: inst.port, owner: esc(inst.port_owner) })
                    : T(" · 端口 {port} 被占用", { port: inst.port }))
                : ((pool.models || []).includes(m.role) ? T(" · 未启动（端口 {port}）", { port: inst.port }) : "")))
        : "";
      return `<div class="model ${folded && i >= FOLD_AFTER ? "beyond-fold" : ""} ${m.role === state.selected ? "selected" : ""} ${missing ? "missing" : ""}" data-role="${esc(m.role)}" role="button" tabindex="0">
        ${m.builtin === false ? `<span class="m-del" role="button" tabindex="0" data-del="${esc(m.role)}" aria-label="${esc(T("删除这张模型卡"))}" title="${esc(T("删除这张模型卡"))}">×</span>` : ""}
        <div class="m-top">
          <span class="m-name">${(running || resident) ? '<i class="run-dot"></i>' : ""}${esc(name)}</span>
          <span class="m-top-actions">
            <span class="m-rename" role="button" tabindex="0" data-rename="${esc(m.role)}" title="${esc(T("设置聊天页里的模型显示名（不改模型卡名字）"))}">${esc(T("聊天显示名"))}</span>
            <span class="m-copy" role="button" tabindex="0" data-copy="${esc(m.alias)}" title="${esc(T("复制模型 ID"))}">${esc(T("复制"))}</span>
            ${missing ? `<span class="m-slot">${esc(m.role)}</span>` : `<span class="m-badge">${esc(quantOf(m.file))}</span>`}
          </span>
        </div>
        <div class="m-meta">${running ? `<span class="m-run-txt">${esc(T("运行中"))}</span> · ` : (resident ? `<span class="m-run-txt">${esc(T("常驻中"))}</span> · ` : "")}${meta}${m.schema_needs_migration ? ` <span class="m-mig" title="${esc(T("旧 schema_version：{old}→{new}；到「harness 功能（模型卡）→ 配置迁移」预检，不会自动写入。", { old: String(m.schema_version ?? "—"), new: String(m.schema_supported_version ?? "—") }))}">${esc(T("旧 schema v{old}→v{new}", { old: String(m.schema_version ?? "—"), new: String(m.schema_supported_version ?? "—") }))}</span>` : ""}</div>
        ${partLine}
        ${m.role === "base" && !missing ? `<button class="m-promote" type="button" data-promote="base" title="${esc(T("把 base 的模型、参数、别名搬成一张普通卡，base 变成空占位槽"))}">${esc(T("转成普通卡"))}</button>` : ""}
        ${(box || instMeta) ? `<div class="m-poolrow">${box}${instMeta ? `<span class="m-instmeta">${instMeta.replace(/^ · /, "")}</span>` : ""}</div>` : ""}
      </div>`;
    }).join("");
    box.classList.toggle("show-all", expanded);
    syncModelsFoldButton();
  }

  // 折叠按钮：模型卡超过 6 张才出现；文案跟展开状态走
  function syncModelsFoldButton() {
    const more = $("#btnMoreModels");
    const d = state.data;
    if (!more || !d) return;
    const list = Object.values(d.models).filter((m) => !m.empty);   // 空槽不显示，也不参与折叠计数
    const folded = list.length > 6;
    const expanded = $("#modelList").classList.contains("show-all");
    more.classList.toggle("hidden", !folded);
    if (folded) {
      more.textContent = expanded
        ? T("收起多出的模型卡")
        : T("再显示 {n} 张模型卡", { n: list.length - 6 });
    }
  }

  const moreModelsBtn = $("#btnMoreModels");
  if (moreModelsBtn) {
    moreModelsBtn.addEventListener("click", () => {
      const box = $("#modelList");
      state.modelsExpanded = !box.classList.contains("show-all");
      box.dataset.sig = "";     // 强制重建：beyond-fold 类在重建时算
      renderModels();
    });
  }

  // 没设 [panel] token 时提示一次（共享主机风险），不阻断使用。
  function tokenHintOnce(d) {
    if (!d || !d.auth || d.auth.enabled) return;
    try {
      if (localStorage.getItem("tlh-no-token-hint") === "1") return;
      localStorage.setItem("tlh-no-token-hint", "1");
    } catch (e) {
      return;   // 隐私模式拿不到 storage：宁可不提示，也不要每次刷新都弹
    }
    toast(T("未设置访问口令：同一台电脑上的其它程序也能调用面板工具。多人共用这台机器时，请在 [panel] token 里设一个口令。"));
  }

  async function refresh() {
    try {
      const d = await api("/api/state");
      const first = !state.data;
      state.data = d;
      renderConfBanner(d && d.warning);
      if (first) {
        state.selected = d.active;
        fillForm();
        renderLogs();
      }
      renderModels();
      renderStatus();
      if (typeof refreshHarnessSummary === "function") refreshHarnessSummary();
      tokenHintOnce(d);
      renderTrust();
      refreshTips();
    } catch (e) {
      toast(T("无法连接面板后端：{msg}", { msg: e.message }), true);
    }
  }
