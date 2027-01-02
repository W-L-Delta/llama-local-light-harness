# -*- coding: utf-8 -*-
"""组件管理内核（不接 UI / API）的公开入口。

职责：按逻辑组件 id 安装 / 切换 / 解析 / 回滚 / 卸载本地组件；数据放在可注入的
``components`` 根目录。设计基线为 TLH 系统重构设计 §12 与 §14.2 第 7 条。

边界（明确不做）：
- container 安装不执行 docker / 拉取镜像（抛 UnsupportedInstallType）；
- node-package / python-package 只解压预打包归档，不运行 npm / pip 联网解析依赖；
- link-only 只登记绑定，不复制/不删除外部文件；未提供哈希绑定时为 verified=False；
- tlh 自更新只做“暂存新版本 + 切换 active/previous + 回滚”状态，不替换运行中的 exe；
- 不自动检查更新、不自动换版本/变体，所有变更都来自显式调用。
"""
from __future__ import annotations

import copy
import os
import shutil
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, Mapping

from .component_archive import safe_extract, verify_layout
from .component_errors import (
    ComponentError, ComponentNotInstalled, ComponentSpecError,
    ChecksumMismatch, DownloadError, DownloadTooLarge, InstallCancelled,
    InstallVerificationError, LinkError, PostInstallError,
    ResourceUnavailable, SizeMismatch, SourceError, UnsupportedInstallType,
    VariantMismatch, VersionConflict,
)
from .component_fetch import default_download, validate_source_url
from .component_index import ComponentIndex, check_requires, normalize_hardware, variant_matches
from .component_model import (
    ARCHIVE_TYPES, DOWNLOAD_TYPES, ActiveRef, DEFAULT_DOWNLOAD_TIMEOUT,
    DEFAULT_LOCK_TIMEOUT, DEFAULT_MAX_DOWNLOAD_BYTES, DEFAULT_MAX_ENTRIES,
    DEFAULT_MAX_ENTRY_BYTES, DEFAULT_MAX_EXTRACTED_BYTES, InstallContext, InstallResult,
    PACKAGE_TYPES, ResolvedComponent, RollbackResult, detect_platform, expand_path,
    is_cancelled, normalize_arch, normalize_platform, raise_if_cancelled,
    split_relative_path, validate_component_id, validate_variant, validate_version,
)
from .component_ops import ComponentMaintenanceMixin
from .component_link import ComponentLinkMixin
from .component_package import (
    ComponentPackageMixin, builtin_post_install, cleanup_created_blobs, place_package,
)
from .component_state import ComponentState, InstalledRecord
from .component_store import ComponentStore


def _positive_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ComponentSpecError(f"{name} 必须是正整数")
    return value


