"""Phase 3.5: the voice manager driving the real Phase 2 orchestrator, with fake audio, speech
recognition and speech output. Covers push-to-talk, continuous conversation, interruption,
confirmation/retry, errors, privacy, and the REST/WebSocket surface."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ORIGIN, TOKEN, MemoryKeyring
from tests.test_orchestrator import Env
from zoro.app import create_app
from zoro.config import AppConfig
from zoro.intelligence.errors import Offline
from zoro.intelligence.orchestrator import Orchestrator
from zoro.intelligence.providers.fake import reply
from zoro.intelligence.types import Finished, TextDelta, ToolCall, Usage
from zoro.memory.settings_store import SettingsPatch
from zoro.voice import manager as manager_module
from zoro.voice.config import HINGLISH_PROMPT
from zoro.voice.exceptions import (
    MicrophonePermissionDenied,
    ModelMissing,
    NoInputDevice,
    NoOutputDevice,
)
from zoro.voice.fakes import FakeAudioBackend, FakeStt, FakeTts, silence_blocks, speech_blocks
from zoro.voice.manager import VoiceEngines, VoiceManager
from zoro.voice.models import Transcript, VoiceInfo
from zoro.voice.state import VoiceState as S
from zoro.voice.transcription import ModelDownloader


def run(fn: Callable[[], Awaitable[Any]]) -> Any:
    return asyncio.run(fn())


def utterance(seconds: float = 0.6) -> list[bytes]:
    return speech_blocks(seconds) + silence_blocks(1.0)


def heard(text: str, language: str = "en", **kw: Any) -> Transcript:
    return Transcript(
        text=text,
        language=language,
        language_probability=0.95,
        duration_s=1.0,
        device="cpu",
        model="small",
        **kw,
    )


class Rig:
    """A VoiceManager on the real orchestrator and database, with every engine faked."""

    def __init__(self, env: Env) -> None:
        self.env = env
        self.svc = env.svc
        self.audio = FakeAudioBackend()
        self.stt = FakeStt()
        self.tts = FakeTts()
        self.engines = VoiceEngines(self.audio, self.stt, self.tts)
        self.orch = Orchestrator(self.svc)
        self.voice = VoiceManager(self.svc, self.orch, self.engines)
        self.queue = self.svc.bus.subscribe()
        self.seen: list[dict[str, Any]] = []

    async def start(self, enabled: bool = True, **settings: Any) -> None:
        settings.setdefault("voice_tts_engine", "fake-tts")
        self.svc.settings.update(SettingsPatch(microphone_enabled=enabled, **settings))
        await self.voice.start()

    async def stop(self) -> None:
        await self.voice.aclose()
        await self.orch.aclose()

    def pump(self) -> None:
        while not self.queue.empty():
            self.seen.append(self.queue.get_nowait())

    async def until(self, predicate: Callable[[], bool], timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.pump()
            if predicate():
                return
            await asyncio.sleep(0.005)
        self.pump()
        raise AssertionError(f"condition not met; saw {self.kinds()[-25:]}")

    async def until_event(self, kind: str, timeout: float = 5.0, count: int = 1) -> dict[str, Any]:
        await self.until(lambda: len(self.all(kind)) >= count, timeout)
        return self.all(kind)[count - 1]["data"]

    async def until_rest(self, state: S = S.IDLE) -> None:
        await self.until(lambda: self.voice.machine.state == state and self.voice._reply is None)

    def all(self, kind: str) -> list[dict[str, Any]]:
        self.pump()
        return [e for e in self.seen if e["type"] == kind]

    def has(self, kind: str) -> bool:
        return bool(self.all(kind))

    def kinds(self) -> list[str]:
        return [e["type"] for e in self.seen if e["type"] not in ("voice.level", "system.metrics")]

    def states(self) -> list[str]:
        self.pump()
        out: list[str] = []
        for e in self.seen:
            if e["type"] == "voice.state" and (not out or out[-1] != e["data"]["state"]):
                out.append(e["data"]["state"])
        return out

    def ptt(self) -> None:
        self.voice.start_ptt(None, False)


@pytest.fixture
def env(config: AppConfig, keyring: MemoryKeyring) -> Env:
    return Env(config, keyring)


# --- push to talk, end to end -----------------------------------------------------------


def test_push_to_talk_runs_through_the_existing_orchestrator(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.script = utterance()
        rig.stt.results = [heard("what time is it")]
        env.fakes["ollama"].scripts = [reply("It is noon. Have a nice day.")]
        rig.ptt()
        await rig.until_event("voice.speech.finished")
        await rig.until_rest()

        assert rig.states() == [
            "idle",
            "listening",
            "recording",
            "transcribing",
            "thinking",
            "speaking",
            "idle",
        ]
        completed = rig.all("voice.transcription.completed")[0]["data"]
        assert completed["text"] == "what time is it" and completed["submitted"] is True
        assert completed["turn_id"].startswith("v") and not completed["needs_confirmation"]
        # The text went through the normal Phase 2 path: request, history and persistence.
        request = env.fakes["ollama"].requests[0]
        assert request.messages[-1].text() == "what time is it"
        done = rig.all("chat.done")[0]["data"]
        messages = env.svc.conversations.messages(done["conversation_id"])
        assert [(m.role, m.content) for m in messages] == [
            ("user", "what time is it"),
            ("assistant", "It is noon. Have a nice day."),
        ]
        # The reply was read aloud exactly as the AI wrote it.
        assert [t for t, _, _ in rig.tts.spoken] == ["It is noon. Have a nice day."]
        assert rig.audio.outputs[0].total_bytes > 0 and rig.audio.outputs[0].closed
        assert rig.audio.inputs[0].closed and not rig.voice.snapshot()["mic_active"]
        # Measured timings, all present.
        timing = rig.all("voice.timing")[0]["data"]
        assert all(
            timing[k] is not None and timing[k] >= 0
            for k in (
                "capture_ms",
                "transcribe_ms",
                "ai_first_token_ms",
                "ai_total_ms",
                "tts_first_audio_ms",
                "tts_total_ms",
                "playback_ms",
            )
        )
        await rig.stop()

    run(scenario)


def test_second_utterance_continues_the_same_conversation(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.script_queue = [utterance(), utterance()]
        rig.stt.results = [heard("first question"), heard("second question")]
        env.fakes["ollama"].scripts = [reply("First answer given."), reply("Second answer given.")]
        for n in (1, 2):
            rig.ptt()
            await rig.until_event("voice.speech.finished", count=n)
            await rig.until_rest()
        starts = rig.all("chat.start")
        assert starts[0]["data"]["conversation_id"] == starts[1]["data"]["conversation_id"]
        messages = env.svc.conversations.messages(starts[0]["data"]["conversation_id"])
        assert [m.role for m in messages] == ["user", "assistant", "user", "assistant"]
        await rig.stop()

    run(scenario)


def test_ui_chosen_conversation_is_used(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        existing = env.svc.conversations.create("earlier chat")
        rig.audio.script = utterance()
        rig.stt.results = [heard("hello again")]
        env.fakes["ollama"].scripts = [reply("Welcome back to the chat.")]
        rig.voice.start_ptt(existing, True)
        await rig.until_event("voice.speech.finished")
        assert rig.all("chat.start")[0]["data"]["conversation_id"] == existing
        await rig.stop()

    run(scenario)


# --- protections stay in force ----------------------------------------------------------


def test_voice_never_reaches_cloud_in_local_only_mode(env: Env) -> None:
    async def scenario() -> None:
        env.enable_cloud("auto", "groq")  # a key and consent exist ...
        env.svc.settings.update(
            SettingsPatch(ai_mode="local_only")
        )  # ... but the user chose local only
        rig = Rig(env)
        await rig.start()
        rig.audio.script = utterance()
        rig.stt.results = [heard("tell me something")]
        env.fakes["ollama"].scripts = [reply("Here is something local.")]
        rig.ptt()
        await rig.until_event("voice.speech.finished")
        assert env.fakes["groq"].requests == [] and env.fakes["claude"].requests == []
        settings = env.svc.settings.get()
        assert settings.ai_mode == "local_only"  # voice cannot change AI settings
        await rig.stop()

    run(scenario)


def test_budget_and_paid_rules_apply_to_voice(env: Env) -> None:
    async def scenario() -> None:
        env.enable_cloud("pinned", "claude", allow_paid=False)
        env.svc.settings.update(SettingsPatch(pinned_provider="claude"))
        rig = Rig(env)
        await rig.start()
        rig.audio.script = utterance()
        rig.stt.results = [heard("write me an essay")]
        env.fakes["ollama"].scripts = [reply("Local fallback answer.")]
        rig.ptt()
        await rig.until(lambda: rig.has("chat.done") or rig.has("chat.error"))
        await rig.until_rest()
        assert env.fakes["claude"].requests == []  # a paid model is never called without opt-in
        await rig.stop()

    run(scenario)


def test_tool_calls_go_through_the_existing_registry(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.script_queue = [utterance(), utterance(), utterance()]
        rig.stt.results = [
            heard("what day is it"),
            heard("tell me a joke"),
            heard("delete everything"),
        ]
        env.fakes["ollama"].scripts = [
            [
                ToolCall(id="c1", name="get_datetime", arguments={}),
                Usage(5, 1),
                Finished("tool_use"),
            ],
            reply("It is Wednesday today."),
            [
                ToolCall(id="c2", name="run_shell", arguments={"cmd": "del *"}),
                Usage(5, 1),
                Finished("tool_use"),
            ],
            reply("I cannot do that."),
        ]
        for n in (1, 2, 3):
            rig.ptt()
            await rig.until_event("voice.speech.finished", count=n)
            await rig.until_rest()
        # An operation ZORO has no tool for is refused without asking a model.
        assert len(env.fakes["ollama"].requests) == 4
        assert "haven't done that" in " ".join(text for text, _, _ in rig.tts.spoken[-3:])
        tools = [(e["data"]["name"], e["data"]["status"]) for e in rig.all("chat.tool")]
        assert ("get_datetime", "ok") in tools
        assert ("run_shell", "error") in tools and (
            "run_shell",
            "ok",
        ) not in tools  # not registered
        await rig.stop()

    run(scenario)


def test_ai_errors_are_spoken_briefly(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.script = utterance()
        rig.stt.results = [heard("hello there")]
        env.fakes["ollama"].scripts = [[Offline("ollama", "Ollama is not running")]]
        rig.ptt()
        await rig.until_event("voice.speech.finished")
        spoken = " ".join(t for t, _, _ in rig.tts.spoken)
        assert spoken == "I can't reach the AI model. Is Ollama running?"
        assert rig.has("chat.error")
        await rig.stop()

    run(scenario)


# --- confirmation, retry, empty and cancelled recordings --------------------------------


def test_low_confidence_transcript_waits_for_confirmation(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.script = utterance()
        rig.stt.results = [heard("mumble mumble", low_confidence=True)]
        env.fakes["ollama"].scripts = [reply("Sure, I understood that.")]
        rig.ptt()
        completed = await rig.until_event("voice.transcription.completed")
        await rig.until_rest()
        assert completed["needs_confirmation"] and completed["submitted"] is False
        assert env.fakes["ollama"].requests == []  # nothing was sent to any model
        rig.voice.confirm("wrong-id")
        await rig.until_event("voice.error")
        assert rig.all("voice.error")[0]["data"]["code"] == "no_pending"
        rig.voice.confirm(completed["id"])
        await rig.until_event("voice.speech.finished")
        assert env.fakes["ollama"].requests[0].messages[-1].text() == "mumble mumble"
        await rig.stop()

    run(scenario)


def test_auto_send_off_always_asks_first(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start(voice_auto_send=False)
        rig.audio.script = utterance()
        rig.stt.results = [heard("open chrome")]
        rig.ptt()
        completed = await rig.until_event("voice.transcription.completed")
        assert completed["needs_confirmation"] and env.fakes["ollama"].requests == []
        rig.voice.cancel()  # the user discards it
        await rig.until_event("voice.transcription.discarded")
        assert rig.voice._pending is None
        await rig.stop()

    run(scenario)


def test_retry_transcribes_the_kept_recording_again(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.script = utterance()
        rig.stt.results = [heard(""), heard("now it works")]
        env.fakes["ollama"].scripts = [reply("Glad that worked out.")]
        rig.ptt()
        failed = await rig.until_event("voice.transcription.failed")
        await rig.until_rest()
        assert failed["code"] == "empty"
        rig.voice.retry()
        await rig.until_event("voice.speech.finished")
        assert len(rig.stt.calls) == 2 and rig.stt.audio_sizes[0] == rig.stt.audio_sizes[1]
        assert len(rig.audio.inputs) == 1  # the microphone was not opened again
        await rig.stop()

    run(scenario)


def test_retry_with_nothing_kept_or_after_it_expired(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.voice.retry()
        assert (await rig.until_event("voice.error"))["code"] == "nothing_to_retry"
        rig.voice._last_pcm = (b"\x01\x00" * 100, time.monotonic() - 10_000)
        rig.voice.retry()
        await rig.until(lambda: len(rig.all("voice.error")) >= 2)
        assert rig.stt.calls == []
        await rig.stop()

    run(scenario)


def test_nothing_said_is_not_sent_to_speech_recognition(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.script = silence_blocks(1.0)
        rig.ptt()
        await rig.until(lambda: rig.has("voice.recording.started"))
        rig.voice.stop_recording()
        failed = await rig.until_event("voice.transcription.failed")
        await rig.until_rest()
        assert failed["code"] == "empty" and rig.stt.calls == []
        assert rig.audio.inputs[0].closed
        await rig.stop()

    run(scenario)


def test_cancelling_a_recording_discards_it(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.script = speech_blocks(5.0)
        rig.audio.tail_silence_blocks = 0
        rig.ptt()
        await rig.until(lambda: rig.voice.machine.state == S.RECORDING)
        rig.voice.cancel()
        stopped = await rig.until_event("voice.recording.stopped")
        await rig.until_rest()
        assert stopped["reason"] == "cancelled" and rig.stt.calls == []
        assert rig.audio.inputs[0].closed
        await rig.stop()

    run(scenario)


def test_recording_length_is_capped(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start(voice_max_record_s=3)
        rig.audio.script = speech_blocks(10.0)
        rig.audio.tail_silence_blocks = 0
        rig.stt.results = [heard("a very long monologue")]
        env.fakes["ollama"].scripts = [reply("That was long, thanks.")]
        rig.ptt()
        stopped = await rig.until_event("voice.recording.stopped")
        assert stopped["reason"] == "max_duration" and stopped["duration_s"] <= 3.05
        await rig.until(lambda: rig.stt.audio_sizes)
        assert rig.stt.audio_sizes[0] <= 3 * 32000 + 640
        await rig.until_event("voice.speech.finished")
        await rig.stop()

    run(scenario)


def test_language_settings_reach_speech_recognition(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start(language="hinglish")
        rig.audio.script = utterance()
        rig.stt.results = [heard("aaj weather kaisa hai", language="hi")]
        env.fakes["ollama"].scripts = [reply("Aaj mausam saaf hai, dost.")]
        rig.ptt()
        await rig.until_event("voice.speech.finished")
        request = rig.stt.calls[0]
        assert request.language == "hi" and request.prompt == HINGLISH_PROMPT
        assert request.model == "small" and request.device == "auto"
        assert rig.all("chat.start")[0]["data"]["language"] == "hinglish"
        await rig.stop()

    run(scenario)


# --- interruption -----------------------------------------------------------------------


def slow_reply() -> list[Any]:
    return [
        TextDelta("This is the first sentence of the answer. "),
        TextDelta("Here is another one. "),
        5.0,
        TextDelta("The rest never arrives."),
    ]


def test_interrupting_speech_is_immediate_and_keeps_the_conversation(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.realtime_factor = 1.0
        rig.tts.seconds_per_sentence = 1.5
        rig.audio.script = utterance()
        rig.stt.results = [heard("tell me a long story")]
        env.fakes["ollama"].scripts = [slow_reply()]
        rig.ptt()
        await rig.until_event("voice.speech.started")
        await asyncio.sleep(0.1)
        started = time.perf_counter()
        rig.voice.interrupt()
        await rig.until_event("voice.speech.interrupted")
        await rig.until_rest()
        assert time.perf_counter() - started < 1.0
        assert rig.audio.outputs[0].aborted and rig.audio.outputs[0].closed
        assert rig.states()[-3:] == ["speaking", "interrupted", "idle"]
        assert not rig.orch.busy  # the voice-started AI turn was cancelled too
        done = rig.all("chat.done")[0]["data"]
        assert done["status"] == "cancelled"
        messages = env.svc.conversations.messages(done["conversation_id"])
        assert messages[-1].role == "assistant" and messages[-1].status == "cancelled"
        assert messages[-1].content.startswith("This is the first sentence")
        await rig.stop()

    run(scenario)


def test_interrupt_does_not_cancel_a_typed_turn(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        env.fakes["ollama"].scripts = [[TextDelta("Typed answer "), 5.0, TextDelta("never")]]
        rig.orch.start("typed1", "typed question", None)
        await rig.until(lambda: rig.has("chat.delta"))
        rig.voice.interrupt()  # nothing is being spoken: must not touch the typed turn
        await asyncio.sleep(0.05)
        assert rig.orch.busy
        rig.orch.cancel("typed1")
        await rig.stop()

    run(scenario)


def test_pressing_the_mic_while_speaking_interrupts_and_listens(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.realtime_factor = 1.0
        rig.tts.seconds_per_sentence = 1.5
        rig.audio.script_queue = [utterance(), speech_blocks(5.0)]
        rig.audio.tail_silence_blocks = 0
        rig.stt.results = [heard("tell me a long story")]
        env.fakes["ollama"].scripts = [slow_reply()]
        rig.ptt()
        await rig.until_event("voice.speech.started")
        await rig.until(lambda: rig.audio.outputs)  # the speaker is open and playing
        rig.ptt()
        await rig.until_event("voice.speech.interrupted")
        await rig.until(lambda: rig.voice.machine.state == S.RECORDING)
        assert rig.states()[-4:] == ["speaking", "interrupted", "listening", "recording"]
        assert rig.audio.outputs[0].aborted
        rig.voice.cancel()
        await rig.stop()

    run(scenario)


def test_stop_in_the_chat_silences_a_spoken_reply(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.realtime_factor = 1.0
        rig.tts.seconds_per_sentence = 1.5
        rig.audio.script = utterance()
        rig.stt.results = [heard("tell me a long story")]
        env.fakes["ollama"].scripts = [slow_reply()]
        rig.ptt()
        started = await rig.until_event("voice.speech.started")
        rig.orch.cancel(rig.all("voice.transcription.completed")[0]["data"]["turn_id"])
        assert started["turn_id"]
        await rig.until_event("voice.speech.interrupted")
        await rig.until_rest()
        assert rig.audio.outputs[0].aborted
        await rig.stop()

    run(scenario)


def test_replies_never_speak_over_each_other(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)

        class Tracking(FakeAudioBackend):
            overlaps = 0

            def open_output(self, device: str | None, sample_rate: int) -> Any:
                if any(not o.closed for o in self.outputs):
                    Tracking.overlaps += 1
                return super().open_output(device, sample_rate)

        rig.audio = Tracking()
        rig.engines.audio = rig.audio
        rig.voice = VoiceManager(env.svc, rig.orch, rig.engines)
        await rig.start()
        rig.audio.realtime_factor = 1.0
        rig.tts.seconds_per_sentence = 0.4
        rig.audio.script_queue = [utterance(), utterance()]
        rig.stt.results = [heard("first question"), heard("second question")]
        env.fakes["ollama"].scripts = [
            reply("Here is the first long answer."),
            reply("Here is the second long answer."),
        ]
        rig.ptt()
        await rig.until_event("voice.speech.started")
        rig.ptt()  # a new request while the first is still being spoken
        await rig.until_event("voice.speech.finished")
        await rig.until_rest()
        assert Tracking.overlaps == 0
        await rig.stop()

    run(scenario)


def test_ptt_during_transcription_cancels_it_and_records_again(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.stt.delay_s = 0.5
        rig.audio.script_queue = [utterance(), utterance()]
        rig.stt.results = [heard("first one"), heard("second one")]
        env.fakes["ollama"].scripts = [reply("Heard the second one.")]
        rig.ptt()
        await rig.until(lambda: rig.voice.machine.state == S.TRANSCRIBING)
        rig.ptt()
        await rig.until_event("voice.speech.finished")
        texts = [e["data"]["text"] for e in rig.all("voice.transcription.completed")]
        assert texts == ["second one"]  # the first was cancelled, never submitted
        assert env.fakes["ollama"].requests[0].messages[-1].text() == "second one"
        await rig.stop()

    run(scenario)


def test_busy_orchestrator_keeps_the_transcript_for_later(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        env.fakes["ollama"].scripts = [
            [TextDelta("Typed answer "), 5.0],
            reply("Voice answer here."),
        ]
        rig.orch.start("typed1", "typed question", None)
        await rig.until(lambda: rig.has("chat.delta"))
        rig.audio.script = utterance()
        rig.stt.results = [heard("a spoken question")]
        rig.ptt()
        completed = await rig.until_event("voice.transcription.completed")
        await rig.until_rest()
        assert completed["submitted"] is False
        assert (await rig.until_event("voice.error"))["code"] == "busy"
        rig.orch.cancel("typed1")
        await rig.until(lambda: not rig.orch.busy)
        rig.voice.confirm(completed["id"])
        await rig.until_event("voice.speech.finished")
        assert env.fakes["ollama"].requests[1].messages[-1].text() == "a spoken question"
        await rig.stop()

    run(scenario)


# --- continuous conversation ------------------------------------------------------------


def test_continuous_conversation_loops_and_times_out(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start(voice_conversation_timeout_s=5)
        rig.audio.script_queue = [utterance(), utterance(), []]
        rig.stt.results = [heard("hello there friend"), heard("second question please")]
        env.fakes["ollama"].scripts = [
            reply("Hi, nice to meet you."),
            reply("Sure thing, here you go."),
        ]
        rig.voice.set_mode("continuous", True, None, False)
        session_end = await rig.until_event("voice.session", count=2)
        assert session_end["active"] is False and session_end["reason"] == "timeout"
        await rig.until_rest()
        states = rig.states()
        assert states.count("speaking") == 2 and states[-1] == "idle"
        assert states[:6] == [
            "idle",
            "listening",
            "recording",
            "transcribing",
            "thinking",
            "speaking",
        ]
        assert "listening" in states[6:8]  # straight back to listening after the reply
        starts = rig.all("chat.start")
        assert starts[0]["data"]["conversation_id"] == starts[1]["data"]["conversation_id"]
        # The microphone is closed while ZORO thinks and speaks, and after the session ends.
        for e in rig.all("voice.state"):
            if e["data"]["state"] in ("thinking", "speaking", "transcribing"):
                assert e["data"]["mic_active"] is False
        assert all(i.closed for i in rig.audio.inputs) and not rig.voice.snapshot()["mic_active"]
        assert env.svc.settings.get().voice_mode == "continuous"  # the choice is remembered
        await rig.stop()

    run(scenario)


def test_stopping_continuous_mode_releases_the_microphone(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.tail_silence_blocks = 0  # a quiet room: the session just waits
        rig.voice.set_mode("continuous", True, None, False)
        await rig.until(
            lambda: rig.voice.machine.state == S.LISTENING and rig.voice.snapshot()["mic_active"]
        )
        rig.voice.set_mode("continuous", False, None, False)
        ended = await rig.until_event("voice.session", count=2)
        assert ended["reason"] == "user"
        await rig.until_rest()
        assert rig.audio.inputs[0].closed and not rig.voice.snapshot()["mic_active"]
        count = len(rig.audio.inputs)
        await asyncio.sleep(0.1)
        assert len(rig.audio.inputs) == count  # nothing reopened the microphone
        await rig.stop()

    run(scenario)


def test_continuous_mode_does_not_send_unsure_or_empty_speech(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start(voice_conversation_timeout_s=5)
        rig.audio.script_queue = [utterance(), utterance(), utterance(), []]
        rig.stt.results = [heard("blah", low_confidence=True), heard(""), heard("a clear question")]
        env.fakes["ollama"].scripts = [reply("A clear answer follows.")]
        rig.voice.set_mode("continuous", True, None, False)
        await rig.until_event("voice.speech.finished")
        failures = [e["data"]["code"] for e in rig.all("voice.transcription.failed")]
        assert failures[:2] == ["low_confidence", "empty"]
        assert len(env.fakes["ollama"].requests) == 1  # only the clear one was sent
        await rig.until_event("voice.session", count=2)
        await rig.stop()

    run(scenario)


def test_mic_button_during_continuous_mode_only_silences_zoro(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.realtime_factor = 1.0
        rig.tts.seconds_per_sentence = 1.5
        rig.audio.script_queue = [utterance()]
        rig.audio.tail_silence_blocks = 0
        rig.stt.results = [heard("tell me a long story")]
        env.fakes["ollama"].scripts = [slow_reply()]
        rig.voice.set_mode("continuous", True, None, False)
        await rig.until_event("voice.speech.started")
        rig.ptt()
        await rig.until_event("voice.speech.interrupted")
        await rig.until(lambda: rig.voice.machine.state == S.LISTENING)  # back to listening
        assert rig.voice.snapshot()["session_active"]
        rig.voice.set_mode("continuous", False, None, False)
        await rig.until_event("voice.session", count=2)
        await rig.stop()

    run(scenario)


def test_wake_word_mode_is_honestly_unavailable_without_an_engine(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.voice.set_mode("wake_word", True, None, False)
        error = await rig.until_event("voice.error")
        assert error["code"] == "wakeword_unavailable" and "not available" in error["message"]
        assert rig.voice.machine.state == S.IDLE and rig.audio.inputs == []
        await rig.stop()

    run(scenario)


# --- reading replies aloud --------------------------------------------------------------


def test_typed_replies_are_read_aloud_only_when_asked(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start(voice_speak_typed=True)
        env.fakes["ollama"].scripts = [reply("Here is your typed answer.")]
        rig.orch.start("typed1", "typed question", None)
        await rig.until_event("voice.speech.finished")
        await rig.until_rest()
        assert [t for t, _, _ in rig.tts.spoken] == ["Here is your typed answer."]
        assert rig.states()[-3:] == ["idle", "speaking", "idle"]
        await rig.stop()

        quiet = Rig(env)
        await quiet.start(voice_speak_typed=False)
        env.fakes["ollama"].scripts = [reply("Nobody hears this one.")]
        quiet.orch.start("typed2", "another", None)
        await quiet.until(lambda: quiet.has("chat.done"))
        await asyncio.sleep(0.1)
        assert quiet.tts.spoken == [] and quiet.audio.outputs == []
        await quiet.stop()

    run(scenario)


def _hindi_voice() -> VoiceInfo:
    return VoiceInfo(
        id="hi_IN-fake-medium",
        name="Fake Hindi",
        language="hi_IN",
        language_code="hi",
        sample_rate=22050,
        engine="fake-tts",
    )


def test_english_only_from_microphone_to_speaker(env: Env) -> None:
    async def scenario() -> None:
        env.svc.settings.update(  # saved by an earlier version
            SettingsPatch(
                language="hinglish", voice_language="hi", voice_tts_voice="hi_IN-fake-medium"
            )
        )
        env.svc.settings.english_only = True  # as create_app does
        rig = Rig(env)
        rig.tts.installed.insert(0, _hindi_voice())
        await rig.start()
        rig.audio.script = utterance()
        rig.stt.results = [heard("kya haal hai", language="en")]
        env.fakes["ollama"].scripts = [reply("नमस्ते, all is well.")]  # a model ignoring the language
        rig.ptt()
        await rig.until_event("voice.speech.finished")
        request = rig.stt.calls[0]
        assert (request.language, request.prompt, request.model) == ("en", None, "small")
        assert rig.all("chat.start")[0]["data"]["language"] == "en"
        assert "Reply language: English" in env.fakes["ollama"].requests[0].context
        assert {voice for _, voice, _ in rig.tts.spoken} == {"en_US-fake-medium"}
        await rig.until_rest()
        assert rig.voice.speak_test("Hello.", "hi")
        await rig.until_rest()
        assert rig.tts.spoken[-1][1] == "en_US-fake-medium"
        await rig.stop()

    run(scenario)


def test_english_only_with_just_a_hindi_voice_stays_silent_and_says_why(env: Env) -> None:
    async def scenario() -> None:
        env.svc.settings.english_only = True
        rig = Rig(env)
        rig.tts.installed[:] = [_hindi_voice()]
        await rig.start()
        rig.audio.script = utterance()
        rig.stt.results = [heard("what time is it")]
        env.fakes["ollama"].scripts = [reply("It is noon.")]
        rig.ptt()
        error = await rig.until_event("voice.error")
        assert error["code"] == "no_voice" and "No English" in error["message"] and error["hint"]
        await rig.until_rest()
        assert rig.tts.spoken == [] and rig.all("chat.done")[0]["data"]["status"] == "complete"
        await rig.stop()

    run(scenario)


def test_a_refused_voice_setting_is_explained(env: Env) -> None:
    async def scenario() -> None:
        env.svc.settings.english_only = True
        rig = Rig(env)
        await rig.start()
        kept = await rig.voice.configure(SettingsPatch(voice_language="hinglish"))
        error = await rig.until_event("voice.error")
        assert "only English" in error["message"] and kept.voice_language == "en"
        assert rig.voice.machine.state == S.IDLE
        await rig.stop()

    run(scenario)


def test_hindi_voice_is_used_only_when_installed(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.script_queue = [utterance(), utterance()]
        rig.stt.results = [heard("आज मौसम कैसा है?", language="hi")] * 2
        env.fakes["ollama"].scripts = [
            reply("आज मौसम साफ़ है, चिंता मत करो।"),
            reply("आज मौसम साफ़ है, चिंता मत करो।"),
        ]
        rig.ptt()
        await rig.until_event("voice.speech.finished")
        await rig.until_rest()
        notice = rig.all("voice.notice")[0]["data"]
        assert "No Hindi voice" in notice["message"]
        assert rig.tts.spoken[0][1] == "en_US-fake-medium"  # fell back, and said so

        rig.tts.installed.append(
            VoiceInfo(
                id="hi_IN-fake-medium",
                name="Fake Hindi",
                language="hi_IN",
                language_code="hi",
                sample_rate=22050,
                engine="fake-tts",
            )
        )
        rig.ptt()
        await rig.until_event("voice.speech.finished", count=2)
        assert rig.tts.spoken[-1][1] == "hi_IN-fake-medium"
        assert len(rig.all("voice.notice")) == 1
        await rig.stop()

    run(scenario)


# --- failures never take chat down ------------------------------------------------------


def test_voice_commands_while_disabled(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start(enabled=False)
        assert rig.voice.machine.state == S.DISABLED
        rig.ptt()
        error = await rig.until_event("voice.error")
        assert error["code"] == "voice_disabled" and rig.audio.inputs == []
        await rig.stop()

    run(scenario)


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (NoInputDevice("No microphone was found.", "Plug one in"), "no_input_device"),
        (
            MicrophonePermissionDenied("Windows blocked the microphone.", "Privacy settings"),
            "mic_permission_denied",
        ),
    ],
)
def test_microphone_failures_show_an_error_and_recover(
    env: Env, monkeypatch: pytest.MonkeyPatch, error: Any, code: str
) -> None:
    monkeypatch.setattr(manager_module, "ERROR_RESET_S", 0.05)

    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.open_error = error
        rig.ptt()
        shown = await rig.until_event("voice.error")
        assert shown["code"] == code and shown["hint"] and shown["recoverable"]
        assert rig.voice.machine.state == S.ERROR
        await rig.until(lambda: rig.voice.machine.state == S.IDLE)  # self-heals
        rig.audio.open_error = None
        rig.audio.script = utterance()
        rig.stt.results = [heard("it works now")]
        env.fakes["ollama"].scripts = [reply("Great, working again now.")]
        rig.ptt()
        await rig.until_event("voice.speech.finished")
        await rig.stop()

    run(scenario)


def test_error_state_can_be_left_by_pressing_the_mic(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.open_error = NoInputDevice("none")
        rig.ptt()
        await rig.until(lambda: rig.voice.machine.state == S.ERROR)
        rig.audio.open_error = None
        rig.audio.script = speech_blocks(5.0)
        rig.audio.tail_silence_blocks = 0
        rig.ptt()  # no need to wait for the automatic reset
        await rig.until(lambda: rig.voice.machine.state == S.RECORDING)
        rig.voice.cancel()
        await rig.stop()

    run(scenario)


def test_microphone_unplugged_during_recording(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.script = speech_blocks(5.0)
        rig.audio.tail_silence_blocks = 0
        rig.ptt()
        await rig.until(lambda: rig.voice.machine.state == S.RECORDING)
        await asyncio.sleep(0.05)
        rig.audio.inputs[-1].disconnect()
        error = await rig.until_event("voice.error")
        assert error["code"] == "device_disconnected" and error["hint"]
        assert rig.voice.machine.state == S.ERROR and rig.stt.calls == []
        await rig.stop()

    run(scenario)


def test_speech_recognition_model_missing(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.script = utterance()
        rig.stt.results = [
            ModelMissing("The 'small' speech model is not downloaded.", "Download it")
        ]
        rig.ptt()
        failed = await rig.until_event("voice.transcription.failed")
        await rig.until_rest()
        assert failed["code"] == "model_missing" and failed["hint"]
        assert rig.has("voice.engine.status") and env.fakes["ollama"].requests == []
        await rig.stop()

    run(scenario)


def test_text_chat_still_works_when_speech_output_is_unusable(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.tts.installed = []  # no voices at all
        rig.audio.script = utterance()
        rig.stt.results = [heard("hello there")]
        env.fakes["ollama"].scripts = [reply("You will still read this reply.")]
        rig.ptt()
        await rig.until(lambda: rig.has("chat.done"))
        await rig.until_rest()
        assert rig.all("voice.error")[0]["data"]["code"] == "no_voice"
        done = rig.all("chat.done")[0]["data"]
        assert env.svc.conversations.messages(done["conversation_id"])[-1].content.startswith(
            "You will"
        )
        await rig.stop()

    run(scenario)


def test_speaker_failure_is_reported_and_voice_recovers(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.output_error = NoOutputDevice("No speaker found.", "Plug one in")
        rig.audio.script = utterance()
        rig.stt.results = [heard("hello there")]
        env.fakes["ollama"].scripts = [reply("This cannot be spoken aloud.")]
        rig.ptt()
        error = await rig.until_event("voice.error")
        assert error["code"] == "no_output_device"
        await rig.until_rest()
        assert rig.has("chat.done")
        await rig.stop()

    run(scenario)


def test_unavailable_voice_engines_never_break_text_chat(env: Env) -> None:
    async def scenario() -> None:
        from zoro.voice.exceptions import EngineUnavailable

        rig = Rig(env)
        await rig.start()
        rig.audio.open_error = EngineUnavailable(
            "The audio library could not be loaded.", "pip install"
        )
        rig.ptt()
        assert (await rig.until_event("voice.error"))["code"] == "engine_unavailable"
        env.fakes["ollama"].scripts = [reply("Typing still works fine.")]
        rig.orch.start("typed1", "typed question", None)
        await rig.until(lambda: rig.has("chat.done"))
        assert rig.all("chat.done")[0]["data"]["status"] == "complete"
        await rig.stop()

    run(scenario)


def test_a_crashing_voice_task_is_contained(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()

        async def boom() -> None:
            raise RuntimeError("bug in voice")

        rig.voice._spawn(boom(), "boom")
        error = await rig.until_event("voice.error")
        assert "internal error" in error["message"]
        assert rig.voice.machine.state == S.IDLE
        await rig.stop()

    run(scenario)


def test_disabling_voice_stops_everything_and_unloads_engines(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.script = speech_blocks(5.0)
        rig.audio.tail_silence_blocks = 0
        rig.ptt()
        await rig.until(lambda: rig.voice.machine.state == S.RECORDING)
        off = env.svc.settings.update(SettingsPatch(microphone_enabled=False))
        await rig.voice.apply_settings(off)
        assert rig.voice.machine.state == S.DISABLED and rig.audio.inputs[0].closed
        assert (
            not rig.voice.snapshot()["mic_active"]
            and rig.stt.unloaded >= 1
            and rig.tts.unloaded >= 1
        )
        count = len(rig.audio.inputs)
        rig.ptt()  # refused while off
        assert (await rig.until_event("voice.error"))["code"] == "voice_disabled"
        assert len(rig.audio.inputs) == count
        on = env.svc.settings.update(SettingsPatch(microphone_enabled=True))
        await rig.voice.apply_settings(on)
        assert rig.voice.machine.state == S.IDLE
        await rig.stop()

    run(scenario)


def test_an_unknown_speech_engine_setting_is_reported_not_guessed(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start(voice_tts_engine="some-cloud-tts")
        rig.audio.script = utterance()
        rig.stt.results = [heard("hello there")]
        env.fakes["ollama"].scripts = [reply("Still answered in text.")]
        rig.ptt()
        error = await rig.until_event("voice.error")
        assert "some-cloud-tts" in error["message"] and rig.tts.spoken == []
        await rig.until(lambda: rig.has("chat.done"))
        await rig.stop()

    run(scenario)


def test_speaker_test_speaks_with_the_chosen_voice(env: Env) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        assert rig.voice.speak_test("This is a test of the speaker.") is True
        await rig.until_event("voice.speech.finished")
        await rig.until_rest()
        assert rig.tts.spoken[0][0] == "This is a test of the speaker."
        assert rig.voice.speak_test("again") is True  # usable repeatedly
        await rig.until_event("voice.speech.finished", count=2)
        await rig.stop()

    run(scenario)


# --- privacy ----------------------------------------------------------------------------


def test_transcripts_are_not_logged_and_no_audio_is_written(
    env: Env, caplog: pytest.LogCaptureFixture, config: AppConfig
) -> None:
    async def scenario() -> None:
        rig = Rig(env)
        await rig.start()
        rig.audio.script = utterance()
        rig.stt.results = [heard("my secret transcript text")]
        env.fakes["ollama"].scripts = [reply("My private reply sentence.")]
        with caplog.at_level(logging.DEBUG):
            rig.ptt()
            await rig.until_event("voice.speech.finished")
            await rig.until_rest()
        await rig.stop()

    run(scenario)
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "secret transcript" not in logged and "private reply" not in logged
    leftovers = [
        p
        for p in config.data_dir.rglob("*")
        if p.suffix.lower() in {".wav", ".pcm", ".raw", ".flac", ".mp3", ".ogg", ".opus", ".webm"}
    ]
    assert leftovers == []  # nothing is recorded to disk, not even temporarily


def test_default_engines_are_all_local() -> None:
    from zoro.voice.manager import build_default_engines

    engines = build_default_engines(AppConfig(_env_file=None))  # type: ignore[call-arg]
    assert (engines.stt.name, engines.tts.name, engines.audio.name) == (
        "faster-whisper",
        "piper",
        "sounddevice",
    )
    assert engines.wake is not None and engines.wake.name == "openwakeword"
    # No wake-word model ships with ZORO, so the engine reports "not configured", never "ok".
    assert engines.wake.status(None).status == "not_configured"


# --- REST and WebSocket -----------------------------------------------------------------


def _hello_and(ws: Any, kind: str, limit: int = 100) -> dict[str, Any]:
    for _ in range(limit):
        message = ws.receive_json()
        if message["type"] == kind:
            return message
    raise AssertionError(f"no {kind!r} event")


@pytest.fixture
def voice_client(config: AppConfig, keyring: MemoryKeyring, env: Env) -> Any:
    audio, stt, tts = FakeAudioBackend(), FakeStt(), FakeTts(name="piper")  # the default engine id

    def fake_download(size: str, target: Path) -> None:
        target.mkdir(parents=True, exist_ok=True)
        (target / "config.json").write_text("{}")
        (target / "model.bin").write_bytes(b"x" * 1000)

    engines = VoiceEngines(audio, stt, tts, None, ModelDownloader(config, fake_download))

    def factory(provider: Any, key: str | None, prefs: Any) -> Any:
        return env.fakes[provider]

    app = create_app(
        config, TOKEN, keyring_backend=keyring, provider_factory=factory, voice_engines=engines
    )
    with TestClient(app) as client:
        client.engines = engines  # type: ignore[attr-defined]
        client.fakes = env.fakes  # type: ignore[attr-defined]
        yield client


def test_voice_rest_requires_the_token(voice_client: TestClient, auth: dict[str, str]) -> None:
    for path in (
        "/api/voice/status",
        "/api/voice/devices",
        "/api/voice/voices",
        "/api/voice/models",
    ):
        assert voice_client.get(path).status_code == 401
        assert voice_client.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert voice_client.get(path, headers=auth).status_code == 200
    assert voice_client.post("/api/voice/speak-test", json={}).status_code == 401
    assert (
        voice_client.post(
            "/api/voice/models/stt/download", json={"model": "tiny", "accept": True}
        ).status_code
        == 401
    )


def test_voice_status_devices_and_voices(voice_client: TestClient, auth: dict[str, str]) -> None:
    status = voice_client.get("/api/voice/status", headers=auth).json()
    assert status["state"] == "disabled" and status["enabled"] is False and not status["mic_active"]
    assert {"stt", "tts", "wake"} <= set(status["engines"])
    assert status["engines"]["stt"]["status"] == "ok"
    assert [m["size"] for m in status["models"]] == ["tiny", "base", "small", "medium"]
    devices = voice_client.get("/api/voice/devices", headers=auth).json()
    assert [d["name"] for d in devices["inputs"]] == ["Fake Microphone", "Fake USB Mic"]
    assert devices["error"] is None
    voices = voice_client.get("/api/voice/voices", headers=auth).json()
    assert [v["id"] for v in voices["voices"]] == ["en_US-fake-medium"]
    components = {
        c["name"]: c for c in voice_client.get("/api/status", headers=auth).json()["components"]
    }
    assert components["voice"]["status"] == "not_configured"


def test_voice_endpoints_degrade_gracefully_with_real_engines_missing(
    client: TestClient, auth: dict[str, str]
) -> None:
    # `client` uses the real engine classes; whatever optional packages are missing here must
    # show up as an explanation, never as a server error.
    assert client.get("/api/voice/devices", headers=auth).status_code == 200
    status = client.get("/api/voice/status", headers=auth)
    assert status.status_code == 200 and status.json()["state"] == "disabled"
    assert client.get("/api/voice/voices", headers=auth).status_code == 200


def test_enabling_voice_through_settings(voice_client: TestClient, auth: dict[str, str]) -> None:
    with voice_client.websocket_connect(f"/ws?token={TOKEN}", headers={"Origin": ORIGIN}) as ws:
        hello = ws.receive_json()
        assert (
            hello["data"]["voice"]["state"] == "disabled"
            and hello["data"]["voice"]["enabled"] is False
        )
        ws.send_json({"type": "voice.start"})
        assert _hello_and(ws, "voice.error")["data"]["code"] == "voice_disabled"

        resp = voice_client.patch("/api/settings", headers=auth, json={"microphone_enabled": True})
        assert resp.status_code == 200 and resp.json()["microphone_enabled"] is True
        state = _hello_and(ws, "voice.state")
        assert state["data"]["state"] == "idle" and state["data"]["enabled"] is True
        assert voice_client.get("/api/voice/status", headers=auth).json()["state"] == "idle"

        for bad in (
            {"voice_silence_ms": 5},
            {"voice_stt_model": "huge"},
            {"voice_ptt_shortcut": "x+y"},
        ):
            assert voice_client.patch("/api/settings", headers=auth, json=bad).status_code == 422
        saved = voice_client.patch(
            "/api/settings",
            headers=auth,
            json={"voice_volume": 0.3, "voice_input_device": "Fake USB Mic"},
        ).json()
        assert saved["voice_volume"] == 0.3 and saved["voice_input_device"] == "Fake USB Mic"
        assert (
            voice_client.get("/api/settings", headers=auth).json()["voice_input_device"]
            == "Fake USB Mic"
        )
        voice_client.patch("/api/settings", headers=auth, json={"voice_input_device": None})
        assert voice_client.get("/api/settings", headers=auth).json()["voice_input_device"] is None


def test_voice_websocket_validation_and_configure(
    voice_client: TestClient, auth: dict[str, str]
) -> None:
    with voice_client.websocket_connect(f"/ws?token={TOKEN}", headers={"Origin": ORIGIN}) as ws:
        ws.receive_json()
        for bad in (
            {"type": "voice.mode.set", "data": {"mode": "bogus"}},
            {"type": "voice.configure", "data": {"settings": {"ai_mode": "auto"}}},
            {"type": "voice.configure", "data": {"settings": {"allow_paid": True}}},
            {"type": "voice.start", "data": {"conversation_id": "no spaces allowed"}},
        ):
            ws.send_json(bad)
            assert _hello_and(ws, "error")["data"]["message"].startswith("Invalid message")
        ws.send_json(
            {
                "type": "voice.configure",
                "data": {
                    "settings": {
                        "microphone_enabled": True,
                        "voice_volume": 0.4,
                        "voice_silence_ms": 1500,
                    }
                },
            }
        )
        updated = _hello_and(ws, "voice.settings")["data"]["settings"]
        assert updated["voice_volume"] == 0.4 and updated["voice_silence_ms"] == 1500
        assert voice_client.get("/api/settings", headers=auth).json()["voice_silence_ms"] == 1500
        assert voice_client.get("/api/settings", headers=auth).json()["ai_mode"] == "local_only"
        ws.send_json({"type": "voice.devices.refresh"})
        assert len(_hello_and(ws, "voice.devices")["data"]["inputs"]) == 2
        ws.send_json({"type": "voice.status"})
        assert _hello_and(ws, "voice.engine.status")["data"]["tts"]["status"] == "ok"
        ws.send_json(
            {"type": "voice.device.select", "data": {"kind": "output", "device": "Fake Speakers"}}
        )
        assert (
            _hello_and(ws, "voice.settings")["data"]["settings"]["voice_output_device"]
            == "Fake Speakers"
        )


def test_model_download_needs_consent_and_reports_progress(
    voice_client: TestClient, auth: dict[str, str]
) -> None:
    url = "/api/voice/models/stt/download"
    assert voice_client.post(url, headers=auth, json={"model": "tiny"}).status_code == 400
    assert (
        voice_client.post(url, headers=auth, json={"model": "tiny", "accept": False}).status_code
        == 400
    )
    assert (
        voice_client.post(url, headers=auth, json={"model": "gigantic", "accept": True}).status_code
        == 422
    )
    models = voice_client.get("/api/voice/models", headers=auth).json()["models"]
    assert not any(m["downloaded"] for m in models)  # nothing was downloaded behind our back
    with voice_client.websocket_connect(f"/ws?token={TOKEN}", headers={"Origin": ORIGIN}) as ws:
        ws.receive_json()
        assert (
            voice_client.post(url, headers=auth, json={"model": "tiny", "accept": True}).status_code
            == 202
        )
        while True:
            progress = _hello_and(ws, "voice.model.progress")["data"]
            if progress["status"] != "downloading":
                break
        assert progress["status"] == "done" and progress["model"] == "tiny"
    models = {
        m["size"]: m for m in voice_client.get("/api/voice/models", headers=auth).json()["models"]
    }
    assert models["tiny"]["downloaded"] and not models["small"]["downloaded"]


def test_speaker_test_endpoint(voice_client: TestClient, auth: dict[str, str]) -> None:
    assert (
        voice_client.post("/api/voice/speak-test", headers=auth, json={}).status_code == 409
    )  # voice off
    voice_client.patch("/api/settings", headers=auth, json={"microphone_enabled": True})
    with voice_client.websocket_connect(f"/ws?token={TOKEN}", headers={"Origin": ORIGIN}) as ws:
        ws.receive_json()
        assert (
            voice_client.post(
                "/api/voice/speak-test", headers=auth, json={"text": "Testing."}
            ).status_code
            == 202
        )
        _hello_and(ws, "voice.speech.finished")
    assert (
        voice_client.post(
            "/api/voice/speak-test", headers=auth, json={"text": "x" * 500}
        ).status_code
        == 422
    )


def test_voice_turn_over_the_websocket(voice_client: TestClient, auth: dict[str, str]) -> None:
    engines: VoiceEngines = voice_client.engines  # type: ignore[attr-defined]
    fakes = voice_client.fakes  # type: ignore[attr-defined]
    audio: FakeAudioBackend = engines.audio  # type: ignore[assignment]
    stt: FakeStt = engines.stt  # type: ignore[assignment]
    voice_client.patch("/api/settings", headers=auth, json={"microphone_enabled": True})
    audio.script = utterance()
    stt.results = [heard("hello over the socket")]
    fakes["ollama"].scripts = [reply("Hello back over the socket.")]
    with voice_client.websocket_connect(f"/ws?token={TOKEN}", headers={"Origin": ORIGIN}) as ws:
        ws.receive_json()
        ws.send_json({"type": "voice.start", "data": {"conversation_id": None}})
        completed = _hello_and(ws, "voice.transcription.completed")["data"]
        assert completed["text"] == "hello over the socket" and completed["submitted"]
        done = _hello_and(ws, "chat.done")["data"]
        assert done["status"] == "complete"
        _hello_and(ws, "voice.speech.finished")
        msgs = voice_client.get(
            f"/api/conversations/{done['conversation_id']}/messages", headers=auth
        ).json()
        assert [m["content"] for m in msgs] == [
            "hello over the socket",
            "Hello back over the socket.",
        ]
