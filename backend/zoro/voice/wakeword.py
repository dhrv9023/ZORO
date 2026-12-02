"""Wake-word detection ("Hey Zoro") with openWakeWord, running entirely on this PC.

IMPORTANT: ZORO ships no wake-word model. openWakeWord provides pre-trained phrases such as
"hey jarvis", but not "Hey Zoro". A custom model has to be trained (openWakeWord's synthetic-data
training notebook) and its `.onnx` file configured in Settings → Voice → Wake word. Until a valid
model is set, wake-word mode reports itself unavailable and push-to-talk keeps working. ZORO never
substitutes a different phrase.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from zoro.config import AppConfig
from zoro.voice.config import STT_SAMPLE_RATE, wakeword_dir
from zoro.voice.exceptions import ModelMissing, WakeWordUnavailable
from zoro.voice.models import EngineStatus

log = logging.getLogger(__name__)

FRAME_SAMPLES = 1280  # openWakeWord is fed 80 ms frames of 16 kHz audio
WAKE_INSTALL_HINT = (
    'Install the wake-word extra: backend\\.venv\\Scripts\\pip install -e ".[voice-wake]"'
)
MODEL_HELP = (
    "ZORO has no built-in 'Hey Zoro' model. Train one with openWakeWord's training notebook, "
    "then set its .onnx path in Settings → Voice → Wake word."
)
_FEATURE_MODELS = ("melspectrogram.onnx", "embedding_model.onnx")


def sensitivity_to_threshold(sensitivity: float) -> float:
    """0 (hard to trigger) .. 1 (easy to trigger) -> detection score threshold 0.9 .. 0.1."""
    return round(0.9 - 0.8 * min(1.0, max(0.0, sensitivity)), 3)


class FrameAggregator:
    """Collects capture blocks (20 ms) into the fixed frames the wake-word model needs."""

    def __init__(self, frame_samples: int = FRAME_SAMPLES) -> None:
        self._frame_bytes = frame_samples * 2
        self._buffer = bytearray()

    def add(self, block: bytes) -> list[bytes]:
        self._buffer += block
        frames = []
        while len(self._buffer) >= self._frame_bytes:
            frames.append(bytes(self._buffer[: self._frame_bytes]))
            del self._buffer[: self._frame_bytes]
        return frames

    def clear(self) -> None:
        self._buffer.clear()


class WakeWordGate:
    """Turns per-frame scores into at most one activation per cooldown.

    Two consecutive frames above the threshold are required (about 160 ms), so a single noisy
    frame cannot wake ZORO, and nothing re-triggers while the cooldown runs.
    """

    def __init__(
        self,
        threshold: float,
        cooldown_s: float,
        required_frames: int = 2,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.threshold = threshold
        self.cooldown_s = cooldown_s
        self._required = required_frames
        self._clock = clock
        self._run = 0
        self._quiet_until = 0.0

    def update(self, score: float) -> bool:
        if self._clock() < self._quiet_until:
            self._run = 0
            return False
        self._run = self._run + 1 if score >= self.threshold else 0
        if self._run >= self._required:
            self._run = 0
            self._quiet_until = self._clock() + self.cooldown_s
            return True
        return False

    def reset(self) -> None:
        self._run = 0


Loader = Callable[[str], Any]


def _default_loader(name: str) -> Any:
    return importlib.import_module(name)


class OpenWakeWordEngine:
    name = "openwakeword"
    frame_samples = FRAME_SAMPLES

    def __init__(self, config: AppConfig, loader: Loader | None = None) -> None:
        self._config = config
        self._load_module = loader or _default_loader
        self._custom_loader = loader is not None
        self._model: Any = None
        self._np: Any = None

    @property
    def models_folder(self) -> Path:
        return wakeword_dir(self._config)

    def _available(self) -> bool:
        if self._custom_loader:
            try:
                self._load_module("openwakeword")
            except ImportError:
                return False
            return True
        return importlib.util.find_spec("openwakeword") is not None  # no heavy import

    def _feature_models_present(self) -> bool:
        try:
            spec = importlib.util.find_spec("openwakeword") if not self._custom_loader else None
        except (ImportError, ValueError):
            return False
        if spec is None or not spec.submodule_search_locations:
            return self._custom_loader  # a test double supplies its own
        root = Path(next(iter(spec.submodule_search_locations))) / "resources" / "models"
        return all((root / name).is_file() for name in _FEATURE_MODELS)

    def status(self, model_path: str | None) -> EngineStatus:
        info: dict[str, Any] = {"model_path": model_path, "loaded": self._model is not None}
        if not model_path:
            return EngineStatus(
                engine=self.name,
                status="not_configured",
                detail="No 'Hey Zoro' wake-word model is set",
                hint=MODEL_HELP,
                info=info,
            )
        if not self._available():
            return EngineStatus(
                engine=self.name,
                status="unavailable",
                detail="openWakeWord is not installed",
                hint=WAKE_INSTALL_HINT,
                info=info,
            )
        if not Path(model_path).is_file():
            return EngineStatus(
                engine=self.name,
                status="model_missing",
                detail=f"The wake-word model file was not found: {model_path}",
                hint="Check the path in Settings → Voice → Wake word.",
                info=info,
            )
        if not self._feature_models_present():
            return EngineStatus(
                engine=self.name,
                status="model_missing",
                detail="openWakeWord's small feature models are not downloaded",
                hint="Run: backend\\.venv\\Scripts\\python -m zoro voice setup-wakeword",
                info=info,
            )
        return EngineStatus(
            engine=self.name,
            status="ok",
            detail="Wake-word model found (loaded when listening starts)",
            info=info,
        )

    def load(self, model_path: str) -> None:
        if not Path(model_path).is_file():
            raise ModelMissing(f"The wake-word model was not found: {model_path}", MODEL_HELP)
        try:
            owm = self._load_module("openwakeword.model")
            self._np = self._load_module("numpy")
        except ImportError as exc:
            raise WakeWordUnavailable(
                f"openWakeWord is not installed ({exc}).", WAKE_INSTALL_HINT
            ) from exc
        try:
            self._model = owm.Model(wakeword_models=[model_path], inference_framework="onnx")
        except Exception as exc:
            self._model = None
            raise WakeWordUnavailable(
                f"The wake-word model could not be loaded: {' '.join(str(exc).split())[:200]}",
                "The file may not be an openWakeWord model, or the feature models are missing "
                "(python -m zoro voice setup-wakeword).",
            ) from exc

    def process(self, frame: bytes) -> float:
        if self._model is None:
            raise WakeWordUnavailable("The wake-word model is not loaded.")
        audio = self._np.frombuffer(frame, dtype=self._np.int16)
        scores = self._model.predict(audio)
        return float(max(scores.values(), default=0.0)) if scores else 0.0

    def reset(self) -> None:
        if self._model is not None and hasattr(self._model, "reset"):
            self._model.reset()

    def unload(self) -> None:
        self._model = None


def download_feature_models() -> str:
    """`python -m zoro voice setup-wakeword`: fetches openWakeWord's small feature models."""
    utils = importlib.import_module("openwakeword.utils")
    utils.download_models()
    return "openWakeWord feature models are installed."


__all__ = [
    "FRAME_SAMPLES",
    "STT_SAMPLE_RATE",
    "FrameAggregator",
    "OpenWakeWordEngine",
    "WakeWordGate",
    "download_feature_models",
    "sensitivity_to_threshold",
]
