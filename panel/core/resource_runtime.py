# -*- coding: utf-8 -*-
"""面板进程级 ResourceGovernor 单例与工具/模型/字节租约门面。

loop/executor 只需调用这里的 helper；测试可 reset() 或注入 governor。
池容量与内存/磁盘预留从 ``[tools]`` 的 ``resource_*`` 键读取（缺省走保守默认）；
后台任务从自己的线程申请 background 池，下载/组件安装通过 storage 池申请字节引用。
"""
from __future__ import annotations

import os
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
from core import lora_budget, resource_estimates
from core import resource_shared

_LOCK = threading.Lock()
_GOVERNOR: ResourceGovernor | None = None
_GOVERNOR_META: dict[str, Any] | None = None
_HELD = threading.local()
_MODEL_LOAD_LOCK = threading.Lock()
_MODEL_LOAD_LEASES: dict[str, GovernorLease] = {}

_PRIORITY_BY_OWNER = {
    "continuation": PRIORITY_CONTINUATION,
    "turn": PRIORITY_NEW_TURN,
    "worker": PRIORITY_WORKER,
    "background": PRIORITY_BACKGROUND,
    "download": 0,
    "install": 0,
}
OPERATION_TIMEOUT_MS = 120000
MODEL_LOAD_TIMEOUT_MS = 120000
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

    __slots__ = ("lease", "governor", "waited_ms", "shared_lease_id")

    def __init__(self, lease: Any, governor: Any, waited_ms: int = 0) -> None:
        self.lease = lease
        self.governor = governor
        self.waited_ms = max(0, int(waited_ms or 0))
        self.shared_lease_id = ""

    def release(self) -> bool:
        try:
            released = bool(self.governor.release(self.lease))
        except Exception:  # noqa: BLE001 - 释放失败不影响主流程收尾
            released = False
        shared_id = self.shared_lease_id
        if shared_id:
            self.shared_lease_id = ""
            try:
                resource_shared.release(shared_id)
            except Exception:  # noqa: BLE001 - 共享账本清理失败不阻断释放
                pass
        return released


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
    bg = resource_estimates.background_settings(section)
    keys.update(bg["keys"])
    errors.extend(bg["errors"])
    return capacities, reserves, {
        "source": "config" if not parse_error else "defaults",
        "parse_error": parse_error, "errors": errors, "keys": keys,
        "disk_reserve_default": _DEFAULT_DISK_RESERVE_BYTES,
        "background": {"default_ram_mb": bg["default_ram_mb"],
                       "max_ram_mb": bg["max_ram_mb"], "errors": bg["errors"]},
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
    _release_all_model_loads()
    with _LOCK:
        _GOVERNOR, _GOVERNOR_META = value, None


def reset() -> None:
    global _GOVERNOR, _GOVERNOR_META
    _release_all_model_loads()
    _PROBE_REFRESH["at"] = -PROBE_REFRESH_SECONDS
    try:
        resource_shared.release_pid(os.getpid())
    except Exception:  # noqa: BLE001 - 清理共享账本失败不阻断测试/重载
        pass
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


def holds_any_bucket() -> bool:
    """当前线程是否已经在某个资源租约内（用于直接工具入口避免重复取租约）。"""
    return bool(_held_buckets())


DIRECT_TOOL_TIMEOUT_MS = 5000


@contextmanager
def tool_gate(tool: str, *, args: Any = None, workspace: str = "", level: str = "",
              owner: str = "background", timeout_ms: int | None = None):
    """直接工具入口的统一池/字节门；已在租约内（Executor/后台任务）时直接放行。

    估算失败按 0 字节处理，池互斥仍生效；调用方负责把 ResourceGovernorError 转成失败结果。
    """
    if holds_any_bucket() or os.environ.get("TLH_SANDBOX_WORKER") == "1":
        yield None
        return
    try:
        need = resource_estimates.estimate_tool_bytes(tool, args or {}, workspace, level)
    except Exception:  # noqa: BLE001 - 估算失败只按 0 字节处理
        need = {}
    lease = acquire_tool(tool, call_id="", turn_id="", agent_id="background", owner=owner,
                         timeout_ms=DIRECT_TOOL_TIMEOUT_MS if timeout_ms is None else timeout_ms,
                         ram_bytes=int(need.get("ram_bytes") or 0),
                         vram_bytes=int(need.get("vram_bytes") or 0),
                         disk_bytes=int(need.get("disk_bytes") or 0))
    hold_bucket(lease.pool)
    try: yield lease
    finally:
        release_bucket(lease.pool); release(lease)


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
    hold_bucket("background")
    try:
        yield handle
    finally:
        release_bucket("background")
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


def _release_all_model_loads() -> None:
    with _MODEL_LOAD_LOCK:
        leases = list(_MODEL_LOAD_LEASES.values())
        _MODEL_LOAD_LEASES.clear()
    for item in leases:
        item.release()


def model_load_plan(role: str, *, values: Any = None, info: Any = None) -> dict[str, Any]:
    """按当前配置/模型卡估算一次加载的内存与显存需求。"""
    key = str(role or "").strip().lower() or "default"
    if info is None:
        try:
            if values is None:
                from config import parse_conf

                values = parse_conf()
            from models import build_models

            info = (build_models(values) or {}).get(key) or {}
        except Exception as exc:  # noqa: BLE001 - 估算不可用时由调用方决定降级
            return {"role": key, "known": False, "error": f"{type(exc).__name__}: {exc}"}
    meta: dict[str, Any] = {}
    path = str((info or {}).get("path") or "") if isinstance(info, Mapping) else ""
    if path:
        try:
            from core.gguf import gguf_meta

            meta = gguf_meta(path) or {}
        except Exception:  # noqa: BLE001 - 元数据读不到走 recommend 的保守回退
            meta = {}
    plan = resource_estimates.estimate_model_load(lora_budget.attach_to_plan(values, key, info), meta)
    plan["role"] = key
    return plan


def acquire_model_load(role: str, *, plan: dict[str, Any] | None = None,
                       values: Any = None, info: Any = None,
                       owner: str = "background", timeout_ms: int | None = None,
                       request_id: str = "", slot: str = "load",
                       source: str = "panel", ttl_seconds: float = 0.0,
                       replace: bool = False) -> GovernorLease | None:
    """模型加载/切换/重启的字节租约；返回 None 表示估算信息不足、仅跳过字节准入。

    硬件探测缺少 VRAM 时把显存需求并入 RAM（保守回退），不静默驱逐任何已加载模型。
    调用方成功加载后用 ``remember_model_load`` 保留租约，卸载时 ``release_model_load``。
    """
    key = str(role or "").strip().lower() or "default"
    slot_key = str(slot or "load").strip().lower() or "load"
    plan_data = dict(plan) if isinstance(plan, Mapping) else model_load_plan(
        key, values=values, info=info)
    if not plan_data.get("known"):
        return None
    used = governor()
    ram = int(plan_data.get("ram_bytes") or 0)
    vram = int(plan_data.get("vram_bytes") or 0)
    probe_info = getattr(used, "_info", None)
    vram_known = bool(probe_info is not None and probe_info.vram_available is not None)
    if vram > 0 and not vram_known:
        ram += vram
        vram = 0
        plan_data["vram_fallback_to_ram"] = True
    rid = str(request_id or "").strip() or f"model-load-{key}-{uuid.uuid4().hex[:12]}"
    timeout = MODEL_LOAD_TIMEOUT_MS if timeout_ms is None else timeout_ms
    started = time.monotonic()
    try:
        shared = resource_shared.acquire(
            key, slot=slot_key, ram_bytes=ram, vram_bytes=vram,
            resources=used.snapshot()["resources"], source=source,
            request_id=rid, timeout_ms=timeout, ttl_seconds=ttl_seconds, use_total=replace)
    except Exception:
        _note_wait(int((time.monotonic() - started) * 1000))
        raise
    remaining = max(0.0, float(timeout) - (time.monotonic() - started) * 1000.0)
    ram, vram = shared.ram_bytes, shared.vram_bytes
    try:
        lease = used.acquire(
            "model", key=f"{slot_key}:{key}", priority=priority_for(owner), turn_id="",
            agent_id="background", request_id=rid, timeout_ms=remaining,
            ram_bytes=ram, vram_bytes=vram, disk_bytes=0, use_total=replace)
    except Exception:
        try:
            resource_shared.release(shared.lease_id)
        except Exception:  # noqa: BLE001 - 失败清理交给 TTL/PID 判活
            pass
        _note_wait(int((time.monotonic() - started) * 1000))
        raise
    waited = int(getattr(lease, "waited_ms", 0) or 0) + int(shared.waited_ms)
    _note_wait(waited)
    plan_data["admitted_ram_bytes"] = ram
    plan_data["admitted_vram_bytes"] = vram
    plan_data["waited_ms"] = waited
    plan_data["shared_lease_id"] = shared.lease_id
    handle = GovernorLease(lease, used, waited)
    handle.shared_lease_id = shared.lease_id
    return handle


def remember_model_load(role: str, lease: GovernorLease | None) -> None:
    """记录已加载模型的持久字节租约；旧租约在替换成功/跳过时释放。"""
    key = str(role or "").strip().lower() or "default"
    with _MODEL_LOAD_LOCK:
        old = _MODEL_LOAD_LEASES.pop(key, None)
        if lease is not None:
            _MODEL_LOAD_LEASES[key] = lease
    if old is not None:
        old.release()


def release_model_load(role: Any = None) -> int:
    """释放某个（或全部）已加载模型的字节租约；无租约时为空操作。"""
    if role is None:
        with _MODEL_LOAD_LOCK:
            leases = list(_MODEL_LOAD_LEASES.values())
            _MODEL_LOAD_LEASES.clear()
    else:
        key = str(role or "").strip().lower() or "default"
        with _MODEL_LOAD_LOCK:
            item = _MODEL_LOAD_LEASES.pop(key, None)
        leases = [item] if item is not None else []
    for item in leases:
        item.release()
    return len(leases)


def model_load_roles() -> list[str]:
    """当前持有加载字节租约的模型槽位（只用于状态与替换失败回滚）。"""
    with _MODEL_LOAD_LOCK:
        return list(_MODEL_LOAD_LEASES)


def reload_config_meta() -> dict[str, Any]:
    """保存配置后刷新只读配置快照（不重建已有治理器，容量在重启面板后生效）。"""
    global _GOVERNOR_META
    with _LOCK:
        if _GOVERNOR is None:
            return {}
        _, _, meta = _read_resource_config()
        _GOVERNOR_META = meta
    return meta


def split_resource_config_payload(payload: Any) -> tuple[dict[str, str], dict[str, Any]]:
    """校验并拆出 ``[tools] resource_*`` 局部配置，其它键留给既有工具配置入口。"""
    if not isinstance(payload, Mapping):
        raise ValueError("请求体必须是 JSON 对象")
    updates: dict[str, str] = {}
    rest: dict[str, Any] = {}
    for raw_key, raw_value in payload.items():
        key = str(raw_key or "").strip()
        if key not in resource_estimates.RESOURCE_CONFIG_KEYS:
            if key.startswith("resource_"):
                raise ValueError(f"未知资源容量配置项：{key}")
            rest[key] = raw_value
            continue
        lo, hi = resource_estimates.RESOURCE_CONFIG_RANGES[key]
        if raw_value is None or (isinstance(raw_value, str) and not raw_value.strip()):
            updates[key] = ""
            continue
        if isinstance(raw_value, bool):
            raise ValueError(f"{key} 必须是 {lo}..{hi} 的整数")
        if isinstance(raw_value, int):
            value = raw_value
        elif isinstance(raw_value, str) and raw_value.strip().isdigit():
            value = int(raw_value.strip())
        else:
            raise ValueError(f"{key} 必须是 {lo}..{hi} 的整数")
        if not lo <= value <= hi:
            raise ValueError(f"{key} 必须在 {lo}..{hi} 之间")
        updates[key] = str(value)
    return updates, rest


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
    probe = {key: resources.get(key)
             for key in ("source", "vram_source", "probe_error", "probe")}
    if meta is None:
        return {"source": "injected", "section": "tools", "parse_error": "", "errors": [],
                "keys": {}, "effective": {"pool_capacities": capacities, "reserves": reserves},
                "probe": probe}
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
        elif key in resource_estimates.BACKGROUND_CONFIG_KEYS:
            bg_meta = meta.get("background") or {}
            value = (bg_meta.get("default_ram_mb") if key == "resource_background_ram_mb"
                     else bg_meta.get("max_ram_mb"))
            entry["effective_mb"] = value
            entry["effective_bytes"] = int(value) * 1024 * 1024 if value is not None else None
        keys[key] = entry
    return {"source": meta.get("source", "config"), "section": "tools",
            "parse_error": meta.get("parse_error", ""), "errors": list(meta.get("errors") or []),
            "keys": keys,
            "effective": {"pool_capacities": capacities, "reserves": reserves},
            "probe": probe}


PROBE_REFRESH_SECONDS = 5.0
_PROBE_REFRESH = {"at": 0.0}


def snapshot() -> dict[str, Any]:
    active = governor()
    now = time.monotonic()
    if now - float(_PROBE_REFRESH.get("at") or 0.0) >= PROBE_REFRESH_SECONDS:
        _PROBE_REFRESH["at"] = now
        try:
            active.refresh_probe()
        except Exception:  # noqa: BLE001 - 刷新失败保留上次探测结果
            pass
    data = active.snapshot()
    with _LOCK:
        meta = _GOVERNOR_META
    data["config"] = _config_payload(data, meta)
    data["probe"] = data.get("resources", {}).get("probe", {})
    try:
        data["shared_model_loads"] = resource_shared.snapshot()
    except Exception as exc:  # noqa: BLE001 - 共享账本失败不能让状态接口 500
        data["shared_model_loads"] = {"leases": [], "error": f"{type(exc).__name__}: {exc}"}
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
