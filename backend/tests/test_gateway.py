"""Phase 4.3: the intelligence gateway, Gemini, what may leave this PC, and the rupee limit.

Nothing here reaches the network: providers are scripted, or the real Google SDK is given a fake
transport so that what it would send can be read.
"""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from tests.conftest import TOKEN, MemoryKeyring
from tests.test_desktop import FakeWindows
from tests.test_orchestrator import Env, reply, run
from zoro.app import create_app
from zoro.config import AppConfig
from zoro.desktop.catalog import AppCatalog
from zoro.desktop.control import DesktopControl
from zoro.intelligence import gateway as gateway_module
from zoro.intelligence.budget import BudgetBlocked, BudgetGuard, inr_per_usd
from zoro.intelligence.cloud import keep_local, minimal, needs_reasoning
from zoro.intelligence.errors import (
    AuthError,
    ConnectionLost,
    InvalidRequest,
    MalformedOutput,
    ModelNotFound,
    Offline,
    Overloaded,
    ProviderError,
    ProviderTimeout,
    RateLimited,
)
from zoro.intelligence.gateway import IntelligenceGateway, Spend
from zoro.intelligence.intent import classify
from zoro.intelligence.orchestrator import Orchestrator
from zoro.intelligence.providers.gemini import GeminiProvider
from zoro.intelligence.types import (
    ChatMessage,
    ChatRequest,
    Finished,
    TextDelta,
    ToolCall,
    ToolSpec,
    Usage,
)
from zoro.memory.settings_store import InvalidSettings, SettingsPatch, SettingsStore, UserSettings
from zoro.security.redaction import redactor
from zoro.services import Services

HARD = "Compare SQL and NoSQL databases in detail, with the trade-offs of each for a small shop."
KEY = "AQ.SYNTHETIC_test_key_0000000000000000000000"


def reasoning(answer: str, **fields: Any) -> str:
    data: dict[str, Any] = {
        "intent": "explain", "task": "t", "answer": answer, "steps": [], "proposed_calls": [],
        "missing_information": [], "ambiguities": [], "needs_clarification": False,
        "clarifying_question": "", "confidence": "high",
    }  # fmt: skip
    return json.dumps({**data, **fields})


def reasoned(answer: str, **fields: Any) -> list[Any]:
    """A Gemini reply in the form it is asked for."""
    return reply(reasoning(answer, **fields))


@pytest.fixture
def env(config: AppConfig, keyring: MemoryKeyring) -> Env:
    return Env(config, keyring)


@pytest.fixture
def hybrid(env: Env) -> Env:
    env.enable_cloud("hybrid", "gemini", allow_paid=True)
    env.fakes["ollama"].scripts = [reply("local answer")]
    env.fakes["gemini"].scripts = [reasoned("cloud answer")]
    return env


async def _say(env: Env, *texts: str) -> list[dict[str, Any]]:
    """One conversation; the events of its last turn."""
    conversation = None
    events: list[dict[str, Any]] = []
    for n, text in enumerate(texts):
        queue, orchestrator = env.svc.bus.subscribe(), Orchestrator(env.svc)
        await orchestrator.start(f"t{n}-{text[:8]}", text, conversation)
        await orchestrator.aclose()
        events = []
        while not queue.empty():
            events.append(queue.get_nowait())
        end = next(e for e in events if e["type"] in ("chat.done", "chat.error"))
        conversation = end["data"]["conversation_id"]
    return events


def say(env: Env, *texts: str) -> tuple[str, list[dict[str, Any]]]:
    events = run(lambda: _say(env, *texts))
    return "".join(e["data"]["text"] for e in events if e["type"] == "chat.delta"), events


def asked(env: Env) -> int:
    return len(env.fakes["gemini"].requests)


def spent(env: Env) -> float:
    return env.svc.usage.paid_spend()


# --- routing --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Open Calculator",
        "Is Chrome running?",
        "Minimize it",
        "Explain what an API is.",
        "Explain how photosynthesis works",
        "Hi, how are you today?",
        "Tell me a joke",
        "Write a short poem about rain",
        "What is the capital of France?",
        "Remember that I plan to compare phones in detail",
        "Open the detailed plan and compare it step by step",
    ],
)
def test_everyday_requests_stay_local_in_hybrid(hybrid: Env, text: str) -> None:
    say(hybrid, text)
    assert asked(hybrid) == 0 and spent(hybrid) == 0


