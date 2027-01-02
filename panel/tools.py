"""本地模型的工具执行器（照 DSH 的权限分级做的简化版）。

权限分级（与模型适配档位无关）：
    off   关闭
    read  只读：list_dir / read_file / glob / search_text / system_info / get_time / web_* / todo_write
    write 工作区写入：+ write_file / edit_file / apply_patch / delete_file / move_file
    full  完全访问：+ run_command / run_python / http_request，且允许文件工具访问工作区外的路径
          （delete_file / move_file 例外：永远只允许工作区内）

所有写操作与命令执行在对话程序里都会先弹审批框，点了才真正执行。

网络能力已按职责拆到 panel/core/，本文件不再直接实现：
    core/search*.py   搜索：引擎池/熔断（search_engines）、解析与摘要（search_parse）、
                      打分排序与 web_search()（search）
    core/fetch.py     抓取：Edge 渲染、站点接口、Jina Reader、PDF、web_fetch()
    core/net.py       SSRF 护栏、URL 校验、opener、_http_get()
    core/htmltext.py  HTML → 纯文本 / 正文提取
    core/webconf.py   [web] 配置字典 WEB

本文件只做门面：再导出下面的公共表面，维护 HANDLERS 与 run() 的鉴权/分发/异常兜底。
工具实现按职责拆到：
    tools_catalog.py  工具 schema / 权限分级 / 目录与档位（TOOLS、BY_NAME、LEVELS 等）
    tools_common.py   公共辅助（_clip / _err / 门面延迟引用）
    tools_fs.py       工作区文件类工具（list_dir / read_file / glob / grep 隐藏兼容别名 / write_file /
                        apply_patch / edit_file / delete_file / move_file / view_image）
    tools_exec.py     命令 / 系统 / 网络类工具（run_command / run_python / system_info /
                      get_time / ask_user / http_request / web_search / web_fetch / todo_write
                      与 shell 辅助）

改这些模块时注意：跨模块调用一律写成 模块.名字()，测试的 mock.patch 打在符号的归属模块上；
工具实现通过 tools_common._facade() 动态读取本模块上可被替换的名字
（IS_WIN / SHELL_TIMEOUT / _powershell_candidates / _powershell_exe / _shell_argv /
_run_shell / _run_python / web_search / web_fetch），不要在实现模块顶部提前绑定，
否则“patch 门面但实现模块用原符号”会静默失效。
"""
from __future__ import annotations

import os  # noqa: F401  门面保留：测试用 mock.patch.object(tools.os.path, ...) 打补丁
import shutil  # noqa: F401  门面保留：测试用 mock.patch.object(tools.shutil, ...) 打补丁
import subprocess
import time

from core import background_jobs
from core import resource_runtime
from core import tool_envelope
from core.fetch import web_fetch
from core.platform import IS_WIN
from core.resource_governor import ResourceGovernorError
from core.search import clear_search_cache, engine_status, web_search  # noqa: F401
from core.webconf import WEB, set_web_config  # noqa: F401

from tools_catalog import (
    BY_NAME,
    CATALOG_VERSION,
    CREATE_NO_WINDOW,
    DESC_EN,
    LEVELS,
    MAX_GREP_HITS,
    MAX_OUTPUT,
    MAX_READ_BYTES,
    SHELL_HEAD,
    SHELL_TAIL,
    TOOL_KIND,
    TOOLS,
    _tool_available,
    canonical_tool_name,
    catalog,
    level_of,
    tier_catalog,
    tier_tool_names,
    tools_for,
)
from tools_common import _clip, _err, _facade  # noqa: F401
from tools_exec import (
    SHELL_TIMEOUT,
    _ANSI_RE,
    _powershell_candidates,
    _powershell_exe,
    _run_python,
    _run_shell,
    _shell_argv,
    _tidy_shell,
    _tool_ask_user,
    _tool_get_time,
    _tool_http_request,
    _tool_recall_context,
    _tool_run_command,
    _tool_run_python,
    _tool_system_info,
    _tool_todo_write,
    _tool_web_fetch,
    _tool_web_search,
)
from tools_download import _tool_download_file
from tools_extra2 import (
    _tool_archive,
    _tool_capture_desktop,
    _tool_capture_window,
    _tool_clipboard,
    _tool_copy_file,
    _tool_http_local,
    _tool_screenshot,
)
from tools_git import (
    _tool_git_branch,
    _tool_git_clone,
    _tool_git_commit,
    _tool_git_inspect,
)
from tools_office import (
    _tool_create_docx,
    _tool_create_pptx,
    _tool_create_xlsx,
    _tool_diff_document,
    _tool_edit_docx,
    _tool_edit_pptx,
    _tool_edit_xlsx,
    _tool_read_document,
)
from tools_pdf import _tool_export_pdf, _tool_pdf_pages
from tools_search import _tool_search_text
from tools_testrun import _tool_run_tests
from tools_checkpoint import _tool_list_checkpoints, _tool_undo
from tools_devread import _tool_diff_view, _tool_env_info, _tool_search_codebase
from tools_extras import _tool_notify, _tool_template, _tool_watch
from tools_schedule import _tool_schedule
from tools_fs import (
    _is_sandbox_tmp,
    _resolve,
    _resolve_inside,
    _tool_apply_patch,
    _tool_delete_file,
    _tool_edit_file,
    _tool_glob,
    _tool_grep,
    _tool_list_dir,
    _tool_move_file,
    _tool_read_file,
    _tool_view_image,
    _tool_write_file,
)


