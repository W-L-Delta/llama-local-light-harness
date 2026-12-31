# -*- coding: utf-8 -*-
"""模型扫描（从 modelcards 拆出）：磁盘 GGUF 遍历、归属判定与扫描上限。

只回答「磁盘上有什么」：遍历 `models/` 与配置引用到的目录，列出 gguf/投影/分片/
Engram 附件，并标出每个文件属于哪张已配置的卡。卡本身的字段由 modelcards_build
（字段实现见 modelcards_fields）构建，本模块只通过门面调用它——归属判定和模型卡上的
mmproj 因此永远同源。

门面（modelcards）里的 ROOT / build_models / all_roles / MAX_SCAN_FILES 允许在运行期
被替换（测试用 `mock.patch("modelcards.X")` 打补丁），所以这些名字统一经 `_facade()`
动态取用；不要在模块顶部提前绑定，否则补丁对 scan_models 不生效。
"""
from __future__ import annotations

from pathlib import Path

from config import resolve_path
from core.drafthead import is_dspark_filename, is_eagle3_filename
from core.engram import engram_info
from modelnames import (base_family_of, family_of, image_size, quant_of,
                        split_files, split_of, strip_split)

MAX_SCAN_DEPTH = 3        # `?dir=` 最多下钻 3 层
MAX_SCAN_FILES = 5000     # 单次扫描最多收集 5000 个 gguf


def _facade():
    """门面模块（延迟 import：门面倒着 import 本模块，模块级反向 import 会成环）。"""
    import modelcards
    return modelcards


