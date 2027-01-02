# -*- coding: utf-8 -*-
"""自定义工具（“我的工具”）注册表：扫描、校验、启停、读取、创建、更新、删除。

数据目录可注入，默认 ``panel/data/custom-tools/<slug>/``（操作者数据，不随安装包覆盖）：

- ``tool.json``：manifest v1（字段见 ``core.custom_tools_schema``）；
- ``tool.py``：Python 脚本，stdin 读 JSON 参数、stdout 输出结果、非零退出即错误。

设计要点（§7.1 / §8.4）：

- 只认 ``custom_<slug>`` 强命名空间，不能覆盖内置工具；外部包升级不会写这个数据目录。
- 坏 manifest / 坏 tool.py 只跳过该工具并记录可读错误，不影响其它工具与面板。
- 目录、``tool.json``、``tool.py`` 均拒绝符号链接/Windows 联接；写入与删除前再次校验边界。
- 同一数据根的操作由可重入锁串行化（进程内 RLock + 跨进程锁文件，等待超时报 tool_locked）；manifest 与脚本都用同目录临时文件 + 原子替换保存。
- 版本号/更新时间由引擎维护：任何实际改动（含仅改代码）都会递增 version 并刷新 updated_at。
- 扫描每次读盘（不缓存），所以手工编辑 ``tool.json`` / ``tool.py`` 后立即生效。

本模块不执行工具代码；执行只在 ``core.custom_tools_exec`` 经沙箱 worker 进行。
"""
from __future__ import annotations

import ast
import json
import os
import shutil
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core.custom_tools_io import (
    _atomic_write_text,
    _error_record,
    _error_text,
    _is_link_like,
    _lock_for,
    _manifest_text,
    _mtime_iso,
    _no_duplicate_keys,
    _now_iso,
    _read_text_file,
    _reserved_names,
    _slug_arg,
    _validate_code,
    builtin_tool_names,
    default_root,
)
from core.custom_tools_manifest import validate_manifest
from core.custom_tools_schema import (
    MANIFEST_FIELDS,
    MAX_CODE_BYTES,
    MAX_MANIFEST_BYTES,
    NAME_PREFIX,
    SCHEMA_VERSION,
    SLUG_RE,
    TRUST_COUNTS,
    CustomToolError,
    form_to_params_schema,
    normalize_name_input,
    openai_tool,
    public_record,
    tool_name_for_slug,
)
from core.paths import inside
from core.tool_relations import (
    format_relation_detail,
    sanitize_relations,
    validate_relations,
)

__all__ = [
    "CustomToolStore", "TRUST_COUNTS", "builtin_tool_names", "default_root",
]


def _candidate_relation_errors(records: list[dict[str, Any]],
                               name: str) -> list[dict[str, str]]:
    """创建/更新候选的关系校验；单成员组暂存为待配对，不阻塞后续补齐成员。"""
    _rows, details = sanitize_relations(records)
    errors: list[dict[str, str]] = []
    for item in details:
        if str(item.get("name") or "") != name:
            continue
        message = str(item.get("message") or "")
        if message.startswith("exclusive_group ") and "至少需要两个工具" in message:
            continue
        errors.append({"field": str(item.get("field") or "relations"), "message": message})
    return errors


