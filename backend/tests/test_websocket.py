from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.conftest import ORIGIN, TOKEN
from zoro.api.ws import handle_client_message


def _receive_until(ws, event_type: str, limit: int = 50) -> dict:  # type: ignore[no-untyped-def]
    for _ in range(limit):
        message = ws.receive_json()
        if message["type"] == event_type:
            return message
    raise AssertionError(f"no {event_type!r} event received")


def test_rejects_missing_token(client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws"):
        pass


def test_rejects_wrong_token(client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws?token=nope"):
        pass


def test_rejects_foreign_origin(client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(
        f"/ws?token={TOKEN}", headers={"Origin": "https://evil.example"}
    ):
        pass


def test_hello_ping_and_chat(client: TestClient) -> None:
    with client.websocket_connect(f"/ws?token={TOKEN}", headers={"Origin": ORIGIN}) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello"
        assert hello["data"]["state"]["state"] == "idle"

        ws.send_json({"type": "ping"})
        _receive_until(ws, "pong")

        # No Ollama in tests (it points at a closed port): the real path must report it honestly.
        ws.send_json({"type": "chat.message", "data": {"id": "m1", "text": "Zoro, kya haal hai?"}})
        start = _receive_until(ws, "chat.start")
        assert start["data"]["id"] == "m1" and start["data"]["language"] == "en"  # English only
        error = _receive_until(ws, "chat.error", limit=200)
        assert error["data"]["id"] == "m1" and error["data"]["code"] == "offline"


def test_streams_metrics(client: TestClient) -> None:
    with client.websocket_connect(f"/ws?token={TOKEN}") as ws:
        event = _receive_until(ws, "system.metrics")
        assert event["data"]["memory"]["total"] > 0


def test_invalid_messages_return_errors() -> None:
    for raw in ("not json", '{"type": "unknown"}', '{"type": "chat.message", "data": {"id": "x"}}'):
        reply = handle_client_message(raw, None)  # type: ignore[arg-type]
        assert reply is not None and reply["type"] == "error"
    too_long = '{"type": "chat.message", "data": {"id": "x", "text": "' + "a" * 8001 + '"}}'
    assert handle_client_message(too_long, None)["type"] == "error"  # type: ignore[arg-type,index]


def test_binary_frame_is_refused_without_dropping_the_socket(client: TestClient) -> None:
    with client.websocket_connect(f"/ws?token={TOKEN}") as ws:
        ws.send_bytes(b"\x00\x01")
        assert _receive_until(ws, "error")["data"]["message"].startswith("Invalid message")
        ws.send_text('{"type": "ping"}')
        _receive_until(ws, "pong")


def test_api_schema_is_not_served(client: TestClient) -> None:
    assert client.get("/openapi.json").status_code == 404
