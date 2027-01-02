# 架构

## 组件

```
┌─────────────────────────┐        HTTP (127.0.0.1)
│ chat-app/tlh.exe │  ───────────────┐
│ WinForms + WebView2     │                 │
│  └─ 加载 /chat 页面      │                 ▼
└───────────┬─────────────┘      ┌──────────────────────┐
            │ 进程内启动           │ panel/app.py (8090)  │
            ▼                     │  · 配置读写           │
   ┌──────────────────┐           │  · 会话持久化         │
   │ panel/app.py     │           │  · 工具执行器         │
   │ (子进程)          │           │  · 静态资源 /chat     │
   └──────────────────┘           └──────────┬───────────┘
                                             │ HTTP
                                             ▼
                                  ┌──────────────────────┐
                                  │ llama-server (8080)  │
                                  │  · OpenAI 兼容 API    │
                                  └──────────────────────┘
```

Windows 上是三个进程，职责清楚：

| 进程 | 角色 |
|---|---|
| `tlh.exe` | 原生窗口外壳；负责起面板、确保模型在跑、窗口外观（暗色标题栏、图标、窗口位置） |
| `pythonw app.py` | 控制台后端 + 静态文件服务 + 工具执行；**唯一**读写配置和会话的地方 |
| `llama-server.exe` | 推理服务，OpenAI 兼容接口 |

Linux 没有 `tlh.exe`：桌面入口 `scripts/open-tlh.sh` 优先启动 `shell/tlh_shell.py`
（GTK3 + WebKit2 原生窗口，文件锁 `shell/shell.lock`、日志 `shell/shell.log`）；GTK/WebKit2
不可用或启动失败时回退 `open-panel.sh`（面板 + 默认浏览器）。面板与 llama-server 的职责不变。
外壳默认让 WebKitGTK 走硬件合成/DMA-BUF（不再设 `WEBKIT_DISABLE_COMPOSITING_MODE` / `WEBKIT_DISABLE_DMABUF_RENDERER`，
否则滚动/流式卡顿且 `backdrop-filter` 磨砂失效）；旧 NVIDIA/混合显卡确需规避白屏时由操作者启动前显式 export 这两个变量。

## 数据流

**发一条消息**：

1. 页面只发 `conv` + `prompt`（+ 附件 id / 文本附件）到面板的 `/api/agent/stream`
2. 面板的 `agent.loop` 组装 prompt、按 `[server] port` 直连 llama-server 并解析 SSE
3. 若模型返回 `tool_calls`，`agent.executor` 在服务端走审批并调用 `ctl.exec_tool`
4. 面板把工具结果放回下一轮请求，直到模型给出正文
5. 面板把消息、usage/meta 写进会话；页面只消费事件并 `loadState()` 重画

旧路径（浏览器直连推理服务跑对话/工具循环、整包写会话）已经删除；现在只有 `/v1/models`
仍由聊天页直连 llama-server 列出模型（见「浏览器安全头」）。

**上下文归档与摘要**：大工具结果在 `executor._clip` 之前归档为 `panel/data/context/` 下的记录，历史里只留
「ref + 短预览」；模型可用 `recall_context` 分页回读本会话归档。上下文占用达到阈值时自动摘要（与手动
`/api/agent/summarize` 共用输入）会把工具短预览/ref 和结构化槽位一起发给模型，结果写入 `summaryMeta` /
`summaryHistory`；聊天页「上下文」面板可看摘要/历史/归档原文并回滚。完整数据流、模块与安全边界见
下文「上下文归档、回读与摘要」。摘要仍拼进唯一 system 消息，不改 `role:user`。

**改一个参数**：控制台 → `POST /api/apply` → 写入 `llama.conf.ini`（先备份）→ 停止旧进程 → 按新参数重启 → 轮询 `/health` 就绪。

## 关键设计

### 配置只有一份

`scripts/llama.conf.ini` 是唯一配置源：

- 启动脚本读它拼命令行
- 控制台读写它（每个模型一个段）
- 对话程序只读 `/api/state` 的派生结果（不直接碰文件）

### 参数按模型分段落

```ini
[gpu]        # base（Qwen3.5-9B）
ctx_size = 163840
[qwen36]     # 自建卡：只读自己的段（会回落的几组键见下）
ctx_size = 65536
extra_args = --cpu-moe
```

键的读取范围不是统一的「三级回退」（2026-12-15 B-01/B-02 收窄）：

- **base 卡**用 `[gpu]` 段；只有 base 卡保留旧单模型键的回落：`[model] mmproj`、`[model] think_max_tok`。
- **自建卡**只读自己的 `[<role>]` 段，不回落 `[gpu]` / `[model]`；少数分组仍回落全局：
  `n_gpu_layers` / `ctx_size` / `cache_type_k` / `cache_type_v` / `flash_attn` → `[gpu]`；
  `threads` / `threads_batch` / `batch_size` / `ubatch_size` / `cont_batching` / `parallel` /
  `n_cpu_moe` → `[server]`；采样键 → `[sampling]`；卸载布尔项（`no_kv_offload` 等）→ `[server]`。
- `mtp` / `mtp_model` / `draft_type` / `extra_args` / `reasoning_format` / `draft_*` / `max_tokens` / `engram_*`
  一律只读各自卡段（base 读 `[gpu]`），**不回落** `[gpu]`。
- `[vision] enabled` 是视觉投影的全局默认，卡段 `vision` 可覆盖；自建卡即使
  `[vision] enabled=true`，没有自己卡段的 `mmproj` 时也不借用 base 的 `[model] mmproj`。
  `[web] enabled` / 卡段 `web` 仅旧配置兼容保留，不再参与工具过滤；工具清单由
  `agent.view` 委托 `core.tool_surface` 五维解析：旧卡经 `core.tool_card` 保真映射为
  TLH `custom` + `tools_allowed`（缺字段时目录全量），结果与旧「档位/自定义 ∩ 权限上限」逐名等价；
  新卡（卡段含 `tools_source`/`tools_mode`）读 `tool_dims`，按来源单选/用途包标签/能力档/有效权限裁剪。
- 控制台「信任与权限 → 五维工具面」由 `panel/assets/ui/tool-surface.js` 驱动（`trust.js` 的 `renderTrust`
  调用 `renderToolSurface`）：编辑来源/用途包/能力档/自定义与 MCP 勾选，权限沿用上方选择、信任沿用上方
  信任等级；旧卡显示保真镜像，保存后写 `tools_source`/`tools_mode`/`tools_tier`/`tools_custom`/`tools_mcp`
  并切换为新卡。保存走 `ctl.set_trust`（五维字段校验在 `panel/tool_surface_admin.py::apply_surface_fields`），
  预览走 `POST /api/trust/preview`（同一模块的 `preview_tool_surface`，只读配置与目录，不写配置）。
- 新建模型卡弹窗由 `render-card.js` 调用 `tool-surface.js::initNewCardSurface` 注入五维字段，提交
  `tools_source/mode/tier/level/custom/mcp`；`POST /api/models/new` 对带这些键的请求走新五维落盘
  （默认 `tools_source=tlh`、权限 `off`），不带新键的旧请求保持旧 `tools_tier` 行为。
- 设计 §13.7 的账本已接入 `agent/loop.py`：`panel/core/turn_quota.py` 提供线程安全
  `TurnQuotaLedger`（`reserve/book_batch/consume/release`，硬底线审批与静态预检失败不扣配额、
  已开始执行不退还）；`panel/agent/quota_gate.py` 在每次工具调用前 `admit()` 预留、执行面返回后
  `seen()` 结算（正常/失败/`ask_user` 核销，审批 pending 释放，未知工具/无视觉调用不预留），
  取消时 `abandon()` 释放未开始预留；`admit()` 还做 `core/tool_args.py` 的静态预检（schema 顶层
  `required` 缺失/为 null、`enum` 不在允许集合时不预留；类型转换与语义校验仍由 handler 负责）；
  旧的 `_Turn.counts` 已移除。`panel/core/tool_parallel.py` 的保守只读有限并发计划/有序执行器已通过 `panel/agent/loop_parallel.py`
  接入 loop：整批 ≥2、全部在 `view.tool_names`、全部声明 `parallel-read`/`parallel-safe`、整批额度可
  原子预留、无视觉调用检查通过，才先按原顺序发出全部 `tool.call` 再并发执行，结果/历史/落库仍按原
  顺序；任一条件不满足返回 None 走串行。`core.tool_parallel.CATALOG_PARALLEL` 为只读、无审批的现有
  工具声明 `parallel-read`（含 `web_search` 与走 `JOBS` 锁的 `list_jobs`/`read_output`；
  `web_fetch` 因可能启动无头 Edge 渲染仍为 `serial`），其余（写/执行/重型网络/交互/MCP/未知）默认
  `serial`；`SessionView.tool_parallel`
  从目录下发该映射。
- 设计 §15.1 的循环守卫已接入 loop：`panel/core/loop_guard.py` 提供 `LoopGuard`（最近 8 次调用、
  窗口 6；同一工具+参数重复 ≥2 软提醒、≥3 硬停止；连续无进展 2 轮软提醒、4 轮硬停止；
  `changed/new_information/plan_progress` 为进度信号，轮询类有新信息不算重复）与 `TurnBudget`
  （`max_rounds`/`max_active_ms`/`max_total_tokens`，`defaults_for_tier()` 给 T1–T4 初值）。
  `panel/agent/loop_guard_wire.py` 为每个工具结果生成进度信号：优先采用 `ToolOutcome.changed` /
  `effect_hash` / `meta`（`executor.ToolOutcome` 已增加这三个字段），未自报时按成功写类工具保守推断
  changed、结果哈希首次出现算 new_information、polling 工具标记；`plan_progress` 已由编排引擎接入，
  不再恒 False。软提醒追加到 `perm_note`（进入 system，每回合一次），硬停止设置 `guard_stop` 后 loop
  走无工具收尾轮；两者分别发 `guard.warning` / `guard.stop` 事件，硬停止把 `terminated_by` 记为
  `guard_stop`。
  `TurnBudget` 已接入 loop：`_Turn` 按卡片 `tools_tier` 与 `ctx` 取 `defaults_for_tier()` 默认值
   （`max_rounds` 由每卡 `max_rounds` 覆盖，缺省按模型 E 推荐），每个工具轮结束用本轮墙钟耗时与 `usage.prompt_tokens +
  completion_tokens` 累计；任一预算耗尽时写 `perm_note` 预算提醒并 break 进入无工具收尾轮，同时发
  `budget.exhausted` 并把终止元数据记为 `budget_exhausted`。
  卡段 `max_active_ms` / `max_total_tokens`（缺省回落 `[tools]` 同名键）可覆盖默认 active/token 预算。
  active_ms 由 `wait_call()` 在 `executor.resume/resume_ask` 前后累计人工等待并从该轮墙钟扣除；
  资源排队等待另由 `agent/resource_wire.py` 记入 `_resource_wait_ms` 并同样从 active_ms 扣除。
  最终回答轮也通过 `_finish_answer` 调用 `budget_finish_round` 计入 usage；轮数上限仍由原有 for 循环兜底。
  `panel/agent/loop_retry.py` 只对目录声明为只读幂等（`parallel-read` / `parallel-safe`）且出现瞬时
  超时/连接重置的失败自动重试一次（退避 300ms）；写/执行/未知/外部工具、需强制确认或已取消的调用
  不重试，重试不新增模型轮次且仍在一份配额预留内。

完整对照表见 `docs/CONFIG.md` 的「键的读取范围与回退」。

### base 只是「默认卡」，可以退化成空占位槽

`base` 是配置里唯一的**内置卡**（文件键 `[model] model`、启动参数段 `[gpu]`、
别名 `[server] alias`），历史上是单模型配置的默认入口。2026-12-13 起支持把它
「转成普通卡」：`POST /api/models/promote-base` 把模型文件、`[gpu]` 参数、
别名和显示层 sidecar 搬成一张自建卡（别名保持不变，旧会话不用重选模型），
再把 `[model] model/mmproj`、`[server] alias` 清掉——此后 base 就是空槽。

空槽不承担任何作用：

- 选卡/回退（`ops._apply`、`agent.view._default_card`、删卡后的 `[models] active` 回退）
  一律跳过空槽，落到第一张有模型的卡；
- `[models] active` 指向空槽时，重启前会自动改到第一张可用卡
  （`modelcards.card_available / first_available_role`）；
- 聊天页模型下拉过滤 `empty / 文件不存在` 的卡；
- 常驻池本来就不收空卡；控制台选中空槽时「应用并重启 / 一键调参」禁用。

一张有模型的卡都没有时，应用/重启会明确报错，而不是尝试起一个空服务。

### 分片 GGUF 与视觉投影

llama.cpp 支持把一个大模型拆成 *-00001-of-00002.gguf / *-00002-of-00002.gguf 两片：
只要把**第一片**配成模型文件，--model 传第一片，其余分片按命名自动加载。

- 新建卡弹窗只展示第一片（split_primary），非第一片不会出现在可选模型里；
  模型卡尺寸按整组求和（只看第一片会把 33GB 报成 22GB，推荐参数会过于乐观）
- 后端 /api/models/new 直接拒绝非第一片，提示选第一片
- 视觉投影匹配先去掉分片后缀再比名字；`mmproj-F16.gguf` 这种**通用投影名**（Unsloth
  的 Qwen4 就是）没有模型信息，名字匹配放行，归属靠 GGUF 维度**警告**；带模型名的投影也允许
  跨模型显式选择（2026-12-17 起名字/维度都不再阻断）
- **写入口统一校验（B-08）**：`/api/models/new` 与 `/api/model-auto-mmproj`（含手动指定投影）
  共用 `inspect_mmproj`，顺序为：常规文件（`is_file`，目录拒绝）→ `.gguf` → 名字匹配 →
  GGUF 元数据可读且 `clip.vision.projection_dim == 模型 <arch>.embedding_length`。只有文件级
  错误（不存在/非普通文件/非 `.gguf`）返回 400；名字不匹配、元数据读失败、缺少维度、维度不一致
  都放进 `warnings`，仍允许保存和使用。面板读侧 `build_models` 的 `vision_ok` 只表示投影文件
  存在，名字/维度问题写入 `vision_reason` 警告。更换模型文件（`/api/model/file`）只换模型文件，
  不重新校验旧投影。
- 注意：分片/投影的加载能力取决于 llama.cpp 版本（例如 Qwen4 需要含
  qwen4exp tokenizer 的构建），本项目只负责把路径和参数传对
- 手填绝对路径建卡时，新建卡弹窗会先扫**模型所在目录**找投影（扫描接口支持
  `?dir=绝对路径`）；已经建好的卡可以在「视觉投影」旁点「自动配对投影」：
  先只看模型同目录，没有可用候选才去 `models/`；候选只按文件级错误淘汰（名字/维度问题
  保留为警告），找不到可用文件才 404，再按「具名匹配优先、唯一通用投影次之」挑。
  通用命名的投影只靠名字分不出归属，维度问题会显示为警告
- gguf 头解析对词表这类十几万条的字符串数组做了缓冲跳读（否则每次 state 都要
  多花一两秒）；外壳看门狗改用轻量 `/api/ping` 探活，`/api/state` 冷启动慢
  不会再被误判成「面板挂了」而反复重启
- Windows 外壳用 `Global\TLH.Shell` 命名 Mutex 做单实例（W4-25）；第二次启动
  只把已有主窗口恢复（若最小化）并前置，然后自行退出

### 草稿头（MTP / DSpark / Eagle3）与 extra_args（按卡）

两者都是「这一个模型卡自己的启动参数」，写在卡段里（base 是 `[gpu]`）。MTP 与 DSpark 都是草稿头、互斥；TLH 把「文件 + 开关」合并成一套草稿头：**一个开关 `mtp`（历史键名）、一个类型 `draft_type`（`mtp` 默认 / `dspark`）、一个共享草稿头文件 `mtp_model`（历史键名）**——`mtp` / `mtp_model` 现在分别表示「草稿头开关」「草稿头文件」，不再只指 MTP。

```ini
[qwen4]
draft_type = dspark
mtp = true
mtp_model = D:\Models\Qwen3.5-0.8B-DSpark.gguf
draft_n_max = 7
extra_args = --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU
```

- 实现集中在 `panel/core/drafthead.py`（`DRAFT_TYPES = ("mtp", "dspark")`、`normalize_draft_type`、`default_draft_n_max`、`looks_like_draft_head_name`、`is_dspark_filename`）；`core/gguf.py::gguf_meta` 增读 `draft_block_size`（`dflash.block_size`，兼容 `dspark.block_size`，读不到 0）；`extra_args.py` 的草稿参数标签统一为「草稿头」。
- 启动器（`scripts/start-llama.ps1`；Linux 的 `scripts/start-llama.sh` 同逻辑）按生效类型追加 `--spec-type draft-mtp` / `--spec-type draft-dspark`；草稿头文件存在才发 `--spec-draft-model <path>`。
  - **MTP**：`mtp = true` 不带 `mtp_model` 合法（B-06 内置 MTP 头，只发 `--spec-type draft-mtp`）；指向独立 MTP 文件（Qwen4 的 `mtp-*.gguf`）时发 `--spec-draft-model`，外置覆盖内置。
  - **DSpark**：必须有 `.gguf` 草稿头文件（如 `*-DSpark.gguf`；建议保留 bf16、不量化），无文件不能启用（可保持关闭状态保存）。开启草稿头时，启动器遇到 `draft_type=dspark` 且文件为空/缺失会警告并跳过整段草稿头参数（不发 `--spec-type`）；新建卡与 `/api/apply` 直接 400 `DSpark 草稿头需要选择草稿头文件（.gguf）`。DSpark 且最终 `draft_n_max == 2` 时只提示按 block size 调整，不拒绝启动。
- `draft_n_max` 默认按类型：面板读侧与 `/api/apply` 下，MTP 仍为 `2`（旧版固定值；填 3 即 llama.cpp 当前默认）；DSpark 优先读草稿头 GGUF 的 `dflash.block_size`，读不到用 `7`。启动器读配置时，空值 MTP 用 `2`、DSpark 用 `7`（UI 通常已保存具体 block size）。该值应等于草稿头 block size（Qwen3 系常见 7；DeepSeek 等可能 5），新版 llama.cpp 会 clamp 到 block size。新建卡带 DSpark 文件时按读到的 block size 写 `draft_n_max`；控制台切换类型/识别文件时自动带出默认值（手动改过则保留）。
- 草稿参数按卡（W7-06）：`draft_threads` → `--threads-draft`（空 = 跟随 `--threads`）；`draft_threads_batch` → `--threads-batch-draft`（空 = 跟随草稿线程）；`draft_n_min` → `--spec-draft-n-min`（空 = 不传，llama.cpp 默认 0）；`draft_n_max` → `--spec-draft-n-max`（配置空值：启动器 MTP 2 / DSpark 7；面板默认 MTP 2 / DSpark block size 否则 7）；只在草稿头开启时发出，`extra_args` 仍最后追加并覆盖。`mtp` / `mtp_model` / `draft_type` / `draft_*` 都只读各自卡段（base 读 `[gpu]`），自建卡不回落 `[gpu]`（B-02）。
- 写了 `mtp_model` 但文件不存在：启动器跳过整段草稿头并在日志里提示（不让服务直接起不来）；面板读侧按未开启处理。新建卡与 `/api/apply` 会校验草稿文件并拒绝，错误统一为 `草稿头文件不存在或不是 .gguf：<path>`；新建卡还会拒绝把投影/Engram 附件当草稿头（`这看起来是投影/Engram 附件，不能当草稿头文件：<rel>`）。
- `extra_args` 原样拼在命令行末尾（在 `[extra] args` 之后），最后出现的参数生效。
- 控制台右栏「文件」模块直接改这些项（`#draftType` 选 `mtp` / `dspark` / `eagle3` + `#mtp` 开关 + `#mtpModel` 共享文件 + 草稿线程/批处理/token 上下限），保存走 `/api/apply`，会重启该模型。`/api/apply` 的 `mtp` / `mtp_model` / `draft_type` / `extra_args` 为**带键才写**（B-10）：只改 ngl/ctx 的最小请求不会清掉卡上原有草稿头开关 / 类型 / 草稿文件 / `draft_*` / `extra_args`，冲突检测按生效值进行。`draft_type` 只允许 `mtp` / `dspark` / `eagle3`，非法返回 400 `草稿头类型只能是 mtp / dspark / eagle3：<raw>`；生效类型取 payload（带键）否则卡上现值否则 `mtp`；DSpark / Eagle3 开启而无草稿文件返回 400；生效默认 `draft_n_max` 参与 min<=max 校验（MTP 2 / Eagle3 3 / DSpark block size 或 7）。
- `build_models` 同时下发 `mtp/mtp_wanted/mtp_ok/mtp_size`、`draft_type`、`draft_block_size` 与 `draft_threads` / `draft_threads_batch` / `draft_n_max` / `draft_n_min`。`mtp` 是生效状态：MTP = `wanted && (无文件 || 文件存在)`，DSpark = `wanted && 文件存在`；`draft_n_max` 配置为空时按类型给默认（MTP 2；DSpark block/7）。一键推荐在 `mtp = true` 且配了独立草稿文件时按 `mtp_size` 全额预留显存（`recommend_card` 的 `budget.mtp_mb` / `peak_mb`，底层 `need_mb(..., draft_mb=)`；默认 `--spec-draft-ngl auto` 跟主模型上卡，所以保守按全部上卡算；草稿文件存在但草稿头未开启则不计；DSpark 也走 `mtp=true` + `mtp_size`；内置 MTP 头无文件不计）。实例显存粗估也按同一口径计入（「调参参考」卡已从界面删除，`/api/tuning-reference` 后端建议接口仅保留，当前无前端轮询）。调参备注按类型：MTP 保持含「MTP」的说明；DSpark 显示 `DSpark 草稿头约占 <n> MiB 显存（已计入推荐预算）`。
- 扫描与主模型排除：`modelcards_scan._gguf_entry` 把文件名含 `dspark` / `eagle3` 的 `.gguf` 与旧 MTP 规则一样视为草稿头附件（`"mtp": true`，并加 `"dspark": is_dspark`、`"eagle3": is_eagle3`）；主模型下拉过滤 `f.mtp`；新建/更换主模型拒绝草稿头文件（MTP / DSpark / Eagle3），错误 `这是草稿头文件，不能当主模型（MTP / DSpark / Eagle3）`。文件选择器标题改为「选择草稿头文件」（kind 仍 `mtp`）。
- 新建卡弹窗（`render-card.js`）统一用草稿头文案：`草稿头文件（可选；Eagle3 / DSpark 需选）`、`启用草稿头`、`不使用草稿头`，类型选择 `#nmDraftType`（MTP / DSpark / Eagle3）。`mtp_on=true` 不带草稿文件合法（内置 MTP，B-06）；DSpark / Eagle3 选到文件后才能启用、无文件时分别提示 `DSpark 需要选择草稿头文件` / `Eagle3 需要选择草稿头文件`；自动配对命中 DSpark / Eagle3 文件时自动切到对应类型；submit payload 带 `draft_type`；`draft_type` 只在带键时写，旧 payload 行为不变。

### Engram（按卡，B-07）

- **`engram_mode` 为空/非 `ssd/ram/vram` = 禁用外置 Engram**：即使配置里还留着 `engram_path`，
  两端启动器也不再生成 `--ple` / `--load-mode` / `--lazy-mode` / `-ot` 这些 Engram 参数；
  面板不计外置表预算（`weights_size` 按模型自身大小、`engram_mb=0`），也不校验旧路径。
  `engram_path_cfg` 保留配置原值供表单回显，`engram_external` 只表示「外置表生效中」。
- **内置表**（模型 split 自带）仍随分片加载；`engram_mode` 决定预算拆分与加载参数：
  `ssd` → `--load-mode mmap` + `--lazy-mode on` + `-ot per_layer_token_embd=CPU`；
  `ram` → mmap + lazy off + CPU；`vram` → `--lazy-mode off` + `-ot per_layer_token_embd=CUDA0`
  （W3-10 真机：lazy 默认 on 时 `-ot CUDA0` 不生效，表仍在 CPU_Mapped）。
  `extra_args` 里手写同名 flag 时跳过生成；`--ple` 只在 mode 非空时列入「卡片会传的 flag」参与冲突检测。
- **外置表优先/覆盖内置表**（2026-12-21）：当 `engram_mode` 非空且 `engram_path` 指向有效外置表时，
  即使主模型 split 里带内置表也以外部表为生效表（llama.cpp `--ple` 的 PLE-only 额外 shard 会替换内置表）。
  此时 `engram_embedded=False`、`engram_external=True`、`engram_override_embedded=True`，
  `engram_path/size/quant` 全取外置表；原内置表 tensor 不再加载，但模型文件 size 里仍含它，
  所以 `weights_size = size - 原内置表字节`（无内置表则=size），外置表大小另计 `engram_size`。
  mode 为空（外置禁用）才回落到内置表（`engram_override_embedded=False`）。
  `validate_external` 不再拒绝「主模型自带表+外部表」，但外部表仍不能是主模型本身或分片。
