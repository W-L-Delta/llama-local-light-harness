# -*- coding: utf-8 -*-
"""自定义工具存储的底层辅助：路径边界、符号链接识别、原子写、读文件、错误记录与存储锁。

被 ``core.custom_tools.CustomToolStore`` 使用；同样不执行工具代码。存储锁由进程内
可重入 RLock 和跨进程锁文件（数据根下 ``.custom-tools.lock``）组成，操作系统在进程退出
时自动释放文件锁；等锁超时抛 ``CustomToolError(code=tool_locked)``。
"""
from __future__ import annotations

import ast
import json
import os
import stat
import tempfile
import threading
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.atomicfile import replace_with_retry
from core.custom_tools_schema import (
    MAX_CODE_BYTES,
    NAME_PREFIX,
    CustomToolError,
    slug_for_name,
    validate_slug,
)

__all__ = [
    "DEFAULT_LOCK_TIMEOUT", "LOCK_FILE_NAME", "_StoreLock",
    "_LOCKS", "_LOCKS_GUARD", "_atomic_write_text", "_error_record", "_error_text",
    "_is_link_like", "_lock_for", "_manifest_text", "_mtime_iso", "_no_duplicate_keys",
    "_now_iso", "_read_text_file", "_reserved_names", "_slug_arg", "_validate_code",
    "builtin_tool_names", "default_root",
]


DEFAULT_LOCK_TIMEOUT = 10.0
LOCK_FILE_NAME = ".custom-tools.lock"

_LOCKS: dict[str, "_StoreLock"] = {}
_LOCKS_GUARD = threading.Lock()


def _try_lock(handle) -> None:
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(handle) -> None:
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class _StoreLock:
    """数据根的存储锁：进程内可重入 + 跨进程文件锁（锁文件在数据根下）。

    文件锁由操作系统在进程退出时自动释放；锁文件本身保留（不删除，避免删除/重建
    竞态），下次直接复用。等待超过 ``timeout`` 秒抛 ``CustomToolError(code=tool_locked)``。
    """

    def __init__(self, root: Path, timeout: float = DEFAULT_LOCK_TIMEOUT):
        self.root = Path(root)
        self.timeout = float(timeout)
        self._rlock = threading.RLock()
        self._local = threading.local()

    def _open_locked(self):
        if not self.root.is_dir():
            return None
        path = self.root / LOCK_FILE_NAME
        if _is_link_like(path):
            raise CustomToolError(
                "自定义工具锁文件不能是符号链接或联接", field="path", code="lock_error")
        try:
            handle = open(path, "a+b")
        except OSError as exc:
            raise CustomToolError(
                f"无法打开自定义工具锁文件：{type(exc).__name__}: {exc}",
                field="path", code="lock_error") from None
        deadline = time.monotonic() + max(0.0, self.timeout)
        try:
            while True:
                handle.seek(0)
                try:
                    _try_lock(handle)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise CustomToolError(
                            "自定义工具存储正被另一个进程写入/安装，等待锁超时；请稍后重试",
                            field="path", code="tool_locked") from None
                    time.sleep(0.02)
            try:
                handle.seek(0)
                handle.truncate()
                handle.write(json.dumps(
                    {"pid": os.getpid(), "acquired": _now_iso()},
                    ensure_ascii=False).encode("utf-8"))
                handle.flush()
                handle.seek(0)
            except OSError:
                pass
            return handle
        except BaseException:
            try:
                handle.close()
            except OSError:
                pass
            raise

    @staticmethod
    def _close_locked(handle) -> None:
        if handle is None:
            return
        try:
            handle.seek(0)
        except OSError:
            pass
        try:
            _unlock(handle)
        except OSError:
            pass
        try:
            handle.close()
        except OSError:
            pass

    def __enter__(self):
        self._rlock.acquire()
        depth = int(getattr(self._local, "depth", 0) or 0)
        if depth == 0:
            try:
                self._local.handle = self._open_locked()
            except BaseException:
                self._rlock.release()
                raise
            self._local.depth = 1
        else:
            self._local.depth = depth + 1
        return self

    def __exit__(self, exc_type, exc, tb):
        depth = int(getattr(self._local, "depth", 0) or 0)
        try:
            if depth <= 1:
                self._local.depth = 0
                handle = getattr(self._local, "handle", None)
                self._local.handle = None
                self._close_locked(handle)
            else:
                self._local.depth = depth - 1
        finally:
            self._rlock.release()
        return False


def _lock_for(root: Path, timeout: float | None = None) -> "_StoreLock":
    key = str(root)
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = _StoreLock(root, timeout if timeout is not None else DEFAULT_LOCK_TIMEOUT)
            _LOCKS[key] = lock
        elif timeout is not None:
            lock.timeout = float(timeout)
        return lock


