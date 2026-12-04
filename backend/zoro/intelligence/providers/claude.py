"""Claude through the official `anthropic` SDK.

Deliberate choices:
- No server-side `fallbacks`: switching models would bypass ZORO's budget and no-silent-paid rules.
- No `thinking` parameter: current models choose it themselves (Opus 5.5 always thinks). Thinking
  blocks are replayed unchanged within a turn via `provider_meta["anthropic_content"]`.
- The stable system prompt (and the tools before it) is marked for prompt caching.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, cast

from anthropic.types import ToolUseBlock

from zoro.intelligence.base import Provider
from zoro.intelligence.errors import (
    AuthError,
    InvalidRequest,
    ModelNotFound,
    Offline,
    Overloaded,
    ProviderError,
    ProviderTimeout,
    RateLimited,
    parse_retry_after,
)
from zoro.intelligence.types import (
    ChatMessage,
    ChatRequest,
    Finished,
    ModelInfo,
    StopReason,
    StreamEvent,
    TextDelta,
    ToolCall,
    Usage,
)

_TIMEOUT_S = 120.0
_STOP: dict[str, StopReason] = {
    "end_turn": "end",
    "stop_sequence": "end",
    "pause_turn": "end",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "model_context_window_exceeded": "max_tokens",
    "refusal": "refusal",
}


def supports_effort(model: str) -> bool:
    return "haiku" not in model


def to_claude_messages(messages: list[ChatMessage]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "user":
            out.append({"role": "user", "content": msg.text()})
        elif msg.role == "assistant":
            raw = msg.provider_meta.get("anthropic_content")
            if raw:
                out.append({"role": "assistant", "content": raw})
                continue
            blocks: list[dict[str, Any]] = []
            if msg.text():
                blocks.append({"type": "text", "text": msg.text()})
            for call in msg.tool_calls():
                blocks.append({"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments})
            if blocks:
                out.append({"role": "assistant", "content": blocks})
        else:
            out.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": r.call_id,
                            "content": r.content,
                            "is_error": r.is_error,
                        }
                        for r in msg.tool_results()
                    ],
                }
            )
    return out


def build_params(request: ChatRequest) -> dict[str, Any]:
    system: list[dict[str, Any]] = [
        {"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}
    ]
    if request.context:
        system.append({"type": "text", "text": request.context})
    params: dict[str, Any] = {
        "model": request.model,
        "max_tokens": request.max_output_tokens,
        "system": system,
        "messages": to_claude_messages(request.messages),
    }
    if request.tools:
        params["tools"] = [
            {"name": t.name, "description": t.description, "input_schema": t.parameters, "strict": True}
            for t in request.tools
        ]
    if request.effort and supports_effort(request.model):
        params["output_config"] = {"effort": request.effort}
    return params


class ClaudeProvider(Provider):
    id = "claude"
    location = "cloud"

    def __init__(self, api_key: str, client: Any | None = None) -> None:
        if client is None:
            import anthropic

            client = anthropic.AsyncAnthropic(api_key=api_key, max_retries=0, timeout=_TIMEOUT_S)
        self._client = client

    async def aclose(self) -> None:
        close = getattr(self._client, "close", None)
        if close is not None:
            await close()

    async def list_models(self) -> list[ModelInfo]:
        try:
            models = []
            async for m in self._client.models.list(limit=100):
                created = getattr(m, "created_at", None)
                models.append(
                    ModelInfo(
                        id=m.id,
                        name=getattr(m, "display_name", None),
                        context_window=getattr(m, "max_input_tokens", None),
                        created=int(created.timestamp()) if created is not None else None,
                    )
                )
            return models
        except Exception as exc:
            raise self._map_error(exc) from None

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        params = build_params(request)
        try:
            async with self._client.messages.stream(**params) as stream:
                async for event in stream:
                    # getattr: the SDK's event union does not narrow on `.type` for type checkers.
                    text = getattr(event, "text", None) if event.type == "text" else None
                    if text:
                        yield TextDelta(str(text))
                final = await stream.get_final_message()
        except ProviderError:
            raise
        except Exception as exc:
            raise self._map_error(exc) from None

        for block in final.content:
            if block.type == "tool_use":
                use = cast(ToolUseBlock, block)
                yield ToolCall(id=use.id, name=use.name, arguments=dict(use.input or {}))
        u = final.usage
        yield Usage(
            input_tokens=int(u.input_tokens or 0),
            output_tokens=int(u.output_tokens or 0),
            cache_read_tokens=int(getattr(u, "cache_read_input_tokens", 0) or 0),
            cache_write_tokens=int(getattr(u, "cache_creation_input_tokens", 0) or 0),
        )
        content = [b.model_dump(mode="json", exclude_none=True) for b in final.content]
        yield Finished(_STOP.get(str(final.stop_reason), "end"), {"anthropic_content": content})

    def _map_error(self, exc: Exception) -> ProviderError:
        import anthropic

        message = str(getattr(exc, "message", "") or type(exc).__name__)
        if isinstance(exc, anthropic.APITimeoutError):
            return ProviderTimeout(self.id, "Request timed out")
        if isinstance(exc, anthropic.APIConnectionError):
            return Offline(self.id, "Could not reach Anthropic")
        if isinstance(exc, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
            return AuthError(self.id, "The API key was rejected")
        if isinstance(exc, anthropic.RateLimitError):
            return RateLimited(self.id, "Rate limited", parse_retry_after(exc.response.headers.get("retry-after")))
        if isinstance(exc, anthropic.NotFoundError):
            return ModelNotFound(self.id, message)
        if isinstance(exc, anthropic.BadRequestError):
            if "credit balance" in message.lower():
                return ProviderError(self.id, "Anthropic account has no API credit")
            return InvalidRequest(self.id, message)
        if isinstance(exc, anthropic.APIStatusError):
            if exc.status_code >= 500:  # includes 529 overloaded
                return Overloaded(self.id, f"Anthropic error HTTP {exc.status_code}")
            return ProviderError(self.id, f"HTTP {exc.status_code}: {message}")
        return ProviderError(self.id, f"Unexpected Claude error: {type(exc).__name__}")
