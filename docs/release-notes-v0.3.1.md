# TL Harness v0.3.1 发布说明

v0.3.1 是 TL Harness 的一次功能、界面与安全集中更新：工具集扩充到 34 个能力工具并新增上下文归档、回读与可回滚摘要；L1 改为自动口令 + 自动登录，沙箱默认等级改为 L2；控制台重做为两栏工作台，聊天页补齐拖拽、选区、草稿、续传与队列等细节；同时修复了 2026-12-23 全量审计与 2026-12-24 外部审计（P0/P1/P2/P3）发现的问题。

> **版本口径说明：** 本文记录 v0.3.1 发布时的工具集 v0.5（34 个能力工具）。工具集版本独立于 TLH 发布版本；当前工具集为 v0.6（54 个能力工具 + `recall_context`），以 README 与 `docs/TOOLS.md` 为准。

**Release tag：** `v0.3.1`（main；Linux 分支源码对应 `v0.3.1-linux` tag）。

**工具集版本：** v0.5 — 34 个能力工具 + 1 个上下文维护 meta 工具（`recall_context`）。

本次 Release 仍只发布 Windows 与 Linux 两个源码包，不提供预编译外壳包。模型权重不随仓库或发行包提供，请自备 GGUF。v0.3.0 的完整变更见仓库内的 `docs/release-notes-v0.3.0.md`（历史说明，保留原样）。

## 主要变化

### 工具集（v0.5）

- **工具目录改版与能力档位**：工具名统一为 `list_dir` / `read_file` / `write_file` / `edit_file` / `delete_file` / `todo_write` / `run_command` 等；新增 `system_info`、`get_time`、`run_python`、`move_file`、`view_image`、`ask_user`、`http_request` 与后台任务 `run_in_background` / `read_output`。
  - 新增 `tier1` / `tier2` / `tier3` / `custom` 能力档位与四层控制（工具等级 → 卡片权限上限 → 会话权限 → 信任等级/询问策略/每工具每轮限额）；档位是模型适配，不是授权。
  - 询问策略 `always` / `kind` / `risk` / `never` 在保守、标准、宽松、自定义任意档位都可单独调整，不再只在自定义档生效；新建模型卡弹窗同样可选。
  - `ask_user` 以聊天内嵌卡片向操作者提问（仅档 3、仅交互式聊天）；`http_request` 只允许公网地址（SSRF 校验、连接钉 IP、60 秒总时限、需审批、不自动重定向/重试）；`view_image` 只在当前实例具备视觉能力且支持工具调用时下发。
  - 后台任务：`run_in_background` 返回 `job_id`，`read_output` 按游标读取增量输出（支持 `wait_ms`），新增 `stop_background`（终止整棵进程树、幂等）与 `list_jobs`（本会话任务列表）；任务跨回合与页面刷新存活，随面板进程结束而失效。
- **新增 11 个能力工具（能力工具 23 → 34）**：`download_file`、`list_checkpoints`、`undo`、`search_codebase`、`run_tests`、`diff_view`、`env_info`、`watch`、`template`、`notify`、`schedule`。
  - 档位同步为 11 / 21 / 34：档 1 增加 `list_checkpoints`、`undo`；档 2 增加 `download_file`、`search_codebase`、`run_tests`、`diff_view`、`env_info`；档 3 含全部 34 个能力工具。
  - `download_file`：只做公网 http/https GET，SSRF 逐跳校验并钉住已校验 IP；流式写 `.part` 后原子替换，返回路径、字节数与 SHA-256。单次默认 50MB（`max_size_mb`），控制台「harness 功能（全局）→ 下载大小上限（全局）」可改硬上限（`[tools] download_max_mb`，默认 512MB，范围 1–4096）。目标已存在默认拒绝，`overwrite=true` 才覆盖；覆盖前自动留快照。
  - 快照与撤销：`write_file`、`edit_file`、`apply_patch`、`delete_file`、`move_file`、`download_file`（覆盖已有目标时）执行前自动快照；`list_checkpoints` 只读列出，`undo` 只还原快照里原本已存在的文件，不删除快照后新建的文件。每会话最多 20 份、保留 14 天，单文件 ≤16MB、整个目录 ≤128MB。
  - 开发辅助：`search_codebase` 按空白拆词并要求同一行全部命中（`regex=true` 时整条按正则），支持上下文、分组与相关度排序；`diff_view` 在内存预演补丁或比较两个文件；`env_info` 只探测固定工具链版本；`run_tests` 自动识别 pytest/unittest/npm/cargo/go 或使用显式命令，在沙箱内运行并返回结构化 pass/fail（pytest 缺失时给出提示）；`watch` 只在调用期间最多等待 30 秒，不回看调用前的改动。
  - `template` 内置 `python-cli` / `python-lib` / `static-web` 三个本地模板，目标非空即拒绝、绝不覆盖；`notify` 写入应用内 toast 队列并 best-effort 发送系统通知（限频）；`schedule` 管理定时固定命令：`add` 每次强制确认，登记后只按原样命令无人值守执行（`interval_sec` 30–86400，每会话最多 10 个、全局 20 个），`add` 时与每次执行前都复核 `[shell] allow_commands` / `allow_cwd`，拒绝时写 `schedule-refused` 审计。
