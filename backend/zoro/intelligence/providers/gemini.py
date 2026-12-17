"""Google Gemini through the official `google-genai` SDK (async streaming, manual tool calls)."""

from __future__ import annotations

import base64
import ssl
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from zoro.intelligence.base import Provider, system_text
from zoro.intelligence.errors import (
    AuthError,
    ConnectionLost,
    EmptyResponse,
    InvalidRequest,
    ModelNotFound,
    Offline,
    Overloaded,
    ProviderError,
    ProviderTimeout,
    RateLimited,
    Refused,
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

_TIMEOUT_MS = 60_000
_REFUSAL_REASONS = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "IMAGE_SAFETY"}


def strip_schema(schema: Any) -> Any:
    """Gemini's schema dialect rejects some JSON Schema keywords; drop them recursively."""
    if isinstance(schema, dict):
        return {
            k: strip_schema(v) for k, v in schema.items() if k not in ("additionalProperties", "$schema")
        }
    if isinstance(schema, list):
        return [strip_schema(v) for v in schema]
    return schema


def _enum_name(value: Any) -> str:
    return str(getattr(value, "name", value) or "")


def to_gemini_contents(messages: list[ChatMessage]) -> list[Any]:
    from google.genai import types

    contents: list[types.Content] = []
    # Function responses must echo Gemini's own call id, and only when Gemini supplied one.
    gemini_ids = {
        call.id: call.provider_meta.get("gemini_id")
        for msg in messages
        if msg.role == "assistant"
        for call in msg.tool_calls()
    }
    for msg in messages:
        parts: list[types.Part] = []
        if msg.role == "user":
            parts.append(types.Part(text=msg.text()))
            role = "user"
        elif msg.role == "assistant":
            role = "model"
            if msg.text():
                parts.append(types.Part(text=msg.text()))
            for call in msg.tool_calls():
                signature = call.provider_meta.get("thought_signature")
                parts.append(
                    types.Part(
                        function_call=types.FunctionCall(
                            name=call.name,
                            args=call.arguments,
                            id=call.provider_meta.get("gemini_id"),
                        ),
                        thought_signature=base64.b64decode(signature) if signature else None,
                    )
                )
        else:
            role = "user"
            for result in msg.tool_results():
                payload = {"error": result.content} if result.is_error else {"output": result.content}
                parts.append(
                    types.Part(
                        function_response=types.FunctionResponse(
                            name=result.name, response=payload, id=gemini_ids.get(result.call_id)
                        )
                    )
                )
        if parts:
            contents.append(types.Content(role=role, parts=parts))
    return contents


