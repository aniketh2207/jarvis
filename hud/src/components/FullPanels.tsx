import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import type { Reply } from "../useJarvisSocket";
import {
  buildAlerts,
  commandText,
  DrawerRecentItem,
  DrawerTelemetry,
  formatPct,
  formatSeconds,
  formatTime,
  ReplyTimes,
  routeLabel,
  statusMeta,
} from "./HudDrawer";
import { replyDetails, replyTitle } from "./ReplyBox";
import { TimerItem, timerText } from "./TimerPill";

export interface NoteItem {
  id: number;
  text: string;
  created_at?: string;
}

type Tone = "ok" | "warning" | "error" | "dim";

const ACTIVITY_LIMIT = 16;
const NEAR_LIMIT = 0.8;
const BAR_CELLS = 26;

/** A framed panel; `className` may add "can-shrink" (scrolls on short screens) and "grows". */
function Panel({
  title,
  tag,
  tagTone = "ok",
  className = "",
  children,
}: {
  title: string;
  tag?: string;
  tagTone?: Tone;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section className={`holo-frame full-panel ${className}`}>
      <div className="holo-panel">
        <div className="full-title">
          <span>{title}</span>
          {tag && <span className={`full-tag tone-${tagTone}`}>{tag}</span>}
        </div>
        <div className="full-content">{children}</div>
      </div>
    </section>
  );
}

function Row({ label, note, value, tone }: { label: string; note?: string; value: string; tone?: Tone }) {
  return (
    <div className="full-row">
      <span className="r-txt">
        {label} {note && <span className="tone-dim">{note}</span>}
      </span>
      <span className={`full-value ${tone ? `tone-${tone}` : ""}`}>{value}</span>
    </div>
  );
}

/** A bar of small cells. `mark` shows where a limit is getting close. */
function CellBar({ share, mark }: { share: number | null; mark?: boolean }) {
  const filled = share === null ? 0 : Math.round(Math.min(1, Math.max(0, share)) * BAR_CELLS);
  return (
    <div className="cell-bar" aria-hidden="true">
      {mark && <span className="cell-mark" style={{ left: `${(Math.floor(NEAR_LIMIT * BAR_CELLS) / BAR_CELLS) * 100}%` }} />}
      <span className="cell-fill" style={{ width: `max(0px, calc(${(filled / BAR_CELLS) * 100}% - 2px))` }} />
    </div>
  );
}

const shareOf = (used: number | null | undefined, limit: number | null | undefined) =>
  typeof used === "number" && limit ? used / limit : null;
const percentText = (share: number | null) => (share === null ? "--" : formatPct(share * 100));
const rupees = (amount: number | undefined) => (amount === undefined ? "--" : `₹${amount.toFixed(2)}`);

export function LimitsPanel({ telemetry }: { telemetry: DrawerTelemetry | null }) {
  const ai = shareOf(telemetry?.vertex_today, telemetry?.vertex_daily_cap);
  const web = shareOf(telemetry?.web_today, telemetry?.web_daily_cap);
  const voice = telemetry
    ? shareOf(telemetry.chirp_limit - telemetry.chirp_remaining, telemetry.chirp_limit)
    : null;
  const highest = Math.max(ai ?? 0, web ?? 0, voice ?? 0);
  const [tag, tone]: [string, Tone] =
    highest >= 1 ? ["Limit reached", "error"] : highest >= NEAR_LIMIT ? ["Near limit", "warning"] : ["OK", "ok"];
  return (
    <Panel title="Usage limits" tag={telemetry ? tag : undefined} tagTone={tone}>
      <Row label="AI calls" note="today" value={percentText(ai)} />
      <CellBar share={ai} mark />
      <Row
        label="Web questions"
        note="today"
        value={telemetry && typeof telemetry.web_today !== "number" ? "Off" : percentText(web)}
      />
      <CellBar share={web} mark />
      <Row label="Voice characters" note="this month" value={percentText(voice)} />
      <CellBar share={voice} mark />
    </Panel>
  );
}

const clockTime = (unixSeconds: number) => formatTime(new Date(unixSeconds * 1000).toISOString());

export function TodayPanel({
  timers,
  notes,
  now,
  onDismiss,
}: {
  timers: TimerItem[];
  notes: NoteItem[];
  now: number;
  onDismiss: () => void;
}) {
  const finished = timers.some((timer) => timer.state !== "running");
  const next = timers.find((timer) => timer.state === "running");
  return (
    <Panel
      title="Today"
      tag={finished ? "Timer done" : timers.length > 0 ? `${timers.length} set` : undefined}
      tagTone={finished ? "warning" : "ok"}
      className="can-shrink grows"
    >
      {next && (
        <div className="full-row">
          <span className="tone-dim">Next</span>
          <span className="r-txt full-next">
            {next.name} in {timerText(next, now)}
          </span>
        </div>
      )}
      {timers.length === 0 && <div className="tone-dim">No timers or reminders</div>}
      {timers.map((timer) => (
        <div key={timer.id} className={`full-row ${timer === next ? "full-highlight" : ""}`}>
          <span className="full-time">{clockTime(timer.due_at)}</span>
          <span className="r-txt">{timer.name}</span>
          <span className={timer.state === "running" ? "tone-dim" : "tone-warning"}>
            {timerText(timer, now)}
          </span>
        </div>
      ))}
      {finished && (
        <button type="button" className="panel-btn" onClick={onDismiss}>
          Dismiss finished
        </button>
      )}
      <div className="full-subtitle">Newest notes</div>
      {notes.length === 0 && <div className="tone-dim">No notes yet</div>}
      {notes.map((note) => (
        <div key={note.id} className="full-note">
          {note.text}
        </div>
      ))}
    </Panel>
  );
}

