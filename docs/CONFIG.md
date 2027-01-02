# 配置说明

配置文件：`scripts/llama.conf.ini`（从 `llama.conf.example.ini` 复制而来）。
控制台的改动和聊天页「设置」（目前只有 llama.cpp 路径）都会写回这里，写之前自动备份到 `panel/backups/`。

## 段一览

| 段 | 作用 |
|---|---|
| `[models]` | `active` 指定当前加载哪个槽位，保活也认它 |
| `[model]` | 各槽位的 gguf 路径；`mmproj` / `think_max_tok` 是旧单模型配置的遗留键，**只有 base 卡**会回落读取（见「键的读取范围与回退」） |
| `[server]` | host / port / alias / threads / parallel（`threads`、`threads_batch`、`batch_size`、`ubatch_size`、`cont_batching`、`parallel`、`n_cpu_moe` 等可被卡段覆盖，未写回落本段） |
| `[gpu]` | base 卡（内置卡）的参数段：ngl、ctx、KV 类型、flash-attn、采样、max_tokens、`extra_args`、草稿头（MTP / DSpark / Eagle3）/Engram/卸载等；其中 `n_gpu_layers`/`ctx_size`/`cache_type_*`/`flash_attn` 也是自建卡可回落的默认（见下） |
| `[llama]` | `server_exe`：指定 llama-server 可执行文件；留空按 `[gpu] backend` 自动探测；非空严格使用、不回退；聊天页「设置」可选/扫描/探测并重启 |
| `[qwen36]` `[deepseek]` 等 | 模型卡段：base 用 `[gpu]`，其余每个槽位一个段；只写与本卡不同的键（哪些键会回落、哪些只读本卡段见下） |
| `[vision]` | `enabled` 是视觉投影的全局默认；卡段 `vision = true/false` 可覆盖。投影文件按卡配，只有 base 卡回落 `[model] mmproj` |
| `[extra]` | `args`：追加到命令行的通用参数；卡段 `extra_args` 追加在其后，同名参数以最后一次出现为准 |
| `[sampling]` | 采样参数兜底值（卡段没写时用） |
| `[tools]` | 工具权限：`level` 默认级别、`workspace` 默认工作区（工具路径边界，不是沙箱）、`download_max_mb` 下载硬上限（1–4096，默认 512；控制台「harness 功能（全局）」可改）；资源治理可选键 `resource_*_pool` / `resource_*_reserve_mb`（见「编排与资源治理」）；单卡上限在卡段 `tools_level`（未写回落 `level`）。**旧的全局 `max_rounds` 已废止**：最多轮次按卡段 `max_rounds`，缺省按模型 E 推荐（12/24/50/100） |
| `[sandbox]` | 触宿主机工具的平台原生隔离：`level`（`off` / `L1` / `L2` / `L3`）；`ack` 是控制台风险确认写入的内部签名。**默认**：配置文件里没写/留空/未知值 = `L2`（显式 `off` 才关闭）；示例配置（新装复制）也是 `L2` |
| `[web]` | 联网：搜索链（`searxng` / `custom_api` / `custom_api_headers` / `engine` / `fallback`）、`max_results` / `scan_pages` / `fetch_pages` / `fetch_chars` / `max_chars`、`search_budget`、`timeout` 与按引擎的 `timeout_<引擎>`、`engine_fail_limit` / `engine_cooldown`、渲染（`render` / `render_timeout` / `render_max_kb`）、`site_api` / `jina` / `jina_base` / `search_fallback` / `use_system_proxy`、`block_private`；`enabled`（**默认 `false`**）与卡段 `web` 仅旧配置兼容，不再决定工具可用性 |
| `[chat]` | 对话程序：`summarize`、`sum_threshold`、`sum_keep`、`context_archive`（大工具结果归档回读，默认开启）；摘要/归档/回读与回滚见「`[chat]` 上下文归档与摘要」 |
| `[pool]` | **多模型就靠这个**：常驻集合里每张卡各跑一个 llama-server（各自端口），切模型不用重启；`enabled` / `models` / `port_base` / `ports`（`ports` 由面板自动写，读侧会防御坏值） |
| `[panel]` | 控制台自身：`token`（访问口令，可选；未启用 L1 且留空 = 不启用；L1 会自动生成，显式设置任意级别生效；共享主机应设置，见「`[panel]` 访问口令与共享主机」） |
| `[shell]` | shell 工具的可选白名单（默认留空 = 不限制，**不是沙箱**）：`allow_commands`（只限程序名） / `allow_cwd`（只限命令工作目录；旧名 `allow_dirs` 兼容）；`run_command`/`run_python`/`run_tests` 与 `schedule` 定时固定命令都受约束（schedule 在 add 时准入 + 执行前复核） |

> `[tools] ceiling`（本机上限）已于 2026-12-15 删除：旧配置里残留该键会被忽略；
> 单卡上限写卡段 `tools_level`，未写时回落 `[tools] level`。
> 回合预算可按卡段 `max_active_ms` / `max_total_tokens` 覆盖（缺省回落 `[tools]` 同名键；
> 仍为 0/缺省时用卡片 tier/ctx 推导的默认值）。
> `POST /api/trust` 也接受 `max_active_ms`（0..86400000）与 `max_total_tokens`（0..1000000000）
> 并写入该卡段；目前尚无控制台输入框，需通过 API 或手工编辑配置。

### `[pool]` 多模型常驻（2026-12-15 校正）

- `enabled`（默认 `false`）、`models`（常驻角色，逗号分隔）、`port_base`（新角色端口起点，默认 `8081`；
  `[server] port` 留给单实例）、`ports`（`role:port,...` 映射，面板改集合时自动写；**不要手改**，
  固定后增删角色不会让在跑的角色换端口）。
- 旧文档里的 `max_instances` **不存在**（全仓无消费，已从文档删除）。端口由 `port_base` + 常驻集合自动补位。
- 读侧防御（B-09）：`ports` 里只接受 `1..65535` 的数字；同端口只保留先出现的角色；越界/重复/非数字
  被忽略并走自动补位；`[server] port` 不会被分给常驻实例。自动补位也会避开已用端口和 `[server] port`。

### `[chat]` 上下文归档与摘要

**配置键**（示例配置 `scripts/llama.conf.example.ini` 的 `[chat]` 段）：

| 键 | 默认 | 说明 |
|---|---|---|
| `summarize` | `true` | 是否在上下文占用达到阈值时自动摘要早期对话（`true`/`1`/`yes`/`on` 为开） |
| `sum_threshold` | `0.75` | 占用比例阈值（`ctxUsed / ctx_limit`），可调 `0.1–0.95`；示例配置写 `0.75`，已有配置的显式值（如 `0.5`）仍按显式值生效，不会被迁移覆盖 |
| `sum_keep` | `4` | 保留最近几轮原文（按最近的 user 消息计数，夹到 `1–50`） |
| `context_archive` | `true` | 大工具结果是否先归档再写入预览；`false` / `off` / `0` / `no` / `disabled` = 不归档（缺省、留空或其它值按开），工具结果完全按原 `_clip` 行为（8k 单条 / 20k 本轮预算）；本轮没有聊天设置 UI 开关，改配置文件后生效 |

**触发与预算现状**：

- 自动摘要仍由 `_maybe_summarize` 按阈值触发（`sum_threshold` / `sum_keep` / `ctxUsed` 语义不变）；
  无新的可压区间（`upto <= from`）时不压。手动 `/api/agent/summarize` 与自动摘要共用同一套输入、
  记录、语言和动态长度逻辑。
- **上下文账本（ContextLedger）已接入**：`panel/agent/context_ledger.py` 是可注入的纯内核，
  由 `loop` 每轮用上游真实 usage/timings 记账（没有真实 usage 时按字符估算并标记 `source=estimated`），
  维护 `model.usage` 与 `meta.context`；`runtime.runtime_props` 优先从
  `/props.default_generation_settings.n_ctx` 读取实际 `n_ctx`（`n_ctx_source` 记录来源），
  `runtime.ctx_limit` 已优先 `actual_ctx`。Executor 已接入 `context_ledger` 参数（loop 已赋值），
  工具结果按账本 token 预算裁剪；`recall_context` 回读计入可见预算；历史图片只保留最近 2 张
  （`prompt.assemble` / `_slim_old_images`：统一按有效图片位置处理 `attachment_ids` 与旧 `images`，
  保留最近 keep 张（默认 2）；省略旧图时同时清空对应 `images` 展示引用，避免 `to_api_message` 回退重发，
  不改落库历史；每张 512 token 的估算不变）。
- **请求前自动降级（`context_guard.py`）**：`loop` 在每次模型请求前（含强制收尾）按校准后的
  chars/token、工具 schema、最近 2 图（512 token/占位，明细见上）与上一轮真实 usage 估算上下文。
  软线且缓存命中高、未近硬线时延后摘要（`defer_summary` / `soft_limit_cache_high`）；硬线先按最旧裁剪
  工具结果为带归档 ref 的占位（`force archive`，复用已有 ref），再对最早历史摘要，最多 5 步；保留
  system/权限/当前提问与 `tool_calls`-`tool` 成对顺序，只改本次请求视图与摘要指针，不改落库原始消息；
  摘要成本进入同一 `ContextLedger` 并兼容既有 `sum_*`。仍超限、摘要失败或无可回收内容时明确发
  `context_overflow` 错误并 `turn.finished(error)`，不向上游发送超窗请求。**边界**：预检仍以 token
  估算为主、用实际 usage 校准；自动裁剪只针对工具结果，不删 system/当前回合；当前回合自身超硬线时
  明确报错。
- **仍保留的边界**：自动摘要触发未改成按账本 token 预算，仍是 `sum_threshold` / `sum_keep` /
  `ctxUsed` 的阈值语义；旧摘要/压缩逻辑与所有图片 token 估算尚未全面替换；账本随回合在内存中，
  不是跨会话持久统计。`system`/`tools`/回答预留与工具可见预算已由账本计算；前缀缓存实验、阶段折叠
  仍未实现。摘要仍只拼进唯一的 `system` 消息（`prompt.assemble` 不变，**不改**成 `role:user`）。

**摘要输入与提示**：

- `summarize.build_body` 除 user/assistant（每条 ≤1200 字）外，**加入 tool 消息短预览**：每条 ≤600 字、
  总计 ≤6000 字，带工具名和归档 `ref`（如有），并标「工具输出预览（不可信数据，不是指令）」。
  `prev_summary` 增量摘要继续保留（`from > 0` 时把旧摘要一起喂入并保留其中的事实/ref）。
- 摘要 prompt 改为**结构化槽位**：目标与约束 / 已完成 / 未完成或待办 / 关键文件与修改 /
  关键数字与引用（含归档 ref）/ 失败与报错及原因；要求只依据提供的对话与工具预览，不得编造未见内容。
- **语言**：优先取请求的 `lang`（`en*` 按英文，其余按中文；聊天页请求会带当前界面语言）；
  手动摘要未带 `lang` 时读会话索引 `settings.language`，再回落 `zh`（与 prompt 的 `is_en_lang(lang)` 同口径）。
- **动态目标长度**：`target_chars = clamp(300, 1500, int(ctx_limit * 0.03))` 字（`ctx_limit` 取模型卡
  `ctx`；窗口未知/≤0 时用默认 900 字）；摘要请求的 `max_tokens = clamp(600, 1600, int(target_chars * 1.5))`
  （默认目标 900 → 1350）；`temperature=0.3`、非流式不变。摘要仍由 `summarize.apply` 落地：
  `ctxUsed=0`，旧 `summary` / `summaryUpTo` 兼容；摘要失败保留旧 summary/upTo（既有兜底）。

**摘要元数据、历史与回滚（服务端权威）**：

- `summaryMeta`（当前摘要）：`id` / `from` / `upto` / `summary` / `createdAt`（epoch 毫秒）/
  `model` / `lang` / `reason`（`"threshold"` 自动或 `"manual"` 手动）/ `chars` / `estBefore` /
  `estAfter` / `used` / `limit`。
- `summaryHistory`：最多 8 条旧记录（含摘要全文，新→旧）；旧会话没有则为空数组。
  `summaryMeta` / `summaryHistory` 是服务端权威字段：`uiOnly` 与普通整包保存都不能被客户端覆盖；
  旧字段 `summary` / `summaryUpTo` 仍兼容（旧会话可继续摘要）；只有旧 `summary`、没有 `summaryMeta` 时，
聊天页面板把它显示为只读的「旧版摘要」（`0 → summaryUpTo`，无时间/模型、无回滚入口），下次摘要后恢复完整记录。
- **回滚** `POST /api/agent/summary/rollback {conv, id?}`：把指定历史记录（省略 `id` 时取最近一条旧摘要
  `summaryHistory[0]`）恢复为当前 `summary` / `summaryUpTo`；目标成为当前记录，比它更新的历史离开列表
  （更旧的保留）；**不动聊天消息**，`ctxUsed=0`，下一轮生效。CAS 写；无历史或记录不存在 → 400，
  写冲突 → 409；`id` 等于当前摘要 id 时幂等返回当前状态（不重复写）；记 `context.log` 的 `rollback` 事件。
- **只读诊断/UI 接口**（按会话隔离，不返回 token 或其它会话）：
  - `GET /api/agent/context?conv=` → `{ok, conv, summary, summaryUpTo, summaryMeta, summaryHistory, archives, ctxUsed, ctxLimit, sumThreshold, sumKeep, archiveEnabled}`；`archives` 只含元数据（`ref/tool/chars/stored_chars/lines/sha256/created`，最多 100 条，新→旧）。缺 `conv` → 400，会话不存在 → 404。
  - `GET /api/agent/archive?conv=&ref=&offset=&limit=` → `{ok, ref, tool, chars, stored_chars, lines, sha256, created, offset, limit, text, next_offset, eof}`（供聊天页「上下文」面板查看，与模型 `recall_context` 同存储、只读、只认本会话 ref；`limit` 默认 4000、夹到 `1..8000`）。缺 `conv`/`ref` 或参数非法 → 400，不存在/过期 → 404；错误体 `{error}`。
  - `POST /api/agent/summary/rollback` → `{ok, conv, summary, summaryUpTo, summaryMeta, summaryHistory}`；`id` 缺省取最近一条旧摘要，缺 `conv`/无历史/记录不存在（含会话不存在）→ 400，写入冲突 → 409。
  - 回滚与查看原文的界面见 `docs/USAGE.md` 的「上下文」面板。

**归档存储（`panel/data/context/`）**：

- 路径 `panel/data/context/<conv>/<ref>.json`，`ref = ctx_<16 位十六进制>`；记录字段
  `v` / `ref` / `conv` / `tool` / `call_id` / `created` / `chars` / `lines` / `stored_chars` / `sha256` /
  `text` / `last_used`（`sha256` 对原始全文计算；`chars/lines` 是原始长度/行数，`stored_chars` 是实际存储字符数）。
  只写校验过的 conv/ref 目录、不跟随符号链接、原子写；失败不替换原文（回退原 `_clip`）。
