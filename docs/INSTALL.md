# 安装指南（Windows / Linux）

> 当前版本 v0.3.1。安装器的内部契约（共享资产清单 `scripts/llama-assets.json`、SHA-256 校验规则、
> 退出码、降级策略）在 [INSTALL-CONTRACT.md](INSTALL-CONTRACT.md)；本文只讲怎么装和怎么用。

## 发行包与入口

Windows 与 Linux 发行包**仍然分开**。v0.3.0 起资产统一用 `TLH-` 前缀：

| 资产 | 适用 | 说明 |
|---|---|---|
| `TLH-v0.3.1-win.zip` | Windows 10/11 x64 | 源码包：按下面步骤让 `setup.ps1` 检查环境、准备依赖并编译外壳；需要 Python 3.10+、WebView2 Runtime 和 llama.cpp |
| `TLH-v0.3.1-linux.zip` | Linux（`linux` 分支） | 安装源码包：带 `install-linux.sh`、`setup-linux.sh`、systemd 单元与桌面入口；依赖系统 Python 与 systemd |

两个安装器共用 `scripts/llama-assets.json` 的资产选择规则；完整性/下载失败采用**降级**而不是强行崩溃
（校验失败仍 fail-closed）；完整规则见 [INSTALL-CONTRACT.md](INSTALL-CONTRACT.md)。模型权重不随包发布。

> 以下从旧 README 迁入，保留完整命令与国内网络/镜像说明。

## 快速开始（Windows）

### 一条命令

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
```

> 前置：Windows 10/11 + **Python 3.10+**（装到 PATH；面板是 Python 写的，`setup.ps1` 会检查）。
> 没有 Python 时安装脚本会明确提示，但界面无法启动。

它会检查环境（PowerShell / Python / C# 编译器 / WebView2 / 显卡）→ 下载 llama.cpp 二进制
（GitHub 失败自动换镜像）→ 下载 WebView2 托管库 → 编译 `tlh.exe` → 生成配置 → 自检。

常用参数：

```powershell
# 指定模型和显存（决定默认 ngl / 上下文大小）
setup.ps1 -Model D:\models\qwen3-8b-q4.gguf -VramGb 8

# 没有 N 卡，用 Vulkan 后端（只下几十 MB，不需要 CUDA）
setup.ps1 -Backend vulkan

# 只是看看它会做什么
setup.ps1 -DryRun
```

装好后放模型，然后：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start-llama.ps1
.\chat-app\tlh.exe
```

### 手动步骤

1. **llama.cpp 二进制**：按 `bin/README.md` 下载解压到 `bin/cuda/`
2. **模型**：GGUF 放进 `models/`
3. **配置**：`copy scripts\llama.conf.example.ini scripts\llama.conf.ini`，改模型路径与 `[tools] workspace`
4. **编译外壳**：`powershell -ExecutionPolicy Bypass -File chat-app\build.ps1`
5. **启动**：见上面两条命令

### 常驻保活（可选）

```powershell
powershell -ExecutionPolicy Bypass -File scripts\register-keepalive.ps1
```

注册每 3 分钟检查一次的计划任务，服务挂了自动拉起，且不会闪控制台窗口。

> 任务动作必须是 `bin\windowless-runner.exe`（GUI 子系统启动器，否则每 3 分钟会闪一次黑框）。
> `setup.ps1` 会自动编译它（csc 可用时）；如果你是手动安装，先跑一次：
>
> ```powershell
> & "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" `
>     /nologo /target:winexe /out:"$PWD\bin\windowless-runner.exe" `
>     "$PWD\scripts\windowless-runner.cs"
> ```

## Linux（`linux` 分支）

Linux 上没有 WinForms 外壳。安装脚本装的是 **浏览器入口 + systemd `--user` 服务**；仓库里还带一个可选的 GTK 外壳（不会被安装脚本自动启用）：

| 组件 | Windows | Linux |
|---|---|---|
| 对话界面 | 原生窗口 | 浏览器打开 `127.0.0.1:8090/chat`（或用可选 GTK 外壳） |
| 控制台 | 程序内双面板，可浮出 | 浏览器新标签；GTK 外壳内是双面板 + 可浮出 |
| 起服务 | `start-llama.ps1` | `start-llama.sh` |
| 保活 | 计划任务（3 分钟） | systemd `--user` `tlh-keepalive.timer`（每 3 分钟 `start-llama.sh --ensure`）；`tlh-server` 本身不自动重启 |

最省事：一条命令完成 clone + setup（参数会透传，例如 `| bash -s -- --backend vulkan`）：

```bash
curl -fsSL --proto '=https' --tlsv1.2 https://raw.githubusercontent.com/W-L-Delta/llama-local-light-harness/linux/scripts/install-linux.sh | bash
```

> 这条命令会执行远端脚本。想更稳就先下载、看一眼再运行：
> `curl -fsSL --proto '=https' -o install.sh <上面的 URL> && less install.sh && bash install.sh`

