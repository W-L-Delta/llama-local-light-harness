"""命令 / 系统 / 网络类工具：shell、run_python、系统信息、时间、提问、HTTP、联网与待办。

与门面 tools.py 之间可被测试替换的名字（IS_WIN、SHELL_TIMEOUT、_powershell_candidates、
_powershell_exe、_shell_argv、_run_shell、_run_python、web_search、web_fetch）统一经
tools_common._facade() 动态取用，不要在模块顶部提前绑定，否则 mock.patch("tools.X") 失效。
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from core.panelhwinfo import decode_bytes
from tools_catalog import CREATE_NO_WINDOW, SHELL_HEAD, SHELL_TAIL

from tools_common import _err, _facade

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


SHELL_TIMEOUT = 60


def _stop_requested(should_stop) -> bool:
    """可选取消回调：没传/探测失败都按未取消（不能因为回调异常拖垮工具）。"""
    if not callable(should_stop):
        return False
    try:
        return bool(should_stop())
    except Exception:  # noqa: BLE001
        return False


def _kill_process_tree(proc) -> None:
    """终止工具子进程：Windows 连子孙一起，POSIX 杀直接子进程，失败再 proc.kill()。"""
    if proc.poll() is None and _facade().IS_WIN:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=5,
                           creationflags=CREATE_NO_WINDOW)
        except Exception:  # noqa: BLE001 - taskkill 不可用/超时就退回 kill()
            pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


def _wait_process(proc, timeout: float, should_stop=None) -> tuple[int, bool]:
    """等子进程结束，返回 (exit_code, timed_out)。

    有取消回调时每 0.1 秒轮询一次：取消就杀进程树并返回（timed_out=False）；
    无回调时保持原来的 proc.wait(timeout) 快路径。真正超时同样先杀进程树。
    """
    if should_stop is None:
        try:
            return int(proc.wait(timeout=timeout)), False
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc)
            try:
                return int(proc.wait(timeout=5)), True
            except subprocess.TimeoutExpired:
                return -9, True
    deadline = time.monotonic() + float(timeout)
    while True:
        if _stop_requested(should_stop):
            _kill_process_tree(proc)
            try:
                return int(proc.wait(timeout=5)), False
            except subprocess.TimeoutExpired:
                return -9, False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _kill_process_tree(proc)
            try:
                return int(proc.wait(timeout=5)), True
            except subprocess.TimeoutExpired:
                return -9, True
        try:
            return int(proc.wait(timeout=min(0.1, remaining))), False
        except subprocess.TimeoutExpired:
            continue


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
    AppContainer 里读不到（WindowsApps 包目录/账户 alias 受限），所以先看本机
    便携版/Program Files 的固定路径；都不在再试 which；最后回退系统自带 powershell.exe。
    """
    facade = _facade()
    if facade.IS_WIN:
        for candidate in facade._powershell_candidates():
            if os.path.isfile(candidate):
                return candidate
        found = shutil.which("pwsh")
        if found:
            return found
    return "powershell.exe"


def _shell_argv(cmd: str) -> list[str]:
    """shell 工具的命令行（Windows 优先 pwsh 7，回退 powershell.exe）。

    Windows：`<pwsh|powershell.exe> -NoProfile -NonInteractive -Command`（不加载 profile）。
    Linux：`bash --noprofile --norc -c`——不再用 `-lc` 登录 shell：避免每条命令都加载
    账户 profile（改 PATH/cwd、打印横幅、定义同名 shell 函数覆盖白名单里的程序）。
    PATH 用面板进程自己的环境（Windows 侧）；桌面入口启动若缺个人 bin，
    把目录写进 PATH 或用绝对路径。
    """
    facade = _facade()
    if facade.IS_WIN:
        return [facade._powershell_exe(), "-NoProfile", "-NonInteractive", "-Command", cmd]
    return ["bash", "--noprofile", "--norc", "-c", cmd]


