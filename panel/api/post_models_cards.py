"""模型卡增删改与视觉投影校验：新建、删除、换模型文件、promote base、投影维度告警。"""
from __future__ import annotations

import os
from pathlib import Path

from core.drafthead import (DRAFT_TYPES, default_draft_n_max,
                            looks_like_draft_head_name)
from core.config_schema import CARD_SCHEMA_VERSION
from core.engram import validate_external
from core.paths import normalize_raw
from core.tool_surface import TIER_IDS
from trust import apply_trust_update, normalize_level
from tools_catalog import LEVELS, TOOL_TIERS, normalize_custom_tools
from tool_surface_admin import apply_surface_fields

def _mmproj_warnings(model_path: Path, mm_path: Path, A, label: str) -> list[str]:
    """读模型/投影的 GGUF 元数据并比对维度；名字/维度问题只作为警告返回。"""
    warnings: list[str] = []
    if not A.mmproj_matches(model_path.name, mm_path.name):
        warnings.append("投影与模型名不匹配，仍可使用：" + label)
    try:
        model_meta = A.gguf_meta(str(model_path)) or {}
        mm_meta = A.gguf_meta(str(mm_path)) or {}
    except Exception:  # noqa: BLE001
        warnings.append("读取 GGUF 元数据失败，无法校验投影维度，仍可使用：" + label)
        return warnings
    try:
        emb = int(model_meta.get("embd") or 0)
        proj = int(mm_meta.get("proj_dim") or 0)
    except (TypeError, ValueError):
        emb = proj = 0
    if not (emb and proj):
        warnings.append("读取 GGUF 元数据失败（缺少维度信息），无法校验投影维度，仍可使用：" + label)
    elif not A.mmproj_dim_ok(model_meta, mm_meta):
        warnings.append("投影维度与模型不匹配（%d ≠ %d），仍可使用：" % (proj, emb) + label)
    return warnings


def inspect_mmproj(model_path: Path, mm_path: Path, A, shown: str = "") -> dict:
    """视觉投影校验：文件级错误才阻断，名字/维度等只返回警告。

    `/api/models/new` 与 `/api/model-auto-mmproj` 共用同一口径。文件不存在或不是
    `.gguf` 时返回 ``error``；其余问题放进 ``warnings``，仍允许使用该投影。
    """
    label = shown or str(mm_path.name)
    if not mm_path.is_file():
        return {"error": "投影文件不存在：" + label, "warnings": []}
    if mm_path.suffix.lower() != ".gguf":
        return {"error": "投影文件不存在或不是 .gguf：" + label, "warnings": []}
    return {"error": "", "warnings": _mmproj_warnings(model_path, mm_path, A, label)}


def validate_mmproj(model_path: Path, mm_path: Path, A, shown: str = "") -> str:
    """兼容旧调用：只返回会阻止保存的文件级错误。"""
    return inspect_mmproj(model_path, mm_path, A, shown=shown)["error"]


def post_4_models_remove(h, path, payload, A):
    key = str(payload.get("key") or "").strip().lower()
    values = A.parse_conf()
    roles = A.all_roles(values)
    if key not in roles:
        return h._error(f"没有这个槽位：{key}", 400)
    if roles[key].get("builtin"):
        return h._error("内置槽位不能删除（可以把模型文件换掉）", 400)
    if key in A.RESERVED_SECTIONS:
        return h._error("保留段名不能删除", 400)
    # 先算 [pool] 里对这个槽位的引用，删卡时一起清掉，避免留下指向不存在模型的脏项
    pool = A.pool_cfg(values)
    pool_updates = {}
    if key in pool["models"]:
        remaining = [r for r in pool["models"] if r != key]
        pool_updates["models"] = ",".join(remaining)
    if key in pool["ports"]:
        ports = {r: p for r, p in pool["ports"].items() if r != key}
        pool_updates["ports"] = A.pool_ports_text(ports)
    try:
        A.conf_delete({"model": [key], "server": ["alias_" + key]}, [key])
    except Exception as exc:  # noqa: BLE001
        return h._error(f"删除失败：{exc}", 500)
    if pool_updates:
        try:
            A.update_conf({"pool": pool_updates})
        except ValueError as exc:
            A.log(f"model card removed but pool cleanup failed: {exc}")
    # 名字/提示词/视觉开关/头像四类 sidecar 一起清；内置卡已在上面拦住
    try:
        cleaned = A.drop_role_data(key)
    except Exception as exc:  # noqa: BLE001
        A.log(f"model card removed but sidecar cleanup failed: {exc}")
        cleaned = {}
    if A.cfg_get(A.parse_conf(), "models", "active", "base").lower() == key:
        # 删掉的正好是激活卡：落到第一张「有模型」的卡；一张都没有才退回 base（空槽）
        nxt = A.first_available_role(A.parse_conf()) or "base"
        A.conf_set_active(nxt)
    A.log(f"model card removed: {key}")
    return h._json({"ok": True, "removed": key, "cleaned": cleaned,
                       "roles": list(A.all_roles(A.parse_conf()).keys())})


