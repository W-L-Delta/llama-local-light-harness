# ============================================================
#  TL Harness 一键安装
#
#  用法（在项目根目录）：
#     powershell -ExecutionPolicy Bypass -File setup.ps1
#     powershell -ExecutionPolicy Bypass -File setup.ps1 -Model D:\models\qwen3-8b-q4.gguf -VramGb 8
#
#  它会：
#     1. 检查环境（PowerShell / .NET 编译器 / 显卡）
#     2. 下载 llama.cpp 二进制（GitHub；查询/下载先直连再镜像，失败降级不中断）
#     3. 下载 WebView2 托管库（NuGet；获取失败降级，签名校验失败仍中止）
#     4. 编译 chat-app\tlh.exe 和 bin\windowless-runner.exe（保活启动器）
#     5. 生成 scripts\llama.conf.ini
#     6. 自检（二进制、配置、外壳、保活启动器）
# ============================================================

[CmdletBinding()]
param(
    # 你的模型文件（.gguf）；不给就留占位，之后自己改配置
    [string]$Model = "",
    # 显存大小（GB），用来选默认的 ngl / 上下文
    [int]$VramGb = 8,
    # 计算后端：auto（按显卡自动选 cuda/vulkan）、cuda（N 卡）、vulkan（通用）、
    # cpu（无显卡/兜底）、rocm（AMD；上游提供 Windows ROCm 包）
    [ValidateSet('auto', 'cuda', 'vulkan', 'cpu', 'rocm')]
    [string]$Backend = 'auto',
    # 下载加速前缀，可多个，用逗号分隔；空字符串表示直连
    [string]$Mirror = 'https://gh-proxy.com/,https://ghfast.top/',
    # 跳过分步（已有文件时用）
    [switch]$SkipDownload,
    [switch]$SkipBuild,
    # 只打印计划，不实际执行
    [switch]$DryRun,
    # 允许安装既没有仓库白名单、也没有 GitHub API digest 的包（默认拒绝）
    [switch]$AllowUnpinned
)

$ErrorActionPreference = 'Stop'
$fail = 0        # 各步骤累计的失败项；step 2 的下载降级也会记在这里
$Root = Split-Path $PSScriptRoot -Parent
if (-not (Test-Path (Join-Path $Root 'panel\app.py'))) {
    # 脚本被放在根目录时的情形
    if (Test-Path (Join-Path $PSScriptRoot 'panel\app.py')) { $Root = $PSScriptRoot }
    else { throw "找不到项目根目录（panel\app.py 不存在）。请把 setup.ps1 放在项目根目录运行。" }
}

function Say($msg, $color = 'Gray') { Write-Host $msg -ForegroundColor $color }
function Step($n, $msg) { Write-Host ""; Write-Host "[$n] $msg" -ForegroundColor Cyan }
$HashPin = Join-Path $Root 'scripts\llama-bin-hashes.txt'
# 资产选择规则（两端共用一份）：改 scripts/llama-assets.json，别在脚本里硬编码
$AssetsPath = Join-Path $Root 'scripts\llama-assets.json'

function Get-PinnedHash([string]$Name) {
    if (-not (Test-Path -LiteralPath $HashPin)) { return '' }
    foreach ($line in Get-Content -LiteralPath $HashPin -Encoding UTF8) {
        $t = $line.Trim()
        if (-not $t -or $t.StartsWith('#')) { continue }
        $parts = $t -split '\s+'
        if ($parts.Count -ge 2 -and $parts[0] -eq $Name) { return $parts[1].ToLowerInvariant() }
    }
    return ''
}

