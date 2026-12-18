# 安装契约（Windows / Linux 共用）

> 两个发行包**仍然分开**。v0.3.0 起采用混合发布，资产统一用 `TLH-` 前缀：
> - Windows tag `v0.3.0-win`（main 分支）：`TLH-v0.3.0-win.zip` 是预编译外壳包（仍需 Python 3.10+、
>   WebView2 Runtime 和 llama.cpp），`TLH-v0.3.0-win-src.zip` 是源码包；两者都不带 Linux 安装/启动脚本。
> - Linux tag `v0.3.0-linux`（linux 分支）：`TLH-v0.3.0-linux.zip` 是带 `install-linux.sh`、
>   `setup-linux.sh`、`start-llama.sh`、systemd 单元与桌面入口的安装源码包（仍依赖系统 Python 与 systemd）。
>
> 二进制打包脚本与 release workflow 在发版前收尾（R-10/R-11）；Linux 侧常用入口仍是
> `scripts/install-linux.sh`（clone 仓库后调用 `setup-linux.sh`）。这份文档约束的是**两个安装器
> 的行为约定**，不是打包方式。

## 为什么需要这份契约

`setup.ps1` 和 `scripts/setup-linux.sh` 是两套实现（PowerShell / bash），
但**它们要做同一件事**。以前两边各自硬编码「怎么在 GitHub release 里挑包」，
已经漂移过一次（per_page 30 vs 15、后端枚举不同）。所以：

- **能共享的数据只有一份**：`scripts/llama-assets.json`
- 两边都不许再写死资产名正则

## 共享数据：`scripts/llama-assets.json`

```jsonc
{
  "note": "选版规则（两端共用）…",
  "api": "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=30",
  "backends": {
    "win":   { "cuda": { "pattern": "...", "aux": "cudart" }, "vulkan": {...}, "rocm": {...}, "cpu": {...} },
    "linux": { "cuda": {...}, "vulkan": {...}, "rocm": {...}, "cpu": {...} }
  },
  "aux": {
    "cudart": { "pattern": "..." },        // Windows + CUDA 的额外运行库包
    "cudart_linux": { "pattern": "..." }   // Linux + CUDA 的额外运行库包
  }
}
```

- `pattern` 是**正则**，直接匹配 release 资产名（两个脚本都按正规则用）；正则要兼容同名资产的
  不同版本命名（例如 cudart 带 `b<build>` 与不带 `b<build>` 两种上游格式）。
- 支持的后端：Windows `cuda` / `vulkan` / `cpu` / `rocm`（`setup.ps1 -Backend`；`auto` 在
  `cuda` / `vulkan` 间自动选；ROCm 需显式选）；Linux `cuda` / `vulkan` / `rocm` / `cpu`
  （`--backend`；`auto` 按 `nvidia-smi` / AMD+Vulkan / `lspci` 提示探测，最后兜底 `cpu`）。
- 新增后端：改这份 JSON；Windows 端还要同步 `setup.ps1` 的 `-Backend` `ValidateSet`（否则参数
  校验会拒绝），Linux 端没有 `ValidateSet`，但后端名必须出现在清单里。
- 无消费者字段 `"version"`（DEAD-04）已删除；不要再加回来（测试守卫）。
- 读取方式：PowerShell `ConvertFrom-Json`（显式 `-Encoding UTF8`）；bash 走 `python3`
  （安装器本来就依赖 python3）。

## 两个安装器必须一致的步骤

| 步骤 | 内容 |
|---|---|
| 1 | 依赖/环境检查：Windows 打印 PowerShell 版本、查 `pythonw`/`python` 是否存在（**不校验 ≥3.10**）、查 `csc.exe`、WebView2 运行时与后端；Linux 查 `python3` / `curl` / `tar` 与 GPU/Vulkan（**不校验 Python 最低版本**） |
| 2 | 按 `llama-assets.json` 选版本与资产 → 下载 → **校验** → 解包到 `bin/<backend>/`；CUDA 的 `cudart` 运行库包按同 CUDA 版本配对并同样校验 |
| 3 | 写配置（`scripts/llama.conf.ini`；已存在则保留用户改动；新配置从示例复制，所以 `[sandbox] level` 为示例里的 `L2`） |
| 4 | 平台专属装配：Linux 写 systemd user 单元 `tlh-server`、保活单元 `tlh-keepalive.service` + `tlh-keepalive.timer` + 桌面入口（`~/.local/share/applications/tlh.desktop` 与桌面副本），并 `enable --now` 保活 timer（旧版对 `tlh-server` 的 enable 会被取消）；**Windows `setup.ps1` 不注册计划任务**（只编译 `bin\windowless-runner.exe` 并提示运行 `scripts\register-keepalive.ps1`） |
| 5 | 自检：Windows 有独立的 Step 6（二进制/配置/外壳/WebView2/保活启动器逐项检查）；Linux 没有独立自检步（步骤 2 会跑一次 `llama-server --version`，另可用 `scripts/linux/06-check-server.sh` / `start-llama.sh --status`） |

