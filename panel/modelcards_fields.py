# -*- coding: utf-8 -*-
"""模型卡字段计算：身份、视觉投影、草稿头（MTP / DSpark）、按卡策略、Engram、采样参数与工具档位。

从 modelcards_build 拆出；`build_models` 按原顺序装配这些 helper 的返回值，
字段名/取值/回落优先级保持逐字不变。`modelcards_build` 与门面 `modelcards` 仍
re-export 这里的名字。可被测试替换的门面入口（gguf_meta / model_section 等）统一经
`_facade()` 动态取用，不要在模块顶部提前绑定。
"""
from __future__ import annotations

import os
from pathlib import Path

from config import cfg_get, resolve_path
from trust import normalize_rounds, recommend_from_params, trust_policy

from agent.orchestration_state import normalize_strategy
from core.drafthead import default_draft_n_max, normalize_draft_type
from core.engram import engram_info, external_table_info, validate_external
from core.tool_card import parse_names
from core.tool_surface import (MODE_CUSTOM, MODE_STANDARD, MODES, SOURCE_TLH,
                               SOURCES, TIER_IDS, resolve_tool_surface)
from tools_catalog import (TOOL_TIERS, normalize_custom_tools, suggest_tool_tier,
                           surface_records, tier_tool_names)
from modelnames import (family_of, image_size, mmproj_dim_ok, mmproj_matches,
                        quant_of, split_files, split_of, strip_quant)
from modelcards_roles import _facade, as_int, effective_mmproj

SAMPLING_KEYS = (
    "temp", "top_p", "top_k", "min_p",
    "presence_penalty", "frequency_penalty",
    "repeat_penalty", "repeat_last_n", "dry_multiplier",
    "seed",
    "typical_p",
    "n_predict",
    "xtc_probability",
    "xtc_threshold",
    "mirostat",
    "mirostat_tau",
    "mirostat_eta",
    "dry_base",
    "dry_allowed_length",
    "dry_penalty_last_n",

)

TOOL_LEVELS = ("off", "read", "write", "full")


def _offload_bool(values: dict, section: str, key: str) -> bool:
    """卡段布尔项（W7-07）：卡段没写/留空时回落 `[server]`，再默认 false。"""
    raw = str(cfg_get(values, section, key, "") or "").strip().lower()
    if not raw:
        raw = str(cfg_get(values, "server", key, "false") or "false").strip().lower()
    return raw in ("true", "1", "yes", "on")


def _gpu_defaults(values: dict) -> dict:
    """[gpu] 段的卡参数默认值：卡段没写时回落到这里。"""
    return {
        "ngl": as_int(cfg_get(values, "gpu", "n_gpu_layers", "99"), 99),
        "ctx": as_int(cfg_get(values, "gpu", "ctx_size", "8192"), 8192),
        "ctk": cfg_get(values, "gpu", "cache_type_k", "q8_0"),
        "ctv": cfg_get(values, "gpu", "cache_type_v", "q8_0"),
    }


def _card_identity(values: dict, role: str, info: dict):
    """槽位身份：显示名（可从配置的文件名推导）、配置段、模型文件/路径、家族。"""
    label = info["label"]
    section = _facade().model_section(role)
    rel = cfg_get(values, "model", info["file_key"], "")
    path = resolve_path(rel) if rel else None
    if not label and rel:
        # 从实际配置的文件名推名字；没配模型就留空，前端会显示「空卡槽」
        _stem = Path(str(rel).replace("\\", "/").split("/")[-1]).stem
        label = strip_quant(_stem) or _stem
    # 注意顺序：DeepSeek-R1 的权重是 Qwen3 蒸馏，文件名里同时含 qwen，必须先判 deepseek
    family = family_of(rel)
    return label, section, rel, path, family


