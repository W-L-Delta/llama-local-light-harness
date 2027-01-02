# -*- coding: utf-8 -*-
"""组件管理内核：公共常量、标识与路径校验、版本比较与结果类型。

这里不读写任何文件、不访问网络；只放被索引 / 存储 / 管理器共用的纯逻辑。
"""
from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .component_errors import (
    ComponentSpecError, InstallCancelled, StateCorrupt, UnknownVariant, UnknownVersion,
)

SCHEMA_VERSION = 1

# 与设计 §12.2 对齐；container 只识别但不安装（见 components 的边界说明）。
INSTALL_TYPES = (
    "archive", "single-binary", "node-package", "python-package", "container", "link-only",
)
INSTALL_TYPES_SET = frozenset(INSTALL_TYPES)
ARCHIVE_TYPES = frozenset({"archive", "node-package", "python-package"})
PACKAGE_TYPES = frozenset({"node-package", "python-package"})
DOWNLOAD_TYPES = frozenset({"archive", "single-binary", "node-package", "python-package"})

DEFAULT_MAX_DOWNLOAD_BYTES = 8 * 1024 ** 3
DEFAULT_MAX_EXTRACTED_BYTES = 16 * 1024 ** 3
DEFAULT_MAX_ENTRY_BYTES = 8 * 1024 ** 3
DEFAULT_MAX_ENTRIES = 20000
DEFAULT_LOCK_TIMEOUT = 30.0
DEFAULT_DOWNLOAD_TIMEOUT = 60.0

_COMPONENT_ID_RE = re.compile(r"^(?:llama\.cpp|tlh|mcp\.[a-z0-9][a-z0-9._-]{0,63})$")
# 版本 / 变体号：单段安全文件名（不允许分隔符、不允许首尾点或空格）。
_TOKEN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._+-]{0,62}[A-Za-z0-9])?$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_WIN_ABS_RE = re.compile(r"^[A-Za-z]:")
_WIN_RESERVED = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)]
)

PLATFORM_ALIASES = {
    "win": "win32", "win32": "win32", "windows": "win32",
    "linux": "linux", "linux2": "linux",
    "darwin": "darwin", "mac": "darwin", "macos": "darwin", "osx": "darwin",
    "any": "any",
}
ARCH_ALIASES = {
    "x64": "x64", "x86_64": "x64", "amd64": "x64",
    "arm64": "arm64", "aarch64": "arm64",
    "x86": "x86", "ia32": "x86", "i386": "x86", "i686": "x86",
    "any": "any",
}


# ---- 标识校验 ----
def validate_component_id(value: Any) -> str:
    text = str(value or "").strip()
    if not _COMPONENT_ID_RE.match(text):
        raise ComponentSpecError(
            f"组件 id 不合法：{value!r}（只接受 llama.cpp / tlh / mcp.<name>）")
    return text


def is_valid_component_id(value: Any) -> bool:
    try:
        validate_component_id(value)
    except ComponentSpecError:
        return False
    return True


def validate_version(value: Any, *, kind: str = "version") -> str:
    text = "" if value is None else str(value)
    if not _TOKEN_RE.match(text):
        if kind == "version":
            raise UnknownVersion(f"版本号不合法：{value!r}")
        raise UnknownVariant(f"变体名不合法：{value!r}")
    return text


def validate_variant(value: Any) -> str:
    return validate_version(value, kind="variant")


def normalize_sha256(value: Any, *, required: bool = False) -> str:
    text = str(value or "").strip().lower()
    if not text:
        if required:
            raise ComponentSpecError("缺少 SHA-256")
        return ""
    if not _SHA_RE.match(text):
        raise ComponentSpecError(f"SHA-256 格式不合法：{value!r}")
    return text


def normalize_platform(value: Any) -> str:
    text = str(value or "").strip().lower()
    return PLATFORM_ALIASES.get(text, text)


def normalize_arch(value: Any) -> str:
    text = str(value or "").strip().lower()
    return ARCH_ALIASES.get(text, text)


def detect_platform() -> tuple[str, str]:
    """当前平台（win32 / linux / darwin）与架构（x64 / arm64 / ...）。"""
    if sys.platform == "win32":
        plat = "win32"
    elif sys.platform == "darwin":
        plat = "darwin"
    elif sys.platform.startswith("linux"):
        plat = "linux"
    else:
        plat = sys.platform
    import platform as _platform

    return plat, normalize_arch(_platform.machine())


