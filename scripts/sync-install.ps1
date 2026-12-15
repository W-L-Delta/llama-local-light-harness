# sync-install.ps1 —— 把仓库的开发更新「只复制」到本地安装目录（默认 D:\llama.cpp）
#
# 为什么单独一个脚本：手工 robocopy 容易把 panel\data、models、bin 甚至 conf 覆盖掉。
# 这里显式排除运行时数据，只同步代码/文档/测试；不删除目标里多出来的文件；
# 默认先跑 -DryRun 看清单，确认后再落地（用户要求：开发更新要同步到本地实机）。
# 绝不覆盖：models/bin/logs/panel/data/panel/backups/scripts/llama.conf*.ini、
#           chat-app/lib/（第三方 WebView2 库）、chat-app 根 WebView2 DLL、*.log 与轮转日志、
#           scripts/sync-linux-from-win.sh（本机未跟踪脚本，不入库也不同步）。
# 有文件复制失败时以退出码 1 结束（避免“半套更新”被当成功）。
#
#   .\scripts\sync-install.ps1            # 只报告将发生的变化
#   .\scripts\sync-install.ps1 -Apply     # 真正复制
#   .\scripts\sync-install.ps1 -Apply -Target D:\other
param(
    [switch]$Apply,
    [string]$Target = 'D:\llama.cpp',
    [string]$Source = (Split-Path -Parent $PSScriptRoot),
    # 覆盖前把目标里的旧文件备份到这个目录（默认按时间戳新建，放在临时区，不污染两棵树）。
    # 传 -NoBackup 可以关掉；备份只在 -Apply 时发生。
    [string]$BackupDir = '',
    [switch]$NoBackup
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path (Join-Path $Target 'panel'))) { throw "目标不像 TLH 安装目录（缺 panel）：$Target" }
if (-not (Test-Path (Join-Path $Source 'panel'))) { throw "源不像仓库（缺 panel）：$Source" }
# 规范化成长路径：GitHub Windows runner 的 TEMP 是 8.3 短路径（RUNNER~1），
# 而 Get-ChildItem 返回长路径；若直接按 $Source.Length 截相对路径会错位（R-14 CI）。
$Source = (Get-Item -LiteralPath $Source).FullName.TrimEnd('\')
$Target = (Get-Item -LiteralPath $Target).FullName.TrimEnd('\')

function Get-Sha256([string]$Path) {
    # 不依赖 Get-FileHash：GitHub Windows runner 上该 cmdlet 曾不可用（R-14 CI）；
    # 直接走 .NET SHA256，Windows PowerShell 5.1 / .NET Framework 4.x 都可用。
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $stream = [System.IO.File]::OpenRead($Path)
    try {
        $bytes = $sha.ComputeHash($stream)
        return ([System.BitConverter]::ToString($bytes) -replace '-', '').ToLowerInvariant()
    } finally {
        $stream.Dispose()
        $sha.Dispose()
    }
}

$roots = @('panel', 'web', 'chat-app', 'scripts', 'docs', 'tests', 'shell', '.github')
$single = @('setup.ps1', 'README.md', 'README.en.md', 'pyproject.toml', '.gitignore',
            '.gitattributes', 'LICENSE')
# 运行时数据/第三方二进制：绝不同步（R-14）
# 单段名（bin/models/...）任意层级都排除；带路径的（chat-app/lib）按相对路径前缀排除。
$skipDirs = @('bin', 'models', 'logs', 'data', 'backups', '__pycache__', '.git',
              '.ruff_cache', '.pytest_cache', 'node_modules', 'chat-app/lib')
# *.log 之外还要排轮转日志（panel.log.1 / panel.log.2 / panel.log.gz），
# 以前 *.log 匹配不到 panel.log.1，dev 轮转日志曾覆盖 live（BV-01）。
# chat-app 根目录的三个 WebView2 DLL 由 setup.ps1/build.ps1 产生，不是源码。
$skipFiles = @('llama.conf.ini', 'llama.conf.local.ini', '*.log', '*.log.*',
               'minijson-tests.exe', 'sync-linux-from-win.sh',
               'Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.WinForms.dll',
               'WebView2Loader.dll')

function Get-Files($root) {
    $base = Join-Path $Source $root
    if (-not (Test-Path $base)) { return @() }
    if (Test-Path -PathType Leaf -LiteralPath $base) { return @(Get-Item -LiteralPath $base) }
    return @(Get-ChildItem -LiteralPath $base -Recurse -File -ErrorAction SilentlyContinue)
}

$plan = New-Object System.Collections.Generic.List[object]
foreach ($root in $roots + $single) {
    foreach ($f in Get-Files $root) {
        $rel = $f.FullName.Substring($Source.Length).TrimStart('\')
        $relNorm = $rel -replace '/', '\'
        $parts = $relNorm -split '\\'
        $skip = $false
        foreach ($p in $parts[0..([Math]::Max(0, $parts.Count - 2))]) {
            if ($skipDirs -contains $p) { $skip = $true }
        }
        foreach ($d in $skipDirs) {
            if ($d -match '[\\/]') {
                $prefix = $d -replace '/', '\'
                if ($relNorm -eq $prefix -or $relNorm.StartsWith($prefix + '\')) { $skip = $true }
            }
        }
        foreach ($pat in $skipFiles) { if ($f.Name -like $pat) { $skip = $true } }
        if ($skip) { continue }
        $dest = Join-Path $Target $rel
        $state = 'new'
        if (Test-Path -LiteralPath $dest) {
            $state = if ((Get-Sha256 $f.FullName) -eq (Get-Sha256 $dest)) { 'same' } else { 'update' }
        }
        $plan.Add([pscustomobject]@{ Rel = $rel; Src = $f.FullName; Dest = $dest; State = $state })
    }
}

$counts = $plan | Group-Object State | ForEach-Object { "{0}={1}" -f $_.Name, $_.Count }
Write-Host ("源   : " + $Source)
Write-Host ("目标 : " + $Target)
Write-Host ("文件 : " + $plan.Count + "  (" + ($counts -join ', ') + ")")

$changed = @($plan | Where-Object { $_.State -ne 'same' })
if (-not $Apply) {
    $changed | Select-Object -First 15 | ForEach-Object { "  {0,-7} {1}" -f $_.State, $_.Rel }
    if ($changed.Count -gt 15) { "  ... 其余 " + ($changed.Count - 15) + " 个" }
    Write-Host "（未写入；确认后加 -Apply）" -ForegroundColor Yellow
    exit 0
}

$tlh = Get-Process tlh -ErrorAction SilentlyContinue | Where-Object {
    try { $_.Path -eq (Join-Path $Target 'chat-app\tlh.exe') } catch { $false }
}
if ($tlh) { Write-Host "提示：目标 tlh.exe 正在运行，外壳文件会跳过（退出后再同步一次）" -ForegroundColor Yellow }

$copied = 0; $failed = 0
if (-not $NoBackup) {
    if (-not $BackupDir) {
        $BackupDir = Join-Path $env:TEMP ('tlh-sync-backup-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
    }
    New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
    Write-Host ("备份目录: " + $BackupDir) -ForegroundColor Cyan
}
$backedUp = 0
foreach ($item in $changed) {
    if ($item.Rel -like 'chat-app\tlh.exe' -and $tlh) { continue }
    try {
        $dir = Split-Path -Parent $item.Dest
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
        # 覆盖前先留一份旧的：同步出错时能立刻对照/回滚
        if ((-not $NoBackup) -and (Test-Path -LiteralPath $item.Dest)) {
            $bk = Join-Path $BackupDir $item.Rel
            $bkDir = Split-Path -Parent $bk
            if (-not (Test-Path -LiteralPath $bkDir)) { New-Item -ItemType Directory -Force -Path $bkDir | Out-Null }
            Copy-Item -LiteralPath $item.Dest -Destination $bk -Force
            $backedUp++
        }
        Copy-Item -LiteralPath $item.Src -Destination $item.Dest -Force
        $copied++
    } catch {
        $failed++
        Write-Host ("  失败: " + $item.Rel + " -> " + $_.Exception.Message) -ForegroundColor Red
    }
}
Write-Host ("已复制: " + $copied + "，失败: " + $failed + "，备份: " + $backedUp) -ForegroundColor Green
if (-not $NoBackup) { Write-Host ("回滚：把备份目录里的文件按相对路径拷回 " + $Target) -ForegroundColor Cyan }
if ($failed -gt 0) {
    # R-14：复制失败不能静默 exit 0——半套更新必须让调用方/操作者从退出码看出来。
    Write-Host ("同步未完成：有 " + $failed + " 个文件复制失败（按上面的失败列表处理后重跑；退出码 1）") -ForegroundColor Red
    exit 1
}
Write-Host "下一步：重启面板（open-panel / setup 安装的快捷方式）。在跑的 llama-server 仍是旧进程，重启后才用新启动参数。" -ForegroundColor Cyan
