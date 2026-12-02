import type {
  AssistantState,
  DeviceList,
  ModelProgress,
  VoiceErrorInfo,
  VoiceEvent,
  VoiceEngines,
  VoiceMode,
  VoiceSnapshot,
  VoiceState,
  VoiceTiming,
} from "./types";

/** A transcript that was not sent to the AI and is waiting for the user's decision. */
export interface PendingTranscript {
  id: string;
  text: string;
  lowConfidence: boolean;
}

export interface VoiceView {
  /** Mirror of the backend's voice state. null until the backend has reported it. */
  snapshot: VoiceSnapshot | null;
  /** Live audio level 0..1 (microphone while recording, speaker while speaking). */
  level: number;
  recording: { id: string; startedAt: number; maxS: number } | null;
  /** Text recognised so far while transcribing. */
  partial: string | null;
  pending: PendingTranscript | null;
  /** A transcription that produced nothing (silence, model missing...). */
  failure: { code: string; message: string; hint: string | null } | null;
  error: VoiceErrorInfo | null;
  notice: string | null;
  engines: VoiceEngines | null;
  devices: DeviceList | null;
  timing: VoiceTiming | null;
  download: ModelProgress | null;
  session: { active: boolean; mode: VoiceMode | null; reason: string | null };
  wake: { lastAt: number | null; manual: boolean; falseActivations: number };
}

export const initialVoice: VoiceView = {
  snapshot: null,
  level: 0,
  recording: null,
  partial: null,
  pending: null,
  failure: null,
  error: null,
  notice: null,
  engines: null,
  devices: null,
  timing: null,
  download: null,
  session: { active: false, mode: null, reason: null },
  wake: { lastAt: null, manual: false, falseActivations: 0 },
};

/** After a (re)connect the transient parts are stale; engine and device lists are kept. */
export function resetVoice(voice: VoiceView, snapshot: VoiceSnapshot | null): VoiceView {
  return {
    ...initialVoice,
    snapshot,
    engines: voice.engines,
    devices: voice.devices,
    timing: voice.timing,
    session: { active: snapshot?.session_active ?? false, mode: snapshot?.session_active ? snapshot.mode : null, reason: null },
  };
}

export function applyVoiceEvent(voice: VoiceView, event: VoiceEvent, now: number = Date.now()): VoiceView {
  switch (event.type) {
    case "voice.state": {
      const { previous: _previous, ...snapshot } = event.data;
      const leavingError = voice.snapshot?.state === "error" && snapshot.state !== "error";
      return {
        ...voice,
        snapshot,
        level: snapshot.state === "recording" || snapshot.state === "speaking" ? voice.level : 0,
        recording: snapshot.state === "recording" ? voice.recording : null,
        partial: snapshot.state === "transcribing" ? voice.partial : null,
        pending: snapshot.state === "disabled" ? null : voice.pending,
        error: leavingError ? null : voice.error,
        session: { ...voice.session, active: snapshot.session_active },
      };
    }
    case "voice.level":
      return { ...voice, level: Math.min(1, Math.max(0, event.data.level)) };
    case "voice.recording.started":
      return {
        ...voice,
        recording: { id: event.data.id, startedAt: now, maxS: event.data.max_s },
        failure: null,
        error: null,
        notice: null,
        partial: null,
      };
    case "voice.recording.stopped":
      return { ...voice, recording: null, level: 0 };
    case "voice.transcription.started":
      return { ...voice, partial: null, failure: null };
    case "voice.transcription.partial":
      return { ...voice, partial: event.data.text };
    case "voice.transcription.completed": {
      const { id, text, low_confidence, submitted } = event.data;
      return {
        ...voice,
        partial: null,
        failure: null,
        pending: submitted ? null : { id, text, lowConfidence: low_confidence },
      };
    }
    case "voice.transcription.failed": {
      const { code, message, hint } = event.data;
      return { ...voice, partial: null, failure: { code, message, hint } };
    }
    case "voice.transcription.discarded":
      return { ...voice, pending: voice.pending?.id === event.data.id ? null : voice.pending };
    case "voice.speech.started":
      return { ...voice, error: null, notice: null };
    case "voice.speech.finished":
    case "voice.speech.interrupted":
      return { ...voice, level: 0 };
    case "voice.wakeword.detected":
      return { ...voice, wake: { ...voice.wake, lastAt: now, manual: event.data.manual } };
    case "voice.wakeword.timeout":
      return { ...voice, wake: { ...voice.wake, falseActivations: event.data.false_activations } };
    case "voice.notice":
      return { ...voice, notice: event.data.message };
    case "voice.error":
      return { ...voice, error: event.data };
    case "voice.devices":
      return { ...voice, devices: event.data };
    case "voice.engine.status":
      return { ...voice, engines: event.data };
    case "voice.timing":
      return { ...voice, timing: event.data };
    case "voice.model.progress":
      return { ...voice, download: event.data };
    case "voice.session":
      return { ...voice, session: { active: event.data.active, mode: event.data.active ? event.data.mode : null, reason: event.data.reason } };
    case "voice.settings":
      return voice; // the store applies the settings themselves
  }
}

/** The reactor shows what voice is doing when it is doing something, otherwise the assistant state. */
export function reactorState(assistant: AssistantState, voice: VoiceState | null): AssistantState {
  switch (voice) {
    case "recording":
    case "listening":
      return "listening";
    case "transcribing":
      return "thinking";
    case "thinking":
      return assistant === "executing" ? "executing" : "thinking";
    case "speaking":
      return "speaking";
    case "error":
      return "error";
    default:
      return assistant;
  }
}

/** True while ZORO is doing something the user can stop. */
export function voiceIsActive(state: VoiceState | null): boolean {
  return state === "listening" || state === "recording" || state === "transcribing" || state === "thinking" || state === "speaking";
}

export function voiceCaption(view: VoiceView): string | null {
  const state = view.snapshot?.state;
  switch (state) {
    case "wake_word_listening":
      return "Listening for “Hey Zoro”";
    case "listening":
      return "Listening…";
    case "recording":
      return "Recording…";
    case "transcribing":
      return view.partial ? view.partial : "Transcribing…";
    case "thinking":
      return "Thinking…";
    case "speaking":
      return "Speaking…";
    case "interrupted":
      return "Interrupted";
    case "error":
      return view.error?.message ?? view.snapshot?.detail ?? "Voice error";
    default:
      return null;
  }
}

export function formatDuration(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}
