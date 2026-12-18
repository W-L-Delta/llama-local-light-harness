"""模型卡类接口：扫描、删除、新建、分配、命名/提示词、外观（头像/主题色/背景）。"""
from __future__ import annotations

import os
from pathlib import Path

from config import model_section, resolve_path
from core.engram import validate_external
from core.paths import normalize_raw
from trust import DEFAULT_LIMITS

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
    if "mtp" in low and ("mtp-" in low or low.startswith("mtp")):
        return h._error("这是 MTP 草稿文件，不能当主模型", 400)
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

    - MTP（B-06）：`mtp_on=true` 且没有草稿文件 = 启用模型内置 MTP 头（写 `mtp=true`、
      不写 `mtp_model`），与 `/api/apply`、启动器、推荐一致。
    - 外置 Engram（B-07）：`engram_path` 非空时，`engram_mode` **未传**默认写 `ssd`
      （建卡表单没有位置选择，保证自动带出的外置表建完即生效）；显式传
      `engram_mode=""` 或之后在控制台把位置改回「不启用」= 禁用（读侧忽略
      `engram_path`，不加载、不计预算）。外置表 + 空 mode 的读侧语义见
      `modelcards_build._engram_fields` / `core.engram.budget`。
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
    mm_rel_in = str(payload.get("mmproj") or "").strip()
    if not rel:
        return h._error("请选择模型文件", 400)
    target = A.resolve_path(rel)
    if not target.is_file() or target.suffix.lower() != ".gguf":
        return h._error("模型文件不存在或不是 .gguf：" + rel, 400)
    low = target.name.lower()
    if "mmproj" in low or "projector" in low:
        return h._error("这是视觉投影文件，不能当主模型", 400)
    if "mtp" in low and ("mtp-" in low or low.startswith("mtp")):
        return h._error("这是 MTP 草稿文件，不能当主模型", 400)

    sp = A.split_of(target.name)
    if sp and sp[0] != 1:
        return h._error(
            "这是分片文件（第 %d/%d 片），请选第 1 片：*-%05d-of-%05d.gguf"
            % (sp[0], sp[1], 1, sp[1]), 400)

    norm = str(rel).replace("/", A.os.sep).replace("\\", A.os.sep)
    # 信任等级：没传就按模型能力自动判定（建卡时前端也会显示这个值）
    suggestion = A.trust_from_file(rel)
    trust_level = str(payload.get("trust") or "").strip().lower()
    if trust_level not in A.TRUST_LEVELS:
        trust_level = suggestion["level"]
    updates = {
        "model": {key: norm},
        "server": {"alias_" + key: label or key},
        key: {
            "ctx_size": str(max(1024, min(ctx, 1048576))),
            "n_gpu_layers": str(max(0, min(ngl, 256))),
            "cache_type_k": "q4_0",
            "cache_type_v": "q4_0",
            "flash_attn": "on",
            "trust": trust_level,
        },
    }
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
    if trust_level == "custom":
        ask = str(payload.get("trust_ask") or "kind").strip().lower()
        if ask not in A.TRUST_ASK_MODES:
            ask = "kind"
        updates[key]["trust_ask"] = ask
        raw_limits = payload.get("trust_limits")
        if isinstance(raw_limits, dict):
            for name, default in DEFAULT_LIMITS.items():
                value = A.as_int(raw_limits.get(name), default)
                updates[key]["limit_" + name] = str(max(-1, min(999, value)))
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

    # W3-13：建卡时自动发现的 MTP 草稿 / 外置 Engram 表也一并落盘。
    # B-06：`mtp_on=true` 且没有草稿文件 = 启用模型内置 MTP 头（与 /api/apply、
    # 启动器、推荐一致），不再要求必须有独立草稿文件；有文件时才写 mtp_model。
    mtp_on_raw = payload.get("mtp_on")
    mtp_on = (None if mtp_on_raw is None
              else str(mtp_on_raw).strip().lower() in ("true", "1", "yes", "on"))
    mtp_rel_in = str(payload.get("mtp") or "").strip()
    if mtp_rel_in:
        mt_target = A.resolve_path(mtp_rel_in)
        if not mt_target.is_file() or mt_target.suffix.lower() != ".gguf":
            return h._error("MTP 草稿文件不存在或不是 .gguf：" + mtp_rel_in, 400)
        low = mt_target.name.lower()
        if "mmproj" in low or "projector" in low or "engram" in low:
            return h._error(
                "这看起来是投影/Engram 附件，不能当 MTP 草稿文件：" + mtp_rel_in, 400)
        updates[key]["mtp_model"] = str(mtp_rel_in).replace("/", A.os.sep).replace("\\", A.os.sep)
        # 没传开关、但明确给了草稿文件：默认启用；UI 会显式传 true/false
        updates[key]["mtp"] = "true" if (mtp_on is None or mtp_on) else "false"
    elif mtp_on is not None:
        # 没有草稿文件：true = 启用模型内置 MTP 头（不写 mtp_model），false = 明确关闭
        updates[key]["mtp"] = "true" if mtp_on else "false"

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
                       "suggestion": suggestion, "warnings": warnings,
                       "roles": list(A.all_roles(A.parse_conf()).keys())})


