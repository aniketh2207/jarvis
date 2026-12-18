import { invoke } from "@tauri-apps/api/core";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

type OrbState = "idle" | "listening" | "thinking" | "speaking" | "error";

interface StateEvent {
  type: "state";
  state: OrbState;
  detail?: string;
  timestamp?: string;
}

interface AudioLevelEvent {
  type: "audio_level";
  level: number;
  source?: string;
}

interface TelemetryEvent {
  type: "telemetry";
  cpu_percent: number;
  ram_percent: number;
  ram_used_gb: number;
  ram_total_gb: number;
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
}

interface ToastEvent {
  type: "toast";
  status: "ok" | "error" | "unsupported" | "needs_confirmation";
  title: string;
  message: string;
  transcript?: string;
  route?: string;
  cost_inr?: number;
  latency_ms?: number;
  duration_ms?: number;
  timestamp?: string;
}

interface RecentInteraction {
  id: number;
  raw_transcript: string;
  route: string;
  tool_name: string | null;
  status: string;
  latency_ms: number;
}

interface HudRegion {
  x: number;
  y: number;
  width: number;
  height: number;
  circle: boolean;
}

const WS_URL =
  import.meta.env.VITE_JARVIS_WS_URL ?? "ws://127.0.0.1:8765/ws";