**S-03 校验口径（与安装器的边界）**：安装器只按资产清单下载/解包并校验 SHA-256；自检时会执行一次
`llama-server --version`（Linux 步骤 2 解压后、Windows Step 6）。运行时的 `[llama] server_exe` 校验与
版本探测在面板/启动器侧：`GET /api/llama` 只读配置/运行状态、不执行文件；只有 `POST /api/llama/probe`
显式执行 `--version`；API/设置页只接受 `llama-server*` 常规文件（Windows `.exe` / POSIX 无后缀或 `.bin`），
而启动器对手改 conf 更宽松。详见 `docs/CONFIG.md` 的 `[llama]` 一节。

**失败降级的约定（2026-12）**：第 2 步拿不到 llama.cpp（查询 / 下载 / 版本缺失）时**不得中断整个安装**。

- 打印清楚原因后继续写配置、装 systemd 单元 / 桌面入口（Linux）或继续编译外壳/保活启动器（Windows）；
- 结束时汇总「还缺 llama.cpp 二进制」，并以**非零退出码**收尾（Linux `exit 2`，Windows `exit 1`）；
- 已有二进制时用 `--skip-download`（Linux）/ `-SkipDownload`（Windows）显式跳过；
- Windows 的 release API、NuGet 索引查询与两类下载都按「直连 → `-Mirror` 前缀」依次尝试；NuGet
  索引地址可用 `TLH_NUGET_INDEX` 覆盖；Linux 的下载按「直连 → `--mirror`」尝试，release API 默认直连，
  可用 `LLAMA_API` 指定镜像，或用 `--mirror-first` / `LLAMA_MIRROR_FIRST=1` 让 API 也先走镜像；
- Windows 第 3 步取 WebView2 托管库（NuGet 查询 / 下载 / 解压 / 布局）失败时同样降级：warn + 记失败，
  标记 WebView2 未就绪并**跳过 `tlh.exe` 编译**，继续写配置与编译保活启动器，末尾非零退出；
- **完整性校验失败不降级**，且不会静默成功：
  - **Linux**：主包或 cudart 的 SHA-256 与 API digest 或仓库 pin 不一致 → **整脚本立即中止，退出码 3**；
    不写配置、不装 systemd 单元与桌面入口（R-12）。无 pin 且无 API digest 且未显式 `--allow-unpinned`
    时是「拒绝解包 + 降级」，仍写配置/服务/入口并以 `exit 2` 收尾；
  - **Windows**：SHA-256 不匹配、或既无 pin 也无 API digest 且未给 `-AllowUnpinned` 时，`Verify-Package`
    抛异常且不被降级 catch 捕获 → **未捕获异常中止**（不写配置、不编译外壳/保活启动器）；WebView2 DLL
    Authenticode 验签失败用 `Die` 立即退出。

### Linux `setup-linux.sh` 退出码（R-12 后）

| 退出码 | 含义 | 是否写配置 / systemd / 桌面 |
|---|---|---|
| 0 | 成功（或 `--dry-run` / `--skip-download` 且已有可执行二进制） | 按开关（`--dry-run` 不写） |
| 1 | 参数 / 依赖 / 资产清单 / 模板等普通错误（`die`） | 视发生位置 |
| 2 | 二进制没准备好：查询/下载失败、cudart 下载失败、`--skip-download` 缺二进制、无 pin 且无 API digest 且未 `--allow-unpinned` | **是**（降级契约） |
| 3 | **完整性校验失败**：主包或 cudart 的 SHA-256 与 API digest 或仓库 pin 不一致 | **否**（整脚本立即中止，R-12） |

Linux 常用开关：`--backend cuda|vulkan|rocm|cpu`、`--no-service`、`--no-desktop`（两者独立，互不连带）、
`--skip-download`、`--dry-run`、`--allow-unpinned`、`--mirror <前缀>`、`--mirror-first`；
环境变量：`LLAMA_CPP_ROOT`、`LLAMA_API`、`LLAMA_MIRROR`、`LLAMA_MIRROR_FIRST`、`LLAMA_SKIP_DOWNLOAD`。
一键入口 `scripts/install-linux.sh` 另用 `LLAMA_DIR`（安装目录，默认 `~/llama-local`）、`LLAMA_REF`
（固定 tag/commit，默认等于分支）、`LLAMA_BRANCH`（默认 `linux`）、`LLAMA_REPO`（仓库地址）。
Linux 会迁移旧单元 `llama-server` → `tlh-server`，清理旧桌面入口 `llama-local.desktop`；保活已从 `tlh-server` 的 `Restart=on-failure` 拆成独立的 `tlh-keepalive.timer`（每 3 分钟 `start-llama.sh --ensure`），面板开关只控制 timer，关闭时正在运行的服务保持运行。`sync-linux-from-win.sh` 更新时也会自动重装 systemd 单元；如果 timer 缺失但仓库模板在，面板上打开保活开关会从仓库模板自动补装。

