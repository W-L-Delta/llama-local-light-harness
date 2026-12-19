"""模型卡元数据与外观：名称、提示词、头像、主题色、背景、自动配对视觉投影。"""
from __future__ import annotations

from pathlib import Path

from core.paths import normalize_raw
from .post_models_cards import inspect_mmproj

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
