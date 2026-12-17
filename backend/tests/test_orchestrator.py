"""Phase 2.5: language, tiering, context window, router rules, budget guard and full turns."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from tests.conftest import MemoryKeyring
from zoro.config import AppConfig
from zoro.intelligence import gateway as gateway_module
from zoro.intelligence import orchestrator as orch_module
from zoro.intelligence.base import Provider
from zoro.intelligence.budget import BudgetBlocked, BudgetGuard
from zoro.intelligence.context import build_messages
from zoro.intelligence.errors import AuthError, Offline, Overloaded
from zoro.intelligence.language import detect_language
from zoro.intelligence.orchestrator import Busy, Orchestrator
from zoro.intelligence.pricing import BillingDecision
from zoro.intelligence.providers.fake import FakeProvider, reply
from zoro.intelligence.registry import ResolvedModel
from zoro.intelligence.router import classify_tier, plan_route
from zoro.intelligence.types import Finished, Pricing, TextDelta, ToolCall, Usage
from zoro.memory.conversations import StoredMessage
from zoro.memory.provider_settings import ProviderPrefsPatch
from zoro.memory.settings_store import SettingsPatch
from zoro.services import Services

# --- pure helpers ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("What's the CPU usage right now?", "en"),
        ("आज मौसम कैसा है?", "hi"),
        ("bhai CPU kitna use ho raha hai", "hinglish"),
        ("kya haal hai", "hinglish"),
        ("mera naam Dhruv hai aur main Delhi se hoon", "hinglish"),
        ("Main road is closed", "en"),
        ("12345", "en"),
    ],
)
def test_detect_language(text: str, expected: str) -> None:
    assert detect_language(text) == expected


def test_classify_tier() -> None:
    assert classify_tier("what time is it") == "fast"
    assert classify_tier("explain how transformers work") == "deep"
    assert classify_tier("isko detail mein samjhao") == "deep"
    assert classify_tier("x" * 500) == "deep"


def _stored(i: int, role: str, content: str, status: str = "complete") -> StoredMessage:
    return StoredMessage(id=i, conversation_id="c", role=role, content=content, status=status,  # type: ignore[arg-type]
                         provider=None, model=None, location=None, language=None, tools=[], created_at="")


def test_build_messages_window() -> None:
    history = [
        _stored(1, "assistant", "orphan reply"),
        _stored(2, "user", "a" * 4000),
        _stored(3, "assistant", "b" * 400),
        _stored(4, "user", "first"),
        _stored(5, "user", "second"),
    ]
    msgs = build_messages(history, budget_tokens=300)
    assert [m.role for m in msgs] == ["user"]  # older turns dropped, then leading assistant removed
    assert msgs[0].text() == "first\n\nsecond"  # consecutive user turns merged
    huge = build_messages([_stored(1, "user", "z" * 100_000)], budget_tokens=100)
    assert len(huge[0].text()) == 400


# --- fixtures --------------------------------------------------------------------------------


class Env:
    def __init__(self, config: AppConfig, keyring: MemoryKeyring) -> None:
        self.fakes: dict[str, FakeProvider] = {
            "ollama": FakeProvider("ollama"),
            "groq": FakeProvider("groq", models=["llama-3.1-8b-instant"], location="cloud"),
            "gemini": FakeProvider("gemini", models=["gemini-3.5-flash-lite", "gemini-3.8-flash"], location="cloud"),
            "claude": FakeProvider("claude", models=["claude-haiku-5-5", "claude-opus-5-5"], location="cloud"),
            "custom": FakeProvider("custom", models=["my-model"], location="cloud"),
            "openrouter": FakeProvider("openrouter", models=[], location="cloud"),
        }

        def factory(provider: Any, key: str | None, prefs: Any) -> Provider:
            return self.fakes[provider]

        self.svc = Services.create(config, keyring, factory)

    def enable_cloud(self, mode: str = "auto", *providers: str, allow_paid: bool = False) -> None:
        self.svc.settings.set_internal("cloud_consent_at", "2026-12-02T00:00:00Z")
        self.svc.settings.update(SettingsPatch(ai_mode=mode, allow_paid=allow_paid))  # type: ignore[arg-type]
        for provider in providers:
            self.svc.provider_settings.update(provider, ProviderPrefsPatch(enabled=True))  # type: ignore[arg-type]
            if provider != "custom":
                self.svc.keys.set(provider, f"test-key-for-{provider}-0000")  # type: ignore[arg-type]


@pytest.fixture
def env(config: AppConfig, keyring: MemoryKeyring) -> Env:
    return Env(config, keyring)


def run(coro_fn: Callable[[], Awaitable[Any]]) -> Any:
    return asyncio.run(coro_fn())


# --- router ----------------------------------------------------------------------------------


def test_route_local_only_never_uses_cloud(env: Env) -> None:
    env.svc.keys.set("groq", "test-key-for-groq-0000")
    env.svc.provider_settings.update("groq", ProviderPrefsPatch(enabled=True))
    plan = run(lambda: plan_route(env.svc.settings.get(), "fast", env.svc.providers))
    assert [c.provider for c in plan.candidates] == ["ollama"]


def test_route_requires_consent_and_enable(env: Env) -> None:
    env.svc.settings.update(SettingsPatch(ai_mode="auto"))
    env.svc.keys.set("groq", "test-key-for-groq-0000")
    plan = run(lambda: plan_route(env.svc.settings.get(), "fast", env.svc.providers))
    assert [c.provider for c in plan.candidates] == ["ollama"]
    assert all(s.reason == "cloud use not enabled" for s in plan.skipped)

    env.enable_cloud("auto", "groq")
    plan = run(lambda: plan_route(env.svc.settings.get(), "fast", env.svc.providers))
    assert [c.provider for c in plan.candidates] == ["ollama", "groq"]


def test_route_paid_rules(env: Env) -> None:
    env.enable_cloud("cloud_preferred", "claude", "custom")
    env.svc.provider_settings.update("custom", ProviderPrefsPatch(base_url="http://127.0.0.1:8080/v1"))
    plan = run(lambda: plan_route(env.svc.settings.get(), "deep", env.svc.providers))
    assert [c.provider for c in plan.candidates] == ["ollama"]
    assert any(s.provider == "claude" and "paid use is off" in s.reason for s in plan.skipped)

    env.svc.settings.update(SettingsPatch(allow_paid=True))
    plan = run(lambda: plan_route(env.svc.settings.get(), "deep", env.svc.providers))
    assert [c.provider for c in plan.candidates] == ["claude", "ollama"]  # paid only as first choice
    assert plan.candidates[0].model == "claude-opus-5-5"

    env.svc.settings.update(SettingsPatch(deep_order=["custom", "claude"]))
    plan = run(lambda: plan_route(env.svc.settings.get(), "deep", env.svc.providers))
    assert any(s.provider == "custom" and "blocked" in s.reason for s in plan.skipped)  # unknown price

    env.enable_cloud("cloud_preferred", "gemini", "claude", allow_paid=True)
    env.svc.settings.update(SettingsPatch(deep_order=["gemini", "claude"]))
    plan = run(lambda: plan_route(env.svc.settings.get(), "deep", env.svc.providers))
    assert [c.provider for c in plan.candidates] == ["gemini", "ollama"]  # never a paid fallback

    for _ in range(3):
        env.svc.providers.circuit.record_failure("gemini", Overloaded("gemini", "x"))
    plan = run(lambda: plan_route(env.svc.settings.get(), "deep", env.svc.providers))
    assert [c.provider for c in plan.candidates] == ["ollama"]  # gemini failing: no paid switch


# --- budget ----------------------------------------------------------------------------------


def _paid(price: float | None) -> ResolvedModel:
    pricing = Pricing(input_per_mtok=price, output_per_mtok=price) if price is not None else None
    billing = BillingDecision("paid" if pricing else "unknown", pricing, "test")
    return ResolvedModel("claude", "claude-haiku-5-5", None, billing, "cloud")


def test_budget_guard(env: Env) -> None:
    svc = env.svc
    guard = BudgetGuard(svc.db, svc.usage)
    settings = svc.settings.get()
    held: list[int | None] = []

    async def check(model: ResolvedModel, tokens: int = 1000) -> None:
        held.append(await guard.reserve(svc.settings.get(), model, tokens, 1000))

    with pytest.raises(BudgetBlocked):
        run(lambda: check(_paid(None)))
    with pytest.raises(BudgetBlocked):
        run(lambda: check(_paid(1.0)))  # allow_paid is off by default
    assert settings.monthly_budget_usd == 5.0

    svc.settings.update(SettingsPatch(allow_paid=True, monthly_budget_usd=1.0))
    run(lambda: check(_paid(1.0)))  # worst case $0.002
    with pytest.raises(BudgetBlocked):
        run(lambda: check(_paid(1.0), tokens=2_000_000))  # worst case > $1
    cost = run(lambda: guard.settle(held[-1], _paid(1.0), Usage(500_000, 499_000)))
    assert cost == pytest.approx(0.999)
    with pytest.raises(BudgetBlocked):
        run(lambda: check(_paid(1.0)))  # $0.999 spent + $0.002 > $1


# --- full turns ------------------------------------------------------------------------------


async def _turn(env: Env, text: str, conversation_id: str | None = None,
                during: Callable[[Orchestrator], Awaitable[None]] | None = None) -> list[dict[str, Any]]:
    queue = env.svc.bus.subscribe()
    orchestrator = Orchestrator(env.svc)
    task = orchestrator.start("t1", text, conversation_id)
    if during is not None:
        await during(orchestrator)
    await task
    await orchestrator.aclose()
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return [e for e in events if e["type"].startswith("chat.") or e["type"] == "state"]


def _types(events: list[dict[str, Any]]) -> list[str]:
    return [e["type"] for e in events if e["type"] != "state"]


def test_local_turn_end_to_end(env: Env) -> None:
    env.fakes["ollama"].scripts = [[TextDelta("Namaste "), TextDelta("Dhruv!"), Usage(30, 4), Finished("end")]]
    events = run(lambda: _turn(env, "kya haal hai"))
    kinds = _types(events)
    assert kinds[0:2] == ["chat.start", "chat.route"] and kinds[-1] == "chat.done"
    assert "".join(e["data"]["text"] for e in events if e["type"] == "chat.delta") == "Namaste Dhruv!"
    start = events[[e["type"] for e in events].index("chat.start")]["data"]
    assert start["language"] == "hinglish"
    route = next(e["data"] for e in events if e["type"] == "chat.route")
    assert (route["provider"], route["location"], route["cost_class"]) == ("ollama", "local", "free")
    done = next(e["data"] for e in events if e["type"] == "chat.done")
    assert done["status"] == "complete" and done["usage"]["input_tokens"] == 30
    assert [e["data"]["state"] for e in events if e["type"] == "state"][-1] == "idle"

    stored = env.svc.conversations.messages(done["conversation_id"])
    assert [(m.role, m.content, m.provider) for m in stored] == [
        ("user", "kya haal hai", None), ("assistant", "Namaste Dhruv!", "ollama")
    ]
    request = env.fakes["ollama"].requests[0]
    assert request.model == "qwen2.5:3b" and "Hinglish" in request.context
    assert env.svc.usage.month_summary().providers[0].provider == "ollama"


def test_tool_round(env: Env) -> None:
    env.fakes["ollama"].scripts = [
        [ToolCall(id="c1", name="get_datetime", arguments={}), Usage(50, 5), Finished("tool_use")],
        reply("It is Wednesday."),
    ]
    events = run(lambda: _turn(env, "what day is it"))
    tool_events = [(e["data"]["name"], e["data"]["status"]) for e in events if e["type"] == "chat.tool"]
    assert tool_events == [("get_datetime", "running"), ("get_datetime", "ok")]
    second = env.fakes["ollama"].requests[1]
    assert second.messages[-1].role == "tool" and second.messages[-1].tool_results()[0].call_id == "c1"
    assert second.messages[-2].tool_calls()[0].name == "get_datetime"
    done = next(e["data"] for e in events if e["type"] == "chat.done")
    assert done["usage"]["input_tokens"] == 60
    [_, assistant] = env.svc.conversations.messages(done["conversation_id"])
    assert assistant.tools[0].name == "get_datetime" and assistant.content == "It is Wednesday."


def test_fallback_before_output_only(env: Env) -> None:
    env.enable_cloud("auto", "groq")
    env.fakes["ollama"].scripts = [[Offline("ollama", "Ollama is not running")]]
    env.fakes["groq"].scripts = [reply("Hello from Groq")]
    events = run(lambda: _turn(env, "hi there"))
    routes = [e["data"] for e in events if e["type"] == "chat.route"]
    assert [r["provider"] for r in routes] == ["ollama", "groq"]
    assert routes[1]["fallback_reason"] == "Ollama is not running"
    assert _types(events)[-1] == "chat.done"

    env.fakes["ollama"].scripts = [[TextDelta("Half an ans"), Offline("ollama", "crashed")]]
    env.fakes["groq"].scripts = [reply("should not be used")]
    events = run(lambda: _turn(env, "hi again"))
    error = next(e["data"] for e in events if e["type"] == "chat.error")
    assert error["partial"] is True
    assert len(env.fakes["groq"].requests) == 1  # no second answer after partial output
    stored = env.svc.conversations.messages(error["conversation_id"])
    assert ("assistant", "partial") in [(m.role, m.status) for m in stored]


def test_cancel_keeps_partial_text(env: Env) -> None:
    env.fakes["ollama"].scripts = [[TextDelta("Once upon"), 5.0, TextDelta(" a time"), Finished("end")]]

    async def cancel_soon(orchestrator: Orchestrator) -> None:
        await asyncio.sleep(0.2)
        with pytest.raises(Busy):
            orchestrator.start("t2", "another", None)
        assert orchestrator.cancel("t1")

    events = run(lambda: _turn(env, "tell me a story", during=cancel_soon))
    done = next(e["data"] for e in events if e["type"] == "chat.done")
    assert done["status"] == "cancelled"
    stored = env.svc.conversations.messages(done["conversation_id"])
    assert (stored[-1].content, stored[-1].status) == ("Once upon", "cancelled")


def test_timeout_and_no_provider(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(gateway_module.FIRST_CHUNK_TIMEOUT, "local", 0.05)
    monkeypatch.setattr(orch_module, "ERROR_RESET_S", 0.01)
    env.fakes["ollama"].scripts = [[1.0, TextDelta("late")]]
    events = run(lambda: _turn(env, "hello"))
    error = next(e["data"] for e in events if e["type"] == "chat.error")
    assert error["code"] == "timeout"

    for _ in range(3):
        env.svc.providers.circuit.record_failure("ollama", Offline("ollama", "down"))
    events = run(lambda: _turn(env, "hello"))
    error = next(e["data"] for e in events if e["type"] == "chat.error")
    assert error["code"] == "no_provider" and "Ollama" in error["message"]


# A provider bills for a request it accepted even if the reply never finishes, so an unfinished
# paid request has to count against the monthly budget.


def _paid_env(env: Env) -> None:
    env.enable_cloud("cloud_preferred", "claude", allow_paid=True)
    env.svc.settings.update(SettingsPatch(fast_order=["claude"]))


def test_cancelled_paid_reply_counts_against_budget(env: Env) -> None:
    _paid_env(env)
    env.fakes["claude"].scripts = [[TextDelta("Once upon"), 5.0, Finished("end")]]

    async def cancel_soon(orchestrator: Orchestrator) -> None:
        await asyncio.sleep(0.2)
        assert orchestrator.cancel("t1")

    events = run(lambda: _turn(env, "hello", during=cancel_soon))
    done = next(e["data"] for e in events if e["type"] == "chat.done")
    assert done["status"] == "cancelled"
    assert env.svc.usage.paid_spend() > 0 and done["usage"]["cost_usd"] > 0
    assert env.svc.usage.month_summary().providers[0].estimated_requests == 1


def test_dropped_paid_reply_counts_against_budget(env: Env) -> None:
    _paid_env(env)
    env.fakes["claude"].scripts = [[TextDelta("Half"), Offline("claude", "connection lost")]]
    run(lambda: _turn(env, "hello"))
    assert env.svc.usage.paid_spend() > 0


def test_rejected_paid_request_is_not_charged(env: Env) -> None:
    _paid_env(env)
    env.fakes["claude"].scripts = [[AuthError("claude", "The API key was rejected")]]
    env.fakes["ollama"].scripts = [reply("local answer")]
    run(lambda: _turn(env, "hello"))
    assert env.svc.usage.paid_spend() == 0
