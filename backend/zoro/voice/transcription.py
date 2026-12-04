"""Speech to text with faster-whisper, plus the model store and the consent-gated downloader.

Nothing is downloaded or loaded at startup. A model is loaded the first time something is
transcribed, and only if it is already on disk. Downloads happen only when the user asks.

Device policy: "auto" tries the GPU when CTranslate2 reports one and falls back to the CPU
(int8) when loading or the first run fails, recording why. A GPU being present is never taken as
proof that CUDA works.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import importlib
import importlib.util
import json
import logging
import os
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from zoro.config import AppConfig
from zoro.memory.settings_store import UserSettings
from zoro.voice.cancel import CancelToken
from zoro.voice.config import (
    BYTES_PER_SAMPLE,
    HARD_MAX_RECORD_S,
    HINGLISH_PROMPT,
    STT_MODELS,
    STT_SAMPLE_RATE,
    stt_models_dir,
)
from zoro.voice.exceptions import (
    AudioTooLarge,
    Cancelled,
    EngineUnavailable,
    GpuOutOfMemory,
    ModelDownloadFailed,
    ModelMissing,
    TranscriptionFailed,
    VoiceError,
)
from zoro.voice.interfaces import PartialCallback
from zoro.voice.models import EngineStatus, TranscribeRequest, Transcript

log = logging.getLogger(__name__)

STT_INSTALL_HINT = (
    'Install the speech extra: backend\\.venv\\Scripts\\pip install -e ".[voice-stt]"'
)
BEAM_SIZE = {"fast": 1, "balanced": 3, "accurate": 5}
LOW_LOGPROB = -1.0  # mean segment log-probability below this is flagged as low confidence
NO_SPEECH_DROP = 0.8  # segments this likely to be silence are discarded
NO_SPEECH_LOW = 0.6
AUTO_LANGUAGES = ("en", "hi")  # what "automatic" may choose between


# --- settings -> request -------------------------------------------------------------------------


def language_plan(settings: UserSettings) -> tuple[str | None, str | None]:
    """(whisper language, initial prompt) for the user's language preference.

    Hinglish has no Whisper language code. The best available approach is to decode as Hindi
    with a Roman-script prompt, which biases output towards Latin letters. That bias is an
    assumption to verify on real Hinglish speech; the raw transcript is always kept as heard.
    """
    choice = settings.language if settings.voice_language == "inherit" else settings.voice_language
    if choice == "en":
        return "en", None
    if choice == "hi":
        return "hi", None
    if choice == "hinglish":
        return "hi", HINGLISH_PROMPT
    return None, None


def build_request(settings: UserSettings) -> TranscribeRequest:
    language, prompt = language_plan(settings)
    return TranscribeRequest(
        model=settings.voice_stt_model,
        device=settings.voice_stt_device,
        compute=settings.voice_stt_compute,
        quality=settings.voice_stt_quality,
        language=language,
        prompt=prompt,
    )


# --- model store ---------------------------------------------------------------------------------

_REQUIRED = ("model.bin", "config.json")
# Written after a completed download: the size of every file, so later truncation is noticed.
_MANIFEST = "zoro-manifest.json"


class ModelStatus(BaseModel):
    size: str
    repo: str
    downloaded: bool
    installed_mb: float | None  # measured on disk; None when not downloaded
    approx_download_mb: int  # documentation figures, not measured here
    approx_vram_mb: int
    approx_ram_mb: int
    note: str
    selected: bool


def model_dir(config: AppConfig, size: str) -> Path:
    return stt_models_dir(config) / size


def folder_problem(folder: Path) -> str | None:
    """Why this folder is not a usable model, or None if it looks complete."""
    for name in _REQUIRED:
        path = folder / name
        if not path.is_file():
            return f"{name} is missing"
        if path.stat().st_size == 0:
            return f"{name} is empty"
    try:
        json.loads((folder / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "config.json is damaged"
    manifest = folder / _MANIFEST
    if manifest.is_file():
        try:
            expected = dict(json.loads(manifest.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return f"{_MANIFEST} is damaged"
        for name, size in expected.items():
            path = folder / name
            if not path.is_file() or path.stat().st_size != size:
                return f"{name} is incomplete or was changed"
    return None


def write_manifest(folder: Path) -> None:
    files = (p for p in folder.iterdir() if p.is_file() and p.name != _MANIFEST)
    sizes = {p.name: p.stat().st_size for p in files}
    (folder / _MANIFEST).write_text(json.dumps(sizes), encoding="utf-8")


def is_downloaded(config: AppConfig, size: str) -> bool:
    folder = model_dir(config, size)
    return folder.is_dir() and folder_problem(folder) is None


def folder_size_bytes(folder: Path) -> int:
    total = 0
    if folder.exists():
        for path in folder.rglob("*"):
            with contextlib.suppress(OSError):
                if path.is_file():
                    total += path.stat().st_size
    return total


def catalog(config: AppConfig, selected: str) -> list[ModelStatus]:
    out = []
    for size, info in STT_MODELS.items():
        done = is_downloaded(config, size)
        out.append(
            ModelStatus(
                size=size,
                repo=info.repo,
                downloaded=done,
                installed_mb=round(folder_size_bytes(model_dir(config, size)) / 1e6, 1)
                if done
                else None,
                approx_download_mb=info.approx_download_mb,
                approx_vram_mb=info.approx_vram_mb,
                approx_ram_mb=info.approx_ram_mb,
                note=info.note,
                selected=size == selected,
            )
        )
    return out


Downloader = Callable[[str, Path], None]
ProgressCallback = Callable[[int, int], None]  # bytes on disk so far, approximate total


def _hf_download(size: str, target: Path) -> None:
    try:
        utils = importlib.import_module("faster_whisper.utils")
    except ImportError as exc:
        raise EngineUnavailable(
            f"faster-whisper is not installed ({exc}).", STT_INSTALL_HINT
        ) from exc
    utils.download_model(size, output_dir=str(target))


class ModelDownloader:
    """Downloads one model at a time into `<size>.partial`, then renames it into place.

    A partial folder is kept after a failure so a retry resumes instead of starting over; it is
    never treated as an installed model.
    """

    def __init__(self, config: AppConfig, downloader: Downloader | None = None) -> None:
        self._config = config
        self._download = downloader or _hf_download
        self.active: str | None = None

    def _released(self, task: asyncio.Future[Any]) -> None:
        self.active = None
        if not task.cancelled():
            task.exception()  # mark retrieved; the awaiting caller reports it

    async def download(
        self, size: str, cancel: CancelToken, on_progress: ProgressCallback | None = None
    ) -> Path:
        if size not in STT_MODELS:
            raise ModelDownloadFailed(f"Unknown model size {size!r}")
        if self.active is not None:
            raise ModelDownloadFailed(f"The {self.active} model is already downloading")
        final = model_dir(self._config, size)
        if is_downloaded(self._config, size):
            return final  # nothing to do: never fetch a complete model again
        partial = final.with_name(size + ".partial")
        approx_total = STT_MODELS[size].approx_download_mb * 1_000_000
        partial.parent.mkdir(parents=True, exist_ok=True)
        self.active = size
        task = asyncio.ensure_future(asyncio.to_thread(self._download, size, partial))
        task.add_done_callback(self._released)
        try:
            while not task.done():
                if cancel.cancelled:
                    # The worker thread cannot be interrupted; it keeps `active` set until it ends,
                    # and the partial folder stays so a retry can resume.
                    raise Cancelled("Download cancelled")
                if on_progress is not None:
                    on_progress(folder_size_bytes(partial), approx_total)
                await asyncio.wait({task}, timeout=0.5)
            await task
        except VoiceError:
            raise
        except Exception as exc:
            log.warning("Model download failed: %s", type(exc).__name__)
            raise ModelDownloadFailed(
                f"Downloading the {size} model failed: {exc}",
                "Check the internet connection and retry; the download resumes where it stopped.",
            ) from exc
        problem = folder_problem(partial)
        if problem is not None:
            raise ModelDownloadFailed(
                f"The {size} download finished but {problem}; retry the download."
            )
        write_manifest(partial)
        if final.exists():
            shutil.rmtree(final)
        partial.rename(final)
        if on_progress is not None:
            size_now = folder_size_bytes(final)
            on_progress(size_now, size_now)
        return final


# --- faster-whisper engine -----------------------------------------------------------------------

Loader = Callable[[str], Any]


def _default_loader(name: str) -> Any:
    return importlib.import_module(name)


def add_cuda_library_dirs() -> list[str]:
    """Put NVIDIA's pip-installed cuBLAS/cuDNN DLL folders on PATH (Windows).

    `nvidia-cublas-cu12` and `nvidia-cudnn-cu12` install DLLs where Windows does not look.
    CTranslate2 loads them by name when it first runs on the GPU, so PATH has to include them.
    """
    if sys.platform != "win32":
        return []
    spec = importlib.util.find_spec("nvidia")
    if spec is None or not spec.submodule_search_locations:
        return []
    found = [
        str(folder)
        for root in spec.submodule_search_locations
        for folder in sorted(Path(root).glob("*/bin"))
        if any(folder.glob("*.dll"))
    ]
    current = os.environ.get("PATH", "").split(os.pathsep)
    missing = [f for f in found if f not in current]
    if missing:
        os.environ["PATH"] = os.pathsep.join([*missing, *current])
    return found


def _is_gpu_runtime_problem(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "cuda",
            "cudnn",
            "cublas",
            "out of memory",
            "no kernel image",
            "driver",
            "gpu",
        )
    )


def _short(exc: BaseException) -> str:
    text = " ".join(str(exc).split())
    return text[:200] if text else type(exc).__name__


class FasterWhisperEngine:
    name = "faster-whisper"

    def __init__(self, config: AppConfig, loader: Loader | None = None) -> None:
        self._config = config
        self._load_module = loader or _default_loader
        self._custom_loader = loader is not None
        self._lock = asyncio.Lock()  # one model, one transcription at a time (4 GB of VRAM)
        self._model: Any = None
        self._key: tuple[str, str, str] | None = None
        self._device: str | None = None
        self._cuda_count: int | None = None
        self._gpu_broken_for: str | None = None  # the device preference that failed on the GPU
        self.last_fallback: str | None = None

    # --- status ---------------------------------------------------------------------------

    def _module_available(self) -> bool:
        if self._custom_loader:
            try:
                self._load_module("faster_whisper")
            except ImportError:
                return False
            return True
        return importlib.util.find_spec("faster_whisper") is not None  # no heavy import

    def cuda_device_count(self) -> int:
        if self._cuda_count is None:
            try:
                self._cuda_count = int(self._load_module("ctranslate2").get_cuda_device_count())
            except Exception:  # missing package, driver problem, anything: treat as no GPU
                self._cuda_count = 0
        return self._cuda_count

    def planned_device(self, preference: str) -> str:
        if preference == "cpu" or preference == self._gpu_broken_for:
            return "cpu"
        return "cuda" if self.cuda_device_count() > 0 else "cpu"

    def status(self, request: TranscribeRequest) -> EngineStatus:
        info: dict[str, Any] = {
            "model": request.model,
            "device_preference": request.device,
            "loaded": self._model is not None,
            "loaded_device": self._device,
            "fallback_reason": self.last_fallback,
        }
        if not self._module_available():
            return EngineStatus(
                engine=self.name,
                status="unavailable",
                detail="faster-whisper is not installed",
                hint=STT_INSTALL_HINT,
                info=info,
            )
        info["planned_device"] = self.planned_device(request.device)
        if not is_downloaded(self._config, request.model):
            size = STT_MODELS[request.model].approx_download_mb
            folder = model_dir(self._config, request.model)
            problem = folder_problem(folder) if folder.is_dir() else None
            return EngineStatus(
                engine=self.name,
                status="model_missing",
                detail=(
                    f"The '{request.model}' speech model is damaged: {problem}"
                    if problem
                    else f"The '{request.model}' speech model is not downloaded (about {size} MB)"
                ),
                hint="Settings → Voice → Speech recognition → Download model",
                info=info,
            )
        degraded = self.last_fallback is not None
        return EngineStatus(
            engine=self.name,
            status="degraded" if degraded else "ok",
            detail=(
                f"Running on CPU: {self.last_fallback}"
                if degraded
                else f"'{request.model}' ready ({info['planned_device']})"
            ),
            info=info,
        )

    # --- loading --------------------------------------------------------------------------

    def _compute(self, device: str, requested: str) -> str:
        if device == "cuda":
            return "int8_float16" if requested == "auto" else requested
        return "int8" if requested in ("auto", "float16", "int8_float16") else requested

    def _load(self, request: TranscribeRequest, force_cpu: bool = False) -> tuple[Any, str]:
        fw = self._load_module("faster_whisper")
        path = model_dir(self._config, request.model)
        order = (
            ["cpu"]
            if (force_cpu or request.device == "cpu")
            else [self.planned_device(request.device)]
        )
        if order == ["cuda"]:
            order.append("cpu")
        self.last_fallback = None if request.device == "cpu" else self.last_fallback
        if "cuda" in order and not self._custom_loader:
            add_cuda_library_dirs()
        for device in order:
            compute = self._compute(device, request.compute)
            try:
                model = fw.WhisperModel(
                    str(path), device=device, compute_type=compute, local_files_only=True
                )
            except Exception as exc:
                if device == "cuda" and _is_gpu_runtime_problem(exc):
                    self.last_fallback = _gpu_reason(exc)
                    self._gpu_broken_for = request.device
                    log.warning(
                        "Whisper could not start on the GPU (%s); using the CPU", _short(exc)
                    )
                    continue
                raise TranscriptionFailed(
                    f"The speech model could not be loaded: {_short(exc)}",
                    "If the model files are damaged, delete its folder and download it again.",
                ) from exc
            log.info("Whisper '%s' loaded on %s (%s)", request.model, device, compute)
            return model, device
        raise TranscriptionFailed("The speech model could not be loaded on the CPU either.")

    def _key_for(self, request: TranscribeRequest, force_cpu: bool) -> tuple[str, str, str]:
        broken = request.device == self._gpu_broken_for
        return (request.model, "cpu" if (force_cpu or broken) else request.device, request.compute)

    async def _ensure(self, request: TranscribeRequest, force_cpu: bool = False) -> tuple[Any, str]:
        if self._model is not None and self._key == self._key_for(request, force_cpu):
            return self._model, self._device or "cpu"
        await self._drop()
        if not self._module_available():
            raise EngineUnavailable("faster-whisper is not installed.", STT_INSTALL_HINT)
        if not is_downloaded(self._config, request.model):
            raise ModelMissing(
                f"The '{request.model}' speech model is not downloaded.",
                "Settings → Voice → Speech recognition → Download model",
            )
        model, device = await asyncio.to_thread(self._load, request, force_cpu)
        # Computed after loading: a GPU failure during the load changes what was actually used.
        self._model, self._device, self._key = model, device, self._key_for(request, force_cpu)
        return model, device

    async def _drop(self) -> None:
        self._model = None
        self._device = None
        self._key = None
        gc.collect()

    async def unload(self) -> None:
        async with self._lock:
            await self._drop()

    # --- transcription --------------------------------------------------------------------

    async def transcribe(
        self,
        pcm: bytes,
        request: TranscribeRequest,
        cancel: CancelToken,
        on_partial: PartialCallback | None = None,
    ) -> Transcript:
        limit = (HARD_MAX_RECORD_S + 1) * STT_SAMPLE_RATE * BYTES_PER_SAMPLE
        if len(pcm) > limit:
            raise AudioTooLarge(
                f"That recording is too long to transcribe ({len(pcm) // 1000} KB; the limit is "
                f"{limit // 1000} KB)."
            )
        async with self._lock:
            started = time.perf_counter()
            force_cpu = False
            while True:
                model, device = await self._ensure(request, force_cpu)
                try:
                    result = await asyncio.to_thread(
                        self._run, model, pcm, request, cancel, on_partial
                    )
                except Cancelled:
                    raise
                except VoiceError:
                    raise
                except Exception as exc:
                    if device == "cuda" and not force_cpu and _is_gpu_runtime_problem(exc):
                        self.last_fallback = _gpu_reason(exc)
                        self._gpu_broken_for = request.device
                        log.warning(
                            "Whisper failed on the GPU (%s); retrying on the CPU", _short(exc)
                        )
                        await self._drop()
                        force_cpu = True
                        continue
                    if "out of memory" in str(exc).lower():
                        raise GpuOutOfMemory("The speech model ran out of memory.") from exc
                    raise TranscriptionFailed(f"Transcription failed: {_short(exc)}") from exc
                result.device = device
                result.model = request.model
                result.fallback_reason = self.last_fallback if device == "cpu" else None
                result.elapsed_s = time.perf_counter() - started
                return result

    def _run(
        self,
        model: Any,
        pcm: bytes,
        request: TranscribeRequest,
        cancel: CancelToken,
        on_partial: PartialCallback | None,
    ) -> Transcript:
        np = self._load_module("numpy")
        audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        cancel.check()

        def decode(language: str | None) -> tuple[Any, Any]:
            segments, info = model.transcribe(
                audio,
                language=language,
                initial_prompt=request.prompt,
                beam_size=BEAM_SIZE[request.quality],
                vad_filter=True,
                condition_on_previous_text=False,
            )
            return segments, info

        segments, info = decode(request.language)
        # ZORO's speech languages are English, Hindi and Hinglish. Short or mixed speech is often
        # detected as something else (Urdu for Hindi; Indonesian was seen for live Hinglish), which
        # writes nonsense. Segments are decoded lazily, so choosing again here costs little.
        detected = info
        if request.language is None and getattr(info, "language", None) not in AUTO_LANGUAGES:
            segments, info = decode(_closest_language(info))
        texts: list[str] = []
        logprobs: list[float] = []
        no_speech: list[float] = []
        for segment in segments:  # lazy generator: decoding happens while iterating
            cancel.check()
            if getattr(segment, "no_speech_prob", 0.0) > NO_SPEECH_DROP:
                continue
            text = str(segment.text).strip()
            if not text:
                continue
            texts.append(text)
            logprobs.append(float(getattr(segment, "avg_logprob", 0.0)))
            no_speech.append(float(getattr(segment, "no_speech_prob", 0.0)))
            if on_partial is not None:
                on_partial(" ".join(texts))
        mean_logprob = sum(logprobs) / len(logprobs) if logprobs else None
        mean_no_speech = sum(no_speech) / len(no_speech) if no_speech else None
        low = bool(texts) and (
            (mean_logprob is not None and mean_logprob < LOW_LOGPROB)
            or (mean_no_speech is not None and mean_no_speech > NO_SPEECH_LOW)
        )
        return Transcript(
            text=" ".join(texts),
            language=getattr(info, "language", None),
            # Detection's own certainty: a forced second reading would report a misleading 1.0.
            language_probability=_opt_float(getattr(detected, "language_probability", None)),
            duration_s=float(getattr(info, "duration", 0.0) or 0.0),
            avg_logprob=mean_logprob,
            no_speech_prob=mean_no_speech,
            low_confidence=low,
        )


def _closest_language(info: Any) -> str:
    """English or Hindi, whichever Whisper's detection scored higher (Urdu counts as Hindi)."""
    if getattr(info, "language", None) == "ur":
        return "hi"
    scores = dict(getattr(info, "all_language_probs", None) or [])
    return "en" if scores.get("en", 0.0) > scores.get("hi", 0.0) + scores.get("ur", 0.0) else "hi"


def _opt_float(value: Any) -> float | None:
    return None if value is None else float(value)


def _gpu_reason(exc: BaseException) -> str:
    text = str(exc).lower()
    if "out of memory" in text:
        return "the GPU ran out of memory (another program, such as Ollama, may be using it)"
    if "cudnn" in text or "cublas" in text:
        return (
            "the CUDA libraries (cuBLAS/cuDNN) were not found; "
            "install nvidia-cublas-cu12 and nvidia-cudnn-cu12 to use the GPU"
        )
    return f"CUDA could not be used ({_short(exc)})"
