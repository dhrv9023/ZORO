"""Phase 3.2: device management, the PortAudio adapter (against a stub library), VAD, the
microphone stream and the recorder. No microphone, speaker or audio library is needed."""

from __future__ import annotations

import asyncio
import sys
import types
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from zoro.voice import pcm
from zoro.voice.audio_capture import (
    MicStream,
    Recorder,
    Recording,
    StopReason,
    normalise_level,
)
from zoro.voice.audio_devices import SoundDeviceBackend, map_portaudio_error, snapshot_devices
from zoro.voice.cancel import CancelToken
from zoro.voice.exceptions import (
    AudioDeviceError,
    Cancelled,
    DeviceDisconnected,
    DeviceNotFound,
    EngineUnavailable,
    MicrophonePermissionDenied,
    NoInputDevice,
    NoOutputDevice,
    StreamClosed,
)
from zoro.voice.fakes import FakeAudioBackend, silence_blocks, speech_blocks
from zoro.voice.vad import EnergyVad, Phase, UtteranceDetector


def run(fn: Callable[[], Awaitable[Any]]) -> Any:
    return asyncio.run(fn())


# --- error mapping -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "kind", "expected"),
    [
        (
            "Error opening InputStream: Unanticipated host error [PaErrorCode -9999]",
            "input",
            MicrophonePermissionDenied,
        ),
        ("Access is denied", "input", MicrophonePermissionDenied),
        (
            "Error opening InputStream: Invalid sample rate [PaErrorCode -9997]",
            "input",
            AudioDeviceError,
        ),
        ("Invalid device [PaErrorCode -9996]", "input", NoInputDevice),
        ("Invalid device [PaErrorCode -9996]", "output", NoOutputDevice),
        ("Something strange", "output", AudioDeviceError),
    ],
)
def test_map_portaudio_error(text: str, kind: str, expected: type[Exception]) -> None:
    mapped = map_portaudio_error(RuntimeError(text), kind)  # type: ignore[arg-type]
    assert type(mapped) is expected
    if expected is MicrophonePermissionDenied:
        assert mapped.hint and "Privacy" in mapped.hint


# --- PortAudio adapter against a stub `sounddevice` -----------------------------------------------


class _PortAudioError(Exception):
    pass


class _Stream:
    instances: list[_Stream] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.started = self.stopped = self.closed = self.aborted = False
        self.written: list[bytes] = []
        _Stream.instances.append(self)

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True
        finished = self.kwargs.get("finished_callback")
        if finished:
            finished()

    def close(self) -> None:
        self.closed = True

    def abort(self) -> None:
        self.aborted = True

    def write(self, data: bytes) -> None:
        self.written.append(data)


def _stub_sd(
    devices: list[dict[str, Any]], default: tuple[int, int] = (0, 2)
) -> types.SimpleNamespace:
    _Stream.instances = []
    return types.SimpleNamespace(
        PortAudioError=_PortAudioError,
        query_devices=lambda: devices,
        query_hostapis=lambda: [{"name": "MME"}, {"name": "Windows WASAPI"}],
        default=types.SimpleNamespace(device=default),
        RawInputStream=_Stream,
        RawOutputStream=_Stream,
    )


def _dev(
    name: str, inputs: int, outputs: int, api: int = 0, rate: float = 44100.0
) -> dict[str, Any]:
    return {
        "name": name,
        "hostapi": api,
        "max_input_channels": inputs,
        "max_output_channels": outputs,
        "default_samplerate": rate,
    }


DEVICES = [
    _dev("Mic Array", 2, 0),
    _dev("USB Mic", 1, 0),
    _dev("Speakers", 0, 2),
    _dev("Mic Array (WASAPI)", 2, 0, api=1),  # other host API: must not be listed
]


def test_lists_only_default_host_api_devices() -> None:
    backend = SoundDeviceBackend(_stub_sd(DEVICES))
    devices = backend.list_devices()
    assert [(d.name, d.kind, d.is_default) for d in devices] == [
        ("Mic Array", "input", True),
        ("USB Mic", "input", False),
        ("Speakers", "output", True),
    ]
    assert devices[0].host_api == "MME"


