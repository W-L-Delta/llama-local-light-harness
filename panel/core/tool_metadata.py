# -*- coding: utf-8 -*-
"""内置工具的运行时元数据（P1 #13/#15 审计后的统一声明层）。

本模块只做纯数据：不读取配置、不执行工具、不改变目录里既有的
level / approval / parallel / kind / tags / exclusive_group / overlaps 语义。
调用方通过 ``tools_catalog.catalog()`` 拿到扁平字段，或直接调用
``metadata_for(name)``。

字段：
- ``timeout_ms``：单次调用的建议硬上限（毫秒），依据实现里已有的超时常量；
  等待操作者的 ask_user 按提问票据 TTL=300 秒声明。
- ``output_limit``：结果进入上下文前的字符上限（不含截断说明）。普通工具对齐
  tools.MAX_OUTPUT=12000；read_output 用 6000 字符分块加头部，声明 6500；
  search_text 用 SEARCH_OUTPUT_LIMIT=9000；recall_context 用 MAX_LIMIT=8000。
- ``dependencies``：外部程序/库标识数组；无固定依赖为空数组。标识约定：
  shell / python / git / PIL / Edge/Chromium / clipboard-command。
- ``dependency_probes``：该工具能探测的外部依赖标识数组（当前只有 env_info 非空；
  这些是可选项/探测项，不是 env_info 自身的硬依赖）。env_info 自身只依赖标准库。
- ``vision_gate``：是否依赖当前模型实例的原生视觉门槛（仅 view_image）。
- ``snapshot``：写操作是否接入自动快照、可用 undo 恢复；对应
  core.checkpoints.SNAPSHOT_TARGETS 与 OVERWRITE_SNAPSHOT_TOOLS。
- ``mutating``：调用是否可能改变工作区/宿主/持久会话状态（只读工具为 False）；
  仅用于结果信封的 changed 推断，不参与授权。
"""
from __future__ import annotations

import os
from collections.abc import Mapping

DEFAULT_TIMEOUT_MS = 30000
DEFAULT_OUTPUT_LIMIT = 12000


def _m(timeout_ms, output_limit=DEFAULT_OUTPUT_LIMIT, deps=(), vision=False,
       snapshot=False, mutating=False, probes=()):
    return {
        "timeout_ms": int(timeout_ms),
        "output_limit": int(output_limit),
        "dependencies": tuple(deps),
        "dependency_probes": tuple(probes),
        "vision_gate": bool(vision),
        "snapshot": bool(snapshot),
        "mutating": bool(mutating),
    }


# env_info 固定能探测的依赖项（与 core.tool_deps 的清单一致，只查存在性/版本，不安装）。
_ENV_INFO_PROBES = (
    "python", "node", "npm", "git", "pwsh", "powershell", "pip", "uv", "docker",
    "cargo", "go", "make",
    "Chrome", "Edge", "Firefox",
    "pandoc", "libreoffice", "soffice", "pdftoppm", "pdftotext",
    "docx", "openpyxl", "pptx", "PIL",
    "desktop-session", "screenshot", "capture_window", "capture_desktop",
    "clipboard", "export_pdf",
    "read_document", "create_docx", "create_xlsx", "create_pptx", "edit_docx",
    "edit_xlsx", "edit_pptx", "diff_document", "pdf_pages", "view_image",
)