function Verify-Package([string]$Path, [string]$Name, [string]$Digest = '') {
    if (-not (Test-Path -LiteralPath $Path)) { throw "待校验的文件不存在：$Path" }
    $actual = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    $pin = Get-PinnedHash $Name
    if ($pin) {
        if ($actual -ne $pin) { throw "SHA-256 与仓库白名单不一致（白名单 $pin，实际 $actual）：$Name" }
        Ok "SHA-256 校验通过（仓库白名单，$Name）"
        return
    }
    # 仓库白名单目前只有 Linux 条目；Windows 用 GitHub API 返回的 digest 兜底，
    # 这样走第三方镜像下载的 Windows 包也能验完整性。
    $apiHash = ''
    if ($Digest -and $Digest -match '^sha256:([0-9a-fA-F]{64})$') { $apiHash = $matches[1].ToLowerInvariant() }
    if ($apiHash) {
        if ($actual -ne $apiHash) {
            throw "SHA-256 与 GitHub API 的 digest 不一致（API $apiHash，实际 $actual）：$Name"
        }
        Ok "SHA-256 校验通过（GitHub digest，$Name）"
        return
    }
    if (-not $AllowUnpinned) {
        throw ("既没有仓库白名单也没有 GitHub digest，拒绝安装未校验的包：$Name`n" +
               "  实际 sha256: $actual`n" +
               "  确认可信后：把这行加进 scripts\llama-bin-hashes.txt（$Name $actual），" +
               "或显式加 -AllowUnpinned 跳过校验")
    }
    Warn "白名单和 API digest 都没有，已按 -AllowUnpinned 跳过校验：$Name"
    Warn "  实际 sha256: $actual"
    Warn "  建议把这一行加进 scripts\llama-bin-hashes.txt：$Name $actual"
}

function Ok($msg) { Write-Host "    OK  $msg" -ForegroundColor Green }
function Warn($msg) { Write-Host "    !!  $msg" -ForegroundColor Yellow }
function Die($msg) { Write-Host "    XX  $msg" -ForegroundColor Red; exit 1 }

function Get-CudaVersion([string]$Name) {
    # 从资产名里取 CUDA 版本（如 llama-...-cuda-12.4-x64.zip / cudart-...-cuda-13.5-x64.zip）
    if ($Name -match 'cuda-([0-9]+(?:\.[0-9]+)*)') { return $matches[1] }
    return ''
}

function Select-LlamaRelease {
    # R-13 选版：按上游 release 顺序，取第一个「主包 + 同 CUDA 版本 cudart」都存在的成对版本；
    # 没有成对版本时退化为第一个主包（只装主包），由调用方明确告警。与 setup-linux.sh 同口径。
    param($Releases, [string]$Pattern, [string]$CudartPattern = '')
    $fallback = $null
    foreach ($r in $Releases) {
        $mains = @($r.assets | Where-Object { $_.name -match $Pattern })
        if ($mains.Count -eq 0) { continue }
        if (-not $fallback) { $fallback = [pscustomobject]@{ Release = $r; Package = $mains[0] } }
        if (-not $CudartPattern) {
            return [pscustomobject]@{ Release = $r; Package = $mains[0]; Cudart = $null; Paired = $false }
        }
        $auxes = @($r.assets | Where-Object { $_.name -match $CudartPattern })
        foreach ($m in $mains) {
            $mv = Get-CudaVersion $m.name
            if (-not $mv) { continue }
            $c = $auxes | Where-Object { (Get-CudaVersion $_.name) -eq $mv } | Select-Object -First 1
            if ($c) {
                return [pscustomobject]@{ Release = $r; Package = $m; Cudart = $c; Paired = $true }
            }
        }
    }
    if ($fallback) {
        return [pscustomobject]@{ Release = $fallback.Release; Package = $fallback.Package; Cudart = $null; Paired = $false }
    }
    return $null
}