# 每个工具一个 handler：返回 str（成功输出，由 run() 统一 _clip）或 dict
# （_err(...) 错误；todo 返回 apply_action 的原始结构）。run() 只做鉴权与分发。
HANDLERS = {
    "list_dir": _tool_list_dir, "read_file": _tool_read_file, "glob": _tool_glob, "grep": _tool_grep,
    "write_file": _tool_write_file, "apply_patch": _tool_apply_patch, "todo_write": _tool_todo_write,
    "edit_file": _tool_edit_file, "delete_file": _tool_delete_file, "move_file": _tool_move_file,
    "web_search": _tool_web_search, "web_fetch": _tool_web_fetch,
    "run_command": _tool_run_command, "run_python": _tool_run_python,
    "run_in_background": background_jobs.tool_run_in_background,
    "read_output": background_jobs.tool_read_output,
    "stop_background": background_jobs.tool_stop_background,
    "list_jobs": background_jobs.tool_list_jobs,
    "run_command_bg": background_jobs.tool_run_command_bg,
    "view_image": _tool_view_image,
    "system_info": _tool_system_info, "get_time": _tool_get_time,
    "ask_user": _tool_ask_user, "http_request": _tool_http_request,
    "download_file": _tool_download_file, "run_tests": _tool_run_tests,
    "list_checkpoints": _tool_list_checkpoints, "undo": _tool_undo,
    "search_codebase": _tool_search_codebase, "diff_view": _tool_diff_view,
    "env_info": _tool_env_info, "watch": _tool_watch, "template": _tool_template,
    "notify": _tool_notify, "schedule": _tool_schedule,
    "recall_context": _tool_recall_context,
    "copy_file": _tool_copy_file, "archive": _tool_archive, "http_local": _tool_http_local,
    "screenshot": _tool_screenshot, "capture_window": _tool_capture_window,
    "capture_desktop": _tool_capture_desktop, "clipboard": _tool_clipboard,
    "git_inspect": _tool_git_inspect, "git_commit": _tool_git_commit,
    "git_branch": _tool_git_branch, "git_clone": _tool_git_clone,
    "search_text": _tool_search_text,
    "read_document": _tool_read_document, "create_docx": _tool_create_docx,
    "create_xlsx": _tool_create_xlsx, "create_pptx": _tool_create_pptx,
    "edit_docx": _tool_edit_docx, "edit_xlsx": _tool_edit_xlsx,
    "edit_pptx": _tool_edit_pptx, "diff_document": _tool_diff_document,
    "export_pdf": _tool_export_pdf, "pdf_pages": _tool_pdf_pages,
}


