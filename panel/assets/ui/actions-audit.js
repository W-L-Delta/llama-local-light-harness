// actions-audit.js —— 控制台模块（显存 / 内存粗估 + 命令审计只读展示）
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---- 常驻预算用的显存 / 内存粗估（actions-pool.js 调用；函数声明跨文件可见） ----
  function estimateVramGB(m) {
    const weights = (m.size || 0) / (1024 ** 3);
    const kv = ((m.ctx || 0) * (m.ngl || 0) * 2 * 0.5) / (1024 ** 3);   // q4_0 粗估
    return weights + kv;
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