def default_root() -> Path:
    """默认数据目录：``<panel data>/custom-tools``（不读取/创建目录本身）。"""
    from core import panelpaths
    return Path(panelpaths.DATA_DIR) / "custom-tools"


def builtin_tool_names() -> frozenset[str]:
    """现有内置工具名（含内部工具）；用于拒绝覆盖/冲突。"""
    names: set[str] = {"run_command_bg"}
    try:
        from tools_catalog import BY_NAME, TOOL_TAGS
        names.update(str(name) for name in BY_NAME)
        names.update(str(name) for name in TOOL_TAGS)
    except Exception:  # noqa: BLE001 - 目录导入失败时仍保留内部工具名，不阻断自定义工具
        pass
    return frozenset(names)


def _reserved_names() -> frozenset[str]:
    return builtin_tool_names()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _mtime_iso(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(
            timespec="seconds").replace("+00:00", "Z")
    except OSError:
        return _now_iso()


def _error_text(errors: list[dict[str, str]]) -> str:
    parts = []
    for item in errors:
        field = str(item.get("field") or "")
        message = str(item.get("message") or "")
        parts.append(f"{field}：{message}" if field else message)
    return "；".join(parts)


def _is_link_like(path: Path) -> bool:
    """符号链接或 Windows reparse point（含 junction）；stat 失败按“不是链接”交给调用方。"""
    try:
        if path.is_symlink():
            return True
        info = os.lstat(path)
    except OSError:
        return False
    attributes = getattr(info, "st_file_attributes", 0)
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attributes & flag)


def _atomic_write_text(path: Path, text: str) -> None:
    data = text.encode("utf-8")
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        replace_with_retry(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _read_text_file(path: Path, max_bytes: int, label: str) -> str:
    if _is_link_like(path):
        raise CustomToolError(f"{label} 不能是符号链接或联接", field=label, code="invalid_tool")
    try:
        info = path.stat()
    except FileNotFoundError:
        raise CustomToolError(f"缺少 {label}", field=label, code="invalid_tool") from None
    except OSError as exc:
        raise CustomToolError(f"读取 {label} 失败：{exc}", field=label, code="io_error") from None
    if not stat.S_ISREG(info.st_mode):
        raise CustomToolError(f"{label} 必须是普通文件", field=label, code="invalid_tool")
    if info.st_size > max_bytes:
        raise CustomToolError(
            f"{label} 过大（{info.st_size} 字节，上限 {max_bytes} 字节）",
            field=label, code="invalid_tool")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise CustomToolError(f"读取 {label} 失败：{exc}", field=label, code="io_error") from None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CustomToolError(
            f"{label} 不是合法的 UTF-8 文本（字节偏移 {exc.start}）",
            field=label, code="invalid_tool") from None


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复的键：{key}")
        result[key] = value
    return result


def _manifest_text(manifest: Mapping[str, Any]) -> str:
    return json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _validate_code(code: Any) -> str:
    if not isinstance(code, str) or not code.strip():
        raise CustomToolError("tool.py 不能为空", field="tool.py", code="invalid_code")
    if len(code.encode("utf-8")) > MAX_CODE_BYTES:
        raise CustomToolError(
            f"tool.py 过大（上限 {MAX_CODE_BYTES} 字节）", field="tool.py", code="invalid_code")
    try:
        ast.parse(code, filename="tool.py")
    except SyntaxError as exc:
        raise CustomToolError(
            f"tool.py 第 {exc.lineno} 行语法错误：{exc.msg}", field="tool.py",
            code="invalid_code") from None
    except ValueError as exc:
        raise CustomToolError(
            f"tool.py 源码无法解析：{exc}", field="tool.py", code="invalid_code") from None
    return code


def _slug_arg(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise CustomToolError("工具名不能为空", field="name", code="invalid_name")
    text = raw.strip()
    if text.startswith(NAME_PREFIX):
        try:
            return slug_for_name(text)
        except CustomToolError as exc:
            raise CustomToolError(str(exc), field="name", code="invalid_name",
                                  errors=exc.errors) from None
    try:
        return validate_slug(text)
    except CustomToolError as exc:
        raise CustomToolError(str(exc), field="name", code="invalid_name",
                              errors=exc.errors) from None


def _error_record(slug: str, path: Path, errors: list[dict[str, str]]) -> dict[str, Any]:
    name = f"{NAME_PREFIX}{slug}" if slug else ""
    message = _error_text(errors)
    return {
        "ok": False,
        "slug": slug,
        "name": name,
        "display_name": name or slug,
        "source": "tlh",
        # 设计 §7.1 的固定来源徽标值（机器契约字段）
        "origin": "user",
        "level": "full",
        "permission": "full",
        "status": "error",
        "enabled": False,
        "path": str(path),
        "errors": errors,
        "error": message,
        "message": message,
    }
