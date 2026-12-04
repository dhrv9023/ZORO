"""Model integrity, CUDA library discovery, Hindi/Urdu handling and speaking-voice choice."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from zoro.config import AppConfig
from zoro.voice import transcription
from zoro.voice.cancel import CancelToken
from zoro.voice.manager import _spoken_language
from zoro.voice.models import TranscribeRequest
from zoro.voice.transcription import (
    FasterWhisperEngine,
    ModelDownloader,
    add_cuda_library_dirs,
    folder_problem,
    is_downloaded,
    model_dir,
)
from zoro.voice.tts import PiperEngine


def fake_model(folder: Path, weights: bytes = b"w" * 64) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.json").write_text("{}")
    (folder / "model.bin").write_bytes(weights)


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (lambda f: (f / "model.bin").write_bytes(b""), "model.bin is empty"),
        (lambda f: (f / "config.json").write_text("{not json"), "config.json is damaged"),
        (lambda f: (f / "model.bin").unlink(), "model.bin is missing"),
    ],
)
def test_empty_or_damaged_model_files_are_not_an_installed_model(
    config: AppConfig, damage: Any, reason: str
) -> None:
    folder = model_dir(config, "small")
    fake_model(folder)
    assert is_downloaded(config, "small")
    damage(folder)
    assert folder_problem(folder) == reason and not is_downloaded(config, "small")
    status = FasterWhisperEngine(config).status(
        TranscribeRequest(model="small", device="cpu", compute="auto", quality="fast")
    )
    assert status.status in ("model_missing", "unavailable")


def test_download_records_sizes_so_truncation_is_noticed(config: AppConfig) -> None:
    calls: list[str] = []

    def download(size: str, target: Path) -> None:
        calls.append(size)
        fake_model(target)

    downloader = ModelDownloader(config, download)
    folder = asyncio.run(downloader.download("tiny", CancelToken()))
    assert is_downloaded(config, "tiny")
    asyncio.run(downloader.download("tiny", CancelToken()))
    assert calls == ["tiny"]  # a complete model is never fetched again
    (folder / "model.bin").write_bytes(b"w" * 10)  # truncated afterwards
    assert not is_downloaded(config, "tiny")
    asyncio.run(downloader.download("tiny", CancelToken()))
    assert calls == ["tiny", "tiny"] and is_downloaded(config, "tiny")


def test_empty_voice_model_is_skipped_with_a_reason(config: AppConfig) -> None:
    engine = PiperEngine(config)
    engine.folder.mkdir(parents=True)
    (engine.folder / "en_US-x-medium.onnx").write_bytes(b"")
    (engine.folder / "en_US-x-medium.onnx.json").write_text(
        json.dumps({"audio": {"sample_rate": 22050}, "language": {"code": "en_US"}})
    )
    assert engine.voices() == []
    assert "empty" in engine.status().info["skipped"][0]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DLL search path")
def test_cuda_library_folders_are_added_to_path_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("cublas", "cudnn"):
        (tmp_path / name / "bin").mkdir(parents=True)
        (tmp_path / name / "bin" / f"{name}.dll").write_bytes(b"x")
    spec = SimpleNamespace(submodule_search_locations=[str(tmp_path)])
    monkeypatch.setattr(transcription.importlib.util, "find_spec", lambda name: spec)
    monkeypatch.setenv("PATH", "C:\\existing")
    assert len(add_cuda_library_dirs()) == 2
    add_cuda_library_dirs()
    parts = os.environ["PATH"].split(os.pathsep)
    assert len(parts) == 3 and parts[-1] == "C:\\existing"


class _Model:
    def __init__(self, detected: str, scores: list[tuple[str, float]] | None = None) -> None:
        self.detected = detected
        self.scores = scores or []
        self.calls: list[str | None] = []

    def transcribe(self, audio: Any, language: str | None = None, **kw: Any) -> Any:
        self.calls.append(language)
        found = language or self.detected
        segment = SimpleNamespace(text=f"[{found}]", avg_logprob=-0.1, no_speech_prob=0.0)
        return iter([segment]), SimpleNamespace(
            language=found,
            language_probability=1.0 if language else 0.47,
            duration=1.0,
            all_language_probs=self.scores,
        )


@pytest.mark.parametrize(
    ("requested", "detected", "calls"),
    [
        (None, "ur", [None, "hi"]),  # Hindi heard as Urdu is decoded again as Hindi
        (None, "en", [None]),
        (None, "hi", [None]),
        ("en", "ur", ["en"]),  # a chosen language is never overridden
    ],
)
def test_hindi_labelled_as_urdu_is_decoded_as_hindi(
    config: AppConfig, requested: str | None, detected: str, calls: list[str | None]
) -> None:
    pytest.importorskip("numpy")
    engine = FasterWhisperEngine(config)
    model = _Model(detected)
    request = TranscribeRequest(
        model="small", device="cpu", compute="auto", quality="fast", language=requested
    )
    result = engine._run(model, bytes(3200), request, CancelToken(), None)
    assert model.calls == calls and result.text == f"[{result.language}]"


@pytest.mark.parametrize(
    ("text", "turn", "voice_language"),
    [
        ("नमस्ते", "en", "hi"),
        ("Haan, main yahin hoon", "hi", "hinglish"),
        ("Sure, here it is", "en", "en"),
        ("42.", "hi", "hi"),
    ],
)
def test_the_speaking_voice_follows_the_script_of_the_reply(
    text: str, turn: str, voice_language: str
) -> None:
    assert _spoken_language(text, turn) == voice_language


def test_a_muted_microphone_is_below_the_silence_floor() -> None:
    from zoro.voice.config import SILENT_PEAK
    from zoro.voice.pcm import peak, tone

    muted = b"".join(v.to_bytes(2, "little", signed=True) for v in (1, 0, -2, 0) * 800)
    assert 0 < peak(muted) <= SILENT_PEAK
    assert peak(tone(220, 0.2, 16000, amplitude=0.005)) > SILENT_PEAK  # quiet is not muted


@pytest.mark.parametrize(
    ("scores", "chosen"),
    [
        ([("id", 0.47), ("hi", 0.2), ("en", 0.1)], "hi"),  # seen live with Hinglish
        ([("nl", 0.4), ("en", 0.3), ("hi", 0.05)], "en"),
        ([("pa", 0.5), ("en", 0.2), ("hi", 0.15), ("ur", 0.1)], "hi"),
        ([], "hi"),
    ],
)
def test_automatic_detection_only_chooses_english_or_hindi(
    config: AppConfig, scores: list[tuple[str, float]], chosen: str
) -> None:
    pytest.importorskip("numpy")
    model = _Model("id", scores)
    request = TranscribeRequest(model="small", device="cpu", compute="auto", quality="fast")
    result = FasterWhisperEngine(config)._run(model, bytes(3200), request, CancelToken(), None)
    assert model.calls == [None, chosen] and result.language == chosen
    assert result.language_probability == 0.47  # the real certainty, not the forced reading's
