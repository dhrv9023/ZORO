import { useEffect, useState } from "react";

import { getAutostart, setAutostart } from "../lib/platform";
import type { AiApi, VoiceApi } from "../lib/backend";
import { ASSISTANT_STATES, type AssistantState, type Language, type SettingsPatch, type UserSettings } from "../lib/types";
import { AiSettings } from "./AiSettings";
import { STATE_LABELS } from "./Reactor";
import { Group, Toggle } from "./settingsParts";
import { VoiceSettings, type VoiceSettingsActions } from "./VoiceSettings";
import type { VoiceView } from "../lib/voiceState";

const LANGUAGES: { value: Language; label: string }[] = [
  { value: "auto", label: "Automatic (match my language)" },
  { value: "en", label: "English" },
  { value: "hi", label: "हिन्दी (Hindi)" },
  { value: "hinglish", label: "Hinglish" },
];

interface SettingsPanelProps {
  settings: UserSettings | null;
  preview: AssistantState | null;
  onPreview(state: AssistantState | null): void;
  onChange(patch: SettingsPatch): Promise<void>;
  api?: (AiApi & Partial<VoiceApi>) | null;
  voice?: { view: VoiceView; actions: VoiceSettingsActions } | null;
  onClose(): void;
}

export function SettingsPanel({
  settings,
  preview,
  onPreview,
  onChange,
  onClose,
  api = null,
  voice = null,
}: SettingsPanelProps) {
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

            {voice && api && hasVoiceApi(api) ? (
              <VoiceSettings
                settings={settings}
                api={api}
                view={voice.view}
                onChange={apply}
                actions={voice.actions}
              />
            ) : (
              <Group title="Voice">
                <p className="setting-hint">Voice settings load once the backend is connected.</p>
              </Group>
            )}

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

function hasVoiceApi(api: AiApi & Partial<VoiceApi>): api is AiApi & VoiceApi {
  return typeof api.voiceStatus === "function" && typeof api.voiceDevices === "function";
}
