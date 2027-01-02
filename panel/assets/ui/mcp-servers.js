// mcp-servers.js —— 控制台模块：MCP server 管理 / 工具发现 / 工具勾选
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
// 入口位于左栏「harness 功能（模型卡）」的 MCP 来源区（#tsMcpBox），只在来源=MCP 时显示。
// 工具勾选写入 #tsMcpTools（卡片 tools_mcp），保存走现有「保存工具设置」链路（/api/trust）。
(function () {
  "use strict";
  const q = (id) => $("#" + id);
  let servers = [];
  let loaded = false, loading = false, busy = false, editingId = null, profileSeq = 0, lastSig = "", componentBusy = false;
  function isMcpSource() { const src = q("tsSource"); return !!(src && String(src.value || "") === "mcp"); }
  function selectedTools() {
    const input = q("tsMcpTools");
    const out = [];
    String(input ? input.value : "").split(",").forEach((part) => {
      const name = part.trim();
      if (name && out.indexOf(name) < 0) out.push(name);
    });
    return out;
  }
  function setError(message) {
    const box = q("mcpError");
    if (!box) return;
    box.textContent = message ? T("错误：{msg}", { msg: message }) : "";
    box.hidden = !message;
  }
  function setHint(message) {
    const box = q("mcpHint");
    if (box) box.textContent = message || "—";
  }
  function setValue(id, value) {
    const el = q(id);
    if (el) el.value = value;
  }
  function fieldValue(id) {
    const el = q(id);
    return el ? String(el.value || "") : "";
  }
  function ensureIdleField() {
    if (q("mcpIdleTimeout")) return;
    const anchor = q("mcpTimeout");
    const label = anchor && anchor.closest ? anchor.closest("label") : null;
    if (!label || !label.parentNode) return;
    const row = document.createElement("label"), caption = document.createElement("span"), input = document.createElement("input");
    caption.textContent = T("空闲") + " idle_timeout_s (s)";
    caption.title = "0 禁用；默认 300；启用时至少 5 秒；仅本地 stdio 生效";
    input.id = "mcpIdleTimeout"; input.type = "number"; input.min = "0"; input.max = "86400"; input.step = "1"; input.title = caption.title;
    row.appendChild(caption); row.appendChild(input); label.insertAdjacentElement("afterend", row);
  }
  function componentHint(message) { const box = q("mcpComponentHint"); if (box) box.textContent = message || "—"; }
  function ensureComponentField() {
    if (q("mcpComponentFill")) return;
    const anchor = q("mcpRoots"), label = anchor && anchor.closest ? anchor.closest("label") : null;
    if (!label || !label.parentNode) return;
    const row = document.createElement("div"), line = document.createElement("div"), btn = document.createElement("button"), hint = document.createElement("div");
    line.className = "rowline"; btn.id = "mcpComponentFill"; btn.type = "button"; btn.className = "btn ghost"; btn.textContent = T("从组件填充");
    btn.title = "适用于 stdio；先填写工作区根；只填表单，不自动保存/启用/发现";
    hint.id = "mcpComponentHint"; hint.className = "hint"; hint.textContent = "—";
    line.appendChild(btn); row.appendChild(line); row.appendChild(hint); label.insertAdjacentElement("afterend", row);
    if (window.MCPComponentEntries) window.MCPComponentEntries.attach(line, row);
  }
  function mcpComponentRows(data) {
    const index = Array.isArray(data && data.index) ? data.index : [], comps = data && data.snapshot && data.snapshot.components;
    if (!comps || typeof comps !== "object" || Array.isArray(comps)) return [];
    const meta = {}; index.forEach((item) => { if (item && item.id) meta[String(item.id)] = item; });
    return Object.keys(comps).filter((id) => { const st = comps[id], item = meta[id] || {}; return !!(st && st.active && (String(item.category || "").toLowerCase() === "mcp" || /^mcp[._-]/i.test(id))); }).sort().map((id) => ({ id: id, name: String((meta[id] || {}).name || id) }));
  }
  function componentServerId(id) {
    const out = String(id || "mcp").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[^a-z]+/, "");
    return (out || "mcp-server").slice(0, 64);
  }
  async function fillFromComponent() {
    if (componentBusy) return;
    const transport = fieldValue("mcpTransport") || "stdio";
    if (transport !== "stdio") { setError(T("组件填充仅用于 stdio 传输。")); return; }
    const roots = lines(fieldValue("mcpRoots")); if (!roots.length) { setError(T("请先在「工作区根」填写至少一个目录，再使用组件填充。")); return; }
    setError(""); componentBusy = true; componentHint(T("正在读取组件建议…"));
    try {
      let list; try { list = await postJson("/api/components/list", {}); }
      catch (err) { componentHint(T("组件接口不可用，已降级为手动填写。")); return; }
      const choices = mcpComponentRows(list); if (!choices.length) { componentHint(T("未发现已安装/active 的 MCP 组件；可手动填写。")); return; }
      const picked = q("mcpComponentSelect"), pickedId = picked ? String(picked.value || "") : "";
      const chosen = choices.find((row) => row.id === pickedId) || choices.find((row) => componentServerId(row.id) === editingId) || choices[0];
      const data = await postJson("/api/components/mcp-suggestion", { id: chosen.id, roots: roots }), sug = (data && data.suggestion) || {}, server = sug.server || {};
      const command = Array.isArray(server.command) ? server.command.map(String).filter(Boolean) : [];
      if (!command.length) throw new Error("建议缺少可用的 command；请手动填写。");
      const args = command.slice(1).concat(Array.isArray(server.args) ? server.args.map(String) : []);
      const allowed = Array.isArray(sug.allowedRoots) && sug.allowedRoots.length ? sug.allowedRoots.map(String) : roots;
      if (!editingId) setValue("mcpId", componentServerId(chosen.id));
      setValue("mcpName", chosen.name); setValue("mcpTransport", "stdio"); setValue("mcpCommand", command[0]);
      setValue("mcpArgs", args.join("\n")); setValue("mcpRoots", allowed.join("\n"));
      setValue("mcpProfile", ["read", "write", "full"].indexOf(String(sug.executionProfile || "")) >= 0 ? String(sug.executionProfile) : "read");
      const steps = Array.isArray(sug.steps) ? sug.steps.map(String).filter(Boolean).join("；") : "", notes = Array.isArray(sug.notes) ? sug.notes.map(String).filter(Boolean).join("；") : "";
      let message = T("组件建议（需要确认）：请核对后点「保存」，不会自动保存、启用或发现。步骤：{steps} 备注：{notes}", { steps: steps || "—", notes: notes || "—" });
      if (sug.needsAllowedRoots) message += " " + T("请先在「工作区根」填写至少一个目录，再使用组件填充。");
      componentHint(message);
    } catch (err) {
      componentHint(""); setError(T("组件建议失败：{msg}", { msg: String((err && err.message) || err) }));
    } finally { componentBusy = false; }
  }
  function postJson(path, body) {
    return api(path, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}) });
  }
  function on(id, event, handler) {
    const el = q(id);
    if (el) el.addEventListener(event, handler);
  }
  function renderSummary() {
    const box = q("mcpSummary");
    if (!box) return;
    if (!loaded) {
      box.textContent = isMcpSource() ? T("加载中…") : "—";
      return;
    }
    const enabled = servers.filter((item) => item && item.enabled).length;
    box.textContent = T("MCP：已配置 {c} · 已启用 {e} · 已选 {s}", { c: servers.length, e: enabled, s: selectedTools().length });
  }
  function renderServers() {
    const list = q("mcpList");
    const empty = q("mcpEmpty");
    renderSummary();
    if (empty) empty.hidden = servers.length > 0;
    if (!list) return;
    if (!servers.length) {
      list.innerHTML = "";
      return;
    }
    list.innerHTML = servers.map((item) => {
      const id = String(item.id || "");
      const status = item.profile_status || {};
      const remote = !!(item.is_remote || item.data_leaves_host);
      const badges = [
        '<span class="pill">' + esc(String(item.transport || "")) + "</span>", '<span class="pill">' + esc(String(item.profile || "")) + "</span>",
        '<span class="pill">' + esc(item.enabled ? T("已启用") : T("已停用")) + "</span>",
        '<span class="pill">' + esc(T("工具 {n}", { n: Number(item.tool_count || 0) })) + "</span>",
      ];
      if (remote) badges.push('<span class="pill" style="color:var(--red)">' + esc(T("远端 · 数据会离开本机")) + "</span>");
      if (item.has_credentials) badges.push('<span class="pill">' + esc(T("已配置凭据引用")) + "</span>");
      if (String(item.transport || "") === "stdio") { const idle = Number(item.idle_timeout_s || 0); badges.push('<span class="pill">' + esc(T("空闲") + " " + (idle > 0 ? idle + "s" : "0")) + "</span>"); }
      const reason = status.allowed ? "" : '<div class="hint" style="color:var(--red)">' + esc(T("档案不可用：{reason}", { reason: String(status.reason || "—") })) + "</div>";
      return '<div class="my-tools-item" data-mcp-id="' + esc(id) + '">'
        + '<div class="my-tools-main"><b>' + esc(String(item.name || id)) + "</b> " + '<span class="hint">' + esc(id) + '</span><div class="hint">' + badges.join(" ") + "</div>" + reason + "</div>"
        + '<div class="rowline"><button class="btn ghost" type="button" data-mcp-act="edit">' + esc(T("编辑")) + '</button><button class="btn ghost" type="button" data-mcp-act="toggle">' + esc(item.enabled ? T("停用") : T("启用")) + '</button><button class="btn ghost" type="button" data-mcp-act="discover">' + esc(T("重新发现")) + '</button><button class="btn ghost" type="button" data-mcp-act="support">' + esc(T("档案支持")) + '</button><button class="btn ghost" type="button" data-mcp-act="remove">' + esc(T("删除")) + "</button></div></div>";
    }).join("");
  }
  function renderTools() {
    const box = q("mcpToolsBox");
    if (!box) return;
    const selected = new Set(selectedTools());
    const rows = [];
    servers.forEach((item) => (item.tools || []).forEach((tool) => {
      if (tool && tool.name) rows.push({ server: item, tool: tool });
    }));
    if (!rows.length) {
      box.innerHTML = '<span class="hint">' + esc(servers.length
        ? T("没有缓存工具：点 server 的「重新发现」获取清单。")
        : T("还没有 MCP server：先添加并启用 server，再重新发现工具。")) + "</span>";
      return;
    }
    box.innerHTML = rows.map((row) => {
      const tool = row.tool;
      const server = row.server;
      const name = String(tool.name || "");
      const remote = !!(tool.is_remote || server.is_remote);
      const level = String(tool.required_level || "off");
      let meta = T("原始名 {raw} · 所需权限 {level} · {where} · server {sid}", { raw: String(tool.raw_name || name), level: level, where: remote ? T("远端") : T("本地"), sid: String(server.id || "") });
      if (remote) meta += " · " + T("数据会离开本机");
      if (!server.enabled) meta += " · " + T("所在 server 已停用");
      if (level === "off") meta += " · " + T("权限标注非法或无法满足");
      return '<label class="hint" style="display:flex;gap:6px;align-items:flex-start;font-size:12px;margin:3px 0">' + '<input type="checkbox" data-mcp-tool="' + esc(name) + '"' + (selected.has(name) ? " checked" : "") + (server.enabled ? "" : " disabled") + ">" + "<span><b>" + esc(name) + "</b><br>" + esc(meta) + "</span></label>";
    }).join("");
  }
  function renderAll() { renderServers(); renderTools(); renderSummary(); }
  function syncCheckboxes() {
    const selected = new Set(selectedTools());
    document.querySelectorAll("#mcpToolsBox input[data-mcp-tool]").forEach((el) => {
      el.checked = selected.has(el.getAttribute("data-mcp-tool") || "");
    });
  }
  async function loadServers(force) {
    if (loading) return;
    if (loaded && !force) {
      renderAll();
      return;
    }
    loading = true;
    setHint(T("加载中…"));
    try {
      const data = await postJson("/api/mcp/list", {});
      servers = Array.isArray(data.servers) ? data.servers : [];
      loaded = true;
      lastSig = "";
      setError("");
      setHint("");
      renderAll();
    } catch (err) {
      setHint("");
      setError(String((err && err.message) || err));
      renderSummary();
    } finally {
      loading = false;
    }
  }
  async function loadSecrets() {
    const box = q("mcpSecretsSummary");
    if (!box) return;
    try {
      const data = await postJson("/api/secrets/list", {});
      const names = Array.isArray(data && data.names) ? data.names.map(String) : [];
      const backend = String((data && data.backend) || "—");
      box.textContent = names.length ? T("已保存凭据：{names}（后端 {backend}；只显示名称）", { names: names.join("、"), backend: backend }) : T("还没有已保存凭据（后端 {backend}）", { backend: backend });
    } catch (err) {
      box.textContent = T("读取凭据列表失败：{msg}", { msg: String((err && err.message) || err) });
    }
  }
  function setPanel(open) {
    const panel = q("mcpPanel");
    const toggle = q("mcpToggle");
    if (!panel) return;
    panel.hidden = !open;
    if (toggle) toggle.textContent = open ? T("收起") : T("展开");
    if (open) loadSecrets();
  }
  function syncTransportFields() {
    const transport = fieldValue("mcpTransport") || "stdio";
    const remote = transport === "http" || transport === "sse";
    const stdioBox = q("mcpStdioFields");
    const remoteBox = q("mcpRemoteFields");
    if (stdioBox) stdioBox.hidden = remote;
    if (remoteBox) remoteBox.hidden = !remote;
    const profileEl = q("mcpProfile");
    if (profileEl) {
      if (remote) profileEl.value = "full";
      profileEl.disabled = remote;
    }
    refreshProfileHint();
  }
  async function refreshProfileHint() {
    const hint = q("mcpProfileHint");
    if (!hint) return;
    const transport = fieldValue("mcpTransport") || "stdio";
    const profile = fieldValue("mcpProfile") || "read";
    const seq = ++profileSeq;
    hint.style.color = "";
    hint.textContent = T("加载中…");
    try {
      const data = await postJson("/api/mcp/profile-support", { transport: transport, profile: profile });
      if (seq !== profileSeq) return;
      const status = (data && data.profile_status) || {};
      const label = String(status.profile || profile);
      let text = status.allowed
        ? T("档案 {profile}：{mode}；{reason}", { profile: label, mode: String(status.mode || ""), reason: String(status.reason || "—") })
        : T("档案 {profile} 不可用：{reason}", { profile: label, reason: String(status.reason || "—") });
      if (transport === "sse") text += " · " + T("SSE：GET 事件流 + endpoint + 同源 POST；不支持服务端发起的回调与自动重连。");
      else if (transport === "http") text += " · " + T("HTTP：JSON-RPC，响应可为 JSON 或 SSE 流；不支持独立 GET 监听与自动重连。");
      if (!status.allowed) hint.style.color = "var(--red)";
      hint.textContent = text;
    } catch (err) {
      if (seq !== profileSeq) return;
      hint.style.color = "var(--red)";
      hint.textContent = T("档案支持读取失败：{msg}", {
        msg: String((err && err.message) || err),
      });
    }
  }
  function openEditor(server) {
    editingId = server ? String(server.id || "") : null;
    const box = q("mcpEditor");
    if (!box) return;
    ensureIdleField();
    ensureComponentField();
    const title = q("mcpEditorTitle");
    if (title) title.textContent = server ? T("编辑 server：{id}", { id: editingId }) : T("添加 MCP server");
    const idEl = q("mcpId"); if (idEl) { idEl.value = server ? editingId : ""; idEl.disabled = !!server; }
    setValue("mcpName", server ? String(server.name || "") : "");
    setValue("mcpTransport", server ? String(server.transport || "stdio") : "stdio");
    setValue("mcpCommand", server ? String(server.command || "") : "");
    setValue("mcpArgs", server && Array.isArray(server.args) ? server.args.join("\n") : "");
    setValue("mcpUrl", server ? String(server.url || "") : "");
    setValue("mcpProfile", server ? String(server.profile || "read") : "read");
    const enabledEl = q("mcpEnabled");
    if (enabledEl) enabledEl.checked = server ? !!server.enabled : true;
    setValue("mcpRoots", server && Array.isArray(server.workspace_roots) ? server.workspace_roots.join("\n") : "");
    setValue("mcpTimeout", server && server.timeout !== null && server.timeout !== undefined ? String(server.timeout) : "30");
    setValue("mcpIdleTimeout", server && server.idle_timeout_s !== null && server.idle_timeout_s !== undefined ? String(server.idle_timeout_s) : "300");
    setValue("mcpPinned", server ? String(server.pinned_version || "") : "");
    setValue("mcpEnv", JSON.stringify((server && server.env_refs) || {}, null, 2));
    setValue("mcpHeaders", JSON.stringify((server && server.header_refs) || {}, null, 2));
    box.hidden = false;
    setPanel(true);
    syncTransportFields();
    const urlEl = q("mcpUrl");
    if (urlEl) urlEl.placeholder = (fieldValue("mcpTransport") === "sse") ? "https://example.com/sse" : "https://example.com/mcp";
  }
  function parseRefs(raw) {
    const text = String(raw || "").trim();
    if (!text) return {};
    let parsed;
    try {
      parsed = JSON.parse(text);
    } catch (err) {
      throw new Error(T("引用 JSON 无法解析：{msg}", { msg: String((err && err.message) || err) }));
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error(T("引用必须是 JSON 对象（名称 → 引用）"));
    const out = {};
    Object.keys(parsed).forEach((key) => { const value = parsed[key]; if (typeof value !== "string") throw new Error(T("引用 {name} 必须是字符串", { name: key })); out[key] = value; });
    return out;
  }
  function lines(raw) {
    return String(raw || "").split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
  }
  function readEditor() {
    const id = fieldValue("mcpId").trim();
    if (!id) throw new Error(T("请填写 server ID"));
    const transport = fieldValue("mcpTransport") || "stdio";
    const timeoutText = fieldValue("mcpTimeout").trim();
    const timeout = timeoutText === "" ? 30 : Number(timeoutText);
    if (!Number.isFinite(timeout)) throw new Error(T("超时（秒）必须是数字"));
    const idleText = fieldValue("mcpIdleTimeout").trim();
    const idleTimeout = idleText === "" ? 300 : Number(idleText);
    if (!Number.isFinite(idleTimeout)) throw new Error(T("超时（秒）必须是数字"));
    if (idleTimeout < 0 || idleTimeout > 86400 || (idleTimeout > 0 && idleTimeout < 5)) throw new Error("idle_timeout_s 必须为 0（禁用）或 5..86400 秒");
    const payload = {
      id: editingId || id,
      name: fieldValue("mcpName").trim(),
      transport: transport,
      command: fieldValue("mcpCommand").trim(),
      args: lines(fieldValue("mcpArgs")),
      url: fieldValue("mcpUrl").trim(),
      profile: fieldValue("mcpProfile") || "read",
      enabled: !!(q("mcpEnabled") && q("mcpEnabled").checked),
      workspace_roots: lines(fieldValue("mcpRoots")),
      pinned_version: fieldValue("mcpPinned").trim(),
      timeout: timeout,
      idle_timeout_s: idleTimeout,
      env: parseRefs(fieldValue("mcpEnv")),
      headers: parseRefs(fieldValue("mcpHeaders")),
    };
    if (transport === "http" || transport === "sse") { payload.command = ""; payload.args = []; payload.env = {}; }
    else { payload.url = ""; payload.headers = {}; }
    return payload;
  }
  async function saveEditor() {
    if (busy) return;
    let payload;
    try {
      payload = readEditor();
    } catch (err) {
      setError(String((err && err.message) || err));
      return;
    }
    busy = true;
    setHint(T("正在保存…"));
    try {
      const url = editingId ? "/api/mcp/update" : "/api/mcp/add";
      await postJson(url, payload);
      editingId = null;
      const box = q("mcpEditor");
      if (box) box.hidden = true;
      setError("");
      await loadServers(true);
      setHint(T("已保存 MCP server：{id}", { id: payload.id }));
    } catch (err) {
      setHint("");
      setError(T("保存失败：{msg}", { msg: String((err && err.message) || err) }));
    } finally {
      busy = false;
    }
  }
  async function toggleServer(id) {
    if (busy) return;
    const server = servers.find((item) => item && item.id === id);
    if (!server) return;
    busy = true;
    try {
      await postJson("/api/mcp/set-enabled", { id: id, enabled: !server.enabled });
      await loadServers(true);
      setHint(T("已{action} server：{id}", {
        action: server.enabled ? T("停用") : T("启用"), id: id,
      }));
    } catch (err) {
      setError(String((err && err.message) || err));
    } finally {
      busy = false;
    }
  }
  async function removeServer(id) {
    if (busy) return;
    if (!confirm(T("删除 MCP server {id}？工具缓存会被移除；卡片里的工具勾选不会自动清理。", { id: id }))) {
      return;
    }
    busy = true;
    try {
      await postJson("/api/mcp/remove", { id: id });
      if (editingId === id) {
        editingId = null;
        const box = q("mcpEditor");
        if (box) box.hidden = true;
      }
      await loadServers(true);
      setHint(T("已删除 MCP server：{id}", { id: id }));
    } catch (err) {
      setError(String((err && err.message) || err));
    } finally {
      busy = false;
    }
  }
  async function discoverServer(id) {
    if (busy) return;
    busy = true;
    setError("");
    setHint(T("正在发现工具…"));
    try {
      const data = await postJson("/api/mcp/rediscover", { id: id });
      const change = (data && data.change) || {};
      const added = Array.isArray(change.added) ? change.added : [];
      const removed = Array.isArray(change.removed) ? change.removed : [];
      const modified = Array.isArray(change.modified) ? change.modified : [];
      const rejected = Array.isArray(data && data.rejected) ? data.rejected : [];
      let msg = (change.changed || added.length || removed.length || modified.length)
        ? T("发现完成：新增 {a} · 移除 {r} · 变更 {m}（未自动改卡片勾选；请重新确认后保存）", {
          a: added.length, r: removed.length, m: modified.length,
        })
        : T("发现完成：工具清单无变化");
      if (rejected.length) msg += " · " + T("被拒绝 {n}", { n: rejected.length });
      await loadServers(true);
      setHint(msg);
      const available = new Set();
      servers.forEach((item) => (item.tools || []).forEach((tool) => {
        if (tool && tool.name) available.add(String(tool.name));
      }));
      const stale = selectedTools().filter((name) => !available.has(name));
      if (stale.length) {
        setError(T("以下已选工具已不在服务器清单中：{names}；请重新确认后保存。", {
          names: stale.join("、"),
        }));
      }
    } catch (err) {
      setHint("");
      const code = String((err && err.body && err.body.code) || "");
      setError(code
        ? T("发现失败（{code}）：{msg}", { code: code, msg: String((err && err.message) || err) })
        : String((err && err.message) || err));
    } finally {
      busy = false;
    }
  }
  async function supportServer(id) {
    try {
      const data = await postJson("/api/mcp/profile-status", { id: id });
      const status = (data && data.profile_status) || {};
      if (status.allowed) {
        setError("");
        setHint(T("档案 {profile}：{mode}；{reason}", {
          profile: String(status.profile || ""),
          mode: String(status.mode || ""),
          reason: String(status.reason || "—"),
        }));
      } else {
        setHint("");
        setError(T("档案 {profile} 不可用：{reason}", {
          profile: String(status.profile || ""),
          reason: String(status.reason || "—"),
        }));
      }
    } catch (err) {
      setHint("");
      setError(String((err && err.message) || err));
    }
  }
  async function saveSecret() {
    if (busy) return;
    const name = fieldValue("mcpSecretName").trim();
    const valueEl = q("mcpSecretValue");
    const value = valueEl ? String(valueEl.value || "") : "";
    if (!name || !value) {
      setError(T("请填写凭据名和值"));
      return;
    }
    busy = true;
    try {
      await postJson("/api/secrets/set", { name: name, value: value });
      if (valueEl) valueEl.value = "";
      setValue("mcpSecretName", "");
      await loadSecrets();
      setError("");
      setHint(T("已保存凭据：{name}（值不回显）", { name: name }));
    } catch (err) {
      setError(String((err && err.message) || err));
    } finally {
      busy = false;
    }
  }
  function onToolCheck(ev) {
    const target = ev.target;
    if (!target || !target.matches || !target.matches("input[data-mcp-tool]")) return;
    const name = target.getAttribute("data-mcp-tool") || "";
    const picked = selectedTools().filter((item) => item !== name);
    if (target.checked && name) picked.push(name);
    const input = q("tsMcpTools");
    if (input) {
      input.value = picked.join(", ");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }
    renderSummary();
  }
  function onManualInput() { syncCheckboxes(); renderSummary(); }
  function refreshMcp() {
    if (!isMcpSource()) {
      lastSig = "";
      renderSummary();
      return;
    }
    if (!loaded && !loading) {
      loadServers(false);
      return;
    }
    const sig = selectedTools().join(",") + "|" + (loaded ? "1" : "0");
    if (sig === lastSig) return;
    lastSig = sig;
    renderAll();
  }
  function bind() {
    on("mcpToggle", "click", () => {
      const panel = q("mcpPanel");
      if (panel) setPanel(panel.hidden);
    });
    on("mcpReload", "click", () => {
      if (busy) return;
      setError("");
      setHint("");
      loadServers(true);
      loadSecrets();
    });
    ["mcpNew", "mcpEmptyAdd"].forEach((id) => {
      on(id, "click", () => { setError(""); openEditor(null); });
    });
    on("mcpList", "click", (ev) => {
      const btn = ev.target && ev.target.closest ? ev.target.closest("[data-mcp-act]") : null;
      if (!btn) return;
      const item = btn.closest("[data-mcp-id]");
      const id = item ? item.getAttribute("data-mcp-id") : "";
      if (!id) return;
      const action = btn.getAttribute("data-mcp-act");
      if (action === "edit") {
        const server = servers.find((row) => row && row.id === id);
        if (server) { setError(""); openEditor(server); }
      } else if (action === "toggle") toggleServer(id);
      else if (action === "remove") removeServer(id);
      else if (action === "discover") discoverServer(id);
      else if (action === "support") supportServer(id);
    });
    on("mcpSave", "click", saveEditor);
    on("mcpCancel", "click", () => {
      editingId = null;
      const box = q("mcpEditor");
      if (box) box.hidden = true;
      setError("");
    });
    on("mcpSupport", "click", () => {
      if (editingId) supportServer(editingId);
      else refreshProfileHint();
    });
    on("mcpTransport", "change", syncTransportFields);
    ensureIdleField();
    ensureComponentField();
    on("mcpComponentFill", "click", fillFromComponent);
    on("mcpProfile", "change", refreshProfileHint);
    on("mcpSecretSave", "click", saveSecret);
    on("mcpToolsBox", "change", onToolCheck);
    on("tsMcpTools", "input", onManualInput);
    on("mcpSaveSelection", "click", () => { const btn = q("tsSave"); if (btn) btn.click(); });
    on("tsSource", "change", () => setTimeout(refreshMcp, 0));
    document.addEventListener("llama-langchange", () => {
      renderAll();
      const editor = q("mcpEditor");
      if (!editor || !editor.hidden) refreshProfileHint();
    });
    const originalRender = window.renderToolSurface;
    if (typeof originalRender === "function") {
      window.renderToolSurface = function () {
        const result = originalRender.apply(this, arguments);
        try {
          refreshMcp();
        } catch (err) {
          /* 工具面渲染不应被 MCP 面板拖垮；错误由工具面自己展示 */
        }
        return result;
      };
    }
    renderSummary();
    refreshMcp();
  }
  bind();
  window.refreshMcpServers = refreshMcp;
})();
