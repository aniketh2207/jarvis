import { useEffect, useRef } from "react";
import type { RefObject } from "react";
import { lighten } from "../core/color";
import type { CoreColors } from "../core/coreArt";
import { CoreFrame, createCorePainter } from "../core/corePainter";
import { animate } from "../core/ticker";
import { PaletteName, PALETTES } from "../palette";

export type OrbState = "idle" | "listening" | "thinking" | "speaking" | "error";

/** Percentages for the three gauges; null when the value is not known. */
export interface CoreGauges {
  cpu: number | null;
  ram: number | null;
  vram: number | null;
}

const FULL_SIZE_PX = 240;
const IDLE_FRAME_MS = 55; // ~18 FPS on standby to save CPU and GPU
const ACTIVE_FRAME_MS = 32; // ~30 FPS while Jarvis is busy
const OFFLINE_POWER = 0.4;
const OFFLINE_SPEED = 0.05;
const COLOR_FADE_S = 0.35;

const SPEEDS: Record<OrbState, number> = {
  idle: 0.4,
  listening: 0.9,
  thinking: 2.4,
  speaking: 1.1,
  error: 0.5,
};

/** Red in every palette, so a problem can never be mistaken for a color choice. */
const ERROR_COLORS: CoreColors = { main: [255, 84, 100], second: [255, 40, 56] };

function colorsFor(state: OrbState, palette: PaletteName): CoreColors {
  const { main, second } = PALETTES[palette];
  if (state === "error") return ERROR_COLORS;
  if (state === "listening") return { main: lighten(main, 0.3), second: main };
  return { main, second };
}

const sameColors = (a: CoreColors, b: CoreColors) =>
  String(a.main) === String(b.main) && String(a.second) === String(b.second);

/** Share of the way to a target covered in `dt` seconds, whatever the frame rate. */
const ease = (dt: number, rate: number) => 1 - Math.exp(-dt * rate);

const toShare = (percent: number | null) =>
  percent === null || !Number.isFinite(percent) ? null : Math.min(1, Math.max(0, percent / 100));

export function JarvisCore({
  state,
  connected,
  audioLevelRef,
  gauges,
  palette,
  onDarkPage = false,
  logicalSize = FULL_SIZE_PX,
  onEngageVoice,
  onStartDrag,
  onResizeDelta,
  onTogglePanel,
}: {
  state: OrbState;
  connected: boolean;
  audioLevelRef: RefObject<number>;
  gauges: CoreGauges | null;
  palette: PaletteName;
  onDarkPage?: boolean; // The page behind it is dark already, so it needs no backing
  logicalSize?: number;
  onEngageVoice: () => void;
  onStartDrag?: () => void; // Without it the core stays where it is
  onResizeDelta?: (delta: number) => void;
  onTogglePanel?: () => void;
}) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const dragOriginRef = useRef<{ x: number; y: number; dragged: boolean } | null>(null);

  // The drawing loop starts once and reads the newest values from here
  const liveRef = useRef({ state, connected, gauges, palette, onDarkPage, logicalSize, onResizeDelta });
  liveRef.current = { state, connected, gauges, palette, onDarkPage, logicalSize, onResizeDelta };

  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;

    const onWheel = (e: WheelEvent) => {
      const resize = liveRef.current.onResizeDelta;
      if (!e.ctrlKey || !resize) return;
      e.preventDefault();
      resize(e.deltaY < 0 ? 0.08 : -0.08);
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });

    const motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
    const paint = createCorePainter(ctx);
    const start = colorsFor("idle", liveRef.current.palette);
    const frame: CoreFrame = {
      from: start,
      to: start,
      fade: 1,
      power: OFFLINE_POWER,
      audio: 0,
      time: 0.4,
      clock: 0,
      gauges: [0, 1, 2].map(() => ({ value: 0, shown: 0 })),
    };

    let speed = OFFLINE_SPEED;
    let settled = false;

    const interval = () => (liveRef.current.state === "idle" && settled ? IDLE_FRAME_MS : ACTIVE_FRAME_MS);
    const stop = animate(interval, (_now, elapsedMs) => {
      const live = liveRef.current;
      const dt = Math.min(0.1, elapsedMs / 1000);

      const colors = colorsFor(live.state, live.palette);
      if (!sameColors(colors, frame.to)) {
        if (frame.fade >= 0.5) frame.from = frame.to;
        frame.to = colors;
        frame.fade = 0;
      }
      frame.fade = Math.min(1, frame.fade + dt / COLOR_FADE_S);
      const power = live.connected ? 1 : OFFLINE_POWER;
      frame.power += (power - frame.power) * ease(dt, 5);
      speed += ((live.connected ? SPEEDS[live.state] : OFFLINE_SPEED) - speed) * ease(dt, 3);
      const audio = audioLevelRef.current ?? 0;
      frame.audio += (audio - frame.audio) * ease(dt, audio > frame.audio ? 24 : 9);
      settled = frame.fade === 1 && Math.abs(power - frame.power) < 0.01 && frame.audio < 0.02;

      const values = live.gauges ? [live.gauges.cpu, live.gauges.ram, live.gauges.vram] : [null, null, null];
      frame.gauges.forEach((gauge, i) => {
        const share = toShare(values[i]);
        gauge.shown += ((share === null ? 0 : 1) - gauge.shown) * ease(dt, 4);
        if (share !== null) gauge.value += (share - gauge.value) * ease(dt, 3);
      });

      if (!motionQuery.matches) {
        frame.time += dt * speed;
        frame.clock += dt;
      }

      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const pixels = Math.round(live.logicalSize * dpr);
      if (canvas.width !== pixels || canvas.height !== pixels) {
        canvas.width = pixels;
        canvas.height = pixels;
      }
      paint(frame, live.logicalSize, live.onDarkPage);
    });

    return () => {
      stop();
      canvas.removeEventListener("wheel", onWheel);
    };
  }, [audioLevelRef]);

  const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (e.button !== 0) return;
    dragOriginRef.current = { x: e.screenX, y: e.screenY, dragged: false };

    const onMove = (ev: PointerEvent) => {
      const origin = dragOriginRef.current;
      if (!origin || origin.dragged || !onStartDrag) return;
      const dx = ev.screenX - origin.x;
      const dy = ev.screenY - origin.y;
      if (dx * dx + dy * dy >= 25) {
        origin.dragged = true;
        cleanup();
        onStartDrag();
      }
    };

    const onUp = () => {
      const origin = dragOriginRef.current;
      cleanup();
      if (origin && !origin.dragged) {
        onEngageVoice();
      }
      dragOriginRef.current = null;
    };

    const onCancel = () => {
      cleanup();
      dragOriginRef.current = null;
    };

    const cleanup = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onCancel);
    };

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onCancel);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLCanvasElement>) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      onEngageVoice();
    }
  };

  const hint = connected ? "Click to speak" : "Jarvis is offline";

  return (
    <canvas
      ref={canvasRef}
      className="jarvis-core-canvas"
      style={{ width: `${logicalSize}px`, height: `${logicalSize}px` }}
      tabIndex={0}
      role="button"
      aria-label={connected ? "Activate Jarvis listening" : "Jarvis is offline"}
      onPointerDown={handlePointerDown}
      onKeyDown={handleKeyDown}
      onContextMenu={(e) => {
        e.preventDefault();
        onTogglePanel?.();
      }}
      title={
        onStartDrag
          ? `${hint} • Right-click for details • Drag to move • Ctrl+Scroll to resize`
          : hint
      }
    />
  );
}
