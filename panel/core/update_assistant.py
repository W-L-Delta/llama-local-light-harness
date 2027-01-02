# -*- coding: utf-8 -*-
"""TLH 自更新助手内核（不接 UI / API）：检查、暂存、退出后切换计划、健康确认、回滚。

边界：
- ``stage()`` 只调用组件管理器把新版本放到组件目录并切换 active/previous，
  不替换安装根里运行中的 exe/DLL，也不执行组件声明的 postInstall 代码；
- ``check()`` 默认只读本地索引与组件状态，不联网；显式 ``network=True`` 时附带可选
  上游查询报告（GitHub/npm），远端版本不进入 ``candidates``，资产信息仍只取本地索引；
- ``apply_after_exit()`` 只输出计划 JSON 与启动脚本文本（可选写到组件根下），
  真正替换由操作者退出 TLH 后运行 ``scripts/apply-tlh-update.py`` 完成；
- 只操作 ``component_id``（默认 tlh），不触碰 panel/data、模型、会话、配置。
"""
from __future__ import annotations

import copy
import json
import re
import time
from pathlib import Path
from typing import Any, Mapping

from .atomicfile import write_json
from .component_errors import ComponentNotInstalled, ComponentSpecError
from .component_index import ComponentIndex, evaluate_requires, variant_matches
from .component_mirrors import order_mirrors, read_mirror_order
from .component_signature import describe_signature
from .component_model import (
    DOWNLOAD_TYPES, detect_platform, normalize_platform, validate_component_id,
    validate_variant, validate_version,
)
from .components import ComponentManager
from .update_assistant_external import ExternalPlanMixin
from .update_assistant_health import (
    UpdateHealthContext, interpret_health, invoke_health,
)
from .update_assistant_plan import (
    UpdateAssistantError, UpdatePlanError, component_record,
)
from .update_assistant_semver import compare_semver, parse_semver, semver_key
from .update_assistant_upstream import attach_upstream


