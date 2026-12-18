"""系统/工程类接口：启动、会话、池外配置、工具、信任、保活、退出、文件。"""
from __future__ import annotations

from pathlib import Path

from core.paths import normalize_raw


def _resolved(path, A):
    """把工作区/目标解析成真实路径；非法路径返回 None。"""
    try:
        return A.Path(str(path)).resolve()
    except (OSError, RuntimeError, ValueError, TypeError):
        return None


def _reveal_roots(A, payload, h):
    """解析 `/api/reveal` 允许的根目录，返回 (roots, error_response)。

    允许范围（B-03）：
    - 默认 `[tools] workspace`；
    - 会话索引 `workspaces[].folder` 里配置的所有工作区根（会话级工作区）；
    - 显式传 `workspace` 时，它必须等于上述某个根（不能任意路径）；
    - 显式传 `conv`（或 `cid`）时，只用该会话的工作区（没记 folder 就回落默认工作区）。

    找不到会话返回 404，越界/不匹配返回 403；都写进 error_response。
    """
    default_ws = None
    try:
        st = A.tools_state() or {}
        default_ws = _resolved(str(st.get("workspace") or ""), A)
    except Exception:  # noqa: BLE001 - 配置读不了时仍可尝试会话工作区
        default_ws = None

    try:
        index = A.load_index() or {}
    except Exception:  # noqa: BLE001 - 索引损坏时只用默认工作区
        index = {}
    session_roots: list[Path] = []
    session_by_conv: dict[str, Path] = {}
    for ws in index.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        folder = str(ws.get("folder") or "").strip()
        root = _resolved(folder, A) if folder else None
        if root is not None:
            if root not in session_roots:
                session_roots.append(root)
        for conv in ws.get("convs") or []:
            if isinstance(conv, dict) and conv.get("id") is not None:
                session_by_conv[str(conv.get("id"))] = root if root is not None else default_ws

    conv_id = str(payload.get("conv") or payload.get("cid") or "").strip()
    requested = str(payload.get("workspace") or "").strip()
    requested_root = _resolved(requested, A) if requested else None

    if conv_id:
        if conv_id not in session_by_conv:
            return None, h._error("会话不存在：" + conv_id, 404)
        conv_root = session_by_conv[conv_id]
        roots = [conv_root] if conv_root is not None else []
        if requested:
            if requested_root is None or requested_root not in roots:
                return None, h._error("只允许打开工作区内的文件", 403)
        return roots, None

    all_roots: list[Path] = []
    if default_ws is not None:
        all_roots.append(default_ws)
    for root in session_roots:
        if root not in all_roots:
            all_roots.append(root)
    if requested:
        if requested_root is None or requested_root not in all_roots:
            return None, h._error("只允许打开工作区内的文件", 403)
        return [requested_root], None
    return all_roots, None


def _inside_any(target: Path, roots) -> bool:
    for root in roots:
        try:
            target.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def post_1_sessions(h, path, payload, A):
    if not isinstance(payload, dict) or not isinstance(payload.get("workspaces"), list):
        return h._error("会话数据格式不对：需要 {workspaces: [...]}", 400)
    if payload.get("uiOnly"):
        # 浏览器只写 UI 状态：消息/摘要/裁剪点必须用服务端已有值，客户端不能覆盖。
        from core import panelsess
        payload = panelsess.merge_ui_state(payload)
    # 多窗口 CAS（审计 S3/P2-2）：整包写必须带 baseUpdatedAt。不传就退化成
    # last-writer-wins，B 窗口的旧快照会把 A 窗口刚建的会话从索引里挤掉。
    # 缺失 → 428（客户端需要先重新加载再写），而不是静默覆盖。
    if payload.get("baseUpdatedAt") is None:
        return h._json({"error": "保存请求缺少 baseUpdatedAt（多窗口保护必须带）",
                        "missing_base": True, "data": A.load_sessions()}, 428)
    try:
        size = A.save_sessions(payload)
    except A.SessionConflict:
        return h._json({"error": "另一个窗口已经更新过会话，请重新加载",
                        "conflict": True, "data": A.load_sessions()}, 409)
    return h._json({"ok": True, "bytes": size, "file": str(A.SESS_FILE)})


