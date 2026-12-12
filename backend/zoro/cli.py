"""`python -m zoro keys ...`: manage provider API keys without exposing them on screen."""

from __future__ import annotations

import asyncio
import getpass
import importlib
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from zoro.config import AppConfig
from zoro.intelligence.catalog import CATALOG, CLOUD_PROVIDER_IDS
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
    provider = argv[1]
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
    "       python -m zoro voice check <packages|model|voices>  exit 1 if something is missing\n"
    "       python -m zoro voice mic-test [secs] [--rate N]  speak and see the level\n"
    "       python -m zoro voice speak-test [text]  speak a sentence with the current settings\n"
    "       python -m zoro voice stt-test [secs]  record and transcribe (nothing is saved)\n"
    "       python -m zoro voice download-stt <tiny|base|small|medium> [--yes]\n"
    "       python -m zoro voice setup-wakeword   download openWakeWord's small feature models"
)


def _voice_settings(config: AppConfig) -> UserSettings:
    from zoro.memory.database import Database
    from zoro.memory.settings_store import SettingsStore, english_settings

    if not config.db_path.exists():
        return english_settings(UserSettings())

    db = Database(config.db_path)
    try:
        return SettingsStore(db, english_only=True).get()
    finally:
        db.close()


# Packages voice needs, with the optional extra that provides each. openWakeWord is only for the
# wake word, so its absence is reported but does not fail the check.
_REQUIRED_PACKAGES = (
    ("sounddevice", "voice-audio"),
    ("numpy", "voice-stt"),
    ("faster_whisper", "voice-stt"),
    ("ctranslate2", "voice-stt"),
    ("piper", "voice-tts"),
)
_OPTIONAL_PACKAGES = (("openwakeword", "voice-wake"),)


