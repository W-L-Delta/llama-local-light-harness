# -*- coding: utf-8 -*-
"""模型卡资源字段（LoRA / Skill）配置 helper。

三个键都保存在模型卡自己的配置段里（base 是 ``[gpu]``，其他卡是 ``[<role>]``）：
* ``lora_enabled``   = 逗号分隔的全局 LoRA ID 列表（空串 = 未启用）；
* ``lora_scales``    = JSON 对象，ID -> 缩放值（保留未勾选项的缩放值）；
* ``skills_enabled`` = 逗号分隔的全局 Skill ID 列表。

读侧必须对损坏/未知值安全回退（``/api/state`` 每次轮询都会走 ``read_card_lora``），
写侧只写传入的键，不改其他字段。全局清单与文件副本由 ``core.lora_store`` 管理，
本模块不直接碰它们（只在 ``card_payload_updates`` 里延迟 import 校验 ID）。
"""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import config

LORA_ENABLED_KEY = "lora_enabled"
LORA_SCALES_KEY = "lora_scales"
SKILLS_ENABLED_KEY = "skills_enabled"

# LoRA ID：lora_<hex>；Skill ID：64 位 sha256 hex 或 builtin_xxx。
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
DEFAULT_SCALE = 1.0
SCALE_MIN = Decimal("0")
SCALE_MAX = Decimal("2")
_SCALE_STEP = Decimal("0.01")


class ScaleError(ValueError):
    """缩放值非法（值/范围/精度）。"""


def normalize_scale(value) -> float:
    """把缩放值归一为 0..2、两位小数的 float；NaN/inf/越界/非数值抛 ValueError。"""
    if isinstance(value, bool) or value is None:
        raise ScaleError("缩放值需是 0..2 之间的数字（最多两位小数）")
    if isinstance(value, float):
        text = repr(value)
    elif isinstance(value, (int, Decimal)):
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise ScaleError("缩放值需是 0..2 之间的数字（最多两位小数）")
    if not text:
        raise ScaleError("缩放值需是 0..2 之间的数字（最多两位小数）")
    try:
        dec = Decimal(text)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ScaleError("缩放值需是 0..2 之间的数字（最多两位小数）") from exc
    if not dec.is_finite():
        raise ScaleError("缩放值不能是 NaN 或无穷大")
    if dec < SCALE_MIN or dec > SCALE_MAX:
        raise ScaleError("缩放值需在 0..2 之间")
    return float(dec.quantize(_SCALE_STEP, rounding=ROUND_HALF_UP))


def parse_id_tokens(raw) -> list[str]:
    """把数组或逗号串拆成原始 token 列表（去空白、去空项，保留顺序，不校验合法性）。"""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        parts = [("" if x is None else str(x)).strip() for x in raw]
    elif isinstance(raw, str):
        parts = [p.strip() for p in raw.replace("，", ",").split(",")]
    else:
        parts = [str(raw).strip()]
    return [p for p in parts if p]


def parse_id_list(raw, warnings: list | None = None) -> list[str]:
    """读侧解析 ID 列表：去重保序、忽略非法 token（有 warnings 时记录提示）。"""
    out: list[str] = []
    seen: set[str] = set()
    for token in parse_id_tokens(raw):
        if not ID_RE.match(token):
            if warnings is not None:
                warnings.append("忽略非法 ID：" + token[:64])
            continue
        if token not in seen:
            seen.add(token)
            out.append(token)
    return out


def dump_id_list(ids) -> str:
    """写侧：ID 列表 -> 逗号分隔 CSV（去重保序、跳过非法 token）。"""
    return ",".join(parse_id_list(ids))


def _keep_constant(name: str) -> str:
    """JSON 里的 NaN/Infinity 不抛异常，保留成字符串交给 normalize_scale 逐项拒绝。"""
    return name


def dump_scales(scales) -> str:
    """写侧：ID->缩放值 映射 -> 紧凑 JSON 字符串（键排序、值归一化）。"""
    clean: dict[str, float] = {}
    for raw_id, raw_val in (scales or {}).items():
        sid = str(raw_id).strip()
        if not sid:
            continue
        if not ID_RE.match(sid):
            raise ScaleError("lora_scales 中存在非法 ID：" + sid[:64])
        clean[sid] = normalize_scale(raw_val)
    return _dump_json(clean)


