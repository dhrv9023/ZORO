"""Runs one chat turn: route -> stream -> tools -> persist, publishing `chat.*` events on the bus.

Guarantees:
- One turn at a time (a second request gets `busy`).
- A fallback to the next candidate happens only before any text was streamed and before any
  tool ran, so the user never sees two half-answers and tools never run twice.
- Models are only called through the gateway, which enforces the budget and what may leave this PC.
- A cloud model is asked at most once per turn, and never sees the result of a tool.
- Gemini's answer to a question is structured data (reasoning.py): ZORO writes the reply from it,
  and anything it proposes doing is only offered as a command for the user to say.
- Cancellation keeps whatever text arrived, saved as `cancelled`.
- Every tool call goes through the action engine (zoro/actions). When the user asks for an
  operation, the reply is written from the stored record of what happened; the model's own wording
  is not shown.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from zoro.actions.engine import ActionRequest
from zoro.actions.model import NOT_STARTED, Action, ActionState
from zoro.actions.receipts import receipt, status_report
from zoro.core.state import AssistantState
from zoro.desktop.context import candidates
from zoro.desktop.requests import (
    PREVIOUS,
    REFERENCE,
    DesktopRequest,
    StateQuestion,
    about_applications,
    asks_about_state,
    known_name,
    mentioned,
    parse,
    state_question,
)
from zoro.execution.desktop_tools import DESKTOP_OPERATIONS
from zoro.execution.registry import ToolContext
from zoro.intelligence.budget import BudgetBlocked
from zoro.intelligence.catalog import CATALOG
from zoro.intelligence.context import build_messages, history_budget
from zoro.intelligence.errors import ProviderError
from zoro.intelligence.gateway import TURN_TIMEOUT, IntelligenceGateway, Spend
from zoro.intelligence.intent import Intent, IntentResult, classify, normalise_text
from zoro.intelligence.language import Lang, resolve_language
from zoro.intelligence.prompts import SYSTEM_PROMPT, build_context
from zoro.intelligence.reasoning import Reasoning, offer_line
from zoro.intelligence.registry import ResolvedModel
from zoro.intelligence.router import classify_tier
from zoro.intelligence.truth import (
    CORRECTION,
    RECORD_MODEL,
    RECORD_PROVIDER,
    may_be_a_claim,
    unsupported_claim,
    without_records,
)
from zoro.intelligence.types import (
    ChatMessage,
    ChatRequest,
    Finished,
    TextDelta,
    TextPart,
    ToolCall,
    ToolCallPart,
    ToolResultPart,
    Usage,
)
from zoro.memory.conversations import ToolSummary
from zoro.memory.settings_store import UserSettings
from zoro.security.credential_guard import (
    REFUSAL,
    WITHHELD,
    asks_to_store,
    holds_credential,
    request_is_sensitive,
)
from zoro.security.secret_filter import mask_keys
from zoro.services import Services

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 4
DELTA_FLUSH_S = 0.05
ERROR_RESET_S = 8.0
MAX_INPUT_CHARS = 8_000
MAX_OUTPUT = {("local", "fast"): 1024, ("local", "deep"): 2048, ("cloud", "fast"): 1024, ("cloud", "deep"): 2048}


# Stored instead of a provider's error text when the request held a credential: it may quote it.
_FAILED_QUIETLY = "The reply failed. The details were not stored."


MAX_HELD = 400
_SENTENCE_END = re.compile(r"[.!?…।](?=\s)\s+|\n")
# Read-only tools whose result is the current state of this PC.
_LOOKS = frozenset({"is_app_running", "list_running_apps"})
NOT_UNDERSTOOD = (
    "I didn't understand that as something to do, so I haven't done anything. Tell me like this: "
    '"Open Calculator", "Restore it" or "Is Chrome running?".'
)
# Said by ZORO after a model's words whenever they could be read as a report of an operation.
NOTHING_DONE = "(I haven't done anything on your PC for that message.)"
# Words that make a short remark sound like a request: "Calculator, please.", "once more".
_CUE = re.compile(
    r"\bplease\b|\bagain\b|\bonce more\b|^(?:show|give) me\b|\btoo$|^(?:and|now|also)\b"
)
_REFERS = re.compile(
    r"\b(?:it|that|again|back|once more|window|open|close|restore|minimi[sz]e|maximi[sz]e|"
    r"show|hide|switch)\b"
)
_SMALL_TALK = re.compile(r"^(?:thanks|thank you|i |i'm|i've|that's|it's|great|nice|cool|good)\b")
# "I want Calculator": a wish, not yet a request to do something.
_WISH = re.compile(r"^(?:i (?:want|need)) (?:the )?([a-z .]+?)$")


_NOT_MINE = "I can only check the applications I control, and that isn't one of them."


def _which(named: list[str]) -> str:
    return f"Do you mean {' or '.join(named)}?" if named else "Which application do you mean?"


def _intent(text: str) -> IntentResult:
    """The classifier's answer, sharpened where the words are plainly an application command."""
    found = classify(text)
    desktop = parse(text)
    if desktop is None:
        return found
    if not (desktop.target in (REFERENCE, PREVIOUS) or known_name(desktop.target)):
        return found
    settled = {
        Intent.EXPLANATION, Intent.STATUS_QUERY, Intent.CANCEL_REQUEST,
        Intent.MEMORY_REQUEST, Intent.MULTI_STEP_ACTION,
    }  # fmt: skip
    if found.intent in settled or (found.wants_action and not found.needs_clarification):
        return found
    return IntentResult(intent=Intent.ACTION, confidence=0.9, reason="an application command")


