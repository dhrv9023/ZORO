import { useCallback, useEffect, useState, type KeyboardEvent, type ReactNode } from "react";

import type { VoiceApi } from "../lib/backend";
import { captureShortcut } from "../lib/shortcuts";
import type {
  EngineStatus,
  SettingsPatch,
  SttModelSize,
  SttModelStatus,
  UserSettings,
  VoiceInfo,
  VoiceLanguage,
  VoiceMode,
} from "../lib/types";
import type { VoiceView } from "../lib/voiceState";
import { Group, Toggle } from "./settingsParts";

export interface VoiceSettingsActions {
  setMode(mode: VoiceMode, active: boolean): void;
  refresh(): Promise<void>;
}

interface Props {
  settings: UserSettings;
  api: VoiceApi;
  view: VoiceView;
  onChange(patch: SettingsPatch): void;
  actions: VoiceSettingsActions;
}

const MODES: { value: VoiceMode; label: string }[] = [
  { value: "push_to_talk", label: "Push-to-talk" },
  { value: "continuous", label: "Continuous conversation" },
  { value: "wake_word", label: "Wake word (“Hey Zoro”)" },
];

const LANGUAGES: { value: VoiceLanguage; label: string }[] = [
  { value: "inherit", label: "Same as the response language" },
  { value: "auto", label: "Detect automatically" },
  { value: "en", label: "English" },
  { value: "hi", label: "हिन्दी (Hindi)" },
  { value: "hinglish", label: "Hinglish" },
];

const STATUS_TEXT: Record<EngineStatus["status"], string> = {
  ok: "Ready",
  degraded: "Working, with a limitation",
  unavailable: "Not available",
  not_configured: "Not set up",
  model_missing: "Needs a download",
};

function StatusLine({ label, status }: { label: string; status: EngineStatus | undefined }) {
  if (!status) return <p className="setting-hint">{label}: checking…</p>;
  return (
    <div className="voice-engine" data-status={status.status}>
      <span className="setting-label">
        {label}: <strong>{STATUS_TEXT[status.status]}</strong>
      </span>
      <span className="setting-hint">{status.detail}</span>
      {status.hint ? <span className="setting-hint">{status.hint}</span> : null}
    </div>
  );
}

function Slider({
  label, hint, value, min, max, step, format, onCommit,
}: {
  label: string;
  hint?: string;
  value: number;
  min: number;
  max: number;
  step: number;
  format(value: number): string;
  onCommit(value: number): void;
}) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  const commit = () => {
    if (draft !== value) onCommit(draft);
  };
  return (
    <label className="setting-row">
      <span>
        <span className="setting-label">{label}</span>
        {hint ? <span className="setting-hint">{hint}</span> : null}
      </span>
      <span className="slider">
        <input
          type="range"
          aria-label={label}
          min={min}
          max={max}
          step={step}
          value={draft}
          onChange={(e) => setDraft(Number(e.target.value))}
          onMouseUp={commit}
          onTouchEnd={commit}
          onKeyUp={commit}
          onBlur={commit}
        />
        <output>{format(draft)}</output>
      </span>
    </label>
  );
}

function Select<T extends string | number>({
  label, hint, value, options, onChange, disabled,
}: {
  label: string;
  hint?: ReactNode;
  value: T;
  options: { value: T; label: string }[];
  onChange(value: T): void;
  disabled?: boolean;
}) {
  return (
    <label className="setting-row">
      <span>
        <span className="setting-label">{label}</span>
        {hint ? <span className="setting-hint">{hint}</span> : null}
      </span>
      <select
        value={String(value)}
        disabled={disabled}
        onChange={(e) => {
          const picked = options.find((o) => String(o.value) === e.target.value);
          if (picked) onChange(picked.value);
        }}
      >
        {options.map((o) => (
          <option key={String(o.value)} value={String(o.value)}>
            {o.label}
          </option>
        ))}
      </select>
    </label>
  );
}

function deviceOptions(selected: string | null, names: string[]): { value: string; label: string }[] {
  const options = [{ value: "", label: "System default" }, ...names.map((n) => ({ value: n, label: n }))];
  if (selected && !names.includes(selected)) {
    options.push({ value: selected, label: `${selected} (not connected)` });
  }
  return options;
}

const mb = (value: number) => (value >= 1000 ? `${(value / 1000).toFixed(1)} GB` : `${Math.round(value)} MB`);
const seconds = (ms: number) => `${(ms / 1000).toFixed(1)} s`;

