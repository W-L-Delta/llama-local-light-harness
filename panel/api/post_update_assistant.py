# -*- coding: utf-8 -*-
"""TLH 自更新助手 HTTP 路由：状态/检查/暂存/准备计划/显式应用。

具体路径校验、索引读取与外部助手启动在 post_update_support.py；本文件只做参数收口与响应。
"""
from __future__ import annotations

import os
from pathlib import Path

from . import post_update_support as S
from .post_update_support import (
    TLH_COMPONENT_ID, _api_lock, _assistant, _component_error, _dict, _fail, _flag,
    _helper_path, _index_spec, _local_version, _log_file, _make_plan, _opt_text,
    _python_executable, _result_file, _status_payload,
)
from core.component_errors import ComponentError
from core.update_assistant_upstream import NETWORK_ENV as UPDATE_NETWORK_ENV


def _network_requested(data):
    """显式 network 字段优先；未提供时读取环境变量；默认关闭。"""
    if "network" in data:
        return _flag(data.get("network"), False)
    return _flag(os.environ.get(UPDATE_NETWORK_ENV), False)


# ---- 路由 ----
def post_update_status(h, path, payload, A):
    del path, payload, A
    try:
        assistant = _assistant()
        return h._json(_status_payload(assistant))
    except ComponentError as exc:
        return _component_error(h, exc)


def post_update_check(h, path, payload, A):
    del path, A
    data = _dict(payload)
    network = _network_requested(data)
    try:
        assistant = _assistant()
        local = _local_version(assistant.install_root)
        if _index_spec(assistant) is None:
            raise _fail("tlh_not_in_index", "组件索引中没有 TLH 条目；请先更新组件索引再检查")
        if not local:
            raise _fail("local_version_unavailable",
                        "无法从安装根的 pyproject.toml 读取当前版本")
        base = _status_payload(assistant)
        check_data = (assistant.check(local, network=True) if network
                      else (base.get("check") or assistant.check(local, network=False)))
        out = dict(base)
        out.update({
            "ok": True,
            "networkUsed": bool(check_data.get("networkUsed")),
            "latest": check_data.get("latest"),
            "bestCompatible": check_data.get("bestCompatible"),
            "candidates": check_data.get("candidates", []),
            "ignoredTags": check_data.get("ignoredTags", []),
            "platform": check_data.get("platform"),
            "arch": check_data.get("arch"),
            "recommendedVersion": check_data.get("recommendedVersion"),
            "recommendedVariant": check_data.get("recommendedVariant"),
            "upstream": check_data.get("upstream"),
        })
        return h._json(out)
    except ComponentError as exc:
        return _component_error(h, exc)


def resolve_stage_target(assistant, version, variant):
    """校验并选出可暂存的 (version, variant)；没有可用更新时返回 (None, None)。"""
    if _index_spec(assistant) is None:
        raise _fail("tlh_not_in_index", "组件索引中没有 TLH 条目；无法暂存更新")
    local = _local_version(assistant.install_root)
    if not local:
        raise _fail("local_version_unavailable",
                    "无法从安装根的 pyproject.toml 读取当前版本")
    check_data = assistant.check(local, network=False)
    candidates = check_data.get("candidates") or []
    if version is None:
        if variant:
            candidate = next((item for item in candidates
                              if variant in (item.get("compatibleVariants") or [])),
                             None)
        else:
            candidate = check_data.get("bestCompatible")
        if not candidate:
            return None, None
        version = str(candidate.get("version") or "")
        if not variant:
            variant = str(candidate.get("recommendedVariant") or "") or None
        if not variant:
            raise _fail("no_compatible_variant", "目标版本没有兼容当前平台的变体")
        return version, variant
    candidate = next((item for item in candidates
                      if item.get("version") == version), None)
    if candidate is None:
        raise _fail("version_not_available",
                    "索引里没有比当前版本更新且存在的该版本：" + version)
    if variant is not None:
        if variant not in (candidate.get("compatibleVariants") or []):
            raise _fail("variant_not_compatible",
                        "变体不兼容当前平台或含 postInstall/container 限制：" + variant)
        return version, variant
    variant = str(candidate.get("recommendedVariant") or "") or None
    if not variant:
        compatible = candidate.get("compatibleVariants") or []
        variant = compatible[0] if compatible else None
    if not variant:
        raise _fail("no_compatible_variant", "目标版本没有兼容当前平台的变体")
    return version, variant


def post_update_stage(h, path, payload, A):
    del path, A
    data = _dict(payload)
    version = _opt_text(data.get("version"))
    variant = _opt_text(data.get("variant"))
    try:
        assistant = _assistant()
        if _index_spec(assistant) is None:
            raise _fail("tlh_not_in_index", "组件索引中没有 TLH 条目；无法暂存更新")
        with _api_lock(assistant):
            version, variant = resolve_stage_target(assistant, version, variant)
            if not version:
                out = _status_payload(assistant)
                out.update({"staged": False, "message": "没有可暂存的更新"})
                return h._json(out)
            staged = assistant.stage(version, variant)
        out = _status_payload(assistant)
        out.update({
            "ok": True,
            "status": "staged",
            "staged": True,
            "alreadyActive": bool(staged.get("alreadyActive")),
            "switched": bool(staged.get("switched")),
            "verified": bool(staged.get("verified")),
            "stagedPath": staged.get("stagedPath"),
            "entry": staged.get("entry"),
            "healthPending": bool(staged.get("healthPending")),
            "message": f"已暂存 {version}/{variant}；尚未替换当前安装",
        })
        return h._json(out)
    except ComponentError as exc:
        return _component_error(h, exc)


