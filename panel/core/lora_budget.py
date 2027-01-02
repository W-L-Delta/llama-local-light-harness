# -*- coding: utf-8 -*-
"""LoRA 资源预算与精调联动辅助（纯汇总，不启动进程、不写配置）。

统一口径：
* 结构化启用项来自 ``core.lora_store.enabled_specs(values, role)``（含 scale=0 的项，
  顺序即启用顺序）；旧式 ``extra_args`` 里的 ``--lora*`` 也解析进来（同卡合并计入）。
* 保守上界：每个适配器按**文件大小全额**计入预算（不按 scale、不按 ngl 比例缩放）。
  这是「不低估显存占用」的有意选择；真实占用以运行监控/实测为准。
* 结果标识 ``fingerprint``：启用集合 + 文件身份（路径/大小/mtime/sha256，保持顺序），
  **不含 scale**——只改 scale 不改变静态显存预算，不应让精调结果过期；集合或文件
  变化则过期。
* 无法识别/缺失文件/结构化与旧式混用 → ``LoraBudgetError``（ValueError 子类），
  推荐/精调/启动器应把消息直接暴露给操作者并拒绝，而不是把预算当可信。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path

import config

MIB = 1024.0 * 1024.0

# 测试可改（默认与 config.ROOT 一致）：extra_args 里的相对路径按启动器工作目录解析。
ROOT = config.ROOT


class LoraBudgetError(ValueError):
    """LoRA 启用集合无法可靠计入预算（缺文件/未知 ID/旧式参数无法识别/冲突）。"""


class LoraLoadError(RuntimeError):
    """精调候选进程加载 LoRA 失败；必须中止并暴露真实错误，不能当成参数组合不行。"""


def extra_text(values: dict, role: str) -> str:
    """卡实际会追加到 llama-server 末尾的额外启动参数文本（全局 [extra] args + 卡段 extra_args）。"""
    section = config.model_section(role)
    parts = [str(config.cfg_get(values, "extra", "args", "") or ""),
             str(config.cfg_get(values, section, "extra_args", "") or "")]
    return " ".join(x for x in parts if x).strip()


def resolve_path(raw) -> str:
    """把 extra_args / 清单里的路径解析成绝对路径（相对路径按 ROOT，与启动器一致）。"""
    text = os.path.expanduser(str(raw or "").strip())
    if not text:
        return ""
    path = Path(text)
    if not path.is_absolute():
        path = Path(ROOT) / path
    return os.path.abspath(str(path))


def _file_stat(path: str) -> tuple[int, int]:
    try:
        st = Path(path).stat()
        return int(st.st_size), int(st.st_mtime_ns)
    except OSError:
        return 0, 0


def _structured_specs(values: dict, role: str) -> list[dict]:
    section = config.model_section(role)
    raw_enabled = str(config.cfg_get(values, section, "lora_enabled", "") or "").strip()
    try:
        from core import lora_store
    except Exception as exc:  # noqa: BLE001 - 缺模块时只能安全拒绝
        if raw_enabled:
            raise LoraBudgetError(
                "找不到 LoRA 存储模块（core.lora_store），无法校验模型卡已启用的 LoRA：%s；"
                "请检查安装是否完整" % exc) from exc
        return []
    try:
        specs = list(lora_store.enabled_specs(values, role) or [])
    except Exception as exc:  # noqa: BLE001 - 读清单失败不能当没有 LoRA
        if raw_enabled:
            raise LoraBudgetError("读取模型卡 LoRA 配置失败：%s" % exc) from exc
        raise
    if raw_enabled and not specs:
        raise LoraBudgetError(
            "模型卡 lora_enabled 有值但没有任何可识别的 LoRA ID（%s）；"
            "请重新勾选 LoRA 或修复配置后再试" % raw_enabled[:200])
    return specs


def role_budget(values: dict, role: str) -> dict:
    """汇总一张卡已启用的 LoRA（结构化 + 旧式 extra_args），返回预算与结果标识。

    失败抛 ``LoraBudgetError``（含可行动信息：哪个文件缺失、哪个参数无法识别、如何迁移）。
    """
    role = str(role or "").strip().lower() or str(
        config.cfg_get(values or {}, "models", "active", "base") or "base")
    values = values if isinstance(values, dict) else {}
    specs = _structured_specs(values, role)
    from core.lora_args import LoraArgsError, parse_extra_loras, normalize_scale

    text = extra_text(values, role)
    parsed = parse_extra_loras(text)
    errors: list[str] = []
    if parsed["errors"]:
        errors.append(
            "额外启动参数里的 LoRA 参数无法可靠识别（预算不可信），请迁移到模型卡 LoRA "
            "配置，或修正/删除这些参数后重试：" + "；".join(parsed["errors"]))
    items: list[dict] = []
    fp_parts: list[dict] = []
    if specs and parsed["has_lora"]:
        errors.append(
            "模型卡已启用 LoRA，同时额外启动参数里仍有 %s；请把 extra_args 里的 LoRA 参数"
            "迁移到模型卡的 LoRA 配置（不会自动改写 extra_args），或取消卡上的 LoRA 后重试"
            % " / ".join(parsed["flags"]))
    for spec in specs:
        spec = spec if isinstance(spec, dict) else {}
        lid = str(spec.get("id") or "")
        name = str(spec.get("name") or lid or "LoRA")
        path = str(spec.get("path") or "").strip()
        exists = bool(spec.get("file_exists")) and bool(path) and Path(path).is_file()
        if not exists or not path:
            errors.append(
                "LoRA「%s」（%s）的文件缺失或未知；请重新上传该 LoRA，或取消勾选/从模型卡移除后再试"
                % (name, lid or "无 ID"))
            continue
        size, mtime = _file_stat(path)
        try:
            stat_size = int(spec.get("size") or 0)
        except (TypeError, ValueError):
            stat_size = 0
        try:
            scale = normalize_scale(spec.get("scale", 1.0))
        except LoraArgsError as exc:
            errors.append("LoRA「%s」的缩放值无效：%s" % (name, exc))
            continue
        items.append({
            "id": lid, "name": name, "path": path, "size": size, "scale": scale,
            "source": "card", "file_exists": True,
        })
        fp_parts.append({
            "source": "card", "id": lid, "path": path, "size": size,
            "mtime_ns": mtime, "sha256": str(spec.get("sha256") or ""),
        })
    for entry in parsed["entries"]:
        raw = str(entry.get("path") or "")
        path = resolve_path(raw)
        if not path or not Path(path).is_file():
            errors.append(
                "旧式 extra_args 里的 LoRA 文件不存在：%s；请修正路径或迁移到模型卡 LoRA 配置"
                % (raw or "(空)"))
            continue
        size, mtime = _file_stat(path)
        try:
            items.append({
                "id": "", "name": os.path.basename(path), "path": path, "size": size,
                "scale": float(entry.get("scale", 1.0)), "source": "extra_args",
                "file_exists": True, "arg_path": raw,
            })
        except (TypeError, ValueError):
            errors.append("旧式 extra_args 里的 LoRA 缩放值无效：%r" % (entry.get("scale"),))
            continue
        fp_parts.append({
            "source": "extra_args", "id": "", "path": path, "size": size,
            "mtime_ns": mtime, "sha256": "",
        })
    if errors:
        raise LoraBudgetError("；".join(errors))
    total_bytes = sum(int(item.get("size") or 0) for item in items)
    raw = json.dumps(fp_parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return {
        "role": role,
        "items": items,
        "count": len(items),
        "total_bytes": total_bytes,
        "total_mb": total_bytes / MIB,
        "fingerprint": fingerprint,
        "digest": fingerprint,
        "has_extra_args_lora": bool(parsed["has_lora"]),
        "init_without_apply": bool(parsed["init_without_apply"]),
    }


def attach_to_plan(values, role: str, info) -> dict:
    """资源准入用：给模型卡 info 附上 ``lora_budget``；values 为空时自行 parse_conf。

    无法可靠计入时抛 ``LoraBudgetError``（调用方/租约助手据此 fail-closed）。
    """
    if values is None:
        values = config.parse_conf()
    plain = dict(info or {}) if isinstance(info, Mapping) else {}
    plain["lora_budget"] = role_budget(values, role)
    return plain


def save_guard(values: dict, role: str, extra_card_text=None, enabled_specs=None) -> dict:
    """ops.apply 保存前可直接调用的 LoRA 冲突检查（含全局 [extra] args 与卡段 extra_args）。

    ``extra_card_text`` 传本次 payload 生效的卡段 extra_args（未传则读配置现值）；
    ``enabled_specs`` 传本次保存后将生效的已启用项（未传则读配置现值）。
    返回 ``lora_args.conflict_check`` 的结果：``blocked`` 为真时不得保存/写入。
    """
    from core.lora_args import conflict_check

    section = config.model_section(role)
    global_extra = str(config.cfg_get(values, "extra", "args", "") or "")
    card_extra = (str(config.cfg_get(values, section, "extra_args", "") or "")
                  if extra_card_text is None else str(extra_card_text or ""))
    text = " ".join(x for x in (global_extra, card_extra) if x)
    if enabled_specs is None:
        try:
            enabled_specs = _structured_specs(values, role)
        except LoraBudgetError as exc:
            return {
                "conflict": False, "blocked": True, "structured": [],
                "extra": {"entries": [], "errors": [], "flags": [],
                          "init_without_apply": False, "has_lora": False,
                          "untrusted": False},
                "errors": [str(exc)],
                "message": "LoRA 配置无法核对，已拒绝保存：" + str(exc),
            }
    return conflict_check(enabled_specs, text)


def apply_save_guard(values: dict, role: str, payload: dict, section: str,
                     updates: dict, guard_extra: str) -> dict:
    """ops.apply 的 LoRA 冲突门：按本次 payload 生效的启用集合与实际 extra_args 检查。"""
    from core.card_loraconf import parse_id_tokens
    specs = None
    if "lora_enabled" in payload:
        specs = [{"id": i} for i in parse_id_tokens(
            updates.get(section, {}).get("lora_enabled", ""))]
    return save_guard(values, role, extra_card_text=(
        guard_extra if "extra_args" in payload else None), enabled_specs=specs)


def public_summary(budget: dict | None) -> dict:
    """给推荐/精调结果元数据用的可序列化摘要（不含内部指纹细节）。"""
    budget = budget or {}
    items = []
    for item in budget.get("items") or []:
        items.append({
            "id": item.get("id") or "",
            "name": item.get("name") or "",
            "path": item.get("path") or "",
            "size": int(item.get("size") or 0),
            "size_mb": round(int(item.get("size") or 0) / MIB, 2),
            "scale": item.get("scale", 1.0),
            "source": item.get("source") or "card",
        })
    return {
        "items": items,
        "count": len(items),
        "total_bytes": int(budget.get("total_bytes") or 0),
        "total_mb": round(float(budget.get("total_mb") or 0.0), 2),
        "fingerprint": str(budget.get("fingerprint") or ""),
        "digest": str(budget.get("digest") or budget.get("fingerprint") or ""),
        "has_extra_args_lora": bool(budget.get("has_extra_args_lora")),
    }


def lora_note(budget: dict | None) -> str:
    """推荐/精调共用的一句摘要（列出每项与合计）。"""
    budget = budget or {}
    items = budget.get("items") or []
    if not items:
        return ""
    rows = []
    for item in items:
        rows.append("%s %.1f MiB（scale %s%s）" % (
            item.get("name") or item.get("id") or "LoRA",
            int(item.get("size") or 0) / MIB,
            ("%.2f" % float(item.get("scale", 1.0))).rstrip("0").rstrip(".") or "0",
            "，来自 extra_args" if item.get("source") == "extra_args" else ""))
    return ("已启用 LoRA：%s；合计 %.1f MiB（按文件大小全额保守计入显存预算，"
            "scale=0 仍占用；真实占用以运行监控/实测为准）"
            % ("；".join(rows), float(budget.get("total_mb") or 0.0)))


def attach_recommend(result: dict, budget: dict | None) -> dict:
    """把 LoRA 摘要/预算项/速度口径说明挂到推荐（或无可检测显卡时的保留）结果上。"""
    summary = public_summary(budget)
    result["lora"] = summary
    b = result.get("budget")
    if isinstance(b, dict):
        b.update({
            "lora_mb": round(summary["total_mb"]),
            "lora_items": summary["items"],
            "lora_total_bytes": summary["total_bytes"],
            "lora_digest": summary["digest"],
            "lora_extra_args": summary["has_extra_args_lora"],
        })
    note = lora_note(budget)
    if note and note not in (result.get("notes") or []):
        result.setdefault("notes", []).append(note)
    est = result.get("estimate")
    if summary["count"] and isinstance(est, dict):
        src = str(est.get("tps_src") or "")
        suffix = ("；LoRA 额外计算开销未计入速度估算（估算值，以实测精调为准；"
                  "旧实测记录若未包含当前 LoRA 集合可能偏高）")
        if "LoRA 额外计算开销未计入" not in src:
            est["tps_src"] = src + suffix
    return result


def attach_reference(result: dict, budget: dict | None) -> dict:
    """把 LoRA 摘要挂到调参参考结果（facts + items + 顶层 lora）。"""
    summary = public_summary(budget)
    result["lora"] = summary
    facts = result.setdefault("facts", {})
    facts["lora_mb"] = round(summary["total_mb"])
    facts["lora_count"] = summary["count"]
    if summary["count"]:
        items = result.setdefault("items", [])
        items.append({"code": "lora", "level": "info",
                      "values": {"count": summary["count"],
                                 "mb": round(summary["total_mb"])}})
    return result


_LORA_ERROR_RE = re.compile(
    r"(?is)(?:\b(?:failed|failure|error|unable|cannot|could not|not supported|unsupported|"
    r"invalid|missing)\b[^\n]{0,120}\b(?:lora|adapter)\b"
    r"|\b(?:lora|adapter)\b[^\n]{0,120}\b(?:failed|failure|error|unable|cannot|could not|"
    r"not supported|unsupported|invalid|missing|mismatch)\b)")


def looks_like_lora_load_error(text) -> bool:
    """日志是否像 LoRA 加载/应用失败（精调候选据此中止并暴露真实错误）。"""
    return bool(_LORA_ERROR_RE.search(str(text or "")))