def post_12_model_name(h, path, payload, A):
    role = str(payload.get("role") or "").strip().lower()
    try:
        data = A.save_name(role, str(payload.get("name") or ""))
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model display name saved for {role}")
    return h._json({"ok": True, "names": data})


def post_13_model_prompt(h, path, payload, A):
    role = str(payload.get("role") or "").strip().lower()
    try:
        data = A.save_prompt(role, str(payload.get("text") or ""))
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model prompt saved for {role}")
    return h._json({"ok": True, "prompts": data})


def post_model_avatar(h, path, payload, A):
    role = str(payload.get("role") or "").strip().lower()
    try:
        data = A.save_avatar(role, str(payload.get("avatar") or ""))
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model avatar saved for {role}")
    return h._json({"ok": True, "avatar": data.get(role, "")})


def post_model_theme(h, path, payload, A):
    """设置某个模型卡的主题色（accent 为空 = 用默认主题色）。"""
    role = str(payload.get("role") or "").strip().lower()
    # theme（全局主色）与 accent（强调色）是两件事，只更新传了的那个
    kw = {}
    if "theme" in payload:
        kw["theme"] = payload.get("theme")
    if "accent" in payload:
        kw["accent"] = payload.get("accent")
    try:
        data = A.save_model_theme(role, **kw)
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model theme saved for {role}")
    return h._json({"ok": True, "look": A.model_public_entry(role)})


def post_model_background(h, path, payload, A):
    """上传 / 清除某个模型卡的聊天背景（data URL，和头像一个路子）。"""
    role = str(payload.get("role") or "").strip().lower()
    try:
        if payload.get("clear"):
            data = A.clear_model_background(role)
        else:
            data = A.save_model_background(role, str(payload.get("background") or ""))
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model background updated for {role}")
    return h._json({"ok": True, "look": A.model_public_entry(role)})


