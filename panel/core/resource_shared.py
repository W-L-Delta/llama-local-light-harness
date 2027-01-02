# -*- coding: utf-8 -*-
"""模型加载租约的跨进程共享账本（文件锁 + 原子 JSON）。

进程内 ResourceGovernor 只看得到自己的字节准入；保活/手动启动脚本、更新助手和面板
是不同进程，拉起 llama-server 前在共享账本登记模型加载租约，避免两个进程同时把模型
读进显存。记录按 role+slot 互斥并做 RAM/VRAM 字节准入；面板常驻记录按 PID 判活，
启动脚本的临时记录按 TTL 过期（助手进程退出后不会永久占位）。

状态损坏时准入 fail-closed（抛 ResourceGovernorError），快照把错误显式带回。
文件位置默认 <panel>/data，可用 TLH_RESOURCE_STATE_DIR 覆盖。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from core.resource_governor import AcquireTimeout, AcquireUnavailable, ResourceGovernorError

STATE_VERSION = 1
STATE_FILE = "model-load-leases.json"
LOCK_FILE = "model-load-leases.lock"
DEFAULT_TTL_SECONDS = 300.0
DEFAULT_TIMEOUT_MS = 120000
DEFAULT_LOCK_TIMEOUT = 2.0
DEFAULT_POLL_SECONDS = 0.1


@dataclass(frozen=True)
class SharedLease:
    """一次跨进程模型加载预留；``lease_id`` 用于释放，``expires_at`` 为 0 表示按 PID 判活。"""
    lease_id: str
    role: str
    slot: str
    ram_bytes: int
    vram_bytes: int
    source: str
    request_id: str
    expires_at: float
    waited_ms: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "lease_id": self.lease_id, "role": self.role, "slot": self.slot,
            "ram_bytes": self.ram_bytes, "vram_bytes": self.vram_bytes,
            "source": self.source, "request_id": self.request_id,
            "expires_at": self.expires_at, "waited_ms": self.waited_ms,
        }


def state_dir() -> Path:
    raw = str(os.environ.get("TLH_RESOURCE_STATE_DIR") or "").strip()
    if raw:
        return Path(raw)
    from core.panelpaths import DATA_DIR

    return Path(DATA_DIR)


def state_path() -> Path:
    return state_dir() / STATE_FILE


def lock_path() -> Path:
    return state_dir() / LOCK_FILE


def _new_state() -> dict[str, Any]:
    return {"version": STATE_VERSION, "leases": []}


def _pid_alive(pid: Any) -> bool:
    """进程是否仍存活；查询失败按仍存活处理（保守）。"""
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    if value == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE,
                                                    ctypes.POINTER(wintypes.DWORD)]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            handle = kernel32.OpenProcess(0x1000, False, value)
            if not handle:
                return ctypes.get_last_error() == 5
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return int(code.value) == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return True
    try:
        os.kill(value, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


@contextmanager
def _locked(timeout: float = DEFAULT_LOCK_TIMEOUT):
    from core.component_locks import FileLock

    lock = FileLock(lock_path(), timeout=max(0.0, float(timeout)))
    try:
        lock.acquire()
    except Exception as exc:  # noqa: BLE001 - 锁不可用/损坏一律显式失败
        raise ResourceGovernorError(f"无法获取共享模型租约锁：{exc}",
                                    code="shared_state_unavailable", pool="model") from exc
    try:
        yield
    finally:
        lock.release()


def _read_state_locked() -> dict[str, Any]:
    path = state_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _new_state()
    except OSError as exc:
        raise ResourceGovernorError(f"无法读取共享模型租约状态：{exc}",
                                    code="shared_state_unavailable", pool="model") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ResourceGovernorError(f"共享模型租约状态损坏：{path}（{exc}）",
                                    code="shared_state_unavailable", pool="model") from exc
    if not isinstance(data, dict) or not isinstance(data.get("leases"), list):
        raise ResourceGovernorError(f"共享模型租约状态格式不受支持：{path}",
                                    code="shared_state_unavailable", pool="model")
    return data


def _write_state_locked(state: dict[str, Any]) -> None:
    from core import atomicfile

    try:
        atomicfile.write_json(state_path(), state)
    except OSError as exc:
        raise ResourceGovernorError(f"无法写入共享模型租约状态：{exc}",
                                    code="shared_state_unavailable", pool="model") from exc


def _reap_locked(state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    for record in state.get("leases") or []:
        if not isinstance(record, dict):
            removed.append(record)
            continue
        try:
            expires = float(record.get("expires_at") or 0.0)
        except (TypeError, ValueError):
            expires = 0.0
        if expires > 0 and now >= expires:
            removed.append(record)
            continue
        if not record.get("ephemeral") and not _pid_alive(record.get("pid")):
            removed.append(record)
            continue
        kept.append(record)
    state["leases"] = kept
    return removed


def _other_totals(state: dict[str, Any], *, pid: int) -> tuple[int, int]:
    ram = vram = 0
    for record in state.get("leases") or []:
        if not isinstance(record, dict):
            continue
        try:
            if int(record.get("pid") or 0) == pid:
                continue
            ram += int(record.get("ram_bytes") or 0)
            vram += int(record.get("vram_bytes") or 0)
        except (TypeError, ValueError):
            continue
    return ram, vram


def _resource(resources: Any, kind: str, use_total: bool = False) -> tuple[int | None, int | None]:
    if not isinstance(resources, Mapping):
        return None, None
    item = resources.get(kind)
    if not isinstance(item, Mapping):
        return None, None
    try:
        raw = item.get("total") if use_total else item.get("available")
        available = int(raw) if raw is not None else None
        reserve = int(item.get("reserve") or 0)
    except (TypeError, ValueError):
        return None, None
    return available, reserve


def _admit(resources: Any, ram: int, vram: int, other_ram: int, other_vram: int,
           use_total: bool = False):
    """返回 (status, reason, effective_ram, effective_vram)；显存未知时按 RAM 回退。"""
    eff_ram, eff_vram = int(ram or 0), int(vram or 0)
    ram_avail, ram_reserve = _resource(resources, "ram", use_total)
    vram_avail, vram_reserve = _resource(resources, "vram", use_total)
    if eff_vram > 0 and vram_avail is None:
        eff_ram += eff_vram
        eff_vram = 0
    if eff_ram > 0:
        if ram_avail is None:
            return "unknown", "ram", eff_ram, eff_vram
        if int(ram_avail) - int(ram_reserve or 0) - other_ram < eff_ram:
            return "wait", "ram", eff_ram, eff_vram
    if eff_vram > 0:
        if vram_avail is None:
            return "unknown", "vram", eff_ram, eff_vram
        if int(vram_avail) - int(vram_reserve or 0) - other_vram < eff_vram:
            return "wait", "vram", eff_ram, eff_vram
    return "ok", "", eff_ram, eff_vram


def acquire(role: str, *, slot: str = "load", ram_bytes: int = 0, vram_bytes: int = 0,
            resources: Any = None, source: str = "panel", request_id: str = "",
            timeout_ms: float | None = DEFAULT_TIMEOUT_MS,
            ttl_seconds: float | None = 0.0, poll: float = DEFAULT_POLL_SECONDS,
            capacity: int = 1, use_total: bool = False) -> SharedLease:
    """申请一条共享模型加载租约；超时抛 AcquireTimeout，缺探测信息抛 AcquireUnavailable。"""
    role_key = str(role or "").strip().lower() or "default"
    slot_key = str(slot or "load").strip().lower() or "load"
    ram = max(0, int(ram_bytes or 0))
    vram = max(0, int(vram_bytes or 0))
    limit = None if timeout_ms is None else max(0.0, float(timeout_ms)) / 1000.0
    started = time.monotonic()
    deadline = None if limit is None else started + limit
    reason = "waiting"
    while True:
        remaining = 0.0
        if deadline is not None:
            remaining = max(0.0, deadline - time.monotonic())
        from core.component_locks import FileLock

        lock_wait = remaining if deadline is not None else DEFAULT_LOCK_TIMEOUT
        lock = FileLock(lock_path(), timeout=max(0.01, min(DEFAULT_LOCK_TIMEOUT, lock_wait)))
        locked = False
        try:
            lock.acquire()
            locked = True
            state = _read_state_locked()
            now = time.time()
            removed = _reap_locked(state, now)
            same_slot = [item for item in state["leases"]
                         if str(item.get("role") or "") == role_key
                         and str(item.get("slot") or "") == slot_key]
            if len(same_slot) >= max(1, int(capacity or 1)):
                reason = "slot_busy"
            else:
                other_ram, other_vram = _other_totals(state, pid=os.getpid())
                status, why, eff_ram, eff_vram = _admit(
                    resources, ram, vram, other_ram, other_vram, use_total)
                if status == "ok":
                    lease_id = "ml-" + uuid.uuid4().hex
                    expires = 0.0
                    ttl = float(ttl_seconds or 0.0)
                    if ttl > 0:
                        expires = now + ttl
                    record = {
                        "lease_id": lease_id, "role": role_key, "slot": slot_key,
                        "pid": os.getpid(), "ram_bytes": eff_ram, "vram_bytes": eff_vram,
                        "source": str(source or "panel"), "request_id": str(request_id or ""),
                        "acquired_at": now, "expires_at": expires,
                        "ephemeral": bool(ttl > 0),
                    }
                    state["leases"].append(record)
                    _write_state_locked(state)
                    return SharedLease(
                        lease_id=lease_id, role=role_key, slot=slot_key,
                        ram_bytes=eff_ram, vram_bytes=eff_vram,
                        source=str(source or "panel"), request_id=str(request_id or ""),
                        expires_at=expires,
                        waited_ms=max(0, int((time.monotonic() - started) * 1000)))
                if status == "unknown":
                    raise AcquireUnavailable(
                        f"缺少资源探测信息，无法准入：{why}", code="admission_unavailable",
                        pool="model", key=slot_key + ":" + role_key,
                        request_id=str(request_id or ""))
                reason = why
            if removed:
                _write_state_locked(state)
        except ResourceGovernorError:
            raise
        except Exception as exc:  # noqa: BLE001 - 锁忙/IO 异常按等待处理，最终超时可见
            if isinstance(exc, OSError):
                raise ResourceGovernorError(f"共享模型租约状态不可用：{exc}",
                                            code="shared_state_unavailable", pool="model") from exc
            reason = "lock_busy"
        finally:
            if locked:
                lock.release()
        now_mono = time.monotonic()
        if deadline is not None and now_mono >= deadline:
            raise AcquireTimeout(
                f"申请模型加载租约超时：{int(float(timeout_ms))}ms（{role_key}/{slot_key}，{reason}）",
                code="timeout", pool="model", key=slot_key + ":" + role_key,
                request_id=str(request_id or ""))
        sleep = poll if deadline is None else min(poll, max(0.0, deadline - now_mono))
        time.sleep(max(0.01, float(sleep)))


def release(lease_id: str) -> bool:
    """按 lease_id 释放一条记录；不存在/已过期返回 False。"""
    target = str(lease_id or "").strip()
    if not target:
        return False
    try:
        with _locked(DEFAULT_LOCK_TIMEOUT):
            state = _read_state_locked()
            before = len(state["leases"])
            state["leases"] = [item for item in state["leases"]
                               if str(item.get("lease_id") or "") != target]
            if len(state["leases"]) == before:
                return False
            _write_state_locked(state)
            return True
    except ResourceGovernorError:
        raise


def release_matching(*, role: str = "", origin: str = "", ephemeral_only: bool = True) -> int:
    """释放匹配 role/origin 的记录（默认只清理启动脚本的临时记录）。"""
    role_key = str(role or "").strip().lower()
    origin_key = str(origin or "").strip().lower()
    with _locked(DEFAULT_LOCK_TIMEOUT):
        state = _read_state_locked()
        kept = []
        removed = 0
        for item in state["leases"]:
            match = ((not role_key or str(item.get("role") or "") == role_key)
                     and (not origin_key or str(item.get("source") or "") == origin_key)
                     and (not ephemeral_only or bool(item.get("ephemeral"))))
            if match:
                removed += 1
            else:
                kept.append(item)
        if removed:
            state["leases"] = kept
            _write_state_locked(state)
        return removed


def release_pid(pid: int) -> int:
    """清理某个 PID 的全部记录（面板 reset/进程收尾用）。"""
    value = int(pid)
    with _locked(DEFAULT_LOCK_TIMEOUT):
        state = _read_state_locked()
        kept = []
        for item in state["leases"]:
            try:
                owner = int(item.get("pid") or 0)
            except (AttributeError, TypeError, ValueError):
                owner = 0
            if owner != value:
                kept.append(item)
        removed = len(state["leases"]) - len(kept)
        if removed:
            state["leases"] = kept
            _write_state_locked(state)
        return removed


def snapshot() -> dict[str, Any]:
    """只读快照（会顺带清理过期/死进程记录）；锁或状态错误写进 error，不抛异常。"""
    try:
        with _locked(DEFAULT_LOCK_TIMEOUT):
            state = _read_state_locked()
            removed = _reap_locked(state, time.time())
            if removed:
                _write_state_locked(state)
            leases = [dict(item) for item in state["leases"]
                      if isinstance(item, dict)]
        leases.sort(key=lambda item: (float(item.get("acquired_at") or 0.0),
                                      str(item.get("lease_id") or "")))
    except Exception as exc:  # noqa: BLE001 - 状态接口不能因为共享账本失败而 500
        return {"path": str(state_path()), "leases": [], "error": f"{type(exc).__name__}: {exc}"}
    return {"path": str(state_path()), "leases": leases, "error": ""}


def wait_quiet(timeout: float = 2.0, poll: float = DEFAULT_POLL_SECONDS) -> dict[str, Any]:
    """等共享模型加载全部结束；超时返回 blocked 与仍在进行的记录。"""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        snap = snapshot()
        leases = snap.get("leases") or []
        if not leases:
            return {"blocked": False, "leases": [], "error": snap.get("error") or ""}
        if time.monotonic() >= deadline:
            return {"blocked": True, "leases": leases, "error": snap.get("error") or ""}
        time.sleep(max(0.01, float(poll)))


__all__ = ["DEFAULT_TTL_SECONDS", "SharedLease", "acquire", "lock_path", "release",
           "release_matching", "release_pid", "snapshot", "state_dir", "state_path",
           "wait_quiet"]
