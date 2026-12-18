import { useEffect, useRef, useState } from "react";

type OrbState = "idle" | "listening" | "thinking" | "speaking" | "error";

interface StateEvent {
  type: "state";
  state: OrbState;
  detail?: string;
  timestamp?: string;
}

interface ToastEvent {
  type: "toast";
  status: "ok" | "error" | "unsupported" | "needs_confirmation";
  title: string;
  message: string;
  route?: string;
  cost_inr?: number;
  latency_ms?: number;
  duration_ms?: number;
  timestamp?: string;
}

const WS_URL =
  import.meta.env.VITE_JARVIS_WS_URL ?? "ws://127.0.0.1:8765/ws";

const STATE_LABELS: Record<OrbState, string> = {
  idle: "IDLE",
  listening: "LISTENING",
  thinking: "THINKING",
  speaking: "SPEAKING",
  error: "ERROR",
};

const TOAST_BADGES: Record<ToastEvent["status"], string> = {
  ok: "OK",
  error: "ERROR",
  unsupported: "UNSUPPORTED",
  needs_confirmation: "CONFIRM",
};

export default function App() {
  const [orbState, setOrbState] = useState<OrbState>("idle");
  const [connected, setConnected] = useState(false);
  const [toast, setToast] = useState<ToastEvent | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const toastTimerRef = useRef<number | null>(null);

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
          const payload = JSON.parse(event.data) as StateEvent | ToastEvent;
          if (payload.type === "state") {
            setOrbState(payload.state);
          } else if (payload.type === "toast") {
            setToast(payload);
            if (toastTimerRef.current !== null) {
              window.clearTimeout(toastTimerRef.current);
            }
            const duration = payload.duration_ms ?? 3000;
            toastTimerRef.current = window.setTimeout(() => {
              setToast(null);
            }, duration);
          }
        } catch {
          // Ignore malformed non-JSON messages
        }
      };

      ws.onclose = () => {
        setConnected(false);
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

  const handleOrbClick = () => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "trigger_listen" }));
    }
  };

  const effectiveState = connected ? orbState : "idle";
  const statusLabel = connected ? STATE_LABELS[effectiveState] : "OFFLINE";

  return (
    <div className="hud-root">
      <div className="toast-slot">
        {toast && (
          <div className={`toast-card toast-${toast.status}`} role="status">
            <div className="toast-header">
              <span className={`toast-badge badge-${toast.status}`}>
                {TOAST_BADGES[toast.status]}
              </span>
              <span className="toast-title">{toast.title}</span>
              {typeof toast.latency_ms === "number" && toast.latency_ms > 0 && (
                <span className="toast-meta">
                  {toast.route === "local_fast_path" ? "Local" : "Vertex"} ·{" "}
                  {Math.round(toast.latency_ms)}ms · ₹
                  {(toast.cost_inr ?? 0).toFixed(4)}
                </span>
              )}
            </div>
            <div className="toast-message">{toast.message}</div>
          </div>
        )}
      </div>

      <div className="orb-slot">
        <button
          type="button"
          className={`jarvis-orb state-${effectiveState} ${
            connected ? "is-online" : "is-offline"
          }`}
          onClick={handleOrbClick}
          title={
            connected
              ? `J.A.R.V.I.S. (${statusLabel}) — Click to speak`
              : "J.A.R.V.I.S. daemon offline — waiting on ws://127.0.0.1:8765/ws"
          }
          aria-label={`Jarvis status: ${statusLabel}`}
        >
          <span className="orb-ring orb-ring-outer" />
          <span className="orb-ring orb-ring-inner" />
          <span className="orb-core" />
        </button>
        <span className={`orb-label label-${effectiveState}`}>{statusLabel}</span>
      </div>
    </div>
  );
}
