# -*- coding: utf-8 -*-
"""组件索引：官方清单的解析、校验、变体匹配与 requires 检查。

索引是调用方提供的本地 JSON（文件或 dict），本模块不下载索引、不联网。
可选字段 package / dependencies / installTo / homepage / restart 的校验见
component_package_schema 与 component_restart_schema。
索引形状（schemaVersion=1）::

    {"schemaVersion": 1, "components": [
      {"id": "llama.cpp", "name": "...", "category": "runtime",
       "recommended": {"version": "b4000", "variant": "win-x64-cpu"},
       "versions": [
         {"version": "b4000", "releasedAt": "...", "notes": "...",
          "variants": {"win-x64-cpu": {
            "platform": "win32", "arch": "x64", "backend": "cpu",
            "url": "https://...", "mirrors": [], "size": 123,
            "sha256": "<64 hex>", "installType": "archive",
            "requires": {"tlh": ">=0.3.1", "hardware": ["cuda>=12"],
                         "components": {"node": ">=20"}},
            "postInstall": ["generate-config"],
            "files": ["llama-server.exe"], "entry": "llama-server.exe",
            "command": ["{entry}"], "stripComponents": 0}}}]}]}
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .component_errors import (
    ComponentSpecError, RequirementNotMet, UnknownComponent, UnknownVariant, UnknownVersion,
    VariantAmbiguous, VariantMismatch,
)
from .component_model import (
    DOWNLOAD_TYPES, INSTALL_TYPES_SET, PACKAGE_TYPES, infer_variant, normalize_arch,
    normalize_platform, normalize_sha256, safe_relative_path, satisfies,
    validate_component_id, validate_specifier, validate_variant, validate_version,
)
from .component_package_schema import (
    PackageDependency, http_url, parse_dependencies, parse_package,
)
from .component_restart_schema import parse_restart
from .component_signature import parse_signature
from .component_container_schema import parse_container


@dataclass(frozen=True)
class VariantSpec:
    name: str
    platform: str
    arch: str
    backend: str = ""
    url: str = ""
    mirrors: tuple = ()
    size: int = 0
    sha256: str = ""
    install_type: str = "archive"
    requires: dict = field(default_factory=dict)
    post_install: tuple = ()
    files: tuple = ()
    entry: str = ""
    command: tuple = ("{entry}",)
    strip_components: int = 0
    homepage: str = ""
    install_to: str = ""
    package: dict = field(default_factory=dict)
    dependencies: tuple = ()
    restart: dict = field(default_factory=dict)
    signature: dict = field(default_factory=dict)
    container: dict = field(default_factory=dict)


@dataclass(frozen=True)
class VersionSpec:
    version: str
    released_at: str = ""
    notes: str = ""
    variants: dict = field(default_factory=dict)     # variant name -> VariantSpec


@dataclass(frozen=True)
class ComponentSpec:
    id: str
    name: str
    category: str
    versions: dict = field(default_factory=dict)     # version -> VersionSpec
    recommended_version: str = ""
    recommended_variant: str = ""
    homepage: str = ""


def _parse_requires(raw: Any, where: str) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ComponentSpecError(f"{where}.requires 必须是对象")
    out: dict[str, Any] = {}
    tlh = raw.get("tlh")
    if tlh not in (None, ""):
        out["tlh"] = validate_specifier(tlh)
    hardware = raw.get("hardware")
    if hardware is not None:
        if isinstance(hardware, str):
            hardware = [hardware]
        if not isinstance(hardware, (list, tuple)):
            raise ComponentSpecError(f"{where}.requires.hardware 必须是列表")
        items = []
        for item in hardware:
            if not isinstance(item, str) or not item.strip():
                raise ComponentSpecError(f"{where}.requires.hardware 条目必须是非空字符串")
            match = re.match(r"^([A-Za-z0-9_.-]+)\s*(.*)$", item.strip())
            if not match:
                raise ComponentSpecError(f"{where}.requires.hardware 条目不合法：{item!r}")
            rest = match.group(2).strip()
            if rest:
                validate_specifier(rest)
            items.append(item.strip())
        if items:
            out["hardware"] = items
    components = raw.get("components")
    if components is not None:
        if not isinstance(components, Mapping):
            raise ComponentSpecError(f"{where}.requires.components 必须是对象")
        parsed: dict[str, str] = {}
        for cid, expr in components.items():
            cid = validate_component_id(cid)
            parsed[cid] = validate_specifier(expr)
        if parsed:
            out["components"] = parsed
    return out


def _parse_post_install(raw: Any, where: str) -> tuple:
    if raw is None:
        return ()
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise ComponentSpecError(f"{where}.postInstall 必须是步骤名列表")
    steps = []
    for step in raw:
        if not isinstance(step, str) or not step.strip():
            raise ComponentSpecError(f"{where}.postInstall 步骤名必须是非空字符串")
        steps.append(step.strip())
    return tuple(steps)


def _parse_files(raw: Any, where: str) -> tuple:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise ComponentSpecError(f"{where}.files 必须是路径列表")
    out: list[str] = []
    for item in raw:
        rel = safe_relative_path(item)
        if rel is None:
            raise ComponentSpecError(f"{where}.files 路径不安全：{item!r}")
        if rel not in out:
            out.append(rel)
    return tuple(out)


def _parse_command(raw: Any, where: str) -> tuple:
    if raw is None:
        return ("{entry}",)
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ComponentSpecError(f"{where}.command 必须是非空字符串列表")
    out: list[str] = []
    for token in raw:
        if not isinstance(token, str) or not token.strip():
            raise ComponentSpecError(f"{where}.command 条目必须是非空字符串")
        for placeholder in re.findall(r"\{[^{}]*\}", token):
            if placeholder not in ("{entry}", "{dir}"):
                raise ComponentSpecError(f"{where}.command 占位符不支持：{placeholder}")
        leftover = re.sub(r"\{entry\}|\{dir\}", "", token)
        if "{" in leftover or "}" in leftover:
            raise ComponentSpecError(f"{where}.command 含不配对的占位符：{token!r}")
        out.append(token)
    if not any("{entry}" in token for token in out):
        raise ComponentSpecError(f"{where}.command 必须至少含一个 {{entry}}")
    return tuple(out)


def _parse_variant(name: str, raw: Any, where: str) -> VariantSpec:
    if not isinstance(raw, Mapping):
        raise ComponentSpecError(f"{where} 必须是对象")
    if re.search(r"[\\/]", str(name)) or not re.match(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$", str(name)):
        raise ComponentSpecError(f"变体名不合法：{name!r}")
    inferred = infer_variant(name) or ("", "", "")
    platform = normalize_platform(raw.get("platform") or inferred[0])
    arch = normalize_arch(raw.get("arch") or inferred[1])
    if not platform or not arch:
        raise ComponentSpecError(
            f"{where} 无法推断平台/架构，请显式写 platform 与 arch（变体名 {name!r}）")
    backend = raw.get("backend")
    backend = str(backend).strip() if backend else inferred[2]
    install_type = str(raw.get("installType") or "archive").strip()
    if install_type not in INSTALL_TYPES_SET:
        raise ComponentSpecError(
            f"{where}.installType 不支持：{install_type!r}（允许：{sorted(INSTALL_TYPES_SET)}）")
    package = parse_package(raw.get("package"), f"{where}.package", install_type)
    dependencies = parse_dependencies(raw.get("dependencies"), where, package, install_type)
    homepage = http_url(raw.get("homepage"), f"{where}.homepage")
    restart = parse_restart(raw.get("restart"), f"{where}.restart")
    raw_install_to = raw.get("installTo")
    if raw_install_to in (None, ""):
        if package and install_type == "node-package":
            install_to = "node_modules/" + package["name"]
        elif package and install_type == "python-package":
            install_to = "site-packages"
        else:
            install_to = ""
    else:
        install_to = safe_relative_path(raw_install_to) or ""
        if not install_to:
            raise ComponentSpecError(f"{where}.installTo 路径不安全：{raw_install_to!r}")
    if install_to and install_type not in PACKAGE_TYPES:
        raise ComponentSpecError(f"{where}.installTo 只允许 node-package / python-package")
    url = raw.get("url") or ""
    if not isinstance(url, str):
        raise ComponentSpecError(f"{where}.url 必须是字符串")
    raw_mirrors = raw.get("mirrors") or []
    if isinstance(raw_mirrors, str):
        raw_mirrors = [raw_mirrors]
    if not isinstance(raw_mirrors, (list, tuple)) or not all(isinstance(x, str) for x in raw_mirrors):
        raise ComponentSpecError(f"{where}.mirrors 必须是字符串列表")
    size_raw = raw.get("size", 0)
    if isinstance(size_raw, bool) or not isinstance(size_raw, int) or size_raw < 0:
        raise ComponentSpecError(f"{where}.size 必须是非负整数")
    sha = normalize_sha256(raw.get("sha256"), required=install_type in DOWNLOAD_TYPES)
    container = parse_container(raw.get("container"), where, install_type)
    if container:
        if sha and sha != container["digest"]:
            raise ComponentSpecError(
                f"{where}.sha256 与 container.digest 不一致（容器变体必须固定同一镜像摘要）")
        sha = container["digest"]
    if install_type in DOWNLOAD_TYPES:
        if not url:
            raise ComponentSpecError(f"{where}.url 缺失（installType={install_type} 需要下载来源）")
        if size_raw <= 0:
            raise ComponentSpecError(f"{where}.size 必须为正整数（installType={install_type}）")
    entry_raw = raw.get("entry") or ""
    if not isinstance(entry_raw, str):
        raise ComponentSpecError(f"{where}.entry 必须是字符串")
    entry = ""
    if entry_raw:
        entry = safe_relative_path(entry_raw) or ""
        if not entry:
            raise ComponentSpecError(f"{where}.entry 路径不安全：{entry_raw!r}")
    if install_type not in ("link-only", "container") and not entry:
        raise ComponentSpecError(f"{where}.entry 缺失（可执行入口必须声明）")
    strip_raw = raw.get("stripComponents", 1 if install_type == "node-package" else 0)
    if isinstance(strip_raw, bool) or not isinstance(strip_raw, int) or strip_raw < 0 or strip_raw > 8:
        raise ComponentSpecError(f"{where}.stripComponents 必须是 0..8 的整数")
    return VariantSpec(
        name=str(name), platform=platform, arch=arch, backend=backend, url=url,
        mirrors=tuple(raw_mirrors), size=size_raw, sha256=sha, install_type=install_type,
        requires=_parse_requires(raw.get("requires"), where),
        post_install=_parse_post_install(raw.get("postInstall"), where),
        files=_parse_files(raw.get("files"), where), entry=entry,
        command=_parse_command(raw.get("command"), where), strip_components=strip_raw,
        homepage=homepage, install_to=install_to, package=package,
        dependencies=dependencies, restart=restart,
        signature=parse_signature(raw.get("signature"), f"{where}.signature"),
        container=container,
    )


def _parse_version(raw: Any, where: str) -> VersionSpec:
    if not isinstance(raw, Mapping):
        raise ComponentSpecError(f"{where} 必须是对象")
    version = raw.get("version")
    try:
        version = validate_version(version)
    except Exception as exc:  # noqa: BLE001
        raise ComponentSpecError(f"{where}.version 不合法：{version!r}") from exc
    raw_variants = raw.get("variants")
    if not isinstance(raw_variants, Mapping) or not raw_variants:
        raise ComponentSpecError(f"{where}.variants 必须是非空对象（变体名 -> 规格）")
    variants: dict[str, VariantSpec] = {}
    for name, body in raw_variants.items():
        variants[str(name)] = _parse_variant(str(name), body, f"{where}.variants[{name}]")
    return VersionSpec(
        version=version, released_at=str(raw.get("releasedAt") or ""),
        notes=str(raw.get("notes") or ""), variants=variants,
    )


def _parse_component(raw: Any) -> ComponentSpec:
    if not isinstance(raw, Mapping):
        raise ComponentSpecError("组件条目必须是对象")
    component_id = validate_component_id(raw.get("id"))
    versions_raw = raw.get("versions")
    if isinstance(versions_raw, (list, tuple)):
        items = list(versions_raw)
    elif isinstance(versions_raw, Mapping):
        items = []
        for version, body in versions_raw.items():
            if not isinstance(body, Mapping):
                raise ComponentSpecError(f"组件 {component_id} 的版本 {version!r} 必须是对象")
            item = dict(body)
            item.setdefault("version", version)
            items.append(item)
    else:
        raise ComponentSpecError(f"组件 {component_id}.versions 必须是列表或对象")
    if not items:
        raise ComponentSpecError(f"组件 {component_id} 没有任何版本")
    versions: dict[str, VersionSpec] = {}
    for index, item in enumerate(items):
        spec = _parse_version(item, f"组件 {component_id}.versions[{index}]")
        if spec.version in versions:
            raise ComponentSpecError(f"组件 {component_id} 版本重复：{spec.version}")
        versions[spec.version] = spec
    recommended = raw.get("recommended") or {}
    if not isinstance(recommended, Mapping):
        raise ComponentSpecError(f"组件 {component_id}.recommended 必须是对象")
    rec_version = str(recommended.get("version") or "")
    rec_variant = str(recommended.get("variant") or "")
    if rec_version:
        if rec_version not in versions:
            raise ComponentSpecError(f"组件 {component_id} 的推荐版本不存在：{rec_version}")
        if rec_variant:
            try:
                validate_variant(rec_variant)
            except Exception as exc:  # noqa: BLE001
                raise ComponentSpecError(
                    f"组件 {component_id} 的推荐变体不合法：{rec_variant}") from exc
            if rec_variant not in versions[rec_version].variants:
                raise ComponentSpecError(f"组件 {component_id} 的推荐变体不存在：{rec_variant}")
    elif rec_variant:
        raise ComponentSpecError(f"组件 {component_id} 指定了推荐变体但缺少推荐版本")
    return ComponentSpec(
        id=component_id, name=str(raw.get("name") or component_id),
        category=str(raw.get("category") or ""), versions=versions,
        recommended_version=rec_version, recommended_variant=rec_variant,
        homepage=http_url(raw.get("homepage"), f"组件 {component_id}.homepage"),
    )


class ComponentIndex:
    """已校验的组件索引；所有查找失败都显式报错，不做模糊匹配。"""

    def __init__(self, components: Mapping[str, ComponentSpec], runtimes=None):
        self._components = dict(components)
        self.runtimes = dict(runtimes or {})

    @classmethod
    def from_dict(cls, data: Any) -> "ComponentIndex":
        if not isinstance(data, Mapping):
            raise ComponentSpecError("组件索引必须是 JSON 对象")
        schema = data.get("schemaVersion", 1)
        if schema != 1:
            raise ComponentSpecError(f"不支持的索引 schemaVersion={schema!r}")
        raw_components = data.get("components")
        if raw_components is None:
            raise ComponentSpecError("组件索引缺少 components")
        if isinstance(raw_components, Mapping):
            items = []
            for cid, body in raw_components.items():
                if not isinstance(body, Mapping):
                    raise ComponentSpecError(f"组件 {cid!r} 必须是对象")
                item = dict(body)
                item.setdefault("id", cid)
                items.append(item)
        elif isinstance(raw_components, (list, tuple)):
            items = list(raw_components)
        else:
            raise ComponentSpecError("组件索引 components 必须是列表或对象")
        components: dict[str, ComponentSpec] = {}
        for item in items:
            spec = _parse_component(item)
            if spec.id in components:
                raise ComponentSpecError(f"组件 id 重复：{spec.id}")
            components[spec.id] = spec
        from .component_runtime import parse_runtimes

        return cls(components, parse_runtimes(data.get("runtimes")))

    @classmethod
    def from_file(cls, path: Any) -> "ComponentIndex":
        target = Path(path)
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ComponentSpecError(f"组件索引读取失败：{target}：{exc}") from exc
        return cls.from_dict(data)

    # ---- 查找 ----
    def ids(self) -> list[str]:
        return sorted(self._components)

    def component(self, component_id: str) -> ComponentSpec:
        cid = validate_component_id(component_id)
        spec = self._components.get(cid)
        if spec is None:
            raise UnknownComponent(f"未知组件：{cid}", details={"component": cid})
        return spec

    def version(self, component_id: str, version: str) -> VersionSpec:
        spec = self.component(component_id)
        v = str(version)
        found = spec.versions.get(v)
        if found is None:
            raise UnknownVersion(
                f"组件 {spec.id} 没有版本 {v!r}（可用：{', '.join(sorted(spec.versions))}）",
                details={"component": spec.id, "version": v})
        return found

    def variant(self, component_id: str, version: str, variant: str) -> VariantSpec:
        version_spec = self.version(component_id, version)
        name = str(variant)
        found = version_spec.variants.get(name)
        if found is None:
            raise UnknownVariant(
                f"组件 {component_id} 版本 {version} 没有变体 {name!r}"
                f"（可用：{', '.join(sorted(version_spec.variants))}）",
                details={"component": component_id, "version": version, "variant": name})
        return found

    def pick_version(self, component_id: str) -> str:
        spec = self.component(component_id)
        if spec.recommended_version:
            return spec.recommended_version
        if len(spec.versions) == 1:
            return next(iter(spec.versions))
        raise UnknownVersion(
            f"组件 {spec.id} 未指定版本且没有唯一/推荐版本（可用：{', '.join(sorted(spec.versions))}）",
            details={"component": spec.id})

    def pick_variant(self, component_id: str, version: str, *,
                     platform: str, arch: str) -> str:
        spec = self.component(component_id)
        version_spec = self.version(component_id, version)
        plat, arc = normalize_platform(platform), normalize_arch(arch)
        matched = [v for v in version_spec.variants.values() if variant_matches(v, plat, arc)]
        recommended = spec.recommended_variant
        if recommended and any(v.name == recommended for v in matched):
            return recommended
        if len(matched) == 1:
            return matched[0].name
        if not matched:
            raise VariantMismatch(
                f"组件 {spec.id} 版本 {version} 没有匹配 {plat}-{arc} 的变体"
                f"（可用：{', '.join(sorted(version_spec.variants))}）",
                details={"component": spec.id, "version": version,
                         "platform": plat, "arch": arc})
        raise VariantAmbiguous(
            f"组件 {spec.id} 版本 {version} 有多个匹配 {plat}-{arc} 的变体，请显式指定："
            f"{', '.join(sorted(v.name for v in matched))}",
            details={"component": spec.id, "version": version,
                     "platform": plat, "arch": arc})


# ---- requires 检查 ----
def normalize_hardware(hardware: Any) -> dict:
    """把硬件能力归一成 name -> 值；值可为布尔、版本字符串或数字。"""
    if hardware is None:
        return {}
    if isinstance(hardware, Mapping):
        return {str(k): v for k, v in hardware.items()}
    if isinstance(hardware, (str, bytes)):
        return {str(hardware): True} if hardware else {}
    try:
        return {str(item): True for item in hardware}
    except TypeError:
        return {str(hardware): True}


def _hardware_present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    return text not in ("", "0", "false", "no", "off", "none", "absent", "missing")


def evaluate_requires(requires: Any, *, tlh_version: str | None, hardware: Any,
                      active_versions: Mapping[str, str]) -> list[dict]:
    """返回未满足的依赖列表（空列表=满足）；不抛异常，便于一次报告全部缺项。"""
    failures: list[dict] = []
    if not requires:
        return failures
    if not isinstance(requires, Mapping):
        return [{"kind": "requires", "message": "requires 必须是对象"}]
    tlh = requires.get("tlh")
    if tlh:
        if not tlh_version:
            failures.append({"kind": "tlh", "message": "未注入 TLH 版本，无法验证 requires.tlh",
                             "requirement": str(tlh)})
        else:
            try:
                ok = satisfies(str(tlh_version), str(tlh))
            except ValueError as exc:
                ok = False
                failures.append({"kind": "tlh", "message": f"TLH 版本约束不合法：{exc}",
                                 "requirement": str(tlh)})
            if not ok and not any(f.get("kind") == "tlh" for f in failures):
                failures.append({
                    "kind": "tlh", "requirement": str(tlh), "actual": str(tlh_version),
                    "message": f"TLH 版本 {tlh_version} 不满足 {tlh}",
                })
    hw = normalize_hardware(hardware)
    items = requires.get("hardware") or []
    if isinstance(items, str):
        items = [items]
    for item in items:
        match = re.match(r"^([A-Za-z0-9_.-]+)\s*(.*)$", str(item).strip())
        if not match:
            failures.append({"kind": "hardware", "requirement": str(item),
                             "message": f"硬件能力约束不合法：{item!r}"})
            continue
        name, rest = match.group(1), match.group(2).strip()
        value = hw.get(name)
        if rest:
            if not _hardware_present(value):
                failures.append({"kind": "hardware", "name": name, "requirement": str(item),
                                 "message": f"缺少硬件能力 {name}（要求 {rest}）"})
                continue
            if isinstance(value, bool) or not re.match(r"^\d", str(value).strip()):
                failures.append({"kind": "hardware", "name": name, "requirement": str(item),
                                 "message": f"硬件能力 {name} 只有存在标记，缺少可比较的版本"})
                continue
            try:
                ok = satisfies(str(value), rest)
            except ValueError as exc:
                failures.append({"kind": "hardware", "name": name, "requirement": str(item),
                                 "message": f"硬件能力约束不合法：{exc}"})
                continue
            if not ok:
                failures.append({"kind": "hardware", "name": name, "requirement": str(item),
                                 "actual": str(value),
                                 "message": f"硬件能力 {name}={value} 不满足 {rest}"})
        elif not _hardware_present(value):
            failures.append({"kind": "hardware", "name": name, "requirement": str(item),
                             "message": f"缺少硬件能力 {name}"})
    components = requires.get("components") or {}
    if not isinstance(components, Mapping):
        failures.append({"kind": "components", "message": "requires.components 必须是对象"})
        return failures
    for cid, expr in components.items():
        actual = active_versions.get(str(cid))
        if not actual:
            failures.append({"kind": "component", "name": str(cid), "requirement": str(expr),
                             "message": f"缺少依赖组件 {cid}（要求 {expr}）"})
            continue
        try:
            ok = satisfies(str(actual), str(expr))
        except ValueError as exc:
            failures.append({"kind": "component", "name": str(cid), "requirement": str(expr),
                             "message": f"组件依赖约束不合法：{exc}"})
            continue
        if not ok:
            failures.append({"kind": "component", "name": str(cid), "requirement": str(expr),
                             "actual": str(actual),
                             "message": f"组件 {cid} 版本 {actual} 不满足 {expr}"})
    return failures


def check_requires(requires: Any, *, tlh_version: str | None, hardware: Any,
                   active_versions: Mapping[str, str], component_id: str = "",
                   version: str = "", variant: str = "") -> None:
    failures = evaluate_requires(requires, tlh_version=tlh_version, hardware=hardware,
                                 active_versions=active_versions)
    if failures:
        label = f"{component_id} {version}/{variant}".strip()
        raise RequirementNotMet(
            f"组件 {label} 的依赖未满足：" + "；".join(str(f.get("message")) for f in failures),
            details={"component": component_id, "version": version, "variant": variant,
                     "missing": failures})


def variant_matches(spec: VariantSpec, platform: str, arch: str) -> bool:
    plat, arc = normalize_platform(platform), normalize_arch(arch)
    return spec.platform in ("any", plat) and spec.arch in ("any", arc)


__all__ = [
    "ComponentIndex", "ComponentSpec", "PackageDependency", "VariantSpec", "VersionSpec",
    "check_requires", "evaluate_requires", "normalize_hardware", "variant_matches",
]
