#requires -version 5.1
<#
    start-llama-common.ps1 —— start-llama.ps1 的小工具与通用辅助函数
    由 start-llama.ps1 在设置好 $ScriptDir/$Root/$ConfPath/$Logs 等脚本变量后点源（dot-source）；
    这些函数复用调用方的脚本作用域变量（$PrintArgs/$Logs/$GuardLog/$ConfPath/$Root/$PidFile 等）。
#>

function Say([string]$Message) {
    # PrintArgs（两端一致性测试）时人类可读输出走 stderr，stdout 只留 argv
    if ($PrintArgs) { [Console]::Error.WriteLine($Message); return }
    Write-Host $Message
}

function Write-Guard([string]$Message) {
    try {
        if (-not (Test-Path $Logs)) { New-Item -ItemType Directory -Force -Path $Logs | Out-Null }
        $line = '{0}  {1}' -f (Get-Date).ToString('yyyy-MM-dd HH:mm:ss'), $Message
        Add-Content -LiteralPath $GuardLog -Value $line -Encoding UTF8
    } catch { }
}

function Read-Ini([string]$Path) {
    $conf = @{}
    $section = 'global'
    $conf[$section] = @{}
    foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
        $text = $line.Trim()
        if (-not $text) { continue }
        if ($text[0] -eq '#' -or $text[0] -eq ';') { continue }
        if ($text -match '^\[(.+)\]$') {
            $section = $Matches[1].Trim().ToLowerInvariant()
            if (-not $conf.ContainsKey($section)) { $conf[$section] = @{} }
            continue
        }
        $idx = $text.IndexOf('=')
        if ($idx -lt 1) { continue }
        $key = $text.Substring(0, $idx).Trim().ToLowerInvariant()
        $value = $text.Substring($idx + 1)
        # 行内注释只认「空白 + #/;」或值本身以 #/; 开头：
        # Windows 文件名合法包含 #，以前用 IndexOf('#') 会把 D:\m\qwen#4.gguf
        # 截成 D:\m\qwen，启动时才报「模型文件不存在」（审计 P2-19）。
        $value = $value -replace '\s[#;].*$', ''
        if ($value -match '^[#;]') { $value = '' }
        if (-not $conf.ContainsKey($section)) { $conf[$section] = @{} }
        $conf[$section][$key] = $value.Trim()
    }
    return $conf
}

function Get-Val($Ini, [string]$Section, [string]$Key, [string]$Default = '') {
    if ($Ini.ContainsKey($Section) -and $Ini[$Section].ContainsKey($Key)) {
        $v = $Ini[$Section][$Key]
        if ($v -ne '') { return $v }
    }
    return $Default
}

function To-Int([string]$Value, [int]$Default) {
    $parsed = 0
    if ([int]::TryParse($Value, [ref]$parsed)) { return $parsed }
    return $Default
}

function Resolve-Rel([string]$Path) {
    if ([System.IO.Path]::IsPathRooted($Path)) { return $Path }
    return (Join-Path $Root $Path)
}

function Test-Health([int]$Port) {
    try {
        $resp = Invoke-WebRequest -Uri ("http://127.0.0.1:$Port/health") -UseBasicParsing -TimeoutSec 2
        return ($resp.StatusCode -eq 200 -and $resp.Content -match '"status"\s*:\s*"ok"')
    } catch {
        return $false
    }
}

function Stop-Server {
    $stopped = 0
    if (Test-Path $PidFile) {
        $raw = (Get-Content -LiteralPath $PidFile -Raw -ErrorAction SilentlyContinue)
        $raw = if ($raw) { $raw.Trim() } else { '' }
        if ($raw -match '^\d+$') {
            $proc = Get-Process -Id ([int]$raw) -ErrorAction SilentlyContinue
            # PID 会被复用：只有确实是 llama-server 才动手
            if ($proc) {
                try {
                    $pname = [System.IO.Path]::GetFileNameWithoutExtension($proc.Path)
                    if ($pname -notlike 'llama-server*') { $proc = $null }
                } catch { $proc = $null }
            }
            if ($proc) {
                Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
                $stopped++
            }
        }
    }
    # 兜底: 任何从本目录启动的 llama-server
    # 实例模式下不能扫全表，否则会把其它常驻实例一起杀掉
    $instanceMode = ($InstancePort -gt 0 -or $StopInstance -gt 0)
    $procs = if ($instanceMode) { @() } else { @(Get-Process -Name 'llama-server' -ErrorAction SilentlyContinue) }
    foreach ($proc in $procs) {
        try {
            if ($proc.Path -and $proc.Path.StartsWith($Root, [System.StringComparison]::OrdinalIgnoreCase)) {
                Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
                $stopped++
            }
        } catch { }
    }
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
    if ($stopped -gt 0) { Say "已停止 llama-server (进程数: $stopped)" }
    return $stopped
}

function Set-ActiveModel([string]$Role) {
    $raw = [System.IO.File]::ReadAllText($ConfPath)
    $bom = $raw.Length -gt 0 -and $raw[0] -eq [char]0xFEFF
    if ($bom) { $raw = $raw.Substring(1) }
    $new = [regex]::new('(?m)^(\s*active\s*=\s*)\S+').Replace($raw, ('${1}' + $Role), 1)
    if ($new -ne $raw) {
        if ($bom) { $new = [char]0xFEFF + $new }
        [System.IO.File]::WriteAllText($ConfPath, $new, (New-Object System.Text.UTF8Encoding($false)))
    }
}