def post_2_reveal(h, path, payload, A):
    """在文件管理器里选中工作区内的文件。

    B-03：除默认 `[tools] workspace` 外，也接受会话级工作区（`workspaces[].folder`）；
    可用 `conv`/`cid` 或 `workspace`（必须是已配置的工作区根）收窄范围。
    目标必须已存在且解析后的真实路径位于允许的根内（符号链接/junction 跳出会被拒）。
    """
    raw = str(payload.get("path") or "").strip()
    if not raw:
        return h._error("缺少 path", 400)
    target = A.Path(raw)
    if not target.is_file():
        return h._error("文件不存在：" + raw, 404)
    roots, error = _reveal_roots(A, payload, h)
    if error is not None:
        return error
    resolved = _resolved(target, A)
    if resolved is None or not _inside_any(resolved, roots or []):
        return h._error("只允许打开工作区内的文件", 403)
    try:
        if A.IS_WIN:
            A.subprocess.Popen(["explorer.exe", "/select," + str(target)], close_fds=True)
        else:
            A.subprocess.Popen(["xdg-open", str(target.parent)], close_fds=True)
    except Exception as exc:  # noqa: BLE001
        return h._error(f"打开文件管理器失败：{exc}", 500)
    A.log(f"reveal {target}")
    return h._json({"ok": True, "path": str(target)})


def post_9_chat_config(h, path, payload, A):
    updates = {"chat": {}}
    if "summarize" in payload:
        updates["chat"]["summarize"] = "true" if A.as_bool(payload.get("summarize")) else "false"
    if "sum_threshold" in payload:
        try:
            th = float(payload.get("sum_threshold"))
        except (TypeError, ValueError):
            return h._error("sum_threshold 必须是数字", 400)
        updates["chat"]["sum_threshold"] = f"{min(0.95, max(0.1, th)):.2f}"
    if "sum_keep" in payload:
        updates["chat"]["sum_keep"] = str(max(1, min(50, A.as_int(payload.get("sum_keep"), 4))))
    if updates["chat"]:
        try:
            A.update_conf(updates)
        except ValueError as exc:
            return h._error(str(exc), 400)
    return h._json(A.chat_cfg(A.parse_conf()))


# [web] 里可以按引擎单独配超时的键（providers.engine_timeout 消费）。
# 以前 POST /api/web/config 不收这些键，写进 ini 也不会生效（审计 P2-24）。
WEB_ENGINE_TIMEOUT_KEYS = ("timeout_searxng", "timeout_custom", "timeout_wiki",
                           "timeout_github", "timeout_arxiv", "timeout_hn")


def post_10_web_config(h, path, payload, A):
    updates = {"web": {}}
    if "enabled" in payload:
        updates["web"]["enabled"] = "true" if A.as_bool(payload.get("enabled")) else "false"
    bool_keys = {"block_private", "site_api", "search_fallback", "jina",
                 "use_system_proxy"}
    for key in ("engine", "max_results", "max_chars", "timeout", "search_budget",
                "block_private",
                "render", "render_timeout", "render_max_kb", "site_api",
                "search_fallback", "jina", "jina_base", "use_system_proxy",
                "engine_fail_limit", "engine_cooldown", "fallback",
                "fetch_pages", "scan_pages", "searxng", "custom_api",
                "custom_api_headers", *WEB_ENGINE_TIMEOUT_KEYS):
        if key in payload:
            val = payload[key]
            if key in bool_keys:
                val = "true" if A.as_bool(val) else "false"
            updates["web"][key] = str(val)
    if updates["web"]:
        try:
            A.update_conf(updates)
        except ValueError as exc:
            # 例如 engine 里带换行：update_conf 会拒绝，返回 400 而不是 500
            return h._error(str(exc), 400)
    A.local_tools.set_web_config(A.web_cfg(A.parse_conf()))
    A.local_tools.clear_search_cache()
    return h._json(A.web_cfg(A.parse_conf()))

