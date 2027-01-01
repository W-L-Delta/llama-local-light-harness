# -*- coding: utf-8 -*-
"""`extra_args` 与模型卡字段的冲突检测（额外启动参数优先）。

启动器把 `extra_args` 拼在最后，llama.cpp 对同名参数取最后一次；Engram/MoE 这类
由卡片生成的参数在检测到手写同名 flag 时干脆跳过生成——两条路径都是「额外启动参数
优先」。这里只负责在保存前把「卡片会传、extra_args 也传了且值不同」的参数列出来，
让确认；不改变任何传参逻辑。
"""
from __future__ import annotations

from core.drafthead import default_draft_n_max, normalize_draft_type

# 别名 → (规范 flag, 标签, 是否带值)
_ALIASES: dict[str, tuple[str, str, bool]] = {
    "--ctx-size": ("--ctx-size", "上下文", True), "-c": ("--ctx-size", "上下文", True),
    "--n-gpu-layers": ("--n-gpu-layers", "上卡层数", True), "-ngl": ("--n-gpu-layers", "上卡层数", True),
    "--threads": ("--threads", "线程", True), "-t": ("--threads", "线程", True),
    "--threads-batch": ("--threads-batch", "批处理线程", True), "-tb": ("--threads-batch", "批处理线程", True),
    "--batch-size": ("--batch-size", "批大小", True), "-b": ("--batch-size", "批大小", True),
    "--ubatch-size": ("--ubatch-size", "微批大小", True), "-ub": ("--ubatch-size", "微批大小", True),
    "--parallel": ("--parallel", "并发槽", True), "-np": ("--parallel", "并发槽", True),
    "--model": ("--model", "模型文件", True), "-m": ("--model", "模型文件", True),
    "--flash-attn": ("-fa", "Flash Attn", True), "-fa": ("-fa", "Flash Attn", True),
    "--cache-type-k": ("--cache-type-k", "K 缓存类型", True), "-ctk": ("--cache-type-k", "K 缓存类型", True),
    "--cache-type-v": ("--cache-type-v", "V 缓存类型", True), "-ctv": ("--cache-type-v", "V 缓存类型", True),
    "--no-cont-batching": ("--no-cont-batching", "连续批处理", False),
    "--reasoning-budget": ("--reasoning-budget", "思考预算", True),    "--spec-type": ("--spec-type", "草稿头", True),
    "--spec-draft-model": ("--spec-draft-model", "草稿头", True),
    "--spec-draft-n-max": ("--spec-draft-n-max", "草稿头", True),
    "--spec-draft-n-min": ("--spec-draft-n-min", "草稿头", True),
    "--threads-draft": ("--threads-draft", "草稿头", True),
    "-td": ("--threads-draft", "草稿头", True),
    "--spec-draft-threads": ("--threads-draft", "草稿头", True),
    "--threads-batch-draft": ("--threads-batch-draft", "草稿头", True),
    "-tbd": ("--threads-batch-draft", "草稿头", True),
    "--spec-draft-threads-batch": ("--threads-batch-draft", "草稿头", True),
    "--no-kv-offload": ("--no-kv-offload", "KV 不进显存", False),
    "--no-op-offload": ("--no-op-offload", "输出层不上卡", False),
    "--mlock": ("--mlock", "锁定内存", False),
    "--mmap": ("--mmap", "mmap", False),
    "--no-mmap": ("--mmap", "mmap", False),
    "--cpu-moe": ("--moe", "MoE 卸载", False),
    "--n-cpu-moe": ("--moe", "MoE 卸载", True),
    "--moe-cache-mib": ("--moe-cache-mib", "MoE 缓存", True),
    "--moe-cache-cpu-share": ("--moe-cache-cpu-share", "MoE 缓存 CPU 份额", True),
    "--load-mode": ("--load-mode", "Engram 加载模式", True),
    "--lazy-mode": ("--lazy-mode", "Engram 懒加载", True),
    "-ot": ("-ot", "Engram 张量位置", True),
    "--override-tensor": ("-ot", "Engram 张量位置", True),
    "--ple": ("--ple", "外置 Engram 表", True),
}

