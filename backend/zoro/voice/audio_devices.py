"""Microphone and speaker access through PortAudio (the `sounddevice` package).

The package is imported lazily, so ZORO starts and text chat works without it. Everything that
touches PortAudio is isolated here; the rest of the voice code only sees `AudioBackend`.

Device names, not indices, are stored in settings (indices change when hardware is plugged in).
Only devices of the default host API are listed. On Windows that is normally MME, whose names
are truncated to 31 characters but are stable, and which resamples to 16 kHz for us.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Literal

from zoro.voice.exceptions import (
    AudioDeviceError,
    DeviceNotFound,
    EngineUnavailable,
    MicrophonePermissionDenied,
    NoInputDevice,
    NoOutputDevice,
    VoiceError,
)
from zoro.voice.interfaces import (
    AudioBackend,
    BlockCallback,
    ClosedCallback,
    InputHandle,
    OutputHandle,
)
from zoro.voice.models import AudioDevice, DeviceList

log = logging.getLogger(__name__)

INSTALL_HINT = 'Install the audio extra: backend\\.venv\\Scripts\\pip install -e ".[voice-audio]"'
PRIVACY_HINT = (
    "Windows Settings → Privacy & security → Microphone: turn on 'Let desktop apps access "
    "your microphone', then restart ZORO."
)


def map_portaudio_error(exc: BaseException, kind: Literal["input", "output"]) -> VoiceError:
    """Translate a PortAudio error into an actionable ZORO error.

    PortAudio reports most Windows failures as a generic host error, so this is a best-effort
    reading of the message text. Unknown failures keep the original text for the log.
    """
    text = str(exc)
    low = text.lower()
    device = "microphone" if kind == "input" else "speaker"
    if any(
        s in low
        for s in ("access is denied", "permission", "denied", "-9999", "unanticipated host")
    ):
        if kind == "input":
            return MicrophonePermissionDenied(
                "Windows did not let ZORO open the microphone.", PRIVACY_HINT
            )
        return AudioDeviceError(f"The {device} could not be opened: {text}")
    if "invalid sample rate" in low:
        return AudioDeviceError(
            f"The {device} does not support the requested sample rate.",
            "Try another capture rate in Settings → Voice.",
        )
    if "invalid device" in low or "device unavailable" in low or "no default" in low:
        cls = NoInputDevice if kind == "input" else NoOutputDevice
        return cls(
            f"No usable {device} was found.",
            "Plug one in or choose another device in Settings → Voice.",
        )
    return AudioDeviceError(f"The {device} could not be opened: {text}")


class SoundDeviceBackend:
    name = "sounddevice"

    def __init__(self, module: Any | None = None) -> None:
        self._module = module

    def _sd(self) -> Any:
        if self._module is None:
            try:
                import sounddevice as sd
            except (ImportError, OSError) as exc:
                raise EngineUnavailable(
                    f"The audio library could not be loaded ({exc}).", INSTALL_HINT
                ) from exc
            self._module = sd
        return self._module

    # --- enumeration -----------------------------------------------------------------------

    def _devices(self, sd: Any) -> list[AudioDevice]:
        try:
            raw = list(sd.query_devices())
            apis = list(sd.query_hostapis())
            default_in, default_out = (int(v) for v in sd.default.device)
        except sd.PortAudioError as exc:
            raise AudioDeviceError(f"Could not list audio devices: {exc}") from exc
        default_api: int | None = None
        for index in (default_in, default_out):
            if 0 <= index < len(raw):
                default_api = int(raw[index]["hostapi"])
                break
        found: list[AudioDevice] = []
        for index, info in enumerate(raw):
            if default_api is not None and int(info["hostapi"]) != default_api:
                continue
            host = str(apis[int(info["hostapi"])]["name"])
            for kind, channels_key, default_index in (
                ("input", "max_input_channels", default_in),
                ("output", "max_output_channels", default_out),
            ):
                if int(info[channels_key]) > 0:
                    found.append(
                        AudioDevice(
                            index=index,
                            name=str(info["name"]),
                            kind=kind,
                            host_api=host,
                            channels=int(info[channels_key]),
                            default_sample_rate=float(info["default_samplerate"]),
                            is_default=index == default_index,
                        )
                    )
        return found

    def list_devices(self) -> list[AudioDevice]:
        return self._devices(self._sd())

    def _resolve(self, sd: Any, name: str | None, kind: Literal["input", "output"]) -> int | None:
        devices = [d for d in self._devices(sd) if d.kind == kind]
        label = "microphone" if kind == "input" else "speaker"
        if not devices:
            cls = NoInputDevice if kind == "input" else NoOutputDevice
            raise cls(
                f"No {label} was found.", "Plug one in, or enable it in Windows Sound settings."
            )
        if name is None:
            return None  # PortAudio's default device
        for device in devices:
            if device.name == name:
                return device.index
        raise DeviceNotFound(
            f"The {label} '{name}' is not connected.",
            "Choose another device in Settings → Voice, or reconnect it.",
        )

    # --- streams ---------------------------------------------------------------------------

    def open_input(
        self,
        device: str | None,
        sample_rate: int,
        block_samples: int,
        on_block: BlockCallback,
        on_closed: ClosedCallback,
    ) -> InputHandle:
        sd = self._sd()
        index = self._resolve(sd, device, "input")
        closing = threading.Event()

        problems: list[str] = []  # PortAudio's own reports, e.g. "input overflow" (lost audio)

        def callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
            if status and len(problems) < 1000:
                problems.append(str(status))
            try:
                on_block(bytes(indata))
            except Exception:
                log.exception("Audio block handler failed")

        def finished() -> None:
            if not closing.is_set():
                on_closed("The microphone stopped delivering audio (it was unplugged or disabled).")

        try:
            stream = sd.RawInputStream(
                samplerate=sample_rate,
                blocksize=block_samples,
                device=index,
                channels=1,
                dtype="int16",
                callback=callback,
                finished_callback=finished,
            )
        except sd.PortAudioError as exc:
            raise map_portaudio_error(exc, "input") from exc
        log.info(
            "Microphone: %s, %d Hz, 1 channel, int16, %d samples per block",
            self._device_label(sd, index),
            sample_rate,
            block_samples,
        )
        return _SdInput(sd, stream, closing, problems)

    def _device_label(self, sd: Any, index: int | None) -> str:
        """Name and host API of the device being opened, for the log."""
        try:
            number = int(sd.default.device[0]) if index is None else index
            info = sd.query_devices()[number]
            api = sd.query_hostapis()[int(info["hostapi"])]["name"]
            chosen = "system default" if index is None else "selected"
            return f"'{info['name']}' ({api}, {chosen})"
        except Exception:  # only a log line: never stop the microphone opening
            return "unknown device"

    def open_output(self, device: str | None, sample_rate: int) -> OutputHandle:
        sd = self._sd()
        index = self._resolve(sd, device, "output")
        try:
            stream = sd.RawOutputStream(
                samplerate=sample_rate, device=index, channels=1, dtype="int16"
            )
            stream.start()
        except sd.PortAudioError as exc:
            raise map_portaudio_error(exc, "output") from exc
        return _SdOutput(sd, stream, sample_rate)


class _SdInput:
    def __init__(
        self, sd: Any, stream: Any, closing: threading.Event, problems: list[str]
    ) -> None:
        self._problems = problems
        self._sd = sd
        self._stream = stream
        self._closing = closing

    def start(self) -> None:
        try:
            self._stream.start()
        except self._sd.PortAudioError as exc:
            raise map_portaudio_error(exc, "input") from exc

    def stop(self) -> None:
        self._closing.set()
        try:
            self._stream.stop()
        except self._sd.PortAudioError:
            log.debug("Input stream stop failed (already stopped)")

    def close(self) -> None:
        self.stop()
        if self._problems:
            log.warning(
                "The microphone stream reported %d problem(s): %s",
                len(self._problems),
                ", ".join(sorted(set(self._problems))),
            )
            self._problems.clear()
        try:
            self._stream.close()
        except self._sd.PortAudioError:
            log.debug("Input stream close failed")


class _SdOutput:
    def __init__(self, sd: Any, stream: Any, sample_rate: int) -> None:
        self._sd = sd
        self._stream = stream
        self.sample_rate = sample_rate

    def write(self, pcm: bytes) -> None:
        try:
            self._stream.write(pcm)
        except self._sd.PortAudioError as exc:
            raise AudioDeviceError(f"Playback failed: {exc}") from exc

    def abort(self) -> None:
        try:
            self._stream.abort()
        except self._sd.PortAudioError:
            log.debug("Output abort failed (already stopped)")

    def drain(self) -> None:
        try:
            self._stream.stop()  # PortAudio's stop waits for queued audio to finish playing
        except self._sd.PortAudioError:
            log.debug("Output drain failed")

    def close(self) -> None:
        try:
            self._stream.close()
        except self._sd.PortAudioError:
            log.debug("Output close failed")


def snapshot_devices(
    backend: AudioBackend, selected_input: str | None, selected_output: str | None
) -> DeviceList:
    """Lists devices without ever raising: a missing audio library becomes `error` + `hint`."""
    try:
        devices = backend.list_devices()
        error = hint = None
    except VoiceError as exc:
        devices, error, hint = [], exc.message, exc.hint
    except Exception as exc:  # a backend bug must not take the settings screen down
        log.exception("Listing audio devices failed")
        devices, error, hint = [], f"Could not list audio devices ({type(exc).__name__})", None
    return DeviceList(
        inputs=[d for d in devices if d.kind == "input"],
        outputs=[d for d in devices if d.kind == "output"],
        selected_input=selected_input,
        selected_output=selected_output,
        error=error,
        hint=hint,
    )
