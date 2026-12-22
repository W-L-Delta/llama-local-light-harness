# -*- coding: utf-8 -*-
"""grep 的纯标准库扫描实现：既可被 tools_fs 进程内调用，也可作为子进程脚本运行。

宿主进程路径（不在沙箱 worker 内）由 tools_fs 用 ``python -I -B core/grep_scan.py``
启动独立子进程并施加硬超时，避免灾难性回溯的正则持 GIL 卡死面板。子进程只导入
标准库与 core.paths（纯 pathlib），不导入 panelhwinfo / core.sandbox 这类重模块；
读取上限、命中上限与沙箱临时目录前缀由父进程在 JSON 请求里传入（权威值见
tools_catalog / core.sandbox.contract，下面同名常量只作默认值与一致性守卫）。

协议（stdin → stdout 各一行 UTF-8 JSON）：
    请求 {"root", "pattern", "include", "max_read_bytes", "max_hits",
          "max_files", "sandbox_prefix"}
    成功 {"ok": true, "hits": [...], "scanned": N, "full": bool}
    失败 {"ok": false, "error": "..."}
"""
from __future__ import annotations

import fnmatch
import json
import re
import sys
from pathlib import Path

# 与 tools_catalog.MAX_READ_BYTES / MAX_GREP_HITS 以及
# core.sandbox.contract.SANDBOX_TMP_PREFIX 保持一致；生产调用由 tools_fs 把权威值
# 显式传进来，tests/test_grep_timeout.py 有一致性守卫。
MAX_READ_BYTES = 400_000
MAX_GREP_HITS = 200
MAX_FILES = 3000
SANDBOX_TMP_PREFIX = ".tlh-sandbox-"

_PANEL_DIR = Path(__file__).resolve().parents[1]
if str(_PANEL_DIR) not in sys.path:
    # -I 隔离模式下脚本目录不在 sys.path，先补 panel 才能 import core.paths。
    sys.path.insert(0, str(_PANEL_DIR))

from core.paths import inside  # noqa: E402


def decode_bytes(b: bytes) -> str:
    """与 core.panelhwinfo.decode_bytes 同口径：utf-8 → gbk → utf-8 replace。"""
    for enc in ("utf-8", "gbk"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


def _is_sandbox_tmp(path: Path, root: Path, prefix: str) -> bool:
    """路径是否落在沙箱内部临时目录里（任意层级）；这类目录不属于工作区。"""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return False
    return any(part.startswith(prefix) for part in parts)


def scan(root: Path, pattern: str, *, include: str = "*",
         max_read_bytes: int = MAX_READ_BYTES, max_hits: int = MAX_GREP_HITS,
         max_files: int = MAX_FILES,
         sandbox_prefix: str = SANDBOX_TMP_PREFIX) -> dict:
    """扫描 root 下文件名匹配 include 的文件并逐行跑正则。

    返回 {"hits": [...], "scanned": N, "full": bool}；命中行格式、各项上限与
    scanned 计数口径和原 tools_fs._tool_grep 的循环逐字一致（scanned 在超过
    max_files 时也会 +1 再停）。
    """
    rx = re.compile(pattern)
    hits: list[str] = []
    scanned = 0
    full = False
    for path in root.rglob("*"):
        if full:
            break
        if not path.is_file():
            continue
        if _is_sandbox_tmp(path, root, sandbox_prefix):  # 沙箱内部 TEMP/HOME 不参与文件搜索
            continue
        if not inside(root, path):      # is_file() 会跟随符号链接
            continue
        if not fnmatch.fnmatch(path.name, include):
            continue
        try:
            if path.stat().st_size > max_read_bytes:
                continue
        except OSError:
            continue
        scanned += 1
        if scanned > max_files:
            break
        try:
            for n, line in enumerate(decode_bytes(path.read_bytes()).splitlines(), 1):
                if rx.search(line):
                    rel = str(path.relative_to(root)).replace("\\", "/")
                    hits.append(f"{rel}:{n}: {line.strip()[:200]}")
                    if len(hits) >= max_hits:
                        full = True
                        break
        except OSError:
            continue
    return {"hits": hits, "scanned": scanned, "full": full}


def _emit(obj: dict) -> None:
    try:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:  # 路径里可能有无法编码的孤立代理字符：退回 ASCII 转义
        data = json.dumps(obj, ensure_ascii=True).encode("ascii")
    sys.stdout.buffer.write(data + b"\n")
    sys.stdout.buffer.flush()


def main() -> int:
    try:
        req = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        result = scan(
            Path(req["root"]), req["pattern"],
            include=req.get("include", "*"),
            max_read_bytes=int(req["max_read_bytes"]),
            max_hits=int(req["max_hits"]),
            max_files=int(req["max_files"]),
            sandbox_prefix=req["sandbox_prefix"],
        )
        _emit({"ok": True, **result})
    except Exception as exc:  # noqa: BLE001 - 统一回 JSON 错误，父进程不会把半截结果当成功
        _emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
