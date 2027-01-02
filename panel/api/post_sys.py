"""系统/工程类接口：启动、会话、池外配置、工具、信任、保活、退出。"""
from __future__ import annotations

from pathlib import Path

from core import asks, authguard, l1auth, resource_runtime
from .post_config_migrate import _migration_path, _migration_suggested
from .post_session_authority import post_session_perm, post_workspaces
from .post_sys_files import (
    _inside_any,
    _resolved,
    _reveal_roots,
    post_2_reveal,
    post_fs_mkdir,
    post_fs_move,
    post_llama_probe,
    post_llama_server_exe,
    post_pick_file,
)

def post_1_sessions(h, path, payload, A):
    if not isinstance(payload, dict) or not isinstance(payload.get("workspaces"), list):
        return h._error("会话数据格式不对：需要 {workspaces: [...]}", 400)
    from core import panelsess
    if payload.get("uiOnly"):
        # 浏览器只写 UI 状态：消息/摘要/裁剪点必须用服务端已有值，客户端不能覆盖。
        payload = panelsess.merge_ui_state(payload)
    else:
        # 完整保存同样收口权限/工作区：权限夹到卡上限，根外目录与 rootWorkspace 改动忽略。
        payload = panelsess.sanitize_sessions_payload(payload)
    # 多窗口 CAS（审计 S3/P2-2）：整包写必须带 baseUpdatedAt。不传就退化成
    # last-writer-wins，B 窗口的旧快照会把 A 窗口刚建的会话从索引里挤掉。
    # 缺失 → 428（客户端需要先重新加载再写），而不是静默覆盖。
    if payload.get("baseUpdatedAt") is None:
        return h._json({"error": "保存请求缺少 baseUpdatedAt（多窗口保护必须带）",
                        "missing_base": True, "data": A.load_sessions()}, 428)
    from core import panelsess as _panelsess

    try:
        size = A.save_sessions(payload)
    except _panelsess.SessionCorrupt as exc:
        # 消息文件损坏：load_sessions 已备份 `.corrupt-*` 并返回空会话；写路径拒绝覆盖。
        return h._json({"error": "会话消息文件已损坏（已备份，拒绝覆盖）：" + str(exc),
                        "corrupt": True, "data": A.load_sessions()}, 409)
    except A.SessionConflict:
        return h._json({"error": "另一个窗口已经更新过会话，请重新加载",
                        "conflict": True, "data": A.load_sessions()}, 409)
    return h._json({"ok": True, "bytes": size, "file": str(A.SESS_FILE)})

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
        if not isinstance(payload, dict):
            raise ValueError("请求体必须是 JSON 对象")
        if not payload:
            out = A.apply_tool_config(payload)
        else:
            resource_updates, rest = resource_runtime.split_resource_config_payload(payload)
            out = A.apply_tool_config(rest) if rest else {"ok": True}
            if resource_updates:
                if callable(getattr(A, "backup_conf", None)):
                    A.backup_conf()
                A.update_conf({"tools": resource_updates})
                resource_runtime.reload_config_meta()
                if isinstance(out, dict):
                    out["resource_config"] = {"saved": sorted(resource_updates)}
        if isinstance(out, dict):
            try:
                out["sandbox"] = A.sandbox.status()
            except Exception:  # noqa: BLE001
                pass
        return h._json(out)
    except ValueError as exc:
        return h._error(str(exc), 400)


def _l1_token_error(exc: BaseException) -> str:
    return f"无法为 L1 自动生成访问口令：{exc}；请检查配置写入权限，或改用 L2/L3"


def _cookie_extra(token: str):
    return [("Set-Cookie", authguard.cookie_header(token))] if token else None