class ComponentManager(ComponentMaintenanceMixin, ComponentLinkMixin, ComponentPackageMixin):
    """组件管理内核；所有公开方法线程安全（维护锁跨进程串行化变更）。"""

    def __init__(self, root=None, index=None, *, tlh_version=None, hardware=None,
                 platform=None, arch=None, fetch=None, opener=None,
                 post_install=None, health_check=None,
                 max_download_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES,
                 max_entries: int = DEFAULT_MAX_ENTRIES,
                 max_extracted_bytes: int = DEFAULT_MAX_EXTRACTED_BYTES,
                 max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES,
                 lock_timeout: float = DEFAULT_LOCK_TIMEOUT,
                 download_timeout: float = DEFAULT_DOWNLOAD_TIMEOUT):
        from .component_model import default_components_root

        self.root = (expand_path(root) if root is not None
                     else default_components_root())
        self.store = ComponentStore(self.root)
        if index is None:
            self.index = ComponentIndex({})
        elif isinstance(index, ComponentIndex):
            self.index = index
        elif isinstance(index, (str, Path)):
            self.index = ComponentIndex.from_file(index)
        else:
            self.index = ComponentIndex.from_dict(index)
        self._tlh_version = str(tlh_version) if tlh_version not in (None, "") else None
        self._hardware = normalize_hardware(hardware)
        detected_platform, detected_arch = detect_platform()
        self._platform = normalize_platform(platform if platform else detected_platform)
        self._arch = normalize_arch(arch if arch else detected_arch)
        if fetch is not None and not callable(fetch):
            raise ComponentSpecError("fetch 注入必须是可调用对象")
        self._fetch = fetch
        if opener is not None and not callable(getattr(opener, "open", None)):
            raise ComponentSpecError("opener 注入必须提供 open(request, timeout=...)")
        self._opener = opener
        mapping = {} if post_install is None else post_install
        if not isinstance(mapping, Mapping):
            raise ComponentSpecError("post_install 注入必须是 步骤名 -> 回调 的映射")
        for name, callback in mapping.items():
            if not callable(callback):
                raise ComponentSpecError(f"post_install 回调不可调用：{name!r}")
        self._post_install = {str(k): v for k, v in mapping.items()}
        self._health_check = health_check
        self._max_download_bytes = _positive_int("max_download_bytes", max_download_bytes)
        self._max_entries = _positive_int("max_entries", max_entries)
        self._max_extracted_bytes = _positive_int("max_extracted_bytes", max_extracted_bytes)
        self._max_entry_bytes = _positive_int("max_entry_bytes", max_entry_bytes)
        if isinstance(lock_timeout, bool) or float(lock_timeout) < 0:
            raise ComponentSpecError("lock_timeout 必须是非负数")
        if float(download_timeout) <= 0:
            raise ComponentSpecError("download_timeout 必须是正数")
        self._lock_timeout = float(lock_timeout)
        self._download_timeout = float(download_timeout)

    # ---- 锁 / 状态辅助 ----
    @contextmanager
    def _guard(self, component_ids=()):
        ids = sorted({validate_component_id(cid) for cid in component_ids if cid})
        with self.store.maintenance_lock(self._lock_timeout):
            with ExitStack() as stack:
                for cid in ids:
                    stack.enter_context(self.store.component_lock(cid, self._lock_timeout))
                yield self.store.load_state()

    def _active_versions(self, state) -> dict[str, str]:
        return {cid: comp.active.version for cid, comp in state.components.items()
                if comp.active is not None}

    def _check_variant(self, spec, cid: str, version: str, variant: str) -> None:
        if not variant_matches(spec, self._platform, self._arch):
            raise VariantMismatch(
                f"变体 {variant} 面向 {spec.platform}-{spec.arch}，当前平台是 "
                f"{self._platform}-{self._arch}；拒绝安装错变体，不自动换变体",
                details={"component": cid, "version": version, "variant": variant,
                         "platform": self._platform, "arch": self._arch})

    def _select_version(self, cid: str, version) -> str:
        if version is None or str(version).strip() == "":
            return self.index.pick_version(cid)
        return self.index.version(cid, validate_version(version)).version

    def _select_variant(self, cid: str, version: str, variant) -> str:
        if variant is None or str(variant).strip() == "":
            return self.index.pick_variant(cid, version, platform=self._platform, arch=self._arch)
        return self.index.variant(cid, version, validate_variant(variant)).name

    def snapshot(self, component_id=None) -> dict:
        """返回状态文件的可序列化快照（只读，不触碰锁/索引）。"""
        state = self.store.load_state()
        if component_id is not None:
            cid = validate_component_id(component_id)
            comp = state.components.get(cid)
            return {"schemaVersion": state.schema_version,
                    "components": {cid: comp.as_dict()} if comp is not None else {}}
        return state.as_dict()

    # ---- 逻辑 ID 解析 ----
    def resolve(self, component_id) -> ResolvedComponent:
        """按逻辑 id 返回 active 的路径与命令；缺失/不兼容/错变体都显式报错。"""
        cid = validate_component_id(component_id)
        state = self.store.load_state()
        comp = state.components.get(cid)
        if comp is None or comp.active is None:
            raise ComponentNotInstalled(
                f"组件 {cid} 没有 active 版本（未安装或已卸载）；可重新 install 或 rollback",
                details={"component": cid})
        ref = comp.active
        rec = comp.record(ref.version, ref.variant)
        if rec is None:
            raise ComponentNotInstalled(
                f"组件 {cid} 的 active 指向不存在的记录 {ref.version}/{ref.variant}；"
                "不静默换版本，请 cleanup / 重新安装",
                details={"component": cid, "active": ref.as_dict()})
        self._check_record_platform(rec, cid, ref.version, ref.variant)
        check_requires(rec.requires, tlh_version=self._tlh_version, hardware=self._hardware,
                       active_versions=self._active_versions(state), component_id=cid,
                       version=ref.version, variant=ref.variant)
        base = self._record_root(cid, ref.version, ref.variant, rec)
        entry_path = verify_layout(base, files=tuple(rec.files), entry=rec.entry,
                                   command=tuple(rec.command))
        command = self._expand_command(rec.command, entry_path,
                                       base if base.is_dir() else base.parent)
        return ResolvedComponent(
            component_id=cid, version=ref.version, variant=ref.variant,
            install_type=rec.install_type, path=base, entry=entry_path,
            command=command, verified=bool(rec.verified))

    # ---- 记录 / 布局辅助 ----
    def _record_root(self, cid: str, version: str, variant: str,
                     rec: InstalledRecord) -> Path:
        if rec.install_type == "link-only":
            if not rec.link_path:
                raise InstallVerificationError("link-only 记录缺少 linkPath")
            return Path(rec.link_path)
        return self.store.version_dir(cid, version, variant)

    def _check_record_platform(self, rec: InstalledRecord, cid: str, version: str,
                               variant: str) -> None:
        platform = normalize_platform(rec.platform)
        arch = normalize_arch(rec.arch)
        if not platform or not arch:
            raise VariantMismatch(
                f"组件 {cid} 已安装记录 {version}/{variant} 缺少平台/架构信息，无法确认兼容",
                details={"component": cid, "version": version, "variant": variant})
        if platform not in ("any", self._platform) or arch not in ("any", self._arch):
            raise VariantMismatch(
                f"组件 {cid} 已安装变体 {variant} 面向 {platform}-{arch}，当前平台是 "
                f"{self._platform}-{self._arch}；不自动换变体，请重新安装匹配变体或 rollback",
                details={"component": cid, "version": version, "variant": variant,
                         "platform": self._platform, "arch": self._arch})

    def _expand_command(self, template, entry_path: Path, base_dir: Path) -> tuple:
        out = [str(token).replace("{entry}", str(entry_path)).replace("{dir}", str(base_dir))
               for token in template]
        return tuple(out) if out else (str(entry_path),)

    # ---- 安装 ----
    def install(self, component_id, version=None, variant=None, *, cancel=None,
                post_install=None) -> InstallResult:
        """安装/切换到显式版本与变体；重复调用同目标是幂等的。"""
        cid = validate_component_id(component_id)
        ver = self._select_version(cid, version)
        var = self._select_variant(cid, ver, variant)
        spec = self.index.variant(cid, ver, var)
        self._check_variant(spec, cid, ver, var)
        if spec.install_type == "container":
            raise UnsupportedInstallType(
                f"组件 {cid} 变体 {var} 是 container：本内核不执行 docker 拉取/启动；"
                "请由外部容器运行时准备后使用 link-only 或先手工安装",
                details={"component": cid, "version": ver, "variant": var})
        if spec.install_type == "link-only":
            raise LinkError(
                f"变体 {var} 是 link-only：必须用 link() 绑定已有的本地路径，不会下载",
                details={"component": cid, "version": ver, "variant": var})
        if spec.install_type not in DOWNLOAD_TYPES:
            raise UnsupportedInstallType(
                f"组件 {cid} 变体 {var} 的 installType={spec.install_type} 不支持",
                details={"component": cid, "version": ver, "variant": var})
        raise_if_cancelled(cancel)
        new_ref = ActiveRef(ver, var)
        with self._guard([cid]) as state:
            check_requires(spec.requires, tlh_version=self._tlh_version,
                           hardware=self._hardware,
                           active_versions=self._active_versions(state), component_id=cid,
                           version=ver, variant=var)
            comp = state.components.get(cid)
            existing = comp.record(ver, var) if comp is not None else None
            target_dir = self.store.version_dir(cid, ver, var)
            if existing is not None:
                if (existing.install_type != spec.install_type
                        or existing.sha256 != spec.sha256):
                    raise VersionConflict(
                        f"组件 {cid} 的 {ver}/{var} 已登记为不同内容"
                        f"（已记录 installType={existing.install_type} sha={existing.sha256[:12]}…，"
                        f"索引要求 installType={spec.install_type} sha={spec.sha256[:12]}…）；"
                        "拒绝覆盖，请显式卸载/清理或改用其它版本/变体",
                        details={"component": cid, "version": ver, "variant": var})
            elif target_dir.exists() or target_dir.is_symlink():
                raise VersionConflict(
                    f"目标版本目录已存在但状态未登记：{target_dir}；拒绝覆盖",
                    details={"component": cid, "version": ver, "variant": var})
            reuse_dir = bool(existing is not None and existing.sha256 == spec.sha256
                             and target_dir.is_dir() and not target_dir.is_symlink())
            if reuse_dir:
                reuse_entry = verify_layout(
                    target_dir, files=tuple(existing.files), entry=existing.entry,
                    command=tuple(existing.command))
                if comp is not None and comp.active == new_ref:
                    return InstallResult(
                        cid, ver, var, existing.install_type, str(target_dir),
                        str(reuse_entry), bool(existing.verified),
                        installed=False, reused=True, switched=False, already_active=True,
                        previous=comp.previous, source=dict(existing.source))
            created_dir = False
            blob_created = False
            blob_sha = ""
            created_blobs: list[str] = []
            try:
                if reuse_dir:
                    record = existing
                else:
                    blob_sha, blob_path, blob_created, used_url = self._ensure_blob(spec, cancel, cid)
                    self._place_version(cid, ver, var, spec, blob_path, cancel, created_blobs)
                    created_dir = True
                    record = self._new_record(spec, used_url, blob_sha)
                base = target_dir
                entry_path = verify_layout(base, files=tuple(record.files), entry=record.entry,
                                           command=tuple(record.command))
                previous_ref = comp.active if comp is not None else None
                ctx = InstallContext(
                    component_id=cid, version=ver, variant=var, root=base, entry=entry_path,
                    install_type=record.install_type, verified=record.verified,
                    previous=previous_ref, required_files=tuple(record.files),
                    command=tuple(record.command))
                self._run_post_install(spec, ctx, post_install, cancel)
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
                new_comp.verified = bool(record.verified)
                new_comp.source = dict(record.source)
                self.store.save_state(new_state)
                self._audit({
                    "event": "install", "component": cid, "version": ver, "variant": var,
                    "installType": record.install_type, "sha256": record.sha256,
                    "source": dict(record.source), "newDirectory": created_dir,
                    "switched": switched, "previous": old_active.as_dict() if old_active else None,
                })
                return InstallResult(
                    cid, ver, var, record.install_type, str(base), str(entry_path),
                    bool(record.verified), installed=created_dir, reused=reuse_dir,
                    switched=switched, already_active=False,
                    previous=old_active if switched else new_comp.previous,
                    source=dict(record.source))
            except Exception as exc:  # noqa: BLE001 - 统一回滚新建目录/缓存并记录审计
                if created_dir:
                    self._cleanup_created(target_dir)
                if blob_created and blob_sha:
                    try:
                        if not self._blob_referenced(state, blob_sha):
                            _unlink_best_effort(self.store.blob_path(blob_sha))
                    except OSError:
                        pass
                cleanup_created_blobs(self, state, created_blobs)
                self._audit({
                    "event": "install-failed", "component": cid, "version": ver,
                    "variant": var, "code": getattr(exc, "code", "component_error"),
                    "error": str(exc)[:500],
                })
                raise

    @staticmethod
    def _new_record(spec, used_url: str, blob_sha: str) -> InstalledRecord:
        source = {"url": used_url or spec.url, "sha256": spec.sha256}
        if not used_url:
            source["cached"] = True
        if spec.mirrors:
            source["mirrors"] = list(spec.mirrors)
        deps = [dep.sha256 for dep in getattr(spec, "dependencies", ())]
        return InstalledRecord(
            sha256=spec.sha256, size=spec.size, install_type=spec.install_type,
            installed_at=time.time(), source=source, entry=spec.entry,
            command=list(spec.command), platform=spec.platform, arch=spec.arch,
            backend=spec.backend, verified=True, requires=dict(spec.requires),
            link_path="", blob_sha=blob_sha, files=list(spec.files),
            extra={"packageBlobs": deps} if deps else {})

    def _cleanup_created(self, target_dir: Path) -> None:
        try:
            shutil.rmtree(target_dir, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            parent = target_dir.parent
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass

    @staticmethod
    def _blob_referenced(state, sha: str) -> bool:
        for comp in state.components.values():
            for variants in comp.installed.values():
                for rec in variants.values():
                    blobs = rec.extra.get("packageBlobs")
                    if rec.install_type != "link-only" and (
                            rec.sha256 == sha or (isinstance(blobs, (list, tuple)) and sha in blobs)):
                        return True
        return False

    def _resource_lease(self, spec, phase: str, component_id: str = ""):
        """按索引声明的大小申请 storage 租约；无大小信息时按上限保守回退。"""
        from . import resource_runtime
        from .resource_governor import ResourceGovernorError

        declared = max(0, int(spec.size or 0))
        if declared <= 0:
            download, extracted = self._max_download_bytes, self._max_extracted_bytes
        else:
            download = declared
            extracted = (declared if spec.install_type == "single-binary" else
                         min(self._max_extracted_bytes, max(declared * 4, 64 * 1024 ** 2)))
        ram = min(64 * 1024 ** 2, max(1024 ** 2, download // 16))
        disk = download if phase == "download" else download + extracted
        try:
            return resource_runtime.acquire_operation(
                "component-" + phase, owner="install", agent_id="background",
                request_id=f"component-{phase}:{uuid.uuid4().hex[:12]}",
                ram_bytes=ram, disk_bytes=disk,
                timeout_ms=resource_runtime.OPERATION_TIMEOUT_MS, track_wait=False)
        except ResourceGovernorError as exc:
            raise ResourceUnavailable(
                f"资源准入未通过，组件安装未开始：{exc}",
                details={"component": component_id, "phase": phase,
                         "ramBytes": ram, "diskBytes": disk}) from exc

    def _fetch_to_part(self, spec, part: Path, url: str, cancel) -> None:
        limit = self._max_download_bytes
        if spec.size > limit:
            raise DownloadTooLarge(
                f"索引声明的来源大小 {spec.size} 超过下载上限 {limit}；拒绝下载",
                details={"url": url, "size": spec.size, "limit": limit})
        if spec.size and spec.size < limit:
            limit = spec.size
        raise_if_cancelled(cancel)
        if self._fetch is not None:
            try:
                self._fetch(url, part, max_bytes=limit, cancel=cancel)
            except ComponentError:
                raise
            except Exception as exc:  # noqa: BLE001 - 注入下载器异常转下载错误
                if is_cancelled(cancel):
                    raise InstallCancelled("安装已取消") from exc
                raise DownloadError(
                    f"下载失败：{url}：{type(exc).__name__}: {exc}",
                    details={"url": url}) from exc
        else:
            default_download(url, part, max_bytes=limit, cancel=cancel, opener=self._opener,
                             timeout=self._download_timeout)
        raise_if_cancelled(cancel)
        if not part.is_file():
            raise DownloadError(f"下载没有生成临时文件：{url}", details={"url": url})
        try:
            size = part.stat().st_size
        except OSError as exc:
            raise DownloadError(f"无法读取下载临时文件：{exc}", details={"url": url}) from exc
        if size > limit:
            raise DownloadTooLarge(
                f"下载内容 {size} 字节超过上限 {limit}", details={"url": url})
        if spec.size and size != spec.size:
            raise SizeMismatch(
                f"来源大小校验失败（期望 {spec.size}，实际 {size}）：{url}",
                details={"url": url, "expected": spec.size, "actual": size})

    def _ensure_blob(self, spec, cancel, component_id: str = "") -> tuple[str, Path, bool, str]:
        """返回 (sha, blob 路径, 本次是否新建 blob, 实际使用的来源 URL)。"""
        blob = self.store.blob_path(spec.sha256)
        if blob.is_file() and not blob.is_symlink():
            try:
                same_size = blob.stat().st_size == spec.size
                if same_size and self.store.sha256_file(blob, cancel=cancel) == spec.sha256:
                    return spec.sha256, blob, False, ""
            except InstallCancelled:
                raise
            except OSError:
                pass
        urls = [spec.url] + [m for m in spec.mirrors if m and m != spec.url]
        lease = self._resource_lease(spec, "download", component_id)
        part = self.store.new_part_path()
        errors: list[dict] = []
        try:
            for url in urls:
                raise_if_cancelled(cancel)
                try:
                    part.unlink()
                except OSError:
                    pass
                try:
                    validate_source_url(url)
                    self._fetch_to_part(spec, part, url, cancel)
                    actual = self.store.sha256_file(part, cancel=cancel)
                    if actual != spec.sha256:
                        raise ChecksumMismatch(
                            f"来源 SHA-256 校验失败（期望 {spec.sha256}，实际 {actual}）：{url}",
                            details={"url": url, "expected": spec.sha256, "actual": actual})
                    if part.stat().st_size != spec.size:
                        raise SizeMismatch(f"来源大小校验失败：{url}", details={"url": url})
                except InstallCancelled:
                    raise
                except (ChecksumMismatch, SizeMismatch) as exc:
                    errors.append({"url": url, "code": exc.code, "error": str(exc)})
                    if url == urls[-1]: raise
                except (SourceError, DownloadError) as exc:
                    errors.append({"url": url, "code": exc.code, "error": str(exc)})
                    continue
                try:
                    blob.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(part, blob)
                except OSError as exc:
                    raise DownloadError(f"无法写入缓存 blob：{exc}", details={"url": url}) from exc
                return spec.sha256, blob, True, url
            if errors and all(item["code"] == SourceError.code for item in errors):
                raise SourceError(
                    "所有下载来源都不可用：" + "；".join(
                        f"{e['url']}: {e['error']}" for e in errors),
                    details={"attempts": errors})
            raise DownloadError(
                "所有下载来源都失败：" + "；".join(
                    f"{e['url']}: {e['error']}" for e in errors),
                details={"attempts": errors})
        finally:
            lease.release()
            if part.exists():
                _unlink_best_effort(part)

    def _place_version(self, cid: str, version: str, variant: str, spec,
                       blob_path: Path, cancel, created_blobs=None) -> Path:
        final = self.store.version_dir(cid, version, variant)
        lease = self._resource_lease(spec, "extract", cid)
        stage = self.store.new_temp_dir(cid)
        try:
            if spec.install_type == "single-binary":
                parts = split_relative_path(spec.entry)
                if parts is None:
                    raise InstallVerificationError(f"单文件入口路径不安全：{spec.entry!r}")
                target = stage.joinpath(*parts)
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(blob_path, target)
                except OSError as exc:
                    raise InstallVerificationError(f"无法写入单文件组件：{exc}") from exc
                if os.name != "nt":
                    try:
                        os.chmod(target, 0o755)
                    except OSError:
                        pass
            elif spec.install_type in PACKAGE_TYPES:
                place_package(self, spec, blob_path, stage, cancel,
                              created_blobs if created_blobs is not None else [], cid)
            elif spec.install_type in ARCHIVE_TYPES:
                safe_extract(blob_path, stage, strip_components=spec.strip_components,
                             max_entries=self._max_entries,
                             max_total_bytes=self._max_extracted_bytes,
                             max_entry_bytes=self._max_entry_bytes, cancel=cancel)
            else:
                raise UnsupportedInstallType(
                    f"组件 {cid} 变体 {variant} 的 installType={spec.install_type} 不支持",
                    details={"component": cid, "version": version, "variant": variant})
            verify_layout(stage, files=tuple(spec.files), entry=spec.entry,
                          command=tuple(spec.command))
            raise_if_cancelled(cancel)
            if final.exists() or final.is_symlink():
                raise VersionConflict(f"目标版本目录已存在：{final}；拒绝覆盖")
            try:
                final.parent.mkdir(parents=True, exist_ok=True)
                os.replace(stage, final)
            except OSError as exc:
                raise ComponentError(
                    f"版本目录原子放置失败：{exc}", details={"path": str(final)}) from exc
            return final
        finally:
            lease.release()
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)

    def _run_post_install(self, spec, ctx: InstallContext, override, cancel) -> None:
        mapping = builtin_post_install()
        mapping.update(self._post_install)
        if override is not None:
            if not isinstance(override, Mapping):
                raise PostInstallError("post_install 覆盖必须是 步骤名 -> 回调 的映射")
            for name, callback in override.items():
                if not callable(callback):
                    raise PostInstallError(f"post_install 回调不可调用：{name!r}")
                mapping[str(name)] = callback
        for step in spec.post_install:
            raise_if_cancelled(cancel)
            callback = mapping.get(step)
            if not callable(callback):
                raise PostInstallError(
                    f"postInstall 步骤 {step!r} 没有注册回调（拒绝静默跳过）；"
                    "请在构造管理器时通过 post_install 注入",
                    details={"component": ctx.component_id, "step": step})
            try:
                result = callback(ctx)
            except PostInstallError:
                raise
            except Exception as exc:  # noqa: BLE001 - 回调异常统一转 PostInstallError
                raise PostInstallError(
                    f"postInstall 步骤 {step!r} 失败：{type(exc).__name__}: {exc}",
                    details={"component": ctx.component_id, "step": step}) from exc
            if result is False:
                raise PostInstallError(
                    f"postInstall 步骤 {step!r} 返回 False",
                    details={"component": ctx.component_id, "step": step})
            raise_if_cancelled(cancel)

def _unlink_best_effort(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass

def resolve(component_id, *, root=None, tlh_version=None, hardware=None,
            platform=None, arch=None) -> ResolvedComponent:
    """模块级便捷解析：按逻辑 id 返回 active 路径/命令（无需索引）。"""
    manager = ComponentManager(root=root, index=None, tlh_version=tlh_version,
                               hardware=hardware, platform=platform, arch=arch)
    return manager.resolve(component_id)

__all__ = [
    "ARCHIVE_TYPES", "ComponentManager", "DOWNLOAD_TYPES", "InstallContext", "InstallResult",
    "ResolvedComponent", "RollbackResult", "resolve",
]
