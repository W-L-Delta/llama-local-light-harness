# TL Harness

[简体中文](README.md) | [English](README.en.md)

**TLH**（全名 `llama-local-light-harness`）是一个轻量、开箱即用、可以深度调参的本地 llama.cpp 客户端：把模型、对话和调参放进同一个本地应用里。

- **Windows**：原生窗口（WinForms + WebView2）
- **Linux**：默认浏览器入口，使用 [`linux` 分支](https://github.com/W-L-Delta/llama-local-light-harness/tree/linux)；仓库另带可选的 GTK 外壳

全部在本机运行，不需要账号，也没有云端服务。

**当前版本：v0.3.1**（工具集 v0.5，34 个能力工具 + `recall_context`）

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

### 工具、权限与安全

- 34 个能力工具：`list_dir` / `read_file` / `write_file` / `edit_file` / `move_file` / `delete_file` / `run_command` / `run_python` / `run_in_background` / `read_output` / `stop_background` / `list_jobs` / `view_image`（需实际视觉能力）/ `web_search` / `web_fetch` / `http_request` / `system_info` / `get_time` / `todo_write` / `ask_user` / `download_file` / `list_checkpoints` / `undo` / `search_codebase` / `run_tests` / `diff_view` / `env_info` / `watch` / `template` / `notify` / `schedule` 等
- 另加 1 个上下文维护 meta 工具 `recall_context`：回读本会话已归档的大工具结果；不计入能力档位/卡工具清单，默认每轮 12 次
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
