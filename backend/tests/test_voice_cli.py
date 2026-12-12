"""`python -m zoro voice ...` against fake engines (the real hardware run happens on the Victus)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from zoro import cli
from zoro.cli import voice_command
from zoro.config import AppConfig
from zoro.voice.config import voices_dir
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
from zoro.voice.tts import PiperEngine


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


@pytest.fixture(autouse=True)
def _quick_mic_test(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "MIC_COUNTDOWN_S", 0)
    monkeypatch.setattr(cli, "MIC_BLOCK_TIMEOUT_S", 0.3)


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
    assert voice_command(["mic-test", "1"], engines, config) == 3  # device failure, not silence
    assert "No microphone was found" in capsys.readouterr().out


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
    assert engines.stt.calls[0].language == "en"  # type: ignore[attr-defined]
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


# --- `voice check`: what verify-voice.ps1 relies on ----------------------------------------------


def _importer(broken: dict[str, Exception]) -> Callable[[str], Any]:
    def load(name: str) -> Any:
        if name in broken:
            raise broken[name]
        return object()

    return load


def test_check_packages_fails_for_a_missing_or_unloadable_package(
    config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    engines = make_engines(config)
    assert voice_command(["check", "packages"], engines, config, _importer({})) == 0
    capsys.readouterr()
    broken = {"piper": ModuleNotFoundError("No module named 'piper'"),
              "ctranslate2": OSError("cannot load library")}
    assert voice_command(["check", "packages"], engines, config, _importer(broken)) == 1
    out = capsys.readouterr().out
    assert "piper" in out and "MISSING" in out and "voice-tts" in out
    assert "cannot load library" in out  # installed but not loadable is a failure too


def test_check_packages_does_not_fail_for_the_optional_wake_word(
    config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = {"openwakeword": ModuleNotFoundError("no")}
    engines = make_engines(config)
    assert voice_command(["check", "packages"], engines, config, _importer(broken)) == 0
    assert "missing (optional)" in capsys.readouterr().out


def test_check_model_reports_a_missing_speech_model(
    config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    engines = make_engines(config)
    assert voice_command(["check", "model"], engines, config) == 1
    out = capsys.readouterr().out
    assert "MISSING" in out and "485 MB" in out and "download-stt small" in out
    assert voice_command(["download-stt", "small", "--yes"], engines, config) == 0
    assert voice_command(["check", "model"], engines, config) == 0


def test_check_voices_looks_for_both_voice_files(
    config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    engines = make_engines(config)
    engines.tts = PiperEngine(config)  # the real discovery, on an empty folder
    assert voice_command(["check", "voices"], engines, config) == 1
    folder = voices_dir(config)
    assert str(folder) in capsys.readouterr().out
    folder.mkdir(parents=True)
    (folder / "en_US-test-medium.onnx").write_bytes(b"onnx")  # the model without its config
    assert voice_command(["check", "voices"], engines, config) == 1
    assert "en_US-test-medium.onnx.json" in capsys.readouterr().out
    (folder / "en_US-test-medium.onnx.json").write_text(
        '{"audio": {"sample_rate": 22050}, "language": {"code": "en_US"}}'
    )
    assert voice_command(["check", "voices"], engines, config) == 0


# --- the microphone test ------------------------------------------------------------


def mic_test(
    config: AppConfig, capsys: pytest.CaptureFixture[str], blocks: list[bytes], *args: str,
    tail: int = 400,
) -> tuple[int, str]:
    engines = make_engines(config)
    engines.audio.script = blocks  # type: ignore[attr-defined]
    engines.audio.tail_silence_blocks = tail  # type: ignore[attr-defined]
    code = voice_command(["mic-test", "1", *args], engines, config)
    return code, capsys.readouterr().out


def test_mic_test_prompts_and_reports_device_rate_and_levels(
    config: AppConfig, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "MIC_COUNTDOWN_S", 1)
    code, out = mic_test(config, capsys, speech_blocks(1.0))
    assert code == 0 and "SIGNAL DETECTED" in out
    assert out.index("Get ready to speak") < out.index("SPEAK NOW")
    assert "Fake Microphone (system default" in out
    assert "16000 Hz (requested 16000 Hz)" in out
    assert "rms 0.2" in out and "Peak            : 0.3" in out  # a 0.3 amplitude tone
    assert "does not show that speech is understood" in out


def test_mic_test_tells_silence_quiet_and_device_failure_apart(
    config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = mic_test(config, capsys, silence_blocks(1.0))
    assert code == 1 and "NO SIGNAL" in out and "DEVICE FAILURE" not in out
    # 0.0008 peak is about 0.00057 RMS: under the medium minimum, yet not a muted microphone
    code, out = mic_test(config, capsys, speech_blocks(1.0, amplitude=0.0008))
    assert code == 1 and "TOO QUIET" in out and "SIGNAL DETECTED" not in out
    code, out = mic_test(config, capsys, speech_blocks(0.1) + silence_blocks(1.0))
    assert code == 1 and "TOO QUIET" in out  # one click is not speech
    code, out = mic_test(config, capsys, [], tail=0)  # opens, but delivers nothing: must not hang
    assert code == 3 and "DEVICE FAILURE" in out and "no audio arrived" in out


def test_mic_test_survives_open_errors_and_honours_the_rate(
    config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    engines = make_engines(config)

    def explode(*args: object) -> None:
        raise RuntimeError("driver exploded")

    engines.audio.open_input = explode  # type: ignore[attr-defined,method-assign,assignment]
    assert voice_command(["mic-test", "1"], engines, config) == 3
    assert "driver exploded" in capsys.readouterr().out
    code, out = mic_test(config, capsys, speech_blocks(1.0, rate=48000), "--rate", "48000")
    assert "48000 Hz (requested 48000 Hz)" in out
    assert voice_command(["mic-test", "--rate", "44100"], make_engines(config), config) == 2