class UpdateAssistant(ExternalPlanMixin):
    """TLH 自更新助手；路径与组件管理器均可注入，便于测试与集成。"""

    def __init__(self, root=None, manager=None, component_id: str = "tlh",
                 install_root=None, *, index=None, platform=None, arch=None,
                 tlh_version=None, fetch=None, health_check=None,
                 restart_command=None):
        self.component_id = validate_component_id(component_id)
        if manager is None:
            options: dict[str, Any] = {"root": root, "index": index}
            if platform is not None:
                options["platform"] = platform
            if arch is not None:
                options["arch"] = arch
            if tlh_version is not None:
                options["tlh_version"] = tlh_version
            if fetch is not None:
                options["fetch"] = fetch
            manager = ComponentManager(**options)
        self.manager = manager
        if health_check is not None and not callable(health_check):
            raise UpdateAssistantError("health_check 必须是可调用对象")
        if restart_command is not None and isinstance(restart_command, (str, bytes)):
            raise UpdatePlanError("restart_command 必须是 argv 列表，不接受命令字符串")
        self._health_check = health_check
        self._restart_command = restart_command
        self._root_arg = root
        self._platform_arg = platform
        self._arch_arg = arch
        self._index_arg = index
        self.root = self._components_root()
        if install_root is None:
            install_root = Path(__file__).resolve().parents[2]
        self.install_root = Path(install_root)
        self._memory_stage: dict | None = None

    # ---- 依赖注入解析 ----
    def _components_root(self) -> Path | None:
        candidates = [getattr(self.manager, "root", None)]
        store = getattr(self.manager, "store", None)
        candidates.append(getattr(store, "root", None))
        candidates.append(self._root_arg)
        for raw in candidates:
            if isinstance(raw, (str, Path)) and str(raw):
                try:
                    return Path(raw).resolve()
                except OSError:
                    continue
        return None

    def _platform_name(self) -> str:
        raw = getattr(self.manager, "_platform", None)
        if isinstance(raw, str) and raw:
            return normalize_platform(raw)
        if self._platform_arg:
            return normalize_platform(self._platform_arg)
        return detect_platform()[0]

    def _arch_name(self) -> str:
        raw = getattr(self.manager, "_arch", None)
        if isinstance(raw, str) and raw:
            return raw
        if self._arch_arg:
            return str(self._arch_arg)
        return detect_platform()[1]

    def _hardware(self) -> dict:
        raw = getattr(self.manager, "_hardware", None)
        return dict(raw) if isinstance(raw, Mapping) else {}

    def _index_for(self, index: Any) -> ComponentIndex:
        if index is None:
            index = (self._index_arg if self._index_arg is not None
                     else getattr(self.manager, "index", None))
        if index is None:
            raise ComponentSpecError("缺少组件索引，无法检查/暂存 TLH 更新")
        if isinstance(index, ComponentIndex):
            return index
        if isinstance(index, (str, Path)):
            return ComponentIndex.from_file(index)
        if isinstance(index, Mapping):
            return ComponentIndex.from_dict(index)
        raise ComponentSpecError("索引必须是 ComponentIndex、文件路径或 JSON 对象")

    def _snapshot(self) -> Mapping:
        snapshot = self.manager.snapshot(self.component_id)
        return snapshot if isinstance(snapshot, Mapping) else {"components": {}}

    def _component_state(self) -> Mapping | None:
        snapshot = self._snapshot()
        components = snapshot.get("components") if isinstance(snapshot, Mapping) else None
        comp = components.get(self.component_id) if isinstance(components, Mapping) else None
        return comp if isinstance(comp, Mapping) else None

    # ---- 暂存记录（组件根下的 .update-assistant 侧车） ----
    def _sidecar_path(self) -> Path | None:
        if self.root is None:
            return None
        return self.root / ".update-assistant" / f"{self.component_id}.json"

    def _read_stage_record(self) -> dict | None:
        path = self._sidecar_path()
        if path is None:
            return copy.deepcopy(self._memory_stage)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("component") != self.component_id:
            return None
        return data

    def _save_stage_record(self, record: dict) -> None:
        path = self._sidecar_path()
        if path is None:
            self._memory_stage = copy.deepcopy(record)
            return
        write_json(path, record)

    def _mutate_stage_record(self, version: Any, mutate) -> None:
        record = self._read_stage_record()
        if not isinstance(record, Mapping) or not isinstance(record.get("staged"), Mapping):
            return
        if str(record["staged"].get("version")) != str(version):
            return
        updated = copy.deepcopy(dict(record))
        mutate(updated)
        try:
            self._save_stage_record(updated)
        except Exception:  # noqa: BLE001 - 侧车记录失败不覆盖健康结果
            pass

    # ---- 1. 只读检查更新 ----
    def check(self, current_version: Any, index: Any = None, *,
              network: bool = False) -> dict:
        current = str(current_version)
        semver_key(current)
        idx = self._index_for(index)
        spec = idx.component(self.component_id)
        snapshot = self._snapshot()
        components = snapshot.get("components") if isinstance(snapshot, Mapping) else None
        active_versions: dict[str, str] = {}
        if isinstance(components, Mapping):
            for cid, comp in components.items():
                if isinstance(comp, Mapping) and isinstance(comp.get("active"), Mapping):
                    version = comp["active"].get("version")
                    if isinstance(version, str) and version:
                        active_versions[str(cid)] = version
        platform, arch, hardware = self._platform_name(), self._arch_name(), self._hardware()
        mirror_tokens = read_mirror_order()
        candidates: list[dict] = []
        ignored: list[str] = []
        for version, version_spec in spec.versions.items():
            if parse_semver(version) is None:
                ignored.append(version)
                continue
            if compare_semver(version, current) <= 0:
                continue
            variants: list[dict] = []
            links: dict[str, dict] = {}
            compatible_variants: list[str] = []
            for name in sorted(version_spec.variants):
                variant = version_spec.variants[name]
                reasons: list[str] = []
                if variant.install_type not in DOWNLOAD_TYPES and variant.install_type != "link-only":
                    reasons.append(f"installType={variant.install_type} 不支持 TLH 暂存")
                if variant.install_type == "container":
                    reasons.append("container 变体需要外部运行时就绪，组件内核不处理")
                if not variant_matches(variant, platform, arch):
                    reasons.append(
                        f"变体面向 {variant.platform}-{variant.arch}，当前是 {platform}-{arch}")
                if variant.post_install:
                    reasons.append(
                        "声明了 postInstall 步骤，更新助手暂存时不会执行：" + ", ".join(variant.post_install))
                failures = evaluate_requires(
                    variant.requires, tlh_version=version, hardware=hardware,
                    active_versions=active_versions)
                for failure in failures:
                    reasons.append(str(failure.get("message") or failure))
                compatible = not reasons
                if compatible:
                    compatible_variants.append(name)
                ordered_mirrors = order_mirrors(variant.url, variant.mirrors, mirror_tokens)
                links[name] = {"url": variant.url, "mirrors": ordered_mirrors}
                variants.append({
                    "name": name, "platform": variant.platform, "arch": variant.arch,
                    "backend": variant.backend, "installType": variant.install_type,
                    "size": variant.size, "sha256": variant.sha256,
                    "entry": variant.entry, "command": list(variant.command),
                    "files": list(variant.files), "url": variant.url,
                    "mirrors": ordered_mirrors,
                    "signature": describe_signature(variant.signature),
                    "requiresLocalPath": variant.install_type == "link-only",
                    "compatible": compatible, "reasons": reasons,
                })
            recommended_variant = ""
            if (spec.recommended_version == version
                    and spec.recommended_variant in compatible_variants):
                recommended_variant = spec.recommended_variant
            if not recommended_variant and compatible_variants:
                recommended_variant = compatible_variants[0]
            candidates.append({
                "version": version, "releasedAt": version_spec.released_at,
                "notes": version_spec.notes,
                "recommended": spec.recommended_version == version,
                "compatible": bool(compatible_variants),
                "compatibleVariants": compatible_variants,
                "recommendedVariant": recommended_variant,
                "links": links, "variants": variants,
            })
        candidates.sort(key=lambda item: semver_key(item["version"]), reverse=True)
        latest = copy.deepcopy(candidates[0]) if candidates else None
        best = next((copy.deepcopy(item) for item in candidates if item["compatible"]), None)
        result = {
            "ok": True,
            "component": self.component_id,
            "currentVersion": current,
            "updateAvailable": bool(candidates),
            "latest": latest,
            "bestCompatible": best,
            "candidates": candidates,
            "ignoredTags": ignored,
            "platform": platform,
            "arch": arch,
            "recommendedVersion": spec.recommended_version,
            "recommendedVariant": spec.recommended_variant,
            "networkUsed": False,
            "upstream": None,
        }
        return attach_upstream(result, spec, self.component_id, current, network=network)

    # ---- 2. 暂存（只写组件目录 + active/previous） ----
    def stage(self, version: Any, variant: Any = None, cancel: Any = None, *,
              path: Any = None, progress: Any = None) -> dict:
        cid = self.component_id
        idx = self._index_for(None)
        ver = (idx.pick_version(cid) if version in (None, "")
               else validate_version(version))
        var = (idx.pick_variant(cid, ver, platform=self._platform_name(), arch=self._arch_name())
               if variant in (None, "") else validate_variant(variant))
        spec = idx.variant(cid, ver, var)
        if spec.post_install:
            raise UpdateAssistantError(
                "暂存 TLH 更新不执行 postInstall 步骤（拒绝执行被更新代码）："
                + ", ".join(str(step) for step in spec.post_install))
        if spec.install_type == "link-only":
            link_path = path if path not in (None, "") else spec.url
            if not link_path or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", str(link_path)):
                raise UpdateAssistantError(
                    "link-only 变体需要本地路径：请通过 path= 指定，或让索引 url 指向本地路径")
            result = self.manager.link(cid, ver, var, str(link_path), cancel=cancel)
        else:
            result = self.manager.install(cid, ver, var, cancel=cancel, progress=progress)
        comp = self._component_state()
        record_data = component_record(comp, result.version, result.variant) if comp else None
        staged_info = {
            "version": result.version,
            "variant": result.variant,
            "installType": result.install_type,
            "path": result.path,
            "entry": result.entry,
            "verified": bool(result.verified),
            "sha256": str(record_data.get("sha256") or "") if record_data else "",
        }
        previous_after = comp.get("previous") if comp else None
        previous_copy = (copy.deepcopy(dict(previous_after))
                         if isinstance(previous_after, Mapping) else None)
        record = {
            "schemaVersion": 1,
            "component": cid,
            "status": "staged",
            "healthStatus": "pending",
            "staged": staged_info,
            "previous": previous_copy,
            "stagedAt": time.time(),
            "healthCheckedAt": None,
            "healthError": "",
            "rolledBackAt": None,
            "rolledBackFrom": None,
            "rolledBackTo": None,
        }
        prior = self._read_stage_record()
        if (result.already_active and isinstance(prior, Mapping)
                and prior.get("status") == "staged"
                and isinstance(prior.get("staged"), Mapping)
                and str(prior["staged"].get("version")) == result.version
                and str(prior["staged"].get("variant")) == result.variant):
            record = copy.deepcopy(dict(prior))
            merged = dict(record.get("staged") or {})
            merged.update(staged_info)
            record["staged"] = merged
            record["previous"] = previous_copy
        try:
            self._save_stage_record(record)
        except Exception as exc:  # noqa: BLE001 - 侧车失败时尽量恢复旧 active
            notes = ""
            try:
                if result.switched:
                    self.manager.rollback(cid)
            except Exception as rollback_exc:  # noqa: BLE001
                notes = f"；恢复 active 失败：{type(rollback_exc).__name__}: {rollback_exc}"
            raise UpdateAssistantError(
                f"记录暂存状态失败：{type(exc).__name__}: {exc}{notes}") from exc
        comp_after = self._component_state()
        active_after = comp_after.get("active") if comp_after else None
        previous_state = comp_after.get("previous") if comp_after else None
        return {
            "ok": True,
            "component": cid,
            "version": result.version,
            "variant": result.variant,
            "installType": result.install_type,
            "staged": True,
            "status": record.get("status"),
            "healthStatus": record.get("healthStatus"),
            "healthPending": record.get("healthStatus") == "pending",
            "stagedPath": result.path,
            "entry": result.entry,
            "verified": bool(result.verified),
            "alreadyActive": bool(result.already_active),
            "installed": bool(result.installed),
            "reused": bool(result.reused),
            "switched": bool(result.switched),
            "previous": result.previous.as_dict() if result.previous else None,
            "active": copy.deepcopy(active_after),
            "previousActive": copy.deepcopy(previous_state),
            "health": {"status": record.get("healthStatus"), "pending": record.get("healthStatus") == "pending"},
            "result": result.as_dict(),
        }

    # ---- 3. 健康确认；失败回滚 previous；没有检查不宣称健康 ----
    def verify_health(self, version: Any, health_check: Any = None) -> dict:
        cid = self.component_id
        wanted = str(version)
        check = health_check if health_check is not None else self._health_check
        comp = self._component_state()
        active = comp.get("active") if comp else None
        if not isinstance(active, Mapping):
            return {
                "ok": False, "healthy": False, "checked": False, "rolledBack": False,
                "component": cid, "version": wanted, "code": "component_not_installed",
                "error": f"组件 {cid} 没有 active 版本，无法验证健康",
            }
        if str(active.get("version")) != wanted:
            return {
                "ok": False, "healthy": False, "checked": False, "rolledBack": False,
                "component": cid, "version": wanted, "active": copy.deepcopy(dict(active)),
                "code": "active_version_mismatch",
                "error": f"active 版本是 {active.get('version')}，不是要验证的 {wanted}；不切换状态",
            }
        if check is None:
            def mark_unverified(record: dict) -> None:
                if record.get("healthStatus") == "pending":
                    record["healthStatus"] = "unverified"
                    record["healthError"] = "没有提供健康检查，不能宣称健康"
            self._mutate_stage_record(wanted, mark_unverified)
            return {
                "ok": False, "healthy": False, "checked": False, "rolledBack": False,
                "component": cid, "version": wanted, "variant": active.get("variant"),
                "code": "health_check_missing", "verified": False,
                "error": "没有提供健康检查，不能宣称健康；状态保持待确认",
            }
        if not callable(check):
            raise UpdateAssistantError("health_check 必须是可调用对象")
        reason = ""
        healthy = False
        try:
            resolved = self.manager.resolve(cid)
            previous = comp.get("previous")
            context = UpdateHealthContext(
                component_id=cid, version=resolved.version, variant=resolved.variant,
                root=resolved.path, entry=resolved.entry,
                install_type=resolved.install_type, verified=bool(resolved.verified),
                previous=copy.deepcopy(dict(previous)) if isinstance(previous, Mapping) else None,
                install_root=self.install_root, command=tuple(resolved.command),
            )
            raw = invoke_health(check, context)
            healthy, reason = interpret_health(raw)
        except Exception as exc:  # noqa: BLE001 - 回调/解析异常都按健康失败处理
            healthy = False
            reason = f"{type(exc).__name__}: {exc}"
        if healthy:
            def mark_healthy(record: dict) -> None:
                record["status"] = "staged"
                record["healthStatus"] = "healthy"
                record["healthCheckedAt"] = time.time()
                record["healthError"] = ""
            self._mutate_stage_record(wanted, mark_healthy)
            return {
                "ok": True, "healthy": True, "checked": True, "rolledBack": False,
                "component": cid, "version": wanted, "variant": active.get("variant"),
                "verified": True, "healthVerified": True,
            }
        rollback = None
        rollback_error = ""
        rolled = False
        try:
            rolled_result = self.manager.rollback(cid)
            rolled = True
            rollback = (rolled_result.as_dict() if hasattr(rolled_result, "as_dict")
                        else dict(rolled_result) if isinstance(rolled_result, Mapping)
                        else {"result": str(rolled_result)})
        except Exception as exc:  # noqa: BLE001 - 回滚失败要连同健康失败一起报告
            rollback_error = f"{type(exc).__name__}: {exc}"

        def mark_failed(record: dict) -> None:
            record["healthStatus"] = "failed"
            record["healthCheckedAt"] = time.time()
            record["healthError"] = reason[:500]
            if rolled:
                record["status"] = "rolled-back"
                record["rolledBackAt"] = time.time()
                record["rolledBackFrom"] = {
                    "version": wanted, "variant": str(active.get("variant") or ""),
                }
                record["rolledBackTo"] = record.get("previous")
            if rollback_error:
                record["rollbackError"] = rollback_error[:500]
        self._mutate_stage_record(wanted, mark_failed)
        out = {
            "ok": False, "healthy": False, "checked": True, "rolledBack": rolled,
            "component": cid, "version": wanted, "variant": active.get("variant"),
            "code": "health_check_failed" if rolled else "health_check_failed_rollback_failed",
            "error": reason or "健康检查未通过",
        }
        if rollback is not None:
            out["rollback"] = rollback
        if rollback_error:
            out["rollbackError"] = rollback_error
        return out

    # ---- 4. 回滚与状态 ----
    def rollback(self) -> dict:
        cid = self.component_id
        result = self.manager.rollback(cid)
        if hasattr(result, "as_dict"):
            out = result.as_dict()
        elif isinstance(result, Mapping):
            out = dict(result)
        else:
            out = {"result": str(result)}
        from_ref = getattr(result, "rolled_back_from", None)
        if from_ref is None and isinstance(out.get("rolledBackFrom"), Mapping):
            from_ref = out["rolledBackFrom"]
        if from_ref is not None:
            mark = from_ref if isinstance(from_ref, Mapping) else getattr(
                from_ref, "as_dict", lambda: None)()
            if isinstance(mark, Mapping):
                def mark_rolled(record: dict) -> None:
                    record["status"] = "rolled-back"
                    record["rolledBackAt"] = time.time()
                    record["rolledBackFrom"] = dict(mark)
                    record["rolledBackTo"] = record.get("previous")
                self._mutate_stage_record(mark.get("version"), mark_rolled)
        comp = self._component_state()
        out.update({
            "ok": True,
            "active": copy.deepcopy(comp.get("active")) if comp else None,
            "previous": copy.deepcopy(comp.get("previous")) if comp else None,
            "pinned": bool(comp.get("pinned")) if comp else False,
            "verified": bool(comp.get("verified")) if comp else False,
            "staged": self._read_stage_record(),
        })
        return out

    def status(self, *, strict: bool = False) -> dict:
        cid = self.component_id
        snapshot = self._snapshot()
        components = snapshot.get("components") if isinstance(snapshot, Mapping) else None
        comp = components.get(cid) if isinstance(components, Mapping) else None
        record = self._read_stage_record()
        if isinstance(comp, Mapping):
            active = comp.get("active")
            if strict and not isinstance(active, Mapping):
                raise ComponentNotInstalled(
                    f"组件 {cid} 没有 active 版本", details={"component": cid})
            installed = comp.get("installed") if isinstance(comp.get("installed"), Mapping) else {}
            versions: list[dict] = []
            for version in sorted(installed):
                bucket = installed.get(version)
                if not isinstance(bucket, Mapping):
                    continue
                for variant in sorted(bucket):
                    item = bucket.get(variant)
                    if not isinstance(item, Mapping):
                        continue
                    versions.append({
                        "version": version, "variant": variant,
                        "installType": item.get("installType", ""),
                        "verified": bool(item.get("verified")),
                        "sha256": item.get("sha256", ""), "entry": item.get("entry", ""),
                        "size": item.get("size", 0), "linkPath": item.get("linkPath", ""),
                    })
            out = {
                "ok": True, "component": cid, "installed": True,
                "state": "active" if isinstance(active, Mapping) else "no_active",
                "active": copy.deepcopy(active), "previous": copy.deepcopy(comp.get("previous")),
                "pinned": bool(comp.get("pinned")), "verified": bool(comp.get("verified")),
                "variant": comp.get("variant", ""), "source": copy.deepcopy(comp.get("source", {})),
                "installedVersions": versions,
            }
        else:
            if strict:
                raise ComponentNotInstalled(
                    f"组件 {cid} 未安装或没有状态记录", details={"component": cid})
            out = {
                "ok": True, "component": cid, "installed": False, "state": "not_installed",
                "active": None, "previous": None, "pinned": False, "verified": False,
                "variant": "", "source": {}, "installedVersions": [],
                "code": "component_not_installed",
                "message": f"组件 {cid} 未安装或没有状态记录",
            }
        health_status = str(record.get("healthStatus") or "missing") if isinstance(record, Mapping) else "missing"
        matches = bool(
            isinstance(record, Mapping) and isinstance(record.get("staged"), Mapping)
            and isinstance(out.get("active"), Mapping)
            and str(record["staged"].get("version")) == str(out["active"].get("version"))
            and str(record["staged"].get("variant")) == str(out["active"].get("variant")))
        out.update({
            "staged": record,
            "stagedMatchesActive": matches,
            "health": {
                "status": health_status,
                "pending": health_status == "pending",
                "healthy": health_status == "healthy",
                "verified": health_status == "healthy",
                "checked": health_status in ("healthy", "failed"),
                "checkedAt": record.get("healthCheckedAt") if isinstance(record, Mapping) else None,
                "error": record.get("healthError", "") if isinstance(record, Mapping) else "",
            },
            "snapshot": snapshot,
            "serializable": True,
        })
        return out


__all__ = [
    "UpdateAssistant", "UpdateAssistantError", "UpdateHealthContext", "UpdatePlanError",
    "compare_semver", "parse_semver", "semver_key",
]
