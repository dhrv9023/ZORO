"""Phase 3.6: wake word. The "Hey Zoro" model itself cannot be tested here (none ships with ZORO);
these tests cover the adapter contract, the detection gate, and honest behaviour without a model."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.conftest import MemoryKeyring
from tests.test_orchestrator import Env
from tests.test_voice_manager import Rig, heard, run, utterance
from zoro.config import AppConfig
from zoro.voice.exceptions import ModelMissing, WakeWordUnavailable
from zoro.voice.fakes import FakeClock, FakeWakeWord, silence_blocks
from zoro.voice.state import VoiceState as S
from zoro.voice.wakeword import (
    FrameAggregator,
    OpenWakeWordEngine,
    WakeWordGate,
    sensitivity_to_threshold,
)

MODEL = "C:/models/hey_zoro.onnx"


@pytest.fixture
def env(config: AppConfig, keyring: MemoryKeyring) -> Env:
    return Env(config, keyring)


# --- pure pieces ---------------------------------------------------------------------------------


def test_sensitivity_maps_to_a_threshold() -> None:
    assert sensitivity_to_threshold(0.5) == 0.5
    assert sensitivity_to_threshold(0.0) == 0.9 and sensitivity_to_threshold(1.0) == 0.1
    assert sensitivity_to_threshold(5) == 0.1 and sensitivity_to_threshold(-5) == 0.9


def test_frame_aggregator_builds_80ms_frames_from_20ms_blocks() -> None:
    agg = FrameAggregator(1280)
    block = b"\x01\x00" * 320  # 20 ms at 16 kHz
    assert [len(f) for f in agg.add(block)] == []
    assert agg.add(block) == [] and agg.add(block) == []
    frames = agg.add(block)
    assert len(frames) == 1 and len(frames[0]) == 2560
    odd = FrameAggregator(1280)
    assert [len(f) for f in odd.add(b"\x00" * 5000)] == [2560]  # the remainder waits for more
    assert [len(f) for f in odd.add(b"\x00" * 120)] == [2560]
    agg.add(block)
    agg.clear()
    assert agg.add(block) == []


def test_gate_needs_consecutive_frames_and_respects_the_cooldown() -> None:
    clock = FakeClock()
    gate = WakeWordGate(threshold=0.5, cooldown_s=2.0, required_frames=2, clock=clock)
    assert [gate.update(s) for s in (0.9, 0.2, 0.9, 0.9)] == [
        False,
        False,
        False,
        True,
    ]  # one noisy frame is not enough
    assert [gate.update(0.9) for _ in range(5)] == [False] * 5  # cooling down
    clock.advance(2.1)
    assert gate.update(0.9) is False and gate.update(0.9) is True  # active again
    gate.reset()
    assert gate.update(0.4) is False  # below the threshold never counts


# --- the openWakeWord adapter against a fake library ---------------------------------------------


class FakeModelClass:
    last: FakeModelClass | None = None

    def __init__(self, wakeword_models: list[str], inference_framework: str) -> None:
        self.models, self.framework = wakeword_models, inference_framework
        self.scores: dict[str, float] = {"hey_zoro": 0.0}
        self.predicted: list[Any] = []
        self.resets = 0
        FakeModelClass.last = self

    def predict(self, audio: Any) -> dict[str, float]:
        self.predicted.append(audio)
        return self.scores

    def reset(self) -> None:
        self.resets += 1


def fake_loader(missing_package: bool = False, load_error: Exception | None = None) -> Any:
    def init(self: FakeModelClass, **kw: Any) -> None:
        if load_error:
            raise load_error
        FakeModelClass.__init__(self, **kw)

    model_class = type("Model", (FakeModelClass,), {"__init__": init})
    modules = {
        "openwakeword": SimpleNamespace(),
        "openwakeword.model": SimpleNamespace(Model=model_class),
        "numpy": SimpleNamespace(
            int16="int16", frombuffer=lambda raw, dtype: ("audio", len(raw), dtype)
        ),
    }

    def load(name: str) -> Any:
        if missing_package and name.startswith("openwakeword"):
            raise ImportError(name)
        return modules[name]

    return load


def test_status_is_honest_about_the_missing_model(config: AppConfig, tmp_path: Path) -> None:
    engine = OpenWakeWordEngine(config, fake_loader())
    none = engine.status(None)
    assert none.status == "not_configured" and "no built-in" in (none.hint or "").lower()
    assert "Hey Zoro" in none.detail
    gone = engine.status(str(tmp_path / "nope.onnx"))
    assert gone.status == "model_missing" and "nope.onnx" in gone.detail
    model = tmp_path / "hey_zoro.onnx"
    model.write_bytes(b"onnx")
    assert engine.status(str(model)).status == "ok"
    missing_pkg = OpenWakeWordEngine(config, fake_loader(missing_package=True))
    unavailable = missing_pkg.status(str(model))
    assert unavailable.status == "unavailable" and "voice-wake" in (unavailable.hint or "")


def test_default_engine_has_no_model_until_one_is_configured(config: AppConfig) -> None:
    # Whatever is installed on this machine, with no model path it must say "not configured".
    assert OpenWakeWordEngine(config).status(None).status == "not_configured"
    assert OpenWakeWordEngine(config).frame_samples == 1280


def test_load_process_reset_and_unload(config: AppConfig, tmp_path: Path) -> None:
    model = tmp_path / "hey_zoro.onnx"
    model.write_bytes(b"onnx")
    engine = OpenWakeWordEngine(config, fake_loader())
    with pytest.raises(WakeWordUnavailable):
        engine.process(b"\x00" * 2560)  # not loaded yet
    engine.load(str(model))
    fake = FakeModelClass.last
    assert fake is not None and fake.models == [str(model)] and fake.framework == "onnx"
    fake.scores = {"hey_zoro": 0.2, "other": 0.8}
    assert engine.process(b"\x00" * 2560) == 0.8  # the best score across loaded models
    assert fake.predicted[0] == ("audio", 2560, "int16")
    fake.scores = {}
    assert engine.process(b"\x00" * 2560) == 0.0
    engine.reset()
    assert fake.resets == 1
    engine.unload()
    with pytest.raises(WakeWordUnavailable):
        engine.process(b"\x00" * 2560)


def test_load_errors_are_explained(config: AppConfig, tmp_path: Path) -> None:
    with pytest.raises(ModelMissing):
        OpenWakeWordEngine(config, fake_loader()).load(str(tmp_path / "nope.onnx"))
    model = tmp_path / "bad.onnx"
    model.write_bytes(b"not a model")
    with pytest.raises(WakeWordUnavailable) as info:
        OpenWakeWordEngine(config, fake_loader(load_error=RuntimeError("bad onnx"))).load(
            str(model)
        )
    assert "could not be loaded" in info.value.message and info.value.hint
    with pytest.raises(WakeWordUnavailable) as info2:
        OpenWakeWordEngine(config, fake_loader(missing_package=True)).load(str(model))
    assert "voice-wake" in (info2.value.hint or "")


# --- the manager with a (fake) wake-word engine --------------------------------------------------


async def wake_rig(env: Env, scores: Any = None, **settings: Any) -> tuple[Rig, FakeWakeWord]:
    rig = Rig(env)
    wake = FakeWakeWord(scores)
    rig.engines.wake = wake
    await rig.start(voice_mode="wake_word", voice_wake_model_path=MODEL, **settings)
    return rig, wake


def test_wake_word_mode_is_unavailable_without_a_model(env: Env) -> None:
    from zoro.intelligence.providers.fake import reply

    async def scenario() -> None:
        rig = Rig(env)
        rig.engines.wake = FakeWakeWord()
        await rig.start()  # no model path configured
        rig.voice.set_mode("wake_word", True, None, False)
        error = await rig.until_event("voice.error")
        assert error["code"] == "wakeword_unavailable" and "wake-word model" in error["message"]
        assert error["hint"]  # says what is missing and what to do
        assert not rig.voice.snapshot()["session_active"] and rig.audio.inputs == []
        assert rig.voice.machine.state == S.IDLE
        # Push-to-talk is unaffected.
        rig.audio.script = utterance()
        rig.stt.results = [heard("still works")]
        env.fakes["ollama"].scripts = [reply("Yes it does work.")]
        rig.ptt()
        await rig.until_event("voice.speech.finished")
        await rig.stop()

    run(scenario)


def test_hey_zoro_flow(env: Env) -> None:
    from zoro.intelligence.providers.fake import reply

    async def scenario() -> None:
        rig, wake = await wake_rig(env, lambda i: 0.95 if i in (5, 6) else 0.0)
        rig.audio.script_queue = [silence_blocks(1.0) + utterance(), []]
        rig.stt.results = [heard("what is the time")]
        env.fakes["ollama"].scripts = [reply("It is half past two.")]
        rig.voice.set_mode("wake_word", True, None, False)
        await rig.until_event("voice.speech.finished")
        await rig.until(
            lambda: rig.voice.machine.state == S.WAKE_WORD_LISTENING and rig.voice._reply is None
        )
        detected = rig.all("voice.wakeword.detected")[0]["data"]
        assert detected["manual"] is False and detected["score"] == 0.95
        assert rig.states() == [
            "idle",
            "wake_word_listening",
            "listening",
            "recording",
            "transcribing",
            "thinking",
            "speaking",
            "wake_word_listening",
        ]
        assert wake.loaded_path == MODEL
        assert env.fakes["ollama"].requests[0].messages[-1].text() == "what is the time"
        # The microphone is closed while ZORO thinks and speaks, then listens for the phrase again.
        for e in rig.all("voice.state"):
            if e["data"]["state"] in ("transcribing", "thinking", "speaking"):
                assert e["data"]["mic_active"] is False
        await rig.until(lambda: len(rig.audio.inputs) == 2 and rig.voice.snapshot()["mic_active"])
        rig.voice.set_mode("wake_word", False, None, False)
        ended = await rig.until_event("voice.session", count=2)
        assert ended["reason"] == "user"
        await rig.until_rest()
        assert all(i.closed for i in rig.audio.inputs) and wake.unloaded >= 1
        assert env.svc.settings.get().voice_mode == "wake_word"
        await rig.stop()

    run(scenario)


def test_one_activation_per_cooldown(env: Env) -> None:
    from zoro.intelligence.providers.fake import reply

    async def scenario() -> None:
        rig, _ = await wake_rig(env, lambda i: 0.95 if i < 12 else 0.0, voice_wake_cooldown_s=5.0)
        rig.audio.script_queue = [silence_blocks(0.2) + utterance(), []]
        rig.stt.results = [heard("hello zoro")]
        env.fakes["ollama"].scripts = [reply("Hello, how can I help?")]
        rig.voice.set_mode("wake_word", True, None, False)
        await rig.until_event("voice.speech.finished")
        assert len(rig.all("voice.wakeword.detected")) == 1  # a long, loud phrase woke it once
        rig.voice.set_mode("wake_word", False, None, False)
        await rig.until_event("voice.session", count=2)
        await rig.stop()

    run(scenario)


def test_waking_without_a_request_counts_as_a_false_activation(env: Env) -> None:
    async def scenario() -> None:
        rig, _ = await wake_rig(env, lambda i: 0.95 if i in (2, 3) else 0.0)
        rig.audio.script_queue = [[], []]  # nothing but a quiet room after the "wake phrase"
        rig.voice.set_mode("wake_word", True, None, False)
        timeout = await rig.until_event("voice.wakeword.timeout")
        assert timeout["false_activations"] == 1 and rig.voice.false_activations == 1
        assert (
            rig.stt.calls == [] and env.fakes["ollama"].requests == []
        )  # nothing was sent anywhere
        await rig.until(lambda: rig.voice.machine.state == S.WAKE_WORD_LISTENING)
        assert rig.voice.snapshot()["session_active"]  # still listening for the phrase
        rig.voice.set_mode("wake_word", False, None, False)
        await rig.until_event("voice.session", count=2)
        await rig.stop()

    run(scenario)


def test_mic_button_is_a_manual_activation(env: Env) -> None:
    from zoro.intelligence.providers.fake import reply

    async def scenario() -> None:
        rig, _ = await wake_rig(env)  # the phrase is never "heard"
        rig.audio.script_queue = [silence_blocks(0.2), []]
        rig.audio.tail_silence_blocks = 0
        rig.stt.results = [heard("activated by hand")]
        env.fakes["ollama"].scripts = [reply("Hand activation works.")]
        rig.voice.set_mode("wake_word", True, None, False)
        await rig.until(
            lambda: rig.voice.machine.state == S.WAKE_WORD_LISTENING and rig.audio.inputs
        )
        rig.ptt()
        manual = await rig.until_event("voice.wakeword.detected")
        assert manual["manual"] is True and manual["score"] is None
        await rig.until(lambda: rig.voice.machine.state == S.LISTENING)
        rig.audio.inputs[0].inject(utterance())
        await rig.until_event("voice.speech.finished")
        assert env.fakes["ollama"].requests[0].messages[-1].text() == "activated by hand"
        rig.voice.set_mode("wake_word", False, None, False)
        await rig.until_event("voice.session", count=2)
        await rig.stop()

    run(scenario)


def test_wake_word_can_start_with_the_app(env: Env) -> None:
    async def scenario() -> None:
        rig, wake = await wake_rig(env, wake_word_on_startup=True)
        rig.audio.tail_silence_blocks = 0
        await rig.until(lambda: rig.voice.machine.state == S.WAKE_WORD_LISTENING)
        assert rig.voice.snapshot()["session_active"] and wake.loaded_path == MODEL
        await rig.stop()

        # With no model configured, startup does not pretend: it explains and stays idle.
        quiet = Rig(env)
        quiet.engines.wake = FakeWakeWord()
        await quiet.start(
            voice_mode="wake_word", wake_word_on_startup=True, voice_wake_model_path=None
        )
        error = await quiet.until_event("voice.error")
        assert error["code"] == "wakeword_unavailable"
        assert quiet.voice.machine.state == S.IDLE and quiet.audio.inputs == []
        await quiet.stop()

    run(scenario)


def test_changing_the_model_restarts_the_wake_session(env: Env) -> None:
    from zoro.memory.settings_store import SettingsPatch

    async def scenario() -> None:
        rig, wake = await wake_rig(env)
        rig.audio.tail_silence_blocks = 0
        rig.voice.set_mode("wake_word", True, None, False)
        await rig.until(lambda: rig.voice.machine.state == S.WAKE_WORD_LISTENING)
        new = env.svc.settings.update(SettingsPatch(voice_wake_model_path="C:/models/other.onnx"))
        await rig.voice.apply_settings(new)
        await rig.until(lambda: wake.loaded_path == "C:/models/other.onnx")
        await rig.until(lambda: rig.voice.machine.state == S.WAKE_WORD_LISTENING)
        assert len(rig.all("voice.session")) == 3  # started, stopped, started again
        await rig.stop()

    run(scenario)


def test_saying_the_phrase_over_zoro_interrupts_it(env: Env) -> None:
    from zoro.intelligence.providers.fake import reply

    async def scenario() -> None:
        hot = {"on": False}
        rig, _ = await wake_rig(
            env, lambda i: 0.95 if (i in (2, 3) or hot["on"]) else 0.0, voice_barge_in=True
        )
        rig.audio.realtime_factor = 1.0
        rig.tts.seconds_per_sentence = 2.0
        rig.audio.script_queue = [silence_blocks(0.2) + utterance(), []]
        rig.stt.results = [heard("tell me a story")]
        env.fakes["ollama"].scripts = [reply("Once upon a time there was a robot named Zoro.")]
        rig.voice.set_mode("wake_word", True, None, False)
        await rig.until_event("voice.speech.started")
        await rig.until(lambda: len(rig.audio.inputs) >= 2)  # the barge-in listener opened the mic
        rig.audio.tail_silence_blocks = 0
        hot["on"] = True
        rig.audio.inputs[-1].inject(silence_blocks(0.6))
        interrupted = await rig.until_event("voice.speech.interrupted")
        assert interrupted["reason"] == "barge_in"
        assert any(e["data"].get("during") == "speech" for e in rig.all("voice.wakeword.detected"))
        hot["on"] = False
        await rig.until(
            lambda: rig.voice.machine.state == S.LISTENING
        )  # straight on to the request
        rig.voice.set_mode("wake_word", False, None, False)
        await rig.until_event("voice.session", count=2)
        await rig.stop()

    run(scenario)


def test_talking_over_zoro_in_continuous_mode_when_enabled(env: Env) -> None:
    from zoro.intelligence.providers.fake import reply
    from zoro.voice.fakes import speech_blocks

    async def scenario() -> None:
        rig = Rig(env)
        await rig.start(voice_barge_in=True)
        rig.audio.realtime_factor = 1.0
        rig.tts.seconds_per_sentence = 2.0
        rig.audio.script_queue = [utterance()]
        rig.stt.results = [heard("tell me a story")]
        env.fakes["ollama"].scripts = [reply("Once upon a time there was a robot named Zoro.")]
        rig.voice.set_mode("continuous", True, None, False)
        await rig.until_event("voice.speech.started")
        await rig.until(lambda: len(rig.audio.inputs) >= 2)
        rig.audio.tail_silence_blocks = 0
        rig.audio.inputs[-1].inject(speech_blocks(1.0))  # the user starts talking
        interrupted = await rig.until_event("voice.speech.interrupted")
        assert interrupted["reason"] == "barge_in"
        await rig.until(lambda: rig.voice.machine.state in (S.LISTENING, S.RECORDING))
        rig.voice.set_mode("continuous", False, None, False)
        await rig.until_event("voice.session", count=2)
        await asyncio.sleep(0.05)
        await rig.stop()

    run(scenario)


def test_barge_in_is_off_by_default(env: Env) -> None:
    from zoro.intelligence.providers.fake import reply

    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.realtime_factor = 1.0
        rig.tts.seconds_per_sentence = 0.5
        rig.audio.script_queue = [utterance(), []]
        rig.stt.results = [heard("hello there")]
        env.fakes["ollama"].scripts = [reply("Hello to you too, friend.")]
        rig.voice.set_mode("continuous", True, None, False)
        await rig.until_event("voice.speech.started")
        assert len(rig.audio.inputs) == 1 and not rig.voice.snapshot()["mic_active"]
        await rig.until_event("voice.speech.finished")
        rig.voice.set_mode("continuous", False, None, False)
        await rig.until_event("voice.session", count=2)
        await rig.stop()

    run(scenario)