def _dump_json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _parse_json_object(raw):
    """解析配置里的 JSON 对象；不是对象/不是合法 JSON 时返回 None。"""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text, parse_constant=_keep_constant)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def parse_scales(raw):
    """读侧解析 lora_scales，返回 (scales, issues, warnings)。

    坏值（非数值 / NaN / inf / 越界）回退为 1.0，并在 issues 里保留原因；
    整段 JSON 损坏时整体回退为空映射（启用的 ID 由调用方按 1.0 兜底）。
    """
    scales: dict[str, float] = {}
    issues: dict[str, str] = {}
    warnings: list[str] = []
    if raw is None or raw == "":
        return scales, issues, warnings
    if isinstance(raw, str):
        if not raw.strip():
            return scales, issues, warnings
        try:
            data = json.loads(raw, parse_constant=_keep_constant)
        except (ValueError, TypeError):
            warnings.append("lora_scales 不是合法 JSON 对象，已按默认 1.0 读取")
            return scales, issues, warnings
    elif isinstance(raw, dict):
        data = raw
    else:
        warnings.append("lora_scales 不是 JSON 对象，已按默认 1.0 读取")
        return scales, issues, warnings
    if not isinstance(data, dict):
        warnings.append("lora_scales 不是 JSON 对象，已按默认 1.0 读取")
        return scales, issues, warnings
    for raw_id, raw_val in data.items():
        sid = str(raw_id).strip()
        if not ID_RE.match(sid):
            warnings.append("lora_scales 中存在非法 ID：" + sid[:64])
            continue
        try:
            scales[sid] = normalize_scale(raw_val)
        except ValueError as exc:
            scales[sid] = DEFAULT_SCALE
            issues[sid] = str(exc)
            warnings.append(
                f"LoRA {sid} 的缩放值无效，已按默认 {DEFAULT_SCALE} 读取：{exc}")
    return scales, issues, warnings


def read_card_lora(values, section) -> dict:
    """只读解析卡段的三键，返回 build_models 直接可用的字段字典（永不抛异常）。"""
    section = str(section or "").strip().lower()
    values = values if isinstance(values, dict) else {}
    warnings: list[str] = []
    if not section or section not in values:
        return {"lora_enabled": [], "lora_scales": {}, "skills_enabled": [],
                "lora_scale_issues": {}, "lora_scale_warnings": []}
    enabled = parse_id_list(config.cfg_get(values, section, LORA_ENABLED_KEY, ""), warnings)
    scales, issues, scale_warnings = parse_scales(
        config.cfg_get(values, section, LORA_SCALES_KEY, ""))
    warnings.extend(scale_warnings)
    skills = parse_id_list(config.cfg_get(values, section, SKILLS_ENABLED_KEY, ""), warnings)
    return {
        "lora_enabled": enabled,
        "lora_scales": scales,
        "skills_enabled": skills,
        "lora_scale_issues": issues,
        "lora_scale_warnings": warnings,
    }


def card_selection(values, role) -> dict:
    """这张卡启用的 LoRA 与生效缩放：``{"ids": [...], "scales": {id: float}}``。

    ``scales`` 只含已启用 ID（缺失/坏值按 1.0），另附 ``scale_issues`` 与
    ``warnings`` 供调用方提示坏值。未勾选项的缩放值保留在配置里、不在此处返回。
    """
    section = config.model_section(role)
    data = read_card_lora(values, section)
    ids = data["lora_enabled"]
    scales = {lid: data["lora_scales"].get(lid, DEFAULT_SCALE) for lid in ids}
    return {
        "ids": ids,
        "scales": scales,
        "scale_issues": dict(data["lora_scale_issues"]),
        "warnings": list(data["lora_scale_warnings"]),
    }


def merge_scale_text(raw, lid: str, value: float) -> str:
    """只改 lora_scales 里这一项的文本；其他项（含未勾选/非法值）原样保留。"""
    parsed = _parse_json_object(raw)
    if parsed is not None:
        data = dict(parsed)
    else:
        data = dict(parse_scales(raw)[0])
    data[lid] = float(value)
    return _dump_json(data)


def remove_scale_text(raw, lid: str):
    """从 lora_scales 文本里移除一个 ID；该 ID 不在其中时返回 None（无需写回）。"""
    parsed = _parse_json_object(raw)
    if parsed is None:
        parsed = parse_scales(raw)[0]
    if lid not in parsed:
        return None
    data = dict(parsed)
    data.pop(lid, None)
    return _dump_json(data)


