# -*- coding: utf-8 -*-
"""进程内线程安全的资源治理器纯内核（系统重构设计 §16.1 / §17.1）。
只做准入/排队/租约/可观察状态，不读写配置、不执行工具、不持久化、不累计 active_ms。
工具池 read/network/exec/heavy/background/storage 为全局容量（初始 4/4/2/1/2/2）；模型槽位用
pool="model" + 实例 key（空值归一为 default，每实例默认 1）；MCP 用 pool="mcp:<id>"（每 server 默认 1）。
优先级：续轮 4 > 新回合 3 > worker 2 > 后台/定时 1 > 下载/安装 0，同优先级 FIFO；队首
不满足时后面的请求不插队。不能抢占已授予租约；未知资源池显式拒绝；release 幂等。
cancel_all/close 只移除排队请求，已授予租约须由持有方释放。等待不计入 active_ms。
probe 可注入（返回 ResourceInfo/映射/None）；探测不到 RAM 或可用内存过低时未显式配置
的工具池用保守并发（read/network 2、exec 1、heavy 1、模型 1、MCP 1）；VRAM/磁盘缺失
只影响对应可选准入。
"""
from __future__ import annotations
import math, os, shutil, threading, time, uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
PRIORITY_DOWNLOAD, PRIORITY_BACKGROUND, PRIORITY_WORKER = 0, 1, 2
PRIORITY_NEW_TURN, PRIORITY_CONTINUATION = 3, 4
DEFAULT_PRIORITY = PRIORITY_NEW_TURN
PRIORITY_NAMES = {0: "download", 1: "background", 2: "worker", 3: "turn", 4: "continue"}
_PRIORITY_ALIASES = {"download": 0, "install": 0, "background": 1, "scheduled": 1,
                     "worker": 2, "subagent": 2, "turn": 3, "new_turn": 3,
                     "continue": 4, "continuation": 4, "resume": 4}
TOOL_POOLS = ("read", "network", "exec", "heavy", "background", "storage")
_TOOL_POOL_SET = frozenset(TOOL_POOLS)
DEFAULT_TOOL_CAPACITIES = {"read": 4, "network": 4, "exec": 2, "heavy": 1, "background": 2, "storage": 2}
CONSERVATIVE_TOOL_CAPACITIES = {"read": 2, "network": 2, "exec": 1, "heavy": 1, "background": 1, "storage": 1}
DEFAULT_MODEL_CAPACITY, DEFAULT_MCP_CAPACITY = 1, 1
MCP_PREFIX, DEFAULT_TOOL_POOL = "mcp:", "heavy"
_GIB, _MIB = 1024 ** 3, 1024 ** 2
LOW_MEMORY_BYTES = 2 * _GIB
RAM_RESERVE_MIN, RAM_RESERVE_MAX = 1 * _GIB, 8 * _GIB
VRAM_RESERVE_MIN, VRAM_RESERVE_MAX = 512 * _MIB, 2 * _GIB
DISK_RESERVE_MIN = 2 * _GIB
READ_TOOLS = frozenset("list_dir read_file glob grep search_codebase search_text list_checkpoints "
                       "diff_view system_info get_time env_info view_image recall_context "
                       "list_jobs read_output watch git_inspect".split())
NETWORK_TOOLS = frozenset("web_search web_fetch http_request http_local download_file".split())
EXEC_TOOLS = frozenset("run_command run_command_bg run_python run_tests "
                       "run_in_background stop_background".split())
_INFO_KEYS = ("ram_total", "ram_available", "vram_total", "vram_available", "disk_total",
              "disk_available")
_LEASE_FIELDS = ("lease_id", "pool", "key", "units", "priority", "turn_id", "agent_id",
                 "request_id", "acquired_at", "waited_ms", "ram_bytes", "vram_bytes",
                 "disk_bytes")
