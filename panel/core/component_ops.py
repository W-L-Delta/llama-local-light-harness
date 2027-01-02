# -*- coding: utf-8 -*-
"""组件维护操作：卸载、清理、启动时陈旧临时清理、固定标记。

作为 ``ComponentManager`` 的 mixin 存在，只使用 self.store / self.index /
self._guard / self._lock_timeout；不单独对外导出。
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from .component_errors import (
    ComponentBusy, ComponentNotInstalled, PinnedError,
)
from .component_model import is_valid_component_id, validate_component_id


class ComponentMaintenanceMixin:
    # ---- 共用小工具 ----
    def _audit(self, event: dict) -> None:
        """审计追加失败不覆盖主流程结果。"""
        try:
            self.store.append_audit(event)
        except Exception:  # noqa: BLE001 - 审计失败只丢失日志
            pass

    def _safe_remove_tree(self, path, errors: list, label: str) -> bool:
        """只删目录/文件本身，不跟随符号链接；失败记入 errors 并返回 False。"""
        try:
            if path.is_symlink() or path.is_file():
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
            return True
        except OSError as exc:
            errors.append(f"{label}: {type(exc).__name__}: {exc}")
            return False

    @staticmethod
    def _linked_targets(state) -> list[Path]:
        """所有 link-only 绑定目标：清理/卸载绝不允许删除它们（即使落在托管目录里）。"""
        targets: list[Path] = []
        for comp in state.components.values():
            for variants in comp.installed.values():
                for rec in variants.values():
                    if rec.install_type == "link-only" and rec.link_path:
                        targets.append(Path(rec.link_path))
        return targets

    @staticmethod
    def _contains(parent: Path, child: Path) -> bool:
        try:
            child.resolve().relative_to(parent.resolve())
            return True
        except (OSError, ValueError):
            return False

    # ---- 固定 ----
    def set_pinned(self, component_id, pinned: bool = True) -> dict:
        cid = validate_component_id(component_id)
        with self._guard([cid]) as state:
            comp = state.components.get(cid)
            if comp is None or (not comp.installed and comp.active is None):
                raise ComponentNotInstalled(f"组件未安装：{cid}", details={"component": cid})
            comp.pinned = bool(pinned)
            self.store.save_state(state)
            self._audit({"event": "pin", "component": cid, "pinned": comp.pinned})
            return {"component": cid, "pinned": comp.pinned}

    # ---- 卸载（显式）----
    def uninstall(self, component_id, *, force: bool = False) -> dict:
        """卸载整个组件：删除该组件版本目录与状态；link-only 只解绑不删目标文件。

        不清理共享 blob 缓存（交给 cleanup / 空间策略）；pinned 组件需 force=True。
        """
        cid = validate_component_id(component_id)
        with self._guard([cid]) as state:
            comp = state.components.get(cid)
            if comp is None or (not comp.installed and comp.active is None and comp.previous is None):
                raise ComponentNotInstalled(f"组件未安装：{cid}", details={"component": cid})
            if comp.pinned and not force:
                raise PinnedError(
                    f"组件 {cid} 已固定，卸载需要显式 force=True", details={"component": cid})
            removed = []
            unbound = []
            kept_paths: list[str] = []
            errors: list[str] = []
            targets = self._linked_targets(state)
            for version in sorted(comp.installed):
                for variant in sorted(comp.installed[version]):
                    rec = comp.installed[version][variant]
                    if rec.install_type == "link-only":
                        unbound.append(rec.link_path)
                        removed.append({
                            "version": version, "variant": variant,
                            "installType": rec.install_type, "path": rec.link_path,
                        })
                        continue
                    path = self.store.version_dir(cid, version, variant)
                    if any(self._contains(path, target) for target in targets):
                        # 绑定目标落在该版本目录内：只解绑状态，保留目录与目标文件。
                        kept_paths.append(str(path))
                        removed.append({
                            "version": version, "variant": variant,
                            "installType": rec.install_type, "path": self.store.rel(path),
                            "kept": True,
                        })
                        continue
                    self._safe_remove_tree(path, errors, f"{cid}/{version}/{variant}")
                    removed.append({
                        "version": version, "variant": variant,
                        "installType": rec.install_type, "path": self.store.rel(path),
                    })
            component_dir = self.store.component_dir(cid)
            protected_dir = any(self._contains(component_dir, target) for target in targets)
            if not errors and component_dir.exists() and not protected_dir:
                self._safe_remove_tree(component_dir, errors, f"{cid}/")
            elif protected_dir:
                kept_paths.append(str(component_dir))
            if errors:
                self._audit({"event": "uninstall-failed", "component": cid, "errors": errors})
                return {
                    "ok": False, "component": cid, "removed": [], "unbound": [],
                    "removedBlobs": [], "errors": errors, "keptPaths": kept_paths,
                }
            del state.components[cid]
            self.store.save_state(state)
            self._audit({"event": "uninstall", "component": cid, "removed": removed,
                         "unbound": list(unbound)})
            return {
                "ok": True, "component": cid, "removed": removed, "unbound": unbound,
                "removedBlobs": [], "errors": [], "keptPaths": kept_paths,
            }

    # ---- 清理（保留 active + previous，不删除仍被引用的 blob）----
    def cleanup(self, component_id=None, *, prune_blobs: bool = True) -> dict:
        target_id = None
        if component_id is not None:
            target_id = validate_component_id(component_id)
            lock_ids = [target_id]
        else:
            hint = self.store.load_state()
            lock_ids = set(hint.components) | set(self.index.ids())
            lock_ids |= {d.name for d in self.store.component_dirs() if is_valid_component_id(d.name)}
        removed_versions: list[dict] = []
        kept: list[dict] = []
        skipped: list[dict] = []
        removed_blobs: list[str] = []
        errors: list[str] = []
        freed = 0
        with self._guard(sorted(lock_ids)) as state:
            linked_targets = self._linked_targets(state)
            targets = [target_id] if target_id else sorted(state.components)
            changed = False
            for cid in targets:
                comp = state.components.get(cid)
                if comp is None:
                    if target_id:
                        raise ComponentNotInstalled(
                            f"组件未安装：{cid}", details={"component": cid})
                    continue
                if comp.pinned:
                    skipped.append({"component": cid, "reason": "pinned"})
                    for version in sorted(comp.installed):
                        for variant in sorted(comp.installed[version]):
                            kept.append({"component": cid, "version": version, "variant": variant})
                    continue
                keep: set[tuple[str, str]] = set()
                if comp.active is not None:
                    keep.add((comp.active.version, comp.active.variant))
                if comp.previous is not None:
                    keep.add((comp.previous.version, comp.previous.variant))
                for version in sorted(list(comp.installed)):
                    for variant in sorted(list(comp.installed.get(version, {}))):
                        rec = comp.record(version, variant)
                        if rec is None:
                            continue
                        if (version, variant) in keep:
                            kept.append({"component": cid, "version": version, "variant": variant})
                            continue
                        if rec.install_type != "link-only":
                            path = self.store.version_dir(cid, version, variant)
                            if any(self._contains(path, target) for target in linked_targets):
                                kept.append({"component": cid, "version": version,
                                             "variant": variant, "reason": "linked-target"})
                                continue
                            if path.exists() or path.is_symlink():
                                if not self._safe_remove_tree(path, errors, f"{cid}/{version}/{variant}"):
                                    kept.append({"component": cid, "version": version,
                                                 "variant": variant, "reason": "remove-failed"})
                                    continue
                            removed_versions.append({
                                "component": cid, "version": version, "variant": variant,
                                "installType": rec.install_type, "path": self.store.rel(path),
                            })
                        else:
                            # link-only：只从状态/安装表摘除，外部目标文件一律不碰。
                            removed_versions.append({
                                "component": cid, "version": version, "variant": variant,
                                "installType": rec.install_type, "path": rec.link_path,
                                "unbound": True,
                            })
                        comp.remove(version, variant)
                        changed = True
                if comp.previous is not None and comp.record(
                        comp.previous.version, comp.previous.variant) is None:
                    comp.previous = None
                    changed = True
                versions_root = self.store.versions_dir(cid)
                if versions_root.is_dir():
                    for child in list(versions_root.iterdir()):
                        try:
                            if (child.is_dir() and not child.is_symlink()
                                    and not any(child.iterdir())):
                                child.rmdir()
                        except OSError:
                            continue
            if changed:
                self.store.save_state(state)
            if prune_blobs:
                referenced: set[str] = set()
                for comp in state.components.values():
                    for variants in comp.installed.values():
                        for rec in variants.values():
                            if rec.install_type != "link-only" and rec.sha256:
                                referenced.add(rec.sha256)
                            dep_blobs = rec.extra.get("packageBlobs")
                            for dep_sha in dep_blobs if isinstance(dep_blobs, (list, tuple)) else []:
                                if isinstance(dep_sha, str) and dep_sha:
                                    referenced.add(dep_sha)
                blobs_dir = self.store.blobs_dir
                if blobs_dir.is_dir():
                    for entry in sorted(blobs_dir.iterdir(), key=lambda p: p.name):
                        if entry.name in referenced:
                            continue
                        if entry.is_dir() and not entry.is_symlink():
                            continue
                        try:
                            size = 0
                            if entry.is_file() and not entry.is_symlink():
                                size = entry.stat().st_size
                            entry.unlink()
                            removed_blobs.append(entry.name)
                            freed += size
                        except OSError as exc:
                            errors.append(f"blob {entry.name}: {type(exc).__name__}: {exc}")
            self._audit({"event": "cleanup", "component": target_id,
                         "removedVersions": removed_versions,
                         "removedBlobs": removed_blobs, "errors": errors})
            return {
                "ok": not errors, "removedVersions": removed_versions,
                "removedBlobs": removed_blobs, "kept": kept, "skipped": skipped,
                "errors": errors, "freedBytes": freed,
            }

    # ---- 启动时陈旧临时清理（绝不删 active / state）----
    def cleanup_stale(self, *, older_than_seconds: float = 3600.0) -> dict:
        cutoff = time.time() - max(0.0, float(older_than_seconds))
        removed: list[str] = []
        skipped: list[str] = []
        errors: list[str] = []

        def stale(entry) -> bool:
            try:
                return entry.stat().st_mtime <= cutoff
            except OSError:
                return False

        with self.store.maintenance_lock(self._lock_timeout):
            for comp_dir in self.store.component_dirs():
                cid = comp_dir.name
                if not is_valid_component_id(cid):
                    continue
                try:
                    with self.store.component_lock(cid, min(self._lock_timeout, 1.0)):
                        for child in list(comp_dir.iterdir()):
                            if not child.name.startswith(".tmp-"):
                                continue
                            if not stale(child):
                                continue
                            if self._safe_remove_tree(child, errors, self.store.rel(child)):
                                removed.append(self.store.rel(child))
                except ComponentBusy:
                    skipped.append(cid)
            for directory, match in (
                (self.store.parts_dir,
                 lambda n: n.endswith(".part") or n.endswith(".part.json") or n.startswith(".tmp")),
                (self.store.blobs_dir, lambda n: n.startswith(".tmp") or n.endswith(".tmp")),
            ):
                if not directory.is_dir():
                    continue
                for entry in list(directory.iterdir()):
                    if not match(entry.name) or not stale(entry):
                        continue
                    if entry.is_dir() and not entry.is_symlink():
                        try:
                            shutil.rmtree(entry)
                            removed.append(self.store.rel(entry))
                        except OSError as exc:
                            errors.append(f"{entry.name}: {type(exc).__name__}: {exc}")
                        continue
                    try:
                        entry.unlink()
                        removed.append(self.store.rel(entry))
                    except OSError as exc:
                        errors.append(f"{entry.name}: {type(exc).__name__}: {exc}")
            if self.store.root.is_dir():
                for entry in list(self.store.root.iterdir()):
                    if not (entry.name.startswith(".state.json.") and entry.name.endswith(".tmp")):
                        continue
                    if not entry.is_file() or entry.is_symlink() or not stale(entry):
                        continue
                    try:
                        entry.unlink()
                        removed.append(self.store.rel(entry))
                    except OSError as exc:
                        errors.append(f"{entry.name}: {type(exc).__name__}: {exc}")
            self._audit({"event": "cleanup-stale", "removed": removed, "errors": errors})
        return {"ok": not errors, "removed": removed, "skipped": skipped, "errors": errors}
