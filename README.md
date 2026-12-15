# TL Harness

[简体中文](README.md) | [English](README.en.md)

> 全名 `llama-local-light-harness`，简称 **TL Harness**，空间紧张的地方写 **TLH**。
> Triple L 取自 **llama** / **local** / **light**。下文统一用简称。

因为LM studio体量太大，而llama.cpp的原生前端又不好用。所以我做了这个：一个轻量、开箱即用、又能深度调参的本地对话客户端。

Windows 上是原生窗口（WinForms + WebView2）；**Linux 上默认走浏览器入口**（`open-panel.sh` 打开 `127.0.0.1:8090/chat`），仓库里另带一个**可选的 GTK3 + WebKit2 外壳**（`shell/tlh_shell.py`，需要自己装 GTK/WebKit 依赖，不属于 setup 默认流程）。对话、控制台、工具审批、信任等级都是同一套面板和前端。Linux 版在 `linux` 分支，安装方式与 Windows 不同（`install-linux.sh` / `setup-linux.sh` + systemd 用户服务），详见下方「[Linux](#linuxlinux-分支)」一节。全部跑在本机，不需要账号，不连云端。

> 当前版本 **v0.3.0（开发中，尚未发布；最新发布版 v0.2.5）** · 面向**所有用 llama.cpp 本地跑 LLM 的用户**：单卡小显存、多卡大显存、MoE 都适用。
> v0.3.0：**控制面迁到面板**（prompt 组装、上下文裁剪、摘要、工具循环、流式解析、会话写入都在服务端；
> 浏览器只渲染事件）；新增无头 CLI（`python -m panel.cli`）、服务端审批/断线收尾、附件上传与图片 id 存储。
> v0.2.5：安全与数据完整性修复（审批策略不再被静默放大、停止按钮取消排队工具、SSRF 渲染兜底、`edit` 编码保护、多窗口会话冲突保护、推荐/显存估算修正、GTK 浮出空白修复）。
> v0.2.4：**默认外观改为白色主题 + 蓝色强调色**（旧版强调色语义一次性迁移）；每张模型卡可单独设显示名 / 头像 / 聊天背景 / 主题色 / 强调色（控制台「模型外观」）；浮出控制台的标题栏跟随主题色，切换界面语言时原生菜单与窗口标题同步；发版前审计修复（shell 超时、口令含中文、主题变量、工作区确认绕过等）；内部模块化重构（不改行为）。
> v0.2.3.1：界面语言（简体中文 / English，设置里切换，聊天 + 控制台）；中英文 README；后端 API 错误与工具回执英文化；控制台「调参参考」按本机硬件 / 当前模型动态生成；控制台显示修正。
> v0.2.3：工作区改成「总工作区 → 工作区 → 会话」三级；模型卡 / 用户头像；单轮回答 token 信息；设置 / 控制台浮出；单元测试 + API 冒烟。
> 模型怎么摆、上下文开多大、参数怎么调，都在控制台里能改、能测、能存；**每张模型卡一套参数**，切模型不用重调。
> 出厂默认值按 8 GB 单卡调过，其它配置点一次「一键推荐」即可按实际显存重算。

外观：默认 **白色主题 + 蓝色强调色**；每张模型卡可在控制台「模型外观」里单独配主题色 / 强调色 / 聊天背景 / 头像，
没配的回落「设置 → 默认主题色 / 默认强调色」。「恢复默认」回到白 + 蓝。

## 3 秒看懂

- **Windows 原生窗口；Linux 默认浏览器入口**（另带可选 GTK 外壳）：Windows 用 WinForms + WebView2；Linux 用浏览器打开 `127.0.0.1:8090/chat`，可选 GTK3 + WebKit2 外壳见 `shell/tlh_shell.py`（需手动装依赖，不是安装脚本默认入口）
- **对话 / 控制台双面板**：顶栏一键切换，可以把控制台**浮出成独立窗口**；用浏览器打开时则是普通网页（点「控制台」开新标签）
- **每张模型卡一套参数**：GPU 层数、上下文、KV 量化、Flash Attn、视觉、联网、工具上限、并发
- **llama.cpp 版本切换**：聊天页「设置」里可浏览 / 扫描 `llama-server` 可执行文件并保存重启；同时显示文件版本与运行版本（留空 = 按后端自动探测）
- **一键推荐**：读 GGUF 头 + 当前显存，单卡小显存 / 多卡 / MoE 都按实际预算算；问卷问完给一套建议参数，预览后只写这张卡
- **动态调参参考**：按本机 GPU / 显存、当前模型层数 / 量化 / 上下文 / KV / 并发实时生成建议，不再写死某台机器的经验值
- **界面语言**：设置里可切换 简体中文 / English；聊天页和控制台跟随，重启后保留
- 英文 UI 覆盖导航、设置、控制台、常用弹窗和后端 API 错误；技术日志、模型输出和部分动态技术文案仍保持原文
- **工具调用分三层**：卡片权限上限 → 会话权限 → 信任等级（问不问 / 每工具每轮自动调几次）
- **全本地**：面板和 llama-server 都只监听 `127.0.0.1`；联网是可选工具，默认可用但可整体关闭

## 功能

### 对话

- 左侧「总工作区 → 工作区 → 会话」三级：总工作区在设置里选，工作区是根下一级目录，会话属于工作区；首次使用强制选根，新建工作区自动建目录，会话可复制 / 移动到其他工作区
- 工作区 / 会话都能改名、删除；旧路径工作区可随时迁入当前总工作区
- 流式输出、思考过程折叠；Markdown、代码高亮、KaTeX 公式
- **每条回答底部有操作条**：复制 / 重新生成 / 删除本轮 / tokens / tok/s / 完成时间
- **代码块右上角「复制」**：复制的是代码原文，不带宽高和 markdown 标记
- **上下文占用环**：按会话独立记账，点一下弹明细（各段占用、剩余空间）
- 图片输入（需给这张卡配 mmproj 视觉投影）、文本 / 代码附件（按扩展名加语言标记）
- 旧历史自动摘要：上下文超过阈值时把早期对话压成要点（阈值在控制台 `[chat]` 调）
- 模型下拉列出**所有配置过的模型**：已载入的可以直接切；未载入的会提示先去控制台切换
- 会话与模型绑定：同一会话换模型会弹确认；服务端被动换模型时标题会提示「≠ 原用 xxx」
- 主题：每个模型卡单独配主题色 / 强调色 / 聊天背景 / 头像；没配就跟随设置里的「默认主题色 / 默认强调色」（默认白 + 蓝）

### 工具、权限与信任等级

模型可以调用这些工具（由面板执行，llama.cpp 本身不参与）：

| 类别 | 工具 | 最低权限 |
|---|---|---|
| 读 | `list` / `read` / `glob` / `grep` | 只读 |
| 写 | `write` / `edit` / `delete`（限工作区） | 可写 |
| 执行 | `shell` | 完全访问 |
| 联网 | `web_search` / `web_fetch` | 只读 |

**三层控制，从外到内**：

1. **卡片工具上限**（控制台按卡配 `tools_level`）：这张卡最多能用哪一档
2. **会话权限**（对话里 🔒）：这次会话允许到哪一档，只能 ≤ 卡片上限
3. **信任等级**（按卡配）：真正调用时**问不问、问多细、每个工具一条用户消息里最多自动调几次**

| 信任等级 | 默认询问方式 | 每工具每轮限额（示例） |
|---|---|---|
| 保守 | 每次都问（写 / 删 / 执行；读取不弹） | 最小：read 5、write 1、shell 0 |
| 标准 | 同类第一次问（写 / 删 / 执行） | read 15、write 4、shell 2 |
| 宽松 | 只问高危（执行命令 / 删除 / 工作区外写） | read 30、write 8、shell 5 |
| 自定义 | 每次 / 同类一次 / 只问高危 / 从不询问 四档任选；12 个工具逐个设限额 | `0` = 每次都问、`-1` = 不限（保存与选「从不询问」有二次确认） |

- **「从不询问」不等于不设防**：越界写 / 删除 / 执行命令（上面表格里的三类高危）仍会各确认一次；
  越界操作**每次都问**，且不受「始终允许」豁免——「始终允许」是按工具名记的，管不到路径。
- **每工具限额**（`panel/trust.py` 的 `TOOL_LIMITS`）：一条用户消息内每个工具最多自动调用几次；
  达到上限后**不熔断**，之后每次调用都走审批；总回合上限是 `[tools] max_rounds`
  （默认 50，夹到 1–999），用完后模型收到「回合数已用尽」并用已有信息作答
- 审批弹窗会显示风险等级、完整参数和当前信任等级；高风险操作标红
- 新建模型卡时按模型能力**自动判定**信任等级（看 GGUF 的 chat template 是否支持工具调用、
  模型家族、参数量），自动判定最多给到「标准」；手动改会弹确认
- 长文写作：`write` 支持 `append`，写入成功后正文会从上下文里移除，只留「路径 + 字数」

### 控制台

- **模型卡**：新增 / 删除；超过 6 张时默认折叠第 7 张起（可展开）；内置 `base` 可一键「转成普通卡」后成为空占位槽（不再参与启动）；显示大小、量化、ctx、ngl、是否运行中
- **模型参数**（按卡）：GPU 层数、上下文、线程/并发、KV 量化（K/V 分开）、Flash Attn、
  视觉投影、联网开关、`max_tokens`、采样参数、模型提示词
- **一键推荐**：问卷（用途 / 速度↔质量 / 每会话上下文 / 并发 / 是否允许溢出 / 视觉 / 联网 /
  工具上限，高级里还有 KV 与 `extra_args`）→ 预览表（当前 vs 建议，可逐项改）→ **只写这张卡**
  - 读 GGUF 头算真实 KV：层数、Q 头数、KV 头数、隐层、训练上下文、专家数
  - 可用显存 = 总显存 − 其它常驻实例占用 − 400 MB 余量
  - MoE 装不下显存时**自动勾上「专家放内存」**（`--cpu-moe`：专家在内存、注意力层全在 GPU），
    不用自己判断；整模型装得下就全上卡。想留几层专家在显卡上提速，把「层数」改成 `--n-cpu-moe` 的值
  - 速度优先用这张卡实测过的 tok/s，没有才按带宽粗估
- **模型信任等级**卡：四档 pill、实际询问策略/每工具限额、自动判定依据
- **服务状态**：GPU / 内存条、上下文、量化、PID、保活、下次检查；改完参数点「应用并重启」
- **对话测速**：给当前模型发一句话，测 tok/s 和耗时
- **运行日志**：err / server / guard 三个文件，自动刷新
- **常驻保活**：计划任务每 3 分钟检查一次，挂了自动拉起，全程不闪控制台窗口
- 改配置前自动备份 `llama.conf.ini` 到 `panel/backups/`（保留最近 20 份），随时可回滚

### 联网

`web_search` / `web_fetch` 都是面板用 Python 实现的，不需要额外依赖。

**搜索**按一条优先级链走，命中即返回：

1. **自建 SearXNG**：在控制台「联网」里填地址，零 key，最稳
2. **自定义 JSON 搜索接口**：URL 模板里的 `{q}` / `{n}` 会被替换；鉴权头写 ini 的 `custom_api_headers`
3. **垂类接口**：问题像是「百科 / 仓库 / 论文 / 技术新闻」时，先查 Wikipedia / GitHub / arXiv / Hacker News
4. **网页引擎**：Bing 为主、360 兜底，多引擎结果做清洗与相关性校验后融合

前两级留空时就只有第 4 级——和旧版行为一致。每个引擎有独立超时（`[web] timeout_<引擎>`，缺省用 `timeout`），
连续失败会冷却一段时间（`engine_fail_limit` / `engine_cooldown`），控制台「联网」卡显示每个引擎的成功次数与最后错误；
需要代理时打开「系统代理」。

**抓取**按下面的顺序降级，每一级失败都会写进结果里：

1. **站点接口**：B 站 / GitHub / 知乎走官方 JSON API（最稳）
2. **直连**：普通网页，正文够长就直接用
3. **PDF**：本地 `pdftotext`（装 poppler）抽前 30 页；没有就把 PDF 交给 Jina
4. **Jina Reader**：JS 重页面 / 风控页交给 `r.jina.ai` 转成正文（需要外网，可关）
5. **浏览器渲染**：调用系统 Edge / Chromium 无头渲染（`--dump-dom`）
6. **搜索摘要兜底**：全失败时用搜索结果摘要顶上，并标注「可能不完整」

带 SSRF 防护：只允许 http/https，解析后逐个 IP 拦内网 / 回环 / 链路本地地址；直连时**直接连到已校验的 IP**（Host/SNI 仍用原主机名）再发请求，重定向逐跳重新校验，避免 DNS 重绑定窗口。`[web] use_system_proxy = true` 时地址由代理解析，只做前置校验（见「隐私与安全」）。
控制台可开关渲染（关闭 / 自动 / 总是）、站点接口、Jina、搜索兜底。抓不到时会写清每一级失败原因。

### 多模型常驻（可选，吃显存）

控制台「加载的模型」右上角开关：打开后，勾了「常驻」的模型各自占一个端口跑一份 llama-server，
切模型直接换端口，不用重启、不用等加载。

- 端口从 `[pool] port_base`（默认 8081）分配，结果写进 `[pool] ports` 固定，增删模型不会让已跑的实例换端口
- 开常驻会自动停掉 8080 单实例腾显存；关掉会自动拉回来
- 开启前会估算显存/内存，缺哪项提示哪项；端口被占会返回占用者
- 「应用并重启」只重启当前模型那个实例；改 `threads` 这类全局项才重启全部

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

## 配置速查

`scripts/llama.conf.ini` 是唯一配置源：控制台与聊天页设置（llama.cpp 路径）写它，启动脚本读它。

| 段 | 作用 |
|---|---|
| `[models]` | 当前激活的模型卡 |
| `[model]` | 每个槽位对应的 GGUF 文件 |
| `[server]` | 端口、线程、`--jinja`、每个槽位的别名 |
| `[gpu]` | base 卡的参数（其它卡写自己的段） |
| `[llama]` | `server_exe`：指定 / 自动探测 llama-server 可执行文件 |
| `[vision]` | 视觉开关的默认值 |
| `[tools]` | 工具权限默认值、上限、默认工作区（会话未设置文件夹时） |
| `[web]` | 联网默认值、搜索链（SearXNG / 自定义接口 / 垂类 / 网页引擎）、渲染、Jina、代理、SSRF |
| `[pool]` | 多模型常驻 |
| `[chat]` | 历史摘要阈值 |
| `[sampling]` | 全局采样默认值 |
| `[<槽位名>]` | 这张卡自己的参数（覆盖全局默认） |

**按卡键**（base 卡写 `[gpu]`，其它卡写自己的段；没写就回落全局）：

| 键 | 说明 |
|---|---|
| `n_gpu_layers` / `ctx_size` | GPU 层数 / 上下文 |
| `cache_type_k` / `cache_type_v` | KV 量化（q8_0 更准，q4_0 更省显存） |
| `flash_attn` | Flash Attention |
| `parallel` | 并发槽（总上下文会被它平分） |
| `vision` | 这张卡开不开视觉（需配 `mmproj`） |
| `web` | 这张卡准不准联网（`[web] enabled` 只是默认值） |
| `tools_level` | 这张卡的工具权限**上限** |
| `trust` / `trust_ask` / `limit_<工具>` | 信任等级；后两者只在「自定义」档生效（`trust_ask` = always/kind/risk/never，`limit_shell` 等 12 个限额：0=每次都问、-1=不限） |
| `mmproj` | 视觉投影文件 |
| `max_tokens` / 采样参数 | 这张卡自己的默认值 |
| `extra_args` | 追加给 llama-server 的参数（如 `--n-cpu-moe 30`） |

> 启动脚本和面板都按「卡段优先、回落全局」读这些键。切换模型时读的就是目标卡自己的段。

## 快捷键

| 按键 | 行为 |
|---|---|
| `Enter` | 换行（在 `{}` / `[]` / `()` 中间按会展开并缩进） |
| `Ctrl+Enter` | 发送 |
| `Tab` | 插入 4 个空格 |
| `Esc` | 关闭弹窗 / 图片灯箱 |

输入框里输入 `{` `[` `(` 会自动补配对，退格会成对删除；点输入框左边的 `</>` 按钮
可以把选中文字包成代码块。

## 隐私与安全

### 安全模型（v0.3）

- **路径按真实落点判断**：工具路径会先 `resolve()` 再比工作区边界，符号链接指向外部同样算越界；越界确认框里显示的是真实目标路径，而不是你/模型写的相对路径。
- **只监听回环**：`127.0.0.1` / `::1` / `localhost`；`--host` 给非回环地址会拒绝启动（防 DNS rebinding）。
- **每个请求校验 Host 与 Origin**：非本机 Host / 跨源 Origin 一律 403；`/api/ping` 也一样。
- **默认没有口令**：单人本机够用；多人共用这台机器时请设 `[panel] token`（浏览器访问 `/?token=…` 引导一次，之后走 cookie）。没设时控制台提示一次。
- **工具权限三层隔离**：卡片上限 → 会话权限 → 信任等级；`read` 只读，`write` 限工作区，`full` 才能越界与执行 shell。
- **`full + 从不询问` 仅供受监督会话**：即使选「从不询问」，越界写 / 删除 / 执行命令仍各确认一次；越界操作每次确认，且不受「始终允许」豁免。
- **审批票据一次性**：绑定会话 + 工具 + 参数哈希 + 级别 + 卡片 + 工作区，只能核销一次、5 分钟过期、重启即失效；只存内存，满额时**拒绝新票而不是丢旧票**。
- **审计 fail-closed**：shell / 删除 / 工作区外写在执行前先写审计，写不进去就拒绝执行；`read` / `web` 不受影响，状态见 `/api/state.audit_warning`。
- **shell 审计记录命令原文**：明显凭据（`sk-`、`--token=`、Bearer、`PASSWORD=`）已脱敏，仍不要在命令里传敏感信息。
- **shell 白名单不是沙箱**：`[shell] allow_commands` 只按程序名过滤、`allow_cwd` 只限命令的工作目录；都不限制参数和命令里引用的路径；`python`、`git`、`sh` 等本身能执行任意代码的程序放进白名单≈放开执行（详见 `docs/CONFIG.md`）。
- **多窗口安全**：整包保存必须带 `baseUpdatedAt`，缺失返回 428、过期返回 409，不会悄悄覆盖另一个窗口的新会话。
- **500 只回错误号**：异常类型、路径、堆栈只进 `panel.log`，客户端拿到「内部错误（错误号 xxxx）」。


- 面板（8090）和 llama-server（8080）默认只监听 `127.0.0.1`，不接受外部连接
- 没有账号、没有云同步、没有遥测；会话文件存在本机 `panel/data/`
- 工具调用默认按权限+信任等级逐次确认；`shell` 只有「完全访问」档才能用。
  确认由**后端**判定并发一次性票据：绕过弹窗直接调执行接口会被拒绝，批准只对这一次调用有效
  （参数被改过也不执行），审计写 `panel/data/approval.log`
- 联网工具可整体关闭；抓取有 SSRF 防护（默认直连钉住已校验 IP、逐跳校验；走系统代理时只做前置校验）
- 页面带 CSP（`script-src 'self'`）：模型输出、网页内容或工具回显即使漏了转义，注入的脚本也不会执行；
  另带 `nosniff` / `no-referrer` / 收紧的 `Permissions-Policy`
- **截图分享**：控制台地址加 `?privacy=1`（`http://127.0.0.1:8090/?privacy=1`）会隐藏本机路径、
  显卡型号、显存/内存数值、进程号、生成速度、模型提示词

> 说明：审批弹窗和每工具限额是**对话页的流程控制**，不是安全边界；真正的能力边界是
> 卡片工具上限 + 会话权限（面板侧也会校验）。要防住恶意页面，请只在本机使用、不要对外开放面板端口。

## 目录结构

```
llama-local/
├── chat-app/            原生外壳（C# WinForms + WebView2）
│   ├── src/*.cs         按类拆开：Program / MainForm / ConsoleForm / Dwm / WindowMemory / DarkMenuRenderer
│   ├── build.ps1        编译 src/*.cs → tlh.exe
│   └── lib/             编译用的 WebView2 托管库（不入库）
├── panel/               控制台（Python 标准库，无第三方依赖）
│   ├── app.py           入口：路由分发（do_GET / do_POST）+ main()
│   ├── ctl.py           工具执行与白名单、信任等级、/api/state 汇总
│   ├── httpbase.py      输出、静态资源、回环 Host / 同源 Origin / 口令校验
│   ├── ops.py           应用参数、常驻重启、保活开关、测速
│   ├── tools.py         文件 / 联网工具与安全护栏
│   ├── core/            底层模块（jobrunner / keepalive / search / panelproc …）
│   ├── assets/ui/       控制台前端：render*.js / actions / recommend / trust / theme
│   ├── ui.html          控制台界面
│   └── start.cmd
├── web/                 对话前端（静态页）
│   ├── chat.html
│   ├── vendor/katex/    离线 KaTeX
│   └── skins/           默认模型图标（skins.json 只留默认项；背景图不入库）
├── scripts/
│   ├── start-llama.ps1  启动 / 切换 / 停止 / 保活检查
│   ├── register-keepalive.ps1
│   ├── llama.conf.example.ini
│   └── linux/           Linux 开发/自检脚本（run.sh、06-check-server.sh、26-update-ui.sh）
├── shell/               Linux 可选 GTK 外壳（双面板 + 浮出，需自行装依赖）
├── docs/                架构、配置说明
├── bin/                 llama.cpp 二进制（自行下载）
└── models/              GGUF 模型（自行放置）
```

## 测试

```bash
# Linux / macOS 上通常只有 python3
python3 -m unittest discover -s tests -v
# Windows 上一般用 python
python -m unittest discover -s tests -v
```

- **纯逻辑单测**：GGUF 头解析、一键推荐（KV / 显存预算 / 卸载 / tps）、路径与越界、配置读写、模型槽位与命名、信任策略、头像存储、用户资料不进入上下文
- **API 冒烟**：自动起一个临时面板（随机端口 + 临时 conf/data），检查静态页、`state` / `tools` / `skins` / `sessions`、`fs/mkdir` / `fs/move`、已删除的 `tools/exec` 返回 404、未知路由 404；不动真实会话
- 只依赖 Python 标准库，不需要 pytest、外网或模型文件；部分测试会起**本地回环**服务、短暂子进程（最长 30 秒）和硬件探测桩——都是本机行为，不访问外网（审计 P2-15 后如实描述）

## 已知限制

- 出厂默认值按 8 GB 单卡调过；多卡 / 大显存 / MoE 建议用「一键推荐」按实际显存重算，不要直接套默认值
- 文件工具的 `edit` 只接受 UTF-8（可带 BOM）；GBK / ANSI 文件请先转成 UTF-8，避免整篇被重编码
- 小模型（7B 以下）工具调用经常调不对，信任等级可以调保守一点
- 没配 SearXNG / 自定义接口时，联网搜索走 Bing / 360 的公开页面，会间歇性返回无关结果（已做相关性校验和换词重试）；自建 SearXNG 最稳
- 渲染网页依赖本机 Edge / chromium；没装也能用，只是 JS 重的页面抓不到正文
- Windows 外壳依赖 WebView2 运行时（Win10/11 一般自带，setup 会检查）
- Linux 默认是浏览器入口，没有原生窗口；可选 GTK 外壳需要自己装 GTK3 / WebKit2 依赖（安装脚本不处理）

## 关于本仓库

仓库里**只有源代码与文档**：不含模型权重、llama.cpp 二进制、聊天记录，也不含任何个人信息。
配置用 `scripts/llama.conf.example.ini` 模板，路径与模型名都是占位值。

## 外观与素材

默认外观是**白色主题 + 蓝色强调色**（新用户未设置时，以及设置里点「恢复默认」）：

- 每个模型卡可以在控制台「模型外观」里单独配主题色 / 强调色 / 聊天背景 / 头像；没配的模型卡回落「设置 → 默认主题色 / 默认强调色」
- 仓库**不自带聊天背景图**；背景图由用户在模型卡里上传，存在本机 `panel/data`，不进仓库
- 界面图标：默认模型图标为仓库自带的 `web/skins/icons/default.png`；用户头像 / 模型头像均可自行更换

> 早期版本内置的三套皮肤（含 Qwen / DeepSeek 背景图）已移除，需要可从 git 历史里取回；如涉及版权请联系作者删除。

## License

[MIT](LICENSE)
