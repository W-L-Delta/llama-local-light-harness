# -*- coding: utf-8 -*-
"""tools_catalog.py 的 2026-12-23 新工具定义（从主目录拆出以保持单文件 <600 行）。

仅数据：TOOL_KIND 片段、TOOLS 条目、DESC_EN 片段；由 tools_catalog.py 合并。
"""

EXTRA_TOOL_KINDS = {
    "download_file": "write",
    "list_checkpoints": "read", "undo": "write",
    "search_codebase": "read", "run_tests": "exec", "diff_view": "read",
    "env_info": "read", "watch": "read", "template": "write",
    "notify": "other", "schedule": "background",
}

EXTRA_DESC_EN = {
    "download_file": "Download a public http(s) file into the workspace (approval required; GET only, no custom headers/cookies/login; SSRF protection like web_fetch; streamed to disk, not into context). Default 50MB, capped by the console 'download size limit' (default 512MB); existing target refused unless overwrite=true; failed downloads leave no partial file. Returns path, bytes and SHA256.",
    "list_checkpoints": "List this conversation's recent file checkpoints (auto-created before file-writing/editing/deleting tools change existing files). Read-only; returns checkpoint ids/times/tool/restorable files for undo. Keeps at most 20 per conversation for 14 days.",
    "undo": "Restore files from a checkpoint (approval required). Only restores files that existed in the snapshot; files created after the snapshot are NOT deleted. Covers write_file/edit_file/apply_patch/delete_file/move_file inside the workspace.",
    "search_codebase": "Lexical codebase search (enhanced grep): whitespace-separated terms must ALL match on the SAME line (AND, not across lines); regex=true treats the whole query as a regex. Supports include, context, relevance ranking, grouping by file; no index/network/embeddings.",
    "run_tests": "Run project tests and return structured results (approval required; same sandbox/whitelist as run_command; auto-detects pytest/unittest/npm/cargo/go or takes an explicit command; returns exit_code, pass/fail/error counts and failing summaries). cwd must be inside the workspace; default timeout 180s.",
    "diff_view": "Read-only unified diff preview: path+patch dry-runs the patch in memory (never writes; invalid patch reported), or path+other compares two files; configurable context.",
    "env_info": "Read-only dev environment probe: versions/paths of python/node/npm/git/pwsh/powershell/pip/uv/docker/cargo/go/make plus OS/arch/workspace (fixed allowlist, no arbitrary commands; cached 60s).",
    "watch": "Bounded wait for file changes DURING this call: baseline is taken at call time; reports added/removed/modified files that happen while waiting (up to timeout_ms, default 5000, max 30000); it does NOT report changes made before the call by earlier sequential tools. For self-triggered changes, start a concurrent writer (e.g. run_in_background) first. Not persistent, writes nothing; timeout_ms=0 returns the baseline immediately (no change).",
    "template": "Local project templates (approval required): action=list shows templates; action=create scaffolds files under dest. Refuses non-empty targets / existing files; workspace only; no network or dependency install.",
    "notify": "Send the operator a short notification (in-app toast + best-effort system notification; max 500 chars, rate-limited; no workspace writes or network). Useful to announce long-task completion or something needing attention.",
    "schedule": "Register/manage scheduled fixed commands (add requires explicit operator approval; only the stored command runs unattended, never re-prompted and never editable; interval 30–86400s). Actions: add/list/remove/pause/resume; add requires command and interval_sec.",
}

