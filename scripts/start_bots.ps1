# ============================================================
#  Demarre les deux bots de trading demo (10 USD et 1 000 USD).
#
#  Usage :
#    .\scripts\start_bots.ps1              # ordres demo reels
#    .\scripts\start_bots.ps1 -DryRun      # signaux seulement, aucun ordre
#
#  Chaque bot tourne dans son propre terminal MetaTrader portable
#  (instance separee = un compte par terminal).
# ============================================================
param(
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$logs = Join-Path $root "logs"
New-Item -ItemType Directory -Force -Path $logs | Out-Null

$python = (Get-Command python).Source
$local = $env:LOCALAPPDATA

$bots = @(
    @{
        Name     = "10usd"
        Config   = "configs/live_10usd.toml"
        Terminal = Join-Path $local "B_Trade\MT5-10usd\terminal64.exe"
        Label    = "compte 486164348 (10 USD)"
    },
    @{
        Name     = "1000usd"
        Config   = "configs/live_1000usd.toml"
        Terminal = Join-Path $local "B_Trade\MT5-1000usd\terminal64.exe"
        Label    = "compte 486163218 (1 000 USD)"
    }
)

function Test-TerminalRunning([string]$path) {
    foreach ($p in (Get-Process terminal64 -ErrorAction SilentlyContinue)) {
        try {
            if ($p.Path -and $p.Path.Equals($path, [System.StringComparison]::OrdinalIgnoreCase)) {
                return $true
            }
        } catch {
            # Processus d'un autre utilisateur : .Path inaccessible, on ignore.
        }
    }
    return $false
}

function Test-BotRunning([string]$name) {
    $pidFile = Join-Path $logs "bot_$name.pid"
    if (-not (Test-Path $pidFile)) { return $false }
    $botPid = (Get-Content $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if (-not $botPid) { return $false }
    return [bool](Get-Process -Id $botPid -ErrorAction SilentlyContinue)
}

foreach ($bot in $bots) {
    Write-Host ""
    Write-Host "=== $($bot.Label) ===" -ForegroundColor Cyan

    if (Test-BotRunning $bot.Name) {
        Write-Host "  deja en cours (voir logs\bot_$($bot.Name).log)" -ForegroundColor Yellow
        continue
    }

    if (-not (Test-Path $bot.Terminal)) {
        Write-Host "  terminal introuvable : $($bot.Terminal)" -ForegroundColor Red
        continue
    }

    if (-not (Test-TerminalRunning $bot.Terminal)) {
        Write-Host "  demarrage du terminal MetaTrader..."
        Start-Process -FilePath $bot.Terminal -ArgumentList "/portable"
        Start-Sleep -Seconds 15
    } else {
        Write-Host "  terminal deja ouvert"
    }

    $modeArgs = if ($DryRun) { @("--dry-run") } else { @() }
    $outLog = Join-Path $logs "bot_$($bot.Name).out.log"
    $errLog = Join-Path $logs "bot_$($bot.Name).log"

    $proc = Start-Process -FilePath $python `
        -ArgumentList (@("-u", "scripts/supervise.py", $bot.Config) + $modeArgs) `
        -WorkingDirectory $root `
        -RedirectStandardOutput $outLog `
        -RedirectStandardError $errLog `
        -WindowStyle Hidden `
        -PassThru

    $proc.Id | Set-Content -Path (Join-Path $logs "bot_$($bot.Name).pid")
    $label = if ($DryRun) { "DRY-RUN" } else { "DEMO LIVE" }
    Write-Host "  bot demarre (pid $($proc.Id), $label)" -ForegroundColor Green
    Write-Host "  logs : logs\bot_$($bot.Name).log"
}

Write-Host ""
Write-Host "Etat : .\scripts\status_bots.ps1" -ForegroundColor Gray
Write-Host "Arret : .\scripts\stop_bots.ps1" -ForegroundColor Gray
Write-Host ""
