import { invoke } from "@tauri-apps/api/core";
import { useEffect, useRef, useState } from "react";
import {
  AbilitiesPanel,
  ActivityPanel,
  LimitsPanel,
  PulsePanel,
  SpendPanel,
  TodayPanel,
  WaitingPanel,
} from "./components/FullPanels";
import type { DrawerTelemetry } from "./components/HudDrawer";
import { JarvisCore, OrbState } from "./components/JarvisCore";
import { PalettePicker } from "./components/PalettePicker";
import { TechBackground } from "./components/TechBackground";
import { useNow } from "./components/TimerPill";
import { usePalette } from "./palette";
import { RECENT_URL, useJarvisSocket } from "./useJarvisSocket";

const STATE_TEXT: Record<OrbState, string> = {
  idle: "Standing by",
  listening: "Listening",
  thinking: "Working on it",
  speaking: "Speaking",
  error: "Something went wrong",
};

const CPU_HISTORY = 48; // About two minutes
const MIN_CORE_PX = 140;

const closeFullScreen = () => {
  invoke("close_full_screen").catch(() => {});
};

function greeting(hour: number): string {
  if (hour >= 5 && hour < 12) return "Good morning";
  return hour >= 12 && hour < 17 ? "Good afternoon" : "Good evening";
}

function uptime(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  return minutes < 60 ? `Up ${minutes} min` : `Up ${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

const count = (amount: number, one: string, many = `${one}s`) => `${amount} ${amount === 1 ? one : many}`;

/** The size of an element, followed as the window changes. */
function useBoxSize() {
  const ref = useRef<HTMLDivElement | null>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  useEffect(() => {
    if (!ref.current) return;
    const observer = new ResizeObserver(([entry]) => {
      setSize({ width: entry.contentRect.width, height: entry.contentRect.height });
    });
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, []);
  return { ref, size };
}

function useCpuHistory(telemetry: DrawerTelemetry | null): number[] {
  const [history, setHistory] = useState<number[]>([]);
  useEffect(() => {
    if (telemetry) setHistory((values) => [...values, telemetry.cpu_percent].slice(-CPU_HISTORY));
    else setHistory([]);
  }, [telemetry]);
  return history;
}

export default function FullScreen() {
  const jarvis = useJarvisSocket();
  const { connected, privateLabel, timers, openTodos } = jarvis;
  // Old numbers would look live, so they go blank while the daemon is away
  const telemetry = connected ? jarvis.telemetry : null;
  const palette = usePalette();
  const now = useNow(true);
  const date = new Date(now * 1000);
  const cpuHistory = useCpuHistory(telemetry);
  const { ref: coreBoxRef, size: coreBox } = useBoxSize();
  const coreSize = Math.max(MIN_CORE_PX, Math.floor(Math.min(coreBox.width, coreBox.height)));

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeFullScreen();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const running = timers.filter((timer) => timer.state === "running").length;
  const summary = [
    telemetry?.today ? count(telemetry.today.commands, "command") + " today" : "",
    count(running, "timer") + " running",
  ].filter(Boolean);

  return (
    <div className="full-screen">
      <TechBackground palette={palette.name} centerRef={coreBoxRef} />

      <header className="full-head">
        <span className="full-name">Jarvis</span>
        <span className={connected ? "tone-ok" : "tone-warning"}>{connected ? "Online" : "Offline"}</span>
        {telemetry?.uptime_s !== undefined && <span className="tone-dim">{uptime(telemetry.uptime_s)}</span>}
        <PalettePicker selected={palette.name} onChoose={palette.choose} />
        <span className="full-clock">
          <span>{date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span>
          <span className="full-date">
            {date.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short", year: "numeric" })}
          </span>
        </span>
        <button type="button" className="panel-btn" onClick={closeFullScreen}>
          Close (Esc)
        </button>
      </header>

      <main className="full-body">
        <div className="full-side">
          <LimitsPanel telemetry={telemetry} />
          <TodayPanel
            timers={timers}
            notes={jarvis.notes}
            now={now}
            onDismiss={() => jarvis.send("dismiss_timers")}
          />
          <PulsePanel telemetry={telemetry} cpuHistory={cpuHistory} />
        </div>

        <div className="full-center">
          <h1 className="full-greeting">
            {greeting(date.getHours())}, <span className="tone-ok">sir.</span>
          </h1>
          <div className="full-summary">
            {connected ? (
              <>
                {summary.join(", ")}
                {openTodos > 0 && <span className="tone-warning">, {count(openTodos, "to-do")} open</span>}.
              </>
            ) : (
              "Start Jarvis to see live data."
            )}
          </div>
          <div ref={coreBoxRef} className="full-core">
            <JarvisCore
              state={jarvis.state}
              connected={connected}
              audioLevelRef={jarvis.audioLevelRef}
              gauges={jarvis.gauges}
              palette={palette.name}
              onDarkPage
              logicalSize={coreSize}
              onEngageVoice={() => jarvis.send("trigger_listen")}
            />
          </div>
          <div className="full-state">
            <span className={jarvis.state === "error" ? "tone-error" : "tone-ok"} role="status">
              {connected ? STATE_TEXT[jarvis.state] : "Jarvis is offline"}
            </span>
            {privateLabel && (
              <span className="private-label" role="alert">
                {privateLabel}
              </span>
            )}
          </div>
          <WaitingPanel reply={jarvis.lastReply} todos={jarvis.todos} openTodos={openTodos} />
        </div>

        <div className="full-side">
          <SpendPanel telemetry={telemetry} />
          <AbilitiesPanel telemetry={telemetry} />
          <ActivityPanel latest={jarvis.recent} url={RECENT_URL} />
        </div>
      </main>
    </div>
  );
}
