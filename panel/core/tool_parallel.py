# -*- coding: utf-8 -*-
"""工具并发策略与有序执行器（系统重构设计 §13.6/§13.7）。

保守策略分两层：

1. 外层信任档位（只从卡片 ``trust`` / ``trust_base`` 经 view 推导，不新建配置键）：
   - T1 / T2 关闭并发（并发 1，仍走原串行路径）；
   - T3 最多 2 个槽位，T4 最多 4 个槽位；
   - ``custom`` 跟随 ``trust_base``，缺失/非法基准一律关闭；
   - 旧测试夹具里的 ``standard`` 等非 T 档值按旧逻辑兼容（使用调用方传入的
     ``max_workers``，缺省 2），生产 view 的档位已归一为 t1–t4/custom。
2. 工具与来源限制：
   - 只读类（Governor 池 read/network）且声明 ``parallel-read`` / ``parallel-safe``
     的 TLH 工具才可进入并发；写类、重型/执行类、MCP、自建/外部来源一律 serial；
   - 每工具最多 2 个并发（read 类，写/重型为 1），每来源也有上限；重型工具实际
     执行时仍由 executor 经 ResourceGovernor 的 heavy 池（或 MCP 每 server 池）拿租约；
   - 未知属性、MCP、自建/外部工具默认 serial，任意只读声明不会自动并发。

满足条件才交给线程池执行，结果按原调用顺序返回；任何一条不满足就返回 ``None``，
由调用方走原来的串行路径。这里不处理预算、审批票据、取消和事件落库，那些仍由
loop/executor 主流程按确定顺序结算。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

from core.resource_governor import classify_tool_pool
from tools_catalog_new import NEW_TOOL_PARALLEL
from tools_catalog_office import OFFICE_TOOL_PARALLEL

PARALLEL_READ = "parallel-read"
PARALLEL_SAFE = "parallel-safe"
SERIAL = "serial"
PARALLEL_ATTRS = frozenset({PARALLEL_READ, PARALLEL_SAFE})
DEFAULT_MAX_WORKERS = 2
MAX_WORKERS = 4

# 信任档位 → 并发槽位上限；T1/T2 关闭，T3 有限（2），T4 上限 4（与 MAX_WORKERS 一致）。
TRUST_PARALLEL_CAPS = {"t1": 0, "t2": 0, "t3": 2, "t4": 4}
# 工具类别 → 单工具并发上限。只有 read 类可能进入并发批次；写/重型限 1 仅作纵深防御。
TOOL_CONCURRENCY_CAPS = {"read": 2, "write": 1, "heavy": 1}
# 来源 → 并发上限；MCP 另有 Governor 的 mcp:<server> 每 server 1 的门，这里只做拒绝并行。
SOURCE_CONCURRENCY_CAPS = {"tlh": MAX_WORKERS, "mcp": 1, "custom": 1}


def parallel_policy_snapshot() -> dict[str, Any]:
    """只读并发策略快照（供 /api/state.resources 展示，不参与执行判定）。"""
    return {
        "read_only": True,
        "policy": "conservative",
        "trust_caps": {key: int(value) for key, value in TRUST_PARALLEL_CAPS.items()},
        "tool_caps": {key: int(value) for key, value in TOOL_CONCURRENCY_CAPS.items()},
        "source_caps": {key: int(value) for key, value in SOURCE_CONCURRENCY_CAPS.items()},
        "classes": list(TOOL_CONCURRENCY_CAPS),
        "eligible_attrs": sorted(PARALLEL_ATTRS),
        "max_workers": int(MAX_WORKERS),
        "default_workers": int(DEFAULT_MAX_WORKERS),
    }

# 现有 TLH 目录里只读、无共享可变状态、审批恒为 false 的工具。
# 其余（写/执行/网络/交互/后台任务/MCP/自建）一律默认 serial。
CATALOG_PARALLEL = {
    "list_dir": PARALLEL_READ,
    "read_file": PARALLEL_READ,
    "glob": PARALLEL_READ,
    "search_text": PARALLEL_READ,
    "git_inspect": PARALLEL_READ,
    "list_checkpoints": PARALLEL_READ,
    "diff_view": PARALLEL_READ,
    "system_info": PARALLEL_READ,
    "get_time": PARALLEL_READ,
    "env_info": PARALLEL_READ,
    "view_image": PARALLEL_READ,
    "web_search": PARALLEL_READ,
    "list_jobs": PARALLEL_READ,
    "read_output": PARALLEL_READ,
}
CATALOG_PARALLEL.update(NEW_TOOL_PARALLEL)
CATALOG_PARALLEL.update(OFFICE_TOOL_PARALLEL)

# 有副作用的写类工具（并发分类用；执行权限/审批仍由 executor 判定，不在这里放宽）。
WRITE_TOOLS = frozenset(
    "write_file edit_file apply_patch delete_file move_file copy_file undo template "
    "archive download_file git_commit git_branch create_docx create_xlsx create_pptx "
    "edit_docx edit_xlsx edit_pptx export_pdf pdf_pages clipboard schedule todo_write "
    "notify screenshot capture_window capture_desktop".split()
)


def catalog_parallel_attr(name: Any) -> str:
    return CATALOG_PARALLEL.get(str(name or ""), SERIAL)


@dataclass(frozen=True)
class ParallelPlan:
    use_parallel: bool
    workers: int
    reason: str


def tool_parallel_attr(record: Any) -> str:
    """工具记录的并发属性；缺省/未知/MCP/非 TLH 来源按 serial。"""
    if isinstance(record, Mapping):
        source = str(record.get("source") or "tlh").strip().lower()
        attr = str(record.get("parallel") or SERIAL).strip().lower()
        if source != "tlh":
            return SERIAL
        return attr if attr in PARALLEL_ATTRS else SERIAL
    attr = str(record or SERIAL).strip().lower()
    return attr if attr in PARALLEL_ATTRS else SERIAL


def worker_limit(raw: Any) -> int:
    """并发槽位：<2 视为不启用；大于 4 夹到 4；非法值用默认 2。"""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = DEFAULT_MAX_WORKERS
    if value < 2:
        return 0
    return min(MAX_WORKERS, value)


def trust_parallel_cap(trust_level: Any, trust_base: Any = "") -> int | None:
    """信任档位 → 并发上限；非 T 档的旧值返回 None（调用方按旧逻辑兼容）。"""
    text = str(trust_level or "").strip().lower()
    if text in TRUST_PARALLEL_CAPS:
        return TRUST_PARALLEL_CAPS[text]
    if text == "custom":
        base = str(trust_base or "").strip().lower()
        return TRUST_PARALLEL_CAPS.get(base, 0)
    return None


def trust_parallel_workers(trust_level: Any, trust_base: Any = "",
                           max_workers: Any = None) -> int:
    """结合档位与调用方上限得到实际槽位；T1/T2/custom 兜底为 0。

    ``max_workers`` 为空时：明确 T 档用全局上限 4，旧档位沿用默认 2。
    """
    cap = trust_parallel_cap(trust_level, trust_base)
    raw = max_workers
    if raw is None:
        raw = MAX_WORKERS if cap is not None else DEFAULT_MAX_WORKERS
    limit = worker_limit(raw)
    if cap is None:
        return limit
    return min(limit, cap)


def tool_concurrency_class(name: Any, record: Any = None) -> str:
    """工具分类：read（只读/网络）/ write（有副作用写）/ heavy（执行/重型/外部）。"""
    text = str(name or "").strip()
    source = "tlh"
    if isinstance(record, Mapping):
        source = str(record.get("source") or "tlh").strip().lower()
    if source != "tlh" or text.startswith(("mcp__", "custom_")):
        return "heavy"
    if text in WRITE_TOOLS:
        return "write"
    pool = classify_tool_pool(text, source="tlh")
    return "read" if pool in ("read", "network") else "heavy"


def _source_of(name: str, record: Any, sources: Mapping[str, Any] | None) -> str:
    if sources and name in sources:
        return str(sources.get(name) or "tlh").strip().lower()
    if isinstance(record, Mapping):
        return str(record.get("source") or "tlh").strip().lower()
    return "tlh"


def _tool_limit(name: str, record: Any, override: Any = None) -> int:
    cls = tool_concurrency_class(name, record)
    if override is None:
        value = TOOL_CONCURRENCY_CAPS.get(cls, 1)
    else:
        try:
            value = int(override)
        except (TypeError, ValueError):
            value = TOOL_CONCURRENCY_CAPS.get(cls, 1)
    return max(1, min(MAX_WORKERS, value))


def _call_name(call: Any) -> str:
    if isinstance(call, Mapping):
        return str(call.get("name") or "").strip()
    return str(call or "").strip()


def plan_parallel(names: Sequence[str], attributes: Mapping[str, Any],
                  *, approvals: Sequence[bool] | None = None,
                  max_workers: Any = None,
                  trust_level: Any = None, trust_base: Any = "",
                  sources: Mapping[str, Any] | None = None,
                  per_tool_cap: Any = None) -> ParallelPlan:
    """判断这一批调用能否走有限并发；不能则说明原因（调用方回退串行）。"""
    seq = [str(n or "").strip() for n in names]
    if len(seq) < 2:
        return ParallelPlan(False, 1, "single")
    workers = trust_parallel_workers(trust_level, trust_base, max_workers)
    legacy = trust_parallel_cap(trust_level, trust_base) is None
    if workers < 2:
        if not legacy:
            return ParallelPlan(False, 1, "trust:" + str(trust_level or "").strip().lower())
        return ParallelPlan(False, 1, "workers")
    flags = list(approvals or ())
    if flags and (len(flags) != len(seq) or any(bool(x) for x in flags)):
        return ParallelPlan(False, 1, "approval")
    for name in seq:
        if not name:
            return ParallelPlan(False, 1, "invalid-name")
        record = (attributes or {}).get(name)
        attr = tool_parallel_attr(record)
        if attr not in PARALLEL_ATTRS:
            return ParallelPlan(False, 1, "serial:" + (name or "?"))
        source = _source_of(name, record, sources)
        if source != "tlh":
            return ParallelPlan(False, 1, "source:" + source + ":" + name)
        if legacy:
            continue
        cls = tool_concurrency_class(name, record)
        if cls != "read":
            return ParallelPlan(False, 1, "class:" + cls + ":" + name)
    unique = list(dict.fromkeys(seq))
    if not legacy and len(unique) == 1:
        workers = min(workers, _tool_limit(unique[0], (attributes or {}).get(unique[0]),
                                           per_tool_cap))
        if workers < 2:
            return ParallelPlan(False, 1, "per-tool")
    return ParallelPlan(True, workers, "ok")


def should_parallelize(names: Sequence[str], attributes: Mapping[str, Any],
                       *, approvals: Sequence[bool] | None = None,
                       max_workers: Any = None,
                       trust_level: Any = None, trust_base: Any = "",
                       sources: Mapping[str, Any] | None = None,
                       per_tool_cap: Any = None) -> bool:
    return plan_parallel(names, attributes, approvals=approvals,
                         max_workers=max_workers, trust_level=trust_level,
                         trust_base=trust_base, sources=sources,
                         per_tool_cap=per_tool_cap).use_parallel


class _ConcurrencyGate:
    """批次内的每工具/每来源信号量；只覆盖线程池里的工具执行段。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._semaphores: dict[tuple[str, str], threading.Semaphore] = {}

    @contextmanager
    def slot(self, kind: str, key: str, cap: int):
        with self._lock:
            semaphore = self._semaphores.get((kind, key))
            if semaphore is None:
                semaphore = threading.Semaphore(max(1, int(cap)))
                self._semaphores[(kind, key)] = semaphore
        semaphore.acquire()
        try:
            yield
        finally:
            semaphore.release()


