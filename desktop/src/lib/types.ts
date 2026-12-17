export const ASSISTANT_STATES = [
  "idle",
  "listening",
  "thinking",
  "speaking",
  "executing",
  "error",
] as const;

export type AssistantState = (typeof ASSISTANT_STATES)[number];

export interface StateInfo {
  state: AssistantState;
  detail: string | null;
}

export interface SystemMetrics {
  timestamp: number;
  cpu_percent: number;
  cpu_count: number;
  memory: { total: number; used: number; available: number; percent: number };
  disk: { path: string; total: number; used: number; free: number; percent: number };
  battery: { percent: number; plugged_in: boolean; seconds_left: number | null } | null;
  gpu: {
    name: string;
    utilization_percent: number;
    memory_used_mb: number;
    memory_total_mb: number;
    temperature_c: number | null;
  } | null;
  uptime_s: number;
  process_rss: number;
}

export type ComponentStatus = "ok" | "degraded" | "unavailable" | "not_configured" | "not_implemented";

export interface ComponentHealth {
  name: string;
  status: ComponentStatus;
  detail: string;
}

export interface StatusResponse {
  version: string;
  uptime_s: number;
  state: StateInfo;
  components: ComponentHealth[];
}

export type Language = "auto" | "en" | "hi" | "hinglish";

export type AiMode = "local_only" | "hybrid" | "auto" | "cloud_preferred" | "pinned";
export type ProviderId = "ollama" | "groq" | "gemini" | "openrouter" | "claude" | "custom";
export type CloudProviderId = Exclude<ProviderId, "ollama">;
export type CostClass = "free" | "paid" | "unknown";
export type Location = "local" | "cloud";

export interface UserSettings {
  language: Language;
  start_minimised: boolean;
  wake_word_on_startup: boolean;
  microphone_enabled: boolean;
  reduce_motion: boolean;
  ai_mode: AiMode;
  cloud_consent_at: string | null;
  allow_paid: boolean;
  monthly_budget_usd: number;
  monthly_budget_inr: number;
  usd_inr_rate: number;
  local_model: string;
  fast_order: CloudProviderId[];
  deep_order: CloudProviderId[];
  pinned_provider: ProviderId | null;
  pinned_model: string | null;
  history_retention_days: number;

  // Phase 3: voice. `microphone_enabled` is the master switch and the explicit consent to listen.
  voice_mode: VoiceMode;
  voice_input_device: string | null;
  voice_output_device: string | null;
  voice_ptt_shortcut: string;
  voice_language: VoiceLanguage;
  voice_stt_model: SttModelSize;
  voice_stt_device: SttDevice;
  voice_stt_compute: SttCompute;
  voice_stt_quality: SttQuality;
  voice_capture_rate: 16000 | 32000 | 48000;
  voice_silence_ms: number;
  voice_max_record_s: number;
  voice_vad_sensitivity: "low" | "medium" | "high";
  voice_conversation_timeout_s: number;
  voice_barge_in: boolean;
  voice_auto_send: boolean;
  voice_speak_typed: boolean;
  voice_tts_engine: string;
  voice_tts_voice: string | null;
  voice_hinglish_voice: "english" | "hindi";
  voice_tts_speed: number;
  voice_volume: number;
  voice_wake_model_path: string | null;
  voice_wake_sensitivity: number;
  voice_wake_cooldown_s: number;
}

export type VoiceMode = "push_to_talk" | "continuous" | "wake_word";
export type VoiceLanguage = "inherit" | "auto" | "en" | "hi" | "hinglish";
export type SttModelSize = "tiny" | "base" | "small" | "medium";
export type SttDevice = "auto" | "cpu" | "cuda";
export type SttCompute = "auto" | "int8" | "int8_float16" | "float16";
export type SttQuality = "fast" | "balanced" | "accurate";

/** Fields the user can change through PATCH /api/settings (cloud_consent_at is internal). */
export type SettingsPatch = Partial<Omit<UserSettings, "cloud_consent_at">>;

export interface ChatRoute {
  provider: ProviderId;
  provider_name: string;
  model: string;
  location: Location;
  cost_class: CostClass;
  billing_note: string;
  fallback_reason: string | null;
}

export type ToolStatus = "running" | "ok" | "error";
/** Where an operation stands, exactly as the backend recorded it. */
export type ActionState =
  | "created" | "planning" | "awaiting_approval" | "ready" | "running" | "verifying"
  | "completed" | "partially_completed" | "failed" | "cancelled" | "unknown";