def _vision_fields(values: dict, role: str, rel: str, path) -> dict:
    """视觉投影（mmproj）校验：存在即允许，名字/维度问题只写警告。

    只有文件本身不存在（或不是普通文件）才禁用视觉；名字不匹配、维度不匹配、
    GGUF 元数据读不出都只作为提示，不阻止保存/启用。
    """
    mmproj_rel = effective_mmproj(values, role)
    mmproj_path = resolve_path(mmproj_rel) if mmproj_rel else None
    # 目录不算投影（is_file 而不是 exists；B-08：同名目录不能混过存在性检查）
    mmproj_ok = bool(mmproj_path and mmproj_path.is_file())
    # 只在真配了投影时才读 GGUF 元数据（没配投影的卡不需要，避免每次 state 都扫大模型头）
    model_meta, mm_meta, dim_ok = {}, {}, None
    if mmproj_ok:
        gguf = _facade().gguf_meta
        model_meta = gguf(str(path)) if path else {}
        mm_meta = gguf(str(mmproj_path))
        dim_ok = mmproj_dim_ok(model_meta, mm_meta)
    if not mmproj_rel:
        vision_ok, vision_reason = False, "没有与模型匹配的投影文件（新建卡时会自动配对）"
    elif not mmproj_ok:
        vision_ok, vision_reason = False, "投影文件不存在：" + mmproj_rel
    elif not mmproj_matches(rel, mmproj_rel):
        vision_ok, vision_reason = True, ("投影与模型名不匹配，仍可使用："
                                          + os.path.basename(mmproj_rel))
    elif dim_ok is False:
        vision_ok, vision_reason = True, (
            "投影维度与模型不匹配（%d ≠ %d），仍可使用：%s"
            % (int(mm_meta.get("proj_dim") or 0), int(model_meta.get("embd") or 0),
               os.path.basename(mmproj_rel)))
    elif dim_ok is None:
        vision_ok, vision_reason = True, ("投影维度无法校验（GGUF 元数据不可读），仍可使用："
                                          + os.path.basename(mmproj_rel))
    else:
        vision_ok = True
        vision_reason = ("视觉可用（" + os.path.basename(mmproj_rel)
                         + ("，维度匹配）" if dim_ok else "）"))
    return {"vision_ok": vision_ok, "vision_reason": vision_reason, "mmproj": mmproj_rel,
            "mmproj_size": image_size(mmproj_path) if mmproj_ok else 0}


def _mtp_fields(values: dict, section: str) -> dict:
    """草稿头（投机解码）：MTP / DSpark / Eagle3 共用开关与草稿文件。

    - 旧键 `mtp` / `mtp_model` 继续表示草稿头开关 / 共享草稿头文件；
      `draft_type` = mtp（默认）、dspark 或 eagle3。
    - MTP 可以没有独立文件（使用模型内置 MTP 头）；DSpark / Eagle3 必须有独立文件，
      缺文件不能启用（Eagle3 没有内置头）。
    - 配了草稿文件但文件不存在一律当作关闭（沿用旧行为）。
    """
    draft_type = normalize_draft_type(cfg_get(values, section, "draft_type", ""))
    mtp_rel = str(cfg_get(values, section, "mtp_model", "") or "").strip()
    mtp_path = resolve_path(mtp_rel) if mtp_rel else None
    mtp_ok = bool(mtp_path and mtp_path.exists())
    mtp_wanted = cfg_get(values, section, "mtp", "").strip().lower() in ("true", "1", "yes", "on")
    draft_block_size = 0
    if draft_type == "dspark" and mtp_ok:
        # DSpark 草稿头的训练 block size（dflash.block_size / dspark.block_size）；读不到 0
        try:
            meta = _facade().gguf_meta(str(mtp_path)) or {}
            draft_block_size = max(0, as_int(meta.get("draft_block_size"), 0))
        except Exception:  # noqa: BLE001  读不到元数据只影响默认 n-max，不影响出卡
            draft_block_size = 0
    if draft_type in ("dspark", "eagle3"):
        # DSpark / Eagle3 必须有独立草稿文件才能启用（无文件不能靠内置头）
        mtp_on = bool(mtp_wanted and mtp_ok)
    else:
        # MTP：无文件 = 模型内置 MTP 头，合法；配了文件但不存在才关闭
        mtp_on = bool(mtp_wanted and (not mtp_rel or mtp_ok))
    draft_n_max_raw = str(cfg_get(values, section, "draft_n_max", "") or "").strip()
    return {
        # 草稿头（MTP / DSpark / Eagle3）：开关 + 类型 + 共享草稿文件；
        # mtp_size 给前端算显存提示/一键推荐计入（mtp=true 即含草稿头占用）
        "mtp": mtp_on,
        "mtp_wanted": bool(mtp_wanted),
        "mtp_model": mtp_rel,
        "mtp_ok": mtp_ok,
        "mtp_size": image_size(mtp_path) if mtp_ok else 0,
        "draft_type": draft_type,
        # DSpark 草稿头 block size（仅 dspark 且草稿文件存在时尝试读取；否则 0）
        "draft_block_size": draft_block_size,
        # W7-06：按卡的草稿线程 / spec-draft token 参数（空 = 跟随/默认）
        "draft_threads": str(cfg_get(values, section, "draft_threads", "") or "").strip(),
        "draft_threads_batch": str(cfg_get(values, section, "draft_threads_batch", "") or "").strip(),
        # 配置里有非空值就原样保留；否则按类型给默认（MTP 2 / Eagle3 3 / DSpark block size / 7）
        "draft_n_max": draft_n_max_raw or default_draft_n_max(draft_type, draft_block_size),
        "draft_n_min": str(cfg_get(values, section, "draft_n_min", "") or "").strip(),
    }


