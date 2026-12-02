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

export interface UserSettings {
  language: Language;
  start_minimised: boolean;
  wake_word_on_startup: boolean;
  microphone_enabled: boolean;
  reduce_motion: boolean;
}

export type ServerEvent =
  | { type: "hello"; data: { version: string; state: StateInfo; metrics: SystemMetrics | null } }
  | { type: "state"; data: StateInfo }
  | { type: "system.metrics"; data: SystemMetrics }
  | { type: "chat.response"; data: { reply_to: string; text: string; kind: "system" | "assistant" } }
  | { type: "pong" }
  | { type: "error"; data: { message: string } };

export interface ChatEntry {
  id: string;
  role: "user" | "zoro";
  kind: "message" | "system";
  text: string;
  at: number;
}