def _int_value(value: Any, message: str) -> int:
    if isinstance(value, bool):
        raise ValueError(message)
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(message) from exc
def normalize_priority(value: Any) -> int:
    if value is None:
        return DEFAULT_PRIORITY
    if isinstance(value, bool):
        raise ValueError("非法优先级")
    if isinstance(value, int):
        return max(PRIORITY_DOWNLOAD, min(PRIORITY_CONTINUATION, value))
    text = str(value).strip().lower()
    if text in _PRIORITY_ALIASES:
        return _PRIORITY_ALIASES[text]
    return max(PRIORITY_DOWNLOAD, min(PRIORITY_CONTINUATION,
                                       _int_value(text, f"未知优先级：{value!r}")))
def mcp_pool(server_id: Any) -> str:
    return MCP_PREFIX + (str(server_id or "").strip() or "unknown")
def classify_tool_pool(tool_name: Any, *, source: str = "tlh", mcp_server: str = "") -> str:
    src, server = str(source or "tlh").strip().lower(), str(mcp_server or "").strip()
    if src == "mcp" or server:
        return mcp_pool(server)
    name = str(tool_name or "").strip()
    if src not in ("tlh", ""):
        return DEFAULT_TOOL_POOL
    if name in READ_TOOLS:
        return "read"
    if name in NETWORK_TOOLS:
        return "network"
    return "exec" if name in EXEC_TOOLS else DEFAULT_TOOL_POOL
pool_for_tool = classify_tool_pool
def _check_units(value: Any) -> int:
    number = _int_value(value, "units 必须为正整数")
    if number < 1:
        raise ValueError("units 必须为正整数")
    return number
def _check_non_negative(value: Any, name: str) -> int:
    number = _int_value(value if value is not None else 0, f"{name} 必须为非负整数")
    if number < 0:
        raise ValueError(f"{name} 必须为非负整数")
    return number
def _normalize_timeout(value: Any) -> tuple[float | None, float | None]:
    if value is None:
        return None, None
    if isinstance(value, bool):
        raise ValueError("timeout_ms 必须为非负数")
    try:
        ms = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("timeout_ms 必须为非负数") from exc
    if math.isnan(ms) or ms < 0:
        raise ValueError("timeout_ms 必须为非负数")
    return (None, None) if math.isinf(ms) else (ms / 1000.0, ms)
@dataclass(frozen=True)
class ResourceInfo:
    ram_total: int | None = None; ram_available: int | None = None
    vram_total: int | None = None; vram_available: int | None = None
    disk_total: int | None = None; disk_available: int | None = None
    source: str = ""
def _opt_bytes(value: Any) -> int | None:
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None
def _coerce_info(value: Any) -> ResourceInfo | None:
    if isinstance(value, ResourceInfo):
        return value
    if not isinstance(value, Mapping):
        return None
    data = {key: _opt_bytes(value.get(key)) for key in _INFO_KEYS}
    data["source"] = str(value.get("source") or "")
    return ResourceInfo(**data)
def _read_memory_bytes() -> tuple[int | None, int | None]:
    if os.name == "nt":
        try:
            import ctypes
            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile",ctypes.c_ulonglong),("ullAvailPageFile",ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            status = _MemoryStatusEx()
            status.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None, None
            return int(status.ullTotalPhys), int(status.ullAvailPhys)
        except Exception:  # noqa: BLE001 - 探测失败回退保守并发
            return None, None
    try:
        page = int(os.sysconf("SC_PAGE_SIZE"))
        return int(os.sysconf("SC_PHYS_PAGES")) * page, int(os.sysconf("SC_AVPHYS_PAGES")) * page
    except (AttributeError, OSError, ValueError):
        return None, None
def default_probe(disk_path: str | os.PathLike[str] | None = None) -> ResourceInfo:
    ram_total, ram_available = _read_memory_bytes()
    disk_total = disk_available = None
    try:
        usage = shutil.disk_usage(os.fspath(disk_path) if disk_path is not None else os.getcwd())
        disk_total, disk_available = int(usage.total), int(usage.free)
    except OSError:
        pass
    return ResourceInfo(ram_total=ram_total, ram_available=ram_available,
                        disk_total=disk_total, disk_available=disk_available,
                        source="windows-stdlib" if os.name == "nt" else "posix-stdlib")