def test_open_input_by_name_and_deliver_blocks() -> None:
    sd = _stub_sd(DEVICES)
    backend = SoundDeviceBackend(sd)
    blocks: list[bytes] = []
    closed: list[str | None] = []
    handle = backend.open_input("USB Mic", 16000, 320, blocks.append, closed.append)
    stream = _Stream.instances[-1]
    assert stream.kwargs["device"] == 1 and stream.kwargs["samplerate"] == 16000
    assert stream.kwargs["channels"] == 1 and stream.kwargs["dtype"] == "int16"
    handle.start()
    stream.kwargs["callback"](memoryview(b"\x01\x00" * 320), 320, None, None)
    assert blocks == [b"\x01\x00" * 320]
    handle.close()  # closing on purpose must not look like a disconnect
    assert stream.stopped and stream.closed and closed == []


def test_unplugged_microphone_reports_closed() -> None:
    backend = SoundDeviceBackend(_stub_sd(DEVICES))
    closed: list[str | None] = []
    backend.open_input(None, 16000, 320, lambda b: None, closed.append)
    _Stream.instances[-1].kwargs["finished_callback"]()  # PortAudio ends the stream by itself
    assert len(closed) == 1 and "unplugged" in (closed[0] or "")


def test_the_opened_device_and_lost_audio_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    backend = SoundDeviceBackend(_stub_sd(DEVICES))
    with caplog.at_level("INFO", logger="zoro.voice.audio_devices"):
        handle = backend.open_input(None, 16000, 320, lambda b: None, lambda e: None)
        callback = _Stream.instances[-1].kwargs["callback"]
        callback(memoryview(bytes(640)), 320, None, "input overflow")
        handle.close()
        handle.close()
    assert "'Mic Array' (MME, system default), 16000 Hz" in caplog.text
    assert caplog.text.count("reported 1 problem(s): input overflow") == 1


def test_unknown_device_and_no_devices() -> None:
    backend = SoundDeviceBackend(_stub_sd(DEVICES))
    with pytest.raises(DeviceNotFound) as info:
        backend.open_input("Gone Mic", 16000, 320, lambda b: None, lambda e: None)
    assert "Gone Mic" in info.value.message
    empty = SoundDeviceBackend(_stub_sd([_dev("Speakers", 0, 2)], default=(-1, 0)))
    with pytest.raises(NoInputDevice):
        empty.open_input(None, 16000, 320, lambda b: None, lambda e: None)
    with pytest.raises(NoOutputDevice):
        SoundDeviceBackend(_stub_sd([_dev("Mic", 1, 0)], default=(0, -1))).open_output(None, 22050)


def test_output_stream_write_and_abort() -> None:
    backend = SoundDeviceBackend(_stub_sd(DEVICES))
    out = backend.open_output("Speakers", 22050)
    stream = _Stream.instances[-1]
    assert stream.started and stream.kwargs["samplerate"] == 22050
    out.write(b"\x00\x00" * 10)
    out.abort()
    assert stream.written == [b"\x00\x00" * 10] and stream.aborted


def test_missing_audio_library(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "sounddevice", None)  # makes `import sounddevice` fail
    backend = SoundDeviceBackend()
    with pytest.raises(EngineUnavailable) as info:
        backend.list_devices()
    assert info.value.hint and "voice-audio" in info.value.hint
    snap = snapshot_devices(backend, "Mic", None)
    assert snap.inputs == [] and snap.error and snap.hint and snap.selected_input == "Mic"


def test_snapshot_lists_fake_devices() -> None:
    snap = snapshot_devices(FakeAudioBackend(), None, "Fake Speakers")
    assert [d.name for d in snap.inputs] == ["Fake Microphone", "Fake USB Mic"]
    assert [d.name for d in snap.outputs] == ["Fake Speakers"]
    assert snap.error is None and snap.selected_output == "Fake Speakers"


# --- VAD -----------------------------------------------------------------------------------------


