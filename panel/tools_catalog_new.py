# -*- coding: utf-8 -*-
"""2027-01-01 批次的新工具目录数据（从 tools_catalog.py 拆出保持 <600 行）。

本模块只提供数据：12 个新工具的完整 schema/中英文描述/kind，以及全部内置能力
工具的用途标签 TOOL_TAGS；由 tools_catalog.py 合并进 TOOL_KIND / TOOLS /
DESC_EN / TOOL_TAGS。旧 grep / search_codebase 只保留执行侧兼容别名，不再进入
本目录。权限级别、审批布尔按设计 §4/§5；并发属性在 core/tool_parallel.py。
"""
from __future__ import annotations

from core.tool_surface import MODE_CODE, MODE_OFFICE, MODE_STANDARD

NEW_TOOL_KINDS = {
    "copy_file": "write", "archive": "write", "screenshot": "write",
    "http_local": "http", "capture_window": "capture", "capture_desktop": "capture",
    "clipboard": "clipboard", "git_inspect": "read", "git_commit": "git",
    "git_branch": "git", "git_clone": "git", "search_text": "read",
}

# 并发属性：只有真正只读安全的 search_text / git_inspect 可并行；其余新增工具一律 serial。
# 由 core.tool_parallel.py 合并进 CATALOG_PARALLEL（运行时唯一查询入口）。
NEW_TOOL_PARALLEL = {
    "search_text": "parallel-read", "git_inspect": "parallel-read",
    "copy_file": "serial", "archive": "serial", "http_local": "serial",
    "screenshot": "serial", "capture_window": "serial", "capture_desktop": "serial",
    "clipboard": "serial", "git_commit": "serial", "git_branch": "serial",
    "git_clone": "serial",
}

NEW_DESC_EN = {
    "copy_file": "Binary-safe copy of one file inside the workspace (approval required; default no overwrite; overwrite=true replaces atomically after a snapshot; write-level tools need full permission for paths outside the workspace and ask every time). path/source are the source file; destination/dest/dest_path are the target; the target must not be a directory.",
    "archive": "Zip create/list/extract inside the workspace (approval required; write-level tools need full for outside paths). action=create packs sources (string or array; source/files are aliases) into path/destination/archive, list shows entries, extract unpacks path/archive into destination/dest/to (default .). Default no overwrite; overwrite=true snapshots overwritten files first. Zip-slip/symlink/entry/size/ratio guards apply.",
    "http_local": "Controlled loopback HTTP access (approval required; full only). Only http:// to loopback/literal localhost, ports must be explicitly listed by the operator in [tools] http_local_allowed_ports (default empty = off); panel ports are always blocked. No redirects, no credentials/cookie headers, bounded request/response bodies; returns status, headers and text.",
    "screenshot": "Render a local SVG/HTML file (path/source) or public http/https URL (url) to PNG and return path/size (approval required; write level). width/height default 1280x800 (64..4096), timeout default 30s (1..60); output/dest_path/destination/out choose the PNG target, region/clip crops [x,y,w,h] or {x,y,width,height}; default no overwrite, overwrite=true snapshots the existing target.",
    "capture_window": "Capture one visible window to PNG (approval required; full, high risk). Select exactly one window by hwnd/handle or title/window substring; output/dest_path/destination/out choose the PNG target; default no overwrite, overwrite=true snapshots the existing target. Windows only; Linux/macOS report unsupported explicitly.",
    "capture_desktop": "Capture the whole desktop or primary screen to PNG (approval required; full, extremely high risk). all_screens default true, false = primary screen only; output/dest_path/destination/out choose the PNG target; default no overwrite, overwrite=true snapshots the existing target. Requires an interactive graphics session.",
    "clipboard": "Read or write system clipboard text (approval required; write level; host-side privacy). action=read (default) returns text up to the cap; action=write sets text/content (string). No echo of exceptions; needs a graphical session on Linux.",
    "git_inspect": "Read-only structured git inspection (no approval): action=status (default)/diff/log/show/branch; cwd defaults to the workspace root and must be inside it; diff supports staged/rev/paths; log supports limit 1..100 (default 20) and paths; show requires rev and optional patch=true; paths/files accept a string or array (max 100). No shell, no network.",
    "git_commit": "Stage and commit inside the workspace repository (approval required; write; high risk). message is required (<=2000 chars); cwd defaults to the workspace root; files/paths stage selected paths, all=true stages everything; never pushes/resets/rebase. Fails when nothing is staged after staging.",
    "git_branch": "List/create/switch git branches (approval required; write). action=list (default)/create/switch; name/branch is required for create/switch and must match [A-Za-z0-9][A-Za-z0-9._/-]{0,100} without .. or @{; cwd defaults to the workspace root and must be inside it. Never merges/rebases/resets/pushes.",
    "git_clone": "Shallow-clone a public http/https repository into the workspace (approval required; full). url is required and must be public http(s) without credentials; dest/path must be a new directory inside the workspace whose parent exists; depth defaults to 1 (1..10); single branch, no recursive submodules, never prompts for credentials or follows unsafe URLs.",
    "search_text": "Unified text search (read-only, no approval): replaces the old grep and search_codebase. query (pattern is an alias; regex then defaults to true) searches the workspace; plain mode splits on whitespace and requires ALL terms on the SAME line (AND, not across lines); regex=true treats the whole query as a regex. Supports include, path (default .), context 0..3 (default 1), max_results 1..80 (default 30), case_sensitive; relevance ranking and grouping; no index/network/embeddings.",
}