EXTRA_TOOLS = [
    {
        "name": "download_file",
        "level": "write",
        "approval": True,
        "desc": "下载一个公网 http/https 文件到工作区（需要批准；只 GET、不带自定义 header/Cookie/登录；SSRF 防护同 web_fetch，重定向逐跳复核；流式写盘不进上下文）。默认最多 50MB，且不能超过控制台「下载大小上限」（默认 512MB）；目标已存在默认拒绝，overwrite=true 才原子替换；失败清理 .part。返回保存路径、字节数与 SHA256。",
        "params": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "公网 http/https URL"},
                "dest_path": {"type": "string", "description": "保存路径（相对工作区；只有 full 权限才允许越界）"},
                "max_size_mb": {"type": "integer", "default": 50, "minimum": 1,
                                "description": "本次最大 MB，默认 50；会被控制台硬上限夹住"},
                "overwrite": {"type": "boolean", "default": False,
                              "description": "目标已存在时是否允许覆盖；默认 false（拒绝）"},
            },
            "required": ["url", "dest_path"],
        },
    },
    {
        "name": "list_checkpoints",
        "level": "read",
        "approval": False,
        "desc": "列出本会话最近的文件快照（写类文件工具修改/删除已有文件前自动建立）。返回快照 id、时间、工具、可恢复文件；只读，undo 用这些 id 回滚。每会话最多保留 20 份、14 天。",
        "params": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 20}},
        },
    },
    {
        "name": "undo",
        "level": "write",
        "approval": True,
        "desc": "按快照 id 还原快照里的文件（需要批准）。只还原快照里原本已存在的文件内容；不会删除快照后新建的文件。快照覆盖 write_file/edit_file/apply_patch/delete_file/move_file，每会话 20 份/14 天，路径限定工作区内。",
        "params": {
            "type": "object",
            "properties": {
                "checkpoint_id": {"type": "string", "description": "list_checkpoints 返回的快照 id；latest 表示最新一份"},
            },
            "required": ["checkpoint_id"],
        },
    },
    {
        "name": "search_codebase",
        "level": "read",
        "approval": False,
        "desc": "在工作区里做关键词/正则搜索（增强 grep）：普通模式按空白拆词，要求**同一行全部命中**（AND，不跨行；例如 `argparse main` 不会匹配分别出现在两行的词）；regex=true 时整条 query 当正则。支持 include/上下文/相关度排序/按文件分组；不建索引、不联网、不依赖 embedding。",
        "params": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "关键词（空白分隔多个词，需同一行全部命中）或正则"},
                "path": {"type": "string", "description": "搜索起点，默认工作区根"},
                "include": {"type": "string", "description": "文件名/路径过滤，例如 *.py 或 src/*.ts"},
                "regex": {"type": "boolean", "default": False, "description": "true 时 query 按正则解释"},
                "case_sensitive": {"type": "boolean", "default": False},
                "context": {"type": "integer", "default": 1, "minimum": 0, "maximum": 3},
                "max_results": {"type": "integer", "default": 30, "minimum": 1, "maximum": 80},
            },
            "required": ["query"],
        },
    },
    {
        "name": "run_tests",
        "level": "full",
        "approval": True,
        "desc": "运行项目测试并返回结构化结果（需要批准；与 run_command 同一套沙箱/白名单；自动识别 pytest/unittest/npm/cargo/go，或用 command 显式指定；返回 exit_code、passed/failed/errors 计数与失败摘要）。cwd 限定工作区内；默认超时 180 秒。",
        "params": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "可选：显式测试命令（留空自动识别）"},
                "cwd": {"type": "string", "description": "可选：工作区内的相对目录，默认工作区根"},
                "timeout_sec": {"type": "integer", "default": 180, "minimum": 5, "maximum": 600},
            },
        },
    },
    {
        "name": "diff_view",
        "level": "read",
        "approval": False,
        "desc": "只读 unified diff 预览：path+patch 在内存预演补丁应用（不写盘，补丁错会报错）；path+other 比较两个文件；可调 context。",
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "文件路径（相对工作区；也接受 a 别名）"},
                "patch": {"type": "string", "description": "可选：unified diff，只预览不应用"},
                "other": {"type": "string", "description": "可选：与 path 比较的第二个文件（也接受 b 别名）"},
                "context": {"type": "integer", "default": 3, "minimum": 0, "maximum": 10},
            },
            "required": ["path"],
        },
    },
    {
        "name": "env_info",
        "level": "read",
        "approval": False,
        "desc": "只读探测开发环境：python/node/npm/git/pwsh/powershell/pip/uv/docker/cargo/go/make 等的版本与路径，以及 OS/架构/工作区（固定白名单探测，不执行任意命令；结果缓存 60 秒）。",
        "params": {"type": "object", "properties": {}},
    },
    {
        "name": "watch",
        "level": "read",
        "approval": False,
        "desc": "有界等待并观察**调用期间**的文件变更：以调用时刻为基线轮询对比（mtime_ns+size），只返回等待窗口内发生的 新增/删除/修改；最多等 timeout_ms（默认 5000，最大 30000），不常驻、不写文件。不会回看调用前（其他顺序工具已改完）的变更；要观察自己触发的改动需并发写入（如先 run_in_background 延迟写）再 watch；timeout_ms=0 只取基线立即返回“无变化”。",
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "工作区内的文件或目录，默认 ."},
                "pattern": {"type": "string", "description": "可选文件名/路径通配符，如 *.py"},
                "timeout_ms": {"type": "integer", "default": 5000, "minimum": 0, "maximum": 30000},
                "poll_ms": {"type": "integer", "default": 500, "minimum": 50, "maximum": 2000},
            },
        },
    },
    {
        "name": "template",
        "level": "write",
        "approval": True,
        "desc": "本地内置项目模板（需要批准）：action=list 查看模板清单；action=create 在 dest 生成项目文件。目标非空或已有文件会拒绝覆盖；只写工作区、不联网、不安装依赖。",
        "params": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "create"], "default": "list"},
                "name": {"type": "string", "description": "模板名，例如 python-cli / python-lib / static-web"},
                "dest": {"type": "string", "description": "create 的目标目录（相对工作区）"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "notify",
        "level": "read",
        "approval": False,
        "desc": "给操作者发一条提醒（应用内 toast + 系统通知，best-effort；每条最多 500 字、限频；不改工作区文件、不联网）。适合长任务完成/需要关注时告知。",
        "params": {
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "提醒正文（1–500 字）"},
                "title": {"type": "string", "description": "可选标题（默认 TL Harness，最多 80 字）"},
            },
            "required": ["message"],
        },
    },
    {
        "name": "schedule",
        "level": "full",
        "approval": True,
        "desc": "登记/管理定时固定命令（新增必须由操作者批准；只按已登记的原样 command 定时自动执行，执行时不再询问、不可改命令；间隔 30–86400 秒）。action=add/list/remove/pause/resume；add 必填 command 与 interval_sec。",
        "params": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "list", "remove", "pause", "resume"]},
                "id": {"type": "string", "description": "remove/pause/resume 的任务 id"},
                "name": {"type": "string", "description": "可选任务名"},
                "command": {"type": "string", "description": "固定命令原文（登记后不可修改）"},
                "interval_sec": {"type": "integer", "minimum": 30, "maximum": 86400,
                                 "description": "每隔多少秒执行一次"},
                "max_runs": {"type": "integer", "minimum": 0, "maximum": 1000,
                             "description": "最多执行次数；0=不限"},
            },
            "required": ["action"],
        },
    },
]
