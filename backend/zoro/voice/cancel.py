"""A cancellation flag that worker threads and asyncio tasks can both observe."""

from __future__ import annotations

import asyncio
import threading

from zoro.voice.exceptions import Cancelled


class CancelToken:
    """One token per voice activity. Cancelling it never affects another activity or an AI turn."""

    def __init__(self) -> None:
        self._flag = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._event: asyncio.Event | None = None
        self.reason: str | None = None

    @property
    def cancelled(self) -> bool:
        return self._flag.is_set()

    def cancel(self, reason: str = "cancelled") -> None:
        """Safe to call from any thread."""
        if self._flag.is_set():
            return
        self.reason = reason
        self._flag.set()
        if self._event is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(self._event.set)

    def check(self) -> None:
        if self._flag.is_set():
            raise Cancelled(self.reason or "cancelled")

    async def wait(self) -> None:
        """Returns once cancelled. Call from the event loop thread."""
        if self._event is None:
            self._loop = asyncio.get_running_loop()
            self._event = asyncio.Event()
            if self._flag.is_set():
                self._event.set()
        await self._event.wait()