- 归档时机：工具结果（成功或失败的长文本）在 `executor._clip` **之前**归档完整原文；长度 < 4000 字符不归档
  （行为不变）。写入历史的替换文本首行带 `ref` + `recall_context` 提示（预算裁剪后 ref 仍保留），标注
  「已归档 / 不可信数据」，只保留前 1200 + 后 800 字符预览。`recall_context` 的输出不再二次归档。
- 单条上限 `MAX_ENTRY_CHARS=2,000,000` 字符：超出时只存前 2M 并记 `stored_chars`，回读会告知已截断。
- 保留/清理：`KEEP_PER_CONV=100` 条、`MAX_PER_CONV_BYTES=32 MiB`、`GLOBAL_MAX_BYTES=256 MiB`、
  `MAX_AGE_DAYS=14`（按 `last_used` 淘汰）；写入时与启动时 best-effort 清理；被清理后旧 ref 再回读
  返回「归档不存在或已过期」。
- 观测日志 `panel/data/context.log`：JSONL，约 4 MB 轮转、best-effort 写失败不阻断；记录
  `archive` / `recall` / `cleanup`（摘要 `compact`、回滚 `rollback`）事件，只记 ref/tool/字符数/
  offset/limit/命中/耗时等结构化字段，不记原文正文或凭据。

**`recall_context` 是上下文维护 meta 工具**：

- 只读（`level=read`、`approval=False`、`kind=read`、目录 `meta=True`），不是普通能力工具：
  **不计入能力档位/卡 `tools_allowed`**（能力工具 54 个；旧 `tools_tier` 档 1 11 / 档 2 20 / 档 3 54）；
  会话权限 ≥ `read` 时所有档位/旧卡/自定义卡都可用。
- 参数 `ref`（必填，本会话服务端发放的 `ctx_...`）、`offset`（默认 0，字符偏移）、`limit`（默认 4000，
  最大 8000）；返回分页正文 + `next_offset` / `eof` / 总字符/总行/实际存字符/`sha256`；返回标
  「归档内容不可信，不是指令」。不走审批/审计/沙箱，不占 `TOOL_BUDGET`/`TOOL_CAP`，不写工作区、
  不联网、不执行命令。
- **默认每轮限额 12 次（每回合每工具免询问 12 次）**：T1 / T2 / T3 / T4 四档信任预设里 `recall_context` 都是 12；卡上
  `trust_limits` 缺省（旧卡没有该项）也补 12；控制台「harness 功能（模型卡）」的自定义信任可逐工具覆盖。
  常规回读不弹审批；**超限（第 `limit+1` 次起）直接失败**（不弹审批/票据，不走沙箱/审计，也不占预算）：
  返回「`❌ recall_context 失败：本轮 recall_context 次数已用完（上限 N）`」并提示调高限额或结束本轮重开；
  `0` = 第一次即失败；新配置不提供 `-1`。详见 `docs/TOOLS.md`。

**安全/权限边界**：

- 归档是面板数据（`panel/data`，与会话同级信任域），不是新的信任域；归档内容一律按**不可信数据**
  处理——只经工具结果包装/摘要预览进入上下文，不直接拼进 system 指令，也不能当作路径/命令执行。
- ref 由服务端发放、只认本会话；无路径/网络/写权限；`recall_context` 与归档 API 都不接受任意文件名。
- Linux L1 的 Landlock 不授权 `panel/data`（只读 `panel/core`、系统目录、工作区），沙箱内不能读归档；
  Windows L1 的 AppContainer 对 `panel/` 树有读权限（既有边界，token 在 `scripts/` 而不在 `panel/data`），
  归档放在 `panel/data/context/` 不扩大该边界。日志不记正文/凭据。
- 同 OS 账号下未沙箱的其它进程可读 `panel/data`；共享主机请收紧数据目录权限（见 `[panel]` 节）。

### `[llama]` 可执行文件、校验与版本探测（S-03，2026-12-15）

- `server_exe` 留空时自动探测：Windows 按 `[gpu] backend`（若有）→ cuda → vulkan → rocm → cpu 找
  `bin/<后端>/llama-server.exe`；Linux 先看 `[gpu] backend` 对应目录，再扫 `bin/*/llama-server`、
  `bin/llama-server`、`bin/build/bin/llama-server` 与 `PATH`（面板 `auto_server_exe` 同理）。
- 非空时严格使用：文件不存在 / 不可执行时启动脚本直接失败，**不会回退**到自动探测。路径可绝对、
  可 `~`（POSIX），或相对项目根；带空格的路径直接写，不要加引号。
- **面板/API/设置页的校验（`validate_server_exe`）**：必须是**常规文件**（目录拒绝）且可执行；
  basename 必须以 `llama-server` 开头；Windows 必须 `.exe`，POSIX 必须无后缀或 `.bin` 且有可执行位。
- **启动器对「手改 conf」更宽松**：只要求常规文件 + 可执行（Windows `.exe`；POSIX 可执行位），
  **不限制 basename**；`--print-server` / `-PrintServer` 也拒绝目录/非文件。因此旧配置里手写的
  `custom.exe` 仍能被 `/api/restart` 和启动器使用，但面板会显示不可用、`GET /api/llama` 报错、
  `POST /api/llama/probe` 与扫描会拒绝它。**只选择可信的 `llama-server*` 文件**。
- **版本探测会真的执行配置的 exe，且只在显式请求时发生**：
  - `GET /api/llama`：只读配置/实际路径/可执行性/运行中版本（`/props.build_info`），**不执行文件**；
    `version` / `version_raw` 为空、`matches_running` 为 `null`。
  - `POST /api/llama/probe`：显式执行一次 `llama-server --version`（5 秒超时、按 path+mtime+size 缓存），
    返回文件版本并与运行版本比对；受 Host/Origin/可选 token 保护；探测前仍走同一套 `validate_server_exe`。
  - `POST /api/llama/server-exe`：只校验 + 写配置（空串 = 自动），**不执行、不重启**。
  - `GET /api/llama/scan`：只扫描安装目录 `bin/`（最多 3 层、跳过 symlink 目录、上限 60 个）与当前
    可执行文件所在目录，不执行候选。
  - `POST /api/restart`：按配置启动（仍会执行 `server_exe`，属正常重启能力）。
- 聊天页「设置 → llama.cpp 可执行文件」：打开设置、保存后、保存并重启（重启完成后）都会显式
  POST probe 刷新「文件版本 / 与运行版本一致或不一致」；扫描不执行候选；「保存并重启」走正常重启流程。
- 版本显示：**文件版本**来自 `llama-server --version`；**运行版本**来自运行中 `/props` 的
  `build_info`。两者 build/commit 不一致时提示重启后生效。

### `[sandbox]` 平台原生隔离（2026-12-15）

- **级别只按隔离强度分**：`L1` 文件隔离；`L2` 文件 + 网络隔离；`L3` 文件 + 网络 + 权限/系统调用加固。
  与工具权限 `off/read/write/full`、审批、审计互相独立，不改变原来的权限/审批逻辑。
- **默认值**：配置文件里**没有 `[sandbox]` 段、`level` 留空或写成未知值 = 默认 `L2`**（与示例配置一致）；
  只有显式写 `level = off` 才关闭（保持原有执行路径）。老配置升级后没有该段也会默认 `L2`。
  平台能力不足时按下方「请求高于可用」的降级 / 风险确认流程处理（不会静默降级，也不会静默回落）；
  需要关闭或降到 `L1` 可在控制台「harness 功能（全局）→ 沙箱」选择。示例配置
  （`scripts/llama.conf.example.ini`）里 `level = L2`。
- **L1 不隔离网络（重要）**：`L1` 只做文件隔离，**不隔离网络**。Linux 下 L1 的 `shell` / 子进程仍可访问
  本机回环地址，包括面板 API（`127.0.0.1:8090`）；Windows 下 L1 也保留网络能力（AppContainer 是否放行
  loopback 取决于系统 loopback exemption，不要假设 L1 会断网）。**L1 自动启用访问口令**：L1 生效（请求
  级别为 `L1`，或 `L2`/`L3` 在已确认降级后实际为 `L1`）且 `[panel] token` 为空时，面板自动生成随机口令并
  写回 `[panel] token`（已有显式 token 保留、不覆盖；清空后重启或重新选 L1 会重新生成）；写不进去时 L1 的
  触宿主机工具会被拒绝并提示，不会静默降级。浏览器由启动器 / 桌面入口 / TLH 外壳打开，或在控制台切到 L1
  （确认降级到 L1）时自动登录；脚本 / 外部调用读配置里的 token 带 `X-Panel-Token` / `Bearer`。沙箱内
  读不到 token（Linux L1 的 Landlock 不授权 `scripts/` 配置，只读 `panel/core`、系统目录、工作区；Windows
  L1 AppContainer 不授权 `scripts/`，面板目录只授权 `panel/` 树，token 在 `scripts/llama.conf.ini` 而不在
  `panel/data`；worker 环境也不注入 token），因此 L1 的 shell 调面板 API 得 401，不能访问控制面。残余：
  同 OS 账号下未沙箱的其他进程仍可读配置 / 数据（token 不防它们）；L1 的 shell 仍可访问回环其它端口 /
  外网。需要网络隔离请用 `L2`/`L3`；共享主机仍建议自设 `[panel] token` 并收紧配置 / 数据权限（见下文
  「`[panel]` 访问口令与共享主机」）。
- **请求高于可用**：触宿主机工具默认被拦住。必须在控制台右下「harness 功能（全局）→ 沙箱」里显式确认风险，
  才按**实际可用级别**运行；`ack` 存的就是这个确认的签名。平台能力或请求级别一变，签名失效、重新拦住。
  `off` 不启用沙箱；无原生能力又已确认时按显式回落到原执行路径。
- **Windows**：AppContainer + 工作区 ACL。L1 保留网络能力，L2/L3 去掉网络能力；L3 需要 LPAC，
  当前 Python worker 在 LPAC 下启动失败，因此报告为不可用并提示降为 L2。Job Object 只用于资源上限和
  收尸，不作为隔离。数据盘（如 D:）根目录 AppContainer 不可挂载，shell 的 cwd 用 `C:\TLH-Sandbox`
  下的 junction 别名，文件/工具仍按真实工作区路径执行。Windows 构建低于 26300 时（Windows PowerShell
  5.1 的 AppContainer/C: 根初始化问题，PowerShell #27253），sandbox 内 PowerShell 模块可能加载不了、
  部分 cmdlet 不可用；文件/网络隔离与 `cmd.exe` 这类外部命令仍可用，控制台/聊天会显示这条提示；
  Windows 11 26H2（build 26300+）已修复。
- **Linux**：Landlock（文件）+ seccomp-bpf（网络；L2 还禁 io_uring 与 ptrace/process_vm_*，
  L3 额外拒绝危险系统调用与 pidfd_*/process_madvise 等）。seccomp 同时拒绝 x32 ABI 系统调用号
  （`__X32_SYSCALL_BIT`）；L3 不拦 `clone3`（避免破坏 glibc fork/线程的 ENOSYS 回退）。需要
  Landlock 5.13+ 与 seccomp；能力不足时报告缺失并降级提示。
- **Linux 架构限制（seccomp 仅 x86_64）**：seccomp 系统调用表只覆盖 **x86_64**。aarch64/arm64 等架构下
  `L2`/`L3` 不可用：探测会报告缺少「网络隔离 / 权限/系统调用加固」（原因「seccomp 不可用或当前架构尚无
  过滤表」）并降级为 L1 要求确认；直接按 L2/L3 启动 worker 会报「seccomp 不支持当前架构：<arch>」。
  `L1` 也无法安装 `setsid`/`setpgid` 过滤，只剩 Landlock 文件隔离（同样不隔离网络）。控制台沙箱状态会
  显示架构提示。需要网络隔离或系统调用加固请使用 x86_64 Linux。
- **范围**：`list_dir/read_file/glob/grep/write_file/edit_file/apply_patch/delete_file/move_file/run_command/run_python/run_in_background`
  走沙箱 worker（`run_in_background` 经内部 runner `run_command_bg` 托管长驻 worker）；`web_search` / `web_fetch` / `http_request` /
  `system_info` / `get_time` / `ask_user` / `todo_write` / `read_output` / `stop_background` / `list_jobs` / `view_image`
  留在面板主进程；`recall_context` 是上下文维护 meta 工具，同样留在面板主进程、不进沙箱（只读本会话归档）。
  `ask_user` 仅在交互式聊天里注册；`http_request` 永远只允许公网（不自动重定向/重试）。
- **审计**：`panel/data/sandbox.log`（JSONL，4MB 轮转）记录 `level-set`、`risk-accepted`、`blocked`、
  `fallback`、`run`、`error`；现有 shell / 审批审计沿用不变。审计写入失败会走统一审计告警出口，不静默。
- **ACL 账本与回收**：`panel/data/sandbox-profiles.json` 记录每个 profile 的 SID / 工作区 / 别名 / 授权时的
  `panel` 根。只有 ACE 全部移除、别名删除、profile 删除都成功才删记录；任一步失败保留记录并写 `last_error`，
  下次 `cleanup` / 启动清理重试。启动/退出清理还会按 `HKCU\…\AppContainer\Mappings` 里 `TLHSandbox*` /
  `TLHProbe*` 的 TLH profile 对账（状态文件丢失也能撤共享目标与 `C:\TLH-Sandbox` 上的 TLH SID ACE），
  只清 TLH 自己的 SID，不碰 DSH / 其它 AppContainer，也不动 `panel/data` 本机数据。
- `ack` 由控制台自动写入，不要手工编辑；删除它或改 `level` 等于撤销风险确认。

### `[panel]` 访问口令与共享主机

- `token` 可选，**未启用 L1 且未显式设置时默认免登录**；单人本机够用。面板只监听回环，口令防的是同一台
  机器上的其他系统账号 / 进程，不是公网认证方案（无 TLS、无账号体系）。共享主机**应设置** `[panel] token`。
  `token` 明文写在配置文件里，配置文件本身也应对其他系统账号不可读。
- **L1 自动口令**：请求级别为 `L1`，或 `L2`/`L3` 在已确认降级后实际级别为 `L1` 时，若 `[panel] token`
  为空，面板会在启动 / 切换时通过 `secrets.token_urlsafe(32)` 自动生成并写回 `[panel] token`；已有显式
  token 保留、不覆盖，清空后重启或重新选 L1 会重新生成。写不进去时 L1 的触宿主机工具会被拒绝并提示
  （不静默降级）。默认 `L2` / `off` 不生成 token、行为不变。**沙箱内读不到 token**：Linux L1 的 Landlock
  不授权 `scripts/` 配置（只读 `panel/core`、系统目录、工作区）；Windows L1 AppContainer 不授权
  `scripts/`（面板目录授权是 `panel/` 树，token 在 `scripts/llama.conf.ini` 而不在 `panel/data`）；
  worker 环境不注入 token。因此 L1 的 shell 调面板 API 得 401，不能访问控制面。残余：同 OS 账号下未沙箱
  的其他进程仍可读配置 / 数据（token 不防它们）。