# 采样参数：卡段键 → flag（标签统一「采样 <键>」）
SAMPLING_FLAGS: dict[str, str] = {
    "temp": "--temp", "top_p": "--top-p", "top_k": "--top-k", "min_p": "--min-p",
    "presence_penalty": "--presence-penalty", "frequency_penalty": "--frequency-penalty",
    "repeat_penalty": "--repeat-penalty", "repeat_last_n": "--repeat-last-n",
    "dry_multiplier": "--dry-multiplier", "seed": "--seed", "typical_p": "--typical",
    "n_predict": "--n-predict", "xtc_probability": "--xtc-probability",
    "xtc_threshold": "--xtc-threshold", "mirostat": "--mirostat",
    "mirostat_tau": "--mirostat-tau", "mirostat_eta": "--mirostat-eta",
    "dry_base": "--dry-base", "dry_allowed_length": "--dry-allowed-length",
    "dry_penalty_last_n": "--dry-penalty-last-n",
}


def parse_extra(text: str) -> dict[str, str | None]:
    """把 extra_args 拆成 {规范 flag: 值}；未知参数忽略，同名以最后一次为准。"""
    tokens = str(text or "").split()
    out: dict[str, str | None] = {}
    i = 0
    while i < len(tokens):
        raw = tokens[i]
        alias = raw.lower()
        value: str | None = None
        if "=" in raw and raw.startswith("-"):
            raw, value = raw.split("=", 1)
            alias = raw.lower()
        info = _ALIASES.get(alias)
        if info is None:
            for key, flag in SAMPLING_FLAGS.items():
                if alias == flag:
                    info = (flag, "采样 " + key, True)
                    break
        if info is None:
            i += 1
            continue
        canon, _label, takes_value = info
        if takes_value and value is None:
            if i + 1 < len(tokens):
                value = tokens[i + 1]
                i += 1
            else:
                i += 1
                continue
        # 成对的开关给语义值，避免 --mmap / --no-mmap 被当成同一个 None
        if canon == "--mmap":
            value = "off" if alias == "--no-mmap" else "on"
        elif canon == "--no-cont-batching":
            value = "off"
        elif canon == "--moe" and alias == "--cpu-moe":
            value = "all"
        out[canon] = value
        i += 1
    return out


def _same(a: str | None, b: str | None) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return str(a).strip().casefold() == str(b).strip().casefold()


