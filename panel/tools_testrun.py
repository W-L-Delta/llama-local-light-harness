# -*- coding: utf-8 -*-
"""run_tests：运行项目测试并返回结构化结果（真沙箱由 ctl 路由到 sandbox worker）。

自动识别（按 cwd）：pytest 配置/测试 → npm test → cargo test → go test → unittest。
也可显式传 command（与 run_command 同一套审批/白名单/审计/沙箱）；cwd 必须在工作区内。
"""
from __future__ import annotations

import json
import ntpath
import os
import re
import shlex
import sys
from pathlib import Path

from tools_common import _err, _facade

DEFAULT_TIMEOUT = 180
MAX_TIMEOUT = 600
MIN_TIMEOUT = 5


def _console_python() -> str:
    """面板用 pythonw.exe 启动时优先切到同目录 python.exe。

    pythonw 是 GUI 子系统：经 PowerShell `& pythonw.exe -m unittest ...` 运行时拿不到
    测试输出（exit 0 但 passed/excerpt 全空，2026-12-24 live 实测）。同目录 python.exe
    可正常附着管道、输出被 _run_shell 捕获；非 Windows / 找不到兄弟可执行文件则不变。
    """
    exe = sys.executable or "python"
    if _facade().IS_WIN and exe.lower().endswith("pythonw.exe"):
        candidate = ntpath.join(ntpath.dirname(exe), "python.exe")
        if os.path.isfile(candidate):
            return candidate
    return exe


def _py_cmd(args: str) -> str:
    """用当前 Python 解释器（沙箱 worker 自身；pythonw 时切 python.exe）拼一条跨平台命令。"""
    exe = _console_python()
    if _facade().IS_WIN:
        return '& "' + exe.replace('"', '`"') + '" ' + args
    return shlex.quote(exe) + " " + args


def _has_pytest_config(root: Path) -> bool:
    for name in ("pytest.ini", ".pytest.ini", "conftest.py"):
        if (root / name).is_file():
            return True
    for name in ("pyproject.toml", "setup.cfg", "tox.ini"):
        path = root / name
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "[tool.pytest" in text or "[pytest]" in text or "[tool:pytest]" in text:
                return True
    return False


def detect_test_command(root: str) -> tuple[str, str]:
    """按项目文件自动识别测试命令，返回 (command, framework)；识别不到返回 ("","")。"""
    base = Path(root or ".")
    try:
        if not base.is_dir():
            return "", ""
    except OSError:
        return "", ""
    # 1) 显式 pytest 配置 / conftest
    if _has_pytest_config(base) or (base / "tests").is_dir():
        if _has_pytest_config(base):
            return _py_cmd("-m pytest -q"), "pytest"
    # 2) npm test（package.json 有非空 scripts.test）
    pkg = base / "package.json"
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8", errors="replace"))
            script = str(((data or {}).get("scripts") or {}).get("test") or "").strip()
        except (OSError, ValueError, TypeError):
            script = ""
        if script and "no test specified" not in script.lower():
            return "npm test --silent", "npm"
    # 3) cargo / go
    if (base / "Cargo.toml").is_file():
        return "cargo test", "cargo"
    if (base / "go.mod").is_file():
        return "go test ./...", "go"
    # 4) 没配置的 python：tests/ 或根目录有 test_*.py → unittest discover
    tests_dir = base / "tests"
    has_tests_dir = tests_dir.is_dir() and any(tests_dir.glob("test_*.py"))
    has_root_tests = any(base.glob("test_*.py"))
    if has_tests_dir:
        return _py_cmd("-m unittest discover -s tests"), "unittest"
    if has_root_tests:
        return _py_cmd("-m unittest discover"), "unittest"
    return "", ""


def _parse_counts(text: str, framework: str) -> dict:
    """从测试输出里尽量解析 passed/failed/errors/skipped 与失败项（解析不到给 None/空）。"""
    out = {"passed": None, "failed": None, "errors": None, "skipped": None, "failures": []}
    text = text or ""

    def _n(pattern: str):
        m = re.search(pattern, text, re.I)
        return int(m.group(1)) if m else None

    if framework in ("pytest", "explicit"):
        out["passed"] = _n(r"(\d+) passed")
        out["failed"] = _n(r"(\d+) failed")
        out["errors"] = _n(r"(\d+) errors?")
        out["skipped"] = _n(r"(\d+) skipped")
    if framework in ("unittest", "explicit"):
        ran = _n(r"Ran (\d+) tests?")
        f = _n(r"failures=(\d+)")
        e = _n(r"errors=(\d+)")
        if ran is not None or f is not None or e is not None:
            out["failed"] = f if f is not None else out["failed"]
            out["errors"] = e if e is not None else out["errors"]
            if out["passed"] is None and ran is not None:
                out["passed"] = max(0, ran - (f or 0) - (e or 0) - (out["skipped"] or 0))
        sk = _n(r"skipped=(\d+)")
        if sk is not None:
            out["skipped"] = sk
    if framework in ("cargo", "explicit"):
        m = re.search(r"test result: \w+\.\s+(\d+) passed;\s+(\d+) failed;", text)
        if m:
            out["passed"] = int(m.group(1))
            out["failed"] = int(m.group(2))
        out["skipped"] = out["skipped"] if out["skipped"] is not None else _n(r"(\d+) ignored")
    if framework in ("npm", "explicit"):
        out["passed"] = out["passed"] if out["passed"] is not None else _n(r"Tests:\s+(?:.*?)(\d+) passed")
        out["failed"] = out["failed"] if out["failed"] is not None else _n(r"Tests:\s+.*?(\d+) failed")
    # 失败项（去重、最多 12 条）
    seen = set()
    pats = [
        r"^FAILED\s+(?!\()([^\s]+(?:::[^\s]+)?)",
        r"^(?:FAIL|ERROR):\s+([^\s(]+)",
        r"^--- FAIL:\s+([^\s]+)",
        r"^\s*✕\s+(.+)$",
        r"^\s*×\s+(.+)$",
    ]
    for line in text.splitlines():
        for pat in pats:
            m = re.match(pat, line)
            if m:
                item = m.group(1).strip()[:160]
                if item and item not in seen:
                    seen.add(item)
                    out["failures"].append(item)
                break
        if len(out["failures"]) >= 12:
            break
    return out


