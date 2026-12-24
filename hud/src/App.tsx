import { invoke } from "@tauri-apps/api/core";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  DrawerActionItem,
  DrawerRecentItem,
  DrawerTelemetry,
  HudDrawer,
  formatLatency,
  routeLabel,
} from "./components/HudDrawer";
import { CoreGauges, JarvisCore, OrbState } from "./components/JarvisCore";
import { TimerItem, TimerPill, useNow } from "./components/TimerPill";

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

const PRIVATE_USE_LABELS: Record<Exclude<PrivateUse, "">, string> = {
  screen: "Screen > cloud",
  clipboard: "Clipboard > cloud",
};

const REPLY_TITLES: Record<ToastEvent["status"], string> = {
  ok: "Reply",
  error: "Something went wrong",
  unsupported: "Can't do that",
  needs_confirmation: "Say yes or no",
};

/** Where the answer came from, how long it took and what it cost, e.g. "Cloud, 1.2 s, ₹0.0040". */
function replyDetails(toast: ToastEvent): string {
  if (!toast.latency_ms) return "";
  const parts = [routeLabel(toast.route ?? ""), formatLatency(toast.latency_ms)];
  if (toast.cost_inr) parts.push(`₹${toast.cost_inr.toFixed(4)}`);
  return parts.join(", ");
}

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
  }, [expanded, settingsOpen, recent, actions, timers, toast, telemetry, hudScale, syncInteractiveRegions]);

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
  // Old numbers would look live, so the gauges go dark while the daemon is away
  const gauges: CoreGauges | null =
    connected && telemetry
      ? {
          cpu: telemetry.cpu_percent,
          ram: telemetry.ram_percent,
          vram: telemetry.vram_percent ?? null,
        }
      : null;
  const spherePx = Math.round(BASE_SPHERE_SIZE * hudScale);

  return (
    <div className="jarvis-hud">
      {/* Left side: the panel and the last reply, shown only when there is something to show */}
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
            onClose={() => setExpanded(false)}
            sizePercent={Math.round(hudScale * 100)}
            onResetSize={() => applyHudScale(1)}
            onCloseHud={() => invoke("close_hud").catch(() => {})}
            onResetPosition={() => invoke("reset_hud_position").catch(() => {})}
          />
        )}

        {toast && (
          <div className={`holo-frame reply-frame reply-${toast.status}`} role="status">
            <div className="holo-panel">
              <div className="panel-title">{REPLY_TITLES[toast.status]}</div>
              <div className="reply-text">{toast.message}</div>
              {replyDetails(toast) && <div className="reply-details">{replyDetails(toast)}</div>}
            </div>
          </div>
        )}
      </div>

      {(expanded || toast) && <div className="core-link" aria-hidden="true" />}

      {/* Right side: the floating core */}
      <div className="holo-right" style={{ width: `${spherePx}px` }}>
        <div
          ref={sphereZoneRef}
          className="core-zone"
          style={{ width: `${spherePx}px`, height: `${spherePx}px` }}
        >
          <JarvisCore
            state={effectiveState}
            connected={connected}
            audioLevel={audioLevel}
            gauges={gauges}
            logicalSize={spherePx}
            onEngageVoice={handleEngageVoice}
            onStartDrag={handleStartDrag}
            onResizeDelta={adjustHudScale}
            onTogglePanel={() => setExpanded((v) => !v)}
          />
        </div>

        <div className="below-core">
          {privateLabel && (
            <div className="private-label" role="alert">
              {privateLabel}
            </div>
          )}
          <TimerPill
            pillRef={timerPillRef}
            timers={timers}
            now={now}
            onDismiss={handleDismissTimers}
          />
        </div>
      </div>
    </div>
  );
}