function Invoke-WithMirror {
    param([string]$Url, [string]$OutFile, [string]$Label)
    $prefixes = @('')
    if ($Mirror) { $prefixes += ($Mirror -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }
    $lastErr = $null
    foreach ($p in $prefixes) {
        $try = if ($p) { $p.TrimEnd('/') + '/' + $Url } else { $Url }
        $tag = if ($p) { "镜像 $p" } else { "直连" }
        try {
            Say "    下载 $Label（$tag）…"
            if ($DryRun) { Ok "（dry-run 跳过）"; return $true }
            $sw = [System.Diagnostics.Stopwatch]::StartNew()
            Invoke-WebRequest -Uri $try -OutFile $OutFile -TimeoutSec 1800 -UseBasicParsing
            $mb = [math]::Round((Get-Item $OutFile).Length / 1MB, 1)
            Ok ("下载完成 {0} MB / {1:N0} 秒" -f $mb, $sw.Elapsed.TotalSeconds)
            return $true
        } catch {
            $lastErr = $_.Exception.Message
            Warn "失败：$lastErr"
            Remove-Item $OutFile -Force -ErrorAction SilentlyContinue
        }
    }
    # 抛异常而不是 Die：让 step 2 的 catch 能降级，继续装后面的外壳与面板
    throw "下载失败（所有源都不可用）：$lastErr"
}

# 查询类请求（GitHub release API / NuGet 索引）也要能走镜像：
# 和 Invoke-WithMirror 一样按「直连 → -Mirror 前缀」依次尝试，失败抛「查询失败…」，
# 由调用方决定降级（step 2 / step 3 都按网络/获取失败处理）。
function Invoke-MirrorQuery {
    param([string]$Url, [string]$Label, [int]$TimeoutSec = 60)
    $prefixes = @('')
    if ($Mirror) { $prefixes += ($Mirror -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }
    $lastErr = $null
    foreach ($p in $prefixes) {
        $try = if ($p) { $p.TrimEnd('/') + '/' + $Url } else { $Url }
        $tag = if ($p) { "镜像 $p" } else { "直连" }
        try {
            Say "    查询 $Label（$tag）…"
            $sw = [System.Diagnostics.Stopwatch]::StartNew()
            $resp = Invoke-RestMethod -Uri $try -Headers @{ 'User-Agent' = 'tlh-setup' } -TimeoutSec $TimeoutSec
            Ok ("查询完成（{0:N0} 秒）" -f $sw.Elapsed.TotalSeconds)
            return $resp
        } catch {
            $lastErr = $_.Exception.Message
            Warn "失败：$lastErr"
        }
    }
    throw "查询失败（所有源都不可用）：$lastErr"
}
# ------------------------------------------------------------ 1. 环境
Step 1 "检查环境"

$psv = $PSVersionTable.PSVersion
Ok "PowerShell $psv"

$py = Get-Command pythonw.exe -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command python.exe -ErrorAction SilentlyContinue }
if ($py) {
    Ok "Python：$($py.Source)"
} else {
    Warn "未找到 Python（面板需要 Python 3.10+）。装好后重新打开本安装脚本；否则界面无法启动。"
}

$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $csc)) { Die "找不到 csc.exe，需要 .NET Framework 4.x（Windows 自带）" }
Ok "C# 编译器就绪"

if (Test-Path 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}') {
    Ok "WebView2 运行时已安装"
} else {
    Warn "未检测到 WebView2 运行时；Win11 自带，Win10 需要装 Evergreen Runtime"
}

$hasNvidia = [bool](Get-Command nvidia-smi -ErrorAction SilentlyContinue)
if ($Backend -eq 'auto') { $Backend = if ($hasNvidia) { 'cuda' } else { 'vulkan' } }
Ok "计算后端：$Backend$(if ($hasNvidia) { '（检测到 NVIDIA 显卡）' } else { '' })"
if ($Backend -eq 'cuda' -and -not $hasNvidia) { Warn "选了 CUDA 但没找到 nvidia-smi，可能跑不起来；可改用 -Backend vulkan / -Backend cpu" }

# ------------------------------------------------------------ 2. llama.cpp
Step 2 "准备 llama.cpp 二进制"

