import { useEffect, useRef } from "react";

export type OrbState = "idle" | "listening" | "thinking" | "speaking" | "error";

/** Percentages for the three gauges; null when the value is not known. */
export interface CoreGauges {
  cpu: number | null;
  ram: number | null;
  vram: number | null;
}

type Rgb = [number, number, number];

interface Look {
  left: Rgb;
  right: Rgb;
  speed: number;
}

interface Gauge {
  value: number; // 0..1
  shown: number; // 0 = unknown, 1 = known
}

/** Everything that eases from one state to the next instead of jumping. */
interface Blend extends Look {
  power: number;
  audio: number;
  gauges: Gauge[];
}

const TAU = Math.PI * 2;
const VIEW = 460; // The core is drawn in a 460-unit square, whatever its size on screen
const FULL_SIZE_PX = 240;
const DETAIL_MIN_PX = FULL_SIZE_PX * 0.8; // Below this, fine ticks and outward lines only blur
const IDLE_FRAME_MS = 55; // ~18 FPS on standby to save CPU and GPU
const ACTIVE_FRAME_MS = 32; // ~30 FPS while Jarvis is busy
const OFFLINE_POWER = 0.4;
const OFFLINE_SPEED = 0.04;

const WHITE: Rgb = [235, 250, 255];

const LOOKS: Record<OrbState, Look> = {
  idle: { left: [58, 208, 240], right: [255, 136, 42], speed: 0.35 },
  listening: { left: [120, 240, 255], right: [90, 225, 255], speed: 0.9 },
  thinking: { left: [58, 208, 240], right: [255, 136, 42], speed: 2.6 },
  speaking: { left: [84, 218, 245], right: [255, 176, 60], speed: 1.1 },
  error: { left: [255, 70, 86], right: [255, 40, 60], speed: 0.4 },
};

const GAUGE_RADIUS = 150;
const GAUGE_SWEEP = TAU / 3 - 0.2;
const CLUSTERS = [
  [0.35, 0.75],
  [2.5, 2.8],
  [3.35, 3.75],
  [5.0, 5.4],
];
const OUTWARD_LINES = [
  { angle: -0.95, end: 214 },
  { angle: -0.3, end: 220 },
  { angle: 0.12, end: 210 },
  { angle: 0.95, end: 218 },
  { angle: 1.75, end: 208 },
  { angle: 2.3, end: 216 },
  { angle: 3.05, end: 214 },
  { angle: 4.1, end: 212 },
];

const rgba = (c: Rgb, alpha: number) =>
  `rgba(${Math.round(c[0])}, ${Math.round(c[1])}, ${Math.round(c[2])}, ${alpha})`;

const mix = (a: Rgb, b: Rgb, k: number): Rgb => [
  a[0] + (b[0] - a[0]) * k,
  a[1] + (b[1] - a[1]) * k,
  a[2] + (b[2] - a[2]) * k,
];

/** Share of the way to a target covered in `dt` seconds, whatever the frame rate. */
const ease = (dt: number, rate: number) => 1 - Math.exp(-dt * rate);

/** Where orange is at full strength (1) or gone (0) around the ring; matches `sweepGradient`. */
const SWEEP_START = 0.1;
const SWEEP_STOPS: Array<[number, number]> = [
  [0, 1],
  [0.16, 1],
  [0.34, 0],
  [0.72, 0],
  [0.88, 1],
  [1, 1],
];

function warmth(angle: number): number {
  const at = ((((angle - SWEEP_START) / TAU) % 1) + 1) % 1;
  for (let i = 1; i < SWEEP_STOPS.length; i++) {
    const [from, a] = SWEEP_STOPS[i - 1];
    const [to, b] = SWEEP_STOPS[i];
    if (at <= to) return a + ((b - a) * (at - from)) / (to - from);
  }
  return 1;
}

function sweepGradient(ctx: CanvasRenderingContext2D, left: Rgb, right: Rgb): CanvasGradient {
  const gradient = ctx.createConicGradient(SWEEP_START, 0, 0);
  for (const [at, warm] of SWEEP_STOPS) gradient.addColorStop(at, rgba(mix(left, right, warm), 1));
  return gradient;
}

