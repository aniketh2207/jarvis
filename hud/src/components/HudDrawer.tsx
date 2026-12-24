import type { RefObject } from "react";
import { TimerItem, timerText } from "./TimerPill";

export interface DrawerTelemetry {
  cpu_percent: number;
  ram_percent: number;
  ram_used_gb: number;
  ram_total_gb: number;
  gpu_percent?: number | null;
  vram_percent?: number | null;
  vram_used_gb?: number | null;
  vram_total_gb?: number | null;
  disk_percent: number;
  disk_free_gb: number;
  battery_percent: number | null;
  power_plugged: boolean | null;
  vertex_today: number;
  vertex_daily_cap: number;
  monthly_cost_inr: number;
  chirp_remaining: number;
  chirp_limit: number;
  total_commands: number;
  web_today?: number | null; // null when web answers are switched off
  web_daily_cap?: number;
  reply_times?: { local: ReplyTimes; model: ReplyTimes };
}

interface ReplyTimes {
  count: number;
  p50_ms: number | null;
  p95_ms: number | null;
}

export interface DrawerRecentItem {
  id: number;
  raw_transcript: string;
  route: string;
  tool_name: string | null;
  status: string;
  latency_ms: number;
}

export interface DrawerActionItem {
  id: number;
  timestamp: string;
  tool: string;
  action: string;
  risk: "read" | "reversible" | "destructive" | "unknown";
  confirmed: boolean;
  status: string;
}

interface AlertItem {
  key: string;
  severity: "warning" | "error";
  label: string;
}

function buildAlerts(telemetry: DrawerTelemetry | null): AlertItem[] {
  if (!telemetry) return [];
  const alerts: AlertItem[] = [];
  if (telemetry.disk_free_gb < 20) {
    alerts.push({
      key: "disk",
      severity: "warning",
      label: `Low disk space: ${telemetry.disk_free_gb.toFixed(1)} GB free`,
    });
  }
  if (telemetry.ram_percent > 90) {
    alerts.push({
      key: "ram",
      severity: "warning",
      label: `High RAM usage: ${Math.round(telemetry.ram_percent)}%`,
    });
  }
  if (
    telemetry.vram_percent !== null &&
    telemetry.vram_percent !== undefined &&
    telemetry.vram_percent > 90
  ) {
    alerts.push({
      key: "vram",
      severity: "warning",
      label: `High VRAM usage: ${Math.round(telemetry.vram_percent)}%`,
    });
  }
  if (
    telemetry.battery_percent !== null &&
    telemetry.battery_percent !== undefined &&
    telemetry.battery_percent < 20 &&
    telemetry.power_plugged === false
  ) {
    alerts.push({
      key: "battery",
      severity: "warning",
      label: `Low battery: ${Math.round(telemetry.battery_percent)}% unplugged`,
    });
  }
  if (
    telemetry.vertex_daily_cap > 0 &&
    telemetry.vertex_today >= telemetry.vertex_daily_cap * 0.8
  ) {
    const atCap = telemetry.vertex_today >= telemetry.vertex_daily_cap;
    alerts.push({
      key: "vertex",
      severity: atCap ? "error" : "warning",
      label: `Vertex calls ${atCap ? "at" : "near"} cap: ${telemetry.vertex_today}/${telemetry.vertex_daily_cap}`,
    });
  }
  return alerts;
}

function statusMeta(status: string): { text: string; icon: string; tone: "ok" | "warning" | "error" } {
  switch (status) {
    case "error":
      return { text: "Failed", icon: "✕", tone: "error" };
    case "unsupported":
      return { text: "Unsupported", icon: "!", tone: "warning" };
    case "needs_confirmation":
      return { text: "Confirm", icon: "?", tone: "warning" };
    default:
      return { text: "Done", icon: "✓", tone: "ok" };
  }
}

function routeLabel(route: string): string {
  return route === "local_fast_path" ? "local" : "cloud";
}

function actionLabel(item: DrawerActionItem): string {
  if (item.tool === "unknown") return "Refused action";
  return `${item.tool} ${item.action}`.replace(/_/g, " ");
}