class Busy(Exception):
    pass


@dataclass
class _Turn:
    id: str
    conversation_id: str
    language: Lang
    request: ActionRequest
    text: str = ""
    seq: int = 0
    pending: str = ""
    last_flush: float = 0.0
    tools: list[ToolSummary] = field(default_factory=list)
    tool_ran: bool = False
    spend: Spend = field(default_factory=Spend)
    input_tokens: int = 0
    output_tokens: int = 0
    model: ResolvedModel | None = None
    plan: Action | None = None  # set when the user asked for an operation
    refusal: str = ""  # why the last operation the model proposed was not accepted
    sensitive: bool = False  # the request involves a credential: its reply is not kept
    memory_refused: bool = False
    message_id: int = 0
    desktop: DesktopRequest | None = None  # resolved: the application is named
    held: str = ""  # model text not yet checked
    sentence: str = ""  # the part of the current sentence already shown
    blocked: bool = False  # model text claimed something the backend had not established
    authored: bool = False  # the reply is ZORO's own, not a model's
    about_desktop: bool = False
    strict: bool = False  # the message could be taken for a command
    after_operation: bool = False  # this conversation has operated an application
    state_checked: bool = False


class _AttemptFailed(Exception):
    """Provider failed before producing anything: safe to try the next candidate."""

    def __init__(self, error: ProviderError | BudgetBlocked) -> None:
        self.error = error


