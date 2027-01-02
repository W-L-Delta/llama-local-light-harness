// my-tools.js —— 控制台模块：「我的工具」自定义工具（示例 / 列表 / 表单 / 试运行 / 启停 / 删除）
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
// 入口位于左栏「harness 功能（模型卡）」的 TLH 工具区（#myToolsSection）。
// 简单参数表单/预览在 my-tools-form.js，复制/打开文件夹/在自定义模式使用在 my-tools-actions.js。
(function () {
  "use strict";

  const Core = window.MyToolsCore;

  function initMyTools() {
    let tools = [];
    let scanErrors = [];
    let editing = null;
    let editingBase = null;
    let editorOrigin = "";
    let trialName = null;

    function setError(message) {
      const box = $("#myToolsError");
      if (!box) return;
      box.textContent = message ? T("错误：{msg}", { msg: message }) : "";
      box.hidden = !message;
    }

    function setHint(message) {
      const box = $("#myToolsHint");
      if (box) box.textContent = message || "—";
    }

    function apiMessage(err) {
      const body = err && err.body;
      const rows = body && Array.isArray(body.errors) ? body.errors : [];
      const parts = [];
      rows.forEach((row) => {
        const field = String((row && row.field) || "");
        const msg = String((row && row.message) || "");
        if (field || msg) parts.push(field ? field + "：" + msg : msg);
      });
      if (parts.length) return parts.join("；");
      return String((body && body.error) || (err && err.message) || err);
    }

    function knownNames() {
      const names = tools.map((item) => String((item && item.name) || "")).filter(Boolean);
      scanErrors.forEach((item) => {
        const slug = String((item && item.slug) || "");
        if (slug) names.push("custom_" + slug);
      });
      return names;
    }

    function statusText(tool) {
      return tool && tool.enabled ? T("已启用") : T("已停用");
    }

    function suggestedText(tool) {
      const modes = tool && tool.suggested && Array.isArray(tool.suggested.modes)
        ? tool.suggested.modes : [];
      if (!modes.length) return "";
      const labels = { standard: "标准", office: "办公", code: "代码" };
      return T("建议用途：{modes}", {
        modes: modes.map((mode) => T(labels[String(mode)] || String(mode))).join("、"),
      });
    }

    function renderSummary() {
      const box = $("#myToolsSummary");
      if (!box) return;
      const enabled = tools.filter((item) => item && item.enabled).length;
      box.textContent = T("我的工具：{n} 个（启用 {e}）", { n: tools.length, e: enabled });
    }

    function renderExamples() {
      const box = $("#myToolsExampleList");
      if (!box) return;
      const examples = (Core && Core.EXAMPLES) || [];
      box.innerHTML = examples.map((example) => {
        const writes = Core.normalizeWrites((example.manifest || {}).writes);
        const writeText = writes.params.length
          ? T("写入声明：是（{names}）", { names: writes.params.join("、") })
          : T("写入声明：否（代码仍以 full 权限运行）");
        return '<div class="my-tools-example">'
          + "<b>" + esc(T(example.title)) + "</b>"
          + '<div class="hint">' + esc(T(example.summary)) + "</div>"
          + '<div class="my-tools-risk">' + esc(T(example.risk)) + "</div>"
          + '<div class="hint">' + esc(writeText) + "</div>"
          + '<div class="rowline"><button class="btn ghost" type="button" data-mt-example="'
          + esc(example.id) + '">' + esc(T("从示例开始")) + "</button></div>"
          + "</div>";
      }).join("");
    }

    function renderEditorHint() {
      const hint = $("#myToolsEditorHint");
      if (!hint) return;
      if (editing) {
        hint.textContent = "—";
      } else if (editorOrigin === "example") {
        hint.textContent = T("示例默认不启用；保存后仍需在列表里手动启用，并在当前卡的自定义工具清单里勾选。");
      } else if (editorOrigin === "copy") {
        hint.textContent = T("副本沿用原工具的启用状态与风险设置；保存不会改动原工具。");
      } else {
        hint.textContent = T("工具名填 slug（如 hello）或完整名 custom_hello");
      }
    }

    function showEditor(tool, preset) {
      const box = $("#myToolsEditor");
      if (!box) return;
      const base = preset && preset.base ? preset.base
        : (tool ? Core.fromTool(tool, { copy: false }) : null);
      const manifest = base || {};
      editing = tool ? String(tool.name || "") : null;
      editingBase = base;
      editorOrigin = preset && preset.origin ? String(preset.origin) : "";
      const params = manifest.params && typeof manifest.params === "object"
        ? manifest.params : { type: "object", properties: {} };
      $("#myToolsEditorTitle").textContent = tool
        ? T("编辑工具：{name}", { name: tool.name || "" })
        : T("新建工具");
      $("#myToolsName").value = tool ? String(tool.slug || "")
        : (preset ? String(manifest.name || "") : "");
      $("#myToolsName").disabled = !!tool;
      $("#myToolsDisplayName").value = manifest.display_name
        ? String(manifest.display_name) : (tool ? String(tool.display_name || "") : "");
      $("#myToolsDescription").value = String(manifest.description || "");
      $("#myToolsTimeout").value = String(manifest.timeout_ms || 15000);
      $("#myToolsEnabled").checked = manifest.enabled !== undefined ? !!manifest.enabled : true;
      $("#myToolsParams").value = JSON.stringify(params, null, 2);
      $("#myToolsCode").value = preset
        ? String(preset.code || "")
        : (tool && typeof tool.source_code === "string" ? tool.source_code : "");
      if (window.MyToolsForm) {
        window.MyToolsForm.load(params, { editing: editing, base: editingBase });
      }
      renderEditorHint();
      box.hidden = false;
      const trial = $("#myToolsTrialBox");
      if (trial) trial.hidden = true;
    }

    function renderList() {
      const box = $("#myToolsList");
      if (!box) return;
      renderSummary();
      if (!tools.length) {
        box.innerHTML = '<span class="hint">' + esc(T("还没有自定义工具")) + "</span>";
        return;
      }
      box.innerHTML = tools.map((tool) => {
        const name = String(tool.name || "");
        const title = String(tool.display_name || name);
        const stats = tool.schema_stats || {};
        const meta = T("v{v} · 参数 {p} 个 · 约 {tok} token · {status}", {
          v: tool.version || 1,
          p: Number(stats.properties || 0),
          tok: Number(stats.estimated_tokens || 0),
          status: statusText(tool),
        });
        const suggested = suggestedText(tool);
        return '<div class="my-tools-item" data-tool="' + esc(name) + '">'
          + '<div class="my-tools-main"><b>' + esc(title) + "</b> "
          + '<span class="hint">' + esc(name) + "</span>"
          + '<div class="hint">' + esc(meta) + "</div>"
          + (suggested ? '<div class="hint">' + esc(suggested) + "</div>" : "")
          + "</div>"
          + '<div class="rowline">'
          + '<button class="btn ghost" type="button" data-mt="trial">' + esc(T("试运行")) + "</button>"
          + '<button class="btn ghost" type="button" data-mt="edit">' + esc(T("编辑")) + "</button>"
          + '<button class="btn ghost" type="button" data-mt="copy">' + esc(T("复制")) + "</button>"
          + '<button class="btn ghost" type="button" data-mt="folder">' + esc(T("打开文件夹")) + "</button>"
          + '<button class="btn ghost" type="button" data-mt="use">' + esc(T("在自定义模式中使用")) + "</button>"
          + '<button class="btn ghost" type="button" data-mt="toggle">'
          + esc(tool.enabled ? T("停用") : T("启用")) + "</button>"
          + '<button class="btn ghost" type="button" data-mt="delete">' + esc(T("删除")) + "</button>"
          + "</div></div>";
      }).join("");
    }

    function showScanErrors(errors) {
      const list = Array.isArray(errors) ? errors : [];
      if (!list.length) return;
      const parts = list.slice(0, 3).map((item) => {
        const slug = String((item && item.slug) || "");
        const rows = Array.isArray(item && item.errors) ? item.errors : [];
        const msg = rows.map((row) => String((row && row.message) || ""))
          .filter(Boolean).join("；") || String((item && item.message) || "");
        return T("扫描错误：{slug}：{msg}", { slug: slug || "—", msg: msg || "—" });
      });
      if (list.length > 3) parts.push(T("…另有 {n} 条", { n: list.length - 3 }));
      setError(parts.join(" | "));
    }

    async function loadTools() {
      setHint(T("加载中…"));
      try {
        const data = await api("/api/custom-tools/list", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
        tools = Array.isArray(data.tools) ? data.tools : [];
        scanErrors = Array.isArray(data.errors) ? data.errors : [];
        setError("");
        showScanErrors(scanErrors);
        setHint("");
        renderList();
        renderExamples();
      } catch (err) {
        setHint("");
        setError(apiMessage(err));
      }
    }

    async function openEditor(name) {
      setError("");
      try {
        const data = await api("/api/custom-tools/get", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: name, include_source: true }),
        });
        if (!data || !data.tool) throw new Error(T("读取工具失败"));
        showEditor(data.tool);
      } catch (err) {
        setError(apiMessage(err));
      }
    }

    function buildEditorPayload() {
      const text = String($("#myToolsTimeout").value || "").trim();
      if (!text) throw new Error(T("请填写超时（毫秒）"));
      const timeout = Number(text);
      if (!Number.isInteger(timeout) || timeout < 100 || timeout > 60000) {
        throw new Error(T("超时必须是 100–60000 的整数毫秒"));
      }
      const parts = window.MyToolsForm.read();
      if (!parts.ok) throw new Error(parts.message);
      return Core.buildPayload({
        editing: editing,
        name: $("#myToolsName").value,
        base: editingBase,
        displayName: $("#myToolsDisplayName").value,
        description: $("#myToolsDescription").value,
        timeoutMs: timeout,
        enabled: !!$("#myToolsEnabled").checked,
        code: $("#myToolsCode").value,
        mode: parts.mode,
        params: parts.params,
        formItems: parts.formItems,
      });
    }

    async function saveEditor() {
      let payload;
      try {
        payload = buildEditorPayload();
      } catch (err) {
        setError(String((err && err.message) || err));
        return;
      }
      const btn = $("#myToolsSave");
      if (btn) btn.disabled = true;
      try {
        const url = editing ? "/api/custom-tools/update" : "/api/custom-tools/create";
        await api(url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        editing = null;
        editingBase = null;
        editorOrigin = "";
        if (window.MyToolsForm) window.MyToolsForm.clear();
        const box = $("#myToolsEditor");
        if (box) box.hidden = true;
        setError("");
        await loadTools();
      } catch (err) {
        const body = err && err.body;
        if (body && body.code === "already_exists") {
          setHint(T("工具名冲突：{name} 已存在，请换一个 custom_ 名字。", { name: payload.name }));
        }
        setError(apiMessage(err));
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    function openTrial(name) {
      trialName = name;
      $("#myToolsTrialTitle").textContent = T("试运行：{name}", { name: name });
      $("#myToolsTrialHint").textContent = "—";
      $("#myToolsTrialResult").textContent = "";
      $("#myToolsTrialBox").hidden = false;
      const editor = $("#myToolsEditor");
      if (editor) editor.hidden = true;
    }

    function ensurePanelOpen() {
      const panel = $("#myToolsPanel");
      const toggle = $("#myToolsToggle");
      if (!panel || !panel.hidden) return;
      panel.hidden = false;
      if (toggle) toggle.textContent = T("收起");
      loadTools();
    }

    async function runTrial() {
      if (!trialName) return;
      let args;
      try {
        args = JSON.parse($("#myToolsTrialArgs").value || "{}");
      } catch (err) {
        setError(T("参数 JSON 无法解析：{msg}", {
          msg: String((err && err.message) || err),
        }));
        return;
      }
      const workspace = String($("#myToolsTrialWorkspace").value || "").trim();
      const payload = { name: trialName, args: args };
      if (workspace) payload.workspace = workspace;
      const btn = $("#myToolsTrialRun");
      if (btn) btn.disabled = true;
      $("#myToolsTrialHint").textContent = T("运行中…");
      $("#myToolsTrialResult").textContent = "";
      try {
        const result = await api("/api/custom-tools/trial-run", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const code = result.exit_code === null || result.exit_code === undefined
          ? "—" : String(result.exit_code);
        $("#myToolsTrialHint").textContent = T("退出码 {code} · {ms} ms", {
          code: code,
          ms: Number(result.elapsed_ms || 0),
        });
        const lines = [];
        if (result.stdout) lines.push(String(result.stdout));
        if (result.stderr) lines.push(T("错误输出：{text}", { text: String(result.stderr) }));
        if (!result.ok && result.error) lines.push(T("错误：{msg}", { msg: String(result.error) }));
        if (!lines.length) lines.push(T("（无输出）"));
        $("#myToolsTrialResult").textContent = lines.join("\n");
      } catch (err) {
        $("#myToolsTrialHint").textContent = "—";
        setError(apiMessage(err));
      } finally {
        if (btn) btn.disabled = false;
      }
    }

    async function toggleTool(name) {
      const tool = tools.find((item) => item && item.name === name);
      if (!tool) return;
      try {
        await api("/api/custom-tools/set-enabled", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: name, enabled: !tool.enabled }),
        });
        await loadTools();
      } catch (err) {
        setError(apiMessage(err));
      }
    }

    async function deleteTool(name) {
      if (!confirm(T("删除自定义工具 {name}？", { name: name }))) return;
      try {
        await api("/api/custom-tools/delete", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: name }),
        });
        if (editing === name) editing = null;
        if (trialName === name) trialName = null;
        await loadTools();
      } catch (err) {
        setError(apiMessage(err));
      }
    }

    function openExample(id) {
      const examples = (Core && Core.EXAMPLES) || [];
      const example = examples.find((item) => item && item.id === id);
      if (!example) {
        setError(T("未找到工具：{name}", { name: id }));
        return;
      }
      const name = Core.uniqueName(example.manifest.name, knownNames());
      const base = Core.fromExample(example, name);
      setError("");
      ensurePanelOpen();
      showEditor(null, { base: base, origin: "example", code: example.code });
    }

    function findTool(name) {
      return tools.find((item) => item && item.name === name) || null;
    }

    function bind() {
      const toggle = $("#myToolsToggle");
      if (toggle) {
        toggle.addEventListener("click", () => {
          const panel = $("#myToolsPanel");
          if (!panel) return;
          panel.hidden = !panel.hidden;
          toggle.textContent = panel.hidden ? T("展开") : T("收起");
          if (!panel.hidden) loadTools();
        });
      }
      const reload = $("#myToolsReload");
      if (reload) reload.addEventListener("click", loadTools);
      const fresh = $("#myToolsNew");
      if (fresh) fresh.addEventListener("click", () => { setError(""); showEditor(null); });
      const examplesBox = $("#myToolsExampleList");
      if (examplesBox) {
        examplesBox.addEventListener("click", (ev) => {
          const btn = ev.target && ev.target.closest ? ev.target.closest("[data-mt-example]") : null;
          if (!btn) return;
          openExample(btn.getAttribute("data-mt-example") || "");
        });
      }
      const list = $("#myToolsList");
      if (list) {
        list.addEventListener("click", (ev) => {
          const btn = ev.target && ev.target.closest ? ev.target.closest("[data-mt]") : null;
          if (!btn) return;
          const item = btn.closest("[data-tool]");
          const name = item ? item.getAttribute("data-tool") : "";
          if (!name) return;
          const action = btn.getAttribute("data-mt");
          if (action === "edit") openEditor(name);
          else if (action === "trial") openTrial(name);
          else if (action === "toggle") toggleTool(name);
          else if (action === "delete") deleteTool(name);
          else {
            const map = { copy: "copyTool", folder: "openToolFolder", use: "useInCustomMode" };
            const actions = window.MyToolsActions;
            const fn = map[action] && actions ? actions[map[action]] : null;
            if (typeof fn !== "function") {
              if (map[action]) setError(T("管理动作模块未加载"));
              return;
            }
            fn(name);
          }
        });
      }
      const save = $("#myToolsSave");
      if (save) save.addEventListener("click", saveEditor);
      const cancel = $("#myToolsCancel");
      if (cancel) {
        cancel.addEventListener("click", () => {
          const box = $("#myToolsEditor");
          if (box) box.hidden = true;
          editing = null;
          editingBase = null;
          editorOrigin = "";
          if (window.MyToolsForm) window.MyToolsForm.clear();
        });
      }
      const trialRun = $("#myToolsTrialRun");
      if (trialRun) trialRun.addEventListener("click", runTrial);
      const trialClose = $("#myToolsTrialClose");
      if (trialClose) {
        trialClose.addEventListener("click", () => {
          const box = $("#myToolsTrialBox");
          if (box) box.hidden = true;
          trialName = null;
        });
      }
    }

    window.MyToolsUI = {
      knownNames: knownNames,
      setError: setError,
      setHint: setHint,
      findTool: findTool,
      reloadTools: loadTools,
      openPreset: function (base, origin, code) {
        showEditor(null, { base: base, origin: origin, code: code });
      },
    };

    bind();
    window.refreshMyTools = function () {
      const panel = $("#myToolsPanel");
      const toggle = $("#myToolsToggle");
      if (toggle && panel) toggle.textContent = panel.hidden ? T("展开") : T("收起");
      renderExamples();
      renderList();
      const editor = $("#myToolsEditor");
      if (editor && !editor.hidden) {
        $("#myToolsEditorTitle").textContent = editing
          ? T("编辑工具：{name}", { name: editing }) : T("新建工具");
        if (window.MyToolsForm) window.MyToolsForm.renderAll();
        renderEditorHint();
      }
    };
    renderExamples();
    loadTools();
  }

  initMyTools();
})();
