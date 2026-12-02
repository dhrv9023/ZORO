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

export type AiMode = "local_only" | "auto" | "cloud_preferred" | "pinned";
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
  local_model: string;
  fast_order: CloudProviderId[];
  deep_order: CloudProviderId[];
  pinned_provider: ProviderId | null;
  pinned_model: string | null;
  history_retention_days: number;
}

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
export type ReplyStatus = "streaming" | "complete" | "partial" | "cancelled" | "error";

export interface ChatUsage {
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
}

export type ServerEvent =
  | { type: "hello"; data: { version: string; state: StateInfo; metrics: SystemMetrics | null; busy?: boolean } }
  | { type: "state"; data: StateInfo }
  | { type: "system.metrics"; data: SystemMetrics }
  | { type: "chat.start"; data: { id: string; conversation_id: string; language: string; tier: string } }
  | { type: "chat.route"; data: ChatRoute & { id: string } }
  | { type: "chat.delta"; data: { id: string; seq: number; text: string } }
  | { type: "chat.tool"; data: { id: string; call_id: string; name: string; status: ToolStatus } }
  | {
      type: "chat.done";
      data: { id: string; conversation_id: string; status: "complete" | "cancelled"; message_id: number | null; usage: ChatUsage };
    }
  | {
      type: "chat.error";
      data: { id: string; conversation_id?: string; code: string; message: string; partial: boolean };
    }
  | { type: "pong" }
  | { type: "error"; data: { message: string } };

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
  usage?: ChatUsage;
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
