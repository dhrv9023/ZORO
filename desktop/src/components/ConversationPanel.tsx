import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";

import { formatRelativeTime } from "../lib/format";
import type { ActionState, ChatAction, ChatEntry, ChatRoute, ConversationSummary } from "../lib/types";
import { VoiceButton, VoiceDock, type VoiceControls } from "./VoiceDock";

const TOOL_LABELS: Record<string, string> = {
  get_system_status: "Checked system status",
  get_datetime: "Checked the time",
  remember: "Saved a memory",
  search_memory: "Searched memories",
  list_recent_conversations: "Listed recent chats",
  is_app_running: "Checked an app",
  list_running_apps: "Checked running apps",
  list_available_apps: "Listed available apps",
};

const ACTION_LABELS: Record<ActionState, string> = {
  created: "Preparing",
  planning: "Preparing",
  ready: "Preparing",
  awaiting_approval: "Waiting for approval",
  running: "Running",
  verifying: "Checking the result",
  completed: "Completed",
  partially_completed: "Partly done",
  failed: "Not done",
  cancelled: "Cancelled",
  unknown: "Outcome unknown",
};

/** Endings that were never attempted read differently from attempts that failed. */
const CLARIFY = new Set(["app_ambiguous"]);
const REFUSED = new Set([
  "no_tool", "multi_step", "not_allowed", "not_requested", "contains_secret", "app_unknown", "app_not_installed", "unavailable",
]);

function outcome(action: ChatAction): { kind: string; label: string } {
  const code = action.state === "failed" ? (action.error_code ?? "") : "";
  if (CLARIFY.has(code)) return { kind: "clarify", label: "Needs your answer" };
  if (REFUSED.has(code)) return { kind: "refused", label: "Refused" };
  return { kind: action.state, label: ACTION_LABELS[action.state] };
}

const STATUS_NOTES: Partial<Record<NonNullable<ChatEntry["status"]>, string>> = {
  cancelled: "Stopped",
  partial: "Incomplete reply",
  error: "No reply",
};

function RouteBadges({ route }: { route: ChatRoute }) {
  const cost = route.cost_class === "paid" ? "Paid" : route.cost_class === "free" ? "Free" : null;
  return (
    <span className="badges" title={route.fallback_reason ? `Fallback: ${route.fallback_reason}` : route.billing_note}>
      <span className="badge" data-location={route.location}>{route.location === "local" ? "Local" : "Cloud"}</span>
      <span className="badge">{route.provider_name}</span>
      <span className="badge badge-model">{route.model}</span>
      {cost ? <span className="badge" data-cost={route.cost_class}>{cost}</span> : null}
      {route.fallback_reason ? <span className="badge" data-kind="fallback">Fallback</span> : null}
    </span>
  );
}

function Entry({ entry }: { entry: ChatEntry }) {
  const streaming = entry.status === "streaming";
  // An operation is shown with its recorded state, so its plain tool line would only repeat it.
  const operations = new Set(entry.actions?.map((a) => a.call_id));
  // A proposal the backend turned down is explained by the action line and the reply.
  const declined = entry.actions?.some((a) => a.state === "failed" && a.call_id === null) ?? false;
  const tools = entry.tools?.filter((t) => !operations.has(t.call_id) && !(declined && t.status === "error"));
  return (
    <li className="message" data-role={entry.role} data-kind={entry.kind} data-status={entry.status}>
      <span className="message-who">
        {entry.role === "user" ? "You" : "ZORO"}
        {entry.source === "voice" ? <span className="badge" data-kind="voice">Voice</span> : null}
        {entry.route ? <RouteBadges route={entry.route} /> : null}
      </span>
      {entry.actions?.length ? (
        <ul className="tool-lines" aria-label="Actions">
          {entry.actions.map((a) => {
            const { kind, label } = outcome(a);
            return (
              <li key={a.id} data-action={kind}>
                {label}: {a.description}
                {a.cancel_requested && (a.state === "running" || a.state === "verifying") ? " (stop requested)" : ""}
              </li>
            );
          })}
        </ul>
      ) : null}
      {tools?.length ? (
        <ul className="tool-lines" aria-label="Tools used">
          {tools.map((t) => (
            <li key={t.call_id} data-status={t.status}>
              {TOOL_LABELS[t.name] ?? t.name}
              {t.status === "running" ? "…" : t.status === "error" ? " (failed)" : ""}
            </li>
          ))}
        </ul>
      ) : null}
      {entry.text || !streaming ? (
        <p>
          {entry.text}
          {streaming ? <span className="cursor" aria-hidden="true" /> : null}
        </p>
      ) : (
        <p className="thinking" aria-label="ZORO is thinking">…</p>
      )}
      {entry.status && STATUS_NOTES[entry.status] ? (
        <span className="message-note">{STATUS_NOTES[entry.status]}</span>
      ) : null}
    </li>
  );
}