def infer_variant(name: str) -> tuple[str, str, str] | None:
    """从 win-x64-cpu 形式的变体名推断 (platform, arch, backend)；推断失败返回 None。"""
    tokens = [t for t in re.split(r"[-_]+", str(name or "").lower()) if t]
    if len(tokens) < 2:
        return None
    plat = PLATFORM_ALIASES.get(tokens[0])
    arch = ARCH_ALIASES.get(tokens[1])
    if not plat or not arch:
        return None
    return plat, arch, "-".join(tokens[2:])


def safe_relative_path(raw: Any) -> str | None:
    """把归档条目 / 索引里的相对路径校验成 POSIX 形式；不安全返回 None。

    拒绝：空、超长、控制字符、绝对路径 / 盘符、任何 ``..`` 段、段内冒号、
    段尾空格或点、Windows 保留设备名。反斜杠统一按分隔符处理。
    """
    if not isinstance(raw, str) or not raw or len(raw) > 1024:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return None
    if raw.startswith(("/", "\\")) or _WIN_ABS_RE.match(raw):
        return None
    parts: list[str] = []
    for part in re.split(r"[\\/]+", raw):
        if part in ("", "."):
            continue
        if part == "..":
            return None
        if ":" in part or part.endswith((" ", ".")):
            return None
        if part.split(".")[0].upper() in _WIN_RESERVED:
            return None
        parts.append(part)
    if not parts:
        return None
    return "/".join(parts)


def split_relative_path(raw: Any) -> tuple[str, ...] | None:
    rel = safe_relative_path(raw)
    if rel is None:
        return None
    return tuple(rel.split("/"))


# ---- 版本比较 / 约束 ----
def version_key(version: str) -> tuple:
    """轻量版本键：数字段按数值、字母段按字典序；仅清理尾随的 ``.0``。

    适合 ``0.3.1``、``b4000`` 这类 TLH / llama.cpp 版本号；不实现完整 SemVer
    预发布语义，索引约束应只写这里能正确处理的表达式。
    """
    tokens: list[tuple[int, Any]] = []
    for part in re.findall(r"\d+|[A-Za-z]+", str(version)):
        if part.isdigit():
            tokens.append((0, int(part)))
        else:
            tokens.append((1, part.lower()))
    while len(tokens) > 1 and tokens[-1] == (0, 0):
        tokens.pop()
    return tuple(tokens)


def compare_versions(left: str, right: str) -> int:
    a, b = version_key(left), version_key(right)
    return (a > b) - (a < b)


_SPEC_TOKEN_RE = re.compile(r"^(>=|<=|==|!=|>|<|=)?(.+)$")


def parse_specifiers(expr: str) -> list[tuple[str, str]]:
    """把 ``>=0.3.1, <0.5`` 解析成 [(op, version), ...]；非法抛 ValueError。"""
    text = str(expr or "").strip()
    if not text:
        return []
    result: list[tuple[str, str]] = []
    for token in re.split(r"[,\s]+", text):
        if not token:
            continue
        match = _SPEC_TOKEN_RE.match(token)
        if not match:
            raise ValueError(f"版本约束不合法：{token!r}")
        op = match.group(1) or "=="
        if op == "=":
            op = "=="
        target = match.group(2).strip()
        if not target or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$", target):
            raise ValueError(f"版本约束不合法：{token!r}")
        result.append((op, target))
    return result


def validate_specifier(expr: Any) -> str:
    text = str(expr or "").strip()
    try:
        parse_specifiers(text)
    except ValueError as exc:
        raise ComponentSpecError(str(exc)) from exc
    return text


def satisfies(version: str, expr: str) -> bool:
    """版本是否满足约束；多个约束按“且”组合。"""
    for op, target in parse_specifiers(expr):
        cmp = compare_versions(str(version), target)
        ok = {
            "==": cmp == 0, "!=": cmp != 0, ">=": cmp >= 0, "<=": cmp <= 0,
            ">": cmp > 0, "<": cmp < 0,
        }[op]
        if not ok:
            return False
    return True


# ---- 取消标记 ----
def is_cancelled(cancel: Any) -> bool:
    """取消对象可以是 threading.Event、无参可调用对象或布尔值。"""
    if cancel is None:
        return False
    check = getattr(cancel, "is_set", None)
    if callable(check):
        return bool(check())
    if callable(cancel):
        return bool(cancel())
    return bool(cancel)


def raise_if_cancelled(cancel: Any) -> None:
    if is_cancelled(cancel):
        raise InstallCancelled("安装已取消")