def voice_command(
    argv: list[str],
    engines: VoiceEngines | None = None,
    config: AppConfig | None = None,
    import_module: Callable[[str], Any] = importlib.import_module,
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
    if command == "check" and rest == ["packages"]:
        return _check_packages(import_module)
    if command == "check" and rest == ["model"]:
        return _check_model(config, settings)
    if command == "check" and rest == ["voices"]:
        return _check_voices(engines)
    if command == "mic-test":
        rate: int = settings.voice_capture_rate
        if "--rate" in rest:
            at = rest.index("--rate")
            value = rest[at + 1] if at + 1 < len(rest) else ""
            if value not in ("16000", "32000", "48000"):
                print(VOICE_USAGE, file=sys.stderr)
                return 2
            rate, rest = int(value), rest[:at] + rest[at + 2 :]
        return asyncio.run(_voice_mic_test(engines, settings, _seconds(rest, 5.0), rate))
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


def _check_packages(import_module: Callable[[str], Any]) -> int:
    """Imports each package for real: being installed does not mean its DLLs load."""
    failed = 0
    for name, extra in (*_REQUIRED_PACKAGES, *_OPTIONAL_PACKAGES):
        optional = (name, extra) in _OPTIONAL_PACKAGES
        try:
            import_module(name)
        except Exception as exc:  # ImportError, a missing DLL (OSError), a broken install
            label = "missing (optional)" if optional else "MISSING"
            print(f"{name:<15} {label}: {type(exc).__name__}: {exc}")
            print(f'{"":<15} install: pip install -e ".[{extra}]"')
            failed += not optional
        else:
            print(f"{name:<15} ok")
    return 1 if failed else 0


def _check_model(config: AppConfig, settings: UserSettings) -> int:
    from zoro.voice.config import STT_MODELS
    from zoro.voice.transcription import is_downloaded, model_dir

    size = settings.voice_stt_model
    if is_downloaded(config, size):
        print(f"Speech model '{size}' found in {model_dir(config, size)}")
        return 0
    print(
        f"Speech model '{size}' is MISSING (expected in {model_dir(config, size)}).\n"
        f"  About {STT_MODELS[size].approx_download_mb} MB. To download it (it asks first):\n"
        f"  python -m zoro voice download-stt {size}"
    )
    return 1


def _check_voices(engines: VoiceEngines) -> int:
    """Looks at the voice files only; whether Piper itself imports is the package check."""
    voices = engines.tts.voices()
    info = engines.tts.status().info
    for skipped in info.get("skipped", []):
        print(f"  unusable: {skipped}")
    if voices:
        print(f"Speech voices found: {', '.join(v.id for v in voices)}")
        return 0
    print(
        "No usable Piper voice files. A voice is two files, <name>.onnx and <name>.onnx.json, in "
        f"{info.get('voices_dir', 'the voices folder')}"
    )
    return 1


MIC_COUNTDOWN_S = 3  # time to get ready before the measurement starts
MIC_BLOCK_TIMEOUT_S = 2.0  # a working device delivers a block every 20 ms
MIC_FAILED = 3  # exit code for "the device did not work", as opposed to 1 for "no usable sound"


async def _voice_mic_test(
    engines: VoiceEngines, settings: UserSettings, seconds: float, rate: int
) -> int:
    """Records nothing: measures the level while the user speaks and says what that shows.

    Exit codes: 0 sound loud enough to count as speech, 1 silence or too quiet, 3 device failure.
    """
    from zoro.voice.audio_capture import MicStream, normalise_level
    from zoro.voice.audio_devices import snapshot_devices
    from zoro.voice.config import FRAME_MS, MIN_SPEECH_MS, SILENT_PEAK
    from zoro.voice.pcm import peak, rms
    from zoro.voice.vad import SENSITIVITY

    chosen = settings.voice_input_device
    inputs = snapshot_devices(engines.audio, chosen, None).inputs
    device = next((d for d in inputs if (d.name == chosen if chosen else d.is_default)), None)
    name = device.name if device else chosen or "system default"
    api = f", {device.host_api}" if device else ""
    print(f"Microphone : {name} ({'selected in Settings' if chosen else 'system default'}{api})")

    for left in range(MIC_COUNTDOWN_S, 0, -1):
        print(f"Get ready to speak... {left}", flush=True)
        await asyncio.sleep(1)

    stream = MicStream(engines.audio, chosen, rate)
    try:
        await stream.open()
    except VoiceError as exc:
        print(f"DEVICE FAILURE: could not open the microphone: {exc.message}\n  {exc.hint or ''}")
        return MIC_FAILED
    except Exception as exc:  # whatever the audio library raises must not end in a traceback
        print(f"DEVICE FAILURE: could not open the microphone: {type(exc).__name__}: {exc}")
        return MIC_FAILED

    threshold = SENSITIVITY[settings.voice_vad_sensitivity][1]
    wanted = int(seconds * 1000 / FRAME_MS)
    print(f"Sample rate: {stream.rate_used} Hz (requested {rate} Hz)")
    print(f"\n>>> SPEAK NOW, in a normal voice, for {seconds:.0f} seconds <<<\n", flush=True)
    squares, blocks, loud_blocks, loudest, top = 0.0, 0, 0, 0.0, 0.0
    window_rms, window_peak = 0.0, 0.0
    failure = ""
    try:
        while blocks < wanted:
            block = await asyncio.wait_for(stream.next_block(), MIC_BLOCK_TIMEOUT_S)
            level, high = rms(block), peak(block)
            blocks += 1
            squares += level * level
            loud_blocks += level >= threshold
            loudest, top = max(loudest, level), max(top, high)
            window_rms, window_peak = max(window_rms, level), max(window_peak, high)
            if blocks % 5 == 0:  # ten updates a second
                bar = "#" * int(normalise_level(window_rms) * 30)
                print(
                    f"\r  [{bar:<30}] rms {window_rms:.4f}  peak {window_peak:.4f}",
                    end="", flush=True,
                )
                window_rms, window_peak = 0.0, 0.0
    except TimeoutError:
        failure = f"no audio arrived for {MIC_BLOCK_TIMEOUT_S:g} s"
    except VoiceError as exc:
        failure = exc.message
    finally:
        await stream.close()

    average = (squares / blocks) ** 0.5 if blocks else 0.0
    loud_ms = loud_blocks * FRAME_MS
    print(
        f"\n\nBlocks received : {blocks} of {wanted} (dropped {stream.dropped})\n"
        f"RMS             : average {average:.4f}, loudest {loudest:.4f}  (full scale 1.0)\n"
        f"Peak            : {top:.4f}\n"
        f"Speech level    : {loud_ms} ms at or above {threshold:.4f} RMS "
        f"(sensitivity '{settings.voice_vad_sensitivity}')\n"
    )
    if failure:
        print(f"DEVICE FAILURE: {failure}. Check the connection and Windows Sound settings.")
        return MIC_FAILED
    if top <= SILENT_PEAK:
        print(
            "NO SIGNAL: the device works but delivers only silence. Check that it is not muted, that "
            "this is the right microphone, and Windows Settings > Privacy & security > Microphone."
        )
        return 1
    if loud_ms < MIN_SPEECH_MS:
        print(
            "TOO QUIET: audio is arriving but was not loud enough to count as speech. If you did "
            "speak, raise the input level in Windows Sound settings, move closer, or try "
            "--rate 48000."
        )
        return 1
    print(
        "SIGNAL DETECTED: sound loud enough to count as speech reached ZORO. This does not show "
        "that speech is understood; check that with 'voice stt-test'."
    )
    return 0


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
