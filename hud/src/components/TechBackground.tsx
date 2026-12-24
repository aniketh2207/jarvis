import { RefObject, useEffect, useRef } from "react";
import { glow, lighten, noise, rgba, TAU } from "../core/color";
import { animate } from "../core/ticker";
import { PaletteName, PALETTES, Rgb } from "../palette";

const HEX = 23;
const LINES = 26;
const LIGHT_RADIUS = 9;
const LIGHT_SCALE = 0.5; // Soft lights need no more, and every frame copies the whole layer
const FRAME_MS = 55; // Slow lights look smooth enough at ~18 FPS

type Point = [number, number];

interface Scene {
  lines: Point[][];
  cells: Array<{ x: number; y: number; phase: number }>;
}

function hexagon(ctx: CanvasRenderingContext2D, x: number, y: number, radius: number) {
  ctx.beginPath();
  for (let i = 0; i < 6; i++) {
    ctx.lineTo(x + radius * Math.sin((i * TAU) / 6), y + radius * Math.cos((i * TAU) / 6));
  }
  ctx.closePath();
}

/** Every sixth line uses the second color. */
const lineColor = (i: number, main: Rgb, second: Rgb) => (i % 6 === 2 ? second : main);

/** Draws the honeycomb and circuit lines around the core, and returns where the lights go. */
function drawStill(
  ctx: CanvasRenderingContext2D,
  width: number,
  height: number,
  [cx, cy]: Point,
  main: Rgb,
  second: Rgb,
): Scene {
  const scene: Scene = { lines: [], cells: [] };
  const far = Math.hypot(Math.max(cx, width - cx), Math.max(cy, height - cy));
  const shade = ctx.createRadialGradient(cx, cy, 40, cx, cy, far);
  const tint = (k: number): Rgb => [Math.round(main[0] * k), Math.round(main[1] * k), Math.round(main[2] * k)];
  shade.addColorStop(0, rgba(tint(0.2), 1));
  shade.addColorStop(0.55, rgba(tint(0.07), 1));
  shade.addColorStop(1, "#020408");
  ctx.fillStyle = shade;
  ctx.fillRect(0, 0, width, height);

  const across = HEX * Math.sqrt(3);
  let index = 0;
  for (let row = 0; row * HEX * 1.5 < height + HEX; row++) {
    for (let column = 0; column * across < width + across; column++) {
      const x = column * across + (row % 2 ? across / 2 : 0);
      const y = row * HEX * 1.5;
      const near = 1 - Math.min(1, Math.hypot(x - cx, y - cy) / far);
      hexagon(ctx, x, y, HEX - 1);
      ctx.strokeStyle = rgba(main, 0.05 + near * 0.13);
      ctx.stroke();
      if (noise(index) > 0.955) {
        ctx.fillStyle = rgba(main, 0.05 + near * 0.07);
        ctx.fill();
      }
      if (noise(index + 0.5) > 0.985) scene.cells.push({ x, y, phase: noise(index) * 400 });
      index++;
    }
  }

  // Circuit lines run in from both sides, bend towards the core and stop short of it
  for (let i = 0; i < LINES; i++) {
    const side = i % 2 ? 1 : -1;
    const startY = ((i + 0.5) / LINES) * height;
    const endY = cy + (startY - cy) * 0.5;
    const bend = Math.abs(endY - startY);
    const bendX = cx + side * (width * 0.2 + noise(i) * width * 0.12 + bend);
    const afterX = bendX - side * bend;
    const stopX = cx + side * (Math.min(width, height) * 0.3 + noise(i + 5) * 40);
    const endX = side < 0 ? Math.max(afterX, stopX) : Math.min(afterX, stopX);
    const line: Point[] = [[side < 0 ? 0 : width, startY], [bendX, startY], [afterX, endY], [endX, endY]];
    scene.lines.push(line);
    ctx.strokeStyle = rgba(lineColor(i, main, second), 0.3);
    ctx.beginPath();
    line.forEach(([x, y]) => ctx.lineTo(x, y));
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(endX, endY, 3, 0, TAU);
    ctx.stroke();
  }
  return scene;
}