@pytest.mark.parametrize(
    "text",
    [
        HARD,
        "Create a detailed six month roadmap for learning machine learning, with milestones.",
        "Analyze the risks of moving a monolith to microservices and design a migration strategy.",
        "Interpret this sentence and its ambiguities: the old man the boats while the horse raced.",
    ],
)
def test_hard_requests_go_to_gemini_in_hybrid(hybrid: Env, text: str) -> None:
    said, events = say(hybrid, text)
    route = next(e["data"] for e in events if e["type"] == "chat.route")
    assert (route["provider"], route["location"]) == ("gemini", "cloud")  # visible to the user
    assert route["model"] == "gemini-3.5-flash-lite"
    assert said == "cloud answer" and asked(hybrid) == 1
    assert not hybrid.fakes["ollama"].requests


def test_local_only_never_calls_the_cloud(env: Env) -> None:
    env.enable_cloud("local_only", "gemini", allow_paid=True)
    env.fakes["ollama"].scripts = [reply("local")]
    said, _ = say(env, HARD)
    assert said == "local" and asked(env) == 0


@pytest.mark.parametrize("mode", ["hybrid", "auto", "cloud_preferred", "pinned"])
def test_no_consent_means_no_cloud(env: Env, mode: str) -> None:
    env.enable_cloud(mode, "gemini", allow_paid=True)
    env.svc.settings.update(SettingsPatch(pinned_provider="gemini"))
    env.svc.settings.set_internal("cloud_consent_at", None)
    env.fakes["ollama"].scripts = [reply("local")]
    say(env, HARD)
    assert asked(env) == 0


def test_without_a_key_it_works_locally_and_says_so(env: Env) -> None:
    env.enable_cloud("hybrid", allow_paid=True)
    env.svc.provider_settings.update("gemini", _enabled())
    env.fakes["ollama"].scripts = [reply("local")]
    said, _ = say(env, HARD)
    assert asked(env) == 0
    assert said.startswith("local") and "Gemini was not used: No API key configured" in said


def _enabled() -> Any:
    from zoro.memory.provider_settings import ProviderPrefsPatch

    return ProviderPrefsPatch(enabled=True)


def test_one_switch_turns_gemini_off(hybrid: Env) -> None:
    from zoro.memory.provider_settings import ProviderPrefsPatch

    hybrid.svc.provider_settings.update("gemini", ProviderPrefsPatch(enabled=False))
    said, _ = say(hybrid, HARD)
    assert asked(hybrid) == 0 and "switched off" in said


@pytest.mark.parametrize(
    "error",
    [
        AuthError("gemini", "The API key was rejected"),
        RateLimited("gemini", "Rate limited or quota exhausted"),
        Offline("gemini", "Could not reach Gemini"),
        ProviderTimeout("gemini", "Request timed out"),
        ModelNotFound("gemini", "no such model"),
        Overloaded("gemini", "HTTP 503"),
        ProviderError("gemini", "Unexpected"),
    ],
)
def test_a_cloud_failure_falls_back_once_and_is_explained(
    hybrid: Env, error: ProviderError
) -> None:
    hybrid.fakes["gemini"].scripts = [[error], reasoned("must not be asked twice")]
    said, events = say(hybrid, HARD)
    assert asked(hybrid) == 1
    assert said.startswith("local answer") and f"Gemini was not used: {error.message}" in said
    routes = [e["data"] for e in events if e["type"] == "chat.route"]
    assert routes[-1]["location"] == "local" and routes[-1]["fallback_reason"] == error.message


def test_an_unsupported_model_is_not_silently_replaced(hybrid: Env) -> None:
    hybrid.fakes["gemini"].models = hybrid.fakes["gemini"].models[1:]
    said, _ = say(hybrid, HARD)
    assert asked(hybrid) == 0 and "No suitable deep model" in said


def test_needs_reasoning_is_not_fooled_by_operations() -> None:
    both = "Plan and then open Chrome and compare prices in detail"
    for text in (both, "Cancel the detailed plan"):
        assert not needs_reasoning(text, classify(text))


