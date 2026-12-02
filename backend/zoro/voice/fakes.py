"""Deterministic stand-ins for every voice engine. They let the whole subsystem run in tests with
no microphone, speaker, GPU, model file or network. They are not used outside tests."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

from zoro.voice import pcm
from zoro.voice.cancel import CancelToken
from zoro.voice.config import FRAME_MS
from zoro.voice.exceptions import (
    AudioDeviceError,
    DeviceNotFound,
    ModelMissing,
    NoInputDevice,
    NoOutputDevice,
    VoiceError,
    VoiceNotFound,
    WakeWordUnavailable,
)
from zoro.voice.interfaces import (
    AudioChunk,
    BlockCallback,
    ClosedCallback,
    InputHandle,
    OutputHandle,
    PartialCallback,
)
from zoro.voice.models import (
    AudioDevice,
    EngineStatus,
    TranscribeRequest,
    Transcript,
    VoiceInfo,
)

# --- audio backend -------------------------------------------------------------------------------


class FakeInput:
    """Plays a scripted list of blocks from a thread, then `tail_silence_blocks` of silence, then
    nothing (a quiet but connected microphone). There is no pacing: the whole script is delivered
    as fast as the consumer's queue accepts it, so tests run in milliseconds, not audio time."""

    def __init__(
        self,
        blocks: list[bytes],
        block_samples: int,
        on_block: BlockCallback,
        on_closed: ClosedCallback,
        tail_silence_blocks: int,
    ) -> None:
        self._blocks = list(blocks)
        self._silence = bytes(block_samples * 2)
        self._on_block = on_block
        self.on_closed = on_closed
        self._tail = tail_silence_blocks
        self._stop = threading.Event()
        self._extra: list[bytes] = []
        self._thread: threading.Thread | None = None
        self.started = False
        self.closed = False
        self.delivered = 0

    def start(self) -> None:
        self.started = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="fake-mic")
        self._thread.start()

    def _run(self) -> None:
        index = 0
        while not self._stop.is_set():
            if index < len(self._blocks):
                block = self._blocks[index]
                index += 1
            elif index < len(self._blocks) + self._tail:
                index += 1
                block = self._silence
            elif self._extra:
                block = self._extra.pop(0)
            else:
                self._stop.wait(0.005)
                continue
            self._on_block(block)
            self.delivered += 1

    def inject(self, blocks: list[bytes]) -> None:
        """Deliver more audio after the scripted blocks (and their silence tail) are used up."""
        self._extra.extend(blocks)

    def disconnect(self, reason: str = "device removed") -> None:
        self._stop.set()
        self.on_closed(reason)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)

    def close(self) -> None:
        self.stop()
        self.closed = True


class FakeOutput:
    def __init__(self, sample_rate: int, realtime_factor: float) -> None:
        self.sample_rate = sample_rate
        self.written: list[bytes] = []
        self.aborted = False
        self.closed = False
        self._factor = realtime_factor
        self._abort = threading.Event()

    def write(self, data: bytes) -> None:
        if self._abort.is_set():
            return
        self.written.append(data)
        if self._factor > 0:
            self._abort.wait(pcm.duration_s(data, self.sample_rate) * self._factor)

    def abort(self) -> None:
        self.aborted = True
        self._abort.set()

    def drain(self) -> None:
        return

    def close(self) -> None:
        self.closed = True

    @property
    def total_bytes(self) -> int:
        return sum(len(b) for b in self.written)


