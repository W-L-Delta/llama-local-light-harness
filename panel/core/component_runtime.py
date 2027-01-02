# -*- coding: utf-8 -*-
"""Node / Python 运行时本体：探测、按需获取与隔离安装（不修改全局 PATH）。

运行时产物来自组件索引顶层 ``runtimes``，每个变体固定 URL / size / SHA-256，
复用组件下载内核（.part、blob、资源租约、取消、进度）与安全解压，
安装到 ``<组件根>/runtimes/<name>/versions/<version>/<variant>``；
状态单独保存在 ``<组件根>/runtimes/<name>/state.json``，不改组件状态 schema。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .atomicfile import update_json
from .component_archive import safe_extract, verify_layout
from .component_errors import (
    ComponentError, ComponentSpecError, InstallCancelled, RuntimeUnavailable, VersionConflict,
)
from .component_locks import FileLock
from .component_model import (
    normalize_arch, normalize_platform, raise_if_cancelled, satisfies,
    validate_variant, validate_version,
)
from .component_process import ProcessResult, run_process

RUNTIME_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
RUNTIME_NAMES = ("node", "python")
RUNTIME_PROBE_TIMEOUT = 10.0
_VERSION_RE = re.compile(r"v?(\d+(?:\.\d+)+)")
_HOST_CANDIDATES = {"node": ("node",), "python": ("python", "python3")}


@dataclass(frozen=True)
class RuntimeVersionSpec:
    version: str
    variants: dict = field(default_factory=dict)


@dataclass(frozen=True)
class RuntimeSpec:
    name: str
    versions: dict = field(default_factory=dict)
    recommended_version: str = ""
    recommended_variant: str = ""

    def pick_version(self, version=None) -> str:
        if version not in (None, ""):
            value = validate_version(version)
            if value not in self.versions:
                raise RuntimeUnavailable(
                    f"运行时 {self.name} 没有版本 {value!r}", details={"runtime": self.name})
            return value
        if self.recommended_version:
            return self.recommended_version
        if len(self.versions) == 1:
            return next(iter(self.versions))
        raise RuntimeUnavailable(
            f"运行时 {self.name} 未指定版本且没有唯一/推荐版本", details={"runtime": self.name})

    def pick_variant(self, version: str, variant=None, *, platform: str, arch: str) -> str:
        body = self.versions.get(version)
        if body is None:
            raise RuntimeUnavailable(
                f"运行时 {self.name} 没有版本 {version!r}", details={"runtime": self.name})
        if variant not in (None, ""):
            name = validate_variant(variant)
            if name not in body.variants:
                raise RuntimeUnavailable(
                    f"运行时 {self.name} {version} 没有变体 {name!r}",
                    details={"runtime": self.name})
            return name
        plat, arc = normalize_platform(platform), normalize_arch(arch)
        matched = [v for v in body.variants.values()
                   if v.platform in ("any", plat) and v.arch in ("any", arc)]
        recommended = self.recommended_variant
        if recommended and any(v.name == recommended for v in matched):
            return recommended
        if len(matched) == 1:
            return matched[0].name
        if not matched:
            raise RuntimeUnavailable(
                f"运行时 {self.name} {version} 没有匹配 {plat}-{arc} 的变体",
                details={"runtime": self.name})
        raise RuntimeUnavailable(
            f"运行时 {self.name} {version} 有多个匹配 {plat}-{arc} 的变体，请显式指定",
            details={"runtime": self.name})


def validate_runtime_name(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not RUNTIME_NAME_RE.match(text):
        raise ComponentSpecError(f"运行时名不合法：{value!r}")
    return text


def parse_runtimes(raw: Any) -> dict[str, RuntimeSpec]:
    """解析索引顶层 runtimes；结构错误一律 fail-closed。"""
    if raw is None:
        return {}
    if not isinstance(raw, (list, tuple)):
        raise ComponentSpecError("runtimes 必须是列表")
    from .component_index import _parse_variant

    out: dict[str, RuntimeSpec] = {}
    for index, item in enumerate(raw):
        where = f"runtimes[{index}]"
        if not isinstance(item, Mapping):
            raise ComponentSpecError(f"{where} 必须是对象")
        name = validate_runtime_name(item.get("name"))
        if name in out:
            raise ComponentSpecError(f"运行时重复：{name}")
        raw_versions = item.get("versions")
        if isinstance(raw_versions, (list, tuple)):
            items = list(raw_versions)
        elif isinstance(raw_versions, Mapping):
            items = []
            for version, body in raw_versions.items():
                if not isinstance(body, Mapping):
                    raise ComponentSpecError(f"{where} 的版本 {version!r} 必须是对象")
                entry = dict(body)
                entry.setdefault("version", version)
                items.append(entry)
        else:
            raise ComponentSpecError(f"{where}.versions 必须是列表或对象")
        if not items:
            raise ComponentSpecError(f"{where} 没有任何版本")
        versions: dict[str, RuntimeVersionSpec] = {}
        for pos, body in enumerate(items):
            here = f"{where}.versions[{pos}]"
            if not isinstance(body, Mapping):
                raise ComponentSpecError(f"{here} 必须是对象")
            try:
                version = validate_version(body.get("version"))
            except Exception as exc:  # noqa: BLE001
                raise ComponentSpecError(f"{here}.version 不合法") from exc
            if version in versions:
                raise ComponentSpecError(f"{where} 版本重复：{version}")
            raw_variants = body.get("variants")
            if not isinstance(raw_variants, Mapping) or not raw_variants:
                raise ComponentSpecError(f"{here}.variants 必须是非空对象")
            variants = {}
            for variant_name, variant_body in raw_variants.items():
                spec = _parse_variant(str(variant_name), variant_body,
                                      f"{here}.variants[{variant_name}]")
                if spec.install_type != "archive":
                    raise ComponentSpecError(
                        f"{here}.variants[{variant_name}] 运行时只支持 archive")
                variants[spec.name] = spec
            versions[version] = RuntimeVersionSpec(version, variants)
        recommended = item.get("recommended") or {}
        if not isinstance(recommended, Mapping):
            raise ComponentSpecError(f"{where}.recommended 必须是对象")
        rec_version = str(recommended.get("version") or "")
        rec_variant = str(recommended.get("variant") or "")
        if rec_version:
            if rec_version not in versions:
                raise ComponentSpecError(f"{where} 推荐版本不存在：{rec_version}")
            if rec_variant:
                validate_variant(rec_variant)
                if rec_variant not in versions[rec_version].variants:
                    raise ComponentSpecError(f"{where} 推荐变体不存在：{rec_variant}")
        elif rec_variant:
            raise ComponentSpecError(f"{where} 指定推荐变体但缺少推荐版本")
        out[name] = RuntimeSpec(name, versions, rec_version, rec_variant)
    return out


def parse_runtime_version(text: Any) -> str:
    match = _VERSION_RE.search(str(text or ""))
    return match.group(1) if match else ""


def default_runtime_which(name: str) -> str:
    for candidate in _HOST_CANDIDATES.get(name, (name,)):
        found = shutil.which(candidate)
        if found:
            return found
    return ""


def default_runtime_probe(name: str, executable: str) -> str:
    result: ProcessResult = run_process([executable, "--version"],
                                        timeout=RUNTIME_PROBE_TIMEOUT, capture=True)
    return parse_runtime_version(result.output) if result.returncode == 0 else ""


def _version_ok(version: str, specifier: str) -> bool:
    if not version:
        return False
    if not str(specifier or "").strip():
        return True
    try:
        return satisfies(version, str(specifier))
    except ValueError:
        return False


class ComponentRuntimeMixin:
    def _runtime_root(self) -> Path:
        return self.store.root / "runtimes"

    def _runtime_state_path(self, name: str) -> Path:
        return self._runtime_root() / name / "state.json"

    def _runtime_lock(self, name: str) -> FileLock:
        return FileLock(self.store.locks_dir / f"runtime-{name}.lock", timeout=self._lock_timeout)

    def _read_runtime_state(self, name: str) -> dict:
        try:
            data = json.loads(self._runtime_state_path(name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _managed_runtime(self, name: str) -> dict | None:
        state = self._read_runtime_state(name)
        active = state.get("active")
        if not isinstance(active, Mapping):
            return None
        rel_dir = active.get("dir")
        rel_entry = active.get("entry")
        if not isinstance(rel_dir, str) or not isinstance(rel_entry, str):
            return None
        try:
            base = (self.store.root / rel_dir).resolve()
            base.relative_to(self.store.root.resolve())
            executable = (base / rel_entry).resolve()
            executable.relative_to(base)
        except (OSError, ValueError):
            return None
        if not executable.is_file():
            return None
        return {
            "name": name, "version": str(active.get("version") or ""),
            "variant": str(active.get("variant") or ""), "path": str(executable),
            "entry": str(executable), "dir": str(base),
            "command": list(active.get("command") or []),
        }

    def _host_runtime(self, name: str) -> dict | None:
        try:
            executable = self._runtime_which(name)
        except Exception:  # noqa: BLE001 - 探测失败按未发现处理
            executable = ""
        if not executable:
            return None
        try:
            version = self._runtime_probe(name, executable)
        except Exception:  # noqa: BLE001 - 运行时 CLI 探测失败不阻断状态报告
            version = ""
        parsed = parse_runtime_version(version)
        if not parsed:
            return None
        return {"name": name, "version": parsed, "path": str(executable)}

    def runtime_status(self) -> dict:
        """返回宿主机与托管运行时的探测状态；不下载、不改 PATH。"""
        names = sorted(set(self.index.runtimes) | set(RUNTIME_NAMES))
        rows: list[dict[str, Any]] = []
        for name in names:
            host = self._host_runtime(name)
            managed = self._managed_runtime(name)
            spec = self.index.runtimes.get(name)
            rows.append({
                "name": name,
                "host": host,
                "managed": managed,
                "available": bool(host or managed),
                "indexed": spec is not None,
                "versions": sorted(spec.versions) if spec is not None else [],
            })
        return {"runtimes": rows, "root": str(self._runtime_root()), "pathModified": False}

    def resolve_runtime(self, name, specifier="", *, acquire=False, cancel=None,
                        progress=None) -> dict:
        """按版本约束选宿主或托管运行时；acquire=True 时缺失才安装固定版本。"""
        name = validate_runtime_name(name)
        host = self._host_runtime(name)
        if host and _version_ok(host["version"], specifier):
            return {"source": "host", **host}
        managed = self._managed_runtime(name)
        if managed and _version_ok(managed["version"], specifier):
            return {"source": "managed", **managed}
        if acquire:
            installed = self.install_runtime(name, cancel=cancel, progress=progress)
            if _version_ok(installed["version"], specifier):
                result = dict(installed)
                result["downloadSource"] = result.pop("source", None)
                result["source"] = "managed"
                return result
            raise RuntimeUnavailable(
                f"运行时 {name} 已安装版本 {installed['version']} 不满足约束 {specifier!r}",
                details={"runtime": name, "requirement": str(specifier)})
        available = host["version"] if host else (managed["version"] if managed else "")
        raise RuntimeUnavailable(
            f"运行时 {name} 不可用或不满足 {specifier or '任意版本'}"
            f"（当前：{available or '未找到'}）；拒绝执行需要该运行时的组件",
            details={"runtime": name, "requirement": str(specifier)})

    def select_runtime_target(self, name, version=None, variant=None) -> tuple[str, str, object]:
        name = validate_runtime_name(name)
        spec = self.index.runtimes.get(name)
        if spec is None:
            raise RuntimeUnavailable(
                f"组件索引没有运行时 {name} 的固定版本条目",
                details={"runtime": name})
        ver = spec.pick_version(version)
        var = spec.pick_variant(ver, variant, platform=self._platform, arch=self._arch)
        return ver, var, spec.versions[ver].variants[var]

    def _audit_runtime(self, event: dict) -> None:
        try:
            self.store.append_audit(event)
        except Exception:  # noqa: BLE001 - 运行时审计失败不覆盖主流程
            pass

    def install_runtime(self, name, version=None, variant=None, *, cancel=None,
                        progress=None) -> dict:
        """把索引中固定的运行时归档隔离安装到组件根；不写系统目录/PATH。"""
        name = validate_runtime_name(name)
        ver, var, spec = self.select_runtime_target(name, version, variant)
        raise_if_cancelled(cancel)
        self._report_runtime_progress(progress, "starting", 0, spec.size, name, ver, var)
        with self._runtime_lock(name):
            state = self._read_runtime_state(name)
            target = self._runtime_root() / name / "versions" / ver / var
            active = state.get("active") if isinstance(state.get("active"), Mapping) else {}
            same = (active.get("version") == ver and active.get("variant") == var
                    and active.get("sha256") == spec.sha256)
            if same and target.is_dir() and not target.is_symlink():
                entry_path = verify_layout(target, files=tuple(spec.files), entry=spec.entry,
                                           command=tuple(spec.command))
                self._report_runtime_progress(progress, "done", spec.size, spec.size,
                                              name, ver, var, reused=True)
                return {"runtime": name, "version": ver, "variant": var, "path": str(target),
                        "entry": str(entry_path), "command": list(spec.command),
                        "reused": True, "alreadyActive": True, "source": "cached"}
            if target.exists() or target.is_symlink():
                raise VersionConflict(
                    f"运行时 {name} 目标目录已存在但未登记：{target}；拒绝覆盖",
                    details={"runtime": name, "version": ver, "variant": var})
            try:
                blob_sha, blob_path, blob_created, used_url = self._ensure_blob(
                    spec, cancel, "", progress=progress)
            except Exception as exc:
                self._audit_runtime({
                    "event": "runtime-install-failed", "runtime": name,
                    "version": ver, "variant": var,
                    "code": getattr(exc, "code", "component_error"),
                    "error": str(exc)[:400],
                })
                raise
            stage = self._runtime_root() / name / f".tmp-{uuid.uuid4().hex}"
            lease = self._resource_lease(spec, "extract", f"runtime:{name}")
            created_target = False
            try:
                stage.mkdir(parents=True, exist_ok=True)
                safe_extract(blob_path, stage, strip_components=spec.strip_components,
                             max_entries=self._max_entries,
                             max_total_bytes=self._max_extracted_bytes,
                             max_entry_bytes=self._max_entry_bytes, cancel=cancel)
                entry_path = verify_layout(stage, files=tuple(spec.files), entry=spec.entry,
                                           command=tuple(spec.command))
                if os.name != "nt" and not os.access(entry_path, os.X_OK):
                    os.chmod(entry_path, 0o755)
                raise_if_cancelled(cancel)
                if target.exists() or target.is_symlink():
                    raise VersionConflict(
                        f"运行时目标目录已存在：{target}；拒绝覆盖",
                        details={"runtime": name, "version": ver, "variant": var})
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(stage, target)
                created_target = True
                entry_path = verify_layout(target, files=tuple(spec.files), entry=spec.entry,
                                           command=tuple(spec.command))
                record = {
                    "version": ver, "variant": var, "sha256": spec.sha256,
                    "size": spec.size, "entry": spec.entry,
                    "dir": self.store.rel(target), "command": list(spec.command),
                    "source": {"url": used_url or spec.url, "cached": not bool(used_url)},
                    "installedAt": time.time(),
                }

                def mutate(data: dict) -> None:
                    data["schemaVersion"] = 1
                    data["name"] = name
                    data["previous"] = data.get("active")
                    data["active"] = record
                    installed = data.get("installed")
                    if not isinstance(installed, list):
                        installed = []
                    installed = [item for item in installed
                                 if not (isinstance(item, Mapping)
                                         and item.get("version") == ver
                                         and item.get("variant") == var)]
                    installed.append(record)
                    data["installed"] = installed

                update_json(self._runtime_state_path(name), mutate)
                self._audit_runtime({
                    "event": "runtime-install", "runtime": name, "version": ver,
                    "variant": var, "sha256": spec.sha256, "source": record["source"],
                })
                self._report_runtime_progress(progress, "done", spec.size, spec.size,
                                              name, ver, var)
                return {"runtime": name, "version": ver, "variant": var, "path": str(target),
                        "entry": str(entry_path), "command": list(spec.command),
                        "reused": False, "alreadyActive": False, "source": record["source"]}
            except Exception as exc:
                if created_target:
                    shutil.rmtree(target, ignore_errors=True)
                if stage.exists():
                    shutil.rmtree(stage, ignore_errors=True)
                if blob_created and blob_sha:
                    try:
                        if not self._blob_referenced(self.store.load_state(), blob_sha):
                            self.store.blob_path(blob_sha).unlink()
                    except (OSError, ComponentError):
                        pass
                self._audit_runtime({
                    "event": "runtime-install-failed", "runtime": name, "version": ver,
                    "variant": var, "code": getattr(exc, "code", "component_error"),
                    "error": str(exc)[:400],
                })
                raise
            finally:
                lease.release()
                if stage.exists():
                    shutil.rmtree(stage, ignore_errors=True)

    def _report_runtime_progress(self, progress, stage, downloaded, total, name, version,
                                 variant, **extra) -> None:
        if progress is None:
            return
        event = {"stage": stage, "downloaded": int(downloaded or 0),
                 "total": int(total or 0), "runtime": name, "version": version,
                 "variant": variant}
        event.update(extra)
        try:
            progress(event)
        except Exception:  # noqa: BLE001 - 进度回调失败不影响安装
            pass

    def _runtime_command_preflight(self, spec, cancel, progress) -> dict:
        """组件包声明 runtime 时的按需获取；失败降级为警告并记录审计。"""
        requirements = dict((getattr(spec, "package", None) or {}).get("runtime") or {})
        if not requirements:
            return {"requirements": {}, "warnings": []}
        warnings: list[dict] = []
        for name, expression in sorted(requirements.items()):
            raise_if_cancelled(cancel)
            try:
                chosen = self.resolve_runtime(name, expression, acquire=True,
                                              cancel=cancel, progress=progress)
                self._report_runtime_progress(progress, "install", 0, 0, name,
                                              chosen.get("version", ""), "", source=chosen["source"])
            except InstallCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - 自动获取失败降级为警告，不阻断组件安装
                if isinstance(exc, InstallCancelled):
                    raise
                warning = {"runtime": name, "requirement": str(expression),
                           "code": getattr(exc, "code", "component_error"),
                           "error": str(exc)[:300]}
                warnings.append(warning)
                self._audit_runtime({"event": "runtime-unavailable", **warning})
        return {"requirements": requirements, "warnings": warnings}

    def _runtime_command(self, command):
        """只有已安装托管运行时才替换命令首项；默认保持 "node"/"python" 原样。"""
        if not command:
            return command
        token = str(command[0])
        if "/" in token or "\\" in token:
            return command
        base = Path(token).name.lower()
        if base in ("node", "node.exe"):
            name = "node"
        elif base in ("python", "python.exe", "python3", "python3.exe"):
            name = "python"
        else:
            return command
        managed = self._managed_runtime(name)
        if managed:
            return (managed["entry"], *tuple(command[1:]))
        return command


__all__ = [
    "ComponentRuntimeMixin", "RUNTIME_NAMES", "RuntimeSpec", "RuntimeVersionSpec",
    "default_runtime_probe", "default_runtime_which", "parse_runtime_version",
    "parse_runtimes", "validate_runtime_name",
]