- **新建卡 Engram 下拉**（`render-card.js`）：主模型有内置表时下拉和浏览按钮仍可用（不再 disabled）；
  留空=用内置表（提示绿色内置表），选中/浏览其他外置表=提示「外置 Engram 表…（将替换内置表）」，
  提交 `engram_path` 且未传 mode 时默认 `ssd`（建完即生效）；`engram_override_embedded` 在控制台
  Engram 状态行显示「外置表替代内置表」。`POST /api/models/new`、`/api/model/engram`、`/api/apply`
  都接受内置表存在时的外置表。
- **建卡 API 的缺省 vs 显式空**：`/api/models/new` 带外置表且**未传** `engram_mode` 键时默认写
  `ssd`（建卡表单没有位置选择，保证自动带出的表建完即生效）；显式传 `engram_mode=""`，或之后在
  控制台 Engram 卡切回「不启用」，都是写空 mode = 禁用。`/api/model/engram` 与 `/api/apply`
  在空 mode 下不校验 `engram_path`、不加载外置表，只写 conf；点「应用并重启」后生效。
- 外置表写入时校验（存在、是 GGUF、有表、不是主模型/分片；**允许替代主模型内置表**）；启动器在 mode 非空
  且路径存在时才发 `--ple`，路径失效只警告跳过。

### 工具调用的信任边界

工具执行**不经过模型**，全部在面板进程里：

- 权限：会话级 `off / read / write / full`，外面只夹「这张卡的上限」（卡段 `tools_level`，
  未写时回落 `[tools] level`）；本机全局上限 `[tools] ceiling` 已于 2026-12-15 删除
- 路径：默认必须落在工作区内（会话工作区；没设才用 `[tools] workspace`）；`full` 档才允许
  `write_file` / `edit_file` / `apply_patch` 访问工作区外（越界每次确认，不受「始终允许」豁免）；
  `delete_file` / `move_file` 永远限工作区，越界直接拒绝
- 审批：**判定在后端**（[approval.py](../panel/core/approval.py)），前端只负责画弹窗。判定与签票
  都在服务端 agent 执行面（`agent/executor` → `approval.check` / `approval.request`）内完成：
  - 旧 HTTP 入口 `POST /api/tools/check`、`POST /api/tools/confirm/request` 无生产调用，已于
    2026-12-15 删除（B-22）；`/api/open-app` 也删除。浏览器现役只调：
    `POST /api/tools/confirm/decide`（回填允许/拒绝）、`confirm/grant`（本会话始终允许）、
    `confirm/revoke`（撤销）、`GET /api/tools/approval?conv=`（快照）。
  - 要问时签一张**一次性票据**（绑定会话 + 工具 + 参数哈希 + 级别 + 模型卡 + 工作区），
    操作者点允许后 `POST /api/tools/confirm/decide` 回填
  - 票据只由 agent 执行面在 `ctl.exec_tool()` 内部消费；HTTP **不再**暴露
    `/api/tools/exec`。参数、工作区、级别或模型卡被改过，票据一律失效；工作区按
    realpath+normcase 归一化后比对（末尾斜杠、大小写不误伤，真的换目录一定拒绝）
  - 「本会话始终允许」（`confirm/grant` 与 `confirm/revoke`）和「同类已问过」存在服务端
    `panel/data/approval-state.json`，不再混在客户端可整体覆盖的会话快照里；切换权限档位时
    前端会调 `confirm/revoke` 清空本会话授权
  - 全程写 `panel/data/approval.log`（asked / decided / consumed / refused / grant / revoke / reset-asked / capacity，JSONL + 轮转）
  - 是否询问由每回合每工具免询问次数决定（T1–T4/自定义）；旧 `trust_ask` 四档不再参与判定。
    越界写、高危命令、定时任务新增始终确认；每工具免询问次数与每卡 `max_rounds` 都在服务端判定，详见 `docs/TOOLS.md` 与
    `docs/agent-mode-verification.md`
  - 工具变更提醒：`conv.toolsSig` 按会话持久化（含权限、工具名、信任档/免询问次数，以及内置工具目录、自定义工具/ MCP 清单的版本摘要）；目录或清单内容变化即使工具名相同也会触发签名更新与前缀缓存失效；
    只有工具集合增删/变化（权限/档位导致）时，变化当轮把「新增/移除工具」delta 拼进唯一 system，
    之后轮次不再重复（每轮 tools schema 已表达当前工具集）。
    只改信任/询问/限额或只改不影响工具集的权限档时签名更新但不生成文案。提醒文案跟随请求 `lang`
    （中文界面中文、英文界面英文）；聊天页用 `perm_changed` 展示字段画分隔（不发给模型）。
- 联网：SSRF 校验（解析后逐个 IP 拦截；直连时**连接钉在已校验 IP 上**，Host/SNI 仍用原主机名，
  避免 DNS 重绑定窗口）+ 逐跳重定向校验 + 结果相关性打分；`use_system_proxy` 时地址由代理解析，
  只做前置校验（见 `panel/core/net.py` 顶部说明）
- shell 可选白名单（`[shell] allow_commands` / `allow_cwd`）：只限程序名 / 命令工作目录，
  不限制参数与命令里引用的路径，**不是沙箱**；`bash --noprofile --norc -c`（Linux，不加载账号 profile）
  与 `powershell -NoProfile -NonInteractive`（Windows）保持一致

### 沙箱平台适配层（2026-12-15）

沙箱是**核心里的统一平台适配层**，不是把现有权限/审批/工具逻辑重写一遍：

- `panel/core/sandbox/contract.py`：跨平台契约（能力名、级别、`ProbeResult`/`RunSpec`）。
- `panel/core/sandbox/engine.py`：core 唯一一份逻辑——请求级别 → 实际可用级别、缺失能力、降级判断、
  风险确认签名、`run_tool` 路由；不写平台分支。
- `panel/core/sandbox/registry.py`：唯一按平台选 adapter 的地方。
- `panel/core/sandbox/win.py`：AppContainer（+ 工作区 ACL / 网络 capability / 可选 LPAC 路径）；
  Job Object 只用于资源上限和收尸，显式不当作隔离。数据盘根在 AppContainer 下不可挂载，
  shell 的 cwd 使用 `C:\TLH-Sandbox` 下的 junction 别名；文件工具仍用真实工作区。
  另外，老于 Windows 11 26H2（build 26300）的 Windows PowerShell 5.1 在 AppContainer 里会因
  C:\ 根不可读而跳过模块加载（PowerShell #27253），部分 cmdlet 不可用；控制台/聊天会显示提示，
  文件/网络隔离与 `cmd.exe` 等外部命令仍可用。
- `panel/core/sandbox/linux.py`：Landlock（文件）+ seccomp-bpf（网络、L3 危险系统调用）。
- `panel/core/sandbox/worker.py`：一次工具调用一个受限 worker，stdin/stdout 一行 JSON；在
  Linux 上先导入现有 `panel/tools.py`，套 Landlock/seccomp 后才读取请求；Windows 上隔离在
  `CreateProcess` 时已经生效。有子进程时由内核机制继承，不依赖 Python 清理。
- 接入点仍在 `ctl.exec_tool()` 的原有权限/审批/审计检查**之后**；`web_search` / `web_fetch` 留在面板
  （联网隔离后置），`todo_write` / `system_info` / `get_time` / `ask_user` / `read_output` /
  `stop_background` / `list_jobs` / `view_image` 也不走沙箱（`run_in_background` 经 `run_command_bg` 走 worker 沙箱）；
  `http_request` 在面板进程里但永远只访问公网并钉住校验过的 IP。
- 级别：L1 文件、L2 文件+网络、L3 再加权限/系统调用加固。请求高于本机可用级别时默认拦住，
  必须在控制台右栏「harness 功能（全局）→ 沙箱」显式确认风险后才按实际级别运行；`ack` 签名绑定当前能力组合，
  能力或请求级别变化自动失效。无原生能力时只有显式确认后才按原路径回落；沙箱启动/执行失败绝不静默回落。
- **L1 不隔离网络（重要）**：L1 只做文件隔离，不隔离网络。Linux 下 L1 的 `shell` / `run_command` 子进程仍可
  访问本机回环，包括面板 API（`127.0.0.1:8090`）；Windows 下 L1 也保留网络能力（AppContainer 的 loopback
  是否放行取决于系统 loopback exemption，不要假设 L1 会断网）。L1 生效（请求级别为 L1，或 L2/L3 已确认
  降级后 effective 为 L1）时面板自动启用访问口令：`[panel] token` 为空则生成 `secrets.token_urlsafe(32)`
  写回（已有显式 token 保留、不覆盖；写不进去时 L1 的触宿主机工具被拒绝并提示，不静默降级）；浏览器走
  一次性登录地址自动登录（`/?token=…&next=…` 校验后种 7 天 HttpOnly cookie、303 跳回 `/` 或 `/chat`；
  控制台切到 / 确认降级到 L1 的响应也 `Set-Cookie`）；沙箱内读不到 token（Linux Landlock 只读
  `panel/core`、系统目录与工作区，不授权 `scripts/` 配置；Windows AppContainer 不授权 `scripts/`，面板
  目录只授权 `panel/` 树；worker env 不注入 token），L1 shell 调面板 API 得 401，不能访问控制面。残余：
  同 OS 账号下未沙箱的其他进程仍可读配置 / 数据；L1 的 shell 仍可访问回环其它端口 / 外网。显式
  `[panel] token` 任意级别仍生效；脚本 / 外部调用读配置里的 token，带 `X-Panel-Token` / `Bearer`。
  需要网络隔离请用 `L2` / `L3`；共享主机仍建议自设 `[panel] token` 并收紧配置 / 数据权限。
  本次工具改版起 `run_command` 是原 `shell` 的新名字；`http_request` 不允许 localhost/私网（即使 L1/关闭沙箱也一样）。
  Linux 的 seccomp 系统调用表只覆盖 x86_64：aarch64/arm64 等架构下 `L2`/`L3` 不可用（会报
  「seccomp 不支持当前架构」），`L1` 也无法安装 `setsid`/`setpgid` 过滤，仅剩 Landlock 文件隔离。
  默认值：配置缺 `[sandbox]`/空/未知 = `L2`（显式 `off` 才关闭；老配置升级后没有该段也默认 `L2`）；
  平台能力不足时按降级 / 待确认流程；详见 `docs/CONFIG.md`。
- 审计：`panel/data/sandbox.log`（JSONL + 4MB 轮转）记录级别变更、风险确认、拦截、无隔离回落、
  沙箱运行和错误；写入失败由统一审计告警出口暴露，不静默。现有 shell / 审批审计不变。

### 前端不做消息持久化

会话消息由服务端 `agent.sessions` 写入。页面保存时发 `uiOnly: true` 的整包快照（settings /
工作区 / 草稿 / 队列 / 标题），服务端按会话 id 把磁盘上的 `messages`、`summary`、`summaryUpTo`
补回去，**客户端提交的消息会被忽略**。同一快照里的权威字段也不采用客户端值：已有会话的
`perm`/`toolsSig`/`toolsNotice`、已有工作区的 `folder`/`legacy`、`settings.rootWorkspace` 一律保留磁盘值；
新会话丢弃客户端 `perm`；新工作区只有目录位于磁盘总工作区或默认 `[tools] workspace` 下才接受
（缺省工作区仍可删除、名字仍可改）。改会话权限走 `POST /api/session/perm`（≤ 模型卡 `tools_level` 上限），
改总工作区/工作区目录走 `POST /api/workspaces`（绝对、存在、目录、非文件系统根，新目录须位于总工作区或
默认工作区内）；`SessionView.resolve` 另有独立工作区白名单。非 `uiOnly` 的 `/api/sessions` 也会把 `perm`
夹到卡上限并忽略根外目录/`rootWorkspace` 改动。实现见 `core/workspaceroots.py`、
`core/panelsess_authority.py`、`api/post_session_authority.py`。写盘仍分两层（v0.2.5 起）：

| 文件 | 内容 |
|---|---|
| `panel/data/chat-sessions.json` | 索引：`settings` + 工作区/会话元数据 + `updatedAt`，**不含消息** |
| `panel/data/session-messages/<id>.json` | 单个会话的消息体（+ 摘要、`wsId`、标题），自带定位信息 |

写入规则：

- 后端按会话内容指纹对比，**只重写真正变化的会话文件**；打字（草稿）只动索引
- 先写会话文件、索引最后写；任一会话写失败就整次失败（前端自动重试），索引保持上一版
- 每个文件都是临时文件 → `os.replace` 原子替换
- 索引写成功后才清理已删除会话的文件，删掉的先进 `panel/data/backups/deleted/`
- 旧版单文件（会话里内嵌 `messages`）首次读取时就地迁移，原文件留 `.legacy-<时间>.json`
- 索引损坏或丢失时，从会话文件重建一份（消息不会丢）
- 会话 id 必须匹配 `^[A-Za-z0-9_-]{1,64}$`（防止借会话 id 写到数据目录外）

### 首屏配色（不闪黑）

聊天的配色是异步算出来的（先拿 `/api/skins` 和会话设置，再推导整套变量），如果只靠这一点，
刷新时会先用 `:root` 的兜底色画一帧再渐变过去。为了不闪：

- `web/assets/chat/theme-boot.js` 在 `<head>` 里**同步**执行，把 `localStorage["llama-palette"]`
  里上次的整套调色板直接贴到 `<html>`；`skins.js` 每次应用主题后写回这份缓存
- 首次套色由 `skins.js` 的 `ready` 门闩延后：`init.js` 在 `state` 与 `loadModelLook()` 都完成后调用 `window.__enableSkins()`；在那之前 `tick()` 直接 return，不会先套默认白/蓝并把缓存覆盖（修复刷新时先闪默认配色的竞态）。启动失败时 catch 分支也会放行 `__enableSkins()` 兜底
- 控制台同样有一套：`panel/assets/ui/theme-boot.js`（读 `llama-console-palette`）+
  `theme.js` 写回缓存；`ui.css` 的 `:root` 兜底色也改成了初始默认白/蓝
- 控制台 `theme.js` 不再在脚本同步阶段先 `apply` 默认白/蓝；等 `/api/sessions` 成功返回 settings 后才首次 apply（`ok` 门闩；失败返回空时默认白/蓝兜底），否则会覆盖 theme-boot 贴好的上次配色造成刷新闪默认。管理页（内嵌/浮出共用）都适用。
- `chat.css` 的 `:root` 兜底色改成「初始默认」白/蓝（不是旧的深色主题），缓存不可用时也不黑
- 外壳把上次主题存 `%LOCALAPPDATA%\tlh\theme.txt`（bg,fg,accent），
  主窗口和浮出的控制台窗口都用它铺 `BackColor` / `WebView2.DefaultBackgroundColor`，
  收到新主题时同时更新，重启/浮出都不会先闪一下默认深色

### 空态氛围与视觉 token（v0.3.1 P0）

- `render-msg.js::syncWelcomeState()` 只看「当前会话为空」给 `#app` 加 `welcome-empty`；同时按 `window.__hasModelBackground`（`skins.js` 每次 `tick()` 更新后调用它）切 `has-model-bg`
- `welcome-empty` 打开 `chat-refresh.css` 的欢迎层与默认彭罗斯三角 `.welcome-mark`（有背景也显示）。没配背景时 `.welcome-ambient` 是磨砂主题渐变；配了背景图时 `.welcome-ambient` 只留很淡的主题色薄纱（`::before`，opacity .22），带 `has-model-bg` 的 `.bglayer` 加 `filter: blur(20px)` + `transform: scale(1.12)` 把背景图模糊成磨砂。有消息时撤掉 `welcome-empty`：欢迎层淡出、`#tint` 淡出（无背景回到纯色），背景图层的 filter/transform 用 0.9 秒过渡回清晰；`prefers-reduced-motion` 下过渡关闭
- `chat-refresh.css` 的 `.chat::after` 是自定义模型卡背景的**四边主题色羽化**（`z-index:1`，在 `.chat-scroll` 的 z2 之下、不拦事件）：四条 `linear-gradient` 从 `var(--bg0)` 渐变到透明（左右 7%、上 5%、下 8%），只在 `#app.has-model-bg:not(.welcome-empty)` 时 opacity 1（0.9 秒过渡）；无背景不显示，欢迎空态也不显示（背景图仍是全幅模糊+薄纱），发出第一条消息/移除 welcome-empty 后羽化层淡入。它只做颜色渐隐、不做边缘高斯模糊，空会话磨砂/彭罗斯与有内容后清晰的逻辑不受影响
- 消息气泡（`chat-refresh.css`）：提问与回答都回到高透明的 accent 渐变 `linear-gradient(135deg, var(--accent-soft), var(--accent-faint))`（不再加 `--user-bg`/`--panel2` 实底），仍在 `backdrop-filter: blur(18px)` 的玻璃层上
- 自定义背景图文字自适应（`skins.js` + `chat-refresh.css`）：`crossfade` 时把图片缩成 24×24 画到 canvas，按 alpha 加权平均相对亮度，选 `#0f1115`（深字，`#app.bg-ink-dark`）或 `#f7f9fc`（浅字，`#app.bg-ink-light`）中与背景对比更高者；异步结果用序号 + 当前 `curImage` 校验，清空/失败/换图时先去掉旧类并回退主题字色，`window.__bgInk` 记录 `dark`/`light`。只在 `#app.has-model-bg.bg-ink-* .chat` 上覆盖 `--text/--dim/--dim2/--accent-text`、`color` 和一层同向细阴影；侧栏/顶栏/输入区不变。`applySkin` 把原主题字色副本 `--theme-text/--theme-dim/--theme-dim2/--theme-accent-text` 与 `--accent-text-on-dark/on-light` 写入 root+localStorage；CSS 用这些副本给本来不透明的岛（`.bub pre`、`.code-wrap`、`.bub code`、`details.think`、`table th`、`.approve-args`、`.file-chip`、`.file-pill`、`.trace-pill`、底栏 `.copy/.act`、`.av`）复位主题字色并去阴影，代码块继续用不透明的 `--code-*` 配色
- 自适应文字的字周围轮廓（`chat-refresh.css`，纯 CSS，不包 span）：不再做色块，也不改 DOM（`render-msg.js` / `agent-render.js` / `skins.js` 已恢复无 chip 逻辑）。`bg-ink-light`（深底浅字）在 `.chat` 设暗色轮廓集、`bg-ink-dark`（浅底深字）设亮色轮廓集：`text-shadow` 8 个方向 1px（正交 .3 / 对角 .13）+ `0 0 1px` 与 `0 0 3px` 柔光（不透明度约 .26-.6，可按需再调淡）。设置开关 `state.settings.textOutline` **默认 `false`（不勾选）**（`core.js DEF_SETTINGS`）：`events-settings.js` 的 `#sTextOutline` 复选写入/读回，`settings.js::fillSettings` 回填 `s.textOutline === true`；`render-msg.js::syncWelcomeState` 在 `textOutline === true` 时不给 `#app` 加 `no-text-outline`，默认/缺省/旧设置都按关闭处理（每次 tick/render 同步）。轮廓 CSS 挂在 `#app.has-model-bg:not(.no-text-outline).bg-ink-light/.bg-ink-dark .chat` 的独立 `text-shadow` 规则上；字色变量规则不带动画条件，关闭轮廓后仍照常按背景平均亮度切黑/白字，只勾勒字周围一圈轮廓，不铺底、不改气泡。侧栏/顶栏/输入区不变；本来不透明的岛（`pre`、`.code-wrap`、`.bub code`、`details.think`、`table th`、`.approve-args`、`.file-chip`、`.file-pill`、`.trace-pill`、底栏 `.copy/.act`、`.av`）仍把 `text-shadow` 复位为 none 并用主题原字色，代码块继续 `--code-*`；流式 `.stream-chunk` 也继承轮廓，无需额外 JS。`agent-render.js` 保持 22,993 B < 24,000 B 上限（2026-12-23 审计修复后随 bundle budget 上调，`tests/test_bundle_budget.py`、`tests/test_chat_visual_refresh.py` 守住）
- 代码块/语法高亮用 `skins.js::codePalette(light)` 输出 `--code-bg / --code-head / --code-text / --tok-*`，放在 `VARS` 列表里随皮肤切换；`chat.css` 保留旧规则作兜底，`chat-refresh.css` 负责新外观覆盖
- v0.3.1 P0 的样式单独放在 `web/assets/chat-refresh.css`（不挤大 `chat.css`，保持单文件预算），`chat.html` 在 `chat.css` 之后加载它
- **ask_user 卡片表面统一（2026-12-22）**：`tools-ui.js` 不再给 `.ask-card` 内联 `background:var(--panel2)/border:var(--border,#444)`；`chat-layout.css` 末尾统一：历史卡片（`.thread > .ask-row .ask-card`）用与 `.row.assistant .bub` 相同的渐变/边框/圆角/内边距并 `padding-left:43px`（头像32+gap11）对齐回答气泡；实时卡片（`.bub .ask-row .ask-card`）透明无边框无阴影，复用外层真实气泡背景，避免双重叠色；卡内 `.btn`/`textarea` 是实色 `--field` 小岛，恢复 `--theme-text`/`--theme-dim2` 并 `text-shadow:none`（禁用态 opacity .58），不能沿用 `bg-ink-light/bg-ink-dark` 给 `.chat` 的自适应 `--text`。同类的自适应背景反色审计仍覆盖 `.bub pre/.code-wrap/code/details.think/table th`、`.trace-pill`、`.file-pill/.file-chip`、`.approve-args`、`.amsg-meta/.umsg-meta` 的 copy/act、`.av`；聊天区其余纯文本/trace 正文/消息底栏使用自适应色。回归：`tests/test_chat_ask_surface.py`（静态）、`tests/test_browser_sse_smoke.py::test_16_ask_card_uses_bubble_surface_and_readable_controls_on_custom_background`（无头 Edge 模拟 `has-model-bg bg-ink-light`：历史卡片背景/背景色/圆角/位置/宽度=普通 assistant 气泡，实时卡片透明且缩进16px=气泡padding+border；问题仍白色、选项/实时选项/输入框恢复 rgb(15,17,21) 深色主题字、field 背景不透明、禁用选项 opacity .58、placeholder 主题 dim2）。
- **DSH 风格行宽拖柄与轮次选择（2026-12-22）**：`web/assets/chat/width-controls.js` 在 `main` 上维护 `--tlh-chat-width`（默认保留 TLH 的 `min(860px, 对话列宽)`；拖动值钳在 `640 .. max(640, 列宽-176)`，localStorage 键 `tlh.conversation.contentWidth`）；左右 10px 拖柄位于回答列外 24px 的留白区，Pointer Events 捕获 + 2×位移（居中列两侧同时变）+ 滚轮透传 + 方向键微调，拖拽时只更新 CSS 轴并调用 `refreshTurnRail`，不触网/不改会话。拖柄滚轮路径模拟 DSH：2px `::after` 的竖条用 `--tlh-width-glow-y` 在拖动时跟随指针 Y（未拖动默认居中），径向用 `--line2` 渐变，空闲透明、hover/focus/drag 才显示；`#app.welcome-empty` 与窄列（余量<50）隐藏。独立 `web/assets/chat-layout.css` 在 `chat-refresh.css` 后加载：`thread`/`composer .inner` 共用宽度轴、`.row.assistant > .body{max-width:100%}` 让回答随列变宽，提问气泡仍按原上限。`web/assets/chat/turn-rail.js` 用真实 DOM `.row.user` 作为轮次锚点（至少 2 个且左侧 gutter≥74 才显示；无虚拟列表、纯页面内），10px 固定节距/悬停预览/点击滚动到提问顶-24px/活动刻度按 DSH 规则（底距≤25 取末轮，否则取滚动视口顶部+min(96, height*0.2) 线以上的最后一轮）并在操作者滚开时更新；`MutationObserver` 监听 `render-msg.js` 重绘/流式增行，`render-msg.js` 给历史行写 `data-msg-index` 让预览直接读 `conv().messages`（实时行用 DOM 兜底）；只消费现有 `renderAll/renderChat`，不动轮次上限设置/后端。回归：`tests/js/layout_controls.test.cjs`、`tests/test_chat_layout_controls.py`、`tests/test_browser_sse_smoke.py::test_15_dsh_width_drag_and_turn_rail_in_real_browser`（无头 Edge CDP 真鼠标拖两柄/悬停预览/点轮跳转/硬刷新恢复）。

### 思考等级胶囊（v0.3.1 从控制台迁移到聊天页）

