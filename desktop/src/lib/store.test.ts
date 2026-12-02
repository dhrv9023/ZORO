import { describe, expect, it } from "vitest";

import { CPU_HISTORY_LENGTH, initialState, reducer } from "./store";
import type { SystemMetrics } from "./types";

function metrics(cpu: number): SystemMetrics {
  return {
    timestamp: 0,
    cpu_percent: cpu,
    cpu_count: 12,
    memory: { total: 16, used: 8, available: 8, percent: 50 },
    disk: { path: "C:\\", total: 100, used: 40, free: 60, percent: 40 },
    battery: null,
    gpu: null,
    uptime_s: 100,
    process_rss: 1,
  };
}

describe("reducer", () => {
  it("applies hello with state and metrics", () => {
    const next = reducer(initialState, {
      type: "server",
      event: { type: "hello", data: { version: "0.1.0", state: { state: "idle", detail: null }, metrics: metrics(12) } },
    });
    expect(next.version).toBe("0.1.0");
    expect(next.metrics?.cpu_percent).toBe(12);
    expect(next.cpuHistory).toEqual([12]);
  });

  it("caps CPU history", () => {
    let s = initialState;
    for (let i = 0; i < CPU_HISTORY_LENGTH + 15; i++) {
      s = reducer(s, { type: "server", event: { type: "system.metrics", data: metrics(i % 100) } });
    }
    expect(s.cpuHistory).toHaveLength(CPU_HISTORY_LENGTH);
    expect(s.cpuHistory.at(-1)).toBe((CPU_HISTORY_LENGTH + 14) % 100);
  });

  it("tracks assistant state changes", () => {
    const s = reducer(initialState, { type: "server", event: { type: "state", data: { state: "thinking", detail: "Planning" } } });
    expect(s.assistant).toEqual({ state: "thinking", detail: "Planning" });
  });

  it("appends user and system chat entries", () => {
    let s = reducer(initialState, {
      type: "chat.sent",
      entry: { id: "a", role: "user", kind: "message", text: "Zoro, kal 7 baje yaad dila dena", at: 1 },
    });
    s = reducer(s, { type: "server", event: { type: "chat.response", data: { reply_to: "a", text: "noted", kind: "system" } } });
    expect(s.messages.map((m) => [m.role, m.kind])).toEqual([
      ["user", "message"],
      ["zoro", "system"],
    ]);
  });

  it("keeps the previous error unless one is given", () => {
    let s = reducer(initialState, { type: "connection", connection: "failed", error: "venv missing" });
    s = reducer(s, { type: "connection", connection: "offline" });
    expect(s.error).toBe("venv missing");
    s = reducer(s, { type: "connection", connection: "online", error: null });
    expect(s.error).toBeNull();
  });
});
