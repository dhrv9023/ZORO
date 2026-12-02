"""The voice state machine: explicit, validated transitions.

The backend owns this state. The UI only mirrors what `voice.state` events say; it never invents
a voice state of its own.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from zoro.voice.exceptions import InvalidTransition

log = logging.getLogger(__name__)


class VoiceState(StrEnum):
    DISABLED = "disabled"
    IDLE = "idle"
    WAKE_WORD_LISTENING = "wake_word_listening"
    LISTENING = "listening"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"
    THINKING = "thinking"
    SPEAKING = "speaking"
    INTERRUPTED = "interrupted"
    ERROR = "error"


S = VoiceState

# States the machine rests in between interactions.
RESTING = frozenset({S.IDLE, S.WAKE_WORD_LISTENING, S.LISTENING})
# States in which the microphone stream is open (the UI shows its "mic active" indicator).
MIC_OPEN = frozenset({S.WAKE_WORD_LISTENING, S.LISTENING, S.RECORDING})

_BACK_TO_REST = {S.IDLE, S.LISTENING, S.WAKE_WORD_LISTENING}

TRANSITIONS: dict[VoiceState, frozenset[VoiceState]] = {
    S.DISABLED: frozenset({S.IDLE}),
    # IDLE -> TRANSCRIBING: retry of a kept recording. IDLE -> THINKING: confirming a transcript.
    # IDLE -> SPEAKING: reading a typed reply aloud, or a voice test.
    S.IDLE: frozenset(
        {
            S.LISTENING,
            S.RECORDING,
            S.WAKE_WORD_LISTENING,
            S.TRANSCRIBING,
            S.THINKING,
            S.SPEAKING,
            S.ERROR,
            S.DISABLED,
        }
    ),
    S.WAKE_WORD_LISTENING: frozenset({S.LISTENING, S.RECORDING, S.IDLE, S.ERROR, S.DISABLED}),
    S.LISTENING: frozenset({S.RECORDING, S.IDLE, S.WAKE_WORD_LISTENING, S.ERROR, S.DISABLED}),
    S.RECORDING: frozenset({S.TRANSCRIBING, S.ERROR, S.DISABLED} | _BACK_TO_REST),
    S.TRANSCRIBING: frozenset({S.THINKING, S.ERROR, S.DISABLED} | _BACK_TO_REST),
    S.THINKING: frozenset({S.SPEAKING, S.INTERRUPTED, S.ERROR, S.DISABLED} | _BACK_TO_REST),
    S.SPEAKING: frozenset({S.INTERRUPTED, S.ERROR, S.DISABLED} | _BACK_TO_REST),
    S.INTERRUPTED: frozenset({S.ERROR, S.DISABLED} | _BACK_TO_REST),
    S.ERROR: frozenset({S.IDLE, S.DISABLED}),
}


@dataclass(frozen=True)
class StateChange:
    previous: VoiceState
    state: VoiceState
    detail: str | None
    at: float


Listener = Callable[[StateChange], None]


class VoiceStateMachine:
    """Holds the current state and applies only transitions listed in TRANSITIONS.

    `go()` raises InvalidTransition for anything else, so a logic error surfaces immediately
    instead of leaving the UI in a state the backend never entered. Re-entering the current
    state is a no-op (it is not a transition).
    """

    def __init__(
        self, initial: VoiceState = VoiceState.DISABLED, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._state = initial
        self._detail: str | None = None
        self._clock = clock
        self._since = clock()
        self._listeners: list[Listener] = []

    @property
    def state(self) -> VoiceState:
        return self._state

    @property
    def detail(self) -> str | None:
        return self._detail

    @property
    def since(self) -> float:
        return self._since

    @property
    def mic_open(self) -> bool:
        return self._state in MIC_OPEN

    def subscribe(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def can_go(self, target: VoiceState) -> bool:
        return target == self._state or target in TRANSITIONS[self._state]

    def go(self, target: VoiceState, detail: str | None = None) -> bool:
        """Move to `target`. Returns False when already there (and the detail is unchanged)."""
        if target == self._state:
            if detail == self._detail:
                return False
            self._detail = detail
            self._notify(self._state)
            return True
        if target not in TRANSITIONS[self._state]:
            raise InvalidTransition(self._state.value, target.value)
        previous = self._state
        self._state = target
        self._detail = detail
        self._since = self._clock()
        log.debug("Voice state %s -> %s", previous.value, target.value)
        self._notify(previous)
        return True

    def force(self, target: VoiceState, detail: str | None = None) -> None:
        """Shutdown/disable path: DISABLED and ERROR are reachable from everywhere but DISABLED."""
        if self._state == target:
            return
        if target in (S.DISABLED, S.ERROR) and self._state != S.DISABLED:
            previous = self._state
            self._state, self._detail, self._since = target, detail, self._clock()
            self._notify(previous)
            return
        self.go(target, detail)

    def _notify(self, previous: VoiceState) -> None:
        change = StateChange(previous, self._state, self._detail, self._since)
        for listener in tuple(self._listeners):
            try:
                listener(change)
            except Exception:
                log.exception("Voice state listener failed")
