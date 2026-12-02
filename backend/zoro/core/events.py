from __future__ import annotations

import asyncio
from typing import Any

Event = dict[str, Any]


class EventBus:
    """In-process fan-out of events to subscribers (one bounded queue per subscriber).

    Must be used from the event loop thread. A slow subscriber loses its oldest events
    rather than blocking publishers or growing without bound.
    """

    def __init__(self, queue_size: int = 100) -> None:
        self._queue_size = queue_size
        self._subscribers: set[asyncio.Queue[Event]] = set()

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def subscribe(self) -> asyncio.Queue[Event]:
        queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=self._queue_size)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Event]) -> None:
        self._subscribers.discard(queue)

    def publish(self, event: Event) -> None:
        for queue in tuple(self._subscribers):
            offer(queue, event)


def offer(queue: asyncio.Queue[Event], event: Event) -> None:
    """Put without blocking, discarding the oldest queued event if the queue is full."""
    while True:
        try:
            queue.put_nowait(event)
            return
        except asyncio.QueueFull:
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