- **上下文维护 meta 工具 `recall_context`**：单独计类，不计入 34 个能力工具、不占能力档位、不受卡上 `tools_allowed` 限制；会话权限 ≥ `read` 即随会话可用。详见下节。

### 上下文归档、回读与可回滚摘要

- **大工具结果归档**：`[chat] context_archive` 默认 `true`。长度 ≥4000 字符的工具输出在裁剪前把完整原文原子写入 `panel/data/context/<会话>/<ref>.json`（`ref = ctx_<16hex>`），历史里只保留「ref + `recall_context` 提示 + 头 1200 / 尾 800 预览 + 不可信数据标记」。归档失败、开关关闭或短输出时保持原有裁剪行为。
- **`recall_context`**：`ref` 必填且只认本会话归档；`offset` 默认 0，`limit` 默认 4000、最大 8000；返回分页正文、`next_offset`、`eof`、总字符/总行/实际存字符与 `sha256`。单条最多存 2,000,000 字符，超出时回读会提示已截断。只读、不走审批/审计/沙箱、不占本轮工具预算；每轮默认限额 12 次（三套信任预设与旧卡缺项均按 12 补，可在控制台调整），超限直接失败而不弹审批。归档正文只当不可信数据处理，不是指令。
- **保留与清理**：每会话 100 条 / 32 MiB，全局 256 MiB，超过 14 天按 `last_used` 淘汰；`panel/data/context.log` 记录 `archive` / `recall` / `cleanup` / `compact` / `rollback` 结构化事件，不记正文或凭据。
- **摘要升级**：摘要输入新增工具输出短预览（每条 ≤600 字、总 ≤6000 字，带工具名与归档 ref，标注不可信数据），输出改为结构化槽位（目标与约束 / 已完成 / 未完成或待办 / 关键文件与修改 / 关键数字与引用 / 失败与报错及原因）；语言跟随请求或会话设置，目标长度随上下文窗口动态（约 300–1500 字，未知时默认 900）；保留 `prev_summary`，失败时保留旧摘要。
- **摘要元数据与回滚**：新增 `summaryMeta`（时间、区间、模型、语言、原因、字数、估算前后用量等）与 `summaryHistory`（最多 8 条旧摘要），均为服务端权威字段；`POST /api/agent/summary/rollback` 只恢复摘要与裁剪点，不删改聊天消息，下一轮生效。旧会话没有这些字段时仍可读、可继续摘要。
- **聊天页「上下文」面板**：输入区「上下文」按钮或占用环明细里的「摘要与归档…」打开；展示概览、当前摘要、摘要历史与「回滚到此条」、归档列表与分页原文阅读（每页 6000 字符），支持 Esc 逐层返回、Tab 焦点圈、加载/错误/空态、中英文与移动布局。

### 安全与认证

