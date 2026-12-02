"""Voice errors. Every error carries a stable `code`, a user-facing message and a setup hint.

Messages never contain transcript text or raw audio.
"""

from __future__ import annotations


class VoiceError(Exception):
    code = "voice_error"
    recoverable = True

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


class VoiceDisabled(VoiceError):
    code = "voice_disabled"

    def __init__(self) -> None:
        super().__init__(
            "Voice is off. Enable the microphone in Settings → Voice first.",
            "Settings → Voice → Enable voice (microphone)",
        )


class InvalidTransition(VoiceError):
    code = "invalid_transition"

    def __init__(self, source: str, target: str) -> None:
        super().__init__(f"Voice cannot go from {source} to {target}")
        self.source = source
        self.target = target


class EngineUnavailable(VoiceError):
    """An optional engine (audio library, faster-whisper, Piper, openWakeWord) is not usable."""

    code = "engine_unavailable"


class NoInputDevice(VoiceError):
    code = "no_input_device"


class NoOutputDevice(VoiceError):
    code = "no_output_device"


class DeviceNotFound(VoiceError):
    code = "device_not_found"


class DeviceDisconnected(VoiceError):
    code = "device_disconnected"


class MicrophonePermissionDenied(VoiceError):
    code = "mic_permission_denied"


class AudioDeviceError(VoiceError):
    code = "audio_device_error"


class StreamClosed(VoiceError):
    """The microphone stream was closed on purpose while someone was still reading from it."""

    code = "stream_closed"


class AudioTooLarge(VoiceError):
    code = "audio_too_large"


class ModelMissing(VoiceError):
    code = "model_missing"


class ModelDownloadFailed(VoiceError):
    code = "model_download_failed"


class TranscriptionFailed(VoiceError):
    code = "transcription_failed"


class GpuOutOfMemory(VoiceError):
    code = "gpu_oom"


class VoiceNotFound(VoiceError):
    code = "voice_not_found"


class SynthesisFailed(VoiceError):
    code = "synthesis_failed"


class WakeWordUnavailable(VoiceError):
    code = "wakeword_unavailable"


class Cancelled(VoiceError):
    """Raised inside a worker when its CancelToken fired. Not an error to the user."""

    code = "cancelled"