# 每个内置工具一条；timeout/output 与 snapshot/mutating 的依据见模块 docstring。
_TABLE = {
    "list_dir": _m(15000),
    "read_file": _m(15000),
    "glob": _m(15000),
    "write_file": _m(15000, snapshot=True, mutating=True),
    "apply_patch": _m(15000, snapshot=True, mutating=True),
    "todo_write": _m(5000, mutating=True),
    "edit_file": _m(15000, snapshot=True, mutating=True),
    "delete_file": _m(15000, snapshot=True, mutating=True),
    "web_search": _m(90000),
    "web_fetch": _m(120000),
    "run_command": _m(65000, deps=("shell",), mutating=True),
    "run_in_background": _m(15000, deps=("shell",), mutating=True),
    "read_output": _m(35000, output_limit=6500),
    "stop_background": _m(15000, mutating=True),
    "list_jobs": _m(5000),
    "view_image": _m(15000, vision=True),
    "move_file": _m(15000, snapshot=True, mutating=True),
    "run_python": _m(65000, deps=("python",), mutating=True),
    "system_info": _m(15000),
    "get_time": _m(1000),
    "ask_user": _m(300000),
    "http_request": _m(60000, mutating=True),
    "download_file": _m(610000, snapshot=True, mutating=True),
    "list_checkpoints": _m(5000),
    "undo": _m(30000, mutating=True),
    "run_tests": _m(610000, mutating=True),
    "diff_view": _m(15000),
    "env_info": _m(45000, probes=_ENV_INFO_PROBES),
    "watch": _m(35000),
    "template": _m(30000, mutating=True),
    "notify": _m(5000),
    "schedule": _m(10000, mutating=True),
    "copy_file": _m(60000, snapshot=True, mutating=True),
    "archive": _m(120000, snapshot=True, mutating=True),
    "http_local": _m(35000, mutating=True),
    "screenshot": _m(65000, deps=("PIL", "Edge/Chromium"), snapshot=True, mutating=True),
    "capture_window": _m(30000, deps=("PIL",), snapshot=True, mutating=True),
    "capture_desktop": _m(30000, deps=("PIL",), snapshot=True, mutating=True),
    "clipboard": _m(10000, deps=("clipboard-command",), mutating=True),
    "git_inspect": _m(35000, deps=("git",)),
    "git_commit": _m(125000, deps=("git",), mutating=True),
    "git_branch": _m(65000, deps=("git",), mutating=True),
    "git_clone": _m(185000, deps=("git",), mutating=True),
    "search_text": _m(15000, output_limit=9000),
    "read_document": _m(30000),
    "create_docx": _m(60000, snapshot=True, mutating=True),
    "create_xlsx": _m(60000, snapshot=True, mutating=True),
    "create_pptx": _m(60000, snapshot=True, mutating=True),
    "edit_docx": _m(60000, snapshot=True, mutating=True),
    "edit_xlsx": _m(60000, snapshot=True, mutating=True),
    "edit_pptx": _m(60000, snapshot=True, mutating=True),
    "export_pdf": _m(185000, deps=("Edge/Chromium",), snapshot=True, mutating=True),
    "pdf_pages": _m(60000, snapshot=True, mutating=True),
    "diff_document": _m(30000),
    "recall_context": _m(5000, output_limit=8000),
}

_DEFAULT = _m(DEFAULT_TIMEOUT_MS, DEFAULT_OUTPUT_LIMIT)

# 写文件类工具：参数键 -> 执行前后要对比的目标路径（用于 changed/effect_hash）。
_EFFECT_KEYS = {
    "write_file": ("path",),
    "apply_patch": ("path",),
    "edit_file": ("path",),
    "delete_file": ("path",),
    "move_file": ("path", "destination"),
    "copy_file": ("destination", "dest", "dest_path"),
    "download_file": ("dest_path",),
    "archive": ("path", "archive", "destination", "dest", "to"),
    "template": ("dest",),
    "screenshot": ("output", "dest_path", "destination", "out"),
    "capture_window": ("output", "dest_path", "destination", "out"),
    "capture_desktop": ("output", "dest_path", "destination", "out"),
    "create_docx": ("path",),
    "create_xlsx": ("path",),
    "create_pptx": ("path",),
    "edit_docx": ("output", "path"),
    "edit_xlsx": ("output", "path"),
    "edit_pptx": ("output", "path"),
    "export_pdf": ("path", "output", "source", "input"),
    "pdf_pages": ("path", "source", "output", "path_out", "output_dir"),
    "git_clone": ("dest", "path"),
}
_OUTPUT_KEYS = ("output", "dest_path", "destination", "out")
_OUTPUT_DIR_KEYS = ("destination", "dest", "to")

