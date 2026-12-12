"""Phase 3.1: voice state machine, settings, message schemas, PCM helpers and fake engines."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from zoro.memory.database import Database
from zoro.memory.settings_store import (
    VOICE_SETTING_KEYS,
    InvalidSettings,
    SettingsPatch,
    SettingsStore,
    UserSettings,
)
from zoro.voice import pcm
from zoro.voice.cancel import CancelToken
from zoro.voice.exceptions import Cancelled, InvalidTransition
from zoro.voice.fakes import FakeAudioBackend, FakeClock, speech_blocks
from zoro.voice.models import VoiceClientMessage
from zoro.voice.state import MIC_OPEN, TRANSITIONS, VoiceState, VoiceStateMachine

S = VoiceState
ALL_STATES = list(VoiceState)


# --- state machine -------------------------------------------------------------------------------


def _machine_in(state: VoiceState) -> VoiceStateMachine:
    machine = VoiceStateMachine(initial=state)
    return machine


@pytest.mark.parametrize(("source", "target"), list(itertools.product(ALL_STATES, ALL_STATES)))
def test_every_transition_pair(source: VoiceState, target: VoiceState) -> None:
    machine = _machine_in(source)
    if source == target or target in TRANSITIONS[source]:
        machine.go(target)
        assert machine.state == target
    else:
        with pytest.raises(InvalidTransition):
            machine.go(target)
        assert machine.state == source  # a rejected transition changes nothing


def test_spec_flows() -> None:
    flows = [
        [S.IDLE, S.LISTENING, S.RECORDING, S.TRANSCRIBING, S.THINKING, S.SPEAKING, S.IDLE],
        [S.IDLE, S.LISTENING, S.RECORDING, S.TRANSCRIBING, S.THINKING, S.SPEAKING, S.LISTENING],
        [
            S.IDLE,
            S.WAKE_WORD_LISTENING,
            S.LISTENING,
            S.RECORDING,
            S.TRANSCRIBING,
            S.THINKING,
            S.SPEAKING,
            S.WAKE_WORD_LISTENING,
        ],
        [S.SPEAKING, S.INTERRUPTED, S.LISTENING],
        [S.SPEAKING, S.INTERRUPTED, S.IDLE],
    ]
    for flow in flows:
        machine = _machine_in(flow[0])
        for step in flow[1:]:
            machine.go(step)
        assert machine.state == flow[-1]


def test_disabled_only_leads_to_idle_and_error_only_recovers_to_idle() -> None:
    assert TRANSITIONS[S.DISABLED] == frozenset({S.IDLE})
    assert TRANSITIONS[S.ERROR] == frozenset({S.IDLE, S.DISABLED})
    for state in ALL_STATES:
        if state != S.DISABLED:
            assert S.DISABLED in TRANSITIONS[state], f"{state} must be disable-able"


def test_listeners_and_detail_changes() -> None:
    clock = FakeClock()
    machine = VoiceStateMachine(initial=S.IDLE, clock=clock)
    seen: list[tuple[str, str, str | None]] = []
    machine.subscribe(lambda c: seen.append((c.previous.value, c.state.value, c.detail)))
    machine.go(S.LISTENING)
    assert machine.go(S.LISTENING) is False  # same state, same detail: nothing happens
    assert machine.go(S.LISTENING, "waiting for speech") is True  # detail update is announced
    clock.advance(2)
    machine.go(S.RECORDING)
    assert seen == [
        ("idle", "listening", None),
        ("listening", "listening", "waiting for speech"),
        ("listening", "recording", None),
    ]
    assert machine.since == clock.now


def test_a_failing_listener_does_not_break_the_machine() -> None:
    machine = VoiceStateMachine(initial=S.IDLE)

    def boom(_: object) -> None:
        raise RuntimeError("listener bug")

    machine.subscribe(boom)
    machine.go(S.LISTENING)
    assert machine.state == S.LISTENING


def test_force_reaches_disabled_and_error_from_anywhere() -> None:
    for state in ALL_STATES:
        machine = _machine_in(state)
        machine.force(S.DISABLED)
        assert machine.state == S.DISABLED
    machine = _machine_in(S.SPEAKING)
    machine.force(S.ERROR, "device lost")
    assert machine.state == S.ERROR and machine.detail == "device lost"
    with pytest.raises(InvalidTransition):
        _machine_in(S.ERROR).force(S.LISTENING)


def test_mic_open_states() -> None:
    assert {S.WAKE_WORD_LISTENING, S.LISTENING, S.RECORDING} == set(MIC_OPEN)
    assert _machine_in(S.RECORDING).mic_open
    assert not _machine_in(S.THINKING).mic_open


# --- cancel token --------------------------------------------------------------------------------


def test_cancel_token() -> None:
    token = CancelToken()
    token.check()
    token.cancel("user")
    token.cancel("again")  # idempotent, first reason wins
    assert token.cancelled and token.reason == "user"
    with pytest.raises(Cancelled):
        token.check()


# --- settings ------------------------------------------------------------------------------------


def _store(tmp_path: Path) -> SettingsStore:
    db = Database(tmp_path / "t.db")
    db.migrate()
    return SettingsStore(db)


def test_voice_defaults_are_conservative() -> None:
    s = UserSettings()
    assert s.microphone_enabled is False  # nothing listens until the user opts in
    assert s.voice_mode == "push_to_talk"
    assert s.voice_stt_device == "auto" and s.voice_stt_model == "small"
    assert s.voice_barge_in is False and s.voice_speak_typed is False
    assert s.voice_wake_model_path is None
    assert s.wake_word_on_startup is False
    assert set(VOICE_SETTING_KEYS) <= set(UserSettings.model_fields)


def test_voice_settings_persist_and_clear(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.update(
        SettingsPatch(
            voice_input_device="USB Mic",
            voice_tts_voice="en_US-amy-medium",
            voice_silence_ms=1200,
            voice_stt_device="cpu",
            microphone_enabled=True,
        )
    )
    again = SettingsStore(store._db).get()  # a fresh store over the same database
    assert again.voice_input_device == "USB Mic" and again.voice_silence_ms == 1200
    assert again.voice_stt_device == "cpu" and again.microphone_enabled is True
    cleared = store.update(SettingsPatch.model_validate({"voice_input_device": None}))
    assert cleared.voice_input_device is None  # nullable voice fields can be reset to "default"
    assert cleared.voice_silence_ms == 1200


def test_settings_saved_before_english_only_are_kept_but_not_used(tmp_path: Path) -> None:
    old = _store(tmp_path)
    old.update(
        SettingsPatch(
            language="hinglish",
            voice_language="hi",
            voice_hinglish_voice="hindi",
            voice_tts_voice="hi_IN-priyamvada-medium",
            voice_stt_model="medium",
            voice_input_device="USB Mic",
            microphone_enabled=True,
        )
    )
    before = old.get()
    store = SettingsStore(old._db, english_only=True)
    s = store.get()
    assert (s.language, s.voice_language, s.voice_hinglish_voice) == ("en", "en", "english")
    assert s.voice_tts_voice is None
    assert s.voice_stt_model == "medium" and s.voice_input_device == "USB Mic"
    assert s.microphone_enabled is True
    changed = store.update(SettingsPatch(voice_silence_ms=1200))
    assert changed.language == "en" and changed.voice_silence_ms == 1200
    with pytest.raises(InvalidSettings, match="only English"):
        store.update(SettingsPatch(voice_language="hinglish"))
    # An earlier version, or a research build, still finds its own values in the database.
    assert old.get() == before.model_copy(update={"voice_silence_ms": 1200})


def test_a_chosen_english_voice_is_kept(tmp_path: Path) -> None:
    store = SettingsStore(_store(tmp_path)._db, english_only=True)
    assert store.update(SettingsPatch(voice_tts_voice="en_GB-alan-medium")).voice_tts_voice == (
        "en_GB-alan-medium"
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"voice_silence_ms": 100},
        {"voice_silence_ms": 99999},
        {"voice_max_record_s": 0},
        {"voice_max_record_s": 9999},
        {"voice_tts_speed": 5},
        {"voice_volume": 1.5},
        {"voice_stt_model": "large-v3"},
        {"voice_stt_device": "tpu"},
        {"voice_capture_rate": 44100},
        {"voice_ptt_shortcut": "Ctrl+Shift+"},
        {"voice_ptt_shortcut": "banana"},
        {"voice_wake_model_path": "C:/models/hey_zoro.exe"},
        {"voice_wake_model_path": "x\u0000.onnx"},
        {"voice_input_device": "bad\nname"},
        {"voice_tts_voice": "../../etc/passwd"},
        {"voice_wake_sensitivity": 2},
        {"voice_mode": "always_on"},
    ],
)
def test_invalid_voice_settings_rejected(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SettingsPatch.model_validate(bad)


@pytest.mark.parametrize("shortcut", ["Ctrl+Shift+Space", "Alt+M", "F9", "Ctrl+Alt+Shift+K"])
def test_valid_shortcuts(shortcut: str) -> None:
    assert SettingsPatch(voice_ptt_shortcut=shortcut).voice_ptt_shortcut == shortcut


def test_settings_patch_rejects_duplicate_provider_order() -> None:
    # Found by the first real test run: only UserSettings used to check this.
    with pytest.raises(ValidationError):
        SettingsPatch(fast_order=["groq", "groq"])  # type: ignore[list-item]
    assert SettingsPatch().changes() == {}


# --- client message schema -----------------------------------------------------------------------

_client = TypeAdapter(VoiceClientMessage)


@pytest.mark.parametrize(
    "raw",
    [
        '{"type": "voice.start"}',
        '{"type": "voice.start", "data": {"conversation_id": "abc-123"}}',
        '{"type": "voice.stop"}',
        '{"type": "voice.cancel"}',
        '{"type": "voice.interrupt"}',
        '{"type": "voice.retry"}',
        '{"type": "voice.status"}',
        '{"type": "voice.devices.refresh"}',
        '{"type": "voice.mode.set", "data": {"mode": "continuous", "active": true}}',
        '{"type": "voice.confirm", "data": {"transcript_id": "t1"}}',
        '{"type": "voice.context", "data": {"conversation_id": null}}',
        '{"type": "voice.device.select", "data": {"kind": "input", "device": "USB Mic"}}',
        '{"type": "voice.device.select", "data": {"kind": "output", "device": null}}',
        '{"type": "voice.configure", "data": {"settings": {"voice_volume": 0.5}}}',
    ],
)
def test_valid_client_messages(raw: str) -> None:
    _client.validate_json(raw)


@pytest.mark.parametrize(
    "raw",
    [
        '{"type": "voice.mode.set", "data": {"mode": "bogus"}}',
        '{"type": "voice.start", "data": {"conversation_id": "has space"}}',
        '{"type": "voice.start", "data": {"extra": 1}}',
        '{"type": "voice.confirm", "data": {}}',
        '{"type": "voice.confirm", "data": {"transcript_id": ""}}',
        '{"type": "voice.device.select", "data": {"kind": "speaker"}}',
        '{"type": "voice.configure", "data": {"settings": {"ai_mode": "auto"}}}',
        '{"type": "voice.configure", "data": {"settings": {"allow_paid": true}}}',
        '{"type": "voice.configure", "data": {"settings": {"voice_volume": 9}}}',
        '{"type": "voice.configure", "data": {"settings": {"cloud_consent_at": "x"}}}',
        '{"type": "voice.nope"}',
    ],
)
def test_invalid_client_messages(raw: str) -> None:
    with pytest.raises(ValidationError):
        _client.validate_json(raw)


# --- PCM helpers and fakes -----------------------------------------------------------------------


def test_pcm_helpers() -> None:
    assert pcm.rms(b"") == 0.0 and pcm.rms(b"\x00" * 640) == 0.0
    loud = pcm.tone(440, 0.1, 16000, amplitude=0.5)
    assert 0.3 < pcm.rms(loud) < 0.4  # a sine's RMS is amplitude / sqrt(2)
    assert pcm.duration_s(loud, 16000) == pytest.approx(0.1)
    assert pcm.rms(b"\x01") == 0.0  # a dangling odd byte is ignored, not an error
    assert pcm.peak(loud) == pytest.approx(0.5, abs=0.01)
    assert len(pcm.decimate(pcm.tone(100, 0.06, 48000), 3)) == len(pcm.tone(100, 0.06, 48000)) // 3
    assert pcm.scale(loud, 1.0) is loud
    assert pcm.rms(pcm.scale(loud, 0.5)) == pytest.approx(pcm.rms(loud) / 2, rel=0.02)
    assert pcm.peak(pcm.scale(loud, 10)) <= 1.0  # clipped, never wrapped around
    assert len(pcm.silence(0.5, 16000)) == 16000


def test_fake_backend_scripts_and_failures() -> None:
    backend = FakeAudioBackend()
    blocks = speech_blocks(0.1)
    assert len(blocks) == 5 and all(len(b) == 640 for b in blocks)
    assert [d.kind for d in backend.list_devices()].count("input") == 2
    received: list[bytes] = []
    backend.script = blocks
    handle = backend.open_input(None, 16000, 320, received.append, lambda _: None)
    handle.start()
    from zoro.voice.fakes import wait_until

    assert wait_until(lambda: len(received) >= 6)
    handle.close()
    assert received[:5] == blocks and not any(received[5])  # scripted speech, then silence
