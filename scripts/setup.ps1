<#
.SYNOPSIS
  One-time setup: creates backend\.venv, installs Python and npm dependencies.
  Changes nothing outside the repository (no system or PATH changes).
.PARAMETER Gpu
  With -Voice: also install NVIDIA's CUDA libraries (about 1.2 GB) so speech recognition runs on
  an NVIDIA GPU. Without them ZORO uses the CPU.
.PARAMETER Voice
  Also install the optional voice packages (microphone, faster-whisper, Piper, openWakeWord).
  No speech model or voice is downloaded by this; see VOICE.md. Note: piper-tts 1.3+ is GPL-3.0.
#>
param([switch]$Voice, [switch]$Gpu)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root 'backend'
$desktop = Join-Path $root 'desktop'

function Find-Python {
  # A missing version makes `py` write to stderr. Under 'Stop', Windows PowerShell 5.1 turns that
  # into a terminating error even with 2>$null, which would skip the remaining versions.
  $ErrorActionPreference = 'Continue'
  if (Get-Command py -ErrorAction SilentlyContinue) {
    foreach ($v in '3.12', '3.11', '3.13') {
      & py "-$v" -c "import sys" 2>$null
      if ($LASTEXITCODE -eq 0) { return [pscustomobject]@{ Exe = 'py'; Args = @("-$v") } }
    }
  }
  $python = Get-Command python -ErrorAction SilentlyContinue
  if ($python -and $python.Source -notlike '*WindowsApps*') {
    $ok = & python -c "import sys; print(sys.version_info >= (3, 11))"
    if ($ok -eq 'True') { return [pscustomobject]@{ Exe = 'python'; Args = @() } }
  }
  throw 'Python 3.11+ not found. Install Python 3.12 from python.org (tick "Add to PATH").'
}

Write-Host '== Python backend ==' -ForegroundColor Cyan
$venvPython = Join-Path $backend '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPython)) {
  $py = Find-Python
  $pyArgs = @($py.Args)
  Write-Host "Creating venv with: $($py.Exe) $($pyArgs -join ' ')"
  & $py.Exe @pyArgs -m venv (Join-Path $backend '.venv')
  if ($LASTEXITCODE -ne 0) { throw 'venv creation failed' }
}
& $venvPython -m pip install --upgrade pip
& $venvPython -m pip install -e "$backend[dev]"
if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
if ($Voice) {
  Write-Host '== Voice packages (optional) ==' -ForegroundColor Cyan
  & $venvPython -m pip install -e "$backend[voice]"
  if ($LASTEXITCODE -ne 0) { throw 'voice pip install failed (see VOICE.md > Troubleshooting)' }
}

if ($Gpu) {
  Write-Host '== CUDA libraries for speech recognition (optional) ==' -ForegroundColor Cyan
  & $venvPython -m pip install -e "$backend[voice-gpu]"
  if ($LASTEXITCODE -ne 0) { throw 'CUDA library install failed' }
}

Write-Host '== Desktop (npm) ==' -ForegroundColor Cyan
Push-Location $desktop
try {
  npm install
  if ($LASTEXITCODE -ne 0) { throw 'npm install failed' }
} finally { Pop-Location }

Write-Host ''
Write-Host 'Setup complete. Next: .\scripts\verify.ps1   then   .\scripts\dev.ps1' -ForegroundColor Green
if (-not $Voice) { Write-Host 'Voice is optional: run .\scripts\setup.ps1 -Voice to add it (see VOICE.md).' }
