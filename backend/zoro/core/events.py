from __future__ import annotations

import asyncio
from typing import Any

Event = dict[str, Any]

# Sent to a subscriber that fell too far behind on events that must not be dropped.
# The WebSocket closes on it so the client reconnects and resynchronises from REST.
OVERFLOW_EVENT: Event = {"type": "_overflow"}


class EventBus:
    """In-process fan-out of events to subscribers (one bounded queue per subscriber).

    Must be used from the event loop thread. Droppable events (telemetry) discard the oldest
    queued event when a subscriber is full. Non-droppable events (chat stream, state) never
    lose data silently: an overflowing subscriber is cut off with OVERFLOW_EVENT instead.
    """

    def __init__(self, queue_size: int = 256) -> None:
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

    def publish(self, event: Event, *, droppable: bool = True) -> None:
        for queue in tuple(self._subscribers):
            if droppable:
                offer(queue, event)
                continue
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                self._subscribers.discard(queue)
                _drain(queue)
                queue.put_nowait(OVERFLOW_EVENT)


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


def _drain(queue: asyncio.Queue[Event]) -> None:
    while True:
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            return
