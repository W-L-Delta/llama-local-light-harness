(function () {
// tools-ui.js —— 对话页模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
//
// 工具审批弹窗 + 执行轨迹（trace）渲染，从 tools.js 拆出来；tools.js 只留工具循环。

  function shortJson(o, max = 200) {
    let t = "";
    try { t = JSON.stringify(o); } catch (e) { t = String(o); }
    return t.length > max ? t.slice(0, max) + "…" : t;
  }

  function approveTool(name, args, verdict) {
    const pol = trustPolicy();
    // 种类 / 风险以后端判定为准（v0.2.5）；后端没给时才回落到本地映射
    const kind = (verdict && verdict.kind) || toolKind(name);
    const risk = (verdict && verdict.risk) || riskOf(name, args);
    const kindText = I18N.t((verdict && verdict.kind_label) || KIND_LABEL[kind] || "工具");
    const riskText = I18N.t((verdict && verdict.risk_label) || RISK_LABEL[risk] || risk);
    const outside = risk === "high" && kind === "write";
    const detail = outside
      ? I18N.t("模型想用 <b>{name}</b> 动<b>工作区之外</b>的内容", { name: esc(name) })
      : I18N.t("模型想执行一次{risk}的 <b>{name}</b>（{kind}）", { risk: riskText, name: esc(name), kind: kindText });
    // 询问策略说明：不同 ask 模式的「问法」完全不同，写错会让用户以为程序坏了。
    // 特别是 never：它现在仍会为高危（越界写 / 删除 / 执行）各问一次（审计 P0-1）。
    let askHint;
    if (pol.ask === "always") {
      askHint = '<label style="display:flex;gap:8px;align-items:center;margin-top:10px;font-size:12px;color:var(--dim);cursor:pointer">' +
        '<input type="checkbox" id="apRemember"> ' +
        I18N.t("本会话内「{kind}」不再询问", { kind: kindText }) + '</label>';
    } else if (pol.ask === "never") {
      askHint = '<div class="hintx" style="margin-top:10px">' +
        I18N.t("这张卡设为「从不询问」；但越界写 / 删除 / 执行命令属于高危，仍会各确认一次。") + '</div>';
    } else if (pol.ask === "risk") {
      askHint = '<div class="hintx" style="margin-top:10px">' +
        I18N.t("「只问高危」：越界写 / 删除 / 执行命令每次都会确认。") + '</div>';
    } else {
      askHint = '<div class="hintx" style="margin-top:10px">' +
        I18N.t("本等级固定：本会话内「{kind}」只问一次，之后同类自动放行（🔒 菜单可清除已记住的批准）", { kind: kindText }) + '</div>';
    }
    return new Promise((resolve) => {
      dialog({
        title: I18N.t("{risk}操作：{kind}（{name}）", { risk: riskText, kind: kindText, name: name }),
        body: '<div style="font-size:12.5px;line-height:1.7">' + detail + "</div>" +
              '<pre class="approve-args">' + esc(shortJson(args, 1200)) + "</pre>" +
              askHint +
              '<div class="hintx">' + I18N.t("信任等级：{trust} · {ask} · 最多 {steps} 步<br>不是权限——权限决定能不能用，信任等级只决定问不问、能连用几步",
                { trust: I18N.t(TRUST_LABEL[pol.level] || pol.level), ask: I18N.t(ASK_LABEL[pol.ask] || pol.ask), steps: pol.steps }) + '</div>' +
              (name === "shell"
                ? '<div class="hintx" style="margin-top:10px;color:var(--danger-fg,#ffb4a8)">' +
                  I18N.t("执行命令每次都会确认一次，并写入审计日志 panel/data/shell-audit.log") + '</div>'
                : ""),
        ok: I18N.t("允许"), cancel: I18N.t("拒绝"), danger: risk === "high",
        onOpen(box, close) {
          const yes = box.querySelector("[data-yes]");
          yes.onclick = () => {
            // SEC-01：只有真的渲染出「始终允许」复选框时才可能 remember=true。
            // kind/risk/never 模式没有这个复选框，绝不默认 remember —— 否则一次
            // 「允许」会被后端当成永久放行（grant）或把同类高危记进 asked。
            const rb = box.querySelector("#apRemember");
            close({ ok: true, remember: rb ? !!rb.checked : false });
          };
        },
      }).then((v) => resolve(v));
    });
  }

  function parseSearchResults(text) {
    const out = [];
    const lines = (text || "").split("\n");
    for (let i = 0; i < lines.length; i++) {
      const m = lines[i].match(/^\s*(\d+)\.\s+(.+)$/);
      if (!m) continue;
      let url = "";
      for (let j = i + 1; j < Math.min(i + 3, lines.length); j++) {
        const t = lines[j].trim();
        if (/^https?:\/\//.test(t)) { url = t; break; }
        if (t && /^\d+\./.test(t)) break;
      }
      if (url) out.push({ title: m[2].trim(), url });
    }
    return out;
  }

  function hostOf(url) {
    try { return new URL(url).hostname.replace(/^www\./, ""); } catch (e) { return ""; }
  }

  // 写/追加成功后，把 tool_call 里的大段正文换成「路径 + 字数」，
  // 否则已落盘的正文会一直占着上下文（每轮重发）。需要引用时用 read 读回。
  const TRIM_KEEP = 400;   // 参数小于这个长度就不动，避免把小写入弄乱
  function trimWrittenArgs(tc, args, result) {
    try {
      if (!tc || !tc.function) return;
      if (tc.function.name !== "write" && tc.function.name !== "edit") return;
      if (!/^已(写入|追加|修改)/.test(result || "")) return;
      const raw = tc.function.arguments || "";
      const content = typeof args.content === "string" ? args.content : "";
      const newText = typeof args.new === "string" ? args.new : "";
      if (content.length < TRIM_KEEP && newText.length < TRIM_KEEP) return;
      const slim = { path: args.path || args.file || "", chars: content.length || newText.length,
                     appended: !!args.append, trimmed: true };
      tc.function.arguments = JSON.stringify(slim);
    } catch (e) {}
  }

  function createdPath(tc, result) {
    const name = tc.function.name;
    if (name !== "write" && name !== "edit") return null;
    const m = /已(?:写入|追加|修改)\s+([^（\n]+)/.exec(result || "");
    if (!m) return null;
    return m[1].trim();
  }

  function traceLabel(tc, result) {
    const name = tc.function.name;
    let args = {};
    try { args = JSON.parse(tc.function.arguments || "{}"); } catch (e) {}
    if (name === "web_search") {
      const items = parseSearchResults(result);
      const hosts = [];
      items.forEach((it) => { const h = hostOf(it.url); if (h && hosts.indexOf(h) < 0) hosts.push(h); });
      return {
        icon: "🔍",
        name: I18N.t("搜索"),
        text: "「" + (args.query || "") + "」",
        meta: I18N.t("{n} 条 · {hosts}", { n: items.length, hosts: hosts.slice(0, 3).join(" · ") }) + (hosts.length > 3 ? " …" : ""),
      };
    }
    if (name === "web_fetch") {
      const h = hostOf(args.url || "");
      return { icon: "🌐", name: I18N.t("打开网页"), text: h || (args.url || ""), meta: I18N.t("已提取正文") };
    }
    if (name === "list" || name === "glob" || name === "grep" || name === "read") {
      const what = args.path || args.pattern || "";
      return { icon: "📁", name: name, text: what, meta: I18N.t("{n} 行返回", { n: (result || "").split("\n").length }) };
    }
    if (name === "write" || name === "edit" || name === "delete") {
      return { icon: "✏️", name: name, text: args.path || "", meta: I18N.t("已执行") };
    }
    if (name === "shell") {
      return { icon: "⌘", name: "shell", text: (args.command || "").slice(0, 40), meta: I18N.t("已执行") };
    }
    return { icon: "🔧", name: name, text: "", meta: "" };
  }

  function revealFile(path) {
    apiPost("/api/reveal", { path })
      .then(() => toast(I18N.t("已在资源管理器打开")))
      .catch((e) => toast(I18N.t("打开失败：{msg}", { msg: e.message })));
  }

  function renderFilePill(container, item) {
    const row = document.createElement("div");
    row.className = "file-row";
    const pill = document.createElement("div");
    pill.className = "file-pill";
    pill.title = item.path;
    const ic = document.createElement("span"); ic.textContent = "📄";
    const nm = document.createElement("span"); nm.className = "fname"; nm.textContent = item.name;
    const act = document.createElement("span"); act.className = "fact"; act.textContent = I18N.t("打开所在文件夹");
    pill.appendChild(ic); pill.appendChild(nm); pill.appendChild(act);
    pill.addEventListener("click", () => revealFile(item.path));
    row.appendChild(pill);
    container.appendChild(row);
  }

  // container：批量重绘时传 DocumentFragment（renderChat 末尾一次插入 + 一次滚动），
  // 不再每加一条轨迹就强制 scrollBottom。
  function renderTrace(bub, tc, result, container) {
    const info = traceLabel(tc, result);
    const row = document.createElement("div");
    row.className = "trace-row";
    const box = document.createElement("details");
    box.className = "trace-pill";

    const summary = document.createElement("summary");
    const ic = document.createElement("span"); ic.className = "ticon"; ic.textContent = info.icon;
    const nm = document.createElement("span"); nm.className = "tname"; nm.textContent = info.name;
    const tx = document.createElement("span"); tx.textContent = info.text;
    summary.appendChild(ic); summary.appendChild(nm); summary.appendChild(tx);
    if (info.meta) {
      const mt = document.createElement("span"); mt.className = "tsite"; mt.textContent = info.meta;
      summary.appendChild(mt);
    }
    if (tc.function.name === "web_search") {
      const more = document.createElement("span");
      more.className = "tmore";
      more.textContent = I18N.t("· 点击看详情");
      summary.appendChild(more);
    }
    box.appendChild(summary);

    // 详情：搜索结果给出「标题 + 可点链接」，其他工具贴原始返回
    const body = document.createElement("div");
    body.className = "trace-body";
    if (tc.function.name === "web_search") {
      const items = parseSearchResults(result);
      if (items.length) {
        items.forEach((it, i) => {
          const line = document.createElement("div");
          line.style.margin = "4px 0";
          const a = document.createElement("a");
          a.href = it.url; a.target = "_blank"; a.rel = "noopener"; a.textContent = it.title;
          const u = document.createElement("div");
          u.textContent = it.url;
          u.style.cssText = "font-size:10px;color:var(--dim2)";
          line.appendChild(a); line.appendChild(u);
          body.appendChild(line);
        });
      } else {
        body.textContent = result || I18N.t("（无返回）");
      }
    } else {
      body.textContent = result || I18N.t("（无返回）");
    }
    box.appendChild(body);
    row.appendChild(box);
    (container || $("thread")).appendChild(row);
  }

  // 一次流式请求；返回这一轮的文本/思考/tool_calls
  // 记住这一轮的气泡和所属会话：中途切会话后，catch 里不能再按
  // `$("thread").lastElementChild` 去找，否则「已停止」/报错会贴到别的会话上

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.shortJson = shortJson;
  window.approveTool = approveTool;
  window.parseSearchResults = parseSearchResults;
  window.hostOf = hostOf;
  window.trimWrittenArgs = trimWrittenArgs;
  window.createdPath = createdPath;
  window.traceLabel = traceLabel;
  window.revealFile = revealFile;
  window.renderFilePill = renderFilePill;
  window.renderTrace = renderTrace;
  window.TRIM_KEEP = TRIM_KEEP;
})();