function glowSprite(color: Rgb): HTMLCanvasElement {
  const size = 96;
  const sprite = document.createElement("canvas");
  sprite.width = size;
  sprite.height = size;
  const ctx = sprite.getContext("2d");
  if (!ctx) return sprite;
  const half = size / 2;
  const gradient = ctx.createRadialGradient(half, half, 0, half, half, half);
  gradient.addColorStop(0, rgba(color, 1));
  gradient.addColorStop(0.35, rgba(color, 0.35));
  gradient.addColorStop(1, rgba(color, 0));
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, size, size);
  return sprite;
}

function tickPath(radius: number, count: number, length: number, longEvery: number): Path2D {
  const path = new Path2D();
  for (let i = 0; i < count; i++) {
    const angle = (i / count) * TAU;
    const end = radius + (i % longEvery === 0 ? length * 2 : length);
    path.moveTo(Math.cos(angle) * radius, Math.sin(angle) * radius);
    path.lineTo(Math.cos(angle) * end, Math.sin(angle) * end);
  }
  return path;
}

function clusterPath(radius: number, length: number): Path2D {
  const path = new Path2D();
  for (const [from, to] of CLUSTERS) {
    for (let angle = from; angle < to; angle += 0.045) {
      path.moveTo(Math.cos(angle) * radius, Math.sin(angle) * radius);
      path.lineTo(Math.cos(angle) * (radius + length), Math.sin(angle) * (radius + length));
    }
  }
  return path;
}

