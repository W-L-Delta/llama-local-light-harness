# -*- coding: utf-8 -*-
"""应用内通知队列 + best-effort 系统通知（notify 工具的底层）。

- 待展示队列：``panelpaths.DATA_DIR / "notifications.json"``，结构
  ``{"v": 1, "items": [{id, conv, title, message, at}]}``（at 为 Unix 秒）。
  每个会话最多保留 50 条，整份队列最多 500 条；读改写经 core.atomicfile 加锁。
- ``notify()``：校验 → 限频（每会话 10 秒 1 条、每分钟 4 条）→ 入队 → 在 daemon
  线程里 best-effort 调 ``system_notify``；系统通知失败/超时不影响入队。
- ``pop_pending(conv)``：按入队先后取出并清空某会话的待展示通知（其它会话不受影响），
  供 panel 的 ``GET /api/notifications?conv=`` 使用。

测试请 patch ``notifications.system_notify``（避免真弹窗）与 ``notifications._now``
（控制限频时钟）；队列位置由 ``panelpaths.DATA_DIR`` 决定，可在测试里 patch。
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from core import panelpaths
from core.atomicfile import update_json

DEFAULT_TITLE = "TL Harness"
MAX_TITLE = 80
MAX_MESSAGE = 500
MAX_PENDING_PER_CONV = 50
MAX_PENDING_TOTAL = 500
RATE_MIN_GAP = 10.0       # 同一会话两次通知的最小间隔（秒）
RATE_WINDOW = 60.0        # 每分钟窗口（秒）
RATE_MAX_PER_MINUTE = 4   # 同一会话每分钟最多条数
SYSTEM_TIMEOUT = 5        # 系统通知子进程超时（秒）
NOTIFY_FILE = "notifications.json"
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_RATE_LOCK = threading.Lock()
_RATE: dict[str, list[float]] = {}     # conv -> 最近发送时间（秒）
_THREADS_LOCK = threading.Lock()
_SYSTEM_THREADS: list[threading.Thread] = []


class NotifyError(ValueError):
    """通知参数不合法 / 触发限频 / 队列写入失败；``hint`` 给工具层拼错误提示。"""

    def __init__(self, message: str, hint: str = "", retry_after: float = 0.0):
        super().__init__(message)
        self.hint = hint
        self.retry_after = float(retry_after or 0.0)


def _now() -> float:
    """当前 Unix 秒；测试 patch 这个函数即可控制限频时钟。"""
    return time.time()


def queue_path() -> Path:
    """待展示队列文件（动态读 panelpaths.DATA_DIR，测试 patch 后立即生效）。"""
    return Path(panelpaths.DATA_DIR) / NOTIFY_FILE


# ---------------------------------------------------------------------------
# 队列：校验 / 入队 / 取出 / 查看
# ---------------------------------------------------------------------------
def normalize(conv: str, title: str | None, message: Any) -> tuple[str, str, str]:
    """校验并归一化 (conv, title, message)；不合法抛 NotifyError。"""
    cid = str(conv or "").strip()
    if not cid:
        raise NotifyError("缺少会话标识（_conv），无法发送通知",
                          "会话 id 由面板注入；直接调用工具时请带 _conv 参数")
    if not isinstance(message, str):
        raise NotifyError("message 必须是字符串", "例如 message=\"长任务已完成\"")
    body = message.strip()
    if not body:
        raise NotifyError("message 不能为空", "给出 1–500 字的提醒正文")
    if len(body) > MAX_MESSAGE:
        raise NotifyError(f"message 太长（{len(body)} 字，上限 {MAX_MESSAGE} 字）",
                          "精简到 500 字以内再发；细节可以留在回复里")
    if title is None:
        head = DEFAULT_TITLE
    elif not isinstance(title, str):
        raise NotifyError("title 必须是字符串", "标题最多 80 字，例如 title=\"构建完成\"")
    else:
        head = title.strip() or DEFAULT_TITLE
    if len(head) > MAX_TITLE:
        raise NotifyError(f"title 太长（{len(head)} 字，上限 {MAX_TITLE} 字）",
                          "把标题精简到 80 字以内")
    return cid, head, body


def _items_of(data: Any) -> list[dict]:
    raw = data.get("items") if isinstance(data, dict) else None
    return [dict(item) for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _trim_pending(items: list[dict]) -> list[dict]:
    """每会话只留最新 50 条、整份队列只留最新 500 条（保留入队先后顺序）。"""
    kept: list[dict] = []
    per_conv: dict[str, int] = {}
    for item in reversed(items):
        conv = str(item.get("conv") or "")
        if per_conv.get(conv, 0) >= MAX_PENDING_PER_CONV:
            continue
        per_conv[conv] = per_conv.get(conv, 0) + 1
        kept.append(item)
    kept.reverse()
    return kept[-MAX_PENDING_TOTAL:]


def enqueue(conv: str, title: str | None, message: str, *, at: int | None = None) -> dict:
    """校验后追加进待展示队列并返回条目（不限频；工具入口 notify() 负责限频）。"""
    cid, head, body = normalize(conv, title, message)
    when = int(_now() if at is None else at)
    item = {"id": f"nt-{when}-{uuid.uuid4().hex[:8]}", "conv": cid,
            "title": head, "message": body, "at": when}

    def mutate(data: dict) -> None:
        items = _items_of(data)
        items.append(item)
        data["v"] = 1
        data["items"] = _trim_pending(items)

    update_json(queue_path(), mutate, default={"v": 1, "items": []})
    return dict(item)


def pop_pending(conv: str, limit: int | None = None) -> list[dict]:
    """取出并移除某会话的待展示通知（按入队先后返回）；limit 可选截断。"""
    cid = str(conv or "").strip()
    if not cid:
        return []
    cap = None if limit is None else max(0, int(limit))
    if cap == 0:
        return []
    if not pending(cid):
        # 空闲轮询（聊天页每几秒 GET 一次）不写盘、不创建文件；有货才进读改写锁
        return []
    taken: list[dict] = []

    def mutate(data: dict) -> None:
        keep: list[dict] = []
        for item in _items_of(data):
            if str(item.get("conv") or "") == cid and (cap is None or len(taken) < cap):
                taken.append(dict(item))
            else:
                keep.append(item)
        data["v"] = 1
        data["items"] = keep

    update_json(queue_path(), mutate, default={"v": 1, "items": []})
    return taken


def pending(conv: str) -> list[dict]:
    """只读查看某会话的待展示通知（不取出；测试/调试用）。"""
    cid = str(conv or "").strip()
    if not cid:
        return []
    try:
        data = json.loads(queue_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [item for item in _items_of(data) if str(item.get("conv") or "") == cid]


# ---------------------------------------------------------------------------
# 限频（内存状态，按会话隔离；进程重启后清零）
# ---------------------------------------------------------------------------
def _claim_rate(conv: str, when: float) -> float:
    """原子地「检查并占用」一个发送额度；成功返回 0，被限频返回还需等待秒数。"""
    with _RATE_LOCK:
        if len(_RATE) > 256:
            for key in list(_RATE):
                fresh = [t for t in _RATE[key] if when - t < RATE_WINDOW]
                if fresh:
                    _RATE[key] = fresh
                else:
                    _RATE.pop(key, None)
        recent = [t for t in _RATE.get(conv, []) if when - t < RATE_WINDOW]
        wait = 0.0
        if recent:
            wait = max(wait, RATE_MIN_GAP - (when - max(recent)))
            if len(recent) >= RATE_MAX_PER_MINUTE:
                wait = max(wait, RATE_WINDOW - (when - min(recent)))
        if wait > 0:
            _RATE[conv] = recent
            return wait
        recent.append(when)
        _RATE[conv] = recent
        return 0.0


def _release_rate(conv: str, when: float) -> None:
    """入队失败时归还刚占用的额度（避免操作者重试还要白等 10 秒）。"""
    with _RATE_LOCK:
        times = _RATE.get(conv)
        if times:
            try:
                times.remove(when)
            except ValueError:
                pass
            if not times:
                _RATE.pop(conv, None)


def rate_limit_remaining(conv: str, now: float | None = None) -> float:
    """只读查询：该会话现在再发一条还需等待多少秒（0 表示可以发）。"""
    cid = str(conv or "").strip()
    if not cid:
        return 0.0
    when = _now() if now is None else float(now)
    with _RATE_LOCK:
        recent = [t for t in _RATE.get(cid, []) if when - t < RATE_WINDOW]
    wait = 0.0
    if recent:
        wait = max(wait, RATE_MIN_GAP - (when - max(recent)))
        if len(recent) >= RATE_MAX_PER_MINUTE:
            wait = max(wait, RATE_WINDOW - (when - min(recent)))
    return max(0.0, round(wait, 3))


def reset_rate_limit(conv: str | None = None) -> None:
    """清空限频状态（全部或指定会话）；测试用。"""
    with _RATE_LOCK:
        if conv is None:
            _RATE.clear()
        else:
            _RATE.pop(str(conv or "").strip(), None)


# ---------------------------------------------------------------------------
# 系统通知（best-effort）
# ---------------------------------------------------------------------------
def _windows_balloon_argv() -> list[str] | None:
    """Windows：PowerShell 隐藏窗口 + WinForms NotifyIcon 气泡；文本走环境变量避免注入。"""
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        return None
    script = (
        "Add-Type -AssemblyName System.Windows.Forms;"
        "Add-Type -AssemblyName System.Drawing;"
        "$n = New-Object System.Windows.Forms.NotifyIcon;"
        "$n.Icon = [System.Drawing.SystemIcons]::Information;"
        "$n.BalloonTipTitle = $env:TLH_NOTIFY_TITLE;"
        "$n.BalloonTipText = $env:TLH_NOTIFY_MESSAGE;"
        "$n.BalloonTipIcon = [System.Windows.Forms.ToolTipIcon]::Info;"
        "$n.Visible = $true;"
        "$n.ShowBalloonTip(5000);"
        "Start-Sleep -Milliseconds 1200;"
        "$n.Dispose();"
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return [exe, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
            "-EncodedCommand", encoded]


def _system_argv(title: str, message: str) -> list[str] | None:
    """按平台拼系统通知命令；找不到对应命令返回 None（不当作错误）。"""
    plat = sys.platform
    if plat.startswith("win"):
        return _windows_balloon_argv()
    if plat == "darwin":
        exe = shutil.which("osascript")
        if not exe:
            return None
        script = ('display notification (system attribute "TLH_NOTIFY_MESSAGE") '
                  'with title (system attribute "TLH_NOTIFY_TITLE")')
        return [exe, "-e", script]
    exe = shutil.which("notify-send")
    if not exe:
        return None
    return [exe, "-a", "TL Harness", "--", title, message]


def _dispatch_system_notify(title: str | None = None, message: str = "",
                            timeout: float | None = None) -> bool:
    """同步执行一次系统通知（best-effort：有超时，任何异常都返回 False，不抛出）。

    这是 daemon 线程里真正跑的子进程；对外请用非阻塞的 ``system_notify()``。
    """
    try:
        head = str(title or "").strip()[:MAX_TITLE] or DEFAULT_TITLE
        body = str(message or "").strip()[:MAX_MESSAGE]
        if not body:
            return False
        argv = _system_argv(head, body)
        if not argv:
            return False
        env = dict(os.environ)
        env["TLH_NOTIFY_TITLE"] = head
        env["TLH_NOTIFY_MESSAGE"] = body
        done = subprocess.run(
            argv, capture_output=True, check=False, env=env,
            timeout=SYSTEM_TIMEOUT if timeout is None else timeout,
            creationflags=_CREATE_NO_WINDOW)
        return done.returncode == 0
    except Exception:  # noqa: BLE001 - best-effort：缺命令/超时/无桌面会话都静默失败
        return False


def _run_system_notify(title: str, message: str, timeout: float | None = None) -> None:
    try:
        # 调模块全局名字：测试 patch notifications._dispatch_system_notify 或 system_notify 都生效
        _dispatch_system_notify(title, message, timeout)
    except Exception:  # noqa: BLE001 - daemon 线程里任何失败都不能冒泡
        pass


def spawn_system_notify(title: str, message: str,
                        timeout: float | None = None) -> threading.Thread | None:
    """起一个 daemon 线程做系统通知并返回线程；起不来返回 None，不阻塞、不抛。"""
    thread = threading.Thread(target=_run_system_notify, args=(title, message, timeout),
                              name="tlh-system-notify", daemon=True)
    with _THREADS_LOCK:
        _SYSTEM_THREADS[:] = [t for t in _SYSTEM_THREADS if t.is_alive()]
        _SYSTEM_THREADS.append(thread)
    try:
        thread.start()
    except Exception:  # noqa: BLE001 - 线程起不来就放弃系统通知
        with _THREADS_LOCK:
            if thread in _SYSTEM_THREADS:
                _SYSTEM_THREADS.remove(thread)
        return None
    return thread


def wait_system_threads(timeout: float = 2.0) -> None:
    """等当前已启动的系统通知线程收尾（测试/退出前用；超时即返回，不抛）。"""
    with _THREADS_LOCK:
        threads = list(_SYSTEM_THREADS)
    for thread in threads:
        try:
            thread.join(timeout)
        except Exception:  # noqa: BLE001 - 未启动的线程 join 会抛 RuntimeError
            pass


def system_notify(title: str | None = None, message: str = "",
                  timeout: float | None = None) -> bool:
    """best-effort 系统通知（非阻塞）：起 daemon 线程执行，5 秒超时，失败静默。

    返回是否已成功起线程（不代表桌面真的弹出了气泡）；空正文直接返回 False，不起线程。
    ``timeout`` 默认 5 秒；测试 patch 本函数即可完全不真弹窗，也可 patch
    ``_dispatch_system_notify`` 验证平台命令拼装。
    """
    try:
        body = str(message or "").strip()[:MAX_MESSAGE]
        if not body:
            return False
        head = str(title or "").strip()[:MAX_TITLE] or DEFAULT_TITLE
        return spawn_system_notify(head, body, timeout) is not None
    except Exception:  # noqa: BLE001 - best-effort：任何失败都只返回 False
        return False


# ---------------------------------------------------------------------------
# 工具入口调用的组合函数
# ---------------------------------------------------------------------------
def notify(conv: str, message: Any, title: str | None = None, *, now: float | None = None,
           system: bool = True) -> dict:
    """校验 + 限频 + 入队 + best-effort 系统通知。

    成功返回 ``{"item": {...}, "system_scheduled": bool}``；参数/限频/写盘失败抛
    ``NotifyError``（不弹系统通知、不占限频额度）。系统通知失败不影响入队。
    """
    cid, head, body = normalize(conv, title, message)
    when = _now() if now is None else float(now)
    wait = _claim_rate(cid, when)
    if wait > 0:
        raise NotifyError(
            f"通知发送太频繁：每会话 10 秒最多 1 条、每分钟最多 4 条（还需等 {wait:.1f} 秒）",
            "把多条信息合并成一条；只在长任务完成或需要操作者关注时再通知",
            retry_after=wait)
    try:
        item = enqueue(cid, head, body, at=int(when))
    except Exception as exc:  # noqa: BLE001 - 队列写失败转成工具可读错误
        _release_rate(cid, when)
        raise NotifyError(f"写入通知队列失败：{type(exc).__name__}: {exc}",
                          "检查 panel/data 目录的写权限与磁盘空间；本次通知未发送") from exc
    scheduled = False
    if system:
        try:
            scheduled = bool(system_notify(head, body))   # 非阻塞：内部起 daemon 线程
        except Exception:  # noqa: BLE001 - 系统通知只是 best-effort
            scheduled = False
    return {"item": item, "system_scheduled": scheduled}


__all__ = [
    "DEFAULT_TITLE", "MAX_TITLE", "MAX_MESSAGE", "MAX_PENDING_PER_CONV", "NOTIFY_FILE",
    "NotifyError", "system_notify", "spawn_system_notify", "wait_system_threads",
    "queue_path", "normalize", "enqueue", "pop_pending", "pending",
    "rate_limit_remaining", "reset_rate_limit", "notify",
]
