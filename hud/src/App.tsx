import { invoke } from "@tauri-apps/api/core";
import { useCallback, useEffect, useRef, useState } from "react";
import { OrbState, UltronJarvisSphere } from "./components/UltronJarvisSphere";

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

interface RecentEvent {
  type: "recent";
  items: RecentInteraction[];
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

const BASE_SPHERE_SIZE = 240;
const MIN_HUD_SCALE = 0.5;
const MAX_HUD_SCALE = 1.8;
const SCALE_PRESETS = [0.7, 1.0, 1.3, 1.6];

const clampHudScale = (s: number) =>
  Math.round(Math.min(MAX_HUD_SCALE, Math.max(MIN_HUD_SCALE, s)) * 100) / 100;

const STATE_LABELS: Record<OrbState, string> = {
  idle: "STANDBY",
  listening: "LISTENING",
  thinking: "ANALYZING",
  speaking: "SPEAKING",
  error: "BREACH // ERR",
};

const TOAST_BADGES: Record<ToastEvent["status"], string> = {
  ok: "EXEC",
  error: "FAULT",
  unsupported: "RESTRICTED",
  needs_confirmation: "CONFIRM",
};

export default function App() {
  const [orbState, setOrbState] = useState<OrbState>("idle");
  const [connected, setConnected] = useState(false);
  const [audioLevel, setAudioLevel] = useState(0);
  const [expanded, setExpanded] = useState(false);
  const [toast, setToast] = useState<ToastEvent | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryEvent | null>(null);
  const [recent, setRecent] = useState<RecentInteraction[]>([]);
  const [hudScale, setHudScale] = useState<number>(1.0);

  const hudScaleRef = useRef<number>(1.0);
  hudScaleRef.current = hudScale;

  const wsRef = useRef<WebSocket | null>(null);
  const toastTimerRef = useRef<number | null>(null);
  const sphereZoneRef = useRef<HTMLDivElement | null>(null);
  const metaBarRef = useRef<HTMLDivElement | null>(null);
  const drawerRef = useRef<HTMLDivElement | null>(null);

  const syncInteractiveRegions = useCallback(() => {
    const regions: HudRegion[] = [];
    if (sphereZoneRef.current) {
      const r = sphereZoneRef.current.getBoundingClientRect();
      regions.push({
        x: r.left,
        y: r.top,
        width: r.width,
        height: r.height,
        circle: true,
      });
    }
    if (metaBarRef.current) {
      const r = metaBarRef.current.getBoundingClientRect();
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
    invoke<number>("get_hud_scale")
      .then((saved) => {
        if (typeof saved === "number" && Number.isFinite(saved)) {
          const clamped = clampHudScale(saved);
          hudScaleRef.current = clamped;
          setHudScale(clamped);
        }
      })
      .catch(() => {});
  }, []);

  const applyHudScale = useCallback((nextScale: number) => {
    const clamped = clampHudScale(nextScale);
    hudScaleRef.current = clamped;
    setHudScale(clamped);
    invoke<number>("set_hud_scale", { scale: clamped })
      .then((resolved) => {
        if (typeof resolved === "number" && Number.isFinite(resolved)) {
          hudScaleRef.current = resolved;
          setHudScale(resolved);
        }
      })
      .catch(() => {});
  }, []);

  const adjustHudScale = useCallback(
    (delta: number) => {
      applyHudScale(hudScaleRef.current + delta);
    },
    [applyHudScale],
  );

  useEffect(() => {
    syncInteractiveRegions();
    const id = window.setTimeout(syncInteractiveRegions, 60);
    window.addEventListener("resize", syncInteractiveRegions);
    return () => {
      window.clearTimeout(id);
      window.removeEventListener("resize", syncInteractiveRegions);
    };
  }, [expanded, toast, telemetry, hudScale, syncInteractiveRegions]);

  useEffect(() => {
    let closedByCleanup = false;
    let reconnectTimer: number | null = null;

    const connect = () => {
      if (closedByCleanup) return;
      const ws = new WebSocket(WS_URL);
      wsRef.current = ws;

      ws.onopen = () => {
        setConnected(true);
      };

      ws.onmessage = (event) => {
        try {
          const payload = JSON.parse(event.data) as
            | StateEvent
            | AudioLevelEvent
            | TelemetryEvent
            | ToastEvent
            | RecentEvent;

          if (payload.type === "state") {
            setOrbState(payload.state);
            if (payload.state === "idle" || payload.state === "thinking") {
              setAudioLevel(0);
            }
          } else if (payload.type === "audio_level") {
            setAudioLevel(payload.level);
          } else if (payload.type === "telemetry") {
            setTelemetry(payload);
          } else if (payload.type === "recent" && Array.isArray(payload.items)) {
            setRecent(payload.items);
          } else if (payload.type === "toast") {
            setToast(payload);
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
  }, []);

  const handleEngageVoice = () => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "trigger_listen" }));
    }
  };

  const handleStartDrag = () => {
    invoke("start_hud_drag").catch(() => {});
  };

  const effectiveState: OrbState = connected ? orbState : "idle";
  const statusLabel = connected ? STATE_LABELS[effectiveState] : "OFFLINE";
  const spherePx = Math.round(BASE_SPHERE_SIZE * hudScale);
  const scalePct = Math.round(hudScale * 100);

  return (
    <div className={`ultron-hud state-${effectiveState}`}>
      {/* Left floating glass channel: expandable diagnostics & ephemeral speech callout */}
      <div className="holo-left">
        {expanded && (
          <div ref={drawerRef} className="ultron-drawer">
            <div className="drawer-head">
              <span className="drawer-title">J.A.R.V.I.S. // NEURAL TELEMETRY</span>
              <span className="drawer-sub">
                VTX {telemetry?.vertex_today ?? 0}/{telemetry?.vertex_daily_cap ?? 100} · ₹
                {(telemetry?.monthly_cost_inr ?? 0).toFixed(3)}
              </span>
            </div>

            <div className="metric-bars">
              <div className="m-row">
                <span className="m-lbl">CPU</span>
                <div className="m-track">
                  <div
                    className="m-fill"
                    style={{ width: `${Math.min(100, telemetry?.cpu_percent ?? 0)}%` }}
                  />
                </div>
                <span className="m-val">{(telemetry?.cpu_percent ?? 0).toFixed(0)}%</span>
              </div>

              <div className="m-row">
                <span className="m-lbl">RAM</span>
                <div className="m-track">
                  <div
                    className="m-fill"
                    style={{ width: `${Math.min(100, telemetry?.ram_percent ?? 0)}%` }}
                  />
                </div>
                <span className="m-val">
                  {telemetry ? `${telemetry.ram_used_gb}/${telemetry.ram_total_gb}G` : "--"}
                </span>
              </div>

              <div className="m-row">
                <span className="m-lbl">VRAM</span>
                <div className="m-track">
                  <div
                    className="m-fill"
                    style={{ width: `${Math.min(100, telemetry?.vram_percent ?? 0)}%` }}
                  />
                </div>
                <span className="m-val">
                  {telemetry?.vram_used_gb !== null &&
                  telemetry?.vram_used_gb !== undefined &&
                  telemetry?.vram_total_gb !== null &&
                  telemetry?.vram_total_gb !== undefined
                    ? `${telemetry.vram_used_gb.toFixed(1)}/${telemetry.vram_total_gb.toFixed(0)}G`
                    : "--"}
                </span>
              </div>

              <div className="m-row">
                <span className="m-lbl">DISK</span>
                <div className="m-track">
                  <div
                    className="m-fill"
                    style={{ width: `${Math.min(100, telemetry?.disk_percent ?? 0)}%` }}
                  />
                </div>
                <span className="m-val">
                  {telemetry ? `${telemetry.disk_free_gb}G` : "--"}
                </span>
              </div>

              <div className="m-row">
                <span className="m-lbl">PWR</span>
                <div className="m-track">
                  <div
                    className="m-fill"
                    style={{ width: `${Math.min(100, telemetry?.battery_percent ?? 100)}%` }}
                  />
                </div>
                <span className="m-val">
                  {telemetry?.battery_percent !== null && telemetry?.battery_percent !== undefined
                    ? `${telemetry.battery_percent.toFixed(0)}%`
                    : "AC"}
                </span>
              </div>
            </div>

            <div className="drawer-size-row">
              <span className="m-lbl">HUD</span>
              <div className="drawer-size-presets">
                {SCALE_PRESETS.map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    className={`micro-btn ${Math.abs(hudScale - preset) < 0.03 ? "active" : ""}`}
                    onClick={() => applyHudScale(preset)}
                  >
                    {Math.round(preset * 100)}%
                  </button>
                ))}
              </div>
            </div>

            <div className="drawer-foot">
              <span>
                CHIRP FREE:{" "}
                {telemetry ? telemetry.chirp_remaining.toLocaleString() : "1,000,000"}
              </span>
              <button
                type="button"
                className="micro-btn"
                onClick={() => invoke("reset_hud_position").catch(() => {})}
                title="Reset HUD to default position"
              >
                RESET POS
              </button>
            </div>

            {recent.length > 0 && (
              <div className="drawer-recent">
                {recent.map((item) => (
                  <div key={item.id} className="r-line">
                    <span className={`r-dot dot-${item.status}`} />
                    <span className="r-txt">{item.raw_transcript}</span>
                    <span className="r-rt">
                      {item.route === "local_fast_path" ? "LOCAL" : "VERTEX"}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {toast && (
          <div className={`ultron-callout callout-${toast.status}`} role="status">
            <div className="callout-head">
              <span className={`callout-badge badge-${toast.status}`}>
                {TOAST_BADGES[toast.status]}
              </span>
              <span className="callout-title">{toast.title}</span>
              {typeof toast.latency_ms === "number" && toast.latency_ms > 0 && (
                <span className="callout-meta">
                  {toast.route === "local_fast_path" ? "FAST" : "VTX"} ·{" "}
                  {Math.round(toast.latency_ms)}ms · ₹{(toast.cost_inr ?? 0).toFixed(4)}
                </span>
              )}
            </div>
            {toast.transcript && toast.transcript !== "[wake-only]" && (
              <div className="callout-user">YOU // {toast.transcript}</div>
            )}
            <div className="callout-msg">{toast.message}</div>
          </div>
        )}
      </div>

      {/* Right side: Pure floating 3D Age of Ultron Golden Neural Sphere */}
      <div className="holo-right" style={{ width: `${spherePx}px` }}>
        <div
          ref={sphereZoneRef}
          className="sphere-zone"
          style={{ width: `${spherePx}px`, height: `${spherePx}px` }}
        >
          <UltronJarvisSphere
            state={effectiveState}
            connected={connected}
            audioLevel={audioLevel}
            logicalSize={spherePx}
            onEngageVoice={handleEngageVoice}
            onStartDrag={handleStartDrag}
            onResizeDelta={adjustHudScale}
          />
        </div>

        <div ref={metaBarRef} className="sphere-meta-bar">
          <span className={`status-dot ${connected ? "on" : "off"}`} />
          <span className="status-txt">{statusLabel}</span>
          <div className="size-controls" role="group" aria-label="HUD Size">
            <button
              type="button"
              className="micro-btn size-btn"
              onClick={() => adjustHudScale(-0.1)}
              disabled={hudScale <= MIN_HUD_SCALE}
              title="Decrease HUD size (-10%)"
            >
              −
            </button>
            <button
              type="button"
              className="micro-btn size-readout"
              onClick={() => applyHudScale(1.0)}
              title="Reset HUD size to 100%"
            >
              {scalePct}%
            </button>
            <button
              type="button"
              className="micro-btn size-btn"
              onClick={() => adjustHudScale(0.1)}
              disabled={hudScale >= MAX_HUD_SCALE}
              title="Increase HUD size (+10%)"
            >
              +
            </button>
          </div>
          <button
            type="button"
            className="micro-btn"
            onClick={() => setExpanded((v) => !v)}
            title="Toggle J.A.R.V.I.S. Telemetry"
          >
            {expanded ? "HIDE" : "DIAG"}
          </button>
        </div>
      </div>
    </div>
  );
}
