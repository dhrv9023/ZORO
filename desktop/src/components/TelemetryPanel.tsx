import { formatBytes, formatDuration, formatPercent } from "../lib/format";
import type { SystemMetrics } from "../lib/types";

interface MeterProps {
  label: string;
  value: string;
  detail?: string;
  percent: number;
}

function Meter({ label, value, detail, percent }: MeterProps) {
  const level = percent >= 90 ? "high" : percent >= 75 ? "warn" : "normal";
  return (
    <div className="meter" data-level={level}>
      <div className="meter-head">
        <span className="label">{label}</span>
        <span className="meter-value">{value}</span>
      </div>
      <div className="meter-track">
        <div className="meter-fill" style={{ width: `${Math.min(100, Math.max(0, percent))}%` }} />
      </div>
      {detail ? <div className="meter-detail">{detail}</div> : null}
    </div>
  );
}

function Sparkline({ values }: { values: number[] }) {
  if (values.length < 2) return <div className="sparkline sparkline-empty" />;
  const w = 240;
  const h = 44;
  const step = w / (values.length - 1);
  const points = values.map((v, i) => `${(i * step).toFixed(1)},${(h - (v / 100) * h).toFixed(1)}`);
  return (
    <svg className="sparkline" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" aria-hidden="true">
      <polygon className="sparkline-area" points={`0,${h} ${points.join(" ")} ${w},${h}`} />
      <polyline className="sparkline-line" points={points.join(" ")} />
    </svg>
  );
}

interface TelemetryPanelProps {
  metrics: SystemMetrics | null;
  cpuHistory: number[];
}

export function TelemetryPanel({ metrics, cpuHistory }: TelemetryPanelProps) {
  return (
    <section className="panel telemetry" aria-labelledby="telemetry-title">
      <h2 id="telemetry-title" className="panel-title">System</h2>
      {metrics === null ? (
        <p className="empty">Waiting for telemetry…</p>
      ) : (
        <>
          <div className="cpu-block">
            <Meter
              label="CPU"
              value={formatPercent(metrics.cpu_percent)}
              detail={`${metrics.cpu_count} logical cores`}
              percent={metrics.cpu_percent}
            />
            <Sparkline values={cpuHistory} />
          </div>
          <Meter
            label="Memory"
            value={formatPercent(metrics.memory.percent)}
            detail={`${formatBytes(metrics.memory.available)} free of ${formatBytes(metrics.memory.total)}`}
            percent={metrics.memory.percent}
          />
          {metrics.gpu ? (
            <Meter
              label="GPU"
              value={formatPercent(metrics.gpu.utilization_percent)}
              detail={`VRAM ${Math.round(metrics.gpu.memory_used_mb)} / ${Math.round(metrics.gpu.memory_total_mb)} MB${
                metrics.gpu.temperature_c === null ? "" : ` · ${Math.round(metrics.gpu.temperature_c)}°C`
              }`}
              percent={metrics.gpu.utilization_percent}
            />
          ) : null}
          <Meter
            label={`Disk ${metrics.disk.path.replace(/\\$/, "")}`}
            value={formatPercent(metrics.disk.percent)}
            detail={`${formatBytes(metrics.disk.free)} free`}
            percent={metrics.disk.percent}
          />
          <dl className="facts">
            {metrics.battery ? (
              <div>
                <dt>Battery</dt>
                <dd>
                  {formatPercent(metrics.battery.percent)}
                  {metrics.battery.plugged_in ? " · charging" : ""}
                </dd>
              </div>
            ) : null}
            <div>
              <dt>Uptime</dt>
              <dd>{formatDuration(metrics.uptime_s)}</dd>
            </div>
            <div>
              <dt>ZORO memory</dt>
              <dd>{formatBytes(metrics.process_rss)}</dd>
            </div>
            {metrics.gpu ? (
              <div>
                <dt>GPU</dt>
                <dd className="truncate" title={metrics.gpu.name}>{metrics.gpu.name.replace(/^NVIDIA (GeForce )?/, "")}</dd>
              </div>
            ) : null}
          </dl>
        </>
      )}
    </section>
  );
}
