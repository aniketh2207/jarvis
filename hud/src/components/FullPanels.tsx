import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import {
  buildAlerts,
  DrawerRecentItem,
  DrawerTelemetry,
  formatPct,
  formatSeconds,
  ReplyTimes,
  routeLabel,
  statusMeta,
} from "./HudDrawer";
import { TimerItem, timerText } from "./TimerPill";

export interface NoteItem {
  id: number;
  text: string;
}

const ACTIVITY_LIMIT = 8;

/** `canShrink` panels scroll when the screen is short, instead of pushing others off it. */
function Panel({
  title,
  canShrink = false,
  children,
}: {
  title: string;
  canShrink?: boolean;
  children: ReactNode;
}) {
  return (
    <section className={`holo-frame full-panel ${canShrink ? "can-shrink" : ""}`}>
      <div className="holo-panel">
        <div className="panel-title">{title}</div>
        {children}
      </div>
    </section>
  );
}

function Row({ label, value, percent }: { label: string; value: string; percent?: number | null }) {
  const known = typeof percent === "number" && Number.isFinite(percent);
  return (
    <div className="full-row">
      <span className="r-txt">{label}</span>
      <span className="full-value">{value}</span>
      {percent !== undefined && (
        <span className="metric-bar" aria-hidden="true">
          {known && <span style={{ width: `${Math.min(100, Math.max(0, percent))}%` }} />}
        </span>
      )}
    </div>
  );
}

const share = (used: number, limit: number) => (limit > 0 ? (used / limit) * 100 : null);

export function SystemPanel({ telemetry }: { telemetry: DrawerTelemetry | null }) {
  const battery = telemetry?.battery_percent;
  return (
    <Panel title="System">
      <Row label="CPU" value={formatPct(telemetry?.cpu_percent)} percent={telemetry?.cpu_percent ?? null} />
      <Row label="RAM" value={formatPct(telemetry?.ram_percent)} percent={telemetry?.ram_percent ?? null} />
      <Row label="VRAM" value={formatPct(telemetry?.vram_percent)} percent={telemetry?.vram_percent ?? null} />
      <Row label="Disk free" value={telemetry ? `${Math.round(telemetry.disk_free_gb)} GB` : "--"} />
      {typeof battery === "number" && (
        <Row label={telemetry?.power_plugged ? "Battery, charging" : "Battery"} value={formatPct(battery)} />
      )}
      {buildAlerts(telemetry).map((alert) => (
        <div key={alert.key} className={`full-alert tone-${alert.severity}`} role="alert">
          {alert.label}
        </div>
      ))}
    </Panel>
  );
}

export function TimersPanel({
  timers,
  now,
  onDismiss,
}: {
  timers: TimerItem[];
  now: number;
  onDismiss: () => void;
}) {
  return (
    <Panel title="Timers" canShrink>
      {timers.length === 0 && <div className="full-empty">No timers</div>}
      {timers.map((timer) => (
        <div key={timer.id} className="r-line">
          <span className="r-txt">{timer.name}</span>
          <span className="r-rt r-time">{timerText(timer, now)}</span>
        </div>
      ))}
      {timers.some((timer) => timer.state !== "running") && (
        <button type="button" className="panel-btn" onClick={onDismiss}>
          Dismiss finished
        </button>
      )}
    </Panel>
  );
}

export function NotesPanel({ notes, todos }: { notes: NoteItem[]; todos: NoteItem[] }) {
  return (
    <Panel title="Notes and to-dos" canShrink>
      {notes.length + todos.length === 0 && <div className="full-empty">Nothing saved</div>}
      {todos.map((todo) => (
        <div key={todo.id} className="full-note">
          <span aria-label="To-do">☐</span> {todo.text}
        </div>
      ))}
      {notes.map((note) => (
        <div key={note.id} className="full-note">
          {note.text}
        </div>
      ))}
    </Panel>
  );
}

/** `latest` changes whenever there is a new command, which is when the longer list is read again. */
export function ActivityPanel({ latest, url }: { latest: DrawerRecentItem[]; url: string }) {
  const [items, setItems] = useState<DrawerRecentItem[]>(latest);

  useEffect(() => {
    const request = new AbortController();
    setItems((shown) => (shown.length === 0 ? latest : shown));
    fetch(`${url}?limit=${ACTIVITY_LIMIT}`, { signal: request.signal })
      .then((response) => (response.ok ? response.json() : Promise.reject(response.status)))
      .then(setItems)
      .catch(() => {
        if (!request.signal.aborted) setItems(latest); // The last three are better than old ones
      });
    return () => request.abort();
  }, [latest, url]);

  return (
    <Panel title="Activity" canShrink>
      {items.length === 0 && <div className="full-empty">Nothing yet</div>}
      {items.map((item) => {
        const st = statusMeta(item.status);
        return (
          <div key={item.id} className="r-line">
            <span className={`r-icon tone-${st.tone}`} role="img" aria-label={st.text}>
              {st.icon}
            </span>
            <span className="r-txt" title={item.raw_transcript}>
              {item.raw_transcript}
            </span>
            <span className="r-rt">{routeLabel(item.route)}</span>
          </div>
        );
      })}
    </Panel>
  );
}

export function UsagePanel({ telemetry }: { telemetry: DrawerTelemetry | null }) {
  const web = telemetry?.web_today;
  const webCap = telemetry?.web_daily_cap ?? 0;
  return (
    <Panel title="AI usage">
      <Row
        label="AI calls today"
        value={telemetry ? `${telemetry.vertex_today}/${telemetry.vertex_daily_cap}` : "--"}
        percent={telemetry ? share(telemetry.vertex_today, telemetry.vertex_daily_cap) : null}
      />
      {typeof web === "number" ? (
        <Row label="Web questions today" value={`${web}/${webCap}`} percent={share(web, webCap)} />
      ) : (
        <Row label="Web questions" value={telemetry ? "Off" : "--"} />
      )}
      <Row label="Cost this month" value={telemetry ? `₹${telemetry.monthly_cost_inr.toFixed(2)}` : "--"} />
    </Panel>
  );
}

const speed = (times: ReplyTimes | undefined) =>
  times && times.p50_ms !== null && times.p95_ms !== null
    ? `${formatSeconds(times.p50_ms)} (slow: ${formatSeconds(times.p95_ms)})`
    : "--";

export function SpeedPanel({ telemetry }: { telemetry: DrawerTelemetry | null }) {
  return (
    <Panel title="Reply speed">
      <Row label="Local" value={speed(telemetry?.reply_times?.local)} />
      <Row label="AI" value={speed(telemetry?.reply_times?.model)} />
    </Panel>
  );
}
