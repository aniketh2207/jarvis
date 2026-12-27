import type { RefObject } from "react";
import type { PaletteName } from "../palette";
import { PalettePicker } from "./PalettePicker";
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
  today?: TodaySummary;
  uptime_s?: number;
  abilities?: { voice: boolean; ai: boolean; web: boolean; screen: boolean; alerts: boolean };
}

/** Commands and spending since midnight. */
interface TodaySummary {
  commands: number;
  ok: number;
  failed: number;
  cost_inr: number;
  ai_cost_inr: number;
  web_cost_inr: number;
  voice_cost_inr: number;
  average_cost_inr: number | null;
  cost_by_hour_inr: number[]; // Running total, one value for each hour so far
}

export interface ReplyTimes {
  count: number;
  p50_ms: number | null;
  p95_ms: number | null;
}

export interface DrawerRecentItem {
  id: number;
  timestamp?: string;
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
  short: string;
}

export function buildAlerts(telemetry: DrawerTelemetry | null): AlertItem[] {
  if (!telemetry) return [];
  const alerts: AlertItem[] = [];
  if (telemetry.disk_free_gb < 20) {
    alerts.push({
      key: "disk",
      severity: "warning",
      short: "Low disk",
      label: `Low disk space: ${telemetry.disk_free_gb.toFixed(1)} GB free`,
    });
  }
  if (telemetry.ram_percent > 90) {
    alerts.push({
      key: "ram",
      severity: "warning",
      short: "High memory",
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
      short: "High VRAM",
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
      short: "Low battery",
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
      short: atCap ? "AI limit" : "Near AI limit",
      label: `Vertex calls ${atCap ? "at" : "near"} cap: ${telemetry.vertex_today}/${telemetry.vertex_daily_cap}`,
    });
  }
  return alerts;
}

