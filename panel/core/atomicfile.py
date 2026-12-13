"""原子写 + 每文件锁：JSON sidecar 的统一写法。

写：同目录唯一临时名 → os.replace；读-改-写：同一把锁里完成，避免并发丢更新。
modelsidecar.py / modellook.py / panelsess.py 早就是这套写法，这里抽出来给 tuning / hwinfo 复用。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path

_LOCKS: dict[str, threading.RLock] = {}
_GUARD = threading.Lock()


def _lock_for(path: Path) -> threading.RLock:
    key = str(path)
    with _GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def _replace_with_retry(tmp: str, path: Path) -> None:
    """Windows：目标文件被别的线程/进程读着时 os.replace 会 WinError 5。

    Python 的 open 不带 FILE_SHARE_DELETE，读完成前替换会失败；读是瞬时的，
    短暂重试即可（和 panelsess._atomic_write 同一个处理）。
    """
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.02 * (attempt + 1))


def _write_locked(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        _replace_with_retry(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def write_json(path: Path, data) -> None:
    with _lock_for(path):
        _write_locked(path, data)


def update_json(path: Path, mutate, default=None):
    """读 → mutate(data) → 写，全程持锁。文件坏/不存在时用 default 起头。"""
    with _lock_for(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = dict(default) if isinstance(default, dict) else {}
        mutate(data)
        _write_locked(path, data)
        return data
