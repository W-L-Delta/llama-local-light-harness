# 安装契约（Windows / Linux 共用）

> 两个发行包**仍然分开**：Windows 包（`TLH-vX.Y.Z.zip`）不带 Linux 脚本，
> Linux 包（`...-linux.zip`）带 `setup-linux.sh` / systemd 单元 / 桌面入口。
> 这份文档约束的是**两个安装器的行为约定**，不是打包方式。

## 为什么需要这份契约

`setup.ps1` 和 `scripts/setup-linux.sh` 是两套实现（PowerShell / bash），
但**它们要做同一件事**。以前两边各自硬编码「怎么在 GitHub release 里挑包」，
已经漂移过一次（per_page 30 vs 15、后端枚举不同）。所以：

- **能共享的数据只有一份**：`scripts/llama-assets.json`
- 两边都不许再写死资产名正则

## 共享数据：`scripts/llama-assets.json`

```jsonc
{
  "api": "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=30",
  "backends": {
    "win":   { "cuda": { "pattern": "...", "aux": "cudart" }, "vulkan": { "pattern": "..." } },
    "linux": { "cuda": {...}, "vulkan": {...}, "rocm": {...}, "cpu": {...} }
  },
  "aux": { "cudart": { "pattern": "..." } },   // Windows + CUDA 的额外运行库包
  "defaults": { "win": "vulkan", "linux": "cpu" }
}
```

- `pattern` 是**正则**，直接匹配 release 资产名（两个脚本都按正规则用）
- 新增后端：只改这份 JSON，两端同时生效
- 读取方式：PowerShell `ConvertFrom-Json`；bash 走 `python3`（安装器本来就依赖 python3）

## 两个安装器必须一致的步骤

| 步骤 | 内容 |
|---|---|
| 1 | 依赖检查（PowerShell 版本 / curl / python3） |
| 2 | 按 `llama-assets.json` 选版本与资产 → 下载 → **校验**（GitHub digest 优先，其次 `scripts/llama-bin-hashes.txt`）→ 解包到 `bin/<backend>/` |
| 3 | 写配置（`scripts/llama.conf.ini`，已存在则保留用户改动） |
| 4 | 注册后台服务（Windows：计划任务；Linux：systemd 单元）——**平台专属，不共享代码** |
| 5 | 自检（`llama-server` 能否起来、端口是否监听） |

**失败降级的约定（2026-12）**：第 2 步拿不到 llama.cpp 时**不得中断整个安装**。

- 打印清楚原因后继续第 3～5 步，把配置、systemd 单元 / 计划任务、桌面入口 / 快捷方式装好；
- 结束时汇总「还缺 llama.cpp 二进制」，并以**非零退出码**收尾（脚本和 CI 都能看出来）；
- 已有二进制时用 `--skip-download`（Linux）/ `-SkipDownload`（Windows）显式跳过；
- 唯一例外：**SHA-256 校验失败仍然立即中止**——那可能是被篡改的包，不降级。

校验规则（两端一致，默认 **fail closed**）：下载下来的包若在 `llama-bin-hashes.txt`
里有 pin、或 GitHub API 给了 digest，就必须匹配，否则立即中止；
**两者都没有时同样中止**（走镜像/离线兜底时这正是最危险的场景），
确认可信后显式用 `--allow-unpinned`（Linux）/ `-AllowUnpinned`（Windows）跳过并会打印实际 sha256。
WebView2 的三个 DLL 额外做 Authenticode 签名校验（NuGet 包本身没有签名）。

## 平台专属部分（不打算合并）

- Windows：拉 WebView2 运行时、用 `csc.exe` 编译 `tlh.exe`、注册计划任务
- Linux：探测 `nvidia-smi` / `lspci` / Vulkan、注册 systemd 单元、装桌面入口

这些没有共同语义，强行抽公共层只会更难读。