- `/api/state` 的模型字段 `thinking` / `thinking_levels` 经 `settings.js` 放进 `modelCatalog`；`render-sidebar.js::renderThinkingPill()` 按当前 `modelId` 显示胶囊，选项始终来自模型能力，不在前端写死档位
- `setThinkingLevel(value)` POST `/api/model/thinking`（参数仍是模型卡 `role`），成功后更新本地目录并提示「下一条消息生效（无需重启）」；服务端 `runtime.thinking_kwargs` 在下一轮按新档位发给 llama-server
- 控制台旧的 `#thinking` / `fillThinkingSelect` / change 监听已移除，避免两处入口同时写同一张卡；后端 API 与所有模型卡字段保留
- P0 底栏整理：`#btnPerm` 移到 `.top`（权限菜单优先在按钮下方展开），`#btnImg` + `#fileImg` 移到 `.inputrow` 右侧；`.composer-tools` 仅保留 `#btnCode`，底部行不再堆叠权限/导入
- 2026-12-20 调整：`#btnPerm` 移回 `.composer-tools`（位于输入区底部左侧）；删除插入代码块 `#btnCode` 及 `wrapAsCode`；底部重复的 `.kbd-hint` 删除，只留输入框 placeholder。输入区除真实草稿文字外 `user-select:none`（空 textarea 连 placeholder 也不可选中，有草稿时可选中/编辑）。`#maxtokInfo` 从纯文字改为 `.maxtok-pill` 按钮，点击弹 `#maxTokEdit` 数值框，保存走 `/api/model/request-params` 并即时更新 `cfgMaxTok`；控制台移除 `#sMaxTok/#sMaxTokSave`、apply 字段、推荐表行与覆盖（后端 `tuning_apply.apply_recommend` 在缺 `max_tokens` 时保留卡上原值）。

### 流式正文淡入（v0.3.1，避免 Strata 式整段重绘闪烁）

- `agent-render.js` 正文 delta 不再往一个 Answer TextNode 里 `appendData` 后等待收尾；改为 `appendStreamChunk(answerSpan, text)`：每个 delta 只 `document.createElement("span")`、`textContent = text`、`appendChild` 到当前 `.stream-raw`，绝不触碰已生成的旧 chunk，也不再对 `bubble`/`.stream-raw` 整段 `innerHTML` 重绘
- `chat-refresh.css` 只对 `.bub .stream-raw .stream-chunk` 做 `animation: streamChunkIn .62s cubic-bezier(.22,.8,.24,1) both`；`@keyframes streamChunkIn { from {opacity:.26} to {opacity:1} }`。只动画 opacity（不做 transform/layout），已有 chunk 的动画结束后保持 opacity 1；新 delta 才新建 chunk 从 .26 淡入
- 思考 `thinkText.appendData(text)` 路径原样保留，没有 `.stream-chunk` class；最终定稿仍只在流式结束/换轮时 `bubble.innerHTML = buildThink(...) + window.md(text)` 一次，再 `enhanceCode`
- `prefers-reduced-motion: reduce` 显式 `animation:none; opacity:1` 覆盖；`tests/test_chat_stream_ui.py::StreamingAnswerFadeTest` 守住新增/旧节点不动/思考不淡入/reduced-motion 四条
- 浏览器 DOM 模拟验证：`animationName=streamChunkIn`, duration .62s；首 chunk start opacity .26 → 700ms 后 1；追加第二 chunk 后首 chunk oldAfterAppend=1、oldMid=1、firstStillSame=true；第二 chunk start .26 → mid .8246 → end 1。以此对照 Strata docs/VERIFICATION §7 的教训（旧 `renderMessages()` 每次 `innerHTML` 重置导致 `.msg` 入场动画每个增量重播）

### 多模型常驻时的全局外观

`[pool] enabled` 打开（多模型同时常驻）时，聊天页的**全局主题色/强调色强制使用
设置里的默认值**，模型卡只保留自己的聊天背景图——否则界面会跟着「当前模型」变色，
和「全局外观」的语义冲突。判断来自 `/api/state` 的 `pool.enabled`（聊天页每 20 秒 /
窗口聚焦时刷新），逻辑在 `skins.js` 的 `tick()`。

### 任务队列（提前布置）

AI 还在回答时，操作者继续输入并点发送（或 Ctrl+Enter）不会开新请求，而是把这条消息**排进队列**；
本轮正常结束后自动按顺序发出下一条，直到队列空。

- 队列存在会话里（`conv.queue`，`panelsess` 的 `_META_KEYS` 会一并持久化），刷新/切会话不丢；
  暂停状态存 `conv.queuePaused`（同样在 `_META_KEYS`），刷新后不会偷偷恢复自动发送
- 忙碌时发送按钮文字变成「排队」，输入框始终可编辑；附件暂不支持排队（会提示）
- 点「停止」只中止当前这一轮，并把队列**暂停**（不自动发下一条；半截回答按「中断」规则落库，
  见下）；点队列栏的 ▶ 继续。硬刷新接回的后台回合到达终态时仍走 `queueAfterTurn`，暂停标记保留
- 队列是纯前端的：不新增接口，后端只当普通会话字段存

### 会话级并发、切换与滚动

- 浏览器用会话 id 维护 `streams` 表；切换工作区/会话/新建会话**不中止**正在回答的流，旧会话
  线程整体摘下缓存，切回时原样挂回（实时气泡不重建）。列表上的转圈是「该会话有模型在执行」。
- 发送准入：当前会话已在回答 → 排队；别的会话在回答时，单模型/同一模型/未加载模型只拦截发送
  （打字与草稿保留）；常驻池里多个实例都在跑且所选模型不同，则允许并发。后端
  `runtime.server_base_for(view)` 按会话模型路由到对应常驻端口。
- 流式跟随滚动只在操作者仍贴着底部时生效；往上翻就停止跟随，回答结束后也不会把正在读旧
  内容的视口拉走。直接回答和工具任务都遵循同一规则。

### 中断、删除与提问底栏

- 操作者点「停止」（显式调用 `/api/agent/cancel`），或上游模型半路断开时，已经生成的内容不再丢弃：落一条
  `role: "assistant", interrupted: true` 的消息，`content`/`reasoning` 是半截内容，
  `meta` 照样带用量；气泡里显示「（操作者中断了这一轮）」/「（生成中断，回答不完整）」
- 回传给模型时（`toApiMessage`）会在这条消息后面补“这一轮被中断、回答没写完”，
  模型不会再面对“两条连续 user 消息”而答错目标
- 对应的提问消息会被标 `interrupted: true`（断线时前端也会按「下一条 assistant 是
  interrupted/failed」推导）；这一轮提问的底栏在「发出时间 + 复制」之外多一个「删除这条提问」，
  平时不显示。最后一轮回答底栏另有「删除本轮」（删最后一条提问起的整轮）
- 删除走 `POST /api/agent/delete`：带 `index` 时删该提问起的**整轮到下一条 user 之前**
  （提问 + 回答/半截回答 + 思考 + 中间工具往返 + 中断/失败占位），不带 `index` 时删最后一条
  提问起的整轮；不会越过下一条 user，也不会留下孤儿回答（B-04）
- 提问消息的 `at` 是**实际发出去/被模型收到**的时间；排队任务在出队发送时才记录，
  所以显示的是真正开始执行的时间而不是排队时间
- **订阅断开不再等于停止**：刷新/关页/网络断开只是退订，后台回合继续；半截回答只在取消或上游异常时标 interrupted

### 后台回合、刷新续传与等待状态（2026-12-22）

- **服务端后台回合**：`panel/agent/runs.py` 的登记表把一次 `/api/agent/stream` 变成受管后台线程（上限 8 个活跃回合；同一会话同时只允许一个）。`run_turn` 产出的事件按顺序进内存缓冲，HTTP/SSE 只是读者。结束时 `_SessionSink` 正常落库；终态回合短暂保留（120 秒、最多 8 个）用于「刚结束、页面刚好重连」的竞态。
- **API**：`/api/agent/runs` 列出活跃回合（conv/turn_id/model/started_at）；`/api/agent/attach` 以 `{conv, turn_id, since}` 订阅已有回合——先重放缓冲里 `since` 之后的事件，再继续跟随；`/api/agent/cancel` 是停止入口（幂等，可带 turn_id 防误停新回合）。原来由 SSE 断线探测触发的 `signal.abort("客户端断开")` 已移除；只有显式取消或上游异常会终止 loop。开流前的校验错误仍走原 4xx/5xx JSON；开始 SSE 后的异常仍补 `error + turn.finished(error)`。
- **聊天页重连**：`agent-client.js::followAgentTurn` 记录已收到的顶层事件数，连接意外结束/网络错误时改打 `/api/agent/attach` 用 `since` 续订，直到 `turn.finished`。`agent-runs.js` 启动时查 `/api/agent/runs`：先把非当前会话的活跃回合登记为只读忙碌占位（`core.js` 的 `streamForConv` 会回落到它，侧栏仍显示转圈/队列不重复发）；当前会话真正 attach 前先移除 `/api/sessions` 已画的当前轮部分落库尾部（保留到最后一条 user），再用 `agentSend({attach})` 从 0 重放事件重建实时气泡。切换会话后 `renderAll → agentAfterRender` 自动接上对应的远程回合；轮询发现后台回合结束会重新 `loadState`。重放期间 `.stream-raw`/`.turn-pending` 照常恢复，工具审批/提问事件也会重放回可操作卡片（票据仍受原 TTL 约束）。
- **软刷新（A）**：Windows `MainForm.ReloadCurrent()` 在聊天页已加载时发送 `{"type":"soft-refresh"}` WebMessage；Linux `tlh_shell.py` 对聊天页执行 `window.tlhSoftRefresh()`（控制台仍是整页 reload）。`soft-refresh.js` 只重取 `/api/state`、工具、模型卡外观、同步运行回合，并 toast「界面数据已刷新」——不重建文档、不关闭设置弹窗、不切断 SSE。设置弹窗打开时 `renderAll` 跳过 `fillSettings()`，所以后台 409 重载/软刷新都不会覆盖未保存草稿。
- **真实硬刷新**：浏览器 F5/重新加载/关页再开时，旧页的 fetch 会话消失，但服务端后台线程继续；新页 `loadState` 后由 `agent-runs.js` 自动重新 attach 并继续显示，最终消息正常落库。
- **等待状态提示**：`agent-status.js` 在 assistant 气泡里维护一个 `role=status` 节点（`chat-refresh.css` 的 `.turn-pending` + 三点动画，reduced-motion 关闭动画）：发送后「正在准备请求…」→ `turn.started` 后「正在处理上下文（Prefill）…」→ 仅收到 `tool.call` 还没有正文/思考时「正在调用工具：{name}…」→ `tool.result` 后等待下一轮时「正在继续生成回答…」；关闭流式传输时首字到达后持续显示「正在生成回答…」。正文/思考首字、错误、停止/完成时都会清除，不会让占位与正文叠加。
- 回归：`tests/test_agent_turns.py`（登记表重放/容量/取消/过期）、`tests/test_api_agent_http.py::RefreshResumeContractCase`（真 HTTP 断线不中止/attach 重放/显式取消）、`tests/test_browser_sse_smoke.py` 的 `prefill`、`soft-refresh`、`hard-reload`、`approval-status` 场景、`tests/test_agent_refresh_resume.py` 静态守卫、`tests/js/agent_client.test.cjs` 续订游标；旧「断线即 interrupted」用例已改为新契约。

### 控制台两栏工作台（2026-12-22 大改版）

- **结构**（`panel/ui.html`）：仍保留全部既有控件 id / classic script 绑定 / 保存接口，只重排 DOM 与新增分组边界。当前左栏 = `modelsCard → statusGroup(statusCard + testCard) → lookCard → orchestrationOpsGroup(编排详情与续跑) → orchestrationStatusGroup(Agent 编排状态) → modelHarnessGroup(信任/工具面/权限/运行预算/迁移等) → harnessGroup(requestCard + resourceStatusGroup + sandboxCard)`；右栏 = `applyBar → paramsCard → filesCard`；`diagGroup` 诊断全宽放最后。两个编排分组都在两个 harness 分组上方，且默认折叠；控制台不提供 TLH 更新入口。
- **参数模块**：`paramSwitches`（`.switch-grid` 的 `.switch-cell`：fa/contBatching/noKvOffload/noOpOffload/mlock/noMmap，以及 MoE 的 cpuMoe）、`paramSelects`（ctk/ctv）、`paramNumerics`（ngl/ctx/sThinkMax/threads,parallel,threadsBatch/batchSize,ubatchSize，以及 MoE nCpuMoe/moeCacheMib/moeCacheCpuShare）→ `advancedStartup`（默认装 MoE 字段，非 MoE 模型时显示）→ 分割线 → `paramSampling`（`.sampling-main` 固定 6 项 sTemp/sTopP/sTopK/sMinP/sPres/sRep；其余采样全在同卡后一个 `details.advanced` 里）→ 分割线 → `paramExtra`（extraArgs）。`render-form.js::arrangeModelSpecificFields(m)` 在 `fillFormValues` 末尾按 `m.experts>0` 把 `#moeSwitchField`/`#moeNumericField` 节点在 `#switchFields`/`#numericFields` 与 `#advancedStartupFields` 间移动（同一 DOM 节点，无重复 id），并切换 `#advancedStartup.hidden`。其他模型条件项沿用此模式。
- **文件模块**：`filesCard` 拥有 `modelFileItem`（模型文件 + 自动发现）、`mmprojItem`（mmprojFile + vision 开关/visionHint + btnAutoMmproj/保存投影）、`mtpItem`（草稿头：mtp 开关 + draftType/draftTypeHint + mtpModel + mtpHint/mtpVramHint + draftThreads/draftThreadsBatch/draftNMax/draftNMin）、`engramItem`（engramMode/engramPath/清空/保存/engramStatus）。草稿头合并为一套开关（`mtp`，旧键名）+ 类型（`#draftType` / `draft_type`）+ 共享文件（`mtp_model`，旧键名）：MTP 可留空（内置头）或选独立文件，DSpark 必须选 `.gguf` 草稿头；文件（浏览/自动发现/手填）名字含 `dspark` 时自动切到 DSpark；切换类型/识别文件时，若 `draftNMax` 未被手动改过则自动带出默认（MTP 2；DSpark 读 block size 否则 7），手动改过则保留输入；`mtpHint` / `draftTypeHint` 按当前类型与文件状态更新，`mtpVramHint` 用通用「草稿头」文案。Engram 的内置优先、外置覆盖语义与启动器代码不变；视觉仅认真实 mmproj，不做内置探测。
- **harness 功能（全局）**：`<details id="harnessGroup">` 默认关闭（无 open），`summary.group-head` 含 `#harnessNet/#harnessSum/#harnessRounds`（`render-form.js::refreshHarnessSummary`，`render.js::refresh` 每次轮询调用）与 `#harnessSandbox`（`sandbox.js::sandboxSummary` 在 `/api/sandbox` 响应里更新）；展开后含 `requestCard`（web/summary/`maxRoundsRow`）与 `sandboxCard`。`trustCard` 不再有 maxRoundsRow。
- **调参参考**：UI `#tipsCard/#tipsList/#tipsMeta` 全部删除，`renderTips/refreshTips` 是空入口、不再请求 `/api/tuning-reference`。2026-12-23 审计后 `render-status.js` 连不再渲染的 `TIP_TEXT/TIP_META` 旧数据也删除，`i18n-en.js`/`i18n-advice.js` 清理只由它存活的词条；`/api/tuning-reference` 后端接口保留供兼容调用。
- **think_max_tok 自动保存**：`render-form.js::saveThinkMax(role,rawValue)` 沿用 `POST /api/model/request-params {model,think_max_tok}`，`sThinkMax` input 900ms 防抖 / blur / Enter 触发；成功后只在同一模型仍选中时更新 `#thinkMaxHint` 为「已自动保存 · {time}；应用并重启模型后生效」；值域 0–65536 校验失败提示未保存；无 `sThinkMaxSave` 按钮，`actions.js` 旧 handler 已删。`fillForm()` 不覆盖该自动保存项的值以外的其它草稿（`renderFormTexts` 只重绘文案）。它仍是要 `--reasoning-budget`/应用并重启才生效的启动参数，不自动重启。
- **切卡 dirty 保护**：`render-form.js::formDirtySnapshot/captureFormBaseline/isFormDirty` 只比较 `#paramsCard,#filesCard` 内需「应用并重启」的输入/选择框（排除 `sThinkMax` 和个性化自动保存项），`fillForm()` 末尾重置基线；`state.applyNote==="recommend"` 也算未应用。`actions-pool.js` 点另一张 `.model` 卡时先 `!window.confirm(T("当前模型有尚未应用并重启的修改。切换会丢弃这些修改，仍要切换吗？"))` 则 return，不切、不自动保存/重启；dirty 判断对旧单元测试的 DOM stub 做了 `querySelectorAll/appendChild/classList` 防护。
- **CSS**：`panel/assets/ui-console.css`（2026-12-23 从 `ui.css` 尾部原样拆出，`ui.html` 在 `ui.css` 之后加载）里的 `2026-12-22 console workspace redesign` 区块：最大宽 1480、两栏 `minmax(340px,.82fr) minmax(0,1.18fr)`、1120px 以下单列；粘性 `.action-bar`；`.param-section/.param-title/.param-divider/.param-grid.two`（数值两列，720px 以下单列）；`.switch-grid/.switch-cell`；`details.advanced` 统一样式；`.file-item/.file-head/.file-subgrid` 文件行；`details.harness-group` 折叠摘要与 caret；更轻的卡片阴影。未改主题变量，深浅色跟随原 palette。
- **守卫/回归**：`tests/test_console_groups.py`（两栏归属/顺序/边界/6采样/高级采样/MTP位置/MoE初始高级/折叠/prompt位置）、`tests/test_console_redesign.py`（删tips无网络、think自动保存、切卡confirm源码顺序、harness摘要更新）、`tests/test_launch_card_split.py`、`tests/test_sandbox_ui.py`、`tests/test_think_max_tok.py`等更新。真实无头 Edge 新 `console-redesign` 模式（`scripts/dev/browser_sse_smoke.mjs`，`tests/test_browser_sse_smoke.py::test_18...`）：1500×1000 临时面板 `/` 实测无横向溢出、左右并排坐标、左四块/右四块顺序、harness 默认折叠且摘要由真实 state/sandbox 更新、6 个直接开关与 6 个采样输入、MoE/非MoE 节点搬移、think_max 输入→900ms→拦截到真实 POST body `{model:"base",think_max_tok:321}` 且提示“已自动保存…应用并重启模型后生效”、自动保存项不 dirty、ctx 改动 dirty、fillForm 重置；无页面 errors。截图可临时 `--screenshot <png>`（仅测试辅助）。

### 控制台改版二次细化（2026-12-22）：模型卡去重 / 就地改名 / 问号圈

- `render.js::renderModels` 顶部名称改为 `m.display_name || m.label`（此前只看 `m.label`，改名不改卡面）；重绘签加入 `label/display_name`。删除下方 `.m-alias` 重复行；`复制`（模型 ID）和新增 `改名` 入口移到 `.m-top-actions`，紧挨 quant 徽章；卡片不再出现两遍名字。`actions-pool.js` 委托 `[data-rename]`：`window.prompt(T("给「{label}」改名（留空恢复默认显示名）"), m.display_name||"")` → `POST /api/model-name {role,name}` → toast → `#modelList.dataset.sig=""` + `refresh()`（让 `renderModels` 重建）→ selected 卡同步 `#sModelName`、`renderFormTextsFromState`；`#editModelName` 也改成优先 `display_name`。错误走既有 `保存失败：{msg}` toast。原个性化设置里的 `#sModelName` 自动保存入口保留。（2026-12-28 最终修正：卡面/右栏/入口恢复用卡自己的 `label` 与「聊天显示名」，`display_name` 只留气泡头像旁名字行；见下一节。）
- **注释收成问号圈**：`panel/ui.html` 把 35 个静态说明 `.hint`/`.trust-note`（卡片/分组说明、参数提示、文件/采样/额外参数/联网备选/沙盒说明/审计说明、maxRounds 解释等）改成 `<span class="help-dot" role="button" tabindex="0" aria-expanded="false" title="完整说明" data-i18n-title="完整说明">?</span>`。`data-i18n-title` 让共享 I18N 在切换语言时翻译浮层文本；`aria-label`/`?` 保持小圆形图标。`trustToolsHint`/`samplingHint` 这类 JS 会写说明的也改成 help-dot：trust.js / render-form.js 改设 `.title`，不再写 textContent。保存结果、autosave 状态、当前模型/运行状态、错误、计算后的 hint 等动态状态仍直接显示（`applyNote/thinkMaxHint/visionHint/mtpHint/draftTypeHint/engramStatus/promptHint/trustWho/tierLine/...`）。
- `tooltip.js` 保留原 hover `[title]/[data-tip]` 主题化浮层，并增加点击固定的 `.help-dot`：捕获阶段 click 阻止 summary/label 触发，`togglePinned` 展开/收起，`aria-expanded` 同步；Enter/Space 键盘可开，Esc、点外面或再次点击关闭；hover hide 不关闭 pinned；`busy` 等状态动态文本不受影响。`.tip` 改为可换行（max-width 380px、圆角12、line-height1.65）以显示长说明；`ui-console.css`（拆分前在 ui.css）含 `.help-dot` 小圆及 focus-visible、`.m-rename`/`.m-top-actions`、模型卡键盘焦点环与 `prefers-reduced-motion` 降级。聊天页 `web/assets/chat/tooltip.js` 对 `.help-dot` 提供同样的点击/Enter/Space 固定、再点/点外部/Esc 收起；固定说明的 Esc 只收起说明、不冒泡到设置弹窗，设置弹窗关闭时调用 `hideTooltip(true)` 清理。
- 测试：`tests/test_console_redesign.py` 新增去重/改名/help-dot 守卫；`test_browser_sse_smoke` 的 `console-redesign` 模式新增真实点击问号圈（打开 aria-expanded=true/tip 可见含说明，再点关闭）和真实 `/api/model-name` 改名（临时 base 假卡：旧名字→新名字、`.m-alias` 0、改名/复制入口存在、`sModelName` 同步），继续全绿。

### 修正（2026-12-27）：聊天显示名即时刷新 / loop 层数 / 开头 think 块折叠

- **显示名只改聊天气泡头像旁的名字行**：控制台 `panel/assets/ui/render.js::renderModels` 卡面用 `m.label`（重绘签名移除 `display_name`）；`render-form.js::#editModelName` 用 `m.label || m.alias || m.role`；`actions-pool.js` 改名 prompt 的 `{label}` 用 `m.label`；入口文案为「聊天显示名」。聊天页：`render-msg.js::nameFor()` 仍读 `cfgNames`（display_name）但只被 `addRow()` 的 `.name` 与头像 title 使用；`settings.js::modelCatalog.label` 保持真实模型名 `m.label || m.alias`；新增 `modelNameFor()` 供 `renderSidebar::renderSideStatus()` 的侧栏状态标题与 `events-model.js` 的 toast/未载入提示使用；**顶部模型下拉（`#model`）显示模型 id `c.id`**，`render.js` 的选项文本与 `modelListSignature` 都不含 `cfgNames`/`display_name`（pool 兜底路径同），改显示名不重建下拉、不把下拉变成「Qwen」。`web/assets/chat/settings.js::loadPanelDefaults` 记录上一轮 `cfgNames` + `modelCatalog` 的 `[id,label]` 签名，首轮加载后若名字口径变化，调用 `renderChat({ noScroll: true })` 重绘气泡名字行并刷新 `renderSideStatus()`；不调用 `connect()`；未变化不重绘，流式回答中由 `renderChat` busy 守卫跳过、收尾重绘按新名。`/api/model-name` / sidecar `display_name` 存储未改；本轮早先「让控制台卡面/右栏跟着显示名变」和「显示名只改卡面」的两次尝试都已回退。
- **loop 模型的有效层数**：`core/gguf.py::gguf_meta` 读 `*.num_loops`、`*.loop.start/end/count` 后按 llama.cpp `hparams.n_layer()` 同口径展开：Nanbeige 整栈 `block_count × num_loops`（22 × 2 = 44）；Inkling 只重复核心段 `[loop.start, loop.end)`（24 + (18-6) × (3-1) = 48）。`layers` 与 `heads_kv_layers` / `sliding_window_pattern` 按访问顺序展开，`layer_count()` / KV 估算 / 满层 ngl / MoE 候选 / 调参器都因此拿到有效层数。恶意/损坏布局（次数/层数超限、起止非法）不展开，不按元数据分配超大数组。
- **content 里的开头 `<think>` 块**：`panel/agent/thinktags.py::LeadThinkSplitter` 在 `HttpTransport.stream()` 中把 `content` 最开头的 `<think>…</think>` 折成 `reasoning` 增量，随后正文仍走 `content`。只认开头（正文中间出现的标签原样保留），支持标签跨 SSE 分片与大小写，流结束会 flush 半截标签；上游已给 `reasoning_content` 时不做内联拆分；`_deltas()` 仍是纯函数，拆分只在 `stream()` 里做。
- 测试：新增 `tests/test_loop_models.py`、`tests/test_think_tags.py`、`tests/js/chat_display_name_refresh.test.cjs`（首轮不重绘、名字未变不重绘、display_name 改/清空与 label 变化触发 `renderChat({noScroll:true})` + `renderSideStatus`、connect=0、仅 trust 变化不重绘；modelCatalog.label 保持真实名）、`chat_model_poll.test.cjs`（下拉文本为 c.id、显示名不进签名）、`test_chat_agent_render_js.py`（nameFor 只服务气泡、modelNameFor 用于侧栏/toast）。真机实测：Nanbeige4.2-3B-Q8_0 在 llama.cpp b13721 报 `n_layer=44`、KV 512 cells f16 = 88 MiB；Inkling-2-Mini 报 `n_layer=48`、KV 512 cells f16 = 96 MiB；Nanbeige `/v1/chat/completions` 流的 `delta.content` 以 `<think>` 开头，经 `HttpTransport` 后 261 字进 reasoning、正文只剩 `\n\n5`。

