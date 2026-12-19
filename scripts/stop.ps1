# ASCII only so Windows PowerShell 5.1 can parse this script without a BOM.
$ErrorActionPreference = "SilentlyContinue"
$root = Split-Path -Parent $PSScriptRoot
$pidFile = Join-Path $root "logs\assistant.pid"
$stopped = $false
$targets = @()
if (Test-Path -LiteralPath $pidFile) {
    $agentPid = [int](Get-Content -LiteralPath $pidFile -Raw)
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$agentPid"
    if ($proc -and $proc.CommandLine -match "assistant\.py") {
        $targets += $proc
    }
}
# Only match assistant.py launched from this project (the venv launcher and its child).
$all = Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'"
foreach ($p in $all) {
    if ($p.CommandLine -match "assistant\.py" -and ($p.CommandLine -match "lol" -or $p.ExecutablePath -match [regex]::Escape($root))) {
        if ($targets.ProcessId -notcontains $p.ProcessId) { $targets += $p }
    }
}
foreach ($p in $targets) {
    Stop-Process -Id $p.ProcessId -Force
    $stopped = $true
}
if (Test-Path -LiteralPath $pidFile) { Remove-Item -LiteralPath $pidFile -Force }
if ($stopped) { Write-Host "Hex Assistant stopped." } else { Write-Host "Hex Assistant is not running." }