/** A light, drawn once and then copied. */
function lightSprite(color: Rgb, dpr: number): HTMLCanvasElement {
  const sprite = document.createElement("canvas");
  sprite.width = sprite.height = Math.ceil(LIGHT_RADIUS * 2 * dpr);
  const ctx = sprite.getContext("2d")!;
  ctx.scale(sprite.width / (LIGHT_RADIUS * 2), sprite.width / (LIGHT_RADIUS * 2));
  glow(ctx, LIGHT_RADIUS, LIGHT_RADIUS, LIGHT_RADIUS, color, 0.9);
  glow(ctx, LIGHT_RADIUS, LIGHT_RADIUS, LIGHT_RADIUS * 0.35, lighten(color, 0.7), 1);
  return sprite;
}

/** The point `share` (0..1) of the way along a line. */
function along(line: Point[], share: number): Point {
  const lengths = line.slice(1).map(([x, y], i) => Math.hypot(x - line[i][0], y - line[i][1]));
  let left = share * lengths.reduce((sum, length) => sum + length, 0);
  let i = 0;
  while (i < lengths.length - 1 && left > lengths[i]) left -= lengths[i++];
  const k = lengths[i] ? left / lengths[i] : 0;
  return [line[i][0] + (line[i + 1][0] - line[i][0]) * k, line[i][1] + (line[i + 1][1] - line[i][1]) * k];
}

/** Full-window backdrop. The grid is drawn once; only the small lights above it move. */
export function TechBackground({ palette, centerRef }: { palette: PaletteName; centerRef: RefObject<HTMLElement> }) {
  const stillRef = useRef<HTMLCanvasElement | null>(null);
  const movingRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const still = stillRef.current?.getContext("2d");
    const moving = movingRef.current?.getContext("2d");
    if (!still || !moving) return;
    const { main, second } = PALETTES[palette];
    let scene: Scene = { lines: [], cells: [] };
    let mainLight: HTMLCanvasElement;
    let secondLight: HTMLCanvasElement;

    const redraw = () => {
      const width = window.innerWidth;
      const height = window.innerHeight;
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      for (const [ctx, scale] of [[still, dpr], [moving, dpr * LIGHT_SCALE]] as const) {
        ctx.canvas.width = Math.round(width * scale);
        ctx.canvas.height = Math.round(height * scale);
        ctx.scale(scale, scale);
      }
      mainLight = lightSprite(main, dpr);
      secondLight = lightSprite(second, dpr);
      const box = centerRef.current?.getBoundingClientRect();
      const center: Point = box ? [box.left + box.width / 2, box.top + box.height / 2] : [width / 2, height / 2];
      scene = drawStill(still, width, height, center, main, second);
    };
    redraw();
    window.addEventListener("resize", redraw);

    const motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
    let dirty: Array<[number, number, number]> = []; // Squares drawn last time: x, y, half their size
    const stop = animate(() => FRAME_MS, (now) => {
      if (motionQuery.matches) return;
      const time = now / 1000;
      for (const [x, y, half] of dirty) moving.clearRect(x - half, y - half, half * 2, half * 2);
      dirty = [];
      for (const { x, y, phase } of scene.cells) {
        const strength = Math.sin(time * 0.8 + phase);
        if (strength <= 0) continue;
        hexagon(moving, x, y, HEX - 1);
        moving.fillStyle = rgba(main, 0.16 * strength);
        moving.fill();
        dirty.push([x, y, HEX + 1]);
      }
      scene.lines.forEach((line, i) => {
        const [x, y] = along(line, (time * 0.09 + noise(i + 2)) % 1);
        const light = lineColor(i, main, second) === main ? mainLight : secondLight;
        moving.drawImage(light, x - LIGHT_RADIUS, y - LIGHT_RADIUS, LIGHT_RADIUS * 2, LIGHT_RADIUS * 2);
        dirty.push([x, y, LIGHT_RADIUS + 1]);
      });
    });
    return () => {
      stop();
      window.removeEventListener("resize", redraw);
    };
  }, [palette, centerRef]);

  return (
    <div className="tech-background" aria-hidden="true">
      <canvas ref={stillRef} />
      <canvas ref={movingRef} />
    </div>
  );
}
