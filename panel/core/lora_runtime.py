# -*- coding: utf-8 -*-
"""运行中 llama-server 的 LoRA 缩放同步（下一回合开始前调用）。

安全语义（对应设计 §4.2/§4.3）：

* **时序**：调用方必须在回合开始前、发起任何模型请求之前调用 ``sync_for_turn``；
  本模块只在同步完成（或 no-op）后返回；当前正在生成的回合不受影响。
* **实例级**：每次同步都 ``GET /props`` 与 ``GET /lora-adapters`` 读取**该实例当前**
  的构建与适配器列表（路径/顺序/id），按路径映射到卡上保存的启用项，只对已加载的
  适配器按实例返回的 id ``POST /lora-adapters``；不在不同实例间复用索引。
* **构建门槛**：``/props build_info`` 必须能解析且 >= b12410（含 llama.cpp PR #30367：
  改 LoRA scale 后不再复用旧权重的 KV/前缀缓存）；未知/旧构建直接拒绝，不假装成功。
* **无运行实例**：该卡没有正在运行的实例（未启动/未在常驻集合/非当前 active 卡/
  ``/props`` 连不上）直接返回 no-op（返回 dict，``attempted=False``）；下次启动按保存值加载。
* **未加载的启用项**：不修改、不假装生效，列在结果的 ``unloaded`` 并给出
  ``needs_restart``（需应用并重启加载）；不因此中断本回合。
* **失败可见可重试**：服务存在但接口报错/版本过旧/缺少适配器/验证不一致时抛
  ``LoraSyncError``（含可行动信息与 code）；本模块不落失败状态，下一条消息重试同步。
"""
from __future__ import annotations

import os
from typing import Any, Mapping

import config

from core.lora_args import normalize_scale, runtime_scale_allowed, build_number, parse_build

# 失败后下一条消息会再次调用 sync_for_turn 重试（本模块不缓存/不跳过）。
SCALE_EPSILON = 1e-6
VERIFY_EPSILON = 1e-3
DEFAULT_TIMEOUT = 2.0


class LoraSyncError(RuntimeError):
    """运行时缩放无法安全同步；消息带可行动信息，调用方应展示给操作者。"""

    def __init__(self, message: str, *, code: str = "lora_sync_failed",
                 port: int = 0, build: str = "", retryable: bool = True,
                 action: str = ""):
        super().__init__(message)
        self.code = str(code)
        self.port = int(port or 0)
        self.build = str(build or "")
        self.retryable = bool(retryable)
        self.action = str(action or "")


def _role_of(view: Any) -> str:
    if isinstance(view, str):
        return view.strip().lower()
    role = getattr(view, "role", "")
    if not role and isinstance(view, Mapping):
        role = view.get("role", "")
    return str(role or "").strip().lower()


def _norm_path(path: Any) -> str:
    text = str(path or "").strip()
    if not text:
        return ""
    return os.path.normcase(os.path.normpath(text))


def _http_get(url: str, timeout: float):
    from core.proc_panel import http_json
    return http_json(url, timeout)


def _http_post(url: str, payload, timeout: float):
    from core.proc_panel import http_json
    return http_json(url, timeout, payload=payload)


def _resolve_base(role: str, values: dict) -> tuple[str, int, str]:
    """返回 (base_url, port, reason)；reason 非空表示该卡没有可同步的运行实例。"""
    from core.proc_pool import pool_cfg, pool_port_map
    from core.proc_server import server_port
    active = str(config.cfg_get(values, "models", "active", "base") or "base").strip().lower()
    try:
        cfg = pool_cfg(values)
    except Exception:  # noqa: BLE001 - 读不到池配置时只按单实例判断
        cfg = {"enabled": False}
    if cfg.get("enabled"):
        ports = pool_port_map(values) or {}
        port = ports.get(role)
        if port:
            return "http://127.0.0.1:%d" % int(port), int(port), ""
        # 常驻集合之外的卡只有作为当前 active 单实例时才可能是那张卡的实例；
        # 不能拿别的卡的端口来同步（实例级、不能跨实例复用索引）。
        if role == active:
            p = int(server_port(values))
            return "http://127.0.0.1:%d" % p, p, ""
        return "", 0, "not_pool_member"
    if role != active:
        return "", 0, "not_active_role"
    p = int(server_port(values))
    return "http://127.0.0.1:%d" % p, p, ""


def _noop(reason: str, **extra) -> dict:
    out = {"attempted": False, "synced": False, "changed": [], "unchanged": [],
           "unloaded": [], "not_configured": [], "needs_restart": False,
           "reason": reason, "messages": [], "cache_safe": True}
    out.update(extra)
    return out


