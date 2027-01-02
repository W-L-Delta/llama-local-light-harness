# -*- coding: utf-8 -*-
"""组件存储：目录布局、state.json 原子读写、审计追加、内容寻址缓存路径。

根目录（可注入）布局::

    <root>/state.json                     # schemaVersion=1，唯一权威状态
    <root>/audit.log                      # JSON Lines 审计
    <root>/<component-id>/versions/<version>/<variant>/...
    <root>/<component-id>/.tmp-<token>/   # 安装临时目录（成功后原子改名）
    <root>/cache/blobs/<sha256>           # 内容寻址缓存
    <root>/cache/parts/<token>.part       # 下载临时文件
    <root>/.locks/*.lock                  # 文件锁（永不删除）
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import uuid
from pathlib import Path

from .atomicfile import replace_with_retry
from .component_errors import StateCorrupt
from .component_locks import FileLock
from .component_model import (
    expand_path, normalize_sha256, raise_if_cancelled, validate_component_id,
)
from .component_state import RegistryState

READ_ATTEMPTS = 6
READ_RETRY_DELAY = 0.02
_RESERVED_DIRS = frozenset({"cache", ".locks", "runtimes"})


class ComponentStore:
    def __init__(self, root):
        self.root = expand_path(root).resolve()

    # ---- 布局 ----
    @property
    def state_path(self) -> Path:
        return self.root / "state.json"

    @property
    def audit_path(self) -> Path:
        return self.root / "audit.log"

    @property
    def cache_dir(self) -> Path:
        return self.root / "cache"

    @property
    def blobs_dir(self) -> Path:
        return self.cache_dir / "blobs"

    @property
    def parts_dir(self) -> Path:
        return self.cache_dir / "parts"

    @property
    def locks_dir(self) -> Path:
        return self.root / ".locks"

    def component_dir(self, component_id: str) -> Path:
        cid = validate_component_id(component_id)
        return self.root / cid

    def versions_dir(self, component_id: str) -> Path:
        return self.component_dir(component_id) / "versions"

    def version_dir(self, component_id: str, version: str, variant: str) -> Path:
        return self.versions_dir(component_id) / version / variant

    def new_temp_dir(self, component_id: str) -> Path:
        base = self.component_dir(component_id)
        base.mkdir(parents=True, exist_ok=True)
        target = base / f".tmp-{uuid.uuid4().hex}"
        target.mkdir()
        return target

    def new_part_path(self) -> Path:
        self.parts_dir.mkdir(parents=True, exist_ok=True)
        return self.parts_dir / f"{uuid.uuid4().hex}.part"

    def part_path(self, component_id: str, sha256: str) -> Path:
        """按 (组件, 内容哈希) 固定下载临时文件，跨重试可续传；同组件安装由组件锁串行。"""
        self.parts_dir.mkdir(parents=True, exist_ok=True)
        owner = validate_component_id(component_id) if component_id else "shared"
        return self.parts_dir / f"{owner}-{normalize_sha256(sha256, required=True)}.part"

    def blob_path(self, sha256: str) -> Path:
        return self.blobs_dir / normalize_sha256(sha256, required=True)

    def component_dirs(self) -> list[Path]:
        """根下像组件目录的子目录（排除 cache/.locks 与隐藏目录、符号链接）。"""
        if not self.root.is_dir():
            return []
        found: list[Path] = []
        try:
            entries = list(self.root.iterdir())
        except OSError:
            return []
        for entry in entries:
            if entry.name in _RESERVED_DIRS or entry.name.startswith("."):
                continue
            try:
                if not entry.is_symlink() and entry.is_dir():
                    found.append(entry)
            except OSError:
                continue
        return sorted(found)

    def rel(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.root).as_posix()
        except (OSError, ValueError):
            return str(path)

    # ---- 锁 ----
    def maintenance_lock(self, timeout: float) -> FileLock:
        return FileLock(self.locks_dir / "_maintenance.lock", timeout=timeout)

    def component_lock(self, component_id: str, timeout: float) -> FileLock:
        cid = validate_component_id(component_id)
        return FileLock(self.locks_dir / f"{cid}.lock", timeout=timeout)

    # ---- 状态 ----
    def load_state(self) -> RegistryState:
        text = None
        for attempt in range(READ_ATTEMPTS):
            try:
                text = self.state_path.read_text(encoding="utf-8")
                break
            except FileNotFoundError:
                return RegistryState()
            except PermissionError:
                if attempt == READ_ATTEMPTS - 1:
                    raise
                time.sleep(READ_RETRY_DELAY * (attempt + 1))
        if text is None or not text.strip():
            raise StateCorrupt(f"状态文件为空或不可读：{self.state_path}")
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise StateCorrupt(f"状态文件不是合法 JSON：{self.state_path}：{exc}") from exc
        return RegistryState.from_dict(data)

    def save_state(self, state: RegistryState) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = state.as_dict()
        fd, tmp = tempfile.mkstemp(
            dir=str(self.root), prefix=f".{self.state_path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=1)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            replace_with_retry(tmp, self.state_path)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    # ---- 审计 ----
    def append_audit(self, event: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        record = {"time": time.time()}
        record.update(event)
        line = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str)
        with open(self.audit_path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
            handle.flush()

    def read_audit(self) -> list[dict]:
        """读取审计（测试/排障用）；坏行跳过。"""
        events: list[dict] = []
        try:
            lines = self.audit_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return events
        for line in lines:
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                events.append(item)
        return events

    # ---- 哈希 ----
    @staticmethod
    def sha256_file(path: Path, *, cancel=None, chunk_size: int = 1024 * 1024) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            while True:
                raise_if_cancelled(cancel)
                block = handle.read(chunk_size)
                if not block:
                    break
                digest.update(block)
        return digest.hexdigest()


__all__ = ["ComponentStore"]
