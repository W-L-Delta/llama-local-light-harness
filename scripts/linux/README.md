# Linux 开发 / 自检脚本说明

Linux 的安装与日常使用入口是 `scripts/install-linux.sh`、`scripts/setup-linux.sh`、`scripts/open-panel.sh`、
`scripts/start-llama.sh` 和 systemd `--user` 单元（`tlh-server` / `tlh-keepalive.timer`），见
[docs/INSTALL.md](../../docs/INSTALL.md)。本目录只放开发 / 排障用的辅助脚本，**不是安装或更新入口**。

## 当前文件

`scripts/linux/` 只有两个脚本和本说明：

| 文件 | 作用 |
|---|---|
| `run.sh` | 步骤分发器：显式传一个步骤脚本名运行它，并把输出同时写到终端和报告文件 |
| `06-check-server.sh` | 服务自检（只读诊断 + 补测）：进程、端口监听、工具/代理变量、`/health`、面板 `/api/state`；健康检查通过后发一次对话请求，没通过则打印日志尾部与处理建议 |
| `README.md` | 本说明 |

旧的 `26-update-ui.sh` 与 `legacy/` 目录已删除；开发同步用 `scripts/sync-install.ps1`（Windows）或
`scripts/sync-linux-from-win.sh`（Linux），不要再到本目录找 UI 同步步骤。

## 用法

在安装目录（默认 `~/llama-local-light-harness`）里运行：

```bash
bash scripts/linux/run.sh 06-check-server.sh
```

- `run.sh` 必须显式传步骤名；不带参数会动态列出本目录下可用的 `*.sh`（不含 `run.sh`）并以退出码 2 结束。
- 步骤脚本按自身位置推导仓库根（`scripts/linux/../..`）；`06-check-server.sh` 的配置/端口可用
  `LLAMA_PANEL_CONF`、`LLAMA_SERVER_PORT`、`LLAMA_PANEL_PORT` 覆盖，缺省读 `scripts/llama.conf.ini`
  与默认端口 8080 / 8090。
- 步骤失败时 `run.sh` 原样返回该步骤的退出码；报告照常保留。

## 报告位置

`run.sh` 把步骤的 stdout + stderr 同时写进 `$XDG_STATE_HOME/tlh`（默认 `~/.local/state/tlh`）：

- `step-report.txt`：最新一次运行
- `step-report-<步骤名>.txt`：按步骤各存一份，不会被其它步骤覆盖（如 `step-report-06-check-server.txt`）

报告只在本机账号状态目录，不再写共享盘根目录（如 `D:\step-report*.txt`），也不依赖 `~/WinD`、`~/llama-ui`
这类旧布局。

## 注意

- `run.sh` 只在步骤脚本带 CRLF 时尝试修正（可写则原地修）或改用临时副本执行，仓库/安装目录保持干净。
- 不要用这些脚本启动或停止服务：服务由 systemd `--user` 单元 `tlh-server` 与 `tlh-keepalive.timer` 管着，
  换模型请用控制台「应用并重启」或 `systemctl --user restart tlh-server`。
