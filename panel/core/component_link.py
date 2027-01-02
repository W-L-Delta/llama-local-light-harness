# -*- coding: utf-8 -*-
"""组件绑定（link-only）与回滚操作；作为 ComponentManager 的 mixin。

- link-only 只登记外部路径，不复制、不删除目标文件；
- 回滚只移动 active/previous 指针（逻辑 ID 解析随指针生效），先校验上一版本
  仍存在、平台/依赖仍满足、可执行入口可运行、可运行回调通过，失败保留当前 active。
"""
from __future__ import annotations

import copy
import time
from pathlib import Path
from typing import Mapping

from .component_archive import verify_layout
from .component_errors import (
    ChecksumMismatch, ComponentNotInstalled, InstallVerificationError, LinkError,
    NoPreviousVersion, RequirementNotMet, RollbackError, UnsupportedInstallType,
    VariantMismatch, VersionConflict,
)
from .component_index import check_requires
from .component_model import (
    ActiveRef, InstallContext, InstallResult, RollbackResult, expand_path,
    normalize_sha256, raise_if_cancelled, validate_component_id, validate_variant,
    validate_version,
)
from .component_state import ComponentState, InstalledRecord


class ComponentLinkMixin:
    # ---- link-only ----
    def link(self, component_id, version, variant, path, *, sha256=None, cancel=None,
             post_install=None) -> InstallResult:
        """绑定已有本地文件/目录（link-only）；只登记，不复制也不删除目标。"""
        cid = validate_component_id(component_id)
        ver = validate_version(version)
        var = validate_variant(variant)
        spec = self.index.variant(cid, ver, var)
        self._check_variant(spec, cid, ver, var)
        if spec.install_type != "link-only":
            raise UnsupportedInstallType(
                f"组件 {cid} 变体 {var} 不是 link-only（installType={spec.install_type}）；"
                "请用 install()", details={"component": cid, "version": ver, "variant": var})
        raise_if_cancelled(cancel)
        raw = str(path or "").strip()
        if not raw:
            raise LinkError("link-only 需要提供要绑定的本地路径")
        target = expand_path(raw)
        if not target.exists():
            raise LinkError(f"绑定路径不存在：{target}", details={"path": str(target)})
        try:
            target = target.resolve()
        except OSError as exc:
            raise LinkError(f"绑定路径无法解析：{target}：{exc}") from exc
        if not target.is_file() and not target.is_dir():
            raise LinkError("绑定路径不是普通文件或目录", details={"path": str(target)})
        if sha256:
            expected = normalize_sha256(sha256, required=True)
            if spec.sha256 and expected != normalize_sha256(spec.sha256):
                raise ChecksumMismatch("传入的 sha256 与索引不一致")
        else:
            expected = normalize_sha256(spec.sha256)
        if expected and not target.is_file():
            raise LinkError("绑定目录不支持 SHA-256 校验；请留空 sha256 或改用文件绑定")
        new_ref = ActiveRef(ver, var)
        with self._guard([cid]) as state:
            check_requires(spec.requires, tlh_version=self._tlh_version,
                           hardware=self._hardware,
                           active_versions=self._active_versions(state), component_id=cid,
                           version=ver, variant=var)
            comp = state.components.get(cid)
            existing = comp.record(ver, var) if comp is not None else None
            if existing is not None and (existing.install_type != "link-only"
                                         or existing.link_path != str(target)):
                raise VersionConflict(
                    f"组件 {cid} 的 {ver}/{var} 已登记为其它内容/路径，拒绝覆盖"
                    f"（已记录 installType={existing.install_type} path={existing.link_path!r}）",
                    details={"component": cid, "version": ver, "variant": var})
            try:
                entry_path = verify_layout(target, files=tuple(spec.files), entry=spec.entry,
                                           command=tuple(spec.command))
            except InstallVerificationError as exc:
                raise LinkError(f"绑定路径布局校验失败：{exc}",
                                details={"path": str(target)}) from exc
            file_sha = ""
            size = 0
            verified = False
            if target.is_file():
                size = target.stat().st_size
                try:
                    file_sha = self.store.sha256_file(target, cancel=cancel)
                except OSError as exc:
                    raise LinkError(f"无法读取绑定文件：{exc}") from exc
                if expected and file_sha != expected:
                    raise ChecksumMismatch(
                        f"绑定文件 SHA-256 不匹配（期望 {expected}，实际 {file_sha}）",
                        details={"path": str(target), "expected": expected, "actual": file_sha})
                verified = bool(expected)
            comp = state.components.get(cid)
            previous_ref = comp.active if comp is not None else None
            if (existing is not None and comp is not None and comp.active == new_ref
                    and existing.link_path == str(target) and existing.verified == verified
                    and existing.sha256 == (expected or file_sha)):
                return InstallResult(
                    cid, ver, var, "link-only", str(target), str(entry_path), verified,
                    installed=False, reused=True, switched=False, already_active=True,
                    previous=comp.previous, source=dict(existing.source))
            ctx = InstallContext(
                component_id=cid, version=ver, variant=var, root=target, entry=entry_path,
                install_type="link-only", verified=verified, previous=previous_ref,
                required_files=tuple(spec.files), command=tuple(spec.command))
            self._run_post_install(spec, ctx, post_install, cancel)
            record = InstalledRecord(
                sha256=expected or file_sha, size=size, install_type="link-only",
                installed_at=time.time(), source={"link": str(target)}, entry=spec.entry,
                command=list(spec.command), platform=spec.platform, arch=spec.arch,
                backend=spec.backend, verified=verified, requires=dict(spec.requires),
                link_path=str(target), blob_sha="", files=list(spec.files))
            new_state = copy.deepcopy(state)
            new_comp = new_state.components.get(cid)
            if new_comp is None:
                new_comp = ComponentState()
                new_state.components[cid] = new_comp
            new_comp.put(ver, var, record)
            old_active = new_comp.active
            switched = old_active != new_ref
            if old_active is not None and switched:
                new_comp.previous = old_active
            new_comp.active = new_ref
            new_comp.variant = var
            new_comp.verified = verified
            new_comp.source = dict(record.source)
            self.store.save_state(new_state)
            self._audit({"event": "link", "component": cid, "version": ver, "variant": var,
                         "target": str(target), "verified": verified,
                         "switched": switched,
                         "previous": old_active.as_dict() if old_active else None})
            return InstallResult(
                cid, ver, var, "link-only", str(target), str(entry_path), verified,
                installed=False, reused=existing is not None, switched=switched,
                already_active=False,
                previous=old_active if switched else new_comp.previous,
                source=dict(record.source))

    # ---- 回滚 ----
    def rollback(self, component_id, *, cancel=None) -> RollbackResult:
        """切回 previous；先校验 previous 仍在、平台/依赖仍满足、可运行回调通过。"""
        cid = validate_component_id(component_id)
        raise_if_cancelled(cancel)
        with self._guard([cid]) as state:
            comp = state.components.get(cid)
            if comp is None or comp.active is None:
                raise ComponentNotInstalled(f"组件 {cid} 没有 active 版本，无法回滚",
                                            details={"component": cid})
            prev = comp.previous
            if prev is None:
                raise NoPreviousVersion(f"组件 {cid} 没有可回滚的上一版本",
                                        details={"component": cid})
            target = comp.record(prev.version, prev.variant)
            if target is None:
                raise RollbackError(
                    f"组件 {cid} 的 previous 记录已不存在：{prev.version}/{prev.variant}；"
                    "保留当前 active",
                    details={"component": cid, "previous": prev.as_dict()})
            try:
                self._check_record_platform(target, cid, prev.version, prev.variant)
            except VariantMismatch as exc:
                raise RollbackError(
                    f"上一版本 {prev.version}/{prev.variant} 与当前平台不匹配，保留当前 active",
                    details={"component": cid, "previous": prev.as_dict()}) from exc
            try:
                check_requires(target.requires, tlh_version=self._tlh_version,
                               hardware=self._hardware,
                               active_versions=self._active_versions(state),
                               component_id=cid, version=prev.version, variant=prev.variant)
            except RequirementNotMet as exc:
                raise RollbackError(
                    f"上一版本 {prev.version}/{prev.variant} 的依赖当前不满足，保留当前 active：{exc}",
                    details={"component": cid, "previous": prev.as_dict()}) from exc
            base = self._record_root(cid, prev.version, prev.variant, target)
            try:
                entry_path = verify_layout(base, files=tuple(target.files),
                                           entry=target.entry, command=tuple(target.command))
            except InstallVerificationError as exc:
                raise RollbackError(
                    f"上一版本 {prev.version}/{prev.variant} 的文件已缺失/不可运行，"
                    f"保留当前 active：{exc}",
                    details={"component": cid, "previous": prev.as_dict()}) from exc
            old_active = comp.active
            ctx = InstallContext(
                component_id=cid, version=prev.version, variant=prev.variant, root=base,
                entry=entry_path, install_type=target.install_type,
                verified=bool(target.verified), previous=old_active,
                required_files=tuple(target.files), command=tuple(target.command))
            self._run_health_check(cid, ctx)
            raise_if_cancelled(cancel)
            new_state = copy.deepcopy(state)
            new_comp = new_state.components[cid]
            new_comp.previous = old_active
            new_comp.active = prev
            new_comp.variant = prev.variant
            new_comp.verified = bool(target.verified)
            new_comp.source = dict(target.source)
            self.store.save_state(new_state)
            command = self._expand_command(target.command, entry_path,
                                           base if base.is_dir() else base.parent)
            self._audit({"event": "rollback", "component": cid, "version": prev.version,
                         "variant": prev.variant, "from": old_active.as_dict(),
                         "previous": old_active.as_dict()})
            return RollbackResult(
                component_id=cid, version=prev.version, variant=prev.variant,
                path=str(base), command=command, previous=old_active,
                rolled_back_from=old_active)

    def _run_health_check(self, cid: str, ctx: InstallContext) -> None:
        check = self._health_check
        if isinstance(check, Mapping):
            check = check.get(cid) or check.get("*")
        if check is None:
            return
        if not callable(check):
            raise RollbackError("health_check 注入必须是可调用对象或 组件 id -> 回调 映射",
                                details={"component": cid})
        try:
            result = check(ctx)
        except RollbackError:
            raise
        except Exception as exc:  # noqa: BLE001 - 回调异常统一转回滚失败
            raise RollbackError(
                f"上一版本可运行校验回调失败：{type(exc).__name__}: {exc}；保留当前 active",
                details={"component": cid}) from exc
        if result is False:
            raise RollbackError(
                f"上一版本 {ctx.version}/{ctx.variant} 可运行校验未通过；保留当前 active",
                details={"component": cid, "version": ctx.version, "variant": ctx.variant})


__all__ = ["ComponentLinkMixin"]
