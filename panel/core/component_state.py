# -*- coding: utf-8 -*-
"""组件状态数据模型与序列化（state.json 的 schemaVersion=1）。

状态文件是唯一权威：``installed`` 记录每个 (版本, 变体) 的安装事实，
``active`` / ``previous`` 只是指针；未知字段原样保留以便向前兼容地读。
任何形状错误都抛 :class:`StateCorrupt`，绝不把坏状态当成空状态覆盖。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .component_errors import ComponentSpecError, StateCorrupt, StateSchemaError
from .component_model import (
    ActiveRef, SCHEMA_VERSION, normalize_sha256, validate_component_id,
    validate_variant, validate_version,
)

_RECORD_KEYS = {
    "sha256", "size", "installType", "installedAt", "source", "entry", "command",
    "platform", "arch", "backend", "verified", "requires", "linkPath", "blobSha", "files",
}
_COMPONENT_KEYS = {"installed", "active", "previous", "variant", "verified", "pinned", "source"}
_REGISTRY_KEYS = {"schemaVersion", "components"}


def _mapping(value: Any, where: str) -> dict:
    if not isinstance(value, Mapping):
        raise StateCorrupt(f"{where} 必须是对象")
    return dict(value)


def _str(value: Any, where: str, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise StateCorrupt(f"{where} 必须是字符串")
    return value


def _bool(value: Any, where: str, default: bool = False) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise StateCorrupt(f"{where} 必须是布尔值")
    return value


def _int(value: Any, where: str, default: int = 0) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise StateCorrupt(f"{where} 必须是非负整数")
    return value


def _float(value: Any, where: str, default: float = 0.0) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StateCorrupt(f"{where} 必须是数字")
    return float(value)


def _source(value: Any, where: str) -> dict:
    if value is None or value == "":
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str):
        return {"value": value}
    raise StateCorrupt(f"{where} 必须是对象或字符串")


@dataclass
class InstalledRecord:
    """一个已安装的 (版本, 变体) 的完整事实；解析时不依赖索引仍在。"""

    sha256: str = ""
    size: int = 0
    install_type: str = ""
    installed_at: float = 0.0
    source: dict = field(default_factory=dict)
    entry: str = ""
    command: list = field(default_factory=lambda: ["{entry}"])
    platform: str = ""
    arch: str = ""
    backend: str = ""
    verified: bool = False
    requires: dict = field(default_factory=dict)
    link_path: str = ""
    blob_sha: str = ""
    files: list = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        out = dict(self.extra)
        out.update({
            "sha256": self.sha256, "size": self.size, "installType": self.install_type,
            "installedAt": self.installed_at, "source": dict(self.source),
            "entry": self.entry, "command": list(self.command),
            "platform": self.platform, "arch": self.arch, "backend": self.backend,
            "verified": self.verified, "requires": dict(self.requires),
            "linkPath": self.link_path, "blobSha": self.blob_sha,
            "files": list(self.files),
        })
        return out

    @classmethod
    def from_dict(cls, data: Any, *, where: str = "installed 记录") -> "InstalledRecord":
        raw = _mapping(data, where)
        try:
            sha = normalize_sha256(raw.get("sha256"))
        except ComponentSpecError as exc:
            raise StateCorrupt(f"{where}.sha256 不合法：{exc}") from exc
        command = raw.get("command", ["{entry}"])
        if not isinstance(command, list) or not command or not all(isinstance(x, str) for x in command):
            raise StateCorrupt(f"{where}.command 必须是字符串列表")
        files = raw.get("files", [])
        if not isinstance(files, list) or not all(isinstance(x, str) for x in files):
            raise StateCorrupt(f"{where}.files 必须是字符串列表")
        requires = raw.get("requires", {})
        if not isinstance(requires, Mapping):
            raise StateCorrupt(f"{where}.requires 必须是对象")
        return cls(
            sha256=sha, size=_int(raw.get("size"), f"{where}.size"),
            install_type=_str(raw.get("installType"), f"{where}.installType"),
            installed_at=_float(raw.get("installedAt"), f"{where}.installedAt"),
            source=_source(raw.get("source"), f"{where}.source"),
            entry=_str(raw.get("entry"), f"{where}.entry"),
            command=list(command), platform=_str(raw.get("platform"), f"{where}.platform"),
            arch=_str(raw.get("arch"), f"{where}.arch"),
            backend=_str(raw.get("backend"), f"{where}.backend"),
            verified=_bool(raw.get("verified"), f"{where}.verified"),
            requires=dict(requires), link_path=_str(raw.get("linkPath"), f"{where}.linkPath"),
            blob_sha=_str(raw.get("blobSha"), f"{where}.blobSha"),
            files=list(files), extra={k: v for k, v in raw.items() if k not in _RECORD_KEYS},
        )


@dataclass
class ComponentState:
    installed: dict = field(default_factory=dict)      # version -> variant -> InstalledRecord
    active: ActiveRef | None = None
    previous: ActiveRef | None = None
    variant: str = ""
    verified: bool = False
    pinned: bool = False
    source: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)

    def record(self, version: str, variant: str) -> InstalledRecord | None:
        by_variant = self.installed.get(version)
        if not isinstance(by_variant, dict):
            return None
        rec = by_variant.get(variant)
        return rec if isinstance(rec, InstalledRecord) else None

    def current_record(self) -> InstalledRecord | None:
        if self.active is None:
            return None
        return self.record(self.active.version, self.active.variant)

    def put(self, version: str, variant: str, record: InstalledRecord) -> None:
        self.installed.setdefault(version, {})[variant] = record

    def remove(self, version: str, variant: str) -> InstalledRecord | None:
        by_variant = self.installed.get(version)
        if not isinstance(by_variant, dict):
            return None
        rec = by_variant.pop(variant, None)
        if not by_variant:
            self.installed.pop(version, None)
        return rec if isinstance(rec, InstalledRecord) else None

    def as_dict(self) -> dict[str, Any]:
        out = dict(self.extra)
        out.update({
            "installed": {
                version: {variant: self.installed[version][variant].as_dict()
                          for variant in sorted(self.installed[version])}
                for version in sorted(self.installed)
            },
            "active": self.active.as_dict() if self.active else None,
            "previous": self.previous.as_dict() if self.previous else None,
            "variant": self.variant, "verified": self.verified,
            "pinned": self.pinned, "source": dict(self.source),
        })
        return out

    @classmethod
    def from_dict(cls, data: Any, *, component_id: str) -> "ComponentState":
        raw = _mapping(data, f"组件 {component_id}")
        installed_raw = raw.get("installed", {})
        if not isinstance(installed_raw, Mapping):
            raise StateCorrupt(f"组件 {component_id}.installed 必须是对象")
        installed: dict[str, dict[str, InstalledRecord]] = {}
        for version, variants in installed_raw.items():
            try:
                validate_version(version)
            except Exception as exc:  # noqa: BLE001 - 统一转成状态损坏
                raise StateCorrupt(f"组件 {component_id} 的已安装版本键不合法：{version!r}") from exc
            if not isinstance(variants, Mapping):
                raise StateCorrupt(f"组件 {component_id}.installed[{version}] 必须是对象")
            bucket: dict[str, InstalledRecord] = {}
            for variant, record in variants.items():
                try:
                    validate_variant(variant)
                except Exception as exc:  # noqa: BLE001
                    raise StateCorrupt(
                        f"组件 {component_id} 的已安装变体键不合法：{variant!r}") from exc
                bucket[str(variant)] = InstalledRecord.from_dict(
                    record, where=f"{component_id}/{version}/{variant}")
            installed[str(version)] = bucket
        variant = _str(raw.get("variant"), f"组件 {component_id}.variant")
        if variant:
            try:
                validate_variant(variant)
            except Exception as exc:  # noqa: BLE001
                raise StateCorrupt(f"组件 {component_id}.variant 不合法：{variant!r}") from exc
        return cls(
            installed=installed,
            active=ActiveRef.from_dict(raw.get("active")),
            previous=ActiveRef.from_dict(raw.get("previous")),
            variant=variant,
            verified=_bool(raw.get("verified"), f"组件 {component_id}.verified"),
            pinned=_bool(raw.get("pinned"), f"组件 {component_id}.pinned"),
            source=_source(raw.get("source"), f"组件 {component_id}.source"),
            extra={k: v for k, v in raw.items() if k not in _COMPONENT_KEYS},
        )


@dataclass
class RegistryState:
    components: dict = field(default_factory=dict)     # id -> ComponentState
    schema_version: int = SCHEMA_VERSION
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        out = dict(self.extra)
        out.update({
            "schemaVersion": self.schema_version,
            "components": {cid: self.components[cid].as_dict() for cid in sorted(self.components)},
        })
        return out

    @classmethod
    def from_dict(cls, data: Any) -> "RegistryState":
        raw = _mapping(data, "状态文件")
        schema = raw.get("schemaVersion")
        if isinstance(schema, bool) or not isinstance(schema, int):
            raise StateCorrupt("状态文件缺少整数 schemaVersion")
        if schema != SCHEMA_VERSION:
            raise StateSchemaError(
                f"不支持的状态 schemaVersion={schema}（当前只支持 {SCHEMA_VERSION}）",
                details={"schemaVersion": schema, "supported": SCHEMA_VERSION})
        components_raw = raw.get("components", {})
        if not isinstance(components_raw, Mapping):
            raise StateCorrupt("状态文件 components 必须是对象")
        components: dict[str, ComponentState] = {}
        for cid, body in components_raw.items():
            try:
                validate_component_id(cid)
            except ComponentSpecError as exc:
                raise StateCorrupt(f"状态文件组件 id 不合法：{cid!r}") from exc
            components[str(cid)] = ComponentState.from_dict(body, component_id=str(cid))
        return cls(
            components=components, schema_version=schema,
            extra={k: v for k, v in raw.items() if k not in _REGISTRY_KEYS},
        )


__all__ = ["ComponentState", "InstalledRecord", "RegistryState"]
