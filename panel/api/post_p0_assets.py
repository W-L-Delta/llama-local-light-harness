# -*- coding: utf-8 -*-
"""P0 资产接口：自定义工具「我的工具」与组件下载/安装/回滚。

薄 HTTP 适配层：

- 自定义工具默认 ``CustomToolStore()``；创建/更新/启停/删除只读写数据目录，
  试运行调用 ``custom_tools_exec.trial_run``（沙箱执行面），本模块与面板进程都不执行工具代码；
  列表/详情不返回源码，只有详情端点显式 ``include_source`` 时才返回 tool.py 供编辑；
- 组件默认 ``ComponentManager()``；列表返回索引摘要 + 状态快照，安装/回滚/清理/卸载/固定/
  绑定都走内核方法。安装为同步调用：受内核下载时限与锁超时约束，请求线程会等待完成，
  响应里的 ``sync: true`` 明示这一点；
- 不自动启动 llama-server、不改模型卡权限/信任、不把自定义工具加入卡片工具面；
- 错误统一为 ``{"ok": false, "error", "code", ...}``（400/404/409/413；未知异常交回 app 统一收口）；
- 测试注入点：模块级 ``STORE_ROOT`` / ``COMPONENT_ROOT`` / ``COMPONENT_INDEX``。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core import components as component_kernel
from core import custom_tools_exec
from core.component_errors import ComponentError
from core.component_signature import describe_signature
from core.component_tasks import TASKS as COMPONENT_TASKS
from core.custom_tools import CustomToolStore
from core.custom_tools_io import _is_link_like
from core.custom_tools_schema import (
    MAX_CODE_BYTES,
    MAX_MANIFEST_BYTES,
    CustomToolError,
    normalize_name_input,
)
from core.paths import inside
from .post_p0_component_mcp import ROUTES as _COMPONENT_MCP_ROUTES

# 测试可注入：None = 内核默认位置 / 默认空索引。
STORE_ROOT: str | None = None
COMPONENT_ROOT: str | None = None
COMPONENT_INDEX: Any = None
COMPONENT_INDEX_ENV = "TLH_COMPONENTS_INDEX"
DEFAULT_COMPONENT_INDEX = Path(__file__).resolve().parents[1] / "components.index.json"
# 同步安装的显式时限：等待内核锁最多 30s，每个下载来源最多 60s（与内核默认一致，便于报告/调整）。
COMPONENT_DOWNLOAD_TIMEOUT = 60.0
COMPONENT_LOCK_TIMEOUT = 30.0

# 自定义工具错误码 -> HTTP 状态；未列出的校验类错误一律 400。
_TOOL_ERROR_STATUS = {
    "not_found": 404,
    "already_exists": 409,
    "name_locked": 409,
    "invalid_tool": 409,
    "tool_locked": 409,
    "lock_error": 500,
    "io_error": 500,
}

# 组件错误码 -> HTTP 状态；未列出的（规格/校验/下载/链接）一律 400。
_COMPONENT_NOT_FOUND = frozenset({
    "unknown_component", "unknown_version", "unknown_variant",
    "component_not_installed", "no_previous_version",
})
_COMPONENT_CONFLICT = frozenset({
    "component_busy", "component_pinned", "version_conflict",
    "rollback_failed", "state_corrupt", "state_schema_unsupported",
})
_SAFE_DETAIL_KEYS = (
    "component", "version", "variant", "platform", "arch",
    "expected", "actual", "size", "limit", "step",
)


def _dict(payload: Any) -> dict[str, Any]:
    return dict(payload) if isinstance(payload, Mapping) else {}


def _tool_store() -> CustomToolStore:
    if STORE_ROOT is not None:
        return CustomToolStore(root=STORE_ROOT)
    return CustomToolStore()


def _component_manager():
    index = COMPONENT_INDEX
    if index is None:
        env_index = os.environ.get(COMPONENT_INDEX_ENV, "")
        if env_index:
            index = env_index
    if index is None and DEFAULT_COMPONENT_INDEX.is_file():
        index = str(DEFAULT_COMPONENT_INDEX)
    kwargs: dict[str, Any] = {}
    kwargs["download_timeout"] = COMPONENT_DOWNLOAD_TIMEOUT
    kwargs["lock_timeout"] = COMPONENT_LOCK_TIMEOUT
    if index is not None:
        kwargs["index"] = index
    if COMPONENT_ROOT is not None:
        kwargs["root"] = COMPONENT_ROOT
    return component_kernel.ComponentManager(**kwargs)


def _tool_name(data: Mapping[str, Any]) -> str:
    return str(data.get("name") or data.get("slug") or "").strip()


def _open_tool_folder(target: Path) -> None:
    """打开已校验的工具目录（只由 open-folder 端点调用，目标必须已确认在数据根内）。"""
    if os.name == "nt":
        starter = getattr(os, "startfile", None)
        if starter is None:
            raise OSError("当前系统不支持打开文件夹")
        starter(str(target))
        return
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen([opener, str(target)], close_fds=True)


def _tool_public(record: Mapping[str, Any]) -> dict[str, Any]:
    """公开记录：去掉本机绝对路径与重复字段，状态/参数估算保留。"""
    out = dict(record)
    out.pop("path", None)
    out.pop("parameters", None)
    out["enabled"] = bool(out.get("enabled"))
    out["status"] = "ready" if out["enabled"] else "disabled"
    out["schema_stats"] = dict(out.get("schema_stats") or {})
    return out


def _tool_error(h, exc: CustomToolError, *, source_code: str | None = None):
    code = str(getattr(exc, "code", "") or "invalid")
    body: dict[str, Any] = {
        "ok": False,
        "error": str(exc),
        "code": code,
        "field": str(getattr(exc, "field", "") or ""),
        "errors": [dict(item) for item in (getattr(exc, "errors", None) or [])],
    }
    if source_code is not None:
        body["source_code"] = source_code
    return h._json(body, _TOOL_ERROR_STATUS.get(code, 400))


def _size_error(data: Mapping[str, Any]) -> str:
    code = data.get("code")
    if isinstance(code, str) and len(code.encode("utf-8")) > MAX_CODE_BYTES:
        return f"tool.py 过大（上限 {MAX_CODE_BYTES} 字节）"
    manifest = {key: value for key, value in data.items()
                if key not in ("code", "include_source")}
    try:
        size = len(json.dumps(manifest, ensure_ascii=False, default=str).encode("utf-8"))
    except (TypeError, ValueError):
        size = 0
    if size > MAX_MANIFEST_BYTES:
        return f"工具清单过大（上限 {MAX_MANIFEST_BYTES} 字节）"
    return ""


def _component_id(data: Mapping[str, Any]) -> str:
    return str(data.get("id") or data.get("component") or data.get("componentId") or "").strip()


def _opt_text(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _flag(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() not in ("", "0", "false", "no", "off")


def _component_error(h, exc: ComponentError):
    code = str(getattr(exc, "code", "") or "component_error")
    if code in _COMPONENT_NOT_FOUND:
        status = 404
    elif code in _COMPONENT_CONFLICT:
        status = 409
    elif code == "download_too_large":
        status = 413
    else:
        status = 400
    body: dict[str, Any] = {"ok": False, "error": str(exc), "code": code}
    raw = getattr(exc, "details", None)
    if isinstance(raw, Mapping):
        safe = {key: raw[key] for key in _SAFE_DETAIL_KEYS if key in raw}
        if safe:
            body["details"] = safe
    return h._json(body, status)


def _index_summary(manager) -> list[dict[str, Any]]:
    """索引摘要：只给 id/名称/版本/变体类型与大小，不带下载 URL 或哈希。"""
    index = getattr(manager, "index", None)
    if index is None:
        return []
    items: list[dict[str, Any]] = []
    for cid in index.ids():
        spec = index.component(cid)
        versions: list[dict[str, Any]] = []
        for name in sorted(spec.versions):
            version_spec = spec.versions[name]
            variants = [
                {
                    "name": variant.name,
                    "platform": variant.platform,
                    "arch": variant.arch,
                    "backend": variant.backend,
                    "homepage": variant.homepage,
                    "runtime": dict((variant.package or {}).get("runtime") or {}),
                    "restart": dict(variant.restart or {}),
                    "installType": variant.install_type,
                    "size": variant.size,
                    "signature": describe_signature(variant.signature),
                }
                for variant in sorted(version_spec.variants.values(), key=lambda item: item.name)
            ]
            versions.append({
                "version": name,
                "releasedAt": version_spec.released_at,
                "notes": version_spec.notes,
                "variants": variants,
            })
        items.append({
            "id": cid,
            "name": spec.name,
            "category": spec.category,
            "homepage": spec.homepage,
            "recommendedVersion": spec.recommended_version,
            "recommendedVariant": spec.recommended_variant,
            "versions": versions,
        })
    return items


# ---------------------------------------------------------------------------
# 自定义工具路由
# ---------------------------------------------------------------------------
def post_p0_tools_list(h, path, payload, A):
    del path, payload, A
    try:
        scan = _tool_store().scan()
    except CustomToolError as exc:
        return _tool_error(h, exc)
    tools = [_tool_public(record) for record in (scan.get("tools") or [])]
    return h._json({
        "ok": bool(scan.get("ok", True)),
        "root": str(scan.get("root") or ""),
        "exists": bool(scan.get("exists")),
        "tools": tools,
        "errors": list(scan.get("errors") or []),
        "counts": dict(scan.get("counts") or {}),
    })


def post_p0_tools_get(h, path, payload, A):
    del path, A
    data = _dict(payload)
    name = _tool_name(data)
    include_source = bool(data.get("include_source"))
    store = _tool_store()
    try:
        record = store.load(name)
    except CustomToolError as exc:
        source_code = None
        if include_source:
            try:
                source_code = store.read_source(name)
            except CustomToolError:
                source_code = None
        return _tool_error(h, exc, source_code=source_code)
    out = _tool_public(record)
    if include_source:
        try:
            out["source_code"] = store.read_source(record["name"])
        except CustomToolError as exc:
            return _tool_error(h, exc)
    return h._json({"ok": True, "tool": out})


def post_p0_tools_open_folder(h, path, payload, A):
    """打开一个自定义工具的数据目录；只接受工具名，不接收任意路径。

    先确认工具名能归一成 ``custom_<slug>`` 且该工具通过扫描校验，再在存储层数据根内
    解析目录并拒绝符号链接/联接；不会把数据根外路径交给文件管理器。
    """
    del path, A
    data = _dict(payload)
    try:
        name = normalize_name_input(_tool_name(data))
    except CustomToolError as exc:
        return _tool_error(h, exc)
    store = _tool_store()
    try:
        scan = store.scan()
    except CustomToolError as exc:
        return _tool_error(h, exc)
    slug = name[len("custom_"):]
    item = next((row for row in (scan.get("tools") or [])
                 if str(row.get("slug") or "") == slug), None)
    if item is None:
        broken = any(str(row.get("slug") or "") == slug
                     for row in (scan.get("errors") or []))
        if broken:
            return h._json({
                "ok": False, "code": "invalid_tool", "field": "name",
                "error": "工具目录存在但校验失败；先修复 tool.json / tool.py 再打开",
            }, 409)
        return h._json({
            "ok": False, "code": "not_found", "field": "name",
            "error": f"未找到自定义工具：{slug}",
        }, 404)
    root = Path(str(scan.get("root") or ""))
    target = root / slug
    try:
        if _is_link_like(root) or _is_link_like(target):
            raise CustomToolError("拒绝打开符号链接或联接目录", field="path", code="invalid_tool")
        target_real = target.resolve(strict=True)
        root_real = root.resolve(strict=True)
        if not inside(root_real, target_real) or target_real == root_real:
            raise CustomToolError("工具目录越出自定义工具数据根", field="path", code="invalid_tool")
        if not target_real.is_dir():
            raise CustomToolError(f"未找到自定义工具：{slug}", field="name", code="not_found")
    except CustomToolError as exc:
        return _tool_error(h, exc)
    except OSError as exc:
        return h._json({
            "ok": False, "code": "io_error", "field": "path",
            "error": f"无法校验工具目录：{exc}",
        }, 500)
    try:
        _open_tool_folder(target_real)
    except Exception as exc:  # noqa: BLE001 - 启动文件管理器失败要返回可读错误
        return h._json({
            "ok": False, "code": "open_failed", "field": "path",
            "error": f"打开工具文件夹失败：{exc}",
        }, 500)
    return h._json({"ok": True, "name": name, "slug": slug})


def post_p0_tools_create(h, path, payload, A):
    del path, A
    data = _dict(payload)
    too_large = _size_error(data)
    if too_large:
        return h._json({"ok": False, "error": too_large, "code": "payload_too_large"}, 413)
    try:
        record = _tool_store().create(data)
    except CustomToolError as exc:
        return _tool_error(h, exc)
    return h._json({"ok": True, "tool": _tool_public(record)}, 201)


def post_p0_tools_update(h, path, payload, A):
    del path, A
    data = _dict(payload)
    too_large = _size_error(data)
    if too_large:
        return h._json({"ok": False, "error": too_large, "code": "payload_too_large"}, 413)
    # 只把用于定位的那个字段当身份；另一个字段若也出现，交给存储层做改名冲突判定。
    if str(data.get("name") or "").strip():
        identity, name = "name", str(data.get("name")).strip()
    else:
        identity, name = "slug", str(data.get("slug") or "").strip()
    fields = {key: value for key, value in data.items()
              if key not in (identity, "include_source")}
    try:
        record = _tool_store().update(name, fields)
    except CustomToolError as exc:
        return _tool_error(h, exc)
    return h._json({"ok": True, "tool": _tool_public(record)})


def post_p0_tools_set_enabled(h, path, payload, A):
    del path, A
    data = _dict(payload)
    if "enabled" not in data:
        return h._error("需要 {name, enabled}", 400)
    try:
        record = _tool_store().set_enabled(_tool_name(data), data.get("enabled"))
    except CustomToolError as exc:
        return _tool_error(h, exc)
    return h._json({"ok": True, "tool": _tool_public(record)})


def post_p0_tools_delete(h, path, payload, A):
    del path, A
    data = _dict(payload)
    try:
        out = _tool_store().delete(_tool_name(data))
    except CustomToolError as exc:
        return _tool_error(h, exc)
    return h._json(out)


def _workspace_defaults(A) -> tuple[str, list[str]]:
    root = ""
    folders: list[str] = []
    try:
        sessions = A.load_sessions()
    except Exception:  # noqa: BLE001 - 没有会话索引时退回面板数据目录
        return root, folders
    if not isinstance(sessions, Mapping):
        return root, folders
    settings = sessions.get("settings")
    if isinstance(settings, Mapping):
        root = str(settings.get("rootWorkspace") or "").strip()
    for item in sessions.get("workspaces") or []:
        if isinstance(item, Mapping):
            folder = str(item.get("folder") or "").strip()
            if folder:
                folders.append(folder)
    return root, folders


def _trial_workspace(data: Mapping[str, Any], A) -> str:
    raw = str(data.get("workspace") or "").strip()
    if raw:
        return raw if os.path.isdir(raw) else ""
    root, folders = _workspace_defaults(A)
    candidates = [root, *folders, str(getattr(A, "DATA_DIR", "") or "")]
    for candidate in candidates:
        if candidate and os.path.isdir(candidate):
            return candidate
    return ""


def post_p0_tools_trial_run(h, path, payload, A):
    del path
    data = _dict(payload)
    name = _tool_name(data)
    if not name:
        return h._error("缺少工具名", 400)
    workspace = _trial_workspace(data, A)
    if not workspace:
        return h._error("没有可用的工作区：请提供存在的 workspace 目录", 400)
    args = data.get("args") if "args" in data else data.get("arguments", {})
    if args is None:
        args = {}
    try:
        result = custom_tools_exec.trial_run(name, args, workspace, store=_tool_store())
    except CustomToolError as exc:
        return _tool_error(h, exc)
    code = str(result.get("error_code") or "")
    if code in ("not_found", "invalid_name"):
        status = 404
    elif code == "invalid_args":
        status = 400
    else:
        status = 200
    return h._json(result, status)


# ---------------------------------------------------------------------------
# 组件路由
# ---------------------------------------------------------------------------
def post_p0_components_list(h, path, payload, A):
    del path, payload, A
    try:
        manager = _component_manager()
        snapshot = manager.snapshot()
        index = _index_summary(manager)
    except ComponentError as exc:
        return _component_error(h, exc)
    return h._json({
        "ok": True,
        "index": index,
        "snapshot": snapshot,
        "platform": getattr(manager, "_platform", ""),
        "arch": getattr(manager, "_arch", ""),
        "root": str(getattr(manager, "root", "") or ""),
        "installSync": True,
        "tasks": COMPONENT_TASKS.active(),
    })


def post_p0_components_install(h, path, payload, A):
    del path, A
    data = _dict(payload)
    try:
        manager = _component_manager()
        result = manager.install(_component_id(data), _opt_text(data.get("version")),
                                 _opt_text(data.get("variant")))
        return h._json({
            "ok": True,
            "result": result.as_dict(),
            "snapshot": manager.snapshot(result.component_id),
            "sync": True,
        })
    except ComponentError as exc:
        return _component_error(h, exc)


def post_p0_components_rollback(h, path, payload, A):
    del path, A
    data = _dict(payload)
    try:
        manager = _component_manager()
        result = manager.rollback(_component_id(data))
        return h._json({
            "ok": True,
            "result": result.as_dict(),
            "snapshot": manager.snapshot(result.component_id),
        })
    except ComponentError as exc:
        return _component_error(h, exc)


def post_p0_components_cleanup(h, path, payload, A):
    del path, A
    data = _dict(payload)
    cid = _component_id(data) or None
    try:
        manager = _component_manager()
        out = manager.cleanup(cid, prune_blobs=_flag(data.get("prune_blobs"), True))
        return h._json({
            "ok": bool(out.get("ok", True)),
            "result": out,
            "snapshot": manager.snapshot(cid),
        })
    except ComponentError as exc:
        return _component_error(h, exc)


def post_p0_components_uninstall(h, path, payload, A):
    del path, A
    data = _dict(payload)
    try:
        manager = _component_manager()
        out = manager.uninstall(_component_id(data), force=_flag(data.get("force"), False))
        return h._json({
            "ok": bool(out.get("ok", True)),
            "result": out,
            "snapshot": manager.snapshot(),
        })
    except ComponentError as exc:
        return _component_error(h, exc)


def post_p0_components_pin(h, path, payload, A):
    del path, A
    data = _dict(payload)
    try:
        manager = _component_manager()
        cid = _component_id(data)
        out = manager.set_pinned(cid, _flag(data.get("pinned"), True))
        return h._json({"ok": True, "result": out, "snapshot": manager.snapshot(cid)})
    except ComponentError as exc:
        return _component_error(h, exc)


def post_p0_components_link(h, path, payload, A):
    del path, A
    data = _dict(payload)
    try:
        manager = _component_manager()
        cid = _component_id(data)
        result = manager.link(
            cid,
            str(data.get("version") or "").strip(),
            str(data.get("variant") or "").strip(),
            str(data.get("path") or "").strip(),
            sha256=_opt_text(data.get("sha256")),
        )
        return h._json({
            "ok": True,
            "result": result.as_dict(),
            "snapshot": manager.snapshot(result.component_id),
        })
    except ComponentError as exc:
        return _component_error(h, exc)


ROUTES = {
    "/api/custom-tools/list": post_p0_tools_list,
    "/api/custom-tools/get": post_p0_tools_get,
    "/api/custom-tools/open-folder": post_p0_tools_open_folder,
    "/api/custom-tools/create": post_p0_tools_create,
    "/api/custom-tools/update": post_p0_tools_update,
    "/api/custom-tools/set-enabled": post_p0_tools_set_enabled,
    "/api/custom-tools/delete": post_p0_tools_delete,
    "/api/custom-tools/trial-run": post_p0_tools_trial_run,
    "/api/components/list": post_p0_components_list,
    "/api/components/install": post_p0_components_install,
    "/api/components/rollback": post_p0_components_rollback,
    "/api/components/cleanup": post_p0_components_cleanup,
    "/api/components/uninstall": post_p0_components_uninstall,
    "/api/components/pin": post_p0_components_pin,
    "/api/components/link": post_p0_components_link,
    **_COMPONENT_MCP_ROUTES,
}
