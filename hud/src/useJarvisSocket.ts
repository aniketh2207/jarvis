import { useCallback, useEffect, useRef, useState } from "react";
import { NoteItem } from "./components/FullPanels";
import {
  DrawerActionItem,
  DrawerRecentItem,
  DrawerTelemetry,
} from "./components/HudDrawer";
import { OrbState } from "./components/JarvisCore";
import { TimerItem } from "./components/TimerPill";

/** What Jarvis is taking from this PC right now, or "" for nothing. */
type PrivateUse = "" | "screen" | "watch" | "clipboard";

export interface Reply {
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

type JarvisEvent =
  | { type: "state"; state: OrbState; private_use?: PrivateUse }
  | { type: "private_use"; what: PrivateUse }
  | { type: "audio_level"; level: number }
  | ({ type: "telemetry" } & DrawerTelemetry)
  | ({ type: "toast" } & Reply)
  | {
      type: "recent";
      items: DrawerRecentItem[];
      actions?: DrawerActionItem[];
      timers?: TimerItem[];
      notes?: NoteItem[];
      todos?: NoteItem[];
      open_todos?: number;
    };

const WS_URL = import.meta.env.VITE_JARVIS_WS_URL ?? "ws://127.0.0.1:8765/ws";
/** The same daemon over HTTP, for the longer list of recent commands. */
export const RECENT_URL = WS_URL.replace(/^ws/, "http").replace(/\/ws$/, "/recent");

const PRIVATE_USE_LABELS: Record<Exclude<PrivateUse, "">, string> = {
  screen: "Screen > cloud",
  watch: "Watching > cloud",
  clipboard: "Clipboard > cloud",
};

/** The live connection to the Jarvis daemon, reconnecting by itself when it drops. */
export function useJarvisSocket() {
  const [orbState, setOrbState] = useState<OrbState>("idle");
  const [connected, setConnected] = useState(false);
  const [privateUse, setPrivateUse] = useState<PrivateUse>("");
  const audioLevelRef = useRef(0);
  const [toast, setToast] = useState<Reply | null>(null);
  const [lastReply, setLastReply] = useState<Reply | null>(null);
  const [telemetry, setTelemetry] = useState<DrawerTelemetry | null>(null);
  const [recent, setRecent] = useState<DrawerRecentItem[]>([]);
  const [actions, setActions] = useState<DrawerActionItem[]>([]);
  const [timers, setTimers] = useState<TimerItem[]>([]);
  const [notes, setNotes] = useState<NoteItem[]>([]);
  const [todos, setTodos] = useState<NoteItem[]>([]);
  const [openTodos, setOpenTodos] = useState(0);

  const wsRef = useRef<WebSocket | null>(null);
  const toastTimerRef = useRef<number | null>(null);

  const showToast = useCallback((reply: Reply) => {
    setToast(reply);
    if (toastTimerRef.current !== null) window.clearTimeout(toastTimerRef.current);
    toastTimerRef.current = window.setTimeout(() => setToast(null), reply.duration_ms ?? 4500);
  }, []);

  useEffect(() => {
    let closedByCleanup = false;
    let reconnectTimer: number | null = null;

    const connect = () => {
      if (closedByCleanup) return;
      const ws = new WebSocket(WS_URL);
      wsRef.current = ws;

      ws.onopen = () => setConnected(true);

      ws.onmessage = (event) => {
        try {
          const payload = JSON.parse(event.data) as JarvisEvent;
          if (payload.type === "state") {
            setOrbState(payload.state);
            if (payload.private_use !== undefined) setPrivateUse(payload.private_use);
            if (payload.state === "idle" || payload.state === "thinking") {
              audioLevelRef.current = 0;
            }
          } else if (payload.type === "private_use") {
            setPrivateUse(payload.what);
          } else if (payload.type === "audio_level") {
            audioLevelRef.current = payload.level;
          } else if (payload.type === "telemetry") {
            setTelemetry(payload);
          } else if (payload.type === "recent" && Array.isArray(payload.items)) {
            setRecent(payload.items);
            setActions(payload.actions ?? []);
            setTimers(payload.timers ?? []);
            setNotes(payload.notes ?? []);
            setTodos(payload.todos ?? []);
            setOpenTodos(payload.open_todos ?? payload.todos?.length ?? 0);
          } else if (payload.type === "toast") {
            showToast(payload);
            setLastReply(payload);
          }
        } catch {
          // Ignore malformed payload
        }
      };

      ws.onclose = () => {
        if (wsRef.current !== ws) return; // A newer connection has already taken over
        wsRef.current = null;
        setConnected(false);
        audioLevelRef.current = 0;
        setLastReply(null); // An unanswered question ends with the connection
        if (!closedByCleanup) {
          reconnectTimer = window.setTimeout(connect, 2000);
        }
      };

      ws.onerror = () => ws.close();
    };

    connect();
    return () => {
      closedByCleanup = true;
      if (reconnectTimer !== null) window.clearTimeout(reconnectTimer);
      if (toastTimerRef.current !== null) window.clearTimeout(toastTimerRef.current);
      wsRef.current?.close();
    };
  }, [showToast]);

  const send = useCallback((type: "trigger_listen" | "dismiss_timers") => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type }));
  }, []);

  return {
    connected,
    state: connected ? orbState : ("idle" as OrbState),
    /** Shown in red while something from this PC is being sent to the cloud. */
    privateLabel: connected && privateUse ? PRIVATE_USE_LABELS[privateUse] : null,
    /** Changes about 20 times a second, so it is not state: only the core reads it. */
    audioLevelRef,
    /** The last reply for a few seconds. */
    toast,
    /** The last reply until the next one, so an open question stays up until it is settled. */
    lastReply,
    showToast,
    telemetry,
    // Old numbers would look live, so the gauges go dark while the daemon is away
    gauges:
      connected && telemetry
        ? {
            cpu: telemetry.cpu_percent,
            ram: telemetry.ram_percent,
            vram: telemetry.vram_percent ?? null,
          }
        : null,
    recent,
    actions,
    timers,
    notes,
    /** The newest open to-dos; `openTodos` counts all of them. */
    todos,
    openTodos,
    send,
  };
}
