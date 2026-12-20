"""本地模型的工具执行器（照 DSH 的权限分级做的简化版）。

分级：
    off   关闭
    read  只读：list / read / glob / grep
    write 工作区写入：+ write / edit / delete（路径必须在工作区内）
    full  完全访问：+ shell 命令，且允许访问工作区外的路径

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
import re
import tempfile
import subprocess
import time
from pathlib import Path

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
    tools_for,
)

def _resolve(workspace: str, rel: str, level: str) -> Path:
    return resolve_path(workspace, rel, allow_outside=level_of(level) >= LEVELS["full"])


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


def _shell_argv(cmd: str) -> list[str]:
    """shell 工具的命令行（2026-12-14 审计收口）。

    Windows：`powershell.exe -NoProfile -NonInteractive`（不加载 profile）。
    Linux：`bash --noprofile --norc -c`——不再用 `-lc` 登录 shell：避免每条命令都加载
    账户 profile（改 PATH/cwd、打印横幅、定义同名 shell 函数覆盖白名单里的程序）。
    PATH 用面板进程自己的环境（与 Windows 侧一致）；桌面入口启动若缺个人 bin，
    把目录写进 PATH 或用绝对路径。
    """
    if IS_WIN:
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd]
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
def _tool_list(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve(workspace, args.get("path") or ".", level)
    if not target.is_dir():
        return _err("list", f"不是目录：{target}", "先 list 它的上一级，或去掉路径里最后的文件名再试")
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


def _tool_read(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve(workspace, args.get("path") or "", level)
    if not target.is_file():
        return _err("read", f"文件不存在：{target}", "先用 glob 找文件名，或 list 看看目录里有什么")
    if target.stat().st_size > MAX_READ_BYTES:
        return _err("read", f"文件太大（{target.stat().st_size} B），请用 grep 或分段读",
                    "用 grep 定位行号，再用 read 的 offset/limit 分段读")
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


def _tool_write(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve(workspace, args.get("path") or "", level)
    if target.is_dir():
        return _err("write", f"这是一个目录，需要给出带文件名的路径：{target}",
                    "整篇覆盖用 write，追加用 append=true")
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
        return f"已追加 {target}（{len(content)} 字符）"
    target.write_text(content, encoding="utf-8")
    return f"已写入 {target}（{len(content)} 字符）"


def _tool_apply_patch(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    from core.patch import PatchError, apply_unified, is_create_patch
    target = _resolve(workspace, args.get("path") or "", level)
    creating = not target.is_file()
    if creating and not is_create_patch(args.get("patch") or ""):
        return _err("apply_patch", f"文件不存在：{target}",
                    "新建空文件用 write；apply_patch 只在纯新增补丁（@@ -0,0 且只有 + 行）时建文件")
    if not creating and target.stat().st_size > MAX_READ_BYTES:
        return _err("apply_patch", "文件太大，apply_patch 只适合改文本", "用 write 或分段 edit")
    raw = target.read_bytes() if not creating else b""
    bom = (not creating) and raw.startswith(b"\xef\xbb\xbf")
    try:
        old = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _err("apply_patch", "文件不是 UTF-8，apply_patch 不转码以免写坏",
                    "这类文件请先转成 UTF-8，或用 shell 处理")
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


def _tool_todo(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    from core.todo import TodoError, apply_action
    try:
        # 返回 apply_action 的原始结构（含 items/version），不经 _clip 包装
        return apply_action(str(args.get("_conv") or ""),
                            args.get("action") or "list", args.get("items"),
                            args.get("base_version"))
    except TodoError as exc:
        return _err("todo", str(exc), "items 形如 [{text, done}]；action=set 覆盖、list 查看")


def _tool_edit(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve(workspace, args.get("path") or "", level)
    if not target.is_file():
        return _err("edit", f"文件不存在：{target}", "先用 glob 找文件名，或 list 看看目录")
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
            "edit",
            f"文件不是 UTF-8 编码（第 {exc.start} 字节：{exc.reason}），"
            "edit 已拒绝修改：整份按 UTF-8 重写会把内容变成乱码",
            "先让用户把文件转成 UTF-8（如 iconv / 编辑器另存为 UTF-8），"
            "确认编码后再改；不要用 write 整篇覆盖非 UTF-8 文件",
        )
    # read 工具会把 CRLF 显示成 LF；模型复制的 old 通常是 LF。匹配时统一成 LF，
    # 写回时再恢复 CRLF——既让多行 old 能命中，又不把文件行尾改成 LF。
    crlf = "\r\n" in text
    match_text = text.replace("\r\n", "\n") if crlf else text
    match_old = old.replace("\r\n", "\n")
    match_new = new.replace("\r\n", "\n")
    hits = match_text.count(match_old) if match_old else 0
    if not match_old or hits != 1:
        return _err("edit", f"原文本需要唯一匹配，实际命中 {hits} 次",
                    "先 read 出来精确复制原文（含缩进和标点）；命中多次就多带几行上下文")
    out_text = match_text.replace(match_old, match_new, 1)
    if crlf:
        out_text = out_text.replace("\n", "\r\n")
    target.write_bytes(out_text.encode("utf-8"))
    return f"已修改 {target}"


def _tool_delete(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    target = _resolve(workspace, args.get("path") or "", level)
    if not target.is_file():
        return _err("delete", f"只删文件，且必须存在：{target}", "删目录请让用户手动处理")
    target.unlink()
    return f"已删除 {target}"


def _tool_web_search(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    if not (web_ok if web_ok is not None else WEB.get("enabled")):
        return _err("web_search", "联网未开启（这张卡没开联网，[web] enabled 也是 false）",
                    "请用户在控制台这张卡里打开联网，或把全局联网开关打开")
    return web_search(args.get("query") or "", args.get("count") or 5)


def _tool_web_fetch(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    if not (web_ok if web_ok is not None else WEB.get("enabled")):
        return _err("web_fetch", "联网未开启（这张卡没开联网，[web] enabled 也是 false）",
                    "请用户在控制台这张卡里打开联网，或把全局联网开关打开")
    return web_fetch(args.get("url") or "")


def _tool_shell(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    cmd = args.get("command") or ""
    code, body, timed_out = _run_shell(cmd, workspace)
    if timed_out:
        return _err("shell", f"命令超时（{SHELL_TIMEOUT} 秒）",
                    "把命令拆小；递归/管道类命令容易超时")
    out = f"exit={code}\n" + _tidy_shell(body)
    if code != 0:
        out += "\n提示：exit≠0 表示命令失败，先看上面的报错"
    return out


HANDLERS = {
    "list": _tool_list, "read": _tool_read, "glob": _tool_glob, "grep": _tool_grep,
    "write": _tool_write, "apply_patch": _tool_apply_patch, "todo": _tool_todo,
    "edit": _tool_edit, "delete": _tool_delete,
    "web_search": _tool_web_search, "web_fetch": _tool_web_fetch, "shell": _tool_shell,
}


def run(name: str, args: dict, level: str, workspace: str, web_ok: bool | None = None) -> dict:
    """执行一个工具。

    ``web_ok``：这次调用所在模型卡是否允许联网。None = 用全局 [web] enabled。
    卡上显式开了联网时，即使全局总开关是关的也放行（全局只是默认值）。
    分发：HANDLERS[name] 负责具体工具，本函数只做未知工具/权限检查、异常兜底与结果包装。
    """
    meta = BY_NAME.get(name)
    if not meta:
        return _err(name, f"未知工具：{name}", "可用工具见系统提示词里的 tools 列表")
    if level_of(meta["level"]) > level_of(level):
        return _err(name, f"权限不足：{name} 需要 {meta['level']} 级别，当前 {level}",
                    f"请用户把控制台的工具权限调到「{meta['level']}」或更高；只读需求用 list/read/grep 就够")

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
        return _err(name, f"{type(exc).__name__}: {exc}", "看看参数类型对不对；不确定就先 list/read 探一下")
