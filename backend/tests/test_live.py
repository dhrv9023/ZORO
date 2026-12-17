"""Live provider checks. Never run by default: `pytest -m live` (or `verify.ps1 -Live`).

Each test skips itself when its prerequisite is missing (Ollama not running, no key in the
environment). They send one tiny prompt each and use free tiers / free models only. The Claude
test is paid (a fraction of a cent) and additionally requires ZORO_LIVE_PAID=1.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx
import pytest

from zoro.intelligence.base import Provider
from zoro.intelligence.catalog import ProviderId
from zoro.intelligence.model_select import choose_model
from zoro.intelligence.pricing import resolve_billing
from zoro.intelligence.types import (
    ChatMessage,
    ChatRequest,
    Finished,
    TextDelta,
    ToolCall,
    ToolSpec,
    Usage,
)
from zoro.memory.provider_settings import ProviderPrefs

pytestmark = pytest.mark.live

OLLAMA_URL = os.environ.get("ZORO_OLLAMA_URL", "http://127.0.0.1:11434")
LOCAL_MODEL = os.environ.get("ZORO_LIVE_LOCAL_MODEL", "qwen2.5:3b")
# Read keys at import: the autouse conftest fixture strips key variables before each test runs.
CLOCK_TOOL = ToolSpec(
    name="get_datetime",
    description="The current local date and time.",
    parameters={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
)


def _env(*names: str) -> str | None:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return None


async def _exchange(provider: Provider, model: str, text: str, tools: list[ToolSpec] | None = None) -> list[Any]:
    request = ChatRequest(
        model=model,
        system="You are a test harness. Follow instructions exactly.",
        messages=[ChatMessage.user(text)],
        tools=tools or [],
        max_output_tokens=64,
    )
    try:
        return [event async for event in provider.stream(request)]
    finally:
        await provider.aclose()


def _check_reply(events: list[Any]) -> str:
    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert isinstance(events[-1], Finished), events[-1]
    usage = [e for e in events if isinstance(e, Usage)]
    assert usage and usage[0].output_tokens > 0
    return text


async def _pick(provider: Provider, provider_id: ProviderId) -> str:
    models = await provider.list_models()
    assert models, "provider returned an empty model list"
    model = choose_model(provider_id, "fast", models, ProviderPrefs(), LOCAL_MODEL)
    assert model, f"no suitable fast model among {len(models)}"
    info = next((m for m in models if m.id == model), None)
    billing = resolve_billing(provider_id, model, info, ProviderPrefs())
    # Gemini is always counted as paid; this one prompt costs well under a paisa at list price.
    allowed = ("free", "paid") if provider_id == "gemini" else ("free",)
    assert billing.cost_class in allowed, f"{model} is not free ({billing.note}); refusing to call it"
    return model


GROQ_KEY = _env("GROQ_API_KEY", "ZORO_GROQ_API_KEY")
GEMINI_KEY = _env("GEMINI_API_KEY", "GOOGLE_API_KEY")
OPENROUTER_KEY = _env("OPENROUTER_API_KEY", "ZORO_OPENROUTER_API_KEY")
CLAUDE_KEY = _env("ANTHROPIC_API_KEY", "ZORO_ANTHROPIC_API_KEY")


def _ollama_ready() -> bool:
    try:
        tags = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=3).json()
    except (httpx.HTTPError, ValueError):
        return False
    return any(m.get("name") == LOCAL_MODEL for m in tags.get("models", []))


@pytest.mark.skipif(not _ollama_ready(), reason=f"Ollama not running or {LOCAL_MODEL} not pulled")
def test_live_ollama_reply_and_tool_call() -> None:
    from zoro.intelligence.providers.ollama import OllamaProvider

    events = asyncio.run(_exchange(OllamaProvider(OLLAMA_URL), LOCAL_MODEL, "Reply with exactly: OK"))
    assert "ok" in _check_reply(events).lower()

    events = asyncio.run(
        _exchange(OllamaProvider(OLLAMA_URL), LOCAL_MODEL, "What time is it? Use the tool.", [CLOCK_TOOL])
    )
    calls = [e for e in events if isinstance(e, ToolCall)]
    # Small local models do not always call tools; record rather than fail, but a call must be well-formed.
    if calls:
        assert calls[0].name == "get_datetime" and calls[0].error is None
    else:
        pytest.xfail(f"{LOCAL_MODEL} answered without calling the tool (tool reliability needs tuning)")


@pytest.mark.skipif(not GROQ_KEY, reason="no Groq key in environment")
def test_live_groq() -> None:
    from zoro.intelligence.providers.openai_compat import PRESETS, OpenAICompatProvider

    async def go() -> list[Any]:
        provider = OpenAICompatProvider(PRESETS["groq"], GROQ_KEY)
        model = await _pick(provider, "groq")
        return await _exchange(provider, model, "Reply with exactly: OK", [CLOCK_TOOL])

    _check_reply(asyncio.run(go()))


@pytest.mark.skipif(not GEMINI_KEY, reason="no Gemini key in environment")
def test_live_gemini() -> None:
    from zoro.intelligence.providers.gemini import GeminiProvider

    async def go() -> list[Any]:
        provider = GeminiProvider(GEMINI_KEY or "")
        model = await _pick(provider, "gemini")
        return await _exchange(provider, model, "Reply with exactly: OK", [CLOCK_TOOL])

    _check_reply(asyncio.run(go()))


@pytest.mark.skipif(not OPENROUTER_KEY, reason="no OpenRouter key")
def test_live_openrouter_free_model() -> None:
    from zoro.intelligence.providers.openai_compat import PRESETS, OpenAICompatProvider

    async def go() -> list[Any]:
        provider = OpenAICompatProvider(PRESETS["openrouter"], OPENROUTER_KEY)
        model = await _pick(provider, "openrouter")  # asserts the chosen model is free
        return await _exchange(provider, model, "Reply with exactly: OK")

    _check_reply(asyncio.run(go()))


@pytest.mark.skipif(
    not (CLAUDE_KEY and os.environ.get("ZORO_LIVE_PAID") == "1"),
    reason="paid test: needs a Claude key and ZORO_LIVE_PAID=1",
)
def test_live_claude_haiku_paid() -> None:
    from zoro.intelligence.providers.claude import ClaudeProvider

    async def go() -> list[Any]:
        provider = ClaudeProvider(CLAUDE_KEY or "")
        models = await provider.list_models()
        model = choose_model("claude", "fast", models, ProviderPrefs(), LOCAL_MODEL)
        assert model and "haiku" in model, f"expected a Haiku model, got {model}"
        return await _exchange(provider, model, "Reply with exactly: OK", [CLOCK_TOOL])

    _check_reply(asyncio.run(go()))
