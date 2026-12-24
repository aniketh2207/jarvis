import { invoke } from "@tauri-apps/api/core";
import { useEffect, useState } from "react";
import {
  ActivityPanel,
  NotesPanel,
  SpeedPanel,
  SystemPanel,
  TimersPanel,
  UsagePanel,
} from "./components/FullPanels";
import { JarvisCore, OrbState } from "./components/JarvisCore";
import { ReplyBox } from "./components/ReplyBox";
import { useNow } from "./components/TimerPill";
import { RECENT_URL, useJarvisSocket } from "./useJarvisSocket";

const STATE_TEXT: Record<OrbState, string> = {
  idle: "Standing by, sir",
  listening: "Listening",
  thinking: "Working on it",
  speaking: "Speaking",
  error: "Something went wrong",
};

const closeFullScreen = () => {
  invoke("close_full_screen").catch(() => {});
};

/** The largest core that leaves room for the panels beside it and the reply below it. */
const coreSize = () => {
  const height = window.innerHeight;
  const em = Math.min(22, Math.max(12, height * 0.015)); // The font size of .full-screen
  const room = height - 24.5 * em; // Header, state, cloud warning and a five-line reply
  return Math.round(Math.max(160, Math.min(height * 0.52, window.innerWidth * 0.4, room)));
};

export default function FullScreen() {
  const jarvis = useJarvisSocket();
  const { connected, lastReply, privateLabel } = jarvis;
  // Old numbers would look live, so they go blank while the daemon is away
  const telemetry = connected ? jarvis.telemetry : null;
  const now = useNow(true);
  const [size, setSize] = useState(coreSize);

  useEffect(() => {
    const onResize = () => setSize(coreSize());
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") closeFullScreen();
    };
    window.addEventListener("resize", onResize);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("resize", onResize);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, []);

  return (
    <div className="full-screen">
      <header className="full-head">
        <span className="full-name">Jarvis</span>
        <span className={connected ? "tone-ok" : "tone-warning"}>{connected ? "Online" : "Offline"}</span>
        <span className="full-clock">
          {new Date(now * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
        </span>
        <button type="button" className="panel-btn" onClick={closeFullScreen}>
          Close (Esc)
        </button>
      </header>

      <main className="full-body">
        <div className="full-side">
          <SystemPanel telemetry={telemetry} />
          <TimersPanel timers={jarvis.timers} now={now} onDismiss={() => jarvis.send("dismiss_timers")} />
          <NotesPanel notes={jarvis.notes} todos={jarvis.todos} />
        </div>

        <div className="full-center">
          <JarvisCore
            state={jarvis.state}
            connected={connected}
            audioLevel={jarvis.audioLevel}
            gauges={jarvis.gauges}
            logicalSize={size}
            onEngageVoice={() => jarvis.send("trigger_listen")}
          />
          {privateLabel && (
            <div className="private-label" role="alert">
              {privateLabel}
            </div>
          )}
          <div className="full-state" role="status">
            {connected ? STATE_TEXT[jarvis.state] : "Jarvis is offline"}
          </div>
          {lastReply && <ReplyBox reply={lastReply} />}
        </div>

        <div className="full-side">
          <ActivityPanel latest={jarvis.recent} url={RECENT_URL} />
          <UsagePanel telemetry={telemetry} />
          <SpeedPanel telemetry={telemetry} />
        </div>
      </main>
    </div>
  );
}
