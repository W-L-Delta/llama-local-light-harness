# -*- coding: utf-8 -*-
"""受限 worker：在平台沙箱里执行现有 `panel.tools` 的触宿主机工具。

协议：父进程写一行 JSON 请求，worker 写一行 JSON 结果。
- Windows 由 adapter 在 CreateProcess 时套 AppContainer（本文件不处理平台分支）。
- Linux 由 adapter 通过环境变量指定 plugin；worker 在导入工具、应用 Landlock/seccomp
  之后才读取请求。隔离失败绝不继续执行。
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path

PANEL_DIR = Path(__file__).resolve().parents[2]
if str(PANEL_DIR) not in sys.path:
    sys.path.insert(0, str(PANEL_DIR))

# 沙箱 worker 是子进程：父进程已在 Executor/后台租约内做过工具门控，这里不再重复取租约
# （worker 也可能没有写共享账本/探测硬件的权限）。
os.environ["TLH_SANDBOX_WORKER"] = "1"

from core.sandbox.contract import HOST_TOOLS  # noqa: E402
import tools  # noqa: E402


def _emit(obj: dict) -> None:
    # 直接用 UTF-8 字节写协议，避免 Windows 管道/`-I` 下 locale 编码把中文写坏。
    data = (json.dumps(obj, ensure_ascii=False, default=str) + "\n").encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _apply_plugin() -> None:
    plugin = str(os.environ.get("TLH_SANDBOX_PLUGIN") or "").strip()
    if not plugin:
        return
    raw = os.environ.get("TLH_SANDBOX_SPEC") or "{}"
    spec = json.loads(raw)
    mod = importlib.import_module(plugin)
    mod.apply_worker(spec)


def main() -> int:
    # 工具实现已在上面导入；Linux plugin 会在这之后、读取请求之前套 Landlock/seccomp。
    try:
        _apply_plugin()
    except Exception as exc:  # noqa: BLE001
        _emit({"ok": False, "_sandbox_setup_error": True,
               "tool": "", "error": f"sandbox setup failed: {type(exc).__name__}: {exc}"})
        return 2

    line = sys.stdin.buffer.readline()
    if not line:
        _emit({"ok": False, "_sandbox_setup_error": True, "tool": "",
               "error": "sandbox worker 没有收到请求"})
        return 2
    try:
        req = json.loads(line.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        _emit({"ok": False, "_sandbox_setup_error": True, "tool": "",
               "error": f"bad sandbox request: {exc}"})
        return 2

    name = str(req.get("name") or "")
    if name not in HOST_TOOLS:
        _emit({"ok": False, "tool": name, "error": f"工具 {name} 不应在沙箱 worker 里执行"})
        return 0
    args = req.get("args")
    if not isinstance(args, dict):
        args = {}
    workspace = str(req.get("workspace") or "")
    # Windows AppContainer 不挂载数据盘根，会弄坏 PowerShell provider；执行类工具
    # 的 cwd 用平台 adapter 提供的 C: 别名，文件工具仍用真实工作区路径。
    if name in ("run_command", "run_python", "run_command_bg", "run_tests") and req.get("shell_workspace"):
        workspace = str(req.get("shell_workspace") or workspace)
    try:
        result = tools.run(name, args, str(req.get("permission") or "off"),
                           workspace)
        if not isinstance(result, dict):
            result = {"ok": False, "tool": name, "error": "工具实现返回了非法结果"}
        _emit(result)
    except Exception as exc:  # noqa: BLE001
        _emit({"ok": False, "tool": name, "error": f"{type(exc).__name__}: {exc}"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