def post_14b_sandbox_config(h, path, payload, A):
    if not isinstance(payload, dict) or "level" not in payload:
        return h._error("需要 {level: off|L1|L2|L3}", 400)
    # 切到 L1 前先生成口令并写盘：失败就不改级别，避免出现「L1 生效却无口令」。
    try:
        l1auth.ensure_for_level(payload.get("level"))
    except (authguard.TokenError, l1auth.L1AuthError) as exc:
        return h._error(_l1_token_error(exc), 400)
    try:
        out = A.sandbox.set_requested_level(payload.get("level"))
    except ValueError as exc:
        return h._error(str(exc), 400)
    except Exception as exc:  # noqa: BLE001
        return h._error(f"沙箱状态探测失败：{exc}", 500)
    # 同一响应给当前浏览器种 cookie：切到 L1 后无需手动登录。
    return h._json(out, extra=_cookie_extra(authguard.panel_token()))


def post_14c_sandbox_accept(h, path, payload, A):
    try:
        out = A.sandbox.accept_downgrade()
    except Exception as exc:  # noqa: BLE001
        return h._error(f"沙箱风险确认失败：{exc}", 500)
    # 确认降级后实际级别可能变成 L1（保留网络）：此时自动生成口令并种 cookie。
    try:
        token = l1auth.ensure_for_current()
    except (authguard.TokenError, l1auth.L1AuthError) as exc:
        return h._error(_l1_token_error(exc), 400)
    return h._json(out, extra=_cookie_extra(token))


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


def post_17b_trust_preview(h, path, payload, A):
    try:
        return h._json(A.preview_tool_surface(payload))
    except ValueError as exc:
        return h._error(str(exc), 400)


def post_17c_config_migrate(h, path, payload, A):
    """模型卡 schema 迁移：默认只返回预检计划，带 apply=true 才备份核验后写入。"""
    from core import config_schema, config_migration

    data = payload if isinstance(payload, dict) else {}
    apply = bool(data.get("apply"))
    backup_info = {
        "required": False, "performed": False,
        "directory": _migration_path(A, "BACKUP_DIR"),
        "path": "", "verified": None,
        "rollback": "把备份文件复制回配置文件并重新加载/重启面板；迁移只改卡段字段，不改其它配置段。",
    }
    capture = {"path": "", "verified": None, "backup_ok": False}
    try:
        values = A.parse_conf()
        if not isinstance(values, dict):
            values = {}
        roles_raw = A.all_roles(values)
        roles = list(roles_raw.keys()) if isinstance(roles_raw, dict) else list(roles_raw or [])
        suggested = _migration_suggested(A, values, roles)
        records, external_known, external_error = config_migration.default_records()
        pre = config_migration.preflight(
            values, roles, suggested_tiers=suggested, records=records,
            external_known=external_known, external_error=external_error)
        plan = pre["plan"]
        backup_info["required"] = bool(plan)
        base = {
            "ok": True, "changed": False, "sections": sorted(plan), "plan": plan,
            "notes": pre["notes"], "cards": pre["cards"], "tools": pre["tools"],
            "warnings": pre["warnings"], "backup": backup_info,
        }
        if not plan or not apply:
            if not plan:
                backup_info["required"] = False
                if apply:
                    base["verification"] = {"performed": False, "ok": True, "errors": []}
            return h._json(base)

        snapshot = config_schema.snapshot_values(values)
        original_bytes = None
        conf_path = _migration_path(A, "CONF")
        if conf_path:
            try:
                original_bytes = Path(conf_path).read_bytes()
            except OSError:
                original_bytes = None

        def backup_fn():
            try:
                result = A.backup_conf()
            except Exception as exc:  # noqa: BLE001 - 备份失败不得写回
                raise config_migration.MigrationError(
                    "备份失败：%s" % exc, "backup_failed") from exc
            if result is not None:
                capture["path"] = str(result)
            capture["backup_ok"] = True
            return result

        def backup_check(result):
            candidate = str(result or capture["path"] or "")
            if not candidate:
                # 注入的备份回调没返回路径：无法核验文件内容，只标记未核验
                capture["verified"] = None
                return
            ok, error = config_migration.verify_backup_file(candidate, original_bytes)
            capture["verified"] = bool(ok)
            if not ok:
                raise config_migration.MigrationError(
                    "备份核验失败：" + error, "backup_failed")

        def verify_fn(plan_after):
            after = A.parse_conf()
            return config_migration.verify_after(
                snapshot, after, plan_after, roles, suggested_tiers=suggested)

        result = config_schema.migrate_cards(
            snapshot, roles, update_fn=A.update_conf, backup_fn=backup_fn,
            backup_check_fn=backup_check, verify_fn=verify_fn,
            suggested_tiers=suggested)
        backup_info["performed"] = bool(capture["backup_ok"])
        backup_info["required"] = bool(result.get("changed"))
        backup_info["path"] = capture["path"]
        backup_info["verified"] = capture["verified"]
        verification = result.get("verification") or {
            "performed": False, "ok": True, "errors": []}
        return h._json({
            **base, **result, "ok": True,
            "sections": result.get("sections", sorted(plan)),
            "plan": plan, "cards": pre["cards"], "tools": pre["tools"],
            "warnings": pre["warnings"], "notes": result.get("notes", pre["notes"]),
            "backup": backup_info, "verification": verification,
        })
    except Exception as exc:  # noqa: BLE001 - 迁移失败返回可读错误，不写半截配置
        code = str(getattr(exc, "code", "") or "migration_failed")
        backup_info["path"] = capture["path"]
        backup_info["verified"] = capture["verified"]
        backup_info["performed"] = bool(capture["backup_ok"])
        backup_info["error"] = str(exc)
        if code == "backup_failed":
            backup_info["performed"] = False
        return h._json({
            "ok": False, "changed": False,
            "error": "配置迁移失败：%s" % exc, "code": code,
            "backup": backup_info,
        }, 400)


