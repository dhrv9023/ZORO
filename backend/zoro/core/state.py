from __future__ import annotations

import logging
from enum import StrEnum

from pydantic import BaseModel

from zoro.core.events import EventBus

log = logging.getLogger(__name__)


class AssistantState(StrEnum):
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    EXECUTING = "executing"
    ERROR = "error"


class StateInfo(BaseModel):
    state: AssistantState = AssistantState.IDLE
    detail: str | None = None


class StateManager:
    def __init__(self, bus: EventBus) -> None:
        self._bus = bus
        self._current = StateInfo()

    @property
    def current(self) -> StateInfo:
        return self._current

    def set(self, state: AssistantState, detail: str | None = None) -> None:
        new = StateInfo(state=state, detail=detail)
        if new == self._current:
            return
        log.debug("State %s -> %s", self._current.state, state)
        self._current = new
        self._bus.publish({"type": "state", "data": new.model_dump(mode="json")}, droppable=False)