export interface ChatAction {
  id: string;
  call_id: string | null;
  description: string;
  state: ActionState;
  /** Why it ended, as recorded by the backend. */
  error_code?: string | null;
  cancel_requested: boolean;
}

export type ReplyStatus = "streaming" | "complete" | "partial" | "cancelled" | "error";

export interface ChatUsage {
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
}

export type ServerEvent =
  | {
      type: "hello";
      data: { version: string; state: StateInfo; metrics: SystemMetrics | null; busy?: boolean; voice?: VoiceSnapshot | null };
    }
  | { type: "state"; data: StateInfo }
  | { type: "system.metrics"; data: SystemMetrics }
  | { type: "chat.start"; data: { id: string; conversation_id: string; language: string; tier: string } }
  | { type: "chat.route"; data: ChatRoute & { id: string } }
  | { type: "chat.delta"; data: { id: string; seq: number; text: string } }
  | { type: "chat.tool"; data: { id: string; call_id: string; name: string; status: ToolStatus } }
  | { type: "action.updated"; data: ChatAction & { turn_id: string } }
  | {
      type: "chat.done";
      data: { id: string; conversation_id: string; status: "complete" | "cancelled"; message_id: number | null; usage: ChatUsage };
    }
  | {
      type: "chat.error";
      data: { id: string; conversation_id?: string; code: string; message: string; partial: boolean };
    }
  | { type: "pong" }
  | { type: "error"; data: { message: string } }
  | VoiceEvent;

export interface ChatTool {
  call_id: string;
  name: string;
  status: ToolStatus;
}

export interface ChatEntry {
  id: string;
  role: "user" | "zoro";
  kind: "message" | "system" | "error";
  text: string;
  at: number;
  status?: ReplyStatus;
  seq?: number;
  route?: ChatRoute;
  tools?: ChatTool[];
  actions?: ChatAction[];
  usage?: ChatUsage;
  /** Set on messages that were spoken rather than typed. */
  source?: "voice";
}

// --- REST shapes ------------------------------------------------------------------------

export interface KeyStatus {
  configured: boolean;
  source: "env" | "keyring" | null;
  error: string | null;
}

export interface ProviderPrefs {
  enabled: boolean;
  fast_model: string | null;
  deep_model: string | null;
  billing: "free_tier" | "free" | "paid" | null;
  input_price_per_mtok: number | null;
  output_price_per_mtok: number | null;
  base_url: string | null;
  display_name: string | null;
}

export interface ProviderView {
  id: ProviderId;
  name: string;
  location: Location;
  needs_key: boolean;
  default_billing: string;
  billing_note: string;
  privacy: { summary: string; policy_url: string | null };
  key: KeyStatus | null;
  prefs: ProviderPrefs;
  available: boolean;
  unavailable_reason: string | null;
}

export interface ModelView {
  id: string;
  name: string | null;
  context_window: number | null;
  cost_class: CostClass;
  input_per_mtok: number | null;
  output_per_mtok: number | null;
  billing_note: string;
}

export interface UsageView {
  usage: {
    month: string;
    paid_usd: number;
    providers: { provider: string; requests: number; input_tokens: number; output_tokens: number; cost_usd: number; estimated_requests: number }[];
  };
  monthly_budget_usd: number;
  remaining_usd: number;
  limit_inr: number;
  spent_inr: number;
  remaining_inr: number;
  allow_paid: boolean;
}

export interface ConversationSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface StoredMessage {
  id: number;
  conversation_id: string;
  role: "user" | "assistant" | "notice";
  content: string;
  status: "complete" | "partial" | "error" | "cancelled";
  provider: ProviderId | null;
  model: string | null;
  location: Location | null;
  language: string | null;
  tools: { name: string; ok: boolean }[];
  created_at: string;
}

export interface Memory {
  id: number;
  content: string;
  kind: "fact" | "preference" | "note";
  source: "assistant" | "user";
  created_at: string;
  updated_at: string;
  last_used_at: string | null;
}

// --- Voice (Phase 3) -----------------------------------------------------------------------

export const VOICE_STATES = [
  "disabled",
  "idle",
  "wake_word_listening",
  "listening",
  "recording",
  "transcribing",
  "thinking",
  "speaking",
  "interrupted",
  "error",
] as const;

