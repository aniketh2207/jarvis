import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useCallback, useEffect, useRef, useState } from "react";
import { HudDrawer } from "./components/HudDrawer";
import { JarvisCore } from "./components/JarvisCore";
import { ReplyBox } from "./components/ReplyBox";
import { TimerPill, useNow } from "./components/TimerPill";
import { pauseAnimations } from "./core/ticker";
import { usePalette } from "./palette";
import { useJarvisSocket } from "./useJarvisSocket";

interface HudRegion {
  x: number;
  y: number;
  width: number;
  height: number;
  circle: boolean;
}

const BASE_SPHERE_SIZE = 240;
const MIN_HUD_SCALE = 0.5;
const MAX_HUD_SCALE = 1.8;

const clampHudScale = (s: number) =>
  Math.round(Math.min(MAX_HUD_SCALE, Math.max(MIN_HUD_SCALE, s)) * 100) / 100;

export default function App() {
  const { connected, state, privateLabel, audioLevelRef, toast, showToast, telemetry, gauges, recent, actions, timers, send } =
    useJarvisSocket();
  const palette = usePalette();
  const [expanded, setExpanded] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const now = useNow(timers.length > 0);
  const [hudScale, setHudScale] = useState<number>(1.0);

  const hudScaleRef = useRef<number>(1.0);
  hudScaleRef.current = hudScale;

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

  // lib.rs hides this window while full screen is in front, which the page itself cannot tell
  useEffect(() => {
    const listening = listen<boolean>("hud-hidden", (event) => pauseAnimations(event.payload));
    listening.catch(() => {});
    return () => {
      listening.then((stop) => stop()).catch(() => {});
    };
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

  const openFullScreen = () => {
    setExpanded(false);
    invoke("open_full_screen").catch(() =>
      showToast({ status: "error", title: "Full screen", message: "I couldn't open full screen, sir." }),
    );
  };

  const handleStartDrag = () => {
    invoke("start_hud_drag").catch(() => {});
  };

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
            onFullScreen={openFullScreen}
            palette={palette.name}
            onChoosePalette={palette.choose}
            sizePercent={Math.round(hudScale * 100)}
            onResetSize={() => applyHudScale(1)}
            onCloseHud={() => invoke("close_hud").catch(() => {})}
            onResetPosition={() => invoke("reset_hud_position").catch(() => {})}
          />
        )}

        {toast && <ReplyBox reply={toast} />}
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
            state={state}
            connected={connected}
            audioLevelRef={audioLevelRef}
            gauges={gauges}
            palette={palette.name}
            logicalSize={spherePx}
            onEngageVoice={() => send("trigger_listen")}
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
            onDismiss={() => send("dismiss_timers")}
          />
        </div>
      </div>
    </div>
  );
}
