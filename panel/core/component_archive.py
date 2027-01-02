# -*- coding: utf-8 -*-
"""组件归档的安全解压与布局校验。

- 只接受 zip / tar（含 gz/bz2/xz）；符号链接、硬链接、设备、管道、加密条目一律拒绝。
- 每个条目名先按 ``safe_relative_path`` 校验，再校验落盘位置仍在目标目录内（防 zip-slip）。
- 条目数、单条目大小、累计解压大小都有可注入上限；超限中途 abort，由调用方清理临时目录。
- 布局校验要求必需文件、可执行入口存在且位于根内；POSIX 上直接执行入口必须有执行位。
"""
from __future__ import annotations

import os
import stat
import tarfile
import zipfile
from pathlib import Path
from typing import Any, Sequence

from .component_errors import (
    ArchiveLimitError, ArchiveReadError, ComponentError, InstallVerificationError,
    UnsafeArchive, UnsupportedArchive,
)
from .component_model import (
    DEFAULT_MAX_ENTRIES, DEFAULT_MAX_ENTRY_BYTES, DEFAULT_MAX_EXTRACTED_BYTES,
    raise_if_cancelled, safe_relative_path,
)

_CHUNK = 64 * 1024


def _member_parts(name: Any, strip_components: int) -> tuple[str, ...] | None:
    raw = str(name or "")
    if raw in ("", ".", "./"):
        return None
    raw = raw.rstrip("/")
    if raw in ("", "."):
        return None
    rel = safe_relative_path(raw)
    if rel is None:
        raise UnsafeArchive(
            f"压缩包条目路径不安全（绝对路径/穿越/非法字符）：{name!r}",
            details={"entry": str(name)})
    parts = rel.split("/")
    if strip_components:
        if len(parts) <= strip_components:
            return None
        parts = parts[strip_components:]
    return tuple(parts)