class FakeAudioBackend:
    name = "fake"

    def __init__(self) -> None:
        self.devices = [
            AudioDevice(
                index=0,
                name="Fake Microphone",
                kind="input",
                host_api="fake",
                channels=1,
                default_sample_rate=16000,
                is_default=True,
            ),
            AudioDevice(
                index=1,
                name="Fake USB Mic",
                kind="input",
                host_api="fake",
                channels=1,
                default_sample_rate=48000,
            ),
            AudioDevice(
                index=2,
                name="Fake Speakers",
                kind="output",
                host_api="fake",
                channels=2,
                default_sample_rate=48000,
                is_default=True,
            ),
        ]
        self.script: list[bytes] = []
        # One script per open_input call, used before `script` (for multi-utterance sessions).
        self.script_queue: list[list[bytes]] = []
        self.tail_silence_blocks = 400
        self.realtime_factor = 0.0
        self.open_error: VoiceError | None = None
        self.output_error: VoiceError | None = None
        self.inputs: list[FakeInput] = []
        self.outputs: list[FakeOutput] = []
        self.opened_input_devices: list[str | None] = []
        self.opened_rates: list[int] = []
        self.unsupported_rates: set[int] = set()

    def list_devices(self) -> list[AudioDevice]:
        return list(self.devices)

    def open_input(
        self,
        device: str | None,
        sample_rate: int,
        block_samples: int,
        on_block: BlockCallback,
        on_closed: ClosedCallback,
    ) -> InputHandle:
        if self.open_error is not None:
            raise self.open_error
        inputs = [d for d in self.devices if d.kind == "input"]
        if not inputs:
            raise NoInputDevice("No microphone found")
        if device is not None and device not in {d.name for d in inputs}:
            raise DeviceNotFound(f"Microphone {device!r} not found")
        self.opened_rates.append(sample_rate)
        if sample_rate in self.unsupported_rates:
            raise AudioDeviceError(f"Invalid sample rate {sample_rate}")
        self.opened_input_devices.append(device)
        blocks = self.script_queue.pop(0) if self.script_queue else self.script
        handle = FakeInput(blocks, block_samples, on_block, on_closed, self.tail_silence_blocks)
        self.script = []
        self.inputs.append(handle)
        return handle

    def open_output(self, device: str | None, sample_rate: int) -> OutputHandle:
        if self.output_error is not None:
            raise self.output_error
        outputs = [d for d in self.devices if d.kind == "output"]
        if not outputs:
            raise NoOutputDevice("No speaker found")
        if device is not None and device not in {d.name for d in outputs}:
            raise DeviceNotFound(f"Speaker {device!r} not found")
        handle = FakeOutput(sample_rate, self.realtime_factor)
        self.outputs.append(handle)
        return handle


def speech_blocks(
    seconds: float, rate: int = 16000, amplitude: float = 0.3, freq: float = 220.0
) -> list[bytes]:
    """Tone blocks standing in for speech, split into capture-sized blocks."""
    block = int(rate * FRAME_MS / 1000)
    data = pcm.tone(freq, seconds, rate, amplitude)
    size = block * 2
    return [data[i : i + size] for i in range(0, len(data) - size + 1, size)]


def silence_blocks(seconds: float, rate: int = 16000) -> list[bytes]:
    block = int(rate * FRAME_MS / 1000)
    return [bytes(block * 2) for _ in range(int(seconds * 1000 / FRAME_MS))]


# --- speech recognition --------------------------------------------------------------------------


@dataclass
class FakeStt:
    """Returns scripted transcripts in order (the last one repeats)."""

    name: str = "fake-stt"
    results: list[Transcript | VoiceError] = field(default_factory=list)
    delay_s: float = 0.0
    partials: list[str] = field(default_factory=list)
    calls: list[TranscribeRequest] = field(default_factory=list)
    audio_sizes: list[int] = field(default_factory=list)
    unloaded: int = 0
    state: EngineStatus | None = None

    def status(self, request: TranscribeRequest) -> EngineStatus:
        return self.state or EngineStatus(
            engine=self.name,
            status="ok",
            detail="Fake engine",
            info={"device": "cpu", "model": request.model},
        )

    async def transcribe(
        self,
        pcm_data: bytes,
        request: TranscribeRequest,
        cancel: CancelToken,
        on_partial: PartialCallback | None = None,
    ) -> Transcript:
        self.calls.append(request)
        self.audio_sizes.append(len(pcm_data))
        for text in self.partials:
            if on_partial:
                on_partial(text)
        waited = 0.0
        while waited < self.delay_s:
            cancel.check()
            await asyncio.sleep(0.005)
            waited += 0.005
        cancel.check()
        if not self.results:
            return Transcript(text="", language=request.language)
        item = self.results[min(len(self.calls) - 1, len(self.results) - 1)]
        if isinstance(item, VoiceError):
            raise item
        return item

    async def unload(self) -> None:
        self.unloaded += 1