- **默认沙箱等级改为 L2**：未配置 `[sandbox]` 段、缺 `level`、留空或未知值都按 L2 处理；只有显式写 `off`（及等价关闭值）才走原执行路径；平台能力不足时走既有降级/待确认流程。旧配置升级后没有该段也会默认 L2。Linux 的 seccomp 表仅覆盖 x86_64，aarch64/arm64 下 L2/L3 不可用（状态提示会说明），L1 仅剩 Landlock 文件隔离。
- **L1 自动口令与自动登录**：请求级别为 L1，或 L2/L3 确认降级后实际为 L1，且 `[panel] token` 为空时，面板自动生成 `secrets.token_urlsafe(32)` 写回配置（已有显式 token 保留、不覆盖；写不进去时不静默降级）。浏览器由 `--open` / 桌面入口 / `tlh.exe` 打开时走一次性地址 `/?token=…&next=…`，校验后种 7 天 HttpOnly cookie 并 303 跳转，地址栏不再留 token；控制台切到 L1 或确认降级的响应也会自动登录当前浏览器。沙箱内读不到 token，L1 下 shell 调面板 API 得 401、不能访问控制面；L1 仍不隔离网络，需要网络隔离请用 L2/L3。
- **访问令牌入口收紧**：`?token=` 只接受登录入口（GET `/` 或 `/index.html`）；`/api/*`、`/chat`、静态资源与 POST 只认 `X-Panel-Token` / `Authorization: Bearer` / cookie。无 token 的本机模式不变。
- **2026-12-24 外部审计修复（P0/P1/P2/P3）**：
  - P0：`Tuner.cancel()` 在无任务时因非可重入锁自死锁；改为 `RLock` 并把快照移出锁，空闲取消立即返回。
  - P1：`download_file.dest_path`、`template.dest` 纳入越界路径审批键；`full` 档越出工作区同样每次确认并先落 fail-closed 审计。
  - P2：`schedule` 接入 `[shell] allow_commands` / `allow_cwd`（`add` 准入 + 执行前复核，拒绝写 `schedule-refused`）；`download_file` 用 `overwrite=true` 覆盖已有目标前先建快照，可用 `undo` 还原；`?token=` 仅允许登录入口。
  - P3：修正后台任务与 Linux 沙箱在 `wait` 之后再 `killpg` 的进程组竞态（改用 `waitid(WNOWAIT)` 确认退出且不回收，再 `killpg`，最后 `wait` 回收，避免 PID 复用误杀）；`/api/reveal` 先做边界校验再判断 `is_file`；附件读取失败返回 404 而非 500；C# 外壳控制台加载状态收敛、单实例 `AbandonedMutexException` 后正确释放、C# / Linux shell / panel 的 token 行内注释解析对齐；清理重复常量与无效赋值等。
- **2026-12-23 全量审计与加固（摘要）**：
  - `web_fetch` 浏览器渲染改为经本地校验代理（逐请求 SSRF 校验、钉已校验 IP、`--proxy-bypass-list=<-loopback>`）；`run_python` 并入 exec 类审计与白名单；`grep` 正则匹配放入子进程并设 5 秒硬超时，防止灾难性回溯；`http_request` 与 `web_fetch` 直连加 60 秒总时限。
  - 请求守卫要求 `Host` 且拒绝 `Sec-Fetch-Site: cross-site`；权限收窄时撤销本会话自动批准 grants；后台日志目录防符号链接/junction，`O_NOFOLLOW` 打开并核对身份；沙箱 profile 账本并发清理更保守；`config` / `modellook` 原子替换带重试，损坏的会话消息文件先备份 `.corrupt-*` 再拒绝覆盖。
  - 会话权威收口：`uiOnly` 保存不再采用客户端的 `perm`/工作区字段，新增受校验的 `POST /api/session/perm` 与 `POST /api/workspaces`；`SessionView` 独立工作区白名单；`exec_tool` 的显式 `workspace` 必须落在已配置工作区根内。
  - 平台细节：Linux Landlock 路径规则改为 16 字节显式对齐布局；`move_file` 源/落点越界纳入每次确认；PowerShell `Quote-Arg` 按 `CommandLineToArgvW` 处理连续反斜杠；C# 外链增加协议白名单，8090 被非 TLH 程序占用时不再导航外站；`SHA1` 指纹标注 `usedforsecurity=False`。
  - 测试与静态守卫同步扩充（新增多个审计回归文件），生产源码/前端/测试保持 ≤600 行模块约定，ruff 阻断集补充 `B` 规则。
