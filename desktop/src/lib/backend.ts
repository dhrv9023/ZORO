import { backendStatus } from "./platform";
import type {
  CloudProviderId,
  ConversationSummary,
  DeviceList,
  EngineStatus,
  KeyStatus,
  Memory,
  ModelView,
  ProviderId,
  ProviderPrefs,
  ProviderView,
  SettingsPatch,
  SttModelSize,
  StatusResponse,
  StoredMessage,
  SystemMetrics,
  UsageView,
  UserSettings,
  VoiceInfo,
  VoiceStatusResponse,
} from "./types";

export interface BackendInfo {
  baseUrl: string;
  wsUrl: string;
  token: string;
}

export function backendInfo(port: number, token: string): BackendInfo {
  return {
    baseUrl: `http://127.0.0.1:${port}`,
    wsUrl: `ws://127.0.0.1:${port}/ws?token=${encodeURIComponent(token)}`,
    token,
  };
}

export class BackendStartError extends Error {}

/** An HTTP error with the backend's human-readable `detail` when it sent one. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

/** Waits for the desktop shell to report the backend as ready. */
export async function waitForBackend(
  isCancelled: () => boolean,
  { timeoutMs = 60_000, pollMs = 500 } = {},
): Promise<BackendInfo> {
  const deadline = Date.now() + timeoutMs;
  while (!isCancelled()) {
    const status = await backendStatus();
    if (status.status === "ready") return backendInfo(status.port, status.token);
    if (status.status === "failed") throw new BackendStartError(status.error);
    if (Date.now() > deadline) {
      throw new BackendStartError(`Backend did not start within ${timeoutMs / 1000} s.`);
    }
    await new Promise((resolve) => setTimeout(resolve, pollMs));
  }
  throw new BackendStartError("Cancelled");
}

async function errorMessage(resp: Response): Promise<string> {
  try {
    const body = (await resp.json()) as { detail?: unknown };
    if (typeof body.detail === "string") return body.detail;
    if (Array.isArray(body.detail)) {
      return body.detail
        .map((d: { loc?: unknown[]; msg?: string }) => `${(d.loc ?? []).slice(1).join(".") || "value"}: ${d.msg ?? "invalid"}`)
        .join("; ");
    }
  } catch {
    // fall through to the generic message
  }
  return `HTTP ${resp.status}`;
}

export class ApiClient {
  constructor(private readonly info: BackendInfo) {}

  private async request<T>(method: string, path: string, body?: unknown, rawText?: string): Promise<T> {
    const headers: Record<string, string> = { Authorization: `Bearer ${this.info.token}` };
    let payload: string | undefined;
    if (rawText !== undefined) {
      headers["Content-Type"] = "text/plain";
      payload = rawText;
    } else if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      payload = JSON.stringify(body);
    }
    const resp = await fetch(`${this.info.baseUrl}${path}`, { method, headers, body: payload });
    if (!resp.ok) throw new ApiError(resp.status, await errorMessage(resp));
    if (resp.status === 204) return undefined as T;
    return (await resp.json()) as T;
  }

  status(): Promise<StatusResponse> {
    return this.request("GET", "/api/status");
  }

  metrics(): Promise<SystemMetrics> {
    return this.request("GET", "/api/system/metrics");
  }

  settings(): Promise<UserSettings> {
    return this.request("GET", "/api/settings");
  }

  updateSettings(patch: SettingsPatch): Promise<UserSettings> {
    return this.request("PATCH", "/api/settings", patch);
  }

  // conversations
  conversations(limit = 50): Promise<ConversationSummary[]> {
    return this.request("GET", `/api/conversations?limit=${limit}`);
  }

  conversationMessages(id: string): Promise<StoredMessage[]> {
    return this.request("GET", `/api/conversations/${encodeURIComponent(id)}/messages`);
  }

  deleteConversation(id: string): Promise<void> {
    return this.request("DELETE", `/api/conversations/${encodeURIComponent(id)}`);
  }

  // memories
  memories(query?: string): Promise<Memory[]> {
    const q = query ? `?q=${encodeURIComponent(query)}` : "";
    return this.request("GET", `/api/memories${q}`);
  }

  deleteMemory(id: number): Promise<void> {
    return this.request("DELETE", `/api/memories/${id}`);
  }

  // providers, keys, consent, usage
  providers(): Promise<ProviderView[]> {
    return this.request("GET", "/api/ai/providers");
  }

  patchProvider(id: ProviderId, patch: Partial<ProviderPrefs>): Promise<ProviderView> {
    return this.request("PATCH", `/api/ai/providers/${id}`, patch);
  }

  providerModels(id: ProviderId, refresh = false): Promise<ModelView[]> {
    return this.request("GET", `/api/ai/providers/${id}/models${refresh ? "?refresh=true" : ""}`);
  }

  testProvider(id: ProviderId): Promise<{ status: string; detail: string }> {
    return this.request("POST", `/api/ai/providers/${id}/test`);
  }

  /** Write-only: the key is sent once and never comes back. */
  putKey(id: CloudProviderId, key: string): Promise<KeyStatus> {
    return this.request("PUT", `/api/ai/keys/${id}`, undefined, key);
  }

  deleteKey(id: CloudProviderId): Promise<{ deleted: boolean; status: KeyStatus }> {
    return this.request("DELETE", `/api/ai/keys/${id}`);
  }

  giveCloudConsent(): Promise<{ cloud_consent_at: string }> {
    return this.request("POST", "/api/ai/cloud-consent", { accept: true });
  }

  revokeCloudConsent(): Promise<{ cloud_consent_at: null; ai_mode: "local_only" }> {
    return this.request("DELETE", "/api/ai/cloud-consent");
  }

  usage(): Promise<UsageView> {
    return this.request("GET", "/api/ai/usage");
  }

  // voice
  voiceStatus(): Promise<VoiceStatusResponse> {
    return this.request("GET", "/api/voice/status");
  }

  voiceDevices(): Promise<DeviceList> {
    return this.request("GET", "/api/voice/devices");
  }

  voiceVoices(): Promise<{ engine: string; status: EngineStatus; voices: VoiceInfo[] }> {
    return this.request("GET", "/api/voice/voices");
  }

  /** The caller must have shown the size and asked the user first: this is the consent. */
  downloadSttModel(model: SttModelSize): Promise<{ started: boolean; model: SttModelSize }> {
    return this.request("POST", "/api/voice/models/stt/download", { model, accept: true });
  }

  speakTest(text?: string): Promise<{ started: boolean }> {
    return this.request("POST", "/api/voice/speak-test", text ? { text } : {});
  }
}

/** The subset of the API the AI settings screens use (lets tests pass a fake). */
export type AiApi = Pick<
  ApiClient,
  | "providers"
  | "patchProvider"
  | "providerModels"
  | "testProvider"
  | "putKey"
  | "deleteKey"
  | "giveCloudConsent"
  | "revokeCloudConsent"
  | "usage"
  | "memories"
  | "deleteMemory"
>;

/** The subset of the API the voice settings screen uses (lets tests pass a fake). */
export type VoiceApi = Pick<
  ApiClient,
  "voiceStatus" | "voiceDevices" | "voiceVoices" | "downloadSttModel" | "speakTest"
>;
