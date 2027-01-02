# -*- coding: utf-8 -*-
"""面板进程级 ResourceGovernor 单例与工具/模型/字节租约门面。

loop/executor 只需调用这里的 helper；测试可 reset() 或注入 governor。
池容量与内存/磁盘预留从 ``[tools]`` 的 ``resource_*`` 键读取（缺省走保守默认）；
后台任务从自己的线程申请 background 池，下载/组件安装通过 storage 池申请字节引用。
"""
from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Mapping
from contextlib import contextmanager
from typing import Any

from core.resource_governor import (
    PRIORITY_BACKGROUND, PRIORITY_CONTINUATION, PRIORITY_NEW_TURN, PRIORITY_WORKER,
    ResourceGovernor, classify_tool_pool,
)

_LOCK = threading.Lock()
_GOVERNOR: ResourceGovernor | None = None
_GOVERNOR_META: dict[str, Any] | None = None
_HELD = threading.local()

_PRIORITY_BY_OWNER = {
    "continuation": PRIORITY_CONTINUATION,
    "turn": PRIORITY_NEW_TURN,
    "worker": PRIORITY_WORKER,
    "background": PRIORITY_BACKGROUND,
    "download": 0,
    "install": 0,
}
OPERATION_TIMEOUT_MS = 120000
BACKGROUND_REQUEST_PREFIX = "background:"
_DEFAULT_DISK_RESERVE_BYTES = 2 * 1024 ** 3
_MAX_POOL_CAPACITY = 64
_USE_DEFAULT_TIMEOUT = object()
_CAPACITY_KEYS = {
    "resource_read_pool": "read",
    "resource_network_pool": "network",
    "resource_exec_pool": "exec",
    "resource_heavy_pool": "heavy",
    "resource_background_pool": "background",
    "resource_storage_pool": "storage",
    "resource_model_pool": "model",
    "resource_mcp_pool": "mcp",
}
_RESERVE_KEYS = {
    "resource_ram_reserve_mb": "ram",
    "resource_vram_reserve_mb": "vram",
    "resource_disk_reserve_mb": "disk",
}


class GovernorLease:
    """租约与其所属治理器的句柄；释放走保存的治理器，避免切换单例时泄露。"""

    __slots__ = ("lease", "governor", "waited_ms")

    def __init__(self, lease: Any, governor: Any, waited_ms: int = 0) -> None:
        self.lease = lease
        self.governor = governor
        self.waited_ms = max(0, int(waited_ms or 0))

    def release(self) -> bool:
        try:
            return bool(self.governor.release(self.lease))
        except Exception:  # noqa: BLE001 - 释放失败不影响主流程收尾
            return False


def _read_resource_config() -> tuple[dict[str, int], dict[str, int], dict[str, Any]]:
    """读取 [tools] 的可选资源池配置；非法项回退默认并记录错误（fail-closed 可见）。"""
    errors: list[str] = []
    keys: dict[str, dict[str, Any]] = {}
    capacities: dict[str, int] = {}
    reserves: dict[str, int] = {}
    parse_error = ""
    section: Mapping[str, Any] = {}
    try:
        from config import parse_conf

        values = parse_conf()
        if isinstance(values, Mapping) and isinstance(values.get("tools"), Mapping):
            section = values["tools"]
    except Exception as exc:  # noqa: BLE001 - 配置读不出来时用默认容量并暴露错误
        parse_error = f"{type(exc).__name__}: {exc}"
    for key, pool in _CAPACITY_KEYS.items():
        raw = section.get(key)
        text = "" if raw is None else str(raw).strip()
        item: dict[str, Any] = {"raw": text, "configured": bool(text), "error": ""}
        if text:
            try:
                value = int(text)
            except (TypeError, ValueError):
                item["error"] = "不是整数，回退默认容量"
            else:
                if value < 0:
                    item["error"] = "不能为负，回退默认容量"
                else:
                    if value > _MAX_POOL_CAPACITY:
                        value = _MAX_POOL_CAPACITY
                        item["error"] = f"超过上限 {_MAX_POOL_CAPACITY}，按上限执行"
                    capacities[pool] = value
        if item["error"]:
            errors.append(f"{key}: {item['error']}")
        keys[key] = item
    for key, kind in _RESERVE_KEYS.items():
        raw = section.get(key)
        text = "" if raw is None else str(raw).strip()
        item = {"raw": text, "configured": bool(text), "error": ""}
        if text:
            try:
                value = int(text)
            except (TypeError, ValueError):
                item["error"] = "不是整数，回退默认预留"
            else:
                if value < 0:
                    item["error"] = "不能为负，回退默认预留"
                else:
                    reserves[kind] = value * 1024 * 1024
        if item["error"]:
            errors.append(f"{key}: {item['error']}")
        keys[key] = item
    return capacities, reserves, {
        "source": "config" if not parse_error else "defaults",
        "parse_error": parse_error, "errors": errors, "keys": keys,
        "disk_reserve_default": _DEFAULT_DISK_RESERVE_BYTES,
    }


