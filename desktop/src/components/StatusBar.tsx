import type { ComponentHealth, ComponentStatus } from "../lib/types";

const STATUS_TEXT: Record<ComponentStatus, string> = {
  ok: "OK",
  degraded: "Degraded",
  unavailable: "Unavailable",
  not_configured: "Not configured",
  not_implemented: "Not built yet",
};

const NAMES: Record<string, string> = {
  core: "Core",
  database: "Memory DB",
  ollama: "Ollama",
  cloud: "Cloud AI",
  voice: "Voice",
};

export function StatusBar({ components }: { components: ComponentHealth[] }) {
  return (
    <footer className="statusbar">
      <ul aria-label="Component health">
        {components.length === 0 ? (
          <li className="muted">Component health unavailable</li>
        ) : (
          components.map((c) => (
            <li key={c.name} data-status={c.status} title={c.detail}>
              <span className="dot" />
              <span className="status-name">{NAMES[c.name] ?? c.name}</span>
              <span className="status-value">{STATUS_TEXT[c.status]}</span>
            </li>
          ))
        )}
      </ul>
    </footer>
  );
}