### 聊天设置四模块标签页 + 全局默认背景（2026-12-23 初版，2027-01-02 收紧）

- 设置弹窗模板（`web/assets/chat/settings-markup.js` 的 `window.SETTINGS_MARKUP`，`events-settings.js` 负责 `setMask.innerHTML = SETTINGS_MARKUP` 与全部事件绑定）保留四张 `.set-mod` 模块（全部旧控件 id）：`#setPersonal` 个性化、`#setFiles` 文件选取、`#setDisplay` 显示设置、`#setHarness` harness设置。2027-01-02 起弹窗恢复 560px 原宽 / 86vh 上限；共享 `panel/assets/ui/settings-tabs.js`（由聊天 `main.js` 在 `events-settings.js` 前导入，`events-settings.js` 调用 `TLHSettingsTabs.init(setMask)`）动态生成顶部标签页、ARIA 与隐藏状态，切换时保存/恢复各标签自己的滚动位置；`panel/assets/ui/settings-tabs.css` 提供标签/独立滚动布局与问号圆框 `.help-dot` 样式。模板本身保留四模块静态兜底，不写静态标签；非关键的设置说明改用 `title` + `data-i18n-title` 收进字段标题旁问号圆框（悬停显示完整说明；点击或聚焦后按 Enter/Space 可固定，再点、点外部或 Esc 收起；问号共用属性 `HD` 与读屏名 `I18N.t("说明")` 在 `settings-markup.js` 顶部生成，固定说明的 Esc 不与设置弹窗冲突，弹窗关闭时清理），buildSystem 完全接管安全警告与动态状态/错误仍直接可见。控制台同类静态提示也收进可点击固定的 `.help-dot`（migration/MCP/trust matrix/资源容量配置/编排标题等），重复的 MCP 保存提醒已删除。
- **全局默认背景**：`DEF_SETTINGS.background=""`（`core.js`）存 rev（非 data URL）；`syncSkinCfg` 把 `background` 放入 `window.__skinCfg`。`skins.js::tick` 的 `imageUrl` 优先级：`custom.bg`（当前模型卡的 modelLook 背景 URL）→ `cfg.background`（`/api/model-background?role=__default__&rev=<rev>`）→ 空（主题渐变）；`window.__hasModelBackground` 同时覆盖全局默认背景，因此欢迎空态磨砂/自适应字色都走既有路径。
- 后端复用 `panel/core/modellook.py` sidecar：新增 `DEFAULT_BACKGROUND_ROLE="__default__"`；同一个 `save_background/clear_background/background_bytes/public_entry/background_rev` 校验（data URL ≤1.5M、同目录原子写）。`state_look()` 跳过 `__` 开头保留键，所以全局背景不会出现在 `/api/model-look` 的模型卡 entries/aliases，不会误覆盖某张卡；`/api/model-background?role=__default__` 能读到字节。未加新路由/未改启动器。
- 设置 UI：`settings.js::fillSettings` 根据 `state.settings.background` 显示 `#sBgImage` 缩略图/隐藏与 `#sBgHint`（已设置自定义背景/未设置：使用主题渐变）；`events-settings.js` 的 `resizeBackgroundToDataUrl(file)`（FileReader→Image→canvas 最宽1920 JPEG .82）→ `POST /api/model-background {role:"__default__",background:dataUrl}` → `state.settings.background=j.look.bg` → `syncSkinCfg()` 即时预览 → `settings.js::updateDefaultBackgroundUI()`（只刷新背景预览/状态，**不整表 fillSettings**，保留设置弹窗里其它未保存草稿）/toast「背景图已更新」；清除按钮 POST `{role:"__default__",clear:true}` → 清 settings.background → sync/`updateDefaultBackgroundUI()`/toast「已清除背景图」；上传/清除的失败只写 `#sBgHint`。保存按钮仍保存整套 state.settings（含 background rev）；恢复默认时若曾有全局背景会异步 POST 清 sidecar，并重置 settings（模型卡自己的背景不动）。
- 控制台 `render-look.js` 的 `defaultLook` 增读 `/api/sessions settings.background`：模型卡无背景时 `#bgHint` 显示「跟随设置里的默认背景」而不是「不显示默认渐变」（新增 panel i18n-en 翻译）。
- 控制台 `harness 功能（模型卡）` 位于左栏两个编排分组下方，默认折叠，头部显示信任/工具/权限/轮次摘要；内部分为信任等级、工具模式、工具面、权限、运行预算。T1–T4 与自定义信任、每卡轮次均由此处配置。
- 测试：`tests/test_chat_settings_modules.py`（四模块标题/顺序/字段归属、560px 标签页布局、`panel/assets/ui/settings-tabs.*` 独立滚动与加载、背景优先级/上传清除角色，以及问号圆框共用的 `HD` 键盘/ARIA 属性、tooltip 固定/关闭清理静态守卫）、`tests/js/chat_help_pin.test.cjs`（真实 `web/assets/chat/tooltip.js`：hover 保留、点击/Enter/Space 固定、再点/点外部/Esc 收起、固定说明的 Esc 不冒泡到设置弹窗、`hideTooltip(true)` 清理固定）、`tests/test_model_look.py` 增默认角色不入 entries；`tests/test_console_redesign.py` 增 trustLine 问号圈守卫；`test_browser_sse_smoke.py::test_19_settings_four_modules_and_global_background_in_real_browser`（1600×1000 真无头 Edge /chat 临时面板：弹窗约 560px、86vh 上限、四标签页切换/各面板独立滚动并保留滚动位置、无横向溢出；真实上传1×1 PNG→rev写入 settings/__skinCfg/预览 URL，默认背景 skin URL 生效，模型卡 themeCfg bg 覆盖，清模型覆盖恢复全局；点清除后 settings/rev/预览/背景 class 全清、回到主题渐变；无 errors）。`test_browser_sse_smoke` 的 console-redesign 真浏览器还验证 help-dot 点击、模型卡改名。

### Prefill 实时进度条 + Markdown 表格竖线（2026-12-23）

- **上游请求**：`panel/agent/loop.py::_payload` 在流式请求里固定发 `"return_progress": True`（llama.cpp server 的选项：只在 stream 的空 delta chunk 上附带 `prompt_progress`）；不影响 `stream_options.include_usage` / tools / messages。
- **解析**：`transport.parse_line` 增 `"progress"`，`_progress_of(payload)` 规范化 `prompt_progress` 的 `total/cache/processed/time_ms`：total 必须是正有限数；cache/processed 夹到 0..total，processed<cache 时按 cache（此前缀已处理）；time_ms 非负浮点。无效/缺失进度为 None；旧的 delta/tool/usage 路径不受影响。`_deltas(parsed)` 现在先 yield `PromptProgress` 再 yield 原有正文/思考 `MessageDelta`。
- **事件协议**：`agent/events.py` 新增 `PromptProgress(Event)`，`TYPE="prompt.progress"`，编码字段 `{type,total,cache,processed,time_ms}`；非终止可多次，`validate()` 接受并在 total<=0/负数时报 ProtocolError，Builder 增 `progress(total,cache,processed,time_ms)`（guard：started 后才能发、finished/error 后不能发）。`loop._stream_round` 识别 `PromptProgress` 并原样通过 `t.builder.progress(...)` 发出（不 mark_first、不改正文/usage/timing）；现有事件 store/resume 自动包含这些事件。
- **前端**：`agent-render.js::planAgentEvent` 增 `prompt.progress → {kind:"prefill",total,cache,processed,timeMs}`；`agentSend` 的 onEvent action 循环遇 `prefill` 调 `window.setTurnPending(bubble,"context",null,action)`。`agent-status.js::setTurnPending(bubble,kind,name,progress)`：等待状态仍一个 `.turn-pending[role=status]`，在文字后加 `.turn-pending-progress`（`.turn-pending-bar[role=progressbar][aria-valuemin/aria-valuemax/aria-valuenow/aria-valuetext]` + `.turn-pending-pct`）；仅 kind==context 显示，宽度/百分比按 `processed/total*100` 夹0..100四舍五入；进入 context 时从0%起，只有收到上游有效进度才更新数字；切到 tool/continue/generating 隐藏，首字/clear 整个状态移除。无进度事件时仍显示0%文字条（不声称已有进度），旧上游兼容。
- **CSS**：`web/assets/chat-layout.css` 末尾 `prefill progress` 区块：`.turn-pending` flex-wrap、`.turn-pending-progress` inline-flex 自适应 150–280px、`.turn-pending-bar` 6px圆角轨道 accent渐变填充、`.turn-pending-pct` tabular-nums、reduced-motion 关闭 transition。i18n 新 `Prefill 进度`。原 chat-refresh 的 pending dots 样式保留。
- **表格竖线**：`web/assets/chat-refresh.css` 把 `.bub table th, .bub table td` 的 `border-right` 设为 `1px solid var(--accent)`，`.bub table th:last-child, .bub table td:last-child {border-right:0}`。横线（表头线/行间线）、外框和 `.table-scroll` 宽表滚动不动；自定义背景的实色岛复位仍覆盖 `table th`。
- **测试**：新 `tests/test_agent_progress.py`（解析/规范化/事件schema/Builder/validate/loop payload return_progress&转发/status UI与CSS源码/表格竖线源码）；`tests/js/agent_render.test.cjs` 增 prompt.progress planner 断言；`test_browser_sse_smoke.py::test_20_prefill_progress_bar_shows_real_percentages_then_gives_way_to_answer`（`prefill-progress` 真 Edge 场景：临时上游在空 delta chunk 附图内 `prompt_progress` total1000/processed400→800，延迟0.5；DOM 捕获 40%→80% 时进度条宽度、pct文本、role=progressbar、aria-valuenow/valuetext 全匹配，首字后 pending+进度条一起消失、答案正常）。现有 prefill 无进度场景仍通过。

### 前端模块化与加载

- 对话页 `web/chat.html` 现在只保留 3 个脚本标签：`<head>` 里同步执行的 `theme-boot.js`（首屏配色，经典脚本）、
  第三方 `vendor/katex/katex.min.js`（经典脚本）、以及唯一的 `type="module"` 入口 `/assets/chat/main.js`。
  原先把 31 个 `<script>` 平铺在 HTML 里、靠标签顺序维系依赖的方式已收口。
- `web/assets/chat/main.js` 只包含副作用 `import`，是对话页依赖顺序的唯一来源；新增或调整模块只改这里。
  叶子模块仍是 classic IIFE + 显式 `window` 导出清单，没有构建步骤、没有 `package.json`——同一份源码可直接
  被 Node `vm` 测试加载，浏览器按原生 ES module 图求值（`type="module"` 等价于 defer）。只有 `main.js` 是
  module 入口；`events-input.js` 的 `fence` 是模块内部函数，不再向 `window` 导出（`window.fence` 是浏览器只读内置属性）。
- 守卫在 `tests/test_frontend_modules.py`：解析 `main.js` 的 import 图检查每个模块已被加载、无跨文件导出重名、
  叶子模块 IIFE + 导出清单、import 目标存在、关键顺序、同步覆盖；`tests/_chat_assets.py` 是共用的加载顺序解析器。
- 大文件拆分（2026-12-19，行为不变）：
  - 前端：`web/assets/chat/core.js` 保留状态/流登记/主题外观/网络/基础工具；弹窗、文件夹选择、头像缩放
    移到 `dialogs.js`。
  - 精调：`panel/core/tuner.py` 1650 行拆为门面（`tuner.py`）+ `tuner_types`（常量/异常）、`tuner_metrics`
    （探针/指标/duel）、`tuner_search`（参数/候选/搜索）、`tuner_conf`（临时配置/进程参数/闸门）、
    `tuner_session`（候选会话）、`tuner_runner`（Tuner 状态机）。
  - 沙箱：`panel/core/sandbox/win.py` 1547 行拆为门面（`win.py`）+ `win_api`（Win32 绑定/句柄）、`win_alias`
    （junction）、`win_profiles`（profile 状态账本）、`win_cleanup`（回收）。
  - 其它：`tools.py` → `tools_catalog.py`（静态目录）；`modelcards_build.py` → `modelcards_thinking.py`；
    `panelsess.py` → `panelsess_cfg.py`；`tuning.py` → `tuning_apply.py`；`loop.py` → `loop_finalize.py`；
    `api/post_models.py` → `post_models_cards/meta/params.py`；`api/post_sys.py` → `post_sys_files.py`。
  - 原模块仍是门面：`from core.tuner import ...`、`from tools import ...`、`post_models.ROUTES` 等旧导入点与
    `ROUTES` 形状不变，名字显式 re-export；`mock.patch` 指向真正拥有符号的实现模块。
- **大文件拆分（2026-12-23 全量审计）**：拆分后除纯页面标记 `panel/ui.html` 外，生产源码 / 前端 JS / 样式 / 脚本 /
  测试全部 ≤600 行；`tests/test_module_sizes.py` 守这条线（`panel/ui.html` 是唯一登记例外：单页标记、无内联
  脚本/样式，拆它需要模板拼接/构建步骤）。拆分保持行为/导出/加载顺序不变，`main.js` 与 `panel/ui.html` 仍是
  两个页面依赖顺序的唯一来源。
  - 聊天页 JS：`core.js` → `markdown.js`（Markdown/数学/思考块，导出 `md` 等 9 名）；`render-msg.js` →
    `render-meta.js`（图标/复制/中断与失败标注/meta/enhanceCode/toApiMessage）；`events-settings.js` →
    `settings-markup.js`（设置弹窗模板 `window.SETTINGS_MARKUP`）。`main.js` 顺序：core → markdown → … →
    render-meta → render-msg → … → settings-markup → events-settings。
  - 控制台：`render-card.js` → `render-card-trust.js`（新建卡信任/工具档位自动判定 `initNewCardTrust`）；
    `ui.css` 尾部 redesign/help-dot/focus/reduced-motion 区块 → `ui-console.css`（`ui.html` 在 `ui.css` 后加载）；
    `i18n-en.js` 后半 → `i18n-en-console.js`（`ui/i18n.js` 注册 `UI_I18N_EN` + `UI_I18N_EN_CONSOLE` 两份词表）。
  - Python 生产：`tools.py` → 门面 + `tools_common`（门面延迟引用）/`tools_fs`（文件类）/`tools_exec`
    （命令·系统·网络类）；`modelcards_build.py` → 门面 + `modelcards_roles`（槽位/角色）/`modelcards_fields`
    （身份/视觉/草稿头（MTP / DSpark / Eagle3）/Engram/采样/工具档位字段）；`agent/loop.py` → 编排 + `loop_messages.py`（消息形状/payload）
    + 新 `agent/http_support.py`（SSE/订阅/准入后截断/失败收尾）；`core/tuning.py` → `core/tuning_reference.py`
    （参考条目组装）+ `tuning_calc.card_parts_mb`；`core/panelsess.py` → `core/panelsess_io.py`（读重试/损坏备份/
    冲突异常）；新增 `core/webproxy.py`（web_fetch 渲染校验代理）、`core/background_limits.py`（后台任务终态上限/日志打开加固）、
    `core/grep_scan.py`（grep 子进程扫描+超时）；`tools_fs._tool_grep` 宿主路径改子进程（5s 硬超时）、worker 内进程内。
  - 浏览器冒烟脚手架：`scripts/dev/browser_sse_smoke.mjs` → 入口 + `smoke-lib/session/console/layout/settings/
    chat/chat-states/module.mjs`；`tests/test_browser_sse_smoke.py` 抽 `tests/_browser_smoke.py`。
  - 大测试拆分：`test_tuner` → +`test_tuner_search/conf/overview`；`test_agent_loop` → +`_timing/_abort/_limits`；
    `test_models` → +`test_models_cards`；`test_launcher_parity` → +`_cards/_switch`；`test_api_smoke` → +`_mutations`；
    `test_api_agent_http` → +`_contracts`；`console_dropdown.test.cjs` → +`console_dropdown_lifecycle.test.cjs`；
    公共夹具进 `tests/_*.py|.cjs` 私有 helper。审计回归测试集中在 `tests/test_audit_*_2026_12_23*.py` 与
    `tests/js/audit_*_2026_12_23.test.cjs`。
- 控制台 `panel/ui.html` 仍按 classic `<script>` 顺序加载（24 个；`tests/_console.py` 的合并读取 helper 与
  `tests/test_frontend_modules.py` 守顺序/重名/同步），本次未迁移 module 入口；`panel/ui.html` 纯标记
  （无内联脚本/样式）是行数守卫的唯一例外。后续去全局化可沿用对话页的 module 入口模式逐页改造。

### 2026-12-23 全量审计修复摘要（行为级）

- **web_fetch 渲染 SSRF**：新增 `panel/core/webproxy.py`（本地校验代理）。`render_html` 让 Edge 全部 HTTP(S) 请求
  （含 meta refresh / 子资源 / 重定向）经 `--proxy-server` 走代理；代理逐请求按 `core.net` 同一套规则解析并校验
  公网地址、连接时钉已校验 IP、拒绝回环/私网/保留地址，`--proxy-bypass-list=<-loopback>` 强制回环也走代理、
  `--disable-quic` 关 QUIC；`_render_fallback_allowed` 只在直连确实拿到过 2xx 非空内容时才允许浏览器渲染兜底。
  `search_snippets` 不再受旧 `[web] enabled` 门控（联网总开关已移除）。
- **审批弹窗**：`approveTool` 展示服务端 `verdict.reason` 与逐条 `verdict.risks` 标签；`danger/outside/risk`
  优先用服务端 verdict，缺字段时按 reason（越界/超限/强制）与 risks 推断——不再只靠前端词法重算。
- **`run_python` 并入 exec 类**：与 `run_command` 一样走 `tool-start`/`shell-run` 审计（写不进去拒绝执行）；
  `[shell] allow_commands` 非空时明确拒绝 `run_python`（白名单约束不了 Python 代码）；`risks` 扫描 `code` 并脱敏。
- **后台任务**：终态记录全局 32 / 每会话 10 上限（`core/background_limits.py`）；`_cleanup_old_dirs` 只删除
  TLH 自己命名且内容符合的日志目录；stop/manager 审计失败写 WARN 日志。
- **沙箱 profile 账本**：ACE 移除失败时保留状态记录待重试；`cleanup_stale` 合并注册表 TLH profile 对账；
  状态记录保存授权时的 panel 根；`test_sandbox_windows` 把授权目标指向临时克隆的 panel，不再改仓库/安装目录 ACL。
- **后端**：`/api/agent/run` 也走 `TurnRegistry`（同会话互斥 409、可 cancel/runs/attach）；regen 截断移到
  准入成功后（409/503/400 不再丢旧回答）；delete/summarize 遇活跃回合返回 409；会话消息文件损坏先备份
  `.corrupt-*` 并拒绝覆盖、瞬时读失败重试；`config`/`modellook` 原子替换带重试；取消信号传到已发出的
  `run_command`/`run_python`（宿主路径杀进程树，沙箱 worker 内执行后丢弃结果）；精调/推荐 layers 回退统一 32；
  `/api/pool*` 增加精调/JOB 忙守卫。
- **聊天前端**：首个事件前失败恢复输入/草稿/附件并让队列条目回队首；`/api/agent/runs` 页面可见时低频无条件对账；
  `mdCached` key 纳入 `showSpaces`；切会话重取审批状态；拖柄/轮次条 aria 随语言；设置/确认弹窗焦点管理；
  ask_user 实时卡片挂 `#thread`（不再被下一轮气泡 innerHTML 清掉）；`sReset` 清 llama 路径 dirty；发送启动锁防双击。
- **控制台前端**：切卡无条件回填高级采样（不泄漏上一张卡的 seed/mirostat）；自定义信任输入轮询不重建失焦；
  promote-base 后重填表单/`promptModel`；模型卡 `.m-pool`/`.m-del` 点击不穿透切卡；Engram/投影保存后刷新状态；
  异步 suggest 回包校验当前卡；模型卡键盘可达；help-dot/placeholder 英文补齐（`data-i18n-aria-label`）；
  `prefers-reduced-motion` 降级；清理 `TIP_TEXT/TIP_META` 死数据与 4 个控制台死词条，i18n 守卫收紧为精确匹配。
- 守卫：`tests/test_module_sizes.py`（≤600 行）；审计回归测试 `tests/test_audit_*_2026_12_23*.py`、
  `tests/js/audit_*_2026_12_23.test.cjs`；CI Node 20→22（浏览器 smoke 真正执行）、static ruff 阻断集补 `B`、
  `node --check` 覆盖 `.mjs/.cjs`。

#### 2026-12-23 第二轮：剩余审计项收口（行为不变的功能修复 + 安全加固）

- **`grep` ReDoS 硬超时**：新增 `panel/core/grep_scan.py`，`_tool_grep` 在宿主进程路径（非 sandbox worker）把扫描/匹配放到
  `python -I` 子进程并设 **5 秒硬超时**（`GREP_TIMEOUT`；超时 kill 并返回「正则匹配超时…灾难性回溯」`_err`）；
  沙箱 worker 内仍在 worker 进程内（由 worker 120 秒超时兜底）。正常 grep 输出/400KB/3000 文件/200 命中/隐藏
  `.tlh-sandbox-*`/符号链接防越界/GBK 全部不变。
- **审批 grant 随权限收窄失效**：`runtime.permission_note_for` 对比新旧 `toolsSig`（权限降级、工具集合移除、ask 变严、
  每工具限额调低）时 `approval.revoke(conv)`；升权/加工具/放宽不撤；`approval.check` 仅新增附加字段 `was_granted`。
- **HTTP 总时限**：`core/net.py` 的 `_pinned_exchange` 给 `http_request` 与 `web_fetch` 直连设 **60 秒总上限**
  （含响应头/响应体/重定向各跳；慢速滴流在时限内中止，超时抛 `HTTPTimeout(TimeoutError, ValueError)`「读取超时」，
  不返回半截内容；逐次 `timeout` 与截断/大小限制保留；走系统代理/trusted_local 的 urllib 路径仍只有逐次 socket 超时）。
- **请求守卫**：`httpbase._guard` 要求 `Host`（缺失/空 → 400；非本机 → 403）；带 `Sec-Fetch-Site: cross-site` 的跨站
  请求 → 403（无该头的 curl/脚本、`same-origin`/`same-site`/`none` 放行）；`/api/ping` 同样受 Host/Sec-Fetch-Site 约束。
- **后台日志目录加固**：`core/background_limits.py` 新增 `is_link_path`/`open_log_no_follow`/`remove_job_dir`：
  拒绝 symlink/junction 目录与日志、`O_NOFOLLOW`+`O_CREAT|O_EXCL` 打开并核对 fd/path 身份、最后才截断；
  `_cleanup_old_dirs`/`_prune_locked` 跳过链接目录；`cancel.flag` 写入同样加固。
- **sandbox profile 并发保护**：状态记录新增 `pid`/`created` 与本进程 `_CREATED_NAMES`；`cleanup_stale` 跳过
  本进程活跃 profile、其它存活 pid、600 秒内非本进程创建的 profile，以及注册表-only 且无时间信息的项（保守跳过，
  `cleanup_all` 兜底）；旧孤儿照清；不改既有清理语义。
- **小接口边界**：`transport._progress_of` 对 `total<1` 的小数不再产生 `total=0` 非法事件（忽略）；`/api/agent/attach`
  的 `since` 只接受缺省/非负 int/纯数字字符串（bool、float、list、非整数字符串 → 400）；`tuner_search._geomean`
  不再对生成器消费两次；删除零引用旧符号（`remember_tools_notice`、`emit_terminal`/`_emit_terminal`/`_sse_frame`、
  `KEEPALIVE_SERVICE`、`is_stale`、`_dumps`、`_PROBE_PREFIX`；`_replace_with_retry` 兼容垫片保留）。
- **C# 外壳**：`Program.OpenExternal` 增加 `Uri` 解析 + 协议白名单（http/https/mailto；其它拒绝并记日志、同协议 60s 节流）；
  8090 非 TLH 面板（`Foreign`/`Down`/`!panelReady`）时聊天页与内嵌/浮出控制台**不再 Navigate 外站**：聊天页等看门狗
  恢复后导航，控制台走既有 `RetryConsoleNavigateAsync` 探活后再导航；正常路径不变。
- **前端收尾**：FE-15 外观「即时预览」改为预览层（`window.__appearancePreview`；只改渲染不改 `state.settings`/不写 sidecar，
  关闭/Esc/遮罩还原，点保存才提交 accent/accentColor/背景 sidecar；上传/清除背景保持即时视觉预览、保存后生效）；
  FE-20 后台回合在别的会话完成时把该会话队列持久化标为 `queuePaused`（切回显示「已暂停」，仍不自动发）；
  width 拖柄 `aria-valuemin/max`；移动抽屉关闭 `inert`/`aria-hidden`；灯箱 `role=dialog`/Esc/焦点还原；`newModelCard`
  `role=dialog`/Esc；控制台 i18n 动态刷新补 `loadSandbox`/`renderTrustAuto`；删无效 `s.skin = draft.skin`。
