# ============================================================
#  Arrete les bots (les terminaux MetaTrader restent ouverts).
#
#  Les positions eventuellement ouvertes restent protegees par leur
#  stop loss / take profit cote serveur : un arret du bot ne laisse
#  jamais une position nue.
#
#  Usage :
#    .\scripts\stop_bots.ps1                  # arrete les bots
#    .\scripts\stop_bots.ps1 -WithTerminals   # arrete aussi MetaTrader
# ============================================================
param(
    [switch]$WithTerminals
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$logs = Join-Path $root "logs"

foreach ($name in @("10usd", "1000usd")) {
    $pidFile = Join-Path $logs "bot_$name.pid"
    if (-not (Test-Path $pidFile)) {
        Write-Host "bot $name : pas de pid enregistre"
        continue
    }
    $botPid = (Get-Content $pidFile | Select-Object -First 1)
    $proc = Get-Process -Id $botPid -ErrorAction SilentlyContinue
    if ($proc) {
        Stop-Process -Id $botPid -Force
        Write-Host "bot $name arrete (pid $botPid)" -ForegroundColor Green
    } else {
        Write-Host "bot $name : deja arrete"
    }
    Remove-Item $pidFile -ErrorAction SilentlyContinue
}

if ($WithTerminals) {
    foreach ($path in @(
        (Join-Path $env:LOCALAPPDATA "B_Trade\MT5-10usd\terminal64.exe"),
        (Join-Path $env:LOCALAPPDATA "B_Trade\MT5-1000usd\terminal64.exe")
    )) {
        foreach ($p in (Get-Process terminal64 -ErrorAction SilentlyContinue)) {
            try {
                if ($p.Path -and $p.Path.Equals($path, [System.StringComparison]::OrdinalIgnoreCase)) {
                    Stop-Process -Id $p.Id -Force
                    Write-Host "terminal arrete : $path"
                }
            } catch { }
        }
    }
}
