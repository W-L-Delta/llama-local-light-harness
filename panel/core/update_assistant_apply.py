# -*- coding: utf-8 -*-
"""外部更新助手的运行时支持：并发锁、等待进程退出、结果落盘与侧车记录。

供 ``scripts/apply-tlh-update.py`` 在退出后调用；不生成计划、不选择命令：

- ``update_lock()``：在 ``<componentsRoot>/.update-assistant/update.lock`` 上加跨进程锁，
  串行化应用/回滚，避免两个助手同时备份或替换同一批文件；
- ``wait_for_exit()``：按计划 ``waitForExit`` 轮询等待目标进程自然退出，只观察不结束进程；
- ``publish_result()``：把结果写到组件根下的 ``.update-assistant/results/<planId>.json``，
  并更新暂存侧车的应用/回滚状态，供重启后的 API/UI 读取。

所有路径都来自已经过 ``validate_plan`` 校验的 ``info``；本模块不写安装根里的目标文件。
"""
from __future__ import annotations

import json
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .atomicfile import write_json
from .component_locks import FileLock
from .component_model import validate_component_id

DEFAULT_LOCK_TIMEOUT = 2.0
DEFAULT_POLL_SECONDS = 0.1
_PLAN_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch() -> float:
    return time.time()


@contextmanager
def update_lock(info: Mapping[str, Any], timeout: float | None = None):
    """跨进程更新锁；超时抛 ComponentBusy（由调用方转成可读失败结果）。"""
    components_root = Path(str(info["componentsRoot"]))
    path = components_root / ".update-assistant" / "update.lock"
    lock = FileLock(path, timeout=DEFAULT_LOCK_TIMEOUT if timeout is None else timeout)
    lock.acquire()
    try:
        yield lock
    finally:
        lock.release()