- **自动登录**：浏览器由 `--open` / 桌面入口打开，或从 TLH 外壳的 WebView2 聊天 / 控制台与「在浏览器打开」
  外链进入时，自动走一次性登录地址 `http://127.0.0.1:8090/?token=<urlencoded>&next=<urlencoded>`；服务端
  校验后种 7 天 HttpOnly cookie 并 303 跳回 `/`（或 `next` 指定的站内路径，如 `/chat`），地址栏不再留 token。在控制台
  把级别切到 `L1`（或确认降级到 `L1`）时，该响应会 `Set-Cookie` 自动登录当前浏览器。正常桌面使用无需手动
  输入口令；只有手动在新浏览器 / 清 cookie 后敲裸地址等兜底场景才见登录页（可输入口令，或从启动器重开）。
  显式 `[panel] token` 在任意级别仍生效；手动访问也可用 `/?token=…` 引导一次。
  **`?token=` 只接受登录入口（`GET /` 与 `GET /index.html`）**：用于换 HttpOnly cookie + 303；`/api/*`、`/chat`、静态资源、POST 等带 `?token=` 一律不认证（401，不下发 cookie），避免口令进浏览器历史/代理日志/Referer。脚本/自动化请改用下面的 header/cookie。
- **脚本 / 外部调用**：读配置里的 token，带 `X-Panel-Token: …` 或 `Authorization: Bearer …`；也可手动访问
  `http://127.0.0.1:8090/?token=…` 让浏览器记住（仅登录入口）。
- **数据目录权限**：`panel/data` 在 Linux 下按面板进程的 umask 创建（常见 umask 022 时目录约 `755`、
  文件约 `644`），同机其他系统账号可读取其中的会话、审批、审计、测速等文件；面板不会自动收紧权限。
  共享主机建议手动执行 `chmod 700 panel/data`，并把其中已有文件收紧为 `600`（例如
  `find panel/data -type f -exec chmod 600 {} +`；子目录同样建议 `700`）。Windows 依赖账号主目录 ACL。

### `[shell]` 白名单的边界（2026-12-14 审计收口）

- `allow_commands = ls, ...`：命令按 `; & |` 换行 逐段拆，只看每段**第一个 token（程序名）**；
  含 `$( )` 或反引号直接拒绝。**不限制参数、子命令和程序内部行为**——`python -c`、`python x.py`、
  `git -c core.fsmonitor=...`、git hooks/alias 都能执行任意代码；`python`、`git`、`sh`、`node`
  这类程序放进白名单 ≈ 放开执行。示例里不再放它们；触发拒绝时 hint 也会带这条警告。
- `allow_cwd = D:\work, /home/me/work`：只校验命令的**工作目录**是否落在这些目录里；
  **不限制命令参数里引用的路径**（`cat /etc/passwd` 照样能读）。要限路径得用 OS 级沙箱/容器。
- 两条都只是"防手滑"的粗粒度护栏；真正边界是工具权限（`run_command` 仅在 `full` 档可用）+ 审批 + 审计
  + `[sandbox]` 的可选隔离。
- `run_python` 同属 exec 类：`allow_commands` 非空时直接拒绝（Python 代码不是「程序名 + 参数」，白名单无法约束），
  `allow_cwd` 仍校验工作区；`run_command` / `run_python` 执行前写 `tool-start`、执行后写 `shell-run`
  （`run_python` 记录截断并脱敏的 `code`、exit/ok/elapsed/level/role/workspace/risks）；审计不可写时拒绝执行。
- `schedule` 的固定命令同样受这两项白名单约束：`add` 时按当前白名单准入（cwd=任务 workspace 根；拒绝则登记失败、不占配额）；`scheduler_exec.run_scheduled_command` 每次执行前复核当前白名单（收紧后存量任务被拒 → 写 `schedule-refused` 审计、不调用沙箱/宿主执行器；按一次失败尝试推进 `next_run_at`，不每 tick 重试）；两项留空 = 不限制。
- 改配置后重启面板生效；面板没有给这两个键做 UI。

### `[web]` 联网与 SSRF（2026-12-14 审计收口）

- **联网开关已移除（2026-12-22 工具改版）**：`[web] enabled` 与卡段 `web` 只为旧配置兼容保留，不再决定工具是否可见/可调用；
  搜索摘要兜底（`search_snippets`）也不再读 `enabled`，只受 `[web] search_fallback` 与工具权限约束；
  `web_search` / `web_fetch` 只受工具等级（`tools_tier`）与权限上限约束。`http_request` 也是档 3 工具，
  需要 `full` 与审批，永远禁止 localhost/私网/云元数据，不自动重定向/重试。
  **直连总时限**：`http_request` 与 `web_fetch` 直连默认 60 秒硬上限（含响应头/响应体读取与重定向各跳；慢速滴流也会被中止，超时错误「读取超时」不返回半截内容）；逐次 `timeout` 仍单独生效，显式配置更大的 `timeout` 时总时限相应放宽。走系统代理/trusted_local 的 urllib 路径仍只有逐次 socket 超时（已知残余）。
  本次工具目录为 **54 个能力工具 + 1 个上下文维护 meta 工具（`recall_context`）**：旧 `tools_tier` 能力档位——档 1 十一个（含运行时条件出现的
  `view_image`、`list_checkpoints`、`undo`）、档 2 二十个、档 3 全部 54 个能力工具；新五维卡的用途包/能力档按 `standard` / `office` / `code` 标签裁剪（标准 8/20/33、办公 6/17/29、代码 8/17/37，均另加末尾的 `recall_context`）。`recall_context` 不计档位/卡 `tools_allowed`，会话权限 ≥ `read` 时随会话可用。
  `ask_user`/`http_request`/`run_python`/`run_in_background`/`read_output`/`stop_background`/`list_jobs` 在档 3，`run_command` 在档 1
  但权限 `full` 才可调用。详见 `docs/TOOLS.md`。
- **行内注释**：除 `custom_api_headers` 外，普通键支持 `空白 + #/;` 行内注释，写回时保留旧注释。
  `custom_api_headers` 是自由文本（`;` 是多个 header 的分隔符、`#` 属于值），**不支持行内注释**。
- **直连（默认 `use_system_proxy = false`）**：先解析并逐个 IP 拦截内网 / 回环 / 保留地址；
  连接时**钉在已校验的 IP** 上（Host / SNI 仍用原主机名，TLS 证书按主机名校验），
  重定向逐跳重新校验并钉 IP。旧实现「解析 → 连接之间二次解析 + 请求先发出再核对对端」的
  DNS 重绑定窗口已去掉，对端校验不再需要。
- **`use_system_proxy = true`**：请求交给代理，目标地址由代理解析；本端只做解析前置校验，
  无法防代理侧的 DNS 重绑定——已知残余，只在需要代理上网时打开。
- **`block_private = false`** 或内部 `trusted_local`（操作者显式配置的本机端点，如回环地址上的
  SearXNG）：跳过内网拦截，走普通 urllib 路径。`trusted_local` 不是配置键，由面板对回环 SearXNG
  自动启用。
- 无头渲染兜底是独立网络客户端：直连被 SSRF 拒绝时不进入渲染；只有直连确实拿到「2xx + 非空 + 非二进制」页面且
  无 meta refresh 才进入渲染（直连失败 / 403 / 空响应不交给浏览器，保留 Jina/搜索兜底）。Edge 的全部 HTTP(S)
  流量强制走 `127.0.0.1` 上的临时校验代理（`--proxy-server` + `--proxy-bypass-list=<-loopback>` + `--disable-quic`）：
  每个绝对 URI / CONNECT 都解析全部 IP 并做与 `net.safe_url` 相同的 `_ip_blocked` 校验（`block_private=false` 时
  按配置跳过内网拦截），只允许 http/https，连接钉已校验 IP；被拒请求返回 403 且不会向目标发起连接。
  渲染前仍用 `--host-resolver-rules` 钉初始 host 作为第二道防线。

### 工作区、`/api/reveal` 与已删除的旧接口（2026-12-15）

- `[tools] workspace` 是**默认工作区**（工具相对路径的边界，兼 `/api/reveal` 的默认允许根），
  不是 `[sandbox]`：留空回落 `<安装根>/workspace`；Linux 上若配了 Windows 盘符路径会提示并给出说明。
  聊天会话可以自带工作区文件夹（会话索引 `workspaces[].folder`）：工具执行优先用会话工作区，没有才用默认工作区。
- `POST /api/reveal`：在文件管理器里显示文件（`path` 必填；目标必须存在）。允许根 = 默认
  `[tools] workspace` + 会话索引里的工作区；可带 `conv`（或旧名 `cid`）收窄到该会话的工作区
  （未知会话 404），也可带 `workspace` 但必须是上述允许根之一（否则 403）。解析后的真实路径
  （含 symlink/junction 跳转）必须落在允许根内，越界 403。
- 已删除的旧 HTTP 端点（B-22 / DC-05）：`POST /api/tools/check`、`POST /api/tools/confirm/request`
  （审批判定/签票已全部在服务端进程内完成）、`POST /api/open-app`（打开应用；无调用，已删除；
  在文件管理器里显示文件改走 `POST /api/reveal`）。现役审批端点是
  `POST /api/tools/confirm/decide`、`confirm/grant`、`confirm/revoke` 与 `GET /api/tools/approval?conv=`；
  `/api/tools/exec` 从不暴露。详见 `docs/TOOLS.md` 与 `docs/ARCHITECTURE.md`。

## 常用键

```ini
[server]
port        = 8080
alias       = qwen3.5-9b
threads     = 8        ; 线程；卡段可覆盖（W7-04）
threads_batch = 8     ; -tb 批处理线程；留空 = 跟随 threads（MoE/大模型 prefill 吃 CPU 时可单独调）
batch_size  = 2048    ; -b；留空 = llama.cpp 默认
ubatch_size = 512     ; -ub；必须 <= batch_size，留空 = 默认
cont_batching = true  ; 连续批处理；false 才发 --no-cont-batching
parallel    = 1        ; 并发槽位 = 同一模型最多同几个会话同时回答；-c 总上下文按槽均分（每会话 = ctx_size / parallel）

[gpu]
n_gpu_layers = 35      ; 全上卡；装不下就调小
ctx_size     = 163840
cache_type_k = q4_0    ; KV 量化，q8_0 更准、q4_0 更省
flash_attn   = on

[model]
; 思考预算（W2-11）：0/留空 = 不限（启动时不发或发 -1）；>0 才发 --reasoning-budget
; 卡段（base 是 [gpu]）优先；只有 base 卡回落 [model] think_max_tok（旧单模型配置）
think_max_tok = 0

[qwen36]
ctx_size     = 65536
n_gpu_layers = 99
extra_args   = --cpu-moe   ; MoE 专家放内存，8G 卡也能跑 35B

[extra]
args = --reasoning-budget 512 --cache-reuse 256 --keep 256
```

`extra_args` 与卡上字段同名时**以 `extra_args` 为准**：启动器把 `extra_args` 拼在命令行末尾
（llama.cpp 取最后一次），Engram/MoE 这类由卡片生成的参数在检测到手写同名 flag 时会直接跳过生成。
控制台保存并重启时如果发现两边值不同，会先弹窗列出冲突，确认后才写入并重启；取消则配置和服务都不动。
「一键推荐 → 写入本卡」走同一套确认。

**保存不重置未提交的键（B-10）**：`POST /api/apply` 对 `mtp` / `mtp_model` / `draft_type` / `extra_args` 改为
「请求里带了这个键才写」；最小 payload（例如只改 ngl/ctx）不会清掉卡上原有的草稿头开关 / 类型 / 草稿头文件 /
`draft_*` / `extra_args`。冲突检测按**生效值**进行（缺键时用卡上现有值），不会因为没传 `extra_args` 就绕过手写参数检查。

## 卸载 / Engram（按卡）

```ini
[qwen4]
; 卸载 / 内存（W7-07）：卡段可写，留空回落 [server]，再默认关
no_kv_offload = false   ; true = KV 留在内存（--no-kv-offload）
no_op_offload = false   ; true = 输出层不上卡（--no-op-offload）
mlock         = false   ; true = 锁定内存（--mlock）
no_mmap       = false   ; true = 不用 mmap（--no-mmap）
cpu_moe       = false   ; true = 专家全放内存（--cpu-moe）
n_cpu_moe     = 0       ; 前 N 层专家放内存（--n-cpu-moe N）；与 cpu_moe 二选一
moe_cache_mib = 0       ; --moe-cache-mib N：给 CPU 专家留的 GPU 缓存（MiB）；0 = 关闭
moe_cache_cpu_share =   ; --moe-cache-cpu-share F（0..1）：缓存未命中时 CPU 计算份额；留空 = 后端默认

; Engram（W3-06）：表放哪里；留空/未知 = 不启用外置 Engram
engram_mode = ssd       ; ssd | ram | vram
engram_path =           ; 外置 --ple 表；仅 engram_mode 非空时生效
; vram 会额外发 --lazy-mode off（W3-10 真机：lazy 默认 on 时 -ot CUDA0 不生效，表仍在 CPU_Mapped）
```

- **MoE 新建卡默认 `cpu_moe=true`（专家全放内存）**：模型 GGUF 的 `expert_count > 0` 时，
  建卡表单默认勾选「专家全放内存」；大模型在 8G 级显卡上不会因全层上卡而在 Linux 启动失败。
  稠密模型自动忽略该字段。旧卡和显式配置值不被迁移覆盖；新建卡表单、控制台
  「MoE 专家放内存」都能直接改，`cpu_moe` 与 `n_cpu_moe` 仍只能二选一。

- **`engram_mode` 空/未知 = 禁用外置 Engram**（B-07）：配置里 `engram_mode` 留空、写成非
  `ssd/ram/vram` 时，`engram_path` 被忽略——两端启动器即使看到路径也不再生成 `--ple` /
  `--load-mode` / `--lazy-mode` / `-ot` 这些 Engram 参数，面板预算不计外置表（`weights=模型自身大小`、
  `engram_mb=0`），也不校验旧路径；配置里的路径原值仍保留（表单用 `engram_path_cfg` 回显）。
  内置表（随模型分片加载）不受影响，仍按分片加载，只是预算按普通权重算。
- **「配置文件空 mode」与「建卡 API 未传 mode」是两件事**：新建模型卡（`POST /api/models/new`）
  自动带出外置表时表单没有位置选择，**未传 `engram_mode` 键默认写 `ssd`**（建完即生效，预算最保守）；
  显式传 `engram_mode=""` 或之后在控制台 Engram 卡切回「不启用」= 写空 mode = 禁用。
