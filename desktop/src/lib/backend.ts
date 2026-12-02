import { backendStatus } from "./platform";
import type { StatusResponse, SystemMetrics, UserSettings } from "./types";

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

export class ApiClient {
  constructor(private readonly info: BackendInfo) {}

  private async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    const resp = await fetch(`${this.info.baseUrl}${path}`, {
      method,
      headers: {
        Authorization: `Bearer ${this.info.token}`,
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!resp.ok) throw new Error(`${method} ${path} failed: HTTP ${resp.status}`);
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

  updateSettings(patch: Partial<UserSettings>): Promise<UserSettings> {
    return this.request("PATCH", "/api/settings", patch);
  }
}