- 注释/文档：按 DOC-24/25/26 清理近期注释里的对话式措辞、日期/审计编号/流水账、过期事实；`tests/test_bundle_budget.py`
  的逐日预算账本压缩为当前预算依据；USAGE/CONFIG/TOOLS 更新 grep 5 秒超时、60 秒总时限、Host/`Sec-Fetch-Site` 守卫、
  「只读档也可联网外发」的明确说明（SEC-06 保留现有设计，仅文档警示）。

#### 2026-12-23 复核问题清单修复（M1 / L1–L5 / I1–I3）+ 默认沙箱 L2

- **M1 会话权限/工作区权威收口**：`uiOnly` 快照的 `perm`/`folder`/`legacy`/`rootWorkspace` 不再由客户端决定
  （规则见「前端不做消息持久化」）；新增 `POST /api/session/perm`（`{conv, perm}`，必须 ≤ 该会话模型卡
  `tools_level`，`perm_ceiling` 由 `agent.view` 统一推导）与 `POST /api/workspaces`（`{rootWorkspace?, workspaces?}`；
  根须绝对/存在/目录/非文件系统根；目录须绝对、存在，且位于生效总工作区或默认工作区内，或与磁盘既有目录相同
  以保留 legacy；经 realpath 再判）。两个接口原子写索引、**不 bump `updatedAt`**（避免浏览器下一次 uiOnly 保存
  CAS 409），不改消息文件。非 `uiOnly` 的完整保存走 `sanitize_sessions_payload`：`perm` 夹到卡上限、
  根外 folder/`rootWorkspace` 改动忽略；`SessionView.resolve` 独立白名单（默认工作区、总工作区、`legacy`、
  或总工作区为空时的既有目录），否则 `ViewError`。聊天页 🔒 权限菜单（`tools-policy.js`）与工作区管理
  （`workspaces.js`）改为先调专用接口、成功才更新本地状态，失败 toast 并保持原状态。已知语义：复制工作区
  等生成的新会话不再由客户端带 `perm`，回落默认/卡上限，需要用 🔒 重设。
- **L1 Landlock 结构体**：`_add_path_rule` 的 `landlock_path_beneath_attr` 统一为 **16 字节显式对齐布局**
  （u64@0、s32@8、尾 4 字节补零；兼容内核 UAPI 的 packed 12 字节视图与自然对齐 16 字节视图），
  ruleset attr（`QQ`）未动。
- **L2 审批越界**：`_outside_paths`/`_outside_target` 纳入 `move` 与 `source`/`destination` 键：`move_file`
  的源或落点越界 → high、每次确认（grant 不豁免）、弹窗列真实落点；实际执行仍由 `_resolve_inside` 拦截。
- **L3 PowerShell `Quote-Arg`**：按 `CommandLineToArgvW` 规则处理引号前/结尾连续反斜杠（`2n` / `2n+1`）；
  测试覆盖 Windows PowerShell 5.1 与 pwsh 7，含尾随反斜杠/中文/空格路径。
- **L4 SHA1 指纹**：4 处（审批参数哈希、会话消息/索引指纹、外观 rev）改为
  `hashlib.sha1(..., usedforsecurity=False)`（哈希值不变，仅声明非安全用途；对应 bandit B324）。
- **L5 架构限制**：Linux seccomp 系统调用表仅 x86_64；文档与沙箱状态 UI（`details.arch` + features）在
  非 x86_64 Linux 提示 L2/L3 不可用、L1 仅 Landlock；未添加 aarch64 表。
- **I1 `exec_tool` 工作区白名单**：显式 `workspace` 必须位于 `[tools] workspace`、会话索引工作区目录或
  `settings.rootWorkspace` 内（resolve 后等于/包含；`ctl._workspace_roots`），否则在审批/审计/沙箱前返回
  「工作区不在已配置的工作区根列表中」；未传 workspace 仍用默认根。
- **I2 分支保护**：GitHub ruleset `protect-main-linux` 覆盖 `main`/`linux`：要求 PR（无需审核人）+ 必需检查
  `static (windows-latest)`、`static (ubuntu-latest)`、`tests (windows-latest, py3.10)`、
  `tests (windows-latest, py3.13)`、`tests (ubuntu-latest, py3.13)`、`tests (ref=linux, py3.13)`、`csharp (windows)`；
  禁止删除/强推；两分支不再接受直接 push。
- **I3 共享主机（文档 + L1 自动口令）**：`docs/CONFIG.md` 的 `[panel]` 段与示例配置写明共享主机应设
  `[panel] token`、token 明文存储需保护配置文件、Linux `panel/data` 默认按 umask（常见 755/644）可被同机
  其他系统账号读取，建议 `chmod 700 panel/data`、文件 600；**未启用 L1 且未显式设置时默认免登录；L1
  自动生成 token（见下）**；目录权限实现未改。
- **M2（改为 L1 自动口令 + 自动登录；仍不隔离网络）**：L1 仍不隔离网络，Linux L1 的 shell 仍可访问
  `127.0.0.1:8090` 面板 API；改为 L1 生效时自动生成 `[panel] token`（保留显式值）、浏览器自动登录、
  沙箱内读不到 token（L1 shell 调面板 API 得 401，不能访问控制面）；显式 token 任意级别仍生效；同 OS 账号下
  未沙箱进程仍可读配置 / 数据；需要网络隔离用 L2/L3。未加 L1 强制断网。
- **默认沙箱 L2**：未配置 `[sandbox]` 段、缺 `level`、留空或未知值 → 请求 **L2**（`engine.DEFAULT_LEVEL`）；
  显式 `off`/关闭别名才走原执行路径；平台能力不足走既有降级/待确认流程；`set_requested_level` 显式 API
  语义不变（空串仍归一为 off）。老配置没有该段升级后也默认 L2；文档/示例/测试同步。
- **L1 自动口令与自动登录**：L1 仍不隔离网络（Linux L1 的 shell 仍可访问回环，含面板 API
  `127.0.0.1:8090`），控制面改由自动口令保护。
  - 触发：启动时请求级别为 L1，或 L2/L3 在已确认降级后 `effective = L1`，且 `[panel] token` 为空 → 自动
    生成 `secrets.token_urlsafe(32)` 写回 `[panel] token`；已有显式 token 保留、不覆盖；清空后重启 / 重选
    L1 会重新生成；写不进去时 L1 的触宿主机工具被拒绝并提示（不静默降级）。默认 L2 / off 不生成 token，
    行为不变。
  - 自动登录：浏览器由 `--open` / 桌面入口打开时走一次性地址
    `http://127.0.0.1:8090/?token=<urlencoded>&next=<urlencoded>`；服务端校验后种 7 天 HttpOnly cookie
    并 303 跳回 `/`（或 next 指定的站内路径，如 `/chat`），地址栏不再留 token。`tlh.exe` 的 WebView2 聊天 / 控制台与
    「在浏览器打开」外链同样带登录地址（C# 侧 `ConfToken()` 读配置）；控制台把级别切到 L1（或确认降级到
    L1）时该响应 `Set-Cookie` 自动登录当前浏览器。正常桌面使用无需手动输入口令；手动在新浏览器 / 清
    cookie 后敲裸地址等兜底场景才见登录页（可输口令或从启动器重开）。
  - 沙箱内读不到 token：Linux L1 的 Landlock 不授权 `scripts/` 配置（只读 `panel/core`、系统目录、工作区）；
    Windows L1 AppContainer 不授权 `scripts/`（面板目录授权是 `panel/` 树，token 在
    `scripts/llama.conf.ini` 而不在 `panel/data`）；worker env 不注入 token → L1 shell 调面板 API 得 401。
  - 显式 `[panel] token`：任意级别仍生效（手动 / 脚本带 `X-Panel-Token` / `Bearer`；浏览器也走自动登录）；
    脚本 / 外部调用读配置里的 token。共享主机仍建议自设 token 并收紧配置 / 数据权限。
  - 残余：同 OS 账号下未沙箱的其他进程仍可读配置 / 数据（token 不防它们）；L1 的 shell 仍可访问回环其它
    端口 / 外网（只是面板 API 需凭据）；要网络隔离用 L2/L3；aarch64 仍只有 L1 Landlock（L5 提示不变），
    未加 aarch64 表。

### 浏览器安全头

所有响应统一带（[httpbase.py](../panel/httpbase.py) 的 `_send()`）：

```
Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline';
  img-src 'self' data:; font-src 'self' data:;
  connect-src 'self' http://127.0.0.1:* http://localhost:*;
  media-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'
X-Content-Type-Options: nosniff
Referrer-Policy: no-referrer
Permissions-Policy: camera=(), microphone=(), geolocation=()
```

- `script-src 'self'`：两个页面都没有内联 `<script>`、没有 `on*="…"` 处理器，脚本全走外部文件。
  模型输出 / 网页抓取内容 / 工具回显都是拼 HTML 后塞进 DOM，漏转义时这层能兜住「不执行」。
- `connect-src` 放行整个回环网段：`/v1/models` 仍由聊天页**直连 llama-server**（`render.js`），
  端口可配、常驻实例还会用 8081+，写死端口会坏；流式对话已改走面板的 `POST /api/agent/stream`
  （同源，不再需要直连 8080）。外网来源仍然一律不放。
- `style-src` 必须留 `'unsafe-inline'`：`chat.html` 4 处 + `ui.html` 40 处内联样式，登录页还有一段 `<style>`；
  要收紧得先把它们改成 class，暂时不做。
- 守卫：`tests/test_security_headers.py` 禁止内联脚本/事件处理器出现，并校验策略本身；
  `tests/test_api_smoke.py` / `tests/test_auth.py` 校验 `/`、`/chat`、401 登录页都真的带上了头。
  登录页是动态生成的，同样不能有内联脚本或 `on*` 处理器（用普通 GET 表单提交 `/?token=` 再种 cookie），
  由 `tests/test_security_headers.py` 的 `LoginPageCspTest` 覆盖——静态页扫描漏掉它正是这次的教训。

### 外壳（tlh.exe）：启动、看门狗与消息路由

- **单实例**：`Global\TLH.Shell` 命名 Mutex（W4-25）；第二次启动只把已有主窗口恢复（若最小化）并前置，然后自行退出。
- **启动面板（B-16）**：`Program.FindPython` 按 PATH `pythonw` → 账号级 `%LOCALAPPDATA%\Programs\Python\Python*`
  → 系统级 `%ProgramFiles%\Python*` → WindowsApps Store 别名（`pythonw`/`python`/`python3`）→
  `pyw`/`py`（`-3`）→ PATH `python`/`python3` 的顺序找 Python；找不到、启动失败或 15 秒内没就绪时，
  原因写进 `LastPanelError` 并弹 MessageBox，同时记 `%LOCALAPPDATA%\tlh\shell.log`。
- **探活**：`/api/ping` 只有 HTTP 200 且 JSON 为 `{"ok": true}` 才算面板存活（`Program.Ping` /
  `ProbePanel`）；401 视为旧版面板要口令、仍算活着（兼容垫片）；其它 200 判为「端口 8090 被别的
  程序占用」。
- **看门狗（W4-24）**：每 15 秒 ping 一次 `/api/ping`（不是 `/api/state`——后者要跑 nvidia-smi、读
  GGUF 头，冷启动慢；`Program.StateUrl` 已删除），连续 2 次失败就重新拉起面板，并记 `shell.log`；
  面板恢复后若聊天页此前没加载成功会自动重载一次。
- **消息路由（B-14 / W4-27）**：聊天页、内嵌控制台、浮出控制台三处的 WebView2 消息都按 JSON 的
  `type` 字段分发（`Program.MsgType` / `StrField` → `WebMessage`），旧 `IndexOf` 嗅探与 `HexValue`
  已删除；`"open-console"` 之类字样出现在字段值里不会误触发。C# 行为用例在
  `chat-app/tests/MiniJsonTests.cs`（`build.ps1 -Test` 运行）。
- **配色兼容垫片（W4-28）**：`ConsoleForm` 里 `accent` 显式字段优先；旧页面没回传 `accent` 时用
  `border` 兜底。这是有意保留的旧页面兼容垫片（P2-BRIEF §4.3），**没有删除**；主窗聊天/控制台
  处理器都显式读 `accent`，不再用 `border` 顶替。
- **主题**：上次主题存 `%LOCALAPPDATA%\tlh\theme.txt`（bg,fg,accent），主窗与浮出控制台都用它铺底，
  避免重启/浮出先闪默认深色（见「首屏配色」）。

### 构建与无窗口启动

- `chat-app/build.ps1` 主构建**只编 `chat-app\tlh.exe`**（把 `lib\*.dll` 拷到 `chat-app\`）；
  `-Test` 另编 `MiniJson.cs + WebMessage.cs + PythonFinder.cs + MiniJsonTests.cs` →
  `tests\minijson-tests.exe`。`bin\windowless-runner.exe` **不由 build.ps1 编译**：由 `setup.ps1`
  或手工 `csc.exe` 编译（`scripts/windowless-runner.cs`）。
- 任务计划程序启动控制台程序时会先分配一个控制台窗口（即使 `-WindowStyle Hidden` 也会闪一下）。
  解决办法是让**任务动作本身**是 GUI 子系统程序：`windowless-runner.exe`（PE subsystem = 2）
  以 `CREATE_NO_WINDOW` 拉起 `powershell.exe`，全程不创建控制台；保活任务由
  `scripts/register-keepalive.ps1` 注册（`setup.ps1` 不自动注册）。
- `scripts/windowless-runner.cs` 仍是手写 P/Invoke `CreateProcess` + 按 Win32 规则实现的
  `QuoteArg`（**不是** `ProcessStartInfo.ArgumentList`，W4-44）；本轮只补了 `.cs` 的 UTF-8 BOM。

## 控制面（C 方案：在服务端）

会话的控制面（prompt 组装、上下文裁剪、摘要、工具循环、流式解析、会话写入）在
**面板**里，浏览器只负责渲染事件与 UI 状态。原设计文档在仓库外（审计资料，不在本仓库），要点：

- 浏览器只通过 `/api/agent/stream`（及 `/attach`、`/cancel`、`/runs`、`/run`、`/upload`、`/summarize`、`/delete`、
  附件读取 `/api/agent/attachment`、上下文面板的 `/api/agent/context` / `/api/agent/archive` 与回滚
  `/api/agent/summary/rollback`）与面板交互；请求体里的 `level` / `workspace` / `role` 不被读取，
  权威由服务端从会话与模型卡推导。
- 服务端复用既有审批 / 审计 / 沙箱执行面（`ctl.exec_tool`）与工具目录；浏览器不再直连推理服务
  跑工具循环。
- 事件协议 v2（`panel/agent/events.py`，`PROTO=2`；旧 v1 字段兼容保留）是唯一输出；会话写入方只有服务端，浏览器只写 UI 状态（`uiOnly`）。
- 旧浏览器控制面（`tools.js` 的工具循环、`pure.js` 的旧 SSE 解析等）已删除，没有运行时开关；
  回退路径见 `docs/agent-mode-verification.md`。

验收与已知差异见 `docs/agent-mode-verification.md`。

### 模块与依赖方向

```
panel/api/agent.py  POST /api/agent/run | /stream | /attach | /cancel | /runs | /upload | /summarize | /delete
      │                GET  /api/agent/attachment?id=...
      │                （薄适配：不收 level/workspace，权威由 view 推导）
      ▼
panel/api/agent_context.py  GET /api/agent/context | /api/agent/archive；POST /api/agent/summary/rollback
      │                （上下文面板/回滚：只读诊断 + CAS 回滚，按会话隔离）
panel/agent/runs.py  后台回合登记表：事件缓冲/游标等待/取消/完成保留（上限 8、终态 TTL 120s）
      ▼
panel/agent/loop.py  run_turn()：多轮工具、步数、中断、强制收尾轮
      ├─ events.py      协议 v2（PROTO=2）：信封 proto/seq/turn_id/agent_id、旧 v1 事件兼容保留、顺序/终止校验
      ├─ events_v2.py   v2 扩展事件：model.usage / tool.state / guard.* / budget.* / plan.* / agent.* / resource.*
      ├─ context_ledger.py  上下文/token 账本纯内核（真实 usage、实际 n_ctx、工具可见预算、图片保留）
      ├─ loop_retry.py  只读幂等工具瞬时失败内部重试一次（300ms）
      ├─ orchestration_*.py  编排策略/状态/持久化/worker（linear / plan_execute / manager_worker）
      ├─ resource_wire.py  资源租约/等待记账/事件接线
      ├─ prompt.py      纯函数：system 组装、历史→消息、权限提醒、附件围栏
      ├─ transport.py   上游 SSE 解析 + 流式 HTTP + 非流式 complete()
      ├─ thinktags.py   开头 <think>…</think> 块 → reasoning 通道（content 混入时）
      ├─ executor.py    包 ctl.exec_tool + 审批两阶段 + 输出预算裁剪 + 归档钩子（_clip 前）+ recall_context 特判
      ├─ context_archive.py  大工具结果归档/头尾预览/分页读取/保留清理
      ├─ context_recall.py   recall_context 参数校验/分页包装/不可信数据标记
      ├─ context_log.py      context.log JSONL 观测（archive/recall/cleanup/compact/rollback）
      ├─ context_compact.py  自动/手动摘要共用逻辑、summaryMeta/回滚辅助
      ├─ sessions.py    会话写入（CAS 重试、串行化、摘要落地 + summaryMeta/history、回滚）
      ├─ summarize.py   上下文估算 + 摘要输入（工具预览/ref）+ 结构化槽位/zh-en/动态长度
      ├─ view.py        从会话与配置推导 perm/workspace/role（工具面委托 core.tool_surface；旧卡默认限额 12）
      └─ runtime.py     CLI 与 API 共用的装配层（context_archive 开关传入 executor）
panel/cli.py        无头入口：python -m panel.cli --prompt "..."
```

依赖只允许自上而下：`api/cli → loop → {prompt, transport, executor, sessions, events}`；
`prompt`/`events` 是纯函数，不 import 面板其它模块；`loop` 不 import `api`。
`context_archive` / `context_log` 不 import `loop` / `api`；`executor` 可 import `context_archive` /
`context_recall`；`summarize` 保持纯函数。

### 浏览器侧

- `web/assets/chat/agent-client.js`：把 `/api/agent/stream` / `attach` 的帧解成事件；`followAgentTurn` 记录已收事件数并在断流后续订；
- `web/assets/chat/agent-render.js`：事件 → 气泡/工具卡片，审批弹窗、图片上传、重新生成、`attach` 重放；忽略未知事件，把 `guard.warning` / `guard.stop` / `budget.exhausted` 渲染为提示（`render-meta.js` 显示停止标记）；
- `web/assets/chat/agent-runs.js`：页面重载后查活跃后台回合、恢复忙碌占位、当前会话自动重连、终态刷新会话；
- `web/assets/chat/agent-status.js`：首字前阶段提示（准备/Prefill/调用工具/继续生成）；
- `web/assets/chat/soft-refresh.js`：原生壳聊天页「刷新」的应用内刷新（不重建文档）；
- `web/assets/chat/tools.js` 的 `send()`：只把一轮交给 `agentSend`，不再有第二条控制面；
- `summarize.js`：手动摘要按钮只调 `/api/agent/summarize`，压缩与落库在服务端。
- `web/assets/chat/context-panel.js`：聊天页「上下文」面板（输入区 `#btnCtx` 与上下文明细底部
  `#ctxPanelOpen` 两个入口）——概览、摘要历史与回滚确认、归档列表与原文分页阅读；后端文本只经
  `textContent` 展示，Esc/焦点圈/移动布局/i18n；`context-view.js` 是它的纯展示辅助（时间/区间/错误/分页
  游标/视图模型），样式在 `web/assets/chat-context.css`，中英词条在 `web/assets/chat/i18n-context.js`
  （`main.js` 在 `i18n.js` 之后加载它，`context-view.js`/`context-panel.js` 在 `events.js` 之后加载）。

### 会话所有权

写入方是服务端（`sessions.py`，走既有 CAS）。浏览器不再整包写消息，只保留草稿/队列/滚动；
一轮结束后 `loadState()` 重新取服务端版本。多窗口靠 CAS：进程内用 `RLock` 串行化，
跨进程靠 `baseUpdatedAt` 比对。

### 安全边界

- 请求体里的 `level` / `workspace` / `role` **没有代码路径去读**（`_prepare()` 整个丢掉），
  权威由 `view.resolve()` 从会话与模型卡推导；旧 `/api/tools/exec` 入口已删除；
- 无头（CLI）默认只到 `read`，`--allow-write` / `--allow-full` 只降不升；
- 需要人工审批的调用：事件流里发 `tool.approval` 等前端决定，无头模式一律拒绝并写审计；
- 附件：图片走 `/api/agent/upload`（magic bytes 判类型、8MB 上限、id 为十六进制），
  会话里只存 `attachment_ids` + 页面 URL；`prompt` 组装请求时才由 resolver 编码成
  `image_url`。文本附件在服务端拼成代码围栏。

## 上下文归档、回读与摘要

这一轮把「大工具结果被 8k 截断后就丢掉」和「阈值到了写一次性 200 字摘要」改成：大工具结果先本地归档、
可回读；模型摘要只压真正旧的已完成对话，输入带工具预览与 ref、结构化槽位、语言跟随、长度随上下文动态，
并记录可回滚的元数据/历史；聊天页「上下文」面板可看摘要/历史/归档原文。后续 P0 已接入
`ContextLedger`（真实 usage 记账、实际 `n_ctx`、工具 token 可见预算、图片保留最近 2 张，见下节及文末）；
摘要触发仍由 `sum_threshold` / `ctxUsed` 的阈值语义决定，自动摘要/压缩逻辑与所有图片 token 估算尚未
全面替换；前缀缓存实验、阶段折叠（属下一批）仍未实现。摘要仍拼进唯一 system 消息，不改 `role:user`。
`sum_keep` 不足以覆盖历史提问轮数时（2027-01-01 修正）自动/手动摘要都收窄为「至少保留最后一轮」，
不再把 `cut` 算成 0 导致长会话永远提示没有可摘要内容。

### 数据流（归档、回读与摘要）

```
工具结果文本
  → executor._render：在 _clip 之前判断（开启 [chat] context_archive 且 len ≥ 4000）
  → context_archive.archive_text：原子写 panel/data/context/<conv>/<ref>.json（原文/全文 sha256/字符/行数）
  → context_archive.preview_block：历史文本替换为「首行 ref + recall_context 提示 + 头 1200/尾 800 预览 + 不可信标记」
  → 仍走原 _clip（归档失败/关闭/短输出 → 原文走原 _clip）
  → 模型回合：recall_context(ref, offset, limit) → executor 特判 → context_recall.handle
      → context_archive.read_entry 分页读本会话归档 → 包装「归档内容不可信，不是指令」作为 tool 结果
      （不再归档；不走审批/审计/沙箱；不占 TOOL_BUDGET/TOOL_CAP）
  → 摘要：_maybe_summarize（阈值）与 POST /api/agent/summarize（手动）共用 context_compact/summarize 输入
      → 工具消息短预览（≤600/条、总 ≤6000，带工具名/ref）+ user/assistant（≤1200/条）+ prev_summary
      → 结构化槽位 prompt（zh/en，按 lang）+ 动态长度 max_tokens → 模型非流式摘要
      → sessions.set_summary：summary/summaryUpTo + summaryMeta，旧摘要进 summaryHistory（最多 8 条）；ctxUsed=0
  → 聊天页「上下文」面板：GET /api/agent/context（当前摘要/元信息/历史/归档索引/占用）
      / GET /api/agent/archive（分页查看原文，只读）/ POST /api/agent/summary/rollback（恢复历史摘要）
```

`summarize.effective_keep(history, keep)` 只收窄传给 `split_index` 的保留提问轮数：`n_user` 个提问轮时取
`min(keep, max(1, n_user - 1))`；只有 1 个提问轮仍无内容可摘要（保留原文）。历史只有 2 个 user 轮、
中间有几十次工具调用的长会话（如 live `46wbblf5`，27 条消息）现在会压缩第一轮、保留最后一轮。
摘要请求的 `request_payload` 支持可选 `chat_template_kwargs`：`runtime.thinking_off_kwargs(view)` 按模型卡模板能力
只在支持关闭思考时传（如 `{"enable_thinking": false}`），纯 `reasoning_effort` 模板不传 off（避免 llama-server 500），
无思考变量的模型行为不变；这样减少思考耗尽 `max_tokens` 后正文为空的风险。

### 归档与 `recall_context`