$binDir = Join-Path $Root "bin\$Backend"
$serverExe = Join-Path $binDir 'llama-server.exe'
if (Test-Path $serverExe) {
    Ok "已存在：$serverExe"
} elseif ($SkipDownload) {
    Warn "指定了 -SkipDownload，跳过下载（此时缺 llama-server.exe）"
} else {
    # 下载/查询失败只降级、不中断：旧版直接 Die，网络不通时外壳和面板都装不上。
    # 只吞「查询/下载/版本缺失」这类网络错误；清单/正则错误与 SHA 校验失败仍然抛出去
    # （可能是被篡改或资产规则坏了），强度不可降级。
    try {
    # 注意：/releases/latest 有时指向没有二进制的版本（如 v1.0.0），
    # 所以按时间倒序列出，选第一个真正带 Windows 包的版本。
    if (-not (Test-Path $AssetsPath)) {
        Die "缺少 scripts\llama-assets.json（两个安装器共用的资产规则；请从仓库重新拷一份）"
    }
    # 必须显式 -Encoding UTF8：PS 5.1 默认按 ANSI 读，中文 note 会让 ConvertFrom-Json 直接失败
    $Assets = Get-Content -Raw -Encoding UTF8 -Path $AssetsPath | ConvertFrom-Json
    $api = [string]$Assets.api
    if (-not $api) { Die "资产清单里缺少 api（release 查询地址）" }
    $spec = $Assets.backends.win.$Backend
    if (-not $spec -or -not $spec.pattern) { Die "资产清单里没有 win/$Backend 的规则" }
    $pat = [string]$spec.pattern
    # 资产规则来自清单：正则写错/缺失是清单 bug（不可降级），先直接判死
    try { $null = [regex]$pat } catch { Die "资产清单里 win/$Backend 的正则不合法：$pat" }
    $cudartPat = ''
    if ($Backend -eq 'cuda') {
        $cudartPat = [string]$Assets.aux.cudart.pattern
        if (-not $cudartPat) { Die "资产清单里缺少 aux/cudart 的规则（Windows CUDA 需要运行库包）" }
        try { $null = [regex]$cudartPat } catch { Die "资产清单里 aux/cudart 的正则不合法：$cudartPat" }
    }
    $rel = $null; $pkg = $null; $cudart = $null
    if (-not $DryRun) {
        # 查询也走镜像 helper：直连失败自动换 -Mirror；查询失败抛「查询失败…」并在下面降级
        $releases = Invoke-MirrorQuery -Url $api -Label 'llama.cpp 版本列表'
        # R-13：按上游顺序取第一个「主包 + 同 CUDA 版本 cudart」成对的版本；
        # 没有成对时退化为第一个主包，下面明确告警（不拿错版本的 cudart 凑数）。
        $sel = Select-LlamaRelease -Releases $releases -Pattern $pat -CudartPattern $cudartPat
        if (-not $sel) { throw "近 30 个版本里都没有 Windows $Backend 包，试试 -Backend vulkan / -Backend cpu" }
        $rel = $sel.Release; $pkg = $sel.Package; $cudart = $sel.Cudart
    }
    if ($rel) {
        $ver = $rel.tag_name
        Say "    使用的版本：$ver（$($pkg.name)）"
        if ($Backend -eq 'cuda') {
            if ($cudart) {
                Say "    CUDA 运行库：$($cudart.name)（与主包同 CUDA 版本 $(Get-CudaVersion $pkg.name) 配对）"
            } else {
                Warn "没有找到与主包同 CUDA 版本的 cudart 运行库包（版本 $ver，主包 CUDA $(Get-CudaVersion $pkg.name)）；CUDA 后端可能缺 DLL"
            }
        }
        New-Item -ItemType Directory -Force -Path $binDir | Out-Null
        $tmp = Join-Path $env:TEMP $pkg.name
        Invoke-WithMirror -Url $pkg.browser_download_url -OutFile $tmp -Label $pkg.name | Out-Null
        if (-not $DryRun) {
            Say "    解压…"
            Verify-Package $tmp (Split-Path $tmp -Leaf) ([string]$pkg.digest)
Expand-Archive -Path $tmp -DestinationPath $binDir -Force
            Remove-Item $tmp -Force
        }
        if ($cudart) {
            $tmp2 = Join-Path $env:TEMP $cudart.name
            Invoke-WithMirror -Url $cudart.browser_download_url -OutFile $tmp2 -Label $cudart.name | Out-Null
            if (-not $DryRun) {
                Verify-Package $tmp2 (Split-Path $tmp2 -Leaf) ([string]$cudart.digest)
Expand-Archive -Path $tmp2 -DestinationPath $binDir -Force
                Remove-Item $tmp2 -Force
            }
        }
        Ok "解压到 bin\$Backend"
    } else {
        Say "    （dry-run：跳过实际下载）"
    }
    } catch {
        if ($_.Exception.Message -like '下载失败*' -or $_.Exception.Message -like '查询失败*' -or $_.Exception.Message -like '近 30 个版本*') {
            Warn $_.Exception.Message
            Warn "llama.cpp 没准备好：继续安装外壳与面板，联网后重跑 setup.ps1 补齐二进制"
            $fail++
        } else {
            throw
        }
    }
}