DEBUG_LOG_MAX = 2 << 20          # 2MB 轮转（和 panel.log 一致）
_debug_last = {"at": 0.0}


def post_11_debug_log(h, path, payload, A):
    msg = str(payload.get("msg") or "")[:2000]
    try:
        dbg = A.DATA_DIR / "ui-debug.log"
        A.DATA_DIR.mkdir(parents=True, exist_ok=True)
        # 前端报错循环/重试会疯狂刷这个接口：同一秒只记一条，且超过 2MB 就轮转
        now = A.time.time()
        if now - _debug_last["at"] < 1.0:
            return h._json({"ok": True, "throttled": True})
        _debug_last["at"] = now
        try:
            if dbg.exists() and dbg.stat().st_size > DEBUG_LOG_MAX:
                backup = dbg.with_suffix(".log.1")
                if backup.exists():
                    backup.unlink()
                dbg.rename(backup)
        except OSError:
            pass
        with dbg.open("a", encoding="utf-8") as fh:
            fh.write(A.time.strftime("%H:%M:%S ") + msg + "\n")
    except OSError:
        pass
    return h._json({"ok": True})


def post_14_tools_config(h, path, payload, A):
    try:
        out = A.apply_tool_config(payload)
        if isinstance(out, dict):
            try:
                out["sandbox"] = A.sandbox.status()
            except Exception:  # noqa: BLE001
                pass
        return h._json(out)
    except ValueError as exc:
        return h._error(str(exc), 400)


def post_14b_sandbox_config(h, path, payload, A):
    if not isinstance(payload, dict) or "level" not in payload:
        return h._error("需要 {level: off|L1|L2|L3}", 400)
    try:
        return h._json(A.sandbox.set_requested_level(payload.get("level")))
    except ValueError as exc:
        return h._error(str(exc), 400)
    except Exception as exc:  # noqa: BLE001
        return h._error(f"沙箱状态探测失败：{exc}", 500)


def post_14c_sandbox_accept(h, path, payload, A):
    try:
        return h._json(A.sandbox.accept_downgrade())
    except Exception as exc:  # noqa: BLE001
        return h._error(f"沙箱风险确认失败：{exc}", 500)


def post_16_recommend(h, path, payload, A):
    try:
        return h._json(A.recommend_card(payload))
    except ValueError as exc:
        return h._error(str(exc), 400)


def post_17_trust(h, path, payload, A):
    try:
        return h._json(A.set_trust(payload))
    except ValueError as exc:
        return h._error(str(exc), 400)


def _tune_busy(A) -> bool:
    """精调进行中？测试里的假 A 可能没有 TUNER，取不到就直接问真实单例。"""
    tuner = getattr(A, "TUNER", None)
    if tuner is None:
        try:
            from core.tuner import TUNER as tuner
        except Exception:  # noqa: BLE001
            return False
    try:
        return bool(tuner and tuner.snapshot().get("running"))
    except Exception:  # noqa: BLE001
        return False


def post_18_recommend_apply(h, path, payload, A):
    if _tune_busy(A):
        return h._error("自动精调进行中，完成后再写入推荐", 409)
    try:
        result = A.apply_recommend(payload)
    except ValueError as exc:
        return h._error(str(exc), 400)
    if isinstance(result, dict) and result.get("need_confirm"):
        return h._json(result, 409)
    return h._json(result)


def post_18b_tune_start(h, path, payload, A):
    try:
        result = A.tune_start(str((payload or {}).get("model") or ""), payload or {})
    except A.TuneBusy as exc:
        return h._error(str(exc), 409)
    except A.TuneError as exc:
        return h._error(str(exc), 400)
    return h._json(result, 202)


def post_18c_tune_cancel(h, path, payload, A):
    return h._json(A.tune_cancel())


def post_18d_tune_revert(h, path, payload, A):
    try:
        result = A.tune_revert(str((payload or {}).get("model") or ""))
    except ValueError as exc:
        return h._error(str(exc), 400)
    if isinstance(result, dict) and result.get("need_confirm"):
        return h._json(result, 409)
    return h._json(result)


def post_19_apply(h, path, payload, A):
    return h._apply(payload)


