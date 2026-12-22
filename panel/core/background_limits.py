# -*- coding: utf-8 -*-
"""后台任务终态记录/日志目录的数量上限与旧目录回收（SEC-07）。

* 终态记录：全局最多 ``MAX_FINISHED_TOTAL`` 条、每会话最多 ``MAX_FINISHED_PER_CONV``
  条，按结束时间保留最近的；超出或超过 ``KEEP_FINISHED_SECONDS`` 的记录连同日志目录
  一起回收（后台任务在 1 小时内不再无限累积）。
* 旧目录回收只认 TLH 自己创建的目录：严格命名 ``.tlh-sandbox-bg-bg_<8hex>``，且目录
  内容只允许 ``output.log`` / ``cancel.flag``；前缀相似或夹带其它文件的目录一律跳过。
* 收尾审计写不进去时写一条 WARN 日志，不静默吞掉。
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any, Iterable, Mapping

MAX_FINISHED_TOTAL = 32
MAX_FINISHED_PER_CONV = 10
_JOB_DIR_RE = re.compile(r"^\.tlh-sandbox-bg-bg_[0-9a-f]{8}$")
_JOB_DIR_FILES = frozenset({"output.log", "cancel.flag"})


def finished_to_drop(jobs: Mapping[str, Any], now: float, keep_seconds: float) -> set[str]:
    """返回应从 ``jobs`` 里淘汰的终态 job id（超时 + 全局/每会话数量上限）。"""
    dead = {k for k, j in jobs.items()
            if j.status != "running" and now - (j.finished_at or 0.0) > keep_seconds}
    finished = [(k, j) for k, j in jobs.items()
                if j.status != "running" and k not in dead]
    finished.sort(key=lambda kj: kj[1].finished_at or 0.0, reverse=True)
    dead.update(k for k, _j in finished[MAX_FINISHED_TOTAL:])
    per_conv: dict[str, list[tuple[str, Any]]] = {}
    for k, j in finished:
        if k in dead:
            continue
        per_conv.setdefault(j.conv, []).append((k, j))
    for items in per_conv.values():
        items.sort(key=lambda kj: kj[1].finished_at or 0.0, reverse=True)
        dead.update(k for k, _j in items[MAX_FINISHED_PER_CONV:])
    return dead


def cleanup_old_dirs(workspace: str, now_wall: float, keep_seconds: float,
                     active: Iterable[str]) -> int:
    """只回收严格命名的旧 TLH 后台任务目录；返回删除的目录数。"""
    active_set = set(active)
    try:
        items = list(Path(workspace).iterdir())
    except OSError:
        return 0
    dropped = 0
    for item in items:
        if not item.is_dir() or not _JOB_DIR_RE.match(item.name):
            continue
        if str(item) in active_set:
            continue
        try:
            if now_wall - item.stat().st_mtime <= keep_seconds:
                continue
            names = {child.name for child in item.iterdir()}
            if not names.issubset(_JOB_DIR_FILES):
                continue
            shutil.rmtree(item, ignore_errors=True)
            dropped += 1
        except OSError:
            continue
    return dropped


def warn_audit(message: str) -> None:
    """后台任务收尾审计失败时留一条可见日志（不静默吞掉）。"""
    try:
        from core.panelpaths import log
        log("WARN 后台任务审计失败：" + str(message or "unknown"))
    except Exception:  # noqa: BLE001 - 告警本身失败不能影响任务收尾
        pass
