# -*- coding: utf-8 -*-
"""模型卡构建与设置（从 modelcards 拆出）：槽位、卡字段、按卡策略、配置段删除。

`build_models` 把配置 + sidecar + GGUF 元数据拼成 /api/state 的 `models.*`；内部按
职责拆成若干 `_*_fields` 私有 helper（身份、视觉投影、MTP、按卡策略、Engram、采样
参数），`build_models` 只按原顺序装配字段，字段名/取值/回落优先级保持逐字不变。

门面（modelcards）里的 gguf_meta / all_roles / build_models / thinking_fields /
model_section / available_roles / card_available 允许在运行期被替换（测试用
`mock.patch("modelcards.X")` 打补丁），所以这些名字统一经 `_facade()` 动态取用；
不要在模块顶部提前绑定，否则补丁不生效。
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import config
from config import (CONF, CONF_LOCK, HEADER_RE, KV_RE, cfg_get,
                    resolve_path, write_conf_bytes)
from trust import trust_policy

from core.engram import engram_info, external_table_info, validate_external
from modelnames import (base_family_of, family_of, image_size, mmproj_dim_ok, mmproj_matches,
                        quant_of, strip_quant, split_files, split_of)
from modelsidecar import load_avatars, load_names, load_prompts, load_vision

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
    # 显示名不再写死（以前 base 固定叫 "Qwen3.5 9B"，操作者换模型后名字还不变）；
    # 实际名字由 build_models 从配置的文件名推导，自定义名走 sidecar 的 display_name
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
    "panel", "pool", "shell", "llama",
}


def _facade():
    """门面模块（延迟 import：门面倒着 import 本模块，模块级反向 import 会成环）。"""
    import modelcards
    return modelcards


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
    """全部模型槽位：内置三个 + 配置里额外的 [model] 键（自建的模型卡）。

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
        # 只有手工改过（含空格/大写）才当作显示名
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
    facade = _facade()
    data = models if models is not None else facade.build_models(values)
    return [role for role, info in data.items() if facade.card_available(info)]


def first_available_role(values: dict, models: dict | None = None) -> str:
    """第一张有模型的卡；一张都没有时返回空串。"""
    roles = _facade().available_roles(values, models)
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
    rel = cfg_get(values, _facade().model_section(role), "mmproj", "")
    if not rel and role == "base":
        rel = cfg_get(values, "model", "mmproj", "")
    return str(rel or "").strip()


def as_int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def thinking_fields(values: dict, section: str, path) -> dict:
    """思考模式能力 + 这张卡当前档位（W2-03 / W2-04 的字段层）。

    能力来自 chat template（`gguf_meta` 已缓存）；卡上没写 `thinking` 时按 auto，
    即「不传 kwarg，让模型自己判断」。
    """
    cap = {"thinking_kwarg": "", "thinking_levels": [], "thinking_auto": False,
           "thinking_both": False, "thinking_off_kwarg": ""}
    if path:
        try:
            meta = _facade().gguf_meta(str(path)) or {}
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


_THINKING_LEVELS = ("off", "low", "medium", "high", "xhigh")


def _props_thinking_capability(tpl: str, caps: dict) -> dict:
    """`/props` 的模板 + caps → 能力；模板解析不到时用新 llama.cpp 的 caps 兜底。"""
    from core.gguf import thinking_capability

    cap = thinking_capability(tpl) if tpl else {
        "thinking_kwarg": "", "thinking_levels": [], "thinking_auto": False,
        "thinking_both": False, "thinking_off_kwarg": ""}
    if cap.get("thinking_levels") or not caps.get("supports_reasoning_effort"):
        return cap
    rejected = {str(x).strip().lower() for x in (caps.get("reasoning_effort_rejected") or [])}
    levels = []
    for raw in caps.get("reasoning_effort_levels") or []:
        lv = str(raw).strip().lower()
        # off 只能走布尔变量（纯 effort 模板发 off 会 500），caps 兜底时先不提供
        if lv in _THINKING_LEVELS and lv != "off" and lv not in rejected and lv not in levels:
            levels.append(lv)
    if not levels:
        return cap
    return {"thinking_kwarg": "reasoning_effort", "thinking_levels": levels,
            "thinking_auto": True, "thinking_both": False, "thinking_off_kwarg": ""}


def _card_matches_props(card: dict, props_path: str, alias: str) -> bool:
    """只有运行中的服务就是这张卡对应的模型时才补能力，别把别的模型模板套过来。"""
    path = str(card.get("path") or "")
    if props_path and path:
        try:
            return Path(props_path).resolve() == Path(path).resolve()
        except OSError:
            return props_path == path
    return bool(alias and str(card.get("alias") or "") == alias)


