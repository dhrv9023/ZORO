"""The one way a model is called, whichever provider it belongs to.

Callers ask for a route and then stream from it. In between the gateway strips cloud requests to
what may be sent (`cloud.minimal`), reserves their worst-case cost before anything leaves this PC,
applies timeouts, and settles the real cost afterwards. It never retries: each call is at most one
request. It knows nothing about actions; a tool call that comes back is only a proposal.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

from pydantic import BaseModel, ValidationError

from zoro.intelligence.budget import BudgetGuard
from zoro.intelligence.cloud import (
    NoSafeContext,
    continues_cloud_topic,
    earlier_context,
    keep_local,
    minimal,
    needs_reasoning,
)
from zoro.intelligence.errors import (
    AuthError,
    ConnectionLost,
    InvalidRequest,
    MalformedOutput,
    Offline,
    Overloaded,
    ProviderError,
    ProviderTimeout,
    RateLimited,
)
from zoro.intelligence.intent import IntentResult
from zoro.intelligence.model_select import Tier
from zoro.intelligence.registry import ProviderUnavailable, ResolvedModel
from zoro.intelligence.router import RoutePlan, plan_route
from zoro.intelligence.types import ChatRequest, StreamEvent, TextDelta, ToolCall, Usage
from zoro.memory.conversations import StoredMessage
from zoro.memory.settings_store import UserSettings

if TYPE_CHECKING:
    from zoro.services import Services

FIRST_CHUNK_TIMEOUT = {"local": 90.0, "cloud": 30.0}  # local includes loading the model into VRAM
GAP_TIMEOUT = 45.0
TURN_TIMEOUT = {"local": 240.0, "cloud": 90.0}
# Before any output, these mean the provider never accepted (so never billed) the request.
NOT_BILLED_ERRORS = (AuthError, InvalidRequest, Offline, Overloaded, RateLimited)
# Added to the size of a request for whatever the provider wraps around it.
OVERHEAD_TOKENS = 256

M = TypeVar("M", bound=BaseModel)


@dataclass
class Spend:
    """What the calls made for one turn cost, filled in as each one is settled."""

    cost_usd: float = 0.0


def _payload(request: ChatRequest) -> str:
    return (
        request.system
        + request.context
        + json.dumps([m.model_dump() for m in request.messages], ensure_ascii=False)
        + json.dumps([t.model_dump() for t in request.tools], ensure_ascii=False)
        + json.dumps(request.output_schema or "", ensure_ascii=False)
    )


class IntelligenceGateway:
    def __init__(self, services: Services) -> None:
        self._svc = services
        self.budget = BudgetGuard(services.db, services.usage)

    async def route(
        self,
        settings: UserSettings,
        tier: Tier,
        text: str,
        intent: IntentResult,
        *,
        history: Sequence[StoredMessage] = (),
        message_id: int = 0,
    ) -> RoutePlan:
        stay_local = keep_local(text)
        earlier = []
        if stay_local is None:
            try:
                earlier = earlier_context(history, message_id, text)
            except NoSafeContext as exc:
                stay_local = str(exc)
        plan = await plan_route(
            settings,
            tier,
            self._svc.providers,
            stay_local=stay_local,
            hard=needs_reasoning(text, intent)
            or continues_cloud_topic(history, message_id, text, intent),
        )
        plan.earlier = earlier
        return plan

    async def stream(
        self,
        model: ResolvedModel,
        request: ChatRequest,
        settings: UserSettings,
        *,
        spend: Spend | None = None,
        conversation_id: str | None = None,
        deadline: float | None = None,
    ) -> AsyncIterator[StreamEvent]:
        """One request. Raises ProviderError or BudgetBlocked, nothing provider-specific."""
        if model.location == "cloud":
            try:
                request = minimal(request)
            except ValueError as exc:
                raise InvalidRequest(model.provider, f"Kept on this PC: {exc}") from None
        try:
            adapter = await self._svc.providers.get(model.provider)
        except ProviderUnavailable as exc:  # e.g. the key was removed after routing
            raise ProviderError(model.provider, exc.reason) from None

        payload = _payload(request)
        # A token is at least one byte, so the size in bytes is a true upper limit.
        tokens = len(payload.encode()) + OVERHEAD_TOKENS
        paid = model.billing.cost_class != "free"
        reserved = (
            await self.budget.reserve(
                settings, model, tokens, request.max_output_tokens, conversation_id
            )
            if paid
            else None
        )

        # A local model's slip is refused by the action engine, with a reason it can act on.
        offered = {t.name for t in request.tools}
        strict = model.location == "cloud"
        loop = asyncio.get_running_loop()
        end = loop.time() + TURN_TIMEOUT[model.location]
        usage: Usage | None = None
        received = rejected = False
        try:
            async for event in _with_timeouts(
                adapter.stream(request),
                model,
                FIRST_CHUNK_TIMEOUT[model.location],
                min(end, deadline) if deadline is not None else end,
            ):
                received = True
                if isinstance(event, Usage):
                    usage = event
                elif strict and isinstance(event, ToolCall) and event.name not in offered:
                    raise MalformedOutput(model.provider, "It proposed a tool it was not offered")
                yield event
        except ProviderError as exc:
            rejected = (
                not received
                and isinstance(exc, NOT_BILLED_ERRORS)
                and not isinstance(exc, ConnectionLost)
            )
            raise
        finally:
            if paid or usage is not None:
                # Shielded: a cancelled turn must still account for what was sent.
                cost = await asyncio.shield(
                    self.budget.settle(reserved, model, usage, conversation_id, rejected=rejected)
                )
                if spend is not None:
                    spend.cost_usd += cost

    async def structured(
        self,
        model: ResolvedModel,
        request: ChatRequest,
        settings: UserSettings,
        schema: type[M],
        *,
        spend: Spend | None = None,
        conversation_id: str | None = None,
    ) -> tuple[M, Usage | None]:
        """A reply that fits `schema`, or MalformedOutput. Not asked for again if it does not."""
        shaped = request.model_copy(
            update={"output_schema": schema.model_json_schema(), "tools": []}
        )
        text = ""
        usage: Usage | None = None
        async for event in self.stream(
            model, shaped, settings, spend=spend, conversation_id=conversation_id
        ):
            if isinstance(event, TextDelta):
                text += event.text
            elif isinstance(event, Usage):
                usage = event
        try:
            return schema.model_validate_json(text), usage
        except ValidationError:  # its message would quote the reply
            why = "The reply did not have the expected form"
            raise MalformedOutput(model.provider, why) from None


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
                raise ProviderTimeout(
                    model.provider, f"{model.model} took too long to {what}"
                ) from None
            first = False
            yield event
    finally:
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            with contextlib.suppress(Exception):
                await aclose()


