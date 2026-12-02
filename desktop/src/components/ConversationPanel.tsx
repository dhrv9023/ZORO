import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";

import type { ChatEntry } from "../lib/types";

interface ConversationPanelProps {
  messages: ChatEntry[];
  online: boolean;
  onSend(text: string): boolean;
}

export function ConversationPanel({ messages, online, onSend }: ConversationPanelProps) {
  const [draft, setDraft] = useState("");
  const listRef = useRef<HTMLOListElement>(null);

  useEffect(() => {
    const list = listRef.current;
    if (list && typeof list.scrollTo === "function") list.scrollTo({ top: list.scrollHeight });
  }, [messages.length]);

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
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
      <h2 id="conversation-title" className="panel-title">Conversation</h2>

      <ol className="messages" ref={listRef} aria-live="polite">
        {messages.length === 0 ? (
          <li className="empty">
            Type a message below. Voice input arrives in Phase 3, and full answers in Phase 2.
          </li>
        ) : (
          messages.map((m) => (
            <li key={m.id} className="message" data-role={m.role} data-kind={m.kind}>
              <span className="message-who">{m.role === "user" ? "You" : "ZORO"}</span>
              <p>{m.text}</p>
            </li>
          ))
        )}
      </ol>

      <form className="composer" onSubmit={submit}>
        <textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder={online ? "Message ZORO — English, हिन्दी or Hinglish" : "Waiting for the backend…"}
          aria-label="Message ZORO"
          rows={2}
          maxLength={4000}
          disabled={!online}
        />
        <div className="composer-actions">
          <button
            type="button"
            className="icon-button"
            disabled
            title="Voice input arrives in Phase 3"
            aria-label="Voice input (available in Phase 3)"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <rect x="9" y="3" width="6" height="11" rx="3" />
              <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
            </svg>
          </button>
          <button type="submit" className="send-button" disabled={!online || draft.trim() === ""}>
            Send
          </button>
        </div>
      </form>
    </section>
  );
}