- **从 v0.3.0 升级提示**：旧配置即使没有 `[sandbox]` 段也会默认 L2；显式 `off` 才关闭。启用 L1 时面板会自动启用并写回 `[panel] token`，桌面入口自动登录；手动在无 cookie 的新浏览器打开裸地址时才会看到登录页。旧会话、旧摘要与归档数据保持可读。

### 控制台与外观

- **控制台两栏工作台**：左栏为模型卡、运行状态、信任与权限、个性化设置，右栏为应用栏、参数、文件、harness 功能（全局），诊断信息全宽放最后；最大宽度 1480px，1120px 以下单列，粘性应用栏、参数两列网格、高级项折叠、文件行分组与更轻的卡片阴影。
- **模型卡与说明整理**：模型卡名称只显示一次，复制/改名入口回到卡片顶部并支持就地改名；说明文字收成可点击固定的问号圈提示（悬停、Enter/Space 打开，Esc/点击外部关闭）；harness 分组默认折叠并显示联网/摘要/回合上限/沙箱摘要；`think_max_tok` 改为自动保存；切换有未应用改动的模型卡前确认。
- **全局设置与信任**：新增「总回合上限（全局）」（`[tools] max_rounds`，默认 50、1–999）、「下载大小上限（全局）」（`[tools] download_max_mb`）；「询问」策略在任何信任档位都可单独调整；每工具限额列表覆盖 34 个能力工具与 `recall_context`，`recall_context` 三套预设均为 12；「从不询问」仍会确认越界路径与超限调用。
- **聊天设置四栏模块**：个性化 / 文件选取 / 显示设置 / harness 设置四张模块卡（宽屏四列、≤1180 两列、≤680 单列）；新增全局默认聊天背景（模型卡背景 > 全局默认背景 > 主题渐变）；三个拨动开关（代码块缩进、背景图文字淡轮廓、流式传输）；「恢复默认」同时清空全局背景。
- **外观与主题**：
  - 默认外观为白色主题 + 蓝色强调色；新会话空态显示默认彭罗斯三角标记与欢迎文案，背景图在空会话中模糊成磨砂并叠淡主题色薄纱，首条消息后平滑恢复清晰，标记 24 秒/圈慢转（`prefers-reduced-motion` 下停止）。
  - 自定义背景按图片平均亮度自动切深浅字色，文字可加淡轮廓（设置开关「背景图文字加淡轮廓」默认关闭）；有内容的对话区四边按主题色羽化；消息气泡改为高透明 accent 渐变。
  - 首屏等待会话/模型外观后再套皮肤，避免先闪默认主题；流式正文按增量淡入而不重放旧节点；Markdown 表格列间竖线、外框与表头线统一强调色，普通链接/嵌套引用列表/任务复选框渲染修正。
  - 宽屏下参数开关与标签不再被裁切；设置弹窗宽屏四栏、窄屏自适应；移动端抽屉/灯箱/对话框焦点与 aria 完善。
- **输入区整理**：思考等级胶囊从控制台迁到聊天页输入区（按模型能力列档位，保存后下一条消息生效、无需重启）；单轮上限改为可点击胶囊 + 小弹层编辑（16–32768，保存后下一条消息生效，一键推荐不再覆盖）；权限与图片导入位置调整；输入区除真实草稿外不可选中；欢迎标题为「你好，这里是 TL Harness」。

### 对话、输入与渲染