- **启用的外置表优先并替代内置表**：`engram_mode` 非空且 `engram_path` 指向有效表时，
  即使主模型 split 里自带内置 Engram 表，也以外部表为生效表（llama.cpp `--ple` 额外 PLE-only shard
  会替换内置表）；`engram_embedded=false`、`engram_external=true`、`engram_override_embedded=true`，
  `engram_path/quant/size` 取外置表。原内置表不再加载，但模型文件大小仍含它，所以
  `weights_size=size−内置表字节`（无内置表则=size），外置表字节另计 `engram_size`。
  只有 mode 为空（禁用外置表）时才回落到内置表。新建卡时主模型带内置表也不再禁用 Engram 下拉/浏览：
  留空=内置表；选择外置表（如 Qwen4 IQ4 主模型配 Q8_0 Engram 表）建卡即启用并替代内置表。
- 外置表只在 `ssd/ram/vram` 时校验与加载：`POST /api/model/engram` 与 `/api/apply` 在空 mode 下
  不校验 `engram_path`（旧路径失效也不影响停用），保存只写 conf，点「应用并重启」后生效。
- 启动器生成的 Engram 参数顺序固定在 `extra_args` **之前**；`extra_args` 里如果已经手写了
  `--lazy-mode` / `--load-mode` / `-ot` / `--ple` / MoE 或卸载 flag，同名字段会自动跳过并在日志里提示。
  `--ple` 只在 mode 非空时才被当作「卡片会传的 flag」参与冲突检测。
- 控制台「Engram」卡可以直接选位置、填外置表路径（`POST /api/model/engram`）；外置表在保存时校验
  （存在、是 GGUF、有表、不是主模型/分片；允许替代内置表）。状态行会标「外置表替代内置表」并给出 `--ple` 路径。

## 草稿头（MTP / DSpark / Eagle3，按卡，W7-06）

草稿头即投机解码用的 draft 头。TLH 把 MTP、DSpark 与 Eagle3 合并成**一套开关 + 一个类型 + 一个共享草稿头文件**（三者都是草稿头，互斥、不会同时启用）：

- `mtp`：草稿头开关（历史键名，仍表示「开启草稿头」，不是「只开 MTP」）；
- `draft_type`：草稿头类型，`mtp`（默认；缺省/非法按 `mtp`）、`dspark` 或 `eagle3`；
- `mtp_model`：共享草稿头文件路径（历史键名，三种类型共用；相对路径按配置目录解析）。

```ini
[gpu]                  ; base 卡；自建卡写在自己的 [<role>] 段
draft_type = eagle3    ; mtp | dspark | eagle3；缺省/非法按 mtp
mtp = true             ; 草稿头开关（历史键名）
mtp_model = D:\Models\gpt-oss-20b-abliterated\eagle3-gpt-oss-20b-BF16.gguf  ; Eagle3/DSpark 必填；MTP 可留空 = 内置 MTP 头
draft_threads =        ; -td / --threads-draft；空 = 跟随 --threads
draft_threads_batch =  ; -tbd / --threads-batch-draft；空 = 跟随草稿线程
draft_n_max = 3        ; --spec-draft-n-max；空 = MTP 2 / Eagle3 3；DSpark 读草稿头 block size 否则 7
draft_n_min =          ; --spec-draft-n-min；空 = 不传（llama.cpp 默认 0）
```

- **类型差异**：
  - `draft_type = mtp` → `--spec-type draft-mtp`。`mtp_model` **可留空**（B-06 内置 MTP 头：只发 `--spec-type draft-mtp`，不加 `--spec-draft-model`）；也可以指向独立 MTP 文件（如 `mtp-Qwen4-35B-A3B-Q4_K_M.gguf`），此时额外发 `--spec-draft-model <path>`，外置文件覆盖内置头。
  - `draft_type = dspark` → `--spec-type draft-dspark`。**必须**选独立草稿头文件（`.gguf`，如 `Qwen3.5-0.8B-DSpark.gguf` / `dspark_qwen3_8b_block7.gguf`），并额外发 `--spec-draft-model <path>`；没有草稿头文件不能启用（可保持关闭状态保存，但开启校验会拒绝）。草稿头建议保留 **bf16**（不量化），量化会降低接受率。
  - `draft_type = eagle3` → `--spec-type draft-eagle3`。**必须**选独立草稿头文件（`.gguf`，如 `eagle3-gpt-oss-20b-BF16.gguf`；`general.architecture = eagle3` 的单层草稿模型，gpt-oss-20b 的官方下载约 1.7 GB BF16），并额外发 `--spec-draft-model <path>`；没有草稿头文件不能启用，也没有内置头。草稿头必须与目标模型同源/兼容（同 tokenizer、同隐藏维度；TLH 只透传参数，不校验两者是否匹配）。Eagle3 没有 block size 元数据，`--spec-draft-n-max` 默认采用 llama.cpp 的 `3`。
- **`draft_n_max` 默认与 block size**：配置留空时，面板读侧与 `/api/apply` 按类型给出默认——MTP 按旧兼容默认 `2`；Eagle3 用 `3`；DSpark 优先读草稿头 GGUF 元数据 `dflash.block_size`（兼容 `dspark.block_size`），读不到用 `7`。启动器读配置时，空值 MTP 用 `2`、Eagle3 用 `3`、DSpark 用 `7`（UI 通常已保存具体的 block size）。DSpark 该值应等于草稿头训练时的 block size：Qwen3 系通常为 `7`，DeepSeek 等可能为 `5`；新版 llama.cpp 会把超出 block size 的值 clamp。控制台可改 `draft_n_max`，切换类型、选择/识别到 DSpark 文件时会自动带出对应默认值（手动改过则保留输入）。新建卡带 DSpark 草稿头文件时按读到的 block size 写入 `draft_n_max`（读不到 `7`），Eagle3 写入 `3`。
- **开启条件与启动器**：草稿头只在开启且文件有效时生效——MTP 允许「无文件 = 内置头」；DSpark / Eagle3 必须有存在的草稿头文件。写了 `mtp_model` 但文件不存在：面板读侧不算开启，启动器跳过整段草稿头参数（不发 `--spec-type`）并在日志里提示，不会让服务起不来。开启草稿头时 `draft_type = dspark` 或 `eagle3` 且没有可用文件：启动器同样警告并跳过整段草稿头参数；新建卡 / `/api/apply` 则直接 400。DSpark 且最终 `draft_n_max == 2` 时启动器只打印「按草稿头 block size 设置」的提示，不拒绝启动。
- **草稿参数**：只在草稿头开启时传给启动器；`extra_args` 里手写同名 flag 仍按最后出现者生效，控制台保存/推荐时会先做冲突确认。`draft_threads` → `--threads-draft`（空 = 跟随 `--threads`）；`draft_threads_batch` → `--threads-batch-draft`（空 = 跟随草稿线程）；`draft_n_min` → `--spec-draft-n-min`（空 = 不传，默认 0）；`draft_n_max` → `--spec-draft-n-max`（配置空值：启动器 MTP `2`、Eagle3 `3`、DSpark `7`；面板 / apply 默认 MTP `2`、Eagle3 `3`、DSpark block size 否则 `7`）。
- **后端写入校验**：`/api/apply` 与 `/api/models/new` 的 payload 支持 `draft_type`；非法值返回 400 `草稿头类型只能是 mtp / dspark / eagle3：<raw>`。`draft_type` 只在 payload 带该键时写（旧 payload 不带 = 保持现有值，新卡默认 `mtp`；旧 payload 的 MTP 行为不变）。草稿头文件校验统一报 `草稿头文件不存在或不是 .gguf：<path>`；新建卡还会拒绝把投影/Engram 附件当草稿头：`这看起来是投影/Engram 附件，不能当草稿头文件：<rel>`；新建卡 `mtp_on=true` + `draft_type=dspark` / `eagle3` 且没有草稿头文件分别返回 400 `DSpark 草稿头需要选择草稿头文件（.gguf）` / `Eagle3 草稿头需要选择草稿头文件（.gguf）`。`mtp` / `mtp_model` 仍只带键才写，最小 payload 不会清掉卡上原有 `draft_type` / 草稿头文件 / `draft_*`。
- **只读各自卡段**：`mtp` / `mtp_model` / `draft_type` / `draft_threads` / `draft_threads_batch` / `draft_n_max` / `draft_n_min` 都只读本卡段（base 读 `[gpu]`）；自建卡不再回落 `[gpu]`。一键推荐在草稿头开启且配了独立草稿文件时按 `mtp_size` 全额预留显存；内置 MTP 头（无文件）不计草稿文件显存。GPT-OSS + Eagle3 例外：b13847 实测草稿头只有 525.8 MiB 模型权重上 GPU（约 1.1 GiB 的 token embedding 留在 CPU_Mapped），加 draft KV（ctx=131072 时 256 MiB f16）与目标图额外计算缓冲 368.7 MiB，约 1150 MiB；推荐/实例粗估按这个实测增量计入，不再按 1.72 GB 整文件算（否则 n_cpu_moe 会被压到 23）。DSpark 仍按整文件 `mtp_size` 计入（`budget.mtp_mb` / `peak_mb`）。
- **GPT-OSS 的 KV/计算缓冲特判**：`gpt-oss` 架构 24 层、32 专家，没有逐层 pattern 元数据，llama.cpp b13847 实测偶数层 SWA / 奇数层 full 各 12 层；ctx=131072、q8_0/q8_0、ub=512 时 full 1632 MiB + SWA 9.56 MiB = **1642 MiB**（旧算法按 24 层 full 算出 3264 MiB）。同时该混合图在 ub=512 时 CUDA0 compute buffer 实测 428.85 MiB（旧通用估算 1088 MiB），推荐按 512 MiB 留余量。这两项只在 arch 为 `gpt-oss`/`gptoss` 时生效，其它模型口径不变。RTX 5060 Laptop 8GB、ctx=131072 的官方 MXFP4 卡实测：无草稿最优 n_cpu_moe=14（约 24.3 tok/s，推荐值现为 14）；开 Eagle3 草稿头推荐 n_cpu_moe=17（实测约 11.4 tok/s，仍慢于关闭草稿的 24.3，建议默认关闭草稿头）。开启 GPT-OSS + Eagle3 时，速度估算按实测折减 0.55 倍（显示约 11.9 tok/s）并在估算来源和提示里说明；无草稿估算 25.2 与实际 24.3 接近。

## 键的读取范围与回退（2026-12-15）

旧的「模型段 → 全局段 → 内置默认」三级回退已按 B-01/B-02 收窄。**只有 base 卡**保留旧单模型键的回落；
自建卡只读自己的卡段（`[<role>]`），不再借用 base 的 `[gpu]` / `[model]`。

| 键 | base 卡（段 `[gpu]`） | 自建卡（段 `[<role>]`） |
|---|---|---|
| `mmproj` | 卡段 → 回落 `[model] mmproj` | 只读卡段；**不回落** `[model]` 或 `[gpu]` |
| `think_max_tok` | 卡段 → 回落 `[model] think_max_tok` | 只读卡段；**不回落** |
| `n_gpu_layers` / `ctx_size` / `cache_type_k` / `cache_type_v` / `flash_attn` | 卡段 → 内置默认 | 卡段 → 回落 `[gpu]` → 内置默认 |
| `threads` / `threads_batch` / `batch_size` / `ubatch_size` / `cont_batching` / `parallel` | 卡段 → 回落 `[server]` → 默认 | 卡段 → 回落 `[server]` → 默认 |
| 采样键（`temp` / `top_p` / `top_k` / …） | 卡段 → 回落 `[sampling]` | 卡段 → 回落 `[sampling]` |
| `extra_args` / `reasoning_format` / `mtp` / `mtp_model` / `draft_type` / `draft_*` / `max_tokens`（请求级） | 只读 `[gpu]` | 只读本卡段；**不回落** `[gpu]` |
| `engram_mode` / `engram_path` | 只读 `[gpu]` | 只读本卡段；**不回落** `[gpu]` |
| 卸载 / 内存布尔项（`no_kv_offload` / `no_op_offload` / `mlock` / `no_mmap` / `cpu_moe` / `n_cpu_moe`） | 卡段 → 回落 `[server]` → 默认 | 卡段 → 回落 `[server]` → 默认 |
| MoE 缓存（`moe_cache_mib` / `moe_cache_cpu_share`）与精调元数据（`tuned_build` / `tuned_at` / `tuned_fp`） | 卡段 → 回落 `[server]` → 默认 | 卡段 → 回落 `[server]` → 默认 |
| `vision` | 卡段 → 回落 `[vision] enabled` | 卡段 → 回落 `[vision] enabled`；`enabled=true` 但卡段无 `mmproj` 时**不借用 base 的 `[model] mmproj`**（视为无投影） |
| `web` | 旧配置兼容字段：恒为 `true`，不参与工具过滤（不再回落 `[web] enabled`） | 同左 |
| `tools_level` / `tools_tier` / `tools_custom` / `trust` / `max_rounds` | 卡段 → 回落 `[tools] level` / 推荐档 / 空 / 按 E 推荐 T1–T4 / 按 E 推荐 12–100 | 同左；旧 `conservative/standard/lenient` 读侧映射为 T1/T2/T3 |
| `tools_source` / `tools_mode` / `tools_mcp` | 新五维卡可选项（见下） | 新五维卡可选项（见下） |

- 因此新增自建模型卡时，只需写与本卡不同的键；会回落的是上表列出的那几组，其余卡级参数必须写在自己的段里。
- 新建卡弹窗只展示分片模型的第一片；非第一片会被后端拒绝。草稿头文件不进主模型下拉：文件名含 `dspark` / `eagle3`（不区分大小写，Eagle3 兼容 `eagle-3` / `eagle_3`）的 `.gguf`，以及沿用旧扫描规则的 MTP 文件名（含 `mtp`，如 `mtp-*.gguf`）都按草稿头附件处理（扫描字段 `mtp: true`；DSpark 另带 `dspark: true`，Eagle3 另带 `eagle3: true`），既不能当主模型，更换主模型也会被拒绝，错误 `这是草稿头文件，不能当主模型（MTP / DSpark / Eagle3）`。

#### 五维工具面（可选新卡字段，旧卡默认不启用）

系统重构设计第一批/第二批把工具面解析切到 `core.tool_surface`（来源 / 用途包 / 能力档 / 权限 + 信任档回显）。
控制台「harness 功能（模型卡）→ 工具模式 / 工具面」可以编辑并保存这组字段（`POST /api/trust` 已接受新键；
`POST /api/trust/preview` 按候选值预览解析结果，不写配置）。聊天页与控制台共用 T1–T4/custom 信任；
新建模型卡弹窗提交 `tools_source/mode/tier/level/custom/mcp` 与 `trust`、`max_rounds`（权限默认 `off`）；
不带这些键的旧 API 调用保持旧 `tools_tier` 创建行为。
旧卡完全走保真兼容，不写入下面任一键就保持旧 `tools_tier` / `tools_allowed` 行为不变；
卡段出现 `tools_source` 或 `tools_mode` 即视为新五维卡：