def _new_tool_schema(values: dict, section: str) -> bool:
    """卡段是否显式启用五维新卡字段（tools_mode / tools_source）。"""
    return bool(str(cfg_get(values, section, "tools_mode", "") or "").strip()
                or str(cfg_get(values, section, "tools_source", "") or "").strip())


def _card_tool_level(values: dict, section: str) -> str:
    """卡片权限上限：新卡缺省 off，旧卡沿用 [tools] level 回落。"""
    tlevel = cfg_get(values, section, "tools_level", "").strip().lower()
    if _new_tool_schema(values, section):
        return tlevel if tlevel in TOOL_LEVELS else "off"
    if tlevel not in TOOL_LEVELS:
        # 卡上没写上限时，用「默认工具权限」兜底（本机上限 [tools] ceiling 已删除）。
        tlevel = cfg_get(values, "tools", "level", "off").strip().lower()
    return tlevel if tlevel in TOOL_LEVELS else "off"


def _policy_fields(values: dict, role: str, section: str, vision_ok: bool) -> dict:
    """按卡策略：视觉/联网/工具上限/线程/卸载/FA/信任（卡段没写就回落全局）。"""
    # ---- 按卡策略（卡段没写就回落全局，老配置行为不变）----
    vflag = cfg_get(values, section, "vision", "").strip().lower()
    vision_on = (vflag in ("true", "1", "yes", "on") if vflag
                 else cfg_get(values, "vision", "enabled", "false").strip().lower() == "true")
    tlevel = _card_tool_level(values, section)
    # 卸载 / 内存（W7-07）：卡段优先、回落 [server]；--cpu-moe 与 --n-cpu-moe 二选一
    n_cpu_moe = max(0, min(256, as_int(
        cfg_get(values, section, "n_cpu_moe",
                cfg_get(values, "server", "n_cpu_moe", "0")), 0)))
    offload_flags = {key: _offload_bool(values, section, key) for key in
                     ("no_kv_offload", "no_op_offload", "mlock", "no_mmap", "cpu_moe")}
    # MoE GPU 缓存（CEN-01）：卡段优先、回落 [server]；0/空 = 不启用
    moe_cache_mib = max(0, min(1048576, as_int(
        cfg_get(values, section, "moe_cache_mib",
                cfg_get(values, "server", "moe_cache_mib", "0")), 0)))
    moe_cache_share = str(cfg_get(
        values, section, "moe_cache_cpu_share",
        cfg_get(values, "server", "moe_cache_cpu_share", "")) or "").strip()
    # 线程（-t）：卡段优先、回落 [server]（W7-04；启动器同口径）
    thr_card = max(1, min(64, as_int(
        cfg_get(values, section, "threads", cfg_get(values, "server", "threads", "8")), 8)))
    par_card = max(1, min(16, as_int(
        cfg_get(values, section, "parallel", cfg_get(values, "server", "parallel", "1")), 1)))
    # 批处理线程（-tb）：卡段优先、回落 [server]；空 = 不传，llama.cpp 跟随 --threads
    tb_card = str(cfg_get(values, section, "threads_batch", "") or "").strip()
    if not tb_card:
        tb_card = str(cfg_get(values, "server", "threads_batch", "") or "").strip()
    # 批大小（-b / -ub）：同样是卡段 → [server]；空 = 不传（llama.cpp 默认 2048 / 512）
    batch_card = str(cfg_get(values, section, "batch_size", "") or "").strip()
    if not batch_card:
        batch_card = str(cfg_get(values, "server", "batch_size", "") or "").strip()
    ubatch_card = str(cfg_get(values, section, "ubatch_size", "") or "").strip()
    if not ubatch_card:
        ubatch_card = str(cfg_get(values, "server", "ubatch_size", "") or "").strip()
    # 连续批处理：默认开，只有显式 false 才关（关掉才发 --no-cont-batching）
    cont_raw = str(cfg_get(values, section, "cont_batching", "") or "").strip().lower()
    if not cont_raw:
        cont_raw = str(cfg_get(values, "server", "cont_batching", "true") or "true").strip().lower()
    cont_on = cont_raw not in ("false", "0", "no", "off")
    fa_card = cfg_get(values, section, "flash_attn",
                      cfg_get(values, "gpu", "flash_attn", "on")).strip().lower()
    tp = trust_policy(values, role)
    return {
        # 按卡策略：视觉/工具上限/并发/FA（回落全局）
        # 联网开关已移除：web 字段保留 True 仅兼容旧前端/旧配置读取，不再参与任何过滤。
        "vision": bool(vision_on and vision_ok),
        "web": True,
        "tools_level": tlevel,
        "orchestration": normalize_strategy(cfg_get(
            values, section, "orchestration",
            cfg_get(values, "tools", "orchestration", "linear"))),
        "threads": thr_card,
        "parallel": par_card,
        # 卸载 / 内存（W7-07）：下发 effective 值给控制台回显；启动器直接读 conf
        "no_kv_offload": offload_flags["no_kv_offload"],
        "no_op_offload": offload_flags["no_op_offload"],
        "mlock": offload_flags["mlock"],
        "no_mmap": offload_flags["no_mmap"],
        "cpu_moe": offload_flags["cpu_moe"],
        "n_cpu_moe": n_cpu_moe,
        # CEN-01：--moe-cache-mib N / --moe-cache-cpu-share F 一等字段（空 = 不传）
        "moe_cache_mib": moe_cache_mib,
        "moe_cache_cpu_share": moe_cache_share,
        # CEN-03：精调元数据（写回时落到卡段；回退公式基线会清空）
        "tuned_build": str(cfg_get(values, section, "tuned_build", "") or "").strip(),
        "tuned_at": str(cfg_get(values, section, "tuned_at", "") or "").strip(),
        "tuned_fp": str(cfg_get(values, section, "tuned_fp", "") or "").strip(),
        "threads_batch": tb_card,
        "batch_size": batch_card,
        "ubatch_size": ubatch_card,
        "cont_batching": cont_on,
        "flash_attn": fa_card in ("on", "true", "1", "yes"),
        "extra_args": cfg_get(values, section, "extra_args", ""),
        # 信任等级：问不问 / 问多细 / 能连用几步
        "trust": tp["level"],
        "trust_ask": tp["ask"],
        "trust_limits": tp["limits"],
        "trust_explicit": tp["explicit"],
        "budget_max_active_ms": max(0, as_int(cfg_get(
            values, section, "max_active_ms",
            cfg_get(values, "tools", "max_active_ms", "")), 0)),
        "budget_max_total_tokens": max(0, as_int(cfg_get(
            values, section, "max_total_tokens",
            cfg_get(values, "tools", "max_total_tokens", "")), 0)),
    }