# --- speech synthesis ----------------------------------------------------------------------------


@dataclass
class FakeTts:
    name: str = "fake-tts"
    installed: list[VoiceInfo] = field(
        default_factory=lambda: [
            VoiceInfo(
                id="en_US-fake-medium",
                name="Fake English",
                language="en_US",
                language_code="en",
                quality="medium",
                sample_rate=22050,
                engine="fake-tts",
            ),
        ]
    )
    seconds_per_sentence: float = 0.05
    chunk_delay_s: float = 0.0
    spoken: list[tuple[str, str, float]] = field(default_factory=list)
    fail_with: VoiceError | None = None
    unloaded: int = 0

    def status(self) -> EngineStatus:
        if not self.installed:
            return EngineStatus(
                engine=self.name,
                status="model_missing",
                detail="No voices installed",
                hint="Place a voice in the voices folder",
            )
        return EngineStatus(engine=self.name, status="ok", detail=f"{len(self.installed)} voice(s)")

    def voices(self) -> list[VoiceInfo]:
        return list(self.installed)

    async def synthesize(
        self, text: str, voice_id: str, speed: float, cancel: CancelToken
    ) -> AsyncIterator[AudioChunk]:
        if self.fail_with is not None:
            raise self.fail_with
        voice = next((v for v in self.installed if v.id == voice_id), None)
        if voice is None:
            raise VoiceNotFound(f"Voice {voice_id!r} is not installed")
        self.spoken.append((text, voice_id, speed))
        for _ in range(2):
            cancel.check()
            if self.chunk_delay_s:
                await asyncio.sleep(self.chunk_delay_s)
            yield AudioChunk(
                pcm.tone(300, self.seconds_per_sentence / 2, voice.sample_rate), voice.sample_rate
            )

    async def unload(self) -> None:
        self.unloaded += 1


# --- wake word -----------------------------------------------------------------------------------


class FakeWakeWord:
    """Scores come from a callable or a list consumed one per frame (then 0.0)."""

    name = "fake-wakeword"
    frame_samples = 1280

    def __init__(self, scores: list[float] | Callable[[int], float] | None = None) -> None:
        self._scores = scores or []
        self.frames = 0
        self.loaded_path: str | None = None
        self.resets = 0
        self.unloaded = 0
        self.status_override: EngineStatus | None = None
        self.load_error: VoiceError | None = None

    def status(self, model_path: str | None) -> EngineStatus:
        if self.status_override is not None:
            return self.status_override
        if not model_path:
            return EngineStatus(
                engine=self.name,
                status="not_configured",
                detail="No wake-word model set",
                hint="Train or download a 'Hey Zoro' model and set its path",
            )
        return EngineStatus(engine=self.name, status="ok", detail="Fake wake word")

    def load(self, model_path: str) -> None:
        if self.load_error is not None:
            raise self.load_error
        if not model_path:
            raise ModelMissing("no model")
        self.loaded_path = model_path

    def process(self, frame: bytes) -> float:
        if self.loaded_path is None:
            raise WakeWordUnavailable("not loaded")
        index = self.frames
        self.frames += 1
        if callable(self._scores):
            return self._scores(index)
        return self._scores[index] if index < len(self._scores) else 0.0

    def reset(self) -> None:
        self.resets += 1

    def unload(self) -> None:
        self.loaded_path = None
        self.unloaded += 1


class FakeClock:
    """A manually advanced clock for cooldown tests."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
    """Poll from a plain thread/test; asyncio tests should use await asyncio.sleep loops instead."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()
