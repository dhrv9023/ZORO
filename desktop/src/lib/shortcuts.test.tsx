import { fireEvent, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { captureShortcut, keyName, matchesShortcut, parseShortcut } from "./shortcuts";
import type { VoiceState } from "./types";
import { HOLD_MS, useVoiceShortcuts, type VoiceShortcutOptions } from "./useVoiceShortcuts";

const key = (init: KeyboardEventInit & { code: string; key: string }) => new KeyboardEvent("keydown", init);

describe("shortcut parsing", () => {
  it("accepts what the backend accepts and rejects the rest", () => {
    expect(parseShortcut("Ctrl+Shift+Space")).toEqual({ ctrl: true, alt: false, shift: true, meta: false, key: "Space" });
    expect(parseShortcut("Alt+m")).toMatchObject({ alt: true, key: "M" }); // like the backend, either case
    expect(parseShortcut("Alt+M")).toMatchObject({ alt: true, key: "M" });
    expect(parseShortcut("F9")).toMatchObject({ key: "F9" });
    for (const bad of ["", "Ctrl+", "Ctrl+Shift+", "banana", "Ctrl+F13", "Ctrl+Alt+Shift+Meta+K", "Ctrl+Enter"]) {
      expect(parseShortcut(bad)).toBeNull();
    }
  });

  it("names keys independent of the keyboard layout", () => {
    expect(keyName({ code: "KeyM", key: "m" })).toBe("M");
    expect(keyName({ code: "KeyM", key: "म" })).toBe("M");
    expect(keyName({ code: "Digit5", key: "5" })).toBe("5");
    expect(keyName({ code: "Space", key: " " })).toBe("Space");
    expect(keyName({ code: "F12", key: "F12" })).toBe("F12");
    expect(keyName({ code: "Enter", key: "Enter" })).toBeNull();
  });

  it("matches only the exact modifier set", () => {
    const shortcut = parseShortcut("Ctrl+Shift+Space")!;
    expect(matchesShortcut(key({ code: "Space", key: " ", ctrlKey: true, shiftKey: true }), shortcut)).toBe(true);
    expect(matchesShortcut(key({ code: "Space", key: " ", ctrlKey: true }), shortcut)).toBe(false);
    expect(matchesShortcut(key({ code: "Space", key: " ", ctrlKey: true, shiftKey: true, altKey: true }), shortcut)).toBe(false);
  });

  it("captures a new shortcut and refuses ones that would break typing", () => {
    expect(captureShortcut(key({ code: "ControlLeft", key: "Control", ctrlKey: true }))).toBeNull(); // still holding modifiers
    expect(captureShortcut(key({ code: "KeyK", key: "k", ctrlKey: true, altKey: true }))).toEqual({ shortcut: "Ctrl+Alt+K" });
    expect(captureShortcut(key({ code: "F9", key: "F9" }))).toEqual({ shortcut: "F9" });
    expect(captureShortcut(key({ code: "KeyK", key: "k" }))).toMatchObject({ error: expect.stringContaining("Ctrl") });
    expect(captureShortcut(key({ code: "Enter", key: "Enter", ctrlKey: true }))).toMatchObject({ error: expect.any(String) });
  });
});

describe("useVoiceShortcuts", () => {
  afterEach(() => vi.useRealTimers());

  function setup(state: VoiceState | null, overrides: Partial<VoiceShortcutOptions> = {}) {
    const calls = { start: vi.fn(), stop: vi.fn(), cancel: vi.fn(), interrupt: vi.fn() };
    const options: VoiceShortcutOptions = {
      enabled: true,
      shortcut: "Ctrl+Shift+Space",
      state,
      blocked: false,
      onStart: calls.start,
      onStop: calls.stop,
      onCancel: calls.cancel,
      onInterrupt: calls.interrupt,
      ...overrides,
    };
    const hook = renderHook((props: VoiceShortcutOptions) => useVoiceShortcuts(props), { initialProps: options });
    return { calls, options, hook };
  }

  const press = (extra: KeyboardEventInit = {}) => fireEvent.keyDown(window, { code: "Space", key: " ", ctrlKey: true, shiftKey: true, ...extra });
  const release = () => fireEvent.keyUp(window, { code: "Space", key: " ", ctrlKey: true, shiftKey: true });

  it("starts recording from idle, stops it when already recording, and interrupts speech", () => {
    const idle = setup("idle");
    press();
    expect(idle.calls.start).toHaveBeenCalledTimes(1);
    idle.hook.unmount();

    const recording = setup("recording");
    press();
    expect(recording.calls.stop).toHaveBeenCalledTimes(1);
    expect(recording.calls.start).not.toHaveBeenCalled();
    recording.hook.unmount();

    const speaking = setup("speaking");
    press();
    expect(speaking.calls.interrupt).toHaveBeenCalledTimes(1);
    speaking.hook.unmount();
  });

  it("ignores key repeat and keys that are not the shortcut", () => {
    const { calls } = setup("idle");
    press({ repeat: true });
    fireEvent.keyDown(window, { code: "KeyA", key: "a" });
    fireEvent.keyDown(window, { code: "Space", key: " " }); // no modifiers
    expect(calls.start).not.toHaveBeenCalled();
  });

  it("hold-to-talk: releasing after a long hold stops, a quick tap keeps recording", () => {
    vi.useFakeTimers();
    const held = setup("idle");
    press();
    vi.advanceTimersByTime(HOLD_MS + 100);
    release();
    expect(held.calls.stop).toHaveBeenCalledTimes(1);
    held.hook.unmount();

    const tapped = setup("idle");
    press();
    vi.advanceTimersByTime(100);
    release();
    expect(tapped.calls.stop).not.toHaveBeenCalled(); // toggle style: press again to stop
  });

  it("Escape cancels a recording or silences ZORO, and does nothing otherwise", () => {
    const states: [VoiceState, "cancel" | "interrupt" | null][] = [
      ["recording", "cancel"], ["listening", "cancel"], ["transcribing", "cancel"],
      ["thinking", "interrupt"], ["speaking", "interrupt"], ["idle", null], ["wake_word_listening", null],
    ];
    for (const [state, expected] of states) {
      const { calls, hook } = setup(state);
      fireEvent.keyDown(window, { key: "Escape", code: "Escape" });
      expect(calls.cancel).toHaveBeenCalledTimes(expected === "cancel" ? 1 : 0);
      expect(calls.interrupt).toHaveBeenCalledTimes(expected === "interrupt" ? 1 : 0);
      hook.unmount();
    }
  });

  it("does nothing when voice is off or a dialog has the keyboard", () => {
    const off = setup("idle", { enabled: false });
    press();
    fireEvent.keyDown(window, { key: "Escape", code: "Escape" });
    const blocked = setup("recording", { blocked: true });
    fireEvent.keyDown(window, { key: "Escape", code: "Escape" });
    press();
    for (const calls of [off.calls, blocked.calls]) {
      expect(calls.start).not.toHaveBeenCalled();
      expect(calls.stop).not.toHaveBeenCalled();
      expect(calls.cancel).not.toHaveBeenCalled();
    }
  });

  it("follows a changed shortcut and the latest state without re-binding", () => {
    const { calls, hook, options } = setup("idle");
    hook.rerender({ ...options, shortcut: "Alt+M", state: "recording" });
    press();
    expect(calls.stop).not.toHaveBeenCalled();
    fireEvent.keyDown(window, { code: "KeyM", key: "m", altKey: true });
    expect(calls.stop).toHaveBeenCalledTimes(1);
  });
});
