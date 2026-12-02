"""`python -m zoro keys ...`: manage provider API keys without exposing them on screen."""

from __future__ import annotations

import asyncio
import getpass
import sys
from typing import TYPE_CHECKING, cast

from zoro.config import AppConfig
from zoro.intelligence.catalog import CATALOG, CLOUD_PROVIDER_IDS, CloudProviderId
from zoro.memory.settings_store import UserSettings
from zoro.security.keystore import InvalidKeyFormat, KeyStore, KeyStoreError
from zoro.voice.exceptions import VoiceError

if TYPE_CHECKING:
    from zoro.voice.manager import VoiceEngines

USAGE = (
    "usage: python -m zoro keys list\n"
    "       python -m zoro keys set <provider>\n"
    "       python -m zoro keys delete <provider>\n"
    f"providers: {', '.join(CLOUD_PROVIDER_IDS)}"
)


def keys_command(argv: list[str]) -> int:
    store = KeyStore(AppConfig())
    if argv == ["list"]:
        for provider in CLOUD_PROVIDER_IDS:
            status = store.status(provider)
            state = f"configured ({status.source})" if status.configured else "not set"
            if status.error:
                state = status.error
            print(f"{provider:<11} {CATALOG[provider].name:<28} {state}")
        return 0
    if len(argv) != 2 or argv[0] not in ("set", "delete") or argv[1] not in CLOUD_PROVIDER_IDS:
        print(USAGE, file=sys.stderr)
        return 2
    provider = cast(CloudProviderId, argv[1])
    try:
        if argv[0] == "delete":
            print("Removed." if store.delete(provider) else "No stored key.")
            return 0
        key = getpass.getpass(f"Paste the {CATALOG[provider].name} API key (input hidden): ")
        store.set(provider, key)
    except (InvalidKeyFormat, KeyStoreError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(
        "Saved to Windows Credential Manager. Enable the provider in ZORO's AI settings to use it."
    )
    return 0


# --- `python -m zoro voice ...` ------------------------------------------------------------------

VOICE_USAGE = (
    "usage: python -m zoro voice status           engine and device summary\n"
    "       python -m zoro voice devices          microphones and speakers\n"
    "       python -m zoro voice voices           installed speech voices\n"
    "       python -m zoro voice mic-test [secs]  open the microphone and show its level\n"
    "       python -m zoro voice speak-test [text]  speak a sentence with the current settings\n"
    "       python -m zoro voice stt-test [secs]  record and transcribe (nothing is saved)\n"
    "       python -m zoro voice download-stt <tiny|base|small|medium> [--yes]\n"
    "       python -m zoro voice setup-wakeword   download openWakeWord's small feature models"
)


def _voice_settings(config: AppConfig) -> UserSettings:
    if not config.db_path.exists():
        return UserSettings()
    from zoro.memory.database import Database
    from zoro.memory.settings_store import SettingsStore

    db = Database(config.db_path)
    try:
        return SettingsStore(db).get()
    finally:
        db.close()


def voice_command(
    argv: list[str], engines: VoiceEngines | None = None, config: AppConfig | None = None
) -> int:
    from zoro.voice.manager import build_default_engines

    config = config or AppConfig()
    engines = engines or build_default_engines(config)
    settings = _voice_settings(config)
    command, rest = (argv[0], argv[1:]) if argv else ("", [])
    if command == "devices":
        return _voice_devices(engines, settings)
    if command == "voices":
        return _voice_voices(engines)
    if command == "status":
        return _voice_status(engines, settings)
    if command == "mic-test":
        return asyncio.run(_voice_mic_test(engines, settings, _seconds(rest, 3.0)))
    if command == "speak-test":
        text = " ".join(rest) or "Hello, I am Zoro. This is how I sound."
        return asyncio.run(_voice_speak_test(engines, settings, text))
    if command == "stt-test":
        return asyncio.run(_voice_stt_test(engines, settings, _seconds(rest, 5.0)))
    if command == "download-stt":
        return asyncio.run(_voice_download(engines, config, rest))
    if command == "setup-wakeword":
        return _voice_setup_wakeword()
    print(VOICE_USAGE, file=sys.stderr)
    return 2


def _seconds(args: list[str], default: float) -> float:
    try:
        return min(30.0, max(1.0, float(args[0]))) if args else default
    except ValueError:
        return default


def _voice_devices(engines: VoiceEngines, settings: UserSettings) -> int:
    from zoro.voice.audio_devices import snapshot_devices

    snap = snapshot_devices(
        engines.audio, settings.voice_input_device, settings.voice_output_device
    )
    if snap.error:
        print(f"Audio unavailable: {snap.error}\n  {snap.hint or ''}")
        return 1
    for label, devices, chosen in (
        ("Microphones", snap.inputs, snap.selected_input),
        ("Speakers", snap.outputs, snap.selected_output),
    ):
        print(f"{label} (selected: {chosen or 'system default'})")
        for d in devices:
            mark = " [default]" if d.is_default else ""
            print(
                f"  {d.name}{mark}  ({d.host_api}, {d.channels} ch, {d.default_sample_rate:.0f} Hz)"
            )
    return 0


def _voice_voices(engines: VoiceEngines) -> int:
    status = engines.tts.status()
    print(f"{status.engine}: {status.status} - {status.detail}")
    if status.hint:
        print(f"  {status.hint}")
    for v in engines.tts.voices():
        print(f"  {v.id}  [{v.language}, {v.quality or '?'}, {v.sample_rate} Hz]")
    return 0 if status.status == "ok" else 1


def _voice_status(engines: VoiceEngines, settings: UserSettings) -> int:
    from zoro.voice.transcription import build_request

    stt = engines.stt.status(build_request(settings))
    tts = engines.tts.status()
    wake = engines.wake.status(settings.voice_wake_model_path) if engines.wake else None
    print(f"microphone enabled : {settings.microphone_enabled}")
    for label, st in (("speech recognition", stt), ("speech output", tts), ("wake word", wake)):
        if st is None:
            print(f"{label:<19}: not installed")
            continue
        print(f"{label:<19}: {st.status} - {st.detail}")
        if st.hint:
            print(f"{'':<19}  {st.hint}")
    return 0


async def _voice_mic_test(engines: VoiceEngines, settings: UserSettings, seconds: float) -> int:
    from zoro.voice.audio_capture import MicStream, normalise_level
    from zoro.voice.pcm import rms

    stream = MicStream(engines.audio, settings.voice_input_device, settings.voice_capture_rate)
    try:
        await stream.open()
    except VoiceError as exc:
        print(f"Could not open the microphone: {exc.message}\n  {exc.hint or ''}")
        return 1
    print(f"Microphone open at {stream.rate_used} Hz. Speak for {seconds:.0f} seconds...")
    peak, blocks = 0.0, 0
    try:
        for _ in range(int(seconds * 1000 / 20)):
            level = normalise_level(rms(await stream.next_block()))
            peak, blocks = max(peak, level), blocks + 1
            if blocks % 5 == 0:
                print(f"\r  level {'#' * int(level * 40):<40}", end="", flush=True)
    except VoiceError as exc:
        print(f"\nThe microphone stopped: {exc.message}")
        return 1
    finally:
        await stream.close()
    print(f"\nDone. {blocks} blocks, peak level {peak:.2f}, dropped {stream.dropped}.")
    return 0 if peak > 0 else 1


async def _voice_speak_test(engines: VoiceEngines, settings: UserSettings, text: str) -> int:
    from zoro.voice.playback import Player
    from zoro.voice.speech import SpeechPipeline, choose_voice

    choice = choose_voice(engines.tts.voices(), settings.voice_tts_voice, "en")
    if choice.voice is None:
        print(f"No speech voice is installed. {engines.tts.status().hint or ''}")
        return 1
    player = Player(
        engines.audio, lambda: settings.voice_output_device, lambda: settings.voice_volume
    )
    pipeline = SpeechPipeline(engines.tts, player, choice.voice, settings.voice_tts_speed)
    pipeline.start()
    pipeline.feed(text)
    pipeline.end_text()
    outcome = await pipeline.wait()
    if outcome.status == "failed" and outcome.error is not None:
        print(f"Speech failed: {outcome.error.message}\n  {outcome.error.hint or ''}")
        return 1
    t = outcome.timing
    print(
        f"Spoke with {choice.voice.id}: first audio after {t.tts_first_audio_ms} ms, "
        f"played for {t.playback_ms} ms."
    )
    return 0


async def _voice_stt_test(engines: VoiceEngines, settings: UserSettings, seconds: float) -> int:
    from zoro.voice.audio_capture import MicStream, Recorder
    from zoro.voice.cancel import CancelToken
    from zoro.voice.transcription import build_request

    stream = MicStream(engines.audio, settings.voice_input_device, settings.voice_capture_rate)
    try:
        await stream.open()
        print(f"Speak now ({seconds:.0f} s max)...")
        rec = await Recorder(
            stream,
            silence_ms=settings.voice_silence_ms,
            max_seconds=int(seconds),
            sensitivity=settings.voice_vad_sensitivity,
            start_recording=True,
        ).record(CancelToken())
    except VoiceError as exc:
        print(f"Recording failed: {exc.message}\n  {exc.hint or ''}")
        return 1
    finally:
        await stream.close()
    print(f"Recorded {rec.duration_s:.1f} s ({rec.speech_ms} ms of speech). Transcribing...")
    try:
        result = await engines.stt.transcribe(rec.pcm, build_request(settings), CancelToken())
    except VoiceError as exc:
        print(f"Transcription failed: {exc.message}\n  {exc.hint or ''}")
        return 1
    print(
        f"Text: {result.text!r}\nLanguage: {result.language} ({result.language_probability})\n"
        f"Ran on {result.device} in {result.elapsed_s:.2f} s"
        + (f" (GPU not used: {result.fallback_reason})" if result.fallback_reason else "")
    )
    return 0


async def _voice_download(engines: VoiceEngines, config: AppConfig, args: list[str]) -> int:
    from zoro.voice.cancel import CancelToken
    from zoro.voice.config import STT_MODELS

    sizes = [a for a in args if not a.startswith("--")]
    if len(sizes) != 1 or sizes[0] not in STT_MODELS or engines.downloader is None:
        print(VOICE_USAGE, file=sys.stderr)
        return 2
    info = STT_MODELS[sizes[0]]
    print(
        f"The '{info.size}' speech model is about {info.approx_download_mb} MB "
        f"(roughly {info.approx_vram_mb} MB of GPU memory, "
        f"or {info.approx_ram_mb} MB of RAM on the CPU). "
        f"It will be saved under {config.data_dir / 'models'}."
    )
    if "--yes" not in args and input("Download it now? [y/N] ").strip().lower() not in ("y", "yes"):
        print("Cancelled.")
        return 1
    try:
        await engines.downloader.download(
            sizes[0],
            CancelToken(),
            lambda done, total: print(
                f"\r  {done / 1e6:.0f} of about {total / 1e6:.0f} MB", end="", flush=True
            ),
        )
    except VoiceError as exc:
        print(f"\nDownload failed: {exc.message}\n  {exc.hint or ''}")
        return 1
    print("\nDone.")
    return 0


def _voice_setup_wakeword() -> int:
    from zoro.voice.wakeword import WAKE_INSTALL_HINT, download_feature_models

    try:
        print(download_feature_models())
    except ImportError:
        print(f"openWakeWord is not installed. {WAKE_INSTALL_HINT}")
        return 1
    except Exception as exc:
        print(f"Download failed: {exc}")
        return 1
    return 0
