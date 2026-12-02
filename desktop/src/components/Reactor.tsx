import type { CSSProperties } from "react";

import type { AssistantState } from "../lib/types";
import "./reactor.css";

export const STATE_LABELS: Record<AssistantState, string> = {
  idle: "Standing by",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Speaking",
  executing: "Executing",
  error: "Fault",
};

const TICKS = 90;
const WAVE_BARS = 56;
const SEGMENTS = 6;

function polar(r: number, deg: number): [number, number] {
  const rad = ((deg - 90) * Math.PI) / 180;
  return [r * Math.cos(rad), r * Math.sin(rad)];
}

function ringSegment(rIn: number, rOut: number, from: number, to: number): string {
  const [x1, y1] = polar(rOut, from);
  const [x2, y2] = polar(rOut, to);
  const [x3, y3] = polar(rIn, to);
  const [x4, y4] = polar(rIn, from);
  const large = to - from > 180 ? 1 : 0;
  return [
    `M ${x1} ${y1}`,
    `A ${rOut} ${rOut} 0 ${large} 1 ${x2} ${y2}`,
    `L ${x3} ${y3}`,
    `A ${rIn} ${rIn} 0 ${large} 0 ${x4} ${y4}`,
    "Z",
  ].join(" ");
}

const ticks = Array.from({ length: TICKS }, (_, i) => {
  const major = i % 15 === 0;
  const [x1, y1] = polar(major ? 186 : 194, (i * 360) / TICKS);
  const [x2, y2] = polar(202, (i * 360) / TICKS);
  return { x1, y1, x2, y2, major };
});

const segments = Array.from({ length: SEGMENTS }, (_, i) => {
  const span = 360 / SEGMENTS;
  return ringSegment(66, 92, i * span + 4, (i + 1) * span - 4);
});

const bars = Array.from({ length: WAVE_BARS }, (_, i) => i);

interface ReactorProps {
  state: AssistantState;
  /** Live audio level 0..1: the microphone while listening, the speaker while speaking. */
  level?: number;
  /** A brief flash after ZORO was interrupted. */
  flash?: boolean;
  /** Waiting for the wake phrase (a calm, distinct idle). */
  wake?: boolean;
}

export function Reactor({ state, level = 0, flash = false, wake = false }: ReactorProps) {
  const style = { "--level": Math.min(1, Math.max(0, level)) } as CSSProperties;
  return (
    <div className="reactor" data-state={state} data-flash={flash} data-wake={wake} style={style} role="img" aria-label={`ZORO: ${STATE_LABELS[state]}`}>
      <svg viewBox="-220 -220 440 440" aria-hidden="true">
        <defs>
          <radialGradient id="reactor-core-fill">
            <stop offset="0%" stopColor="#ffffff" stopOpacity="0.95" />
            <stop offset="35%" className="r-stop" stopOpacity="0.85" />
            <stop offset="100%" className="r-stop" stopOpacity="0" />
          </radialGradient>
          <filter id="reactor-glow" x="-50%" y="-50%" width="200%" height="200%">
            <feGaussianBlur stdDeviation="5" result="blur" />
            <feMerge>
              <feMergeNode in="blur" />
              <feMergeNode in="SourceGraphic" />
            </feMerge>
          </filter>
        </defs>

        <g className="r-ticks">
          {ticks.map((t, i) => (
            <line key={i} x1={t.x1} y1={t.y1} x2={t.x2} y2={t.y2} className={t.major ? "major" : undefined} />
          ))}
        </g>

        <circle className="r-ring" r="176" />
        <circle className="r-arc r-arc-outer" r="164" pathLength={100} />
        <circle className="r-arc r-arc-inner" r="148" pathLength={100} />

        <g className="r-pulses">
          <circle r="120" />
          <circle r="120" />
          <circle r="120" />
        </g>

        <g className="r-think">
          <circle className="r-think-a" r="134" pathLength={100} />
          <circle className="r-think-b" r="120" pathLength={100} />
        </g>

        <circle className="r-progress" r="138" pathLength={100} />

        <g className="r-wave">
          {bars.map((i) => (
            <g key={i} transform={`rotate(${(i * 360) / WAVE_BARS})`}>
              <line y1={-102} y2={-116} style={{ "--i": i } as CSSProperties} />
            </g>
          ))}
        </g>

        <g className="r-segments" filter="url(#reactor-glow)">
          {segments.map((d, i) => (
            <path key={i} d={d} />
          ))}
        </g>

        <circle className="r-core-glow" r="64" fill="url(#reactor-core-fill)" />
        <circle className="r-core" r="40" />
        <path className="r-mark" d="M -16 -15 H 16 L -16 15 H 16" />
      </svg>
    </div>
  );
}
