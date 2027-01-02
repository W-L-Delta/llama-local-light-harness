# -*- coding: utf-8 -*-
"""组件索引：node-package / python-package 的包元数据与固定依赖清单解析。

只做纯校验，不下载、不执行任何包脚本；依赖必须写死版本、URL、大小与 SHA-256。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import urlsplit

from .component_errors import ComponentSpecError
from .component_model import (
    PACKAGE_TYPES, normalize_sha256, safe_relative_path, validate_specifier,
    validate_version,
)

_NPM_NAME_RE = re.compile(r"^(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$")
_PYPI_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SRI_RE = re.compile(r"^(sha256|sha384|sha512)-[A-Za-z0-9+/]+={0,2}$")


@dataclass(frozen=True)
class PackageDependency:
    """node-package / python-package 的一个固定版本依赖产物。"""

    name: str
    version: str
    install_to: str
    url: str
    size: int
    sha256: str
    mirrors: tuple = ()
    strip_components: int = 0
    integrity: str = ""
    install_type: str = "archive"


def http_url(value: Any, where: str, *, required: bool = False) -> str:
    text = str(value or "").strip()
    if not text:
        if required:
            raise ComponentSpecError(f"{where} 缺失（必须是 http(s) 链接）")
        return ""
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ComponentSpecError(f"{where} 必须是 http(s) 链接：{value!r}")
    return text


def package_name(raw: Any, manager: str, where: str) -> str:
    text = str(raw or "").strip()
    pattern = _NPM_NAME_RE if manager == "npm" else _PYPI_NAME_RE
    if not pattern.match(text):
        raise ComponentSpecError(f"{where} 包名不合法：{raw!r}")
    return text


def parse_integrity(raw: Any, where: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    algorithm, sep, payload = text.partition("-")
    normalized = algorithm.lower() + "-" + payload if sep else ""
    if not normalized or not _SRI_RE.match(normalized):
        raise ComponentSpecError(f"{where}.integrity 不是合法 SRI：{raw!r}")
    return normalized


def parse_package(raw: Any, where: str, install_type: str) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ComponentSpecError(f"{where} 必须是对象")
    manager = str(raw.get("manager") or "").strip().lower()
    if not manager:
        manager = {"node-package": "npm", "python-package": "pypi"}.get(install_type, "")
    if manager not in ("npm", "pypi"):
        raise ComponentSpecError(f"{where}.manager 只支持 npm / pypi：{manager!r}")
    expected = {"node-package": "npm", "python-package": "pypi"}.get(install_type)
    if expected and manager != expected:
        raise ComponentSpecError(
            f"{where}.manager={manager} 与 installType={install_type} 不匹配")
    name = str(raw.get("name") or "").strip()
    version = str(raw.get("version") or "").strip()
    if not name or not version:
        raise ComponentSpecError(f"{where} 必须同时声明固定 name 与 version")
    name = package_name(name, manager, f"{where}.name")
    try:
        version = validate_version(version)
    except Exception as exc:  # noqa: BLE001
        raise ComponentSpecError(f"{where}.version 不合法：{version!r}") from exc
    out: dict[str, Any] = {
        "manager": manager, "name": name, "version": version,
        "registry": http_url(raw.get("registry"), f"{where}.registry"),
    }
    integrity = parse_integrity(raw.get("integrity"), where)
    if integrity:
        out["integrity"] = integrity
    runtime_raw = raw.get("runtime")
    if runtime_raw is not None:
        if not isinstance(runtime_raw, Mapping):
            raise ComponentSpecError(f"{where}.runtime 必须是 运行时名 -> 版本约束 的对象")
        runtime: dict[str, str] = {}
        for key, expr in runtime_raw.items():
            label = str(key).strip()
            if not re.match(r"^[A-Za-z0-9_.-]+$", label):
                raise ComponentSpecError(f"{where}.runtime 运行时名不合法：{key!r}")
            runtime[label] = validate_specifier(expr)
        if runtime:
            out["runtime"] = runtime
    return out


def parse_dependencies(raw: Any, where: str, package: Mapping[str, Any],
                       install_type: str) -> tuple:
    if raw is None:
        return ()
    if install_type not in PACKAGE_TYPES:
        raise ComponentSpecError(
            f"{where}.dependencies 只允许用于 node-package / python-package")
    if not isinstance(raw, (list, tuple)):
        raise ComponentSpecError(f"{where}.dependencies 必须是依赖列表")
    manager = str(package.get("manager") or
                  ("npm" if install_type == "node-package" else "pypi"))
    out: list[PackageDependency] = []
    seen_names: set[str] = set()
    seen_paths: set[str] = set()
    for index, item in enumerate(raw):
        here = f"{where}.dependencies[{index}]"
        if not isinstance(item, Mapping):
            raise ComponentSpecError(f"{here} 必须是对象")
        name = package_name(item.get("name"), manager, f"{here}.name")
        try:
            version = validate_version(item.get("version"))
        except Exception as exc:  # noqa: BLE001
            raise ComponentSpecError(f"{here}.version 不合法：{item.get('version')!r}") from exc
        url = http_url(item.get("url"), f"{here}.url", required=True)
        size = item.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise ComponentSpecError(f"{here}.size 必须是正整数")
        try:
            sha = normalize_sha256(item.get("sha256"), required=True)
        except ComponentSpecError as exc:
            raise ComponentSpecError(f"{here}.sha256 不合法：{exc}") from exc
        mirrors_raw = item.get("mirrors") or []
        if isinstance(mirrors_raw, str):
            mirrors_raw = [mirrors_raw]
        if not isinstance(mirrors_raw, (list, tuple)) or not all(
                isinstance(x, str) for x in mirrors_raw):
            raise ComponentSpecError(f"{here}.mirrors 必须是字符串列表")
        integrity = parse_integrity(item.get("integrity"), here)
        default_to = ("node_modules/" + name) if manager == "npm" else "site-packages"
        raw_to = item.get("installTo")
        install_to = safe_relative_path(raw_to if raw_to not in (None, "") else default_to)
        if install_to is None:
            raise ComponentSpecError(f"{here}.installTo 路径不安全：{raw_to!r}")
        strip_raw = item.get("stripComponents", 1 if manager == "npm" else 0)
        if isinstance(strip_raw, bool) or not isinstance(strip_raw, int) or not 0 <= strip_raw <= 8:
            raise ComponentSpecError(f"{here}.stripComponents 必须是 0..8 的整数")
        key_name = name.lower()
        if key_name in seen_names:
            raise ComponentSpecError(f"{where}.dependencies 包名重复：{name}")
        if manager == "npm" and install_to in seen_paths:
            raise ComponentSpecError(f"{where}.dependencies installTo 重复：{install_to}")
        seen_names.add(key_name)
        seen_paths.add(install_to)
        out.append(PackageDependency(
            name=name, version=version, install_to=install_to, url=url, size=size,
            sha256=sha, mirrors=tuple(mirrors_raw), strip_components=strip_raw,
            integrity=integrity, install_type="archive"))
    return tuple(out)


__all__ = [
    "PackageDependency", "http_url", "package_name", "parse_dependencies",
    "parse_integrity", "parse_package",
]