NEW_TOOLS = [
    {
        "name": "copy_file",
        "level": "write",
        "approval": True,
        "desc": (
            "复制工作区内的单个文件（二进制安全，需要批准）：默认不覆盖已有目标；"
            "overwrite=true 才在快照后原子替换。源用 path（别名 source），目标用 "
            "destination（别名 dest / dest_path）；write 档只能操作工作区内路径，越界需要 "
            "full 权限且每次确认；源必须是普通文件，目标不能是目录，复制失败不会留下半截文件。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "源文件路径（相对工作区；别名 source）"},
                "source": {"type": "string", "description": "可选：path 的别名（源文件）"},
                "destination": {"type": "string", "description": "目标文件路径（相对工作区；别名 dest / dest_path）"},
                "dest": {"type": "string", "description": "可选：destination 的别名"},
                "dest_path": {"type": "string", "description": "可选：destination 的别名"},
                "overwrite": {"type": "boolean", "default": False,
                              "description": "目标已存在时是否允许覆盖；默认 false（拒绝）；覆盖前会先快照"},
            },
            "required": ["path", "destination"],
        },
    },
    {
        "name": "archive",
        "level": "write",
        "approval": True,
        "desc": (
            "zip 创建、列出、解压（工作区内，需要批准；write 档越界需要 full 且每次确认）。"
            "action=create 用 sources（字符串或数组；别名 source / files）打包到 path"
            "（别名 destination / archive）；action=list 列出 path（别名 archive）；"
            "action=extract 把 path 解压到 destination（别名 dest / to，默认 .）。"
            "防 zip-slip、拒绝符号链接/加密/特殊条目，条目数/大小/压缩比有上限；"
            "默认不覆盖，overwrite=true 时覆盖前先快照已有目标文件。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["create", "list", "extract"], "default": "list",
                           "description": "create 创建 / list 列出 / extract 解压；默认 list"},
                "path": {"type": "string", "description": "zip 文件路径（相对工作区；create 是输出，list/extract 是输入；别名 archive）"},
                "archive": {"type": "string", "description": "可选：path 的别名"},
                "destination": {"type": "string", "description": "create 的目标 zip（别名）或 extract 的目标目录（别名 dest / to）"},
                "dest": {"type": "string", "description": "可选：destination 的别名"},
                "to": {"type": "string", "description": "可选：extract 目标目录的别名"},
                "sources": {"type": ["string", "array"], "items": {"type": "string"},
                            "description": "create 的源文件/目录（字符串或数组；别名 source / files）"},
                "source": {"type": ["string", "array"], "items": {"type": "string"},
                           "description": "可选：sources 的别名"},
                "files": {"type": ["string", "array"], "items": {"type": "string"},
                          "description": "可选：sources 的别名"},
                "overwrite": {"type": "boolean", "default": False,
                              "description": "目标 zip / 解压目标已存在时是否允许覆盖；默认 false"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "http_local",
        "level": "full",
        "approval": True,
        "desc": (
            "受控访问本机 loopback HTTP 服务（需要批准；full 权限；极高危）。只允许 "
            "http://127.0.0.1 / localhost 等 loopback 地址；端口必须由操作者在 "
            "[tools] http_local_allowed_ports 显式列出（默认空 = 关闭），面板端口永远禁止。"
            "支持 GET/HEAD/POST/PUT/PATCH/DELETE，默认 GET；不跟随重定向、不携带凭据类 header、"
            "请求/响应体有上限；返回状态码、响应头与正文。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "本机 loopback 的 http:// 地址，例如 http://127.0.0.1:8080/health"},
                "method": {"type": "string", "enum": ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
                           "default": "GET"},
                "headers": {"type": "object", "additionalProperties": {"type": "string"},
                            "description": "可选请求头；禁止 Host/Connection/Content-Length 等以及 Authorization/Cookie/Token 等凭据类头"},
                "body": {"type": "string", "description": "可选原始请求体（字符串）；与 json 二选一；GET/HEAD 不允许"},
                "json": {"description": "可选 JSON 值（对象或数组），自动序列化并补 Content-Type: application/json；与 body 二选一"},
                "timeout": {"type": "number", "default": 10, "minimum": 0.1, "maximum": 30,
                            "description": "总时限秒，默认 10，夹在 0.1..30"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "screenshot",
        "level": "write",
        "approval": True,
        "desc": (
            "把本地 SVG/HTML（path，别名 source）或公网 http/https URL（url）渲染为 PNG 并返回路径/尺寸"
            "（需要批准；write 档）。width/height 默认 1280×800（64..4096），timeout 默认 30 秒（1..60）；"
            "output（别名 dest_path / destination / out）指定 PNG 目标，留空写入 screenshots/ 下自动命名；"
            "region（别名 clip）可裁剪。默认不覆盖，overwrite=true 时覆盖前先快照已有目标。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "公网 http/https 页面地址（与 path 二选一）"},
                "path": {"type": "string", "description": "本地 .svg/.html/.htm 文件（相对工作区；别名 source；与 url 二选一）"},
                "source": {"type": "string", "description": "可选：path 的别名"},
                "width": {"type": "integer", "default": 1280, "minimum": 64, "maximum": 4096},
                "height": {"type": "integer", "default": 800, "minimum": 64, "maximum": 4096},
                "timeout": {"type": "number", "default": 30, "minimum": 1, "maximum": 60,
                            "description": "渲染超时秒，默认 30"},
                "output": {"type": "string", "description": "输出 PNG 路径（相对工作区；必须 .png；别名 dest_path / destination / out）"},
                "dest_path": {"type": "string", "description": "可选：output 的别名"},
                "destination": {"type": "string", "description": "可选：output 的别名"},
                "out": {"type": "string", "description": "可选：output 的别名"},
                "region": {"type": ["object", "array", "string"],
                           "description": "可选裁剪区域：{x,y,width,height} / [x,y,w,h] / \"x,y,w,h\"（别名 clip）"},
                "clip": {"type": ["object", "array", "string"], "description": "可选：region 的别名"},
                "overwrite": {"type": "boolean", "default": False,
                              "description": "输出已存在时是否允许覆盖；默认 false；覆盖前先快照"},
            },
        },
    },
    {
        "name": "capture_window",
        "level": "full",
        "approval": True,
        "desc": (
            "截取指定可见窗口为 PNG（需要批准；full 权限；高危）。用 hwnd（别名 handle，十进制或 0x 十六进制）"
            "或 title（别名 window，标题子串）二选一精确指定；标题匹配多个窗口会报错并列出候选。"
            "output（别名 dest_path / destination / out）指定 PNG 目标，留空写入 screenshots/ 下自动命名；"
            "默认不覆盖，overwrite=true 时覆盖前先快照已有目标。目前仅 Windows，Linux/macOS 明确报不支持。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "hwnd": {"type": ["string", "integer"], "description": "窗口句柄（十进制或 0x 十六进制；别名 handle）"},
                "handle": {"type": ["string", "integer"], "description": "可选：hwnd 的别名"},
                "title": {"type": "string", "description": "窗口标题子串（别名 window）；与 hwnd 二选一"},
                "window": {"type": ["string", "integer"], "description": "可选：title 的别名；给整数时按 hwnd 处理"},
                "output": {"type": "string", "description": "输出 PNG 路径（相对工作区；别名 dest_path / destination / out）"},
                "dest_path": {"type": "string", "description": "可选：output 的别名"},
                "destination": {"type": "string", "description": "可选：output 的别名"},
                "out": {"type": "string", "description": "可选：output 的别名"},
                "overwrite": {"type": "boolean", "default": False,
                              "description": "输出已存在时是否允许覆盖；默认 false；覆盖前先快照"},
            },
        },
    },
    {
        "name": "capture_desktop",
        "level": "full",
        "approval": True,
        "desc": (
            "截取整个桌面/多屏为 PNG（需要批准；full 权限；极高危低频）。all_screens 默认 true，"
            "false 只截主屏；output（别名 dest_path / destination / out）指定 PNG 目标，留空写入 "
            "screenshots/ 下自动命名；默认不覆盖，overwrite=true 时覆盖前先快照已有目标。"
            "需要交互式图形会话（Linux 无 DISPLAY/WAYLAND_DISPLAY 时明确失败）。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "all_screens": {"type": "boolean", "default": True,
                                "description": "true（默认）截全部屏幕；false 只截主屏"},
                "output": {"type": "string", "description": "输出 PNG 路径（相对工作区；别名 dest_path / destination / out）"},
                "dest_path": {"type": "string", "description": "可选：output 的别名"},
                "destination": {"type": "string", "description": "可选：output 的别名"},
                "out": {"type": "string", "description": "可选：output 的别名"},
                "overwrite": {"type": "boolean", "default": False,
                              "description": "输出已存在时是否允许覆盖；默认 false；覆盖前先快照"},
            },
        },
    },
    {
        "name": "clipboard",
        "level": "write",
        "approval": True,
        "desc": (
            "读写系统文本剪贴板（需要批准；write 档；host-side，涉及隐私）。action=read（默认，别名 get）"
            "读取剪贴板文本（超长只显示前一部分）；action=write（别名 set）写入 text（别名 content，"
            "必须是字符串，有长度上限）。异常不回显可能含内容的文本；Linux 无图形环境不可用。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["read", "write"], "default": "read",
                           "description": "read 读取 / write 写入；默认 read（handler 也接受 get/set 别名）"},
                "text": {"type": "string", "description": "write 时要写入的文本（别名 content）"},
                "content": {"type": "string", "description": "可选：text 的别名"},
            },
        },
    },
    {
        "name": "git_inspect",
        "level": "read",
        "approval": False,
        "desc": (
            "只读结构化 git 检查（不需要批准）：action=status（默认）/ diff / log / show / branch；"
            "cwd 默认工作区根（别名不适用），必须是工作区内的目录；diff 支持 staged / rev / paths，"
            "log 支持 limit（1..100，默认 20）与 paths，show 需要 rev 并可用 patch=true 看补丁；"
            "paths（别名 files）为字符串或数组（最多 100）。命令参数数组直传，不经过 shell，不联网。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["status", "diff", "log", "show", "branch"],
                           "default": "status"},
                "cwd": {"type": "string", "default": ".", "description": "工作区内的目录，默认工作区根"},
                "staged": {"type": "boolean", "default": False, "description": "diff 时是否看已暂存改动（--cached）"},
                "rev": {"type": "string", "description": "diff / show 的 commit 或分支名（不能以 - 开头）"},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100,
                          "description": "log 返回条数，默认 20"},
                "patch": {"type": "boolean", "default": False, "description": "show 时输出补丁正文而不是 --stat"},
                "paths": {"type": ["string", "array"], "items": {"type": "string"},
                          "description": "可选路径限定（别名 files；字符串或数组，最多 100）"},
                "files": {"type": ["string", "array"], "items": {"type": "string"},
                          "description": "可选：paths 的别名"},
            },
        },
    },
    {
        "name": "git_commit",
        "level": "write",
        "approval": True,
        "desc": (
            "在 git 仓库里暂存并提交（需要批准；write 档；高危但高频）。message 必填（最多 2000 字符）；"
            "cwd 默认工作区根，必须是工作区内的目录；files（别名 paths）指定要暂存的路径，"
            "all=true 暂存全部改动；没有已暂存变更时报错。不做 push / reset --hard / rebase / merge，"
            "命令参数数组直传，不经过 shell，不保存或回显凭据。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "提交说明（必填，最多 2000 字符）"},
                "cwd": {"type": "string", "default": ".", "description": "工作区内的仓库目录，默认工作区根"},
                "paths": {"type": ["string", "array"], "items": {"type": "string"},
                          "description": "要暂存的路径（别名 files；字符串或数组，最多 100）"},
                "files": {"type": ["string", "array"], "items": {"type": "string"},
                          "description": "可选：paths 的别名"},
                "all": {"type": "boolean", "default": False, "description": "true 时先 git add -A 暂存全部改动"},
            },
            "required": ["message"],
        },
    },
    {
        "name": "git_branch",
        "level": "write",
        "approval": True,
        "desc": (
            "分支列表、创建、切换（需要批准；write 档）。action=list（默认）/ create / switch；"
            "create / switch 必须给 name（别名 branch），只允许字母/数字/._-/，且不能包含 .. 或 @{；"
            "cwd 默认工作区根，必须是工作区内的目录。不做 merge / rebase / reset / push 等破坏性操作。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "create", "switch"], "default": "list"},
                "name": {"type": "string", "description": "分支名（create / switch 必填；别名 branch）"},
                "branch": {"type": "string", "description": "可选：name 的别名"},
                "cwd": {"type": "string", "default": ".", "description": "工作区内的仓库目录，默认工作区根"},
            },
        },
    },
    {
        "name": "git_clone",
        "level": "full",
        "approval": True,
        "desc": (
            "把公网仓库浅克隆到工作区（需要批准；full 权限；仅公网 http/https、浅克隆、无凭据、"
            "不递归 submodule）。url 必填，不能携带账号口令；dest（别名 path）必须是工作区内"
            "尚不存在的目录，父目录必须已存在；depth 默认 1（1..10）。不弹交互式凭据提示，"
            "地址先过 SSRF 校验。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "公网 http/https 仓库地址（不能带账号口令）"},
                "dest": {"type": "string", "description": "工作区内的新目录（别名 path；父目录需已存在）"},
                "path": {"type": "string", "description": "可选：dest 的别名"},
                "depth": {"type": "integer", "default": 1, "minimum": 1, "maximum": 10,
                          "description": "浅克隆深度，默认 1"},
            },
            "required": ["url", "dest"],
        },
    },
    {
        "name": "search_text",
        "level": "read",
        "approval": False,
        "desc": (
            "在工作区里检索文本（只读，不需要批准；合并旧 grep 与 search_codebase）：query（别名 pattern；"
            "只给 pattern 时 regex 默认为 true）指定关键词或正则；普通模式按空白拆词，要求**同一行全部命中**"
            "（AND，不跨行；例如 `argparse main` 不会匹配分别出现在两行的词）；regex=true 时整条 query 当正则。"
            "支持 include（文件名/路径过滤）、path（默认工作区根）、context（0..3，默认 1）、"
            "max_results（1..80，默认 30）、case_sensitive；相关度排序与按文件分组；不建索引、不联网、"
            "不依赖 embedding。"
        ),
        "params": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "关键词（空白分隔多个词，需同一行全部命中）或正则；别名 pattern"},
                "pattern": {"type": "string", "description": "可选：query 的别名；只给 pattern 且未给 query 时按正则解释"},
                "path": {"type": "string", "default": ".", "description": "搜索起点，默认工作区根"},
                "include": {"type": "string", "default": "", "description": "文件名/路径过滤，例如 *.py 或 src/*.ts"},
                "regex": {"type": "boolean", "default": False, "description": "true 时 query 按正则解释"},
                "case_sensitive": {"type": "boolean", "default": False},
                "context": {"type": "integer", "default": 1, "minimum": 0, "maximum": 3},
                "max_results": {"type": "integer", "default": 30, "minimum": 1, "maximum": 80},
            },
            "required": ["query"],
        },
    },
]

