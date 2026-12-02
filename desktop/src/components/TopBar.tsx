import { useEffect, useState } from "react";

import type { Connection } from "../lib/store";
import "./voice.css";

const CONNECTION_LABEL: Record<Connection, string> = {
  connecting: "Linking",
  online: "Online",
  offline: "Reconnecting",
  failed: "Offline",
};

function useClock(): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const id = setInterval(() => setNow(new Date()), 1000);
    return () => clearInterval(id);
  }, []);
  return now;
}

interface TopBarProps {
  connection: Connection;
  version: string | null;
  /** True while the microphone is actually open. */
  micActive?: boolean;
  onOpenSettings(): void;
}

export function TopBar({ connection, version, micActive = false, onOpenSettings }: TopBarProps) {
  const now = useClock();
  const time = now.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  const seconds = String(now.getSeconds()).padStart(2, "0");
  const date = now.toLocaleDateString("en-IN", { weekday: "long", day: "numeric", month: "long", year: "numeric" });

  return (
    <header className="topbar">
      <div className="brand">
        <span className="brand-mark">ZORO</span>
        <span className="brand-sub">Personal AI Operating Companion</span>
      </div>

      <div className="clock" aria-label={`${time}, ${date}`}>
        <span className="clock-time">
          {time}
          <span className="clock-sec">{seconds}</span>
        </span>
        <span className="clock-date">{date}</span>
      </div>

      <div className="topbar-right">
        {micActive ? (
          <span className="mic-pill" role="status" aria-label="Microphone is on">
            <span className="dot" />
            Mic live
          </span>
        ) : null}
        <span className="link-pill" data-connection={connection}>
          <span className="dot" />
          {CONNECTION_LABEL[connection]}
          {version && connection === "online" ? <span className="muted"> · v{version}</span> : null}
        </span>
        <button type="button" className="icon-button" onClick={onOpenSettings} aria-label="Open settings">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M4 7h10M18 7h2M4 17h4M12 17h8" />
            <circle cx="16" cy="7" r="2" />
            <circle cx="10" cy="17" r="2" />
          </svg>
        </button>
      </div>
    </header>
  );
}