# ------------------------------------------------------------ 3. WebView2 库
Step 3 "准备 WebView2 托管库"

$wvDir = Join-Path $Root 'chat-app\lib'
# 编译外壳要 Core + WinForms 两个托管 DLL；运行时还要 WebView2Loader.dll。
# 三件套齐全才跳过下载，否则 build.ps1 会在找不到 WinForms.dll 时直接报错。
$wvFiles = @(
    'Microsoft.Web.WebView2.Core.dll',
    'Microsoft.Web.WebView2.WinForms.dll',
    'WebView2Loader.dll'
)
$needWv = $false
foreach ($n in $wvFiles) {
    if (-not (Test-Path (Join-Path $wvDir $n))) { $needWv = $true }
}
$wvReady = $false   # 三件套是否就绪：决定第 4 步能否编译 tlh.exe（不影响配置/保活）
if (-not $needWv) {
    Ok "已存在：chat-app\lib（三件套齐全）"
    $wvReady = $true
} elseif ($SkipDownload) {
    Warn "缺 WebView2 托管库但指定了 -SkipDownload，已跳过（编译会失败）"
} else {
    # 获取 WebView2（查询 / 下载 / 解压 / 布局变化）失败只降级：WebView2 拉不到时
    # 不应把配置、保活启动器这些离线可完成的部分一起拖死。签名校验失败仍是致命错误，
    # 用 Die（exit）直接退出，不经过下面的 catch（exit 不会被 catch 捕获）。
    try {
        $nuget = $env:TLH_NUGET_INDEX
        if (-not $nuget) { $nuget = 'https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/index.json' }
        Say "    查询 NuGet 版本…"
        $ver = if ($DryRun) { '1.0.0' } else {
            $idx = Invoke-MirrorQuery -Url $nuget -Label 'NuGet WebView2 版本'
            ($idx.versions | Where-Object { $_ -match '^\d+\.\d+\.\d+(\.\d+)?$' } | Select-Object -Last 1)
        }
        if (-not $ver) { throw "查询失败：NuGet 索引里没有可用的 WebView2 版本号" }
        Say "    版本：$ver"
        $nupkg = Join-Path $env:TEMP "webview2.$ver.zip"
        $url = "https://www.nuget.org/api/v2/package/Microsoft.Web.WebView2/$ver"
        Invoke-WithMirror -Url $url -OutFile $nupkg -Label "Microsoft.Web.WebView2 $ver" | Out-Null
        if (-not $DryRun) {
            $ex = Join-Path $env:TEMP "webview2.$ver"
            Remove-Item $ex -Recurse -Force -ErrorAction SilentlyContinue
            Expand-Archive -Path $nupkg -DestinationPath $ex -Force
            New-Item -ItemType Directory -Force -Path $wvDir | Out-Null
            # 包结构随版本变（net45 / net462 / lib_manual），按名字找更稳
            $coreDll = Get-ChildItem $ex -Recurse -Filter 'Microsoft.Web.WebView2.Core.dll' |
                       Where-Object { $_.FullName -match '\\lib\\(net4|netstandard)' } | Select-Object -First 1
            $formDll = Get-ChildItem $ex -Recurse -Filter 'Microsoft.Web.WebView2.WinForms.dll' |
                       Where-Object { $_.FullName -match '\\lib\\(net4|netstandard)' } | Select-Object -First 1
            $loader = Get-ChildItem $ex -Recurse -Filter 'WebView2Loader.dll' |
                      Where-Object { $_.FullName -match 'win-x64|native\\x64' } | Select-Object -First 1
            if (-not $coreDll -or -not $formDll) { throw "NuGet 包里没找到 WebView2 托管 DLL（版本布局变了？）" }
            # 完整性（审计 P2-10）：NuGet 包自己不带 Authenticode，但三个 DLL 都是微软签名的。
            # 走镜像下载时这一步能挡住被替换的包；哈希会随版本变，签名不会。
            # 签名失败必须致命：用 Die（exit）而不是 throw，避免被下面的 catch 降级吞掉。
            foreach ($item in @($coreDll, $formDll, $loader)) {
                if (-not $item) { continue }
                try { $sig = Get-AuthenticodeSignature -FilePath $item.FullName }
                catch { Die ("WebView2 签名校验失败：{0}（{1}）" -f $item.Name, $_.Exception.Message) }
                if ($sig.Status -ne 'Valid' -or -not ($sig.SignerCertificate.Subject -match 'Microsoft')) {
                    Die ("WebView2 签名校验失败：{0}（{1}）" -f $item.Name, $sig.Status)
                }
            }
            Copy-Item $coreDll.FullName $wvDir -Force
            Copy-Item $formDll.FullName $wvDir -Force
            if ($loader) { Copy-Item $loader.FullName $wvDir -Force } else { Warn "没找到 WebView2Loader.dll" }
            Remove-Item $nupkg, $ex -Recurse -Force -ErrorAction SilentlyContinue
            # 三件套齐全才算装好：缺任何一个，编译或运行都会在后面的步骤里踩坑
            foreach ($n in $wvFiles) {
                if (-not (Test-Path (Join-Path $wvDir $n))) { throw "WebView2 库不完整：缺 chat-app\lib\$n（见 chat-app\lib\README.md）" }
            }
        }
        $wvReady = $true
        Ok "已就位：chat-app\lib"
    } catch {
        Warn ("WebView2 托管库没准备好：" + $_.Exception.Message)
        Warn "继续安装配置与保活启动器（跳过编译 chat-app\tlh.exe）；联网后重跑 setup.ps1 补齐"
        $wvReady = $false
        $fail++
    }
}