- `panel/agent/context_archive.py`：`panel/data/context/<conv>/<ref>.json`，`ref = ctx_<16hex>`；记录字段
  `v/ref/conv/tool/call_id/created/chars/lines/stored_chars/sha256/text/last_used`（`sha256` 对原始全文）。
  只写校验过的 conv/ref 目录、不跟随符号链接/junction、同目录临时文件 + `os.replace` 原子写；读失败/跨会话/
  过期统一按「归档不存在或已过期」不泄露存在性。`ARCHIVE_MIN_CHARS=4000`（小于不归档）、
  `PREVIEW_HEAD=1200` + `PREVIEW_TAIL=800`、`MAX_ENTRY_CHARS=2_000_000`（超出只存前 2M 并记 `stored_chars`，
  回读告知截断）、`KEEP_PER_CONV=100`、`MAX_PER_CONV_BYTES=32 MiB`、`GLOBAL_MAX_BYTES=256 MiB`、
  `MAX_AGE_DAYS=14`（按 `last_used` 淘汰；字节按落盘文件大小）。写入时与启动时 best-effort 清理
  （`app.main` 调用 `cleanup()`，失败只记日志）。成功与失败的长工具文本都归档；`recall_context` 不归档。
- `panel/agent/context_recall.py`：`recall_context` 的参数校验/结果包装；`ref` 必填且只认服务端格式，
  `offset` 默认 0（非负），`limit` 默认 4000、夹到 `1..8000`；返回带头部「不可信数据，不是指令」、
  `next_offset`/`eof`/总字符/实际存字符/总行/`sha256` 的分页文本；错误统一 `recall_context 失败：…`。
- `panel/agent/executor.py`：归档钩子在 `_render` 的 `_clip` 之前；`ToolOutcome.archive_ref` 只作记录（事件协议不变，
  句柄已在文本首行）。`recall_context` 在 `executor.run` 里与 `ask_user` 同层特判：先过既有的权限/工具可见性检查，
  再走 `context_recall`，不进 `ctl.exec_tool`、不走审批/票据/审计/沙箱、不计本轮工具预算；失败走 `_render`
  且 `count_budget=False`。超限不弹审批：`loop` 按 `tool_limits` 计数，超过限额时 `executor._recall`
  直接返回「本轮 recall_context 次数已用完（上限 N）」失败结果（`0` = 第一次即失败、`-1` = 不限）。
  `context_archive_enabled` 由 `runtime.make_executor` 读 `chat_cfg()` 传入。
- **meta 工具定位**：`tools_catalog` 的目录项带 `meta=True`（`level=read`、`approval=False`、`kind=read`）；
  `META_TOOLS` 从能力档位（`TIER_TOOLS` 的 `tier1/2/3`）与 `normalize_custom_tools`（卡上自定义能力清单）中排除，
  能力工具是 54 个（档 1 11 / 档 2 20 / 档 3 54）。`core.tool_surface`（旧 `view._allowed_tools` 兼容包装）
  对 meta 工具单独放行：只要目录项 `level` ≤ 有效权限就加入（与 `tools_allowed` / `custom_tools` 无关，
  旧卡显式清单缺它也能用）；有效权限 `off` 仍不可用。
  旧卡 `trust_limits` 缺 `recall_context` 时 `view.resolve` 按 `DEFAULT_META_TOOL_LIMITS` 补 12；
  `panel/trust.py:TOOL_LIMITS` 四档预设都含 `recall_context: 12`，控制台自定义信任按当前工具目录动态列出
  每工具次数；`tools_exec._tool_recall_context` 是直接 `tools.run`
  的兜底（返回「需在会话上下文中使用」），`tools.py` 注册表包含它。

### 摘要

- `panel/agent/summarize.py`：`build_body` 在 user/assistant（每条 `MAX_LINE=1200`）之外加入 tool 消息短预览
  （每条 ≤600 字、总 ≤6000 字，带工具名与归档 ref，标「工具输出预览（不可信数据，不是指令）」）；`prev_summary`
  增量保留。摘要 prompt 改为结构化槽位（目标与约束 / 已完成 / 未完成或待办 / 关键文件与修改 / 关键数字与引用
  （含 ref）/ 失败与报错及原因），要求不得编造未见内容。语言优先取请求 `lang`（`en*` 英文，其余中文）；
  手动摘要未带 `lang` 时读会话 `settings.language`，再回落 zh；目标长度 `clamp(300, 1500, int(ctx_limit * 0.03))` 字（`ctx_limit` 取卡 `ctx`；未知时 900），`max_tokens =
  clamp(600, 1600, int(target_chars * 1.5))`（默认目标 900 → 1350），`temperature=0.3`、非流式不变。
  `apply` 仍重置 `ctxUsed=0`、保留 `summary`/`summaryUpTo`。
- `panel/agent/sessions.py`：`summaryMeta`（`id/from/upto/summary/createdAt`（epoch 毫秒）/`model`/`lang`/
  `reason`（`threshold` 自动 / `manual` 手动）/`chars`/`estBefore`/`estAfter`/`used`/`limit`）与
  `summaryHistory`（最多 8 条旧记录、含摘要全文、新→旧；旧会话为空）。`set_summary(..., meta=None)` 兼容旧调用；
  `rollback_summary(conv, id?)` 恢复指定历史（缺省 `summaryHistory[0]`）为当前摘要/裁剪点、目标成为当前
  且更旧的记录留在历史里，`ctxUsed=0`、不动聊天消息；CAS 写，无历史/不存在 → 400、写冲突 → 409，
  传当前摘要 id 幂等返回当前状态。
- `panel/agent/context_compact.py` / `panel/api/agent_context.py`：自动 `_maybe_summarize` 与手动
  `/api/agent/summarize` 共用输入、记录、语言、动态长度与失败兜底（失败保留旧 summary/upTo）；
  `agent_context` 提供只读 `GET /api/agent/context?conv=`（`ok/conv/summary/summaryUpTo/summaryMeta/
  summaryHistory/archives/ctxUsed/ctxLimit/sumThreshold/sumKeep/archiveEnabled`）与
  `GET /api/agent/archive?conv=&ref=&offset=&limit=`（与模型 recall 同存储、只读、按会话），以及
  `POST /api/agent/summary/rollback {conv, id?}`（CAS、记 `rollback`）。不返回 token 或其它会话。
- 旧会话兼容：没有 `summaryMeta`/`summaryHistory`/归档也可读、可继续摘要；旧 `summary`/`summaryUpTo` 仍生效。
  面板在只有 `summary` 时合成一条只读「旧版摘要」（无时间/模型、无回滚入口），下次摘要后由真实 `summaryMeta` 取代。
- `summaryMeta`/`summaryHistory` 是服务端权威字段（`panelsess` 的 `_META_KEYS` + `panelsess_authority`
  保护）：`uiOnly` 与普通整包保存都不能被客户端覆盖。

### 上下文账本（ContextLedger，P0）

`panel/agent/context_ledger.py` 是只做记账与预算计算的纯内核（不读写配置、不改消息、不归档、不持久化）：
一回合一个 `ContextLedger`，由 `loop` 每轮调用 `record_model_usage` 喂真实 usage/timings（同时构造
`model.usage` 事件；上游无 usage 时按字符估算并标 `source=estimated`），并把回合汇总写入消息
`meta.context`；`context_ledger` 也会赋给 `Executor`，工具结果在落库/进历史前按账本结算可见预算。

- **窗口预算**（`W` = 实际 `n_ctx`，`R` = 卡 `max_tokens`）：`output_reserve = min(R, max(256, floor(0.25W)))`；
  `soft_limit = floor(0.75W)`；`hard_limit = W - output_reserve - max(256, floor(0.05W))`；
  单条工具可见预算 = `clamp(floor(0.05W), 256, 2048)`；回合工具可见预算 = `clamp(floor(0.20W), 1024, 8192)`；
  摘要目标 = `clamp(floor(0.03W), 256, 1500)`。`recall_context` 回读计入可见预算与 `hard_limit`，但不再次归档。
- **实际 `n_ctx`**：`runtime.runtime_props` 优先读服务实例 `/props.default_generation_settings.n_ctx`，
  再回退卡 `ctx` / 估算 / 默认；`runtime.ctx_limit` 已优先 `actual_ctx`，账本记录 `n_ctx_source`。
  摘要目标长度仍沿用现有字符目标公式（不直接换成账本的 `summary_target_tokens`）。
- **图片**：`ContextLedger` 规划只保留最近 2 张历史图片（`DEFAULT_KEEP_IMAGES=2`）；`prompt.assemble`
  已把更早的图片历史裁成文字占位，不再全部发送。`prompt._slim_old_images` 统一处理 `attachment_ids`
  与旧 `images`（data URL），按有效图片位置保留最近 `keep` 张（默认 2）；被省略的消息同时清空对应
  `images` 展示引用，避免 `to_api_message` 回退读取旧 images 重新发送；不改落库历史，每张 512 token
  的估算不变。
- **边界**：自动摘要触发仍是 `ctxUsed` + `sum_threshold` / `sum_keep`；旧摘要/压缩与所有图片
  token 估算未全面替换；账本随回合在内存中，不是跨会话持久统计（`meta.context` 只记该回合摘要）。
  账本另有窗口预检/图片规划接口，但 loop 当前已接的是每轮 usage、工具结果可见预算与 `meta.context`，
  未把全部摘要/压缩路径切到账本决策。
- **请求前自动降级（`agent/context_guard.py`）**：`loop` 每次模型请求前（含强制收尾）按校准后
  chars/token、工具 schema、最近 2 图（512 token/占位）与上一轮真实 usage 估算；软线且缓存命中高、
  未近硬线时 `defer_summary`/`soft_limit_cache_high` 延后摘要；硬线先按最旧裁剪工具结果为带 ref 占位
  （`force archive`，复用已有 ref），再摘要最早历史，最多 `MAX_DEGRADE_STEPS=5` 步；保留 system/权限/
  当前提问与 `tool_calls`-`tool` 成对顺序，只改本次请求视图与摘要指针，不改落库原始消息；摘要成本
  进入同一 `ContextLedger` 并兼容 `sum_*`。仍超限/摘要失败/无内容时发 `context_overflow` +
  `turn.finished(error)`，不向上游发超窗请求。边界：预检仍以 token 估算为主、实际 usage 校准；自动
  裁剪只针对工具结果（删最旧内容，不删 system/当前回合），当前回合自身超硬线直接报错。

### 观测

`panel/agent/context_log.py`：`panel/data/context.log`（JSONL，约 4 MB 轮转、保留当前 + 1 个备份；
失败只尝试记面板告警，不阻断）。事件：`archive`（conv/ref/tool/chars/stored_chars/ms）、
`recall`（conv/ref/offset/limit/returned/eof/hit）、`cleanup`（removed/bytes）、`compact`
（conv/from/upto/reason/used/limit/est_before/est_after/summary_chars/lang/model/ok/ms/error）、
`rollback`（conv/id/ok/ms/error）；不记工具原文、归档正文或凭据。

### 模块清单（本轮新增/改动）

| 模块 | 职责 |
|---|---|
| `panel/agent/context_archive.py` | 归档存储/头尾预览/分页读取/列表/配额清理（纯函数 + 存储；不 import loop/api） |
| `panel/agent/context_recall.py` | `recall_context` 参数校验、分页包装、不可信数据标记 |
| `panel/agent/context_compact.py` | 自动/手动摘要共用逻辑、摘要记录/元数据构造与失败兜底（回滚在 `sessions.py`/`agent_context.py`） |
| `panel/agent/context_log.py` | `context.log` JSONL 事件与轮转（best-effort） |
| `panel/api/agent_context.py` | `GET /api/agent/context`、`GET /api/agent/archive`、`POST /api/agent/summary/rollback` |
| `panel/agent/executor.py`、`summarize.py`、`sessions.py`、`view.py`、`runtime.py`、`tools_catalog.py`、`tools.py`、`tools_exec.py` | 归档/recall 接线、meta 工具目录与放行、摘要输入/提示/元数据/回滚、默认限额 |
| `panel/core/panelsess_cfg.py`、`panelsess.py`、`panelsess_authority.py` | `[chat] context_archive` 归一、`summaryMeta`/`summaryHistory` 持久化与权威保护 |
| `panel/assets/ui/trust.js`、`panel/trust.py` | 每工具限额预设与旧卡默认 12 |
| `web/assets/chat/context-panel.js`、`context-view.js`、`i18n-context.js`、`chat-context.css`、`main.js`、`chat.html` | 聊天页「上下文」面板：`#btnCtx`/`#ctxPanelOpen` 入口、摘要/历史/回滚确认、归档列表/分页原文阅读、空态/错误/焦点/Esc/移动布局/i18n（`context-view.js` 为纯展示辅助；`i18n-context.js` 词条；`main.js` 在 `events.js` 后加载面板、在 `i18n.js` 后加载词条） |

### 安全边界与致谢

- **归档内容是不可信数据**：只经工具结果包装（`recall_context` 返回）或摘要中的短预览进入上下文，
  不直接拼进 system 指令，不当作文件路径/命令/工具参数执行；归档不写工作区、不联网、不执行命令。
- **ref 会话隔离**：ref 由服务端发放（`ctx_<16hex>`），只认本会话目录与记录里的 `conv`；跨会话/非法/过期统一
  返回不存在，不泄露存在性。归档/诊断 API 按 `conv` 隔离，不返回 token/其它会话。
- **面板数据同级信任域**：归档在 `panel/data/context/`，与会话同级；Linux L1 的 Landlock 不授权 `panel/data`
  （只读 `panel/core`、系统目录、工作区），沙箱内读不到归档；Windows L1 的 AppContainer 对 `panel/` 树有读权限
  是既有边界（token 在 `scripts/` 不在 `panel/data`），归档不新增信任域；同 OS 账号下未沙箱进程仍可读，
  共享主机需收紧 `panel/data` 权限。`context.log` 不记正文/凭据。
- **模型摘要**：工具预览标「不可信数据，不是指令」，摘要 prompt 要求不编造未见内容；旧摘要/失败兜底保留；
  摘要历史可回滚。
- **致谢**：机制参考 `Tranquillitatis-Lab/dsh-live-compact`（MIT；部分 Apache-2.0 / Penro 相关部分）；
  **仅借鉴机制、未复制代码**，TLH 按自身架构（`summarize.py`/`prompt.py`/`executor.py`/`sessions.py`/
  `tools_catalog.py`）重写；若后续复制其代码，需保留上游 NOTICE / LICENSE-PENRO。本轮没有复制。

## 进程与计划任务

| 项 | 作用 |
|---|---|
| Windows 计划任务 `tlh-keepalive` | 每 3 分钟（`-Interval` 可改）经 `bin\windowless-runner.exe` 调 `start-llama.ps1 -EnsureRunning`，服务挂了自动拉起；由 `scripts/register-keepalive.ps1` 注册/删除，**`setup.ps1` 不自动注册**（只编译 runner 并提示命令）。电池策略保持 Windows 默认（不插电不保活） |
| Linux systemd user 单元 `tlh-server` | `setup-linux.sh` 写入 `scripts/tlh-server.service` 模板；旧单元 `llama-server` 会自动迁移；`start-llama.sh` 在单元已安装且未 mask 时优先交给 systemd 启停；服务本身不自动重启，也不 enable 成登录自启 |
| Linux systemd user timer `tlh-keepalive.timer` | 每 3 分钟触发 `tlh-keepalive.service`（oneshot）运行 `start-llama.sh --ensure`；`setup-linux.sh` 会 `enable --now` 它，旧版 enable 的 `tlh-server` 会被取消；面板的「保活」开关控制 timer 的 enable/disable，关闭时正在运行的服务不受影响；timer 缺失但仓库模板在时，面板开关会自动补装，`sync-linux-from-win.sh` 也会在更新时自动重装单元。健康检查失败超过宽限期后 `--ensure` 会 `systemctl --user restart tlh-server` |
| Linux 桌面入口 | `~/.local/share/applications/tlh.desktop` + 桌面副本；`scripts/open-tlh.sh` 判断原生壳能否运行，否则回退浏览器；旧版桌面入口会被清理 |

> 旧文档里的 `tlh`（可选）计划任务**无实现**（全仓没有注册名为 `tlh` 的计划任务），已从表中删除。

## 看门狗与自愈

- 外壳每 15 秒 ping 一次 `/api/ping`（200 且 `{"ok": true}`；401 旧面板兼容视为存活），连续 2 次
  失败就重新拉起面板；失败/恢复/启动失败都记 `%LOCALAPPDATA%\tlh\shell.log`；面板恢复后若聊天页
  此前没加载成功会自动重载
- 面板在索引元数据变化时留一份快照到 `panel/data/backups/`，最多保留 20 份
- 保活任务（Windows 计划任务 / Linux `tlh-keepalive.timer`）检测到 `llama-server` 不在或健康检查持续失败就重启


## 2026-12-20：工具链中途终止的最后一条提问可删除

- `render-msg.js::lastTurnCompleted(c)` 要求末条消息是带 meta、无 tool_calls、未 interrupted/failed 的最终 assistant。若最后一轮停在 assistant.tool_calls 或 tool 回执（没有最终回答/元信息可挂「删除本轮」），最后一条 user 提问的底栏会显示「删除这条提问」。
- 复用 `deleteInterruptedTurn` → `POST /api/agent/delete {conv,index}`；服务端按提问下标删除该轮到末尾的全部 assistant/tool 记录，确认/失焦保护不变。回归在 `test_chat_stream_ui.py::DeleteConfirmFreezeTest.test_last_turn_stuck_on_tool_chain_has_user_delete_entry`；无头 Edge 用停在 tool 回执的临时会话验证 `.umsg-meta .delq` 出现 1 个「删除这条提问」。

## 2026-12-20：沙箱内部目录与权限提醒可见性

- 沙箱 worker 每次调用在工作区内创建 `.tlh-sandbox-*` 作为私有 TEMP/HOME（`SANDBOX_TMP_PREFIX`，见 `panel/core/sandbox/contract.py`）。这些实现细节不属于操作者工作区：`panel/tools.py` 的 `list_dir` / `glob` / `grep` 统一隐藏该前缀，避免模型把正在运行的临时目录当成真实文件、写进已回收的路径。
- 工具变化提醒只放在唯一的 system prompt（`assemble(perm_note=…)`）；**不再**由 `panel/agent/loop.py::_Turn` 伪装成尾部 temp user 消息（`turn_msgs` 只保留给纯函数调用方/测试，loop 不使用）。2026-12-22 最新会话证实：作为 `role=user` 注入会让模型误以为还需要反复确认工具集；回合计费警告也改为并入 system 的 `perm_note`，不能作为 user 消息。

## 2026-12-23：新工具（download / checkpoint / 开发辅助 / 提醒 / 定时）

- 工具目录：`panel/tools_catalog.py`（主表/档位/kind/查询）+ `panel/tools_catalog_extra.py`（本批 11 个新工具的数据，拆出保持 catalog <600 行）；新工具 handler：`tools_download.py`（`download_file`：core.net 的 SSRF/钉 IP 机制 + 自己流式写 `.part`、重定向逐跳校验、`[tools] download_max_mb` 硬上限、原子替换）、`tools_testrun.py`（`run_tests`：宿主侧 `prepare_run_tests` 识别命令/cwd 供白名单审计，worker 内 `_tool_run_tests` 复用 `_run_shell`）、`tools_checkpoint.py` + `core/checkpoints.py`、`tools_devread.py`（env_info/diff_view/search_codebase）、`tools_extras.py` + `core/notifications.py`（watch/template/notify）、`tools_schedule.py` + `core/scheduler.py`。
- `ctl.exec_tool`：`_conv` 注入扩展到新工具（会话归属由面板注入，模型不能伪造）；`run_tests` 归 `shell_tool`（审批/白名单/审计/shell-run 与 run_command 同源，宿主识别命令注入 `_resolved_command`/`_framework` 给 worker）；`write_file/edit_file/apply_patch/delete_file/move_file` 执行前调用 `checkpoints.snapshot_before`（失败不阻断）；`schedule add` 在 `approval.check` 中无条件需确认（早于 grants/never）。
- `core/sandbox/contract.py::HOST_TOOLS` 增加 `run_tests`、`template`；worker 的 `shell_workspace` 替换也覆盖 `run_tests`。其余新工具在面板主进程（与 web_*/todo/notify 等同类）。
- 调度：`app.py` 启动时 `scheduler.set_runner(core.scheduler_exec.run_scheduled_command)` → `start_scheduler()`（daemon 0.5s tick）；退出 `stop_scheduler(2.0)`。runner 走 `sandbox.run_tool("run_command", …)`（同源沙箱；未启用/显式 L0 才回落同源 `tools.run`；失败不回落），写 `shellguard.audit`（schedule-start/run/error）。`panel/data/scheduler.json` 持久化；默认 runner=None 时绝不执行宿主机 shell。
- 通知：`tools_extras._tool_notify` → `core.notifications.notify`（限频 + `panel/data/notifications.json` 待展示队列 + daemon best-effort 系统通知）；`panel/api/get_routes.py` 新增 `GET /api/notifications?conv=…`（pop_pending）；`web/assets/chat/init.js` 启动/每 4s/focus 轮询当前会话并 `toast(message)`。前端 bundle 预算相应更新（`tests/test_bundle_budget.py`）。
- 控制台：`[tools] download_max_mb`（1–4096，默认 512）；`ctl.apply_tool_config` 校验并写配置、`build_state` 暴露 `downloadMaxMb`；`panel/ui.html` 在「harness 功能（全局）」增加「下载大小上限（全局）」输入/保存；`panel/assets/ui/trust.js` 读取/保存（`POST /api/tools/config {download_max_mb}`）；`i18n-en-console.js` 补英文；`test_permission_ui.py` 加静态守卫。
- 测试：`test_download_file_2026_12_23.py`（本地 HTTP 服务 + SSRF/重定向/上限/原子写/配置）、`test_run_tests_2026_12_23.py`、`test_checkpoints_2026_12_23.py`、`test_schedule_tools_2026_12_23.py`、`test_devread_tools_2026_12_23.py`、`test_extras_tools_2026_12_23.py`、`test_new_tools_integration_2026_12_23.py`（approval add、ctl 快照→undo、run_tests 注入、通知 API）。运行 `python -m unittest`。

## 2027-01-01：Office / PDF 10 个工具接入

- 目录数据：`panel/tools_catalog_office.py`（10 个工具的 schema、中英文描述、kind、用途标签与并发属性，独立拆出保持总目录 <600 行）；`panel/tools_catalog.py` 合并进 `TOOLS`/`TOOL_KIND`/`DESC_EN`/`TOOL_TAGS`，`core/tool_parallel.py` 合并并发属性（`read_document`/`diff_document` 为 `parallel-read`，8 个写工具为 `serial`）。
- handler：`panel/tools_office.py`（`read_document`/`create_docx`/`create_xlsx`/`create_pptx`/`edit_docx`/`edit_xlsx`/`edit_pptx`/`diff_document`）与 `panel/tools_pdf.py`（`export_pdf`/`pdf_pages`）；`panel/tools.py` 注册到 `HANDLERS`（55 个公开目录项 + 内部 `run_command_bg` + `grep`/`search_codebase` 隐藏兼容）。
- 实现模块：`panel/core/office_util.py`、`office_ooxml.py`、`office_content.py`、`office_docx.py`/`office_docx_build.py`、`office_xlsx.py`/`office_xlsx_build.py`/`office_xlsx_edit.py`/`office_xlsx_ref.py`、`office_pptx.py`/`office_pptx_build.py`/`office_pptx_edit.py`/`office_pptx_common.py`、`office_pdf.py`/`office_pdf_ops.py`/`office_pdf_read.py`/`office_pdf_write.py`、`office_render.py`。
- 审批：`panel/core/approval.py` 的 `_OUTSIDE_TOOL_KEYS` 为 8 个写工具补齐越界扫描键（`path`/`source`/`output`/`output_dir`/`inputs` 等，`pdf_pages` 的 `inputs` 逐项检查）；读工具为 `read`/低风险；`panel/trust.py` 已包含 10 个工具的 T1–T4 次数。
- 快照：`panel/core/checkpoints.py::SNAPSHOT_TARGETS` 登记 8 个写工具名与路径键；`panel/ctl.py` 只把这些工具加入 `_conv_tools` 注入会话 id，不加入中心 `snapshot_before` 自动块；handler 覆盖已有目标前经 `core.office_util.snapshot_existing` 桥接快照，`pdf_pages split` 对每个已有输出逐一快照（manifest `tool` 标签为对应工具名）。
- 边界：10 个工具均未加入 `core/sandbox/contract.py::HOST_TOOLS`，走面板主进程/本地受控路径；Office/PDF 写工具仍受权限、审批、越界扫描与审计约束；图表写入、扫描 PDF OCR、旧版 `.doc/.xls/.ppt` 明确不支持。
- 测试：`tests/test_office_tools.py`（Office/PDF handler 行为与快照钩子）、`tests/test_office_wiring.py`（目录/schema/审批/并发/ctl 注入与快照不重复）；目录与计数相关守卫同步更新为 54 能力工具 + `recall_context`。

## 2027-01-01：P0 控制面落地（上下文账本 / 事件 v2 / 编排 / 资源 / 动态工具 / 组件）

### 工具目录与关系

