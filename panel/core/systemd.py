"""systemd 单元探测与控制（Linux 专用）。

Windows 不走这里：调用方在 ``IS_WIN`` 时直接返回启动脚本命令。

设计原则：**任何探测失败都返回「不可用」，绝不抛异常**。上层据此回退到
``scripts/start-llama.sh``，这样单元被 mask / 根本没装 / 没有 user bus 时，
面板至少还能用启动脚本把服务拉起来，而不是整条链路一起死。

作用域判定顺序（v0.2.6）：
1. 个人级单元文件存在（``${XDG_CONFIG_HOME:-~/.config}/systemd/user/tlh-server.service``）→ user；
2. 个人级 ``is-enabled`` 有正常输出 → user；
3. ``sudo -n true`` 可用 → system；
4. 都不行 → none（纯脚本模式）。

配置目录规则与 ``scripts/setup-linux.sh`` / ``scripts/start-llama.sh`` 一致：
``XDG_CONFIG_HOME`` 优先（非空即用），没设才退回 ``~/.config``——三处不一致时
会出现「安装脚本写进 XDG 目录、面板却只认 ~/.config」的假「未安装」。

可用 ``TLH_SYSTEMD_SCOPE=user|system|none`` 强制指定，便于排障与测试。
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

UNIT = "tlh-server"
KEEPALIVE_TIMER = "tlh-keepalive.timer"
KEEPALIVE_SERVICE = "tlh-keepalive.service"
SHOW_PROPS = "LoadState,UnitFileState,ActiveState,MainPID,ActiveEnterTimestampMonotonic"
_CACHE = {"scope": "", "at": 0.0}
_TTL = 60.0

SCOPE_ENV = "TLH_SYSTEMD_SCOPE"


def config_home() -> Path:
    """配置目录基准，等价于 shell 里的 ``${XDG_CONFIG_HOME:-$HOME/.config}``。"""
    raw = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
    if raw:
        return Path(raw)
    return Path.home() / ".config"


def user_unit_path(unit: str = UNIT) -> Path:
    """个人级单元文件位置（测试里会被替换）。"""
    return config_home() / "systemd" / "user" / f"{unit}.service"


def user_env() -> dict:
    """systemctl --user 需要 XDG_RUNTIME_DIR；SSH/cron/桌面入口里可能缺失。"""
    env = dict(os.environ)
    if not env.get("XDG_RUNTIME_DIR") and hasattr(os, "getuid"):
        runtime = f"/run/user/{os.getuid()}"
        if os.path.isdir(runtime):
            env["XDG_RUNTIME_DIR"] = runtime
    return env


def _systemctl(scope: str, *args: str, timeout: float = 6.0):
    """跑一条 systemctl；失败返回 None（不抛）。"""
    cmd = ["systemctl"]
    if scope == "user":
        cmd.append("--user")
    cmd.extend(args)
    env = user_env() if scope == "user" else None
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError):
        return None


def sudo_available(timeout: float = 3.0) -> bool:
    """非交互 sudo 是否可用。只探一次，别在每次控制前都跑。"""
    try:
        done = subprocess.run(["sudo", "-n", "true"], capture_output=True,
                              text=True, timeout=timeout)
        return done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def decide_scope(user_unit_exists: bool, user_ok: bool, sudo_ok: bool) -> str:
    """纯函数：返回 user / system / none。"""
    if user_unit_exists or user_ok:
        return "user"
    if sudo_ok:
        return "system"
    return "none"


def systemd_scope(clear: bool = False) -> str:
    """当前该用哪个作用域；结果缓存 60 秒。"""
    forced = (os.environ.get(SCOPE_ENV) or "").strip().lower()
    if forced in ("user", "system", "none"):
        return forced
    now = time.time()
    if not clear and _CACHE["scope"] and now - float(_CACHE["at"] or 0) < _TTL:
        return str(_CACHE["scope"])

    scope = "none"
    if not _is_windows():
        exists = user_unit_path().exists()
        enabled = _systemctl("user", "is-enabled", UNIT)
        user_out = ((enabled.stdout or "") if enabled else "").strip()
        user_ok = bool(user_out) and "not-found" not in user_out
        sudo_ok = False if (exists or user_ok) else sudo_available()
        scope = decide_scope(exists, user_ok, sudo_ok)

    _CACHE["scope"] = scope
    _CACHE["at"] = now
    return scope


def _is_windows() -> bool:
    return os.name == "nt"


def show(scope: str | None = None, props: str = SHOW_PROPS, unit: str = UNIT) -> dict:
    """读单元属性；读不到返回空 dict。"""
    scope = scope or systemd_scope()
    if scope == "none":
        return {}
    done = _systemctl(scope, "show", "-p", props, unit)
    if done is None or done.returncode != 0:
        return {}
    out = {}
    for line in (done.stdout or "").splitlines():
        key, _, val = line.partition("=")
        if key:
            out[key.strip()] = val.strip()
    return out


def unit_state(unit: str = UNIT) -> dict:
    """汇总成上层好判断的形状。

    usable=False 时调用方应回退启动脚本：
    - 单元根本不存在（LoadState=not-found）
    - 单元被 mask（UnitFileState 以 masked 开头）
    - 作用域是 none（没有 user bus 也没有 sudo）
    """
    scope = systemd_scope()
    info = show(scope, unit=unit) if scope != "none" else {}
    load = info.get("LoadState", "")
    fstate = info.get("UnitFileState", "")
    active = info.get("ActiveState", "")
    try:
        main_pid = int(info.get("MainPID") or 0)
    except ValueError:
        main_pid = 0
    try:
        since = int(info.get("ActiveEnterTimestampMonotonic") or 0)
    except ValueError:
        since = 0
    usable = bool(scope != "none" and load == "loaded" and not fstate.startswith("masked"))
    return {
        "scope": scope,
        "load": load,
        "file_state": fstate,
        "active": active,
        "main_pid": main_pid,
        "since_monotonic": since,
        "usable": usable,
        "reason": "" if usable else _reason(scope, load, fstate, unit),
    }


def _reason(scope: str, load: str, fstate: str, unit: str = UNIT) -> str:
    if scope == "none":
        return "没有可用的 systemd 会话（无 user bus，且 sudo 没有免密授权）"
    if fstate.startswith("masked"):
        return f"单元 {unit} 被 mask（{fstate}）"
    if load == "not-found":
        return f"系统里没有 {unit} 单元"
    return "systemd 单元不可用"


def monotonic_uptime(since_us: int, now_us: int | None = None) -> int:
    """由 ActiveEnterTimestampMonotonic（微秒）算已运行秒数。"""
    if since_us <= 0:
        return 0
    if now_us is None:
        now_us = _now_monotonic_us()
    return max(0, int((now_us - since_us) / 1_000_000))


def _now_monotonic_us() -> int:
    try:
        with open("/proc/uptime", "r", encoding="utf-8") as fh:
            return int(float(fh.read().split()[0]) * 1_000_000)
    except (OSError, ValueError, IndexError):
        return 0
