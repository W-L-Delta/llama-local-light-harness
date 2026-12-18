# 发布说明（维护者）

> 用户只需要看 [INSTALL.md](INSTALL.md) 和 Release 页面；本文说明如何构建、校验和发布 v0.3.0 这一代的混合资产。

## 版本与资产命名

v0.3.0 采用**混合发布**：同一版本保留源码包，同时提供 Windows 的预编译外壳包。

沿用 v0.2.5 的约定：**一个 GitHub Release tag 下挂 Windows 和 Linux 两个版本**。
`v0.3.0`（main）是 Release tag；`v0.3.0-linux`（linux 分支）只作为源码出处 tag，不单独建 Release。

| Release tag | 分支 | 资产 | 内容 |
|---|---|---|---|
| `v0.3.0` | `main` | `TLH-v0.3.0-win.zip` | Windows 预编译外壳包 |
| `v0.3.0` | `main` | `TLH-v0.3.0-win-src.zip` | Windows 源码包 |
| `v0.3.0`（源码来自 `v0.3.0-linux` tag） | `linux` | `TLH-v0.3.0-linux.zip` | Linux 安装源码包 |

- Windows 预编译包 = tag 的完整源码 + 不跟踪的构建产物：`chat-app/tlh.exe`、WebView2 托管 DLL 三件套
  （`chat-app/` 与 `chat-app/lib/` 各一份）、`bin/windowless-runner.exe`。**仍需要** Python 3.10+、WebView2 Runtime，
  llama.cpp 仍由 `setup.ps1` 下载或用户自备；模型权重永不打包。
- Linux 包没有可编译主程序，仍是带 `install-linux.sh` / `setup-linux.sh` / systemd 单元 / 桌面入口的安装源码包，
  依赖系统 Python 与 systemd。
- 示例图片只允许进仓库，**永远不进发布包**（体积考虑）。打包器会剥离 Markdown/HTML 图片嵌入并删除
  `docs/`、`screenshots/`、`examples/` 下的图片文件；运行期图标（`web/`、`chat-app/assets/`）保留。

## 构建（Windows，有构建环境）

在 Windows 的仓库根目录，先确认 main 的 HEAD 已打 `v0.3.0` tag，linux 分支已打 `v0.3.0-linux` tag。
`chat-app/lib` 需要已有 WebView2 三件套（首次由 `setup.ps1` 准备），也可以从已安装目录复制。

```powershell
python scripts/release_build.py --build-win-shell
```

它会：

1. 编译 `chat-app/tlh.exe`（`chat-app/build.ps1`）与 `bin/windowless-runner.exe`；
2. 用 `git archive` 打包 `v0.3.0`（main）与 `v0.3.0-linux`（linux）两个 tag（不是脏工作区）；
3. 生成 `dist/TLH-v0.3.0-win.zip`、`dist/TLH-v0.3.0-win-src.zip`、`dist/TLH-v0.3.0-linux.zip`；
4. 写出 `dist/TLH-v0.3.0-release-manifest.json`（大小与 SHA-256）。

只打源码包或在 Linux 上操作：

```bash
python3 scripts/release_build.py --no-win-prebuilt
```

也可单独用 `scripts/release_pack.py <tag> [<tag> ...]` 打源码包（`TLH-<tag>.zip`）。

## 发布前检查

- 两个分支的最终提交都推送，CI 两次均 `8/8 success`；
- `README.md` / `README.en.md` 版本说明已从「开发中」改为当前版本；
- `pyproject.toml` 版本号与 tag 对应（`0.3.0`）；
- `git status` 只剩不入库的 `scripts/sync-linux-from-win.sh`；
- 本机完整测试通过，或已用最终提交的 CI 全量结果替代；
- 确认 `dist/` 里的新资产时间/校验和，旧 v0.2.x zip 不要误传；
- 在 `v0.3.0` tag 上建**一个** Release，挂上三个资产（与 v0.2.5 相同；`v0.3.0-linux` 不单独建 Release）：

```bash
gh release create v0.3.0 dist/TLH-v0.3.0-win.zip dist/TLH-v0.3.0-win-src.zip dist/TLH-v0.3.0-linux.zip \
  --title "v0.3.0 — TL Harness v0.3.0" --notes-file docs/release-notes-v0.3.0.md
```

发布后核对 Release 的资产名/大小/SHA-256，并确认 Release 页面没有混入示例图片。发布记录与即时的 SHA-256
放进交接/发布记录即可（不入库）。

## 已知边界

- 项目目前没有代码签名证书；Windows 首次运行可能触发 SmartScreen，请用发布页给出的 SHA-256 核对。
- Linux 默认使用浏览器入口并依赖系统 Python、systemd 用户会话；可选 GTK 外壳仍需自备 GTK3 / WebKit2。
- 干净机安装需要人工冒烟；CI 覆盖测试、静态检查与 C# 编译，不等于安装器真机验收。