def run(name: str, args: dict, level: str, workspace: str, web_ok: bool | None = None, *,
        should_stop=None) -> dict:
    """执行一个工具。

    分发：HANDLERS[name] 负责具体工具，本函数只做未知工具/权限检查、异常兜底与结果包装。
    ``web_ok`` 仅为旧调用签名保留，联网开关已移除（是否可用只看档位/权限）。
    ``should_stop`` 是可选取消回调（agent 执行面传入）：只透传给 run_command /
    run_python，用于轮询中止并终止子进程；旧调用方/其它工具不受影响。
    """
    requested = str(name or "")
    meta_name = canonical_tool_name(requested)
    meta = BY_NAME.get(meta_name)
    if meta is None and name == "run_command_bg":
        meta = {"level": "full", "approval": False}   # 内部：后台任务线程交给沙箱 worker
    if not meta:
        args_map = args if isinstance(args, dict) else {}
        return _finalize_result(
            _err(name, f"未知工具：{name}", "可用工具见系统提示词里的 tools 列表"),
            requested, meta_name, args_map, workspace, None, 0, "other")
    if level_of(meta["level"]) > level_of(level):
        args_map = args if isinstance(args, dict) else {}
        return _finalize_result(
            _err(name, f"权限不足：{name} 需要 {meta['level']} 级别，当前 {level}",
                 f"请操作者把控制台的工具权限调到「{meta['level']}」或更高；只读需求用 list_dir/read_file/search_text 就够"),
            requested, meta_name, args_map, workspace, None, 0,
            TOOL_KIND.get(meta_name, "other"))

    args = args or {}
    args_map = args if isinstance(args, dict) else {}
    t0 = time.time()
    kind = TOOL_KIND.get(meta_name, "other")
    before = tool_envelope.capture(meta_name, args_map, workspace)
    # 旧名 grep / search_codebase 只做兼容别名：权限仍按 search_text 判定，隐藏 handler
    # 保留旧指纹（例如 grep 的 5 秒硬超时与逐行输出），新目录不会把它们下发给模型。
    handler = HANDLERS.get(requested) or HANDLERS.get(meta_name)
    try:
        if handler is None:
            return _finalize_result(_err(name, f"未实现：{name}"), requested, meta_name,
                                    args_map, workspace, before, _elapsed_ms(t0), kind)
        with resource_runtime.tool_gate(requested, args=args_map, workspace=workspace,
                                        level=level):
            if callable(should_stop) and name in ("run_command", "run_python", "run_tests", "watch"):
                result = handler(args, workspace, level, web_ok, should_stop=should_stop)
            else:
                result = handler(args, workspace, level, web_ok)
        if isinstance(result, dict):
            # 保持旧 dict 身份与字段（todo/后台/看图），就地补 changed/effect_hash/meta。
            return _finalize_result(result, requested, meta_name, args_map, workspace,
                                    before, _elapsed_ms(t0), kind)
        out = {"ok": True, "tool": requested, "output": _clip(result),
               "elapsed": round(time.time() - t0, 2)}
        return _finalize_result(out, requested, meta_name, args_map, workspace, before,
                                _elapsed_ms(t0), kind, truncated=len(result) > MAX_OUTPUT)
    except ResourceGovernorError as exc:
        return _finalize_result(
            _err(name, f"资源准入未通过，工具未执行：{exc}",
                 "稍后重试；若持续失败，请在控制台查看资源治理状态"),
            requested, meta_name, args_map, workspace, before, _elapsed_ms(t0), kind)
    except PermissionError as exc:
        return _finalize_result(
            _err(name, str(exc), "路径越界：工作区外的路径需要 full 权限，或改用工作区内的相对路径"),
            requested, meta_name, args_map, workspace, before, _elapsed_ms(t0), kind)
    except subprocess.TimeoutExpired:
        return _finalize_result(
            _err(name, f"命令超时（{SHELL_TIMEOUT} 秒）", "把命令拆小；递归/管道类命令容易超时"),
            requested, meta_name, args_map, workspace, before, _elapsed_ms(t0), kind)
    except Exception as exc:  # noqa: BLE001
        return _finalize_result(
            _err(name, f"{type(exc).__name__}: {exc}", "看看参数类型对不对；不确定就先 list_dir/read_file 探一下"),
            requested, meta_name, args_map, workspace, before, _elapsed_ms(t0), kind)


def _elapsed_ms(t0: float) -> int:
    return max(0, int(round((time.time() - t0) * 1000)))


def _finalize_result(result, requested, meta_name, args, workspace, before, elapsed_ms, kind,
                     *, truncated=False):
    return tool_envelope.finalize(
        result, name=requested, meta_name=meta_name, args=args, workspace=workspace,
        before=before, elapsed_ms=elapsed_ms, kind=kind, truncated=truncated)
