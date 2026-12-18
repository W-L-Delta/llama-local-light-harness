# -*- coding: utf-8 -*-
"""llama-server 可执行文件：解析、校验、版本探测与受控扫描。

`[llama] server_exe` 是唯一配置键：
- 留空 = 按安装器选的 `[gpu] backend` 自动探测（与启动脚本同一顺序）；
- 非空 = 严格使用这个文件；找不到或不可执行时启动脚本直接失败，不回退。

版本查询只在面板/外壳**显式**请求时执行（`llama-server --version`），有 5 秒超时：
`server_info(probe=False)` 是默认值，`GET /api/llama` 只读配置/运行状态、不执行文件；
`POST /api/llama/probe`（以及测试/CLI 显式调用）才触发探测（审计 S-03）。
目录扫描只找 `llama-server*`，不执行任何候选。运行中版本从 `/props` 的
`build_info` 读取，所以切换后可对照「文件版本」与「运行版本」。

`validate_server_exe` 是面板与 pick-file 共用的唯一校验：
- 必须是**常规文件**（目录、设备等一律拒绝）；
- basename 必须是 `llama-server*`（Windows 另要求 `.exe`；POSIX 只接受无后缀或 `.bin`）；
- Windows 查后缀，POSIX 查可执行位。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

from config import ROOT, cfg_get, parse_conf
from core.panelhwinfo import decode_bytes
from core.panelpaths import CREATE_NO_WINDOW, IS_WIN
from core.paths import normalize_raw

BACKEND_ORDER = ("cuda", "vulkan", "rocm", "cpu")
PROBE_TIMEOUT = 5.0
PROPS_TIMEOUT = 1.5
SCAN_DEPTH = 3
SCAN_LIMIT = 60
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".cache"}

_VERSION_CACHE: dict[tuple, dict] = {}
_VERSION_LOCK = threading.Lock()


def _is_win(is_win=None) -> bool:
    return IS_WIN if is_win is None else bool(is_win)


def _root(root=None) -> Path:
    return Path(root) if root is not None else ROOT


def _clean(raw) -> str:
    return normalize_raw(raw)


def _absolute(path: Path) -> Path:
    try:
        return Path(os.path.abspath(str(path)))
    except (OSError, ValueError):
        return path


def _resolve(raw, root=None):
    text = _clean(raw)
    if not text:
        return None
    try:
        p = Path(text)
    except (TypeError, ValueError):
        return None
    if not p.is_absolute():
        p = _root(root) / p
    return _absolute(p)


def configured_server_exe(values: dict | None = None) -> str:
    values = parse_conf() if values is None else values
    return _clean(cfg_get(values, "llama", "server_exe", ""))


def is_server_executable(path, is_win=None) -> bool:
    try:
        p = Path(path)
        if not p.is_file():
            return False
        if _is_win(is_win):
            return p.suffix.lower() == ".exe"
        return os.access(str(p), os.X_OK)
    except (OSError, TypeError, ValueError):
        return False


def validate_server_exe(raw, root=None, is_win=None) -> dict:
    """校验填写/选中的路径；返回 {ok, raw, path} 或 {ok:False, error}。

    规则（S-03，与启动器目录语义对齐）：
    - 常规文件，目录/特殊文件拒绝；
    - basename 以 `llama-server` 开头（Windows 不区分大小写；POSIX 区分）；
    - Windows 必须是 `.exe`；POSIX 必须无后缀或 `.bin`，且带可执行位。
    """
    text = _clean(raw)
    if not text:
        return {"ok": False, "error": "可执行文件不能为空"}
    p = _resolve(text, root)
    if p is not None and p.is_dir():
        return {"ok": False, "error": "llama-server 必须是常规文件（不能是目录）：" + text}
    if p is None or not p.is_file():
        return {"ok": False, "error": "找不到 llama-server 可执行文件：" + text}
    win = _is_win(is_win)
    base = p.name.lower() if win else p.name
    if not base.startswith("llama-server"):
        return {"ok": False, "error": "文件名必须以 llama-server 开头：" + text}
    if win:
        if p.suffix.lower() != ".exe":
            return {"ok": False, "error": "可执行文件必须是 .exe：" + text}
    else:
        if p.suffix and p.suffix.lower() != ".bin":
            return {"ok": False, "error": "可执行文件必须是无后缀或 .bin：" + text}
        if not os.access(str(p), os.X_OK):
            return {"ok": False, "error": "文件不可执行：" + text}
    return {"ok": True, "raw": text, "path": str(p)}


def auto_server_exe(values: dict | None = None, root=None, is_win=None):
    """按启动脚本的顺序找现有的 llama-server；找不到返回 None。"""
    values = parse_conf() if values is None else values
    root = _root(root)
    win = _is_win(is_win)
    pref = _clean(cfg_get(values, "gpu", "backend", "")).lower()

    if win:
        order = []
        for name in (pref,) + BACKEND_ORDER:
            if name and name not in order:
                order.append(name)
        for name in order:
            p = root / "bin" / name / "llama-server.exe"
            if p.is_file():
                return _absolute(p)
        return None

    if pref:
        p = root / "bin" / pref / "llama-server"
        if is_server_executable(p, False):
            return _absolute(p)
    bin_dir = root / "bin"
    if bin_dir.is_dir():
        for p in sorted(bin_dir.glob("*/llama-server")):
            if is_server_executable(p, False):
                return _absolute(p)
    for parts in (("bin", "llama-server"),
                  ("bin", "build", "bin", "llama-server")):
        p = root.joinpath(*parts)
        if is_server_executable(p, False):
            return _absolute(p)
    found = shutil.which("llama-server")
    if found and is_server_executable(found, False):
        return _absolute(Path(found))
    return None


def _parse_version_text(text: str) -> tuple[str, str]:
    raw = (text or "").strip()
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    version = ""
    for line in lines:
        m = re.search(r"version\s*:\s*(.+)", line, re.I)
        if m:
            version = m.group(1).strip()
            break
    if not version and lines:
        version = lines[0]
    return version, raw[:4000]


def probe_version(path, is_win=None) -> dict:
    """运行一次 `--version` 读版本（按路径/mtime 缓存；只应显式调用）。

    探测会真的执行该文件，所以先过 `validate_server_exe` 的同一套校验
    （常规文件 + `llama-server*` basename + 平台后缀/可执行位），不执行任意的
    可执行文件（审计 S-03）。
    """
    p = Path(path)
    win = _is_win(is_win)
    if not is_server_executable(p, win):
        return {"version": "", "raw": "", "error": "文件不可执行：" + str(p)}
    checked = validate_server_exe(str(p), root=Path.cwd(), is_win=win)
    if not checked.get("ok"):
        return {"version": "", "raw": "", "error": str(checked.get("error") or "可执行文件无效：" + str(p))}
    try:
        st = p.stat()
    except OSError as exc:
        return {"version": "", "raw": "", "error": "查询版本失败：" + str(exc)}
    key = (str(p), st.st_mtime_ns, st.st_size, win)
    with _VERSION_LOCK:
        cached = _VERSION_CACHE.get(key)
    if cached:
        return dict(cached)

    env = None
    if not win:
        env = os.environ.copy()
        old = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = str(p.parent) + (os.pathsep + old if old else "")
    kwargs = {"capture_output": True, "timeout": PROBE_TIMEOUT}
    if win:
        kwargs["creationflags"] = CREATE_NO_WINDOW
    if env is not None:
        kwargs["env"] = env
    try:
        done = subprocess.run([str(p), "--version"], **kwargs)
    except subprocess.TimeoutExpired:
        return {"version": "", "raw": "", "error": "查询版本超时"}
    except OSError as exc:
        return {"version": "", "raw": "", "error": "查询版本失败：" + str(exc)}
    text = decode_bytes(done.stdout or b"") + "\n" + decode_bytes(done.stderr or b"")
    version, raw = _parse_version_text(text)
    result = {"version": version, "raw": raw,
              "error": "" if version else "没有输出版本信息"}
    if version:
        with _VERSION_LOCK:
            if len(_VERSION_CACHE) > 64:
                _VERSION_CACHE.clear()
            _VERSION_CACHE[key] = dict(result)
    return result


def _version_build(text: str):
    m = re.search(r"build\s+(\d+)(?:[^)\n]*?commit\s+([0-9a-fA-F]+))?", text or "", re.I)
    if m:
        return int(m.group(1)), (m.group(2) or "").lower()
    m = re.search(r"\bb(\d+)-([0-9a-fA-F]+)\b", text or "", re.I)
    if m:
        return int(m.group(1)), (m.group(2) or "").lower()
    return None


def _running_build(text: str):
    m = re.match(r"\s*b(\d+)(?:-([0-9a-fA-F]+))?", text or "", re.I)
    if not m:
        m = re.search(r"\bb(\d+)-([0-9a-fA-F]+)\b", text or "", re.I)
    if not m:
        return None
    return int(m.group(1)), (m.group(2) or "").lower()


def _matches_running(version_text: str, running_version: str):
    if not version_text or not running_version:
        return None
    vb = _version_build(version_text)
    rb = _running_build(running_version)
    if vb and rb:
        if vb[0] != rb[0]:
            return False
        if vb[1] and rb[1]:
            return vb[1] == rb[1]
        return True
    if running_version.strip() in version_text:
        return True
    return None


def _server_port(values: dict) -> int:
    try:
        return int(cfg_get(values, "server", "port", "8080"))
    except (TypeError, ValueError):
        return 8080


def _running_build_for(port: int, http_get=None) -> tuple[bool, str]:
    try:
        if http_get is None:
            from core.proc_panel import http_json
            data = http_json(f"http://127.0.0.1:{port}/props", PROPS_TIMEOUT)
        else:
            data = http_get(f"http://127.0.0.1:{port}/props")
        if isinstance(data, dict):
            return True, str(data.get("build_info") or "")
    except Exception:  # noqa: BLE001 - 未运行/超时就是没有运行版本
        pass
    return False, ""


def _running_for_values(values: dict, http_get=None) -> tuple[bool, str]:
    """单实例看 8080；多模型常驻时看池里第一个正在跑的实例。"""
    pool_ports = None
    try:
        from core.proc_pool import pool_cfg, pool_port_map
        cfg = pool_cfg(values)
        if cfg.get("enabled") and cfg.get("models"):
            port_map = pool_port_map(values)
            pool_ports = [port_map[r] for r in cfg["models"] if r in port_map]
    except Exception:  # noqa: BLE001 - 池配置坏了不影响单实例查看
        pool_ports = None
    if pool_ports:
        for port in pool_ports:
            running, version = _running_build_for(port, http_get)
            if running:
                return True, version
        return False, ""
    return _running_build_for(_server_port(values), http_get)


def server_info(values: dict | None = None, root=None, is_win=None,
                probe: bool = False, http_get=None) -> dict:
    """当前 server_exe 配置、实际路径、运行版本。

    `probe=False` 是默认值：不执行文件（`GET /api/llama` 只读状态）。
    需要「文件版本」时由 `POST /api/llama/probe` 显式传 `probe=True`。
    """
    values = parse_conf() if values is None else values
    win = _is_win(is_win)
    root = _root(root)
    configured = configured_server_exe(values)
    source = "config" if configured else "auto"
    path = None
    error = ""
    exists = False
    executable = False
    if configured:
        path = _resolve(configured, root)
        checked = validate_server_exe(configured, root, win)
        exists = bool(path and path.exists())
        executable = bool(checked.get("ok"))
        if not executable:
            error = str(checked.get("error") or "可执行文件无效：" + configured)
    else:
        path = auto_server_exe(values, root, win)
        if path:
            exists = True
            executable = is_server_executable(path, win)
            if not executable:
                error = "文件不可执行：" + str(path)
        else:
            error = "没有找到可自动探测的 llama-server"

    version = ""
    version_raw = ""
    version_error = ""
    if probe and executable and path:
        probe_result = probe_version(path, win)
        version = str(probe_result.get("version") or "")
        version_raw = str(probe_result.get("raw") or "")
        version_error = str(probe_result.get("error") or "")

    port = _server_port(values)
    running, running_version = _running_for_values(values, http_get)
    matches = None
    if (version or version_raw) and running_version:
        matches = _matches_running(version or version_raw, running_version)

    return {
        "ok": True,
        "configured": configured,
        "path": str(path) if path else "",
        "source": source,
        "exists": exists,
        "executable": executable,
        "error": error,
        "version": version,
        "version_raw": version_raw,
        "version_error": version_error,
        "running": running,
        "running_version": running_version,
        "matches_running": matches,
        "port": port,
    }


def _scan_tree(base: Path, max_depth: int, win: bool, source: str,
               out: list, seen: set, root: Path) -> None:
    if not base.is_dir():
        return
    base = _absolute(base)
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        current = Path(dirpath)
        try:
            depth = len(current.relative_to(base).parts)
        except ValueError:
            continue
        if depth >= max_depth:
            dirnames[:] = []
        else:
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in SKIP_DIRS and not (current / d).is_symlink())
        for name in filenames:
            low = name.lower()
            if not low.startswith("llama-server"):
                continue
            p = current / name
            if not is_server_executable(p, win):
                continue
            key = str(p).lower() if win else str(p)
            if key in seen:
                continue
            seen.add(key)
            try:
                label = str(p.relative_to(root))
            except ValueError:
                label = str(p)
            if len(out) >= SCAN_LIMIT:
                return
            out.append({"path": str(p), "label": label, "source": source})


def scan_candidates(values: dict | None = None, root=None, is_win=None) -> list:
    """受控扫描：安装目录 bin/（最多 3 层）+ 当前可执行文件所在目录，不执行候选。"""
    values = parse_conf() if values is None else values
    win = _is_win(is_win)
    root = _root(root)
    out: list = []
    seen: set = set()
    _scan_tree(root / "bin", SCAN_DEPTH, win, "bin", out, seen, root)

    configured = configured_server_exe(values)
    current = _resolve(configured, root) if configured else auto_server_exe(values, root, win)
    if current and current.parent.is_dir():
        _scan_tree(current.parent, 0, win, "current", out, seen, root)
    out.sort(key=lambda c: c["label"].lower())
    return out