def post_model_file(h, path, payload, A):
    """更换已有模型卡的模型文件（W9-04）。只写配置，不重启服务。"""
    role = str(payload.get("role") or "").strip().lower()
    values = A.parse_conf()
    roles = A.all_roles(values)
    if role not in roles:
        return h._error("没有这个槽位：" + role, 400)
    file_key = str((roles.get(role) or {}).get("file_key") or role)
    raw = normalize_raw(payload.get("file"))
    if not raw:
        return h._error("模型文件不能为空", 400)
    target = A.resolve_path(raw)
    if not target.is_file() or target.suffix.lower() != ".gguf":
        return h._error("模型文件不存在或不是 .gguf：" + raw, 400)
    low = target.name.lower()
    if "mmproj" in low or "projector" in low:
        return h._error("这是视觉投影文件，不能当主模型", 400)
    if looks_like_draft_head_name(low):
        return h._error("这是草稿头文件，不能当主模型（MTP / DSpark / Eagle3）", 400)
    sp = A.split_of(target.name)
    if sp and sp[0] != 1:
        return h._error(
            "这是分片文件（第 %d/%d 片），请选第 1 片：*-%05d-of-%05d.gguf"
            % (sp[0], sp[1], 1, sp[1]), 400)
    norm = raw.replace("/", A.os.sep).replace("\\", A.os.sep)
    A.backup_conf()
    try:
        A.update_conf({"model": {file_key: norm}})
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model file changed: {role} <- {norm}")
    info = A.build_models(A.parse_conf()).get(role) or {}
    return h._json({"ok": True, "role": role, "file": norm,
                    "vision_ok": bool(info.get("vision_ok"))})


def _promote_sidecars(src: str, dst: str, log) -> dict:
    """把显示名/提示词/视觉开关/头像/主题色/背景从 src 搬到 dst，并清掉 src 的残留。"""
    moved: dict = {}
    from modelsidecar import (drop_role_data, load_avatars, load_names, load_prompts,
                              load_vision, save_avatar, save_name, save_prompt, save_vision)

    try:
        names, prompts = load_names(), load_prompts()
        avatars, vision = load_avatars(), load_vision()
        if names.get(src):
            save_name(dst, names[src])
            moved["name"] = True
        if prompts.get(src):
            save_prompt(dst, prompts[src])
            moved["prompt"] = True
        if avatars.get(src):
            save_avatar(dst, avatars[src])
            moved["avatar"] = True
        if vision.get(src):
            save_vision(dst, True)
            moved["vision"] = True
        drop_role_data(src)
    except Exception as exc:  # noqa: BLE001 - 显示层数据搬不过去不影响启动
        log(f"promote base: sidecar 迁移失败：{exc}")

    try:
        from core import modellook

        look = modellook.look_for(src)
        if look.get("theme") or look.get("accent"):
            modellook.save_color(dst, theme=look.get("theme") or "",
                                 accent=look.get("accent") or "")
            moved["theme"] = True
        if look.get("background"):
            modellook.save_background(dst, look["background"])
            moved["background"] = True
        modellook.save_color(src, theme="", accent="")
        modellook.clear_background(src)
    except Exception as exc:  # noqa: BLE001
        log(f"promote base: 外观迁移失败：{exc}")
    return moved


