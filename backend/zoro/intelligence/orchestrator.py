"""Runs one chat turn: route -> stream -> tools -> persist, publishing `chat.*` events on the bus.

Guarantees:
- One turn at a time (a second request gets `busy`).
- A fallback to the next candidate happens only before any text was streamed and before any
  tool ran, so the user never sees two half-answers and tools never run twice.
- The budget is checked before every provider request, including each tool round.
- Cancellation keeps whatever text arrived, saved as `cancelled`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from zoro.core.state import AssistantState
from zoro.execution.registry import ToolContext
from zoro.intelligence.budget import BudgetBlocked, BudgetGuard
from zoro.intelligence.catalog import CATALOG
from zoro.intelligence.context import build_messages, history_budget
from zoro.intelligence.errors import (
    AuthError,
    InvalidRequest,
    Offline,
    Overloaded,
    ProviderError,
    ProviderTimeout,
    RateLimited,
)
from zoro.intelligence.language import Lang, resolve_language
from zoro.intelligence.prompts import SYSTEM_PROMPT, build_context
from zoro.intelligence.registry import ProviderUnavailable, ResolvedModel
from zoro.intelligence.router import classify_tier, plan_route
from zoro.intelligence.types import (
    ChatMessage,
    ChatRequest,
    Finished,
    StreamEvent,
    TextDelta,
    TextPart,
    ToolCall,
    ToolCallPart,
    ToolResultPart,
    Usage,
    estimate_tokens,
)
from zoro.memory.conversations import ToolSummary
from zoro.memory.settings_store import UserSettings
from zoro.services import Services

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 4
FIRST_CHUNK_TIMEOUT = {"local": 90.0, "cloud": 30.0}  # local includes loading the model into VRAM
GAP_TIMEOUT = 45.0
TURN_TIMEOUT = 240.0
DELTA_FLUSH_S = 0.05
ERROR_RESET_S = 8.0
# Errors that, before any output, mean the provider never accepted (so never billed) the request.
NOT_BILLED_ERRORS = (AuthError, InvalidRequest, Offline, Overloaded, RateLimited)
MAX_INPUT_CHARS = 8_000
MAX_OUTPUT = {("local", "fast"): 1024, ("local", "deep"): 2048, ("cloud", "fast"): 1024, ("cloud", "deep"): 4096}


class Busy(Exception):
    pass


@dataclass
class _Turn:
    id: str
    conversation_id: str
    language: Lang
    text: str = ""
    seq: int = 0
    pending: str = ""
    last_flush: float = 0.0
    tools: list[ToolSummary] = field(default_factory=list)
    tool_ran: bool = False
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    model: ResolvedModel | None = None


class _AttemptFailed(Exception):
    """Provider failed before producing anything: safe to try the next candidate."""

    def __init__(self, error: ProviderError | BudgetBlocked) -> None:
        self.error = error


class Orchestrator:
    def __init__(self, services: Services) -> None:
        self._svc = services
        self._budget = BudgetGuard(services.db, services.usage)
        self._task: asyncio.Task[None] | None = None
        self._turn_id: str | None = None
        self._reset_task: asyncio.Task[None] | None = None

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self, turn_id: str, text: str, conversation_id: str | None) -> asyncio.Task[None]:
        if self.busy:
            raise Busy("ZORO is still answering the previous message")
        if self._reset_task is not None:
            self._reset_task.cancel()
        self._turn_id = turn_id
        self._task = asyncio.create_task(self._run(turn_id, text, conversation_id), name=f"turn-{turn_id}")
        return self._task

    def cancel(self, turn_id: str | None = None) -> bool:
        if not self.busy or (turn_id is not None and turn_id != self._turn_id):
            return False
        assert self._task is not None
        self._task.cancel()
        return True

    async def aclose(self) -> None:
        for task in (self._task, self._reset_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    # --- events ----------------------------------------------------------------------------

    def _emit(self, kind: str, data: dict[str, Any]) -> None:
        self._svc.bus.publish({"type": kind, "data": data}, droppable=False)

    def _flush(self, turn: _Turn, force: bool = False) -> None:
        loop = asyncio.get_running_loop()
        if turn.pending and (force or loop.time() - turn.last_flush >= DELTA_FLUSH_S):
            turn.seq += 1
            self._emit("chat.delta", {"id": turn.id, "seq": turn.seq, "text": turn.pending})
            turn.pending = ""
            turn.last_flush = loop.time()

    def _set_state(self, state: AssistantState, detail: str | None = None) -> None:
        self._svc.state.set(state, detail)

    # --- turn ------------------------------------------------------------------------------

    async def _run(self, turn_id: str, text: str, conversation_id: str | None) -> None:
        svc = self._svc
        turn: _Turn | None = None
        try:
            text = text.strip()[:MAX_INPUT_CHARS]
            self._set_state(AssistantState.THINKING)
            settings = await svc.db.run(svc.settings.get)
            language = resolve_language(settings.language, text)
            if not conversation_id or not await svc.db.run(svc.conversations.exists, conversation_id):
                conversation_id = await svc.db.run(svc.conversations.create, text)
            turn = _Turn(id=turn_id, conversation_id=conversation_id, language=language)
            await svc.db.run(svc.conversations.add_message, conversation_id, "user", text, language=language)

            tier = classify_tier(text)
            self._emit("chat.start", {"id": turn_id, "conversation_id": conversation_id,
                                      "language": language, "tier": tier})
            plan = await plan_route(settings, tier, svc.providers)
            if not plan.candidates:
                await self._fail(turn, "no_provider", "No AI model is available. " + plan.explain())
                return

            memories = await svc.db.run(svc.memories.search, text, 5)
            if memories:
                await svc.db.run(svc.memories.touch, [m.id for m in memories])
            history = await svc.db.run(svc.conversations.history, conversation_id, 60)

            last_error: ProviderError | BudgetBlocked | None = None
            for index, candidate in enumerate(plan.candidates):
                reason = None
                if index > 0 and last_error is not None:
                    reason = getattr(last_error, "message", None) or getattr(last_error, "reason", "")
                self._emit("chat.route", {
                    "id": turn_id,
                    "provider": candidate.provider,
                    "provider_name": CATALOG[candidate.provider].name,
                    "model": candidate.model,
                    "location": candidate.location,
                    "cost_class": candidate.billing.cost_class,
                    "billing_note": candidate.billing.note,
                    "fallback_reason": reason,
                })
                turn.model = candidate
                location_label = (
                    "this PC (local model)" if candidate.location == "local"
                    else f"{CATALOG[candidate.provider].name} (cloud)"
                )
                context = build_context(datetime.now().astimezone(), language, location_label, memories)
                messages = build_messages(history, history_budget(candidate.location))
                try:
                    await self._attempt(turn, candidate, settings, tier, context, messages)
                except _AttemptFailed as failed:
                    last_error = failed.error
                    if isinstance(failed.error, ProviderError):
                        svc.providers.circuit.record_failure(candidate.provider, failed.error)
                    log.warning("Candidate %s/%s failed before output: %s", candidate.provider,
                                candidate.model, getattr(failed.error, "code", "budget"))
                    continue
                except ProviderErrorAfterOutput as exc:
                    await self._fail(turn, exc.code, exc.message)
                    return
                svc.providers.circuit.record_success(candidate.provider)
                await self._finish(turn, "complete")
                return

            assert last_error is not None
            message = getattr(last_error, "message", None) or getattr(last_error, "reason", "Unknown error")
            code = getattr(last_error, "code", "budget")
            await self._fail(turn, str(code), str(message))
        except asyncio.CancelledError:
            if turn is not None:
                self._flush(turn, force=True)
                await asyncio.shield(self._finish(turn, "cancelled"))
            self._set_state(AssistantState.IDLE)
        except Exception:
            log.exception("Turn %s crashed", turn_id)
            if turn is not None:
                await self._fail(turn, "internal", "Something went wrong inside ZORO. Details are in the log.")
            else:
                self._emit("chat.error", {"id": turn_id, "code": "internal", "message": "Internal error"})
                self._error_state("Internal error")

    async def _attempt(
        self,
        turn: _Turn,
        model: ResolvedModel,
        settings: UserSettings,
        tier: str,
        context: str,
        messages: list[ChatMessage],
    ) -> None:
        svc = self._svc
        try:
            adapter = await svc.providers.get(model.provider)
        except ProviderUnavailable as exc:  # e.g. the key was removed after routing
            raise _AttemptFailed(ProviderError(model.provider, exc.reason)) from None
        max_output = MAX_OUTPUT[(model.location, tier)]
        tools = svc.tools.specs()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + TURN_TIMEOUT

        for round_no in range(MAX_TOOL_ROUNDS + 1):
            offer_tools = tools if round_no < MAX_TOOL_ROUNDS else []
            request = ChatRequest(
                model=model.model,
                system=SYSTEM_PROMPT,
                context=context,
                messages=messages,
                tools=offer_tools,
                max_output_tokens=max_output,
                effort="medium" if tier == "deep" else None,
            )
            input_estimate = estimate_tokens(
                SYSTEM_PROMPT + context + json.dumps([m.model_dump() for m in messages])
                + json.dumps([t.model_dump() for t in offer_tools])
            )
            try:
                await self._budget.check(settings, model, input_estimate, max_output)
            except BudgetBlocked as exc:
                if self._started(turn):
                    raise ProviderErrorAfterOutput(exc.reason) from None
                raise _AttemptFailed(exc) from None

            round_text = ""
            calls: list[ToolCall] = []
            finished: Finished | None = None
            usage: Usage | None = None
            received = False
            # What to charge if a paid request ends before the provider reports its usage.
            worst_case = Usage(input_estimate, max_output, estimated=True)
            try:
                async for event in _with_timeouts(
                    adapter.stream(request), model, FIRST_CHUNK_TIMEOUT[model.location], deadline
                ):
                    received = True
                    if isinstance(event, TextDelta):
                        round_text += event.text
                        turn.text += event.text
                        turn.pending += event.text
                        self._flush(turn)
                    elif isinstance(event, ToolCall):
                        calls.append(event)
                    elif isinstance(event, Usage):
                        usage = event
                    elif isinstance(event, Finished):
                        finished = event
            except asyncio.CancelledError:
                if model.billing.cost_class == "paid":  # free turns keep an immediate cancel
                    await asyncio.shield(self._charge(turn, model, usage, worst_case))
                raise
            except ProviderError as exc:
                if usage is not None or received or not isinstance(exc, NOT_BILLED_ERRORS):
                    await self._charge(turn, model, usage, worst_case)
                if not self._started(turn):
                    raise _AttemptFailed(exc) from None
                self._flush(turn, force=True)
                raise ProviderErrorAfterOutput(exc.message, exc.code) from None
            self._flush(turn, force=True)

            await self._charge(turn, model, usage, worst_case)
            if usage is not None:
                turn.input_tokens += usage.input_tokens
                turn.output_tokens += usage.output_tokens

            if finished is not None and finished.stop_reason == "refusal" and not turn.text:
                turn.text = "I can't help with that request."
                self._emit("chat.delta", {"id": turn.id, "seq": turn.seq + 1, "text": turn.text})
                turn.seq += 1
            if not calls or round_no == MAX_TOOL_ROUNDS:
                if not turn.text and not turn.tool_ran:
                    from zoro.intelligence.errors import EmptyResponse

                    raise _AttemptFailed(EmptyResponse(model.provider, "The model returned an empty reply"))
                return

            assistant_parts: list[Any] = [TextPart(text=round_text)] if round_text else []
            assistant_parts += [
                ToolCallPart(id=c.id, name=c.name, arguments=c.arguments, provider_meta=c.provider_meta)
                for c in calls
            ]
            messages = [
                *messages,
                ChatMessage(role="assistant", parts=assistant_parts,
                            provider_meta=finished.provider_meta if finished else {}),
                ChatMessage(role="tool", parts=await self._run_tools(turn, calls)),
            ]
            self._set_state(AssistantState.THINKING)

    async def _charge(
        self, turn: _Turn, model: ResolvedModel, usage: Usage | None, worst_case: Usage
    ) -> None:
        """Record one request's usage. A paid request without reported usage (stopped, timed out,
        connection lost) is charged at its worst case: the provider may well bill for it."""
        if usage is None:
            if model.billing.cost_class != "paid":
                return
            usage = worst_case
        turn.cost_usd += await self._budget.record(model, usage, turn.conversation_id)

    async def _run_tools(self, turn: _Turn, calls: list[ToolCall]) -> list[ToolResultPart]:
        svc = self._svc
        self._set_state(AssistantState.EXECUTING, ", ".join(c.name for c in calls))
        ctx = ToolContext(services=svc, conversation_id=turn.conversation_id)
        results: list[ToolResultPart] = []
        for call in calls:
            turn.tool_ran = True
            self._emit("chat.tool", {"id": turn.id, "call_id": call.id, "name": call.name, "status": "running"})
            if call.error:
                ok, content = False, call.error
            else:
                result = await svc.tools.execute(call.name, call.arguments, ctx)
                ok, content = result.ok, result.content
            turn.tools.append(ToolSummary(name=call.name[:64], ok=ok))
            self._emit("chat.tool", {"id": turn.id, "call_id": call.id, "name": call.name,
                                     "status": "ok" if ok else "error"})
            results.append(ToolResultPart(call_id=call.id, name=call.name, content=content, is_error=not ok))
        return results

    @staticmethod
    def _started(turn: _Turn) -> bool:
        return bool(turn.text) or turn.tool_ran

    async def _save_reply(self, turn: _Turn, status: str) -> int:
        svc = self._svc
        model = turn.model
        return await svc.db.run(
            svc.conversations.add_message,
            turn.conversation_id,
            "assistant",
            turn.text,
            status,  # type: ignore[arg-type]
            provider=model.provider if model else None,
            model=model.model if model else None,
            location=model.location if model else None,
            language=turn.language,
            tools=turn.tools or None,
        )

    async def _finish(self, turn: _Turn, status: str) -> None:
        message_id = await self._save_reply(turn, status) if (turn.text or turn.tools) else None
        self._emit("chat.done", {
            "id": turn.id,
            "conversation_id": turn.conversation_id,
            "status": status,
            "message_id": message_id,
            "usage": {"input_tokens": turn.input_tokens, "output_tokens": turn.output_tokens,
                      "cost_usd": round(turn.cost_usd, 6)},
        })
        self._set_state(AssistantState.IDLE)

    async def _fail(self, turn: _Turn, code: str, message: str) -> None:
        self._flush(turn, force=True)
        status = "partial" if turn.text else "error"
        if turn.text or turn.tools:
            await self._save_reply(turn, status)
        await self._svc.db.run(self._svc.conversations.add_message, turn.conversation_id, "notice",
                               message[:500], "error")
        self._emit("chat.error", {"id": turn.id, "conversation_id": turn.conversation_id,
                                  "code": code, "message": message, "partial": bool(turn.text)})
        self._error_state(message)

    def _error_state(self, message: str) -> None:
        self._set_state(AssistantState.ERROR, message[:200])

        async def reset() -> None:
            await asyncio.sleep(ERROR_RESET_S)
            if self._svc.state.current.state == AssistantState.ERROR:
                self._set_state(AssistantState.IDLE)

        self._reset_task = asyncio.create_task(reset(), name="error-reset")


class ProviderErrorAfterOutput(ProviderError):
    """A failure after text or tools were produced: not retried, the partial reply is kept."""

    def __init__(self, message: str, code: str = "budget") -> None:
        super().__init__("orchestrator", message)
        self.code = code


async def _with_timeouts(
    stream: AsyncIterator[StreamEvent], model: ResolvedModel, first_timeout: float, deadline: float
) -> AsyncIterator[StreamEvent]:
    loop = asyncio.get_running_loop()
    iterator = stream.__aiter__()
    first = True
    try:
        while True:
            remaining = deadline - loop.time()
            timeout = min(first_timeout if first else GAP_TIMEOUT, remaining)
            if timeout <= 0:
                raise ProviderTimeout(model.provider, "The reply took too long")
            try:
                event = await asyncio.wait_for(iterator.__anext__(), timeout)
            except StopAsyncIteration:
                return
            except TimeoutError:
                what = "start replying" if first else "continue"
                raise ProviderTimeout(model.provider, f"{model.model} took too long to {what}") from None
            first = False
            yield event
    finally:
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            with contextlib.suppress(Exception):
                await aclose()