def post_20_restart(h, path, payload, A):
    if _tune_busy(A):
        return h._error("自动精调进行中，完成后再重启", 409)
    if A.JOB.snapshot()["running"]:
        return h._error("已有操作在进行中", 409)
    values = A.parse_conf()
    pool = A.pool_cfg(values)
    if pool["enabled"]:
        # 常驻模式：重启全部实例，8080 不参与
        steps: list[list[str]] = []
        for role in pool["models"]:
            try:
                steps.append(A.pool_instance_cmd(role, "stop"))
                steps.append(A.pool_instance_cmd(role, "start"))
            except ValueError:
                continue
        if not steps:
            return h._error("常驻集合是空的，先在控制台勾选要常驻的模型", 400)
        if not A.JOB.start("pool-restart", steps=steps):
            return h._error("启动任务失败", 409)
        message = ("正在重启全部常驻实例（" + str(len(pool["models"])) +
                   " 个，逐个停再起）；8080 单实例不受影响。")
        return h._json({"ok": True, "pool": True,
                           "message": message, "job": A.JOB.snapshot()}, 202)
    # 单实例重启用 [models] active 起服务；激活卡是空槽（如被清空的 base）时先落到第一张
    # 有模型的卡，一张都没有就明确报错，别让启动脚本去读一个空配置（2026-12-13）
    models_now = A.build_models(values)
    active = str(A.cfg_get(values, "models", "active", "") or "").lower()
    if not A.card_available(models_now.get(active)):
        nxt = A.first_available_role(values, models_now)
        if not nxt:
            return h._error("没有可用的模型卡（全是空槽或文件不存在），先配置一张模型卡", 409)
        A.conf_set_active(nxt)
    if not A.JOB.start("restart", []):
        return h._error("已有操作在进行中，重启任务未启动", 409)
    return h._json({"ok": True, "job": A.JOB.snapshot()}, 202)


def post_21_stop(h, path, payload, A):
    if _tune_busy(A):
        return h._error("自动精调进行中，完成后再停止", 409)
    values = A.parse_conf()
    pool = A.pool_cfg(values)
    if pool["enabled"]:
        # 常驻模式：停掉全部在跑的实例，集合本身保持不变
        ports = A.pool_port_map(values)
        stopped, failed = [], []
        for role in pool["models"]:
            port = ports.get(role)
            if not port or not A.health(port):
                continue
            if A.stop_pool_instance(port):
                stopped.append(f"{role}:{port}")
            else:
                failed.append(f"{role}:{port}")
        text = ("已停止 " + str(len(stopped)) + " 个实例：" + "、".join(stopped)) \
            if stopped else "没有在运行的常驻实例"
        if failed:
            text += "；失败：" + "、".join(failed)
        return h._json({"ok": not failed, "output": text,
                           "stopped": stopped, "failed": failed,
                           "message": text})
    command = A.control_cmd("stop")
    try:
        done = A.subprocess.run(command, capture_output=True, timeout=90,
                              creationflags=A.CREATE_NO_WINDOW)
        text = (A.decode_bytes(done.stdout) + A.decode_bytes(done.stderr)).strip()
        return h._json({"ok": done.returncode == 0, "output": text,
                           "code": done.returncode})
    except Exception as exc:  # noqa: BLE001
        return h._json({"ok": False, "output": str(exc), "code": 1})


def post_22_test(h, path, payload, A):
    return h._test(payload)


def post_23_keepalive(h, path, payload, A):
    return h._keepalive(payload)


def _stop_all_servers(A) -> dict:
    """停掉常驻集合或单实例；返回 stopped/failed（不发响应，供收尾流程复用）。"""
    values = A.parse_conf()
    pool = A.pool_cfg(values)
    if pool["enabled"]:
        ports = A.pool_port_map(values)
        stopped, failed = [], []
        for role in pool["models"]:
            port = ports.get(role)
            if not port or not A.health(port):
                continue
            if A.stop_pool_instance(port):
                stopped.append(f"{role}:{port}")
            else:
                failed.append(f"{role}:{port}")
        return {"stopped": stopped, "failed": failed}
    try:
        done = A.subprocess.run(A.control_cmd("stop"), capture_output=True, timeout=90,
                                creationflags=A.CREATE_NO_WINDOW)
        return {"stopped": [], "failed": [] if done.returncode == 0 else ["single"]}
    except Exception:  # noqa: BLE001
        return {"stopped": [], "failed": ["single"]}