def _build_governor() -> tuple[ResourceGovernor, dict[str, Any]]:
    capacities, reserves, meta = _read_resource_config()
    governor = ResourceGovernor(
        capacities=capacities or None, ram_reserve=reserves.get("ram"),
        vram_reserve=reserves.get("vram"),
        disk_reserve=reserves.get("disk", _DEFAULT_DISK_RESERVE_BYTES))
    return governor, meta


def governor() -> ResourceGovernor:
    global _GOVERNOR, _GOVERNOR_META
    with _LOCK:
        if _GOVERNOR is None:
            _GOVERNOR, _GOVERNOR_META = _build_governor()
        return _GOVERNOR


def set_governor(value: ResourceGovernor | None) -> None:
    global _GOVERNOR, _GOVERNOR_META
    with _LOCK:
        _GOVERNOR, _GOVERNOR_META = value, None


def reset() -> None:
    global _GOVERNOR, _GOVERNOR_META
    with _LOCK:
        old, _GOVERNOR, _GOVERNOR_META = _GOVERNOR, None, None
    if old is not None:
        try:
            old.close()
        except Exception:  # noqa: BLE001 - 清理失败不影响测试/重载
            pass


def priority_for(owner: str) -> int:
    return _PRIORITY_BY_OWNER.get(str(owner or "turn").lower(), PRIORITY_NEW_TURN)


def _held_buckets() -> dict[str, int]:
    buckets = getattr(_HELD, "buckets", None)
    if buckets is None:
        buckets = {}
        _HELD.buckets = buckets
    return buckets


def hold_bucket(bucket: str) -> None:
    """登记当前线程已持有某池租约（用于 MCP 运行时避免同线程重复取同一池）。"""
    key = str(bucket or "")
    if not key:
        return
    buckets = _held_buckets()
    buckets[key] = int(buckets.get(key, 0)) + 1


def release_bucket(bucket: str) -> None:
    key = str(bucket or "")
    buckets = _held_buckets()
    count = int(buckets.get(key, 0)) - 1
    if count > 0:
        buckets[key] = count
    else:
        buckets.pop(key, None)


def holds_bucket(bucket: str) -> bool:
    return int(_held_buckets().get(str(bucket or ""), 0)) > 0


def _note_wait(ms: int) -> None:
    if ms <= 0:
        return
    _HELD.wait_ms = int(getattr(_HELD, "wait_ms", 0) or 0) + int(ms)


def take_wait_ms() -> int:
    """取走当前线程累计的字节准入等待时间（由 resource_wire 并入 active_ms 扣除）。"""
    value = int(getattr(_HELD, "wait_ms", 0) or 0)
    _HELD.wait_ms = 0
    return value


def acquire_tool(name: str, *, source: str = "tlh", mcp_server: str = "",
                 call_id: str = "", turn_id: str = "", agent_id: str = "root",
                 owner: str = "turn", timeout_ms: int | None = 120000,
                 ram_bytes: Any = 0, vram_bytes: Any = 0, disk_bytes: Any = 0):
    """按工具池申请租约；调用方必须在 finally 中 release。字节参数缺省为 0。"""
    pool = classify_tool_pool(name, source=source, mcp_server=mcp_server)
    key = ""
    return governor().acquire(
        pool, key=key, priority=priority_for(owner), turn_id=turn_id,
        agent_id=agent_id, request_id=call_id, timeout_ms=timeout_ms,
        ram_bytes=ram_bytes, vram_bytes=vram_bytes, disk_bytes=disk_bytes)


