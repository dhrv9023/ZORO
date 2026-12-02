import { useCallback, useEffect, useReducer, useRef } from "react";

import { ApiClient, waitForBackend } from "./backend";
import { initialState, reducer, type ZoroState } from "./store";
import type { ServerEvent, UserSettings } from "./types";

const STATUS_POLL_MS = 15_000;
const MAX_RECONNECT_DELAY_MS = 5_000;

export interface Zoro extends ZoroState {
  sendChat(text: string): boolean;
  updateSettings(patch: Partial<UserSettings>): Promise<void>;
}

export function useZoro(): Zoro {
  const [state, dispatch] = useReducer(reducer, initialState);
  const apiRef = useRef<ApiClient | null>(null);
  const wsRef = useRef<WebSocket | null>(null);

  useEffect(() => {
    let cancelled = false;
    let attempt = 0;
    let reconnectTimer: ReturnType<typeof setTimeout> | undefined;
    let statusTimer: ReturnType<typeof setInterval> | undefined;

    const refreshStatus = async (api: ApiClient) => {
      try {
        const status = await api.status();
        if (!cancelled) dispatch({ type: "components", components: status.components });
      } catch {
        // Connection state is tracked by the WebSocket; a failed poll is not fatal.
      }
    };

    const connect = (url: string, api: ApiClient) => {
      if (cancelled) return;
      const ws = new WebSocket(url);
      wsRef.current = ws;
      ws.onopen = () => {
        attempt = 0;
        dispatch({ type: "connection", connection: "online", error: null });
        void refreshStatus(api);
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
        const delay = Math.min(MAX_RECONNECT_DELAY_MS, 500 * 2 ** attempt++);
        reconnectTimer = setTimeout(() => connect(url, api), delay);
      };
    };

    (async () => {
      try {
        const info = await waitForBackend(() => cancelled);
        if (cancelled) return;
        const api = new ApiClient(info);
        apiRef.current = api;
        const settings = await api.settings();
        if (cancelled) return;
        dispatch({ type: "settings", settings });
        connect(info.wsUrl, api);
        statusTimer = setInterval(() => void refreshStatus(api), STATUS_POLL_MS);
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
    const trimmed = text.trim();
    const ws = wsRef.current;
    if (!trimmed || !ws || ws.readyState !== WebSocket.OPEN) return false;
    const id = crypto.randomUUID();
    ws.send(JSON.stringify({ type: "chat.message", data: { id, text: trimmed } }));
    dispatch({
      type: "chat.sent",
      entry: { id, role: "user", kind: "message", text: trimmed, at: Date.now() },
    });
    return true;
  }, []);

  const updateSettings = useCallback(async (patch: Partial<UserSettings>) => {
    const api = apiRef.current;
    if (!api) throw new Error("Backend not connected");
    dispatch({ type: "settings", settings: await api.updateSettings(patch) });
  }, []);

  return { ...state, sendChat, updateSettings };
}
