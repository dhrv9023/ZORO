from __future__ import annotations

import json
import logging
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
)

from zoro.intelligence.catalog import (
    DEFAULT_DEEP_ORDER,
    DEFAULT_FAST_ORDER,
    CloudProviderId,
    ProviderId,
)
from zoro.memory.database import Database

log = logging.getLogger(__name__)

Language = Literal["auto", "en", "hi", "hinglish"]
AiMode = Literal["local_only", "hybrid", "auto", "cloud_preferred", "pinned"]
# No setting can raise the monthly cloud limit above this.
HARD_LIMIT_INR = 200.0
ModelName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:/@\-]{1,120}$")]

# Phase 3: voice
VoiceMode = Literal["push_to_talk", "continuous", "wake_word"]
VoiceLanguage = Literal["inherit", "auto", "en", "hi", "hinglish"]
SttModelSize = Literal["tiny", "base", "small", "medium"]
SttDevice = Literal["auto", "cpu", "cuda"]
SttCompute = Literal["auto", "int8", "int8_float16", "float16"]
SttQuality = Literal["fast", "balanced", "accurate"]
VadSensitivity = Literal["low", "medium", "high"]
CaptureRate = Literal[16000, 32000, 48000]
# A device is stored by name: PortAudio indices change when devices are plugged in or removed.
DeviceName = Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=r"^[^\x00-\x1f]+$")]
VoiceId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._\-]{1,120}$")]
EngineId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_\-]{1,32}$")]
Shortcut = Annotated[
    str,
    StringConstraints(pattern=r"^(?:(?:Ctrl|Alt|Shift|Meta)\+){0,3}(?:Space|F(?:[1-9]|1[0-2])|[A-Za-z0-9])$"),
]
ModelPath = Annotated[str, StringConstraints(min_length=1, max_length=500, pattern=r"^[^\x00-\x1f]+\.onnx$")]

# Settings the user may not change through PATCH /api/settings.
INTERNAL_KEYS = frozenset({"cloud_consent_at"})

VOICE_SETTING_KEYS = (
    "microphone_enabled",
    "wake_word_on_startup",
    "voice_mode",
    "voice_input_device",
    "voice_output_device",
    "voice_ptt_shortcut",
    "voice_language",
    "voice_stt_model",
    "voice_stt_device",
    "voice_stt_compute",
    "voice_stt_quality",
    "voice_capture_rate",
    "voice_silence_ms",
    "voice_max_record_s",
    "voice_vad_sensitivity",
    "voice_conversation_timeout_s",
    "voice_barge_in",
    "voice_auto_send",
    "voice_speak_typed",
    "voice_tts_engine",
    "voice_tts_voice",
    "voice_hinglish_voice",
    "voice_tts_speed",
    "voice_volume",
    "voice_wake_model_path",
    "voice_wake_sensitivity",
    "voice_wake_cooldown_s",
)


def _check_order(value: list[CloudProviderId]) -> list[CloudProviderId]:
    if len(set(value)) != len(value):
        raise ValueError("provider order contains duplicates")
    return value


class UserSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Language = "auto"
    start_minimised: bool = False
    wake_word_on_startup: bool = False
    microphone_enabled: bool = False
    reduce_motion: bool = False

    # Phase 2: AI
    ai_mode: AiMode = "local_only"
    cloud_consent_at: str | None = None
    allow_paid: bool = False
    monthly_budget_usd: float = Field(default=5.0, ge=0, le=1000)
    monthly_budget_inr: float = Field(default=150.0, ge=0, le=HARD_LIMIT_INR)
    usd_inr_rate: float = Field(default=100.0, ge=80, le=200)  # budget.py adds a margin on top
    local_model: ModelName = "qwen2.5:3b"
    fast_order: list[CloudProviderId] = Field(default_factory=lambda: list(DEFAULT_FAST_ORDER))
    deep_order: list[CloudProviderId] = Field(default_factory=lambda: list(DEFAULT_DEEP_ORDER))
    pinned_provider: ProviderId | None = None
    pinned_model: ModelName | None = None
    history_retention_days: int = Field(default=90, ge=1, le=3650)

    # Phase 3: voice. `microphone_enabled` is the master switch and the user's explicit consent
    # to open the microphone; nothing listens while it is off.
    voice_mode: VoiceMode = "push_to_talk"
    voice_input_device: DeviceName | None = None
    voice_output_device: DeviceName | None = None
    voice_ptt_shortcut: Shortcut = "Ctrl+Shift+Space"
    voice_language: VoiceLanguage = "inherit"
    voice_stt_model: SttModelSize = "small"
    voice_stt_device: SttDevice = "auto"
    voice_stt_compute: SttCompute = "auto"
    voice_stt_quality: SttQuality = "balanced"
    voice_capture_rate: CaptureRate = 16000
    voice_silence_ms: int = Field(default=900, ge=300, le=5000)
    voice_max_record_s: int = Field(default=30, ge=3, le=120)
    voice_vad_sensitivity: VadSensitivity = "medium"
    voice_conversation_timeout_s: int = Field(default=30, ge=5, le=300)
    voice_barge_in: bool = False
    voice_auto_send: bool = True
    voice_speak_typed: bool = False
    voice_tts_engine: EngineId = "piper"
    voice_tts_voice: VoiceId | None = None
    voice_hinglish_voice: Literal["english", "hindi"] = "english"
    voice_tts_speed: float = Field(default=1.0, ge=0.5, le=2.0)
    voice_volume: float = Field(default=0.8, ge=0.0, le=1.0)
    voice_wake_model_path: ModelPath | None = None
    voice_wake_sensitivity: float = Field(default=0.5, ge=0.0, le=1.0)
    voice_wake_cooldown_s: float = Field(default=2.0, ge=0.5, le=30.0)

    @field_validator("fast_order", "deep_order")
    @classmethod
    def unique_order(cls, value: list[CloudProviderId]) -> list[CloudProviderId]:
        return _check_order(value)


_NULLABLE_PATCH_KEYS = frozenset(
    {"pinned_provider", "pinned_model", "voice_input_device", "voice_output_device",
     "voice_tts_voice", "voice_wake_model_path"}
)


class SettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    language: Language | None = None
    start_minimised: bool | None = None
    wake_word_on_startup: bool | None = None
    microphone_enabled: bool | None = None
    reduce_motion: bool | None = None
    ai_mode: AiMode | None = None
    allow_paid: bool | None = None
    monthly_budget_usd: float | None = Field(default=None, ge=0, le=1000)
    monthly_budget_inr: float | None = Field(default=None, ge=0, le=HARD_LIMIT_INR)
    usd_inr_rate: float | None = Field(default=None, ge=80, le=200)
    local_model: ModelName | None = None
    fast_order: list[CloudProviderId] | None = None
    deep_order: list[CloudProviderId] | None = None
    pinned_provider: ProviderId | None = None
    pinned_model: ModelName | None = None
    history_retention_days: int | None = Field(default=None, ge=1, le=3650)

    voice_mode: VoiceMode | None = None
    voice_input_device: DeviceName | None = None
    voice_output_device: DeviceName | None = None
    voice_ptt_shortcut: Shortcut | None = None
    voice_language: VoiceLanguage | None = None
    voice_stt_model: SttModelSize | None = None
    voice_stt_device: SttDevice | None = None
    voice_stt_compute: SttCompute | None = None
    voice_stt_quality: SttQuality | None = None
    voice_capture_rate: CaptureRate | None = None
    voice_silence_ms: int | None = Field(default=None, ge=300, le=5000)
    voice_max_record_s: int | None = Field(default=None, ge=3, le=120)
    voice_vad_sensitivity: VadSensitivity | None = None
    voice_conversation_timeout_s: int | None = Field(default=None, ge=5, le=300)
    voice_barge_in: bool | None = None
    voice_auto_send: bool | None = None
    voice_speak_typed: bool | None = None
    voice_tts_engine: EngineId | None = None
    voice_tts_voice: VoiceId | None = None
    voice_hinglish_voice: Literal["english", "hindi"] | None = None
    voice_tts_speed: float | None = Field(default=None, ge=0.5, le=2.0)
    voice_volume: float | None = Field(default=None, ge=0.0, le=1.0)
    voice_wake_model_path: ModelPath | None = None
    voice_wake_sensitivity: float | None = Field(default=None, ge=0.0, le=1.0)
    voice_wake_cooldown_s: float | None = Field(default=None, ge=0.5, le=30.0)

    @field_validator("fast_order", "deep_order")
    @classmethod
    def unique_order(cls, value: list[CloudProviderId] | None) -> list[CloudProviderId] | None:
        return None if value is None else _check_order(value)

    def changes(self) -> dict[str, Any]:
        """Explicitly set fields; null is only honoured for fields that may be cleared."""
        data = self.model_dump(exclude_unset=True)
        return {k: v for k, v in data.items() if v is not None or k in _NULLABLE_PATCH_KEYS}


