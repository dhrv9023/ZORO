"""Decides whether a proposed tool call may run, needs the user's approval, or is refused.

Inputs are the tool's own declaration and the classified intent. Nothing the model writes is
considered, so it cannot argue its way to a different answer.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from zoro.execution.registry import Permission, Tool
from zoro.intelligence.intent import Intent, IntentResult


class Verdict(StrEnum):
    ALLOW = "allow"
    NEEDS_APPROVAL = "needs_approval"
    DENY = "deny"


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    code: str = ""
    reason: str = ""


_DEFAULT_INTENTS: dict[Permission, frozenset[Intent]] = {
    Permission.READ_ONLY: frozenset(
        {Intent.QUESTION, Intent.CONVERSATION, Intent.MEMORY_REQUEST, Intent.ACTION}
    ),
    Permission.REVERSIBLE: frozenset({Intent.ACTION}),
    Permission.SENSITIVE: frozenset({Intent.ACTION}),
}


@dataclass(frozen=True)
class PermissionPolicy:
    # Registering a reversible tool is not enough: it must also be listed here to run unasked.
    reversible: frozenset[str] = frozenset()

    def decide(self, tool: Tool, intent: IntentResult) -> Decision:
        allowed = _DEFAULT_INTENTS[tool.permission] if tool.intents is None else tool.intents
        if intent.intent not in allowed:
            return Decision(
                Verdict.DENY, "not_requested", "The user did not ask for this operation."
            )
        if tool.permission == Permission.READ_ONLY:
            return Decision(Verdict.ALLOW)
        if intent.needs_clarification:
            return Decision(
                Verdict.DENY, "unclear_request", "It is not clear that the user wants this."
            )
        if tool.permission == Permission.SENSITIVE:
            return Decision(Verdict.NEEDS_APPROVAL)
        if tool.name not in self.reversible:
            return Decision(
                Verdict.DENY, "not_allowed", "ZORO's policy does not allow this operation."
            )
        return Decision(Verdict.ALLOW)


DEFAULT_POLICY = PermissionPolicy(
    reversible=frozenset(
        {"remember", "open_app", "focus_app", "minimize_app", "maximize_app", "restore_app"}
    )
)