def test_vad_threshold_and_noise_floor_adaptation() -> None:
    vad = EnergyVad("medium")
    assert not vad.is_speech(0.002) and vad.is_speech(0.2)
    assert vad.is_speech(0.02)  # above the quiet-room threshold
    assert EnergyVad("high").threshold < EnergyVad("medium").threshold < EnergyVad("low").threshold

    noisy = EnergyVad("medium")  # a room that is noisy from the start is not speech
    assert not any(noisy.is_speech(0.004) for _ in range(500))
    assert noisy.is_speech(0.05)


def test_noise_that_starts_later_is_absorbed_instead_of_counting_for_ever() -> None:
    vad = EnergyVad("medium")
    for _ in range(100):
        vad.is_speech(0.0002)
    heard = [vad.is_speech(0.003) for _ in range(1500)]  # a fan starts: 30 s of it
    assert heard[0] and not any(heard[750:])  # absorbed well before the recording limit


def test_stream_startup_silence_does_not_set_the_noise_floor() -> None:
    vad = EnergyVad("medium")
    assert not any(vad.is_speech(0.00003) for _ in range(10))
    assert not any(vad.is_speech(0.004) for _ in range(200))  # the real room, first heard now


def test_barge_in_keeps_a_high_bar_against_zoros_own_voice() -> None:
    vad = EnergyVad.for_barge_in()
    assert not any(vad.is_speech(level) for level in (0.0002, 0.005, 0.012, 0.019))
    assert vad.is_speech(0.05)


def _quiet(seconds: float, amplitude: float) -> bytes:
    """A tone at a level measured from the target laptop (peak amplitude; RMS is 0.707 of it)."""
    return pcm.tone(220, seconds, 16000, amplitude=amplitude)


def _replay(audio: bytes, *, start_recording: bool = True) -> Recording:
    class Blocks:
        dropped = 0

        def __init__(self) -> None:
            self.at = 0

        async def next_block(self) -> bytes:
            block = audio[self.at : self.at + 640]
            self.at += 640
            return block if len(block) == 640 else _quiet(0.02, 0.0003)  # the room goes on

    async def scenario() -> Recording:
        return await Recorder(
            Blocks(),  # type: ignore[arg-type]
            silence_ms=900,
            max_seconds=30,
            start_recording=start_recording,
            no_speech_timeout_s=10.0,
        ).record(CancelToken())

    return asyncio.run(scenario())


@pytest.mark.parametrize("start_recording", [True, False])
def test_quiet_speech_with_pauses_and_a_soft_ending_is_kept_whole(start_recording: bool) -> None:
    room = _quiet(1.0, 0.0003)
    words = _quiet(0.5, 0.005) + _quiet(0.3, 0.0003) + _quiet(0.5, 0.005)
    ending = _quiet(0.8, 0.0023)  # about 0.0016 RMS
    rec = _replay(room + words + ending, start_recording=start_recording)
    assert rec.reason == StopReason.SILENCE and 1700 <= rec.speech_ms <= 1900


def test_quiet_speech_right_from_the_first_block_is_heard_after_a_gap() -> None:
    speech = _quiet(0.4, 0.005) + _quiet(0.2, 0.0003) + _quiet(0.8, 0.005)
    rec = _replay(speech)
    assert rec.reason == StopReason.SILENCE and rec.speech_ms >= 750


@pytest.mark.parametrize("clicks", [1, 2])
def test_a_click_does_not_keep_push_to_talk_open(clicks: int) -> None:
    room = _quiet(1.0, 0.0003)
    rec = _replay(room + _quiet(0.02 * clicks, 0.2) + room)
    assert rec.reason == StopReason.NO_SPEECH
    assert 10.0 <= rec.duration_s < 10.5 and rec.speech_ms < 250


def test_a_short_word_is_still_an_utterance() -> None:
    rec = _replay(_quiet(0.5, 0.0003) + _quiet(0.3, 0.005))
    assert rec.reason == StopReason.SILENCE and rec.speech_ms >= 280