const CHART_WIDTH = 200;
const CHART_HEIGHT = 40;

/** Turns values into the points of an SVG line, highest value at the top. */
function chartPoints(values: number[], top: number): string {
  const step = CHART_WIDTH / Math.max(1, values.length - 1);
  return values
    .map((value, i) => `${(i * step).toFixed(1)},${(CHART_HEIGHT - 2 - (value / top) * (CHART_HEIGHT - 4)).toFixed(1)}`)
    .join(" ");
}

function Chart({ values, top, filled, label }: { values: number[]; top: number; filled?: boolean; label: string }) {
  if (values.length < 2) return <div className="full-chart" />;
  const points = chartPoints(values, top);
  return (
    <svg
      className="full-chart"
      viewBox={`0 0 ${CHART_WIDTH} ${CHART_HEIGHT}`}
      preserveAspectRatio="none"
      role="img"
      aria-label={label}
    >
      {filled && (
        <polygon className="chart-area" points={`0,${CHART_HEIGHT} ${points} ${CHART_WIDTH},${CHART_HEIGHT}`} />
      )}
      <polyline className="chart-line" points={points} />
    </svg>
  );
}

export function PulsePanel({ telemetry, cpuHistory }: { telemetry: DrawerTelemetry | null; cpuHistory: number[] }) {
  const alerts = buildAlerts(telemetry);
  const today = telemetry?.today;
  const answered = today ? today.ok + today.failed : 0;
  const success = today && answered > 0 ? today.ok / answered : null;
  const battery = telemetry?.battery_percent;
  const lowDisk = alerts.some((alert) => alert.key === "disk");
  return (
    <Panel
      title="System pulse"
      tag={telemetry ? alerts[0]?.short ?? "OK" : undefined}
      tagTone={alerts[0]?.severity ?? "ok"}
    >
      <div className="full-big-row">
        <span className="full-big">{formatPct(telemetry?.cpu_percent)}</span>
        <span className="tone-dim">CPU</span>
        <Chart values={cpuHistory} top={100} label="CPU over the last two minutes" />
      </div>
      <Row label="Memory" value={formatPct(telemetry?.ram_percent)} />
      <CellBar share={shareOf(telemetry?.ram_percent, 100)} />
      <Row label="Graphics memory" value={formatPct(telemetry?.vram_percent)} />
      <CellBar share={shareOf(telemetry?.vram_percent, 100)} />
      <Row label="Success rate" note="today" value={percentText(success)} />
      <CellBar share={success} />
      <div className="full-row">
        <span className={`r-txt ${lowDisk ? "tone-warning" : ""}`}>
          {telemetry ? `${telemetry.disk_free_gb.toFixed(1)} GB disk free` : "--"}
        </span>
        {typeof battery === "number" && (
          <span className={alerts.some((alert) => alert.key === "battery") ? "tone-warning" : "tone-dim"}>
            Battery {formatPct(battery)}
            {telemetry?.power_plugged ? ", charging" : ""}
          </span>
        )}
      </div>
    </Panel>
  );
}

export function SpendPanel({ telemetry }: { telemetry: DrawerTelemetry | null }) {
  const today = telemetry?.today;
  const average = today?.average_cost_inr;
  const change = today && average ? Math.round((today.cost_inr / average - 1) * 100) : null;
  const byHour = today?.cost_by_hour_inr ?? [];
  const voiceIsFree = telemetry !== null && telemetry.chirp_remaining > 0;
  return (
    <Panel
      title="Spend today"
      tag={telemetry ? (voiceIsFree ? "Voice free" : "Voice paid") : undefined}
      tagTone={voiceIsFree ? "ok" : "warning"}
    >
      <div className="full-big-row">
        <span className="full-big">{rupees(today?.cost_inr)}</span>
        {change !== null && (
          <span
            className={change > 0 ? "tone-warning" : "tone-ok"}
            title="Compared with the days Jarvis was used in the past week"
          >
            {change > 0 ? "+" : ""}
            {change}% vs average
          </span>
        )}
      </div>
      <Chart values={byHour} top={Math.max(0.01, ...byHour)} filled label="Spending so far today, by hour" />
      <div className="full-split">
        <span>
          <span className="tone-dim">AI</span>
          {rupees(today?.ai_cost_inr)}
        </span>
        <span>
          <span className="tone-dim">Web</span>
          {rupees(today?.web_cost_inr)}
        </span>
        <span>
          <span className="tone-dim">This month</span>
          {rupees(telemetry?.monthly_cost_inr)}
        </span>
      </div>
    </Panel>
  );
}