def post_9_model_auto_mmproj(h, path, payload, A):
    """给现有模型卡配对视觉投影（自动搜索或手工选定的路径）。

    搜索顺序：模型所在目录 → ROOT/models。文件级错误才淘汰候选；名字/维度问题只作为
    `warnings` 返回。W9 起也接受 `path`：手动选择投影时同样校验存在性与扩展名。
    """
    role = str(payload.get("role") or "").strip().lower()
    values = A.parse_conf()
    if role not in A.all_roles(values):
        return h._error("未知模型：" + role, 400)
    info = A.build_models(values).get(role) or {}
    model_path = Path(str(info.get("path") or ""))
    if not model_path.is_file():
        return h._error("模型文件不存在：" + str(model_path), 400)

    manual = normalize_raw(payload.get("path"))
    if "path" in payload and not manual:
        return h._error("请选择投影文件", 400)
    if manual:
        mm_target = Path(A.resolve_path(manual))
        # 与 /api/models/new 共用校验（文件级错误阻断，名字/维度仅警告）
        mm_check = inspect_mmproj(model_path, mm_target, A, shown=manual)
        if mm_check["error"]:
            return h._error(mm_check["error"], 400)
        warnings = mm_check["warnings"]
        if warnings:
            A.log("mmproj warning for %s: %s" % (role, "；".join(warnings)))
        rel = str(mm_target)
        try:
            rel = str(mm_target.relative_to(A.ROOT))
        except ValueError:
            pass
        section = "gpu" if role == "base" else role
        A.backup_conf()
        try:
            A.update_conf({section: {"mmproj": rel.replace("/", A.os.sep).replace("\\", A.os.sep)}})
        except ValueError as exc:
            return h._error(str(exc), 400)
        A.log(f"manual mmproj for {role}: {rel}")
        return h._json({"ok": True, "mmproj": rel, "vision_ok": True,
                        "source": "manual", "dim_ok": True,
                        "warnings": warnings})

    def collect(folder: Path):
        out = []
        if not folder.is_dir():
            return out
        for p in sorted(folder.glob("*.gguf")):
            low = p.name.lower()
            if not (("mmproj" in low) or ("projector" in low) or (".mmproj." in low)):
                continue
            # 与 /api/models/new 同一口径：只拦文件级错误，名字/维度不匹配保留为警告
            mm_check = inspect_mmproj(model_path, p, A)
            if mm_check["error"]:
                continue
            out.append({"path": p, "dim_ok": True, "identity": A.mmproj_identity(p.name),
                        "warnings": mm_check["warnings"]})
        return out

    # 同目录优先：只有同目录一个可用候选都没有时才去 models/ 找
    cands = collect(model_path.parent)
    source = str(model_path.parent)
    if not cands:
        cands = collect(Path(A.ROOT) / "models")
        source = str(Path(A.ROOT) / "models")
    if not cands:
        return h._error("没有找到与模型匹配的视觉投影（同目录或 models/ 下）", 404)

    named = [c for c in cands if c["identity"]]
    generic = [c for c in cands if not c["identity"]]
    if len(named) == 1:
        pick = named[0]
    elif not named and len(generic) == 1:
        pick = generic[0]
    elif len(cands) == 1:
        pick = cands[0]
    else:
        return h._error("找到多个候选投影，请手动指定：" + "、".join(c["path"].name for c in cands), 409)

    chosen = pick["path"]
    rel = str(chosen)
    try:
        rel = str(chosen.relative_to(A.ROOT))
    except ValueError:
        pass
    section = "gpu" if role == "base" else role
    A.backup_conf()
    try:
        A.update_conf({section: {"mmproj": rel.replace("/", A.os.sep).replace("\\", A.os.sep)}})
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"auto mmproj for {role}: {rel} (source={source})")
    return h._json({
        "ok": True, "mmproj": rel, "vision_ok": True, "source": source,
        "dim_ok": pick["dim_ok"], "warnings": pick.get("warnings") or [],
        "candidates": [c["path"].name for c in cands],
    })


def post_22_model_request_params(h, path, payload, A):
    """只写「请求级」参数（目前是 max_tokens），**不启动后台任务、不重启模型**。

    审计 §11.2：max_tokens 是请求级参数，之前只能跟着「应用并重启」走，改一次就重启
    llama-server；聊天页又靠 20s 轮询刷新，看起来像「改了不生效」。这里给它一条
    即时生效的写入路径：下一条消息就用新值。
    """
    role = str(payload.get("model") or "").strip().lower()
    values = A.parse_conf()
    if role not in A.all_roles(values):
        return h._error("未知模型：" + role, 400)
    updates = {}
    if "max_tokens" in payload:
        try:
            n = int(payload.get("max_tokens") or 0)
        except (TypeError, ValueError):
            return h._error("max_tokens 需在 16..32768 之间", 400)
        if not (16 <= n <= 32768):
            return h._error("max_tokens 需在 16..32768 之间", 400)
        updates["max_tokens"] = str(n)
    if "think_max_tok" in payload:
        try:
            t = int(payload.get("think_max_tok") or 0)
        except (TypeError, ValueError):
            return h._error("think_max_tok 需在 0..65536 之间（0=不限）", 400)
        if not (0 <= t <= 65536):
            return h._error("think_max_tok 需在 0..65536 之间（0=不限）", 400)
        updates["think_max_tok"] = str(t)
    if not updates:
        return h._error("缺少要修改的项：max_tokens / think_max_tok", 400)
    A.backup_conf()
    A.update_conf({model_section(role): updates})
    cur = (A.build_models(values) or {}).get(role) or {}

    def _as_int(value, default):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    return h._json({"ok": True, "role": role, "applies": "request",
                    "max_tokens": _as_int(updates.get("max_tokens", cur.get("max_tokens")), 4096),
                    "think_max_tok": _as_int(updates.get("think_max_tok", cur.get("think_max_tok")), 0)})


