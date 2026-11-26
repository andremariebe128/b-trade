# ============================================================
#  Etat des deux comptes demo et des bots.
#  Usage : .\scripts\status_bots.ps1
# ============================================================
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
python (Join-Path $PSScriptRoot "status_bots.py")
