# register-keepalive.ps1 —— 注册 / 更新 / 删除保活任务 tlh-keepalive
#
# 任务动作必须是 bin\windowless-runner.exe（GUI 子系统），不能直接写
# powershell.exe 或 .cmd：任务计划会给控制台子系统程序先建一个控制台窗口，
# -WindowStyle Hidden / start /min 都只是事后隐藏，每 3 分钟闪一次黑框。
#
# 用法:
#   .\register-keepalive.ps1              # 注册（幂等，已存在则覆盖）
#   .\register-keepalive.ps1 -Interval 1  # 改检查间隔（分钟）
#   .\register-keepalive.ps1 -Remove      # 删除任务

[CmdletBinding()]
param(
    [switch]$Remove,
    [int]$Interval = 3
)

$ErrorActionPreference = 'Stop'

$TaskName = 'tlh-keepalive'
$Root     = Split-Path -Parent $PSScriptRoot
$Runner   = Join-Path $Root 'bin\windowless-runner.exe'
$Script   = Join-Path $Root 'scripts\start-llama.ps1'

if ($Remove) {
    # 不看退出码会把「任务本来就不存在」也报成「已删除」（审计 P3-13）
    schtasks.exe /Delete /TN $TaskName /F 2>&1 | Out-Null
    $code = $LASTEXITCODE
    if ($code -eq 0) {
        Write-Host "已删除任务 $TaskName"
    } elseif ($code -eq 1) {
        # schtasks 用 1 表示「找不到这个任务」
        Write-Host "任务 $TaskName 本来就不存在"
    } else {
        throw "删除任务失败（exit $code）"
    }
    exit 0
}

# 旧名字（2026-12 改名）：llama-keepalive 不再使用。留着会和新任务每 3 分钟各拉一次。
try {
    Get-ScheduledTask -TaskName 'llama-keepalive' -ErrorAction Stop | Out-Null
    Unregister-ScheduledTask -TaskName 'llama-keepalive' -Confirm:$false
    Write-Host "已删除旧保活任务 llama-keepalive"
} catch { }

if (-not (Test-Path $Runner)) { throw "缺少 $Runner，先按 README 编译 windowless-runner.cs" }
if (-not (Test-Path $Script)) { throw "缺少 $Script" }

# 用计划任务 API 而不是 schtasks /TR：由它负责引号，安装路径含空格也不会坏
$action = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Script`" -EnsureRunning"

try {
    $taskAction = New-ScheduledTaskAction -Execute $Runner -Argument $action
    $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes $Interval)
    $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $TaskName -Action $taskAction -Trigger $trigger -Principal $principal -Force | Out-Null
} catch {
    throw "注册计划任务失败：$($_.Exception.Message)"
}

# 电池策略保持 Windows 默认：DisallowStartIfOnBatteries = True、
# StopIfGoingOnBatteries = True。这是机主明确要求的行为（不插电就不保活），
# 不要"顺手优化"成 False。

$info = Get-ScheduledTask -TaskName $TaskName
$act = (Get-ScheduledTask -TaskName $TaskName).Actions[0]
Write-Host "任务   : $TaskName"
Write-Host "状态   : $($info.State)"
Write-Host "间隔   : 每 $Interval 分钟"
Write-Host "动作   : $($act.Execute)"
Write-Host "参数   : $($act.Arguments)"
Write-Host "电池   : DisallowStart=$($info.Settings.DisallowStartIfOnBatteries) StopOnBattery=$($info.Settings.StopIfGoingOnBatteries)"
