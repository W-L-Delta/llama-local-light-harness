#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TLH 外部更新助手：读取更新计划 JSON，验证路径后在 TLH 退出后替换文件。

默认只校验（dry-run），加 ``--apply`` 才执行：
1. 再次校验计划、active 指向组件版本目录、源文件哈希与目标都在安装根内；
2. 把将被覆盖的目标文件备份到计划里的 backupDir，并写 journal.json；
3. 用临时文件 + os.replace 原子替换每个目标，替换后复核哈希；
4. 运行计划里的健康检查 argv（shell=False）；没有健康检查时不宣称健康；
5. 任一步失败：恢复备份文件（新建的目标删除），并尝试把组件状态回滚到 previous；
6. 成功且计划带重启命令时，由操作者退出 TLH 后由本助手启动新版本。

安全边界：助手不结束、不等待进程，不杀正在运行的程序；Windows 上运行中的 exe/DLL
被占用时替换会失败并回滚。所有路径来自计划但经过这里二次校验，命令只以 argv 执行。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

PANEL_DIR = Path(__file__).resolve().parent.parent / "panel"
if str(PANEL_DIR) not in sys.path:
    sys.path.insert(0, str(PANEL_DIR))

from core.component_model import safe_relative_path  # noqa: E402
from core.component_errors import ComponentError  # noqa: E402
from core.update_assistant_apply import (  # noqa: E402
    blocked_restart_outcome, publish_result, restart_blocked_by_model_load,
    update_lock, wait_for_exit,
)
from core.update_assistant_plan import (  # noqa: E402
    UpdateAssistantError, protected_relative_reason, sha256_file, validate_plan,
)

MAX_PLAN_BYTES = 32 * 1024 * 1024
STATE_ROLLBACK_CODE = (
    "import sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from core.components import ComponentManager\n"
    "options = {'root': sys.argv[2]}\n"
    "if len(sys.argv) > 4 and sys.argv[4]:\n"
    "    options['tlh_version'] = sys.argv[4]\n"
    "result = ComponentManager(**options).rollback(sys.argv[3])\n"
    "print(result.version)\n"
)


class ApplyError(RuntimeError):
    """应用/回滚过程中的受控错误。"""


