"""Data shapes shared by the voice engines, the manager and the API: device and engine
descriptions, transcripts, timing, and the WebSocket message schemas for `voice.*` events."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from zoro.memory.settings_store import (
    VOICE_SETTING_KEYS,
    DeviceName,
    SettingsPatch,
    SttCompute,
    SttDevice,
    SttModelSize,
    SttQuality,
    VoiceMode,
)

EngineState = Literal["ok", "degraded", "unavailable", "not_configured", "model_missing"]


class AudioDevice(BaseModel):
    index: int
    name: str
    kind: Literal["input", "output"]
    host_api: str
    channels: int
    default_sample_rate: float
    is_default: bool = False


class DeviceList(BaseModel):
    inputs: list[AudioDevice]
    outputs: list[AudioDevice]
    selected_input: str | None
    selected_output: str | None
    # Set when the audio library itself could not be used (the lists are then empty).
    error: str | None = None
    hint: str | None = None


class EngineStatus(BaseModel):
    engine: str
    status: EngineState
    detail: str
    hint: str | None = None
    info: dict[str, Any] = Field(default_factory=dict)


class VoiceInfo(BaseModel):
    id: str
    name: str
    language: str  # as declared by the voice, e.g. "en_US" or "hi_IN"
    language_code: str  # primary subtag, e.g. "en" or "hi"
    quality: str | None = None
    sample_rate: int
    engine: str


class TranscribeRequest(BaseModel):
    model: SttModelSize
    device: SttDevice = "auto"
    compute: SttCompute = "auto"
    quality: SttQuality = "balanced"
    language: str | None = None  # None = detect
    prompt: str | None = None


class Transcript(BaseModel):
    text: str
    language: str | None = None
    language_probability: float | None = None
    duration_s: float = 0.0
    avg_logprob: float | None = None
    no_speech_prob: float | None = None
    low_confidence: bool = False
    device: str = "cpu"
    model: str = ""
    elapsed_s: float = 0.0
    # Why the GPU was not used when the user (or "auto") asked for it. None when it was not needed.
    fallback_reason: str | None = None


class TurnTiming(BaseModel):
    """Measured durations in milliseconds. Only values that were actually measured are set."""

    turn_id: str | None = None
    capture_ms: int | None = None
    transcribe_ms: int | None = None
    ai_first_token_ms: int | None = None
    ai_total_ms: int | None = None
    tts_first_audio_ms: int | None = None
    tts_total_ms: int | None = None
    playback_ms: int | None = None


# --- WebSocket: client -> backend ----------------------------------------------------------------

ConversationId = Annotated[str, StringConstraints(max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")]
TranscriptId = Annotated[
    str, StringConstraints(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartData(_Strict):
    conversation_id: ConversationId | None = None


class VoiceStart(_Strict):
    type: Literal["voice.start"]
    data: StartData = Field(default_factory=StartData)


class _Empty(_Strict):
    pass


class VoiceStop(_Strict):
    type: Literal["voice.stop"]
    data: _Empty = Field(default_factory=_Empty)


class VoiceCancel(_Strict):
    type: Literal["voice.cancel"]
    data: _Empty = Field(default_factory=_Empty)


class VoiceInterrupt(_Strict):
    type: Literal["voice.interrupt"]
    data: _Empty = Field(default_factory=_Empty)


class VoiceRetry(_Strict):
    type: Literal["voice.retry"]
    data: _Empty = Field(default_factory=_Empty)


class VoiceStatusRequest(_Strict):
    type: Literal["voice.status"]
    data: _Empty = Field(default_factory=_Empty)


class VoiceDevicesRefresh(_Strict):
    type: Literal["voice.devices.refresh"]
    data: _Empty = Field(default_factory=_Empty)


class ModeData(_Strict):
    mode: VoiceMode
    active: bool = True
    conversation_id: ConversationId | None = None


class VoiceModeSet(_Strict):
    type: Literal["voice.mode.set"]
    data: ModeData


class ConfirmData(_Strict):
    transcript_id: TranscriptId


class VoiceConfirm(_Strict):
    type: Literal["voice.confirm"]
    data: ConfirmData


class ContextData(_Strict):
    conversation_id: ConversationId | None = None


class VoiceContext(_Strict):
    type: Literal["voice.context"]
    data: ContextData


class DeviceSelectData(_Strict):
    kind: Literal["input", "output"]
    device: DeviceName | None = None


class VoiceDeviceSelect(_Strict):
    type: Literal["voice.device.select"]
    data: DeviceSelectData


class ConfigureData(_Strict):
    settings: SettingsPatch

    @model_validator(mode="after")
    def only_voice_keys(self) -> ConfigureData:
        extra = set(self.settings.model_fields_set) - set(VOICE_SETTING_KEYS)
        if extra:
            raise ValueError(f"not a voice setting: {sorted(extra)[0]}")
        return self


class VoiceConfigure(_Strict):
    type: Literal["voice.configure"]
    data: ConfigureData


VoiceClientMessage = (
    VoiceStart
    | VoiceStop
    | VoiceCancel
    | VoiceInterrupt
    | VoiceRetry
    | VoiceStatusRequest
    | VoiceDevicesRefresh
    | VoiceModeSet
    | VoiceConfirm
    | VoiceContext
    | VoiceDeviceSelect
    | VoiceConfigure
)


# --- WebSocket: backend -> client ----------------------------------------------------------------

Event = dict[str, Any]


def event(kind: str, **data: Any) -> Event:
    return {"type": kind, "data": data}