function Quote-Arg([string]$Value) {
    # 按 CommandLineToArgvW 规则转义：反斜杠只在一对引号前（字符串结尾视为在闭合引号前）有意义。
    if ($Value -notmatch '[\s"]') { return $Value }
    $out = ''
    $slashes = 0
    foreach ($ch in $Value.ToCharArray()) {
        if ($ch -eq '\') { $slashes++; continue }
        if ($ch -eq '"') {
            $out += ('\' * ($slashes * 2 + 1)) + '"'
            $slashes = 0
            continue
        }
        if ($slashes -gt 0) { $out += '\' * $slashes; $slashes = 0 }
        $out += $ch
    }
    if ($slashes -gt 0) { $out += '\' * ($slashes * 2) }
    return '"' + $out + '"'
}

function Show-Tail([string]$Path, [int]$Lines = 12) {
    if (Test-Path $Path) {
        $tail = Get-Content -LiteralPath $Path -Tail $Lines -ErrorAction SilentlyContinue
        if ($tail) { $tail | ForEach-Object { Say "  | $_" } }
    }
}

function Invoke-ModelLeaseHelper {
    param([string]$Action, [string]$Role = '', [string]$LeaseId = '', [string]$Format = 'json')
    if ($PrintArgs) { return $null }
    $helper = Join-Path $Root 'panel\resource_lease_cli.py'
    if (-not (Test-Path -LiteralPath $helper)) {
        throw ('找不到模型加载租约助手：' + $helper)
    }
    $python = $null
    foreach ($name in @('python', 'python3')) {
        $found = Get-Command $name -ErrorAction SilentlyContinue
        if ($found) { $python = $found.Source; break }
    }
    if (-not $python) {
        throw '找不到 Python，无法申请模型加载租约（已拒绝启动 llama-server）'
    }
    $helperArgs = @($helper, $Action, '--conf', $ConfPath, '--origin', 'launcher', '--format', $Format)
    if ($Role) { $helperArgs += @('--role', $Role) }
    if ($LeaseId) { $helperArgs += @('--lease-id', $LeaseId) }
    $raw = & $python @helperArgs 2>$null
    $code = $LASTEXITCODE
    if ($Format -eq 'id') {
        if ($code -ne 0) { throw ('模型加载租约助手失败（exit ' + $code + '）') }
        return (($raw | Out-String).Trim())
    }
    try { return (($raw -join "`n") | ConvertFrom-Json) } catch { throw ('模型加载租约助手返回无法解析（exit ' + $code + '）') }
}

function Request-ModelLoadLease {
    param([string]$Role)
    $result = Invoke-ModelLeaseHelper -Action 'acquire' -Role $Role -Format 'json'
    if ($null -eq $result) { return '' }
    if (-not $result.ok) {
        $why = if ($result.error) { [string]$result.error } else { '模型加载资源准入未通过' }
        throw ('模型加载资源准入未通过，未启动 llama-server：' + $why)
    }
    if ([int]($result.waited_ms) -gt 0) { Say ('模型加载已排队等待 ' + [int]($result.waited_ms) + ' ms') }
    return [string]$result.lease_id
}

function Release-ModelLoadLease {
    param([string]$LeaseId)
    if (-not $LeaseId) { return }
    try { Invoke-ModelLeaseHelper -Action 'release' -LeaseId $LeaseId -Format 'json' | Out-Null } catch { }
}

function Get-LoraArgs {
    # 已启用 LoRA 时调用 panel/lora_cli.py 生成 --lora-scaled 参数（与 Linux 启动器同一助手）。
    # 无启用项直接返回空数组：不要求 Python/helper/可执行文件，保持旧行为。
    # Python/helper/清单/构建不支持时抛错：调用方 fail-closed，绝不静默省略 LoRA。
    param([string]$Role, [string]$ExePath, [string]$Enabled = '', [string]$Conf = '')
    if (-not $Enabled -or $Enabled.Trim() -eq '') { return @() }
    $helper = Join-Path $Root 'panel\lora_cli.py'
    if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) {
        throw ('已启用 LoRA，但找不到 LoRA 参数助手：' + $helper + '（已拒绝启动/生成参数）')
    }
    $python = $null
    foreach ($name in @('python', 'python3')) {
        $found = Get-Command $name -ErrorAction SilentlyContinue
        if ($found) { $python = $found.Source; break }
    }
    if (-not $python) {
        throw '已启用 LoRA，但找不到 Python，无法生成/校验 LoRA 启动参数（已拒绝启动）'
    }
    $confPath = if ($Conf) { $Conf } else { $ConfPath }
    $helperArgs = @($helper, 'args', '--conf', $confPath, '--role', $Role, '--exe', $ExePath, '--format', 'json')
    $raw = & $python @helperArgs 2>&1
    $code = $LASTEXITCODE
    $text = (@($raw) | ForEach-Object { $_.ToString() }) -join "`n"
    if ($code -ne 0) {
        throw ('已启用 LoRA，但 LoRA 参数校验/生成失败（exit ' + $code + '）：' + $text.Trim())
    }
    try { $data = $text | ConvertFrom-Json } catch { throw ('LoRA 参数助手返回无法解析：' + $text.Trim()) }
    if ($null -eq $data -or -not $data.ok) {
        $why = if ($data -and $data.error) { [string]$data.error } else { $text.Trim() }
        throw ('LoRA 参数助手失败：' + $why)
    }
    $out = @()
    foreach ($item in @($data.args)) { if ($null -ne $item -and [string]$item -ne '') { $out += [string]$item } }
    return $out
}

$ROLE_MODEL_KEY = @{
    'base'   = 'model'
}
$ROLE_ALIAS_KEY = @{
    'base'   = 'alias'
}
