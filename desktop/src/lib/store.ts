import type {
  ChatEntry,
  ComponentHealth,
  ServerEvent,
  StateInfo,
  StoredMessage,
  SystemMetrics,
  UserSettings,
  VoiceEvent,
} from "./types";
import { applyVoiceEvent, initialVoice, resetVoice, type VoiceView } from "./voiceState";

export type Connection = "connecting" | "online" | "offline" | "failed";

export const CPU_HISTORY_LENGTH = 60;
export const MAX_MESSAGES = 200;

export interface ZoroState {
  connection: Connection;
  error: string | null;
  version: string | null;
  assistant: StateInfo;
  metrics: SystemMetrics | null;
  cpuHistory: number[];
  components: ComponentHealth[];
  settings: UserSettings | null;
  messages: ChatEntry[];
  conversationId: string | null;
  /** Id of the turn currently streaming, if any. */
  activeTurn: string | null;
  voice: VoiceView;
}

export const initialState: ZoroState = {
  connection: "connecting",
  error: null,
  version: null,
  assistant: { state: "idle", detail: null },
  metrics: null,
  cpuHistory: [],
  components: [],
  settings: null,
  messages: [],
  conversationId: null,
  activeTurn: null,
  voice: initialVoice,
};

export type Action =
  | { type: "server"; event: ServerEvent }
  | { type: "connection"; connection: Connection; error?: string | null }
  | { type: "components"; components: ComponentHealth[] }
  | { type: "settings"; settings: UserSettings }
  | { type: "chat.sent"; entry: ChatEntry }
  | { type: "conversation.new" }
  | { type: "conversation.loaded"; conversationId: string; messages: StoredMessage[] }
  | { type: "voice.dismiss" }
  | { type: "voice.loaded"; engines?: VoiceView["engines"]; devices?: VoiceView["devices"] };

export const replyId = (turnId: string) => `r-${turnId}`;

function withMetrics(state: ZoroState, metrics: SystemMetrics): ZoroState {
  const cpuHistory = [...state.cpuHistory, metrics.cpu_percent].slice(-CPU_HISTORY_LENGTH);
  return { ...state, metrics, cpuHistory };
}

function withMessages(state: ZoroState, ...entries: ChatEntry[]): ZoroState {
  return { ...state, messages: [...state.messages, ...entries].slice(-MAX_MESSAGES) };
}

/** Adds a message the user just sent (typed or spoken) plus the empty reply that will stream in. */
function withSent(state: ZoroState, entry: ChatEntry): ZoroState {
  return {
    ...withMessages(state, entry, {
      id: replyId(entry.id),
      role: "zoro",
      kind: "message",
      text: "",
      at: entry.at,
      status: "streaming",
      seq: 0,
    }),
    activeTurn: state.activeTurn ?? entry.id,
  };
}

/** Applies `change` to the reply entry for `turnId`, creating it first if this window missed chat.sent. */
function updateReply(state: ZoroState, turnId: string, change: (entry: ChatEntry) => ChatEntry): ZoroState {
  const id = replyId(turnId);
  const index = state.messages.findIndex((m) => m.id === id);
  if (index === -1) {
    const created = change({ id, role: "zoro", kind: "message", text: "", at: Date.now(), status: "streaming", seq: 0 });
    return withMessages(state, created);
  }
  const messages = state.messages.slice();
  messages[index] = change(messages[index]);
  return { ...state, messages };
}

export function fromStored(messages: StoredMessage[]): ChatEntry[] {
  return messages
    .filter((m) => m.content !== "" || m.role === "notice")
    .map((m): ChatEntry => ({
      id: `s-${m.id}`,
      role: m.role === "user" ? "user" : "zoro",
      kind: m.role === "notice" ? "error" : "message",
      text: m.content,
      at: Date.parse(m.created_at) || 0,
      status: m.role === "assistant" ? m.status : undefined,
      route:
        m.role === "assistant" && m.provider && m.model && m.location
          ? {
              provider: m.provider,
              provider_name: m.provider,
              model: m.model,
              location: m.location,
              cost_class: m.location === "local" ? "free" : "unknown",
              billing_note: "",
              fallback_reason: null,
            }
          : undefined,
      tools: m.tools.map((t, i) => ({ call_id: `${m.id}-${i}`, name: t.name, status: t.ok ? "ok" : "error" })),
    }));
}

