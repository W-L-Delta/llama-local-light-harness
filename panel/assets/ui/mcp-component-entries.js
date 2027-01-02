// mcp-component-entries.js —— MCP 编辑表单里的已安装组件入口选择器。
// 只读取组件列表/建议并填充只读入口显示；不保存、不启用、不发现、不改信任。
(function () {
  "use strict";
  let seq = 0;
  let entries = {};

  function q(id) { return document.getElementById(id); }
  function post(path, body) {
    return api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
  }
  function serverId(id) {
    const out = String(id || "mcp").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[^a-z]+/, "");
    return (out || "mcp-server").slice(0, 64);
  }
  function activeRows(list) {
    const index = Array.isArray(list && list.index) ? list.index : [];
    const comps = list && list.snapshot && list.snapshot.components;
    if (!comps || typeof comps !== "object" || Array.isArray(comps)) return [];
    const meta = {};
    index.forEach((item) => { if (item && item.id) meta[String(item.id)] = item; });
    return Object.keys(comps).filter((id) => {
      const st = comps[id], item = meta[id] || {};
      return !!(st && st.active && (String(item.category || "").toLowerCase() === "mcp" || /^mcp[._-]/i.test(id)));
    }).sort().map((id) => ({ id: id, name: String((meta[id] || {}).name || id) }));
  }
  function entryOf(sug) {
    if (sug && sug.entry) return String(sug.entry);
    const cmd = Array.isArray(sug && sug.server && sug.server.command) ? sug.server.command.map(String) : [];
    return cmd.length > 1 ? cmd[cmd.length - 1] : (cmd[0] || "");
  }
  function updateEntry(input, id) {
    const row = entries[id] || {};
    input.value = row.entry || "";
    input.title = row.entry || T("入口文件");
    input.placeholder = T("入口文件");
  }
  async function refresh(select, input) {
    const mine = ++seq;
    select.disabled = true;
    select.innerHTML = '<option value="">' + T("正在读取已安装 MCP 入口…") + "</option>";
    let list;
    try {
      list = await post("/api/components/list", {});
    } catch (err) {
      if (mine !== seq) return;
      select.innerHTML = '<option value="">' + T("组件接口不可用，已降级为手动填写。") + "</option>";
      select.disabled = false;
      updateEntry(input, "");
      return;
    }
    const rows = activeRows(list);
    if (!rows.length) {
      if (mine !== seq) return;
      select.innerHTML = '<option value="">' + T("未发现已安装/active 的 MCP 组件；可手动填写。") + "</option>";
      select.disabled = false;
      updateEntry(input, "");
      return;
    }
    entries = {};
    const options = [];
    for (const row of rows) {
      let summary = row.name + " · " + row.id;
      let entry = "";
      try {
        const data = await post("/api/components/mcp-suggestion", { id: row.id, roots: [] });
        const sug = (data && data.suggestion) || {};
        entry = entryOf(sug);
        if (sug.version || sug.variant) {
          summary = row.name + " · " + [sug.version, sug.variant].filter(Boolean).join(" / ");
        }
      } catch (err) {
        entry = "";
      }
      entries[row.id] = { entry: entry, summary: summary };
      options.push({ id: row.id, text: summary + " · " + (entry || "—") });
    }
    if (mine !== seq) return;
    select.innerHTML = "";
    options.forEach((item) => {
      const option = document.createElement("option");
      option.value = item.id;
      option.textContent = item.text;
      option.title = item.text;
      select.appendChild(option);
    });
    select.disabled = false;
    const current = q("mcpId");
    const wanted = current ? String(current.value || "") : "";
    const preferred = rows.find((row) => serverId(row.id) === wanted);
    select.value = preferred ? preferred.id : options[0].id;
    updateEntry(input, select.value);
  }
  function attach(line, row) {
    if (q("mcpComponentSelect") || !line || !row) return;
    const select = document.createElement("select");
    select.id = "mcpComponentSelect";
    select.setAttribute("aria-label", T("已安装 MCP 组件入口"));
    select.title = T("已安装 MCP 组件入口");
    select.style.flex = "1";
    select.style.minWidth = "120px";
    select.addEventListener("change", () => {
      const input = q("mcpComponentEntry");
      if (input) updateEntry(input, select.value);
    });
    line.insertBefore(select, line.firstChild);
    const entryRow = document.createElement("div");
    entryRow.className = "rowline";
    const caption = document.createElement("span");
    caption.className = "hint";
    caption.textContent = T("入口文件");
    const input = document.createElement("input");
    input.id = "mcpComponentEntry";
    input.type = "text";
    input.readOnly = true;
    input.placeholder = T("入口文件");
    input.style.flex = "1";
    input.style.minWidth = "0";
    entryRow.appendChild(caption);
    entryRow.appendChild(input);
    if (line.nextSibling) row.insertBefore(entryRow, line.nextSibling);
    else row.appendChild(entryRow);
    refresh(select, input);
  }

  window.MCPComponentEntries = { attach: attach };
})();