### Windows `setup.ps1` 常用开关与当前行为

- `-Backend auto|cuda|vulkan|cpu|rocm`、`-Model <gguf>`、`-VramGb <n>`、`-Mirror <前缀列表>`、
  `-SkipDownload`、`-SkipBuild`、`-DryRun`、`-AllowUnpinned`；环境变量 `TLH_NUGET_INDEX` 可覆盖 NuGet 索引。
- 已存在 `bin\<backend>\llama-server.exe`、`chat-app\tlh.exe`、`scripts\llama.conf.ini` 时**跳过不覆盖**；
  不比较版本，也没有升级/卸载/迁移流程（R-08，当前未实现）。
- 保活任务不会自动注册：需要用户运行 `scripts\register-keepalive.ps1`（注册 `tlh-keepalive`，每 3 分钟
  调 `start-llama.ps1 -EnsureRunning`，任务动作是 `bin\windowless-runner.exe`）。

## 校验规则（默认 **fail closed**）

主包与 cudart 都使用 GitHub release JSON 的 `assets[].digest`；两端优先级不同：

- **Windows**：同名条目在 `llama-bin-hashes.txt` 有 pin 时 **pin 优先**、命中即返回；没有 pin 才用 API digest。
- **Linux**：同名 pin 与 API digest 同时存在时**两者都要匹配**（交叉校验）；API digest 缺失时用 pin 兜底。
- **两端都没有 pin/digest 时拒绝安装**（走镜像/离线兜底时这正是最危险的场景）；确认可信后显式用
  `--allow-unpinned`（Linux）/ `-AllowUnpinned`（Windows）跳过，并会打印实际 sha256。

**选版与 CUDA 配对（R-13，两端一致）**：

1. 按 GitHub release 列表顺序（最近 30 个）遍历；
2. 每个 release 里按资产顺序取匹配主包 `pattern` 的资产；不需要 aux 的后端（vulkan/cpu/rocm）取第一个主包；
3. 需要 aux（目前只有 cuda）时，从资产名解析 CUDA 版本（`cuda-([0-9]+(?:\.[0-9]+)*)`，兼容 `12.4` 与 `13`），
   在**同一 release** 的 cudart 资产里找**同 CUDA 版本**的；找到即选这一对并结束；
4. 全程没有成对版本时，退化为**第一个主包**（只装主包、不装 cudart）并明确告警；
   绝不拿不同 CUDA 版本或别的 release 的 cudart 来配主包；
5. 没有驱动版本检查/自动回退：`auto` 只看显卡/运行时是否存在；CUDA 版本由上游资产顺序决定
   （截至 2026-12-15 报告记录的上游 b13331：Linux 首选 12.8、Windows 首选 12.4；上游更新后会变）。
   需要指定后端用 `--backend` / `-Backend`。

`llama-bin-hashes.txt` 目前保留 b12681 两条（主包 + cudart）：在 Windows 作为优先 pin，在 Linux 作为
交叉校验 / 离线兜底；新版本用 API digest 校验，无需先写表。
WebView2 的三个 DLL 额外做 Authenticode 签名校验（NuGet 包本身没有签名；`chat-app\lib` 已存在时跳过下载与校验；
CI 使用固定版本，安装器取 NuGet 最新稳定版）。

## 平台专属部分（不打算合并）

- Windows：拉 WebView2 托管库（DLL 做 Authenticode 验签）、用 `csc.exe` 编译 `chat-app\tlh.exe`
  与 `bin\windowless-runner.exe`、提示注册保活计划任务（`register-keepalive.ps1`）
- Linux：探测 `nvidia-smi` / `lspci` / Vulkan、写 systemd 用户单元（`tlh-server`）与桌面入口、迁移旧单元/旧入口

这些没有共同语义，强行抽公共层只会更难读。

## 当前边界与待定项（如实说明）

- 发行包命名与 tag 规则已定（混合发布，`TLH-` 前缀，`v0.3.0-win` / `v0.3.0-linux`，见开头）；
  发布前仍需补齐 release notes、二进制打包与 release workflow、代码签名/发布校验（R-10/R-11、R-07）。
  本文只描述当前安装器/打包脚本行为。
