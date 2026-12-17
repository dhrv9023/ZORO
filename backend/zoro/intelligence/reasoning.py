"""The form a cloud model's reasoning must take, and what the backend makes of it.

The model returns data, never an action. The backend checks every field, writes the reply from it,
and treats a proposed tool call as a suggestion at most: nothing here can run anything. A command
the user then says goes through the same local path as any other.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

from zoro.desktop.catalog import SPECS
from zoro.desktop.requests import mentioned

# The only tools that can be named, and the words that ask ZORO for each.
COMMANDS = {
    "open_app": "Open",
    "focus_app": "Switch to",
    "minimize_app": "Minimize",
    "maximize_app": "Maximize",
    "restore_app": "Restore",
}
MAX_ANSWER = 8_000
MAX_ITEMS = 12
MAX_ITEM = 500
MAX_OFFERS = 3


class ProposedCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: Literal["open_app", "focus_app", "minimize_app", "maximize_app", "restore_app"]
    app: str


class Reasoning(BaseModel):
    # Every field is required and none is added: a reply either has this shape or is refused.
    # Lengths are checked below, not in the schema, which the provider only partly supports.
    model_config = ConfigDict(extra="forbid")

    intent: Literal["explain", "compare", "plan", "interpret", "operate", "other"]
    task: str
    answer: str
    steps: list[str]
    proposed_calls: list[ProposedCall]
    missing_information: list[str]
    ambiguities: list[str]
    needs_clarification: bool
    clarifying_question: str
    confidence: Literal["low", "medium", "high"]  # shown to the user, never used as permission

    @model_validator(mode="after")
    def complete_and_bounded(self) -> Reasoning:
        lists = (self.steps, self.missing_information, self.ambiguities)
        if len(self.answer) > MAX_ANSWER or len(self.proposed_calls) > MAX_ITEMS:
            raise ValueError("reply too long")
        if any(len(x) > MAX_ITEMS or any(len(i) > MAX_ITEM for i in x) for x in lists):
            raise ValueError("list too long")
        if self.needs_clarification and not self.clarifying_question.strip():
            raise ValueError("clarification without a question")
        if not self.needs_clarification and not self.answer.strip():
            raise ValueError("no answer")
        return self

    def reply(self) -> str:
        """What the user is shown. It is still model text, and is checked like any other."""
        if self.needs_clarification:
            return self.clarifying_question.strip()
        parts = [self.answer.strip()]
        steps = [s.strip() for s in self.steps if s.strip()]
        # Only a plan has steps for the user. In other answers a model tends to list how it went
        # about answering, which is not worth reading.
        if self.intent == "plan" and steps and not any(s[:40] in self.answer for s in steps):
            parts.append("\n".join(f"{n}. {s}" for n, s in enumerate(steps, 1)))
        missing = [m.strip().rstrip(".") for m in self.missing_information if m.strip()]
        if missing:
            parts.append(f"It would help to know: {'; '.join(missing)}.")
        if self.confidence == "low":
            parts.append("(Gemini is not confident about this.)")
        return "\n\n".join(parts)

    def offers(self, request: str) -> list[str]:
        """Commands worth telling the user about: only for applications they named themselves."""
        if self.needs_clarification:
            return []
        named = mentioned(request)
        found: list[str] = []
        for call in self.proposed_calls:
            ids = mentioned(call.app) & named
            if len(ids) != 1:
                continue
            name = next(s.name for s in SPECS if s.id in ids)
            command = f"{COMMANDS[call.tool]} {name}"
            if command not in found:
                found.append(command)
        return found[:MAX_OFFERS]


def offer_line(commands: list[str]) -> str:
    said = " or ".join(f'"{c}"' for c in commands)
    return f"I haven't done anything on your PC. If you want that, say {said}."
