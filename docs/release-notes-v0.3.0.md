# TL Harness v0.3.0 发布说明

v0.3.0 是 TL Harness 的一次大版本更新：控制面迁到面板，补齐了模型调参、精调与多模型体验，并集中修复了安全与稳定性问题。

**Release tag：** `v0.3.0`（main；Linux 分支源码对应 `v0.3.0-linux` tag）。

本次 Release 用最新代码重新打包（旧 `v0.3.0` Release 已撤回）：包含中文斜体修复、对话测速口径修复、命名统一（顶层目录 `llama-local-light-harness/`，其它名字使用大写 `TLH`；已有小写 `tlh` 技术标识如 `tlh.exe` / `tlh-server` 保持不变）。只发布 Windows 与 Linux 两个源码包，不提供预编译外壳包。

## 主要变化

- **控制面迁到面板**：prompt 组装、上下文裁剪、摘要、工具循环、流式解析和会话写入都在服务端完成，浏览器只负责渲染事件。
- **新增无头 CLI**：`python -m panel.cli`；服务端审批、断线收尾、附件上传与图片 id 存储。
- **模型与控制台**：
  - 一键推荐覆盖显存/上下文/KV/MoE 预算，支持多模型常驻、同模型多会话并发、8k–1m 上下文预设。
  - 新增**实测自动精调**（probe / duel 搜索）与模型卡的一等 MoE 缓存字段。
  - P1 MoE（专家放内存）、MTP 草稿模型、Engram 外置表的预算与展示完善。
- **对话体验**：
  - 流式输出与思考过程、Markdown/表格修复、代码复制、KaTeX。
  - 工具回合速度修正、chunked SSE 增量立即显示、停止/删除/重试与断线恢复完善。
- **安全与工具**：
  - 三层权限（卡片上限 → 会话权限 → 信任等级）、审批票据、审计与平台原生沙箱。
  - 修复引号包裹路径绕过工作区越界审批、审批弹窗缺失高危命令风险标签、`IncompleteRead` 断流处理、Tuner 并发竞态等问题。
- **外观与图标**：新的透明背景几何图标；英文模式原生菜单语言修正；推荐结果表复选框对齐与「开/关」标签修正。

## 下载资产

| 资产 | 适用 | 说明 |
|---|---|---|
| `TLH-v0.3.0-win.zip` | Windows 10/11 x64 | Windows 源码包：运行 `setup.ps1` 准备依赖并编译外壳；需要 Python 3.10+、WebView2 Runtime 和 llama.cpp |
| `TLH-v0.3.0-linux.zip` | Linux（`linux` 分支） | 安装源码包，依赖系统 Python 与 systemd |

模型权重不随仓库或发行包提供，请自备 GGUF。

## 安装

- Windows / Linux 的详细步骤、依赖、国内镜像与保活说明见 [INSTALL.md](INSTALL.md)。
- 配置项见 [CONFIG.md](CONFIG.md)，工具与权限见 [TOOLS.md](TOOLS.md)，功能详解见 [USAGE.md](USAGE.md)。
- Windows 源码包解压后运行 `setup.ps1`：它会检查环境、准备 WebView2 托管库与 llama.cpp 后端，并编译 `tlh.exe` 外壳；Linux 包解压后按 `INSTALL.md` 运行 `setup-linux.sh`。