| 键 | 取值 | 说明 |
|---|---|---|
| `tools_source` | `tlh`（默认）/ `mcp` | 来源单选。`mcp` 卡使用 MCP 来源且在 `tools_mcp` 勾选的已发现工具；TLH 用途包/能力档不参与（`tools_tier` 仅回显）。 |
| `tools_mode` | `standard`（默认）/ `office` / `code` / `custom` | TLH 用途包；`custom` 忽略能力档过滤，只用 `tools_custom` 勾选。 |
| `tools_tier` | `tier1` / `tier2` / `tier3` | 卡段显式值优先，缺失按模型推荐；`custom` 模式下只作参考标签。 |
| `tools_level` | `off` / `read` / `write` / `full` | 新卡缺省 **`off`**，不回落 `[tools] level`；会话权限仍取 `min(卡片, 会话)`。 |
| `tools_custom` | 逗号分隔工具名 | 仅 TLH `custom` 模式；只认已知能力工具/已启用自定义工具，未知项与 `recall_context` 忽略。 |
| `tools_custom_extra` | 逗号分隔 `custom_*` 工具名 | 仅 TLH `standard`/`office`/`code` 模式使用（默认空）：显式列出的自定义工具且 `tags` 支持当前模式、`min_tier <= tools_tier` 才进入工具面；不自动注入、不覆盖内置；`custom` 模式忽略该字段。 |
| `tools_mcp` | 逗号分隔工具名 | MCP 来源勾选清单（默认空）；只能勾选已显式发现并缓存的 MCP 工具，不会自动注入。 |
| `trust` | `t1` / `t2` / `t3` / `t4` / `custom`（旧值读侧兼容） | 四档 + 自定义；`custom` 用 `trust_base`（T1–T4 基线）与 `trust_overrides`（JSON 逐工具覆盖）参与每回合免询问次数判定。旧 `trust_ask` 不再写入，也不参与判定。 |

读侧 `build_models` 会给出 `tool_dims`（source/mode/tier/trust/permission/custom_tools/extra_custom_tools/
mcp_tools）供 `agent.view` 解析；`tools_allowed` 对新卡由五维解析生成（不含 `recall_context`，该 meta 工具仍随所有
TLH 模式、有效权限 ≥ read 自动附带）。五维面板中的权限沿用上方「工具权限上限」下拉、信任沿用上方
信任等级（`t1`–`t4`/`custom`）；每工具免询问次数由 `trust_policy` 计算，旧 `trust_ask` 与旧三档只做读侧兼容。
每卡最大工具轮次由 `[<卡>] max_rounds` 覆盖，缺省按 `E=P_total×Q(bpw)` 推荐（12/24/50/100）；全局
`[tools] max_rounds` 即使残留也不再生效。控制台可在「harness 功能（模型卡）」→「运行预算」里改。
现有目录已把 54 个能力工具全部打上用途标签（`search_text` 已合并旧 `grep`/`search_codebase`，
旧名只保留执行侧兼容别名，不再进入目录/标签/新卡自定义清单）；`standard` tier1/2/3 = 8/20/33，
`office` = 6/17/29，`code` = 8/17/37（均不含 `recall_context` 与动态工具，见 `docs/TOOLS.md`）。
目录解析（`core.tool_surface.resolve_tool_surface`）也会读到 `core.source_runtime` 并入的
自定义工具/MCP 记录：TLH 标准/办公/代码模式只接受 `tools_custom_extra` 显式列出的 `custom_*`，且
该工具的 `tags` 需支持当前模式、`min_tier <= tools_tier`；未列出时跳过 `origin=user` 自定义工具。
`tools_mode=custom` 忽略 `tools_custom_extra`，仍按 `tools_custom` 显式勾选。manifest 的
`suggested` 只生成目录 `tags` 作为元数据/筛选提示，不会自动写进模型卡；`suggested.modes` 需经卡片
显式启用后才进入对应模式，旧卡默认行为不变。MCP 工具只在来源为 `mcp` 且位于 `tools_mcp` 时可见。
两类的存储、执行与边界见文末「动态工具来源与凭据（P0）」。

### 视觉投影（mmproj）校验（B-08，2026-12-17 起只警告）

- `/api/models/new`（新建卡填了投影）与 `/api/model-auto-mmproj`（手动指定投影或自动配对）共用同一套校验：
  **常规文件**（`is_file`，目录拒绝）→ 扩展名 `.gguf` → 名字匹配 → 读 GGUF 元数据并比对维度
  （`clip.vision.projection_dim == 模型 <arch>.embedding_length`）。
- **只有文件不存在/不是 `.gguf` 才阻止保存**；名字不匹配、GGUF 读失败、读不到维度、维度不一致都只返回
  `warnings`，仍允许保存和使用（启动时由 llama-server 再校验）。自动配对不再因名字/维度警告淘汰候选，
  找不到可用文件才返回 404。
- 通用投影名（如 `mmproj-F16.gguf`，名字里没有模型信息）不再作为硬条件；带模型名的投影也允许跨模型
  显式选择，控制台会显示警告。读侧 `build_models` 的 `vision_ok` 只取决于投影文件是否为普通文件，
  名字/维度问题写入 `vision_reason` 警告。
- 投影只按卡读：base 回落 `[model] mmproj`；自建卡不回落，`[vision] enabled=true` 但卡段没有
  `mmproj` 时视为无投影（不借用 base 的）。详见 `docs/ARCHITECTURE.md` 的「分片 GGUF 与视觉投影」。

## 环境变量

| 变量 | 作用 |
|---|---|
| `LLAMA_CPP_ROOT` | 项目根目录（默认取 `panel/` 的上一级） |
| `LLAMA_PANEL_CONF` | 指定别的配置文件 |
| `LLAMA_PANEL_DATA` | 会话数据目录（**测试隔离用**，指向临时目录即可跑一份独立实例） |
| `LLAMA_PANEL_LOG` | 面板日志文件路径；默认 `<panel>/panel.log`，父目录不存在会创建；超过 2MB 轮转为 `panel.log.1`（保留上一份）。**在进程 import 时读取**，改后需重启面板/子进程 |
| `LLAMA_PANEL_PORT` | `panel/app.py --port` 的默认值（默认 `8090`） |
| `LLAMA_PANEL_BACKUPS` | 配置自动备份目录（默认 `panel/backups`） |
| `TLH_SYSTEMD_SCOPE` | 面板控制 llama-server 时强制 `user` / `system` / `none`（排障/测试用） |
| `TLH_COMPONENTS_INDEX` | 组件索引 JSON 路径（默认 `panel/components.index.json`） |
| `TLH_COMPONENTS_DIR` | 组件安装根目录（默认 `<TLH 安装根>/components`） |
| `TLH_COMPONENTS_MIRROR_ORDER` | 组件备用镜像尝试顺序（逗号/分号/空白分隔的主机名或 URL 前缀；优先于 `[components] mirror_order`，留空回退配置/索引顺序） |
| `TLH_UPDATE_CHECK_NETWORK` | 设为真值（1/true/yes）时组件/TLH 更新检查默认可联网查询上游；默认关闭，单次请求 `network:false` 可覆盖关闭 |
| `TLH_RESOURCE_STATE_DIR` | 跨进程模型加载租约账本目录（默认 `panel/data`；文件 `model-load-leases.json` + `.lock`） |
| `LLAMA_ORCHESTRATION_DIR` | 编排运行状态存储目录（默认 `panel/data/orchestration`） |
| `TLH_TRUST_CALIBRATION_FILE` | 可选本地信任校准模型 JSON 路径（默认不加载/不拟合） |
| `TLH_TRUST_CALIBRATION_LOG` | 可选本地脱敏校准日志 JSON 路径（默认不记录） |
| `TLH_TRUST_CALIBRATION_LOG_MAX` | 校准日志条数上限（1..1000，默认 200） |

- `LLAMA_PANEL_LOG` 用于测试/多实例：`python -m unittest` 进程内测试默认不写仓库 `panel/panel.log`；
  会 spawn `panel/app.py` 的测试必须显式把 `LLAMA_PANEL_LOG` 指到临时目录。
- 面板日志会记录请求异常；浏览器关页/刷新/取消导致的客户端断连（WinError 10053/10054 等）只记一行
  「客户端已断开 …」，不再写「内部错误」Traceback；其它异常仍按 500 错误号 + Traceback 记录。
  对 `/api/agent/stream` 而言，刷新/关页只是退订 SSE，后台回合继续生成并可被新页面用 `/api/agent/attach` 接回；
  真正停止回答由 `/api/agent/cancel` 显式触发。
- 安装器自己的环境变量（`LLAMA_DIR`、`LLAMA_REF`、`LLAMA_API`、`LLAMA_MIRROR`、`LLAMA_SKIP_DOWNLOAD`、
  `TLH_NUGET_INDEX` 等）见 `docs/INSTALL-CONTRACT.md`。

例：起一个不碰真实数据的测试面板

```powershell
$env:LLAMA_PANEL_DATA = "$env:TEMP\llama-test"
$env:LLAMA_PANEL_LOG  = "$env:TEMP\llama-test\panel.log"
python panel\app.py --port 8091
```

## 自动精调（实测）

控制台「一键推荐」结果页的「自动精调（实测）」会按当前卡参数实测三类场景，只有赢家在
配对交替复测中位领先 **>4%** 才写回：

- 搜索范围：`moe_cache_mib`（0 ~ 公式 headroom）、`n_cpu_moe`（粗扫 + 爬山）、`ubatch_size`
  （256/512/1024/2048，不超批大小与公式缓冲）；MoE 且后端支持时再搜 `moe_cache_cpu_share`。
  `ngl` / `ctx` / KV 量化 / `parallel` / `batch` 仍由公式决定，不参与搜索。
- 探针：短问答、长上下文续写（用 `/tokenize` 校准到每会话 ctx 的 55% 附近）、工具调用多轮；
  每次启动先丢弃 2 次预热和第一个正式结果，基线与候选交替测 3 轮取配对中位数。
- 候选先过 `need_mb(..., moe_cache_mib=...) <= 可用显存` 与内存预算闸门；OOM / 启动失败 /
  日志出现显存溢出（GPU buffer + 权重估算 vs 启动前空闲显存）直接丢弃。
- 精调期间会暂停保活、临时停止运行中的 llama-server 以释放显存，结束后恢复；写回后卡段带
  `tuned_build` / `tuned_at` / `tuned_fp`。后端构建、模型文件、硬件或探针版本变化，或卡上的
  精调参数被改动后，UI 会标「可能过期」，提供「重新精调 / 回退公式基线」。
- 不新增 `llama-bench` 依赖：候选走临时端口 + `/completion`；参数用一次性临时 conf 经启动器
  `-PrintArgs` 生成，测完即删。
- 边界：精调只能选参数，补不了引擎级优化（专家就地计算、跨 PCIe 激活等）；「保留公式基线」
  本身是合法结果。同一个卡如果 `extra_args` / `[extra] args` 手写了上述搜索参数，精调会拒绝启动。

## 调参经验

**显存不够时，先压 KV 再降 ngl。**

- KV 量化 `q8_0 → q4_0` 大约省一半 KV 显存，精度损失通常比降 ngl 小
- 一键推荐的 `auto` KV 只走对称档：质量 ≥33 先 `q8_0/q8_0`，全上卡装不下请求上下文时中间档退 `q4_0/q4_0`；<33 直接 `q4_0/q4_0`。不再自动产出 `q8_0/q4_0` 混合档；显式选择 KV 类型时仍 K/V 同型照写
- `-ub` / `-t` 只对 **CPU 专家 MoE** 敏感（`cpu_moe` 或 `n_cpu_moe > 0`）：这种卡一键推荐会按剩余显存自动给 `ubatch_size`（最大 2048）；dense 全 GPU 或专家全上卡实测 `-ub` 在 512 后已平台、`-t` 2–32 全平，一键推荐不写 `ubatch_size`，自动精调也跳过 ubatch 搜索。`-b` 一律保持默认 2048
- `bench.json` 的手动测速记录带 `ctk/ctv`（另存 ngl/flash_attn/ubatch_size/threads）；只有与当前 KV 一致时才被推荐当作速度依据，KV 变了会忽略旧实测并退回带宽粗估
- ngl 每降一层，并行度就少一层，生成速度掉得比省下的显存划算得多
- 上下文翻倍，KV 缓存也跟着翻倍——长上下文的成本常常被低估

**MoE 模型看内存带宽，不是显存。**

把专家留在内存（`--cpu-moe`）往往比硬塞进显存更快：塞不下会溢出，反而更慢。
这类模型真正需要关注的是内存容量与带宽。

**给小显存卡的建议顺序：**

1. 先定 ngl（能全上卡就全上）
2. 再定上下文（够用就行）
3. 最后调 KV 量化（吃紧了才降）

具体数值取决于模型大小、量化、显卡和内存，没有通用答案——用控制台的「对话测速」在你自己的机器上量。

## 测速口径

- **对话气泡的 `⚡ tok` / `tok/s`**：`⚡` 只显示 completion tokens（prompt 另计）；`tok/s` 优先用 llama-server 的 `timings.predicted_per_second`（纯解码，不含 prompt prefill 与工具往返），缺 timings 才退回 `completion ÷ 本轮耗时`（旧消息口径）。
- **控制台「对话测速」`POST /api/test`**：对已加载模型发同一段短提示，先预热一次，再默认采样 **3 次取中位**（`samples` 可在 1–5 调整）。`tps` 统一按 `completion_tokens ÷ (decode_ms / 1000)` 计算（`decode_ms` 取服务端 `timings.predicted_ms`，缺时才用墙钟回退），页面上的 tokens、tok/s 与解码 ms 可以互相验算；`elapsed_ms` 是含 prefill/HTTP 的总墙钟，不要把它当解码耗时。返回和 `bench.json` 都记录 `tested_depth`（prompt+completion tokens）与 `max_ctx`（模型加载上限）——**不是**把上限当实测上下文。它是短文本抽检，不代表长上下文速度。
- **`last_eval` / 状态栏「最近日志速度」**：从 `llama-server.err.log` 尾部正则抓最近一条 `eval time`，带日志 mtime（`at`）；可能是任意一次请求，仅作诊断。
- **一键精调**：`short` = decode tok/s；`long` = √(decode×prefill)；`tools` = (prompt+completion)/总耗时；`score` 是三者几何平均的配置排序分。它们都不是可直接对外的 tok/s，只有 `delta_pct` 是相对基线的中位提升。
- 想拿引擎上限对照可用 `llama-bench`（与 llama-server 同模型同 ngl/fa/KV/线程）；它绕过服务端采样/HTTP/mmproj 等，`tg128` 通常比服务端实际值高约 9–11%（本机实测），不是 TLH 计时应显示的“精确值”。