def _bound_error(message: str) -> UpdateAssistantError:
    exc = UpdateAssistantError(message)
    exc.code = "install_root_mismatch"
    return exc


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _read_journal(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ApplyError(f"无法读取 journal：{exc}") from exc
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        raise ApplyError("journal 形状不受支持")
    if not isinstance(data.get("files"), list):
        raise ApplyError("journal 缺少 files 列表")
    return data


def _journal_target(info: dict, rel: str) -> Path:
    normalized = safe_relative_path(rel)
    if normalized is None or normalized != rel:
        raise ApplyError(f"journal 里的路径不安全：{rel!r}")
    if protected_relative_reason(normalized):
        raise ApplyError(f"journal 指向受保护路径，拒绝恢复：{normalized}")
    target = info["installRoot"].joinpath(*normalized.split("/")).resolve(strict=False)
    if target == info["installRoot"] or not target.is_relative_to(info["installRoot"]):
        raise ApplyError(f"journal 目标逃逸出安装根：{normalized}")
    if target.is_relative_to(info["componentsRoot"]):
        raise ApplyError(f"journal 目标落在组件目录内：{normalized}")
    return target


def _restore_from_journal(info: dict, journal: dict) -> dict:
    restored = 0
    errors: list[str] = []
    backup_root = info["backupDir"]
    for item in journal.get("files", []):
        rel = item.get("relativePath") if isinstance(item, dict) else None
        try:
            if not isinstance(rel, str):
                raise ApplyError("journal 条目缺少 relativePath")
            target = _journal_target(info, rel)
            if item.get("existed"):
                backup_rel = item.get("backup")
                normalized = safe_relative_path(backup_rel) if isinstance(backup_rel, str) else None
                if normalized is None or normalized != backup_rel:
                    raise ApplyError(f"journal 备份路径不安全：{backup_rel!r}")
                backup_path = backup_root.joinpath(*normalized.split("/")).resolve(strict=False)
                if not backup_path.is_relative_to(backup_root) or not backup_path.is_file():
                    raise ApplyError(f"备份文件缺失：{backup_rel}")
                expected = item.get("originalSha256")
                if isinstance(expected, str) and expected and sha256_file(backup_path) != expected:
                    raise ApplyError(f"备份文件哈希不匹配：{backup_rel}")
                if target.is_symlink():
                    raise ApplyError(f"目标已是符号链接，拒绝恢复：{rel}")
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_name(f".{target.name}.tlh-restore-{uuid.uuid4().hex[:8]}.tmp")
                try:
                    shutil.copy2(backup_path, tmp)
                    if isinstance(expected, str) and expected and sha256_file(tmp) != expected:
                        raise ApplyError(f"恢复文件哈希校验失败：{rel}")
                    os.replace(tmp, target)
                finally:
                    if tmp.exists():
                        try:
                            tmp.unlink()
                        except OSError:
                            pass
            else:
                if target.is_symlink():
                    raise ApplyError(f"目标已是符号链接，拒绝删除：{rel}")
                if target.exists():
                    if not target.is_file():
                        raise ApplyError(f"目标不是普通文件，拒绝删除：{rel}")
                    target.unlink()
            restored += 1
        except Exception as exc:  # noqa: BLE001 - 单个条目失败继续恢复其余条目
            errors.append(f"{rel}: {type(exc).__name__}: {exc}")
    return {"filesRestored": restored, "errors": errors}


def _rollback_component_state(info: dict) -> dict:
    if not info.get("rollbackComponent"):
        return {"ok": False, "skipped": True, "message": "计划禁用组件状态回滚"}
    state_path = info["componentsRoot"] / "state.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": f"无法读取组件状态：{exc}"}
    components = state.get("components") if isinstance(state, dict) else None
    comp = components.get(info["component"]) if isinstance(components, dict) else None
    active = comp.get("active") if isinstance(comp, dict) else None
    target = {"version": info["toVersion"], "variant": info["variant"]}
    previous = info.get("previous")
    if previous is not None and active == previous:
        return {"ok": True, "skipped": True, "message": "组件 active 已经是 previous，无需再次回滚"}
    if active != target:
        return {"ok": False, "error": f"组件 active 既不是计划目标也不是 previous，拒绝自动回滚：{active}"}
    panel_dir = info["installRoot"] / "panel"
    command = [
        sys.executable, "-c", STATE_ROLLBACK_CODE,
        str(panel_dir), str(info["componentsRoot"]), info["component"],
        str(info.get("fromVersion") or ""),
    ]
    try:
        proc = subprocess.run(
            command, cwd=str(info["installRoot"]), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=60, shell=False, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-500:]
        return {"ok": False, "error": detail or f"状态回滚子进程退出码 {proc.returncode}"}
    return {"ok": True, "version": (proc.stdout or "").strip()}


def _run_health(info: dict) -> dict:
    health = info["healthCheck"]
    command = list(health["command"])
    timeout = float(health["timeoutSeconds"])
    try:
        proc = subprocess.run(
            command, cwd=str(health["cwd"]), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=timeout, shell=False, check=False)
    except subprocess.TimeoutExpired:
        return {"checked": True, "healthy": False,
                "error": f"健康检查超时（{timeout:g} 秒）"}
    except OSError as exc:
        return {"checked": True, "healthy": False,
                "error": f"无法启动健康检查：{type(exc).__name__}: {exc}"}
    out = {
        "checked": True,
        "healthy": proc.returncode == 0,
        "exitCode": proc.returncode,
        "stdout": (proc.stdout or "")[-1000:],
        "stderr": (proc.stderr or "")[-1000:],
    }
    if proc.returncode != 0:
        out["error"] = f"健康检查退出码 {proc.returncode}"
    return out


