"""Phase 3.8: privacy and security properties of the voice subsystem."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import ORIGIN, TOKEN
from zoro.config import AppConfig
from zoro.voice import pcm
from zoro.voice.audio_capture import MicStream, Recorder, StopReason
from zoro.voice.cancel import CancelToken
from zoro.voice.config import HARD_MAX_RECORD_S
from zoro.voice.exceptions import AudioTooLarge
from zoro.voice.fakes import FakeAudioBackend, FakeStt, speech_blocks
from zoro.voice.manager import build_default_engines
from zoro.voice.models import TranscribeRequest
from zoro.voice.transcription import FasterWhisperEngine

VOICE_DIR = Path(__file__).resolve().parents[1] / "zoro" / "voice"


def run(fn: Callable[[], Awaitable[Any]]) -> Any:
    return asyncio.run(fn())


def test_voice_code_never_imports_a_network_client() -> None:
    # Audio and transcripts must not be able to leave the PC through the voice package. The only
    # network use is the model downloads, which go through faster-whisper / openWakeWord's own
    # helpers after the user asks for them.
    banned = re.compile(
        r"^\s*(?:import|from)\s+(httpx|requests|urllib|http\.client|socket|aiohttp|websockets|openai|"
        r"anthropic|google|boto3|azure|speech_recognition)\b",
        re.MULTILINE,
    )
    offenders = [
        f"{path.name}: {match.group(0).strip()}"
        for path in VOICE_DIR.glob("*.py")
        for match in banned.finditer(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_only_local_engines_are_built_in(config: AppConfig) -> None:
    engines = build_default_engines(config)
    assert engines.stt.name == "faster-whisper" and engines.tts.name == "piper"
    names = {p.stem for p in VOICE_DIR.glob("*.py")}
    assert not any(
        "cloud" in name or "remote" in name for name in names
    )  # no cloud speech engine exists


def test_voice_endpoints_never_expose_provider_keys(
    client: TestClient, auth: dict[str, str]
) -> None:
    secret = "gsk_supersecretvoicekey_1234567890"
    assert (
        client.put(
            "/api/ai/keys/groq", headers={**auth, "Content-Type": "text/plain"}, content=secret
        ).status_code
        == 200
    )
    for path in (
        "/api/voice/status",
        "/api/voice/devices",
        "/api/voice/voices",
        "/api/voice/models",
        "/api/settings",
        "/api/status",
    ):
        assert secret not in client.get(path, headers=auth).text, path
    with client.websocket_connect(f"/ws?token={TOKEN}", headers={"Origin": ORIGIN}) as ws:
        ws.send_json({"type": "voice.status"})
        for _ in range(20):
            assert secret not in str(ws.receive_json())


def test_every_voice_route_needs_the_token(client: TestClient) -> None:
    schema = client.app.openapi()["paths"]  # type: ignore[attr-defined]
    paths = [
        (method.upper(), path)
        for path, item in schema.items()
        if path.startswith("/api/voice")
        for method in item
    ]
    assert len(paths) >= 6  # status, devices, voices, models, download, speak-test
    for method, path in paths:
        assert client.request(method, path).status_code == 401, (method, path)
        assert (
            client.request(method, path, headers={"Authorization": "Bearer nope"}).status_code
            == 401
        )


def test_voice_websocket_rejects_missing_token_and_foreign_origin(client: TestClient) -> None:
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "voice.start"})
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect(
            f"/ws?token={TOKEN}", headers={"Origin": "https://evil.example"}
        ) as ws,
    ):
        ws.send_json({"type": "voice.start"})


def test_voice_cannot_be_used_to_change_ai_or_cloud_settings(
    client: TestClient, auth: dict[str, str]
) -> None:
    with client.websocket_connect(f"/ws?token={TOKEN}", headers={"Origin": ORIGIN}) as ws:
        ws.receive_json()
        for key, value in (
            ("ai_mode", "auto"),
            ("allow_paid", True),
            ("monthly_budget_usd", 999),
            ("cloud_consent_at", "2026-01-01"),
            ("pinned_provider", "claude"),
        ):
            ws.send_json({"type": "voice.configure", "data": {"settings": {key: value}}})
            for _ in range(10):
                message = ws.receive_json()
                if message["type"] == "error":
                    break
            else:  # pragma: no cover
                raise AssertionError(f"{key} was accepted")
    settings = client.get("/api/settings", headers=auth).json()
    assert settings["ai_mode"] == "local_only" and settings["allow_paid"] is False
    assert settings["cloud_consent_at"] is None


def test_oversized_and_malformed_audio_is_handled_safely() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        # A block of 10 MB, an odd-length block, an empty block, then real speech.
        backend.script = [b"\x7f" * 10_000_000, b"\x01", b"", *speech_blocks(0.4)]
        stream = MicStream(backend, None, queue_blocks=5000)
        await stream.open()
        recorder = Recorder(stream, silence_ms=400, max_seconds=3, start_recording=True)
        rec = await recorder.record(CancelToken())
        await stream.close()
        assert stream.dropped == 1  # the 10 MB block was refused, nothing else was affected
        assert rec.speech_ms >= 300 and len(rec.pcm) < 3 * 32000 + 640
        assert pcm.rms(b"\x01") == 0.0 and pcm.rms(b"") == 0.0

        # Even a single oversized block that gets through can never exceed the length cap.
        huge = FakeAudioBackend()
        huge.script = [
            b"\x7f\x7f" * 400
        ]  # 800 B: allowed by the stream, but the cap below is 0.01 s
        stream2 = MicStream(huge, None)
        await stream2.open()
        capped = Recorder(stream2, silence_ms=300, max_seconds=3, start_recording=True)
        capped._max_bytes = 100
        rec2 = await capped.record(CancelToken())
        await stream2.close()
        assert rec2.reason == StopReason.MAX_DURATION and len(rec2.pcm) == 100

    run(scenario)


def test_speech_recognition_refuses_audio_beyond_the_limit(config: AppConfig) -> None:
    async def scenario() -> None:
        engine = FasterWhisperEngine(config, lambda name: (_ for _ in ()).throw(ImportError(name)))
        too_long = b"\x00\x00" * (16000 * (HARD_MAX_RECORD_S + 5))
        with pytest.raises(AudioTooLarge):
            await engine.transcribe(too_long, TranscribeRequest(model="small"), CancelToken())

    run(scenario)


def test_a_kept_recording_is_forgotten_when_voice_turns_off(config: AppConfig) -> None:
    from tests.conftest import MemoryKeyring
    from tests.test_orchestrator import Env
    from tests.test_voice_manager import Rig, heard, utterance
    from zoro.memory.settings_store import SettingsPatch

    async def scenario() -> None:
        rig = Rig(Env(config, MemoryKeyring()))
        await rig.start()
        rig.audio.script = utterance()
        rig.stt.results = [heard("")]  # nothing recognised, so the recording is kept for a retry
        rig.ptt()
        await rig.until_event("voice.transcription.failed")
        await rig.until_rest()
        assert rig.voice._last_pcm is not None  # in memory only
        off = rig.svc.settings.update(SettingsPatch(microphone_enabled=False))
        await rig.voice.apply_settings(off)
        assert rig.voice._last_pcm is None and rig.voice._pending is None
        assert isinstance(rig.stt, FakeStt)
        await rig.stop()

    run(scenario)