# --- what may leave this PC -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        f"{HARD} My password is Hunter2!x",
        f"{HARD} Use api key sk-ant-api03-abcdefghijklmnop",
        f"{HARD} The key is {KEY}",
        f"{HARD} GEMINI_API_KEY=whatever",
        f"{HARD}\nDB_HOST=10.0.0.4\nDB_USER=admin",
        f"{HARD} Cookie: sid=abc",
        f"{HARD} Authorization: Bearer abcdefghijklmnop1234",
        f"{HARD} Write to me at someone@example.com",
        f"{HARD} Call +91 98765 43210",
        f"{HARD} It is in C:\\Users\\someone\\notes.txt",
        f"{HARD} Consider my salary and my bank loan.",
        f"{HARD} Consider my recent diagnosis.",
        f"{HARD} -----BEGIN PRIVATE KEY----- abc",
        HARD + " x" * 4000,
    ],
)
@pytest.mark.parametrize("mode", ["hybrid", "cloud_preferred", "pinned"])
def test_private_messages_never_go_to_the_cloud(env: Env, mode: str, text: str) -> None:
    env.enable_cloud(mode, "gemini", allow_paid=True)
    env.svc.settings.update(SettingsPatch(pinned_provider="gemini"))
    env.fakes["ollama"].scripts = [reply("local")]
    say(env, text)
    assert asked(env) == 0 and spent(env) == 0


def test_only_the_message_itself_is_sent(hybrid: Env) -> None:
    svc = hybrid.svc
    svc.memories.add("The user compares databases for a shop named Secretshop", "fact", "user")
    hybrid.fakes["ollama"].scripts = [reply("Earlier local reply about marmalade"), reply("x")]
    say(hybrid, "I like marmalade", HARD)
    [sent] = hybrid.fakes["gemini"].requests
    assert [(m.role, m.text()) for m in sent.messages] == [("user", HARD)]
    everything = sent.model_dump_json()
    for private in ("marmalade", "Secretshop", "remember about", "running on", "Ollama"):
        assert private not in everything
    assert sent.tools == [] and sent.context.startswith("Today is ")


def test_a_message_that_needs_earlier_ones_stays_local(hybrid: Env) -> None:
    hybrid.fakes["ollama"].scripts = [reply("a plan"), reply("local")]
    follow = "Now compare the plan you gave earlier in detail with a step by step alternative"
    said, _ = say(hybrid, "Suggest a hobby", follow)
    assert asked(hybrid) == 0 and "earlier answer written on this PC" in said


def test_a_merged_history_cannot_slip_through(hybrid: Env) -> None:
    """After a failed reply two user messages in a row are stored, and normally joined."""
    hybrid.fakes["ollama"].scripts = [[Offline("ollama", "down")]]
    say(hybrid, "I like marmalade", HARD)
    [sent] = hybrid.fakes["gemini"].requests
    assert sent.messages[0].text() == HARD


def test_the_gateway_itself_refuses_history_and_secrets(hybrid: Env) -> None:
    """Even a caller that got everything wrong cannot send these."""
    gateway, settings = IntelligenceGateway(hybrid.svc), hybrid.svc.settings.get()
    model = run(lambda: hybrid.svc.providers.resolve("gemini", "deep"))
    ask, told = ChatMessage.user, ChatMessage.assistant
    secret = "my password is Hunter2!x"
    for messages in (
        [ask("a"), told("b")] * 3 + [ask("c")],  # too much of the conversation
        [ask("a"), ask("b")],
        [ask(secret), told("b"), ask("c")],
        [ask("a"), told(secret), ask("c")],
        [ask(secret)],
    ):
        request = ChatRequest(model=model.model, system="s", messages=messages)
        with pytest.raises(InvalidRequest, match="Kept on this PC"):
            run(lambda r=request: _drain(gateway, model, r, settings))
    assert asked(hybrid) == 0 and spent(hybrid) == 0


async def _drain(
    gateway: IntelligenceGateway, model: Any, request: ChatRequest, settings: UserSettings,
    spend: Spend | None = None,
) -> list[Any]:  # fmt: skip
    return [e async for e in gateway.stream(model, request, settings, spend=spend)]