class CustomToolStore:
    """自定义工具数据目录的存储与校验入口；``root`` 为空时用默认数据目录。"""

    def __init__(self, root: str | Path | None = None, *, lock_timeout: float | None = None):
        self._injected = Path(root) if root is not None else None
        self._lock = _lock_for(self._root_path(), lock_timeout)

    # ---- 路径与读盘 -------------------------------------------------------
    def _root_path(self) -> Path:
        base = self._injected if self._injected is not None else default_root()
        return Path(os.path.abspath(str(base)))

    def _custom_tool_names(self) -> set[str]:
        """当前数据根下可能的自定义工具名（供关系引用预检；坏目录也会在扫描时再过滤）。"""
        names: set[str] = set()
        root = self._root_path()
        try:
            if not root.is_dir():
                return names
            for entry in root.iterdir():
                if SLUG_RE.match(entry.name) and entry.is_dir() and not _is_link_like(entry):
                    names.add(f"{NAME_PREFIX}{entry.name}")
        except OSError:
            pass
        return names

    def _load_tool_files(self, slug: str, path: Path,
                         known_names: set[str] | None = None) -> tuple[
            dict[str, Any] | None, str | None, list[dict[str, str]]]:
        errors: list[dict[str, str]] = []
        if _is_link_like(path):
            errors.append({"field": "path", "message": "工具目录不能是符号链接或联接"})
            return None, None, errors
        if not path.is_dir():
            errors.append({"field": "path", "message": "工具目录不存在或不是目录"})
            return None, None, errors
        try:
            root_real = self._root_path().resolve()
            if not inside(root_real, path):
                errors.append({"field": "path", "message": "工具目录越出自定义工具根目录"})
                return None, None, errors
        except OSError as exc:
            errors.append({"field": "path", "message": f"无法校验工具目录边界：{exc}"})
            return None, None, errors

        manifest_text: str | None = None
        try:
            manifest_text = _read_text_file(path / "tool.json", MAX_MANIFEST_BYTES, "tool.json")
        except CustomToolError as exc:
            errors.extend(exc.errors)
        code_text: str | None = None
        try:
            code_text = _read_text_file(path / "tool.py", MAX_CODE_BYTES, "tool.py")
        except CustomToolError as exc:
            errors.extend(exc.errors)

        manifest: dict[str, Any] | None = None
        if manifest_text is not None:
            try:
                raw = json.loads(manifest_text, object_pairs_hook=_no_duplicate_keys)
                manifest = validate_manifest(
                    raw, dir_slug=slug, reserved=_reserved_names(),
                    known_names=known_names)
                modified = _mtime_iso(path / "tool.json")
                if not manifest["updated_at"]:
                    manifest["updated_at"] = modified
                if not manifest["created_at"]:
                    manifest["created_at"] = manifest["updated_at"]
            except json.JSONDecodeError as exc:
                errors.append({
                    "field": "tool.json",
                    "message": f"JSON 语法错误：第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}",
                })
            except ValueError as exc:
                # json.loads 的 object_pairs_hook 抛出的重复键错误也是 ValueError；
                # CustomToolError 继承 ValueError，先按字段清单展开它。
                if isinstance(exc, CustomToolError):
                    errors.extend(exc.errors)
                else:
                    errors.append({"field": "tool.json", "message": f"解析失败：{exc}"})
            except Exception as exc:  # noqa: BLE001 - 任何损坏都只影响这一个工具
                errors.append({"field": "tool.json", "message": f"校验失败：{type(exc).__name__}: {exc}"})

        if code_text is not None:
            if not code_text.strip():
                errors.append({"field": "tool.py", "message": "tool.py 不能为空"})
            else:
                try:
                    ast.parse(code_text, filename=f"custom-tools/{slug}/tool.py")
                except SyntaxError as exc:
                    errors.append({
                        "field": "tool.py",
                        "message": f"第 {exc.lineno} 行语法错误：{exc.msg}",
                    })
                except ValueError as exc:
                    errors.append({"field": "tool.py", "message": f"源码无法解析：{exc}"})
        return manifest, code_text, errors

    # ---- 读接口 -----------------------------------------------------------
    def scan(self) -> dict[str, Any]:
        """扫描整个数据目录；坏工具进 ``errors``，不影响其它工具。"""
        root = self._root_path()
        result: dict[str, Any] = {
            "ok": True, "root": str(root), "exists": root.is_dir(),
            "tools": [], "errors": [], "warnings": [], "relation_errors": [],
            "counts": {"total": 0, "valid": 0, "enabled": 0, "disabled": 0, "error": 0},
        }
        with self._lock:
            if not root.exists():
                result["counts"]["total"] = 0
                return result
            if not root.is_dir():
                error = _error_record("", root, [
                    {"field": "path", "message": f"自定义工具目录不是目录：{root}"}])
                result["ok"] = False
                result["errors"].append(error)
                result["counts"]["error"] = 1
                result["counts"]["total"] = 1
                return result
            try:
                entries = sorted(root.iterdir(), key=lambda item: item.name)
            except OSError as exc:
                error = _error_record("", root, [
                    {"field": "path", "message": f"无法列出自定义工具目录：{exc}"}])
                result["ok"] = False
                result["errors"].append(error)
                result["counts"]["error"] = 1
                result["counts"]["total"] = 1
                return result
            known_names = self._custom_tool_names()
            loaded: list[tuple[str, Path, dict[str, Any]]] = []
            for entry in entries:
                slug = entry.name
                if not SLUG_RE.match(slug):
                    continue
                if _is_link_like(entry):
                    errors = [{"field": "path", "message": "工具目录不能是符号链接或联接"}]
                    result["errors"].append(_error_record(slug, entry, errors))
                    result["counts"]["error"] += 1
                    continue
                if not entry.is_dir():
                    continue
                manifest, code_text, errors = self._load_tool_files(
                    slug, entry, known_names)
                if errors or manifest is None or code_text is None:
                    if not errors:
                        errors = [{"field": "tool.py", "message": "工具文件不完整"}]
                    result["errors"].append(_error_record(slug, entry, errors))
                    result["counts"]["error"] += 1
                    continue
                loaded.append((slug, entry, public_record(manifest, path=str(entry))))
            records = [item[2] for item in loaded]
            relation_errors = validate_relations(records)
            if relation_errors:
                result["relation_errors"] = relation_errors
            cleaned, details = sanitize_relations(records)
            by_name: dict[str, list[dict[str, str]]] = {}
            for item in details:
                by_name.setdefault(str(item.get("name") or ""), []).append(item)
            for (slug, entry, _raw_record), record in zip(loaded, cleaned, strict=True):
                relation_items = by_name.get(str(record.get("name") or ""), [])
                if relation_items:
                    record["relation_errors"] = [
                        format_relation_detail(item) for item in relation_items]
                    result["warnings"].append({
                        "slug": slug, "name": record.get("name"), "path": str(entry),
                        "errors": [{"field": str(item.get("field") or ""),
                                    "message": str(item.get("message") or "")}
                                   for item in relation_items],
                    })
                result["tools"].append(record)
                if record["enabled"]:
                    result["counts"]["enabled"] += 1
                else:
                    result["counts"]["disabled"] += 1
            counts = result["counts"]
            counts["valid"] = counts["enabled"] + counts["disabled"]
            counts["total"] = counts["valid"] + counts["error"]
        return result

    def load(self, name_or_slug: str) -> dict[str, Any]:
        """读一个工具并返回公开记录；名称非法/不存在/校验失败都抛 ``CustomToolError``。"""
        slug = _slug_arg(name_or_slug)
        with self._lock:
            root = self._root_path()
            if not root.is_dir():
                raise CustomToolError(
                    f"未找到自定义工具：{slug}", field="name", code="not_found")
            scan = self.scan()
            for record in scan["tools"]:
                if str(record.get("slug") or "") == slug:
                    return record
            for item in scan["errors"]:
                if str(item.get("slug") or "") != slug:
                    continue
                errors = list(item.get("errors") or [])
                if not errors:
                    errors = [{"field": "tool.json", "message": str(item.get("error") or "校验失败")}]
                raise CustomToolError(
                    f"自定义工具 {slug} 校验失败：{_error_text(errors)}",
                    field=errors[0]["field"], code="invalid_tool", errors=errors)
            path = root / slug
            if not path.exists() and not _is_link_like(path):
                raise CustomToolError(
                    f"未找到自定义工具：{slug}", field="name", code="not_found")
            raise CustomToolError(
                f"自定义工具 {slug} 校验失败", field="tool.json", code="invalid_tool")

    def read_source(self, name_or_slug: str) -> str:
        """读取 tool.py 源码（即使 manifest 有错也可读，方便管理页修复）。"""
        slug = _slug_arg(name_or_slug)
        with self._lock:
            path = self._root_path() / slug
            if _is_link_like(path):
                raise CustomToolError(
                    f"自定义工具 {slug} 的目录不能是符号链接或联接",
                    field="path", code="invalid_tool")
            if not path.is_dir():
                raise CustomToolError(
                    f"未找到自定义工具：{slug}", field="name", code="not_found")
            return _read_text_file(path / "tool.py", MAX_CODE_BYTES, "tool.py")

    def exists(self, name_or_slug: str) -> bool:
        try:
            self.load(name_or_slug)
        except CustomToolError:
            return False
        return True

    def surface_records(self) -> list[dict[str, Any]]:
        """给 ``core.tool_surface.resolve_tool_surface`` 用的目录记录（只含已启用工具）。"""
        records = []
        for record in self.scan()["tools"]:
            if not record.get("enabled"):
                continue
            records.append({
                "name": record["name"],
                "source": "tlh",
                "level": "full",
                "meta": False,
                "parallel": False,
                "tags": dict(record.get("tags") or {}),
                "origin": "user",
                "exclusive_group": str(record.get("exclusive_group") or ""),
                "overlaps": list(record.get("overlaps") or []),
                "display_name": record.get("display_name") or record["name"],
            })
        return records

    def catalog_entries(self, *, include_disabled: bool = True) -> list[dict[str, Any]]:
        """管理页/控制台用的公开记录（含启停状态与校验错误不在其中）。"""
        tools = self.scan()["tools"]
        if include_disabled:
            return tools
        return [record for record in tools if record.get("enabled")]

    def openai_tools(self, lang: str = "zh", *, include_disabled: bool = False) -> list[dict[str, Any]]:
        """把可用工具转成 OpenAI tools 格式（调用方仍需按卡片/会话权限裁剪）。"""
        return [
            openai_tool(record, lang)
            for record in self.scan()["tools"]
            if include_disabled or record.get("enabled")
        ]

    # ---- 写接口 -----------------------------------------------------------
    def create(self, payload: Mapping[str, Any], code: str | None = None) -> dict[str, Any]:
        """新建工具。``payload`` 可省略 custom_ 前缀；``params`` 缺省时可用 ``form`` 生成。"""
        if not isinstance(payload, Mapping):
            raise CustomToolError("创建内容必须是 JSON 对象", field="payload", code="invalid_payload")
        data = dict(payload)
        if code is None:
            code = data.pop("code", None)
        else:
            data.pop("code", None)
        form = data.pop("form", None)
        form_items = data.pop("form_items", None)
        if form is None:
            form = form_items
        for key in ("version", "created_at", "updated_at"):
            data.pop(key, None)
        name_raw = data.pop("name", None)
        slug_raw = data.pop("slug", None)
        if name_raw is None and slug_raw is None:
            raise CustomToolError("缺少 name 或 slug", field="name", code="invalid_payload")
        candidates: list[str] = []
        if name_raw is not None:
            candidates.append(normalize_name_input(name_raw))
        if slug_raw is not None:
            candidates.append(tool_name_for_slug(slug_raw))
        if len(set(candidates)) != 1:
            raise CustomToolError("name 与 slug 不一致", field="name", code="invalid_payload")
        name = candidates[0]
        slug = name[len(NAME_PREFIX):]
        unknown = sorted(set(data) - MANIFEST_FIELDS)
        if unknown:
            raise CustomToolError(
                f"不支持的创建字段：{', '.join(unknown)}", field=unknown[0],
                code="invalid_payload")
        manifest = dict(data)
        manifest["name"] = name
        manifest.setdefault("schema", SCHEMA_VERSION)
        if "params" not in manifest and form is not None:
            manifest["params"] = form_to_params_schema(form)
        now = _now_iso()
        manifest["version"] = 1
        manifest["created_at"] = now
        manifest["updated_at"] = now
        normalized = validate_manifest(
            manifest, dir_slug=slug, reserved=_reserved_names(),
            known_names=self._custom_tool_names() | {name})
        code_text = _validate_code(code)
        root = self._root_path()
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CustomToolError(
                f"无法创建自定义工具目录：{exc}", field="path", code="io_error") from None
        if not root.is_dir():
            raise CustomToolError(
                f"自定义工具根路径不是目录：{root}", field="path", code="io_error")
        with self._lock:
            target = root / slug
            if _is_link_like(target) or target.exists():
                raise CustomToolError(
                    f"同名工具已存在：{normalized['name']}", field="name", code="already_exists")
            relation_errors = _candidate_relation_errors(
                self.scan()["tools"] + [public_record(normalized, path=str(target))],
                normalized["name"])
            if relation_errors:
                raise CustomToolError(
                    "工具关系校验失败：" + _error_text(relation_errors),
                    field=relation_errors[0]["field"], code="invalid_manifest",
                    errors=relation_errors)
            created = False
            try:
                os.mkdir(target)
                created = True
                _atomic_write_text(target / "tool.py", code_text)
                _atomic_write_text(target / "tool.json", _manifest_text(normalized))
                return self.load(normalized["name"])
            except FileExistsError:
                raise CustomToolError(
                    f"同名工具已存在：{normalized['name']}", field="name",
                    code="already_exists") from None
            except CustomToolError:
                if created:
                    shutil.rmtree(target, ignore_errors=True)
                raise
            except OSError as exc:
                if created:
                    shutil.rmtree(target, ignore_errors=True)
                raise CustomToolError(
                    f"保存自定义工具失败：{type(exc).__name__}: {exc}", field="path",
                    code="io_error") from None

    def update(self, name_or_slug: str, payload: Mapping[str, Any] | None = None,
               code: str | None = None) -> dict[str, Any]:
        """局部更新；工具名不可修改。校验失败不落盘，写盘失败会恢复旧 tool.py。"""
        if not isinstance(payload, Mapping) and payload is not None:
            raise CustomToolError("更新内容必须是 JSON 对象", field="payload", code="invalid_payload")
        data = dict(payload or {})
        with self._lock:
            slug = _slug_arg(name_or_slug)
            path = self._root_path() / slug
            if _is_link_like(path):
                raise CustomToolError(
                    f"自定义工具 {slug} 的目录不能是符号链接或联接",
                    field="path", code="invalid_tool")
            if not path.is_dir():
                raise CustomToolError(
                    f"未找到自定义工具：{slug}", field="name", code="not_found")
            current_manifest, current_code, errors = self._load_tool_files(
                slug, path, self._custom_tool_names())
            if errors or current_manifest is None or current_code is None:
                raise CustomToolError(
                    f"自定义工具 {slug} 当前校验失败，先修复 tool.json/tool.py 再更新：{_error_text(errors)}",
                    field=(errors[0]["field"] if errors else "tool.py"),
                    code="invalid_tool", errors=errors)
            if code is None:
                code = data.pop("code", None)
            else:
                data.pop("code", None)
            form = data.pop("form", None)
            form_items = data.pop("form_items", None)
            if form is None:
                form = form_items
            if "name" in data:
                requested = normalize_name_input(data.pop("name"))
                if requested != current_manifest["name"]:
                    raise CustomToolError(
                        "工具名不可修改；请新建工具后删除旧工具", field="name",
                        code="name_locked")
            if "slug" in data:
                requested = tool_name_for_slug(data.pop("slug"))
                if requested != current_manifest["name"]:
                    raise CustomToolError(
                        "工具名不可修改；请新建工具后删除旧工具", field="name",
                        code="name_locked")
            for key in ("version", "created_at", "updated_at"):
                data.pop(key, None)
            unknown = sorted(set(data) - MANIFEST_FIELDS)
            if unknown:
                raise CustomToolError(
                    f"不支持的更新字段：{', '.join(unknown)}", field=unknown[0],
                    code="invalid_payload")
            if "params" not in data and form is not None:
                data["params"] = form_to_params_schema(form)
                if "writes" not in data:
                    # 简单表单改参数后，旧写入声明里不存在的参数名自动剔除，
                    # 避免一处表单编辑被旧的 writes.params 卡住（快照开关保留）。
                    old_writes = current_manifest.get("writes") or {}
                    allowed = set((data["params"].get("properties") or {}).keys())
                    old_params = list(old_writes.get("params") or [])
                    kept = [name for name in old_params if name in allowed]
                    if kept != old_params:
                        data["writes"] = {"params": kept,
                                          "snapshot": bool(old_writes.get("snapshot"))}
            candidate = dict(current_manifest)
            candidate.update(data)
            candidate["name"] = current_manifest["name"]
            candidate["version"] = current_manifest["version"]
            candidate["updated_at"] = current_manifest["updated_at"]
            manifest_changed = candidate != current_manifest
            code_changed = code is not None and code != current_code
            if not manifest_changed and not code_changed:
                return self.load(current_manifest["name"])
            new_code = _validate_code(code) if code_changed else current_code
            new_manifest = dict(candidate)
            new_manifest["version"] = int(current_manifest["version"]) + 1
            new_manifest["updated_at"] = _now_iso()
            new_manifest["created_at"] = current_manifest["created_at"]
            normalized = validate_manifest(
                new_manifest, dir_slug=slug, reserved=_reserved_names(),
                known_names=self._custom_tool_names() | {new_manifest["name"]})
            existing = [record for record in self.scan()["tools"]
                        if record.get("name") != normalized["name"]]
            relation_errors = _candidate_relation_errors(
                existing + [public_record(normalized, path=str(path))],
                normalized["name"])
            if relation_errors:
                raise CustomToolError(
                    "工具关系校验失败：" + _error_text(relation_errors),
                    field=relation_errors[0]["field"], code="invalid_manifest",
                    errors=relation_errors)
            wrote_code = False
            try:
                if code_changed:
                    _atomic_write_text(path / "tool.py", new_code)
                    wrote_code = True
                _atomic_write_text(path / "tool.json", _manifest_text(normalized))
            except Exception as exc:  # noqa: BLE001 - 写盘失败要把旧脚本恢复回去
                if wrote_code:
                    try:
                        _atomic_write_text(path / "tool.py", current_code)
                    except Exception:  # noqa: BLE001 - 恢复失败时把原错误抛给调用方
                        pass
                if isinstance(exc, CustomToolError):
                    raise
                raise CustomToolError(
                    f"保存自定义工具失败：{type(exc).__name__}: {exc}", field="path",
                    code="io_error") from None
            return self.load(normalized["name"])

    def set_enabled(self, name_or_slug: str, enabled: bool) -> dict[str, Any]:
        if not isinstance(enabled, bool):
            raise CustomToolError("enabled 必须是 true/false", field="enabled", code="invalid_payload")
        return self.update(name_or_slug, {"enabled": enabled})

    def enable(self, name_or_slug: str) -> dict[str, Any]:
        return self.set_enabled(name_or_slug, True)

    def disable(self, name_or_slug: str) -> dict[str, Any]:
        return self.set_enabled(name_or_slug, False)

    def delete(self, name_or_slug: str) -> dict[str, Any]:
        """删除一个自定义工具目录（不动内置工具与数据根之外的内容）。"""
        slug = _slug_arg(name_or_slug)
        with self._lock:
            root = self._root_path()
            path = root / slug
            if _is_link_like(path):
                raise CustomToolError(
                    f"拒绝删除符号链接/联接：{slug}", field="path", code="invalid_tool")
            if not path.is_dir():
                raise CustomToolError(
                    f"未找到自定义工具：{slug}", field="name", code="not_found")
            try:
                if not inside(root.resolve(), path):
                    raise CustomToolError(
                        f"拒绝删除数据根之外的路径：{slug}", field="path", code="invalid_tool")
            except OSError as exc:
                raise CustomToolError(
                    f"无法校验删除路径：{exc}", field="path", code="io_error") from None
            trash = root / f".deleting-{slug}-{uuid.uuid4().hex[:8]}"
            try:
                os.rename(path, trash)
            except OSError as exc:
                raise CustomToolError(
                    f"删除失败：{type(exc).__name__}: {exc}", field="path", code="io_error") from None
            try:
                shutil.rmtree(trash)
            except OSError as exc:
                raise CustomToolError(
                    f"工具已移出列表，但清理目录失败：{exc}", field="path", code="io_error") from None
            return {"ok": True, "name": tool_name_for_slug(slug), "slug": slug, "deleted": True}


__all__ += [
    "CustomToolError", "SCHEMA_VERSION",
]
