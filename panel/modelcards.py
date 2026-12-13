"""模型卡（从 models.py 拆出）：槽位定义、GGUF 扫描、按卡参数、配置段删除。

依赖 modelnames（命名/文件信息）与 modelsidecar（sidecar 读写）；不碰 HTTP。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import config
from config import (CONF, CONF_LOCK, HEADER_RE, KV_RE, ROOT, cfg_get,
                    resolve_path, write_conf_bytes)
from trust import trust_policy

from core.gguf import gguf_meta
from core.engram import engram_info, external_table_info, validate_external
from modelnames import (base_family_of, family_of, image_size, mmproj_dim_ok, mmproj_matches,
                        quant_of, strip_quant, strip_split, split_of, split_files)
# DATA_DIR 定义在 modelsidecar（文件路径常量在那里生成），这里导入保持 modelcards.DATA_DIR 可导出
from modelsidecar import (DATA_DIR, load_avatars, load_names, load_prompts,  # noqa: F401
                          load_vision)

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


ROLES = [
    # 显示名不再写死（以前 base 固定叫 "Qwen3.5 9B"，用户换模型后名字还不变）；
    # 实际名字由 build_models 从配置的文件名推导，用户自定义名走 sidecar 的 display_name
    ("base", "", "-Base"),
]
ROLE_FILE_KEY = {
    "base": "model",
}
ROLE_ALIAS_KEY = {
    "base": "alias",
}
ROLE_KEY_RE = re.compile(r"^[a-z0-9_]{2,32}$")
# 这些是全局段名，不能被自建卡占用（否则新建/删除会写坏或整段删掉全局配置）
RESERVED_SECTIONS = {
    "server", "models", "model", "gpu", "vision", "sampling", "chat",
    "web", "tools", "extra", "global", "mmproj",
    # 全局段：漏掉它们就能建一张同名卡，删卡时整段被 drop_sections 删掉
    # （"panel" 会清掉访问口令，"pool" 清常驻池，"shell" 清白名单）
    "panel", "pool", "shell",
}


def conf_delete(section_keys: dict, drop_sections=()) -> None:
    """删掉配置里的若干键 / 整段。"""
    with CONF_LOCK:
        _conf_delete_locked(section_keys, drop_sections)


def _conf_delete_locked(section_keys: dict, drop_sections=()) -> None:
    raw = CONF.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"
    drops = {str(x).strip().lower() for x in (drop_sections or ())}
    targets = {str(k).strip().lower(): {str(x).strip().lower() for x in v}
               for k, v in (section_keys or {}).items()}
    out, cur = [], "global"
    for line in text.splitlines():
        h = HEADER_RE.match(line)
        if h:
            cur = h.group(1).strip().lower()
            if cur in drops:
                continue          # 整段删除：段头也一起删掉，别留空段
            out.append(line)
            continue
        if cur in drops:
            continue
        m = KV_RE.match(line)
        if m and cur in targets and m.group(2).strip().lower() in targets[cur]:
            continue
        out.append(line)
    body = newline.join(out)
    if not body.endswith(newline):
        body += newline
    write_conf_bytes((b"\xef\xbb\xbf" if bom else b"") + body.encode("utf-8"))


def all_roles(values: dict) -> dict:
    """全部模型槽位：内置三个 + 配置里额外的 [model] 键（用户自建的模型卡）。

    返回 {role: {label, switch, file_key, alias_key, builtin}}
    """
    roles = {}
    for r, label, sw in ROLES:
        if not label:
            # 内置槽位的显示名从配置里的文件名推导；没配就留空（前端显示「空卡槽」）
            _rel = cfg_get(values, "model", ROLE_FILE_KEY.get(r, ""), "")
            if _rel:
                _stem = Path(str(_rel).replace("\\", "/").split("/")[-1]).stem
                label = strip_quant(_stem) or _stem
        roles[r] = {"label": label, "switch": sw, "file_key": ROLE_FILE_KEY[r],
                    "alias_key": ROLE_ALIAS_KEY[r], "builtin": True}
    model_sec = values.get("model") or {}
    # [model] 段里既有 base 的 model=...，也有 qwen36/deepseek/自建卡的条目，
    # 所以要把「内置键名」和「内置值名」都排除，否则会多出一个叫 model 的假槽位
    builtin_keys = set(ROLE_FILE_KEY) | set(ROLE_FILE_KEY.values())
    for key, rel in model_sec.items():
        k = str(key).strip().lower()
        if not rel or k in builtin_keys or k in RESERVED_SECTIONS or k in roles:
            continue
        if not ROLE_KEY_RE.match(k):
            continue
        alias = cfg_get(values, "server", "alias_" + k, "") or ""
        stem = Path(str(rel).replace("\\", "/").split("/")[-1]).stem
        nice = strip_quant(stem) or k
        # alias 通常是模型 id（全小写带横线），不是给人看的名字；
        # 只有用户手动改过（含空格/大写）才当作显示名
        label = alias if (alias and ((" " in alias) or alias != alias.lower())) else nice
        roles[k] = {"label": label, "switch": k, "file_key": k,
                    "alias_key": "alias_" + k, "builtin": False}
    return roles


def card_available(info: dict | None) -> bool:
    """这张卡有没有可用的模型文件。

    空槽（`empty`）和「配了但文件不在磁盘上」（`exists is False`）都算不可用：
    base 被清空后就是一个纯占位槽，选卡/回退/聊天下拉都必须跳过它（2026-12-13）。
    注意 `exists` 缺省（老测试的假卡信息只有 path）当作「有模型」，否则单测里的
    简化 dict 全都会被判成空槽。
    """
    return (bool(info) and not info.get("empty")
            and info.get("exists", True) is not False)


def available_roles(values: dict, models: dict | None = None) -> list[str]:
    """按配置顺序列出「有模型文件」的卡；空 base 不会出现在里面。"""
    data = models if models is not None else build_models(values)
    return [role for role, info in data.items() if card_available(info)]


def first_available_role(values: dict, models: dict | None = None) -> str:
    """第一张有模型的卡；一张都没有时返回空串。"""
    roles = available_roles(values, models)
    return roles[0] if roles else ""


def model_section(role: str) -> str:
    """模型卡参数所在的配置段（唯一实现见 config.model_section）。"""
    return config.model_section(role)


def effective_mmproj(values: dict, role: str) -> str:
    """这张卡实际使用的视觉投影（--mmproj）。

    规则只有一个，扫描页/模型卡/启动脚本都用它：
    * 先看这张卡自己的段（base 是 [gpu]，自建卡是 [<role>]）；
    * base 再兼容旧版单模型配置的 [model] mmproj（老配置升级过来还在用）；
    * 自建卡不回落 [model] mmproj，否则所有卡都会认领 base 的那一份投影。
    """
    rel = cfg_get(values, model_section(role), "mmproj", "")
    if not rel and role == "base":
        rel = cfg_get(values, "model", "mmproj", "")
    return str(rel or "").strip()


def as_int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


MAX_SCAN_DEPTH = 3        # `?dir=` 最多下钻 3 层
MAX_SCAN_FILES = 5000     # 单次扫描最多收集 5000 个 gguf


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


def scan_models(values: dict, extra_dirs=None) -> dict:
    """扫描 models/ 目录（含子目录），列出所有 gguf 及它们是否已配置。

    归属判定只走 build_models/effective_mmproj 这一套逻辑，
    保证扫描页显示的「已配置 → 哪张卡」和模型卡上的 mmproj 完全一致。
    """
    models_dir = ROOT / "models"
    models_info = build_models(values)
    roles = all_roles(values)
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
    # 除了 ROOT/models，还要扫「配置里引用的模型所在目录」
    # Linux 上模型常常放在 Windows 盘的挂载点里，不在 ROOT 下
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

    files = []
    seen_paths = set()
    truncated = False
    for scan_dir in scan_dirs:
        if truncated:
            break
        for item in sorted(_walk_gguf(scan_dir), key=lambda x: str(x).lower()):
            if len(files) >= MAX_SCAN_FILES:
                # `?dir=C:\` 这种请求会让 handler 线程枚举全盘（审计 P2-6）：
                # 深度 + 命中数都设上限，超了明确标记，而不是悄悄卡住。
                truncated = True
                break
            _key = str(item.resolve()).lower()
            if _key in seen_paths:
                continue
            seen_paths.add(_key)
            try:
                rel = str(item.relative_to(ROOT)).replace("\\", "/")
            except ValueError:
                rel = str(item)
            low = item.name.lower()
            is_mm = ("mmproj" in low) or ("projector" in low) or (".mmproj." in low)
            is_mtp = (not is_mm) and ("mtp" in low)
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
                    engram_of = str(primary.relative_to(ROOT)).replace("\\", "/")
                except (OSError, ValueError):
                    engram_of = str(primary)
            files.append({
                "name": item.name,
                "rel": rel,
                "size": size,
                "mmproj": is_mm,
                "mtp": is_mtp,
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
            })
    return {
        "root": str(models_dir),
        "files": files,
        "truncated": truncated,
        "slots": [{"role": r, "label": i["label"]} for r, i in roles.items()],
    }


def thinking_fields(values: dict, section: str, path) -> dict:
    """思考模式能力 + 这张卡当前档位（W2-03 / W2-04 的字段层）。

    能力来自 chat template（`gguf_meta` 已缓存）；卡上没写 `thinking` 时按 auto，
    即「不传 kwarg，让模型自己判断」。
    """
    cap = {"thinking_kwarg": "", "thinking_levels": [], "thinking_auto": False,
           "thinking_both": False, "thinking_off_kwarg": ""}
    if path:
        try:
            meta = gguf_meta(str(path)) or {}
            cap = {key: meta.get(key, cap[key]) for key in cap}
        except Exception:  # noqa: BLE001  读不到头就当不支持，不影响出卡
            pass
    levels = list(cap.get("thinking_levels") or [])
    mode = str(cfg_get(values, section, "thinking", "auto") or "auto").strip().lower()
    # 切到不支持该档位的模型时自动回退 auto，而不是把一个无效档位传给模板（W2-04）
    if mode != "auto" and mode not in levels:
        mode = "auto"
    return {
        "thinking": mode,
        "thinking_ok": bool(levels),
        "thinking_kwarg": cap.get("thinking_kwarg") or "",
        "thinking_levels": levels,
        "thinking_auto": bool(cap.get("thinking_auto")),
        # 模板同时支持两种变量：读侧已只用 effort，标记出来便于 UI/排障（W2-06）
        "thinking_both": bool(cap.get("thinking_both")),
        # 能用来关思考的布尔变量；空表示这套模板无法强制关闭（UI 不提供「关闭」）
        "thinking_off_kwarg": cap.get("thinking_off_kwarg") or "",
    }


def _offload_bool(values: dict, section: str, key: str) -> bool:
    """卡段布尔项（W7-07）：卡段没写/留空时回落 `[server]`，再默认 false。"""
    raw = str(cfg_get(values, section, key, "") or "").strip().lower()
    if not raw:
        raw = str(cfg_get(values, "server", key, "false") or "false").strip().lower()
    return raw in ("true", "1", "yes", "on")


def build_models(values: dict) -> dict:
    gpu_defaults = {
        "ngl": as_int(cfg_get(values, "gpu", "n_gpu_layers", "99"), 99),
        "ctx": as_int(cfg_get(values, "gpu", "ctx_size", "8192"), 8192),
        "ctk": cfg_get(values, "gpu", "cache_type_k", "q8_0"),
        "ctv": cfg_get(values, "gpu", "cache_type_v", "q8_0"),
    }
    prompts = load_prompts()
    names = load_names()
    vision_wanted = load_vision()
    avatars = load_avatars()

    # 视觉投影（mmproj）只对支持多模态的模型有意义，且必须真的存在投影文件

    models = {}
    for role, _info in all_roles(values).items():
        label = _info["label"]
        section = model_section(role)
        rel = cfg_get(values, "model", _info["file_key"], "")
        path = resolve_path(rel) if rel else None
        if not label and rel:
            # 从实际配置的文件名推名字；没配模型就留空，前端会显示「空卡槽」
            _stem = Path(str(rel).replace("\\", "/").split("/")[-1]).stem
            label = strip_quant(_stem) or _stem
        low = rel.lower()
        # 注意顺序：DeepSeek-R1 的权重是 Qwen3 蒸馏，文件名里同时含 qwen，必须先判 deepseek
        family = family_of(rel)
        mmproj_rel = effective_mmproj(values, role)
        mmproj_path = resolve_path(mmproj_rel) if mmproj_rel else None
        mmproj_ok = bool(mmproj_path and mmproj_path.exists())
        # 不再按「家族」一刀切：只要该槽位配了 mmproj 且文件存在，就允许开启。
        # （用户可能给非 Qwen 模型强行配投影；能不能真的看图由模型本身决定，
        #   这里只负责不挡路，并在提示里说明风险）
        # 读模型/投影的 GGUF 元数据：projection_dim 必须等于 embedding_length。
        # 只在真配了投影时才读（没配投影的卡不需要，避免每次 state 都扫一遍大模型头）
        model_meta, mm_meta, dim_ok = {}, {}, None
        if mmproj_ok:
            model_meta = gguf_meta(str(path)) if path else {}
            mm_meta = gguf_meta(str(mmproj_path))
            dim_ok = mmproj_dim_ok(model_meta, mm_meta)
        if not mmproj_rel:
            vision_ok, vision_reason = False, "没有与模型匹配的投影文件（新建卡时会自动配对）"
        elif not mmproj_ok:
            vision_ok, vision_reason = False, "投影文件不存在：" + mmproj_rel
        elif not mmproj_matches(rel, mmproj_rel):
            # 交叉配置一律禁用：投影的隐层维度对不上，启动必失败
            vision_ok, vision_reason = False, ("投影与模型名不匹配，已禁用："
                                               + os.path.basename(mmproj_rel))
        elif dim_ok is False:
            # 名字可能对得上（尤其通用投影），但维度是硬约束：配错启动必失败
            vision_ok, vision_reason = False, (
                "投影维度与模型不匹配（%d ≠ %d），已禁用：%s"
                % (int(mm_meta.get("proj_dim") or 0), int(model_meta.get("embd") or 0),
                   os.path.basename(mmproj_rel)))
        else:
            vision_ok = True
            vision_reason = ("视觉可用（" + os.path.basename(mmproj_rel)
                             + ("，维度匹配）" if dim_ok else "）"))
        # MTP 投机解码（Qwen4 等）：草稿文件可选；配了但不存在就当作关闭
        mtp_rel = str(cfg_get(values, section, "mtp_model", "") or "").strip()
        mtp_path = resolve_path(mtp_rel) if mtp_rel else None
        mtp_ok = bool(mtp_path and mtp_path.exists())
        mtp_on = cfg_get(values, section, "mtp", "").strip().lower() in ("true", "1", "yes", "on")
        if mtp_rel and not mtp_ok:
            mtp_on = False
        # ---- 按卡策略（卡段没写就回落全局，老配置行为不变）----
        vflag = cfg_get(values, section, "vision", "").strip().lower()
        vision_on = (vflag in ("true", "1", "yes", "on") if vflag
                     else cfg_get(values, "vision", "enabled", "false").strip().lower() == "true")
        wflag = cfg_get(values, section, "web", "").strip().lower()
        web_on = (wflag in ("true", "1", "yes", "on") if wflag
                  else cfg_get(values, "web", "enabled", "false").strip().lower() == "true")
        tlevel = cfg_get(values, section, "tools_level", "").strip().lower()
        if tlevel not in TOOL_LEVELS:
            # 卡上没写上限时，用「本机允许的上限」而不是「默认权限」：
            # 默认权限（level=read）只决定新会话从哪一档起步，不该把菜单夹死
            tlevel = cfg_get(values, "tools", "ceiling", "full").strip().lower()
        if tlevel not in TOOL_LEVELS:
            tlevel = "full"
        # 卸载 / 内存（W7-07）：卡段优先、回落 [server]；--cpu-moe 与 --n-cpu-moe 二选一
        n_cpu_moe = max(0, min(256, as_int(
            cfg_get(values, section, "n_cpu_moe",
                    cfg_get(values, "server", "n_cpu_moe", "0")), 0)))
        offload_flags = {key: _offload_bool(values, section, key) for key in
                         ("no_kv_offload", "no_op_offload", "mlock", "no_mmap", "cpu_moe")}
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
        # 分片 GGUF：模型卡尺寸按整组求和（只看第一片会把 33GB 的模型报成 22GB，
        # 一键推荐/显存估算会因此过于乐观）
        size = image_size(path) if (path and path.exists()) else 0
        sp = split_of(rel) if rel else None
        if sp and sp[0] == 1 and path:
            size = sum(image_size(p) for p in split_files(path))
        # Engram（W3-02/W3-04）：Qwen4 把表放在 split 2/2，所以 `size`（整组总量）里含表。
        # 检测只能读 tensor 段（part2 没有 arch）；gguf 层按 mtime 缓存，冷启动每张卡约 0.2s。
        engram = engram_info(str(path)) if (path and path.exists()) else {}
        embedded_present = bool(engram.get("present"))
        engram_rel = str(cfg_get(values, section, "engram_path", "") or "").strip()
        engram_abs = resolve_path(engram_rel) if engram_rel else None
        ext = external_table_info(str(engram_abs)) if engram_abs else {}
        # 外置表校验错误（保存时会被拒；手改 conf 时读侧也要能看见原因）
        engram_error = validate_external(str(path or ""), str(engram_abs or "")) if engram_rel else ""
        engram_conflict = embedded_present and bool(engram_rel)
        if embedded_present or not engram_rel:
            # 内置表优先；A+B 同时存在时以内置为准，冲突由 engram_error 标出（保存路径拒绝）
            engram_present = embedded_present
            engram_size = int(engram.get("size") or 0)
            engram_quant = str(engram.get("quant") or "")
            engram_path = str(engram.get("path") or "")
            engram_ok = bool(engram.get("ok"))
            engram_embedded = embedded_present
        else:
            engram_present = bool(ext.get("present"))
            engram_size = int(ext.get("size") or 0)
            engram_quant = str(ext.get("quant") or "")
            engram_path = str(engram_abs)
            engram_ok = bool(ext.get("ok"))
            engram_embedded = False
        # 内置表已经算进 size，主干权重要减掉；外置表不在模型文件里，不参与这个减法
        weights_size = size - engram_size if (engram_present and engram_embedded) else size
        if weights_size < 0:
            weights_size = 0
        engram_mode = str(cfg_get(values, section, "engram_mode", "") or "").strip().lower()
        if engram_mode not in ("ssd", "ram", "vram"):
            engram_mode = ""
        models[role] = {
            "role": role,
            "builtin": bool(_info.get("builtin", True)),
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
            # 量化格式（来自文件名，和扫描页/信任判定用同一个 quant_of 口径）：
            # tuning 按它反推参数量、算质量档和激活权重；缺了就只能按 Q4 的 0.58 bpp
            # 硬估，Q5/Q8/F16 的卡参数量/速度都会失真（审计 P2-22）。
            "quant": quant_of(Path(str(rel).replace("\\", "/")).name) if rel else "",
            "alias": cfg_get(values, "server", _info["alias_key"], "") or role,
            "section": section,
            "ngl": as_int(cfg_get(values, section, "n_gpu_layers", gpu_defaults["ngl"]), gpu_defaults["ngl"]),
            "ctx": as_int(cfg_get(values, section, "ctx_size", gpu_defaults["ctx"]), gpu_defaults["ctx"]),
            "ctk": cfg_get(values, section, "cache_type_k", gpu_defaults["ctk"]),
            "ctv": cfg_get(values, section, "cache_type_v", gpu_defaults["ctv"]),
            "sampling": {k: cfg_get(values, section, k, cfg_get(values, "sampling", k, "")) for k in SAMPLING_KEYS},
            "max_tokens": as_int(cfg_get(values, section, "max_tokens", "4096"), 4096),
            # 思考长度上限（W2-11）：0 = 不限（启动时映射 --reasoning-budget -1）
            "think_max_tok": max(0, min(65536,
                                        as_int(cfg_get(values, section, "think_max_tok", "0"), 0))),
            **thinking_fields(values, section, path),
            "vision_ok": vision_ok,
            "vision_reason": vision_reason,
            "mmproj": mmproj_rel,
            # MTP：开关 + 草稿文件；mtp_size 给前端算显存提示（一键推荐未计入）
            "mtp": bool(mtp_on),
            "mtp_wanted": bool(cfg_get(values, section, "mtp", "").strip().lower()
                               in ("true", "1", "yes", "on")),
            "mtp_model": mtp_rel,
            "mtp_ok": mtp_ok,
            "mtp_size": image_size(mtp_path) if mtp_ok else 0,
            # Engram（W3-02）：present/embedded/path/size/quant/split/mode/ok。
            # `engram_size` 是 tensor 数据字节数（不是文件大小）；`engram_mode` 留给
            # W3-06/07 生成启动参数，这里只原样下发（非法值归一成空，不猜默认）。
            "engram_present": engram_present,
            "engram_embedded": engram_embedded,
            "engram_external": bool(engram_rel),
            "engram_conflict": engram_conflict,
            "engram_error": engram_error,
            "engram_path": engram_path,
            # 配置里原样写的路径（外置表输入框回显用；engram_path 是解析后的实际文件）
            "engram_path_cfg": engram_rel,
            "engram_size": engram_size,
            "engram_quant": engram_quant,
            "engram_split": int(engram.get("split_no") or 0) if engram_embedded else 0,
            "engram_mode": engram_mode,
            "engram_ok": engram_ok,
            # 按卡策略：视觉/联网/工具上限/并发/FA（回落全局）
            "vision": bool(vision_on and vision_ok),
            "web": bool(web_on),
            "tools_level": tlevel,
            "threads": thr_card,
            "parallel": par_card,
            # 卸载 / 内存（W7-07）：下发 effective 值给控制台回显；启动器直接读 conf
            "no_kv_offload": offload_flags["no_kv_offload"],
            "no_op_offload": offload_flags["no_op_offload"],
            "mlock": offload_flags["mlock"],
            "no_mmap": offload_flags["no_mmap"],
            "cpu_moe": offload_flags["cpu_moe"],
            "n_cpu_moe": n_cpu_moe,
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
        }
    return models


def card_settings(values: dict, role: str) -> dict:
    """这张卡的「策略类」设置：视觉 / 联网 / 工具上限 / 并发 / FA。

    统一从 build_models 取（卡段没写就回落全局），避免两处各算一套。
    """
    info = build_models(values).get(role) or {}
    return {
        "role": role,
        "section": info.get("section") or ("gpu" if role == "base" else role),
        "vision": bool(info.get("vision")),
        "vision_ok": bool(info.get("vision_ok")),
        "vision_reason": info.get("vision_reason") or "",
        "web": bool(info.get("web")),
        "tools_level": info.get("tools_level") or "off",
        "parallel": int(info.get("parallel") or 1),
        "flash_attn": bool(info.get("flash_attn")),
        "extra_args": info.get("extra_args") or "",
    }