def _card_size(path, rel: str) -> int:
    """模型卡尺寸：分片 GGUF 按整组求和（只看第一片会把 33GB 的模型报成 22GB）。"""
    size = image_size(path) if (path and path.exists()) else 0
    sp = split_of(rel) if rel else None
    if sp and sp[0] == 1 and path:
        size = sum(image_size(p) for p in split_files(path))
    return size


def _engram_fields(values: dict, section: str, path, size: int):
    """Engram（W3-02/W3-04/W3-07）字段 + 主干权重，返回 (weights_size, 字段字典)。

    内置表已经算进 size，主干权重要减掉；外置表不在模型文件里，不在 size 里。

    B-07：`engram_mode` 为空/非法 = **禁用外置 Engram**。此时 `engram_path` 被忽略
    （启动器不发 `--ple`、预算不计表），`engram_path_cfg` 仍保留配置原值供表单回显；
    内置表不受影响（它随主模型分片加载，mode 只决定预算怎么拆）。

    外置表启用（mode 非空）时**优先于内置表**：llama.cpp 的 `--ple` 是额外 GGUF
    shard，只含 per_layer_token_embd.weight 的外部表会替换模型自带的那张表。
    因此此时 engram_embedded=False、engram_path/size/quant 都取外置表，
    engram_override_embedded=True；原内置表 tensor 不再加载，但文件 size 里仍包含它，
    所以 weights_size 仍要扣掉原来那张内置表的大小，外置表大小另算进 engram_size。
    """
    # Qwen4 把表放在 split 2/2，所以 `size`（整组总量）里含表。
    # 检测只能读 tensor 段（part2 没有 arch）；gguf 层按 mtime 缓存，冷启动每张卡约 0.2s。
    engram = engram_info(str(path)) if (path and path.exists()) else {}
    embedded_present = bool(engram.get("present"))
    embedded_size = int(engram.get("size") or 0) if embedded_present else 0
    engram_rel = str(cfg_get(values, section, "engram_path", "") or "").strip()
    engram_mode = str(cfg_get(values, section, "engram_mode", "") or "").strip().lower()
    if engram_mode not in ("ssd", "ram", "vram"):
        engram_mode = ""
    # 外置表只在选了位置时生效；空 mode 时整条 engram_path 被忽略（不检测/不校验/不占预算）
    external_active = bool(engram_rel) and bool(engram_mode)
    engram_abs = resolve_path(engram_rel) if external_active else None
    ext = external_table_info(str(engram_abs)) if engram_abs else {}
    # 外置表校验错误（保存时会被拒；手改 conf 时读侧也要能看见原因）
    engram_error = validate_external(str(path or ""), str(engram_abs or "")) if external_active else ""
    override_embedded = bool(external_active and embedded_present)
    if external_active:
        # 外置表替代内置表（不再把内置表当生效表）；缺文件/坏表也不静默回退到内置表。
        engram_present = bool(ext.get("present"))
        engram_size = int(ext.get("size") or 0)
        engram_quant = str(ext.get("quant") or "")
        engram_path = str(engram_abs or "")
        engram_ok = bool(ext.get("ok"))
        engram_embedded = False
    else:
        engram_present = embedded_present
        engram_size = int(engram.get("size") or 0)
        engram_quant = str(engram.get("quant") or "")
        engram_path = str(engram.get("path") or "")
        engram_ok = bool(engram.get("ok"))
        engram_embedded = embedded_present
    # 原内置表即使被外置表替代也不再加载，文件 size 里的那部分仍从主干权重扣掉。
    weights_size = size - embedded_size if embedded_present else size
    if weights_size < 0:
        weights_size = 0
    fields = {
        # Engram（W3-02）：present/embedded/path/size/quant/split/mode/ok。
        # `engram_size` 是 tensor 数据字节数（不是文件大小）；`engram_mode` 留给
        # W3-06/07 生成启动参数，这里只原样下发（非法值归一成空，不猜默认）。
        "engram_present": engram_present,
        "engram_embedded": engram_embedded,
        # 外置表是否**生效**（mode 非空才算）；配置原值见 engram_path_cfg
        "engram_external": external_active,
        # 外置表已取代主模型自带的内置表（llama.cpp --ple 只含 PLE 的 shard 覆盖）
        "engram_override_embedded": override_embedded,
        # 兼容旧字段：现在不再有「外置/内置二选一」冲突，永远 false
        "engram_conflict": False,
        "engram_error": engram_error,
        "engram_path": engram_path,
        # 配置里原样写的路径（外置表输入框回显用；engram_path 是解析后的实际文件）
        "engram_path_cfg": engram_rel,
        "engram_size": engram_size,
        "engram_quant": engram_quant,
        "engram_split": int(engram.get("split_no") or 0) if engram_embedded else 0,
        "engram_mode": engram_mode,
        "engram_ok": engram_ok,
    }
    return weights_size, fields


