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

三个进程，职责清楚：

| 进程 | 角色 |
|---|---|
| `tlh.exe` | 原生窗口外壳；负责起面板、确保模型在跑、窗口外观（暗色标题栏、图标、窗口位置） |
| `pythonw app.py` | 控制台后端 + 静态文件服务 + 工具执行；**唯一**读写配置和会话的地方 |
| `llama-server.exe` | 推理服务，OpenAI 兼容接口 |

## 数据流

**发一条消息**：

1. 页面只发 `conv` + `prompt`（+ 附件 id / 文本附件）到面板的 `/api/agent/stream`
2. 面板的 `agent.loop` 组装 prompt、直连 8080 推理服务并解析 SSE
3. 若模型返回 `tool_calls`，`agent.executor` 在服务端走审批并调用 `ctl.exec_tool`
4. 面板把工具结果放回下一轮请求，直到模型给出正文
5. 面板把消息、usage/meta 写进会话；页面只消费事件并 `loadState()` 重画

旧路径（浏览器直连 8080、自己跑工具循环、整包写会话）已经删除。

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
[ qwen36 ]   # 覆盖同一组键
ctx_size = 65536
extra_args = --cpu-moe
```

启动时按「模型段 → 全局段 → 内置默认」三级回退，所以只写差异即可。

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
- 常驻池本来就不收空卡；控制台选中空槽时「应用并重启 / 一键推荐」禁用。

一张有模型的卡都没有时，应用/重启会明确报错，而不是尝试起一个空服务。

### 分片 GGUF 与视觉投影

llama.cpp 支持把一个大模型拆成 *-00001-of-00002.gguf / *-00002-of-00002.gguf 两片：
只要把**第一片**配成模型文件，--model 传第一片，其余分片按命名自动加载。

- 新建卡弹窗只展示第一片（split_primary），非第一片不会出现在可选模型里；
  模型卡尺寸按整组求和（只看第一片会把 33GB 报成 22GB，推荐参数会过于乐观）
- 后端 /api/models/new 直接拒绝非第一片，提示选第一片
- 视觉投影匹配先去掉分片后缀再比名字；mmproj-F16.gguf 这种**通用投影名**（Unsloth
  的 Qwen4 就是）没有模型信息时视为通用投影，用户显式选中即可，维度由 llama-server
  启动时校验；带模型名的投影仍旧按名字匹配、拒绝跨模型
- 注意：分片/投影的加载能力取决于 llama.cpp 版本（例如 Qwen4 需要含
  qwen4exp tokenizer 的构建），本项目只负责把路径和参数传对
- 手填绝对路径建卡时，新建卡弹窗会先扫**模型所在目录**找投影（扫描接口支持
  `?dir=绝对路径`）；已经建好的卡可以在「视觉投影」旁点「自动配对投影」：
  先只看模型同目录，没有可用候选才去 `models/`；候选必须通过 GGUF 元数据校验
  （`clip.vision.projection_dim == 模型 <arch>.embedding_length`），维度对不上的
  直接淘汰，再按「具名匹配优先、唯一通用投影次之」挑。新建/分配模型卡同样校验，
  维度不匹配直接 400 拒绝——通用命名的投影只靠名字分不出归属，维度才是硬凭据
- gguf 头解析对词表这类十几万条的字符串数组做了缓冲跳读（否则每次 state 都要
  多花一两秒）；外壳看门狗改用轻量 `/api/ping` 探活，`/api/state` 冷启动慢
  不会再被误判成「面板挂了」而反复重启
- Windows 外壳用 `Global\TLH.Shell` 命名 Mutex 做单实例（W4-25）；第二次启动
  只把已有主窗口恢复（若最小化）并前置，然后自行退出

### MTP 与 extra_args（按卡）

两样都是「这一个模型卡自己的启动参数」，写在卡段里（base 是 `[gpu]`）：

```ini
[qwen4]
mtp = true
mtp_model = C:\Temp\Qwen4-35B-A3B\mtp-Qwen4-35B-A3B-Q4_K_M.gguf
extra_args = --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU
```

- `mtp = true` 时启动器追加 `--spec-type draft-mtp --spec-draft-n-max <draft_n_max>`；
  默认 `draft_n_max = 2`（旧版固定值；填 3 即 llama.cpp 当前默认）；配了
  `mtp_model` 再加 `--spec-draft-model <path>`（Qwen4 的独立 MTP 文件）。草稿文件
  不存在就跳过 MTP 并在日志里提示，不让服务直接起不来
- W7-06 草稿参数按卡：`draft_threads` → `--threads-draft`（空 = 跟随 `--threads`）；
  `draft_threads_batch` → `--threads-batch-draft`（空 = 跟随草稿线程）；
  `draft_n_min` → `--spec-draft-n-min`（空 = 不传，llama.cpp 默认 0）；`draft_n_max`
  → `--spec-draft-n-max`（空 = 2）；只在 `mtp = true` 时发出，`extra_args` 仍最后追加并覆盖
- `extra_args` 原样拼在命令行末尾（在 `[extra] args` 之后），最后出现的参数生效
- 控制台「模型参数」卡里能直接改这些项，保存走 `/api/apply`，会重启该模型；
  `build_models` 同时下发 `mtp/mtp_ok/mtp_size` 与 `draft_threads` /
  `draft_threads_batch` / `draft_n_max` / `draft_n_min`；一键推荐在 `mtp = true` 且配了
  独立草稿文件时按 `mtp_size` 全额预留显存（`recommend_card` 的 `budget.mtp_mb` /
  `peak_mb`，底层 `need_mb(..., draft_mb=)`；默认 `--spec-draft-ngl auto` 跟主模型
  上卡，所以保守按全部上卡算；草稿文件存在但 MTP 未开启则不计）。调参参考的
  `peak_mb` 与实例显存粗估也按同一口径计入
- 新建卡弹窗把 `mtp-*.gguf` 标记成草稿文件、不进主模型下拉；后端也拒绝把它当主模型

### 工具调用的信任边界

工具执行**不经过模型**，全部在面板进程里：

- 权限：会话级 `off / read / write / full`，外面只夹「这张卡的上限」（卡段 `tools_level`，
  未写时回落 `[tools] level`）；本机全局上限 `[tools] ceiling` 已于 2026-12-15 删除
- 路径：`resolve()` 后必须落在 `[tools] workspace` 内
- 审批：**判定在后端**（[approval.py](../panel/core/approval.py)），前端只负责画弹窗：
  - `POST /api/tools/check` 按工具种类 + 权限级别 + 这张卡的信任策略算出「要不要问人」
  - 要问时 `POST /api/tools/confirm/request` 签一张**一次性票据**（绑定会话 + 工具 + 参数哈希 + 级别 + 模型卡 + 工作区），
    用户点允许后 `POST /api/tools/confirm/decide` 回填
  - 票据只由 agent 执行面在 `ctl.exec_tool()` 内部消费；HTTP **不再**暴露
    `/api/tools/exec`。参数、工作区、级别或模型卡被改过，票据一律失效；工作区按
    realpath+normcase 归一化后比对（末尾斜杠、大小写不误伤，真的换目录一定拒绝）
  - 「本会话始终允许」（`confirm/grant` 与 `confirm/revoke`）和「同类已问过」存在服务端
    `panel/data/approval-state.json`，不再混在客户端可整体覆盖的会话快照里
  - 全程写 `panel/data/approval.log`（asked / decided / consumed / refused / grant / revoke / reset-asked，JSONL + 轮转）
  - 权限/工具/信任签名变化提醒：`conv.toolsSig` 按会话持久化（含权限、工具名、信任/询问/限额）；
    变化时把当前工具列表拼进唯一的 system 消息，并重置本会话「同类已问过」；聊天页用
    提问消息的 `perm_changed` 展示字段画「工具权限已更新」小分隔（不发给模型）
- 联网：SSRF 校验（解析后逐个 IP 拦截；直连时**连接钉在已校验 IP 上**，Host/SNI 仍用原主机名，
  避免 DNS 重绑定窗口）+ 逐跳重定向校验 + 结果相关性打分；`use_system_proxy` 时地址由代理解析，
  只做前置校验（见 `panel/core/net.py` 顶部说明）
- shell 可选白名单（`[shell] allow_commands` / `allow_cwd`）：只限程序名 / 命令工作目录，
  不限制参数与命令里引用的路径，**不是沙箱**；`bash --noprofile --norc -c`（Linux，不加载用户 profile）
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
  （联网隔离后置），`todo` 也不走沙箱。
- 级别：L1 文件、L2 文件+网络、L3 再加权限/系统调用加固。请求高于本机可用级别时默认拦住，
  必须在控制台「权限与外观 → 沙箱」显式确认风险后才按实际级别运行；`ack` 签名绑定当前能力组合，
  能力或请求级别变化自动失效。无原生能力时只有显式确认后才按原路径回落；沙箱启动/执行失败绝不静默回落。
- 审计：`panel/data/sandbox.log`（JSONL + 4MB 轮转）记录级别变更、风险确认、拦截、无隔离回落、
  沙箱运行和错误；写入失败由统一审计告警出口暴露，不静默。现有 shell / 审批审计不变。

### 前端不做消息持久化

会话消息由服务端 `agent.sessions` 写入。页面保存时发 `uiOnly: true` 的整包快照（settings /
工作区 / 草稿 / 队列 / perm / 标题），服务端按会话 id 把磁盘上的 `messages`、`summary`、
`summaryUpTo` 补回去，**客户端提交的消息会被忽略**。写盘仍分两层（v0.2.5 起）：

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
- 控制台同样有一套：`panel/assets/ui/theme-boot.js`（读 `llama-console-palette`）+
  `theme.js` 写回缓存；`ui.css` 的 `:root` 兜底色也改成了新用户默认白/蓝
- `chat.css` 的 `:root` 兜底色改成「新用户默认」白/蓝（不是旧的深色主题），缓存不可用时也不黑
- 外壳把上次主题存 `%LOCALAPPDATA%\tlh\theme.txt`（bg,fg,accent），
  主窗口和浮出的控制台窗口都用它铺 `BackColor` / `WebView2.DefaultBackgroundColor`，
  收到新主题时同时更新，重启/浮出都不会先闪一下默认深色

### 多模型常驻时的全局外观

`[pool] enabled` 打开（多模型同时常驻）时，聊天页的**全局主题色/强调色强制使用
设置里的默认值**，模型卡只保留自己的聊天背景图——否则界面会跟着「当前模型」变色，
和「全局外观」的语义冲突。判断来自 `/api/state` 的 `pool.enabled`（聊天页每 20 秒 /
窗口聚焦时刷新），逻辑在 `skins.js` 的 `tick()`。

### 任务队列（提前布置）

AI 还在回答时，用户继续输入并点发送（或 Ctrl+Enter）不会开新请求，而是把这条消息**排进队列**；
本轮正常结束后自动按顺序发出下一条，直到队列空。

- 队列存在会话里（`conv.queue`，`panelsess` 的 `_META_KEYS` 会一并持久化），刷新/切会话不丢
- 忙碌时发送按钮文字变成「排队」，输入框始终可编辑；附件暂不支持排队（会提示）
- 点「停止」只中止当前这一轮，并把队列**暂停**（不自动发下一条）；点队列栏的 ▶ 继续
- 队列是纯前端的：不新增接口，后端只当普通会话字段存
- 注意：被停止的那一轮，用户消息留在上下文里、半截回答不会落库（见下），
  模型可能看到两条连续 user 消息；重要回答建议重发或重新生成而不是直接停

### 中断、删除与提问底栏

- 用户点「停止」（或模型半路断开）时，已经生成的内容不再丢弃：落一条
  `role: "assistant", interrupted: true` 的消息，`content`/`reasoning` 是半截内容，
  `meta` 照样带用量；气泡里显示「（用户中断了这一轮）」/「（生成中断，回答不完整）」
- 回传给模型时（`toApiMessage`）会在这条消息后面补“这一轮被中断、回答没写完”，
  模型不会再面对“两条连续 user 消息”而答错目标
- 对应的用户消息会被标 `interrupted: true`；它的底栏在「发出时间 + 复制」之外多一个
  「删除这条提问」——只有被中断的那一轮才有，平时不显示
- 删除会把「提问 + 半截回答 + 思考 + 中间的工具结果」作为连续一段一起删掉；
  找不到占位时只删提问，避免误删后面的正常轮次
- 用户消息的 `at` 是**实际发出去/被模型收到**的时间；排队任务在出队发送时才记录，
  所以显示的是真正开始执行的时间而不是排队时间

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
- `connect-src` 放行整个回环网段：聊天页是**浏览器直连 llama-server** 拉 `/v1/models` 和流式对话，
  端口可配、常驻实例还会用 8081+，写死端口会坏；外网来源仍然一律不放。
- `style-src` 必须留 `'unsafe-inline'`：`chat.html` 4 处 + `ui.html` 27 处内联样式，登录页还有一段 `<style>`；
  要收紧得先把它们改成 class，暂时不做。
- 守卫：`tests/test_security_headers.py` 禁止内联脚本/事件处理器出现，并校验策略本身；
  `tests/test_api_smoke.py` / `tests/test_auth.py` 校验 `/`、`/chat`、401 登录页都真的带上了头。
  登录页是动态生成的，同样不能有内联脚本或 `on*` 处理器（用普通 GET 表单提交 `/?token=` 再种 cookie），
  由 `tests/test_security_headers.py` 的 `LoginPageCspTest` 覆盖——静态页扫描漏掉它正是这次的教训。

### 无窗口启动

任务计划程序启动控制台程序时会先分配一个控制台窗口（即使 `-WindowStyle Hidden` 也会闪一下）。
解决办法是让**任务动作本身**是 GUI 子系统程序：`windowless-runner.exe`（PE subsystem = 2）
以 `CREATE_NO_WINDOW` 拉起 `powershell.exe`，全程不创建控制台。

## 控制面（C 方案：在服务端）

会话的控制面（prompt 组装、上下文裁剪、摘要、工具循环、流式解析、会话写入）在
**面板**里，浏览器只负责渲染事件与 UI 状态。设计依据见仓库外的 `C-控制面迁移设计.md`，
验收与已知差异见 `docs/agent-mode-verification.md`。

### 模块与依赖方向

```
panel/api/agent.py  POST /api/agent/run | /stream | /upload | /summarize | /delete
      │                GET  /api/agent/attachment?id=...
      │                （薄适配：不收 level/workspace，权威由 view 推导）
      ▼
