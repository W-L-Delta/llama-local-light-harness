// sandbox.js —— 控制台模块：沙箱等级 / 实际能力 / 降级风险确认
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
// 入口位于 HTML 的「harness 功能（全局）」(右栏底部 details) 的沙箱卡内。

  const SANDBOX_LEVEL_TEXT = {
    off: "不启用", L0: "未隔离", L1: "文件隔离",
    L2: "文件 + 网络隔离", L3: "严格隔离",
  };
  const SANDBOX_FEATURE_TEXT = {
    fs_isolation: "文件隔离", net_isolation: "网络隔离",
    privilege_hardening: "权限/系统调用加固",
  };
  // L1 只做文件隔离、仍不隔离网络：Linux L1 的 shell 仍可访问本机回环（含面板 API 127.0.0.1:8090）。
  // L1 生效时面板自动生成 [panel] token 并让浏览器自动登录；沙箱内读不到该口令。风险链在级别状态与降级确认里重复显示。
  const L1_WARNING = "L1 只做文件隔离、不隔离网络：Linux 下 L1 的 shell 仍可访问本机回环（含面板 API 127.0.0.1:8090）。L1 生效时面板会自动生成访问口令 [panel] token（已有显式值则保留）并让浏览器自动登录；沙箱内读不到该口令，L1 调面板 API 需要凭据。需要网络隔离仍请用 L2/L3，共享主机仍建议自设 [panel] token。";
  // Linux seccomp 系统调用表只覆盖 x86_64；其他架构上 L2/L3 不可用，L1 也没有 setsid/setpgid 过滤。
  const SANDBOX_ARCH_WARNING = "当前 Linux 架构 {arch} 没有 seccomp 系统调用表：L2/L3 不可用（会报「seccomp 不支持当前架构」），L1 也无法安装 setsid/setpgid 过滤，仅剩 Landlock 文件隔离；需要网络隔离或系统调用加固请使用 x86_64 Linux。";

  let sandboxLast = null;
  let sandboxReq = 0;
  let sandboxBusy = false;

  function sandboxLevelText(level) {
    return T(SANDBOX_LEVEL_TEXT[level] || level || "off");
  }
  function sandboxFeatureText(name) {
    return T(SANDBOX_FEATURE_TEXT[name] || name);
  }
  function sandboxSyncSelect() {
    const sel = $("#sandboxLevel");
    if (sel && window.TLSelect) TLSelect.sync(sel);
  }

  // 仅 Linux probe 会在 details.arch 里报告架构；非 x86_64 且 seccomp 能力缺失时提示架构限制。
  function sandboxArchWarning(st) {
    const arch = String((st && st.details && st.details.arch) || "").toLowerCase();
    if (!arch || arch === "x86_64" || arch === "amd64") return "";
    const features = (st && st.features) || {};
    if (features.net_isolation && features.privilege_hardening) return "";
    return T(SANDBOX_ARCH_WARNING, { arch: arch });
  }

  function sandboxSummary(st) {
    const el = $("#harnessSandbox");
    if (!el) return;
    if (!st || typeof st !== "object" || st.error) { el.textContent = T("沙箱：未知"); return; }
    const req = st.requested || "off";
    const eff = req === "off" ? "off" : (st.effective || "off");
    let text = T("沙箱：{level}", { level: sandboxLevelText(eff) });
    if (req !== "off" && st.degraded) text += st.consent_required ? T("（待确认）") : T("（已降级）");
    el.textContent = text;
  }

  function sandboxApply(st) {
    if (!st || typeof st !== "object") return;
    sandboxLast = st;
    sandboxSummary(st);
    const sel = $("#sandboxLevel");
    if (sel) {
      sel.value = st.requested || "off";
      sandboxSyncSelect();
    }
    const backend = $("#sandboxBackend");
    if (backend) {
      const mech = (st.details && st.details.mechanism) || st.backend || "—";
      backend.textContent = mech;
    }
    const status = $("#sandboxStatus");
    const reasons = $("#sandboxReasons");
    const acceptRow = $("#sandboxAcceptRow");
    const acceptBtn = $("#sandboxAccept");
    const levelHint = $("#sandboxLevelHint");
    if (levelHint) {
      levelHint.textContent = T("本机最高可用：{level}", {
        level: sandboxLevelText(st.supported || "L0"),
      });
    }
    if (st.error) {
      if (status) status.textContent = T("沙箱状态读取失败：{msg}", { msg: st.error });
      if (reasons) reasons.style.display = "none";
      if (acceptRow) acceptRow.style.display = "none";
      return;
    }
    const req = st.requested || "off";
    const eff = st.effective || "off";
    const missing = (st.missing || []).map(sandboxFeatureText).join(" / ") || "—";
    const enabled = req !== "off";
    if (status) {
      let text;
      if (!enabled) {
        text = T("沙箱未启用；触宿主机工具按原路径执行，不经过沙箱。");
      } else if (st.degraded) {
        text = T("请求 {req}，实际 {eff}；缺少：{missing}", {
          req: sandboxLevelText(req), eff: sandboxLevelText(eff), missing: missing,
        });
        text += st.consent_required
          ? T("；尚未确认风险，触宿主机工具会被拦住")
          : T("；已确认当前降级风险");
      } else {
        text = T("请求 {req}，实际 {eff}；所有要求的能力可用", {
          req: sandboxLevelText(req), eff: sandboxLevelText(eff),
        });
      }
      status.textContent = text;
    }
    if (reasons) {
      const rows = [];
      // 非 x86_64 Linux：seccomp 表缺失是架构限制；沙箱关闭时也提示，说明本机能力边界。
      const archWarning = sandboxArchWarning(st);
      if (archWarning) rows.push(archWarning);
      // L1 风险提示：无论是否降级都显示（它是级别本身的边界，不是降级信息）
      if (enabled && (req === "L1" || eff === "L1")) rows.push(T(L1_WARNING));
      if (enabled && st.degraded && (st.missing || []).length) {
        (st.missing || []).forEach((name) => {
          const why = (st.reasons && st.reasons[name]) || "";
          rows.push(sandboxFeatureText(name) + (why ? "：" + why : ""));
        });
      }
      const shellNote = enabled && st.details && st.details.shell_note;
      if (shellNote) rows.push(T("提示：{note}", { note: shellNote }));
      if (rows.length) {
        reasons.textContent = rows.join("；");
        reasons.style.display = "";
      } else {
        reasons.style.display = "none";
      }
    }
    if (acceptRow) {
      const show = Boolean(enabled && st.degraded && st.consent_required);
      acceptRow.style.display = show ? "" : "none";
      if (show && acceptBtn) {
        acceptBtn.textContent = T("允许按 {eff} 继续（承担风险）", {
          eff: sandboxLevelText(eff),
        });
      }
    }
  }

  async function loadSandbox(refresh) {
    if (sandboxBusy) return;
    const seq = ++sandboxReq;
    try {
      const st = await api("/api/sandbox" + (refresh ? "?refresh=1" : ""));
      if (seq !== sandboxReq) return;
      sandboxApply(st);
    } catch (e) {
      if (seq === sandboxReq && $("#sandboxStatus")) {
        $("#sandboxStatus").textContent = T("沙箱状态读取失败：{msg}", { msg: e.message });
      }
    }
  }

  async function sandboxSetLevel(level) {
    if (sandboxBusy) return;
    sandboxBusy = true;
    ++sandboxReq;  // 作废正在返回的轮询结果
    try {
      const st = await api("/api/sandbox", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ level }),
      });
      sandboxApply(st);
      if (st.enabled && st.degraded && st.consent_required) {
        toast(T("沙箱降级到 {eff}：缺少 {missing}；请在「harness 功能（全局）」的沙箱里确认风险。", {
          eff: sandboxLevelText(st.effective),
          missing: (st.missing || []).map(sandboxFeatureText).join(" / ") || "—",
        }), true);
      } else if (st.enabled) {
        toast(T("沙箱级别：{level}", { level: sandboxLevelText(st.effective) }));
      } else {
        toast(T("沙箱已关闭"));
      }
    } catch (e) {
      toast(e.message, true);
      sandboxBusy = false;
      await loadSandbox();
    } finally {
      sandboxBusy = false;
    }
  }

  async function sandboxAcceptRisk() {
    const st = sandboxLast;
    if (!st || !st.degraded) return;
    const req = st.requested || "off";
    const eff = st.effective || "off";
    const missing = (st.missing || []).map(sandboxFeatureText).join(" / ") || "—";
    const l1 = req === "L1" || eff === "L1";
    const msg = T("请求 {req} 高于当前可用级别 {eff}：缺少 {missing}。\n\n确认后，触宿主机工具会按 {eff} 运行（不是请求的 {req}）。\n这个风险由你明确承担；平台能力或请求级别变化后会重新要求确认。\n\n继续？",
      { req: sandboxLevelText(req), eff: sandboxLevelText(eff), missing: missing })
      + (l1 ? "\n\n" + T(L1_WARNING) : "");
    if (!confirm(msg)) {
      return;
    }
    if (sandboxBusy) return;
    sandboxBusy = true;
    ++sandboxReq;
    try {
      const out = await api("/api/sandbox/accept", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      sandboxApply(out);
      toast(T("已确认当前降级风险；可按 {eff} 运行。", { eff: sandboxLevelText(out.effective) }));
    } catch (e) {
      toast(e.message, true);
      sandboxBusy = false;
      await loadSandbox();
    } finally {
      sandboxBusy = false;
    }
  }

  document.addEventListener("change", (e) => {
    if (!e.target || e.target.id !== "sandboxLevel" || sandboxBusy) return;
    sandboxSetLevel(e.target.value);
  });
  document.addEventListener("click", (e) => {
    if (e.target && e.target.id === "sandboxAccept") sandboxAcceptRisk();
  });
  window.addEventListener("focus", () => { loadSandbox(); });
  loadSandbox();
  setInterval(() => { loadSandbox(); }, 10000);
