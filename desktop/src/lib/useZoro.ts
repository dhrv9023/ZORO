import { useCallback, useEffect, useReducer, useRef } from "react";

import { ApiClient, waitForBackend, type BackendInfo } from "./backend";
import { refreshBackend } from "./platform";
import { initialState, reducer, type ZoroState } from "./store";
import type { ConversationSummary, ServerEvent, SettingsPatch, VoiceMode } from "./types";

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
  // voice: these send commands; the backend's `voice.*` events are the only source of truth
  voiceStart(): void;
  voiceStop(): void;
  voiceCancel(): void;
  voiceInterrupt(): void;
  voiceRetry(): void;
  voiceConfirm(transcriptId: string): void;
  voiceSetMode(mode: VoiceMode, active: boolean): void;
  voiceDismiss(): void;
  refreshVoice(): Promise<void>;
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
      try {
        const voice = await api.voiceStatus();
        if (!cancelled) dispatch({ type: "voice.loaded", engines: voice.engines });
      } catch {
        // Voice is optional; text chat does not depend on it.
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

  const sendVoice = useCallback((type: string, data: Record<string, unknown> = {}) => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type, data }));
  }, []);

  const voiceStart = useCallback(
    () => sendVoice("voice.start", { conversation_id: stateRef.current.conversationId }),
    [sendVoice],
  );
  const voiceStop = useCallback(() => sendVoice("voice.stop"), [sendVoice]);
  const voiceCancel = useCallback(() => sendVoice("voice.cancel"), [sendVoice]);
  const voiceInterrupt = useCallback(() => sendVoice("voice.interrupt"), [sendVoice]);
  const voiceRetry = useCallback(() => sendVoice("voice.retry"), [sendVoice]);
  const voiceConfirm = useCallback(
    (transcript_id: string) => sendVoice("voice.confirm", { transcript_id }),
    [sendVoice],
  );
  const voiceSetMode = useCallback(
    (mode: VoiceMode, active: boolean) =>
      sendVoice("voice.mode.set", { mode, active, conversation_id: stateRef.current.conversationId }),
    [sendVoice],
  );
  const voiceDismiss = useCallback(() => dispatch({ type: "voice.dismiss" }), []);

  const refreshVoice = useCallback(async () => {
    const api = apiRef.current;
    if (!api) return;
    const [status, devices] = await Promise.allSettled([api.voiceStatus(), api.voiceDevices()]);
    dispatch({
      type: "voice.loaded",
      engines: status.status === "fulfilled" ? status.value.engines : undefined,
      devices: devices.status === "fulfilled" ? devices.value : undefined,
    });
  }, []);

  // Voice follows the conversation the window is showing, including "New chat".
  const conversationId = state.conversationId;
  useEffect(() => {
    if (state.connection === "online") sendVoice("voice.context", { conversation_id: conversationId });
  }, [conversationId, state.connection, sendVoice]);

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
    voiceStart,
    voiceStop,
    voiceCancel,
    voiceInterrupt,
    voiceRetry,
    voiceConfirm,
    voiceSetMode,
    voiceDismiss,
    refreshVoice,
    api: apiRef.current,
  };
}