const typical = (times: ReplyTimes | undefined) =>
  times && times.p50_ms !== null ? formatSeconds(times.p50_ms) : "";

export function AbilitiesPanel({ telemetry }: { telemetry: DrawerTelemetry | null }) {
  const can = telemetry?.abilities;
  const onOff = (on: boolean, ready = "Ready"): [string, Tone] => (on ? [ready, "ok"] : ["Off", "dim"]);
  const limited = (used: number | null | undefined, cap: number | undefined): [string, Tone] =>
    typeof used === "number" && cap && used >= cap ? ["Limit reached", "warning"] : ["Ready", "ok"];

  const rows: Array<[name: string, status: [string, Tone], extra: string]> =
    telemetry && can
      ? [
          ["Voice", can.voice ? ["Ready", "ok"] : ["Not running", "warning"], typical(telemetry.reply_times?.local)],
          [
            "AI answers",
            can.ai ? limited(telemetry.vertex_today, telemetry.vertex_daily_cap) : ["Not set up", "warning"],
            typical(telemetry.reply_times?.model),
          ],
          [
            "Web answers",
            can.web && can.ai ? limited(telemetry.web_today, telemetry.web_daily_cap) : ["Off", "dim"],
            typeof telemetry.web_today === "number" ? `${telemetry.web_today} today` : "",
          ],
          ["Screen", onOff(can.screen && can.ai), can.screen && can.ai ? "asks first" : ""],
          ["Clipboard", ["Ready", "ok"], ""],
          ["Spoken alerts", onOff(can.alerts, "On"), ""],
        ]
      : [];
  const ready = rows.filter(([, [, tone]]) => tone === "ok").length;
  return (
    <Panel title="Abilities" tag={rows.length ? `${ready} of ${rows.length} ready` : undefined} className="can-shrink">
      {rows.length === 0 && <div className="tone-dim">Waiting for Jarvis</div>}
      {rows.map(([name, [status, tone], extra]) => (
        <div key={name} className="full-row">
          <span className="r-txt">{name}</span>
          <span className={`full-status tone-${tone}`}>{status}</span>
          <span className="full-extra">{extra}</span>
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
    <Panel title="Activity" tag="Live" className="can-shrink grows">
      {items.length === 0 && <div className="tone-dim">Nothing yet</div>}
      {items.map((item) => {
        const { tone, text } = statusMeta(item.status);
        const cloud = item.route !== "local_fast_path";
        return (
          <div key={item.id} className="full-row">
            <span className="full-time">{item.timestamp ? formatTime(item.timestamp) : ""}</span>
            <span className={`r-txt ${tone === "ok" ? "" : `tone-${tone}`}`} title={commandText(item)}>
              {commandText(item)}
            </span>
            <span className={tone === "ok" && cloud ? "tone-ok" : "tone-dim"}>
              {tone === "ok" ? routeLabel(item.route) : text}
            </span>
          </div>
        );
      })}
    </Panel>
  );
}

function daysAgo(timestamp: string | undefined): string {
  if (!timestamp) return "";
  const midnight = (date: Date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const days = Math.round((midnight(new Date()) - midnight(new Date(timestamp))) / 86_400_000);
  if (Number.isNaN(days)) return "";
  return days <= 0 ? "today" : days === 1 ? "yesterday" : `${days} days ago`;
}

/** The last reply or open question, then the to-dos. */
export function WaitingPanel({ reply, todos, openTodos }: { reply: Reply | null; todos: NoteItem[]; openTodos: number }) {
  const asking = reply?.status === "needs_confirmation";
  const waiting = [
    asking ? "1 question" : "",
    openTodos > 0 ? `${openTodos} to-do${openTodos === 1 ? "" : "s"}` : "",
  ].filter(Boolean);
  const tone = reply ? { ok: "ok", error: "error", unsupported: "warning", needs_confirmation: "warning" }[reply.status] : "";
  return (
    <Panel
      title="Waiting on you"
      tag={waiting.length ? waiting.join(", ") : "Nothing"}
      tagTone={waiting.length ? "warning" : "ok"}
      className="full-waiting"
    >
      {reply && (
        <div className="full-reply full-highlight" role="status">
          <span className={`full-kind tone-${tone}`}>{asking ? "Now" : "Reply"}</span>
          <span className="r-main">
            <span className="full-reply-text">{reply.message}</span>
            {replyDetails(reply) && <span className="full-reply-details">{replyDetails(reply)}</span>}
          </span>
          {reply.status !== "ok" && <span className={`tone-${tone}`}>{replyTitle(reply)}</span>}
        </div>
      )}
      {todos.map((todo) => (
        <div key={todo.id} className="full-row">
          <span className="full-kind tone-ok">To-do</span>
          <span className="r-txt" title={todo.text}>
            {todo.text}
          </span>
          <span className="tone-dim">{daysAgo(todo.created_at)}</span>
        </div>
      ))}
      {!reply && todos.length === 0 && <div className="tone-dim">No questions and no open to-dos</div>}
    </Panel>
  );
}
