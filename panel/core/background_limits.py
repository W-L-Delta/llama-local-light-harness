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

import os
import re
import shutil
import stat as statmod
from pathlib import Path
from typing import Any, Iterable, Mapping

MAX_FINISHED_TOTAL = 32
MAX_FINISHED_PER_CONV = 10
_JOB_DIR_RE = re.compile(r"^\.tlh-sandbox-bg-bg_[0-9a-f]{8}$")
_JOB_DIR_FILES = frozenset({"output.log", "cancel.flag"})


def is_link_path(path: str | os.PathLike[str]) -> bool:
    """路径本身是否是符号链接或 Windows 目录 junction（其它 reparse point 也算）。"""
    p = Path(path)
    try:
        if p.is_symlink():
            return True
    except OSError:
        return True
    if os.name == "nt":
        isjunction = getattr(os.path, "isjunction", None)
        try:
            if isjunction is not None and isjunction(str(p)):
                return True
        except OSError:
            return True
        try:
            attrs = int(getattr(os.lstat(p), "st_file_attributes", 0) or 0)
        except OSError:
            attrs = 0
        if attrs & int(getattr(statmod, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
            return True
    return False


def log_path_has_link(root: Path, rel: str) -> bool:
    """rel 的父目录链上任何已存在组件是 symlink/junction 就返回 True（resolve 前拒绝）。"""
    cur = root
    for part in Path(rel).parts[:-1]:
        cur = cur / part
        if os.path.lexists(cur) and is_link_path(cur):
            return True
    return False


def _dir_identity(path: Path) -> tuple[int, int] | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return (int(st.st_dev), int(st.st_ino))


def open_log_no_follow(target: Path, root: Path):
    """安全打开后台任务日志（截断写）；目录/日志被换成链接或校验后被替换就拒绝。

    先以 ``O_CREAT|O_EXCL`` 新建（已存在则不带 ``O_CREAT`` 重开，避免跟随悬空链接
    在工作区外创建文件），打开后复核父目录与 fd 身份，最后才 ``ftruncate``。
    """
    parent = target.parent
    try:
        rel = parent.relative_to(root)
    except ValueError as exc:
        raise OSError("日志路径越界") from exc
    chain = [root]
    cur = root
    for part in rel.parts:
        cur = cur / part
        chain.append(cur)
    for item in chain[1:]:
        if os.path.lexists(item) and is_link_path(item):
            raise OSError(f"日志目录是符号链接/junction，拒绝写入：{item}")
    if not parent.is_dir() or is_link_path(parent):
        raise OSError(f"日志目录不是普通目录：{parent}")
    before = _dir_identity(parent)
    base = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = -1
    try:
        try:
            fd = os.open(str(target), base | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            fd = os.open(str(target), base, 0o600)
        after = _dir_identity(parent)
        if before is None or after != before or any(is_link_path(x) for x in chain[1:]):
            raise OSError("后台任务日志目录在校验后被替换，拒绝写入")
        if is_link_path(target):
            raise OSError("后台任务日志文件是符号链接，拒绝写入")
        path_st = os.lstat(target)
        fd_st = os.fstat(fd)
        if ((int(path_st.st_dev), int(path_st.st_ino))
                != (int(fd_st.st_dev), int(fd_st.st_ino))):
            raise OSError("后台任务日志文件在校验后被替换，拒绝写入")
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        fh = os.fdopen(fd, "wb")
        fd = -1
        return fh
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def remove_job_dir(path: str | os.PathLike[str]) -> bool:
    """只删真实目录；symlink/junction 一律跳过（不跟随、不 rmtree）。"""
    p = Path(path)
    try:
        if not os.path.lexists(p) or is_link_path(p) or not p.is_dir():
            return False
    except OSError:
        return False
    shutil.rmtree(p, ignore_errors=True)
    return True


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
        if not _JOB_DIR_RE.match(item.name):
            continue
        if str(item) in active_set:
            continue
        try:
            if is_link_path(item) or not item.is_dir():
                continue
            if now_wall - os.lstat(item).st_mtime <= keep_seconds:
                continue
            names = {child.name for child in item.iterdir()}
            if not names.issubset(_JOB_DIR_FILES):
                continue
            if remove_job_dir(item):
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
