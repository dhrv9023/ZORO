<#
.SYNOPSIS
  Runs ZORO in development mode (Vite + Tauri). The desktop shell starts the Python
  backend from backend\.venv automatically.
.PARAMETER BackendOnly
  Run only the Python backend in this console (useful for API work and log watching).
#>
param([switch]$BackendOnly)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $root 'backend\.venv\Scripts\python.exe'

if (-not (Test-Path $venvPython)) { throw 'backend\.venv missing. Run .\scripts\setup.ps1 first.' }

if ($BackendOnly) {
  Push-Location (Join-Path $root 'backend')
  try { & $venvPython -m zoro } finally { Pop-Location }
  return
}

Push-Location (Join-Path $root 'desktop')
try { npm run tauri dev } finally { Pop-Location }
