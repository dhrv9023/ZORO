<#
.SYNOPSIS
  Checks the toolchain and runs every automated ZORO check, then prints a pass/fail table.
  Run after .\scripts\setup.ps1. Read-only apart from build outputs and a temp data dir.
.PARAMETER SkipRust
  Skip `cargo check` (the slowest step on a cold cache).
.PARAMETER Live
  Also run live provider tests (`pytest -m live`): local Ollama, plus each cloud provider whose
  key is set in the environment. Free tiers/models only; the paid Claude test also needs
  ZORO_LIVE_PAID=1. Skipped providers are listed with the reason.
#>
param([switch]$SkipRust, [switch]$Live)
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root 'backend'
$desktop = Join-Path $root 'desktop'
$venvPython = Join-Path $backend '.venv\Scripts\python.exe'
$results = [System.Collections.Generic.List[object]]::new()

function Add-Result($name, $ok, $detail = '') {
  $results.Add([pscustomobject]@{ Check = $name; Result = $(if ($ok) { 'PASS' } else { 'FAIL' }); Detail = $detail })
}

function Invoke-Step($name, [scriptblock]$block) {
  Write-Host "`n== $name ==" -ForegroundColor Cyan
  & $block
  Add-Result $name ($LASTEXITCODE -eq 0) "exit $LASTEXITCODE"
}

Write-Host '== Toolchain ==' -ForegroundColor Cyan
$tools = [ordered]@{
  'python (venv)' = { & $venvPython --version }
  'node'          = { node --version }
  'npm'           = { npm --version }
  'rustc'         = { rustc --version }
  'cargo'         = { cargo --version }
  'git'           = { git --version }
  'ollama'        = { ollama --version }
  'nvidia-smi'    = { nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader }
}
foreach ($t in $tools.GetEnumerator()) {
  try { $v = (& $t.Value 2>$null | Select-Object -First 1); $ok = [bool]$v } catch { $ok = $false; $v = '' }
  "{0,-14} {1}" -f $t.Key, $(if ($ok) { $v } else { 'not found' })
}
Write-Host ("RAM: {0} GB" -f [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 1))

if (-not (Test-Path $venvPython)) { Write-Error 'backend\.venv missing. Run .\scripts\setup.ps1 first.'; exit 1 }

Push-Location $backend
Invoke-Step 'backend: ruff' { & $venvPython -m ruff check zoro tests }
Invoke-Step 'backend: mypy' { & $venvPython -m mypy }
Invoke-Step 'backend: pytest' { & $venvPython -m pytest }
if ($Live) {
  Invoke-Step 'backend: live providers' { & $venvPython -m pytest -m live -rsx }
}
Pop-Location

Write-Host "`n== backend: live smoke test ==" -ForegroundColor Cyan
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("zoro-smoke-" + [guid]::NewGuid())
$env:ZORO_DATA_DIR = $tmp; $env:ZORO_PORT = '8799'
$proc = Start-Process -FilePath $venvPython -ArgumentList '-m', 'zoro' -WorkingDirectory $backend -PassThru -WindowStyle Hidden
Remove-Item Env:ZORO_DATA_DIR, Env:ZORO_PORT
$smokeOk = $false; $detail = ''
try {
  $runtime = Join-Path $tmp 'runtime\backend.json'
  for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 250
    try { $h = Invoke-RestMethod 'http://127.0.0.1:8799/api/health' -TimeoutSec 2; if ($h.status -eq 'ok') { break } } catch {}
  }
  $token = (Get-Content $runtime -Raw | ConvertFrom-Json).token
  $status = Invoke-RestMethod 'http://127.0.0.1:8799/api/status' -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 5
  $unauth = try { Invoke-WebRequest 'http://127.0.0.1:8799/api/status' -UseBasicParsing -TimeoutSec 5; 200 } catch { $_.Exception.Response.StatusCode.value__ }
  $metrics = Invoke-RestMethod 'http://127.0.0.1:8799/api/system/metrics' -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 5
  $voice = Invoke-RestMethod 'http://127.0.0.1:8799/api/voice/status' -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 15
  $voiceUnauth = try { Invoke-WebRequest 'http://127.0.0.1:8799/api/voice/status' -UseBasicParsing -TimeoutSec 5; 200 } catch { $_.Exception.Response.StatusCode.value__ }
  "voice: state=$($voice.state)  stt=$($voice.engines.stt.status)  tts=$($voice.engines.tts.status)  wake=$($voice.engines.wake.status)" | Write-Host
  $status.components | Format-Table name, status, detail -AutoSize | Out-String | Write-Host
  "CPU {0}%  RAM {1}%  GPU {2}" -f $metrics.cpu_percent, $metrics.memory.percent, $(if ($metrics.gpu) { $metrics.gpu.name } else { 'none' }) | Write-Host
  # A fresh data directory must start with voice off.
  $smokeOk = ($h.status -eq 'ok') -and ($unauth -eq 401) -and ($voiceUnauth -eq 401) -and ($voice.state -eq 'disabled') -and ($metrics.memory.total -gt 0)
  $detail = "health=$($h.status) unauth=$unauth voiceUnauth=$voiceUnauth voice=$($voice.state)"
} catch {
  $detail = $_.Exception.Message
} finally {
  if ($proc -and -not $proc.HasExited) { Stop-Process -Id $proc.Id -Force }
  Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}
Add-Result 'backend: live smoke test' $smokeOk $detail

Push-Location $desktop
Invoke-Step 'desktop: typecheck' { npm run --silent typecheck }
Invoke-Step 'desktop: vitest' { npm test --silent }
Invoke-Step 'desktop: vite build' { npm run --silent build }
if (-not $SkipRust) {
  Push-Location 'src-tauri'
  Invoke-Step 'desktop: cargo check' { cargo check }
  Pop-Location
}
Pop-Location

Write-Host "`n== Summary ==" -ForegroundColor Cyan
$results | Format-Table -AutoSize
$failed = @($results | Where-Object Result -eq 'FAIL').Count
if ($failed) { Write-Host "$failed check(s) failed." -ForegroundColor Red; exit 1 }
Write-Host 'All checks passed.' -ForegroundColor Green
