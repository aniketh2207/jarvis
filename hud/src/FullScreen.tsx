import { invoke } from "@tauri-apps/api/core";
import { useEffect, useState } from "react";
import { JarvisCore, OrbState } from "./components/JarvisCore";
import { ReplyBox } from "./components/ReplyBox";
import { useNow } from "./components/TimerPill";
import { useJarvisSocket } from "./useJarvisSocket";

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
const coreSize = () =>
  Math.round(Math.max(180, Math.min(window.innerHeight * 0.52, window.innerWidth * 0.4)));

export default function FullScreen() {
  const jarvis = useJarvisSocket();
  const { connected, lastReply, privateLabel } = jarvis;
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
      </main>
    </div>
  );
}