# ------------------------------------------------------------ 4. 编译外壳
Step 4 "编译对话程序"

$exe = Join-Path $Root 'chat-app\tlh.exe'
if ($SkipBuild -or $DryRun -or (Test-Path $exe)) {
    if (Test-Path $exe) { Ok "已存在：chat-app\tlh.exe" } else { Say "    （跳过编译）" }
} elseif (-not $wvReady) {
    # WebView2 三件套缺失时 build.ps1 必然失败；跳过而不是 Die，让配置/保活继续。
    Warn "WebView2 托管库未就绪，跳过编译 chat-app\tlh.exe（修好后重跑 setup.ps1）"
} else {
    if (Get-Process tlh -ErrorAction SilentlyContinue) { Die "tlh.exe 正在运行，请先退出" }
    & (Join-Path $Root 'chat-app\build.ps1')
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $exe)) { Die "编译失败" }
    Ok "已编译：$exe"
}

# 保活任务的动作必须是 GUI 子系统的 windowless-runner.exe（否则每 3 分钟闪黑框）。
# csc 刚在上面确认过，这里顺手编译；失败只警告，最后提示里会说明保活不可用。
$runnerSrc = Join-Path $Root 'scripts\windowless-runner.cs'
$runnerExe = Join-Path $Root 'bin\windowless-runner.exe'
if (-not (Test-Path $runnerSrc)) {
    Warn "缺 scripts\windowless-runner.cs，跳过保活启动器编译"
} elseif (Test-Path $runnerExe) {
    Ok "已存在：bin\windowless-runner.exe"
} elseif ($DryRun) {
    Say "    （dry-run：将编译 bin\windowless-runner.exe）"
} elseif ($SkipBuild) {
    Warn "指定了 -SkipBuild，跳过 bin\windowless-runner.exe（保活任务需要它）"
} else {
    New-Item -ItemType Directory -Force -Path (Join-Path $Root 'bin') | Out-Null
    & $csc /nologo /target:winexe "/out:$runnerExe" $runnerSrc
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $runnerExe)) {
        Warn "编译 bin\windowless-runner.exe 失败（保活任务需要它；编译命令见 docs/INSTALL.md「常驻保活（可选）」）"
    } else {
        Ok "已编译：bin\windowless-runner.exe"
    }
}