def _run_shell(cmd: str, workspace: str, *, should_stop=None,
               cwd: str | None = None, timeout: float | None = None) -> tuple[int, str, bool]:
    """跑 shell，输出重定向到临时文件再读。

    可选 cwd/timeout 给 run_tests 用（必须已在 ctl 校验在工作区内）；不传时与原行为一致
    （cwd=workspace、超时=facade.SHELL_TIMEOUT）。

    **不能用 capture_output（PIPE）**：Windows 上 subprocess.run 超时后是 kill 再
    communicate()，而那个 communicate 不带超时 —— 只要命令留下的孙进程还握着
    stdout 管道，就会一直等到它退出（实测 timeout=1 实际等了 8 秒）。真实命令里
    ``start /b``、``python -m http.server`` 这类都会留下这种子进程，结果是
    工具调用永久挂住、聊天页一直转圈。同项目 core/jobrunner.py 的 JobRunner 就是为这个坑改成写文件的。
    """
    facade = _facade()
    argv = facade._shell_argv(cmd)
    fd, log_path = tempfile.mkstemp(prefix="llama-shell-", suffix=".log")
    os.close(fd)
    timed_out = False
    code = -1
    try:
        with open(log_path, "wb") as fh:
            proc = subprocess.Popen(
                argv, stdout=fh, stderr=subprocess.STDOUT,
                creationflags=CREATE_NO_WINDOW, cwd=cwd or workspace or None,
            )
        code, timed_out = _wait_process(
            proc, facade.SHELL_TIMEOUT if timeout is None else float(timeout), should_stop)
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


def _tool_todo_write(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    from core.todo import TodoError, apply_action
    try:
        # 返回 apply_action 的原始结构（含 items/version），不经 _clip 包装
        return apply_action(str(args.get("_conv") or ""),
                            args.get("action") or "list", args.get("items"),
                            args.get("base_version"))
    except TodoError as exc:
        return _err("todo_write", str(exc), "items 形如 [{text, done}]；action=set 覆盖、list 查看")


def _tool_web_search(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    return _facade().web_search(args.get("query") or "", args.get("count") or 5)


def _tool_web_fetch(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    return _facade().web_fetch(args.get("url") or "")


def _tool_run_command(args: dict, workspace: str, level: str, web_ok: bool | None = None,
                      should_stop=None):
    facade = _facade()
    cmd = args.get("command") or ""
    if callable(should_stop):
        code, body, timed_out = facade._run_shell(cmd, workspace, should_stop=should_stop)
    else:
        code, body, timed_out = facade._run_shell(cmd, workspace)
    if _stop_requested(should_stop):
        return _err("run_command", "已取消", "操作者停止了本轮，命令已被终止")
    if timed_out:
        return _err("run_command", f"命令超时（{facade.SHELL_TIMEOUT} 秒）",
                    "把命令拆小；递归/管道类命令容易超时")
    out = f"exit={code}\n" + _tidy_shell(body)
    if code != 0:
        out += "\n提示：exit≠0 表示命令失败，先看上面的报错"
    return out


def _run_python(code: str, workspace: str, *, should_stop=None) -> tuple[int, str, bool]:
    """执行 Python 片段：代码写临时 .py 文件，python -I 直接读文件，不经 shell 拼引号。"""
    facade = _facade()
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
        code_rc, timed_out = _wait_process(proc, facade.SHELL_TIMEOUT, should_stop)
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


def _tool_run_python(args: dict, workspace: str, level: str, web_ok: bool | None = None,
                     should_stop=None):
    facade = _facade()
    code = args.get("code")
    if not isinstance(code, str) or not code.strip():
        return _err("run_python", "code 不能为空", "给一段完整的 Python 源码；用 print 输出结果")
    if callable(should_stop):
        rc, body, timed_out = facade._run_python(code, workspace, should_stop=should_stop)
    else:
        rc, body, timed_out = facade._run_python(code, workspace)
    if _stop_requested(should_stop):
        return _err("run_python", "已取消", "操作者停止了本轮，代码已被终止")
    if timed_out:
        return _err("run_python", f"代码超时（{facade.SHELL_TIMEOUT} 秒）",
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
    return _err("ask_user", "当前环境没有交互界面，不能向操作者提问",
                "请直接以文字回复操作者，把问题写进最终回答并结束本轮")


def _tool_recall_context(args: dict, workspace: str, level: str, web_ok: bool | None = None):
    """recall_context 只在会话执行链路（agent.executor）里特判；直接 tools.run 没有会话上下文。"""
    return _err("recall_context", "需在会话上下文中使用，不能脱离会话直接调用",
                "请在聊天/agent 回合内调用；归档 ref 只属于当前会话")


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
