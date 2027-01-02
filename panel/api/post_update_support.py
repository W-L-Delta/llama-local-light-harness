# -*- coding: utf-8 -*-
"""TLH 自更新助手接口支持：状态汇总、索引读取、计划生成与外部助手启动。

薄 HTTP 适配层，复用 ``core.update_assistant`` 与 ``scripts/apply-tlh-update.py``：

- ``status`` 只读：本地版本（安装根 pyproject.toml）、组件索引 TLH 条目、暂存侧车、
  上次外部助手结果与日志；不联网、不写文件；
- ``check`` 默认只读本地索引；显式 network=true/环境变量时附带可选上游报告，
  资产与固定哈希仍只来自本地索引；``stage`` 才调用组件管理器下载并校验 SHA-256/大小/归档路径；
- ``prepare`` 生成并写出退出后执行计划（不执行）；``apply`` 需要 ``confirm=true``，
  由后台外部助手等待 TLH 面板进程退出后再备份、替换、健康检查与回滚/重启；
- 不接受调用方传入任意路径、命令或健康检查；安装根、组件根、索引、助手路径都用
  模块级配置或固定默认值，便于测试注入；
- 错误统一 ``{"ok": false, "error", "code", ...}``。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core import components as component_kernel
from core.component_errors import ComponentError
from core.component_signature import describe_signature
from core.component_locks import FileLock
from core.component_model import detect_platform, safe_relative_path
from core.update_assistant import UpdateAssistant, UpdateAssistantError

TLH_COMPONENT_ID = "tlh"
UPDATE_COMPONENT_ROOT: str | None = None
UPDATE_INSTALL_ROOT: str | None = None
UPDATE_INDEX: Any = None
UPDATE_INDEX_ENV = "TLH_COMPONENTS_INDEX"
DEFAULT_COMPONENT_INDEX = Path(__file__).resolve().parents[1] / "components.index.json"
UPDATE_FETCH: Any = None
UPDATE_HELPER: str | None = None
UPDATE_PYTHON: str | None = None
UPDATE_HEALTH_COMMAND: Any = None
UPDATE_RESTART_COMMAND: Any = None
UPDATE_LOCK_TIMEOUT = 2.0
UPDATE_APPLY_WAIT_TIMEOUT = 600.0
UPDATE_COMPONENT_DOWNLOAD_TIMEOUT = 300.0
UPDATE_COMPONENT_LOCK_TIMEOUT = 30.0
LOCAL_VERSION: str | None = None
DEFAULT_TLH_LAUNCHERS = {
    "win32": ("chat-app/tlh.exe",),
    "linux": ("scripts/open-tlh.sh",),
}
_LAUNCHED: list[Any] = []

_SAFE_ERROR_STATUS = {
    "component_not_installed": 404,
    "no_previous_version": 404,
    "unknown_component": 404,
    "unknown_version": 404,
    "unknown_variant": 404,
    "component_busy": 409,
    "component_pinned": 409,
    "version_conflict": 409,
    "rollback_failed": 409,
    "state_corrupt": 409,
    "state_schema_unsupported": 409,
    "download_too_large": 413,
    "tlh_not_in_index": 409,
    "not_an_update": 409,
    "version_not_available": 409,
    "variant_not_compatible": 409,
    "no_compatible_variant": 409,
    "local_version_unavailable": 409,
    "confirmation_required": 400,
    "update_busy": 409,
    "update_plan_invalid": 409,
    "helper_missing": 500,
    "helper_launch_failed": 500,
}

# 静态健康检查：只读安装根文件，校验版本号与关键 Python/静态入口；不启动服务、不写缓存。
_HEALTH_CODE = "\n".join([
    "import ast, pathlib, sys",
    "root = pathlib.Path(sys.argv[1])",
    "version = sys.argv[2]",
    "reasons = []",
    "try:",
    "    section = ''",
    "    found = ''",
    "    text = (root / 'pyproject.toml').read_text(encoding='utf-8')",
    "    for line in text.splitlines():",
    "        s = line.strip()",
    "        if s.startswith('[') and s.endswith(']'):",
    "            section = s[1:-1].strip()",
    "        elif section == 'project' and s.split('=', 1)[0].strip() == 'version':",
    "            raw = s.split('=', 1)[1].split('#', 1)[0].strip()",
    "            found = raw.strip('\"').strip(\"'\")",
    "    if found != version:",
    "        reasons.append('version=%s expected=%s' % (found or '?', version))",
    "except Exception as exc:",
    "    reasons.append('pyproject: %s' % exc)",
    "for rel in ('panel/app.py', 'panel/httpbase.py', 'panel/core/update_assistant.py'):",
    "    try:",
    "        ast.parse((root / rel).read_text(encoding='utf-8'))",
    "    except Exception as exc:",
    "        reasons.append('%s: %s' % (rel, exc))",
    "for rel in ('web/chat.html', 'panel/ui.html'):",
    "    if not (root / rel).is_file():",
    "        reasons.append('missing ' + rel)",
    "if reasons:",
    "    print('; '.join(reasons))",
    "    sys.exit(1)",
    "print('TLH ' + version + ' files ok')",
])


def _dict(payload: Any) -> dict[str, Any]:
    return dict(payload) if isinstance(payload, Mapping) else {}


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


def _fail(code: str, message: str) -> UpdateAssistantError:
    exc = UpdateAssistantError(message)
    exc.code = code
    return exc


def _component_error(h, exc: ComponentError, *, extra: Mapping[str, Any] | None = None):
    code = str(getattr(exc, "code", "") or "update_error")
    body: dict[str, Any] = {
        "ok": False, "component": TLH_COMPONENT_ID, "status": "error",
        "error": str(exc), "code": code,
    }
    if extra:
        body.update(extra)
    return h._json(body, _SAFE_ERROR_STATUS.get(code, 400))


def _install_root() -> Path:
    explicit = UPDATE_INSTALL_ROOT
    if explicit:
        return Path(explicit).resolve(strict=False)
    return Path(__file__).resolve().parents[2]


def _index_value() -> Any:
    if UPDATE_INDEX is not None:
        return UPDATE_INDEX
    env_index = os.environ.get(UPDATE_INDEX_ENV, "")
    if env_index:
        return env_index
    if DEFAULT_COMPONENT_INDEX.is_file():
        return str(DEFAULT_COMPONENT_INDEX)
    return None


def _local_version(install_root: Path) -> str:
    if LOCAL_VERSION:
        return str(LOCAL_VERSION).strip()
    try:
        text = (install_root / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        return ""
    section = ""
    for line in text.splitlines():
        text_line = line.strip()
        if text_line.startswith("[") and text_line.endswith("]"):
            section = text_line[1:-1].strip()
        elif section == "project" and text_line.split("=", 1)[0].strip() == "version":
            raw = text_line.split("=", 1)[1].split("#", 1)[0].strip()
            return raw.strip('"').strip("'")
    return ""


def _python_executable() -> Path:
    if UPDATE_PYTHON:
        return Path(UPDATE_PYTHON).resolve(strict=False)
    exe = Path(sys.executable)
    if os.name == "nt" and exe.name.lower() == "pythonw.exe":
        candidate = exe.with_name("python.exe")
        if candidate.is_file():
            return candidate
    return exe


def _health_command(install_root: Path, version: str) -> list[str]:
    if UPDATE_HEALTH_COMMAND is not None:
        return [str(item) for item in UPDATE_HEALTH_COMMAND]
    return [str(_python_executable()), "-c", _HEALTH_CODE,
            str(install_root), str(version)]


def _wait_pid() -> int:
    return int(os.getpid())


def _assistant() -> UpdateAssistant:
    install_root = _install_root()
    options: dict[str, Any] = {
        "download_timeout": UPDATE_COMPONENT_DOWNLOAD_TIMEOUT,
        "lock_timeout": UPDATE_COMPONENT_LOCK_TIMEOUT,
    }
    index = _index_value()
    if index is not None:
        options["index"] = index
    if UPDATE_COMPONENT_ROOT:
        options["root"] = UPDATE_COMPONENT_ROOT
    if UPDATE_FETCH is not None:
        options["fetch"] = UPDATE_FETCH
    local = _local_version(install_root)
    if local:
        options["tlh_version"] = local
    manager = component_kernel.ComponentManager(**options)
    return UpdateAssistant(manager=manager, component_id=TLH_COMPONENT_ID,
                           install_root=install_root)


def _index_spec(assistant: UpdateAssistant):
    index = assistant.manager.index
    try:
        return index.component(TLH_COMPONENT_ID)
    except ComponentError:
        return None


def _index_info(assistant: UpdateAssistant) -> dict[str, Any]:
    spec = _index_spec(assistant)
    if spec is None:
        return {"indexed": False, "id": TLH_COMPONENT_ID, "name": "",
                "recommendedVersion": "", "recommendedVariant": "", "versions": []}
    versions = []
    for name in sorted(spec.versions):
        version = spec.versions[name]
        variants = []
        for variant in sorted(version.variants):
            item = version.variants[variant]
            variants.append({
                "name": variant, "platform": item.platform, "arch": item.arch,
                "backend": item.backend, "installType": item.install_type,
                "size": item.size, "entry": item.entry, "url": item.url,
                "mirrors": list(item.mirrors),
                "signature": describe_signature(item.signature),
            })
        versions.append({"version": name, "releasedAt": version.released_at,
                         "notes": version.notes, "variants": variants})
    return {"indexed": True, "id": TLH_COMPONENT_ID, "name": spec.name,
            "recommendedVersion": spec.recommended_version,
            "recommendedVariant": spec.recommended_variant, "versions": versions}


def _read_last_result(components_root: Path) -> dict | None:
    folder = components_root / ".update-assistant" / "results"
    try:
        files = [path for path in folder.glob("*.json") if path.is_file()]
        files = sorted(files, key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        return None
    if not files:
        return None
    try:
        data = json.loads(files[0].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _log_info(components_root: Path, result: Mapping[str, Any] | None) -> dict[str, Any]:
    plan_id = str((result or {}).get("planId") or "")
    if not re.match(r"^[A-Za-z0-9_-]{1,64}$", plan_id):
        return {"path": None, "tail": ""}
    path = components_root / ".update-assistant" / "logs" / f"{plan_id}.log"
    if not path.is_file():
        return {"path": None, "tail": ""}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"path": str(path), "tail": ""}
    return {"path": str(path), "tail": text[-4000:]}


def _backup_info(result: Mapping[str, Any] | None,
                 record: Mapping[str, Any] | None) -> dict[str, Any]:
    out = {"dir": None, "journal": None, "rolledBack": False, "filesRestored": 0}
    if isinstance(record, Mapping):
        out["dir"] = record.get("backupDir")
        out["journal"] = record.get("journalPath")
    if isinstance(result, Mapping):
        rollback = result.get("rollback") if isinstance(result.get("rollback"), Mapping) else {}
        out["dir"] = result.get("backupDir") or out["dir"]
        out["journal"] = result.get("journal") or out["journal"]
        out["rolledBack"] = bool(rollback.get("restored")) or (
            bool(rollback.get("filesRestored")) and not rollback.get("errors"))
        try:
            out["filesRestored"] = int(rollback.get("filesRestored") or 0)
        except (TypeError, ValueError):
            out["filesRestored"] = 0
    return out


def _status_payload(assistant: UpdateAssistant) -> dict[str, Any]:
    components_root = assistant.root
    install_root = assistant.install_root
    local = _local_version(install_root)
    state = assistant.status()
    record = state.get("staged") if isinstance(state.get("staged"), Mapping) else None
    spec = _index_spec(assistant)
    warnings: list[str] = []
    check_data: dict[str, Any] | None = None
    if spec is None:
        warnings.append("组件索引中没有 TLH 条目；检查、暂存与准备计划不可用")
    elif not local:
        warnings.append("无法从安装根的 pyproject.toml 读取当前版本")
    else:
        try:
            check_data = assistant.check(local, network=False)
        except ComponentError as exc:
            warnings.append(str(exc))

    last_result = _read_last_result(components_root) if components_root else None
    if (record and record.get("stagedAt") and last_result
            and float(last_result.get("updatedAtEpoch") or 0)
            < float(record.get("stagedAt") or 0)):
        last_result = None
    record_status = str(record.get("status") or "") if isinstance(record, Mapping) else ""
    if record_status in ("staged", "applied", "rolled-back", "apply-failed"):
        status_name = record_status
    elif check_data and check_data.get("updateAvailable"):
        status_name = "update-available"
    elif check_data is not None:
        status_name = "up-to-date"
    elif spec is None:
        status_name = "index-missing"
    else:
        status_name = "idle"

    target_version = None
    variant = None
    upstream: list[dict[str, Any]] = []
    best = (check_data or {}).get("bestCompatible")
    if isinstance(best, Mapping):
        target_version = best.get("version")
        variant = best.get("recommendedVariant") or None
        links = best.get("links") if isinstance(best.get("links"), Mapping) else {}
        chosen = links.get(variant) if variant else None
        if isinstance(chosen, Mapping):
            upstream.append({"variant": variant, "url": str(chosen.get("url") or ""),
                             "mirrors": list(chosen.get("mirrors") or [])})
    if not target_version and isinstance(record, Mapping) and isinstance(
            record.get("staged"), Mapping):
        target_version = record["staged"].get("version")
        variant = record["staged"].get("variant")
    if not target_version and isinstance(state.get("active"), Mapping):
        target_version = state["active"].get("version")
        variant = state["active"].get("variant")

    error_text = ""
    if isinstance(last_result, Mapping) and not last_result.get("ok"):
        error_text = str(last_result.get("error") or "")
    if not error_text and isinstance(record, Mapping) and record.get("status") == "apply-failed":
        error_text = str(record.get("applyError") or "")
    restart_info = None
    if isinstance(last_result, Mapping):
        restart_info = last_result.get("restart")
    if restart_info is None and isinstance(record, Mapping):
        restart_info = record.get("restart")
    needs_manual = bool(isinstance(last_result, Mapping)
                        and last_result.get("needsManualStart"))
    if needs_manual:
        detail = ""
        if isinstance(restart_info, Mapping):
            detail = str(restart_info.get("error") or restart_info.get("message") or "")
        warnings.append(detail or "面板已更新但需要手动启动 TLH")

    health = state.get("health") if isinstance(state.get("health"), Mapping) else {}
    return {
        "ok": True,
        "component": TLH_COMPONENT_ID,
        "status": status_name,
        "currentVersion": local or None,
        "targetVersion": target_version,
        "variant": variant,
        "backup": _backup_info(last_result, record),
        "logs": _log_info(components_root, last_result),
        "error": error_text,
        "warnings": warnings,
        "needsManualStart": needs_manual,
        "restart": restart_info,
        "indexed": spec is not None,
        "index": _index_info(assistant),
        "updateAvailable": bool(check_data.get("updateAvailable")) if check_data else None,
        "upstreamLinks": upstream,
        "check": check_data,
        "state": {
            "installed": bool(state.get("installed")),
            "state": state.get("state"),
            "active": state.get("active"),
            "previous": state.get("previous"),
            "pinned": bool(state.get("pinned")),
            "verified": bool(state.get("verified")),
            "stagedMatchesActive": bool(state.get("stagedMatchesActive")),
            "health": health,
        },
        "lastResult": last_result,
    }


def _api_lock(assistant: UpdateAssistant) -> FileLock:
    if assistant.root is None:
        raise _fail("update_busy", "缺少组件根目录，无法取得更新锁")
    path = Path(assistant.root) / ".update-assistant" / "update.lock"
    return FileLock(path, timeout=UPDATE_LOCK_TIMEOUT)


def _helper_path(install_root: Path) -> Path:
    if UPDATE_HELPER:
        return Path(UPDATE_HELPER).resolve(strict=False)
    helper = (install_root / "scripts" / "apply-tlh-update.py").resolve(strict=False)
    if not helper.is_relative_to(install_root):
        raise _fail("helper_missing", "外部助手路径不在安装根内，拒绝启动")
    return helper


def _launch_helper(*, install_root: Path, helper: Path, python_exe: Path,
                   plan_path: Path, log_path: Path) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {
        "cwd": str(install_root), "shell": False,
        "stdin": subprocess.DEVNULL, "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    else:
        kwargs["start_new_session"] = True
    with open(log_path, "ab") as log_handle:
        kwargs["stdout"] = log_handle
        kwargs["stderr"] = subprocess.STDOUT
        proc = subprocess.Popen(
            [str(python_exe), str(helper), "--plan", str(plan_path),
             "--apply", "--json"], **kwargs)
    _LAUNCHED[:] = [item for item in _LAUNCHED if item.poll() is None]
    _LAUNCHED.append(proc)
    return int(proc.pid)


def _result_file(assistant: UpdateAssistant, plan_id: str) -> Path:
    return Path(assistant.root) / ".update-assistant" / "results" / f"{plan_id}.json"


def _log_file(assistant: UpdateAssistant, plan_id: str) -> Path:
    return Path(assistant.root) / ".update-assistant" / "logs" / f"{plan_id}.log"


def _staged_target(assistant: UpdateAssistant) -> tuple[str, str]:
    state = assistant.status()
    record = state.get("staged") if isinstance(state.get("staged"), Mapping) else None
    if not isinstance(record, Mapping) or record.get("status") != "staged":
        raise _fail("not_staged", "没有已暂存的 TLH 更新；请先显式暂存")
    staged = record.get("staged")
    if not isinstance(staged, Mapping):
        raise _fail("not_staged", "暂存记录缺少目标版本")
    return str(staged.get("version") or ""), str(staged.get("variant") or "")


def _plan_summary(plan: Mapping[str, Any], result: Mapping[str, Any],
                  launcher: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return {
        "planId": plan.get("planId"),
        "kind": plan.get("kind"),
        "fromVersion": plan.get("fromVersion"),
        "toVersion": plan.get("toVersion"),
        "variant": plan.get("variant"),
        "mode": plan.get("mode"),
        "installType": plan.get("installType"),
        "fileCount": len(plan.get("files") or []),
        "files": [item.get("relativePath") for item in plan.get("files") or []
                  if isinstance(item, Mapping)],
        "skipped": list(plan.get("skipped") or []),
        "backupDir": plan.get("backupDir"),
        "planPath": result.get("planPath"),
        "psScriptPath": result.get("psScriptPath"),
        "shScriptPath": result.get("shScriptPath"),
        "helperPath": result.get("helperPath"),
        "pythonExecutable": result.get("pythonExecutable"),
        "healthCheck": bool(plan.get("healthCheck")),
        "restartConfigured": bool(plan.get("restart")),
        "restart": (plan.get("restart") or {}).get("command"),
        "manualStartRequired": plan.get("restart") is None,
        "launcher": dict(launcher) if launcher else None,
        "waitForExit": plan.get("waitForExit"),
        "applied": False,
        "executed": False,
        "written": bool(result.get("written")),
        "instructions": list(result.get("instructions") or []),
    }


def _launcher_for(assistant: UpdateAssistant, version: str,
                  variant: str) -> dict[str, Any] | None:
    """选择安装根内已有的实际启动器：索引 restart.launchers 优先，未声明时用 TLH 默认路径。

    entry 仅在索引明确 entryIsLauncher=true 时才作为启动器；setup.ps1 这类安装/检查
    入口不会被当成可执行重启命令。找不到启动器返回 None，由计划显式标记需手动启动。
    """
    if UPDATE_RESTART_COMMAND is not None:
        value = UPDATE_RESTART_COMMAND
        if (isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple))
                or not value or not all(isinstance(item, str) and item for item in value)):
            raise _fail("update_plan_invalid", "UPDATE_RESTART_COMMAND 必须是非空 argv 列表")
        return {"command": list(value), "relativePath": "", "source": "config"}
    candidates: list[str] = []
    spec = None
    try:
        spec = assistant.manager.index.variant(TLH_COMPONENT_ID, version, variant)
    except ComponentError:
        spec = None
    restart_info = getattr(spec, "restart", None) if spec is not None else None
    if isinstance(restart_info, Mapping):
        if restart_info.get("entryIsLauncher") is True and getattr(spec, "entry", ""):
            candidates.append(str(spec.entry))
        for item in restart_info.get("launchers") or []:
            if isinstance(item, str) and item not in candidates:
                candidates.append(item)
    if not candidates and TLH_COMPONENT_ID == "tlh":
        platform = getattr(assistant.manager, "_platform", "") or detect_platform()[0]
        candidates.extend(DEFAULT_TLH_LAUNCHERS.get(str(platform), ()))
    for rel in candidates:
        normalized = safe_relative_path(rel)
        if normalized is None:
            continue
        raw = assistant.install_root.joinpath(*normalized.split("/"))
        if raw.is_symlink() or not raw.is_file():
            continue
        resolved = raw.resolve(strict=False)
        if resolved == assistant.install_root or not resolved.is_relative_to(
                assistant.install_root):
            continue
        if os.name != "nt" and not os.access(resolved, os.X_OK):
            continue
        return {"command": [str(resolved)], "relativePath": normalized,
                "source": "install_root"}
    return None


def _make_plan(assistant: UpdateAssistant, *, wait_pid: int | None = None) -> tuple[dict, dict]:
    version, variant = _staged_target(assistant)
    helper = _helper_path(assistant.install_root)
    if not helper.is_file():
        raise _fail("helper_missing", f"安装根缺少外部更新助手：{helper}")
    launcher = _launcher_for(assistant, version, variant)
    result = assistant.apply_after_exit(
        assistant.install_root,
        health_check=_health_command(assistant.install_root, version),
        write=True, helper_path=str(helper), python_executable=str(_python_executable()),
        wait_pid=wait_pid, wait_timeout=UPDATE_APPLY_WAIT_TIMEOUT,
        restart_command=(launcher["command"] if launcher else None),
        derive_restart=False)
    return result, _plan_summary(result.get("plan") or {}, result, launcher)
