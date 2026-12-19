// i18n-advice.js —— 控制台英文词表（动作/提示长句 + 调参建议类）
// 纯数据：只把词条挂到 window.UI_I18N_ADVICE，由 ui/i18n.js 注册。
window.UI_I18N_ADVICE = {
  // ---------------- 动作 / 提示 ----------------
  "模型已切换/参数已生效": "Model switched / parameters applied",
  "服务已重启": "Service restarted",
  "服务已停止": "Service stopped",
  "常驻实例参数已生效": "Resident instance settings applied",
  "常驻实例已重启": "Resident instances restarted",
  "已恢复单实例 8080": "Restored single instance on 8080",
  "操作完成": "Done",
  "完成：{text}": "Done: {text}",
  "启动失败，请查看下方日志": "Start failed; check the logs below",
  "启动失败": "Start failed",
  "常驻实例 :{port}{state}": "Resident instance :{port}{state}",
  "（运行中，重启后生效）": " (running; takes effect after restart)",
  "（未运行，会启动它）": " (not running; it will be started)",
  "不在常驻集合（只写配置，不重启任何服务）": "Not in the residency set (config only, no service restart)",
  "将写入配置：\n模型 {model} · ngl {ngl} · ctx {ctx}\n\n常驻模式：{where}\n8080 单实例不受影响。继续？": "Will write config:\nmodel {model} · ngl {ngl} · ctx {ctx}\n\nResidency mode: {where}\nThe 8080 single instance is unaffected. Continue?",
  "将写入配置并重启服务：\n模型 {model} · ngl {ngl} · ctx {ctx}\n\n当前服务会短暂中断。继续？": "Will write config and restart the service:\nmodel {model} · ngl {ngl} · ctx {ctx}\n\nThe current service will briefly go down. Continue?",
  "正在写入配置…": "Writing config…",
  "启动 llama-server…": "Starting llama-server…",
  "重启全部常驻实例（{n} 个）？\n\n会逐个停掉再启动，可能要一两分钟；8080 单实例不参与。继续？": "Restart all {n} resident instances?\n\nEach one is stopped and started in turn; this can take a minute or two. The 8080 single instance is not involved. Continue?",
  "停止全部常驻实例（最多 {n} 个）？\n\n常驻集合保留，之后可以再启动；保活任务（每 3 分钟）会把它们重新拉起。": "Stop all resident instances (up to {n})?\n\nThe residency set is kept and they can be started again; the keep-alive task (every 3 minutes) will bring them back up.",
  "停止 llama-server？\n保活任务（每 3 分钟）会把它重新拉起。": "Stop llama-server?\nThe keep-alive task (every 3 minutes) will bring it back up.",
  "停止失败：{out}": "Stop failed: {out}",
  "正在加载 {role}…": "Loading {role}…",
  "正在停止 {role}…": "Stopping {role}…",
  "开启「多模型常驻」可能跑不动": "Enabling multi-model residency may not fit",
  "· 显存：需要约 {need} GB，可用约 {have} GB": "· VRAM: needs about {need} GB, about {have} GB available",
  "· 内存：需要约 {need} GB，本机共 {have} GB": "· RAM: needs about {need} GB, {have} GB total on this machine",
  "不够时后加载的模型会直接失败（不影响已经跑起来的），": "If it doesn't fit, models loaded later will fail outright (already-running ones are unaffected),",
  "也可能把系统拖慢。建议先取消用不到的勾选，或调低上下文 / GPU 层数。": "and the system may slow down. Uncheck what you don't need, or lower context / GPU layers.",
  "开启失败：{msg}": "Failed to enable: {msg}",
  "关闭失败：{msg}": "Failed to disable: {msg}",
  "已复制模型 ID：{id}": "Copied model ID: {id}",
  "切换失败": "Toggle failed",
  "切换失败：{msg}": "Toggle failed: {msg}",
  "保活已开启：服务挂掉会自动拉起": "Keep-alive enabled: the service restarts automatically if it dies",
  "保活已关闭：服务停止后不再自动拉起": "Keep-alive disabled: a stopped service won't be restarted automatically",
  "（隐私模式已隐藏）": "(hidden in privacy mode)",
  "无法连接面板后端：{msg}": "Cannot reach the panel backend: {msg}",

  // ---------------- 调参建议（对话测速 / 调参参考提示语） ----------------
  "对话程序的默认上限": "Default cap for the chat app.",

  // ---------------- 调参参考条目（tips 长句） ----------------
  "未检测到": "Not detected",
  "读取本机参考失败：{msg}": "Failed to load local reference: {msg}",
  "未选择模型。": "No model selected.",
  "未检测到可用 NVIDIA 显卡；以下建议只适用于 CPU 推理。":
    "No NVIDIA GPU detected; the advice below applies only to CPU inference.",
  "-ngl 已是全部 {layers} 层上 GPU；再往上加没有收益，往下调通常省不了多少显存、却会明显掉速度。":
    "-ngl already puts all {layers} layers on the GPU; raising it gains nothing, while lowering it usually saves little VRAM and costs noticeable speed.",
  "-ngl 当前只 {ngl}/{layers} 层上 GPU；显存有余量时优先提高它，接近上限时再考虑降低（速度会掉）。":
    "-ngl currently has only {ngl}/{layers} layers on the GPU; raise it while VRAM is available, and only lower it near the limit (speed will drop).",
  "模型层数未知；先按当前值和实测显存调整。":
    "Model layer count is unknown; start from the current values and measured VRAM.",
  "显存已用 {used}/{total} MiB（{pct}%）；优先降 ctx 或 KV 量化，再考虑降 ngl / 换量化。":
    "VRAM is at {used}/{total} MiB ({pct}%); reduce ctx or KV precision first, then consider lowering ngl or using a smaller quant.",
  "显存还有余量（约 {free}/{total} MiB）；可以尝试提高 ngl 或上下文，再用测速验证。":
    "VRAM has headroom (about {free}/{total} MiB); try raising ngl or context, then verify with the benchmark.",
  "上下文 {ctx} 超过模型训练上下文 {train}；建议降到 {train} 以内。":
    "Context {ctx} exceeds the model training context {train}; reduce it to {train} or less.",
  "当前上下文 {ctx} tokens，KV 估算约 {kv} MiB（混合注意力只算全注意力层）；长上下文先看 KV 占用。":
    "Context is {ctx} tokens; estimated KV ≈ {kv} MiB (hybrid models only count full-attention layers). Check KV first for long contexts.",
  "当前 KV 估算约 {kv} MiB（{ctk}/{ctv}）；显存紧张可试 q8_0→q4_0，质量略降。":
    "Estimated KV cache ≈ {kv} MiB ({ctk}/{ctv}); under VRAM pressure try q8_0→q4_0 with a small quality trade-off.",
  "KV 已经是 {ctk}/{ctv}，继续压缩空间有限；优先降 ctx。":
    "KV is already {ctk}/{ctv}; further compression is limited, so reduce ctx first.",
  "Flash Attn 关闭；llama.cpp 支持时开启通常更省显存、更快。":
    "Flash Attn is off; when supported by llama.cpp, enabling it usually saves VRAM and improves speed.",
  "检测到 MoE（{experts} experts）；可试 --n-cpu-moe 把专家放内存，显存降、速度也会降。":
    "MoE detected ({experts} experts); try --n-cpu-moe to keep experts in RAM — lower VRAM, lower speed.",
  "已启用 CPU MoE（--cpu-moe / --n-cpu-moe）：专家在 CPU，优先保证注意力层在 GPU。":
    "CPU MoE is enabled (--cpu-moe / --n-cpu-moe): experts are on CPU; keep the attention layers on the GPU.",
  "并发 {parallel} × 每会话 ctx = 总上下文 {ctx}；并发越高总 KV 越大。":
    "Parallel {parallel} × per-session ctx = total context {ctx}; more slots means a larger total KV cache.",
  // F-02：Engram 调参建议（render-status.js TIP_TEXT 的动态 code 值，之前缺英文）
  "检测到 Engram 表（{size} GB），但 `engram_mode` 没配：现在按普通权重估算；设为 ssd / ram / vram 后预算才分开。":
    "Engram table detected ({size} GB) but `engram_mode` is unset: it is currently counted as ordinary weights; set ssd / ram / vram to split the budget.",
  "Engram 表按 SSD 分页（{size} GB）：显存/内存都不计整张表，只留 {cache} MiB 行缓存（OS page cache 另算）。":
    "Engram table is paged from SSD ({size} GB): neither VRAM nor RAM counts the full table, only a {cache} MiB row cache (OS page cache is extra).",
  "Engram 表常驻内存（{size} GB）：内存预算已加回。":
    "Engram table is resident in RAM ({size} GB): the RAM budget includes it again.",
  "Engram 表常驻显存（{size} GB）：显存预算已加回，可能放不下；放不下会启动失败，建议改 SSD / 内存。":
    "Engram table is resident in VRAM ({size} GB): the VRAM budget includes it again and may not fit; if it doesn't, startup fails — use SSD or RAM instead.",
  "最近一次测速：{tps} tok/s（短文本单次测速，实测深度约 {depth} tokens；不代表长上下文速度）。":
    "Latest benchmark: {tps} tok/s (short single-shot test at about {depth} tokens depth; not representative of long-context speed).",
  "需要按用途 / 质量 / 并发重算一套具体数值：点右上角「一键推荐」。":
    "To recalculate values for purpose / quality / concurrency, use “Recommend” at the top right.",
  "本机 {gpu} · 显存已用 {used}/{total} MiB · {model} · ngl {ngl}/{layers} · ctx {ctx}":
    "Local {gpu} · VRAM {used}/{total} MiB · {model} · ngl {ngl}/{layers} · ctx {ctx}",
  "暂无额外建议；先选一个模型。": "No extra advice yet; select a model first.",
};