def _tune_busy(A) -> bool:
    """精调进行中？测试里的假 A 可能没有 TUNER，取不到就直接问真实单例。

    只认快照字典里真正的 `running is True`：单测里用 `mock.Mock()` 当假 A 时，
    `getattr(A, "TUNER")` / `snapshot()` 会自动生成真值 Mock，不能把它当精调在跑。
    """
    tuner = getattr(A, "TUNER", None)
    if tuner is None:
        try:
            from core.tuner import TUNER as tuner
        except Exception:  # noqa: BLE001
            return False
    try:
        snapshot = tuner.snapshot()
    except Exception:  # noqa: BLE001
        return False
    return isinstance(snapshot, dict) and snapshot.get("running") is True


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
                resource_runtime.release_model_load(role)
                continue
            if A.stop_pool_instance(port):
                stopped.append(f"{role}:{port}")
                resource_runtime.release_model_load(role)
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
        if done.returncode == 0:
            resource_runtime.release_model_load()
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
                resource_runtime.release_model_load(role)
                continue
            if A.stop_pool_instance(port):
                stopped.append(f"{role}:{port}")
                resource_runtime.release_model_load(role)
            else:
                failed.append(f"{role}:{port}")
        return {"stopped": stopped, "failed": failed}
    try:
        done = A.subprocess.run(A.control_cmd("stop"), capture_output=True, timeout=90,
                                creationflags=A.CREATE_NO_WINDOW)
        if done.returncode == 0:
            resource_runtime.release_model_load()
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


def post_15f_tools_ask_answer(h, path, payload, A):
    """回答一次 ask_user 的澄清问题；票据一次性、只认 ticket + answer/cancel。"""
    if not isinstance(payload, dict):
        return h._error("请求体必须是 JSON 对象", 400)
    out = asks.answer(str(payload.get("ticket") or ""),
                      str(payload.get("answer") or ""),
                      cancel=bool(payload.get("cancel")))
    return h._json(out, 200 if out.get("ok") else 400)


ROUTES = {
    "/api/fs/mkdir": post_fs_mkdir,
    "/api/fs/move": post_fs_move,
    "/api/sessions": post_1_sessions,
    "/api/session/perm": post_session_perm,
    "/api/workspaces": post_workspaces,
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
    "/api/tools/ask/answer": post_15f_tools_ask_answer,
    "/api/recommend": post_16_recommend,
    "/api/trust": post_17_trust,
    "/api/trust/preview": post_17b_trust_preview,
    "/api/config/migrate": post_17c_config_migrate,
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
