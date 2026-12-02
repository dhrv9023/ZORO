"""Turn stored history into provider messages within a token budget."""

from __future__ import annotations

from collections.abc import Sequence

from zoro.intelligence.types import ChatMessage, estimate_tokens
from zoro.memory.conversations import StoredMessage

LOCAL_HISTORY_TOKENS = 4_000  # qwen2.5:3b runs with an 8K context window
CLOUD_HISTORY_TOKENS = 24_000


def history_budget(location: str) -> int:
    return LOCAL_HISTORY_TOKENS if location == "local" else CLOUD_HISTORY_TOKENS


def build_messages(history: Sequence[StoredMessage], budget_tokens: int) -> list[ChatMessage]:
    """Newest turns that fit in `budget_tokens`, oldest first, always starting with a user turn.

    The newest message (the user's current input) is always included, truncated if necessary.
    """
    picked: list[ChatMessage] = []
    used = 0
    for stored in reversed(history):
        text = stored.content
        if stored.status == "cancelled" and stored.role == "assistant":
            text += " [reply interrupted]"
        cost = estimate_tokens(text) + 4
        if picked and used + cost > budget_tokens:
            break
        if not picked and cost > budget_tokens:
            text = text[: budget_tokens * 4]
            cost = budget_tokens
        used += cost
        role = "user" if stored.role == "user" else "assistant"
        picked.append(ChatMessage.user(text) if role == "user" else ChatMessage.assistant(text))
    picked.reverse()
    while picked and picked[0].role != "user":
        picked.pop(0)
    return _merge_consecutive(picked)


def _merge_consecutive(messages: list[ChatMessage]) -> list[ChatMessage]:
    """Some providers reject two user (or assistant) turns in a row, e.g. after a failed reply."""
    merged: list[ChatMessage] = []
    for msg in messages:
        if merged and merged[-1].role == msg.role:
            combined = merged[-1].text() + "\n\n" + msg.text()
            merged[-1] = ChatMessage.user(combined) if msg.role == "user" else ChatMessage.assistant(combined)
        else:
            merged.append(msg)
    return merged
