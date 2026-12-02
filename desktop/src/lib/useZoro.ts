import { useCallback, useEffect, useReducer, useRef } from "react";

import { ApiClient, waitForBackend, type BackendInfo } from "./backend";
import { refreshBackend } from "./platform";
import { initialState, reducer, type ZoroState } from "./store";
import type { ConversationSummary, ServerEvent, SettingsPatch } from "./types";

const STATUS_POLL_MS = 15_000;
const MAX_RECONNECT_DELAY_MS = 5_000;
/** After this many failed reconnects, ask the shell for a fresh port/token (backend restarted). */
const REFRESH_AFTER_FAILURES = 3;
const MAX_CHAT_CHARS = 8000;

export interface Zoro extends ZoroState {
  sendChat(text: string): boolean;
  cancelChat(): void;
  newConversation(): void;
  loadConversation(id: string): Promise<void>;
  listConversations(): Promise<ConversationSummary[]>;
  deleteConversation(id: string): Promise<void>;
  updateSettings(patch: SettingsPatch): Promise<void>;
  /** The REST client once connected (keys and settings screens use it directly). */
  api: ApiClient | null;
}

export function useZoro(): Zoro {
  const [state, dispatch] = useReducer(reducer, initialState);
  const apiRef = useRef<ApiClient | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const stateRef = useRef(state);
  stateRef.current = state;

  useEffect(() => {
    let cancelled = false;
    let failures = 0;
    let reconnectTimer: ReturnType<typeof setTimeout> | undefined;
    let statusTimer: ReturnType<typeof setInterval> | undefined;

    const refreshStatus = async () => {
      const api = apiRef.current;
      if (!api) return;
      try {
        const status = await api.status();
        if (!cancelled) dispatch({ type: "components", components: status.components });
      } catch {
        // Connection state is tracked by the WebSocket; a failed poll is not fatal.
      }
    };

    const acquire = async (): Promise<BackendInfo> => {
      const info = await waitForBackend(() => cancelled);
      apiRef.current = new ApiClient(info);
      return info;
    };

    const connect = (info: BackendInfo) => {
      if (cancelled) return;
      const ws = new WebSocket(info.wsUrl);
      wsRef.current = ws;
      ws.onopen = () => {
        failures = 0;
        dispatch({ type: "connection", connection: "online", error: null });
        void refreshStatus();
      };
      ws.onmessage = (msg) => {
        try {
          dispatch({ type: "server", event: JSON.parse(String(msg.data)) as ServerEvent });
        } catch {
          console.warn("Ignoring malformed server event");
        }
      };
      ws.onclose = () => {
        if (wsRef.current === ws) wsRef.current = null;
        if (cancelled) return;
        dispatch({ type: "connection", connection: "offline" });
        failures += 1;
        const delay = Math.min(MAX_RECONNECT_DELAY_MS, 500 * 2 ** Math.min(failures, 4));
        reconnectTimer = setTimeout(() => {
          if (failures % REFRESH_AFTER_FAILURES !== 0) {
            connect(info);
            return;
          }
          // The backend may have been restarted by the shell with a new port and token.
          void (async () => {
            try {
              await refreshBackend();
              connect(await acquire());
            } catch (err) {
              if (!cancelled) {
                dispatch({ type: "connection", connection: "failed", error: err instanceof Error ? err.message : String(err) });
              }
            }
          })();
        }, delay);
      };
    };

    (async () => {
      try {
        const info = await acquire();
        if (cancelled) return;
        const settings = await apiRef.current!.settings();
        if (cancelled) return;
        dispatch({ type: "settings", settings });
        connect(info);
        statusTimer = setInterval(() => void refreshStatus(), STATUS_POLL_MS);
      } catch (err) {
        if (cancelled) return;
        dispatch({
          type: "connection",
          connection: "failed",
          error: err instanceof Error ? err.message : String(err),
        });
      }
    })();

    return () => {
      cancelled = true;
      clearTimeout(reconnectTimer);
      clearInterval(statusTimer);
      wsRef.current?.close();
      wsRef.current = null;
    };
  }, []);

  const sendChat = useCallback((text: string) => {
    const trimmed = text.trim().slice(0, MAX_CHAT_CHARS);
    const ws = wsRef.current;
    if (!trimmed || !ws || ws.readyState !== WebSocket.OPEN || stateRef.current.activeTurn) return false;
    const id = crypto.randomUUID().replace(/-/g, "");
    const conversation_id = stateRef.current.conversationId;
    ws.send(JSON.stringify({ type: "chat.message", data: { id, text: trimmed, conversation_id } }));
    dispatch({ type: "chat.sent", entry: { id, role: "user", kind: "message", text: trimmed, at: Date.now() } });
    return true;
  }, []);

  const cancelChat = useCallback(() => {
    const id = stateRef.current.activeTurn;
    const ws = wsRef.current;
    if (id && ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "chat.cancel", data: { id } }));
    }
  }, []);

  const requireApi = () => {
    const api = apiRef.current;
    if (!api) throw new Error("Backend not connected");
    return api;
  };

  const newConversation = useCallback(() => dispatch({ type: "conversation.new" }), []);

  const loadConversation = useCallback(async (id: string) => {
    const messages = await requireApi().conversationMessages(id);
    dispatch({ type: "conversation.loaded", conversationId: id, messages });
  }, []);

  const listConversations = useCallback(() => requireApi().conversations(), []);

  const deleteConversation = useCallback(async (id: string) => {
    await requireApi().deleteConversation(id);
    if (stateRef.current.conversationId === id) dispatch({ type: "conversation.new" });
  }, []);

  const updateSettings = useCallback(async (patch: SettingsPatch) => {
    dispatch({ type: "settings", settings: await requireApi().updateSettings(patch) });
  }, []);

  return {
    ...state,
    sendChat,
    cancelChat,
    newConversation,
    loadConversation,
    listConversations,
    deleteConversation,
    updateSettings,
    api: apiRef.current,
  };
}