/** Builds the reusable shapes once and returns the function that draws one frame. */
function createPainter(ctx: CanvasRenderingContext2D) {
  const backing = ctx.createRadialGradient(0, 0, 60, 0, 0, 228);
  backing.addColorStop(0, "rgba(5, 8, 13, 0.95)");
  backing.addColorStop(0.85, "rgba(5, 8, 13, 0.88)");
  backing.addColorStop(1, "rgba(5, 8, 13, 0)");

  const outerTicks = tickPath(122, 120, 4, 10);
  const innerTicks = tickPath(56, 72, 4, 6);
  const clusters = clusterPath(193, 10);
  const whiteGlow = glowSprite(WHITE);

  let colorKey = "";
  let sweep: CanvasGradient | string = "";
  let leftGlow = whiteGlow;
  let rightGlow = whiteGlow;

  return (blend: Blend, time: number, ripple: number, sizePx: number, dpr: number) => {
    const { left, right, power, audio, gauges } = blend;
    const detailed = sizePx >= DETAIL_MIN_PX;
    const pxPerUnit = sizePx / VIEW;
    const thinnest = 0.8 / pxPerUnit; // Keeps hairlines visible when the HUD is small

    // Colors only change while moving between states, so the shapes made from them are kept
    const key = `${left.map(Math.round)}|${right.map(Math.round)}`;
    if (key !== colorKey) {
      colorKey = key;
      sweep = sweepGradient(ctx, left, right);
      leftGlow = glowSprite(left);
      rightGlow = glowSprite(right);
    }

    const alpha = (value: number) => {
      ctx.globalAlpha = Math.min(1, value) * power;
    };
    const stroke = (width: number, strength: number, color: CanvasGradient | string = sweep) => {
      ctx.strokeStyle = color;
      ctx.lineWidth = Math.max(width, thinnest);
      alpha(strength);
      ctx.stroke();
    };
    const arc = (
      radius: number,
      from: number,
      to: number,
      width: number,
      strength: number,
      color?: string,
    ) => {
      ctx.beginPath();
      ctx.arc(0, 0, radius, from, to);
      stroke(width, strength, color);
    };
    const strokePath = (path: Path2D, width: number, strength: number, color: CanvasGradient | string) => {
      ctx.strokeStyle = color;
      ctx.lineWidth = Math.max(width, thinnest);
      alpha(strength);
      ctx.stroke(path);
    };
    const glow = (sprite: HTMLCanvasElement, x: number, y: number, radius: number, strength: number) => {
      if (strength <= 0) return;
      alpha(strength);
      ctx.drawImage(sprite, x - radius, y - radius, radius * 2, radius * 2);
    };
    /** A glow in the color the ring has at that angle. */
    const ringGlow = (angle: number, distance: number, radius: number, strength: number) => {
      const x = Math.cos(angle) * distance;
      const y = Math.sin(angle) * distance;
      const warm = warmth(angle);
      glow(leftGlow, x, y, radius, strength * (1 - warm));
      glow(rightGlow, x, y, radius, strength * warm);
    };

    const scale = pxPerUnit * dpr;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
    ctx.setTransform(scale, 0, 0, scale, ctx.canvas.width / 2, ctx.canvas.height / 2);

    // Dark disc, so the core can be seen on bright wallpaper
    ctx.globalCompositeOperation = "source-over";
    ctx.globalAlpha = 1;
    ctx.fillStyle = backing;
    ctx.beginPath();
    ctx.arc(0, 0, 228, 0, TAU);
    ctx.fill();

    ctx.globalCompositeOperation = "lighter";
    glow(leftGlow, -60, 0, 170, 0.16 + audio * 0.2);
    glow(rightGlow, 70, -20, 170, 0.14 + audio * 0.2);

    // Gauge ring: the bright end of each arc marks the value
    arc(GAUGE_RADIUS, 0, TAU, 14, 0.1);
    arc(GAUGE_RADIUS, 0, TAU, 1.2, 0.5);
    gauges.forEach((gauge, i) => {
      const from = -TAU / 4 + (i * TAU) / 3 + 0.1;
      const end = from + GAUGE_SWEEP * gauge.value;
      arc(GAUGE_RADIUS, from, from + GAUGE_SWEEP, 4, 0.16);
      if (gauge.shown < 0.01) return;
      arc(GAUGE_RADIUS, from, end, 10, 0.22 * gauge.shown);
      arc(GAUGE_RADIUS, from, end, 4, gauge.shown);
      ringGlow(end, GAUGE_RADIUS, 34 + audio * 20, 0.9 * gauge.shown);
      glow(whiteGlow, Math.cos(end) * GAUGE_RADIUS, Math.sin(end) * GAUGE_RADIUS, 11, gauge.shown);
    });

    // Dashed ring; 43 dashes fit the circle exactly, so there is no seam
    const dash = (TAU * 136) / 43;
    ctx.setLineDash([dash * 0.65, dash * 0.35]);
    ctx.lineDashOffset = -time * 0.15 * 136;
    arc(136, 0, TAU, 2.6, 0.75, rgba(mix(WHITE, left, 0.35), 1));
    ctx.setLineDash([]);

    if (detailed) {
      strokePath(outerTicks, 1.3, 0.6, sweep);
      strokePath(innerTicks, 1.3, 0.5, sweep);
    }

    for (let i = 0; i < 4; i++) {
      const at = (i * TAU) / 4 - time * 0.25;
      arc(112, at, at + 1.05, 1.6, 0.9);
      arc(107, at + 0.3, at + 0.8, 3.5, 0.4);
    }

    // Voice ring: a plain circle in silence, rippling with the sound level
    const voice = rgba(left, 1);
    for (let j = 0; j < 3; j++) {
      const radius = 84 - j * 5;
      ctx.beginPath();
      if (audio < 0.02) {
        ctx.arc(0, 0, radius, 0, TAU);
      } else {
        for (let i = 0; i < 120; i++) {
          const angle = (i / 120) * TAU;
          const wave =
            Math.sin(angle * 5 + ripple * 3 + j * 0.5) * 0.6 + Math.sin(angle * 9 - ripple * 4 + j) * 0.4;
          const r = radius + audio * 15 * wave;
          ctx.lineTo(Math.cos(angle) * r, Math.sin(angle) * r);
        }
        ctx.closePath();
      }
      if (j === 0) {
        stroke(13, 0.2 + audio * 0.25, voice);
        stroke(2.6, 0.95, rgba(mix(left, WHITE, 0.4), 1));
      } else {
        stroke(j === 1 ? 1.4 : 1, j === 1 ? 0.5 : 0.28, voice);
      }
    }

    arc(46, time, time + TAU * 0.62, 1.6, 0.8);
    arc(38, -time * 1.3, -time * 1.3 + TAU * 0.4, 2.4, 0.7);
    glow(leftGlow, 0, 0, 38 + audio * 42, 0.8);
    glow(whiteGlow, 0, 0, 13 + audio * 16, 1);

    // Outer arcs
    const warmColor = rgba(right, 1);
    const drift = time * 0.1;
    arc(172, drift, drift + TAU * 0.42, 1.3, 0.7);
    arc(172, drift + TAU * 0.55, drift + TAU * 0.85, 1.3, 0.5);
    const back = -time * 0.07;
    arc(188, back + 0.4, back + TAU * 0.36, 1.1, 0.6, warmColor);
    arc(188, back + TAU * 0.5, back + TAU * 0.8, 1.1, 0.45);
    strokePath(clusters, 4, 0.75, warmColor);

    if (detailed) {
      OUTWARD_LINES.forEach(({ angle, end }, i) => {
        const x = Math.cos(angle);
        const y = Math.sin(angle);
        ctx.beginPath();
        ctx.moveTo(x * 160, y * 160);
        ctx.lineTo(x * end, y * end);
        stroke(1.1, 0.55);
        ringGlow(angle, end, 8, 0.9);
        const spark = 160 + (end - 160) * ((time * 0.4 + i * 0.37) % 1);
        glow(whiteGlow, x * spark, y * spark, 4, 0.8);
      });
    }
  };
}

