# -*- coding: utf-8 -*-
"""资源治理器与 loop/executor 的运行接线。

工具租约只在真正执行 runner 时持有；模型槽位只在一次 ``transport.stream`` 生成期间
持有。等待资源时，取消排队通过一个进程级守护线程调用 ``cancel(request_id)``，
等待时长计入 ``t._resource_wait_ms`` 而不是模型活跃时间。子线程只记录待发事件，
事件统一由主线程的 ``Builder.emit`` 发出（立即授予不发事件，避免污染默认事件流）。
"""
from __future__ import annotations

import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Mapping

from agent import events_v2 as V2
from agent.events import ROOT_AGENT
from core import resource_runtime
from core import resource_estimates
from core.resource_governor import (AcquireUnavailable, ResourceGovernorError,
                                    classify_tool_pool)

FAILURE_HINT = "稍后重试；若持续失败，请在控制台查看资源治理状态"
_EVENT_TYPES = {"resource.queued": V2.ResourceQueued,
                "resource.granted": V2.ResourceGranted,
                "tool.state": V2.ToolState}


class LeaseHandle:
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


# ---------------------------------------------------------------- 取消排队

_CANCEL_LOCK = threading.Lock()
_CANCEL_WAITS: dict[str, tuple[Any, Any]] = {}
_CANCEL_WAKE = threading.Event()
_CANCEL_THREAD: threading.Thread | None = None


def is_aborted(signal: Any) -> bool:
    if signal is None:
        return False
    if hasattr(signal, "aborted"):
        return bool(signal.aborted)
    if hasattr(signal, "is_set"):
        return bool(signal.is_set())
    return False


def _cancel_watcher() -> None:
    while True:
        with _CANCEL_LOCK:
            items = list(_CANCEL_WAITS.items())
        if not items:
            _CANCEL_WAKE.wait(0.2)
            _CANCEL_WAKE.clear()
            continue
        for request_id, (signal, governor) in items:
            if not is_aborted(signal):
                continue
            try:
                governor.cancel(request_id)
            except Exception:  # noqa: BLE001 - 取消失败下一轮继续尝试
                pass
        time.sleep(0.02)


def register_cancel(request_id: str, signal: Any, governor: Any) -> None:
    """在守护线程里监听取消信号；signal 不支持中止时不启动监听。"""
    if signal is None or not callable(getattr(governor, "cancel", None)):
        return
    if not (hasattr(signal, "aborted") or hasattr(signal, "is_set")):
        return
    global _CANCEL_THREAD
    with _CANCEL_LOCK:
        _CANCEL_WAITS[str(request_id)] = (signal, governor)
        if _CANCEL_THREAD is None or not _CANCEL_THREAD.is_alive():
            _CANCEL_THREAD = threading.Thread(target=_cancel_watcher,
                                              name="resource-cancel-watch", daemon=True)
            _CANCEL_THREAD.start()
    _CANCEL_WAKE.set()


def unregister_cancel(request_id: str) -> None:
    with _CANCEL_LOCK:
        _CANCEL_WAITS.pop(str(request_id), None)


# ---------------------------------------------------------------- 工具分类/失败文案


def tool_source(name: str) -> tuple[str, str]:
    """模型函数名 → (来源, mcp server)。MCP 用 mcp__<server>__<tool> 约定识别。"""
    text = str(name or "")
    if text.startswith("mcp__"):
        server = text[5:].split("__", 1)[0].strip()
        try:
            from core import source_runtime

            found = source_runtime.find_mcp_tool(text)
            if found and str(found[0] or "").strip():
                server = str(found[0]).strip()
        except Exception:  # noqa: BLE001 - 目录不可用时退回名称解析
            pass
        return "mcp", server or "unknown"
    if text.startswith("custom_"):
        return "custom", ""
    return "tlh", ""


