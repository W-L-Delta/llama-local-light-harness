"""本地模型的工具执行器（照 DSH 的权限分级做的简化版）。

权限分级（与模型适配档位无关）：
    off   关闭
    read  只读：list_dir / read_file / glob / grep / system_info / get_time / web_* / todo_write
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
本文件只保留：工具 schema（TOOLS）、权限分级、文件 / shell 工具与 run() 分发。

改这些模块时注意：跨模块调用一律写成 模块.名字()，测试的 mock.patch
打在符号的归属模块上；导入成裸名字再打补丁会静默失效。
"""
from __future__ import annotations

import fnmatch
import os
import platform
import re
import shutil
import sys
import tempfile
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from core import background_jobs
from core.fetch import web_fetch
from core.panelhwinfo import decode_bytes
from core.paths import inside, resolve_path
from core.platform import IS_WIN
from core.sandbox.contract import SANDBOX_TMP_PREFIX
# 这三个名字属于 tools 模块的对外表面：路由与 ctl/panelsess 通过
# A.local_tools.<name> / local_tools.<name> 调用，本文件内部并不使用。
from core.search import clear_search_cache, engine_status, web_search  # noqa: F401
from core.webconf import WEB, set_web_config  # noqa: F401

from tools_catalog import (
    BY_NAME,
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
    catalog,
    level_of,
    tier_catalog,
    tier_tool_names,
    tools_for,
)

def _resolve(workspace: str, rel: str, level: str) -> Path:
    return resolve_path(workspace, rel, allow_outside=level_of(level) >= LEVELS["full"])


def _resolve_inside(workspace: str, rel: str) -> Path:
    """永远只允许工作区内：move_file / delete_file 连 full 也不越界。"""
    return resolve_path(workspace, rel, allow_outside=False)


def _is_sandbox_tmp(path: Path, root: Path) -> bool:
    """路径是否落在沙箱内部临时目录里（任意层级）；这类目录不属于用户工作区。"""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return False
    return any(part.startswith(SANDBOX_TMP_PREFIX) for part in parts)


def _clip(text: str, limit: int = MAX_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…（已截断，共 {len(text)} 字符）"


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _tidy_shell(text: str) -> str:
    """shell 输出直接喂给模型太贵：去 ANSI、压空行、只留头尾。"""
    text = _ANSI_RE.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text).strip("\n")
    rows = text.splitlines()
    if len(rows) <= SHELL_HEAD + SHELL_TAIL:
        return "\n".join(rows)
    cut = len(rows) - SHELL_HEAD - SHELL_TAIL
    return "\n".join(rows[:SHELL_HEAD] + [f"…（中间省略 {cut} 行）"] + rows[-SHELL_TAIL:])


def _err(name: str, message: str, hint: str = "") -> dict:
    """工具失败统一结构：tool / error / hint。有 hint 模型才知道下一步怎么改。"""
    out = {"ok": False, "tool": name, "error": message}
    if hint:
        out["hint"] = hint
    return out


SHELL_TIMEOUT = 60


def _powershell_candidates() -> list[str]:
    """PowerShell 7 的常见安装位置（优先便携/本机安装，AppContainer 也能读到）。"""
    out: list[str] = []
    local_dirs: list[str] = []
    for key in ("TLH_HOST_LOCALAPPDATA", "LOCALAPPDATA"):
        value = os.environ.get(key) or ""
        if value and value not in local_dirs:
            local_dirs.append(value)
    for local in local_dirs:
        out.append(os.path.join(local, "Programs", "PowerShell", "7", "pwsh.exe"))
    program_dirs: list[str] = []
    for key in ("TLH_HOST_PROGRAMFILES", "ProgramFiles"):
        value = os.environ.get(key) or ""
        if value and value not in program_dirs:
            program_dirs.append(value)
    if not program_dirs:
        program_dirs.append(r"C:\Program Files")
    for program_files in program_dirs:
        out.append(os.path.join(program_files, "PowerShell", "7", "pwsh.exe"))
    return out


