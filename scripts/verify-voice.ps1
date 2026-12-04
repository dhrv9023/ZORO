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

Write-Host "`n== Python packages ==" -ForegroundColor Cyan
$probe = @'
import importlib.util, sys
for name in ("sounddevice", "faster_whisper", "ctranslate2", "piper", "openwakeword", "numpy"):
    print(f"{name:<15}", "installed" if importlib.util.find_spec(name) else "MISSING")
try:
    import ctranslate2
    print("CUDA devices   ", ctranslate2.get_cuda_device_count())
except Exception as exc:
    print("CUDA devices    unknown:", exc)
'@
& $py -c $probe

Write-Host "`n== Engine status ==" -ForegroundColor Cyan
& $py -m zoro voice status
Add-Result 'voice status' ($LASTEXITCODE -eq 0)
Write-Host ''
& $py -m zoro voice devices
Add-Result 'audio devices listed' ($LASTEXITCODE -eq 0) 'needs sounddevice + a microphone and speaker'
Write-Host ''
& $py -m zoro voice voices
Add-Result 'speech voices installed' ($LASTEXITCODE -eq 0) 'needs piper-tts and a voice in %LOCALAPPDATA%\ZORO\voices'

if ($Tests) {
  Write-Host "`n== Voice tests (fake engines) ==" -ForegroundColor Cyan
  & $py -m pytest -q tests/test_voice_foundation.py tests/test_voice_audio.py tests/test_voice_stt.py tests/test_voice_tts.py tests/test_voice_manager.py tests/test_voice_wakeword.py tests/test_voice_cli.py tests/test_voice_security.py tests/test_voice_cancel_safety.py
  Add-Result 'voice tests' ($LASTEXITCODE -eq 0)
}

if ($Hardware) {
  Write-Host "`n== Microphone (speak for 3 seconds) ==" -ForegroundColor Cyan
  & $py -m zoro voice mic-test 3
  Add-Result 'microphone level' ($LASTEXITCODE -eq 0) 'a silent room can fail this: make some noise'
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