@dataclass(frozen=True)
class Lease:
    lease_id: str; pool: str; key: str; units: int; priority: int
    turn_id: str = ""; agent_id: str = ""; request_id: str = ""
    acquired_at: float = 0.0; waited_ms: int = 0
    ram_bytes: int = 0; vram_bytes: int = 0; disk_bytes: int = 0
    @property
    def priority_name(self) -> str: return PRIORITY_NAMES.get(self.priority, str(self.priority))
    def to_dict(self) -> dict[str, Any]:
        data = {name: getattr(self, name) for name in _LEASE_FIELDS}
        data["priority_name"] = self.priority_name
        return data
class ResourceGovernorError(Exception):
    def __init__(self, message: str = "", *, code: str = "error", pool: str = "",
                 key: str = "", request_id: str = ""):
        super().__init__(message)
        self.code, self.pool, self.key = code, pool, key
        self.request_id = request_id
class UnknownPoolError(ResourceGovernorError):
    def __init__(self, pool: str = "", key: str = "") -> None:
        super().__init__(f"未知资源池：{pool}", code="unknown_pool", pool=pool, key=key)
class AcquireUnavailable(ResourceGovernorError): pass
class AcquireTimeout(ResourceGovernorError): pass
class AcquireCancelled(ResourceGovernorError): pass
class GovernorClosedError(ResourceGovernorError): pass
class DuplicateRequestError(ResourceGovernorError): pass
@dataclass
class _Waiter:
    request_id: str; pool: str; key: str; bucket: str; units: int; priority: int
    turn_id: str; agent_id: str; seq: int; queued_at: float; queued_mono: float
    timeout_ms: float | None; ram_bytes: int = 0; vram_bytes: int = 0; disk_bytes: int = 0
    lease: Lease | None = None; error: ResourceGovernorError | None = None
@dataclass
class _PoolState:
    bucket: str; pool: str; key: str; used: int = 0
    queue: list[_Waiter] = field(default_factory=list)
@dataclass
class _LeaseRecord:
    lease: Lease; state: _PoolState
