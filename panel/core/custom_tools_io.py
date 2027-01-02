# -*- coding: utf-8 -*-
"""自定义工具存储的底层辅助：路径边界、符号链接识别、原子写、读文件、错误记录。

被 ``core.custom_tools.CustomToolStore`` 使用；同样不执行工具代码。
"""
from __future__ import annotations

import ast
import json
import os
import stat
import tempfile
import threading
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
    "_LOCKS", "_LOCKS_GUARD", "_atomic_write_text", "_error_record", "_error_text",
    "_is_link_like", "_lock_for", "_manifest_text", "_mtime_iso", "_no_duplicate_keys",
    "_now_iso", "_read_text_file", "_reserved_names", "_slug_arg", "_validate_code",
    "builtin_tool_names", "default_root",
]


_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(root: Path) -> threading.RLock:
    key = str(root)
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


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
