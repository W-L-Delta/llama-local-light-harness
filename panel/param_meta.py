# -*- coding: utf-8 -*-
"""参数生效方式：restart（写进 llama-server 命令行）/ request（随每次请求）/ display（纯显示）。

为什么单独一份：控制台原来把这些参数混在一个「模型参数」板块里，用户分不清
改完要不要重启。生效方式是**数据**，不是排版——前端按这个字段分栏，
测试按它做守卫，以后加参数不会又混回去。

注意：采样参数（temp/top_p/...）看着像请求级，其实是启动参数
（start-llama.sh 把它们映射成 --temp / --top-p ...），这里必须标 restart。
"""
from __future__ import annotations

RESTART = "restart"
REQUEST = "request"
DISPLAY = "display"

PARAM_APPLIES = {
    # ---- 启动参数：写进命令行，改完要「应用并重启」 ----
    "n_gpu_layers": RESTART,
    "ctx_size": RESTART,
    "threads": RESTART,
    "threads_batch": RESTART,   # -tb：留空 = 跟随 --threads（llama.cpp 默认）
    "batch_size": RESTART,      # -b：留空 = llama.cpp 默认 2048
    "ubatch_size": RESTART,     # -ub：留空 = llama.cpp 默认 512；必须 <= batch
    "cont_batching": RESTART,   # 默认开；关掉才发 --no-cont-batching
    "no_kv_offload": RESTART,   # KV 留在内存
    "no_op_offload": RESTART,   # 输出层不上卡
    "mlock": RESTART,
    "no_mmap": RESTART,
    "cpu_moe": RESTART,
    "n_cpu_moe": RESTART,
    "engram_mode": RESTART,     # ssd | ram | vram；空 = 不生成 Engram 参数
    "engram_path": RESTART,     # 外置表（--ple）；空 = 用模型 split 里的内置表
    "parallel": RESTART,
    "cache_type_k": RESTART,
    "cache_type_v": RESTART,
    "flash_attn": RESTART,
    "mmproj": RESTART,          # 视觉投影（以及那张卡的 vision 开关）
    "mtp": RESTART,
    "mtp_model": RESTART,
    "draft_threads": RESTART,       # W7-06：-td 草稿线程；空 = 跟随
    "draft_threads_batch": RESTART, # W7-06：-tbd 草稿批处理；空 = 跟随草稿线程
    "draft_n_max": RESTART,         # W7-06：--spec-draft-n-max；默认 2
    "draft_n_min": RESTART,         # W7-06：--spec-draft-n-min；空 = 不传
    "extra_args": RESTART,
    "temp": RESTART,
    "top_p": RESTART,
    "top_k": RESTART,
    "min_p": RESTART,
    "presence_penalty": RESTART,
    "frequency_penalty": RESTART,
    "repeat_penalty": RESTART,
    "repeat_last_n": RESTART,
    "dry_multiplier": RESTART,
    "seed": RESTART,
    "typical_p": RESTART,
    "n_predict": RESTART,
    "xtc_probability": RESTART,
    "xtc_threshold": RESTART,
    "mirostat": RESTART,
    "mirostat_tau": RESTART,
    "mirostat_eta": RESTART,
    "dry_base": RESTART,
    "dry_allowed_length": RESTART,
    "dry_penalty_last_n": RESTART,

    # ---- 请求参数：前端每次请求带上 / 下次请求生效 ----
    "max_tokens": REQUEST,
    "tools_level": REQUEST,
    "web": REQUEST,
    # ---- 纯显示 ----
    "label": DISPLAY,
    "avatar": DISPLAY,
    "theme": DISPLAY,
    "background": DISPLAY,
}

# 前端分栏时用的分组顺序与标题（中文源文，英文词条在 ui 的 i18n 里）
GROUPS = (
    (RESTART, "启动参数（改完要重启）"),
    (REQUEST, "请求参数（保存即生效）"),
    (DISPLAY, "外观（即时生效）"),
)


def applies_of(key: str) -> str:
    return PARAM_APPLIES.get(str(key), RESTART)


def group_of(key: str) -> str:
    return applies_of(key)
