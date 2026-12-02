import { describe, expect, it } from "vitest";

import { initialState, reducer, replyId, type ZoroState } from "./store";
import type { ServerEvent, VoiceSnapshot, VoiceState } from "./types";
import { formatDuration, reactorState, voiceCaption, voiceIsActive } from "./voiceState";

function snapshot(state: VoiceState, extra: Partial<VoiceSnapshot> = {}): VoiceSnapshot {
  return { state, detail: null, mic_active: false, enabled: true, mode: "push_to_talk", session_active: false, ...extra };
}

const stateEvent = (state: VoiceState, extra: Partial<VoiceSnapshot> = {}): ServerEvent => ({
  type: "voice.state",
  data: { ...snapshot(state, extra), previous: "idle" },
});

function apply(s: ZoroState, ...events: ServerEvent[]): ZoroState {
  return events.reduce((acc, event) => reducer(acc, { type: "server", event }), s);
}

describe("voice state in the store", () => {
  it("mirrors the backend voice state and never invents one", () => {
    expect(initialState.voice.snapshot).toBeNull();
    const s = apply(initialState, stateEvent("recording", { mic_active: true }));
    expect(s.voice.snapshot).toMatchObject({ state: "recording", mic_active: true });
  });

  it("takes the voice snapshot from hello, and drops stale transient state on reconnect", () => {
    let s = apply(
      initialState,
      stateEvent("recording", { mic_active: true }),
      { type: "voice.recording.started", data: { id: "r1", max_s: 30 } },
      { type: "voice.level", data: { level: 0.6, source: "mic" } },
      { type: "voice.error", data: { code: "x", message: "old", hint: null, recoverable: true } },
    );
    expect(s.voice.recording).not.toBeNull();
    s = apply(s, { type: "hello", data: { version: "0.3.0", state: { state: "idle", detail: null }, metrics: null, voice: snapshot("idle") } });
    expect(s.voice.snapshot?.state).toBe("idle");
    expect(s.voice.recording).toBeNull();
    expect(s.voice.level).toBe(0);
    expect(s.voice.error).toBeNull();
    s = apply(s, { type: "hello", data: { version: "0.3.0", state: { state: "idle", detail: null }, metrics: null } });
    expect(s.voice.snapshot).toBeNull(); // an older backend without voice
  });

  it("tracks a recording from start to stop with its length limit", () => {
    let s = apply(initialState, { type: "voice.recording.started", data: { id: "r1", max_s: 30 } });
    expect(s.voice.recording).toMatchObject({ id: "r1", maxS: 30 });
    s = apply(s, { type: "voice.recording.stopped", data: { id: "r1", duration_s: 2.1, reason: "silence" } });
    expect(s.voice.recording).toBeNull();
  });

  it("clamps the live level and zeroes it when voice stops using the audio", () => {
    let s = apply(initialState, stateEvent("recording"), { type: "voice.level", data: { level: 4, source: "mic" } });
    expect(s.voice.level).toBe(1);
    s = apply(s, stateEvent("transcribing"));
    expect(s.voice.level).toBe(0);
  });

  it("shows partial text while transcribing, then clears it", () => {
    let s = apply(initialState, stateEvent("transcribing"), { type: "voice.transcription.partial", data: { id: "t", text: "kal subah" } });
    expect(s.voice.partial).toBe("kal subah");
    s = apply(s, stateEvent("thinking"));
    expect(s.voice.partial).toBeNull();
  });

  it("turns a submitted transcript into a normal chat message and a streaming reply", () => {
    let s = apply(initialState, {
      type: "voice.transcription.completed",
      data: { id: "t1", text: "what time is it", language: "en", low_confidence: false, needs_confirmation: false, submitted: true, turn_id: "v123", device: "cpu", model: "small", fallback_reason: null },
    });
    expect(s.messages[0]).toMatchObject({ id: "v123", role: "user", text: "what time is it", source: "voice" });
    expect(s.messages[1]).toMatchObject({ id: replyId("v123"), role: "zoro", status: "streaming" });
    expect(s.activeTurn).toBe("v123");
    s = apply(
      s,
      { type: "chat.start", data: { id: "v123", conversation_id: "c1", language: "en", tier: "fast" } },
      { type: "chat.delta", data: { id: "v123", seq: 1, text: "It is noon." } },
      { type: "chat.done", data: { id: "v123", conversation_id: "c1", status: "complete", message_id: 2, usage: { input_tokens: 1, output_tokens: 1, cost_usd: 0 } } },
    );
    expect(s.messages.find((m) => m.id === replyId("v123"))).toMatchObject({ text: "It is noon.", status: "complete" });
    expect(s.activeTurn).toBeNull();
    expect(s.conversationId).toBe("c1");
  });

  it("holds an unsent transcript for confirmation, then clears it", () => {
    let s = apply(initialState, {
      type: "voice.transcription.completed",
      data: { id: "t2", text: "mumble", language: "en", low_confidence: true, needs_confirmation: true, submitted: false, turn_id: null, device: "cpu", model: "small", fallback_reason: null },
    });
    expect(s.messages).toEqual([]); // nothing is sent or shown as sent
    expect(s.voice.pending).toEqual({ id: "t2", text: "mumble", lowConfidence: true });
    s = apply(s, { type: "voice.transcription.discarded", data: { id: "t2" } });
    expect(s.voice.pending).toBeNull();
  });

  it("reports failures and errors, and clears an error when the backend recovers", () => {
    let s = apply(
      initialState,
      stateEvent("idle"),
      { type: "voice.transcription.failed", data: { id: "t", code: "empty", message: "I didn't hear anything.", hint: "Speak closer." } },
    );
    expect(s.voice.failure).toMatchObject({ code: "empty", hint: "Speak closer." });
    s = apply(
      s,
      { type: "voice.error", data: { code: "no_input_device", message: "No microphone", hint: "Plug one in", recoverable: true } },
      stateEvent("error", { detail: "No microphone" }),
    );
    expect(s.voice.error?.code).toBe("no_input_device");
    s = apply(s, stateEvent("idle")); // the backend's own recovery
    expect(s.voice.error).toBeNull();
    s = reducer(reducer(s, { type: "server", event: { type: "voice.notice", data: { code: "n", message: "No Hindi voice" } } }), { type: "voice.dismiss" });
    expect(s.voice.notice).toBeNull();
    expect(s.voice.failure).toBeNull();
  });

  it("starting a new recording clears the old problem", () => {
    const s = apply(
      initialState,
      { type: "voice.error", data: { code: "x", message: "m", hint: null, recoverable: true } },
      { type: "voice.transcription.failed", data: { id: "t", code: "empty", message: "m", hint: null } },
      { type: "voice.recording.started", data: { id: "r", max_s: 30 } },
    );
    expect(s.voice.error).toBeNull();
    expect(s.voice.failure).toBeNull();
  });

  it("keeps engines, devices, timings, downloads, sessions and wake events", () => {
    const engine = { engine: "x", status: "ok" as const, detail: "d", hint: null, info: {} };
    const s = apply(
      initialState,
      { type: "voice.engine.status", data: { stt: engine, tts: engine, wake: { ...engine, status: "not_configured" } } },
      { type: "voice.devices", data: { inputs: [], outputs: [], selected_input: null, selected_output: null, error: "no lib", hint: "install" } },
      { type: "voice.timing", data: { turn_id: "t", capture_ms: 1, transcribe_ms: 2, ai_first_token_ms: 3, ai_total_ms: 4, tts_first_audio_ms: 5, tts_total_ms: 6, playback_ms: 7 } },
      { type: "voice.model.progress", data: { model: "small", status: "downloading", bytes: 100, approx_total: 485_000_000 } },
      { type: "voice.session", data: { active: true, mode: "wake_word", reason: null } },
      { type: "voice.wakeword.detected", data: { score: 0.9, manual: false, during: "idle" } },
      { type: "voice.wakeword.timeout", data: { false_activations: 2 } },
    );
    expect(s.voice.engines?.wake.status).toBe("not_configured");
    expect(s.voice.devices?.error).toBe("no lib");
    expect(s.voice.timing?.playback_ms).toBe(7);
    expect(s.voice.download).toMatchObject({ model: "small", status: "downloading" });
    expect(s.voice.session).toEqual({ active: true, mode: "wake_word", reason: null });
    expect(s.voice.wake).toMatchObject({ manual: false, falseActivations: 2 });
    expect(s.voice.wake.lastAt).not.toBeNull();
  });

  it("applies settings pushed by the backend", () => {
    const settings = { microphone_enabled: true } as never;
    const s = apply(initialState, { type: "voice.settings", data: { settings } });
    expect(s.settings).toBe(settings);
  });
});