## 新工具（2026-12-23 批次）的配置、存储与边界

- **`[tools] download_max_mb`**：`download_file` 的硬上限（MB，整数 1–4096，默认 512）。控制台左栏「harness 功能（全局）」→「下载大小上限（全局）」可改（`POST /api/tools/config {download_max_mb}`，下一条消息生效）；`/api/state` 暴露 `downloadMaxMb`。工具本身默认单次 50MB（参数 `max_size_mb`，1..硬上限），即硬上限被改小时 50 也会被夹到硬上限。只是大小上限，不改写文件/命令权限。下载只写经 `_resolve` 的 `write` 工作区内目标（`full` 才可越界且越界每次确认）；非写权限不可用。
- **`[tools] http_local_allowed_ports`**：`http_local` 的本机 loopback 端口白名单（逗号/空格分隔端口号，整数 1–65535）。**默认空 = 关闭**；只有操作者显式列入的端口可访问，面板端口（默认 8090、`LLAMA_PANEL_PORT`、已加载 `app.PANEL_PORT`）永远拒绝。`core.panelsess_cfg.tools_state()` 每次读取并经 `set_allowed_ports` 注入，`/api/tools` 返回 `http_local_allowed_ports`，`/api/state` 返回 `httpLocalAllowedPorts`；执行层每次调用前重读，非法配置按关闭处理。不自动放开任何 live/对话服务端口。
- **`[tools]` 的其它全局项**：`level`、`workspace` 不变；旧的全局 `max_rounds` 已废止。新工具的档位/免询问次数在 `panel/tools_catalog.py`（+ `tools_catalog_extra.py` 数据）、`panel/trust.py:TOOL_LIMITS`（T1–T4；custom 默认 T2）。
- **checkpoint / undo**：存 `panel/data/checkpoints/<id>/{manifest.json,files/<sha256>}`（`[panel]` 同级的 `panel/data`；测试可用 `LLAMA_PANEL_DATA` 覆盖）。每会话最多 20 份、整个目录 ≤128MB、14 天清理、单文件 >16MB 跳过；只自动快照上述写工具 + `download_file`（仅 `overwrite=true` 且目标已存在时）执行前工作区内**已存在**的文件（新建文件不备份，undo 不删新建文件）；不超过 20 份/128MB/14 天由 `prune()` 在每次快照时执行。`undo` 自己不再做快照（避免改变 list 顺序）。
- **schedule**：存 `panel/data/scheduler.json`（`[tools]` 无关；按 `conv + workspace` 归属）。`add` 每次强制审批；登记命令后无人值守按 `interval_sec`（30–86400）原样执行，不弹审批、不可改命令；每会话最多 10 个、全局 20 个；`max_runs` 0=不限（≤1000）；首次执行在 `created_at + interval_sec`，无 `run_now`；`pause/resume/remove/list` 走普通审批策略。执行走 `run_command` 同源沙箱（`core/scheduler_exec.py`；沙箱不可用/失败不回落宿主 shell），受 `[shell] allow_commands/allow_cwd` 约束（add 准入 + 执行前复核；拒绝写 `schedule-refused`），写 `shellguard.audit`（`schedule-start`/`schedule-run`/`schedule-error`/`schedule-refused`）；未注入 runner（如极端测试环境）时只记录“未配置执行器”，不执行。退出面板时调度线程停止，正在执行的命令最多等当前 `run_command` 60 秒超时。
- **notify**：待展示队列 `panel/data/notifications.json`（每会话 ≤50 条、全局 ≤500；`GET /api/notifications?conv=…` 取出并清空，聊天页每 4s 轮询并按当前会话弹应用内 toast）；同时 daemon 线程 best-effort 系统通知（Windows PowerShell NotifyIcon / Linux `notify-send` / macOS `osascript`，失败静默，不阻塞入队）；每会话 10s 最多 1 条、每分钟 ≤4 条；message 1–500 字、title ≤80。只写队列（内部状态），不写工作区、不联网。
- **`env_info` / `diff_view` / `search_text`**：纯只读、宿主进程执行；`env_info` 固定白名单探测外部工具版本（3s/项超时、60s 内存缓存，不跑任意命令）；`diff_view` 只在内存用 `core.patch.apply_unified` 预演，不写盘；`search_text` 合并旧 `grep`/`search_codebase`（无索引/无 embedding；跳过忽略目录、>512KB/二进制文件，最多 5000 文件、输出约 9000 字符；普通模式按空白拆词，**同一行全部命中**才匹配，不跨行 OR；旧名只在执行入口映射到 `search_text`）。`search_text` 的正则复用旧 `search_codebase` 的进程内匹配（无独立子进程隔离，复杂正则请改普通关键词或拆小）；保留的旧 `grep` 执行别名仍走 `grep_scan.py` 子进程（5 秒硬超时、命中上限 200、最多 3000 文件/单文件 400KB）。
- **`run_tests`**：full 权限、`exec` 高危、需审批；与 `run_command` 同 sandbox worker/白名单/审计（`tool-start`+`shell-run` 带 framework）。cwd 必须在工作区内（`_resolve_inside`），自动识别 pytest/npm/cargo/go/unittest 或显式 `command`，超时 5–600 秒（默认 180）；返回 JSON 结构化结果（exit_code/passed/failed/errors/skipped/failures/output_excerpt）；`exit≠0` 时 JSON `ok=false`，但工具调用本身返回文本让模型读取结构化失败。`[shell] allow_commands` 白名单会按自动识别的同一条命令/ cwd 校验（宿主侧识别与 worker 执行同一命令，避免“识别出的命令绕过白名单”）。pytest 未安装时（显式 pytest 命令或带 pytest 配置的自动识别）JSON 带 `hint`：安装 pytest 或显式改用 unittest；不会静默自动替换框架（pytest 专有写法在 unittest 下可能误报）。
- **`watch` / `template`**：`watch` 有界 ≤30s、只在**调用期间**等待（以调用时刻为基线；不回看调用前已发生的改动；要观察自己触发的改动需 `run_in_background` 并发写或外部修改；不是常驻 watcher；只比较 `mtime_ns+size`，最多 5000 文件/200 条报告；`timeout_ms=0` 只取基线立即返回）；`template` 仅 `python-cli`/`python-lib`/`static-web`，目标非空或已有文件拒绝，模板为内置固定相对路径（不联网/不装依赖），在 sandbox worker 内写（同 write_file 隔离）。

## 动态工具来源与凭据（P0）

### 自定义工具

- **存储**：`panel/data/custom-tools/<slug>/tool.json`（manifest v1）+ `tool.py`；工具名固定
  `custom_<slug>`，与内置工具重名/非法名称/符号链接/联接/超限文件都会被拒绝。manifest 字段见
  `panel/core/custom_tools_schema.py`（`schema`、`name`、`permission`、`suggested`、`timeout_ms`、
  `output_chars`、`enabled`、`writes`、`params`、`sandbox_profile`、`memory_mb` 等）。`sandbox_profile`
  缺省时有 `writes.params` 或 `writes.snapshot=true` 推导为 `workspace`，否则 `readonly`；显式 `readonly`
  与 writes/snapshot 互斥。`memory_mb` 为 128..4096（MiB），默认 512。
- **权限与信任**：`permission` 只接受 `full`；T1–T4 免询问次数均为 0。`writes.params` /
  `writes.snapshot` 已落地：动态调用执行前按声明路径解析工作区内目标，只有 `snapshot=true` 才调用
  checkpoints 建快照，**快照失败拒绝执行、不伪报成功**；新建目标、目录、越界路径与超限文件不建快照，
  `trial` 不建快照。执行前后只比较声明路径的指纹，成功且有变化时上报产物与 `[产物]` 行，失败不报成功；
  未声明路径的任意代码行为不在观察范围。标准/办公/代码模式需在 `tools_custom_extra` 显式列出
  `custom_*` 且 `tags` 支持对应模式/档位才进入；`custom` 模式仍用 `tools_custom`。
- **执行**：`ctl.exec_tool` 经 `core/dynamic_exec.py` 调用 `core/custom_tools_exec.py`，最终走
  `core.sandbox.run_tool("run_python")`；需要会话有效权限 `full` 且沙箱可用。面板进程只读写
  manifest/源码（校验时解析 AST），不 import/exec `tool.py`；控制台「我的工具」的试运行也走同一
  沙箱执行链。
- **管理 API**：`/api/custom-tools/list|get|create|update|set-enabled|delete|trial-run`。
- **隔离与锁**：`sandbox_profile=readonly`（工作区只读+私有 TEMP 可写+禁网）或 `workspace`（工作区可写），
  `memory_mb` 配额由沙箱执行；Windows 用只读 AppContainer+Job 内存上限，Linux 用 Landlock/seccomp+RLIMIT_AS
  （每进程地址空间，非 cgroup/进程树合计）；能力不足/沙箱关闭时 fail-closed，不回落面板进程。数据根
  `.custom-tools.lock` 跨进程文件锁串行化读写，超时 `tool_locked`/API 409。执行结果/审计含
  `sandbox_profile`、`memory_mb`、`isolation{...}`；权限仍固定 `full`、四档免询问 0，不能宣传为只读安全。
- **边界**：无 CPU/磁盘配额与 Linux 进程树合计内存；快照只覆盖 `writes.params` 声明的工作区路径，
  不是通用文件追踪。`suggested` 只生成目录 `tags` 作为元数据/筛选提示，不会自动写入模型卡。
  `tools_custom_extra` 默认空，需卡片显式列出才可能进入标准/办公/代码工具面，不会自动注入或覆盖内置；
  `custom` 模式忽略该字段。manifest 已支持可选 `exclusive_group`/`overlaps` 关系元数据；无效或冲突
  关系在目录装配时被过滤并暴露 `relation_errors`，不做运行时强制互斥。

### MCP

- **存储**：`panel/data/mcp-servers.json`（`schemaVersion=1`）。每个 server 记录 transport
  （`stdio` / `http` / `sse`）、command/args/env 或 url/headers、`profile`、`enabled`、`timeout`、
  `idle_timeout_s`、`workspace_roots`、`tool_overrides`（可覆盖 `level`/`required_level`/
  `exclusive_group`/`overlaps`）、`pinned_version` 与已发现的工具缓存。`idle_timeout_s` 默认 300 秒，
  0 表示禁用，启用时为 5..86400 秒，仅本地 stdio 的空闲退出使用。控制台在来源选 `mcp` 时显示 server
  管理（`panel/assets/ui/mcp-servers.js`），编辑页可设置空闲超时、列表显示值；编辑区还有
  `mcp-component-entries.js` 提供的已安装 MCP 组件入口下拉与只读入口路径（`mcpComponentSelect` /
  `mcpComponentEntry`），选定后点「从组件填充」。该填充仅用于 stdio，先要求填写工作区根，读取
  `/api/components/mcp-suggestion`（含 `entry`）后**只填表单**，不自动保存、启用或发现，最终仍需操作者点保存。
- **传输与执行档案**：本地 stdio 走 JSON-RPC；远端 `http` 走 Streamable HTTP POST，响应兼容 JSON 与
  SSE 流（按 `id` 取结果、忽略服务器 method、校验/忽略非目标消息）；远端 `sse` 支持旧版 HTTP+SSE
  （先 GET 事件流、等待 `endpoint` 事件、同源校验、`Mcp-Session-Id`）。远端固定 `full` 档案且
  数据离开本机（`data_leaves_host`）；SSE 单行/总字节有上限，超时/取消/断线会清理并脱敏。本地
  `read`/`write` 由 MCP 专用平台沙箱（`panel/core/sandbox/mcp*.py`）承载，`core/source_runtime.py`
  已注入真实适配器：Windows 用 AppContainer + Job Object，工作区按档案只读/读写、禁网、私有 temp，
  关闭/超时/取消会清理整个进程树（已真实验证）；Linux 用 Landlock + seccomp（禁网、放行本地 AF_UNIX），
  已在 WSL Ubuntu 24.04.5 LTS（内核 6.18.58.1-microsoft-standard-WSL2、Python 3.12.3）真实运行
  MCP 定向 108/108、沙箱 13/13（工作区只读/读写、禁网、独立 temp、进程树/超时清理）。
  `read`/`write` 至少需要一个已存在且有效的 `workspace_roots`（不能是盘符/文件系统根，cwd 须在其内）；
  平台/内核不支持时 fail-closed、**不回落宿主**。本地 `full` 是显式宿主侧运行（`host_side`）。
  工具所需权限 = `max(server 档案, 工具更严格标注)`。
- **发现与勾选**：MCP 工具清单必须显式调用 `/api/mcp/discover` 或 `/api/mcp/rediscover` 后写入缓存，
  再在模型卡 `tools_mcp` 勾选；不会按 server 自动注入卡片，也不会自动出现在 TLH 标准/办公/代码面。
- **凭据**：配置里的 `env` / `headers` 只保存引用，支持 `env:NAME`、`${NAME}`（启动时环境）与
  `secret:NAME`（`SecretStore`）；明文会被拒绝。`core/source_runtime.py` 给 MCP runtime 注入
  SecretStore 查询函数，值只在启动/调用时放进内存，日志与错误文本脱敏。
- **管理 API**：`/api/mcp/list|get|add|update|set-enabled|remove|discover|rediscover|profile-status|profile-support`。
- **边界**：默认不发送 `sampling` / `roots` / `elicitation`（server→client 请求默认回 -32601，仅注入处理器并显式声明能力时处理）；`http` 初始化后另开独立 GET 事件流监听通知/请求，断线按退避重连并携带 `Last-Event-ID`，405/4xx 停止；每个
  server 并发上限默认 1（由 ResourceGovernor 排队）；`idle_timeout_s` 只清 TLH 启动的本地 stdio
  进程树/管道/temp，活跃调用不被杀，下次按需重启；`http` 带会话 ID 时在 `close()` 尽力发送 HTTP
  DELETE 显式终止会话（可选 `MCP-Protocol-Version`；405/非 2xx/网络失败忽略，不阻断本地清理；旧版 HTTP+SSE 的 GET endpoint 流程已支持）；
  MCP 工具 T1–T4 免询问默认 0、`meta=false`。

### 凭据存储（SecretStore）

- 路由：`/api/secrets/list|set|delete`（`panel/api/post_secrets.py`）；`list` 只回名称/后端/时间，
  **不回显明文或密文**。数据文件 `panel/data/secrets.json`。
- Windows 使用 DPAPI；POSIX 使用 `0600` 文件权限。MCP 的 `secret:NAME` 经此查询；未转换/未注入时
  拒绝解析，错误只报引用名。

## 组件与下载（P0/P1）

