import { invoke } from "@tauri-apps/api/core";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  DrawerActionItem,
  DrawerRecentItem,
  DrawerTelemetry,
  HudDrawer,
} from "./components/HudDrawer";
import { TimerItem, TimerPill, useNow } from "./components/TimerPill";
import { OrbState, UltronJarvisSphere } from "./components/UltronJarvisSphere";

interface StateEvent {
  type: "state";
  state: OrbState;
  detail?: string;
  timestamp?: string;
  private_use?: PrivateUse;
}

/** What Jarvis is taking from this PC right now, or "" for nothing. */
type PrivateUse = "" | "screen" | "clipboard";

interface PrivateUseEvent {
  type: "private_use";
  what: PrivateUse;
}

interface AudioLevelEvent {
  type: "audio_level";
  level: number;
  source?: string;
}

interface TelemetryEvent extends DrawerTelemetry {
  type: "telemetry";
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

interface RecentEvent {
  type: "recent";
  items: DrawerRecentItem[];
  actions?: DrawerActionItem[];
  timers?: TimerItem[];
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

const clampHudScale = (s: number) =>
  Math.round(Math.min(MAX_HUD_SCALE, Math.max(MIN_HUD_SCALE, s)) * 100) / 100;

const STATE_LABELS: Record<OrbState, string> = {
  idle: "STANDBY",
  listening: "LISTENING",
  thinking: "ANALYZING",
  speaking: "SPEAKING",
  error: "BREACH // ERR",
};

const PRIVATE_USE_LABELS: Record<Exclude<PrivateUse, "">, string> = {
  screen: "SCREEN > CLOUD",
  clipboard: "CLIPBOARD > CLOUD",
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
  const [privateUse, setPrivateUse] = useState<PrivateUse>("");
  const [audioLevel, setAudioLevel] = useState(0);
  const [expanded, setExpanded] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [toast, setToast] = useState<ToastEvent | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryEvent | null>(null);
  const [recent, setRecent] = useState<DrawerRecentItem[]>([]);
  const [actions, setActions] = useState<DrawerActionItem[]>([]);
  const [timers, setTimers] = useState<TimerItem[]>([]);
  const now = useNow(timers.length > 0);
  const [hudScale, setHudScale] = useState<number>(1.0);

  const hudScaleRef = useRef<number>(1.0);
  hudScaleRef.current = hudScale;

  const wsRef = useRef<WebSocket | null>(null);
  const toastTimerRef = useRef<number | null>(null);
  const sphereZoneRef = useRef<HTMLDivElement | null>(null);
  const metaBarRef = useRef<HTMLDivElement | null>(null);
  const drawerRef = useRef<HTMLDivElement | null>(null);
  const timerPillRef = useRef<HTMLButtonElement | null>(null);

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
    if (timerPillRef.current) {
      const r = timerPillRef.current.getBoundingClientRect();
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
  }, [expanded, recent, actions, timers, settingsOpen]);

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
  }, [expanded, settingsOpen, recent, actions, timers, toast, telemetry, privateUse, hudScale, syncInteractiveRegions]);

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
            | PrivateUseEvent
            | TelemetryEvent
            | ToastEvent
            | RecentEvent;

          if (payload.type === "state") {
            setOrbState(payload.state);
            if (payload.private_use !== undefined) setPrivateUse(payload.private_use);
            if (payload.state === "idle" || payload.state === "thinking") {
              setAudioLevel(0);
            }
          } else if (payload.type === "private_use") {
            setPrivateUse(payload.what);
          } else if (payload.type === "audio_level") {
            setAudioLevel(payload.level);
          } else if (payload.type === "telemetry") {
            setTelemetry(payload);
          } else if (payload.type === "recent" && Array.isArray(payload.items)) {
            setRecent(payload.items);
            setActions(payload.actions ?? []);
            setTimers(payload.timers ?? []);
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

  const handleDismissTimers = () => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "dismiss_timers" }));
    }
  };

  const handleStartDrag = () => {
    invoke("start_hud_drag").catch(() => {});
  };

  const effectiveState: OrbState = connected ? orbState : "idle";
  const privateLabel = connected && privateUse ? PRIVATE_USE_LABELS[privateUse] : null;
  const statusLabel = privateLabel ?? (connected ? STATE_LABELS[effectiveState] : "OFFLINE");
  const spherePx = Math.round(BASE_SPHERE_SIZE * hudScale);
  const scalePct = Math.round(hudScale * 100);

  return (
    <div className={`ultron-hud state-${effectiveState}`}>
      {/* Left floating glass channel: expandable diagnostics & ephemeral speech callout */}
      <div className="holo-left">
        {expanded && (
          <HudDrawer
            drawerRef={drawerRef}
            telemetry={telemetry}
            recent={recent}
            actions={actions}
            timers={timers}
            now={now}
            settingsOpen={settingsOpen}
            onToggleSettings={() => setSettingsOpen((v) => !v)}
            onResetPosition={() => invoke("reset_hud_position").catch(() => {})}
          />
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

        <div ref={metaBarRef} className={`sphere-meta-bar ${privateLabel ? "private-use" : ""}`}>
          <span className={`status-dot ${connected ? "on" : "off"}`} />
          <span className="status-txt" role="status">{statusLabel}</span>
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

        <TimerPill
          pillRef={timerPillRef}
          timers={timers}
          now={now}
          onDismiss={handleDismissTimers}
        />
      </div>
    </div>
  );
}
