import { useEffect, useRef, useState } from "react";

import { formatDuration, type VoiceView } from "../lib/voiceState";
import "./voice.css";

export interface VoiceControls {
  view: VoiceView;
  shortcut: string;
  onStart(): void;
  onStop(): void;
  onCancel(): void;
  onInterrupt(): void;
  onRetry(): void;
  onConfirm(transcriptId: string): void;
  onDismiss(): void;
  onStopSession(): void;
  onOpenSettings?(): void;
}

const BARS = 24;

/** A rolling bar graph of the live audio level. Purely a view of `level`; it fakes nothing. */
export function Waveform({ level, active }: { level: number; active: boolean }) {
  const history = useRef<number[]>(Array.from({ length: BARS }, () => 0));
  const [, redraw] = useState(0);
  useEffect(() => {
    history.current = [...history.current.slice(1), active ? level : 0];
    redraw((n) => n + 1);
  }, [level, active]);
  return (
    <div className="wave" aria-hidden="true" data-active={active}>
      {history.current.map((v, i) => (
        <span key={i} style={{ height: `${Math.max(6, Math.round(v * 100))}%` }} />
      ))}
    </div>
  );
}

function useElapsed(startedAt: number | null): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (startedAt === null) return;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 250);
    return () => clearInterval(id);
  }, [startedAt]);
  return startedAt === null ? 0 : Math.max(0, (now - startedAt) / 1000);
}

export function VoiceButton({ controls, online }: { controls: VoiceControls; online: boolean }) {
  const { view, shortcut } = controls;
  const state = view.snapshot?.state ?? null;
  const off = !online || state === null || state === "disabled";
  let label = `Voice input: start recording (${shortcut})`;
  let action = controls.onStart;
  if (off) {
    label = "Voice input (off: turn it on in Settings → Voice)";
  } else if (state === "recording" || state === "listening") {
    label = "Voice input: stop recording";
    action = controls.onStop;
  } else if (state === "thinking" || state === "speaking") {
    label = "Voice input: stop ZORO and speak";
    action = controls.onInterrupt;
  } else if (state === "transcribing") {
    label = "Voice input: record again";
  }
  return (
    <button
      type="button"
      className="icon-button mic-button"
      data-state={state ?? "off"}
      aria-pressed={state === "recording" || state === "listening"}
      disabled={off}
      title={label}
      aria-label={label}
      onClick={action}
    >
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <rect x="9" y="3" width="6" height="11" rx="3" />
        <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
      </svg>
    </button>
  );
}

const SESSION_NAMES = { continuous: "Continuous conversation", wake_word: "“Hey Zoro” listening" } as const;

export function VoiceDock({ controls }: { controls: VoiceControls }) {
  const { view } = controls;
  const snap = view.snapshot;
  const state = snap?.state ?? null;
  const elapsed = useElapsed(state === "recording" ? (view.recording?.startedAt ?? null) : null);
  const doingSomething =
    state !== null && state !== "disabled" && state !== "idle";
  const sessionOn = view.session.active && view.session.mode !== null && view.session.mode !== "push_to_talk";
  if (!doingSomething && !sessionOn && !view.pending && !view.error && !view.failure && !view.notice) return null;

  const session = sessionOn && view.session.mode ? SESSION_NAMES[view.session.mode as "continuous" | "wake_word"] : null;
  const live = state === "recording" || state === "speaking";

  return (
    <section className="voice-dock" aria-label="Voice" data-state={state ?? "off"}>
      <div className="voice-line">
        {snap?.mic_active ? (
          <span className="mic-live" role="status">
            <span className="dot" /> Microphone on
          </span>
        ) : null}
        {state === "recording" ? (
          <span className="voice-status" role="status">
            Recording <span className="voice-timer">{formatDuration(elapsed)}</span>
            {view.recording ? <span className="muted"> / {formatDuration(view.recording.maxS)}</span> : null}
          </span>
        ) : null}
        {state === "listening" ? <span className="voice-status" role="status">Listening…</span> : null}
        {state === "wake_word_listening" ? (
          <span className="voice-status" role="status">Listening for “Hey Zoro”</span>
        ) : null}
        {state === "transcribing" ? (
          <span className="voice-status" role="status">{view.partial ?? "Transcribing…"}</span>
        ) : null}
        {state === "thinking" ? <span className="voice-status" role="status">Thinking…</span> : null}
        {state === "speaking" ? <span className="voice-status" role="status">Speaking…</span> : null}
        {state === "interrupted" ? <span className="voice-status" role="status">Interrupted</span> : null}
        {live ? <Waveform level={view.level} active /> : null}

        <span className="voice-actions">
          {state === "recording" || state === "listening" ? (
            <>
              <button type="button" className="chip" onClick={controls.onStop}>Stop recording</button>
              <button type="button" className="chip" onClick={controls.onCancel}>Cancel</button>
            </>
          ) : null}
          {state === "transcribing" ? (
            <button type="button" className="chip" onClick={controls.onCancel}>Cancel</button>
          ) : null}
          {state === "thinking" ? (
            <button type="button" className="chip" onClick={controls.onInterrupt}>Stop</button>
          ) : null}
          {state === "speaking" ? (
            <button type="button" className="chip danger" onClick={controls.onInterrupt}>Stop speaking</button>
          ) : null}
        </span>
      </div>

      {session ? (
        <div className="voice-line voice-session">
          <span className="badge" data-kind="session">{session}</span>
          <button type="button" className="chip" onClick={controls.onStopSession}>Stop listening</button>
        </div>
      ) : null}

      {view.pending ? (
        <div className="voice-pending" role="group" aria-label="Heard, not sent yet">
          <p>
            <span className="muted">{view.pending.lowConfidence ? "I'm not sure I heard this right: " : "Heard: "}</span>
            “{view.pending.text}”
          </p>
          <span className="voice-actions">
            <button type="button" className="chip" onClick={() => controls.onConfirm(view.pending!.id)}>Send</button>
            <button type="button" className="chip" onClick={controls.onRetry}>Retry transcription</button>
            <button type="button" className="chip" onClick={controls.onCancel}>Discard</button>
          </span>
        </div>
      ) : null}

      {view.failure ? (
        <div className="voice-problem" role="alert">
          <p>{view.failure.message}</p>
          {view.failure.hint ? <p className="setting-hint">{view.failure.hint}</p> : null}
          <span className="voice-actions">
            {view.failure.code === "empty" ? (
              <button type="button" className="chip" onClick={controls.onStart}>Try again</button>
            ) : (
              <button type="button" className="chip" onClick={controls.onRetry}>Retry transcription</button>
            )}
            <button type="button" className="chip" onClick={controls.onDismiss}>Dismiss</button>
          </span>
        </div>
      ) : null}

      {view.error ? (
        <div className="voice-problem" data-severity="error" role="alert">
          <p>{view.error.message}</p>
          {view.error.hint ? <p className="setting-hint">{view.error.hint}</p> : null}
          <span className="voice-actions">
            {view.error.recoverable ? (
              <button type="button" className="chip" onClick={controls.onStart}>Try again</button>
            ) : null}
            {controls.onOpenSettings ? (
              <button type="button" className="chip" onClick={controls.onOpenSettings}>Voice settings</button>
            ) : null}
            <button type="button" className="chip" onClick={controls.onDismiss}>Dismiss</button>
          </span>
        </div>
      ) : null}

      {view.notice ? (
        <div className="voice-notice" role="status">
          <p className="setting-hint">{view.notice}</p>
          <button type="button" className="chip" onClick={controls.onDismiss}>OK</button>
        </div>
      ) : null}
    </section>
  );
}
