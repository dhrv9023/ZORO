import { useEffect, useRef } from "react";

import { keyName, matchesShortcut, parseShortcut } from "./shortcuts";
import type { VoiceState } from "./types";

/** Holding the shortcut longer than this makes it hold-to-talk: letting go stops recording. */
export const HOLD_MS = 450;

export interface VoiceShortcutOptions {
  enabled: boolean;
  shortcut: string;
  state: VoiceState | null;
  /** True while a dialog (settings) owns the keyboard. */
  blocked: boolean;
  onStart(): void;
  onStop(): void;
  onCancel(): void;
  onInterrupt(): void;
}

/**
 * Push-to-talk keyboard handling. The shortcut starts recording (or stops it, or interrupts ZORO
 * if it is speaking); holding it is hold-to-talk. Escape cancels a recording or silences ZORO.
 * These are in-window shortcuts: they work while the ZORO window has focus.
 */
export function useVoiceShortcuts(options: VoiceShortcutOptions): void {
  const latest = useRef(options);
  latest.current = options;
  const pressedAt = useRef<number | null>(null);

  useEffect(() => {
    const down = (e: KeyboardEvent) => {
      const o = latest.current;
      if (!o.enabled || o.blocked) return;
      const state = o.state;
      if (e.key === "Escape" && !e.ctrlKey && !e.altKey && !e.shiftKey && !e.metaKey) {
        if (state === "listening" || state === "recording" || state === "transcribing") {
          e.preventDefault();
          o.onCancel();
        } else if (state === "thinking" || state === "speaking") {
          e.preventDefault();
          o.onInterrupt();
        }
        return;
      }
      const shortcut = parseShortcut(o.shortcut);
      if (!shortcut || !matchesShortcut(e, shortcut) || e.repeat) return;
      e.preventDefault();
      if (state === "thinking" || state === "speaking") {
        o.onInterrupt();
      } else if (state === "recording" || state === "listening") {
        o.onStop();
      } else {
        pressedAt.current = Date.now();
        o.onStart();
      }
    };
    const up = (e: KeyboardEvent) => {
      const o = latest.current;
      const shortcut = parseShortcut(o.shortcut);
      if (!shortcut || pressedAt.current === null || keyName(e) !== shortcut.key) return;
      const heldFor = Date.now() - pressedAt.current;
      pressedAt.current = null;
      if (heldFor >= HOLD_MS) o.onStop();
    };
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    return () => {
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
    };
  }, []);
}