def _skill_store_ids():
    """全局技能清单的 ID 集合；skill_store 不存在/不可用时返回 None（调用方退回语法校验）。"""
    try:
        from core import skill_store
    except Exception:  # noqa: BLE001 - 技能模块可能尚未就绪
        return None
    lister = getattr(skill_store, "list_items", None)
    if not callable(lister):
        return None
    try:
        items = lister()
    except Exception:  # noqa: BLE001 - 清单读取失败时不误杀保存
        return None
    if isinstance(items, dict):
        items = list(items.values())
    if not isinstance(items, (list, tuple)):
        return None
    out: set[str] = set()
    for item in items:
        if isinstance(item, str):
            out.add(item)
        elif isinstance(item, dict):
            for key in ("id", "skill_id", "skillId"):
                val = item.get(key)
                if val:
                    out.add(str(val))
                    break
    return out


def _check_skill_ids(ids: list[str]) -> str:
    if not ids:
        return ""
    known = _skill_store_ids()
    if known is None:
        return ""
    unknown = [lid for lid in ids if lid not in known]
    if unknown:
        return "未知技能：" + ", ".join(unknown)
    return ""


def card_payload_updates(payload, section, values):
    """``/api/apply`` 的资源键处理，返回 ``(error, updates)``。

    只在 payload 带键时写；新勾选 LoRA 在 lora_scales 缺该 ID 时补默认 1.0；
    取消勾选保留 scale 映射；不提交未勾选项的其他字段。
    """
    if not isinstance(payload, dict):
        return "", {}
    enabled_key = LORA_ENABLED_KEY in payload
    scales_key = LORA_SCALES_KEY in payload
    skills_key = SKILLS_ENABLED_KEY in payload
    if not (enabled_key or scales_key or skills_key):
        return "", {}
    section = str(section or "").strip().lower()
    updates: dict[str, str] = {}
    from core import lora_store  # 延迟 import：lora_store 也 import 本模块

    current = read_card_lora(values, section)
    current_scales = dict(current["lora_scales"])
    merged = dict(current_scales)
    if scales_key:
        raw_scales = payload.get(LORA_SCALES_KEY)
        parsed = None
        if raw_scales is None or (isinstance(raw_scales, str) and not raw_scales.strip()):
            parsed = {}
        elif isinstance(raw_scales, str):
            try:
                parsed = json.loads(raw_scales, parse_constant=_keep_constant)
            except (ValueError, TypeError):
                return "lora_scales 不是合法 JSON 对象", {}
        elif isinstance(raw_scales, dict):
            parsed = raw_scales
        if not isinstance(parsed, dict):
            return "lora_scales 需是 JSON 对象", {}
        provided: dict[str, float] = {}
        for raw_id, raw_val in parsed.items():
            sid = str(raw_id).strip()
            if not ID_RE.match(sid):
                return f"lora_scales 中存在非法 LoRA ID：{sid[:64]}", {}
            try:
                provided[sid] = normalize_scale(raw_val)
            except ValueError as exc:
                return f"LoRA {sid} 的缩放值无效：{exc}", {}
        if provided:
            check = lora_store.validate_enabled(list(provided))
            if not check["ok"]:
                bad = list(check["unknown"]) + list(check["invalid"])
                return "lora_scales 引用了未知 LoRA：" + ", ".join(bad), {}
        merged.update(provided)
    if enabled_key:
        tokens = parse_id_tokens(payload.get(LORA_ENABLED_KEY))
        bad = [t for t in tokens if not ID_RE.match(t)]
        if bad:
            return "LoRA ID 格式非法：" + ", ".join(bad[:10]), {}
        ids = list(dict.fromkeys(tokens))
        check = lora_store.validate_enabled(ids)
        if not check["ok"]:
            bad = list(check["unknown"]) + list(check["invalid"])
            return "未知 LoRA：" + ", ".join(bad) + "（请先在全局 LoRA 清单中上传）", {}
        updates[LORA_ENABLED_KEY] = ",".join(ids)
        for lid in ids:
            if lid not in merged:
                merged[lid] = DEFAULT_SCALE
    if (scales_key or enabled_key) and merged != current_scales:
        updates[LORA_SCALES_KEY] = dump_scales(merged)
    if skills_key:
        tokens = parse_id_tokens(payload.get(SKILLS_ENABLED_KEY))
        bad = [t for t in tokens if not ID_RE.match(t)]
        if bad:
            return "技能 ID 格式非法：" + ", ".join(bad[:10]), {}
        ids = list(dict.fromkeys(tokens))
        err = _check_skill_ids(ids)
        if err:
            return err, {}
        updates[SKILLS_ENABLED_KEY] = ",".join(ids)
    return "", updates