export type VoiceState = (typeof VOICE_STATES)[number];

/** What the backend says the voice subsystem is doing. The UI never invents voice states. */
export interface VoiceSnapshot {
  state: VoiceState;
  detail: string | null;
  mic_active: boolean;
  enabled: boolean;
  mode: VoiceMode;
  session_active: boolean;
}

export interface AudioDevice {
  index: number;
  name: string;
  kind: "input" | "output";
  host_api: string;
  channels: number;
  default_sample_rate: number;
  is_default: boolean;
}

export interface DeviceList {
  inputs: AudioDevice[];
  outputs: AudioDevice[];
  selected_input: string | null;
  selected_output: string | null;
  error: string | null;
  hint: string | null;
}

export type EngineState = "ok" | "degraded" | "unavailable" | "not_configured" | "model_missing";

export interface EngineStatus {
  engine: string;
  status: EngineState;
  detail: string;
  hint: string | null;
  info: Record<string, unknown>;
}

export interface VoiceEngines {
  stt: EngineStatus;
  tts: EngineStatus;
  wake: EngineStatus;
}

export interface VoiceInfo {
  id: string;
  name: string;
  language: string;
  language_code: string;
  quality: string | null;
  sample_rate: number;
  engine: string;
}

export interface SttModelStatus {
  size: SttModelSize;
  repo: string;
  downloaded: boolean;
  installed_mb: number | null;
  approx_download_mb: number;
  approx_vram_mb: number;
  approx_ram_mb: number;
  note: string;
  selected: boolean;
}

export interface VoiceTiming {
  turn_id: string | null;
  capture_ms: number | null;
  transcribe_ms: number | null;
  ai_first_token_ms: number | null;
  ai_total_ms: number | null;
  tts_first_audio_ms: number | null;
  tts_total_ms: number | null;
  playback_ms: number | null;
}

export interface VoiceStatusResponse extends VoiceSnapshot {
  engines: VoiceEngines;
  downloading: SttModelSize | null;
  last_timing: VoiceTiming | null;
  pending_transcript: { id: string; text: string } | null;
  models: SttModelStatus[];
}

export interface VoiceErrorInfo {
  code: string;
  message: string;
  hint: string | null;
  recoverable: boolean;
}

export interface ModelProgress {
  model: SttModelSize;
  status: "downloading" | "done" | "failed";
  bytes: number | null;
  approx_total: number;
  message?: string;
  hint?: string | null;
}

export type VoiceEvent =
  | { type: "voice.state"; data: VoiceSnapshot & { previous: VoiceState } }
  | { type: "voice.level"; data: { level: number; source: "mic" | "speaker" } }
  | { type: "voice.devices"; data: DeviceList }
  | { type: "voice.engine.status"; data: VoiceEngines }
  | { type: "voice.settings"; data: { settings: UserSettings } }
  | { type: "voice.session"; data: { active: boolean; mode: VoiceMode; reason: string | null } }
  | { type: "voice.recording.started"; data: { id: string; max_s: number } }
  | { type: "voice.recording.stopped"; data: { id: string; duration_s: number; reason: string } }
  | { type: "voice.transcription.started"; data: { id: string } }
  | { type: "voice.transcription.partial"; data: { id: string; text: string } }
  | {
      type: "voice.transcription.completed";
      data: {
        id: string;
        text: string;
        language: string | null;
        low_confidence: boolean;
        needs_confirmation: boolean;
        submitted: boolean;
        turn_id: string | null;
        device: string | null;
        model: string | null;
        fallback_reason: string | null;
      };
    }
  | { type: "voice.transcription.failed"; data: { id: string; code: string; message: string; hint: string | null } }
  | { type: "voice.transcription.discarded"; data: { id: string } }
  | { type: "voice.speech.started"; data: { turn_id: string; voice: string; language: string } }
  | { type: "voice.speech.finished"; data: { turn_id: string } }
  | { type: "voice.speech.interrupted"; data: { turn_id: string; reason: string } }
  | { type: "voice.wakeword.detected"; data: { score: number | null; manual: boolean; during: string } }
  | { type: "voice.wakeword.timeout"; data: { false_activations: number } }
  | { type: "voice.notice"; data: { code: string; message: string } }
  | { type: "voice.error"; data: VoiceErrorInfo }
  | { type: "voice.timing"; data: VoiceTiming }
  | { type: "voice.model.progress"; data: ModelProgress };
