"""Phase 2.6: REST routes (keys, providers, consent, conversations, memories, usage) and WS chat."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ORIGIN, TOKEN, MemoryKeyring
from zoro.app import create_app
from zoro.config import AppConfig
from zoro.intelligence.base import Provider
from zoro.intelligence.providers.fake import FakeProvider, reply
from zoro.intelligence.types import TextDelta

SECRET = "gsk_THISISAREALLYSECRETKEY123456"


class Fakes:
    def __init__(self) -> None:
        self.ollama = FakeProvider("ollama")
        self.groq = FakeProvider("groq", models=["llama-3.1-8b-instant", "whisper-large-v3"], location="cloud")

    def factory(self, provider: Any, key: str | None, prefs: Any) -> Provider:
        self.last_key = key
        return {"ollama": self.ollama, "groq": self.groq}.get(provider) or FakeProvider(provider, location="cloud")


@pytest.fixture
def fakes() -> Fakes:
    return Fakes()


@pytest.fixture
def api(config: AppConfig, keyring: MemoryKeyring, fakes: Fakes) -> Iterator[TestClient]:
    app = create_app(config, TOKEN, keyring_backend=keyring, provider_factory=fakes.factory)
    with TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"}) as client:
        yield client


def test_new_routes_require_token(config: AppConfig, keyring: MemoryKeyring) -> None:
    with TestClient(create_app(config, TOKEN, keyring_backend=keyring)) as anon:
        for method, path in [("GET", "/api/ai/providers"), ("PUT", "/api/ai/keys/groq"),
                             ("GET", "/api/memories"), ("GET", "/api/conversations")]:
            assert anon.request(method, path).status_code == 401


def test_keys_are_write_only(api: TestClient, keyring: MemoryKeyring, fakes: Fakes) -> None:
    response = api.put("/api/ai/keys/groq", content=SECRET)
    assert response.status_code == 200
    assert response.json() == {"configured": True, "source": "keyring", "error": None}
    assert keyring.store[("ZORO", "groq")] == SECRET

    providers = api.get("/api/ai/providers")
    assert SECRET not in providers.text
    groq = next(p for p in providers.json() if p["id"] == "groq")
    assert groq["key"]["configured"] is True and groq["prefs"]["enabled"] is False  # key alone ≠ enabled

    bad = api.put("/api/ai/keys/groq", content="has spaces in it " + SECRET)
    assert bad.status_code == 422 and SECRET not in bad.text
    assert api.put("/api/ai/keys/ollama", content=SECRET).status_code == 422  # not a key provider
    assert api.put("/api/ai/keys/groq", content="x" * 2000).status_code == 413

    deleted = api.delete("/api/ai/keys/groq").json()
    assert deleted["deleted"] is True and deleted["status"]["configured"] is False


def test_validation_errors_never_echo_input(api: TestClient) -> None:
    response = api.patch("/api/ai/providers/groq", json={"base_url": SECRET, "enabled": "nope " + SECRET})
    assert response.status_code == 422 and SECRET not in response.text
    response = api.patch("/api/settings", json={"local_model": "bad model " + SECRET})
    assert response.status_code == 422 and SECRET not in response.text


def test_consent_gates_cloud_modes(api: TestClient) -> None:
    assert api.patch("/api/settings", json={"ai_mode": "auto"}).status_code == 409
    assert api.post("/api/ai/cloud-consent", json={"accept": False}).status_code == 422
    consent = api.post("/api/ai/cloud-consent", json={"accept": True}).json()
    assert consent["cloud_consent_at"]
    assert api.patch("/api/settings", json={"ai_mode": "auto"}).json()["ai_mode"] == "auto"
    assert api.patch("/api/settings", json={"cloud_consent_at": None}).status_code == 422  # internal
    revoked = api.delete("/api/ai/cloud-consent").json()
    assert revoked == {"cloud_consent_at": None, "ai_mode": "local_only"}


def test_provider_prefs_models_and_test(api: TestClient) -> None:
    assert api.get("/api/ai/providers/groq/models").status_code == 409  # no key yet
    assert api.post("/api/ai/providers/groq/test").json()["status"] == "not_configured"
    api.put("/api/ai/keys/groq", content=SECRET)

    updated = api.patch("/api/ai/providers/groq", json={"enabled": True, "fast_model": "llama-3.1-8b-instant"})
    assert updated.json()["prefs"]["enabled"] is True
    bad_url = api.patch("/api/ai/providers/custom", json={"base_url": "http://example.com/v1"})
    assert bad_url.status_code == 422

    models = api.get("/api/ai/providers/groq/models").json()
    assert {m["id"]: m["cost_class"] for m in models}["llama-3.1-8b-instant"] == "free"
    assert api.post("/api/ai/providers/groq/test").json()["status"] == "ok"
    assert api.get("/api/ai/providers/nope/models").status_code == 422


def test_memories_and_conversations_crud(api: TestClient) -> None:
    created = api.post("/api/memories", json={"content": "Likes masala chai", "kind": "preference"})
    assert created.status_code == 201
    memory_id = created.json()["id"]
    assert api.post("/api/memories", json={"content": "my password is hunter22"}).status_code == 422
    assert api.get("/api/memories", params={"q": "chai"}).json()[0]["id"] == memory_id
    assert api.patch(f"/api/memories/{memory_id}", json={"content": "Likes ginger chai"}).json()["content"] == "Likes ginger chai"
    assert api.delete(f"/api/memories/{memory_id}").status_code == 204
    assert api.delete(f"/api/memories/{memory_id}").status_code == 404

    assert api.get("/api/conversations").json() == []
    assert api.get("/api/conversations/missing/messages").status_code == 404
    assert api.delete("/api/conversations/missing").status_code == 404


def _until(ws: Any, kind: str, limit: int = 100) -> dict[str, Any]:
    for _ in range(limit):
        event = ws.receive_json()
        if event["type"] == kind:
            return event
    raise AssertionError(f"no {kind}")


def test_ws_chat_stream_then_history_and_usage(api: TestClient, fakes: Fakes) -> None:
    fakes.ollama.scripts = [reply("Namaste! Main theek hoon.")]
    with api.websocket_connect(f"/ws?token={TOKEN}", headers={"Origin": ORIGIN}) as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"type": "chat.message", "data": {"id": "m1", "text": "kaise ho?"}})
        route = _until(ws, "chat.route")["data"]
        assert (route["provider"], route["location"], route["cost_class"]) == ("ollama", "local", "free")
        delta = _until(ws, "chat.delta")["data"]
        assert delta["seq"] == 1 and delta["text"].startswith("Namaste")
        done = _until(ws, "chat.done")["data"]
        assert done["status"] == "complete"

    conversation_id = done["conversation_id"]
    [summary] = api.get("/api/conversations").json()
    assert summary["id"] == conversation_id and summary["message_count"] == 2
    messages = api.get(f"/api/conversations/{conversation_id}/messages").json()
    assert messages[1]["provider"] == "ollama" and messages[1]["location"] == "local"
    usage = api.get("/api/ai/usage").json()
    assert usage["monthly_budget_usd"] == 5.0 and usage["allow_paid"] is False
    assert usage["usage"]["providers"][0]["provider"] == "ollama"
    assert api.delete(f"/api/conversations/{conversation_id}").status_code == 204


def test_ws_busy_and_cancel(api: TestClient, fakes: Fakes) -> None:
    fakes.ollama.scripts = [[TextDelta("thinking..."), 5.0, TextDelta("never")]]
    with api.websocket_connect(f"/ws?token={TOKEN}", headers={"Origin": ORIGIN}) as ws:
        ws.receive_json()
        ws.send_json({"type": "chat.message", "data": {"id": "m1", "text": "long story please"}})
        _until(ws, "chat.delta")
        ws.send_json({"type": "chat.message", "data": {"id": "m2", "text": "another"}})
        busy = _until(ws, "chat.error")["data"]
        assert (busy["id"], busy["code"]) == ("m2", "busy")
        ws.send_json({"type": "chat.cancel", "data": {"id": "m1"}})
        done = _until(ws, "chat.done")["data"]
        assert done["id"] == "m1" and done["status"] == "cancelled"
