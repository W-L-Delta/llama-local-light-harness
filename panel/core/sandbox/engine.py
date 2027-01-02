# -*- coding: utf-8 -*-
"""沙箱平台适配层的 core 逻辑（平台无关）。

这里负责：请求级别 -> 实际可用级别、缺失能力、降级、操作者风险确认、平台调用路由。
平台差异只通过 registry 选的 adapter 实现；这里不写 if win/linux。
"""
from __future__ import annotations

import hashlib
import json
import sys
import threading
from typing import Any, Callable, Mapping

from .contract import (
    FEATURE_LABELS, HOST_TOOLS, L0, LEVEL_LABELS, LEVEL_REQUIRES, LEVELS, OFF,
    ProbeResult, RunSpec, SandboxBackend, SandboxConsentRequired, SandboxError,
    SandboxUnavailable,
)
from . import audit
from .registry import get_backend

_CACHE: dict[str, ProbeResult] = {}
_CACHE_LOCK = threading.Lock()

# 未配置 [sandbox]、缺 level、留空或写成未知值时的请求档位；只有显式关闭词才得到 OFF。
DEFAULT_LEVEL = "L2"
DEFAULT_REQUESTED = DEFAULT_LEVEL


def reset_probe_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _normalize_requested(raw: Any) -> str | None:
    text = str(raw or "").strip()
    if not text:
        return OFF
    lower = text.lower()
    if lower in ("off", "0", "false", "disabled", "none"):
        return OFF
    if lower in ("l0", "未隔离"):
        return OFF
    if lower in ("l1", "1", "file", "文件"):
        return "L1"
    if lower in ("l2", "2", "net", "网络"):
        return "L2"
    if lower in ("l3", "3", "strict", "严格"):
        return "L3"
    return None


def normalize_requested(raw: Any) -> str | None:
    """公开的显式归一：空=OFF、未知=None（默认档位策略见 requested_from_values）。"""
    return _normalize_requested(raw)


def requested_from_values(values: Mapping[str, Any] | None = None) -> str:
    """取请求档位：缺段/缺键/留空/未知值按 DEFAULT_LEVEL，显式关闭词得到 OFF。

    ``values`` 为 None 时读取 ``parse_conf()``；传入空 mapping 或缺 ``[sandbox]`` 段
    都视为未配置。默认语义只在这里生效：``_normalize_requested`` 的显式 API 语义
    保持为空串=OFF、未知=None，供 ``set_requested_level`` 校验使用。
    """
    if values is None:
        from config import parse_conf
        values = parse_conf()
    section = (values or {}).get("sandbox")
    raw = section.get("level") if isinstance(section, Mapping) else None
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return DEFAULT_REQUESTED
    level = _normalize_requested(raw)
    return level if level is not None else DEFAULT_REQUESTED


def _probe(backend: SandboxBackend | None, *, refresh: bool = False) -> tuple[SandboxBackend, ProbeResult]:
    backend = backend or get_backend()
    name = str(getattr(backend, "name", "backend") or "backend")
    if not refresh:
        with _CACHE_LOCK:
            cached = _CACHE.get(name)
        if cached is not None:
            return backend, cached
    probe = backend.probe()
    if not isinstance(probe, ProbeResult):
        raise SandboxError("沙箱 adapter probe 返回了非法结果")
    with _CACHE_LOCK:
        _CACHE[name] = probe
    return backend, probe


def _supported_level(features: Mapping[str, bool]) -> str:
    for level in reversed(LEVELS):
        if all(features.get(name) for name in LEVEL_REQUIRES[level]):
            return level
    return L0


def _effective_for(requested: str, supported: str) -> str:
    if requested == OFF:
        return OFF
    if requested not in LEVELS:
        return OFF
    if supported == L0:
        return L0
    # 选了较低级别时不自动套更高级别；只处理请求高于可用的情况。
    return requested if LEVELS.index(requested) <= LEVELS.index(supported) else supported


