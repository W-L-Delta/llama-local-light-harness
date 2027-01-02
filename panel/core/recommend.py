"""一键推荐的纯计算：KV 字节、显存占用、层卸载、速度/质量估算。

不碰配置、不碰进程、不碰硬件探测——这些留在 ctl.py / ops.py 里，纯函数放这里方便单测。
"""
from __future__ import annotations

import re

KV_BYTES = {"f16": 2.0, "bf16": 2.0, "q8_0": 1.0625, "q5_1": 0.75, "q5_0": 0.6875,
            "q4_1": 0.625, "q4_0": 0.5625, "iq4_nl": 0.5625}
QUANT_BPP = (("q2", 0.36), ("q3", 0.45), ("q4", 0.58), ("q5", 0.72),
             ("q6", 0.85), ("q8", 1.10), ("f16", 2.0), ("bf16", 2.0))
# GGUF 头读不到层数时的共享默认值：KV 回退与 recommend_card 的 layers 必须用同一个数，
# 否则元数据缺失时一个按 32 层、一个按 99 层，估算口径漂移（2026-12-19 审计）。
DEFAULT_LAYERS = 32


def layer_count(meta: dict) -> int:
    """模型层数；元数据缺失时用与 KV 回退共享的 DEFAULT_LAYERS。"""
    return int((meta or {}).get("layers") or 0) or DEFAULT_LAYERS