def acquire_operation(operation: str, *, pool: str = "storage", owner: str = "download",
                      turn_id: str = "", agent_id: str = "background",
                      request_id: str = "", timeout_ms: Any = _USE_DEFAULT_TIMEOUT,
                      ram_bytes: Any = 0, vram_bytes: Any = 0, disk_bytes: Any = 0,
                      track_wait: bool = True) -> GovernorLease:
    """为下载/安装等操作申请带字节需求的租约；返回句柄，调用方负责 release。"""
    used = governor()
    timeout = OPERATION_TIMEOUT_MS if timeout_ms is _USE_DEFAULT_TIMEOUT else timeout_ms
    rid = (str(request_id or "").strip()
           or f"{str(operation or 'operation')}-{uuid.uuid4().hex[:16]}")
    started = time.monotonic()
    try:
        lease = used.acquire(
            pool, priority=priority_for(owner), turn_id=str(turn_id or ""),
            agent_id=str(agent_id or ""), request_id=rid, timeout_ms=timeout,
            ram_bytes=ram_bytes, vram_bytes=vram_bytes, disk_bytes=disk_bytes)
    except Exception:
        if track_wait:
            _note_wait(int((time.monotonic() - started) * 1000))
        raise
    waited = int(getattr(lease, "waited_ms", 0) or 0)
    if track_wait:
        _note_wait(waited)
    return GovernorLease(lease, used, waited)


def background_request_id(job_id: Any) -> str:
    return BACKGROUND_REQUEST_PREFIX + str(job_id)


@contextmanager
def background_lease(job_id: Any, *, timeout_ms: int | None = None,
                     ram_bytes: Any = 0, disk_bytes: Any = 0):
    """后台/定时命令的长时间租约：默认无限等待容量，由调用方在 finally 释放。"""
    handle = acquire_operation(
        "background", pool="background", owner="background",
        request_id=background_request_id(job_id), agent_id="background",
        timeout_ms=timeout_ms, ram_bytes=ram_bytes, disk_bytes=disk_bytes,
        track_wait=False)
    try:
        yield handle
    finally:
        handle.release()


def cancel_request(request_id: str) -> bool:
    try:
        return bool(governor().cancel(str(request_id)))
    except Exception:  # noqa: BLE001 - 取消失败不阻断停止流程
        return False


def acquire_model(instance: str, *, turn_id: str = "", agent_id: str = "root",
                  owner: str = "turn", timeout_ms: int | None = None,
                  request_id: str = ""):
    """申请实例模型槽位；等待审批/worker 时应由调用方提前 release。"""
    return governor().acquire(
        "model", key=instance, priority=priority_for(owner), turn_id=turn_id,
        agent_id=agent_id, request_id=request_id, timeout_ms=timeout_ms)


def release(lease: Any) -> bool:
    if isinstance(lease, GovernorLease):
        return lease.release()
    return governor().release(lease)


def _config_payload(data: dict[str, Any], meta: dict[str, Any] | None) -> dict[str, Any]:
    pools = data.get("pools") if isinstance(data.get("pools"), Mapping) else {}
    resources = data.get("resources") if isinstance(data.get("resources"), Mapping) else {}
    capacities = {name: item.get("capacity") for name, item in pools.items()
                  if isinstance(item, Mapping)}
    reserves = {kind: (resources.get(kind) or {}).get("reserve")
                for kind in ("ram", "vram", "disk")}
    if meta is None:
        return {"source": "injected", "section": "tools", "parse_error": "", "errors": [],
                "keys": {}, "effective": {"pool_capacities": capacities, "reserves": reserves}}
    defaults = data.get("capacity_defaults") or {}
    keys: dict[str, Any] = {}
    for key, item in (meta.get("keys") or {}).items():
        entry = dict(item)
        if key in _CAPACITY_KEYS:
            pool = _CAPACITY_KEYS[key]
            entry["effective"] = (defaults.get(pool) if pool in ("model", "mcp")
                                  else (pools.get(pool) or {}).get("capacity"))
        elif key in _RESERVE_KEYS:
            entry["effective_bytes"] = reserves.get(_RESERVE_KEYS[key])
        keys[key] = entry
    return {"source": meta.get("source", "config"), "section": "tools",
            "parse_error": meta.get("parse_error", ""), "errors": list(meta.get("errors") or []),
            "keys": keys,
            "effective": {"pool_capacities": capacities, "reserves": reserves}}


def snapshot() -> dict[str, Any]:
    data = governor().snapshot()
    with _LOCK:
        meta = _GOVERNOR_META
    data["config"] = _config_payload(data, meta)
    try:
        from core.tool_parallel import parallel_policy_snapshot

        data["parallel"] = parallel_policy_snapshot()
    except Exception:  # noqa: BLE001 - 策略快照失败时前端按旧后端降级
        data["parallel"] = {
            "read_only": True, "policy": "unavailable",
            "trust_caps": {}, "tool_caps": {}, "source_caps": {}, "classes": [],
            "eligible_attrs": [], "max_workers": 0, "default_workers": 0,
        }
    return data