class Orchestrator:
    def __init__(self, services: Services) -> None:
        self._svc = services
        self._gateway = IntelligenceGateway(services)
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
            request = ActionRequest(turn_id, conversation_id, text, _intent(text))
            turn = _Turn(
                id=turn_id, conversation_id=conversation_id, language=language, request=request,
                sensitive=holds_credential(text),
            )
            message_id = await svc.db.run(
                svc.conversations.add_message, conversation_id, "user", text, language=language
            )
            turn.message_id = message_id
            turn.about_desktop = about_applications(text) or parse(text) is not None
            turn.after_operation = await self._operated_before(turn.conversation_id)
            turn.strict = await self._could_be_a_command(turn)

            tier = classify_tier(text)
            self._emit("chat.start", {"id": turn_id, "conversation_id": conversation_id,
                                      "language": language, "tier": tier})
            if await self._answer_from_record(turn):
                turn.authored = True
                await self._finish(turn, "complete")
                return
            history = await svc.db.run(svc.conversations.history, conversation_id, 60)
            plan = await self._gateway.route(
                settings, tier, text, request.intent, history=history, message_id=message_id
            )
            if plan.wanted_cloud:
                tier = "deep"
            if not plan.candidates:
                await self._fail(turn, "no_provider", "No AI model is available. " + plan.explain())
                return

            memories = await svc.db.run(svc.memories.search, text, 5)
            if memories:
                await svc.db.run(svc.memories.touch, [m.id for m in memories])
            # The model still reads what was just typed, even when only a placeholder was stored.
            history = [
                m.model_copy(update={"content": mask_keys(text)}) if m.id == message_id else m
                for m in history
            ]

            last_error: ProviderError | BudgetBlocked | None = None
            for index, candidate in enumerate(plan.candidates):
                reason = None
                if index > 0 and last_error is not None:
                    reason = getattr(last_error, "message", None) or getattr(last_error, "reason", "")
                if index == 0 and plan.wanted_cloud and candidate.location == "local":
                    reason = next((s.reason for s in plan.skipped), None)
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
                # What to operate on, or to look at, is in the sentence itself. With earlier turns
                # in view a small model repeats their "Done" instead of calling the tool.
                # A cloud model is never given them at all.
                alone = (
                    turn.plan is not None
                    or asks_about_state(text)
                    or candidate.location == "cloud"
                )
                seen = history[-1:] if alone else without_records(history, message_id)
                if turn.desktop is not None:  # "it" is already replaced by the application
                    spoken = f"{turn.desktop.operation.title()} {turn.desktop.target}."
                    seen = [seen[-1].model_copy(update={"content": spoken})]
                messages = build_messages(seen, history_budget(candidate.location))
                if candidate.location == "cloud" and turn.plan is None:
                    messages = [*plan.earlier, ChatMessage.user(seen[-1].content)]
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
                await self._check_memory_claim(turn)
                if plan.wanted_cloud and candidate.location == "local" and not turn.authored:
                    why = reason or next((s.reason for s in plan.skipped), "it was unavailable")
                    self._say(turn, f"(Gemini was not used: {why}. The local model answered.)")
                await self._finish(turn, "complete")
                return

            assert last_error is not None
            message = getattr(last_error, "message", None) or getattr(last_error, "reason", "Unknown error")
            code = getattr(last_error, "code", "budget")
            await self._fail(turn, str(code), str(message))
        except asyncio.CancelledError:
            if turn is not None:
                self._flush(turn, force=True)
                await asyncio.shield(self._finish_cancelled(turn))
            self._set_state(AssistantState.IDLE)
        except Exception as exc:
            if turn is not None and turn.sensitive:  # its message could quote the request
                log.error("Turn %s crashed: %s", turn_id, type(exc).__name__)
            else:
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
        if model.provider == "gemini" and turn.plan is None:
            await self._reason(turn, model, settings, messages)
            return
        svc = self._svc
        max_output = MAX_OUTPUT[(model.location, tier)]
        tools = svc.actions.offered(
            ToolContext(svc, turn.conversation_id, turn.request.text), turn.request.intent
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + TURN_TIMEOUT[model.location]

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
            round_text = ""
            calls: list[ToolCall] = []
            finished: Finished | None = None
            usage: Usage | None = None
            try:
                async for event in self._gateway.stream(
                    model, request, settings, spend=turn.spend,
                    conversation_id=turn.conversation_id, deadline=deadline,
                ):
                    if isinstance(event, TextDelta):
                        round_text += event.text
                        if turn.plan is None:  # otherwise the record is the reply
                            turn.held += event.text
                            self._release(turn)
                    elif isinstance(event, ToolCall):
                        calls.append(event)
                    elif isinstance(event, Usage):
                        usage = event
                    elif isinstance(event, Finished):
                        finished = event
            except BudgetBlocked as exc:
                if self._started(turn):
                    raise ProviderErrorAfterOutput(exc.reason) from None
                raise _AttemptFailed(exc) from None
            except ProviderError as exc:
                if not self._started(turn):
                    raise _AttemptFailed(exc) from None
                self._release(turn, final=True)
                self._flush(turn, force=True)
                raise ProviderErrorAfterOutput(exc.message, exc.code) from None
            self._release(turn, final=True)
            self._flush(turn, force=True)

            if usage is not None:
                turn.input_tokens += usage.input_tokens
                turn.output_tokens += usage.output_tokens

            if (
                finished is not None
                and finished.stop_reason == "refusal"
                and not turn.text
                and turn.plan is None
            ):
                turn.text = "I can't help with that request."
                self._emit("chat.delta", {"id": turn.id, "seq": turn.seq + 1, "text": turn.text})
                turn.seq += 1
            if not calls or round_no == MAX_TOOL_ROUNDS:
                if turn.plan is not None:
                    why = turn.refusal or (
                        "I could not match it to one of my tools. Please say exactly what to do."
                    )
                    failed = await svc.actions.fail(turn.plan.id, "no_operation", why)
                    self._say(turn, receipt(failed))
                    return
                if turn.blocked:
                    self._correct(turn)
                elif (
                    model.location == "cloud"
                    and turn.text
                    and finished is not None
                    and finished.stop_reason == "max_tokens"
                ):
                    self._say(turn, "(The reply was cut off at its length limit.)")
                elif self._needs_note(turn):
                    self._say(turn, NOTHING_DONE)
                if not turn.text and not turn.tool_ran:
                    from zoro.intelligence.errors import EmptyResponse

                    raise _AttemptFailed(EmptyResponse(model.provider, "The model returned an empty reply"))
                return

            assistant_parts: list[Any] = [TextPart(text=round_text)] if round_text else []
            assistant_parts += [
                ToolCallPart(id=c.id, name=c.name, arguments=c.arguments, provider_meta=c.provider_meta)
                for c in calls
            ]
            results = await self._run_tools(turn, calls)
            if turn.memory_refused:
                self._say(turn, REFUSAL)  # the model is not asked to describe what happened
                return
            if turn.plan is not None and turn.text:
                return  # the operation was dealt with and the record has been reported
            if model.location == "cloud":  # what a tool returned stays on this PC
                if turn.plan is not None:
                    why = turn.refusal or "Nothing suitable was proposed for that."
                    self._say(turn, receipt(await svc.actions.fail(turn.plan.id, "no_operation", why)))
                return
            seen_now = [
                r.content for r in results if r.name in _LOOKS and not r.is_error
            ]
            if turn.plan is None and seen_now:
                # What is running is told as it was observed, not as a model would word it.
                turn.authored = True
                self._say(turn, "\n".join(seen_now))
                return
            messages = [
                *messages,
                ChatMessage(role="assistant", parts=assistant_parts,
                            provider_meta=finished.provider_meta if finished else {}),
                ChatMessage(role="tool", parts=results),
            ]
            self._set_state(AssistantState.THINKING)

    async def _reason(
        self,
        turn: _Turn,
        model: ResolvedModel,
        settings: UserSettings,
        messages: list[ChatMessage],
    ) -> None:
        """One structured answer from Gemini. It can say and suggest, and run nothing."""
        request = ChatRequest(
            model=model.model,
            system="",  # the gateway supplies the only prompt a cloud model is given
            messages=messages,
            max_output_tokens=MAX_OUTPUT[("cloud", "deep")],
            effort="medium",
        )
        try:
            result, usage = await self._gateway.structured(
                model, request, settings, Reasoning,
                spend=turn.spend, conversation_id=turn.conversation_id,
            )  # fmt: skip
        except BudgetBlocked as exc:
            raise _AttemptFailed(exc) from None
        except ProviderError as exc:
            raise _AttemptFailed(exc) from None
        if usage is not None:
            turn.input_tokens += usage.input_tokens
            turn.output_tokens += usage.output_tokens
        turn.held = result.reply()
        self._release(turn, final=True)
        self._flush(turn, force=True)
        if turn.blocked:
            self._correct(turn)
            return
        offers = result.offers(turn.request.text)
        if offers:
            self._say(turn, offer_line(offers))
        elif self._needs_note(turn):
            self._say(turn, NOTHING_DONE)

    async def _run_tools(self, turn: _Turn, calls: list[ToolCall]) -> list[ToolResultPart]:
        svc = self._svc
        self._set_state(AssistantState.EXECUTING, ", ".join(c.name for c in calls))
        ctx = ToolContext(svc, turn.conversation_id, turn.request.text, turn.desktop)
        results: list[ToolResultPart] = []
        for call in calls:
            turn.tool_ran = True
            self._emit("chat.tool", {"id": turn.id, "call_id": call.id, "name": call.name, "status": "running"})
            if call.error:
                ok, content = False, call.error
            else:
                outcome = await svc.actions.submit(
                    turn.request, call.id, call.name, call.arguments, ctx, turn.plan
                )
                ok, content = outcome.ok, outcome.content
                if turn.plan is not None:
                    if outcome.refused:
                        turn.refusal = content
                        if outcome.final and not turn.text:
                            code = outcome.action.error_code or "refused"
                            failed = await svc.actions.fail(turn.plan.id, code, content)
                            self._say(turn, receipt(failed))
                    elif outcome.action.has_side_effects:
                        said = receipt(outcome.action)
                        if outcome.repeated:
                            said = f"That was already asked for, so I didn't run it again. {said}"
                        self._say(turn, said)
            if call.name == "remember" and REFUSAL in content:
                turn.memory_refused = True
            turn.tools.append(ToolSummary(name=call.name[:64], ok=ok))
            self._emit("chat.tool", {"id": turn.id, "call_id": call.id, "name": call.name,
                                     "status": "ok" if ok else "error"})
            results.append(ToolResultPart(call_id=call.id, name=call.name, content=content, is_error=not ok))
        return results

    # --- replies written from the record ---------------------------------------------------------

    def _say(self, turn: _Turn, text: str) -> None:
        if turn.text and not turn.text.endswith("\n"):
            text = "\n" + text
        turn.text += text
        turn.pending += text
        self._flush(turn, force=True)

    async def _answer_from_record(self, turn: _Turn) -> bool:
        """Requests ZORO settles itself. A model is not asked, so it cannot claim anything."""
        svc, request = self._svc, turn.request
        intent = request.intent
        if asks_to_store(request.text) or (
            intent.memory == "save" and request_is_sensitive(request.text)
        ):
            self._say(turn, REFUSAL)
            return True
        question = state_question(request.text)
        if question is not None and await self._answer_state(turn, question):
            return True
        wish = _WISH.match(normalise_text(request.text).strip(" .!?"))
        if wish and known_name(wish.group(1)):
            name = wish.group(1).title()
            self._say(turn, f'Do you want me to open {name}? Say "Open {name}".')
            return True
        if intent.intent == Intent.CANCEL_REQUEST:
            stopped = await svc.actions.cancel_open(turn.conversation_id)
            nothing = "There is nothing waiting or running to cancel."
            self._say(turn, "\n".join(map(receipt, stopped)) or nothing)
            return True
        if intent.intent == Intent.STATUS_QUERY:
            past = await svc.db.run(
                svc.actions.store.recent, turn.conversation_id, requested_only=True, limit=3
            )
            self._say(turn, status_report(past))
            return True
        if intent.memory == "forget":
            self._say(
                turn,
                "I can't remove memories from a chat, so nothing was removed. "
                "You can delete them in Settings, under memory.",
            )
            return True
        if self._sounds_like_a_request(turn):
            self._say(turn, NOT_UNDERSTOOD)
            return True
        if not intent.wants_action:
            return False
        desktop = parse(request.text)
        if desktop is not None and desktop.target in (REFERENCE, PREVIOUS):
            named = await self._referred(turn)
            if len(named) != 1:
                which = _which(named)
                turn.plan = await svc.actions.plan(request)
                failed = await svc.actions.fail(turn.plan.id, "app_ambiguous", which)
                self._say(turn, receipt(failed))
                return True
            desktop = DesktopRequest(desktop.operation, named[0])
            turn.desktop = desktop
        if intent.needs_clarification:
            self._say(
                turn,
                "I'm not sure you want me to do something there, so I haven't done anything. "
                "If you do, please tell me the one thing to do and what to do it to.",
            )
            return True
        turn.plan = await svc.actions.plan(request)
        ctx = ToolContext(svc, turn.conversation_id, request.text)
        if intent.intent == Intent.MULTI_STEP_ACTION:
            why = "I can't do several things from one request yet. Please ask for one at a time."
            failed = await svc.actions.fail(turn.plan.id, "multi_step", why)
        elif not svc.actions.can_act(ctx, intent):
            why = "I don't have a tool for that yet."
            failed = await svc.actions.fail(turn.plan.id, "no_tool", why)
        else:
            return False  # a model may now propose the operation
        self._say(turn, receipt(failed))
        return True

    async def _operated_before(self, conversation_id: str) -> bool:
        done = await self._svc.db.run(self._svc.actions.store.recent, conversation_id, limit=20)
        return any(a.tool in DESKTOP_OPERATIONS for a in done)

    async def _could_be_a_command(self, turn: _Turn) -> bool:
        """A remark about an application, or a short one right after operating one. Not a question
        or a request to explain: those are answered in the model's own words."""
        intent = turn.request.intent.intent
        if intent not in (Intent.CONVERSATION, Intent.ACTION):
            return False
        if turn.about_desktop:
            return True
        return turn.after_operation and len(turn.request.text.split()) <= 8

    def _sounds_like_a_request(self, turn: _Turn) -> bool:
        """Short, about an application, worded like a request, yet not one ZORO understands.

        Left to a model, such a message is where "Done" gets written with nothing done.
        """
        intent = turn.request.intent
        if intent.intent not in (Intent.CONVERSATION, Intent.ACTION) or parse(turn.request.text):
            return False
        if intent.wants_action and not intent.needs_clarification:
            return False
        said = normalise_text(turn.request.text).strip(" .!")
        if "?" in said or len(said.split()) > 6 or _SMALL_TALK.match(said):
            return False
        named = mentioned(said)
        bare = bool(named) and len(said.split()) <= 2
        cued = _CUE.search(said) is not None and (bool(named) or turn.after_operation)
        return bare or cued

    async def _referred(self, turn: _Turn) -> list[str]:
        """The applications "it" could mean, from the action record of this conversation."""
        svc = self._svc
        done = await svc.db.run(svc.actions.store.recent, turn.conversation_id, limit=50)
        history = await svc.db.run(svc.conversations.history, turn.conversation_id, 40)
        return candidates(done, history, turn.message_id)

    async def _answer_state(self, turn: _Turn, question: StateQuestion) -> bool:
        """Whether something is running is looked up now, and told as seen. No model is asked.

        False: the question is not about an application after all.
        """
        svc = self._svc
        names: list[str | None] = []
        for target in question.targets:
            if target in (REFERENCE, PREVIOUS):
                named = await self._referred(turn)
                if not named and not question.about_running:
                    return False  # "is it open?" with no application in sight
                if len(named) != 1:
                    self._say(turn, f"I haven't checked yet. {_which(named)}")
                    return True
                names.append(named[0])
            elif known_name(target):
                names.append(target)
            elif question.about_running:
                names.append(None)
            else:
                return False  # "is the shop open?"
        if svc.desktop is None:
            self._say(turn, "I can't check applications on this computer.")
            return True
        if not question.targets:
            await self._look(turn, "list_running_apps", {}, "Which apps are running?")
        for name in names:
            if name is None:
                self._say(turn, _NOT_MINE)
                continue
            try:
                app = await asyncio.to_thread(svc.desktop.catalog.resolve, name)
            except LookupError as exc:
                self._say(turn, str(exc))
                continue
            await self._look(turn, "is_app_running", {"app": app.name}, f"Is {app.name} running?")
        return True

    async def _look(self, turn: _Turn, tool: str, args: dict[str, Any], asked: str) -> None:
        """One recorded, read-only look at Windows, reported in the backend's own words."""
        svc = self._svc
        call_id = f"look-{len(turn.tools) + 1}"
        looked = ActionRequest(
            turn.id, turn.conversation_id, asked,
            IntentResult(intent=Intent.QUESTION, confidence=1.0, reason="asks what is running"),
        )
        self._set_state(AssistantState.EXECUTING, tool)
        started = {"id": turn.id, "call_id": call_id, "name": tool, "status": "running"}
        self._emit("chat.tool", started)
        outcome = await svc.actions.submit(
            looked, call_id, tool, args, ToolContext(svc, turn.conversation_id, asked)
        )
        turn.tools.append(ToolSummary(name=tool, ok=outcome.ok))
        self._emit("chat.tool", {"id": turn.id, "call_id": call_id, "name": tool,
                                 "status": "ok" if outcome.ok else "error"})
        self._say(turn, outcome.content if outcome.ok else "I couldn't check that just now.")

    async def _check_memory_claim(self, turn: _Turn) -> None:
        """Models like to say "I'll remember that" without saving anything."""
        if turn.request.intent.memory != "save":
            return
        done = await self._svc.db.run(self._svc.actions.store.for_request, turn.id)
        if not any(a.tool == "remember" and a.state == ActionState.COMPLETED for a in done):
            self._say(turn, "Note: nothing was saved to memory.")

    async def _finish_cancelled(self, turn: _Turn) -> None:
        svc = self._svc
        if turn.plan is not None:
            current = await svc.db.run(svc.actions.store.get, turn.plan.id)
            if current.state == ActionState.PLANNING:
                await svc.actions.cancel(turn.plan.id)
        self._release(turn, final=True)
        reported = turn.plan is not None and bool(turn.text)
        for action in await svc.db.run(svc.actions.store.for_request, turn.id):
            if not reported and (turn.plan is not None or action.state == ActionState.UNKNOWN):
                self._say(turn, receipt(action))
        await self._finish(turn, "cancelled")

    @staticmethod
    def _started(turn: _Turn) -> bool:
        return bool(turn.text or turn.held) or turn.tool_ran

    async def _save_reply(self, turn: _Turn, status: str) -> int:
        svc = self._svc
        model = turn.model
        own = turn.authored or turn.plan is not None
        return await svc.db.run(
            svc.conversations.add_message,
            turn.conversation_id,
            "assistant",
            # A reply to a credential could repeat it, unless ZORO wrote the reply itself.
            WITHHELD if turn.sensitive and turn.text not in ("", REFUSAL) else turn.text,
            status,  # type: ignore[arg-type]
            provider=RECORD_PROVIDER if own else model.provider if model else None,
            model=RECORD_MODEL if own else model.model if model else None,
            location=None if own or model is None else model.location,
            language=turn.language,
            tools=turn.tools or None,
        )

    def _release(self, turn: _Turn, final: bool = False) -> None:
        """Pass on model text a sentence at a time, once it has been checked."""
        if turn.blocked or not turn.held:
            turn.held = ""
            return
        cut = len(turn.held)
        if not final:
            ends = [m.end() for m in _SENTENCE_END.finditer(turn.held)]
            cut = ends[-1] if ends else self._harmless_so_far(turn)
            if not cut and len(turn.held) > MAX_HELD:
                cut = turn.held.rfind(" ") + 1
        piece = turn.held[:cut]
        if not piece:
            return
        saved = any(t.name == "remember" and t.ok for t in turn.tools)
        whole = turn.sentence + piece  # a claim is judged by the whole sentence
        if unsupported_claim(
            whole, about_desktop=turn.about_desktop, saved=saved, strict=turn.strict
        ):
            log.warning("Withheld model text that claimed something ZORO had not established")
            turn.blocked, turn.held = True, ""
            return
        turn.held = turn.held[cut:]
        ends = [m.end() for m in _SENTENCE_END.finditer(whole)]
        turn.sentence = whole[ends[-1] :] if ends else whole
        turn.text += piece
        turn.pending += piece
        self._flush(turn)

    @staticmethod
    def _harmless_so_far(turn: _Turn) -> int:
        """How much of an unfinished sentence can be shown now, without waiting for its end."""
        if turn.strict or may_be_a_claim(turn.sentence + turn.held):
            return 0
        if turn.held.endswith((" ", ".", "!", "?", "…", ",")):
            return len(turn.held)
        return turn.held.rfind(" ") + 1

    def _needs_note(self, turn: _Turn) -> bool:
        """A model has just talked about an application or "it", after one was operated."""
        if turn.plan is not None or turn.tools or not turn.text or not turn.after_operation:
            return False
        said = normalise_text(turn.request.text)
        if said.startswith(("thanks", "thank you")):
            return False
        return turn.strict and (turn.about_desktop or _REFERS.search(said) is not None)

    def _correct(self, turn: _Turn) -> None:
        if CORRECTION not in turn.text:
            turn.authored = True
            self._say(turn, CORRECTION)

    async def _finish(self, turn: _Turn, status: str) -> None:
        message_id = await self._save_reply(turn, status) if (turn.text or turn.tools) else None
        self._emit("chat.done", {
            "id": turn.id,
            "conversation_id": turn.conversation_id,
            "status": status,
            "message_id": message_id,
            "usage": {"input_tokens": turn.input_tokens, "output_tokens": turn.output_tokens,
                      "cost_usd": round(turn.spend.cost_usd, 6)},
        })
        self._set_state(AssistantState.IDLE)

    async def _fail(self, turn: _Turn, code: str, message: str) -> None:
        self._flush(turn, force=True)
        if turn.plan is not None:
            plan = await self._svc.db.run(self._svc.actions.store.get, turn.plan.id)
            if plan.state in NOT_STARTED and plan.tool is None:
                why = "No AI model could handle the request."
                await self._svc.actions.fail(plan.id, "no_model", why)
        status = "partial" if turn.text else "error"
        if turn.text or turn.tools:
            await self._save_reply(turn, status)
        await self._svc.db.run(self._svc.conversations.add_message, turn.conversation_id, "notice",
                               _FAILED_QUIETLY if turn.sensitive else message[:500], "error")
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