def _fill_thinking_from_props(values: dict, models: dict) -> None:
    """GGUF 读不到思考开关时，用运行中 llama-server 的 /props 再补一次。

    新版 llama.cpp（/props 带 chat_template + chat_template_caps）能读到模型自己没提供、
    但服务实际使用的模板。只在卡片能力为空、且路径/别名对得上时覆盖；已有能力不覆盖。
    """
    pending = [c for c in models.values()
               if c and c.get("exists") and c.get("path") and not c.get("thinking_levels")]
    if not pending:
        return
    try:
        # 从子模块直接取函数：`from core import llama_props` 依赖 core.llama_props 已被导入，
        # 单独跑 test_module_references 时会因导入顺序误报（守卫按 hasattr(core, ...) 查）。
        from core.llama_props import props as llama_props_props
        from core.panelproc import server_port

        data = llama_props_props(server_port(values))
    except Exception:  # noqa: BLE001  读不到服务端不影响出卡
        return
    if not isinstance(data, dict) or not data:
        return
    cap = _props_thinking_capability(str(data.get("chat_template") or ""),
                                     data.get("chat_template_caps") or {})
    levels = list(cap.get("thinking_levels") or [])
    if not levels:
        return
    props_path = str(data.get("model_path") or "")
    alias = str(data.get("model_alias") or "")
    for card in pending:
        if not _card_matches_props(card, props_path, alias):
            continue
        mode = str(card.get("thinking") or "auto").strip().lower()
        if mode != "auto" and mode not in levels:
            mode = "auto"
        card.update({
            "thinking": mode,
            "thinking_ok": True,
            "thinking_kwarg": str(cap.get("thinking_kwarg") or ""),
            "thinking_levels": levels,
            "thinking_auto": bool(cap.get("thinking_auto")),
            "thinking_both": bool(cap.get("thinking_both")),
            "thinking_off_kwarg": str(cap.get("thinking_off_kwarg") or ""),
        })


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
    """MTP 投机解码（Qwen4 等）：草稿文件可选；配了但不存在就当作关闭。"""
    mtp_rel = str(cfg_get(values, section, "mtp_model", "") or "").strip()
    mtp_path = resolve_path(mtp_rel) if mtp_rel else None
    mtp_ok = bool(mtp_path and mtp_path.exists())
    mtp_wanted = cfg_get(values, section, "mtp", "").strip().lower() in ("true", "1", "yes", "on")
    mtp_on = mtp_wanted
    if mtp_rel and not mtp_ok:
        mtp_on = False
    return {
        # MTP：开关 + 草稿文件；mtp_size 给前端算显存提示（一键推荐已计入）
        "mtp": bool(mtp_on),
        "mtp_wanted": bool(mtp_wanted),
        "mtp_model": mtp_rel,
        "mtp_ok": mtp_ok,
        "mtp_size": image_size(mtp_path) if mtp_ok else 0,
        # W7-06：按卡的草稿线程 / spec-draft token 参数（空 = 跟随/默认）
        "draft_threads": str(cfg_get(values, section, "draft_threads", "") or "").strip(),
        "draft_threads_batch": str(cfg_get(values, section, "draft_threads_batch", "") or "").strip(),
        "draft_n_max": str(cfg_get(values, section, "draft_n_max", "2") or "2").strip(),
        "draft_n_min": str(cfg_get(values, section, "draft_n_min", "") or "").strip(),
    }


def _policy_fields(values: dict, role: str, section: str, vision_ok: bool) -> dict:
    """按卡策略：视觉/联网/工具上限/线程/卸载/FA/信任（卡段没写就回落全局）。"""
    # ---- 按卡策略（卡段没写就回落全局，老配置行为不变）----
    vflag = cfg_get(values, section, "vision", "").strip().lower()
    vision_on = (vflag in ("true", "1", "yes", "on") if vflag
                 else cfg_get(values, "vision", "enabled", "false").strip().lower() == "true")
    wflag = cfg_get(values, section, "web", "").strip().lower()
    web_on = (wflag in ("true", "1", "yes", "on") if wflag
              else cfg_get(values, "web", "enabled", "false").strip().lower() == "true")
    tlevel = cfg_get(values, section, "tools_level", "").strip().lower()
    if tlevel not in TOOL_LEVELS:
        # 卡上没写上限时，用「默认工具权限」兜底（本机上限 [tools] ceiling 已删除）。
        tlevel = cfg_get(values, "tools", "level", "off").strip().lower()
    if tlevel not in TOOL_LEVELS:
        tlevel = "off"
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

    内置表已经算进 size，主干权重要减掉；外置表不在模型文件里，不参与这个减法。

    B-07：`engram_mode` 为空/非法 = **禁用外置 Engram**。此时 `engram_path` 被忽略
    （启动器不发 `--ple`、预算不计表），`engram_path_cfg` 仍保留配置原值供表单回显；
    内置表不受影响（它随主模型分片加载，mode 只决定预算怎么拆）。
    """
    # Qwen4 把表放在 split 2/2，所以 `size`（整组总量）里含表。
    # 检测只能读 tensor 段（part2 没有 arch）；gguf 层按 mtime 缓存，冷启动每张卡约 0.2s。
    engram = engram_info(str(path)) if (path and path.exists()) else {}
    embedded_present = bool(engram.get("present"))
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
    engram_conflict = embedded_present and external_active
    if embedded_present or not external_active:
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
    fields = {
        # Engram（W3-02）：present/embedded/path/size/quant/split/mode/ok。
        # `engram_size` 是 tensor 数据字节数（不是文件大小）；`engram_mode` 留给
        # W3-06/07 生成启动参数，这里只原样下发（非法值归一成空，不猜默认）。
        "engram_present": engram_present,
        "engram_embedded": engram_embedded,
        # 外置表是否**生效**（mode 非空才算）；配置原值见 engram_path_cfg
        "engram_external": external_active,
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
        # W3-08：卡详情四分量（主干 / Engram / MTP / 投影）与合计。
        # `size` 仍是主模型文件组总量（含内置表），`bundle_size` 才把附件算进来。
        bundle_size = (weights_size + int(engram.get("engram_size") or 0)
                       + int(mtp.get("mtp_size") or 0)
                       + int(vision.get("mmproj_size") or 0))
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
            **_param_fields(values, role, section, rel, info, gpu_defaults),
            **facade.thinking_fields(values, section, path),
            **vision,
            **mtp,
            **engram,
            **policy,
        }
    _fill_thinking_from_props(values, models)
    return models


def card_settings(values: dict, role: str) -> dict:
    """这张卡的「策略类」设置：视觉 / 联网 / 工具上限 / 并发 / FA。

    统一从 build_models 取（卡段没写就回落全局），避免两处各算一套。
    """
    info = _facade().build_models(values).get(role) or {}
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
