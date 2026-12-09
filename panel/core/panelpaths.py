"""面板的路径常量与运行日志（从 app.py 抽出）。

所有路径都以 config.ROOT / PANEL_DIR 为基准，不依赖本文件自身位置，
因此可以安全地搬进 core/；IS_WIN 统一复用 core.platform。
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from config import ROOT, PANEL_DIR
from core.platform import IS_WIN


# --------------------------------------------------------------------------
# 路径与常量
# --------------------------------------------------------------------------
SCRIPTS = ROOT / "scripts"
LOGS = ROOT / "logs"
PID_FILE = LOGS / "llama-server.pid"
LAUNCHER = SCRIPTS / ("start-llama.ps1" if IS_WIN else "start-llama.sh")
UI_FILE = PANEL_DIR / "ui.html"

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# --------------------------------------------------------------------------
# 与会话 / 目录浏览（供 web/chat.html 使用）
# --------------------------------------------------------------------------
DATA_DIR = Path(os.environ.get("LLAMA_PANEL_DATA", str(PANEL_DIR / "data")))
SESS_FILE = DATA_DIR / "chat-sessions.json"
BENCH_FILE = DATA_DIR / "bench.json"
FS_LIMIT = 400
APP_EXE = ROOT / "chat-app" / "tlh.exe"
SKIN_DIR = ROOT / "web" / "skins"
VENDOR_DIR = ROOT / "web" / "vendor"
VENDOR_MIME = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".svg": "image/svg+xml",
    ".map": "application/json",
}
SKIN_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".webp": "image/webp", ".svg": "image/svg+xml", ".json": "application/json",
             ".css": "text/css"}


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
LOG_FILE = PANEL_DIR / "panel.log"


def log(msg: str) -> None:
    """控制台（可能是 pythonw 的 None）与日志文件双写。"""
    try:
        print(f"[panel] {msg}", flush=True)
    except Exception:  # pythonw 下 sys.stdout 为 None
        pass
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 2_000_000:
            # 改名保留上一份（`.1`），不要直接 unlink —— 删掉等于把排障线索一起丢了。
            # 与 shellguard / approval 审计日志的轮转方式保持一致。
            backup = LOG_FILE.with_suffix(".log.1")
            if backup.exists():
                backup.unlink()
            LOG_FILE.rename(backup)
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n")
    except OSError:
        pass

def fatal(message: str) -> int:
    """启动失败时留下日志并弹窗，避免 pythonw 下静默退出。"""
    log("错误: " + message.replace("\n", " | "))
    try:
        import tkinter.messagebox as messagebox
        messagebox.showerror("TL Harness 控制台", message)
    except Exception:  # noqa: BLE001
        pass
    return 1
