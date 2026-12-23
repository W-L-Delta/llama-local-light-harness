"""面板进程基础：本地 HTTP JSON 客户端、面板存活探测、PID 存活。"""
from __future__ import annotations

import ctypes
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

from core.panelpaths import IS_WIN, log
from core.systemd import systemd_scope, unit_state  # noqa: F401  （兼容旧导入）

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_TOKEN_QUERY_RE = re.compile(r"(?i)([?&]token=)[^&#]*")


def redact_url(url: str) -> str:
    """日志脱敏：URL query 里的 token 值替换为 ***（不改真正打开的地址）。"""
    return _TOKEN_QUERY_RE.sub(r"\1***", str(url or ""))

def panel_running(host: str, port: int) -> bool:
    """面板是否在跑。

    用 /api/ping 而不是 /api/state：后者冷启动要跑 nvidia-smi、读 GGUF 头，
    1.5 秒超时经常误判成「没起来」，于是重复拉起一个面板。

    AUTH-01：配了 [panel] token 时，旧版/其它入口的 /api/ping 可能回 401/403。
    能回 HTTP 状态码就说明 HTTP 服务在监听，这两种状态码也要算「存活」，
    否则桌面入口会误判面板没跑、重复拉起。
    """
    try:
        data = http_json(f"http://127.0.0.1:{port}/api/ping", 1.5)
        return isinstance(data, dict) and bool(data.get("ok"))
    except urllib.error.HTTPError as exc:
        return int(getattr(exc, "code", 0) or 0) in (401, 403)
    except Exception:  # noqa: BLE001
        return False

def open_browser(url: str) -> None:
    try:
        import webbrowser
        webbrowser.open(url)
        log(f"已请求浏览器打开: {redact_url(url)}")
    except Exception as exc:  # noqa: BLE001
        log(f"打开浏览器失败: {redact_url(str(exc))}")


def http_json(url: str, timeout: float = 2.0, payload=None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with _OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))

def pid_alive(pid: int) -> bool:
    if not pid:
        return False
    if not IS_WIN:
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False
        except Exception:
            return False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        return bool(ok) and code.value == STILL_ACTIVE
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _read_comm(pid: int) -> str:
    """Linux 上的进程名（/proc/<pid>/comm）；读不到返回空串。"""
    try:
        return Path(f"/proc/{int(pid)}/comm").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def pid_is_llama_server(pid: int) -> bool:
    """PID 文件可能是上次运行的残留：只认「活着、且确实是 llama-server」的 PID。

    PID 会被复用：旧文件里的号被别的进程接走后，拿那个进程的显存/启动时间当实例的
    数据，据此再塞一个模型就会 OOM（Linux 实测出现过 PID=10979 而真服务是 6581）。
    Windows 侧拿不到可靠的进程名映射，只做存活检查（docstring 已声明这是平台限制）。
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0 or not pid_alive(pid):
        return False
    if IS_WIN:
        return True
    return _read_comm(pid).lower().startswith("llama-server")