const HTTP_BASE = WS_URL.replace(/^ws(s?):\/\//, "http$1://").replace(/\/ws$/, "");

const STATE_LABELS: Record<OrbState, string> = {
  idle: "STANDBY",
  listening: "LISTENING",
  thinking: "ANALYZING",
  speaking: "TRANSMITTING",
  error: "ALERT",
};

const TOAST_BADGES: Record<ToastEvent["status"], string> = {
  ok: "EXEC // OK",
  error: "FAULT",
  unsupported: "RESTRICTED",
  needs_confirmation: "AUTH REQ",
};

const COMPASS_TICKS = Array.from({ length: 72 }, (_, idx) => {
  const angle = (idx * 5 * Math.PI) / 180;
  const isMajor = idx % 6 === 0;
  const r1 = isMajor ? 94 : 97;
  const r2 = 102;
  return {
    x1: 110 + r1 * Math.cos(angle),
    y1: 110 + r1 * Math.sin(angle),
    x2: 110 + r2 * Math.cos(angle),
    y2: 110 + r2 * Math.sin(angle),
    isMajor,
  };
});

const WAVE_ANGLES = Array.from({ length: 40 }, (_, idx) => (idx * 9 * Math.PI) / 180);

function HoloCore({
  state,
  connected,
  audioLevel,
  phaseTick,
  onClick,
  onMouseDownDrag,
}: {
  state: OrbState;
  connected: boolean;
  audioLevel: number;
  phaseTick: number;
  onClick: () => void;
  onMouseDownDrag: () => void;
}) {
  const label = connected ? STATE_LABELS[state] : "OFFLINE";

  const bars = useMemo(() => {
    return WAVE_ANGLES.map((angle, idx) => {
      const harmonic =
        0.55 +
        0.45 * Math.sin(phaseTick * 0.16 + idx * 0.7) * Math.cos(phaseTick * 0.09 - idx * 0.35);
      const baseLen =
        state === "listening" || state === "speaking"
          ? 5 + Math.max(0.08, audioLevel) * 20 * harmonic
          : state === "thinking"
            ? 6 + 9 * (0.5 + 0.5 * Math.sin(phaseTick * 0.25 - idx * 0.45))
            : 3 + 2.5 * Math.sin(phaseTick * 0.05 + idx * 0.5);

      const r1 = 56;
      const r2 = r1 + baseLen;
      return {
        x1: 110 + r1 * Math.cos(angle),
        y1: 110 + r1 * Math.sin(angle),
        x2: 110 + r2 * Math.cos(angle),
        y2: 110 + r2 * Math.sin(angle),
        bright: state === "listening" || state === "speaking" ? audioLevel > 0.12 : false,
      };
    });
  }, [audioLevel, phaseTick, state]);

  return (
    <div className="core-shell">
      <button
        type="button"
        className={`holo-core-btn state-${state} ${connected ? "online" : "offline"}`}
        onClick={onClick}
        title={
          connected
            ? `J.A.R.V.I.S. [${label}] — Click core to engage voice input`
            : "J.A.R.V.I.S. daemon offline"
        }
        aria-label={`Jarvis HUD status ${label}`}
      >
        <svg viewBox="0 0 220 220" className="holo-svg">
          <defs>
            <radialGradient id="coreGlow" cx="50%" cy="50%" r="50%">
              <stop offset="0%" stopColor="var(--core-bright)" stopOpacity="0.95" />
              <stop offset="48%" stopColor="var(--core-accent)" stopOpacity="0.55" />
              <stop offset="100%" stopColor="var(--core-accent)" stopOpacity="0" />
            </radialGradient>
          </defs>

          {/* Outer calibrated compass ticks */}
          <g className="ring-spin-cw-slow">
            <circle cx="110" cy="110" r="103" className="svg-hairline" />
            {COMPASS_TICKS.map((t, i) => (
              <line
                key={i}
                x1={t.x1}
                y1={t.y1}
                x2={t.x2}
                y2={t.y2}
                className={t.isMajor ? "tick-major" : "tick-minor"}
              />
            ))}
          </g>

          {/* Degree callouts */}
          <text x="110" y="18" className="deg-label">000</text>
          <text x="206" y="113" className="deg-label">090</text>
          <text x="110" y="210" className="deg-label">180</text>
          <text x="14" y="113" className="deg-label">270</text>

          {/* Segmented Stark arc brackets */}
          <g className="ring-spin-ccw">
            <circle
              cx="110"
              cy="110"
              r="86"
              className="arc-segment-thick"
              strokeDasharray="62 28 24 40 96 34"
            />
            <circle
              cx="110"
              cy="110"
              r="80"
              className="arc-segment-thin"
              strokeDasharray="36 18 12 22"
            />
          </g>

          {/* Live audio-reactive radial equalizer */}
          <g>
            {bars.map((b, i) => (
              <line
                key={i}
                x1={b.x1}
                y1={b.y1}
                x2={b.x2}
                y2={b.y2}
                className={b.bright ? "wave-bar active" : "wave-bar"}
              />
            ))}
          </g>

          {/* Inner targeting reticle */}
          <g className="ring-spin-cw-med">
            <circle
              cx="110"
              cy="110"
              r="49"
              className="arc-segment-inner"
              strokeDasharray="24 14 48 16"
            />
            <polygon
              points="110,66 148,88 148,132 110,154 72,132 72,88"
              className="hex-reticle"
            />
          </g>

          {/* Luminous plasma core */}
          <circle
            cx="110"
            cy="110"
            r={34 + audioLevel * 8}
            fill="url(#coreGlow)"
            className="core-halo"
          />
          <circle cx="110" cy="110" r="30" className="core-disc" />

          {/* Center label */}
          <text x="110" y="107" className="core-title">J.A.R.V.I.S</text>
          <text x="110" y="121" className="core-state-text">{label}</text>
        </svg>
      </button>

      <button
        type="button"
        className="drag-pill"
        onMouseDown={onMouseDownDrag}
        title="Drag to reposition J.A.R.V.I.S. HUD"
      >
        ::: MOVE
      </button>
    </div>
  );
}

export default function App() {
  const [orbState, setOrbState] = useState<OrbState>("idle");
  const [connected, setConnected] = useState(false);
  const [audioLevel, setAudioLevel] = useState(0);
  const [phaseTick, setPhaseTick] = useState(0);
  const [expanded, setExpanded] = useState(false);
  const [toast, setToast] = useState<ToastEvent | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryEvent | null>(null);
  const [recent, setRecent] = useState<RecentInteraction[]>([]);

  const wsRef = useRef<WebSocket | null>(null);
  const toastTimerRef = useRef<number | null>(null);
  const coreWrapRef = useRef<HTMLDivElement | null>(null);
  const wingRef = useRef<HTMLDivElement | null>(null);
  const drawerRef = useRef<HTMLDivElement | null>(null);

  const fetchRecent = useCallback(async () => {
    try {
      const resp = await fetch(`${HTTP_BASE}/recent?limit=3`);
      if (resp.ok) {
        const rows = (await resp.json()) as RecentInteraction[];
        setRecent(rows);
      }
    } catch {
      // Daemon offline
    }
  }, []);

  // Animation tick for radial waveform shimmer
  useEffect(() => {
    let raf = 0;
    const loop = () => {
      setPhaseTick((t) => (t + 1) % 10000);
      raf = window.requestAnimationFrame(loop);
    };
    raf = window.requestAnimationFrame(loop);
    return () => window.cancelAnimationFrame(raf);
  }, []);

  // Sync exact clickable HUD regions with Rust for WS_EX_TRANSPARENT click-through
  const syncInteractiveRegions = useCallback(() => {
    const regions: HudRegion[] = [];
    if (coreWrapRef.current) {
      const r = coreWrapRef.current.getBoundingClientRect();
      regions.push({
        x: r.left,
        y: r.top,
        width: r.width,
        height: r.height,
        circle: false,
      });
    }
    if (wingRef.current) {
      const r = wingRef.current.getBoundingClientRect();
      regions.push({
        x: r.left,
        y: r.top,
        width: r.width,
        height: r.height,
        circle: false,
      });
    }
    if (expanded && drawerRef.current) {
      const r = drawerRef.current.getBoundingClientRect();
      regions.push({
        x: r.left,
        y: r.top,
        width: r.width,
        height: r.height,
        circle: false,
      });
    }
    if (regions.length > 0) {
      invoke("set_hud_regions", { regions }).catch(() => {});
    }
  }, [expanded]);

  useEffect(() => {
    syncInteractiveRegions();
    const id = window.setTimeout(syncInteractiveRegions, 60);
    return () => window.clearTimeout(id);
  }, [expanded, toast, telemetry, syncInteractiveRegions]);

  useEffect(() => {
    let closedByCleanup = false;
    let reconnectTimer: number | null = null;

    const connect = () => {
      if (closedByCleanup) return;
      const ws = new WebSocket(WS_URL);
      wsRef.current = ws;

      ws.onopen = () => {
        setConnected(true);
        fetchRecent();
      };

      ws.onmessage = (event) => {
        try {
          const payload = JSON.parse(event.data) as
            | StateEvent
            | AudioLevelEvent
            | TelemetryEvent
            | ToastEvent;

          if (payload.type === "state") {
            setOrbState(payload.state);
            if (payload.state === "idle" || payload.state === "thinking") {
              setAudioLevel(0);
            }
          } else if (payload.type === "audio_level") {
            setAudioLevel(payload.level);
          } else if (payload.type === "telemetry") {
            setTelemetry(payload);
          } else if (payload.type === "toast") {
            setToast(payload);
            fetchRecent();
            if (toastTimerRef.current !== null) {
              window.clearTimeout(toastTimerRef.current);
            }
            const duration = payload.duration_ms ?? 4500;
            toastTimerRef.current = window.setTimeout(() => {
              setToast(null);
            }, duration);
          }
        } catch {
          // Ignore malformed payload
        }
      };

      ws.onclose = () => {
        setConnected(false);
        setAudioLevel(0);
        wsRef.current = null;
        if (!closedByCleanup) {
          reconnectTimer = window.setTimeout(connect, 2000);
        }
      };

      ws.onerror = () => {
        ws.close();
      };
    };

    connect();
    return () => {
      closedByCleanup = true;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      if (toastTimerRef.current !== null) window.clearTimeout(toastTimerRef.current);
      wsRef.current?.close();
    };
  }, [fetchRecent]);

  const handleCoreClick = () => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "trigger_listen" }));
    }
  };

  const handleStartDrag = () => {
    invoke("start_hud_drag").catch(() => {});
  };

  const effectiveState: OrbState = connected ? orbState : "idle";

  return (
    <div className={`stark-hud state-${effectiveState}`}>
      {/* Left wing: expandable diagnostics, active toast, and live telemetry strip */}
      <div className="left-column">
        {expanded && (
          <div ref={drawerRef} className="diag-panel">
            <div className="panel-header">
              <span className="panel-tag">MARK VII // SYSTEM TELEMETRY</span>
              <span className="panel-sub">
                VERTEX {telemetry?.vertex_today ?? 0}/{telemetry?.vertex_daily_cap ?? 100}
              </span>
            </div>

            <div className="gauge-grid">
              <div className="gauge-row">
                <span className="g-label">CPU</span>
                <div className="g-bar">
                  <div
                    className="g-fill"
                    style={{ width: `${Math.min(100, telemetry?.cpu_percent ?? 0)}%` }}
                  />
                </div>
                <span className="g-val">{(telemetry?.cpu_percent ?? 0).toFixed(0)}%</span>
              </div>

              <div className="gauge-row">
                <span className="g-label">RAM</span>
                <div className="g-bar">
                  <div
                    className="g-fill"
                    style={{ width: `${Math.min(100, telemetry?.ram_percent ?? 0)}%` }}
                  />
                </div>
                <span className="g-val">
                  {telemetry ? `${telemetry.ram_used_gb}/${telemetry.ram_total_gb}G` : "--"}
                </span>
              </div>

              <div className="gauge-row">
                <span className="g-label">DISK</span>
                <div className="g-bar">
                  <div
                    className="g-fill"
                    style={{ width: `${Math.min(100, telemetry?.disk_percent ?? 0)}%` }}
                  />
                </div>
                <span className="g-val">
                  {telemetry ? `${telemetry.disk_free_gb}G FREE` : "--"}
                </span>
              </div>

              <div className="gauge-row">
                <span className="g-label">PWR</span>
                <div className="g-bar">
                  <div
                    className="g-fill"
                    style={{ width: `${Math.min(100, telemetry?.battery_percent ?? 100)}%` }}
                  />
                </div>
                <span className="g-val">
                  {telemetry?.battery_percent !== null && telemetry?.battery_percent !== undefined
                    ? `${telemetry.battery_percent.toFixed(0)}%${telemetry.power_plugged ? " AC" : ""}`
                    : "AC"}
                </span>
              </div>
            </div>

            <div className="cost-strip">
              <span>
                CHIRP FREE:{" "}
                {telemetry
                  ? `${telemetry.chirp_remaining.toLocaleString()}`
                  : "1,000,000"}
              </span>
              <span>MONTH: ₹{(telemetry?.monthly_cost_inr ?? 0).toFixed(3)}</span>
            </div>

            {recent.length > 0 && (
              <div className="recent-list">
                {recent.map((item) => (
                  <div key={item.id} className="recent-item">
                    <span className={`recent-dot dot-${item.status}`} />
                    <span className="recent-cmd">{item.raw_transcript}</span>
                    <span className="recent-route">
                      {item.route === "local_fast_path" ? "LOCAL" : "VERTEX"}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {toast && (
          <div className={`holo-toast toast-${toast.status}`} role="status">
            <div className="toast-top">
              <span className={`toast-badge badge-${toast.status}`}>
                {TOAST_BADGES[toast.status]}
              </span>
              <span className="toast-title">{toast.title}</span>
              {typeof toast.latency_ms === "number" && toast.latency_ms > 0 && (
                <span className="toast-meta">
                  {toast.route === "local_fast_path" ? "FAST" : "VTX"} ·{" "}
                  {Math.round(toast.latency_ms)}ms · ₹{(toast.cost_inr ?? 0).toFixed(4)}
                </span>
              )}
            </div>
            {toast.transcript && toast.transcript !== "[wake-only]" && (
              <div className="toast-transcript">YOU // {toast.transcript}</div>
            )}
            <div className="toast-message">{toast.message}</div>
          </div>
        )}

        <div ref={wingRef} className="telemetry-wing">
          <div className="wing-stats">
            <span className={`link-dot ${connected ? "online" : "offline"}`} />
            <span className="stat-chip">
              CPU <b>{(telemetry?.cpu_percent ?? 0).toFixed(0)}%</b>
            </span>
            <span className="stat-chip">
              RAM <b>{(telemetry?.ram_percent ?? 0).toFixed(0)}%</b>
            </span>
            <span className="stat-chip">
              BAT{" "}
              <b>
                {telemetry?.battery_percent !== null && telemetry?.battery_percent !== undefined
                  ? `${telemetry.battery_percent.toFixed(0)}%`
                  : "AC"}
              </b>
            </span>
            <span className="stat-chip">
              ₹<b>{(telemetry?.monthly_cost_inr ?? 0).toFixed(2)}</b>
            </span>
          </div>
          <button
            type="button"
            className="diag-toggle"
            onClick={() => setExpanded((v) => !v)}
            title="Toggle J.A.R.V.I.S. Diagnostics Panel"
          >
            {expanded ? "DIAG -" : "DIAG +"}
          </button>
        </div>
      </div>

      {/* Right side: Multi-ring holographic J.A.R.V.I.S. core */}
      <div ref={coreWrapRef} className="right-column">
        <HoloCore
          state={effectiveState}
          connected={connected}
          audioLevel={audioLevel}
          phaseTick={phaseTick}
          onClick={handleCoreClick}
          onMouseDownDrag={handleStartDrag}
        />
      </div>
    </div>
  );
}
