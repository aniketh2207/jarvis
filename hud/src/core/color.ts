import type { Rgb } from "../palette";

export const TAU = Math.PI * 2;
export const WHITE: Rgb = [255, 255, 255];

export const rgba = (c: Rgb, alpha: number) => `rgba(${c[0]}, ${c[1]}, ${c[2]}, ${alpha})`;

export const mix = (a: Rgb, b: Rgb, k: number): Rgb => [
  Math.round(a[0] + (b[0] - a[0]) * k),
  Math.round(a[1] + (b[1] - a[1]) * k),
  Math.round(a[2] + (b[2] - a[2]) * k),
];

export const lighten = (c: Rgb, k: number) => mix(c, WHITE, k);
export const darken = (c: Rgb, k: number) => mix(c, [0, 0, 0], k);

/** The same "random" number between 0 and 1 for the same input every time. */
export const noise = (i: number) => {
  const x = Math.sin(i * 127.1 + 311.7) * 43758.5453;
  return x - Math.floor(x);
};

/** A round glow that fades to nothing at `radius`. */
export function glow(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  radius: number,
  color: Rgb,
  alpha: number,
) {
  const gradient = ctx.createRadialGradient(x, y, 0, x, y, radius);
  gradient.addColorStop(0, rgba(color, alpha));
  gradient.addColorStop(0.24, rgba(color, alpha * 0.52));
  gradient.addColorStop(0.58, rgba(color, alpha * 0.13));
  gradient.addColorStop(1, rgba(color, 0));
  ctx.fillStyle = gradient;
  ctx.fillRect(x - radius, y - radius, radius * 2, radius * 2);
}
