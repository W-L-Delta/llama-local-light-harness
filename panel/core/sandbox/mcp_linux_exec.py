# -*- coding: utf-8 -*-
"""Linux MCP 沙箱 supervisor：应用 Landlock/seccomp 后 exec 目标 stdio server。

它不是宿主侧代理：隔离生效后才 exec，目标进程直接持有原来的 stdin/stdout，
且 Landlock、seccomp 和进程组不会因 exec 丢失。就绪行只发给父进程，不进入
MCP 的 JSON-RPC 流。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

PANEL_DIR = Path(__file__).resolve().parents[2]
if str(PANEL_DIR) not in sys.path:
    sys.path.insert(0, str(PANEL_DIR))

from core.sandbox import mcp_linux  # noqa: E402


def _emit(obj: dict) -> None:
    data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def main() -> int:
    raw = os.environ.get("TLH_MCP_SANDBOX_SPEC") or ""
    try:
        spec = json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        _emit({"tlh_mcp_ready": False,
               "error": f"无效的沙箱规格：{type(exc).__name__}"})
        return 2
    if not isinstance(spec, dict):
        _emit({"tlh_mcp_ready": False, "error": "无效的沙箱规格"})
        return 2
    argv = [str(a) for a in (spec.get("argv") or ())]
    if not argv:
        _emit({"tlh_mcp_ready": False, "error": "沙箱目标命令为空"})
        return 2
    try:
        mcp_linux.apply_worker(spec)
    except Exception as exc:  # noqa: BLE001 - 隔离失败绝不继续启动 server
        _emit({"tlh_mcp_ready": False,
               "error": f"{type(exc).__name__}: {exc}"})
        return 2
    os.environ.pop("TLH_MCP_SANDBOX_SPEC", None)
    _emit({"tlh_mcp_ready": True})
    try:
        os.execvpe(argv[0], argv, os.environ)
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(f"MCP 沙箱 exec 失败：{type(exc).__name__}: {exc}\n")
        sys.stderr.flush()
        return 127


if __name__ == "__main__":
    raise SystemExit(main())
