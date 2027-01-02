# apply-tlh-update.ps1 - Thin launcher for the TLH external update helper.
# Exit TLH first. Default is dry-run; add -Apply to replace files.
param(
    [Parameter(Mandatory = $true)][string]$Plan,
    [switch]$Apply,
    [switch]$Rollback,
    [switch]$NoRestart,
    [string]$Python = ''
)

$ErrorActionPreference = 'Stop'
if ($Apply -and $Rollback) { throw 'Use either -Apply or -Rollback, not both.' }
$helper = Join-Path $PSScriptRoot 'apply-tlh-update.py'
if (-not (Test-Path -LiteralPath $helper -PathType Leaf)) { throw "Missing helper: $helper" }
if (-not $Python) {
    $found = Get-Command python -ErrorAction SilentlyContinue
    if (-not $found) { $found = Get-Command python3 -ErrorAction SilentlyContinue }
    if (-not $found) { throw 'No python interpreter found in PATH; pass -Python <path>.' }
    $Python = $found.Source
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw "Python interpreter not found: $Python" }
$helperArgs = @($helper, '--plan', $Plan)
if ($Apply) { $helperArgs += '--apply' }
if ($Rollback) { $helperArgs += '--rollback' }
if ($NoRestart) { $helperArgs += '--no-restart' }
& $Python @helperArgs
exit $LASTEXITCODE