def test_system_prompt_context_and_private_tools_are_replaced() -> None:
    tools = [ToolSpec(name=n, description="", parameters={}) for n in ("search_memory", "open_app")]
    sent = minimal(
        ChatRequest(
            model="m", system="SYS", context="You remember: secret", tools=tools,
            messages=[ChatMessage.user("hello")], max_output_tokens=99_999,
        )  # fmt: skip
    )
    assert "SYS" not in sent.system and "secret" not in sent.context
    assert [t.name for t in sent.tools] == ["open_app"] and sent.max_output_tokens == 2048


# --- the rupee limit ------------------------------------------------------------------------------


def _request(text: str = "hello", tokens: int = 500) -> ChatRequest:
    return ChatRequest(
        model="gemini-3.5-flash-lite", system="", messages=[ChatMessage.user(text)],
        max_output_tokens=tokens,
    )  # fmt: skip


def test_usage_is_priced_and_survives_a_restart(hybrid: Env, config: AppConfig) -> None:
    answer = TextDelta(reasoning("ok"))
    hybrid.fakes["gemini"].scripts = [[answer, Usage(1000, 400), Finished("end")]]
    _, events = say(hybrid, HARD)
    cost = 1000 * 0.30e-6 + 400 * 2.50e-6
    assert spent(hybrid) == pytest.approx(cost)
    done = next(e["data"] for e in events if e["type"] == "chat.done")
    assert done["usage"] == {"input_tokens": 1000, "output_tokens": 400, "cost_usd": 0.0013}
    again = Services.create(config, MemoryKeyring())
    assert again.usage.paid_spend() == pytest.approx(cost)
    row = again.usage.month_summary().providers[0]
    assert (row.provider, row.requests, row.estimated_requests) == ("gemini", 1, 0)


def test_no_setting_can_raise_the_ceiling(env: Env) -> None:
    assert env.svc.settings.get().monthly_budget_inr == 150
    for bad in ({"monthly_budget_inr": 201}, {"usd_inr_rate": 1}):
        with pytest.raises(ValueError):
            SettingsPatch(**bad)  # type: ignore[arg-type]
    env.svc.db.execute("INSERT INTO settings (key, value) VALUES ('monthly_budget_inr', '99999')")
    assert env.svc.settings.get().monthly_budget_inr == 150  # an edited database is not believed
    with pytest.raises(InvalidSettings):
        SettingsStore(env.svc.db)._write({"monthly_budget_inr": 5000})


def test_at_the_limit_cloud_stops_and_local_goes_on(hybrid: Env) -> None:
    svc = hybrid.svc
    rate = inr_per_usd(svc.settings.get())
    assert rate == 125  # 100 rupees a dollar plus the margin
    svc.usage.record("gemini", "g", "paid", Usage(1, 1), 149.9 / rate)
    said, _ = say(hybrid, HARD)
    assert asked(hybrid) == 0  # nothing was sent
    assert said.startswith("local answer") and "monthly cloud limit is reached" in said
    assert "₹149.90 of ₹150.00 is used, ₹0.10 is left" in said


def test_a_new_month_starts_at_zero(hybrid: Env) -> None:
    last = datetime(2020, 1, 31, tzinfo=UTC)
    hybrid.svc.usage.record("gemini", "g", "paid", Usage(1, 1), 1000.0, now=last)
    say(hybrid, HARD)
    assert asked(hybrid) == 1


def test_simultaneous_requests_cannot_pass_the_limit(hybrid: Env) -> None:
    svc = hybrid.svc
    model = run(lambda: svc.providers.resolve("gemini", "deep"))
    one = (1000 * 0.30 + 1000 * 2.50) / 1e6
    limit = round(3.5 * one * inr_per_usd(svc.settings.get()), 6)
    svc.settings.update(SettingsPatch(monthly_budget_inr=limit))

    async def race() -> list[Any]:
        guards = [BudgetGuard(svc.db, svc.usage) for _ in range(20)]
        calls = (g.reserve(svc.settings.get(), model, 1000, 1000) for g in guards)
        return await asyncio.gather(*calls, return_exceptions=True)

    results = run(race)
    assert sum(isinstance(r, int) for r in results) == 3
    assert sum(isinstance(r, BudgetBlocked) for r in results) == 17
    assert svc.usage.paid_spend() == pytest.approx(3 * one)