# ------------------------------------------------------------ 5. 配置
Step 5 "生成配置文件"

$conf = Join-Path $Root 'scripts\llama.conf.ini'
$example = Join-Path $Root 'scripts\llama.conf.example.ini'
if (Test-Path $conf) {
    Ok "已存在，保留不动：scripts\llama.conf.ini"
} else {
    if (-not (Test-Path $example)) { Die "缺少 scripts\llama.conf.example.ini" }

    # 按显存给一组默认值
    if ($VramGb -le 6) { $ngl = 24; $ctx = 16384; $kv = 'q4_0' }
    elseif ($VramGb -le 8) { $ngl = 35; $ctx = 32768; $kv = 'q4_0' }
    elseif ($VramGb -le 12) { $ngl = 99; $ctx = 65536; $kv = 'q8_0' }
    else { $ngl = 999; $ctx = 131072; $kv = 'q8_0' }

    $modelRel = 'models\model-base.gguf'
    if ($Model) {
        if (-not (Test-Path $Model)) { Warn "模型文件不存在：$Model（先写进配置，稍后自己放）" }
        $modelRel = $Model
    }

    $ws = Join-Path $Root 'workspace'
    $lines = (Get-Content $example -Encoding UTF8)
    $section = ''
    $out = New-Object System.Collections.Generic.List[string]
    foreach ($line in $lines) {
        if ($line -match '^\s*\[([^\]]+)\]') { $section = $matches[1].ToLower() }
        $repl = switch -Regex ($line) {
            '^\s*model\s*='      { if ($section -eq 'model') { "model      = $modelRel" } else { $line } }
            '^\s*n_gpu_layers\s*=' { if ($section -eq 'gpu') { "n_gpu_layers = $ngl" } else { $line } }
            '^\s*ctx_size\s*='     { if ($section -eq 'gpu') { "ctx_size     = $ctx" } else { $line } }
            '^\s*cache_type_k\s*=' { if ($section -eq 'gpu') { "cache_type_k = $kv" } else { $line } }
            '^\s*cache_type_v\s*=' { if ($section -eq 'gpu') { "cache_type_v = $kv" } else { $line } }
            '^\s*workspace\s*='    { if ($section -eq 'tools') { "workspace  = $ws" } else { $line } }
            '^\s*backend\s*='      { if ($section -eq 'gpu') { "backend      = $Backend" } else { $line } }
            default                { $line }
        }
        $out.Add($repl)
    }
    $text = ($out -join "`r`n") + "`r`n"
    if ($DryRun) {
        Say ("    （dry-run：将写入 ngl={0}, ctx={1}, KV={2}, model={3}, backend={4}）" -f $ngl, $ctx, $kv, $modelRel, $Backend)
    } else {
        [System.IO.File]::WriteAllText($conf, $text, (New-Object System.Text.UTF8Encoding($false)))
        New-Item -ItemType Directory -Force -Path $ws | Out-Null
        Ok "已生成 scripts\llama.conf.ini（ngl=$ngl, ctx=$ctx, KV=$kv）"
    }
}