def _start_restart(info: dict) -> int:
    restart = info["restart"]
    kwargs = {
        "cwd": str(restart["cwd"]),
        "shell": False,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(restart["command"], **kwargs)
    return int(proc.pid)


def _restart_outcome(info: dict, *, enabled: bool) -> dict:
    """重启单独报告：文件/健康已成功时不因启动器失败回滚，也不伪报已重启。"""
    configured = info.get("restart") is not None
    if not configured:
        return {
            "configured": False, "attempted": False, "started": False,
            "status": "manual_required", "manualRequired": True, "pid": None,
            "error": "", "message": "未配置重启命令；面板已更新，请手动启动 TLH",
        }
    if not enabled:
        return {
            "configured": True, "attempted": False, "started": False,
            "status": "skipped", "manualRequired": True, "pid": None,
            "error": "", "message": "本次跳过重启；面板已更新，请手动启动 TLH",
        }
    check = restart_blocked_by_model_load()
    if check.get("blocked"):
        return blocked_restart_outcome(check)
    model_warning = str(check.get("error") or "")
    try:
        pid = _start_restart(info)
    except Exception as exc:  # noqa: BLE001 - 启动器失败只报告，不回滚已通过健康检查的更新
        return {
            "configured": True, "attempted": True, "started": False,
            "status": "failed", "manualRequired": True, "pid": None,
            "error": f"{type(exc).__name__}: {exc}",
            "message": "自动重启失败；面板已更新，请手动启动 TLH",
            "modelLoadWarning": model_warning,
        }
    return {
        "configured": True, "attempted": True, "started": True,
        "status": "started", "manualRequired": False, "pid": pid,
        "error": "", "message": "", "modelLoadWarning": model_warning,
    }


def _failure_result(info: dict, reason: str, journal_path: Path,
                    files_applied: int, started_journal: bool,
                    health: dict | None = None) -> dict:
    rollback = {
        "filesRestored": 0, "errors": [], "componentState": None,
    }
    if started_journal and journal_path.is_file():
        try:
            journal = _read_journal(journal_path)
            restored = _restore_from_journal(info, journal)
            rollback["filesRestored"] = restored["filesRestored"]
            rollback["errors"] = list(restored["errors"])
            rollback["restored"] = not restored["errors"]
            if not restored["errors"]:
                journal["rolledBack"] = True
                journal["rolledBackAt"] = _now()
                try:
                    _write_json_atomic(journal_path, journal)
                except OSError as exc:
                    rollback["errors"].append(f"标记 journal 失败：{exc}")
        except Exception as exc:  # noqa: BLE001
            rollback["errors"].append(f"{type(exc).__name__}: {exc}")
    rollback["componentState"] = _rollback_component_state(info)
    return {
        "ok": False, "component": info["component"], "toVersion": info["toVersion"],
        "variant": info["variant"], "filesApplied": files_applied,
        "health": dict(health) if isinstance(health, dict)
        else {"checked": False, "healthy": None},
        "error": reason, "rollback": rollback, "restarted": False, "pid": None,
        "applied": False, "needsManualStart": False,
        "restart": {
            "configured": info.get("restart") is not None, "attempted": False,
            "started": False, "status": "not_attempted", "manualRequired": False,
            "pid": None, "error": "", "message": "",
        },
    }


def _apply_plan_locked(info: dict, *, restart: bool = True) -> dict:
    result = {
        "ok": False, "component": info["component"], "toVersion": info["toVersion"],
        "variant": info["variant"], "filesApplied": 0,
        "health": {"checked": False, "healthy": None},
        "restarted": False, "pid": None,
    }
    if info["mode"] == "state-only":
        result["note"] = "state-only：link-only 没有待替换文件，只做健康检查/重启与状态校验"
    backup_dir = info["backupDir"]
    journal_path = backup_dir / "journal.json"
    if info["files"]:
        if journal_path.exists():
            result["error"] = "备份目录已有执行记录，拒绝重复应用；请先核对或运行 --rollback"
            return result
        if backup_dir.exists() and any(backup_dir.iterdir()):
            result["error"] = f"备份目录非空，拒绝覆盖：{backup_dir}"
            return result
    started_journal = False
    try:
        if info["files"]:
            if backup_dir.is_symlink():
                raise ApplyError("备份目录是符号链接，拒绝")
            backup_dir.mkdir(parents=True, exist_ok=True)
            journal = {
                "schemaVersion": 1, "planId": info["planId"],
                "createdAt": _now(), "rolledBack": False, "files": [],
            }
            for entry in info["files"]:
                target = entry["target"]
                existed = target.exists()
                item = {
                    "relativePath": entry["relativePath"], "existed": bool(existed),
                    "backup": None, "sha256": entry["sha256"],
                }
                if existed:
                    if target.is_symlink() or not target.is_file():
                        raise ApplyError(f"目标不是普通文件，无法备份：{entry['relativePath']}")
                    backup_path = backup_dir.joinpath("files", *entry["relativePath"].split("/"))
                    backup_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, backup_path)
                    item["backup"] = "files/" + entry["relativePath"]
                    item["originalSha256"] = sha256_file(backup_path)
                journal["files"].append(item)
            _write_json_atomic(journal_path, journal)
            started_journal = True
            for entry in info["files"]:
                source = entry["source"]
                target = entry["target"]
                if target.is_symlink():
                    raise ApplyError(f"目标变成符号链接，拒绝：{entry['relativePath']}")
                if sha256_file(source) != entry["sha256"]:
                    raise ApplyError(f"应用前源文件哈希变化：{entry['relativePath']}")
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_name(f".{target.name}.tlh-update-{uuid.uuid4().hex[:8]}.tmp")
                try:
                    shutil.copy2(source, tmp)
                    if sha256_file(tmp) != entry["sha256"]:
                        raise ApplyError(f"临时文件哈希校验失败：{entry['relativePath']}")
                    os.replace(tmp, target)
                finally:
                    if tmp.exists():
                        try:
                            tmp.unlink()
                        except OSError:
                            pass
                result["filesApplied"] += 1
            for entry in info["files"]:
                if sha256_file(entry["target"]) != entry["sha256"]:
                    raise ApplyError(f"应用后目标哈希校验失败：{entry['relativePath']}")
        if info["healthCheck"] is not None:
            health = _run_health(info)
            result["health"] = health
            if not health.get("healthy"):
                raise ApplyError(str(health.get("error") or "健康检查未通过"))
        result["ok"] = True
        result["applied"] = True
        result["journal"] = str(journal_path) if info["files"] else None
        outcome = _restart_outcome(info, enabled=restart)
        result["restart"] = outcome
        result["restarted"] = bool(outcome.get("started"))
        result["pid"] = outcome.get("pid")
        result["needsManualStart"] = bool(outcome.get("manualRequired"))
        return result
    except Exception as exc:  # noqa: BLE001
        reason = str(exc) if isinstance(exc, ApplyError) else f"{type(exc).__name__}: {exc}"
        return _failure_result(info, reason, journal_path, result["filesApplied"],
                               started_journal, result["health"])


