"""Actions and their life cycle. All legal state changes are listed in `TRANSITIONS`."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel

from zoro.execution.registry import Permission, VerificationStatus
from zoro.intelligence.intent import Intent


class ActionState(StrEnum):
    CREATED = "created"
    PLANNING = "planning"  # no tool has been accepted yet
    AWAITING_APPROVAL = "awaiting_approval"
    READY = "ready"
    RUNNING = "running"  # from here on, something may have happened
    VERIFYING = "verifying"
    COMPLETED = "completed"
    PARTIALLY_COMPLETED = "partially_completed"
    FAILED = "failed"  # known not to have happened
    CANCELLED = "cancelled"  # stopped before anything ran
    UNKNOWN = "unknown"  # it may or may not have happened


S = ActionState

TRANSITIONS: dict[ActionState, frozenset[ActionState]] = {
    S.CREATED: frozenset({S.PLANNING, S.FAILED, S.CANCELLED}),
    S.PLANNING: frozenset({S.AWAITING_APPROVAL, S.READY, S.FAILED, S.CANCELLED}),
    S.AWAITING_APPROVAL: frozenset({S.READY, S.CANCELLED}),
    S.READY: frozenset({S.RUNNING, S.FAILED, S.CANCELLED}),
    # Never CANCELLED: once a tool has started, stopping it does not prove nothing happened.
    S.RUNNING: frozenset({S.VERIFYING, S.FAILED, S.UNKNOWN}),
    S.VERIFYING: frozenset({S.COMPLETED, S.PARTIALLY_COMPLETED, S.FAILED, S.UNKNOWN}),
    # Reconciliation looks again at the world. It never runs the tool again.
    S.UNKNOWN: frozenset({S.VERIFYING}),
    S.COMPLETED: frozenset(),
    S.PARTIALLY_COMPLETED: frozenset(),
    S.FAILED: frozenset(),
    S.CANCELLED: frozenset(),
}
NOT_STARTED = frozenset({S.CREATED, S.PLANNING, S.AWAITING_APPROVAL, S.READY})
IN_PROGRESS = frozenset({S.RUNNING, S.VERIFYING})
FINISHED = frozenset(s for s, targets in TRANSITIONS.items() if not targets)


class ActionError(Exception):
    """An operation on an action that is not allowed. The message is safe to show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class InvalidTransition(ActionError):
    def __init__(self, current: ActionState, target: ActionState, why: str = "") -> None:
        detail = f": {why}" if why else ""
        super().__init__("invalid_transition", f"{current} -> {target} is not allowed{detail}")


class ApprovalError(ActionError):
    pass


class Action(BaseModel):
    id: str
    request_id: str  # the chat turn that asked for it
    call_id: str | None
    conversation_id: str | None
    user_request: str
    intent: Intent
    intent_confidence: float
    intent_reason: str
    description: str
    tool: str | None
    parameters: dict[str, Any] | None  # validated; None if private, refused or forgotten
    operation_key: str | None
    permission: Permission | None
    idempotent: bool
    state: ActionState
    result: str | None
    verification: VerificationStatus
    verification_detail: str
    error_code: str | None
    error_message: str | None
    cancel_requested_at: str | None
    created_at: str
    updated_at: str

    @property
    def has_side_effects(self) -> bool:
        """True also while no tool is chosen: the user asked for an operation."""
        return self.permission != Permission.READ_ONLY


class ActionEvent(BaseModel):
    id: int
    action_id: str
    kind: Literal["created", "state", "approval", "execution", "verification", "cancel"]
    from_state: ActionState | None
    to_state: ActionState | None
    detail: str
    created_at: str


class Approval(BaseModel):
    id: str
    action_id: str
    operation_key: str
    status: Literal["pending", "approved", "denied", "expired", "used"]
    requested_at: str
    expires_at: str
    decided_at: str | None
    used_at: str | None


def check_transition(action: Action, target: ActionState) -> None:
    """Raises InvalidTransition unless the change is legal for this action."""
    current = action.state
    if target not in TRANSITIONS[current]:
        raise InvalidTransition(current, target)
    if target in (S.AWAITING_APPROVAL, S.READY, S.RUNNING) and (
        action.tool is None or action.operation_key is None or action.permission is None
    ):
        raise InvalidTransition(current, target, "no tool has been accepted")
    if target == S.READY and current == S.PLANNING and action.permission == Permission.SENSITIVE:
        raise InvalidTransition(current, target, "it needs approval")
    if target == S.COMPLETED:
        # A read changes nothing, so its result is the outcome and there may be nothing to check.
        # Everything else is complete only once an independent check has seen the effect.
        read = action.permission == Permission.READ_ONLY
        if action.verification != VerificationStatus.VERIFIED and not (
            read and action.verification == VerificationStatus.UNAVAILABLE
        ):
            raise InvalidTransition(current, target, f"verification is {action.verification}")
    if target == S.PARTIALLY_COMPLETED and action.verification != VerificationStatus.PARTIAL:
        raise InvalidTransition(current, target, f"verification is {action.verification}")