class ResourceGovernor:
    def __init__(self, *, capacities: Mapping[str, Any] | None = None, probe: Any = None,
                 ram_reserve: Any = None, vram_reserve: Any = None, disk_reserve: Any = None,
                 disk_path: str | os.PathLike[str] | None = None,
                 model_capacity: Any = DEFAULT_MODEL_CAPACITY,
                 mcp_capacity: Any = DEFAULT_MCP_CAPACITY,
                 conservative_on_probe_failure: bool = True) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._probe, self._disk_path = probe, disk_path
        self._ram_reserve = (None if ram_reserve is None
                             else _check_non_negative(ram_reserve, "ram_reserve"))
        self._vram_reserve = (None if vram_reserve is None
                              else _check_non_negative(vram_reserve, "vram_reserve"))
        self._disk_reserve = (None if disk_reserve is None
                              else _check_non_negative(disk_reserve, "disk_reserve"))
        info, probe_error = self._run_probe()
        self._info, self._probe_error = info, probe_error
        ram_known = bool(info is not None and info.ram_available is not None)
        low_memory = bool(ram_known and info.ram_available < LOW_MEMORY_BYTES)
        self._resource_detected = ram_known
        self._conservative = bool(conservative_on_probe_failure and (not ram_known or low_memory))
        base = CONSERVATIVE_TOOL_CAPACITIES if self._conservative else DEFAULT_TOOL_CAPACITIES
        self._capacities: dict[str, int] = dict(base)
        self._capacities["model"] = _check_non_negative(model_capacity, "capacity")
        self._capacities["mcp"] = _check_non_negative(mcp_capacity, "capacity")
        if capacities is not None:
            if not isinstance(capacities, Mapping):
                raise ValueError("capacities 必须是映射")
            for raw_key, raw_value in capacities.items():
                self._capacities[self._capacity_config_key(raw_key)] = _check_non_negative(
                    raw_value, "capacity")
        self._closed = self._paused = False
        self._pause_reason, self._seq = "", 0
        self._pools: dict[str, _PoolState] = {}
        self._waiters_by_request: dict[str, _Waiter] = {}
        self._requests: set[str] = set()
        self._leases: dict[str, _LeaseRecord] = {}
        self._admitted = {"ram": 0, "vram": 0, "disk": 0}
        for name in TOOL_POOLS:
            self._ensure_pool_locked(name, "")
        for config_key in list(self._capacities):
            if config_key.startswith("model:"):
                self._ensure_pool_locked("model", config_key[6:])
            elif config_key.startswith("mcp:") and config_key != "mcp":
                self._ensure_pool_locked(config_key, "")
    def _run_probe(self) -> tuple[ResourceInfo | None, str]:
        target = self._probe
        if target is None:
            probe_fn = lambda: default_probe(self._disk_path)  # noqa: E731
        else:
            probe_fn = target if callable(target) else getattr(target, "probe", None)
        if not callable(probe_fn):
            return None, "ProbeNotCallable"
        try:
            info = _coerce_info(probe_fn())
        except Exception as exc:  # noqa: BLE001 - 探测失败必须回退
            return None, type(exc).__name__
        return (info, "") if info is not None else (None, "UnrecognizedProbeResult")
    @staticmethod
    def _capacity_config_key(raw: Any) -> str:
        text = str(raw if raw is not None else "").strip(); low = text.lower()
        if low in _TOOL_POOL_SET or low in ("model", "mcp"): return low
        for prefix in ("model:", "mcp:"):
            if low.startswith(prefix) and text[len(prefix):].strip():
                return prefix + text[len(prefix):].strip()
        raise ValueError(f"未知容量配置项：{raw!r}")
    def _reserves_locked(self) -> dict[str, int]:
        info = self._info
        ram = (self._ram_reserve if self._ram_reserve is not None else
               (max(RAM_RESERVE_MIN, min(RAM_RESERVE_MAX, int(info.ram_total * 0.10)))
                if info is not None and info.ram_total is not None else RAM_RESERVE_MIN))
        vram = (self._vram_reserve if self._vram_reserve is not None else
                (max(VRAM_RESERVE_MIN, min(VRAM_RESERVE_MAX, int(info.vram_total * 0.05)))
                 if info is not None and info.vram_total is not None else VRAM_RESERVE_MIN))
        disk = (self._disk_reserve if self._disk_reserve is not None else
                (max(DISK_RESERVE_MIN, int(info.disk_total * 0.05))
                 if info is not None and info.disk_total is not None else DISK_RESERVE_MIN))
        return {"ram": ram, "vram": vram, "disk": disk}
    def _admission_check_locked(self, waiter: _Waiter) -> tuple[str, str]:
        info, reserves = self._info, self._reserves_locked()
        blocked: list[str] = []
        for kind in ("ram", "vram", "disk"):
            need = getattr(waiter, kind + "_bytes")
            if need <= 0:
                continue
            available = getattr(info, kind + "_available", None) if info is not None else None
            if available is None:
                return "unknown", kind
            if int(available) - reserves[kind] - self._admitted[kind] < need:
                blocked.append(kind)
        return ("wait", "+".join(blocked)) if blocked else ("ok", "")
    def _normalize_pool(self, pool: Any, key: Any) -> tuple[str, str]:
        raw, raw_key = str(pool if pool is not None else "").strip(), str(key or "").strip()
        low = raw.lower()
        if low == "model": return "model", raw_key or "default"
        if low.startswith("model:") and raw[6:].strip():
            suffix = raw[6:].strip()
            if raw_key and raw_key != suffix: raise ValueError("pool 里的 model 实例 key 与 key 参数冲突")
            return "model", suffix
        if low.startswith("mcp:") and raw[4:].strip(): return "mcp:" + raw[4:].strip(), raw_key
        if low in _TOOL_POOL_SET: return low, raw_key
        raise UnknownPoolError(raw, raw_key)
    @staticmethod
    def _bucket_id(pool: str, key: str) -> str:
        return f"model:{key}" if pool == "model" else pool
    def _ensure_pool_locked(self, pool: str, key: str) -> _PoolState:
        bucket = self._bucket_id(pool, key)
        state = self._pools.get(bucket)
        if state is None:
            state = _PoolState(bucket=bucket, pool=pool, key=key if pool == "model" else "")
            self._pools[bucket] = state
        return state
    def _capacity_locked(self, pool: str, key: str) -> int:
        if pool == "model": return self._capacities.get("model:" + key, self._capacities["model"])
        if pool.startswith("mcp:"): return self._capacities.get(pool, self._capacities["mcp"])
        return self._capacities[pool]
    def set_capacity(self, pool: str, capacity: Any, key: str = "") -> int:
        value = _check_non_negative(capacity, "capacity")
        raw, raw_key = str(pool if pool is not None else "").strip(), str(key or "").strip()
        low = raw.lower()
        ensure: tuple[str, str] | None = None
        if low == "model":
            config_key = "model:" + raw_key if raw_key else "model"
            ensure = ("model", raw_key) if raw_key else None
        elif low.startswith("model:") and raw[6:].strip():
            suffix = raw[6:].strip()
            if raw_key and raw_key != suffix:
                raise ValueError("pool 里的 model 实例 key 与 key 参数冲突")
            config_key, ensure = "model:" + suffix, ("model", suffix)
        elif low == "mcp":
            config_key = "mcp:" + raw_key if raw_key else "mcp"
            ensure = (config_key, "") if raw_key else None
        elif low.startswith("mcp:") and raw[4:].strip():
            config_key, ensure = "mcp:" + raw[4:].strip(), ("mcp:" + raw[4:].strip(), "")
        elif low in _TOOL_POOL_SET:
            config_key, ensure = low, (low, "")
        else:
            raise UnknownPoolError(raw, raw_key)
        with self._cond:
            self._capacities[config_key] = value
            if ensure is not None:
                self._ensure_pool_locked(*ensure)
            self._dispatch_locked()
            self._cond.notify_all()
        return value
    def _insert_queue_locked(self, state: _PoolState, waiter: _Waiter) -> None:
        for index, other in enumerate(state.queue):
            if (waiter.priority, -waiter.seq) > (other.priority, -other.seq):
                state.queue.insert(index, waiter); return
        state.queue.append(waiter)
    def _finish_waiter_locked(self, waiter: _Waiter, error: ResourceGovernorError) -> None:
        self._waiters_by_request.pop(waiter.request_id, None)
        self._requests.discard(waiter.request_id)
        waiter.error = error
    def _remove_waiter_locked(self, state: _PoolState, waiter: _Waiter) -> bool:
        for index, other in enumerate(state.queue):
            if other is waiter:
                state.queue.pop(index)
                self._waiters_by_request.pop(waiter.request_id, None)
                self._requests.discard(waiter.request_id)
                return True
        return False
    def _waiter_reason_locked(self, state: _PoolState, waiter: _Waiter) -> str:
        if self._closed: return "closed"
        reasons: list[str] = []
        if self._paused: reasons.append("paused")
        if state.used + waiter.units > self._capacity_locked(state.pool, state.key): reasons += ["capacity"]
        status, why = self._admission_check_locked(waiter)
        if status == "unknown": reasons.append("admission_unavailable")
        elif status == "wait": reasons.extend(why.split("+"))
        if reasons: return "+".join(reasons)
        return "ahead" if state.queue and state.queue[0] is not waiter else "waiting"
    def _grant_locked(self, state: _PoolState, waiter: _Waiter) -> Lease:
        lease = Lease(lease_id="lease-" + uuid.uuid4().hex, pool=waiter.pool, key=waiter.key,
                      units=waiter.units, priority=waiter.priority, turn_id=waiter.turn_id,
                      agent_id=waiter.agent_id, request_id=waiter.request_id, acquired_at=time.time(),
                      waited_ms=max(0, int((time.monotonic() - waiter.queued_mono) * 1000)),
                      ram_bytes=waiter.ram_bytes, vram_bytes=waiter.vram_bytes, disk_bytes=waiter.disk_bytes)
        state.used += waiter.units
        for kind in ("ram", "vram", "disk"): self._admitted[kind] += getattr(waiter, kind + "_bytes")
        self._leases[lease.lease_id] = _LeaseRecord(lease=lease, state=state)
        self._waiters_by_request.pop(waiter.request_id, None)
        waiter.lease = lease
        return lease
    def _dispatch_locked(self) -> int:
        if self._closed or self._paused: return 0
        granted, changed = 0, False
        for state in self._pools.values():
            while state.queue:
                waiter, cap = state.queue[0], self._capacity_locked(state.pool, state.key)
                if waiter.units > cap:
                    state.queue.pop(0)
                    self._finish_waiter_locked(waiter, AcquireUnavailable(
                        f"请求单位超过池容量：{state.bucket}", code="units_exceed_capacity",
                        pool=waiter.pool, key=waiter.key, request_id=waiter.request_id))
                    changed = True
                elif state.used + waiter.units > cap: break
                else:
                    status, why = self._admission_check_locked(waiter)
                    if status == "unknown":
                        state.queue.pop(0)
                        self._finish_waiter_locked(waiter, AcquireUnavailable(
                            f"缺少资源探测信息，无法准入：{why}", code="admission_unavailable",
                            pool=waiter.pool, key=waiter.key, request_id=waiter.request_id))
                        changed = True
                    elif status == "wait": break
                    else:
                        state.queue.pop(0); self._grant_locked(state, waiter)
                        granted, changed = granted + 1, True
        if changed: self._cond.notify_all()
        return granted
    def _enqueue_locked(self, pool: Any, key: Any, units: int, priority: int,
                        turn_id: str, agent_id: str, request_id: Any,
                        timeout_ms: float | None, ram: int, vram: int, disk: int,
                        reject_paused: bool = False) -> tuple[_PoolState, _Waiter]:
        if self._closed:
            raise GovernorClosedError("资源治理器已关闭", pool=str(pool), key=str(key),
                                      request_id=str(request_id or ""))
        pool_name, pool_key = self._normalize_pool(pool, key)
        if reject_paused and self._paused:
            raise AcquireUnavailable("资源治理器已暂停授予", code="paused", pool=pool_name,
                                     key=pool_key, request_id=str(request_id or ""))
        raw_rid = str(request_id or "").strip()
        if raw_rid and raw_rid in self._requests:
            raise DuplicateRequestError(f"request_id 正在使用：{raw_rid}",
                                        code="duplicate_request", pool=pool_name,
                                        key=pool_key, request_id=raw_rid)
        state = self._ensure_pool_locked(pool_name, pool_key)
        cap = self._capacity_locked(pool_name, pool_key)
        if units > cap:
            raise AcquireUnavailable(f"请求单位超过池容量：{state.bucket}",
                                     code="units_exceed_capacity", pool=pool_name, key=pool_key,
                                     request_id=raw_rid)
        rid = raw_rid or "req-" + uuid.uuid4().hex
        new_waiter = _Waiter(rid, pool_name, pool_key, state.bucket, units, priority, turn_id,
                             agent_id, self._seq, time.time(), time.monotonic(), timeout_ms,
                             ram, vram, disk)
        status, why = self._admission_check_locked(new_waiter)
        if status == "unknown":
            raise AcquireUnavailable(f"缺少资源探测信息，无法准入：{why}",
                                     code="admission_unavailable", pool=pool_name,
                                     key=pool_key, request_id=rid)
        self._requests.add(rid); self._seq += 1; new_waiter.seq = self._seq
        self._waiters_by_request[rid] = new_waiter
        self._insert_queue_locked(state, new_waiter)
        self._dispatch_locked()
        return state, new_waiter
    def acquire(self, pool: str, key: str = "", units: Any = 1,
                priority: Any = DEFAULT_PRIORITY, turn_id: str = "", agent_id: str = "",
                request_id: str = "", timeout_ms: Any = None, *, ram_bytes: Any = 0,
                vram_bytes: Any = 0, disk_bytes: Any = 0) -> Lease:
        units_value, priority_value = _check_units(units), normalize_priority(priority)
        timeout_seconds, timeout_display = _normalize_timeout(timeout_ms)
        ram, vram, disk = (_check_non_negative(ram_bytes, "ram_bytes"),
                           _check_non_negative(vram_bytes, "vram_bytes"),
                           _check_non_negative(disk_bytes, "disk_bytes"))
        with self._cond:
            deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds
            state, waiter = self._enqueue_locked(
                pool, key, units_value, priority_value, str(turn_id or ""),
                str(agent_id or ""), request_id, timeout_display, ram, vram, disk)
            while True:
                if waiter.lease is not None: return waiter.lease
                if waiter.error is not None: raise waiter.error
                if deadline is None: self._cond.wait(); continue
                remaining = deadline - time.monotonic()
                if remaining > 0: self._cond.wait(remaining); continue
                if self._remove_waiter_locked(state, waiter):
                    self._dispatch_locked(); self._cond.notify_all()
                raise AcquireTimeout(f"申请 {state.bucket} 超时：{timeout_display}ms", code="timeout",
                                     pool=waiter.pool, key=waiter.key, request_id=waiter.request_id)
    def try_acquire(self, pool: str, key: str = "", units: Any = 1,
                    priority: Any = DEFAULT_PRIORITY, turn_id: str = "",
                    agent_id: str = "", request_id: str = "", *, ram_bytes: Any = 0,
                    vram_bytes: Any = 0, disk_bytes: Any = 0) -> Lease:
        units_value, priority_value = _check_units(units), normalize_priority(priority)
        ram, vram, disk = (_check_non_negative(ram_bytes, "ram_bytes"),
                           _check_non_negative(vram_bytes, "vram_bytes"),
                           _check_non_negative(disk_bytes, "disk_bytes"))
        with self._cond:
            state, waiter = self._enqueue_locked(
                pool, key, units_value, priority_value, str(turn_id or ""),
                str(agent_id or ""), request_id, None, ram, vram, disk, reject_paused=True)
            if waiter.lease is not None: return waiter.lease
            if waiter.error is not None: raise waiter.error
            reason = self._waiter_reason_locked(state, waiter)
            self._remove_waiter_locked(state, waiter)
            self._dispatch_locked(); self._cond.notify_all()
            raise AcquireUnavailable(f"资源暂不可用：{state.bucket}（{reason}）", code="busy",
                                     pool=waiter.pool, key=waiter.key,
                                     request_id=waiter.request_id)
    def release(self, lease: Lease | str) -> bool:
        lease_id = getattr(lease, "lease_id", lease if isinstance(lease, str) else "")
        if not lease_id: return False
        with self._cond:
            record = self._leases.pop(lease_id, None)
            if record is None: return False
            stored, state = record.lease, record.state
            state.used = max(0, state.used - stored.units)
            for kind in ("ram", "vram", "disk"): self._admitted[kind] = max(
                0, self._admitted[kind] - getattr(stored, kind + "_bytes"))
            self._requests.discard(stored.request_id)
            self._dispatch_locked(); self._cond.notify_all()
            return True
    def cancel(self, request_id: str, reason: str = "") -> bool:
        rid = str(request_id or "").strip()
        with self._cond:
            waiter = self._waiters_by_request.get(rid)
            state = self._pools.get(waiter.bucket) if waiter is not None else None
            if waiter is None or state is None or not self._remove_waiter_locked(state, waiter): return False
            waiter.error = AcquireCancelled(
                f"排队请求已取消：{rid}", code="cancelled", pool=waiter.pool, key=waiter.key,
                request_id=rid)
            self._dispatch_locked(); self._cond.notify_all()
            return True
    cancel_request = cancel
    def _cancel_queued_locked(self, reason: str, *, closed: bool) -> int:
        removed = 0
        for state in self._pools.values():
            for waiter in state.queue:
                cls = GovernorClosedError if closed else AcquireCancelled
                msg = "资源治理器已关闭" if closed else f"排队请求已取消：{waiter.request_id}"
                waiter.error = cls(msg, code="closed" if closed else "cancelled",
                                   pool=waiter.pool, key=waiter.key, request_id=waiter.request_id)
                self._requests.discard(waiter.request_id); removed += 1
            state.queue.clear()
        self._waiters_by_request.clear()
        return removed
    def cancel_all(self, reason: str = "") -> int:
        with self._cond:
            removed = self._cancel_queued_locked(reason, closed=False)
            self._cond.notify_all(); return removed
    def close(self) -> int:
        with self._cond:
            if self._closed: return 0
            self._closed = True
            removed = self._cancel_queued_locked("closed", closed=True)
            self._cond.notify_all(); return removed
    def pause(self, reason: str = "") -> None:
        with self._cond: self._paused, self._pause_reason = True, str(reason or "")
    def resume(self) -> int:
        with self._cond:
            self._paused, self._pause_reason = False, ""
            granted = self._dispatch_locked(); self._cond.notify_all(); return granted
    def _resources_locked(self) -> dict[str, Any]:
        info, reserves = self._info, self._reserves_locked()
        result: dict[str, Any] = {
            "detected": self._resource_detected,
            "source": info.source if info is not None else "",
            "probe_error": self._probe_error, "reserves": reserves}
        for kind in ("ram", "vram", "disk"):
            total = getattr(info, kind + "_total", None) if info is not None else None
            available = getattr(info, kind + "_available", None) if info is not None else None
            known = available is not None
            result[kind] = {"known": known, "total": total, "available": available,
                            "reserve": reserves[kind], "admitted": self._admitted[kind],
                            "usable": (int(available) - reserves[kind]
                                       - self._admitted[kind]) if known else None}
        return result
    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            now_mono = time.monotonic()
            lease_counts: dict[str, int] = {}
            for record in self._leases.values():
                lease_counts[record.state.bucket] = lease_counts.get(record.state.bucket, 0) + 1
            pools: dict[str, Any] = {}
            waiting: list[dict[str, Any]] = []
            for bucket in sorted(self._pools):
                state = self._pools[bucket]
                cap = self._capacity_locked(state.pool, state.key)
                for position, waiter in enumerate(state.queue, 1):
                    waiting.append({
                        "bucket": bucket, "pool": waiter.pool, "key": waiter.key,
                        "position": position, "reason": self._waiter_reason_locked(state, waiter),
                        "request_id": waiter.request_id, "units": waiter.units,
                        "priority": waiter.priority,
                        "priority_name": PRIORITY_NAMES.get(waiter.priority, str(waiter.priority)),
                        "turn_id": waiter.turn_id, "agent_id": waiter.agent_id,
                        "queued_at": waiter.queued_at,
                        "waited_ms": max(0, int((now_mono - waiter.queued_mono) * 1000)),
                        "timeout_ms": waiter.timeout_ms, "ram_bytes": waiter.ram_bytes,
                        "vram_bytes": waiter.vram_bytes, "disk_bytes": waiter.disk_bytes})
                pools[bucket] = {
                    "pool": state.pool, "key": state.key, "capacity": cap,
                    "used": state.used, "available": max(0, cap - state.used),
                    "waiting": len(state.queue), "leases": lease_counts.get(bucket, 0),
                    "queue": [waiter.request_id for waiter in state.queue]}
            leases = []
            for record in sorted(self._leases.values(),
                                 key=lambda item: (item.lease.acquired_at, item.lease.lease_id)):
                item = record.lease.to_dict()
                item["bucket"] = record.state.bucket
                leases.append(item)
            return {
                "closed": self._closed, "paused": self._paused,
                "pause_reason": self._pause_reason, "conservative": self._conservative,
                "detected": self._resource_detected, "probe_error": self._probe_error,
                "capacity_defaults": {"model": self._capacities["model"],
                                      "mcp": self._capacities["mcp"]},
                "pools": pools, "waiting": waiting, "leases": leases,
                "resources": self._resources_locked(),
                "summary": {"leases": len(leases), "waiting": len(waiting),
                            "used_units": sum(state.used for state in self._pools.values()),
                            "buckets": len(pools)}}