def _think_max_tok(values: dict, role: str, section: str) -> int:
    """思考长度上限（W2-11）：0 = 不限（启动时映射 --reasoning-budget -1）。

    旧版单模型配置把 `[model] think_max_tok` 当全局值；只有 **base 卡**回落它
    （与两端启动器同一口径，B-01）。自建卡只读自己的卡段，不继承 base 的预算，
    否则给自建卡传了不属于它的思考预算。
    """
    raw = cfg_get(values, section, "think_max_tok", "")
    if not str(raw or "").strip() and role == "base":
        raw = cfg_get(values, "model", "think_max_tok", "")
    return max(0, min(65536, as_int(raw, 0)))


def _param_fields(values: dict, role: str, section: str, rel: str, info: dict,
                  gpu_defaults: dict) -> dict:
    """采样/上下文/量化等按卡参数（卡段没写就回落 [gpu]/[sampling]）。"""
    return {
        # 量化格式（来自文件名，和扫描页/信任判定用同一个 quant_of 口径）：
        # tuning 按它反推参数量、算质量档和激活权重；缺了就只能按 Q4 的 0.58 bpp
        # 硬估，Q5/Q8/F16 的卡参数量/速度都会失真（审计 P2-22）。
        "quant": quant_of(Path(str(rel).replace("\\", "/")).name) if rel else "",
        "alias": cfg_get(values, "server", info["alias_key"], "") or role,
        "section": section,
        "ngl": as_int(cfg_get(values, section, "n_gpu_layers", gpu_defaults["ngl"]),
                      gpu_defaults["ngl"]),
        "ctx": as_int(cfg_get(values, section, "ctx_size", gpu_defaults["ctx"]),
                      gpu_defaults["ctx"]),
        "ctk": cfg_get(values, section, "cache_type_k", gpu_defaults["ctk"]),
        "ctv": cfg_get(values, section, "cache_type_v", gpu_defaults["ctv"]),
        "sampling": {k: cfg_get(values, section, k, cfg_get(values, "sampling", k, ""))
                     for k in SAMPLING_KEYS},
        "max_tokens": as_int(cfg_get(values, section, "max_tokens", "4096"), 4096),
        # 思考长度上限（W2-11）：0 = 不限（启动时映射 --reasoning-budget -1）
        "think_max_tok": _think_max_tok(values, role, section),
    }


