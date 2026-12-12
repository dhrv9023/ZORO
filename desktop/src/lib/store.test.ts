import { describe, expect, it } from "vitest";

import { CPU_HISTORY_LENGTH, initialState, reducer, replyId } from "./store";
import type { ServerEvent, SystemMetrics } from "./types";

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

  it("follows an action through its recorded states, even after the turn ended", () => {
    const step = (state: string) =>
      ({
        type: "server",
        event: {
          type: "action.updated",
          data: { turn_id: "a", id: "x1", call_id: "c1", description: "Open app: app = Chrome", state, cancel_requested: false },
        },
      }) as Parameters<typeof reducer>[1];
    let s = reducer(initialState, { type: "chat.sent", entry: { id: "a", role: "user", kind: "message", text: "open Chrome", at: 1 } });
    s = reducer(reducer(s, step("planning")), step("awaiting_approval"));
    expect(s.messages.at(-1)?.actions).toHaveLength(1);
    expect(s.messages.at(-1)?.actions?.[0].state).toBe("awaiting_approval");
    s = reducer({ ...s, activeTurn: null }, step("completed"));
    expect(s.messages.at(-1)?.actions?.map((a) => a.state)).toEqual(["completed"]);
    expect(reducer(initialState, step("completed")).messages).toEqual([]); // no chat entry is invented
  });

  it("streams a reply: route, ordered deltas, tools, done", () => {
    let s = reducer(initialState, {
      type: "chat.sent",
      entry: { id: "a", role: "user", kind: "message", text: "kitna RAM free hai?", at: 1 },
    });
    expect(s.activeTurn).toBe("a");
    const events: ServerEvent[] = [
      { type: "chat.start", data: { id: "a", conversation_id: "c1", language: "hinglish", tier: "fast" } },
      {
        type: "chat.route",
        data: { id: "a", provider: "ollama", provider_name: "Ollama (local)", model: "qwen2.5:3b", location: "local", cost_class: "free", billing_note: "Local", fallback_reason: null },
      },
      { type: "chat.tool", data: { id: "a", call_id: "t1", name: "get_system_status", status: "running" } },
      { type: "chat.tool", data: { id: "a", call_id: "t1", name: "get_system_status", status: "ok" } },
      { type: "chat.delta", data: { id: "a", seq: 1, text: "8 GB " } },
      { type: "chat.delta", data: { id: "a", seq: 1, text: "8 GB " } }, // duplicate ignored
      { type: "chat.delta", data: { id: "a", seq: 2, text: "free hai." } },
      {
        type: "chat.done",
        data: { id: "a", conversation_id: "c1", status: "complete", message_id: 2, usage: { input_tokens: 10, output_tokens: 4, cost_usd: 0 } },
      },
    ];
    for (const event of events) s = reducer(s, { type: "server", event });
    const reply = s.messages.find((m) => m.id === replyId("a"))!;
    expect(reply.text).toBe("8 GB free hai.");
    expect(reply.status).toBe("complete");
    expect(reply.route?.location).toBe("local");
    expect(reply.tools).toEqual([{ call_id: "t1", name: "get_system_status", status: "ok" }]);
    expect(s.activeTurn).toBeNull();
    expect(s.conversationId).toBe("c1");
  });

  it("marks partial replies and adds the error text", () => {
    let s = reducer(initialState, { type: "chat.sent", entry: { id: "b", role: "user", kind: "message", text: "hi", at: 1 } });
    s = reducer(s, { type: "server", event: { type: "chat.delta", data: { id: "b", seq: 1, text: "Hel" } } });
    s = reducer(s, {
      type: "server",
      event: { type: "chat.error", data: { id: "b", code: "offline", message: "Ollama is not running", partial: true } },
    });
    expect(s.messages.find((m) => m.id === replyId("b"))?.status).toBe("partial");
    expect(s.messages.at(-1)).toMatchObject({ kind: "error", text: "Ollama is not running" });
    expect(s.activeTurn).toBeNull();
  });

  it("drops the placeholder of a message refused as busy", () => {
    let s = reducer(initialState, { type: "chat.sent", entry: { id: "c", role: "user", kind: "message", text: "x", at: 1 } });
    s = reducer(s, { type: "server", event: { type: "chat.error", data: { id: "c", code: "busy", message: "busy", partial: false } } });
    expect(s.messages.some((m) => m.id === replyId("c"))).toBe(false);
    expect(s.activeTurn).toBeNull();
  });

  it("clears a stale live turn after reconnecting", () => {
    let s = reducer(initialState, { type: "chat.sent", entry: { id: "d", role: "user", kind: "message", text: "x", at: 1 } });
    s = reducer(s, { type: "server", event: { type: "hello", data: { version: "0.2.0", state: { state: "idle", detail: null }, metrics: null, busy: false } } });
    expect(s.activeTurn).toBeNull();
    expect(s.messages.find((m) => m.id === replyId("d"))?.status).toBe("error");
  });

  it("loads stored history and starts new conversations", () => {
    let s = reducer(initialState, {
      type: "conversation.loaded",
      conversationId: "c9",
      messages: [
        { id: 1, conversation_id: "c9", role: "user", content: "hello", status: "complete", provider: null, model: null, location: null, language: "en", tools: [], created_at: "2026-12-02T10:00:00Z" },
        { id: 2, conversation_id: "c9", role: "assistant", content: "Hi!", status: "complete", provider: "groq", model: "llama-3.1-8b-instant", location: "cloud", language: "en", tools: [{ name: "get_datetime", ok: true }], created_at: "2026-12-02T10:00:01Z" },
      ],
    });
    expect(s.conversationId).toBe("c9");
    expect(s.messages[1]).toMatchObject({ role: "zoro", text: "Hi!", route: { location: "cloud", model: "llama-3.1-8b-instant" } });
    s = reducer(s, { type: "conversation.new" });
    expect(s.messages).toEqual([]);
    expect(s.conversationId).toBeNull();
  });

  it("keeps the previous error unless one is given", () => {
    let s = reducer(initialState, { type: "connection", connection: "failed", error: "venv missing" });
    s = reducer(s, { type: "connection", connection: "offline" });
    expect(s.error).toBe("venv missing");
    s = reducer(s, { type: "connection", connection: "online", error: null });
    expect(s.error).toBeNull();
  });
});