def _excerpt(text: str, limit: int = 5000) -> str:
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text).strip("\n")
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    return text[:head] + "\n…（中间省略）…\n" + text[-tail:]


def prepare_run_tests(args: dict, workspace: str) -> tuple[str, str, str]:
    """宿主侧（ctl）用：返回 (将执行的命令, 框架, 白名单/审计用的 cwd)。

    与 handler 的 cwd 解析/自动识别同一套；非法 cwd 时 policy_cwd 保持 workspace，
    具体报错交给 sandbox/worker 里的 handler。
    """
    cwd_rel = str((args or {}).get("cwd") or ".").strip() or "."
    policy_cwd = str(workspace or "")
    try:
        from tools_fs import _resolve_inside
        test_cwd = _resolve_inside(policy_cwd, cwd_rel)
        if test_cwd.is_dir():
            policy_cwd = str(test_cwd)
    except Exception:  # noqa: BLE001 - 非法 cwd 由 handler 报错
        pass
    explicit = str((args or {}).get("command") or "").strip()
    if explicit:
        return explicit, "explicit", policy_cwd
    if policy_cwd:
        try:
            cmd, fw = detect_test_command(policy_cwd)
            return cmd, fw, policy_cwd
        except Exception:  # noqa: BLE001
            return "", "", policy_cwd
    return "", "", policy_cwd


def _tool_run_tests(args: dict, workspace: str, level: str, web_ok: bool | None = None,
                    should_stop=None):
    from tools_fs import _resolve_inside

    facade = _facade()
    cwd_rel = str(args.get("cwd") or ".").strip() or "."
    try:
        cwd_path = _resolve_inside(workspace, cwd_rel)
    except (PermissionError, ValueError) as exc:
        return _err("run_tests", f"cwd 不合法或越出工作区：{exc}", "cwd 用工作区内的相对目录，例如 tests 或 .")
    if not cwd_path.is_dir():
        return _err("run_tests", f"cwd 不是目录：{cwd_rel}", "给工作区内的相对目录，默认 .")
    explicit = str(args.get("command") or "").strip()
    framework = "explicit"
    if explicit:
        command = explicit
    else:
        resolved = str(args.get("_resolved_command") or "").strip()
        if resolved:
            command = resolved
            framework = str(args.get("_framework") or "") or "auto"
        else:
            command, framework = detect_test_command(str(cwd_path))
    if not command:
        return _err("run_tests", "没有识别到测试配置",
                    "传 command（例如 python -m unittest discover -s tests），或先添加测试文件/pytest.ini/package.json")
    try:
        timeout = int(args.get("timeout_sec") or DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    timeout = max(MIN_TIMEOUT, min(MAX_TIMEOUT, timeout))
    import time
    t0 = time.time()
    try:
        if callable(should_stop):
            code, body, timed_out = facade._run_shell(
                command, workspace, should_stop=should_stop, cwd=str(cwd_path), timeout=timeout)
        else:
            code, body, timed_out = facade._run_shell(
                command, workspace, cwd=str(cwd_path), timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return _err("run_tests", f"测试命令启动失败：{type(exc).__name__}: {exc}", "检查 command 与 cwd；复杂命令先确认可直接运行")
    elapsed = round(time.time() - t0, 2)
    plain = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", body or "")
    counts = _parse_counts(plain, framework if framework != "auto" else "explicit")
    failed = bool(timed_out) or bool(code) or bool(counts.get("failed")) or bool(counts.get("errors"))
    result = {
        "ok": not failed,
        "tool": "run_tests",
        "framework": framework,
        "command": command,
        "cwd": str(cwd_path),
        "exit_code": int(code),
        "timed_out": bool(timed_out),
        "duration_sec": elapsed,
        "passed": counts.get("passed"),
        "failed": counts.get("failed"),
        "errors": counts.get("errors"),
        "skipped": counts.get("skipped"),
        "failures": counts.get("failures") or [],
        "output_excerpt": _excerpt(body),
    }
    if timed_out:
        result["hint"] = f"测试超时（{timeout} 秒）：用 timeout_sec 调大（≤600）或缩小测试范围"
    elif code:
        low = plain.lower()
        missing_pytest = ("no module named pytest" in low or "pytest: command not found" in low
                          or "pytest: not found" in low or "pytest is not recognized" in low
                          or ("pytest" in low and "无法将" in plain and "项识别" in plain))
        if missing_pytest:
            result["hint"] = (
                "pytest 未安装：可先安装 pytest；若项目是 unittest 风格，可显式传 "
                "command=\"python -m unittest discover -s tests\"（自动识别仅在项目有 pytest 配置时选 pytest，"
                "普通 tests/ 目录会直接选 unittest）。不会自动替换测试框架，避免 pytest 专有写法在 unittest 下误报。")
    return json.dumps(result, ensure_ascii=False, indent=2)
