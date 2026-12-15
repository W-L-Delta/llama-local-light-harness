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
    "win":   { "cuda": { "pattern": "...", "aux": "cudart" }, "vulkan": {...}, "rocm": {...}, "cpu": {...} },
    "linux": { "cuda": {...}, "vulkan": {...}, "rocm": {...}, "cpu": {...} }
  },
  "aux": {
    "cudart": { "pattern": "..." },        // Windows + CUDA 的额外运行库包
    "cudart_linux": { "pattern": "..." }   // Linux + CUDA 的额外运行库包
  }
}
```

- `pattern` 是**正则**，直接匹配 release 资产名（两个脚本都按正规则用）
- 支持的后端：Windows `cuda` / `vulkan` / `cpu` / `rocm`（`setup.ps1 -Backend`；`auto` 仍按 NVIDIA 在 `cuda` / `vulkan` 间自动选）；Linux `cuda` / `vulkan` / `rocm` / `cpu`
- 新增后端：改这份 JSON；Windows 端还要同步 `setup.ps1` 的 `-Backend` `ValidateSet`（否则参数校验会拒绝）
- 读取方式：PowerShell `ConvertFrom-Json`；bash 走 `python3`（安装器本来就依赖 python3）

## 两个安装器必须一致的步骤

| 步骤 | 内容 |
|---|---|
| 1 | 依赖检查（PowerShell 版本 / curl / python3） |
| 2 | 按 `llama-assets.json` 选版本与资产 → 下载 → **校验**（Windows：命中 `llama-bin-hashes.txt` 的 pin 优先，否则用 `assets[].digest`；Linux：API digest 与同名 pin 同时校验；都缺则 fail closed）→ 解包到 `bin/<backend>/`；CUDA 的 `cudart` 运行库包同样校验 |
| 3 | 写配置（`scripts/llama.conf.ini`，已存在则保留用户改动） |
| 4 | 注册后台服务（Windows：计划任务；Linux：systemd 单元）——**平台专属，不共享代码** |
| 5 | 自检（`llama-server` 能否起来、端口是否监听） |

**失败降级的约定（2026-12）**：第 2 步拿不到 llama.cpp（查询 / 下载 / 版本缺失）时**不得中断整个安装**。

- 打印清楚原因后继续第 3～5 步，把配置、systemd 单元 / 计划任务、桌面入口 / 快捷方式装好；
- 结束时汇总「还缺 llama.cpp 二进制」，并以**非零退出码**收尾（脚本和 CI 都能看出来）；
- 已有二进制时用 `--skip-download`（Linux）/ `-SkipDownload`（Windows）显式跳过；
- Windows 的 release API 与 NuGet 索引查询、以及两类下载都按「直连 → `-Mirror` 前缀」依次尝试；NuGet 索引地址可用 `TLH_NUGET_INDEX` 覆盖；
- Windows 第 3 步取 WebView2 托管库（NuGet 查询 / 下载 / 解压失败）时同样降级：warn + 记失败，标记 WebView2 未就绪并跳过 `tlh.exe` 编译，继续写配置与编译保活启动器，末尾非零退出；
- 唯一例外：**完整性校验失败不降级**——SHA-256 校验失败不会安装该包，也不会静默成功
  （Linux 当前跳过二进制、继续其余步骤并以 exit 2 收尾，见 R-12）；WebView2 DLL 签名失败立即中止；
  两种情况都不会继续信任该包。

校验规则（默认 **fail closed**；两端优先级不同）：主包与 cudart 都使用 GitHub release JSON 的
`assets[].digest`。Windows 若同名条目在 `llama-bin-hashes.txt` 有 pin，则 **pin 优先**、命中即返回；
没有 pin 时用 API digest。Linux 若同名 pin 与 API digest 同时存在，则 **两者都要匹配**
（交叉校验）；API digest 缺失时用 pin 兜底；**两者都没有时中止/拒绝安装**
（走镜像/离线兜底时这正是最危险的场景），确认可信后显式用 `--allow-unpinned`（Linux）/
`-AllowUnpinned`（Windows）跳过并会打印实际 sha256。
cudart 的 URL 与 digest 取自与主包**同一次 release JSON**（Windows 取同一 release 的资产列表；
Linux 在同一 release 的 assets 里选，不会拿别的版本的 cudart 来配）。
`llama-bin-hashes.txt` 目前保留 b12681 两条：在 Windows 作为优先 pin，在 Linux 作为交叉校验 / 离线兜底；
新版本用 API digest，无需先写表。
WebView2 的三个 DLL 额外做 Authenticode 签名校验（NuGet 包本身没有签名）。

## 平台专属部分（不打算合并）

- Windows：拉 WebView2 托管库（DLL 做 Authenticode 验签）、用 `csc.exe` 编译 `tlh.exe`、注册计划任务
- Linux：探测 `nvidia-smi` / `lspci` / Vulkan、注册 systemd 单元、装桌面入口

这些没有共同语义，强行抽公共层只会更难读。