- 安装/升级/卸载/回滚/旧 git 用户迁移：当前没有完整流程（R-08）；重跑安装器只补齐缺失项，
  不比较版本、不删除旧文件。干净机/无 Python/无 WebView2 等安装包冒烟未做（R-09）。
- `sync-install.ps1` / `sync-linux-from-win.sh` 是本地开发同步工具（R-14），不参与安装包制作/安装；
  详见交接/审计文档。
- 测试/CI 相关环境变量与测试矩阵属于开发说明，不在安装契约内；见 [DEVELOPMENT.md](DEVELOPMENT.md)。

---

## 用户安装指南（详细步骤）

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

Linux 上没有 WinForms 外壳。安装脚本装的是 **浏览器入口 + systemd 用户服务**；仓库里还带一个可选的 GTK 外壳（不会被安装脚本自动启用）：

| 组件 | Windows | Linux |
|---|---|---|
| 对话界面 | 原生窗口 | 浏览器打开 `127.0.0.1:8090/chat`（或用可选 GTK 外壳） |
| 控制台 | 程序内双面板，可浮出 | 浏览器新标签；GTK 外壳内是双面板 + 可浮出 |
| 起服务 | `start-llama.ps1` | `start-llama.sh` |
| 保活 | 计划任务（3 分钟） | systemd `Restart=on-failure`（秒级） |

最省事：一条命令完成 clone + setup（参数会透传，例如 `| bash -s -- --backend vulkan`）：

```bash
curl -fsSL --proto '=https' --tlsv1.2 https://raw.githubusercontent.com/W-L-Delta/llama-local-light-harness/linux/scripts/install-linux.sh | bash
```

> 这条命令会执行远端脚本。想更稳就先下载、看一眼再运行：
> `curl -fsSL --proto '=https' -o install.sh <上面的 URL> && less install.sh && bash install.sh`

也可以手动 clone 后跑 `setup-linux.sh`：

```bash
git clone -b linux --depth 1 https://github.com/W-L-Delta/llama-local-light-harness.git ~/llama-local \
  && bash ~/llama-local/scripts/setup-linux.sh
```

`setup-linux.sh` 会检测显卡（NVIDIA / AMD / Vulkan / CPU）→ 下载对应 llama.cpp 预编译包
（强制校验 SHA-256）→ 生成配置 → 安装 systemd 用户服务与桌面入口。

### 国内网络（GitHub 直连不通）

`gh-proxy.com` 已验证可用于本仓库的 clone/fetch 和 llama.cpp release 下载；备用镜像
`ghfast.top`（把下面命令里的域名换掉即可）。

```bash
# 全新安装：仓库走镜像
LLAMA_REPO="https://gh-proxy.com/https://github.com/W-L-Delta/llama-local-light-harness.git" \
  bash <(curl -fsSL --proto '=https' --tlsv1.2 \
    https://gh-proxy.com/https://raw.githubusercontent.com/W-L-Delta/llama-local-light-harness/linux/scripts/install-linux.sh)

# 已有安装：同步到最新的 push（不是 release）
cd ~/llama-local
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
cp -a "$tmp"/*/. ~/llama-local/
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

> `scripts/linux/` 只保留开发/自检用的三个脚本（`run.sh`、`06-check-server.sh`、`26-update-ui.sh`）；
> 日常只用 `setup-linux.sh`、`open-panel.sh` 和 `systemctl --user …` 管服务；
> `start-llama.sh` 只在没有 systemd 会话（SSH / 容器）或排障时用。

装完：

```bash
cd ~/llama-local
systemctl --user start tlh-server   # 起推理服务（安装时只 enable，不会自动启动）
./scripts/open-panel.sh             # 打开界面（会确保面板在跑）
systemctl --user status tlh-server  # 状态；换模型 / 改启动参数后 restart
```

> 服务由 systemd 用户单元 `tlh-server` 管着，**不要**再手动跑 `./scripts/start-llama.sh` 起服务：
> 两份进程会抢 8080，单元还会被 `Restart=on-failure` 拉回来。换模型用控制台的「应用并重启」，
> 或 `systemctl --user restart tlh-server`；脚本的 `--stop/--switch/--restart` 在单元 active 时
> 也已经改走 systemd。

Linux 上仍然保留：工具审批、信任等级、主题 / 聊天背景、Markdown / KaTeX、图片粘贴（浏览器能力）。
默认浏览器入口没有原生窗口外观（暗色标题栏、窗口尺寸记忆）；需要窗口可以手动跑可选 GTK 外壳
（`shell/tlh_shell.py`，先装 GTK3 / WebKit2 的 Python 依赖，具体排版以脚本内说明为准）。
