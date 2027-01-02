# -*- coding: utf-8 -*-
"""结构化 Git 工具：只读检查、提交、分支管理与公网浅克隆。

所有操作只接受工作区内的 cwd/dest；命令参数数组直传，不经过 shell。
不做 push / reset --hard / rebase / merge，也不保存或回显凭据。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from core import net
from core.paths import resolve_path
from core.panelhwinfo import decode_bytes
from tools_common import _clip, _err

MAX_GIT_OUTPUT = 12000
TIMEOUT = 30
CLONE_TIMEOUT = 180
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,100}$")


def _cwd(workspace: str, raw) -> Path:
    path = resolve_path(workspace, str(raw or "."), allow_outside=False)
    if not path.is_dir():
        raise ValueError("cwd 不是工作区内的目录")
    return path


def _run(cwd: Path, args: list[str], *, timeout: int = TIMEOUT,
         extra_env: dict[str, str] | None = None) -> tuple[int, str]:
    git = shutil.which("git")
    if not git:
        return 127, "未找到 git 可执行文件"
    env = dict(os.environ)
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat",
                "GIT_OPTIONAL_LOCKS": "0"})
    if extra_env:
        env.update(extra_env)
    try:
        proc = subprocess.run(
            [git, *args], cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return 124, "git 命令超时"
    except OSError as exc:
        return 126, f"git 启动失败：{type(exc).__name__}"
    return proc.returncode, _clip(decode_bytes(proc.stdout or b""), MAX_GIT_OUTPUT)


def _git_err(name: str, code: int, out: str):
    if code == 124:
        return _err(name, "git 命令超时", "缩小范围或稍后重试")
    return _err(name, out or f"git 失败（exit={code}）",
                "检查工作区是否是 git 仓库、路径是否在仓库内、参数是否正确")


def _paths(args: dict) -> list[str]:
    raw = args.get("paths") or args.get("files") or ()
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        raise ValueError("paths 必须是字符串或字符串数组")
    paths = [str(x) for x in raw if str(x)]
    if len(paths) > 100:
        raise ValueError("一次最多指定 100 个路径")
    return paths


def _tool_git_inspect(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    del level, web_ok
    name = "git_inspect"
    try:
        cwd = _cwd(workspace, (args or {}).get("cwd"))
        action = str((args or {}).get("action") or "status").strip().lower()
        a = args or {}
        if action == "status":
            cmd = ["status", "--short", "--branch"]
        elif action == "diff":
            cmd = ["diff"]
            if bool(a.get("staged")):
                cmd.append("--cached")
            if a.get("rev"):
                rev = str(a["rev"])
                if rev.startswith("-"):
                    return _err(name, "rev 不能以 - 开头", "给出 commit/branch 名称而非 git 选项")
                cmd.append(rev)
            paths = _paths(a)
            if paths:
                cmd.extend(["--", *paths])
        elif action == "log":
            try:
                limit = max(1, min(100, int(a.get("limit") or 20)))
            except (TypeError, ValueError):
                return _err(name, "limit 必须是 1..100 的整数")
            cmd = ["log", "--oneline", "--decorate", f"-n{limit}"]
            paths = _paths(a)
            if paths:
                cmd.extend(["--", *paths])
        elif action == "show":
            rev = str(a.get("rev") or "")
            if not rev or rev.startswith("-"):
                return _err(name, "show 需要 rev（不能以 - 开头）", "例如 HEAD 或某个 commit id")
            cmd = ["show", "--no-ext-diff", rev] if bool(a.get("patch")) else ["show", "--stat", "--no-ext-diff", rev]
        elif action == "branch":
            cmd = ["branch", "--list", "--no-color"]
        else:
            return _err(name, f"未知 action：{action}", "可用 status / diff / log / show / branch")
        code, out = _run(cwd, cmd + [])
        if code != 0:
            return _git_err(name, code, out)
        return out or "（无输出）"
    except PermissionError as exc:
        return _err(name, str(exc), "cwd 必须在工作区内")
    except ValueError as exc:
        return _err(name, str(exc), "检查 cwd / paths / action 参数")


def _tool_git_commit(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    del level, web_ok
    name = "git_commit"
    a = args or {}
    message = str(a.get("message") or "").strip()
    if not message:
        return _err(name, "message 不能为空", "给出一条提交说明")
    if len(message) > 2000:
        return _err(name, "message 过长（最多 2000 字符）")
    try:
        cwd = _cwd(workspace, a.get("cwd"))
        code, out = _run(cwd, ["status", "--short"])
        if code != 0:
            return _git_err(name, code, out)
        files = _paths(a)
        if bool(a.get("all")):
            code, out = _run(cwd, ["add", "-A"])
            if code != 0:
                return _git_err(name, code, out)
        elif files:
            code, out = _run(cwd, ["add", "--", *files])
            if code != 0:
                return _git_err(name, code, out)
        staged, staged_out = _run(cwd, ["diff", "--cached", "--quiet"])
        if staged == 0:
            return _err(name, "没有已暂存的变更可提交", "先指定 files/all，或检查是否确实有修改")
        if staged not in (1,):
            return _git_err(name, staged, staged_out)
        code, out = _run(cwd, ["commit", "-m", message])
        if code != 0:
            return _git_err(name, code, out)
        return out
    except PermissionError as exc:
        return _err(name, str(exc), "cwd/paths 必须在工作区内")
    except ValueError as exc:
        return _err(name, str(exc), "检查 cwd/files 参数")


def _valid_branch(name: str) -> bool:
    return bool(_BRANCH_RE.match(name)) and ".." not in name and "@{" not in name


def _tool_git_branch(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    del level, web_ok
    name = "git_branch"
    a = args or {}
    action = str(a.get("action") or "list").strip().lower()
    branch = str(a.get("name") or a.get("branch") or "").strip()
    try:
        cwd = _cwd(workspace, a.get("cwd"))
        if action == "list":
            code, out = _run(cwd, ["branch", "--list", "--no-color"])
            if code != 0:
                return _git_err(name, code, out)
            cur_code, current = _run(cwd, ["branch", "--show-current"])
            return (out or "（无分支）") + (f"\ncurrent: {current.strip()}" if cur_code == 0 else "")
        if not _valid_branch(branch):
            return _err(name, "分支名不合法", "只允许字母/数字/._-/，且不能包含 .. 或 @{")
        if action == "create":
            code, out = _run(cwd, ["switch", "-c", branch])
        elif action == "switch":
            code, out = _run(cwd, ["switch", branch])
        else:
            return _err(name, f"未知 action：{action}", "可用 list / create / switch；不做 merge/rebase/reset/push")
        if code != 0:
            return _git_err(name, code, out)
        return out or f"已切换到 {branch}"
    except PermissionError as exc:
        return _err(name, str(exc), "cwd 必须在工作区内")
    except ValueError as exc:
        return _err(name, str(exc), "检查 cwd/name 参数")


def _public_clone_url(raw: str) -> str:
    text = str(raw or "").strip()
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("git_clone 只允许 http/https 公网地址")
    if parts.username or parts.password:
        raise ValueError("URL 不能携带账号或口令")
    return net.safe_url(text)


def _tool_git_clone(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    del level, web_ok
    name = "git_clone"
    a = args or {}
    try:
        url = _public_clone_url(a.get("url") or "")
    except Exception as exc:  # noqa: BLE001
        return _err(name, str(exc), "只克隆公网仓库；凭据请由操作者通过安全存储配置")
    try:
        dest_raw = str(a.get("dest") or a.get("path") or "").strip()
        if not dest_raw:
            return _err(name, "dest 不能为空", "指定工作区内的目标目录")
        dest = resolve_path(workspace, dest_raw, allow_outside=False)
        if dest.exists():
            return _err(name, f"目标已存在：{dest_raw}", "换一个新目录，避免覆盖已有文件")
        try:
            depth = int(a.get("depth") or 1)
        except (TypeError, ValueError):
            depth = 1
        depth = max(1, min(10, depth))
        parent = dest.parent
        if not parent.is_dir():
            return _err(name, "目标父目录不存在", "先创建父目录或换一个已存在目录")
        code, out = _run(parent, ["clone", "--depth", str(depth), "--single-branch",
                                  "--no-recurse-submodules", url, str(dest)],
                         timeout=CLONE_TIMEOUT)
        if code != 0:
            return _git_err(name, code, out)
        return out + f"\n已克隆到：{dest_raw}"
    except PermissionError as exc:
        return _err(name, str(exc), "dest 必须在工作区内")
    except ValueError as exc:
        return _err(name, str(exc), "检查 dest/depth 参数")
