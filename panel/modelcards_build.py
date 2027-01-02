# -*- coding: utf-8 -*-
"""模型卡构建与设置：按原顺序装配槽位/字段，并提供 card_settings 策略视图。

拆分后的实现按域放在：
* `modelcards_roles.py` —— 槽位、可用卡筛选、按卡段名、配置段删除；
* `modelcards_fields.py` —— 身份、视觉投影、草稿头（MTP / DSpark）、按卡策略、Engram、采样参数、工具档位；
* `modelcards_thinking.py` —— 思考能力字段与 /props 兜底。
本文件保留 `build_models` / `card_settings` 入口，并 re-export 上述名字以兼容
`from modelcards_build import ...` 与 `modelcards_build.X`；门面 `modelcards` 继续
从本模块导入同样的名字。

门面（modelcards）里的 gguf_meta / all_roles / build_models / thinking_fields /
model_section / available_roles / card_available 允许在运行期被替换（测试用
`mock.patch("modelcards.X")` 打补丁），所以这些名字统一经 `_facade()` 动态取用；
不要在模块顶部提前绑定，否则补丁不生效。
"""
from __future__ import annotations

from modelcards_fields import (SAMPLING_KEYS, TOOL_LEVELS, _card_identity, _card_size,
                               _engram_fields, _gpu_defaults, _mtp_fields, _offload_bool,
                               _param_fields, _policy_fields, _think_max_tok,
                               _tools_tier_fields, _vision_fields)
from modelcards_roles import (ROLE_ALIAS_KEY, ROLE_FILE_KEY, ROLE_KEY_RE, ROLES,
                              RESERVED_SECTIONS, _conf_delete_locked, _facade, all_roles,
                              as_int, available_roles, card_available, conf_delete,
                              effective_mmproj, first_available_role, model_section)
from modelcards_thinking import (_THINKING_LEVELS, _card_matches_props,
                                 _fill_thinking_from_props, _props_thinking_capability,
                                 thinking_fields)
from modelnames import base_family_of
from modelsidecar import load_avatars, load_names, load_prompts, load_vision
from core.card_loraconf import read_card_lora


def build_models(values: dict) -> dict:
    """把配置 + sidecar + GGUF 元数据装配成每张卡的完整字段（/api/state 的 models.*）。"""
    facade = _facade()
    gpu_defaults = _gpu_defaults(values)
    prompts = load_prompts()
    names = load_names()
    vision_wanted = load_vision()
    avatars = load_avatars()

    # 视觉投影（mmproj）只对支持多模态的模型有意义，且必须真的存在投影文件
    models = {}
    for role, info in facade.all_roles(values).items():
        label, section, rel, path, family = _card_identity(values, role, info)
        vision = _vision_fields(values, role, rel, path)
        mtp = _mtp_fields(values, section)
        policy = _policy_fields(values, role, section, vision["vision_ok"])
        size = _card_size(path, rel)
        meta = facade.gguf_meta(str(path)) if (path and path.exists()) else {}
        weights_size, engram = _engram_fields(values, section, path, size)
        policy.update(_tools_tier_fields(values, section, meta, weights_size, rel))
        # W3-08：卡详情四分量（主干 / Engram / 草稿头 / 投影）与合计。
        # `size` 仍是主模型文件组总量（含内置表），`bundle_size` 才把附件算进来。
        bundle_size = (weights_size + int(engram.get("engram_size") or 0)
                       + int(mtp.get("mtp_size") or 0)
                       + int(vision.get("mmproj_size") or 0))
        # 模型卡资源字段（LoRA / Skill）：读侧对损坏/未知项安全回退，不抛异常
        card_lora = read_card_lora(values, section)
        models[role] = {
            "role": role,
            "builtin": bool(info.get("builtin", True)),
            "base_family": base_family_of(rel),
            "family": family,
            "system_prompt": prompts.get(role, ""),
            "display_name": names.get(role, ""),
            "avatar": avatars.get(role, ""),
            "vision_wanted": bool(vision_wanted.get(role, False)),
            "label": label,
            "file": rel,
            "path": str(path) if path else "",
            "exists": bool(path and path.exists()),
            "empty": not str(rel or "").strip(),
            "size": size,
            # 主干权重（整组总量 - 内置 Engram 表）：tuning/推荐必须用这个，
            # `size` 保留总数只为前端兼容（W3-02；按 mode 分预算是 W3-05）
            "weights_size": weights_size,
            "bundle_size": bundle_size,
            # 模型实际层数：控制台用它提示「最大有效 ngl」；读不到 GGUF 头时为 0
            "layers": int((meta or {}).get("layers") or 0),
            # GGUF 原生上下文上限：控制台/一键推荐用于提示超限，读不到为 0
            "ctx_train": int((meta or {}).get("ctx_train") or 0),
            # MoE 专家数：控制台按模型能力决定 MoE 参数是直接展示还是收进「高级启动参数」。
            # 读不到 GGUF 头 / 稠密模型为 0（只做界面分组，不参与启动参数推导，原逻辑仍读 gguf_meta）。
            "experts": int((meta or {}).get("experts") or 0),
            **_param_fields(values, role, section, rel, info, gpu_defaults),
            **facade.thinking_fields(values, section, path),
            **vision,
            **mtp,
            **engram,
            **policy,
            **card_lora,
        }
    _fill_thinking_from_props(values, models)
    return models


def card_settings(values: dict, role: str) -> dict:
    """这张卡的「策略类」设置：视觉 / 联网 / 工具上限 / 并发 / FA。

    统一从 build_models 取（卡段没写就回落全局），避免两处各算一套。
    """
    info = _facade().build_models(values).get(role) or {}
    settings = {
        "role": role,
        "section": info.get("section") or ("gpu" if role == "base" else role),
        "vision": bool(info.get("vision")),
        "vision_ok": bool(info.get("vision_ok")),
        "vision_reason": info.get("vision_reason") or "",
        "web": True,
        "tools_level": info.get("tools_level") or "off",
        "tools_tier": info.get("tools_tier") or "tier2",
        "tools_allowed": list(info.get("tools_allowed") or []),
        "tools_custom": list(info.get("tools_custom") or []),
        "trust": info.get("trust") or "t2",
        "trust_base": info.get("trust_base") or "t2",
        "trust_limits": dict(info.get("trust_limits") or {}),
        "max_rounds": int(info.get("max_rounds") or 24),
        "schema_version": int(info.get("schema_version") or 1),
        "schema_needs_migration": bool(info.get("schema_needs_migration")),
        "parallel": int(info.get("parallel") or 1),
        "flash_attn": bool(info.get("flash_attn")),
        "extra_args": info.get("extra_args") or "",
        "lora_enabled": list(info.get("lora_enabled") or []),
        "lora_scales": dict(info.get("lora_scales") or {}),
        "skills_enabled": list(info.get("skills_enabled") or []),
        "lora_scale_issues": dict(info.get("lora_scale_issues") or {}),
        "lora_scale_warnings": list(info.get("lora_scale_warnings") or []),
    }
    if isinstance(info.get("tool_dims"), dict):
        settings["tool_dims"] = dict(info["tool_dims"])
    return settings