def post_25_exit(h, path, payload, A):
    """外壳关窗时用：停模型 → 关保活（记下原状态）→ 退出面板。

    先把响应发回去，收尾放到后台线程：停常驻实例可能要几十秒，
    不能让 WinForms 在 FormClosing 里干等。
    """
    restore = bool(payload.get("restore_keepalive", True))
    try:
        # 只读缓存：关窗要立刻返回，不能在这里同步等 PowerShell（审计 P2-7）
        was_on = bool(A.keepalive_cached().get("enabled"))
    except Exception:  # noqa: BLE001
        was_on = False

    def work() -> None:
        try:
            A.mark_exit_keepalive(was_on and restore)
        except Exception:  # noqa: BLE001
            pass
        try:
            if was_on and restore:
                A.set_keepalive(False)
        except Exception:  # noqa: BLE001
            pass
        try:
            _stop_all_servers(A)
        except Exception:  # noqa: BLE001
            pass
        A.shutdown()

    A.threading.Thread(target=work, daemon=True).start()
    return h._json({"ok": True, "keepaliveWasOn": was_on, "restore": restore})


def post_24_quit(h, path, payload, A):
    h._json({"ok": True})
    A.threading.Timer(0.3, A.shutdown).start()
    return


def post_fs_mkdir(h, path, payload, A):
    try:
        return h._json(A.fs_mkdir(str(payload.get("path") or "")))
    except (ValueError, OSError) as exc:
        return h._error(str(exc), 400)


def post_fs_move(h, path, payload, A):
    try:
        return h._json(A.fs_move(str(payload.get("src") or ""), str(payload.get("dst") or "")))
    except (ValueError, OSError) as exc:
        return h._error(str(exc), 400)


def post_pick_file(h, path, payload, A):
    """W9：打开服务端原生文件选择框，只返回选中的一个路径。

    `kind` 限 model / mtp / engram / mmproj / server；`start_dir` 只是初始目录，
    不反回目录列表。取消返回 HTTP 200 + `{ok:false, canceled:true}`，不是错误。
    """
    if not isinstance(payload, dict):
        return h._error("请求体必须是 JSON 对象", 400)
    kind = str(payload.get("kind") or "").strip().lower()
    if kind not in A.PICK_FILE_KINDS:
        return h._error("未知文件类型：" + (kind or "（空）"), 400)
    start_dir = str(payload.get("start_dir") or "").strip()
    title = str(payload.get("title") or "").strip()[:80]
    try:
        result = A.pick_file(kind, start_dir=start_dir, title=title)
    except Exception as exc:  # noqa: BLE001 - 对话框异常不能变成 500 堆栈
        return h._error("文件选择框启动失败：" + str(exc), 500)
    if result.get("canceled"):
        return h._json({"ok": False, "canceled": True})
    if not result.get("ok"):
        return h._error(str(result.get("error") or "无法打开文件选择框，请手填路径"), 400)
    chosen = Path(str(result.get("path") or ""))
    if not chosen.is_file():
        return h._error("选择的文件不存在：" + str(chosen), 400)
    if kind == "server":
        checked = A.validate_server_exe(str(chosen))
        if not checked.get("ok"):
            return h._error(str(checked.get("error") or "可执行文件无效"), 400)
        return h._json({"ok": True, "path": str(chosen)})
    if chosen.suffix.lower() != ".gguf":
        return h._error("只能选择 .gguf 文件", 400)
    return h._json({"ok": True, "path": str(chosen)})


