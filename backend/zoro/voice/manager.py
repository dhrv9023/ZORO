"""VoiceManager: the one place that owns the voice state and connects audio capture, speech
recognition, the existing AI orchestrator and speech output.

Voice is another way into the same assistant, not a second one. A transcript is handed to
`Orchestrator.start()`, exactly like typed chat, so conversation history, memory, provider
routing, the budget guard, cloud consent and tool permissions all apply unchanged. The reply is
followed through the shared event bus and read aloud while it streams.

Everything here runs on the event loop. Blocking work (audio devices, model inference, speech
synthesis) happens in engines on worker threads. A failure in any voice engine is reported as a
`voice.error` event and never reaches text chat.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import time
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Literal

from zoro.config import AppConfig
from zoro.core.events import OVERFLOW_EVENT
from zoro.intelligence.orchestrator import Busy, Orchestrator
from zoro.memory.settings_store import SettingsPatch, UserSettings
from zoro.services import Services
from zoro.system.health import ComponentHealth
from zoro.voice.audio_capture import MicStream, Recorder, Recording, StopReason
from zoro.voice.audio_devices import SoundDeviceBackend, snapshot_devices
from zoro.voice.cancel import CancelToken
from zoro.voice.config import (
    LAST_RECORDING_TTL_S,
    LEVEL_EMIT_HZ,
    MIN_SPEECH_MS,
    STT_MODELS,
)
from zoro.voice.exceptions import (
    Cancelled,
    DeviceDisconnected,
    InvalidTransition,
    MicrophonePermissionDenied,
    NoInputDevice,
    VoiceDisabled,
    VoiceError,
)
from zoro.voice.interfaces import AudioBackend, SttEngine, TtsEngine, WakeWordEngine
from zoro.voice.models import (
    ConfigureData,
    Event,
    TurnTiming,
    VoiceCancel,
    VoiceClientMessage,
    VoiceConfigure,
    VoiceConfirm,
    VoiceContext,
    VoiceDeviceSelect,
    VoiceDevicesRefresh,
    VoiceInterrupt,
    VoiceModeSet,
    VoiceRetry,
    VoiceStart,
    VoiceStatusRequest,
    VoiceStop,
    event,
)
from zoro.voice.playback import Player
from zoro.voice.session import (
    DEFAULT_ERROR_SPEECH,
    ERROR_SPEECH,
    PendingTranscript,
    ReplyRun,
)
from zoro.voice.speech import SpeechPipeline, choose_voice
from zoro.voice.state import VoiceState, VoiceStateMachine
from zoro.voice.transcription import (
    FasterWhisperEngine,
    ModelDownloader,
    build_request,
    catalog,
)
from zoro.voice.tts import PiperEngine

log = logging.getLogger(__name__)

S = VoiceState
PTT_NO_SPEECH_S = 10.0  # a held/clicked microphone that hears nothing stops after this long
ERROR_RESET_S = 8.0
UNSTICK_S = 2.0
SESSION_COOLDOWN_S = 0.3  # pause between a reply and listening again, so its tail is not heard
BARGE_IN_MS = 500  # speech this long over the speaker interrupts it (opt-in)

Mode = Literal["push_to_talk", "continuous", "wake_word"]


@dataclass
class VoiceEngines:
    audio: AudioBackend
    stt: SttEngine
    tts: TtsEngine
    wake: WakeWordEngine | None = None
    downloader: ModelDownloader | None = None


def build_default_engines(config: AppConfig) -> VoiceEngines:
    """The real engines. Nothing heavy is imported or loaded until something uses it."""
    return VoiceEngines(
        audio=SoundDeviceBackend(),
        stt=FasterWhisperEngine(config),
        tts=PiperEngine(config),
        wake=None,
        downloader=ModelDownloader(config),
    )


class VoiceManager:
    def __init__(
        self, services: Services, orchestrator: Orchestrator, engines: VoiceEngines
    ) -> None:
        self._svc = services
        self._orch = orchestrator
        self._eng = engines
        self.machine = VoiceStateMachine()
        self.machine.subscribe(self._on_state_change)
        self._settings = UserSettings()
        self._player = Player(
            engines.audio,
            lambda: self._settings.voice_output_device,
            lambda: self._settings.voice_volume,
            self._on_speaker_level,
        )
        self._queue: asyncio.Queue[Event] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._pump_task: asyncio.Task[None] | None = None
        self._activity: asyncio.Task[None] | None = None
        self._utterance: CancelToken | None = None
        self._stop_event: asyncio.Event | None = None
        self._session_token: CancelToken | None = None
        self._session_mode: Mode | None = None
        self._queued_ptt = False
        self._replies: dict[str, ReplyRun] = {}
        self._reply: ReplyRun | None = None
        self._conversation_id: str | None = None
        self._pending: PendingTranscript | None = None
        self._last_pcm: tuple[bytes, float] | None = None
        self._mic_active = False
        self._last_level_at = 0.0
        self._error_reset: asyncio.TimerHandle | None = None
        self._downloading: str | None = None
        self._closed = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self.last_timing: TurnTiming | None = None

    # --- lifecycle ---------------------------------------------------------------------------

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._settings = await self._svc.db.run(self._svc.settings.get)
        self._queue = self._svc.bus.subscribe()
        self._pump_task = self._spawn(self._pump(), "voice-events")
        if self._settings.microphone_enabled:
            self.machine.go(S.IDLE)

    async def aclose(self) -> None:
        self._closed = True
        await self._disable(unload=True)
        if self._queue is not None:
            self._svc.bus.unsubscribe(self._queue)
        for task in tuple(self._tasks):
            task.cancel()
        for task in tuple(self._tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def _spawn(self, coro: Coroutine[Any, Any, Any], name: str) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)

        def done(t: asyncio.Task[Any]) -> None:
            self._tasks.discard(t)
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                log.error("Voice task %s crashed", name, exc_info=exc)
                self._emit_error(VoiceError("Voice hit an internal error. Details are in the log."))
                if self.machine.state not in (S.DISABLED, S.ERROR, S.IDLE):
                    self._go_rest()

        task.add_done_callback(done)
        return task

    # --- events out --------------------------------------------------------------------------

    def _emit(self, kind: str, **data: Any) -> None:
        self._svc.bus.publish(event(kind, **data), droppable=False)

    def _emit_error(self, exc: VoiceError, *, state_error: bool = False) -> None:
        self._emit(
            "voice.error",
            code=exc.code,
            message=exc.message,
            hint=exc.hint,
            recoverable=exc.recoverable,
        )
        if state_error and self.machine.state != S.DISABLED:
            self.machine.force(S.ERROR, exc.message[:200])
            self._schedule_error_reset()

    def _schedule_error_reset(self) -> None:
        if self._error_reset is not None:
            self._error_reset.cancel()
        loop = asyncio.get_running_loop()
        self._error_reset = loop.call_later(ERROR_RESET_S, self._reset_error)

    def _reset_error(self) -> None:
        self._error_reset = None
        if self.machine.state == S.ERROR and self._settings.microphone_enabled:
            self.machine.go(S.IDLE)

    def _on_state_change(self, change: Any) -> None:
        self._publish_state(change.previous)

    def _publish_state(self, previous: VoiceState | None = None) -> None:
        self._emit(
            "voice.state", **self.snapshot(), previous=(previous or self.machine.state).value
        )

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": self.machine.state.value,
            "detail": self.machine.detail,
            "mic_active": self._mic_active,
            "enabled": self._settings.microphone_enabled,
            "mode": self._settings.voice_mode,
            "session_active": self._session_token is not None,
        }

    def _on_speaker_level(self, level: float) -> None:
        self._emit_level(level, "speaker")

    def _emit_level(self, level: float, source: str = "mic") -> None:
        now = time.monotonic()
        if level > 0 and now - self._last_level_at < 1.0 / LEVEL_EMIT_HZ:
            return
        self._last_level_at = now
        self._svc.bus.publish(event("voice.level", level=round(level, 3), source=source))

    def _threadsafe_partial(self, tid: str, text: str) -> None:
        """Called from the speech-recognition worker thread."""
        loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(
                functools.partial(self._emit, "voice.transcription.partial", id=tid, text=text)
            )

    # --- state helpers -----------------------------------------------------------------------

    def _go(self, state: VoiceState, detail: str | None = None) -> bool:
        try:
            self.machine.go(state, detail)
            return True
        except InvalidTransition as exc:
            log.warning("Ignored voice transition: %s", exc.message)
            return False

    def _go_rest(self) -> None:
        if self.machine.state in (S.DISABLED, S.ERROR):
            return
        if not self._settings.microphone_enabled:
            self.machine.force(S.DISABLED)
        elif self._session_token is not None and self._session_mode == "continuous":
            self._go(S.LISTENING)
        elif self._session_token is not None and self._session_mode == "wake_word":
            self._go(S.WAKE_WORD_LISTENING)
        else:
            self._go(S.IDLE)

    def _require_enabled(self) -> bool:
        if self.machine.state == S.DISABLED or not self._settings.microphone_enabled:
            self._emit_error(VoiceDisabled())
            return False
        if self.machine.state == S.ERROR:
            if self._error_reset is not None:
                self._error_reset.cancel()
                self._error_reset = None
            self.machine.go(S.IDLE)
        return True

    def _new_id(self, prefix: str) -> str:
        return prefix + uuid.uuid4().hex[:14]

    # --- bus: follow AI turns ----------------------------------------------------------------

    async def _pump(self) -> None:
        assert self._queue is not None
        while True:
            item = await self._queue.get()
            if item is OVERFLOW_EVENT:
                log.warning("Voice fell behind on events; stopping speech and resubscribing")
                if self._reply is not None:
                    self._abort_reply(self._reply, "overflow")
                self._queue = self._svc.bus.subscribe()
                continue
            try:
                self._route(item)
            except Exception:
                log.exception("Voice failed to handle a %s event", item.get("type"))

    def _route(self, item: Event) -> None:
        kind = str(item.get("type", ""))
        if not kind.startswith("chat."):
            return
        data = item.get("data", {})
        turn_id = data.get("id")
        if kind == "chat.start":
            self._conversation_id = data.get("conversation_id") or self._conversation_id
            language = str(data.get("language", "en"))
            known = self._replies.get(turn_id)
            if known is None:
                self._maybe_follow_typed_turn(turn_id, language)
            else:
                known.language = language
            return
        reply = self._replies.get(turn_id)
        if reply is None:
            return
        if kind == "chat.delta":
            self._on_delta(reply, str(data.get("text", "")))
        elif kind == "chat.done":
            self._on_turn_end(reply, str(data.get("status", "complete")), None)
        elif kind == "chat.error":
            self._on_turn_end(reply, "error", str(data.get("code", "")))

    def _maybe_follow_typed_turn(self, turn_id: str, language: str) -> ReplyRun | None:
        """Read a typed chat reply aloud only if the user asked for that and voice is idle."""
        if (
            not self._settings.voice_speak_typed
            or self.machine.state != S.IDLE
            or self._reply is not None
        ):
            return None
        reply = ReplyRun(turn_id, voice_turn=False, language=language)
        reply.finished = asyncio.get_running_loop().create_future()
        self._replies[turn_id] = reply
        self._reply = reply
        return reply

    def _on_delta(self, reply: ReplyRun, text: str) -> None:
        if reply.first_delta_at is None:
            reply.first_delta_at = time.perf_counter()
        if reply.silent or reply.aborted:
            return
        if reply.pipeline is None and not self._start_pipeline(reply):
            return
        assert reply.pipeline is not None
        reply.pipeline.feed(text)

    def _on_turn_end(self, reply: ReplyRun, status: str, error_code: str | None) -> None:
        reply.done_at = time.perf_counter()
        reply.ended = True
        if reply.aborted:
            if reply.pipeline is None:
                self._finalize_reply(reply)
            return
        if status == "cancelled":  # the user pressed Stop in the chat: silence, immediately
            self._abort_reply(reply, "chat_cancelled")
            return
        if error_code is not None and reply.pipeline is None and reply.voice_turn:
            reply.language = "en"
            if self._start_pipeline(reply):
                assert reply.pipeline is not None
                reply.pipeline.feed(ERROR_SPEECH.get(error_code, DEFAULT_ERROR_SPEECH))
        if reply.pipeline is None:
            self._finalize_reply(reply)
            return
        reply.pipeline.end_text()

    # --- speech ------------------------------------------------------------------------------

    def _start_pipeline(self, reply: ReplyRun) -> bool:
        s = self._settings
        tts = self._eng.tts
        if s.voice_tts_engine != tts.name:
            self._emit_error(
                VoiceError(
                    f"The speech engine '{s.voice_tts_engine}' is not installed.",
                    f"The available engine is '{tts.name}'. Change it in Settings → Voice.",
                )
            )
            reply.silent = True
            return False
        try:
            voices = tts.voices()
        except Exception:
            log.exception("Listing speech voices failed")
            voices = []
        choice = choose_voice(voices, s.voice_tts_voice, reply.language, s.voice_hinglish_voice)
        if choice.voice is None:
            status = tts.status()
            self._emit(
                "voice.error",
                code="no_voice",
                message=status.detail,
                hint=status.hint,
                recoverable=True,
            )
            reply.silent = True
            return False
        if choice.notice:
            self._emit("voice.notice", code="voice_fallback", message=choice.notice)
        pipeline = SpeechPipeline(
            tts,
            self._player,
            choice.voice,
            s.voice_tts_speed,
            on_audio_start=lambda: self._on_audio_start(
                reply, choice.voice.id if choice.voice else ""
            ),
        )
        pipeline.start()
        reply.pipeline = pipeline
        self._spawn(self._follow_pipeline(reply, pipeline), f"speech-{reply.turn_id}")
        return True

    def _on_audio_start(self, reply: ReplyRun, voice_id: str) -> None:
        if reply.aborted or self._reply is not reply:
            return
        if self.machine.state in (S.THINKING, S.IDLE):
            self._go(S.SPEAKING)
        self._emit(
            "voice.speech.started", turn_id=reply.turn_id, voice=voice_id, language=reply.language
        )

    async def _follow_pipeline(self, reply: ReplyRun, pipeline: SpeechPipeline) -> None:
        outcome = await pipeline.wait()
        timing = TurnTiming(
            turn_id=reply.turn_id,
            capture_ms=reply.capture_ms,
            transcribe_ms=reply.transcribe_ms,
            ai_first_token_ms=reply.ai_first_token_ms(),
            ai_total_ms=reply.ai_total_ms(),
            tts_first_audio_ms=outcome.timing.tts_first_audio_ms,
            tts_total_ms=int(outcome.timing.synth_s * 1000) if outcome.timing.synth_s else None,
            playback_ms=outcome.timing.playback_ms,
        )
        if outcome.status == "failed" and outcome.error is not None:
            self._emit_error(outcome.error)
        elif outcome.status == "finished":
            self._emit("voice.speech.finished", turn_id=reply.turn_id)
        if outcome.status != "cancelled":
            self.last_timing = timing
            self._emit("voice.timing", **timing.model_dump())
        self._finalize_reply(reply)

    def _finalize_reply(self, reply: ReplyRun) -> None:
        self._replies.pop(reply.turn_id, None)
        if reply.finished is not None and not reply.finished.done():
            reply.finished.set_result(None)
        if self._reply is reply:
            self._reply = None
            if self.machine.state in (S.THINKING, S.SPEAKING, S.INTERRUPTED):
                self._go_rest()

    def _abort_reply(self, reply: ReplyRun, reason: str) -> None:
        """Silence a reply now. Cancels the AI turn only if voice started it, and only that turn."""
        if reply.aborted:
            return
        reply.aborted = True
        speaking = self.machine.state == S.SPEAKING
        if reply.pipeline is not None:
            reply.pipeline.cancel(reason)
        if reply.voice_turn and not reply.ended:
            self._orch.cancel(reply.turn_id)
        if self.machine.state in (S.THINKING, S.SPEAKING):
            self._go(S.INTERRUPTED, reason)
        if speaking:
            self._emit("voice.speech.interrupted", turn_id=reply.turn_id, reason=reason)
        if reply.pipeline is None:
            # Nothing to wait for but the orchestrator's own wrap-up; do not wait forever for it.
            asyncio.get_running_loop().call_later(UNSTICK_S, self._unstick, reply)

    def _unstick(self, reply: ReplyRun) -> None:
        if reply.turn_id in self._replies:
            self._finalize_reply(reply)

    # --- submitting text to the AI ------------------------------------------------------------

    def _submit(self, text: str, language: str | None) -> ReplyRun | None:
        turn_id = self._new_id("v")
        reply = ReplyRun(turn_id, voice_turn=True, language=language or "en")
        reply.finished = asyncio.get_running_loop().create_future()
        self._replies[turn_id] = reply
        try:
            self._orch.start(turn_id, text, self._conversation_id)
        except Busy:
            self._replies.pop(turn_id, None)
            return None
        reply.submitted_at = time.perf_counter()
        self._reply = reply
        self._go(S.THINKING)
        log.info("Voice message submitted (%d chars)", len(text))
        return reply

    # --- push to talk ------------------------------------------------------------------------

    def start_ptt(self, conversation_id: str | None, set_conversation: bool) -> None:
        if not self._require_enabled():
            return
        if set_conversation:
            self._conversation_id = conversation_id
        if self._session_token is not None:
            # Hands-free listening is already on; the button only silences ZORO.
            if self._reply is not None:
                self._abort_reply(self._reply, "new_request")
            return
        state = self.machine.state
        if state in (S.RECORDING, S.LISTENING) and self._capturing():
            return  # already capturing
        if self._capturing():
            self._queued_ptt = True  # a transcription is still running: start after it is cancelled
            self.cancel()
            return
        if self._reply is not None:
            self._abort_reply(self._reply, "new_request")
        self._begin(self._run_ptt(), "ptt")

    def _begin(self, coro: Coroutine[Any, Any, None], name: str) -> None:
        task = self._spawn(coro, f"voice-{name}")
        self._activity = task

        def ended(t: asyncio.Task[Any]) -> None:
            if self._activity is t:
                self._activity = None
                self._utterance = None
                self._stop_event = None
            if self._queued_ptt and not self._closed:
                self._queued_ptt = False
                self.start_ptt(None, False)

        task.add_done_callback(ended)

    def _capturing(self) -> bool:
        return self._activity is not None and not self._activity.done()

    def stop_recording(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()

    def cancel(self) -> None:
        """Discard the current recording or transcription, and any transcript awaiting one."""
        if self._utterance is not None:
            self._utterance.cancel("user")
        if self._pending is not None:
            self._emit("voice.transcription.discarded", id=self._pending.id)
            self._pending = None

    def interrupt(self, reason: str = "user") -> None:
        reply = self._reply
        if reply is not None and not reply.aborted:
            self._abort_reply(reply, reason)
            return
        self.cancel()

    async def _open_mic(self, stream: MicStream) -> None:
        await stream.open()
        self._mic_active = True
        self._publish_state()

    async def _close_mic(self, stream: MicStream) -> None:
        await stream.close()
        if self._mic_active:
            self._mic_active = False
            self._publish_state()

    def _mic_stream(self) -> MicStream:
        s = self._settings
        return MicStream(self._eng.audio, s.voice_input_device, s.voice_capture_rate)

    def _recorder(
        self,
        stream: MicStream,
        *,
        start_recording: bool,
        no_speech_timeout_s: float | None,
        on_speech_start: Callable[[], None] | None = None,
        preload: list[bytes] | None = None,
    ) -> Recorder:
        s = self._settings
        return Recorder(
            stream,
            silence_ms=s.voice_silence_ms,
            max_seconds=s.voice_max_record_s,
            sensitivity=s.voice_vad_sensitivity,
            start_recording=start_recording,
            auto_stop=True,
            no_speech_timeout_s=no_speech_timeout_s,
            on_level=self._emit_level,
            on_speech_start=on_speech_start,
            preload=preload,
        )

    async def _run_ptt(self) -> None:
        token = CancelToken()
        stop = asyncio.Event()
        self._utterance, self._stop_event = token, stop
        stream = self._mic_stream()
        rec_id = self._new_id("r")
        try:
            self._go(S.LISTENING)
            await self._open_mic(stream)
            self._go(S.RECORDING)
            self._emit(
                "voice.recording.started", id=rec_id, max_s=self._settings.voice_max_record_s
            )
            rec = await self._recorder(
                stream, start_recording=True, no_speech_timeout_s=PTT_NO_SPEECH_S
            ).record(token, stop)
        except Cancelled:
            self._emit("voice.recording.stopped", id=rec_id, duration_s=0.0, reason="cancelled")
            self._go_rest()
            return
        except VoiceError as exc:
            self._on_capture_failure(exc)
            return
        finally:
            await self._close_mic(stream)
            self._emit_level(0.0)
        await self._after_recording(rec, rec_id, token, standing=False)

    async def _after_recording(
        self, rec: Recording, rec_id: str, token: CancelToken, standing: bool
    ) -> ReplyRun | None:
        self._emit(
            "voice.recording.stopped",
            id=rec_id,
            duration_s=round(rec.duration_s, 2),
            reason=rec.reason.value,
        )
        if rec.speech_ms < MIN_SPEECH_MS or not rec.pcm:
            self._emit(
                "voice.transcription.failed",
                id=rec_id,
                code="empty",
                message="I didn't hear anything.",
                hint="Check the microphone in Settings → Voice, or speak closer to it.",
            )
            self._go_rest()
            return None
        self._last_pcm = (rec.pcm, time.monotonic())
        return await self._transcribe_and_submit(rec.pcm, token, standing, rec.capture_ms)

    def _on_capture_failure(self, exc: VoiceError) -> None:
        mic_problem = isinstance(
            exc, DeviceDisconnected | NoInputDevice | MicrophonePermissionDenied
        ) or exc.code in ("device_not_found", "audio_device_error", "engine_unavailable")
        self._emit_error(exc, state_error=mic_problem)
        self._stop_session("error")
        if not mic_problem:
            self._go_rest()

    # --- transcription -----------------------------------------------------------------------

    async def _transcribe_and_submit(
        self, pcm: bytes, token: CancelToken, standing: bool, capture_ms: int | None = None
    ) -> ReplyRun | None:
        tid = self._new_id("t")
        self._go(S.TRANSCRIBING)
        self._emit("voice.transcription.started", id=tid)
        request = build_request(self._settings)
        started = time.perf_counter()
        try:
            transcript = await self._eng.stt.transcribe(
                pcm,
                request,
                token,
                on_partial=lambda text: self._threadsafe_partial(tid, text),
            )
        except Cancelled:
            self._go_rest()
            return None
        except VoiceError as exc:
            self._emit(
                "voice.transcription.failed",
                id=tid,
                code=exc.code,
                message=exc.message,
                hint=exc.hint,
            )
            self._emit("voice.engine.status", **self._engine_status())
            self._go_rest()
            return None
        transcribe_ms = int((time.perf_counter() - started) * 1000)
        text = transcript.text.strip()
        if not text:
            self._emit(
                "voice.transcription.failed",
                id=tid,
                code="empty",
                message="I couldn't make out any words.",
                hint="Try again a little closer to the microphone.",
            )
            self._go_rest()
            return None
        info = {
            "id": tid,
            "text": text,
            "language": transcript.language,
            "language_probability": transcript.language_probability,
            "low_confidence": transcript.low_confidence,
            "device": transcript.device,
            "model": transcript.model,
            "fallback_reason": transcript.fallback_reason,
            "elapsed_ms": transcribe_ms,
        }
        if standing and transcript.low_confidence:
            # Hands-free listening never sends text it is unsure of.
            self._emit(
                "voice.transcription.failed",
                id=tid,
                code="low_confidence",
                message="I'm not sure I heard that right.",
                hint="Please say it again.",
            )
            self._go_rest()
            return None
        confirm = not standing and (transcript.low_confidence or not self._settings.voice_auto_send)
        if confirm:
            self._pending = PendingTranscript(tid, text, transcript.language)
            self._emit(
                "voice.transcription.completed",
                **info,
                needs_confirmation=True,
                submitted=False,
                turn_id=None,
            )
            self._go_rest()
            return None
        return self._send_transcript(info, text, transcript.language, capture_ms, transcribe_ms)

    def _send_transcript(
        self,
        info: dict[str, Any],
        text: str,
        language: str | None,
        capture_ms: int | None,
        transcribe_ms: int | None,
    ) -> ReplyRun | None:
        reply = self._submit(text, _reply_language(language))
        if reply is None:
            self._pending = PendingTranscript(info["id"], text, language)
            self._emit(
                "voice.transcription.completed",
                **info,
                needs_confirmation=True,
                submitted=False,
                turn_id=None,
            )
            self._emit(
                "voice.error",
                code="busy",
                message="ZORO is still answering. Press send to ask it once it is done.",
                hint=None,
                recoverable=True,
            )
            self._go_rest()
            return None
        reply.capture_ms, reply.transcribe_ms = capture_ms, transcribe_ms
        self._pending = None
        self._emit(
            "voice.transcription.completed",
            **info,
            needs_confirmation=False,
            submitted=True,
            turn_id=reply.turn_id,
        )
        return reply

    def confirm(self, transcript_id: str) -> None:
        if not self._require_enabled():
            return
        pending = self._pending
        if pending is None or pending.id != transcript_id:
            self._emit(
                "voice.error",
                code="no_pending",
                message="There is nothing to send.",
                hint=None,
                recoverable=True,
            )
            return
        if self.machine.state != S.IDLE:
            self._emit(
                "voice.error",
                code="not_idle",
                message="Finish the current voice activity first.",
                hint=None,
                recoverable=True,
            )
            return
        info = {
            "id": pending.id,
            "text": pending.text,
            "language": pending.language,
            "language_probability": None,
            "low_confidence": False,
            "device": None,
            "model": None,
            "fallback_reason": None,
            "elapsed_ms": None,
        }
        self._send_transcript(info, pending.text, pending.language, None, None)

    def retry(self) -> None:
        if not self._require_enabled():
            return
        kept = self._last_pcm
        if kept is None or time.monotonic() - kept[1] > LAST_RECORDING_TTL_S:
            self._last_pcm = None
            self._emit(
                "voice.error",
                code="nothing_to_retry",
                message="The last recording is no longer available.",
                hint="Record it again.",
                recoverable=True,
            )
            return
        if self.machine.state != S.IDLE or self._capturing():
            return
        self._begin(self._run_retry(kept[0]), "retry")

    async def _run_retry(self, pcm: bytes) -> None:
        token = CancelToken()
        self._utterance = token
        await self._transcribe_and_submit(pcm, token, standing=False)

    # --- hands-free sessions (continuous; wake word is added in a later step) -----------------

    def set_mode(
        self, mode: Mode, active: bool, conversation_id: str | None, set_conversation: bool
    ) -> None:
        if set_conversation:
            self._conversation_id = conversation_id
        self._spawn(self._set_mode(mode, active), "voice-mode")

    async def _set_mode(self, mode: Mode, active: bool) -> None:
        if self._settings.voice_mode != mode:
            new = await self._svc.db.run(self._svc.settings.update, SettingsPatch(voice_mode=mode))
            self._settings = new
            self._emit("voice.settings", settings=new.model_dump(mode="json"))
        if not active or mode == "push_to_talk":
            self._stop_session("user")
            self._publish_state()
            return
        if not self._require_enabled():
            return
        if self._session_token is not None:
            self._stop_session("restart")
            await self._wait_activity()
        if mode == "continuous":
            self._start_continuous()
        else:
            self._emit_error(
                VoiceError(
                    "Wake-word listening is not available yet.",
                    "It needs a trained 'Hey Zoro' model. Push-to-talk and continuous mode work.",
                )
            )

    def _start_continuous(self) -> None:
        token = CancelToken()
        self._session_token, self._session_mode = token, "continuous"
        self._emit("voice.session", active=True, mode="continuous", reason=None)
        self._publish_state()
        self._begin(self._run_continuous(token), "continuous")

    def _stop_session(self, reason: str) -> None:
        token = self._session_token
        if token is None:
            return
        token.cancel(reason)
        if self._utterance is not None:
            self._utterance.cancel(reason)

    async def _wait_activity(self) -> None:
        activity = self._activity
        if activity is not None and not activity.done():
            await asyncio.wait({activity}, timeout=3.0)

    async def _run_continuous(self, session: CancelToken) -> None:
        reason = "stopped"
        try:
            if self._reply is not None and self._reply.finished is not None:
                await self._reply.finished  # let a reply in progress finish first
            while not session.cancelled:
                self._go_rest()
                self._go(S.LISTENING)
                token = CancelToken()
                self._utterance = token
                stream = self._mic_stream()
                rec_id = self._new_id("r")
                try:
                    await self._open_mic(stream)
                    rec = await self._recorder(
                        stream,
                        start_recording=False,
                        no_speech_timeout_s=float(self._settings.voice_conversation_timeout_s),
                        on_speech_start=functools.partial(self._on_speech_start, rec_id),
                    ).record(token)
                except Cancelled:
                    if session.cancelled:
                        reason = session.reason or "stopped"
                        break
                    continue  # only this utterance was discarded: keep listening
                except VoiceError as exc:
                    self._on_capture_failure(exc)
                    reason = "error"
                    break
                finally:
                    await self._close_mic(stream)
                    self._emit_level(0.0)
                if rec.reason == StopReason.NO_SPEECH:
                    reason = "timeout"
                    break
                reply = await self._after_recording(rec, rec_id, token, standing=True)
                if reply is not None and reply.finished is not None:
                    await reply.finished
                    await asyncio.sleep(SESSION_COOLDOWN_S)
        finally:
            self._session_token = None
            self._session_mode = None
            self._emit("voice.session", active=False, mode="continuous", reason=reason)
            if self.machine.state not in (S.ERROR, S.DISABLED) and self._reply is None:
                self._go_rest()
            self._publish_state()

    def _on_speech_start(self, rec_id: str) -> None:
        self._go(S.RECORDING)
        self._emit("voice.recording.started", id=rec_id, max_s=self._settings.voice_max_record_s)

    # --- speaker test --------------------------------------------------------------------------

    def speak_test(self, text: str, language: str = "en") -> bool:
        if not self._require_enabled() or self.machine.state != S.IDLE or self._reply is not None:
            return False
        reply = ReplyRun(self._new_id("test"), voice_turn=False, kind="test", language=language)
        reply.finished = asyncio.get_running_loop().create_future()
        self._replies[reply.turn_id] = reply
        self._reply = reply
        if not self._start_pipeline(reply):
            self._finalize_reply(reply)
            return False
        assert reply.pipeline is not None
        reply.pipeline.feed(text)
        reply.pipeline.end_text()
        return True

    # --- settings and devices ------------------------------------------------------------------

    async def apply_settings(self, new: UserSettings) -> None:
        old, self._settings = self._settings, new
        if not new.microphone_enabled and old.microphone_enabled:
            await self._disable(unload=True)
        elif new.microphone_enabled and self.machine.state == S.DISABLED:
            self.machine.go(S.IDLE)
        elif self._session_token is not None and (
            old.voice_input_device != new.voice_input_device
            or old.voice_capture_rate != new.voice_capture_rate
        ):
            self._stop_session("device_changed")  # reopen on the new device
            await self._wait_activity()
            if new.voice_mode == "continuous":
                self._start_continuous()
        self._publish_state()
        self._emit("voice.engine.status", **self._engine_status())

    async def _disable(self, unload: bool) -> None:
        self._stop_session("disabled")
        self.cancel()
        if self._reply is not None:
            self._abort_reply(self._reply, "disabled")
        self._player.stop()
        activity = self._activity
        if activity is not None and not activity.done():
            activity.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await activity
        if self._error_reset is not None:
            self._error_reset.cancel()
            self._error_reset = None
        self._last_pcm = None
        self._pending = None
        self._mic_active = False
        self.machine.force(S.DISABLED)
        if unload:
            for engine in (self._eng.stt, self._eng.tts):
                with contextlib.suppress(Exception):
                    await engine.unload()

    async def devices(self) -> dict[str, Any]:
        s = self._settings
        snap = await asyncio.to_thread(
            snapshot_devices, self._eng.audio, s.voice_input_device, s.voice_output_device
        )
        return snap.model_dump()

    async def publish_devices(self) -> None:
        self._emit("voice.devices", **await self.devices())

    def _engine_status(self) -> dict[str, Any]:
        s = self._settings
        request = build_request(s)
        wake = self._eng.wake.status(s.voice_wake_model_path) if self._eng.wake else None
        return {
            "stt": self._safe_status(lambda: self._eng.stt.status(request)),
            "tts": self._safe_status(self._eng.tts.status),
            "wake": wake.model_dump()
            if wake
            else {
                "engine": "none",
                "status": "unavailable",
                "detail": "No wake-word engine is installed",
                "hint": None,
                "info": {},
            },
        }

    @staticmethod
    def _safe_status(fn: Callable[[], Any]) -> dict[str, Any]:
        try:
            return dict(fn().model_dump())
        except Exception as exc:
            log.exception("Engine status failed")
            return {
                "engine": "unknown",
                "status": "unavailable",
                "detail": f"Status check failed ({type(exc).__name__})",
                "hint": None,
                "info": {},
            }

    async def status(self) -> dict[str, Any]:
        engines = await asyncio.to_thread(self._engine_status)
        return {
            **self.snapshot(),
            "engines": engines,
            "downloading": self._downloading,
            "last_timing": self.last_timing.model_dump() if self.last_timing else None,
            "pending_transcript": (
                {"id": self._pending.id, "text": self._pending.text} if self._pending else None
            ),
            "models": [
                m.model_dump() for m in catalog(self._svc.config, self._settings.voice_stt_model)
            ],
        }

    async def health(self) -> ComponentHealth:
        if self.machine.state == S.DISABLED:
            return ComponentHealth(
                name="voice",
                status="not_configured",
                detail="Voice is off (microphone not enabled)",
            )
        engines = await asyncio.to_thread(self._engine_status)
        problems = [
            f"{label}: {engines[key]['detail']}"
            for key, label in (("stt", "speech recognition"), ("tts", "speech output"))
            if engines[key]["status"] not in ("ok", "degraded")
        ]
        if problems:
            return ComponentHealth(name="voice", status="degraded", detail="; ".join(problems))
        degraded = [
            engines[k]["detail"] for k in ("stt", "tts") if engines[k]["status"] == "degraded"
        ]
        return ComponentHealth(
            name="voice",
            status="degraded" if degraded else "ok",
            detail=degraded[0] if degraded else "Voice ready",
        )

    # --- model download ------------------------------------------------------------------------

    def start_stt_download(self, size: str) -> bool:
        downloader = self._eng.downloader
        if downloader is None or size not in STT_MODELS or self._downloading is not None:
            return False
        self._downloading = size
        self._spawn(self._download(downloader, size), f"voice-download-{size}")
        return True

    async def _download(self, downloader: ModelDownloader, size: str) -> None:
        token = CancelToken()
        total = STT_MODELS[size].approx_download_mb * 1_000_000

        def progress(done: int, approx_total: int) -> None:
            self._emit(
                "voice.model.progress",
                model=size,
                status="downloading",
                bytes=done,
                approx_total=approx_total,
            )

        self._emit(
            "voice.model.progress", model=size, status="downloading", bytes=0, approx_total=total
        )
        try:
            await downloader.download(size, token, progress)
            self._emit(
                "voice.model.progress", model=size, status="done", bytes=None, approx_total=total
            )
        except VoiceError as exc:
            self._emit(
                "voice.model.progress",
                model=size,
                status="failed",
                bytes=None,
                approx_total=total,
                message=exc.message,
                hint=exc.hint,
            )
        finally:
            self._downloading = None
            self._emit("voice.engine.status", **self._engine_status())

    # --- client messages -----------------------------------------------------------------------

    def handle(self, message: VoiceClientMessage) -> None:
        """Runs one validated `voice.*` client message. Never blocks; replies go out as events."""
        if isinstance(message, VoiceStart):
            provided = "conversation_id" in message.data.model_fields_set
            self.start_ptt(message.data.conversation_id, provided)
        elif isinstance(message, VoiceStop):
            self.stop_recording()
        elif isinstance(message, VoiceCancel):
            self.cancel()
        elif isinstance(message, VoiceInterrupt):
            self.interrupt()
        elif isinstance(message, VoiceRetry):
            self.retry()
        elif isinstance(message, VoiceConfirm):
            self.confirm(message.data.transcript_id)
        elif isinstance(message, VoiceContext):
            self._conversation_id = message.data.conversation_id
        elif isinstance(message, VoiceModeSet):
            provided = "conversation_id" in message.data.model_fields_set
            self.set_mode(
                message.data.mode, message.data.active, message.data.conversation_id, provided
            )
        elif isinstance(message, VoiceStatusRequest):
            self._spawn(self._publish_status(), "voice-status")
        elif isinstance(message, VoiceDevicesRefresh):
            self._spawn(self.publish_devices(), "voice-devices")
        elif isinstance(message, VoiceDeviceSelect):
            key = "voice_input_device" if message.data.kind == "input" else "voice_output_device"
            patch = SettingsPatch.model_validate({key: message.data.device})
            self._spawn(self.configure(patch), "voice-device")
        elif isinstance(message, VoiceConfigure):
            data: ConfigureData = message.data
            self._spawn(self.configure(data.settings), "voice-configure")

    async def _publish_status(self) -> None:
        self._emit("voice.engine.status", **self._engine_status())

    async def configure(self, patch: SettingsPatch) -> UserSettings:
        new = await self._svc.db.run(self._svc.settings.update, patch)
        await self.apply_settings(new)
        self._emit("voice.settings", settings=new.model_dump(mode="json"))
        return new


def _reply_language(language: str | None) -> str:
    """Whisper language codes ("en", "hi") to the reply language names the AI layer uses."""
    return "hi" if language == "hi" else "en"
