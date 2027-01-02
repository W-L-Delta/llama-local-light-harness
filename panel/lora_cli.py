#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""启动脚本消费的 LoRA 参数入口（start-llama.ps1 / start-llama-common.sh 调用）。

子命令：

* ``args --conf <ini> --role <role> --exe <llama-server> [--format json|lines]``：
  读取该卡结构化已启用 LoRA（含 scale=0），校验文件/旧式 extra_args 冲突，探测
  ``--help`` 能力后输出 llama.cpp 参数。无启用项输出空列表；任何失败都写 stderr、
  以非零退出，绝不静默省略已启用 LoRA。
* ``budget --conf <ini> --role <role>``：输出该卡 LoRA 预算摘要（排障/测试用）。

只依赖标准库与 panel 内模块；由启动器以 argv 列表调用（不拼 shell）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PANEL_DIR = Path(__file__).resolve().parent
if str(PANEL_DIR) not in sys.path:
    sys.path.insert(0, str(PANEL_DIR))


def _utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except Exception:  # noqa: BLE001 - 老 Python/被重定向的流
            pass


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lora_cli")
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("args", "budget"):
        sub = actions.add_parser(name)
        sub.add_argument("--conf", required=True)
        sub.add_argument("--role", default="")
        sub.add_argument("--format", choices=("json", "lines"), default="json")
        if name == "args":
            sub.add_argument("--exe", default="")
    return parser


def _load_values(conf: str) -> dict:
    from config import parse_conf
    path = Path(str(conf or "").strip())
    if not str(conf or "").strip() or not path.is_file():
        raise ValueError("找不到配置文件：%s" % (conf or "(空)"))
    values = parse_conf(path)
    if not isinstance(values, dict) or not values:
        raise ValueError("配置文件为空或无法解析：%s" % path)
    return values


def _role(values: dict, raw: str) -> str:
    from config import cfg_get
    role = str(raw or "").strip().lower()
    if not role:
        role = str(cfg_get(values, "models", "active", "base") or "base").strip().lower()
    if not role or role.startswith("-") or "/" in role or "\\" in role or " " in role:
        raise ValueError("模型角色名非法：%r" % (raw,))
    return role


def _enabled(values: dict, role: str) -> list[dict]:
    from core import lora_store
    from config import cfg_get, model_section
    try:
        specs = list(lora_store.enabled_specs(values, role) or [])
    except Exception as exc:  # noqa: BLE001 - 读不到清单不能当没有 LoRA
        from core.lora_budget import LoraBudgetError
        raise LoraBudgetError("读取模型卡 LoRA 配置失败：%s" % exc) from exc
    raw = str(cfg_get(values, model_section(role), "lora_enabled", "") or "").strip()
    if raw and not specs:
        from core.lora_budget import LoraBudgetError
        raise LoraBudgetError(
            "模型卡 lora_enabled 有值但没有任何可识别的 LoRA ID（%s）；"
            "请重新勾选 LoRA 或修复配置后再试" % raw[:200])
    return specs


def _emit(data: dict, fmt: str, *, lines: list[str] | None = None) -> None:
    if fmt == "lines":
        for line in lines or []:
            sys.stdout.write(str(line) + "\n")
        return
    sys.stdout.write(json.dumps(data, ensure_ascii=True, sort_keys=True) + "\n")


def _cmd_args(opts) -> int:
    try:
        from core.lora_args import (LoraArgsError, conflict_check, launch_args, probe_help)
        from core.lora_budget import extra_text, public_summary, role_budget
        values = _load_values(opts.conf)
        role = _role(values, opts.role)
        specs = _enabled(values, role)
        conflict = conflict_check(specs, extra_text(values, role))
        if conflict.get("blocked"):
            raise LoraArgsError(str(conflict.get("message") or "LoRA 配置冲突"))
        args: list[str] = []
        if specs:
            exe = str(opts.exe or "").strip()
            if not exe:
                raise LoraArgsError("找不到 llama-server 可执行文件，无法探测 LoRA 支持；"
                                    "请检查 [llama] server_exe / bin 目录后重试")
            caps = probe_help(exe)["caps"]
            args = launch_args(specs, caps=caps)
        budget = role_budget(values, role)
        data = {"ok": True, "role": role, "args": args,
                "lora": public_summary(budget)}
        _emit(data, opts.format, lines=args)
        return 0
    except ValueError as exc:
        sys.stderr.write("LoRA 配置错误：" + str(exc) + "\n")
        return 2
    except Exception as exc:  # noqa: BLE001 - 启动器要 fail-closed 且可见
        sys.stderr.write("生成 LoRA 启动参数失败：%s: %s\n" % (type(exc).__name__, exc))
        return 2


def _cmd_budget(opts) -> int:
    try:
        from core.lora_budget import public_summary, role_budget
        values = _load_values(opts.conf)
        role = _role(values, opts.role)
        data = {"ok": True, "role": role, "lora": public_summary(role_budget(values, role))}
        if opts.format == "lines":
            sys.stdout.write(str(int(data["lora"]["total_bytes"])) + "\n")
        else:
            _emit(data, "json")
        return 0
    except ValueError as exc:
        sys.stderr.write("LoRA 配置错误：" + str(exc) + "\n")
        return 2
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write("LoRA 预算计算失败：%s: %s\n" % (type(exc).__name__, exc))
        return 2


def main(argv=None) -> int:
    _utf8_stdio()
    opts = _parser().parse_args(argv)
    if opts.action == "args":
        return _cmd_args(opts)
    return _cmd_budget(opts)


if __name__ == "__main__":
    raise SystemExit(main())
