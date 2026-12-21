# -*- coding: utf-8 -*-
"""本地工具的静态目录：schema、权限分级、中英文描述与 level/catalog 查询。

是工具名称/分类/参数的唯一来源；``tools.py`` 只保留执行器与分发。本模块不执行工具。
"""
from __future__ import annotations

import os

from core.platform import IS_WIN
from core.webconf import WEB

LEVELS = {"off": 0, "read": 1, "write": 2, "full": 3}
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0   # POSIX 下传非 0 会 ValueError

MAX_OUTPUT = 12000
MAX_READ_BYTES = 400_000
MAX_GREP_HITS = 200
SHELL_HEAD, SHELL_TAIL = 80, 40     # shell 输出只留头 80 行 + 尾 40 行（中间省略）

# 工具分类的唯一来源（审计 S1/Q3）：`/api/tools` 的 catalog 直接下发 kind，
# 前端不再自己维护一份映射（两份映射漂移过：approval 与 tools-policy 各改一半）。
TOOL_KIND = {
    "list": "read", "read": "read", "glob": "read", "grep": "read",
    "write": "write", "edit": "write", "delete": "delete",
    "web_search": "web", "web_fetch": "web",
    "shell": "exec",
    "apply_patch": "write",
    "todo": "read",
}

# name, required level, approval, description, JSON schema
TOOLS = [
    {
        "name": "list",
        "level": "read",
        "approval": False,
        "desc": "列出目录里的文件和子目录（相对工作区）",
        "params": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "相对工作区的目录，默认 ."}},
        },
    },
    {
        "name": "read",
        "level": "read",
        "approval": False,
        "desc": "读取文本文件内容，可按行范围截取",
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "相对工作区的文件路径"},
                "offset": {"type": "integer", "description": "起始行，从 1 开始"},
                "limit": {"type": "integer", "description": "最多返回多少行，默认 400"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "glob",
        "level": "read",
        "approval": False,
        "desc": "按通配符查找文件，例如 **/*.py",
        "params": {
            "type": "object",
            "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}},
            "required": ["pattern"],
        },
    },
    {
        "name": "grep",
        "level": "read",
        "approval": False,
        "desc": "在文件内容里做正则搜索，返回命中的行",
        "params": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string", "description": "搜索起点，默认工作区根"},
                "include": {"type": "string", "description": "文件名过滤，例如 *.py"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "write",
        "level": "write",
        "approval": True,
        "desc": "写入文件：默认覆盖；append=true 时追加到末尾（长文分章写用这个，需要批准）",
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "append": {"type": "boolean", "description": "true = 追加到文件末尾，不覆盖已有内容"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "apply_patch",
        "level": "write",
        "approval": True,
        "desc": "按 unified diff 修改已有文件（多处改动一次原子应用；上下文不匹配则整单拒绝）",
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "相对工作区的文件路径"},
                "patch": {"type": "string", "description": "@@ -a,b +c,d @@ 开头的 unified diff"},
            },
            "required": ["path", "patch"],
        },
    },
    {
        "name": "todo",
        "level": "read",
        "approval": False,
        "desc": "会话待办清单：set 覆盖整表、list 查看（长任务用，不写工作区）",
        "params": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["set", "list"]},
                "base_version": {"type": "integer", "description": "list 返回的版本号；set 时传入可避免覆盖别人的更新"},
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"text": {"type": "string"}, "done": {"type": "boolean"}},
                        "required": ["text"],
                    },
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "edit",
        "level": "write",
        "approval": True,
        "desc": "把文件里的一段文本替换成新文本（需要批准）",
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old": {"type": "string", "description": "要替换的原文本，必须唯一匹配"},
                "new": {"type": "string"},
            },
            "required": ["path", "old", "new"],
        },
    },
    {
        "name": "delete",
        "level": "write",
        "approval": True,
        "desc": "删除一个文件（需要批准）",
        "params": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "web_search",
        "level": "read",
        "approval": False,
        "web": True,
        "desc": "联网搜索（Bing），返回若干条标题+链接+摘要。中文查询请用空格分隔关键词、去掉年份和口语词，例如「黄仁勋 辞职」；长句或不加空格容易搜不到",
        "params": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词"},
                "count": {"type": "integer", "description": "返回条数，默认 5，最多 8"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "web_fetch",
        "level": "read",
        "approval": False,
        "web": True,
        "desc": "抓取一个网页并提取正文（纯文本）",
        "params": {
            "type": "object",
            "properties": {"url": {"type": "string", "description": "http/https 链接"}},
            "required": ["url"],
        },
    },
    {
        "name": "shell",
        "level": "full",
        "approval": True,
        "desc": ("在本机执行一条 PowerShell 命令（需要批准）。环境提示："
                 "沙箱可能断网（L2/L3），node/git 可能不在 PATH；Windows PowerShell 5.1 里 "
                 "curl 是 Invoke-WebRequest 别名（可用 curl.exe）；exit 只是进程退出码，多语句/try-catch "
                 "吞掉异常后仍可能为 0，请检查命令输出。" if IS_WIN
             else "在本机执行一条 shell 命令（需要批准）。环境提示：沙箱可能断网（L2/L3）；"
                 "exit 只是进程退出码，多语句/try-catch 吞掉异常后仍可能为 0，请检查命令输出。"),
        "params": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
]

BY_NAME = {t["name"]: t for t in TOOLS}


def _tool_available(t: dict) -> bool:
    if t.get("web") and not WEB.get("enabled"):
        return False
    return True



# 英文一句话描述（控制台英文界面用；模型看到的仍是上面的 desc）
DESC_EN = {
    "list": "List a directory",
    "read": "Read a text file (offset/limit supported)",
    "glob": "Find files by glob pattern",
    "grep": "Search file contents by regex",
    "todo": "Per-conversation checklist (set/list); not written to the workspace",
    "write": "Write a file (overwrite, or append with append=true)",
    "edit": "Replace a snippet in a file",
    "apply_patch": "Apply a unified diff atomically to an existing file",
    "delete": "Delete a file or directory",
    "shell": ("Run a PowerShell command (approval required). Environment: sandbox may have no network (L2/L3); node/git may be absent from PATH; in Windows PowerShell 5.1 curl aliases Invoke-WebRequest (use curl.exe); exit is the process exit code only and may stay 0 after multi-statement/try-catch commands swallow errors—check the output." if IS_WIN
              else "Run a shell command (approval required). Environment: sandbox may have no network (L2/L3); exit is the process exit code only and may stay 0 after multi-statement/try-catch commands swallow errors—check the output."),
    "web_search": "Search the web",
    "web_fetch": "Fetch a web page or PDF text",
}

def level_of(name: str) -> int:
    return LEVELS.get((name or "").strip().lower(), 0)


def tools_for(level: str, lang: str = "zh") -> list[dict]:
    """当前等级下允许使用的工具（OpenAI tools 格式）。

    `lang` 只影响 description：英文界面下用 `desc_en`，否则用中文 `desc`。
    目录只有这一份（`TOOLS`），前端/CLI/服务端都从这里取——不要再各自维护映射。
    """
    use_en = str(lang or "").strip().lower().startswith("en")
    cur = level_of(level)
    out = []
    for t in TOOLS:
        if not _tool_available(t):
            continue
        if level_of(t["level"]) <= cur:
            desc = t["desc"]
            if use_en:
                desc = DESC_EN.get(t["name"]) or t["desc"]
            out.append({
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": desc,
                    "parameters": t["params"],
                },
            })
    return out


def catalog(level: str) -> list[dict]:
    cur = level_of(level)
    return [{
        "name": t["name"],
        "kind": TOOL_KIND.get(t["name"], "other"),
        "level": t["level"],
        "approval": t["approval"],
        "desc": t["desc"],
        "desc_en": DESC_EN.get(t["name"], ""),
        "parameters": t["params"],
        "enabled": _tool_available(t) and level_of(t["level"]) <= cur,
    } for t in TOOLS]
