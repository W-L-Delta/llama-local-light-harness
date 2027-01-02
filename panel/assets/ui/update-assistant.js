// update-assistant.js —— TLH 自更新卡片（对话页设置与控制台共用）。
// 只调用 /api/components/update/* 与 /api/components/tasks/*；暂存走后台任务（同步入口 /api/components/update/stage 仍保留），应用需 confirm。
// 复用的 DOM id 在两页的标记里都存在；本文件随 ui.html 与 chat main.js 一起加载。
(function () {
  "use strict";

  if (window.I18N && window.UI_I18N_UPDATE) window.I18N.register(window.UI_I18N_UPDATE);

  var busy = false;
  var booted = false;
  var lastData = null;
  var job = null;
  var pollTimer = 0;
  var LAST = {
    title: "TLH 更新助手",
    group: "TLH 更新",
    hint: "先检查更新并暂存，再显式应用；应用前会备份，应用要求完全退出 TLH。",
    applyHint: "应用会先备份将被替换的文件，然后完全退出 TLH；外部助手在进程退出后替换文件并做健康检查，失败自动回滚，成功后重启 TLH。请先保存正在进行的工作。",
    rollbackHint: "健康检查失败或替换失败时，外部助手会恢复备份并把组件状态切回上一版；不会自动重启旧版本。",
    check: "检查更新",
    stage: "暂存更新",
    apply: "应用更新（退出并重启）",
    refresh: "刷新状态",
  };
  var STATUS = {
    idle: "尚未检查",
    "index-missing": "缺少索引条目",
    "update-available": "可更新",
    "up-to-date": "已是最新",
    staged: "已暂存",
    "apply-pending": "等待退出并应用",
    applied: "已应用",
    "rolled-back": "已回滚",
    "apply-failed": "应用失败",
    planned: "已生成计划",
    error: "失败",
  };

  function T(text, vars) {
    return window.I18N ? window.I18N.t(text, vars) : String(text);
  }
  function el(id) { return document.getElementById(id); }
  function setText(id, text) {
    var node = el(id);
    if (node) node.textContent = text == null ? "" : String(text);
  }
  function statusText(value) {
    var key = String(value || "");
    return T(STATUS[key] || key || "尚未检查");
  }
  function setBusy(flag) {
    busy = !!flag;
    ["tlhUpdateCheck", "tlhUpdateStage", "tlhUpdateApply", "tlhUpdateRefresh"].forEach(function (id) {
      var node = el(id);
      if (node) node.disabled = busy;
    });
    if (busy) {
      var apply = el("tlhUpdateApply");
      if (apply) apply.disabled = true;
    } else if (lastData) {
      var applyBtn = el("tlhUpdateApply");
      if (applyBtn) applyBtn.disabled = lastData.status !== "staged";
    }
    if (job) {
      var applyBusy = el("tlhUpdateApply");
      if (applyBusy) applyBusy.disabled = true;
    }
  }
  function setError(message) {
    var box = el("tlhUpdateError");
    if (!box) return;
    box.textContent = message || "";
    box.hidden = !message;
  }
  function showLinks(links) {
    var box = el("tlhUpdateLinks");
    if (!box) return;
    box.textContent = "";
    var items = Array.isArray(links) ? links : [];
    if (!items.length) {
      box.textContent = T("暂无上游链接");
      return;
    }
    var label = document.createElement("span");
    label.textContent = T("上游链接：");
    box.appendChild(label);
    items.forEach(function (item, index) {
      if (!item) return;
      if (index > 0) box.appendChild(document.createTextNode(" · "));
      var url = String(item.url || "");
      if (/^https?:\/\//i.test(url)) {
        var link = document.createElement("a");
        link.href = url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = String(item.variant || "") + " " + url;
        box.appendChild(link);
      } else {
        box.appendChild(document.createTextNode(
          String(item.variant || "") + " " + (url || T("（无链接）"))));
      }
      (Array.isArray(item.mirrors) ? item.mirrors : []).forEach(function (mirror) {
        if (!/^https?:\/\//i.test(String(mirror))) return;
        var m = document.createElement("a");
        m.href = String(mirror);
        m.target = "_blank";
        m.rel = "noopener noreferrer";
        m.textContent = " [mirror]";
        box.appendChild(m);
      });
    });
  }
  function resultLines(result) {
    var lines = [];
    if (!result) return lines;
    if (result.ok) {
      lines.push(T("外部助手已完成：{from} → {to}", {
        from: result.fromVersion || "?",
        to: result.toVersion || "?",
      }));
    } else {
      lines.push(T("外部助手失败：{msg}", {
        msg: result.error || result.code || T("未知原因"),
      }));
    }
    if (result.health && result.health.checked) {
      lines.push(result.health.healthy ? T("健康检查通过") : T("健康检查未通过"));
    } else {
      lines.push(T("未运行健康检查，不能宣称健康"));
    }
    if (result.rollback) {
      lines.push(T("已恢复 {n} 个文件", { n: result.rollback.filesRestored || 0 }));
      (Array.isArray(result.rollback.errors) ? result.rollback.errors : []).forEach(function (err) {
        lines.push(T("回滚错误：{msg}", { msg: err }));
      });
    }
    if (result.ok && result.restart && typeof result.restart === "object") {
      var rs = result.restart.status;
      if (rs === "started") {
        lines.push(T("已启动重启命令（PID {pid}）", { pid: result.restart.pid }));
      } else if (rs === "failed") {
        lines.push(T("面板已更新，但自动重启失败：{msg}；请手动启动 TLH。", {
          msg: result.restart.error || T("未知原因"),
        }));
      } else if (rs === "manual_required") {
        lines.push(T("面板已更新，但未找到可用启动器；请手动启动 TLH。"));
      } else if (rs === "skipped") {
        lines.push(T("面板已更新；本次未重启，请手动启动 TLH。"));
      } else if (rs === "not_attempted") {
        lines.push(T("未尝试重启。"));
      }
    } else if (result.restarted) {
      lines.push(T("已启动重启命令（PID {pid}）", { pid: result.pid }));
    }
    if (result.resultPath) {
      lines.push(T("结果：{path}", { path: result.resultPath }));
    }
    return lines;
  }
  function render(data) {
    if (!data) return;
    lastData = data;
    setText("tlhUpdateVersion", T("当前版本：{current} · 目标版本：{target}", {
      current: data.currentVersion || "—",
      target: data.targetVersion || "—",
    }));
    setText("tlhUpdateStatus", T("状态：{state}", { state: statusText(data.status) }));
    showLinks(data.upstreamLinks || []);
    var hints = [];
    (Array.isArray(data.warnings) ? data.warnings : []).forEach(function (item) {
      hints.push(String(item));
    });
    if (data.status === "up-to-date") hints.push(T("没有可用更新。"));
    if (data.status === "staged") {
      hints.push(T("已暂存 {version}（{variant}），可以应用更新。", {
        version: data.targetVersion || "?",
        variant: data.variant || "?",
      }));
    }
    if (data.status === "applied") {
      hints.push(T("更新已应用；当前版本 {version}。", { version: data.currentVersion || "?" }));
    }
    if (data.status === "rolled-back") hints.push(T("上次更新已回滚；详见备份与日志。"));
    if (data.status === "apply-pending") {
      hints.push(data.needsManualStart
        ? T("外部助手已启动并等待 TLH 完全退出；退出后会自动替换与健康检查；未找到可用启动器，成功后需手动启动 TLH。")
        : T("外部助手已启动，正在等待 TLH 完全退出；退出后会自动备份、替换、健康检查并在成功时重启。"));
    }
    if (data.needsManualStart && !hints.length) {
      hints.push(T("未找到可用启动器或自动重启失败；面板已更新后请手动启动 TLH。"));
    }
    setText("tlhUpdateHint", hints.join(" ") || T(LAST.hint));

    var lines = resultLines(data.lastResult);
    if (data.backup && data.backup.dir) {
      lines.push(T("备份：{path}", { path: data.backup.dir }));
    }
    if (data.logs && data.logs.path) {
      lines.push(T("日志：{path}", { path: data.logs.path }));
    }
    if (data.logs && data.logs.tail) {
      lines.push(String(data.logs.tail).slice(-2000));
    }
    setText("tlhUpdateResult", lines.join("\n"));
    setError(data.error || "");
    setBusy(false);
  }
  async function request(path, body) {
    var res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
      cache: "no-store",
    });
    var data = {};
    try { data = await res.json(); } catch (e) { data = {}; }
    if (!res.ok || (data && data.ok === false)) {
      throw new Error((data && (data.error || data.code)) || ("HTTP " + res.status));
    }
    return data || {};
  }
  async function act(kind, path, body, confirmText) {
    if (busy) return;
    if (confirmText && !window.confirm(T(confirmText))) return;
    setError("");
    setText("tlhUpdateHint", T("正在处理…"));
    setBusy(true);
    try {
      var data = await request(path, body || {});
      render(data);
    } catch (err) {
      var message = String((err && err.message) || err);
      setText("tlhUpdateHint", T("操作失败"));
      setError(T("操作失败") + "：" + message);
      setBusy(false);
    }
  }
  function stageText(task) {
    return T(task.stageText || "正在处理…") + " " + (task.progress || "");
  }
  function pollStage() {
    request("/api/components/tasks/status", { id: "tlh", kind: "update" }).then(function (data) {
      var task = data.task;
      if (task && task.active) {
        job = task;
        setText("tlhUpdateHint", stageText(task));
        pollTimer = setTimeout(pollStage, 600);
        return;
      }
      job = null;
      if (pollTimer) clearTimeout(pollTimer);
      pollTimer = 0;
      var stage = el("tlhUpdateStage");
      if (stage) stage.textContent = T(LAST.stage);
      setBusy(false);
      if (task) {
        refresh().then(function () {
          if (task.status === "failed") setError(String(task.error || T("操作失败")));
        });
      } else {
        refresh();
      }
    }).catch(function (err) {
      job = null;
      if (pollTimer) clearTimeout(pollTimer);
      pollTimer = 0;
      var stage = el("tlhUpdateStage");
      if (stage) stage.textContent = T(LAST.stage);
      setBusy(false);
      setError(String((err && err.message) || err));
    });
  }
  function stageStart() {
    if (job) {
      request("/api/components/tasks/cancel", { id: "tlh", kind: "update" }).catch(function (err) {
        setError(String((err && err.message) || err));
      });
      return;
    }
    if (busy) return;
    if (!window.confirm(T("暂存更新会下载并校验新版本，只写入组件目录，不会替换当前安装。继续？"))) return;
    setError("");
    setText("tlhUpdateHint", T("正在处理…"));
    setBusy(true);
    request("/api/components/tasks/start", { id: "tlh", kind: "update" }).then(function (data) {
      setBusy(false);
      job = data.task || { active: true };
      var stage = el("tlhUpdateStage");
      if (stage) stage.textContent = T("取消");
      pollStage();
    }).catch(function (err) {
      setBusy(false);
      setText("tlhUpdateHint", T("操作失败"));
      setError(T("操作失败") + "：" + String((err && err.message) || err));
    });
  }
  function refresh() {
    return act("status", "/api/components/update/status", {});
  }
  function init() {
    if (!el("tlhUpdateVersion") && !el("tlhUpdateStatus")) return;
    setText("tlhUpdateGroupTitle", T(LAST.group));
    setText("tlhUpdateTitle", T(LAST.title));
    setText("tlhUpdateHint", T(LAST.hint));
    setText("tlhUpdateApplyHint", T(LAST.applyHint));
    setText("tlhUpdateRollbackHint", T(LAST.rollbackHint));
    setText("tlhUpdateCheck", T(LAST.check));
    setText("tlhUpdateStage", T(job ? "取消" : LAST.stage));
    setText("tlhUpdateApply", T(LAST.apply));
    setText("tlhUpdateRefresh", T(LAST.refresh));
    if (booted) return;
    booted = true;
    var check = el("tlhUpdateCheck");
    if (check) check.addEventListener("click", function () {
      act("check", "/api/components/update/check", {});
    });
    var stage = el("tlhUpdateStage");
    if (stage) stage.addEventListener("click", function () { stageStart(); });
    var apply = el("tlhUpdateApply");
    if (apply) apply.addEventListener("click", function () {
      act("apply", "/api/components/update/apply", { confirm: true },
        "应用更新会先备份并将完全退出 TLH；外部助手在退出后替换文件并做健康检查，失败自动回滚，成功后重启 TLH。请先保存正在进行的工作。继续？");
    });
    var reload = el("tlhUpdateRefresh");
    if (reload) reload.addEventListener("click", function () { refresh(); });
    window.addEventListener("llama-langchange", function () {
      init();
      if (lastData) render(lastData);
    });
  }
  function boot() {
    init();
    if (!el("tlhUpdateStatus")) return;
    request("/api/components/tasks/status", { id: "tlh", kind: "update" }).then(function (data) {
      var task = data.task;
      if (task && task.active) {
        job = task;
        var stage = el("tlhUpdateStage");
        if (stage) stage.textContent = T("取消");
        pollStage();
        return;
      }
      refresh();
    }).catch(function () { refresh(); });
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  window.TLHUpdateAssistant = {
    refresh: refresh,
    render: render,
    open: boot,
  };
})();