def _powershell_exe() -> str:
    """Windows 命令 shell：优先 PowerShell 7（pwsh），没有才回退 Windows PowerShell 5.1。

    `pwsh` 支持 `&&`、默认 UTF-8 输出等。MSIX/Store 安装的 pwsh 在沙箱 worker 的
    AppContainer 里读不到（WindowsApps 包目录/用户 alias 受限），所以先看本机
    便携版/Program Files 的固定路径；都不在再试 which；最后回退系统自带 powershell.exe。
    """
    if IS_WIN:
        for candidate in _powershell_candidates():
            if os.path.isfile(candidate):
                return candidate
        found = shutil.which("pwsh")
        if found:
            return found
    return "powershell.exe"


def _shell_argv(cmd: str) -> list[str]:
    """shell 工具的命令行（2026-12-22：Windows 优先 pwsh 7，回退 powershell.exe）。

    Windows：`<pwsh|powershell.exe> -NoProfile -NonInteractive -Command`（不加载 profile）。
    Linux：`bash --noprofile --norc -c`——不再用 `-lc` 登录 shell：避免每条命令都加载
    账户 profile（改 PATH/cwd、打印横幅、定义同名 shell 函数覆盖白名单里的程序）。
    PATH 用面板进程自己的环境（Windows 侧）；桌面入口启动若缺个人 bin，
    把目录写进 PATH 或用绝对路径。
    """
    if IS_WIN:
        return [_powershell_exe(), "-NoProfile", "-NonInteractive", "-Command", cmd]
    return ["bash", "--noprofile", "--norc", "-c", cmd]


