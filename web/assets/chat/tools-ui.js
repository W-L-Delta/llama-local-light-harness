(function () {
// tools-ui.js —— 对话页模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 main.js 的 import 图。
//
// 工具审批弹窗 + 执行轨迹（trace）渲染，从 tools.js 拆出来；tools.js 只留工具循环。

  function shortJson(o, max = 200) {
    let t = "";
    try { t = JSON.stringify(o); } catch (e) { t = String(o); }
    return t.length > max ? t.slice(0, max) + "…" : t;
  }

  function approveTool(name, args, verdict) {
    const v = verdict || {};
    const pol = trustPolicy();
    // 风险以服务端判定为准：事件只带 reason/risks 时从两项推断越界/超限/高危，
    // 本地 riskOf/outsideWorkspace 只作兜底（它们不剥引号、不展开 ~、不解析软链）。
    const reason = String(v.reason || "").trim();
    const risks = Array.isArray(v.risks) ? v.risks.map((x) => String(x || "")).filter(Boolean) : [];
    const serverHigh = risks.length > 0 || /越出工作区|越界|超限|强制|上限/.test(reason);
    // action 全量传入时 kind="approval" 是动作类型，不是工具类别；工具 kind 只在已知类别时采用。
    const kind = v.toolKind || (KIND_LABEL[v.kind] ? v.kind : "") || toolKind(name);
    const risk = v.risk || (serverHigh ? "high" : riskOf(name, args));
    const kindText = I18N.t(v.kind_label || KIND_LABEL[kind] || "工具");
    const riskText = I18N.t(v.risk_label || RISK_LABEL[risk] || risk);
    const outside = typeof v.outside === "boolean" ? v.outside
      : (/越出工作区|越界/.test(reason) || (risk === "high" && kind === "write"));
    const detail = outside
      ? I18N.t("模型想用 <b>{name}</b> 动<b>工作区之外</b>的内容", { name: esc(name) })
      : I18N.t("模型想执行一次{risk}的 <b>{name}</b>（{kind}）", { risk: riskText, name: esc(name), kind: kindText });
    // 服务端判定给出的原因与高危标签逐条展示（纯文本转义，不拼未转义 HTML）。
    const reasonHtml = reason
      ? '<div class="approve-reason" role="note" style="margin-top:8px;padding:6px 9px;border-left:3px solid var(--amber);background:var(--sunken);font-size:12px;line-height:1.6">'
        + esc(reason) + "</div>"
      : "";
    const risksHtml = risks.length
      ? '<div class="approve-risks" style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">'
        + risks.map((r) => '<span class="approve-risk" style="padding:1px 8px;border:1px solid var(--danger-fg);border-radius:999px;color:var(--danger-fg);font-size:11.5px">'
          + esc(r) + "</span>").join("")
        + "</div>"
      : "";
    // 询问策略说明：不同 ask 模式的「问法」完全不同，写错会让操作者以为程序坏了。
    // C 方案（既定）：never 下工作区内写 / 删 / shell 都不弹窗，只有越界路径与
    // 超限强制审批仍会问；弹窗只在真的需要确认时出现（越界 / 超限 / 其它 ask 模式）。
    let askHint;
    if (pol.ask === "always") {
      askHint = '<label style="display:flex;gap:8px;align-items:center;margin-top:10px;font-size:12px;color:var(--dim);cursor:pointer">' +
        '<input type="checkbox" id="apRemember"> ' +
        I18N.t("本会话内「{kind}」不再询问", { kind: kindText }) + '</label>';
    } else if (pol.ask === "never") {
      askHint = '<div class="hintx" style="margin-top:10px">' +
        I18N.t("这张卡设为「从不询问」；工作区内写 / 删 / 执行命令都不再弹窗，只有越界路径（以及某个工具超过本轮限额时）仍会确认。") + '</div>';
    } else if (pol.ask === "risk") {
      askHint = '<div class="hintx" style="margin-top:10px">' +
        I18N.t("「只问高危」：越界写 / 删除 / 执行命令每次都会确认。") + '</div>';
    } else if (pol.ask === "kind") {
      askHint = '<div class="hintx" style="margin-top:10px">' +
        I18N.t("本等级固定：本会话内「{kind}」只问一次，之后同类自动放行（🔒 菜单可清除已记住的批准）", { kind: kindText }) + '</div>';
    } else {
      askHint = '<div class="hintx" style="margin-top:10px">' +
        I18N.t("每回合每个工具前 N 次免询问；超限后每次确认。") + '</div>';
    }
    // shell 的提醒要按实际询问策略写：只有 always/risk 才是「每次都确认」；
    // kind 是同类只问一次、超限后每次问；never 默认不问（仅超限）。
    const shellHint = pol.ask === "quota"
      ? I18N.t("执行命令受免询问次数与硬底线控制；超限或命中高危模式时确认；执行记录写入审计日志 panel/data/shell-audit.log")
      : (pol.ask === "never"
      ? I18N.t("这张卡设为「从不询问」：执行命令默认不再确认（只有超过本轮限额才会问）；执行记录写入审计日志 panel/data/shell-audit.log")
      : (pol.ask === "always" || pol.ask === "risk"
        ? I18N.t("执行命令每次都会确认一次，并写入审计日志 panel/data/shell-audit.log")
        : I18N.t("本等级下「执行命令」同类只问一次；超过本轮限额后每次都会确认；执行记录写入审计日志 panel/data/shell-audit.log")));
    return new Promise((resolve) => {
      dialog({
        title: I18N.t("{risk}操作：{kind}（{name}）", { risk: riskText, kind: kindText, name: name }),
        body: '<div style="font-size:12.5px;line-height:1.7">' + detail + "</div>" +
              reasonHtml + risksHtml +
              '<pre class="approve-args">' + esc(shortJson(args, 1200)) + "</pre>" +
              askHint +
              '<div class="hintx">' + I18N.t("信任等级：{trust} · {ask}<br>不是权限——权限决定能不能用，信任等级只决定问不问、每个工具每轮能用几次",
                { trust: I18N.t(TRUST_LABEL[pol.level] || pol.level), ask: I18N.t(ASK_LABEL[pol.ask] || pol.ask) }) + '</div>' +
              (name === "run_command"
                ? '<div class="hintx" style="margin-top:10px;color:var(--danger-fg,#ffb4a8)">' + shellHint + '</div>'
                : ""),
        ok: I18N.t("允许"), cancel: I18N.t("拒绝"), danger: risk === "high",
        onOpen(box, close) {
          const yes = box.querySelector("[data-yes]");
          yes.onclick = () => {
            // 只有真的渲染出「始终允许」复选框时才可能 remember=true。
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

  // 写/追加成功后把大段正文换成「路径 + 字数」的逻辑已服务端化（panel/agent/loop.py）；
  // 前端不再裁剪 tool_call 参数（旧 trimWrittenArgs / TRIM_KEEP 已删除）。

  function artifactPaths(result) {
    const out = [];
    const re = /^\[\u4ea7\u7269\]\s*(.+)$/gm;
    const text = String(result || "");
    let match;
    while ((match = re.exec(text))) {
      const item = match[1].trim();
      if (item && out.indexOf(item) < 0) out.push(item);
    }
    return out;
  }

  function createdPath(tc, result) {
    const name = tc.function.name;
    if (name !== "write_file" && name !== "edit_file") {
      if (String(name).indexOf("custom_") === 0) {
        const paths = artifactPaths(result);
        return paths.length ? paths[0] : null;
      }
      return null;
    }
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
        text: I18N.t("「{name}」", { name: args.query || "" }),
        meta: I18N.t("{n} 条 · {hosts}", { n: items.length, hosts: hosts.slice(0, 3).join(" · ") }) + (hosts.length > 3 ? " …" : ""),
      };
    }
    if (name === "web_fetch") {
      const h = hostOf(args.url || "");
      return { icon: "🌐", name: I18N.t("打开网页"), text: h || (args.url || ""), meta: I18N.t("已提取正文") };
    }
    if (name === "list_dir" || name === "glob" || name === "grep" || name === "read_file") {
      const what = args.path || args.pattern || "";
      return { icon: "📁", name: name, text: what, meta: I18N.t("{n} 行返回", { n: (result || "").split("\n").length }) };
    }
    if (name === "write_file" || name === "edit_file" || name === "delete_file" || name === "move_file") {
      return { icon: "✏️", name: name, text: args.path || args.destination || "", meta: I18N.t("已执行") };
    }
    if (String(name).indexOf("custom_") === 0) {
      const paths = artifactPaths(result);
      return {
        icon: "🧩", name: name, text: args.path || args.command || "",
        meta: paths.length
          ? I18N.t("{n} 个产物：{names}", { n: paths.length, names: paths.slice(0, 3).join("、") })
            + (paths.length > 3 ? " …" : "")
          : I18N.t("已执行"),
      };
    }
    if (name === "run_command") {
      return { icon: "⌘", name: "run_command", text: (args.command || "").slice(0, 40), meta: I18N.t("已执行") };
    }
    if (name === "run_python") {
      return { icon: "🐍", name: "run_python", text: (args.code || "").slice(0, 40), meta: I18N.t("已执行") };
    }
    if (name === "system_info" || name === "get_time") {
      return { icon: "🖥", name: name, text: "", meta: I18N.t("已执行") };
    }
    if (name === "http_request") {
      return { icon: "🌐", name: "http_request", text: ((args.method || "GET") + " " + (args.url || "")).slice(0, 70), meta: I18N.t("已执行") };
    }
    if (name === "run_in_background") {
      return { icon: "⏳", name: "run_in_background", text: (args.command || "").slice(0, 50), meta: I18N.t("已启动") };
    }
    if (name === "read_output") {
      return { icon: "📄", name: "read_output", text: String(args.job_id || ""), meta: I18N.t("已读取") };
    }
    if (name === "stop_background") {
      return { icon: "⏹", name: "stop_background", text: String(args.job_id || ""), meta: I18N.t("已停止") };
    }
    if (name === "list_jobs") {
      return { icon: "📋", name: "list_jobs", text: "", meta: I18N.t("已读取") };
    }
    if (name === "view_image") {
      return { icon: "🖼", name: "view_image", text: String(args.path || ""), meta: I18N.t("已查看") };
    }
    return { icon: "🔧", name: name, text: "", meta: "" };
  }

  function askUserArgs(tc) {
    let args = {};
    try { args = JSON.parse((tc && tc.function && tc.function.arguments) || "{}"); } catch (e) {}
    return {
      question: String((args && args.question) || ""),
      options: Array.isArray(args && args.options) ? args.options.map((x) => String(x)) : [],
    };
  }

  function makeAskCard(action, interactive) {
    const wrap = document.createElement("div");
    wrap.className = "trace-row ask-row";
    const card = document.createElement("div");
    card.className = "ask-card";
    card.dataset.callId = String((action && action.callId) || "");
    const title = document.createElement("div");
    title.style.cssText = "font-size:11px;color:var(--dim2);margin-bottom:5px";
    title.textContent = I18N.t("模型想问你：");
    const q = document.createElement("div");
    q.className = "ask-question";
    q.style.cssText = "font-size:13px;line-height:1.65;white-space:pre-wrap";
    q.textContent = action && action.question ? String(action.question) : "";
    card.appendChild(title); card.appendChild(q);
    const options = (action && Array.isArray(action.options)) ? action.options : [];
    if (options.length) {
      const opts = document.createElement("div");
      opts.className = "ask-options";
      opts.style.cssText = "display:flex;gap:6px;flex-wrap:wrap;margin-top:8px";
      options.forEach((opt) => {
        const b = document.createElement("button");
        b.type = "button"; b.className = "btn ask-option"; b.textContent = String(opt);
        if (!interactive) b.disabled = true;
        opts.appendChild(b);
      });
      card.appendChild(opts);
    }
    const status = document.createElement("div");
    status.className = "ask-status";
    status.style.cssText = "font-size:12px;color:var(--dim);margin-top:7px;white-space:pre-wrap";
    card.appendChild(status);
    let input = null, send = null, cancel = null;
    if (interactive) {
      const row = document.createElement("div");
      row.style.cssText = "display:flex;gap:6px;margin-top:8px;align-items:flex-end";
      input = document.createElement("textarea");
      input.className = "ask-answer"; input.rows = 1;
      input.placeholder = I18N.t("输入你的回答…");
      input.style.cssText = "flex:1;min-height:32px;max-height:120px;resize:vertical;box-sizing:border-box";
      send = document.createElement("button"); send.type = "button"; send.className = "btn ask-send"; send.textContent = I18N.t("回答");
      cancel = document.createElement("button"); cancel.type = "button"; cancel.className = "btn ask-cancel"; cancel.textContent = I18N.t("取消");
      row.appendChild(input); row.appendChild(send); row.appendChild(cancel);
      card.appendChild(row);
    }
    wrap.appendChild(card);
    return { wrap, card, status, input, send, cancel };
  }

  function finishAskCard(card, status, output) {
    if (!card) return;
    card.querySelectorAll("button,textarea").forEach((el) => { el.disabled = true; });
    const st = card.querySelector(".ask-status");
    if (!st) return;
    const text = String(output || "");
    // 后端 tool.result 的中文协议前缀；用 Unicode 转义避免把协议哨兵当成界面文案。
    const ansPrefix = "\u64cd\u4f5c\u8005\u56de\u7b54\uff1a";
    const m = text.indexOf(ansPrefix) === 0 ? [text, text.slice(ansPrefix.length)] : null;
    st.textContent = m ? I18N.t("你的回答：") + m[1] : text;
    st.style.color = m ? "var(--dim)" : "var(--amber)";
  }

  // 实时提问：卡片挂到 #thread（与历史 renderTrace 的 ask_user 卡片一致）。气泡会在下一轮
  // startRound/finalizeRound 被整段覆写/移除，挂进气泡会把已答的问题一起清掉。
  // 提交后不等在这里，服务端会继续发 tool.result。
  function showAskQuestion(bubble, action) {
    if (!bubble || !action) return null;
    const thread = (document.getElementById && document.getElementById("thread"))
      || (bubble.closest && bubble.closest(".row") && bubble.closest(".row").parentNode)
      || bubble.parentNode || bubble;
    const callId = String(action.callId || "");
    if (callId && thread.querySelectorAll) {
      for (const old of thread.querySelectorAll(".ask-card")) {
        // 重连重放同一 call_id 时不重复挂卡片
        if (old.dataset.callId === callId) return { card: old, status: old.querySelector(".ask-status") };
      }
    }
    const built = makeAskCard(action, true);
    built.card.dataset.ticket = String(action.ticket || "");
    const submit = async (cancel, value) => {
      if (!action.ticket) return;
      built.card.querySelectorAll("button,textarea").forEach((el) => { el.disabled = true; });
      built.status.textContent = cancel ? I18N.t("正在取消…") : I18N.t("正在发送回答…");
      try {
        const r = await window.apiPost("/api/tools/ask/answer", cancel
          ? { ticket: action.ticket, cancel: true }
          : { ticket: action.ticket, answer: String(value || "").trim() });
        if (!r || !r.ok) throw new Error((r && r.error) || I18N.t("提交回答失败"));
        built.status.textContent = cancel ? I18N.t("已取消") : I18N.t("已提交，等待模型继续…");
      } catch (e) {
        built.status.textContent = (e && e.message) || I18N.t("提交回答失败");
        built.status.style.color = "var(--amber)";
        // 普通网络失败允许重试；过期/重复提交由服务端拒绝，重试也只会拿到明确错误。
        built.card.querySelectorAll("button,textarea").forEach((el) => { el.disabled = false; });
      }
    };
    if (built.input) built.input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(false, built.input.value); }
    });
    if (built.send) built.send.onclick = () => {
      const value = (built.input && built.input.value || "").trim();
      if (!value) { built.status.textContent = I18N.t("请输入回答"); return; }
      submit(false, value);
    };
    if (built.cancel) built.cancel.onclick = () => submit(true, "");
    built.card.querySelectorAll(".ask-option").forEach((b) => {
      b.onclick = () => submit(false, b.textContent || "");
    });
    thread.appendChild(built.wrap);
    if (built.input && typeof built.input.focus === "function") built.input.focus();
    return built;
  }

  function settleAskUser(bubble, action) {
    if (!bubble || !action) return false;
    // 实时卡片在 #thread 顶层，不在气泡里（气泡可能已被下一轮换掉）。
    const root = (document.getElementById && document.getElementById("thread")) || bubble;
    const cards = root.querySelectorAll ? root.querySelectorAll(".ask-card") : [];
    let card = null;
    for (const c of cards) {
      if (c.dataset.callId === String(action.callId || "")) { card = c; break; }
    }
    if (!card) return false;
    finishAskCard(card, action.ok, action.output);
    return true;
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
    if (tc && tc.function && tc.function.name === "ask_user") {
      const args = askUserArgs(tc);
      const built = makeAskCard({
        callId: (tc && tc.id) || "",
        question: args.question,
        options: args.options,
        ticket: "",
      }, false);
      finishAskCard(built.card, true, result);
      (container || $("thread")).appendChild(built.wrap);
      return;
    }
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
  window.artifactPaths = artifactPaths;
  window.approveTool = approveTool;
  window.parseSearchResults = parseSearchResults;
  window.hostOf = hostOf;
  window.createdPath = createdPath;
  window.traceLabel = traceLabel;
  window.revealFile = revealFile;
  window.renderFilePill = renderFilePill;
  window.renderTrace = renderTrace;
  window.showAskQuestion = showAskQuestion;
  window.settleAskUser = settleAskUser;
})();
