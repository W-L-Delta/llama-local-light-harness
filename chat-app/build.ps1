# 编译对话程序外壳（tlh.exe）
#
# 用系统自带的 .NET Framework 编译器，不需要安装 .NET SDK。
# 前置：把 WebView2 的托管 DLL 放到 chat-app\lib\（见 lib\README.md）

param([switch]$Test)

$ErrorActionPreference = "Stop"

$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) { throw "找不到 csc.exe，需要 .NET Framework 4.x（Windows 自带）" }

$lib    = Join-Path $PSScriptRoot "lib"
$coreDll = Join-Path $lib "Microsoft.Web.WebView2.Core.dll"
$formDll = Join-Path $lib "Microsoft.Web.WebView2.WinForms.dll"
foreach ($d in @($coreDll, $formDll)) {
    if (-not (Test-Path $d)) { throw ("缺少依赖: {0}`n请看 chat-app\lib\README.md" -f $d) }
}

if ($Test) {
    # 只编译解析器 + 手写断言（不碰 WebView2，CI/本机都能跑）
    $testOut = Join-Path $PSScriptRoot "tests\minijson-tests.exe"
    # 不碰 WebView2 / WinForms：只编能独立测的纯逻辑（JSON 解析、消息路由、Python 查找、面板登录 URL）
    & $csc /nologo /target:exe "/out:$testOut" `
        (Join-Path $PSScriptRoot "src\MiniJson.cs") `
        (Join-Path $PSScriptRoot "src\WebMessage.cs") `
        (Join-Path $PSScriptRoot "src\PythonFinder.cs") `
        (Join-Path $PSScriptRoot "src\ProgramUrls.cs") `
        (Join-Path $PSScriptRoot "tests\MiniJsonTests.cs")
    if ($LASTEXITCODE -ne 0) { throw "测试编译失败（exit $LASTEXITCODE）" }
    & $testOut
    exit $LASTEXITCODE
}

$exe  = Join-Path $PSScriptRoot "tlh.exe"
$ico  = Join-Path $PSScriptRoot "assets\app.ico"
$man  = Join-Path $PSScriptRoot "app.manifest"
# 源码按类拆成多个 .cs 文件，全部一起编译（csc 接受多个源文件参数）
$src = @(Get-ChildItem (Join-Path $PSScriptRoot "src\*.cs") | Sort-Object Name | ForEach-Object { $_.FullName })
if ($src.Count -eq 0) { throw "src\ 下没有 .cs 源码" }

# 只拦「本仓库这个 exe」：同机其它 checkout（如正式安装目录 D:\llama.cpp）的实例不影响本仓库编译
$running = @(Get-Process tlh -ErrorAction SilentlyContinue | Where-Object {
    $procPath = $null
    try { $procPath = $_.Path } catch { }
    $procPath -eq $exe
})
if ($running.Count -gt 0) {
    throw "tlh.exe 正在运行，请先退出再编译"
}

$cscArgs = @(
    "/nologo"
    "/target:winexe"
    "/platform:x64"
    "/optimize+"
    "/out:$exe"
    "/win32icon:$ico"
    "/win32manifest:$man"
    "/r:System.Windows.Forms.dll"
    "/r:System.Drawing.dll"
    "/r:$coreDll"
    "/r:$formDll"
) + $src

Write-Host "编译中..." -ForegroundColor Cyan
& $csc @cscArgs
if ($LASTEXITCODE -ne 0) { throw "编译失败（exit $LASTEXITCODE）" }

# WebView2 的 DLL 必须和 exe 放在一起
Copy-Item (Join-Path $lib "*.dll") $PSScriptRoot -Force
Write-Host "完成：$exe" -ForegroundColor Green
