# 发布说明（维护者）

> 操作者只需要看 [INSTALL.md](INSTALL.md) 和 Release 页面；本文说明如何构建、校验和发布 v0.3.1 这一代的双平台源码包。

## 版本与资产命名

v0.3.0 起采用**双平台源码发布**：一个 GitHub Release tag 下只挂 Windows 与 Linux 两个源码包。
Windows 预编译外壳由后续 win-guided 分支版本单独处理，不混入本流程；也不再发布 `win-src` 资产。

沿用 v0.2.5 的约定：**一个 GitHub Release tag 下挂 Windows 和 Linux 两个版本**。
`v0.3.1`（main）是 Release tag；`v0.3.1-linux`（linux 分支）只作为源码出处 tag，不单独建 Release。

| Release tag | 分支 | 资产 | 内容 |
|---|---|---|---|
| `v0.3.1` | `main` | `TLH-v0.3.1-win.zip` | Windows 源码包：运行 `setup.ps1` 检查环境、准备依赖并编译外壳 |
| `v0.3.1`（源码来自 `v0.3.1-linux` tag） | `linux` | `TLH-v0.3.1-linux.zip` | Linux 安装源码包 |

- 两个 zip 的顶层目录都是 `llama-local-light-harness/`。
- 两个包都不带预编译 exe / DLL / 源码包以外的附加产物：Windows 仍需要 Python 3.10+、WebView2 Runtime 和 llama.cpp
  （llama.cpp 由 `setup.ps1` 下载或操作者自备）；Linux 包仍是带 `install-linux.sh` / `setup-linux.sh` /
  systemd 单元 / 桌面入口的安装源码包，依赖系统 Python 与 systemd。
- 示例图片只允许进仓库，**永远不进发布包**（体积考虑）。打包器会剥离 Markdown/HTML 图片嵌入并删除
  `docs/`、`screenshots/`、`examples/` 下的图片文件；运行期图标（`web/`、`chat-app/assets/`）保留。

## 构建（Windows，有构建环境）

在 Windows 的仓库根目录，先确认 main 的 HEAD 已打 `v0.3.1` tag，linux 分支已打 `v0.3.1-linux` tag。

```powershell
python scripts/release_build.py --release-tag v0.3.1 --linux-tag v0.3.1-linux
```

它会：

1. 用 `git archive` 打包 `v0.3.1`（main）为 `dist/TLH-v0.3.1-win.zip`；
2. 用 `git archive` 打包 `v0.3.1-linux`（linux）为 `dist/TLH-v0.3.1-linux.zip`；
3. 写出 `dist/TLH-v0.3.1-release-manifest.json`（两个资产的大小与 SHA-256）。

构建不需要编译 C# 外壳，也不会把当前工作树或 gitignore 的 exe/DLL 加进包。
`scripts/release_pack.py <tag> [--out-dir ...]` 仍可单独打任意 tag 的通用源码包。

## 发布前检查

- 两个分支的最终提交都推送，CI 两次均 success；
- `README.md` / `README.en.md` 版本说明已是当前版本；
- `pyproject.toml` 版本号与 tag 对应（`0.3.1`）；
- `git status` 只剩不入库的 `scripts/sync-linux-from-win.sh`；
- 本机完整测试通过，或已用最终提交的 CI 全量结果替代；
- 确认 `dist/` 里的新资产时间/校验和，旧 v0.2.x / 旧 v0.3.0 zip 不要误传；
- **发布说明先做 published 副本**：`docs/release-notes-v0.3.1.md` 里的 docs 链接是仓库内相对链接，
  直接 `--notes-file` 传到 GitHub Release 正文会按 Release 页面解析成 404。仓库里的历史 release notes
  保持原样不改；先复制一份临时副本（建议放 `dist/release-notes-v0.3.1-published.md`，属未入库构建产物），
  把相对 docs 链接替换成 GitHub main 绝对 URL（如
  `https://github.com/W-L-Delta/llama-local-light-harness/blob/main/docs/INSTALL.md`），确认副本里不再有
  `](INSTALL.md)` 这类相对链接，再用副本 `--notes-file`。
- 在 `v0.3.1` tag 上建**一个** Release，只挂两个资产（`v0.3.1-linux` 不单独建 Release）：

```powershell
# 生成 published 副本：4 个 docs 相对链接 → GitHub main 绝对 URL（也可用 sed/手动替换）
$notes = "dist/release-notes-v0.3.1-published.md"
(Get-Content docs/release-notes-v0.3.1.md -Raw) `
  -replace '\]\((INSTALL|CONFIG|TOOLS|USAGE)\.md\)', '](https://github.com/W-L-Delta/llama-local-light-harness/blob/main/docs/$1.md)' |
  Set-Content -Path $notes -Encoding UTF8

gh release create v0.3.1 dist/TLH-v0.3.1-win.zip dist/TLH-v0.3.1-linux.zip `
  --title "v0.3.1 — TL Harness v0.3.1" --notes-file $notes
```

发布后核对 Release 的资产名/大小/SHA-256，并确认 Release 页面没有混入示例图片或旧资产。发布记录与即时的 SHA-256
放进交接/发布记录即可（不入库）。

## 已知边界

- 项目目前没有代码签名证书；Windows 首次运行可能触发 SmartScreen，请用发布页给出的 SHA-256 核对。
- Linux 默认使用浏览器入口并依赖系统 Python、systemd `--user` 会话；可选 GTK 外壳仍需自备 GTK3 / WebKit2。
- 干净机安装需要人工冒烟；CI 覆盖测试、静态检查与 C# 编译，不等于安装器真机验收。