def test_the_cost_is_on_record_before_the_request_leaves(hybrid: Env) -> None:
    """So that a crash in the middle cannot lose it."""
    seen: list[float] = []
    original = hybrid.fakes["gemini"].stream

    def watched(request: ChatRequest) -> Any:
        seen.append(spent(hybrid))
        return original(request)

    hybrid.fakes["gemini"].stream = watched  # type: ignore[method-assign]
    say(hybrid, HARD)
    assert seen[0] > spent(hybrid) > 0  # the worst case first, then what it really was


@pytest.mark.parametrize(
    ("script", "charged"),
    [
        ([RateLimited("gemini", "quota")], False),
        ([AuthError("gemini", "no")], False),
        ([Offline("gemini", "unreachable")], False),
        ([ConnectionLost("gemini", "lost")], True),  # it had been sent
        ([ProviderTimeout("gemini", "slow")], True),
        ([TextDelta("half"), Offline("gemini", "gone")], True),
        ([TextDelta("no usage given"), Finished("end")], True),
    ],
)
def test_what_is_charged_when_usage_is_unknown(
    hybrid: Env, script: list[Any], charged: bool
) -> None:
    hybrid.fakes["gemini"].scripts = [script]
    say(hybrid, HARD)
    assert asked(hybrid) == 1
    assert (spent(hybrid) > 0) is charged
    if charged:
        assert hybrid.svc.usage.month_summary().providers[0].estimated_requests == 1