- **选区与复制**：修复约 2–4 秒后选区被 `refreshBusyUI` 抢焦点清除的问题（有非折叠选区时不再 focus 输入框）；含 Markdown 标记的流式原文与等待状态/进度条在选区未收起时保留原 DOM，待选区收起后再定稿；整线程重绘走选区快照/恢复。
- **拖放**：选中文字拖入输入框在光标处插入，拖到页面其它位置追加到草稿末尾；从资源管理器拖入图片/文本文件或从网页拖入图片成为附件，抓不到的图片地址退化为文字插入。
- **草稿与队列**：修复已发送草稿在刷新后回填、带引号代码围栏与裸链接渲染问题；回答进行中继续发送会进入会话级队列（持久化、刷新不丢），停止当前轮时暂停队列，可手动继续；后台回合在别的会话结束时把该会话队列标记为已暂停。
- **刷新续传**：服务端后台回合登记（最多 8 个活跃，同会话互斥），`/api/agent/runs` 列出活跃回合，`/api/agent/attach` 按 `since` 重放并续订；硬刷新/关页/网络断开只是退订，回答继续，新页面自动接回；原生外壳「刷新」走软刷新（保留设置弹窗与未保存内容、不切断流）。
- **等待状态与 Prefill 进度**：发送后依次显示「正在准备请求…」「正在处理上下文（Prefill）…」「正在调用工具：名称…」「正在继续生成回答…」等阶段提示；Prefill 提示后附内联进度条与百分比（由上游 `prompt_progress` 经 `prompt.progress` 事件驱动，无进度数据时不伪造）。
- **中断与删除**：点「停止」或上游异常时保留已生成内容为 `interrupted` 半截回答并显示「（操作者中断了这一轮）」/「（生成中断，回答不完整）」；相关提问标 `interrupted`，并提供「删除这条提问」/「删除本轮」；删除按提问下标整轮清理，不越过下一条提问。
- **输入与写入细节**：`write_file` 的 `append=true` 在原文件末尾没有换行符时（含中文/emoji 结尾）先补一个换行再追加，并返回行数与字节数；语言下拉始终以「简体中文」/「English」自称；`ask_user` 卡片与普通回答气泡表面统一，实色控件在自定义背景下保持可读。
- **宽度拖柄与轮次条**：宽屏回答列左右提供拖拽调宽（640px … 列宽−176px，记住在本机 `localStorage`，方向键可微调）；左侧出现按轮次定位的刻度条，支持悬停预览与点击跳转；只改页面布局，不改服务端配置或上下文。

### 模型与调参

- **一键推荐**：解析逐层 `head_count_kv` 数组并按 SWA 窗口计算 KV（修正 Gemma4 等模型估算）；仅 CPU 专家 MoE 推荐 `ubatch` 并计入预算；自动精调对 dense 模型跳过 `ubatch` 搜索；测速记录保存 KV/ngl/flash_attn/ubatch/threads，KV 不一致的旧记录不参与速度推荐并标注。
- **对称 KV 预设**：自动 KV 不再产生 q8_0/q4_0 混合中档；带宽/质量档位使用对称预设，中间档在 q8_0/q8_0 放不下而 q4_0/q4_0 放得下时先回退 q4_0/q4_0；显式 KV 选择不变。
- **Engram 外置表**：允许外置 Engram 表替换模型内置表（不再因主模型含内置表而拒绝；外置生效时路径/大小/量化取外置文件，并从模型权重中扣除旧内置张量）；控制台显示「外置表替代内置表」。
- **其他**：预算估算、`layers` 回退统一 32、`/api/pool*` 忙守卫等一并修正；`run_command` 优先使用已安装的 PowerShell 7（支持 `&&`），沙箱 worker 补充 PowerShell 目录 ACL 授权。

## 下载资产

| 资产 | 适用 | 说明 |
|---|---|---|
| `TLH-v0.3.1-win.zip` | Windows 10/11 x64 | Windows 源码包：运行 `setup.ps1` 准备依赖并编译外壳；需要 Python 3.10+、WebView2 Runtime 和 llama.cpp |
| `TLH-v0.3.1-linux.zip` | Linux（`linux` 分支） | 安装源码包，依赖系统 Python 与 systemd |

模型权重不随仓库或发行包提供，请自备 GGUF。

## 安装

- Windows / Linux 的详细步骤、依赖、国内镜像与保活说明见 [INSTALL.md](INSTALL.md)。
- 配置项见 [CONFIG.md](CONFIG.md)，工具与权限见 [TOOLS.md](TOOLS.md)，功能详解见 [USAGE.md](USAGE.md)。
- Windows 源码包解压后运行 `setup.ps1`：它会检查环境、准备 WebView2 托管库与 llama.cpp 后端，并编译 `tlh.exe` 外壳；Linux 包解压后按 `INSTALL.md` 运行 `setup-linux.sh`。
