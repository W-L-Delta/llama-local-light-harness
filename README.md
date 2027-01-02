# TL Harness

[简体中文](README.md) | [English](README.en.md)

**TLH**（全名 `llama-local-light-harness`）是一个轻量、开箱即用、可以深度调参的本地 llama.cpp 客户端：把模型、对话和调参放进同一个本地应用里。

- **Windows**：原生窗口（WinForms + WebView2）
- **Linux**：默认浏览器入口，使用 [`linux` 分支](https://github.com/W-L-Delta/llama-local-light-harness/tree/linux)；仓库另带可选的 GTK 外壳

全部在本机运行，不需要账号，也没有云端服务。

**当前版本：v0.3.1**（工具集 v0.5，54 个能力工具 + `recall_context`）

## 界面预览

### 对话

![简体中文 · 对话界面](docs/screenshots/zh/chat.png)

### 控制台

![简体中文 · 控制台](docs/screenshots/zh/console.png)

### 上下文与摘要

![简体中文 · 上下文面板](docs/screenshots/zh/context.png)

### 设置

![简体中文 · 设置](docs/screenshots/zh/settings.png)

### 欢迎页（黑色主题 · 红色强调）

![简体中文 · 黑色主题与红色强调的欢迎页](docs/screenshots/zh/welcome.png)

> 截图使用干净的演示数据与默认外观（欢迎页演示黑色主题 + 红色强调）；界面支持简体中文与 English（英文截图见 [README.en.md](README.en.md)）。

## 为什么用 TLH

### 生态位对比

本地模型客户端大致有几类：以 LM Studio 等为代表的一体化平台、llama.cpp 自带的前端，以及各类通用聊天客户端。TLH 的定位是它们之间的一类**轻量级 llama.cpp 调参工作台**：

- **相比 LM Studio 等一体化平台**：不捆绑模型和大体积运行时，安装更轻，也更接近 llama.cpp 本身，适合希望自己掌控后端和参数的人。
- **相比 llama.cpp 原生前端**：不只是模型测试页面，还提供完整的会话与工作区、流式渲染、模型管理、工具调用和审批体验。
- **相比多数通用本地客户端**：可以直接选择和切换 llama.cpp 版本，按模型卡调整启动参数、KV 量化、上下文、并发、MoE 等；不熟悉参数时还有「一键推荐」和实测自动精调。

### 日常体验

- **开箱即用**：一条命令检查环境、下载 llama.cpp、生成配置；也可以手动准备 llama.cpp 和 GGUF。
- **不只是聊天**：流式回复与思考过程、Markdown / 代码高亮 / KaTeX、图片和文本附件、大工具结果归档回读、可回滚的长对话摘要、工作区和会话管理。
- **每张模型卡一套参数**：GPU 层数、上下文、KV 量化、并发、采样、视觉、工具权限都可以单独调；支持一键推荐、实测自动精调和对话测速。
- **真的能干活**：内置文件、shell、联网工具；有审批、每工具限额、信任等级、审计和平台沙箱。
- **本地优先**：面板和 llama-server 默认只监听 `127.0.0.1`；会话、配置和模型都在本机。

## 快速开始

### Windows 10/11（x64）

准备：Python 3.10+、WebView2 Runtime（Windows 10/11 通常已自带）、一个 GGUF 模型。

从 [Releases](https://github.com/W-L-Delta/llama-local-light-harness/releases) 下载 `TLH-v0.3.1-win.zip`（Windows 源码包），解压后在目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
powershell -ExecutionPolicy Bypass -File scripts\start-llama.ps1
.\chat-app\tlh.exe
```

`setup.ps1` 会检查环境、下载对应的 llama.cpp 后端、准备外壳并生成配置。把模型文件放到 `models/`，或者在安装时用 `-Model` 指定。

### Linux（`linux` 分支）

准备：x86_64 Linux、Python 3.10+、浏览器，推荐有 systemd `--user` 会话。

从 [v0.3.1 Release](https://github.com/W-L-Delta/llama-local-light-harness/releases/tag/v0.3.1) 下载 `TLH-v0.3.1-linux.zip`，或直接 clone：

```bash
git clone -b linux --depth 1 https://github.com/W-L-Delta/llama-local-light-harness.git ~/llama-local-light-harness
bash ~/llama-local-light-harness/scripts/setup-linux.sh

systemctl --user start tlh-server
~/llama-local-light-harness/scripts/open-panel.sh
```

Linux 默认没有 WinForms 外壳：`open-panel.sh` 会打开浏览器界面。仓库里还带有一个可选的 GTK 外壳（需要自己装 GTK3 / WebKit2 依赖，安装脚本不处理）。

> **模型权重自备**：模型权重不随仓库或发行包提供，请自备 GGUF。常见下载站点：
> - [Hugging Face（GGUF 模型）](https://huggingface.co/models?library=gguf)
> - [ModelScope 魔搭社区](https://modelscope.cn/models)
> - [hf-mirror（Hugging Face 国内镜像）](https://hf-mirror.com/)
>
> 在站内搜索模型名 + GGUF，按显存选择量化版本（如 `Q4_K_M`）；下载后放到 `models/`（Linux 这样即可；Windows 安装时也可用 `-Model <gguf>` 指定并写入配置）。
>
> Windows 源码包由 `setup.ps1` 检查环境并编译外壳，仍需 Python 3.10+、WebView2 Runtime 和 llama.cpp；Linux 包仍依赖系统 Python 和 systemd。
> 后端选择、国内镜像、手动安装、升级与卸载等完整说明见 [docs/INSTALL.md](docs/INSTALL.md)。

## 功能速览

### 对话

- 流式回复，可折叠的思考过程
- Markdown、代码高亮与复制、KaTeX 公式
- 图片输入、文本/代码附件
- 上下文占用环与「上下文」面板：查看当前摘要、摘要历史并回滚、分页查看已归档的工具原文
- 长对话自动摘要（工具输出短预览与 `ref`、结构化槽位、输出语言跟随界面）；大工具结果归档后可用 `recall_context` 回读，摘要可回滚
- 按工作区管理会话；模型与会话绑定
- 每条回答可复制 / 重新生成 / 删除本轮，并显示 token 数、tok/s 和完成时间
- 支持同模型多会话并发（受该模型的并发槽数限制）
- 输入区可改当前模型卡的单轮上限（`max_tokens`，16–32768，保存后下一条消息生效）

### 控制台与调参

- 按模型卡管理启动参数、采样、KV 量化、上下文、并发、视觉投影和模型提示词
- **一键推荐**：根据显卡、GGUF 信息、用途和上下文/并发需求生成参数，可预览、可修改，只写当前卡
- **自动精调**：用真实探测和实测速度寻找更合适的参数
- 对话测速、运行日志、配置备份与回滚
- 可选的**多模型常驻**：多个模型各自使用一个端口，切换模型不用等待重启
- **草稿头（MTP / DSpark）**：一套开关 / 类型 / 共享草稿头文件（`mtp`、`mtp_model` 为兼容旧键名，`draft_type=mtp|dspark`）——MTP 可留空用内置 MTP 头或选独立文件；DSpark 必须选 `.gguf` 草稿头（建议 bf16），`--spec-type draft-mtp` / `draft-dspark`；`draft_n_max` 默认 MTP 2、DSpark 按 GGUF `dflash.block_size`（读不到 7；Qwen3 7、DeepSeek 可能 5）；文件名含 `dspark` 的 GGUF 扫描为草稿头、不进主模型下拉
- 支持 MoE 专家放置、草稿头（MTP / DSpark）、Engram 外置表等进阶选项
- **LoRA 适配器**：在控制台全局区多选上传 `.gguf`，每张模型卡勾选启用并设置缩放（`lora_enabled` / `lora_scales`）；启动时按构建能力用 `--lora-scaled` / `--lora` 加载，缩放改动在下一轮对话开始前同步到运行实例（需 llama.cpp build ≥ b12410），旧版或同步失败会明确提示；LoRA 文件大小计入一键推荐与自动精调的保守显存预算，启用集合或文件变化会使旧结果过期
- **技能（Skills）**：全局管理 3 个内置只读技能与自行上传的 `.md`，每张模型卡按需勾选 `skills_enabled`；从下一条消息起作为独立的附加指令段注入唯一 system（frontmatter 只用于展示，不注入），不改变工具、权限、信任或审批

### 工具、权限与安全

- 54 个能力工具：`list_dir` / `read_file` / `write_file` / `copy_file` / `edit_file` / `move_file` / `delete_file` / `run_command` / `run_python` / `run_in_background` / `read_output` / `stop_background` / `list_jobs` / `view_image`（需实际视觉能力）/ `web_search` / `web_fetch` / `http_request` / `http_local` / `system_info` / `get_time` / `todo_write` / `ask_user` / `download_file` / `list_checkpoints` / `undo` / `search_text` / `archive` / `run_tests` / `diff_view` / `env_info` / `watch` / `template` / `notify` / `schedule` / `screenshot` / `capture_window` / `capture_desktop` / `clipboard` / `git_inspect` / `git_commit` / `git_branch` / `git_clone` / `read_document` / `create_docx` / `create_xlsx` / `create_pptx` / `edit_docx` / `edit_xlsx` / `edit_pptx` / `export_pdf` / `pdf_pages` / `diff_document` 等
- 另加 1 个上下文维护 meta 工具 `recall_context`：回读本会话已归档的大工具结果；不计入能力档位/卡工具清单，默认每轮 12 次
- Office / PDF（DOCX/XLSX/PPTX/PDF）：读取、生成、编辑（占位符/表格/单元格/行列/幻灯片）、文档差异与 PDF 导出/页面操作；不支持图表写入与扫描 PDF OCR，旧版 `.doc`/`.xls`/`.ppt` 需先另存为新格式；依赖浏览器的 PDF 导出在 Edge/Chromium 不可用时，Markdown/HTML 降级为纯文本 PDF
- **动态工具来源**：控制台「我的工具」管理自定义工具（`tool.json` v1 + `tool.py`，`custom_` 前缀、权限固定 `full`、经 `run_python` 沙箱执行；`writes` 声明的路径支持执行前快照/产物报告；已支持 `sandbox_profile`（默认 readonly，有 writes/snapshot 时默认 workspace）、`memory_mb` 配额与跨进程存储锁，Windows 用只读 AppContainer+Job 内存上限、Linux 用 Landlock/seccomp+RLIMIT_AS 每进程限制，仍无 CPU/磁盘配额且不能视为只读安全）；MCP server 管理支持本地 stdio、远端 http（JSON 或 SSE 响应）与旧版 HTTP+SSE（`sse`）传输，工具需显式发现并勾选；`idle_timeout_s` 默认 300 秒、可设 0 禁用；可从已安装 MCP 组件读建议并只填表单。本地 `read`/`write` 由 MCP 专用平台沙箱承载（Windows 与 WSL2 Linux 均已实测），至少需要一个有效 `workspace_roots`，平台/内核不支持时 fail-closed、不回落宿主；本地 `full` 在宿主侧运行，远端固定 `full` 且数据离开本机。Streamable HTTP 已支持独立 GET 事件监听与 Last-Event-ID 重连（405/4xx 停止）、`close()` 时尽力 DELETE 终止会话；服务端 `sampling`/`roots`/`elicitation` 请求默认回 -32601，仅注入处理器并显式声明能力时处理。标准/办公/代码模式可通过卡片 `tools_custom_extra` 显式启用带对应标签的自定义工具（仅 `custom_*`），`tools_custom` 仍只用于 `custom` 模式
- **编排、上下文与资源**：模型卡可选 `linear`（默认）/ `plan_execute` / `manager_worker`；控制台可设置策略、查看「编排详情与续跑」并显式续跑/放弃已中断或取消的 `plan_execute` 与 `manager_worker` 运行（续跑与父运行共享预算计数，预算耗尽时拒绝续跑，只执行剩余步骤/未完成 worker，已完成 worker 结果保留；审批票据持久化，重启后可继续批准/拒绝；不恢复进行中的工具/worker 内部状态）；聊天页以可折叠「执行动态」显示计划/worker/资源事件与 worker 审批归属。每轮真实 usage 记账并按实际 `n_ctx` 的 token 预算裁剪工具结果，历史图片保留最近 2 张；请求前上下文自动降级（裁剪最旧工具结果→摘要最早历史→仍超硬线则明确 `context_overflow` 错误）；工具池（含 `background`/`storage`）与每个 MCP server 排队，`resource_*` 容量可在控制台编辑 13 个键（需重启面板生效），`/api/state.resources` 与「资源与并发」面板展示池/租约/等待队列（状态只读，容量配置子块可编辑）；模型加载/Office/归档/后台任务字节准入已接入，等待不计入模型活跃时间；真实只读 VRAM 探测（nvidia-smi，失败降级未知）、跨进程模型加载租约（精调/保活/启动器/更新重启检查）与直接工具路径租约门控已接入，真实 live 加载/切卡/更新重启待验收
- **组件与凭据**：设置「组件与下载」可安装/回滚 llama.cpp 预置变体（b13893 三变体）、`mcp.filesystem` v3.0.0（node-package，13 个包）与 `tlh` v0.3.1（win-x64/linux-x64），均带真实大小与 SHA-256（npm 包另有 SRI）；node-package/python-package 隔离安装到组件自己的 `node_modules`/`site-packages`，不执行 npm/pip 脚本、不污染全局；`mcp.episoda` Python MCP 条目（社区第三方 PyPI wheel）已加入；Node 运行时可经 `/api/components/runtimes/status|install` 托管获取（不改 PATH，现有 install API 默认不开启自动预检；Python 运行时固定归档缺）。MCP 组件的 `mcp-config` 只生成建议文件，`/api/components/mcp-suggestion` 与控制台「从组件填充」只填表单。TLH 更新 API/UI 支持检查/暂存/应用退出并重启（需 `confirm=true`，外部助手在退出后备份/替换/健康检查/回滚/重启），临时安装根 e2e 已通过但真实 live TLH 退出、真实发布 zip 替换与真实浏览器/服务重启探测未验收；固定 SHA/SRI 之外可选 RSA-SHA256 上游验签（当前索引未声明签名，状态 unverified）、断点续传、后台进度/取消任务及 UI 已接入；check 默认只查本地索引，可选联网查询 GitHub/npm 且不绕过本地固定哈希；容器安装已支持受控 docker/podman 固定 digest pull+inspect（不启动/不挂载/不特权，本机无运行时仅失败路径）。MCP 凭据经 `/api/secrets/*` 保存（Windows DPAPI、POSIX 0600）
- **信任矩阵与配置迁移**：控制台提供只读「工具信任矩阵」（按来源/用途包/当前卡有效面筛选，逐工具显示权限、审批、T1–T4 每回合免询问次数与放宽风险提示；重置/导入只改草稿）；「配置迁移」默认只读预检，显式应用才备份、核验并写入，处理别名/稳定工具 ID/未解析引用与旧卡 schema 提示，不会自动迁移
- **工具并发与信任校准**：工具自动并发按信任档启用（T1/T2 关闭、T3 最多 2、T4 最多 4，custom 跟随 `trust_base`），只有 TLH 来源且声明为只读幂等工具的**连续自动只读段**可并发，MCP/自定义/写/重型仍串行；信任校准默认只按 `E0=P_total×Q(bpw)` 初判，离线拟合/本地脱敏日志需显式环境变量开启，仓库不含 benchmark 数据、默认不拟合
- 四层控制：工具等级（按模型能力适配工具面，可调/自定义）→ 模型卡权限上限 → 会话权限 → 信任等级
- 带风险提示的审批、每工具限额、一次性审批票据和审计日志
- 路径越界检查、SSRF 防护、子进程沙箱（平台原生隔离）
- 会话与配置保存在本机；面板和 llama-server 默认只监听回环地址

### 外观

- 默认白色主题 + 蓝色强调色
- 每个模型卡可以单独配主题色、强调色、聊天背景和头像
- 界面支持简体中文 / English

## 文档

| 文档 | 内容 |
|---|---|
| [docs/README.md](docs/README.md) | 文档索引：使用文档与维护文档的分类入口 |
| [docs/INSTALL.md](docs/INSTALL.md) | Windows / Linux 安装、发行包、依赖、镜像与手动步骤 |
| [docs/USAGE.md](docs/USAGE.md) | 功能详解、联网策略、多模型常驻、快捷键、安全细节、外观与已知限制 |
| [docs/CONFIG.md](docs/CONFIG.md) | 配置文件各段与键、采样、MoE / 草稿头（MTP / DSpark）/ Engram、模型池、自动精调、环境变量 |
| [docs/TOOLS.md](docs/TOOLS.md) | 工具清单、权限与信任、审批与提醒 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 架构、数据流、服务端控制面、前端与安全设计 |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | 目录结构、测试与工程说明 |
| [docs/RELEASING.md](docs/RELEASING.md) | 发布资产命名、构建与发布检查清单（维护者） |
| [docs/release-notes-v0.3.1.md](docs/release-notes-v0.3.1.md) | v0.3.1 发布说明 |
| [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md) | 致谢与参考项目 |

## 致谢

TLH 的设计与实现参考了许多优秀项目（仅借鉴思路与机制，未复制其代码；详见 [ACKNOWLEDGEMENTS.md](ACKNOWLEDGEMENTS.md)）：

- **[llama.cpp](https://github.com/ggml-org/llama.cpp)**：推理后端，提供模型加载、采样、KV 缓存、视觉、MoE 与并发等能力。
- **[Strata](https://github.com/Niko1221/Strata)**：MoE 专家放置与显存优先预算、流式正文增量淡入方面的启发。
- **DeepSeek Harness（DSH）**：工具权限分级、审批 seam、对话宽度拖柄与轮次选择条等设计参考。
- **[Tranquillitatis-Lab/dsh-live-compact](https://github.com/Tranquillitatis-Lab/dsh-live-compact)**：上下文归档、回读与可回滚摘要的机制参考（MIT；部分涉及 Apache-2.0 / Penro）。
- **[KaTeX](https://katex.org/)**：数学公式渲染（MIT，`web/vendor/katex/` 附 LICENSE）。

## 说明

- 仓库只包含源代码与文档，不包含模型权重、llama.cpp 二进制、聊天记录或个人信息。
- 配置模板见 `scripts/llama.conf.example.ini`。
- 许可证：[MIT](LICENSE)
