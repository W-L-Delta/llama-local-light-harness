# -*- coding: utf-8 -*-
"""隔离包安装（node-package / python-package）与 MCP 启动配置建议。

- 主包与依赖全部固定版本，每个产物都带 URL / size / SHA-256（可选 SRI）；
  安装只做“下载到共享 blob 缓存 → 校验 → 安全解压到该组件自己的版本目录”，
  从不执行 npm / pip、setup.py、postinstall 等包自带脚本；
- 通过 ``installTo`` 指定版本目录内的隔离前缀（如 ``node_modules/<name>``），
  不读写全局 node_modules / site-packages；
- 校验 package.json 或 dist-info METADATA 的 name + version 与索引固定值一致；
- 内建 postInstall ``mcp-config`` 只写一份“待确认”的配置建议文件，
  不写入 MCP 配置、不注入工具面、不修改信任 / 权限 / 执行档案。
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping

from .component_archive import safe_extract
from .component_errors import (
    ChecksumMismatch, ComponentError, ComponentSpecError, InstallVerificationError,
    PostInstallError,
)
from .component_model import PACKAGE_TYPES, raise_if_cancelled, safe_relative_path

SUGGESTION_FILE = "mcp.config.suggested.json"
_CHUNK = 1024 * 1024


def _normalize_package_name(manager: str, name: str) -> str:
    if manager == "pypi":
        return re.sub(r"[-_.]+", "-", str(name)).lower()
    return str(name).lower()


def _read_python_metadata(folder: Path) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for dist in sorted(folder.glob("*.dist-info")):
        meta = dist / "METADATA"
        if not meta.is_file() or meta.is_symlink():
            continue
        try:
            text = meta.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        fields: dict[str, str] = {}
        for line in text.splitlines():
            if not line.strip():
                break
            if ":" in line:
                key, value = line.split(":", 1)
                fields.setdefault(key.strip().lower(), value.strip())
        found.append((fields.get("name", ""), fields.get("version", "")))
    return found


def verify_package_identity(base: Path, install_type: str, name: str, version: str) -> None:
    """校验解压出的包元数据与索引固定值一致；缺失或不一致都显式报错。"""
    folder = Path(base)
    if install_type == "node-package":
        manifest = folder / "package.json"
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise InstallVerificationError(
                f"包缺少可读的 package.json（期望 {name}@{version}）：{exc}") from exc
        if not isinstance(data, Mapping):
            raise InstallVerificationError(f"package.json 不是对象：{name}@{version}")
        got_name = str(data.get("name") or "")
        got_version = str(data.get("version") or "")
        if got_name.lower() != name.lower() or got_version != version:
            raise InstallVerificationError(
                f"包元数据与索引不一致：期望 {name}@{version}，"
                f"实际 {got_name or '（空）'}@{got_version or '（空）'}")
        return
    if install_type == "python-package":
        wanted = _normalize_package_name("pypi", name)
        for got_name, got_version in _read_python_metadata(folder):
            if _normalize_package_name("pypi", got_name) == wanted and got_version == version:
                return
        raise InstallVerificationError(
            f"包元数据与索引不一致或缺少 dist-info：期望 {name}@{version}")
    raise InstallVerificationError(f"installType={install_type} 不是包安装类型")


def _verify_integrity(path: Path, integrity: str, label: str) -> None:
    """按 npm SRI（sha256/sha384/sha512 + base64）复核已下载产物。"""
    if not integrity:
        return
    algorithm, _, expected = str(integrity).partition("-")
    if algorithm not in ("sha256", "sha384", "sha512") or not expected:
        raise InstallVerificationError(f"不支持的 SRI 算法：{integrity!r}")
    digest = hashlib.new(algorithm)
    try:
        with open(path, "rb") as handle:
            while True:
                block = handle.read(_CHUNK)
                if not block:
                    break
                digest.update(block)
    except OSError as exc:
        raise InstallVerificationError(f"无法读取已下载产物：{path.name}：{exc}") from exc
    actual = base64.b64encode(digest.digest()).decode("ascii")
    if actual != expected:
        raise ChecksumMismatch(
            f"产物 SRI 校验失败：{label}（期望 {algorithm}-…，实际 {algorithm}-…）",
            details={"expected": integrity, "actual": f"{algorithm}-{actual}"})


def place_package(manager, spec, blob_path: Path, stage: Path, cancel: Any,
                  created_blobs: list, component_id: str = "") -> None:
    """把主包与全部固定依赖解压到 ``stage`` 的隔离前缀；不执行任何包脚本。"""
    if spec.install_type not in PACKAGE_TYPES:
        raise InstallVerificationError(f"installType={spec.install_type} 不是包安装类型")
    if spec.install_to:
        rel = safe_relative_path(spec.install_to)
        if rel is None:
            raise InstallVerificationError(f"installTo 路径不安全：{spec.install_to!r}")
        base = stage.joinpath(*rel.split("/"))
    else:
        base = stage
    base.mkdir(parents=True, exist_ok=True)
    package = dict(spec.package or {})
    if package.get("integrity"):
        _verify_integrity(blob_path, str(package["integrity"]),
                          f"{package.get('name')}@{package.get('version')}")
    safe_extract(
        blob_path, base, strip_components=spec.strip_components,
        max_entries=manager._max_entries, max_total_bytes=manager._max_extracted_bytes,
        max_entry_bytes=manager._max_entry_bytes, cancel=cancel)
    if package.get("name") and package.get("version"):
        verify_package_identity(base, spec.install_type, str(package["name"]),
                                str(package["version"]))
    for dep in spec.dependencies:
        raise_if_cancelled(cancel)
        dest = stage.joinpath(*dep.install_to.split("/"))
        if spec.install_type == "node-package" and (dest.exists() or dest.is_symlink()):
            raise InstallVerificationError(f"依赖目录已存在，拒绝覆盖：{dep.install_to}")
        sha, dep_blob, created, _used = manager._ensure_blob(dep, cancel, component_id)
        if created and sha not in created_blobs:
            created_blobs.append(sha)
        if dep.integrity:
            _verify_integrity(dep_blob, dep.integrity, f"{dep.name}@{dep.version}")
        safe_extract(
            dep_blob, dest, strip_components=dep.strip_components,
            max_entries=manager._max_entries, max_total_bytes=manager._max_extracted_bytes,
            max_entry_bytes=manager._max_entry_bytes, cancel=cancel)
        verify_package_identity(dest, spec.install_type, dep.name, dep.version)


def cleanup_created_blobs(manager, state, shas) -> None:
    """安装失败时回收本次新建且未被旧状态引用的依赖 blob。"""
    for sha in shas:
        try:
            if manager._blob_referenced(state, sha):
                continue
            path = manager.store.blob_path(sha)
            if path.is_file() and not path.is_symlink():
                path.unlink()
        except OSError:
            pass


def normalize_roots(roots: Any) -> list[str]:
    if roots is None:
        return []
    if isinstance(roots, (str, bytes)):
        roots = [roots]
    if not isinstance(roots, (list, tuple)):
        raise ComponentSpecError("roots 必须是字符串列表")
    out: list[str] = []
    for raw in roots:
        text = str(raw or "").strip()
        if not text:
            continue
        path = Path(text)
        if not path.is_absolute():
            raise ComponentSpecError(f"允许的工作区根目录必须是绝对路径：{text}")
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise ComponentSpecError(f"允许的工作区根目录不存在：{text}：{exc}") from exc
        if not resolved.is_dir():
            raise ComponentSpecError(f"允许的工作区根目录不是目录：{text}")
        text_resolved = str(resolved)
        if text_resolved not in out:
            out.append(text_resolved)
    return out


def build_mcp_suggestion(*, component_id: str, version: str, variant: str,
                         install_type: str, root: Path, entry: Path,
                         command: Any, roots: Any = (),
                         package: Mapping[str, Any] | None = None) -> dict:
    clean_roots = normalize_roots(list(roots) if roots is not None else [])
    tokens = tuple(command or ("{entry}",))
    expanded = [str(token).replace("{entry}", str(entry)).replace("{dir}", str(root))
                for token in tokens]
    suggestion: dict[str, Any] = {
        "schemaVersion": 1,
        "component": component_id,
        "version": version,
        "variant": variant,
        "installType": install_type,
        "entry": str(entry),
        "server": {"command": expanded, "args": list(clean_roots), "env": {}},
        "allowedRoots": list(clean_roots),
        "needsAllowedRoots": not clean_roots,
        "executionProfile": "read",
        "requiresConfirmation": True,
        "applied": False,
        "toolInjection": False,
        "trustChanged": False,
        "steps": [
            "确认上游来源与版本，并显式选择允许访问的工作区根目录。",
            "由显式操作把启动命令与根目录写入 MCP 配置；组件安装不会自动写入。",
            "默认执行档案为 read；写入或提升执行档案、信任与免询问次数需要单独确认。",
            "服务器工具清单变化后需要重新确认，不会自动进入任何卡片的工具面。",
        ],
        "notes": ["这是配置建议文件，未写入 MCP 配置或任何卡片、信任、权限设置。"],
    }
    if package:
        suggestion["package"] = {
            "manager": package.get("manager", ""),
            "name": package.get("name", ""),
            "version": package.get("version", ""),
            "runtime": dict(package.get("runtime") or {}),
        }
    return suggestion


def _post_install_mcp_config(ctx) -> dict:
    suggestion = build_mcp_suggestion(
        component_id=ctx.component_id, version=ctx.version, variant=ctx.variant,
        install_type=ctx.install_type, root=ctx.root, entry=ctx.entry,
        command=ctx.command, roots=())
    if ctx.install_type != "link-only":
        target = Path(ctx.root) / SUGGESTION_FILE
        try:
            target.write_text(
                json.dumps(suggestion, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
        except OSError as exc:
            raise PostInstallError(f"无法写入 MCP 配置建议：{exc}") from exc
    return suggestion


def builtin_post_install() -> dict:
    """内建 postInstall 回调；注入同名回调时可显式覆盖。"""
    return {"mcp-config": _post_install_mcp_config}


class ComponentPackageMixin:
    """ComponentManager 的配置建议接口（只读查询，不写任何配置）。"""

    def mcp_suggestion(self, component_id, roots=()) -> dict:
        resolved = self.resolve(component_id)
        package: dict = {}
        try:
            spec = self.index.variant(resolved.component_id, resolved.version, resolved.variant)
            package = dict(spec.package or {})
        except ComponentError:
            package = {}
        return build_mcp_suggestion(
            component_id=resolved.component_id, version=resolved.version,
            variant=resolved.variant, install_type=resolved.install_type,
            root=resolved.path, entry=resolved.entry, command=resolved.command,
            roots=normalize_roots(roots), package=package)


__all__ = [
    "ComponentPackageMixin", "PACKAGE_TYPES", "SUGGESTION_FILE", "build_mcp_suggestion",
    "builtin_post_install", "cleanup_created_blobs", "normalize_roots", "place_package",
    "verify_package_identity",
]