# ---- 结果 / 上下文类型 ----
@dataclass(frozen=True)
class ActiveRef:
    version: str
    variant: str

    def as_dict(self) -> dict[str, str]:
        return {"version": self.version, "variant": self.variant}

    @classmethod
    def from_dict(cls, data: Any) -> "ActiveRef | None":
        if data is None:
            return None
        if not isinstance(data, Mapping):
            raise StateCorrupt("active / previous 必须是对象或 null")
        version = data.get("version")
        variant = data.get("variant")
        try:
            validate_version(version)
            validate_variant(variant)
        except (UnknownVersion, UnknownVariant) as exc:
            raise StateCorrupt(f"active / previous 条目不合法：{exc}") from exc
        return cls(version=str(version), variant=str(variant))


@dataclass(frozen=True)
class InstallContext:
    """传给 postInstall / 健康检查回调的只读上下文。"""

    component_id: str
    version: str
    variant: str
    root: Path
    entry: Path
    install_type: str
    verified: bool
    previous: "ActiveRef | None"
    required_files: tuple[str, ...] = ()
    command: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResolvedComponent:
    """按逻辑 ID 解析出的 active 组件；不会自动回退到 previous / 其它版本。"""

    component_id: str
    version: str
    variant: str
    install_type: str
    path: Path
    entry: Path
    command: tuple[str, ...]
    verified: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "component_id": self.component_id, "version": self.version,
            "variant": self.variant, "installType": self.install_type,
            "path": str(self.path), "entry": str(self.entry),
            "command": list(self.command), "verified": self.verified,
        }


@dataclass(frozen=True)
class InstallResult:
    component_id: str
    version: str
    variant: str
    install_type: str
    path: str
    entry: str
    verified: bool
    installed: bool = False       # 本次是否新建了版本目录
    reused: bool = False          # 是否复用同哈希的已安装目录 / 缓存
    switched: bool = False        # active 是否发生变化
    already_active: bool = False  # 调用前已是目标 active（幂等短路）
    previous: "ActiveRef | None" = None
    source: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "component": self.component_id, "version": self.version,
            "variant": self.variant, "installType": self.install_type,
            "path": self.path, "entry": self.entry, "verified": self.verified,
            "installed": self.installed, "reused": self.reused,
            "switched": self.switched, "alreadyActive": self.already_active,
            "previous": self.previous.as_dict() if self.previous else None,
            "source": dict(self.source),
        }


@dataclass(frozen=True)
class RollbackResult:
    component_id: str
    version: str
    variant: str
    path: str
    command: tuple[str, ...]
    previous: "ActiveRef | None"
    rolled_back_from: "ActiveRef"

    def as_dict(self) -> dict[str, Any]:
        return {
            "component": self.component_id, "version": self.version,
            "variant": self.variant, "path": self.path,
            "command": list(self.command),
            "previous": self.previous.as_dict() if self.previous else None,
            "rolledBackFrom": self.rolled_back_from.as_dict(),
        }


def expand_path(value: Any) -> Path:
    """展开环境变量与开头的 ``~``（不依赖名称含身份词的路径方法）。"""
    text = os.path.expandvars(str(value))
    if text == "~" or text.startswith(("~/", "~\\")):
        text = str(Path.home()) + text[1:]
    return Path(text)


def default_components_root() -> Path:
    """默认组件根目录：``<TLH 安装根>/components``；可用 TLH_COMPONENTS_DIR 覆盖。"""
    raw = os.environ.get("TLH_COMPONENTS_DIR")
    if raw:
        return expand_path(raw)
    try:
        from . import panelpaths

        return Path(panelpaths.ROOT) / "components"
    except Exception:  # noqa: BLE001 - 独立导入/测试环境下没有 config 时退回仓库根
        return Path(__file__).resolve().parents[2] / "components"


__all__ = [
    "ARCH_ALIASES", "ARCHIVE_TYPES", "ActiveRef", "DEFAULT_DOWNLOAD_TIMEOUT",
    "DEFAULT_LOCK_TIMEOUT", "DEFAULT_MAX_DOWNLOAD_BYTES",
    "DEFAULT_MAX_ENTRIES", "DEFAULT_MAX_ENTRY_BYTES", "DEFAULT_MAX_EXTRACTED_BYTES",
    "DOWNLOAD_TYPES", "INSTALL_TYPES", "INSTALL_TYPES_SET", "InstallContext",
    "InstallResult", "PLATFORM_ALIASES", "ResolvedComponent", "RollbackResult",
    "PACKAGE_TYPES", "SCHEMA_VERSION", "compare_versions", "default_components_root",
    "detect_platform", "expand_path", "infer_variant", "is_cancelled", "is_valid_component_id",
    "normalize_arch", "normalize_platform", "normalize_sha256", "parse_specifiers",
    "raise_if_cancelled", "safe_relative_path", "satisfies", "split_relative_path",
    "validate_component_id", "validate_specifier", "validate_variant",
    "validate_version", "version_key",
]