# ---- 等待目标进程退出（只观察，不结束任何进程） ----
def _pid_alive_windows(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    access = 0x1000 | 0x00100000  # PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE
    handle = kernel32.OpenProcess(access, False, int(pid))
    if not handle:
        error = ctypes.get_last_error()
        # 5 = ERROR_ACCESS_DENIED：进程存在但无权查询，按仍存活处理；其它错误按已退出处理。
        return error == 5
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return int(code.value) == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def pid_alive(pid: int) -> bool:
    """判断进程是否仍存活；无效 pid 返回 False。"""
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    if os.name == "nt":
        try:
            return _pid_alive_windows(value)
        except Exception:  # noqa: BLE001 - 查询失败时按已退出处理，交给后续校验兜底
            return False
    if os.path.isdir("/proc"):
        try:
            stat_text = Path(f"/proc/{value}/stat").read_text(encoding="utf-8")
            if stat_text.rsplit(")", 1)[1].strip().startswith("Z"):
                return False
        except (OSError, IndexError):
            pass
    try:
        os.kill(value, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def wait_for_exit(wait: Any, *, poll: float = DEFAULT_POLL_SECONDS) -> dict:
    """等待 ``waitForExit`` 里的进程自然退出；返回是否等待、是否退出、是否超时。"""
    if not isinstance(wait, Mapping):
        return {"waited": False, "exited": True, "timeout": False}
    pid = wait.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return {"waited": False, "exited": False, "timeout": True,
                "error": "waitForExit.pid 不合法"}
    limit = wait.get("timeoutSeconds")
    if (isinstance(limit, bool) or not isinstance(limit, (int, float))
            or not (0 < float(limit) <= 3600)):
        return {"waited": False, "exited": False, "timeout": True,
                "error": "waitForExit.timeoutSeconds 不合法"}
    if pid == os.getpid():
        return {"waited": False, "exited": False, "timeout": True, "pid": pid,
                "error": "waitForExit 指向助手自身，拒绝等待"}
    started = time.monotonic()
    deadline = started + float(limit)
    while pid_alive(pid):
        if time.monotonic() >= deadline:
            return {
                "waited": True, "exited": False, "timeout": True, "pid": pid,
                "waitedSeconds": round(time.monotonic() - started, 3),
                "error": f"等待进程 {pid} 退出超时（{float(limit):g} 秒）；未修改任何文件",
            }
        time.sleep(max(0.01, min(float(poll), 0.5)))
    return {
        "waited": True, "exited": True, "timeout": False, "pid": pid,
        "waitedSeconds": round(time.monotonic() - started, 3),
    }


# ---- 结果与侧车 ----
def results_root(info: Mapping[str, Any]) -> Path:
    return Path(str(info["componentsRoot"])) / ".update-assistant" / "results"


def result_path(info: Mapping[str, Any]) -> Path:
    plan_id = str(info.get("planId") or "")
    if not _PLAN_ID.match(plan_id):
        plan_id = "plan"
    return results_root(info) / f"{plan_id}.json"


def sidecar_path(info: Mapping[str, Any]) -> Path | None:
    try:
        cid = validate_component_id(info.get("component"))
    except Exception:  # noqa: BLE001 - 非法组件 id 不写侧车
        return None
    return Path(str(info["componentsRoot"])) / ".update-assistant" / f"{cid}.json"


def _summary(result: Mapping[str, Any]) -> dict:
    keys = ("ok", "error", "code", "applied", "filesApplied", "backupDir", "journal",
            "health", "rollback", "restart", "needsManualStart", "restarted", "pid",
            "wait", "resultPath", "component", "toVersion", "variant")
    return {key: result[key] for key in keys if key in result}


def restart_blocked_by_model_load(timeout: float = 2.0) -> dict:
    """重启前检查共享模型加载租约：等加载结束，超时则返回 blocked 供调用方 fail-closed。

    重启命令本身是否加载模型由目标决定；这里只阻止「模型正在加载时同时重启」，
    无法读取共享账本时把错误带回（不伪造已检查通过）。
    """
    try:
        from . import resource_shared

        return resource_shared.wait_quiet(timeout=max(0.0, float(timeout)))
    except Exception as exc:  # noqa: BLE001 - 检查失败由调用方显式告警
        return {"blocked": False, "leases": [],
                "error": f"{type(exc).__name__}: {exc}"}


def blocked_restart_outcome(check: Mapping[str, Any]) -> dict:
    """共享模型加载租约仍在占用时的重启结果（不启动重启命令，需手动启动）。"""
    return {
        "configured": True, "attempted": False, "started": False,
        "status": "blocked", "manualRequired": True, "pid": None,
        "error": "模型加载尚未结束，已拒绝自动重启",
        "message": "模型加载仍在进行；面板已更新，请等加载结束后手动启动 TLH",
        "modelLoad": list(check.get("leases") or []),
    }


def _update_sidecar(info: Mapping[str, Any], result: Mapping[str, Any],
                    action: str) -> None:
    path = sidecar_path(info)
    if path is None or not path.is_file():
        return
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(record, dict) or record.get("component") != info.get("component"):
        return
    summary = _summary(result)
    if action == "apply":
        if result.get("ok"):
            record["status"] = "applied"
            record["appliedAt"] = _epoch()
            record["applyResult"] = summary
            record["applyError"] = ""
            record["restart"] = result.get("restart") or {}
            record["needsManualStart"] = bool(result.get("needsManualStart"))
            record["backupDir"] = result.get("backupDir") or info.get("backupDir")
            record["journalPath"] = result.get("journal") or (
                str(Path(str(info["backupDir"])) / "journal.json")
                if info.get("backupDir") else None)
            health = result.get("health") if isinstance(result.get("health"), Mapping) else {}
            if health.get("checked"):
                record["healthStatus"] = "healthy" if health.get("healthy") else "failed"
                record["healthCheckedAt"] = _epoch()
                record["healthError"] = "" if health.get("healthy") else str(
                    health.get("error") or "健康检查未通过")
            else:
                record["healthStatus"] = "unverified"
                record["healthError"] = "没有运行健康检查，不能宣称健康"
        elif isinstance(result.get("rollback"), Mapping):
            rollback = result.get("rollback") or {}
            state = rollback.get("componentState")
            state_ok = isinstance(state, Mapping) and (
                bool(state.get("ok")) or bool(state.get("skipped")))
            restored = bool(rollback.get("filesRestored")) or rollback.get("restored") is True
            clean = not rollback.get("errors")
            record["status"] = "rolled-back" if clean and (restored or state_ok) else "apply-failed"
            if record["status"] == "rolled-back":
                record["rolledBackAt"] = _epoch()
            record["applyError"] = str(result.get("error") or "")
            record["applyResult"] = summary
            record["backupDir"] = result.get("backupDir") or info.get("backupDir")
            record["journalPath"] = result.get("journal") or (
                str(Path(str(info["backupDir"])) / "journal.json")
                if info.get("backupDir") else None)
            health = result.get("health") if isinstance(result.get("health"), Mapping) else {}
            if health.get("checked") and not health.get("healthy"):
                record["healthStatus"] = "failed"
                record["healthCheckedAt"] = _epoch()
                record["healthError"] = str(health.get("error") or "健康检查未通过")
    elif action == "rollback":
        record["rollbackResult"] = summary
        if result.get("ok"):
            record["status"] = "rolled-back"
            record["rolledBackAt"] = _epoch()
            record["rolledBackFrom"] = record.get("rolledBackFrom") or {
                key: (record.get("staged") or {}).get(key)
                for key in ("version", "variant")
            }
            record["rolledBackTo"] = record.get("previous")
            record["rollbackError"] = ""
        else:
            record["rollbackError"] = str(result.get("error") or "回滚失败")
    record["lastResultPath"] = result.get("resultPath") or record.get("lastResultPath")
    record["lastResultAt"] = _epoch()
    try:
        write_json(path, record)
    except OSError:
        pass


def publish_result(info: Mapping[str, Any] | None, result: Mapping[str, Any],
                   action: str) -> dict:
    """写结果文件并更新侧车；失败时仍返回原结果，不让记录失败覆盖更新结论。"""
    out = dict(result)
    out.setdefault("component", info.get("component") if info else None)
    out.setdefault("toVersion", info.get("toVersion") if info else None)
    out.setdefault("variant", info.get("variant") if info else None)
    if info is None:
        return out
    out["planId"] = str(info.get("planId") or "")
    out["fromVersion"] = info.get("fromVersion")
    out["action"] = action
    backup_dir = out.get("backupDir") or info.get("backupDir")
    out["backupDir"] = str(backup_dir) if backup_dir else None
    out["updatedAt"] = _now()
    out["updatedAtEpoch"] = _epoch()
    path = result_path(info)
    try:
        out["resultPath"] = str(path)
        write_json(path, out)
    except OSError as exc:
        out["resultError"] = f"写入结果文件失败：{exc}"
    _update_sidecar(info, out, action)
    return out


__all__ = [
    "DEFAULT_LOCK_TIMEOUT", "DEFAULT_POLL_SECONDS", "blocked_restart_outcome", "pid_alive",
    "publish_result", "restart_blocked_by_model_load", "result_path", "results_root",
    "sidecar_path", "update_lock", "wait_for_exit",
]
