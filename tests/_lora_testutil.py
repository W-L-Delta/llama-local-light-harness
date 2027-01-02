# -*- coding: utf-8 -*-
"""LoRA 测试共享夹具（非测试模块：名字不以 test 开头）。"""
import os
from pathlib import Path


def fake_help_exe(tmp: Path, text: str, name: str = "llama-server"):
    """生成一个 `--help` 输出指定文本的假 llama-server（Windows 用 .cmd，POSIX 用脚本）。"""
    if os.name == "nt":
        p = tmp / (name + ".cmd")
        lines = ["@echo off"] + ["echo " + ln for ln in text.splitlines()]
        p.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
        return p
    p = tmp / name
    p.write_text("#!/bin/sh\ncat <<'EOF'\n" + text + "\nEOF\n", encoding="utf-8")
    p.chmod(0o755)
    return p