def _walk_gguf(root: Path, max_depth: int = MAX_SCAN_DEPTH):
    """按深度上限遍历 *.gguf（替代无界的 rglob）。

    `?dir=C:\\` 这类调用以前会让 handler 线程枚举全盘；这里超过 max_depth 的
    子目录不再下钻（审计 P2-6）。目录读不了就跳过，不让单个坏目录打断整次扫描。
    """
    stack = [(Path(root), 0)]
    while stack:
        current, depth = stack.pop()
        try:
            entries = list(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir():
                    if depth < max_depth:
                        stack.append((entry, depth + 1))
                elif entry.suffix.lower() == ".gguf":
                    yield entry
            except OSError:
                continue


def _configured_roles(models_info: dict) -> dict:
    """已配置的绝对路径 → 角色（投影路径记成 `<role>:mmproj`），用于扫描页标记归属。"""
    configured = {}
    for role, info in models_info.items():
        if info.get("path"):
            try:
                configured[str(Path(info["path"]).resolve()).lower()] = role
            except OSError:
                pass
        mm_rel = str(info.get("mmproj") or "")
        if mm_rel:
            try:
                key = str(resolve_path(mm_rel).resolve()).lower()
                # 同一份投影被多张卡引用时保留第一张（base 优先），不来回覆盖
                configured.setdefault(key, role + ":mmproj")
            except Exception:  # noqa: BLE001
                pass
    return configured


def _scan_dirs(models_dir: Path, extra_dirs, models_info: dict) -> list:
    """要扫描的目录：ROOT/models、调用方额外指定的目录、配置里引用到的模型/投影目录。

    Linux 上模型常常放在 Windows 盘的挂载点里，不在 ROOT 下，所以要跟着配置走。
    """
    scan_dirs = []
    if models_dir.is_dir():
        scan_dirs.append(models_dir)
    # 调用方额外指定的目录（新建卡手填绝对路径时，先扫模型所在目录找投影）
    for extra in list(extra_dirs or []):
        try:
            p = Path(str(extra))
            if p.is_absolute() and p.is_dir() and p not in scan_dirs:
                scan_dirs.append(p)
        except OSError:
            continue
    for _role, _info in models_info.items():
        dirs_for_role = []
        _path = str(_info.get("path") or "")
        if _path:
            dirs_for_role.append(Path(_path).parent)
        mm_rel = str(_info.get("mmproj") or "")
        if mm_rel:
            # 视觉投影可能放在另一个目录（Linux 上模型常跨挂载点），也要扫到
            try:
                dirs_for_role.append(resolve_path(mm_rel).parent)
            except Exception:  # noqa: BLE001
                pass
        for parent in dirs_for_role:
            try:
                if parent.is_dir() and parent not in scan_dirs:
                    scan_dirs.append(parent)
            except OSError:
                continue
    return scan_dirs


def _gguf_entry(item: Path, configured: dict, roles: dict, root: Path) -> dict:
    """单个 gguf 文件在扫描结果里的条目（尺寸/分片/投影/草稿头/Engram/归属）。"""
    try:
        rel = str(item.relative_to(root)).replace("\\", "/")
    except ValueError:
        rel = str(item)
    low = item.name.lower()
    is_mm = ("mmproj" in low) or ("projector" in low) or (".mmproj." in low)
    # 草稿头附件：旧 MTP 规则（名字含 mtp）、DSpark（dspark）或 Eagle3（eagle3）。
    # `mtp` 字段沿用旧语义 = 「草稿头附件」；`dspark` / `eagle3` 单独标记类型。
    is_dspark = (not is_mm) and is_dspark_filename(item.name)
    is_eagle3 = (not is_mm) and is_eagle3_filename(item.name)
    is_mtp = (not is_mm) and (("mtp" in low) or is_dspark or is_eagle3)
    configured_as = configured.get(str(item.resolve()).lower(), "")
    sp = split_of(item.name)
    size = image_size(item)
    if sp and sp[0] == 1:
        size = sum(image_size(p) for p in split_files(item))
    # Engram 附件（W3-03）：只检测「非首片」和名字像表（engram-*）的文件。
    # 首片/单文件模型不读 tensor 段——每文件 0.1–0.2s，扫描页会被拖慢；
    # 单文件模型即使内嵌表，它本身就是模型（卡上仍会按 W3-02 扣 weights_size）。
    engram_name = "engram" in low
    engram = {}
    if engram_name or (sp and sp[0] > 1):
        engram = engram_info(str(item))
    is_engram = engram_name or bool(engram.get("present"))
    engram_of = ""
    if is_engram and sp and sp[0] > 1:
        # 分片表指回同一组的首片（主模型卡），扫描页据此把附件归到模型名下
        primary = item.with_name("%s-00001-of-%05d.gguf" % (strip_split(item.name), sp[1]))
        try:
            engram_of = str(primary.relative_to(root)).replace("\\", "/")
        except (OSError, ValueError):
            engram_of = str(primary)
    return {
        "name": item.name,
        "rel": rel,
        # 绝对路径：W3-13 前端用它判断附件是否和主模型同目录（避免只拿 rel 比不出来）
        "abs": str(item),
        "size": size,
        "mmproj": is_mm,
        "mtp": is_mtp,
        "dspark": is_dspark,
        "eagle3": is_eagle3,
        # Engram 是附件，不是模型：前端按 engram=true 隐藏（W3-03）
        "engram": bool(is_engram),
        "engram_confirmed": bool(engram.get("present")),
        "engram_size": int(engram.get("size") or 0),
        "engram_quant": str(engram.get("quant") or ""),
        "engram_of": engram_of,
        # 分片：llama.cpp 只认第一片（其余按命名自动加载），前端据此只展示第一片
        "split_no": sp[0] if sp else 0,
        "split_total": sp[1] if sp else 0,
        "split_primary": (not sp) or sp[0] == 1,
        "quant": quant_of(item.name),
        "family": family_of(item.name),
        "base_family": base_family_of(item.name),
        "configured_as": configured_as,
        "role_label": (roles.get(configured_as.split(":")[0], {}) or {}).get("label", ""),
    }


def scan_models(values: dict, extra_dirs=None) -> dict:
    """扫描 models/ 目录（含子目录），列出所有 gguf 及它们是否已配置。

    归属判定只走 build_models/effective_mmproj 这一套逻辑，
    保证扫描页显示的「已配置 → 哪张卡」和模型卡上的 mmproj 完全一致。
    """
    facade = _facade()
    models_dir = facade.ROOT / "models"
    models_info = facade.build_models(values)
    roles = facade.all_roles(values)
    configured = _configured_roles(models_info)
    scan_dirs = _scan_dirs(models_dir, extra_dirs, models_info)
    max_files = facade.MAX_SCAN_FILES

    files = []
    seen_paths = set()
    truncated = False
    for scan_dir in scan_dirs:
        if truncated:
            break
        for item in sorted(_walk_gguf(scan_dir), key=lambda x: str(x).lower()):
            if len(files) >= max_files:
                # `?dir=C:\\` 这种请求会让 handler 线程枚举全盘（审计 P2-6）：
                # 深度 + 命中数都设上限，超了明确标记，而不是悄悄卡住。
                truncated = True
                break
            _key = str(item.resolve()).lower()
            if _key in seen_paths:
                continue
            seen_paths.add(_key)
            files.append(_gguf_entry(item, configured, roles, facade.ROOT))
    return {
        "root": str(models_dir),
        "files": files,
        "truncated": truncated,
        "slots": [{"role": r, "label": i["label"]} for r, i in roles.items()],
    }