class InvalidSettings(ValueError):
    pass


# The production app speaks English only. Hindi and Hinglish support stays in the code for research.
_ENGLISH_VALUES: dict[str, tuple[str, ...]] = {
    "language": ("en",),
    "voice_language": ("en", "inherit"),
    "voice_hinglish_voice": ("english",),
}


def english_settings(settings: UserSettings) -> UserSettings:
    """The settings as the English-only app uses them, whatever was saved by an earlier version."""
    voice = settings.voice_tts_voice
    return settings.model_copy(
        update={
            "language": "en",
            "voice_language": "en",
            "voice_hinglish_voice": "english",
            "voice_tts_voice": None if voice is not None and voice.startswith("hi_") else voice,
        }
    )


class SettingsStore:
    def __init__(self, db: Database, english_only: bool = False) -> None:
        self._db = db
        # Applied when reading: values saved by an earlier version stay in the database unchanged.
        self.english_only = english_only

    def get(self) -> UserSettings:
        stored: dict[str, Any] = {}
        for row in self._db.fetchall("SELECT key, value FROM settings"):
            if row["key"] not in UserSettings.model_fields:
                continue
            try:
                stored[row["key"]] = json.loads(row["value"])
            except ValueError:
                log.warning("Ignoring corrupt setting %r", row["key"])
        settings = UserSettings()
        for key, value in stored.items():
            try:
                settings = UserSettings.model_validate({**settings.model_dump(), key: value})
            except ValidationError:
                log.warning("Ignoring invalid stored value for setting %r", key)
        return english_settings(settings) if self.english_only else settings

    def update(self, patch: SettingsPatch) -> UserSettings:
        return self._write(patch.changes())

    def set_internal(self, key: str, value: Any) -> UserSettings:
        if key not in INTERNAL_KEYS:
            raise KeyError(key)
        return self._write({key: value})

    def _write(self, changes: dict[str, Any]) -> UserSettings:
        if self.english_only:
            for key, allowed in _ENGLISH_VALUES.items():
                if key in changes and changes[key] not in allowed:
                    raise InvalidSettings(f"{key}: only English is available in this version")
        try:
            merged = UserSettings.model_validate({**self.get().model_dump(), **changes})
        except ValidationError as exc:
            raise InvalidSettings(f"{exc.error_count()} invalid setting value(s)") from exc
        with self._db.transaction() as conn:
            for key, value in changes.items():
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                    "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')",
                    (key, json.dumps(value)),
                )
        if changes:
            log.info("Settings updated: %s", ", ".join(sorted(changes)))
        return english_settings(merged) if self.english_only else merged