def post_llama_server_exe(h, path, payload, A):
    """写 [llama] server_exe；空串 = 自动探测。只校验+写配置，不执行文件、不重启服务。

    校验规则见 `core.llama_bin.validate_server_exe`（S-03）；版本探测由前端在保存后
    显式调用 `POST /api/llama/probe`，这里返回 `probe=False` 的信息（不含版本）。
    """
    if not isinstance(payload, dict):
        return h._error("请求体必须是 JSON 对象", 400)
    if "path" not in payload:
        return h._error("缺少 path", 400)
    raw = str(payload.get("path") or "").strip()
    store = ""
    if raw:
        checked = A.validate_server_exe(raw)
        if not checked.get("ok"):
            return h._error(str(checked.get("error") or "可执行文件无效"), 400)
        store = str(checked.get("raw") or raw)
    old = str(A.cfg_get(A.parse_conf(), "llama", "server_exe", "") or "").strip()
    old_clean = normalize_raw(old)
    changed = old_clean != store
    if changed:
        A.backup_conf()
        try:
            A.update_conf({"llama": {"server_exe": store}})
        except ValueError as exc:
            return h._error(str(exc), 400)
        A.log(f"llama server_exe changed: {store or '(auto)'}")
    return h._json({"ok": True, "changed": changed, **A.llama_info(probe=False)})


def post_llama_probe(h, path, payload, A):
    """显式探测 `[llama] server_exe` 的版本（会执行一次 `--version`）。

    独立成 POST 接口后，`GET /api/llama` 不再有执行副作用；只有这里（或 CLI/测试
    显式调用 `probe_version`）会真正运行配置的可执行文件。探测前仍走
    `validate_server_exe`（常规文件 + `llama-server*` basename + 平台后缀）。
    """
    return h._json(A.llama_info(probe=True))


def post_15c_tools_confirm_decide(h, path, payload, A):
    return h._json(A.approval.decide(str(payload.get("ticket") or ""),
                                     bool(payload.get("allow")),
                                     bool(payload.get("remember"))))


def post_15d_tools_confirm_grant(h, path, payload, A):
    out = A.approval.grant(str(payload.get("conv") or ""), str(payload.get("name") or ""))
    return h._json(out, 200 if out.get("ok") else 400)


def post_15e_tools_confirm_revoke(h, path, payload, A):
    out = A.approval.revoke(str(payload.get("conv") or ""), str(payload.get("name") or ""))
    return h._json(out, 200 if out.get("ok") else 400)


ROUTES = {
    "/api/fs/mkdir": post_fs_mkdir,
    "/api/fs/move": post_fs_move,
    "/api/sessions": post_1_sessions,
    "/api/reveal": post_2_reveal,
    "/api/pick-file": post_pick_file,
    "/api/llama/server-exe": post_llama_server_exe,
    "/api/llama/probe": post_llama_probe,
    "/api/chat/config": post_9_chat_config,
    "/api/web/config": post_10_web_config,
    "/api/debug/log": post_11_debug_log,
    "/api/tools/config": post_14_tools_config,
    "/api/sandbox": post_14b_sandbox_config,
    "/api/sandbox/accept": post_14c_sandbox_accept,
    # 审批判定/签票只在服务端 agent 执行面（ctl/executor → approval.check/request）里发生；
    # 旧 HTTP 入口 /api/tools/check、/api/tools/confirm/request 无生产调用，按 B-22 删除。
    # 浏览器只保留 决定/始终允许/撤销 三个端点（decide/grant/revoke）。
    "/api/tools/confirm/decide": post_15c_tools_confirm_decide,
    "/api/tools/confirm/grant": post_15d_tools_confirm_grant,
    "/api/tools/confirm/revoke": post_15e_tools_confirm_revoke,
    "/api/recommend": post_16_recommend,
    "/api/trust": post_17_trust,
    "/api/recommend/apply": post_18_recommend_apply,
    "/api/tune/start": post_18b_tune_start,
    "/api/tune/cancel": post_18c_tune_cancel,
    "/api/tune/revert": post_18d_tune_revert,
    "/api/apply": post_19_apply,
    "/api/restart": post_20_restart,
    "/api/stop": post_21_stop,
    "/api/test": post_22_test,
    "/api/keepalive": post_23_keepalive,
    "/api/quit": post_24_quit,
    "/api/exit": post_25_exit,
}
