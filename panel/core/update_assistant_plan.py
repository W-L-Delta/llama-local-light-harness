# -*- coding: utf-8 -*-
"""TLH 自更新计划：计划 JSON 形状、路径校验与外部启动脚本文本生成。

本模块不启动任何进程、不替换文件；供 ``UpdateAssistant`` 生成计划和
``scripts/apply-tlh-update.py`` 校验/应用计划复用。

安全边界：
- 计划里的源文件必须在组件版本目录内，目标文件必须在安装根内；
- 受保护路径（panel/data、模型、日志、备份、配置、组件根等）一律拒绝；
- 健康检查/重启命令只接受 argv 列表，由助手以 shell=False 执行；
- 生成脚本只做 PowerShell/Bash 单引号转义，不把路径内容当命令。
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shlex
from pathlib import Path
from typing import Any, Mapping

from .component_errors import ComponentError
from .component_model import (
    DOWNLOAD_TYPES, detect_platform, safe_relative_path, validate_component_id,
    validate_variant, validate_version,
)

PLAN_KIND = "tlh-update-plan"
PLAN_SCHEMA_VERSION = 1
SUPPORTED_INSTALL_TYPES = frozenset(set(DOWNLOAD_TYPES) | {"link-only"})
DEFAULT_HEALTH_TIMEOUT = 30.0
MAX_HEALTH_TIMEOUT = 3600.0
DEFAULT_WAIT_TIMEOUT = 600.0
MAX_WAIT_TIMEOUT = 3600.0

PROTECTED_TOP = frozenset({"models", "logs", "backups", "data", "components"})
PROTECTED_SEGMENTS = frozenset({
    "__pycache__", ".git", ".ruff_cache", ".pytest_cache", "node_modules", ".venv",
})
PROTECTED_NAMES = frozenset({"llama.conf.ini", "llama.conf.local.ini"})
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_PLAN_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class UpdateAssistantError(ComponentError, ValueError):
    """更新助手错误基类；同时是 ValueError，便于调用方按参数错误处理。"""

    code = "update_assistant_error"


class UpdatePlanError(UpdateAssistantError):
    code = "update_plan_invalid"


# ---- 公共小工具 ----
def sha256_file(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk_size)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def protected_relative_reason(relative_path: str) -> str:
    """返回受保护原因；空串表示允许进入外部更新计划。"""
    rel = str(relative_path or "").replace("\\", "/").strip("/")
    if not rel:
        return "空路径"
    parts = [part for part in rel.split("/") if part]
    lower = [part.lower() for part in parts]
    if not lower:
        return "空路径"
    if lower[0] in PROTECTED_TOP:
        return "受保护的运行时目录"
    if any(part in PROTECTED_SEGMENTS for part in lower):
        return "忽略的缓存/版本库目录"
    if lower[0] == "panel" and "data" in lower[1:]:
        return "panel/data 运行数据"
    if lower[0] == "panel" and len(lower) > 1 and lower[1] == "backups":
        return "panel/backups 备份"
    if lower[0] == "chat-app" and len(lower) > 1 and lower[1] == "lib":
        return "随安装包分发的第三方库"
    name = lower[-1]
    if name in PROTECTED_NAMES:
        return "配置文件"
    if fnmatch.fnmatch(name, "*.log") or fnmatch.fnmatch(name, "*.log.*"):
        return "日志文件"
    return ""


def component_record(component_state: Any, version: str, variant: str) -> Mapping | None:
    """从组件状态快照里取出 (version, variant) 的安装记录；缺失返回 None。"""
    if not isinstance(component_state, Mapping):
        return None
    installed = component_state.get("installed")
    if not isinstance(installed, Mapping):
        return None
    bucket = installed.get(version)
    if not isinstance(bucket, Mapping):
        return None
    record = bucket.get(variant)
    return record if isinstance(record, Mapping) else None


def plan_json_text(plan: Mapping[str, Any]) -> str:
    return json.dumps(plan, ensure_ascii=False, indent=2)


# ---- 字段校验 ----
def _require_text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise UpdatePlanError(f"{where} 必须是非空字符串")
    return value


def _path_text(value: Any, where: str) -> str:
    text = _require_text(value, where)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise UpdatePlanError(f"{where} 含控制字符，拒绝：{text!r}")
    return text


def _clean_path(value: Any, where: str) -> Path:
    path = Path(_path_text(value, where))
    if not path.is_absolute():
        raise UpdatePlanError(f"{where} 必须是绝对路径：{str(path)!r}")
    try:
        return path.resolve(strict=False)
    except OSError as exc:
        raise UpdatePlanError(f"{where} 无法解析：{exc}") from exc


def _previous_ref(value: Any, where: str) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise UpdatePlanError(f"{where} 必须是对象或 null")
    try:
        version = validate_version(value.get("version"))
        variant = validate_variant(value.get("variant"))
    except ComponentError as exc:
        raise UpdatePlanError(f"{where} 不合法：{exc}") from exc
    return {"version": version, "variant": variant}


def _argv(value: Any, where: str) -> list[str]:
    if not isinstance(value, (list, tuple)) or not value:
        raise UpdatePlanError(f"{where} 必须是非空 argv 列表（不接受命令字符串）")
    out: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item:
            raise UpdatePlanError(f"{where}[{index}] 必须是非空字符串")
        if "\x00" in item:
            raise UpdatePlanError(f"{where}[{index}] 含 NUL 字符")
        out.append(item)
    return out


# ---- 计划校验（生成与外部助手共用） ----
def validate_plan(plan: Mapping[str, Any], *, check_sources: bool = True,
                  check_active: bool = True) -> dict[str, Any]:
    """校验计划并返回归一化信息；任何路径逃逸/状态不符都抛 UpdatePlanError。"""
    if not isinstance(plan, Mapping):
        raise UpdatePlanError("计划必须是 JSON 对象")
    if plan.get("kind") != PLAN_KIND:
        raise UpdatePlanError(f"计划 kind 不是 {PLAN_KIND!r}")
    if plan.get("schemaVersion") != PLAN_SCHEMA_VERSION:
        raise UpdatePlanError(f"不支持的计划 schemaVersion：{plan.get('schemaVersion')!r}")
    if plan.get("requiresFullExit") is not True:
        raise UpdatePlanError("计划必须声明 requiresFullExit=true（退出后执行）")
    plan_id = plan.get("planId", "")
    if plan_id and (not isinstance(plan_id, str) or not _PLAN_ID.match(plan_id)):
        raise UpdatePlanError("planId 不合法")
    try:
        component = validate_component_id(plan.get("component"))
        to_version = validate_version(plan.get("toVersion"))
        variant = validate_variant(plan.get("variant"))
        from_raw = plan.get("fromVersion")
        from_version = None if from_raw in (None, "") else validate_version(from_raw)
    except ComponentError as exc:
        raise UpdatePlanError(f"计划组件/版本/变体不合法：{exc}") from exc
    install_type = plan.get("installType")
    if install_type not in SUPPORTED_INSTALL_TYPES:
        raise UpdatePlanError(f"计划 installType 不支持：{install_type!r}")
    mode = plan.get("mode")
    if mode not in ("files", "state-only"):
        raise UpdatePlanError(f"计划 mode 不支持：{mode!r}")
    if install_type == "link-only" and mode != "state-only":
        raise UpdatePlanError("link-only 计划必须是 state-only 模式")
    if install_type != "link-only" and mode != "files":
        raise UpdatePlanError("归档类计划必须是 files 模式")
    platform = plan.get("platform")
    if platform not in ("win32", "linux", "darwin"):
        raise UpdatePlanError(f"计划 platform 不支持：{platform!r}")
    host_platform = detect_platform()[0]
    if platform != host_platform:
        raise UpdatePlanError(
            f"计划 platform={platform} 与当前平台 {host_platform} 不一致，拒绝执行")

    install_root = _clean_path(plan.get("installRoot"), "installRoot")
    if not install_root.is_dir():
        raise UpdatePlanError(f"安装根不存在或不是目录：{install_root}")
    if not (install_root / "panel").is_dir():
        raise UpdatePlanError(f"目标不是 TLH 安装根（缺少 panel 目录）：{install_root}")
    components_root = _clean_path(plan.get("componentsRoot"), "componentsRoot")
    if not components_root.is_dir():
        raise UpdatePlanError(f"组件根不存在或不是目录：{components_root}")
    if install_root == components_root or install_root.is_relative_to(components_root):
        raise UpdatePlanError("安装根不能与组件根相同或位于组件根内")
    staged_path = _clean_path(plan.get("stagedPath"), "stagedPath")

    backup_base = (components_root / ".update-assistant" / "backups").resolve(strict=False)
    backup_dir = _clean_path(plan.get("backupDir"), "backupDir")
    if backup_dir == backup_base or not backup_dir.is_relative_to(backup_base):
        raise UpdatePlanError(f"备份目录必须位于 {backup_base} 之下：{backup_dir}")
    state = plan.get("state")
    if not isinstance(state, Mapping):
        raise UpdatePlanError("计划缺少 state 对象")
    state_path = _clean_path(state.get("statePath"), "state.statePath")
    expected_state_path = (components_root / "state.json").resolve(strict=False)
    if state_path != expected_state_path:
        raise UpdatePlanError("state.statePath 与组件根下的 state.json 不一致")
    previous_planned = _previous_ref(state.get("previous"), "state.previous")
    if previous_planned is not None and from_version != previous_planned["version"]:
        raise UpdatePlanError("计划 fromVersion 与 state.previous 不一致，计划已过期")
    if previous_planned is None and from_version is not None:
        raise UpdatePlanError("计划声明了 fromVersion，但 state.previous 为空")
    rollback_component = state.get("rollbackComponent")
    if not isinstance(rollback_component, bool):
        raise UpdatePlanError("state.rollbackComponent 必须是布尔值")

    record = None
    versions_dir = (components_root / component / "versions").resolve(strict=False)
    if check_active:
        try:
            raw_state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise UpdatePlanError(f"无法读取组件状态 {state_path}：{exc}") from exc
        if not isinstance(raw_state, Mapping) or raw_state.get("schemaVersion") != 1:
            raise UpdatePlanError("组件状态文件形状不受支持（需要 schemaVersion=1）")
        components = raw_state.get("components")
        comp = components.get(component) if isinstance(components, Mapping) else None
        if not isinstance(comp, Mapping):
            raise UpdatePlanError(f"组件状态里没有 {component}")
        active = comp.get("active")
        expected_active = {"version": to_version, "variant": variant}
        if active != expected_active:
            raise UpdatePlanError(
                f"组件 {component} 的 active 不是计划目标 {to_version}/{variant}"
                "（可能已回滚/切换）；拒绝执行，请重新暂存并生成计划")
        if comp.get("previous") != previous_planned:
            raise UpdatePlanError("组件 previous 与计划不一致，计划已过期，拒绝执行")
        record = component_record(comp, to_version, variant)
        if record is None:
            raise UpdatePlanError(f"组件状态缺少 {to_version}/{variant} 的安装记录")
        if record.get("installType") != install_type:
            raise UpdatePlanError("计划 installType 与组件状态记录不一致")
        planned_sha = plan.get("stagedSha256")
        if planned_sha is not None and record.get("sha256") != planned_sha:
            raise UpdatePlanError("计划 stagedSha256 与组件状态记录不一致")
        if install_type == "link-only":
            link_raw = record.get("linkPath")
            link_path = _clean_path(link_raw, "state.linkPath") if link_raw else None
            if link_path is None or link_path != staged_path:
                raise UpdatePlanError("link-only 的 active 绑定路径与计划暂存路径不一致")
    if install_type != "link-only":
        expected_staged = (versions_dir / to_version / variant).resolve(strict=False)
        if staged_path != expected_staged:
            raise UpdatePlanError("active/暂存路径不在组件版本目录内，拒绝执行")

    files_raw = plan.get("files")
    if not isinstance(files_raw, list):
        raise UpdatePlanError("计划 files 必须是列表")
    if mode == "state-only" and files_raw:
        raise UpdatePlanError("state-only 模式的计划不能包含待替换文件")
    if mode == "files" and not files_raw:
        raise UpdatePlanError("files 模式的计划必须至少包含一个待替换文件")
    entries: list[dict[str, Any]] = []
    seen_rel: set[str] = set()
    target_keys: set[str] = set()
    for index, item in enumerate(files_raw):
        where = f"files[{index}]"
        if not isinstance(item, Mapping):
            raise UpdatePlanError(f"{where} 必须是对象")
        rel_raw = _require_text(item.get("relativePath"), f"{where}.relativePath")
        rel = safe_relative_path(rel_raw)
        if rel is None or rel != rel_raw:
            raise UpdatePlanError(f"{where}.relativePath 不安全：{rel_raw!r}")
        reason = protected_relative_reason(rel)
        if reason:
            raise UpdatePlanError(f"{where} 指向受保护路径（{reason}）：{rel}")
        raw_source = Path(_path_text(item.get("source"), f"{where}.source"))
        raw_target = Path(_path_text(item.get("target"), f"{where}.target"))
        if raw_source.is_symlink():
            raise UpdatePlanError(f"{where}.source 是符号链接，拒绝：{rel}")
        if raw_target.is_symlink():
            raise UpdatePlanError(f"{where}.target 是符号链接，拒绝：{rel}")
        source = _clean_path(item.get("source"), f"{where}.source")
        target = _clean_path(item.get("target"), f"{where}.target")
        parts = rel.split("/")
        expected_source = staged_path.joinpath(*parts).resolve(strict=False)
        expected_target = install_root.joinpath(*parts).resolve(strict=False)
        if source != expected_source:
            raise UpdatePlanError(f"{where}.source 不是暂存目录内的对应文件：{rel}")
        if target != expected_target:
            raise UpdatePlanError(f"{where}.target 不是安装根内的对应文件：{rel}")
        if not source.is_relative_to(staged_path) or source == staged_path:
            raise UpdatePlanError(f"{where}.source 逃逸出暂存目录：{rel}")
        if not target.is_relative_to(install_root) or target == install_root:
            raise UpdatePlanError(f"{where}.target 逃逸出安装根：{rel}")
        if target.is_relative_to(components_root) or target.is_relative_to(backup_base):
            raise UpdatePlanError(f"{where}.target 落在组件目录/备份目录内：{rel}")
        sha = item.get("sha256")
        if not isinstance(sha, str) or not _HEX64.match(sha):
            raise UpdatePlanError(f"{where}.sha256 不是 64 位十六进制")
        size = item.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise UpdatePlanError(f"{where}.size 必须是非负整数")
        if check_sources:
            if not source.is_file():
                raise UpdatePlanError(f"{where} 源文件不存在或不是普通文件：{rel}")
            try:
                actual = sha256_file(source)
                actual_size = source.stat().st_size
            except OSError as exc:
                raise UpdatePlanError(f"{where} 无法读取源文件：{exc}") from exc
            if actual != sha:
                raise UpdatePlanError(f"{where} 源文件 SHA-256 与计划不一致：{rel}")
            if actual_size != size:
                raise UpdatePlanError(f"{where} 源文件大小与计划不一致：{rel}")
        if target.exists() or target.is_symlink():
            if target.is_symlink() or not target.is_file():
                raise UpdatePlanError(f"{where}.target 已存在但不是普通文件：{rel}")
        if rel in seen_rel:
            raise UpdatePlanError(f"计划包含重复相对路径：{rel}")
        seen_rel.add(rel)
        key = os.path.normcase(str(target))
        if key in target_keys:
            raise UpdatePlanError(f"计划包含重复目标：{target}")
        target_keys.add(key)
        entries.append({
            "relativePath": rel, "source": source, "target": target,
            "sha256": sha, "size": size,
        })
    for entry in entries:
        parent = entry["target"].parent
        while parent != install_root and parent.is_relative_to(install_root):
            if os.path.normcase(str(parent)) in target_keys:
                raise UpdatePlanError(f"目标文件与另一个目标目录冲突：{parent}")
            if parent == parent.parent:
                break
            parent = parent.parent
    if check_active and record is not None and mode == "files":
        declared = record.get("files") or []
        if not isinstance(declared, list) or not all(isinstance(x, str) for x in declared):
            raise UpdatePlanError("组件状态 files 字段不合法")
        for rel in declared:
            normalized = safe_relative_path(rel)
            if normalized is None:
                raise UpdatePlanError(f"组件状态登记的文件路径不安全：{rel!r}")
            if normalized not in seen_rel:
                raise UpdatePlanError(f"计划缺少组件状态登记的文件：{normalized}")

    health_raw = plan.get("healthCheck")
    health: dict[str, Any] | None = None
    if health_raw is not None:
        if not isinstance(health_raw, Mapping):
            raise UpdatePlanError("healthCheck 必须是对象或 null")
        command = _argv(health_raw.get("command"), "healthCheck.command")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in command[0]):
            raise UpdatePlanError("healthCheck.command[0] 含控制字符")
        if not Path(command[0]).is_absolute():
            raise UpdatePlanError("healthCheck.command[0] 必须是绝对路径")
        cwd_raw = health_raw.get("cwd")
        health_cwd = (install_root if cwd_raw in (None, "")
                      else _clean_path(cwd_raw, "healthCheck.cwd"))
        if health_cwd != install_root:
            raise UpdatePlanError("healthCheck.cwd 必须是安装根")
        timeout_raw = health_raw.get("timeoutSeconds", DEFAULT_HEALTH_TIMEOUT)
        if (isinstance(timeout_raw, bool) or not isinstance(timeout_raw, (int, float))
                or not (0 < float(timeout_raw) <= MAX_HEALTH_TIMEOUT)):
            raise UpdatePlanError("healthCheck.timeoutSeconds 必须是 0..3600 之间的数字")
        health = {
            "command": command, "cwd": install_root, "timeoutSeconds": float(timeout_raw),
        }
    restart_raw = plan.get("restart")
    restart: dict[str, Any] | None = None
    if restart_raw is not None:
        if not isinstance(restart_raw, Mapping):
            raise UpdatePlanError("restart 必须是对象或 null")
        command = _argv(restart_raw.get("command"), "restart.command")
        exe = _clean_path(command[0], "restart.command[0]")
        if exe == install_root or not exe.is_relative_to(install_root):
            raise UpdatePlanError(f"重启命令不在安装根内，拒绝执行：{command[0]!r}")
        cwd_raw = restart_raw.get("cwd")
        restart_cwd = (install_root if cwd_raw in (None, "")
                       else _clean_path(cwd_raw, "restart.cwd"))
        if restart_cwd != install_root:
            raise UpdatePlanError("restart.cwd 必须是安装根")
        suffix = Path(command[0]).suffix.lower()
        if suffix in (".ps1", ".py", ".pyw", ".js") or (
                platform == "win32" and suffix in (".sh", ".bat", ".cmd")):
            raise UpdatePlanError(
                f"重启命令不是可直接执行的文件（{suffix or '无扩展名'}）：{command[0]!r}")
        restart = {"command": [str(exe)] + command[1:], "cwd": install_root}
    wait_raw = plan.get("waitForExit")
    wait: dict[str, Any] | None = None
    if wait_raw is not None:
        if not isinstance(wait_raw, Mapping):
            raise UpdatePlanError("waitForExit 必须是对象或 null")
        pid = wait_raw.get("pid")
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise UpdatePlanError("waitForExit.pid 必须是正整数")
        timeout_raw = wait_raw.get("timeoutSeconds", DEFAULT_WAIT_TIMEOUT)
        if (isinstance(timeout_raw, bool) or not isinstance(timeout_raw, (int, float))
                or not (0 < float(timeout_raw) <= MAX_WAIT_TIMEOUT)):
            raise UpdatePlanError("waitForExit.timeoutSeconds 必须是 0..3600 之间的数字")
        wait = {"pid": int(pid), "timeoutSeconds": float(timeout_raw)}
    return {
        "plan": dict(plan),
        "component": component,
        "planId": plan_id,
        "fromVersion": from_version,
        "toVersion": to_version,
        "variant": variant,
        "installType": install_type,
        "mode": mode,
        "platform": platform,
        "installRoot": install_root,
        "componentsRoot": components_root,
        "stagedPath": staged_path,
        "backupDir": backup_dir,
        "statePath": state_path,
        "previous": previous_planned,
        "files": entries,
        "healthCheck": health,
        "restart": restart,
        "waitForExit": wait,
        "rollbackComponent": rollback_component,
    }


# ---- 外部启动脚本文本（只转义路径，不拼接命令） ----
def _script_arg(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise UpdatePlanError(f"{where} 必须是非空字符串")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise UpdatePlanError(f"{where} 含控制字符，不能写入启动脚本")
    return value


def _powershell_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def render_powershell_script(*, python_executable: str, helper_path: str,
                             plan_path: str | None = None) -> str:
    """生成 PowerShell 启动脚本文本：只把路径作为单引号字符串传给 Python 助手。"""
    python_text = _powershell_quote(_script_arg(python_executable, "python_executable"))
    helper_text = _powershell_quote(_script_arg(helper_path, "helper_path"))
    lines: list[str] = []
    if plan_path is None:
        lines.append("param([Parameter(Mandatory = $true)][string]$PlanPath)")
    lines.extend([
        "# TLH external update launcher. Exit TLH first, then run this script.",
        "# The Python helper validates the plan, backs up files, runs the health check and rolls back on failure.",
        "$ErrorActionPreference = 'Stop'",
    ])
    if plan_path is None:
        plan_expr = "$PlanPath"
    else:
        plan_expr = _powershell_quote(_script_arg(plan_path, "plan_path"))
    lines.extend([
        f"& {python_text} {helper_text} --plan {plan_expr} --apply",
        "exit $LASTEXITCODE",
        "",
    ])
    return "\n".join(lines)


def render_bash_script(*, python_executable: str, helper_path: str,
                       plan_path: str | None = None) -> str:
    """生成 Bash 启动脚本文本：路径经 shlex.quote， argv 不经过 shell 拼接。"""
    python_text = shlex.quote(_script_arg(python_executable, "python_executable"))
    helper_text = shlex.quote(_script_arg(helper_path, "helper_path"))
    lines = [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        "# TLH external update launcher. Exit TLH first, then run this script.",
        "# The Python helper validates the plan, backs up files, runs the health check and rolls back on failure.",
    ]
    if plan_path is None:
        lines.extend([
            'plan="${1:?pass the plan JSON path as the first argument}"',
            f'exec {python_text} {helper_text} --plan "$plan" --apply',
            "",
        ])
    else:
        plan_text = shlex.quote(_script_arg(plan_path, "plan_path"))
        lines.extend([
            f"exec {python_text} {helper_text} --plan {plan_text} --apply",
            "",
        ])
    return "\n".join(lines)


__all__ = [
    "DEFAULT_HEALTH_TIMEOUT", "DEFAULT_WAIT_TIMEOUT", "MAX_HEALTH_TIMEOUT",
    "MAX_WAIT_TIMEOUT", "PLAN_KIND", "PLAN_SCHEMA_VERSION",
    "PROTECTED_NAMES", "PROTECTED_SEGMENTS", "PROTECTED_TOP", "SUPPORTED_INSTALL_TYPES",
    "UpdateAssistantError", "UpdatePlanError", "component_record", "plan_json_text",
    "protected_relative_reason", "render_bash_script", "render_powershell_script",
    "sha256_file", "validate_plan",
]