@pytest.mark.parametrize("amplitude", [0.05, 0.9])
def test_normal_and_loud_speech_reach_the_recognizer_unchanged(amplitude: float) -> None:
    audio = _quiet(0.5, 0.0003) + _quiet(1.0, amplitude)
    rec = _replay(audio)
    assert rec.reason == StopReason.SILENCE and 980 <= rec.speech_ms <= 1020
    assert rec.pcm.startswith(audio)  # no gain, no resampling, nothing removed


def test_the_recording_log_has_levels_but_no_audio(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("INFO", logger="zoro.voice.audio_capture"):
        _replay(_quiet(0.5, 0.0003) + _quiet(0.5, 0.005))
    line = caplog.messages[-1]
    assert "speech 500 ms" in line and "threshold" in line and len(line) < 300


def _gated(level: float, words: int, opening_s: float) -> tuple[bytes, int]:
    """Words of 0.4 s with 0.2 s gaps from a microphone that gates every gap to digital silence.
    `level` is the RMS of the words. Returns the audio and where the last word ends, in ms."""
    word = _quiet(0.4, level * 1.414)
    audio = pcm.silence(opening_s, 16000) + (word + pcm.silence(0.2, 16000)) * words
    return audio, int(opening_s * 1000) + words * 600 - 200


def _replay_gated(audio: bytes, *, start_recording: bool) -> Recording:
    class Blocks:
        dropped = 0
        at = 0

        async def next_block(self) -> bytes:
            block = audio[self.at : self.at + 640]
            self.at += 640
            return block if len(block) == 640 else bytes(640)  # gated afterwards too

    async def scenario() -> Recording:
        return await Recorder(
            Blocks(),  # type: ignore[arg-type]
            silence_ms=900,
            max_seconds=30,
            start_recording=start_recording,
            no_speech_timeout_s=10.0,
        ).record(CancelToken())

    return asyncio.run(scenario())


@pytest.mark.parametrize("start_recording", [True, False])
@pytest.mark.parametrize("level", [0.005, 0.02, 0.05, 0.1])
def test_gated_speech_is_all_heard_and_not_cut_short(level: float, start_recording: bool) -> None:
    audio, last_word_ends = _gated(level, words=25, opening_s=1.0)  # 10 s of speech over 15 s
    rec = _replay_gated(audio, start_recording=start_recording)
    assert rec.reason == StopReason.SILENCE
    assert rec.speech_ms >= 9_900
    if start_recording:  # everything is kept, up to 900 ms of silence after the last word
        assert rec.pcm.startswith(audio[: last_word_ends * 32])
        assert last_word_ends <= rec.duration_s * 1000 <= last_word_ends + 1_000
    else:  # kept from just before the first word
        assert audio[32_000 : last_word_ends * 32] in rec.pcm


@pytest.mark.parametrize("level", [0.005, 0.02, 0.05, 0.1])
def test_gated_speech_after_only_the_stream_startup_silence(level: float) -> None:
    audio, _ = _gated(level, words=25, opening_s=0.2)
    rec = _replay_gated(audio, start_recording=True)
    # A very quiet first word can be taken for the floor; the first gap corrects it.
    assert rec.reason == StopReason.SILENCE
    assert rec.speech_ms >= (9_500 if level < 0.01 else 9_900)


def test_pure_digital_silence_is_never_speech() -> None:
    for start_recording in (True, False):
        rec = _replay_gated(b"", start_recording=start_recording)
        assert rec.reason == StopReason.NO_SPEECH and rec.speech_ms == 0


def test_utterance_detector_onset_end_and_blips() -> None:
    det = UtteranceDetector(silence_ms=300)
    for _ in range(2):  # 40 ms is below the 60 ms onset: a click, not speech
        det.update(True)
    assert det.phase == Phase.WAITING
    det.update(False)
    assert det.phase == Phase.WAITING
    for _ in range(20):
        det.update(True)
    assert det.phase == Phase.SPEAKING
    for _ in range(14):
        det.update(False)
    assert det.phase == Phase.SPEAKING  # 280 ms of silence: not yet
    det.update(False)
    det.update(False)
    assert det.phase == Phase.ENDED

    blip = UtteranceDetector(silence_ms=200)
    for _ in range(4):
        blip.update(True)  # 80 ms of speech: past onset, under the 250 ms minimum
    for _ in range(10):
        blip.update(False)
    assert blip.phase == Phase.WAITING and blip.speech_ms == 0


def test_normalise_level() -> None:
    assert normalise_level(0.0) == 0.0 and normalise_level(5.0) == 1.0
    assert 0.0 < normalise_level(0.05) < 1.0


# --- microphone stream ---------------------------------------------------------------------------


def test_stream_delivers_blocks_and_closes_the_device() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        backend.script = speech_blocks(0.1)
        stream = MicStream(backend, None, queue_blocks=5000)
        await stream.open()
        assert stream.is_open and stream.rate_used == 16000
        first = await stream.next_block()
        assert len(first) == 640 and pcm.rms(first) > 0.1
        await stream.close()
        assert not stream.is_open
        handle = backend.inputs[0]
        assert handle.closed and not (handle._thread and handle._thread.is_alive())
        with pytest.raises(StreamClosed):  # blocks already queued are still readable, then EOF
            for _ in range(500):
                await stream.next_block()

    run(scenario)


def test_stream_selects_named_device_and_reports_missing_ones() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        stream = MicStream(backend, "Fake USB Mic")
        await stream.open()
        await stream.close()
        assert backend.opened_input_devices == ["Fake USB Mic"]
        with pytest.raises(DeviceNotFound):
            await MicStream(backend, "Unplugged").open()
        backend.devices = [d for d in backend.devices if d.kind != "input"]
        with pytest.raises(NoInputDevice):
            await MicStream(backend, None).open()

    run(scenario)


def test_stream_falls_back_to_another_capture_rate_and_resamples() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        backend.unsupported_rates = {16000}
        backend.script = speech_blocks(0.2, rate=48000)
        stream = MicStream(backend, None, capture_rate=16000, queue_blocks=5000)
        await stream.open()
        assert backend.opened_rates == [16000, 48000] and stream.rate_used == 48000
        block = await stream.next_block()
        assert len(block) == 640  # 48 kHz block decimated back to 20 ms at 16 kHz
        await stream.close()

        backend.unsupported_rates = {16000, 32000, 48000}
        with pytest.raises(AudioDeviceError):
            await MicStream(backend, None, capture_rate=32000).open()

    run(scenario)


def test_stream_drops_oldest_blocks_instead_of_growing() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        backend.script = speech_blocks(2.0)
        stream = MicStream(backend, None, queue_blocks=5)
        await stream.open()
        await asyncio.sleep(0.3)  # nobody is reading
        assert stream.dropped > 20 and stream._queue.qsize() <= 5
        await stream.close()

    run(scenario)


def test_stream_reports_disconnect_and_permission_errors() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        backend.script = speech_blocks(0.1)
        stream = MicStream(backend, None)
        await stream.open()
        await stream.next_block()
        asyncio.get_running_loop().call_later(0.02, backend.inputs[-1].disconnect)
        with pytest.raises(DeviceDisconnected) as info:
            for _ in range(2000):
                await stream.next_block()
        assert info.value.hint
        await stream.close()

        backend.open_error = MicrophonePermissionDenied("denied", "Privacy settings")
        with pytest.raises(MicrophonePermissionDenied):
            await MicStream(backend, None).open()

    run(scenario)


# --- recorder ------------------------------------------------------------------------------------


async def _record(
    backend: FakeAudioBackend,
    *,
    start_recording: bool,
    silence_ms: int = 400,
    max_seconds: int = 30,
    no_speech_timeout_s: float | None = None,
    stop: asyncio.Event | None = None,
    cancel: CancelToken | None = None,
    levels: list[float] | None = None,
    on_start: Callable[[], None] | None = None,
) -> Any:
    stream = MicStream(backend, None, queue_blocks=5000)
    await stream.open()
    recorder = Recorder(
        stream,
        silence_ms=silence_ms,
        max_seconds=max_seconds,
        start_recording=start_recording,
        no_speech_timeout_s=no_speech_timeout_s,
        on_level=levels.append if levels is not None else None,
        on_speech_start=on_start,
    )
    try:
        return await recorder.record(cancel or CancelToken(), stop)
    finally:
        await stream.close()


def test_records_an_utterance_and_stops_on_silence() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        backend.script = silence_blocks(0.5) + speech_blocks(0.6) + silence_blocks(1.0)
        started: list[bool] = []
        levels: list[float] = []
        rec = await _record(
            backend, start_recording=False, levels=levels, on_start=lambda: started.append(True)
        )
        assert rec.reason == StopReason.SILENCE and started == [True]
        assert 440 <= rec.speech_ms <= 700
        assert 0.9 <= rec.duration_s <= 1.5  # speech + pre-roll + the closing silence
        assert max(levels) > 0.5 and min(levels) < 0.1 and all(0.0 <= v <= 1.0 for v in levels)

    run(scenario)


def test_no_speech_times_out() -> None:
    async def scenario() -> None:
        rec = await _record(FakeAudioBackend(), start_recording=False, no_speech_timeout_s=0.5)
        assert rec.reason == StopReason.NO_SPEECH and rec.speech_ms == 0 and rec.pcm == b""

    run(scenario)


def test_short_noise_is_not_an_utterance() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        backend.script = (
            silence_blocks(0.3)
            + speech_blocks(0.1)
            + silence_blocks(0.8)
            + speech_blocks(0.5)
            + silence_blocks(1.0)
        )
        rec = await _record(backend, start_recording=False, silence_ms=300)
        assert rec.reason == StopReason.SILENCE
        assert 400 <= rec.speech_ms <= 560  # only the real utterance, not the 100 ms blip
        assert rec.duration_s < 1.3

    run(scenario)


def test_recording_is_capped_at_the_maximum_duration() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        backend.script = speech_blocks(5.0)
        rec = await _record(backend, start_recording=False, max_seconds=1)
        assert rec.reason == StopReason.MAX_DURATION
        assert len(rec.pcm) <= 32000 + 640  # one second of 16 kHz audio, plus at most one block

    run(scenario)


def test_push_to_talk_keeps_everything_and_stops_manually() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        backend.script = speech_blocks(10.0)
        backend.tail_silence_blocks = 0
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(0.05, stop.set)
        rec = await _record(backend, start_recording=True, stop=stop)
        assert rec.reason == StopReason.MANUAL
        assert rec.speech_ms > 100 and len(rec.pcm) >= 640 * 5

    run(scenario)


def test_push_to_talk_also_stops_on_silence_and_on_empty_stop() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        backend.script = speech_blocks(0.5) + silence_blocks(1.0)
        rec = await _record(backend, start_recording=True)
        assert rec.reason == StopReason.SILENCE and rec.speech_ms >= 400

        quiet = FakeAudioBackend()
        quiet.tail_silence_blocks = 0  # no audio ever arrives
        stop = asyncio.Event()
        stop.set()
        rec = await _record(quiet, start_recording=True, stop=stop)
        assert rec.reason == StopReason.MANUAL and rec.pcm == b"" and rec.speech_ms == 0

        silent = FakeAudioBackend()  # held but nobody speaks
        rec = await _record(silent, start_recording=True, no_speech_timeout_s=0.5)
        assert rec.reason == StopReason.NO_SPEECH and rec.speech_ms == 0

    run(scenario)


def test_cancelling_a_recording_raises_cancelled() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        backend.script = speech_blocks(5.0)
        backend.tail_silence_blocks = 0  # the room goes quiet and the recorder keeps waiting
        token = CancelToken()
        asyncio.get_running_loop().call_later(0.03, token.cancel, "user")
        with pytest.raises(Cancelled):
            await _record(backend, start_recording=True, cancel=token)
        assert backend.inputs[0].closed  # the microphone was released

    run(scenario)


def test_microphone_loss_during_recording_is_reported() -> None:
    async def scenario() -> None:
        backend = FakeAudioBackend()
        backend.script = speech_blocks(5.0)
        backend.tail_silence_blocks = 0
        asyncio.get_running_loop().call_later(0.04, lambda: backend.inputs[-1].disconnect())
        with pytest.raises(DeviceDisconnected):
            await _record(backend, start_recording=True)

    run(scenario)