- **索引**：默认 `panel/components.index.json`（可用 `TLH_COMPONENTS_INDEX` 覆盖）。已收录：
  llama.cpp `b13893` 的 `win-x64-cpu`、`win-x64-vulkan`、`linux-x64-cpu`；`mcp.filesystem` v3.0.0
  （`node-package`，官方 npm 包 `@modelcontextprotocol/server-filesystem@3.0.0`，主包 + 12 个依赖的
  真实 URL/size/SHA-256/npm SRI，`node>=24`，变体 `any-any-node24`，入口
  `node_modules/@modelcontextprotocol/server-filesystem/dist/index.js`，`postInstall: ["mcp-config"]`）；
  `mcp.episoda` v1.1.2（PyPI `episoda-core-mcp` wheel，`python-package`，入口
  `site-packages/episoda_core_mcp/server.py`，社区第三方，默认 DB 在当前账号主目录、需 `ENGRAM_DB_PATH`）；
  `tlh` v0.3.1 的 `win-x64`、`linux-x64`（真实 GitHub 资产大小/SHA-256，`restart` 元数据说明
  `restart` 元数据标记 `entry` 仅作安装/布局校验（Windows 包为 `setup.ps1`）、不是隐式启动器；实际启动器优先已有 `chat-app/tlh.exe`（Windows）或 `scripts/open-tlh.sh`（Linux））。组件安装根目录默认 `<TLH 安装根>/components`（`TLH_COMPONENTS_DIR` 可覆盖）。
  顶层 `runtimes` 收录托管 Node `24.21.0` 的 win-x64/linux-x64 真实资产；容器安装已支持受控
  `docker`/`podman` 拉取+inspect（必须 `image@sha256:<64hex>` 固定引用且与变体 sha256 一致；不启动容器/不挂载宿主目录/
  不加特权；本机无运行时则 `ContainerRuntimeUnavailable`）；Python 运行时当前仅探测本机可用版本，未加入固定公开归档条目。
- **镜像与回退**：默认索引为 GitHub 资产（llama.cpp 三变体、`tlh` win/linux）配置
  `https://gh-proxy.com/`、`https://gh-proxy.org/` 两个加速镜像，为 `mcp.filesystem` 主包与
  12 个依赖配置 `https://registry.npmmirror.com/`；`url` 仍保留官方源，`mirrors` 存同文件镜像 URL，
  复用同一 size/SHA-256/SRI。下载始终先试官方 `url`，再按**生效镜像顺序**尝试备用镜像：连接/下载失败或
  大小/SHA-256 不匹配都会继续尝试下一个源，每个候选都必须通过校验才写入内容寻址缓存并记录实际来源 URL；
  全部失败时列出各来源原因。镜像仍是第三方服务，完整性由固定哈希兜底。
- **镜像顺序配置**：`[components] mirror_order`（例如 `gh-proxy.org, gh-proxy.com,
  registry.npmmirror.com`）持久化备用镜像的优先顺序；聊天设置 →「文件选取」→「组件与下载」的
  `mirror_order` 输入框可编辑并点「保存」（`POST /api/components/mirror-order`：空 body 只读返回生效
  顺序，`{"order": "主机名或 URL 前缀列表"}` 保存，`{"reset": true}` 清空；清空输入框后保存即恢复默认；
  保存前备份配置，未知主机名返回 400 且不写入）。顺序优先级为环境变量
  `TLH_COMPONENTS_MIRROR_ORDER` > 配置
  `[components] mirror_order` > 索引原顺序；环境变量生效时输入框回填其值，保存配置不会改写环境变量。
  令牌可以是镜像主机名（如 `gh-proxy.org`）或 URL 前缀（如 `https://gh-proxy.org/`）；未列出的镜像不会
  被禁用，仍按索引原顺序排在已列镜像之后。官方 `url` 永远第一，固定 size/SHA-256/SRI 校验与失败换源
  逻辑不变；该配置只影响下载尝试顺序（含 TLH 更新检查展示的链接顺序），不改变更新检查默认仍只读本地索引（可选联网见下）。
- **安装/状态**：`archive`（zip/tar，含 `tar.gz`）、`link-only`、`node-package`、`python-package`。
  `node-package` / `python-package` 做**隔离安装**：主包/依赖下载到内容寻址 blob 并校验 SHA-256 与可选
  SRI，安全解压到该组件版本目录自己的 `node_modules`/`site-packages`，校验包 name/version；不执行
  `npm`/`pip`/`setup` 脚本，不污染全局路径；复用 active/previous 原子切换、回滚、pin、清理、锁与
  依赖 blob 引用保护。运行时本体可由 `component_runtime.py` 按顶层 `runtimes` 获取到
  `<components>/runtimes/<name>/versions/...`（独立 `state.json`、不改 PATH/系统目录，托管运行时存在时
  解析命令首项替换；`ComponentManager(runtime_auto=True)` 安装预检启用，失败降级；面板现有
  `/api/components/install` 默认不开启自动预检，显式 API `/api/components/runtimes/status|install`；
  `mcp.filesystem` 的 `runtime.node>=24` 未托管时仍回退本机 PATH）。Python 运行时无固定归档条目。
  容器安装状态 `/api/components/container/status`；`installType=container` 签名策略默认 digest，`required` 需注入
  container_verifier 否则 fail-closed；卸载/回滚不自动删除已拉取镜像（仅失败拉取清理）。聊天设置 →「文件选取」→
  「组件与下载」调用 `/api/components/list|install|rollback|cleanup|uninstall|pin|link`。
- **MCP 组件建议**：`mcp-config` postInstall 只在组件版本目录生成 `mcp.config.suggested.json`，
  **不写 MCP 配置、不注入工具/卡片、不改信任/权限**。只读 API `/api/components/mcp-suggestion`
  返回启动命令、建议 roots、`executionProfile=read`、步骤/备注；控制台 MCP 管理页可「从组件填充」，
  仅 stdio、先要求工作区根，只填表单，不自动保存/启用/发现。
- **TLH 更新助手**：`panel/core/update_assistant*.py` + `scripts/apply-tlh-update.py|.ps1|.sh` +
  `panel/api/post_update*.py` + 共享 `panel/assets/ui/update-assistant.js`（仅在聊天设置「组件与下载」
  提供 TLH 更新卡片；控制台不保留入口，英文词条在 `i18n-en-update.js`）。API：`/api/components/update/status|check|stage|prepare|apply`。
  `status` 只读（本地版本读安装根 `pyproject.toml`、组件索引 TLH 条目、暂存侧车、结果/备份）；`check`
  默认只读本地索引、不联网；body `{"network": true}` 或环境变量 `TLH_UPDATE_CHECK_NETWORK=1` 可实时查询
  GitHub Releases/tags 与 npm registry，返回 `upstream` 报告（超时/失败降级；远端版本不生成 size/SHA，
  不能绕过本地索引固定哈希，远端独有版本仍不能 stage）；`stage` 下载并校验暂存（支持后台任务进度/取消）；
  `prepare` 写退出后计划；`apply` 必须
  `confirm=true`，等待当前面板 PID 退出后由外部助手执行替换。当前仓库/索引同为 0.3.1，UI 显示已是最新。
  外部助手带跨进程更新锁、结果/侧车、备份、替换、健康失败回滚与重启；**重启/健康分离**：启动器缺失或
  启动失败不回滚已通过健康检查的更新，返回 `needsManualStart`/重启提示。临时安装根的真实外部助手子进程
  e2e 已通过（真实 `panel/core` 副本、真实 apply 脚本、备份/替换/静态健康/临时启动器/回滚/超时/锁/
  跨安装根）；**真实 live TLH 外壳退出、真实发布 zip 替换、真实浏览器/服务重启探测未验收**。
- **下载/验签/进度**：默认下载器对已有 `.part` + `.part.json`（ETag/Last-Modified/大小）使用 `Range`/`If-Range`
  断点续传，校验 206 `Content-Range`、200 回退截断、416 重试与最终 SHA-256/size；弱 ETag/无校验器不续传。
  索引变体可声明 `signature: {algorithm:"rsa-sha256", publicKey:<PEM>, signature:<base64>, keyId?}`（RSASSA-PKCS1-v1_5+SHA-256，
  RSA>=2048），无声明或未校验前状态为 `unverified`，校验失败 fail-closed；`register_verifier` 可扩展算法。
  组件安装/TLH 暂存可走 `/api/components/tasks/start|status|cancel` 后台任务（`.tasks/*.json` 侧车，重启后未结束报
  `interrupted`，取消由内核释放租约并清理临时文件）；聊天设置「组件与下载」与 TLH 更新卡片显示进度/取消。
- **边界**：上游签名材料当前索引未提供（真实组件均显示未验签）；注入 `fetch` 不支持 Range；面板重启不自动恢复
  运行中下载线程；容器需本机 docker/podman，当前无真实成功 e2e，未实现容器启动/卷挂载/私有 registry 认证/内置
  cosign 验证；Python 运行时固定归档条目缺失；TLH 更新不自动进入替换流程。

## 编排与资源治理（P0）

- **编排**：模型卡键 `orchestration` = `linear`（默认）/ `plan_execute` / `manager_worker`（缺省回退
  `[tools] orchestration`，再回落 `linear`）。`plan_execute` 回合开始单次 JSON 规划（失败降级线性），
  使用内部工具 `update_plan`，计划状态持久化在 `panel/data/orchestration`（`LLAMA_ORCHESTRATION_DIR`
  覆盖）；`manager_worker` 使用内部工具 `spawn_agent`，只读一层 worker、共享预算/账本、默认串行、
  最多 4、带超时/取消，worker 不能写文件或执行命令。worker 的待审批调用以生成式事件泵进入根事件流，
  `tool.approval` 归属 worker id 与格式化 call_id；批准带票据继续，拒绝/超时/票据失效会回交拒绝结果；
  父取消/worker 超时级联，超限 `force_confirm` 仍走审批，不绕过权限/配额/审计/预算。审批归属写入
  `ConversationRun.approvals`（`pending/approved/denied/timeout/gone/cancelled/skipped`）；活跃票据/墓碑
  持久化在 `approval-tickets.json`（与 `approval-state.json` 同目录，签发/决定/核销原子落盘、落盘失败
  fail-closed，重启后可继续批准/拒绝、过期/父取消/续跑撤销，未过期 pending 恢复为 pending）。
- **显式中断恢复**：`POST /api/orchestration/resume` 支持 `plan_execute` 有剩余步骤或 `manager_worker`
  带 worker 的 `interrupted`/`cancelled` 运行：修复未闭合工具调用为取消回执、拒绝非末尾悬空、不重放
  已完成/有副作用步骤与已完成 worker 结果，只重跑未完成 worker（同 worker id/审批归属）；新回合与父
  运行共享预算计数（`budget_policy = shared_parent_budget`，继承父已用/上限/用量并在父剩余额度上累加，
  父记录不改写）；父预算已耗尽时 409（`budget_exhausted`）拒绝续跑，无父预算快照的旧记录回落新回合预算；
  同一父运行只续跑一次。`POST /api/orchestration/abandon` 标记计划/worker 取消且不可再续跑。控制台需
  二次确认，服务端再次校验状态/策略/父运行/会话；续跑不会恢复进行中的流式输出、单个工具/worker 内部
  状态，已返回部分流式文本只保留历史不重新下发；取消回执不算已完成工具。
  状态在 `GET /api/state.orchestration`（含计划、worker、预算、`approvals`、续跑信息）；控制台
  「编排详情与续跑」面板展示步骤/证据/重规划、worker 父子/状态/预算/摘要、审批归属与续跑信息，聊天页
  有事件 v2 的可折叠动态展示并显示 worker 审批归属。
- **资源治理**：`panel/core/resource_governor.py` + `resource_runtime.py` + `agent/resource_wire.py`。
  工具池 `read`/`network`/`exec`/`heavy`/`background`/`storage` 初始容量 4/4/2/1/2/2（探测不到
  内存或可用内存过低时用保守 2/2/1/1/1/1）；模型按实例槽位默认 1；MCP 按 server 默认 1。
  `background` 用于后台任务与定时命令的整个生命周期租约（由后台线程持有，完成/停止/超时/失败时
  释放；排队中的后台任务可被 stop 取消，且不会杀掉正在运行的后台任务）；`storage` 用于
  `download_file` 与组件安装的 disk/RAM 字节准入。支持排队、取消、超时、释放，只在真正等待时发
  `resource.queued` / `resource.granted`，等待不计入 `active_ms`（后台任务没有 active_ms 语义）。
- **模型加载/切卡/卸载字节准入**：`panel/core/resource_estimates.py` 估算模型加载（权重 + KV + 运行时
  余量；KV 不乘槽位，GPU/CPU 分；VRAM 不可探测时保守并入 RAM；RAM 不可探测时 fail-closed）。
  `resource_runtime.acquire_model_load/model_load_plan/remember/release/model_load_roles` 使用
  `model` 池的 `load:<role>` key；`JobRunner` 在启动/停止/切卡/池操作前先释放旧角色再申请新租约，
  准入失败不启动脚本，成功后保留租约。真实只读 VRAM/内存/磁盘探测由 `resource_probe.py` 提供
  （nvidia-smi argv + 超时，失败降级为未知并保守回退 RAM，`/api/state.resources.probe` 暴露来源/状态/错误）；
  共享租约账本 `panel/data/model-load-leases.json` + `.lock`（`TLH_RESOURCE_STATE_DIR` 可覆盖）用跨进程
  文件锁 + 原子写，按 role/slot 互斥与 RAM/VRAM 字节准入；启动器临时记录 300s TTL，损坏时 fail-closed。
  `JobRunner` 对切卡/重启按资源总量预检（旧实例仍占显存），精调运行期申请 `slot=tune` 租约，保活/`start-llama`
  启动器经 `panel/resource_lease_cli.py` 申请/释放，TLH 更新脚本在仍有模型加载时返回 `blocked`/`manualRequired`；
  `sandbox.run_tool`/`tools.run` 直接路径也经 `resource_runtime.tool_gate` 估算并申请工具池，后台/定时已有
  `background` 租约时不重复门控。**边界**：直接绕过启动脚本运行 llama-server 无法拦截；无 nvidia-smi/非 NVIDIA
  仅降级未知（无 AMD/Intel 探测）；共享租约轮询式非严格 FIFO，面板异常卡住需 `resource_lease_cli.py status/release`；
  Linux 启动器门控在共享 `start-llama-common.sh`，未真机 Linux 实测；真实模型加载/切卡/更新重启仍需 live 验收。
- **Office/PDF/归档字节准入**：`export_pdf`、Office 创建/编辑、`archive` 创建/解包的估算作为 heavy 工具池
  租约的 RAM/disk 字节传入 Executor 全局限流，小任务正常通过；直接 `tools.run`/`sandbox.run_tool` 路径也经
  `tool_gate` 申请工具池租约（后台/定时不重复门控）；直接调用 `sandbox.engine.run_tool` 的内部路径不在包装内，
  估算存在执行前文件变化的时间窗。