export function reducer(state: ZoroState, action: Action): ZoroState {
  switch (action.type) {
    case "connection":
      return {
        ...state,
        connection: action.connection,
        error: action.error === undefined ? state.error : action.error,
      };
    case "components":
      return { ...state, components: action.components };
    case "settings":
      return { ...state, settings: action.settings };
    case "chat.sent":
      return withSent(state, action.entry);
    case "voice.dismiss":
      return { ...state, voice: { ...state.voice, error: null, failure: null, notice: null } };
    case "voice.loaded":
      return {
        ...state,
        voice: {
          ...state.voice,
          engines: action.engines ?? state.voice.engines,
          devices: action.devices ?? state.voice.devices,
        },
      };
    case "conversation.new":
      return state.activeTurn ? state : { ...state, messages: [], conversationId: null };
    case "conversation.loaded":
      return state.activeTurn
        ? state
        : { ...state, conversationId: action.conversationId, messages: fromStored(action.messages).slice(-MAX_MESSAGES) };
    case "server":
      return applyServerEvent(state, action.event);
  }
}

function applyServerEvent(state: ZoroState, event: ServerEvent): ZoroState {
  switch (event.type) {
    case "hello": {
      let next: ZoroState = {
        ...state,
        version: event.data.version,
        assistant: event.data.state,
        voice: resetVoice(state.voice, event.data.voice ?? null),
      };
      if (!event.data.busy && next.activeTurn) {
        // Reconnected after the turn ended while we were away: stop showing it as live.
        next = updateReply({ ...next, activeTurn: null }, next.activeTurn, (e) =>
          e.status === "streaming" ? { ...e, status: e.text ? "partial" : "error" } : e,
        );
      }
      return event.data.metrics ? withMetrics(next, event.data.metrics) : next;
    }
    case "state":
      return { ...state, assistant: event.data };
    case "system.metrics":
      return withMetrics(state, event.data);
    case "chat.start":
      return { ...state, conversationId: event.data.conversation_id, activeTurn: event.data.id };
    case "chat.route": {
      const { id, ...route } = event.data;
      return updateReply(state, id, (e) => ({ ...e, route }));
    }
    case "chat.delta":
      return updateReply(state, event.data.id, (e) =>
        event.data.seq <= (e.seq ?? 0) ? e : { ...e, text: e.text + event.data.text, seq: event.data.seq },
      );
    case "chat.tool":
      return updateReply(state, event.data.id, (e) => {
        const tools = (e.tools ?? []).filter((t) => t.call_id !== event.data.call_id);
        return { ...e, tools: [...tools, { call_id: event.data.call_id, name: event.data.name, status: event.data.status }] };
      });
    case "action.updated": {
      const { turn_id, id, call_id, description, state: step, error_code, cancel_requested } = event.data;
      // An action may outlive its turn (for example while it waits for approval): update it in
      // place, but never invent a new chat entry for it.
      if (!state.messages.some((m) => m.id === replyId(turn_id))) return state;
      return updateReply(state, turn_id, (e) => {
        const action = { id, call_id, description, state: step, error_code, cancel_requested };
        const known = (e.actions ?? []).some((a) => a.id === id);
        return {
          ...e,
          actions: known ? e.actions?.map((a) => (a.id === id ? action : a)) : [...(e.actions ?? []), action],
        };
      });
    }
    case "chat.done": {
      const next = updateReply(state, event.data.id, (e) => ({
        ...e,
        status: event.data.status,
        usage: event.data.usage,
      }));
      return {
        ...next,
        conversationId: event.data.conversation_id,
        activeTurn: state.activeTurn === event.data.id ? null : state.activeTurn,
      };
    }
    case "chat.error": {
      const { id, code, message, partial } = event.data;
      if (code === "busy") {
        // The backend refused a second message; drop its empty placeholder and say why.
        const messages = state.messages.filter((m) => m.id !== replyId(id));
        return {
          ...withMessages({ ...state, messages }, { id: `e-${id}`, role: "zoro", kind: "error", text: message, at: Date.now() }),
          activeTurn: state.activeTurn === id ? null : state.activeTurn,
        };
      }
      const next = updateReply(state, id, (e) => ({ ...e, status: partial ? "partial" : "error" }));
      return {
        ...withMessages(next, { id: `e-${id}`, role: "zoro", kind: "error", text: message, at: Date.now() }),
        activeTurn: state.activeTurn === id ? null : state.activeTurn,
      };
    }
    case "error":
      return { ...state, error: event.data.message };
    case "pong":
      return state;
    default:
      return applyVoice(state, event);
  }
}

function applyVoice(state: ZoroState, event: VoiceEvent): ZoroState {
  let next: ZoroState = { ...state, voice: applyVoiceEvent(state.voice, event) };
  if (event.type === "voice.settings") {
    next = { ...next, settings: event.data.settings };
  } else if (event.type === "voice.transcription.completed" && event.data.submitted && event.data.turn_id) {
    // A spoken message becomes a normal chat message, then the usual chat.* stream fills in the reply.
    next = withSent(next, {
      id: event.data.turn_id,
      role: "user",
      kind: "message",
      text: event.data.text,
      at: Date.now(),
      source: "voice",
    });
  }
  return next;
}
