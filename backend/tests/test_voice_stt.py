"""Phase 3.3: speech-to-text (language planning, model store and downloader, the faster-whisper
engine against a fake `faster_whisper`, CPU fallback, cancellation). No model or GPU is used."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from zoro.config import AppConfig
from zoro.memory.settings_store import UserSettings
from zoro.voice.cancel import CancelToken
from zoro.voice.config import HINGLISH_PROMPT, stt_models_dir
from zoro.voice.exceptions import (
    Cancelled,
    EngineUnavailable,
    GpuOutOfMemory,
    ModelDownloadFailed,
    ModelMissing,
    TranscriptionFailed,
)
from zoro.voice.models import TranscribeRequest
from zoro.voice.transcription import (
    FasterWhisperEngine,
    ModelDownloader,
    build_request,
    catalog,
    is_downloaded,
    language_plan,
    model_dir,
)


def run(fn: Callable[[], Awaitable[Any]]) -> Any:
    return asyncio.run(fn())


def install_model(config: AppConfig, size: str = "small") -> None:
    folder = model_dir(config, size)
    folder.mkdir(parents=True)
    (folder / "config.json").write_text("{}")
    (folder / "model.bin").write_bytes(b"x" * 1_500_000)


PCM = b"\x01\x00" * 16000  # one second of (fake) 16 kHz audio


# --- language and request planning ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("language", "voice_language", "expected"),
    [
        ("auto", "inherit", (None, None)),
        ("en", "inherit", ("en", None)),
        ("hi", "inherit", ("hi", None)),
        ("hinglish", "inherit", ("hi", HINGLISH_PROMPT)),
        ("en", "hi", ("hi", None)),  # the voice setting overrides the general one
        ("hi", "auto", (None, None)),
        ("auto", "hinglish", ("hi", HINGLISH_PROMPT)),
        ("hi", "en", ("en", None)),
    ],
)
def test_language_plan(
    language: str, voice_language: str, expected: tuple[str | None, str | None]
) -> None:
    settings = UserSettings(language=language, voice_language=voice_language)  # type: ignore[arg-type]
    assert language_plan(settings) == expected


def test_build_request_follows_settings() -> None:
    request = build_request(
        UserSettings(voice_stt_model="base", voice_stt_device="cpu", voice_stt_quality="fast")
    )
    assert (request.model, request.device, request.quality) == ("base", "cpu", "fast")
    assert request.language is None and request.prompt is None


# --- model store and downloader ------------------------------------------------------------------


def test_model_store_and_catalog(config: AppConfig) -> None:
    assert not is_downloaded(config, "small")
    install_model(config, "small")
    assert is_downloaded(config, "small") and not is_downloaded(config, "base")
    by_size = {m.size: m for m in catalog(config, "small")}
    assert by_size["small"].downloaded and by_size["small"].selected
    assert by_size["small"].installed_mb is not None and by_size["small"].installed_mb > 0
    assert by_size["base"].installed_mb is None and not by_size["base"].selected
    assert by_size["medium"].approx_download_mb > by_size["tiny"].approx_download_mb
    # An interrupted download (a .partial folder) never counts as installed.
    (stt_models_dir(config) / "tiny.partial").mkdir()
    (stt_models_dir(config) / "tiny.partial" / "model.bin").write_bytes(b"x")
    assert not is_downloaded(config, "tiny")


def _write_model(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    (target / "config.json").write_text("{}")
    (target / "model.bin").write_bytes(b"y" * 5000)


def test_download_success_reports_progress_and_installs(config: AppConfig) -> None:
    async def scenario() -> None:
        progress: list[tuple[int, int]] = []

        def slow_download(size: str, target: Path) -> None:
            _write_model(target)
            time.sleep(0.7)  # long enough for at least one progress poll

        downloader = ModelDownloader(config, slow_download)
        folder = await downloader.download(
            "base", CancelToken(), lambda done, total: progress.append((done, total))
        )
        assert folder == model_dir(config, "base") and is_downloaded(config, "base")
        assert not folder.with_name("base.partial").exists()
        assert progress[0][1] == 145_000_000  # the documented approximate size
        assert progress[-1][0] == progress[-1][1] > 0  # final report is the real size on disk
        assert downloader.active is None

    run(scenario)


def test_download_failure_keeps_partial_and_is_retryable(config: AppConfig) -> None:
    async def scenario() -> None:
        calls = {"n": 0}

        def flaky(size: str, target: Path) -> None:
            calls["n"] += 1
            if calls["n"] == 1:
                target.mkdir(parents=True, exist_ok=True)
                (target / "model.bin.part").write_bytes(b"z" * 10)
                raise OSError("connection reset")
            _write_model(target)

        downloader = ModelDownloader(config, flaky)
        with pytest.raises(ModelDownloadFailed) as info:
            await downloader.download("tiny", CancelToken())
        assert "connection reset" in info.value.message and info.value.hint
        assert not is_downloaded(config, "tiny") and downloader.active is None
        assert model_dir(config, "tiny").with_name("tiny.partial").exists()  # kept for resuming
        await downloader.download("tiny", CancelToken())
        assert is_downloaded(config, "tiny")

    run(scenario)


def test_download_rejects_incomplete_unknown_and_concurrent(config: AppConfig) -> None:
    async def scenario() -> None:
        def incomplete(size: str, target: Path) -> None:
            target.mkdir(parents=True, exist_ok=True)
            (target / "config.json").write_text("{}")

        with pytest.raises(ModelDownloadFailed):
            await ModelDownloader(config, incomplete).download("tiny", CancelToken())
        assert not is_downloaded(config, "tiny")
        with pytest.raises(ModelDownloadFailed):
            await ModelDownloader(config, incomplete).download("huge", CancelToken())

        def slow(size: str, target: Path) -> None:
            _write_model(target)
            time.sleep(0.8)

        downloader = ModelDownloader(config, slow)
        first = asyncio.ensure_future(downloader.download("base", CancelToken()))
        await asyncio.sleep(0.05)
        with pytest.raises(ModelDownloadFailed):
            await downloader.download("small", CancelToken())
        await first

    run(scenario)


def test_cancelled_download_keeps_guard_until_the_thread_ends(config: AppConfig) -> None:
    async def scenario() -> None:
        def slow(size: str, target: Path) -> None:
            _write_model(target)
            time.sleep(0.8)

        downloader = ModelDownloader(config, slow)
        token = CancelToken()
        asyncio.get_running_loop().call_later(0.1, token.cancel)
        with pytest.raises(Cancelled):
            await downloader.download("base", token)
        assert downloader.active == "base"  # the worker is still running: no second download yet
        await asyncio.sleep(1.2)
        assert downloader.active is None and not is_downloaded(config, "base")

    run(scenario)


# --- faster-whisper engine against a fake library ------------------------------------------------


class Seg:
    def __init__(self, text: str, logprob: float = -0.2, no_speech: float = 0.01) -> None:
        self.text = text
        self.avg_logprob = logprob
        self.no_speech_prob = no_speech


class Arr:
    def __init__(self, raw: bytes) -> None:
        self.raw = raw

    def astype(self, _: Any) -> Arr:
        return self

    def __truediv__(self, _: float) -> Arr:
        return self


class FakeLib:
    """Stands in for faster_whisper, ctranslate2 and numpy; records every call."""

    def __init__(self) -> None:
        self.cuda_devices = 1
        self.fail_load: dict[str, Exception] = {}
        self.fail_run: dict[str, Exception] = {}
        self.segments: list[Seg] = [Seg("hello zoro")]
        self.language = "en"
        self.package_missing = False
        self.loads: list[tuple[str, str, str]] = []
        self.runs: list[dict[str, Any]] = []
        self.on_segment: Callable[[int], None] | None = None
        lib = self

        class WhisperModel:
            def __init__(
                self, path: str, device: str, compute_type: str, local_files_only: bool
            ) -> None:
                assert local_files_only is True  # never downloads behind the user's back
                if device in lib.fail_load:
                    raise lib.fail_load[device]
                self.device = device
                lib.loads.append((Path(path).name, device, compute_type))

            def transcribe(self, audio: Any, **kwargs: Any) -> tuple[Iterator[Seg], Any]:
                lib.runs.append({"device": self.device, **kwargs})
                if self.device in lib.fail_run:
                    raise lib.fail_run[self.device]

                def generate() -> Iterator[Seg]:
                    for index, seg in enumerate(lib.segments):
                        if lib.on_segment:
                            lib.on_segment(index)
                        yield seg

                info = SimpleNamespace(
                    language=lib.language, language_probability=0.93, duration=1.0
                )
                return generate(), info

        self.whisper = SimpleNamespace(WhisperModel=WhisperModel)
        self.ct2 = SimpleNamespace(get_cuda_device_count=lambda: self.cuda_devices)
        self.np = SimpleNamespace(
            int16="int16", float32="float32", frombuffer=lambda raw, dtype: Arr(raw)
        )

    def loader(self, name: str) -> Any:
        if name == "faster_whisper":
            if self.package_missing:
                raise ImportError("No module named 'faster_whisper'")
            return self.whisper
        if name == "ctranslate2":
            return self.ct2
        if name == "numpy":
            return self.np
        raise ImportError(name)


def make_engine(
    config: AppConfig, lib: FakeLib | None = None, size: str = "small"
) -> tuple[FasterWhisperEngine, FakeLib]:
    lib = lib or FakeLib()
    if not is_downloaded(config, size):
        install_model(config, size)
    return FasterWhisperEngine(config, lib.loader), lib


def req(**kw: Any) -> TranscribeRequest:
    return TranscribeRequest(**{"model": "small", **kw})


def test_transcribes_on_gpu_when_available_and_reuses_the_model(config: AppConfig) -> None:
    async def scenario() -> None:
        engine, lib = make_engine(config)
        first = await engine.transcribe(PCM, req(), CancelToken())
        await engine.transcribe(PCM, req(), CancelToken())
        assert lib.loads == [("small", "cuda", "int8_float16")]  # loaded once, reused
        assert first.text == "hello zoro" and first.language == "en"
        assert first.device == "cuda" and first.model == "small" and first.fallback_reason is None
        assert first.language_probability == pytest.approx(0.93) and first.elapsed_s >= 0
        assert not first.low_confidence
        await engine.unload()
        await engine.transcribe(PCM, req(), CancelToken())
        assert len(lib.loads) == 2  # unloading really releases it

    run(scenario)


def test_cpu_when_no_gpu_or_when_cpu_is_chosen(config: AppConfig) -> None:
    async def scenario() -> None:
        lib = FakeLib()
        lib.cuda_devices = 0
        engine, _ = make_engine(config, lib)
        result = await engine.transcribe(PCM, req(), CancelToken())
        assert lib.loads == [("small", "cpu", "int8")] and result.device == "cpu"
        assert result.fallback_reason is None  # no GPU was never an error

        lib2 = FakeLib()
        lib2.ct2 = SimpleNamespace(get_cuda_device_count=lambda: pytest.fail("must not probe CUDA"))
        engine2, _ = make_engine(config, lib2)
        await engine2.transcribe(PCM, req(device="cpu", compute="float16"), CancelToken())
        assert lib2.loads == [("small", "cpu", "int8")]  # float16 is not valid on the CPU

    run(scenario)


def test_gpu_load_failure_falls_back_to_cpu_and_says_why(config: AppConfig) -> None:
    async def scenario() -> None:
        lib = FakeLib()
        lib.fail_load["cuda"] = RuntimeError("CUDA failed with error out of memory")
        engine, _ = make_engine(config, lib)
        result = await engine.transcribe(PCM, req(device="cuda"), CancelToken())
        assert result.device == "cpu" and result.text == "hello zoro"
        assert result.fallback_reason and "out of memory" in result.fallback_reason
        status = engine.status(req(device="cuda"))
        assert status.status == "degraded" and "CPU" in status.detail
        before = len(lib.loads)
        await engine.transcribe(PCM, req(device="cuda"), CancelToken())
        assert len(lib.loads) == before  # does not retry CUDA (or reload) on every utterance

    run(scenario)


def test_gpu_failure_during_the_first_run_is_retried_on_cpu(config: AppConfig) -> None:
    async def scenario() -> None:
        lib = FakeLib()
        lib.fail_run["cuda"] = RuntimeError("Could not locate cudnn_ops64_9.dll")
        engine, _ = make_engine(config, lib)
        result = await engine.transcribe(PCM, req(), CancelToken())
        assert result.device == "cpu" and result.text == "hello zoro"
        assert result.fallback_reason and "cuDNN" in result.fallback_reason
        assert [load[1] for load in lib.loads] == ["cuda", "cpu"]
        # Choosing CUDA explicitly later is a fresh attempt.
        lib.fail_run.clear()
        again = await engine.transcribe(PCM, req(device="cuda"), CancelToken())
        assert again.device == "cuda"

    run(scenario)


def test_cpu_failures_are_reported_not_swallowed(config: AppConfig) -> None:
    async def scenario() -> None:
        lib = FakeLib()
        lib.cuda_devices = 0
        lib.fail_run["cpu"] = RuntimeError("something exploded")
        engine, _ = make_engine(config, lib)
        with pytest.raises(TranscriptionFailed) as info:
            await engine.transcribe(PCM, req(), CancelToken())
        assert "something exploded" in info.value.message

        lib2 = FakeLib()
        lib2.cuda_devices = 0
        lib2.fail_run["cpu"] = RuntimeError("alloc failed: out of memory")
        engine2, _ = make_engine(config, lib2)
        with pytest.raises(GpuOutOfMemory):
            await engine2.transcribe(PCM, req(), CancelToken())

        lib3 = FakeLib()
        lib3.fail_load["cpu"] = ValueError("corrupt model")
        lib3.cuda_devices = 0
        engine3, _ = make_engine(config, lib3)
        with pytest.raises(TranscriptionFailed) as info3:
            await engine3.transcribe(PCM, req(), CancelToken())
        assert "could not be loaded" in info3.value.message and info3.value.hint

    run(scenario)


def test_missing_model_and_missing_package(config: AppConfig) -> None:
    async def scenario() -> None:
        lib = FakeLib()
        engine = FasterWhisperEngine(config, lib.loader)  # nothing downloaded
        with pytest.raises(ModelMissing) as info:
            await engine.transcribe(PCM, req(), CancelToken())
        assert info.value.hint and lib.loads == []  # nothing loaded, nothing downloaded
        status = engine.status(req())
        assert status.status == "model_missing" and "485" in status.detail and status.hint

        gone = FakeLib()
        gone.package_missing = True
        engine2, _ = make_engine(config, gone, size="base")
        with pytest.raises(EngineUnavailable) as info2:
            await engine2.transcribe(PCM, req(model="base"), CancelToken())
        assert "voice-stt" in (info2.value.hint or "")
        assert engine2.status(req(model="base")).status == "unavailable"

    run(scenario)


def test_status_is_cheap_and_reports_the_plan(config: AppConfig) -> None:
    engine, lib = make_engine(config)
    status = engine.status(req(device="auto"))
    assert status.status == "ok" and status.info["planned_device"] == "cuda" and lib.loads == []
    assert status.info["loaded"] is False
    assert engine.status(req(device="cpu")).info["planned_device"] == "cpu"


def test_language_prompt_and_quality_reach_the_model(config: AppConfig) -> None:
    async def scenario() -> None:
        engine, lib = make_engine(config)
        await engine.transcribe(
            PCM, req(language="hi", prompt="Aaj weather", quality="accurate"), CancelToken()
        )
        await engine.transcribe(PCM, req(quality="fast"), CancelToken())
        first, second = lib.runs
        assert (first["language"], first["initial_prompt"], first["beam_size"]) == (
            "hi",
            "Aaj weather",
            5,
        )
        assert (second["language"], second["initial_prompt"], second["beam_size"]) == (
            None,
            None,
            1,
        )
        assert first["vad_filter"] is True and first["condition_on_previous_text"] is False

    run(scenario)


def test_transcript_quality_flags_and_filtering(config: AppConfig) -> None:
    async def scenario() -> None:
        lib = FakeLib()
        lib.language = "hi"
        lib.segments = [
            Seg("kal subah 9 baje"),
            Seg("remind karna"),
            Seg("Thank you.", no_speech=0.95),
        ]
        engine, _ = make_engine(config, lib)
        partials: list[str] = []
        result = await engine.transcribe(PCM, req(), CancelToken(), partials.append)
        assert (
            result.text == "kal subah 9 baje remind karna"
        )  # the likely-silence segment is dropped
        assert partials == ["kal subah 9 baje", "kal subah 9 baje remind karna"]  # cumulative text
        assert result.language == "hi" and not result.low_confidence

        lib.segments = [Seg("mumble mumble", logprob=-1.6)]
        assert (await engine.transcribe(PCM, req(), CancelToken())).low_confidence

        lib.segments = []  # silence
        empty = await engine.transcribe(PCM, req(), CancelToken())
        assert empty.text == "" and not empty.low_confidence

        lib.segments = [Seg("Thank you.", no_speech=0.9)]
        assert (await engine.transcribe(PCM, req(), CancelToken())).text == ""

    run(scenario)


def test_cancelling_during_transcription(config: AppConfig) -> None:
    async def scenario() -> None:
        lib = FakeLib()
        lib.segments = [Seg("one"), Seg("two"), Seg("three")]
        engine, _ = make_engine(config, lib)
        token = CancelToken()
        seen: list[str] = []

        def on_partial(text: str) -> None:
            seen.append(text)
            token.cancel("user")  # cancelled after the first segment was decoded

        with pytest.raises(Cancelled):
            await engine.transcribe(PCM, req(), token, on_partial)
        assert seen == ["one"]
        # The engine is still usable afterwards (the lock was released, the model kept).
        again = await engine.transcribe(PCM, req(), CancelToken())
        assert again.text == "one two three"

        already = CancelToken()
        already.cancel()
        with pytest.raises(Cancelled):
            await engine.transcribe(PCM, req(), already)

    run(scenario)


def test_changing_model_reloads(config: AppConfig) -> None:
    async def scenario() -> None:
        engine, lib = make_engine(config)
        install_model(config, "base")
        await engine.transcribe(PCM, req(model="small"), CancelToken())
        await engine.transcribe(PCM, req(model="base"), CancelToken())
        assert [load[0] for load in lib.loads] == ["small", "base"]

    run(scenario)
