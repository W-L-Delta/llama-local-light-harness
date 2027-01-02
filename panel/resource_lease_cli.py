#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨进程模型加载租约的启动脚本入口。

start-llama.ps1 / start-llama-common.sh 在拉起 llama-server 前调用：
- acquire：按模型卡估算 RAM/VRAM，申请共享模型加载租约（排队/超时/缺探测信息拒绝）；
- release：按 lease_id 释放；按 role/origin 清理启动脚本的临时记录；
- status：输出共享租约与当前探测来源，便于排障。

成功 acquire 后进程退出不会释放记录：记录带 TTL，启动器在服务就绪后再调用 release。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

PANEL_DIR = Path(__file__).resolve().parent
if str(PANEL_DIR) not in sys.path:
    sys.path.insert(0, str(PANEL_DIR))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="resource_lease_cli")
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("acquire", "release", "status"):
        sub = actions.add_parser(name)
        sub.add_argument("--role", default="")
        sub.add_argument("--conf", default="")
        sub.add_argument("--slot", default="load")
        sub.add_argument("--origin", default="launcher")
        sub.add_argument("--lease-id", default="")
        sub.add_argument("--timeout-ms", type=int, default=120000)
        sub.add_argument("--ttl-seconds", type=float, default=300.0)
        sub.add_argument("--format", choices=("json", "id"), default="json")
    return parser


def _emit(data: dict, fmt: str) -> None:
    if fmt == "id":
        if data.get("ok"):
            lease_id = str(data.get("lease_id") or "")
            if lease_id:
                print(lease_id)
        else:
            print(str(data.get("error") or "资源准入未通过"), file=sys.stderr)
        return
    print(json.dumps(data, ensure_ascii=False, sort_keys=True))


def _acquire(options) -> tuple[dict, int]:
    from config import parse_conf
    from core import resource_runtime, resource_shared
    from core.resource_governor import ResourceGovernorError
    from models import build_models

    role = str(options.role or "").strip().lower()
    if not role:
        return {"ok": False, "error": "缺少 --role", "code": "invalid_role"}, 3
    slot = str(options.slot or "load").strip().lower() or "load"
    origin = str(options.origin or "launcher").strip() or "launcher"
    ttl = max(1.0, float(options.ttl_seconds or 0.0))
    timeout_ms = max(0, int(options.timeout_ms))
    try:
        values = parse_conf()
        info = (build_models(values) or {}).get(role)
        if info is None:
            return {"ok": False, "error": f"未知模型槽位：{role}", "code": "unknown_role",
                    "role": role}, 3
        plan = resource_runtime.model_load_plan(role, values=values, info=info)
        if plan.get("known"):
            handle = resource_runtime.acquire_model_load(
                role, plan=plan, owner="background", timeout_ms=timeout_ms,
                slot=slot, source=origin, ttl_seconds=ttl)
            if handle is not None:
                resources = resource_runtime.governor().snapshot().get("resources") or {}
                admitted_ram = int(getattr(handle.lease, "ram_bytes", 0) or 0)
                admitted_vram = int(getattr(handle.lease, "vram_bytes", 0) or 0)
                return {"ok": True, "lease_id": handle.shared_lease_id, "role": role,
                        "slot": slot, "origin": origin,
                        "ram_bytes": admitted_ram, "vram_bytes": admitted_vram,
                        "waited_ms": int(handle.waited_ms or 0),
                        "probe_source": resources.get("vram_source") or resources.get("source") or "",
                        "vram_fallback_to_ram": bool(
                            int(plan.get("vram_bytes") or 0) > 0 and admitted_vram == 0)}, 0
        # 估算不足时不跳过槽位互斥，仍登记一条 0 字节的共享记录。
        governor = resource_runtime.governor()
        resources = governor.snapshot().get("resources") or {}
        shared = resource_shared.acquire(
            role, slot=slot, ram_bytes=0, vram_bytes=0, resources=resources,
            source=origin, timeout_ms=timeout_ms, ttl_seconds=ttl)
        return {"ok": True, "lease_id": shared.lease_id, "role": role, "slot": slot,
                "origin": origin, "ram_bytes": 0, "vram_bytes": 0,
                "waited_ms": shared.waited_ms, "plan_known": False,
                "probe_source": resources.get("vram_source") or resources.get("source") or ""}, 0
    except ResourceGovernorError as exc:
        return {"ok": False, "error": str(exc), "code": str(getattr(exc, "code", "") or "error"),
                "role": role, "slot": slot}, 3
    except Exception as exc:  # noqa: BLE001 - 启动器必须拿到明确失败而不是 traceback
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "code": "internal_error", "role": role, "slot": slot}, 3


def _release(options) -> tuple[dict, int]:
    from core import resource_shared
    from core.resource_governor import ResourceGovernorError

    try:
        lease_id = str(options.lease_id or "").strip()
        if lease_id:
            removed = 1 if resource_shared.release(lease_id) else 0
        else:
            removed = resource_shared.release_matching(
                role=str(options.role or ""), origin=str(options.origin or ""),
                ephemeral_only=True)
        return {"ok": True, "released": removed, "lease_id": lease_id}, 0
    except ResourceGovernorError as exc:
        return {"ok": False, "error": str(exc), "code": str(getattr(exc, "code", "") or "error")}, 3
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 3


def _status(options) -> tuple[dict, int]:
    from core import resource_runtime, resource_shared

    try:
        shared = resource_shared.snapshot()
        resources = resource_runtime.governor().snapshot().get("resources") or {}
        return {"ok": True, "leases": shared.get("leases") or [],
                "error": shared.get("error") or "", "path": shared.get("path") or "",
                "resources": {"source": resources.get("source") or "",
                              "vram_source": resources.get("vram_source") or "",
                              "vram": resources.get("vram") or {},
                              "ram": resources.get("ram") or {}}}, 0
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 3


def main(argv: list[str] | None = None) -> int:
    options = _parser().parse_args(argv)
    if options.conf:
        os.environ["LLAMA_PANEL_CONF"] = str(options.conf)
    if options.action == "acquire":
        data, code = _acquire(options)
    elif options.action == "release":
        data, code = _release(options)
    else:
        data, code = _status(options)
    _emit(data, options.format)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