def failure_text(exc: BaseException) -> str:
    code = str(getattr(exc, "code", "") or "")
    pool = str(getattr(exc, "pool", "") or "")
    detail = {
        "timeout": "等待资源超时",
        "closed": "资源治理器已关闭",
        "cancelled": "资源申请已取消",
        "busy": "资源暂不可用",
        "paused": "资源授予已暂停",
        "units_exceed_capacity": "请求超过资源池容量",
        "admission_unavailable": "缺少资源准入信息",
    }.get(code, "资源申请失败")
    where = f"（{pool}）" if pool else ""
    text = f"{detail}{where}，工具未执行"
    need = getattr(exc, "resource_bytes", None)
    if isinstance(need, Mapping):
        parts = []
        if int(need.get("ram_bytes") or 0) > 0:
            parts.append(f"内存约 {int(need['ram_bytes']) // (1024 * 1024)} MB")
        if int(need.get("vram_bytes") or 0) > 0:
            parts.append(f"显存约 {int(need['vram_bytes']) // (1024 * 1024)} MB")
        if int(need.get("disk_bytes") or 0) > 0:
            parts.append(f"磁盘约 {int(need['disk_bytes']) // (1024 * 1024)} MB")
        if parts:
            text += "；需要" + "、".join(parts)
            text += "，可等待占用资源的任务结束、减小任务规模，或在控制台核对资源预留后重试"
    return text


def _queue_reason(error: BaseException | None) -> str:
    code = str(getattr(error, "code", "") or "")
    if code == "paused":
        return "paused"
    if code == "closed":
        return "closed"
    if code == "cancelled":
        return "cancelled"
    return "capacity"


# ---------------------------------------------------------------- Executor 钩子


class ResourceExecutorHooks:
    """Executor 混入：线程本地调用上下文、待发事件缓冲与等待时长账本。"""

    resource_governor: Any = None
    resource_timeout_ms: int | None = 120000

    def _init_resource_hooks(self, governor: Any = None, timeout_ms: int | None = 120000) -> None:
        self.resource_governor = governor
        self.resource_timeout_ms = timeout_ms
        self._resource_local = threading.local()
        self._resource_lock = threading.Lock()
        self._resource_events: list[dict[str, Any]] = []
        self._resource_wait_ms = 0

    def begin_resource_call(self, call_id: str, name: str, *, turn_id: str = "",
                            agent_id: str = "root", owner: str = "turn") -> None:
        self._resource_local.call = {
            "call_id": str(call_id or ""), "name": str(name or ""),
            "turn_id": str(turn_id or ""), "agent_id": str(agent_id or "root"),
            "owner": str(owner or "turn"),
        }

    def end_resource_call(self) -> None:
        try:
            del self._resource_local.call
        except AttributeError:
            pass

    def _resource_call(self) -> dict[str, Any] | None:
        return getattr(self._resource_local, "call", None)

    def drain_resource_events(self) -> list[dict[str, Any]]:
        with self._resource_lock:
            out = list(self._resource_events)
            self._resource_events.clear()
        return out

    def take_resource_wait_ms(self) -> int:
        with self._resource_lock:
            value = int(self._resource_wait_ms)
            self._resource_wait_ms = 0
        return value

    def _record_resource_event(self, kind: str, **fields: Any) -> None:
        with self._resource_lock:
            self._resource_events.append({"kind": kind, "fields": fields})

    def _add_resource_wait_ms(self, value: int) -> None:
        if value <= 0:
            return
        with self._resource_lock:
            self._resource_wait_ms = int(self._resource_wait_ms) + int(value)


@contextmanager
def call_context(executor: Any, call_id: str, name: str, *, turn_id: str = "",
                 agent_id: str = "root", owner: str = "turn"):
    """给真实 Executor 设置当前线程的工具调用上下文；测试替身自动跳过。"""
    begin = getattr(executor, "begin_resource_call", None)
    end = getattr(executor, "end_resource_call", None)
    started = callable(begin) and callable(end)
    if started:
        try:
            begin(call_id, name, turn_id=turn_id, agent_id=agent_id, owner=owner)
        except Exception:  # noqa: BLE001 - 事件上下文失败不能挡住工具执行
            started = False
    try:
        yield
    finally:
        if started:
            try:
                end()
            except Exception:  # noqa: BLE001
                pass


