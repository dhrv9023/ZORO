import type {
  ChatEntry,
  ComponentHealth,
  ServerEvent,
  StateInfo,
  SystemMetrics,
  UserSettings,
} from "./types";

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
};

export type Action =
  | { type: "server"; event: ServerEvent }
  | { type: "connection"; connection: Connection; error?: string | null }
  | { type: "components"; components: ComponentHealth[] }
  | { type: "settings"; settings: UserSettings }
  | { type: "chat.sent"; entry: ChatEntry };

function withMetrics(state: ZoroState, metrics: SystemMetrics): ZoroState {
  const cpuHistory = [...state.cpuHistory, metrics.cpu_percent].slice(-CPU_HISTORY_LENGTH);
  return { ...state, metrics, cpuHistory };
}

function withMessage(state: ZoroState, entry: ChatEntry): ZoroState {
  return { ...state, messages: [...state.messages, entry].slice(-MAX_MESSAGES) };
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
      return withMessage(state, action.entry);
    case "server":
      return applyServerEvent(state, action.event);
  }
}

function applyServerEvent(state: ZoroState, event: ServerEvent): ZoroState {
  switch (event.type) {
    case "hello": {
      const next = { ...state, version: event.data.version, assistant: event.data.state };
      return event.data.metrics ? withMetrics(next, event.data.metrics) : next;
    }
    case "state":
      return { ...state, assistant: event.data };
    case "system.metrics":
      return withMetrics(state, event.data);
    case "chat.response":
      return withMessage(state, {
        id: `r-${event.data.reply_to}`,
        role: "zoro",
        kind: event.data.kind === "system" ? "system" : "message",
        text: event.data.text,
        at: Date.now(),
      });
    case "error":
      return { ...state, error: event.data.message };
    case "pong":
      return state;
  }
}