export function statusMeta(status: string): { text: string; icon: string; tone: "ok" | "warning" | "error" } {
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

const EVENT_NAMES: Record<string, string> = {
  "[wake-only]": "Hey Jarvis",
  "[timer]": "Timer finished",
  "[alert]": "Spoken alert",
  "[watch]": "Watch Mode",
  "[note]": "Note or to-do",
};

/** What was said, or a plain name for entries that keep no words. */
export function commandText(item: DrawerRecentItem): string {
  return EVENT_NAMES[item.raw_transcript] ?? item.raw_transcript;
}

export function routeLabel(route: string): string {
  return route === "local_fast_path" ? "Local" : "Cloud";
}

export function formatLatency(ms: number): string {
  return ms < 1000 ? `${Math.round(ms)} ms` : formatSeconds(ms);
}

function actionLabel(item: DrawerActionItem): string {
  if (item.tool === "unknown") return "Refused action";
  return `${item.tool} ${item.action}`.replace(/_/g, " ");
}

export function formatTime(timestamp: string): string {
  return new Date(timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

export function formatSeconds(ms: number): string {
  return `${(ms / 1000).toFixed(1)} s`;
}

function formatReplyTimes(times: ReplyTimes | undefined): string {
  if (!times || times.p50_ms === null || times.p95_ms === null) return "--";
  return `${formatSeconds(times.p50_ms)} / ${formatSeconds(times.p95_ms)}`;
}

export function formatPct(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "--";
  return `${Math.round(value)}%`;
}

/** One system number with a small bar under it; no bar when the value is unknown. */
function Metric({ label, text, percent }: { label: string; text: string; percent?: number | null }) {
  const known = typeof percent === "number" && Number.isFinite(percent);
  return (
    <div className="metric-cell">
      <span className="metric-lbl">{label}</span>
      <span className="metric-num">{text}</span>
      <span className="metric-bar" aria-hidden="true">
        {known && <span style={{ width: `${Math.min(100, Math.max(0, percent))}%` }} />}
      </span>
    </div>
  );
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
  onClose,
  onFullScreen,
  palette,
  onChoosePalette,
  sizePercent,
  onResetSize,
  onResetPosition,
  onCloseHud,
}: {
  drawerRef: RefObject<HTMLDivElement>;
  telemetry: DrawerTelemetry | null;
  recent: DrawerRecentItem[];
  actions: DrawerActionItem[];
  timers: TimerItem[];
  now: number;
  settingsOpen: boolean;
  onToggleSettings: () => void;
  onClose: () => void;
  onFullScreen: () => void;
  palette: PaletteName;
  onChoosePalette: (name: PaletteName) => void;
  sizePercent: number;
  onResetSize: () => void;
  onResetPosition: () => void;
  onCloseHud: () => void;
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
    <div ref={drawerRef} className="holo-frame drawer-frame">
      <div className="holo-panel drawer-panel">
        <div className="drawer-head">
          <span className="drawer-title">Jarvis</span>
          <button type="button" className="panel-btn" onClick={onFullScreen}>
            Full screen
          </button>
          <button
            type="button"
            className={`panel-btn ${settingsOpen ? "active" : ""}`}
            aria-expanded={settingsOpen}
            onClick={onToggleSettings}
          >
            Settings
          </button>
          <button type="button" className="panel-btn" aria-label="Close panel" onClick={onClose}>
            ✕
          </button>
        </div>

        {latest ? (
          <section>
            <div className="panel-title">Last command</div>
            <div className="latest-transcript">{commandText(latest)}</div>
            <div className="latest-meta">
              <span>
                {[latest.tool_name, routeLabel(latest.route), formatLatency(latest.latency_ms)]
                  .filter(Boolean)
                  .join(", ")}
              </span>
              <span className={`meta-status tone-${statusMeta(latest.status).tone}`}>
                <span aria-hidden="true">{statusMeta(latest.status).icon}</span>{" "}
                {statusMeta(latest.status).text}
              </span>
            </div>
          </section>
        ) : (
          <div className="drawer-empty">Say &apos;Hey Jarvis&apos; or click the core</div>
        )}

        {alerts.length > 0 && (
          <section role="alert">
            <div className="panel-title tone-warning">Alerts</div>
            {alerts.map((alert) => (
              <div key={alert.key} className={`r-line tone-${alert.severity}`}>
                <span aria-hidden="true">{alert.severity === "error" ? "✕" : "▲"}</span>
                <span>{alert.label}</span>
              </div>
            ))}
          </section>
        )}

        {older.length > 0 && (
          <section>
            <div className="panel-title">Recent</div>
            {older.map((item) => {
              const st = statusMeta(item.status);
              return (
                <div key={item.id} className="r-line">
                  <span className={`r-icon tone-${st.tone}`} role="img" aria-label={st.text}>
                    {st.icon}
                  </span>
                  <span className="r-txt">{commandText(item)}</span>
                  <span className="r-rt">{routeLabel(item.route)}</span>
                </div>
              );
            })}
          </section>
        )}

        {timers.length > 0 && (
          <section>
            <div className="panel-title">Timers</div>
            {timers.map((timer) => (
              <div key={timer.id} className="r-line">
                <span className="r-txt">{timer.name}</span>
                <span className="r-rt r-time">{timerText(timer, now)}</span>
              </div>
            ))}
          </section>
        )}

        <section>
          <div className="panel-title">System</div>
          <div className="drawer-metrics">
            <Metric label="CPU" text={formatPct(telemetry?.cpu_percent)} percent={telemetry?.cpu_percent} />
            <Metric label="RAM" text={formatPct(telemetry?.ram_percent)} percent={telemetry?.ram_percent} />
            <Metric label="VRAM" text={formatPct(telemetry?.vram_percent)} percent={telemetry?.vram_percent} />
            <Metric label="Battery" text={batteryText} percent={telemetry?.battery_percent} />
          </div>
        </section>

        <section>
          <div className="panel-title">Colors</div>
          <PalettePicker selected={palette} onChoose={onChoosePalette} />
        </section>

        {settingsOpen && (
          <section className="drawer-settings">
            <div className="panel-title">Settings</div>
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
            <div className="panel-title setting-heading">Recent actions</div>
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
            <div className="setting-row">
              <span className="setting-lbl">HUD size (Ctrl+scroll on the core)</span>
              <span className="setting-val">{sizePercent}%</span>
            </div>
            <div className="setting-buttons">
              <button type="button" className="panel-btn" onClick={onResetSize}>
                Reset size
              </button>
              <button type="button" className="panel-btn" onClick={onResetPosition}>
                Reset position
              </button>
            </div>
          </section>
        )}

        <button
          type="button"
          className="panel-btn close-hud"
          title="Closes only the HUD; Jarvis keeps listening if it is running"
          onClick={onCloseHud}
        >
          Close HUD
        </button>
      </div>
    </div>
  );
}
