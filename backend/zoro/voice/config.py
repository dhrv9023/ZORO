"""Voice constants and the speech-recognition model catalog."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from zoro.config import AppConfig

STT_SAMPLE_RATE = 16_000  # Whisper models take 16 kHz mono 16-bit audio
BYTES_PER_SAMPLE = 2
FRAME_MS = 20  # capture block length
HARD_MAX_RECORD_S = (
    120  # absolute cap regardless of settings: bounds memory (about 3.8 MB at 16 kHz)
)
LEVEL_EMIT_HZ = 15.0  # how often `voice.level` is published
LAST_RECORDING_TTL_S = 120.0  # a kept recording (for "retry") is dropped after this long
# A peak this low (about six steps of 16-bit audio) is not a quiet room but a muted or blocked
# microphone: measured on the target laptop, a muted input delivers samples within +/-2.
SILENT_PEAK = 0.0002
MIN_SPEECH_MS = 250  # less than this of speech is treated as noise, not an utterance
MAX_SENTENCE_CHARS = 300
MIN_SENTENCE_CHARS = 12
DEFAULT_ENGLISH_VOICE = "en_US-ljspeech-medium"  # used when installed and no voice was chosen


@dataclass(frozen=True)
class SttModelInfo:
    size: str
    repo: str
    # Approximate figures from the CTranslate2 / faster-whisper documentation. They have NOT been
    # measured on the target PC; the UI labels them as estimates.
    approx_download_mb: int
    approx_vram_mb: int
    approx_ram_mb: int
    note: str


STT_MODELS: dict[str, SttModelInfo] = {
    "tiny": SttModelInfo(
        "tiny",
        "Systran/faster-whisper-tiny",
        75,
        400,
        300,
        "Fastest, least accurate. Hindi and Hinglish are noticeably worse.",
    ),
    "base": SttModelInfo(
        "base",
        "Systran/faster-whisper-base",
        145,
        500,
        400,
        "Good for short English commands on CPU.",
    ),
    "small": SttModelInfo(
        "small",
        "Systran/faster-whisper-small",
        485,
        1000,
        900,
        "Recommended balance. Fits in 4 GB of VRAM next to a 3B Ollama model.",
    ),
    "medium": SttModelInfo(
        "medium",
        "Systran/faster-whisper-medium",
        1530,
        2000,
        2000,
        "Best accuracy here. Needs about 2 GB of VRAM, so unload Ollama first.",
    ),
}

STT_FILES = ("config.json", "model.bin", "tokenizer.json", "vocabulary.json")

HINGLISH_PROMPT = (
    "Aaj weather kaisa hai? Zoro, Chrome kholo aur mujhe kal subah 9 baje remind karna."
)


def models_dir(config: AppConfig) -> Path:
    return config.data_dir / "models"


def stt_models_dir(config: AppConfig) -> Path:
    return models_dir(config) / "whisper"


def voices_dir(config: AppConfig) -> Path:
    return config.data_dir / "voices"


def wakeword_dir(config: AppConfig) -> Path:
    return models_dir(config) / "wakeword"
