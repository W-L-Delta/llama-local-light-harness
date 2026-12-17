#requires -version 5.1
<#
    start-llama.ps1 —— llama.cpp 服务启动 / 模型切换 / 保活
    ------------------------------------------------------------------
    唯一配置源: scripts\llama.conf.ini

    用法:
      start-llama.ps1                 重启为 [models] active 指定的模型
      start-llama.ps1 -Base           切到 base 槽位          (默认)
      start-llama.ps1 -Base           切到 base（唯一固定槽位）
      自建模型卡：在控制台「＋ 新建模型卡」创建，之后用 [models] active 指定
      start-llama.ps1 -Stop           停止服务
      start-llama.ps1 -Status         查看状态
      start-llama.ps1 -Foreground     前台运行(调试用, Ctrl+C 退出)
      start-llama.ps1 -EnsureRunning  保活: 只在没跑时拉起(计划任务 tlh-keepalive 每 3 分钟调用)
      start-llama.ps1 -PrintServer    只打印实际使用的 llama-server.exe 后退出（排障/测试）

    退出码: 0 成功 / 1 失败
#>
[CmdletBinding()]
param(
    [switch]$Base,
    [string]$InstanceRole = '',
    [int]$InstancePort = 0,
    [int]$StopInstance = 0,
    [switch]$Stop,
    [switch]$Status,
    [switch]$Foreground,
    [switch]$EnsureRunning,
    [switch]$PrintArgs,
    [switch]$PrintServer,
    [string]$ConfOverride = ''
)

$ErrorActionPreference = 'Stop'

try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

$ScriptDir    = $PSScriptRoot
$Root         = Split-Path -Parent $ScriptDir
$ConfPath     = if ($ConfOverride) { $ConfOverride } else { Join-Path $ScriptDir 'llama.conf.ini' }
$Logs         = Join-Path $Root 'logs'
$PidFile      = Join-Path $Logs 'llama-server.pid'
$OutLog       = Join-Path $Logs 'llama-server.log'
$ErrLog       = Join-Path $Logs 'llama-server.err.log'
$GuardLog     = Join-Path $Logs 'guard.log'
$LockFile     = Join-Path $Logs '.start.lock'
$ReadyTimeout = 240

# --------------------------------------------------------------------------
#  小工具
# --------------------------------------------------------------------------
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

# 实际用哪个 llama-server：[llama] server_exe 非空时严格使用它，留空才自动探测。
# 注意这里在启动互斥/停旧进程之前解析；显式路径不存在不会回退。
$BootConf = @{}
if (Test-Path -LiteralPath $ConfPath -PathType Leaf) {
    try { $BootConf = Read-Ini $ConfPath } catch { }
}
$BackendPref = (Get-Val $BootConf 'gpu' 'backend' '').ToString().Trim().ToLowerInvariant()
$ServerExeRaw = (Get-Val $BootConf 'llama' 'server_exe' '').ToString().Trim()
$ServerExeRaw = $ServerExeRaw.Trim('"').Trim("'")
if ($ServerExeRaw) {
    $Exe = Resolve-Rel $ServerExeRaw
} else {
    $BackendOrder = @()
    if ($BackendPref) { $BackendOrder += $BackendPref }
    $BackendOrder += @('cuda', 'vulkan', 'rocm', 'cpu')
    $Exe = $BackendOrder | Select-Object -Unique |
        ForEach-Object { Join-Path $Root "bin\$_\llama-server.exe" } |
        Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
        Select-Object -First 1
    if (-not $Exe) { $Exe = Join-Path $Root "bin\$(if ($BackendPref) { $BackendPref } else { 'cuda' })\llama-server.exe" }
}
# S-03：server_exe 必须是常规文件 + .exe；目录/非 .exe 文件不能当 llama-server，
# 否则 -PrintServer 会给假阳性，实际启动才失败。（Windows 没有 POSIX x 位，以 .exe 当可执行判定）
function Get-ServerExeProblem([string]$ExePath) {
    if (-not $ExePath) { return '找不到 llama-server.exe' }
    if (-not (Test-Path -LiteralPath $ExePath -PathType Leaf)) {
        return ("找不到 llama-server.exe: " + $ExePath)
    }
    if ([System.IO.Path]::GetExtension($ExePath).ToLowerInvariant() -ne '.exe') {
        return ("不是可执行文件（llama-server 需要 .exe）: " + $ExePath)
    }
    return ''
}
if ($PrintServer) {
    $exeProblem = Get-ServerExeProblem $Exe
    if ($exeProblem) {
        [Console]::Error.WriteLine($exeProblem)
        exit 1
    }
    [Console]::Out.WriteLine($Exe)
    exit 0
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
    if ($Value -match '[\s"]') { return '"' + ($Value -replace '"', '\"') + '"' }
    return $Value
}