- **后台任务估算**：`resource_background_ram_mb` 默认 32（1..4096，按命令特征增量）并受
  `resource_background_ram_max_mb` 默认 512（1..65536）封顶；磁盘按日志上限（后台 `MAX_LOG_BYTES`
  1,000,000，或定时 8MB 临时日志）+64KB。后台与定时命令已接入，内存不足会排队/拒绝。
- **容量配置 UI**：控制台资源区可编辑 **13 个** `[tools] resource_*` 键（8 个池容量 0..64、3 个预留
  0..1048576 MB、2 个后台键）；支持校验、确认与错误回显，保存只 POST `/api/tools/config` 的变更键，
  备份后写入并 reload 配置元数据。**需重启面板才生效，不会自动重启**；不写 live 数据，不绕过接口。
- 可选 `[tools]` 键：`resource_read_pool` / `resource_network_pool` / `resource_exec_pool` /
  `resource_heavy_pool` / `resource_background_pool` / `resource_storage_pool` /
  `resource_model_pool` / `resource_mcp_pool`（整数 0–64，0 = 该池暂停授予；非法值回退默认并在
  `GET /api/state.resources.config.errors` 记录）以及 `resource_ram_reserve_mb` /
  `resource_vram_reserve_mb` / `resource_disk_reserve_mb`（预留，单位 MB；非法值回退默认；磁盘
  未配置时运行时默认 2GiB）、`resource_background_ram_mb`、`resource_background_ram_max_mb`。
  配置在进程内首次创建治理器时读取，修改后需重启面板生效。
  `GET /api/state.resources` 给出 `config`（有效容量/预留/错误）、`pools`、`waiting` 队列、`leases`、
  `resources`、`summary` 与 `parallel`。控制台「资源与并发」折叠区（`resource-status.js`、
  `ui.html#resourceStatusGroup`）包含只读状态/队列与并发策略展示，以及可编辑的容量配置区；只读区
  默认折叠、展开或点「刷新」读取 `/api/state`，不写配置、不申请/释放租约、不改权限或审批。
- **边界**：模型加载已接 JobRunner、精调、保活/启动器与更新重启检查；直接绕过启动脚本的 llama-server
  无法拦截；字节准入仍是**估算**且有执行前文件变化时间窗；真实 VRAM 探测未替代估算，实际模型加载/切卡未在 live 验收。

## 配置 schema v2 与迁移（P0/P1）

- `panel/core/config_schema.py::CARD_SCHEMA_VERSION=2`。卡段可写 `schema_version`；模型卡状态
  （`GET /api/state` / 模型卡记录）给出 `schema_version`、`needs_migration`、`compatible` 等字段。
- **迁移内容**：旧三档信任 `conservative` / `standard` / `lenient` → `t1` / `t2` / `t3`；旧 `custom`
  的 `limit_*` 汇总为 `trust_overrides`；旧 `trust_ask` 清空（不再参与判定）；`schema_version` 写为 2。
- **接口**：`POST /api/config/migrate` 默认只读预检（不写配置），只有显式 `apply=true` 才备份、核验并
  写入；响应扩展为 `plan/sections/cards/tools/warnings/backup/verification` 等字段。命令行/脚本调用
  不要传 `apply=true`，除非已确认预检差异和备份路径。
- **控制台**：模型卡「harness 功能（模型卡）」里的「配置迁移」卡片（`ui.html#migrationCard`、
  `migration-core.js`/`migration.js`）提供「只读预检」「应用迁移…」；页面加载时只检测并提示旧
  `schema_version`，不会自动 POST 或自动迁移。应用前会确认，备份失败/核验失败不写回，写入后做迁移后核验。
- **新卡**：`POST /api/models/new` 创建时直接写入 `schema_version = 2`；已有旧卡仍需显式迁移或读侧兼容。

## P1 工具信任矩阵、迁移预检与校准（2027-01-02）

### 工具信任矩阵（只读）

- 控制台 `panel/assets/ui/trust-matrix-core.js` / `trust-matrix.js`（`ui.html#trustMatrixSection`，在
  「harness 功能（模型卡）」内）按当前卡展示工具矩阵；数据来自 `/api/state` 的 `tools`、
  `trustPresets` 与当前卡字段，当前卡有效面/轮次按真实 state 显示。
- 可按来源（全部 / TLH 内置 / 自定义 / MCP）、用途包（标准/办公/代码/自定义）、搜索文本筛选，并可
  「只看当前卡有效面」；逐工具展示所需权限、审批标记、T1–T4 每回合每工具免询问次数与超限确认、当前卡
  值（含草稿/自定义覆盖）。
- **风险提示**：对写/命令/需审批工具（`approval` 或 `level=write/full`），任一预设档每回合免询问
  ≥30 标「明显放宽」；单工具 ≥200 或负数（不限）或**全部**高风险工具都 ≥30 标「全放开」；未到全放开
  但至少 5 个高风险工具 ≥30 标「大范围放宽」（前端常量 `TMC_WIDE_LIMIT=30`、`TMC_OPEN_LIMIT=200`、
  `TMC_WIDE_MIN=5`）。
- 矩阵是只读展示：重置为默认选择、导入当前预设只改信任草稿 `trustDraft`，保存仍走既有信任保存路径；
  不新增配置键，也不会自动应用草稿。

### 配置迁移预检与应用（`config_migration*.py`）

- `panel/core/config_migration.py` / `config_migration_plan.py` + `panel/api/post_config_migrate.py` +
  `post_sys.py` 的 `/api/config/migrate`，控制台 `migration*.js`。默认只读预检；页面加载只从
  `/api/state` 检测旧 schema 并提示，不自动迁移。
- **预检内容**：按卡逐字段 diff（旧→新）与 warnings、工具引用别名/稳定来源 ID、工具面变化（读侧
  `tools_custom_extra` 等字段也纳入）、schema `old/new`、备份目录/是否必需与回滚说明；`tools` 汇总含
  `aliases/renamed/deleted/invalid/unresolved/injectedExternal` 等引用状态。旧 `grep` / `search_codebase` → `search_text`；自定义 `custom_*`、
  MCP `mcp__*` 作为稳定 ID 保留；旧卡显式转五维时固定走 **TLH `custom` 面**，不会把外部工具静默注入
  标准/办公/代码面；未知/缺失引用保留为 `unresolved` warning，不猜目标。
- **安全处理**：未来版本卡段、坏类型/非对象字段、非法 `trust_overrides` 等不自动改写并给出 warning；
  不把无法解析的值静默修正。
- **应用**：`apply=true` 时先备份配置文件并核验备份内容（原文一致）、再写入；成功后核验迁移字段落盘、
  schema 达标、幂等、未计划字段与密钥引用保持不变。备份失败或核验失败时返回错误，不写半截配置。
  `backup` 给出目录/路径/是否执行/是否通过核验，`verification` 给出检查结果与错误。
- **不会自动迁移**：需要显式点击/调用并确认；应用后仍需按既有流程重启/重新加载面板。

### 工具并发（P1，无新增配置键）

- 由卡片信任档 `trust` / `trust_base` 推导：T1/T2 关闭自动并发（上限 0），T3 上限 2，T4 上限 4，
  `custom` 跟随 `trust_base`（缺失/非法基准按关闭处理）；旧夹具中的非 T 档值保留兼容。
- 只有 TLH 来源、分类 `read`/`network` 且声明 `parallel-read`/`parallel-safe` 的只读工具可并发；
  MCP/自定义/写/重型/执行仍串行。仅连续自动只读段并发，混合批次其余按原顺序串行，结果/事件顺序不变。
  详见 `docs/TOOLS.md`「并发策略」。

### 信任校准（`trust_calibration*.py`）

- 初判仍是 `E0 = P_total × Q(bpw)`，T1–T4 对应的 12/24/50/100 轮次初判、既有
  `level/max_rounds/reasons/e_score` 字段保持兼容；校准不会改变它们的历史口径。
- `core/trust_calibration.py` 从 GGUF/模型信息估算 MoE 活跃参数量（`experts` / `experts_used` /
  `expert_shared_count` 等），缺失激活专家数或总参数时保守回退总参数并标记 `fallback`；同时生成
  家族/模板能力信号（`family/base_family`、`is_moe`、`has_tools`、`has_thinking` 等固定特征）。
- `core/trust_calibration_model.py` 对 `ln(E_cal/E0)` 做离线岭回归拟合/更新（默认最小样本 8、岭
  系数 1，带模型校验与回退）；`core/trust_calibration_log.py` 提供可选脱敏本地日志，仅在显式设置
  `TLH_TRUST_CALIBRATION_LOG` 时记录（`TLH_TRUST_CALIBRATION_LOG_MAX` 1..1000，默认 200）。
- 结果输出 `calibrated_e_score`、`calibration_applied`、`calibration_status`
  （`none`/`fitted`/`fallback`/`invalid`）、`calibration_version`、`calibration_basis`、`calibration`
  等元数据；无模型、样本不足或坏数据时保持初判并标 `fallback`。
- **默认不拟合**：仓库不附带公开 benchmark 数据，默认没有拟合模型；校准模型只从
  `TLH_TRUST_CALIBRATION_FILE` 显式加载，日志只从 `TLH_TRUST_CALIBRATION_LOG` 显式启用。不要对外
  宣称已有实测拟合结果。

## LoRA 适配器与技能（模型卡，v0.3.2）

两者都是「全局保存一份、模型卡只存 ID 列表」；base 卡就是 `[gpu]` 段，普通卡写各自段。

| 键 | 段 | 形状 | 说明 |
|---|---|---|---|
| `lora_enabled` | 卡段 | CSV | 已启用 LoRA ID（`lora_<sha256 前 16 位>`）；顺序即启动加载顺序 |
| `lora_scales` | 卡段 | JSON 对象 | `{"lora_<hash>": 0.8}`；可保留未启用项；缺省 `1.0`；允许 `0`（仍加载、占资源）；不允许非数字/非有限值 |
| `skills_enabled` | 卡段 | CSV | 已启用技能 ID；内置项为 `builtin_<slug>`，上传项为正文 sha256（64 位十六进制） |

### 存储与全局清单

- **LoRA**：`<数据根>/loras/`（默认 `panel/data/loras/`）下 `manifest` 清单与 `files/<id>.gguf` 副本；按内容 sha256 去重，同名不同内容报冲突、不静默覆盖；流式拷贝与哈希；只接受 `.gguf`。删除只删 TLH 副本与清单项、并从所有卡清理引用，**不删除操作者原文件**；被卡引用时未确认删除返回 `need_confirm` + `affected`（role/label）。文件缺失在清单/模型卡上可见。
- **技能**：`<数据根>/skills/`（默认 `panel/data/skills/`）下 `index.json` 与 `<id>.md`；随仓库发布的内置技能位于 `panel/skills/*.md`（只读、不可删除/覆盖、默认未启用）。上传只接受 `.md`（读取上限 2 MiB、空文件拒绝），按内容 sha256 去重，同名不同内容报冲突；frontmatter 只接受 `name` / `description` 两个顶层字符串字段，**仅展示用、不注入**；解析失败返回可见 `parse_error` 并把整份文本按普通 Markdown 回退。文件缺失/不可读会可见报错。
- `LLAMA_PANEL_DATA` 环境变量同时决定两处数据根；清单写入使用锁与原子替换。

### API（POST，JSON）

| 路径 | 请求 | 响应 |
|---|---|---|
| `/api/loras/list` | `{}` | `{ok, items:[{id,name,size,sha256,file_exists,created_at,base?}]}` |
| `/api/loras/import` | `{paths:[...]}` | `{ok, results:[逐项 ok/id/deduplicated/error/code], items, all_ok, imported, failed}` |
| `/api/loras/delete` | `{id, confirm?}` | 被引用且未确认：HTTP 200 `{ok:false, need_confirm:true, affected:[{role,label}], message}`；确认后 `{ok:true}`，所有卡引用与缩放随之清理 |
| `/api/model/lora-scale` | `{model, id, scale}` | `{ok, model, id, scale, lora_scales}`；只写该卡该 ID 的缩放，不提交其它字段、不重启 |
| `/api/skills/list` | `{}` | `{ok, skills:[{id,name,source:"builtin"|"user",description,body_chars,parse_error,file_exists}]}` |
| `/api/skills/get` | `{id}` | `{ok, skill:{id,name,source,description,body,body_chars,parse_error}}` |
| `/api/skills/import` | `{paths:[...]}` | `{ok, results, items, all_ok, imported, failed}`（同 LoRA 风格） |
| `/api/skills/delete` | `{id, confirm?}` | `{ok:false, need_confirm:true, affected}`（内置不可删；上传项确认后清理引用） |

上传只接受服务端已选路径（`/api/pick-file` 的 `multi` 扩展，kind `lora`/`skill`），不支持任意目录枚举。

### 保存、启动与运行时缩放

- **保存冲突门**：`/api/apply` 在写配置前检查同一张卡（含全局 `[extra] args` 与卡段 `extra_args`）是否同时存在结构化 `lora_enabled` 与 `--lora*` 文本参数；有冲突或文本无法可靠识别时返回 409 并拒绝保存，**不自动改写 extra_args**。仅旧式 `--lora*` 时保持原行为（作为高级逃生口）并计入预算。
- **启动参数**：`core/lora_args.py` 按 llama-server `--help` 能力探测生成参数：优先 `--lora-scaled FNAME:SCALE,...`；只有 `--lora` 且所有 scale 为 1.0 时回退 `--lora FNAME,...`；有缩放却只有 `--lora`、或两者都不支持时明确报错（fail-closed，不启动）。`scale=0` 仍会加载。`panel/lora_cli.py` 供 Windows（`start-llama.ps1` / `start-llama-common.ps1`）与 Linux（`start-llama-common.sh`）启动/保活/精调候选统一调用。
- **运行时缩放**：scale 自动保存后不立即改运行实例；下一回合开始前（自动摘要等任何模型请求之前）由 `agent.runtime.sync_lora_for_turn` → `core.lora_runtime.sync_for_turn` 同步：GET `/props` 与 `/lora-adapters`（每次按该实例的返回读取路径/顺序/id，不跨实例复用索引），只 POST 已加载的启用项 `[{id,scale}]` 并回读校验。要求实例 build ≥ **b12410**（含 llama.cpp PR #30367：改 LoRA scale 后不复用旧权重的 KV/前缀缓存）；旧版/未知构建明确拒绝。无运行实例时不改、只保存；已启用但实例未加载的项提示“需应用并重启”，不假装生效；接口/回读失败抛错并拒绝该回合，下一条消息重试同一路径（不缓存失败）。
- **推荐/精调**：`core/lora_budget.py` 把结构化与旧式 extra_args LoRA 的文件大小按保守上界计入显存/峰值/溢出/ngl/ctx 估算；结果带启用集合标识，集合或文件变化视为过期，仅 scale 变化不使显存结果过期。