def begin_call(executor: Any, call_id: str, name: str, *, turn_id: str = "",
               agent_id: str = "root", owner: str = "turn") -> bool:
    begin = getattr(executor, "begin_resource_call", None)
    if not callable(begin):
        return False
    try:
        begin(call_id, name, turn_id=turn_id, agent_id=agent_id, owner=owner)
        return True
    except Exception:  # noqa: BLE001
        return False


def end_call(executor: Any, started: bool) -> None:
    end = getattr(executor, "end_resource_call", None)
    if not started or not callable(end):
        return
    try:
        end()
    except Exception:  # noqa: BLE001
        pass


def flush_resources(t: Any):
    """主线程取走 Executor 记录的等待时长/资源事件并转成协议事件。"""
    executor = getattr(t, "executor", None)
    take = getattr(executor, "take_resource_wait_ms", None)
    if callable(take):
        try:
            waited = int(take() or 0)
        except Exception:  # noqa: BLE001
            waited = 0
        if waited:
            t._resource_wait_ms = int(getattr(t, "_resource_wait_ms", 0) or 0) + waited
    drain = getattr(executor, "drain_resource_events", None)
    if not callable(drain):
        return
    try:
        records = list(drain() or ())
    except Exception:  # noqa: BLE001
        records = []
    builder = getattr(t, "builder", None)
    if builder is None:
        return
    for record in records:
        cls = _EVENT_TYPES.get(str(record.get("kind") or ""))
        if cls is None:
            continue
        yield builder.emit(cls, **dict(record.get("fields") or {}))


# ---------------------------------------------------------------- 工具租约