def post_update_prepare(h, path, payload, A):
    del path, payload, A
    try:
        assistant = _assistant()
        if _index_spec(assistant) is None:
            raise _fail("tlh_not_in_index", "组件索引中没有 TLH 条目；无法准备更新计划")
        with _api_lock(assistant):
            _result, summary = _make_plan(assistant, wait_pid=None)
        out = _status_payload(assistant)
        out.update({
            "ok": True,
            "status": "planned",
            "applied": False,
            "executed": False,
            "plan": summary,
            "planId": summary.get("planId"),
            "planPath": summary.get("planPath"),
            "backupDir": summary.get("backupDir"),
            "manualStartRequired": summary.get("manualStartRequired"),
            "launcher": summary.get("launcher"),
            "logs": {"path": None, "tail": ""},
            "error": "",
            "lastResult": None,
        })
        out["planId"] = summary.get("planId")
        return h._json(out)
    except ComponentError as exc:
        return _component_error(h, exc)


def post_update_apply(h, path, payload, A):
    del path, A
    data = _dict(payload)
    if not _flag(data.get("confirm"), False):
        body = {
            "ok": False, "component": TLH_COMPONENT_ID, "status": "error",
            "code": "confirmation_required",
            "error": "应用更新需要显式确认 confirm=true；不会自动进入替换流程",
        }
        return h._json(body, 400)
    try:
        assistant = _assistant()
        if _index_spec(assistant) is None:
            raise _fail("tlh_not_in_index", "组件索引中没有 TLH 条目；无法应用更新")
        with _api_lock(assistant):
            _result, summary = _make_plan(assistant, wait_pid=S._wait_pid())
            plan_id = str(summary.get("planId") or "")
            log_path = _log_file(assistant, plan_id)
            helper = _helper_path(assistant.install_root)
            python_exe = _python_executable()
            try:
                pid = S._launch_helper(
                    install_root=assistant.install_root, helper=helper,
                    python_exe=python_exe, plan_path=Path(str(summary["planPath"])),
                    log_path=log_path)
            except OSError as exc:
                raise _fail("helper_launch_failed",
                            f"无法启动外部更新助手：{type(exc).__name__}: {exc}") from exc
        out = _status_payload(assistant)
        out.update({
            "ok": True,
            "status": "apply-pending",
            "started": True,
            "pid": pid,
            "planId": plan_id,
            "planPath": summary.get("planPath"),
            "logPath": str(log_path),
            "resultPath": str(_result_file(assistant, plan_id)),
            "backupDir": summary.get("backupDir"),
            "backup": {"dir": summary.get("backupDir"), "journal": None,
                       "rolledBack": False, "filesRestored": 0},
            "logs": {"path": str(log_path), "tail": ""},
            "error": "",
            "lastResult": None,
            "fromVersion": summary.get("fromVersion"),
            "toVersion": summary.get("toVersion"),
            "targetVersion": summary.get("toVersion"),
            "variant": summary.get("variant"),
            "waitForExit": summary.get("waitForExit"),
            "requiresExit": True,
            "restartConfigured": summary.get("restartConfigured"),
            "needsManualStart": summary.get("manualStartRequired"),
            "launcher": summary.get("launcher"),
            "message": ("外部助手已启动并等待 TLH 完全退出；退出后会自动校验、备份、"
                        "替换、健康检查并在成功时重启" if not summary.get(
                            "manualStartRequired") else
                        "外部助手已启动并等待 TLH 完全退出；退出后会自动校验、备份、"
                        "替换与健康检查；未找到可用启动器，成功后需手动启动 TLH"),
            "instructions": [
                "先保存正在进行的工作，然后完全退出 TLH（外壳与面板进程）。",
                "外部助手在 TLH 退出后重新校验计划与源文件哈希，再备份并替换目标文件。",
                "健康检查失败或替换失败会自动恢复备份并回滚组件状态；"
                + ("成功后启动重启命令。" if not summary.get("manualStartRequired")
                   else "成功后面板已更新，需手动启动 TLH。"),
                "重新打开后在本卡片查看结果、备份目录与日志。",
            ],
        })
        return h._json(out)
    except ComponentError as exc:
        return _component_error(h, exc)


ROUTES = {
    "/api/components/update/status": post_update_status,
    "/api/components/update/check": post_update_check,
    "/api/components/update/stage": post_update_stage,
    "/api/components/update/prepare": post_update_prepare,
    "/api/components/update/apply": post_update_apply,
}
