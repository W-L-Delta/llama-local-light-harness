# Linux 侧操作说明

Linux 版有两种用法，**普通用户只用第一种**：

| 用法 | 入口 | 说明 |
|---|---|---|
| 安装 / 日常使用 | `scripts/setup-linux.sh`、`scripts/install-linux.sh`、`scripts/open-panel.sh`、`scripts/start-llama.sh` | 唯一受支持的入口，见 `docs/INSTALL.md` 的 Linux 安装指南 |
| 开发 / 排障 | `scripts/linux/run.sh <步骤>` | 作者在双系统环境里跑的自检与同步脚本 |

## 受支持的步骤

只有这三个留在 `scripts/linux/`，其余都进了 `legacy/`：

| 脚本 | 作用 |
|---|---|
| `06-check-server.sh` | 服务自检：面板、llama-server、槽位、联合检查（只读） |
| `26-update-ui.sh` | 把仓库里的 `panel/` `web/` `shell/` 同步到 `~/llama-ui` 并重启 |
| `run.sh` | 分发器：跑上面两个（或 legacy 里的），输出写到共享盘 |

用法（在 Linux 终端）：

```bash
bash ~/WinD/llama.cpp/scripts/linux/run.sh 26-update-ui.sh
bash ~/WinD/llama.cpp/scripts/linux/run.sh 06-check-server.sh
```

不带参数运行会列出所有可用步骤（含 legacy 分组）。

## 报告去哪了

`run.sh` 会把输出写到**共享盘根目录**：

- `D:\step-report.txt`（最新一次）
- `D:\step-report-<步骤名>.txt`（按步骤各存一份，不会被覆盖）

重启回 Windows 后直接能打开，也能让 AI 读取。

## 为什么可以直接跑 Windows 盘上的脚本

Windows 的磁盘在 Linux 里是自动挂载的，可以直接读写。
所以流程是：**在 Windows 上写脚本 → 在 Linux 里直接运行那个文件**，不用来回拷命令。

找盘：

```bash
for d in /run/media/*/* /home/*/WinD /mnt/* /media/*/*; do
  [ -d "$d/llama.cpp/scripts/linux" ] && { echo "Windows 盘在: $d"; break; }
done
```

## 注意

- NTFS 分区一般是 `rw` 挂载，Linux 可以写回去
- 提示 `bash: ...: Permission denied` 时用 `bash 文件路径` 运行，不需要 `chmod`
- `run.sh` 必须显式传步骤名，不会默认跑任何一步（避免误跑会改系统的脚本）
- `legacy/` 里的脚本按作者环境写死（`~/WinD`、`~/llama-ui`、固定模型名），
  而且**依赖原来的目录层级**推导共享盘路径；移进 `legacy/` 后那个推导会差一级，
  真要再用请先看脚本开头的 `HERE` / `SHARE`
