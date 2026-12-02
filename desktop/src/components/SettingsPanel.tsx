import { useEffect, useState, type ReactNode } from "react";

import { getAutostart, setAutostart } from "../lib/platform";
import type { AiApi } from "../lib/backend";
import { ASSISTANT_STATES, type AssistantState, type Language, type SettingsPatch, type UserSettings } from "../lib/types";
import { AiSettings } from "./AiSettings";
import { STATE_LABELS } from "./Reactor";

const LANGUAGES: { value: Language; label: string }[] = [
  { value: "auto", label: "Automatic (match my language)" },
  { value: "en", label: "English" },
  { value: "hi", label: "हिन्दी (Hindi)" },
  { value: "hinglish", label: "Hinglish" },
];

interface ToggleProps {
  label: string;
  hint?: string;
  checked: boolean;
  disabled?: boolean;
  onChange(value: boolean): void;
}

function Toggle({ label, hint, checked, disabled, onChange }: ToggleProps) {
  return (
    <label className="setting-row">
      <span>
        <span className="setting-label">{label}</span>
        {hint ? <span className="setting-hint">{hint}</span> : null}
      </span>
      <input
        type="checkbox"
        role="switch"
        className="switch"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
    </label>
  );
}

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <fieldset className="setting-group">
      <legend>{title}</legend>
      {children}
    </fieldset>
  );
}

interface SettingsPanelProps {
  settings: UserSettings | null;
  preview: AssistantState | null;
  onPreview(state: AssistantState | null): void;
  onChange(patch: SettingsPatch): Promise<void>;
  api?: AiApi | null;
  onClose(): void;
}

export function SettingsPanel({ settings, preview, onPreview, onChange, onClose, api = null }: SettingsPanelProps) {
  const [autostart, setAutostartState] = useState<boolean | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getAutostart()
      .then(setAutostartState)
      .catch((e: unknown) => setError(`Could not read startup setting: ${String(e)}`));
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const apply = (patch: SettingsPatch) => {
    setError(null);
    onChange(patch).catch((e: unknown) => setError(`Could not save: ${String(e)}`));
  };

  const toggleAutostart = (enabled: boolean) => {
    setError(null);
    setAutostart(enabled)
      .then(setAutostartState)
      .catch((e: unknown) => setError(`Could not change Windows startup: ${String(e)}`));
  };

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <aside
        className="drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-title"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="drawer-head">
          <h2 id="settings-title" className="panel-title">Settings</h2>
          <button type="button" className="icon-button" onClick={onClose} aria-label="Close settings">
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </button>
        </header>

        {error ? <p className="drawer-error" role="alert">{error}</p> : null}

        {settings === null ? (
          <p className="empty">Settings load once the backend is connected.</p>
        ) : (
          <>
            <Group title="Startup">
              <Toggle
                label="Start with Windows"
                hint={autostart === null ? "Only available in the desktop app" : "Launches ZORO when you sign in"}
                checked={autostart ?? false}
                disabled={autostart === null}
                onChange={toggleAutostart}
              />
              <Toggle
                label="Start minimised to tray"
                hint="When launched at sign-in, stay in the tray instead of opening the dashboard"
                checked={settings.start_minimised}
                onChange={(v) => apply({ start_minimised: v })}
              />
            </Group>

            <Group title="Language">
              <label className="setting-row">
                <span className="setting-label">Response language</span>
                <select
                  value={settings.language}
                  onChange={(e) => apply({ language: e.target.value as Language })}
                >
                  {LANGUAGES.map((l) => (
                    <option key={l.value} value={l.value}>
                      {l.label}
                    </option>
                  ))}
                </select>
              </label>
            </Group>

            {api ? (
              <AiSettings settings={settings} api={api} onChange={onChange} />
            ) : (
              <p className="setting-hint">AI settings load once the backend is connected.</p>
            )}

            <Group title="Voice · Phase 3">
              <Toggle
                label="Microphone enabled"
                hint="Saved now; used once the voice engine ships"
                checked={settings.microphone_enabled}
                onChange={(v) => apply({ microphone_enabled: v })}
              />
              <Toggle
                label="Listen for “Hey Zoro” at startup"
                hint="Saved now; used once the voice engine ships"
                checked={settings.wake_word_on_startup}
                onChange={(v) => apply({ wake_word_on_startup: v })}
              />
            </Group>

            <Group title="Appearance">
              <Toggle
                label="Reduce motion"
                hint="Stops reactor animations"
                checked={settings.reduce_motion}
                onChange={(v) => apply({ reduce_motion: v })}
              />
            </Group>
          </>
        )}

        <Group title="Reactor preview">
          <p className="setting-hint">
            Visual check of each reactor state. Preview only; it does not change what ZORO is doing.
          </p>
          <div className="preview-grid">
            {ASSISTANT_STATES.map((s) => (
              <button
                key={s}
                type="button"
                className="chip"
                aria-pressed={preview === s}
                onClick={() => onPreview(preview === s ? null : s)}
              >
                {STATE_LABELS[s]}
              </button>
            ))}
          </div>
        </Group>
      </aside>
    </div>
  );
}
