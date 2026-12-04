# ZORO voice (Phase 3)

Voice is another way into the same assistant. What you say is turned into text on this PC, handed to
the same AI layer as typed chat (same history, memory, provider routing, budget guard, cloud consent
and tool permissions), and the reply is read aloud as it streams. There is no separate voice chatbot.

> **Status: code-complete, not hardware-verified.** The logic is tested against fake microphones,
> speakers and engines. Nothing here has been run with a real microphone, speaker, GPU,
> faster-whisper, Piper or openWakeWord. [Section 12](#12-verify-on-the-victus) says how to check each piece.
> **There is no "Hey Zoro" wake-word model**, so wake-word mode is off until you train one
> ([section 6](#6-wake-word-hey-zoro)). Push-to-talk and continuous conversation do not need it.

Contents: [1 Install](#1-install) · [2 Speech recognition](#2-speech-recognition-models) ·
[3 Voices](#3-voices-speech-output) · [4 Using voice](#4-using-voice) · [5 Languages](#5-english-hindi-and-hinglish) ·
[6 Wake word](#6-wake-word-hey-zoro) · [7 Settings](#7-settings-reference) · [8 REST API](#8-rest-api) ·
[9 WebSocket protocol](#9-websocket-protocol) · [10 Privacy and security](#10-privacy-and-security) ·
[11 Performance](#11-performance) · [12 Verify on the Victus](#12-verify-on-the-victus) ·
[13 Troubleshooting](#13-windows-troubleshooting) · [14 Known limitations](#14-known-limitations)

---

## 1. Install

Voice packages are optional. Text chat never needs them, and ZORO starts and works without them.

```powershell
.\scripts\setup.ps1 -Voice          # installs backend[voice] into backend\.venv
# or only what you need:
backend\.venv\Scripts\pip install -e "backend[voice-audio]"   # microphone + speaker (sounddevice)
backend\.venv\Scripts\pip install -e "backend[voice-stt]"     # faster-whisper, numpy
backend\.venv\Scripts\pip install -e "backend[voice-tts]"     # piper-tts
backend\.venv\Scripts\pip install -e "backend[voice-wake]"    # openwakeword, numpy
```

| Package | Used for | Licence (check before redistributing) | Assumption to verify on the Victus |
|---|---|---|---|
| `sounddevice` | Microphone and speaker through PortAudio | MIT (PortAudio: MIT-style) | The Windows wheel bundles PortAudio and opens 16 kHz on MME |
| `faster-whisper` (+ `ctranslate2`) | Speech to text, CPU or CUDA | MIT | `download_model(size, output_dir=...)` and `WhisperModel(..., local_files_only=True)` match the installed version; no PyTorch needed |
| `piper-tts` ≥ 1.3 | Text to speech, CPU | **GPL-3.0** (OHF-Voice/piper1-gpl). Each voice has its own licence: see its model card | `PiperVoice.load` / `synthesize(text, syn_config=SynthesisConfig(length_scale=...))`; 1.2's older API is also handled |
| `openwakeword` | Wake word | Apache-2.0 (its pre-trained models are CC BY-NC-SA) | Windows uses ONNX; needs its feature models (`python -m zoro voice setup-wakeword`) |
| `numpy` | Audio arrays for the two engines above | BSD | – |

None of these is installed system-wide. `setup.ps1 -Voice` only touches `backend\.venv`.

Where things live (override the base folder with `ZORO_DATA_DIR`):

```
%LOCALAPPDATA%\ZORO\models\whisper\<size>\   speech-recognition models (you download them)
%LOCALAPPDATA%\ZORO\voices\                  Piper voices: <name>.onnx + <name>.onnx.json
%LOCALAPPDATA%\ZORO\models\wakeword\         (optional) put your wake-word model here
```

### Verified setup on the target laptop (4 December 2026)

Windows 11, Ryzen 5 8645HS, RTX 2050 (4 GB), Python 3.13, faster-whisper 1.2.1, ctranslate2 4.9.1,
piper-tts 1.8.0, `nvidia-cublas-cu12` 12.9 and `nvidia-cudnn-cu12` 9.29.

```powershell
.\scripts\setup.ps1 -Voice -Gpu
cd backend
.\.venv\Scripts\python -m zoro voice download-stt small     # about 486 MB on disk
```

Then put the voices in `%LOCALAPPDATA%\ZORO\voices` (both files for each), from
<https://huggingface.co/rhasspy/piper-voices>:

| Voice | Language | Dataset licence |
|---|---|---|
| `en_US-ljspeech-medium` | English | Public domain |
| `hi_IN-priyamvada-medium` | Hindi | **CC BY-NC-SA 4.0**: personal, non-commercial use; do not bundle it |

Voices are not part of this repository. Measured, with `qwen2.5:3b` loaded in Ollama:

| Measure | CPU | GPU |
|---|---|---|
| Transcribing a 3-4 s clip (model loaded) | 3-4 s | 0.4-0.7 s |
| First transcription, including model load | 4-5 s | about 2 s |
| Audio submitted to first spoken word (warm) | about 3.7 s | about 1 s |

Peak GPU memory was 2.8 of 4 GB. These used synthesised speech as input, not a live voice, so they
say nothing about recognition accuracy on real speech.

### Live voice on the target laptop (4 December 2026)

| Attempt | Setting | ZORO heard | Result |
|---|---|---|---|
| English question | Automatic | "What is that day today?" | Close enough (confirmed by the speaker); answered aloud |
| Hinglish | Automatic | "TAHKIN NEWS BATAU", detected as Indonesian | Wrong; led to restricting automatic detection to English or Hindi |
| Hinglish, after that change | Automatic | "I think I accept it" (English, 0.44) | Wrong |
| Hinglish | Hinglish | "I am gal what abbey." | Wrong |

**Live Hinglish recognition is not reliable yet.** In every attempt the laptop microphone delivered exact
zeros around the words and only about 1 s of speech was detected, so the driver's noise suppression may be
clipping speech (not proven). Worth trying: turn off the microphone's audio enhancements in Windows, set
*Language you speak* to Hindi, or a larger model. Live Hindi has not been tried.

## 2. Speech recognition models

ZORO never downloads a model by itself. At first use the UI shows what you would get and asks:

| Model | Download* | GPU memory* | RAM on CPU* | Notes |
|---|---:|---:|---:|---|
| `tiny` | ~75 MB | ~0.4 GB | ~0.3 GB | Fastest. Hindi and Hinglish are noticeably worse |
| `base` | ~145 MB | ~0.5 GB | ~0.4 GB | Fine for short English commands |
| `small` (default) | ~485 MB | ~1.0 GB | ~0.9 GB | Recommended; fits beside a 3B Ollama model in 4 GB |
| `medium` | ~1.5 GB | ~2.0 GB | ~2.0 GB | Best accuracy; unload Ollama first on 4 GB of VRAM |

\*Estimates from the faster-whisper/CTranslate2 documentation, **not measured on your PC**. The UI
labels them as estimates; the only measured numbers it shows are the size on disk and your own timings.

Download from **Settings → Voice → Speech recognition → Download model** (a confirmation shows the
size, memory needs and whether it will use the GPU or the CPU), or from a terminal:

```powershell
backend\.venv\Scripts\python -m zoro voice download-stt small      # asks first; add --yes to skip the question
```

A download goes to `<size>.partial` and is moved into place only when complete. If it is interrupted,
run it again: it resumes. A partial download is never used.

**Device.** *Run on* is Automatic, CPU or GPU (CUDA). Automatic tries the GPU only if CTranslate2 reports
one *and* the model loads and runs; otherwise it uses the CPU (int8) and **shows why** ("the CUDA libraries
were not found", "the GPU ran out of memory…"). Having an NVIDIA GPU is never taken as proof that CUDA works.
After a GPU failure ZORO stays on the CPU until you choose another device setting or restart it.

## 3. Voices (speech output)

ZORO speaks with Piper voices that are **actually in the voices folder**. It lists exactly those, with the
language each declares, and never offers one that is not there.

1. Get a voice from the Piper voices collection (<https://huggingface.co/rhasspy/piper-voices>): both the
   `<name>.onnx` and `<name>.onnx.json` files.
2. Put both in `%LOCALAPPDATA%\ZORO\voices\`, then press **Refresh devices** (or reopen Settings).
3. Pick it in **Settings → Voice → Speech output**, press **Test voice**.

If you have no Hindi voice, Hindi replies are spoken with an English voice and ZORO tells you so. Whether a
Hindi voice exists in the collection, and how good it is, is for you to check. Nothing here assumes one.
Speed (0.5–2×) and volume are settings; both apply to the next sentence.

## 4. Using voice

Turn it on first: **Settings → Voice → Enable voice (microphone)**. Nothing listens before that, and
turning it off stops everything and unloads the models.

| Mode | How |
|---|---|
| **Push-to-talk** (always available) | Click the microphone button, or press the shortcut (default **Ctrl+Shift+Space**). Tap to start and tap to stop, or hold to talk and release. It also stops after a pause in your speech. **Esc** cancels. |
| **Continuous conversation** | Settings → Voice → Mode: Continuous, then **Start listening**. ZORO listens, answers, then listens again, until you say nothing for the *conversation timeout* or press **Stop listening**. The microphone is closed while ZORO thinks and speaks. |
| **Wake word** | Needs a "Hey Zoro" model ([section 6](#6-wake-word-hey-zoro)). Without one this mode explains what is missing and does nothing. |

The shortcut works while the ZORO window has focus (a system-wide hotkey is not part of this phase).

While it works the dock above the message box shows what the backend is doing: a red **Microphone on**
indicator whenever the microphone is truly open (also in the top bar), a timer and live waveform while
recording, partial text while transcribing, and **Stop** / **Stop speaking** / **Cancel** buttons.

- **Interrupting.** Press the mic button, the shortcut or **Esc** (or **Stop speaking**) while ZORO talks. The
  speaker stream is aborted (audio is written in 100 ms slices, so it stops within one slice plus whatever
  the device had buffered; not measured on real hardware), speech generation is cancelled, and the AI turn that your
  voice started is cancelled too (partial text is kept in the conversation as *cancelled*). A turn you typed is
  never cancelled by voice. Pressing **Stop** in the chat also silences speech.
- **Talk over ZORO** (off by default): *Let me interrupt by talking* keeps the microphone open while ZORO
  speaks. Without echo cancellation the speakers can trigger it, so use headphones.
- **Not sure what it heard?** If transcription was low-confidence, or *Send what I said automatically* is off,
  ZORO shows the text and waits: **Send**, **Retry transcription** (same recording, nothing is re-recorded) or
  **Discard**. Hands-free modes never send low-confidence speech.
- **Typed replies** are only read aloud if you turn on *Read typed replies aloud too*.
- If voice breaks (no microphone, a model missing, an engine failing), you get a message with what to do, and
  text chat keeps working.

## 5. English, Hindi and Hinglish

- **Hearing you.** Whisper detects the language per recording, or you can force one (Settings → Speech
  recognition → *Language you speak*; the default follows your response language). *Hinglish* decodes as
  Hindi with a Roman-script prompt to bias the output towards Latin letters. **That bias is untested**; Hindi
  speech may still come back in Devanagari. ZORO keeps the transcript exactly as heard and never translates it.
- **Answering.** The existing AI layer decides the reply language from your text (Devanagari → Hindi, Roman
  Hindi → Hinglish) and your language setting; voice does not change that.
- **Speaking.** English uses an English voice; Hindi uses a Hindi voice if one is installed; Hinglish uses the
  voice chosen under *Hinglish replies use* (English by default). Roman-script Hindi can sound odd with either
  kind of voice; try both.

## 6. Wake word ("Hey Zoro")

**ZORO ships no "Hey Zoro" model and none has been trained.** openWakeWord provides pre-trained phrases
such as "hey jarvis", not "Hey Zoro", and ZORO will not quietly substitute another phrase.

To use it you must:

1. Train a custom openWakeWord model for "hey zoro" (openWakeWord's synthetic-data training notebook; it needs
   Linux, Google Colab or WSL, not this Windows PC) and save the `.onnx` file.
2. `.\scripts\setup.ps1 -Voice`, then `backend\.venv\Scripts\python -m zoro voice setup-wakeword` (an explicit
   download of openWakeWord's small feature models).
3. Set **Settings → Voice → Wake word → Model file** to the `.onnx` path, choose Mode = Wake word, **Start listening**.

Until then the wake-word status reads *Not set up* and mode switching reports why it cannot start.

What is built and tested (against a fake detector): 80 ms frame handling, a gate that needs two consecutive
frames above the threshold and then a cooldown (so one phrase wakes once), sensitivity, **false activations**
(woken but no request within 6 s: counted and discarded, nothing is sent), and **manual activation** (the mic
button acts as if the phrase was heard). Detection is local: no audio leaves the PC.

## 7. Settings reference

All are in the existing settings store, changed through `PATCH /api/settings` (or `voice.configure` on the
socket, which accepts only these keys). Unknown keys and out-of-range values are rejected with 422.

| Key | Default | Range / values |
|---|---|---|
| `microphone_enabled` | `false` | Master switch and your explicit consent to listen |
| `voice_mode` | `push_to_talk` | `push_to_talk`, `continuous`, `wake_word` |
| `voice_input_device`, `voice_output_device` | `null` (system default) | A device name; `null` clears it |
| `voice_ptt_shortcut` | `Ctrl+Shift+Space` | Up to 3 of Ctrl/Alt/Shift/Meta, then Space, F1–F12, A–Z or 0–9 |
| `voice_language` | `inherit` | `inherit`, `auto`, `en`, `hi`, `hinglish` |
| `voice_stt_model` | `small` | `tiny`, `base`, `small`, `medium` |
| `voice_stt_device` | `auto` | `auto`, `cpu`, `cuda` |
| `voice_stt_compute` | `auto` | `auto`, `int8`, `int8_float16`, `float16` (`float16` is not valid on the CPU and becomes `int8`) |
| `voice_stt_quality` | `balanced` | `fast`, `balanced`, `accurate` (beam size 1 / 3 / 5) |
| `voice_capture_rate` | `16000` | `16000`, `32000`, `48000` (if 16 kHz is refused, 48 kHz is tried automatically) |
| `voice_silence_ms` | `900` | 300–5000 |
| `voice_max_record_s` | `30` | 3–120 (hard cap 120 s regardless) |
| `voice_vad_sensitivity` | `medium` | `low`, `medium`, `high` |
| `voice_conversation_timeout_s` | `30` | 5–300 |
| `voice_barge_in` | `false` | Keep the microphone open while ZORO speaks |
| `voice_auto_send` | `true` | `false`: always show the text and wait for Send |
| `voice_speak_typed` | `false` | Read typed replies aloud too |
| `voice_tts_engine` | `piper` | Engine id; an engine that is not installed is reported, never guessed |
| `voice_tts_voice` | `null` (automatic) | An installed voice id |
| `voice_hinglish_voice` | `english` | `english`, `hindi` |
| `voice_tts_speed` | `1.0` | 0.5–2.0 |
| `voice_volume` | `0.8` | 0–1 |
| `voice_wake_model_path` | `null` | A `.onnx` path |
| `voice_wake_sensitivity` | `0.5` | 0–1 (detection threshold 0.9 → 0.1) |
| `voice_wake_cooldown_s` | `2.0` | 0.5–30 |
| `wake_word_on_startup` | `false` | Start wake-word listening when ZORO starts (needs mode = wake word and a model) |

## 8. REST API

All routes need `Authorization: Bearer <token>`. Without it: 401.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/voice/status` | `{state, detail, mic_active, enabled, mode, session_active, engines{stt,tts,wake}, downloading, last_timing, pending_transcript, models[]}` |
| GET | `/api/voice/devices` | `{inputs[], outputs[], selected_input, selected_output, error, hint}`; `error`/`hint` explain a missing audio library |
| GET | `/api/voice/voices` | `{engine, status, voices[{id,name,language,language_code,quality,sample_rate,engine}]}` |
| GET | `/api/voice/models` | Speech-model catalog: `downloaded`, measured `installed_mb`, estimated sizes, `selected` |
| POST | `/api/voice/models/stt/download` | Body `{"model": "small", "accept": true}`. **400 without `accept: true`**; 409 if one is running. Progress arrives as `voice.model.progress` |
| POST | `/api/voice/speak-test` | Body `{"text"?, "language"?}`. 409 if voice is off or busy |
| GET | `/api/status` | Now includes a `voice` component: `not_configured` (off), `ok`, or `degraded` with what is missing |

An engine shown as `unavailable`/`model_missing` carries `hint`: the exact next step.

## 9. WebSocket protocol

Same socket as chat (`/ws?token=…`, Origin allow-list, token required). Every client message is validated;
an invalid one gets `{"type": "error", ...}`. **Audio is never sent over the socket.** Capture and playback
happen inside the backend; the UI only sends commands and receives events.

### Client → backend

| `type` | `data` |
|---|---|
| `voice.start` | `{conversation_id?}`: start push-to-talk (also manual wake). Omitted keeps the current conversation, `null` means a new one |
| `voice.stop` | `{}`: stop recording and transcribe |
| `voice.cancel` | `{}`: discard the recording / transcription / unsent transcript |
| `voice.interrupt` | `{}`: silence ZORO now (cancels a voice-started AI turn only) |
| `voice.retry` | `{}`: transcribe the last recording again |
| `voice.confirm` | `{transcript_id}`: send an unsent transcript |
| `voice.mode.set` | `{mode, active, conversation_id?}`: start/stop continuous or wake-word listening; also saves `voice_mode` |
| `voice.context` | `{conversation_id\|null}`: the conversation the window shows |
| `voice.device.select` | `{kind: "input"\|"output", device\|null}` |
| `voice.configure` | `{settings: {voice_*...}}`: voice keys only |
| `voice.status` / `voice.devices.refresh` | `{}`: ask for `voice.engine.status` / `voice.devices` |

### Backend → client

| `type` | `data` |
|---|---|
| `voice.state` | `{state, previous, detail, mic_active, enabled, mode, session_active}`: **the** source of truth; also in `hello.voice` |
| `voice.level` | `{level 0..1, source: "mic"\|"speaker"}` (about 15/s, droppable) |
| `voice.recording.started` / `.stopped` | `{id, max_s}` / `{id, duration_s, reason: silence\|manual\|max_duration\|no_speech\|cancelled}` |
| `voice.transcription.started` / `.partial` | `{id}` / `{id, text}` (text of the segments decoded so far) |
| `voice.transcription.completed` | `{id, text, language, language_probability, low_confidence, device, model, fallback_reason, elapsed_ms, needs_confirmation, submitted, turn_id}` |
| `voice.transcription.failed` / `.discarded` | `{id, code, message, hint}` / `{id}` |
| `voice.speech.started` / `.finished` / `.interrupted` | `{turn_id, voice, language}` / `{turn_id}` / `{turn_id, reason}` |
| `voice.wakeword.detected` / `.timeout` | `{score, manual, during}` / `{false_activations}` |
| `voice.session` | `{active, mode, reason}` |
| `voice.devices`, `voice.engine.status`, `voice.settings` | device list / `{stt,tts,wake}` / `{settings}` |
| `voice.model.progress` | `{model, status: downloading\|done\|failed, bytes, approx_total, message?, hint?}` |
| `voice.timing` | `{turn_id, capture_ms, transcribe_ms, ai_first_token_ms, ai_total_ms, tts_first_audio_ms, tts_total_ms, playback_ms}`: measured |
| `voice.notice` | `{code, message}`: e.g. no Hindi voice installed |
| `voice.error` | `{code, message, hint, recoverable}` |

A spoken message then produces the ordinary `chat.start`, `chat.route`, `chat.delta`, `chat.tool`,
`chat.done` / `chat.error` events with `id = turn_id`.

### Voice state machine

`disabled → idle → listening → recording → transcribing → thinking → speaking → idle`, plus
`wake_word_listening`, `interrupted` and `error`. Transitions are explicit and validated; an invalid one is
rejected and logged.

| From | May go to |
|---|---|
| `disabled` | `idle` |
| `idle` | `listening`, `recording`, `wake_word_listening`, `transcribing` (retry), `thinking` (confirm), `speaking` (typed reply / test), `error`, `disabled` |
| `wake_word_listening` | `listening`, `recording`, `idle`, `error`, `disabled` |
| `listening` | `recording`, `idle`, `wake_word_listening`, `error`, `disabled` |
| `recording` | `transcribing`, any resting state, `error`, `disabled` |
| `transcribing` | `thinking`, any resting state, `error`, `disabled` |
| `thinking` | `speaking`, `interrupted`, any resting state, `error`, `disabled` |
| `speaking` | `interrupted`, any resting state, `error`, `disabled` |
| `interrupted` | any resting state, `error`, `disabled` |
| `error` | `idle`, `disabled` (it also resets itself after 8 s, or when you press the mic) |

Resting states are `idle`, `listening` (continuous) and `wake_word_listening`.

Error codes: `voice_disabled`, `engine_unavailable`, `no_input_device`, `no_output_device`, `device_not_found`,
`device_disconnected`, `mic_permission_denied`, `audio_device_error`, `audio_too_large`, `model_missing`,
`model_download_failed`, `transcription_failed`, `gpu_oom`, `voice_not_found`, `no_voice`, `synthesis_failed`,
`wakeword_unavailable`, `busy`, `no_pending`, `nothing_to_retry`, `empty`, `low_confidence`.

## 10. Privacy and security

- **Off until you turn it on.** `microphone_enabled` defaults to false; no device is opened before that.
- **Local.** Capture, speech recognition, speech output and wake-word detection all run on this PC. The
  voice code imports no network client (a test checks this), and there is no cloud speech engine. The only
  network use is a model download that you start. A cloud AI provider being configured does **not** enable
  anything about audio.
- **The AI part is unchanged.** Your *text* goes wherever your AI mode sends typed text, under the same
  local-only default, cloud consent, paid opt-in and budget rules. Voice cannot change those settings.
- **Microphone indicator.** A red "Microphone on" indicator is shown whenever the microphone is truly open
  (dock and top bar), and a Stop control is always next to it.
- **No audio on disk.** Audio lives in memory only. The last recording is kept in memory for *Retry
  transcription* for at most 2 minutes, and is dropped when you disable voice or record again.
- **No raw audio or transcripts in logs.** Logs record only that a message of N characters was submitted.
- **Bounded input.** A recording stops at your limit (hard cap 120 s); the capture queue holds at most 20 s
  and drops its oldest audio; absurd blocks from a device are refused; the recogniser refuses oversize audio.
- **Same door.** Voice commands use the authenticated WebSocket (token, Origin allow-list); every
  `/api/voice` route needs the token.
- **Tools.** A tool the AI wants to run goes through the same registry and checks as typed chat.

## 11. Performance

- **Models load on first use** and are released when voice is turned off or ZORO exits; nothing loads at startup.
- **One model at a time.** Only one transcription runs at once; Piper keeps at most two voices loaded.
- **VRAM.** With 4 GB, Ollama's 3B model (~2.3 GB) plus Whisper `small` (~1 GB, estimate) fits. If it does not,
  set *Run on* to CPU, use `base`, or unload Ollama (`ollama stop qwen2.5:3b`). Whisper does not move
  Ollama's model out of VRAM for you.
- **Latency is measured, not promised.** After each spoken exchange Settings → Voice → Voice status shows
  capture, transcription, AI first word, AI total, first sound, speech generation and playback times from that
  exchange. Until you have spoken, it says "no data".
- Speech is generated one sentence ahead of playback, so ZORO starts speaking after the first sentence of the
  reply rather than after all of it.

## 12. Verify on the Victus

Run in PowerShell from the repository root. Each step says what should happen.

```powershell
# 1. One-time install (voice packages included). Expect: "Setup complete".
.\scripts\setup.ps1 -Voice

# 2. Everything that does not need hardware (lint, types, all tests, backend smoke test).
#    Note: Phase 2 code had ruff/mypy findings on its first run; see progress.md.
.\scripts\verify.ps1

# 3. What is installed, with no hardware used. Expect: engines "installed", CUDA devices >= 1 on the RTX 2050.
.\scripts\verify-voice.ps1 -Tests

# 4. Devices. Expect: your microphone(s) and speaker(s) listed, the default marked.
backend\.venv\Scripts\python -m zoro voice devices

# 5. Microphone. Speak for 3 s. Expect: a moving level bar, "peak level" > 0, "dropped 0".
backend\.venv\Scripts\python -m zoro voice mic-test 3

# 6. Models and voices (these download; the first asks first).
backend\.venv\Scripts\python -m zoro voice download-stt small
#    Put a Piper voice (.onnx + .onnx.json) in %LOCALAPPDATA%\ZORO\voices, then:
backend\.venv\Scripts\python -m zoro voice voices          # expect: your voice listed with its language
backend\.venv\Scripts\python -m zoro voice speak-test      # expect: you HEAR a sentence; "first audio after ... ms"

# 7. Speech recognition. Say a sentence in English, then Hindi, then Hinglish.
backend\.venv\Scripts\python -m zoro voice stt-test 6      # expect: your words, the language, "Ran on cuda|cpu in ... s"

# 8. The app. Expect: Voice settings load; enable the microphone; press Ctrl+Shift+Space and talk.
.\scripts\dev.ps1
```

Record in `progress.md` what actually happened. If step 7 says `GPU not used: ...`, that is the CUDA fallback
working; the reason is the thing to fix ([section 13](#13-windows-troubleshooting)).

Also test by hand: interrupt ZORO mid-sentence (button, shortcut, Esc); unplug the microphone while
recording; start continuous mode, answer twice, then stay silent; disable voice while it is speaking;
run with Ollama stopped (ZORO should say it cannot reach the model); close and reopen the window during a reply.

## 13. Windows troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| "The audio library could not be loaded" | `sounddevice` is not installed in the backend venv: `.\scripts\setup.ps1 -Voice`. |
| "Windows did not let ZORO open the microphone" | Settings → Privacy & security → Microphone: turn on *Microphone access* and *Let desktop apps access your microphone*, then restart ZORO. ZORO's own backend is a desktop app. |
| No microphone listed | Check Settings → System → Sound. ZORO lists the devices of Windows' default audio API (usually MME), whose names are cut at 31 characters. A device that is disabled in Windows does not appear. |
| "does not support the requested sample rate" | Set *Capture sample rate* to 48 kHz (ZORO also tries it automatically). |
| Speech model "needs a download" | Settings → Voice → Download model, or `python -m zoro voice download-stt small`. |
| "GPU not used: the CUDA libraries (cuBLAS/cuDNN) were not found" | faster-whisper's GPU path needs CUDA 12 cuBLAS and cuDNN 9: `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12` in the backend venv (see the faster-whisper README for the matching versions and any PATH step). Until then ZORO runs on the CPU. *Not verified here.* |
| "GPU ran out of memory" | Ollama or a game is using the VRAM. Pick CPU, a smaller model, or run `ollama stop <model>`. |
| First answer is slow | The speech model and Ollama's model load on first use. |
| ZORO cannot hear itself stop / keeps interrupting itself | Turn off *Let me interrupt by talking*, or use headphones. |
| Hindi sounds English | No Hindi Piper voice is installed (ZORO says so). Add one to the voices folder. |
| Hinglish text mispronounced | Try *Hinglish replies use* → the other option. |
| "Hey Zoro" does nothing | There is no model: [section 6](#6-wake-word-hey-zoro). The mic button works as a manual wake. |
| Shortcut does nothing | It only works while the ZORO window has focus, and not while Settings is open. Check it is not taken by another app. |
| "Piper is not installed" / "faster-whisper is not installed" | The matching extra is missing: see [section 1](#1-install). |
| `pip install` fails for `piper-tts` or `openwakeword` | Use Python 3.11 or 3.12 (wheels for these are most reliable there) and update pip. |

Logs: `%LOCALAPPDATA%\ZORO\logs\zoro.log` (no audio or transcripts; secrets redacted).

## 14. Known limitations

- Not run on real hardware; every dependency and Windows behaviour above is an assumption until step 12.
- No "Hey Zoro" model; wake-word mode is unavailable until you train one.
- Voice activity detection is energy-based: it cannot tell speech from other loud sounds, and steady loud
  noise needs the *Low* sensitivity.
- No echo cancellation: talking over ZORO (opt-in) works best with headphones.
- The shortcut is in-window only; there is no system-wide hotkey.
- Hinglish recognition (Roman-script output) and mixed-script pronunciation are untested.
- Speech-model memory/size figures are documentation estimates.
- Only the Piper engine exists. The engine interface is neutral, so another can be added without changing the rest.
- Voice replies to errors use fixed English phrases.