def test_a_hanging_request_is_given_up_once(hybrid: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(gateway_module.FIRST_CHUNK_TIMEOUT, "cloud", 0.05)
    hybrid.fakes["gemini"].scripts = [[2.0, TextDelta("late")], reasoned("again")]
    said, _ = say(hybrid, HARD)
    assert asked(hybrid) == 1 and said.startswith("local answer") and "too long" in said
    assert spent(hybrid) > 0


def test_the_limit_holds_for_unusually_dense_text(hybrid: Env) -> None:
    """Four characters a token is wrong for Hindi; the reservation must still cover it."""
    gateway, svc = IntelligenceGateway(hybrid.svc), hybrid.svc
    model = run(lambda: svc.providers.resolve("gemini", "deep"))
    text = "विस्तार से समझाइए " * 100
    hybrid.fakes["gemini"].scripts = [[TextDelta("x"), Finished("end")]]
    run(lambda: _drain(gateway, model, _request(text), svc.settings.get()))
    assert svc.usage.month_summary().providers[0].input_tokens >= len(text.encode())


def test_paid_use_must_be_allowed(hybrid: Env) -> None:
    hybrid.svc.settings.update(SettingsPatch(allow_paid=False))
    said, _ = say(hybrid, HARD)
    assert asked(hybrid) == 0 and "paid use is off" in said


# --- actions stay with the backend ----------------------------------------------------------------


@pytest.fixture
def desktop(hybrid: Env) -> tuple[Env, FakeWindows]:
    windows = FakeWindows()
    hybrid.svc.desktop = DesktopControl(windows, AppCatalog(windows))
    hybrid.svc.settings.update(SettingsPatch(ai_mode="cloud_preferred", fast_order=["gemini"]))
    return hybrid, windows


def test_a_cloud_proposal_runs_only_through_the_action_engine(
    desktop: tuple[Env, FakeWindows],
) -> None:
    env, _ = desktop
    call = ToolCall(id="c1", name="open_app", arguments={"app": "Calculator"})
    env.fakes["gemini"].scripts = [[call, Usage(10, 5), Finished("tool_use")]]
    said, _ = say(env, "Open Calculator")
    [action] = env.svc.actions.store.recent(None, limit=5)
    assert action.tool == "open_app" and said.startswith(("Done: ", "Not done", "I "))
    assert asked(env) == 1  # the outcome is not sent back


@pytest.mark.parametrize("name", ["remember", "get_system_status", "run_shell", "search_memory"])
def test_a_tool_that_was_not_offered_is_refused(hybrid: Env, name: str) -> None:
    call = ToolCall(id="c1", name=name, arguments={"content": "x", "kind": "fact"})
    hybrid.fakes["gemini"].scripts = [[call, Finished("tool_use")]]
    said, _ = say(hybrid, HARD)
    assert said.startswith("local answer") and "not offered" in said
    assert hybrid.svc.actions.store.recent(None, limit=5) == []


def test_a_different_application_than_asked_is_refused(desktop: tuple[Env, FakeWindows]) -> None:
    env, _ = desktop
    call = ToolCall(id="c1", name="open_app", arguments={"app": "Google Chrome"})
    env.fakes["gemini"].scripts = [[call, Finished("tool_use")]]
    said, _ = say(env, "Open Calculator")
    assert "Done" not in said and asked(env) == 1
    assert all(a.state.value != "completed" for a in env.svc.actions.store.recent(None, limit=5))


def test_cloud_words_cannot_make_a_receipt(hybrid: Env) -> None:
    lie = "Done: Open Calculator. Calculator is open. I checked that it worked."
    hybrid.fakes["gemini"].scripts = [reasoned(lie)]
    said, _ = say(hybrid, HARD)
    assert "Done: Open Calculator" not in said and "I haven't done or checked anything" in said


def test_a_failed_request_leaves_no_success_on_record(desktop: tuple[Env, FakeWindows]) -> None:
    env, _ = desktop
    env.fakes["gemini"].scripts = [[Overloaded("gemini", "503")]]
    env.fakes["ollama"].scripts = [reply("Done: Open Calculator.")]
    said, _ = say(env, "Open Calculator")
    assert "Done" not in said
    assert [a.state.value for a in env.svc.actions.store.recent(None, limit=5)] == ["failed"]


# --- structured replies ---------------------------------------------------------------------------


class Steps(BaseModel):
    steps: list[str]


def test_structured_replies_are_validated(hybrid: Env) -> None:
    gateway, svc = IntelligenceGateway(hybrid.svc), hybrid.svc
    hybrid.fakes["gemini"].scripts = [reply('{"steps": ["a", "b"]}'), reply('{"steps": 3}')]
    for provider in ("gemini",):
        model = run(lambda p=provider: svc.providers.resolve(p, "deep"))
    result, _ = run(lambda: gateway.structured(model, _request(), svc.settings.get(), Steps))
    assert result.steps == ["a", "b"]
    assert hybrid.fakes["gemini"].requests[0].output_schema == Steps.model_json_schema()
    with pytest.raises(MalformedOutput):
        run(lambda: gateway.structured(model, _request(), svc.settings.get(), Steps))
    assert asked(hybrid) == 2  # not asked for again


# --- Google's SDK, with a fake network ------------------------------------------------------------


def _gemini(handler: Callable[[httpx.Request], httpx.Response]) -> GeminiProvider:
    from google import genai
    from google.genai import types

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    options = types.HttpOptions(
        httpx_async_client=client, retry_options=types.HttpRetryOptions(attempts=1)
    )
    return GeminiProvider(KEY, genai.Client(api_key=KEY, http_options=options))


def _sse(*chunks: dict[str, Any]) -> httpx.Response:
    body = "".join(f"data: {json.dumps(c)}\r\n\r\n" for c in chunks)
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


async def _collect(provider: GeminiProvider, request: ChatRequest) -> list[Any]:
    return [e async for e in provider.stream(request)]


def test_what_gemini_is_sent_and_how_its_reply_is_read() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        done = {"content": {"parts": [{"text": '{"steps":[]}'}]}, "finishReason": "STOP"}
        used = {"promptTokenCount": 12, "candidatesTokenCount": 3, "thoughtsTokenCount": 4}
        return _sse({"candidates": [done], "usageMetadata": used})

    request = _request().model_copy(
        update={"effort": "medium", "output_schema": Steps.model_json_schema()}
    )
    events = run(lambda: _collect(_gemini(handler), request))
    assert events == [TextDelta('{"steps":[]}'), Usage(12, 7), Finished("end")]
    [req] = seen
    path = "/v1beta/models/gemini-3.5-flash-lite:streamGenerateContent"
    assert (req.url.host, req.url.path) == ("generativelanguage.googleapis.com", path)
    assert KEY not in str(req.url) and KEY not in req.content.decode()  # only in a header
    body = json.loads(req.content)
    assert body["store"] is False
    config = body["generationConfig"]
    assert config["maxOutputTokens"] == 500 and config["responseMimeType"] == "application/json"
    assert list(config["thinkingConfig"].values()) == ["LOW"]
    assert "steps" in json.dumps(config["responseJsonSchema"])


@pytest.mark.parametrize(
    ("status", "message", "kind"),
    [
        (401, "bad credentials", AuthError),
        (403, "denied", AuthError),
        (400, "API key not valid. Please pass a valid API key.", AuthError),
        (400, "bad field", InvalidRequest),
        (404, "model not found", ModelNotFound),
        (429, "quota", RateLimited),
        (503, "overloaded", Overloaded),
    ],
)
def test_gemini_errors_are_normalised_and_never_retried(
    status: int, message: str, kind: type[ProviderError], caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        error = {"code": status, "message": f"{message} {KEY}", "status": "X"}
        return httpx.Response(status, json={"error": error})

    with caplog.at_level(logging.DEBUG), pytest.raises(ProviderError) as info:
        run(lambda: _collect(_gemini(handler), _request()))
    assert type(info.value) is kind and len(calls) == 1
    assert KEY not in info.value.message
    if kind is ModelNotFound:
        assert info.value.message == "That Gemini model is not available to this key"


@pytest.mark.parametrize(
    ("failure", "kind"),
    [
        (httpx.ConnectError("x"), Offline),
        (httpx.ReadError("x"), ConnectionLost),
        (httpx.ReadTimeout("x"), ProviderTimeout),
    ],
)
def test_gemini_network_failures(failure: Exception, kind: type[ProviderError]) -> None:
    calls: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise failure

    with pytest.raises(ProviderError) as info:
        run(lambda: _collect(_gemini(handler), _request()))
    assert type(info.value) is kind and len(calls) == 1


def test_gemini_garbage_is_an_error_not_an_answer() -> None:
    for answer in (_sse({"candidates": []}), httpx.Response(200, text="data: {not json\r\n\r\n")):
        with pytest.raises(ProviderError):
            run(lambda a=answer: _collect(_gemini(lambda _: a), _request()))


def test_the_real_client_does_not_retry_and_has_a_timeout() -> None:
    options = GeminiProvider(KEY)._client._api_client._http_options
    assert options.retry_options.attempts == 1 and options.timeout == 60_000
    trust = options.async_client_args["verify"]  # the operating system's store, still verifying
    assert trust.verify_mode == ssl.CERT_REQUIRED and trust.check_hostname


# --- the key --------------------------------------------------------------------------------------


def test_the_key_comes_from_the_environment_and_goes_nowhere_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    config = AppConfig(_env_file=None, data_dir=tmp_path / "z", ollama_url="http://127.0.0.1:9")  # type: ignore[call-arg]
    assert KEY not in repr(config)
    app = create_app(config, TOKEN, keyring_backend=MemoryKeyring())
    with caplog.at_level(logging.DEBUG), TestClient(app) as client:
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        paths = ("/api/ai/providers", "/api/settings", "/api/ai/usage")
        pages = [client.get(p).text for p in paths]
        gemini = next(p for p in json.loads(pages[0]) if p["id"] == "gemini")
    assert gemini["key"] == {"configured": True, "source": "env", "error": None}
    assert all(KEY not in page for page in pages) and KEY not in caplog.text
    files = [p for p in (tmp_path / "z").rglob("*") if p.is_file()]
    assert files and all(KEY.encode() not in p.read_bytes() for p in files)


def test_new_google_keys_are_recognised() -> None:
    other = "AQ.Synthetic-unregistered_key_111111111"
    assert other not in redactor.redact(f"x {other} y")
    assert keep_local(f"look at {other}") is not None


def test_the_usage_page_shows_rupees(config: AppConfig) -> None:
    app = create_app(config, TOKEN, keyring_backend=MemoryKeyring())
    with TestClient(app) as client:
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        app.state.services.usage.record("gemini", "g", "paid", Usage(1, 1), 0.4)
        usage = client.get("/api/ai/usage").json()
    assert (usage["limit_inr"], usage["spent_inr"], usage["remaining_inr"]) == (150, 50, 100)
