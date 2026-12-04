"""Cancelling while a device call is still running in a worker thread must not leave a stream open.

`asyncio.to_thread` cannot be interrupted: cancelling the awaiting task leaves the thread running,
so without care a stream opened by that thread is never closed (for the microphone, that means it
stays live while ZORO says it is off).
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import AsyncIterator
from typing import Any

import pytest

from zoro.voice.audio_capture import MicStream
from zoro.voice.cancel import CancelToken
from zoro.voice.fakes import FakeAudioBackend
from zoro.voice.interfaces import AudioChunk
from zoro.voice.playback import Player

RATE = 16000


class SlowBackend(FakeAudioBackend):
    """Opening a device blocks until the test releases it."""

    def __init__(self) -> None:
        super().__init__()
        self.opening = threading.Event()
        self.release = threading.Event()

    def _wait(self) -> None:
        self.opening.set()
        assert self.release.wait(5)

    def open_input(self, *args: Any) -> Any:
        self._wait()
        return super().open_input(*args)

    def open_output(self, device: str | None, sample_rate: int) -> Any:
        self._wait()
        return super().open_output(device, sample_rate)


async def _cancel_while_opening(task: asyncio.Task[Any], backend: SlowBackend) -> None:
    assert await asyncio.to_thread(backend.opening.wait, 5)
    task.cancel()
    await asyncio.sleep(0.05)
    backend.release.set()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.2)  # let any worker thread finish


async def _one_chunk() -> AsyncIterator[AudioChunk]:
    yield AudioChunk(bytes(RATE * 2), RATE)


def test_cancel_while_opening_the_speaker_closes_the_stream() -> None:
    async def scenario() -> None:
        backend = SlowBackend()
        player = Player(backend, lambda: None, lambda: 1.0)
        task = asyncio.create_task(player.play(_one_chunk(), CancelToken()))
        await _cancel_while_opening(task, backend)
        assert len(backend.outputs) == 1
        assert backend.outputs[0].closed and backend.outputs[0].written == []

    asyncio.run(scenario())


def test_cancel_while_opening_the_microphone_closes_it() -> None:
    async def scenario() -> None:
        backend = SlowBackend()
        stream = MicStream(backend, None, RATE)
        task = asyncio.create_task(stream.open())
        await _cancel_while_opening(task, backend)
        assert len(backend.inputs) == 1
        assert backend.inputs[0].closed
        assert not stream.is_open

    asyncio.run(scenario())


def test_speaker_is_not_closed_while_a_write_is_still_running() -> None:
    """Closing a PortAudio stream while another thread writes to it can crash the process."""

    events: list[str] = []
    writing = threading.Event()
    release = threading.Event()

    class SlowWrite:
        def write(self, data: bytes) -> None:
            writing.set()
            release.wait(5)
            events.append("write returned")

        def abort(self) -> None:
            events.append("abort")
            threading.Timer(0.1, release.set).start()  # a real abort unblocks write shortly after

        def drain(self) -> None:
            return

        def close(self) -> None:
            events.append("close")

    class Backend(FakeAudioBackend):
        def open_output(self, device: str | None, sample_rate: int) -> Any:
            return SlowWrite()

    async def scenario() -> None:
        player = Player(Backend(), lambda: None, lambda: 1.0)
        task = asyncio.create_task(player.play(_one_chunk(), CancelToken()))
        assert await asyncio.to_thread(writing.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert events.index("write returned") < events.index("close"), events
        assert "abort" in events

    asyncio.run(scenario())