function formatTime(timestamp: string): string {
  return new Date(timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function formatReplyTimes(times: ReplyTimes | undefined): string {
  if (!times || times.p50_ms === null || times.p95_ms === null) return "--";
  return `${(times.p50_ms / 1000).toFixed(1)} s / ${(times.p95_ms / 1000).toFixed(1)} s`;
}

function formatPct(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "--";
  return `${Math.round(value)}%`;
}

export function HudDrawer({
  drawerRef,
  telemetry,
  recent,
  actions,
  timers,
  now,
  settingsOpen,
  onToggleSettings,
  onResetPosition,
}: {
  drawerRef: RefObject<HTMLDivElement>;
  telemetry: DrawerTelemetry | null;
  recent: DrawerRecentItem[];
  actions: DrawerActionItem[];
  timers: TimerItem[];
  now: number;
  settingsOpen: boolean;
  onToggleSettings: () => void;
  onResetPosition: () => void;
}) {
  const latest = recent.length > 0 ? recent[0] : null;
  const older = recent.length > 1 ? recent.slice(1) : [];
  const alerts = buildAlerts(telemetry);

  const batteryText =
    telemetry === null
      ? "--"
      : telemetry.battery_percent === null || telemetry.battery_percent === undefined
        ? "AC"
        : `${Math.round(telemetry.battery_percent)}%${telemetry.power_plugged ? "+" : ""}`;

  return (
    <div ref={drawerRef} className="ultron-drawer">
      {/* 1. Header */}
      <div className="drawer-head">
        <span className="drawer-title">Jarvis</span>
        <button
          type="button"
          className={`drawer-toggle ${settingsOpen ? "active" : ""}`}
          aria-expanded={settingsOpen}
          onClick={onToggleSettings}
        >
          Settings
        </button>
      </div>

      {/* 2. Latest command & 3. Other recent items */}
      {latest ? (
        <>
          <div className="drawer-latest">
            <div className="latest-transcript">{latest.raw_transcript}</div>
            <div className="latest-meta">
              {latest.tool_name && <span className="meta-chip">{latest.tool_name}</span>}
              <span className="meta-chip">{routeLabel(latest.route)}</span>
              <span className="meta-num">{Math.round(latest.latency_ms)} ms</span>
              {(() => {
                const st = statusMeta(latest.status);
                return (
                  <span className={`meta-status tone-${st.tone}`}>
                    <span aria-hidden="true">{st.icon}</span> {st.text}
                  </span>
                );
              })()}
            </div>
          </div>

          {older.length > 0 && (
            <div className="drawer-recent">
              {older.map((item) => {
                const st = statusMeta(item.status);
                return (
                  <div key={item.id} className="r-line">
                    <span className={`r-icon tone-${st.tone}`} aria-hidden="true">
                      {st.icon}
                    </span>
                    <span className="r-txt">{item.raw_transcript}</span>
                    <span className="r-rt">{routeLabel(item.route)}</span>
                  </div>
                );
              })}
            </div>
          )}
        </>
      ) : (
        <div className="drawer-empty">Say &apos;Hey Jarvis&apos; or click the sphere</div>
      )}

      {/* Timers (only shown when there are some) */}
      {timers.length > 0 && (
        <div className="drawer-recent">
          {timers.map((timer) => (
            <div key={timer.id} className="r-line">
              <span className="r-txt">{timer.name}</span>
              <span className="r-rt">{timerText(timer, now)}</span>
            </div>
          ))}
        </div>
      )}

      {/* 4. Alerts (only shown when true) */}
      {alerts.length > 0 && (
        <div className="drawer-alerts" role="alert">
          {alerts.map((alert) => (
            <div key={alert.key} className={`alert-row tone-${alert.severity}`}>
              <span aria-hidden="true">{alert.severity === "error" ? "✕" : "▲"}</span>
              <span>{alert.label}</span>
            </div>
          ))}
        </div>
      )}

      {/* 5. Compact system metrics row */}
      <div className="drawer-metrics">
        <div className="metric-cell">
          <span className="metric-lbl">CPU</span>
          <span className="metric-num">{telemetry ? formatPct(telemetry.cpu_percent) : "--"}</span>
        </div>
        <div className="metric-cell">
          <span className="metric-lbl">RAM</span>
          <span className="metric-num">{telemetry ? formatPct(telemetry.ram_percent) : "--"}</span>
        </div>
        <div className="metric-cell">
          <span className="metric-lbl">VRAM</span>
          <span className="metric-num">{telemetry ? formatPct(telemetry.vram_percent) : "--"}</span>
        </div>
        <div className="metric-cell">
          <span className="metric-lbl">Battery</span>
          <span className="metric-num">{batteryText}</span>
        </div>
      </div>

      {/* 6. Collapsed Settings */}
      {settingsOpen && (
        <div className="drawer-settings">
          <div className="setting-row">
            <span className="setting-lbl">Vertex calls today</span>
            <span className="setting-val">
              {telemetry ? `${telemetry.vertex_today}/${telemetry.vertex_daily_cap}` : "--"}
            </span>
          </div>
          <div className="setting-row">
            <span className="setting-lbl">Web questions today</span>
            <span className="setting-val">
              {typeof telemetry?.web_today === "number"
                ? `${telemetry.web_today}/${telemetry.web_daily_cap}`
                : "Off"}
            </span>
          </div>
          <div className="setting-row">
            <span className="setting-lbl">Monthly cost</span>
            <span className="setting-val">
              {telemetry ? `₹${telemetry.monthly_cost_inr.toFixed(3)}` : "--"}
            </span>
          </div>
          <div className="setting-row">
            <span className="setting-lbl">Chirp characters left</span>
            <span className="setting-val">
              {telemetry ? telemetry.chirp_remaining.toLocaleString() : "--"}
            </span>
          </div>
          <div className="setting-row" title="Half of replies start within the first time, 95% within the second">
            <span className="setting-lbl">Local reply p50 / p95</span>
            <span className="setting-val">{formatReplyTimes(telemetry?.reply_times?.local)}</span>
          </div>
          <div className="setting-row" title="Half of replies start within the first time, 95% within the second">
            <span className="setting-lbl">AI reply p50 / p95</span>
            <span className="setting-val">{formatReplyTimes(telemetry?.reply_times?.model)}</span>
          </div>
          <div className="setting-lbl setting-heading">Recent actions</div>
          {actions.length === 0 && <div className="r-line">None yet</div>}
          {actions.map((item) => {
            const st = statusMeta(item.status);
            return (
              <div key={item.id} className="r-line" title={st.text}>
                <span className={`r-icon tone-${st.tone}`} role="img" aria-label={st.text}>
                  {st.icon}
                </span>
                <span className="r-txt">{actionLabel(item)}</span>
                <span className="r-rt">
                  {item.risk}
                  {item.confirmed ? ", confirmed" : ""} {formatTime(item.timestamp)}
                </span>
              </div>
            );
          })}
          <button
            type="button"
            className="drawer-reset-btn"
            onClick={onResetPosition}
          >
            Reset position
          </button>
        </div>
      )}
    </div>
  );
}