# ------------------------------------------------------------ 6. 自检
Step 6 "自检"

if (Test-Path $serverExe) {
    if (-not $DryRun) {
        # llama-server 把版本打到 stderr，走 cmd 避免 PowerShell 把它当错误。
        # 注意：不能把 cmd 的输出直接接 `Select-Object -First 1`——那会提前终止子进程，
        # $LASTEXITCODE 被改写成 -1，于是「明明打印了版本」也被判成起不来。
        # 先把完整输出和退出码接住，再取首行。
        $verOut = cmd /c "`"$serverExe`" --version 2>&1"
        $verCode = $LASTEXITCODE
        $v = @($verOut | Where-Object { $_ } | Select-Object -First 1)
        # 只看文件存不存在不够：缺 cudart/vulkan DLL 的 exe 也在，但 --version 会失败。
        if ($verCode -ne 0 -or -not ($v -match 'version')) {
            Warn "llama-server 起不来（exit $verCode）：$v"
            Warn "  多半是缺运行库：确认 bin/<backend> 下有 cudart*.dll / vulkan-1.dll（ROCm 后端还需 ROCm 运行库）；" +
                 "或改用其他后端重装（-Backend vulkan / -Backend cpu）"
            $fail++
        } else { Ok "llama-server：$v" }
    } else { Ok "llama-server.exe 已就位" }
} else { Warn "缺 llama-server.exe"; $fail++ }

if (Test-Path $exe) { Ok "tlh.exe 就绪" } else { Warn "缺 tlh.exe"; $fail++ }
if (Test-Path $conf) { Ok "配置文件就绪" } else { Warn "缺配置文件"; $fail++ }

# WebView2 三件套（编译要 Core + WinForms，运行时还要 Loader）
$wvMissing = @($wvFiles | Where-Object { -not (Test-Path (Join-Path $wvDir $_)) })
if ($wvMissing.Count -eq 0) {
    Ok "WebView2 托管库：三件套齐全"
} else {
    Warn ("WebView2 托管库不全，缺：" + ($wvMissing -join ', ')); $fail++
}
# 保活启动器不是主流程的硬依赖，缺了只提示（界面和推理服务不受影响）
if ($DryRun) {
    Say "    （dry-run：保活启动器尚未编译）"
} elseif (Test-Path $runnerExe) {
    Ok "保活启动器就绪：bin\windowless-runner.exe"
} else {
    Warn "缺 bin\windowless-runner.exe（后台保活任务需要它；见 docs/INSTALL.md「常驻保活（可选）」）"
}

$gguf = Get-ChildItem (Join-Path $Root 'models') -Filter *.gguf -ErrorAction SilentlyContinue | Select-Object -First 1
if ($gguf) { Ok ("模型：" + $gguf.Name + "（" + [math]::Round($gguf.Length/1GB,1) + " GB）") }
else { Warn "models\ 里还没有 .gguf，放一个进去再启动" }

Write-Host ""
if ($fail -eq 0) {
    Say "安装完成。" 'Green'
    Say ""
    Say "  启动服务：powershell -ExecutionPolicy Bypass -File scripts\start-llama.ps1"
    Say "  打开界面：.\chat-app\tlh.exe"
    if ($DryRun) {
        Say "  后台保活：setup 会编译 bin\windowless-runner.exe 后可用"
    } elseif (Test-Path $runnerExe) {
        Say "  后台保活：powershell -ExecutionPolicy Bypass -File scripts\register-keepalive.ps1"
    } else {
        Say "  后台保活：暂不可用（缺 bin\windowless-runner.exe，先按 docs/INSTALL.md「常驻保活（可选）」编译）" 'Yellow'
    }
} else {
    Say "还有 $fail 项没完成，按上面提示处理后重跑 setup.ps1。" 'Yellow'
}

# 降级不等于成功：让调用方（脚本/CI）能看出「装完了但还差东西」
if ($fail -gt 0) { exit 1 }