panel/agent/loop.py  run_turn()：多轮工具、步数、中断、强制收尾轮
      ├─ events.py      协议 v1：7 种事件 + tool.approval，顺序/终止校验
      ├─ prompt.py      纯函数：system 组装、历史→消息、权限提醒、附件围栏
      ├─ transport.py   上游 SSE 解析 + 流式 HTTP + 非流式 complete()
      ├─ executor.py    包 ctl.exec_tool + 审批两阶段 + 输出预算裁剪
      ├─ sessions.py    会话写入（CAS 重试、串行化、摘要落地）
      ├─ summarize.py   上下文估算 + 摘要决策/文本构造
      ├─ view.py        从会话与配置推导 perm/workspace/role（不信请求体）
      └─ runtime.py     CLI 与 API 共用的装配层
panel/cli.py        无头入口：python -m panel.cli --prompt "..."
```

依赖只允许自上而下：`api/cli → loop → {prompt, transport, executor, sessions, events}`；
`prompt`/`events` 是纯函数，不 import 面板其它模块；`loop` 不 import `api`。

### 浏览器侧

- `web/assets/chat/agent-client.js`：把 `/api/agent/stream` 的帧解成事件；
- `web/assets/chat/agent-render.js`：事件 → 气泡/工具卡片，审批弹窗、图片上传、重新生成；
- `web/assets/chat/tools.js` 的 `send()`：只把一轮交给 `agentSend`，不再有第二条控制面；
- `summarize.js`：手动摘要按钮只调 `/api/agent/summarize`，压缩与落库在服务端。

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

## 进程与计划任务

| 计划任务 | 作用 |
|---|---|
| `tlh-keepalive` | 每 3 分钟 `start-llama.ps1 -EnsureRunning`，服务挂了自动拉起 |
| `tlh`（可选） | 让对话程序脱离调用者进程树启动，避免被连带杀掉 |

## 看门狗与自愈

- 外壳每 15 秒 ping 一次 `/api/state`，连续 2 次失败就重新拉起面板
- 面板在索引元数据变化时留一份快照到 `panel/data/backups/`，最多保留 20 份
- 保活任务检测到 `llama-server` 不在就重启