# 五维用途标签：mode → 最低能力档（1..3），对齐系统重构设计 §4/§5。
# 本批 12 个工具的标签在这里；Office / PDF 10 个工具的标签在
# tools_catalog_office.py，由 tools_catalog.py 合并进 TOOL_TAGS。
# meta 工具 recall_context 不参与用途标签。
TOOL_TAGS = {
    "list_dir": {MODE_STANDARD: 1, MODE_OFFICE: 1, MODE_CODE: 1},
    "read_file": {MODE_STANDARD: 1, MODE_OFFICE: 1, MODE_CODE: 1},
    "write_file": {MODE_STANDARD: 1, MODE_OFFICE: 1, MODE_CODE: 1},
    "copy_file": {MODE_STANDARD: 2, MODE_OFFICE: 1, MODE_CODE: 2},
    "edit_file": {MODE_STANDARD: 2, MODE_OFFICE: 2, MODE_CODE: 1},
    "apply_patch": {MODE_STANDARD: 3, MODE_CODE: 2},
    "delete_file": {MODE_STANDARD: 3, MODE_OFFICE: 3, MODE_CODE: 3},
    "move_file": {MODE_STANDARD: 3, MODE_OFFICE: 3, MODE_CODE: 2},
    "glob": {MODE_STANDARD: 2, MODE_OFFICE: 2, MODE_CODE: 2},
    "search_text": {MODE_STANDARD: 2, MODE_OFFICE: 2, MODE_CODE: 2},
    "list_checkpoints": {MODE_STANDARD: 2, MODE_OFFICE: 2, MODE_CODE: 1},
    "undo": {MODE_STANDARD: 2, MODE_OFFICE: 2, MODE_CODE: 1},
    "diff_view": {MODE_STANDARD: 3, MODE_OFFICE: 3, MODE_CODE: 3},
    "template": {MODE_CODE: 3},
    "archive": {MODE_STANDARD: 3, MODE_OFFICE: 3, MODE_CODE: 2},
    "run_command": {MODE_STANDARD: 3, MODE_CODE: 1},
    "run_python": {MODE_STANDARD: 3, MODE_CODE: 3},
    "run_tests": {MODE_CODE: 2},
    "run_in_background": {MODE_CODE: 3},
    "read_output": {MODE_CODE: 3},
    "stop_background": {MODE_CODE: 3},
    "list_jobs": {MODE_CODE: 3},
    "git_inspect": {MODE_CODE: 2},
    "git_commit": {MODE_CODE: 3},
    "git_branch": {MODE_CODE: 3},
    "git_clone": {MODE_CODE: 3},
    "env_info": {MODE_CODE: 3},
    "watch": {MODE_CODE: 3},
    "web_search": {MODE_STANDARD: 1, MODE_OFFICE: 2, MODE_CODE: 3},
    "web_fetch": {MODE_STANDARD: 1, MODE_OFFICE: 2, MODE_CODE: 3},
    "download_file": {MODE_STANDARD: 2},
    "http_request": {MODE_STANDARD: 3, MODE_CODE: 3},
    "http_local": {MODE_STANDARD: 3, MODE_OFFICE: 3, MODE_CODE: 3},
    "view_image": {MODE_STANDARD: 1, MODE_OFFICE: 2, MODE_CODE: 3},
    "screenshot": {MODE_STANDARD: 2, MODE_OFFICE: 3, MODE_CODE: 3},
    "capture_window": {MODE_STANDARD: 3, MODE_CODE: 3},
    "capture_desktop": {MODE_STANDARD: 3},
    "ask_user": {MODE_STANDARD: 1, MODE_OFFICE: 1, MODE_CODE: 1},
    "todo_write": {MODE_STANDARD: 2, MODE_CODE: 2},
    "notify": {MODE_STANDARD: 3},
    "clipboard": {MODE_STANDARD: 2},
    "schedule": {MODE_STANDARD: 3},
    "get_time": {MODE_STANDARD: 1},
    "system_info": {MODE_STANDARD: 2},
}

__all__ = ["NEW_DESC_EN", "NEW_TOOL_KINDS", "NEW_TOOL_PARALLEL", "NEW_TOOLS", "TOOL_TAGS"]