const toShare = (percent: number | null) =>
  percent === null || !Number.isFinite(percent) ? null : Math.min(1, Math.max(0, percent / 100));

export function JarvisCore({
  state,
  connected,
  audioLevel,
  gauges,
  logicalSize = FULL_SIZE_PX,
  onEngageVoice,
  onStartDrag,
  onResizeDelta,
  onTogglePanel,
}: {
  state: OrbState;
  connected: boolean;
  audioLevel: number;
  gauges: CoreGauges | null;
  logicalSize?: number;
  onEngageVoice: () => void;
  onStartDrag?: () => void; // Without it the core stays where it is
  onResizeDelta?: (delta: number) => void;
  onTogglePanel?: () => void;
}) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const dragOriginRef = useRef<{ x: number; y: number; dragged: boolean } | null>(null);

  // The drawing loop starts once and reads the newest values from here
  const liveRef = useRef({ state, connected, audioLevel, gauges, logicalSize, onResizeDelta });
  liveRef.current = { state, connected, audioLevel, gauges, logicalSize, onResizeDelta };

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
    const paint = createPainter(ctx);
    const blend: Blend = {
      left: LOOKS.idle.left,
      right: LOOKS.idle.right,
      speed: OFFLINE_SPEED,
      power: OFFLINE_POWER,
      audio: 0,
      gauges: [0, 1, 2].map(() => ({ value: 0, shown: 0 })),
    };

    let raf = 0;
    let time = 1.3;
    let ripple = 0;
    let last = performance.now();
    let settled = false;

    const render = (now: number) => {
      raf = window.requestAnimationFrame(render);
      const live = liveRef.current;
      const resting = live.state === "idle" && settled;
      // Half a 60 Hz frame of slack, so the target rate is not missed by a hair
      if (now - last < (resting ? IDLE_FRAME_MS : ACTIVE_FRAME_MS) - 8) return;
      const dt = Math.min(0.1, (now - last) / 1000);
      last = now;

      const look = LOOKS[live.state];
      const power = live.connected ? 1 : OFFLINE_POWER;
      const k = ease(dt, 5);
      blend.left = mix(blend.left, look.left, k);
      blend.right = mix(blend.right, look.right, k);
      blend.power += (power - blend.power) * k;
      blend.speed += ((live.connected ? look.speed : OFFLINE_SPEED) - blend.speed) * ease(dt, 3);
      blend.audio += (live.audioLevel - blend.audio) * ease(dt, live.audioLevel > blend.audio ? 24 : 9);
      settled =
        Math.abs(power - blend.power) < 0.01 &&
        blend.audio < 0.02 &&
        blend.left.every((v, i) => Math.abs(v - look.left[i]) < 1) &&
        blend.right.every((v, i) => Math.abs(v - look.right[i]) < 1);

      const values = live.gauges ? [live.gauges.cpu, live.gauges.ram, live.gauges.vram] : [null, null, null];
      blend.gauges.forEach((gauge, i) => {
        const share = toShare(values[i]);
        gauge.shown += ((share === null ? 0 : 1) - gauge.shown) * ease(dt, 4);
        if (share !== null) gauge.value += (share - gauge.value) * ease(dt, 3);
      });

      if (!motionQuery.matches) {
        time += dt * blend.speed;
        ripple += dt;
      }

      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const pixels = Math.round(live.logicalSize * dpr);
      if (canvas.width !== pixels || canvas.height !== pixels) {
        canvas.width = pixels;
        canvas.height = pixels;
      }
      paint(blend, time, ripple, live.logicalSize, dpr);
    };

    raf = window.requestAnimationFrame(render);
    return () => {
      window.cancelAnimationFrame(raf);
      canvas.removeEventListener("wheel", onWheel);
    };
  }, []);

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
