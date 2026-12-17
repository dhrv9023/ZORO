"""Local models through Ollama's native API (POST /api/chat, NDJSON streaming)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from zoro.intelligence.base import Provider, parse_arguments, system_text
from zoro.intelligence.errors import (
    InvalidRequest,
    ModelNotFound,
    Offline,
    ProviderError,
    ProviderTimeout,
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

NUM_CTX = 8192  # fits qwen2.5:3b plus KV cache in the RTX 2050's 4 GB VRAM
KEEP_ALIVE = "15m"
_TIMEOUT = httpx.Timeout(connect=5.0, read=180.0, write=30.0, pool=10.0)  # first load can be slow


def to_ollama_messages(request: ChatRequest) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system_text(request)}]
    for msg in request.messages:
        out.extend(_convert(msg))
    return out


def _convert(msg: ChatMessage) -> list[dict[str, Any]]:
    if msg.role == "user":
        return [{"role": "user", "content": msg.text()}]
    if msg.role == "assistant":
        entry: dict[str, Any] = {"role": "assistant", "content": msg.text()}
        calls = msg.tool_calls()
        if calls:
            entry["tool_calls"] = [
                {"function": {"name": c.name, "arguments": c.arguments}} for c in calls
            ]
        return [entry]
    return [
        {"role": "tool", "content": r.content, "tool_name": r.name} for r in msg.tool_results()
    ]


class OllamaProvider(Provider):
    id = "ollama"
    location = "local"

    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(base_url=base_url, timeout=_TIMEOUT, transport=transport)
        # A 4 GB GPU can only serve one generation at a time; queue the rest.
        self._gate = asyncio.Semaphore(1)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def list_models(self) -> list[ModelInfo]:
        try:
            resp = await self._client.get("/api/tags", timeout=5.0)
        except httpx.TimeoutException:
            raise ProviderTimeout(self.id, "Ollama did not respond") from None
        except httpx.TransportError:
            raise Offline(self.id, "Ollama is not running") from None
        if resp.status_code != 200:
            raise ProviderError(self.id, f"Ollama returned HTTP {resp.status_code}")
        models = resp.json().get("models", [])
        return [ModelInfo(id=m["name"], name=m.get("model")) for m in models if "name" in m]

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        body: dict[str, Any] = {
            "model": request.model,
            "messages": to_ollama_messages(request),
            "stream": True,
            "keep_alive": KEEP_ALIVE,
            "options": {"num_ctx": NUM_CTX, "num_predict": request.max_output_tokens},
        }
        if request.output_schema:
            body["format"] = request.output_schema
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in request.tools
            ]
        async with self._gate:
            try:
                async with self._client.stream("POST", "/api/chat", json=body) as resp:
                    if resp.status_code != 200:
                        await resp.aread()
                        raise self._http_error(resp)
                    async for event in self._parse(resp.aiter_lines()):
                        yield event
            except httpx.TimeoutException:
                raise ProviderTimeout(self.id, "Ollama timed out") from None
            except httpx.TransportError:
                raise Offline(self.id, "Ollama is not running. Start it with 'ollama serve'.") from None

    def _http_error(self, resp: httpx.Response) -> ProviderError:
        try:
            detail = str(resp.json().get("error", ""))
        except ValueError:
            detail = resp.text[:200]
        if resp.status_code == 404:
            return ModelNotFound(self.id, f"{detail}. Run 'ollama pull <model>' first.")
        if resp.status_code == 400:
            return InvalidRequest(self.id, detail or "Bad request")
        return ProviderError(self.id, f"Ollama HTTP {resp.status_code}: {detail}")

    async def _parse(self, lines: AsyncIterator[str]) -> AsyncIterator[StreamEvent]:
        saw_tool = False
        async for line in lines:
            if not line.strip():
                continue
            try:
                chunk = json.loads(line)
            except ValueError:
                continue
            if "error" in chunk:
                raise ProviderError(self.id, str(chunk["error"]))
            message = chunk.get("message") or {}
            if message.get("content"):
                yield TextDelta(message["content"])
            for call in message.get("tool_calls") or []:
                fn = call.get("function") or {}
                args, error = parse_arguments(fn.get("arguments"))
                saw_tool = True
                yield ToolCall(
                    id=call.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                    name=str(fn.get("name", "")),
                    arguments=args,
                    error=error,
                )
            if chunk.get("done"):
                yield Usage(
                    input_tokens=int(chunk.get("prompt_eval_count") or 0),
                    output_tokens=int(chunk.get("eval_count") or 0),
                )
                reason: StopReason = "end"
                if saw_tool:
                    reason = "tool_use"
                elif chunk.get("done_reason") == "length":
                    reason = "max_tokens"
                yield Finished(reason)
                return
        raise ProviderError(self.id, "Ollama stream ended unexpectedly")