def post_24_model_thinking(h, path, payload, A):
    """设置某张卡的思考档位（W2-04）。

    合法值 = auto + 该模型模板支持的档位；非法值返回 400 且**不写配置**。
    切到不支持该档位的模型时，`thinking_fields()` 会在读侧回退 auto。
    """
    # W2-06：只接受档位，不接受直接传模板参数——否则客户端可能同时塞两个变量。
    for forbidden in ("chat_template_kwargs", "enable_thinking", "reasoning_effort"):
        if forbidden in payload:
            return h._error("只接受 thinking 档位，不接受直接传 " + forbidden + "（禁止混发）", 400)
    role = str(payload.get("model") or payload.get("role") or "").strip().lower()
    values = A.parse_conf()
    if role not in A.all_roles(values):
        return h._error("未知模型：" + role, 400)
    info = (A.build_models(values) or {}).get(role) or {}
    levels = list(info.get("thinking_levels") or [])
    mode = str(payload.get("thinking") or "").strip().lower()
    allowed = ["auto"] + levels
    if mode not in allowed:
        return h._error("不支持的思考档位：" + (mode or "(空)") +
                        "；可用：" + " / ".join(allowed), 400)
    A.backup_conf()
    A.update_conf({model_section(role): {"thinking": mode}})
    return h._json({"ok": True, "role": role, "thinking": mode,
                    "thinking_levels": levels,
                    "thinking_kwarg": info.get("thinking_kwarg") or ""})


def post_25_model_engram(h, path, payload, A):
    """设置某张卡的 Engram 位置 / 外置表（W3-07）。

    - `mode`：`""`（不启用）/ `ssd` / `ram` / `vram`；
    - `path` 非空时必须通过 `validate_external`（存在、是 GGUF、有表、不是主模型/分片、
      不与模型 split 里的内置表同时）；`path` 不传时保留卡上已配置的值；
    - 只写 conf，不自己重启：返回 `restart_required`，由控制台「应用并重启」生效。
    """
    role = str(payload.get("model") or payload.get("role") or "").strip().lower()
    values = A.parse_conf()
    if role not in A.all_roles(values):
        return h._error("未知模型：" + role, 400)
    info = (A.build_models(values) or {}).get(role) or {}
    current_mode = str(info.get("engram_mode") or "")
    mode = str(payload.get("mode", current_mode) or "").strip().lower()
    if mode not in ("", "ssd", "ram", "vram"):
        return h._error("Engram 位置只能是 ssd / ram / vram（留空 = 不启用）", 400)
    if "path" in payload:
        engram_rel = str(payload.get("path") or "").strip()
    else:
        engram_rel = str(info.get("engram_path_cfg") or "").strip()
    if engram_rel and mode:
        # B-07：空 mode = 不启用外置表；禁用时忽略路径（也不因旧路径失效而卡住「不启用」）
        err = validate_external(str(info.get("path") or ""), str(resolve_path(engram_rel)))
        if err:
            return h._error(err, 400)
    section = model_section(role)
    A.backup_conf()
    A.update_conf({section: {
        "engram_mode": mode,
        "engram_path": engram_rel.replace("/", os.sep).replace("\\", os.sep),
    }})
    return h._json({"ok": True, "role": role, "engram_mode": mode,
                    "engram_path": engram_rel, "restart_required": True})


ROUTES = {
    "/api/models/remove": post_4_models_remove,
    "/api/models/promote-base": post_6_models_promote_base,
    "/api/models/new": post_7_models_new,
    "/api/model/file": post_model_file,
    "/api/model-auto-mmproj": post_9_model_auto_mmproj,
    "/api/model-name": post_12_model_name,
    "/api/model-avatar": post_model_avatar,
    "/api/model-theme": post_model_theme,
    "/api/model-background": post_model_background,
    "/api/model-prompt": post_13_model_prompt,
    "/api/model/request-params": post_22_model_request_params,
    "/api/model/thinking": post_24_model_thinking,
    "/api/model/engram": post_25_model_engram,
}
