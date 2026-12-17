"""Provider layer tests. All offline: HTTP is served by httpx.MockTransport, SDK clients are fakes."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Coroutine
from types import SimpleNamespace
from typing import Any, TypeVar

import httpx
import pytest

from tests.conftest import MemoryKeyring
from zoro.config import AppConfig
from zoro.intelligence.base import Provider, parse_arguments
from zoro.intelligence.circuit import FAILURE_THRESHOLD, CircuitBreaker
from zoro.intelligence.errors import (
    AuthError,
    InvalidRequest,
    ModelNotFound,
    Offline,
    Overloaded,
    ProviderError,
    RateLimited,
)
from zoro.intelligence.model_select import choose_model
from zoro.intelligence.pricing import cost_usd, resolve_billing
from zoro.intelligence.providers.fake import FakeProvider, reply
from zoro.intelligence.providers.ollama import OllamaProvider
from zoro.intelligence.registry import ProviderUnavailable
from zoro.intelligence.types import (
    ChatMessage,
    ChatRequest,
    Finished,
    ModelInfo,
    Pricing,
    StreamEvent,
    TextDelta,
    ToolCall,
    ToolCallPart,
    ToolResultPart,
    ToolSpec,
    Usage,
)
from zoro.memory.provider_settings import ProviderPrefs, ProviderPrefsPatch
from zoro.security.redaction import redactor
from zoro.services import Services

T = TypeVar("T")


def run(coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


async def collect(stream: AsyncIterator[StreamEvent]) -> list[StreamEvent]:
    return [event async for event in stream]


def request(**overrides: Any) -> ChatRequest:
    base: dict[str, Any] = {
        "model": "m",
        "system": "You are ZORO.",
        "context": "Time: 10:00",
        "messages": [ChatMessage.user("hello")],
    }
    base.update(overrides)
    return ChatRequest(**base)


TOOL = ToolSpec(
    name="get_datetime",
    description="Current date and time",
    parameters={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
)


# --- helpers -------------------------------------------------------------------------------


def test_parse_arguments() -> None:
    assert parse_arguments('{"a": 1}') == ({"a": 1}, None)
    assert parse_arguments("") == ({}, None)
    assert parse_arguments({"b": 2}) == ({"b": 2}, None)
    assert parse_arguments("{oops")[1] is not None
    assert parse_arguments("[1]")[1] is not None


def test_provider_errors_are_redacted() -> None:
    redactor.register("gsk_supersecretvalue1234567890")
    err = ProviderError("groq", "bad key gsk_supersecretvalue1234567890 rejected")
    assert "supersecret" not in err.message
    assert "supersecret" not in str(err)


# --- pricing -------------------------------------------------------------------------------


def test_billing_classification() -> None:
    prefs = ProviderPrefs()
    assert resolve_billing("ollama", "qwen2.5:3b", None, prefs).cost_class == "free"
    claude = resolve_billing("claude", "claude-haiku-5-5", None, prefs)
    assert claude.cost_class == "paid" and claude.pricing is not None
    assert resolve_billing("claude", "claude-unknown-9", None, prefs).cost_class == "unknown"
    declared = ProviderPrefs(input_price_per_mtok=1, output_price_per_mtok=2)
    assert resolve_billing("claude", "claude-unknown-9", None, declared).cost_class == "paid"

    free = ModelInfo(id="x:free", pricing=Pricing(input_per_mtok=0, output_per_mtok=0))
    paid = ModelInfo(id="y", pricing=Pricing(input_per_mtok=1, output_per_mtok=3))
    assert resolve_billing("openrouter", free.id, free, prefs).cost_class == "free"
    assert resolve_billing("openrouter", paid.id, paid, prefs).cost_class == "paid"
    assert resolve_billing("openrouter", "z", None, prefs).cost_class == "unknown"

    assert resolve_billing("groq", "llama", None, prefs).cost_class == "free"
    # Gemini is counted at list price whatever is declared, and not used at an unknown price.
    assert resolve_billing("gemini", "g", None, prefs).cost_class == "unknown"
    for declared in (None, "free_tier", "free", "paid"):
        told = ProviderPrefs(billing=declared, input_price_per_mtok=0, output_price_per_mtok=0)
        found = resolve_billing("gemini", "gemini-3.5-flash-lite", None, told)
        assert found.cost_class == "paid" and found.pricing is not None
        assert (found.pricing.input_per_mtok, found.pricing.output_per_mtok) == (0.30, 2.50)
    assert resolve_billing("custom", "c", None, prefs).cost_class == "unknown"
    assert resolve_billing("custom", "c", None, ProviderPrefs(billing="free")).cost_class == "free"
    assert resolve_billing("groq", "l", None, ProviderPrefs(billing="paid")).cost_class == "unknown"


def test_cost_math() -> None:
    pricing = Pricing(input_per_mtok=2.0, output_per_mtok=10.0)
    assert cost_usd(pricing, Usage(1_000_000, 0)) == pytest.approx(2.0)
    assert cost_usd(pricing, Usage(0, 100_000)) == pytest.approx(1.0)
    with_cache = Usage(0, 0, cache_read_tokens=1_000_000, cache_write_tokens=1_000_000)
    assert cost_usd(pricing, with_cache) == pytest.approx(0.2 + 2.5)


# --- model selection -----------------------------------------------------------------------


def _models(*ids: str, created: dict[str, int] | None = None) -> list[ModelInfo]:
    return [ModelInfo(id=i, created=(created or {}).get(i)) for i in ids]


def test_model_selection_from_live_lists() -> None:
    prefs = ProviderPrefs()
    gemini = _models(
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-3.1-pro-preview",
        "gemini-embedding-001",
    )
    assert choose_model("gemini", "fast", gemini, prefs, "q") == "gemini-3.5-flash-lite"
    assert choose_model("gemini", "deep", gemini, prefs, "q") == "gemini-3.5-flash-lite"
    assert choose_model("gemini", "deep", gemini[:1], prefs, "q") is None  # never a costlier one

    groq = _models("llama-3.3-70b-versatile", "llama-3.1-8b-instant", "openai/gpt-oss-120b", "whisper-large-v3")
    assert choose_model("groq", "fast", groq, prefs, "q") == "llama-3.1-8b-instant"
    assert choose_model("groq", "deep", groq, prefs, "q") == "openai/gpt-oss-120b"

    claude = _models("claude-haiku-4-5", "claude-haiku-5-5", "claude-opus-5-5", created={
        "claude-haiku-4-5": 1, "claude-haiku-5-5": 2, "claude-opus-5-5": 2
    })
    assert choose_model("claude", "fast", claude, prefs, "q") == "claude-haiku-5-5"
    assert choose_model("claude", "deep", claude, prefs, "q") == "claude-opus-5-5"

    assert choose_model("ollama", "deep", [], prefs, "qwen2.5:3b") == "qwen2.5:3b"
    assert choose_model("groq", "fast", groq, ProviderPrefs(fast_model="mine"), "q") == "mine"


def test_openrouter_defaults_to_free_models_only() -> None:
    free = Pricing(input_per_mtok=0, output_per_mtok=0)
    paid = Pricing(input_per_mtok=1, output_per_mtok=1)
    models = [
        ModelInfo(id="big/model-70b", pricing=paid),
        ModelInfo(id="org/small-8b:free", pricing=free),
        ModelInfo(id="org/large-70b:free", pricing=free),
    ]
    prefs = ProviderPrefs()
    assert choose_model("openrouter", "fast", models, prefs, "q") == "org/small-8b:free"
    assert choose_model("openrouter", "deep", models, prefs, "q") == "org/large-70b:free"
    assert choose_model("openrouter", "deep", models[:1], prefs, "q") is None


# --- circuit breaker -----------------------------------------------------------------------


def test_circuit_breaker() -> None:
    now = [0.0]
    cb = CircuitBreaker(clock=lambda: now[0])
    for _ in range(FAILURE_THRESHOLD - 1):
        cb.record_failure("groq", Overloaded("groq", "x"))
    assert cb.available("groq")[0]
    cb.record_failure("groq", Overloaded("groq", "x"))
    assert not cb.available("groq")[0]
    now[0] += 61
    assert cb.available("groq")[0]

    cb.record_failure("gemini", InvalidRequest("gemini", "bad"))
    assert cb.available("gemini")[0]  # a bad request says nothing about provider health

    cb.record_failure("openrouter", RateLimited("openrouter", "slow", retry_after=5))
    assert not cb.available("openrouter")[0]
    now[0] += 6
    assert cb.available("openrouter")[0]

    cb.record_failure("claude", AuthError("claude", "no"))
    now[0] += 10_000
    assert not cb.available("claude")[0]
    cb.reset("claude")
    assert cb.available("claude")[0]


# --- Ollama --------------------------------------------------------------------------------


def _ndjson(*chunks: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(c).encode() + b"\n" for c in chunks)


def test_ollama_stream_text_and_tools() -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(req.content)
        body = _ndjson(
            {"message": {"role": "assistant", "content": "Hel"}, "done": False},
            {"message": {"role": "assistant", "content": "lo"}, "done": False},
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"name": "get_datetime", "arguments": {}}}],
                },
                "done": False,
            },
            {"done": True, "done_reason": "stop", "prompt_eval_count": 12, "eval_count": 7},
        )
        return httpx.Response(200, content=body)

    provider = OllamaProvider("http://ollama", transport=httpx.MockTransport(handler))
    events = run(collect(provider.stream(request(tools=[TOOL]))))
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Hel", "lo"]
    calls = [e for e in events if isinstance(e, ToolCall)]
    assert calls[0].name == "get_datetime" and calls[0].id
    assert Usage(12, 7) in events
    assert events[-1] == Finished("tool_use")
    body = seen["body"]
    assert body["messages"][0] == {"role": "system", "content": "You are ZORO.\n\nTime: 10:00"}
    assert body["options"]["num_ctx"] == 8192
    assert body["tools"][0]["function"]["name"] == "get_datetime"


def test_ollama_errors() -> None:
    def missing(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "model 'x' not found"})

    provider = OllamaProvider("http://ollama", transport=httpx.MockTransport(missing))
    with pytest.raises(ModelNotFound):
        run(collect(provider.stream(request())))

    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    provider = OllamaProvider("http://ollama", transport=httpx.MockTransport(down))
    with pytest.raises(Offline):
        run(collect(provider.stream(request())))
    assert run(provider.health()).status == "unavailable"


def test_ollama_replays_tool_history() -> None:
    from zoro.intelligence.providers.ollama import to_ollama_messages

    messages = [
        ChatMessage.user("time?"),
        ChatMessage(role="assistant", parts=[ToolCallPart(id="c1", name="get_datetime", arguments={})]),
        ChatMessage(role="tool", parts=[ToolResultPart(call_id="c1", name="get_datetime", content="10:00")]),
    ]
    out = to_ollama_messages(request(messages=messages))
    assert out[2]["tool_calls"][0]["function"]["name"] == "get_datetime"
    assert out[3] == {"role": "tool", "content": "10:00", "tool_name": "get_datetime"}


# --- OpenAI-compatible ---------------------------------------------------------------------


def _sse(*chunks: dict[str, Any]) -> bytes:
    lines = [b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks]
    return b"".join(lines) + b"data: [DONE]\n\n"


def _chunk(delta: dict[str, Any] | None, finish: str | None = None, usage: Any = None) -> dict[str, Any]:
    choices = [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": finish}]
    out: dict[str, Any] = {
        "id": "c",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
        "choices": choices,
    }
    if usage is not None:
        out["usage"] = usage
    return out


def test_openai_compat_stream_accumulates_tool_calls() -> None:
    pytest.importorskip("openai")
    from zoro.intelligence.providers.openai_compat import PRESETS, OpenAICompatProvider

    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["auth"] = req.headers.get("authorization")
        seen["body"] = json.loads(req.content)
        body = _sse(
            _chunk({"role": "assistant", "content": "Let me check"}),
            _chunk({"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                    "function": {"name": "get_date", "arguments": ""}}]}),
            _chunk({"tool_calls": [{"index": 0, "function": {"name": "time", "arguments": '{"tz":'}}]}),
            _chunk({"tool_calls": [{"index": 0, "function": {"arguments": ' "IST"}'}}]}, "tool_calls"),
            _chunk(None, usage={"prompt_tokens": 20, "completion_tokens": 9, "total_tokens": 29}),
        )
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    provider = OpenAICompatProvider(PRESETS["groq"], "gsk_testkey12345", transport=httpx.MockTransport(handler))
    events = run(collect(provider.stream(request(tools=[TOOL]))))
    assert events[0] == TextDelta("Let me check")
    call = next(e for e in events if isinstance(e, ToolCall))
    assert (call.id, call.name, call.arguments) == ("call_1", "get_datetime", {"tz": "IST"})
    assert Usage(20, 9) in events
    assert events[-1] == Finished("tool_use")
    assert seen["auth"] == "Bearer gsk_testkey12345"
    assert seen["body"]["max_completion_tokens"] == 2048
    assert seen["body"]["stream_options"] == {"include_usage": True}


def test_openai_compat_estimates_usage_when_missing() -> None:
    pytest.importorskip("openai")
    from zoro.intelligence.providers.openai_compat import PRESETS, OpenAICompatProvider

    def handler(req: httpx.Request) -> httpx.Response:
        body = _sse(_chunk({"content": "hi there"}, "stop"))
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    provider = OpenAICompatProvider(
        PRESETS["custom"], None, "http://127.0.0.1:8080/v1", transport=httpx.MockTransport(handler)
    )
    events = run(collect(provider.stream(request())))
    usage = next(e for e in events if isinstance(e, Usage))
    assert usage.estimated and usage.input_tokens > 0
    assert events[-1] == Finished("end")


def test_openai_compat_error_mapping() -> None:
    pytest.importorskip("openai")
    from zoro.intelligence.providers.openai_compat import PRESETS, OpenAICompatProvider

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/models"):
            return httpx.Response(401, json={"error": {"message": "invalid key"}})
        return httpx.Response(429, json={"error": {"message": "slow down"}}, headers={"retry-after": "7"})

    provider = OpenAICompatProvider(PRESETS["openrouter"], "sk-or-x123456789", transport=httpx.MockTransport(handler))
    with pytest.raises(RateLimited) as info:
        run(collect(provider.stream(request())))
    assert info.value.retry_after == 7
    assert run(provider.health()).status == "invalid_key"


def test_openrouter_model_pricing_parse() -> None:
    pytest.importorskip("openai")
    from zoro.intelligence.providers.openai_compat import parse_models

    payload = {
        "data": [
            {"id": "a:free", "context_length": 8000, "pricing": {"prompt": "0", "completion": "0"}},
            {"id": "b", "pricing": {"prompt": "0.000002", "completion": "0.00001"}},
            {"id": "openrouter/auto", "pricing": {"prompt": "-1", "completion": "-1"}},
        ]
    }
    models = {m.id: m for m in parse_models("openrouter", payload)}
    assert models["a:free"].pricing == Pricing(input_per_mtok=0, output_per_mtok=0)
    assert models["b"].pricing is not None
    assert models["b"].pricing.input_per_mtok == pytest.approx(2.0)
    assert models["b"].pricing.output_per_mtok == pytest.approx(10.0)
    assert models["openrouter/auto"].pricing is None


# --- Claude ----------------------------------------------------------------------------------


class _Block(SimpleNamespace):
    def model_dump(self, **_: Any) -> dict[str, Any]:
        return dict(vars(self))


class _FakeClaudeStream:
    def __init__(self, texts: list[str], final: Any) -> None:
        self._texts = texts
        self._final = final

    async def __aenter__(self) -> _FakeClaudeStream:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def _events(self) -> AsyncIterator[Any]:
        yield SimpleNamespace(type="thinking", thinking="...")
        for text in self._texts:
            yield SimpleNamespace(type="text", text=text)

    def __aiter__(self) -> AsyncIterator[Any]:
        return self._events()

    async def get_final_message(self) -> Any:
        return self._final


class _FakeClaudeClient:
    def __init__(self, stream: _FakeClaudeStream) -> None:
        self.params: dict[str, Any] = {}
        self._stream = stream
        self.messages = SimpleNamespace(stream=self._open)

    def _open(self, **params: Any) -> _FakeClaudeStream:
        self.params = params
        return self._stream


def test_claude_stream_and_params() -> None:
    from zoro.intelligence.providers.claude import ClaudeProvider

    final = SimpleNamespace(
        content=[
            _Block(type="thinking", thinking="hmm", signature="sig"),
            _Block(type="text", text="Checking."),
            _Block(type="tool_use", id="toolu_1", name="get_datetime", input={}),
        ],
        usage=SimpleNamespace(
            input_tokens=100, output_tokens=20, cache_read_input_tokens=50, cache_creation_input_tokens=None
        ),
        stop_reason="tool_use",
    )
    client = _FakeClaudeClient(_FakeClaudeStream(["Checking."], final))
    provider = ClaudeProvider("unused", client=client)
    events = run(collect(provider.stream(request(model="claude-opus-5-5", tools=[TOOL], effort="high"))))

    assert events[0] == TextDelta("Checking.")
    assert ToolCall(id="toolu_1", name="get_datetime", arguments={}) in events
    assert Usage(100, 20, cache_read_tokens=50, cache_write_tokens=0) in events
    finished = events[-1]
    assert isinstance(finished, Finished) and finished.stop_reason == "tool_use"
    assert finished.provider_meta["anthropic_content"][0]["type"] == "thinking"

    params = client.params
    assert params["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert params["system"][1]["text"] == "Time: 10:00"
    assert params["tools"][0]["strict"] is True
    assert params["output_config"] == {"effort": "high"}
    assert "thinking" not in params and "fallbacks" not in params


def test_claude_message_conversion() -> None:
    from zoro.intelligence.providers.claude import build_params, to_claude_messages

    raw = [{"type": "thinking", "thinking": "x", "signature": "s"}, {"type": "tool_use", "id": "t", "name": "n", "input": {}}]
    messages = [
        ChatMessage.user("hi"),
        ChatMessage(role="assistant", parts=[ToolCallPart(id="t", name="n", arguments={})],
                    provider_meta={"anthropic_content": raw}),
        ChatMessage(role="tool", parts=[ToolResultPart(call_id="t", name="n", content="ok")]),
    ]
    out = to_claude_messages(messages)
    assert out[1]["content"] is raw  # thinking blocks replayed unchanged
    assert out[2]["content"][0]["tool_use_id"] == "t"
    assert "output_config" not in build_params(request(model="claude-haiku-5-5", effort="low"))


# --- Gemini ----------------------------------------------------------------------------------


def test_gemini_schema_and_contents() -> None:
    pytest.importorskip("google.genai")
    from zoro.intelligence.providers.gemini import strip_schema, to_gemini_contents

    assert strip_schema(TOOL.parameters) == {"type": "object", "properties": {}, "required": []}
    signature = "c2lnbmF0dXJl"  # base64("signature")
    messages = [
        ChatMessage.user("time?"),
        ChatMessage(role="assistant", parts=[ToolCallPart(
            id="c1", name="get_datetime", arguments={}, provider_meta={"thought_signature": signature}
        )]),
        ChatMessage(role="tool", parts=[ToolResultPart(call_id="c1", name="get_datetime", content="10:00")]),
    ]
    contents = to_gemini_contents(messages)
    assert [c.role for c in contents] == ["user", "model", "user"]
    assert contents[1].parts[0].thought_signature == b"signature"
    assert contents[2].parts[0].function_response.response == {"output": "10:00"}
    assert contents[2].parts[0].function_response.id is None  # ZORO's own id is never sent


# --- registry --------------------------------------------------------------------------------


def _services(config: AppConfig, keyring: MemoryKeyring, fakes: dict[str, Provider]) -> Services:
    def factory(provider: Any, key: str | None, prefs: ProviderPrefs) -> Provider:
        made.append((provider, key))
        return fakes[provider]

    made: list[tuple[str, str | None]] = []
    svc = Services.create(config, keyring, factory)
    svc.made = made  # type: ignore[attr-defined]
    return svc


def test_registry_requires_key_and_rebuilds_on_change(config: AppConfig, keyring: MemoryKeyring) -> None:
    fake = FakeProvider("groq", models=["llama-3.1-8b-instant"], location="cloud")
    svc = _services(config, keyring, {"groq": fake})

    with pytest.raises(ProviderUnavailable):
        run(svc.providers.get("groq"))

    svc.keys.set("groq", "gsk_first_key_123")
    assert run(svc.providers.get("groq")) is fake
    run(svc.providers.get("groq"))
    assert svc.made == [("groq", "gsk_first_key_123")]  # type: ignore[attr-defined]

    svc.keys.set("groq", "gsk_second_key_456")
    run(svc.providers.get("groq"))
    assert svc.made[-1] == ("groq", "gsk_second_key_456")  # type: ignore[attr-defined]


def test_registry_resolves_model_and_billing(config: AppConfig, keyring: MemoryKeyring) -> None:
    gemini = FakeProvider("gemini", models=["gemini-3.8-flash", "gemini-3.5-flash-lite"], location="cloud")
    ollama = FakeProvider("ollama", scripts=[reply("hi")])
    svc = _services(config, keyring, {"gemini": gemini, "ollama": ollama})
    svc.keys.set("gemini", "AIzaTestKey0000000000000000000000000")

    resolved = run(svc.providers.resolve("gemini", "fast"))
    assert (resolved.model, resolved.billing.cost_class, resolved.location) == (
        "gemini-3.5-flash-lite", "paid", "cloud"
    )
    local = run(svc.providers.resolve("ollama", "fast"))
    assert (local.model, local.location) == ("qwen2.5:3b", "local")

    gemini.list_error = Offline("gemini", "down")
    run(svc.providers.invalidate("gemini"))
    with pytest.raises(ProviderUnavailable):
        run(svc.providers.resolve("gemini", "fast"))
    svc.provider_settings.update("gemini", ProviderPrefsPatch(fast_model="gemini-3.8-flash"))
    assert run(svc.providers.resolve("gemini", "fast")).model == "gemini-3.8-flash"


def test_custom_provider_needs_base_url(config: AppConfig, keyring: MemoryKeyring) -> None:
    svc = _services(config, keyring, {"custom": FakeProvider("custom", location="cloud")})
    with pytest.raises(ProviderUnavailable) as info:
        run(svc.providers.get("custom"))
    assert "address" in info.value.reason
    svc.provider_settings.update("custom", ProviderPrefsPatch(base_url="http://127.0.0.1:1234/v1"))
    assert run(svc.providers.get("custom")).id == "custom"