def run_parallel(calls: Iterable[Any], worker: Callable[[Any], Any],
                 *, attributes: Mapping[str, Any],
                 approvals: Sequence[bool] | None = None,
                 max_workers: Any = None,
                 trust_level: Any = None, trust_base: Any = "",
                 sources: Mapping[str, Any] | None = None,
                 per_tool_cap: Any = None) -> list[Any] | None:
    """满足保守条件时并发执行并返回按原顺序排列的结果；否则返回 None。"""
    items = list(calls or ())
    names = [_call_name(call) for call in items]
    plan = plan_parallel(names, attributes, approvals=approvals,
                         max_workers=max_workers, trust_level=trust_level,
                         trust_base=trust_base, sources=sources,
                         per_tool_cap=per_tool_cap)
    if not plan.use_parallel:
        return None
    gate = _ConcurrencyGate()
    legacy = trust_parallel_cap(trust_level, trust_base) is None
    tool_caps: dict[str, int] = {}
    source_caps: dict[str, int] = {}
    for name in names:
        record = (attributes or {}).get(name)
        tool_caps[name] = MAX_WORKERS if legacy else _tool_limit(name, record, per_tool_cap)
    for name in names:
        source = _source_of(name, (attributes or {}).get(name), sources)
        source_caps[name] = max(1, min(MAX_WORKERS, SOURCE_CONCURRENCY_CAPS.get(source, 1)))

    def run_one(pair: tuple[Any, str]) -> Any:
        item, name = pair
        source = _source_of(name, (attributes or {}).get(name), sources)
        with ExitStack() as stack:
            stack.enter_context(gate.slot("tool", name, tool_caps.get(name, 1)))
            stack.enter_context(gate.slot("source", source, source_caps.get(name, 1)))
            return worker(item)

    pairs = list(zip(items, names, strict=True))
    with ThreadPoolExecutor(max_workers=plan.workers) as pool:
        return list(pool.map(run_one, pairs))