def acquire_for(target: Any, tool: str, signal: Any, *,
                args: Mapping[str, Any] | None = None) -> LeaseHandle:
    """执行 runner 前申请工具池租约；失败抛 ResourceGovernorError，由 Executor 转失败。"""
    call = target._resource_call()
    report = bool(call and call.get("name") == tool and call.get("call_id"))
    call_id = str(call.get("call_id") or "") if report else ""
    owner = str(call.get("owner") or "turn") if call else "turn"
    turn_id = str(call.get("turn_id") or "") if call else ""
    agent_id = str(call.get("agent_id") or "root") if call else "root"
    request_id = call_id or ("tool-" + uuid.uuid4().hex[:16])
    source, server = tool_source(tool)
    governor = getattr(target, "resource_governor", None)
    used_governor = governor if governor is not None else resource_runtime.governor()
    timeout = getattr(target, "resource_timeout_ms", None)
    need: dict[str, Any] = {}
    try:
        view = getattr(target, "view", None)
        need = resource_estimates.estimate_tool_bytes(
            tool, args or {}, getattr(view, "workspace", ""),
            getattr(target, "level", ""))
    except Exception:  # noqa: BLE001 - 估算失败只按 0 字节处理，不阻断工具
        need = {}
    ram_bytes = int(need.get("ram_bytes") or 0)
    vram_bytes = int(need.get("vram_bytes") or 0)
    disk_bytes = int(need.get("disk_bytes") or 0)
    resource_runtime.take_wait_ms()
    register_cancel(request_id, signal, used_governor)
    started = time.monotonic()
    lease = None
    error: BaseException | None = None
    try:
        if governor is None:
            lease = resource_runtime.acquire_tool(
                tool, source=source, mcp_server=server, call_id=request_id,
                turn_id=turn_id, agent_id=agent_id, owner=owner, timeout_ms=timeout,
                ram_bytes=ram_bytes, vram_bytes=vram_bytes, disk_bytes=disk_bytes)
        else:
            pool = classify_tool_pool(tool, source=source, mcp_server=server)
            lease = governor.acquire(
                pool, key="", priority=resource_runtime.priority_for(owner),
                turn_id=turn_id, agent_id=agent_id, request_id=request_id,
                timeout_ms=timeout, ram_bytes=ram_bytes, vram_bytes=vram_bytes,
                disk_bytes=disk_bytes)
    except ResourceGovernorError as exc:
        if ram_bytes or vram_bytes or disk_bytes:
            try:
                exc.resource_bytes = {"ram_bytes": ram_bytes, "vram_bytes": vram_bytes,
                                      "disk_bytes": disk_bytes}
            except Exception:  # noqa: BLE001 - 异常对象不可写时保持原错误
                pass
        error = exc
    finally:
        unregister_cancel(request_id)
        elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
    if error is not None:
        target._add_resource_wait_ms(elapsed_ms)
        waited = elapsed_ms if (elapsed_ms > 0 or str(getattr(error, "code", "")) == "timeout") else 0
        if report and waited > 0:
            pool = str(getattr(error, "pool", "") or
                       classify_tool_pool(tool, source=source, mcp_server=server))
            reason = _queue_reason(error)
            target._record_resource_event(
                "tool.state", call_id=call_id, state="waiting_resource", reason=reason,
                resource=pool, position=0)
            target._record_resource_event(
                "resource.queued", request_id=str(getattr(error, "request_id", "") or request_id),
                resource=pool, key=str(getattr(error, "key", "") or ""), reason=reason,
                position=0, tool_call_id=call_id,
                priority=int(resource_runtime.priority_for(owner)))
        raise error
    waited_ms = int(getattr(lease, "waited_ms", 0) or 0)
    target._add_resource_wait_ms(waited_ms)
    try:
        resource_runtime.hold_bucket(lease.pool)
    except Exception:  # noqa: BLE001 - 线程本地登记失败不影响租约
        pass
    if report and waited_ms > 0:
        reason = "capacity"
        target._record_resource_event(
            "tool.state", call_id=call_id, state="waiting_resource", reason=reason,
            resource=lease.pool, position=0)
        target._record_resource_event(
            "resource.queued", request_id=str(getattr(lease, "request_id", "") or request_id),
            resource=lease.pool, key=str(getattr(lease, "key", "") or ""), reason=reason,
            position=0, tool_call_id=call_id,
            priority=int(getattr(lease, "priority", 0) or 0))
        target._record_resource_event(
            "resource.granted", request_id=str(getattr(lease, "request_id", "") or request_id),
            resource=lease.pool, key=str(getattr(lease, "key", "") or ""), wait_ms=waited_ms,
            tool_call_id=call_id, lease=str(getattr(lease, "lease_id", "") or ""))
    return LeaseHandle(lease, used_governor, waited_ms)


def release_for(target: Any, handle: LeaseHandle | None) -> None:
    if handle is None:
        return
    try:
        pool = str(getattr(handle.lease, "pool", "") or "")
    except Exception:  # noqa: BLE001
        pool = ""
    try:
        handle.release()
    finally:
        if pool:
            try:
                resource_runtime.release_bucket(pool)
            except Exception:  # noqa: BLE001
                pass
        waited = resource_runtime.take_wait_ms()
        add_wait = getattr(target, "_add_resource_wait_ms", None)
        if waited and callable(add_wait):
            try:
                add_wait(waited)
            except Exception:  # noqa: BLE001 - 等待账本失败不影响工具结果
                pass


# ---------------------------------------------------------------- 模型槽位


def _model_key(view: Any) -> str:
    text = str(getattr(view, "alias", "") or getattr(view, "role", "") or "default").strip()
    return text or "default"


def _model_timeout(t: Any) -> int | None:
    limits = getattr(t, "limits", None)
    if isinstance(limits, Mapping):
        raw = limits.get("model_resource_timeout_ms", limits.get("resource_timeout_ms"))
        if raw is not None:
            try:
                return max(1, int(raw))
            except (TypeError, ValueError):
                return None
    return None


