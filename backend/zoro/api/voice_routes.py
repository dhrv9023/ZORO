"""REST endpoints for the voice subsystem (all need the API token).

Voice settings themselves are changed through `PATCH /api/settings`; these routes cover what
settings cannot: device lists, engine status, installed voices, the speech-model catalog and
the consent-gated model download.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from zoro.memory.settings_store import SttModelSize
from zoro.security.tokens import require_token
from zoro.voice.manager import VoiceManager
from zoro.voice.transcription import catalog

router = APIRouter(prefix="/api/voice", dependencies=[Depends(require_token)])


def voice_manager(request: Request) -> VoiceManager:
    manager: VoiceManager | None = getattr(request.app.state, "voice", None)
    if manager is None:
        raise HTTPException(503, "Voice is not available")
    return manager


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: SttModelSize
    # The user must say yes to the download itself: it fetches a model of several hundred MB.
    accept: bool = False


class SpeakTest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(
        default="Hello, I am Zoro. This is how I sound.", min_length=1, max_length=200
    )
    language: str = Field(default="en", pattern="^(en|hi|hinglish)$")


@router.get("/status")
async def status(voice: VoiceManager = Depends(voice_manager)) -> dict[str, Any]:
    return await voice.status()


@router.get("/devices")
async def devices(voice: VoiceManager = Depends(voice_manager)) -> dict[str, Any]:
    return await voice.devices()


@router.get("/voices")
async def voices(voice: VoiceManager = Depends(voice_manager)) -> dict[str, Any]:
    engines = await voice.status()
    tts = voice._eng.tts
    return {
        "engine": tts.name,
        "status": engines["engines"]["tts"],
        "voices": [v.model_dump() for v in tts.voices()],
    }


@router.get("/models")
async def models(request: Request, voice: VoiceManager = Depends(voice_manager)) -> dict[str, Any]:
    selected = (await voice.status())["models"]
    config = request.app.state.services.config
    current = next((m["size"] for m in selected if m["selected"]), "small")
    return {
        "models": [m.model_dump() for m in catalog(config, current)],
        "downloading": (await voice.status())["downloading"],
    }


@router.post("/models/stt/download", status_code=202)
async def download_model(
    body: DownloadRequest, voice: VoiceManager = Depends(voice_manager)
) -> dict[str, Any]:
    if not body.accept:
        raise HTTPException(
            400, "Downloading a speech model needs your explicit consent (accept: true)"
        )
    if not voice.start_stt_download(body.model):
        raise HTTPException(
            409, "A model download is already running, or downloads are unavailable"
        )
    return {"started": True, "model": body.model}


@router.post("/speak-test", status_code=202)
async def speak_test(
    body: SpeakTest, voice: VoiceManager = Depends(voice_manager)
) -> dict[str, Any]:
    if not voice.speak_test(body.text, body.language):
        raise HTTPException(409, "Voice is off, busy, or has no usable speech voice")
    return {"started": True}