class GeminiProvider(Provider):
    id = "gemini"
    location = "cloud"

    def __init__(self, api_key: str, client: Any | None = None) -> None:
        if client is None:
            from google import genai
            from google.genai import types

            # Check certificates against the operating system's store, not only Python's bundled
            # list: antivirus HTTPS scanning (e.g. Norton) re-signs connections with a root that
            # only Windows knows. Verification stays on.
            trust = {"verify": ssl.create_default_context()}
            client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(
                    timeout=_TIMEOUT_MS,
                    client_args=trust,
                    async_client_args=trust,
                    retry_options=types.HttpRetryOptions(attempts=1),  # a retry may be billed again
                ),
            )
        self._client = client

    async def list_models(self) -> list[ModelInfo]:
        try:
            pager = await self._client.aio.models.list(config={"page_size": 100})
            models: list[ModelInfo] = []
            async for m in pager:
                actions = getattr(m, "supported_actions", None)
                if actions is not None and "generateContent" not in actions:
                    continue
                name = str(m.name or "")
                models.append(
                    ModelInfo(
                        id=name.removeprefix("models/"),
                        name=getattr(m, "display_name", None),
                        context_window=getattr(m, "input_token_limit", None),
                    )
                )
            return models
        except Exception as exc:
            raise self._map_error(exc) from None

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        from google.genai import types

        tools = None
        if request.tools:
            tools = [
                types.Tool(
                    function_declarations=[
                        types.FunctionDeclaration(
                            name=t.name,
                            description=t.description,
                            parameters_json_schema=strip_schema(t.parameters),
                        )
                        for t in request.tools
                    ]
                )
            ]
        config = types.GenerateContentConfig(
            system_instruction=system_text(request),
            max_output_tokens=request.max_output_tokens,
            tools=tools,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            store=False,  # ask Google not to keep the exchange
            response_mime_type="application/json" if request.output_schema else None,
            response_json_schema=request.output_schema,
            # Thinking is billed as output and shares its limit.
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)
            if request.effort and request.model.startswith("gemini-3")
            else None,
        )
        usage: Usage | None = None
        finish: StopReason = "end"
        calls: list[ToolCall] = []
        produced = False
        try:
            stream = await self._client.aio.models.generate_content_stream(
                model=request.model, contents=to_gemini_contents(request.messages), config=config
            )
            async for chunk in stream:
                feedback = getattr(chunk, "prompt_feedback", None)
                if feedback is not None and getattr(feedback, "block_reason", None):
                    raise Refused(self.id, f"Prompt blocked: {_enum_name(feedback.block_reason)}")
                meta = getattr(chunk, "usage_metadata", None)
                if meta is not None:
                    usage = Usage(
                        input_tokens=int(meta.prompt_token_count or 0),
                        output_tokens=int(meta.candidates_token_count or 0)
                        + int(getattr(meta, "thoughts_token_count", 0) or 0),
                    )
                if not chunk.candidates:
                    continue
                candidate = chunk.candidates[0]
                content = candidate.content
                for part in (content.parts if content and content.parts else []):
                    if getattr(part, "thought", False):
                        continue
                    if part.function_call is not None:
                        fc = part.function_call
                        provider_meta: dict[str, Any] = {}
                        if fc.id:
                            provider_meta["gemini_id"] = fc.id
                        if part.thought_signature:
                            provider_meta["thought_signature"] = base64.b64encode(
                                part.thought_signature
                            ).decode()
                        calls.append(
                            ToolCall(
                                id=fc.id or f"call_{uuid.uuid4().hex[:12]}",
                                name=fc.name or "",
                                arguments=dict(fc.args or {}),
                                provider_meta=provider_meta,
                            )
                        )
                    elif part.text:
                        produced = True
                        yield TextDelta(part.text)
                reason = _enum_name(candidate.finish_reason)
                if reason == "MAX_TOKENS":
                    finish = "max_tokens"
                elif reason in _REFUSAL_REASONS:
                    finish = "refusal"
                elif reason == "MALFORMED_FUNCTION_CALL":
                    raise EmptyResponse(self.id, "Gemini produced a malformed tool call")
        except ProviderError:
            raise
        except Exception as exc:
            raise self._map_error(exc) from None

        for call in calls:
            yield call
        if usage is not None:
            yield usage
        if calls:
            finish = "tool_use"
        elif not produced and finish == "end":
            raise EmptyResponse(self.id, "Gemini returned an empty reply")
        yield Finished(finish)

    def _map_error(self, exc: Exception) -> ProviderError:
        from google.genai import errors

        if isinstance(exc, errors.APIError):
            code = int(getattr(exc, "code", 0) or 0)
            message = str(getattr(exc, "message", "") or exc)
            if code in (401, 403) or (code == 400 and "API key" in message):
                return AuthError(self.id, "The API key was rejected")
            if code == 404:
                # Google's own text names API methods; the user needs the plain fact.
                return ModelNotFound(self.id, "That Gemini model is not available to this key")
            if code == 429:
                return RateLimited(self.id, "Rate limited or quota exhausted")
            if code == 400:
                return InvalidRequest(self.id, message)
            if code >= 500:
                return Overloaded(self.id, f"Gemini error HTTP {code}")
            return ProviderError(self.id, f"HTTP {code}: {message}")
        if isinstance(exc, httpx.TimeoutException | TimeoutError):
            return ProviderTimeout(self.id, "Request timed out")
        if isinstance(exc, httpx.ConnectError):
            return Offline(self.id, "Could not reach Gemini")
        if isinstance(exc, httpx.TransportError | OSError):
            return ConnectionLost(self.id, "The connection to Gemini was lost")
        return ProviderError(self.id, f"Unexpected Gemini error: {type(exc).__name__}")
