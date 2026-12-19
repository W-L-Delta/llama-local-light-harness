# dev-run.ps1 —— 开发模式：用仓库里的代码，读安装目录的配置/模型/会话
#
# 直接在仓库里跑 panel/app.py 会因为 D:\llama-local-light-harness\scripts\llama.conf.ini 不存在而
# 报「找不到配置文件」。开发时应该「代码来自仓库、数据来自安装目录」：
param([int]$Port = 8090, [string]$InstallRoot = 'D:\llama.cpp')

$ErrorActionPreference = 'Stop'
if (-not (Test-Path (Join-Path $InstallRoot 'scripts\llama.conf.ini'))) {
    throw "安装目录没有配置：$InstallRoot\scripts\llama.conf.ini"
}
$env:LLAMA_CPP_ROOT  = $InstallRoot
$env:LLAMA_PANEL_DATA = Join-Path $InstallRoot 'panel\data'
Write-Host ("开发模式: code=" + (Split-Path -Parent $PSScriptRoot) + " data=" + $InstallRoot) -ForegroundColor Cyan
# 前台运行，Ctrl+C 结束；pythonw 会吞掉日志，开发时用 python 更有用
& python (Join-Path (Split-Path -Parent $PSScriptRoot) 'panel\app.py') --port $Port