def post_6_models_promote_base(h, path, payload, A):
    """把 base 卡上的模型/参数/别名搬成一张普通卡，然后把 base 清空成纯占位槽。

    为什么需要它（2026-12-13 约定）：base 是内置卡，不能删也不能换模型文件；
    降级成空槽后，所有实际模型都是可编辑/可删除的普通卡。alias 保持原值，
    旧会话里记录的 `model` 不变，聊天页不用重新选模型。
    """
    values = A.parse_conf()
    info = A.build_models(values).get("base") or {}
    rel = str(info.get("file") or "").strip()
    if not rel:
        return h._error("base 已经是空槽了，不需要转换", 400)
    if not info.get("exists"):
        return h._error("base 的模型文件不在磁盘上，先把路径改对再转换", 400)
    roles = A.all_roles(values)
    stem = A.model_base_name(rel) or Path(rel).stem
    slug = A.re.sub(r"[^a-z0-9]+", "_", str(stem).lower()).strip("_")[:32]
    if len(slug) < 2 or not A.ROLE_KEY_RE.match(slug):
        slug = "base_model"
    new_role = slug
    n = 2
    while new_role in roles or new_role in A.RESERVED_SECTIONS:
        new_role = f"{slug[:28]}_{n}"
        n += 1

    base_sec = dict(values.get("gpu") or {})
    new_sec = {k: v for k, v in base_sec.items() if k != "mmproj"}
    # 视觉投影只搬与这个模型匹配的那份（[gpu] mmproj 可能是历史遗留的另一模型的投影）
    mm = ""
    for cand in (base_sec.get("mmproj"), (values.get("model") or {}).get("mmproj")):
        cand = str(cand or "").strip()
        if cand and A.mmproj_matches(rel, cand):
            mm = cand
            break
    if mm:
        new_sec["mmproj"] = mm
    elif "vision" in new_sec:
        new_sec["vision"] = "false"     # 没有匹配投影时别让新卡带着 vision=on 起不来

    alias = str((values.get("server") or {}).get("alias") or "").strip() or new_role
    updates = {
        "model": {new_role: rel},
        "server": {"alias_" + new_role: alias},
        new_role: new_sec,
    }
    # 激活卡原来是 base 的话，转换后指向新卡
    if str(A.cfg_get(values, "models", "active", "base") or "").lower() == "base":
        updates["models"] = {"active": new_role}
    # 常驻池里引用了 base 的话一起换成新卡（否则池子指向一个空槽）
    pool = A.pool_cfg(values)
    pool_updates = {}
    if "base" in (pool.get("models") or []):
        pool_updates["models"] = ",".join(
            new_role if role == "base" else role for role in pool["models"])
    ports = dict(pool.get("ports") or {})
    if "base" in ports:
        ports[new_role] = ports.pop("base")
        pool_updates["ports"] = A.pool_ports_text(ports)
    if pool_updates:
        updates["pool"] = pool_updates

    A.backup_conf()
    try:
        A.update_conf(updates)
    except ValueError as exc:
        return h._error(str(exc), 400)
    try:
        A.conf_delete({"model": ["model", "mmproj"], "server": ["alias"]})
    except Exception as exc:  # noqa: BLE001
        A.log(f"promote base: 新卡 {new_role} 已写入，但清空 base 失败：{exc}")
        return h._error(f"新卡 {new_role} 已创建，但清空 base 失败：{exc}", 500)

    moved = _promote_sidecars("base", new_role, A.log)
    A.log(f"base promoted to model card: {new_role} (alias {alias})")
    return h._json({"ok": True, "role": new_role, "alias": alias, "moved": moved,
                    "roles": list(A.all_roles(A.parse_conf()).keys())})