def _run_shell(cmd: str, workspace: str) -> tuple[int, str, bool]:
    """跑 shell，输出重定向到临时文件再读。

    **不能用 capture_output（PIPE）**：Windows 上 subprocess.run 超时后是 kill 再
    communicate()，而那个 communicate 不带超时 —— 只要命令留下的孙进程还握着
    stdout 管道，就会一直等到它退出（实测 timeout=1 实际等了 8 秒）。真实命令里
    ``start /b``、``python -m http.server`` 这类都会留下这种子进程，结果是
    工具调用永久挂住、聊天页一直转圈。同项目 core/jobrunner.py 的 JobRunner 就是为这个坑改成写文件的。
    """
    argv = _shell_argv(cmd)
    fd, log_path = tempfile.mkstemp(prefix="llama-shell-", suffix=".log")
    os.close(fd)
    timed_out = False
    code = -1
    try:
        with open(log_path, "wb") as fh:
            proc = subprocess.Popen(
                argv, stdout=fh, stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW, cwd=workspace or None,
            )
        try:
            code = proc.wait(timeout=SHELL_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                code = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                code = -9
            timed_out = True
        try:
            # 子进程输出不保证是 UTF-8：中文 Windows 的 PowerShell/命令行按 cp936
            # 写管道，固定 utf-8 解码会把整段中文变成乱码。统一走 decode_bytes
            # （utf-8 → gbk 回退），编辑操作仍然严格只认 UTF-8（见 edit）。
            body = decode_bytes(Path(log_path).read_bytes())
        except OSError:
            body = ""
        return code, body, timed_out
    finally:
        try:
            os.unlink(log_path)
        except OSError:
            pass


# --------------------------------------------------------------------------
# 每个工具一个 handler：返回 str（成功输出，由 run() 统一 _clip）或 dict
# （_err(...) 错误；todo 返回 apply_action 的原始结构）。run() 只做鉴权与分发。
# --------------------------------------------------------------------------
def _tool_list_dir(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve(workspace, args.get("path") or ".", level)
    if not target.is_dir():
        return _err("list_dir", f"不是目录：{target}", "先用 list_dir 看上一级，或去掉路径里最后的文件名再试")
    entries = sorted((e for e in target.iterdir() if not e.name.startswith(SANDBOX_TMP_PREFIX)),
                     key=lambda x: (x.is_file(), x.name.lower()))
    lines = []
    for entry in entries[:400]:
        # 坏软链/无权限条目会让 stat() 抛 OSError：跳过它，不要让整次列举失败
        try:
            if entry.is_dir():
                lines.append(f"[dir]  {entry.name}/")
            else:
                lines.append(f"[file] {entry.name}  ({entry.stat().st_size} B)")
        except OSError:
            lines.append(f"[file] {entry.name}  (?)")
    if len(entries) > 400:
        lines.insert(0, f"共 {len(entries)} 项（只显示前 400）")
    return "\n".join(lines) or "（空目录）"


def _tool_read_file(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve(workspace, args.get("path") or "", level)
    if not target.is_file():
        return _err("read_file", f"文件不存在：{target}", "先用 glob 找文件名，或 list_dir 看看目录里有什么")
    if target.stat().st_size > MAX_READ_BYTES:
        return _err("read_file", f"文件太大（{target.stat().st_size} B），请用 grep 或分段读",
                    "用 grep 定位行号，再用 read_file 的 offset/limit 分段读")
    # 文件内容同样可能是中文 Windows 的 GBK/ANSI：统一 decode_bytes，
    # 避免读出来的汉字全变 U+FFFD（edit 仍然严格拒绝非 UTF-8，不会把文件写坏）。
    text = decode_bytes(target.read_bytes())
    offset = max(1, int(args.get("offset") or 1))
    limit = max(1, int(args.get("limit") or 400))
    rows = text.splitlines()
    chunk = rows[offset - 1: offset - 1 + limit]
    head = f"{target.name}（第 {offset}-{offset + len(chunk) - 1} 行，共 {len(rows)} 行）\n"
    tail_at = offset - 1 + len(chunk)
    if tail_at < len(rows):
        head += f"（还有 {len(rows) - tail_at} 行：用 offset={tail_at + 1} 继续）\n"
    return head + "\n".join(f"{offset + i:>5}| {ln}" for i, ln in enumerate(chunk))


def _tool_glob(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    root = _resolve(workspace, args.get("path") or ".", level)
    pattern = args.get("pattern") or "*"
    hits = sorted(str(p.relative_to(root)).replace("\\", "/") for p in root.rglob(pattern)
                  if p.is_file() and not _is_sandbox_tmp(p, root))
    if not hits:
        return "（没有匹配）"
    if len(hits) <= 400:
        return f"共 {len(hits)} 个文件\n" + "\n".join(hits)
    return f"共 {len(hits)} 个文件（只显示前 400）\n" + "\n".join(hits[:400])


def _tool_grep(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    root = _resolve(workspace, args.get("path") or ".", level)
    pattern = args.get("pattern") or ""
    include = args.get("include") or "*"
    try:
        rx = re.compile(pattern)
    except re.error as exc:
        return _err("grep", f"正则写错了：{exc}", "先搜普通关键字；括号、点、加号这类字符记得转义")
    hits, scanned = [], 0
    full = False
    for path in root.rglob("*"):
        if full:
            break
        if not path.is_file():
            continue
        if _is_sandbox_tmp(path, root):  # 沙箱内部 TEMP/HOME 不参与用户文件搜索
            continue
        if not inside(root, path):      # is_file() 会跟随符号链接
            continue
        if not fnmatch.fnmatch(path.name, include):
            continue
        try:
            if path.stat().st_size > MAX_READ_BYTES:
                continue
        except OSError:
            continue
        scanned += 1
        if scanned > 3000:
            break
        try:
            for n, line in enumerate(decode_bytes(path.read_bytes()).splitlines(), 1):
                if rx.search(line):
                    rel = str(path.relative_to(root)).replace("\\", "/")
                    hits.append(f"{rel}:{n}: {line.strip()[:200]}")
                    if len(hits) >= MAX_GREP_HITS:
                        full = True
                        break
        except OSError:
            continue
    if not hits:
        return f"（没有命中；扫描了 {scanned} 个文件）"
    extra = "（已达上限，缩小 pattern 或 include 再看）" if full else ""
    return f"命中 {len(hits)} 处，扫描 {scanned} 个文件{extra}\n" + "\n".join(hits)


def _tool_write_file(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve(workspace, args.get("path") or "", level)
    if target.is_dir():
        return _err("write_file", f"这是一个目录，需要给出带文件名的路径：{target}",
                    "整篇覆盖用 write_file，追加用 append=true")
    target.parent.mkdir(parents=True, exist_ok=True)
    content = args.get("content") or ""
    append = bool(args.get("append"))
    if append:
        last = ""
        if target.exists() and target.stat().st_size > 0:
            with target.open("rb") as fh:
                fh.seek(-1, 2)
                last = fh.read(1).decode("utf-8", "ignore")
        with target.open("a", encoding="utf-8") as fh:
            if last and last not in ("\n", "\r") and not content.startswith("\n"):
                fh.write("\n")
            fh.write(content)
        data = content.encode("utf-8")
        return f"已追加 {target}（{len(content.splitlines())} 行，{len(data)} 字节）"
    target.write_text(content, encoding="utf-8")
    data = content.encode("utf-8")
    return f"已写入 {target}（{len(content.splitlines())} 行，{len(data)} 字节）"


def _tool_apply_patch(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    from core.patch import PatchError, apply_unified, is_create_patch
    target = _resolve(workspace, args.get("path") or "", level)
    creating = not target.is_file()
    if creating and not is_create_patch(args.get("patch") or ""):
        return _err("apply_patch", f"文件不存在：{target}",
                    "新建空文件用 write_file；apply_patch 只在纯新增补丁（@@ -0,0 且只有 + 行）时建文件")
    if not creating and target.stat().st_size > MAX_READ_BYTES:
        return _err("apply_patch", "文件太大，apply_patch 只适合改文本", "用 write_file 或分段 edit_file")
    raw = target.read_bytes() if not creating else b""
    bom = (not creating) and raw.startswith(b"\xef\xbb\xbf")
    try:
        old = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _err("apply_patch", "文件不是 UTF-8，apply_patch 不转码以免写坏",
                    "这类文件请先转成 UTF-8，或用 run_command 处理")
    try:
        new = apply_unified(old, args.get("patch") or "")
    except PatchError as exc:
        return _err("apply_patch", f"补丁未应用：{exc}",
                    "检查 hunk 行号与上下文是否与当前文件一致（不要凭记忆写行号）")
    if new == old:
        return f"补丁未改变文件：{target}"
    # 按字节写：write_text 会把 \n 翻成 \r\n，而补丁结果可能已是 CRLF，
    # 翻译一次就会变成 \r\r\n（真实踩过，表现为每行后面多一个空行）。
    data = new.encode("utf-8")
    if creating and data and not data.endswith(b"\n"):
        data += b"\n"
    if bom:
        data = b"\xef\xbb\xbf" + data
    target.write_bytes(data)
    return f"已应用补丁：{target}（{len(new.splitlines())} 行）"


def _tool_todo_write(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    from core.todo import TodoError, apply_action
    try:
        # 返回 apply_action 的原始结构（含 items/version），不经 _clip 包装
        return apply_action(str(args.get("_conv") or ""),
                            args.get("action") or "list", args.get("items"),
                            args.get("base_version"))
    except TodoError as exc:
        return _err("todo_write", str(exc), "items 形如 [{text, done}]；action=set 覆盖、list 查看")


def _tool_edit_file(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve(workspace, args.get("path") or "", level)
    if not target.is_file():
        return _err("edit_file", f"文件不存在：{target}", "先用 glob 找文件名，或 list_dir 看看目录")
    old = args.get("old") or ""
    new = args.get("new") or ""
    # DATA-01：按字节编辑，绝不用 UTF-8 + errors="replace" 把整份文件重编码。
    # 只接受 UTF-8（可带 BOM）；非 UTF-8（GBK/ANSI 等）直接拒绝且原文件不动，
    # 否则汉字会全变成 EF BF BD、CRLF 也会被统一成 LF。替换只动目标那一处，
    # 其余字节（BOM、CRLF、正文）原样保留：BOM 在 UTF-8 里就是 U+FEFF，
    # 不剥掉它 —— read 工具会把 BOM 显示在首行，模型复制原文时能自然匹配，
    # 而 write 回编码时它仍是同一个 BOM，不会丢也不会多。
    raw = target.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return _err(
            "edit_file",
            f"文件不是 UTF-8 编码（第 {exc.start} 字节：{exc.reason}），"
            "edit_file 已拒绝修改：整份按 UTF-8 重写会把内容变成乱码",
            "先让用户把文件转成 UTF-8（如 iconv / 编辑器另存为 UTF-8），"
            "确认编码后再改；不要用 write_file 整篇覆盖非 UTF-8 文件",
        )
    # read 工具会把 CRLF 显示成 LF；模型复制的 old 通常是 LF。匹配时统一成 LF，
    # 写回时再恢复 CRLF——既让多行 old 能命中，又不把文件行尾改成 LF。
    crlf = "\r\n" in text
    match_text = text.replace("\r\n", "\n") if crlf else text
    match_old = old.replace("\r\n", "\n")
    match_new = new.replace("\r\n", "\n")
    hits = match_text.count(match_old) if match_old else 0
    if not match_old or hits != 1:
        return _err("edit_file", f"原文本需要唯一匹配，实际命中 {hits} 次",
                    "先用 read_file 读出精确原文（含缩进和标点）；命中多次就多带几行上下文")
    out_text = match_text.replace(match_old, match_new, 1)
    if crlf:
        out_text = out_text.replace("\n", "\r\n")
    target.write_bytes(out_text.encode("utf-8"))
    return f"已修改 {target}"


def _tool_delete_file(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve_inside(workspace, args.get("path") or "")
    if target.resolve() == Path(workspace).resolve():
        return _err("delete_file", "不能删除工作区根目录", "请给出工作区内要删除的文件或空目录")
    if target.is_dir():
        try:
            next(target.iterdir())
        except StopIteration:
            pass
        else:
            return _err("delete_file", f"目录不是空的，拒绝递归删除：{target}",
                        "先逐个删除里面的文件，或请用户手动处理")
        target.rmdir()
        return f"已删除空目录 {target}"
    if not target.is_file():
        return _err("delete_file", f"文件不存在：{target}", "先用 list_dir 看看目录里有什么")
    target.unlink()
    return f"已删除 {target}"


def _tool_move_file(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    src = _resolve_inside(workspace, args.get("path") or "")
    dst = _resolve_inside(workspace, args.get("destination") or "")
    if not src.exists():
        return _err("move_file", f"源路径不存在：{src}", "先用 list_dir 看看目录里有什么")
    if src.resolve() == Path(workspace).resolve():
        return _err("move_file", "不能移动工作区根目录", "请给出工作区内的源文件或子目录")
    if dst.exists():
        return _err("move_file", f"目标已存在：{dst}", "换一个不存在的目标路径，move_file 不覆盖已有内容")
    try:
        if src.is_dir() and dst.resolve().is_relative_to(src.resolve()):
            return _err("move_file", "不能把目录移动到它自己的子目录里", "换一个目标路径")
    except ValueError:
        pass
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return f"已移动 {src} → {dst}"


def _tool_web_search(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    return web_search(args.get("query") or "", args.get("count") or 5)


def _tool_web_fetch(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    return web_fetch(args.get("url") or "")


def _tool_run_command(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    cmd = args.get("command") or ""
    code, body, timed_out = _run_shell(cmd, workspace)
    if timed_out:
        return _err("run_command", f"命令超时（{SHELL_TIMEOUT} 秒）",
                    "把命令拆小；递归/管道类命令容易超时")
    out = f"exit={code}\n" + _tidy_shell(body)
    if code != 0:
        out += "\n提示：exit≠0 表示命令失败，先看上面的报错"
    return out


def _run_python(code: str, workspace: str) -> tuple[int, str, bool]:
    """执行 Python 片段：代码写临时 .py 文件，python -I 直接读文件，不经 shell 拼引号。"""
    fd, script_path = tempfile.mkstemp(prefix="llama-python-", suffix=".py")
    os.close(fd)
    fd2, log_path = tempfile.mkstemp(prefix="llama-python-", suffix=".log")
    os.close(fd2)
    timed_out = False
    code_rc = -1
    try:
        Path(script_path).write_text(str(code or ""), encoding="utf-8")
        argv = [sys.executable or "python", "-I", script_path]
        with open(log_path, "wb") as fh:
            proc = subprocess.Popen(
                argv, stdout=fh, stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW, cwd=workspace or None,
            )
        try:
            code_rc = proc.wait(timeout=SHELL_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                code_rc = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                code_rc = -9
            timed_out = True
        try:
            body = decode_bytes(Path(log_path).read_bytes())
        except OSError:
            body = ""
        return code_rc, body, timed_out
    finally:
        for path in (script_path, log_path):
            try:
                os.unlink(path)
            except OSError:
                pass


def _tool_run_python(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    code = args.get("code")
    if not isinstance(code, str) or not code.strip():
        return _err("run_python", "code 不能为空", "给一段完整的 Python 源码；用 print 输出结果")
    rc, body, timed_out = _run_python(code, workspace)
    if timed_out:
        return _err("run_python", f"代码超时（{SHELL_TIMEOUT} 秒）",
                    "把代码拆小；避免无限循环或长任务")
    out = f"exit={rc}\n" + _tidy_shell(body)
    if rc != 0:
        out += "\n提示：exit≠0 表示代码运行失败，先看上面的报错"
    return out


def _tool_system_info(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    lines = [
        f"OS: {platform.system()} {platform.release()} ({platform.machine()})",
        f"Python: {platform.python_version()}",
        f"CPU 逻辑核心: {os.cpu_count() or 0}",
    ]
    try:
        from core.tuning import hardware_snapshot
        hw = hardware_snapshot() or {}
    except Exception as exc:  # noqa: BLE001 - 探测不到硬件也要给 OS/CPU
        hw = {}
        lines.append(f"硬件探测: 不可用（{type(exc).__name__}）")
    if hw:
        lines.extend([
            f"GPU: {hw.get('gpu_name') or '未检测到'}",
            f"VRAM: total={int(hw.get('vram_total_mb') or 0)} MiB, "
            f"free~={int(hw.get('vram_free_mb') or 0)} MiB",
            f"RAM: total={float(hw.get('ram_total_gb') or 0):.1f} GB, "
            f"used={float(hw.get('ram_used_gb') or 0):.1f} GB",
            f"磁盘剩余: {float(hw.get('disk_free_gb') or 0):.1f} GB",
        ])
    return "\n".join(lines)


def _tool_get_time(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    now = datetime.now().astimezone()
    utc = now.astimezone(timezone.utc)
    return "\n".join([
        "本地时间: " + now.strftime("%Y-%m-%d %H:%M:%S %Z (UTC%z)"),
        "UTC: " + utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
    ])


def _tool_ask_user(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    return _err("ask_user", "当前环境没有交互界面，不能向用户提问",
                "请直接以文字回复用户，把问题写进最终回答并结束本轮")


def _tool_http_request(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    from core import net

    method = str(args.get("method") or "GET").strip().upper()
    if method not in net.HTTP_METHODS:
        return _err("http_request", f"method 只能是 {'/'.join(net.HTTP_METHODS)}：{method}",
                    "只开放 GET/POST/PUT/PATCH/DELETE")
    url = str(args.get("url") or "").strip()
    if not url:
        return _err("http_request", "url 不能为空", "给出一个 http/https 公网 URL")
    headers = args.get("headers")
    if headers is None:
        headers = {}
    if not isinstance(headers, dict):
        return _err("http_request", "headers 必须是字符串对象", '形如 {"Content-Type":"application/json"}')
    clean_headers = {}
    for key, value in headers.items():
        k = str(key or "").strip()
        v = str(value or "")
        if not k or not re.match(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$", k):
            return _err("http_request", f"header 名称不合法：{k!r}", "用标准 HTTP header 名称")
        if k.lower() in ("host", "content-length", "transfer-encoding", "connection"):
            return _err("http_request", f"不允许自定义 {k} header", "由 http_request 自己设置这些头")
        if any(ch in v for ch in "\r\n"):
            return _err("http_request", f"header {k} 的值包含换行", "header 值必须是单行字符串")
        if len(v) > 8192:
            return _err("http_request", f"header {k} 太长", "减少 header 长度")
        clean_headers[k] = v
    if len(clean_headers) > 32:
        return _err("http_request", "headers 太多（上限 32 个）", "只保留必要的请求头")
    has_body = "body" in args and args.get("body") is not None
    has_json = "json" in args and args.get("json") is not None
    if has_body and has_json:
        return _err("http_request", "body 和 json 只能给一个", "原始字符串用 body；JSON 用 json")
    body: bytes | None = None
    if has_json:
        try:
            import json as _json
            body = _json.dumps(args.get("json"), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            return _err("http_request", f"json 无法序列化：{exc}", "给合法的 JSON 对象或数组")
        clean_headers.setdefault("Content-Type", "application/json")
    elif has_body:
        raw_body = args.get("body")
        if not isinstance(raw_body, str):
            return _err("http_request", "body 必须是字符串", "JSON 请改用 json 参数")
        body = raw_body.encode("utf-8")
    if body is not None and len(body) > net.HTTP_MAX_REQUEST_BYTES:
        return _err("http_request", f"请求体太大（上限 {net.HTTP_MAX_REQUEST_BYTES} 字节）", "减少 body/json 体积")
    try:
        result = net.http_request(url, method=method, headers=clean_headers, body=body)
    except net.SSRFBlocked as exc:
        return _err("http_request", str(exc), "只允许访问公网 http/https 地址；localhost、内网和链路本地地址被禁止")
    except ValueError as exc:
        return _err("http_request", str(exc), "检查 URL 与方法；只支持 http/https 公网地址")
    return net.format_http_response(result)


def _tool_view_image(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    raw = str(args.get("path") or "").strip()
    if not raw:
        return _err("view_image", "缺少 path", "给出工作区内的图片路径，例如 screenshots/plot.png")
    target = _resolve(workspace, raw, level)
    if not target.is_file():
        return _err("view_image", f"文件不存在：{target}", "先用 list_dir / glob 找图片路径")
    try:
        from agent import attachments

        if target.stat().st_size > attachments.MAX_BYTES:
            return _err("view_image", f"图片太大（上限 {attachments.MAX_BYTES // (1 << 20)} MB）",
                        "先用外部工具压缩/缩小图片，再调用 view_image")
        attachments.cleanup()   # 过期附件回收不只依赖浏览器上传路径；view_image 也可能单独使用
        stored = attachments.save_bytes(target.name, target.read_bytes())
    except Exception as exc:  # noqa: BLE001 - AttachmentError / 读盘失败统一回工具错误
        return _err("view_image", str(exc), "只支持真实 PNG / JPEG / GIF / WebP 图片")
    return {"ok": True, "tool": "view_image", "images": [stored.id],
            "output": (f"已读取图片 {stored.name}（{stored.mime}，{stored.bytes} 字节，"
                       f"{target}）。图片会作为本轮工具结果的视觉输入交给当前模型；"
                       "请直接根据看到的图像内容回答后续问题。")}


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
}


def run(name: str, args: dict, level: str, workspace: str, web_ok: bool | None = None) -> dict:
    """执行一个工具。

    分发：HANDLERS[name] 负责具体工具，本函数只做未知工具/权限检查、异常兜底与结果包装。
    ``web_ok`` 仅为旧调用签名保留，联网开关已移除（是否可用只看档位/权限）。
    """
    meta = BY_NAME.get(name)
    if meta is None and name == "run_command_bg":
        meta = {"level": "full", "approval": False}   # 内部：后台任务线程交给沙箱 worker
    if not meta:
        return _err(name, f"未知工具：{name}", "可用工具见系统提示词里的 tools 列表")
    if level_of(meta["level"]) > level_of(level):
        return _err(name, f"权限不足：{name} 需要 {meta['level']} 级别，当前 {level}",
                    f"请用户把控制台的工具权限调到「{meta['level']}」或更高；只读需求用 list_dir/read_file/grep 就够")

    args = args or {}
    t0 = time.time()
    handler = HANDLERS.get(name)
    try:
        if handler is None:
            return _err(name, f"未实现：{name}")
        result = handler(args, workspace, level, web_ok)
        if isinstance(result, dict):
            # _err(...) 原样返回；todo 的 apply_action 结果也不包装（与旧行为一致）
            return result
        return {"ok": True, "tool": name, "output": _clip(result),
                "elapsed": round(time.time() - t0, 2)}
    except PermissionError as exc:
        return _err(name, str(exc), "路径越界：工作区外的路径需要 full 权限，或改用工作区内的相对路径")
    except subprocess.TimeoutExpired:
        return _err(name, f"命令超时（{SHELL_TIMEOUT} 秒）", "把命令拆小；递归/管道类命令容易超时")
    except Exception as exc:  # noqa: BLE001
        return _err(name, f"{type(exc).__name__}: {exc}", "看看参数类型对不对；不确定就先 list_dir/read_file 探一下")