def _add_signal_wait(t: Any, started: float) -> int:
    waited = max(0, int((time.monotonic() - started) * 1000))
    if waited:
        t._resource_wait_ms = int(getattr(t, "_resource_wait_ms", 0) or 0) + waited
    return waited


def acquire_model_stream(t: Any, *, agent_id: str | None = None, owner: str = "turn"):
    """生成器：需要排队时先发 queued，授予后发 granted，最终返回 LeaseHandle。"""
    key = _model_key(getattr(t, "view", None))
    governor = resource_runtime.governor()
    request_id = "model-" + uuid.uuid4().hex[:16]
    priority = resource_runtime.priority_for(owner)
    agent = str(agent_id or ROOT_AGENT)
    turn_id = str(getattr(t, "turn", "") or "")
    try:
        lease = governor.try_acquire(
            "model", key=key, units=1, priority=priority, turn_id=turn_id,
            agent_id=agent, request_id=request_id)
    except AcquireUnavailable as exc:
        code = str(getattr(exc, "code", "") or "")
        if code not in ("busy", "paused"):
            raise
        request_id = str(getattr(exc, "request_id", "") or request_id)
        reason = "paused" if code == "paused" else "capacity"
    except ResourceGovernorError:
        raise
    else:
        return LeaseHandle(lease, governor, 0)
    builder = getattr(t, "builder", None)
    if builder is not None:
        yield builder.emit(
            V2.ResourceQueued, agent_id=agent, request_id=request_id, resource="model",
            key=key, reason=reason, position=0, tool_call_id="", priority=int(priority))
    register_cancel(request_id, getattr(t, "signal", None), governor)
    started = time.monotonic()
    try:
        lease = resource_runtime.acquire_model(
            key, turn_id=turn_id, agent_id=agent, owner=owner,
            timeout_ms=_model_timeout(t), request_id=request_id)
    finally:
        unregister_cancel(request_id)
        waited_ms = _add_signal_wait(t, started)
    handle = LeaseHandle(lease, governor,
                         max(int(getattr(lease, "waited_ms", 0) or 0), waited_ms))
    try:
        if builder is not None:
            yield builder.emit(
                V2.ResourceGranted, agent_id=agent,
                request_id=str(getattr(lease, "request_id", "") or request_id),
                resource="model", key=key, wait_ms=handle.waited_ms,
                tool_call_id="", lease=str(getattr(lease, "lease_id", "") or ""))
    except BaseException:
        handle.release()
        raise
    return handle


def run_model_acquire(t: Any, *, agent_id: str | None = None,
                      owner: str = "turn") -> tuple[list[Any], LeaseHandle | None, Any]:
    """同步驱动模型申请生成器，返回 (已产生事件, 租约句柄, 异常)。"""
    events: list[Any] = []
    generator = acquire_model_stream(t, agent_id=agent_id, owner=owner)
    try:
        while True:
            events.append(next(generator))
    except StopIteration as stop:
        return events, stop.value, None
    except Exception as exc:  # noqa: BLE001 - 模型槽位不可用时由调用方降级
        return events, None, exc


def release_model(handle: LeaseHandle | None) -> None:
    if handle is not None:
        handle.release()


def model_acquire_failure(t: Any, exc: BaseException, answer: str = "", reasoning: str = ""):
    """主循环模型槽位申请失败的统一收尾（取消走 abort，其它走 error）。"""
    from agent.loop import _fail, _finish_abort
    from agent.loop_v2 import finish_extras

    extras = finish_extras(t)
    if is_aborted(getattr(t, "signal", None)):
        yield from _finish_abort(
            t.builder, t.session, t.turn, answer, reasoning, "", getattr(t, "usage", None),
            getattr(t, "timing", None), created=getattr(t, "created", None), extras=extras)
    else:
        yield from _fail(
            t.builder, t.session, t.turn, "resource_unavailable", str(exc),
            getattr(t, "error_id_factory", None), getattr(t, "usage", None),
            getattr(t, "timing", None), extras=extras)