def post_7_models_new(h, path, payload, A):
    """新建自建模型卡（W3-13）。

    - 草稿头（MTP / DSpark / Eagle3）：`draft_type` 仅在 payload 带键时写（`mtp` 默认 / `dspark` / `eagle3`）。
      MTP（B-06）：`mtp_on=true` 且没有草稿文件 = 启用模型内置 MTP 头（写 `mtp=true`、
      不写 `mtp_model`），与 `/api/apply`、启动器、推荐一致。DSpark / Eagle3 必须有 `.gguf`
      草稿头文件；带文件且为 DSpark 时写 `draft_n_max` = 草稿头 block size（读不到 7），
      Eagle3 写默认 3。
    - 外置 Engram（B-07）：`engram_path` 非空时，`engram_mode` **未传**默认写 `ssd`
      （建卡表单没有位置选择，保证选中的外置表建完即生效）；显式传
      `engram_mode=""` 或之后在控制台把位置改回「不启用」= 禁用（读侧忽略
      `engram_path`，不加载、不计预算）。主模型带内置表时也允许选外置表，
      启用后外置表替代内置表（llama.cpp --ple 的额外 shard 覆盖）。
      外置表 + 空 mode 的读侧语义见 `modelcards_fields._engram_fields` / `core.engram.budget`。
    """
    key = str(payload.get("key") or "").strip().lower()
    rel = str(payload.get("file") or "").strip()
    label = str(payload.get("label") or "").strip()[:40]
    ctx = A.as_int(payload.get("ctx"), 32768)
    ngl = A.as_int(payload.get("ngl"), 99)
    if not A.ROLE_KEY_RE.match(key):
        suggestion = A.re.sub(r"[^a-z0-9_]+", "_", key.lower()).strip("_")[:32] or "my_model"
        return h._error(
            f"槽位名不合法：\"{key}\"。只能用 a-z、0-9、下划线，2-32 字符"
            f"（不要大写、空格、点、横线）。建议改用：{suggestion}", 400)
    values = A.parse_conf()
    if key in A.RESERVED_SECTIONS:
        return h._error(f"「{key}」是保留段名，不能当槽位名", 400)
    if key in A.all_roles(values):
        return h._error(f"槽位已存在：{key}", 400)
    # 草稿头类型（MTP / DSpark / Eagle3）：仅 payload 带键时写入；非法值直接拒绝
    draft_type_given = "draft_type" in payload
    draft_type_raw = str(payload.get("draft_type") or "").strip()
    if draft_type_given and draft_type_raw.lower() not in DRAFT_TYPES:
        return h._error(f"草稿头类型只能是 mtp / dspark / eagle3：{draft_type_raw}", 400)
    draft_type = draft_type_raw.lower() if draft_type_given else "mtp"
    mm_rel_in = str(payload.get("mmproj") or "").strip()
    if not rel:
        return h._error("请选择模型文件", 400)
    target = A.resolve_path(rel)
    if not target.is_file() or target.suffix.lower() != ".gguf":
        return h._error("模型文件不存在或不是 .gguf：" + rel, 400)
    low = target.name.lower()
    if "mmproj" in low or "projector" in low:
        return h._error("这是视觉投影文件，不能当主模型", 400)
    if looks_like_draft_head_name(low):
        return h._error("这是草稿头文件，不能当主模型（MTP / DSpark / Eagle3）", 400)

    sp = A.split_of(target.name)
    if sp and sp[0] != 1:
        return h._error(
            "这是分片文件（第 %d/%d 片），请选第 1 片：*-%05d-of-%05d.gguf"
            % (sp[0], sp[1], 1, sp[1]), 400)

    norm = str(rel).replace("/", A.os.sep).replace("\\", A.os.sep)
    # 信任等级：没传就按模型能力自动判定（建卡时前端也会显示这个值）
    suggestion = A.trust_from_file(rel)
    trust_level = normalize_level(payload.get("trust")) or suggestion["level"]
    # 工具等级：建卡时按模型能力给推荐默认，之后操作者可在控制台随时修改。
    raw_tier = str(payload.get("tools_tier") or "").strip().lower()
    new_schema = bool(str(payload.get("tools_source") or "").strip()
                      or str(payload.get("tools_mode") or "").strip())
    surface_update = {}
    tools_level = ""
    surface_mode = ""
    if new_schema:
        candidate = dict(payload)
        candidate["tools_source"] = str(payload.get("tools_source") or "tlh").strip().lower()
        candidate["tools_mode"] = str(payload.get("tools_mode") or "standard").strip().lower()
        surface_mode = candidate["tools_mode"]
        try:
            apply_surface_fields(candidate, surface_update)
        except ValueError as exc:
            return h._error(str(exc), 400)
        tools_tier = raw_tier if raw_tier in TIER_IDS else str(suggestion.get("tools_tier") or "tier2")
        if tools_tier not in TIER_IDS:
            tools_tier = "tier2"
        tools_level = str(payload.get("tools_level") or "").strip().lower() or "off"
        if tools_level not in LEVELS:
            return h._error("工具权限只能是 off / read / write / full", 400)
    else:
        tools_tier = raw_tier if raw_tier in TOOL_TIERS else str(suggestion.get("tools_tier") or "tier2")
        if tools_tier not in TOOL_TIERS:
            tools_tier = "tier2"
    updates = {
        "model": {key: norm},
        "server": {"alias_" + key: label or key},
        key: {
            "ctx_size": str(max(1024, min(ctx, 1048576))),
            "n_gpu_layers": str(max(0, min(ngl, 256))),
            "cache_type_k": "q4_0",
            "cache_type_v": "q4_0",
            "flash_attn": "on",
            "schema_version": str(CARD_SCHEMA_VERSION),
            "tools_tier": tools_tier,
        },
    }
    if not new_schema and "orchestration" in payload:
        try:
            apply_surface_fields(payload, updates[key])
        except ValueError as exc:
            return h._error(str(exc), 400)
    trust_payload = {key: payload[key] for key in
                     ("trust_base", "base", "limits", "trust_overrides", "max_rounds")
                     if key in payload}
    trust_payload["trust"] = trust_level
    trust_payload.setdefault("max_rounds", suggestion.get("max_rounds", 24))
    try:
        apply_trust_update(trust_payload, values, key, updates[key])
    except ValueError as exc:
        return h._error(str(exc), 400)
    if new_schema:
        updates[key].update(surface_update)
        updates[key]["tools_level"] = tools_level
    if new_schema and (surface_mode == "custom" or "tools_custom" in payload):
        updates[key]["tools_custom"] = ",".join(
            normalize_custom_tools(payload.get("tools_custom")))
    elif not new_schema and (tools_tier == "custom" or "tools_custom" in payload):
        updates[key]["tools_custom"] = ",".join(
            normalize_custom_tools(payload.get("tools_custom")))
    # MoE 新卡默认把专家放内存：否则 8G 级显卡全层上卡会在 Linux 直接启动失败，
    # Windows 也会因显存溢出占用大量共享内存。稠密模型忽略这两个字段。
    try:
        card_meta = A.gguf_meta(str(target)) or {}
        experts = int(card_meta.get("experts") or 0)
    except Exception:  # noqa: BLE001
        experts = 0
    if experts > 0:
        def _flag(value):
            return str(value).strip().lower() in ("true", "1", "yes", "on")

        cpu_in = payload.get("cpu_moe") if "cpu_moe" in payload else None
        n_in = payload.get("n_cpu_moe") if "n_cpu_moe" in payload else None
        n_cpu = max(0, min(256, A.as_int(n_in, 0)))
        cpu_moe = True if cpu_in is None and n_in is None else _flag(cpu_in)
        if cpu_moe and n_cpu > 0:
            return h._error("--cpu-moe 与 --n-cpu-moe 只能二选一", 400)
        updates[key]["cpu_moe"] = "true" if cpu_moe else "false"
        updates[key]["n_cpu_moe"] = str(n_cpu)
    warnings: list[str] = []
    if mm_rel_in:
        mm_target = A.resolve_path(mm_rel_in)
        # 与 /api/model-auto-mmproj 同一口径：只拦文件级错误，名字/维度不匹配仅警告
        mm_check = inspect_mmproj(target, mm_target, A, shown=mm_rel_in)
        if mm_check["error"]:
            return h._error(mm_check["error"], 400)
        warnings.extend(mm_check["warnings"])
        if warnings:
            A.log("mmproj warning for new card %s: %s" % (key, "；".join(warnings)))
        mm_norm = str(mm_rel_in).replace("/", A.os.sep).replace("\\", A.os.sep)
        updates[key]["mmproj"] = mm_norm

    # W3-13：建卡时自动发现的草稿头（MTP / DSpark / Eagle3）/ 外置 Engram 表也一并落盘。
    # B-06：`mtp_on=true` 且没有草稿文件 = 启用模型内置 MTP 头（仅 MTP；与 /api/apply、
    # 启动器、推荐一致），有文件时才写 mtp_model；DSpark 必须有独立草稿头文件（.gguf）。
    mtp_on_raw = payload.get("mtp_on")
    mtp_on = (None if mtp_on_raw is None
              else str(mtp_on_raw).strip().lower() in ("true", "1", "yes", "on"))
    mtp_rel_in = str(payload.get("mtp") or "").strip()
    if draft_type in ("dspark", "eagle3") and mtp_on is True and not mtp_rel_in:
        draft_label = "Eagle3" if draft_type == "eagle3" else "DSpark"
        return h._error(f"{draft_label} 草稿头需要选择草稿头文件（.gguf）", 400)
    if mtp_rel_in:
        mt_target = A.resolve_path(mtp_rel_in)
        if not mt_target.is_file() or mt_target.suffix.lower() != ".gguf":
            return h._error("草稿头文件不存在或不是 .gguf：" + mtp_rel_in, 400)
        low = mt_target.name.lower()
        if "mmproj" in low or "projector" in low or "engram" in low:
            return h._error(
                "这看起来是投影/Engram 附件，不能当草稿头文件：" + mtp_rel_in, 400)
        updates[key]["mtp_model"] = str(mtp_rel_in).replace("/", A.os.sep).replace("\\", A.os.sep)
        # 没传开关、但明确给了草稿文件：默认启用；UI 会显式传 true/false
        updates[key]["mtp"] = "true" if (mtp_on is None or mtp_on) else "false"
        if draft_type == "eagle3":
            updates[key]["draft_n_max"] = default_draft_n_max("eagle3")
        elif draft_type == "dspark":
            # DSpark 的 --spec-draft-n-max 默认跟草稿头 block size（dflash.block_size），读不到 7
            block = 0
            try:
                block = A.as_int((A.gguf_meta(str(mt_target)) or {}).get("draft_block_size"), 0)
            except Exception:  # noqa: BLE001  读不到元数据退回默认 7
                block = 0
            updates[key]["draft_n_max"] = default_draft_n_max("dspark", block)
    elif mtp_on is not None:
        # 没有草稿文件：true = 启用模型内置 MTP 头（不写 mtp_model），false = 明确关闭
        updates[key]["mtp"] = "true" if mtp_on else "false"
    if draft_type_given:
        # 类型只在 payload 带键时写入；旧 payload 不写 draft_type（读侧默认 mtp）
        updates[key]["draft_type"] = draft_type

    en_rel_in = str(payload.get("engram") or "").strip()
    en_mode_given = "engram_mode" in payload
    en_mode = str(payload.get("engram_mode") or "").strip().lower()
    if en_mode not in ("", "ssd", "ram", "vram"):
        return h._error("Engram 位置只能是 ssd / ram / vram（留空 = 不启用）", 400)
    if en_rel_in:
        en_target = A.resolve_path(en_rel_in)
        err = validate_external(str(target), str(en_target))
        if err:
            return h._error(err, 400)
        updates[key]["engram_path"] = str(en_rel_in).replace("/", A.os.sep).replace("\\", A.os.sep)
        # B-07：空 mode = 禁用外置 Engram（读侧忽略 engram_path）。建卡表单没有位置
        # 选择，自动带出外置表时默认 SSD 分页，保证建完卡就按预期生效；显式传
        # `engram_mode=""` 或之后在控制台 Engram 卡把位置改回「不启用」即为停用。
        if not en_mode and not en_mode_given:
            en_mode = "ssd"
    if en_mode:
        updates[key]["engram_mode"] = en_mode
    A.backup_conf()
    try:
        A.update_conf(updates)
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model card created: {key} <- {norm}")
    return h._json({"ok": True, "key": key, "trust": trust_level,
                       "tools_tier": tools_tier,
                       "suggestion": suggestion, "warnings": warnings,
                       "roles": list(A.all_roles(A.parse_conf()).keys())})
