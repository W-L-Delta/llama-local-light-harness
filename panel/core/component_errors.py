# -*- coding: utf-8 -*-
"""组件管理内核：异常类型与稳定错误码。

所有错误都继承 :class:`ComponentError`，调用方可以按 ``code`` 分类处理；
错误消息面向操作者，带修复提示，不包含任何身份或权限判断。
"""
from __future__ import annotations

from typing import Any, Mapping


class ComponentError(RuntimeError):
    """组件内核的基类异常；``details`` 放机器可读的上下文。"""

    code = "component_error"

    def __init__(self, message: str, *, details: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.details = dict(details or {})


# ---- 索引 / 规格 / 选择 ----
class ComponentSpecError(ComponentError):
    code = "component_spec_error"


class UnknownComponent(ComponentError):
    code = "unknown_component"


class UnknownVersion(ComponentError):
    code = "unknown_version"


class UnknownVariant(ComponentError):
    code = "unknown_variant"


class VariantMismatch(ComponentError):
    code = "variant_mismatch"


class VariantAmbiguous(ComponentError):
    code = "variant_ambiguous"


class UnsupportedInstallType(ComponentError):
    code = "unsupported_install_type"


class RequirementNotMet(ComponentError):
    code = "requirement_not_met"


# ---- 状态 / 已安装 ----
class ComponentNotInstalled(ComponentError):
    code = "component_not_installed"


class StateCorrupt(ComponentError):
    code = "state_corrupt"


class StateSchemaError(StateCorrupt):
    code = "state_schema_unsupported"


class PinnedError(ComponentError):
    code = "component_pinned"


class ComponentBusy(ComponentError):
    code = "component_busy"


class ResourceUnavailable(ComponentError):
    code = "resource_unavailable"


class RuntimeUnavailable(ComponentError):
    code = "runtime_unavailable"


class VersionConflict(ComponentError):
    code = "version_conflict"


class NoPreviousVersion(ComponentError):
    code = "no_previous_version"


class RollbackError(ComponentError):
    code = "rollback_failed"


# ---- 获取 / 校验 / 解压 ----
class SourceError(ComponentError):
    code = "source_error"


class DownloadError(ComponentError):
    code = "download_error"


class ChecksumMismatch(ComponentError):
    code = "checksum_mismatch"


class SizeMismatch(ComponentError):
    code = "size_mismatch"


class DownloadTooLarge(SizeMismatch):
    code = "download_too_large"


class InstallCancelled(ComponentError):
    code = "install_cancelled"


class SignatureError(ComponentError):
    code = "signature_invalid"


class SignatureMismatch(SignatureError):
    code = "signature_mismatch"


class SignatureUnsupported(SignatureError):
    code = "signature_unsupported"


class UnsafeArchive(ComponentError):
    code = "unsafe_archive"


class ArchiveLimitError(ComponentError):
    code = "archive_limit"


class UnsupportedArchive(ComponentError):
    code = "unsupported_archive"


class ArchiveReadError(ComponentError):
    code = "archive_read_error"


# ---- 布局验证 / 回调 / 绑定 ----
class InstallVerificationError(ComponentError):
    code = "verification_failed"


class PostInstallError(ComponentError):
    code = "post_install_failed"


class LinkError(ComponentError):
    code = "link_error"


# ---- 容器 ----
class ContainerError(ComponentError):
    code = "container_error"


class ContainerRuntimeUnavailable(ContainerError):
    code = "container_runtime_unavailable"


class ContainerOperationError(ContainerError):
    code = "container_operation_failed"


class ContainerVerificationError(ContainerError):
    code = "container_verification_failed"


class ContainerSignatureUnavailable(ContainerVerificationError):
    code = "container_signature_unavailable"


__all__ = [
    "ArchiveLimitError", "ArchiveReadError", "ChecksumMismatch", "ComponentBusy",
    "ComponentError", "ComponentNotInstalled", "ComponentSpecError", "ContainerError",
    "ContainerOperationError", "ContainerRuntimeUnavailable", "ContainerSignatureUnavailable",
    "ContainerVerificationError", "DownloadError",
    "DownloadTooLarge", "InstallCancelled", "InstallVerificationError", "LinkError",
    "NoPreviousVersion", "PinnedError", "PostInstallError", "RequirementNotMet",
    "RollbackError", "SignatureError", "SignatureMismatch", "SignatureUnsupported",
    "SizeMismatch", "SourceError", "StateCorrupt", "StateSchemaError",
    "UnknownComponent", "UnknownVariant", "UnknownVersion", "UnsafeArchive",
    "UnsupportedArchive", "UnsupportedInstallType", "VariantAmbiguous", "VariantMismatch",
    "VersionConflict", "ResourceUnavailable", "RuntimeUnavailable",
]
