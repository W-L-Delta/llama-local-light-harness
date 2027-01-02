// my-tools-form.js —— 「我的工具」编辑器的简单参数表单、原始 JSON Schema 切换、模型预览与风险摘要。
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML；纯函数在 my-tools-core.js。
(function () {
  "use strict";

  const Core = window.MyToolsCore;
  let editorMode = "simple";
  let paramHintKind = "";
  let currentEditing = null;
  let currentBase = null;

  function setParamHint(message, kind) {
    const box = $("#myToolsParamHint");
    if (!box) return;
    box.textContent = message || "—";
    paramHintKind = message ? (kind || "notice") : "";
  }

  function readParamRows() {
    return Array.from(document.querySelectorAll("#myToolsParamRows .my-tools-param-row")).map((row) => ({
      name: String((row.querySelector("[data-param-name]") || {}).value || ""),
      type: String((row.querySelector("[data-param-type]") || {}).value || "text"),
      required: !!(row.querySelector("[data-param-required]") || {}).checked,
      description: String((row.querySelector("[data-param-desc]") || {}).value || ""),
    }));
  }

  function renderParamRows(items) {
    const box = $("#myToolsParamRows");
    if (!box) return;
    const rows = Array.isArray(items) ? items : [];
    if (!rows.length) {
      box.innerHTML = '<span class="hint">' + esc(T("还没有参数输入项；工具将接收空参数对象。")) + "</span>";
      return;
    }
    box.innerHTML = rows.map((item) => {
      const type = ["text", "number", "boolean"].indexOf(item.type) >= 0 ? item.type : "text";
      const options = ["text", "number", "boolean"].map((value) =>
        '<option value="' + value + '"' + (value === type ? " selected" : "") + ">" + value + "</option>"
      ).join("");
      return '<div class="my-tools-param-row">'
        + '<input type="text" data-param-name placeholder="' + esc(T("参数名")) + '" value="'
        + esc(item.name || "") + '" spellcheck="false">'
        + '<select data-param-type aria-label="' + esc(T("参数类型")) + '">' + options + "</select>"
        + '<label class="my-tools-param-flag"><input type="checkbox" data-param-required'
        + (item.required ? " checked" : "") + "> <span>" + esc(T("必填")) + "</span></label>"
        + '<input type="text" data-param-desc placeholder="' + esc(T("说明")) + '" value="'
        + esc(item.description || "") + '">'
        + '<button class="btn ghost" type="button" data-param-remove aria-label="'
        + esc(T("移除输入项")) + '" title="' + esc(T("移除输入项")) + '">×</button>'
        + "</div>";
    }).join("");
  }

  function paramErrorText(error) {
    if (!error) return "";
    if (error.code === "name_invalid") {
      return T("参数名称不合法：{name}（字母/数字/下划线/连字符，字母或下划线开头）", {
        name: error.name || "—",
      });
    }
    if (error.code === "name_duplicate") {
      return T("参数名称重复：{name}", { name: error.name || "—" });
    }
    if (error.code === "type_invalid") {
      return T("参数类型只能是 text / number / boolean");
    }
    return T("参数输入项有误，先修正后再预览。");
  }

  function modeUi() {
    const advanced = editorMode === "advanced";
    const box = $("#myToolsAdvancedBox");
    if (box) box.hidden = !advanced;
    const rows = $("#myToolsParamRows");
    if (rows) rows.hidden = advanced;
    const btn = $("#myToolsParamAdvanced");
    if (btn) {
      btn.textContent = T(advanced ? "返回简单表单" : "高级：原始 JSON Schema");
      btn.setAttribute("aria-pressed", advanced ? "true" : "false");
    }
    const add = $("#myToolsParamAdd");
    if (add) add.disabled = advanced;
  }

  function refreshPreview() {
    const preview = $("#myToolsPreview");
    if (!preview) return;
    let schema = null;
    if (editorMode === "advanced") {
      const parsed = Core.parseSchema($("#myToolsParams").value);
      if (!parsed.ok) {
        preview.textContent = T("参数 schema 当前无法解析，先修正 JSON 后再预览。");
        if (paramHintKind !== "error") {
          setParamHint(T("参数 schema 当前无法解析，先修正 JSON 后再预览。"), "error");
        }
        return;
      }
      schema = parsed.schema;
      if (paramHintKind === "error") setParamHint("");
    } else {
      const built = Core.formToSchema(readParamRows());
      if (built.errors.length) {
        setParamHint(paramErrorText(built.errors[0]), "error");
        preview.textContent = T("参数输入项有误，先修正后再预览。");
        return;
      }
      schema = built.schema;
      if (paramHintKind === "error") setParamHint("");
    }
    const nameText = currentEditing || Core.normalizeName($("#myToolsName").value);
    const desc = String($("#myToolsDescription").value || "").trim();
    preview.textContent = Core.modelPreview(
      nameText, desc || T("（说明为空：保存前请填写说明）"), schema);
  }

  function renderRisk() {
    const box = $("#myToolsRisk");
    if (!box) return;
    const base = currentBase || {};
    let names = Core.normalizeWrites(base.writes).params.slice();
    if (editorMode === "simple") {
      const allowed = {};
      readParamRows().forEach((item) => {
        const name = String((item && item.name) || "").trim();
        if (name) allowed[name] = true;
      });
      names = names.filter((name) => allowed[name]);
    }
    const lines = [
      T("代码在沙箱里以 full 权限运行；可选只读档案与内存配额，仍不能视为绝对安全。"),
      T("T1–T4 四档的免询问次数都为 0：每次调用都需要确认。"),
      T("工具名固定为 custom_ 前缀，不会覆盖内置工具。"),
      T("只有当前模型卡的自定义工具清单勾选后，模型才会看到它。"),
    ];
    if (names.length) {
      lines.push(T("manifest 声明写入参数：{names}；代码可能写入工作区，调用前请核对参数。", {
        names: names.join("、"),
      }));
    } else {
      lines.push(T("manifest 未声明写入参数；代码仍在沙箱里以 full 权限运行，不能当作只读工具。"));
    }
    box.textContent = lines.join("\n");
  }

  function load(params, context) {
    currentEditing = context && context.editing ? String(context.editing) : null;
    currentBase = context && context.base ? context.base : null;
    const converted = Core.schemaToForm(params);
    editorMode = converted.ok ? "simple" : "advanced";
    renderParamRows(converted.ok ? converted.items : []);
    setParamHint("");
    modeUi();
    refreshPreview();
    renderRisk();
  }

  function read() {
    if (editorMode === "advanced") {
      let parsed;
      try {
        parsed = JSON.parse($("#myToolsParams").value || "{}");
      } catch (err) {
        return {
          ok: false,
          message: T("参数 JSON 无法解析：{msg}", {
            msg: String((err && err.message) || err),
          }),
        };
      }
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        return { ok: false, message: T("参数 schema 必须是 JSON 对象") };
      }
      return { ok: true, mode: "advanced", params: parsed };
    }
    const items = readParamRows();
    const built = Core.formToSchema(items);
    if (built.errors.length) return { ok: false, message: paramErrorText(built.errors[0]) };
    return { ok: true, mode: "simple", formItems: items };
  }

  function toggleAdvanced() {
    if (editorMode === "simple") {
      const built = Core.formToSchema(readParamRows());
      if (built.errors.length) {
        setParamHint(paramErrorText(built.errors[0]), "error");
        return;
      }
      editorMode = "advanced";
      $("#myToolsParams").value = JSON.stringify(built.schema, null, 2);
      setParamHint("");
      modeUi();
      refreshPreview();
      renderRisk();
      return;
    }
    const parsed = Core.parseSchema($("#myToolsParams").value);
    if (!parsed.ok) {
      setParamHint(T("参数 schema 当前无法解析，先修正 JSON 后再预览。"), "error");
      return;
    }
    const conv = Core.schemaToForm(parsed.schema);
    if (!conv.ok) {
      setParamHint(T("当前 schema 含嵌套、数组、枚举、默认值或整数等高级字段，只能在「高级：原始 JSON Schema」里编辑。"), "notice");
      return;
    }
    editorMode = "simple";
    renderParamRows(conv.items);
    $("#myToolsParams").value = JSON.stringify(conv.schema, null, 2);
    setParamHint("");
    modeUi();
    refreshPreview();
    renderRisk();
  }

  function renderAll() {
    if (editorMode === "simple") renderParamRows(readParamRows());
    modeUi();
    refreshPreview();
    renderRisk();
  }

  function clear() {
    currentEditing = null;
    currentBase = null;
  }

  function bind() {
    const addParam = $("#myToolsParamAdd");
    if (addParam) {
      addParam.addEventListener("click", () => {
        if (editorMode !== "simple") return;
        const items = readParamRows();
        items.push({ name: "", type: "text", required: false, description: "" });
        renderParamRows(items);
        refreshPreview();
      });
    }
    const paramRows = $("#myToolsParamRows");
    if (paramRows) {
      paramRows.addEventListener("click", (ev) => {
        const btn = ev.target && ev.target.closest ? ev.target.closest("[data-param-remove]") : null;
        if (!btn) return;
        const row = btn.closest(".my-tools-param-row");
        if (!row) return;
        const all = Array.from(paramRows.querySelectorAll(".my-tools-param-row"));
        const index = all.indexOf(row);
        const items = readParamRows();
        if (index >= 0) items.splice(index, 1);
        renderParamRows(items);
        refreshPreview();
      });
    }
    const advanced = $("#myToolsParamAdvanced");
    if (advanced) advanced.addEventListener("click", toggleAdvanced);
    const editor = $("#myToolsEditor");
    if (editor) {
      editor.addEventListener("input", () => refreshPreview());
      editor.addEventListener("change", () => refreshPreview());
    }
  }

  bind();
  window.MyToolsForm = {
    load: load,
    read: read,
    toggleAdvanced: toggleAdvanced,
    renderAll: renderAll,
    clear: clear,
  };
})();