也可以手动 clone 后跑 `setup-linux.sh`：

```bash
git clone -b linux --depth 1 https://github.com/W-L-Delta/llama-local-light-harness.git ~/llama-local-light-harness \
  && bash ~/llama-local-light-harness/scripts/setup-linux.sh
```

`setup-linux.sh` 会检测显卡（NVIDIA / AMD / Vulkan / CPU）→ 下载对应 llama.cpp 预编译包
（强制校验 SHA-256）→ 生成配置 → 安装 systemd `--user` 服务与桌面入口。

### 国内网络（GitHub 直连不通）

`gh-proxy.com` 已验证可用于本仓库的 clone/fetch 和 llama.cpp release 下载；备用镜像
`ghfast.top`（把下面命令里的域名换掉即可）。

```bash
# 全新安装：仓库走镜像
TLH_REPO="https://gh-proxy.com/https://github.com/W-L-Delta/llama-local-light-harness.git" \
  bash <(curl -fsSL --proto '=https' --tlsv1.2 \
    https://gh-proxy.com/https://raw.githubusercontent.com/W-L-Delta/llama-local-light-harness/linux/scripts/install-linux.sh)

# 已有安装：同步到最新的 push（不是 release）
cd ~/llama-local-light-harness
git remote remove mirror 2>/dev/null || true
git remote add mirror https://gh-proxy.com/https://github.com/W-L-Delta/llama-local-light-harness.git
git fetch --depth 1 mirror linux
git checkout -B linux FETCH_HEAD

# 更新 llama.cpp：旧目录留档，--mirror-first 让 release API 和下载都走镜像
BACKEND=cuda   # 按实际后端改：cuda / vulkan / rocm / cpu
if [ -d "bin/$BACKEND" ]; then mv "bin/$BACKEND" "bin/$BACKEND.old-$(date +%Y%m%d-%H%M%S)"; fi
./scripts/setup-linux.sh --backend "$BACKEND" --mirror-first
systemctl --user daemon-reload
systemctl --user restart tlh-server
pkill -f 'panel/app.py' 2>/dev/null || true
./scripts/open-panel.sh
```

> `git checkout -B linux FETCH_HEAD` 会覆盖仓库里的跟踪文件；本地改动先 `git stash`。
> `scripts/llama.conf.ini`、`panel/data/`、`models/`、`bin/` 都是 gitignore 的，不受影响。

如果 git 通过镜像仍然失败，可以下载最新 push 的快照覆盖（归档里不含被 ignore 的配置/模型/会话）：

```bash
tmp=$(mktemp -d)
curl -fL --retry 3 -o "$tmp/repo.tar.gz" \
  "https://gh-proxy.com/https://codeload.github.com/W-L-Delta/llama-local-light-harness/tar.gz/refs/heads/linux"
tar -xzf "$tmp/repo.tar.gz" -C "$tmp"
cp -a "$tmp"/*/. ~/llama-local-light-harness/
```

```bash
# 指定后端（cuda / vulkan / rocm / cpu）
bash scripts/setup-linux.sh --backend vulkan
# 只装环境 + 桌面入口，不动 systemd
bash scripts/setup-linux.sh --no-service
# 连桌面入口也不装
bash scripts/setup-linux.sh --no-service --no-desktop
# 先看它会做什么
bash scripts/setup-linux.sh --dry-run
```

> `scripts/linux/` 只保留开发/自检用的两个脚本（`run.sh`、`06-check-server.sh`）和一份 README（见 [scripts/linux/README.md](../scripts/linux/README.md)）；
> 日常只用 `setup-linux.sh`、`open-panel.sh` 和 `systemctl --user …` 管服务；
> `start-llama.sh` 只在没有 systemd 会话（SSH / 容器）或排障时用。

装完：

```bash
cd ~/llama-local-light-harness
systemctl --user start tlh-server   # 起推理服务（也可以等 tlh-keepalive.timer 的 --ensure 拉起）
./scripts/open-panel.sh             # 打开界面（会确保面板在跑）
systemctl --user status tlh-server  # 状态；换模型 / 改启动参数后 restart
```

> 服务由 systemd `--user` 单元 `tlh-server` 管着，**不要**再手动跑 `./scripts/start-llama.sh` 起服务：
> 两份进程会抢 8080，`tlh-keepalive.timer` 每 3 分钟 `--ensure` 检查时还会把它拉起来。换模型用控制台的「应用并重启」，
> 或 `systemctl --user restart tlh-server`；脚本的 `--stop/--switch/--restart` 在单元 active 时
> 也已经改走 systemd。

Linux 上仍然保留：工具审批、信任等级、主题 / 聊天背景、Markdown / KaTeX、图片粘贴（浏览器能力）。
默认浏览器入口没有原生窗口外观（暗色标题栏、窗口尺寸记忆）；需要窗口可以手动跑可选 GTK 外壳
（`shell/tlh_shell.py`，先装 GTK3 / WebKit2 的 Python 依赖，具体排版以脚本内说明为准）。
