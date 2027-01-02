# -*- coding: utf-8 -*-
"""只读工具有限并发的保守策略与有序执行器（系统重构设计 §13.6/§13.7）。

第一阶段只做最保守的一档：

- 同批调用 ≥2 个、并发上限 ≥2（夹到 2..4）；
- 全部调用都不需要审批（``approvals`` 全假）；
- 全部工具都声明 ``parallel`` 为 ``parallel-read`` / ``parallel-safe``；
- 未知属性、MCP 来源、自建/外部工具默认 ``serial``（不自动并行）。

满足条件才交给线程池执行，结果按原调用顺序返回；任何一条不满足就返回 ``None``，
由调用方走原来的串行路径。这里不处理预算、审批票据、取消和事件落库，那些仍由
loop/executor 主流程按确定顺序结算。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

from tools_catalog_new import NEW_TOOL_PARALLEL
from tools_catalog_office import OFFICE_TOOL_PARALLEL

PARALLEL_READ = "parallel-read"
PARALLEL_SAFE = "parallel-safe"
SERIAL = "serial"
PARALLEL_ATTRS = frozenset({PARALLEL_READ, PARALLEL_SAFE})
DEFAULT_MAX_WORKERS = 2
MAX_WORKERS = 4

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


def _call_name(call: Any) -> str:
    if isinstance(call, Mapping):
        return str(call.get("name") or "").strip()
    return str(call or "").strip()


def plan_parallel(names: Sequence[str], attributes: Mapping[str, Any],
                  *, approvals: Sequence[bool] | None = None,
                  max_workers: Any = DEFAULT_MAX_WORKERS) -> ParallelPlan:
    """判断这一批调用能否走有限并发；不能则说明原因（调用方回退串行）。"""
    seq = [str(n or "").strip() for n in names]
    if len(seq) < 2:
        return ParallelPlan(False, 1, "single")
    workers = worker_limit(max_workers)
    if workers < 2:
        return ParallelPlan(False, 1, "workers")
    flags = list(approvals or ())
    if flags and (len(flags) != len(seq) or any(bool(x) for x in flags)):
        return ParallelPlan(False, 1, "approval")
    for name in seq:
        if not name:
            return ParallelPlan(False, 1, "invalid-name")
        attr = tool_parallel_attr((attributes or {}).get(name))
        if attr not in PARALLEL_ATTRS:
            return ParallelPlan(False, 1, "serial:" + (name or "?"))
    return ParallelPlan(True, workers, "ok")


def should_parallelize(names: Sequence[str], attributes: Mapping[str, Any],
                       *, approvals: Sequence[bool] | None = None,
                       max_workers: Any = DEFAULT_MAX_WORKERS) -> bool:
    return plan_parallel(names, attributes, approvals=approvals,
                         max_workers=max_workers).use_parallel


def run_parallel(calls: Iterable[Any], worker: Callable[[Any], Any],
                 *, attributes: Mapping[str, Any],
                 approvals: Sequence[bool] | None = None,
                 max_workers: Any = DEFAULT_MAX_WORKERS) -> list[Any] | None:
    """满足保守条件时并发执行并返回按原顺序排列的结果；否则返回 None。"""
    items = list(calls or ())
    names = [_call_name(call) for call in items]
    plan = plan_parallel(names, attributes, approvals=approvals,
                         max_workers=max_workers)
    if not plan.use_parallel:
        return None
    with ThreadPoolExecutor(max_workers=plan.workers) as pool:
        return list(pool.map(worker, items))
