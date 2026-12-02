"""`python -m zoro voice ...` against fake engines (the real hardware run happens on the Victus)."""

from __future__ import annotations

from pathlib import Path

import pytest

from zoro.cli import voice_command
from zoro.config import AppConfig
from zoro.voice.exceptions import NoInputDevice
from zoro.voice.fakes import (
    FakeAudioBackend,
    FakeStt,
    FakeTts,
    FakeWakeWord,
    silence_blocks,
    speech_blocks,
)
from zoro.voice.manager import VoiceEngines
from zoro.voice.models import Transcript
from zoro.voice.transcription import ModelDownloader, is_downloaded


def make_engines(config: AppConfig) -> VoiceEngines:
    def fake_download(size: str, target: Path) -> None:
        target.mkdir(parents=True, exist_ok=True)
        (target / "config.json").write_text("{}")
        (target / "model.bin").write_bytes(b"x" * 100)

    return VoiceEngines(
        FakeAudioBackend(),
        FakeStt(),
        FakeTts(),
        FakeWakeWord(),
        ModelDownloader(config, fake_download),
    )


def test_devices_voices_and_status(config: AppConfig, capsys: pytest.CaptureFixture[str]) -> None:
    engines = make_engines(config)
    assert voice_command(["devices"], engines, config) == 0
    out = capsys.readouterr().out
    assert "Fake Microphone [default]" in out and "Fake Speakers" in out and "system default" in out
    assert voice_command(["voices"], engines, config) == 0
    assert "en_US-fake-medium" in capsys.readouterr().out
    assert voice_command(["status"], engines, config) == 0
    out = capsys.readouterr().out
    assert "microphone enabled : False" in out and "speech recognition" in out
    assert "not_configured" in out  # the wake word has no model


def test_unknown_commands_print_usage(
    config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    assert voice_command(["bogus"], make_engines(config), config) == 2
    assert "usage: python -m zoro voice" in capsys.readouterr().err
    assert voice_command([], make_engines(config), config) == 2


def test_missing_hardware_is_explained(
    config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    engines = make_engines(config)
    engines.audio.devices.clear()  # type: ignore[attr-defined]
    engines.tts.installed.clear()  # type: ignore[attr-defined]
    assert voice_command(["voices"], engines, config) == 1
    assert "No voices installed" in capsys.readouterr().out
    assert voice_command(["speak-test"], engines, config) == 1
    assert "No speech voice is installed" in capsys.readouterr().out
    engines.audio.open_error = NoInputDevice("No microphone was found.", "Plug one in")  # type: ignore[attr-defined]
    assert voice_command(["mic-test", "1"], engines, config) == 1
    assert "No microphone was found" in capsys.readouterr().out


def test_mic_test_reports_the_level(config: AppConfig, capsys: pytest.CaptureFixture[str]) -> None:
    engines = make_engines(config)
    engines.audio.script = speech_blocks(1.0)  # type: ignore[attr-defined]
    assert voice_command(["mic-test", "1"], engines, config) == 0
    out = capsys.readouterr().out
    assert "Microphone open at 16000 Hz" in out and "peak level" in out and "dropped 0" in out
    silent = make_engines(config)
    assert voice_command(["mic-test", "1"], silent, config) == 1  # a dead microphone is a failure


def test_speak_test_plays_through_the_speaker(
    config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    engines = make_engines(config)
    assert voice_command(["speak-test", "Testing", "one", "two."], engines, config) == 0
    assert "Spoke with en_US-fake-medium" in capsys.readouterr().out
    assert engines.tts.spoken[0][0] == "Testing one two."  # type: ignore[attr-defined]
    assert engines.audio.outputs[0].total_bytes > 0  # type: ignore[attr-defined]


def test_stt_test_records_and_transcribes(
    config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    engines = make_engines(config)
    engines.audio.script = speech_blocks(0.6) + silence_blocks(1.2)  # type: ignore[attr-defined]
    engines.stt.results = [  # type: ignore[attr-defined]
        Transcript(
            text="namaste zoro",
            language="hi",
            language_probability=0.8,
            device="cpu",
            fallback_reason="the CUDA libraries were not found",
        )
    ]
    assert voice_command(["stt-test", "5"], engines, config) == 0
    out = capsys.readouterr().out
    assert (
        "namaste zoro" in out and "Ran on cpu" in out and "GPU not used: the CUDA libraries" in out
    )


def test_download_asks_first_and_shows_the_size(
    config: AppConfig, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    engines = make_engines(config)
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert voice_command(["download-stt", "tiny"], engines, config) == 1
    out = capsys.readouterr().out
    assert "75 MB" in out and "Cancelled" in out and not is_downloaded(config, "tiny")
    assert voice_command(["download-stt", "tiny", "--yes"], engines, config) == 0
    assert is_downloaded(config, "tiny")
    assert voice_command(["download-stt", "huge", "--yes"], engines, config) == 2
