"""What the user is told about an action, built only from its stored record."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from zoro.actions.model import Action, ActionState
from zoro.execution.registry import VerificationStatus

S = ActionState


def receipt(action: Action) -> str:
    what = action.description.rstrip(".")
    why = f" {action.error_message}" if action.error_message else ""
    detail = f"{action.verification_detail} " if action.verification_detail else ""
    if action.error_code in ("verification_failed", "inconclusive") and detail:
        why = f" {action.verification_detail}"  # what the check saw says more than the general line
    match action.state:
        case S.COMPLETED:
            if action.verification == VerificationStatus.VERIFIED:
                return f"Done: {what}. {detail}I checked that it worked."
            return f"Done: {what}. There is no separate check for this."
        case S.PARTIALLY_COMPLETED:
            return f"Only partly done: {what}. {action.verification_detail}".rstrip()
        case S.FAILED:
            if action.tool is None:  # it never got as far as a definite operation
                return f"I haven't done that.{why} Nothing was changed."
            return f"Not done: {what}.{why}"
        case S.CANCELLED:
            return f"Cancelled before it started: {what}.{why} Nothing was changed."
        case S.UNKNOWN:
            return (
                f"I can't confirm whether this happened: {what}.{why} "
                "Please check before asking again. I won't repeat it on my own."
            )
        case S.AWAITING_APPROVAL:
            return f"This needs your approval first: {what}. Nothing has been done yet."
        case S.RUNNING | S.VERIFYING:
            stopping = " You asked me to stop it, but I can't confirm that it stopped."
            return f"Still in progress: {what}.{stopping if action.cancel_requested_at else ''}"
        case _:
            return f"Not started yet: {what}."


def status_report(actions: Sequence[Action]) -> str:
    """Answers "did you do it?" from the record."""
    if not actions:
        return "I have no record of carrying out anything in this conversation."
    lines = [f"At {_clock(a)}: {receipt(a)}" for a in actions]
    if len(lines) == 1:
        return f"From my records. {lines[0]}"
    return "Most recent first:\n" + "\n".join(f"- {line}" for line in lines)


def _clock(action: Action) -> str:
    """Local time of day the action was last changed."""
    stamp = datetime.fromisoformat(action.updated_at.replace("Z", "+00:00"))
    return stamp.astimezone().strftime("%H:%M")
