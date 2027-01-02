# -*- coding: utf-8 -*-
"""组件管理内核的锁：进程内线程锁 + 跨进程文件锁。

锁文件放在 ``<root>/.locks/`` 下且永不删除（删除被锁文件会破坏 POSIX 锁语义）。
等待超时抛 :class:`ComponentBusy`，不会无限阻塞调用方。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from .component_errors import ComponentBusy

_THREAD_LOCKS: dict[str, threading.Lock] = {}
_THREAD_GUARD = threading.Lock()


def _thread_lock_for(path: Path) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(str(path)))
    with _THREAD_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


def _try_os_lock(fd: int) -> bool:
    if os.name == "nt":
        import msvcrt

        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _release_os_lock(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


class FileLock:
    """互斥锁：先抢同路径线程锁，再抢文件字节 0 的 OS 锁。可作上下文管理器。"""

    def __init__(self, path, *, timeout: float = 30.0, poll: float = 0.02):
        self.path = Path(path)
        self.timeout = max(0.0, float(timeout))
        self.poll = max(0.005, float(poll))
        self._thread: threading.Lock | None = None
        self._fd: int | None = None

    def acquire(self) -> "FileLock":
        deadline = time.monotonic() + self.timeout
        thread_lock = _thread_lock_for(self.path)
        remaining = max(0.0, deadline - time.monotonic())
        if not thread_lock.acquire(timeout=remaining):
            raise ComponentBusy(
                f"等待组件操作锁超时：{self.path.name}", details={"lock": str(self.path)})
        fd = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
            if os.name == "nt" and os.fstat(fd).st_size == 0:
                try:
                    os.write(fd, b"\0")
                except OSError:
                    pass
            while not _try_os_lock(fd):
                if time.monotonic() >= deadline:
                    raise ComponentBusy(
                        f"组件正被另一个安装/更新/回滚占用：{self.path.name}",
                        details={"lock": str(self.path)})
                time.sleep(self.poll)
        except ComponentBusy:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            thread_lock.release()
            raise
        except OSError as exc:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            thread_lock.release()
            raise ComponentBusy(
                f"无法获取组件操作锁：{self.path}：{exc}",
                details={"lock": str(self.path)}) from exc
        self._thread = thread_lock
        self._fd = fd
        return self

    def release(self) -> None:
        fd, self._fd = self._fd, None
        thread_lock, self._thread = self._thread, None
        if fd is not None:
            _release_os_lock(fd)
            try:
                os.close(fd)
            except OSError:
                pass
        if thread_lock is not None:
            thread_lock.release()

    def __enter__(self) -> "FileLock":
        return self.acquire()

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.release()
        return False


__all__ = ["FileLock"]