def _scale(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        raise LoraSyncError("运行实例 /lora-adapters 返回了非法 scale：%r" % (value,),
                            code="bad_adapter_list") from None


def _enabled_specs(values: dict, role: str) -> list[dict]:
    from core import lora_store
    try:
        return list(lora_store.enabled_specs(values, role) or [])
    except Exception as exc:  # noqa: BLE001 - 读不到清单不能假装没有 LoRA
        raise LoraSyncError("读取模型卡 LoRA 配置失败：%s" % exc, code="config_error") from exc


def _load_adapters(base: str, http_get, timeout: float, port: int, build: str) -> list[dict]:
    try:
        data = http_get(base + "/lora-adapters")
    except Exception as exc:  # noqa: BLE001 - 服务存在但接口失败必须可见
        raise LoraSyncError(
            "读取运行实例 LoRA 适配器列表失败（%s/lora-adapters）：%s；"
            "当前无法确认已加载适配器，未修改缩放。下一条消息会重试；也可应用并重启"
            % (base, exc), code="adapters_get_failed", port=port, build=build) from exc
    if not isinstance(data, list):
        raise LoraSyncError(
            "运行实例的 /lora-adapters 返回格式异常（期望列表）：%r；"
            "该构建可能不支持 LoRA 适配器接口，请升级 llama.cpp 或应用并重启"
            % (type(data).__name__,), code="adapters_bad_shape", port=port, build=build)
    out: list[dict] = []
    for index, item in enumerate(data):
        if not isinstance(item, Mapping):
            raise LoraSyncError("运行实例 /lora-adapters 第 %d 项格式异常：%r" % (index, item),
                                code="adapters_bad_shape", port=port, build=build)
        aid = item.get("id", index)
        try:
            aid = int(aid)
        except (TypeError, ValueError):
            raise LoraSyncError("运行实例 /lora-adapters 第 %d 项缺少可用 id：%r"
                                % (index, item.get("id")),
                                code="adapters_bad_shape", port=port, build=build) from None
        out.append({"id": aid, "path": str(item.get("path") or ""),
                    "scale": _scale(item.get("scale", 1.0)), "index": index})
    return out


def sync_instance(port: int, role: str, values: dict, *, base: str = "",
                  http_get=None, http_post=None, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """对一个确定的实例端口执行同步（供 ``sync_for_turn`` 与测试使用）。"""
    get = http_get or (lambda url: _http_get(url, timeout))
    post = http_post or (lambda url, payload: _http_post(url, payload, timeout))
    base_url = (str(base or "").rstrip("/") or "http://127.0.0.1:%d" % int(port))

    try:
        props = get(base_url + "/props")
    except Exception:  # noqa: BLE001 - /props 连不上 = 该卡没有运行实例
        return _noop("no_instance", port=int(port), role=role, base=base_url)
    if not isinstance(props, Mapping):
        raise LoraSyncError("运行实例 /props 返回格式异常，无法确认构建版本；已拒绝运行时缩放",
                            code="props_bad_shape", port=port)
    build_info = str(props.get("build_info") or "")
    parsed = parse_build(build_info)
    if not parsed:
        raise LoraSyncError(
            "无法识别运行中的 llama.cpp 构建版本（/props build_info=%r）；运行时改 LoRA scale "
            "需要 b%d 及以上（含缓存修复 PR #30367），已拒绝运行时缩放。请升级 llama.cpp，"
            "或修改 scale 后应用并重启" % (build_info, _min_build()),
            code="build_unknown", port=port, build=build_info, retryable=False,
            action="升级 llama.cpp 或应用并重启")
    if not runtime_scale_allowed(build_info):
        raise LoraSyncError(
            "当前运行构建 b%d（%s）不支持安全的运行时 LoRA 缩放：需要 b%d 及以上"
            "（含 llama.cpp PR #30367 的 KV/前缀缓存修复）；已拒绝运行时缩放，未修改任何 scale。"
            "请升级 llama.cpp，或修改 scale 后应用并重启（重启会按保存值加载并清空缓存）"
            % (parsed[0], build_info or "未知版本", _min_build()),
            code="build_too_old", port=port, build=build_info, retryable=False,
            action="升级 llama.cpp 或应用并重启")

    role = str(role or "").strip().lower()
    specs = _enabled_specs(values, role)
    adapters = _load_adapters(base_url, get, timeout, int(port), build_info)
    by_path: dict[str, list[dict]] = {}
    for adapter in adapters:
        key = _norm_path(adapter.get("path"))
        if key:
            by_path.setdefault(key, []).append(adapter)

    changed: list[dict] = []
    pending: list[tuple[int, dict]] = []
    unchanged: list[dict] = []
    unloaded: list[dict] = []
    configured_paths: set[str] = set()
    for spec in specs:
        if not isinstance(spec, Mapping):
            continue
        name = str(spec.get("name") or spec.get("id") or "LoRA")
        path = str(spec.get("path") or "")
        key = _norm_path(path)
        if key:
            configured_paths.add(key)
        loaded = by_path.get(key, []) if key else []
        if not loaded:
            unloaded.append({"id": str(spec.get("id") or ""), "name": name, "path": path})
            continue
        if len(loaded) > 1:
            raise LoraSyncError(
                "运行实例里同一 LoRA 路径被加载了多次（%s），无法安全按路径映射到唯一适配器 id；"
                "已拒绝修改缩放，请应用并重启使启用集合唯一" % path,
                code="duplicate_adapter", port=port, build=build_info)
        adapter = loaded[0]
        target = normalize_scale(spec.get("scale", 1.0))
        current = float(adapter["scale"])
        row = {"id": adapter["id"], "path": path, "name": name,
               "from": current, "to": target}
        if abs(current - target) > SCALE_EPSILON:
            pending.append((adapter["index"], row))
        else:
            unchanged.append(row)

    not_configured = [
        {"id": a["id"], "path": a["path"], "scale": a["scale"]}
        for a in adapters if _norm_path(a["path"]) not in configured_paths
    ]
    messages: list[str] = []
    if unloaded:
        messages.append(
            "有 %d 个已启用 LoRA 尚未加载到运行实例：%s；缩放需先应用并重启加载后再同步"
            % (len(unloaded), "、".join(u["name"] for u in unloaded)))
    result = {
        "attempted": True, "synced": False, "changed": [], "unchanged": unchanged,
        "unloaded": unloaded, "not_configured": not_configured,
        "needs_restart": bool(unloaded), "reason": "",
        "port": int(port), "role": role, "base": base_url, "build": build_info,
        "build_number": parsed[0], "cache_safe": True,
        # 该实例当前实际适配器列表（路径/顺序/实例返回的 id），映射只在本实例内有效
        "adapters": [{"id": a["id"], "path": a["path"], "scale": a["scale"],
                      "index": a["index"]} for a in adapters],
        "cache_basis": "llama.cpp b%d+（PR #30367 修复运行时 scale 变化后的旧权重 KV/前缀缓存复用）"
                       % _min_build(),
        "messages": messages,
    }
    if not pending:
        result["reason"] = "up_to_date"
        return result
    pending.sort(key=lambda item: item[0])
    for _, row in pending:
        changed.append(row)
    payload = [{"id": row["id"], "scale": row["to"]} for row in changed]
    try:
        post(base_url + "/lora-adapters", payload)
    except Exception as exc:  # noqa: BLE001 - 失败可见且下一条消息可重试
        raise LoraSyncError(
            "运行时 LoRA 缩放同步失败（POST %s/lora-adapters）：%s；未假定生效。"
            "下一条消息开始前会再次尝试；也可应用并重启" % (base_url, exc),
            code="post_failed", port=port, build=build_info) from exc
    # 回读确认服务端确实接受（不假装成功）
    after = _load_adapters(base_url, get, timeout, int(port), build_info)
    by_id = {a["id"]: a for a in after}
    for row in changed:
        now = by_id.get(row["id"])
        if now is None or _norm_path(now.get("path")) != _norm_path(row["path"]) \
                or abs(float(now["scale"]) - float(row["to"])) > VERIFY_EPSILON:
            raise LoraSyncError(
                "已提交 LoRA 缩放但运行实例回读不一致（%s：期望 scale %s，实际 %s）；"
                "未假定生效。下一条消息会重试；也可应用并重启"
                % (row["name"], row["to"],
                   None if now is None else now["scale"]),
                code="verify_failed", port=port, build=build_info)
    result["synced"] = True
    result["changed"] = changed
    result["reason"] = "synced"
    return result


def _min_build() -> int:
    from core.lora_args import RUNTIME_SCALE_MIN_BUILD
    return int(RUNTIME_SCALE_MIN_BUILD)


def sync_for_turn(view, *, base=None, values: Mapping | None = None,
                  http_get=None, http_post=None, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """在下一条消息开始前同步该卡在运行实例里的 LoRA 缩放。

    ``view``：``SessionView``（读 ``role``）或角色名字符串。
    ``base``：可选；配置 dict（同 ``values``，测试/调用方注入），或 ``http://...`` 实例基址。
    ``values``：配置 dict；缺省 ``config.parse_conf()``。
    返回 dict（``attempted/synced/changed/unloaded/messages/reason/...``）；
    失败抛 ``LoraSyncError``。无运行实例/no-op 不抛。
    """
    role = _role_of(view)
    if not role:
        return _noop("no_role")
    vals: dict
    base_url = ""
    if isinstance(base, Mapping):
        vals = dict(base)
    elif isinstance(base, str) and base.startswith(("http://", "https://")):
        base_url = base.rstrip("/")
        vals = dict(values) if isinstance(values, Mapping) else None
    else:
        vals = dict(values) if isinstance(values, Mapping) else None
    if vals is None:
        try:
            vals = config.parse_conf()
        except Exception as exc:  # noqa: BLE001 - 读不到配置不能凭空同步
            raise LoraSyncError("读取配置失败，无法同步 LoRA 缩放：%s" % exc,
                                code="config_error") from exc
    section = config.model_section(role)
    enabled = str(config.cfg_get(vals, section, "lora_enabled", "") or "").strip()
    if not enabled:
        return _noop("no_lora_enabled", role=role)
    if base_url:
        # 显式实例基址：不做端口解析，直接按该实例同步（仍读取 /props 判断构建）。
        port = 0
    else:
        base_url, port, reason = _resolve_base(role, vals)
        if reason:
            return _noop(reason, role=role)
    result = sync_instance(port, role, vals, base=base_url, http_get=http_get,
                           http_post=http_post, timeout=timeout)
    if not result.get("attempted"):
        result["role"] = role
    return result