function Show-Tail([string]$Path, [int]$Lines = 12) {
    if (Test-Path $Path) {
        $tail = Get-Content -LiteralPath $Path -Tail $Lines -ErrorAction SilentlyContinue
        if ($tail) { $tail | ForEach-Object { Say "  | $_" } }
    }
}

$ROLE_MODEL_KEY = @{
    'base'   = 'model'
}
$ROLE_ALIAS_KEY = @{
    'base'   = 'alias'
}

# --------------------------------------------------------------------------
#  主流程
# --------------------------------------------------------------------------
try {
    if (-not (Test-Path $Logs)) { New-Item -ItemType Directory -Force -Path $Logs | Out-Null }

    if (-not (Test-Path $ConfPath)) {
        throw ("找不到配置文件: " + $ConfPath + [Environment]::NewLine +
               "如果这是仓库/开发目录，请用 scripts\dev-run.ps1（代码用仓库、配置用安装目录），" +
               "或直接从安装目录启动；不要把仓库当日常运行目录。")
    }
    $conf = Read-Ini $ConfPath

    $host_      = Get-Val $conf 'server' 'host' '127.0.0.1'
    $port       = To-Int (Get-Val $conf 'server' 'port' '8080') 8080
    if ($InstancePort -gt 0) { $port = $InstancePort }
    if ($InstancePort -gt 0 -or $StopInstance -gt 0) {
        # 多模型常驻：每个实例有自己的 pid / 日志，避免互相覆盖
        $instPort = if ($StopInstance -gt 0) { $StopInstance } else { $InstancePort }
        $PidFile  = Join-Path $Logs ("llama-server-{0}.pid" -f $instPort)
        $OutLog   = Join-Path $Logs ("llama-server-{0}.log" -f $instPort)
        $ErrLog   = Join-Path $Logs ("llama-server-{0}.err.log" -f $instPort)
    }
    $threads    = To-Int (Get-Val $conf 'server' 'threads' '8') 8
    $parallel   = To-Int (Get-Val $conf 'server' 'parallel' '1') 1

    $active = (Get-Val $conf 'models' 'active' 'base').ToLowerInvariant()

    # ---- 停止 ----
    if ($Stop) {
        Stop-Server | Out-Null
        Write-Guard 'stop requested (-Stop)'
        exit 0
    }

    # ---- 状态 ----
    if ($Status) {
        $alive = Test-Health $port
        $pidText = ''
        if (Test-Path $PidFile) { $pidText = (Get-Content -LiteralPath $PidFile -Raw).Trim() }
        Say ("root      : " + $Root)
        Say ("config    : " + $ConfPath)
        Say ("active    : " + $active)
        Say ("health    : " + $(if ($alive) { 'ok' } else { 'down' }))
        Say ("endpoint  : " + "http://$host_`:$port")
        Say ("pid       : " + $(if ($pidText) { $pidText } else { '-' }))
        exit 0
    }

    # ---- 选模型 ----
    $role = $null
    if ($Base) { $role = 'base' }

    if ($InstanceRole) { $role = $InstanceRole }
    $switchRole = if ($InstanceRole) { $null } else { $role }
    if ($role) {
        Say ("切换模型: " + $role)
    } else {
        $role = $active
        $mkProbe = if ($ROLE_MODEL_KEY.ContainsKey($role)) { $ROLE_MODEL_KEY[$role] } else { $role }
        if (-not (Get-Val $conf 'model' $mkProbe '')) {
            Say ("配置里的 [models] active 无效（[model] 里没有 " + $mkProbe + "）, 回退到 base")
            $role = 'base'
        }
    }

    # 自建模型卡：段名 = 槽位名，[model] 键同名，alias 键为 alias_<槽位>
    $modelKey = if ($ROLE_MODEL_KEY.ContainsKey($role)) { $ROLE_MODEL_KEY[$role] } else { $role }
    $aliasKey = if ($ROLE_ALIAS_KEY.ContainsKey($role)) { $ROLE_ALIAS_KEY[$role] } else { 'alias_' + $role }

    if ($StopInstance -gt 0) {
        $stopped = Stop-Server
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        Say ("已停止实例 port=" + $StopInstance + "（停止进程数 " + $stopped + "）")
        exit 0
    }

    # ---- 保活 ----
    if ($EnsureRunning) {
        # 多模型常驻模式下，保活的对象是「常驻集合」里的每个实例，而不是 8080
        $poolOn = (Get-Val $conf 'pool' 'enabled' 'false').ToLowerInvariant() -in @('true', '1', 'yes', 'on')
        if ($poolOn) {
            $poolModels = @((Get-Val $conf 'pool' 'models' '') -split ',' |
                ForEach-Object { $_.Trim().ToLowerInvariant() } |
                Where-Object { $_ } | Select-Object -Unique)
            $poolBase = To-Int (Get-Val $conf 'pool' 'port_base' '8081') 8081
            # 固定端口映射：[pool] ports = base:8081,qwen36:8082
            # 面板改集合时会把映射落盘，增删角色不会再让老角色换端口；
            # 老配置没有这一段时按 port_base + 顺序回落（跳过已被占用的端口）
            $poolPorts = @{}
            foreach ($item in ((Get-Val $conf 'pool' 'ports' '') -split ',')) {
                $pair = @($item.Trim() -split ':')
                if ($pair.Count -eq 2 -and $pair[0].Trim() -and ($pair[1].Trim() -match '^\d+$')) {
                    $poolPorts[$pair[0].Trim().ToLowerInvariant()] = [int]$pair[1].Trim()
                }
            }
            $usedPorts = New-Object 'System.Collections.Generic.HashSet[int]'
            [void]$usedPorts.Add($port)          # 单实例端口不能被常驻实例借走
            $started = 0
            foreach ($prole in $poolModels) {
                $pport = 0
                if ($poolPorts.ContainsKey($prole)) {
                    $pport = [int]$poolPorts[$prole]
                } else {
                    $pport = $poolBase
                    while ($usedPorts.Contains($pport)) { $pport++ }
                }
                [void]$usedPorts.Add($pport)
                if (Test-Health $pport) { continue }
                Write-Guard ("ensure-running(pool): down, starting " + $prole + " on " + $pport)
                & $PSCommandPath -InstanceRole $prole -InstancePort $pport | Out-Null
                $started++
            }
            Write-Guard ("ensure-running(pool): checked " + $poolModels.Count + " instance(s), started " + $started)
            exit 0
        }
        if (Test-Health $port) {
            Write-Guard ("ensure-running: healthy on port " + $port + ", skip")
            exit 0
        }
        Write-Guard ("ensure-running: down, starting role=" + $role)
    }

    # ---- 互斥: 面板/保活任务/手动切换不要同时启动 ----
    $mutex = New-Object System.Threading.Mutex($false, 'Local\llamaCppStart')
    $locked = $mutex.WaitOne(0)
    if (-not $locked) {
        if ($EnsureRunning) {
            Write-Guard 'ensure-running: another start in progress, skip'
            exit 0
        }
        $locked = $mutex.WaitOne(30000)
        if (-not $locked) { throw '另一个启动/停止操作正在进行中, 请稍后重试' }
    }

    $exePath = $Exe
    $exeProblem = Get-ServerExeProblem $exePath
    if (-not $PrintArgs -and $exeProblem) {
        if ($ServerExeRaw) {
            throw "配置的 [llama] server_exe 不存在或不是文件，或不是 .exe: $ServerExeRaw（解析为 $exePath）"
        }
        throw $exeProblem
    }

    $section  = if ($role -eq 'base') { 'gpu' } else { $role }
    $modelRel = Get-Val $conf 'model' $modelKey ''
    if (-not $modelRel) { throw ("配置缺少 [model] " + $modelKey) }
    $modelPath = Resolve-Rel $modelRel

    $alias = Get-Val $conf 'server' $aliasKey ''
    if (-not $alias) { $alias = 'llama' }

    $ngl     = To-Int (Get-Val $conf $section 'n_gpu_layers' (Get-Val $conf 'gpu' 'n_gpu_layers' '99')) 99
    $ctx     = To-Int (Get-Val $conf $section 'ctx_size' (Get-Val $conf 'gpu' 'ctx_size' '8192')) 8192
    # 思考长度上限（W2-11）：0 = 不限（发 -1）；>0 用 --reasoning-budget N
    # B-01：只有 base 卡兼容旧式 [model] think_max_tok（[gpu] 卡段优先）；自建卡只读自己的段
    if ($role -eq 'base') {
        $thinkMax = To-Int (Get-Val $conf 'gpu' 'think_max_tok' (Get-Val $conf 'model' 'think_max_tok' '0')) 0
    } else {
        $thinkMax = To-Int (Get-Val $conf $section 'think_max_tok' '0') 0
    }
    if ($thinkMax -lt 0) { $thinkMax = 0 }
    $ctk     = (Get-Val $conf $section 'cache_type_k' (Get-Val $conf 'gpu' 'cache_type_k' 'q8_0')).ToLowerInvariant()
    $ctv     = (Get-Val $conf $section 'cache_type_v' (Get-Val $conf 'gpu' 'cache_type_v' 'q8_0')).ToLowerInvariant()
    # 下面几项都支持「按卡覆盖、没写回落全局」：一键配置按卡写，切模型不用再改一遍
    $fa      = (Get-Val $conf $section 'flash_attn' (Get-Val $conf 'gpu' 'flash_attn' 'on')).ToLowerInvariant()
    $reason  = Get-Val $conf $section 'reasoning_format' ''
    $visionFlag = (Get-Val $conf $section 'vision' (Get-Val $conf 'vision' 'enabled' 'false')).ToLowerInvariant()
    $vision  = $visionFlag -in @('true', '1', 'yes', 'on')
    $parallel = To-Int (Get-Val $conf $section 'parallel' (Get-Val $conf 'server' 'parallel' '1')) 1
    # 线程（-t）：卡段优先、回落 [server]（W7-04；两端顺序一致）
    $threads  = To-Int (Get-Val $conf $section 'threads' (Get-Val $conf 'server' 'threads' '8')) 8
    # B-01：投影只给 base 卡兼容旧式 [model] mmproj；自建卡只认自己的段，
    # 否则 [vision] enabled=true 时会把 base 的投影传给不匹配的自建卡（BE-01）
    $mmprojRel = Get-Val $conf $section 'mmproj' ''
    if (-not $mmprojRel -and $role -eq 'base') { $mmprojRel = Get-Val $conf 'model' 'mmproj' '' }
    # 空路径不要走 Resolve-Rel（Join-Path $Root '' 会得到仓库根目录，Test-Path 恒真）
    $mmproj = if ($mmprojRel) { Resolve-Rel $mmprojRel } else { '' }
    $extra   = Get-Val $conf 'extra' 'args' ''
    $extraRole = Get-Val $conf $section 'extra_args' ''
    # MTP 投机解码：草稿文件可选（Qwen4 用 mtp-*.gguf），文件不存在就跳过
    $mtpFlag = (Get-Val $conf $section 'mtp' 'false').ToLowerInvariant()
    $mtpRel  = Get-Val $conf $section 'mtp_model' ''
    $mtpPath = if ($mtpRel) { Resolve-Rel $mtpRel } else { '' }
    $mtpOn   = $mtpFlag -in @('true', '1', 'yes', 'on')
    if ($mtpOn -and $mtpPath -and -not (Test-Path -LiteralPath $mtpPath -PathType Leaf)) {
        Say ("提示: MTP 草稿文件不存在，已跳过 MTP: " + $mtpPath)
        $mtpOn = $false
    }

    if (-not (Test-Path $modelPath)) {
        throw ("模型文件不存在: $modelPath" + [Environment]::NewLine + "请先把 gguf 放进 models\ 目录。")
    }

    # 只在模型文件确实存在时才改写 [models] active：否则一次失败的切换
    # 会把配置指向不存在的模型，保活随后也跟着起不来。
    if ($switchRole -and -not $PrintArgs) {
        Set-ActiveModel $role
        Write-Guard ("switch to " + $role)
    }

    # KV cache 量化必须配合 flash-attn
    if ($fa -eq 'off' -and ($ctk -ne 'f16' -or $ctv -ne 'f16')) {
        Say ("提示: KV cache 为 $ctk/$ctv, 必须开启 flash-attn, 已自动改为 on")
        $fa = 'on'
    }

    # 不再按模型家族一刀切：只要配了 mmproj 且文件确实存在就允许（与面板 vision_ok 对齐）
    if ($vision -and $mmproj -and (Test-Path -LiteralPath $mmproj -PathType Leaf)) {
        $vision = $true
    } else {
        $vision = $false
    }

    $argList = New-Object 'System.Collections.Generic.List[string]'
    $argList.Add('--model');         $argList.Add($modelPath)
    $argList.Add('--alias');         $argList.Add($alias)
    $argList.Add('--host');          $argList.Add($host_)
    $argList.Add('--port');          $argList.Add("$port")
    $argList.Add('--ctx-size');      $argList.Add("$ctx")
    $argList.Add('--n-gpu-layers');  $argList.Add("$ngl")
    $argList.Add('--threads');       $argList.Add("$threads")
    $argList.Add('--parallel');      $argList.Add("$parallel")
    # 批处理线程（-tb）：卡段优先、回落 [server]；空 = 不传，llama.cpp 自动跟随 --threads
    $threadsBatch = (Get-Val $conf $section 'threads_batch' '').Trim()
    if ($threadsBatch -eq '') { $threadsBatch = (Get-Val $conf 'server' 'threads_batch' '').Trim() }
    if ($threadsBatch -ne '') { $argList.Add('--threads-batch'); $argList.Add("$threadsBatch") }
    # 批大小（-b / -ub）：空 = 不传，llama.cpp 默认 2048 / 512
    $batchSize = (Get-Val $conf $section 'batch_size' '').Trim()
    if ($batchSize -eq '') { $batchSize = (Get-Val $conf 'server' 'batch_size' '').Trim() }
    $ubatchSize = (Get-Val $conf $section 'ubatch_size' '').Trim()
    if ($ubatchSize -eq '') { $ubatchSize = (Get-Val $conf 'server' 'ubatch_size' '').Trim() }
    if ($batchSize -ne '') { $argList.Add('--batch-size'); $argList.Add("$batchSize") }
    if ($ubatchSize -ne '') { $argList.Add('--ubatch-size'); $argList.Add("$ubatchSize") }
    # 连续批处理：默认开，只有显式 false 才发 --no-cont-batching
    $contBatching = (Get-Val $conf $section 'cont_batching' '').Trim().ToLowerInvariant()
    if ($contBatching -eq '') { $contBatching = (Get-Val $conf 'server' 'cont_batching' 'true').Trim().ToLowerInvariant() }
    if ($contBatching -in @('false', '0', 'no', 'off')) { $argList.Add('--no-cont-batching') }
    # ---- 卸载 / 内存（W7-07）与 Engram（W3-06）：extra_args 里手写的同名 flag 优先 ----
    $extraAll = ("$extra $extraRole").ToLowerInvariant()
    $handled = @{}
    foreach ($probe in @(
        @{ n = 'no-kv-offload'; re = '(?:^|\s)--no-kv-offload(?:\s|=|$)' },
        @{ n = 'no-op-offload'; re = '(?:^|\s)--no-op-offload(?:\s|=|$)' },
        @{ n = 'mlock';         re = '(?:^|\s)--mlock(?:\s|=|$)' },
        @{ n = 'mmap';          re = '(?:^|\s)--(?:no-)?mmap(?:\s|=|$)' },
        @{ n = 'moe';           re = '(?:^|\s)--(?:n-cpu-moe|cpu-moe)(?:\s|=|$)' },
        @{ n = 'moe-cache';     re = '(?:^|\s)--moe-cache-mib(?:\s|=|$)' },
        @{ n = 'moe-cache-share'; re = '(?:^|\s)--moe-cache-cpu-share(?:\s|=|$)' },
        @{ n = 'load-mode';     re = '(?:^|\s)--load-mode(?:\s|=|$)' },
        @{ n = 'lazy-mode';     re = '(?:^|\s)--lazy-mode(?:\s|=|$)' },
        @{ n = 'ot';            re = '(?:^|\s)(?:--override-tensor|-ot)(?:\s|=|$)' },
        @{ n = 'ple';           re = '(?:^|\s)--ple(?:\s|=|$)' }
    )) { if ($extraAll -match $probe.re) { $handled[$probe.n] = $true } }
    if ($handled.Count -gt 0) {
        Say ("提示：extra_args 里已手写 " + (($handled.Keys | Sort-Object) -join ' / ') + "，同名字段不再重复生成")
    }
    $noKv = (Get-Val $conf $section 'no_kv_offload' (Get-Val $conf 'server' 'no_kv_offload' 'false')).Trim().ToLowerInvariant() -in @('true', '1', 'yes', 'on')
    $noOp = (Get-Val $conf $section 'no_op_offload' (Get-Val $conf 'server' 'no_op_offload' 'false')).Trim().ToLowerInvariant() -in @('true', '1', 'yes', 'on')
    $mlock = (Get-Val $conf $section 'mlock' (Get-Val $conf 'server' 'mlock' 'false')).Trim().ToLowerInvariant() -in @('true', '1', 'yes', 'on')
    $noMmap = (Get-Val $conf $section 'no_mmap' (Get-Val $conf 'server' 'no_mmap' 'false')).Trim().ToLowerInvariant() -in @('true', '1', 'yes', 'on')
    $cpuMoe = (Get-Val $conf $section 'cpu_moe' (Get-Val $conf 'server' 'cpu_moe' 'false')).Trim().ToLowerInvariant() -in @('true', '1', 'yes', 'on')
    $nCpuMoe = To-Int (Get-Val $conf $section 'n_cpu_moe' (Get-Val $conf 'server' 'n_cpu_moe' '0')) 0
    if ($nCpuMoe -lt 0) { $nCpuMoe = 0 }
    if ($nCpuMoe -gt 256) { $nCpuMoe = 256 }
    if ($noKv -and -not $handled['no-kv-offload']) { $argList.Add('--no-kv-offload') }
    if ($noOp -and -not $handled['no-op-offload']) { $argList.Add('--no-op-offload') }
    if ($mlock -and -not $handled['mlock']) { $argList.Add('--mlock') }
    if ($noMmap -and -not $handled['mmap']) { $argList.Add('--no-mmap') }
    if (-not $handled['moe']) {
        if ($nCpuMoe -gt 0) { $argList.Add('--n-cpu-moe'); $argList.Add("$nCpuMoe") }
        elseif ($cpuMoe) { $argList.Add('--cpu-moe') }
    }
    # MoE 专家 GPU 缓存（CEN-01）：卡段优先、回落 [server]；0/空 = 不传
    $moeCacheMib = To-Int (Get-Val $conf $section 'moe_cache_mib' (Get-Val $conf 'server' 'moe_cache_mib' '0')) 0
    if ($moeCacheMib -lt 0) { $moeCacheMib = 0 }
    if ($moeCacheMib -gt 1048576) { $moeCacheMib = 1048576 }
    $moeCacheShare = (Get-Val $conf $section 'moe_cache_cpu_share' (Get-Val $conf 'server' 'moe_cache_cpu_share' '')).Trim()
    if ($moeCacheMib -gt 0 -and -not $handled['moe-cache']) {
        $argList.Add('--moe-cache-mib'); $argList.Add("$moeCacheMib")
    }
    if ($moeCacheShare -ne '' -and -not $handled['moe-cache-share']) {
        $argList.Add('--moe-cache-cpu-share'); $argList.Add($moeCacheShare)
    }
    # Engram：ssd=mmap+lazy on，ram=mmap+lazy off，vram 要关 lazy 才能把表真正放显存
    # （W3-10 真机：只给 -ot CUDA0、lazy 仍为默认 on 时，表会留在 CPU_Mapped，显存不涨）
    $engramMode = (Get-Val $conf $section 'engram_mode' '').Trim().ToLowerInvariant()
    $engramPath = (Get-Val $conf $section 'engram_path' '').Trim()
    if ($engramMode -in @('ssd', 'ram')) {
        if (-not $handled['load-mode']) { $argList.Add('--load-mode'); $argList.Add('mmap') }
        if (-not $handled['lazy-mode']) {
            $argList.Add('--lazy-mode')
            $argList.Add($(if ($engramMode -eq 'ssd') { 'on' } else { 'off' }))
        }
        if (-not $handled['ot']) { $argList.Add('-ot'); $argList.Add('per_layer_token_embd=CPU') }
    } elseif ($engramMode -eq 'vram') {
        if (-not $handled['lazy-mode']) {
            $argList.Add('--lazy-mode'); $argList.Add('off')
        }
        if (-not $handled['ot']) { $argList.Add('-ot'); $argList.Add('per_layer_token_embd=CUDA0') }
    }
    # B-07：engram_mode 为空/未启用 = 禁用外置 Engram；即使 conf 里还留着 engram_path 也不发 --ple
    # （面板侧同口径：空 mode 不计预算、不生成 --ple；只有 ssd/ram/vram 才算启用）
    if ($engramPath -and -not $handled['ple']) {
        if ($engramMode -notin @('ssd', 'ram', 'vram')) {
            Say ("提示：engram_mode 为空/未启用（" + $engramPath + " 已配置），不生成 --ple")
        } else {
            $plePath = Resolve-Rel $engramPath
            if (Test-Path -LiteralPath $plePath -PathType Leaf) {
                $argList.Add('--ple'); $argList.Add($plePath)
            } else {
                Say ("提示：外置 Engram 表不存在，已跳过 --ple：" + $engramPath)
            }
        }
    }
    # 只有设了上限才发：默认不限是 llama.cpp 自己的默认值，不传可兼容不认识该 flag 的旧 bin
    if ($thinkMax -gt 0) { $argList.Add('--reasoning-budget'); $argList.Add("$thinkMax") }
    if ($fa -in @('on', 'off', 'auto')) { $argList.Add('-fa'); $argList.Add($fa) }
    $argList.Add('--cache-type-k');  $argList.Add($ctk)
    $argList.Add('--cache-type-v');  $argList.Add($ctv)
    if ($reason) { $argList.Add('--reasoning-format'); $argList.Add($reason) }
    # 工具调用依赖 chat template，默认开启 --jinja（[server] jinja = false 可关）
    $jinja = (Get-Val $conf 'server' 'jinja' 'true').ToLowerInvariant()
    if ($jinja -in @('true', '1', 'yes', 'on')) { $argList.Add('--jinja') }
    if ($vision) { $argList.Add('--mmproj'); $argList.Add($mmproj) }
    if ($mtpOn) {
        $argList.Add('--spec-type');        $argList.Add('draft-mtp')
        if ($mtpPath) { $argList.Add('--spec-draft-model'); $argList.Add($mtpPath) }
        # W7-06：草稿线程（空 = 跟随 threads）、草稿批处理（空 = 跟随草稿线程）
        $draftThreads = (Get-Val $conf $section 'draft_threads' '').Trim()
        if ($draftThreads -ne '') { $argList.Add('--threads-draft'); $argList.Add($draftThreads) }
        $draftThreadsBatch = (Get-Val $conf $section 'draft_threads_batch' '').Trim()
        if ($draftThreadsBatch -ne '') { $argList.Add('--threads-batch-draft'); $argList.Add($draftThreadsBatch) }
        # --spec-draft-n-max：旧版固定 2；空值仍按 2（填 3 即 llama.cpp 默认）
        $draftNMax = (Get-Val $conf $section 'draft_n_max' '2').Trim()
        if ($draftNMax -eq '') { $draftNMax = '2' }
        $argList.Add('--spec-draft-n-max'); $argList.Add($draftNMax)
        $draftNMin = (Get-Val $conf $section 'draft_n_min' '').Trim()
        if ($draftNMin -ne '') { $argList.Add('--spec-draft-n-min'); $argList.Add($draftNMin) }
    }
    # ---- 采样参数：[sampling] 段，值为空则跳过（保持 llama.cpp 默认）----
    $samplingFlags = @(
        @{ key = 'temp';              flag = '--temp' },
        @{ key = 'top_p';             flag = '--top-p' },
        @{ key = 'top_k';             flag = '--top-k' },
        @{ key = 'min_p';             flag = '--min-p' },
        @{ key = 'presence_penalty';  flag = '--presence-penalty' },
        @{ key = 'frequency_penalty'; flag = '--frequency-penalty' },
        @{ key = 'repeat_penalty';    flag = '--repeat-penalty' },
        @{ key = 'repeat_last_n';     flag = '--repeat-last-n' },
        @{ key = 'dry_multiplier';    flag = '--dry-multiplier' },
        @{ key = 'seed';              flag = '--seed' },
        @{ key = 'typical_p';         flag = '--typical' },
        @{ key = 'n_predict';         flag = '--n-predict' },
        @{ key = 'xtc_probability';   flag = '--xtc-probability' },
        @{ key = 'xtc_threshold';     flag = '--xtc-threshold' },
        @{ key = 'mirostat';          flag = '--mirostat' },
        @{ key = 'mirostat_tau';      flag = '--mirostat-tau' },
        @{ key = 'mirostat_eta';      flag = '--mirostat-eta' },
        @{ key = 'dry_base';          flag = '--dry-base' },
        @{ key = 'dry_allowed_length'; flag = '--dry-allowed-length' },
        @{ key = 'dry_penalty_last_n'; flag = '--dry-penalty-last-n' }

    )
    foreach ($sf in $samplingFlags) {
        # 先看当前模型自己的段，没有再用全局 [sampling] 兜底
        $val = Get-Val $conf $section $sf.key (Get-Val $conf 'sampling' $sf.key '')
        if ($val -ne '') {
            $argList.Add($sf.flag)
            $argList.Add($val)
        }
    }

    # 卡片上的 think_max_tok 优先：extra 里的 --reasoning-budget 追加在后面，
    # 会静默覆盖卡片设置（现实中就出现过「改了上限没反应」）。
    if ($thinkMax -gt 0) {
        $extra     = [regex]::Replace($extra, '--reasoning-budget(=[0-9]+| [0-9]+)?', '')
        $extraRole = [regex]::Replace($extraRole, '--reasoning-budget(=[0-9]+| [0-9]+)?', '')
    }

    foreach ($blob in @($extra, $extraRole)) {
        if (-not $blob) { continue }
        foreach ($token in ($blob -split '\s+')) {
            if ($token) { $argList.Add($token) }
        }
    }

    # 只输出参数、不产生任何副作用：给两端一致性测试用
    if ($PrintArgs) {
        $argList | ForEach-Object { $_ }
        exit 0
    }

    # ---- 日志轮转（超过 8MB 挪一份，避免重启即清空）----
    foreach ($f in @($OutLog, $ErrLog)) {
        try {
            if ((Test-Path -LiteralPath $f) -and ((Get-Item -LiteralPath $f).Length -gt 8MB)) {
                Move-Item -LiteralPath $f -Destination ($f + '.1') -Force
            }
        } catch { }
    }

    # ---- 停旧的 ----
    Stop-Server | Out-Null
    $waitUntil = (Get-Date).AddSeconds(15)
    while ((Test-Health $port) -and (Get-Date) -lt $waitUntil) { Start-Sleep -Milliseconds 300 }

    Say ("启动 llama-server  role=" + $role + "  model=" + (Split-Path -Leaf $modelPath))
    Say ("  ctx=" + $ctx + " ngl=" + $ngl + " kv=" + $ctk + "/" + $ctv + " fa=" + $fa + " threads=" + $threads + " parallel=" + $parallel)
    Write-Guard ("start role=" + $role + " ctx=" + $ctx + " ngl=" + $ngl + " kv=" + $ctk + "/" + $ctv)

    if ($Foreground) {
        Set-Content -LiteralPath $PidFile -Value $PID -Encoding ASCII
        try {
            & $exePath @($argList.ToArray())
            $code = $LASTEXITCODE
        } finally {
            Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        }
        exit $code
    }

    $argString = (($argList | ForEach-Object { Quote-Arg $_ }) -join ' ')
    $proc = Start-Process -FilePath $exePath -ArgumentList $argString `
        -WorkingDirectory $Root -PassThru -NoNewWindow `
        -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog

    Set-Content -LiteralPath $PidFile -Value $proc.Id -Encoding ASCII
    Say ("  pid=" + $proc.Id + "  等待就绪(最多 " + $ReadyTimeout + "s)…")

    $started = Get-Date
    $deadline = $started.AddSeconds($ReadyTimeout)
    $nextTick = 0
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 1000
        if (Test-Health $port) {
            $secs = [int]((Get-Date) - $started).TotalSeconds
            Say ("就绪: model=" + $alias + "  (" + $secs + "s, pid " + $proc.Id + ")")
            Write-Guard ("ready in " + $secs + "s pid=" + $proc.Id)
            Write-Host ''
            $code = 0
            break
        }
        if ($proc.HasExited) {
            Say ("启动失败: llama-server 退出, code=" + $proc.ExitCode)
            Say '--- llama-server.err.log 末尾 ---'
            Show-Tail $ErrLog 15
            Write-Guard ("failed: exit " + $proc.ExitCode)
            exit 1
        }
        $elapsed = [int]((Get-Date) - $started).TotalSeconds
        if ($elapsed -ge $nextTick) {
            Say ("  等待中… " + $elapsed + "s")
            $nextTick = $elapsed + 15
        }
    }

    if ($null -eq $code) {
        Say ("超时: " + $ReadyTimeout + "s 内没有就绪")
        Show-Tail $ErrLog 15
        Write-Guard 'failed: timeout'
        exit 1
    }
    exit $code
} catch {
    Say ("错误: " + $_.Exception.Message)
    Write-Guard ("error: " + $_.Exception.Message)
    exit 1
}