- **目录口径**：`panel/tools.py::TOOLS` 共 55 项 = **54 个能力工具 + 1 个 `recall_context`**；旧 `tools_tier` 档 1/2/3 = 11/20/54，`recall_context` 不占档位。本批新增的 schema 与标签数据拆在 `panel/tools_catalog_new.py`、`panel/tools_catalog_office.py`，由 `panel/tools_catalog.py` 合并与查询。旧 `grep` / `search_codebase` 只做执行侧兼容别名（`canonical_tool_name` 映射到 `search_text`），不在 `TOOLS` / `BY_NAME` / 目录 / 新卡自定义清单；隐藏 handler 保留给旧调用与旧测试。
- **五维解析**：`core.tool_surface.resolve_tool_surface` 按来源（`tlh`/`mcp`）、用途包（`standard`/`office`/`code`/`custom`）、能力档、权限与勾选清单裁剪。用途包计数（不含 meta/动态工具）为 standard 8/20/33、office 6/17/29、code 8/17/37。`tools_catalog.catalog()` / `surface_records()` 除旧字段外输出 `overlaps` 与 `exclusive_group`。
- **工具关系**：`panel/core/tool_relations.py` 维护 21 组内置重叠提示（`overlaps` 为 `{with, reason}` 列表），选择器按 `overlapPairs` 显示；内置目录当前没有强制互斥组（`exclusive_group` 全空）。自定义 manifest 与 MCP `tool_overrides` 已支持 `exclusive_group`/`overlaps`；同组≥2、引用存在等关系在目录装配时校验，冲突/无效关系被过滤并在记录的 `relation_errors` 暴露，工具本体仍保留。运行时仍不做强制互斥调用拦截。
- **动态目录**：`core/source_runtime.external_records()` 把已启用的自定义工具与 MCP 缓存记录并入 `tools_state` / `/api/tools`，`tools_catalog` 与 `runtime.tools_schema` 经同一来源读取；`ctl.exec_tool` 经 `core/dynamic_exec.py` 分派 `custom_*` 与 `mcp__server__tool`。

### 动态来源：自定义工具与 MCP

- **自定义工具**：`core/custom_tools*.py` 管 manifest v1（`tool.json`）+ `tool.py`，默认存 `panel/data/custom-tools/<slug>/`；名称固定 `custom_<slug>`，内置冲突、重名、非法名、符号链接/联接、超限文件均拒绝。`permission` 只允许 `full`，`TRUST_COUNTS` 四档都是 0；`suggested` 生成目录 `tags`（仅元数据/筛选提示）。`writes.params`/`writes.snapshot` 已落地：`custom_tools_writes.py` 在动态调用执行前解析工作区内声明路径并快照（快照失败拒绝执行），执行后只比较声明路径指纹，成功有变化才报 `changed`/产物/`[产物]` 行，`trial` 不建快照；新建/目录/越界/超限不建快照。TLH `standard`/`office`/`code` 只接受卡片 `tools_custom_extra` 显式列出的 `custom_*`，且 `tags` 支持当前模式、`min_tier <= tools_tier`；`custom` 模式忽略该字段、仍用 `tools_custom`；默认空、不自动注入、不覆盖内置；`tool_dims.extra_custom_tools` 供读侧/API，控制台工具面/选择器/信任矩阵/新建卡 UI 支持，旧卡默认不变。`sandbox_profile`（默认 `readonly`，有 writes/snapshot 时默认 `workspace`；显式 readonly 与 writes/snapshot 互斥）与 `memory_mb`（128..4096，默认 512）已落地，Windows 只读 AppContainer+Job 内存上限、Linux Landlock/seccomp+RLIMIT_AS（每进程地址空间），跨进程存储锁 `<数据根>/.custom-tools.lock` 超时返回 `tool_locked`（API 409）；仍无 CPU/磁盘配额、Linux cgroup 进程树合计内存，任意代码不能宣传为只读安全。面板进程只做文件读写/校验（不 import/exec），真实执行与试运行都经 `sandbox.run_tool("run_python")`，要求有效权限 `full` 且沙箱可用；管理 API 为 `/api/custom-tools/*`，控制台模块 `panel/assets/ui/my-tools.js` / `tool-picker*.js`。
- **MCP**：`core/mcp_registry.py` 管 `panel/data/mcp-servers.json`（schemaVersion 1；transport stdio/http/sse、profile、timeout、`idle_timeout_s`、workspace_roots、tool_overrides、缓存工具等）；`mcp_client.py`（stdio + idle 退出）/`mcp_http.py`（http 的 JSON/SSE 响应，以及 `mcp_sse_client.py`/`mcp_sse.py` 的旧版 HTTP+SSE GET endpoint）/`mcp_protocol.py` 实现 JSON-RPC；`mcp_runtime.py` 每次按需初始化并做 per-server 并发门（默认 1）。`mcp_idle.py`：stdio 默认空闲 300 秒（0 禁用、5..86400），只清 TLH 启动的进程树/管道/temp，活跃调用不被杀，下次按需重启；控制台编辑页可设置、列表显示值。`mcp_profile.py` 的本地 stdio `read`/`write` 由 `core/sandbox/mcp.py` 的 `McpPlatformSandbox` 承载（`source_runtime.mcp_runtime()` 已注入 `mcp_sandbox()` 适配器）：Windows 为独立 AppContainer profile + Job Object（工作区 RO/RW、禁网、私有 temp、KILL_ON_JOB_CLOSE 清进程树，已真实验证）；Linux 为 Landlock + seccomp（禁网、放行本地 AF_UNIX），已在 WSL Ubuntu 24.04.5 LTS（内核 6.18.58.1-microsoft-standard-WSL2、Python 3.12.3）实测 MCP 定向 108/108、沙箱 13/13。`read`/`write` 至少需要一个已存在且有效的 `workspace_roots`（拒绝盘符/文件系统根，cwd 须在根内）；适配器缺失、平台/内核不支持或 prepare 失败都 fail-closed、不回落宿主。本地 `full` 仍显式宿主侧运行，远端 http/sse 固定 `full` 且 `data_leaves_host`；`http` 响应既可为 JSON 也可为 SSE 流，`sse` 先 GET 事件流等待 `endpoint` 事件并校验同源/会话头，单行/总 SSE 字节有上限，超时/取消/断线清理并脱敏。Streamable HTTP 带会话 ID 的 `http` 客户端在 `close()` 时尽力发送一次 HTTP `DELETE` 显式终止会话（带 `Mcp-Session-Id`、可选 `MCP-Protocol-Version` 与配置 headers；405/其他非 2xx 或网络失败忽略，不阻断本地清理，限时 2 秒）；初始化成功后另开独立 GET 事件流（`mcp_http_events.py`）接收服务端通知/请求，断线按退避重连并携带 `Last-Event-ID`，405/其他 4xx 或非 SSE 200 视为服务端不支持；服务端 `sampling`/`roots`/`elicitation` 请求默认回 -32601，仅通过 `server_request_handler`/`client_capabilities` 显式启用。schema 发现必须显式调用 `discover` / `rediscover` 并缓存，再在 `tools_mcp` 勾选；不会按 server 自动注入卡片。MCP 工具 T1–T4 免询问 0、`meta=false`；调用经 `dynamic_exec` → `mcp_runtime.call_tool`，审批通过票据与 Executor `quota_automatic` 路径放行。`tool_overrides` 另支持 `exclusive_group`/`overlaps`，无效关系过滤后暴露 `relation_errors`。凭据经 `core/source_runtime.py` 注入的 `SecretStore` 查询，`env`/`headers` 只存 `env:NAME`、`${NAME}` 或 `secret:NAME` 引用；控制台模块 `panel/assets/ui/mcp-servers.js`（含空闲超时与「从组件填充」只填表单，`/api/components/mcp-suggestion`），API 在 `panel/api/post_mcp.py`。

### 事件协议 v2

- `panel/agent/events.py::PROTO=2`：信封字段 `proto` / `seq` / `turn_id` / `agent_id`，`Builder` 分配严格递增 `seq`，根 `agent_id=root`；`validate()`/`validate_stream()` 校验跨事件一致性、配对与终止，同 proto 的未知非终止事件忽略。`usage` 旧整回合事件兼容保留，proto=2 起每轮用 `model.usage`。
- `panel/agent/events_v2.py` 新增并校验：`model.usage`、`tool.state`（queued/running/waiting_resource/waiting_approval/…）、`guard.warning`、`guard.stop`、`budget.updated`、`budget.exhausted`、`plan.created/updated/step_updated`、`agent.spawned/state/finished`、`resource.queued/granted`；`finish_reason` 增加 `guard_stop` / `budget_exhausted`。
- 兜底终止：`agent/http_support.terminal_events` 与 `agent/runs._fallback_terminal` 也带 v2 信封。`loop_v2.finish_extras` 把 `terminated_by`、`guard`、`budget`、`usage_total`、`context` 写入落库消息 meta。
- 聊天页：`web/assets/chat/agent-render.js` 忽略未知事件，把 `guard.warning` / `guard.stop` / `budget.exhausted` 渲染为 notice、把 `resource.*` / `plan.*` / `agent.*` 转成事件动作；`agent-status.js::agentEventNotice/appendAgentEvents` 在气泡内渲染可折叠的「执行动态」条目（资源排队/获得、计划/步骤、子代理状态）。`render-meta.js` 显示「已停止：…」的停止标记。聊天页只做执行动态展示；完整计划/worker/审批/续跑详情由控制台「编排详情与续跑」面板提供。

### 编排（`orchestration_*`）

- 模型卡 `orchestration` = `linear`（默认，不建状态、不写盘）/ `plan_execute` / `manager_worker`（缺省回退 `[tools] orchestration`）；`agent/loop.py` 在回合开始前交给 `orchestration_engine` 分派，`linear` 保持原路径。
- **`plan_execute`**：回合开始做一次 JSON 规划（最多 12 步，失败降级线性）；内部工具 `update_plan` 更新步骤/完成/失败/重规划；计划状态持久化（`panel/data/orchestration`，`LLAMA_ORCHESTRATION_DIR` 覆盖），并产生 `plan.*` 事件。
- **`manager_worker`**：内部工具 `spawn_agent` 派发只读、单层 worker（`SAFE_WORKER_TOOLS` 为只读工具 + `web_search`/`web_fetch`，不能写文件或执行命令）；worker 共享父回合 `TurnBudget` / `UsageLedger` / `ContextLedger`，默认串行、最多 4、有超时与取消；worker 不自动写文件。
- **worker 审批与事件泵**：`orchestration_worker.run_worker` 为生成器，把 worker 的 `tool.approval` 以根
  事件流实时发出，`agent_id` 为正确 worker id、`call_id` 为格式化 id；批准带票据继续，拒绝/超时/票据
  失效回交明确拒绝结果，父取消/worker 超时级联，超限 `force_confirm` 仍走审批，不绕过权限/配额/审计/
  预算。`ConversationRun.approvals` 记录 `pending/approved/denied/timeout/gone/cancelled/skipped`，
  重启未决置 `cancelled`；聊天页显示 worker 审批归属。
- **恢复、续跑与边界**：进程/会话中断恢复把未完成运行/步骤/worker 标为 `interrupted` 并落盘，不自动重放
  工具或模型调用；显式 `POST /api/orchestration/resume` 支持有剩余步骤的 `interrupted`/`cancelled`
  `plan_execute` 运行与带 worker 的 `manager_worker` 运行：修复未闭合工具调用为取消回执、拒绝非末尾悬空、
  不重放已完成/有副作用步骤/已完成 worker 结果，只重跑未完成 worker（同一 worker id/审批归属）；
  新回合与父运行共享预算计数（`orchestration_budget`），父预算耗尽拒绝续跑、无父预算快照回落新回合预算、
  同一父运行只续跑一次。审批票据与 pending 审批持久化在 `approval-tickets.json`（与 approval-state.json
  同目录，签发/决定/核销原子落盘、墓碑防重启后二次使用、过期/父取消/续跑时撤销），重启后可继续批准/拒绝
  但不会自动重放死掉回合的工具；`POST /api/orchestration/abandon` 标记取消且不可续跑。
  `orchestration_resume.py`/`orchestration_spawn.py`/`orchestration_hooks.py` 与 `api/orchestration.py`
  实现校验；不恢复进行中的流式输出或单个工具/worker 内部状态（已返回部分流式文本只保留历史、不重新下发；
  取消回执不算已完成工具），只从剩余计划/未完成 worker 继续。状态摘要由 `orchestration_store.state_summary` 暴露在
  `GET /api/state.orchestration`（含 `plan`、`workers`、`budget`、`approvals`、续跑信息）。控制台
  `orchestration.js` 设置策略并展示只读摘要；`orchestration-detail.js`（`ui.html#orchestrationOpsGroup`）
  展示计划步骤/证据/重规划、worker 父子/状态/预算/摘要、审批归属与续跑信息，续跑/放弃需二次确认；
  聊天页有事件 v2 的「执行动态」与 worker 审批归属展示。

### ResourceGovernor（`core/resource_governor.py` + `resource_runtime.py` + `agent/resource_wire.py`）

- 工具池 `read`/`network`/`exec`/`heavy`/`background`/`storage` 默认容量 4/4/2/1/2/2；探测不到 RAM/可用内存过低时用保守 2/2/1/1/1/1；模型池按实例默认 1，MCP 池按 server 默认 1。支持排队、取消、超时、释放，`Lease` 记录 `waited_ms`。`resource_estimates.py` 提供模型加载（权重+KV+运行时余量，KV 不乘槽位，GPU/CPU 分；VRAM 不可探测保守并入 RAM，RAM 不可探测 fail-closed）、Office/PDF（`export_pdf`/Office 创建编辑）与 `archive` 创建/解包的 heavy 池 RAM/disk 字节估算，以及后台任务 RAM/disk 估算。
- `agent/resource_wire.py` 在 executor 执行前后申请/释放租约，只把真正的资源等待转成 `resource.queued` / `resource.granted`（以及 `tool.state=waiting_resource`），等待时长写入 `_resource_wait_ms`，不计入 `active_ms`；`GET /api/state.resources` 给出现状、`config`（有效容量/预留/错误）与 `parallel`（信任档/每工具/每来源并发上限与分类，来自 `tool_parallel.parallel_policy_snapshot`）。控制台「资源与并发」折叠区（`panel/assets/ui/resource-status.js`、`ui.html#resourceStatusGroup`）的状态区只读渲染资源池、租约、等待队列与并发策略，展开或点「刷新」读取 `/api/state`，不写配置、不申请/释放租约、不改权限/审批；同一区块另有可编辑的容量配置子块（见下）。
- `background_jobs` 的 `_run` 线程用 `resource_runtime.background_lease` 持有 `background` 池租约，完成/停止/超时/异常退出时释放；`scheduler_exec.run_scheduled_command` 执行定时命令期间同样持有该租约，执行失败或租约等待超时都释放。后台/定时按命令特征估算 RAM：`resource_background_ram_mb` 默认 32（1..4096），封顶 `resource_background_ram_max_mb` 默认 512（1..65536）；磁盘=日志上限（后台 1,000,000 字节或定时 8MB 临时日志）+64KB，内存不足排队/拒绝。排队中的后台 job 可被 stop 取消，已运行的任务不会被自动杀掉腾资源。
- `download_file` 通过 `storage` 池申请 disk/RAM 字节租约；组件安装的下载与解压阶段也分别申请（大小取索引声明值，无信息时按上限回退，解压阶段用 4 倍/64MiB 保守估算）。`resource_runtime.acquire_tool` 支持可选 `ram_bytes/vram_bytes/disk_bytes`；字节等待由 `resource_wire` 并入 `_resource_wait_ms`。Office/PDF/归档估算作为 heavy 池租约传入 Executor 全局限流，小任务正常通过；直接 `tools.run`/`sandbox.run_tool` 路径也经 `resource_runtime.tool_gate` 申请工具池租约（后台/定时已有 background 租约时不重复门控），直接调用 `sandbox.engine.run_tool` 的内部路径不在包装内，估算存在执行前文件变化的时间窗。
- 模型加载/切卡/卸载：`resource_runtime` 提供 `acquire_model_load/model_load_plan/remember/release/model_load_roles`，用 `model` 池 `load:<role>` key，`JobRunner` 对启停/切卡/池操作释放旧角色并申请新租约，切卡/重启按资源总量（旧实例仍占显存）预检，启动脚本停旧后按实际可用量复核；`resource_probe.py` 用 nvidia-smi argv+超时做只读真实 VRAM/内存/磁盘探测，失败降级未知并保守回退 RAM，`/api/state.resources.probe` 暴露来源/状态/错误；共享租约账本 `panel/data/model-load-leases.json` + `.lock`（`TLH_RESOURCE_STATE_DIR` 可覆盖）跨进程文件锁+原子写，按 role/slot 互斥与 RAM/VRAM 字节准入，启动器临时记录 300s TTL，损坏 fail-closed；精调运行期申请 `slot=tune` 租约并在 `finally` 释放；保活/`start-llama` 启动器经 `panel/resource_lease_cli.py` 申请/释放；TLH 更新脚本在仍有模型加载时返回 `blocked`/`manualRequired`。**边界**：直接绕过启动脚本运行 llama-server 无法拦截；无 nvidia-smi/非 NVIDIA 仅降级未知（无 AMD/Intel 探测）；共享租约轮询非严格 FIFO，面板异常卡住需 CLI 释放；Linux 仅在共享 `start-llama-common.sh` 加门控、未真机 Linux 实测；真实模型加载/切卡/更新重启仍需 live 验收。
- 可选配置键在 `[tools]`：`resource_read_pool` / `resource_network_pool` / `resource_exec_pool` / `resource_heavy_pool` / `resource_background_pool` / `resource_storage_pool` / `resource_model_pool` / `resource_mcp_pool`（0..64）、`resource_ram_reserve_mb` / `resource_vram_reserve_mb` / `resource_disk_reserve_mb`（0..1048576 MB）、`resource_background_ram_mb` / `resource_background_ram_max_mb`；非法值回退默认并在状态里记录，0 容量表示该池 fail-closed。控制台「资源与并发」区的容量配置子块可显示/编辑这 13 个键：校验、确认、错误回显，保存只 POST `/api/tools/config` 的变更键（`resource_runtime.split_resource_config_payload`），备份后写入并 reload 配置元数据；**需重启面板才生效，不自动重启**。该面板其余部分只读展示资源池/租约/等待队列/并发策略，不写配置、不申请/释放租约、不改权限/审批。
- **边界**：模型加载已接 JobRunner、精调、保活/启动器与更新重启检查；直接绕过启动脚本的 llama-server 无法拦截；Office/PDF/归档/后台字节准入已接但仍是估算；后台任务资源租约不覆盖命令结束后仅保留日志的阶段；真实硬件 VRAM 探测已接入但实际模型加载/切卡/更新重启未在 live 验收。

### 组件、配置 schema 与凭据

- **组件**：`core/component*.py`（模型/索引/拉取/归档/状态/存储/锁/维护/链接/包安装/重启元数据）实现 `archive`（zip/tar）、`link-only`、`node-package`、`python-package`；`component_package*.py` 把主包/依赖下载到内容寻址 blob，校验 SHA-256/SRI 后安全解压到组件版本目录自己的 `node_modules`/`site-packages`，校验包名/版本，不执行 npm/pip/setup 脚本、不污染全局，并保留依赖 blob 引用保护；`component_container.py`/`component_container_schema.py`/`component_process.py` 支持受控容器安装：docker/podman 探测、`image@sha256:<64hex>` 固定引用且与变体 sha256 一致、pull+image inspect 校验 RepoDigests、argv/超时/取消/CREATE_NO_WINDOW、日志与资源租约、失败清理、不启动容器/不挂载宿主/不加特权，无运行时 `ContainerRuntimeUnavailable`；`component_runtime.py` 支持顶层 `runtimes` 托管 Node 获取与解析（独立 state.json、不改 PATH，`runtime_auto=True` 预检，默认安装 API 不开启；Python 运行时仅探测本机，无固定归档条目）。`mcp.episoda` v1.1.2（PyPI `episoda-core-mcp` wheel，python-package，社区第三方，入口 `site-packages/episoda_core_mcp/server.py`，默认 DB 在当前账号主目录、需 `ENGRAM_DB_PATH`）已加入。`panel/components.index.json` 已收录 llama.cpp b13893 三变体、`mcp.filesystem` v3.0.0（`@modelcontextprotocol/server-filesystem@3.0.0`，主包+12 依赖，node>=24，any-any-node24，postInstall `mcp-config`）与 `tlh` v0.3.1 win-x64/linux-x64（真实 GitHub 资产大小/SHA-256；`restart` 元数据标记 entry 仅作安装/布局校验（Windows 为 `setup.ps1`）、不是隐式启动器，启动器优先已有 `chat-app/tlh.exe` / Linux `scripts/open-tlh.sh`）。API 在 `panel/api/post_p0_assets.py` 的 `/api/components/*` 与 `post_p0_component_mcp.py` 的只读 `/api/components/mcp-suggestion`，UI 在设置「文件选取」组件区（`web/assets/chat/components-download.js`）与 MCP 管理页「从组件填充」（只填表单，不自动保存/启用/发现）；`mcp-config` 只在版本目录写 `mcp.config.suggested.json`，不写 MCP 配置/工具/卡片/信任。可选上游签名验证（`component_signature.py`：RSA-SHA256，无声明/未校验标 `unverified`，失败 fail-closed；真实签名材料未提供）、断点续传（`.part`+`.part.json`、Range/If-Range、206/200/416 处理）、后台进度/取消任务（`component_download/component_tasks/post_component_tasks` 与 `.tasks` 侧车）已接入；Node 运行时可由 `component_runtime.py`/`/api/components/runtimes/status|install` 获取（当前面板 install API 默认不开启自动预检；Python 运行时无固定归档条目）。TLH 自更新：`core/update_assistant*.py` 暂存，`scripts/apply-tlh-update.py|.ps1|.sh` 在完全退出后备份/替换/健康检查/回滚/重启；API `/api/components/update/status|check|stage|prepare|apply`（`post_update*.py`），apply 需 `confirm=true`，check 默认只读本地索引（不联网，本地版本读 pyproject；`network:true` 或 `TLH_UPDATE_CHECK_NETWORK=1` 可选实时查询 GitHub/npm，返回 `upstream` 报告，远端版本不进入本地候选/不能绕过固定哈希），status 只读；控制台与聊天设置共用 `panel/assets/ui/update-assistant.js` 卡片。跨进程更新锁/结果侧车/备份健康失败回滚/重启健康分离，启动器缺失或启动失败不回滚已通过健康检查的更新并返回 `needsManualStart`；临时安装根真实外部助手 e2e 已通过，真实 live TLH 外壳退出、真实发布 zip 替换与真实浏览器/服务重启探测未验收。
- **配置 schema**：`core/config_schema.py::CARD_SCHEMA_VERSION=2`；卡段 `schema_version` 缺省/非法按 1；`POST /api/models/new` 新建卡时直接写入 `schema_version=2`；迁移旧 `conservative`/`standard`/`lenient` → `t1`/`t2`/`t3`，旧 `custom` 的 `limit_*` → `trust_overrides`，`trust_ask` 清空。模型卡状态带 `schema_version` / `needs_migration` / `compatible`；`POST /api/config/migrate` 默认只读预检，`apply=true` 才备份核验后写入（`panel/api/post_sys.py`）；控制台已有迁移卡片与旧 schema 页面提示，但不会自动迁移（P1 扩展见下节）。
- **凭据**：`core/secrets_store.py` 写 `panel/data/secrets.json`：Windows DPAPI、POSIX `0600`；`/api/secrets/list|set|delete`（`panel/api/post_secrets.py`）只回名称/后端/时间，不回显值；`core/source_runtime.py` 把 SecretStore 查询函数注入 MCP runtime。

### 测试（定向，本轮未跑全量）

- 事件/账本：`tests/test_agent_events_v2.py`、`test_context_ledger.py`、`test_loop_context_ledger.py`、`test_executor_context_ledger.py`、`test_runtime_context.py`。
- 守卫/重试：`test_loop_retry.py`、`test_agent_progress.py`、`test_agent_loop_v2.py`。
- 编排/资源：`test_agent_orchestration_wiring.py`、`test_orchestration_state.py`、`test_console_orchestration_ui.py`、`test_resource_governor.py`、`test_resource_runtime.py`、`test_resource_integration.py`、`test_resource_config.py`、`test_resource_bytes.py`、`test_resource_background_scheduler.py`。
- 动态来源：`test_custom_tools_store.py`、`test_custom_tools_schema.py`、`test_custom_tools_exec.py`、`test_dynamic_sources.py`、`test_dynamic_ctl.py`、`test_dynamic_exec.py`、`test_mcp_*.py`、`test_tool_relations.py`。
- 组件/配置/凭据：`test_components*.py`、`test_component_index_default.py`、`test_update_assistant.py`、`test_update_assistant_plan.py`、`test_config_schema.py`、`test_config_migrate_api.py`、`test_secrets_store.py`、`test_secrets_api.py`。

## 2027-01-02：P1 第二批（工具元数据 / 结果信封 / 信任矩阵 / 配置迁移 / 并发 / 校准 / 图片）

