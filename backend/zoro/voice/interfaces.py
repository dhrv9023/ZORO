"""Engine and device interfaces. Everything the manager talks to is one of these, so each engine
(microphone library, speech recognition, speech synthesis, wake word, speaker output) can be
replaced, and tests can run with fakes and no hardware."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from zoro.voice.cancel import CancelToken
from zoro.voice.models import (
    AudioDevice,
    EngineStatus,
    TranscribeRequest,
    Transcript,
    VoiceInfo,
)

# --- audio devices -------------------------------------------------------------------------------


class InputHandle(Protocol):
    """An open microphone stream. Blocks are delivered to the callback on an audio thread."""

    def start(self) -> None: ...

    def stop(self) -> None:
        """Idempotent. After it returns no more blocks are delivered."""
        ...

    def close(self) -> None: ...


class OutputHandle(Protocol):
    sample_rate: int

    def write(self, pcm: bytes) -> None:
        """Queue audio for playback. May block until the device accepts it."""
        ...

    def abort(self) -> None:
        """Drop everything not yet played. Safe to call from another thread while write() blocks."""
        ...

    def drain(self) -> None:
        """Block until all queued audio has played."""
        ...

    def close(self) -> None: ...


# on_block(pcm16_mono) is called from the audio thread; on_closed(error) when the device goes away.
BlockCallback = Callable[[bytes], None]
ClosedCallback = Callable[[str | None], None]


@runtime_checkable
class AudioBackend(Protocol):
    name: str

    def list_devices(self) -> list[AudioDevice]:
        """Raises EngineUnavailable when the audio library cannot be loaded."""
        ...

    def open_input(
        self,
        device: str | None,
        sample_rate: int,
        block_samples: int,
        on_block: BlockCallback,
        on_closed: ClosedCallback,
    ) -> InputHandle:
        """Raises NoInputDevice, DeviceNotFound, MicrophonePermissionDenied or AudioDeviceError."""
        ...

    def open_output(self, device: str | None, sample_rate: int) -> OutputHandle:
        """Raises NoOutputDevice, DeviceNotFound or AudioDeviceError."""
        ...


# --- speech recognition --------------------------------------------------------------------------


PartialCallback = Callable[[str], None]


@runtime_checkable
class SttEngine(Protocol):
    name: str

    def status(self, request: TranscribeRequest) -> EngineStatus:
        """Cheap: must not load a model or touch the network."""
        ...

    async def transcribe(
        self,
        pcm: bytes,
        request: TranscribeRequest,
        cancel: CancelToken,
        on_partial: PartialCallback | None = None,
    ) -> Transcript:
        """`pcm` is 16 kHz mono signed 16-bit little-endian. Loads the model on first use.

        Raises ModelMissing, EngineUnavailable, GpuOutOfMemory, TranscriptionFailed or Cancelled.
        """
        ...

    async def unload(self) -> None: ...


# --- speech synthesis ----------------------------------------------------------------------------


@dataclass(frozen=True)
class AudioChunk:
    pcm: bytes  # signed 16-bit little-endian mono
    sample_rate: int


@runtime_checkable
class TtsEngine(Protocol):
    name: str

    def status(self) -> EngineStatus: ...

    def voices(self) -> list[VoiceInfo]:
        """Voices that are actually installed. Never lists a voice that is not on disk."""
        ...

    def synthesize(
        self, text: str, voice_id: str, speed: float, cancel: CancelToken
    ) -> AsyncIterator[AudioChunk]:
        """Raises VoiceNotFound, EngineUnavailable, SynthesisFailed or Cancelled."""
        ...

    async def unload(self) -> None: ...


# --- wake word -----------------------------------------------------------------------------------


@runtime_checkable
class WakeWordEngine(Protocol):
    name: str
    frame_samples: int  # samples (16 kHz) per process() call

    def status(self, model_path: str | None) -> EngineStatus:
        """Cheap: reports not_configured / model_missing / unavailable / ok without loading."""
        ...

    def load(self, model_path: str) -> None:
        """Raises WakeWordUnavailable or ModelMissing."""
        ...

    def process(self, frame: bytes) -> float:
        """Score in 0..1 for one frame of `frame_samples` 16 kHz samples."""
        ...

    def reset(self) -> None: ...

    def unload(self) -> None: ...
