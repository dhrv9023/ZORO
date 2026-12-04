"""Text to speech with Piper (local, ONNX, runs on the CPU).

Voices are discovered from the files actually present in the voices folder
(`%LOCALAPPDATA%\\ZORO\\voices`): a voice is a `<name>.onnx` model plus its `<name>.onnx.json`
config, which declares the language and sample rate. ZORO never lists a voice that is not there
and never downloads one by itself.

Licensing: the `piper-tts` package (OHF-Voice/piper1-gpl, version 1.3 and later) is GPL-3.0 and
each voice has its own licence (see its MODEL_CARD). Keep that in mind before redistributing.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import importlib.util
import json
import logging
import re
import threading
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

from zoro.config import AppConfig
from zoro.voice.cancel import CancelToken
from zoro.voice.config import voices_dir
from zoro.voice.exceptions import (
    Cancelled,
    EngineUnavailable,
    SynthesisFailed,
    VoiceError,
    VoiceNotFound,
)
from zoro.voice.interfaces import AudioChunk
from zoro.voice.models import EngineStatus, VoiceInfo

log = logging.getLogger(__name__)

TTS_INSTALL_HINT = (
    'Install the speech-output extra: backend\\.venv\\Scripts\\pip install -e ".[voice-tts]"'
)
_VOICE_ID = re.compile(r"^[A-Za-z0-9._\-]{1,120}$")
_END = object()

Loader = Callable[[str], Any]


def _default_loader(name: str) -> Any:
    return importlib.import_module(name)


class PiperEngine:
    name = "piper"

    def __init__(
        self, config: AppConfig, loader: Loader | None = None, max_loaded: int = 2
    ) -> None:
        self._config = config
        self._load_module = loader or _default_loader
        self._custom_loader = loader is not None
        self._max_loaded = max_loaded
        self._loaded: OrderedDict[str, Any] = OrderedDict()
        self._load_lock = asyncio.Lock()

    @property
    def folder(self) -> Path:
        return voices_dir(self._config)

    # --- discovery ------------------------------------------------------------------------

    def _scan(self) -> tuple[dict[str, tuple[VoiceInfo, Path]], list[str]]:
        found: dict[str, tuple[VoiceInfo, Path]] = {}
        skipped: list[str] = []
        folder = self.folder
        if not folder.is_dir():
            return found, skipped
        for model in sorted(folder.glob("*.onnx")):
            config_path = model.with_name(model.name + ".json")
            voice_id = model.stem
            if not _VOICE_ID.match(voice_id):
                skipped.append(f"{model.name}: unsupported file name")
                continue
            if model.stat().st_size == 0:
                skipped.append(f"{model.name}: the voice model file is empty; download it again")
                continue
            try:
                data = json.loads(config_path.read_text(encoding="utf-8"))
                code = str(data.get("language", {}).get("code") or "")
                family = str(data.get("language", {}).get("family") or code.split("_")[0]).lower()
                audio = data["audio"]
                rate = int(audio["sample_rate"])
                quality = audio.get("quality")
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                skipped.append(f"{model.name}: missing or unreadable {config_path.name}")
                continue
            if not family:
                skipped.append(f"{model.name}: the config does not declare a language")
                continue
            parts = voice_id.split("-")
            label = " ".join(parts[1:-1]).replace("_", " ").title() if len(parts) >= 3 else voice_id
            info = VoiceInfo(
                id=voice_id,
                name=f"{label} ({code or family}" + (f", {quality})" if quality else ")"),
                language=code or family,
                language_code=family,
                quality=str(quality) if quality else None,
                sample_rate=rate,
                engine=self.name,
            )
            found[voice_id] = (info, model)
        return found, skipped

    def voices(self) -> list[VoiceInfo]:
        return [info for info, _ in self._scan()[0].values()]

    def _piper_available(self) -> bool:
        if self._custom_loader:
            try:
                self._load_module("piper")
            except ImportError:
                return False
            return True
        return importlib.util.find_spec("piper") is not None  # no heavy import

    def status(self) -> EngineStatus:
        found, skipped = self._scan()
        info: dict[str, Any] = {
            "voices_dir": str(self.folder),
            "voices": len(found),
            "languages": sorted({v.language_code for v, _ in found.values()}),
            "skipped": skipped,
        }
        if not self._piper_available():
            return EngineStatus(
                engine=self.name,
                status="unavailable",
                detail="Piper is not installed",
                hint=TTS_INSTALL_HINT,
                info=info,
            )
        if not found:
            return EngineStatus(
                engine=self.name,
                status="model_missing",
                detail="No speech voices are installed",
                hint=(
                    f"Put a Piper voice (both the .onnx and .onnx.json files) in {self.folder}. "
                    "Voices: https://huggingface.co/rhasspy/piper-voices"
                ),
                info=info,
            )
        languages = ", ".join(info["languages"])
        return EngineStatus(
            engine=self.name,
            status="ok",
            detail=f"{len(found)} voice(s) installed ({languages})",
            info=info,
        )

    # --- synthesis ------------------------------------------------------------------------

    async def _voice(self, voice_id: str, path: Path) -> Any:
        async with self._load_lock:
            cached = self._loaded.get(voice_id)
            if cached is not None:
                self._loaded.move_to_end(voice_id)
                return cached
            try:
                piper = self._load_module("piper")
            except ImportError as exc:
                raise EngineUnavailable(
                    f"Piper is not installed ({exc}).", TTS_INSTALL_HINT
                ) from exc
            try:
                voice = await asyncio.to_thread(piper.PiperVoice.load, str(path))
            except Exception as exc:
                raise SynthesisFailed(
                    f"The voice '{voice_id}' could not be loaded: {_short(exc)}",
                    "The voice files may be incomplete; download its .onnx and .onnx.json again.",
                ) from exc
            self._loaded[voice_id] = voice
            while len(self._loaded) > self._max_loaded:
                self._loaded.popitem(last=False)
            return voice

    def _chunks(self, voice: Any, text: str, speed: float) -> Iterator[AudioChunk]:
        piper = self._load_module("piper")
        base = float(getattr(getattr(voice, "config", None), "length_scale", 1.0) or 1.0)
        length_scale = base / max(0.1, speed)
        config_cls = getattr(piper, "SynthesisConfig", None)
        if config_cls is not None:  # piper-tts 1.3 and later
            for chunk in voice.synthesize(text, syn_config=config_cls(length_scale=length_scale)):
                yield AudioChunk(bytes(chunk.audio_int16_bytes), int(chunk.sample_rate))
        elif hasattr(voice, "synthesize_stream_raw"):  # piper-tts 1.2
            rate = int(voice.config.sample_rate)
            for raw in voice.synthesize_stream_raw(text, length_scale=length_scale):
                yield AudioChunk(bytes(raw), rate)
        else:
            raise SynthesisFailed(
                "This version of Piper is not supported by ZORO.", TTS_INSTALL_HINT
            )

    async def synthesize(
        self, text: str, voice_id: str, speed: float, cancel: CancelToken
    ) -> AsyncIterator[AudioChunk]:
        found, _ = self._scan()
        if voice_id not in found:
            raise VoiceNotFound(
                f"The voice '{voice_id}' is not installed.",
                f"Choose another voice in Settings → Voice, or add it to {self.folder}.",
            )
        voice = await self._voice(voice_id, found[voice_id][1])
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[object] = asyncio.Queue(maxsize=4)
        stop = threading.Event()

        def put(item: object) -> None:
            asyncio.run_coroutine_threadsafe(queue.put(item), loop).result()

        def worker() -> None:
            try:
                for chunk in self._chunks(voice, text, speed):
                    if stop.is_set() or cancel.cancelled:
                        break
                    put(chunk)
            except BaseException as exc:
                with contextlib.suppress(BaseException):
                    put(exc)
            finally:
                with contextlib.suppress(BaseException):
                    put(_END)

        task = asyncio.ensure_future(asyncio.to_thread(worker))
        try:
            while True:
                item = await queue.get()
                if item is _END:
                    break
                if isinstance(item, VoiceError):
                    raise item
                if isinstance(item, BaseException):
                    raise SynthesisFailed(f"Speech synthesis failed: {_short(item)}") from item
                if cancel.cancelled:
                    raise Cancelled(cancel.reason or "cancelled")
                assert isinstance(item, AudioChunk)
                yield item
            if cancel.cancelled:  # the worker stopped early because of it
                raise Cancelled(cancel.reason or "cancelled")
        finally:
            stop.set()
            while not queue.empty():  # unblock the worker if it is waiting for room
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(Exception):  # not CancelledError: cancellation must propagate
                await asyncio.shield(task)

    async def unload(self) -> None:
        async with self._load_lock:
            self._loaded.clear()


def _short(exc: BaseException) -> str:
    text = " ".join(str(exc).split())
    return text[:200] if text else type(exc).__name__
