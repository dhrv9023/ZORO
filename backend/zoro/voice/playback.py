"""Audio playback with immediate interruption.

One Player owns the speaker. `play()` calls are serialised by a lock, so two replies can never
speak over each other, and `stop()` aborts the stream mid-write rather than waiting for buffered
audio to finish.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

from zoro.voice.audio_capture import normalise_level
from zoro.voice.cancel import CancelToken
from zoro.voice.config import BYTES_PER_SAMPLE
from zoro.voice.exceptions import Cancelled, VoiceError
from zoro.voice.interfaces import AudioBackend, AudioChunk, OutputHandle
from zoro.voice.pcm import duration_s, rms, scale

log = logging.getLogger(__name__)

SLICE_MS = 100  # audio is written in slices this long, so a stop takes effect within one slice


@dataclass
class PlayStats:
    audio_s: float = 0.0  # seconds of audio handed to the device
    wall_s: float = 0.0


def _slices(data: bytes, rate: int) -> list[bytes]:
    size = max(BYTES_PER_SAMPLE, rate * SLICE_MS // 1000 * BYTES_PER_SAMPLE)
    return [data[i : i + size] for i in range(0, len(data), size)]


class Player:
    def __init__(
        self,
        backend: AudioBackend,
        output_device: Callable[[], str | None],
        volume: Callable[[], float],
        on_level: Callable[[float], None] | None = None,
    ) -> None:
        self._backend = backend
        self._output_device = output_device
        self._volume = volume
        self._on_level = on_level
        self._lock = asyncio.Lock()
        self._out: OutputHandle | None = None
        self._token: CancelToken | None = None

    @property
    def active(self) -> bool:
        return self._token is not None

    def stop(self, token: CancelToken | None = None) -> None:
        """Abort what is playing now. With a token, only if that token owns the current playback."""
        current = self._token
        if current is None or (token is not None and token is not current):
            return
        current.cancel("stopped")
        out = self._out
        if out is not None:
            with contextlib.suppress(Exception):
                out.abort()

    async def play(self, chunks: AsyncIterator[AudioChunk], cancel: CancelToken) -> PlayStats:
        """Plays every chunk, in order. Raises Cancelled if stopped, or a VoiceError for device
        problems."""
        async with self._lock:
            started = time.perf_counter()
            stats = PlayStats()
            self._token = cancel
            out: OutputHandle | None = None
            rate = 0
            try:
                async for chunk in chunks:
                    cancel.check()
                    if out is None or rate != chunk.sample_rate:
                        if out is not None:
                            await asyncio.to_thread(self._finish, out, cancel)
                            await asyncio.to_thread(self._close, out)
                            self._out = out = None
                        out = await asyncio.to_thread(
                            self._backend.open_output, self._output_device(), chunk.sample_rate
                        )
                        self._out = out
                        rate = chunk.sample_rate
                        cancel.check()
                    data = scale(chunk.pcm, self._volume())
                    for piece in _slices(data, rate):
                        cancel.check()
                        if self._on_level is not None:
                            self._on_level(normalise_level(rms(piece)))
                        await asyncio.to_thread(self._write, out, piece, cancel)
                        stats.audio_s += duration_s(piece, rate)
                if out is not None:
                    await asyncio.to_thread(self._finish, out, cancel)
                    cancel.check()
            except BaseException:
                if out is not None:
                    with contextlib.suppress(Exception):
                        out.abort()
                raise
            finally:
                self._token = None
                self._out = None
                if self._on_level is not None:
                    self._on_level(0.0)
                if out is not None:
                    await asyncio.shield(asyncio.to_thread(self._close, out))
                stats.wall_s = time.perf_counter() - started
            return stats

    @staticmethod
    def _write(out: OutputHandle, piece: bytes, cancel: CancelToken) -> None:
        try:
            out.write(piece)
        except VoiceError:
            if cancel.cancelled:
                raise Cancelled(cancel.reason or "stopped") from None
            raise

    @staticmethod
    def _finish(out: OutputHandle, cancel: CancelToken) -> None:
        try:
            out.drain()
        except VoiceError:
            if cancel.cancelled:
                raise Cancelled(cancel.reason or "stopped") from None
            raise

    @staticmethod
    def _close(out: OutputHandle) -> None:
        try:
            out.close()
        except Exception:
            log.debug("Closing the output stream failed", exc_info=True)
