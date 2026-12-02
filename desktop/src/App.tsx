import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ConversationPanel } from "./components/ConversationPanel";
import { Reactor, STATE_LABELS } from "./components/Reactor";
import { SettingsPanel } from "./components/SettingsPanel";
import { StatusBar } from "./components/StatusBar";
import { TelemetryPanel } from "./components/TelemetryPanel";
import { TopBar } from "./components/TopBar";
import { launchedByAutostart, showMainWindow } from "./lib/platform";
import type { AssistantState, UserSettings } from "./lib/types";
import { useZoro, type Zoro } from "./lib/useZoro";
import { useVoiceShortcuts } from "./lib/useVoiceShortcuts";
import { reactorState, voiceCaption } from "./lib/voiceState";
import type { VoiceControls } from "./components/VoiceDock";

/**
 * On a normal launch the shell shows the window itself. When launched at Windows sign-in the
 * window starts hidden, and is revealed here unless the user chose to start minimised.
 */
function useAutostartReveal(settings: UserSettings | null, connection: Zoro["connection"]) {
  const done = useRef(false);
  useEffect(() => {
    if (done.current) return;
    if (settings === null && connection !== "failed") return;
    done.current = true;
    void launchedByAutostart().then((autostart) => {
      if (autostart && !(settings?.start_minimised ?? false)) void showMainWindow();
      if (autostart && connection === "failed") void showMainWindow();
    });
  }, [settings, connection]);
}

function caption(zoro: Zoro, state: AssistantState, previewing: boolean): string {
  if (previewing) return "Preview mode — not ZORO's real state";
  if (zoro.connection === "failed") return zoro.error ?? "Backend unavailable";
  if (zoro.connection === "connecting") return "Starting core services…";
  if (zoro.connection === "offline") return "Connection lost — reconnecting…";
  const spoken = voiceCaption(zoro.voice);
  if (spoken) return spoken;
  return zoro.assistant.detail ?? (state === "idle" ? "All systems nominal" : STATE_LABELS[state]);
}

export default function App() {
  const zoro = useZoro();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [preview, setPreview] = useState<AssistantState | null>(null);
  useAutostartReveal(zoro.settings, zoro.connection);

  const voiceState = zoro.voice.snapshot?.state ?? null;
  const realState: AssistantState =
    zoro.connection === "failed" ? "error" : reactorState(zoro.assistant.state, voiceState);
  const shownState = preview ?? realState;
  const closeSettings = useCallback(() => setSettingsOpen(false), []);
  const { listConversations, loadConversation, deleteConversation } = zoro;
  const history = useMemo(
    () => ({
      load: listConversations,
      onOpen: (id: string) => void loadConversation(id),
      onDelete: deleteConversation,
    }),
    [listConversations, loadConversation, deleteConversation],
  );

  useVoiceShortcuts({
    enabled: zoro.connection === "online" && (zoro.settings?.microphone_enabled ?? false),
    shortcut: zoro.settings?.voice_ptt_shortcut ?? "Ctrl+Shift+Space",
    state: voiceState,
    blocked: settingsOpen,
    onStart: zoro.voiceStart,
    onStop: zoro.voiceStop,
    onCancel: zoro.voiceCancel,
    onInterrupt: zoro.voiceInterrupt,
  });

  const voiceControls: VoiceControls = {
    view: zoro.voice,
    shortcut: zoro.settings?.voice_ptt_shortcut ?? "Ctrl+Shift+Space",
    onStart: zoro.voiceStart,
    onStop: zoro.voiceStop,
    onCancel: zoro.voiceCancel,
    onInterrupt: zoro.voiceInterrupt,
    onRetry: zoro.voiceRetry,
    onConfirm: zoro.voiceConfirm,
    onDismiss: zoro.voiceDismiss,
    onStopSession: () => zoro.voiceSetMode(zoro.settings?.voice_mode ?? "continuous", false),
    onOpenSettings: () => setSettingsOpen(true),
  };
  const voiceActions = useMemo(
    () => ({ setMode: zoro.voiceSetMode, refresh: zoro.refreshVoice }),
    [zoro.voiceSetMode, zoro.refreshVoice],
  );

  return (
    <div className="app" data-reduce-motion={zoro.settings?.reduce_motion ? "true" : "false"}>
      <div className="backdrop-grid" aria-hidden="true" />
      <TopBar
        connection={zoro.connection}
        version={zoro.version}
        micActive={zoro.voice.snapshot?.mic_active ?? false}
        onOpenSettings={() => setSettingsOpen(true)}
      />

      <main className="dashboard">
        <TelemetryPanel metrics={zoro.metrics} cpuHistory={zoro.cpuHistory} />

        <section className="core" aria-label="ZORO status">
          <Reactor
            state={shownState}
            level={zoro.voice.level}
            flash={voiceState === "interrupted"}
            wake={voiceState === "wake_word_listening"}
          />
          <div className="core-caption" data-state={shownState}>
            <span className="core-state">{STATE_LABELS[shownState]}</span>
            <span className="core-detail">{caption(zoro, shownState, preview !== null)}</span>
            {zoro.connection === "failed" ? (
              <span className="core-hint">Logs: %LOCALAPPDATA%\ZORO\logs\zoro.log</span>
            ) : null}
          </div>
        </section>

        <ConversationPanel
          messages={zoro.messages}
          online={zoro.connection === "online"}
          busy={zoro.activeTurn !== null}
          onSend={zoro.sendChat}
          onCancel={zoro.cancelChat}
          onNew={zoro.newConversation}
          history={history}
          voice={voiceControls}
        />
      </main>

      <StatusBar components={zoro.components} />

      {settingsOpen ? (
        <SettingsPanel
          settings={zoro.settings}
          preview={preview}
          onPreview={setPreview}
          onChange={zoro.updateSettings}
          api={zoro.api}
          voice={{ view: zoro.voice, actions: voiceActions }}
          onClose={closeSettings}
        />
      ) : null}
    </div>
  );
}