def _preflight_failure(info: dict, exc: ComponentError) -> dict:
    """校验/锁失败：未修改任何文件，不触发回滚。"""
    return {
        "ok": False, "component": info.get("component"),
        "toVersion": info.get("toVersion"), "variant": info.get("variant"),
        "filesApplied": 0, "health": {"checked": False, "healthy": None},
        "restarted": False, "pid": None,
        "applied": False, "needsManualStart": False,
        "restart": {
            "configured": info.get("restart") is not None, "attempted": False,
            "started": False, "status": "not_attempted", "manualRequired": False,
            "pid": None, "error": "", "message": "",
        },
        "code": str(getattr(exc, "code", "") or "update_error"), "error": str(exc),
    }


def apply_plan(info: dict, *, restart: bool = True) -> dict:
    """持更新锁并重新校验后应用；锁超时/计划过期都不改动任何文件。"""
    try:
        with update_lock(info):
            fresh = validate_plan(info.get("plan") or info)
            return _apply_plan_locked(fresh, restart=restart)
    except ComponentError as exc:
        return _preflight_failure(info, exc)


def _rollback_saved_locked(info: dict) -> dict:
    journal_path = info["backupDir"] / "journal.json"
    if not journal_path.is_file():
        return {"ok": False, "error": f"没有找到执行记录：{journal_path}"}
    try:
        journal = _read_journal(journal_path)
        restored = _restore_from_journal(info, journal)
        state_result = _rollback_component_state(info)
        ok = not restored["errors"] and (state_result.get("ok") or state_result.get("skipped"))
        if not restored["errors"]:
            journal["rolledBack"] = True
            journal["rolledBackAt"] = _now()
            _write_json_atomic(journal_path, journal)
        return {
            "ok": bool(ok), "component": info["component"],
            "filesRestored": restored["filesRestored"], "errors": restored["errors"],
            "componentState": state_result,
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def rollback_saved(info: dict) -> dict:
    """持更新锁并按 journal 恢复文件、回滚组件状态。"""
    try:
        with update_lock(info):
            fresh = validate_plan(info.get("plan") or info, check_sources=False,
                                  check_active=False)
            return _rollback_saved_locked(fresh)
    except ComponentError as exc:
        return {"ok": False, "code": str(getattr(exc, "code", "") or "update_error"),
                "error": str(exc)}


def _load_plan(plan_path_text: str) -> dict:
    path = Path(plan_path_text).resolve(strict=False)
    if not path.is_file():
        raise ApplyError(f"计划文件不存在：{path}")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ApplyError(f"无法读取计划文件：{exc}") from exc
    if size > MAX_PLAN_BYTES:
        raise ApplyError(f"计划文件过大（{size} 字节，上限 {MAX_PLAN_BYTES}）")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ApplyError(f"计划文件不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise ApplyError("计划必须是 JSON 对象")
    return data


def _print_result(result: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if result.get("ok"):
        if result.get("dryRun"):
            print("计划校验通过（dry-run，未修改任何文件）。")
            print(f"  组件: {result.get('component')} -> {result.get('toVersion')}/{result.get('variant')}")
            print(f"  安装根: {result.get('installRoot')}")
            print(f"  暂存: {result.get('stagedPath')}")
            print(f"  待替换文件: {result.get('fileCount')}，健康检查: {result.get('healthCheck')}，重启命令: {result.get('restart')}")
            print("加 --apply 才会真正替换；请先完全退出 TLH。")
        else:
            print(f"更新完成：{result.get('toVersion')}/{result.get('variant')}，替换 {result.get('filesApplied')} 个文件。")
            health = result.get("health") or {}
            if health.get("checked"):
                print("健康检查: 通过" if health.get("healthy") else "健康检查: 未通过")
            else:
                print("健康检查: 未运行（不宣称健康）")
            restart_info = result.get("restart") or {}
            if restart_info.get("started"):
                print(f"重启命令已启动，PID={restart_info.get('pid')}")
            elif restart_info.get("status") in ("manual_required", "skipped", "failed"):
                print("重启: " + str(restart_info.get("message") or "需手动启动 TLH"))
            elif result.get("restarted"):
                print(f"重启命令已启动，PID={result.get('pid')}")
            elif result.get("error"):
                print("错误: " + str(result.get("error")))
    else:
        print("更新助手失败：" + str(result.get("error") or "未知原因"))
        rollback = result.get("rollback") or {}
        if rollback:
            print(f"  文件恢复: {rollback.get('filesRestored')}，错误: {rollback.get('errors')}")
            state = rollback.get("componentState") or {}
            print(f"  组件状态回滚: {state}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="TLH 外部更新助手：校验计划 JSON，并在 TLH 退出后替换文件、备份、健康检查、失败回滚。")
    parser.add_argument("--plan", required=True, help="更新计划 JSON 路径")
    parser.add_argument("--apply", action="store_true", help="真正执行替换（默认只校验）")
    parser.add_argument("--rollback", action="store_true", help="按 journal.json 恢复文件并回滚组件状态")
    parser.add_argument("--no-restart", action="store_true", help="成功后不启动重启命令")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    args = parser.parse_args(argv)
    self_root = Path(__file__).resolve().parents[1]
    info = None
    action = "dry-run"
    try:
        plan = _load_plan(args.plan)
        if args.rollback:
            action = "rollback"
            info = validate_plan(plan, check_sources=False, check_active=False)
            if Path(info["installRoot"]).resolve(strict=False) != self_root:
                raise _bound_error(
                    f"计划安装根与助手所在安装根不一致，拒绝执行：{info['installRoot']}")
            result = rollback_saved(info)
        elif args.apply:
            action = "apply"
            info = validate_plan(plan)
            if Path(info["installRoot"]).resolve(strict=False) != self_root:
                raise _bound_error(
                    f"计划安装根与助手所在安装根不一致，拒绝执行：{info['installRoot']}")
            wait = wait_for_exit(info.get("waitForExit"))
            if wait.get("waited") and not wait.get("exited"):
                result = {
                    "ok": False, "component": info["component"],
                    "toVersion": info["toVersion"], "variant": info["variant"],
                    "filesApplied": 0,
                    "health": {"checked": False, "healthy": None},
                    "restarted": False, "pid": None,
                    "code": "wait_timeout" if wait.get("timeout") else "wait_failed",
                    "error": wait.get("error") or "等待进程退出失败；未修改任何文件",
                    "wait": wait,
                }
            else:
                result = apply_plan(info, restart=not args.no_restart)
                result["wait"] = wait
        else:
            info = validate_plan(plan)
            result = {
                "ok": True, "dryRun": True, "modified": False,
                "component": info["component"], "toVersion": info["toVersion"],
                "variant": info["variant"], "installType": info["installType"],
                "mode": info["mode"], "installRoot": str(info["installRoot"]),
                "stagedPath": str(info["stagedPath"]), "backupDir": str(info["backupDir"]),
                "fileCount": len(info["files"]),
                "healthCheck": info["healthCheck"] is not None,
                "restart": info["restart"] is not None,
                "waitForExit": info["waitForExit"],
            }
    except UpdateAssistantError as exc:
        result = {"ok": False, "error": str(exc), "code": getattr(exc, "code", "update_error")}
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if action in ("apply", "rollback") and info is not None:
        result = publish_result(info, result, action)
    _print_result(result, args.json)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