export function VoiceSettings({ settings, api, view, onChange, actions }: Props) {
  const [models, setModels] = useState<SttModelStatus[]>([]);
  const [voices, setVoices] = useState<VoiceInfo[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [asking, setAsking] = useState<SttModelSize | null>(null);
  const [shortcutHelp, setShortcutHelp] = useState<string | null>(null);
  const [action, setAction] = useState<string | null>(null);
  const [wakePath, setWakePath] = useState(settings.voice_wake_model_path ?? "");

  const load = useCallback(async () => {
    try {
      const [status, voiceList] = await Promise.all([api.voiceStatus(), api.voiceVoices()]);
      setModels(status.models);
      setVoices(voiceList.voices);
      setLoadError(null);
      await actions.refresh();
    } catch (error) {
      setLoadError(error instanceof Error ? error.message : String(error));
    }
  }, [api, actions]);

  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => setWakePath(settings.voice_wake_model_path ?? ""), [settings.voice_wake_model_path]);
  // A finished download changes what is installed.
  const downloadStatus = view.download?.status;
  useEffect(() => {
    if (downloadStatus === "done") void load();
  }, [downloadStatus, load]);

  const engines = view.engines;
  const devices = view.devices;
  const inputNames = devices?.inputs.map((d) => d.name) ?? [];
  const outputNames = devices?.outputs.map((d) => d.name) ?? [];
  const selectedModel = models.find((m) => m.size === settings.voice_stt_model);
  const sttInfo = engines?.stt.info ?? {};
  const runsOn = (sttInfo.loaded_device ?? sttInfo.planned_device) as string | undefined;
  const fallback = sttInfo.fallback_reason as string | null | undefined;
  const languagesInstalled = [...new Set((voices ?? []).map((v) => v.language_code))];
  const downloading = view.download?.status === "downloading" ? view.download : null;
  const timing = view.timing;

  const keyCapture = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Tab") return;
    e.preventDefault();
    const result = captureShortcut(e.nativeEvent);
    if (result === null) return;
    if ("error" in result) {
      setShortcutHelp(result.error);
    } else {
      setShortcutHelp(null);
      onChange({ voice_ptt_shortcut: result.shortcut });
    }
  };

  const runAction = (name: string, fn: () => Promise<unknown>) => {
    setAction(null);
    fn().catch((e: unknown) => setAction(`${name} failed: ${e instanceof Error ? e.message : String(e)}`));
  };

  return (
    <>
      <Group title="Voice">
        <Toggle
          label="Enable voice (microphone)"
          hint="ZORO listens only while this is on, only on this PC. Audio is never saved or sent anywhere by default."
          checked={settings.microphone_enabled}
          onChange={(v) => onChange({ microphone_enabled: v })}
        />
        {loadError ? (
          <p className="drawer-error" role="alert">Could not read the voice status: {loadError}</p>
        ) : null}
        <Select
          label="Mode"
          value={settings.voice_mode}
          options={MODES}
          onChange={(mode) => onChange({ voice_mode: mode })}
          hint="Push-to-talk always works. The others listen hands-free until you stop them."
        />
        {settings.voice_mode !== "push_to_talk" ? (
          <div className="setting-row">
            <span className="setting-hint">
              {view.session.active ? "Listening hands-free now." : "Not listening hands-free right now."}
            </span>
            <button
              type="button"
              className="chip"
              disabled={!settings.microphone_enabled}
              onClick={() => actions.setMode(settings.voice_mode, !view.session.active)}
            >
              {view.session.active ? "Stop listening" : "Start listening"}
            </button>
          </div>
        ) : null}
        <label className="setting-row">
          <span>
            <span className="setting-label">Push-to-talk shortcut</span>
            <span className="setting-hint">
              Click the box and press the keys. Tap to start and stop, or hold to talk. Works while ZORO is in focus.
            </span>
            {shortcutHelp ? <span className="setting-hint" role="alert">{shortcutHelp}</span> : null}
          </span>
          <input
            className="shortcut-input"
            aria-label="Push-to-talk shortcut"
            value={settings.voice_ptt_shortcut}
            readOnly
            onKeyDown={keyCapture}
          />
        </label>
      </Group>

      <Group title="Voice devices">
        {devices?.error ? (
          <p className="drawer-error" role="alert">
            {devices.error}
            {devices.hint ? <span className="setting-hint">{devices.hint}</span> : null}
          </p>
        ) : null}
        <Select
          label="Microphone"
          value={settings.voice_input_device ?? ""}
          options={deviceOptions(settings.voice_input_device, inputNames)}
          onChange={(name) => onChange({ voice_input_device: name || null })}
          hint={
            devices && !devices.error && inputNames.length === 0
              ? "No microphone was found. Plug one in, then press Refresh."
              : undefined
          }
        />
        <Select
          label="Speaker"
          value={settings.voice_output_device ?? ""}
          options={deviceOptions(settings.voice_output_device, outputNames)}
          onChange={(name) => onChange({ voice_output_device: name || null })}
        />
        <div className="setting-row">
          <span className="setting-hint">
            {devices ? `${inputNames.length} microphone(s), ${outputNames.length} speaker(s) found` : "Devices not read yet"}
          </span>
          <button type="button" className="chip" onClick={() => runAction("Refreshing devices", actions.refresh)}>
            Refresh devices
          </button>
        </div>
      </Group>

      <Group title="Speech recognition">
        <Select
          label="Model"
          value={settings.voice_stt_model}
          options={(["tiny", "base", "small", "medium"] as SttModelSize[]).map((size) => {
            const m = models.find((x) => x.size === size);
            return { value: size, label: m ? `${size}${m.downloaded ? " (downloaded)" : " (not downloaded)"}` : size };
          })}
          onChange={(size) => onChange({ voice_stt_model: size })}
          hint={selectedModel?.note}
        />
        {selectedModel ? (
          <div className="voice-model" data-downloaded={selectedModel.downloaded}>
            {selectedModel.downloaded ? (
              <p className="setting-hint">
                Downloaded: {selectedModel.installed_mb !== null ? `${mb(selectedModel.installed_mb)} on disk` : "installed"}.
              </p>
            ) : (
              <>
                <p className="setting-hint">
                  Not downloaded. ZORO will not download it unless you ask. About {mb(selectedModel.approx_download_mb)} (estimate).
                </p>
                {asking === selectedModel.size ? (
                  <div className="voice-consent" role="group" aria-label="Confirm model download">
                    <p>
                      Download the “{selectedModel.size}” speech model? It is about {mb(selectedModel.approx_download_mb)}{" "}
                      (estimate), and needs roughly {mb(selectedModel.approx_vram_mb)} of GPU memory or{" "}
                      {mb(selectedModel.approx_ram_mb)} of RAM. It will run on{" "}
                      {runsOn === "cuda" ? "the GPU" : runsOn === "cpu" ? "the CPU" : "the GPU if one works, otherwise the CPU"}.
                      Everything stays on this PC.
                    </p>
                    <span className="voice-actions">
                      <button
                        type="button"
                        className="chip"
                        onClick={() => {
                          setAsking(null);
                          runAction("Download", async () => {
                            await api.downloadSttModel(selectedModel.size);
                          });
                        }}
                      >
                        Download now
                      </button>
                      <button type="button" className="chip" onClick={() => setAsking(null)}>Not now</button>
                    </span>
                  </div>
                ) : (
                  <button
                    type="button"
                    className="chip"
                    disabled={downloading !== null}
                    onClick={() => setAsking(selectedModel.size)}
                  >
                    Download model
                  </button>
                )}
              </>
            )}
            {downloading ? (
              <p role="status" className="setting-hint">
                Downloading “{downloading.model}”: {downloading.bytes !== null ? mb(downloading.bytes / 1e6) : "starting"} of about{" "}
                {mb(downloading.approx_total / 1e6)} (estimate)…
              </p>
            ) : null}
            {view.download?.status === "failed" ? (
              <p className="drawer-error" role="alert">
                {view.download.message ?? "The download failed."}
                {view.download.hint ? <span className="setting-hint">{view.download.hint}</span> : null}
              </p>
            ) : null}
          </div>
        ) : null}
        <Select
          label="Run on"
          value={settings.voice_stt_device}
          options={[
            { value: "auto", label: "Automatic (GPU if it works)" },
            { value: "cpu", label: "CPU" },
            { value: "cuda", label: "GPU (CUDA)" },
          ]}
          onChange={(device) => onChange({ voice_stt_device: device })}
          hint={
            runsOn
              ? `Currently ${runsOn === "cuda" ? "GPU" : "CPU"}${fallback ? `. GPU not used: ${fallback}` : ""}`
              : undefined
          }
        />
        <Select
          label="Quality"
          value={settings.voice_stt_quality}
          options={[
            { value: "fast", label: "Fast (lowest latency)" },
            { value: "balanced", label: "Balanced" },
            { value: "accurate", label: "Accurate (slowest)" },
          ]}
          onChange={(quality) => onChange({ voice_stt_quality: quality })}
        />
        <Select
          label="Language you speak"
          value={settings.voice_language}
          options={LANGUAGES}
          onChange={(language) => onChange({ voice_language: language })}
        />
        <StatusLine label="Speech recognition" status={engines?.stt} />
      </Group>

      <Group title="Speech output">
        <Select
          label="Voice"
          value={settings.voice_tts_voice ?? ""}
          options={[
            { value: "", label: voices && voices.length > 0 ? "Automatic" : "No voices installed" },
            ...(voices ?? []).map((v) => ({ value: v.id, label: v.name })),
          ]}
          onChange={(id) => onChange({ voice_tts_voice: id || null })}
          hint={
            voices && voices.length > 0
              ? `Installed voice languages: ${languagesInstalled.join(", ")}.${
                  languagesInstalled.includes("hi") ? "" : " No Hindi voice is installed, so Hindi replies use an English voice."
                }`
              : undefined
          }
        />
        <Select
          label="Hinglish replies use"
          value={settings.voice_hinglish_voice}
          options={[
            { value: "english", label: "An English voice" },
            { value: "hindi", label: "A Hindi voice" },
          ]}
          onChange={(v) => onChange({ voice_hinglish_voice: v })}
          hint="Roman-script Hindi can sound odd either way; try both."
        />
        <Slider
          label="Speech speed"
          value={settings.voice_tts_speed}
          min={0.5}
          max={2}
          step={0.1}
          format={(v) => `${v.toFixed(1)}×`}
          onCommit={(v) => onChange({ voice_tts_speed: Math.round(v * 10) / 10 })}
        />
        <Slider
          label="Volume"
          value={settings.voice_volume}
          min={0}
          max={1}
          step={0.05}
          format={(v) => `${Math.round(v * 100)}%`}
          onCommit={(v) => onChange({ voice_volume: Math.round(v * 100) / 100 })}
        />
        <div className="setting-row">
          <span className="setting-hint">Plays a short sentence with these settings.</span>
          <button
            type="button"
            className="chip"
            disabled={!settings.microphone_enabled}
            onClick={() => runAction("Test voice", () => api.speakTest())}
          >
            Test voice
          </button>
        </div>
        <Toggle
          label="Read typed replies aloud too"
          hint="Off by default: only replies to things you said are spoken."
          checked={settings.voice_speak_typed}
          onChange={(v) => onChange({ voice_speak_typed: v })}
        />
        <StatusLine label="Speech output" status={engines?.tts} />
      </Group>

      <Group title="Listening">
        <Slider
          label="Silence before sending"
          hint="How long a pause ends what you are saying."
          value={settings.voice_silence_ms}
          min={300}
          max={5000}
          step={100}
          format={seconds}
          onCommit={(v) => onChange({ voice_silence_ms: v })}
        />
        <Slider
          label="Longest recording"
          value={settings.voice_max_record_s}
          min={3}
          max={120}
          step={1}
          format={(v) => `${v} s`}
          onCommit={(v) => onChange({ voice_max_record_s: v })}
        />
        <Select
          label="Noise sensitivity"
          hint="Lower it in a noisy room."
          value={settings.voice_vad_sensitivity}
          options={[
            { value: "low", label: "Low (noisy room)" },
            { value: "medium", label: "Medium" },
            { value: "high", label: "High (quiet room)" },
          ]}
          onChange={(v) => onChange({ voice_vad_sensitivity: v })}
        />
        <Slider
          label="Conversation timeout"
          hint="Hands-free listening stops after this much silence."
          value={settings.voice_conversation_timeout_s}
          min={5}
          max={300}
          step={5}
          format={(v) => `${v} s`}
          onCommit={(v) => onChange({ voice_conversation_timeout_s: v })}
        />
        <Toggle
          label="Send what I said automatically"
          hint="Off: ZORO shows what it heard and waits for you to press Send."
          checked={settings.voice_auto_send}
          onChange={(v) => onChange({ voice_auto_send: v })}
        />
        <Toggle
          label="Let me interrupt by talking"
          hint="Keeps the microphone open while ZORO speaks. Without echo cancellation it can hear itself: use headphones."
          checked={settings.voice_barge_in}
          onChange={(v) => onChange({ voice_barge_in: v })}
        />
        <Select
          label="Capture sample rate"
          value={settings.voice_capture_rate}
          options={[
            { value: 16000, label: "16 kHz (default)" },
            { value: 32000, label: "32 kHz" },
            { value: 48000, label: "48 kHz" },
          ]}
          onChange={(rate) => onChange({ voice_capture_rate: rate })}
        />
      </Group>

      <Group title="Wake word">
        <p className="setting-hint">
          ZORO does not include a “Hey Zoro” model. Until you train one and set its path here, wake-word mode stays
          off and push-to-talk is used.
        </p>
        <StatusLine label="Wake word" status={engines?.wake} />
        <label className="setting-row">
          <span>
            <span className="setting-label">Model file (.onnx)</span>
          </span>
          <input
            className="path-input"
            aria-label="Wake-word model path"
            value={wakePath}
            placeholder="C:\\path\\to\\hey_zoro.onnx"
            onChange={(e) => setWakePath(e.target.value)}
            onBlur={() => {
              const next = wakePath.trim() || null;
              if (next !== settings.voice_wake_model_path) onChange({ voice_wake_model_path: next });
            }}
          />
        </label>
        <Slider
          label="Wake-word sensitivity"
          hint="Higher wakes more easily, and more falsely."
          value={settings.voice_wake_sensitivity}
          min={0}
          max={1}
          step={0.05}
          format={(v) => `${Math.round(v * 100)}%`}
          onCommit={(v) => onChange({ voice_wake_sensitivity: Math.round(v * 100) / 100 })}
        />
        <Slider
          label="Cooldown after waking"
          value={settings.voice_wake_cooldown_s}
          min={0.5}
          max={30}
          step={0.5}
          format={(v) => `${v.toFixed(1)} s`}
          onCommit={(v) => onChange({ voice_wake_cooldown_s: v })}
        />
        <Toggle
          label="Listen for “Hey Zoro” at startup"
          hint="Only takes effect when the mode is Wake word and a model is set."
          checked={settings.wake_word_on_startup}
          onChange={(v) => onChange({ wake_word_on_startup: v })}
        />
        {view.wake.falseActivations > 0 ? (
          <p className="setting-hint">False activations this session: {view.wake.falseActivations}</p>
        ) : null}
      </Group>

      <Group title="Voice status">
        {action ? <p className="drawer-error" role="alert">{action}</p> : null}
        <dl className="facts">
          <div><dt>State</dt><dd>{view.snapshot?.state ?? "unknown"}</dd></div>
          <div><dt>Microphone</dt><dd>{view.snapshot?.mic_active ? "in use now" : "not in use"}</dd></div>
          <div><dt>Speech recognition runs on</dt><dd>{runsOn ? (runsOn === "cuda" ? "GPU" : "CPU") : "not loaded yet"}</dd></div>
          <div><dt>Last capture</dt><dd>{timing?.capture_ms != null ? seconds(timing.capture_ms) : "no data"}</dd></div>
          <div><dt>Last transcription</dt><dd>{timing?.transcribe_ms != null ? seconds(timing.transcribe_ms) : "no data"}</dd></div>
          <div><dt>AI first word</dt><dd>{timing?.ai_first_token_ms != null ? seconds(timing.ai_first_token_ms) : "no data"}</dd></div>
          <div><dt>AI reply</dt><dd>{timing?.ai_total_ms != null ? seconds(timing.ai_total_ms) : "no data"}</dd></div>
          <div><dt>First sound</dt><dd>{timing?.tts_first_audio_ms != null ? seconds(timing.tts_first_audio_ms) : "no data"}</dd></div>
          <div><dt>Speech generated in</dt><dd>{timing?.tts_total_ms != null ? seconds(timing.tts_total_ms) : "no data"}</dd></div>
          <div><dt>Spoken for</dt><dd>{timing?.playback_ms != null ? seconds(timing.playback_ms) : "no data"}</dd></div>
        </dl>
        <p className="setting-hint">These are measured from your last spoken exchange; nothing here is an estimate.</p>
      </Group>
    </>
  );
}
