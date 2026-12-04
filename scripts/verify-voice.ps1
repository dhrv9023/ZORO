<#
.SYNOPSIS
  Checks the voice subsystem on this PC (the Victus). Safe to run: it only reads devices and, with
  -Hardware, briefly opens the microphone and speaker. Nothing is recorded to disk and nothing is
  downloaded (use `python -m zoro voice download-stt <size>` for that).
.PARAMETER Hardware
  Also run the interactive checks: microphone level, a spoken sentence, and a 5-second transcription.
.PARAMETER Tests
  Also run the voice test files (fake engines; takes about a minute).
#>
param([switch]$Hardware, [switch]$Tests)
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root 'backend'
$py = Join-Path $backend '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { Write-Error 'backend\.venv missing. Run .\scripts\setup.ps1 -Voice first.'; exit 1 }
$results = [System.Collections.Generic.List[object]]::new()
function Add-Result($name, $ok, $detail = '') { $results.Add([pscustomobject]@{ Check = $name; Result = $(if ($ok) { 'PASS' } else { 'FAIL' }); Detail = $detail }) }

Push-Location $backend
Write-Host '== Machine ==' -ForegroundColor Cyan
try { nvidia-smi --query-gpu=name,memory.total,memory.used,driver_version --format=csv,noheader } catch { 'nvidia-smi not found (CPU-only is fine)' }
try { ollama --version } catch { 'ollama not found' }

# The checks live in Python (`zoro voice check`): inline Python passed with -c loses its quotes
# in Windows PowerShell 5.1.
Write-Host "`n== Python packages ==" -ForegroundColor Cyan
& $py -m zoro voice check packages
Add-Result 'voice packages import' ($LASTEXITCODE -eq 0) 'install with .\scripts\setup.ps1 -Voice'
try { & $py -c 'import ctranslate2; print(ctranslate2.get_cuda_device_count())' 2>$null | ForEach-Object { "CUDA devices    $_" } } catch { 'CUDA devices    unknown' }

Write-Host "`n== Engine status ==" -ForegroundColor Cyan
& $py -m zoro voice status
Add-Result 'voice status' ($LASTEXITCODE -eq 0)
Write-Host ''
& $py -m zoro voice devices
Add-Result 'audio devices listed' ($LASTEXITCODE -eq 0) 'needs sounddevice + a microphone and speaker'
Write-Host ''
& $py -m zoro voice check model
Add-Result 'speech model downloaded' ($LASTEXITCODE -eq 0) 'python -m zoro voice download-stt <size>'
Write-Host ''
& $py -m zoro voice check voices
Add-Result 'speech voice files' ($LASTEXITCODE -eq 0) 'a .onnx and .onnx.json in %LOCALAPPDATA%\ZORO\voices'

if ($Tests) {
  Write-Host "`n== Voice tests (fake engines) ==" -ForegroundColor Cyan
  & $py -m pytest -q tests/test_voice_foundation.py tests/test_voice_audio.py tests/test_voice_stt.py tests/test_voice_tts.py tests/test_voice_manager.py tests/test_voice_wakeword.py tests/test_voice_cli.py tests/test_voice_security.py tests/test_voice_cancel_safety.py tests/test_voice_models.py
  Add-Result 'voice tests' ($LASTEXITCODE -eq 0)
}

if ($Hardware) {
  Write-Host "`n== Microphone (wait for SPEAK NOW) ==" -ForegroundColor Cyan
  & $py -m zoro voice mic-test 5
  $mic = $LASTEXITCODE
  Add-Result 'microphone level' ($mic -eq 0) $(if ($mic -eq 0) { 'sound reached ZORO (not a recognition check)' } elseif ($mic -eq 1) { 'silent or too quiet' } elseif ($mic -eq 3) { 'device failure' } else { "the test itself failed (exit $mic)" })
  Write-Host "`n== Speaker ==" -ForegroundColor Cyan
  & $py -m zoro voice speak-test
  Add-Result 'speaks aloud' ($LASTEXITCODE -eq 0) 'did you HEAR it? this only checks it ran'
  Write-Host "`n== Speech recognition (say something in English, Hindi or Hinglish) ==" -ForegroundColor Cyan
  & $py -m zoro voice stt-test 6
  Add-Result 'transcription' ($LASTEXITCODE -eq 0) 'needs a downloaded model: python -m zoro voice download-stt small'
}
Pop-Location

Write-Host "`n== Summary ==" -ForegroundColor Cyan
$results | Format-Table -AutoSize
Write-Host 'PASS means the command ran. Judge audio quality, language and latency yourself and record them in progress.md.'
if (@($results | Where-Object Result -eq 'FAIL').Count) { exit 1 }