def kv_cache_mb(meta: dict, ctx: int, ctk: str, ctv: str, ubatch_size: int = 512) -> float:
    """KV cache 显存：ctx × KV 层数 × KV 头 × 每头维度 × (K字节 + V字节)。

    几个容易估错的地方（用 llama.cpp 实测校准）：
    * 每头维度不一定是 embd/heads——Qwen3.5/3.6 的 attention.key_length 是 256，
      而 embd/heads 只有 128；有 key_length/value_length 时优先用它们；
    * 混合注意力模型（如 qwen35moe，full_attention_interval=4）只有每 N 层里的一层
      存 KV，其余是线性/SSM 层。按全层算会把 KV 放大好几倍；
    * Gemma4 的 sliding_window_pattern 是逐层 bool：本地层只缓存窗口，全注意力层才
      缓存完整 ctx，且两层可各有不同的 K/V 头维（如 512 / 256）。它的 head_count_kv
      还是逐层数组（全注意力层只有 1 个 KV 头，SWA 层 8 个），所以优先按
      meta["heads_kv_layers"] 逐层加总；
    * SWA 实际 cell 数是 n_swa + n_ubatch（如 window 1024 + ubatch 512 = 1536），
      不是只用 min(ctx, window)；ubatch_size 默认按 512 估算；
    * GPT-OSS（arch=gpt-oss，24 层 MoE 32 专家）没有逐层 pattern 元数据，llama.cpp
      b13847 实测是偶层 SWA / 奇层 full 各一半，SWA cell 按 n_swa+n_ubatch 向上
      对齐到 256：ctx=131072、ub=512、q8_0 时为 full 1632 + SWA 9.56 = 1641.56 MiB，
      旧口径按 24 层 full 会高估约 2 倍；
    * MLA（`attention.kv_lora_rank` > 0，如 DeepSeek2 系的 GLM-4.7-Flash）：llama.cpp
      只缓存压缩的 K latent（f16 每个 576 维 token 一份），V 不单独占 KV cache
      （实测 b13847 `K 26.44 MiB, V 0.00 MiB` @512 cells/47 层）。不能把
      `attention.value_length`（512）也乘进去，否则高估近 2 倍。
    """
    layers = int(meta.get("layers") or 0)
    heads = int(meta.get("heads") or 0)
    embd = int(meta.get("embd") or 0)
    hkv = int(meta.get("heads_kv") or heads)
    if not (layers and heads and embd):
        # 退回经验公式：0.45 MiB /（1024 ctx × 1 层）是 **f16 K+V** 的基线。
        # 元数据缺失时也必须随 K/V 量化缩放，否则 q8_0/q4_0 会被当成 f16 的 460 MiB，
        # 严重低估真实 KV（2026-12-19 审计）。同量化时等价于 `* KV_BYTES[ctk] / 2`；
        # 混合量化按 K/V 两种字节数的平均缩放 `(k_bytes + v_bytes) / 4`。
        # 层数沿用共享的 DEFAULT_LAYERS（与 recommend_card 一致，不能另算 99 层）。
        base_layers = max(1, layers or DEFAULT_LAYERS)
        k_bytes = KV_BYTES.get(str(ctk or "").strip().lower(), 1.0)
        v_bytes = KV_BYTES.get(str(ctv or "").strip().lower(), 1.0)
        return (ctx / 1024.0) * base_layers * 0.45 * ((k_bytes + v_bytes) / 4.0)
    k_dim = int(meta.get("key_len") or 0) or max(1, round(embd / heads))
    v_dim = int(meta.get("value_len") or 0) or k_dim
    k_bytes = KV_BYTES.get(ctk, 1.0)
    v_bytes = KV_BYTES.get(ctv, 1.0)
    if int(meta.get("kv_lora_rank") or 0) > 0:
        v_bytes = 0.0            # MLA：没有独立的 V cache（K 已含 kv_lora + rope）
    # Gemma4 等逐层 SWA：true = 本地窗口层，false = 全注意力层；本地层只缓存
    # min(ctx, sliding_window) 个 token，且 K/V 头维可以不同于全注意力层。
    pattern = meta.get("sliding_window_pattern")
    arch = str(meta.get("arch") or "").strip().lower()
    swa = int(meta.get("sliding_window") or 0)
    if arch in ("gpt-oss", "gptoss") and swa > 0 and not (
            isinstance(pattern, (list, tuple)) and pattern):
        # GPT-OSS 的元数据只有滑动窗口大小，没有逐层 pattern；实际 24 层里
        # 0/2/.../22 是 SWA，1/3/.../23 是 full attention（各 12 层），K/V dims
        # 都是 512。SWA cache 的 cell 数按 llama.cpp b13847 的 256 对齐：
        # n_swa+n_ubatch=640 -> 768 cells（实测 @ctx=131072, ub=512, q8_0）。
        n_local = max(0, layers // 2)
        n_full = max(0, layers - n_local)
        try:
            ubatch = max(0, int(ubatch_size or 0))
        except (TypeError, ValueError):
            ubatch = 0
        swa_cells = ((swa + ubatch + 255) // 256) * 256
        local_ctx = min(ctx, swa_cells)
        full_heads = n_full * hkv
        local_heads = n_local * hkv
        full_token = full_heads * (k_dim * k_bytes + v_dim * v_bytes)
        local_token = local_heads * (k_dim * k_bytes + v_dim * v_bytes)
        return (ctx * full_token + local_ctx * local_token) / (1024 * 1024)
    if isinstance(pattern, (list, tuple)) and pattern:
        local_ctx = ctx
        if swa > 0:
            try:
                ubatch = max(0, int(ubatch_size or 0))
            except (TypeError, ValueError):
                ubatch = 0
            local_ctx = min(ctx, swa + ubatch)
        k_swa = int(meta.get("key_len_swa") or 0) or k_dim
        v_swa = int(meta.get("value_len_swa") or 0) or v_dim
        n_full = sum(1 for p in pattern if not p)
        n_local = len(pattern) - n_full
        kv_heads = meta.get("heads_kv_layers")
        if isinstance(kv_heads, (list, tuple)) and len(kv_heads) == len(pattern):
            try:
                per_layer = [max(0, int(x or 0)) for x in kv_heads]
            except (TypeError, ValueError):
                per_layer = []
        else:
            per_layer = []
        if per_layer:
            full_heads = sum(h for h, local in zip(per_layer, pattern, strict=True) if not local)
            local_heads = sum(h for h, local in zip(per_layer, pattern, strict=True) if local)
        else:
            full_heads = n_full * hkv
            local_heads = n_local * hkv
        full_token = full_heads * (k_dim * k_bytes + v_dim * v_bytes)
        local_token = local_heads * (k_swa * k_bytes + v_swa * v_bytes)
        return (ctx * full_token + local_ctx * local_token) / (1024 * 1024)
    interval = int(meta.get("full_attn_interval") or 0)
    kv_layers = max(1, layers // interval) if interval > 1 else layers
    per_token = hkv * (k_dim * k_bytes + v_dim * v_bytes)
    return ctx * kv_layers * per_token / (1024 * 1024)


def compute_buffer_mb(ctx: int, meta: dict | None = None) -> float:
    """计算缓冲（batch/ubatch/graph）：ctx 越大留得越多，经验值。

    GPT-OSS 是混合 SWA 图，b13847 实测 ctx=131072/ub=512 只分配 428.85 MiB
    （CUDA0 compute buffer），旧通用公式给 1088 MiB 会多扣约 660 MiB、把
    推荐专家层数压到 16 层；这里按 320 + 1.5 MiB/1K ctx 估算（该点 512 MiB，
    比实测留约 83 MiB 余量），仅对 GPT-OSS 生效。
    """
    arch = str((meta or {}).get("arch") or "").strip().lower()
    if arch in ("gpt-oss", "gptoss"):
        return 320.0 + (ctx / 1024.0) * 1.5
    return 320.0 + (ctx / 1024.0) * 6.0


def gpu_share(ngl: int, layers: int, *, nmoe: int = 0, experts: int = 0) -> float:
    """权重/KV 落在 GPU 上的比例。

    - MoE 把专家放 CPU 时，只剩注意力/输出层按 nmoe 比例缩减
    - 普通模型按上卡层数比例
    """
    if experts and nmoe:
        return max(0.05, 1.0 - 0.9 * (nmoe / max(1, layers)))
    if ngl < layers:
        return max(0.02, ngl / layers)
    return 1.0


def moe_ram_budget(weights_mb: float, share: float, ram_total_gb: float | None,
                   *, ram_used_gb: float | None = None,
                   system_room_gb: float = 3.0, lora_mb: float = 0.0) -> dict:
    """内存侧估算：CPU 专家填 RAM，超过可用量就是 SSD 页缓存。

    可用量 = 总内存 − 当前已占用 − 预留量；预留量不复刻 Strata 的 10 GiB，
    由推荐询问页的操作者填写（默认 3 GiB）。这里只做预算展示/告警，不改变
    llama.cpp 的加载方式。
    """
    cpu = max(0.0, float(weights_mb or 0) * (1.0 - float(share or 0))) + max(0.0, float(lora_mb or 0))
    total_mb = max(0, int(float(ram_total_gb or 0) * 1024.0))
    used_mb = max(0, min(total_mb, int(float(ram_used_gb or 0) * 1024.0)))
    reserve_mb = int(float(system_room_gb or 0) * 1024.0)
    room_mb = max(0, total_mb - used_mb - reserve_mb)
    spill = max(0.0, cpu - room_mb)
    return {
        "experts_ram_mb": round(cpu, 1),
        "ram_total_mb": total_mb,
        "ram_used_mb": used_mb,
        "ram_reserve_mb": reserve_mb,
        "ram_room_mb": room_mb,
        "ram_spill_mb": round(spill, 1),
        "ram_fits": bool(spill <= 0),
    }


def need_mb(weights_mb: float, kv_total_mb: float, ngl: int, layers: int, *,
            nmoe: int = 0, experts: int = 0, buffer_mb: float = 0.0,
            mmproj_mb: float = 0.0, extra_gpu_mb: float = 0.0,
            draft_mb: float = 0.0, moe_cache_mib: float = 0.0,
            lora_mb: float = 0.0) -> float:
    """GPU 侧占用：权重（按上卡比例）+ 留在 GPU 的 KV + 计算缓冲 + 投影 + 额外常驻显存。

    KV **不能**跟着权重的 share 一起折（审计 P1-2）：`--n-cpu-moe` 只把专家权重
    挪到 CPU，注意力层仍全留在 GPU，KV 几乎应全额计入；旧实现复用权重的 share，
    nmoe=layers/2 时把 KV 砍掉 45%，一键推荐因此低估显存。
    普通模型部分上卡时，只有上卡的层把 KV 放显存，所以按 ngl/layers 折。

    `extra_gpu_mb` 是**不随 ngl 缩放**的常驻占用（W3-05：Engram 表放显存时整张都在）。
    `draft_mb` 是草稿头（MTP / DSpark / Eagle3）等独立常驻权重（W3-17：默认 `--spec-draft-ngl auto`
    跟主模型上卡，先按文件大小全额预留）。
    `moe_cache_mib` 是 `--moe-cache-mib` 在 GPU 上给 CPU 专家留的缓存（CEN-01）：
    它同样占显存、且不随 ngl/专家份额缩放，必须与 KV/缓冲并列计入，否则搜索
    或卡上已有 cache 时推荐峰值会少算这一块。
    """
    share = gpu_share(ngl, layers, nmoe=nmoe, experts=experts)
    kv_share = min(1.0, ngl / layers) if layers else 1.0
    return (weights_mb * share + kv_total_mb * kv_share + buffer_mb + mmproj_mb
            + extra_gpu_mb + draft_mb + max(0.0, float(moe_cache_mib or 0.0))
            + max(0.0, float(lora_mb or 0.0)))


def mtp_mb(info: dict, meta: dict | None = None, ctx: int | None = None) -> float:
    """草稿头（MTP / DSpark / Eagle3）要预留的显存（MiB）。

    `mtp = true` 且卡上配了独立草稿文件时按文件大小全额计；DSpark 同样走
    `mtp=true` + `mtp_size`，自动计入预算。llama.cpp 的
    `--spec-draft-ngl` 默认 `auto`（跟主模型上卡），所以一般保守按全部上卡算；
    但 GPT-OSS + Eagle3 经 b13847 实测：草稿模型只有 525.80 MiB 上 GPU
    （token embedding 约 1.1 GiB 留 CPU_Mapped），draft KV 在 ctx=131072 为
    256 MiB f16（随 ctx 线性），并且目标图的 CUDA0 compute buffer 从 428.85
    增到 797.52 MiB（+368.67）。按该实测值预留约 1151 MiB，避免把 1.72 GB
    草稿头整文件计入后把 n_cpu_moe 压到 23。没开草稿头、或使用模型内置
    MTP 头（没有独立文件，`mtp_size=0`）时为 0。
    """
    if not info or not info.get("mtp"):
        return 0.0
    try:
        raw = float(info.get("mtp_size") or 0)
    except (TypeError, ValueError):
        return 0.0
    raw_mb = max(0.0, raw) / (1024.0 * 1024.0)
    if not raw_mb:
        return 0.0
    draft_type = str(info.get("draft_type") or "").strip().lower()
    arch = str((meta or {}).get("arch") or "").strip().lower()
    if draft_type == "eagle3" and arch in ("gpt-oss", "gptoss") and ctx and int(ctx) > 0:
        # 固定 GPU 权重 525.8 + 目标计算缓冲增量 368.7 + ctx 线性 draft KV 256@131072
        return 525.80 + 368.67 + (int(ctx) / 131072.0) * 256.0
    return raw_mb


def pick_offload(weights_mb: float, kv_total_mb: float, layers: int, experts: int,
                 avail_mb: float, buffer_mb: float, mmproj_mb: float,
                 allow_offload: bool, extra_gpu_mb: float = 0.0,
                 draft_mb: float = 0.0, moe_cache_mib: float = 0.0,
                 lora_mb: float = 0.0) -> dict | None:
    """在给定预算下挑卸载方案，MoE 按 Strata 的思路先填满显存再放内存。

    顺序：
    1. 整模型装得下显存 → 全上卡（最快，专家不动）；
    2. 装不下且是 MoE 且允许溢出 → 从 1 层起找**最小** ``--n-cpu-moe N``：
       注意力层全留 GPU，尽量把专家层留在卡上，剩下的才放内存；
       Strata 的 fitOn 也是「experts fill VRAM first, then RAM, rest SSD」；
    3. 不允许溢出（「必须全上显存」）：**不再把专家放进内存**（``cpu_moe`` 也是溢出），
       也不为 MoE 特判整层 ngl；继续走下面普通模型的「从满层往下降」，返回的 ngl < layers
       会让推荐显示 red / fits=False，并明确提示必须全上显存放不下；
    4. 普通模型维持原来的「从满层往下降」。

    返回 {"ngl": int, "nmoe": int}；装不下返回 None（调用方决定缩 ctx 还是放弃）。
    """
    def fits(ngl: int, nmoe: int) -> bool:
        return need_mb(weights_mb, kv_total_mb, ngl, layers, nmoe=nmoe,
                       experts=experts, buffer_mb=buffer_mb, mmproj_mb=mmproj_mb,
                       extra_gpu_mb=extra_gpu_mb, draft_mb=draft_mb,
                       moe_cache_mib=moe_cache_mib, lora_mb=lora_mb) <= avail_mb

    # 1. 整模型装得下：全上卡，专家留在 GPU
    if fits(layers, 0):
        return {"ngl": layers, "nmoe": 0}

    # 2. MoE 装不下：显存优先，尽量多留专家层；剩余才去 RAM/SSD。
    #    allow_offload=False 时 `--cpu-moe` / `--n-cpu-moe` 同样是把权重放到内存，
    #    不能走这条“全上显存”的捷径（否则 ngl==layers 会被误判为 fits，审计 2026-12-19）。
    if experts and allow_offload:
        for nmoe_try in range(1, layers + 1):
            if fits(layers, nmoe_try):
                return {"ngl": layers, "nmoe": nmoe_try}

    # 3. 普通模型：从满层往下降。allow_offload=False 的 MoE 也走这里：
    #    返回 ngl<layers 的部分卸载方案，fits 会是 False 并带「必须全上显存」告警。
    for ngl_try in range(layers, -1, -1):
        if fits(ngl_try, 0):
            return {"ngl": ngl_try, "nmoe": 0}
    return None


# 显存带宽查表（GB/s）。按名字子串匹配，**长键在前**（"4090 laptop" 必须先于 "4090"）。
# 只收常见型号；查不到回退 300，并在 tps_src 里注明「默认值」。
# 旧实现只有 `320 if "5060" else 300`，RTX 4090（≈1008）会被估成 1/3（审计 P1-14）。
GPU_BW_GBS: tuple[tuple[str, float], ...] = (
    ("5090 laptop", 1043), ("5090", 1792),
    ("5080 laptop", 896), ("5080", 960),
    ("5070 ti laptop", 896), ("5070 ti", 896), ("5070 laptop", 672), ("5070", 672),
    ("5060 laptop", 320), ("5060 ti", 448), ("5060", 320), ("5050", 320),
    ("4090 laptop", 576), ("4090", 1008),
    ("4080 laptop", 432), ("4080", 736),
    ("4070 ti", 672), ("4070 laptop", 256), ("4070", 504),
    ("4060 laptop", 256), ("4060 ti", 288), ("4060", 272),
    ("3090", 936), ("3080 laptop", 448), ("3080", 760),
    ("3070 laptop", 448), ("3070", 448), ("3060 laptop", 336), ("3060", 360),
    ("2080 ti", 616), ("2080", 448), ("2070", 448), ("2060", 336),
    ("h100", 3350), ("a100", 1555), ("v100", 900), ("t4", 320),
    ("7900 xtx", 960), ("7900 xt", 800), ("7800 xt", 624), ("7700 xt", 432),
    ("6900 xt", 512), ("6800 xt", 512), ("6700 xt", 384),
    ("m3 max", 400), ("m3 pro", 150), ("m2 max", 400), ("m2 pro", 200),
    ("m1 max", 400), ("m1 pro", 200),
)


def gpu_bandwidth(gpu_name: str) -> tuple[float, str]:
    """返回 (GB/s, 来源)。来源进 `tps_src`，让操作者知道是查表还是默认值。"""
    name = str(gpu_name or "").strip().lower()
    for key, bw in GPU_BW_GBS:
        if key in name:
            return bw, "查表"
    return 300.0, "默认值"


def estimate_tps(weights_mb: float, gpu_name: str, ngl: int, layers: int,
                 nmoe: int, active_mb: float = 0.0,
                 ram_bw_gbs: float = 0.0) -> tuple[float, str]:
    """按显存/内存带宽粗估 tok/s；返回 (tps, 来源说明)。

    MoE 每个 token 只读「激活权重」，但**没上卡的那部分层（以及 nmoe 下 CPU 的专家）
    要从内存读**——以前只要给了 active_mb 就按全 GPU 带宽算，ngl=7/41、nmoe=0 的
    方案也能算出 170 tok/s（实测同一张卡只有 19–21）。现在按上卡份额拆成
    显存/内存两段串行相加。
    """
    bw, bw_src = gpu_bandwidth(gpu_name)
    if active_mb and active_mb > 0:
        if nmoe:
            # 专家下 CPU：GPU 只剩注意力/输出层，按 gpu_share 的同一口径折
            share = max(0.02, 1.0 - 0.9 * (nmoe / max(1, layers)))
            src = "按激活参数 + 显存/内存带宽粗估（专家下 CPU）"
        else:
            share = min(1.0, (ngl / layers) if layers else 0.0)
            src = "按激活参数 + 显存/内存带宽粗估"
            if share < 0.9:
                src += "（部分层上卡）"
        share = min(1.0, share)
        cpu_gb = active_mb / 1024 * (1.0 - share)
        gpu_gb = active_mb / 1024 * share
        ram = ram_bw_gbs if ram_bw_gbs > 0 else 40.0
        if cpu_gb > 0 and ram_bw_gbs <= 0:
            src += "，内存带宽按默认 40 GB/s"
        sec = cpu_gb / ram + gpu_gb / bw
        # 实测利用率（RTX 5060 Laptop + 44.8 GB/s 内存，2027-01-01 校正）：
        # 纯 GPU ≈0.55；专家下 CPU 的 MoE 约 0.62；整层部分上卡只剩约 0.47
        # （整层 CPU 还要算注意力等，比只算专家更吃 CPU；旧值 0.5 对前两者偏低、对后者偏高）。
        if cpu_gb <= 0:
            util = 0.55
        elif nmoe:
            util = 0.62
        else:
            util = 0.47
        src += f"（显存带宽 {bw:.0f} GB/s · {bw_src}）"
        return (round(util / max(1e-6, sec), 1), src)
    # 部分上卡不该一刀切 0.5：按实际上卡比例打折；>=90% 视为全上卡
    share = min(1.0, ngl / layers) if layers else 0.0
    if share >= 0.9:
        share = 1.0
    eff = 0.85 * max(0.15, share)
    tps = round(bw / max(0.1, weights_mb / 1024) * eff, 1)
    src = "按带宽粗估"
    if nmoe:
        tps = round(tps * 0.55, 1)
        src += "（含专家下 CPU）"
    src += f"（显存带宽 {bw:.0f} GB/s · {bw_src}）"
    return tps, src


_ACTIVE_RE = re.compile(r"[Aa](\d+(?:\.\d+)?)[Bb](?![a-zA-Z0-9])")


def active_params_b(text: str) -> float:
    """从名字里解析「激活参数量」：Qwen4-35B-A3B → 3.0。

    有些量化版 GGUF 不写 expert_used_count，但社区命名里 A3B 就是激活 3B，
    比「读不到就按全量权重算」靠谱得多。
    """
    m = _ACTIVE_RE.search(str(text or ""))
    return float(m.group(1)) if m else 0.0


def quant_bpp(quant: str) -> float:
    qtext = str(quant or "").lower()
    for pref, v in QUANT_BPP:
        if pref in qtext:
            return v
    return 0.58


def params_b(weights_mb: float, quant: str) -> float:
    """按权重体积与量化 bpp 反推参数量（十亿）。"""
    if not weights_mb:
        return 0.0
    return (weights_mb * 1024 * 1024) / (quant_bpp(quant) * 1e9)


# 名字里没有 A?B 的 MoE：除激活+共享专家外，注意力/嵌入/dense 层每 token 也要读。
# 实测 GLM-4.7-Flash（30B.A3B/deepseek2，64 专家、4 激活 + 1 共享）旧口径只按 4/64
# 折出 ~1.08 GB，预估速度比实测高约 2 倍；补共享专家与约 4% 非专家权重后 ≈2.0 GB。
_MOE_NON_EXPERT_WEIGHT_SHARE = 0.04


def active_weights_mb(weights_mb: float, experts: int, experts_used: int,
                      label: str, quant: str, *, shared_experts: int = 0) -> float:
    """每 token 实际要读的权重（MB）。

    两个来源取大的：`总权重 × (激活+共享)专家比例 + 非专家权重` 与「名字里的 A3B × 量化 bpp」。
    只看激活专家比例会漏掉共享专家/注意力那部分——Qwen4 35B-A3B 的 8/256 只折出 ~1.0 GB，
    而 A3B 实际约 3B 参数（~1.7 GB）；GLM-4.7-Flash 名字不含 A?B，靠 `expert_shared_count`
    与实测校准的 4% 非专家占比把激活权重从 1.08 GB 补到约 2.0 GB。
    """
    if not (experts and experts_used):
        return 0.0
    active_experts = min(int(experts), int(experts_used) + max(0, int(shared_experts or 0)))
    ratio = weights_mb * active_experts / experts
    ab = active_params_b(label)
    named = (ab * 1e9 * quant_bpp(quant) / (1024 * 1024)) if ab else 0.0
    if named:
        # 名字里的 A3B/A4B 已包含注意力、共享专家等非专家权重，不能再加 4%
        return max(ratio, named)
    return ratio + weights_mb * _MOE_NON_EXPERT_WEIGHT_SHARE


def quality_tier(params_billions: float) -> str:
    if params_billions >= 30:
        return "高"
    if params_billions >= 10:
        return "中高"
    if params_billions >= 4:
        return "中"
    if params_billions > 0:
        return "低"
    return "未知"
