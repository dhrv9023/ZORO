"""Per-turn bookkeeping for the voice manager: the transcript waiting for confirmation, and a
`ReplyRun` that follows one AI turn from the shared event bus into speech."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from zoro.voice.models import TurnTiming
from zoro.voice.speech import SpeechPipeline

# Spoken when a turn the user started by voice fails before any reply text. Fixed English phrases:
# the orchestrator's own messages are technical and can be long.
ERROR_SPEECH = {
    "busy": "I'm still answering the previous message.",
    "no_provider": "No AI model is available right now.",
    "offline": "I can't reach the AI model. Is Ollama running?",
    "timeout": "The AI model took too long to answer.",
    "auth": "The AI provider rejected its key.",
    "rate_limited": "The AI provider is rate limiting me. Please try again shortly.",
    "budget": "That would go over the monthly AI budget, so I didn't send it.",
}
DEFAULT_ERROR_SPEECH = "Sorry, something went wrong."


@dataclass
class PendingTranscript:
    """A transcript that was not sent to the AI (low confidence, auto-send off, or the AI was
    busy). It stays in memory until confirmed, replaced or discarded."""

    id: str
    text: str
    language: str | None
    created: float = field(default_factory=time.monotonic)


@dataclass
class ReplyRun:
    """One AI turn being followed for speech. `voice_turn` is True when the turn was started by
    speaking (as opposed to typing, or a settings test)."""

    turn_id: str
    voice_turn: bool
    kind: str = "chat"  # "chat" or "test"
    language: str = "en"
    submitted_at: float = field(default_factory=time.perf_counter)
    first_delta_at: float | None = None
    done_at: float | None = None
    pipeline: SpeechPipeline | None = None
    silent: bool = False  # no voice available: show the text, speak nothing
    aborted: bool = False  # speech was interrupted or the turn was cancelled on purpose
    ended: bool = False  # chat.done / chat.error seen
    finished: asyncio.Future[None] | None = None
    timing: TurnTiming = field(default_factory=TurnTiming)
    capture_ms: int | None = None
    transcribe_ms: int | None = None

    def ai_first_token_ms(self) -> int | None:
        if self.first_delta_at is None:
            return None
        return int((self.first_delta_at - self.submitted_at) * 1000)

    def ai_total_ms(self) -> int | None:
        if self.done_at is None:
            return None
        return int((self.done_at - self.submitted_at) * 1000)
