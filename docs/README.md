# TLH 文档索引

> 第一次来先看 [INSTALL.md](INSTALL.md)；日常使用看 [USAGE.md](USAGE.md)。工程与发布文档放在后半部分，普通读者不需要读。

## 使用

| 文档 | 内容 |
|---|---|
| [INSTALL.md](INSTALL.md) | Windows / Linux 安装、发行包、依赖、国内镜像、手动步骤、保活 |
| [USAGE.md](USAGE.md) | 功能详解、联网策略、多模型常驻、快捷键、隐私与安全、外观、已知限制 |
| [CONFIG.md](CONFIG.md) | `llama.conf.ini` 各段与键、采样、MoE / 草稿头（MTP / DSpark / Eagle3）/ Engram、自动精调、环境变量 |
| [TOOLS.md](TOOLS.md) | 模型可调用的工具清单、权限与信任、审批与提醒 |
| [release-notes-v0.3.1.md](release-notes-v0.3.1.md) | v0.3.1 发布说明 |
| [release-notes-v0.3.0.md](release-notes-v0.3.0.md) | v0.3.0 发布说明（历史） |

## 工程与维护

| 文档 | 内容 |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | 架构、数据流、服务端控制面、前端与安全设计 |
| [DEVELOPMENT.md](DEVELOPMENT.md) | 目录结构、测试、发布打包与示例图片约束 |
| [RELEASING.md](RELEASING.md) | 版本/资产命名、双平台源码包（`TLH-<tag>-win.zip` / `TLH-<tag>-linux.zip`）构建、发布检查清单 |
| [INSTALL-CONTRACT.md](INSTALL-CONTRACT.md) | 两个安装器的共享契约：`llama-assets.json`、校验、降级、退出码 |
| [agent-mode-verification.md](agent-mode-verification.md) | 服务端控制面验收清单与回归基线（维护者） |

> 文档里出现的 `审计 2026-xx-xx`、`R-xx`、`Wxx-xx` 等编号是开发历史与审查记录，供维护者查证；它们不是操作者需要执行的步骤。