def _safe_target(root: Path, parts: Sequence[str], original: Any) -> Path:
    candidate = root.joinpath(*parts)
    try:
        resolved = candidate.resolve()
        resolved_root = root.resolve()
        resolved.relative_to(resolved_root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise UnsafeArchive(
            f"压缩包条目逃逸到目标目录之外：{original!r}",
            details={"entry": str(original)}) from exc
    if resolved == resolved_root:
        raise UnsafeArchive(f"压缩包条目指向目标目录本身：{original!r}")
    return candidate


def _ensure_parent(root: Path, target: Path, original: Any) -> None:
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise UnsafeArchive(
            f"压缩包条目与已有文件冲突（无法创建父目录）：{original!r}",
            details={"entry": str(original)}) from exc
    try:
        rel_parts = target.relative_to(root).parts
    except ValueError as exc:
        raise UnsafeArchive(f"压缩包条目不在目标目录内：{target}") from exc
    _safe_target(root, rel_parts, original)


def _make_dir(root: Path, target: Path, original: Any) -> None:
    _ensure_parent(root, target, original)
    try:
        target.mkdir(exist_ok=True)
    except OSError as exc:
        raise UnsafeArchive(
            f"压缩包目录条目与已有文件冲突：{original!r}",
            details={"entry": str(original)}) from exc
    try:
        rel_parts = target.relative_to(root).parts
    except ValueError as exc:
        raise UnsafeArchive(f"压缩包条目不在目标目录内：{target}") from exc
    _safe_target(root, rel_parts, original)


def _apply_mode(target: Path, mode: int) -> None:
    perm = 0o755 if (mode & 0o111) else 0o644
    try:
        os.chmod(target, perm)
    except OSError:
        pass


def _copy_member(src, target: Path, *, original: str, max_entry_bytes: int,
                 max_total_bytes: int, total: int, cancel: Any) -> tuple[int, int]:
    written = 0
    try:
        out = open(target, "xb")
    except FileExistsError as exc:
        raise UnsafeArchive(
            f"压缩包包含重复条目：{original!r}", details={"entry": original}) from exc
    except OSError as exc:
        raise ArchiveReadError(f"无法写入解压文件 {target.name}：{exc}") from exc
    with out:
        while True:
            raise_if_cancelled(cancel)
            try:
                chunk = src.read(_CHUNK)
            except Exception as exc:  # noqa: BLE001 - 解压读取异常统一转归档错误
                raise ArchiveReadError(
                    f"读取归档条目 {original!r} 失败：{type(exc).__name__}: {exc}") from exc
            if not chunk:
                break
            written += len(chunk)
            total += len(chunk)
            if written > max_entry_bytes:
                raise ArchiveLimitError(
                    f"条目 {original!r} 解压后超过单条目上限 {max_entry_bytes} 字节")
            if total > max_total_bytes:
                raise ArchiveLimitError(f"累计解压大小超过上限 {max_total_bytes} 字节")
            try:
                out.write(chunk)
            except OSError as exc:
                raise ArchiveReadError(f"写入解压文件失败：{exc}") from exc
    return written, total


def extract_zip(archive: Path, dest: Path, *, strip_components: int = 0,
                max_entries: int = DEFAULT_MAX_ENTRIES,
                max_total_bytes: int = DEFAULT_MAX_EXTRACTED_BYTES,
                max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES, cancel: Any = None) -> dict:
    entries = 0
    files = 0
    total = 0
    try:
        with zipfile.ZipFile(archive) as zf:
            infos = zf.infolist()
            if len(infos) > max_entries:
                raise ArchiveLimitError(f"压缩包条目数 {len(infos)} 超过上限 {max_entries}")
            for info in infos:
                raise_if_cancelled(cancel)
                name = info.filename
                if info.flag_bits & 0x1:
                    raise UnsafeArchive(f"拒绝加密的压缩包条目：{name!r}")
                parts = _member_parts(name, strip_components)
                if parts is None:
                    continue
                entries += 1
                mode = (info.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(mode):
                    raise UnsafeArchive(
                        f"压缩包包含符号链接条目：{name!r}", details={"entry": name})
                target = _safe_target(dest, parts, name)
                if info.is_dir() or name.endswith("/"):
                    _make_dir(dest, target, name)
                    continue
                if stat.S_IFMT(mode) and not stat.S_ISREG(mode):
                    raise UnsafeArchive(
                        f"压缩包包含不支持的条目标类型：{name!r}", details={"entry": name})
                if info.file_size > max_entry_bytes:
                    raise ArchiveLimitError(
                        f"条目 {name!r} 声明大小 {info.file_size} 超过单条目上限 {max_entry_bytes}")
                if total + info.file_size > max_total_bytes:
                    raise ArchiveLimitError(f"累计解压大小超过上限 {max_total_bytes} 字节")
                _ensure_parent(dest, target, name)
                try:
                    src = zf.open(info)
                except Exception as exc:  # noqa: BLE001
                    raise ArchiveReadError(
                        f"无法打开归档条目 {name!r}：{type(exc).__name__}: {exc}") from exc
                with src:
                    _, total = _copy_member(
                        src, target, original=name, max_entry_bytes=max_entry_bytes,
                        max_total_bytes=max_total_bytes, total=total, cancel=cancel)
                _apply_mode(target, mode)
                files += 1
    except ComponentError:
        raise
    except Exception as exc:  # noqa: BLE001 - 损坏/截断归档统一转 ArchiveReadError
        raise ArchiveReadError(
            f"读取 zip 归档失败：{archive.name}：{type(exc).__name__}: {exc}") from exc
    return {"format": "zip", "entries": entries, "files": files, "bytes": total}


def extract_tar(archive: Path, dest: Path, *, strip_components: int = 0,
                max_entries: int = DEFAULT_MAX_ENTRIES,
                max_total_bytes: int = DEFAULT_MAX_EXTRACTED_BYTES,
                max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES, cancel: Any = None) -> dict:
    entries = 0
    files = 0
    total = 0
    try:
        with tarfile.open(archive, mode="r:*") as tf:
            for member in tf:
                raise_if_cancelled(cancel)
                entries += 1
                if entries > max_entries:
                    raise ArchiveLimitError(f"tar 归档条目数超过上限 {max_entries}")
                name = member.name
                if member.issym() or member.islnk():
                    raise UnsafeArchive(
                        f"tar 归档包含链接条目：{name!r}", details={"entry": name})
                if member.isdev() or member.isfifo():
                    raise UnsafeArchive(
                        f"tar 归档包含设备/管道条目：{name!r}", details={"entry": name})
                if not (member.isreg() or member.isdir()):
                    raise UnsafeArchive(
                        f"tar 归档包含不支持的条目类型：{name!r}", details={"entry": name})
                parts = _member_parts(name, strip_components)
                if parts is None:
                    continue
                target = _safe_target(dest, parts, name)
                if member.isdir():
                    _make_dir(dest, target, name)
                    continue
                if member.size < 0:
                    raise ArchiveReadError(f"tar 条目大小非法：{name!r}")
                if member.size > max_entry_bytes:
                    raise ArchiveLimitError(
                        f"条目 {name!r} 声明大小 {member.size} 超过单条目上限 {max_entry_bytes}")
                if total + member.size > max_total_bytes:
                    raise ArchiveLimitError(f"累计解压大小超过上限 {max_total_bytes} 字节")
                _ensure_parent(dest, target, name)
                try:
                    src = tf.extractfile(member)
                except Exception as exc:  # noqa: BLE001
                    raise ArchiveReadError(
                        f"无法打开 tar 条目 {name!r}：{type(exc).__name__}: {exc}") from exc
                if src is None:
                    raise ArchiveReadError(f"无法读取 tar 条目数据：{name!r}")
                with src:
                    _, total = _copy_member(
                        src, target, original=name, max_entry_bytes=max_entry_bytes,
                        max_total_bytes=max_total_bytes, total=total, cancel=cancel)
                _apply_mode(target, member.mode)
                files += 1
    except ComponentError:
        raise
    except Exception as exc:  # noqa: BLE001 - 损坏/截断压缩流统一转 ArchiveReadError
        raise ArchiveReadError(
            f"读取 tar 归档失败：{archive.name}：{type(exc).__name__}: {exc}") from exc
    return {"format": "tar", "entries": entries, "files": files, "bytes": total}


def safe_extract(archive: Path, dest: Path, *, strip_components: int = 0,
                 max_entries: int = DEFAULT_MAX_ENTRIES,
                 max_total_bytes: int = DEFAULT_MAX_EXTRACTED_BYTES,
                 max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES, cancel: Any = None) -> dict:
    """把归档安全解压到空目录 ``dest``；返回 {format, entries, files, bytes}。"""
    archive = Path(archive)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    try:
        if zipfile.is_zipfile(archive):
            return extract_zip(
                archive, dest, strip_components=strip_components, max_entries=max_entries,
                max_total_bytes=max_total_bytes, max_entry_bytes=max_entry_bytes, cancel=cancel)
        if tarfile.is_tarfile(archive):
            return extract_tar(
                archive, dest, strip_components=strip_components, max_entries=max_entries,
                max_total_bytes=max_total_bytes, max_entry_bytes=max_entry_bytes, cancel=cancel)
    except ComponentError:
        raise
    except OSError as exc:
        raise ArchiveReadError(f"无法读取归档：{archive.name}：{exc}") from exc
    raise UnsupportedArchive(
        f"无法识别的归档格式（只支持 zip / tar / tar.gz / tar.bz2 / tar.xz）：{archive.name}")


def _require_file(root: Path, rel: str, label: str) -> Path:
    rel_norm = safe_relative_path(rel)
    if rel_norm is None:
        raise InstallVerificationError(f"{label}路径不安全：{rel!r}")
    candidate = root.joinpath(*rel_norm.split("/"))
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError) as exc:
        raise InstallVerificationError(
            f"{label}位于组件目录之外：{rel!r}", details={"file": rel}) from exc
    if candidate.is_symlink() or not candidate.is_file():
        raise InstallVerificationError(
            f"{label}缺失或不是普通文件：{rel!r}", details={"file": rel})
    return candidate


def verify_layout(base: Path, *, files: Sequence[str] = (), entry: str = "",
                  command: Sequence[str] = ("{entry}",)) -> Path:
    """校验必需文件与可执行入口；返回入口绝对路径。"""
    root_path = Path(base)
    direct = bool(command) and str(command[0]) == "{entry}"
    if not root_path.exists():
        raise InstallVerificationError(f"组件路径不存在：{root_path}")
    if root_path.is_file() and not root_path.is_symlink():
        if files:
            raise InstallVerificationError("绑定到单个文件时不能再声明必需文件")
        if entry and entry != root_path.name:
            raise InstallVerificationError(
                f"绑定文件 {root_path.name} 与索引入口 {entry!r} 不一致")
        if os.name != "nt" and direct:
            if not os.access(root_path, os.X_OK):
                raise InstallVerificationError(f"可执行入口没有执行权限：{root_path.name}")
        return root_path
    if not root_path.is_dir():
        raise InstallVerificationError(f"组件路径既不是目录也不是普通文件：{root_path}")
    root = root_path.resolve()
    for rel in files:
        _require_file(root, str(rel), "必需文件")
    if not entry:
        raise InstallVerificationError("缺少可执行入口 entry")
    entry_path = _require_file(root, entry, "可执行入口")
    if os.name != "nt" and direct:
        if not os.access(entry_path, os.X_OK):
            raise InstallVerificationError(
                f"可执行入口没有执行权限：{entry!r}", details={"entry": entry})
    return entry_path


__all__ = ["extract_tar", "extract_zip", "safe_extract", "verify_layout"]