### 工具元数据与结果信封

- `panel/core/tool_metadata.py` 为内置工具提供声明层；`tools_catalog.catalog()` 每工具新增平铺字段
  `timeout_ms`、`output_limit`、`dependencies`、`dependency_probes`、`vision_gate`、`snapshot`、
  `mutating`。`timeout_ms`/`output_limit` 只是声明，**不新增运行时强制中断或改写既有裁剪**；
  `mutating` 只用于结果信封的 `changed` 推断，不参与授权。`CATALOG_VERSION` 已包含这些元数据字段，
  因此元数据变化也会改变 `toolsSig`（不进文字工具差异提醒）。
- `panel/core/tool_deps.py` + `panel/tools_devread.py`：`env_info` 探测浏览器（Chrome/Edge/Firefox）、
  可选命令（pandoc/libreoffice/soffice/pdftoppm/pdftotext）、可选模块（docx/openpyxl/pptx/PIL）、
  截图/剪贴板后端与各工具就绪状态（`ready/partial/missing/unsupported`）；只查 PATH/固定路径/
  `find_spec`/固定环境，不启动浏览器、不安装、不联网，单项降级，按工作区缓存 60s。就绪状态不替代
  运行期错误。
- `panel/core/tool_envelope.py` 由 `panel/tools.py`（handler 后）与 `panel/agent/executor.py`
  （归档/裁剪后）统一补 `changed`/`effect_hash`/`meta`；旧字符串结果与旧字段兼容。只读
  `changed=False`；写工具用执行前后目标指纹（文件 size/mtime/≤1MB 内容摘要、目录最多 500 项摘要），
  无可靠证据 `changed=None`；失败 `changed=False`、`meta.status=error`，若观察到前后差异另记
  `meta.observed_change=True`。`meta` 含 `tool/kind/status/elapsed_ms/truncated/changed_source`，
  旧别名带 `canonical_tool`，Executor 追加 `archive_ref`；`ToolOutcome` 携带同一组字段供循环守卫。

### 信任矩阵与配置迁移

- **信任矩阵**：`panel/assets/ui/trust-matrix-core.js` / `trust-matrix.js`，`ui.html#trustMatrixSection`
  （模型卡 harness 功能内）；从 `/api/state` 的 `tools`、`trustPresets` 与当前卡字段构建，按来源/用途包/
  搜索/当前卡有效面筛选，逐工具显示权限、审批、T1–T4 限额与当前卡值（含草稿/自定义覆盖）。风险提示
  常量为 `TMC_WIDE_LIMIT=30`、`TMC_OPEN_LIMIT=200`、`TMC_WIDE_MIN=5`：高风险工具任一档 ≥30 标
  「明显放宽」；单工具 ≥200/负数或全部高风险工具 ≥30 标「全放开」；未全放开但至少 5 个高风险工具
  ≥30 标「大范围放宽」。矩阵只读；重置/导入只改 `trustDraft`，保存仍走原信任保存路径。
- **配置迁移**：`panel/core/config_migration.py` / `config_migration_plan.py`（纯函数预检/迁移）、
  `panel/api/post_config_migrate.py`（辅助）与 `post_sys.py::/api/config/migrate`、控制台
  `panel/assets/ui/migration-core.js` / `migration.js`（`ui.html#migrationCard`）。默认只读预检，返回
  `plan/sections/cards/tools/warnings/backup` 等，逐字段 diff、工具引用别名/稳定 ID、工具面变化、
  schema 版本与备份信息；页面加载仅从 `/api/state` 检测旧 schema 并提示，不自动 POST/迁移。
- 迁移规则：旧 `grep`/`search_codebase` → `search_text`；`custom_*`/`mcp__*` 稳定 ID 保留；旧卡显式转
  五维固定走 TLH `custom` 面，不把外部工具静默注入标准/办公/代码面；未知/缺失引用保留为
  `unresolved` warning；未来版本/坏类型/非法值不自动改写并给 warning。`apply=true` 时由路由注入备份：
  `backup_fn` 备份配置，`backup_check_fn` 用原始字节核验备份，成功后写入，`verify_fn` 调用
  `config_migration.verify_after` 检查字段落盘、schema 达标、幂等、未计划字段与密钥引用不变；失败返回
  错误且不写半截配置。不会自动迁移或自动重启。

### 并发策略

- `panel/core/tool_parallel.py` 新增信任档并发：T1/T2 上限 0（走原串行路径）、T3 上限 2、T4 上限 4、
  `custom` 跟随 `trust_base`（缺失/非法按 0）；旧夹具中的非 T 档值保留兼容。只允许 TLH 来源、
  ResourceGovernor 分类 `read`/`network` 且声明 `parallel-read`/`parallel-safe` 的只读工具进入并发；
  MCP/自定义/写/重型/执行串行（Executor 资源池照常限流）。批次内另有每工具（read 2、write/heavy 1）与
  每来源（TLH 上限、MCP/custom 1）信号量。
- `panel/agent/loop_parallel.py` 只对**连续自动只读段**并发：混合批次中连续只读段并发，其余（写/重型/
  待审批等）按原顺序逐个处理；待审批调用逐个排队，等待审批期间不占工具租约；结果/历史/事件按原顺序
  结算，取消/异常补终止回执。**不支持任意非连续混合并发**。Executor 的 ResourceGovernor 只做资源限流，
  不改变此批次边界。

### 信任校准

- `panel/core/trust_calibration.py`（分析/特征/回退）、`trust_calibration_model.py`（离线岭回归拟合、
  更新、校验、应用）、`trust_calibration_log.py`（可选脱敏本地日志）接入 `trust.py`。初判
  `E0 = P_total × Q(bpw)` 与 T1–T4 对应 12/24/50/100 轮次、既有 `level/max_rounds/reasons/e_score`
  保持兼容；MoE 用专家/激活专家元数据估算活跃参数量，缺失时保守回退总参数并标 `fallback`；结果含
  家族/模板能力信号与 `calibrated_e_score`/`calibration_applied`/`calibration_status`/
  `calibration_version`/`calibration_basis`/`calibration` 等元数据。无模型/样本不足/坏数据时保持初判。
- 仅在显式环境变量下加载模型/写日志：`TLH_TRUST_CALIBRATION_FILE`、
  `TLH_TRUST_CALIBRATION_LOG`、`TLH_TRUST_CALIBRATION_LOG_MAX`（默认 200，1..1000）。仓库不附带公开
  benchmark 数据，默认不拟合、没有已存在的实测拟合模型；离线拟合需要调用方提供本地观测，默认日志
  不开启。

### 图片上下文小修

`panel/agent/prompt.py::_slim_old_images` 统一处理 `attachment_ids` 与旧 `images`（data URL），按有效
图片位置保留最近 `keep` 张（默认 2，`KEEP_RECENT_IMAGES`）；被省略的消息同时清空其 `images` 展示引用
（新格式消息保留 `attachment_ids` 中未省略项、`images=[]`），防止 `to_api_message` 在 `attachment_ids`
被清空后回退读取旧 `images` 把已省略图片重新发送。只影响本次请求的克隆副本，不改落库历史；每张 512
token 的估算不变。

### 测试（P1 定向）

- 元数据/信封：`tests/test_tool_metadata.py`、`test_tool_deps_env.py`、`test_tool_result_envelope.py`。
- 信任矩阵/迁移：`tests/test_trust_matrix_ui.py`、`test_config_migration_p1.py`、`test_migration_ui.py`、
  `tests/js/trust_matrix_core.test.cjs`、`tests/js/trust_matrix_ui.test.cjs`、`tests/js/migration_core.test.cjs`、
  `tests/js/migration_ui.test.cjs`。
- 并发/校准/图片：`tests/test_parallel_tiers.py`、`test_trust_calibration.py`、`test_agent_prompt.py`。

## 2027-01-02：P0 遗留补齐（第二批 P0）

### 后台回合落库游标

- `panel/agent/runs.py` 的回合描述符新增 `since_seq`（已落库事件游标）与 `event_seq`（当前内存缓冲
  事件数）；`/api/agent/runs` 返回它们，`/api/agent/run` 与 `/api/agent/stream` 绑定落库提供者。
- `http_support.SessionSink` 每次写消息/推进会话后调用 `mark_persisted()`，游标只随落库推进；
  `since_seq` 不会跳过尚未落库的增量，`/attach` 仍接受 `since`/`since_seq`。旧字段保留；旧版本没有
  落库提供者时回退为当前事件数。该游标是重连/展示的落库位置，不改变事件重放协议。

### 第二批 P0 模块与接线

- **MCP**：`mcp_sse.py`（SSE 解析/泵/单行与总字节上限）、`mcp_sse_client.py`（旧版 GET endpoint +
  `Mcp-Session-Id`）、`mcp_idle.py`（stdio 空闲退出）与 `mcp_http.py`（http 的 JSON/SSE 响应兼容）；
  `idle_timeout_s` 进入 registry/CRUD/UI，默认 300、0 禁用、5..86400；空闲退出只清 TLH 启动的本地
  stdio 进程树/管道/temp，活跃调用不被杀，下次重启。`http` 会话在 `close()` 时尽力发送 HTTP DELETE
  显式终止（405/非 2xx/网络失败忽略）；初始化后另开独立 GET 事件流（`mcp_http_events.py`）
  监听服务端通知/请求，断线按退避重连并携带 `Last-Event-ID`，405/4xx 停止；服务端请求默认
  回 -32601，仅注入处理器并显式声明客户端能力时处理。
- **组件/更新**：`component_package*.py`/`component_restart_schema.py` 支持 node-package/python-package
  隔离安装（内容寻址 blob、SHA/SRI、包名校验、不跑 npm/pip/setup、组件自己的 `node_modules`/
  `site-packages`、依赖 blob 引用保护）；索引补齐 `mcp.filesystem` v3.0.0、`mcp.episoda` v1.1.2（PyPI python-package，社区第三方）与 `tlh` v0.3.1；
  `component_container*.py`/`component_process.py` 支持受控 docker/podman pull+image inspect（固定 digest、与变体 sha256 一致、无特权/不启动/不挂载、失败清理；无运行时 fail-closed）；`component_runtime.py` 支持顶层 `runtimes` 托管 Node 获取（独立 state/不改 PATH，`runtime_auto=True` 预检，默认安装 API 不开启；Python 运行时固定归档缺）；新增 `/api/components/container/status|runtimes/status|runtimes/install`；
  `mcp-config` 只在版本目录写建议文件，`/api/components/mcp-suggestion` 只读返回 `entry`/command/roots/
  profile=read/steps；MCP 管理页编辑区 `mcp-component-entries.js` 下拉列出已安装 active MCP 组件及只读
  入口路径，选定后「从组件填充」只填 stdio 表单，不保存/启用/发现。默认索引为 GitHub 资产配置
  `gh-proxy.com`/`gh-proxy.org`、为 npm tarball 配置 `registry.npmmirror.com` 镜像；`components.py::_ensure_blob`
  按官方 `url → mirrors` 顺序尝试，下载/来源失败或大小/哈希不匹配会换下一个源，候选均通过固定哈希才入缓存。
  `component_mirrors.py` 负责备用镜像顺序：官方 URL 固定优先，`mirrors` 可按环境变量
  `TLH_COMPONENTS_MIRROR_ORDER` 或 `[components] mirror_order` 重排（未列出镜像保持索引顺序），
  `component_fetch.source_urls` 与 `components._ensure_blob` 使用同一顺序；`/api/components/mirror-order`
  读写顺序、保存前备份配置，聊天设置「组件与下载」的 `mirror_order` 输入框可编辑。TLH 更新：
  `update_assistant_apply.py` 提供跨进程锁、等待退出、结果侧车；`post_update*.py` 提供
  `/api/components/update/status|check|stage|prepare|apply`；check/status 只读、check 默认只查本地索引（`network:true`/`TLH_UPDATE_CHECK_NETWORK=1` 可选查询 GitHub/npm，`update_assistant_upstream.py` 做 SSRF/重定向/大小/超时限制与缓存，失败降级，远端不生成资产哈希），
  apply 必须 `confirm=true` 且等待当前面板 PID 退出；`update-assistant.js`/`i18n-en-update.js` 仅在
  聊天设置「组件与下载」生成 TLH 更新卡片（控制台不再提供入口，也不加载 `update-assistant.js`）。重启/健康分离，`needsManualStart` 不回滚已通过健康检查的更新。真实 live
  退出/发布 zip 替换/浏览器或服务重启探测未验收。
- **自定义工具**：`custom_tools_writes.py` 接入 `custom_tools_exec.py` 与 `dynamic_exec.py`：
  `writes.params` 声明路径在动态调用前快照（仅 `snapshot=true`；失败拒绝执行）、执行后指纹对比、
  成功变化上报产物/`[产物]`，失败不报成功，trial 不建快照；`sandbox_profile`（`readonly` 默认/`workspace`，显式 `readonly` 与 `writes`/`snapshot` 互斥）、`memory_mb`（128..4096，默认 512）、跨进程存储锁（`<数据根>/.custom-tools.lock`，超时 `tool_locked`/API 409）已落地；Windows 用只读 AppContainer+Job 内存上限、Linux 用 Landlock/seccomp+RLIMIT_AS（每进程地址空间，非 cgroup/进程树合计）。
  `tools_custom_extra` 进入 `tool_surface.py`/`tool_surface_admin.py`/`modelcards_fields.py`/
  `config_migration.py` 与 UI（tools surface/picker/trust matrix/new card），`tool_dims.extra_custom_tools`
  为读侧字段；标准/办公/代码模式显式启用且 tags 支持当前 mode、min_tier<=tier；`custom` 模式忽略，
  旧卡默认不变。
- **资源**：`resource_estimates.py` 提供模型加载/Office/PDF/归档/后台估算；`resource_probe.py` 做真实
  VRAM/内存/磁盘只读探测（nvidia-smi argv+超时，失败降级未知）；`resource_shared.py` 维护跨进程模型加载
  租约账本（`model-load-leases.json`+`.lock`，`TLH_RESOURCE_STATE_DIR` 可覆盖，启动器临时记录 300s TTL，
  损坏 fail-closed），`resource_lease_cli.py` 供启动器/更新脚本调用；`resource_runtime` 的 model 池
  `load:<role>`、`JobRunner` 启停/切卡/池操作租约（切卡按资源总量预检、启动器停旧后复核）、后台/定时
  background 租约与 Office/归档 executor 字节门；精调运行期申请 `slot=tune` 租约，保活/start-llama 启动器
  与 TLH 更新重启检查接入共享租约；`tools.run`/`sandbox.run_tool` 直接路径经 `tool_gate` 申请工具池；
  容量配置 13 键由 `resource-status.js` 在「资源与并发」区编辑，经 `/api/tools/config` 局部保存（只变更键、
  备份、reload 元数据，需重启面板生效）。未接入/边界：直接绕过启动脚本的 llama-server 无法拦截；无
  nvidia-smi/非 NVIDIA 仅降级未知（无 AMD/Intel 探测）；共享租约轮询非严格 FIFO，面板卡住需 CLI 释放；
  真实 llama-server 加载/切卡/更新重启未在 live 验收。
- **编排**：`orchestration_worker.py` 以生成器事件泵把 worker `tool.approval` 实时送入根事件流，
  `orchestration_state.ConversationRun.approvals` 记录归属与决策；`orchestration_resume.py`、
  `orchestration_spawn.py` 与 `api/orchestration.py` 实现 `/api/orchestration/resume|abandon`；控制台
   `orchestration-detail.js`（`ui.html#orchestrationOpsGroup`）展示详情并二次确认续跑/放弃。续跑仅限有
  剩余步骤且父预算未耗尽的 `interrupted`/`cancelled` plan_execute，不重放已完成/有副作用步骤、与父
  运行共享预算计数（父已用/上限/用量注入新回合，预算耗尽拒绝续跑）、同父
  只续跑一次；`manager_worker` 也可续跑未完成 worker（保留已完成 worker/结果与同一 worker id/审批归属，不重新规划）；审批票据持久化（`approval-tickets.json`，墓碑/过期/父取消撤销），重启后可继续批准/拒绝但不会自动重放死掉回合；不恢复进行中的流式/工具/worker 内部状态，已返回部分流式文本只保留历史。
- **上下文/事件**：`context_guard.py` 已接入 loop 每次请求前（含强制收尾）：按校准 chars/token、工具
  schema、最近 2 图（512/占位）与上一轮 usage 估算；软线缓存高且未近硬线延后摘要；硬线先裁剪最旧工具
  结果为带 ref 占位（force archive，复用 ref），再摘要最早历史，最多 5 步；只改请求视图/摘要指针，
  不改落库；摘要成本入同一账本；仍超限/摘要失败/无内容发 `context_overflow` + `turn.finished(error)`
  且不发超窗请求。历史图片裁剪仍按有效位置保留最近 2 张并清展示引用，不改落库、512 token/张不变。

### 第二批 P0 定向测试

- MCP：`tests/test_mcp_http.py`、`test_mcp_registry.py`、`test_mcp_runtime.py`、`test_mcp_sandbox.py`、
  `test_mcp_ui.py`、`test_mcp_api.py`、`test_p0_components_mcp_api.py`、`tests/js/mcp_servers_ui.test.cjs`。
- 组件/更新：`tests/test_components_packages.py`、`test_p0_components_mcp_api.py`、
  `test_update_assistant.py`、`test_update_assistant_plan.py`、`test_update_assistant_api.py`、
  `test_update_assistant_e2e.py`；临时安装根真实外部助手 e2e 与真实 live 验收分开记录。
- 自定义/资源：`tests/test_custom_p0_remainder.py`、`tests/js/custom_tools_p0.test.cjs`、
  `test_resource_p0_limits.py`、`test_resource_bytes.py`、`test_resource_background_scheduler.py`、
  `test_resource_config.py`、`test_resource_status_ui.py`。
- 编排/上下文/游标：`tests/test_orchestration_approval_bubbling.py`、`test_orchestration_resume.py`、
  `test_orchestration_api.py`、`test_console_orchestration_detail_ui.py`、
  `test_chat_orchestration_approval_events.py`、`test_context_auto_degrade.py`、
  `test_agent_runs_cursor.py`、`tests/js/orchestration_detail.test.cjs`。

## 2027-01-02：模型卡 LoRA 适配器与技能（v0.3.2）

### LoRA 适配器

- **存储/配置**：`panel/core/lora_store.py` 管理 `<数据根>/loras/`（manifest + `files/<id>.gguf`）：
  流式 sha256/拷贝、内容去重、同名不同内容冲突、跨进程锁与原子写、删除确认时列出受影响模型卡
  （role/label）并在确认后清理所有卡引用；只删 TLH 副本，不删操作者原文件；缺失文件在清单可见。
  `panel/core/card_loraconf.py` 统一读写卡段 `lora_enabled` / `lora_scales`（base 即 `[gpu]`）并校验
  ID/scale；`panel/modelcards_build.py` 暴露 `lora_enabled/lora_scales/lora_scale_issues/lora_scale_warnings`。
- **API/保存**：`panel/api/post_loras.py` 提供 `/api/loras/list|import|delete` 与 `/api/model/lora-scale`
  （只写该卡该 ID 的缩放）；`panel/ops.py::_apply` 经 `card_loraconf.card_payload_updates` 只写本次 payload
  携带的键，并在写入前经 `core.lora_budget.apply_save_guard`（→ `save_guard` → `lora_args.conflict_check`）
  拒绝“结构化 LoRA + 全局/卡段 `--lora*` 文本”并存（409，不自动改写 extra_args）。
- **启动**：`panel/core/lora_args.py` 按 llama-server `--help` 探测能力生成参数（优先 `--lora-scaled`，
  仅 `--lora` 且 scale 全为 1.0 时回退；有缩放却只有 `--lora` 或两者都缺 → 明确失败不启动）；
  `panel/lora_cli.py` 供启动脚本调用。Windows（`scripts/start-llama.ps1` / `start-llama-common.ps1`）与
  Linux（`scripts/start-llama-common.sh`，通过 RETURN trap 注入，不改 Linux-only `start-llama.sh`）的
  正常启动、保活、常驻与精调候选统一带同一 LoRA；scale=0 仍加载占资源。
- **运行时缩放**：`panel/core/lora_runtime.py` 只在下一回合开始前、任何模型请求（含自动摘要）之前，
  由 `agent/runtime.py::sync_lora_for_turn`（API `_prepare` 与 CLI 共用）调用：GET `/props` +
  `/lora-adapters` 读取该运行实例的构建与适配器（按实例返回的路径/顺序/id 映射，不跨实例复用索引），
  只 POST 已加载的启用项 `[{id,scale}]` 并回读校验。实例 build 必须 ≥ b12410（llama.cpp PR #30367 修复
  改 scale 后复用旧权重 KV/前缀缓存的问题）；旧版/未知构建明确拒绝。无运行实例 no-op（只保存）；已启用但
  实例未加载的项写 `unloaded/needs_restart`、面板日志提示“需应用并重启”，不假装生效、不阻塞回合；接口/
  回读失败抛 `LoraSyncError` → API 400 / CLI 非零退出且不请求上游，下一条消息重试（不缓存失败）。
- **预算/推荐/精调**：`panel/core/lora_budget.py` 把结构化与旧式 `extra_args` LoRA 的文件大小按保守上界
  计入显存、峰值、溢出、ngl/ctx 与 MoE 放置估算，并接入 `resource_estimates` / `resource_runtime` /
  `recommend` / `tuning*` / `tuner*`；结果关联启用集合标识（集合或文件变化视为过期，仅 scale 变化不使
  显存结果过期）。无法识别的旧式 LoRA 文本（预算不可信）拒绝保存/精调并提示迁移。
- **前端**：控制台 `panel/assets/ui/model-assets-core.js` / `model-assets-card.js` 实现全局区上传/列表/
  预览/删除确认与模型卡内启用/缩放（缩放防抖 + 失焦自动保存、失败重试；勾选纳入 dirty，scale 不纳入），
  模型卡不提供上传/删除入口；`panel/ui.html` 的全局区与卡内「文件」区挂载。多选由 `window.pickFiles`
  （`panel/assets/ui/pick-file.js`、`panel/core/pickfile.py`、`panel/api/post_sys_files.py`、
  `chat-app/src/PickFile.cs`）提供：Windows PowerShell OpenFileDialog 多选、Linux zenity
  `--multiple --separator '\n'` / kdialog `--multiple --separate-output`（kdialog 无 `--separator`）；
  仅 kind `lora`/`skill` 开启多选，单文件 `pickFile` 与既有 kind 行为不变。

### 技能

- **存储/解析**：`panel/core/skill_store.py` + `skill_doc.py` 管理 `<数据根>/skills/` 的自上传 `.md` 与
  `panel/skills/*.md` 内置只读技能（`builtin_concise-answers` / `builtin_code-review` /
  `builtin_explain-clearly`，默认未启用）；上传项 ID 为正文 sha256 全 64 位；只接受 `.md`（上限 2 MiB）、
  空文件/同名不同内容/缺失文件报错可见，内容去重；frontmatter 只接受 `name`/`description` 字符串并仅用于
  展示，正文才注入；解析失败返回 `parse_error` 并把整份文本作为普通 Markdown 回退；内置不可删。
- **API**：`panel/api/post_skills.py` 提供 `/api/skills/list|get|import|delete`（删除确认语义同 LoRA）。
- **注入**：`panel/agent/prompt.py::assemble` 新增可选 `skill_block`；唯一 system 内部顺序固定为
  模型卡提示词 → 技能块 → 摘要 → 权限/工具提醒；`sysOverride` 只替换模型卡提示词、不影响技能；
  未启用时不产生该段；`skill_store.build_skill_block` 按固定顺序（内置按文件名 casefold、上传项按显示名+ID）
  生成 `【已启用技能】` 头与 `=== 技能：{name} ===` 条目，frontmatter/description 不进入上下文。
  `agent/runtime.py::skill_block_for` 在回合准备阶段组装；`api/agent.py::_prepare` 与 `panel/cli.py`
  都传入 `run_turn`；缺失/不可读在调用上游前明确失败（API 400 / CLI 退出非零），不静默忽略。
  技能不改变工具面、权限、信任、审批或沙箱（见 `docs/TOOLS.md`）。

### 测试与守卫

- 新增：`tests/test_lora_store.py`、`test_lora_modelcard.py`、`test_lora_api.py`、`test_lora_args.py`、
  `test_lora_budget.py`、`test_lora_cli.py`、`test_lora_launcher.py`、`test_lora_runtime.py`、
  `test_lora_recommend.py`、`test_lora_tuning.py`、`test_lora_integration.py`（API/CLI 同步与 `/api/apply`
  冲突门）、`test_skill_store.py`、`test_skills_api.py`、`test_skill_injection.py`、`test_model_assets_ui.py`、
  `test_pick_files.py`、`tests/js/model_assets_card.test.cjs`、`model_assets_global.test.cjs`、
  `pick_files.test.cjs`。
- `test_lora_launcher.py` 需要 Linux-only 的 `start-llama.sh`：在 main 基线本地跳过，Linux CI 分支实际运行。