interface HistoryProps {
  load(): Promise<ConversationSummary[]>;
  onOpen(id: string): void;
  onDelete(id: string): Promise<void>;
}

function History({ load, onOpen, onDelete }: HistoryProps) {
  const [items, setItems] = useState<ConversationSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);

  useEffect(() => {
    load().then(setItems).catch((e: unknown) => setError(String(e)));
  }, [load]);

  const remove = (id: string) => {
    onDelete(id)
      .then(() => setItems((list) => (list ?? []).filter((c) => c.id !== id)))
      .catch((e: unknown) => setError(String(e)))
      .finally(() => setConfirming(null));
  };

  if (error) return <p className="drawer-error" role="alert">{error}</p>;
  if (items === null) return <p className="empty">Loading conversations…</p>;
  if (items.length === 0) return <p className="empty">No saved conversations yet.</p>;
  return (
    <ul className="history" aria-label="Saved conversations">
      {items.map((c) => (
        <li key={c.id}>
          <button type="button" className="history-open" onClick={() => onOpen(c.id)}>
            <span>{c.title || "(untitled)"}</span>
            <span className="setting-hint">
              {c.message_count} messages · {formatRelativeTime(c.updated_at)}
            </span>
          </button>
          {confirming === c.id ? (
            <button type="button" className="chip danger" onClick={() => remove(c.id)}>
              Confirm delete
            </button>
          ) : (
            <button type="button" className="chip" onClick={() => setConfirming(c.id)} aria-label={`Delete ${c.title}`}>
              Delete
            </button>
          )}
        </li>
      ))}
    </ul>
  );
}

interface ConversationPanelProps {
  messages: ChatEntry[];
  online: boolean;
  busy?: boolean;
  onSend(text: string): boolean;
  onCancel?(): void;
  onNew?(): void;
  history?: HistoryProps;
  voice?: VoiceControls;
}

export function ConversationPanel({
  messages,
  online,
  busy = false,
  onSend,
  onCancel,
  onNew,
  history,
  voice,
}: ConversationPanelProps) {
  const [draft, setDraft] = useState("");
  const [showHistory, setShowHistory] = useState(false);
  const listRef = useRef<HTMLOListElement>(null);
  const lastText = messages.at(-1)?.text.length ?? 0;

  useEffect(() => {
    const list = listRef.current;
    if (list && typeof list.scrollTo === "function") list.scrollTo({ top: list.scrollHeight });
  }, [messages.length, lastText]);

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    if (busy) return;
    if (onSend(draft)) setDraft("");
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit();
    }
  };

  return (
    <section className="panel conversation" aria-labelledby="conversation-title">
      <header className="panel-head">
        <h2 id="conversation-title" className="panel-title">Conversation</h2>
        <span className="panel-actions">
          {history ? (
            <button type="button" className="chip" aria-pressed={showHistory} onClick={() => setShowHistory((v) => !v)}>
              History
            </button>
          ) : null}
          {onNew ? (
            <button type="button" className="chip" disabled={busy} onClick={() => { setShowHistory(false); onNew(); }}>
              New chat
            </button>
          ) : null}
        </span>
      </header>

      {showHistory && history ? (
        <History
          load={history.load}
          onDelete={history.onDelete}
          onOpen={(id) => {
            setShowHistory(false);
            history.onOpen(id);
          }}
        />
      ) : (
        <ol className="messages" ref={listRef} aria-live="polite">
          {messages.length === 0 ? (
            <li className="empty">Ask anything in English. Type, or turn on voice in Settings.</li>
          ) : (
            messages.map((m) => <Entry key={m.id} entry={m} />)
          )}
        </ol>
      )}

      {voice ? <VoiceDock controls={voice} /> : null}

      <form className="composer" onSubmit={submit}>
        <textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder={online ? "Message ZORO" : "Waiting for the backend…"}
          aria-label="Message ZORO"
          rows={2}
          maxLength={8000}
          disabled={!online}
        />
        <div className="composer-actions">
          {voice ? (
            <VoiceButton controls={voice} online={online} />
          ) : (
            <button
              type="button"
              className="icon-button"
              disabled
              title="Voice is not available"
              aria-label="Voice input (not available)"
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <rect x="9" y="3" width="6" height="11" rx="3" />
                <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
              </svg>
            </button>
          )}
          {busy && onCancel ? (
            <button type="button" className="send-button stop" onClick={onCancel}>
              Stop
            </button>
          ) : (
            <button type="submit" className="send-button" disabled={!online || draft.trim() === ""}>
              Send
            </button>
          )}
        </div>
      </form>
    </section>
  );
}
