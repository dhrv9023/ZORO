"""Microphone capture: a bounded stream of 16 kHz mono blocks, and a recorder that turns it into
one utterance using voice activity detection.

Audio never leaves this process: capture happens in the backend, the UI only receives events.
Nothing here writes audio to disk. Memory is bounded twice: the block queue drops its oldest
block when the consumer falls behind, and a recording stops at `HARD_MAX_RECORD_S`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from typing import Any

from zoro.voice.cancel import CancelToken
from zoro.voice.config import (
    BYTES_PER_SAMPLE,
    FRAME_MS,
    HARD_MAX_RECORD_S,
    STT_SAMPLE_RATE,
)
from zoro.voice.exceptions import (
    AudioDeviceError,
    Cancelled,
    DeviceDisconnected,
    StreamClosed,
)
from zoro.voice.interfaces import AudioBackend, InputHandle
from zoro.voice.pcm import decimate, peak, rms
from zoro.voice.threads import to_thread_complete
from zoro.voice.vad import EnergyVad, Phase, UtteranceDetector

log = logging.getLogger(__name__)

PREROLL_MS = 300  # audio kept from before speech onset so the first word is not clipped
LEVEL_EVERY_BLOCKS = 3  # one level update per 60 ms
LEVEL_FULL_SCALE_RMS = 0.15  # an RMS at or above this reads as level 1.0
_END = object()


def normalise_level(block_rms: float) -> float:
    return min(1.0, block_rms / LEVEL_FULL_SCALE_RMS)


class MicStream:
    """An open microphone delivering 16 kHz mono blocks of FRAME_MS to the event loop."""

    def __init__(
        self,
        backend: AudioBackend,
        device: str | None,
        capture_rate: int = STT_SAMPLE_RATE,
        queue_blocks: int = 1000,  # 20 s of audio; real-time capture never gets close
    ) -> None:
        self._backend = backend
        self._device = device
        self._requested_rate = capture_rate
        self._queue: asyncio.Queue[object] = asyncio.Queue(maxsize=queue_blocks)
        self._handle: InputHandle | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._factor = 1
        self._closing = False
        self._ended = False
        self._error: str | None = None
        self.dropped = 0
        self.rate_used = 0
        self._max_block_bytes = 0

    @property
    def is_open(self) -> bool:
        return self._handle is not None and not self._closing

    async def open(self) -> None:
        """Raises NoInputDevice, DeviceNotFound, MicrophonePermissionDenied or AudioDeviceError."""
        self._loop = asyncio.get_running_loop()
        rates = [self._requested_rate] + [
            r for r in (48000, STT_SAMPLE_RATE) if r != self._requested_rate
        ]
        last: AudioDeviceError | None = None
        for rate in rates:
            self._factor = rate // STT_SAMPLE_RATE
            block_samples = rate * FRAME_MS // 1000
            # Set before the stream starts, since blocks can arrive immediately. A well-behaved device
            # sends exactly one block of this size; allow generous slack.
            self._max_block_bytes = block_samples * 2 * 4
            try:
                handle = await to_thread_complete(
                    partial(self._open_started, rate, block_samples),
                    dispose=lambda opened: opened.close(),  # never leave a cancelled mic running
                )
            except AudioDeviceError as exc:
                last = exc
                log.info("Microphone did not open at %d Hz: %s", rate, exc.message)
                continue
            self._handle = handle
            self.rate_used = rate
            if rate != self._requested_rate:
                log.info("Microphone opened at %d Hz instead of %d Hz", rate, self._requested_rate)
            return
        assert last is not None
        raise last

    def _open_started(self, rate: int, block_samples: int) -> InputHandle:
        handle = self._backend.open_input(
            self._device, rate, block_samples, self._on_block, self._on_closed
        )
        try:
            handle.start()
        except BaseException:
            handle.close()
            raise
        return handle

    # audio thread ---------------------------------------------------------------------------

    def _on_block(self, data: bytes) -> None:
        if self._closing or self._loop is None:
            return
        if self._max_block_bytes and len(data) > self._max_block_bytes:
            self.dropped += 1  # malformed: not audio this stream asked for
            return
        if self._factor > 1:
            data = decimate(data, self._factor)
        with contextlib.suppress(RuntimeError):  # the loop is already closed during shutdown
            self._loop.call_soon_threadsafe(self._push, data)

    def _on_closed(self, error: str | None) -> None:
        if self._closing or self._loop is None:
            return
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(self._end, error or "The microphone disconnected.")

    # event loop thread ----------------------------------------------------------------------

    def _push(self, item: object) -> None:
        if self._queue.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                self._queue.get_nowait()
            self.dropped += 1
        self._queue.put_nowait(item)

    def _end(self, error: str | None) -> None:
        if self._ended:
            return
        self._ended = True
        self._error = error
        self._push(_END)

    async def next_block(self) -> bytes:
        """The next 20 ms block. Raises DeviceDisconnected or StreamClosed at the end."""
        item = await self._queue.get()
        if item is _END:
            self._push(_END)  # keep failing for any later reader
            if self._error is not None:
                raise DeviceDisconnected(
                    self._error,
                    "Reconnect the microphone, or pick another one in Settings → Voice.",
                )
            raise StreamClosed("The microphone stream was closed")
        assert isinstance(item, bytes)
        return item

    async def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        handle, self._handle = self._handle, None
        if handle is not None:
            await asyncio.to_thread(handle.close)
        self._end(None)


class StopReason(StrEnum):
    SILENCE = "silence"
    MANUAL = "manual"
    MAX_DURATION = "max_duration"
    NO_SPEECH = "no_speech"


@dataclass(frozen=True)
class Recording:
    pcm: bytes
    reason: StopReason
    speech_ms: int
    capture_ms: int  # wall-clock time spent recording
    dropped_blocks: int

    @property
    def duration_s(self) -> float:
        return len(self.pcm) / (STT_SAMPLE_RATE * BYTES_PER_SAMPLE)


class Recorder:
    """Records one utterance from a MicStream.

    start_recording=True  (push-to-talk): everything from the first block is kept.
    start_recording=False (continuous / wake word): blocks are discarded, apart from a short
        pre-roll, until speech starts.
    auto_stop: end when speech is followed by `silence_ms` of silence.
    """

    def __init__(
        self,
        stream: MicStream,
        *,
        silence_ms: int,
        max_seconds: int,
        sensitivity: str = "medium",
        start_recording: bool,
        auto_stop: bool = True,
        no_speech_timeout_s: float | None = None,
        on_level: Callable[[float], None] | None = None,
        on_speech_start: Callable[[], None] | None = None,
        preload: list[bytes] | None = None,
    ) -> None:
        self._stream = stream
        self._silence_ms = silence_ms
        self._max_bytes = min(max_seconds, HARD_MAX_RECORD_S) * STT_SAMPLE_RATE * BYTES_PER_SAMPLE
        self._sensitivity = sensitivity
        self._start_recording = start_recording
        self._auto_stop = auto_stop
        self._no_speech_timeout_ms = (
            None if no_speech_timeout_s is None else int(no_speech_timeout_s * 1000)
        )
        self._on_level = on_level
        self._on_speech_start = on_speech_start
        # Blocks heard just before this recording began (voice barge-in): handled first.
        self._preload = list(preload or [])

    async def record(self, cancel: CancelToken, stop: asyncio.Event | None = None) -> Recording:
        """Raises Cancelled, DeviceDisconnected or StreamClosed."""
        loop = asyncio.get_running_loop()
        started = loop.time()
        vad = EnergyVad(self._sensitivity)
        detector = UtteranceDetector(silence_ms=self._silence_ms)
        preroll: deque[bytes] = deque(maxlen=PREROLL_MS // FRAME_MS)
        buf = bytearray()
        recording = self._start_recording
        speech_blocks = 0
        seen = 0

        loudest = highest = 0.0

        def finish(reason: StopReason) -> Recording:
            # Numbers only, never audio: enough to tell "too quiet" from "nothing arrived".
            log.info(
                "Recording ended (%s): %d ms, speech %d ms, peak %.4f, loudest block %.4f, "
                "noise floor %.5f, threshold %.5f, dropped blocks %d",
                reason.value,
                seen * FRAME_MS,
                speech_blocks * FRAME_MS,
                highest,
                loudest,
                vad.floor,
                vad.threshold,
                self._stream.dropped,
            )
            return Recording(
                pcm=bytes(buf),
                reason=reason,
                speech_ms=speech_blocks * FRAME_MS,
                capture_ms=int((loop.time() - started) * 1000),
                dropped_blocks=self._stream.dropped,
            )

        cancel_task = asyncio.ensure_future(cancel.wait())
        stop_task = asyncio.ensure_future(stop.wait()) if stop is not None else None
        pending: set[asyncio.Future[Any]] = {cancel_task}
        if stop_task is not None:
            pending.add(stop_task)
        read: asyncio.Future[bytes] | None = None
        try:
            queued = deque(self._preload)
            while True:
                if queued:
                    if cancel.cancelled:
                        raise Cancelled(cancel.reason or "cancelled")
                    block = queued.popleft()
                else:
                    read = asyncio.ensure_future(self._stream.next_block())
                    done, _ = await asyncio.wait(
                        {read, *pending}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if cancel_task in done:
                        raise Cancelled(cancel.reason or "cancelled")
                    if read not in done:  # stop requested while waiting for audio
                        return finish(StopReason.MANUAL)
                    block = read.result()
                seen += 1

                level = rms(block)
                loudest, highest = max(loudest, level), max(highest, peak(block))
                if self._on_level is not None and seen % LEVEL_EVERY_BLOCKS == 0:
                    self._on_level(normalise_level(level))
                speech = vad.is_speech(level)
                if speech and recording:
                    speech_blocks += 1
                before = detector.phase
                phase = detector.update(speech)

                if recording:
                    buf += block
                else:
                    preroll.append(block)
                    if phase == Phase.SPEAKING:
                        recording = True
                        buf += b"".join(preroll)
                        preroll.clear()
                        speech_blocks = detector.speech_ms // FRAME_MS
                        if self._on_speech_start is not None:
                            self._on_speech_start()
                    elif (
                        self._no_speech_timeout_ms is not None
                        and detector.waited_ms >= self._no_speech_timeout_ms
                    ):
                        return finish(StopReason.NO_SPEECH)

                if recording and self._auto_stop:
                    if phase == Phase.ENDED:
                        return finish(StopReason.SILENCE)
                    if (
                        not self._start_recording
                        and before == Phase.SPEAKING
                        and phase == Phase.WAITING
                    ):
                        # A short blip, not speech: discard it and keep waiting.
                        recording = False
                        buf.clear()
                        speech_blocks = 0
                # No utterance has begun. A click or other blip counts a block or two of "speech"
                # without starting one, and must not leave the microphone open.
                if (
                    recording
                    and self._start_recording
                    and detector.phase == Phase.WAITING
                    and self._no_speech_timeout_ms is not None
                    and detector.waited_ms >= self._no_speech_timeout_ms
                ):
                    return finish(StopReason.NO_SPEECH)
                if len(buf) >= self._max_bytes:
                    del buf[self._max_bytes :]  # a single oversized block cannot exceed the cap
                    return finish(StopReason.MAX_DURATION)
                if stop_task is not None and stop_task.done():
                    return finish(StopReason.MANUAL)
        finally:
            for task in (read, cancel_task, stop_task):
                if task is not None and not task.done():
                    task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.gather(
                    *(t for t in (read, cancel_task, stop_task) if t is not None),
                    return_exceptions=True,
                )