describe("what the reactor and caption show", () => {
  it.each([
    ["recording", "idle", "listening"],
    ["listening", "idle", "listening"],
    ["transcribing", "idle", "thinking"],
    ["thinking", "thinking", "thinking"],
    ["thinking", "executing", "executing"],
    ["speaking", "idle", "speaking"],
    ["error", "idle", "error"],
    ["idle", "thinking", "thinking"], // typed chat still drives the reactor
    ["idle", "idle", "idle"],
    ["wake_word_listening", "idle", "idle"],
    ["interrupted", "idle", "idle"],
    ["disabled", "idle", "idle"],
  ] as const)("voice %s with assistant %s shows %s", (voice, assistant, shown) => {
    expect(reactorState(assistant, voice)).toBe(shown);
  });

  it("knows which voice states the user can stop", () => {
    expect(["recording", "speaking", "thinking", "transcribing", "listening"].every((s) => voiceIsActive(s as VoiceState))).toBe(true);
    expect(["idle", "disabled", "error", "wake_word_listening", "interrupted"].some((s) => voiceIsActive(s as VoiceState))).toBe(false);
  });

  it("describes each state in words", () => {
    const view = (state: VoiceState, extra = {}) => ({ ...initialState.voice, snapshot: snapshot(state), ...extra });
    expect(voiceCaption(view("wake_word_listening"))).toBe("Listening for “Hey Zoro”");
    expect(voiceCaption(view("recording"))).toBe("Recording…");
    expect(voiceCaption(view("transcribing", { partial: "kal subah" }))).toBe("kal subah");
    expect(voiceCaption(view("transcribing"))).toBe("Transcribing…");
    expect(voiceCaption(view("speaking"))).toBe("Speaking…");
    expect(voiceCaption(view("idle"))).toBeNull();
    expect(voiceCaption({ ...initialState.voice, snapshot: snapshot("error", { detail: "Mic gone" }) })).toBe("Mic gone");
  });

  it("formats durations", () => {
    expect(formatDuration(0)).toBe("0:00");
    expect(formatDuration(7.9)).toBe("0:07");
    expect(formatDuration(75)).toBe("1:15");
    expect(formatDuration(-3)).toBe("0:00");
  });
});
