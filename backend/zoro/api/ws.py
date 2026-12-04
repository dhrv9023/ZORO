from __future__ import annotations

import asyncio
import logging
from typing import Annotated, Any, Literal, get_args

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from zoro import __version__
from zoro.core.events import OVERFLOW_EVENT, Event, offer
from zoro.intelligence.orchestrator import Busy, Orchestrator
from zoro.security.tokens import tokens_match
from zoro.services import Services
from zoro.voice.manager import VoiceManager
from zoro.voice.models import VoiceClientMessage

log = logging.getLogger(__name__)
router = APIRouter()

MAX_CHAT_CHARS = 8000


class PingMessage(BaseModel):
    type: Literal["ping"]


class ChatPayload(BaseModel):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")
    text: str = Field(min_length=1, max_length=MAX_CHAT_CHARS)
    conversation_id: str | None = Field(default=None, max_length=64)


class ChatMessage(BaseModel):
    type: Literal["chat.message"]
    data: ChatPayload


class CancelPayload(BaseModel):
    id: str | None = Field(default=None, max_length=64)


class CancelMessage(BaseModel):
    type: Literal["chat.cancel"]
    data: CancelPayload = Field(default_factory=CancelPayload)


ClientMessage = Annotated[
    PingMessage | ChatMessage | CancelMessage | VoiceClientMessage, Field(discriminator="type")
]
_client_message = TypeAdapter(ClientMessage)
_VOICE_MESSAGES = get_args(VoiceClientMessage)


def origin_allowed(origin: str | None, allowed: list[str]) -> bool:
    # Browsers always send Origin; non-browser local clients may omit it but still need the token.
    return origin is None or origin in allowed


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    svc: Services = ws.app.state.services
    orchestrator: Orchestrator = ws.app.state.orchestrator
    expected: str = ws.app.state.api_token
    voice: VoiceManager | None = getattr(ws.app.state, "voice", None)
    if not origin_allowed(ws.headers.get("origin"), svc.config.allowed_origins):
        log.warning("Rejected WebSocket from origin %r", ws.headers.get("origin"))
        await ws.close(code=status.WS_1008_POLICY_VIOLATION)
        return
    if not tokens_match(ws.query_params.get("token"), expected):
        log.warning("Rejected WebSocket with missing or invalid token")
        await ws.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await ws.accept()
    queue = svc.bus.subscribe()
    latest = svc.metrics.latest
    offer(
        queue,
        {
            "type": "hello",
            "data": {
                "version": __version__,
                "state": svc.state.current.model_dump(mode="json"),
                "metrics": latest.model_dump(mode="json") if latest else None,
                "busy": orchestrator.busy,
                "voice": voice.snapshot() if voice is not None else None,
            },
        },
    )
    sender = asyncio.create_task(_pump(ws, queue))
    log.info("UI connected (%d client(s))", svc.bus.subscriber_count)
    try:
        while True:
            frame = await ws.receive()
            if frame["type"] == "websocket.disconnect":
                break
            raw = frame.get("text")  # None for a binary frame, which the protocol does not use
            # never blocks: work runs as tasks
            reply = handle_client_message(raw or "", orchestrator, voice)
            if reply is not None:
                offer(queue, reply)
    except WebSocketDisconnect:
        pass
    finally:
        sender.cancel()
        svc.bus.unsubscribe(queue)
        log.info("UI disconnected (%d client(s))", svc.bus.subscriber_count)


async def _pump(ws: WebSocket, queue: asyncio.Queue[Event]) -> None:
    try:
        while True:
            event = await queue.get()
            if event is OVERFLOW_EVENT:
                log.warning("UI client fell behind on stream events; closing so it resyncs")
                await ws.close(code=status.WS_1013_TRY_AGAIN_LATER)
                return
            await ws.send_json(event)
    except (WebSocketDisconnect, RuntimeError):
        pass  # socket closed; the receive loop handles cleanup


def handle_client_message(
    raw: str, orchestrator: Orchestrator, voice: VoiceManager | None = None
) -> dict[str, Any] | None:
    try:
        message = _client_message.validate_json(raw)
    except ValidationError as exc:
        return {"type": "error", "data": {"message": f"Invalid message: {exc.error_count()} error(s)"}}
    if isinstance(message, PingMessage):
        return {"type": "pong"}
    if isinstance(message, CancelMessage):
        orchestrator.cancel(message.data.id)
        return None
    if isinstance(message, _VOICE_MESSAGES):
        if voice is None:
            return {"type": "voice.error", "data": {"code": "voice_unavailable",
                    "message": "Voice is not available in this build.", "hint": None,
                    "recoverable": False}}
        try:
            voice.handle(message)
        except Exception:
            log.exception("Voice command failed")
            return {"type": "voice.error", "data": {"code": "internal",
                    "message": "Voice hit an internal error. Details are in the log.",
                    "hint": None, "recoverable": True}}
        return None
    assert isinstance(message, ChatMessage)
    log.info("Chat message received (%d chars)", len(message.data.text))
    try:
        orchestrator.start(message.data.id, message.data.text, message.data.conversation_id)
    except Busy as exc:
        return {"type": "chat.error", "data": {"id": message.data.id, "code": "busy", "message": str(exc),
                                               "partial": False}}
    return None