def _signature(requested: str, effective: str, probe: ProbeResult) -> str:
    features = {k: bool(v) for k, v in sorted(probe.features.items())}
    raw = json.dumps({
        "backend": probe.backend,
        "requested": requested,
        "effective": effective,
        "features": features,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _status_dict(probe: ProbeResult, requested: str, ack: str = "") -> dict[str, Any]:
    features = {k: bool(v) for k, v in probe.features.items()}
    supported = _supported_level(features)
    effective = _effective_for(requested, supported)
    degraded = requested in LEVELS and effective != requested
    missing: list[str] = []
    if requested in LEVELS:
        missing = [name for name in LEVEL_REQUIRES[requested] if not features.get(name)]
    sig = _signature(requested, effective, probe) if degraded else ""
    consent_required = bool(degraded and ack != sig)
    return {
        "enabled": requested != OFF,
        "requested": requested,
        "supported": supported,
        "effective": effective,
        "degraded": bool(degraded),
        "missing": missing,
        "missing_labels": [FEATURE_LABELS.get(x, x) for x in missing],
        "consent_required": consent_required,
        "consent_signature": sig,
        "backend": probe.backend,
        "features": features,
        "feature_labels": {k: FEATURE_LABELS.get(k, k) for k in features},
        "reasons": dict(probe.reasons),
        "details": dict(probe.details),
        "levels": [OFF] + list(LEVELS),
        "level_labels": dict(LEVEL_LABELS),
        "feature_requirements": {k: list(v) for k, v in LEVEL_REQUIRES.items()},
    }


def _ack_from_values(values: Mapping[str, Any] | None = None) -> str:
    if values is None:
        from config import parse_conf
        values = parse_conf()
    section = (values or {}).get("sandbox")
    if not isinstance(section, Mapping):
        return ""
    return str(section.get("ack", "") or "").strip()


def status(*, refresh: bool = False, backend: SandboxBackend | None = None,
           values: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """带缓存地探测平台能力，返回请求/实际级别和风险确认状态。"""
    backend, probe = _probe(backend, refresh=refresh)
    requested = requested_from_values(values)
    return _status_dict(probe, requested, _ack_from_values(values))


def set_requested_level(level: Any, *, backend: SandboxBackend | None = None) -> dict[str, Any]:
    """控制台改请求级别；清掉旧确认，避免把旧降级同意的签名带过去。"""
    normalized = _normalize_requested(level)
    if normalized is None:
        raise ValueError("沙箱级别只能是 off / L1 / L2 / L3")
    from config import update_conf
    update_conf({"sandbox": {"level": normalized, "ack": ""}})
    audit.write({"event": "level-set", "level": normalized})
    reset_probe_cache()
    return status(backend=backend)


def accept_downgrade(*, backend: SandboxBackend | None = None) -> dict[str, Any]:
    """显式承担当前降级的风险（只绑定当前请求/能力组合）。"""
    backend, probe = _probe(backend, refresh=True)
    requested = requested_from_values()
    st = _status_dict(probe, requested, _ack_from_values())
    if not st["degraded"]:
        return st
    from config import update_conf
    update_conf({"sandbox": {"ack": st["consent_signature"]}})
    audit.write({
        "event": "risk-accepted", "requested": requested, "effective": st["effective"],
        "missing": list(st["missing"]), "signature": st["consent_signature"],
        "backend": st["backend"],
    })
    return _status_dict(probe, requested, st["consent_signature"])


def is_host_tool(name: str) -> bool:
    return str(name or "") in HOST_TOOLS


def cleanup_on_startup(*, backend: SandboxBackend | None = None) -> dict[str, Any]:
    """启动时回收上次遗留的沙箱资源（平台适配器可选生命周期钩子）。

    适配器没有该钩子（或当前平台无持久资源）时返回 ``{"supported": False}``；
    适配器自己负责 best-effort，调用方仍应包 try/except，失败只记日志不阻塞启动。
    """
    backend = backend or get_backend()
    fn = getattr(backend, "cleanup_stale", None)
    if not callable(fn):
        return {"supported": False}
    result = fn()
    return dict(result) if isinstance(result, Mapping) else {"supported": True}


def cleanup_on_exit(*, backend: SandboxBackend | None = None) -> dict[str, Any]:
    """退出时回收本安装记录的沙箱资源（平台适配器可选生命周期钩子）。"""
    backend = backend or get_backend()
    fn = getattr(backend, "cleanup_on_exit", None)
    if not callable(fn):
        fn = getattr(backend, "cleanup", None)
    if not callable(fn):
        return {"supported": False}
    result = fn()
    return dict(result) if isinstance(result, Mapping) else {"supported": True}


def cleanup_all(extra_dirs: Any = None, extra_workspaces: Any = None, *,
                extra_panels: Any = None, extra_state_files: Any = None,
                dry_run: bool = False,
                backend: SandboxBackend | None = None) -> dict[str, Any]:
    """转发到平台 adapter 的一次性历史清理入口（目前仅 Windows 实现）。

    不自动调用；只清理 TLH 自己的 profile/SID/别名/ACE。平台没有实现时返回
    ``{"supported": False, "error": ...}``，不会做任何修改。
    """
    backend = backend or get_backend()
    module = sys.modules.get(type(backend).__module__)
    fn = getattr(module, "cleanup_all", None) if module is not None else None
    if not callable(fn):
        return {"supported": False, "error": "当前平台没有一次性清理入口"}
    result = fn(extra_dirs=extra_dirs, extra_workspaces=extra_workspaces,
                extra_panels=extra_panels, extra_state_files=extra_state_files,
                dry_run=dry_run)
    return dict(result) if isinstance(result, Mapping) else {}


def _fallback_result(fallback: Callable[[], Mapping[str, Any]] | None) -> Mapping[str, Any]:
    if fallback is None:
        raise SandboxUnavailable("沙箱未隔离，且调用方没有提供显式回落执行器")
    return fallback()


def _normalize_profile(raw: Any) -> str:
    profile = str(raw or "").strip().lower()
    if profile in ("", "workspace"):
        return "workspace"
    if profile == "readonly":
        return "readonly"
    raise SandboxError(f"未知的执行档案：{raw}（只支持 workspace / readonly）")


def _normalize_memory_mb(raw: Any) -> int:
    if raw is None or raw == 0:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise SandboxError("memory_mb 必须是非负整数（MiB）")
    return int(raw)


def run_tool(name: str, args: Mapping[str, Any], workspace: str, permission: str, *,
             fallback: Callable[[], Mapping[str, Any]] | None = None,
             backend: SandboxBackend | None = None,
             values: Mapping[str, Any] | None = None,
             timeout: float | None = None,
             profile: str = "", memory_mb: int | None = None) -> Mapping[str, Any]:
    """执行一个触宿主机工具。

    只有显式请求沙箱且已确认降级风险时，L0 才允许回落 fallback；
    沙箱启动/执行失败绝不静默回落。

    ``profile="readonly"`` 要求文件系统只读、禁网和内存配额由平台原生落实：沙箱关闭、
    缺少文件/网络隔离能力时不回落、直接抛 ``SandboxUnavailable``。``memory_mb>0`` 时
    把配额传给平台 adapter（不支持则 adapter 失败，调用方按沙箱失败处理）。
    """
    if name not in HOST_TOOLS:
        raise SandboxError(f"不是需要沙箱的工具：{name}")
    normalized_profile = _normalize_profile(profile)
    memory = _normalize_memory_mb(memory_mb)
    readonly = normalized_profile == "readonly"
    requested = requested_from_values(values)
    if readonly and requested == OFF:
        raise SandboxUnavailable("只读档案需要启用原生沙箱；沙箱关闭时不会回落执行")
    if requested == OFF:
        # 显式关闭：不探测、不创建平台资源，保持原执行路径。
        return _fallback_result(fallback)
    backend, probe = _probe(backend)
    st = _status_dict(probe, requested, _ack_from_values(values))
    if readonly and not (probe.features.get("fs_isolation")
                         and probe.features.get("net_isolation")):
        audit.write({
            "event": "blocked", "reason": "readonly-unsupported", "tool": str(name),
            "workspace": str(workspace or ""), "permission": str(permission or "off"),
            "requested": requested, "effective": st["effective"],
            "missing": list(st["missing"]), "backend": st["backend"],
            "features": {k: bool(v) for k, v in probe.features.items()},
        })
        raise SandboxUnavailable(
            "当前平台缺少文件或网络隔离能力，无法提供只读档案（不会回落到面板进程）")

    if st["degraded"] and st["consent_required"]:
        audit.write({
            "event": "blocked", "reason": "consent-required", "tool": str(name),
            "workspace": str(workspace or ""), "permission": str(permission or "off"),
            "requested": requested, "effective": st["effective"],
            "missing": list(st["missing"]), "backend": st["backend"],
        })
        raise SandboxConsentRequired(
            "沙箱请求级别高于当前可用级别（缺少："
            + " / ".join(st["missing_labels"] or ["未知"])
            + "），尚未确认风险；在控制台右下「harness 功能（全局）」的沙箱里确认后才会执行。",
            st,
        )
    if st["effective"] == L0:
        # 显式同意后的“无原生隔离”回落；不是静默降级。
        audit.write({
            "event": "fallback", "reason": "no-isolation", "tool": str(name),
            "workspace": str(workspace or ""), "permission": str(permission or "off"),
            "requested": requested, "effective": st["effective"],
            "missing": list(st["missing"]), "backend": st["backend"],
        })
        return _fallback_result(fallback)
    spec = RunSpec(
        tool=str(name), args=dict(args or {}), workspace=str(workspace or ""),
        permission=str(permission or "off"), sandbox_level=st["effective"],
        profile=normalized_profile, memory_mb=memory,
        **({"timeout": float(timeout)} if timeout is not None else {}),
    )
    try:
        result = backend.run(spec)
    except SandboxError as exc:
        audit.write({
            "event": "error", "tool": str(name), "workspace": str(workspace or ""),
            "requested": requested, "effective": st["effective"],
            "backend": st["backend"], "error": str(exc)[:500],
        })
        raise
    except Exception as exc:  # noqa: BLE001 - adapter/worker 异常一律按沙箱失败，不回退
        audit.write({
            "event": "error", "tool": str(name), "workspace": str(workspace or ""),
            "requested": requested, "effective": st["effective"],
            "backend": st["backend"],
            "error": f"{type(exc).__name__}: {exc}"[:500],
        })
        raise SandboxError(f"沙箱执行失败：{type(exc).__name__}: {exc}") from exc
    if not isinstance(result, Mapping):
        audit.write({
            "event": "error", "tool": str(name), "workspace": str(workspace or ""),
            "requested": requested, "effective": st["effective"],
            "backend": st["backend"], "error": "adapter 返回了非法工具结果",
        })
        raise SandboxError("沙箱 adapter 返回了非法工具结果")
    audit.write({
        "event": "run", "tool": str(name), "workspace": str(workspace or ""),
        "permission": str(permission or "off"), "requested": requested,
        "effective": st["effective"], "backend": st["backend"],
        "profile": normalized_profile, "memory_mb": memory,
    })
    return result