def _tools_tier_fields(values: dict, section: str, meta: dict, weights_size: int, rel: str) -> dict:
    """模型能力适配档位（读侧）。显式配置优先；缺失/非法按参数推荐一个可调默认档。

    只在读侧计算默认值，不写配置（/api/state 是轮询接口）。一旦操作者改档，set_trust 会
    把 `tools_tier` 持久化，之后不再随文件变化重算。
    """
    quant = quant_of(Path(str(rel).replace("\\", "/")).name) if rel else ""
    from core.recommend import params_b as estimate_params_b
    params = estimate_params_b(weights_size / (1024 * 1024), quant) if weights_size else 0.0
    experts = int((meta or {}).get("experts") or 0)
    suggested = suggest_tool_tier(params, experts)
    has_tools = bool(meta.get("has_tools")) if meta else True
    rec = recommend_from_params(params, quant, has_tools=has_tools)
    role = "base" if section == "gpu" else section
    tp = trust_policy(values, role, suggested=rec["level"])
    raw_rounds = str(cfg_get(values, section, "max_rounds", "") or "").strip()
    try:
        explicit_rounds = bool(raw_rounds) and 1 <= int(raw_rounds) <= 999
    except ValueError:
        explicit_rounds = False
    max_rounds = (normalize_rounds(raw_rounds) if explicit_rounds
                  else rec["max_rounds"])
    try:
        from core.config_schema import CARD_SCHEMA_VERSION, card_schema_version
        schema_version = card_schema_version(values, role)
        schema_supported = CARD_SCHEMA_VERSION
    except Exception:  # noqa: BLE001 - 纯状态读路径不因可选元数据失败
        schema_version, schema_supported = 1, 1
    policy_fields = {
        "trust": tp["level"], "trust_base": tp["base"],
        "trust_limits": tp["limits"], "trust_overrides": tp["overrides"],
        "trust_explicit": tp["explicit"], "trust_suggested": rec["level"],
        "trust_suggested_label": rec["label"],
        "max_rounds": max_rounds, "max_rounds_suggested": rec["max_rounds"],
        "max_rounds_explicit": explicit_rounds,
        "params_b": rec["params_b"], "quant_q": rec["quant_q"],
        "ability_e": rec["e_score"],
        "schema_version": schema_version,
        "schema_supported_version": schema_supported,
        "schema_needs_migration": schema_version < schema_supported,
    }
    raw_tier = str(cfg_get(values, section, "tools_tier", "") or "").strip().lower()
    if _new_tool_schema(values, section):
        explicit = raw_tier in TIER_IDS
        tier = raw_tier if explicit else suggested
        if tier not in TIER_IDS:
            tier = "tier2"
        custom = normalize_custom_tools(cfg_get(values, section, "tools_custom", ""))
        extra_custom = [name for name in normalize_custom_tools(
            cfg_get(values, section, "tools_custom_extra", ""))
            if name.startswith("custom_")]
        raw_source = str(cfg_get(values, section, "tools_source", "") or "").strip().lower()
        raw_mode = str(cfg_get(values, section, "tools_mode", "") or "").strip().lower()
        if raw_mode in MODES:
            mode = raw_mode
        else:
            mode = MODE_CUSTOM if raw_tier == "custom" else MODE_STANDARD
        dims = {
            "source": raw_source if raw_source in SOURCES else SOURCE_TLH,
            "mode": mode,
            "tier": tier,
            "trust": tp["level"],
            "permission": _card_tool_level(values, section),
            "custom_tools": list(custom),
            "extra_custom_tools": list(extra_custom),
            "mcp_tools": parse_names(cfg_get(values, section, "tools_mcp", "")),
        }
        records = surface_records()
        try:
            if dims["source"] == "mcp" or custom or extra_custom:
                from core import source_runtime
                records = list(records) + source_runtime.external_records()
        except Exception:  # noqa: BLE001 - 动态来源不可用时内置面仍可计算
            records = list(records)
        surface = resolve_tool_surface(dims, dims["permission"], records)
        meta_names = set(surface.meta_names)
        allowed = [name for name in surface.tool_names if name not in meta_names]
        return {
            "tools_tier": tier,
            "tools_tier_explicit": explicit,
            "tools_tier_suggested": suggested,
            "tools_custom": list(custom),
            "tools_custom_extra": list(extra_custom),
            "tools_allowed": allowed,
            "tool_dims": dims,
            **policy_fields,
        }
    explicit = raw_tier in TOOL_TIERS
    tier = raw_tier if explicit else suggested
    custom = normalize_custom_tools(cfg_get(values, section, "tools_custom", ""))
    allowed = tier_tool_names(tier, custom)
    return {
        "tools_tier": tier,
        "tools_tier_explicit": explicit,
        "tools_tier_suggested": suggested,
        "tools_custom": list(custom),
        "tools_custom_extra": [],
        "tools_allowed": list(allowed),
        **policy_fields,
    }