def card_flags(effective: dict) -> dict[str, tuple[str | None, str]]:
    """模型卡实际会传给 llama-server 的 flag（只收会参与冲突检测的那些）。"""
    flags: dict[str, tuple[str | None, str]] = {
        "--ctx-size": (str(effective.get("ctx") or ""), "上下文"),
        "--n-gpu-layers": (str(effective.get("ngl") or ""), "上卡层数"),
        "--threads": (str(effective.get("threads") or ""), "线程"),
        "--parallel": (str(effective.get("parallel") or ""), "并发槽"),
        "-fa": ("on" if effective.get("fa") else "off", "Flash Attn"),
        "--cache-type-k": (str(effective.get("ctk") or ""), "K 缓存类型"),
        "--cache-type-v": (str(effective.get("ctv") or ""), "V 缓存类型"),
    }
    if effective.get("model"):
        flags["--model"] = (str(effective["model"]), "模型文件")
    if str(effective.get("threads_batch") or ""):
        flags["--threads-batch"] = (str(effective["threads_batch"]), "批处理线程")
    if str(effective.get("batch_size") or ""):
        flags["--batch-size"] = (str(effective["batch_size"]), "批大小")
    if str(effective.get("ubatch_size") or ""):
        flags["--ubatch-size"] = (str(effective["ubatch_size"]), "微批大小")
    if effective.get("cont_batching") is False:
        flags["--no-cont-batching"] = ("off", "连续批处理")
    if int(effective.get("thinking_budget") or 0) > 0:
        flags["--reasoning-budget"] = (str(effective["thinking_budget"]), "思考预算")
    for key, value in (effective.get("sampling") or {}).items():
        flag = SAMPLING_FLAGS.get(key)
        if flag and str(value).strip() != "":
            flags[flag] = (str(value), "采样 " + key)
    if effective.get("mtp"):
        # 草稿头（MTP / DSpark / Eagle3）：同一个开关 + 共享草稿文件，--spec-type 按类型区分。
        draft_type = normalize_draft_type(effective.get("draft_type"))
        spec_type = {"dspark": "draft-dspark", "eagle3": "draft-eagle3"}.get(
            draft_type, "draft-mtp")
        flags["--spec-type"] = (spec_type, "草稿头")
        if str(effective.get("mtp_model") or ""):
            flags["--spec-draft-model"] = (str(effective["mtp_model"]), "草稿头")
        # DSpark 默认跟草稿头 block size（读不到 7）；MTP 2；Eagle3 3（llama.cpp 默认）。
        draft_n_max = str(effective.get("draft_n_max") or "").strip()
        if not draft_n_max:
            draft_n_max = default_draft_n_max(draft_type,
                                               effective.get("draft_block_size") or 0)
        flags["--spec-draft-n-max"] = (draft_n_max, "草稿头")
        if str(effective.get("draft_n_min") or ""):
            flags["--spec-draft-n-min"] = (str(effective["draft_n_min"]), "草稿头")
        if str(effective.get("draft_threads") or ""):
            flags["--threads-draft"] = (str(effective["draft_threads"]), "草稿头")
        if str(effective.get("draft_threads_batch") or ""):
            flags["--threads-batch-draft"] = (str(effective["draft_threads_batch"]), "草稿头")
    for key, flag, label, on_value in (
        ("no_kv_offload", "--no-kv-offload", "KV 不进显存", None),
        ("no_op_offload", "--no-op-offload", "输出层不上卡", None),
        ("mlock", "--mlock", "锁定内存", None),
        ("no_mmap", "--mmap", "mmap", "off"),
    ):
        if effective.get(key):
            flags[flag] = (on_value, label)
    n_cpu_moe = int(effective.get("n_cpu_moe") or 0)
    if n_cpu_moe > 0:
        flags["--moe"] = (str(n_cpu_moe), "MoE 卸载")
    elif effective.get("cpu_moe"):
        flags["--moe"] = ("all", "MoE 卸载")
    # CEN-01：MoE 专家 GPU 缓存（卡段一等字段）
    moe_cache_mib = int(effective.get("moe_cache_mib") or 0)
    if moe_cache_mib > 0:
        flags["--moe-cache-mib"] = (str(moe_cache_mib), "MoE 缓存")
    moe_cache_share = str(effective.get("moe_cache_cpu_share") or "").strip()
    if moe_cache_share:
        flags["--moe-cache-cpu-share"] = (moe_cache_share, "MoE 缓存 CPU 份额")
    mode = str(effective.get("engram_mode") or "")
    if mode in ("ssd", "ram"):
        flags["--load-mode"] = ("mmap", "Engram 加载模式")
        flags["--lazy-mode"] = ("on" if mode == "ssd" else "off", "Engram 懒加载")
        flags["-ot"] = ("per_layer_token_embd=CPU", "Engram 张量位置")
    elif mode == "vram":
        # W3-10 真机：vram 必须同时关 lazy，否则 -ot CUDA0 仍留在 CPU_Mapped
        flags["--lazy-mode"] = ("off", "Engram 懒加载")
        flags["-ot"] = ("per_layer_token_embd=CUDA0", "Engram 张量位置")
    # B-07：空 mode = 不启用外置表；此时启动器不发 --ple，冲突检测也不能把它列出来
    if mode in ("ssd", "ram", "vram") and str(effective.get("engram_path") or ""):
        flags["--ple"] = (str(effective["engram_path"]), "外置 Engram 表")
    return flags


def conflicts(effective: dict, extra_text: str) -> list[dict]:
    """返回 [{flag, label, card, extra}]：卡片会传、extra 也传且值不同。

    值相同（例如两边都写 `-fa on`）不算冲突，避免无意义的弹窗。
    """
    card = card_flags(effective)
    extra = parse_extra(extra_text)
    out: list[dict] = []
    for flag, (card_value, label) in card.items():
        if flag not in extra:
            continue
        extra_value = extra[flag]
        if _same(card_value, extra_value):
            continue
        out.append({
            "flag": flag,
            "label": label,
            "card": "" if card_value is None else str(card_value),
            "extra": "" if extra_value is None else str(extra_value),
        })
    return out


def apply_guard(effective: dict, extra_text: str, force: bool) -> dict | None:
    """有冲突且还没确认时，返回给前端的 409 响应体；可以继续则返回 None。

    `ops._apply` 和 `tuning.apply_recommend` 共用同一口径：确认后带 force 重发。
    """
    rows = conflicts(effective, extra_text)
    if not rows or force:
        return None
    return {
        "error": "额外启动参数与模型卡设置的参数冲突，将按额外启动参数传参",
        "conflicts": rows,
        "need_confirm": True,
    }
