export interface Shortcut {
  ctrl: boolean;
  alt: boolean;
  shift: boolean;
  meta: boolean;
  /** "Space", "F1".."F12", or one upper-case letter or digit. */
  key: string;
}

/** Same grammar the backend accepts for `voice_ptt_shortcut`. */
const PATTERN = /^((?:Ctrl|Alt|Shift|Meta)\+){0,3}(Space|F(?:[1-9]|1[0-2])|[A-Za-z0-9])$/;

export function parseShortcut(text: string): Shortcut | null {
  if (!PATTERN.test(text)) return null;
  const parts = text.split("+");
  const key = parts.pop() as string;
  return {
    ctrl: parts.includes("Ctrl"),
    alt: parts.includes("Alt"),
    shift: parts.includes("Shift"),
    meta: parts.includes("Meta"),
    key: key.length === 1 ? key.toUpperCase() : key,
  };
}

/** The key as a layout-independent name, or null for keys a shortcut cannot use. */
export function keyName(e: Pick<KeyboardEvent, "code" | "key">): string | null {
  if (e.code === "Space" || e.key === " ") return "Space";
  if (/^Key[A-Z]$/.test(e.code)) return e.code.slice(3);
  if (/^Digit[0-9]$/.test(e.code)) return e.code.slice(5);
  if (/^F([1-9]|1[0-2])$/.test(e.code)) return e.code;
  return null;
}

export function matchesShortcut(e: KeyboardEvent, shortcut: Shortcut): boolean {
  return (
    keyName(e) === shortcut.key &&
    e.ctrlKey === shortcut.ctrl &&
    e.altKey === shortcut.alt &&
    e.shiftKey === shortcut.shift &&
    e.metaKey === shortcut.meta
  );
}

/**
 * Builds the shortcut string for a key press in the "press the keys" field. Returns an error
 * message instead when the combination is not allowed (a bare letter would break typing).
 */
export function captureShortcut(e: KeyboardEvent): { shortcut: string } | { error: string } | null {
  if (["Control", "Shift", "Alt", "Meta"].includes(e.key)) return null; // a modifier alone: keep waiting
  const key = keyName(e);
  if (key === null) return { error: "Use a letter, a digit, Space or F1–F12 with Ctrl, Alt or Shift." };
  const modifiers = [e.ctrlKey && "Ctrl", e.altKey && "Alt", e.shiftKey && "Shift", e.metaKey && "Meta"].filter(
    Boolean,
  ) as string[];
  const isFunctionKey = /^F\d+$/.test(key);
  if (modifiers.length === 0 && !isFunctionKey) {
    return { error: "Add Ctrl, Alt or Shift, or use an F-key, so typing is not affected." };
  }
  const text = [...modifiers, key].join("+");
  return parseShortcut(text) ? { shortcut: text } : { error: "That combination is not supported." };
}
