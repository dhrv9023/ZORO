"""Runs scripts/verify-voice.ps1 against an empty data folder (Windows, with a backend venv)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
SCRIPT = BACKEND.parent / "scripts" / "verify-voice.ps1"
VENV_PYTHON = BACKEND / ".venv" / "Scripts" / "python.exe"
POWERSHELL = shutil.which("powershell")

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or POWERSHELL is None or not VENV_PYTHON.is_file(),
    reason="needs Windows PowerShell and backend\\.venv",
)


def test_script_runs_cleanly_and_fails_when_model_and_voice_are_missing(tmp_path: Path) -> None:
    assert POWERSHELL is not None
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT)],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=180,
        env={**os.environ, "ZORO_DATA_DIR": str(tmp_path)},
    )
    output = result.stdout + result.stderr
    assert "SyntaxError" not in output and "Traceback" not in output, output
    summary = [line for line in result.stdout.splitlines() if " FAIL " in line]
    assert any(line.startswith("speech model downloaded") for line in summary), output
    assert any(line.startswith("speech voice files") for line in summary), output
    assert "voice packages import" in output
    assert result.returncode == 1  # failures reach the exit code, not only the table
