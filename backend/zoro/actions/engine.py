"""Runs proposed operations under ZORO's control.

A model can only *propose* a call. This engine validates it, applies the permission policy, waits
for approval where one is needed, runs the registered tool, checks the effect independently and
records every step. What is reported afterwards comes from that record.

An operation is never retried. If it is not known whether it took effect, the action is UNKNOWN.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Coroutine
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from zoro.actions.model import (
    IN_PROGRESS,
    NOT_STARTED,
    Action,
    ActionError,
    ActionState,
    ApprovalError,
    InvalidTransition,
)
from zoro.actions.permissions import DEFAULT_POLICY, PermissionPolicy, Verdict
from zoro.actions.store import ActionStore
from zoro.core.events import EventBus
from zoro.execution.registry import (
    InvalidCall,
    Permission,
    Permit,
    Tool,
    ToolArgs,
    ToolContext,
    ToolRefused,
    Verification,
    VerificationStatus,
    operation_key,
)
from zoro.intelligence.intent import IntentResult
from zoro.intelligence.types import ToolSpec
from zoro.memory.database import Database
from zoro.security.secret_filter import secret_reason

log = logging.getLogger(__name__)

S = ActionState
V = VerificationStatus
VERIFY_TIMEOUT_S = 5.0

# The final state follows from the check, never from what the tool or the model said.
_AFTER_CHECK: dict[VerificationStatus, tuple[ActionState, str | None, str]] = {
    V.VERIFIED: (S.COMPLETED, None, ""),
    V.PARTIAL: (S.PARTIALLY_COMPLETED, "partial", ""),
    V.CONTRADICTED: (
        S.FAILED,
        "verification_failed",
        "The tool reported success, but a check showed it did not happen.",
    ),
    V.INCONCLUSIVE: (S.UNKNOWN, "inconclusive", "The check afterwards could not tell."),
    V.UNAVAILABLE: (
        S.UNKNOWN,
        "unverifiable",
        "The tool reported success, but there is no way to check it.",
    ),
}


@dataclass(frozen=True)
class ActionRequest:
    """What the user asked for, in which turn."""

    request_id: str
    conversation_id: str | None
    text: str
    intent: IntentResult


@dataclass(frozen=True)
class Outcome:
    action: Action
    content: str  # for the model; may hold private results, so it is never stored
    repeated: bool = False  # `action` is an earlier one: nothing was run this time
    final: bool = False  # refused, and no other proposal could do what the user asked

    @property
    def refused(self) -> bool:
        """The proposal was not accepted as an operation at all."""
        return self.action.operation_key is None

    @property
    def ok(self) -> bool:
        return self.action.state == S.COMPLETED


@dataclass
class _Run:
    """Lets a running tool be interrupted without interrupting the bookkeeping around it."""

    interrupted: bool = False
    task: asyncio.Task[Any] | None = field(default=None)

    def interrupt(self) -> None:
        self.interrupted = True
        if self.task is not None:
            self.task.cancel()

    async def wait(self, work: Coroutine[Any, Any, Any]) -> Any:
        """The result, or None if interrupted."""
        self.task = asyncio.create_task(work)
        try:
            return await self.task
        except asyncio.CancelledError:
            self.interrupted = True
            return None
        finally:
            self.task = None


class ActionEngine:
    def __init__(
        self,
        db: Database,
        bus: EventBus,
        store: ActionStore,
        policy: PermissionPolicy = DEFAULT_POLICY,
    ) -> None:
        self._db = db
        self._bus = bus
        self.store = store
        self.policy = policy
        self._runs: dict[str, _Run] = {}

    async def _do(self, change: Awaitable[Action]) -> Action:
        """Apply a stored change, then announce it. The UI only ever hears of stored ones."""
        action = await change
        if action.has_side_effects:  # reads are already shown as tool use
            data = {
                "id": action.id,
                "turn_id": action.request_id,
                "call_id": action.call_id,
                "tool": action.tool,
                "description": action.description,
                "state": action.state.value,
                "verification": action.verification.value,
                "permission": action.permission.value if action.permission else None,
                "error_code": action.error_code,
                "cancel_requested": action.cancel_requested_at is not None,
            }
            self._bus.publish({"type": "action.updated", "data": data}, droppable=False)
        return action

    async def _end(
        self, action_id: str, state: ActionState, code: str | None, message: str
    ) -> Action:
        return await self._do(self._db.run(self.store.end, action_id, state, code, message))

    async def _cancel(self, action_id: str, code: str, message: str) -> Action:
        return await self._do(self._db.run(self.store.cancel, action_id, code, message))

    # --- what may be proposed ------------------------------------------------------------------

    def offered(self, ctx: ToolContext, intent: IntentResult) -> list[ToolSpec]:
        """The tools a model may be shown for this request."""
        tools = ctx.services.tools
        return [
            spec
            for spec in tools.specs()
            if (tool := tools.get(spec.name)) is not None
            and self.policy.decide(tool, intent).verdict != Verdict.DENY
            and tool.suits(ctx.user_request)
        ]

    def can_act(self, ctx: ToolContext, intent: IntentResult) -> bool:
        """Is there any tool that could carry out an operation for this request?"""
        tools = ctx.services.tools
        return any(
            (tool := tools.get(spec.name)) is not None and tool.permission != Permission.READ_ONLY
            for spec in self.offered(ctx, intent)
        )

    # --- planning ------------------------------------------------------------------------------

    async def plan(self, request: ActionRequest) -> Action:
        """Record that an operation was asked for, before any tool has been chosen."""
        action, _ = await self._db.run(
            self.store.create,
            request_id=request.request_id,
            conversation_id=request.conversation_id,
            user_request=request.text,
            intent=request.intent,
        )
        return await self._do(self._db.run(self.store.move, action.id, S.PLANNING))

    async def fail(self, action_id: str, code: str, message: str) -> Action:
        return await self._end(action_id, S.FAILED, code, message)

    # --- proposals from the model --------------------------------------------------------------

    async def submit(
        self,
        request: ActionRequest,
        call_id: str,
        name: str,
        arguments: dict[str, Any],
        ctx: ToolContext,
        planned: Action | None = None,
    ) -> Outcome:
        """Take one proposed call through its whole life. `planned` is the action from `plan`."""
        run = _Run()
        work = self._submit(run, request, call_id, name, arguments, ctx, planned)
        return await self._uninterrupted(run, work)

    async def _uninterrupted(self, run: _Run, work: Coroutine[Any, Any, Outcome]) -> Outcome:
        """If the caller is cancelled, stop the tool but still finish recording what happened."""
        task = asyncio.create_task(work)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            run.interrupt()
            with contextlib.suppress(Exception):
                await asyncio.shield(task)
            raise

    async def _submit(
        self,
        run: _Run,
        request: ActionRequest,
        call_id: str,
        name: str,
        arguments: dict[str, Any],
        ctx: ToolContext,
        planned: Action | None,
    ) -> Outcome:
        await self._db.run(self.store.expire_approvals)
        ctx = replace(ctx, user_request=request.text)
        about: dict[str, Any] = {
            "request_id": request.request_id,
            "conversation_id": request.conversation_id,
            "user_request": request.text,
            "intent": request.intent,
            "call_id": call_id,
        }
        try:
            tool, args = ctx.services.tools.validate(name, arguments)
        except InvalidCall as exc:
            return await self._refuse(about, name, None, exc.code, str(exc))
        decision = self.policy.decide(tool, request.intent)
        if decision.verdict == Verdict.DENY:
            return await self._refuse(about, name, tool, decision.code, decision.reason)
        if not tool.suits(request.text):
            why = "The user did not ask for this operation."
            return await self._refuse(about, name, tool, "not_requested", why)
        described: str | None = None
        if tool.prepare is not None:
            try:
                prepared = await tool.prepare(ctx, args)
            except ToolRefused as exc:
                return await self._refuse(about, name, tool, exc.code, str(exc), exc.final)
            args, described = prepared.args, prepared.description
        parameters = args.model_dump(mode="json")
        if not tool.private and secret_reason(json.dumps(parameters, ensure_ascii=False)):
            why = "ZORO does not pass passwords, keys or ID numbers to tools."
            return await self._refuse(about, name, tool, "contains_secret", why)

        operation: dict[str, Any] = {
            "description": described or describe(tool, parameters),
            "tool": tool.name,
            "permission": tool.permission,
            "idempotent": tool.idempotent,
            "parameters": None if tool.private else parameters,
            "operation_key": operation_key(tool.name, args.model_dump()),
        }
        if planned is not None and tool.permission != Permission.READ_ONLY:
            try:
                action, new = await self._db.run(
                    self.store.bind, planned.id, call_id=call_id, **operation
                )
            except ActionError as exc:
                return await self._refuse(about, name, tool, exc.code, str(exc))
            if not new:
                why = "The same operation was already requested."
                await self.fail(planned.id, "duplicate", why)
        else:
            action, new = await self._db.run(self.store.create, **about, **operation)
            if new:
                action = await self._do(self._db.run(self.store.move, action.id, S.PLANNING))
        if not new:
            told = f"This was already requested and was not run again. {_for_model(action)}"
            return Outcome(action, told, repeated=True)

        if decision.verdict == Verdict.NEEDS_APPROVAL:
            return _told(await self._do(self._db.run(self.store.request_approval, action.id)))
        action = await self._do(self._db.run(self.store.move, action.id, S.READY))
        return await self._execute(run, action, tool, args, ctx)

    async def _refuse(
        self,
        about: dict[str, Any],
        name: str,
        tool: Tool | None,
        code: str,
        message: str,
        final: bool = False,
    ) -> Outcome:
        """The proposal was the model's doing, not the user's: it is logged but not announced."""
        action, _ = await self._db.run(
            self.store.create,
            **about,
            tool=name,
            description=describe(tool, {}) if tool else "Unknown operation",
            permission=tool.permission if tool else None,
        )
        action = await self._db.run(self.store.end, action.id, S.FAILED, code, message)
        log.info("Refused a proposed tool call: %s", code)
        return Outcome(action, message, final=final)

    # --- execution and verification ------------------------------------------------------------

    async def _execute(
        self, run: _Run, action: Action, tool: Tool, args: ToolArgs, ctx: ToolContext
    ) -> Outcome:
        if run.interrupted:
            return _told(await self._cancel(action.id, "cancelled", "You stopped it."))
        try:
            action = await self._do(self._db.run(self.store.start, action.id))
        except ApprovalError as exc:
            return _told(await self._cancel(action.id, exc.code, str(exc)))
        if run.interrupted:  # stopped in the instant before the tool was called
            return _told(await self.fail(action.id, "interrupted", "It was stopped before it ran."))

        read = tool.permission == Permission.READ_ONLY
        self._runs[action.id] = run
        try:
            assert action.operation_key is not None
            permit = Permit(action.id, action.operation_key)
            call = ctx.services.tools.execute(tool.name, args.model_dump(), ctx, permit)
            result = await run.wait(call)
            if result is None:
                state, why = S.FAILED if read else S.UNKNOWN, "It was stopped while running."
                return _told(await self._end(action.id, state, "interrupted", why))
            if not result.ok:
                # A failed read changed nothing. Anything else that did not finish is uncertain.
                state = S.UNKNOWN if result.outcome == "unknown" and not read else S.FAILED
                why = "The tool could not do it." if tool.private else result.content
                action = await self._end(action.id, state, f"tool_{result.outcome}", why)
                return Outcome(action, result.content if state == S.FAILED else _for_model(action))
            kept = None if tool.private else result.content
            action = await self._do(self._db.run(self.store.record_result, action.id, kept))
            action = await self._verify(run, action, tool, args, ctx)
            done = action.state == S.COMPLETED
            return Outcome(action, result.content if done else _for_model(action))
        finally:
            self._runs.pop(action.id, None)

    async def _verify(
        self, run: _Run, action: Action, tool: Tool, args: ToolArgs, ctx: ToolContext
    ) -> Action:
        found = Verification(V.UNAVAILABLE)
        if tool.verify is not None:
            found = Verification(V.INCONCLUSIVE)  # a check that fails proves nothing either way
            check = asyncio.wait_for(tool.verify(ctx, args), VERIFY_TIMEOUT_S)
            try:
                seen = await run.wait(check)
                if seen is not None and seen.status != V.PENDING:
                    found = seen
            except Exception:
                log.warning("Checking the effect of %s failed", tool.name, exc_info=True)
        action = await self._do(self._db.run(self.store.record_verification, action.id, found))
        if tool.permission == Permission.READ_ONLY and found.status == V.UNAVAILABLE:
            return await self._end(action.id, S.COMPLETED, None, "")
        return await self._end(action.id, *_AFTER_CHECK[found.status])

    # --- decisions by the user -----------------------------------------------------------------

    async def approve(self, action_id: str, key: str, ctx: ToolContext) -> Action:
        """The user approved exactly the operation identified by `key`. Runs it."""
        action = await self._do(self._db.run(self.store.approve, action_id, key))
        try:
            tool, args = ctx.services.tools.validate(action.tool or "", action.parameters or {})
            same = operation_key(tool.name, args.model_dump()) == key
            if not same or tool.permission != action.permission:
                raise InvalidCall("changed", "The operation is not the one that was approved.")
        except InvalidCall:
            why = "It is no longer exactly the operation that was approved."
            return await self._cancel(action_id, "changed", why)
        run = _Run()
        ctx = replace(ctx, user_request=action.user_request)
        work = self._execute(run, action, tool, args, ctx)
        return (await self._uninterrupted(run, work)).action

    async def deny(self, action_id: str) -> Action:
        return await self._cancel(action_id, "denied", "You did not approve it.")

    async def cancel(
        self, action_id: str
    ) -> tuple[Action, Literal["cancelled", "requested", "finished"]]:
        """Stop an action that has not begun. Otherwise only acknowledge that it was asked for."""
        action = await self._db.run(self.store.get, action_id)
        if action.state in NOT_STARTED:
            try:
                return await self._cancel(action_id, "cancelled", "You cancelled it."), "cancelled"
            except InvalidTransition:  # it began in the meantime
                action = await self._db.run(self.store.get, action_id)
        if action.state in IN_PROGRESS:
            action = await self._do(self._db.run(self.store.note_cancel_request, action_id))
            run = self._runs.get(action_id)
            if run is not None:
                run.interrupt()
            return action, "requested"
        return action, "finished"

    async def cancel_open(self, conversation_id: str) -> list[Action]:
        """Cancel whatever is still open in a conversation ("never mind")."""
        await self._db.run(self.store.expire_approvals)
        recent = await self._db.run(self.store.recent, conversation_id, requested_only=True)
        unfinished = [a for a in recent if a.state in NOT_STARTED | IN_PROGRESS]
        return [(await self.cancel(a.id))[0] for a in unfinished]

    async def reconcile(self, action_id: str, ctx: ToolContext) -> Action:
        """Look again at an action whose outcome is unknown. Never runs the operation again."""
        action = await self._db.run(self.store.get, action_id)
        if action.state != S.UNKNOWN:
            raise ActionError("not_unknown", f"This action is {action.state}, not unknown.")
        tool = ctx.services.tools.get(action.tool or "")
        if tool is None or tool.verify is None or action.parameters is None:
            return action  # nothing can be learnt: it stays unknown
        args = tool.args.model_validate(action.parameters)
        action = await self._do(self._db.run(self.store.reopen, action_id))
        return await self._verify(_Run(), action, tool, args, ctx)


def describe(tool: Tool, parameters: dict[str, Any]) -> str:
    """The exact operation, for the user to recognise or approve."""
    title = tool.title or tool.name.replace("_", " ").capitalize()
    if tool.private or not parameters:
        return title
    return f"{title}: " + ", ".join(f"{k} = {v}" for k, v in parameters.items())


def _for_model(action: Action) -> str:
    match action.state:
        case S.COMPLETED:
            return "It was done."
        case S.AWAITING_APPROVAL:
            return "It is waiting for the user's approval and has not been done."
        case S.UNKNOWN | S.RUNNING | S.VERIFYING:
            return "It is not known whether it took effect. Say so. Do not try it again."
        case S.PARTIALLY_COMPLETED:
            return "It was only partly done."
        case _:
            return "It was not done."


def _told(action: Action) -> Outcome:
    return Outcome(action, _for_model(action))
