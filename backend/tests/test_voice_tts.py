"""Phase 3.4: text cleaning and sentence chunking, voice selection, the Piper engine (against a
fake `piper`), playback and interruption, and the speech pipeline. No speaker or model is used."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest

from zoro.config import AppConfig
from zoro.voice import pcm
from zoro.voice.cancel import CancelToken
from zoro.voice.config import DEFAULT_ENGLISH_VOICE, voices_dir
from zoro.voice.exceptions import (
    Cancelled,
    DeviceNotFound,
    EngineUnavailable,
    NoOutputDevice,
    SynthesisFailed,
    VoiceNotFound,
)
from zoro.voice.fakes import FakeAudioBackend, FakeOutput, FakeTts
from zoro.voice.interfaces import AudioChunk
from zoro.voice.models import VoiceInfo
from zoro.voice.playback import Player
from zoro.voice.speech import SentenceChunker, SpeechPipeline, choose_voice, clean_for_speech
from zoro.voice.tts import PiperEngine


def run(fn: Callable[[], Awaitable[Any]]) -> Any:
    return asyncio.run(fn())


# --- cleaning and chunking -----------------------------------------------------------------------


def chunked(parts: list[str]) -> list[str]:
    chunker = SentenceChunker()
    out: list[str] = []
    for part in parts:
        out += chunker.feed(part)
    return out + chunker.flush()


def test_clean_for_speech() -> None:
    raw = (
        "**Bold** and `code` and [a link](http://x.y/z), see https://example.com/page. Great 😀 job"
    )
    assert clean_for_speech(raw) == "Bold and code and a link, see a link. Great job"
    assert clean_for_speech("# Title\n- one\n- two\n1. three") == "Title one two three"
    assert clean_for_speech("call get_datetime now") == "call get_datetime now"  # snake_case stays
    assert clean_for_speech("आज मौसम कैसा है?") == "आज मौसम कैसा है?"
    assert clean_for_speech("  \n ") == ""


def test_chunks_a_stream_into_sentences() -> None:
    parts = ["Hello the", "re! How are", " you today? I am", " fine."]
    assert chunked(parts) == ["Hello there!", "How are you today?", "I am fine."]


def test_decimals_and_abbreviations_do_not_split() -> None:
    assert chunked(["The value is 3.5 percent. Then more."]) == [
        "The value is 3.5 percent.",
        "Then more.",
    ]
    assert chunked(["Dr. Smith arrived at 5 p.m. today. Then he left."]) == [
        "Dr. Smith arrived at 5 p.m. today.",
        "Then he left.",
    ]


def test_hindi_danda_and_devanagari() -> None:
    assert chunked(["आज मौसम अच्छा है। कल बारिश होगी।"]) == ["आज मौसम अच्छा है।", "कल बारिश होगी।"]


def test_short_sentences_are_joined_and_remainder_is_flushed() -> None:
    assert chunked(["Hi. ", "How are you doing today? "]) == ["Hi. How are you doing today?"]
    assert chunked(["no punctuation here"]) == ["no punctuation here"]
    assert chunked([]) == []


def test_code_blocks_are_not_read_aloud() -> None:
    sentences = chunked(["Here is code:\n```py", "thon\nprint('a. b')\n``", "`\nThat was it."])
    joined = " ".join(sentences)
    assert "print" not in joined and "code omitted" in joined
    assert sentences[0] == "Here is code:" and sentences[-1] == "That was it."


def test_long_text_without_punctuation_is_split_without_losing_words() -> None:
    text = " ".join(f"word{i}" for i in range(200))
    sentences = chunked([text])
    assert len(sentences) >= 3 and all(len(s) <= 330 for s in sentences)
    assert " ".join(sentences).split() == text.split()


# --- voice choice --------------------------------------------------------------------------------


def _voice(voice_id: str, code: str, family: str) -> VoiceInfo:
    return VoiceInfo(
        id=voice_id,
        name=voice_id,
        language=code,
        language_code=family,
        sample_rate=22050,
        engine="piper",
    )


EN = _voice("en_US-amy-medium", "en_US", "en")
EN2 = _voice("en_GB-alan-medium", "en_GB", "en")
HI = _voice("hi_IN-pratham-medium", "hi_IN", "hi")


def test_choose_voice() -> None:
    assert choose_voice([EN, HI], None, "en").voice == EN
    assert choose_voice([EN, HI], None, "hi").voice == HI
    assert (
        choose_voice([EN, EN2], EN2.id, "en").voice == EN2
    )  # the preferred voice wins when it fits
    assert (
        choose_voice([EN, HI], HI.id, "en").voice == EN
    )  # a Hindi preference is not used for English
    assert choose_voice([EN, HI], None, "hinglish").voice == EN  # default: English voice
    assert choose_voice([EN, HI], None, "hinglish", "hindi").voice == HI


def test_the_tested_english_voice_is_the_default_and_hindi_never_reads_english() -> None:
    ljspeech = _voice(DEFAULT_ENGLISH_VOICE, "en_US", "en")
    assert choose_voice([EN, HI, ljspeech], None, "en").voice == ljspeech
    assert choose_voice([EN, ljspeech], EN.id, "en").voice == EN  # a choice still wins
    only_hindi = choose_voice([HI], HI.id, "en")
    assert only_hindi.voice is None and "No English" in (only_hindi.notice or "")


def test_missing_hindi_voice_is_reported_not_faked() -> None:
    choice = choose_voice([EN], None, "hi")
    assert choice.voice == EN and choice.notice and "No Hindi voice" in choice.notice
    assert choose_voice([EN], None, "en").notice is None
    none = choose_voice([], None, "en")
    assert none.voice is None and none.notice


# --- Piper engine --------------------------------------------------------------------------------


def add_voice(config: AppConfig, voice_id: str, code: str = "en_US", rate: int = 22050) -> None:
    folder = voices_dir(config)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{voice_id}.onnx").write_bytes(b"onnx")
    family = code.split("_")[0]
    (folder / f"{voice_id}.onnx.json").write_text(
        json.dumps(
            {
                "audio": {"sample_rate": rate, "quality": "medium"},
                "language": {"code": code, "family": family},
            }
        )
    )


class FakePiper:
    def __init__(self, legacy: bool = False) -> None:
        self.loads: list[str] = []
        self.calls: list[tuple[str, float]] = []
        self.fail_load: Exception | None = None
        self.fail_synth: Exception | None = None
        self.chunk_count = 3
        self.on_chunk: Callable[[int], None] | None = None
        self.produced = 0
        self.missing = False
        outer = self

        class Config:
            def __init__(self, length_scale: float = 1.0) -> None:
                self.length_scale = length_scale

        class Voice:
            config = SimpleNamespace(length_scale=1.0, sample_rate=22050)

            def synthesize(self, text: str, syn_config: Any = None) -> Any:
                outer.calls.append((text, syn_config.length_scale))
                return self._gen()

            def synthesize_stream_raw(self, text: str, length_scale: float = 1.0) -> Any:
                outer.calls.append((text, length_scale))
                return (pcm.tone(300, 0.02, 22050) for _ in self._gen())

            def _gen(self) -> Any:
                if outer.fail_synth:
                    raise outer.fail_synth
                for i in range(outer.chunk_count):
                    outer.produced += 1
                    if outer.on_chunk:
                        outer.on_chunk(i)
                    yield SimpleNamespace(
                        audio_int16_bytes=pcm.tone(300, 0.02, 22050), sample_rate=22050
                    )

        class PiperVoice:
            @staticmethod
            def load(path: str) -> Voice:
                outer.loads.append(path)
                if outer.fail_load:
                    raise outer.fail_load
                return Voice()

        if legacy:
            Voice.synthesize = None  # type: ignore[assignment,method-assign]
            self.module = SimpleNamespace(PiperVoice=PiperVoice)
        else:
            self.module = SimpleNamespace(PiperVoice=PiperVoice, SynthesisConfig=Config)

    def loader(self, name: str) -> Any:
        if name != "piper" or self.missing:
            raise ImportError(name)
        return self.module


async def collect(
    engine: PiperEngine,
    text: str = "hello",
    voice: str = "en_US-amy-medium",
    speed: float = 1.0,
    cancel: CancelToken | None = None,
) -> list[AudioChunk]:
    return [c async for c in engine.synthesize(text, voice, speed, cancel or CancelToken())]


def test_piper_discovers_only_voices_that_are_really_there(config: AppConfig) -> None:
    folder = voices_dir(config)
    add_voice(config, "en_US-amy-medium")
    add_voice(config, "hi_IN-pratham-medium", "hi_IN")
    (folder / "en_GB-nojson-low.onnx").write_bytes(b"onnx")  # no config: language unknown, skipped
    (folder / "bad name!.onnx").write_bytes(b"onnx")
    (folder / "broken-voice-low.onnx").write_bytes(b"onnx")
    (folder / "broken-voice-low.onnx.json").write_text("{not json")
    engine = PiperEngine(config, FakePiper().loader)
    voices = engine.voices()
    assert [(v.id, v.language_code, v.sample_rate) for v in voices] == [
        ("en_US-amy-medium", "en", 22050),
        ("hi_IN-pratham-medium", "hi", 22050),
    ]
    status = engine.status()
    assert status.status == "ok" and status.info["languages"] == ["en", "hi"]
    assert len(status.info["skipped"]) == 3


def test_piper_status_when_nothing_is_installed(config: AppConfig) -> None:
    engine = PiperEngine(config, FakePiper().loader)
    status = engine.status()
    assert status.status == "model_missing" and str(voices_dir(config)) in (status.hint or "")
    assert engine.voices() == []
    missing = FakePiper()
    missing.missing = True
    add_voice(config, "en_US-amy-medium")
    gone = PiperEngine(config, missing.loader).status()
    assert gone.status == "unavailable" and "voice-tts" in (gone.hint or "")


def test_piper_synthesises_with_speed_and_caches_the_voice(config: AppConfig) -> None:
    async def scenario() -> None:
        add_voice(config, "en_US-amy-medium")
        fake = FakePiper()
        engine = PiperEngine(config, fake.loader)
        chunks = await collect(engine, "Hello there", speed=2.0)
        assert len(chunks) == 3 and all(c.sample_rate == 22050 and len(c.pcm) > 0 for c in chunks)
        assert fake.calls == [("Hello there", 0.5)]  # twice as fast = half the length scale
        await collect(engine, "again", speed=0.5)
        assert fake.calls[-1] == ("again", 2.0) and len(fake.loads) == 1  # model loaded once

    run(scenario)


def test_piper_legacy_api(config: AppConfig) -> None:
    async def scenario() -> None:
        add_voice(config, "en_US-amy-medium")
        fake = FakePiper(legacy=True)
        chunks = await collect(PiperEngine(config, fake.loader), "Hello", speed=1.0)
        assert len(chunks) == 3 and chunks[0].sample_rate == 22050

    run(scenario)


def test_piper_errors(config: AppConfig) -> None:
    async def scenario() -> None:
        add_voice(config, "en_US-amy-medium")
        with pytest.raises(VoiceNotFound) as info:
            await collect(PiperEngine(config, FakePiper().loader), voice="hi_IN-ghost-medium")
        assert str(voices_dir(config)) in (info.value.hint or "")

        broken = FakePiper()
        broken.fail_load = RuntimeError("onnx file truncated")
        with pytest.raises(SynthesisFailed) as info2:
            await collect(PiperEngine(config, broken.loader))
        assert "truncated" in info2.value.message

        failing = FakePiper()
        failing.fail_synth = RuntimeError("espeak data missing")
        with pytest.raises(SynthesisFailed) as info3:
            await collect(PiperEngine(config, failing.loader))
        assert "espeak" in info3.value.message

        gone = FakePiper()
        gone.missing = True
        with pytest.raises(EngineUnavailable):
            await collect(PiperEngine(config, gone.loader))

    run(scenario)


def test_piper_keeps_at_most_max_loaded_voices(config: AppConfig) -> None:
    async def scenario() -> None:
        for name in ("en_US-a-medium", "en_US-b-medium", "en_US-c-medium"):
            add_voice(config, name)
        fake = FakePiper()
        engine = PiperEngine(config, fake.loader, max_loaded=2)
        for name in ("en_US-a-medium", "en_US-b-medium", "en_US-c-medium", "en_US-a-medium"):
            await collect(engine, voice=name)
        assert len(fake.loads) == 4  # "a" was evicted by "c" and had to be loaded again
        assert len(engine._loaded) == 2
        await engine.unload()
        assert engine._loaded == {}

    run(scenario)


def test_piper_cancellation_and_early_close_stop_the_worker(config: AppConfig) -> None:
    async def scenario() -> None:
        add_voice(config, "en_US-amy-medium")
        fake = FakePiper()
        fake.chunk_count = 100_000
        fake.on_chunk = lambda i: time.sleep(0.0005)
        engine = PiperEngine(config, fake.loader)

        token = CancelToken()
        seen = 0
        with pytest.raises(Cancelled):
            async for _ in engine.synthesize("long", "en_US-amy-medium", 1.0, token):
                seen += 1
                if seen == 3:
                    token.cancel("user")
        await asyncio.sleep(0.1)
        produced = fake.produced
        await asyncio.sleep(0.1)
        assert fake.produced == produced and produced < 200  # the worker really stopped

        fake.produced = 0
        gen = engine.synthesize("long", "en_US-amy-medium", 1.0, CancelToken())
        await gen.__anext__()
        await gen.aclose()  # the consumer walks away
        await asyncio.sleep(0.1)
        produced = fake.produced
        await asyncio.sleep(0.1)
        assert fake.produced == produced and produced < 200

    run(scenario)


# --- playback ------------------------------------------------------------------------------------


async def audio(chunks: int, seconds: float = 0.25, rate: int = 22050) -> Any:
    for _ in range(chunks):
        yield AudioChunk(pcm.tone(300, seconds, rate, amplitude=0.4), rate)


def make_player(
    backend: FakeAudioBackend,
    device: str | None = None,
    volume: float = 1.0,
    levels: list[float] | None = None,
) -> Player:
    return Player(
        backend, lambda: device, lambda: volume, levels.append if levels is not None else None
    )


def test_player_plays_everything_applies_volume_and_reports_levels() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        levels: list[float] = []
        player = make_player(backend, "Fake Speakers", volume=0.5, levels=levels)
        stats = await player.play(audio(2), CancelToken())
        out = backend.outputs[0]
        assert out.total_bytes == 2 * int(0.25 * 22050) * 2 and out.closed and not out.aborted
        assert stats.audio_s == pytest.approx(0.5, abs=0.01)
        full = pcm.rms(pcm.tone(300, 0.1, 22050, amplitude=0.4))
        assert pcm.rms(out.written[0]) == pytest.approx(full / 2, rel=0.05)
        assert max(levels) > 0 and levels[-1] == 0.0 and not player.active

    run(scenario)


def test_player_reopens_for_a_new_sample_rate_and_reports_device_problems() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        player = make_player(backend)

        async def mixed() -> Any:
            yield AudioChunk(pcm.tone(300, 0.1, 22050), 22050)
            yield AudioChunk(pcm.tone(300, 0.1, 16000), 16000)

        await player.play(mixed(), CancelToken())
        assert [o.sample_rate for o in backend.outputs] == [22050, 16000]
        assert all(o.closed for o in backend.outputs)

        with pytest.raises(DeviceNotFound):
            await make_player(backend, "Unplugged Speakers").play(audio(1), CancelToken())
        backend.output_error = NoOutputDevice("No speaker")
        player = make_player(backend)
        with pytest.raises(NoOutputDevice):
            await player.play(audio(1), CancelToken())
        assert not player.active  # a failure leaves the player usable

    run(scenario)


def test_stopping_playback_is_immediate() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        backend.realtime_factor = 1.0  # writes take as long as the audio they carry
        player = make_player(backend)
        token = CancelToken()
        task = asyncio.ensure_future(player.play(audio(1, seconds=3.0), token))
        await asyncio.sleep(0.25)
        assert player.active
        stopped_at = time.perf_counter()
        player.stop(token)
        with pytest.raises(Cancelled):
            await task
        assert time.perf_counter() - stopped_at < 0.3  # not 3 seconds
        out = backend.outputs[0]
        assert out.aborted and out.closed and out.total_bytes < 0.8 * 22050 * 2

    run(scenario)


def test_stop_only_affects_the_playback_it_was_asked_about() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        backend.realtime_factor = 1.0
        player = make_player(backend)
        token = CancelToken()
        task = asyncio.ensure_future(player.play(audio(1, seconds=0.4), token))
        await asyncio.sleep(0.1)
        player.stop(CancelToken())  # some other, finished activity
        assert not token.cancelled
        await task
        assert not backend.outputs[0].aborted
        player.stop()  # nothing playing: harmless

    run(scenario)


def test_two_replies_never_play_at_the_same_time() -> None:
    async def scenario() -> None:
        class Tracking(FakeAudioBackend):
            def __init__(self) -> None:
                super().__init__()
                self.open_when_opened: list[int] = []

            def open_output(self, device: str | None, sample_rate: int) -> FakeOutput:
                self.open_when_opened.append(sum(not o.closed for o in self.outputs))
                return super().open_output(device, sample_rate)  # type: ignore[return-value]

        backend = Tracking()
        backend.realtime_factor = 1.0
        player = make_player(backend)
        first = asyncio.ensure_future(player.play(audio(1, seconds=0.2), CancelToken()))
        second = asyncio.ensure_future(player.play(audio(1, seconds=0.2), CancelToken()))
        await asyncio.gather(first, second)
        assert backend.open_when_opened == [0, 0]  # the second opened only after the first closed

    run(scenario)


# --- speech pipeline -----------------------------------------------------------------------------


def make_pipeline(
    tts: FakeTts,
    backend: FakeAudioBackend,
    on_start: Callable[[], None] | None = None,
    speed: float = 1.0,
) -> SpeechPipeline:
    player = make_player(backend)
    return SpeechPipeline(tts, player, tts.voices()[0], speed, on_start, prefetch_chunks=2)


def test_pipeline_speaks_a_streamed_reply_in_order() -> None:
    async def scenario() -> None:
        backend, tts = FakeAudioBackend(), FakeTts()
        starts: list[bool] = []
        pipeline = make_pipeline(tts, backend, lambda: starts.append(True), speed=1.25)
        pipeline.start()
        for part in [
            "**Sure.** I can ",
            "do that. It will take ",
            "a moment, see https://x.y/z today.",
        ]:
            pipeline.feed(part)
            await asyncio.sleep(0)
        pipeline.end_text()
        outcome = await pipeline.wait()
        assert outcome.status == "finished" and starts == [True]
        spoken = [text for text, _, _ in tts.spoken]
        assert spoken == ["Sure. I can do that.", "It will take a moment, see a link today."]
        assert all(speed == 1.25 for _, _, speed in tts.spoken)
        assert backend.outputs[0].total_bytes > 0 and len(backend.outputs) == 1
        assert (
            outcome.timing.tts_first_audio_ms is not None and outcome.timing.playback_ms is not None
        )

    run(scenario)


def test_pipeline_with_nothing_to_say_opens_no_speaker() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        pipeline = make_pipeline(FakeTts(), backend)
        pipeline.start()
        pipeline.feed("   **  **  ")
        pipeline.end_text()
        assert (await pipeline.wait()).status == "silent" and backend.outputs == []

    run(scenario)


def test_pipeline_cancel_stops_audio_and_further_synthesis() -> None:
    async def scenario() -> None:
        backend, tts = FakeAudioBackend(), FakeTts()
        backend.realtime_factor = 1.0
        tts.seconds_per_sentence = 0.6
        pipeline = make_pipeline(tts, backend)
        loop = asyncio.get_running_loop()
        pipeline._on_audio_start = lambda: loop.call_later(0.1, pipeline.cancel)
        pipeline.start()
        pipeline.feed(
            "First sentence is here. Second sentence follows. Third one too. Fourth as well."
        )
        pipeline.end_text()
        started = time.perf_counter()
        outcome = await pipeline.wait()
        assert outcome.status == "cancelled" and time.perf_counter() - started < 1.0
        assert len(tts.spoken) < 4 and backend.outputs[0].aborted
        pipeline.feed("ignored after cancel.")  # harmless
        assert pipeline.cancel_token.cancelled

    run(scenario)


def test_pipeline_reports_synthesis_and_device_failures() -> None:
    async def scenario() -> None:
        tts = FakeTts()
        tts.fail_with = VoiceNotFound("gone")
        pipeline = make_pipeline(tts, FakeAudioBackend())
        pipeline.start()
        pipeline.feed("Hello there, friend.")
        pipeline.end_text()
        outcome = await asyncio.wait_for(pipeline.wait(), 2)
        assert outcome.status == "failed" and isinstance(outcome.error, VoiceNotFound)

        backend = FakeAudioBackend()
        backend.output_error = NoOutputDevice("No speaker")
        pipeline2 = make_pipeline(FakeTts(), backend)
        pipeline2.start()
        pipeline2.feed("Hello there, friend.")
        pipeline2.end_text()
        outcome2 = await asyncio.wait_for(pipeline2.wait(), 2)
        assert outcome2.status == "failed" and isinstance(outcome2.error, NoOutputDevice)

    run(scenario)