# 带 action 的工具：这些 action 只读，不改变状态（默认 action 见 _ACTION_DEFAULTS）。
_READ_ONLY_ACTIONS = {
    "archive": ("list",),
    "template": ("list",),
    "todo_write": ("list",),
    "clipboard": ("read", "get"),
    "schedule": ("list",),
    "git_branch": ("list",),
}
_ACTION_DEFAULTS = {
    "archive": "list",
    "template": "list",
    "todo_write": "list",
    "clipboard": "read",
    "git_branch": "list",
}


def _copy(record):
    return {
        "timeout_ms": int(record["timeout_ms"]),
        "output_limit": int(record["output_limit"]),
        "dependencies": list(record["dependencies"]),
        "dependency_probes": list(record["dependency_probes"]),
        "vision_gate": bool(record["vision_gate"]),
        "snapshot": bool(record["snapshot"]),
        "mutating": bool(record["mutating"]),
    }


def metadata_for(name):
    """返回工具元数据副本；未知名字给保守默认值（不参与授权）。"""
    record = _TABLE.get(str(name or "").strip())
    return _copy(record if record is not None else _DEFAULT)


def catalog_fields(name):
    """给 tools_catalog.catalog() 直接 ** 展开的扁平字段。"""
    return metadata_for(name)


def _text_arg(args, key):
    value = args.get(key)
    return value.strip() if isinstance(value, str) else ""


def mutates_call(name, args):
    """本次调用是否可能改变状态；只读 action / GET / HEAD 判定为 False。"""
    tool = str(name or "").strip()
    if tool.startswith("custom_") or tool.startswith("mcp__"):
        # 动态来源是任意代码/外部进程，不能按只读处理；无法观察时由调用方保留未知。
        return True
    a = args if isinstance(args, Mapping) else {}
    actions = _READ_ONLY_ACTIONS.get(tool)
    if actions is not None:
        action = str(a.get("action") or _ACTION_DEFAULTS.get(tool, "")).strip().lower()
        return action not in actions
    if tool in ("http_request", "http_local"):
        method = str(a.get("method") or "GET").strip().upper()
        return method not in ("GET", "HEAD")
    return bool(metadata_for(tool)["mutating"])


def default_changed(name, args):
    """结果未自报时的默认：只读调用 False；可能改变状态的返回 None（不猜 True）。"""
    return None if mutates_call(name, args) else False


def effect_paths(name, args):
    """返回本次调用要观察的 (标签, 原始路径) 列表；没有文件目标返回空列表。"""
    tool = str(name or "").strip()
    a = args if isinstance(args, Mapping) else {}
    out = []
    for key in _EFFECT_KEYS.get(tool, ()):
        raw = _text_arg(a, key)
        if raw:
            out.append((key, raw))
    if tool in ("screenshot", "capture_window", "capture_desktop"):
        if not any(_text_arg(a, key) for key in _OUTPUT_KEYS):
            # 输出留空时由 handler 写到工作区 screenshots/ 下自动命名。
            out.append(("output:default", "screenshots"))
    elif tool == "archive":
        action = str(a.get("action") or "list").strip().lower()
        if action == "extract" and not any(_text_arg(a, key) for key in _OUTPUT_DIR_KEYS):
            out.append(("destination:default", "."))
    elif tool == "pdf_pages":
        action = str(a.get("action") or "").strip().lower()
        if action == "split" and not _text_arg(a, "output_dir"):
            raw = _text_arg(a, "path") or _text_arg(a, "source")
            if raw:
                out.append(("output_dir:default", os.path.dirname(raw) or "."))
    return out


__all__ = ["DEFAULT_TIMEOUT_MS", "DEFAULT_OUTPUT_LIMIT", "metadata_for", "catalog_fields",
           "mutates_call", "default_changed", "effect_paths"]
