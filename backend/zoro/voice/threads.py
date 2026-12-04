"""Running blocking device calls in worker threads without losing track of them on cancellation.

A thread cannot be cancelled. If the awaiting task is, the call still completes, so we wait for it
before the cancellation continues: a stream it opened can then be closed, and a stream is never
closed while another thread is still inside it.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


async def to_thread_complete(
    func: Callable[[], T],
    *,
    on_cancel: Callable[[], None] | None = None,
    dispose: Callable[[T], None] | None = None,
) -> T:
    """`asyncio.to_thread` that does not abandon its thread.

    On cancellation: calls `on_cancel` (to unblock the call), waits for the thread, passes any
    result to `dispose`, then re-raises.
    """
    task = asyncio.ensure_future(asyncio.to_thread(func))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if on_cancel is not None:
            with contextlib.suppress(Exception):
                on_cancel()
        while not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({task})
        if task.exception() is None and dispose is not None:
            with contextlib.suppress(Exception):
                dispose(task.result())
        raise
