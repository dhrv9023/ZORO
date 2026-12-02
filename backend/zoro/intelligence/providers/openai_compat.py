"""OpenAI-compatible chat providers: Groq, OpenRouter and a user-configured custom endpoint.

Streaming goes through the official `openai` SDK; model lists use plain httpx GET /models so
provider-specific fields (OpenRouter pricing, Groq context windows) are preserved.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from zoro.intelligence.base import Provider, parse_arguments, system_text
from zoro.intelligence.catalog import ProviderId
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
    Pricing,
    StopReason,
    StreamEvent,
    TextDelta,
    ToolCall,
    Usage,
    estimate_tokens,
)

_REQUEST_TIMEOUT = 120.0


@dataclass(frozen=True)
class Preset:
    id: ProviderId
    base_url: str | None
    max_tokens_param: str = "max_tokens"
    stream_usage: bool = True  # send stream_options.include_usage
    headers: dict[str, str] = field(default_factory=dict)


PRESETS: dict[ProviderId, Preset] = {
    "groq": Preset("groq", "https://api.groq.com/openai/v1", max_tokens_param="max_completion_tokens"),
    "openrouter": Preset("openrouter", "https://openrouter.ai/api/v1", headers={"X-Title": "ZORO"}),
    # Many self-hosted servers reject stream_options; usage is estimated when absent.
    "custom": Preset("custom", None, stream_usage=False),
}

_FINISH: dict[str, StopReason] = {
    "stop": "end",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "length": "max_tokens",
    "content_filter": "refusal",
}


def to_openai_messages(request: ChatRequest) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system_text(request)}]
    for msg in request.messages:
        out.extend(_convert(msg))
    return out


def _convert(msg: ChatMessage) -> list[dict[str, Any]]:
    if msg.role == "user":
        return [{"role": "user", "content": msg.text()}]
    if msg.role == "assistant":
        entry: dict[str, Any] = {"role": "assistant", "content": msg.text() or None}
        calls = msg.tool_calls()
        if calls:
            entry["tool_calls"] = [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                }
                for c in calls
            ]
        return [entry]
    return [
        {"role": "tool", "tool_call_id": r.call_id, "content": r.content} for r in msg.tool_results()
    ]


def _per_mtok(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number < 0:  # OpenRouter uses -1 for routers whose price varies
        return None
    return number * 1_000_000


def parse_models(provider: ProviderId, payload: dict[str, Any]) -> list[ModelInfo]:
    models: list[ModelInfo] = []
    for item in payload.get("data") or []:
        model_id = item.get("id")
        if not isinstance(model_id, str):
            continue
        pricing = None
        raw = item.get("pricing")
        if provider == "openrouter" and isinstance(raw, dict):
            prompt, completion = _per_mtok(raw.get("prompt")), _per_mtok(raw.get("completion"))
            if prompt is not None and completion is not None:
                pricing = Pricing(input_per_mtok=prompt, output_per_mtok=completion)
        if provider == "groq" and item.get("active") is False:
            continue
        models.append(
            ModelInfo(
                id=model_id,
                name=item.get("name"),
                context_window=item.get("context_length") or item.get("context_window"),
                pricing=pricing,
                created=item.get("created"),
            )
        )
    return models


class _ToolAccumulator:
    def __init__(self) -> None:
        self.calls: dict[int, dict[str, str]] = {}

    def add(self, delta: Any) -> None:
        slot = self.calls.setdefault(delta.index or 0, {"id": "", "name": "", "arguments": ""})
        if delta.id:
            slot["id"] = delta.id
        fn = delta.function
        if fn is not None:
            if fn.name:
                slot["name"] += fn.name
            if fn.arguments:
                slot["arguments"] += fn.arguments

    def finish(self) -> list[ToolCall]:
        out = []
        for index in sorted(self.calls):
            slot = self.calls[index]
            args, error = parse_arguments(slot["arguments"])
            out.append(
                ToolCall(id=slot["id"] or f"call_{index}", name=slot["name"], arguments=args, error=error)
            )
        return out


class OpenAICompatProvider(Provider):
    location = "cloud"

    def __init__(
        self,
        preset: Preset,
        api_key: str | None,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        from openai import AsyncOpenAI

        url = base_url or preset.base_url
        if not url:
            raise ValueError("base_url is required")
        self.id = preset.id
        self._preset = preset
        self._base_url = url.rstrip("/")
        self._api_key = api_key
        self._http = httpx.AsyncClient(timeout=httpx.Timeout(15.0), transport=transport)
        self._client = AsyncOpenAI(
            base_url=self._base_url,
            api_key=api_key or "not-needed",
            max_retries=0,  # the router decides about retries and fallbacks
            timeout=_REQUEST_TIMEOUT,
            default_headers=preset.headers or None,
            http_client=httpx.AsyncClient(transport=transport) if transport else None,
        )

    async def aclose(self) -> None:
        await self._client.close()
        await self._http.aclose()

    async def list_models(self) -> list[ModelInfo]:
        headers = dict(self._preset.headers)
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            resp = await self._http.get(f"{self._base_url}/models", headers=headers)
        except httpx.TimeoutException:
            raise ProviderTimeout(self.id, "Model list request timed out") from None
        except httpx.TransportError as exc:
            raise Offline(self.id, f"Could not reach provider: {type(exc).__name__}") from None
        if resp.status_code in (401, 403):
            raise AuthError(self.id, "The API key was rejected")
        if resp.status_code == 429:
            raise RateLimited(self.id, "Rate limited", parse_retry_after(resp.headers.get("retry-after")))
        if resp.status_code != 200:
            raise ProviderError(self.id, f"Model list returned HTTP {resp.status_code}")
        try:
            return parse_models(self.id, resp.json())
        except ValueError:
            raise ProviderError(self.id, "Model list was not valid JSON") from None

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        import openai

        kwargs: dict[str, Any] = {
            "model": request.model,
            "messages": to_openai_messages(request),
            "stream": True,
            self._preset.max_tokens_param: request.max_output_tokens,
        }
        if self._preset.stream_usage:
            kwargs["stream_options"] = {"include_usage": True}
        if request.tools:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in request.tools
            ]
        tools = _ToolAccumulator()
        usage: Usage | None = None
        finish: StopReason | None = None
        text_chars = 0
        try:
            stream = await self._client.chat.completions.create(**kwargs)
            async for chunk in stream:
                usage = _usage_from(chunk) or usage
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                delta = choice.delta
                if delta is not None:
                    if delta.content:
                        text_chars += len(delta.content)
                        yield TextDelta(delta.content)
                    for call in delta.tool_calls or []:
                        tools.add(call)
                if choice.finish_reason:
                    finish = _FINISH.get(choice.finish_reason, "end")
        except openai.APIError as exc:
            raise self._map_error(exc) from None
        except httpx.TimeoutException:  # mid-stream read errors can surface unwrapped
            raise ProviderTimeout(self.id, "Stream timed out") from None
        except httpx.TransportError:
            raise Offline(self.id, "Connection lost during the reply") from None

        calls = tools.finish()
        for call in calls:
            yield call
        if usage is None:
            prompt = json.dumps(kwargs["messages"])
            usage = Usage(
                input_tokens=estimate_tokens(prompt),
                output_tokens=max(1, text_chars // 4) + sum(len(json.dumps(c.arguments)) // 4 for c in calls),
                estimated=True,
            )
        yield usage
        if calls:
            finish = "tool_use"
        yield Finished(finish or "end")

    def _map_error(self, exc: Exception) -> ProviderError:
        import openai

        message = getattr(exc, "message", None) or type(exc).__name__
        if isinstance(exc, openai.APITimeoutError):
            return ProviderTimeout(self.id, "Request timed out")
        if isinstance(exc, openai.APIConnectionError):
            return Offline(self.id, "Could not reach provider")
        if isinstance(exc, openai.AuthenticationError | openai.PermissionDeniedError):
            return AuthError(self.id, "The API key was rejected")
        if isinstance(exc, openai.RateLimitError):
            retry = parse_retry_after(exc.response.headers.get("retry-after"))
            return RateLimited(self.id, "Rate limited", retry)
        if isinstance(exc, openai.NotFoundError):
            return ModelNotFound(self.id, message)
        if isinstance(exc, openai.BadRequestError | openai.UnprocessableEntityError):
            return InvalidRequest(self.id, message)
        if isinstance(exc, openai.APIStatusError):
            if exc.status_code == 402:
                return ProviderError(self.id, "Provider reports insufficient credit (HTTP 402)")
            if exc.status_code >= 500:
                return Overloaded(self.id, f"Provider error HTTP {exc.status_code}")
            return ProviderError(self.id, f"HTTP {exc.status_code}: {message}")
        return ProviderError(self.id, message)


def _usage_from(chunk: Any) -> Usage | None:
    raw = getattr(chunk, "usage", None)
    if raw is None:
        extra = getattr(chunk, "model_extra", None) or {}
        groq = extra.get("x_groq") or {}
        raw = groq.get("usage") if isinstance(groq, dict) else None
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raw = {"prompt_tokens": getattr(raw, "prompt_tokens", 0), "completion_tokens": getattr(raw, "completion_tokens", 0)}
    return Usage(
        input_tokens=int(raw.get("prompt_tokens") or 0),
        output_tokens=int(raw.get("completion_tokens") or 0),
    )
